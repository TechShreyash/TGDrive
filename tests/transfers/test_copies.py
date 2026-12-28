"""Copies share the stored messages of their originals and nothing else."""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

import tgdrive.transfers.tasks as tasks_module
from tests.support.mongo_fixtures import new_store, register_test_backend, reopen_store
from tests.transfers.test_multipart_transfers import Account, Ledger, registry_for
from tgdrive.core.config import Settings
from tgdrive.core.errors import (
    InvalidPathError,
    RootMutationError,
    TrashedItemError,
)
from tgdrive.storage import catalog_copies
from tgdrive.storage.demo_files import DEMO_FILES_ID, DemoFilesReadOnly, write_policy
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.portable_catalog import PortableCatalog
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.transfers import copies
from tgdrive.transfers.copies import copy_items
from tgdrive.transfers.lifecycle import (
    CopyJob,
    lifecycle_from_dict,
    lifecycle_to_dict,
)
from tgdrive.transfers.manager import TransferManager
from tgdrive.transfers.remote import RemoteClient
from tgdrive.transfers.tasks import TransferRecord, TransferStatus

SHA = "a" * 64
NONCE = "0" * 32
CONTENT = ("message_id", "size", "sha256", "part_count", "parts", "thumbnail", "poster")


class Drive:
    def __init__(self, path, store=None) -> None:
        self.directory = path
        self.ledger = Ledger()
        self.pool = ClientPool([Account("bot-0", self.ledger)])
        settings = SimpleNamespace(
            resolved_cache_dir=path / "cache",
            max_concurrent_transfers=2,
            storage_channel=-100123,
            bot_upload_limit=4,
            upload_limit=100,
            staging_budget_bytes=16 * 1024**3,
            min_free_bytes=0,
        )
        self.store = store or new_store(path / "drive")
        self.manager = TransferManager(
            settings=cast(Settings, settings),
            pool=self.pool,
            store=self.store,
            registry=registry_for(path),
            remote=cast(RemoteClient, SimpleNamespace(close=AsyncMock())),
        )
        self.next_message = 100

    def message(self) -> int:
        self.next_message += 1
        return self.next_message

    def file(self, name: str, *sizes: int, folder="/", previews=(), encrypted=False):
        rows: list[dict[str, Any]] = []
        for index, size in enumerate(sizes or (4,)):
            message = self.message()
            row = {"index": index, "offset": sum(r["size"] for r in rows)}
            row |= {"size": size, "message_id": message, "document_id": 9000 + message}
            row |= {"sha256": SHA} | ({"nonce": NONCE} if encrypted else {})
            rows.append(row)
        sidecars: dict[str, Any] = {
            kind: {"message_id": self.message(), "size": 9, "sha256": SHA}
            for kind in previews
        }
        return self.store.add_file(
            folder,
            name,
            rows[0]["message_id"],
            sum(row["size"] for row in rows),
            parts=rows,
            sha256=SHA,
            **sidecars,
        )

    def folder(self, name: str, parent="/") -> str:
        return "/" + self.store.create_folder(parent, name)["id"]

    def items(self, path="/") -> list[dict[str, Any]]:
        return self.store.list_page(path, limit=500)["items"]

    def names(self, path="/") -> list[str]:
        return [row["name"] for row in self.items(path)]

    def path(self, name: str, folder="/") -> str:
        return "/" + self.id(name, folder)

    def id(self, name: str, folder="/") -> str:
        [found] = [row["id"] for row in self.items(folder) if row["name"] == name]
        return found

    def row(self, identity: str) -> dict[str, Any]:
        return cast(dict[str, Any], self.store.db.nodes.find_one({"_id": identity}))

    async def delete_forever(self, path: str) -> None:
        self.store.set_trashed(path, True)
        [deletion] = await self.manager.start_deletions([path])
        assert deletion.task is not None
        await deletion.task

    async def job(self, *paths: str, to="/", **options) -> TransferRecord:
        record = (await copy_items(self.manager, paths, to, **options)).job
        assert record is not None and record.task is not None
        await asyncio.wait_for(asyncio.shield(record.task), 20)
        return record

    async def close(self) -> None:
        await self.manager.close()
        await self.pool.stop()
        self.manager.registry.close()

    async def restart(self) -> Drive:
        await self.close()
        self.store.close()
        again = Drive(self.directory, store=reopen_store(self.directory / "drive"))
        await again.pool.start()
        return again


@pytest.fixture(autouse=True)
def mongo_backend(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks_module, "UPLOAD_RETRY_DELAYS", (0.0, 0.0, 0.0))
    return register_test_backend(monkeypatch, tmp_path)


@pytest.fixture
async def drive(tmp_path):
    result = Drive(tmp_path)
    await result.pool.start()
    try:
        yield result
    finally:
        await result.close()


@pytest.fixture
def paged(monkeypatch):
    """Everything becomes a job that reads its folders in tiny pages."""
    monkeypatch.setattr(copies, "ITEMS_AT_ONCE", 1)
    monkeypatch.setattr(catalog_copies, "PAGE_ITEMS", 3)
    monkeypatch.setattr(copies.pacing.background, "interval", 0)


def tree(drive: Drive) -> str:
    photos = drive.folder("Photos")
    for index in range(25):
        drive.file(f"{index:02}.jpg", folder=photos)
    drive.folder("Empty", photos)
    drive.file("inner.txt", folder=drive.folder("Deep", drive.folder("Trip", photos)))
    hidden = drive.file("hidden.txt", folder=photos)
    drive.store.set_trashed("/" + hidden["id"], True)
    return photos


def check_tree(drive: Drive, copied: str) -> None:
    assert drive.names(copied) == [
        *("Empty", "Trip"),
        *(f"{index:02}.jpg" for index in range(25)),
    ]
    assert drive.names(drive.path("Empty", copied)) == []
    deep = drive.path("Deep", drive.path("Trip", copied))
    assert drive.names(deep) == ["inner.txt"]


@pytest.mark.parametrize("deleted", ["original", "copy"])
@pytest.mark.parametrize("encrypted", [True, False])
async def test_deleting_one_never_harms_the_other(
    drive: Drive, deleted: str, encrypted: bool
) -> None:
    original = drive.file(
        "film.mkv", 4, 4, 2, encrypted=encrypted, previews=("thumbnail", "poster")
    )
    drive.store.set_starred("/" + original["id"], True)
    result = await copy_items(drive.manager, ["/" + original["id"]], "/")
    [copied] = result.items
    assert result.job is None and copied["name"] == "film (1).mkv"
    first, second = drive.row(original["id"]), drive.row(copied["id"])
    # All parts in their order, with their keys: the same stored bytes.
    assert {key: second[key] for key in CONTENT} == {key: first[key] for key in CONTENT}
    assert not second.get("starred") and "active_at" not in second
    totals = drive.store.statistics()
    assert (totals["files"], totals["total_bytes"]) == (2, 20)

    gone, kept = (first, second) if deleted == "original" else (second, first)
    await drive.delete_forever("/" + gone["_id"])
    assert drive.row(gone["_id"]) is None
    assert drive.row(kept["_id"]) == kept


async def test_a_file_of_an_old_version_is_copied(drive: Drive) -> None:
    old = drive.store.add_file("/", "old.txt", 7, 5)
    [copied] = (await copy_items(drive.manager, ["/" + old["id"]], "/")).items
    row = drive.row(copied["id"])
    assert (row["message_id"], row["size"], row.get("parts")) == (7, 5, None)


async def test_a_new_picture_of_one_does_not_change_the_other(drive: Drive) -> None:
    original = drive.file("a.jpg", previews=("thumbnail",))
    [copied] = (await copy_items(drive.manager, ["/" + original["id"]], "/")).items
    before = drive.row(original["id"])["thumbnail"]
    new = {"message_id": drive.message(), "size": 9, "sha256": "b" * 64}
    drive.store.set_file_previews("/" + copied["id"], thumbnail=new)
    assert drive.row(original["id"])["thumbnail"] == before
    assert drive.row(copied["id"])["thumbnail"]["sha256"] == "b" * 64


async def test_a_folder_is_copied_in_one_change(drive: Drive) -> None:
    photos = tree(drive)
    revision = drive.store.revision
    result = await copy_items(drive.manager, [photos], "/")
    assert result.job is None and [row["name"] for row in result.items] == [
        "Photos (1)"
    ]
    assert drive.store.revision == revision + 1
    check_tree(drive, drive.path("Photos (1)"))
    totals = drive.store.statistics()
    assert (totals["files"], totals["folders"], totals["trashed_files"]) == (52, 8, 1)


async def test_a_large_folder_is_copied_page_by_page(drive: Drive, paged) -> None:
    photos = tree(drive)
    record = await drive.job(photos)
    assert (record.status, record.error) == (TransferStatus.COMPLETED, None)
    shown = record.as_dict()
    assert (shown["stage_kind"], shown["percentage"]) == ("copy", 100)
    assert (record.current, record.total) == (26, 26)
    check_tree(drive, drive.path("Photos (1)"))
    totals = drive.store.statistics()
    assert (totals["files"], totals["folders"], totals["trashed_files"]) == (52, 8, 1)


async def test_backups_and_deletions_accept_shared_messages(drive: Drive) -> None:
    folder = drive.folder("Folder")
    original = drive.file("a.bin", 3, 3, folder=folder, previews=("thumbnail",))
    copied = await copy_items(drive.manager, ["/" + original["id"]], folder)
    drive.store.create_share("/" + original["id"])
    payload = json.loads(json.dumps(drive.store.export()))
    PortableCatalog.validate_payload(payload)
    assert "share_hashes" not in drive.row(copied.items[0]["id"])
    # Both in one deletion: each message is listed once.
    await drive.delete_forever(folder)
    assert drive.names() == []


async def test_a_selection_gets_free_names_and_nested_items_come_once(
    drive: Drive,
) -> None:
    folder = drive.folder("Work")
    inside = drive.file("a.txt", folder=folder)
    outside = drive.file("a.txt")
    target = drive.folder("Target")
    drive.file("a.txt", folder=target)
    paths = [folder, "/" + inside["id"], "/" + outside["id"]]
    first = await copy_items(drive.manager, paths, target, request_id="r" * 20)
    assert drive.names(target) == ["Work", "a (1).txt", "a.txt"]
    assert drive.names(drive.path("Work", target)) == ["a.txt"]
    # The same request again is answered with what it did.
    again = await copy_items(drive.manager, paths, target, request_id="r" * 20)
    assert [row["id"] for row in again.items] == [row["id"] for row in first.items]
    assert len(drive.names(target)) == 3


async def test_impossible_copies_are_refused(drive: Drive) -> None:
    folder = drive.folder("Outer")
    inner = drive.folder("Inner", folder)
    trashed = "/" + drive.file("old.txt")["id"]
    drive.store.set_trashed(trashed, True)
    in_trash = drive.folder("Bin")
    drive.store.set_trashed(in_trash, True)
    for paths, to, error in (
        ([folder], folder, InvalidPathError),
        ([folder], inner, InvalidPathError),
        (["/"], folder, RootMutationError),
        ([trashed], folder, TrashedItemError),
        ([inner], in_trash, TrashedItemError),
    ):
        with pytest.raises(error):
            await copy_items(drive.manager, paths, to)
    assert drive.manager.registry.list() == []
    assert drive.store.statistics()["files"] == 0


def after_page(drive: Drive, count: int, action) -> None:
    """Run something when a job has copied this many pages."""
    add, pages = drive.store.add_copied_page, 0

    def counted(*args):
        nonlocal pages
        page = add(*args)
        pages += 1
        if pages == count:
            action()
        return page

    drive.store.add_copied_page = counted  # type: ignore[method-assign]


async def test_a_database_outage_repeats_the_job(drive: Drive, paged) -> None:
    photos = tree(drive)

    def fail() -> None:
        raise DatabaseUnavailable("synthetic")

    after_page(drive, 4, fail)
    assert (await drive.job(photos)).status is TransferStatus.COMPLETED
    check_tree(drive, drive.path("Photos (1)"))


async def test_a_restart_goes_on_without_copying_twice(tmp_path, paged) -> None:
    drive = Drive(tmp_path)
    await drive.pool.start()
    photos = tree(drive)
    old = drive.file("Target")

    def stop() -> None:
        raise asyncio.CancelledError

    after_page(drive, 4, stop)
    copy = await copy_items(drive.manager, [photos], "/", name="Target", replace=True)
    assert copy.job is not None and copy.job.task is not None
    await asyncio.wait({copy.job.task}, timeout=5)
    assert drive.id("Target") == old["id"]  # Still the item that is replaced.
    copy.job.status, copy.job.phase = TransferStatus.QUEUED, "interrupted"
    copy.job.error = None
    await drive.manager.registry.persist(copy.job)
    again = await drive.restart()
    try:
        await again.manager.recover()
        resumed = again.manager.registry.get(copy.id)
        assert resumed.task is not None
        await asyncio.wait_for(asyncio.shield(resumed.task), 10)
        assert (resumed.status, resumed.error) == (TransferStatus.COMPLETED, None)
        assert again.names() == ["Photos", "Target"]
        check_tree(again, again.path("Target"))
        assert old["id"] in {row["id"] for row in again.store.list_trash().values()}
        assert again.store.statistics()["files"] == 52
    finally:
        await again.close()


async def test_cancelling_keeps_what_was_copied(drive: Drive, paged) -> None:
    photos = tree(drive)
    copy = await copy_items(drive.manager, [photos], "/")
    assert copy.job is not None and copy.job.task is not None
    after_page(drive, 2, copy.job.cancel_event.set)
    await asyncio.wait_for(asyncio.shield(copy.job.task), 5)
    assert copy.job.status is TransferStatus.CANCELLED
    assert len(drive.names(drive.path("Photos (1)"))) == 6


async def test_a_copy_moved_into_its_original_stops(drive: Drive, paged) -> None:
    photos = tree(drive)
    after_page(drive, 2, lambda: drive.store.move(drive.path("Photos (1)"), photos))
    record = await drive.job(photos)
    assert record.status is TransferStatus.ERROR
    assert "into itself" in (record.error or "")


async def test_an_original_in_trash_stops_and_a_retry_completes(
    drive: Drive, paged
) -> None:
    photos = tree(drive)
    after_page(drive, 2, lambda: drive.store.set_trashed(photos, True))
    record = await drive.job(photos)
    assert record.status is TransferStatus.ERROR and record.retryable
    drive.store.set_trashed(photos, False)
    await drive.manager.retry_job(record.id)
    assert record.task is not None
    await record.task
    assert record.status is TransferStatus.COMPLETED
    check_tree(drive, drive.path("Photos (1)"))


async def test_a_replaced_file_goes_to_trash(drive: Drive) -> None:
    new, old = drive.file("new.txt", 7), drive.file("old.txt", 3)
    result = await copy_items(
        drive.manager, ["/" + new["id"]], "/", name="old.txt", replace=True
    )
    assert [row["name"] for row in result.items] == ["old.txt"]
    assert [(row["name"], row["size"]) for row in drive.items()] == [
        ("new.txt", 7),
        ("old.txt", 7),
    ]
    assert [row["id"] for row in drive.store.list_trash().values()] == [old["id"]]


async def test_demo_visitors_copy_out_of_demo_files_but_never_into_them(
    drive: Drive,
) -> None:
    drive.store.ensure_demo_files()
    demo = "/" + DEMO_FILES_ID
    sample = "/" + drive.file("sample.txt", folder=demo)["id"]
    with write_policy(True):
        with pytest.raises(DemoFilesReadOnly):
            await copy_items(drive.manager, [sample], demo)
        await copy_items(drive.manager, [sample], "/")
    assert "sample.txt" in drive.names()


def test_a_copy_job_survives_an_older_version() -> None:
    job = CopyJob(copy_items=["a"], copy_name="b", copy_replace=True)
    saved = lifecycle_to_dict(job)
    # An older version keeps fields that it does not know under a type of its own.
    assert lifecycle_from_dict(saved | {"lifecycle_type": "device_upload"}) == job


# Every place that can delete a Telegram message, and why it is never one of a file in
# the catalog. A copy lists the same messages as its original. So code that deletes the
# messages of a catalogued file must first make sure that no other item lists them.
# See docs/adr/0008-copies-share-telegram-messages.md before you add a line.
MESSAGE_REMOVALS = {
    "tgdrive/speedcheck/telegram_parts.py:remove_messages": "test messages only",
    "tgdrive/telegram/bot_chat.py:_remove_stale": "the bot's own chat messages",
    "tgdrive/telegram/bot_mode.py:_import_file": "before its file was ever added",
    "tgdrive/telegram/channel_state.py:storage_bot_rights_problem": "a right's name",
    "tgdrive/telegram/clients.py:delete_messages": "the Telegram call itself",
    "tgdrive/telegram/shared_intake.py:cleanup_shared": "a temporary copy",
    "tgdrive/transfers/multipart_transfer.py:_cleanup_parts": "see its callers",
}
# Uploads that never reached the catalog. The operation record proves it.
PART_REMOVALS = {
    "tgdrive/transfers/maintenance.py:_remove_parts",
    "tgdrive/transfers/multipart_transfer.py:finish_cancellation",
}


def callers(*names: str) -> set[str]:
    found = set()

    def visit(node: ast.AST, path: str, function: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        # Any mention counts, so that passing the function on is found as well.
        name = getattr(node, "attr", None) or getattr(node, "id", None)
        if name in names or (isinstance(node, ast.Constant) and node.value in names):
            found.add(f"{path}:{function}")
        for child in ast.iter_child_nodes(node):
            visit(child, path, function)

    root = Path(__file__).parents[2]
    for file in (root / "tgdrive").rglob("*.py"):
        path = file.relative_to(root).as_posix()
        visit(ast.parse(file.read_text()), path, "")
    return found


def test_no_code_deletes_the_messages_of_a_catalogued_file() -> None:
    raw = ("delete_messages", "DeleteMessagesRequest")
    assert callers(*raw) == set(MESSAGE_REMOVALS)
    assert callers("_cleanup_parts") == PART_REMOVALS

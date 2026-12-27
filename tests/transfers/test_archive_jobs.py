"""Archive jobs stay off the event loop and keep checking sources and sharing."""

import asyncio
import hashlib
import io
import threading
from types import SimpleNamespace
from typing import Any, cast
from zipfile import ZipFile

import pytest

from tests.media.test_telegram_cache import message as native_message
from tests.support.media_fixtures import build_parts
from tests.support.mongo_fixtures import commit_unseen_change
from tests.transfers.test_archives import (
    dispose,
    finish,
    manager_for,
    source,
    zip_bytes,
)
from tests.transfers.test_archives import mongo_backend as mongo_backend
from tgdrive.media.media_reader import media_cache_for
from tgdrive.transfers import tasks
from tgdrive.transfers.tasks import TransferStatus

BLOCK = 1024**2


class WatchedStore:
    """Record each catalog call, and which ones ran on the event loop."""

    def __init__(self, store):
        self._store = store
        self._loop_thread = threading.get_ident()
        self.calls: list[str] = []
        self.blocking: list[str] = []

    def __getattr__(self, name):
        value = getattr(self._store, name)
        if not callable(value):
            return value  # Counters such as the revision are kept in memory.

        def call(*args, **kwargs):
            self.calls.append(name)
            if threading.get_ident() == self._loop_thread:
                self.blocking.append(name)
            return value(*args, **kwargs)

        return call


def watch(manager):
    manager.store = WatchedStore(manager.store)
    return manager.store


def watch_streams(client, monkeypatch):
    """Record the message of every read that reaches Telegram."""
    reads = []
    stream = client.stream_media

    async def counted(message, *, offset, limit):
        reads.append(message.id)
        async for data in stream(message, offset=offset, limit=limit):
            yield data

    monkeypatch.setattr(client, "stream_media", counted)
    return reads


async def test_zip_reads_check_the_source_once_per_part_and_never_on_the_loop(tmp_path):
    manager, ledger, _ = await manager_for(tmp_path)
    limits = cast(Any, manager.settings)
    limits.upload_limit = limits.staging_budget_bytes = 64 * BLOCK
    limits.bot_upload_limit = 64 * BLOCK
    try:
        content = bytes(5 * BLOCK)
        item = source(manager, ledger, "video.bin", content, checksum=True)
        store = watch(manager)
        job = await manager.start_archive(
            paths=["/" + item["id"]], destination="/", name="one.zip"
        )
        store.calls.clear()
        await finish(job)
        assert job.status is TransferStatus.COMPLETED, job.error
        assert store.calls.count("get_file") == 2
        assert set(store.blocking) <= {"has_file_operation"}
    finally:
        await dispose(manager)


@pytest.mark.parametrize("change", ["trash", "replace"])
async def test_source_changed_during_a_multipart_read_stops_the_archive(
    tmp_path, monkeypatch, change
):
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        parts, offset = [], 0
        for index, payload in enumerate([b"first", b"second"]):
            row = source(manager, ledger, f"part-{index}", payload)
            parts.append(
                {
                    "index": index,
                    "offset": offset,
                    "size": len(payload),
                    "message_id": row["message_id"],
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
            )
            offset += len(payload)
        item = manager.store.add_file(
            "/", "logical.bin", parts[0]["message_id"], offset, parts=parts
        )
        path = "/" + item["id"]
        original = manager.registry.update

        async def update(identity, **kwargs):
            if kwargs.get("current") == len(b"first"):
                if change == "trash":
                    manager.store.set_trashed(path, True)
                else:
                    session = manager.store._catalog_session
                    session.run(
                        lambda: session.change(
                            "nodes",
                            "update_one",
                            {"_id": item["id"]},
                            {"$set": {"sha256": "0" * 64}},
                            nodes=[item["id"]],
                        )
                    )
                    commit_unseen_change(manager.store)
            return await original(identity, **kwargs)

        monkeypatch.setattr(manager.registry, "update", update)
        job = await manager.start_archive(
            paths=[path], destination="/", name="joined.zip"
        )
        await finish(job)
        assert job.status is TransferStatus.ERROR
        assert ledger.calls == []
    finally:
        await dispose(manager)


@pytest.mark.parametrize("identified", [True, False], ids=["document", "checksum"])
@pytest.mark.parametrize("cached", [False, True], ids=["cold", "cached"])
async def test_bytes_replaced_in_telegram_never_enter_an_archive(
    tmp_path, monkeypatch, cached, identified
):
    """Only the document that the catalog names may be used, also from a cache."""
    manager, ledger, client = await manager_for(tmp_path)
    # The channel of the native messages below, as Telethon reports it.
    cast(Any, manager.settings).storage_channel = -1000000000123
    contents = [b"first", b"second"]

    def store_message(identity, document, content):
        ledger.messages[identity] = SimpleNamespace(
            id=identity,
            document=SimpleNamespace(id=document, file_size=len(content)),
            native=native_message(document, len(content), message_id=identity),
            content=content,
        )

    try:
        parts = build_parts(contents, identities=identified)
        ledger.next_id = 500  # Uploads must not reuse the IDs of these parts.
        for part, content in zip(parts, contents, strict=True):
            store_message(part["message_id"], part["index"] + 9001, content)
        item = manager.store.add_file(
            "/", "logical.bin", parts[0]["message_id"], 11, parts=parts
        )

        async def archive(name):
            job = await manager.start_archive(
                paths=["/" + item["id"]], destination="/", name=name
            )
            await finish(job)
            return job

        if cached:
            assert (await archive("before.zip")).status is TransferStatus.COMPLETED
            ledger.calls.clear()
        reads = watch_streams(client, monkeypatch)
        original = manager.registry.update

        async def update(identity, **kwargs):
            if kwargs.get("current") == len(contents[0]):
                store_message(parts[1]["message_id"], 9999, b"forged")
            return await original(identity, **kwargs)

        monkeypatch.setattr(manager.registry, "update", update)
        job = await archive("after.zip")
        if cached and identified:
            # Every byte came from the cached blocks of the original document.
            assert job.status is TransferStatus.COMPLETED, job.error
            assert reads == []
            stored = ledger.messages[job.context["remote_message_id"]].content
            with ZipFile(io.BytesIO(stored)) as result:
                assert result.read("logical.bin") == b"".join(contents)
        else:
            assert job.status is TransferStatus.ERROR
            reason = "replaced in Telegram" if identified else "failed its checksum"
            assert reason in job.error
            assert ledger.calls == []
    finally:
        await media_cache_for(manager.pool).close()
        await dispose(manager)


async def test_extraction_groups_child_jobs_and_looks_each_folder_up_once(
    tmp_path, monkeypatch
):
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        entries = [(f"Photos/{index}.txt", b"x") for index in range(40)]
        item = source(manager, ledger, "photos.zip", zip_bytes(entries))
        groups, parent_saves = [], []
        history = manager.registry._history_store
        save_group, persist = history.save_new_group, manager.registry._persist

        async def grouped(documents):
            groups.append(len(documents))
            await save_group(documents)

        async def saved(record, **kwargs):
            if record.context.get("kind") == "extract":
                parent_saves.append(record.phase)
            await persist(record, **kwargs)

        monkeypatch.setattr(history, "save_new_group", grouped)
        monkeypatch.setattr(manager.registry, "_persist", saved)
        store = watch(manager)
        job = await manager.start_extraction(
            path="/" + item["id"], destination="/", folder_name="Trip"
        )
        store.calls.clear()
        await finish(job)
        assert job.status is TransferStatus.COMPLETED, job.error
        assert groups == [16, 16, 8]
        # Files are saved together, not one parent rewrite per file.
        assert parent_saves.count("uploading") < 8
        assert sorted(job.context["archive_completed"]) == list(range(40))
        assert set(store.blocking) <= {"has_file_operation"}
        trip = next(iter(manager.store.list_directory("/").values()))
        assert len(ledger.calls) == 40 and trip
        # One lookup for the shared folder, one for each group and upload.
        assert store.calls.count("is_public") == 1 + 1 + 3 + 40
    finally:
        await dispose(manager)


async def test_trashing_the_destination_during_an_upload_cancels_that_file(tmp_path):
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        item = source(manager, ledger, "source.txt", b"data")
        folder = manager.store.create_folder("/", "Private")
        ledger.hold = True
        job = await manager.start_archive(
            paths=["/" + item["id"]], destination="/" + folder["id"], name="one.zip"
        )
        await asyncio.wait_for(ledger.dispatched.wait(), 5)
        manager.store.set_trashed("/" + folder["id"], True)
        ledger.release.set()
        await finish(job)
        assert job.status is TransferStatus.CANCELLED, job.error
    finally:
        await dispose(manager)


async def test_sharing_the_destination_during_an_upload_keeps_the_file_out(tmp_path):
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        item = source(manager, ledger, "source.zip", zip_bytes([("file", b"data")]))
        folder = manager.store.create_folder("/", "Private")
        ledger.hold = True
        job = await manager.start_extraction(
            path="/" + item["id"], destination="/" + folder["id"], folder_name=None
        )
        await asyncio.wait_for(ledger.dispatched.wait(), 5)
        manager.store.create_share("/" + folder["id"])
        ledger.release.set()
        await finish(job)
        assert job.status is TransferStatus.ERROR
        assert "publicly shared" in job.error
        assert manager.store.list_directory("/" + folder["id"]) == {}
    finally:
        await dispose(manager)


async def test_public_lookup_follows_parents_and_ignores_expired_links(tmp_path):
    manager, _, _ = await manager_for(tmp_path)
    store = manager.store
    try:
        outer = "/" + store.create_folder("/", "Outer")["id"]
        inner = outer + "/" + store.create_folder(outer, "Inner")["id"]
        other = "/" + store.create_folder("/", "Other")["id"]
        assert not store.is_public(inner)
        store.create_share(outer, expires_at="2099-01-01T00:00:00+00:00")
        assert store.is_public(outer) and store.is_public(inner)
        # A path may name only the folder; its parents still count.
        assert store.is_public("/" + inner.rsplit("/", 1)[-1])
        assert not store.is_public(other) and not store.is_public("/")
        store.db.shares.update_many(
            {}, {"$set": {"expires_at": "2020-01-01T00:00:00+00:00"}}
        )
        assert not store.is_public(inner)
        store.create_share("/")
        assert store.is_public(other)
    finally:
        await dispose(manager)


async def test_two_archive_jobs_leave_upload_slots_free(tmp_path):
    manager, ledger, client = await manager_for(tmp_path)
    try:
        item = source(manager, ledger, "source.zip", zip_bytes([("file", b"data")]))
        client.read_gate = asyncio.Event()
        jobs = [
            await manager.start_extraction(
                path="/" + item["id"], destination="/", folder_name=name
            )
            for name in ("One", "Two")
        ]
        await asyncio.wait_for(client.read_started.wait(), 5)
        staged = manager.cache_dir / "upload.bin"
        staged.write_bytes(b"new")
        upload = await manager.enqueue_upload(staged, "/", "new.txt", 3)
        await finish(upload)
        assert upload.status is TransferStatus.COMPLETED, upload.error
        assert not any(job.terminal for job in jobs)
        client.read_gate.set()
        for job in jobs:
            await finish(job)
            assert job.status is TransferStatus.COMPLETED, job.error
    finally:
        await dispose(manager)


async def test_extracted_files_retry_a_temporary_telegram_error(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "UPLOAD_RETRY_DELAYS", (0.0,))
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        item = source(
            manager, ledger, "source.zip", zip_bytes([("a", b"one"), ("b", b"two")])
        )
        ledger.lose_once = True
        job = await manager.start_extraction(
            path="/" + item["id"], destination="/", folder_name="Output"
        )
        await finish(job)
        assert job.status is TransferStatus.COMPLETED, job.error
        # The repeated send reused its identity, so nothing was stored twice.
        assert len(ledger.messages) == 3
    finally:
        await dispose(manager)

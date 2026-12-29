"""ZIP security and real transfer orchestration against an in-memory Telegram."""

import asyncio
import hashlib
import io
import shutil
import stat
import struct
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock
from zipfile import ZIP_DEFLATED, ZIP_LZMA, ZIP_STORED, ZipFile, ZipInfo

import pytest

from tests.support.mongo_fixtures import new_store, register_test_backend
from tests.transfers.test_multipart_transfers import Account, Ledger, registry_for
from tgdrive.core import encryption
from tgdrive.core.config import Settings
from tgdrive.observability.owner_logs import OwnerLogs
from tgdrive.storage.demo_files import DemoFilesReadOnly
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.transfers import archives, tasks
from tgdrive.transfers.archives import ArchiveError, archive_members, zip_manifest
from tgdrive.transfers.manager import TransferManager
from tgdrive.transfers.remote import RemoteClient
from tgdrive.transfers.staging import staging_usage
from tgdrive.transfers.tasks import TransferStatus
from tgdrive.transfers.transfer_locations import locate_transfer


@pytest.fixture(autouse=True)
def mongo_backend(tmp_path, monkeypatch):
    return register_test_backend(monkeypatch, tmp_path)


def zip_bytes(entries, *, compression=ZIP_DEFLATED):
    target = io.BytesIO()
    with ZipFile(target, "w", compression=compression) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return target.getvalue()


def write_zip(tmp_path, entries, **kwargs):
    path = tmp_path / "source.zip"
    path.write_bytes(zip_bytes(entries, **kwargs))
    return path


@pytest.mark.parametrize(
    "name",
    [
        "../escape",
        "/absolute",
        "C:/drive",
        "..\\escape",
        "C:\\drive",
        "\\\\server\\share",
        "a/ /b",
        "a/ .. /b",
        "a//b",
        "a/./b",
        "a/../b",
        "a\x00b",
    ],
)
def test_reject_unsafe_zip_paths(tmp_path, name):
    path = write_zip(tmp_path, [(name.replace("\x00", "_"), b"payload")])
    if "\x00" in name:
        path.write_bytes(path.read_bytes().replace(b"a_b", b"a\x00b"))
    with pytest.raises(ArchiveError):
        zip_manifest(path, 1024, 1024**2)


@pytest.mark.parametrize(
    "entries",
    [
        [("one.txt", b"a"), ("one.txt", b"b")],
        [("a/b", b"a"), ("a\\b", b"b")],
        [("a", b"a"), ("a/b", b"b")],
        [("a/b", b"b"), ("a", b"a")],
        [("empty.txt", b"")],
        [("folder/", b"hidden bytes")],
    ],
)
@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_reject_conflicting_or_unrepresentable_entries(tmp_path, entries):
    path = write_zip(tmp_path, entries)
    with pytest.raises(ArchiveError):
        zip_manifest(path, 1024, 1024**2)


def test_reject_only_links_and_unsupported_compression(tmp_path):
    entry = ZipInfo("link")
    entry.create_system = 3
    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
    path = write_zip(tmp_path, [(entry, b"target")])
    with pytest.raises(ArchiveError, match="only 1 link"):
        zip_manifest(path, 1024, 1024**2)
    path = write_zip(tmp_path, [("file", b"content")], compression=ZIP_LZMA)
    assert zip_manifest(path, 1024, 1024**2)["size"] == 7
    data = bytearray(path.read_bytes())
    struct.pack_into("<H", data, data.index(b"PK\x01\x02") + 10, 99)
    path.write_bytes(data)
    with pytest.raises(ArchiveError, match="Deflate"):
        zip_manifest(path, 1024, 1024**2)


def test_manifest_limits_precede_zipfile_allocation(tmp_path, monkeypatch):
    path = write_zip(tmp_path, [(f"{index}.txt", b"a") for index in range(1001)])
    data = bytearray(path.read_bytes())
    footer = data.rfind(b"PK\x05\x06")
    struct.pack_into("<HH", data, footer + 8, 1, 1)
    path.write_bytes(data)
    monkeypatch.setattr(
        archives, "ZipFile", lambda *_: pytest.fail("allocated unbounded ZIP entries")
    )
    with pytest.raises(ArchiveError, match="directory"):
        zip_manifest(path, 1024, 1024**2)


def test_declared_metadata_heavy_zip_is_rejected_before_allocating(
    tmp_path, monkeypatch
):
    path = write_zip(tmp_path, [(f"{index}.txt", b"a") for index in range(1001)])
    monkeypatch.setattr(
        archives, "ZipFile", lambda *_: pytest.fail("unbounded allocation")
    )
    with pytest.raises(ArchiveError, match="1000 entries"):
        zip_manifest(path, 1024, 1024**2)


def test_manifest_preserves_empty_directories_and_bounds_output(tmp_path):
    path = write_zip(
        tmp_path, [("folder/", b""), ("folder/deep/data", b"hello"), ("empty/", b"")]
    )
    plan = zip_manifest(path, 1024, 1024**2)
    assert plan["size"] == 5
    assert plan["folders"] == [("empty",), ("folder",), ("folder", "deep")]
    with pytest.raises(ArchiveError, match="upload limit"):
        zip_manifest(path, 4, 1024**2)
    with pytest.raises(ArchiveError, match="staging budget"):
        zip_manifest(path, 1024, path.stat().st_size + 4)


def test_manifest_counts_explicit_and_implicit_folders_only_once(tmp_path):
    path = write_zip(
        tmp_path,
        [("folder/", b"")] + [(f"folder/{index}", b"x") for index in range(999)],
    )
    plan = zip_manifest(path, 1024, 1024**2)
    assert len(plan["files"]) == 999
    assert plan["folders"] == [("folder",)]


class MemoryTelegram(Account):
    def __init__(self, ledger):
        super().__init__("archive-test", ledger)
        self.read_started = asyncio.Event()
        self.read_gate: asyncio.Event | None = None

    async def stream_media(self, message, *, offset, limit):
        self.read_started.set()
        if self.read_gate is not None:
            await self.read_gate.wait()
        for index in range(offset, offset + limit):
            data = message.content[index * 1024**2 : (index + 1) * 1024**2]
            if not data:
                break
            yield data


async def manager_for(tmp_path, *, store=None, ledger=None, registry=None):
    ledger = ledger or Ledger()
    client = MemoryTelegram(ledger)
    pool = ClientPool([client])
    await pool.start()
    settings = SimpleNamespace(
        resolved_cache_dir=tmp_path / "cache",
        max_concurrent_transfers=1,
        storage_channel=-100123,
        bot_upload_limit=4 * 1024**2,
        upload_limit=8 * 1024**2,
        staging_budget_bytes=16 * 1024**2,
        min_free_bytes=0,
    )
    manager = TransferManager(
        settings=cast(Settings, settings),
        pool=pool,
        store=store or new_store(tmp_path / "drive"),
        registry=registry or registry_for(tmp_path),
        remote=cast(RemoteClient, SimpleNamespace(close=AsyncMock())),
    )
    return manager, ledger, client


def source(manager, ledger, name, content, parent="/", *, checksum=False):
    ledger.next_id += 1
    identity = ledger.next_id
    ledger.messages[identity] = SimpleNamespace(
        id=identity,
        document=SimpleNamespace(file_size=len(content)),
        content=content,
    )
    return manager.store.add_file(
        parent,
        name,
        identity,
        len(content),
        sha256=hashlib.sha256(content).hexdigest() if checksum else None,
    )


async def finish(job):
    await asyncio.wait_for(asyncio.shield(job.task), 10)


async def dispose(manager):
    await manager.close()
    await manager.pool.stop()
    manager.store.close()


async def test_create_zip_preserves_tree_and_reduces_overlapping_selection(tmp_path):
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        folder = manager.store.create_folder("/", "Project")
        folder_path = manager.store.resolve_id(folder["id"])
        manager.store.create_folder(folder_path, "Empty")
        file = source(
            manager, ledger, "notes.txt", b"hello", folder_path, checksum=True
        )
        extra = source(manager, ledger, "other.bin", b"world")
        paths = [
            folder_path,
            manager.store.resolve_id(file["id"]),
            manager.store.resolve_id(extra["id"]),
        ]
        assert len(archive_members(manager.store, paths)) == 4
        job = await manager.start_archive(paths=paths, destination="/", name="Bundle")
        await finish(job)
        assert job.status is TransferStatus.COMPLETED, job.error
        output = next(
            row
            for row in manager.store.list_directory("/").values()
            if row["name"] == "Bundle.zip"
        )
        output = manager.store.get_file(manager.store.resolve_id(output["id"]))
        with ZipFile(
            io.BytesIO(ledger.messages[output["message_id"]].content)
        ) as archive:
            assert set(archive.namelist()) == {
                "Project/",
                "Project/Empty/",
                "Project/notes.txt",
                "other.bin",
            }
            assert archive.read("Project/notes.txt") == b"hello"
            assert all(row.compress_type == ZIP_STORED for row in archive.infolist())
        assert manager.store.get_file(manager.store.resolve_id(file["id"]))["size"] == 5
        location = locate_transfer(
            manager.store, {"id": job.id, "kind": "archive", "status": "completed"}
        )
        assert location["item_id"] == output["id"]
    finally:
        await dispose(manager)


async def test_password_zip_round_trip_never_publishes_on_wrong_password(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(encryption, "_key", bytes(32))
    manager, ledger, _ = await manager_for(tmp_path)
    password = "private-雪-password"
    original = b"original file content" * 60000
    filename = "資料" * 80 + ".txt"
    try:
        folder = manager.store.create_folder("/", "Project")
        parent = manager.store.resolve_id(folder["id"])
        manager.store.create_folder(parent, "空")
        nested = manager.store.create_folder(parent, "研究")
        original_item = source(
            manager, ledger, filename, original, manager.store.resolve_id(nested["id"])
        )
        created = await manager.start_archive(
            paths=[parent], destination="/", name="Secure", password=password
        )
        await finish(created)
        assert created.status is TransferStatus.COMPLETED, created.error
        output = next(
            row
            for row in manager.store.list_directory("/").values()
            if row["name"] == "Secure.zip"
        )
        path = manager.store.resolve_id(output["id"])
        stored = manager.store.get_file(path)
        message = ledger.messages[stored["message_id"]]
        binary = message.content
        with ZipFile(io.BytesIO(binary)) as archive:
            entry = archive.getinfo(f"Project/研究/{filename}")
            assert entry.flag_bits & 1
            assert entry.compress_type == 99
            assert entry.file_size == len(original)
        assert original not in binary
        # The fake sender checks plaintext and omits Telegram-side encryption.
        message.content = encryption.crypt(stored["parts"][0]["nonce"], 0, binary)

        extraction = await manager.start_extraction(
            path=path, destination="/", folder_name="Restored"
        )
        await finish(extraction)
        assert extraction.status is TransferStatus.ERROR, extraction.error
        assert extraction.as_dict().get("archive_password_required"), extraction.error
        before = manager.store.list_directory("/")
        with pytest.raises(ValueError, match="Enter the ZIP password"):
            await manager.retry_job(extraction.id)
        await manager.retry_job(extraction.id, password="wrong-password")
        await finish(extraction)
        assert extraction.status is TransferStatus.ERROR
        assert "Incorrect ZIP password" in (extraction.error or "")
        assert manager.store.list_directory("/") == before
        stage = manager.cache_dir / "archives" / extraction.id
        assert list(stage.iterdir()) == [stage / "source.zip"]
        assert extraction.context["staging_size"] == len(binary)

        await manager.retry_job(extraction.id, password=password)
        await finish(extraction)
        assert extraction.status is TransferStatus.COMPLETED, extraction.error
        restored = next(
            row
            for row in manager.store.list_directory("/").values()
            if row["name"] == "Restored"
        )
        restored_path = manager.store.resolve_id(restored["id"])
        project = next(iter(manager.store.list_directory(restored_path).values()))
        files = manager.store.list_directory(manager.store.resolve_id(project["id"]))
        assert {row["name"] for row in files.values()} == {"空", "研究"}
        nested = next(row for row in files.values() if row["name"] == "研究")
        (notes,) = manager.store.list_directory(
            manager.store.resolve_id(nested["id"])
        ).values()
        assert notes["name"] == filename
        copied = manager.store.get_file(manager.store.resolve_id(notes["id"]))
        assert ledger.messages[copied["message_id"]].content == original
        assert ledger.messages[original_item["message_id"]].content == original
        assert (
            sum(
                row["name"] == "Restored"
                for row in manager.store.list_directory("/").values()
            )
            == 1
        )
        assert password not in repr((created.context, extraction.context))
        assert "wrong-password" not in repr(extraction.context)
    finally:
        await dispose(manager)


@pytest.mark.parametrize("folder_name", [None, "Unpacked"])
async def test_extract_keeps_both_and_hides_child_jobs(tmp_path, folder_name):
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        original = source(manager, ledger, "one.txt", b"original")
        manager.store.create_folder("/", "folder")
        payload = zip_bytes(
            [("one.txt", b"new"), ("folder/two.txt", b"two"), ("folder/empty/", b"")]
        )
        zip_file = source(manager, ledger, "source.zip", payload, checksum=True)
        job = await manager.start_extraction(
            path=manager.store.resolve_id(zip_file["id"]),
            destination="/",
            folder_name=folder_name,
        )
        await finish(job)
        assert job.status is TransferStatus.COMPLETED, job.error
        destination = job.context["destination"]
        rows = manager.store.list_directory(destination)
        assert {row["name"] for row in rows.values()} >= (
            {"one (1).txt", "folder (1)"}
            if folder_name is None
            else {"one.txt", "folder"}
        )
        expected_folder = "folder (1)" if folder_name is None else "folder"
        folder = next(row for row in rows.values() if row["name"] == expected_folder)
        assert {
            row["name"]
            for row in manager.store.list_directory(
                manager.store.resolve_id(folder["id"])
            ).values()
        } == {"two.txt", "empty"}
        assert (
            manager.store.get_file(manager.store.resolve_id(original["id"]))["size"]
            == 8
        )
        children = [
            row
            for row in manager.registry.list()
            if row.context.get("archive_parent_id") == job.id
        ]
        assert len(children) == 2 and all(child.history_hidden for child in children)
        location = locate_transfer(
            manager.store,
            {
                "id": job.id,
                "kind": "extract",
                "status": "completed",
                "destination": destination,
            },
        )
        assert location["available"] and location["folder_path"] == destination
    finally:
        await dispose(manager)


async def test_corrupt_zip_import_changes_no_catalog_items(tmp_path):
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        content = bytearray(
            zip_bytes([("folder/file", b"original")], compression=ZIP_STORED)
        )
        content[content.index(b"original")] ^= 1
        item = source(manager, ledger, "broken.zip", bytes(content))
        before = manager.store.list_directory("/")
        job = await manager.start_extraction(
            path=manager.store.resolve_id(item["id"]),
            destination="/",
            folder_name="Output",
        )
        await finish(job)
        assert job.status is TransferStatus.ERROR
        # Some libarchive versions hit the size guard before reporting the CRC.
        assert "CRC" in job.error or job.error == (
            "An archive entry exceeded its declared size or upload limit."
        )
        assert manager.store.list_directory("/") == before
        assert not ledger.calls
    finally:
        await dispose(manager)


async def test_cancel_drains_source_read_and_removes_only_workspace(tmp_path):
    manager, ledger, client = await manager_for(tmp_path)
    try:
        item = source(manager, ledger, "source.zip", zip_bytes([("file", b"data")]))
        client.read_gate = asyncio.Event()
        job = await manager.start_extraction(
            path=manager.store.resolve_id(item["id"]), destination="/", folder_name=None
        )
        await asyncio.wait_for(client.read_started.wait(), 3)
        await manager.cancel_job(job.id)
        client.read_gate.set()
        await finish(job)
        if manager.registry._finalizers:
            await asyncio.gather(*tuple(manager.registry._finalizers))
        assert job.status is TransferStatus.CANCELLED
        assert not (manager.cache_dir / "archives" / job.id).exists()
        assert manager.store.get_file(manager.store.resolve_id(item["id"]))
    finally:
        await dispose(manager)


async def test_restart_fails_the_interrupted_archive_and_allows_a_fresh_run(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(tasks, "UPLOAD_RETRY_DELAYS", ())
    manager, ledger, _ = await manager_for(tmp_path)
    file = source(manager, ledger, "file.txt", b"content")
    original_path = manager.store.resolve_id(file["id"])
    ledger.lose_once = True
    job = await manager.start_archive(
        paths=[original_path], destination="/", name="archive.zip"
    )
    await finish(job)
    assert job.status is TransferStatus.ERROR
    first_requests = set(ledger.requests)
    saved_messages = set(ledger.messages)
    directory = manager.cache_dir / "archives" / job.id
    assert directory.exists()
    assert staging_usage(manager)[0] > 0
    await manager.close()
    await manager.pool.stop()

    store = manager.store
    recovered, _, _ = await manager_for(
        tmp_path, store=store, ledger=ledger, registry=registry_for(tmp_path)
    )
    try:
        await recovered.recover()
        interrupted = recovered.registry.get(job.id)
        assert interrupted.status is TransferStatus.ERROR
        assert interrupted.phase == "interrupted"
        assert interrupted.task is None
        assert "Create the ZIP again" in (interrupted.error or "")
        assert set(ledger.requests) == first_requests
        assert set(ledger.messages) == saved_messages
        assert not directory.exists()
        assert staging_usage(recovered) == (0, 0)
        with pytest.raises(ValueError, match="Create the ZIP again"):
            await recovered.retry_job(job.id)
        assert recovered.store.get_file(original_path)["id"] == file["id"]

        fresh = await recovered.start_archive(
            paths=[original_path], destination="/", name="archive.zip"
        )
        await finish(fresh)
        assert fresh.id != job.id
        assert fresh.status is TransferStatus.COMPLETED, fresh.error
        assert [
            row["name"]
            for row in store.list_directory("/").values()
            if row["name"].endswith(".zip")
        ] == ["archive.zip"]
    finally:
        await dispose(recovered)


@pytest.mark.parametrize(
    "parent_status", [TransferStatus.RUNNING, TransferStatus.ERROR]
)
async def test_restart_fails_pending_extracted_children_and_keeps_the_saved_output(
    tmp_path, parent_status
):
    manager, ledger, _ = await manager_for(tmp_path)
    store = manager.store
    parent_id = "a" * 24
    directory = manager.cache_dir / "archives" / parent_id
    directory.mkdir(parents=True)
    (directory / "1.file").write_bytes(b"pending")
    parent = await manager.registry.create(
        "uploading",
        transfer_id=parent_id,
        context={
            "kind": "extract",
            "staging_size": 40,
            "staging_written": 7,
            "staging_directory": str(directory),
        },
    )
    original_error = (
        "The extracted file could not be uploaded."
        if parent_status is TransferStatus.ERROR
        else None
    )
    await manager.registry.update(parent.id, status=parent_status, error=original_error)
    published = source(manager, ledger, "saved.txt", b"published")
    published_path = store.resolve_id(published["id"])
    completed = await manager.registry.create(
        "uploading",
        transfer_id=parent.id + "_0",
        context={"kind": "upload", "archive_parent_id": parent.id},
    )
    await manager.registry.update(completed.id, status=TransferStatus.COMPLETED)
    pending = await manager.registry.create(
        "queued",
        transfer_id=parent.id + "_1",
        context={
            "kind": "upload",
            "archive_parent_id": parent.id,
            "local_path": str(directory / "1.file"),
        },
    )
    await manager.close()
    await manager.pool.stop()

    recovered, _, _ = await manager_for(
        tmp_path, store=store, ledger=ledger, registry=registry_for(tmp_path)
    )
    try:
        await recovered.recover()
        for identity in (parent.id, pending.id):
            job = recovered.registry.get(identity)
            assert job.status is TransferStatus.ERROR
            assert job.as_dict()["interrupted_upload_recovery"] == "start_again"
            if identity == parent.id and original_error:
                assert job.error == original_error
                assert job.phase == "uploading"
            else:
                assert "Start a new extraction." in (job.error or "")
                assert job.phase == "interrupted"
            assert job.task is None
        assert recovered.registry.get(completed.id).status is TransferStatus.COMPLETED
        assert recovered.store.get_file(published_path)["id"] == published["id"]
        assert ledger.messages[published["message_id"]].content == b"published"
        assert not directory.exists()
        assert staging_usage(recovered) == (0, 0)
    finally:
        await dispose(recovered)


async def test_restart_reclaims_failed_pdf_staging_without_rewriting_failure_history(
    tmp_path, monkeypatch
):
    manager, ledger, _ = await manager_for(tmp_path)
    store = manager.store
    workspace_id = "b" * 24
    workspace = manager.cache_dir / "archives" / workspace_id
    workspace.mkdir(parents=True)
    (workspace / "source.pdf").write_bytes(b"staged")
    unrelated = tmp_path / "outside"
    unrelated.write_bytes(b"keep")
    job = await manager.registry.create(
        "rewriting",
        transfer_id=workspace_id,
        context={
            "kind": "pdf_password",
            "staging_size": 16,
            "staging_written": 6,
            "staging_directory": str(workspace),
            "local_path": str(unrelated),
        },
    )
    original_failure = "The current PDF password is incorrect."
    await manager.registry.update(
        job.id, status=TransferStatus.ERROR, error=original_failure
    )
    updated_at, finished_at = job.updated_at, job.finished_at
    await manager.close()
    await manager.pool.stop()

    logs = OwnerLogs(tmp_path / "logs")
    recovered, _, _ = await manager_for(
        tmp_path, store=store, ledger=ledger, registry=registry_for(tmp_path)
    )
    recovered.registry.owner_logs = logs
    real_rmtree = shutil.rmtree

    def deny_cleanup(path, *args, **kwargs):
        if path == workspace:
            raise PermissionError("staging unavailable")
        return real_rmtree(path, *args, **kwargs)

    with monkeypatch.context() as permissions:
        permissions.setattr(shutil, "rmtree", deny_cleanup)
        await recovered.recover()
        failed = recovered.registry.get(job.id)
        assert failed.as_dict()["interrupted_upload_recovery"] == "start_again"
        assert failed.error == original_failure
        assert failed.phase == "rewriting"
        assert (failed.updated_at, failed.finished_at) == (updated_at, finished_at)
        assert workspace.exists()
        await logs.flush()
        assert logs.read()["events"] == []
        assert staging_usage(recovered) == (16, 0)

    await recovered.close()
    await recovered.pool.stop()
    reopened, _, _ = await manager_for(
        tmp_path, store=store, ledger=ledger, registry=registry_for(tmp_path)
    )
    try:
        await reopened.recover()
        failed = reopened.registry.get(job.id)
        assert failed.status is TransferStatus.ERROR
        assert failed.error == original_failure
        assert failed.phase == "rewriting"
        assert (failed.updated_at, failed.finished_at) == (updated_at, finished_at)
        with pytest.raises(ValueError, match="The current PDF password is incorrect"):
            await reopened.retry_job(job.id)
        assert not workspace.exists()
        assert staging_usage(reopened) == (0, 0)
        assert unrelated.read_bytes() == b"keep"
    finally:
        await dispose(reopened)


async def test_extract_parent_owns_child_staging_once(tmp_path):
    manager, _, _ = await manager_for(tmp_path)
    try:
        directory = manager.cache_dir / "archives" / "parent"
        directory.mkdir(parents=True)
        file = directory / "0.file"
        file.write_bytes(b"abc")
        parent = await manager.registry.create(
            "extracting",
            context=dict(
                kind="extract",
                staging_size=10,
                staging_written=3,
                staging_directory=str(directory),
            ),
        )
        await manager.registry.create(
            "queued",
            context=dict(
                kind="upload",
                archive_parent_id=parent.id,
                local_path=str(file),
                staging_size=3,
            ),
        )
        assert staging_usage(manager) == (10, 7)
    finally:
        await dispose(manager)


async def test_archive_reads_multipart_sources_and_checks_their_hashes(tmp_path):
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        parts, offset = [], 0
        for index, payload in enumerate([b"first", b"second"]):
            row = source(manager, ledger, f"part-{index}", payload)
            parts.append(
                dict(
                    index=index,
                    offset=offset,
                    size=len(payload),
                    message_id=row["message_id"],
                    sha256=hashlib.sha256(payload).hexdigest(),
                )
            )
            offset += len(payload)
        logical = manager.store.add_file(
            "/",
            "logical.bin",
            parts[0]["message_id"],
            offset,
            parts=parts,
            sha256=hashlib.sha256(b"firstsecond").hexdigest(),
        )
        job = await manager.start_archive(
            paths=[manager.store.resolve_id(logical["id"])],
            destination="/",
            name="joined.zip",
        )
        await finish(job)
        assert job.status is TransferStatus.COMPLETED, job.error
        result = manager.store.transfer_location(job.id, completed=True)
        output = manager.store.get_file(manager.store.resolve_id(result["item_id"]))
        with ZipFile(
            io.BytesIO(ledger.messages[output["message_id"]].content)
        ) as archive:
            assert archive.read("logical.bin") == b"firstsecond"
    finally:
        await dispose(manager)


async def test_the_first_zip_after_a_restart_reads_its_folder(tmp_path):
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        folder = manager.store.create_folder("/", "Folder")
        path = manager.store.resolve_id(folder["id"])
        source(manager, ledger, "a.txt", b"a", path)
        restarted = MongoStore(manager.store.backend)
        assert len(archive_members(restarted, [path])) == 2
        with restarted.metadata_batch():
            assert len(restarted.list_page(path)["items"]) == 1
    finally:
        await dispose(manager)


async def test_source_move_follows_identity_and_wrong_checksum_cannot_upload(tmp_path):
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        folder = manager.store.create_folder("/", "Folder")
        item = source(manager, ledger, "source.txt", b"source", checksum=True)
        members = archive_members(manager.store, [manager.store.resolve_id(item["id"])])
        manager.store.move_many(
            [manager.store.resolve_id(item["id"])],
            manager.store.resolve_id(folder["id"]),
        )
        assert archives._source(manager.store, members[0])["id"] == item["id"]
        ledger.messages[item["message_id"]].content = b"change"
        job = await manager.start_archive(
            paths=[manager.store.resolve_id(item["id"])],
            destination="/",
            name="bad.zip",
        )
        await finish(job)
        assert job.status is TransferStatus.ERROR and "checksum" in job.error
        assert not ledger.calls
    finally:
        await dispose(manager)


async def test_cancel_after_ambiguous_zip_send_cleans_uncommitted_telegram_parts(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(tasks, "UPLOAD_RETRY_DELAYS", ())
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        item = source(manager, ledger, "source.txt", b"payload")
        ledger.lose_once = True
        job = await manager.start_archive(
            paths=[manager.store.resolve_id(item["id"])],
            destination="/",
            name="cancel.zip",
        )
        await finish(job)
        assert job.status is TransferStatus.ERROR and job.context["send_started"]
        assert len(ledger.messages) == 2
        await manager.cancel_job(job.id)
        if job.task is not None:
            await finish(job)
        if manager.registry._finalizers:
            await asyncio.gather(*tuple(manager.registry._finalizers))
        assert job.status is TransferStatus.CANCELLED
        assert len(ledger.messages) == 1
        assert manager.store.get_file(manager.store.resolve_id(item["id"]))
        assert not (manager.cache_dir / "archives" / job.id).exists()
    finally:
        await dispose(manager)


async def test_extract_retry_reuses_completed_child_without_staged_bytes(tmp_path):
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        item = source(manager, ledger, "source.zip", zip_bytes([("file", b"data")]))
        job = await manager.start_extraction(
            path=manager.store.resolve_id(item["id"]),
            destination="/",
            folder_name="Output",
        )
        await finish(job)
        assert job.status is TransferStatus.COMPLETED, job.error
        # Model interruption after child publication, before parent completion.
        job.context["archive_completed"] = []
        job.status = TransferStatus.ERROR
        job.phase = "interrupted"
        await manager.registry.persist(job)
        calls = len(ledger.calls)
        await manager.retry_job(job.id)
        await finish(job)
        assert job.status is TransferStatus.COMPLETED, job.error
        assert len(ledger.calls) == calls
        assert len(manager.store.list_directory(job.context["destination"])) == 1
    finally:
        await dispose(manager)


async def test_resource_open_cancel_closes_handle_after_worker_drains():
    import threading

    acquired, release = threading.Event(), threading.Event()
    resource = io.BytesIO(b"data")

    def opening():
        acquired.set()
        release.wait(3)
        return resource

    task = asyncio.create_task(archives._open(opening))
    await asyncio.to_thread(acquired.wait, 3)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert resource.closed


async def test_folder_worker_restores_demo_write_policy(tmp_path):
    manager, _, _ = await manager_for(tmp_path)
    try:
        protected = manager.store.ensure_demo_files()
        destination = manager.store.resolve_id(protected["id"])
        before = manager.store.get_directory(destination)
        revision = manager.store.revision
        record = SimpleNamespace(
            id="restricted_archive_job",
            context={
                "demo_read_only": True,
                "folder_name": "Extracted",
                "archive_plan": {"folders": []},
            },
        )
        with pytest.raises(DemoFilesReadOnly):
            await archives._worker(
                archives._prepare_folders, manager, record, destination
            )
        assert manager.store.get_directory(destination) == before
        assert manager.store.revision == revision
    finally:
        await dispose(manager)


@pytest.mark.parametrize("grow", [False, True])
async def test_lower_staging_cap_preserves_admitted_extraction_only(
    tmp_path, monkeypatch, grow
):
    from tgdrive.transfers import staging

    manager, ledger, _ = await manager_for(tmp_path)
    original_check = staging.check_staging
    lowered = False
    admitted = 0

    def check(settings, owner, size, **kwargs):
        nonlocal lowered, admitted
        original_check(settings, owner, size, **kwargs)
        identity = kwargs.get("exclude")
        if identity is not None and not lowered:
            record = manager.registry.get(identity)
            if size > record.context["archive_source"]["size"]:
                lowered = True
                admitted = size
                settings.staging_budget_bytes = settings.upload_limit = 1

    monkeypatch.setattr(staging, "check_staging", check)
    try:
        entries = [("first.txt", b"one")]
        if grow:
            entries.append(("second.txt", b"two"))
        item = source(manager, ledger, "source.zip", zip_bytes(entries))
        job = await manager.start_extraction(
            path=manager.store.resolve_id(item["id"]),
            destination="/",
            folder_name="Output",
        )
        await finish(job)
        assert lowered
        directory = manager.cache_dir / "archives" / job.id
        if grow:
            assert job.status is TransferStatus.ERROR
            assert "reserved by other transfers" in job.error
            assert job.context["staging_size"] == admitted
            assert directory.exists() and not job.cancel_event.is_set()
            assert (directory / "0.file").read_bytes() == b"one"
        else:
            assert job.status is TransferStatus.COMPLETED, job.error
            assert job.context["archive_plan"]["size"] == 3
    finally:
        await dispose(manager)


async def test_lower_staging_cap_preserves_admitted_zip_creation(tmp_path, monkeypatch):
    manager, ledger, _ = await manager_for(tmp_path)
    original_check = archives.check_staging
    lowered = False

    def check(settings, owner, size, **kwargs):
        nonlocal lowered
        original_check(settings, owner, size, **kwargs)
        if kwargs.get("exclude") is not None:
            lowered = True
            settings.staging_budget_bytes = settings.upload_limit = 1

    monkeypatch.setattr(archives, "check_staging", check)
    try:
        item = source(manager, ledger, "file.txt", b"hello")
        job = await manager.start_archive(
            paths=[manager.store.resolve_id(item["id"])],
            destination="/",
            name="output.zip",
        )
        await finish(job)
        assert lowered
        assert job.status is TransferStatus.COMPLETED, job.error
    finally:
        await dispose(manager)

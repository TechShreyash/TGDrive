"""Extraction leaves out what TGDrive cannot store and reports what it saved."""

import asyncio
import io
import stat
import struct
import tarfile
import zlib
from zipfile import ZipFile, ZipInfo

import libarchive
import pytest

from tests.support.book_samples import cbr
from tests.support.mongo_fixtures import register_test_backend
from tests.transfers.test_archives import dispose, finish, manager_for, source
from tests.transfers.test_multipart_transfers import registry_for
from tgdrive.transfers.archives import ArchiveError, zip_manifest
from tgdrive.transfers.tasks import TransferStatus


@pytest.fixture(autouse=True)
def mongo_backend(tmp_path, monkeypatch):
    return register_test_backend(monkeypatch, tmp_path)


def zip_entry(name, kind):
    entry = ZipInfo(name)
    entry.create_system = 3
    entry.external_attr = (kind | 0o644) << 16
    return entry


def mixed_zip(files=(("Docs/readme.txt", b"hello"),)):
    target = io.BytesIO()
    with ZipFile(target, "w") as archive:
        for name, data in files:
            archive.writestr(name, data)
        archive.writestr("Docs/.gitkeep", b"")
        archive.writestr("Logs/.gitkeep", b"")
        archive.writestr(zip_entry("Docs/latest", stat.S_IFLNK), b"readme.txt")
    return target.getvalue()


def mixed_tar():
    target = io.BytesIO()
    with tarfile.open(fileobj=target, mode="w") as archive:
        for name, kind in (
            ("Docs/readme.txt", tarfile.REGTYPE),
            ("Docs/.gitkeep", tarfile.REGTYPE),
            ("Logs/.gitkeep", tarfile.REGTYPE),
            ("Docs/latest", tarfile.SYMTYPE),
            ("Docs/copy", tarfile.LNKTYPE),
            ("Docs/pipe", tarfile.FIFOTYPE),
            ("Docs/device", tarfile.CHRTYPE),
        ):
            entry = tarfile.TarInfo(name)
            entry.type = kind
            if kind in {tarfile.SYMTYPE, tarfile.LNKTYPE}:
                entry.linkname = "Docs/readme.txt"
            data = b"hello" if name.endswith(".txt") else b""
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
    return target.getvalue()


def mixed_7z(tmp_path):
    path = tmp_path / "mixed.7z"
    for name, data in (("readme.txt", b"hello"), (".gitkeep", b"")):
        (tmp_path / name).write_bytes(data)
    with libarchive.file_writer(str(path), "7zip") as archive:
        archive.add_files(str(tmp_path / "readme.txt"), pathname="Docs/readme.txt")
        archive.add_files(str(tmp_path / ".gitkeep"), pathname="Docs/.gitkeep")
        archive.add_files(str(tmp_path / ".gitkeep"), pathname="Logs/.gitkeep")
    return path.read_bytes()


def encrypted_7z():
    """One AES-256 file, as 7-Zip lists it when only the contents are encrypted."""
    packed = bytes(range(16))
    name = "secret.txt".encode("utf-16-le") + b"\0\0"
    header = (
        b"\x01\x04"
        + bytes([0x06, 0, 1, 0x09, len(packed), 0])
        # One folder with one coder: 7zAES with a two-byte setup.
        + b"\x07\x0b\x01\x00\x01\x24\x06\xf1\x07\x01\x02\x13\x00\x0c\x05\x00"
        + b"\x08\x00\x00"
        + b"\x05\x01\x11"
        + bytes([len(name) + 1, 0])
        + name
        + b"\x00\x00"
    )
    start = struct.pack("<QQL", len(packed), len(header), zlib.crc32(header))
    return (
        b"7z\xbc\xaf\x27\x1c\x00\x04"
        + struct.pack("<L", zlib.crc32(start))
        + start
        + packed
        + header
    )


def encrypted_rar(where):
    data = bytearray(cbr())
    kind, flag = (0x73, 0x80) if where == "names" else (0x74, 0x04)
    at = data.index(bytes([kind]), 7)
    flags, size = struct.unpack_from("<HH", data, at + 1)
    struct.pack_into("<H", data, at + 1, flags | flag)
    checksum = zlib.crc32(data[at : at - 2 + size]) & 0xFFFF
    struct.pack_into("<H", data, at - 2, checksum)
    return bytes(data)


async def extract(manager, ledger, name, data, folder="Unpacked"):
    item = source(manager, ledger, name, data)
    job = await manager.start_extraction(
        path="/" + item["id"], destination="/", folder_name=folder
    )
    await finish(job)
    return job


def saved_names(manager, job):
    """Every saved file, as a path below the destination of the job."""

    def walk(path, prefix):
        for row in manager.store.list_directory(path).values():
            if row["type"] == "folder":
                yield from walk(f"{path.rstrip('/')}/{row['id']}", prefix + row["name"])
            else:
                yield f"{prefix}/{row['name']}"

    return sorted(walk(job.context["destination"], ""))


@pytest.mark.parametrize(
    ("kind", "skipped"),
    [
        ("zip", {"empty": 2, "link": 1}),
        ("tar", {"empty": 2, "link": 2, "special": 2}),
        ("7z", {"empty": 2}),
    ],
)
async def test_extraction_skips_and_counts_what_it_cannot_store(
    tmp_path, kind, skipped
):
    data = {"zip": mixed_zip, "tar": mixed_tar, "7z": lambda: mixed_7z(tmp_path)}[
        kind
    ]()
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        job = await extract(manager, ledger, "mixed." + kind, data)
        assert job.status is TransferStatus.COMPLETED, job.error
        assert job.as_dict()["archive_files"] == {
            "total": 1,
            "saved": 1,
            "skipped": skipped,
        }
        assert saved_names(manager, job) == ["Docs/readme.txt"]
        # A folder that held only a placeholder file is still a folder.
        folders = manager.store.list_directory(job.context["destination"]).values()
        assert {row["name"] for row in folders} == {"Docs", "Logs"}
    finally:
        await dispose(manager)


@pytest.mark.parametrize("kind", ["zip", "tar", "gz", "no-entries"])
async def test_archive_without_a_usable_file_fails_and_says_why(tmp_path, kind):
    import gzip

    target = io.BytesIO()
    if kind == "zip":
        data, name = mixed_zip(files=()), "links.zip"
    elif kind == "gz":
        data, name = gzip.compress(b""), "nothing.txt.gz"
    else:
        with tarfile.open(fileobj=target, mode="w") as archive:
            if kind == "tar":
                archive.addfile(tarfile.TarInfo(".gitkeep"))
        data, name = target.getvalue(), "nothing.tar"
    reason = {
        "zip": "only 2 empty files and 1 link, which TGDrive cannot store",
        "tar": "only 1 empty file, which TGDrive cannot store",
        "gz": "This archive is empty.",
        "no-entries": "This archive is empty.",
    }[kind]
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        job = await extract(manager, ledger, name, data)
        assert job.status is TransferStatus.ERROR
        assert reason in (job.error or "")
        assert "archive_files" not in job.as_dict()
        assert [row["name"] for row in manager.store.list_directory("/").values()] == [
            name
        ]
    finally:
        await dispose(manager)


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("../outside", "unsafe"),
        ("Docs/readme.txt", "duplicate"),
        ("Docs/latest/inside.txt", "conflicting"),
    ],
)
@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_skipped_entries_still_refuse_bad_paths(tmp_path, name, message):
    path = tmp_path / "bad.zip"
    data = io.BytesIO(mixed_zip())
    with ZipFile(data, "a") as archive:
        archive.writestr(name, b"" if "readme" in name or ".." in name else b"x")
    path.write_bytes(data.getvalue())
    with pytest.raises(ArchiveError, match=message):
        zip_manifest(path, 1024, 1024**2)


def test_skipped_entries_count_toward_the_entry_limit(tmp_path):
    path = tmp_path / "many.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("one.txt", b"x")
        for index in range(999):
            archive.writestr(f"{index}.keep", b"")
    assert zip_manifest(path, 1024, 1024**2)["skipped"] == {"empty": 999}
    with ZipFile(path, "a") as archive:
        archive.writestr("another.keep", b"")
    with pytest.raises(ArchiveError, match="1000 entries"):
        zip_manifest(path, 1024, 1024**2)


@pytest.mark.parametrize("kind", ["7z", "rar-names", "rar-contents"])
async def test_only_zip_archives_can_have_a_password(tmp_path, kind):
    suffix, _, where = kind.partition("-")
    data = encrypted_7z() if suffix == "7z" else encrypted_rar(where)
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        job = await extract(manager, ledger, "secret." + suffix, data)
        assert job.status is TransferStatus.ERROR
        assert job.error == "TGDrive can only extract password-protected ZIPs."
        assert "archive_password_required" not in job.as_dict()
    finally:
        await dispose(manager)


SIX_FILES = tuple((f"Docs/{index}.txt", b"text %d" % index) for index in range(6))


def refuse(monkeypatch, client, names):
    """Make Telegram refuse these files until they leave the set."""
    send = client.send_staged

    async def staged(*args, file_name, **kwargs):
        if file_name in names:
            raise RuntimeError("Telegram refused this file")
        return await send(*args, file_name=file_name, **kwargs)

    monkeypatch.setattr(client, "send_staged", staged)


async def test_failed_extraction_reports_saved_files_and_retry_adds_the_rest(
    tmp_path, monkeypatch
):
    manager, ledger, client = await manager_for(tmp_path)
    refused = {"2.txt", "4.txt"}
    refuse(monkeypatch, client, refused)
    try:
        job = await extract(manager, ledger, "six.zip", mixed_zip(SIX_FILES))
        assert job.status is TransferStatus.ERROR
        shown = job.as_dict()
        assert shown["archive_files"]["saved"] == 4
        assert shown["archive_files"]["total"] == 6
        # The row shows the count, so the error does not repeat it.
        assert "of 6" not in shown["error"]
        first = saved_names(manager, job)
        assert first == ["Docs/0.txt", "Docs/1.txt", "Docs/3.txt", "Docs/5.txt"]
        sent = len(ledger.calls)

        refused.clear()
        await manager.retry_job(job.id)
        await finish(job)
        assert job.status is TransferStatus.COMPLETED, job.error
        assert job.as_dict()["archive_files"]["saved"] == 6
        assert saved_names(manager, job) == [name for name, _ in SIX_FILES]
        assert len(ledger.calls) == sent + 2
    finally:
        await dispose(manager)


async def test_cancelled_extraction_reports_the_files_it_keeps(tmp_path, monkeypatch):
    manager, ledger, client = await manager_for(tmp_path)
    send, sending, answer = client.send_staged, asyncio.Event(), asyncio.Event()

    async def staged(*args, file_name, **kwargs):
        if file_name == "3.txt":
            sending.set()
            await answer.wait()
        return await send(*args, file_name=file_name, **kwargs)

    monkeypatch.setattr(client, "send_staged", staged)
    try:
        item = source(manager, ledger, "six.zip", mixed_zip(SIX_FILES))
        job = await manager.start_extraction(
            path="/" + item["id"], destination="/", folder_name=None
        )
        await asyncio.wait_for(sending.wait(), 10)
        cancelling = asyncio.create_task(manager.cancel_job(job.id))
        await asyncio.wait_for(job.cancel_event.wait(), 10)
        answer.set()
        await cancelling
        await finish(job)
        assert job.status is TransferStatus.CANCELLED
        # The file that Telegram had already received is kept, so it counts too.
        names = [name for name in saved_names(manager, job) if "Docs" in name]
        assert "Docs/3.txt" in names and len(names) < 6
        assert job.as_dict()["archive_files"] == {
            "total": 6,
            "saved": len(names),
            "skipped": {"empty": 2, "link": 1},
        }
    finally:
        await dispose(manager)


async def test_cancelling_counts_uploads_the_job_had_not_listed_yet(
    tmp_path, monkeypatch
):
    manager, ledger, client = await manager_for(tmp_path)
    refuse(monkeypatch, client, {"5.txt"})
    try:
        job = await extract(manager, ledger, "six.zip", mixed_zip(SIX_FILES))
        job.context["archive_completed"] = [0, 1]
        shown = job.updated_at
        await manager.cancel_job(job.id)
        assert job.status is TransferStatus.CANCELLED
        assert job.updated_at > shown
        assert job.as_dict()["archive_files"]["saved"] == 5
        assert manager.registry._mongo is not None
        row = manager.registry._mongo.find_one({"_id": job.id})["data"]
        assert row["lifecycle"]["archive_completed"] == [0, 1, 2, 3, 4]
    finally:
        await dispose(manager)


async def test_saved_count_survives_a_restart_and_history_paging(tmp_path, monkeypatch):
    manager, ledger, client = await manager_for(tmp_path)
    refuse(monkeypatch, client, {"4.txt", "5.txt"})
    store = manager.store
    job = await extract(manager, ledger, "six.zip", mixed_zip(SIX_FILES))
    assert job.status is TransferStatus.ERROR
    await manager.close()
    await manager.pool.stop()
    # A sudden stop loses the last list of saved files, and one upload was added
    # to the drive without its job being finished.
    rows = manager.registry._mongo
    assert rows is not None
    rows.update_one(
        {"_id": job.id},
        {
            "$set": {
                "data.status": "running",
                "data.phase": "uploading",
                "data.finished_at": None,
                "data.lifecycle.archive_completed": [0],
            }
        },
    )
    rows.update_one(
        {"_id": job.id + "_3"},
        {"$set": {"data.status": "running", "data.phase": "finalizing"}},
    )

    recovered, _, _ = await manager_for(
        tmp_path, store=store, ledger=ledger, registry=registry_for(tmp_path)
    )
    try:
        await recovered.recover()
        row = recovered.registry.get(job.id)
        assert row.status is TransferStatus.ERROR
        assert "Start a new extraction." in (row.error or "")
        expected = {
            "total": 6,
            "saved": 4,
            "skipped": {"empty": 2, "link": 1},
        }
        assert row.as_dict()["archive_files"] == expected
        child = recovered.registry.get(job.id + "_3")
        assert child.status is TransferStatus.COMPLETED
        for page in (
            await recovered.registry.history(limit=50),
            await recovered.registry.task_history(limit=50),
        ):
            shown = next(task for task in page["jobs"] if task["id"] == job.id)
            assert shown["archive_files"] == expected
        # A pruned job keeps only its public summary.
        archived = recovered.registry._history_store.archive_document(row)
        assert archived["summary"]["archive_files"] == expected
    finally:
        await dispose(recovered)

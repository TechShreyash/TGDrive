"""Names from Windows and older archive programs, and early ZIP checks."""

from __future__ import annotations

import io
import tarfile
import warnings
from zipfile import ZipFile, ZipInfo

import pytest

from tests.transfers.test_archives import (
    dispose,
    finish,
    manager_for,
    source,
    write_zip,
    zip_bytes,
)
from tests.transfers.test_archives import mongo_backend as mongo_backend
from tgdrive.transfers import archives
from tgdrive.transfers.archive_names import (
    available_name,
    decode_name,
    legacy_charset,
)
from tgdrive.transfers.archive_worker import Manifest, WorkerError
from tgdrive.transfers.archives import ArchiveError, zip_manifest
from tgdrive.transfers.tasks import TransferStatus


def raw_zip(names):
    """Write a ZIP whose names are these bytes, without the Unicode flag."""
    placeholders = [chr(ord("a") + index) * len(raw) for index, raw in enumerate(names)]
    data = zip_bytes([(name, name.encode()) for name in placeholders], compression=0)
    for placeholder, raw in zip(placeholders, names, strict=True):
        name = placeholder.encode()
        for header, offset in ((b"PK\x03\x04", 30), (b"PK\x01\x02", 46)):
            at = -1
            while (at := data.find(header, at + 1)) >= 0:
                if data[at + offset : at + offset + len(name)] == name:
                    data = data[: at + offset] + raw + data[at + offset + len(raw) :]
    return data


def names_of(plan):
    return [entry["name"] for entry in plan["files"]]


@pytest.mark.parametrize(
    "names,charset",
    [
        (["日本語.txt", "写真/夏の海.jpg", "plain.txt"], "cp932"),
        (["カタカナ.txt"], "cp932"),
        (["père.txt", "Müller/Größe.doc", "château élevé.txt", "über.txt"], "cp437"),
        (["Año/niño.txt"], "cp437"),
        (["plain.txt"], "cp437"),
    ],
)
def test_legacy_names_are_read_with_the_charset_that_wrote_them(names, charset):
    raw = [name.encode(charset) for name in names]
    assert legacy_charset(raw) == charset
    assert [decode_name(name, charset) for name in raw] == names


def test_names_are_never_undecodable():
    everything = bytes(range(128, 256))
    assert len(decode_name(everything, "cp1252")) == 128
    assert decode_name("été".encode(), "cp932") == "été"
    assert decode_name("été".encode("cp1252"), "cp1252") == "été"


def test_zip_with_legacy_or_unmarked_unicode_names(tmp_path):
    path = tmp_path / "source.zip"
    path.write_bytes(raw_zip(["写真/夏の海.jpg".encode("cp932"), b"plain.txt"]))
    plan = zip_manifest(path, 1024, 1024**2)
    assert names_of(plan) == ["写真/夏の海.jpg", "plain.txt"]
    assert plan["charset"] == "cp932"
    path.write_bytes(raw_zip(["夏の海.jpg".encode(), "père.txt".encode("cp437")]))
    assert names_of(zip_manifest(path, 1024, 1024**2)) == ["夏の海.jpg", "père.txt"]


def test_windows_paths_and_spaces_become_ordinary_names(tmp_path):
    path = write_zip(
        tmp_path,
        [
            ("Docs\\", b""),
            ("Docs\\notes.txt", b"a"),
            ("Docs \\ report.pdf ", b"b"),
            (" a ", b"c"),
        ],
    )
    plan = zip_manifest(path, 1024, 1024**2)
    assert names_of(plan) == ["Docs/notes.txt", "Docs (1)/report.pdf", "a"]
    assert plan["folders"] == [("Docs",), ("Docs (1)",)]


def test_names_that_differ_only_in_case_are_numbered(tmp_path):
    entries = [
        ("Makefile", b"1"),
        ("makefile", b"2"),
        ("src/Main.c", b"3"),
        ("SRC/other.c", b"4"),
        ("SRC/sub/x", b"5"),
        ("src/main.c", b"6"),
        ("cafe\u0301", b"7"),
        ("caf\u00e9", b"8"),
        ("makefile (1)", b"9"),
        ("MAKEFILE/x", b"a"),
    ]
    plan = zip_manifest(write_zip(tmp_path, entries), 1024, 1024**2)
    assert names_of(plan) == [
        "Makefile",
        "makefile (1)",
        "src/Main.c",
        "SRC (1)/other.c",
        "SRC (1)/sub/x",
        "src/main (1).c",
        "caf\u00e9",
        "caf\u00e9 (1)",
        "makefile (1) (1)",
        "MAKEFILE (2)/x",
    ]
    # Checking the result again, as TGDrive does after extraction, changes nothing.
    again = Manifest(1024, 1024**2)
    for parts in plan["folders"]:
        again.add(
            "/".join(parts) + "/", directory=True, size=0, index=0, container="zip"
        )
    for entry in plan["files"]:
        again.add(
            entry["name"],
            directory=False,
            size=entry["size"],
            index=entry["index"],
            container="zip",
        )
    assert again.result() == {
        key: plan[key] for key in ("files", "folders", "size", "skipped")
    }


def test_available_name_keeps_the_extension_within_the_limit():
    used = {("a" * 251 + ".txt").casefold()}
    name = available_name("A" * 251 + ".txt", used)
    assert name == "A" * 247 + " (1).txt" and len(name) == 255
    assert available_name("folder.d", {"folder.d"}, folder=True) == "folder.d (1)"


def test_tar_names_keep_backslashes_out():
    manifest = Manifest(1024, 1024)
    with pytest.raises(WorkerError, match="unsafe"):
        manifest.add("a\\b", directory=False, size=1, index=0, container="tar")


async def extract(tmp_path, name, data):
    manager, ledger, _ = await manager_for(tmp_path)
    try:
        file = source(manager, ledger, name, data)
        job = await manager.start_extraction(
            path=manager.store.resolve_id(file["id"]),
            destination="/",
            folder_name="Unpacked",
        )
        await finish(job)
        assert job.status is TransferStatus.COMPLETED, job.error
        found = {}

        def visit(path, prefix):
            for row in manager.store.list_directory(path).values():
                child = manager.store.resolve_id(row["id"])
                if row["type"] == "folder":
                    visit(child, prefix + row["name"] + "/")
                else:
                    stored = manager.store.get_file(child)
                    message = ledger.messages[stored["message_id"]]
                    found[prefix + row["name"]] = message.content

        root = next(
            row
            for row in manager.store.list_directory("/").values()
            if row["name"] == "Unpacked"
        )
        visit(manager.store.resolve_id(root["id"]), "")
        return found
    finally:
        await dispose(manager)


async def test_windows_zip_is_extracted_with_readable_names(tmp_path):
    names = ["写真\\夏の海.jpg".encode("cp932"), b"Read me ", b"read me"]
    found = await extract(tmp_path, "windows.zip", raw_zip(names))
    assert set(found) == {"写真/夏の海.jpg", "Read me", "read me (1)"}
    assert found["Read me"] == b"b" * 8 and found["read me (1)"] == b"c" * 7


async def test_old_tar_is_extracted_with_readable_names(tmp_path):
    target = io.BytesIO()
    with tarfile.open(
        fileobj=target, mode="w", format=tarfile.GNU_FORMAT, encoding="cp1252"
    ) as archive:
        entry = tarfile.TarInfo("été/Größe.txt")
        entry.size = 5
        archive.addfile(entry, io.BytesIO(b"hello"))
    found = await extract(tmp_path, "old.tar", target.getvalue())
    assert found == {"été/Größe.txt": b"hello"}


def large_zip(names, *, comment=b""):
    target = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with ZipFile(target, "w") as archive:
            for name in names:
                archive.writestr(ZipInfo(name), b"x" * 1024**2)
            archive.comment = comment
    return target.getvalue()


def watch_reads(client, monkeypatch):
    reads = []
    stream = client.stream_media

    async def counted(message, *, offset, limit):
        async for data in stream(message, offset=offset, limit=limit):
            reads.append(len(data))
            yield data

    monkeypatch.setattr(client, "stream_media", counted)
    return reads


@pytest.mark.parametrize("names", [["a", "../b", "c"], ["a", "b", "b"]])
async def test_unusable_zip_is_refused_before_it_is_downloaded(
    tmp_path, monkeypatch, names
):
    monkeypatch.setattr(archives, "EARLY_CHECK_BYTES", 1024)
    manager, ledger, client = await manager_for(tmp_path)
    reads = watch_reads(client, monkeypatch)
    try:
        file = source(manager, ledger, "big.zip", large_zip(names))
        job = await manager.start_extraction(
            path=manager.store.resolve_id(file["id"]), destination="/", folder_name=None
        )
        await finish(job)
        assert job.status is TransferStatus.ERROR
        assert "unsafe" in job.error or "duplicate" in job.error
        assert not job.context.get("archive_downloaded")
        assert sum(reads) < 3 * 1024**2
        assert not list(manager.cache_dir.glob("archives/*/source.zip"))
    finally:
        await dispose(manager)


async def test_usable_zip_passes_the_early_check_and_is_extracted(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(archives, "EARLY_CHECK_BYTES", 1024)
    # The directory starts before this tail, so a second read is needed.
    monkeypatch.setattr(archives, "ZIP_TAIL_BYTES", 60)
    checked = []
    check = archives._check_zip_directory

    async def observed(manager, record, password):
        await check(manager, record, password)
        checked.append(record.context.get("archive_downloaded"))

    monkeypatch.setattr(archives, "_check_zip_directory", observed)
    found = await extract(tmp_path, "big.zip", large_zip(["a", "b"]))
    assert set(found) == {"a", "b"}
    assert checked == [None]


def test_partly_loaded_file_reads_only_what_it_has():
    data = zip_bytes([("a.txt", b"hello")], compression=0)
    whole = archives.PartlyLoadedFile(len(data))
    whole.load(0, data)
    assert names_of(archives.read_zip_manifest(whole, 1024, 1024)) == ["a.txt"]
    partial = archives.PartlyLoadedFile(len(data))
    partial.load(len(data) - 10, data[-10:])
    assert partial.seek(-4, 2) == len(data) - 4
    assert partial.read() == data[-4:]
    partial.seek(0)
    with pytest.raises(archives._MissingBytes) as missing:
        partial.read(5)
    assert (missing.value.start, missing.value.end) == (0, 5)
    with pytest.raises(OSError):
        partial.seek(-1)


def test_damaged_zip_directory_has_a_clear_error(tmp_path):
    path = tmp_path / "source.zip"
    path.write_bytes(raw_zip([b"\xff\xfe"]))
    data = bytearray(path.read_bytes())
    at = data.index(b"PK\x01\x02")
    data[at + 9] |= 0x08  # Claims Unicode for a name that is not.
    path.write_bytes(data)
    with pytest.raises(ArchiveError, match="damaged"):
        zip_manifest(path, 1024, 1024**2)

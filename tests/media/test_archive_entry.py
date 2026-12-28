"""One file is read out of a ZIP, also when whoever made the ZIP is hostile."""

import asyncio
import io
import random
import struct
import zlib
from zipfile import ZIP_BZIP2, ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import pytest

from tgdrive.media import archive_preview_worker as worker
from tgdrive.media.archive_entry import PIECE_BYTES, ArchiveEntry, read_entry
from tgdrive.media.archive_preview import parse_archive
from tgdrive.media.port import MediaInvalidError, MediaUnsupportedError

TEXT = b"A line of text that repeats.\n" * 4000


def make_zip(files, method=ZIP_DEFLATED):
    output = io.BytesIO()
    with ZipFile(output, "w", method) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return bytearray(output.getvalue())


def source(content):
    return worker.RemoteFile(
        len(content), lambda start, size: bytes(content[start : start + size])
    )


def locate(content, name):
    return ArchiveEntry.from_worker(
        worker.locate_entry(source(content), name), archive_size=len(content)
    )


async def blocks(data, size):
    for start in range(0, len(data), size):
        yield bytes(data[start : start + size])


async def extract(content, name, *, size=PIECE_BYTES):
    entry = locate(content, name)
    stored = content[entry.start : entry.start + entry.stored_size]
    return [piece async for piece in read_entry(entry, blocks(stored, size))]


@pytest.mark.asyncio
@pytest.mark.parametrize("method", [ZIP_STORED, ZIP_DEFLATED])
@pytest.mark.parametrize("size", [1, 7, PIECE_BYTES])
async def test_a_file_is_the_same_for_every_block_size(method, size):
    noise = random.Random(4).randbytes(3000)
    files = {"a/first.txt": TEXT[:3000], "noise.bin": noise, "empty.txt": b""}
    content = make_zip(files, method)
    for name, expected in files.items():
        assert b"".join(await extract(content, name, size=size)) == expected


@pytest.mark.asyncio
async def test_a_large_file_arrives_in_bounded_pieces():
    expected = bytes(12 * PIECE_BYTES + 5)
    pieces = await extract(make_zip({"zeros.bin": expected}), "zeros.bin")
    assert max(map(len, pieces)) <= PIECE_BYTES
    assert b"".join(pieces) == expected


@pytest.mark.asyncio
async def test_a_file_written_as_a_stream_or_as_zip64_opens():
    class Unseekable(io.BytesIO):
        def seekable(self):
            return False

        def tell(self):
            raise OSError

        def seek(self, *_):
            raise OSError

    output = Unseekable()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("stream.txt", TEXT)
    assert b"".join(await extract(output.getvalue(), "stream.txt")) == TEXT

    output = io.BytesIO()
    with (
        ZipFile(output, "w", ZIP_DEFLATED) as archive,
        archive.open("large.txt", "w", force_zip64=True) as file,
    ):
        file.write(TEXT)
    assert b"".join(await extract(output.getvalue(), "large.txt")) == TEXT


@pytest.mark.asyncio
async def test_the_isolated_process_finds_a_file_with_few_reads():
    content = make_zip({"big.bin": bytes(5 * PIECE_BYTES), "a.txt": TEXT}, ZIP_STORED)
    reads = []

    async def fetch(start, size):
        reads.append(size)
        return bytes(content[start : start + size])

    data = {"name": "files.zip", "size": len(content)}
    entry = ArchiveEntry.from_worker(
        await parse_archive(data, fetch, "a.txt"), archive_size=len(content)
    )
    assert content[entry.start : entry.start + entry.stored_size] == TEXT
    assert sum(reads) <= 2 * PIECE_BYTES
    with pytest.raises(MediaInvalidError, match="not in the ZIP"):
        await parse_archive(data, fetch, "missing.txt")
    content[content.index(b"PK\x01\x02") + 8] |= 1
    with pytest.raises(MediaUnsupportedError, match="password protected"):
        await parse_archive(data, fetch, "big.bin")


@pytest.mark.parametrize("name", ["folder/", "folder", "../a.txt", "A.TXT"])
def test_only_an_exact_file_name_opens(name):
    content = make_zip({"folder/": b"", "a.txt": TEXT})
    with pytest.raises(worker.ZipPreviewError, match="not in the ZIP"):
        locate(content, name)


def test_the_listing_says_which_files_cannot_open_alone(monkeypatch):
    monkeypatch.setattr(worker, "RATIO_FREE_BYTES", PIECE_BYTES)
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("fine.txt", TEXT)
        archive.writestr("bomb.bin", bytes(4 * PIECE_BYTES))
        archive.writestr("small-zeros.bin", bytes(PIECE_BYTES))
        archive.writestr("other.bz2", TEXT, compress_type=ZIP_BZIP2)
        archive.writestr("folder/", b"")
    content = output.getvalue()
    problems = {
        entry["name"]: entry.get("problem", "")
        for entry in worker.list_zip(source(content))["entries"]
    }
    assert "200 times" in problems.pop("bomb.bin")
    assert "compression" in problems.pop("other.bz2")
    assert not any(problems.values())
    for name in ("bomb.bin", "other.bz2"):
        with pytest.raises(worker.ZipUnsupportedError):
            locate(content, name)


@pytest.mark.parametrize("flag", [1, 1 << 5, 1 << 6, 1 << 13])
def test_encrypted_and_patched_files_are_refused(flag):
    content = make_zip({"a.txt": TEXT})
    struct.pack_into("<H", content, content.index(b"PK\x01\x02") + 8, flag)
    with pytest.raises(worker.ZipUnsupportedError):
        locate(content, "a.txt")


# Offsets in the header in front of the file: flags, method, CRC, stored size,
# size, and the first letter of the name.
@pytest.mark.parametrize("at", [0, 6, 8, 14, 18, 22, 30])
def test_a_header_that_contradicts_the_directory_is_refused(at):
    content = make_zip({"a.txt": TEXT, "b.txt": TEXT})
    content[content.rindex(b"PK\x03\x04") + at] ^= 1
    with pytest.raises(worker.ZipPreviewError, match="damaged"):
        locate(content, "b.txt")
    assert locate(content, "a.txt").size == len(TEXT)


def test_a_file_may_not_reach_into_the_next_one():
    """Overlapping files let a small ZIP hold an endless amount of data."""
    content = make_zip({"a.txt": TEXT, "b.txt": TEXT}, ZIP_STORED)
    for signature, at in ((b"PK\x03\x04", 18), (b"PK\x01\x02", 20)):
        start = content.index(signature) + at
        struct.pack_into("<2L", content, start, len(TEXT) + 40, len(TEXT) + 40)
    with pytest.raises(worker.ZipPreviewError, match="damaged"):
        locate(content, "a.txt")


def test_a_stored_file_has_one_size():
    content = make_zip({"a.txt": TEXT}, ZIP_STORED)
    for signature, at in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
        struct.pack_into("<L", content, content.index(signature) + at, 5)
    with pytest.raises(worker.ZipPreviewError, match="damaged"):
        locate(content, "a.txt")


def test_a_header_offset_outside_the_zip_is_refused():
    content = make_zip({"a.txt": TEXT})
    struct.pack_into("<L", content, content.index(b"PK\x01\x02") + 42, 2**31)
    with pytest.raises(worker.ZipPreviewError):
        locate(content, "a.txt")


def entry(content, stored, **changes):
    fields = {
        "name": "a.bin",
        "size": len(content),
        "stored_size": len(stored),
        "crc": zlib.crc32(content),
        "deflated": True,
        "start": 0,
    }
    return ArchiveEntry(**fields | changes)


def deflate(content):
    return zlib.compress(content, 9, -15)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored,changes",
    [
        (deflate(TEXT), {"crc": 1}),
        (deflate(TEXT), {"size": len(TEXT) - 1}),
        (deflate(TEXT), {"size": len(TEXT) + 1}),
        (deflate(TEXT), {"size": 0}),
        (deflate(TEXT)[:-4], {}),
        (deflate(TEXT) + b"more", {}),
        (b"\xff" * 40, {}),
        (b"", {}),
        (TEXT, {"deflated": False, "crc": 1}),
        (TEXT[:-1], {"deflated": False}),
        (TEXT + b"x", {"deflated": False}),
    ],
)
@pytest.mark.parametrize("size", [97, PIECE_BYTES])
async def test_a_damaged_file_never_arrives_with_its_full_length(stored, changes, size):
    declared = entry(TEXT, stored, **changes)
    received = 0
    with pytest.raises(MediaInvalidError, match="damaged"):
        async for piece in read_entry(declared, blocks(stored, size)):
            received += len(piece)
    assert received < max(1, declared.size)


@pytest.mark.asyncio
async def test_a_bomb_with_a_small_declared_size_stops_at_that_size():
    stored = deflate(bytes(64 * PIECE_BYTES))
    given = 0

    async def reads():
        nonlocal given
        for start in range(0, len(stored), 1024):
            given += 1
            yield stored[start : start + 1024]

    with pytest.raises(MediaInvalidError):
        async for _ in read_entry(entry(b"x" * 100, stored), reads()):
            pass
    assert given == 1


@pytest.mark.asyncio
async def test_stopping_early_closes_the_read_from_telegram():
    closed = asyncio.Event()

    async def reads():
        try:
            while True:
                yield bytes(PIECE_BYTES)
        finally:
            closed.set()

    size = 100 * PIECE_BYTES
    pieces = read_entry(entry(b"", b"", deflated=False, size=size), reads())
    assert len(await anext(pieces)) == PIECE_BYTES
    await pieces.aclose()
    assert closed.is_set()


@pytest.mark.parametrize(
    "changes",
    [{"start": -1}, {"size": True}, {"stored_size": 2000}, {"name": 5}, {"crc": None}],
)
def test_the_answer_of_the_isolated_process_is_checked(changes):
    content = make_zip({"a.txt": TEXT[:50]})
    result = worker.locate_entry(source(content), "a.txt")
    with pytest.raises(MediaInvalidError):
        ArchiveEntry.from_worker(result | changes, archive_size=len(content))
    del result["crc"]
    with pytest.raises(MediaInvalidError):
        ArchiveEntry.from_worker(result, archive_size=len(content))


def test_a_name_from_an_old_program_opens():
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr(ZipInfo("Xbersicht.txt"), TEXT)
    content = output.getvalue().replace(b"Xbersicht", b"\x9abersicht")
    assert locate(content, "Übersicht.txt").size == len(TEXT)

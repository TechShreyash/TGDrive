"""TAR, 7z and RAR open as a list, also when whoever made them is hostile."""

import bz2
import gzip
import io
import lzma
import random
import struct
import tarfile
import zlib
from compression import zstd

import libarchive
import pytest

from tests.support.book_samples import cbr
from tests.transfers.test_archive_formats import RAR5
from tgdrive.media import archive_headers as headers
from tgdrive.media.archive_entry import ArchiveEntry, read_entry
from tgdrive.media.archive_preview import MAX_READ, parse_archive
from tgdrive.media.port import MediaInvalidError, MediaUnsupportedError
from tgdrive.media.previews import describe_preview

BLOCK = headers.BLOCK
FILES = {"a/hello.txt": b"hello", "b\u00fc.txt": b"world" * 100, "empty.txt": b""}


def make_tar(files, *, extra=(), **options):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w", **options) as archive:
        for name, content in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(content)
            archive.addfile(item, io.BytesIO(content))
        for name, kind in extra:
            item = tarfile.TarInfo(name)
            item.type, item.linkname = kind, "/etc/passwd"
            archive.addfile(item)
    return output.getvalue()


def make_7z(tmp_path, files, options=""):
    path = tmp_path / "made.7z"
    with libarchive.file_writer(str(path), "7zip", options=options) as archive:
        for name, content in files.items():
            archive.add_file_from_memory(name, len(content), content)
    return path.read_bytes()


def rar4_file(name, content=b"x", *, flags=0, system=3, method=0x30, mode=0x81A4):
    fields = struct.pack(
        "<LLBLLBBHL",
        len(content),
        len(content),
        system,
        zlib.crc32(content),
        0,
        20,
        method,
        len(name),
        mode,
    )
    body = struct.pack("<BHH", 0x74, 0x8000 | flags, 32 + len(name)) + fields + name
    return struct.pack("<H", zlib.crc32(body) & 0xFFFF) + body + content


def rar4(*files, flags=0):
    main = struct.pack("<BHH", 0x73, flags, 13) + bytes(6)
    main = struct.pack("<H", zlib.crc32(main) & 0xFFFF) + main
    return b"Rar!\x1a\x07\x00" + main + b"".join(files)


def vint(value):
    output = bytearray()
    while value > 127:
        output.append(value & 127 | 128)
        value >>= 7
    return bytes([*output, value])


def rar5_block(body, content=b""):
    header = vint(len(body)) + body
    return struct.pack("<L", zlib.crc32(header)) + header + content


def rar5_file(name, content=b"x", *, extra=b"", method=0, flags=0, size=None):
    body = vint(2) + vint(flags | 2 | bool(extra))
    if extra:
        body += vint(len(extra))
    body += vint(len(content)) + vint(4) + vint(len(content) if size is None else size)
    body += vint(0) + struct.pack("<L", zlib.crc32(content)) + vint(method << 7)
    return rar5_block(body + vint(1) + vint(len(name)) + name + extra, content)


def rar5(*blocks, flags=0):
    main = rar5_block(vint(1) + vint(0) + vint(flags))
    return b"Rar!\x1a\x07\x01\x00" + main + b"".join(blocks)


def contents(content, container, compression=None):
    return headers.list_contents(
        io.BytesIO(content), len(content), container, compression
    )


def listed(content, container, compression=None):
    return {
        entry["name"]: entry
        for entry in headers.describe(contents(content, container, compression))[
            "entries"
        ]
    }


def stored_bytes(content, container, name):
    entry = headers.locate(contents(content, container), name)
    return content[entry["start"] : entry["start"] + entry["stored_size"]]


async def open_archive(name, content, entry=None, reads=None):
    async def fetch(start, size):
        if reads is not None:
            reads.append(size)
        return bytes(content[start : start + size])

    return await parse_archive({"name": name, "size": len(content)}, fetch, entry)


@pytest.mark.parametrize(
    "tar_format", [tarfile.USTAR_FORMAT, tarfile.GNU_FORMAT, tarfile.PAX_FORMAT]
)
def test_a_tar_lists_its_files_and_finds_their_bytes(tar_format):
    long = "folder/" * 12 + "n" * 60 + ".txt"
    files = {"./" + name: data for name, data in (FILES | {long: b"deep"}).items()}
    content = make_tar(
        files,
        extra=[
            ("./", tarfile.DIRTYPE),
            ("./docs", tarfile.DIRTYPE),
            ("./docs/", tarfile.DIRTYPE),
            ("./link", tarfile.SYMTYPE),
            ("./hard", tarfile.LNKTYPE),
            ("./pipe", tarfile.FIFOTYPE),
        ],
        format=tar_format,
    )
    entries = listed(content, "tar")
    assert list(entries) == [*FILES, long, "docs/", "link", "hard", "pipe"]
    assert entries["docs/"]["directory"]
    assert {name for name, entry in entries.items() if "problem" in entry} == {
        "link",
        "hard",
        "pipe",
    }
    assert not any("packed" in entry for entry in entries.values())
    for name, expected in (FILES | {long: b"deep"}).items():
        assert entries[name]["size"] == len(expected)
        assert stored_bytes(content, "tar", name) == expected
    for name in ("link", "hard", "pipe"):
        with pytest.raises(headers.ArchiveUnsupportedError):
            headers.locate(contents(content, "tar"), name)
    for name in ("docs/", "docs", "missing"):
        with pytest.raises(headers.ArchiveError, match="not in the archive"):
            headers.locate(contents(content, "tar"), name)


def test_an_old_tar_name_is_read_as_western_text():
    content = make_tar({"caf\u00e9.txt": b"x"}, encoding="cp1252", format=0)
    assert list(listed(content, "tar")) == ["caf\u00e9.txt"]


def test_a_sparse_tar_file_is_not_opened_in_pieces():
    item = tarfile.TarInfo("sparse.bin")
    item.type, item.size = tarfile.GNUTYPE_SPARSE, 512
    header = bytearray(item.tobuf(tarfile.GNU_FORMAT))
    header[386:410] = b"00000010000\x0000000001000\x00"  # One piece at 4096.
    header[483:495] = b"00000011000\x00"
    header[148:156] = b" " * 8
    header[148:156] = b"%06o\0 " % sum(header[:512])
    entries = listed(bytes(header) + bytes(512 + 1024), "tar")
    assert entries["sparse.bin"]["packed"]


@pytest.mark.parametrize(
    "suffix,compress",
    [
        ("gz", gzip.compress),
        ("bz2", bz2.compress),
        ("xz", lzma.compress),
        ("zst", zstd.compress),
    ],
)
@pytest.mark.asyncio
async def test_a_small_compressed_tar_is_listed_but_not_opened(suffix, compress):
    content = compress(make_tar(FILES))
    result = await open_archive("files.TAR." + suffix, content)
    assert [entry["name"] for entry in result["entries"]] == list(FILES)
    assert all(entry["packed"] for entry in result["entries"])
    assert "incomplete" not in result
    with pytest.raises(MediaUnsupportedError, match="Extract the archive"):
        await open_archive("files.tar." + suffix, content, "a/hello.txt")
    with pytest.raises(MediaInvalidError):
        await open_archive("files.tar." + suffix, content[: len(content) // 2])


@pytest.mark.asyncio
async def test_a_long_tar_shows_its_start_and_reads_no_more_than_the_limit():
    noise = random.Random(1).randbytes(BLOCK + 5)
    # Only the headers are read, and each one lies in a block of its own.
    content = make_tar({f"photo-{index:02}.jpg": noise for index in range(40)})
    reads = []
    result = await open_archive("photos.tar", content, reads=reads)
    assert sum(reads) <= MAX_READ
    assert result["incomplete"] is True
    assert 25 <= len(result["entries"]) < 40
    last = result["entries"][-1]["name"]
    place = ArchiveEntry.from_worker(
        await open_archive("photos.tar", content, last), archive_size=len(content)
    )
    assert content[place.start : place.start + place.stored_size] == noise
    with pytest.raises(MediaInvalidError, match="far enough"):
        await open_archive("photos.tar", content, "photo-39.jpg")

    packed = gzip.compress(content, 1)
    reads.clear()
    result = await open_archive("photos.tgz", packed, reads=reads)
    assert sum(reads) <= MAX_READ
    assert result["incomplete"] is True
    assert result["entries"]


@pytest.mark.asyncio
async def test_a_tar_that_unpacks_to_very_much_is_given_up():
    start = make_tar({"first.txt": b"x"})[:1024]
    item = tarfile.TarInfo("zeros.bin")
    item.size = 1 << 40
    head = start + item.tobuf(tarfile.GNU_FORMAT)
    # Each frame is a few bytes and unpacks to 64 MiB.
    bomb = zstd.compress(head) + zstd.compress(bytes(64 * BLOCK)) * 4000
    assert len(bomb) < 16 * BLOCK
    result = await open_archive("bomb.tar.zst", bomb)
    assert result["incomplete"] is True
    assert [entry["name"] for entry in result["entries"]] == ["first.txt", "zeros.bin"]


@pytest.mark.asyncio
async def test_a_dictionary_larger_than_the_memory_limit_is_refused():
    filters = [{"id": lzma.FILTER_LZMA2, "dict_size": 1 << 20}]
    content = bytearray(lzma.compress(make_tar(FILES), filters=filters))
    # The block header at byte 12 holds the dictionary size: ask for 1.5 GiB.
    assert content[14:16] == b"\x21\x01"
    content[16] = 37
    size = (content[12] + 1) * 4
    checksum = struct.pack("<L", zlib.crc32(content[12 : 12 + size - 4]))
    content[12 + size - 4 : 12 + size] = checksum
    with pytest.raises(MediaInvalidError, match="too much memory"):
        await open_archive("files.tar.xz", bytes(content))


@pytest.mark.parametrize("options", ["compression=store", "", "compression=lzma2"])
def test_a_7z_lists_its_files_and_opens_only_stored_ones(tmp_path, options):
    content = make_7z(tmp_path, FILES, options)
    entries = listed(content, "7zip")
    assert {name: entry["size"] for name, entry in entries.items()} == {
        name: len(data) for name, data in FILES.items()
    }
    stored = options == "compression=store"
    assert "packed" not in entries["empty.txt"]
    for name in ("a/hello.txt", "b\u00fc.txt"):
        assert ("packed" in entries[name]) is not stored
        if stored:
            assert stored_bytes(content, "7zip", name) == FILES[name]
            place = headers.locate(contents(content, "7zip"), name)
            assert place["crc"] == zlib.crc32(FILES[name])
        else:
            with pytest.raises(headers.ArchiveUnsupportedError, match="Extract"):
                headers.locate(contents(content, "7zip"), name)


def test_a_7z_with_links_and_folders(tmp_path):
    (tmp_path / "tree").mkdir()
    (tmp_path / "tree/link").symlink_to("/etc/passwd")
    (tmp_path / "tree/file.txt").write_bytes(b"text")
    path = tmp_path / "tree.7z"
    with libarchive.file_writer(str(path), "7zip") as archive:
        archive.add_files(str(tmp_path / "tree"), pathname="tree")
    entries = listed(path.read_bytes(), "7zip")
    assert entries["tree/"]["directory"]
    assert entries["tree/link"]["problem"] == headers.LINK
    assert entries["tree/file.txt"]["packed"]


@pytest.mark.asyncio
async def test_a_7z_listing_reads_only_its_end(tmp_path):
    noise = random.Random(2).randbytes(6 * BLOCK)
    content = make_7z(tmp_path, {"noise.bin": noise, "b.txt": b"b"})
    reads = []
    result = await open_archive("files.7z", content, reads=reads)
    assert [entry["name"] for entry in result["entries"]] == ["noise.bin", "b.txt"]
    assert sum(reads) <= 3 * BLOCK


def seven_with_header(header, *, body=b""):
    start = struct.pack("<QQL", len(body), len(header), zlib.crc32(header))
    return (
        b"7z\xbc\xaf\x27\x1c\0\4"
        + struct.pack("<L", zlib.crc32(start))
        + start
        + body
        + header
    )


def packed_header(coder, *, size=100, body=b"x" * 50):
    """A 7z whose headers are packed with ``coder``."""
    return seven_with_header(
        bytes([23, 6, 0, 1, 9, len(body), 0, 7, 11, 1, 0, 1])
        + coder
        + b"\x0c"
        + bytes([0xF0])
        + struct.pack("<L", size)
        + b"\0\0",
        body=body,
    )


def test_a_7z_with_locked_names_or_a_locked_file_says_so():
    aes = b"\x24\x06\xf1\x07\x01\x01\x00"
    with pytest.raises(headers.ArchiveUnsupportedError, match="password"):
        contents(packed_header(aes), "7zip")
    name = "a.txt\0".encode("utf-16-le")
    header = (
        bytes([1, 4, 6, 0, 1, 9, 16, 0, 7, 11, 1, 0, 1])
        + aes
        + bytes([12, 5, 0, 0, 5, 1, 17, len(name) + 1, 0])
        + name
        + b"\0\0"
    )
    content = seven_with_header(header, body=bytes(16))
    assert listed(content, "7zip")["a.txt"]["encrypted"]
    with pytest.raises(headers.ArchiveUnsupportedError, match="password"):
        headers.locate(contents(content, "7zip"), "a.txt")


@pytest.mark.parametrize(
    "header,reason",
    [
        (b"\x01\x05\xff" + b"\xff" * 8, "too many files"),
        (b"\x01\x04\x06\x00\xff" + b"\xff" * 8, "too many files"),
        (b"\x01\x04\x07\x0b\xc0\xff\xff", "too many files"),
        (b"\x01\x05\x01\x11\xff" + b"\xff" * 8, "damaged"),
        (b"\x01\x05\x01\x00", "damaged"),
        (b"\x01\x04\x07\x0b\x01\x00\x01\x11\x00\x02\x02", "damaged"),
        (b"\x05", "damaged"),
    ],
)
def test_a_7z_with_false_numbers_is_refused_at_once(header, reason):
    with pytest.raises(headers.ArchiveError, match=reason):
        contents(seven_with_header(header), "7zip")


def test_a_7z_cannot_unpack_to_large_headers():
    lzma2 = b"\x21\x21\x01\x28"  # A dictionary of 4 GiB.
    with pytest.raises(headers.ReadLimitError):
        contents(packed_header(lzma2, size=1 << 30), "7zip")
    with pytest.raises((headers.ArchiveError, lzma.LZMAError)):
        contents(packed_header(lzma2), "7zip")


def test_rar_lists_and_finds_stored_files():
    pages = listed(cbr(), "rar")
    assert list(pages) == ["2.png", "1.png"]
    assert stored_bytes(cbr(), "rar", "1.png").startswith(b"\x89PNG")
    assert stored_bytes(RAR5, "rar", "helloworld.txt") == (
        b"hello libarchive test suite!\n"
    )


def test_rar4_names_flags_and_blocks():
    # "Б.txt": one unit with the high byte, then four plain ones.
    unicode_name = (
        b"?.txt\0" + b"\x04" + bytes([0b01000000, 0x11, 46, 116, 120, 0, 116])
    )
    content = rar4(
        rar4_file(b"dir\\sub", b"", flags=0xE0),
        rar4_file(b"dir\\packed.txt", b"abc", method=0x33),
        rar4_file(unicode_name, b"text", flags=0x200),
        rar4_file(b"locked.txt", b"abc", flags=4),
        rar4_file(b"link", b"/etc/passwd", mode=0xA1FF),
    )
    entries = listed(content, "rar")
    assert list(entries) == [
        "dir/sub/",
        "dir/packed.txt",
        "\u0411.txt",
        "locked.txt",
        "link",
    ]
    assert entries["dir/packed.txt"]["packed"]
    assert entries["locked.txt"]["encrypted"]
    assert entries["link"]["problem"] == headers.LINK
    assert stored_bytes(content, "rar", "\u0411.txt") == b"text"


def test_rar5_names_flags_and_blocks():
    locked = vint(2) + vint(1) + vint(0)
    link = vint(2) + vint(5) + vint(1)
    content = rar5(
        rar5_file("dir/\u00fc.txt".encode(), b"text"),
        rar5_block(vint(3) + vint(2) + vint(5), b"notes"),
        rar5_file(b"packed.txt", b"abc", method=3),
        rar5_file(b"locked.txt", extra=locked),
        rar5_file(b"link", b"", extra=link),
        rar5_block(vint(5) + vint(0) + vint(0)),
        b"anything after the end",
    )
    entries = listed(content, "rar")
    assert list(entries) == ["dir/\u00fc.txt", "packed.txt", "locked.txt", "link"]
    assert stored_bytes(content, "rar", "dir/\u00fc.txt") == b"text"
    assert entries["packed.txt"]["packed"]
    assert entries["locked.txt"]["encrypted"]
    assert entries["link"]["problem"] == headers.LINK


@pytest.mark.parametrize(
    "content",
    [
        rar4(rar4_file(b"dir\\a.txt", b"abc"), rar4_file(b"b.txt", b"text")),
        rar5(
            rar5_file(b"dir/a.txt", b"abc"),
            rar5_file("\u00fc.txt".encode(), b"text"),
            rar5_block(vint(5) + vint(0) + vint(0)),
        ),
    ],
)
def test_the_rars_made_here_are_the_same_to_the_extractor(content):
    with libarchive.memory_reader(content) as archive:
        extracted = {
            str(entry.pathname).replace("\\", "/"): b"".join(entry.get_blocks())
            for entry in archive
        }
    assert len(extracted) == 2
    assert extracted == {
        name: stored_bytes(content, "rar", name) for name in listed(content, "rar")
    }


@pytest.mark.parametrize(
    "content,reason",
    [
        (rar4(flags=1), "Split"),
        (rar4(flags=0x80), "password"),
        (rar4(rar4_file(b"a", flags=2)), "Split"),
        (rar5(flags=1), "Split"),
        (rar5(rar5_file(b"a", flags=0x10)), "Split"),
        (b"Rar!\x1a\x07\x01\x00" + rar5_block(vint(4) + vint(0)), "password"),
        (rar4(rar4_file(b"a", b"abc")[:-1]), "damaged"),
        (rar5(rar5_file(b"a", b"abc")[:-1]), "damaged"),
        (rar4(b"\0\0\x7a\0\0\0\0"), "damaged"),
        (rar4() + bytes(7), "damaged"),
        (rar5() + bytes(20), "damaged"),
        (rar5()[:-1] + b"\x55", "damaged"),
        (b"Rar!\x1a\x07\x00", None),
        (b"not a RAR at all", "damaged"),
        (b"", "damaged"),
    ],
)
def test_split_locked_and_damaged_rars_say_so(content, reason):
    if reason is None:
        assert not listed(content, "rar")
        return
    with pytest.raises(headers.ArchiveError, match=reason):
        contents(content, "rar")


@pytest.mark.parametrize(
    "name", ["../a", "/etc/passwd", "a/../b", "a//b", "a\nb", "n" * 1025]
)
def test_unsafe_paths_and_repeated_files_are_refused(name):
    makers = {
        "tar": lambda *names: b"".join(make_tar({n: b"x"})[:1024] for n in names),
        "rar": lambda *names: rar5(*(rar5_file(n.encode()) for n in names)),
    }
    for container, make in makers.items():
        if container == "tar" and len(name) > 100:
            continue
        with pytest.raises(headers.ArchiveError, match="unsafe path"):
            contents(make(name), container)
        with pytest.raises(headers.ArchiveError, match="twice"):
            contents(make("a", "a"), container)


@pytest.mark.parametrize("container", ["tar", "rar"])
def test_a_list_stops_at_ten_thousand_entries(container):
    names = [f"f{index}" for index in range(headers.MAX_ENTRIES + 1)]
    content = (
        make_tar(dict.fromkeys(names, b""))
        if container == "tar"
        else rar5(*(rar5_file(name.encode()) for name in names))
    )
    result = contents(content, container)
    assert len(result.entries) == headers.MAX_ENTRIES
    assert not result.complete


def test_no_change_of_bytes_escapes_the_known_errors(tmp_path):
    """Random damage gives a list or an error, never a hang or a wild range."""
    noise = random.Random(3)
    samples = [
        ("tar", make_tar(FILES)),
        ("7zip", make_7z(tmp_path, FILES)),
        ("7zip", make_7z(tmp_path, FILES, "compression=store")),
        ("rar", rar4(rar4_file(b"a", b"abc"), rar4_file(b"b", flags=0x200))),
        ("rar", rar5(rar5_file(b"a", b"abc"), rar5_file(b"b"))),
    ]
    for container, original in samples:
        for _ in range(300):
            content = bytearray(original)
            for _ in range(noise.randint(1, 4)):
                content[noise.randrange(len(content))] = noise.randrange(256)
            if container == "7zip":
                # Repair the checksums, so that the damage reaches the parser.
                offset, length = struct.unpack_from("<QQ", content, 12)
                if 32 + offset + length > len(content):
                    continue
                header = content[32 + offset : 32 + offset + length]
                struct.pack_into("<L", content, 28, zlib.crc32(header))
                struct.pack_into("<L", content, 8, zlib.crc32(content[12:32]))
            try:
                found = contents(bytes(content), container)
            except ValueError, tarfile.TarError, lzma.LZMAError, OSError:
                continue
            for entry in found.entries.values():
                assert entry.start >= 0 and entry.size >= 0


@pytest.mark.asyncio
async def test_a_file_without_a_checksum_still_needs_its_full_length():
    async def blocks(data):
        yield data

    entry = ArchiveEntry("a", 5, 5, None, False, 0)
    assert [piece async for piece in read_entry(entry, blocks(b"hello"))] == [b"hello"]
    with pytest.raises(MediaInvalidError, match="damaged"):
        [piece async for piece in read_entry(entry, blocks(b"hell"))]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,kind",
    [
        ("a.7z", "archive"),
        ("a.RAR", "archive"),
        ("a.tar", "archive"),
        ("a.tar.gz", "archive"),
        ("a.tzst", "archive"),
        ("a.gz", "unsupported"),
        ("notes.xz", "unsupported"),
    ],
)
async def test_archives_have_a_viewer_and_lone_compressed_files_do_not(name, kind):
    result = await describe_preview(
        pool=None,
        channel_id=-100,
        message_id=1,
        file_name=name,
        size=5_000_000_000,
        path="/id",
        auth=None,
    )
    assert result["kind"] == kind

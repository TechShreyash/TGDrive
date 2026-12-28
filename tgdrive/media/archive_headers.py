"""List the files in a TAR, 7z or RAR from its headers, without unpacking it.

Only the isolated preview process uses this. A TAR or RAR has no table of contents:
one header follows the other, with the files in between, so the list can end early
at a read limit. A 7z keeps all of its headers at the end.
"""

from __future__ import annotations

import lzma
import struct
import tarfile
import time
import zlib
from dataclasses import dataclass, field
from tarfile import (
    InvalidHeaderError,  # pyright: ignore[reportAttributeAccessIssue]
    TruncatedHeaderError,  # pyright: ignore[reportAttributeAccessIssue]
)
from typing import Any, Protocol

from tgdrive.transfers.archive_names import decode_name
from tgdrive.transfers.archive_worker import compression_opener

BLOCK = 1024 * 1024
MAX_ENTRIES = 10000
MAX_SIZE = 2**53 - 1  # The largest whole number a browser can show.
MAX_PACKED_HEADERS = 2 * BLOCK
MAX_HEADERS = 8 * BLOCK
# Below the hard limit of the process, so that a short list beats an error.
UNPACK_CPU_SECONDS = 6

DAMAGED = "This archive is damaged. Download it instead."
SPLIT = "Split archives cannot be opened here. Download the parts instead."
LOCKED = "This archive is password protected. Download it to open it."
LOCKED_FILE = "This file is password protected. Download the archive to open it."
PACKED = "This file is compressed. Extract the archive to open it."
LINK = "This is a link, not a file."
SPECIAL = "This is a special file without content."

AES = bytes.fromhex("06f10701")
COPY, LZMA1, LZMA2 = b"\x00", b"\x03\x01\x01", b"\x21"


class Readable(Protocol):
    def read(self, amount: int, /) -> bytes: ...


class Source(Readable, Protocol):
    def seek(self, offset: int, /) -> int: ...


class ArchiveError(ValueError):
    pass


class ArchiveUnsupportedError(ArchiveError):
    """The archive is readable, but this part of it cannot be opened."""


class ReadLimitError(ArchiveError):
    """Listing more would take too much data, time or memory."""


@dataclass(slots=True)
class Entry:
    name: str
    size: int
    directory: bool = False
    encrypted: bool = False
    problem: str | None = None
    start: int = 0
    crc: int | None = None


class Contents:
    """Entries with checked, unique names, up to a fixed number."""

    def __init__(self) -> None:
        self.entries: dict[str, Entry] = {}
        self.complete = True

    def add(self, entry: Entry) -> None:
        name = entry.name.rstrip("/") if entry.directory else entry.name
        while name.startswith("./"):
            name = name[2:]
        if entry.directory and name in {"", "."}:
            return
        if (
            not name
            or len(name) >= 1024
            or "\\" in name
            or any(ord(character) < 32 for character in name)
            or any(part in {"", ".", ".."} for part in name.split("/"))
        ):
            raise ArchiveError("This archive contains an unsafe path.")
        entry.name = name + "/" if entry.directory else name
        if entry.name in self.entries:
            if entry.directory:
                return
            raise ArchiveError("This archive contains the same file twice.")
        if not 0 <= entry.size <= MAX_SIZE:
            raise ArchiveError(DAMAGED)
        if len(self.entries) >= MAX_ENTRIES:
            raise ReadLimitError("This archive has too many files for the preview.")
        self.entries[entry.name] = entry


class _Fields:
    """Numbers from a header; reading beyond its end means damage."""

    def __init__(self, data: bytes, position: int = 0) -> None:
        self.data, self.position = data, position

    def __bool__(self) -> bool:
        return self.position < len(self.data)

    def take(self, count: int) -> bytes:
        end = self.position + count
        if end > len(self.data):
            raise ArchiveError(DAMAGED)
        result = self.data[self.position : end]
        self.position = end
        return result

    def integer(self, count: int) -> int:
        return int.from_bytes(self.take(count), "little")

    def vint(self) -> int:
        """A RAR5 number: seven bits in each byte, the lowest first."""
        result = 0
        for shift in range(0, 70, 7):
            byte = self.integer(1)
            result |= (byte & 127) << shift
            if byte < 128:
                return result
        raise ArchiveError(DAMAGED)

    def number(self) -> int:
        """A 7z number: the first byte says how many bytes follow."""
        first = self.integer(1)
        follow = 0
        while follow < 8 and first & (128 >> follow):
            follow += 1
        high = first & (127 >> follow)
        return self.integer(follow) | high << (8 * follow)

    def count(self, maximum: int = MAX_ENTRIES) -> int:
        result = self.number()
        if result > maximum:
            raise ReadLimitError("This archive has too many files for the preview.")
        return result

    def expect(self, value: int) -> None:
        if self.integer(1) != value:
            raise ArchiveError(DAMAGED)

    def bits(self, count: int) -> list[bool]:
        data = self.take((count + 7) // 8)
        return [bool(data[at // 8] & (128 >> at % 8)) for at in range(count)]

    def defined(self, count: int) -> list[bool]:
        return [True] * count if self.integer(1) else self.bits(count)

    def checksums(self, count: int) -> list[int | None]:
        return [self.integer(4) if known else None for known in self.defined(count)]


def _read(source: Source, start: int, count: int) -> bytes:
    source.seek(start)
    data = source.read(count)
    if len(data) != count:
        raise ArchiveError(DAMAGED)
    return data


class _Header(tarfile.TarInfo):
    """tarfile ends a list quietly at a damaged header. Report it instead."""

    @classmethod
    def fromtarfile(cls, tarfile: tarfile.TarFile) -> _Header:
        try:
            return super().fromtarfile(tarfile)
        except (InvalidHeaderError, TruncatedHeaderError) as error:
            raise ArchiveError(DAMAGED) from error


class _Unpacked:
    """The TAR inside a compressed file, as long as that is not too much work."""

    def __init__(self, stream: Readable) -> None:
        self.stream = stream

    def read(self, count: int) -> bytes:
        if time.process_time() > UNPACK_CPU_SECONDS:
            raise ReadLimitError("This archive takes too long to list.")
        return self.stream.read(count)


def _list_tar(source: Source, compression: str | None, contents: Contents) -> None:
    unpacked: Any = source
    if compression:
        opener: Any = compression_opener(compression)
        unpacked = _Unpacked(opener(source, "rb"))
    with tarfile.open(
        fileobj=unpacked,
        mode="r|" if compression else "r:",
        bufsize=BLOCK,
        tarinfo=_Header,
        encoding="utf-8",
        errors="surrogateescape",
    ) as archive:
        for item in archive:
            raw = item.name.encode("utf-8", "surrogateescape")
            entry = Entry(decode_name(raw, "cp1252"), 0)
            if item.isdir():
                entry.directory = True
            elif item.issym() or item.islnk():
                entry.problem = LINK
            elif not item.isreg():
                entry.problem = SPECIAL
            else:
                entry.size, entry.start = item.size, item.offset_data
                if compression or item.issparse():
                    entry.problem = PACKED
            contents.add(entry)


def _list_rar4(source: Source, size: int, contents: Contents) -> None:
    position = 7
    while position < size:
        checksum, kind, flags, length = struct.unpack(
            "<HBHH", _read(source, position, 7)
        )
        if length < 7 or (position == 7 and kind != 0x73):
            raise ArchiveError(DAMAGED)
        header = _read(source, position, length)
        fields = _Fields(header, 7)
        if kind == 0x7B:
            return
        if kind == 0x73:
            if flags & 0x80:
                raise ArchiveUnsupportedError(LOCKED)
            if flags & 1:
                raise ArchiveUnsupportedError(SPLIT)
        # A service block (0x7A) has the fields of a file, but is none.
        described = kind in {0x74, 0x7A}
        stored = fields.integer(4) if flags & 0x8000 or described else 0
        position += length
        if not described:
            position += stored
            continue
        # The checksum leaves out the comments that very old programs wrote.
        if not flags & 8 and zlib.crc32(header[2:]) & 0xFFFF != checksum:
            raise ArchiveError(DAMAGED)
        unpacked, system, crc, _time, _version, method, name_length, mode = (
            struct.unpack("<LBLLBBHL", fields.take(21))
        )
        if flags & 0x100:
            stored |= fields.integer(4) << 32
            unpacked |= fields.integer(4) << 32
        name = fields.take(name_length)
        body = position
        position += stored
        if kind != 0x74:
            continue
        if flags & 3:
            raise ArchiveUnsupportedError(SPLIT)
        entry = Entry(_rar4_name(name, bool(flags & 0x200)).replace("\\", "/"), 0)
        if flags & 0xE0 == 0xE0:
            entry.directory = True
        elif system == 3 and mode & 0xF000 == 0xA000:
            entry.problem = LINK
        else:
            entry.size, entry.start, entry.crc = unpacked, body, crc
            entry.encrypted = bool(flags & 4)
            if method != 0x30 or stored != unpacked:
                entry.problem = PACKED
        contents.add(entry)
    if position > size:
        raise ArchiveError(DAMAGED)


def _rar4_name(raw: bytes, has_unicode: bool) -> str:
    plain, separator, coded = raw.partition(b"\0")
    if not has_unicode or not separator:
        return decode_name(plain, "cp1252")
    # The second form gives the UTF-16 name as differences from the first.
    fields = _Fields(coded)
    high = fields.integer(1) << 8
    units: list[int] = []
    while fields:
        flags = fields.integer(1)
        for shift in (6, 4, 2, 0):
            if not fields:
                break
            kind = flags >> shift & 3
            if kind == 0:
                units.append(fields.integer(1))
            elif kind == 1:
                units.append(fields.integer(1) | high)
            elif kind == 2:
                units.append(fields.integer(2))
            else:
                count = fields.integer(1)
                add = fields.integer(1) if count & 128 else None
                for _ in range((count & 127) + 2):
                    if len(units) >= len(plain):
                        raise ArchiveError(DAMAGED)
                    unit = plain[len(units)]
                    units.append(unit if add is None else (unit + add & 255) | high)
    return struct.pack(f"<{len(units)}H", *units).decode("utf-16-le")


def _list_rar5(source: Source, size: int, contents: Contents) -> None:
    position = 8
    while position < size:
        start = _read(source, position, min(7, size - position))
        fields = _Fields(start, 4)
        length = fields.vint()
        header = _read(source, position + 4, fields.position - 4 + length)
        if zlib.crc32(header) != int.from_bytes(start[:4], "little"):
            raise ArchiveError(DAMAGED)
        fields = _Fields(header, fields.position - 4)
        kind, flags = fields.vint(), fields.vint()
        extra = fields.vint() if flags & 1 else 0
        stored = fields.vint() if flags & 2 else 0
        if kind == 5:
            return
        if kind == 4:
            raise ArchiveUnsupportedError(LOCKED)
        if position == 8 and kind != 1:
            raise ArchiveError(DAMAGED)
        if kind == 1 and fields.vint() & 1:
            raise ArchiveUnsupportedError(SPLIT)
        body = position + 4 + len(header)
        position = body + stored
        if position > size or extra > len(header):
            raise ArchiveError(DAMAGED)
        if kind != 2:
            continue
        if flags & 0x18:
            raise ArchiveUnsupportedError(SPLIT)
        details, unpacked, _mode = fields.vint(), fields.vint(), fields.vint()
        if details & 2:
            fields.take(4)
        crc = fields.integer(4) if details & 4 else None
        method, _system = fields.vint() >> 7 & 7, fields.vint()
        name = decode_name(fields.take(fields.vint()), "cp1252")
        records = {}
        extras = _Fields(header, len(header) - extra)
        while extras:
            record = _Fields(extras.take(extras.vint()))
            records[record.vint()] = record
        entry = Entry(name.replace("\\", "/"), 0, encrypted=1 in records)
        if details & 1:
            entry.directory, entry.encrypted = True, False
        elif 5 in records:
            entry.problem = LINK
        elif details & 8:
            entry.problem = PACKED  # Its size was unknown when it was written.
        else:
            entry.size, entry.start, entry.crc = unpacked, body, crc
            if method or stored != unpacked:
                entry.problem = PACKED
        contents.add(entry)


@dataclass(slots=True)
class _Folder:
    """Files that a 7z compressed as one stream, and how."""

    coders: list[tuple[bytes, bytes]]
    packs: int
    outputs: int
    main: int
    size: int = 0
    crc: int | None = None
    start: int = 0
    stored: int = 0
    files: list[tuple[int, int | None]] = field(default_factory=list)

    @classmethod
    def read(cls, fields: _Fields) -> _Folder:
        coders = []
        inputs = outputs = 0
        for _ in range(fields.count(32)):
            flags = fields.integer(1)
            coder = fields.take(flags & 15)
            more_in, more_out = (
                (fields.count(32), fields.count(32)) if flags & 16 else (1, 1)
            )
            inputs, outputs = inputs + more_in, outputs + more_out
            coders.append((coder, fields.take(fields.number()) if flags & 32 else b""))
        # Every output but one goes into another coder; that one is the content.
        bound = {(fields.number(), fields.number())[1] for _ in range(outputs - 1)}
        free = [index for index in range(outputs) if index not in bound]
        packs = inputs - (outputs - 1)
        if len(free) != 1 or packs < 1:
            raise ArchiveError(DAMAGED)
        if packs > 1:
            for _ in range(packs):
                fields.number()
        return cls(coders, packs, outputs, free[0])

    @property
    def encrypted(self) -> bool:
        return any(coder == AES for coder, _ in self.coders)

    @property
    def plain(self) -> bool:
        """Whether the content lies in the archive as it is."""
        return [c for c, _ in self.coders] == [COPY] and self.stored == self.size


def _read_streams(fields: _Fields) -> list[_Folder]:
    """Where the compressed streams lie, and which file sizes each one holds."""
    position, sizes, folders = 32, [], []
    kind = fields.integer(1)
    if kind == 6:
        position += fields.number()
        count = fields.count(4 * MAX_ENTRIES)
        kind = fields.integer(1)
        if kind == 9:
            sizes = [fields.number() for _ in range(count)]
            kind = fields.integer(1)
        if kind == 10:
            fields.checksums(count)
            kind = fields.integer(1)
        if kind:
            raise ArchiveError(DAMAGED)
        kind = fields.integer(1)
    if kind == 7:
        fields.expect(11)
        count = fields.count()
        fields.expect(0)
        folders = [_Folder.read(fields) for _ in range(count)]
        fields.expect(12)
        for folder in folders:
            folder.size = [fields.number() for _ in range(folder.outputs)][folder.main]
        kind = fields.integer(1)
        if kind == 10:
            for folder, crc in zip(folders, fields.checksums(count), strict=True):
                folder.crc = crc
            kind = fields.integer(1)
        if kind:
            raise ArchiveError(DAMAGED)
        kind = fields.integer(1)
    used = 0
    for folder in folders:
        streams = sizes[used : used + folder.packs]
        used += folder.packs
        if len(streams) != folder.packs:
            raise ArchiveError(DAMAGED)
        folder.start, folder.stored = position, sum(streams)
        position += folder.stored
        folder.files = [(folder.size, folder.crc)]
    if kind == 8:
        _read_file_sizes(fields, folders)
        kind = fields.integer(1)
    if kind:
        raise ArchiveError(DAMAGED)
    return folders


def _read_file_sizes(fields: _Fields, folders: list[_Folder]) -> None:
    kind = fields.integer(1)
    counts = [1] * len(folders)
    if kind == 13:
        counts = [fields.count() for _ in folders]
        kind = fields.integer(1)
    if sum(counts) > MAX_ENTRIES:
        raise ReadLimitError("This archive has too many files for the preview.")
    listed = kind == 9
    unknown = 0
    for folder, count in zip(folders, counts, strict=True):
        if count == 1:
            unknown += folder.crc is None
            continue
        if count > 1 and not listed:
            raise ArchiveError(DAMAGED)
        sizes = [fields.number() for _ in range(count - 1)]
        if count:
            sizes.append(folder.size - sum(sizes))
        if any(size < 0 for size in sizes):
            raise ArchiveError(DAMAGED)
        folder.files = [(size, None) for size in sizes]
        unknown += count
    if listed:
        kind = fields.integer(1)
    if kind == 10:
        checksums = iter(fields.checksums(unknown))
        for folder in folders:
            if len(folder.files) != 1 or folder.crc is None:
                folder.files = [(size, next(checksums)) for size, _ in folder.files]
        kind = fields.integer(1)
    if kind:
        raise ArchiveError(DAMAGED)


def _unpack_headers(source: Source, folders: list[_Folder]) -> bytes:
    if len(folders) != 1:
        raise ArchiveError(DAMAGED)
    folder = folders[0]
    if folder.encrypted:
        raise ArchiveUnsupportedError(LOCKED)
    if folder.stored > MAX_PACKED_HEADERS or folder.size > MAX_HEADERS:
        raise ReadLimitError("This archive has too many files for the preview.")
    data = _read(source, folder.start, folder.stored)
    coder, settings = folder.coders[0]
    if len(folder.coders) != 1 or coder not in {COPY, LZMA1, LZMA2}:
        raise ArchiveUnsupportedError(
            "This archive uses a compression that cannot be opened here. "
            "Download it instead."
        )
    if coder != COPY:
        # Nothing refers further back than the whole output, whatever size of
        # dictionary the archive asks for.
        options: dict[str, Any] = {
            "id": lzma.FILTER_LZMA2,
            "dict_size": max(4096, folder.size),
        }
        if coder == LZMA1:
            rest, options["lc"] = divmod(_Fields(settings).integer(1), 9)
            options["pb"], options["lp"] = divmod(rest, 5)
            options["id"] = lzma.FILTER_LZMA1
        data = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[options]).decompress(
            data, folder.size
        )
    if len(data) != folder.size or folder.crc not in {None, zlib.crc32(data)}:
        raise ArchiveError(DAMAGED)
    return data


def _list_7z(source: Source, size: int, contents: Contents) -> None:
    start = _Fields(_read(source, 0, 32), 8)
    checksum = start.integer(4)
    offset, length, header_checksum = (
        start.integer(8),
        start.integer(8),
        start.integer(4),
    )
    if zlib.crc32(start.data[12:]) != checksum or 32 + offset + length > size:
        raise ArchiveError(DAMAGED)
    if not length:
        return
    if length > MAX_HEADERS:
        raise ReadLimitError("This archive has too many files for the preview.")
    header = _read(source, 32 + offset, length)
    if zlib.crc32(header) != header_checksum:
        raise ArchiveError(DAMAGED)
    fields = _Fields(header)
    kind = fields.integer(1)
    # 7-Zip packs the headers once.
    if kind == 23:
        fields = _Fields(_unpack_headers(source, _read_streams(fields)))
        kind = fields.integer(1)
    if kind != 1:
        raise ArchiveError(DAMAGED)
    kind = fields.integer(1)
    if kind == 2:
        while fields.integer(1):
            fields.take(fields.number())
        kind = fields.integer(1)
    if kind == 3:
        _read_streams(fields)
        kind = fields.integer(1)
    folders = []
    if kind == 4:
        folders = _read_streams(fields)
        kind = fields.integer(1)
    if kind == 5:
        _read_7z_files(fields, folders, contents)
        kind = fields.integer(1)
    if kind:
        raise ArchiveError(DAMAGED)


def _read_7z_files(fields: _Fields, folders: list[_Folder], contents: Contents) -> None:
    count = fields.count()
    without_content = [False] * count
    empty_files: list[bool] = []
    names: list[str] = []
    modes = [0] * count
    while kind := fields.integer(1):
        values = _Fields(fields.take(fields.number()))
        if kind == 14:
            without_content = values.bits(count)
        elif kind == 15:
            empty_files = values.bits(sum(without_content))
        elif kind == 17:
            values.expect(0)
            names = values.data[1:].decode("utf-16-le").split("\0")
        elif kind == 21:
            defined = values.defined(count)
            values.expect(0)
            modes = [values.integer(4) if known else 0 for known in defined]
    if len(names) < count:
        raise ArchiveError(DAMAGED)
    placed = (
        (folder, offset, size, crc)
        for folder in folders
        for offset, (size, crc) in _offsets(folder)
    )
    hollow = iter(empty_files)
    for name, mode, empty in zip(names, modes, without_content, strict=False):
        entry = Entry(name.replace("\\", "/"), 0)
        if empty:
            entry.directory = not next(hollow, False)
        else:
            folder, offset, entry.size, entry.crc = next(placed, (None, 0, 0, None))
            if folder is None:
                raise ArchiveError(DAMAGED)
            entry.start = folder.start + offset
            entry.encrypted = folder.encrypted
            if not folder.plain:
                entry.problem = PACKED
            # The upper half holds the Unix mode when bit 15 is set.
            if mode & 0x8000 and mode >> 16 & 0xF000 == 0xA000:
                entry.problem = LINK
        contents.add(entry)


def _offsets(folder: _Folder):
    offset = 0
    for size, crc in folder.files:
        yield offset, (size, crc)
        offset += size


def list_contents(
    source: Source, size: int, container: str, compression: str | None
) -> Contents:
    contents = Contents()
    try:
        if container == "tar":
            _list_tar(source, compression, contents)
        else:
            start = _read(source, 0, min(8, size))
            if container == "7zip" and start.startswith(b"7z\xbc\xaf\x27\x1c"):
                _list_7z(source, size, contents)
            elif container == "rar" and start.startswith(b"Rar!\x1a\x07\x00"):
                _list_rar4(source, size, contents)
            elif container == "rar" and start == b"Rar!\x1a\x07\x01\x00":
                _list_rar5(source, size, contents)
            else:
                raise ArchiveError(DAMAGED)
    except ReadLimitError:
        if not contents.entries:
            raise
        contents.complete = False
    return contents


def describe(contents: Contents) -> dict[str, Any]:
    entries = []
    for item in contents.entries.values():
        entry: dict[str, Any] = {
            "name": item.name,
            "directory": item.directory,
            "size": item.size,
            "encrypted": item.encrypted,
        }
        if problem := LOCKED_FILE if item.encrypted else item.problem:
            entry["problem"] = problem
            if problem == PACKED:
                entry["packed"] = True
        entries.append(entry)
    result = {"kind": "archive", "entries": entries}
    return result if contents.complete else result | {"incomplete": True}


def locate(contents: Contents, name: str) -> dict[str, Any]:
    """Where the bytes of one file lie."""
    item = contents.entries.get(name)
    if item is None and not contents.complete:
        raise ArchiveError(
            "The server could not read far enough into this archive. "
            "Try again, or download it."
        )
    if item is None or item.directory:
        raise ArchiveError("This file is not in the archive. Reopen the archive.")
    if problem := LOCKED_FILE if item.encrypted else item.problem:
        raise ArchiveUnsupportedError(problem)
    return {
        "kind": "entry",
        "name": item.name,
        "size": item.size,
        "stored_size": item.size,
        "crc": item.crc,
        "deflated": False,
        "start": item.start if item.size else 0,
    }

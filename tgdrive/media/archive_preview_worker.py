"""List archives in an isolated process without extracting files."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import struct
import sys
import time
from collections import OrderedDict
from typing import Any
from zipfile import ZipFile, ZipInfo

from tgdrive.media.archive_headers import (
    BLOCK,
    MAX_ENTRIES,
    ReadLimitError,
    describe,
    list_contents,
    locate,
)
from tgdrive.media.archive_headers import (
    ArchiveError as ZipPreviewError,
)
from tgdrive.media.archive_headers import (
    ArchiveUnsupportedError as ZipUnsupportedError,
)

MAX_READ = 32 * BLOCK
# Shorter than the 45 seconds that TGDrive waits, so that a list that ends early
# still arrives.
MAX_SECONDS = 30
# Enough for the largest dictionary of xz -9, and near what TGDrive reserves.
MAX_DATA_BYTES = 112 * BLOCK


# A file beyond this size may not expand to more than 200 times its stored size.
RATIO_FREE_BYTES = 64 * BLOCK
MAX_RATIO = 200
STORED, DEFLATED = 0, 8
ENCRYPTED_FLAGS = 1 | 1 << 6 | 1 << 13
SIZES_FOLLOW_FLAG = 1 << 3
PATCH_FLAG = 1 << 5
UTF8_FLAG = 1 << 11
DAMAGED_ENTRY = "This file is damaged inside the ZIP. Download the ZIP instead."


def safe_name(name):
    if (
        not isinstance(name, str)
        or not name
        or len(name) > 1024
        or name.startswith("/")
        or "\\" in name
        or any(ord(c) < 32 for c in name)
    ):
        raise ZipPreviewError("This ZIP contains an invalid resource path.")
    if any(p in {"..", "."} for p in name.split("/")):
        raise ZipPreviewError("This ZIP contains an unsafe resource path.")
    return name


class RemoteFile(io.RawIOBase):
    def __init__(self, size, fetch, *, maximum=MAX_READ):
        self.size, self.fetch, self.pos = size, fetch, 0
        self.maximum = maximum
        self.cache = OrderedDict()
        self.used = 0
        self.deadline = time.monotonic() + MAX_SECONDS

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        value = (
            offset
            if whence == 0
            else self.pos + offset
            if whence == 1
            else self.size + offset
            if whence == 2
            else -1
        )
        if not 0 <= value <= self.size:
            raise ZipPreviewError("This archive is damaged. Download it instead.")
        self.pos = value
        return value

    def read(self, amount=-1):
        if amount is None or amount < 0:
            amount = self.size - self.pos
        if amount > self.maximum:
            raise ReadLimitError(
                "This archive needs too much data for a selective preview. "
                "Download it instead."
            )
        end = min(self.size, self.pos + amount)
        output = bytearray()
        while self.pos < end:
            block = self.pos // BLOCK
            if block not in self.cache:
                count = min(BLOCK, self.size - block * BLOCK)
                if self.used + count > self.maximum:
                    raise ReadLimitError(
                        f"This archive needs more than {self.maximum // BLOCK} MiB "
                        "to list its contents. "
                        "Download it instead."
                    )
                if time.monotonic() > self.deadline:
                    raise ReadLimitError(
                        "This archive took too long to read. Try again, or download it."
                    )
                data = self.fetch(block * BLOCK, count)
                if len(data) != count:
                    raise ZipPreviewError("The archive ended before its stated length.")
                self.used += count
                self.cache[block] = data
                while len(self.cache) > 4:
                    self.cache.popitem(last=False)
            self.cache.move_to_end(block)
            chunk = self.cache[block][
                self.pos % BLOCK : min(BLOCK, end - block * BLOCK)
            ]
            output.extend(chunk)
            self.pos += len(chunk)
        return bytes(output)

    def readinto(self, target):
        data = self.read(len(target))
        target[: len(data)] = data
        return len(data)


def open_zip(source):
    # Bound the directory before ZipFile allocates one object per entry.
    tail_size = min(source.size, 65557)
    source.seek(source.size - tail_size)
    tail = source.read(tail_size)
    at = tail.rfind(b"PK\x05\x06")
    if at < 0 or len(tail) - at < 22:
        raise ZipPreviewError("This is not a readable ZIP archive.")
    _, disk, cd_disk, disk_count, count, length, offset, comment = struct.unpack_from(
        "<4s4H2LH", tail, at
    )
    if at + 22 + comment != len(tail) or disk or cd_disk or disk_count != count:
        raise ZipPreviewError("Split-volume ZIP archives are not supported.")
    end = source.size - tail_size + at
    if count == 65535 or length == 0xFFFFFFFF or offset == 0xFFFFFFFF:
        position = source.size - tail_size + at
        if position < 20:
            raise ZipPreviewError("Invalid ZIP64 book.")
        source.seek(position - 20)
        locator = source.read(20)
        signature, disk, zip64_at, disks = struct.unpack("<4sLQL", locator)
        if signature != b"PK\x06\x07" or disk or disks != 1:
            raise ZipPreviewError("Split-volume ZIP archives are not supported.")
        source.seek(zip64_at)
        record = struct.unpack("<4sQ2H2L4Q", source.read(56))
        if (
            record[0] != b"PK\x06\x06"
            or record[4]
            or record[5]
            or record[6] != record[7]
        ):
            raise ZipPreviewError("Invalid ZIP64 directory.")
        count, length, offset = record[7:10]
        end = zip64_at
    if count > MAX_ENTRIES or length > 2 * BLOCK or offset + length > end:
        raise ZipPreviewError(
            "This ZIP has too many resources for the preview. Download it instead."
        )
    source.seek(offset)
    directory = source.read(length)
    position = actual = 0
    while position < len(directory):
        if (
            position + 46 > len(directory)
            or directory[position : position + 4] != b"PK\x01\x02"
        ):
            raise ZipPreviewError("Invalid ZIP archive directory.")
        name, extra, comment = struct.unpack_from("<3H", directory, position + 28)
        position += 46 + name + extra + comment
        actual += 1
        if actual > MAX_ENTRIES or position > len(directory):
            raise ZipPreviewError(
                "The ZIP archive directory exceeds its resource limits."
            )
    if actual != count:
        raise ZipPreviewError("The ZIP archive directory entry count is inconsistent.")
    archive = ZipFile(source)
    names = set()
    for entry in archive.infolist():
        safe_name(entry.filename.rstrip("/"))
        if "//" in entry.filename:
            archive.close()
            raise ZipPreviewError("This ZIP contains an invalid directory path.")
        if entry.is_dir():
            continue
        safe_name(entry.filename)
        if entry.filename in names:
            archive.close()
            raise ZipPreviewError("This ZIP contains duplicate file entries.")
        names.add(entry.filename)
    return archive


def entry_problem(item: ZipInfo) -> str | None:
    """Why this file cannot be opened on its own, or None."""
    if item.flag_bits & ENCRYPTED_FLAGS:
        return "This file is password protected. Download the ZIP to open it."
    if item.compress_type not in {STORED, DEFLATED} or item.flag_bits & PATCH_FLAG:
        return (
            "This file uses a compression that cannot be opened here. "
            "Download the ZIP instead."
        )
    if (
        item.file_size > RATIO_FREE_BYTES
        and item.file_size > item.compress_size * MAX_RATIO
    ):
        return (
            "This file grows to more than 200 times its size in the ZIP, so it "
            "cannot be opened here. Download the ZIP if you trust it."
        )
    return None


def list_zip(source: RemoteFile) -> dict[str, Any]:
    with open_zip(source) as archive:
        entries = []
        for item in archive.infolist():
            entry = {
                "name": item.filename,
                "directory": item.is_dir(),
                "size": item.file_size,
                "encrypted": bool(item.flag_bits & 1),
            }
            if not item.is_dir() and (problem := entry_problem(item)):
                entry["problem"] = problem
            entries.append(entry)
        return {"kind": "archive", "entries": entries}


def locate_entry(source: RemoteFile, name: str) -> dict[str, Any]:
    """Find the stored bytes of one file, without reading them.

    The central directory and the header in front of the file must agree, so no
    other program can see another file behind the same name.
    """
    with open_zip(source) as archive:
        item = archive.NameToInfo.get(name)
        if item is None or item.is_dir():
            raise ZipPreviewError("This file is not in the ZIP. Reopen the ZIP.")
        if problem := entry_problem(item):
            raise ZipUnsupportedError(problem)
        # The bytes of this file end where the next file or the directory begins.
        limit = min(
            (
                other.header_offset
                for other in archive.infolist()
                if other.header_offset > item.header_offset
            ),
            default=archive.start_dir,
        )
        limit = min(limit, archive.start_dir)
        source.seek(item.header_offset)
        header = source.read(30)
        if len(header) != 30:
            raise ZipPreviewError(DAMAGED_ENTRY)
        (
            signature,
            _version,
            flags,
            method,
            _modified,
            crc,
            stored,
            size,
            name_length,
            extra_length,
        ) = struct.unpack("<4s3H4L2H", header)
        local_name = source.read(name_length)
        start = item.header_offset + 30 + name_length + extra_length
        encoding = "utf-8" if item.flag_bits & UTF8_FLAG else "cp437"
        # A writer that did not know the sizes yet puts them after the file, and
        # ZIP64 keeps them in an extra field.
        repeated = bool(flags & SIZES_FOLLOW_FLAG) or (
            crc == item.CRC
            and stored in {item.compress_size, 0xFFFFFFFF}
            and size in {item.file_size, 0xFFFFFFFF}
        )
        if (
            signature != b"PK\x03\x04"
            or flags & (ENCRYPTED_FLAGS | PATCH_FLAG)
            or method != item.compress_type
            or local_name.decode(encoding) != item.orig_filename
            or not repeated
            or start + item.compress_size > limit
            or (method == STORED and item.compress_size != item.file_size)
        ):
            raise ZipPreviewError(DAMAGED_ENTRY)
        return {
            "kind": "entry",
            "name": item.filename,
            "size": item.file_size,
            "stored_size": item.compress_size,
            "crc": item.CRC,
            "deflated": method == DEFLATED,
            "start": start,
        }


def run():
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (384 * BLOCK, 384 * BLOCK))
        resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
        resource.setrlimit(resource.RLIMIT_DATA, (MAX_DATA_BYTES, MAX_DATA_BYTES))
        # Unpacking a compressed TAR must not slow down downloads.
        os.nice(10)
    except ImportError:
        pass
    # Under memory pressure the kernel kills this worker, not TGDrive.
    with contextlib.suppress(OSError), open("/proc/self/oom_score_adj", "w") as oom:
        oom.write("1000")
    request = json.loads(sys.stdin.readline())

    def fetch(offset, length):
        print(json.dumps({"read": [offset, length]}), flush=True)
        reply = json.loads(sys.stdin.readline())
        return base64.b64decode(reply["data"], validate=True)

    try:
        source = RemoteFile(request["size"], fetch)
        entry = request.get("entry")
        container = request["container"]
        if container == "zip":
            result = list_zip(source) if entry is None else locate_entry(source, entry)
        else:
            contents = list_contents(
                source, source.size, container, request["compression"]
            )
            result = describe(contents) if entry is None else locate(contents, entry)
        print(json.dumps({"result": result}), flush=True)
    except Exception as exc:
        message = (
            str(exc)
            if isinstance(exc, ZipPreviewError)
            else "This archive needs too much memory to list. Download it instead."
            if isinstance(exc, MemoryError) or "memory" in str(exc).lower()
            else (
                "This archive is damaged, encrypted or uses an unsupported feature. "
                "Download it to open in an archive app."
            )
        )
        unsupported = isinstance(exc, ZipUnsupportedError)
        print(
            json.dumps({"error": message[:500], "unsupported": unsupported}),
            flush=True,
        )


if __name__ == "__main__":
    run()

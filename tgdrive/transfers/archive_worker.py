"""Isolated archive decoding; only numeric staging files are written here."""

from __future__ import annotations

import json
import logging
import os
import re
import struct
import sys
import unicodedata
from contextlib import contextmanager
from pathlib import Path

from tgdrive.transfers.archive_names import MAX_NAME, available_name, decode_name

BLOCK = 1024**2
MAX_ENTRIES = 1000
MAX_DEPTH = 64
MAX_MANIFEST_BYTES = 4 * BLOCK
MAX_MEMORY_BYTES = 512 * BLOCK
MAX_CPU_SECONDS = 600
TAR_METADATA_BYTES = 8 * BLOCK + MAX_ENTRIES * 1024
FORMATS = {
    ".tar.gz": ("tar", "gzip"),
    ".tgz": ("tar", "gzip"),
    ".tar.bz2": ("tar", "bzip2"),
    ".tbz2": ("tar", "bzip2"),
    ".tbz": ("tar", "bzip2"),
    ".tar.xz": ("tar", "xz"),
    ".txz": ("tar", "xz"),
    ".tar.zst": ("tar", "zstd"),
    ".tzst": ("tar", "zstd"),
    ".zip": ("zip", None),
    ".7z": ("7zip", None),
    ".rar": ("rar", None),
    ".tar": ("tar", None),
    ".gz": ("raw", "gzip"),
    ".bz2": ("raw", "bzip2"),
    ".xz": ("raw", "xz"),
    ".zst": ("raw", "zstd"),
}


def archive_format(name):
    for suffix, selected in FORMATS.items():
        if name.lower().endswith(suffix):
            return suffix, selected
    raise ValueError("Use ZIP, 7z, RAR, TAR or gzip/bzip2/xz/Zstandard archives.")


# Entries that TGDrive cannot store. They are left out, and the job counts them.
SKIP_REASONS = {
    "empty": ("empty file", "empty files"),
    "link": ("link", "links"),
    "special": ("special file", "special files"),
}
ONLY_ZIP_PASSWORDS = "TGDrive can only extract password-protected ZIPs."


class WorkerError(ValueError):
    pass


@contextmanager
def strict_native_warnings():
    class FirstWarning(logging.Handler):
        warning = None

        def emit(self, record):
            if self.warning is None:
                self.warning = record.getMessage()[:300]

    logger = logging.getLogger("libarchive")
    previous_level = logger.level
    logger.setLevel(logging.WARNING)
    handler = FirstWarning(level=logging.WARNING)
    logger.addHandler(handler)
    try:
        yield
        if handler.warning is not None:
            raise WorkerError("Archive decoding reported a warning: " + handler.warning)
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)


class Manifest:
    """Check entries one by one and give each a free, safe path in the drive.

    Entries that only differ in case, spaces or Unicode form get " (1)" and so on.
    Adding the resulting plan again changes nothing.
    """

    def __init__(self, limit, budget):
        self.limit, self.budget = limit, budget
        self.files, self.folders = [], {}
        # Paths as the archive spells them, so that a repeated entry is refused.
        self._explicit, self._file_paths = set(), set()
        self._used = {}
        self.size = self.metadata = 0
        self.skipped = {}

    @staticmethod
    def _parts(name, directory):
        if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
            raise WorkerError("Archive contains an unsafe entry path.")
        parts = name.removesuffix("/").split("/") if directory else name.split("/")
        if len(parts) > MAX_DEPTH or len(name) > 4096:
            raise WorkerError("Archive paths exceed 64 components or 4096 characters.")
        return tuple(parts)

    @staticmethod
    def _clean(part):
        value = unicodedata.normalize("NFC", part).strip()
        if (
            not value
            or value in {".", ".."}
            or len(value) > MAX_NAME
            or any(unicodedata.category(c) in {"Cc", "Cs"} for c in value)
        ):
            raise WorkerError("Archive contains an unsafe entry name.")
        return value

    def _place(self, parts, *, folder):
        """Return the drive path of an entry, creating its folders on the way."""
        if folder and parts in self.folders:
            return self.folders[parts]
        if parts in self._file_paths or parts in self.folders:
            raise WorkerError("Archive contains duplicate or conflicting entry paths.")
        parent = self._place(parts[:-1], folder=True) if len(parts) > 1 else ()
        used = self._used.setdefault(parent, set())
        path = (
            *parent,
            available_name(self._clean(parts[-1]), used, folder=folder),
        )
        if folder:
            self.folders[parts] = path
            self.metadata += len(json.dumps(path, ensure_ascii=False).encode()) + 1
        else:
            self._file_paths.add(parts)
        return path

    def _skip(self, parts, reason):
        """Count an entry that is left out. Its folder is still created."""
        if parts in self._file_paths or parts in self.folders:
            raise WorkerError("Archive contains duplicate or conflicting entry paths.")
        self._clean(parts[-1])
        if len(parts) > 1:
            self._place(parts[:-1], folder=True)
        self._file_paths.add(parts)
        self.skipped[reason] = self.skipped.get(reason, 0) + 1

    def add(self, name, *, directory, size, index, container, skip=None):
        if container in {"zip", "rar", "7zip"}:
            # Windows programs also write backslashes between folders.
            name = name.replace("\\", "/")
            directory = directory or (name.endswith("/") and not size and not skip)
        elif "\\" in name:
            raise WorkerError("Archive contains an unsafe entry path.")
        if container != "zip":
            while name.startswith("./"):
                name = name[2:]
            if name in {"", "."} and directory and not size:
                return None
        parts = self._parts(name, directory or skip)
        if parts in self._explicit:
            raise WorkerError("Archive contains duplicate or conflicting entry paths.")
        self._explicit.add(parts)
        if not directory and size == 0:
            skip = skip or "empty"
        item = None
        if skip:
            self._skip(parts, skip)
        elif directory:
            self._place(parts, folder=True)
            if size not in {0, None}:
                raise WorkerError("Archive directory entries must be empty.")
        else:
            path = self._place(parts, folder=False)
            if size is not None and (type(size) is not int or size < 0):
                raise WorkerError("An archive entry has an invalid size.")
            if size is None and container != "raw":
                raise WorkerError("An archive entry has no declared size.")
            if size is not None and size > self.limit:
                raise WorkerError(
                    "An extracted file exceeds the configured upload limit."
                )
            item = {"name": "/".join(path), "size": size, "index": index}
            self.files.append(item)
            self.metadata += len(json.dumps(item, ensure_ascii=False).encode()) + 1
            self.size += size or 0
        if (
            len(self.files) + len(self.folders) > MAX_ENTRIES
            or len(self._explicit) > MAX_ENTRIES
        ):
            raise WorkerError(
                "An archive supports at most 1000 files and folders "
                "including implicit folders."
            )
        if self.size > self.budget:
            raise WorkerError("Archive and extracted files exceed the staging budget.")
        if self.metadata > MAX_MANIFEST_BYTES:
            raise WorkerError(
                "The expanded archive manifest exceeds the 4 MiB job metadata limit."
            )
        return item

    def check_usable(self):
        """Refuse an archive that would save nothing."""
        if self.files or (self.folders and not self.skipped):
            return
        if not self.skipped:
            raise WorkerError("This archive is empty.")
        listed = " and ".join(
            f"{count} {SKIP_REASONS[reason][count != 1]}"
            for reason, count in self.skipped.items()
        )
        raise WorkerError(
            f"This archive has nothing to save: only {listed}, "
            "which TGDrive cannot store."
        )

    def result(self):
        plan = {
            "files": self.files,
            "folders": sorted(self.folders.values(), key=lambda p: (len(p), p)),
            "size": self.size,
            "skipped": self.skipped,
        }
        if (
            len(json.dumps(plan, ensure_ascii=False, separators=(",", ":")).encode())
            > MAX_MANIFEST_BYTES
        ):
            raise WorkerError(
                "The expanded archive manifest exceeds the 4 MiB job metadata limit."
            )
        return plan


def send(message, *, approval=False):
    # Bytes, so names arrive whole whatever the language settings of the server are.
    line = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
    sys.stdout.buffer.write(line.encode())
    sys.stdout.buffer.flush()
    if approval and sys.stdin.buffer.readline(32) != b"ok\n":
        raise WorkerError("Archive processing was interrupted.")


class BoundedStream:
    def __init__(self, stream, maximum):
        self.stream, self.maximum = stream, maximum
        self.read_bytes = 0
        self.failure = None

    def seekable(self):
        return False

    def readinto(self, target):
        try:
            count = self.stream.readinto(target)
            self.read_bytes += count
            if self.read_bytes > self.maximum:
                raise WorkerError(
                    "Decoded archive data exceeds its file and metadata budget."
                )
            return count
        except Exception as error:
            self.failure = error
            return 0

    def drain(self):
        if self.failure:
            raise self.failure
        buffer = bytearray(BLOCK)
        while self.readinto(buffer):
            pass
        if self.failure:
            raise self.failure


def compression_opener(compression):
    """The function that opens a path or a file object for unpacked reading."""
    import bz2
    import gzip
    import lzma

    if compression == "zstd":
        from compression.zstd import ZstdFile

        return ZstdFile
    return {None: open, "gzip": gzip.open, "bzip2": bz2.open, "xz": lzma.open}[
        compression
    ]


@contextmanager
def compressed_source(path, compression, maximum):
    # Stdlib wrappers and the EOF drain verify compression trailers; native gzip
    # filtering alone does not check its CRC or uncompressed length.
    with compression_opener(compression)(path, "rb") as stream:
        bounded = BoundedStream(stream, maximum)
        try:
            yield bounded
        except Exception as error:
            if bounded.failure:
                raise bounded.failure from error
            if not bounded.read_bytes:
                raise WorkerError("This archive is empty.") from error
            raise
        bounded.drain()


def rar_header(path):
    with path.open("rb") as source:
        header = source.read(65536)
    if header.startswith(b"Rar!\x1a\x07\x00"):
        if len(header) < 14 or header[9] != 0x73:
            raise WorkerError("Invalid RAR archive header.")
        flags = struct.unpack_from("<H", header, 10)[0]
        if flags & 0x80:
            raise WorkerError(ONLY_ZIP_PASSWORDS)
        if flags & 1:
            raise WorkerError("Split-volume archives are unsupported.")
    elif header.startswith(b"Rar!\x1a\x07\x01\x00"):
        position = 12

        def integer():
            nonlocal position
            result = 0
            for shift in range(0, 64, 7):
                if position >= len(header):
                    break
                byte = header[position]
                position += 1
                result |= (byte & 127) << shift
                if byte < 128:
                    return result
            raise WorkerError("Invalid RAR5 archive header.")

        integer()  # Header size.
        kind, flags = integer(), integer()
        if kind == 4:
            raise WorkerError(ONLY_ZIP_PASSWORDS)
        if kind != 1:
            raise WorkerError("Invalid RAR5 archive header.")
        if flags & 1:
            integer()  # Extra area size.
        if flags & 2:
            integer()  # Data area size.
        if integer() & 1:
            raise WorkerError("Split-volume archives are unsupported.")
    else:
        raise WorkerError("This is not a readable RAR archive.")


def skip_reason(entry):
    """Why this kind of entry cannot be stored. The manifest finds empty files."""
    if entry.linkpath or entry.islnk or entry.issym:
        return "link"
    return None if entry.isdir or entry.isfile else "special"


def extract(request):
    import libarchive
    from libarchive import ffi

    source, destination = Path(request["source"]), Path(request["destination"])
    suffix, (container, compression) = archive_format(request["name"])
    budget = request["budget"] - source.stat().st_size
    plan = Manifest(request["limit"], budget)
    reserved = current = 0
    encrypted = ffi.ffi("entry_is_encrypted", [ffi.c_archive_entry_p], ffi.c_int)
    if container == "rar":
        rar_header(source)

    def receive(item, blocks):
        nonlocal reserved, current
        if item["size"] is not None:
            reserved = plan.size
            send({"reserve": reserved}, approval=True)
        received = 0
        with (destination / f"{len(plan.files) - 1}.file").open("wb") as output:
            for block in blocks:
                received += len(block)
                if received > request["limit"] or (
                    item["size"] is not None and received > item["size"]
                ):
                    raise WorkerError(
                        "An archive entry exceeded its declared size or upload limit."
                    )
                if current + len(block) > reserved:
                    reserved = min(
                        budget,
                        max(
                            BLOCK,
                            ((current + len(block) + 8 * BLOCK - 1) // (8 * BLOCK))
                            * 8
                            * BLOCK,
                        ),
                    )
                    if current + len(block) > reserved:
                        raise WorkerError(
                            "Archive and extracted files exceed the staging budget."
                        )
                    send({"reserve": reserved}, approval=True)
                send({"write": len(block)}, approval=True)
                output.write(block)
                current += len(block)
                send({"progress": current})
        if not received:
            raise WorkerError("This archive is empty.")
        if item["size"] is not None and received != item["size"]:
            raise WorkerError("An archive entry ended before its declared size.")
        if item["size"] is None:
            item["size"] = received
            plan.size += received

    @contextmanager
    def reader():
        if container in {"tar", "raw"}:
            with (
                compressed_source(
                    source,
                    compression,
                    budget + (TAR_METADATA_BYTES if container == "tar" else 0),
                ) as stream,
                libarchive.stream_reader(
                    stream, format_name=container, filter_name="none", block_size=BLOCK
                ) as archive,
            ):
                yield archive, stream
        else:
            with libarchive.file_reader(
                str(source),
                format_name="all" if container == "rar" else container,
                filter_name="none",
                passphrase=request.get("password") if container == "zip" else None,
            ) as archive:
                yield archive, None

    with strict_native_warnings(), reader() as (archive, stream):
        for index, entry in enumerate(archive):
            if stream and stream.failure:
                raise stream.failure
            if index >= MAX_ENTRIES:
                raise WorkerError("An archive supports at most 1000 entries.")
            skip = skip_reason(entry)
            if encrypted(entry._entry_p):
                if container != "zip":
                    raise WorkerError(ONLY_ZIP_PASSWORDS)
                if entry.size and not skip and not request.get("password"):
                    raise WorkerError(
                        "Encrypted ZIP entries require the archive password."
                    )
            name = (
                (request["name"][: -len(suffix)] or "Extracted file")
                if container == "raw"
                else entry.pathname
            )
            if isinstance(name, bytes):
                name = decode_name(name, request.get("charset") or "cp1252")
            if not isinstance(name, str):
                raise WorkerError("Archive filenames must be valid Unicode.")
            item = plan.add(
                name,
                directory=entry.isdir,
                size=None if container == "raw" else entry.size,
                index=index,
                container=container,
                skip=skip,
            )
            if item is not None:
                receive(item, entry.get_blocks(BLOCK))
            if stream and stream.failure:
                raise stream.failure
    plan.check_usable()
    return plan.result()


def run():
    import resource

    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY_BYTES, MAX_MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (MAX_CPU_SECONDS, MAX_CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    request = json.loads(sys.stdin.buffer.readline(16384))
    resource.setrlimit(resource.RLIMIT_FSIZE, (request["limit"], request["limit"]))
    if memory := request.get("memory"):
        resource.setrlimit(resource.RLIMIT_DATA, (memory, memory))
    try:
        send({"result": extract(request)})
    except Exception as error:
        message = str(error)
        if request.get("password") and "passphrase" in message.lower():
            message = "Incorrect ZIP password. Try again."
        elif (
            "crypt" in message.lower()
            and archive_format(request["name"])[1][0] != "zip"
        ):
            # libarchive has several wordings for a file it cannot decrypt.
            message = ONLY_ZIP_PASSWORDS
        elif isinstance(error, WorkerError):
            pass
        elif isinstance(error, MemoryError) or "memory" in message.lower():
            message = (
                "This archive needs more memory than this server has free for it. "
                "Extract it on another computer, or give TGDrive more memory."
            )
        else:
            message = (
                "Archive integrity/CRC verification failed, or the archive is "
                "damaged, encrypted or unsupported. " + message
            )
        send({"error": message[:500]})


if __name__ == "__main__":
    run()

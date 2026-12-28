"""Bounded archive jobs using the normal durable Telegram upload pipeline."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import secrets
import shutil
import stat
import struct
import sys
import time
from collections import deque
from contextlib import aclosing, suppress
from functools import partial
from itertools import accumulate
from pathlib import Path
from zipfile import ZIP_BZIP2, ZIP_DEFLATED, ZIP_LZMA, ZIP_STORED, BadZipFile, ZipFile

from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.core.errors import NotDirectoryError, ValidationError
from tgdrive.core.helper_memory import (
    ARCHIVE_BYTES,
    PDF_BYTES,
    helpers,
    smaller_limit,
)
from tgdrive.media.logical_media import part_ranges, read_logical_range
from tgdrive.media.ranges import ByteRange
from tgdrive.storage.demo_files import write_policy
from tgdrive.storage.store import _normalize_name, _normalize_path
from tgdrive.transfers.archive_names import (
    available_name,
    decode_name,
    legacy_charset,
)
from tgdrive.transfers.archive_worker import (
    MAX_DEPTH,
    MAX_ENTRIES,
    MAX_MANIFEST_BYTES,
    SKIP_REASONS,
    Manifest,
    WorkerError,
    archive_format,
)
from tgdrive.transfers.lifecycle import ARCHIVE_KINDS
from tgdrive.transfers.manager import BackupPending, TransferCancelled
from tgdrive.transfers.staging import (
    check_staging,
    pending_staging_claim,
    reserve_staging,
)
from tgdrive.transfers.tasks import TransferStatus
from tgdrive.transfers.worker_process import (
    cancel_worker_tasks,
    job_memory,
    start_worker,
    stop_worker,
    yielding,
)

BLOCK = 1024**2
MAX_DIRECTORY_BYTES = 8 * BLOCK
# Smaller archives are downloaded about as fast as their directory.
EARLY_CHECK_BYTES = 8 * BLOCK
ZIP_TAIL_BYTES = 256 * 1024
_worker = owned_worker


class ArchiveError(ValidationError):
    pass


def validate_password(password):
    if password is not None and (
        not password or len(password) > 255 or chr(0) in password
    ):
        raise ArchiveError("Use a ZIP password of 1 to 255 characters without NUL.")


class EncryptedZipWriter:
    def __init__(self, path, password):
        from libarchive import file_writer

        self._writer = file_writer(
            str(path),
            "zip",
            options="compression=store,encryption=aes256",
            passphrase=password,
        )
        self._archive = self._writer.__enter__()

    def header(self, member):
        from libarchive.entry import ArchiveEntry, FileType
        from libarchive.write import write_header  # pyright: ignore[reportAttributeAccessIssue]

        directory = member["type"] == "folder"
        item = ArchiveEntry(
            pathname=member["name"] + ("/" if directory else ""),
            size=member.get("size", 0),
            filetype=FileType.DIRECTORY if directory else FileType.REGULAR_FILE,
            perm=0o700 if directory else 0o600,
        )
        write_header(self._archive._pointer, item._entry_p)

    def write(self, chunk):
        from libarchive.write import write_data  # pyright: ignore[reportAttributeAccessIssue]

        if write_data(self._archive._pointer, chunk, len(chunk)) != len(chunk):
            raise ArchiveError("Could not write the full encrypted ZIP entry.")

    def finish(self):
        from libarchive.write import write_finish_entry  # pyright: ignore[reportAttributeAccessIssue]

        write_finish_entry(self._archive._pointer)

    def close(self):
        self._writer.__exit__(None, None, None)


async def _open(callback, *args):
    resource = None

    def acquire():
        nonlocal resource
        resource = callback(*args)
        return resource

    try:
        return await _worker(acquire)
    except BaseException:
        if resource is not None:
            await _worker(resource.close)
        raise


def _signature(file):
    media = {key: file.get(key) for key in ("message_id", "size", "sha256", "parts")}
    return hashlib.sha256(json.dumps(media, sort_keys=True).encode()).hexdigest()


def _source(store, member):
    file = store.get_file("/" + member["id"])
    if _signature(file) != member["signature"]:
        raise ArchiveError("An archive source changed. Start a new archive job.")
    return file


def _stored_parts(file):
    return file.get("parts") or [
        {"message_id": file["message_id"], "size": file["size"], "offset": 0}
    ]


def _member(file):
    return {"id": file["id"], "size": file["size"], "signature": _signature(file)}


def archive_members(store, paths):
    selected = sorted(set(_normalize_path(path)[1] for path in paths), key=len)
    selected = [
        path
        for path in selected
        if not any(
            path.startswith(parent.rstrip("/") + "/")
            for parent in selected
            if parent != path
        )
    ]
    if "/" in selected:
        raise ArchiveError("Select files or folders inside My Files to create a ZIP.")
    result, used = [], set()

    def visit(path, prefix, root=False):
        page = None
        try:
            page = store.list_page(path, limit=100)
            node = page["folder"]
        except NotDirectoryError:
            node = store.get_file(path)
        name = (
            available_name(node["name"], used, folder=node["type"] == "folder")
            if root
            else node["name"]
        )
        relative = (*prefix, name)
        if len(relative) > MAX_DEPTH or len("/".join(relative)) > 4096:
            raise ArchiveError("ZIP paths exceed 64 components or 4096 characters.")
        entry = {"name": "/".join(relative), "type": node["type"], "id": node["id"]}
        if node["type"] == "file":
            entry.update(_member(node))
        result.append(entry)
        if len(result) > MAX_ENTRIES:
            raise ArchiveError("A ZIP job supports at most 1000 files and folders.")
        if node["type"] == "folder":
            assert page is not None
            while True:
                for child in page["items"]:
                    visit("/" + child["id"], relative)
                if not page["next_cursor"]:
                    break
                page = store.list_page(path, limit=100, after=page["next_cursor"])

    with store.metadata_batch():
        for path in selected:
            visit(path, (), True)
    return result


def _zip_directory(source):
    """Check the real central-directory count before ZipFile allocates entries."""
    size = source.seek(0, 2)
    tail_size = min(size, 65557)
    source.seek(size - tail_size)
    tail = source.read(tail_size)
    at = tail.rfind(b"PK\x05\x06")
    if at < 0 or len(tail) - at < 22:
        raise ArchiveError("This is not a readable ZIP archive.")
    _, disk, cd_disk, disk_count, count, length, offset, comment = struct.unpack_from(
        "<4s4H2LH", tail, at
    )
    if at + 22 + comment != len(tail) or disk or cd_disk or disk_count != count:
        raise ArchiveError("Split-volume ZIP archives are unsupported.")
    end = size - tail_size + at
    if count == 65535 or length == 0xFFFFFFFF or offset == 0xFFFFFFFF:
        if end < 20:
            raise ArchiveError("Invalid ZIP64 archive.")
        source.seek(end - 20)
        signature, disk, zip64_at, disks = struct.unpack("<4sLQL", source.read(20))
        if signature != b"PK\x06\x07" or disk or disks != 1 or zip64_at + 56 > end - 20:
            raise ArchiveError("Invalid or split-volume ZIP64 archive.")
        source.seek(zip64_at)
        record = struct.unpack("<4sQ2H2L4Q", source.read(56))
        if (
            record[0] != b"PK\x06\x06"
            or record[4]
            or record[5]
            or record[6] != record[7]
        ):
            raise ArchiveError("Invalid ZIP64 directory.")
        count, length, offset = record[7:10]
        end = zip64_at
    if count > MAX_ENTRIES or length > MAX_DIRECTORY_BYTES or offset + length > end:
        raise ArchiveError(
            "ZIP archives support at most 1000 entries and an 8 MiB directory."
        )
    source.seek(offset)
    directory = source.read(length)
    position = actual = 0
    while position < len(directory):
        if directory[position : position + 4] != b"PK\x01\x02" or position + 46 > len(
            directory
        ):
            raise ArchiveError("Invalid ZIP central directory.")
        name, extra, comment = struct.unpack_from("<3H", directory, position + 28)
        position += 46 + name + extra + comment
        actual += 1
        if actual > MAX_ENTRIES or position > len(directory):
            raise ArchiveError("ZIP directory exceeds its declared limits.")
    if actual != count:
        raise ArchiveError("ZIP directory entry count is inconsistent.")


def _zip_names(entries):
    """Decode every entry name, with one charset for those that are not Unicode."""
    raw = {
        index: entry.orig_filename.encode("cp437")
        for index, entry in enumerate(entries)
        if not entry.flag_bits & 0x800
    }
    charset = legacy_charset(raw.values())
    names = []
    for index, entry in enumerate(entries):
        name = entry.orig_filename
        if "\0" in name:
            raise ArchiveError("ZIP contains an unsafe entry path.")
        if entry.filename != name:
            # An Info-ZIP extra field gives the Unicode name.
            name = entry.filename
        elif index in raw:
            name = decode_name(raw[index], charset)
        names.append(name)
    return names, charset


def _check_zip_entry(entry):
    """Return why this entry is left out, if so, and whether it needs a password."""
    mode = stat.S_IFMT(entry.external_attr >> 16)
    if mode == stat.S_IFLNK:
        return "link", False
    if mode not in {0, stat.S_IFREG, stat.S_IFDIR}:
        return "special", False
    if mode and entry.is_dir() != (mode == stat.S_IFDIR):
        raise ArchiveError("A ZIP entry is marked as both a file and a folder.")
    encrypted = bool(entry.flag_bits & 1)
    if not (encrypted and entry.compress_type == 99) and entry.compress_type not in {
        ZIP_STORED,
        ZIP_DEFLATED,
        ZIP_BZIP2,
        ZIP_LZMA,
    }:
        raise ArchiveError("Use ZIP with Stored, Deflate, BZIP2 or LZMA compression.")
    return None, encrypted and entry.file_size > 0


def read_zip_manifest(source, limit, budget):
    """List a ZIP from its directory alone; the file data is not read."""
    try:
        size = source.seek(0, 2)
        _zip_directory(source)
        with ZipFile(source) as archive:
            entries = archive.infolist()
        names, charset = _zip_names(entries)
        manifest = Manifest(limit, budget - size)
        password_required = False
        for index, (entry, name) in enumerate(zip(entries, names, strict=True)):
            skip, encrypted = _check_zip_entry(entry)
            password_required |= encrypted
            manifest.add(
                name,
                directory=entry.is_dir(),
                size=entry.file_size,
                index=index,
                container="zip",
                skip=skip,
            )
        manifest.check_usable()
        plan = manifest.result()
    except WorkerError as exc:
        raise ArchiveError(str(exc)) from exc
    except (BadZipFile, EOFError, struct.error, UnicodeError) as exc:
        raise ArchiveError("This ZIP archive is damaged or incomplete.") from exc
    plan["charset"] = charset
    if password_required:
        plan["password_required"] = True
    return plan


def zip_manifest(path, limit, budget):
    with Path(path).open("rb") as source:
        return read_zip_manifest(source, limit, budget)


class _MissingBytes(Exception):
    def __init__(self, start, end):
        self.start, self.end = start, end
        super().__init__(f"bytes {start}-{end} are not loaded")


class PartlyLoadedFile(io.RawIOBase):
    """A file known by size, of which only some ranges were fetched."""

    def __init__(self, size):
        super().__init__()
        self._size, self._at = size, 0
        self._ranges = []

    def load(self, start, data):
        self._ranges.append((start, data))

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._at

    def seek(self, offset, whence=0):
        base = {0: 0, 1: self._at, 2: self._size}[whence]
        if base + offset < 0:
            raise OSError("negative seek position")
        self._at = base + offset
        return self._at

    def read(self, count=-1, /):
        start = min(self._at, self._size)
        end = self._size if count is None or count < 0 else start + count
        end = min(end, self._size)
        if start >= end:
            return b""
        for at, data in self._ranges:
            if at <= start and end <= at + len(data):
                self._at = end
                return data[start - at : end - at]
        raise _MissingBytes(start, end)


async def _check_zip_directory(manager, record, password):
    """Refuse a ZIP that cannot be extracted before downloading all of it."""
    context = record.context
    member = context["archive_source"]
    size = member["size"]
    if context.get("archive_downloaded") or size < EARLY_CHECK_BYTES:
        return

    async def check_cancelled():
        if record.cancel_event.is_set():
            raise TransferCancelled("Transfer cancelled")

    file = await _worker(_source, manager.store, member)
    parts = _stored_parts(file)
    source = PartlyLoadedFile(size)
    start, end = size - ZIP_TAIL_BYTES, size
    loaded = 0
    while True:
        data = bytearray()
        async with aclosing(
            read_logical_range(
                manager.pool,
                manager.settings.storage_channel,
                part_ranges(parts, ByteRange(start, end - 1, size, is_partial=True)),
                background=True,
                authorize=check_cancelled,
            )
        ) as stream:
            async for chunk in stream:
                data += chunk
        loaded += len(data)
        source.load(start, bytes(data))
        try:
            plan = await _worker(
                read_zip_manifest,
                source,
                manager.settings.upload_limit,
                manager.settings.staging_budget_bytes,
            )
            break
        except _MissingBytes as missing:
            # The directory, or a ZIP64 record that locates it, is before the tail.
            wanted = missing.start, missing.end
            if (
                len(data) != end - start
                or loaded + missing.end - missing.start > 2 * MAX_DIRECTORY_BYTES
            ):
                raise ArchiveError(
                    "This ZIP archive is damaged or incomplete."
                ) from None
            start, end = wanted
    if plan.get("password_required") and not password:
        context["archive_password_required"] = True
        await manager.registry.persist(record)
        raise ArchiveError("Enter the ZIP password to extract these files.")


def _directory(manager, record):
    directory = manager.cache_dir / "archives" / record.id
    if not directory.resolve().is_relative_to(
        (manager.cache_dir / "archives").resolve()
    ):
        raise ArchiveError("Invalid archive workspace.")
    return directory


async def _destination(manager, record):
    path = await manager._resolve_upload_destination(
        record, record.context["destination"]
    )
    await check_exposure(manager, record, path)
    return path


async def check_exposure(manager, record, path):
    """Keep new files out of a folder that was shared after the owner confirmed."""
    context = record.context
    if (
        context.get("source_kind") not in ARCHIVE_KINDS
        and not context.get("archive_parent_id")
    ) or context.get("allow_public_exposure"):
        return
    if await _worker(manager.store.is_public, path):
        raise ArchiveError(
            "The destination is now publicly shared. "
            "Start again and confirm public access."
        )


async def _bytes(manager, record, member):
    """Read one source, confirming it first and again after each stored part."""

    async def check_cancelled():
        if record.cancel_event.is_set():
            raise TransferCancelled("Transfer cancelled")

    file = await _worker(_source, manager.store, member)
    digest, length = hashlib.sha256(), 0
    parts = _stored_parts(file)
    part_ends = deque(accumulate(part["size"] for part in parts))
    selected = ByteRange(0, file["size"] - 1, file["size"], is_partial=False)
    async with aclosing(
        read_logical_range(
            manager.pool,
            manager.settings.storage_channel,
            part_ranges(parts, selected),
            background=True,
            # Runs for every block, so it must not reach the catalog.
            authorize=check_cancelled,
        )
    ) as stream:
        async for chunk in stream:
            await check_cancelled()
            digest.update(chunk)
            length += len(chunk)
            if part_ends and length >= part_ends[0]:
                while part_ends and length >= part_ends[0]:
                    part_ends.popleft()
                await _worker(_source, manager.store, member)
            yield chunk
    if length != file["size"] or (
        file.get("sha256") and digest.hexdigest() != file["sha256"]
    ):
        raise ArchiveError(
            "An archive source failed its size or checksum verification."
        )


@journalled
async def start_archive(
    manager, paths, destination, name, *, allow_public_exposure=False, password=None
):
    validate_password(password)
    name = _normalize_name(name)
    if not name.lower().endswith(".zip"):
        name = _normalize_name(name + ".zip")
    if manager._check_upload_allowed is not None:
        await _worker(manager._check_upload_allowed)
    binding = await _worker(manager.store.upload_destination, destination)
    members = await _worker(archive_members, manager.store, paths)
    if len(json.dumps(members).encode()) > MAX_MANIFEST_BYTES:
        raise ArchiveError(
            "The selected ZIP manifest exceeds the 4 MiB metadata limit."
        )
    total = sum(member.get("size", 0) for member in members)
    bound = (
        total
        + sum(
            (512 if password else 256) + 2 * len(member["name"].encode("utf-8"))
            for member in members
        )
        + (4096 if password else 256)
    )
    if bound > manager.settings.upload_limit:
        raise ArchiveError(
            "The selected files and ZIP headers exceed the configured upload limit."
        )
    identity = secrets.token_urlsafe(18)
    context = dict(
        kind="archive",
        source_kind="archive",
        name=name,
        members=members,
        destination=binding["path"],
        destination_id=binding["id"],
        staging_size=bound,
        staging_written=0,
        allow_public_exposure=allow_public_exposure,
    )
    if password:
        context["archive_password_required"] = True
    with pending_staging_claim(manager, identity, bound):
        record = await manager.registry.create(
            "archiving", total=total, transfer_id=identity, context=context
        )
    spawn_archive(manager, record, password=password)
    return record


@journalled
async def start_extraction(
    manager,
    path,
    destination,
    folder_name,
    *,
    allow_public_exposure=False,
    password=None,
):
    validate_password(password)
    if manager._check_upload_allowed is not None:
        await _worker(manager._check_upload_allowed)
    file = await _worker(manager.store.get_file, path)
    if password and not file["name"].lower().endswith(".zip"):
        raise ArchiveError("Archive passwords are supported for ZIP files.")
    try:
        archive_format(file["name"])
    except ValueError as error:
        raise ArchiveError(str(error)) from None
    if folder_name is not None:
        folder_name = _normalize_name(folder_name)
    binding = await _worker(manager.store.upload_destination, destination)
    identity = secrets.token_urlsafe(18)
    context = dict(
        kind="extract",
        source_kind="extract",
        name=file["name"],
        archive_source=_member(file),
        folder_name=folder_name,
        destination=binding["path"],
        destination_id=binding["id"],
        staging_size=file["size"],
        staging_written=0,
        allow_public_exposure=allow_public_exposure,
    )
    if password:
        context["archive_password_required"] = True
    with pending_staging_claim(manager, identity, file["size"]):
        record = await manager.registry.create(
            "downloading", total=file["size"], transfer_id=identity, context=context
        )
    spawn_archive(manager, record, password=password)
    return record


@journalled
async def start_pdf_password(
    manager,
    path,
    destination,
    operation,
    *,
    password,
    new_password,
    allow_public_exposure=False,
):
    from tgdrive.transfers.pdf_passwords import (
        MAX_SOURCE_BYTES,
        MIB,
        qpdf_executable,
        validate_passwords,
    )

    try:
        validate_passwords(operation, password, new_password)
        qpdf_executable()
    except ValueError as error:
        raise ArchiveError(str(error)) from error
    if manager._check_upload_allowed is not None:
        await _worker(manager._check_upload_allowed)
    file = await _worker(manager.store.get_file, path)
    size = file["size"]
    if not file["name"].lower().endswith(".pdf") or not 0 < size <= MAX_SOURCE_BYTES:
        raise ArchiveError("PDF password changes support PDFs up to 256 MiB.")
    binding = await _worker(manager.store.upload_destination, destination)
    output_limit = min(manager.settings.upload_limit, size + 4 * MIB)
    bound = size + output_limit
    name = file["name"][:-4]
    suffix = " (unlocked).pdf" if operation == "remove" else " (protected).pdf"
    name = _normalize_name(name[: 255 - len(suffix)].rstrip() + suffix)
    identity = secrets.token_urlsafe(18)
    with pending_staging_claim(manager, identity, bound):
        record = await manager.registry.create(
            "downloading",
            total=size,
            transfer_id=identity,
            context={
                "kind": "pdf_password",
                "source_kind": "pdf_password",
                "name": name,
                "archive_source": _member(file),
                "archive_password_required": True,  # nosec B105 - boolean job flag
                "pdf_password_operation": operation,
                "pdf_output_limit": output_limit,
                "destination": binding["path"],
                "destination_id": binding["id"],
                "staging_size": bound,
                "staging_written": 0,
                "allow_public_exposure": allow_public_exposure,
            },
        )
    spawn_archive(manager, record, password=password, new_password=new_password)
    return record


def spawn_archive(manager, record, *, password=None, new_password=None):
    task = manager.registry.spawn(
        record.id,
        lambda item: run_archive(
            manager, item, password=password, new_password=new_password
        ),
    )
    task.add_done_callback(lambda _: discard_stage(manager, record))
    return task


async def _create_zip(manager, record, directory, *, password=None):
    context = record.context
    path = directory / "archive.zip"
    context.update(local_path=str(path), staging_directory=str(directory))
    await manager.registry.persist(record)
    if context.get("archive_ready") and not path.exists():
        context.pop("archive_ready")
    if not context.get("archive_ready"):
        if context.get("archive_password_required") and not password:
            raise ArchiveError("Enter the ZIP password to retry.")
        async with manager._archive_slots:
            context["staging_written"] = 0
            await manager.registry.update(
                record.id, status=TransferStatus.RUNNING, phase="archiving", current=0
            )
            check_staging(
                manager.settings,
                manager,
                context["staging_size"],
                exclude=record.id,
                written=context["staging_written"],
                directory=directory,
            )
            encrypted = bool(context.get("archive_password_required"))
            archive = await _open(
                lambda: (
                    EncryptedZipWriter(path, password)
                    if encrypted
                    else ZipFile(path, "w", compression=ZIP_STORED)
                )
            )

            def written():
                if isinstance(archive, EncryptedZipWriter):
                    return path.stat().st_size
                assert archive.fp is not None
                return archive.fp.tell()

            current = 0
            try:
                for member in context["members"]:
                    if record.cancel_event.is_set():
                        raise TransferCancelled("Transfer cancelled")
                    check_staging(
                        manager.settings,
                        manager,
                        context["staging_size"],
                        exclude=record.id,
                        written=context["staging_written"],
                        directory=directory,
                    )
                    if member["type"] == "folder":
                        folder = await _worker(manager.store.resolve_id, member["id"])
                        await _worker(manager.store.get_directory, folder)
                        if isinstance(archive, EncryptedZipWriter):
                            await _worker(archive.header, member)
                            await _worker(archive.finish)
                        else:
                            await _worker(archive.writestr, member["name"] + "/", b"")
                        context["staging_written"] = await _worker(written)
                        continue
                    if isinstance(archive, EncryptedZipWriter):
                        await _worker(archive.header, member)
                        write, finish = archive.write, archive.finish
                    else:
                        output = await _open(
                            lambda name=member["name"]: archive.open(
                                name, "w", force_zip64=True
                            )
                        )
                        write, finish = output.write, output.close
                    stream = _bytes(manager, record, member)
                    try:
                        async for chunk in stream:
                            check_staging(
                                manager.settings,
                                manager,
                                context["staging_size"],
                                exclude=record.id,
                                written=context["staging_written"],
                                directory=directory,
                            )
                            await _worker(write, chunk)
                            current += len(chunk)
                            context["staging_written"] = await _worker(written)
                            await manager.registry.update(
                                record.id, current=current, checkpoint_progress=False
                            )
                    finally:
                        try:
                            await stream.aclose()
                        finally:
                            await _worker(finish)
            finally:
                await _worker(archive.close)
            context.update(
                archive_ready=True,
                size=path.stat().st_size,
                staging_written=path.stat().st_size,
            )
            await manager.registry.persist(record)
    if path.stat().st_size > max(
        manager.settings.upload_limit, context["staging_size"]
    ):
        raise ArchiveError("The ZIP exceeds the configured upload limit.")
    await manager._upload_path(
        record,
        path,
        await _destination(manager, record),
        context["name"],
        context["size"],
    )


async def _extract_files(manager, record, directory, *, password=None):
    context = record.context
    source = directory / "source.zip"
    context.update(local_path=str(source), staging_directory=str(directory))
    await manager.registry.persist(record)
    async with manager._archive_slots:
        if not context.get("archive_extracted"):
            if archive_format(context["name"])[1][0] == "zip":
                await _check_zip_directory(manager, record, password)
            await _stage_source(manager, record, source)
            async with job_memory(manager, record, helpers, ARCHIVE_BYTES) as memory:
                await _decode_archive(
                    manager,
                    record,
                    source,
                    directory,
                    password=password,
                    memory_limit=smaller_limit(memory, ARCHIVE_BYTES),
                )


async def _stage_source(manager, record, source):
    context = record.context
    if context.get("archive_downloaded"):
        if not await _worker(source.exists):
            raise ArchiveError(
                "Temporary source bytes are missing. Cancel this job and start again."
            )
        return
    context["staging_written"] = 0
    await manager.registry.update(
        record.id,
        status=TransferStatus.RUNNING,
        phase="downloading",
        current=0,
        total=context["archive_source"]["size"],
    )
    check_staging(
        manager.settings,
        manager,
        context["staging_size"],
        exclude=record.id,
        written=0,
        directory=source.parent,
    )
    output = await _open(source.open, "wb")
    stream = _bytes(manager, record, context["archive_source"])
    try:
        async for chunk in stream:
            check_staging(
                manager.settings,
                manager,
                context["staging_size"],
                exclude=record.id,
                written=context["staging_written"],
                directory=source.parent,
            )
            await _worker(output.write, chunk)
            context["staging_written"] = output.tell()
            await manager.registry.update(
                record.id, current=output.tell(), checkpoint_progress=False
            )
    finally:
        try:
            await stream.aclose()
        finally:
            await _worker(output.close)
    context["archive_downloaded"] = True
    await manager.registry.persist(record)


async def _rewrite_pdf(manager, record, directory, password, new_password):
    from tgdrive.transfers.pdf_passwords import rewrite_pdf, validate_passwords

    context = record.context
    source, output = directory / "source.pdf", directory / "output.pdf"
    if not context.get("archive_ready"):
        operation = context["pdf_password_operation"]
        validate_passwords(operation, password, new_password)
        async with manager._archive_slots:
            await _stage_source(manager, record, source)
            original = context["archive_source"]["size"]
            check_staging(
                manager.settings,
                manager,
                context["staging_size"],
                exclude=record.id,
                written=original,
                directory=directory,
            )
            try:
                async with job_memory(manager, record, helpers, PDF_BYTES) as memory:
                    await manager.registry.update(
                        record.id, status=TransferStatus.RUNNING, phase="rewriting_pdf"
                    )
                    await rewrite_pdf(
                        source,
                        output,
                        operation,
                        password,
                        new_password,
                        limit=context["pdf_output_limit"],
                        memory_limit=smaller_limit(memory, PDF_BYTES),
                        cancelled=record.cancel_event,
                    )
                size = output.stat().st_size
                if not 0 < size <= context["pdf_output_limit"]:
                    raise ArchiveError(
                        "The new PDF exceeds the staging or upload limit."
                    )
            except BaseException:
                await _worker(lambda: output.unlink(missing_ok=True))
                raise
            context.update(
                archive_ready=True,
                size=size,
                local_path=str(output),
                staging_directory=str(directory),
                staging_written=original + size,
            )
            await manager.registry.persist(record)
    if not await _worker(output.exists):
        raise ArchiveError("Temporary PDF bytes are missing. Start a new operation.")
    await manager._upload_path(
        record,
        output,
        await _destination(manager, record),
        context["name"],
        context["size"],
    )


async def _decoder_line(process, cancelled):
    reading = asyncio.create_task(process.stdout.readline())
    try:
        await asyncio.wait({reading, cancelled}, return_when=asyncio.FIRST_COMPLETED)
        if cancelled.done():
            raise TransferCancelled("Transfer cancelled")
        try:
            return reading.result()
        except ValueError as error:
            raise ArchiveError(
                "The archive processor exceeded its response limit."
            ) from error
    finally:
        if not reading.done():
            await cancel_worker_tasks(reading)


def _validate_plan(plan, limit, budget, directory):
    if (
        not isinstance(plan, dict)
        or len(plan.get("files", [])) + len(plan.get("folders", [])) > MAX_ENTRIES
    ):
        raise ArchiveError("The archive processor returned an invalid manifest.")
    verified = Manifest(limit, budget)
    try:
        for parts in plan["folders"]:
            verified.add(
                "/".join(parts) + "/", directory=True, size=0, index=0, container="zip"
            )
        for index, entry in enumerate(plan["files"]):
            verified.add(
                entry["name"],
                directory=False,
                size=entry["size"],
                index=entry["index"],
                container="zip",
            )
            staged = (directory / f"{index}.file").lstat()
            if not stat.S_ISREG(staged.st_mode) or staged.st_size != entry["size"]:
                raise ArchiveError(
                    "Temporary extracted files failed size verification."
                )
        result = verified.result()
        if result["size"] != plan["size"]:
            raise ArchiveError("The archive processor returned an invalid size.")
        if [entry["name"] for entry in result["files"]] != [
            entry["name"] for entry in plan["files"]
        ]:
            raise ArchiveError("The archive processor returned conflicting names.")
        skipped = plan["skipped"]
        if (
            not isinstance(skipped, dict)
            or not skipped.keys() <= SKIP_REASONS.keys()
            or any(type(count) is not int or count < 1 for count in skipped.values())
            or sum(skipped.values()) + len(result["files"]) > MAX_ENTRIES
        ):
            raise ArchiveError("The archive processor returned an invalid manifest.")
        result["skipped"] = skipped
        return result
    except (KeyError, TypeError, WorkerError) as error:
        raise ArchiveError(
            "The archive processor returned an invalid manifest."
        ) from error


async def _decode_archive(
    manager, record, source, directory, *, password=None, memory_limit=None
):
    context = record.context
    # Keep the worker's validation bounds fixed. Every storage claim still goes
    # through check_staging with the latest policy before the worker can write.
    entry_limit = manager.settings.upload_limit
    budget = manager.settings.staging_budget_bytes
    original = await _worker(lambda: source.stat().st_size)
    total, charset = 0, None
    if archive_format(context["name"])[1][0] == "zip":
        metadata = await _worker(
            zip_manifest,
            source,
            entry_limit,
            budget,
        )
        total, charset = metadata["size"], metadata["charset"]
        if metadata.get("password_required"):
            context["archive_password_required"] = True
            await manager.registry.persist(record)
            if not password:
                raise ArchiveError("Enter the ZIP password to extract these files.")

    def discard_partial():
        for file in directory.glob("*.file"):
            if file.stem.isdecimal():
                file.unlink()

    await _worker(discard_partial)
    context.update(staging_size=original, staging_written=original)
    await manager.registry.update(
        record.id,
        status=TransferStatus.RUNNING,
        phase="extracting",
        current=0,
        total=total,
    )
    environment = {
        "PATH": os.defpath,
        "LANG": "C.UTF-8",
        "PYTHONPATH": str(await _worker(lambda: Path(__file__).resolve().parents[2])),
    }
    if os.environ.get("LIBARCHIVE"):
        environment["LIBARCHIVE"] = os.environ["LIBARCHIVE"]
    process = await start_worker(
        *yielding(sys.executable, "-m", "tgdrive.transfers.archive_worker"),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=environment,
        limit=MAX_MANIFEST_BYTES + 1024,
    )
    cancelled = asyncio.create_task(record.cancel_event.wait())
    invalid_output = False
    assert process.stdin is not None and process.stdout is not None
    try:
        if record.cancel_event.is_set():
            raise TransferCancelled("Transfer cancelled")
        process.stdin.write(
            json.dumps(
                {
                    "source": str(source),
                    "destination": str(directory),
                    "name": context["name"],
                    "limit": entry_limit,
                    "budget": budget,
                    "password": password,
                    "charset": charset,
                    "memory": memory_limit,
                }
            ).encode()
            + b"\n"
        )
        # A worker that already ended has no output, which is reported below.
        with suppress(BrokenPipeError, ConnectionResetError):
            await process.stdin.drain()
        reserved = current = 0
        while True:
            if record.cancel_event.is_set():
                raise TransferCancelled("Transfer cancelled")
            line = await _decoder_line(process, cancelled)
            if not line or len(line) > MAX_MANIFEST_BYTES + 128:
                raise ArchiveError(
                    "The archive processor stopped unexpectedly. The server may "
                    "have run out of memory; free memory and retry."
                )
            try:
                message = json.loads(line)
            except ValueError:
                message = None
            if not isinstance(message, dict):
                raise ArchiveError(
                    "The archive processor returned an invalid response."
                )
            if "error" in message:
                raise ArchiveError(str(message["error"])[:500])
            if "result" in message:
                if await process.stdout.read(1):
                    raise ArchiveError(
                        "The archive processor returned an invalid response."
                    )
                await process.wait()
                if process.returncode:
                    raise ArchiveError(
                        "The archive processor did not finish successfully."
                    )
                plan = await _worker(
                    _validate_plan,
                    message["result"],
                    entry_limit,
                    context["staging_size"] - original,
                    directory,
                )
                if plan["size"] > reserved:
                    raise ArchiveError("The archive exceeded its storage reservation.")
                context.update(
                    archive_plan=plan,
                    archive_extracted=True,
                    staging_size=original + plan["size"],
                    staging_written=original + plan["size"],
                )
                await manager.registry.persist(record)
                return
            if "reserve" in message:
                reserved = message["reserve"]
                if (
                    type(reserved) is not int
                    or not current <= reserved <= budget - original
                ):
                    raise ArchiveError(
                        "The archive processor requested invalid storage."
                    )
                reserve_staging(
                    manager.settings,
                    manager,
                    original + reserved,
                    partial(context.__setitem__, "staging_size"),
                    exclude=record.id,
                    written=context["staging_written"],
                    directory=directory,
                )
                await manager.registry.persist(record)
            elif "write" in message:
                length = message["write"]
                if (
                    type(length) is not int
                    or not 0 < length <= BLOCK
                    or current + length > reserved
                ):
                    raise ArchiveError(
                        "The archive processor exceeded its storage reservation."
                    )
                check_staging(
                    manager.settings,
                    manager,
                    original + reserved,
                    exclude=record.id,
                    written=context["staging_written"],
                    directory=directory,
                )
            elif "progress" in message:
                progress = message["progress"]
                if type(progress) is not int or not current <= progress <= reserved:
                    raise ArchiveError(
                        "The archive processor returned invalid progress."
                    )
                current = progress
                context["staging_written"] = original + current
                await manager.registry.update(
                    record.id, current=current, checkpoint_progress=False
                )
                continue
            else:
                raise ArchiveError(
                    "The archive processor returned an invalid response."
                )
            process.stdin.write(b"ok\n")
            await process.stdin.drain()
    except ArchiveError:
        invalid_output = True
        raise
    finally:
        await stop_worker(process, cancelled)
        if invalid_output:
            await _worker(discard_partial)
            context.update(staging_size=original, staging_written=original)


def _prepare_folders(manager, record, destination):
    context, store = record.context, manager.store
    folders = context["archive_plan"]["folders"]
    # Executor workers must explicitly restore the job's demo write policy.
    with write_policy(context.get("demo_read_only", False)), store.metadata_batch():
        if context["folder_name"] is not None:
            tree = store.prepare_folder_tree(
                destination,
                context["folder_name"],
                [list(path) for path in folders],
                record.id + "_folders",
            )
            return tree["folders"]
        mapping = {"": destination}
        for index, path in enumerate(path for path in folders if len(path) == 1):
            nested = [
                list(child[1:])
                for child in folders
                if len(child) > 1 and child[0] == path[0]
            ]
            tree = store.prepare_folder_tree(
                destination, path[0], nested, f"{record.id}_folder_{index}"
            )
            mapping.update(
                {
                    "/".join((path[0], relative)) if relative else path[0]: value
                    for relative, value in tree["folders"].items()
                }
            )
        return mapping


async def _upload_extracted(manager, record, directory):
    context = record.context
    destination = await _destination(manager, record)
    if "archive_folders" not in context:
        folders = await _worker(_prepare_folders, manager, record, destination)
        context["archive_folders"] = folders
        if context["folder_name"] is not None:
            binding = await _worker(manager.store.upload_destination, folders[""])
            context.update(destination=binding["path"], destination_id=binding["id"])
        await manager.registry.persist(record)
    from tgdrive.transfers.workspace_runner import (
        WorkspaceChildren,
        WorkspaceChildRunner,
        WorkspaceChildSpec,
        WorkspaceFile,
    )

    files = context["archive_plan"]["files"]
    completed = context.setdefault("archive_completed", [])
    await manager.registry.update(
        record.id,
        phase="uploading",
        status=TransferStatus.RUNNING,
        total=context["archive_plan"]["size"],
        current=sum(files[i]["size"] for i in completed),
    )

    done = set(completed)
    children = WorkspaceChildren(
        manager,
        record,
        "archive",
        (
            WorkspaceFile(
                index=index,
                folder=context["archive_folders"][file["name"].rpartition("/")[0]],
                name=file["name"].rpartition("/")[2],
                size=file["size"],
                local_path=directory / f"{index}.file",
                context={
                    "allow_public_exposure": bool(context.get("allow_public_exposure"))
                },
            )
            for index, file in enumerate(files)
            if index not in done
        ),
        before_group=partial(_destination, manager, record),
    )

    async def before_start(child) -> None:
        if (
            child.status is not TransferStatus.COMPLETED
            and not await _worker(Path(child.context["local_path"]).exists)
            and not await _worker(manager._metadata_committed, child)
        ):
            raise ArchiveError(
                "Temporary extracted files are missing. Cancel this extraction "
                "and start again."
            )

    async def on_complete(spec, _child) -> None:
        context["staging_written"] = max(0, context["staging_written"] - spec.size)
        context["staging_size"] = max(0, context["staging_size"] - spec.size)

    specs = [
        WorkspaceChildSpec(
            index=index,
            size=file["size"],
            resolve_child=partial(children.get, index),
            before_start=before_start,
            on_complete=on_complete,
            missing_error=(
                "An extracted file could not be uploaded. Retry the extraction."
            ),
        )
        for index, file in enumerate(files)
    ]
    await WorkspaceChildRunner(
        manager,
        record,
        specs,
        completed=completed,
        initial_completed_bytes=sum(files[i]["size"] for i in completed),
        resume_child=manager._resume,
        directory=directory,
        # The job row shows how many files were saved, also after a cancellation.
        count_in_error=False,
    ).run()
    if manager._ensure_backup is not None:
        await manager._ensure_backup(manager.store.revision)
    await manager.registry.update(
        record.id,
        status=TransferStatus.COMPLETED,
        phase="completed",
        current=context["archive_plan"]["size"],
    )


async def run_archive(manager, record, *, password=None, new_password=None):
    directory = _directory(manager, record)
    try:
        committed = await _worker(manager._metadata_committed, record)
        if committed or (
            record.context.get("source_kind") in {"archive", "pdf_password"}
            and record.context.get("archive_ready")
            and record.context.get("multipart_plan")
        ):
            if (
                not committed
                and not record.cancel_event.is_set()
                and not await _worker(Path(record.context["local_path"]).exists)
            ):
                raise ArchiveError(
                    "Temporary output bytes are missing. Cancel this job and "
                    "start again."
                )
            await manager._upload_path(
                record,
                Path(record.context["local_path"]),
                record.context["destination"],
                record.context["name"],
                record.context["size"],
            )
            return
        if record.cancel_event.is_set():
            raise TransferCancelled("Transfer cancelled")
        await _destination(manager, record)
        if manager._check_upload_allowed is not None:
            await _worker(manager._check_upload_allowed)
        await _worker(lambda: directory.mkdir(parents=True, exist_ok=True, mode=0o700))
        if record.context["source_kind"] == "archive":
            await _create_zip(manager, record, directory, password=password)
        elif record.context["source_kind"] == "pdf_password":
            await _rewrite_pdf(manager, record, directory, password, new_password)
        else:
            await _extract_files(manager, record, directory, password=password)
            if record.cancel_event.is_set():
                raise TransferCancelled("Transfer cancelled")
            await _upload_extracted(manager, record, directory)
    except TransferCancelled:
        record.cancel_event.set()
        await manager.registry.update(
            record.id,
            status=TransferStatus.CANCELLED,
            phase="cancelled",
            error="Transfer cancelled",
        )
    finally:
        if record.cancel_event.is_set():
            await cancel_children(manager, record)
        discard_stage(manager, record)


async def cancel_children(manager, record):
    pending = []
    for child in manager.registry.list():
        if child.context.get("archive_parent_id") != record.id or child.status in {
            TransferStatus.COMPLETED,
            TransferStatus.CANCELLED,
        }:
            continue
        try:
            await manager.cancel_job(child.id)
        except BackupPending:
            if child.status is TransferStatus.ERROR:
                await manager.retry_job(child.id)
        if child.task is not None and not child.task.done():
            child.task.add_done_callback(lambda _: discard_stage(manager, record))
            pending.append(child.task)
    if pending:
        await asyncio.shield(asyncio.gather(*pending, return_exceptions=True))
    if count_saved_files(record, manager.registry.list()):
        # Browsers ignore a row that is not newer than the one they show.
        record.updated_at = time.time()
        await manager.registry.persist(record)


def count_saved_files(record, jobs) -> bool:
    """Count uploads that finished after the job last saved its own list."""
    context = record.context
    if context.get("source_kind", context.get("kind")) != "extract":
        return False
    counted = set(context.get("archive_completed") or ())
    finished = sorted(
        index
        for child in jobs
        if child.workspace_parent_id == record.id
        and child.status is TransferStatus.COMPLETED
        and (index := child.lifecycle.file_index) is not None
        and index not in counted
    )
    if finished:
        context["archive_completed"] = [*counted, *finished]
    return bool(finished)


def discard_stage(manager, record):
    if record.status not in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}:
        return
    if any(
        child.context.get("archive_parent_id") == record.id
        and (not child.terminal or (child.task is not None and not child.task.done()))
        for child in manager.registry.list()
    ):
        return
    if (
        record.id in manager._archive_cleanup_pending
        or not _directory(manager, record).exists()
    ):
        return
    manager._archive_cleanup_pending.add(record.id)
    cleanup = asyncio.create_task(
        _worker(shutil.rmtree, _directory(manager, record), True)
    )
    manager.registry.track_finalizer(
        cleanup,
        on_done=lambda _done: manager._archive_cleanup_pending.discard(record.id),
    )

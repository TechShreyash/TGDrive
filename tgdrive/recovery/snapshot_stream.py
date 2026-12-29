"""Stream an existing V2 recovery envelope without retaining the drive catalog."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import stat
import tempfile
import zlib
from contextlib import ExitStack, closing
from datetime import UTC, datetime
from itertools import batched, islice
from pathlib import Path

from bson import BSON, json_util
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from pymongo.errors import OperationFailure

from tgdrive.recovery.backup import BackupError, BackupTooLarge
from tgdrive.recovery.recovery_file import (
    MAGIC,
    MAX_DATABASE_BYTES,
    MAX_DATABASE_RECORDS,
    MAX_EXPANDED_BYTES,
    MAX_RECOVERY_BYTES,
    sanitize_database,
)
from tgdrive.recovery.stopping import check_stop
from tgdrive.replication.replica_settings import (
    BOTS_ROW,
    POLICIES,
    bots_row,
    credentials_from_snapshot,
)
from tgdrive.storage.capacity import (
    CapacityUnavailable,
    measure_capacity,
    probe_for_directory,
    require_headroom,
)
from tgdrive.storage.deletion_batches import continued_deletions

# Each write also measures the free space and asks whether to stop.
IO_CHUNK_BYTES = 1024 * 1024
# Many rows are encoded in one call, which is about ten times as fast as one by one.
ROWS_PER_WRITE = 1000
ROWS_BYTES = 512 * 1024
# MongoDB keeps one consistent view for about five minutes. Reading many rows per
# reply is what lets a large drive finish inside it; a batch takes a few MB.
CURSOR_BATCH_RECORDS = 3000
_SNAPSHOT_TOO_OLD = 239
_ENCODER = json.JSONEncoder(
    default=json_util.default, allow_nan=False, separators=(",", ":")
)


class _Writer:
    def __init__(
        self,
        stream,
        directory,
        reserve,
        maximum,
        *,
        probe_directory=None,
        outstanding_bytes=0,
    ):
        self.stream = stream
        self.directory = directory
        self.reserve = reserve
        self.probe_directory = probe_directory
        self.outstanding_bytes = outstanding_bytes
        self.maximum = maximum
        self.size = 0
        self.buffer = bytearray()

    def write(self, content):
        if self.maximum is not None and self.size + len(content) > self.maximum:
            raise BackupTooLarge(
                "The backup is larger than its byte limit of "
                f"{self.maximum // 1024**2} MiB. The last confirmed backup is kept."
            )
        self.size += len(content)
        offset = 0
        while offset < len(content):
            length = min(IO_CHUNK_BYTES - len(self.buffer), len(content) - offset)
            self.buffer.extend(content[offset : offset + length])
            offset += length
            if len(self.buffer) == IO_CHUNK_BYTES:
                self.flush()

    def flush(self):
        check_stop()
        if not self.buffer:
            return
        try:
            require_headroom(
                measure_capacity(self.directory, probe_directory=self.probe_directory),
                len(self.buffer),
                reserve_bytes=self.reserve,
                outstanding_bytes=self.outstanding_bytes,
            )
        except CapacityUnavailable:
            raise BackupError(
                "Temporary storage capacity is unavailable; check the configured "
                "backing-capacity probe and retry"
            ) from None
        except OSError:
            raise BackupError(
                "Not enough temporary space to stage a recovery file; "
                "free space and retry"
            ) from None
        if self.stream.write(self.buffer) != len(self.buffer):
            raise OSError("Incomplete recovery staging write")
        self.buffer.clear()

    def json(self, value):
        self.write(_ENCODER.encode(value).encode())

    def rows(self, rows) -> int:
        """Write rows separated by commas, and return how many there were.

        MongoDB limits one row to 16 MiB. The number of rows per call follows
        their size, so larger rows do not add up in memory.
        """
        written, count, iterator = 0, 1, iter(rows)
        while batch := list(islice(iterator, count)):
            check_stop()
            content = _ENCODER.encode(batch).encode()
            if written:
                self.write(b",")
            # Without the brackets of the list.
            self.write(memoryview(content)[1:-1])
            written += len(batch)
            wanted = ROWS_BYTES * len(batch) // len(content)
            count = max(1, min(wanted, 4 * count, ROWS_PER_WRITE))
        return written


def _sync_directory(directory):
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _capture(backend, stream, settings, max_records, max_database_bytes):
    from tgdrive.recovery.mongo_backup import COLLECTIONS

    counts = dict.fromkeys(COLLECTIONS, 0)
    credential_ids = {"telegram"} | {name.removesuffix(".json") for name in POLICIES}
    credential_rows = []
    metadata = None
    size = count = 0

    def checked(name, rows):
        nonlocal metadata, size, count
        for row in rows:
            if max_database_bytes is not None:
                size += len(BSON.encode(row))
            count += 1
            if (max_records is not None and count > max_records) or (
                max_database_bytes is not None and size > max_database_bytes
            ):
                raise ValueError(
                    "The recovery database exceeds its configured record or byte limit"
                )
            if name == "settings":
                row = sanitize_database({name: [row]})[name][0]
                if row.get("_id") in credential_ids:
                    credential_rows.append(row)
            if name == "catalog":
                if metadata is not None:
                    raise ValueError("Invalid recovery catalog metadata")
                metadata = row
            if row.get("_id") != BOTS_ROW:
                yield row
        if name == "settings":
            yield bots_row(settings, credential_rows)

    stream.write(b'{"format":"tgdrive-backup","version":2,"created_at":')
    stream.json(datetime.now(UTC).isoformat(timespec="seconds"))
    stream.write(b',"complete":true,"database":{')
    with backend.client.start_session(snapshot=True) as session:
        for index, name in enumerate(COLLECTIONS):
            if index:
                stream.write(b",")
            stream.json(name)
            stream.write(b":[")
            if name != "sessions":
                cursor = (
                    backend.db[name]
                    .find({}, session=session)
                    .batch_size(CURSOR_BATCH_RECORDS)
                )
                try:
                    counts[name] = stream.rows(checked(name, cursor))
                finally:
                    close = getattr(cursor, "close", None)
                    if close is not None:
                        close()
            stream.write(b"]")
        if metadata is None or type(metadata.get("revision")) is not int:
            raise ValueError("Invalid recovery catalog metadata")
        stream.write(b'},"replica":null,"credentials":')
        stream.json(credentials_from_snapshot(settings, {"settings": credential_rows}))
        stream.write(b"}")
    return metadata["revision"], counts


def write_snapshot_json(
    backend,
    stream,
    directory,
    settings,
    *,
    max_records: int | None = None,
    max_database_bytes: int | None = None,
    max_expanded_bytes: int | None = None,
    outstanding_bytes=0,
):
    """Write one consistent view of the drive to an open private file.

    The caller reads the file back at once and removes it, so it is not synced.
    """
    writer = _Writer(
        stream,
        directory,
        settings.min_free_bytes,
        max_expanded_bytes,
        probe_directory=probe_for_directory(settings, directory),
        outstanding_bytes=outstanding_bytes,
    )
    try:
        captured = _capture(backend, writer, settings, max_records, max_database_bytes)
    except OperationFailure as error:
        if error.code == _SNAPSHOT_TOO_OLD:
            raise BackupError(
                "Reading the drive took longer than MongoDB keeps one consistent "
                "view (SnapshotTooOld, usually after 5 minutes). Check the MongoDB "
                "connection speed; TGDrive will try again."
            ) from None
        raise
    writer.flush()
    return captured


def write_recovery_snapshot(
    backend,
    path,
    key,
    settings,
    *,
    validate_snapshot,
    max_records: int | None = MAX_DATABASE_RECORDS,
    max_database_bytes: int | None = MAX_DATABASE_BYTES,
    max_expanded_bytes: int | None = MAX_EXPANDED_BYTES,
    max_recovery_bytes=MAX_RECOVERY_BYTES,
    outstanding_bytes=0,
):
    """Validate staged JSON, then atomically publish its existing V2 ciphertext.

    ``validate_snapshot`` must validate the entire envelope and catalog graph.
    It is deliberately required: streaming rows alone cannot establish a valid
    restore point. This synchronous worker must be drained before its caller
    handles cancellation or removes its staging directory.
    """
    if not isinstance(key, bytes) or len(key) != 32:
        raise ValueError("Invalid recovery key")
    if not callable(validate_snapshot):
        raise TypeError("A complete staged recovery validator is required")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporaries = []
    try:
        descriptor, filename = tempfile.mkstemp(
            prefix="." + path.name + "-json-", dir=path.parent
        )
        plaintext = Path(filename)
        temporaries.append(plaintext)
        with os.fdopen(descriptor, "wb", buffering=0) as destination:
            revision, counts = write_snapshot_json(
                backend,
                destination,
                path.parent,
                settings,
                max_records=max_records,
                max_database_bytes=max_database_bytes,
                max_expanded_bytes=max_expanded_bytes,
                outstanding_bytes=outstanding_bytes,
            )
        validate_snapshot(plaintext)
        digest = _encrypt_snapshot(
            plaintext,
            path,
            key,
            settings,
            max_recovery_bytes,
            outstanding_bytes=outstanding_bytes,
        )
        return revision, counts, digest
    finally:
        cleanup_error = None
        for temporary in temporaries:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as error:
                cleanup_error = cleanup_error or error
        if temporaries:
            try:
                _sync_directory(path.parent)
            except OSError as error:
                cleanup_error = cleanup_error or error
        if cleanup_error is not None:
            raise cleanup_error


def _encrypt_snapshot(plaintext, path, key, settings, maximum, *, outstanding_bytes=0):
    if isinstance(key, str):
        key = bytes.fromhex(key.strip())
    if not isinstance(key, bytes) or len(key) != 32:
        raise ValueError("Invalid recovery key")
    descriptor, filename = tempfile.mkstemp(
        prefix="." + path.name + "-encrypted-", dir=path.parent
    )
    encrypted = Path(filename)
    try:
        with (
            os.fdopen(descriptor, "wb", buffering=0) as destination,
            plaintext.open("rb", buffering=0) as source,
        ):
            writer = _Writer(
                destination,
                path.parent,
                settings.min_free_bytes,
                maximum,
                probe_directory=probe_for_directory(settings, path.parent),
                outstanding_bytes=outstanding_bytes,
            )
            checksum = hashlib.sha256()

            def write(content):
                checksum.update(content)
                writer.write(content)

            nonce = secrets.token_bytes(12)
            cipher = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
            cipher.authenticate_additional_data(MAGIC)
            write(MAGIC + nonce)
            compressor = zlib.compressobj(level=6)
            while chunk := source.read(IO_CHUNK_BYTES):
                check_stop()
                write(cipher.update(compressor.compress(chunk)))
            write(cipher.update(compressor.flush()))
            write(cipher.finalize())
            write(cipher.tag)
            writer.flush()
            os.fsync(destination.fileno())
        os.replace(encrypted, path)
        _sync_directory(path.parent)
        return checksum.hexdigest()
    finally:
        encrypted.unlink(missing_ok=True)


def write_staged_json(
    staged,
    path,
    settings,
    *,
    node_channel=None,
    target_channel=None,
    mapping=None,
    replica_channel=None,
    replica_mapping=None,
    replica_missing=(),
    credentials=None,
    recovery_token=None,
    max_expanded_bytes: int | None = MAX_EXPANDED_BYTES,
    outstanding_bytes=0,
):
    """Render bounded staged rows, optionally rebasing verified message locations.

    ``replica_missing`` lists catalog messages without a copy in the replica. The
    field is written only when it is needed, so a complete backup stays readable
    by earlier 2.3 releases.
    """
    from tgdrive.recovery.mongo_backup import COLLECTIONS
    from tgdrive.recovery.staged_snapshot import relocate_file

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, filename = tempfile.mkstemp(prefix=".snapshot-json-", dir=path.parent)
    temporary = Path(filename)
    counts = dict.fromkeys(COLLECTIONS, 0)
    rebased = target_channel is not None or node_channel is not None

    def moved(name, rows):
        for row in rows:
            if name == "catalog" and rebased:
                channel = target_channel or node_channel
                with closing(staged.records("deletions")) as pending:
                    row |= continued_deletions(row, pending, channel)
                row["storage_channel_id"] = channel
                row["backed_up_revision"] = row["revision"]
                row.pop("replica_activation_id", None)
            if name == "nodes" and mapping is not None:
                row = relocate_file(row, mapping)
            yield row

    resources = ExitStack()
    for source in (mapping, replica_mapping, replica_missing):
        close_source = getattr(source, "close", None)
        if close_source is not None:
            resources.callback(close_source)
    try:
        with os.fdopen(descriptor, "wb", buffering=0) as target:
            writer = _Writer(
                target,
                path.parent,
                settings.min_free_bytes,
                max_expanded_bytes,
                probe_directory=probe_for_directory(settings, path.parent),
                outstanding_bytes=outstanding_bytes,
            )
            header = dict(
                staged.header, credentials=credentials or staged.header["credentials"]
            )
            header["created_at"] = datetime.now(UTC).isoformat(timespec="seconds")
            header.pop("replica", None)
            if recovery_token is not None:
                header["recovery_token"] = recovery_token
            writer.write(b"{")
            for index, (name, value) in enumerate(header.items()):
                if index:
                    writer.write(b",")
                writer.json(name)
                writer.write(b":")
                writer.json(value)
            writer.write(b',"database":{')
            for index, name in enumerate(COLLECTIONS):
                if index:
                    writer.write(b",")
                writer.json(name)
                writer.write(b":[")
                rows = (
                    staged.nodes(node_channel)
                    if name == "nodes"
                    else staged.records(name)
                )
                close_rows = getattr(rows, "close", None)
                if close_rows is not None:
                    resources.callback(close_rows)
                if rebased and name in {
                    "sessions",
                    "identities",
                    "operations",
                    "deletions",
                    "preparations",
                    "receipts",
                    "backups",
                }:
                    rows = ()
                counts[name] = writer.rows(moved(name, rows))
                writer.write(b"]")
            writer.write(b'},"replica":')
            if replica_channel is None:
                if replica_mapping is not None:
                    raise ValueError("Recovery mapping requires a replica channel")
                writer.write(b"null")
            else:
                if replica_mapping is None:
                    raise ValueError("Replica channel requires a recovery mapping")
                writer.write(b'{"channel":')
                writer.json(replica_channel)
                writer.write(b',"messages":{')
                pairs = batched(replica_mapping, ROWS_PER_WRITE, strict=False)
                for index, batch in enumerate(pairs):
                    if index:
                        writer.write(b",")
                    writer.write(
                        ",".join(
                            f'"{source:d}":{destination:d}'
                            for source, destination in batch
                        ).encode()
                    )
                writer.write(b"}")
                index = -1
                for index, source in enumerate(replica_missing):
                    writer.write(b"," if index else b',"missing":[')
                    writer.json(source)
                writer.write(b"]}" if index >= 0 else b"}")
            writer.write(b"}")
            # Read back at once and then removed, so it is not synced.
            writer.flush()
        os.replace(temporary, path)
        return staged.catalog["revision"], counts
    finally:
        try:
            resources.close()
        finally:
            temporary.unlink(missing_ok=True)


def write_staged_snapshot(
    staged,
    path,
    key,
    settings,
    *,
    validate_snapshot,
    max_recovery_bytes=MAX_RECOVERY_BYTES,
    outstanding_bytes=0,
    **options,
):
    """Validate derived staged JSON before publishing compatible V2 ciphertext."""
    if not callable(validate_snapshot):
        raise TypeError("A complete staged recovery validator is required")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, filename = tempfile.mkstemp(prefix=".derived-json-", dir=path.parent)
    os.close(descriptor)
    plaintext = Path(filename)
    try:
        revision, counts = write_staged_json(
            staged, plaintext, settings, outstanding_bytes=outstanding_bytes, **options
        )
        validate_snapshot(plaintext)
        digest = _encrypt_snapshot(
            plaintext,
            path,
            key,
            settings,
            max_recovery_bytes,
            outstanding_bytes=outstanding_bytes,
        )
        return revision, counts, digest
    finally:
        plaintext.unlink(missing_ok=True)


def decrypt_snapshot(
    path,
    destination,
    key,
    settings,
    *,
    max_recovery_bytes=MAX_RECOVERY_BYTES,
    max_expanded_bytes: int | None = MAX_EXPANDED_BYTES,
    outstanding_bytes=0,
    magic=MAGIC,
    compressed_content=True,
):
    """Authenticate all ciphertext before decompressing into private staged JSON.

    The caller owns ``destination`` and must drain this worker on cancellation.
    Parsing and semantic validation are separate and may only follow success.
    """
    if isinstance(key, str):
        try:
            key = bytes.fromhex(key.strip())
        except ValueError:
            raise ValueError("Invalid recovery key") from None
    if not isinstance(key, bytes) or len(key) != 32:
        raise ValueError("Invalid recovery key")
    path, destination = Path(path), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporaries = []
    try:
        source_fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(source_fd, "rb", buffering=0) as source:
            info = os.fstat(source.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_size < len(magic) + 28
                or (
                    max_recovery_bytes is not None and info.st_size > max_recovery_bytes
                )
                or source.read(len(magic)) != magic
            ):
                raise ValueError("Invalid recovery file")
            nonce = source.read(12)
            source.seek(-16, os.SEEK_END)
            tag = source.read(16)
            source.seek(len(magic) + 12)
            cipher = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
            cipher.authenticate_additional_data(magic)
            descriptor, filename = tempfile.mkstemp(
                prefix=".recovery-compressed-", dir=destination.parent
            )
            compressed = Path(filename)
            temporaries.append(compressed)
            with os.fdopen(descriptor, "wb", buffering=0) as target:
                writer = _Writer(
                    target,
                    destination.parent,
                    settings.min_free_bytes,
                    max_recovery_bytes,
                    probe_directory=probe_for_directory(settings, destination.parent),
                    outstanding_bytes=outstanding_bytes,
                )
                remaining = info.st_size - len(magic) - 28
                while remaining:
                    block = source.read(min(IO_CHUNK_BYTES, remaining))
                    if not block:
                        raise ValueError("Truncated recovery file")
                    remaining -= len(block)
                    writer.write(cipher.update(block))
                # GCM output is untrusted until finalize verifies the complete tag.
                writer.write(cipher.finalize())
                if source.read(16) != tag or source.read(1):
                    raise ValueError("Recovery file changed during authentication")
                writer.flush()
        if not compressed_content:
            os.replace(compressed, destination)
            return writer.size
        descriptor, filename = tempfile.mkstemp(
            prefix=".recovery-json-", dir=destination.parent
        )
        plaintext = Path(filename)
        temporaries.append(plaintext)
        with (
            compressed.open("rb", buffering=0) as source,
            os.fdopen(descriptor, "wb", buffering=0) as target,
        ):
            writer = _Writer(
                target,
                destination.parent,
                settings.min_free_bytes,
                max_expanded_bytes,
                probe_directory=probe_for_directory(settings, destination.parent),
                outstanding_bytes=outstanding_bytes,
            )
            decoder = zlib.decompressobj()
            while block := source.read(IO_CHUNK_BYTES):
                while block:
                    writer.write(decoder.decompress(block, IO_CHUNK_BYTES))
                    block = decoder.unconsumed_tail
                    if decoder.unused_data:
                        raise ValueError("Trailing recovery compression data")
            if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                raise ValueError("Incomplete recovery compression data")
            writer.flush()
        os.replace(plaintext, destination)
        return writer.size
    finally:
        for temporary in temporaries:
            temporary.unlink(missing_ok=True)

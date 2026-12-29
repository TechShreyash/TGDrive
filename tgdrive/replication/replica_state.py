"""Private durable replica journal and bounded, authenticated recovery bundles."""

from __future__ import annotations

import copy
import json
import os
import secrets
import stat
import threading
from collections.abc import Iterable
from contextlib import closing, contextmanager
from functools import partial
from pathlib import Path
from typing import Any

from bson import json_util
from pymongo import ReplaceOne, UpdateOne

from tgdrive.storage.capacity import measure_capacity, require_headroom
from tgdrive.storage.portable_catalog import PortableCatalog

# Each backup adds one row for each channel.
PUBLICATIONS_KEPT = 200


class PrivateRecoveryFileTooLarge(ValueError):
    """A preserved legacy record exceeds bounded in-memory compatibility reads."""

    def __init__(self, maximum_bytes):
        self.maximum_bytes = maximum_bytes
        super().__init__(
            "The private recovery file exceeds its compatibility admission limit"
        )


def _private_maximum_bytes():
    from tgdrive.recovery.recovery_file import MAX_EXPANDED_BYTES

    return 4 * MAX_EXPANDED_BYTES


class BoundedPrivateReader:
    """Bound serialized bytes, including input that grows after its initial stat."""

    def __init__(self, source, maximum_bytes):
        self.source, self.maximum_bytes = source, maximum_bytes
        self.consumed_bytes = 0

    def read(self, size=-1):
        if size == 0:
            return b""
        available = self.maximum_bytes - self.consumed_bytes
        if available == 0:
            if self.source.read(1):
                raise PrivateRecoveryFileTooLarge(self.maximum_bytes)
            return b""
        requested = available if size < 0 else min(size, available)
        data = self.source.read(requested)
        self.consumed_bytes += len(data)
        if (
            len(data) == available
            and (size < 0 or size > available)
            and self.source.read(1)
        ):
            raise PrivateRecoveryFileTooLarge(self.maximum_bytes)
        return data


@contextmanager
def private_reader(path):
    """Own one checked private regular-file descriptor throughout a bounded read."""
    maximum = _private_maximum_bytes()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Invalid private recovery file")
        if info.st_mode & 0o077:
            raise ValueError("Recovery files must have mode 0600")
        if info.st_size > maximum:
            raise PrivateRecoveryFileTooLarge(maximum)
        with os.fdopen(fd, "rb", closefd=False) as source:
            yield BoundedPrivateReader(source, maximum)
    finally:
        os.close(fd)


def read_legacy_value(source) -> Any:
    """Read bounded legacy state while preserving canonical BSON history."""
    import ijson

    from tgdrive.recovery.recovery_file import decode_recovery_object
    from tgdrive.recovery.staged_snapshot import (
        MAX_VALUE_BYTES,
        RecoveryResourceLimit,
        _Parser,
    )

    # Already-persisted history can contain canonical non-finite BSON values.
    parser = _Parser(
        BoundedPrivateReader(source, MAX_VALUE_BYTES),
        object_hook=partial(decode_recovery_object, allow_nonfinite=True),
    )
    try:
        value = parser.value()
        if next(parser.events, None) is not None:
            raise ValueError("Trailing private recovery JSON data")
        return value
    except PrivateRecoveryFileTooLarge as error:
        if error.maximum_bytes == MAX_VALUE_BYTES:
            raise RecoveryResourceLimit(
                "Legacy recovery JSON exceeds the serialized UTF-8 byte limit"
            ) from None
        raise
    except ijson.JSONError:
        raise ValueError("Invalid private recovery JSON") from None


class _JournalChunks:
    """Read ordered MongoDB string chunks without joining the complete value."""

    def __init__(self, chunks, characters):
        if type(characters) is not int or characters < 0:
            raise ValueError("Backup journal state is incomplete")
        if characters > _private_maximum_bytes():
            raise PrivateRecoveryFileTooLarge(_private_maximum_bytes())
        self.chunks, self.characters = iter(chunks), characters
        self.seen_characters = self.index = self.offset = 0
        self.buffer = b""

    def read(self, size):
        output = bytearray()
        while len(output) < size:
            if self.offset == len(self.buffer):
                row = next(self.chunks, None)
                if row is None:
                    if self.seen_characters != self.characters:
                        raise ValueError("Backup journal state is incomplete")
                    break
                data = row.get("data")
                if (
                    type(row.get("index")) is not int
                    or row["index"] != self.index
                    or not isinstance(data, str)
                    or not data
                ):
                    raise ValueError("Backup journal state is incomplete")
                self.index += 1
                self.seen_characters += len(data)
                if self.seen_characters > self.characters:
                    raise ValueError("Backup journal state is incomplete")
                self.buffer, self.offset = data.encode("utf-8"), 0
            count = min(size - len(output), len(self.buffer) - self.offset)
            output.extend(self.buffer[self.offset : self.offset + count])
            self.offset += count
        return bytes(output)


def atomic_private(
    path: Path,
    content: bytes,
    *,
    min_free_bytes=0,
    probe_directory=None,
    outstanding_bytes=0,
):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    require_headroom(
        measure_capacity(path.parent, probe_directory=probe_directory),
        len(content),
        reserve_bytes=min_free_bytes,
        outstanding_bytes=outstanding_bytes,
    )
    temporary = path.with_name("." + path.name + "-" + secrets.token_hex(12))
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb", buffering=0) as stream:
            for offset in range(0, len(content), 64 * 1024):
                chunk = memoryview(content)[offset : offset + 64 * 1024]
                require_headroom(
                    measure_capacity(path.parent, probe_directory=probe_directory),
                    len(chunk),
                    reserve_bytes=min_free_bytes,
                    outstanding_bytes=outstanding_bytes,
                )
                if stream.write(chunk) != len(chunk):
                    raise OSError("Incomplete private recovery write")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def read_private(path: Path):
    with private_reader(path) as source:
        return source.read()


def _key_metadata(key: str, value: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"present": bool(value)}
    if key == "status":
        entry["phase"] = value.get("phase") if isinstance(value, dict) else None
    return entry


_ABSENT = object()  # Read from MongoDB: the key has no saved value.
_UNKNOWN: Any = object()  # Not in memory: MongoDB must be asked.


class ReplicaJournal:
    """Backup-channel state and send intents, stored in MongoDB with the drive.

    MongoDB is authoritative. Because the drive owner is its only writer, small
    values are also kept in memory: reads during normal work send no command.
    The copy is dropped after an uncertain write and when ownership changes.
    """

    # Characters per chunk document; UTF-8 stays well below MongoDB's 16 MiB limit.
    CHUNK = 1_000_000
    # Larger values are read from MongoDB each time instead of being kept.
    KEEP_CHARACTERS = 1_000_000

    def __init__(self, directory: Path, backend=None):
        from tgdrive.storage.mongo import (
            DatabaseUnavailable,
            MongoBackend,
            for_directory,
        )

        resolved = backend or for_directory(directory)
        if resolved is None:
            raise DatabaseUnavailable("MongoDB is required for the backup journal.")
        self.backend: MongoBackend = resolved
        self.lock = threading.RLock()
        self._resource_errors: dict[str, str] = {}
        # Entries are replaced whole and never changed in place, so a reader
        # that finds every key needs no lock.
        self._values: dict[str, Any] = {}
        self._metadata: dict[str, dict[str, Any] | None] = {}
        self._owner: object = None

    def forget(self, keys: Iterable[str] | None = None) -> None:
        """Drop the in-memory copy after another writer changed these rows."""
        with self.lock:
            for key in list(self._metadata) if keys is None else keys:
                self._values.pop(key, None)
                self._metadata.pop(key, None)

    def _keeps_copy(self) -> bool:
        """The copy is valid only while this process is the drive's one writer."""
        owner = getattr(self.backend, "token", "unowned")
        if getattr(self.backend, "_lost", False):
            owner = None
        if owner != self._owner:
            with self.lock:
                self._values.clear()
                self._metadata.clear()
                self._owner = owner
        return owner is not None

    def _keep(self, key, value, characters) -> None:
        if not self._keeps_copy():
            return
        self._metadata[key] = None if value is _ABSENT else _key_metadata(key, value)
        if characters <= self.KEEP_CHARACTERS:
            self._values[key] = value
        else:
            self._values.pop(key, None)

    def _kept(self, key, default):
        """Return a private copy of a kept value, or ``_UNKNOWN``."""
        value = self._values.get(key, _UNKNOWN)
        if value is _UNKNOWN:
            return _UNKNOWN
        return copy.deepcopy(default if value is _ABSENT else value)

    def resource_error(self):
        """Return a memoized rejection without reading the preserved value again.

        The event loop asks too, so this must not wait for the lock: a save holds it
        for as long as MongoDB does not answer. Copying the items is one step.
        """
        errors = list(self._resource_errors.items())
        if not errors:
            return None
        from tgdrive.replication.replica_activation import _resource_error

        key, reason = errors[0]
        return {
            "key": key,
            "code": "ACTIVATION_RESOURCE_LIMIT",
            "detail": str(_resource_error(reason)),
        }

    def _read(self, key, row, default):
        from tgdrive.recovery.staged_snapshot import RecoveryResourceLimit

        if key in self._resource_errors:
            from tgdrive.replication.replica_activation import _resource_error

            raise _resource_error(self._resource_errors[key]) from None
        if row is None:
            self._keep(key, _ABSENT, 0)
            return copy.deepcopy(default)
        db = self.backend.db
        # Two rows let the server close the cursor of a one-chunk value at once.
        chunks = db.replica_chunks.find({"key": key}).sort("index", 1).batch_size(2)
        try:
            source = _JournalChunks(chunks, row["length"])
            value = read_legacy_value(
                BoundedPrivateReader(source, _private_maximum_bytes())
            )
            self._keep(key, value, row["length"])
            return copy.deepcopy(value)
        except PrivateRecoveryFileTooLarge, RecoveryResourceLimit, MemoryError:
            reason = "Saved recovery journal exceeds provisional decoding limits"
        finally:
            close = getattr(chunks, "close", None)
            if close is not None:
                close()
        # Store only a reason, never the exception/traceback with its partial
        # decoded private tree. The same owned journal can now report status
        # without rebuilding a value already rejected by admission.
        self._resource_errors[key] = reason
        from tgdrive.replication.replica_activation import _resource_error

        raise _resource_error(reason) from None

    def _backfill_metadata(self, key: str, value: Any) -> dict[str, Any]:
        fields = _key_metadata(key, value)
        # Persist lazy backfill only while ownership is held.
        if not hasattr(self.backend, "token") or self.backend.token is not None:
            self.backend.write(
                self.backend.db.replica_state,
                "update_one",
                {"_id": key},
                {"$set": fields},
            )
        return fields

    def _metadata_for_key(
        self, key: str, row: dict[str, Any] | None, default: Any = None
    ) -> dict[str, Any]:
        if row is None:
            return _key_metadata(key, default)
        has_present = isinstance(row.get("present"), bool)
        has_phase = key != "status" or "phase" in row
        if has_present and has_phase:
            entry: dict[str, Any] = {"present": row["present"]}
            if key == "status":
                entry["phase"] = row.get("phase")
            return entry
        value = self._read(key, row, default)
        return self._backfill_metadata(key, value)

    def metadata(self, keys: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Read compact state presence and status phase without streaming chunks."""
        key_list = list(dict.fromkeys(keys))
        if self._keeps_copy():
            kept: dict[str, Any] = {
                key: self._metadata.get(key, _UNKNOWN) for key in key_list
            }
            if _UNKNOWN not in kept.values() and not self._resource_errors:
                return {
                    key: _key_metadata(key, None) if entry is None else dict(entry)
                    for key, entry in kept.items()
                }
        with self.lock:
            for key in key_list:
                if key in self._resource_errors:
                    from tgdrive.replication.replica_activation import _resource_error

                    raise _resource_error(self._resource_errors[key]) from None
            rows = {
                row["_id"]: row
                for row in self.backend.db.replica_state.find(
                    {"_id": {"$in": key_list}}
                )
            }
            result = {
                key: self._metadata_for_key(key, rows.get(key)) for key in key_list
            }
            if self._keeps_copy():
                for key in key_list:
                    self._metadata[key] = dict(result[key]) if key in rows else None
            return result

    def presence(self, keys: Iterable[str]) -> dict[str, bool]:
        """Return whether each key holds a truthy journal value via metadata only."""
        return {key: entry["present"] for key, entry in self.metadata(keys).items()}

    def status_phase(self, default: str | None = None) -> str | None:
        """Read the current status phase without decoding the full status payload."""
        phase = self.metadata(("status",))["status"].get("phase")
        return default if phase is None else phase

    def get(self, key, default=None) -> Any:
        if self._keeps_copy():
            value = self._kept(key, default)
            if value is not _UNKNOWN:
                return value
        with self.lock:
            row = (
                None
                if key in self._resource_errors
                else self.backend.db.replica_state.find_one({"_id": key})
            )
            return self._read(key, row, default)

    def peek(self, key) -> dict[str, Any] | None:
        """Return the kept presence and phase, or ``None``; never asks MongoDB."""
        return self._metadata.get(key)

    def get_many(self, defaults, *, retain=None, presence=()) -> dict[str, Any]:
        """Read a journal version, resolving presence-only keys via metadata."""
        presence_set = set(presence)
        with self.lock:
            for key in defaults:
                if key in self._resource_errors:
                    from tgdrive.replication.replica_activation import _resource_error

                    raise _resource_error(self._resource_errors[key]) from None
            if self._keeps_copy() and all(key in self._values for key in defaults):
                return {
                    key: bool(self._kept(key, default))
                    if key in presence_set
                    else self._kept(key, default)
                    for key, default in defaults.items()
                    if key in presence_set or retain is None or key in retain
                }
            rows = {
                row["_id"]: row
                for row in self.backend.db.replica_state.find(
                    {"_id": {"$in": list(defaults)}}
                )
            }
            result = {}
            for key, default in defaults.items():
                row = rows.get(key)
                if key in presence_set:
                    result[key] = self._metadata_for_key(key, row, default)["present"]
                    continue
                value = self._read(key, row, default)
                if retain is None or key in retain:
                    result[key] = value
                del value
            return result

    def set(self, key, value):
        self.set_many({key: value})

    def _write_state(self, values, session, *, metadata=None):
        db = self.backend.db
        self.forget(values)
        chunks, states = [], []
        for key, raw in values.items():
            if not isinstance(raw, str):
                raw = json.dumps(
                    raw, default=json_util.default, allow_nan=False, ensure_ascii=False
                )
            chunks.extend(
                {
                    "_id": f"{key}\x00{index}",
                    "key": key,
                    "index": index,
                    "data": raw[start : start + self.CHUNK],
                }
                for index, start in enumerate(range(0, len(raw), self.CHUNK))
            )
            document: dict[str, Any] = {"_id": key, "length": len(raw)}
            if metadata is not None and key in metadata:
                document["present"] = metadata[key]["present"]
                if "phase" in metadata[key]:
                    document["phase"] = metadata[key]["phase"]
            states.append(ReplaceOne({"_id": key}, document, upsert=True))
        db.replica_chunks.delete_many({"key": {"$in": list(values)}}, session=session)
        if chunks:
            db.replica_chunks.insert_many(chunks, session=session)
        db.replica_state.bulk_write(states, session=session)

    def set_many(self, values):
        """Commit related state together, including explicit null values."""
        encoded = {
            key: json.dumps(
                value, default=json_util.default, allow_nan=False, ensure_ascii=False
            )
            for key, value in values.items()
        }
        metadata = {key: _key_metadata(key, value) for key, value in values.items()}
        from tgdrive.recovery.staged_snapshot import RecoveryResourceLimit

        decoded = {}
        for key, raw in encoded.items():
            chunks = (
                {"index": index, "data": raw[start : start + self.CHUNK]}
                for index, start in enumerate(range(0, len(raw), self.CHUNK))
            )
            try:
                decoded[key] = read_legacy_value(_JournalChunks(chunks, len(raw)))
            except PrivateRecoveryFileTooLarge, RecoveryResourceLimit, MemoryError:
                from tgdrive.replication.replica_activation import _resource_error

                raise _resource_error(
                    "New recovery journal value exceeds provisional decoding limits"
                ) from None

        def write(session):
            self.backend.fence(session)
            self._write_state(encoded, session, metadata=metadata)

        with self.lock:
            try:
                self.backend.transaction(write)
            finally:
                # An uncertain commit may have installed the readable replacement.
                # Re-evaluate affected keys once after an actual write attempt.
                for key in values:
                    self._resource_errors.pop(key, None)
                self.forget(values)
            for key, raw in encoded.items():
                self._keep(key, decoded[key], len(raw))

    def intent(self, key, size):
        db = self.backend.db
        with self.lock:
            row = db.replica_copies.find_one({"_id": key})
            if row is None:
                row = {
                    "_id": key,
                    "random_id": new_send_id(),
                    "message_id": None,
                    "size": size,
                }
                self.backend.write(db.replica_copies, "insert_one", row)
            if row["size"] != size:
                raise ValueError("Replica intent size changed")
            return row["random_id"], row["message_id"]

    def confirm(self, key, message_id):
        if type(message_id) is not int or message_id <= 0:
            raise ValueError("Invalid replica confirmation")
        db = self.backend.db
        with self.lock:
            self.backend.write(
                db.replica_copies,
                "update_one",
                {"_id": key},
                {"$set": {"message_id": message_id}},
            )

    def copies(self, prefix):
        """Stream every saved copy of one channel pair with a single query."""
        with closing(
            self.backend.db.replica_copies.find(
                # ";" is the character after ":", which ends every prefix.
                {"_id": {"$gte": prefix, "$lt": prefix[:-1] + ";"}}
            ).batch_size(5000)
        ) as rows:
            yield from rows

    def copies_after(self, prefix, after, limit):
        """Return the next confirmed copies in the order of their keys."""
        rows = self.backend.db.replica_copies.find(
            {
                "_id": {"$gt": after or prefix, "$lt": prefix[:-1] + ";"},
                "message_id": {"$ne": None},
            }
        )
        return list(rows.sort("_id", 1).limit(limit))

    def import_copies(self, prefix, copies):
        """Take over confirmed (source, destination, size) copies from a backup."""
        self._write_copies(
            "bulk_write",
            [
                ReplaceOne(
                    {"_id": f"{prefix}{source}:{size}"},
                    {
                        "random_id": new_send_id(),
                        "message_id": destination,
                        "size": size,
                    },
                    upsert=True,
                )
                for source, destination, size in copies
            ],
        )

    def save_intents(self, intents):
        """Save (identity, size, send ID) rows before any of them is sent."""
        self._write_copies(
            "insert_many",
            [
                {"_id": key, "random_id": random_id, "message_id": None, "size": size}
                for key, size, random_id in intents
            ],
        )

    def save_sent(self, sent, *, verified):
        """Save accepted sends; an unverified one is read back before it is used."""
        self._write_copies(
            "bulk_write",
            [
                UpdateOne(
                    {"_id": key},
                    {"$set": {"message_id": message}, "$unset": {"unverified": ""}}
                    if key in verified
                    else {"$set": {"message_id": message, "unverified": True}},
                )
                for key, message in sent.items()
            ],
        )

    def renew_intents(self, renewed):
        """Replace the send IDs of copies that are gone or can never be confirmed."""
        self._write_copies(
            "bulk_write",
            [
                UpdateOne(
                    {"_id": key},
                    {
                        "$set": {"random_id": random_id, "message_id": None},
                        "$unset": {"unverified": "", "duplicates": ""},
                    },
                )
                for key, random_id in renewed.items()
            ],
        )

    def count_duplicates(self, keys):
        self._write_copies(
            "bulk_write",
            [UpdateOne({"_id": key}, {"$inc": {"duplicates": 1}}) for key in keys],
        )

    def _write_copies(self, method, rows):
        with self.lock:
            for start in range(0, len(rows), 1000):
                self.backend.write(
                    self.backend.db.replica_copies, method, rows[start : start + 1000]
                )

    def has_intent(self, key) -> bool:
        return self.backend.db.replica_copies.find_one({"_id": key}) is not None

    def forget_old_publications(self, channel):
        """Keep only the newest rows; the files in Telegram stay."""
        rows = [
            (row["message_id"], row["_id"])
            for row in self.copies(f"bundle:{channel}:")
            if row["message_id"]
        ]
        old = [key for _, key in sorted(rows, reverse=True)[PUBLICATIONS_KEPT:]]
        if old:
            with self.lock:
                self.backend.write(
                    self.backend.db.replica_copies,
                    "delete_many",
                    {"_id": {"$in": old}},
                )

    def owns_publication(self, channel, message_id):
        return any(
            row["message_id"] == message_id
            for kind in ("bundle", "primary-catalog")
            for row in self.copies(f"{kind}:{channel}:")
        )

    def close(self):
        self.forget()


def new_send_id() -> int:
    return secrets.randbelow(2**63 - 1) + 1


def files_in(catalog):
    stack = [catalog["root"]]
    while stack:
        node = stack.pop()
        if node["type"] == "folder":
            stack.extend(reversed(list(node["children"].values())))
        else:
            yield node


def parts_in(node):
    parts = node.get("parts") or [
        {"message_id": node["message_id"], "size": node["size"]}
    ]
    sidecars = [
        node[key] for key in ("poster", "thumbnail", "storyboard") if node.get(key)
    ]
    return [*parts, *sidecars] if sidecars else parts


def remap_catalog(catalog, channel, mapping):
    result = copy.deepcopy(catalog)
    for node in files_in(result):
        old_anchor = node["message_id"]
        node["message_id"] = mapping[str(old_anchor)]
        for part in node.get("parts", []):
            part["message_id"] = mapping[str(part["message_id"])]
        for key in ("poster", "thumbnail", "storyboard"):
            if node.get(key):
                node[key]["message_id"] = mapping[str(node[key]["message_id"])]
    # Old jobs/deletion receipts are tied to their old channel. They must never
    # replay into a recovered channel with coincidentally matching message IDs.
    result["operations"] = []
    result["deletions"] = []
    result.pop("folder_preparations", None)
    result["storage_channel_id"] = channel
    result["backed_up_revision"] = result["revision"]
    PortableCatalog.validate_payload(result)
    return result

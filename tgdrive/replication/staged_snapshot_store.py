"""V2 SQLite-staged snapshot storage, verification, and copy replay."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Callable
from contextlib import closing, contextmanager, suppress
from functools import partial
from itertools import batched, zip_longest
from pathlib import Path
from typing import Any

from tgdrive.core.concurrency import owned_worker
from tgdrive.recovery.recovery_file import (
    MAX_STAGED_RECOVERY_BYTES,
    NewerRecoveryFile,
)
from tgdrive.recovery.staged_snapshot import (
    MISSING_MESSAGE_TOP,
    is_missing_message,
    missing_stand_in,
    relocate_file,
)
from tgdrive.recovery.stopping import check_stop, stoppable_queries
from tgdrive.replication.replica_activation import (
    load_manifest,
    resource_error,
    staged_catalog,
    staged_path,
    staged_source,
)
from tgdrive.replication.replica_state import (
    PrivateRecoveryFileTooLarge,
    ReplicaJournal,
    new_send_id,
    parts_in,
)
from tgdrive.replication.replica_transport import (
    MAX_COPY_BATCH,
    MAX_READ_BATCH,
    CopyOutcome,
    CopyRequest,
)
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.capacity import (
    CapacityUnavailable,
    measure_capacity,
    probe_for_directory,
    require_headroom,
)

logger = logging.getLogger(__name__)

PROGRESS_SECONDS = 5
MAX_DUPLICATE_TRIES = 5


class _Locations:
    """Look up copies on one connection while a snapshot is written."""

    def __init__(self, path):
        self._db = sqlite3.connect(path)

    def __call__(self, source):
        row = self._db.execute(
            "SELECT COALESCE(destination,stand_in) FROM copies WHERE source=?",
            (int(source),),
        ).fetchone()
        if row is None or row[0] is None:
            raise KeyError(source)
        return row[0]

    def close(self):
        self._db.close()


class CopyMapping:
    """Disposable copy plan; the MongoDB journal remains authoritative.

    One row for each stored document of a snapshot: its confirmed copy, the send
    ID saved for it, or the reason it cannot be copied.
    """

    def __init__(
        self, directory, reserve, *, probe_directory=None, outstanding_bytes=0
    ):
        self.probe_directory = probe_directory
        self.outstanding_bytes = outstanding_bytes
        require_headroom(
            measure_capacity(directory, probe_directory=probe_directory),
            65536,
            reserve_bytes=reserve,
            outstanding_bytes=outstanding_bytes,
        )
        descriptor, path = tempfile.mkstemp(prefix=".replica-mapping-", dir=directory)
        os.close(descriptor)
        self.path, self.reserve = Path(path), reserve
        try:
            with self._write(0) as db:
                db.execute(
                    "CREATE TABLE copies(source INTEGER PRIMARY KEY,"
                    "destination INTEGER UNIQUE,size INTEGER,random_id INTEGER,"
                    "sent INTEGER,duplicates INTEGER NOT NULL DEFAULT 0,"
                    "node TEXT,name TEXT,part INTEGER NOT NULL DEFAULT 1,"
                    "missing TEXT,stand_in INTEGER UNIQUE)"
                )
                db.execute(
                    "CREATE INDEX pending ON copies(source,node) "
                    "WHERE destination IS NULL AND missing IS NULL"
                )
                db.execute(
                    "CREATE INDEX lost ON copies(node) WHERE missing IS NOT NULL"
                )
        except BaseException:
            self.path.unlink(missing_ok=True)
            raise

    @contextmanager
    def _write(self, rows):
        """Write in one transaction. A crash discards this file, so skip fsync."""
        try:
            require_headroom(
                measure_capacity(
                    self.path.parent, probe_directory=self.probe_directory
                ),
                max(65536, rows * 256),
                reserve_bytes=self.reserve,
                outstanding_bytes=self.outstanding_bytes,
            )
        except OSError as error:
            raise SettingsProblem(
                "Recovery mapping storage capacity is unavailable or full. "
                "Check the backing-capacity probe and free local disk space.",
                status=503 if isinstance(error, CapacityUnavailable) else 507,
            ) from None
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA synchronous=OFF")
            yield db
            db.commit()

    def _all(self, query, *values):
        with closing(sqlite3.connect(self.path)) as db, stoppable_queries(db):
            return db.execute(query, values).fetchall()

    def add(self, documents):
        """Add (source, size, node, name, is a file part) rows to the plan."""
        with self._write(len(documents)) as db:
            db.executemany(
                "INSERT OR IGNORE INTO copies(source,size,node,name,part) "
                "VALUES(?,?,?,?,?)",
                documents,
            )

    def load(self, prefix, rows):
        """Take over what the journal knows about these documents."""
        for batch in batched(rows, 5000, strict=False):
            check_stop()
            known = []
            for row in batch:
                source, _, size = row["_id"][len(prefix) :].partition(":")
                message, unverified = row["message_id"], row.get("unverified")
                known.append(
                    (
                        None if unverified else message,
                        message if unverified else None,
                        row["random_id"],
                        row.get("duplicates", 0),
                        int(source),
                        int(size),
                    )
                )
            with self._write(len(known)) as db:
                db.executemany(
                    "UPDATE copies SET destination=?,sent=?,random_id=?,duplicates=? "
                    "WHERE source=? AND size=?",
                    known,
                )

    def unverified(self, limit):
        return self._all(
            "SELECT source,sent,size FROM copies WHERE sent IS NOT NULL LIMIT ?", limit
        )

    def pending(self, limit):
        """Return (source, size, random_id, name) rows that still need a copy."""
        return self._all(
            "SELECT source,size,random_id,name FROM copies INDEXED BY pending "
            "WHERE destination IS NULL AND missing IS NULL ORDER BY source LIMIT ?",
            limit,
        )

    def progress(self):
        """Return (files with work left, documents left, bytes left)."""
        return self._all(
            "SELECT count(DISTINCT node),count(*),COALESCE(sum(size),0) FROM copies "
            "WHERE destination IS NULL AND missing IS NULL"
        )[0]

    def duplicates(self, source):
        return self._all("SELECT duplicates FROM copies WHERE source=?", source)[0][0]

    def set_random_ids(self, rows):
        with self._write(len(rows)) as db:
            db.executemany(
                "UPDATE copies SET random_id=?,sent=NULL,duplicates=0 WHERE source=?",
                [(random_id, source) for source, random_id in rows],
            )

    def set_copies(self, pairs):
        with self._write(len(pairs)) as db:
            db.executemany(
                "UPDATE copies SET destination=?,sent=NULL WHERE source=?",
                [(destination, source) for source, destination in pairs],
            )

    def set_missing(self, reasons):
        """List documents without a copy, each with its own stand-in ID."""
        with self._write(len(reasons)) as db:
            (lowest,) = db.execute("SELECT min(stand_in) FROM copies").fetchone()
            first = 0 if lowest is None else MISSING_MESSAGE_TOP - lowest + 1
            db.executemany(
                "UPDATE copies SET missing=?,stand_in=?,sent=NULL "
                "WHERE source=? AND missing IS NULL",
                [
                    (reason, missing_stand_in(first + index), source)
                    for index, (source, reason) in enumerate(reasons.items())
                ],
            )

    def put(self, source, destination):
        with self._write(1) as db:
            db.execute(
                "INSERT INTO copies(source,destination) VALUES(?,?) "
                "ON CONFLICT(source) DO UPDATE SET destination=excluded.destination",
                (source, destination),
            )

    def lookup(self, source):
        with closing(self.locations()) as locate:
            return locate(source)

    def locations(self):
        return _Locations(self.path)

    def pairs(self, *, reverse=False):
        with closing(sqlite3.connect(self.path)) as db, stoppable_queries(db):
            for source, destination in db.execute(
                "SELECT source,destination FROM copies "
                "WHERE destination IS NOT NULL ORDER BY source"
            ):
                yield (destination, source) if reverse else (source, destination)

    def missing(self, *, reverse=False):
        """Return messages without a copy, as the written catalog names them.

        A catalog moved to the destination has stand-ins for missing parts and
        no longer refers to missing previews.
        """
        rows = self._all(
            "SELECT stand_in FROM copies WHERE missing IS NOT NULL AND part=1 "
            "ORDER BY source"
            if reverse
            else "SELECT source FROM copies WHERE missing IS NOT NULL ORDER BY source"
        )
        return [message for (message,) in rows]

    def missing_files(self, limit):
        """Return the number of files without all their parts, and some of them."""
        (count,) = self._all(
            "SELECT count(DISTINCT node) FROM copies "
            "WHERE missing IS NOT NULL AND part=1"
        )[0]
        return count, [
            {"id": node, "name": name, "reason": reason}
            for node, name, reason in self._all(
                "SELECT node,min(name),min(missing) FROM copies "
                "WHERE missing IS NOT NULL AND part=1 GROUP BY node LIMIT ?",
                limit,
            )
        ]

    def digest(self):
        result = hashlib.sha256()
        for pair in self.pairs():
            result.update(json.dumps(pair, separators=(",", ":")).encode())
        for source in self.missing():
            result.update(json.dumps(source).encode())
        return result.hexdigest()

    def close(self):
        self.path.unlink(missing_ok=True)


class StagedSnapshotStore:
    """Owns V2 SQLite snapshot staging, verification, discard, and copy replay."""

    def __init__(
        self,
        settings,
        directory: Path,
        journal_getter: Callable[[], ReplicaJournal],
        *,
        worker: Callable[..., Any] = owned_worker,
        mapping_factory: Callable[..., CopyMapping] = CopyMapping,
        monotonic: Callable[[], float] = time.monotonic,
        remaining_staging_bytes: Callable[[], object] | None = None,
        opener: Callable[[Any], Any] | None = None,
    ):
        self.settings = settings
        self.directory = directory
        self._journal_getter = journal_getter
        self._worker = worker
        self._mapping_factory = mapping_factory
        self._monotonic = monotonic
        self._remaining_staging_bytes_cb = remaining_staging_bytes
        self._opener = opener

    @property
    def journal(self) -> ReplicaJournal:
        return self._journal_getter()

    def remaining_staging_bytes(self) -> int:
        value = (
            self._remaining_staging_bytes_cb()
            if callable(self._remaining_staging_bytes_cb)
            else 0
        )
        if type(value) is not int or value < 0:
            raise CapacityUnavailable("Cannot read current upload storage commitments")
        return value

    def _staging_paths(self):
        directory = self.directory / "recovery-staging"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        identity = secrets.token_hex(16)
        return directory / (identity + ".json"), directory / (identity + ".sqlite")

    def _stage(self, plaintext, index, outstanding_bytes):
        from tgdrive.core.encryption import key_record
        from tgdrive.recovery.staged_snapshot import stage_snapshot

        return stage_snapshot(
            plaintext,
            index,
            min_free_bytes=self.settings.min_free_bytes,
            probe_directory=probe_for_directory(self.settings, index.parent),
            outstanding_bytes=outstanding_bytes,
            encryption_record=key_record(self.settings.encryption_key),
        )

    def _describe(self, staged):
        result = {
            "staged": {
                "path": str(staged.path.relative_to(self.directory)),
                "sha256": staged.digest,
            },
            "catalog": staged_catalog(staged, staged.catalog["storage_channel_id"]),
            "replica_catalog": None,
            "credentials": staged.header["credentials"],
            "created_at": staged.header["created_at"],
            "file_count": staged.file_count,
            "total_bytes": staged.total_bytes,
        }
        if staged.header["replica"]:
            result["replica_catalog"] = staged_catalog(
                staged, staged.header["replica"]["channel"]
            )
        if staged.header.get("recovery_token"):
            result["recovery_token"] = staged.header["recovery_token"]
        return result

    def capture(self, mongo, *, outstanding_bytes: int = 0):
        """Read the live drive once and stage it as a validated index."""
        from tgdrive.recovery.snapshot_stream import write_snapshot_json

        plaintext, index = self._staging_paths()
        try:
            with os.fdopen(
                os.open(plaintext, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                "wb",
                buffering=0,
            ) as stream:
                write_snapshot_json(
                    mongo,
                    stream,
                    plaintext.parent,
                    self.settings,
                    outstanding_bytes=outstanding_bytes,
                )
            return self._describe(self._stage(plaintext, index, outstanding_bytes))
        except BaseException:
            index.unlink(missing_ok=True)
            raise
        finally:
            plaintext.unlink(missing_ok=True)

    def read_bundle(self, path, key: str, *, outstanding_bytes: int = 0):
        from cryptography.exceptions import InvalidTag

        from tgdrive.recovery.legacy_backup import (
            CHANNEL_MAGIC,
            MAX_CHANNEL_BACKUP_BYTES,
            rewrap,
        )
        from tgdrive.recovery.recovery_file import LEGACY_MAGICS, MAGIC
        from tgdrive.recovery.snapshot_stream import decrypt_snapshot
        from tgdrive.recovery.staged_snapshot import RecoveryResourceLimit
        from tgdrive.replication.replica_activation import check_recovery_key

        with Path(path).open("rb") as source:
            prefix = source.read(max(map(len, (MAGIC, *LEGACY_MAGICS))))
        magic = next(
            (known for known in (MAGIC, *LEGACY_MAGICS) if prefix.startswith(known)),
            None,
        )
        if magic is None:
            raise SettingsProblem(
                "The recovery file format is invalid or obsolete. "
                "Re-import a V2 recovery snapshot.",
                code="RECOVERY_FILE_INVALID",
                status=422,
            )
        plaintext, index = self._staging_paths()
        authenticated = False
        try:
            decrypt_snapshot(
                path,
                plaintext,
                key,
                self.settings,
                max_recovery_bytes=MAX_CHANNEL_BACKUP_BYTES
                if magic == CHANNEL_MAGIC
                else MAX_STAGED_RECOVERY_BYTES,
                max_expanded_bytes=None,
                outstanding_bytes=outstanding_bytes,
                magic=magic,
                compressed_content=magic != CHANNEL_MAGIC,
            )
            authenticated = True
            if magic != MAGIC:
                rewrap(
                    magic,
                    plaintext,
                    self.settings,
                    outstanding_bytes=outstanding_bytes,
                )
            staged = self._stage(plaintext, index, outstanding_bytes)
            with closing(staged.records("settings")) as rows:
                check_recovery_key(self.settings, {"settings": rows})
            return self._describe(staged)
        except InvalidTag:
            index.unlink(missing_ok=True)
            if magic != MAGIC:
                raise SettingsProblem(
                    "This backup was made by TGDrive 2.0, 2.1 or 2.2. Open it in "
                    "Backups with its original recovery key: the exported key, or "
                    "the former MONGODB_BACKUP_KEY. Nothing was changed.",
                    code="LEGACY_BACKUP_REQUIRES_UPGRADE",
                    status=409,
                ) from None
            raise SettingsProblem(
                "This backup was made with another ENCRYPTION_KEY, or its file is "
                "damaged; the two look the same. Nothing was changed. Use the "
                "original key, or another copy of the file. A file from TGDrive 2.2 "
                "opens with its own recovery key instead.",
                code="BACKUP_KEY_MISMATCH",
                status=409,
            ) from None
        except NewerRecoveryFile as error:
            index.unlink(missing_ok=True)
            raise SettingsProblem(
                str(error), code="RECOVERY_FILE_NEWER", status=409
            ) from None
        except RecoveryResourceLimit, PrivateRecoveryFileTooLarge, MemoryError:
            index.unlink(missing_ok=True)
            raise resource_error(
                "Recovery metadata exceeds provisional resource admission limits"
            ) from None
        except SettingsProblem, OSError:
            index.unlink(missing_ok=True)
            raise
        except Exception:
            index.unlink(missing_ok=True)
            raise SettingsProblem(
                "Authenticated recovery metadata is invalid; nothing changed."
                if authenticated
                else "The recovery file is malformed or incomplete; nothing changed.",
                code="RECOVERY_FILE_INVALID",
                status=422,
            ) from None
        finally:
            plaintext.unlink(missing_ok=True)

    def open(self, value):
        return staged_source(self.settings, value["staged"])

    def discard(self, value) -> None:
        if not value or "staged" not in value:
            return
        references = self.journal.get_many(
            {"job": None, "candidate": None, "activation": None}
        )
        if references.pop("activation"):
            return
        if any(
            row and row.get("staged") == value["staged"] for row in references.values()
        ):
            return
        try:
            manifest = load_manifest(self.settings)
        except Exception:
            # The durable manifest is authoritative even if its separate journal
            # flag never committed. Preserve indexes when it cannot be inspected.
            return
        if manifest and manifest["candidate"].get("staged") == value["staged"]:
            return
        from tgdrive.recovery.snapshot_stream import _sync_directory

        # Checking the content first would read a large index only to delete it.
        path = staged_path(self.settings, value["staged"])
        try:
            path.unlink()
        except FileNotFoundError:
            return
        _sync_directory(path.parent)

    def remove_leftovers(self) -> None:
        """Delete files that a killed process left behind.

        Only for the start of TGDrive, before a backup or restore uses these
        folders. An index that a saved step still needs is kept.
        """
        try:
            saved = self.journal.get_many(
                {"job": None, "candidate": None, "activation": None}
            )
            if saved.pop("activation"):
                return
            manifest = load_manifest(self.settings)
            needed = [*saved.values(), (manifest or {}).get("candidate")]
            kept = {
                staged_path(self.settings, row["staged"])
                for row in needed
                if row and row.get("staged")
            }
            leftovers = [
                *self.directory.glob(".replica-*"),
                *self.directory.glob(".pinned-*"),
                *(self.directory / "recovery-staging").glob("*"),
                *(self.directory / "replica-bundles").glob(".*"),
                *(self.settings.resolved_cache_dir / "mongo-backups").glob(".*"),
            ]
            for path in leftovers:
                if path in kept:
                    continue
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink()
        except Exception as error:
            logger.warning(
                "Could not look for files of an interrupted backup (%s)",
                type(error).__name__,
            )

    @staticmethod
    def staged_fields(bundle):
        return {name: bundle[name] for name in ("staged", "file_count", "total_bytes")}

    @staticmethod
    def _branch(staged, channel):
        return channel if channel != staged.catalog["storage_channel_id"] else None

    async def documents(self, staged, channel, sequence=0):
        """Yield (position, files, their documents) for bounded catalog pages.

        A document is (message, size, node, name, is a file part). Previews are
        the documents a restored file can do without.
        """
        branch = self._branch(staged, channel)

        def page(after):
            rows = staged.nodes_after(after, branch, limit=1000)
            files, documents = 0, []
            for _, node in rows:
                if node["kind"] != "file":
                    continue
                files += 1
                required = len(node.get("parts") or [None])
                documents.extend(
                    (
                        part["message_id"],
                        part["size"],
                        node["_id"],
                        node["name"],
                        index < required,
                    )
                    for index, part in enumerate(parts_in(node))
                )
            return rows[-1][0] if rows else None, files, documents

        while True:
            sequence, files, documents = await self._worker(page, sequence)
            if sequence is None:
                return
            yield sequence, files, documents

    @staticmethod
    def writer_options(staged, mapping, options):
        result = {
            name: item for name, item in options.items() if name != "copy_mapping"
        }
        reverse = result.pop("reverse", False)
        if mapping is not None:
            if result.get("target_channel") is not None:
                result["mapping"] = mapping.locations()
            result["replica_mapping"] = mapping.pairs(reverse=reverse)
            result["replica_missing"] = mapping.missing(reverse=reverse)
        elif result.get("replica_channel") is not None:
            result["replica_mapping"] = staged.copied()
            result["replica_missing"] = staged.missing()
        return result

    def stage_bundle(
        self,
        value,
        credentials,
        key: str,
        recovery_token,
        options,
        *,
        outstanding_bytes: int = 0,
    ):
        from tgdrive.recovery.snapshot_stream import write_staged_snapshot
        from tgdrive.recovery.staged_snapshot import validate_snapshot

        staged = self.open(value)
        mapping = options.get("copy_mapping")
        identity = {
            "staged": staged.digest,
            "credentials": credentials,
            "key": hashlib.sha256(key.encode()).hexdigest(),
            "token": recovery_token,
            "options": {
                name: item for name, item in options.items() if name != "copy_mapping"
            },
            "mapping": mapping.digest() if mapping is not None else None,
        }
        digest = hashlib.sha256(
            json.dumps(identity, sort_keys=True).encode()
        ).hexdigest()
        path = self.directory / "replica-bundles" / (digest + ".tgdb")
        saved = self.journal.get("staged_publication", {})
        credentials_digest = hashlib.sha256(
            json.dumps(credentials, sort_keys=True).encode()
        ).hexdigest()
        # Re-encrypt with a fresh nonce and ciphertext digest if the local bundle was
        # lost so replays never reuse an upload intent for different AES-GCM bytes.
        if saved.get("digest") == digest and path.exists():
            with path.open("rb") as source:
                ciphertext_digest = hashlib.file_digest(source, "sha256").hexdigest()
            if ciphertext_digest != saved["sha256"]:
                raise ValueError(
                    "The staged recovery file changed; nothing was published"
                )
        else:
            writer_options = self.writer_options(staged, mapping, options)
            _, _, ciphertext_digest = write_staged_snapshot(
                staged,
                path,
                bytes.fromhex(key.strip()),
                self.settings,
                validate_snapshot=partial(
                    validate_snapshot,
                    min_free_bytes=self.settings.min_free_bytes,
                    probe_directory=probe_for_directory(self.settings, path.parent),
                    outstanding_bytes=outstanding_bytes,
                ),
                credentials=credentials,
                recovery_token=recovery_token,
                outstanding_bytes=outstanding_bytes,
                **writer_options,
                max_expanded_bytes=None,
                max_recovery_bytes=MAX_STAGED_RECOVERY_BYTES,
            )
            self.journal.set(
                "staged_publication", {"digest": digest, "sha256": ciphertext_digest}
            )
        return (
            digest,
            path,
            2,
            ciphertext_digest,
            path.stat().st_size,
            credentials_digest,
        )

    def derive(self, candidate, credentials, options, *, outstanding_bytes: int = 0):
        from tgdrive.recovery.snapshot_stream import write_staged_json

        staged = self.open(candidate)
        plaintext, index = self._staging_paths()
        try:
            write_staged_json(
                staged,
                plaintext,
                self.settings,
                credentials=credentials,
                max_expanded_bytes=None,
                outstanding_bytes=outstanding_bytes,
                **self.writer_options(staged, options.get("copy_mapping"), options),
            )
            result = self._describe(self._stage(plaintext, index, outstanding_bytes))
            return {
                name: result[name]
                for name in (
                    "staged",
                    "catalog",
                    "credentials",
                    "file_count",
                    "total_bytes",
                )
            }
        except BaseException:
            index.unlink(missing_ok=True)
            raise
        finally:
            plaintext.unlink(missing_ok=True)

    async def copy_staged(
        self,
        transport: Any,
        value,
        destination,
        *,
        update: Callable[..., Any],
        stopped: Callable[[], bool],
    ) -> CopyMapping | None:
        """Copy every document that has no confirmed copy yet.

        The journal is read once, new documents are copied in groups, and each
        group is saved as soon as it is known. Documents Telegram no longer has
        are listed instead of stopping the backup. Returns ``None`` when the
        owner paused; the caller closes the returned mapping.
        """
        staged = await self._worker(self._opener or self.open, value)
        source = value["catalog"]["storage_channel_id"]
        prefix = f"{value['catalog']['drive_id']}:{source}:{destination}:"
        outstanding_bytes = self.remaining_staging_bytes()
        created: list[CopyMapping] = []

        def allocate():
            created.append(
                self._mapping_factory(
                    self.directory,
                    self.settings.min_free_bytes,
                    probe_directory=probe_for_directory(self.settings, self.directory),
                    outstanding_bytes=outstanding_bytes,
                )
            )
            return created[0]

        complete = False
        try:
            mapping = await self._worker(allocate)
            files = parts = size = 0
            async for _, found, documents in self.documents(staged, source):
                if stopped():
                    return None
                files += found
                parts += len(documents)
                size += sum(document[1] for document in documents)
                await self._worker(self._plan, mapping, documents)
            await self._worker(
                lambda: mapping.load(prefix, self.journal.copies(prefix))
            )

            async def report(**values):
                left = await self._worker(mapping.progress)
                await self._worker(
                    update,
                    total_files=files,
                    total_parts=parts,
                    total_bytes=size,
                    done_files=files - left[0],
                    done_parts=parts - left[1],
                    done_bytes=size - left[2],
                    **values,
                )

            await report(current_file="")
            try:
                await self._confirm_sent(
                    transport, mapping, prefix, source, destination
                )
                reported = self._monotonic()
                while group := await self._worker(mapping.pending, MAX_COPY_BATCH):
                    if stopped():
                        await report()
                        return None
                    await self._copy_group(
                        transport, mapping, prefix, source, destination, group, stopped
                    )
                    if self._monotonic() - reported >= PROGRESS_SECONDS:
                        await report(current_file=group[-1][3])
                        reported = self._monotonic()
            except Exception:
                with suppress(Exception):
                    await report()
                raise
            if stopped():
                await report()
                return None
            await report(current_file="")
            complete = True
            return mapping
        finally:
            if not complete and created:
                await self._worker(created[0].close)

    @staticmethod
    def _plan(mapping, documents):
        mapping.add(documents)
        # A part that was already missing when this catalog was restored.
        if lost := {
            document[0]: "missing"
            for document in documents
            if is_missing_message(document[0])
        }:
            mapping.set_missing(lost)

    async def _confirm_sent(self, transport, mapping, prefix, source, destination):
        """Finish the check of sends that an earlier failure interrupted."""
        while rows := await self._worker(mapping.unverified, MAX_READ_BATCH):
            confirmed = await transport.confirmed_copies(source, destination, rows)

            def save(rows=rows, confirmed=confirmed):
                keys = {
                    original: f"{prefix}{original}:{size}" for original, _, size in rows
                }
                kept = [row[:2] for row in rows if row[0] in confirmed]
                if kept:
                    self.journal.save_sent(
                        {keys[original]: sent for original, sent in kept},
                        verified={keys[original] for original, _ in kept},
                    )
                    mapping.set_copies(kept)
                lost = [
                    (row[0], new_send_id()) for row in rows if row[0] not in confirmed
                ]
                if lost:
                    self.journal.renew_intents(
                        {keys[original]: send_id for original, send_id in lost}
                    )
                    mapping.set_random_ids(lost)

            await self._worker(save)

    async def _copy_group(
        self, transport, mapping, prefix, source, destination, group, stopped
    ):
        outcome = CopyOutcome()

        def requests():
            unsaved = [
                (original, new_send_id())
                for original, _, random_id, _ in group
                if random_id is None
            ]
            send_ids = dict(unsaved)
            if unsaved:
                sizes = {row[0]: row[1] for row in group}
                self.journal.save_intents(
                    [
                        (f"{prefix}{original}:{sizes[original]}", sizes[original], send)
                        for original, send in unsaved
                    ]
                )
                mapping.set_random_ids(unsaved)
            return [
                CopyRequest(original, size, random_id or send_ids[original])
                for original, size, random_id, _ in group
            ]

        def save():
            keys = {row[0]: f"{prefix}{row[0]}:{row[1]}" for row in group}
            if outcome.sent:
                self.journal.save_sent(
                    {keys[original]: sent for original, sent in outcome.sent.items()},
                    verified={keys[original] for original in outcome.verified},
                )
                mapping.set_copies(
                    [
                        (original, sent)
                        for original, sent in outcome.sent.items()
                        if original in outcome.verified
                    ]
                )
            if outcome.unavailable:
                mapping.set_missing(outcome.unavailable)
            if outcome.in_flight:
                self._save_in_flight(mapping, keys, outcome.in_flight)

        group_requests = await self._worker(requests)
        try:
            await transport.copy_many(
                source, destination, group_requests, outcome, stopped=stopped
            )
        finally:
            await self._worker(save)

    def _save_in_flight(self, mapping, keys, originals):
        """Give up on a send ID that Telegram keeps calling a duplicate.

        The first send has finished long before the last try, but its message ID
        is unknown. A second copy under a new ID is harmless.
        """
        stuck = [
            (original, new_send_id())
            for original in originals
            if mapping.duplicates(original) + 1 >= MAX_DUPLICATE_TRIES
        ]
        if stuck:
            self.journal.renew_intents(
                {keys[original]: send_id for original, send_id in stuck}
            )
            mapping.set_random_ids(stuck)
        renewed = {original for original, _ in stuck}
        if waiting := [keys[row] for row in originals if row not in renewed]:
            self.journal.count_duplicates(waiting)

    def staged_pin_matches(self, pinned, candidate, mapping: CopyMapping, target):
        if "staged" not in pinned:
            return False
        expected, actual = self.open(candidate), self.open(pinned)
        if (
            expected.catalog["drive_id"] != actual.catalog["drive_id"]
            or expected.catalog["revision"] != actual.catalog["revision"]
        ):
            return False
        source = candidate["catalog"]["storage_channel_id"]
        source_branch = self._branch(expected, source)
        target_branch = self._branch(actual, target)
        if target_branch is not None and actual.header["replica"] != {
            "channel": target
        }:
            return False
        with (
            closing(expected.nodes(source_branch)) as originals,
            closing(actual.nodes(target_branch)) as replacements,
            closing(mapping.locations()) as locate,
        ):
            for old, new in zip_longest(originals, replacements):
                if old is None or new is None:
                    return False
                if relocate_file(old, locate) != new:
                    return False
        return True

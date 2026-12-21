"""V2 SQLite-staged snapshot storage, verification, and copy replay."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import sqlite3
import tempfile
import time
from collections.abc import Callable
from contextlib import closing, suppress
from functools import partial
from itertools import zip_longest
from pathlib import Path
from typing import Any

from tgdrive.core.concurrency import owned_worker
from tgdrive.recovery.recovery_file import (
    MAX_STAGED_RECOVERY_BYTES,
    LegacyRecoveryFile,
)
from tgdrive.replication.replica_activation import (
    load_manifest,
    resource_error,
    staged_catalog,
    staged_source,
)
from tgdrive.replication.replica_state import (
    PrivateRecoveryFileTooLarge,
    ReplicaJournal,
    parts_in,
)
from tgdrive.replication.replica_transport import (
    MAX_VERIFY_BATCH,
    BatchVerifyTransport,
)
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.capacity import (
    CapacityUnavailable,
    measure_capacity,
    probe_for_directory,
    require_headroom,
)


class CopyMapping:
    """Disposable copy lookup; the MongoDB journal remains authoritative."""

    def __init__(
        self, directory, reserve, *, probe_directory=None, outstanding_bytes=0
    ):
        self.probe_directory = probe_directory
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
            with closing(sqlite3.connect(self.path)) as db:
                db.execute(
                    "CREATE TABLE copies(source INTEGER PRIMARY KEY,"
                    "destination INTEGER UNIQUE)"
                )
                db.commit()
        except BaseException:
            self.path.unlink(missing_ok=True)
            raise

    def put(self, source, destination, *, outstanding_bytes=0):
        try:
            require_headroom(
                measure_capacity(
                    self.path.parent, probe_directory=self.probe_directory
                ),
                65536,
                reserve_bytes=self.reserve,
                outstanding_bytes=outstanding_bytes,
            )
        except OSError as error:
            raise SettingsProblem(
                "Recovery mapping storage capacity is unavailable or full. "
                "Check the backing-capacity probe and free local disk space.",
                status=503 if isinstance(error, CapacityUnavailable) else 507,
            ) from None
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                "INSERT INTO copies VALUES(?,?) ON CONFLICT(source) "
                "DO UPDATE SET destination=excluded.destination",
                (source, destination),
            )
            db.commit()

    def lookup(self, source):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT destination FROM copies WHERE source=?", (int(source),)
            ).fetchone()
        if row is None:
            raise KeyError(source)
        return row[0]

    def pairs(self, *, reverse=False):
        with closing(sqlite3.connect(self.path)) as db:
            for source, destination in db.execute(
                "SELECT source,destination FROM copies ORDER BY source"
            ):
                yield (destination, source) if reverse else (source, destination)

    def digest(self):
        result = hashlib.sha256()
        for pair in self.pairs():
            result.update(json.dumps(pair, separators=(",", ":")).encode())
        return result.hexdigest()

    def close(self):
        self.path.unlink(missing_ok=True)


def _mapped_file_node(node: dict[str, Any], mapping: CopyMapping) -> dict[str, Any]:
    """Return a shallow copy of a file node with mapped IDs, without mutation."""
    if node["kind"] != "file":
        return node
    mapped: dict[str, Any] = {**node, "message_id": mapping.lookup(node["message_id"])}
    parts = node.get("parts")
    if parts:
        mapped["parts"] = [
            {**part, "message_id": mapping.lookup(part["message_id"])} for part in parts
        ]
    for key in ("poster", "thumbnail", "storyboard"):
        sidecar = node.get(key)
        if sidecar:
            mapped[key] = {
                **sidecar,
                "message_id": mapping.lookup(sidecar["message_id"]),
            }
    return mapped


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

    def capture(self, mongo, key: str, *, outstanding_bytes: int = 0):
        from tgdrive.recovery.snapshot_stream import write_recovery_snapshot
        from tgdrive.recovery.staged_snapshot import validate_snapshot

        path = self.directory / (".replica-capture-" + secrets.token_hex(12))
        try:
            write_recovery_snapshot(
                mongo,
                path,
                bytes.fromhex(key),
                self.settings,
                validate_snapshot=partial(
                    validate_snapshot,
                    min_free_bytes=self.settings.min_free_bytes,
                    probe_directory=probe_for_directory(self.settings, path.parent),
                    outstanding_bytes=outstanding_bytes,
                ),
                outstanding_bytes=outstanding_bytes,
                max_records=None,
                max_database_bytes=None,
                max_expanded_bytes=None,
                max_recovery_bytes=MAX_STAGED_RECOVERY_BYTES,
            )
            return self.read_bundle(path, key, outstanding_bytes=outstanding_bytes)
        finally:
            path.unlink(missing_ok=True)

    def read_bundle(self, path, key: str, *, outstanding_bytes: int = 0):
        from cryptography.exceptions import InvalidTag

        from tgdrive.recovery.recovery_file import LEGACY_MAGICS, MAGIC
        from tgdrive.recovery.snapshot_stream import decrypt_snapshot
        from tgdrive.recovery.staged_snapshot import (
            RecoveryResourceLimit,
            stage_snapshot,
        )
        from tgdrive.replication.replica_activation import check_recovery_key

        with Path(path).open("rb") as source:
            prefix = source.read(max(map(len, (MAGIC, *LEGACY_MAGICS))))
        if prefix.startswith(LEGACY_MAGICS):
            raise LegacyRecoveryFile
        if not prefix.startswith(MAGIC):
            raise SettingsProblem(
                "The recovery file format is invalid or obsolete. "
                "Re-import a V2 recovery snapshot.",
                code="RECOVERY_FILE_INVALID",
                status=422,
            )
        directory = self.directory / "recovery-staging"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        identity = secrets.token_hex(16)
        plaintext, index = (
            directory / (identity + ".json"),
            directory / (identity + ".sqlite"),
        )
        authenticated = False
        try:
            decrypt_snapshot(
                path,
                plaintext,
                key,
                self.settings,
                max_recovery_bytes=MAX_STAGED_RECOVERY_BYTES,
                max_expanded_bytes=None,
                outstanding_bytes=outstanding_bytes,
            )
            authenticated = True
            staged = stage_snapshot(
                plaintext,
                index,
                min_free_bytes=self.settings.min_free_bytes,
                probe_directory=probe_for_directory(self.settings, index.parent),
                outstanding_bytes=outstanding_bytes,
            )
            with closing(staged.records("settings")) as rows:
                check_recovery_key(self.settings, {"settings": rows})
            result = {
                "staged": {
                    "path": str(index.relative_to(self.directory)),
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
        except InvalidTag:
            index.unlink(missing_ok=True)
            raise SettingsProblem(
                "ENCRYPTION_KEY cannot authenticate this recovery file. Use the "
                "original deployment key; nothing was changed.",
                code="BACKUP_KEY_MISMATCH",
                status=409,
            ) from None
        except RecoveryResourceLimit, PrivateRecoveryFileTooLarge, MemoryError:
            index.unlink(missing_ok=True)
            raise resource_error(
                "Recovery metadata exceeds provisional resource admission limits"
            ) from None
        except LegacyRecoveryFile, SettingsProblem, OSError:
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

        try:
            staged = self.open(value)
        except FileNotFoundError:
            return
        staged.path.unlink()
        _sync_directory(staged.path.parent)

    @staticmethod
    def staged_fields(bundle):
        return {name: bundle[name] for name in ("staged", "file_count", "total_bytes")}

    @staticmethod
    def stats(staged, channel):
        files = parts = size = 0
        branch = channel if channel != staged.catalog["storage_channel_id"] else None
        with closing(staged.nodes(branch)) as nodes:
            for node in nodes:
                if node["kind"] == "file":
                    files += 1
                    for part in parts_in(node):
                        parts += 1
                        size += part["size"]
        return files, parts, size

    async def files(self, staged, channel):
        sequence = 0
        branch = channel if channel != staged.catalog["storage_channel_id"] else None
        while row := await self._worker(staged.node_after, sequence, branch):
            sequence, node = row
            if node["kind"] == "file":
                yield node

    @staticmethod
    def writer_options(staged, mapping, options):
        result = {
            name: item for name, item in options.items() if name != "copy_mapping"
        }
        reverse = result.pop("reverse", False)
        if mapping is not None:
            if result.get("target_channel") is not None:
                result["mapping"] = mapping.lookup
            result["replica_mapping"] = mapping.pairs(reverse=reverse)
        elif result.get("replica_channel") is not None:

            def pairs():
                with closing(staged._connect()) as db:
                    yield from db.execute(
                        "SELECT source,destination FROM mappings ORDER BY source"
                    )

            result["replica_mapping"] = pairs()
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
        from tgdrive.recovery.staged_snapshot import stage_snapshot

        staged = self.open(candidate)
        directory = self.directory / "recovery-staging"
        identity = secrets.token_hex(16)
        plaintext, index = (
            directory / (identity + ".json"),
            directory / (identity + ".sqlite"),
        )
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
            result = stage_snapshot(
                plaintext,
                index,
                min_free_bytes=self.settings.min_free_bytes,
                probe_directory=probe_for_directory(self.settings, index.parent),
                outstanding_bytes=outstanding_bytes,
            )
            return {
                "staged": {
                    "path": str(index.relative_to(self.directory)),
                    "sha256": result.digest,
                },
                "catalog": staged_catalog(result, result.catalog["storage_channel_id"]),
                "credentials": result.header["credentials"],
                "file_count": result.file_count,
                "total_bytes": result.total_bytes,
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
        recovery: bool = False,
        update: Callable[..., Any],
        is_stopped: Callable[..., Any],
    ):
        staged = await self._worker(self._opener or self.open, value)
        source = value["catalog"]["storage_channel_id"]
        files, parts, size = await self._worker(self.stats, staged, source)
        await self._worker(
            update,
            total_files=files,
            total_parts=parts,
            total_bytes=size,
            done_files=0,
            done_parts=0,
            done_bytes=0,
        )
        created: list[CopyMapping] = []
        complete = False
        done_files = done_parts = done_bytes = 0
        try:
            outstanding_bytes = self.remaining_staging_bytes()

            def allocate():
                mapping_obj = self._mapping_factory(
                    self.directory,
                    self.settings.min_free_bytes,
                    probe_directory=probe_for_directory(self.settings, self.directory),
                    outstanding_bytes=outstanding_bytes,
                )
                created.append(mapping_obj)
                return mapping_obj

            mapping = await self._worker(allocate)
            batch: list[tuple[int, int, int]] = []
            copy_transport: Any = transport
            batch_transport: BatchVerifyTransport | None = (
                transport if isinstance(transport, BatchVerifyTransport) else None
            )
            if batch_transport is not None:

                async def verify_batch():
                    if batch:
                        await batch_transport.verify_many(
                            destination,
                            [(message, length) for _, message, length in batch],
                        )
                        for original, message, _length in batch:
                            await self._worker(
                                mapping.put,
                                original,
                                message,
                                outstanding_bytes=self.remaining_staging_bytes(),
                            )
                        batch.clear()

                async for node in self.files(staged, source):
                    for part in parts_in(node):
                        if await is_stopped(recovery=recovery):
                            return None
                        identity = (
                            f"{value['catalog']['drive_id']}:{source}:{destination}:"
                            f"{part['message_id']}:{part['size']}"
                        )
                        _, message = await self._worker(
                            self.journal.intent, identity, part["size"]
                        )
                        if message is not None:
                            batch.append((part["message_id"], message, part["size"]))
                            if len(batch) == MAX_VERIFY_BATCH:
                                await verify_batch()
                await verify_batch()
            next_progress = 0.0
            async for node in self.files(staged, source):
                for part in parts_in(node):
                    if await is_stopped(recovery=recovery):
                        await self._worker(
                            update,
                            done_files=done_files,
                            done_parts=done_parts,
                            done_bytes=done_bytes,
                        )
                        return None
                    identity = (
                        f"{value['catalog']['drive_id']}:{source}:{destination}:"
                        f"{part['message_id']}:{part['size']}"
                    )
                    random_id, message = await self._worker(
                        self.journal.intent, identity, part["size"]
                    )
                    if message is None:
                        message = await copy_transport.copy(
                            source,
                            part["message_id"],
                            destination,
                            random_id=random_id,
                            expected_size=part["size"],
                        )
                        await self._worker(self.journal.confirm, identity, message)
                    else:
                        try:
                            verified = await self._worker(
                                mapping.lookup, part["message_id"]
                            )
                        except KeyError:
                            verified = None
                        if verified != message:
                            await copy_transport.verify(
                                destination, message, part["size"]
                            )
                    await self._worker(
                        mapping.put,
                        part["message_id"],
                        message,
                        outstanding_bytes=self.remaining_staging_bytes(),
                    )
                    done_parts += 1
                    done_bytes += part["size"]
                    if self._monotonic() >= next_progress:
                        await self._worker(
                            update,
                            current_file=node["name"],
                            done_files=done_files,
                            done_parts=done_parts,
                            done_bytes=done_bytes,
                        )
                        next_progress = self._monotonic() + 1
                    await asyncio.sleep(0)
                done_files += 1
            complete = True
            await self._worker(
                update,
                done_files=done_files,
                done_parts=done_parts,
                done_bytes=done_bytes,
            )
            return mapping
        except Exception:
            if done_parts:
                with suppress(Exception):
                    await self._worker(
                        update,
                        done_files=done_files,
                        done_parts=done_parts,
                        done_bytes=done_bytes,
                    )
            raise
        finally:
            if not complete and created:
                await self._worker(created[0].close)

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
        source_branch = (
            source if source != expected.catalog["storage_channel_id"] else None
        )
        target_branch = (
            target if target != actual.catalog["storage_channel_id"] else None
        )
        if target_branch is not None and actual.header["replica"] != {
            "channel": target
        }:
            return False
        with (
            closing(expected.nodes(source_branch)) as originals,
            closing(actual.nodes(target_branch)) as replacements,
        ):
            for old, new in zip_longest(originals, replacements):
                if old is None or new is None:
                    return False
                if _mapped_file_node(old, mapping) != new:
                    return False
        return True

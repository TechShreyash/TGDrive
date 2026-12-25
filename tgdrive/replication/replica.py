"""Optional independent channel copies with crash-resumable, explicit recovery."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial

from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.replication.replica_activation import (
    LEGACY_RECOVERY_RECORD_ACTION,
    LEGACY_RECOVERY_RECORD_CODE,
    is_legacy_inline_candidate,
)
from tgdrive.replication.replica_recovery import ReplicaRecovery
from tgdrive.replication.replica_state import ReplicaJournal
from tgdrive.replication.staged_snapshot_store import (
    CopyMapping,
    StagedSnapshotStore,
)
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.telegram.main_bot import bot_id

_worker = owned_worker
_CopyMapping = CopyMapping

HEALTH_CHECK_INTERVAL_SECONDS = 60 * 60
BACKUP_BATCH_SECONDS = 60
logger = logging.getLogger(__name__)


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class StartupRecoveryEvidence:
    pending_recovery: bool
    existing_drive: bool


_SAVED_STATE_KEYS = (
    "config",
    "status",
    "job",
    "candidate",
    "recovery",
    "activation",
    "restore_point",
)


class ChannelReplica:
    def __init__(self, settings, runtime, *, transport_factory=None):
        from tgdrive.replication.replica_transport import (
            ReplicaRequestPacer,
            ReplicaTransport,
        )

        self.settings, self.runtime = settings, runtime
        self._request_pacer = ReplicaRequestPacer()
        self.factory = transport_factory or partial(
            ReplicaTransport,
            pacer=self._request_pacer,
            bandwidth=getattr(runtime, "bandwidth", None),
        )
        self.directory = settings.resolved_data_dir
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.journal = ReplicaJournal(self.directory, getattr(runtime, "mongo", None))
        self._staged = self._build_staged_store()
        self._recovery = ReplicaRecovery(self)
        self._task = None
        self._wake = asyncio.Event()
        self._operation = asyncio.Lock()
        self.control = asyncio.Lock()
        self._recovery_pin_generation = 0
        self._closed = False

    def _build_staged_store(self) -> StagedSnapshotStore:
        return StagedSnapshotStore(
            getattr(self, "settings", None),
            self.directory,
            lambda: self.journal,
            worker=self._run_worker,
            mapping_factory=lambda *args, **kwargs: _CopyMapping(*args, **kwargs),
            monotonic=lambda: time.monotonic(),
            remaining_staging_bytes=self._runtime_remaining_staging_bytes,
            opener=self._open_staged,
        )

    def _staged_store(self) -> StagedSnapshotStore:
        store = getattr(self, "_staged", None)
        if store is None:
            store = self._build_staged_store()
            self._staged = store
        return store

    def _run_worker(self, function, *args, **kwargs):
        return _worker(function, *args, **kwargs)

    def _runtime_remaining_staging_bytes(self) -> object:
        callback = getattr(
            getattr(self, "runtime", None), "_remaining_staging_bytes", None
        )
        return callback() if callable(callback) else 0

    @property
    def blocked(self):
        try:
            state = self._check_saved_state()
        except Exception:
            if self._resource_error():
                return True
            raise
        return bool(state["recovery"] or state["activation"])

    def _resource_error(self):
        problem = getattr(self.journal, "resource_error", lambda: None)()
        if problem:
            return problem
        activation_error = getattr(self.runtime, "_activation_unavailable", None)
        activation_code = getattr(activation_error, "code", None)
        if activation_code == "ACTIVATION_RESOURCE_LIMIT":
            return {
                "key": "activation",
                "code": activation_code,
                "detail": str(activation_error),
            }
        return None

    def _check_resources(self):
        problem = self._resource_error()
        if problem:
            from tgdrive.replication.replica_activation import ActivationError

            raise ActivationError(problem["detail"], code=problem["code"])

    def _check_saved_state(self):
        self._check_resources()
        return self.journal.presence(_SAVED_STATE_KEYS)

    def startup_recovery_evidence(self) -> StartupRecoveryEvidence:
        pending = ("candidate", "recovery", "activation")
        existing = ("config", "job", "restore_point")
        saved = self._check_saved_state()
        return StartupRecoveryEvidence(
            pending_recovery=any(saved[key] for key in pending),
            existing_drive=any(saved[key] for key in existing),
        )

    def status(self):
        from tgdrive.replication.replica_activation import LEGACY_RECOVERY_RECORD_DETAIL

        problem = self._resource_error()
        saved = {
            "config": {},
            "status": {},
            "report": [],
            "restore_point": None,
            "candidate": None,
            "job": None,
        }
        if not problem:
            try:
                saved = self.journal.get_many(saved)
            except Exception:
                problem = self._resource_error()
                if not problem:
                    raise
        from tgdrive.core.runtime import drive_admission

        config, state = saved["config"], saved["status"]
        store = getattr(self.runtime, "store", None)
        revision = store.revision if store else 0
        result = {
            "enabled": bool(config.get("enabled")),
            "configured": bool(config),
            "recovery_only": drive_admission(
                self.runtime, check_replica=False
            ).recovery_only,
            "phase": "idle" if config else "disabled",
            "source_channel": self.settings.storage_channel,
            "backup_channel": config.get("channel"),
            "revision": revision,
            "protected_revision": 0,
            "last_success_at": None,
            "current_file": "",
            "total_files": 0,
            "done_files": 0,
            "total_parts": 0,
            "done_parts": 0,
            "total_bytes": 0,
            "done_bytes": 0,
            "error": None,
            **state,
            "backup_discovery_unconfirmed": bool(
                getattr(self.runtime, "backup_discovery_unconfirmed", False)
                and not saved["candidate"]
            ),
            "report": saved["report"],
            "restore_point": saved["restore_point"],
        }
        result["pending_revision"] = max(0, revision - result["protected_revision"])
        try:
            result["backup_file_available"] = self.backup_file() is not None
        except Exception:
            if not self._resource_error():
                raise
            result["backup_file_available"] = False
            problem = self._resource_error()
        result["file_restore_allowed"] = not self.settings.demo_mode
        if problem:
            result.update(
                phase="error",
                error={
                    "code": problem["code"],
                    "detail": problem["detail"],
                    "action": (
                        "Stop and preserve the old deployment. Follow the separate "
                        "recovery deployment procedure only with an intact compatible "
                        "recovery file; without it, preserve the pending record for "
                        "review."
                    ),
                    "retry_at": 0,
                },
                file_restore_allowed=False,
            )
            return result
        candidate = saved["candidate"]
        if is_legacy_inline_candidate(candidate):
            result["phase"] = "error"
            result["error"] = {
                "code": LEGACY_RECOVERY_RECORD_CODE,
                "detail": LEGACY_RECOVERY_RECORD_DETAIL,
                "action": LEGACY_RECOVERY_RECORD_ACTION,
                "retry_at": 0,
            }
        elif candidate:
            catalog = candidate["catalog"]
            result["recovery_candidate"] = {
                "revision": catalog["revision"],
                "channel": catalog["storage_channel_id"],
                "files": candidate["file_count"],
                "bytes": candidate["total_bytes"],
                "complete": bool(candidate.get("complete")),
                "has_database": True,
                "source_is_backup": bool(candidate.get("source_is_backup")),
                "discovered": bool(candidate.get("discovered")),
                "created_at": (candidate.get("inspection") or {}).get("created_at"),
            }
        return result

    def update(self, **values):
        with self.journal.lock:
            self.journal.set("status", self.journal.get("status", {}) | values)

    def report(self, level, message):
        with self.journal.lock:
            rows = self.journal.get("report", [])
            self.journal.set(
                "report",
                [*rows, {"at": now(), "level": level, "message": message}][-100:],
            )

    def key(self):
        """Backup files use a key derived from ENCRYPTION_KEY; nothing to save."""
        from tgdrive.core import encryption

        return encryption.backup_key()

    def _backup_selection(self):
        return self._recovery.backup_selection()

    def backup_file(self):
        """Offer retained confirmed or unverified archives without downloading."""
        selected = self._backup_selection()
        return selected[0] if selected else None

    def recovery_file(self):
        path, source = self.open_recovery_file()
        source.close()
        return path

    def open_recovery_file(self):
        """Return the verified open file; its caller owns closing that descriptor."""
        return self._recovery.open_recovery_file()

    def backup_bot_token(self) -> str | None:
        return self.journal.get("config", {}).get("token")

    async def configure(self, channel, token, independent):
        state = await _worker(self._check_saved_state)
        main_token = self.settings.main_bot_token_value
        if main_token and bot_id(main_token) == bot_id(token):
            raise SettingsProblem(
                "Use a separate backup bot; this bot is the Main Bot.",
                code="REPLICA_SAME_BOT",
                status=409,
            )
        if not independent or channel == self.settings.storage_channel or channel >= 0:
            raise SettingsProblem(
                "Use two different private channels and confirm independent "
                "owner accounts."
            )
        if state["recovery"] or state["activation"]:
            raise SettingsProblem(
                "Pause the current operation before changing backup settings.",
                status=409,
            )
        transport = self.factory(self.settings, token)
        try:
            await transport.start()
            await transport.inspect(self.settings.storage_channel)
            target = await transport.inspect(channel)
            pinned = await transport.pinned_message(channel)
            point = await _worker(self.journal.get, "restore_point", {})
            if pinned is not None and not (
                point.get("backup_channel") == channel
                and point.get("backup_message_id") == pinned
            ):
                raise SettingsProblem(
                    "The destination already has a pinned message. Use a new dedicated "
                    "private channel, or inspect its existing recovery point instead "
                    "of overwriting it.",
                    status=409,
                )
            config = {
                "channel": channel,
                "token": token,
                "enabled": True,
                "title": target["title"],
            }
            await _worker(self.journal.set, "config", config)
            await _worker(self.journal.set, "job", None)
            await _worker(
                self.update,
                phase="idle",
                error=None,
                protected_revision=0,
                last_success_at=None,
            )
            await _worker(
                self.report,
                "info",
                "Private channels and backup bot verified. "
                "Initial synchronization scheduled.",
            )
            self.start()
            self._wake.set()
        finally:
            await transport.close()
        return await _worker(self.status)

    def start(self):
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(
                self._loop(), name="independent-channel-backup"
            )

    async def close(self):
        self._closed = True
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        await _worker(self.journal.close)

    async def action(self, action):
        await _worker(self._check_saved_state)
        if action in {"pause", "disable"}:
            if await _worker(self.journal.get, "activation"):
                raise SettingsProblem(
                    "Restart to apply the confirmed recovery first.", status=409
                )
            if action == "disable":
                self._recovery_pin_generation += 1

                def disable_state():
                    with self.journal.lock:
                        saved = self.journal.get_many(
                            {"status": {}, "config": {}, "candidate": None}
                        )
                        next_config = dict(saved["config"])
                        next_config["enabled"] = False
                        self.journal.set_many(
                            {
                                "status": saved["status"] | {"phase": "disabled"},
                                "config": next_config,
                                "recovery": None,
                                "candidate": None,
                            }
                        )
                        return saved["candidate"]

                candidate = await _worker(disable_state)
                if not self._operation.locked():
                    await _worker(self._discard_staged, candidate)
            else:
                await _worker(self.update, phase="paused")
            await _worker(
                self.report,
                "info",
                "Operation paused. Confirmed source and backup messages are retained.",
            )
        elif action in {"resume", "retry", "sync"}:

            def resume_state():
                with self.journal.lock:
                    saved = self.journal.get_many({"status": {}, "config": {}})
                    status = dict(saved["status"])
                    error = status.get("error")
                    if error and error.get("retry_at", 0) > time.time():
                        status["phase"] = "waiting"
                    else:
                        status["phase"] = "idle"
                        status["error"] = None
                        if action == "sync" or error:
                            status["checked_at"] = 0
                    values: dict[str, object] = {"status": status}
                    if saved["config"]:
                        next_config = dict(saved["config"])
                        next_config["enabled"] = True
                        values["config"] = next_config
                    self.journal.set_many(values)

            await _worker(resume_state)
            self.start()
            self._wake.set()
        else:
            raise SettingsProblem("Unknown backup action")
        return await _worker(self.status)

    async def _loop(self):
        try:
            await _worker(self._check_saved_state)
            while not self._closed:
                if self._resource_error():
                    return
                saved = await _worker(
                    self.journal.get_many,
                    {"status": {}, "config": {}, "recovery": None},
                )
                state, config, recovery = (
                    saved["status"],
                    saved["config"],
                    saved["recovery"],
                )
                retry_at = (state.get("error") or {}).get("retry_at", 0)
                runnable = state.get("phase") not in {
                    "paused",
                    "disabled",
                    "error",
                    "ready_to_activate",
                    "restart_required",
                }
                if (
                    runnable
                    and retry_at <= time.time()
                    and (recovery or config.get("enabled"))
                ):
                    async with self._operation:
                        # A control request may arrive while another operation owns
                        # the lock. Do not execute the earlier eligibility snapshot.
                        saved = await _worker(
                            self.journal.get_many,
                            {"status": {}, "config": {}, "recovery": None, "job": None},
                        )
                        state, config, recovery = (
                            saved["status"],
                            saved["config"],
                            saved["recovery"],
                        )
                        if (
                            state.get("phase")
                            in {
                                "paused",
                                "disabled",
                                "error",
                                "ready_to_activate",
                                "restart_required",
                            }
                            or (state.get("error") or {}).get("retry_at", 0)
                            > time.time()
                            or not (recovery or config.get("enabled"))
                        ):
                            continue
                        try:
                            if recovery:
                                await self._recover_copy(recovery)
                            elif getattr(self.runtime, "store", None) is not None:
                                # Coalesce busy uploads without starving protection.
                                changed = (
                                    state.get("protected_revision")
                                    != self.runtime.store.revision
                                )
                                if (
                                    saved["job"] is not None
                                    or state.get("error")
                                    or not changed
                                    or time.time()
                                    >= state.get("checked_at", 0) + BACKUP_BATCH_SECONDS
                                ):
                                    await self._sync(config)
                        except asyncio.CancelledError:
                            raise
                        except Exception as error:
                            await _worker(self._record_failure, error)
                            if self._resource_error():
                                return
                self._wake.clear()
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=10)
        except Exception:
            if not self._resource_error():
                raise

    def _record_failure(self, error, *, startup_discovery: bool = False):
        if (
            self._resource_error()
            or getattr(error, "code", None) == "REPLICA_RETRY_PENDING"
        ):
            return error
        from pymongo.errors import ConnectionFailure, PyMongoError

        from tgdrive.replication.replica_transport import ReplicaTransportError
        from tgdrive.storage.mongo import DatabaseUnavailable

        failure_type = type(error).__name__
        database_error = isinstance(error, (PyMongoError, DatabaseUnavailable))
        if database_error:
            # Ownership/fencing failures must remain stopped until explicitly repaired.
            retryable = isinstance(error, ConnectionFailure) or (
                isinstance(error, PyMongoError) and error.timeout is True
            )
            error = ReplicaTransportError(
                "MongoDB could not confirm the backup settings or snapshot."
                if retryable
                else "MongoDB access or ownership could not be confirmed for backup.",
                "REPLICA_MONGODB_UNAVAILABLE"
                if retryable
                else "REPLICA_MONGODB_FAILED",
                retryable=retryable,
            )
        retryable = bool(
            getattr(error, "retryable", False) or getattr(error, "retry_after", None)
        )
        delay = max(5, float(getattr(error, "retry_after", None) or 30))
        safe_error = isinstance(
            error, (SettingsProblem, ReplicaTransportError, ValueError)
        )
        code = (
            getattr(error, "code", "REPLICA_FAILED") if safe_error else "REPLICA_FAILED"
        )
        detail = (
            str(error) if safe_error else "Backup operation could not be confirmed."
        )
        if (
            code == "REPLICA_FLOOD_WAIT"
            and not self.journal.get("recovery")
            and self.journal.get("job") is None
            and self.journal.get("restore_point")
        ):
            detail = "Routine backup health check delayed. " + detail
        operation = getattr(error, "operation", None) if safe_error else None
        if operation:
            detail += f" Operation: {operation}."
        if retryable:
            detail += f" Retry in {math.ceil(delay)} seconds."
        if database_error:
            action = (
                "Leave TGDrive running. Backup will retry after the displayed deadline."
                if retryable
                else "Check MongoDB connectivity, ownership and permissions. "
                "Restore access and restart TGDrive before retrying."
            ) + " The last confirmed restore point is retained."
        elif code == "REPLICA_FLOOD_WAIT":
            action = (
                "Leave TGDrive running. Backup will retry after the displayed "
                "deadline; channel permissions do not need changing for this cooldown."
            )
        elif code == "ACTIVATION_RESOURCE_LIMIT":
            action = (
                "Stop and preserve the old deployment. Follow the separate recovery "
                "deployment procedure only with an intact compatible recovery file; "
                "without it, preserve the pending record for review."
            )
        elif code == "LEGACY_BACKUP_REQUIRES_UPGRADE":
            action = (
                "Preserve the original archive and key. Restore with tagged v2.2 "
                "into isolated MongoDB, then upgrade that restored database."
            )
        elif code == LEGACY_RECOVERY_RECORD_CODE:
            action = LEGACY_RECOVERY_RECORD_ACTION
        elif code == "REPLICA_FAILED":
            action = (
                "Preserve the backup journal and recovery keys. Review the server "
                "logs and retry after correcting the problem. "
                "The last confirmed restore point is retained."
            )
        else:
            action = (
                "Check channel access, bot permissions and the source file. "
                "Retry after correcting the problem. "
                "The last confirmed restore point is retained."
            )
        # Log the exception class, never arbitrary provider text or credentials.
        logger.warning("Independent backup failed: type=%s code=%s", failure_type, code)
        with self.journal.lock:
            phase = self.journal.get("status", {}).get("phase")
            self.update(
                phase=(
                    phase
                    if phase
                    in {"paused", "disabled", "ready_to_activate", "restart_required"}
                    else "waiting"
                    if retryable
                    else "error"
                ),
                error={
                    "code": code,
                    "detail": detail[:400],
                    "action": action,
                    "retry_at": time.time() + delay if retryable else 0,
                    **({"startup_discovery": True} if startup_discovery else {}),
                },
            )
        self.report("error", detail[:400])
        return error

    def clear_startup_discovery_failure(self) -> None:
        with self.journal.lock:
            error = self.journal.get("status", {}).get("error")
            if error and error.get("startup_discovery"):
                self.update(phase="disabled", error=None)

    def _credentials(self):
        from tgdrive.replication.replica_settings import collect_credentials

        return collect_credentials(self.settings, self.runtime)

    def _remaining_staging_bytes(self) -> int:
        return self._staged_store().remaining_staging_bytes()

    async def _staged_worker(self, function, *args, **kwargs):
        result = {}

        @journalled
        async def perform():
            result["value"] = await asyncio.to_thread(function, *args, **kwargs)
            return result["value"]

        try:
            return await perform()
        except BaseException:
            if "value" in result:
                await _worker(self._discard_staged, result["value"])
            raise

    def _capture(self, *, outstanding_bytes=0):
        return self._staged_store().capture(
            self.runtime.mongo, self.key(), outstanding_bytes=outstanding_bytes
        )

    def _read_bundle(self, path, key, *, outstanding_bytes=0):
        return self._staged_store().read_bundle(
            path, key, outstanding_bytes=outstanding_bytes
        )

    def _open_staged(self, value):
        return self._staged_store().open(value)

    def _discard_staged(self, value):
        return self._staged_store().discard(value)

    @staticmethod
    def _staged_fields(bundle):
        return StagedSnapshotStore.staged_fields(bundle)

    @staticmethod
    def _staged_stats(staged, channel):
        return StagedSnapshotStore.stats(staged, channel)

    def _staged_files(self, staged, channel):
        return self._staged_store().files(staged, channel)

    def _stage_staged_bundle(
        self, value, credentials, key, recovery_token, options, *, outstanding_bytes=0
    ):
        return self._staged_store().stage_bundle(
            value,
            credentials,
            key,
            recovery_token,
            options,
            outstanding_bytes=outstanding_bytes,
        )

    @staticmethod
    def _staged_writer_options(staged, mapping, options):
        return StagedSnapshotStore.writer_options(staged, mapping, options)

    def _derive_staged(self, candidate, credentials, options, *, outstanding_bytes=0):
        return self._staged_store().derive(
            candidate, credentials, options, outstanding_bytes=outstanding_bytes
        )

    def _staged_pin_matches(self, pinned, candidate, mapping, target):
        return self._staged_store().staged_pin_matches(
            pinned, candidate, mapping, target
        )

    def _is_stopped(self, *, recovery: bool = False) -> bool:
        meta = self.journal.metadata(
            ("status", "recovery") if recovery else ("status",)
        )
        if meta["status"].get("phase") in {"paused", "disabled"}:
            return True
        return bool(recovery and not meta["recovery"]["present"])

    async def _stopped(self, *, recovery: bool = False) -> bool:
        return await _worker(self._is_stopped, recovery=recovery)

    async def _copy_staged(self, transport, value, destination, *, recovery=False):
        return await self._staged_store().copy_staged(
            transport,
            value,
            destination,
            recovery=recovery,
            update=self.update,
            is_stopped=self._stopped,
        )

    def _restart_missing_job(self, job):
        with self.journal.lock:
            saved = self.journal.get_many(
                {
                    "job": None,
                    "candidate": None,
                    "recovery": None,
                    "activation": None,
                    "status": {},
                }
            )
            if any(saved[key] for key in ("candidate", "recovery", "activation")):
                raise SettingsProblem(
                    "The saved recovery index is missing. Preserve recovery state "
                    "and inspect the original file again.",
                    status=409,
                )
            if saved["job"] != job or saved["status"].get("phase") in {
                "paused",
                "disabled",
            }:
                return False
            store = getattr(self.runtime, "store", None)
            self.runtime.mongo.check_owner()
            if (
                store is None
                or store.drive_id != job["catalog"]["drive_id"]
                or store.storage_channel_id != self.settings.storage_channel
            ):
                raise SettingsProblem(
                    "The source drive cannot be confirmed. Preserve the saved backup "
                    "state before retrying.",
                    status=409,
                )
            self.journal.set("job", None)
            return True

    async def _check_publication_pin(self, transport, channel, message_id):
        if await transport.pinned_message(channel) != message_id:
            raise SettingsProblem(
                "The recovery checkpoint pin changed; "
                "inspect the channel before retrying.",
                code="REPLICA_PIN_CHANGED",
                status=409,
            )

    def _publication_active(self, expected_recovery, *, allow_paused=False):
        state = self.journal.get_many({"status": {}, "recovery": None})
        phase = state["status"].get("phase")
        return (
            state["recovery"] == expected_recovery
            and phase != "disabled"
            and (allow_paused or phase != "paused")
        )

    def _confirm_publication(self, expected_recovery, values):
        with self.journal.lock:
            if not self._publication_active(expected_recovery):
                return False
            self.journal.set_many(values)
            return True

    async def _publish(
        self,
        transport,
        source,
        target,
        credentials,
        key,
        *,
        pin_source=False,
        recovery_token=None,
        staged_value,
        staged_options=None,
        expected_recovery=None,
    ):
        pin_generation = (
            self._recovery_pin_generation if expected_recovery is not None else None
        )
        catalog = staged_value["catalog"]
        previous_file = await _worker(self.journal.get, "backup_file")
        (
            digest,
            path,
            version,
            ciphertext_digest,
            size,
            credentials_digest,
        ) = await _worker(
            self._stage_staged_bundle,
            staged_value,
            credentials,
            key,
            recovery_token,
            staged_options or {},
            outstanding_bytes=self._remaining_staging_bytes(),
        )

        async def recovery_can_pin():
            # Pause keeps a dispatched send eligible for acknowledgement.
            active = await _worker(
                self._publication_active, expected_recovery, allow_paused=True
            )
            # Disable may have run after the journal read while it yielded.
            return active and pin_generation == self._recovery_pin_generation

        ids = []
        for channel, pin in [(target, True), (source, pin_source)]:
            if not await _worker(self._publication_active, expected_recovery):
                return None
            identity = f"bundle:{channel}:{ciphertext_digest}"
            random_id, message = await _worker(self.journal.intent, identity, size)
            if not await _worker(self._publication_active, expected_recovery):
                return None
            if message is None:
                message = await transport.publish(
                    channel,
                    path,
                    random_id=random_id,
                    expected_size=size,
                    expected_sha256=ciphertext_digest,
                    caption="TGDrive encrypted recovery backup",
                    pin=pin,
                    can_pin=recovery_can_pin if expected_recovery is not None else None,
                )
                if message is None:
                    return None
                await _worker(self.journal.confirm, identity, message)
            else:
                await transport.verify_capsule(
                    channel, message, size, ciphertext_digest
                )
            if not await _worker(self._publication_active, expected_recovery):
                return None
            if pin:
                await self._check_publication_pin(transport, channel, message)
            ids.append(message)
        # The first pin can change while work on the second channel is in flight.
        if not await _worker(self._publication_active, expected_recovery):
            return None
        await self._check_publication_pin(transport, target, ids[0])
        confirmed = await _worker(
            self._confirm_publication,
            expected_recovery,
            {
                "restore_point": {
                    "source_channel": source,
                    "source_message_id": ids[1],
                    "backup_channel": target,
                    "backup_message_id": ids[0],
                    "revision": catalog["revision"],
                    "created_at": now(),
                    "bundle_size": size,
                    "format_version": version,
                },
                "credentials_digest": credentials_digest,
                "backup_file": {
                    "digest": digest,
                    "key": key,
                    "sha256": ciphertext_digest,
                    "created_at": now(),
                },
            },
        )
        if not confirmed:
            return None
        if isinstance(previous_file, dict):
            import re

            old_digest = previous_file.get("digest")
            if (
                isinstance(old_digest, str)
                and old_digest != digest
                and re.fullmatch(r"[a-f0-9]{64}", old_digest)
            ):
                root = self.directory.resolve()
                previous_path = root / "replica-bundles" / (old_digest + ".tgdb")
                if (
                    not previous_path.is_symlink()
                    and previous_path.parent.resolve() == root / "replica-bundles"
                ):
                    try:
                        previous_path.unlink(missing_ok=True)
                    except OSError:
                        logger.warning(
                            "Could not remove an older confirmed local recovery file"
                        )
        return ids

    async def _sync(self, config, *, force_check=False, force_snapshot=False):
        self._check_resources()
        store = self.runtime.store
        state = await _worker(self.journal.get, "status", {})
        error = state.get("error") or {}
        if error.get("retry_at", 0) > time.time():
            from tgdrive.recovery.backup import BackupError

            raise BackupError(
                "Telegram requested a wait before backup resumes.",
                retry_after=error["retry_at"] - time.time(),
            )
        current_credentials = await asyncio.to_thread(self._credentials)
        if await self._stopped():
            return
        credentials_digest = hashlib.sha256(
            json.dumps(current_credentials, sort_keys=True).encode()
        ).hexdigest()
        same_credentials = (
            await _worker(self.journal.get, "credentials_digest")
        ) == credentials_digest
        point = await _worker(self.journal.get, "restore_point", {})
        check_only = (
            same_credentials
            and state.get("protected_revision") == store.revision
            and bool(point.get("backup_message_id"))
            and not force_snapshot
        )
        if (
            check_only
            and not error
            and not force_check
            and state.get("checked_at", 0) > time.time() - HEALTH_CHECK_INTERVAL_SECONDS
        ):
            if state.get("phase") in {"idle", "waiting", "syncing"}:
                await _worker(
                    self.update, phase="protected", current_file="", error=None
                )
            return
        job = await _worker(self.journal.get, "job")
        if job is not None and not check_only:
            if "staged" not in job:
                logger.warning("Clearing obsolete non-staged backup job")
                await _worker(self.journal.set, "job", None)
                job = None
            else:
                try:
                    await _worker(self._open_staged, job)
                except FileNotFoundError:
                    if not await _worker(self._restart_missing_job, job):
                        return
                    job = None
        if job is None and not check_only:
            job = await self._staged_worker(
                self._capture, outstanding_bytes=self._remaining_staging_bytes()
            )
            try:
                catalog = job["catalog"]
                if await self._stopped():
                    return
                if catalog.get("storage_channel_id") not in {
                    None,
                    self.settings.storage_channel,
                }:
                    raise ValueError("Catalog and source channel do not match")
                catalog["storage_channel_id"] = self.settings.storage_channel
                await _worker(self.journal.set, "job", job)
            finally:
                await _worker(self._discard_staged, job)
        if check_only:
            # The recorded checkpoint is still confirmed while its health is
            # checked; do not present an unchanged drive as copying files again.
            await _worker(self.journal.set, "job", None)
            await _worker(self._discard_staged, job)
            job = None
            await _worker(self.update, phase="protected", current_file="", error=None)
        else:
            await _worker(self.update, phase="syncing", error=None)
        transport = self.factory(self.settings, config["token"])
        copy_mapping = None
        try:
            await transport.start()
            await transport.inspect(self.settings.storage_channel)
            await transport.inspect(config["channel"])
            if check_only:
                await transport.verify(
                    config["channel"], point["backup_message_id"], point["bundle_size"]
                )
                current_pin = await transport.pinned_message(config["channel"])
                if current_pin != point["backup_message_id"]:
                    raise SettingsProblem(
                        "The latest recovery checkpoint is no longer pinned. The "
                        "confirmed restore point remains available by its recorded "
                        "message ID. Inspect the backup channel before resuming.",
                        code="REPLICA_PIN_CHANGED",
                        status=409,
                    )
                phase = (await _worker(self.journal.get, "status", {})).get("phase")
                await _worker(
                    self.update,
                    phase=phase if phase in {"paused", "disabled"} else "protected",
                    error=None,
                    checked_at=time.time(),
                )
                self._request_pacer.reset()
                await _worker(self.journal.set, "job", None)
                return
            assert job is not None
            catalog = job["catalog"]
            copy_mapping = await self._copy_staged(transport, job, config["channel"])
            if copy_mapping is None or await self._stopped():
                return
            credentials = dict(job["credentials"])
            published = await self._publish(
                transport,
                self.settings.storage_channel,
                config["channel"],
                credentials,
                self.key(),
                recovery_token=config["token"],
                # Pin in main too, so a restore needs only the env's bot token.
                pin_source=True,
                staged_value=job,
                staged_options={
                    "copy_mapping": copy_mapping,
                    "replica_channel": config["channel"],
                },
            )
            if published is None:
                return
            await _worker(
                self.journal.set,
                "credentials_digest",
                hashlib.sha256(
                    json.dumps(job["credentials"], sort_keys=True).encode()
                ).hexdigest(),
            )
            phase = (await _worker(self.journal.get, "status", {})).get("phase")
            await _worker(
                self.update,
                phase=phase if phase in {"paused", "disabled"} else "protected",
                protected_revision=catalog["revision"],
                last_success_at=now(),
                current_file="",
                error=None,
                checked_at=time.time(),
            )
            await _worker(
                self.report,
                "info",
                "Restore point confirmed in both channels "
                f"at catalog revision {catalog['revision']}.",
            )
            self._request_pacer.reset()
            await _worker(self.journal.set, "job", None)
            await _worker(self._discard_staged, job)
        finally:
            if copy_mapping is not None:
                await _worker(copy_mapping.close)
            await transport.close()

    def _save_candidate(self, candidate, *, completed_recovery=None):
        return self._recovery.save_candidate(
            candidate, completed_recovery=completed_recovery
        )

    async def _complete_recovery(self, candidate, recovery):
        return await self._recovery.complete_recovery(candidate, recovery)

    async def inspect_recovery(self, source, token, key, message_id=None):
        return await self._recovery.inspect_recovery(source, token, key, message_id)

    async def discover_backup(self):
        return await self._recovery.discover_backup()

    async def _save_discovery(self, bundle, channel, token, key):
        return await self._recovery.save_discovery(bundle, channel, token, key)

    async def restore_discovered(self):
        return await self._recovery.restore_discovered()

    async def inspect_file(self, path, key, source=None, token=None):
        return await self._recovery.inspect_file(path, key, source, token)

    async def _inspect_file_bundle(self, bundle, key, source, token):
        return await self._recovery.inspect_file_bundle(bundle, key, source, token)

    async def recover_to(
        self, target, target_token, confirmation, *, catalog_only=False
    ):
        return await self._recovery.recover_to(
            target, target_token, confirmation, catalog_only=catalog_only
        )

    async def _recover_copy(self, recovery):
        return await self._recovery.recover_copy(recovery)

    async def _recover_staged(self, transport, candidate, recovery, target_pin):
        return await self._recovery.recover_staged(
            transport, candidate, recovery, target_pin
        )

    def activate(self, *, outstanding_bytes=0):
        return self._recovery.activate(outstanding_bytes=outstanding_bytes)

    def complete_activation(self) -> None:
        """Finalize journal state on startup after Recovery Activation completes."""
        self._recovery.complete_activation()

    def _mutation_config(self):
        self._check_resources()
        saved = self.journal.get_many(
            {"recovery": None, "activation": None, "config": {}, "status": {}},
            presence=("recovery", "activation"),
        )
        if saved["recovery"] or saved["activation"]:
            raise SettingsProblem(
                "Channel recovery is in progress. Resume it or disable the "
                "unfinished recovery before changing files.",
                status=409,
            )
        config = saved["config"]
        if not config.get("enabled"):
            return None
        if saved["status"].get("phase") in {"paused", "disabled"}:
            raise SettingsProblem(
                "Resume independent backup before Telegram mutations, "
                "or explicitly disable backup protection.",
                status=409,
            )
        return config

    async def before_mutation(self):
        if await _worker(self._mutation_config) is None:
            return
        async with self._operation:
            config = await _worker(self._mutation_config)
            if config is None:
                return
            required = self.runtime.store.revision
            for _ in range(2):
                saved_retry_at = (
                    (await _worker(self.journal.get, "status", {})).get("error") or {}
                ).get("retry_at", 0)
                remaining_wait = saved_retry_at - time.time()
                if remaining_wait > 0:
                    from tgdrive.recovery.backup import BackupError

                    # Reject outside the provider-error handler: a later check
                    # must not turn the saved cooldown into a new deadline.
                    raise BackupError(
                        "Telegram requested a wait before backup resumes.",
                        retry_after=remaining_wait,
                    )
                try:
                    await self._sync(config, force_check=True)
                except Exception as error:
                    raise (await _worker(self._record_failure, error)) from None
                if await _worker(self._mutation_config) is None:
                    return
                if (await _worker(self.journal.get, "status", {})).get(
                    "protected_revision", 0
                ) >= required:
                    return
        raise SettingsProblem(
            "The required backup restore point is not confirmed. "
            "Check backup status and retry.",
            status=503,
        )

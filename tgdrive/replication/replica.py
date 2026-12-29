"""Optional independent channel copies with crash-resumable, explicit recovery."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import logging
import math
import time
from collections.abc import Callable
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from itertools import batched

from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.recovery.backup import BackupError
from tgdrive.recovery.channel_pins import ChannelPins
from tgdrive.recovery.data_volume import data_directory_warning
from tgdrive.recovery.missing_files import FILES_KEPT, READ_BATCH
from tgdrive.recovery.schedule import (
    LOOK_INTERVAL_SECONDS,
    ChangeSchedule,
    interval_after,
    outdated,
    retry_seconds,
    seconds_until,
    timed,
    timestamp,
)
from tgdrive.recovery.stopping import WorkStopped, stop_when, stoppable
from tgdrive.replication.replica_activation import (
    LEGACY_RECOVERY_RECORD_ACTION,
    LEGACY_RECOVERY_RECORD_CODE,
    is_legacy_inline_candidate,
)
from tgdrive.replication.replica_recovery import ReplicaRecovery
from tgdrive.replication.replica_state import ReplicaJournal, new_send_id
from tgdrive.replication.staged_snapshot_store import (
    CopyMapping,
    StagedSnapshotStore,
)
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.telegram.main_bot import bot_id

_worker = owned_worker
_CopyMapping = CopyMapping

HEALTH_CHECK_INTERVAL_SECONDS = 60 * 60
# Older copies are looked at in small steps, all of them about once a week.
COPIES_PER_CHECK = 2000
COPY_CHECK_ROUND_SECONDS = 7 * 24 * 60 * 60
MISSING_FILES_SHOWN = 20
# How long Back Up Now waits for this channel before it uses the main one alone.
REPLY_SECONDS = 60
_WAITING_PHASES = frozenset(
    {"paused", "disabled", "error", "ready_to_activate", "restart_required"}
)
logger = logging.getLogger(__name__)


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


# Telegram or TGDrive cannot repair these. Everything else is tried again.
_OWNER_CODES = frozenset(
    {
        "ACTIVATION_RESOURCE_LIMIT",
        "BACKUP_KEY_MISMATCH",
        "LEGACY_BACKUP_REQUIRES_UPGRADE",
        "RECOVERY_FILE_INVALID",
        "RECOVERY_FILE_NEWER",
        "REPLICA_ACCESS",
        "REPLICA_ARCHIVE_INVALID",
        "REPLICA_ARCHIVE_TOO_LARGE",
        "REPLICA_AUTO_DELETE",
        "REPLICA_CHANNEL_TYPE",
        "REPLICA_CHECKPOINT_MISSING",
        "REPLICA_CREDENTIALS",
        "REPLICA_DOCUMENT_TYPE",
        "REPLICA_INPUT",
        "REPLICA_PERMISSIONS",
        "REPLICA_PIN_CHANGED",
        "REPLICA_PROTECTED",
        "REPLICA_PUBLIC_CHANNEL",
        "REPLICA_SAME_BOT",
        "REPLICA_SAME_CHANNEL",
        "REPLICA_SESSION",
        "REPLICA_SOURCE_MISMATCH",
        LEGACY_RECOVERY_RECORD_CODE,
    }
)


def _needs_owner(error, code) -> bool:
    if code in _OWNER_CODES:
        return True
    # A conflict or a refused value stays wrong; a full disk or outage does not.
    return isinstance(error, SettingsProblem) and error.status < 500


def _failure_action(code, *, needs_owner) -> str:
    retained = " The last confirmed restore point is retained."
    if code == "REPLICA_MONGODB_UNAVAILABLE":
        return (
            "Leave TGDrive running. Backup will retry after the displayed deadline."
            + retained
        )
    if code == "REPLICA_MONGODB_FAILED":
        return (
            "Check MongoDB connectivity, ownership and permissions. Backup retries "
            "by itself; restart TGDrive if it reports that ownership was lost."
            + retained
        )
    if code == "REPLICA_FLOOD_WAIT":
        return (
            "Leave TGDrive running. Backup will retry after the displayed "
            "deadline; channel permissions do not need changing for this cooldown."
        )
    if code == "ACTIVATION_RESOURCE_LIMIT":
        return (
            "Stop and preserve the old deployment. Follow the separate recovery "
            "deployment procedure only with an intact compatible recovery file; "
            "without it, preserve the pending record for review."
        )
    if code == "LEGACY_BACKUP_REQUIRES_UPGRADE":
        return (
            "Preserve the original backup and its key. Open the .tgdb file below "
            "and enter its recovery key: the exported key, or the former "
            "MONGODB_BACKUP_KEY."
        )
    if code == LEGACY_RECOVERY_RECORD_CODE:
        return LEGACY_RECOVERY_RECORD_ACTION
    if code in {"REPLICA_LOCAL_FILE", "REPLICA_LOCAL_SPACE"}:
        return (
            "Check free disk space and permissions for DATA_DIR and CACHE_DIR. "
            "Backup retries by itself." + retained
        )
    if code == "REPLICA_PIN_CHANGED":
        return (
            "If this page shows a backup of another installation, decide about it "
            "there. Otherwise choose Retry." + retained
        )
    if not needs_owner:
        return (
            "Leave TGDrive running. Backup retries by itself. If this continues, "
            "review the server logs." + retained
        )
    return (
        "Check channel access and bot permissions. "
        "Retry after correcting the problem." + retained
    )


def _credentials_digest(credentials) -> str:
    return hashlib.sha256(json.dumps(credentials, sort_keys=True).encode()).hexdigest()


def _shown(files, names):
    """Limit the names in one reply; ``count`` still covers every file."""
    if not files:
        return None
    return files | {"files": files["files"][:names]}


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
    _closed = False
    # Processor time that worker threads used for the current backup.
    _work_seconds = 0.0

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
        self._schedule = ChangeSchedule()
        # Nothing starts on its own before this moment of the monotonic clock.
        self._quiet_until = 0.0
        # Restore points that the owner asked for, and which of these requests the
        # last snapshot and the last confirmed restore point came after.
        self._requests = self._captured = self._answered = 0
        # Set when a restore point is confirmed and after each pass of the loop.
        self._passed = asyncio.Event()
        # A saved problem may have been fixed while TGDrive was stopped.
        self._retry_saved_error = True
        # Set while MongoDB cannot even store why a backup failed.
        self._loop_problem: dict | None = None
        # Both kinds of backup pin a file in the main channel, one at a time.
        self.main_pin = asyncio.Lock()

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

    def _measured(self, function, *args, **kwargs):
        """Add the processor time of a worker thread to the current backup's."""
        result, seconds = timed(function, *args, **kwargs)
        self._work_seconds += seconds
        return result

    async def _run_worker(self, function, *args, **kwargs):
        return await stoppable(
            _worker(self._measured, function, *args, **kwargs), self._is_closed
        )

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
        if warning := data_directory_warning(self.directory):
            logger.warning(warning)
        pending = ("candidate", "recovery", "activation")
        existing = ("config", "job", "restore_point")
        self._check_saved_state()
        self._recovery.clear_lost_recovery()
        self._staged_store().remove_leftovers()
        saved = self._check_saved_state()
        # An upgrade from 2.0-2.2 runs next and removes journal rows directly.
        self.journal.forget()
        return StartupRecoveryEvidence(
            pending_recovery=any(saved[key] for key in pending),
            existing_drive=any(saved[key] for key in existing),
        )

    def report_details(self):
        """Status for the downloaded report, with every kept file name."""
        return self.status(names=FILES_KEPT)

    def status(self, *, names=MISSING_FILES_SHOWN):
        from tgdrive.replication.replica_activation import LEGACY_RECOVERY_RECORD_DETAIL

        problem = self._resource_error()
        saved = {
            "config": {},
            "status": {},
            "report": [],
            "restore_point": None,
            "candidate": None,
            "recovery": None,
            "missing_files": None,
            "uncopied_files": None,
            "restore_test": None,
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
            # A backup can be found or opened before anyone starts to restore it.
            "recovery_started": saved["recovery"] is not None,
            "report": saved["report"],
            "restore_point": saved["restore_point"],
            # Files whose stored parts are gone from the main channel.
            "missing_files": _shown(saved["missing_files"], names),
            # Files the newest restore point lists as not copied.
            "uncopied_files": _shown(saved["uncopied_files"], names),
            "restore_test": saved["restore_test"],
            "data_directory_warning": data_directory_warning(self.directory),
        }
        if self._loop_problem and not result["error"]:
            result.update(phase="waiting", error=dict(self._loop_problem))
        result["pending_revision"] = max(0, revision - result["protected_revision"])
        try:
            result["backup_file_available"] = self.backup_file() is not None
        except Exception:
            if not self._resource_error():
                raise
            result["backup_file_available"] = False
            problem = self._resource_error()
        result["file_restore_allowed"] = True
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
            if candidate.get("missing_files"):
                result["missing_files"] = _shown(candidate["missing_files"], names)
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
            before = self.journal.get("status", {})
            after = before | values
            if after != before:
                self.journal.set("status", after)

    def _with_report(self, level, message):
        rows = self.journal.get("report", [])
        return [*rows, {"at": now(), "level": level, "message": message}][-100:]

    def report(self, level, message):
        with self.journal.lock:
            self.journal.set("report", self._with_report(level, message))

    def key(self):
        """Backup files use a key derived from ENCRYPTION_KEY; nothing to save."""
        from tgdrive.core import encryption

        return encryption.backup_key()

    @property
    def pins(self) -> ChannelPins:
        return ChannelPins(
            self.runtime.mongo.db, self.journal, self.settings.storage_channel
        )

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
        previous = None
        try:
            await transport.start()
            await transport.inspect(self.settings.storage_channel)
            target = await transport.inspect(channel)
            pinned = await transport.pinned_message(channel)
            point = await _worker(self.journal.get, "restore_point", {}) or {}
            if pinned is not None and not (
                point.get("backup_channel") == channel
                and point.get("backup_message_id") == pinned
            ):
                previous = await self._recovery.read_own_backup(
                    transport, channel, pinned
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
            if previous is not None:
                await _worker(
                    self._recovery.remember_staged_mapping,
                    previous,
                    previous["catalog"],
                    channel,
                )
            await _worker(
                self.report,
                "info",
                "Private channels and backup bot verified. "
                + (
                    "The files that this channel already holds are used again. "
                    if previous is not None
                    else ""
                )
                + "Initial synchronization scheduled.",
            )
            self._quiet_until = 0.0
            self.start()
        finally:
            await transport.close()
            await _worker(self._discard_staged, previous)
        return await _worker(self.status)

    def start(self, *, after: float = 0.0):
        """Run the backup loop, or make it look for work right away.

        ``after`` delays what the loop starts on its own, but nothing that the
        owner asks for and no restore.
        """
        if after:
            self._quiet_until = time.monotonic() + after
        self._wake.set()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(
                self._loop(), name="independent-channel-backup"
            )

    async def back_up_now(self) -> bool:
        """Ask the loop for a new restore point, and wait for it for a while.

        ``False`` means that the backup channel cannot confirm one soon. The loop
        still makes it as soon as it can.
        """
        saved = await _worker(self.journal.get_many, {"config": {}, "status": {}})
        if not saved["config"].get("enabled"):
            return False
        self._requests += 1
        request, status = self._requests, saved["status"]
        retry_at = (status.get("error") or {}).get("retry_at")
        if status.get("phase") in _WAITING_PHASES - {"error"} or seconds_until(
            retry_at, time.time()
        ):
            return False
        self._quiet_until, self._retry_saved_error = 0.0, True
        self._passed.clear()
        self.start()
        patience = max(REPLY_SECONDS, 2 * (status.get("work_seconds") or 0))
        with suppress(TimeoutError):
            async with asyncio.timeout(patience):
                while not self._closed:
                    await self._passed.wait()
                    self._passed.clear()
                    if self._answered >= request:
                        return True
                    # A pass that began before the request may end first.
                    status = await _worker(self.journal.get, "status", {})
                    if status.get("error") or status.get("phase") in _WAITING_PHASES:
                        return False
        return self._answered >= request

    def request_stop(self):
        """End long work within about a second; ``close`` then waits for it."""
        self._closed = True
        self._wake.set()

    def _is_closed(self) -> bool:
        return self._closed

    async def close(self):
        self.request_stop()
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
                    saved = self.journal.get_many(
                        {"status": {}, "config": {}, "job": None}
                    )
                    status = dict(saved["status"])
                    error, old_job = status.get("error"), None
                    values: dict[str, object] = {}
                    if error and seconds_until(error.get("retry_at"), time.time()):
                        status["phase"] = "waiting"
                    else:
                        if error and error.get("code") == "REPLICA_PIN_CHANGED":
                            # Look at the pin again with what the drive is now.
                            status["recopy"] = True
                            old_job, values["job"] = saved["job"], None
                        status["phase"] = "idle"
                        status["error"] = None
                        if action == "sync" or error:
                            status["checked_at"] = 0
                    values["status"] = status
                    if saved["config"]:
                        next_config = dict(saved["config"])
                        next_config["enabled"] = True
                        values["config"] = next_config
                    self.journal.set_many(values)
                    return old_job

            old_job = await _worker(resume_state)
            if not self._operation.locked():
                await _worker(self._discard_staged, old_job)
            self._quiet_until = 0.0
            self.start()
        else:
            raise SettingsProblem("Unknown backup action")
        return await _worker(self.status)

    async def _loop(self):
        """Run until closed. A failed pass is reported and tried again."""
        failures = 0
        while not self._closed and not self._resource_error():
            # Clear first, so a request made during this pass starts another.
            self._wake.clear()
            delay = LOOK_INTERVAL_SECONDS
            try:
                await self._pass()
                failures, self._loop_problem = 0, None
            except asyncio.CancelledError:
                raise
            except Exception as error:
                if self._resource_error():
                    return
                failures += 1
                delay = min(retry_seconds(failures), 300)
                self._loop_problem = {
                    "code": "REPLICA_STATE_UNAVAILABLE",
                    "detail": "TGDrive could not read or save the backup state in "
                    f"MongoDB. Retry in {delay} seconds.",
                    "action": "Check the MongoDB connection. The last confirmed "
                    "restore point is retained.",
                    "retry_at": time.time() + delay,
                }
                logger.warning(
                    "Backup state unavailable (%s); retrying in %s seconds",
                    type(error).__name__,
                    delay,
                )
            finally:
                self._passed.set()
            with suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=delay)

    async def _pass(self):
        """Do the work that is due now, if any."""
        if not await _worker(self._due):
            return
        async with self._operation:
            # A control request may arrive while another operation owns the lock.
            # Do not execute the earlier eligibility snapshot.
            if not await _worker(self._due):
                return
            self._retry_saved_error = False
            saved = await _worker(
                self.journal.get_many,
                {"config": {}, "recovery": None, "activation": None},
                presence=("activation",),
            )
            try:
                if saved["activation"]:
                    await self._recovery.apply_now()
                elif saved["recovery"]:
                    await self._recover_copy(saved["recovery"])
                else:
                    check_only = not await _worker(self._backup_due)
                    await self._sync(saved["config"], check_only=check_only)
            except asyncio.CancelledError:
                raise
            except WorkStopped:
                # TGDrive is stopping. The next start continues or begins again.
                return
            except Exception as error:
                await _worker(self._record_failure, error)

    def _due(self) -> bool:
        saved = self.journal.get_many(
            {"status": {}, "config": {}, "recovery": None, "activation": None},
            presence=("activation",),
        )
        state, error = saved["status"], saved["status"].get("error") or {}
        phase, moment = state.get("phase"), time.time()
        if phase in _WAITING_PHASES and not (
            phase == "error" and self._retry_saved_error
        ):
            return False
        if seconds_until(error.get("retry_at"), moment):
            return False
        if saved["activation"]:
            return self._recovery.applies_now()
        if saved["recovery"]:
            return True
        store = getattr(self.runtime, "store", None)
        if not saved["config"].get("enabled") or store is None:
            return False
        if time.monotonic() < self._quiet_until:
            return False
        checked_at = state.get("checked_at", 0)
        if error or not 0 <= moment - checked_at < HEALTH_CHECK_INTERVAL_SECONDS:
            return True
        return self._backup_due()

    def _backup_due(self) -> bool:
        """Decide whether a new restore point is due, not only a check of the last."""
        saved = self.journal.get_many(
            {"status": {}, "job": None, "restore_point": None},
            presence=("job", "restore_point"),
        )
        state = saved["status"]
        if (
            self._requests > self._answered
            or saved["job"]
            or not saved["restore_point"]
            or state.get("recopy")
            or state.get("phase") not in {"protected", "waiting"}
            or self._refresh_due(state)
        ):
            return True
        connections = self.settings.managed_revision
        return self._schedule.due(
            (self.runtime.store.revision, connections),
            # Restore points from earlier releases did not save the second number.
            (
                state.get("protected_revision"),
                state.get("protected_connections", connections),
            ),
            timestamp(state.get("last_success_at")),
            time.time(),
            interval_after(state.get("work_seconds") or 0),
        )

    def _refresh_due(self, state) -> bool:
        """Settings and reading positions change without a new catalog revision."""
        age = time.time() - timestamp(state.get("last_success_at"))
        return not 0 <= age < self.settings.mongodb_backup_seconds

    def _record_failure(self, error, *, startup_discovery: bool = False):
        if (
            self._resource_error()
            or getattr(error, "code", None) == "REPLICA_RETRY_PENDING"
        ):
            return error
        from pydantic import ValidationError
        from pymongo.errors import ConnectionFailure, PyMongoError

        from tgdrive.replication.replica_transport import ReplicaTransportError
        from tgdrive.storage.mongo import DatabaseUnavailable

        failure_type = type(error).__name__
        database_error = isinstance(error, (PyMongoError, DatabaseUnavailable))
        if database_error:
            unavailable = isinstance(error, ConnectionFailure) or (
                isinstance(error, PyMongoError) and error.timeout is True
            )
            # Every write is fenced, so trying again is safe even if another
            # installation took over in the meantime.
            error = ReplicaTransportError(
                "MongoDB could not confirm the backup settings or snapshot."
                if unavailable
                else "MongoDB access or ownership could not be confirmed for backup.",
                "REPLICA_MONGODB_UNAVAILABLE"
                if unavailable
                else "REPLICA_MONGODB_FAILED",
                retryable=True,
            )
        elif isinstance(error, OSError):
            error = ReplicaTransportError(
                "Not enough free disk space for the backup."
                if error.errno in {errno.ENOSPC, errno.EDQUOT}
                else "A local file or network connection failed during the backup.",
                "REPLICA_LOCAL_FILE",
                retryable=True,
            )
        # A validation error repeats the rejected value, which can be a secret.
        safe_error = isinstance(
            error, (SettingsProblem, ReplicaTransportError, BackupError, ValueError)
        ) and not isinstance(error, ValidationError)
        code = (
            getattr(error, "code", "REPLICA_FAILED") if safe_error else "REPLICA_FAILED"
        )
        detail = (
            str(error) if safe_error else "Backup operation could not be confirmed."
        )
        # The search at startup is repeated only after a pause or an outage.
        needs_owner = _needs_owner(error, code) or (
            startup_discovery
            and not getattr(error, "retry_after", None)
            and not getattr(error, "retryable", False)
        )
        with self.journal.lock:
            saved = self.journal.get_many(
                {"status": {}, "recovery": None, "job": None, "restore_point": None},
                presence=("recovery", "job", "restore_point"),
            )
            attempts = saved["status"].get("failures", 0) + 1
            delay = getattr(error, "retry_after", None) or 0
            if code == "REPLICA_IN_FLIGHT":
                delay = min(300, 5 * 2 ** min(attempts - 1, 10))
            elif code != "REPLICA_FLOOD_WAIT":
                delay = max(delay, retry_seconds(attempts))
            delay = max(5.0, float(delay))
            if (
                code == "REPLICA_FLOOD_WAIT"
                and not saved["recovery"]
                and not saved["job"]
                and saved["restore_point"]
            ):
                detail = "Routine backup health check delayed. " + detail
            operation = getattr(error, "operation", None) if safe_error else None
            if operation:
                detail += f" Operation: {operation}."
            if not needs_owner:
                detail += f" Retry in {math.ceil(delay)} seconds."
            # Log the exception class, never arbitrary provider text or credentials.
            logger.warning(
                "Independent backup failed: type=%s code=%s", failure_type, code
            )
            phase = saved["status"].get("phase")
            if phase not in _WAITING_PHASES - {"error"}:
                phase = "error" if needs_owner else "waiting"
            self.journal.set(
                "status",
                saved["status"]
                | {
                    "phase": phase,
                    "failures": attempts,
                    "error": {
                        "code": code,
                        "detail": detail[:400],
                        "action": _failure_action(code, needs_owner=needs_owner),
                        "retry_at": 0 if needs_owner else time.time() + delay,
                        **({"startup_discovery": True} if startup_discovery else {}),
                    },
                },
            )
        self.report("error", detail[:400])
        return error

    def backup_search_pause(self) -> float | None:
        """Seconds until the search at startup is tried again, or None if it is over.

        It is over when only the owner can help, or when they chose a backup.
        """
        chosen = ("candidate", "recovery", "activation")
        saved = self.journal.get_many(
            {"status": {}} | dict.fromkeys(chosen), presence=chosen
        )
        error = saved["status"].get("error") or {}
        if any(saved[name] for name in chosen) or not (
            error.get("startup_discovery") and error.get("retry_at")
        ):
            return None
        return seconds_until(error["retry_at"], time.time())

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
            result["value"] = await asyncio.to_thread(
                self._measured, function, *args, **kwargs
            )
            return result["value"]

        try:
            return await stoppable(perform(), self._is_closed)
        except BaseException:
            if "value" in result:
                await _worker(self._discard_staged, result["value"])
            raise

    def _capture(self, *, outstanding_bytes=0):
        return self._staged_store().capture(
            self.runtime.mongo, outstanding_bytes=outstanding_bytes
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
        if self._closed:
            return True
        meta = self.journal.metadata(
            ("status", "recovery") if recovery else ("status",)
        )
        if meta["status"].get("phase") in {"paused", "disabled"}:
            return True
        return bool(recovery and not meta["recovery"]["present"])

    async def _stopped(self, *, recovery: bool = False) -> bool:
        return await _worker(self._is_stopped, recovery=recovery)

    def _stop_requested(self, *, recovery: bool = False) -> bool:
        """Answer from memory only, so a copy can ask before every send."""
        if self._closed:
            return True
        status = self.journal.peek("status") or {}
        if status.get("phase") in {"paused", "disabled"}:
            return True
        return (
            recovery
            and not (self.journal.peek("recovery") or {"present": True})["present"]
        )

    async def _copy_staged(self, transport, value, destination, *, recovery=False):
        return await self._staged_store().copy_staged(
            transport,
            value,
            destination,
            update=self.update,
            stopped=partial(self._stop_requested, recovery=recovery),
        )

    @staticmethod
    def _missing_copies(mapping):
        count, files = mapping.missing_files(FILES_KEPT)
        return {"count": count, "files": files, "complete": True}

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

    def _main_channel_revision(self) -> int:
        """Return the revision of the newest backup made without this channel."""
        backup = getattr(self.runtime, "backup", None)
        read: Callable[[], int] | None = getattr(backup, "confirmed_revision", None)
        return read() if callable(read) else 0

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

    @staticmethod
    async def _still_published(transport, channel, message, size, digest) -> bool:
        """Check a file that an earlier attempt sent; ``False`` if it was deleted."""
        from tgdrive.replication.replica_transport import ReplicaTransportError

        try:
            await transport.verify_capsule(channel, message, size, digest)
        except ReplicaTransportError as error:
            if error.code != "REPLICA_MESSAGE_MISSING":
                raise
            return False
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
        uncopied_files=None,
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
        ) = await self._run_worker(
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

        ids: list[int] = []
        pinned: list[bool] = []
        async with AsyncExitStack() as held:
            for channel, pin in [(target, True), (source, pin_source)]:
                if channel == self.settings.storage_channel:
                    # Held until the restore point is saved, so a daily backup of
                    # the main channel cannot replace this pin in between.
                    await held.enter_async_context(self.main_pin)
                    # A long copy can finish after a newer main-channel backup.
                    if self._main_channel_revision() > catalog["revision"]:
                        pin = False
                if not await _worker(self._publication_active, expected_recovery):
                    return None
                # A restore has checked its new channel itself.
                if pin and expected_recovery is None:
                    await self._recovery.check_replaced_pin(transport, channel, catalog)
                identity = f"bundle:{channel}:{ciphertext_digest}"
                random_id, message = await _worker(self.journal.intent, identity, size)
                if not await _worker(self._publication_active, expected_recovery):
                    return None
                if message is not None and not (
                    await self._still_published(
                        transport, channel, message, size, ciphertext_digest
                    )
                    and (
                        not pin
                        or expected_recovery is not None
                        or await transport.pinned_message(channel) == message
                    )
                ):
                    # Deleted, or something was pinned since then. A restore finds
                    # the pinned message that was sent last, so send it again, and
                    # Telegram ignores a second send with the ID of the first one.
                    message, random_id = None, new_send_id()
                    await _worker(self.journal.renew_intents, {identity: random_id})
                if message is None:
                    message = await transport.publish(
                        channel,
                        path,
                        random_id=random_id,
                        expected_size=size,
                        expected_sha256=ciphertext_digest,
                        caption="TGDrive encrypted recovery backup",
                        pin=pin,
                        can_pin=(
                            recovery_can_pin if expected_recovery is not None else None
                        ),
                    )
                    if message is None:
                        return None
                    await _worker(self.journal.confirm, identity, message)
                if not await _worker(self._publication_active, expected_recovery):
                    return None
                if pin:
                    await self._check_publication_pin(transport, channel, message)
                ids.append(message)
                pinned.append(pin)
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
                        "source_pinned": pinned[1],
                        "backup_channel": target,
                        "backup_message_id": ids[0],
                        "revision": catalog["revision"],
                        "created_at": now(),
                        "bundle_size": size,
                        "format_version": version,
                    },
                    "credentials_digest": credentials_digest,
                    "uncopied_files": uncopied_files,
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
        for channel, pin in zip((target, source), pinned, strict=True):
            if pin:
                await _worker(self.pins.clear, channel)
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

    async def _sync(self, config, **options):
        """Make a restore point, or check the last one. A pause ends it early."""
        with stop_when(self._stop_requested), suppress(WorkStopped):
            await self._make_restore_point(config, **options)

    async def _make_restore_point(self, config, *, check_only=False):
        from tgdrive.replication.replica_transport import ReplicaTransportError

        self._work_seconds, earlier_work = 0.0, 0.0
        self._check_resources()
        store = self.runtime.store
        saved = await _worker(
            self.journal.get_many,
            {
                "status": {},
                "credentials_digest": None,
                "restore_point": {},
                "job": None,
            },
        )
        state, point, job = saved["status"], saved["restore_point"] or {}, saved["job"]
        error = state.get("error") or {}
        if wait := seconds_until(error.get("retry_at"), time.time()):
            raise BackupError(
                "Telegram requested a wait before backup resumes.", retry_after=wait
            )
        connections: int | None = self.settings.managed_revision
        current_credentials = await asyncio.to_thread(self._credentials)
        if await self._stopped():
            return
        unchanged = (
            state.get("protected_revision") == store.revision
            and self._requests == self._answered
            and not state.get("recopy")
            and not self._refresh_due(state)
        )
        check_only = (
            (check_only or unchanged)
            and saved["credentials_digest"] == _credentials_digest(current_credentials)
            and bool(point.get("backup_message_id"))
        )
        if (
            check_only
            and unchanged
            and not error
            and state.get("checked_at", 0) > time.time() - HEALTH_CHECK_INTERVAL_SECONDS
        ):
            confirmed = {"protected_connections": connections}
            if state.get("phase") in {"idle", "waiting", "syncing"}:
                confirmed |= {"phase": "protected", "current_file": "", "error": None}
            await _worker(self.update, **confirmed)
            return
        if check_only:
            await self._check_restore_point(config, point, job)
            return
        if (
            job is not None
            and job["catalog"]["revision"] < store.revision
            and outdated(
                job.get("created_at"), state.get("work_seconds") or 0, time.time()
            )
        ):
            # Finished copies are kept, so a new snapshot costs little.
            await _worker(self.journal.set, "job", None)
            await _worker(self._discard_staged, job)
            job = None
        if job is not None:
            # Saved before a restart, so it can hold older connection settings.
            connections = None
            earlier_work = state.get("work_seconds") or 0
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
        if job is None:
            connections = self.settings.managed_revision
            earlier_work, self._captured = 0.0, self._requests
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
        # Saved now, because a restart continues after this snapshot.
        work = earlier_work + self._work_seconds
        await _worker(self.update, phase="syncing", error=None, work_seconds=work)
        transport = self.factory(self.settings, config["token"])
        copy_mapping = None
        try:
            await transport.start()
            await transport.inspect(self.settings.storage_channel)
            await transport.inspect(config["channel"])
            catalog = job["catalog"]
            copy_mapping = await self._copy_staged(transport, job, config["channel"])
            if copy_mapping is None or await self._stopped():
                return
            missing = await self._run_worker(self._missing_copies, copy_mapping)
            published = await self._publish(
                transport,
                self.settings.storage_channel,
                config["channel"],
                dict(job["credentials"]),
                self.key(),
                recovery_token=config["token"],
                # Pin in main too, so a restore needs only the env's bot token.
                pin_source=True,
                staged_value=job,
                staged_options={
                    "copy_mapping": copy_mapping,
                    "replica_channel": config["channel"],
                },
                uncopied_files=missing | {"revision": catalog["revision"]}
                if missing["count"]
                else None,
            )
            if published is None:
                return
            await _worker(
                self._finish_sync,
                job["created_at"],
                catalog["revision"],
                connections,
                missing["count"],
                earlier_work + self._work_seconds,
            )
            self._answered = self._captured
            self._passed.set()
            if self._requests > self._answered:
                self._wake.set()
            self._request_pacer.reset()
            await _worker(self._discard_staged, job)
            try:
                await self._check_saved_copies(transport, config["channel"])
            except ReplicaTransportError as error:
                # The restore point is confirmed. The next check continues here.
                logger.info("Check of older copies postponed: %s", error.code)
        finally:
            if copy_mapping is not None:
                await _worker(copy_mapping.close)
            await transport.close()

    def _finish_sync(self, saved_at, revision, connections, uncopied, work_seconds):
        message = (
            f"Restore point confirmed in both channels at catalog revision {revision}."
        )
        if uncopied:
            message += (
                f" {uncopied} file{'s are' if uncopied > 1 else ' is'} missing in "
                "Telegram and could not be copied; every other file is protected."
            )
        with self.journal.lock:
            state = self.journal.get("status", {})
            phase = state.get("phase")
            self.journal.set_many(
                {
                    "status": state
                    | {
                        "phase": phase
                        if phase in {"paused", "disabled"}
                        else "protected",
                        "protected_revision": revision,
                        "protected_connections": connections,
                        # A first copy can take days. The backup has only what was
                        # there when it began.
                        "last_success_at": saved_at,
                        "work_seconds": round(work_seconds, 1),
                        "current_file": "",
                        "error": None,
                        "failures": 0,
                        "recopy": False,
                        "checked_at": time.time(),
                    },
                    "report": self._with_report(
                        "warning" if uncopied else "info", message
                    ),
                    "job": None,
                }
            )

    async def _check_restore_point(self, config, point, job):
        """Check the confirmed restore point without copying anything."""
        from tgdrive.replication.replica_transport import ReplicaTransportError

        # Do not present an unchanged drive as copying files again.
        if job is not None:
            await _worker(self.journal.set, "job", None)
            await _worker(self._discard_staged, job)
        await _worker(self.update, phase="protected", current_file="")
        transport = self.factory(self.settings, config["token"])
        try:
            await transport.start()
            await transport.inspect(self.settings.storage_channel)
            await transport.inspect(config["channel"])
            try:
                await transport.verify(
                    config["channel"], point["backup_message_id"], point["bundle_size"]
                )
                current_pin = await transport.pinned_message(config["channel"])
            except ReplicaTransportError as error:
                if error.code != "REPLICA_MESSAGE_MISSING":
                    raise
                current_pin = None
            if current_pin != point["backup_message_id"]:
                await _worker(self.update, recopy=True, checked_at=time.time())
                await _worker(
                    self.report,
                    "warning",
                    "The newest backup is no longer the pinned message of the backup "
                    "channel. TGDrive makes and pins a new one.",
                )
                self._wake.set()
                return
            await self._check_saved_copies(transport, config["channel"])
            await _worker(self.update, error=None, failures=0, checked_at=time.time())
            self._request_pacer.reset()
        finally:
            await transport.close()

    async def _check_saved_copies(self, transport, channel):
        """Look at some older copies in the backup channel, a few every hour.

        A backup trusts copies that it confirmed before. One that is gone since
        then loses its confirmation here, and the next backup copies it again.
        """
        drive_id = self.runtime.store.drive_id
        prefix = f"{drive_id}:{self.settings.storage_channel}:{channel}:"
        saved = await _worker(self.journal.get, "copy_check") or {}
        if saved.get("prefix") != prefix:
            # The copies are new here and were confirmed one by one just now.
            saved = {"prefix": prefix, "finished_at": time.time()}
            await _worker(self.journal.set, "copy_check", saved)
        if 0 <= time.time() - saved.get("finished_at", 0) < COPY_CHECK_ROUND_SECONDS:
            return
        rows = await _worker(
            self.journal.copies_after, prefix, saved.get("after"), COPIES_PER_CHECK
        )
        lost = {}
        for group in batched(rows, READ_BATCH, strict=False):
            if await self._stopped():
                return
            documents = {row["message_id"]: row["size"] for row in group}
            unusable = await transport.unusable_documents(channel, [*documents.items()])
            lost |= {
                row["_id"]: new_send_id()
                for row in group
                if row["message_id"] in unusable
            }
        progress: dict[str, object] = {"prefix": prefix}
        if len(rows) < COPIES_PER_CHECK:
            progress["finished_at"] = time.time()
            for published in (channel, self.settings.storage_channel):
                await _worker(self.journal.forget_old_publications, published)
        else:
            progress["after"] = rows[-1]["_id"]
        if lost:
            # First, so that a stop in between only repeats the check.
            await _worker(self.update, recopy=True)
            await _worker(self.journal.renew_intents, lost)
            await _worker(
                self.report,
                "warning",
                f"{len(lost)} saved cop{'ies are' if len(lost) > 1 else 'y is'} gone "
                "from the backup channel. The next backup copies the files again.",
            )
        await _worker(self.journal.set, "copy_check", progress)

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
        stopped = partial(self._stop_requested, recovery=True)
        with stop_when(stopped), suppress(WorkStopped):
            await self._recovery.recover_copy(recovery)

    async def _recover_staged(self, transport, candidate, recovery, target_pin):
        return await self._recovery.recover_staged(
            transport, candidate, recovery, target_pin
        )

    def activate(self, *, outstanding_bytes=0):
        return self._recovery.activate(outstanding_bytes=outstanding_bytes)

    def complete_activation(self) -> None:
        """Finalize journal state on startup after Recovery Activation completes."""
        self._recovery.complete_activation()

    async def before_mutation(self):
        """Refuse changes only while a channel recovery is being prepared.

        Permanent deletion keeps the original Telegram messages, so it does not
        need a new restore point first: the previous one still brings the file
        back, and the next normal backup records the deletion.
        """
        if await _worker(lambda: self.blocked):
            await _worker(self._check_resources)
            raise SettingsProblem(
                "Channel recovery is in progress. Resume it or disable the "
                "unfinished recovery before changing files.",
                status=409,
            )

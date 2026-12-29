"""Encrypted full MongoDB snapshots, independent of normal transfer completion."""

from __future__ import annotations

import asyncio
import copy
import errno
import hashlib
import logging
import math
import os
import re
import secrets
import stat
import time
from contextlib import nullcontext, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from pymongo.errors import PyMongoError

from tgdrive.core.concurrency import owned_worker
from tgdrive.recovery.backup import BackupError, RecoveryConflict
from tgdrive.recovery.channel_pins import ChannelPins, open_conflicts
from tgdrive.recovery.recovery_file import (
    MAX_STAGED_RECOVERY_BYTES,
    write_recovery_snapshot,
)
from tgdrive.recovery.schedule import (
    LOOK_INTERVAL_SECONDS,
    MINIMUM_INTERVAL_SECONDS,
    QUIET_START_SECONDS,
    ChangeSchedule,
    interval_after,
    outdated,
    retry_seconds,
    seconds_until,
    timed,
    timestamp,
)
from tgdrive.recovery.staged_snapshot import RecoveryResourceLimit
from tgdrive.recovery.stopping import WorkStopped, file_sha256, stoppable
from tgdrive.recovery.storage_check import StorageCheck
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.capacity import (
    measure_capacity,
    probe_for_directory,
    require_headroom,
)
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.store import ROOT_ID, SCHEMA_VERSION
from tgdrive.telegram.client_pool import ClientPoolNotRunning
from tgdrive.telegram.connection_errors import TelegramConnectionError

if TYPE_CHECKING:
    from tgdrive.replication.replica import ChannelReplica

logger = logging.getLogger(__name__)

COLLECTIONS = (
    "catalog",
    "nodes",
    "shares",
    "operations",
    "deletions",
    "preparations",
    "settings",
    "identities",
    "sessions",
    "jobs",
    "receipts",
    "bot_folders",
    "backups",
)
_HISTORY_UNAVAILABLE = "Encrypted Telegram backup history is temporarily unavailable."
_PIN_UNVERIFIED = (
    "The previous Telegram backup pin could not be verified. Its recovery file "
    "is retained; a new backup will be scheduled."
)
FIRST_LOOK_SECONDS = QUIET_START_SECONDS
# The backup channel's cycle also pins a restore point in the main channel. If it
# is this late, for example while it copies many new files, make one without it.
CHANNEL_GRACE_SECONDS = 5 * 60
# Sending the same file fails this often before a new backup replaces it.
MAX_SEND_FAILURES = 5
# Each backup of a busy drive adds one row. Old rows only fill the history.
HISTORY_ROWS_KEPT = 500
_SENDER_GONE = frozenset({"TELEGRAM_ACCOUNT_REMOVED", "TELEGRAM_CREDENTIALS_REVOKED"})
_FINISHED = frozenset({"confirmed", "interrupted", "superseded"})
_worker = owned_worker


def failure_reason(error: BaseException) -> str:
    """Say why a backup failed, without repeating unknown provider text."""
    if isinstance(error, (BackupError, SettingsProblem, TelegramConnectionError)):
        return str(error)
    if isinstance(error, (DatabaseUnavailable, PyMongoError)):
        return "MongoDB could not confirm a step of the backup; it will retry."
    if isinstance(error, OSError) and error.errno in {errno.ENOSPC, errno.EDQUOT}:
        return "Not enough free disk space for the backup; it will retry."
    if isinstance(error, ValueError):
        # Trying again rarely helps, so do not say that all will be well.
        return (
            "The new backup did not pass its own check, so it was not sent. The last "
            "confirmed backup is kept. Please report this problem."
        )
    return "The encrypted Telegram backup will retry automatically."


def _named_wait(error: BaseException) -> float | None:
    """Return the pause that Telegram asked for with this error."""
    return getattr(error, "retry_after", None) or getattr(error, "seconds", None)


def file_checksum(path):
    with Path(path).open("rb") as source:
        return file_sha256(source)


def _pristine_recovery_key(row, drive_id):
    document = row.get("document")
    return (
        set(row) == {"_id", "document"}
        and row["_id"] == "recovery-key"
        and isinstance(document, dict)
        and set(document) == {"key", "drive_id"}
        and isinstance(document["key"], str)
        and re.fullmatch(r"[a-fA-F0-9]{64}", document["key"]) is not None
        and (document["drive_id"] is None or document["drive_id"] == drive_id)
    )


def check_restore_destination(backend, *, allow_pristine=False, session=None):
    """Accept an empty database or an unused automatically initialized drive."""
    catalogs = list(backend.db.catalog.find({}, session=session))
    if not allow_pristine:
        if any(backend.db[name].find_one({}, session=session) for name in COLLECTIONS):
            raise FileExistsError("Restore requires an empty MongoDB database")
        return
    if not catalogs:
        # Signing into a recovery-only shell creates sessions and may refresh
        # account names; neither is an existing drive to overwrite.
        if any(
            backend.db[name].find_one({}, session=session)
            for name in COLLECTIONS
            if name not in {"sessions", "identities", "settings"}
        ):
            raise FileExistsError(
                "This database contains drive records. Restore into an empty database."
            )
        if any(
            not _pristine_recovery_key(row, None) and row.get("_id") != "encryption"
            for row in backend.db.settings.find({}, session=session)
        ):
            raise FileExistsError("The destination contains saved settings changes")
        return
    if len(catalogs) != 1:
        raise FileExistsError("The destination is not a new, unused drive")
    catalog = catalogs[0]
    # create() starts at revision 1; initial channel binding is the sole commit.
    if (
        catalog.get("_id") != "catalog"
        or catalog.get("schema_version") != SCHEMA_VERSION
        or catalog.get("revision") != 2
        or catalog.get("generation") != 1
    ):
        raise FileExistsError("Restore requires a new, unused drive")
    nodes = list(backend.db.nodes.find({}, session=session))
    if (
        len(nodes) != 1
        or nodes[0].get("_id") != ROOT_ID
        or nodes[0].get("parent_id") is not None
        or nodes[0].get("kind") != "folder"
        or nodes[0].get("name") != "/"
        or nodes[0].get("trashed") is not False
    ):
        raise FileExistsError("The destination already contains files or folders")
    for name in COLLECTIONS:
        if name in {
            "catalog",
            "nodes",
            "settings",
            "sessions",
            "identities",
            "backups",
        }:
            continue
        if backend.db[name].find_one({}, session=session):
            raise FileExistsError("The destination contains drive work or shared links")
    for row in backend.db.settings.find({}, session=session):
        if row.get("_id") in {"bootstrap", "encryption"}:
            continue
        if row.get("_id") == "telegram" and row.get("revision") == 1:
            continue
        if _pristine_recovery_key(row, catalog.get("drive_id")):
            continue
        raise FileExistsError("The destination contains saved settings changes")


class _PinnedAbove(Exception):
    """A message that was sent later is pinned, so this backup stays hidden."""


class PinConflict(BackupError):
    """Another installation's backup is pinned where this one belongs."""


class MongoProtection:
    """Cloud commits protect normal work; Telegram copies run independently."""

    def __init__(
        self,
        settings,
        pool,
        backend,
        *,
        remaining_staging_bytes=None,
        verify_channel=None,
    ):
        self.settings, self.pool, self.backend = settings, pool, backend
        self._remaining_staging_bytes = remaining_staging_bytes or (lambda: 0)
        self._verify_channel = verify_channel
        self.replica: ChannelReplica | None = None
        self._stop = asyncio.Event()
        self._task = None
        self._lock = asyncio.Lock()
        self._last_error = None
        # The newest attempt failed, so ``_last_error`` is not an old one.
        self._failing = False
        self._last_success_at = None
        self._last_success_trigger = None
        self._last_success_revision = 0
        # Processor time that the newest confirmed backup needed.
        self._last_work_seconds = 0.0
        self._latest_backup = None
        self._archives: list[dict] | None = None
        self._schedule = ChangeSchedule()
        self._started_at = time.time()
        # Moments of the monotonic clock.
        self._late_since: float | None = None
        self._retry_at = 0.0
        self._failures = 0
        self._send_failures: dict[str, int] = {}
        # A finished file whose row may be missing in MongoDB.
        self._unsaved_file: Path | None = None
        self._requested = False
        self._check: asyncio.Task | None = None
        # A backup that the owner asked for and that may outlast the request.
        self.running: asyncio.Task | None = None
        self.recovery_required = False
        self.recovery_error = None

    async def restore(self):
        store = await asyncio.to_thread(MongoStore, self.backend)
        self._latest_backup = None
        self._archives = None
        self._last_success_revision = 0
        self._last_success_at = None
        self._last_success_trigger = None
        self._last_error = None
        try:
            latest = await asyncio.to_thread(self.history, limit=1)
            if latest:
                row = latest[0]
                if self._needs_historic_pin_check(row):
                    await self._verify_historic_pin(row)
                self._observe_backup(row)
                if self._last_success_at is None:
                    previous = await asyncio.to_thread(
                        self.backend.db.backups.find_one,
                        {
                            "status": "confirmed",
                            "$or": [
                                {"format": {"$ne": "tgdrive-backup-v2"}},
                                {
                                    "pin_verified_at": {
                                        "$exists": True,
                                        "$nin": [None, ""],
                                    }
                                },
                            ],
                        },
                        sort=[("confirmed_at", -1)],
                    )
                    if previous is not None:
                        self._observe_backup(previous)
                if row.get("status") == "unverified":
                    self._last_error = _PIN_UNVERIFIED
        except Exception:
            self._last_error = _HISTORY_UNAVAILABLE
        return store

    @staticmethod
    def _needs_historic_pin_check(row):
        return (
            row is not None
            and row.get("status") == "confirmed"
            and row.get("format") == "tgdrive-backup-v2"
            and not row.get("pin_verified_at")
        )

    async def _verify_historic_pin(self, row):
        """Recheck old publication claims without replacing any channel pin."""
        try:
            message = row.get("message_id")
            if (
                type(message) is not int
                or message <= 0
                or row.get("channel_id") != self.settings.storage_channel
            ):
                raise BackupError("The historical backup has no valid pin receipt")
            async with asyncio.timeout(10):
                async with self.pool.lease(client_name=row.get("sender")) as client:
                    if await client.get_pinned_message_id(row["channel_id"]) != message:
                        raise BackupError(
                            "The historical backup is not the current pin"
                        )
        except ClientPoolNotRunning:
            # Catalog startup opens before Telegram accepts its first leases.
            return
        except Exception:
            values = {"status": "unverified"}
        else:
            values = {"pin_verified_at": datetime.now(UTC).isoformat()}
        await self._update_row(row["id"], values)
        row.update(values)

    async def _update_row(self, identity, values):
        await _worker(
            self.backend.write,
            self.backend.db.backups,
            "update_one",
            {"_id": identity},
            {"$set": values},
        )
        self._archives = None

    async def _save(self, row, **values):
        """Save progress of a backup before anything relies on it."""
        await self._update_row(row["_id"], values)
        row.update(values)
        self._observe_backup(row, newest=True)

    def _observe_backup(self, row, *, newest=False):
        if self._latest_backup is None or row.get(
            "created_at", ""
        ) >= self._latest_backup.get("created_at", ""):
            self._latest_backup = {
                key: value
                for key, value in row.items()
                if key not in {"_id", "local_path"}
            }
        if row.get("status") == "confirmed" and (
            row.get("format") != "tgdrive-backup-v2" or row.get("pin_verified_at")
        ):
            # The moment of its content. After an outage, Telegram can confirm a
            # backup days later, and it lacks everything that changed meanwhile.
            saved_at, revision = row.get("created_at"), row.get("revision") or 0
            # A backup confirmed by this run is the newest one, even if the server's
            # clock was set back meanwhile.
            if saved_at and (newest or saved_at > (self._last_success_at or "")):
                self._last_success_at = saved_at
                self._last_success_trigger = row.get("trigger")
                self._last_success_revision = revision
                self._last_work_seconds = row.get("work_seconds") or 0.0

    def latest_history(self):
        """Read the latest observed publication without querying MongoDB."""
        if self._latest_backup is None:
            return []
        row = copy.deepcopy(self._latest_backup)
        if self._needs_historic_pin_check(row):
            row["status"] = "unverified"
        return [row]

    def local_archives(self):
        """Return retained download candidates without hiding an older local file.

        The Backups page asks for this again and again. Only this object writes
        these rows, so they are read once and again after each change.
        """
        if self._archives is None:
            rows = self.backend.db.backups.find(
                {"status": {"$in": ["confirmed", "unverified"]}},
                projection={
                    "_id": 0,
                    "id": 1,
                    "created_at": 1,
                    "sha256": 1,
                    "status": 1,
                },
            ).sort("created_at", -1)
            self._archives = list(rows)
        return self._archives

    def check_local_binding(self, store):
        if store.storage_channel_id not in (None, self.settings.storage_channel):
            raise RecoveryConflict(
                "This MongoDB drive belongs to a different Telegram channel"
            )

    def check_upload_allowed(self, store):
        self.backend.check_owner()
        self.check_local_binding(store)

    async def _check_recovery_pause(self):
        replica = self.replica
        if replica is not None and await _worker(lambda: replica.blocked):
            raise SettingsProblem(
                "Channel recovery has paused Telegram changes.", status=409
            )

    async def verify_lineage(self, store):
        """Check that this drive and its storage channel accept changes."""
        await self._check_recovery_pause()
        if self._verify_channel is not None:
            await self._verify_channel()
        await asyncio.to_thread(self.check_upload_allowed, store)

    async def verify_catalog(self, store):
        """The same for a change that needs nothing from Telegram."""
        await self._check_recovery_pause()
        await asyncio.to_thread(self.check_upload_allowed, store)

    async def ensure_revision(self, store, required_revision):
        def committed():
            self.check_upload_allowed(store)
            revision = store.revision
            if required_revision > revision:
                raise BackupError("The catalog revision is not committed")
            return revision

        return await asyncio.to_thread(committed)

    def protection_status(self, store):
        try:
            self.check_upload_allowed(store)
            state, error = "protected", None
        except Exception:
            state, error = "error", "MongoDB connection or ownership needs attention"
        revision = store.revision
        result = {
            "state": state,
            "backend": "mongodb",
            "metadata_revision": revision,
            "protected_revision": revision if state == "protected" else 0,
            "backup_error": self._last_error,
            "last_success_at": self._last_success_at,
        }
        journal = getattr(getattr(self, "replica", None), "journal", None)
        defaults = {
            "config": {},
            "status": {},
            "restore_test": None,
            "pin_conflicts": {},
        }
        saved = journal.get_many(defaults) if journal else {}
        enabled = bool(saved.get("config", {}).get("enabled"))
        independent = saved.get("status", {}) if enabled else {}
        # MongoDB ownership above does not establish Telegram backup confirmation.
        result["independent_backup"] = {
            "enabled": enabled,
            "phase": independent.get("phase"),
            "protected_revision": independent.get("protected_revision"),
            "last_success_at": independent.get("last_success_at"),
            "error": independent.get("error"),
        }
        if enabled:
            result["last_success_at"] = max(
                independent.get("last_success_at"),
                self._last_success_at,
                key=timestamp,
            )
            result["backup_error"] = self._both_errors(revision, independent)
        else:
            latest = self._latest_backup or {}
            retry_pending = latest.get("status") == "pending"
            retry_at = latest.get("retry_at") if retry_pending else None
            next_eligible_at = None
            if self._last_success_at and not retry_pending:
                with suppress(TypeError, ValueError, OverflowError, OSError):
                    next_eligible_at = time.time() + self._scheduled_delay(
                        self._last_success_at
                    )
            result["standalone_backup"] = {
                "last_trigger": self._last_success_trigger,
                "next_eligible_at": next_eligible_at,
                "retry_pending": retry_pending,
                "retry_after": retry_at
                if isinstance(retry_at, (int, float))
                and math.isfinite(retry_at)
                and retry_at > time.time()
                else None,
            }
        result["summary"] = self._summary(
            revision,
            saved.get("status", {}),
            result["backup_error"],
            enabled,
            saved.get("restore_test"),
        )
        # Backups of another installation that wait for the owner's decision.
        result["pin_conflicts"] = open_conflicts(saved.get("pin_conflicts"))
        if error:
            result["error"] = error
        return result

    def health(self) -> tuple[float, bool, bool]:
        """Read off the event loop: the newest confirmed backup, whether the owner asked
        for it, and whether changes stay unprotected or need the owner."""
        config, status = self._channel_state()
        saved_at = timestamp(self._last_success_at)
        manual = self._last_success_trigger == "manual"
        if not config.get("enabled"):
            return saved_at, manual, bool(self._last_error)
        channel_at = timestamp(status.get("last_success_at"))
        error = status.get("error") or {}
        # Telegram asked for a pause; the next try follows on its own.
        waiting = not error or error.get("code") == "REPLICA_FLOOD_WAIT"
        # The main channel makes the backups while the backup channel cannot.
        failing = not waiting and (self._failing or status.get("phase") == "error")
        return max(saved_at, channel_at), manual and saved_at > channel_at, failing

    def _last_point(self, channel_status):
        """Return the revision and time of the newest confirmed restore point."""
        return max(
            (self._last_success_revision, timestamp(self._last_success_at)),
            (
                channel_status.get("protected_revision") or 0,
                timestamp(channel_status.get("last_success_at")),
            ),
        )

    def _both_errors(self, revision, channel_status) -> str | None:
        """Name what keeps changes unprotected, or needs the owner.

        A backup channel that waits is no problem once the main channel has it all.
        """
        pending = revision > self._last_point(channel_status)[0]
        problems = []
        if pending and self._failing and self._last_error:
            problems.append(self._last_error)
        if pending or channel_status.get("phase") == "error":
            problems.append((channel_status.get("error") or {}).get("detail"))
        return " ".join(filter(None, problems)) or None

    def _summary(self, revision, channel_status, error, enabled, test):
        """Answer one question: what could be restored if MongoDB were lost now?"""
        saved_revision, saved_at = self._last_point(channel_status)
        pending = max(0, revision - saved_revision)
        limit = 2 * max(self.settings.mongodb_backup_seconds, MINIMUM_INTERVAL_SECONDS)
        late = pending > 0 and time.time() - (saved_at or self._started_at) > limit
        phase = channel_status.get("phase")
        stopped = phase == "error" or (phase == "paused" and pending > 0)
        # The main channel has everything, but the second copy is days behind.
        channel_at = timestamp(channel_status.get("last_success_at"))
        behind = revision > (channel_status.get("protected_revision") or 0) and (
            time.time() - (channel_at or self._started_at) > limit
        )
        return {
            "restore_point_at": datetime.fromtimestamp(saved_at, UTC).isoformat(
                timespec="seconds"
            )
            if saved_at
            else None,
            "restore_point_revision": saved_revision,
            "unprotected_changes": pending,
            "error": error,
            "late": late,
            # The newest weekly test that opens the pinned backup.
            "restore_test": test,
            "needs_attention": bool(error)
            or late
            or (enabled and (stopped or behind))
            or bool(test and not test["ok"]),
        }

    def history(self, *, limit=None):
        rows = self.backend.db.backups.find(
            {}, projection={"_id": 0, "local_path": 0}
        ).sort("created_at", -1)
        return list(rows.limit(limit or 100))

    async def backup(self, store, *, force=False):
        await self.verify_lineage(store)
        if await _worker(lambda: store.storage_channel_id is None):
            await _worker(store.bind_storage_channel, self.settings.storage_channel)
        if self._needs_historic_pin_check(self._latest_backup):
            async with self._lock:
                row = self._latest_backup
                if row is not None and self._needs_historic_pin_check(row):
                    await self._verify_historic_pin(row)
                    self._observe_backup(row)
                    if row.get("status") == "unverified":
                        self._last_error = _PIN_UNVERIFIED
        if force:
            return await self.snapshot_now(store)
        return False

    def _scheduled_delay(self, confirmed_at):
        interval = self.settings.mongodb_backup_seconds
        if confirmed_at is None:
            return interval
        confirmed = datetime.fromisoformat(confirmed_at).timestamp()
        return interval - max(0, time.time() - confirmed)

    def _channel_state(self):
        """Return the backup channel's settings and status from memory."""
        journal = getattr(self.replica, "journal", None)
        if journal is None:
            return {}, {}
        saved = journal.get_many({"config": {}, "status": {}})
        return saved["config"], saved["status"]

    def _due(self, store) -> bool:
        """Decide from memory whether this drive needs a new restore point now."""
        if self.replica is not None and self.replica.blocked:
            return False
        if self._requested or (self._latest_backup or {}).get("status") in {
            "pending",
            "interrupted",
        }:
            return True
        config, status = self._channel_state()
        now = time.time()
        revision, saved_at = self._last_point(status)
        work = max(self._last_work_seconds, status.get("work_seconds") or 0.0)
        changed = self._schedule.due(
            store.revision, revision, saved_at, now, interval_after(work)
        )
        # Settings and reading positions change without a new revision, so a
        # backup is also made after the interval.
        if not changed and now - saved_at < self.settings.mongodb_backup_seconds:
            self._late_since = None
            return False
        wait = seconds_until((status.get("error") or {}).get("retry_at"), now)
        if (
            not config.get("enabled")
            or status.get("phase") in {"paused", "error"}
            or wait > CHANNEL_GRACE_SECONDS
        ):
            return True
        tick = time.monotonic()
        if self._late_since is None:
            self._late_since = tick
        # Reading a very large drive alone can take longer than that.
        return tick - self._late_since >= max(CHANNEL_GRACE_SECONDS, 3 * work)

    def _replaced_by_channel_backup(self, row) -> bool:
        """The backup channel's cycle may have pinned newer content meanwhile."""
        _, status = self._channel_state()
        return (status.get("protected_revision") or 0) >= row.get("revision", 0) and (
            timestamp(status.get("last_success_at")) > timestamp(row["created_at"])
        )

    def confirmed_revision(self) -> int:
        return self._last_success_revision

    def last_restore_point(self) -> float:
        """Return the date of the newest confirmed restore point, or 0."""
        return self._last_point(self._channel_state()[1])[1]

    def request_backup(self):
        """Make a new backup at the next look, whatever the schedule says."""
        self._requested = True

    def drive_id(self):
        return self.backend.db.catalog.find_one({"_id": "catalog"})["drive_id"]

    @property
    def pins(self) -> ChannelPins | None:
        journal = getattr(self.replica, "journal", None)
        if journal is None:
            return None
        return ChannelPins(self.backend.db, journal, self.settings.storage_channel)

    def _restore_identity(self):
        """Return the ID of the restore that made this drive, if there was one."""
        catalog = self.backend.db.catalog.find_one({"_id": "catalog"}) or {}
        return catalog.get("replica_activation_id")

    async def _give_up(self, row, reason):
        """Stop a backup that can never finish."""
        await self._retire(row, "interrupted")
        raise BackupError(reason + "; a new snapshot will be scheduled")

    async def _retire(self, row, status):
        """Remove the local file too, because it is never sent again."""
        await self._save(row, status=status)
        await asyncio.to_thread(self._prune_confirmed_files, [row], None)

    async def snapshot_now(self, store, *, scheduled=False):
        """Make a new restore point in the main channel and confirm it."""
        async with self._lock:
            required = store.revision
            try:
                made = await self._snapshot(store, scheduled)
                saved, _ = self._last_point(self._channel_state()[1])
                if self._requested or (not scheduled and saved < required):
                    # That was an older snapshot which still had to be sent, or it
                    # could not be pinned above a newer message.
                    made = await self._snapshot(store, scheduled)
            except WorkStopped:
                raise BackupError(
                    "TGDrive is stopping. It makes the backup after the next start."
                ) from None
            except Exception as error:
                self._failing, self._last_error = True, failure_reason(error)
                raise
            self._failing = False
            return made

    async def _snapshot(self, store, scheduled):
        await self.verify_lineage(store)
        backend = self.backend
        pending = await asyncio.to_thread(
            backend.db.backups.find_one,
            {"status": "pending"},
            sort=[("created_at", 1)],
        )
        if self._unsaved_file is not None and pending is None:
            # MongoDB did not save the row of the last attempt, so nothing knows its
            # file. Repeated failures would fill the disk.
            await asyncio.to_thread(self._unsaved_file.unlink, missing_ok=True)
        self._unsaved_file = None
        restored = await asyncio.to_thread(self._restore_identity)
        if pending is not None and (
            await asyncio.to_thread(self._replaced_by_channel_backup, pending)
            # A restore brings back a row that describes the drive before it.
            or pending.get("restore") != restored
            # Nothing was stored for hours, so send what the drive is now.
            or (
                pending.get("message_id") is None
                and pending["revision"] < store.revision
                and not seconds_until(pending.get("retry_at"), time.time())
                and outdated(
                    pending["created_at"], self._last_work_seconds, time.time()
                )
            )
        ):
            await self._retire(pending, "superseded")
            pending = None
        # An explicit backup may have confirmed while the timer or lock was waiting.
        if (
            scheduled
            and pending is None
            and not await asyncio.to_thread(self._due, store)
        ):
            return False
        try:
            previous_files = await asyncio.to_thread(
                lambda: list(
                    backend.db.backups.find(
                        {
                            "status": "confirmed",
                            "format": "tgdrive-backup-v2",
                        }
                    )
                )
            )
        except Exception:
            previous_files = []
            logger.warning(
                "Could not list older confirmed local recovery files for cleanup"
            )
        from tgdrive.core import encryption

        key = bytes.fromhex(encryption.backup_key())
        if (
            pending is not None
            and pending.get("key_sha256") != hashlib.sha256(key).hexdigest()
        ):
            # A pending file from a different key is abandoned, never resent.
            await self._save(pending, status="superseded")
            pending = None
        if pending is None:
            identity = secrets.token_urlsafe(16)
            directory = self.settings.resolved_cache_dir / "mongo-backups"
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = directory / (identity + ".tgdb")
            # Journals are event-loop owned; workers receive only this value.
            outstanding_bytes = self._remaining_staging_bytes()
            started_at = datetime.now(UTC).isoformat()
            try:
                (revision, counts, digest), work_seconds = await stoppable(
                    _worker(
                        timed,
                        write_recovery_snapshot,
                        backend,
                        path,
                        key,
                        self.settings,
                        outstanding_bytes=outstanding_bytes,
                    ),
                    self._stop.is_set,
                )
            except asyncio.CancelledError:
                # It can have finished before the cancellation was seen.
                path.unlink(missing_ok=True)
                raise
            row = {
                "_id": identity,
                "id": identity,
                "status": "pending",
                "trigger": "scheduled" if scheduled else "manual",
                "created_at": started_at,
                "revision": revision,
                "local_path": str(path),
                "sha256": digest,
                "random_id": secrets.randbits(63),
                "sender": None,
                "message_id": None,
                "channel_id": self.settings.storage_channel,
                "retry_at": 0,
                "counts": counts,
                "format": "tgdrive-backup-v2",
                "key_sha256": hashlib.sha256(key).hexdigest(),
                "restore": restored,
                "work_seconds": round(work_seconds, 1),
            }
            self._unsaved_file = path
            await _worker(backend.write, backend.db.backups, "insert_one", row)
            self._unsaved_file = None
            pending = row
        self._observe_backup(pending)
        if pending["channel_id"] != self.settings.storage_channel:
            await self._give_up(
                pending, "The previous backup belongs to another channel"
            )
        remaining = seconds_until(pending.get("retry_at"), time.time())
        if remaining > 0:
            raise BackupError(
                "Telegram backup is waiting before retry", retry_after=remaining
            )
        upload_path: Path | None = None
        upload_digest: str | None = None
        if pending.get("message_id") is None:
            upload_path = Path(pending["local_path"])
            # A fresh host may lack the old temporary file. Never resend
            # changed bytes under an existing random_id.
            if not upload_path.is_file():
                await self._give_up(pending, "The previous backup file is unavailable")
            upload_digest = await stoppable(
                _worker(file_checksum, upload_path), self._stop.is_set
            )
            if upload_digest != pending["sha256"]:
                await self._give_up(pending, "The staged backup checksum failed")
        try:
            if pending.get("message_id") is not None:
                await self._publish(pending, previous_files)
                return True
            assert upload_path is not None and upload_digest is not None
            async with self.pool.lease(client_name=pending["sender"]) as client:
                if pending["sender"] is None:
                    await self._save(pending, sender=client.name)
                message = await client.send_document(
                    self.settings.storage_channel,
                    str(upload_path),
                    file_name="tgdrive-backup.tgdb",
                    random_id=pending["random_id"],
                    caption="TGDrive encrypted recovery file · "
                    + pending["created_at"],
                )
                identity = getattr(message, "id", None)
                if type(identity) is not int or identity <= 0:
                    raise BackupError("Telegram did not confirm the backup")
                # Verify the exact remote encrypted bytes before recording success.
                fetched = await client.get_messages(
                    self.settings.storage_channel, message_ids=identity
                )
                remote_size = getattr(
                    getattr(fetched, "document", None), "file_size", None
                )
                if (
                    not isinstance(remote_size, int)
                    or remote_size != upload_path.stat().st_size
                ):
                    raise BackupError("Telegram backup size verification failed")
                remote_hash = await self._read_remote(client, fetched, remote_size)
                if remote_hash != upload_digest:
                    raise BackupError("Telegram backup verification failed")
            # Persist verified-send evidence before pinning. A retry on a new
            # host needs neither another upload nor the old temporary file.
            await self._save(pending, message_id=identity)
            await self._publish(pending, previous_files)
            return True
        except Exception as exc:
            seconds = getattr(exc, "retry_after", None)
            if seconds is None:
                seconds = getattr(exc, "seconds", None)
            if (
                (type(seconds) is int or type(seconds) is float)
                and math.isfinite(seconds)
                and seconds > 0
            ):
                deadline = time.time() + seconds + 0.25
                await self._save(pending, retry_at=deadline)
                await self.pool.defer_channel(deadline)
            elif pending.get("message_id") is None:
                await self._count_send_failure(pending, exc)
            self._last_error = (
                str(exc)
                if isinstance(exc, BackupError)
                else ("The encrypted Telegram backup will retry automatically.")
            )
            raise

    async def _count_send_failure(self, row, error):
        """Only its sender may repeat a send, so a lost sender ends the attempt."""
        failures = self._send_failures.get(row["_id"], 0) + 1
        self._send_failures[row["_id"]] = failures
        if failures >= MAX_SEND_FAILURES or (
            isinstance(error, TelegramConnectionError) and error.code in _SENDER_GONE
        ):
            await self._retire(row, "interrupted")

    @staticmethod
    async def _read_remote(client, message, size, target=None):
        """Download a stored backup and return its checksum."""
        digest = hashlib.sha256()
        iterator = client.stream_media(
            message, limit=(size + 1024**2 - 1) // 1024**2, offset=0
        )
        try:
            async for block in iterator:
                digest.update(block)
                if target is not None:
                    await asyncio.to_thread(target.write, block)
        finally:
            await iterator.aclose()
        return digest.hexdigest()

    async def _publish(self, row, previous_files):
        """Confirm recovery only after the verified ciphertext is discoverable."""
        self.backend.check_owner()
        # The backup channel's cycle pins its own file here. One at a time, and
        # never an older one over a newer one.
        main_pin = getattr(self.replica, "main_pin", None) or nullcontext()
        async with main_pin:
            if await asyncio.to_thread(self._replaced_by_channel_backup, row):
                await self._retire(row, "superseded")
                self._last_error = None
                return
            try:
                await self._pin(row, row["message_id"])
            except _PinnedAbove:
                await self._retire(row, "superseded")
                self._last_error, self._requested = None, True
                return
            verified_at = datetime.now(UTC).isoformat()
            await self._save(
                row,
                status="confirmed",
                confirmed_at=verified_at,
                pin_verified_at=verified_at,
            )
            if self.pins is not None:
                await _worker(self.pins.clear, row["channel_id"])
        await asyncio.to_thread(self._prune_confirmed_files, previous_files, row["id"])
        await self._prune_history(row["_id"])
        self._last_error, self._requested = None, False
        logger.info(
            "Drive backup saved and pinned: revision %s, trigger %s",
            row.get("revision"),
            row.get("trigger", "unknown"),
        )

    async def _pin(self, row, message_id):
        """Pin and verify discovery; leave failed publication pending for retry."""

        async def pin(sender):
            async with self.pool.lease(client_name=sender) as client:
                self.backend.check_owner()
                await self._check_current_pin(client, row)
                try:
                    await client.pin_message(self.settings.storage_channel, message_id)
                    if await client.get_pinned_message_id(row["channel_id"]) != (
                        message_id
                    ):
                        raise BackupError("The backup pin could not be verified")
                except Exception as error:
                    if not _named_wait(error) and await self._is_deleted(client, row):
                        await self._give_up(row, "The backup was deleted in Telegram")
                    raise

        try:
            try:
                await pin(row["sender"])
            except TelegramConnectionError as error:
                if error.code not in _SENDER_GONE:
                    raise
                # The file is already stored, so any storage bot can pin it.
                await pin(None)
        except (
            DatabaseUnavailable,
            PinConflict,
            TelegramConnectionError,
            _PinnedAbove,
        ):
            raise
        except Exception as error:
            if row["status"] == "interrupted":
                raise
            self._last_error = (
                "The backup is awaiting its recovery pin. Grant the storage bot "
                "Edit Messages permission; publication will retry automatically."
            )
            raise BackupError(
                self._last_error,
                retry_after=_named_wait(error),
            ) from error

    @staticmethod
    async def _is_deleted(client, row) -> bool:
        """Nobody can pin a message that is gone, so its backup can never finish."""
        try:
            message = await client.get_messages(
                row["channel_id"], message_ids=row["message_id"]
            )
        except Exception:
            return False
        return getattr(message, "document", None) is None

    async def _check_current_pin(self, client, row):
        """Never hide a backup that this installation did not make."""
        channel = row["channel_id"]
        current = await client.get_pinned_message_id(channel)
        pins = self.pins
        if current in (None, row["message_id"]) or pins is None:
            return
        if not await asyncio.to_thread(
            pins.made_here, channel, current
        ) and not await asyncio.to_thread(pins.approved, channel, current):
            await self._check_foreign_pin(client, row, current)
        if current > row["message_id"]:
            # A restore finds the pinned message that was sent last, so pinning
            # this one would change nothing.
            raise _PinnedAbove

    async def _check_foreign_pin(self, client, row, current):
        channel, pins = row["channel_id"], self.pins
        assert pins is not None
        first = (
            await asyncio.to_thread(
                self.backend.db.backups.find_one,
                {
                    "status": "confirmed",
                    "key_sha256": row["key_sha256"],
                    "restore": row.get("restore"),
                },
            )
            is None
        )
        pinned = await self._read_pin(client, channel, current)
        if pinned is None:
            return
        drive_id = await asyncio.to_thread(self.drive_id)
        if await asyncio.to_thread(
            pins.may_replace,
            channel,
            current,
            pinned,
            drive_id=drive_id,
            revision=row["revision"],
            first=first,
        ):
            return
        logger.warning("The storage channel has a pinned backup of another server")
        raise PinConflict(
            await _worker(
                pins.save_conflict, channel, current, pinned, drive_id=drive_id
            )
        )

    async def _read_pin(self, client, channel, message_id):
        """Open a pinned backup and return its drive, revision, files and date.

        ``None`` means that it is not a TGDrive backup, and an empty drive that
        this installation cannot open it. Nothing is kept or changed.
        """
        message = await client.get_messages(channel, message_ids=message_id)
        document = getattr(message, "document", None)
        name = getattr(document, "file_name", None) or ""
        size = getattr(document, "file_size", None)
        if (
            type(size) is not int
            or size > MAX_STAGED_RECOVERY_BYTES
            or re.fullmatch(r"tgdrive-.*\.tgdb", name) is None
        ):
            return None
        assert self.replica is not None
        replica = self.replica
        path = replica.directory / (".pinned-" + secrets.token_hex(12))
        await asyncio.to_thread(self._require_room, replica.directory, size)
        bundle = None
        try:
            with path.open("xb") as target:
                path.chmod(0o600)
                digest = await self._read_remote(client, message, size, target)
            try:
                bundle = await replica._staged_worker(
                    replica._read_bundle,
                    path,
                    replica.key(),
                    outstanding_bytes=self._remaining_staging_bytes(),
                )
            except RecoveryResourceLimit:
                raise
            except SettingsProblem, ValueError:
                return {"drive_id": None, "revision": None, "files": None}
            return {
                "sha256": digest,
                "created_at": bundle["created_at"],
                "drive_id": bundle["catalog"]["drive_id"],
                "revision": bundle["catalog"]["revision"],
                "files": bundle["file_count"],
            }
        finally:
            path.unlink(missing_ok=True)
            await _worker(replica._discard_staged, bundle)

    def _require_room(self, directory, size):
        require_headroom(
            measure_capacity(
                directory, probe_directory=probe_for_directory(self.settings, directory)
            ),
            size,
            reserve_bytes=self.settings.min_free_bytes,
            outstanding_bytes=self._remaining_staging_bytes(),
        )

    async def pinned_and_newest(self) -> tuple[int | None, int]:
        """Return what a restore would find now, and what it should find.

        The second is 0 until this drive has pinned its first own backup.
        """
        channel, pins = self.settings.storage_channel, self.pins
        # Held while a new backup is pinned and saved.
        async with getattr(self.replica, "main_pin", None) or nullcontext():
            async with self.pool.lease() as client:
                current = await client.get_pinned_message_id(channel)
            newest = await asyncio.to_thread(pins.newest, channel) if pins else 0
        return current, newest

    async def read_current_pin(self):
        """Open the newest pinned backup, or return ``None`` when there is none."""
        current, newest = await self.pinned_and_newest()
        if current is None:
            return None
        async with self.pool.lease() as client:
            found = await self._read_pin(client, self.settings.storage_channel, current)
        return found and found | {"message_id": current, "newest": newest}

    async def use_this_drive(self, messages: list[int]) -> None:
        """Pin a new backup above those of another installation; delete nothing."""
        pins, replica = self.pins, self.replica
        if pins is None or replica is None or not await _worker(pins.approve, messages):
            raise SettingsProblem(
                "The pinned backups changed in the meantime. Look at them again.",
                status=409,
            )
        self._retry_at = 0.0
        self.request_backup()
        status = await asyncio.to_thread(replica.journal.get, "status", {})
        if (status.get("error") or {}).get("code") == "REPLICA_PIN_CHANGED":
            await replica.action("retry")

    async def _prune_history(self, current):
        """Drop the oldest finished rows; the files in Telegram stay."""
        backups = self.backend.db.backups

        def prune():
            old = list(
                backups.find(
                    {"status": {"$ne": "pending"}, "_id": {"$ne": current}},
                    projection={"_id": 1, "created_at": 1},
                )
                .sort("created_at", -1)
                .skip(HISTORY_ROWS_KEPT - 1)
            )
            if old:
                oldest = {"_id": {"$in": [row["_id"] for row in old]}}
                self.backend.write(backups, "delete_many", oldest)

        try:
            await _worker(prune)
            self._archives = None
        except DatabaseUnavailable, PyMongoError:
            logger.warning("Could not remove old rows of the backup history")

    def _prune_confirmed_files(self, rows, current_id):
        """Remote copies and pending ciphertext outlive local download retention."""
        directory = self.settings.resolved_cache_dir / "mongo-backups"
        try:
            resolved = directory.resolve()
            descriptor = os.open(
                directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            )
            try:
                for row in rows:
                    identity = row.get("id")
                    if (
                        not isinstance(identity, str)
                        or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identity) is None
                        or identity == current_id
                        or row.get("status") not in _FINISHED
                        or row.get("format") != "tgdrive-backup-v2"
                    ):
                        continue
                    filename = identity + ".tgdb"
                    path = directory / filename
                    if (
                        row.get("local_path") != str(path)
                        or path.resolve().parent != resolved
                    ):
                        continue
                    try:
                        info = os.stat(
                            filename, dir_fd=descriptor, follow_symlinks=False
                        )
                    except FileNotFoundError:
                        continue
                    if stat.S_ISREG(info.st_mode):
                        os.unlink(filename, dir_fd=descriptor)
            finally:
                os.close(descriptor)
        except Exception:
            logger.warning(
                "Could not remove an older confirmed local recovery file; "
                "the new backup remains confirmed"
            )

    def start(self, store):
        if self._task is None:
            self._task = asyncio.create_task(self._loop(store), name="mongodb-backup")
            self._check = asyncio.create_task(
                StorageCheck(self).run(store), name="storage-check"
            )
        return self._task

    async def _load_progress(self):
        """Continue from what the previous run saved."""
        observed = self._latest_backup
        pending = await asyncio.to_thread(
            self.backend.db.backups.find_one, {"status": "pending"}
        )
        latest = await asyncio.to_thread(
            self.backend.db.backups.find_one,
            {"status": "confirmed"},
            sort=[("created_at", -1)],
        )
        if self._last_error == _HISTORY_UNAVAILABLE:
            self._last_error = None
        # Startup reads must not overwrite publication progress made meanwhile.
        if self._latest_backup is observed:
            for row in (latest, pending):
                if row:
                    self._observe_backup(row)

    async def _loop(self, store):
        """Look for changes in memory; an idle drive sends nothing."""
        with suppress(DatabaseUnavailable, PyMongoError):
            await self._load_progress()
        delay = FIRST_LOOK_SECONDS
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
                return
            except TimeoutError:
                pass
            delay = LOOK_INTERVAL_SECONDS
            if time.monotonic() < self._retry_at:
                continue
            try:
                if not await asyncio.to_thread(self._due, store):
                    continue
                await self.snapshot_now(store, scheduled=True)
                self._failures, self._retry_at = 0, 0.0
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._failures += 1
                self._last_error = failure_reason(error)
                pause = max(
                    retry_seconds(self._failures), getattr(error, "retry_after", 0) or 0
                )
                self._retry_at = time.monotonic() + pause
                logger.warning(
                    "Drive backup failed (%s); retrying in %s seconds",
                    type(error).__name__,
                    math.ceil(pause),
                )

    def request_stop(self):
        """End long work within about a second; ``stop`` then waits for it."""
        self._stop.set()

    async def stop(self, store):
        self.request_stop()
        for task in (self._check, self.running):
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self._check = self.running = None
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

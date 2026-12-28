"""Application lifecycle orchestration and graceful shutdown."""

from __future__ import annotations

import asyncio
import fcntl
import logging
import shutil
import time
from collections.abc import Callable
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from pymongo.errors import PyMongoError

from tgdrive import __version__
from tgdrive.core import encryption, sizing
from tgdrive.core.concurrency import (
    ResizableSemaphore,
    drain_task,
    journalled,
    owned_worker,
)
from tgdrive.core.config import Settings
from tgdrive.core.container_storage import temporary_storage
from tgdrive.media.media_reader import MediaReadCache, set_media_cache_for
from tgdrive.observability.event_watch import EventWatch
from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.observability.owner_logs import OwnerLogs
from tgdrive.observability.server_timings import measure_round_trip, warn_about_distance
from tgdrive.recovery.backup import RecoveryConflict
from tgdrive.recovery.mongo_backup import MongoProtection
from tgdrive.recovery.schedule import QUIET_START_SECONDS
from tgdrive.recovery.stopping import stoppable
from tgdrive.settings.bot_settings import get_bot_settings
from tgdrive.storage.mongo import DatabaseUnavailable, OwnershipBusy, OwnershipHeld
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.telegram.bot_mode import BotMode
from tgdrive.telegram.channel_check import check_storage_channel, probe_channel
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.telegram.clients import build_bot_mode_client, build_client_pool
from tgdrive.telegram.main_bot import MainBot
from tgdrive.telegram.stored_messages import StoredMessageCheck
from tgdrive.transfers.background import BackgroundAdmission
from tgdrive.transfers.bandwidth import FileBandwidth
from tgdrive.transfers.manager import TransferManager, restore_telegram_cooldowns
from tgdrive.transfers.remote import RemoteClient, RemoteTimeouts
from tgdrive.transfers.staging import INCOMING_DIRECTORY
from tgdrive.transfers.tasks import TransferRegistry

if TYPE_CHECKING:
    from tgdrive.core.governor import Governor
    from tgdrive.media.preloading import PreloadManager
    from tgdrive.observability.traffic import TrafficCounters
    from tgdrive.replication.replica import ChannelReplica, StartupRecoveryEvidence
    from tgdrive.replication.replica_activation import ActivationError
    from tgdrive.transfers.uploads import ResumableUploads

logger = logging.getLogger(__name__)
_worker = owned_worker

OWNERSHIP_WAIT_SECONDS = 65.0
# MongoDB ends a change that a killed process left open after one minute, and it
# looks for such changes every 30 seconds.
OWNERSHIP_BUSY_SECONDS = 110.0
OWNERSHIP_RETRY_INTERVAL = 2.0
# After this, the drive opens and Telegram keeps connecting in the background.
TELEGRAM_START_SECONDS = 10.0
# Media readers have already ended; do not hold up the next instance for others.
POOL_DRAIN_SECONDS = 5.0

DriveMode = Literal[
    "ready",
    "recovery_required",
    "channel_recovery_paused",
    "restart_required",
]

RESTART_REQUIRED_DETAIL = (
    "Database restore has paused this installation. Restart TGDrive "
    "through Docker or Coolify before making further changes."
)
RECOVERY_REQUIRED_DETAIL = (
    "This installation needs recovery before changes are allowed. "
    "Preserve its local data and recover the latest Telegram checkpoint."
)
CHANNEL_RECOVERY_PAUSED_DETAIL = (
    "Channel recovery has paused file changes. Open Backups."
)


@dataclass(frozen=True)
class DriveAdmission:
    """Single source of truth for drive mode and catalog admission."""

    mode: DriveMode
    catalog_available: bool = True

    @property
    def pauses_admission(self) -> bool:
        return self.mode != "ready"

    @property
    def recovery_only(self) -> bool:
        return self.mode == "recovery_required" and not self.catalog_available

    @property
    def blocks_media_and_shares(self) -> bool:
        return self.mode == "recovery_required" and self.catalog_available

    def check_upload_allowed(self) -> None:
        if self.mode == "restart_required":
            from tgdrive.settings.managed_settings import SettingsProblem

            raise SettingsProblem(
                RESTART_REQUIRED_DETAIL,
                code="DATABASE_RESTORE_RESTART_REQUIRED",
                status=409,
            )
        if self.mode == "recovery_required":
            raise RecoveryConflict(RECOVERY_REQUIRED_DETAIL)
        if self.mode == "channel_recovery_paused":
            from tgdrive.settings.managed_settings import SettingsProblem

            raise SettingsProblem(
                "Finish or disable channel recovery before uploading.", status=409
            )


def drive_admission(runtime: object, *, check_replica: bool = True) -> DriveAdmission:
    """Resolve one DriveAdmission snapshot from Runtime or a test runtime double."""
    restart_required = bool(getattr(runtime, "archive_restore_restart_required", False))
    recovery_only = bool(getattr(runtime, "recovery_only", False))
    backup = getattr(runtime, "backup", None)
    backup_recovery_required = bool(getattr(backup, "recovery_required", False))
    if restart_required:
        mode: DriveMode = "restart_required"
    elif recovery_only or backup_recovery_required:
        mode = "recovery_required"
    elif check_replica and bool(
        (replica := getattr(runtime, "replica", None)) is not None and replica.blocked
    ):
        mode = "channel_recovery_paused"
    else:
        mode = "ready"
    catalog_available = (
        getattr(runtime, "store", None) is not None and not recovery_only
    )
    return DriveAdmission(mode=mode, catalog_available=catalog_available)


def admission_status(runtime) -> str:
    try:
        if drive_admission(runtime).pauses_admission:
            return "recovery"
        check_owner = getattr(getattr(runtime, "mongo", None), "check_owner", None)
        if check_owner is not None:
            check_owner()
    except DatabaseUnavailable, PyMongoError:
        return "not ready"
    return "ok"


class Runtime:
    preloads: PreloadManager
    media_cache: MediaReadCache
    replica: ChannelReplica
    governor: Governor
    traffic: TrafficCounters | None = None
    chunk_receivers: ResizableSemaphore | None = None

    def __init__(
        self,
        settings: Settings,
        *,
        pool: ClientPool | None = None,
    ) -> None:
        self.settings = settings
        from tgdrive.storage.mongo import for_settings

        # The one place that sets the key for this process.
        encryption.configure(settings.encryption_key)
        self.mongo = for_settings(settings)
        self.pool = pool or build_client_pool(settings)
        self.bandwidth = FileBandwidth()
        self.pool.bandwidth = self.bandwidth
        self.background = BackgroundAdmission()
        self.pool.background = self.background
        self.pool.channel_probe = lambda client: probe_channel(
            client, channel=self.settings.storage_channel
        )
        cache_dir = getattr(self.pool, "media_cache_dir", None)
        if cache_dir is None:
            cache_dir = settings.resolved_data_dir / "media-cache"
        self.media_cache = MediaReadCache(
            cache_dir,
            storage_settings=settings,
            remaining_staging_bytes=self._remaining_staging_bytes,
        )
        set_media_cache_for(self.pool, self.media_cache)
        self.backup = MongoProtection(
            settings,
            self.pool,
            self.mongo,
            remaining_staging_bytes=self._remaining_staging_bytes,
            verify_channel=self._verify_storage_channel,
        )
        self.remote = RemoteClient(
            bandwidth=self.bandwidth,
            download_concurrency=sizing.transfer_slots(settings),
            max_bytes=settings.upload_limit,
            min_free_bytes=settings.min_free_bytes,
            storage_settings=settings,
            max_redirects=settings.remote_max_redirects,
            allow_private=settings.allow_private_remote_urls,
            timeouts=RemoteTimeouts(
                connect=settings.remote_connect_timeout,
                read=settings.remote_read_timeout,
            ),
        )
        self.owner_logs = OwnerLogs(settings.resolved_data_dir)
        self.events = EventWatch(self)
        self._started_at = time.time()
        self.registry = TransferRegistry(
            ttl_seconds=settings.transfer_ttl_seconds, owner_logs=self.owner_logs
        )
        self.store: MongoStore | None = None
        self.transfers: TransferManager | None = None
        self.bot_mode: BotMode | None = None
        self.telegram_ready = False
        self.main_bot = MainBot(self, self._create_bot_mode)
        self.ready = False
        self.database_round_trip: float | None = None
        # An update of the container deletes the data directory.
        self.temporary_data = False
        self.recovery_only = False
        self.archive_restore_restart_required = False
        self._activation_unavailable: ActivationError | None = None
        self._owner_lock = None
        self._mongo_acquired = False
        self._loop: asyncio.AbstractEventLoop | None = None
        # The launcher sets this to stop the process, so the container restarts.
        self.stop_process: Callable[[], None] | None = None
        self._connecting: asyncio.Task[bool] | None = None
        self._reconnector: asyncio.Task[None] | None = None
        self._backup_search: asyncio.Task[None] | None = None
        self._channel_check_lock = asyncio.Lock()
        self._channel_verified_until = 0.0
        self._stored_messages = StoredMessageCheck()
        self.storage_channel_error: str | None = None
        self.backup_discovery_unconfirmed = False

    def remaining_staging_bytes(self) -> int:
        from tgdrive.transfers.staging import remaining_staging

        return remaining_staging(self.transfers) if self.transfers else 0

    def _remaining_staging_bytes(self) -> int:
        return self.remaining_staging_bytes()

    async def start(self) -> None:
        if self.ready:
            return
        starting_task = asyncio.current_task()
        began = time.monotonic()
        self._started_at = time.time()
        logger.info(sizing.describe())
        self._prepare_runtime_directories()
        self.temporary_data = temporary_storage(self.settings.resolved_data_dir)
        if self.temporary_data:
            logger.warning(
                "DATA_DIR is not on a mounted volume. The next update deletes "
                "unfinished uploads, the media cache, Owner Logs and Telegram "
                "session files. Mount a volume at the data directory."
            )
        try:
            await self._lock_data_directory()
            # Unfinished one-shot uploads of a process that was killed. No job
            # knows them, and their clients have to send them again.
            incoming = self.settings.resolved_cache_dir / INCOMING_DIRECTORY
            await _worker(shutil.rmtree, incoming, True)
            self.owner_logs.start()
            if self.temporary_data:
                self.owner_logs.record_system(SystemOperation.DATA_DIRECTORY, "Warning")
            from tgdrive.replication.replica import ChannelReplica

            # Database configuration, connectivity and ownership are startup
            # requirements, including when recovery metadata is available.
            logger.info("Checking MongoDB connectivity")
            await _worker(self.mongo.ping)
            logger.info("Acquiring MongoDB drive ownership")

            def acquire():
                self.mongo.acquire()
                self._mongo_acquired = True
                self._remember_owner()

            asked = time.monotonic()
            limit = OWNERSHIP_WAIT_SECONDS
            waiting = False
            while True:
                try:
                    await _worker(acquire)
                    break
                except OwnershipHeld as error:
                    if isinstance(error, OwnershipBusy):
                        limit = max(limit, OWNERSHIP_BUSY_SECONDS)
                    remaining = asked + limit - time.monotonic()
                    if remaining <= 0:
                        raise
                    if not waiting:
                        if ended := self._ended_owner():
                            await _worker(self.mongo.shorten_lease, ended)
                        logger.info(
                            "MongoDB drive ownership is held by another instance; "
                            "waiting up to %.0fs for handoff",
                            limit,
                        )
                        waiting = True
                    await asyncio.sleep(min(OWNERSHIP_RETRY_INTERVAL, remaining))
            self._watch_ownership()
            logger.info("Checking MongoDB transaction support and write permissions")
            await _worker(self.mongo.transaction, self.mongo.fence)
            self.database_round_trip = await _worker(measure_round_trip, self.mongo)
            warn_about_distance(self.database_round_trip)

            self.replica = ChannelReplica(self.settings, self)
            if not await self._open_catalog():
                self.owner_logs.record_system(SystemOperation.APP_RECOVERY, "Failed")
                return
            assert self.store is not None
            self.recovery_only = False
            self.backup.replica = self.replica

            await _worker(self.replica.complete_activation)
            try:
                await _worker(self.replica.key)
            except Exception as error:
                if starting_task is not None and starting_task.cancelling():
                    raise
                await _worker(self.replica._record_failure, error)
                logger.warning(
                    "Recovery key persistence needs attention: %s", type(error).__name__
                )
            self.registry = await _worker(
                TransferRegistry,
                ttl_seconds=self.settings.transfer_ttl_seconds,
                mongo=self.mongo.db.jobs,
                mongo_backend=self.mongo,
                owner_logs=self.owner_logs,
            )
            await self.registry.fail_interrupted_jobs()
            from tgdrive.settings.performance_preferences import (
                get_performance_settings,
            )

            await get_performance_settings(self.settings, self).initialize()
            check_binding = getattr(self.backup, "check_local_binding", None)
            if check_binding is not None:
                try:
                    await _worker(check_binding, self.store)
                except RecoveryConflict:
                    if starting_task is not None and starting_task.cancelling():
                        raise
                    logger.warning(
                        "Storage-channel configuration conflicts with local state"
                    )
            await restore_telegram_cooldowns(self.pool, self.registry.list())
            lineage_ready = await self._connect_storage_briefly()

            async def ensure_backup(required_revision: int) -> int:
                await self._verify_storage_channel()
                return await self.backup.ensure_revision(self.store, required_revision)

            async def ensure_lineage() -> None:
                await self.backup.verify_lineage(self.store)

            async def ensure_catalog() -> None:
                await self.backup.verify_catalog(self.store)

            self.transfers = TransferManager(
                settings=self.settings,
                pool=self.pool,
                store=self.store,
                remote=self.remote,
                registry=self.registry,
                ensure_backup=ensure_backup,
                ensure_lineage=ensure_lineage,
                ensure_catalog=ensure_catalog,
                ensure_channel=self._verify_storage_channel,
                check_upload_allowed=self._check_upload_allowed,
            )
            from tgdrive.core.governor import Governor
            from tgdrive.transfers.uploads import ResumableUploads

            manager = self.transfers

            def restore_uploads():
                manager.uploads = ResumableUploads(self.settings, manager)

            await _worker(restore_uploads)
            await manager.settle_interrupted_uploads()
            await manager.settle_interrupted_workspace_jobs()
            self.governor = Governor(self.settings, self)
            await self.governor.tick()
            if await _worker(lambda: self.replica.blocked):
                lineage_ready = False
            elif not lineage_ready:
                await self.transfers.continue_deletions()
            if lineage_ready:
                try:
                    await self._continue_transfers(self.transfers)
                except Exception:
                    if starting_task is not None and starting_task.cancelling():
                        raise
                    lineage_ready = False
                    logger.warning(
                        "Durable transfers are waiting for verified protection; "
                        "owner metadata and backup controls remain available"
                    )
            self.telegram_ready = lineage_ready
            self.main_bot.detach()
            if lineage_ready:
                self.main_bot.prepare()
            self.backup.start(self.store)
            self.replica.start(after=QUIET_START_SECONDS)
            self.ready = True
            self.governor.start()
            # The Main Bot never holds up the drive. Imports begin once it runs.
            self.retry_connections()
            logger.info("TGDrive runtime is ready")
            self._log_start(time.monotonic() - began)
            self.events.start()
        except BaseException as error:
            if isinstance(error, DatabaseUnavailable):
                logger.error(
                    "TGDrive startup rejected: %s Correct the MongoDB configuration "
                    "or database access, then restart the deployment.",
                    error,
                )
            elif not isinstance(error, asyncio.CancelledError):
                logger.exception("TGDrive startup failed")
            if self._owner_lock is not None and isinstance(error, Exception):
                # The container tries again and again, so one event a day counts them.
                self.owner_logs.record_system(
                    SystemOperation.APP_START,
                    "Failed",
                    details={"version": __version__, "error": type(error).__name__},
                    group=f"start-{int(time.time() // 86400)}",
                )
            try:
                await self._cleanup_failed_start()
            except asyncio.CancelledError:
                pass
            except BaseException:
                logger.exception("Cleanup after failed startup failed")
            raise

    async def _open_catalog(self) -> bool:
        """Open the owned catalog, or retain the existing recovery-only path."""
        from tgdrive.core.errors import CorruptStoreError
        from tgdrive.recovery.backup import BackupError
        from tgdrive.replication.replica_activation import (
            ActivationError,
            apply_activation,
        )
        from tgdrive.storage.mongo import database_is_empty, initialize_if_empty

        try:
            recovery_evidence = await _worker(self.replica.startup_recovery_evidence)
            if activation_error := getattr(self, "_activation_unavailable", None):
                raise activation_error
            # A stop during startup ends this between two batches of rows.
            await stoppable(_worker(apply_activation, self.settings, self.mongo))
            from tgdrive.storage.upgrade import upgrade

            # A 2.0-2.2 drive is upgraded in place; its files stay where they are.
            await _worker(upgrade, self.mongo, self.settings)
            created = False
            if await _worker(database_is_empty, self.mongo):
                if await self._offer_backup_restore(recovery_evidence):
                    return False
                await _worker(self.replica.clear_startup_discovery_failure)
                created = await _worker(initialize_if_empty, self.settings, self.mongo)
            logger.info(
                "Created a new MongoDB drive from deployment configuration"
                if created
                else "Opening the existing MongoDB drive"
            )

            @journalled
            async def restore_store():
                self.store = await self.backup.restore()

            await restore_store()
            await _worker(
                encryption.check_drive_key, self.mongo, self.settings.encryption_key
            )
        except (
            ActivationError,
            BackupError,
            CorruptStoreError,
            ValueError,
        ) as error:
            if (task := asyncio.current_task()) is not None and task.cancelling():
                raise
            self.recovery_only = True
            await _worker(self.replica._record_failure, error)
            if getattr(error, "code", None) != "ACTIVATION_RESOURCE_LIMIT":
                await _worker(
                    self.replica.report,
                    "error",
                    "The MongoDB catalog is unavailable or requires explicit "
                    "recovery. Existing data has been preserved; normal file "
                    "operations are stopped.",
                )
            self.replica.start()
            logger.warning(
                "Catalog unavailable: %s Owner web recovery is available; "
                "file writers are stopped",
                error,
            )
            return False
        return True

    def _log_start(self, seconds: float) -> None:
        self.owner_logs.record_system(
            SystemOperation.APP_START,
            "Completed",
            details={"version": __version__, "seconds": seconds},
        )
        values = (getattr(self.governor, "state", None) or {}).get("values") or {}
        self.owner_logs.record_system(
            SystemOperation.AUTOMATIC_TUNING,
            "Completed" if values else "Warning",
            details={
                "uploads": values.get("telegram_uploads_per_bot"),
                "downloads": values.get("remote_download_concurrency"),
                "disk_cache": values.get("cache_disk_bytes"),
                "memory_cache": values.get("cache_memory_bytes"),
                "staging": values.get("staging_budget_bytes"),
            },
        )

    async def _continue_transfers(self, transfers: TransferManager) -> None:
        await transfers.recover()
        waiting = sum(
            not row.terminal
            and row.workspace_parent_id is None
            and row.created_at < self._started_at
            for row in transfers.registry.list()
        )
        if waiting:
            self.owner_logs.record_system(
                SystemOperation.WORK_CONTINUED, "Completed", details={"count": waiting}
            )
        # Only now: the storage channel is verified and belongs to this catalog.
        transfers.start_maintenance()

    def _check_upload_allowed(self) -> None:
        drive_admission(self).check_upload_allowed()
        self.backup.check_upload_allowed(self.store)

    async def _check_bot_upload_allowed(self) -> None:
        await _worker(self._check_upload_allowed)
        await self._verify_storage_channel()

    async def _lock_data_directory(self) -> None:
        """Own DATA_DIR, giving a stopping instance time to finish with it."""
        lock = self._owner_lock = (
            self.settings.resolved_data_dir / ".instance.lock"
        ).open("a+")
        deadline = time.monotonic() + OWNERSHIP_WAIT_SECONDS
        waiting = False
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError as exc:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    lock.close()
                    self._owner_lock = None
                    raise RuntimeError(
                        "Another TGDrive instance owns this data directory"
                    ) from exc
                if not waiting:
                    logger.info(
                        "Another instance is using the data directory; "
                        "waiting up to %.0fs for it to stop",
                        OWNERSHIP_WAIT_SECONDS,
                    )
                    waiting = True
            await asyncio.sleep(min(OWNERSHIP_RETRY_INTERVAL, remaining))

    def _ended_owner(self) -> str | None:
        """The database owner that used this DATA_DIR before.

        The lock on the same file is ours now, so that process has ended.
        """
        if self._owner_lock is None:
            return None
        self._owner_lock.seek(0)
        return self._owner_lock.read(64).strip() or None

    def _remember_owner(self) -> None:
        token = getattr(self.mongo, "token", None)
        if self._owner_lock is None or not isinstance(token, str):
            return
        # Saves only waiting time after a crash, so a full disk does not matter.
        with suppress(OSError):
            self._owner_lock.truncate(0)
            self._owner_lock.write(token)
            self._owner_lock.flush()

    def _watch_ownership(self) -> None:
        self._loop = asyncio.get_running_loop()
        cast(Any, self.mongo).on_ownership_lost = self.ownership_lost

    def ownership_lost(self) -> None:
        """Stop after another instance took over the database.

        MongoBackend calls this from any thread. Its writes are already refused,
        and nothing in this process can make them valid again.
        """
        if self.stop_process is None or self._loop is None:
            logger.critical(
                "Another TGDrive instance took over this database. "
                "Changes are stopped until this one restarts."
            )
            return
        logger.critical(
            "Another TGDrive instance took over this database. This one is stopping."
        )
        with suppress(RuntimeError):  # The event loop has already closed.
            self._loop.call_soon_threadsafe(
                partial(
                    self.owner_logs.record_system,
                    SystemOperation.DATABASE_OWNER,
                    "Failed",
                )
            )
            self._loop.call_soon_threadsafe(self.stop_process)

    async def _connect_storage(self) -> bool:
        """Connect the storage accounts and confirm this catalog may change files."""
        try:
            await self.pool.start()
        except Exception as exc:
            logger.warning(
                "Telegram unavailable during startup: %s; metadata stays available",
                type(exc).__name__,
            )
            return False
        try:
            # Clean local copies can still be older than a remote pin.
            # Verify before resuming any Telegram side effects.
            await self._verify_storage_channel()
            await self.backup.backup(self.store)
        except RecoveryConflict:
            logger.warning(
                "Recovery conflict: metadata stays available; "
                "Telegram mutation recovery is paused"
            )
            return False
        except Exception:
            logger.warning(
                "Initial channel verification failed; the saved catalog "
                "remains available and transfer recovery waits for repair"
            )
            return False
        return True

    async def _connect_storage_briefly(self) -> bool:
        """Wait a short time for Telegram; a slow login must not hide the drive."""
        connecting = asyncio.create_task(
            self._connect_storage(), name="telegram-connect"
        )
        try:
            await asyncio.wait({connecting}, timeout=TELEGRAM_START_SECONDS)
        except asyncio.CancelledError:
            connecting.cancel()
            with suppress(asyncio.CancelledError):
                await drain_task(connecting)
            raise
        if connecting.done():
            return connecting.result()
        logger.warning(
            "Telegram is slow to connect; the drive opens now and transfers "
            "start once it answers"
        )
        self._connecting = connecting
        return False

    def _create_bot_mode(self) -> BotMode | None:
        store = self.store
        client = build_bot_mode_client(self.settings)
        if client is None or store is None:
            return None
        client.bind_send_gate(self.pool.pace_send, self.pool.defer_channel)
        binder = getattr(client, "bind_bandwidth", None)
        if callable(binder):
            binder(self.bandwidth)
        return BotMode(
            client=client,
            settings=self.settings,
            store=store,
            folder_settings=get_bot_settings(self.settings, self),
            before_write=self._check_bot_upload_allowed,
            before_delete=lambda: self.backup.verify_lineage(store),
            transfers=self.transfers,
        )

    def retry_connections(self, *, now: bool = False) -> None:
        """Keep trying in the background; ``now`` skips the wait between tries."""
        if not self.ready:
            return
        running = self._reconnector
        if running is not None and not running.done():
            # Storage recovery is never interrupted, only the bot's next try.
            if not now or not self.telegram_ready:
                return
            running.cancel()
        self._reconnector = asyncio.create_task(
            self._reconnect(storage_ready=self.telegram_ready),
            name="telegram-reconnect",
        )

    async def _reconnect(self, *, storage_ready: bool = False) -> None:
        store = self.store
        if store is None:
            return
        if self._connecting is not None:
            # Startup stopped waiting for this; the checks below repeat its steps.
            await self._connecting
            self._connecting = None
        reported = None
        # The bot's first failure is often a short outage, so try once more soon.
        pause = 1 if storage_ready else 30
        while self.ready:
            try:
                if not storage_ready:
                    await self.pool.start()
                    await self._verify_storage_channel()
                    await self.backup.backup(store)
                    if self.transfers is not None:
                        await self._continue_transfers(self.transfers)
                    storage_ready = self.telegram_ready = True
                    logger.info("Telegram connection and catalog lineage verified")
                await self.main_bot.start()
                return
            except Exception as error:
                if storage_ready and type(error) is not reported:
                    reported = type(error)
                    logger.warning(
                        "Main Bot startup failed (%s); retrying automatically",
                        reported.__name__,
                    )
                # Telegram may name a longer wait, such as after many sign-ins.
                await asyncio.sleep(max(pause, getattr(error, "seconds", 0)))
                pause = 30

    async def _verify_storage_channel(self) -> None:
        """Recheck Telegram-side changes before resuming durable mutations."""
        if time.monotonic() < self._channel_verified_until:
            return
        # Pool adapters may implement only the lifecycle protocol (e.g. an
        # externally supplied transport); production Telethon adapters probe.
        status = getattr(self.pool, "status", None)
        if not callable(status):
            return
        async with self._channel_check_lock:
            if time.monotonic() < self._channel_verified_until:
                return
            from tgdrive.settings.managed_settings import SettingsProblem

            check = await check_storage_channel(
                self.pool, self.settings.storage_channel
            )
            if check.problem is not None:
                self.storage_channel_error = check.problem[1]
                raise SettingsProblem(
                    check.problem[1], code=check.problem[0], status=409
                )
            if not check.verified:
                self.storage_channel_error = (
                    "Telegram storage channel could not be verified. Check the "
                    "network, channel membership and bot permissions, then retry."
                    if check.attempted
                    else "No healthy bot could verify the Telegram storage channel. "
                    "Check bot tokens and connectivity, then retry."
                )
                raise ConnectionError(self.storage_channel_error)
            self.storage_channel_error = await self._stored_messages.run(
                self.pool, self.mongo, self.settings.storage_channel
            )
            # Bound Telegram requests for concurrent uploads. Failed checks are
            # never cached, so fixing channel settings takes effect on retry.
            self._channel_verified_until = time.monotonic() + 30

    async def _close_media_resources(self) -> list[BaseException]:
        manager = getattr(self, "preloads", None)
        resource = (
            manager if manager is not None else getattr(self, "media_cache", None)
        )
        if resource is not None:
            try:
                await resource.close()
            except Exception as exc:
                logger.exception("Failed to stop disposable media resources")
                return [exc]
        return []

    def stop_backups(self) -> None:
        """End long backup steps now, while open requests may still finish."""
        for service in (self.backup, getattr(self, "replica", None)):
            if service is not None:
                service.request_stop()

    @journalled
    async def stop(self) -> list[BaseException]:
        self.ready = False
        self.stop_backups()
        failures: list[BaseException] = []
        await self.events.stop()
        if getattr(self, "governor", None) is not None:
            try:
                await self.governor.stop()
            except Exception as exc:
                logger.exception("Failed to stop the resource governor")
                failures.append(exc)
        await self._cancel_background_starts()
        failures.extend(await self._close_media_resources())
        if self.transfers is not None:
            try:
                await self.transfers.close()
            except Exception as exc:
                logger.exception("Failed to stop transfer manager")
                failures.append(exc)
        else:
            try:
                await self.remote.close()
            except Exception as exc:
                logger.exception("Failed to stop the remote transport")
                failures.append(exc)
        if self.bot_mode is not None:
            try:
                await self.bot_mode.stop()
            except Exception as exc:
                logger.exception("Failed to stop the Main Bot")
                failures.append(exc)
        if getattr(self, "replica", None) is not None:
            try:
                await self.replica.close()
            except Exception as exc:
                logger.exception("Failed to stop the channel replica")
                failures.append(exc)
        if self.store is not None:
            try:
                await self.backup.stop(self.store)
            except Exception as exc:
                logger.exception("Final metadata backup failed")
                failures.append(exc)
        closers: list[TransferRegistry | ResumableUploads | BotMode | MongoStore] = [
            self.registry
        ]
        if self.transfers is not None and hasattr(self.transfers, "uploads"):
            closers.append(self.transfers.uploads)
        if self.bot_mode is not None:
            closers.append(self.bot_mode)
        if self.store is not None:
            closers.append(self.store)
        writers_stopped = True
        for resource in closers:
            try:
                resource.close()
            except Exception as exc:
                logger.exception("Failed to close local persistence")
                failures.append(exc)
                writers_stopped = False
        try:
            if writers_stopped:
                # Later writes are refused, so the next instance can open the drive
                # now. Telegram connections and local files close after that.
                await _worker(self._release_mongo)
            stop_failures = await self.pool.stop(drain_timeout=POOL_DRAIN_SECONDS)
            failures.extend(error for _, error in stop_failures)
        except Exception as exc:
            logger.exception("Failed to stop Telegram client pool")
            failures.append(exc)
        finally:
            if self._owner_lock is not None:
                self.owner_logs.record_system(
                    SystemOperation.APP_STOP,
                    "Failed" if failures else "Completed",
                    details={"version": __version__},
                )
            await self._close_owned_logs_and_release()
        if failures:
            logger.error("Shutdown completed with %s error(s)", len(failures))
        else:
            logger.info("TGDrive runtime stopped cleanly")
        return failures

    async def _cancel_background_starts(self) -> None:
        for task in (self._reconnector, self._connecting, self._backup_search):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self._reconnector = self._connecting = self._backup_search = None

    async def _close_owned_logs_and_release(self) -> None:
        try:
            await self.owner_logs.close()
        finally:
            await _worker(self._release_owner_lock)

    def _release_mongo(self) -> None:
        if self._mongo_acquired:
            self.mongo.release()
            self._mongo_acquired = False

    def _release_owner_lock(self) -> None:
        self._release_mongo()
        if self._owner_lock is not None:
            self._owner_lock.close()
            self._owner_lock = None

    @journalled
    async def _cleanup_failed_start(self) -> None:
        self.ready = False
        async with AsyncExitStack() as cleanup:
            cleanup.push_async_callback(self._close_owned_logs_and_release)
            if self.store is not None:
                cleanup.callback(self.store.close)
            cleanup.callback(self.registry.close)
            if self.transfers is not None:
                uploads = getattr(self.transfers, "uploads", None)
                if uploads is not None:
                    cleanup.callback(uploads.close)
            cleanup.push_async_callback(self.pool.stop, drain_timeout=10)
            cleanup.push_async_callback(self.remote.close)
            if getattr(self, "replica", None) is not None:
                cleanup.push_async_callback(self.replica.close)
            if self.bot_mode is not None:
                cleanup.callback(self.bot_mode.close)
                cleanup.push_async_callback(self.bot_mode.stop)
            if self.transfers is not None:
                cleanup.push_async_callback(self.transfers.close)
            cleanup.push_async_callback(self._close_media_resources)
            if getattr(self, "governor", None) is not None:
                cleanup.push_async_callback(self.governor.stop)
            cleanup.push_async_callback(self.events.stop)
            cleanup.push_async_callback(self._cancel_background_starts)

    async def _offer_backup_restore(self, evidence: StartupRecoveryEvidence) -> bool:
        """Keep an empty MongoDB in recovery until discovery confirms a clean setup."""
        replica = self.replica
        self.backup_discovery_unconfirmed = False
        if evidence.pending_recovery:
            found = True
        else:
            try:
                found = await self._find_backup(evidence)
            except Exception as error:
                if (task := asyncio.current_task()) is not None and task.cancelling():
                    raise
                logger.warning("The Telegram backup check was inconclusive")
                await _worker(replica._record_failure, error, startup_discovery=True)
                self.backup_discovery_unconfirmed = True
                self._backup_search = asyncio.create_task(
                    self._repeat_backup_search(evidence), name="backup-search"
                )
                found = True
        if found:
            self.recovery_only = True
            replica.start()
        return found

    async def _find_backup(self, evidence: StartupRecoveryEvidence) -> bool:
        from tgdrive.settings.managed_settings import SettingsProblem

        found = await self.replica.discover_backup()
        if not found and evidence.existing_drive:
            raise SettingsProblem(
                "Saved Channel Backup state refers to an existing drive, "
                "but the storage channel has no pinned backup.",
                code="REPLICA_CHECKPOINT_MISSING",
                status=409,
            )
        return found

    async def _repeat_backup_search(self, evidence: StartupRecoveryEvidence) -> None:
        """Look again after a Telegram pause or an outage, without a restart."""
        from tgdrive.settings.managed_settings import SettingsProblem

        replica = self.replica
        while (pause := await _worker(replica.backup_search_pause)) is not None:
            await asyncio.sleep(pause)
            async with replica._operation:
                # The owner may have opened a saved backup in the meantime.
                if await _worker(replica.backup_search_pause) is None:
                    return
                try:
                    if await self._find_backup(evidence):
                        self.backup_discovery_unconfirmed = False
                        return
                    # Opening a new drive is a decision of a complete startup.
                    raise SettingsProblem(
                        "The storage channel has no backup. Restart TGDrive to "
                        "start with a new, empty drive.",
                        code="REPLICA_NO_BACKUP",
                        status=409,
                    )
                except Exception as error:
                    await _worker(
                        replica._record_failure, error, startup_discovery=True
                    )

    def _prepare_runtime_directories(self) -> None:
        cache_dir = self.settings.resolved_cache_dir
        data_dir = self.settings.resolved_data_dir
        self._validate_runtime_path(cache_dir, "CACHE_DIR")
        self._validate_runtime_path(data_dir, "DATA_DIR")
        if cache_dir.is_relative_to(data_dir) or data_dir.is_relative_to(cache_dir):
            raise ValueError("CACHE_DIR and DATA_DIR must not overlap")
        cleanup_paths = [cache_dir / name for name in ("uploads", "remote", "torrents")]
        for cleanup_path in cleanup_paths:
            resolved = cleanup_path.resolve()
            if resolved == cache_dir or not resolved.is_relative_to(cache_dir):
                raise ValueError("CACHE_DIR cleanup paths must stay inside CACHE_DIR")
        data_dir.mkdir(parents=True, exist_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)
        # Preserve staging until the transfer journals can settle interrupted work.

    @staticmethod
    def _validate_runtime_path(path: Path, name: str) -> None:
        if path == Path(path.anchor) or path == Path.home().resolve():
            raise ValueError(
                f"{name} cannot be a filesystem root or the home directory"
            )

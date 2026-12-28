"""Supervised browser, URL, torrent, and Telegram transfer pipelines."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import math
import os
import secrets
import threading
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import nullcontext, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeGuard
from weakref import WeakValueDictionary

import aiofiles
from fastapi import UploadFile

from tgdrive.core import sizing
from tgdrive.core.concurrency import (
    ResizableSemaphore,
    await_owned,
    journalled,
    owned_worker,
)
from tgdrive.core.config import Settings
from tgdrive.core.errors import (
    DriveError,
    NotDirectoryError,
    NotFoundError,
    TrashedItemError,
    ValidationError,
)
from tgdrive.core.security import safe_name
from tgdrive.media.media_scheduler import media_priority
from tgdrive.recovery.backup import BackupError
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.store import folder_upload_at_destination
from tgdrive.telegram.client_pool import ClientPool, current_upload_limit
from tgdrive.transfers.recovery import TransferRecovery
from tgdrive.transfers.remote import RemoteClient, RemoteFileInfo, RemoteTooLarge
from tgdrive.transfers.staging import (
    check_staging,
    check_staging_capacity,
    pending_staging_claim,
    staging_usage,
)
from tgdrive.transfers.tasks import (
    TransferRecord,
    TransferRegistry,
    TransferStatus,
    upload_effects,
)

if TYPE_CHECKING:
    from tgdrive.transfers.link_imports import LinkKind
    from tgdrive.transfers.maintenance import TransferMaintenance
    from tgdrive.transfers.uploads import ResumableUploads

logger = logging.getLogger(__name__)
_worker = owned_worker
_CHUNK_SIZE = 1024 * 1024
# The whole file is reserved before it arrives, so free space is sampled.
_STAGING_CHECK_BYTES = 8 * _CHUNK_SIZE
_UPLOAD_CLEANUP_TIMEOUT = 1.0
_MEDIA_ATTRIBUTES = (
    "document",
    "video",
    "audio",
    "photo",
    "sticker",
    "animation",
    "voice",
    "video_note",
)


class TransferError(RuntimeError):
    pass


class PartialDeletionError(TransferError):
    """A deletion batch accepted a prefix before it could start the next item."""

    def __init__(self, accepted: list[TransferRecord], message: str):
        super().__init__(message)
        self.accepted = accepted


class TransferTooLarge(TransferError):
    pass


class TransferEmptyFile(TransferError):
    pass


class TransferCancelled(TransferError):
    pass


class DeletionStopped(Exception):
    """TGDrive is stopping while a large folder is being removed."""


class BackupPending(ValueError):
    """A catalogued upload must finish protection instead of deleting its media."""

    code = "BACKUP_PENDING"


def _media_from_message(message: Any) -> Any | None:
    for attribute in _MEDIA_ATTRIBUTES:
        media = getattr(message, attribute, None)
        if media is not None:
            return media
    return None


async def restore_telegram_cooldowns(
    pool: ClientPool, records: Iterable[TransferRecord]
) -> None:
    """Load every future provider wait before startup checkpoint publication."""
    now = time.time()
    account_deadlines: dict[str, float] = {}
    channel_deadline = 0.0

    def future(value: Any) -> TypeGuard[int | float]:
        return (
            (type(value) is int or type(value) is float)
            and math.isfinite(value)
            and value > now
        )

    for record in records:
        context = record.context
        deadline = context.get("channel_retry_at")
        if future(deadline):
            channel_deadline = max(channel_deadline, deadline)
        plan = context.get("multipart_plan")
        candidates = upload_effects(plan) if isinstance(plan, dict) else [context]
        if not isinstance(candidates, list):
            continue
        for part in candidates:
            if not isinstance(part, dict):
                continue
            sender, deadline = part.get("sender"), part.get("retry_at")
            if isinstance(sender, str) and sender and future(deadline):
                account_deadlines[sender] = max(
                    account_deadlines.get(sender, 0),
                    deadline,
                )
    if channel_deadline:
        await pool.defer_channel(channel_deadline)
    for sender, deadline in account_deadlines.items():
        await pool.defer_client(sender, deadline)


class TransferManager:
    """Coordinate staging, Telegram work, and protection of catalogued uploads.

    The registry owns durable job state and supervised tasks. This manager keeps
    those records aligned with staged bytes, destination identities, and backups.
    """

    uploads: ResumableUploads

    def __init__(
        self,
        *,
        settings: Settings,
        pool: ClientPool,
        store: MongoStore,
        remote: RemoteClient,
        registry: TransferRegistry,
        ensure_backup: Callable[[int], Awaitable[int]] | None = None,
        ensure_lineage: Callable[[], Awaitable[None]] | None = None,
        ensure_catalog: Callable[[], Awaitable[None]] | None = None,
        ensure_channel: Callable[[], Awaitable[None]] | None = None,
        check_upload_allowed: Callable[[], None] | None = None,
    ) -> None:
        self.settings = settings
        self.pool = pool
        self.store = store
        self.remote = remote
        self.registry = registry
        self.registry.demo_mode = bool(getattr(settings, "demo_mode", False))
        self._ensure_backup = ensure_backup
        self._ensure_lineage = ensure_lineage
        self._ensure_catalog = ensure_catalog
        self._ensure_channel = ensure_channel
        self._check_upload_allowed = check_upload_allowed
        self.cache_dir = settings.resolved_cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        slots = sizing.transfer_slots(settings)
        self._semaphore = ResizableSemaphore(slots)
        self._torrent_slots = ResizableSemaphore(slots)
        self._archive_slots = ResizableSemaphore(sizing.archive_slots(settings))
        self._hash_slots = ResizableSemaphore(sizing.current().checksums)
        self._large_deletion = asyncio.Lock()
        self._pending_staging: dict[str, int] = {}
        # When remaining_staging must measure again, and what it last measured.
        self._staging_reading: tuple[float, int] | None = None
        self._bot_receipt_locks: WeakValueDictionary[str, asyncio.Lock] = (
            WeakValueDictionary()
        )
        self._archive_cleanup_pending: set[str] = set()
        self._torrent_cleanup_pending: set[str] = set()
        self._settled_startup_uploads = False
        # Keeps previews that a saved file had to go without, to send them later.
        self.keep_previews: (
            Callable[[str, dict[str, bytes]], Awaitable[None]] | None
        ) = None
        self._workspace_cleanup_lock = asyncio.Lock()
        self._maintenance: TransferMaintenance | None = None
        self._recovery = TransferRecovery(self.registry, self)
        # Startup settlement can now also ask the catalog what was saved.
        self.registry._recovery = self._recovery
        self.registry.resume_cleanup = self._resume
        self.registry.folder_name = getattr(store, "recent_folder_name", None)

    def background_slot(self):
        background = getattr(self.pool, "background", None)
        return background.slot() if background is not None else nullcontext()

    async def _check_capacity(self, directory, required_bytes=0):
        remaining = staging_usage(self)[1]
        await _worker(
            check_staging_capacity,
            self.settings,
            directory,
            required_bytes,
            outstanding_bytes=remaining,
        )

    async def _resolve_upload_destination(
        self, record: TransferRecord, path: str
    ) -> str:
        binding = await _worker(
            self.store.upload_destination,
            path,
            directory_id=record.context.get("destination_id"),
        )
        if (
            record.context.get("destination_id") != binding["id"]
            or record.context.get("destination") != binding["path"]
        ):
            record.context.update(
                destination_id=binding["id"], destination=binding["path"]
            )
            await self.registry.persist(record)
        return binding["path"]

    async def _check_destination_or_cancel(
        self, record: TransferRecord, path: str
    ) -> str:
        try:
            return await self._resolve_upload_destination(record, path)
        except NotFoundError, NotDirectoryError, TrashedItemError, ValidationError:
            record.context["cancel_requested"] = True
            record.cancel_event.set()
            await self.registry.persist(record)
            return path

    async def _unfinished_under(
        self, path: str, *, exclude: str
    ) -> list[TransferRecord]:
        """Transfers that still write into a folder or anything below it."""
        records = [
            record
            for record in self.registry.list()
            if record.id != exclude
            and record.status
            not in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}
            and not (
                record.status is TransferStatus.ERROR
                and record.ordinary_upload
                and record.requires_new_upload
            )
        ]
        identities = {
            identity
            for record in records
            if (identity := record.context.get("destination_id")) is not None
        }
        paths: dict[str, str] = {}
        if identities:
            # Without a current path, the saved one below still applies.
            with suppress(DriveError):
                paths = await asyncio.to_thread(self.store.resolve_ids, identities)
        prefix = path.rstrip("/")
        result = []
        for record in records:
            destination = paths.get(record.context.get("destination_id") or "")
            if destination is None:
                destination = record.context.get("destination", "")
            if destination == prefix or destination.startswith(prefix + "/"):
                result.append(record)
        return result

    async def receive_browser_upload(
        self,
        upload: UploadFile,
        destination: str,
        *,
        is_disconnected: Callable[[], Awaitable[bool]] | None = None,
        on_created: Callable[[TransferRecord], Awaitable[None] | None] | None = None,
    ) -> TransferRecord:
        """Save an incoming multipart stream, then supervise Telegram upload."""

        try:
            binding = await _worker(self.store.upload_destination, destination)
            destination = binding["path"]
            declared_size = getattr(upload, "size", None)
            admission_limit = await current_upload_limit(self.settings, self.pool)
            if self._check_upload_allowed is not None:
                await _worker(self._check_upload_allowed)
            binding = await _worker(
                self.store.upload_destination, destination, directory_id=binding["id"]
            )
            destination = binding["path"]
        except BaseException:
            await upload.close()
            raise
        if isinstance(declared_size, int) and declared_size > admission_limit:
            await upload.close()
            raise TransferTooLarge(
                f"file exceeds the {admission_limit}-byte upload limit"
            )
        if declared_size == 0:
            await upload.close()
            raise TransferEmptyFile("Empty files cannot be uploaded to Telegram")
        # The one-shot route receives the file in staging already; see staged_form.
        move_to = getattr(getattr(upload, "file", None), "move_to", None)
        arrived = declared_size if move_to is not None and declared_size else 0
        try:
            check_staging(
                self.settings, self, declared_size or admission_limit, written=arrived
            )
        except BaseException:
            await upload.close()
            raise
        transfer_id = secrets.token_urlsafe(18)
        upload_dir = self.cache_dir / "uploads"
        local_path = upload_dir / f"{transfer_id}.upload"
        file_name = safe_name(upload.filename)
        context = dict(
            kind="receiving",
            name=file_name,
            staging_size=declared_size or admission_limit,
            staging_written=arrived,
            local_path=str(local_path),
            destination=destination,
            destination_id=binding["id"],
        )

        async def settle_request_cancellation(record: TransferRecord) -> None:
            if record.cancel_event.is_set() or (
                is_disconnected is not None and await is_disconnected()
            ):
                await self.registry.cancel(record.id)
            else:
                await self.registry.fail_interrupted_upload(record.id)

        self._pending_staging[transfer_id] = declared_size or admission_limit
        try:
            record = await self.registry.create(
                "saving",
                total=declared_size if isinstance(declared_size, int) else 0,
                transfer_id=transfer_id,
                context=context,
            )
        except BaseException as exc:
            try:
                record = self.registry.get(transfer_id)
            except KeyError:
                pass
            else:
                if isinstance(exc, asyncio.CancelledError):
                    await settle_request_cancellation(record)
                else:
                    await self.registry.cancel(record.id)
            await upload.close()
            raise
        finally:
            self._pending_staging.pop(transfer_id, None)
        written = 0
        digest = hashlib.sha256()
        try:
            await self.registry.update(
                record.id, status=TransferStatus.RUNNING, save=False
            )
            if on_created is not None:
                created = on_created(record)
                if inspect.isawaitable(created):
                    await created
            if record.cancel_event.is_set():
                raise TransferCancelled("Transfer cancelled")
            upload_dir.mkdir(parents=True, exist_ok=True)
            await self._check_capacity(upload_dir)
            if move_to is not None:
                await asyncio.to_thread(move_to, local_path)
            # The client is sending already. Waiting behind whole Telegram uploads
            # here would only make it give up.
            async with (
                self._semaphore,
                aiofiles.open(local_path, "xb" if move_to is None else "r+b") as output,
            ):
                while True:
                    if record.cancel_event.is_set():
                        raise TransferCancelled("Transfer cancelled")
                    chunk = await upload.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > admission_limit:
                        raise TransferTooLarge(
                            f"file exceeds the {admission_limit}-byte upload limit"
                        )
                    if (written - len(chunk)) % _STAGING_CHECK_BYTES < _CHUNK_SIZE:
                        check_staging(
                            self.settings,
                            self,
                            record.context["staging_size"],
                            exclude=record.id,
                            written=max(arrived, written - len(chunk)),
                            directory=upload_dir,
                        )
                    if move_to is None:
                        await output.write(chunk)
                    await asyncio.to_thread(digest.update, chunk)
                    record.context["staging_written"] = max(arrived, written)
                    await self.registry.update(
                        record.id,
                        current=written,
                        total=max(record.total, written),
                    )
                # The client may leave now, so the bytes must survive a power loss.
                await output.flush()
                await asyncio.to_thread(os.fsync, output.fileno())
            if isinstance(declared_size, int) and written != declared_size:
                raise TransferError(
                    f"multipart stream ended at {written} of {declared_size} bytes"
                )
            if written == 0:
                raise TransferEmptyFile("Empty files cannot be uploaded to Telegram")
            # The browser can abort in the narrow window after its multipart
            # body was accepted but before it receives the transfer id.  Do
            # not start a Telegram job the UI can no longer identify.
            if is_disconnected is not None and await is_disconnected():
                raise TransferCancelled("Transfer cancelled")
            record.context.update(
                kind="upload",
                local_path=str(local_path),
                destination=destination,
                name=file_name,
                size=written,
                sha256=digest.hexdigest(),
            )
            await self.registry.persist(record)
            self.registry.spawn(
                record.id,
                lambda transfer: self._upload_path(
                    transfer,
                    local_path,
                    destination,
                    file_name,
                    written,
                ),
            )
            return record
        except asyncio.CancelledError:
            # An explicit cancel or client disconnect is distinct from the
            # server stopping a still-connected request task.
            await settle_request_cancellation(record)
            with suppress(FileNotFoundError, NotADirectoryError):
                local_path.unlink()
            raise
        except TransferCancelled:
            await self.registry.cancel(record.id)
            with suppress(FileNotFoundError, NotADirectoryError):
                local_path.unlink()
            raise
        except Exception as exc:
            await self.registry.update(
                record.id,
                status=TransferStatus.ERROR,
                error=str(exc) or type(exc).__name__,
            )
            with suppress(FileNotFoundError, NotADirectoryError):
                local_path.unlink()
            raise
        finally:
            await upload.close()

    async def inspect_remote(self, url: str) -> RemoteFileInfo:
        info = await self.remote.inspect(url)
        limit = await current_upload_limit(self.settings, self.pool)
        if info.size is not None and info.size > limit:
            raise RemoteTooLarge(limit, info.size)
        return info

    async def start_archive(
        self, *, paths, destination, name, allow_public_exposure=False, password=None
    ):
        from tgdrive.transfers.archives import start_archive

        return await start_archive(
            self,
            paths,
            destination,
            name,
            allow_public_exposure=allow_public_exposure,
            password=password,
        )

    async def start_extraction(
        self,
        *,
        path,
        destination,
        folder_name,
        allow_public_exposure=False,
        password=None,
    ):
        from tgdrive.transfers.archives import start_extraction

        return await start_extraction(
            self,
            path,
            destination,
            folder_name,
            allow_public_exposure=allow_public_exposure,
            password=password,
        )

    async def start_torrent(
        self, *, source: str, destination: str, select_files: bool = False
    ) -> TransferRecord:
        from tgdrive.transfers.torrent_pipeline import start_torrent

        return await start_torrent(
            self, source=source, destination=destination, select_files=select_files
        )

    async def _torrent_pipeline(self, record: TransferRecord) -> None:
        from tgdrive.transfers.torrent_pipeline import run_torrent_pipeline

        await run_torrent_pipeline(self, record)

    async def select_torrent_files(
        self, job_id: str, indexes: list[int]
    ) -> TransferRecord:
        """Record the owner's file choice for a paused torrent, then continue it."""
        from tgdrive.transfers.torrent_pipeline import select_torrent_files

        return await select_torrent_files(self, job_id, indexes)

    async def _cancel_torrent_children(self, record: TransferRecord) -> None:
        from tgdrive.transfers.torrent_pipeline import cancel_torrent_children

        await cancel_torrent_children(self, record)

    def _torrent_stage_removable(self, record: TransferRecord) -> bool:
        from tgdrive.transfers.torrent_pipeline import torrent_stage_removable

        return torrent_stage_removable(self, record)

    async def _discard_torrent_stage_async(self, record: TransferRecord) -> None:
        from tgdrive.transfers.torrent_pipeline import discard_torrent_stage_async

        await discard_torrent_stage_async(self, record)

    def _discard_torrent_stage(self, record: TransferRecord) -> None:
        from tgdrive.transfers.torrent_pipeline import discard_torrent_stage

        discard_torrent_stage(self, record)

    async def start_remote(
        self,
        *,
        url: str,
        destination: str,
        filename: str | None,
        single_threaded: bool = False,
    ) -> TransferRecord:
        from tgdrive.transfers.remote_pipeline import start_remote

        return await start_remote(
            self,
            url=url,
            destination=destination,
            filename=filename,
            single_threaded=single_threaded,
        )

    def check_link(self, kind: LinkKind, source: str) -> None:
        from tgdrive.transfers.link_imports import check_link

        check_link(self, kind, source)

    async def start_links(
        self,
        kind: LinkKind,
        sources: list[str],
        destination: str,
        *,
        single_threaded: bool = False,
        select_files: bool = False,
    ) -> list[TransferRecord]:
        from tgdrive.transfers.link_imports import start_links

        return await start_links(
            self,
            kind,
            sources,
            destination,
            single_threaded=single_threaded,
            select_files=select_files,
        )

    async def _remote_pipeline(
        self,
        record: TransferRecord,
        *,
        url: str,
        destination: str,
        filename: str | None,
    ) -> None:
        from tgdrive.transfers.remote_pipeline import run_remote_pipeline

        await run_remote_pipeline(
            self, record, url=url, destination=destination, filename=filename
        )

    @journalled
    async def enqueue_upload(
        self,
        local_path: Path,
        destination: str,
        file_name: str,
        size: int,
        *,
        transfer_id: str | None = None,
        destination_id: str | None = None,
        folder_upload: dict[str, Any] | None = None,
        sha256: str | None = None,
        checksums: dict[str, str] | None = None,
        modified_at: str | None = None,
        webdav: dict[str, Any] | None = None,
    ) -> TransferRecord:
        """Accept a staged file. From its first save on, a restart continues it.

        ``webdav`` holds what its client does before Telegram has the file; see
        ``tgdrive.webdav.pending``.
        """
        if self._check_upload_allowed is not None:
            await _worker(self._check_upload_allowed)
        binding = await _worker(
            self.store.upload_destination, destination, directory_id=destination_id
        )
        destination = binding["path"]
        context: dict[str, Any] = dict(
            kind="upload",
            local_path=str(local_path),
            destination=destination,
            destination_id=binding["id"],
            name=file_name,
            size=size,
        )
        if sha256 is not None:
            context["sha256"] = sha256
        if checksums is not None:
            context["checksums"] = checksums
        if modified_at is not None:
            context["modified_at"] = modified_at
        if webdav is not None:
            context["webdav"] = webdav
        if folder_upload is not None:
            context["folder_upload"] = folder_upload_at_destination(
                folder_upload, destination
            )
        record = await self.registry.create(
            "queued", total=size, transfer_id=transfer_id, context=context
        )
        if record.task is not None or record.terminal:
            return record
        self.registry.spawn(
            record.id,
            lambda item: self._upload_path(
                item, local_path, destination, file_name, size
            ),
        )
        return record

    async def receive_telegram_file(
        self,
        download: Callable[
            [Path, Callable[[int, int], Awaitable[None]]], Awaitable[Any]
        ],
        local_path: Path,
        destination: str,
        file_name: str,
        size: int,
        *,
        transfer_id: str,
    ) -> TransferRecord:
        """Show a bot download as a transfer, then queue its encrypted upload."""
        if self._check_upload_allowed is not None:
            await _worker(self._check_upload_allowed)
        binding = await _worker(self.store.upload_destination, destination)
        destination = binding["path"]
        # Two deliveries of the same message must share its admission, even
        # while resolving the live limit or waiting for the journal to commit.
        async with self._bot_receipt_locks.setdefault(transfer_id, asyncio.Lock()):
            try:
                record = self.registry.get(transfer_id)
            except KeyError:
                record = None
            if record is None:
                limit = await current_upload_limit(self.settings, self.pool)
                if size > limit:
                    raise TransferTooLarge(
                        f"file exceeds the {limit}-byte upload limit"
                    )
                with pending_staging_claim(self, transfer_id, size):
                    record = await self.registry.create(
                        "downloading",
                        total=size,
                        transfer_id=transfer_id,
                        context=dict(
                            kind="receiving",
                            source_kind="telegram",
                            local_path=str(local_path),
                            destination=destination,
                            destination_id=binding["id"],
                            name=file_name,
                            staging_size=size,
                            staging_written=0,
                        ),
                    )
            if record.task is None and not record.terminal:
                self.registry.spawn(
                    record.id, lambda item: self._receive_telegram_file(item, download)
                )
            return record

    async def _receive_telegram_file(self, record, download) -> None:
        local_path = Path(record.context["local_path"])
        destination = record.context["destination"]
        file_name = record.context["name"]

        async def progress(current: int, total: int) -> None:
            if record.cancel_event.is_set():
                raise TransferCancelled("Transfer cancelled")
            record.context["staging_written"] = current
            await self.registry.update(
                record.id,
                current=current,
                total=total or record.total,
                checkpoint_progress=False,
            )

        try:
            await self.registry.update(
                record.id,
                status=TransferStatus.RUNNING,
                phase="downloading",
                save=False,
            )
            await self._check_capacity(local_path.parent)
            await download(local_path, progress)
            if record.cancel_event.is_set():
                raise TransferCancelled("Transfer cancelled")
            written = (await asyncio.to_thread(local_path.stat)).st_size
            if written == 0:
                raise TransferEmptyFile("Empty files cannot be uploaded to Telegram")
        except BaseException as exc:
            with suppress(OSError):
                await asyncio.to_thread(local_path.unlink, missing_ok=True)
            if isinstance(exc, TransferCancelled):
                await self.registry.update(
                    record.id,
                    status=TransferStatus.CANCELLED,
                    error="Transfer cancelled",
                )
                return
            raise
        record.context.update(kind="upload", size=written, staging_written=written)
        await self.registry.update(
            record.id, phase="queued", current=0, total=written, save=False
        )
        await self._upload_path(record, local_path, destination, file_name, written)

    async def _verify_lineage(self, record: TransferRecord | None = None) -> None:
        if self._ensure_lineage is None:
            return
        while True:
            if record is not None:
                context = record.context
                remaining = context.get("lineage_retry_at", 0) - time.time()
                if remaining > 0:
                    await self.registry.update(record.id, phase="retry_wait")
                    if not context.get("send_started"):
                        try:
                            await asyncio.wait_for(
                                record.cancel_event.wait(), remaining
                            )
                        except TimeoutError:
                            pass
                        else:
                            raise TransferCancelled("Transfer cancelled")
                    else:
                        await asyncio.sleep(remaining)
            try:
                await self._ensure_lineage()
            except BackupError as exc:
                delay = exc.retry_after
                if (
                    record is None
                    or getattr(exc, "code", None) == "RECOVERY_REQUIRED"
                    or (type(delay) is not int and type(delay) is not float)
                    or not math.isfinite(delay)
                    or delay <= 0
                    or not math.isfinite(time.time() + delay)
                ):
                    raise
                record.context["lineage_retry_at"] = time.time() + delay
                await self.registry.update(record.id, phase="retry_wait")
                continue
            if record is not None and record.context.pop("lineage_retry_at", None):
                await self.registry.persist(record)
            return

    def _interrupted_upload_recovery(self, record: TransferRecord) -> str:
        return self._recovery.interrupted_upload_recovery(record)

    async def _refresh_interrupted_upload_recovery(
        self, record: TransferRecord
    ) -> str | None:
        return await self._recovery.refresh_interrupted_upload_recovery(record)

    async def settle_interrupted_uploads(self) -> None:
        await self._recovery.settle_interrupted_uploads()

    async def reclaim_interrupted_upload_staging(
        self, *, report_failures: bool = False
    ) -> None:
        await self._recovery.reclaim_interrupted_upload_staging(
            report_failures=report_failures
        )

    async def reclaim_interrupted_bot_staging(
        self, *, report_failures: bool = False
    ) -> None:
        await self._recovery.reclaim_interrupted_bot_staging(
            report_failures=report_failures
        )

    @staticmethod
    def _discard_interrupted_workspace(directory: Path) -> None:
        TransferRecovery.discard_interrupted_workspace(directory)

    async def settle_interrupted_workspace_jobs(self) -> None:
        await self._recovery.settle_interrupted_workspace_jobs()

    async def reclaim_interrupted_workspace_staging(
        self, *, report_failures: bool = False
    ) -> None:
        await self._recovery.reclaim_interrupted_workspace_staging(
            report_failures=report_failures
        )

    async def recover(self) -> None:
        await self._recovery.settle_and_recover()

    async def continue_deletions(self) -> None:
        await self._recovery.continue_deletions()

    @journalled
    async def cancel_job(self, job_id: str) -> TransferRecord:
        record = self.registry.get(job_id)
        if record.requires_new_upload:
            return record
        if record.status not in {
            TransferStatus.COMPLETED,
            TransferStatus.CANCELLED,
        } and await self._is_catalogued(record):
            raise BackupPending(
                "This file is already catalogued. Allow finalization to finish, "
                "or retry this transfer instead of cancelling it."
            )
        record = await self.registry.cancel(job_id)
        if record.context.get("kind") in {"archive", "extract", "pdf_password"}:
            from tgdrive.transfers.archives import cancel_children, discard_stage

            if record.status is TransferStatus.CANCELLED:
                await cancel_children(self, record)
                discard_stage(self, record)
            return record
        if record.context.get("source_kind") == "torrent":
            if record.status is TransferStatus.CANCELLED:
                await self._cancel_torrent_children(record)
                await self._discard_torrent_stage_async(record)
            return record
        if (
            record.context.get("send_started")
            and (record.task is None or record.task.done())
            and not record.terminal
        ):
            await self._resume(record)
        if record.status is TransferStatus.CANCELLED and not record.context.get(
            "send_started"
        ):
            staged = record.context.get("local_path")
            if staged:

                def discard():
                    target = Path(staged).resolve()
                    if target.is_relative_to(self.cache_dir):
                        target.unlink(missing_ok=True)
                        from tgdrive.transfers.multipart_transfer import (
                            discard_upload_images,
                        )

                        discard_upload_images(target)
                    return not target.exists()

                record.staging_released = await asyncio.to_thread(discard)
            if hasattr(self, "uploads"):
                await asyncio.to_thread(self.uploads.release, record.id)
        if record.context.get("source_kind") == "archive":
            from tgdrive.transfers.archives import discard_stage

            discard_stage(self, record)
        return record

    @journalled
    async def review_bot_intake(self, job_id: str) -> TransferRecord:
        record = await self.registry.review_bot_intake(job_id)
        intake = getattr(self, "_bot_intake", None)
        if intake is not None:
            intake.wake()
        return record

    @journalled
    async def retry_job(
        self,
        job_id: str,
        *,
        password: str | None = None,
        new_password: str | None = None,
        demo_read_only: bool | None = None,
    ) -> TransferRecord:
        record = self.registry.get(job_id)
        if not record.terminal and record.task is not None and not record.task.done():
            return record
        if record.requires_new_upload:
            raise ValueError(record.error or "Start a new transfer.")
        if refusal := record.retry_refusal:
            raise ValueError(refusal)
        guidance = await self._refresh_interrupted_upload_recovery(record)
        if guidance == "original_required":
            raise ValueError(
                "The staged file is missing. Cancel this transfer, "
                "then upload the original again."
            )
        if guidance == "restore_staging":
            raise ValueError(
                "The staged file is unavailable. "
                "Restore it on the server before retrying."
            )
        if record.archive_needs_password and record.context.get(
            "pdf_password_operation"
        ):
            from tgdrive.transfers.pdf_passwords import validate_passwords

            validate_passwords(
                record.context["pdf_password_operation"], password, new_password
            )
        elif record.archive_needs_password:
            from tgdrive.transfers.archives import validate_password

            validate_password(password)
            if not password:
                raise ValueError("Enter the ZIP password to retry.")
        if record.context.get("kind") == "torrent" and record.status in {
            TransferStatus.ERROR,
            TransferStatus.QUEUED,
        }:
            record.context.pop("source_attempt", None)
            record.context.pop("source_retry_at", None)
        record = await self.registry.retry(job_id, demo_read_only=demo_read_only)
        if record.context.get("cancel_requested"):
            record.cancel_event.set()
        await self._resume(record, archive_password=password, new_password=new_password)
        return record

    async def _resume(
        self, record: TransferRecord, *, archive_password=None, new_password=None
    ) -> None:
        context = record.context
        if context.get("bot_source"):
            intake = getattr(self, "_bot_intake", None)
            if intake is not None:
                intake.wake()
                return
            if context.get("kind") != "upload":
                if context.get("cancel_requested") and not record.terminal:
                    # Only its bot could remove what was sent, and it is off.
                    await self.registry.update(
                        record.id,
                        status=TransferStatus.ERROR,
                        error="Cancelling could not be confirmed. "
                        "Check your drive before sending the file again.",
                    )
                return
            # A received file uploads through the storage clients, without its bot.
        if context.get("kind") == "copy":
            from tgdrive.transfers.copies import spawn_copy

            spawn_copy(self, record)
            return
        if context.get("source_kind") in {"archive", "extract", "pdf_password"}:
            from tgdrive.transfers.archives import spawn_archive

            spawn_archive(
                self, record, password=archive_password, new_password=new_password
            )
            return
        if context.get("kind") == "torrent":
            task = self.registry.spawn(record.id, self._torrent_pipeline)
            task.add_done_callback(lambda _: self._discard_torrent_stage(record))
        elif await self._is_catalogued(record):
            self.registry.spawn(
                record.id,
                lambda item: self._upload_path(
                    item,
                    Path(context.get("local_path", self.cache_dir / record.id)),
                    context.get("destination", "/"),
                    context.get("name", "upload"),
                    context.get("size", record.total),
                ),
            )
        elif context.get("kind") == "delete":
            intent = await asyncio.to_thread(
                self.store.deletion_intent, context["deletion_id"]
            )
            if intent is not None and intent["state"] == "failed":
                await asyncio.to_thread(
                    self.store.confirm_deletion_messages, intent["id"], []
                )
            self.registry.spawn(record.id, lambda item: self._delete_intent(item))
        elif context.get("kind") == "upload" or (
            context.get("source_kind") == "remote"
            and context.get("local_path")
            and context.get("size")
        ):
            self.registry.spawn(
                record.id,
                lambda item: self._upload_path(
                    item,
                    Path(context["local_path"]),
                    context["destination"],
                    context["name"],
                    context["size"],
                ),
            )
        elif context.get("kind") == "remote":
            from tgdrive.transfers.remote_pipeline import chosen_name

            self.registry.spawn(
                record.id,
                lambda item: self._remote_pipeline(
                    item,
                    url=context["url"],
                    destination=context["destination"],
                    filename=chosen_name(context),
                ),
            )
        else:
            if context.get("source_kind") == "telegram":
                await asyncio.to_thread(
                    Path(context["local_path"]).unlink, missing_ok=True
                )
            await self.registry.update(
                record.id,
                status=TransferStatus.ERROR,
                error="Interrupted Telegram download. Send the file to the bot again."
                if context.get("source_kind") == "telegram"
                else "Interrupted browser receipt. Reselect the file to resume.",
            )

    async def _is_catalogued(self, record: TransferRecord) -> bool:
        """Whether this job's file is already in the catalog."""
        context = record.context
        if context.get("metadata_committed"):
            return True
        if record.resumed:
            return False  # Startup has just looked.
        if record.ordinary_upload and not context.get("send_started"):
            # Only a dispatched message is ever added to the catalog.
            return False
        return await asyncio.to_thread(self._metadata_committed, record)

    def _metadata_committed(self, record: TransferRecord) -> bool:
        """Read the catalog. Call this from a worker, not from the event loop."""
        operation_id = (
            record.context.get("bot_operation_id", record.id)
            if record.context.get("bot_encrypt") is False
            else record.id
        )
        return bool(
            record.context.get("metadata_committed")
            or self.store.has_file_operation(operation_id)
        )

    async def _release_upload(self, record: TransferRecord, local_path: Path) -> None:
        """Free the staged bytes and the receipt of a finished or cancelled upload."""
        from tgdrive.transfers.multipart_transfer import discard_upload_images

        await asyncio.to_thread(local_path.unlink, missing_ok=True)
        await asyncio.to_thread(discard_upload_images, local_path)
        record.staging_released = True
        uploads = getattr(self, "uploads", None)
        if uploads is not None:
            await asyncio.to_thread(uploads.release, record.id)

    async def _finish_committed_upload(
        self, record: TransferRecord, local_path: Path, size: int
    ) -> None:
        """Complete a job whose file is in the catalog, without another send."""
        context = record.context
        context["metadata_committed"] = True
        context.setdefault("catalog_revision", self.store.revision)
        required = context["catalog_revision"]
        if type(required) is not int or required < 0:
            raise TransferError("The committed catalog revision is invalid")
        # Cancellation cannot delete a message that already belongs to the catalog.
        context.pop("cancel_requested", None)
        record.cancel_event.clear()
        if record.cancel_handle is not None:
            record.cancel_handle.cancel()
            record.cancel_handle = None
        await self.registry.update(
            record.id,
            status=TransferStatus.RUNNING,
            phase="finalizing",
            current=size,
            total=size,
            save=False,
        )
        while self._ensure_backup is not None:
            retry_at = context.get("backup_retry_at", 0)
            if retry_at > time.time():
                await asyncio.sleep(retry_at - time.time())
            try:
                protected = await self._ensure_backup(required)
            except BackupError as exc:
                delay = getattr(exc, "retry_after", None)
                if (
                    (type(delay) is not int and type(delay) is not float)
                    or not math.isfinite(delay)
                    or delay <= 0
                    or not math.isfinite(time.time() + delay)
                ):
                    raise
                context["backup_retry_at"] = time.time() + delay
                await self.registry.persist(record)
                continue
            if type(protected) is not int or protected < required:
                raise TransferError(
                    "The recovery checkpoint did not confirm this catalog revision"
                )
            context["protected_revision"] = protected
            context.pop("backup_retry_at", None)
            break
        await self.registry.update(
            record.id,
            status=TransferStatus.COMPLETED,
            phase="completed",
            current=size,
            total=size,
        )
        await self._release_upload(record, local_path)

    async def _upload_path(
        self,
        record: TransferRecord,
        local_path: Path,
        destination: str,
        file_name: str,
        size: int,
    ) -> None:
        if await self._is_catalogued(record):
            await self._finish_committed_upload(record, local_path, size)
            return
        context = record.context
        if "multipart_plan" not in context and (
            context.get("send_started") or context.get("remote_message_id")
        ):
            raise TransferError(
                "A dispatched upload is missing its part journal. "
                "Preserve the staged file and inspect the transfer before retrying."
            )
        from tgdrive.transfers.multipart_transfer import (
            StagedFileChanged,
            upload_multipart,
        )

        async with self.background_slot():
            with media_priority.set("preload"):
                try:
                    if record.resumed:
                        await self._check_resumed(record, local_path, size)
                    await upload_multipart(
                        self, record, local_path, destination, file_name, size
                    )
                except StagedFileChanged:
                    if not record.resumed:
                        raise
                    await self._recovery.fail_damaged_upload(record, local_path)

    async def _check_resumed(
        self, record: TransferRecord, local_path: Path, size: int
    ) -> None:
        """Compare bytes staged before a restart with what was accepted then."""
        from tgdrive.transfers.multipart_transfer import StagedFileChanged
        from tgdrive.transfers.uploads import UploadError

        context = record.context
        saved = context.get("sha256")

        def check() -> None:
            try:
                if local_path.stat().st_size != size:
                    raise StagedFileChanged
                if saved is None:
                    # Saved by an older version. Its receipt lists every chunk.
                    if (uploads := getattr(self, "uploads", None)) is not None:
                        uploads.check_staged(record.id)
                elif "multipart_plan" in context:
                    with local_path.open("rb") as source:
                        if hashlib.file_digest(source, "sha256").hexdigest() != saved:
                            raise StagedFileChanged
            except FileNotFoundError, UploadError:
                raise StagedFileChanged from None

        async with self._hash_slots:
            await _worker(check)
        if "multipart_plan" in context:
            record.resumed = False
        # Without a plan, the upload compares the checksum while it makes one.

    async def _register_deletion(
        self,
        intent: dict[str, Any],
        *,
        name: str | None = None,
        recovering: bool = False,
    ) -> TransferRecord:
        try:
            return self.registry.get(intent["id"])
        except KeyError:
            if name is None:
                item = await asyncio.to_thread(
                    self.store.validate_deletion, intent["path"]
                )
                name = str(item["name"])
        return await self.registry.create(
            "deleting",
            total=intent.get("message_count", len(intent["message_ids"])),
            transfer_id=intent["id"],
            restoring_deletion=recovering,
            context={
                "kind": "delete",
                "deletion_id": intent["id"],
                "name": name,
            },
        )

    def _has_transfer(self, intent: dict[str, Any]) -> bool:
        try:
            self.registry.get(intent["id"])
        except KeyError:
            return False
        return True

    async def start_deletion(self, path: str) -> TransferRecord:
        return (await self.start_deletions([path], report_partial=False))[0]

    @journalled
    async def start_deletions(
        self, paths: list[str], *, report_partial: bool = True
    ) -> list[TransferRecord]:
        records = []
        try:
            items = await asyncio.to_thread(self.store.validate_deletions, paths)
            # One transaction records the whole selection, or none of it.
            intents = await asyncio.to_thread(
                self.store.begin_deletions,
                paths,
                channel_id=self.settings.storage_channel,
            )
            for index, intent in enumerate(intents):
                try:
                    record = await self._register_deletion(
                        intent, name=items[index]["name"]
                    )
                except Exception as exc:
                    # This one can be retried. The others were not started, so they
                    # go back to being ordinary items in Trash.
                    if not self._has_transfer(intent):
                        await asyncio.to_thread(
                            self.store.fail_deletion, intent["id"], type(exc).__name__
                        )
                    unused = [
                        row["id"]
                        for row in intents[index + 1 :]
                        if row.get("new") and not self._has_transfer(row)
                    ]
                    if unused:
                        await asyncio.to_thread(self.store.withdraw_deletions, unused)
                    raise
                if intent["state"] == "failed":
                    if record.task is not None and not record.task.done():
                        await asyncio.shield(record.task)
                    await asyncio.to_thread(
                        self.store.confirm_deletion_messages, intent["id"], []
                    )
                    if record.terminal:
                        record = await self.registry.retry(record.id)
                records.append(record)
        except Exception as exc:
            if records or report_partial:
                raise PartialDeletionError(records, str(exc)) from exc
            raise
        finally:
            # Start accepted work even if accepting a later item failed.
            for record in records:
                if not record.terminal and (record.task is None or record.task.done()):
                    self.registry.spawn(record.id, self._delete_intent)
        return records

    async def _delete_intent(self, record: TransferRecord) -> None:
        """Remove a deleted item from the catalog. Its Telegram messages stay.

        The previous restore point still lists the item, so this does not wait for
        a backup. The next backup cycle records the deletion.
        """
        intent = None
        try:
            intent = await asyncio.to_thread(
                self.store.deletion_intent, record.context["deletion_id"]
            )
            if intent is None:
                await self.registry.acknowledge_deletion(record.id)
                return
            await self.registry.update(
                record.id,
                status=TransferStatus.RUNNING,
                phase="deleting",
                save=False,
            )
            for other in await self._unfinished_under(
                intent["path"], exclude=record.id
            ):
                await self.cancel_job(other.id)
                if other.task is not None:
                    await self.registry.update(record.id, phase="waiting_for_uploads")
                    await asyncio.wait_for(asyncio.shield(other.task), timeout=60)
                if other.status is not TransferStatus.CANCELLED:
                    raise TransferError(
                        "An upload into this folder still needs Telegram cleanup"
                    )
            # Permanent deletion forgets the catalog subtree, not its Telegram
            # documents. This policy applies consistently to every file age.
            # So it also works while Telegram cannot be reached.
            if self._ensure_catalog is not None:
                await self._ensure_catalog()
            record.context["deletion_cleanup_started"] = True
            await self.registry.update(record.id, phase="deleting")
            # Large folders go one after another; the others hold no worker thread.
            large = "message_count" in intent
            async with self._large_deletion if large else nullcontext():
                await self._remove_deleted(record, intent["id"])
        except Exception as exc:
            if (
                intent is not None
                and not record.context.get("deletion_cleanup_started")
                and isinstance(
                    exc, (TransferError, BackupError, SettingsProblem, BackupPending)
                )
            ):
                await asyncio.to_thread(
                    self.store.fail_deletion, intent["id"], str(exc)
                )
            else:
                await self.registry.update(record.id, phase="deletion_retry_pending")
            raise
        await self.registry.acknowledge_deletion(record.id)

    async def _remove_deleted(self, record: TransferRecord, intent_id: str) -> None:
        loop = asyncio.get_running_loop()
        stopping = threading.Event()

        def report(removed: int, items: int) -> None:
            if stopping.is_set():
                # What is left stays hidden, and the next start goes on with it.
                raise DeletionStopped
            progress = self.registry.update(
                record.id, current=removed, total=items, save=False
            )
            asyncio.run_coroutine_threadsafe(progress, loop)

        await await_owned(
            asyncio.create_task(
                asyncio.to_thread(
                    self.store.finish_deletion,
                    intent_id,
                    return_messages=False,
                    report=report,
                )
            ),
            on_cancel=stopping.set,
            cancel_on_exception=True,
        )

    def start_maintenance(self) -> None:
        """Clean up after ended uploads and old history in the background."""
        from tgdrive.transfers.maintenance import TransferMaintenance

        if self._maintenance is None:
            self._maintenance = TransferMaintenance(self)
            self._maintenance.start()

    async def close(self) -> None:
        uploads = getattr(self, "uploads", None)
        try:
            if self._maintenance is not None:
                await self._maintenance.close()
            if uploads is not None:
                await uploads.save_progress()
        finally:
            await self.registry.shutdown()
            await self.remote.close()

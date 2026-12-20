"""Supervised browser, URL, torrent, and Telegram transfer pipelines."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import re
import secrets
import shutil
import stat
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import nullcontext, suppress
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, TypeGuard
from weakref import WeakValueDictionary

import aiofiles
from fastapi import UploadFile

from tgdrive.core.concurrency import journalled, owned_worker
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
from tgdrive.transfers.remote import (
    REMOTE_MAX_ATTEMPTS,
    RemoteCancelled,
    RemoteClient,
    RemoteFileInfo,
    RemoteTooLarge,
)
from tgdrive.transfers.staging import (
    StorageUnavailable,
    check_staging,
    check_staging_capacity,
    pending_staging_claim,
    reserve_staging,
    staging_usage,
)
from tgdrive.transfers.tasks import (
    TransferRecord,
    TransferRegistry,
    TransferStatus,
    upload_effects,
)

if TYPE_CHECKING:
    from tgdrive.transfers.uploads import ResumableUploads

logger = logging.getLogger(__name__)
_worker = owned_worker
_CHUNK_SIZE = 1024 * 1024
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


class _AwaitingFileChoice(Exception):
    """A torrent paused after metadata until the owner chooses its files."""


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
        self._ensure_channel = ensure_channel
        self._ensure_replica: Callable[[], Awaitable[None]] | None = None
        self._check_upload_allowed = check_upload_allowed
        self.cache_dir = settings.resolved_cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._semaphore = asyncio.Semaphore(settings.max_concurrent_transfers)
        self._torrent_slots = asyncio.Semaphore(settings.max_concurrent_transfers)
        self._pending_staging: dict[str, int] = {}
        self._bot_receipt_locks: WeakValueDictionary[str, asyncio.Lock] = (
            WeakValueDictionary()
        )
        self._archive_cleanup_pending: set[str] = set()
        self._torrent_cleanup_pending: set[str] = set()
        self._settled_startup_uploads = False
        self._workspace_cleanup_lock = asyncio.Lock()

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

    def _destination_path(self, record: TransferRecord) -> str:
        path = record.context.get("destination", "")
        identity = record.context.get("destination_id")
        if identity is not None:
            try:
                return self.store.resolve_id(identity)
            except DriveError:
                pass
        return path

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
        try:
            check_staging(self.settings, self, declared_size or admission_limit)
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
            staging_written=0,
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
        try:
            await self.registry.update(record.id, status=TransferStatus.RUNNING)
            if on_created is not None:
                created = on_created(record)
                if inspect.isawaitable(created):
                    await created
            if record.cancel_event.is_set():
                raise TransferCancelled("Transfer cancelled")
            upload_dir.mkdir(parents=True, exist_ok=True)
            await self._check_capacity(upload_dir)
            async with (
                self.background_slot(),
                self._semaphore,
                aiofiles.open(local_path, "xb") as output,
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
                    check_staging(
                        self.settings,
                        self,
                        record.context["staging_size"],
                        exclude=record.id,
                        written=written - len(chunk),
                        directory=upload_dir,
                    )
                    await output.write(chunk)
                    record.context["staging_written"] = written
                    await self.registry.update(
                        record.id,
                        current=written,
                        total=max(record.total, written),
                    )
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

    @journalled
    async def start_torrent(
        self, *, source: str, destination: str, select_files: bool = False
    ) -> TransferRecord:
        from tgdrive.transfers.torrent import TorrentError, available, validate_source

        validate_source(source)
        if not available():
            raise TorrentError(
                "Torrent imports need aria2c on the server. "
                "Install aria2 or update the TGDrive Docker image."
            )
        if self._check_upload_allowed is not None:
            await _worker(self._check_upload_allowed)
        binding = await _worker(self.store.upload_destination, destination)
        record = await self.registry.create(
            "torrent_metadata",
            context=dict(
                kind="torrent",
                source_kind="torrent",
                source=source,
                name="Torrent import",
                destination=binding["path"],
                destination_id=binding["id"],
                select_files=select_files,
            ),
        )
        task = self.registry.spawn(record.id, self._torrent_pipeline)
        task.add_done_callback(lambda _: self._discard_torrent_stage(record))
        return record

    async def _torrent_pipeline(self, record: TransferRecord) -> None:
        from tgdrive.transfers.torrent import (
            TORRENT_MAX_ATTEMPTS,
            TorrentCancelled,
            TorrentTransportError,
            download_torrent,
        )

        context = record.context
        directory = self.cache_dir / "torrents" / record.id
        context["staging_directory"] = str(directory)
        try:
            destination = await self._check_destination_or_cancel(
                record, context["destination"]
            )
            if record.cancel_event.is_set():
                raise TransferCancelled("Transfer destination is unavailable")
            if self._check_upload_allowed is not None:
                await _worker(self._check_upload_allowed)
            await self.registry.update(
                record.id, status=TransferStatus.QUEUED, phase="torrent_metadata"
            )
            if not context.get("torrent_downloaded"):
                limit = await current_upload_limit(self.settings, self.pool)
                retained_written = 0

                async def admit(manifest):
                    nonlocal retained_written
                    saved = dict(
                        name=manifest.name,
                        files=[
                            dict(path=file.path, size=file.size)
                            for file in manifest.files
                        ],
                        total_size=manifest.total_size,
                        is_folder=manifest.is_folder,
                        info_hash=manifest.info_hash,
                    )
                    if context.get("torrent_manifest", saved) != saved:
                        raise TransferError(
                            "Torrent metadata changed. Start a new import."
                        )
                    selection = context.get("torrent_selection")
                    if (
                        selection is None
                        and context.get("select_files")
                        and len(manifest.files) > 1
                    ):
                        # Nothing is reserved or downloaded until the owner picks.
                        context.update(
                            name=manifest.name, torrent_manifest=saved, staging_size=0
                        )
                        raise _AwaitingFileChoice
                    chosen = [
                        manifest.files[index]
                        for index in (
                            range(len(manifest.files))
                            if selection is None
                            else selection
                        )
                    ]
                    if any(file.size > limit for file in chosen):
                        raise RemoteTooLarge(limit)
                    chosen_size = sum(file.size for file in chosen)

                    def allocated_payload_bytes():
                        root = directory.resolve()
                        written = 0
                        for file in chosen:
                            relative = PurePosixPath(file.path)
                            path = directory / relative
                            if (
                                relative.is_absolute()
                                or ".." in relative.parts
                                or path.resolve() != root / relative
                            ):
                                raise TransferError("Torrent staging path is unsafe")
                            try:
                                info = path.stat(follow_symlinks=False)
                            except FileNotFoundError:
                                continue
                            if not stat.S_ISREG(info.st_mode):
                                raise TransferError("Torrent staging file is unsafe")
                            blocks = getattr(info, "st_blocks", None)
                            allocated = info.st_size if blocks is None else blocks * 512
                            written += min(file.size, allocated)
                        return written

                    retained_written = await asyncio.to_thread(allocated_payload_bytes)
                    reserve_staging(
                        self.settings,
                        self,
                        chosen_size,
                        partial(context.__setitem__, "staging_size"),
                        exclude=record.id,
                        written=retained_written,
                    )
                    context.update(
                        name=manifest.name,
                        torrent_manifest=saved,
                        staging_written=retained_written,
                    )
                    await self.registry.update(
                        record.id,
                        phase="downloading",
                        current=0,
                        total=chosen_size,
                    )
                    return selection

                async def progress(current, total):
                    # Hash verification can report zero while retained bytes
                    # occupy disk.
                    context["staging_written"] = max(retained_written, current)
                    check_staging(
                        self.settings,
                        self,
                        context["staging_size"],
                        exclude=record.id,
                        written=context["staging_written"],
                    )
                    await self.registry.update(
                        record.id,
                        current=current,
                        total=total,
                        checkpoint_progress=False,
                    )

                while True:
                    if record.cancel_event.is_set():
                        raise TransferCancelled("Transfer cancelled")
                    remaining = context.get("source_retry_at", 0) - time.time()
                    if remaining > 0:
                        await self.registry.update(
                            record.id,
                            status=TransferStatus.QUEUED,
                            phase="source_retry_wait",
                        )
                        await self.remote._wait_for_retry(
                            remaining, record.cancel_event
                        )
                    context.pop("source_retry_at", None)
                    try:
                        async with self._torrent_slots, self.background_slot():
                            if record.cancel_event.is_set():
                                raise TransferCancelled("Transfer cancelled")
                            await self.registry.update(
                                record.id,
                                status=TransferStatus.RUNNING,
                                phase="torrent_metadata",
                            )
                            await download_torrent(
                                context["source"],
                                directory,
                                remote=self.remote,
                                cancel_event=record.cancel_event,
                                progress=progress,
                                admit=admit,
                                check_capacity=lambda required: self._check_capacity(
                                    directory, required
                                ),
                            )
                        break
                    except TorrentTransportError:
                        attempt = context.get("source_attempt", 1)
                        if attempt >= TORRENT_MAX_ATTEMPTS:
                            raise
                        context.update(
                            source_attempt=attempt + 1,
                            source_retry_at=time.time() + 15 * 2 ** (attempt - 1),
                        )
                        await self.registry.update(
                            record.id,
                            status=TransferStatus.QUEUED,
                            phase="source_retry_wait",
                        )
                context["torrent_downloaded"] = True
                await self.registry.persist(record)
            manifest = context["torrent_manifest"]
            indexes = context.get("torrent_selection") or range(len(manifest["files"]))
            files = {index: manifest["files"][index] for index in indexes}
            selected_size = sum(file["size"] for file in files.values())
            if manifest["is_folder"]:
                tree = context.get("torrent_tree")
                if tree is None:
                    folders = set()
                    for file in files.values():
                        parts = PurePosixPath(file["path"]).parts[1:-1]
                        folders.update(
                            parts[:depth] for depth in range(1, len(parts) + 1)
                        )
                    tree = await asyncio.to_thread(
                        self.store.prepare_folder_tree,
                        destination,
                        manifest["name"],
                        [list(parts) for parts in folders],
                        record.id,
                    )
                    context["torrent_tree"] = tree
                    context.update(
                        destination=tree["folders"][""],
                        destination_id=tree["root"]["id"],
                    )
                    await self.registry.persist(record)
            else:
                tree = None
            await self.registry.update(
                record.id,
                status=TransferStatus.RUNNING,
                phase="torrent_uploading",
                current=0,
                total=selected_size,
            )
            from tgdrive.transfers.workspace_runner import (
                WorkspaceChildRunner,
                WorkspaceChildSpec,
            )

            completed = context.setdefault("torrent_completed", [])
            uploaded_total = sum(manifest["files"][i]["size"] for i in completed)

            async def make_resolve_child(
                index: int = 0, file: dict[str, Any] | None = None
            ) -> TransferRecord:
                assert file is not None
                path = PurePosixPath(file["path"])
                target = (
                    tree["folders"]["/".join(path.parts[1:-1])] if tree else destination
                )
                if tree:
                    target = await _worker(
                        self.store.resolve_id, target.rsplit("/", 1)[-1]
                    )
                identity = f"{record.id}_{index}"
                try:
                    return self.registry.get(identity)
                except KeyError:
                    binding = await _worker(self.store.upload_destination, target)
                    return await self.registry.create(
                        "queued",
                        total=file["size"],
                        transfer_id=identity,
                        context=dict(
                            kind="upload",
                            torrent_parent_id=record.id,
                            torrent_file_index=index,
                            local_path=str(directory / path),
                            destination=binding["path"],
                            destination_id=binding["id"],
                            name=path.name,
                            size=file["size"],
                        ),
                    )

            specs = [
                WorkspaceChildSpec(
                    index=index,
                    size=file["size"],
                    resolve_child=partial(make_resolve_child, index=index, file=file),
                    missing_error="A torrent file could not be uploaded",
                )
                for index, file in files.items()
            ]
            await WorkspaceChildRunner(
                self,
                record,
                specs,
                completed=completed,
                initial_completed_bytes=uploaded_total,
                directory=directory,
            ).run()
            await self.registry.update(
                record.id,
                status=TransferStatus.COMPLETED,
                phase="completed",
                current=selected_size,
                total=selected_size,
            )
        except _AwaitingFileChoice:
            manifest = context["torrent_manifest"]
            await self.registry.update(
                record.id,
                status=TransferStatus.QUEUED,
                phase="torrent_select",
                current=0,
                total=manifest["total_size"],
            )
            await self.registry.persist(record)
        except TorrentCancelled, RemoteCancelled, TransferCancelled:
            record.cancel_event.set()
            await self.registry.update(
                record.id,
                status=TransferStatus.CANCELLED,
                phase="cancelled",
                error="Transfer cancelled",
            )
        finally:
            if record.cancel_event.is_set():
                await self._cancel_torrent_children(record)
            if record.status in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}:
                await self._discard_torrent_stage_async(record)

    async def select_torrent_files(
        self, job_id: str, indexes: list[int]
    ) -> TransferRecord:
        """Record the owner's file choice for a paused torrent, then continue it."""
        record = self.registry.get(job_id)
        manifest = record.context.get("torrent_manifest")
        if (
            record.context.get("kind") != "torrent"
            or record.phase != "torrent_select"
            or not isinstance(manifest, dict)
        ):
            raise ValueError("This torrent is not waiting for a file choice")
        count = len(manifest["files"])
        if (
            not indexes
            or len(set(indexes)) != len(indexes)
            or any(type(i) is not int or not 0 <= i < count for i in indexes)
        ):
            raise ValueError("Choose one or more distinct files from this torrent")
        record.context["torrent_selection"] = sorted(indexes)
        await self.registry.persist(record)
        if record.task is not None and not record.task.done():
            # The pause is recorded just before its task returns.
            await asyncio.shield(record.task)
        await self._resume(record)
        return record

    async def _cancel_torrent_children(self, record: TransferRecord) -> None:
        pending = []
        for child in self.registry.list():
            if child.context.get("torrent_parent_id") != record.id or child.status in {
                TransferStatus.COMPLETED,
                TransferStatus.CANCELLED,
            }:
                continue
            try:
                await self.cancel_job(child.id)
            except BackupPending:
                if child.status is TransferStatus.ERROR:
                    await self.retry_job(child.id)
            if child.task is not None and not child.task.done():
                child.task.add_done_callback(
                    lambda _, parent=record: self._discard_torrent_stage(parent)
                )
                pending.append(child.task)
        if pending:
            await asyncio.shield(asyncio.gather(*pending, return_exceptions=True))

    def _torrent_stage_removable(self, record: TransferRecord) -> bool:
        if record.status not in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}:
            return False
        return not any(
            child.context.get("torrent_parent_id") == record.id
            and (
                child.status not in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}
                or (child.task is not None and not child.task.done())
            )
            for child in self.registry.list()
        )

    async def _discard_torrent_stage_async(self, record: TransferRecord) -> None:
        if (
            not self._torrent_stage_removable(record)
            or record.id in self._torrent_cleanup_pending
        ):
            return
        directory = self.cache_dir / "torrents" / record.id
        self._torrent_cleanup_pending.add(record.id)
        try:
            async with self._workspace_cleanup_lock:
                if await _worker(directory.exists):
                    with suppress(OSError):
                        await _worker(self._discard_interrupted_workspace, directory)
        finally:
            self._torrent_cleanup_pending.discard(record.id)

    def _discard_torrent_stage(self, record: TransferRecord) -> None:
        if (
            not self._torrent_stage_removable(record)
            or record.id in self._torrent_cleanup_pending
        ):
            return
        directory = self.cache_dir / "torrents" / record.id
        if not directory.exists():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            with suppress(OSError):
                self._discard_interrupted_workspace(directory)
            return
        cleanup = loop.create_task(self._discard_torrent_stage_async(record))
        self.registry._finalizers.add(cleanup)
        cleanup.add_done_callback(self.registry._finalizer_done)

    @journalled
    async def start_remote(
        self,
        *,
        url: str,
        destination: str,
        filename: str | None,
        single_threaded: bool = False,
    ) -> TransferRecord:
        if self._check_upload_allowed is not None:
            await _worker(self._check_upload_allowed)
        binding = await _worker(self.store.upload_destination, destination)
        destination = binding["path"]
        record = await self.registry.create(
            "checking_source",
            context=dict(
                kind="remote",
                source_kind="remote",
                url=url,
                destination=destination,
                destination_id=binding["id"],
                name=filename,
                single_threaded=single_threaded,
            ),
        )
        self.registry.spawn(
            record.id,
            lambda transfer: self._remote_pipeline(
                transfer,
                url=url,
                destination=destination,
                filename=safe_name(filename) if filename else None,
            ),
        )
        return record

    async def _remote_pipeline(
        self,
        record: TransferRecord,
        *,
        url: str,
        destination: str,
        filename: str | None,
    ) -> None:
        download_dir = self.cache_dir / "remote" / record.id
        try:
            destination = await self._check_destination_or_cancel(record, destination)
            if record.cancel_event.is_set():
                raise TransferCancelled("Transfer destination is unavailable")
            from tgdrive.transfers.remote_scheduler import WARM_STAGING_WINDOW

            admission_limit = await current_upload_limit(self.settings, self.pool)
            if self._check_upload_allowed is not None:
                await _worker(self._check_upload_allowed)
            retry_not_before = record.context.get("source_retry_at", 0)
            record.context["source_attempt"] = 1
            await self.registry.update(
                record.id,
                status=TransferStatus.RUNNING,
                phase="source_retry_wait"
                if retry_not_before > time.time()
                else "checking_source",
            )
            admitted = False
            source_size = None
            mode = "full"

            async def mode_changed(value):
                nonlocal mode
                mode = value
                record.context["download_mode"] = value
                if value == "queued" and record.phase == "source_retry_wait":
                    record.context.pop("source_retry_at", None)
                    await self.registry.update(
                        record.id, phase="checking_source", error=None
                    )

            async def retry_scheduled(attempt: int, delay: float, error: Exception):
                nonlocal admitted, source_size
                admitted, source_size = False, None
                # The remote client has drained writers and removed its partial
                # file. Release the old claim before other jobs seek admission.
                record.context.update(
                    staging_size=0,
                    staging_written=0,
                    source_attempt=attempt,
                    source_retry_at=time.time() + delay,
                )
                record.context.pop("download_mode", None)
                await self.registry.update(
                    record.id,
                    phase="source_retry_wait",
                    current=0,
                    total=0,
                    error=None,
                )
                scheduler = getattr(self.remote, "scheduler", None)
                if scheduler is not None:
                    await scheduler.refresh()
                logger.info(
                    "Source retry scheduled id=%s attempt=%s/%s "
                    "error_type=%s retry_after_seconds=%.3f",
                    record.id,
                    attempt,
                    REMOTE_MAX_ATTEMPTS,
                    type(error).__name__,
                    delay,
                )

            def reserve_source(size: int, written: int) -> None:
                def publish(claim: int) -> None:
                    record.context["staging_size"] = claim

                reserve_staging(
                    self.settings,
                    self,
                    size,
                    publish,
                    exclude=record.id,
                    written=written,
                )

            def can_promote():
                if source_size is None:
                    return False
                if record.context.get("staging_size", 0) >= source_size:
                    return True
                try:
                    reserve_source(
                        source_size, record.context.get("staging_written", 0)
                    )
                except StorageUnavailable:
                    return False
                return True

            async def progress(current: int, total: int | None) -> None:
                nonlocal admitted, source_size
                observed = max(current, total or 0)
                if observed > admission_limit:
                    raise RemoteTooLarge(admission_limit, observed)
                source_size = total if total is not None else admission_limit
                record.context["staging_written"] = current
                if mode == "full":
                    size = source_size
                else:
                    # Waiting sources reserve bounded windows, rather than
                    # taking the full staging budget away from active imports.
                    headroom = current + getattr(self.remote, "chunk_size", _CHUNK_SIZE)
                    windows = (
                        headroom + WARM_STAGING_WINDOW - 1
                    ) // WARM_STAGING_WINDOW
                    size = min(source_size, max(1, windows) * WARM_STAGING_WINDOW)
                size = max(size, record.context.get("staging_size", 0))
                reservation_changed = record.context.get("staging_size") != size
                refresh_needed = not admitted or reservation_changed
                if not admitted or reservation_changed:
                    while True:
                        try:
                            reserve_source(size, current)
                            break
                        except StorageUnavailable:
                            record.context["download_mode"] = "waiting_storage"
                            await self.remote._cancelable(
                                asyncio.sleep(1), record.cancel_event
                            )
                    admitted = True
                record.context["download_mode"] = mode
                scheduler = getattr(self.remote, "scheduler", None)
                if scheduler is not None and refresh_needed:
                    await scheduler.refresh()
                await self.registry.update(
                    record.id,
                    current=current,
                    phase="downloading",
                    total=total or 0,
                    checkpoint_progress=False,
                )

            async def check_capacity(_required):
                # Payload is already included in the journal's future bytes.
                # A temporary storage loss keeps the admitted job cancellable
                # instead of converting the new per-write guard into a failure.
                while True:
                    try:
                        await self._check_capacity(download_dir)
                        break
                    except StorageUnavailable:
                        record.context["download_mode"] = "waiting_storage"
                        await self.remote._cancelable(
                            asyncio.sleep(1), record.cancel_event
                        )
                record.context["download_mode"] = mode

            async with self.background_slot():
                if record.cancel_event.is_set():
                    raise TransferCancelled("Transfer cancelled")
                result = await self.remote.download(
                    url,
                    download_dir,
                    filename=filename,
                    # This UUID directory belongs only to this unpublished URL job.
                    overwrite=True,
                    cancel_event=record.cancel_event,
                    progress=progress,
                    max_bytes=admission_limit,
                    single_threaded=bool(record.context.get("single_threaded", False)),
                    can_promote=can_promote,
                    mode_changed=mode_changed,
                    retry=retry_scheduled,
                    retry_not_before=retry_not_before,
                    check_capacity=check_capacity,
                )
            record.context.pop("source_retry_at", None)
            await self._upload_path(
                record,
                result.path,
                destination,
                result.filename,
                result.size,
            )
        except RemoteCancelled, TransferCancelled:
            await self.registry.update(
                record.id,
                status=TransferStatus.CANCELLED,
                error="Transfer cancelled",
            )
        finally:
            if record.status in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}:
                shutil.rmtree(download_dir, ignore_errors=True)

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
    ) -> TransferRecord:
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
                record.id, status=TransferStatus.RUNNING, phase="downloading"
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
        await self.registry.update(record.id, phase="queued", current=0, total=written)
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
        context = record.context
        if context.get("metadata_committed"):
            return "finish_saving"
        path = context.get("local_path")
        if path:
            try:
                data = Path(path).stat()
            except FileNotFoundError, NotADirectoryError:
                pass
            except OSError:
                return "restore_staging"
            else:
                if stat.S_ISREG(data.st_mode) and data.st_size == context.get("size"):
                    return "staged"
        if self._metadata_committed(record):
            return "finish_saving"
        parts = upload_effects(context.get("multipart_plan"))
        if parts and all(
            part.get("confirmed") or part.get("message_id") for part in parts
        ):
            return "finish_saving"
        return (
            "restore_staging"
            if context.get("send_started") or context.get("remote_message_id")
            else "original_required"
        )

    async def _refresh_interrupted_upload_recovery(
        self, record: TransferRecord
    ) -> str | None:
        context = record.context
        if (
            record.status is not TransferStatus.ERROR
            or record.requires_new_upload
            or record.phase != "interrupted"
            or context.get("kind") != "upload"
            or context.get("source_kind") not in {None, "upload"}
            or context.get("bot_source")
            or context.get("cancel_requested")
        ):
            return None
        guidance = await _worker(self._interrupted_upload_recovery, record)
        if record.context is not context or record.status is not TransferStatus.ERROR:
            return None
        if context.get("interrupted_upload_recovery") != guidance:
            context["interrupted_upload_recovery"] = guidance
            await self.registry.persist(record)
        return guidance

    async def settle_interrupted_uploads(self) -> None:
        from tgdrive.transfers.multipart_transfer import discard_upload_stage

        uploads = getattr(self, "uploads", None)
        for record in self.registry.uploads_interrupted_on_open():
            if uploads is not None and uploads.owns_interrupted(record.id):
                continue
            await self.registry.fail_interrupted_upload(record.id)
            path = record.context.get("local_path")
            if record.requires_new_upload and path:
                try:
                    await _worker(discard_upload_stage, Path(path), self.cache_dir)
                except OSError:
                    logger.warning(
                        "Could not reclaim interrupted upload staging id=%s; "
                        "check the staging drive and restart TGDrive",
                        record.id,
                    )
                    continue
            self.registry.upload_staging_reclaimed(record.id)
        if uploads is not None:
            await uploads.settle_interrupted()
        await self.registry.fail_interrupted_bot_imports()
        await self.reclaim_interrupted_bot_staging(report_failures=True)
        self._settled_startup_uploads = True

    async def reclaim_interrupted_bot_staging(
        self, *, report_failures: bool = False
    ) -> None:
        from tgdrive.telegram.shared_intake import (
            SharedIntakeError,
            purge_legacy_intake_cache,
        )
        from tgdrive.transfers.multipart_transfer import discard_upload_stage

        async with self._workspace_cleanup_lock:
            for record in self.registry.interrupted_bot_staging():
                context = record.context
                plan = context.get("bot_intake")
                cache_pending = False
                if isinstance(plan, dict) and plan.get("cache_prefix") is not None:
                    try:
                        await purge_legacy_intake_cache(self.pool, record, plan)
                    except OSError, SharedIntakeError:
                        cache_pending = True
                        if report_failures:
                            logger.warning(
                                "Could not reclaim interrupted bot cache id=%s; "
                                "TGDrive will retry local cleanup",
                                record.id,
                            )
                    else:
                        plan.pop("cache_prefix")
                directory = self.cache_dir / "bot-imports"
                stored = context.get("local_path")
                if isinstance(stored, str):
                    name = Path(stored).name
                    target = directory / name
                    # Legacy bot receipts have only the path and the first half
                    # of the operation identifier.
                    if not (
                        target == Path(stored)
                        and re.fullmatch(r"[0-9a-f]{64}\.part", name)
                        and record.id == name[:32]
                        and context.get("bot_operation_id", name[:-5]) == name[:-5]
                    ):
                        if report_failures:
                            logger.warning(
                                "Invalid interrupted bot staging id=%s", record.id
                            )
                        continue
                    try:
                        if await _worker(directory.is_symlink):
                            raise OSError("Bot staging root is a symlink")
                        await _worker(discard_upload_stage, target, self.cache_dir)
                    except OSError:
                        if report_failures:
                            logger.warning(
                                "Could not reclaim interrupted bot staging id=%s; "
                                "TGDrive will retry cleanup",
                                record.id,
                            )
                        continue
                changed = False
                for key in ("local_path", "staging_size", "staging_written"):
                    if key in context:
                        context.pop(key)
                        changed = True
                if not cache_pending:
                    context.pop("interrupted_bot_cleanup_pending")
                    changed = True
                if changed:
                    await self.registry.persist(record)

    @staticmethod
    def _discard_interrupted_workspace(directory: Path) -> None:
        if directory.parent.resolve() != directory.parent:
            raise OSError("Transfer staging root is a symlink")
        if directory.is_symlink():
            directory.unlink(missing_ok=True)
            return
        with suppress(FileNotFoundError):
            if directory.parent.name == "torrents":
                from tgdrive.transfers.torrent import lock_torrent_workspace

                with lock_torrent_workspace(directory):
                    shutil.rmtree(directory)
            else:
                shutil.rmtree(directory)

    async def settle_interrupted_workspace_jobs(self) -> None:
        await self.registry.fail_interrupted_workspace_jobs()
        await self.reclaim_interrupted_workspace_staging(report_failures=True)

    async def reclaim_interrupted_workspace_staging(
        self, *, report_failures: bool = False
    ) -> None:
        async with self._workspace_cleanup_lock:
            for record in self.registry.interrupted_workspace_staging():
                context = record.context
                identity = record.workspace_parent_id or record.id
                kind = record.workspace_job_kind
                if kind is None:
                    continue
                area = {"torrent": "torrents", "remote": "remote"}.get(kind, "archives")
                # Only delete the job-owned workspace. Journaled paths can be stale.
                if not isinstance(identity, str) or not re.fullmatch(
                    r"[A-Za-z0-9_-]{24}", identity
                ):
                    if report_failures:
                        logger.warning(
                            "Invalid interrupted transfer staging id=%s", record.id
                        )
                    continue
                directory = self.cache_dir / area / identity
                had_local_path = context.pop("local_path", None) is not None
                try:
                    await _worker(self._discard_interrupted_workspace, directory)
                except OSError:
                    if report_failures:
                        logger.warning(
                            "Could not reclaim interrupted transfer staging id=%s; "
                            "TGDrive will retry cleanup",
                            record.id,
                        )
                    if had_local_path or context.get("staging_directory") != str(
                        directory
                    ):
                        context["staging_directory"] = str(directory)
                        await self.registry.persist(record)
                else:
                    for key in (
                        "interrupted_workspace_cleanup_pending",
                        "interrupted_import_cleanup_pending",
                        "staging_directory",
                        "staging_size",
                        "staging_written",
                    ):
                        context.pop(key, None)
                    await self.registry.persist(record)

    async def recover(self) -> None:
        if not self._settled_startup_uploads:
            await self.settle_interrupted_uploads()
        await self.settle_interrupted_workspace_jobs()
        await self.registry.fail_interrupted_jobs()
        for record in self.registry.list():
            await self._refresh_interrupted_upload_recovery(record)
        # Failed rows do not spawn automatically, but their provider cooldowns
        # still constrain every new upload after a process restart.
        await restore_telegram_cooldowns(self.pool, self.registry.list())
        intents = await asyncio.to_thread(self.store.pending_deletions)
        pending_deletions = []
        for intent in intents:
            if intent["state"] == "pending":
                pending_deletions.append(intent)
                continue
            # The catalog can have recorded a backup failure just before the
            # transfer worker stopped. Keep that result visible until manual retry.
            try:
                record = self.registry.get(intent["id"])
            except KeyError:
                continue
            if not record.terminal:
                reason = intent["error"]
                await self.registry.update(
                    record.id,
                    status=TransferStatus.ERROR,
                    error=(
                        reason
                        if reason and not reason.isidentifier()
                        else "Deletion could not finish. "
                        "Check Channel Backup and retry."
                    ),
                )
        restart_jobs = [
            row
            for row in self.registry.list()
            if row.status is TransferStatus.ERROR
            and row.context.get("restart_retryable") is True
            and not row.bot_import
            and not row.bot_intake_copy_uncertain
            and row.workspace_job_kind is None
            and row.context.get("kind") == "upload"
            and not row.context.get("cancel_requested")
        ]
        if (
            pending_deletions
            or restart_jobs
            or any(not row.terminal for row in self.registry.list())
        ):
            await self._verify_lineage()
        for record in restart_jobs:
            await self.registry.retry(record.id)
        for intent in pending_deletions:
            try:
                record = self.registry.get(intent["id"])
            except KeyError:
                # The catalog already accepted this deletion. A full transfer
                # journal cannot revoke its acceptance or keep the root hidden forever.
                await self._register_deletion(intent, recovering=True)
            else:
                if record.status in {TransferStatus.ERROR, TransferStatus.CANCELLED}:
                    await self.registry.retry(record.id)
        active_deletions = {intent["id"] for intent in intents}
        for record in self.registry.list():
            if (
                record.status in {TransferStatus.ERROR, TransferStatus.CANCELLED}
                and record.context.get("kind") == "delete"
                and record.id not in active_deletions
            ):
                completed = await asyncio.to_thread(
                    self.store.deletion_intent, record.id, include_completed=True
                )
                if completed is not None and completed["state"] == "completed":
                    await self.registry.acknowledge_deletion(record.id)
            elif not record.terminal and (record.task is None or record.task.done()):
                await self._resume(record)

    @journalled
    async def cancel_job(self, job_id: str) -> TransferRecord:
        record = self.registry.get(job_id)
        if record.requires_new_upload:
            return record
        if record.status not in {
            TransferStatus.COMPLETED,
            TransferStatus.CANCELLED,
        } and self._metadata_committed(record):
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

                await asyncio.to_thread(discard)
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
        if context.get("source_kind") in {"archive", "extract", "pdf_password"}:
            from tgdrive.transfers.archives import spawn_archive

            spawn_archive(
                self, record, password=archive_password, new_password=new_password
            )
            return
        if context.get("kind") == "torrent":
            task = self.registry.spawn(record.id, self._torrent_pipeline)
            task.add_done_callback(lambda _: self._discard_torrent_stage(record))
        elif self._metadata_committed(record):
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
            self.registry.spawn(
                record.id,
                lambda item: self._remote_pipeline(
                    item,
                    url=context["url"],
                    destination=context["destination"],
                    filename=context.get("name"),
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

    def _metadata_committed(self, record: TransferRecord) -> bool:
        operation_id = (
            record.context.get("bot_operation_id", record.id)
            if record.context.get("bot_encrypt") is False
            else record.id
        )
        return bool(
            record.context.get("metadata_committed")
            or self.store.has_file_operation(operation_id)
        )

    async def _protect_committed_upload(
        self, record: TransferRecord, size: int
    ) -> None:
        """Finish only the durable catalog checkpoint, never another media send."""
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
        await self.registry.persist(record)
        await self.registry.update(
            record.id,
            status=TransferStatus.RUNNING,
            phase="finalizing",
            current=size,
            total=size,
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
            await self.registry.persist(record)
            break
        await self.registry.update(
            record.id,
            status=TransferStatus.COMPLETED,
            phase="completed",
            current=size,
            total=size,
        )

    async def _upload_path(
        self,
        record: TransferRecord,
        local_path: Path,
        destination: str,
        file_name: str,
        size: int,
    ) -> None:
        if self._metadata_committed(record):
            await self._protect_committed_upload(record, size)
            await asyncio.to_thread(local_path.unlink, missing_ok=True)
            from tgdrive.transfers.multipart_transfer import discard_upload_images

            await asyncio.to_thread(discard_upload_images, local_path)
            uploads = getattr(self, "uploads", None)
            if uploads is not None:
                await asyncio.to_thread(uploads.release, record.id)
            return
        context = record.context
        if "multipart_plan" not in context and (
            context.get("send_started") or context.get("remote_message_id")
        ):
            raise TransferError(
                "A dispatched upload is missing its part journal. "
                "Preserve the staged file and inspect the transfer before retrying."
            )
        from tgdrive.transfers.multipart_transfer import upload_multipart

        async with self.background_slot():
            with media_priority.set("preload"):
                await upload_multipart(
                    self, record, local_path, destination, file_name, size
                )

    async def _register_deletion(
        self, intent: dict[str, Any], *, recovering: bool = False
    ) -> TransferRecord:
        try:
            return self.registry.get(intent["id"])
        except KeyError:
            item = await asyncio.to_thread(self.store.validate_deletion, intent["path"])
        return await self.registry.create(
            "deleting",
            total=intent.get("message_count", len(intent["message_ids"])),
            transfer_id=intent["id"],
            restoring_deletion=recovering,
            context={
                "kind": "delete",
                "deletion_id": intent["id"],
                "name": item["name"],
            },
        )

    async def start_deletion(self, path: str) -> TransferRecord:
        return (await self.start_deletions([path], report_partial=False))[0]

    @journalled
    async def start_deletions(
        self, paths: list[str], *, report_partial: bool = True
    ) -> list[TransferRecord]:
        records = []
        protect = getattr(self, "_ensure_replica", None)
        protection = None

        async def protect_batch():
            nonlocal protection
            if protect is None:
                return
            if protection is None:
                protection = asyncio.create_task(protect())
            await protection

        try:
            for path in paths:
                intent = await asyncio.to_thread(
                    self.store.begin_deletion,
                    path,
                    channel_id=self.settings.storage_channel,
                )
                try:
                    record = await self._register_deletion(intent)
                except Exception as exc:
                    try:
                        self.registry.get(intent["id"])
                    except KeyError:
                        await asyncio.to_thread(
                            self.store.fail_deletion, intent["id"], type(exc).__name__
                        )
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
                    self.registry.spawn(
                        record.id,
                        lambda item: self._delete_intent(
                            item, protect=protect_batch if protect else None
                        ),
                    )
        return records

    async def _delete_intent(
        self,
        record: TransferRecord,
        *,
        protect: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        intent = None
        try:
            intent = await asyncio.to_thread(
                self.store.deletion_intent, record.context["deletion_id"]
            )
            if intent is None:
                await self.registry.acknowledge_deletion(record.id)
                return
            await self._verify_lineage(record)
            protect = protect or self._ensure_replica
            if protect is not None:
                await self.registry.update(record.id, phase="checking_backup")
                try:
                    await protect()
                except Exception as exc:
                    reason = (
                        str(exc)
                        if isinstance(exc, (SettingsProblem, BackupError))
                        else "Backup protection could not be verified. "
                        "Check Channel Backup and retry permanent deletion."
                    )
                    raise TransferError(reason) from exc
            await self.registry.update(
                record.id, status=TransferStatus.RUNNING, phase="deleting"
            )
            prefix = intent["path"].rstrip("/")
            for other in self.registry.list():
                destination = self._destination_path(other)
                if other.id == record.id or not (
                    destination == prefix or destination.startswith(prefix + "/")
                ):
                    continue
                if other.status in {
                    TransferStatus.COMPLETED,
                    TransferStatus.CANCELLED,
                } or (
                    other.status is TransferStatus.ERROR
                    and other.ordinary_upload
                    and other.requires_new_upload
                ):
                    continue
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
            await self._verify_lineage(record)
            record.context["deletion_cleanup_started"] = True
            await self.registry.update(record.id, phase="deleting")
            options = {"return_messages": False} if "message_count" in intent else {}
            await _worker(self.store.finish_deletion, intent["id"], **options)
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

    async def delete_telegram_messages(self, message_ids: list[int]) -> None:
        if not message_ids:
            return
        async with self.pool.lease() as client:
            for start in range(0, len(message_ids), 100):
                await self._verify_lineage()
                delete = getattr(client, "delete_messages", None)
                if not callable(delete):
                    raise RuntimeError("Telegram client cannot delete messages")
                pending = delete(
                    self.settings.storage_channel,
                    message_ids[start : start + 100],
                )
                if not inspect.isawaitable(pending):
                    raise TypeError("Message deletion must be asynchronous")
                await pending

    async def close(self) -> None:
        await self.registry.shutdown()
        await self.remote.close()

"""Remote HTTP(S) URL import pipeline behind the manager seam."""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.core.security import safe_name
from tgdrive.telegram.client_pool import current_upload_limit
from tgdrive.transfers.remote import (
    REMOTE_MAX_ATTEMPTS,
    RemoteCancelled,
    RemoteTooLarge,
)
from tgdrive.transfers.staging import (
    StorageUnavailable,
    check_staging,
    reserve_staging,
)
from tgdrive.transfers.tasks import TransferRecord, TransferStatus

if TYPE_CHECKING:
    from tgdrive.transfers.manager import TransferManager

logger = logging.getLogger(__name__)
_worker = owned_worker
_CHUNK_SIZE = 1024 * 1024


@journalled
async def start_remote(
    manager: TransferManager,
    *,
    url: str,
    destination: str,
    filename: str | None,
    single_threaded: bool = False,
) -> TransferRecord:
    if manager._check_upload_allowed is not None:
        await _worker(manager._check_upload_allowed)
    binding = await _worker(manager.store.upload_destination, destination)
    destination = binding["path"]
    record = await manager.registry.create(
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
    manager.registry.spawn(
        record.id,
        lambda transfer: manager._remote_pipeline(
            transfer,
            url=url,
            destination=destination,
            filename=safe_name(filename) if filename else None,
        ),
    )
    return record


async def run_remote_pipeline(
    manager: TransferManager,
    record: TransferRecord,
    *,
    url: str,
    destination: str,
    filename: str | None,
) -> None:
    from tgdrive.transfers.manager import TransferCancelled

    download_dir = manager.cache_dir / "remote" / record.id
    try:
        context = record.context
        if context.get("local_path") and context.get("size"):
            # An automatic retry after the download only repeats the upload.
            await manager._upload_path(
                record,
                Path(context["local_path"]),
                context["destination"],
                context["name"],
                context["size"],
            )
            return
        destination = await manager._check_destination_or_cancel(record, destination)
        if record.cancel_event.is_set():
            raise TransferCancelled("Transfer destination is unavailable")
        from tgdrive.transfers.remote_scheduler import WARM_STAGING_WINDOW

        admission_limit = await current_upload_limit(manager.settings, manager.pool)
        if manager._check_upload_allowed is not None:
            await _worker(manager._check_upload_allowed)
        retry_not_before = record.context.get("source_retry_at", 0)
        record.context["source_attempt"] = 1
        await manager.registry.update(
            record.id,
            status=TransferStatus.RUNNING,
            phase="source_retry_wait"
            if retry_not_before > time.time()
            else "checking_source",
        )
        admitted = False
        source_size = None
        mode = "full"
        background = getattr(getattr(manager, "pool", None), "background", None)
        background_line = (
            manager.remote.scheduler.background_line(background)
            if background is not None
            else None
        )
        background_held = False

        def release_background() -> bool:
            nonlocal background_held
            if background_held and background is not None:
                background_held = False
                background.release()
                return True
            return False

        async def mode_changed(value):
            nonlocal mode
            mode = value
            record.context["download_mode"] = value
            if value == "queued" and record.phase == "source_retry_wait":
                record.context.pop("source_retry_at", None)
                await manager.registry.update(
                    record.id, phase="checking_source", error=None
                )

        async def retry_scheduled(attempt: int, delay: float, error: Exception):
            nonlocal admitted, source_size
            admitted, source_size = False, None
            release_background()
            # The remote client has drained writers and removed its partial
            # file. Release the old claim before other jobs seek admission.
            record.context.update(
                staging_size=0,
                staging_written=0,
                source_attempt=attempt,
                source_retry_at=time.time() + delay,
            )
            record.context.pop("download_mode", None)
            await manager.registry.update(
                record.id,
                phase="source_retry_wait",
                current=0,
                total=0,
                error=None,
            )
            scheduler = getattr(manager.remote, "scheduler", None)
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
                manager.settings,
                manager,
                size,
                publish,
                exclude=record.id,
                written=written,
            )

        def can_promote() -> bool | None:
            nonlocal background_held
            if source_size is None:
                return False
            written = record.context.get("staging_written", 0)
            unclaimed = record.context.get("staging_size", 0) < source_size
            try:
                if background_line is not None and not background_held:
                    if unclaimed:
                        # Only check: a job still waiting for a slot must not
                        # hold storage that active imports could use.
                        check_staging(
                            manager.settings,
                            manager,
                            source_size,
                            exclude=record.id,
                            written=written,
                        )
                    if not background_line.take():
                        return None
                    background_held = True
                if unclaimed:
                    reserve_source(source_size, written)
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
                headroom = current + getattr(manager.remote, "chunk_size", _CHUNK_SIZE)
                windows = (headroom + WARM_STAGING_WINDOW - 1) // WARM_STAGING_WINDOW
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
                        await manager.remote._cancelable(
                            asyncio.sleep(1), record.cancel_event
                        )
                admitted = True
            record.context["download_mode"] = mode
            scheduler = getattr(manager.remote, "scheduler", None)
            if scheduler is not None and refresh_needed:
                await scheduler.refresh()
            await manager.registry.update(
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
                    await manager._check_capacity(download_dir)
                    break
                except StorageUnavailable:
                    record.context["download_mode"] = "waiting_storage"
                    await manager.remote._cancelable(
                        asyncio.sleep(1), record.cancel_event
                    )
            record.context["download_mode"] = mode

        if record.cancel_event.is_set():
            raise TransferCancelled("Transfer cancelled")
        try:
            result = await manager.remote.download(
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
        finally:
            released = release_background()
            if released:
                scheduler = getattr(manager.remote, "scheduler", None)
                if scheduler is not None:
                    await scheduler.refresh()
        record.context.pop("source_retry_at", None)
        await manager._upload_path(
            record,
            result.path,
            destination,
            result.filename,
            result.size,
        )
    except RemoteCancelled, TransferCancelled:
        await manager.registry.update(
            record.id,
            status=TransferStatus.CANCELLED,
            error="Transfer cancelled",
        )
    finally:
        if record.status in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}:
            shutil.rmtree(download_dir, ignore_errors=True)

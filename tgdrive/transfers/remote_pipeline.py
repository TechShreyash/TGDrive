"""Remote HTTP(S) URL import pipeline behind the manager seam."""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.core.security import safe_name
from tgdrive.telegram.client_pool import current_upload_limit
from tgdrive.transfers.remote import (
    REMOTE_MAX_ATTEMPTS,
    RemoteCancelled,
    RemoteError,
    RemoteTooLarge,
    safe_filename,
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
# Storage claimed ahead for a source that does not state its size.
STAGING_STEP = 256 * 1024 * 1024
STUCK_SECONDS = 600.0


def _all_waiting(manager: TransferManager) -> bool:
    """Whether every job that holds staged space waits for more of it."""
    return all(
        job.context.get("download_mode") == "waiting_storage"
        for job in manager.registry.list()
        if not job.terminal and job.context.get("staging_size")
    )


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
    record = await manager.registry.create(
        "checking_source",
        context=url_import_context(
            binding, url, filename=filename, single_threaded=single_threaded
        ),
    )
    spawn_url_import(manager, record)
    return record


def url_import_context(
    binding: dict[str, str],
    url: str,
    *,
    filename: str | None = None,
    single_threaded: bool = False,
) -> dict[str, Any]:
    return dict(
        kind="remote",
        source_kind="remote",
        url=url,
        destination=binding["path"],
        destination_id=binding["id"],
        # A name from the link is shown until the source gives the real one.
        name=safe_name(filename)
        if filename
        else safe_filename(None, url, fallback="URL import"),
        name_from_source=not filename,
        single_threaded=single_threaded,
    )


def spawn_url_import(manager: TransferManager, record: TransferRecord) -> None:
    context = record.context
    manager.registry.spawn(
        record.id,
        lambda transfer: manager._remote_pipeline(
            transfer,
            url=context["url"],
            destination=context["destination"],
            filename=chosen_name(context),
        ),
    )


def chosen_name(context: dict[str, Any]) -> str | None:
    """The name that the owner gave this import, if any."""
    return None if context.get("name_from_source") else context.get("name")


async def run_remote_pipeline(
    manager: TransferManager,
    record: TransferRecord,
    *,
    url: str,
    destination: str,
    filename: str | None,
) -> None:
    from tgdrive.transfers.manager import TransferCancelled
    from tgdrive.transfers.multipart_transfer import DESTINATION_RECHECK_SECONDS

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
        if time.time() - record.created_at > DESTINATION_RECHECK_SECONDS:
            # Otherwise it was checked a moment ago, and it is before each send.
            destination = await manager._check_destination_or_cancel(
                record, destination
            )
        if record.cancel_event.is_set():
            raise TransferCancelled("Transfer destination is unavailable")
        from tgdrive.transfers.remote_scheduler import WARM_STAGING_WINDOW

        chunk_size = getattr(manager.remote, "chunk_size", _CHUNK_SIZE)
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
            # A restart ends an unfinished import in any phase. The first bytes
            # save this together with the name and size from the source.
            save=False,
        )
        admitted = False
        headers_received = False
        # None after headers means that the source did not state its size.
        source_size: int | None = None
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

        async def retry_scheduled(
            attempt: int, delay: float, error: Exception, kept: int
        ):
            nonlocal admitted, headers_received, source_size
            release_background()
            if not kept:
                # The remote client has drained writers and removed its partial
                # file. Release the old claim before other jobs seek admission.
                admitted, headers_received, source_size = False, False, None
                record.context.update(staging_size=0, staging_written=0)
            record.context.update(
                source_attempt=attempt,
                source_retry_at=time.time() + delay,
            )
            record.context.pop("download_mode", None)
            await manager.registry.update(
                record.id,
                phase="source_retry_wait",
                current=kept,
                total=source_size or 0,
                error=None,
            )
            scheduler = getattr(manager.remote, "scheduler", None)
            if scheduler is not None:
                await scheduler.refresh()
            logger.info(
                "Source retry scheduled id=%s attempt=%s/%s "
                "error_type=%s retry_after_seconds=%.3f kept_bytes=%s",
                record.id,
                attempt,
                REMOTE_MAX_ATTEMPTS,
                type(error).__name__,
                delay,
                kept,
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

        def window(written: int, step: int) -> int:
            """Whole steps that cover what is written plus the next chunk."""
            limit = source_size if source_size is not None else admission_limit
            return min(limit, (written + chunk_size + step - 1) // step * step)

        def full_claims(written: int) -> list[int]:
            """Claims to try, best first. Only a stated size is claimed at once."""
            if source_size is not None:
                return [source_size]
            return [
                window(written, STAGING_STEP),
                window(written, WARM_STAGING_WINDOW),
            ]

        def claims(written: int) -> list[int]:
            if mode == "full":
                return full_claims(written)
            # Waiting sources reserve bounded windows, rather than taking the
            # full staging budget away from active imports.
            return [window(written, WARM_STAGING_WINDOW)]

        def promote(size: int, written: int) -> bool | None:
            nonlocal background_held
            unclaimed = record.context.get("staging_size", 0) < size
            if background_line is not None and not background_held:
                if unclaimed:
                    # Only check: a job still waiting for a slot must not
                    # hold storage that active imports could use.
                    check_staging(
                        manager.settings,
                        manager,
                        size,
                        exclude=record.id,
                        written=written,
                    )
                if not background_line.take():
                    return None
                background_held = True
            if unclaimed:
                reserve_source(size, written)
            return True

        def can_promote() -> bool | None:
            if not headers_received:
                return False
            written = record.context.get("staging_written", 0)
            for size in full_claims(written):
                with suppress(StorageUnavailable):
                    return promote(size, written)
            return False

        async def claim_storage(written: int) -> None:
            stuck_since = None
            while True:
                for size in claims(written):
                    with suppress(StorageUnavailable):
                        reserve_source(size, written)
                        return
                record.context["download_mode"] = "waiting_storage"
                if source_size is None and written and _all_waiting(manager):
                    # Growing downloads that wait for each other never finish.
                    stuck_since = stuck_since or time.monotonic()
                    if time.monotonic() - stuck_since >= STUCK_SECONDS:
                        raise RemoteError(
                            "Temporary storage stayed full. Finish or cancel other "
                            "transfers, then retry."
                        )
                else:
                    stuck_since = None
                await manager.remote._cancelable(asyncio.sleep(1), record.cancel_event)

        async def progress(current: int, total: int | None) -> None:
            nonlocal admitted, headers_received, source_size
            observed = max(current, total or 0)
            if observed > admission_limit:
                raise RemoteTooLarge(admission_limit, observed)
            headers_received, source_size = True, total
            record.context["staging_written"] = current
            claimed = record.context.get("staging_size", 0)
            refresh_needed = not admitted or claimed < claims(current)[-1]
            if refresh_needed:
                await claim_storage(current)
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

        def source_named(name: str) -> None:
            # The first progress report saves it together with the new phase.
            record.context["name"] = name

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
                named=source_named,
            )
        finally:
            released = release_background()
            if released:
                scheduler = getattr(manager.remote, "scheduler", None)
                if scheduler is not None:
                    await scheduler.refresh()
        # A source without a stated size claimed more than it needed.
        record.context.update(staging_size=result.size, staging_written=result.size)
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

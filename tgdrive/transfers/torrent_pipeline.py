"""Torrent import pipeline using the shared workspace runner seam."""

from __future__ import annotations

import asyncio
import stat
import time
from collections.abc import Iterable
from contextlib import suppress
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from tgdrive.core import helper_memory, sizing
from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.telegram.client_pool import current_upload_limit
from tgdrive.transfers.remote import RemoteCancelled, RemoteTooLarge
from tgdrive.transfers.staging import (
    StorageUnavailable,
    check_staging,
    reserve_staging,
)
from tgdrive.transfers.tasks import TransferRecord, TransferStatus
from tgdrive.transfers.worker_process import job_memory

if TYPE_CHECKING:
    from tgdrive.transfers.manager import TransferManager

_worker = owned_worker


# Seconds to wait after each stall in a row; the last one repeats.
STALL_WAITS = (300, 900, 3600)
STALL_GIVE_UP_SECONDS = 24 * 3600


class AwaitingFileChoice(Exception):
    """A torrent paused after metadata until the owner chooses its files."""


def _allocated_bytes(directory: Path, files: list[dict[str, Any]]) -> int:
    """Bytes that the staged pieces of these files already use on disk."""
    from tgdrive.transfers.manager import TransferError
    from tgdrive.transfers.torrent import staged_path

    root = directory.resolve()
    written = 0
    for file in files:
        relative = staged_path(file["path"])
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
        written += min(file["size"], allocated)
    return written


def _chosen_indexes(context: dict[str, Any]) -> Iterable[int]:
    files = context["torrent_manifest"]["files"]
    return context.get("torrent_selection") or range(len(files))


def _chosen_files(context: dict[str, Any]) -> list[dict[str, Any]]:
    files = context["torrent_manifest"]["files"]
    return [files[index] for index in _chosen_indexes(context)]


@journalled
async def start_torrent(
    manager: TransferManager,
    *,
    source: str,
    destination: str,
    select_files: bool = False,
) -> TransferRecord:
    from tgdrive.transfers.torrent import validate_source

    validate_source(source)
    require_engine()
    if manager._check_upload_allowed is not None:
        await _worker(manager._check_upload_allowed)
    binding = await _worker(manager.store.upload_destination, destination)
    record = await manager.registry.create(
        "torrent_metadata",
        context=torrent_context(binding, source, select_files=select_files),
    )
    spawn_torrent(manager, record)
    return record


def require_engine() -> None:
    from tgdrive.transfers.torrent import TorrentError, available

    if not available():
        raise TorrentError(
            "Torrent imports need aria2c on the server. "
            "Install aria2 or update the TGDrive Docker image."
        )


def torrent_context(
    binding: dict[str, str], source: str, *, select_files: bool
) -> dict[str, Any]:
    return dict(
        kind="torrent",
        source_kind="torrent",
        source=source,
        name="Torrent import",
        destination=binding["path"],
        destination_id=binding["id"],
        select_files=select_files,
    )


def spawn_torrent(manager: TransferManager, record: TransferRecord) -> None:
    task = manager.registry.spawn(record.id, manager._torrent_pipeline)
    task.add_done_callback(lambda _: discard_torrent_stage(manager, record))


async def run_torrent_pipeline(
    manager: TransferManager, record: TransferRecord
) -> None:
    from tgdrive.transfers.manager import TransferCancelled, TransferError
    from tgdrive.transfers.torrent import (
        METADATA_MAX_ATTEMPTS,
        TORRENT_MAX_ATTEMPTS,
        TorrentCancelled,
        TorrentMetadataTimeout,
        TorrentStalled,
        TorrentTransportError,
        download_torrent,
        staged_path,
    )

    context = record.context
    directory = manager.cache_dir / "torrents" / record.id
    context["staging_directory"] = str(directory)
    port = getattr(manager.settings, "torrent_port", None)
    peer_port = {} if port is None else {"port": port}
    try:
        destination = await manager._check_destination_or_cancel(
            record, context["destination"]
        )
        if record.cancel_event.is_set():
            raise TransferCancelled("Transfer destination is unavailable")
        if manager._check_upload_allowed is not None:
            await _worker(manager._check_upload_allowed)
        await manager.registry.update(
            record.id, status=TransferStatus.QUEUED, phase="torrent_metadata"
        )
        if not context.get("torrent_downloaded"):
            limit = await current_upload_limit(manager.settings, manager.pool)
            retained_written = received = stalls = 0
            received_at = time.time()

            async def admit(manifest):
                nonlocal retained_written
                saved = dict(
                    name=manifest.name,
                    files=[
                        dict(path=file.path, size=file.size) for file in manifest.files
                    ],
                    total_size=manifest.total_size,
                    is_folder=manifest.is_folder,
                    info_hash=manifest.info_hash,
                )
                if context.get("torrent_manifest", saved) != saved:
                    raise TransferError("Torrent metadata changed. Start a new import.")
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
                    raise AwaitingFileChoice
                chosen = [
                    manifest.files[index]
                    for index in (
                        range(len(manifest.files)) if selection is None else selection
                    )
                ]
                if any(file.size > limit for file in chosen):
                    raise RemoteTooLarge(limit)
                chosen_size = sum(file.size for file in chosen)

                retained_written = await asyncio.to_thread(
                    _allocated_bytes,
                    directory,
                    [dict(path=file.path, size=file.size) for file in chosen],
                )
                reserve_staging(
                    manager.settings,
                    manager,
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
                await manager.registry.update(
                    record.id,
                    phase="downloading",
                    current=0,
                    total=chosen_size,
                )
                return selection

            async def progress(current, total):
                nonlocal received, received_at, stalls
                if current > received:
                    received, received_at, stalls = current, time.time(), 0
                # Hash verification can report zero while retained bytes
                # occupy disk.
                context["staging_written"] = max(retained_written, current)
                check_staging(
                    manager.settings,
                    manager,
                    context["staging_size"],
                    exclude=record.id,
                    written=context["staging_written"],
                )
                await manager.registry.update(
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
                    await manager.registry.update(
                        record.id,
                        status=TransferStatus.QUEUED,
                        phase="source_retry_wait",
                    )
                    await manager.remote._wait_for_retry(remaining, record.cancel_event)
                context.pop("source_retry_at", None)
                context.pop("source_stalled", None)
                try:
                    async with (
                        manager._torrent_slots,
                        job_memory(
                            manager,
                            record,
                            helper_memory.torrents,
                            sizing.current().bytes_for_a_torrent,
                            # The owner's number of transfers wins.
                            budgeted=manager.settings.max_concurrent_transfers is None,
                        ),
                        manager.background_slot(),
                    ):
                        if record.cancel_event.is_set():
                            raise TransferCancelled("Transfer cancelled")
                        await manager.registry.update(
                            record.id,
                            status=TransferStatus.RUNNING,
                            phase="torrent_metadata",
                        )
                        await download_torrent(
                            context["source"],
                            directory,
                            remote=manager.remote,
                            cancel_event=record.cancel_event,
                            progress=progress,
                            admit=admit,
                            check_capacity=lambda required: manager._check_capacity(
                                directory, required
                            ),
                            **peer_port,
                        )
                    break
                except TorrentTransportError as error:
                    attempt = context.get("source_attempt", 1)
                    if attempt >= (
                        METADATA_MAX_ATTEMPTS
                        if isinstance(error, TorrentMetadataTimeout)
                        else TORRENT_MAX_ATTEMPTS
                    ):
                        raise
                    context.update(
                        source_attempt=attempt + 1,
                        source_retry_at=time.time() + 15 * 2 ** (attempt - 1),
                    )
                except (TorrentStalled, StorageUnavailable) as error:
                    if isinstance(error, StorageUnavailable) and not stalls:
                        raise
                    if time.time() - received_at >= STALL_GIVE_UP_SECONDS:
                        raise TransferError(
                            "No peer sent new data for 24 hours. "
                            "Check the source and retry."
                        ) from error
                    # Another job can use the slot and the space not yet written.
                    written = await asyncio.to_thread(
                        _allocated_bytes, directory, _chosen_files(context)
                    )
                    context.update(
                        staging_size=written,
                        staging_written=written,
                        source_stalled=True,
                        source_retry_at=time.time()
                        + STALL_WAITS[min(stalls, len(STALL_WAITS) - 1)],
                    )
                    stalls += 1
                await manager.registry.update(
                    record.id,
                    status=TransferStatus.QUEUED,
                    phase="source_retry_wait",
                )
            context["torrent_downloaded"] = True
            await manager.registry.persist(record)
        manifest = context["torrent_manifest"]
        indexes = _chosen_indexes(context)
        files = {index: manifest["files"][index] for index in indexes}
        selected_size = sum(file["size"] for file in files.values())
        if manifest["is_folder"]:
            tree = context.get("torrent_tree")
            if tree is None:
                folders = set()
                for file in files.values():
                    parts = PurePosixPath(file["path"]).parts[1:-1]
                    folders.update(parts[:depth] for depth in range(1, len(parts) + 1))
                tree = await asyncio.to_thread(
                    manager.store.prepare_folder_tree,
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
                await manager.registry.persist(record)
        else:
            tree = None
        await manager.registry.update(
            record.id,
            status=TransferStatus.RUNNING,
            phase="torrent_uploading",
            current=0,
            total=selected_size,
        )
        from tgdrive.transfers.workspace_runner import (
            WorkspaceChildren,
            WorkspaceChildRunner,
            WorkspaceChildSpec,
            WorkspaceFile,
            frees_staging,
        )

        completed = context.setdefault("torrent_completed", [])
        uploaded_total = sum(manifest["files"][i]["size"] for i in completed)

        def workspace_file(index: int, file: dict[str, Any]) -> WorkspaceFile:
            path = PurePosixPath(file["path"])
            return WorkspaceFile(
                index=index,
                folder=tree["folders"]["/".join(path.parts[1:-1])]
                if tree
                else destination,
                name=path.name,
                size=file["size"],
                local_path=directory / staged_path(file["path"]),
            )

        done = set(completed)
        children = WorkspaceChildren(
            manager,
            record,
            "torrent",
            (
                workspace_file(index, file)
                for index, file in files.items()
                if index not in done
            ),
        )

        specs = [
            WorkspaceChildSpec(
                index=index,
                size=file["size"],
                resolve_child=partial(children.get, index),
                on_complete=frees_staging(context),
                missing_error="A torrent file could not be uploaded",
            )
            for index, file in files.items()
        ]
        await WorkspaceChildRunner(
            manager,
            record,
            specs,
            completed=completed,
            initial_completed_bytes=uploaded_total,
            resume_child=manager._resume,
            directory=directory,
        ).run()
        await manager.registry.update(
            record.id,
            status=TransferStatus.COMPLETED,
            phase="completed",
            current=selected_size,
            total=selected_size,
        )
    except AwaitingFileChoice:
        manifest = context["torrent_manifest"]
        await manager.registry.update(
            record.id,
            status=TransferStatus.QUEUED,
            phase="torrent_select",
            current=0,
            total=manifest["total_size"],
        )
        await manager.registry.persist(record)
    except TorrentCancelled, RemoteCancelled, TransferCancelled:
        record.cancel_event.set()
        await manager.registry.update(
            record.id,
            status=TransferStatus.CANCELLED,
            phase="cancelled",
            error="Transfer cancelled",
        )
    finally:
        if record.cancel_event.is_set():
            await cancel_torrent_children(manager, record)
        if record.status in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}:
            await discard_torrent_stage_async(manager, record)


async def select_torrent_files(
    manager: TransferManager, job_id: str, indexes: list[int]
) -> TransferRecord:
    """Record the owner's file choice for a paused torrent, then continue it."""
    record = manager.registry.get(job_id)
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
    await manager.registry.persist(record)
    if record.task is not None and not record.task.done():
        # The pause is recorded just before its task returns.
        await asyncio.shield(record.task)
    await manager._resume(record)
    return record


async def cancel_torrent_children(
    manager: TransferManager, record: TransferRecord
) -> None:
    from tgdrive.transfers.manager import BackupPending

    pending = []
    for child in manager.registry.list():
        if child.context.get("torrent_parent_id") != record.id or child.status in {
            TransferStatus.COMPLETED,
            TransferStatus.CANCELLED,
        }:
            continue
        try:
            await manager.cancel_job(child.id)
        except BackupPending:
            if child.status is TransferStatus.ERROR:
                await manager.retry_job(child.id)
        if child.task is not None and not child.task.done():
            child.task.add_done_callback(
                lambda _, parent=record: discard_torrent_stage(manager, parent)
            )
            pending.append(child.task)
    if pending:
        await asyncio.shield(asyncio.gather(*pending, return_exceptions=True))


def torrent_stage_removable(manager: TransferManager, record: TransferRecord) -> bool:
    if record.status not in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}:
        return False
    return not any(
        child.workspace_parent_id == record.id
        and child.workspace_job_kind == "torrent"
        and (
            child.status not in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}
            or (child.task is not None and not child.task.done())
        )
        for child in manager.registry.list()
    )


async def discard_torrent_stage_async(
    manager: TransferManager, record: TransferRecord
) -> None:
    if (
        not torrent_stage_removable(manager, record)
        or record.id in manager._torrent_cleanup_pending
    ):
        return
    directory = manager.cache_dir / "torrents" / record.id
    manager._torrent_cleanup_pending.add(record.id)
    try:
        async with manager._workspace_cleanup_lock:
            if torrent_stage_removable(manager, record) and await _worker(
                directory.exists
            ):
                with suppress(OSError):
                    await _worker(manager._discard_interrupted_workspace, directory)
    finally:
        manager._torrent_cleanup_pending.discard(record.id)


def discard_torrent_stage(manager: TransferManager, record: TransferRecord) -> None:
    if (
        not torrent_stage_removable(manager, record)
        or record.id in manager._torrent_cleanup_pending
    ):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        directory = manager.cache_dir / "torrents" / record.id
        with suppress(OSError):
            manager._discard_interrupted_workspace(directory)
        return
    cleanup = loop.create_task(discard_torrent_stage_async(manager, record))
    manager.registry.track_finalizer(cleanup)

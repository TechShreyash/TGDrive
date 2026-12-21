"""Torrent import pipeline using the shared workspace runner seam."""

from __future__ import annotations

import asyncio
import stat
import time
from contextlib import suppress
from functools import partial
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.telegram.client_pool import current_upload_limit
from tgdrive.transfers.remote import RemoteCancelled, RemoteTooLarge
from tgdrive.transfers.staging import check_staging, reserve_staging
from tgdrive.transfers.tasks import TransferRecord, TransferStatus

if TYPE_CHECKING:
    from tgdrive.transfers.manager import TransferManager

_worker = owned_worker


class AwaitingFileChoice(Exception):
    """A torrent paused after metadata until the owner chooses its files."""


@journalled
async def start_torrent(
    manager: TransferManager,
    *,
    source: str,
    destination: str,
    select_files: bool = False,
) -> TransferRecord:
    from tgdrive.transfers.torrent import TorrentError, available, validate_source

    validate_source(source)
    if not available():
        raise TorrentError(
            "Torrent imports need aria2c on the server. "
            "Install aria2 or update the TGDrive Docker image."
        )
    if manager._check_upload_allowed is not None:
        await _worker(manager._check_upload_allowed)
    binding = await _worker(manager.store.upload_destination, destination)
    record = await manager.registry.create(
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
    task = manager.registry.spawn(record.id, manager._torrent_pipeline)
    task.add_done_callback(lambda _: discard_torrent_stage(manager, record))
    return record


async def run_torrent_pipeline(
    manager: TransferManager, record: TransferRecord
) -> None:
    from tgdrive.transfers.manager import TransferCancelled, TransferError
    from tgdrive.transfers.torrent import (
        TORRENT_MAX_ATTEMPTS,
        TorrentCancelled,
        TorrentTransportError,
        download_torrent,
    )

    context = record.context
    directory = manager.cache_dir / "torrents" / record.id
    context["staging_directory"] = str(directory)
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
            retained_written = 0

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
                try:
                    async with manager._torrent_slots, manager.background_slot():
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
                    await manager.registry.update(
                        record.id,
                        status=TransferStatus.QUEUED,
                        phase="source_retry_wait",
                    )
            context["torrent_downloaded"] = True
            await manager.registry.persist(record)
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
            WorkspaceChildRunner,
            WorkspaceChildSpec,
        )

        completed = context.setdefault("torrent_completed", [])
        uploaded_total = sum(manifest["files"][i]["size"] for i in completed)

        async def make_resolve_child(
            index: int, file: dict[str, Any]
        ) -> TransferRecord:
            path = PurePosixPath(file["path"])
            target = (
                tree["folders"]["/".join(path.parts[1:-1])] if tree else destination
            )
            if tree:
                target = await _worker(
                    manager.store.resolve_id, target.rsplit("/", 1)[-1]
                )
            identity = f"{record.id}_{index}"
            try:
                return manager.registry.get(identity)
            except KeyError:
                binding = await _worker(manager.store.upload_destination, target)
                return await manager.registry.create(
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
                resolve_child=partial(make_resolve_child, index, file),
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

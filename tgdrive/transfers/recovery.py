"""Unified startup interruption settlement, staging reclamation, and job recovery."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import stat
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.transfers.lifecycle import (
    ARCHIVE_KINDS,
    BotIntake,
    DeletionIntent,
    DeviceUpload,
    bot_cleanup_pending_for,
)

if TYPE_CHECKING:
    from tgdrive.transfers.manager import TransferManager
    from tgdrive.transfers.tasks import TransferRecord, TransferRegistry

logger = logging.getLogger(__name__)
_worker = owned_worker


def _staged_sizes(paths: list[Path], cache_dir: Path) -> list[int | None]:
    """Sizes of staged files; None for a file that cannot be used."""
    root = cache_dir.resolve()
    sizes: list[int | None] = []
    for path in paths:
        size = None
        with suppress(OSError):
            data = path.lstat()
            if stat.S_ISREG(data.st_mode) and path.parent.resolve().is_relative_to(
                root
            ):
                size = data.st_size
        sizes.append(size)
    return sizes


class TransferRecovery:
    """Own interruption settlement, staging reclamation, and restart re-spawn."""

    def __init__(
        self,
        registry: TransferRegistry,
        manager: TransferManager | None = None,
    ) -> None:
        self._registry = registry
        self.manager = manager

    @property
    def registry(self) -> TransferRegistry:
        if self.manager is not None:
            return self.manager.registry
        return self._registry

    def _require_manager(self) -> TransferManager:
        if self.manager is None:
            raise RuntimeError("TransferRecovery requires a TransferManager")
        return self.manager

    def uploads_interrupted_on_open(self) -> list[TransferRecord]:
        registry = self.registry
        return [
            registry._records[key]
            for key in registry._uploads_on_open
            if key in registry._records
        ]

    def upload_staging_reclaimed(self, identity: str) -> None:
        self.registry._uploads_on_open.discard(identity)

    @staticmethod
    def mark_interrupted(
        record: TransferRecord,
        error: str,
        *,
        require_new_upload: bool = False,
    ) -> None:
        from tgdrive.transfers.tasks import TransferStatus

        record.status = TransferStatus.ERROR
        record.phase = "interrupted"
        record.error = error
        record.updated_at = time.time()
        record.context.pop("restart_retryable", None)
        if require_new_upload:
            record.context["interrupted_upload_recovery"] = "start_again"

    @journalled
    async def fail_interrupted_upload(
        self, identity: str, *, receipt_record: TransferRecord | None = None
    ) -> None:
        from tgdrive.transfers.tasks import (
            UPLOAD_RESTART_ERROR,
            TransferNotFound,
            TransferStatus,
        )

        registry = self.registry
        async with registry._journal_lock:
            existing = registry._records.get(identity)
            record = existing or receipt_record
            if record is None:
                raise TransferNotFound(identity)
            async with record._lock:
                if (
                    record.status
                    not in {
                        TransferStatus.COMPLETED,
                        TransferStatus.CANCELLED,
                    }
                    and not record.requires_new_upload
                ):
                    if existing is not None and await self._file_was_saved(record):
                        self.mark_saved(record)
                    else:
                        self.mark_interrupted(
                            record, UPLOAD_RESTART_ERROR, require_new_upload=True
                        )
                    if existing is None:
                        # An existing receipt needs a history row even at the limit
                        # for admitting new jobs. Persist its failed result once.
                        await registry._insert(record)
                    else:
                        await registry._persist(record)
            registry._interrupted_on_open.discard(identity)

    async def _file_was_saved(self, record: TransferRecord) -> bool:
        """TGDrive can stop after adding a file and before finishing its job."""
        if self.manager is None or not record.context.get("send_started"):
            return False
        return await asyncio.to_thread(self.manager._metadata_committed, record)

    @staticmethod
    def mark_saved(record: TransferRecord) -> None:
        from tgdrive.transfers.tasks import TransferStatus

        record.status = TransferStatus.COMPLETED
        record.phase = "completed"
        record.current = record.total
        record.error = None
        record.updated_at = time.time()
        record.context["metadata_committed"] = True
        for key in ("restart_retryable", "cancel_requested"):
            record.context.pop(key, None)
        record.cancel_event.clear()

    @journalled
    async def fail_interrupted_workspace_jobs(self) -> None:
        from tgdrive.transfers.tasks import _WORKSPACE_RESTART_GUIDANCE, TransferStatus

        registry = self.registry
        async with registry.exclusive():
            for identity in tuple(registry._workspace_jobs_on_open):
                child = registry._records[identity]
                parent = registry._records.get(child.workspace_parent_id or "")
                if (
                    parent is not None
                    and parent.workspace_job_kind == child.workspace_job_kind
                    and parent.status is TransferStatus.ERROR
                    and not parent.requires_new_upload
                ):
                    # A failed parent can still own an unfinished child.
                    registry._workspace_jobs_on_open.add(parent.id)
            workspace_owners = {
                identity
                for identity in registry._workspace_jobs_on_open
                if registry._records[identity].workspace_parent_id is None
            }
            if workspace_owners:
                registry._workspace_jobs_on_open.update(
                    record.id
                    for record in registry._records.values()
                    if record.workspace_parent_id in workspace_owners
                    and record.status is TransferStatus.ERROR
                    and not record.requires_new_upload
                )
            # Keep a discoverable cleanup intent if startup stops between rows.
            ordered = sorted(
                registry._workspace_jobs_on_open,
                key=lambda identity: identity not in workspace_owners,
            )
            await self._count_extracted_files(workspace_owners)
            for identity in ordered:
                record = registry.get(identity)
                if not record.requires_new_upload and (
                    not record.terminal or record.status is TransferStatus.ERROR
                ):
                    context = record.context
                    lifecycle = record.lifecycle
                    kind = record.workspace_job_kind
                    assert kind is not None
                    if (
                        not record.terminal
                        or record.phase == "interrupted"
                        or kind not in ARCHIVE_KINDS
                        or (lifecycle.restart_retryable and lifecycle.send_started)
                    ):
                        if kind == "remote" and await self._file_was_saved(record):
                            self.mark_saved(record)
                        else:
                            guidance = _WORKSPACE_RESTART_GUIDANCE[kind]
                            self.mark_interrupted(
                                record,
                                "TGDrive stopped before this transfer finished. "
                                f"{guidance}",
                                require_new_upload=True,
                            )
                    else:
                        # Closed archive failures still own local staging. Remove the
                        # stale retry action while keeping the recorded failure.
                        context["interrupted_upload_recovery"] = "start_again"
                        context.pop("restart_retryable", None)
                    if record.workspace_parent_id in workspace_owners:
                        # The parent owns the shared workspace and reservation.
                        context.pop("local_path", None)
                    else:
                        context["interrupted_workspace_cleanup_pending"] = True
                    await registry._persist(record)
                registry._interrupted_on_open.discard(identity)
                registry._workspace_jobs_on_open.remove(identity)

    async def _count_extracted_files(self, owners: set[str]) -> None:
        """Count files that an extraction saved just before TGDrive stopped."""
        from tgdrive.transfers.archives import count_saved_files
        from tgdrive.transfers.tasks import TransferStatus

        registry = self.registry
        children: dict[str, list[TransferRecord]] = {}
        for record in registry._records.values():
            if record.workspace_parent_id in owners:
                children.setdefault(record.workspace_parent_id, []).append(record)
        for owner, jobs in children.items():
            parent = registry.get(owner)
            if parent.workspace_job_kind != "extract":
                continue
            for child in jobs:
                if child.status not in {
                    TransferStatus.COMPLETED,
                    TransferStatus.CANCELLED,
                } and await self._file_was_saved(child):
                    self.mark_saved(child)
                    await registry._persist(child)
            # The parent row is saved with its new status right after this.
            count_saved_files(parent, jobs)

    def interrupted_workspace_staging(self) -> list[TransferRecord]:
        return [
            record
            for record in self.registry._records.values()
            if record.workspace_cleanup_pending
        ]

    @staticmethod
    def legacy_bot_cache_pending(record: TransferRecord) -> bool:
        lifecycle = record.lifecycle
        if not isinstance(lifecycle, BotIntake):
            return False
        plan = lifecycle.bot_intake
        return isinstance(plan, dict) and plan.get("cache_prefix") is not None

    @journalled
    async def fail_interrupted_bot_imports(self) -> None:
        from tgdrive.transfers.tasks import TransferStatus

        registry = self.registry
        async with registry.exclusive():
            for identity in tuple(registry._bot_imports_on_open):
                record = registry.get(identity)
                context = record.context
                lifecycle = record.lifecycle
                interrupted = record.bot_import_interrupted_on_restart
                cache_pending = self.legacy_bot_cache_pending(record) and not (
                    isinstance(lifecycle, BotIntake)
                    and lifecycle.interrupted_bot_cleanup_pending
                )
                if interrupted:
                    if await self._file_was_saved(record):
                        self.mark_saved(record)
                    else:
                        self.mark_interrupted(
                            record,
                            "TGDrive stopped before this bot import finished. "
                            + record.bot_restart_guidance,
                            require_new_upload=True,
                        )
                    registry.bot_imports_ended.add(identity)
                    if lifecycle.local_path:
                        context["interrupted_bot_cleanup_pending"] = True
                plan = context.get("bot_intake")
                review_copy = (
                    record.status is not TransferStatus.COMPLETED
                    and isinstance(plan, dict)
                    and bot_cleanup_pending_for(lifecycle)
                    and bool(plan.get("message_id"))
                    and not plan.get("deleted")
                    and not plan.get("review_required")
                )
                if cache_pending:
                    context["interrupted_bot_cleanup_pending"] = True
                if review_copy:
                    assert isinstance(plan, dict)
                    plan["review_required"] = True
                if interrupted or review_copy or cache_pending:
                    await registry._persist(record)
                registry._bot_imports_on_open.remove(identity)

    def interrupted_bot_staging(self) -> list[TransferRecord]:
        return [
            record
            for record in self.registry._records.values()
            if isinstance(record.lifecycle, BotIntake)
            and record.lifecycle.interrupted_bot_cleanup_pending
        ]

    @journalled
    async def fail_interrupted_jobs(self) -> None:
        registry = self.registry
        async with registry.exclusive():
            for identity in tuple(registry._interrupted_on_open):
                record = registry.get(identity)
                self.mark_interrupted(
                    record, "TGDrive stopped while this transfer was running."
                )
                await registry._persist(record)
                registry._interrupted_on_open.remove(identity)

    def interrupted_upload_recovery(self, record: TransferRecord) -> str:
        from tgdrive.transfers.tasks import upload_effects

        manager = self._require_manager()
        lifecycle = record.lifecycle
        if lifecycle.metadata_committed:
            return "finish_saving"
        path = lifecycle.local_path
        if path:
            try:
                data = Path(path).stat()
            except FileNotFoundError, NotADirectoryError:
                pass
            except OSError:
                return "restore_staging"
            else:
                if stat.S_ISREG(data.st_mode) and data.st_size == lifecycle.size:
                    return "staged"
        if manager._metadata_committed(record):
            return "finish_saving"
        parts = upload_effects(lifecycle.multipart_plan)
        if parts and all(
            part.get("confirmed") or part.get("message_id") for part in parts
        ):
            return "finish_saving"
        return (
            "restore_staging"
            if lifecycle.send_started or lifecycle.remote_message_id
            else "original_required"
        )

    async def refresh_interrupted_upload_recovery(
        self, record: TransferRecord
    ) -> str | None:
        from tgdrive.transfers.tasks import TransferStatus

        context = record.context
        lifecycle = record.lifecycle
        if (
            record.status is not TransferStatus.ERROR
            or record.requires_new_upload
            or record.phase != "interrupted"
            or not isinstance(lifecycle, DeviceUpload)
            or lifecycle.kind != "upload"
            or lifecycle.source_kind not in {None, "upload"}
            or lifecycle.cancel_requested
        ):
            return None
        guidance = await _worker(self.interrupted_upload_recovery, record)
        if record.context is not context or record.status is not TransferStatus.ERROR:
            return None
        if context.get("interrupted_upload_recovery") != guidance:
            context["interrupted_upload_recovery"] = guidance
            await self.registry.persist(record)
        return guidance

    async def settle_interrupted_uploads(self) -> None:
        await self.reclaim_interrupted_upload_staging(report_failures=True)
        await self.fail_interrupted_bot_imports()
        await self.reclaim_interrupted_bot_staging(report_failures=True)
        self._require_manager()._settled_startup_uploads = True

    async def _keep_accepted_uploads(self) -> None:
        """Continue uploads whose bytes were complete when TGDrive stopped.

        The browser may be gone, so these bytes can be the only copy. The saved job
        keeps its identity, account and request IDs, so a file or message that was
        stored already is found instead of stored again. Nothing is written here:
        stopping again leaves the same jobs for the next start.
        """
        from tgdrive.transfers.tasks import TransferStatus

        registry = self.registry
        manager = self._require_manager()
        uploads = getattr(manager, "uploads", None)
        waiting = set(registry._uploads_on_open)
        if uploads is not None:
            waiting |= uploads.accepted_on_open
        records = [
            record
            for identity in waiting
            if (record := registry._records.get(identity)) is not None
            and record.accepted_upload
        ]
        if not records:
            return
        sizes = await _worker(
            _staged_sizes,
            [Path(str(record.lifecycle.local_path)) for record in records],
            manager.cache_dir,
        )
        resumed = 0
        for record, size in zip(records, sizes, strict=True):
            keep = size == record.lifecycle.size and not await self._file_was_saved(
                record
            )
            if uploads is not None:
                uploads.settle_accepted(record.id, keep=keep)
            if not keep:
                continue  # Settled with the other interrupted uploads.
            record.resumed = True
            # A failed upload continues only if its connection was lost. Any other
            # keeps its error, its bytes and its Retry.
            if (
                record.status is not TransferStatus.ERROR
                or record.id in registry._uploads_on_open
            ):
                record.context.pop("restart_retryable", None)
                record.show(
                    status=TransferStatus.QUEUED,
                    phase="queued",
                    error=None,
                    finished_at=None,
                )
                resumed += 1
            registry._interrupted_on_open.discard(record.id)
            self.upload_staging_reclaimed(record.id)
        if resumed:
            logger.info("Continuing %s uploads accepted before the restart", resumed)

    async def fail_damaged_upload(self, record: TransferRecord, path: Path) -> None:
        """End an upload whose staged bytes did not survive the restart."""
        from tgdrive.transfers.multipart_transfer import discard_upload_stage
        from tgdrive.transfers.tasks import UPLOAD_RESTART_ERROR

        manager = self._require_manager()
        logger.warning(
            "Staged bytes changed during the restart id=%s; upload the file again",
            record.id,
        )
        self.mark_interrupted(record, UPLOAD_RESTART_ERROR, require_new_upload=True)
        await self.registry.persist(record)
        await _worker(discard_upload_stage, path, manager.cache_dir)
        record.staging_released = True
        uploads = getattr(manager, "uploads", None)
        if uploads is not None:
            await _worker(uploads.release, record.id, failed=True)

    async def reclaim_interrupted_upload_staging(
        self, *, report_failures: bool = False
    ) -> None:
        from tgdrive.transfers.multipart_transfer import discard_upload_stage

        manager = self._require_manager()
        uploads = getattr(manager, "uploads", None)
        await self._keep_accepted_uploads()
        for record in self.uploads_interrupted_on_open():
            if uploads is not None and uploads.owns_interrupted(record.id):
                continue
            await self.fail_interrupted_upload(record.id)
            path = record.lifecycle.local_path
            if path:
                try:
                    await _worker(discard_upload_stage, Path(path), manager.cache_dir)
                except OSError:
                    if report_failures:
                        logger.warning(
                            "Could not reclaim interrupted upload staging id=%s; "
                            "TGDrive will retry cleanup",
                            record.id,
                        )
                    continue
            self.upload_staging_reclaimed(record.id)
        if uploads is not None:
            await uploads.settle_interrupted(report_failures=report_failures)

    async def reclaim_interrupted_bot_staging(
        self, *, report_failures: bool = False
    ) -> None:
        from tgdrive.telegram.shared_intake import (
            SharedIntakeError,
            purge_legacy_intake_cache,
        )
        from tgdrive.transfers.multipart_transfer import discard_upload_stage

        manager = self._require_manager()
        async with manager._workspace_cleanup_lock:
            for record in self.interrupted_bot_staging():
                context = record.context
                plan = context.get("bot_intake")
                cache_pending = False
                if isinstance(plan, dict) and plan.get("cache_prefix") is not None:
                    try:
                        await purge_legacy_intake_cache(manager.pool, record, plan)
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
                directory = manager.cache_dir / "bot-imports"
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
                        await _worker(discard_upload_stage, target, manager.cache_dir)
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
    def discard_interrupted_workspace(directory: Path) -> None:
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
        await self.fail_interrupted_workspace_jobs()
        await self.reclaim_interrupted_workspace_staging(report_failures=True)

    async def reclaim_interrupted_workspace_staging(
        self, *, report_failures: bool = False
    ) -> None:
        manager = self._require_manager()
        async with manager._workspace_cleanup_lock:
            for record in self.interrupted_workspace_staging():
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
                directory = manager.cache_dir / area / identity
                had_local_path = context.pop("local_path", None) is not None
                try:
                    await _worker(self.discard_interrupted_workspace, directory)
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

    async def reclaim_pending_staging(self, *, report_failures: bool = False) -> None:
        """Reclaim all pending interrupted upload, bot and workspace staging."""
        await self.reclaim_interrupted_upload_staging(report_failures=report_failures)
        await self.reclaim_interrupted_bot_staging(report_failures=report_failures)
        await self.reclaim_interrupted_workspace_staging(
            report_failures=report_failures
        )

    async def continue_deletions(self) -> set[str]:
        """Go on with accepted deletions, which need the database only.

        Returns the IDs of all deletions that are not completed.
        """
        from tgdrive.transfers.tasks import TransferStatus

        manager = self._require_manager()
        intents = await asyncio.to_thread(manager.store.pending_deletions)
        pending_deletions = []
        for intent in intents:
            if intent["state"] == "pending":
                pending_deletions.append(intent)
                continue
            # The catalog can have recorded a failure just before the transfer
            # worker stopped. Keep that result visible until manual retry.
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
                        else "Deletion could not finish. Try again."
                    ),
                )
        for intent in pending_deletions:
            try:
                record = self.registry.get(intent["id"])
            except KeyError:
                # The catalog already accepted this deletion. A full transfer
                # journal cannot revoke its acceptance or keep the root hidden forever.
                record = await manager._register_deletion(intent, recovering=True)
            if record.status in {TransferStatus.ERROR, TransferStatus.CANCELLED}:
                await self.registry.retry(record.id)
            elif not record.terminal and (record.task is None or record.task.done()):
                await manager._resume(record)
        return {intent["id"] for intent in intents}

    async def settle_and_recover(self) -> None:
        """Settle interrupted jobs, reclaim staging, restore cooldowns, and re-spawn."""
        from tgdrive.transfers.manager import restore_telegram_cooldowns
        from tgdrive.transfers.tasks import TransferStatus

        manager = self._require_manager()
        if not manager._settled_startup_uploads:
            await self.settle_interrupted_uploads()
        await self.settle_interrupted_workspace_jobs()
        await self.fail_interrupted_jobs()
        for record in self.registry.list():
            await self.refresh_interrupted_upload_recovery(record)
        # Failed rows do not spawn automatically, but their provider cooldowns
        # still constrain every new upload after a process restart.
        await restore_telegram_cooldowns(manager.pool, self.registry.list())
        active_deletions = await self.continue_deletions()
        restart_jobs = [
            row
            for row in self.registry.list()
            if row.status is TransferStatus.ERROR
            and isinstance(row.lifecycle, DeviceUpload)
            and row.lifecycle.restart_retryable
            and row.lifecycle.kind == "upload"
            and not row.lifecycle.cancel_requested
        ]
        if restart_jobs or any(
            not row.terminal and not isinstance(row.lifecycle, DeletionIntent)
            for row in self.registry.list()
        ):
            await manager._verify_lineage()
        for record in restart_jobs:
            await self.registry.retry(record.id)
        # Uploads wait for a free slot in the order in which they were accepted.
        for record in sorted(self.registry.list(), key=lambda row: row.created_at):
            if (
                record.status in {TransferStatus.ERROR, TransferStatus.CANCELLED}
                and isinstance(record.lifecycle, DeletionIntent)
                and record.id not in active_deletions
            ):
                completed = await asyncio.to_thread(
                    manager.store.deletion_intent, record.id, include_completed=True
                )
                if completed is not None and completed["state"] == "completed":
                    await self.registry.acknowledge_deletion(record.id)
            elif not record.terminal and (record.task is None or record.task.done()):
                await manager._resume(record)

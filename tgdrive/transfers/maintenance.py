"""Background cleanup of what finished transfers leave behind."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from tgdrive.recovery.schedule import QUIET_START_SECONDS
from tgdrive.transfers.manager import TransferError
from tgdrive.transfers.multipart_transfer import _cleanup_parts

if TYPE_CHECKING:
    from tgdrive.transfers.manager import TransferManager
    from tgdrive.transfers.tasks import TransferRecord

logger = logging.getLogger(__name__)
PASS_SECONDS = 3600.0
PASSES_PER_DAY = 24
# Somebody who opened an old copy of the database has this long to notice it before
# parts are deleted that a newer copy may list as a finished file.
LEFTOVER_GRACE_SECONDS = 86400.0
# One message at a time, so uploads and playback keep their share of the accounts.
PART_PAUSE_SECONDS = 2.0
# A long pause of Telegram, or an account that is gone, ends the attempt.
PART_SECONDS = 120.0


class TransferMaintenance:
    """Remove Telegram parts of ended uploads, and history that is too old.

    Nothing is kept in memory between passes: the saved jobs say what is left, so a
    restart continues.
    """

    def __init__(self, manager: TransferManager) -> None:
        self._manager = manager
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="transfer-maintenance")

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        await asyncio.sleep(QUIET_START_SECONDS)
        passes = 0
        while True:
            await self.remove_leftover_parts()
            if passes % PASSES_PER_DAY == 0:
                await self.expire_history()
            passes += 1
            await asyncio.sleep(PASS_SECONDS)

    async def expire_history(self) -> None:
        try:
            removed = await self._manager.registry.expire_history()
        except Exception as error:
            logger.warning(
                "Could not remove old transfer history (%s); TGDrive will try again",
                type(error).__name__,
            )
            return
        if removed:
            logger.info("Removed %s old transfer history entries", removed)

    async def remove_leftover_parts(self) -> None:
        registry = self._manager.registry
        for record in registry.list():
            if (
                time.time() < record.updated_at + LEFTOVER_GRACE_SECONDS
                or not registry.leftover_parts(record)
            ):
                continue
            try:
                removed = await self._remove_parts(record)
            except Exception as error:
                logger.warning(
                    "Could not remove the Telegram parts of ended upload id=%s (%s); "
                    "TGDrive will try again",
                    record.id,
                    type(error).__name__,
                )
                if not isinstance(error, (TransferError, TimeoutError)):
                    return  # The database or a recovery stops every upload alike.
            else:
                logger.info(
                    "Removed %s Telegram parts of ended upload id=%s",
                    removed,
                    record.id,
                )

    async def _remove_parts(self, record: TransferRecord) -> int:
        manager = self._manager
        registry = manager.registry
        if await asyncio.to_thread(manager._metadata_committed, record):
            # The file was saved after all, so its messages belong to the catalog.
            record.context["leftover_parts_kept"] = True
            await registry.persist(record)
            return 0
        removed = 0
        failed: TransferError | None = None
        for part in registry.leftover_parts(record):
            try:
                async with asyncio.timeout(PART_SECONDS):
                    await _cleanup_parts(manager, record, [part])
                removed += 1
            except TransferError as error:
                failed = error  # It concerns this message only.
            await asyncio.sleep(PART_PAUSE_SECONDS)
        if failed is not None:
            raise failed
        return removed

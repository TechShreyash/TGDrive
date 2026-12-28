"""Durable, load-admitted bot jobs and independently retried copy cleanup."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from functools import partial
from typing import TYPE_CHECKING

from tgdrive.core.concurrency import journalled
from tgdrive.media.media_scheduler import media_priority
from tgdrive.transfers.lifecycle import bot_cleanup_pending_for
from tgdrive.transfers.staging import StorageUnavailable, reserve_staging
from tgdrive.transfers.tasks import TransferRecord

if TYPE_CHECKING:
    from tgdrive.transfers.manager import TransferManager

logger = logging.getLogger(__name__)
_CHANGES_AT_ONCE = 8


def _idle(record: TransferRecord) -> bool:
    return record.task is None or record.task.done()


async def for_each_import(
    rows: Iterable[TransferRecord], action: Callable[[str], Awaitable[object]]
) -> None:
    """Apply one action to many imports; one refused import never stops the rest."""
    # One at a time is slow when every change waits for a distant database.
    slots = asyncio.Semaphore(_CHANGES_AT_ONCE)

    async def apply(row: TransferRecord) -> None:
        async with slots:
            try:
                await action(row.id)
            except Exception as error:
                logger.debug(
                    "Skipped bot import id=%s (%s)", row.id, type(error).__name__
                )

    await asyncio.gather(*map(apply, rows))


def _deadline(value: object) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value if math.isfinite(value) else 0
    return 0


class BotIntake:
    def __init__(
        self,
        manager: TransferManager,
        process: Callable[[TransferRecord], Awaitable[None]],
        cleanup: Callable[[TransferRecord], Awaitable[bool]],
    ) -> None:
        self.manager, self.process, self.cleanup = manager, process, cleanup
        self.background = getattr(getattr(manager, "pool", None), "background", None)
        self._changed = asyncio.Event()
        self._cleanup_changed = asyncio.Event()
        self._worker: asyncio.Task | None = None
        self._cleaner: asyncio.Task | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._cleaning: str | None = None
        # Set before this bot stops: only cancelled imports still get a turn.
        self.closing = False
        self.listener: Callable[[], None] = lambda: None
        self.refused: Callable[[TransferRecord], bool] = lambda _record: False

    def pending(self) -> list[TransferRecord]:
        return sorted(
            (
                row
                for row in self.manager.registry.list()
                if row.context.get("bot_source") and not row.terminal
            ),
            key=lambda row: (row.created_at, row.id),
        )

    def cleanup_backlog(self) -> bool:
        return any(
            _idle(row) and bot_cleanup_pending_for(row.committed.lifecycle)
            for row in self.manager.registry.list()
        )

    @journalled
    async def submit(self, transfer_id: str, size: int, context: dict):
        record = await self.manager.registry.create(
            "queued", total=size, transfer_id=transfer_id, context=context
        )
        self.wake()
        return record

    def wake(self) -> None:
        self._changed.set()
        self._cleanup_changed.set()
        self.listener()

    def start(self) -> None:
        if self._worker is None or self._worker.done():
            if self.background is not None and self._unsubscribe is None:
                self._unsubscribe = self.background.subscribe(self._changed.set)
            self._worker = asyncio.create_task(self._run(), name="bot-intake")
        if self._cleaner is None or self._cleaner.done():
            self._cleaner = asyncio.create_task(
                self._clean(), name="bot-intake-cleanup"
            )

    async def stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        workers = [task for task in (self._worker, self._cleaner) if task is not None]
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        self._worker = self._cleaner = None

    def _finished(self, _):
        if self.background is not None:
            self.background.release()
        self.wake()

    async def _run(self) -> None:
        while not self.manager.registry._shutting_down:
            self._changed.clear()
            now = time.time()
            next_check = None
            rows = self.manager.registry.list()
            cooldowns: dict[str, float] = {}
            for row in rows:
                source = row.context.get("bot_source")
                if isinstance(source, dict) and isinstance(source.get("account"), str):
                    account = source["account"]
                    cooldowns[account] = max(
                        cooldowns.get(account, 0),
                        _deadline(row.context.get("bot_retry_at")),
                    )
            for row in self.pending():
                if _idle(row) and self._cleaning != row.id and self.refused(row):
                    # Ending it needs no import slot, cooldown or staging space.
                    task = self.manager.registry.spawn(row.id, self.process)
                    task.add_done_callback(lambda _task: self.wake())
            pending = [
                row
                for row in self.pending()
                if not self.closing or row.cancel_event.is_set()
            ]
            if self.background is not None or all(_idle(row) for row in pending):
                for row in pending:
                    if row.terminal or not _idle(row) or self._cleaning == row.id:
                        continue
                    source = row.context["bot_source"]
                    account = (
                        source.get("account") if isinstance(source, dict) else None
                    )
                    deadline = (
                        cooldowns.get(account, 0) if isinstance(account, str) else 0
                    )
                    if deadline > now:
                        next_check = min(next_check or deadline, deadline)
                        continue
                    needs_staging = False
                    previous_staging = row.context.get("staging_size", 0)
                    if self.background is not None:
                        if not self.background.can_start():
                            break
                        if (
                            row.context.get("bot_encrypt")
                            and row.context.get("kind") == "receiving"
                        ):
                            try:
                                reserve_staging(
                                    self.manager.settings,
                                    self.manager,
                                    row.total,
                                    partial(row.context.__setitem__, "staging_size"),
                                    exclude=row.id,
                                )
                            except StorageUnavailable:
                                if row.phase != "waiting_for_staging":
                                    await self.manager.registry.update(
                                        row.id, phase="waiting_for_staging"
                                    )
                                next_check = min(next_check or now + 1, now + 1)
                                continue
                            needs_staging = True
                        if not self.background.try_acquire():
                            if needs_staging:
                                row.context["staging_size"] = previous_staging
                            break
                    work = (
                        partial(self.background.run_reserved, self.process)
                        if self.background is not None
                        else self.process
                    )
                    try:
                        with media_priority.set("preload"):
                            task = self.manager.registry.spawn(row.id, work)
                    except BaseException:
                        if needs_staging:
                            row.context["staging_size"] = previous_staging
                        if self.background is not None:
                            self.background.release()
                        raise
                    task.add_done_callback(self._finished)
                    if self.background is None:
                        break
            await self._wait(self._changed, next_check)

    async def _clean(self) -> None:
        while not self.manager.registry._shutting_down:
            self._cleanup_changed.clear()
            next_check = None
            now = time.time()
            for row in reversed(self.manager.registry.list()):
                if (
                    not _idle(row)
                    or not bot_cleanup_pending_for(row.committed.lifecycle)
                    or row.committed.bot_intake_review_required
                    or row.committed.context.get("interrupted_bot_cleanup_pending")
                ):
                    continue
                plan = row.context["bot_intake"]
                if not plan.get("message_id"):
                    continue
                deadline = _deadline(plan.get("retry_at"))
                if deadline > now:
                    next_check = min(next_check or deadline, deadline)
                    continue
                self._cleaning = row.id
                try:
                    with media_priority.set("preload"):
                        cleaned = await self.cleanup(row)
                except Exception:
                    logger.exception(
                        "Could not checkpoint temporary bot copy cleanup id=%s", row.id
                    )
                    cleaned = False
                finally:
                    self._cleaning = None
                    self._changed.set()
                # If even the durable retry update failed, back off in memory.
                if not cleaned and not row.committed.bot_intake_review_required:
                    deadline = max(now + 30, _deadline(plan.get("retry_at")))
                    plan["retry_at"] = deadline
                    next_check = min(next_check or deadline, deadline)
            await self._wait(self._cleanup_changed, next_check)

    @staticmethod
    async def _wait(event, deadline):
        delay = max(0, deadline - time.time()) if deadline is not None else None
        with suppress(TimeoutError):
            async with asyncio.timeout(delay):
                await event.wait()

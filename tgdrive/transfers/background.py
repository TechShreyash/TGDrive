"""Shared admission for expensive background transfer stages."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar

_active_slot: ContextVar[object] = ContextVar("background_slot", default=None)
JOB_MEMORY_HEADROOM = 16 * 1024**2


class BackgroundAdmission:
    """Grow with sustained demand and shrink without interrupting active work."""

    def __init__(self):
        self.target = 1
        self.active = 0
        self.pending_previews = 0
        self._waiters: deque[object] = deque()
        self._changed = asyncio.Event()
        self._listeners: list[Callable[[], None]] = []
        self._blocked = False

    @property
    def limit(self):
        return min(self.target, 1) if self.pending_previews else self.target

    def _notify(self):
        self._changed.set()
        for listener in self._listeners:
            listener()

    def subscribe(self, listener):
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def preview_started(self):
        self.pending_previews += 1

    def preview_finished(self):
        self.pending_previews -= 1
        if not self.pending_previews:
            self._notify()

    def sample(
        self, measurements, *, lanes, cpu_percent, preview_waiting, disk_reserve
    ):
        memory = measurements.get("stream_memory_available")
        cpus = measurements.get("cpus")
        free = measurements.get("disk_effective_free")
        ceilings = [max(1, lanes)]
        if cpus is not None:
            ceilings.append(max(1, int(cpus * 4)))
        if memory is not None:
            ceilings.append(max(1, memory // JOB_MEMORY_HEADROOM))
        ceiling = min(ceilings)
        previous = self.target
        pressure = (
            preview_waiting
            or (cpu_percent is not None and cpu_percent >= 85)
            or (memory is not None and memory < JOB_MEMORY_HEADROOM)
            or (
                free is not None
                and free - measurements.get("staging_remaining_bytes", 0)
                <= disk_reserve
            )
        )
        if pressure:
            self.target = max(1, min(ceiling, self.target // 2))
        elif (
            self.target < ceiling
            and not self.pending_previews
            and (cpu_percent is not None and cpu_percent < 70)
            and (self._waiters or self._blocked)
            and self.active >= self.target
        ):
            self.target += 1
        else:
            self.target = min(self.target, ceiling)
        self._blocked = False
        if previous != self.target:
            self._notify()

    def can_start(self):
        if self._waiters or self.active >= self.limit:
            self._blocked = True
            return False
        return True

    def try_acquire(self):
        if not self.can_start():
            return False
        self.active += 1
        return True

    def release(self):
        self.active -= 1
        self._notify()

    @asynccontextmanager
    async def slot(self):
        owner = (self, asyncio.current_task())
        if _active_slot.get() == owner:
            yield
            return
        ticket = object()
        self._waiters.append(ticket)
        try:
            while self._waiters[0] is not ticket or self.active >= self.limit:
                self._changed.clear()
                await self._changed.wait()
            self.active += 1
        finally:
            self._waiters.remove(ticket)
            self._notify()
        try:
            with _active_slot.set(owner):
                yield
        finally:
            self.release()

    async def run_reserved(self, work, record):
        """Run a synchronously reserved job. The task owner releases its slot."""
        with _active_slot.set((self, asyncio.current_task())):
            await work(record)

    def snapshot(self):
        return {
            "limit": self.limit,
            "target": self.target,
            "active": self.active,
            "waiting": len(self._waiters),
            "pending_previews": self.pending_previews,
        }

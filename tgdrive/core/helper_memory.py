"""Start memory-hungry helper programs only while the server has room for them.

FFmpeg, archive, PDF and torrent programs run outside this process, and the system
ends them first when memory runs out. That must stay the exception: on a small
server one runs at a time and waits for free memory; a large server runs many.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from itertools import count
from typing import Any, Literal

from tgdrive.core import sizing
from tgdrive.core.system_resources import memory_snapshot

MIB = 1024**2
# What one program may need. Each also has its own fixed address-space limit.
PREVIEW_BYTES = 256 * MIB  # A video or a PDF. A picture's own need is measured.
ARCHIVE_BYTES = 256 * MIB
PDF_BYTES = 256 * MIB
LISTING_BYTES = 96 * MIB
# A program's thread stacks and libraries count as memory but are mostly unused.
UNUSED_BYTES = 64 * MIB

CHECK_SECONDS = 2.0
# Free memory is an estimate. When no other helper runs, waiting longer frees
# nothing, so start; the system would end the helper and never TGDrive.
PATIENCE_SECONDS = 30.0

Obstacle = Literal["line", "helpers", "memory"]


def _free_memory() -> int | None:
    return memory_snapshot(stream_headroom=True).get("helper_available_bytes")


class NotEnoughMemory(Exception):
    """This server cannot run the program now."""

    def __init__(self, need: int, most: int) -> None:
        super().__init__(
            f"it needs {need // MIB} MiB of memory, and {most // MIB} MiB can be used"
        )


class HelperMemory:
    """One memory budget, handed out in arrival order with viewers first."""

    def __init__(
        self,
        budget: Callable[[], int],
        *,
        free_memory: Callable[[], int | None] = _free_memory,
        most: Callable[[], int] | None = None,
        viewers: Callable[[], int] = lambda: 0,
    ) -> None:
        self.budget = budget
        # One program alone may get this much, if viewers still keep their part.
        self.most = most or budget
        self.viewers = viewers
        self.free_memory = free_memory
        self.running = 0
        self.reserved = 0
        self.obstacle: Obstacle | None = None
        self._arrivals = count()
        self._line: list[tuple[bool, int]] = []
        self._sleepers: set[asyncio.Future[None]] = set()

    @property
    def waiting(self) -> int:
        return len(self._line)

    @property
    def needs_memory(self) -> bool:
        """The next program waits for free memory, so caches should shrink."""
        return bool(self._line) and self.obstacle == "memory"

    def _find_obstacle(
        self, ticket: tuple[bool, int], need: int, waited: float, budgeted: bool
    ) -> Obstacle | None:
        if min(self._line) != ticket:
            return "line"
        if budgeted and self.running and self.reserved + need > self.budget():
            return "helpers"
        if self.running or waited < PATIENCE_SECONDS:
            free = self.free_memory()
            if free is not None and free < need:
                return "memory"
        return None

    def _wake(self) -> None:
        for sleeper in self._sleepers:
            if not sleeper.done():
                sleeper.set_result(None)

    async def _sleep(self) -> None:
        sleeper = asyncio.get_running_loop().create_future()
        self._sleepers.add(sleeper)
        try:
            await asyncio.wait({sleeper}, timeout=CHECK_SECONDS)
        finally:
            self._sleepers.discard(sleeper)

    async def acquire(
        self,
        need: int,
        *,
        background: bool = False,
        budgeted: bool = True,
        on_wait: Callable[[], Awaitable[Any]] | None = None,
        check: Callable[[], None] | None = None,
        exact: bool = False,
    ) -> int:
        """Wait for room and return the granted bytes. The caller releases them.

        A small server grants less than ``need``. The program then gets a smaller
        limit, so an extreme file fails with a clear reason. Where the owner chose
        how many run at once, ``budgeted=False`` waits only for free memory.
        ``check`` runs every two seconds and raises when nobody needs it any more.

        With ``exact`` the program is known to fail with less than ``need``. It may
        then exceed the budget while it runs alone and the memory is really free.
        Otherwise NotEnoughMemory tells why it did not start.
        """
        if exact and need > self.most():
            raise NotEnoughMemory(need, self.most())
        loop = asyncio.get_running_loop()
        ticket = (background, next(self._arrivals))
        self._line.append(ticket)
        started = loop.time()
        short_since = None
        try:
            while True:
                granted = need if exact else min(need, self.budget())
                obstacle = self._find_obstacle(
                    ticket, granted, loop.time() - started, budgeted
                )
                if granted > self.budget() and obstacle in {None, "memory"}:
                    free = self.free_memory()
                    spare = None if free is None else max(0, free - self.viewers())
                    if spare is not None and spare < granted:
                        obstacle = "memory"
                        short_since = short_since or loop.time()
                        if loop.time() - short_since >= PATIENCE_SECONDS:
                            raise NotEnoughMemory(granted, spare)
                if obstacle is None:
                    self.obstacle = None
                    self.running += 1
                    self.reserved += granted
                    return granted
                if obstacle != "line":
                    self.obstacle = obstacle
                if on_wait is not None:
                    report, on_wait = on_wait, None
                    await report()
                    continue
                await self._sleep()
                if check is not None:
                    check()
        finally:
            self._line.remove(ticket)
            self._wake()

    def release(self, granted: int) -> None:
        self.running -= 1
        self.reserved -= granted
        self._wake()

    @asynccontextmanager
    async def reserve(
        self,
        need: int,
        *,
        background: bool = False,
        budgeted: bool = True,
        on_wait: Callable[[], Awaitable[Any]] | None = None,
        check: Callable[[], None] | None = None,
    ) -> AsyncGenerator[int]:
        granted = await self.acquire(
            need, background=background, budgeted=budgeted, on_wait=on_wait, check=check
        )
        try:
            yield granted
        finally:
            self.release(granted)

    def snapshot(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "waiting": self.waiting,
            "waiting_for": self.obstacle if self._line else None,
            "reserved_bytes": self.reserved,
            "budget_bytes": self.budget(),
        }


# Torrents run for hours, so they have their own budget: a small server can still
# render previews and extract an archive while one downloads.
helpers = HelperMemory(
    lambda: sizing.current().helper_bytes,
    most=lambda: sizing.current().lone_helper_bytes,
    viewers=lambda: sizing.current().stream_bytes,
)
torrents = HelperMemory(lambda: sizing.current().torrent_bytes)


def smaller_limit(granted: int, need: int) -> int | None:
    """The data limit for a program that got less than it asked for."""
    return granted + UNUSED_BYTES if granted < need else None

"""Bounded LRU block cache with coalesced single-flight fills."""

from __future__ import annotations

import asyncio
import time
import weakref
from collections import OrderedDict
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any, Protocol

from tgdrive.core import sizing
from tgdrive.core.concurrency import drain_task

BLOCK_CACHE_BYTES = 24 * 1024 * 1024
BLOCK_CACHE_ENTRIES = 128
BLOCK_CACHE_TTL = 30.0
BLOCK_CACHE_READS = 8


@dataclass(slots=True)
class _BlockFlight:
    task: asyncio.Task[bytes] | None = None
    waiters: int = 0
    abandoned: bool = False
    done: asyncio.Event = field(default_factory=asyncio.Event)


class _ReadSlots(Protocol):
    async def acquire(self) -> object: ...

    def release(self) -> None: ...


class BlockCache:
    """Bounded payload LRU and shared reads; never an authorization cache."""

    def __init__(
        self,
        *,
        max_bytes: int = BLOCK_CACHE_BYTES,
        max_entries: int = BLOCK_CACHE_ENTRIES,
        ttl: float = BLOCK_CACHE_TTL,
        read_slots: int = BLOCK_CACHE_READS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if min(max_bytes, max_entries, ttl, read_slots) <= 0:
            raise ValueError("Block-cache bounds must be positive")
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self.ttl = ttl
        self.clock = clock
        self.bytes_used = 0
        self.entries: OrderedDict[tuple[Any, ...], tuple[float, bytes]] = OrderedDict()
        self.flights: dict[tuple[Any, ...], _BlockFlight] = {}
        self._slots: _ReadSlots = asyncio.Semaphore(read_slots)

    def _drop(self, key: tuple[Any, ...]) -> None:
        _, data = self.entries.pop(key)
        self.bytes_used -= len(data)

    def _hit(self, key: tuple[Any, ...]) -> bytes | None:
        now = self.clock()
        # Hits and puts move entries to the end with a fresh deadline, so the
        # front holds the oldest deadlines; stop at the first live one. A TTL
        # change can break that order, so the hit entry is checked itself too.
        while self.entries:
            oldest = next(iter(self.entries))
            if self.entries[oldest][0] > now:
                break
            self._drop(oldest)
        item = self.entries.get(key)
        if item is None:
            return None
        if item[0] <= now:
            self._drop(key)
            return None
        self.entries.move_to_end(key)
        return item[1]

    def _put(self, key: tuple[Any, ...], data: bytes) -> None:
        if not data or len(data) > self.max_bytes:
            return
        self._hit(key)
        old = self.entries.pop(key, None)
        if old is not None:
            self.bytes_used -= len(old[1])
        while self.entries and (
            self.bytes_used + len(data) > self.max_bytes
            or len(self.entries) >= self.max_entries
        ):
            self._drop(next(iter(self.entries)))
        self.entries[key] = (self.clock() + self.ttl, data)
        self.bytes_used += len(data)

    async def get(
        self,
        key: tuple[Any, ...],
        expected: int,
        load: Callable[[], Coroutine[object, object, bytes]],
    ) -> bytes:
        while True:
            hit = self._hit(key)
            if hit is not None:
                return hit
            flight = self.flights.get(key)
            if flight is not None and flight.abandoned:
                # Do not join another request's cancelled read or hedge it.
                await flight.done.wait()
                continue
            if flight is None:
                await self._slots.acquire()
                hit = self._hit(key)
                if hit is not None:
                    self._slots.release()
                    return hit
                flight = self.flights.get(key)
                if flight is not None:
                    self._slots.release()
                    if flight.abandoned:
                        await flight.done.wait()
                        continue
                else:
                    flight = _BlockFlight()
                    self.flights[key] = flight
                    try:
                        task = asyncio.create_task(load())
                    except BaseException:
                        del self.flights[key]
                        self._slots.release()
                        flight.done.set()
                        raise
                    flight.task = task

                    def complete(
                        done: asyncio.Task[bytes],
                        owner: _BlockFlight = flight,
                    ) -> None:
                        try:
                            data = done.result()
                        except BaseException:
                            # The awaiting consumers receive the original error.
                            return
                        else:
                            if not owner.abandoned and len(data) == expected:
                                self._put(key, data)
                        finally:
                            if self.flights.get(key) is owner:
                                del self.flights[key]
                            self._slots.release()
                            owner.done.set()

                    task.add_done_callback(complete)
            assert flight.task is not None
            task = flight.task
            flight.waiters += 1
            try:
                return await asyncio.shield(task)
            finally:
                flight.waiters -= 1
                if flight.waiters == 0 and not task.done():
                    flight.abandoned = True
                    task.cancel()
                    # Keep iterator cleanup owned by the last consumer even if
                    # its surrounding cancellation scope issues repeated cancels.
                    await drain_task(task)


# Both keys and values are weak: a semaphore can retain its owning loop after
# contention, so a strong cache value here would keep a closed loop alive.
_LOOP_BLOCK_CACHES: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, weakref.ReferenceType[BlockCache]
] = weakref.WeakKeyDictionary()


def client_block_cache(client: Any) -> BlockCache:
    """Return the running loop's shared BlockCache and bind it to ``client``."""
    loop = asyncio.get_running_loop()
    reference = _LOOP_BLOCK_CACHES.get(loop)
    cache = reference() if reference is not None else None
    if cache is None:
        size = sizing.current().block_cache_bytes
        cache = BlockCache(
            max_bytes=size, max_entries=max(BLOCK_CACHE_ENTRIES, size // 2**20)
        )
        _LOOP_BLOCK_CACHES[loop] = weakref.ref(cache)
    # Live transport clients retain their loop's cache. Finished payloads hold
    # no clients, sessions, tokens or authorization decisions.
    client._download_block_cache = cache
    return cache

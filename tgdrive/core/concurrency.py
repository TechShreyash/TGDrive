"""Cancellation-draining async, coalescing, and fair-admission primitives."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Coroutine, Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from functools import wraps
from typing import Any

from tgdrive.core.workers import submit_cpu, write_thread


async def finish_owned[T](
    task: asyncio.Task[T] | asyncio.Future[T],
) -> tuple[T | None, bool]:
    """Drain an owned task through repeated cancellation, preserving its result."""
    interrupted = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            interrupted = True
        except BaseException:
            break
    if interrupted:
        with suppress(BaseException):
            return task.result(), True
        return None, True
    return task.result(), False


async def drain_task(task: asyncio.Task[Any] | asyncio.Future[Any]) -> None:
    """Wait for a cancelled task to finish even if caller is cancelled again."""
    await finish_owned(task)


async def await_owned[T](
    work: asyncio.Task[T] | asyncio.Future[T],
    *,
    on_cancel: Callable[[], object] | None = None,
    cancel_on_exception: bool = False,
) -> T:
    """Wait for an owned background task, draining through repeated cancellations."""
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(work)
            break
        except asyncio.CancelledError:
            if not cancelled and on_cancel is not None:
                on_cancel()
            cancelled = True
            if work.done():
                if not work.cancelled():
                    work.exception()
                raise
        except Exception:
            if cancelled and cancel_on_exception:
                raise asyncio.CancelledError from None
            raise
    if cancelled:
        raise asyncio.CancelledError
    return result


def journalled[**P, T](
    operation: Callable[P, Coroutine[Any, Any, T]],
) -> Callable[P, Coroutine[Any, Any, T]]:
    """Run an operation in a child task so cancellation drains before returning."""

    @wraps(operation)
    async def owned(*args: P.args, **kwargs: P.kwargs) -> T:
        task = asyncio.create_task(operation(*args, **kwargs))
        return await await_owned(task)

    return owned


async def owned_worker[**P, T](
    callback: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """Run a blocking callback in a worker thread, draining through cancellation."""
    task = asyncio.create_task(asyncio.to_thread(callback, *args, **kwargs))
    return await await_owned(task)


async def owned_write[**P, T](
    callback: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """Run a catalog write in the write pool, draining through cancellation."""
    task = asyncio.create_task(write_thread(callback, *args, **kwargs))
    return await await_owned(task)


async def owned_cpu[**P, T](
    size: int, callback: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """Compute on ``size`` bytes, beside the event loop when that is faster.

    Cancellation drops work that still waits for a thread and otherwise drains it,
    so the bytes stay with their reservation until the thread is done with them.
    """
    work = submit_cpu(size, callback, *args, **kwargs)
    if work is None:
        return callback(*args, **kwargs)
    return await await_owned(asyncio.wrap_future(work), on_cancel=work.cancel)


@dataclass(slots=True)
class _FlightEntry[T]:
    task: asyncio.Task[T]
    context: Any = None
    waiters: int = 0
    abandoned: bool = False
    done: asyncio.Event = field(default_factory=asyncio.Event)


class SingleFlight[K, T]:
    """Coalesce concurrent async loads per key; drain abandoned work cleanly."""

    def __init__(self, *, max_pending: int | None = None) -> None:
        self.max_pending = max_pending
        self.flights: dict[K, _FlightEntry[T]] = {}

    async def run(
        self,
        key: K,
        load: Callable[[], Coroutine[Any, Any, T]]
        | Callable[[Any], Coroutine[Any, Any, T]],
        *,
        context_factory: Callable[[], Any] | None = None,
        on_full: Callable[[], Exception] | None = None,
        on_join: Callable[[Any], Coroutine[Any, Any, Any]] | None = None,
        on_complete: Callable[[T, bool], None] | None = None,
    ) -> T:
        flight = self.flights.get(key)
        while flight is not None and flight.abandoned:
            await flight.done.wait()
            flight = self.flights.get(key)
        if flight is None:
            if self.max_pending is not None and len(self.flights) >= self.max_pending:
                if on_full is not None:
                    raise on_full()
                raise RuntimeError("Single-flight queue is full")
            context = context_factory() if context_factory is not None else None
            coro = load(context) if context_factory is not None else load()  # type: ignore[call-arg]
            task = asyncio.create_task(coro)
            flight = _FlightEntry(task, context=context)
            self.flights[key] = flight

            def complete(
                done: asyncio.Task[T], owner: _FlightEntry[T] = flight
            ) -> None:
                try:
                    value = done.result()
                except BaseException:
                    # Waiters receive the original exception from the shielded task.
                    return
                else:
                    if on_complete is not None:
                        on_complete(value, owner.abandoned)
                finally:
                    if self.flights.get(key) is owner:
                        del self.flights[key]
                    owner.done.set()

            task.add_done_callback(complete)
        flight.waiters += 1
        try:
            if on_join is not None:
                await on_join(flight.context)
            return await asyncio.shield(flight.task)
        finally:
            flight.waiters -= 1
            if flight.waiters == 0 and not flight.task.done():
                flight.abandoned = True
                flight.task.cancel()
                await drain_task(flight.task)


class FairAdmissionTurns:
    """Give preferred foreground work first turn while keeping peers moving."""

    def __init__(
        self,
        *,
        preferred: str = "playback",
        priority_order: dict[str, int] | None = None,
        streak_limit: int = 8,
    ) -> None:
        self.playback_streak = 0
        self._preferred = preferred
        self._streak_limit = streak_limit
        self._order = (
            priority_order
            if priority_order is not None
            else {"playback": 0, "demand": 1, "ahead": 2, "preload": 3}
        )

    def rank(self, priority: str) -> int:
        if self._order.get(priority, 1) >= 2:
            return self._order[priority]
        prefer = self.playback_streak < self._streak_limit
        return int((priority == self._preferred) != prefer)

    def admitted(self, priority: str) -> None:
        self.playback_streak = (
            self.playback_streak + 1 if priority == self._preferred else 0
        )


def fair_group_ranks[G](groups: Iterable[G], last: object) -> dict[G, int]:
    """Order groups round-robin starting immediately after ``last``."""
    order = list(dict.fromkeys(groups))
    if last in order:
        start = order.index(last) + 1  # type: ignore[arg-type]
        order = order[start:] + order[:start]
    return {group: index for index, group in enumerate(order)}


class ResizableSemaphore:
    """Async slot limiter whose limit can be adjusted live in FIFO order."""

    def __init__(self, limit: int) -> None:
        if type(limit) is not int or limit < 1:
            raise ValueError("Concurrency limit must be an integer >= 1")
        self._limit = limit
        self._active = 0
        self._waiters: deque[asyncio.Future[None]] = deque()

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def waiting(self) -> int:
        return len(self._waiters)

    @property
    def _value(self) -> int:
        return max(0, self._limit - self._active)

    def locked(self) -> bool:
        return self._active >= self._limit

    def _wake_waiters(self) -> None:
        while self._active < self._limit and self._waiters:
            waiter = self._waiters.popleft()
            if not waiter.done():
                self._active += 1
                waiter.set_result(None)

    def set_limit(self, new_limit: int) -> None:
        if type(new_limit) is not int or new_limit < 1:
            raise ValueError("Concurrency limit must be an integer >= 1")
        self._limit = new_limit
        self._wake_waiters()

    async def acquire(self) -> bool:
        if not self._waiters and self._active < self._limit:
            self._active += 1
            return True
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiters.append(waiter)
        try:
            await waiter
            return True
        except BaseException:
            if waiter.done() and not waiter.cancelled():
                self.release()
            else:
                with suppress(ValueError):
                    self._waiters.remove(waiter)
            raise

    def release(self) -> None:
        if self._active <= 0:
            raise ValueError("ResizableSemaphore released too many times")
        self._active -= 1
        self._wake_waiters()

    async def __aenter__(self) -> ResizableSemaphore:
        await self.acquire()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.release()

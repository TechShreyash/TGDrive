"""Cancellation-draining async, coalescing, and fair-admission primitives."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable, Coroutine, Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from functools import wraps
from typing import Any, Literal

AdmissionPriority = Literal["playback", "demand", "ahead", "preload"]
_PRIORITY_ORDER: dict[str, int] = {"playback": 0, "demand": 1, "ahead": 2, "preload": 3}


async def finish_owned[T](task: asyncio.Task[T]) -> tuple[T | None, bool]:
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


async def await_owned[T](
    work: asyncio.Task[T] | asyncio.Future[T],
    *,
    on_cancel: Callable[[], None] | None = None,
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


async def drain_task(task: asyncio.Future[Any]) -> None:
    """Wait for a cancelled task to finish even if caller is cancelled again."""
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
        except BaseException:
            break


@dataclass(slots=True)
class _FlightEntry[T]:
    task: asyncio.Task[T]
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
        load: Callable[[], Coroutine[Any, Any, T]],
        *,
        on_full: Callable[[], Exception] | None = None,
        on_join: Callable[[], Coroutine[Any, Any, Any]] | None = None,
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
            task = asyncio.create_task(load())
            flight = _FlightEntry(task)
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
                await on_join()
            return await asyncio.shield(flight.task)
        finally:
            flight.waiters -= 1
            if flight.waiters == 0 and not flight.task.done():
                flight.abandoned = True
                flight.task.cancel()
                await drain_task(flight.task)


class FairAdmissionTurns:
    """Give playback first turn while keeping other foreground work moving."""

    def __init__(self, *, playback_streak_limit: int = 8) -> None:
        self.playback_streak = 0
        self.playback_streak_limit = playback_streak_limit

    def rank(self, priority: AdmissionPriority) -> int:
        if priority in ("ahead", "preload"):
            return _PRIORITY_ORDER[priority]
        prefer_playback = self.playback_streak < self.playback_streak_limit
        return int((priority == "playback") != prefer_playback)

    def admitted(self, priority: AdmissionPriority) -> None:
        self.playback_streak = self.playback_streak + 1 if priority == "playback" else 0


def fair_group_ranks[G](groups: Iterable[G], last: object) -> dict[G, int]:
    """Order groups round-robin starting immediately after ``last``."""
    order = list(dict.fromkeys(groups))
    if last in order:
        start = order.index(last) + 1  # type: ignore[arg-type]
        order = order[start:] + order[:start]
    return {group: index for index, group in enumerate(order)}


@dataclass(slots=True)
class AdmissionTicket[G]:
    key: int
    priority: AdmissionPriority
    group: G | None


class FairAdmissionQueue[G]:
    """Priority + least-active-group + round-robin admission state machine."""

    def __init__(self, *, playback_streak_limit: int = 8) -> None:
        self._sequence = 0
        self._turns = FairAdmissionTurns(playback_streak_limit=playback_streak_limit)
        self._waiters: list[AdmissionTicket[G]] = []
        self._active_groups: Counter[G | None] = Counter()
        self._last_group: object = object()

    def enqueue(
        self, priority: AdmissionPriority, group: G | None
    ) -> AdmissionTicket[G]:
        self._sequence += 1
        ticket = AdmissionTicket(self._sequence, priority, group)
        self._waiters.append(ticket)
        return ticket

    def remove(self, ticket: AdmissionTicket[G]) -> None:
        if ticket in self._waiters:
            self._waiters.remove(ticket)
        if not self._active_groups and not self._waiters:
            self._last_group = object()

    def promote(self, ticket: AdmissionTicket[G], priority: AdmissionPriority) -> None:
        if _PRIORITY_ORDER[ticket.priority] <= _PRIORITY_ORDER[priority]:
            return
        self._sequence += 1
        ticket.priority = priority
        ticket.key = self._sequence

    def admitted(self, priority: AdmissionPriority, group: G | None) -> None:
        self._turns.admitted(priority)
        self._active_groups[group] += 1
        self._last_group = group

    def released(self, group: G | None) -> None:
        if self._active_groups[group] > 1:
            self._active_groups[group] -= 1
        else:
            self._active_groups.pop(group, None)
        if not self._active_groups and not self._waiters:
            self._last_group = object()

    def ordered(self) -> list[AdmissionTicket[G]]:
        ranks = fair_group_ranks(
            (item.group for item in self._waiters), self._last_group
        )
        return sorted(
            self._waiters,
            key=lambda item: (
                self._turns.rank(item.priority),
                self._active_groups[item.group],
                ranks[item.group],
                item.key,
            ),
        )

    @property
    def preview_waiting(self) -> bool:
        return any(item.priority == "playback" for item in self._waiters)

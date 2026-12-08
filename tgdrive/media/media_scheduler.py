"""Bounded account-wide admission for Telegram media RPCs.

Priority applies to work which has not started. Running requests are never
cancelled to admit newer work. Estimates describe recent observations only.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter, deque
from collections.abc import Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

MediaPriority = Literal["playback", "demand", "ahead", "preload"]
MediaTransfer = Literal["playback", "preview", "download", "intake"]
_PRIORITY_ORDER = {"playback": 0, "demand": 1, "ahead": 2, "preload": 3}


class ReassignMediaRead(TimeoutError):
    """One ordered block may retry on another eligible account."""


# Only the first pooled attempt may hand back a stalled native read. Independent
# callers and fallback attempts retain their normal provider progress deadline.
read_alternative: ContextVar[Callable[[object, float], bool] | None] = ContextVar(
    "read_alternative", default=None
)


class MediaAdmissionTurns:
    """Give playback first turn while keeping other foreground work moving."""

    def __init__(self):
        self.playback_streak = 0

    def rank(self, priority: MediaPriority) -> int:
        if priority in ("ahead", "preload"):
            return _PRIORITY_ORDER[priority]
        prefer_playback = self.playback_streak < 8
        return int((priority == "playback") != prefer_playback)

    def admitted(self, priority: MediaPriority):
        self.playback_streak = self.playback_streak + 1 if priority == "playback" else 0


class MediaPriorityScope:
    """Let foreground subscribers promote one shared fill without restarting it."""

    def __init__(self, priority: MediaPriority):
        self.priority: MediaPriority = priority
        self._conditions: list[asyncio.Condition] = []
        self._updates: list[Callable[[], None]] = []

    def subscribe(self, condition: asyncio.Condition, on_promote=None):
        self._conditions.append(condition)
        if on_promote is not None:
            self._updates.append(on_promote)

        def unsubscribe():
            self._conditions.remove(condition)
            if on_promote is not None:
                self._updates.remove(on_promote)

        return unsubscribe

    async def promote(self, priority: MediaPriority = "demand"):
        if _PRIORITY_ORDER[self.priority] <= _PRIORITY_ORDER[priority]:
            return
        self.priority = priority
        for update in self._updates:
            update()
        for condition in set(self._conditions):
            async with condition:
                condition.notify_all()


def effective_priority(value: MediaPriority | MediaPriorityScope) -> MediaPriority:
    return value.priority if isinstance(value, MediaPriorityScope) else value


media_priority: ContextVar[MediaPriority | MediaPriorityScope] = ContextVar(
    "media_priority", default="demand"
)


@dataclass(slots=True)
class MediaFairScope:
    group: str | None = None


media_fair_scope: ContextVar[MediaFairScope | None] = ContextVar(
    "media_fair_scope", default=None
)


def current_fair_group() -> str | None:
    scope = media_fair_scope.get()
    return (
        scope.group
        if scope is not None and effective_priority(media_priority.get()) != "preload"
        else None
    )


def fair_group_ranks(groups, last):
    order = list(dict.fromkeys(groups))
    if last in order:
        start = order.index(last) + 1
        order = order[start:] + order[:start]
    return {group: index for index, group in enumerate(order)}


@dataclass(slots=True)
class _Request:
    number: int
    priority: MediaPriority | MediaPriorityScope
    queued_at: float
    fair_group: str | None


class MediaScheduler:
    """Share concurrency, rate and flood feedback across one account's transfers."""

    def __init__(self, *, limit: int = 8, rate: float = 48) -> None:
        self.configure(limit=limit, rate=rate)
        self.active = 0
        self.completed = 0
        self.failed = 0
        self.floods = 0
        self.timeouts = 0
        self.bytes = 0
        self.upload_bytes = 0
        self.download_bytes = 0
        self._sequence = 0
        self._condition = asyncio.Condition()
        self._waiting: list[_Request] = []
        self._active_groups = Counter()
        self._turns = MediaAdmissionTurns()
        self._last_group = object()
        self._next_request = 0.0
        self._cooldown = 0.0
        self._durations: deque[float] = deque(maxlen=128)
        self._history: deque[dict] = deque(maxlen=120)
        self._last_sample = 0.0
        self._successes = 0

    def has_spare_capacity(self, now: float) -> bool:
        return (
            self.active < self.effective_limit
            and not self._waiting
            and max(self._cooldown, self._next_request) <= now
        )

    def configure(self, *, limit: int, rate: float) -> None:
        if type(limit) is not int or limit < 1:
            raise ValueError("Telegram request limit must be at least 1")
        if not rate >= 1:
            raise ValueError("Telegram request rate must be at least 1")
        self.limit = limit
        self.rate = float(rate)
        self.effective_limit = limit
        self.effective_rate = float(rate)

    async def flood(self, seconds: float) -> None:
        async with self._condition:
            self.floods += 1
            self._successes = 0
            self.effective_limit = max(1, self.effective_limit // 2)
            self.effective_rate = max(1.0, self.effective_rate / 2)
            self._cooldown = max(self._cooldown, time.monotonic() + seconds)
            self._condition.notify_all()

    def record_bytes(self, amount: int, *, upload: bool = False) -> None:
        self.bytes += amount
        if upload:
            self.upload_bytes += amount
        else:
            self.download_bytes += amount

    @asynccontextmanager
    async def request(self):
        queued_at = time.monotonic()
        async with self._condition:
            self._sequence += 1
            ticket = _Request(
                self._sequence, media_priority.get(), queued_at, current_fair_group()
            )
            self._waiting.append(ticket)

            def promote_waiter():
                self._sequence += 1
                ticket.number = self._sequence

            unsubscribe = (
                ticket.priority.subscribe(self._condition, promote_waiter)
                if isinstance(ticket.priority, MediaPriorityScope)
                else None
            )
            try:
                while True:
                    now = time.monotonic()
                    first = self._ordered_waiting()[0]
                    deadline = max(self._cooldown, self._next_request)
                    if (
                        first is ticket
                        and self.active < self.effective_limit
                        and deadline <= now
                    ):
                        self._waiting.remove(ticket)
                        self._turns.admitted(effective_priority(ticket.priority))
                        self.active += 1
                        self._active_groups[ticket.fair_group] += 1
                        self._last_group = ticket.fair_group
                        self._next_request = now + 1 / self.effective_rate
                        self._condition.notify_all()
                        break
                    delay = max(0.001, deadline - now) if deadline > now else None
                    try:
                        if delay is None:
                            await self._condition.wait()
                        else:
                            await asyncio.wait_for(self._condition.wait(), delay)
                    except TimeoutError:
                        pass
            except BaseException:
                self._waiting.remove(ticket)
                self._condition.notify_all()
                raise
            finally:
                if unsubscribe is not None:
                    unsubscribe()
        started = time.monotonic()
        succeeded = False
        try:
            yield
            succeeded = True
        except TimeoutError:
            self.timeouts += 1
            raise
        finally:
            async with self._condition:
                self.active -= 1
                self._active_groups[ticket.fair_group] -= 1
                if not self._active_groups[ticket.fair_group]:
                    del self._active_groups[ticket.fair_group]
                if not self._active_groups and not self._waiting:
                    self._last_group = object()
                if succeeded:
                    self.completed += 1
                    self._successes += 1
                    self._durations.append(time.monotonic() - started)
                    if self._successes >= 32:
                        self._successes = 0
                        self.effective_limit = min(self.limit, self.effective_limit + 1)
                        self.effective_rate = min(self.rate, self.effective_rate + 1)
                else:
                    self.failed += 1
                self._condition.notify_all()

    def _ordered_waiting(self):
        ranks = fair_group_ranks(
            (item.fair_group for item in self._waiting), self._last_group
        )
        return sorted(
            self._waiting,
            key=lambda item: (
                self._turns.rank(effective_priority(item.priority)),
                self._active_groups[item.fair_group],
                ranks[item.fair_group],
                item.number,
            ),
        )

    @property
    def preview_waiting(self) -> bool:
        return any(
            effective_priority(item.priority) == "playback" for item in self._waiting
        )

    def snapshot(self) -> dict:
        now = time.monotonic()
        mean = sum(self._durations) / len(self._durations) if self._durations else None
        waiting = self._ordered_waiting()
        queue = []
        for position, ticket in enumerate(waiting, 1):
            estimated = None
            if mean is not None:
                estimated = max(0.0, self._cooldown - now) + max(
                    (position - 1) / self.effective_rate,
                    ((self.active + position - 1) // self.effective_limit) * mean,
                )
            queue.append(
                dict(
                    position=position,
                    priority=effective_priority(ticket.priority),
                    waiting_seconds=round(now - ticket.queued_at, 3),
                    estimated_wait_seconds=estimated,
                )
            )
        sample = dict(
            at=time.time(),
            active=self.active,
            queued=len(queue),
            completed=self.completed,
            failed=self.failed,
            floods=self.floods,
            bytes=self.bytes,
            upload_bytes=self.upload_bytes,
            download_bytes=self.download_bytes,
        )
        if now - self._last_sample >= 1:
            self._history.append(sample)
            self._last_sample = now
        return dict(
            **sample,
            configured_limit=self.limit,
            effective_limit=self.effective_limit,
            configured_parts_per_second=self.rate,
            effective_parts_per_second=self.effective_rate,
            cooldown_seconds=max(0.0, self._cooldown - now),
            mean_request_seconds=mean,
            estimates=True,
            queue=queue[:128],
            history=list(self._history),
        )

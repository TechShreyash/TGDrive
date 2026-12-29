"""Fair origin request-admission queue separated from ClientPool lifecycle."""

from __future__ import annotations

import math
import time
from collections import Counter, deque
from collections.abc import Callable, Iterable
from typing import Any

from tgdrive.core.concurrency import FairAdmissionTurns, fair_group_ranks
from tgdrive.media.port import MediaQueueFull

# Read-ahead can keep every slot busy. An upload that waited this long takes turns
# with needed reads instead, so it always starts; previews still go first.
UPLOAD_AGE_SECONDS = 5.0


class OriginAdmissionQueue:
    """Priority, fairness, cooldown-aware turn tracking for pooled Telegram I/O."""

    def __init__(self, *, max_queue: int = 256) -> None:
        self.max_queue = max_queue
        self._waiters: list[dict[str, Any]] = []
        self._active: dict[object, dict[str, Any]] = {}
        self._sequence = 0
        self._turns = FairAdmissionTurns()
        self._last_group: object = object()
        self._durations: deque[float] = deque(maxlen=128)
        self._load_history: deque[dict[str, Any]] = deque(maxlen=120)
        self._last_load_sample = 0.0
        # Who is next per lane. Every waiter asks after each change, and the answer
        # stays the same until the queue changes or a waiting upload grows old.
        self._next: dict[tuple[Any, ...], object] = {}
        self._next_expires = math.inf
        self._named_waiters: bool | None = None

    def _changed(self) -> None:
        self._next.clear()
        self._named_waiters = None
        self._next_expires = math.inf

    @property
    def mean_duration(self) -> float | None:
        return sum(self._durations) / len(self._durations) if self._durations else None

    @property
    def waiters(self) -> list[dict[str, Any]]:
        return self._waiters

    @property
    def active(self) -> dict[object, dict[str, Any]]:
        return self._active

    @property
    def preview_waiting(self) -> bool:
        return any(row["priority"] == "playback" for row in self._waiters)

    def enqueue(
        self,
        *,
        ticket: object,
        kind: str | None,
        name: str | None,
        priority: str,
        download: bool,
        request_id: str | None,
        fair_group: str | None,
        position: int | None = None,
    ) -> dict[str, Any]:
        queue_limit = self.max_queue
        if priority in ("ahead", "preload"):
            queue_limit = max(1, queue_limit - min(8, (queue_limit + 7) // 8))
        if len(self._waiters) >= queue_limit:
            mean = self.mean_duration if self.mean_duration is not None else 1.0
            raise MediaQueueFull(retry_after=int(mean) + 1)
        self._sequence += 1
        row: dict[str, Any] = {
            "ticket": ticket,
            "kind": kind,
            "name": name,
            "priority": priority,
            "download": download,
            "queued_at": time.monotonic(),
            "request_id": request_id or f"media-{self._sequence}",
            "fair_group": fair_group,
            "position": position,
        }
        self._waiters.insert(self._place_of(row), row)
        self._changed()
        return row

    def _place_of(self, row: dict[str, Any]) -> int:
        """The end, or in front of the blocks that follow this one in its file.

        The answers of the disk cache come in any order. Behind a long read-ahead,
        the blocks that a reader needs next could otherwise wait for seconds.
        """
        if row["position"] is not None:
            for place, other in enumerate(self._waiters):
                if (
                    other["position"] is not None
                    and other["position"] > row["position"]
                    and other["request_id"] == row["request_id"]
                    and other["priority"] == row["priority"]
                ):
                    return place
        return len(self._waiters)

    def promote(self, row: dict[str, Any], priority: str) -> None:
        self._changed()
        row["priority"] = priority
        if row in self._waiters:
            self._waiters.remove(row)
            self._waiters.append(row)

    def remove(self, ticket: object) -> None:
        self._waiters = [row for row in self._waiters if row["ticket"] is not ticket]
        self._changed()

    def admitted(
        self,
        ticket: object,
        *,
        client_name: str,
        priority: str,
        download: bool,
    ) -> None:
        self._changed()
        own = next(row for row in self._waiters if row["ticket"] is ticket)
        self._active[ticket] = {
            "request_id": own["request_id"],
            "fair_group": own["fair_group"],
            "name": client_name,
            "priority": priority,
            "operation": "download" if download else "upload",
            "started_at": time.monotonic(),
        }
        self._turns.admitted(own["priority"])
        self._last_group = own["fair_group"]
        if download and own["fair_group"] is None:
            self._waiters.sort(
                key=lambda row: (
                    row["download"]
                    and row["request_id"] == own["request_id"]
                    and row["priority"] == own["priority"]
                )
            )

    def released(self, ticket: object, elapsed: float) -> None:
        self._changed()
        self._active.pop(ticket, None)
        if not self._active and not self._waiters:
            self._last_group = object()
        self._durations.append(elapsed)

    def _rank(self, row: dict[str, Any]) -> int:
        aged = (
            not row["download"]
            and time.monotonic() - row["queued_at"] >= UPLOAD_AGE_SECONDS
        )
        return self._turns.rank("demand" if aged else row["priority"])

    def moves_up_in(self, row: dict[str, Any]) -> float | None:
        """Seconds until waiting alone gives this row a better turn, if it can.

        Nothing announces that moment, so the waiter must look again by itself.
        Others may already be stepping aside for it.
        """
        if row["download"]:
            return None
        left = row["queued_at"] + UPLOAD_AGE_SECONDS - time.monotonic()
        return left if left > 0 else None

    def turn_checker(
        self,
        ticket: object,
        now: float,
        *,
        uploads_per_bot: int,
        channel_cooldown_until: float,
    ) -> Callable[[Any], bool]:
        """Tell whether somebody else goes first on a candidate account."""
        if time.monotonic() >= self._next_expires:
            self._changed()
        if self._named_waiters is None:
            self._named_waiters = any(row["name"] for row in self._waiters)
        named_waiters = self._named_waiters

        def earlier_origin_for(candidate: Any) -> bool:
            if len(self._waiters) <= 1:
                return False
            can_read = candidate.cooldown_until <= now
            can_upload = (
                candidate.media_active
                < (uploads_per_bot if candidate.kind == "bot" else 1)
                and max(candidate.cooldown_until, channel_cooldown_until) <= now
            )
            lane = (
                candidate.kind,
                candidate.name if named_waiters else None,
                can_read,
                can_upload,
            )
            if lane not in self._next:
                self._next[lane] = self._first_in(*lane)
            first = self._next[lane]
            return first is not None and first is not ticket

        return earlier_origin_for

    def _first_in(
        self, kind: str, name: str | None, can_read: bool, can_upload: bool
    ) -> object | None:
        """The ticket that goes first on such an account, if any can use it."""
        ready = [
            row
            for row in self._waiters
            if row["kind"] in (None, kind)
            and row["name"] in (None, name)
            and (can_read if row["download"] else can_upload)
        ]
        if not ready:
            return None
        for row in ready:
            if (left := self.moves_up_in(row)) is not None:
                self._next_expires = min(self._next_expires, time.monotonic() + left)
        active_groups = Counter(row["fair_group"] for row in self._active.values())
        ranks = fair_group_ranks((row["fair_group"] for row in ready), self._last_group)
        return min(
            ready,
            key=lambda row: (
                self._rank(row),
                active_groups[row["fair_group"]],
                ranks[row["fair_group"]],
            ),
        )["ticket"]

    def ordered(self) -> list[dict[str, Any]]:
        ranks = fair_group_ranks(
            (row["fair_group"] for row in self._waiters), self._last_group
        )
        active = Counter(row["fair_group"] for row in self._active.values())
        return sorted(
            self._waiters,
            key=lambda row: (
                self._rank(row),
                active[row["fair_group"]],
                ranks[row["fair_group"]],
            ),
        )

    def record_sample(self, active_count: int) -> dict[str, Any]:
        now = time.monotonic()
        sample = {
            "at": time.time(),
            "queued": len(self._waiters),
            "active": active_count,
        }
        wall_now = sample["at"]
        if (
            self._load_history
            and not 0 <= wall_now - self._load_history[-1]["at"] <= 30
        ):
            self._load_history.clear()
            self._last_load_sample = 0
        while self._load_history and self._load_history[0]["at"] < wall_now - 300:
            self._load_history.popleft()
        if now - self._last_load_sample >= 1:
            self._load_history.append(sample)
            self._last_load_sample = now
        return sample

    def history(self) -> list[dict[str, Any]]:
        return list(self._load_history)

    def estimate_wait(
        self,
        row: dict[str, Any],
        index: int,
        mean: float | None,
        *,
        slots: Iterable[Any],
        slot_is_healthy: Callable[[Any], bool],
        media_per_bot: int,
        channel_cooldown_until: float,
    ) -> float | None:
        candidates = [
            slot
            for slot in slots
            if slot.started
            and slot_is_healthy(slot)
            and row["kind"] in (None, slot.kind)
            and row["name"] in (None, slot.name)
        ]
        capacity = max(1, len(candidates) * media_per_bot)
        occupancy = sum(slot.media_active + slot.download_active for slot in candidates)
        channel_deadline = 0 if row["download"] else channel_cooldown_until
        cooldown = min(
            (
                max(
                    0, slot.cooldown_until - time.time(), channel_deadline - time.time()
                )
                for slot in candidates
            ),
            default=0.0,
        )
        return (
            cooldown + ((occupancy + index) // capacity) * mean
            if mean is not None
            else None
        )

    def queue_estimates(
        self,
        request_ids: Iterable[str],
        *,
        slots: Iterable[Any],
        slot_is_healthy: Callable[[Any], bool],
        media_per_bot: int,
        channel_cooldown_until: float,
    ) -> dict[str, dict[str, Any]]:
        now = time.monotonic()
        requested = set(request_ids)
        active = Counter(row["request_id"] for row in self._active.values())
        queue = self.ordered()
        matches: dict[str, tuple[int, dict[str, Any]]] = {}
        counts: Counter[str] = Counter()
        for index, row in enumerate(queue):
            identity = row["request_id"]
            if identity in requested:
                matches.setdefault(identity, (index, row))
                counts[identity] += 1
        mean = self.mean_duration
        result: dict[str, dict[str, Any]] = {}
        for identity in requested:
            if identity in matches:
                index, row = matches[identity]
                result[identity] = {
                    "request_id": identity,
                    "position": index + 1,
                    "priority": row["priority"],
                    "estimated_wait_seconds": self.estimate_wait(
                        row,
                        index,
                        mean,
                        slots=slots,
                        slot_is_healthy=slot_is_healthy,
                        media_per_bot=media_per_bot,
                        channel_cooldown_until=channel_cooldown_until,
                    ),
                    "waiting_seconds": round(now - row["queued_at"], 3),
                    "active_operations": active.get(identity, 0),
                    "queued_operations": counts[identity],
                    "estimates": True,
                }
            elif identity in active:
                result[identity] = {
                    "request_id": identity,
                    "position": 0,
                    "estimated_wait_seconds": 0.0,
                    "active_operations": active[identity],
                    "queued_operations": 0,
                    "estimates": True,
                }
        return result

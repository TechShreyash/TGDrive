"""Where time goes inside the server: database, locks, threads and event loop."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from pymongo import monitoring
from pymongo.monitoring import (
    CommandFailedEvent,
    CommandListener,
    CommandStartedEvent,
    CommandSucceededEvent,
)
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tgdrive.core.timings import WINDOW_MINUTES, RecentTimings
from tgdrive.core.workers import worker_pools_snapshot

if TYPE_CHECKING:
    from tgdrive.storage.mongo import MongoBackend

logger = logging.getLogger(__name__)
SLOW_ROUND_TRIP_SECONDS = 0.010
SLOW_WRITE_LOCK_SECONDS = 5.0
FREEZE_SECONDS = 0.25
FREEZE_WARNING_INTERVAL = 60.0
MAX_ROUTES = 40


class _RequestWork:
    """Database commands of one request, added from the threads that ran them."""

    def __init__(self) -> None:
        self.commands = 0
        self.seconds = 0.0
        # Background jobs inherit the context of the request that started them.
        self.finished = False
        self._lock = threading.Lock()

    def add(self, seconds: float) -> None:
        with self._lock:
            if not self.finished:
                self.commands += 1
                self.seconds += seconds


_request_work: ContextVar[_RequestWork | None] = ContextVar(
    "tgdrive_request_work", default=None
)


class DatabaseTimings(CommandListener):
    """Count and time MongoDB commands. It never keeps or logs their contents."""

    def __init__(self) -> None:
        self.commands = RecentTimings()

    def _finished(self, event: CommandSucceededEvent | CommandFailedEvent) -> None:
        seconds = event.duration_micros / 1_000_000
        self.commands.add(seconds)
        work = _request_work.get()
        if work is not None:
            work.add(seconds)

    def started(self, event: CommandStartedEvent) -> None:
        pass

    def succeeded(self, event: CommandSucceededEvent) -> None:
        self._finished(event)

    def failed(self, event: CommandFailedEvent) -> None:
        self._finished(event)


DATABASE = DatabaseTimings()
# Applies to every client created later. The MongoDB module imports this one.
monitoring.register(DATABASE)


class MeasuredWriteLock:
    """The catalog's re-entrant write lock, with its waiting and holding times."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._depth = 0
        self._acquired_at = 0.0
        self.waited = RecentTimings()
        self.held = RecentTimings()

    def __enter__(self) -> MeasuredWriteLock:
        started = time.monotonic()
        self._lock.acquire()
        self._depth += 1
        if self._depth == 1:
            self._acquired_at = time.monotonic()
            self.waited.add(self._acquired_at - started)
        return self

    def __exit__(self, *_: object) -> None:
        self._depth -= 1
        held = time.monotonic() - self._acquired_at if self._depth == 0 else None
        self._lock.release()
        if held is None:
            return
        self.held.add(held)
        if held >= SLOW_WRITE_LOCK_SECONDS:
            logger.warning(
                "One catalog change took %.1f s; other changes waited for it", held
            )

    def _is_owned(self) -> bool:
        return self._depth > 0 and self._lock._is_owned()  # type: ignore[attr-defined]


class EventLoopMonitor:
    """Notice when something blocks the event loop and with it every request."""

    INTERVAL = 0.05

    def __init__(self) -> None:
        self.delays = RecentTimings()
        self._timer: asyncio.TimerHandle | None = None
        self._due = 0.0
        self._warned_at: float | None = None
        self._unreported = 0

    def start(self) -> None:
        self._schedule(asyncio.get_running_loop())

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _schedule(self, loop: asyncio.AbstractEventLoop) -> None:
        self._due = time.monotonic() + self.INTERVAL
        self._timer = loop.call_later(self.INTERVAL, self._tick, loop)

    def _tick(self, loop: asyncio.AbstractEventLoop) -> None:
        self.observe(max(0.0, time.monotonic() - self._due))
        self._schedule(loop)

    def observe(self, delay: float) -> None:
        self.delays.add(delay)
        if delay < FREEZE_SECONDS:
            return
        now = time.monotonic()
        if (
            self._warned_at is not None
            and now - self._warned_at < FREEZE_WARNING_INTERVAL
        ):
            self._unreported += 1
            return
        logger.warning(
            "The server did not react for %.0f ms; every request and stream "
            "waited. Freezes since the last message: %d",
            delay * 1000,
            self._unreported + 1,
        )
        self._warned_at, self._unreported = now, 0


class RouteTimings:
    """Time to first byte and database work per route over the last minutes."""

    def __init__(self) -> None:
        # Rows of [minute, count, errors, seconds, worst, commands, database
        # seconds]. Route templates are a fixed set, so this stays small.
        self._routes: dict[str, deque[list[float]]] = {}

    def add(self, route: str, seconds: float, status: int, work: _RequestWork) -> None:
        minute = time.monotonic() // 60
        rows = self._routes.setdefault(route, deque(maxlen=WINDOW_MINUTES))
        if not rows or rows[-1][0] != minute:
            rows.append([minute, 0, 0, 0.0, 0.0, 0, 0.0])
        row = rows[-1]
        row[1] += 1
        row[2] += status >= 500
        row[3] += seconds
        row[4] = max(row[4], seconds)
        row[5] += work.commands
        row[6] += work.seconds

    def snapshot(self) -> list[dict[str, Any]]:
        """The routes that took the most time in total, slowest first."""
        oldest = time.monotonic() // 60 - WINDOW_MINUTES
        totals = []
        for route, rows in self._routes.items():
            recent = [row for row in rows if row[0] > oldest]
            if recent:
                count, errors, seconds, _, commands, database = (
                    sum(row[index] for row in recent) for index in range(1, 7)
                )
                worst = max(row[4] for row in recent)
                totals.append(
                    (route, count, errors, seconds, worst, commands, database)
                )
        totals.sort(key=lambda total: total[3], reverse=True)
        return [
            {
                "route": route,
                "count": int(count),
                "errors": int(errors),
                "average_ms": round(seconds / count * 1000, 3),
                "max_ms": round(worst * 1000, 3),
                "average_database_commands": round(commands / count, 1),
                "average_database_ms": round(database / count * 1000, 3),
            }
            for route, count, errors, seconds, worst, commands, database in totals[
                :MAX_ROUTES
            ]
        ]


class RequestTimingMiddleware:
    """Time each request until its answer starts, with its database commands."""

    def __init__(self, app: ASGIApp, *, routes: RouteTimings) -> None:
        self.app = app
        self.routes = routes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        work = _RequestWork()
        started = time.monotonic()

        def record(status: int) -> None:
            if work.finished:
                return
            work.finished = True
            # Paths can contain share tokens and IDs; route templates cannot.
            template = getattr(scope.get("route"), "path", None)
            self.routes.add(
                f"{scope['method']} {template}" if template else "Other",
                time.monotonic() - started,
                status,
                work,
            )

        async def timed_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                record(message["status"])
            await send(message)

        token = _request_work.set(work)
        try:
            await self.app(scope, receive, timed_send)
        except Exception:
            record(500)
            raise
        finally:
            work.finished = True
            _request_work.reset(token)


def measure_round_trip(backend: MongoBackend) -> float:
    """The fastest of a few pings in seconds; the first may open a connection."""
    backend.ping()
    samples = []
    for _ in range(3):
        started = time.perf_counter()
        backend.ping()
        samples.append(time.perf_counter() - started)
    return min(samples)


def warn_about_distance(seconds: float) -> None:
    if seconds > SLOW_ROUND_TRIP_SECONDS:
        logger.warning(
            "MongoDB takes %.0f ms to answer. Most actions need several answers, so "
            "the drive will feel slow. Run MongoDB on the same server or in the "
            "same region.",
            seconds * 1000,
        )


def timings_snapshot(state: Any, runtime: Any) -> dict[str, Any]:
    """Readings for the Performance API; durations cover the last minutes."""
    backend = getattr(runtime, "mongo", None)
    round_trip = getattr(runtime, "database_round_trip", None)
    healthy_until = getattr(backend, "_healthy_until", None)
    lock = getattr(backend, "_write_lock", None)
    monitor: EventLoopMonitor | None = getattr(state, "event_loop", None)
    routes: RouteTimings | None = getattr(state, "route_timings", None)
    return {
        "window_seconds": WINDOW_MINUTES * 60,
        "database": {
            "startup_round_trip_ms": (
                round(round_trip * 1000, 3) if round_trip is not None else None
            ),
            "commands": DATABASE.commands.snapshot(),
            "ownership_valid_seconds": (
                round(max(0.0, healthy_until - time.monotonic()), 1)
                if isinstance(healthy_until, int | float)
                else None
            ),
        },
        "write_lock": (
            {"waited": lock.waited.snapshot(), "held": lock.held.snapshot()}
            if isinstance(lock, MeasuredWriteLock)
            else None
        ),
        "event_loop_delay": monitor.delays.snapshot() if monitor else None,
        "threads": worker_pools_snapshot(),
        "routes": routes.snapshot() if routes else [],
    }

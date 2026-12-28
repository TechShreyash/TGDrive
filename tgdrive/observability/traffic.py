"""Bounded process counters for delivered HTTP bytes, separate from origin traffic."""

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass
from typing import TypedDict
from urllib.parse import parse_qs

from tgdrive.media.media_scheduler import (
    MediaFairScope,
    media_fair_scope,
    media_priority,
)
from tgdrive.webdav.paths import is_webdav

logger = logging.getLogger(__name__)
HISTORY_SECONDS = 300
MAX_SAMPLE_GAP_SECONDS = 30


class TrafficSample(TypedDict):
    at: float
    requests: int
    active: int
    download_bytes: int
    upload_bytes: int
    errors: int


class TrafficSnapshot(TrafficSample):
    download_bytes_per_second: float | None
    upload_bytes_per_second: float | None
    started_at: float
    history: list[TrafficSample]
    history_window_seconds: int


@dataclass
class _RequestWorkload:
    # Inner middleware can copy the ASGI scope before the route classifies it.
    kind: str


class TrafficCounters:
    def __init__(self):
        from tgdrive.observability.performance_diagnosis import (
            WORKLOAD_KINDS,
            PerformanceDiagnosis,
        )
        from tgdrive.observability.resource_metrics import ResourceMetrics

        self.resources = ResourceMetrics()
        self.workload: dict[str, int] = dict.fromkeys(WORKLOAD_KINDS, 0)
        self.diagnosis = PerformanceDiagnosis(self.workload)
        self.started_at = time.time()
        self.requests = 0
        self.active = 0
        self.download_bytes = 0
        self.upload_bytes = 0
        self.errors = 0
        self.history: deque[TrafficSample] = deque(maxlen=120)
        self._last_sample = 0

    def classify(self, scope, kind):
        if kind not in self.workload:
            raise ValueError("Unknown aggregate workload kind")
        workload = scope.get("tgdrive.workload")
        if workload is None or workload.kind == kind:
            return
        self.workload[workload.kind] -= 1
        self.workload[kind] += 1
        workload.kind = kind

    def snapshot(self) -> TrafficSnapshot:
        now = time.time()
        current: TrafficSample = {
            "at": now,
            "requests": self.requests,
            "active": self.active,
            "download_bytes": self.download_bytes,
            "upload_bytes": self.upload_bytes,
            "errors": self.errors,
        }
        # Never draw a continuous rate across a suspended process or wall-clock jump.
        if (
            self.history
            and not 0 <= now - self.history[-1]["at"] <= MAX_SAMPLE_GAP_SECONDS
        ):
            self.history.clear()
            self._last_sample = 0
        while self.history and self.history[0]["at"] < now - HISTORY_SECONDS:
            self.history.popleft()
        previous = self.history[-1] if self.history else None
        if previous is not None and now - previous["at"] < 1:
            previous = self.history[-2] if len(self.history) > 1 else None
        seconds = now - previous["at"] if previous else 0
        rates = {
            name + "_per_second": (
                max(0, current[name] - previous[name]) / seconds
                if previous is not None and seconds > 0
                else None
            )
            for name in ("download_bytes", "upload_bytes")
        }
        if now - self._last_sample >= 1:
            self._last_sample = now
            self.history.append(current)
        return {
            **current,
            "download_bytes_per_second": rates["download_bytes_per_second"],
            "upload_bytes_per_second": rates["upload_bytes_per_second"],
            "started_at": self.started_at,
            "history": list(self.history),
            "history_window_seconds": HISTORY_SECONDS,
        }


async def sample_performance(
    counters, pool, *, interval=3, history=None, media_cache=None
):
    """Keep recent history without a dashboard; local resource reads use a thread."""
    retry_history_at = 0
    while True:
        try:
            await asyncio.to_thread(counters.resources.sample)
        except Exception:
            logger.exception("Could not sample server resources")
        counters.snapshot()
        snapshot = getattr(pool, "performance_snapshot", None)
        telegram = None
        if callable(snapshot):
            try:
                telegram = snapshot()
            except Exception:
                # Diagnostics must not interrupt file service or terminate sampling.
                logger.exception("Could not sample Telegram activity")
        cache = media_cache
        if cache is None:
            from tgdrive.media.media_reader import peek_media_cache

            cache = peek_media_cache(pool)
        try:
            counters.diagnosis.observe(
                counters,
                telegram,
                cache,
                {
                    slot.name: id(getattr(slot.client, "_media_scheduler", slot.client))
                    for slot in getattr(pool, "_slots", [])
                },
            )
        except Exception:
            logger.exception("Could not sample performance diagnosis")
        if history is not None and (
            history.initialized or time.monotonic() >= retry_history_at
        ):
            try:
                await checkpoint_history(counters, pool, history, telegram=telegram)
            except Exception:
                retry_history_at = time.monotonic() + 60
                logger.exception("Could not checkpoint performance history")
        await asyncio.sleep(interval)


async def checkpoint_history(counters, pool, history, *, telegram=None, force=False):
    samples = counters.resources.value.get("history", [])
    if samples:
        # Counter identities stay process-local, never names in persisted metrics.
        sources = {
            slot.name: id(getattr(slot.client, "_media_scheduler", slot.client))
            for slot in getattr(pool, "_slots", [])
        }
        snapshot = getattr(pool, "performance_snapshot", None)
        if telegram is None and callable(snapshot):
            try:
                telegram = snapshot()
            except Exception:
                # Broken origin diagnostics must not discard HTTP/server history.
                logger.exception("Could not checkpoint Telegram counters")
        await asyncio.to_thread(
            history.observe,
            samples[-1],
            counters.snapshot()
            | {"network": counters.resources.value.get("network", {})},
            telegram,
            sources=sources,
        )
    await asyncio.to_thread(history.flush, force=force)


# Bodies of any size that carry stored content, as opposed to a bounded preview.
FILE_STREAM_ROUTES = frozenset({"/file", "/api/v1/archive-entry"})
# Also paced as file delivery in tgdrive/web/file_bandwidth.py.
PREVIEW_IMAGE_ROUTES = frozenset(
    {"/api/v1/thumbnail", "/api/v1/poster", "/api/v1/storyboard"}
)
_PREVIEW_PATHS = {
    "/api/v1/preview",
    "/api/v1/books",
    "/api/v1/media",
    *PREVIEW_IMAGE_ROUTES,
}


def is_preview_read(scope):
    if scope.get("method") != "GET":
        return False
    path = scope.get("path")
    if path in _PREVIEW_PATHS:
        return True
    if path not in FILE_STREAM_ROUTES:
        return False
    try:
        query = parse_qs(
            scope.get("query_string", b"").decode("ascii"),
            max_num_fields=64,
        )
    except ValueError:
        return False
    truthy = {"1", "true", "on", "yes", "t", "y"}
    if query.get("download", [""])[-1].lower() in truthy:
        return False
    return query.get("preview", [""])[-1].lower() in truthy or any(
        key == b"sec-fetch-dest" and value in {b"image", b"audio", b"video"}
        for key, value in scope.get("headers", ())
    )


class TrafficMiddleware:
    def __init__(self, app, counters, background=None):
        self.app, self.counters, self.background = app, counters, background

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        method = scope.get("method") if is_webdav(path) else None
        reads_file = path in FILE_STREAM_ROUTES or method == "GET"
        tracked = scope["type"] == "http" and (
            reads_file or path.startswith("/api/v1/uploads") or method == "PUT"
        )
        preview = scope["type"] == "http" and is_preview_read(scope)
        if not preview and (not tracked or not reads_file):
            return await self._call(scope, receive, send, tracked)
        fair_scope = scope["tgdrive.media_fair_scope"] = MediaFairScope()
        with media_fair_scope.set(fair_scope):
            if not preview:
                return await self._call(scope, receive, send, tracked)
            with media_priority.set("playback"):
                if self.background is not None:
                    self.background.preview_started()
                awaiting_body = True

                def finish_preview():
                    nonlocal awaiting_body
                    if awaiting_body:
                        awaiting_body = False
                        if self.background is not None:
                            self.background.preview_finished()

                async def preview_send(message):
                    await send(message)
                    if message["type"] == "http.response.body" and (
                        message.get("body") or not message.get("more_body", False)
                    ):
                        finish_preview()

                try:
                    return await self._call(scope, receive, preview_send, tracked)
                finally:
                    finish_preview()

    async def _call(self, scope, receive, send, tracked):
        if not tracked:
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        reads_file = path in FILE_STREAM_ROUTES or (
            is_webdav(path) and scope["method"] == "GET"
        )
        kind = "unknown_file_requests" if reads_file else "upload_requests"
        workload = scope["tgdrive.workload"] = _RequestWorkload(kind)
        self.counters.workload[kind] += 1
        self.counters.active += 1
        self.counters.requests += 1
        failed = False

        async def read():
            message = await receive()
            if message["type"] == "http.request":
                self.counters.upload_bytes += len(message.get("body", b""))
            return message

        async def write(message):
            nonlocal failed
            if message["type"] == "http.response.start" and message["status"] >= 400:
                failed = True
            await send(message)
            if message["type"] == "http.response.body":
                self.counters.download_bytes += len(message.get("body", b""))

        try:
            await self.app(scope, read, write)
        except BaseException:
            failed = True
            raise
        finally:
            scope.pop("tgdrive.workload")
            self.counters.workload[workload.kind] -= 1
            self.counters.active -= 1
            self.counters.errors += int(failed)

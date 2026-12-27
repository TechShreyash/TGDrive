"""Small provider thumbnails with bounded work, never an original-file preview.

Only payloads (including short-lived misses) are cached. Callers must authorize
both before entering this cache and after awaiting it; shares/sessions never
become part of a cache entry.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass
from typing import Any

from tgdrive.media.media_metadata import get_message
from tgdrive.media.media_scheduler import media_priority
from tgdrive.media.port import MediaError, is_retryable_media_error

THUMBNAIL_BYTES = 128 * 1024
THUMBNAIL_DIMENSION = 640


class ThumbnailBusy(Exception):
    """Optional thumbnail work is temporarily unavailable."""


@dataclass(frozen=True)
class Thumbnail:
    content: bytes
    media_type: str

    @property
    def etag(self) -> str:
        return '"' + hashlib.sha256(self.content).hexdigest() + '"'


def image_type(content: bytes) -> str | None:
    # Never serve an SVG/HTML/document body in an image-shaped endpoint.
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


async def load_thumbnail(*, pool: Any, channel_id: int, message_id: int):
    """Use an optional small-image transport; never fall back to stream_media."""
    try:
        async with pool.lease(
            download=True,
            allow_users=True,
            respect_cooldown=True,
            # A viewer is waiting: keep the request's own (preview) priority.
            priority=media_priority.get(),
        ) as client:
            download = getattr(client, "download_thumbnail", None)
            if not callable(download):
                return None
            message = await get_message(client, channel_id, message_id)
            if message is None or getattr(message, "empty", False):
                return None
            pending = download(
                message,
                max_bytes=THUMBNAIL_BYTES,
                target_size=320,
                max_dimension=THUMBNAIL_DIMENSION,
            )
            if not inspect.isawaitable(pending):
                return None
            content = await pending
            if (
                not isinstance(content, bytes)
                or not 0 < len(content) <= THUMBNAIL_BYTES
            ):
                return None
            media_type = image_type(content)
            return Thumbnail(content, media_type) if media_type else None
    except Exception as exc:
        if isinstance(exc, (MediaError, ValueError)) or is_retryable_media_error(
            pool, exc
        ):
            raise ThumbnailBusy from exc
        raise


@dataclass
class _Flight:
    task: asyncio.Task[Thumbnail | None]
    waiters: int = 0
    # Holds a load slot, so the image is on its way.
    started: bool = False
    abandoned: bool = False


class ThumbnailCache:
    """Per-app LRU, bounded loads and pending work, and concurrent coalescing."""

    def __init__(
        self,
        *,
        max_bytes: int = 16 * 1024**2,
        max_entries: int = 2048,
        max_pending: int = 64,
        max_loads: int = 4,
        max_image_bytes: int = THUMBNAIL_BYTES,
        timeout: float = 10,
        ttl: float = 3600,
        missing_ttl: float = 300,
    ) -> None:
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self.max_pending = max_pending
        self.max_image_bytes = max_image_bytes
        self.timeout = timeout
        self.ttl = ttl
        self.missing_ttl = missing_ttl
        self.bytes = 0
        self._entries: OrderedDict[
            tuple[Any, ...], tuple[float, Thumbnail | None, Any]
        ] = OrderedDict()
        self._flights: dict[tuple[tuple[Any, ...], Hashable], _Flight] = {}
        self._slots = asyncio.Semaphore(max_loads)
        self._closed = False

    async def get(
        self,
        key: tuple[Any, ...],
        load: Callable[[], Awaitable[Thumbnail | None]],
        *,
        read_local: Callable[[], Awaitable[Thumbnail | None]] | None = None,
        load_scope: Hashable = None,
        missing_revision: Any = None,
    ) -> Thumbnail | None:
        """Return a cached image, or load it once for everyone waiting.

        `read_local` looks on this server's disk first and needs no load slot.
        """
        if self._closed:
            raise ThumbnailBusy
        self._expire()
        cached = self._entries.get(key)
        if cached is not None:
            if cached[1] is not None or cached[2] == missing_revision:
                self._entries.move_to_end(key)
                return cached[1]
            self._entries.pop(key)
        # The loader can contain a request's authorization checks. Only callers
        # with the same scope can share that task; ready images use the source key.
        flight_key = (key, load_scope)
        flight = self._flights.get(flight_key)
        while flight is not None and flight.abandoned:
            await asyncio.gather(flight.task, return_exceptions=True)
            flight = self._flights.get(flight_key)
        if self._closed:
            raise ThumbnailBusy
        if flight is None:
            if len(self._flights) >= self.max_pending:
                raise ThumbnailBusy
            flight = self._start(flight_key, key, load, read_local, missing_revision)
        flight.waiters += 1
        try:
            # Unlike shield(), wait() stays quiet if the load fails later.
            await asyncio.wait({flight.task})
            return flight.task.result()
        finally:
            flight.waiters -= 1
            # Queued work ends with its last viewer. A load that has started
            # finishes, so the image is ready when the viewer comes back.
            if not flight.waiters and not flight.started and not flight.task.done():
                flight.abandoned = True
                flight.task.cancel()
                await asyncio.gather(flight.task, return_exceptions=True)

    def _start(self, flight_key, key, load, read_local, missing_revision):
        async def fill():
            return await self._fill(flight, key, load, read_local, missing_revision)

        def finished(task):
            if self._flights.get(flight_key) is flight:
                del self._flights[flight_key]
            if not task.cancelled():
                task.exception()  # Nobody may be left to receive it.

        flight = _Flight(asyncio.create_task(fill()))
        self._flights[flight_key] = flight
        flight.task.add_done_callback(finished)
        return flight

    async def _fill(self, flight, key, load, read_local, missing_revision):
        try:
            async with asyncio.timeout(self.timeout):
                result = await read_local() if read_local is not None else None
                if result is None:
                    async with self._slots:
                        flight.started = True
                        result = await load()
        except TimeoutError as exc:
            raise ThumbnailBusy from exc
        # The transport and test/custom adapters both stay under the same cap.
        if result is not None and len(result.content) > self.max_image_bytes:
            result = None
        if result is not None and len(result.content) > self.max_bytes:
            return result
        self._expire()
        cached = self._entries.pop(key, None)
        if cached is not None and cached[1] is not None:
            self._entries[key] = cached
            return cached[1]
        self._entries[key] = (
            time.monotonic() + (self.ttl if result is not None else self.missing_ttl),
            result,
            missing_revision,
        )
        self.bytes += len(result.content) if result is not None else 0
        while self.bytes > self.max_bytes or len(self._entries) > self.max_entries:
            _key, (_deadline, value, _revision) = self._entries.popitem(last=False)
            self.bytes -= len(value.content) if value is not None else 0
        return result

    def _expire(self):
        now = time.monotonic()
        for key, (deadline, value, _revision) in list(self._entries.items()):
            if deadline <= now:
                del self._entries[key]
                self.bytes -= len(value.content) if value is not None else 0

    async def invalidate_file(self, channel: int, message: int):
        source = (channel, message)
        tasks = [
            flight.task
            for (key, _), flight in self._flights.items()
            if key[:2] == source
        ]
        for task in tasks:
            task.cancel()
        for key in list(self._entries):
            if key[:2] == source:
                _, image, _ = self._entries.pop(key)
                if image is not None:
                    self.bytes -= len(image.content)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self):
        self._closed = True
        tasks = [flight.task for flight in self._flights.values()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._flights.clear()
        self._entries.clear()
        self.bytes = 0

"""Adaptive, version-bound HTTP ranges written into one unpublished file."""

from __future__ import annotations

import asyncio
import time
from contextlib import nullcontext
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any

from tgdrive.transfers.remote import (
    RemoteError,
    RemoteHTTPError,
    RemoteIncompleteResponse,
    source_retryable,
)

if TYPE_CHECKING:
    from pathlib import Path

    from tgdrive.transfers.remote import ProgressCallback, RemoteClient
    from tgdrive.transfers.remote_partial import PartialFile

MIB = 1024 * 1024
# A resolved download link can expire; the owner's own link can renew it.
_LINK_REFUSED = frozenset({401, 403, 404, 410})
# After a refused connection, wait this long before trying one more.
_MORE_CONNECTIONS_SECONDS = 120.0


@dataclass(frozen=True, slots=True)
class RangePolicy:
    minimum_size: int = 16 * MIB
    block_size: int = 8 * MIB
    max_connections: int = 8
    sample_seconds: float = 1.0

    def __post_init__(self) -> None:
        if self.block_size <= 0 or self.minimum_size < 2 * self.block_size:
            raise ValueError(
                "parallel threshold must cover at least two positive blocks"
            )
        if self.max_connections < 1 or self.sample_seconds <= 0:
            raise ValueError("invalid remote range concurrency or sample interval")


class RangeFallback(RemoteError):
    """Discard received bytes and restart once using an ordinary full response."""

    def __init__(self) -> None:
        super().__init__("source cannot safely continue from the received bytes")


class RangeConcurrency:
    """Probe 2 → 4 → 8, keeping a lower width when added streams do not help.

    Each decision uses the mean of three samples and skips the first sample after
    a change, while new connections still start. A settled width is probed again.
    """

    SAMPLES = 3
    PROBE_AGAIN = 15

    def __init__(self, maximum: int) -> None:
        self.maximum = maximum
        self.target = min(2, maximum)
        self.accepted = self.target
        self.rate = 0.0
        self.probing = False
        self.slow = 0
        self._settled = 0
        self._skip = True
        self._samples: list[float] = []

    def _set(self, target: int) -> None:
        self.target = target
        self._skip = True
        self._samples.clear()

    def observe(self, rate: float) -> int:
        if rate <= 0:
            return self.target
        if self._skip:
            self._skip = False
            return self.target
        self._samples.append(rate)
        if len(self._samples) < self.SAMPLES:
            return self.target
        rate = sum(self._samples) / self.SAMPLES
        self._samples.clear()
        if self.probing:
            self.probing = False
            if rate < self.rate * 1.10:
                self._settled = self.PROBE_AGAIN
                self._set(self.accepted)
                return self.target
            self.accepted, self.rate = self.target, rate
        elif not self.rate:
            self.rate = rate
        elif self._settled or self.target == self.maximum:
            self._settled = max(0, self._settled - 1)
            self.slow = self.slow + 1 if rate < self.rate * 0.7 else 0
            if self.slow >= 2 and self.target > 2:
                self.accepted = max(2, self.target // 2)
                self.rate, self.slow = rate, 0
                self._settled = self.PROBE_AGAIN
                self._set(self.accepted)
                return self.target
            if self._settled or self.target == self.maximum:
                return self.target
            # Compare the next probe with the speed now, not with an old one.
            self.rate, self.slow = rate, 0
        if self.target < self.maximum:
            self.probing = True
            self._set(min(self.maximum, self.target * 2))
        return self.target


def _retry_after(value: str | None) -> float:
    if value is not None:
        try:
            return max(0.0, float(int(value)))
        except ValueError, OverflowError:
            try:
                return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
            except ValueError, TypeError, OverflowError:
                pass
    return 1.0


async def download_ranges(
    client: RemoteClient,
    partial: PartialFile,
    url: str,
    directory: Path,
    cancel_event: asyncio.Event | None,
    progress: ProgressCallback | None,
    *,
    parallel: bool,
    initial: Any = None,
) -> None:
    """Fetch every missing range, keeping finished bytes when a request fails.

    ``initial`` is an unfinished full response positioned at the first missing
    byte. ``url`` is the owner's URL, used again when the resolved one expires.
    The last failure is raised once no request is left running.
    """
    size, version = partial.size, partial.version
    assert size is not None and version is not None
    policy = client.range_policy
    controller = RangeConcurrency(policy.max_connections)
    ticket = client._download_ticket.get()
    wide = parallel and size - partial.written >= policy.minimum_size
    block_size = policy.block_size
    # Running workers, and how many of them hold a response the source accepted.
    live = delivering = 0
    paused_until = 0.0
    more_connections_at = time.monotonic() + _MORE_CONNECTIONS_SECONDS
    failure: Exception | None = None
    accepted_range = False
    # Wakes the full response when a range is accepted or a worker ends.
    settled = asyncio.Event()
    progress_lock = asyncio.Lock()
    workers: set[asyncio.Task[None]] = set()
    cancelled = asyncio.create_task(cancel_event.wait()) if cancel_event else None

    def width() -> int:
        if not wide or (ticket is not None and not ticket.full_speed):
            return 1
        return min(controller.target, partial.connections or policy.max_connections)

    async def request(start: int, end: int) -> Any:
        """Open one range, refusing any reply that is not the same version."""
        renewing, current = partial.renew, partial.url
        response, final_url = await client._request_following_redirects(
            url if renewing else current,
            headers={
                "Accept-Encoding": "identity",
                "Range": f"bytes={start}-{end - 1}",
                "If-Range": version.condition,
            },
            cancel_event=cancel_event,
        )
        accepted = False
        try:
            if partial.continues(response, start, end) and (
                partial.same_source(final_url) if renewing else final_url == current
            ):
                if renewing:
                    partial.url, partial.renew = final_url, False
                accepted = True
                return response
            error = RemoteHTTPError(
                response.status,
                final_url,
                retry_after=client._header(response.headers, "Retry-After"),
            )
            if response.status in _LINK_REFUSED and (not renewing or delivering):
                # Either the link expired, or only this extra request is refused.
                partial.renew = True
                raise error
            if source_retryable(error):
                raise error
            raise RangeFallback
        finally:
            if not accepted:
                await client._release_response(response)

    async def fetch(start: int, end: int, body: Any = None) -> bool:
        """Write one range; on a temporary failure return its unwritten rest."""
        nonlocal delivering, accepted_range
        cursor = start
        response: Any = None
        try:
            async with client._range_slots if wide and body is None else nullcontext():
                if body is None:
                    response = await request(start, end)
                    delivering += 1
                    accepted_range = True
                    settled.set()
                content = (response if body is None else body).content
                while cursor < end:
                    chunk = await client._read_chunk(
                        content, cancel_event, min(client.chunk_size, end - cursor)
                    )
                    if not chunk:
                        partial.empty_replies += cursor == start
                        if partial.empty_replies >= 2:
                            # Its ranges never deliver; a full response may.
                            raise RangeFallback
                        raise RemoteIncompleteResponse(
                            f"remote range ended at {cursor} of {end} bytes"
                        )
                    if len(chunk) > end - cursor:
                        raise RangeFallback
                    await client._disk_io(
                        client._write_chunk, partial.file, chunk, directory, cursor
                    )
                    cursor += len(chunk)
                    partial.empty_replies = 0
                    async with progress_lock:
                        partial.written += len(chunk)
                        await client._report_progress(progress, partial.written, size)
                if body is None and await client._read_chunk(content, cancel_event, 1):
                    raise RangeFallback
        except Exception as error:
            if not source_retryable(error) and not isinstance(error, RemoteHTTPError):
                raise
            note_failure(error, refused=cursor == start)
            return False
        finally:
            delivering -= response is not None
            partial.give_back(cursor, end)
            await client._release_response(response)
        return True

    def note_failure(error: Exception, *, refused: bool) -> None:
        """Keep the other requests running, with fewer connections if refused."""
        nonlocal failure, paused_until, more_connections_at
        failure = error
        now, pause = time.monotonic(), 1.0
        if refused:
            partial.connections = max(1, live - 1)
            more_connections_at = now + _MORE_CONNECTIONS_SECONDS
        if isinstance(error, RemoteHTTPError) and error.retry_after is not None:
            pause = max(pause, _retry_after(error.retry_after))
        paused_until = max(paused_until, now + pause)

    async def worker(claim: tuple[int, int] | None, body: Any = None) -> None:
        nonlocal block_size, live, delivering
        delivering += body is not None
        try:
            while claim is not None:
                client._raise_if_cancelled(cancel_event)
                start, end = claim
                began = time.monotonic()
                if not await fetch(start, end, body):
                    return
                if body is not None:
                    # The full response stays useful while no range overtook it.
                    claim = partial.take(policy.block_size, at=end)
                    while claim is None and live > 1 and not accepted_range:
                        # Do not give it up while every range may be refused.
                        settled.clear()
                        await settled.wait()
                        claim = partial.take(policy.block_size, at=end)
                    continue
                elapsed = time.monotonic() - began
                if elapsed > 0:
                    # Aim for two seconds per request, avoiding both a swarm of
                    # tiny ranges and huge final intervals that strand peers.
                    block_size = min(
                        64 * MIB,
                        max(policy.block_size, int((end - start) / elapsed * 2)),
                    )
                claim = next_claim() if live <= width() else None
        finally:
            live -= 1
            delivering -= body is not None
            settled.set()
            await client._release_response(body)

    def next_claim() -> tuple[int, int] | None:
        if not parallel:
            return partial.take()
        remaining = sum(end - start for start, end in partial.missing)
        fair_block = max(policy.block_size, remaining // width())
        limit = min(block_size, fair_block)
        if initial is not None and partial.connections is not None:
            # Another refusal must not cut off the full response, which reads on
            # from the front.
            return partial.take_last(limit)
        return partial.take(limit)

    def spawn(claim: tuple[int, int] | None, body: Any = None) -> None:
        nonlocal live
        live += 1
        workers.add(asyncio.create_task(worker(claim, body)))

    def fill() -> None:
        while partial.missing and live < width() and time.monotonic() >= paused_until:
            spawn(next_claim())

    try:
        if initial is not None:
            spawn(partial.take(policy.block_size), initial)
        fill()
        sampled_at, sampled_bytes = time.monotonic(), partial.written
        while workers:
            waiting = workers | ({cancelled} if cancelled is not None else set())
            done, _ = await asyncio.wait(
                waiting,
                timeout=policy.sample_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            client._raise_if_cancelled(cancel_event)
            for task in workers.intersection(done):
                workers.remove(task)
                task.result()
            now = time.monotonic()
            if partial.connections is not None and now >= more_connections_at:
                partial.connections = min(
                    partial.connections + 1, policy.max_connections
                )
                more_connections_at = now + _MORE_CONNECTIONS_SECONDS
            if now - sampled_at >= policy.sample_seconds:
                if live == controller.target:
                    controller.observe(
                        (partial.written - sampled_bytes) / (now - sampled_at)
                    )
                sampled_at, sampled_bytes = now, partial.written
            fill()
        if partial.missing or partial.written != size:
            raise failure or RangeFallback()
    finally:
        pending: set[asyncio.Task[Any]] = set(workers)
        if cancelled is not None:
            pending.add(cancelled)
        for task in pending:
            if not task.done():
                task.cancel()
        # All positioned writes must finish before the caller can close, keep or
        # delete the file. A second shutdown cancellation cannot skip that drain.
        drain = asyncio.gather(*pending, return_exceptions=True)
        interrupted = False
        while not drain.done():
            try:
                await asyncio.shield(drain)
            except asyncio.CancelledError:
                interrupted = True
        if interrupted:
            raise asyncio.CancelledError

"""Adaptive read-ahead, scratch budget, and pooled media streaming pipeline."""

from __future__ import annotations

import asyncio
import itertools
import math
import secrets
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol, cast

from tgdrive.core import encryption
from tgdrive.core.concurrency import owned_cpu
from tgdrive.media.media_metadata import get_message
from tgdrive.media.media_scheduler import (
    MediaAdmissionTurns,
    MediaPriority,
    MediaTransfer,
    ReassignMediaRead,
    current_fair_group,
    effective_priority,
    fair_group_ranks,
    media_fair_scope,
    media_priority,
    read_alternative,
)
from tgdrive.media.port import (
    MEDIA_BLOCK_BYTES,
    BlockKey,
    MediaQueueFull,
    StoredDocument,
    TelegramFileNotFound,
    TelegramMediaClient,
    TelegramMediaPort,
    block_identity_for,
    classify_media_error,
    is_retryable_media_error,
    reads_directly,
)

if TYPE_CHECKING:
    from tgdrive.media.media_reader import MediaReadCache

BLOCK = MEDIA_BLOCK_BYTES
HEAD_WAIT_SECONDS = 30
# A viewer who reads nothing for this long may lose its place to one that has
# waited longer than active viewers normally take to finish a block.
STALLED_SECONDS = 60
PATIENCE_SECONDS = 2
# A silent or lost connection is retried this long before a download breaks off.
READ_RETRY_SECONDS = 90
# So often one block may leave an account that is too slow for a faster one.
MAX_HANDOFFS = 3


class Checksum(Protocol):
    """The part of a hashlib object that takes the bytes of a stream."""

    def update(self, data: bytes, /) -> None: ...


async def decrypted(nonce: str | None, offset: int, data: bytes) -> bytes:
    """The plain bytes of one block that starts at ``offset`` in its document."""
    if nonce is None:
        return data
    return await owned_cpu(len(data), encryption.crypt, nonce, offset, data)


@dataclass(slots=True)
class DeliveryPace:
    """What one stored part learned about the delivery, for the part after it.

    A file with several parts is one download to its reader. Without this, every
    part would begin with the two blocks of an unknown reader.
    """

    window: int = 0
    rate: float | None = None
    latency: float | None = None


class _AdaptiveReadAhead:
    """Size a response pipeline from demonstrated delivery, not codec bitrate.

    Consumer advancement includes HTTP backpressure and waits for the next
    source block. Sampling over time avoids treating an immediate cache burst as
    an unlimited consumer. Source latency supplies the horizon needed to overlap
    Telegram reads; policy, account capacity and scratch remain separate caps.
    """

    def __init__(self, maximum: int, *, clock: Callable[[], float] | None = None):
        self.maximum = max(1, maximum)
        self.window = min(2, self.maximum)
        self.clock = clock or time.monotonic
        self._sample_at = self.clock()
        self._last_consumed_at = self._sample_at
        self._sample_bytes = 0
        self._rate: float | None = None
        self._latency: float | None = None
        self.bulk = False
        self._drain_seconds = 0.0

    def resume(self, pace: DeliveryPace) -> None:
        """Begin with the reader that the previous part already measured."""
        self.window = min(max(self.window, pace.window), self.maximum)
        self._rate, self._latency = pace.rate, pace.latency

    def remember(self, pace: DeliveryPace) -> None:
        pace.window, pace.rate, pace.latency = self.window, self._rate, self._latency

    def observe_fetch(self, elapsed: float) -> None:
        elapsed = max(0.001, elapsed)
        self._latency = (
            elapsed if self._latency is None else self._latency * 0.75 + elapsed * 0.25
        )

    def consumed(self, size: int, *, consumer_seconds: float | None = None) -> None:
        self._sample_bytes += size
        now = self.clock()
        if consumer_seconds is None:
            consumer_seconds = now - self._last_consumed_at
        self._last_consumed_at = now
        self._drain_seconds += consumer_seconds
        elapsed = now - self._sample_at
        if elapsed < 0.1:
            return
        rate = self._sample_bytes / elapsed
        if self.bulk and self._latency is not None:
            # Origin stalls leave the HTTP consumer idle. Only time actually
            # spent yielding bytes is evidence that the downstream link is full.
            rate = self._sample_bytes / max(0.001, self._drain_seconds)
        if consumer_seconds >= 0.1:
            # A paused send must not inherit the fast bytes accumulated just
            # before it. Source waits are measured separately by the caller.
            rate = min(rate, size / consumer_seconds)
        # Slow consumers reduce speculation promptly. Sustained faster delivery
        # must demonstrate itself over successive samples before using more RAM.
        self._rate = (
            rate
            if self._rate is None or rate < self._rate
            else min(self._rate * 2, self._rate * 0.5 + rate * 0.5)
        )
        horizon = max(0.25, 2 * (self._latency or 0))
        target = min(self.maximum, max(2, 1 + math.ceil(self._rate * horizon / BLOCK)))
        self.window = min(target, max(2, self.window * 2))
        self._sample_bytes = 0
        self._drain_seconds = 0.0
        self._sample_at = now

    @property
    def idle_seconds(self) -> float:
        return max(1.0, 3 * (self._latency or 0))

    def idle(self) -> None:
        # No consumer progress: retain only the yielded head. Its speculative
        # neighbours are disposable; a later advancement starts a fresh probe.
        self.window = 1
        self._rate = None
        self._drain_seconds = 0.0
        self._sample_at = self.clock()
        self._last_consumed_at = self._sample_at
        self._sample_bytes = 0


class _ScratchBudget:
    """Global MiB reservations with FIFO heads and reclaimable read-ahead.

    An awaited or yielded head stays owned until its consumer advances or closes.
    Speculative frames can be reclaimed from a suspended reader when a new head
    needs space. In-flight frames release only after their cancellation cleanup.
    """

    def __init__(self, maximum: int):
        self.limit = max(2, maximum // BLOCK)
        self.used = self.peak = self.waiters = 0
        self.foreground_waiters = 0
        self._turns = MediaAdmissionTurns()
        # Each waiting head is the event that wakes it.
        self._heads: list[asyncio.Event] = []
        self._head_groups: dict[asyncio.Event, tuple[Any, str]] = {}
        self._last_group: Any = object()
        self._streams: set[_StreamFrames] = set()

    def try_acquire(self) -> bool:
        if self.waiters or self.used >= self.limit:
            return False
        self.used += 1
        self.peak = max(self.peak, self.used)
        return True

    def _first(self) -> asyncio.Event:
        """The waiting head whose turn it is."""
        ranks = fair_group_ranks(
            (self._head_groups[item][0] for item in self._heads), self._last_group
        )
        return min(
            self._heads,
            key=lambda item: (
                self._turns.rank(self._head_groups[item][1]),
                ranks[self._head_groups[item][0]],
            ),
        )

    def _wake_first(self) -> None:
        # Only the first head can use a change. Waking all of them would make
        # every freed block cost time for every waiting viewer.
        if self._heads:
            self._first().set()

    def _end_stalled(self, waiting_since: float) -> float | None:
        """End the longest-stalled response, or say how soon one may be ended."""
        stalled = min(
            (stream for stream in self._streams if stream.stalled_since is not None),
            key=lambda stream: cast(float, stream.stalled_since),
            default=None,
        )
        if stalled is None or stalled.stalled_since is None:
            return None
        remaining = (
            max(
                stalled.stalled_since + STALLED_SECONDS,
                waiting_since + PATIENCE_SECONDS,
            )
            - asyncio.get_running_loop().time()
        )
        if remaining > 0:
            return remaining
        stalled.end()
        return None

    async def acquire(self, *, foreground: bool = True, playback: bool = False) -> None:
        priority = "playback" if playback else "demand" if foreground else "preload"
        if not self._heads and self.used < self.limit:
            self._turns.admitted(priority)
            self.used += 1
            self.peak = max(self.peak, self.used)
            return
        ticket = asyncio.Event()
        self._heads.append(ticket)
        self._head_groups[ticket] = (
            current_fair_group() if foreground else None,
            priority,
        )
        self.waiters += 1
        self.foreground_waiters += int(foreground)
        waiting_since = asyncio.get_running_loop().time()
        try:
            while True:
                ticket.clear()
                recheck_after = None
                if self._first() is ticket:
                    if self.used >= self.limit:
                        # Prefer the largest speculative window and reclaim its
                        # farthest block. Never revoke its awaited/yielded head.
                        streams = sorted(
                            self._streams,
                            key=lambda stream: stream.speculative_count,
                            reverse=True,
                        )
                        for stream in streams:
                            if stream.reclaim_one():
                                break
                        else:
                            # Only blocks held by viewers are left. One who
                            # stopped reading may go: players and browsers
                            # resume from the missing byte.
                            if foreground:
                                recheck_after = self._end_stalled(waiting_since)
                    if self.used < self.limit:
                        self._turns.admitted(self._head_groups[ticket][1])
                        self._last_group = self._head_groups[ticket][0]
                        self.used += 1
                        self.peak = max(self.peak, self.used)
                        return
                with suppress(TimeoutError):
                    async with asyncio.timeout(recheck_after):
                        await ticket.wait()
        finally:
            self._heads.remove(ticket)
            del self._head_groups[ticket]
            if not self._heads:
                self._last_group = object()
            self.waiters -= 1
            self.foreground_waiters -= int(foreground)
            self._wake_first()

    def release(self) -> None:
        if self.used <= 0:
            raise RuntimeError("Media scratch reservation underflow")
        self.used -= 1
        self._wake_first()

    def resize(self, maximum: int) -> None:
        self.limit = max(2, maximum // BLOCK)
        self._wake_first()


class _StreamFrames:
    """Own stream tasks independently of a suspended generator's consumer."""

    def __init__(
        self,
        scratch: _ScratchBudget,
        read: Callable[[int], Coroutine[Any, Any, bytes]],
    ):
        self.scratch, self.read = scratch, read
        self.frames: dict[int, _StreamFrame] = {}
        self.retiring: set[_StreamFrame] = set()
        self.wanted = 1
        self.origin_limited_by_scratch = False
        self.consumer = media_fair_scope.get()
        self._yielded_at: float | None = None
        scratch._streams.add(self)

    def yielded(self, waiting: bool) -> None:
        self._yielded_at = asyncio.get_running_loop().time() if waiting else None

    @property
    def stalled_since(self) -> float | None:
        """When an HTTP viewer last took a block, if one is still being sent."""
        if self.consumer is None or self.consumer.end_response is None:
            return None
        return self._yielded_at

    def end(self) -> None:
        self._yielded_at = None
        if self.consumer is not None and self.consumer.end_response is not None:
            self.consumer.end_response()

    @property
    def speculative_count(self) -> int:
        return sum(not frame.head for frame in self.frames.values())

    def schedule(self, index: int, *, head: bool = False) -> _StreamFrame:
        try:
            task = asyncio.create_task(self.read(index))
        except BaseException:
            self.scratch.release()
            raise
        frame = _StreamFrame(self, index, task, head)
        self.frames[index] = frame
        return frame

    def reclaim_one(self) -> bool:
        for index in sorted(self.frames, reverse=True):
            frame = self.frames[index]
            if not frame.head:
                self.retire(frame)
                return True
        return False

    def trim(self, index: int, quota: int) -> None:
        for following in sorted(self.frames, reverse=True):
            frame = self.frames[following]
            if not frame.head and (
                following >= index + quota or len(self.frames) > quota
            ):
                self.retire(frame)

    def release(self, frame: _StreamFrame) -> None:
        if self.frames.get(frame.index) is frame:
            del self.frames[frame.index]
        frame.task = None
        if not frame.released:
            frame.released = True
            self.scratch.release()

    def retire(self, frame: _StreamFrame) -> None:
        self.frames.pop(frame.index, None)
        task = frame.task
        if task is None:
            return
        if task.done():
            frame.finish(task)
        else:
            self.retiring.add(frame)
            task.add_done_callback(frame.finish)
            task.cancel()

    async def close(self) -> None:
        self.scratch._streams.discard(self)
        for frame in list(self.frames.values()):
            self.retire(frame)
        interrupted = False
        if self.retiring:
            cleanup = asyncio.gather(
                *(frame.task for frame in self.retiring if frame.task is not None),
                return_exceptions=True,
            )
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    interrupted = True
            cleanup.result()
        if interrupted:
            raise asyncio.CancelledError


class _StreamFrame:
    def __init__(
        self,
        owner: _StreamFrames,
        index: int,
        task: asyncio.Task[bytes] | None,
        head: bool,
    ):
        self.owner, self.index, self.task = owner, index, task
        self.head, self.released = head, False

    def finish(self, task: asyncio.Task[bytes]) -> None:
        # Consume speculative errors without making them escape a different
        # request. The original reader retries that offset if it needs it later.
        with suppress(BaseException):
            task.result()
        self.owner.retiring.discard(self)
        self.owner.release(self)


def pooled_block_identity(
    pool: object, message: object, offset: int = 0
) -> tuple[BlockKey, int] | None:
    if callable(getattr(pool, "download_capacity", None)):
        return block_identity_for(pool, message, offset)
    return None


# Timeouts and lost connections pass. Wrong contents do not.
_TEMPORARY_ERRORS = (TimeoutError, ConnectionError)


async def _close_iterator(iterator: object) -> None:
    aclose = getattr(iterator, "aclose", None)
    if callable(aclose):
        await cast(Awaitable[None], aclose())


async def stream_pooled_media(
    pool: TelegramMediaPort,
    client: TelegramMediaClient | None,
    message: object,
    *,
    channel: int,
    limit: int,
    offset: int,
    background: bool = False,
    authorize: Callable[[], Awaitable[None]] | None = None,
    request_id: str | None = None,
    retain_hot: bool = False,
    transfer: MediaTransfer | None = None,
    cache: MediaReadCache | None = None,
    nonce: str | None = None,
    checksum: Checksum | None = None,
    pace: DeliveryPace | None = None,
    repeat: int = 1,
    progress: Callable[[int], object] | None = None,
    _read_ahead_cls: type[_AdaptiveReadAhead] | None = None,
    _cache_resolver: Callable[[TelegramMediaPort], MediaReadCache] | None = None,
) -> AsyncGenerator[bytes]:
    """Authorization precedes every cache read; validation every Telegram read.

    ``message`` is a validated message and the client that fetched it, or a
    ``StoredDocument`` and no client. Each worker binds the same document through
    its own account. Content keys include channel, message, immutable
    document/rendition, size and block index. Cached payloads are shared across
    clients; Telegram access hashes are not.

    ``nonce`` is the one the catalog stores for an encrypted document. ``checksum``
    gets every yielded block in order, before the last access check. ``pace`` is
    shared by the parts of one file, read one after the other. Only for an ``intake``,
    ``repeat`` reads the same blocks several times like one longer file, and
    ``progress`` gets the size of each block that arrived, also out of order.
    """
    if limit <= 0:
        return
    if authorize is not None:
        await authorize()
    identity = pooled_block_identity(pool, message, offset)
    if identity is None:
        assert client is not None
        iterator = client.stream_media(message, limit=limit, offset=offset)
        position = offset * BLOCK
        try:
            async for data in iterator:
                data = await decrypted(nonce, position, data)
                position += len(data)
                if checksum is not None:
                    await owned_cpu(len(data), checksum.update, data)
                if authorize is not None:
                    await authorize()
                yield data
        finally:
            await _close_iterator(iterator)
        return

    if (
        transfer is None
        and not background
        and effective_priority(media_priority.get()) == "playback"
    ):
        transfer = "preview"
    preview = transfer in {"preview", "playback"}
    intake = transfer == "intake"
    request_id = request_id or f"read-{secrets.token_urlsafe(12)}"
    if cache is not None:
        active_cache = cache
    elif _cache_resolver is not None:
        active_cache = _cache_resolver(pool)
    else:
        from tgdrive.media.media_reader import media_cache_for

        active_cache = media_cache_for(pool)
    active_cache.refresh_capacity()
    source = getattr(message, "native", message)
    message_id = int(cast(Any, source).id)
    quality = getattr(message, "variant_id", None)
    stored = message if isinstance(message, StoredDocument) else None
    bindings: dict[int, object] = {} if stored else {id(client): message}
    locks: dict[int, asyncio.Lock] = {}
    # Any account's copy of the message tells which data center has the file.
    located: object = None if stored else message

    async def bind(account: TelegramMediaClient) -> object:
        key = id(account)
        async with locks.setdefault(key, asyncio.Lock()):
            if key not in bindings:
                if stored is not None:
                    fresh = await active_cache.messages.get(
                        account, channel, message_id
                    )
                    stored.check(pool, fresh)
                    bindings[key] = fresh
                    return fresh
                fresh = await get_message(account, channel, message_id)
                if fresh is None:
                    raise FileNotFoundError("Stored Telegram message was removed")
                if quality is not None:
                    selector = cast(Any, account).select_media_variant
                    fresh = selector(fresh, quality)
                if block_identity_for(pool, fresh, offset) != identity:
                    raise FileNotFoundError("Stored Telegram media changed")
                bindings[key] = fresh
            return bindings[key]

    async def fetch_remote(index: int) -> bytes:
        nonlocal located
        previous: list[TelegramMediaClient] = []
        give_up = time.monotonic() + READ_RETRY_SECONDS

        def is_last(attempt: int, *, temporary: bool) -> bool:
            return attempt >= 2 and not (temporary and time.monotonic() < give_up)

        probe = (
            getattr(pool, "has_fast_download_alternative", None)
            if transfer and not background
            else None
        )
        handoffs = 0
        for turn in itertools.count():
            # A block that moved to a faster account has not failed.
            attempt = turn - handoffs
            if attempt > 2:
                await asyncio.sleep(1)  # Only a longer problem gets here.
            preferred = client if index == offset and turn == 0 else None
            guessed = located is None
            overtaken = probe if handoffs < MAX_HANDOFFS else None
            # On a cold head the validated account already owns this reference.
            # A hint only breaks ties between equally available eligible slots.
            async with pool.lease(
                download=True,
                allow_users=True,
                prefer_premium=True,
                priority=media_priority.get(),
                previous_download_clients=previous,
                preferred_download_client=preferred,
                download_message=located,
                position=index if repeat == 1 else None,
                request_id=request_id,
            ) as account:
                try:
                    with read_alternative.set(
                        overtaken and partial(overtaken, located)
                    ):
                        bound = await bind(account)
                    located = bound
                    if guessed and attempt == 0 and not reads_directly(account, bound):
                        # Connecting to another data center takes seconds, and
                        # asking an account that is connected a tenth of one.
                        continue
                    if getattr(account, "supports_uncached_media", False):
                        iterator = account.stream_media(
                            bound, limit=1, offset=index, use_cache=False
                        )
                    else:
                        iterator = account.stream_media(bound, limit=1, offset=index)
                    started = controller.clock()
                    try:
                        with read_alternative.set(
                            overtaken and partial(overtaken, bound)
                        ):
                            data = await anext(iterator, b"")
                        block = block_identity_for(pool, bound, index)
                        if block is None or len(data) != block[1]:
                            # Validate inside account failover, before the cache
                            # sees any bytes. Empty EOF is a failed read too.
                            raise OSError(
                                "Telegram read ended before the declared block length"
                            )
                        controller.observe_fetch(controller.clock() - started)
                        return data
                    finally:
                        await _close_iterator(iterator)
                except ReassignMediaRead:
                    # The iterator has closed before this lease is released. Keep
                    # useful work on a slow healthy bot eligible for other reads.
                    previous.append(account)
                    if handoffs < MAX_HANDOFFS:
                        handoffs += 1
                    elif attempt >= 2:
                        raise
                except TelegramFileNotFound:
                    # Every bot sees the same channel. Only an optional user
                    # account may lack the message, so a bot confirms it.
                    active_cache.messages.forget(account, channel, message_id)
                    previous.append(account)
                    if attempt >= 2 or pool.kind_of(account) != "user":
                        raise
                except Exception as error:
                    info = classify_media_error(pool, error)
                    if info is not None and info.kind == "flood_wait":
                        await pool.defer_client(
                            account.name, time.time() + max(1, info.seconds)
                        )
                        if is_last(attempt, temporary=True):
                            raise
                        continue
                    active_cache.messages.forget(account, channel, message_id)
                    if not is_retryable_media_error(pool, error):
                        raise
                    problem = await pool.report_failure(account, error)
                    if is_last(attempt, temporary=isinstance(error, _TEMPORARY_ERRORS)):
                        if problem is not None:
                            raise problem from None
                        raise
                    # A temporary failure should not monopolize the next window.
                    bindings.pop(id(account), None)
                    await pool.defer_client(account.name, time.time() + 2)
        raise AssertionError("Every attempt returns, raises or continues")

    async def remote(index: int) -> bytes:
        block = block_identity_for(pool, message, index)
        scope = active_cache.fill_priority(block[0]) if block is not None else None
        token = media_priority.set(scope or ("preload" if background else "demand"))
        try:
            return await fetch_remote(index)
        finally:
            media_priority.reset(token)

    def priority_for(index: int) -> MediaPriority:
        if intake:
            return "preload"
        if preview and index <= head_index + 1:
            return "playback"
        if transfer and index > head_index:
            return "ahead"
        return "demand"

    async def read(index: int) -> bytes:
        index = offset + (index - offset) % limit
        block = block_identity_for(pool, message, index)
        if block is None:
            raise OSError("Telegram block lies outside the validated media")
        if intake:
            # Temporary plaintext belongs only in the private staging file.
            token = media_priority.set("preload")
            try:
                data = await fetch_remote(index)
            finally:
                media_priority.reset(token)
            if progress is not None:
                progress(len(data))
            return await decrypted(nonce, index * BLOCK, data)
        key, expected = block
        return cast(
            bytes,
            await active_cache.get(
                key,
                expected,
                lambda: remote(index),
                nonce=nonce,
                offset=index * BLOCK,
                background=background,
                retain_hot=retain_hot,
                priority=priority_for(index),
            ),
        )

    end = offset + limit * repeat
    scratch = active_cache.scratch
    maximum = (
        active_cache.policy.background_blocks
        if background
        else active_cache.policy.read_ahead_blocks
    )
    # Long attachments can occupy the healthy account lanes on a large pool.
    # Keep ordinary preview speculation bounded independently of pool size.
    if transfer not in {"download", "intake"}:
        maximum = min(maximum, 64)
    read_ahead_cls = _read_ahead_cls or _AdaptiveReadAhead
    controller = read_ahead_cls(
        min(
            maximum,
            max(4, await pool.download_capacity() * 4),
            limit * repeat,
        )
    )
    controller.bulk = transfer in {"download", "intake"} and not background
    if pace is not None:
        controller.resume(pace)
    head_index = offset
    frames = _StreamFrames(scratch, read)

    def refill(index: int) -> None:
        share = max(1, scratch.limit // max(1, active_cache.active_streams))
        frames.wanted = min(controller.window, end - index)
        quota = min(frames.wanted, share)
        if transfer and not background and frames.wanted > share:
            reserved = sum(
                min(share, peer.wanted)
                for peer in scratch._streams
                if peer is not frames
            )
            quota = min(frames.wanted, max(share, scratch.limit - reserved))
        frames.origin_limited_by_scratch = (
            controller.bulk
            and controller._latency is not None
            and frames.wanted > quota
        )
        frames.trim(index, quota)
        for following in range(index + 1, min(end, index + quota)):
            if len(frames.frames) >= quota:
                break
            if following in frames.frames:
                continue
            if not scratch.try_acquire():
                break
            frames.schedule(following)

    active_cache.begin_stream()
    data: bytes | None = None
    frame: _StreamFrame | None = None
    idle_timer: asyncio.TimerHandle | None = None

    def idle(index: int) -> None:
        controller.idle()
        frames.wanted = 1
        frames.origin_limited_by_scratch = False
        frames.trim(index, 1)

    try:
        for index in range(offset, end):
            head_index = index
            if transfer and not background and not intake:
                # A speculative/shared fill may already be queued at either
                # admission gate. Wake it as the next two blocks become urgent.
                near = 2 if preview else 1
                for upcoming in range(index, min(index + near, end)):
                    pending = frames.frames.get(upcoming)
                    if (
                        pending is not None
                        and pending.task is not None
                        and not pending.task.done()
                    ):
                        block = block_identity_for(pool, message, upcoming)
                        scope = active_cache.fill_priority(block[0]) if block else None
                        if scope is not None:
                            await scope.promote(priority_for(upcoming))
            frame = frames.frames.get(index)
            was_ahead = frame is not None
            if frame is None:
                try:
                    # Stalled consumers each pin one yielded head; never wait on
                    # them forever. A retryable 503 or aborted range lets the
                    # client resume once memory frees up.
                    async with asyncio.timeout(HEAD_WAIT_SECONDS):
                        await scratch.acquire(
                            foreground=not (background or intake), playback=preview
                        )
                except TimeoutError:
                    raise MediaQueueFull(retry_after=2) from None
                frame = frames.schedule(index, head=True)
            else:
                frame.head = True
            refill(index)
            assert frame.task is not None
            try:
                # Frame retirement cancels the transport once and waits for its
                # cleanup before releasing scratch, even if the reader cancels again.
                chunk = await asyncio.shield(frame.task)
            except MediaQueueFull:
                if not was_ahead or background:
                    raise
                # An ahead read may have been declined to preserve queue space.
                # Retry this offset once as the awaited head, in the same frame.
                frame.task = asyncio.create_task(read(index))
                chunk = await asyncio.shield(frame.task)
            data = chunk
            if checksum is not None:
                await owned_cpu(len(chunk), checksum.update, chunk)
            if authorize is not None:
                await authorize()
            idle_timer = asyncio.get_running_loop().call_later(
                controller.idle_seconds, idle, index
            )
            yielded_at = controller.clock()
            frames.yielded(True)
            yield chunk
            frames.yielded(False)
            idle_timer.cancel()
            idle_timer = None
            controller.consumed(
                len(chunk), consumer_seconds=controller.clock() - yielded_at
            )
            # A suspended consumer owns exactly its yielded head, plus only
            # reclaimable read-ahead. Drop our payload references before freeing
            # the reservation so a new head cannot exceed the aggregate bound.
            data = None
            del chunk
            frames.release(frame)
            frame = None
    finally:
        if idle_timer is not None:
            idle_timer.cancel()
        if pace is not None:
            controller.remember(pace)
        del data, frame
        try:
            await frames.close()
        finally:
            active_cache.end_stream()

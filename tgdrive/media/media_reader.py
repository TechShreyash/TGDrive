"""Ordered, bounded read-ahead across healthy Telegram accounts."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import secrets
import time
import weakref
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tgdrive.core import encryption
from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.core.system_resources import memory_snapshot
from tgdrive.media.block_cache import BlockCache
from tgdrive.media.media_cache import DiskMediaCache, write_checked_atomic
from tgdrive.media.media_policy import (
    AUTO_STREAM_MEMORY_LIMIT_BYTES,
    STREAM_MEMORY_BASELINE_BYTES,
    MediaCachePolicy,
    merge_ranges,
)
from tgdrive.media.media_scheduler import (
    MediaAdmissionTurns,
    MediaPriority,
    MediaPriorityScope,
    MediaTransfer,
    ReassignMediaRead,
    current_fair_group,
    effective_priority,
    fair_group_ranks,
    media_priority,
    read_alternative,
)
from tgdrive.media.port import (
    MEDIA_BLOCK_BYTES,
    MediaQueueFull,
    block_identity_for,
    classify_media_error,
    is_retryable_media_error,
)
from tgdrive.storage import pacing

BLOCK = MEDIA_BLOCK_BYTES
HEAD_WAIT_SECONDS = 30
logger = logging.getLogger(__name__)


class CachedSourceUnavailable(Exception):
    """A cache-only derivative must stop rather than fetch missing payloads."""


@dataclass(frozen=True)
class CachedSourceVersion:
    file_id: str
    revision: int
    generation: int

    @property
    def data_revision(self):
        # Registering metadata/HEAD alone must not invalidate a cached miss.
        return (self.file_id, self.revision) if self.revision else None


class _AdaptiveReadAhead:
    """Size a response pipeline from demonstrated delivery, not codec bitrate.

    Consumer advancement includes HTTP backpressure and waits for the next
    source block. Sampling over time avoids treating an immediate cache burst as
    an unlimited consumer. Source latency supplies the horizon needed to overlap
    Telegram reads; policy, account capacity and scratch remain separate caps.
    """

    def __init__(self, maximum, *, clock=None):
        self.maximum = max(1, maximum)
        self.window = min(2, self.maximum)
        self.clock = clock or time.monotonic
        self._sample_at = self.clock()
        self._last_consumed_at = self._sample_at
        self._sample_bytes = 0
        self._rate = None
        self._latency = None
        self.bulk = False
        self._drain_seconds = 0.0

    def observe_fetch(self, elapsed):
        elapsed = max(0.001, elapsed)
        self._latency = (
            elapsed if self._latency is None else self._latency * 0.75 + elapsed * 0.25
        )

    def consumed(self, size, *, consumer_seconds=None):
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
    def idle_seconds(self):
        return max(1.0, 3 * (self._latency or 0))

    def idle(self):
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

    def __init__(self, maximum):
        self.limit = max(2, maximum // BLOCK)
        self.used = self.peak = self.waiters = 0
        self.foreground_waiters = 0
        self.changed = asyncio.Event()
        self._turns = MediaAdmissionTurns()
        self._heads = []
        self._head_groups = {}
        self._last_group = object()
        self._streams = set()

    def try_acquire(self):
        if self.waiters or self.used >= self.limit:
            return False
        self.used += 1
        self.peak = max(self.peak, self.used)
        return True

    async def acquire(self, *, foreground=True, playback=False):
        ticket = object()
        self._heads.append(ticket)
        self._head_groups[ticket] = (
            current_fair_group() if foreground else None,
            "playback" if playback else "demand" if foreground else "preload",
        )
        self.waiters += 1
        self.foreground_waiters += int(foreground)
        try:
            while True:
                self.changed.clear()
                ranks = fair_group_ranks(
                    (self._head_groups[item][0] for item in self._heads),
                    self._last_group,
                )
                first = min(
                    self._heads,
                    key=lambda item: (
                        self._turns.rank(self._head_groups[item][1]),
                        ranks[self._head_groups[item][0]],
                    ),
                )
                if first is ticket:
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
                    if self.used < self.limit:
                        self._turns.admitted(self._head_groups[ticket][1])
                        self._last_group = self._head_groups[ticket][0]
                        self.used += 1
                        self.peak = max(self.peak, self.used)
                        return
                await self.changed.wait()
        finally:
            self._heads.remove(ticket)
            del self._head_groups[ticket]
            if not self._heads:
                self._last_group = object()
            self.waiters -= 1
            self.foreground_waiters -= int(foreground)
            self.changed.set()

    def release(self):
        if self.used <= 0:
            raise RuntimeError("Media scratch reservation underflow")
        self.used -= 1
        self.changed.set()

    def resize(self, maximum):
        self.limit = max(2, maximum // BLOCK)
        self.changed.set()


class _StreamFrames:
    """Own stream tasks independently of a suspended generator's consumer."""

    def __init__(self, scratch, read):
        self.scratch, self.read = scratch, read
        self.frames = {}
        self.retiring = set()
        self.wanted = 1
        self.origin_limited_by_scratch = False
        scratch._streams.add(self)

    @property
    def speculative_count(self):
        return sum(not frame.head for frame in self.frames.values())

    def schedule(self, index, *, head=False):
        try:
            task = asyncio.create_task(self.read(index))
        except BaseException:
            self.scratch.release()
            raise
        frame = _StreamFrame(self, index, task, head)
        self.frames[index] = frame
        return frame

    def reclaim_one(self):
        for index in sorted(self.frames, reverse=True):
            frame = self.frames[index]
            if not frame.head:
                self.retire(frame)
                return True
        return False

    def trim(self, index, quota):
        for following in sorted(self.frames, reverse=True):
            frame = self.frames[following]
            if not frame.head and (
                following >= index + quota or len(self.frames) > quota
            ):
                self.retire(frame)

    def release(self, frame):
        if self.frames.get(frame.index) is frame:
            del self.frames[frame.index]
        frame.task = None
        if not frame.released:
            frame.released = True
            self.scratch.release()

    def retire(self, frame):
        self.frames.pop(frame.index, None)
        task = frame.task
        if task.done():
            frame.finish(task)
        else:
            self.retiring.add(frame)
            task.add_done_callback(frame.finish)
            task.cancel()

    async def close(self):
        self.scratch._streams.discard(self)
        for frame in list(self.frames.values()):
            self.retire(frame)
        interrupted = False
        if self.retiring:
            cleanup = asyncio.gather(
                *(frame.task for frame in self.retiring), return_exceptions=True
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
    def __init__(self, owner, index, task, head):
        self.owner, self.index, self.task = owner, index, task
        self.head, self.released = head, False

    def finish(self, task):
        # Consume speculative errors without making them escape a different
        # request. The original reader retries that offset if it needs it later.
        with suppress(BaseException):
            task.result()
        self.owner.retiring.discard(self)
        self.owner.release(self)


class _PayloadCache(BlockCache):
    """Shared-flight cache whose protected segment survives one-time scans."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.protected = {}
        self.protected_bytes = 0
        self.protected_fraction = 0.75

    def _unprotect(self, key):
        if self.protected.pop(key, False) and key in self.entries:
            self.protected_bytes -= len(self.entries[key][1])

    def _drop(self, key):
        self._unprotect(key)
        super()._drop(key)

    def discard(self, key):
        if key in self.entries:
            self._drop(key)

    def _hit(self, key):
        data = super()._hit(key)
        if data is not None:
            self.entries[key] = (self.clock() + self.ttl, data)
            self._unprotect(key)
            self.protected[key] = True
            self.protected_bytes += len(data)
            self._demote()
        return data

    def _demote(self):
        while (
            self.protected
            and self.protected_bytes > self.max_bytes * self.protected_fraction
        ):
            self._unprotect(next(iter(self.protected)))

    def trim(self):
        self._demote()
        while self.entries and (
            self.bytes_used > self.max_bytes or len(self.entries) > self.max_entries
        ):
            self._drop(
                next(
                    (key for key in self.entries if key not in self.protected),
                    next(iter(self.entries)),
                )
            )

    def _put(self, key, data):
        if not data or len(data) > self.max_bytes:
            return
        protected = key in self.protected
        self.discard(key)
        self.entries[key] = (self.clock() + self.ttl, data)
        self.bytes_used += len(data)
        if protected:
            self.protected[key] = True
            self.protected_bytes += len(data)
        # Evict old probation before the newly admitted payload, keeping hot bytes.
        self.trim()


def _effective_memory(configured):
    """Clamp retained bytes to a quarter of available host/container memory."""
    available = memory_snapshot()["available_bytes"]
    return max(0, configured if available is None else min(configured, available // 4))


_POOL_CACHES: weakref.WeakKeyDictionary[object, MediaReadCache] = (
    weakref.WeakKeyDictionary()
)


def media_cache_for(
    pool,
    policy=None,
    *,
    storage_settings=None,
    remaining_staging_bytes=None,
):
    """Reuse one configured payload cache per pool without mutating pool state."""
    cache = _POOL_CACHES.get(pool)
    if cache is None:
        resolved_settings = (
            storage_settings
            if storage_settings is not None
            else getattr(pool, "storage_settings", None)
        )
        resolved_remaining = (
            remaining_staging_bytes
            if remaining_staging_bytes is not None
            else getattr(pool, "remaining_staging_bytes", None)
        )
        cache = MediaReadCache(
            getattr(pool, "media_cache_dir", None),
            policy,
            storage_settings=resolved_settings,
            remaining_staging_bytes=resolved_remaining,
        )
        with suppress(TypeError):
            _POOL_CACHES[pool] = cache
    else:
        settings = (
            storage_settings
            if storage_settings is not None
            else getattr(pool, "storage_settings", None)
        )
        if settings is not None:
            cache.storage_settings = settings
            if cache.disk is not None:
                cache.disk.storage_settings = settings
        remaining = (
            remaining_staging_bytes
            if remaining_staging_bytes is not None
            else getattr(pool, "remaining_staging_bytes", None)
        )
        if remaining is not None:
            cache.remaining_staging_bytes = remaining
    return cache


def set_media_cache_for(pool, cache: MediaReadCache | None) -> None:
    """Associate or clear a pool's cache in the weak registry (never on pool)."""
    try:
        if cache is None:
            _POOL_CACHES.pop(pool, None)
        else:
            _POOL_CACHES[pool] = cache
    except TypeError:
        pass


def peek_media_cache(pool) -> MediaReadCache | None:
    """Return a pool's cache if already registered without creating one."""
    try:
        return _POOL_CACHES.get(pool)
    except TypeError:
        return None


def media_capacity_options(pool, *, cache: MediaReadCache | None = None):
    """Capture CACHE-side derivative reservations on the owning event loop."""
    active_cache = cache if cache is not None else peek_media_cache(pool)
    settings = (
        active_cache.storage_settings
        if active_cache is not None and active_cache.storage_settings is not None
        else getattr(pool, "storage_settings", None)
    )
    remaining = (
        active_cache.remaining_staging_bytes
        if active_cache is not None and active_cache.remaining_staging_bytes is not None
        else getattr(pool, "remaining_staging_bytes", None)
    )
    return {
        "storage_settings": settings,
        "min_free_bytes": getattr(settings, "min_free_bytes", 0),
        "outstanding_bytes": remaining() if remaining else 0,
    }


class MediaReadCache:
    def __init__(
        self,
        directory=None,
        policy=None,
        *,
        clock=None,
        storage_settings=None,
        remaining_staging_bytes=None,
    ):
        self.policy = policy or MediaCachePolicy()
        self.storage_settings = storage_settings
        self.remaining_staging_bytes = remaining_staging_bytes
        self._capacity_clock = clock or time.monotonic
        self._last_capacity_check = self._capacity_clock()
        self.deferred_writes = policy is not None
        self.effective_memory_bytes = _effective_memory(self.policy.memory_max_bytes)
        self.scratch = _ScratchBudget(
            _effective_memory(
                min(STREAM_MEMORY_BASELINE_BYTES, self.policy.scratch_max_bytes)
            )
        )
        self._stream_last_pressure = self._capacity_clock()
        self._stream_sample = None
        self._stream_last_growth = None
        self._stream_sample_monotonic = None
        self._stream_sampled_at = None
        self._stream_reason = "baseline"
        self._active_streams = 0
        self.memory = _PayloadCache(
            max_bytes=max(1, self.effective_memory_bytes),
            max_entries=max(256, self.effective_memory_bytes // BLOCK + 32),
            ttl=self.policy.memory_ttl_seconds,
            read_slots=self.scratch.limit,
        )
        # This resizable gate is independent of retained payloads; every real
        # pooled load also owns one global scratch frame. Reconfigure the same
        # gate object so old waiters/releases cannot inflate a new semaphore.
        self.fill_slots = _ScratchBudget(self.scratch.limit * BLOCK)
        self.memory._slots = self.fill_slots
        self.memory.max_bytes = self.effective_memory_bytes
        self.memory.protected_fraction = self.policy.protected_fraction
        self.directory = Path(directory) if directory is not None else None
        self.disk = (
            DiskMediaCache(
                Path(directory),
                max_bytes=self.policy.disk_max_bytes,
                ttl=self.policy.ttl_seconds,
                min_free_bytes=self.policy.min_free_bytes,
                protected_fraction=self.policy.protected_fraction,
                storage_settings=storage_settings,
            )
            if directory is not None
            else None
        )
        self._demand_idle = asyncio.Event()
        self._demand_idle.set()
        self._background_slots = asyncio.Semaphore(2)
        self._foreground = {}
        self._fill_priorities = {}
        self._active_keys = {}
        self._pending = {}
        self._hot_keys = set()
        self._pending_bytes = 0
        self._writer = None
        self._flush_lock = asyncio.Lock()
        self._index_lock = asyncio.Lock()
        self._generation = 0
        self._closed = False
        self._files = {}
        self._blocks = {}
        self._file_lookup = {}
        self._prune_lock = asyncio.Lock()
        self._hits = self._misses = 0
        self._index_dirty = False
        self._metadata_task = None
        self._metadata_seen = set()
        self._load_index()
        self._data_revision = max(
            (row.get("_data_revision", 0) for row in self._files.values()), default=0
        )

    def _refresh_capacity(self, *, force=False):
        now = self._capacity_clock()
        if not force and now - self._last_capacity_check < 5:
            return
        self._last_capacity_check = now
        self.effective_memory_bytes = _effective_memory(self.policy.memory_max_bytes)
        maximum = min(self.scratch.limit * BLOCK, self.policy.scratch_max_bytes)
        if maximum < self.scratch.limit * BLOCK:
            self._stream_reason = "owner_ceiling"
        self._resize_stream_capacity(maximum, self._stream_reason)
        self.memory.max_entries = max(256, self.effective_memory_bytes // BLOCK + 32)
        self._adjust_memory()

    def _resize_stream_capacity(self, target, reason):
        shrinking = target < self.scratch.limit * BLOCK
        self.scratch.resize(target)
        self.fill_slots.resize(target)
        self._stream_reason = reason
        if shrinking:
            for stream in sorted(
                self.scratch._streams,
                key=lambda item: item.speculative_count,
                reverse=True,
            ):
                while self.scratch.used > self.scratch.limit and stream.reclaim_one():
                    pass

    def update_stream_capacity(self, measurements):
        """Consume one governor sample; this does not allocate payload memory."""
        if measurements is self._stream_sample:
            return
        self._stream_sample = measurements
        now = self._capacity_clock()
        self._stream_sample_monotonic = now
        self._stream_sampled_at = measurements.get("sampled_at")
        available, limit = (
            measurements.get(
                "stream_memory_available", measurements.get("memory_available")
            ),
            measurements.get("memory_limit"),
        )
        current = self.scratch.limit * BLOCK
        ceiling = max(2 * BLOCK, self.policy.scratch_max_bytes)
        baseline = min(ceiling, STREAM_MEMORY_BASELINE_BYTES)
        waiting = (
            self.scratch.foreground_waiters > 0
            and self.scratch.used >= self.scratch.limit
            and not any(stream.speculative_count for stream in self.scratch._streams)
        )
        pipeline_wait = any(
            stream.origin_limited_by_scratch for stream in self.scratch._streams
        )
        holding_extra = self._active_streams and self.scratch.used * BLOCK > baseline
        restoring = bool(self._active_streams) and current < baseline
        if waiting or pipeline_wait or holding_extra:
            self._stream_last_pressure = now
        target = min(current, ceiling)
        reason = "owner_ceiling" if current > ceiling else self._stream_reason
        if available is None:
            target, reason = min(target, baseline), "memory_unknown"
        elif available < max(STREAM_MEMORY_BASELINE_BYTES, (limit or 0) // 10):
            target = min(target, max(2 * BLOCK, available // (12 * BLOCK) * BLOCK))
            reason = "memory_pressure"
        elif (
            current <= ceiling
            and (waiting or pipeline_wait or restoring)
            and (
                self._stream_last_growth is None or now - self._stream_last_growth >= 5
            )
        ):
            # Existing fills already own frames; charge transient copies only for
            # new capacity, without refunding bytes already held into headroom.
            target = min(
                ceiling,
                current + STREAM_MEMORY_BASELINE_BYTES,
                current + available // (12 * BLOCK) * BLOCK,
            )
            if waiting:
                reason = "foreground_wait"
            elif pipeline_wait:
                reason = "download_window"
            else:
                target, reason = min(target, baseline), "recover_baseline"
        elif now - self._stream_last_pressure >= 30 and target > baseline:
            target, reason = baseline, "idle_baseline"
        if target > current:
            self._stream_last_growth = now
        self._resize_stream_capacity(target, reason)

    def _load_index(self):
        if self.directory is None or self.disk is None:
            return
        try:
            path = self.directory / "inventory.json"
            index_limit = max(16 * BLOCK, min(128 * BLOCK, self.disk.max_entries * 512))
            if path.is_symlink() or path.stat().st_size > index_limit:
                return
            value = json.loads(path.read_text())
            for row in value.get("files", []):
                if not (
                    isinstance(row, dict)
                    and isinstance(row.get("id"), str)
                    and isinstance(row.get("name"), str)
                    and type(row.get("message_id")) is int
                    and type(row.get("size")) is int
                    and row["size"] >= 0
                    and isinstance(row.get("channel_id"), (int, type(None)))
                    and isinstance(row.get("parts"), list)
                    and isinstance(row.get("_representations", {}), dict)
                ):
                    raise ValueError("Invalid disposable cache index")
                if row["parts"]:
                    from tgdrive.storage.file_parts import validate_parts

                    row["parts"] = validate_parts(
                        row["parts"], size=row["size"], message_id=row["message_id"]
                    )
                downloaded = row.get("last_download", 0)
                row["last_download"] = (
                    downloaded
                    if type(downloaded) in (int, float)
                    and math.isfinite(downloaded)
                    and downloaded >= 0
                    else 0
                )
                revision = row.get("_data_revision", 0)
                row["_data_revision"] = (
                    revision if type(revision) is int and revision >= 0 else 0
                )
                if not isinstance(row.get("purpose"), str) or row["purpose"] not in {
                    "original",
                    "poster",
                    "unknown",
                }:
                    row["purpose"] = "unknown"
                self._files[row["id"]] = row
            for row in value.get("blocks", []):
                key = tuple(row["key"])
                if not (
                    len(key) in (6, 7)
                    and all(isinstance(v, (str, int, type(None))) for v in key)
                    and row["file_id"] in self._files
                    and type(row["start"]) is int
                    and type(row["end"]) is int
                    and 0
                    <= row["start"]
                    < row["end"]
                    <= self._files[row["file_id"]]["size"]
                ):
                    raise ValueError("Invalid disposable cache block index")
                self._blocks[key] = {
                    "file_id": row["file_id"],
                    "start": row["start"],
                    "end": row["end"],
                }
            for row in self._files.values():
                self._bind_file(row)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            RecursionError,
        ):
            self._files, self._blocks = {}, {}
            self._file_lookup = {}

    def _bind_file(self, row):
        parts = row["parts"] or [
            {"message_id": row["message_id"], "offset": 0, "size": row["size"]}
        ]
        for part in parts:
            self._file_lookup[(row["channel_id"], part["message_id"], part["size"])] = (
                row["id"],
                part["offset"],
            )

    @staticmethod
    def _file_identity(channel_id, message_id, size, parts, representation=None):
        value = (
            channel_id,
            message_id,
            size,
            [(p["message_id"], p["offset"], p["size"]) for p in (parts or [])],
        )
        if representation is not None:
            value += (representation,)
        return hashlib.sha256(repr(value).encode()).hexdigest()[:24]

    def register_file(
        self,
        *,
        channel_id,
        message_id,
        size,
        name="",
        parts=None,
        representation=None,
        purpose="unknown",
    ):
        if not isinstance(purpose, str) or purpose not in {
            "original",
            "poster",
            "unknown",
        }:
            raise ValueError("Invalid cached source purpose")
        identity = self._file_identity(
            channel_id, message_id, size, parts, representation
        )
        row = self._files.get(identity, {})
        self._files[identity] = {
            "id": identity,
            "name": name or row.get("name", ""),
            "purpose": purpose
            if purpose != "unknown"
            else row.get("purpose", "unknown"),
            "channel_id": channel_id,
            "message_id": message_id,
            "size": size,
            "parts": parts or [],
            "last_access": time.time(),
            "last_download": row.get("last_download", 0),
            "_data_revision": row.get("_data_revision", 0),
            "_representations": row.get("_representations", {}),
        }
        self._bind_file(self._files[identity])
        if len(self._files) > max(1024, len(self._blocks)) + 64:
            owners = {block["file_id"] for block in self._blocks.values()}
            keep = owners | set(list(self._files)[-1024:])
            self._files = {key: row for key, row in self._files.items() if key in keep}
            self._file_lookup = {
                key: value
                for key, value in self._file_lookup.items()
                if value[0] in keep
            }
        self._index_dirty = True
        return identity

    def backfill_metadata(self, store, channel_id):
        if self._closed or not callable(getattr(store, "cache_metadata_page", None)):
            return
        if self._metadata_task is not None and not self._metadata_task.done():
            return
        self._metadata_seen.intersection_update(self._files)
        pending = {
            identity: row
            for identity, row in self._files.items()
            if row["channel_id"] == channel_id
            and identity not in self._metadata_seen
            and (not row["name"] or row.get("purpose", "unknown") == "unknown")
        }
        if not pending:
            return
        self._metadata_seen.update(pending)
        self._metadata_task = asyncio.create_task(
            self._backfill_metadata(store, pending, self._generation),
            name="tgdrive-cache-labels",
        )

    async def _backfill_metadata(self, store, pending, generation):
        wanted = {(row["message_id"], row["size"]) for row in pending.values()}
        candidates, after_id = {}, None
        try:
            while not self._closed and generation == self._generation:
                # One find and up to 64 single-document cursor batches.
                await pacing.background.wait(65)
                last_id, matches = await owned_worker(
                    store.cache_metadata_page, after_id, wanted
                )
                if last_id is None:
                    break
                for key, label in matches.items():
                    if key not in wanted:
                        continue
                    candidates[key] = (
                        label
                        if key not in candidates or candidates[key] == label
                        else None
                    )
                after_id = last_id
                await asyncio.sleep(0)
            if self._closed or generation != self._generation:
                return
            for identity, row in pending.items():
                if self._files.get(identity) is not row:
                    continue
                key = row["message_id"], row["size"]
                if key not in candidates:
                    continue
                name, purpose = candidates[key] or ("", "unknown")
                if (row["name"], row.get("purpose", "unknown")) != (name, purpose):
                    row.update(name=name, purpose=purpose)
                    self._index_dirty = True
            await journalled(self._persist_index)()
        except asyncio.CancelledError:
            raise
        except Exception:
            # Labels are optional; failures must neither expose queries nor retry
            # a catalog scan on every UI poll. Future reads register fresh labels.
            logger.warning("Cached source labels could not be recovered")

    async def _stop_metadata(self):
        task, self._metadata_task = self._metadata_task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    def cached_source_version(self, *, channel_id, message_id, size, parts=None):
        identity = self._file_identity(channel_id, message_id, size, parts)
        row = self._files.get(identity)
        if row is None:
            return None
        return CachedSourceVersion(
            identity, row.get("_data_revision", 0), self._generation
        )

    async def cached_file_blocks(
        self,
        *,
        channel_id,
        message_id,
        size,
        parts=None,
        version,
        max_bytes,
        authorize=None,
    ):
        """Yield a complete original from retained blocks; never start/join origin I/O.

        Readiness is checked before the first yield, then actual disk reads verify
        every digest. Eviction, clearing or source replacement aborts the copy.
        """
        from tgdrive.storage.file_parts import validate_parts

        async def current():
            if authorize is not None:
                await authorize()
            if (
                self._closed
                or version is None
                or self.cached_source_version(
                    channel_id=channel_id,
                    message_id=message_id,
                    size=size,
                    parts=parts,
                )
                != version
            ):
                raise CachedSourceUnavailable

        await current()
        if not 0 < size <= max_bytes:
            raise CachedSourceUnavailable
        documents = (
            validate_parts(parts, size=size, message_id=message_id)
            if parts
            else [{"message_id": message_id, "offset": 0, "size": size}]
        )
        row = self._files[version.file_id]
        plan = []
        for part in documents:
            representation = row.get("_representations", {}).get(
                str(part["message_id"])
            )
            if (
                not isinstance(representation, (list, tuple))
                or len(representation) not in (3, 4)
                or not all(
                    isinstance(value, (str, int, type(None)))
                    for value in representation
                )
                or representation[-1] != part["size"]
            ):
                raise CachedSourceUnavailable
            blocks = []
            for index in range(math.ceil(part["size"] / BLOCK)):
                expected = min(BLOCK, part["size"] - index * BLOCK)
                key = (channel_id, part["message_id"], *representation, index)
                start = part["offset"] + index * BLOCK
                if self._blocks.get(key) != {
                    "file_id": version.file_id,
                    "start": start,
                    "end": start + expected,
                }:
                    raise CachedSourceUnavailable
                blocks.append((key, expected))
            plan.append((part, blocks))
        keys = [key for _, blocks in plan for key, _ in blocks]
        disk_keys = (
            set(await asyncio.to_thread(self.disk.ready, keys))
            if self.disk is not None
            else set()
        )
        await current()
        # Expire RAM hits here as well; an old inventory entry is not proof that
        # the complete original is still retained.
        if any(
            key not in self._pending
            and self.memory._hit(key) is None
            and key not in disk_keys
            for key in keys
        ):
            raise CachedSourceUnavailable
        for part, blocks in plan:
            checksum = hashlib.sha256()
            position = 0
            for key, expected in blocks:
                await current()
                payload = self._pending.get(key)
                if payload is None:
                    payload = self.memory._hit(key)
                if payload is None and self.disk is not None:
                    payload = await asyncio.to_thread(self.disk.read, key, expected)
                await current()
                if payload is None or len(payload) != expected:
                    raise CachedSourceUnavailable
                # The cache holds Telegram's bytes; derivatives need plaintext.
                payload = encryption.crypt(part.get("nonce"), position, payload)
                position += expected
                checksum.update(payload)
                yield payload
                await current()
            if part.get("sha256") and checksum.hexdigest() != part["sha256"]:
                raise CachedSourceUnavailable

    def register_block(self, key, expected):
        channel, message_id = key[0], key[1]
        owner = None
        logical_offset = 0
        binding = self._file_lookup.get((channel, message_id, key[-2]))
        if binding is not None:
            owner = self._files.get(binding[0])
            logical_offset = binding[1]
        representation = list(key[2:-1])
        if owner is not None:
            previous = owner.get("_representations", {}).get(str(message_id))
            if previous is not None and previous != representation:
                identity = self.register_file(
                    channel_id=channel,
                    message_id=message_id,
                    size=key[-2],
                    name=owner["name"],
                    representation=representation,
                    purpose=owner.get("purpose", "unknown"),
                )
                owner, logical_offset = self._files[identity], 0
        if owner is None:
            identity = self.register_file(
                channel_id=channel, message_id=message_id, size=key[-2]
            )
            owner = self._files[identity]
        owner.setdefault("_representations", {})[str(message_id)] = representation
        self._blocks[key] = {
            "file_id": owner["id"],
            "start": logical_offset + key[-1] * BLOCK,
            "end": logical_offset + key[-1] * BLOCK + expected,
        }
        self._index_dirty = True

    async def get(
        self,
        key,
        expected,
        remote,
        *,
        background=False,
        retain_hot=False,
        priority: MediaPriority = "demand",
    ):
        self._refresh_capacity()
        bound = (
            self.memory.max_entries
            + (self.disk.max_entries if self.disk is not None else 0)
            + 128
        )
        if len(self._blocks) > bound:
            async with self._prune_lock:
                memory_keys = (
                    set(self.memory.entries)
                    | set(self._pending)
                    | set(self.memory.flights)
                    | set(self._active_keys)
                )
                disk_keys = (
                    set(await asyncio.to_thread(self.disk.ready, list(self._blocks)))
                    if self.disk is not None
                    else set()
                )
                self._blocks = {
                    key: value
                    for key, value in self._blocks.items()
                    if key in memory_keys or key in disk_keys
                }
        self.register_block(key, expected)
        self._active_keys[key] = self._active_keys.get(key, 0) + 1
        if retain_hot:
            self._hot_keys.add(key)
        if background:
            priority = "preload"
        priority_scope = self._fill_priorities.setdefault(
            key, MediaPriorityScope(priority)
        )
        if not background:
            self._foreground[key] = self._foreground.get(key, 0) + 1
            self._demand_idle.clear()

        async def load():
            if key in self._pending:
                return self._pending[key]
            if self.disk is not None:
                payload = await asyncio.to_thread(self.disk.read, key, expected)
                if payload is not None:
                    return payload
            generation = self._generation
            payload = await remote()
            if len(payload) != expected:
                raise OSError("Telegram read ended before the declared block length")
            if generation == self._generation:
                block = self._blocks.get(key)
                owner = self._files.get(block["file_id"]) if block else None
                if owner is not None:
                    owner["last_download"] = time.time()
                    self._data_revision += 1
                    owner["_data_revision"] = self._data_revision
                    self._index_dirty = True
            if (
                generation == self._generation
                and self.disk is not None
                and self.policy.disk_max_bytes > 0
                and not self._closed
            ):
                budget = min(16 * BLOCK, self.effective_memory_bytes // 4)
                if (
                    self.deferred_writes
                    and self._pending_bytes + len(payload) <= budget
                ):
                    self._pending[key] = payload
                    self._pending_bytes += len(payload)
                    self._adjust_memory()
                    if self._writer is None or self._writer.done():
                        self._writer = asyncio.create_task(self._drain_writes())
                else:
                    await asyncio.to_thread(
                        self.disk.write,
                        key,
                        payload,
                        outstanding_bytes=self._outstanding_staging(),
                    )
                    if key in self._hot_keys:
                        await asyncio.to_thread(self.disk.promote, key)
                        self._hot_keys.discard(key)
                    self._index_dirty = True
            return payload

        generation = self._generation
        try:
            if not background:
                await priority_scope.promote(priority)
            if self.memory._hit(key) is not None or key in self._pending:
                self._hits += 1
            else:
                self._misses += 1
            if background:
                # Reserve most shared fill slots for demand. Waiting speculative
                # work must never occupy all slots needed to unblock foreground.
                async with self._background_slots:
                    await self._demand_idle.wait()
                    payload = await self.memory.get(key, expected, load)
            else:
                payload = await self.memory.get(key, expected, load)
            if generation != self._generation:
                self.memory.discard(key)
            elif retain_hot:
                self.memory._hit(key)
                if key not in self._pending:
                    if self.disk is not None:
                        await asyncio.to_thread(self.disk.promote, key)
                    self._hot_keys.discard(key)
            return payload
        finally:
            active = self._active_keys.get(key, 1) - 1
            if active:
                self._active_keys[key] = active
            else:
                self._active_keys.pop(key, None)
                self._fill_priorities.pop(key, None)
            if key not in self._pending:
                self._hot_keys.discard(key)
            if not background:
                count = self._foreground.get(key, 1) - 1
                if count:
                    self._foreground[key] = count
                else:
                    self._foreground.pop(key, None)
                if not self._foreground:
                    self._demand_idle.set()

    def _adjust_memory(self):
        self.memory.max_bytes = max(
            0, self.effective_memory_bytes - self._pending_bytes
        )
        self.memory.trim()

    async def _drain_writes(self):
        disk = self.disk
        if disk is None:
            return
        while True:
            while self._pending:
                key = next(iter(self._pending))
                payload = self._pending[key]
                await asyncio.to_thread(
                    disk.write,
                    key,
                    payload,
                    outstanding_bytes=self._outstanding_staging(),
                )
                if key in self._hot_keys:
                    await asyncio.to_thread(disk.promote, key)
                    self._hot_keys.discard(key)
                self._pending.pop(key, None)
                self._pending_bytes -= len(payload)
                self._adjust_memory()
            await self._persist_index()
            if not self._pending:
                return

    async def flush(self):
        async with self._flush_lock:
            await self._flush()

    async def _flush(self):
        if self._writer is not None:
            await asyncio.shield(self._writer)
        await self._persist_index()

    async def _persist_index(self):
        async with self._index_lock:
            await self._persist_index_locked()

    async def _persist_index_locked(self):
        if self.disk is not None and self._index_dirty:
            # Clear before yielding so registrations/downloads arriving during
            # the write keep their own dirty flag and get a subsequent snapshot.
            self._index_dirty = False
            written = False
            try:
                disk_keys = set(
                    await asyncio.to_thread(self.disk.ready, list(self._blocks))
                )
                blocks = [
                    {"key": key, **row}
                    for key, row in self._blocks.items()
                    if key in disk_keys
                ]
                owners = {row["file_id"] for row in blocks}
                value = {
                    "files": [row for key, row in self._files.items() if key in owners],
                    "blocks": blocks,
                }
                await asyncio.to_thread(
                    self._write_index,
                    value,
                    outstanding_bytes=self._outstanding_staging(),
                )
                written = True
            except OSError:
                pass
            finally:
                if not written:
                    self._index_dirty = True

    def _outstanding_staging(self):
        return self.remaining_staging_bytes() if self.remaining_staging_bytes else 0

    def _write_index(self, value, *, outstanding_bytes=0):
        if self.directory is None:
            return
        payload = json.dumps(value, separators=(",", ":")).encode()
        write_checked_atomic(
            self.directory / "inventory.json",
            payload,
            storage_settings=self.storage_settings,
            min_free_bytes=self.policy.min_free_bytes,
            outstanding_bytes=outstanding_bytes,
            prefix=".inventory-",
        )

    async def reconfigure(self, policy):
        await self.flush()
        self.policy = policy
        self.memory.ttl = policy.memory_ttl_seconds
        self.memory.protected_fraction = policy.protected_fraction
        self._refresh_capacity(force=True)
        if self.disk is not None:
            await asyncio.to_thread(
                self.disk.reconfigure,
                max_bytes=policy.disk_max_bytes,
                ttl=policy.ttl_seconds,
                min_free_bytes=policy.min_free_bytes,
                protected_fraction=policy.protected_fraction,
            )

    async def clear(self, file_id=None):
        self._generation += 1
        await self._stop_metadata()
        self._metadata_seen.clear()
        await self.flush()
        keys = [
            key
            for key, row in self._blocks.items()
            if file_id is None or row["file_id"] == file_id
        ]
        if self.disk is not None:
            await asyncio.to_thread(self.disk.clear, None if file_id is None else keys)
        for key in keys:
            self.memory.discard(key)
            self._hot_keys.discard(key)
            self._blocks.pop(key, None)
        if file_id is None:
            self._files.clear()
            self._file_lookup.clear()
        else:
            self._files.pop(file_id, None)
            self._file_lookup = {
                key: value
                for key, value in self._file_lookup.items()
                if value[0] != file_id
            }
        self._index_dirty = True
        await self.flush()

    def activity_snapshot(self):
        """Event-loop-local counters without scanning cache files or disk."""
        return {
            "hits": self._hits,
            "misses": self._misses,
            "scratch": {
                "bytes": self.scratch.used * BLOCK,
                "max_bytes": self.scratch.limit * BLOCK,
                "configured_max_bytes": self.policy.scratch_max_bytes,
                "peak_bytes": self.scratch.peak * BLOCK,
                "waiting_heads": self.scratch.waiters,
                "active_streams": self._active_streams,
                "baseline_bytes": min(
                    max(2 * BLOCK, self.policy.scratch_max_bytes),
                    STREAM_MEMORY_BASELINE_BYTES,
                ),
                "owner_limit_bytes": getattr(
                    self.storage_settings, "stream_memory_limit_bytes", None
                ),
                "automatic_limit_bytes": AUTO_STREAM_MEMORY_LIMIT_BYTES,
                "reason": self._stream_reason,
                "sampled_at": self._stream_sampled_at,
                "sample_age_seconds": max(
                    0, self._capacity_clock() - self._stream_sample_monotonic
                )
                if self._stream_sample_monotonic is not None
                else None,
                "fill_reserved_bytes": self.fill_slots.used * BLOCK,
            },
        }

    async def snapshot(self):
        self._refresh_capacity()
        self.memory._hit(())  # Expire idle RAM entries before reporting readiness.
        disk = (
            await asyncio.to_thread(
                self.disk.snapshot, outstanding_bytes=self._outstanding_staging()
            )
            if self.disk is not None
            else {"available": False, "bytes": 0, "max_bytes": 0}
        )
        disk_keys = (
            set(await asyncio.to_thread(self.disk.ready, list(self._blocks)))
            if self.disk is not None
            else set()
        )
        memory_keys = set(self.memory.entries) | set(self._pending)
        grouped = {}
        for key, block in self._blocks.items():
            memory_ranges, disk_ranges = grouped.setdefault(block["file_id"], ([], []))
            interval = (block["start"], block["end"])
            if key in memory_keys:
                memory_ranges.append(interval)
            if key in disk_keys:
                disk_ranges.append(interval)
        files = []
        for identity, row in self._files.items():
            memory_ranges, disk_ranges = grouped.get(identity, ([], []))
            ready = merge_ranges(memory_ranges + disk_ranges)
            if ready:
                files.append(
                    {
                        k: v
                        for k, v in row.items()
                        if k != "parts" and not k.startswith("_")
                    }
                    | {
                        "ready_ranges": ready,
                        "memory_ranges": merge_ranges(memory_ranges),
                        "disk_ranges": merge_ranges(disk_ranges),
                        "ready_bytes": sum(end - start for start, end in ready),
                        "complete": ready == [[0, row["size"]]],
                    }
                )
        files.sort(key=lambda row: (-row.get("last_download", 0), row["id"]))
        # Missing/evicted blocks must not grow an unbounded metadata registry.
        live = (
            memory_keys | disk_keys | set(self.memory.flights) | set(self._active_keys)
        )
        self._blocks = {key: row for key, row in self._blocks.items() if key in live}
        return {
            "policy": self.policy.as_dict(),
            "memory": {
                "bytes": self.memory.bytes_used + self._pending_bytes,
                "max_bytes": self.policy.memory_max_bytes,
                "effective_max_bytes": self.effective_memory_bytes,
                "entries": len(memory_keys),
                "hits": self._hits,
                "misses": self._misses,
                "active_fills": self.fill_slots.used,
                "max_fills": self.fill_slots.limit,
            },
            "disk": disk,
            "files": files,
            "pending_writes": len(self._pending),
            "scratch": self.activity_snapshot()["scratch"],
        }

    async def close(self):
        self._closed = True
        await self._stop_metadata()
        await self.flush()


def pooled_block_identity(
    pool: object, message: object, offset: int = 0
) -> tuple[tuple[object, ...], int] | None:
    if callable(getattr(pool, "download_capacity", None)):
        return block_identity_for(pool, message, offset)
    return None


async def stream_pooled_media(
    pool: Any,
    client: Any,
    message: Any,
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
) -> AsyncGenerator[bytes]:
    """Authorization and initial message validation precede every cache read.

    Each worker binds the same document through its own account. Content keys
    include channel, message, immutable document/rendition, size and block index.
    Cached payloads are shared across clients; Telegram access hashes are not.
    """
    if limit <= 0:
        return
    if authorize is not None:
        await authorize()
    identity = pooled_block_identity(pool, message, offset)
    if identity is None:
        iterator = client.stream_media(message, limit=limit, offset=offset)
        try:
            async for data in iterator:
                if authorize is not None:
                    await authorize()
                yield data
        finally:
            await iterator.aclose()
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
    active_cache = cache if cache is not None else media_cache_for(pool)
    active_cache._refresh_capacity()
    source = getattr(message, "native", message)
    message_id = source.id
    quality = getattr(message, "variant_id", None)
    bindings = {id(client): message}
    locks: dict[int, asyncio.Lock] = {}

    async def bind(account):
        key = id(account)
        async with locks.setdefault(key, asyncio.Lock()):
            if key not in bindings:
                from tgdrive.media.media_metadata import get_message

                fresh = await get_message(account, channel, message_id)
                if fresh is None:
                    raise FileNotFoundError("Stored Telegram message was removed")
                if quality is not None:
                    fresh = account.select_media_variant(fresh, quality)
                if block_identity_for(pool, fresh, offset) != identity:
                    raise FileNotFoundError("Stored Telegram media changed")
                bindings[key] = fresh
            return bindings[key]

    async def fetch_remote(index):
        previous = None
        probe = (
            getattr(pool, "has_fast_download_alternative", None)
            if transfer and not background
            else None
        )
        for attempt in range(3):
            kwargs = {
                "download": True,
                "allow_users": True,
                "prefer_premium": True,
                "priority": media_priority.get(),
            }
            # On a cold head the validated account already owns this reference.
            # A hint only breaks ties between equally available eligible slots.
            if previous is not None:
                kwargs["previous_download_client"] = previous
            if index == offset and attempt == 0:
                kwargs["preferred_download_client"] = client
            if request_id is not None:
                kwargs["request_id"] = request_id
            async with pool.lease(**kwargs) as account:
                try:
                    bound = await bind(account)
                    options = {"limit": 1, "offset": index}
                    if getattr(account, "supports_uncached_media", False):
                        options["use_cache"] = False
                    iterator = account.stream_media(bound, **options)
                    started = controller.clock()
                    try:
                        with read_alternative.set(probe if attempt == 0 else None):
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
                        await iterator.aclose()
                except ReassignMediaRead:
                    # The iterator has closed before this lease is released. Keep
                    # useful work on a slow healthy bot eligible for other reads.
                    previous = account
                    if attempt != 0:
                        raise
                except Exception as error:
                    info = classify_media_error(pool, error)
                    if info is not None and info.kind == "flood_wait":
                        await pool.defer_client(
                            account.name, time.time() + max(1, info.seconds)
                        )
                        if attempt == 2:
                            raise
                        continue
                    if not is_retryable_media_error(pool, error):
                        raise
                    problem = await pool.report_failure(account, error)
                    if attempt == 2:
                        if problem is not None:
                            raise problem from None
                        raise
                    # A temporary failure should not monopolize the next window.
                    bindings.pop(id(account), None)
                    await pool.defer_client(account.name, time.time() + 2)
        raise OSError("No Telegram account could read this block")

    async def remote(index):
        block = block_identity_for(pool, message, index)
        scope = (
            active_cache._fill_priorities.get(block[0]) if block is not None else None
        )
        token = media_priority.set(scope or ("preload" if background else "demand"))
        try:
            return await fetch_remote(index)
        finally:
            media_priority.reset(token)

    def priority_for(index) -> MediaPriority:
        if intake:
            return "preload"
        if preview and index <= head_index + 1:
            return "playback"
        if transfer and index > head_index:
            return "ahead"
        return "demand"

    async def read(index):
        block = block_identity_for(pool, message, index)
        if block is None:
            raise OSError("Telegram block lies outside the validated media")
        if intake:
            # Temporary plaintext belongs only in the private staging file.
            token = media_priority.set("preload")
            try:
                return await fetch_remote(index)
            finally:
                media_priority.reset(token)
        key, expected = block
        return await active_cache.get(
            key,
            expected,
            lambda: remote(index),
            background=background,
            retain_hot=retain_hot,
            priority=priority_for(index),
        )

    end = offset + limit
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
    controller = _AdaptiveReadAhead(
        min(
            maximum,
            max(4, await pool.download_capacity() * 4),
            limit,
        )
    )
    controller.bulk = transfer in {"download", "intake"} and not background
    head_index = offset
    frames = _StreamFrames(scratch, read)

    def refill(index):
        share = max(1, scratch.limit // max(1, active_cache._active_streams))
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

    active_cache._active_streams += 1
    data = frame = None
    idle_timer = None

    def idle(index):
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
                    if pending is not None and not pending.task.done():
                        block = block_identity_for(pool, message, upcoming)
                        scope = (
                            active_cache._fill_priorities.get(block[0])
                            if block
                            else None
                        )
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
            try:
                # Frame retirement cancels the transport once and waits for its
                # cleanup before releasing scratch, even if the reader cancels again.
                data = await asyncio.shield(frame.task)
            except MediaQueueFull:
                if not was_ahead or background:
                    raise
                # An ahead read may have been declined to preserve queue space.
                # Retry this offset once as the awaited head, in the same frame.
                frame.task = asyncio.create_task(read(index))
                data = await asyncio.shield(frame.task)
            if authorize is not None:
                await authorize()
            idle_timer = asyncio.get_running_loop().call_later(
                controller.idle_seconds, idle, index
            )
            yielded_at = controller.clock()
            yield data
            idle_timer.cancel()
            idle_timer = None
            controller.consumed(
                len(data), consumer_seconds=controller.clock() - yielded_at
            )
            # A suspended consumer owns exactly its yielded head, plus only
            # reclaimable read-ahead. Drop our payload references before freeing
            # the reservation so a new head cannot exceed the aggregate bound.
            data = None
            frames.release(frame)
            frame = None
    finally:
        if idle_timer is not None:
            idle_timer.cancel()
        del data, frame
        try:
            await frames.close()
        finally:
            active_cache._active_streams -= 1

"""Ordered, bounded read-ahead cache across healthy Telegram accounts."""

from __future__ import annotations

import asyncio
import time
import weakref
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from tgdrive.core.system_resources import memory_snapshot
from tgdrive.media.block_cache import BlockCache
from tgdrive.media.block_index import (
    CachedSourceUnavailable,
    CachedSourceVersion,
    MediaBlockIndex,
)
from tgdrive.media.media_cache import DiskMediaCache, disk_call
from tgdrive.media.media_policy import (
    AUTO_STREAM_MEMORY_LIMIT_BYTES,
    STREAM_MEMORY_BASELINE_BYTES,
    MediaCachePolicy,
    merge_ranges,
)
from tgdrive.media.media_scheduler import (
    MediaPriority,
    MediaPriorityScope,
    MediaTransfer,
)
from tgdrive.media.port import (
    MEDIA_BLOCK_BYTES,
    BlockKey,
    TelegramMediaClient,
    TelegramMediaPort,
)
from tgdrive.media.stream_pipeline import (
    HEAD_WAIT_SECONDS,
    _AdaptiveReadAhead,
    _ScratchBudget,
    _StreamFrame,
    _StreamFrames,
    pooled_block_identity,
)
from tgdrive.media.stream_pipeline import (
    stream_pooled_media as _stream_pooled_media,
)
from tgdrive.storage import pacing as pacing

BLOCK = MEDIA_BLOCK_BYTES
# The index only names cached blocks. Each save rewrites all of it.
INDEX_SAVE_SECONDS = 60

__all__ = [
    "BLOCK",
    "HEAD_WAIT_SECONDS",
    "CachedSourceUnavailable",
    "CachedSourceVersion",
    "MediaBlockIndex",
    "MediaReadCache",
    "_AdaptiveReadAhead",
    "_ScratchBudget",
    "_StreamFrame",
    "_StreamFrames",
    "media_cache_for",
    "media_capacity_options",
    "peek_media_cache",
    "pooled_block_identity",
    "set_media_cache_for",
    "stream_pooled_media",
]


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
            cache.index.storage_settings = settings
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
        self._fill_priorities: dict[Any, MediaPriorityScope] = {}
        self._active_keys = {}
        self._pending = {}
        self._hot_keys = set()
        self._pending_bytes = 0
        self._writer = None
        self._index_timer: asyncio.TimerHandle | None = None
        self._index_save: asyncio.Task[None] | None = None
        self._flush_lock = asyncio.Lock()
        self._generation = 0
        self._closed = False
        self._prune_lock = asyncio.Lock()
        self._hits = self._misses = 0
        self.index = MediaBlockIndex(
            self.directory,
            self.disk,
            storage_settings=storage_settings,
            min_free_bytes=self.policy.min_free_bytes,
        )

    @staticmethod
    def _file_identity(
        channel_id: Any,
        message_id: Any,
        size: Any,
        parts: Any,
        representation: Any = None,
    ) -> str:
        return MediaBlockIndex.file_identity(
            channel_id, message_id, size, parts, representation
        )

    @property
    def _files(self) -> dict[str, dict[str, Any]]:
        return self.index.files

    @_files.setter
    def _files(self, value: dict[str, dict[str, Any]]) -> None:
        self.index.files = value

    @property
    def _blocks(self) -> dict[tuple[Any, ...], dict[str, Any]]:
        return self.index.blocks

    @_blocks.setter
    def _blocks(self, value: dict[tuple[Any, ...], dict[str, Any]]) -> None:
        self.index.blocks = value

    @property
    def _file_lookup(self) -> dict[tuple[Any, ...], tuple[str, int]]:
        return self.index.file_lookup

    @_file_lookup.setter
    def _file_lookup(self, value: dict[tuple[Any, ...], tuple[str, int]]) -> None:
        self.index.file_lookup = value

    @property
    def _index_dirty(self) -> bool:
        return self.index.dirty

    @_index_dirty.setter
    def _index_dirty(self, value: bool) -> None:
        self.index.dirty = value

    @property
    def _data_revision(self) -> int:
        return self.index.data_revision

    @_data_revision.setter
    def _data_revision(self, value: int) -> None:
        self.index.data_revision = value

    @property
    def _metadata_task(self) -> asyncio.Task[None] | None:
        return self.index.metadata_task

    @_metadata_task.setter
    def _metadata_task(self, value: asyncio.Task[None] | None) -> None:
        self.index.metadata_task = value

    @property
    def _metadata_seen(self) -> set[str]:
        return self.index.metadata_seen

    @_metadata_seen.setter
    def _metadata_seen(self, value: set[str]) -> None:
        self.index.metadata_seen = value

    @property
    def active_streams(self) -> int:
        """Number of pooled streams currently borrowing scratch frames."""
        return self._active_streams

    def begin_stream(self) -> None:
        """Register an active pooled stream."""
        self._active_streams += 1

    def end_stream(self) -> None:
        """Unregister an active pooled stream."""
        self._active_streams -= 1

    def fill_priority(self, key: BlockKey) -> MediaPriorityScope | None:
        """Return the shared priority scope for an in-flight fill, if any."""
        return self._fill_priorities.get(key)

    def refresh_capacity(self, *, force: bool = False) -> None:
        """Recompute RAM and stream scratch bounds from host memory headroom."""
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

    def _refresh_capacity(self, *, force: bool = False) -> None:
        self.refresh_capacity(force=force)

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
        return self.index.register_file(
            channel_id=channel_id,
            message_id=message_id,
            size=size,
            name=name,
            parts=parts,
            representation=representation,
            purpose=purpose,
        )

    def register_block(self, key, expected):
        self.index.register_block(key, expected)

    def backfill_metadata(self, store, channel_id):
        self.index.backfill_metadata(
            store,
            channel_id,
            generation=self._generation,
            is_closed=lambda: self._closed,
            current_generation=lambda: self._generation,
            persist=self._persist_index,
        )

    def cached_source_version(self, *, channel_id, message_id, size, parts=None):
        return self.index.cached_source_version(
            channel_id=channel_id,
            message_id=message_id,
            size=size,
            parts=parts,
            generation=self._generation,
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
        async def disk_ready(keys):
            if self.disk is None:
                return set()
            return set(await disk_call(self.disk.ready, keys))

        def has_memory_or_pending(key):
            return key in self._pending or self.memory._hit(key) is not None

        async def read_block(key, expected):
            payload = self._pending.get(key)
            if payload is None:
                payload = self.memory._hit(key)
            if payload is None and self.disk is not None:
                payload = await disk_call(self.disk.read, key, expected)
            return payload

        async for payload in self.index.cached_file_blocks(
            channel_id=channel_id,
            message_id=message_id,
            size=size,
            parts=parts,
            version=version,
            max_bytes=max_bytes,
            authorize=authorize,
            is_closed=lambda: self._closed,
            current_generation=lambda: self._generation,
            disk_ready=disk_ready,
            has_memory_or_pending=has_memory_or_pending,
            read_block=read_block,
        ):
            yield payload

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
        self.refresh_capacity()
        bound = (
            self.memory.max_entries
            + (self.disk.max_entries if self.disk is not None else 0)
            + 128
        )
        if len(self.index.blocks) > bound:
            async with self._prune_lock:
                memory_keys = (
                    set(self.memory.entries)
                    | set(self._pending)
                    | set(self.memory.flights)
                    | set(self._active_keys)
                )
                disk_keys = (
                    set(await disk_call(self.disk.ready, list(self.index.blocks)))
                    if self.disk is not None
                    else set()
                )
                self.index.prune(memory_keys | disk_keys)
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
                payload = await disk_call(self.disk.read, key, expected)
                if payload is not None:
                    return payload
            generation = self._generation
            payload = await remote()
            if len(payload) != expected:
                raise OSError("Telegram read ended before the declared block length")
            if generation == self._generation:
                self.index.record_download(key)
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
                elif not self._pending or priority_scope.priority == "preload":
                    # Without RAM for a queue, every block waits for its write.
                    # When the queue is full, only preparation waits; a viewer
                    # gets the block now and it is kept in RAM alone.
                    await disk_call(
                        self.disk.write,
                        key,
                        payload,
                        outstanding_bytes=self._outstanding_staging(),
                    )
                    if key in self._hot_keys:
                        await disk_call(self.disk.promote, key)
                        self._hot_keys.discard(key)
                    self.index.dirty = True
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
                        await disk_call(self.disk.promote, key)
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
        while self._pending:
            key = next(iter(self._pending))
            payload = self._pending[key]
            await disk_call(
                disk.write,
                key,
                payload,
                outstanding_bytes=self._outstanding_staging(),
            )
            if key in self._hot_keys:
                await disk_call(disk.promote, key)
                self._hot_keys.discard(key)
            self._pending.pop(key, None)
            self._pending_bytes -= len(payload)
            self._adjust_memory()
        self._save_index_later()

    def _save_index_later(self):
        """Save at most once per interval; a crash loses only recent labels."""
        if self._index_timer is None and not self._closed:
            self._index_timer = asyncio.get_running_loop().call_later(
                INDEX_SAVE_SECONDS, self._start_index_save
            )

    def _start_index_save(self):
        self._index_timer = None
        self._index_save = asyncio.create_task(
            self._persist_index(), name="tgdrive-cache-index"
        )

    async def flush(self):
        async with self._flush_lock:
            await self._flush()

    async def _flush(self):
        if self._writer is not None:
            await asyncio.shield(self._writer)
        await self._persist_index()

    async def _persist_index(self):
        self.index.storage_settings = self.storage_settings
        self.index.min_free_bytes = self.policy.min_free_bytes
        await self.index.persist(
            outstanding_bytes=self._outstanding_staging(),
            write_index=self._write_index,
        )

    def _outstanding_staging(self):
        return self.remaining_staging_bytes() if self.remaining_staging_bytes else 0

    def _write_index(self, value, *, outstanding_bytes=0):
        self.index.storage_settings = self.storage_settings
        self.index.min_free_bytes = self.policy.min_free_bytes
        self.index.write_index(value, outstanding_bytes=outstanding_bytes)

    async def reconfigure(self, policy):
        await self.flush()
        self.policy = policy
        self.index.reconfigure(
            min_free_bytes=policy.min_free_bytes,
            storage_settings=self.storage_settings,
        )
        self.memory.ttl = policy.memory_ttl_seconds
        self.memory.protected_fraction = policy.protected_fraction
        self.refresh_capacity(force=True)
        if self.disk is not None:
            await disk_call(
                self.disk.reconfigure,
                max_bytes=policy.disk_max_bytes,
                ttl=policy.ttl_seconds,
                min_free_bytes=policy.min_free_bytes,
                protected_fraction=policy.protected_fraction,
            )

    async def clear(self, file_id=None):
        self._generation += 1
        await self.index.stop_metadata()
        self.index.metadata_seen.clear()
        await self.flush()
        keys = self.index.keys_for_file(file_id)
        if self.disk is not None:
            await disk_call(self.disk.clear, None if file_id is None else keys)
        for key in keys:
            self.memory.discard(key)
            self._hot_keys.discard(key)
        self.index.clear_entries(file_id)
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

    async def disk_state(self):
        """Disk limits and headroom, without listing the cached blocks."""
        if self.disk is None:
            return {"available": False, "bytes": 0, "max_bytes": 0}
        return await disk_call(
            self.disk.snapshot, outstanding_bytes=self._outstanding_staging()
        )

    async def holds(self, file_id, start, end):
        """Whether one file's byte range is completely cached right now."""
        self.memory._hit(())
        blocks = {
            key: [row["start"], row["end"]]
            for key, row in self.index.blocks.items()
            if row["file_id"] == file_id and row["start"] < end and row["end"] > start
        }
        ready = {
            key for key in blocks if key in self.memory.entries or key in self._pending
        }
        if self.disk is not None and len(ready) < len(blocks):
            ready.update(
                await disk_call(
                    self.disk.ready, [key for key in blocks if key not in ready]
                )
            )
        return any(
            low <= start and high >= end
            for low, high in merge_ranges([blocks[key] for key in ready])
        )

    async def snapshot(self):
        self.refresh_capacity()
        self.memory._hit(())  # Expire idle RAM entries before reporting readiness.
        disk = await self.disk_state()
        disk_keys = (
            set(await disk_call(self.disk.ready, list(self.index.blocks)))
            if self.disk is not None
            else set()
        )
        memory_keys = set(self.memory.entries) | set(self._pending)
        grouped = {}
        for key, block in self.index.blocks.items():
            memory_ranges, disk_ranges = grouped.setdefault(block["file_id"], ([], []))
            interval = (block["start"], block["end"])
            if key in memory_keys:
                memory_ranges.append(interval)
            if key in disk_keys:
                disk_ranges.append(interval)
        files = []
        for identity, row in self.index.files.items():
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
        self.index.prune(live)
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
        if self._index_timer is not None:
            self._index_timer.cancel()
            self._index_timer = None
        await self.index.stop_metadata()
        # The index lock orders this last save after one already running.
        await self.flush()
        if self._index_save is not None:
            await self._index_save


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
) -> AsyncGenerator[bytes]:
    """Compatibility entry point forwarding media_reader monkeypatch targets."""
    iterator = _stream_pooled_media(
        pool,
        client,
        message,
        channel=channel,
        limit=limit,
        offset=offset,
        background=background,
        authorize=authorize,
        request_id=request_id,
        retain_hot=retain_hot,
        transfer=transfer,
        cache=cache,
        _read_ahead_cls=_AdaptiveReadAhead,
        _cache_resolver=media_cache_for,
    )
    try:
        async for chunk in iterator:
            yield chunk
    finally:
        await iterator.aclose()

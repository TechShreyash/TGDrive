"""Private bounded disk cache for immutable, already-authorized media blocks."""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import secrets
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import partial
from pathlib import Path

from tgdrive.core import sizing
from tgdrive.storage.capacity import (
    CapacityUnavailable,
    DiskCapacity,
    measure_capacity,
    probe_for_directory,
    require_headroom,
    usable_headroom,
)

# Cache files have their own threads. Database calls wait in asyncio's default
# pool, and a slow database must not delay bytes that are already on this disk.
_DISK_THREADS = ThreadPoolExecutor(
    sizing.current().disk_threads, thread_name_prefix="media-disk"
)


async def disk_call[**P, T](
    function: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """Like asyncio.to_thread, for files in the media and preview caches."""
    return await asyncio.get_running_loop().run_in_executor(
        _DISK_THREADS, partial(function, *args, **kwargs)
    )


def write_checked_atomic(
    path: Path,
    payload: bytes,
    *,
    storage_settings=None,
    backing_capacity_dir=None,
    min_free_bytes: int = 0,
    outstanding_bytes: int = 0,
    prefix: str = ".media-",
) -> None:
    """Verify disk headroom, then write and replace ``path`` atomically."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    probe = (
        probe_for_directory(storage_settings, path.parent)
        if storage_settings is not None
        else backing_capacity_dir
    )
    require_headroom(
        measure_capacity(path.parent, probe_directory=probe),
        len(payload),
        reserve_bytes=min_free_bytes,
        outstanding_bytes=outstanding_bytes,
    )
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=prefix)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(payload)
        os.replace(temporary, path)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary)


class DiskMediaCache:
    """Disposable bytes with scan-resistant probation/protected retention."""

    def __init__(
        self,
        directory: Path,
        *,
        max_bytes=512 * 1024**2,
        ttl: float = 86400,
        max_entries=None,
        min_free_bytes=0,
        protected_fraction=0.75,
        backing_capacity_dir=None,
        storage_settings=None,
    ):
        self.directory = Path(directory)
        self.backing_capacity_dir = backing_capacity_dir
        self.storage_settings = storage_settings
        self.max_bytes, self.ttl = max_bytes, ttl
        self.min_free_bytes = min_free_bytes
        self.protected_fraction = protected_fraction
        self._explicit_max_entries = max_entries
        self.max_entries = max_entries or self._entry_limit(max_bytes)
        self._lock = threading.Lock()
        self._entries = None
        self._protected = OrderedDict()
        self._protected_bytes = 0
        self._probation = OrderedDict()
        self._size = 0
        self._hits = self._misses = self._evictions = self._write_failures = 0

    def _capacity(self):
        try:
            probe = (
                probe_for_directory(self.storage_settings, self.directory)
                if self.storage_settings is not None
                else self.backing_capacity_dir
            )
        except CapacityUnavailable:
            # Preserve raw guest reporting without accepting it as fallback for
            # an ambiguous or out-of-root configured backing mapping.
            measured = measure_capacity(self.directory)
            return DiskCapacity(
                measured.filesystem,
                None,
                True,
                measured.filesystem_device,
            )
        return measure_capacity(self.directory, probe_directory=probe)

    @staticmethod
    def _entry_limit(budget):
        return max(1024, math.ceil(budget / 1024**2) + 32)

    @staticmethod
    def _key(identity):
        return hashlib.sha256(repr(identity).encode()).hexdigest()

    def _remove(self, key):
        item = None
        if self._entries is not None:
            item = self._entries.pop(key, None)
            if item:
                self._size -= item[0]
        if key in self._protected:
            self._protected.pop(key)
            self._protected_bytes -= item[0] if item else 0
        self._probation.pop(key, None)
        (self.directory / (key + ".block")).unlink(missing_ok=True)

    def _prepare(self):
        if self._entries is not None:
            return
        if self.directory.is_symlink():
            raise OSError("Media cache directory must not be a symbolic link")
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory.chmod(0o700)
        rows = []
        now = time.time()
        for path in self.directory.iterdir():
            if path.suffix == ".tmp":
                path.unlink(missing_ok=True)
            elif path.suffix == ".block":
                stat = path.lstat()
                if path.is_symlink() or stat.st_mtime + self.ttl <= now:
                    path.unlink(missing_ok=True)
                else:
                    rows.append((path.stem, stat.st_size, stat.st_mtime))
        self._entries = OrderedDict(
            (key, (size, touched))
            for key, size, touched in sorted(rows, key=lambda row: row[2])
        )
        self._probation = OrderedDict.fromkeys(self._entries)
        self._size = sum(size for size, _ in self._entries.values())
        self._trim()

    def _demote(self):
        assert self._entries is not None
        ceiling = self.max_bytes * self.protected_fraction
        while self._protected and self._protected_bytes > ceiling:
            key, _ = self._protected.popitem(last=False)
            self._protected_bytes -= self._entries[key][0]
            self._probation[key] = None

    def _victim(self):
        return (
            next(iter(self._probation))
            if self._probation
            else next(iter(self._protected))
        )

    def _trim(self, incoming=0, incoming_entries=0):
        now = time.time()
        while self._entries:
            key = next(iter(self._entries))
            _, touched = self._entries[key]
            if touched + self.ttl <= now:
                self._remove(key)
            else:
                break
        self._demote()
        while self._entries and (
            self._size + incoming > self.max_bytes
            or len(self._entries) + incoming_entries > self.max_entries
        ):
            self._remove(self._victim())
            self._evictions += 1

    def lacks(self, identity) -> bool:
        """Whether a block is surely not here, told without the disk or a lock."""
        entries = self._entries
        if entries is None or self._key(identity) in entries:
            return False
        self._misses += 1
        return True

    def read(self, identity, expected):
        try:
            with self._lock:
                self._prepare()
                assert self._entries is not None
                key = self._key(identity)
                item = self._entries.get(key)
                if item is None:
                    self._misses += 1
                    return None
                path = self.directory / (key + ".block")
                if (
                    item[0] != expected + 32
                    or item[1] + self.ttl <= time.time()
                    or path.is_symlink()
                ):
                    self._remove(key)
                    self._misses += 1
                    return None
                handle = path.open("rb")
            # Read and hash outside the lock so viewers' cache hits run in
            # parallel. An open handle survives a concurrent unlink/replace on
            # POSIX, and the digest still rejects any torn or foreign bytes.
            with handle:
                payload = handle.read(expected + 33)
            digest, data = payload[:32], payload[32:]
            valid = len(data) == expected and hashlib.sha256(data).digest() == digest
            with self._lock:
                if self._entries is None or self._entries.get(key) != item:
                    # Replaced or evicted meanwhile; serve verified bytes but
                    # leave the newer entry's bookkeeping untouched.
                    return data if valid else None
                if not valid:
                    self._remove(key)
                    self._misses += 1
                    return None
                now = time.time()
                self._entries[key] = (item[0], now)
                self._entries.move_to_end(key)
                if key not in self._protected:
                    self._protected_bytes += item[0]
                self._protected[key] = None
                self._probation.pop(key, None)
                self._protected.move_to_end(key)
                self._demote()
                os.utime(path, (now, now), follow_symlinks=False)
                self._hits += 1
                return data
        except OSError:
            return None

    def write(self, identity, data, *, outstanding_bytes=0):
        if not data or len(data) + 32 > self.max_bytes:
            return False
        temporary = None
        try:
            with self._lock:
                self._prepare()
                assert self._entries is not None
                capacity = self._capacity()
                # A broken configured probe is not pressure that eviction can fix.
                require_headroom(capacity, 0)
                key = self._key(identity)
                self._remove(key)
                size = len(data) + 32
                self._trim(size, 1)
                # Removal and retention trimming may already have freed enough.
                capacity = self._capacity()
                room = usable_headroom(capacity, self.min_free_bytes, outstanding_bytes)
                while self._entries and room is not None and room < size:
                    self._remove(self._victim())
                    self._evictions += 1
                    capacity = self._capacity()
                    room = usable_headroom(
                        capacity, self.min_free_bytes, outstanding_bytes
                    )
                require_headroom(
                    capacity,
                    size,
                    reserve_bytes=self.min_free_bytes,
                    outstanding_bytes=outstanding_bytes,
                )
                temporary = self.directory / (secrets.token_hex(16) + ".tmp")
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(hashlib.sha256(data).digest() + data)
                temporary.replace(self.directory / (key + ".block"))
                self._entries[key] = (size, time.time())
                self._probation[key] = None
                self._size += size
                return True
        except OSError:
            self._write_failures += 1
            return False
        finally:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)

    def reconfigure(self, *, max_bytes, ttl, min_free_bytes, protected_fraction):
        with self._lock:
            self.max_bytes, self.ttl = max_bytes, ttl
            self.min_free_bytes, self.protected_fraction = (
                min_free_bytes,
                protected_fraction,
            )
            self.max_entries = self._explicit_max_entries or self._entry_limit(
                max_bytes
            )
            try:
                self._prepare()
                assert self._entries is not None
                self._trim()
            except OSError:
                pass

    def promote(self, identity):
        """Explicit owner preparation counts as reuse, after a verified fill."""
        with self._lock:
            try:
                self._prepare()
                assert self._entries is not None
                key = self._key(identity)
                item = self._entries.get(key)
                if item is not None:
                    if key not in self._protected:
                        self._protected_bytes += item[0]
                    self._protected[key] = None
                    self._protected.move_to_end(key)
                    self._probation.pop(key, None)
                    self._demote()
            except OSError:
                pass

    def clear(self, identities=None):
        with self._lock:
            try:
                self._prepare()
                assert self._entries is not None
                keys = (
                    list(self._entries)
                    if identities is None
                    else [self._key(identity) for identity in identities]
                )
                for key in keys:
                    self._remove(key)
            except OSError:
                pass

    def remove_known_blocks(self, identities):
        """Remove known entries even when a crash prevented inventory writes."""
        with self._lock:
            if self.directory.resolve() != self.directory.absolute():
                raise OSError("Media cache directory must not use symbolic links")
            for identity in identities:
                self._remove(self._key(identity))

    def ready(self, identities):
        """Inventory only; actual reads still verify length and checksum."""
        with self._lock:
            try:
                self._prepare()
                assert self._entries is not None
                self._trim()
                return [
                    identity
                    for identity in identities
                    if (key := self._key(identity)) in self._entries
                    and (self.directory / (key + ".block")).is_file()
                ]
            except OSError:
                return []

    def snapshot(self, *, outstanding_bytes=0):
        with self._lock:
            available = True
            try:
                self._prepare()
                assert self._entries is not None
                self._trim()
                capacity = self._capacity()
                free = capacity.filesystem.free if capacity.filesystem else None
                available = capacity.effective_free_bytes is not None
            except OSError:
                capacity = self._capacity()
                available, free = False, None
            return {
                "available": available,
                "enabled": self.max_bytes > 0,
                "capacity": capacity.as_dict(self.min_free_bytes, outstanding_bytes),
                "bytes": self._size,
                "max_bytes": self.max_bytes,
                "entries": len(self._entries or ()),
                "max_entries": self.max_entries,
                "protected_entries": len(self._protected),
                "free_bytes": free,
                "min_free_bytes": self.min_free_bytes,
                "hits": self._hits,
                "misses": self._misses,
                "evictions": self._evictions,
                "write_failures": self._write_failures,
            }

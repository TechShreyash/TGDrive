"""Worker threads, split so one kind of waiting cannot stop another.

Python's default pool has CPU count + 4 threads. Most of TGDrive's blocking work
waits for the network, so that is far too few on a small server. Catalog writes
also wait for each other, and password hashing is slow and needs much memory, so
both have their own pool. A fourth pool computes on file bytes. The server's size
decides the number of threads.
"""

from __future__ import annotations

import asyncio
import contextvars
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from typing import TypedDict

from tgdrive.core import sizing
from tgdrive.core.timings import RecentTimings, TimingSummary

# Handing over fewer bytes costs the event loop more than the work itself.
CPU_THREAD_BYTES = 512 * 1024


class WorkerPoolSnapshot(TypedDict):
    threads: int
    waiting: int
    queue: TimingSummary


class WorkerPool(ThreadPoolExecutor):
    """A thread pool that records how long work waited for a free thread."""

    def __init__(self, name: str, threads: int) -> None:
        super().__init__(threads, thread_name_prefix=f"tgdrive-{name}")
        self.threads = threads
        self.queue_time = RecentTimings()
        self._waiting = 0
        self._waiting_lock = threading.Lock()

    def _count_waiting(self, change: int) -> None:
        with self._waiting_lock:
            self._waiting += change

    def submit[**P, T](
        self, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
    ) -> Future[T]:
        queued_at = time.perf_counter()

        def run() -> T:
            self._count_waiting(-1)
            self.queue_time.add(time.perf_counter() - queued_at)
            return fn(*args, **kwargs)

        def dropped(future: Future[T]) -> None:
            # Work cancelled before a thread took it never reaches run().
            if future.cancelled():
                self._count_waiting(-1)

        self._count_waiting(1)
        try:
            future = super().submit(run)
        except BaseException:
            self._count_waiting(-1)
            raise
        future.add_done_callback(dropped)
        return future

    def snapshot(self) -> WorkerPoolSnapshot:
        return {
            "threads": self.threads,
            "waiting": self._waiting,
            "queue": self.queue_time.snapshot(),
        }


_guard = threading.Lock()
_pools: dict[str, WorkerPool] = {}
_NAMES = ("write", "hash", "cpu")


def _threads(name: str) -> int:
    sizes = sizing.current()
    return {
        # Reads, disk and other short blocking work: all of asyncio.to_thread.
        "io": sizes.io_threads,
        # One write runs at a time; the others wait here instead of in "io".
        "write": sizes.write_threads,
        "hash": sizes.hash_threads,
        # Decryption and checksums release Python's lock, so each of these threads
        # can keep one more CPU busy. With one CPU that work stays on the event loop.
        "cpu": sizes.cpu_threads,
    }[name]


def install_default_pool() -> None:
    """Replace the running loop's default pool; the loop shuts it down."""
    pool = WorkerPool("io", _threads("io"))
    asyncio.get_running_loop().set_default_executor(pool)
    with _guard:
        _pools["io"] = pool


def _submit[T](name: str, call: Callable[[], T]) -> Future[T]:
    with _guard:
        pool = _pools.get(name)
        if pool is None:
            pool = _pools[name] = WorkerPool(name, _threads(name))
        # Submit under the guard so close_worker_pools cannot come in between.
        return pool.submit(call)


async def _run[T](name: str, call: Callable[[], T]) -> T:
    # Request policy travels in context variables, as with asyncio.to_thread.
    context = contextvars.copy_context()
    return await asyncio.wrap_future(_submit(name, lambda: context.run(call)))


async def write_thread[**P, T](
    callback: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """Like asyncio.to_thread, for work that can wait for the database write lock."""
    return await _run("write", partial(callback, *args, **kwargs))


async def hash_thread[**P, T](
    callback: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """Like asyncio.to_thread, for password hashing."""
    return await _run("hash", partial(callback, *args, **kwargs))


def submit_cpu[**P, T](
    size: int, callback: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> Future[T] | None:
    """Start work on ``size`` bytes in a thread, or None if the caller is faster."""
    if size < CPU_THREAD_BYTES or _threads("cpu") < 2:
        return None
    return _submit("cpu", partial(callback, *args, **kwargs))


def close_worker_pools() -> None:
    """Finish accepted work and stop the threads. Later work starts a new pool."""
    with _guard:
        closing = [_pools.pop(name) for name in _NAMES if name in _pools]
        # The event loop owns the default pool; only stop reporting it.
        _pools.pop("io", None)
    for pool in closing:
        pool.shutdown()


def worker_pools_snapshot() -> dict[str, WorkerPoolSnapshot]:
    with _guard:
        pools = dict(_pools)
    return {name: pool.snapshot() for name, pool in pools.items()}

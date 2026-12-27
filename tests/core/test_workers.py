"""Worker pools keep reads, catalog writes and password hashing apart."""

from __future__ import annotations

import asyncio
import contextvars
import threading

import pytest

from tgdrive.core import workers
from tgdrive.core.concurrency import owned_cpu, owned_write
from tgdrive.core.timings import RecentTimings
from tgdrive.storage.mongo import MongoBackend


@pytest.fixture(autouse=True)
def fresh_pools():
    workers.close_worker_pools()
    yield
    workers.close_worker_pools()


async def test_default_pool_runs_many_waiting_reads_at_once():
    workers.install_default_pool()
    together = threading.Barrier(workers.IO_THREADS)
    await asyncio.gather(
        *(
            asyncio.to_thread(together.wait, timeout=10)
            for _ in range(workers.IO_THREADS)
        )
    )
    snapshot = workers.worker_pools_snapshot()["io"]
    assert snapshot["threads"] == workers.IO_THREADS
    assert snapshot["waiting"] == 0
    assert snapshot["queue"]["count"] == workers.IO_THREADS


async def test_mongodb_connections_cover_every_worker_thread():
    backend = MongoBackend("mongodb://synthetic.invalid", "tgdrive")
    try:
        pool = backend.client.options.pool_options.max_pool_size
    finally:
        backend.client.close()
    assert pool is not None and pool > workers.IO_THREADS + workers.WRITE_THREADS


async def test_waiting_writers_and_hashing_leave_reads_free():
    workers.install_default_pool()
    release = threading.Event()
    queued = workers.IO_THREADS + workers.WRITE_THREADS
    waiting = [
        asyncio.create_task(workers.write_thread(release.wait, 10))
        for _ in range(queued)
    ]
    waiting += [
        asyncio.create_task(workers.hash_thread(release.wait, 10))
        for _ in range(workers.HASH_THREADS)
    ]
    try:
        await asyncio.sleep(0)
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "read"), 5) == "read"
        snapshot = workers.worker_pools_snapshot()
        assert snapshot["write"]["waiting"] >= queued - workers.WRITE_THREADS
        assert snapshot["io"]["waiting"] == 0
    finally:
        release.set()
        assert all(await asyncio.gather(*waiting))
    assert workers.worker_pools_snapshot()["write"]["waiting"] == 0


@pytest.fixture
def cpu_threads(monkeypatch):
    def configure(threads):
        monkeypatch.setattr(workers, "CPU_THREADS", threads)
        monkeypatch.setitem(workers._SIZES, "cpu", threads)

    return configure


async def test_byte_work_leaves_the_event_loop_only_when_that_pays(cpu_threads):
    here = threading.get_ident()
    large = workers.CPU_THREAD_BYTES
    cpu_threads(1)
    assert await owned_cpu(large, threading.get_ident) == here
    cpu_threads(2)
    assert await owned_cpu(large - 1, threading.get_ident) == here
    assert "cpu" not in workers.worker_pools_snapshot()
    assert await owned_cpu(large, threading.get_ident) != here
    assert workers.worker_pools_snapshot()["cpu"]["threads"] == 2


async def test_cancelled_byte_work_is_dropped_in_the_queue_and_drained_in_a_thread(
    cpu_threads,
):
    cpu_threads(2)
    size = workers.CPU_THREAD_BYTES
    entered, release = threading.Barrier(3), threading.Event()
    done = []

    def work(name):
        entered.wait(5)
        assert release.wait(5)
        done.append(name)

    running = [asyncio.create_task(owned_cpu(size, work, index)) for index in range(2)]
    try:
        await asyncio.to_thread(entered.wait, 5)
        queued = asyncio.create_task(owned_cpu(size, done.append, "queued"))
        await asyncio.sleep(0)
        assert workers.worker_pools_snapshot()["cpu"]["waiting"] == 1
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(queued, 2)
        assert workers.worker_pools_snapshot()["cpu"]["waiting"] == 0
        for _ in range(2):
            running[0].cancel()
            await asyncio.sleep(0.01)
        assert not running[0].done()
    finally:
        release.set()
    results = await asyncio.gather(*running, return_exceptions=True)
    assert isinstance(results[0], asyncio.CancelledError) and results[1] is None
    assert sorted(done) == [0, 1]


async def test_errors_of_byte_work_reach_the_caller(cpu_threads):
    def fail():
        raise ValueError("damaged")

    for threads in (1, 2):
        cpu_threads(threads)
        with pytest.raises(ValueError, match="damaged"):
            await owned_cpu(workers.CPU_THREAD_BYTES, fail)


async def test_write_pool_keeps_context_errors_and_cancelled_work_straight():
    policy = contextvars.ContextVar("policy", default="full")
    policy.set("restricted")
    assert await workers.write_thread(policy.get) == "restricted"

    def fail():
        raise ValueError("refused")

    with pytest.raises(ValueError, match="refused"):
        await workers.write_thread(fail)

    release = threading.Event()
    ran = []
    blockers = [
        asyncio.create_task(workers.write_thread(release.wait, 10))
        for _ in range(workers.WRITE_THREADS)
    ]
    queued = asyncio.create_task(workers.write_thread(ran.append, "late"))
    await asyncio.sleep(0)
    queued.cancel()
    await asyncio.gather(queued, return_exceptions=True)
    release.set()
    await asyncio.gather(*blockers)
    assert ran == []
    assert workers.worker_pools_snapshot()["write"]["waiting"] == 0


async def test_cancelled_owned_write_is_drained():
    entered, release = threading.Event(), threading.Event()

    def commit():
        entered.set()
        assert release.wait(5)

    task = asyncio.create_task(owned_write(commit))
    assert await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_closing_finishes_work_and_later_work_gets_a_new_pool():
    release = threading.Event()
    finished = []

    def write():
        assert release.wait(5)
        finished.append(True)

    task = asyncio.create_task(workers.write_thread(write))
    await asyncio.sleep(0)
    closing = threading.Thread(target=workers.close_worker_pools)
    closing.start()
    release.set()
    await asyncio.to_thread(closing.join, 5)
    assert not closing.is_alive() and finished == [True]
    await task
    assert workers.worker_pools_snapshot() == {}
    assert await workers.write_thread(lambda: 7) == 7


def test_recent_timings_forget_old_minutes():
    now = [600.0]
    timings = RecentTimings(clock=lambda: now[0])
    assert timings.snapshot() == {"count": 0, "average_ms": 0.0, "max_ms": 0.0}
    timings.add(0.4)
    now[0] += 60
    timings.add(0.2)
    assert timings.snapshot() == {"count": 2, "average_ms": 300.0, "max_ms": 400.0}
    now[0] += 240
    assert timings.snapshot() == {"count": 1, "average_ms": 200.0, "max_ms": 200.0}
    now[0] += 3600
    assert timings.snapshot()["count"] == 0

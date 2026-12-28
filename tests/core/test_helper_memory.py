"""Helper programs start only while the server has memory for them."""

import asyncio

import pytest

from tgdrive.core import helper_memory
from tgdrive.core.helper_memory import HelperMemory, smaller_limit

MIB = 1024**2


@pytest.fixture(autouse=True)
def quick_checks(monkeypatch):
    monkeypatch.setattr(helper_memory, "CHECK_SECONDS", 0.01)


def memory(budget=300, free=None):
    state = {"free": free}
    pool = HelperMemory(lambda: budget, free_memory=lambda: state["free"])
    return pool, state


async def settle(task):
    for _ in range(5):
        await asyncio.sleep(0)
    return task.done()


async def test_programs_share_one_budget_and_the_next_one_waits():
    pool, _ = memory()
    first, second = await pool.acquire(100), await pool.acquire(200)
    third = asyncio.create_task(pool.acquire(100))
    assert not await settle(third)
    assert pool.snapshot() == {
        "running": 2,
        "waiting": 1,
        "waiting_for": "helpers",
        "reserved_bytes": 300,
        "budget_bytes": 300,
    }
    assert not pool.needs_memory
    pool.release(first)
    assert await asyncio.wait_for(third, 1) == 100
    pool.release(second)
    pool.release(100)
    assert pool.running == pool.reserved == pool.waiting == 0


async def test_a_small_server_runs_one_program_at_a_time_with_a_smaller_limit():
    pool, _ = memory(budget=140)
    granted = await pool.acquire(256)
    assert granted == 140
    assert smaller_limit(granted, 256) == 140 + helper_memory.UNUSED_BYTES
    assert smaller_limit(256, 256) is None
    following = asyncio.create_task(pool.acquire(256))
    assert not await settle(following)
    pool.release(granted)
    assert await asyncio.wait_for(following, 1) == 140


async def test_low_memory_waits_reports_once_and_continues():
    pool, state = memory(free=50)
    reports = []

    async def report():
        reports.append(pool.obstacle)

    task = asyncio.create_task(pool.acquire(100, on_wait=report))
    await asyncio.sleep(0.05)
    assert not task.done()
    assert pool.needs_memory and reports == ["memory"]
    state["free"] = 100
    assert await asyncio.wait_for(task, 1) == 100
    assert not pool.needs_memory


async def test_a_lone_program_starts_after_a_while_but_not_beside_another(monkeypatch):
    """Free memory is only an estimate, so it must never block work for ever."""
    monkeypatch.setattr(helper_memory, "PATIENCE_SECONDS", 0.03)
    pool, _ = memory(free=0)
    assert await asyncio.wait_for(pool.acquire(100), 1) == 100
    second = asyncio.create_task(pool.acquire(100))
    await asyncio.sleep(0.1)
    assert not second.done() and pool.needs_memory
    pool.release(100)
    assert await asyncio.wait_for(second, 1) == 100


async def test_a_number_chosen_by_the_owner_waits_only_for_free_memory():
    pool, state = memory(budget=100)
    await pool.acquire(100, budgeted=False)
    assert await asyncio.wait_for(pool.acquire(100, budgeted=False), 1) == 100
    state["free"] = 0
    third = asyncio.create_task(pool.acquire(100, budgeted=False))
    assert not await settle(third)
    assert pool.needs_memory
    third.cancel()


async def test_viewers_go_before_background_work():
    pool, _ = memory(budget=100)
    await pool.acquire(100)
    order = []

    async def run(name, background):
        async with pool.reserve(100, background=background):
            order.append(name)

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(run("rebuild", True))
        await asyncio.sleep(0)
        tasks.create_task(run("viewer", False))
        await asyncio.sleep(0)
        pool.release(100)
    assert order == ["viewer", "rebuild"]


@pytest.mark.parametrize("failing", ["cancelled", "report"])
async def test_a_program_that_never_started_leaves_nothing_behind(failing):
    pool, _ = memory(budget=100)
    await pool.acquire(100)

    async def report():
        if failing == "report":
            raise RuntimeError("the job is gone")

    task = asyncio.create_task(pool.acquire(100, on_wait=report))
    await settle(task)
    task.cancel()
    with pytest.raises((asyncio.CancelledError, RuntimeError)):
        await task
    assert (pool.running, pool.reserved, pool.waiting) == (1, 100, 0)
    assert pool.snapshot()["waiting_for"] is None
    pool.release(100)
    assert await pool.acquire(100) == 100

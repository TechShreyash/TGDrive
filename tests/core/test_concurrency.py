"""Core cancellation-draining and journalled worker primitive tests."""

from __future__ import annotations

import asyncio
import threading

import pytest

from tgdrive.core.concurrency import await_owned, journalled, owned_worker


async def test_journalled_drains_worker_across_repeated_cancellation():
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    caller_thread = threading.get_ident()

    def work():
        assert threading.get_ident() != caller_thread
        entered.set()
        assert release.wait(3)
        finished.set()
        return "committed"

    task = asyncio.create_task(owned_worker(work))
    try:
        assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), 3)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_journalled_returns_result_when_uncancelled():
    @journalled
    async def add(a: int, b: int) -> int:
        await asyncio.sleep(0)
        return a + b

    assert await add(2, 3) == 5


async def test_await_owned_invokes_on_cancel_once_and_propagates_worker_error():
    stop_calls: list[bool] = []
    entered, release = threading.Event(), threading.Event()

    def fail():
        entered.set()
        assert release.wait(3)
        raise ValueError("boom")

    work = asyncio.create_task(asyncio.to_thread(fail))
    outer = asyncio.create_task(
        await_owned(work, on_cancel=lambda: stop_calls.append(True))
    )
    try:
        assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), 3)
        outer.cancel()
        await asyncio.sleep(0)
        outer.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(ValueError, match="boom"):
            await outer
        assert stop_calls == [True]
    finally:
        release.set()
        await asyncio.gather(outer, work, return_exceptions=True)


async def test_await_owned_masks_worker_error_after_cancel_when_requested():
    stop_calls: list[bool] = []
    entered, release = threading.Event(), threading.Event()

    def fail():
        entered.set()
        assert release.wait(3)
        raise ValueError("stop-induced error")

    work = asyncio.create_task(asyncio.to_thread(fail))
    outer = asyncio.create_task(
        await_owned(
            work,
            on_cancel=lambda: stop_calls.append(True),
            cancel_on_exception=True,
        )
    )
    try:
        assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), 3)
        outer.cancel()
        await asyncio.sleep(0)
        outer.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await outer
        assert stop_calls == [True]
    finally:
        release.set()
        await asyncio.gather(outer, work, return_exceptions=True)


async def test_await_owned_propagates_worker_error_when_uncancelled():
    def fail():
        raise ValueError("boom")

    work = asyncio.create_task(asyncio.to_thread(fail))
    with pytest.raises(ValueError, match="boom"):
        await await_owned(work, cancel_on_exception=True)


def test_transfer_tasks_reexports_core_concurrency_primitives():
    from tgdrive.transfers import tasks

    assert tasks._journalled is journalled
    assert tasks._owned_worker is owned_worker

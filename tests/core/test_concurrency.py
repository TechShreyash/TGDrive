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


async def test_finish_owned_returns_result_and_interrupted_flag():
    from tgdrive.core.concurrency import finish_owned

    entered = asyncio.Event()
    release = asyncio.Event()

    async def open_resource():
        entered.set()
        await release.wait()
        return "fd-handle"

    work = asyncio.create_task(open_resource())

    async def runner():
        return await finish_owned(work)

    outer = asyncio.create_task(runner())
    await entered.wait()
    outer.cancel()
    await asyncio.sleep(0)
    outer.cancel()
    await asyncio.sleep(0)
    assert not outer.done()
    release.set()
    result, interrupted = await outer
    assert result == "fd-handle"
    assert interrupted is True


async def test_single_flight_coalesces_and_drains_abandoned_flight():
    from tgdrive.core.concurrency import SingleFlight

    flight: SingleFlight[str, bytes] = SingleFlight()
    calls = 0
    started = asyncio.Event()
    release = asyncio.Event()
    cleaned = asyncio.Event()

    async def load():
        nonlocal calls
        calls += 1
        started.set()
        try:
            await release.wait()
            return b"payload"
        finally:
            await asyncio.sleep(0)
            cleaned.set()

    first = asyncio.create_task(flight.run("k", load))
    second = asyncio.create_task(flight.run("k", load))
    await started.wait()
    assert calls == 1
    release.set()
    assert await asyncio.gather(first, second) == [b"payload", b"payload"]

    # Abandonment cancels and drains before a fresh flight may start.
    started.clear()
    release.clear()
    cleaned.clear()
    abandoned = asyncio.create_task(flight.run("k", load))
    await started.wait()
    abandoned.cancel()
    with pytest.raises(asyncio.CancelledError):
        await abandoned
    assert cleaned.is_set()
    assert not flight.flights

    release.set()
    assert await flight.run("k", load) == b"payload"
    assert calls == 3


async def test_single_flight_enforces_max_pending_and_on_complete():
    from tgdrive.core.concurrency import SingleFlight

    stored: dict[str, str] = {}
    flight: SingleFlight[str, str] = SingleFlight(max_pending=1)
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(value: str) -> str:
        started.set()
        await release.wait()
        return value

    def on_full() -> Exception:
        return RuntimeError("queue full")

    first = asyncio.create_task(
        flight.run(
            "a",
            lambda: slow("A"),
            on_complete=lambda val, abandoned: (
                stored.__setitem__("a", val) if not abandoned else None
            ),
        )
    )
    await started.wait()
    with pytest.raises(RuntimeError, match="queue full"):
        await flight.run("b", lambda: slow("B"), on_full=on_full)
    release.set()
    assert await first == "A"
    assert stored == {"a": "A"}


async def test_single_flight_context_factory_isolates_abandoned_and_fresh_flights():
    from tgdrive.core.concurrency import SingleFlight

    flight: SingleFlight[str, str] = SingleFlight()
    created_contexts: list[str] = []
    joined_contexts: list[str] = []
    started = asyncio.Event()
    release = asyncio.Event()

    def make_context() -> str:
        ctx = f"ctx-{len(created_contexts) + 1}"
        created_contexts.append(ctx)
        return ctx

    async def load(ctx: str) -> str:
        started.set()
        await release.wait()
        return ctx

    async def join(ctx: str) -> None:
        joined_contexts.append(ctx)

    first = asyncio.create_task(
        flight.run("k", load, context_factory=make_context, on_join=join)
    )
    await started.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    started.clear()
    release.set()
    second = await flight.run("k", load, context_factory=make_context, on_join=join)
    assert second == "ctx-2"
    assert created_contexts == ["ctx-1", "ctx-2"]
    assert joined_contexts == ["ctx-1", "ctx-2"]


def test_fair_admission_turns_and_group_ranks():
    from tgdrive.core.concurrency import FairAdmissionTurns, fair_group_ranks

    turns = FairAdmissionTurns(preferred="playback", streak_limit=2)
    assert turns.rank("playback") < turns.rank("demand")
    turns.admitted("playback")
    turns.admitted("playback")
    assert turns.rank("demand") < turns.rank("playback")
    turns.admitted("demand")
    assert turns.rank("playback") < turns.rank("demand")
    assert turns.rank("ahead") == 2 and turns.rank("preload") == 3

    assert fair_group_ranks(["alpha", "beta", "gamma"], "alpha") == {
        "beta": 0,
        "gamma": 1,
        "alpha": 2,
    }

"""Failed accounts return on their own, and the send pace follows FloodWaits."""

import asyncio
import itertools
import time
from typing import Any

import pytest
from telethon.errors import FloodWaitError

from tests.media.test_media_scheduler import wait_until
from tgdrive.media.media_scheduler import MediaScheduler
from tgdrive.telegram import client_pool, origin_admission
from tgdrive.telegram.client_pool import ClientPool, PoolState
from tgdrive.telegram.connection_errors import channel_access_error
from tgdrive.telegram.send_pace import MEMORY_SECONDS, STEP_SENDS, SendPace
from tgdrive.transfers import bandwidth
from tgdrive.transfers.bandwidth import payload_timeout


class Account:
    def __init__(self, name: str, failures: tuple[Exception, ...] = ()) -> None:
        self.name = name
        self.failures = list(failures)
        self.starts = 0
        self.is_connected = False

    async def start(self) -> None:
        self.starts += 1
        if self.failures:
            raise self.failures.pop(0)
        self.is_connected = True

    async def stop(self) -> None:
        self.is_connected = False


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(client_pool, "REPAIR_FIRST_SECONDS", 0.01)


async def test_account_that_failed_to_start_connects_later_without_a_refresh(quick):
    late = Account("late", (OSError("network"), OSError("network")))
    pool = ClientPool([Account("one"), late], allow_partial_start=True)
    await pool.start()
    try:
        assert pool._repair_task is not None
        await wait_until(lambda: late.is_connected)
        assert late.starts == 3
        async with pool.lease(client_name="late") as leased:
            assert leased is late
        await asyncio.wait_for(pool._repair_task, 1)  # No idle timer remains.
        assert pool._slots[1].repair_delay == 0
    finally:
        await pool.stop()


async def test_account_that_may_not_sign_in_yet_names_the_wait(monkeypatch):
    clock = 1000.0
    monkeypatch.setattr(client_pool.time, "time", lambda: clock)
    limited = Account("limited", (FloodWaitError(request=None, capture=22 * 60 - 1),))
    pool = ClientPool([Account("one"), limited], allow_partial_start=True)
    await pool.start()
    try:
        for minutes in ("22 minutes", "2 minutes"):
            [_, status] = await pool.status()
            assert not status.healthy and minutes in (status.error or "")
            assert status.error_code == "TELEGRAM_RECONNECTING"
            clock += 20 * 60
    finally:
        await pool.stop()


async def test_repair_backs_off_and_respects_a_sign_in_flood_wait(monkeypatch):
    waits: list[int] = []
    clock = 1000.0
    monkeypatch.setattr(client_pool.time, "time", lambda: clock)

    failing = Account("late", tuple(OSError("network") for _ in range(20)))
    limited = Account("limited", (FloodWaitError(request=None, capture=900),))
    pool = ClientPool([Account("one"), failing, limited], allow_partial_start=True)
    await pool.start()
    assert pool._repair_task is not None
    pool._repair_task.cancel()
    await asyncio.gather(pool._repair_task, return_exceptions=True)
    try:
        attempts: list[float] = []
        retry = pool.retry_failed

        async def record(only: Any = None) -> None:
            attempts.append(clock - 1000)
            waits.append(only.index)
            await retry(only)

        monkeypatch.setattr(pool, "retry_failed", record)

        class Wait:
            """Move the clock instead of sleeping until the next repair."""

            def set(self) -> None: ...

            def clear(self) -> None: ...

            async def wait(self) -> None:
                nonlocal clock
                due = [
                    slot.repair_at for slot in pool._slots if pool._needs_repair(slot)
                ]
                clock = max(clock, min(due))
                if clock > 1000 + 6 * 3600:
                    pool._state = PoolState.STOPPING

        pool._repair_changed = Wait()  # type: ignore[assignment]
        pool._repair_task = asyncio.create_task(pool._repair())
        await asyncio.wait_for(pool._repair_task, 2)
        times = [at for at, index in zip(attempts, waits, strict=True) if index == 1]
        gaps = [later - at for at, later in itertools.pairwise(times)]
        assert times[0] == 60
        assert gaps[:7] == [120, 240, 480, 960, 1920, 3600, 3600]
        retried = [at for at, index in zip(attempts, waits, strict=True) if index == 2]
        assert len(retried) == 1 and retried[0] > 900
        assert limited.is_connected
    finally:
        pool._state = PoolState.RUNNING
        await pool.stop()


async def test_channel_access_is_checked_again_until_it_returns(quick):
    lost, other = Account("lost"), Account("other")
    pool = ClientPool([lost, other])
    answers: list[Any] = [OSError("network"), ("CHANNEL_RIGHTS", "missing"), None]

    async def probe(client):
        assert client is lost
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    pool.channel_probe = probe
    await pool.start()
    try:
        assert pool._repair_task is None
        await pool.mark_unhealthy(lost, channel_access_error("bot", client_name="lost"))
        assert not (await pool.status())[0].healthy
        await wait_until(lambda: pool._slots[0].healthy)
        assert not answers and (await pool.status())[0].error is None
    finally:
        await pool.stop()


async def test_stop_ends_a_repair_that_is_connecting(quick):
    connecting = asyncio.Event()

    class Stuck(Account):
        async def start(self) -> None:
            self.starts += 1
            if self.starts == 1:
                raise OSError("network")
            connecting.set()
            await asyncio.Event().wait()

    pool = ClientPool([Account("one"), Stuck("late")], allow_partial_start=True)
    await pool.start()
    await asyncio.wait_for(connecting.wait(), 2)
    await asyncio.wait_for(pool.stop(), 2)
    assert pool._repair_task is None and pool.state is PoolState.STOPPED


def paced(pace: SendPace, sends: int, bots: int) -> float:
    for _ in range(sends):
        pace.sent(bots)
    return pace.interval


def test_pace_starts_at_the_base_and_speeds_up_only_with_several_bots():
    assert SendPace(1.0).interval == 1.0
    assert paced(SendPace(1.0), 500, 1) == 1.0
    assert paced(SendPace(1.0), STEP_SENDS - 1, 3) == 1.0
    assert paced(SendPace(1.0), STEP_SENDS, 3) == 0.8
    assert paced(SendPace(1.0), 500, 2) == 0.5
    assert paced(SendPace(1.0), 500, 50) == 0.25
    assert paced(SendPace(0.0), 500, 50) == 0.0


def test_flood_wait_slows_down_firmly_and_is_remembered():
    now = 0.0
    pace = SendPace(1.0, clock=lambda: now)
    assert paced(pace, 500, 4) == 0.25
    pace.flooded()
    assert pace.interval == 1.0
    assert paced(pace, 500, 4) == 0.375  # Not back to the pace that was refused.
    now = MEMORY_SECONDS + 1
    assert paced(pace, 500, 4) == 0.25
    for _ in range(9):
        pace.flooded()
    assert pace.interval == 4.0


async def test_pool_slows_down_once_for_one_reported_wait():
    pool = ClientPool([Account("one"), Account("two")], media_send_interval=1.0)
    await pool.start()
    try:
        deadline = time.time() + 30
        await pool.defer_channel(deadline)
        await pool.defer_channel(deadline + 0.01)  # The upload reports it as well.
        assert pool._pace.interval == 2.0
        assert pool._channel_cooldown_until == deadline + 0.01
    finally:
        await pool.stop()


async def test_waiting_upload_gets_a_turn_beside_endless_read_ahead(monkeypatch):
    monkeypatch.setattr(origin_admission, "UPLOAD_AGE_SECONDS", 0.02)
    pool = ClientPool([Account("one")])
    await pool.start()
    uploaded = asyncio.Event()

    async def read_ahead():
        while not uploaded.is_set():
            async with pool.lease(download=True, priority="ahead"):
                await asyncio.sleep(0.001)

    async def upload():
        async with pool.lease(media=True, priority="preload"):
            uploaded.set()

    readers = [asyncio.create_task(read_ahead()) for _ in range(12)]
    await asyncio.sleep(0.005)
    try:
        await asyncio.wait_for(upload(), 2)
    finally:
        uploaded.set()
        await asyncio.gather(*readers)
        await pool.stop()


async def test_waiting_upload_takes_its_turn_without_being_woken(monkeypatch):
    monkeypatch.setattr(origin_admission, "UPLOAD_AGE_SECONDS", 0.05)
    pool = ClientPool([Account("one")])
    await pool.start()
    # This reader steps aside for the upload and never wakes it.
    pool._origin.enqueue(
        ticket=object(),
        kind="bot",
        name=None,
        priority="ahead",
        download=True,
        request_id=None,
        fair_group=None,
    )
    try:
        async with asyncio.timeout(2):
            started = time.monotonic()
            async with pool.lease(media=True, priority="preload"):
                assert time.monotonic() - started >= 0.05
    finally:
        await pool.stop()


async def test_preview_time_limit_starts_once_an_account_is_free():
    pool = ClientPool([Account("one")], media_send_interval=0.08)
    await pool.start()
    released = asyncio.Event()

    async def busy():
        async with pool.lease(media=True):
            await released.wait()

    holder = asyncio.create_task(busy())
    await asyncio.sleep(0)
    asyncio.get_running_loop().call_later(0.1, released.set)
    try:
        async with payload_timeout(0.05), pool.lease(media=True):
            await pool.pace_send(1)
            await pool.pace_send(1)
        with pytest.raises(TimeoutError):
            async with payload_timeout(0.02), pool.lease(media=True):
                await asyncio.sleep(1)  # The upload itself stays bounded.
    finally:
        await holder
        await pool.stop()


async def test_preview_stops_waiting_for_an_account_after_its_patience(monkeypatch):
    monkeypatch.setattr(bandwidth, "ADMISSION_PATIENCE_SECONDS", 0.03)
    pool = ClientPool([Account("one")])
    await pool.start()
    try:
        async with pool.lease(media=True):
            async with asyncio.timeout(2):
                with pytest.raises(TimeoutError):
                    async with payload_timeout(60), pool.lease(media=True):
                        pytest.fail("the account is busy")
    finally:
        await pool.stop()


async def test_preview_gives_up_at_once_on_a_long_announced_pause():
    pool = ClientPool([Account("one")])
    await pool.start()
    await pool.defer_channel(time.time() + 3600)
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            async with payload_timeout(60), pool.lease(media=True):
                pytest.fail("Telegram paused the channel")
        with pytest.raises(TimeoutError):
            async with payload_timeout(60):
                await pool.pace_send(1)
        assert time.monotonic() - started < 5
    finally:
        await pool.stop()


async def test_preview_waits_for_a_busy_account_beside_a_paused_one():
    pool = ClientPool([Account("paused"), Account("busy")])
    await pool.start()
    await pool.defer_client("paused", time.time() + 3600)
    released = asyncio.Event()

    async def busy():
        async with pool.lease(client_name="busy", media=True):
            await released.wait()

    holder = asyncio.create_task(busy())
    await asyncio.sleep(0)
    asyncio.get_running_loop().call_later(0.05, released.set)
    try:
        async with payload_timeout(1), pool.lease(media=True) as leased:
            assert getattr(leased, "name", None) == "busy"
    finally:
        released.set()
        await holder
        await pool.stop()


async def test_parallel_floods_count_once_and_capacity_returns_quickly():
    scheduler = MediaScheduler(limit=8, rate=48)
    for _ in range(4):
        await scheduler.flood(0.01)
    assert scheduler.floods == 4
    assert (scheduler.effective_limit, scheduler.effective_rate) == (4, 24)
    await asyncio.sleep(0.02)
    await scheduler.flood(0.01)
    assert (scheduler.effective_limit, scheduler.effective_rate) == (2, 12)
    scheduler.rate = 100_000.0
    scheduler._next_request = 0
    for _ in range(4 * 32):
        scheduler._next_request = 0
        async with scheduler.request():
            pass
    assert scheduler.effective_limit == 8

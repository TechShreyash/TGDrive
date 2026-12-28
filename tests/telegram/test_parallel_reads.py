"""Both halves of a block are requested together on a connection that allows it."""

import asyncio
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from telethon.errors import FileReferenceExpiredError, FloodWaitError

from tests.media.test_telegram_cache import (
    MIB,
    Native,
    message,
    read,
    transport,
    wait_for,
)
from tgdrive.telegram import clients

HALF = MIB // 2


class ParallelNative(Native):
    supports_parallel_reads = True


def fixture(size, *, gate=None):
    payload = bytes(index % 251 for index in range(size))
    native = ParallelNative({1: payload}, gate)
    return payload, native, transport(native), message(1, size)


async def test_halves_are_in_flight_together_and_joined_in_order():
    gate = asyncio.Event()
    payload, native, client, source = fixture(MIB, gate=gate)
    reading = asyncio.create_task(read(client, source))
    await wait_for(lambda: native.active == 2)
    assert set(native.requests) == {(1, 0), (1, HALF)}
    gate.set()
    assert await reading == payload
    assert sum(native.requests.values()) == 2 and native.active == 0


@pytest.mark.parametrize("extra, requests", [(1, 2), (0, 1), (-1, 1)])
async def test_short_blocks_only_request_bytes_that_exist(extra, requests):
    payload, native, client, source = fixture(HALF + extra)
    assert await read(client, source) == payload
    assert sum(native.requests.values()) == requests


async def test_a_slow_link_reads_the_halves_in_turn():
    payload, native, client, source = fixture(MIB)
    client._download_part_timeout = client._download_timeout_floor + 1
    assert await read(client, source) == payload
    assert native.peak == 1


async def test_a_failed_half_stops_the_other_and_keeps_the_error():
    payload, native, client, source = fixture(MIB)
    client._defer_read = AsyncMock()
    original = native.iter_download
    never = asyncio.Event()

    def iter_download(target, *, offset, request_size, limit):
        iterator = original(
            target, offset=offset, request_size=request_size, limit=limit
        )

        async def fail():
            if offset:
                raise FloodWaitError(request=None, capture=3)
            await never.wait()

        iterator.__class__ = type("Failing", (type(iterator),), {})
        cast(Any, type(iterator)).__anext__ = lambda _self: fail()
        return iterator

    native.iter_download = iter_download
    async with asyncio.timeout(2):
        with pytest.raises(FloodWaitError):
            await read(client, source)
    assert native.active == 0 and all(item.closed for item in native.iterators)
    client._defer_read.assert_awaited_once()
    assert payload


async def test_both_halves_share_one_reference_refresh():
    payload, native, client, source = fixture(MIB)
    fresh = message(1, MIB)
    client.get_messages = AsyncMock(return_value=fresh)
    original = native.iter_download
    stale = 0

    def iter_download(target, *, offset, request_size, limit):
        nonlocal stale
        iterator = original(
            target, offset=offset, request_size=request_size, limit=limit
        )
        if target is source:
            stale += 1

            async def expired(_self):
                await asyncio.sleep(0)
                raise FileReferenceExpiredError(request=None)

            iterator.__class__ = type("Stale", (type(iterator),), {})
            cast(Any, type(iterator)).__anext__ = expired
        return iterator

    native.iter_download = iter_download
    assert await read(client, source) == payload
    assert stale == 2 and native.active == 0
    client.get_messages.assert_awaited_once()


class SlowPart:
    def __init__(self, seconds):
        self.seconds = seconds

    async def __anext__(self):
        await asyncio.sleep(self.seconds)
        return b"part"


async def test_a_part_may_wait_while_the_account_still_delivers(monkeypatch):
    """Telegram answers the parts of one account in turn, and sometimes slowly."""
    _, _, client, _ = fixture(MIB)
    monkeypatch.setattr(client, "_download_timeout_floor", 0.1)
    monkeypatch.setattr(client, "_download_reassignment_interval", 0.02)
    client._download_part_timeout = 0.0
    last = asyncio.create_task(client._next_download_part(SlowPart(0.35)))
    for _ in range(5):
        client._download_part_timeout = 0.0
        await client._next_download_part(SlowPart(0.06))
    assert await last == b"part"


async def test_a_silent_account_fails_after_the_normal_wait(monkeypatch):
    _, _, client, _ = fixture(MIB)
    monkeypatch.setattr(client, "_download_timeout_floor", 0.1)
    monkeypatch.setattr(client, "_download_reassignment_interval", 0.02)
    await client._next_download_part(SlowPart(0))
    client._download_part_timeout = 0.0
    started = asyncio.get_running_loop().time()
    with pytest.raises(TimeoutError):
        await client._next_download_part(SlowPart(5))
    assert asyncio.get_running_loop().time() - started < 1


async def test_one_part_never_waits_without_end(monkeypatch):
    _, _, client, _ = fixture(MIB)
    monkeypatch.setattr(client, "_download_timeout_floor", 0.1)
    monkeypatch.setattr(client, "_download_reassignment_interval", 0.02)
    monkeypatch.setattr(clients, "_DOWNLOAD_PART_SECONDS", 0.3)
    stuck = asyncio.create_task(client._next_download_part(SlowPart(5)))
    while not stuck.done():
        client._download_part_timeout = 0.0
        await client._next_download_part(SlowPart(0.05))
    with pytest.raises(TimeoutError):
        await stuck

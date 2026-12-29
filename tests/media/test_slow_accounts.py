"""One or two slow accounts must not hold back a file that several accounts read.

Each account has one synthetic connection that sends its parts one after the other,
about 10 times faster than Telegram. All waits of the product are shortened alike.
"""

import asyncio
import time
from contextlib import AsyncExitStack
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.media.test_pooled_media import account
from tests.media.test_streaming import make_request
from tests.media.test_telegram_cache import MIB, Iterator, Native
from tgdrive.media.media_reader import media_cache_for, stream_pooled_media
from tgdrive.media.port import StoredDocument
from tgdrive.telegram import client_pool
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.telegram.clients import Client
from tgdrive.web.media_streaming import stream_telegram_file

FAST, SLOW, SILENT = 0.004, 0.6, 60.0
PAYLOAD = b"".join(bytes([index]) * MIB for index in range(30))


class Part(Iterator):
    def __init__(self, owner, *args):
        super().__init__(owner, *args)
        self._sender = owner

    async def __anext__(self):
        line = self.owner
        line.asked += 1
        async with line.sending:
            sent, now = 0.0, time.monotonic()
            while sent < 1:
                await asyncio.sleep(0.002)
                before, now = now, time.monotonic()
                sent += (now - before) / line.seconds
        return await super().__anext__()


class Connection(Native):
    supports_parallel_reads = True
    seconds = FAST
    asked = renewals = 0

    def __init__(self, *args):
        super().__init__(*args)
        self.sending = asyncio.Lock()

    def iter_download(self, target, *, offset, request_size, limit):
        return Part(self, 1, offset, limit)

    def renew_connection(self, sender):
        assert sender is self
        if self.renewals:
            return False
        self.renewals = 1
        self.seconds = FAST
        return True


@pytest.fixture(autouse=True)
def shorter_waits(monkeypatch):
    monkeypatch.setattr(client_pool, "STUCK_SECONDS", 0.05)
    monkeypatch.setattr(Client, "_download_reassignment_interval", 0.01)


async def download(*seconds: float, quiet=True) -> tuple[list[Any], float]:
    """Read one cold file and return the connections and the time it took."""
    bots = [
        account(f"bot-{index}", PAYLOAD, native_type=Connection)
        for index in range(len(seconds))
    ]
    for bot, value in zip(bots, seconds, strict=True):
        cast(Any, bot.native).seconds = value
        if not quiet:
            bot.download_part_samples = {None: (time.monotonic(), 0.02)}
    pool = ClientPool(bots, media_per_bot=3)
    await pool.start()
    started = time.monotonic()
    try:
        response: Any = await stream_telegram_file(
            pool=pool,
            channel_id=-100123,
            message_id=77,
            file_name="file.bin",
            expected_size=len(PAYLOAD),
            request=make_request(),
            download=True,
        )
        async with asyncio.timeout(20):
            body = b"".join([part async for part in response.body_iterator])
        assert body == PAYLOAD
        assert all(row.active_leases == 0 for row in await pool.status())
        assert media_cache_for(pool).activity_snapshot()["scratch"]["bytes"] == 0
    finally:
        await pool.stop()
    return [bot.native for bot in bots], time.monotonic() - started


def repeated(lines) -> int:
    """Half blocks that were asked for more than once."""
    return sum(line.asked for line in lines) - 2 * len(PAYLOAD) // MIB


@pytest.mark.parametrize("quiet", [False, True], ids=["in use", "after a pause"])
async def test_silent_and_slow_accounts_do_not_hold_back_a_file(quiet):
    # The file has more blocks than places, so the fast accounts are always busy.
    speeds = SILENT, SILENT, SLOW, FAST, FAST, FAST, FAST
    lines, seconds = await download(*speeds, quiet=quiet)
    assert seconds < 2  # Without help, the silent account costs 5 seconds.
    assert not any(line.renewals for line in lines[3:])
    assert repeated(lines) <= 12


async def test_speeds_are_compared_for_the_data_center_of_the_file(monkeypatch):
    monkeypatch.setattr(client_pool, "STUCK_SECONDS", 0.5)
    slow, fast = bots = [account(f"bot-{index}", b"") for index in range(2)]
    pool = ClientPool(bots)
    await pool.start()
    found = await cast(Any, slow).get_messages()  # The file is in data center 2.
    now = time.monotonic()
    try:
        fast.download_part_samples = {5: (now, 0.1)}
        assert not pool.has_fast_download_alternative(found, slow, 1.0)
        assert not pool.others_deliver(slow, 2, 1.0)
        # A later read from another data center must not hide what is known here.
        fast.download_part_samples = {2: (now, 0.1), 5: (now + 0.01, 0.9)}
        assert pool.has_fast_download_alternative(found, slow, 1.0)
        assert pool.others_deliver(slow, 2, 1.0)
        cast(Any, fast.native).reads_directly = lambda dc_id: False
        assert not pool.has_fast_download_alternative(found, slow, 1.0)
    finally:
        await pool.stop()


async def test_a_block_does_not_return_to_an_account_that_was_too_slow():
    bots = [account(f"bot-{index}", b"") for index in range(3)]
    slow, busy, other = bots
    pool = ClientPool(bots, media_per_bot=1)
    await pool.start()
    turn = pool.lease(download=True, previous_download_clients=[slow])
    try:
        async with pool.lease(download=True, client_name=other.name):
            async with pool.lease(download=True, client_name=busy.name):
                waiting = asyncio.create_task(turn.__aenter__())
                await asyncio.sleep(0.01)
                assert not waiting.done()  # Although the slow account is free.
            assert await waiting is busy
            await turn.__aexit__(None, None, None)
        # Every account that can read was tried: the first one gets another turn.
        await pool.defer_client(other.name, time.time() + 60)
        async with pool.lease(
            download=True, previous_download_clients=[slow, busy]
        ) as selected:
            assert selected is slow
    finally:
        await pool.stop()


@pytest.mark.parametrize(
    "own, others, outpaced",
    [
        (0.3, [], False),  # The only account of a drive.
        (0.3, [0.1], True),
        (0.15, [0.1, 0.1, 0.1], False),  # Not much slower.
        (0.3, [0.1, 0.1, 0.4, 0.4, 0.4, 0.4], True),  # Most lose packets.
        (0.3, [0.1, 0.4, 0.4, 0.4, 0.4], False),  # One may be an exception.
        (3.0, [0.4, 0.4, 0.4], False),  # A slow line.
    ],
)
async def test_a_connection_is_compared_with_good_ones(own, others, outpaced):
    bots = [account(f"bot-{index}", b"") for index in range(len(others) + 1)]
    pool = ClientPool(bots)
    for bot, seconds in zip(bots[1:], others, strict=True):
        pool.is_outpaced(bot, 5, seconds)
    assert pool.is_outpaced(bots[0], 5, own) is outpaced
    assert not pool.is_outpaced(bots[0], 1, own)  # Nobody else reads from there.


async def test_a_slow_account_reads_one_block_at_a_time():
    slow, *others = bots = [account(f"bot-{index}", b"") for index in range(3)]
    pool = ClientPool(bots, media_per_bot=3)
    await pool.start()

    def measured(client, seconds):
        client.download_part_samples = {None: (time.monotonic(), seconds)}

    async def selected(count):
        async with AsyncExitStack() as stack:
            return [
                await stack.enter_async_context(pool.lease(download=True))
                for _ in range(count)
            ]

    try:
        measured(slow, 4.0)
        for other in others:
            measured(other, 0.2)
        assert (await selected(7)).count(slow) == 1
        for other in others:
            measured(other, 2.0)  # A slow line slows down everybody.
        assert (await selected(9)).count(slow) == 3
    finally:
        await pool.stop()


async def test_a_lookup_on_a_stuck_connection_moves_to_another_account():
    """Each account asks once for the message of a file before it reads."""
    slow, fast = bots = [account(name, PAYLOAD[:MIB]) for name in ("slow", "fast")]
    renewed = []
    slow.native.renew_connection = lambda sender: renewed.append(sender) or True
    for bot in bots:
        found: Any = await cast(Any, bot).get_messages()
        answered = bot is fast

        async def look_up(_channel, *, ids, found=found, answered=answered):
            if not answered:
                await asyncio.Event().wait()
            return found.native

        cast(Any, bot.native).get_messages = look_up
        cast(Any, bot).get_messages = Client.get_messages.__get__(bot)
        bot.download_part_samples = {
            None: (time.monotonic(), 0.001 if answered else 0.0001)
        }
    pool = ClientPool(bots)
    await pool.start()
    try:
        stored = StoredDocument(-1000000000123, 77, 1, MIB)
        blocks = stream_pooled_media(
            pool,
            None,
            stored,
            channel=stored.chat_id,
            limit=1,
            offset=0,
            transfer="download",
        )
        async with asyncio.timeout(2):
            assert [block async for block in blocks] == [PAYLOAD[:MIB]]
        assert renewed and fast.native.requests and not slow.native.requests
    finally:
        await pool.stop()


@pytest.mark.parametrize("accounts", [1, 4])
async def test_a_slow_line_keeps_its_connections_and_reads_nothing_twice(accounts):
    lines, _seconds = await download(*[0.04] * accounts)
    assert not any(line.renewals for line in lines)
    assert repeated(lines) == 0


@pytest.mark.parametrize(
    "others, stuck",
    [
        ([], False),  # The only account of a drive.
        ([(0.1, 0.2, 3)], True),  # Another one delivers, and it may be full.
        ([(0.1, 0.2, 3), (0.1, 5.0, 3)], True),
        ([(0.1, 0.2, 3), (0.1, 5.0, 3), (9.0, 0.2, 3)], False),  # Most are slow.
        ([(1.9, 0.2, 3), (1.8, 0.2, 3)], False),  # All fell silent together.
        ([(0.1, 5.0, 3), (0.1, 5.0, 3)], False),  # A slow line.
        ([(0.1, 0.2, 3), (50.0, 0.2, 0), (50.0, 0.2, 0)], True),  # Idle ones.
    ],
)
async def test_a_connection_is_stuck_only_while_most_others_deliver(
    monkeypatch, others, stuck
):
    monkeypatch.setattr(client_pool, "STUCK_SECONDS", 0.5)
    bots = [account(f"bot-{index}", b"") for index in range(len(others) + 1)]
    pool = ClientPool(bots, media_per_bot=3)
    now = time.monotonic()
    for slot, (age, seconds, active) in zip(pool._slots[1:], others, strict=True):
        cast(Any, slot.client).download_part_samples = {None: (now - age, seconds)}
        slot.download_active = active
    assert pool.others_deliver(bots[0], 5, 2.0) is stuck
    assert not pool.others_deliver(bots[0], 5, 0.4)


async def test_each_connection_of_an_account_is_judged_alone():
    """An account has one connection for each data center that it reads from."""
    bot = cast(Any, account("bot", b""))
    home, foreign = Native({}), Native({})
    asked = []
    pool = SimpleNamespace(
        others_deliver=lambda _client, _place, silent: asked.append(silent),
        is_outpaced=lambda *_args: False,
    )
    bot._identity_pool = pool
    now = time.monotonic()
    bot._measure_pace(now - 1, now, home)
    bot._is_overtaken(now - 5, home)
    bot._is_overtaken(now - 5, foreign)
    assert asked[0] < 1 and asked[1] >= 5

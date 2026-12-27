"""One bot's access problem never stops the others; an unsafe channel always does."""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from telethon.errors import AuthKeyUnregisteredError, ChannelPrivateError

from tgdrive.telegram import channel_check
from tgdrive.telegram.channel_check import check_storage_channel
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.telegram.stored_messages import StoredMessageCheck

CHANNEL = -1001234567890
RIGHTS = ("CHANNEL_RIGHTS", "Restore Delete Messages permission.")
AUTO_DELETE = ("CHANNEL_AUTO_DELETE", "Turn auto-delete off.")
HANG = "hang"


class Bot:
    is_connected = True

    def __init__(self, name: str, outcome: Any = None) -> None:
        self.name, self.outcome = name, outcome
        self.checks = 0

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def storage_channel_problem(self, channel: int, *, require_pin: bool):
        assert channel == CHANNEL and not require_pin
        self.checks += 1
        if self.outcome == HANG:
            await asyncio.Event().wait()
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


async def pool_of(*outcomes: Any) -> tuple[ClientPool, list[Bot]]:
    bots = [Bot(f"storage-bot-{index}", item) for index, item in enumerate(outcomes)]
    pool = ClientPool(bots)
    await pool.start()
    return pool, bots


async def healthy(pool: ClientPool) -> list[bool]:
    return [row.healthy for row in await pool.status()]


@pytest.mark.parametrize(
    "outcome, code",
    [
        (RIGHTS, "TELEGRAM_CHANNEL_ACCESS"),
        (ChannelPrivateError(request=None), "TELEGRAM_CHANNEL_ACCESS"),
        (ValueError("Could not find the input entity"), "TELEGRAM_CHANNEL_ACCESS"),
        (AuthKeyUnregisteredError(request=None), "TELEGRAM_CREDENTIALS_REVOKED"),
    ],
    ids=["rights", "removed", "unknown-channel", "revoked"],
)
async def test_a_bot_without_access_is_set_aside_while_others_continue(outcome, code):
    pool, bots = await pool_of(outcome, None)
    try:
        check = await check_storage_channel(pool, CHANNEL)
        assert check.verified and check.problem is None
        assert await healthy(pool) == [False, True]
        row = (await pool.status())[0]
        assert row.error_code == code and row.error  # Shown on Connections.
        async with pool.lease(media=True) as leased:
            assert leased is bots[1]
    finally:
        await pool.stop()


@pytest.mark.parametrize(
    "outcomes, problem",
    [
        ((RIGHTS, RIGHTS), RIGHTS),
        ((RIGHTS, OSError("network")), RIGHTS),
        ((ChannelPrivateError(request=None), OSError("network")), None),
        ((None, AUTO_DELETE), AUTO_DELETE),
        ((AUTO_DELETE, None, RIGHTS), AUTO_DELETE),
    ],
)
async def test_writes_stop_without_a_working_bot_or_with_an_unsafe_channel(
    outcomes, problem
):
    pool, _bots = await pool_of(*outcomes)
    try:
        check = await check_storage_channel(pool, CHANNEL)
        assert check.attempted and check.problem == problem
        assert problem is not None or not check.verified
        # Reads keep working: nothing proves that another bot can take over.
        assert all(await healthy(pool))
    finally:
        await pool.stop()


async def test_bots_are_asked_together_and_a_silent_one_is_not_waited_for(monkeypatch):
    monkeypatch.setattr(channel_check, "CHECK_GRACE_SECONDS", 0.01)
    pool, bots = await pool_of(HANG, None, HANG)
    try:
        async with asyncio.timeout(2):
            check = await check_storage_channel(pool, CHANNEL)
        assert check.verified and [bot.checks for bot in bots] == [1, 1, 1]
        assert all(await healthy(pool))  # Silence is not a lost permission.
        assert all(row.active_leases == 0 for row in await pool.status())
    finally:
        await pool.stop()


async def test_check_is_bounded_when_no_bot_answers(monkeypatch):
    monkeypatch.setattr(channel_check, "CHECK_SECONDS", 0.02)
    pool, _bots = await pool_of(HANG, HANG)
    try:
        async with asyncio.timeout(2):
            check = await check_storage_channel(pool, CHANNEL)
        assert check.attempted and not check.verified and check.problem is None
    finally:
        await pool.stop()


class Channel:
    def __init__(self, missing=()):
        self.missing, self.requests = set(missing), []

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def get_messages(self, channel, *, message_ids):
        assert channel == CHANNEL
        self.requests.append(message_ids)
        return [
            None if identity in self.missing else SimpleNamespace(id=identity)
            for identity in message_ids
        ]


def catalog(rows, deleted=()):
    rows = [{"_id": index, **row} for index, row in enumerate(rows)]

    def aggregate(pipeline):
        assert "$sample" in pipeline[0]
        return iter(rows)

    def distinct(key, query):
        assert key == "_id"
        return [item for item in query["_id"]["$in"] if item not in deleted]

    return SimpleNamespace(
        db=SimpleNamespace(
            nodes=SimpleNamespace(aggregate=aggregate, distinct=distinct)
        )
    )


async def test_daily_sample_reports_files_whose_messages_were_deleted(monkeypatch):
    rows = [
        {"kind": "folder"},
        {"kind": "file", "message_id": 1},
        {
            "kind": "file",
            "message_id": 2,
            "parts": [{"message_id": 2}, {"message_id": 3}],
        },
        *({"kind": "file", "message_id": 10 + index} for index in range(200)),
    ]
    client = Channel(missing=[3])
    pool = ClientPool([client])
    await pool.start()
    check = StoredMessageCheck()
    try:
        notice = await check.run(pool, catalog(rows), CHANNEL)
        assert notice is not None and notice.startswith("1 of 99 checked files")
        assert len(client.requests[0]) == 100
        assert await check.run(pool, catalog(rows), CHANNEL) == notice
        assert len(client.requests) == 1  # Once a day.
        check._next = 0
        broken = SimpleNamespace(db=None)
        assert await check.run(pool, broken, CHANNEL) == notice
        # The affected file was deleted while its messages were looked up.
        check._next = 0
        assert await check.run(pool, catalog(rows, deleted=[2]), CHANNEL) is None
        check._next = 0
        assert await check.run(pool, catalog(rows), CHANNEL) == notice
        check._next = 0
        client.missing.clear()
        assert await check.run(pool, catalog(rows), CHANNEL) is None
    finally:
        await pool.stop()

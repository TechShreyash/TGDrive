"""Test messages stay bounded, are measured fairly, and are always removed."""

from __future__ import annotations

import asyncio
import time

import pytest
from telethon.errors import FloodWaitError

from tests.support.speedcheck_fakes import MIB, FakeAccount, FakeTelegram
from tgdrive.speedcheck import telegram_parts
from tgdrive.speedcheck.cleanup_record import MAX_ATTEMPTS, CleanupRecord
from tgdrive.speedcheck.telegram_parts import (
    CAPTION,
    MAX_ACCOUNTS,
    PART_BYTES,
    TelegramCheck,
    Transfer,
    plan,
    remove_messages,
)
from tgdrive.telegram.client_pool import ClientPool

CHANNEL = -100123


async def running(*bots, premium=()):
    pool = ClientPool(list(bots), list(premium))
    await pool.start()
    return pool


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "speedcheck"
    path.mkdir()
    return path


@pytest.fixture
def record(tmp_path):
    record = CleanupRecord(tmp_path)
    record.begin(CHANNEL)
    return record


def check(pool, record, folder, *, largest=2 * MIB, **options):
    return TelegramCheck(pool, CHANNEL, record, folder, largest=largest, **options)


async def test_both_directions_are_measured_alone_and_together(record, folder):
    telegram = FakeTelegram()
    pool = await running(
        FakeAccount("first-secret-name", telegram),
        FakeAccount("second", telegram),
        premium=[FakeAccount("third", telegram)],
    )
    speed = check(pool, record, folder)
    [upload] = await speed.upload()
    [download, first] = await speed.download()
    for stage in (upload, download):
        one, every = stage["speeds"]
        assert (one["label"], one["accounts"]) == ("One account", 1)
        assert (every["label"], every["accounts"]) == ("All 3 accounts", 3)
        assert one["value"] > 0 and every["value"] > 0
        assert stage["value"] == max(one["value"], every["value"])
        assert every["result"].endswith(" Mbps")
        assert [row["label"] for row in stage["accounts"]] == [
            "Account 1 (bot)",
            "Account 2 (bot)",
            "Account 3 (Premium)",
        ]
        assert all(row["value"] > 0 and not row["problem"] for row in stage["accounts"])
        assert not stage["detail"]
        assert "secret" not in str(stage)
    assert first["id"] == "telegram_first_block" and first["value"] > 0
    # Only one file becomes a message, marked for people to recognize.
    assert telegram.uploaded == 2 * MIB and telegram.unpublished == 3 * 2 * MIB
    assert telegram.captions == {CAPTION}
    assert len(telegram.messages) == 1
    assert await remove_messages(pool, record, folder)
    assert not telegram.messages
    await pool.stop()


async def test_one_account_sends_one_file(record, folder):
    telegram = FakeTelegram()
    pool = await running(FakeAccount("only", telegram))
    speed = check(pool, record, folder)
    [upload] = await speed.upload()
    assert telegram.uploaded == 2 * MIB and not telegram.unpublished
    assert [speed["label"] for speed in upload["speeds"]] == ["One account"]
    assert upload["detail"] == "Add a second bot to see whether it gets faster."
    assert upload["readings"]["accounts_connected"] == 1
    await pool.stop()


@pytest.mark.parametrize("largest", [2 * MIB, 8 * MIB])
@pytest.mark.parametrize("accounts", range(1, MAX_ACCOUNTS + 1))
def test_equal_shares_stay_inside_the_documented_traffic(accounts, largest):
    count, size = plan(accounts, largest, None)
    assert count == accounts
    assert MIB <= size <= largest and size % PART_BYTES == 0
    # The first account sends its share twice.
    sent = size if accounts == 1 else (accounts + 1) * size
    assert sent <= 24 * MIB
    if accounts <= 11:
        assert size >= 2 * MIB


@pytest.mark.parametrize("largest", [2 * MIB, 8 * MIB])
async def test_eleven_accounts_all_take_part(record, folder, largest):
    telegram = FakeTelegram()
    pool = await running(*(FakeAccount(f"bot-{n}", telegram) for n in range(11)))
    speed = check(pool, record, folder, largest=largest, available_memory=100 * MIB)
    [upload] = await speed.upload()
    [download, _] = await speed.download()
    for stage in (upload, download):
        assert stage["speeds"][1]["label"] == "All 11 accounts"
        assert len(stage["accounts"]) == 11
        # A large file is divided between four of them.
        assert stage["readings"]["large_file_accounts"] == 4
    assert telegram.uploaded + telegram.unpublished == 24 * MIB
    assert telegram.downloaded == 24 * MIB
    await pool.stop()


@pytest.mark.parametrize(
    ("memory", "expected"),
    [
        (10_000 * MIB, (11, 2 * MIB)),
        (88 * MIB, (11, 2 * MIB)),
        (70 * MIB, (11, 3 * MIB // 2)),
        (44 * MIB, (11, MIB)),
        (24 * MIB, (6, MIB)),
        (0, (1, MIB)),
    ],
)
def test_little_memory_first_means_fewer_bytes(memory, expected):
    assert plan(11, 8 * MIB, memory) == expected


@pytest.mark.parametrize(("memory", "used"), [(None, 6), (12 * MIB, 3), (MIB, 1)])
async def test_little_memory_means_fewer_accounts_at_once(record, folder, memory, used):
    telegram = FakeTelegram()
    pool = await running(*(FakeAccount(f"bot-{n}", telegram) for n in range(6)))
    speed = check(pool, record, folder, available_memory=memory)
    [upload] = await speed.upload()
    assert len(upload["accounts"]) == used
    assert (
        upload["speeds"][-1]["label"]
        == {
            6: "All 6 accounts",
            3: "3 of 6 accounts",
            1: "One account",
        }[used]
    )
    assert (f"enough for {used} of 6 accounts" in upload["detail"]) == (used < 6)
    await pool.stop()


async def test_more_accounts_than_the_limit_are_named(record, folder):
    telegram = FakeTelegram()
    pool = await running(*(FakeAccount(f"bot-{n}", telegram) for n in range(18)))
    [upload] = await check(pool, record, folder).upload()
    assert upload["speeds"][1]["label"] == "16 of 18 accounts"
    assert "at most 16 accounts" in upload["detail"]
    assert telegram.uploaded + telegram.unpublished <= 24 * MIB
    await pool.stop()


async def test_another_account_sends_the_message_if_the_first_one_fails(record, folder):
    telegram = FakeTelegram()
    pool = await running(
        FakeAccount("broken", telegram, error=ConnectionError()),
        FakeAccount("second", telegram),
        FakeAccount("third", telegram),
    )
    speed = check(pool, record, folder)
    [upload] = await speed.upload()
    [download, _] = await speed.download()
    assert {account for account, _ in telegram.requests} == {"second"}
    assert [speed["label"] for speed in upload["speeds"]] == ["2 of 3 accounts"]
    assert upload["accounts"][0]["result"] == "No result"
    assert upload["accounts"][0]["problem"] == "the transfer failed"
    # The broken account can still read.
    assert download["speeds"][1]["label"] == "All 3 accounts"
    await pool.stop()


async def test_the_first_answer_leaves_out_the_download_of_the_rest(record, folder):
    telegram = FakeTelegram()
    pool = await running(FakeAccount("bot", telegram, seconds_per_mib=0.1))
    speed = check(pool, record, folder, largest=4 * MIB)
    await speed.upload()
    [_, first] = await speed.download()
    assert 100 <= first["value"] < 300
    assert first["unit"] == "ms"
    await pool.stop()


async def test_a_telegram_wait_is_reported_and_not_waited_out(record, folder):
    telegram = FakeTelegram()
    error = FloodWaitError(request=None, capture=4000)
    pool = await running(
        FakeAccount("ready", telegram),
        FakeAccount("asked-to-wait", telegram, error=error),
    )
    speed = check(pool, record, folder)
    started = time.monotonic()
    [upload] = await speed.upload()
    assert time.monotonic() - started < 5
    assert upload["value"] > 0
    assert upload["readings"]["waits"] == {"Account 2 (bot)": 4000}
    assert "1 of 2 accounts must wait up to 4000 s" in upload["detail"]
    assert upload["readings"]["failed"] == 1
    await pool.stop()


async def test_a_wait_during_an_upload_ends_it_at_once(record, folder):
    """The client itself waits out a limit on file parts, so its error never comes."""
    telegram = FakeTelegram()
    pool = await running(
        FakeAccount("first", telegram, seconds_per_mib=1),
        FakeAccount("second", telegram),
    )
    speed = check(pool, record, folder, largest=8 * MIB)
    started = time.monotonic()
    uploading = asyncio.create_task(speed.upload())
    await asyncio.sleep(0.2)
    await pool.defer_client("first", time.time() + 300)
    [upload] = await uploading
    assert time.monotonic() - started < 3
    assert upload["readings"]["waits"] == {"Account 1 (bot)": 300}
    assert [speed["label"] for speed in upload["speeds"]] == ["One account"]
    # The waiting account gets no second file; the other one sends the message.
    assert {account for account, _ in telegram.requests} == {"second"}
    assert pool._slots[0].active == 0
    await pool.stop()


async def test_a_wait_for_the_channel_stops_every_upload(record, folder):
    telegram = FakeTelegram()
    error = FloodWaitError(request=None, capture=60)
    setattr(error, "tgdrive_channel_flood", True)  # noqa: B010 - like the client
    pool = await running(
        FakeAccount("first", telegram, error=error), FakeAccount("second", telegram)
    )
    speed = check(pool, record, folder)
    [upload] = await speed.upload()
    assert upload["verdict"] == "problem"
    assert "wait of 60 s" in upload["detail"]
    assert not telegram.requests
    await pool.stop()


async def test_a_waiting_account_is_not_used(record, folder):
    telegram = FakeTelegram()
    pool = await running(FakeAccount("cooling", telegram))
    await pool.defer_client("cooling", time.time() + 500)
    stages = await check(pool, record, folder).upload()
    assert [stage["id"] for stage in stages] == ["telegram_upload", "telegram_download"]
    assert stages[0]["verdict"] == "problem"
    assert "The shortest wait is" in stages[0]["detail"]
    assert not telegram.requests
    await pool.stop()


async def test_a_slow_upload_ends_at_the_limit_with_its_partial_speed(
    record, folder, monkeypatch
):
    monkeypatch.setattr(telegram_parts, "ALONE_SECONDS", 0.3)
    telegram = FakeTelegram()
    pool = await running(FakeAccount("slow", telegram, seconds_per_mib=0.2))
    speed = check(pool, record, folder, largest=8 * MIB)
    [upload] = await speed.upload()
    assert upload["value"] > 0
    assert "stopped at the time limit" in upload["detail"]
    [download] = await speed.download()
    assert download["verdict"] == "skipped"
    assert not telegram.messages and not record.messages
    await pool.stop()


async def test_wrong_bytes_from_telegram_are_a_problem(record, folder):
    telegram = FakeTelegram()
    pool = await running(FakeAccount("damaged", telegram, damage=True))
    speed = check(pool, record, folder)
    await speed.upload()
    [download, _] = await speed.download()
    assert download["verdict"] == "problem"
    assert "different bytes" in download["detail"]
    await pool.stop()


async def test_a_lost_answer_is_found_again_and_removed(record, folder, monkeypatch):
    monkeypatch.setattr(telegram_parts, "ALONE_SECONDS", 0.2)
    telegram = FakeTelegram()
    account = FakeAccount("lossy", telegram, lose_answer=True)
    pool = await running(account)
    await check(pool, record, folder).upload()
    assert len(telegram.messages) == 1
    saved = CleanupRecord(record.path.parent)
    assert saved.load()
    assert [row["message_id"] for row in saved.messages] == [None]
    assert await remove_messages(pool, saved, folder)
    assert not telegram.messages
    # The same request found the first message instead of making a second one.
    assert len(telegram.requests) == 1
    await pool.stop()


async def test_messages_that_cannot_be_removed_stay_recorded_then_are_given_up(
    record, folder
):
    telegram = FakeTelegram()
    pool = await running(FakeAccount("bot", telegram))
    await check(pool, record, folder).upload()
    telegram.deletions_fail = True
    assert not await remove_messages(pool, record, folder)
    saved = CleanupRecord(record.path.parent)
    assert saved.load() and saved.attempts == 1
    assert saved.messages == record.messages != []
    for _ in range(MAX_ATTEMPTS - 2):
        assert not await remove_messages(pool, record, folder)
    assert await remove_messages(pool, record, folder)
    await pool.stop()


async def test_a_missing_connection_does_not_use_up_the_tries(record, folder):
    pool = ClientPool([FakeAccount("bot", FakeTelegram())])
    record.sending("bot", 5)
    for _ in range(MAX_ATTEMPTS + 2):
        assert not await remove_messages(pool, record, folder)
    assert record.attempts == 0


@pytest.mark.parametrize(
    ("single", "joint", "limit", "words"),
    [
        (10, 30, None, "Add another bot"),
        (10, 11, None, "do not make it faster"),
        (10, None, None, "Add a second bot"),
        (10, 30, 32, "Your own speed limit of 32 Mbps"),
    ],
)
async def test_advice_follows_the_comparison(
    record, folder, single, joint, limit, words
):
    speed = check(
        ClientPool([FakeAccount("bot", FakeTelegram())]),
        record,
        folder,
        limits={"telegram_upload": limit},
    )
    advice = speed._advice("telegram_upload", max(single, joint or 0), single, joint)
    assert advice is not None and words in advice


def test_together_counts_only_the_time_in_which_all_accounts_work():
    account = telegram_parts.Account("a", "Account 1 (bot)")

    def transfer(*steps):
        return Transfer(account, 2_000_000, started=10, steps=list(steps))

    fast = transfer((10.5, 1_000_000), (11, 2_000_000))
    # Four times slower: after one second it has half a million of its bytes.
    slow = transfer((12, 1_000_000), (14, 2_000_000))
    idle = Transfer(account, 2_000_000)
    assert fast.mbps == 16 and slow.mbps == 4
    assert telegram_parts.together_mbps([fast, slow, idle]) == pytest.approx(20)
    assert telegram_parts.together_mbps([slow]) == 4
    assert telegram_parts.together_mbps([idle]) is None
    # Nobody had everything at the time limit: all bytes until the last ones.
    cut = [transfer((12, 1_000_000)), transfer((11, 1_000_000))]
    assert telegram_parts.together_mbps(cut) == pytest.approx(8)


async def test_record_is_saved_before_telegram_can_publish(record, folder):
    telegram = FakeTelegram()
    account = FakeAccount("bot", telegram)
    pool = await running(account)
    seen = []
    publish = telegram.publish

    def publish_after_checking(account, random_id, content):
        saved = CleanupRecord(record.path.parent)
        saved.load()
        seen.append(random_id in {row["random_id"] for row in saved.messages})
        return publish(account, random_id, content)

    telegram.publish = publish_after_checking
    await check(pool, record, folder).upload()
    assert seen == [True]
    await asyncio.sleep(0)
    await pool.stop()

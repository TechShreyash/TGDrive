"""Test messages stay bounded, are measured fairly, and are always removed."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from telethon.errors import FloodWaitError

from tests.support.speedcheck_fakes import MIB, FakeAccount, FakeTelegram
from tgdrive.speedcheck import telegram_parts
from tgdrive.speedcheck.answers import LARGE_FILE_BYTES
from tgdrive.speedcheck.cleanup_record import MAX_ATTEMPTS, CleanupRecord
from tgdrive.speedcheck.sizes import SOURCE_BYTES, Sizes
from tgdrive.speedcheck.telegram_parts import (
    CAPTION,
    LEAST_MEMORY,
    Account,
    TelegramCheck,
    Transfer,
    remove_messages,
    slow_accounts,
    usual_mbps,
)
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.transfers.multipart_transfer import STANDARD_SPLIT_MIB

CHANNEL = -100123
PART_BYTES = MIB // 2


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


def check(pool, record, folder, *, seconds=30.0, most=16 * MIB, **options):
    sizes = Sizes(MIB, MIB, seconds, most, seconds, most)
    return TelegramCheck(pool, CHANNEL, record, folder, sizes=sizes, **options)


async def measured(speed) -> list[Any]:
    """The reports by their direction: the upload, the download and the first MiB."""
    found = {stage["id"]: stage for stage in await speed.measure()}
    return [
        found.get(f"telegram_{part}") for part in ("upload", "download", "first_block")
    ]


ACCOUNTS = [Account(f"bot-{n}", f"Account {n} (bot)") for n in range(1, 12)]


def moving(speed, *, account=ACCOUNTS[0], seconds=5.0, pauses=()):
    """An account that moves parts at this speed in Mbps, but not in the pauses."""
    transfer = Transfer(account, started=0.0, ended=seconds)
    now, done, part = 0.0, 0, PART_BYTES * 8 / 1e6 / speed
    while (now := now + part) <= seconds:
        for begin, length in pauses:
            if begin < now <= begin + length:
                now = begin + length
        transfer.steps.append((now, done := done + PART_BYTES))
    return transfer


@pytest.mark.parametrize("premium", [False, True])
async def test_every_account_works_alone_and_the_average_is_shown(
    record, folder, premium
):
    telegram = FakeTelegram()
    names = ["first-secret-name", *(f"bot-{n}" for n in range(3))]
    bots = [
        FakeAccount(name, telegram, seconds_per_mib=0.001 * (n + 1))
        for n, name in enumerate(names)
    ]
    extra = [FakeAccount("premium", telegram)] if premium else []
    pool = await running(*bots, premium=extra)
    steps = []
    speed = check(pool, record, folder, tell=steps.append)
    turns = watch_turns(speed)
    upload, download, first = await measured(speed)
    every = 4 + premium
    for stage in (upload, download):
        speeds = [row["value"] for row in stage["accounts"]]
        assert len(speeds) == every
        assert stage["value"] == pytest.approx(sum(speeds) / every, rel=0.01)
        # The slowest one is the first in the list.
        assert speeds == sorted(speeds)
        assert not any(row["problem"] for row in stage["accounts"])
        assert stage["detail"].startswith(f"The average of {every} accounts, each")
        labels = {row["label"] for row in stage["accounts"]}
        assert ("Account 5 (Premium)" in labels) == premium
        assert "secret" not in str(stage)
        assert not {"speeds", "all"} & stage.keys()
    assert first["value"] > 0
    # Never two at once, and in the same order for both directions.
    assert most_at_once([*turns["up"], *turns["down"]]) == 1
    order = [name for name, *_ in turns["up"]]
    assert order == [name for name, *_ in turns["down"]]
    assert len(set(order)) == every
    rounds = [f"Testing account {n} of {every}" for n in range(1, every + 1)]
    assert [step for step in steps if step.startswith("Testing")] == rounds
    assert steps[-2:] == ["Sending like one large file", "Reading like one large file"]
    # Only one file becomes a message, marked for people to recognize.
    assert MIB <= telegram.uploaded <= SOURCE_BYTES
    assert telegram.captions == {CAPTION}
    assert len(telegram.messages) == 1
    assert await remove_messages(pool, record, folder)
    assert not telegram.messages
    await pool.stop()


def watch_turns(speed):
    """When each account began and ended to send and to read."""
    turns = {"up": [], "down": []}
    turn = speed._turn

    async def noted(account, move):
        started = time.perf_counter()
        found = await turn(account, move)
        way = "up" if move == speed._send else "down"
        turns[way].append((account.name, started, time.perf_counter()))
        return found

    speed._turn = noted
    return turns


def most_at_once(turns):
    return max(
        sum(begin <= start < end for _, begin, end in turns) for _, start, _ in turns
    )


@pytest.mark.parametrize(
    ("bots", "per_bot", "split", "used"),
    [
        (4, 1, STANDARD_SPLIT_MIB, 4),
        (11, 1, STANDARD_SPLIT_MIB, 4),
        # The owner's split decides, and each bot may send two parts at once.
        (11, 1, 512, 2),
        (2, 2, STANDARD_SPLIT_MIB, 2),
    ],
)
async def test_one_more_measurement_works_like_a_large_file(
    record, folder, bots, per_bot, split, used
):
    telegram = FakeTelegram()
    pool = ClientPool(
        [FakeAccount(f"bot-{n}", telegram) for n in range(bots)],
        uploads_per_bot=per_bot,
    )
    await pool.start()
    speed = check(pool, record, folder, split_mib=split)
    upload, download, _ = await measured(speed)
    assert (upload["file"]["accounts"], upload["file"]["connected"]) == (used, bots)
    # A download reads its blocks with all accounts.
    assert download["file"]["accounts"] == bots
    assert upload["file"]["value"] > 0 and download["file"]["value"] > 0
    await pool.stop()


def test_a_standstill_counts_once_in_a_large_download(record, folder):
    speed = check(None, record, folder)
    speed._accounts = ACCOUNTS
    flowing = moving(400, seconds=8.0)
    stopped = moving(400, seconds=8.0, pauses=[(3.0, 5.0)])
    flowing.account = stopped.account = None  # All of them share the work.

    def seconds(transfer, **options):
        file = speed._large_file([transfer], **options)
        assert file is not None and file.accounts == 11
        return LARGE_FILE_BYTES * 8 / 1e6 / file.mbps

    assert seconds(flowing, download=True) == pytest.approx(21.5, abs=0.5)
    # Five seconds more, and not five of every eight.
    assert seconds(stopped, download=True) == pytest.approx(26.5, abs=0.5)
    # Telegram asks for pauses in an upload again and again.
    assert seconds(stopped) == pytest.approx(57, abs=2)
    assert speed._large_file([Transfer(None, started=0.0, ended=8.0)]) is None


async def test_thirty_accounts_all_get_their_turn(record, folder):
    telegram = FakeTelegram()
    pool = await running(*(FakeAccount(f"bot-{n}", telegram) for n in range(30)))
    steps = []
    speed = check(pool, record, folder, most=2 * MIB, tell=steps.append)
    upload, download, _ = await measured(speed)
    for stage in (upload, download):
        assert "The average of 30 accounts, each tested alone." in stage["detail"]
        assert len(stage["accounts"]) == 30
        assert all(row["value"] > 0 for row in stage["accounts"])
    assert "Testing account 7 of 30" in steps
    await pool.stop()


async def test_a_single_account_is_measured_once(record, folder):
    telegram = FakeTelegram()
    pool = await running(FakeAccount("only", telegram))
    speed = check(pool, record, folder)
    turns = watch_turns(speed)
    upload, download, first = await measured(speed)
    assert (len(turns["up"]), len(turns["down"])) == (1, 1)
    assert telegram.unpublished <= 17 * MIB and len(telegram.messages) == 1
    for stage in (upload, download):
        assert not stage["detail"] and len(stage["accounts"]) == 1
        assert stage["file"]["value"] > 0
        assert (stage["file"]["accounts"], stage["file"]["connected"]) == (1, 1)
    assert first["value"] > 0
    await pool.stop()


async def test_a_fast_line_ends_each_turn_at_the_data_limit(record, folder):
    telegram = FakeTelegram()
    pool = await running(*(FakeAccount(f"bot-{n}", telegram) for n in range(3)))
    speed = check(pool, record, folder, seconds=30, most=8 * MIB)
    started = time.monotonic()
    upload, download, _ = await measured(speed)
    # Each of the eight measurements could run for 30 seconds.
    assert time.monotonic() - started < 10
    assert upload["value"] > 0 and download["value"] > 0
    # One file and three turns, and what the accounts had on its way at the end.
    assert telegram.unpublished <= 4 * 8 * MIB + 7 * PART_BYTES
    assert 4 * 8 * MIB <= speed.sent_bytes <= speed._sizes.telegram(3) + 7 * PART_BYTES
    assert 4 * 8 * MIB <= speed.received_bytes <= speed._sizes.telegram(3)
    await pool.stop()


async def test_a_slow_line_ends_each_turn_at_the_time(record, folder):
    telegram = FakeTelegram()
    pool = await running(
        *(FakeAccount(f"bot-{n}", telegram, seconds_per_mib=0.05) for n in range(2))
    )
    speed = check(pool, record, folder, seconds=0.6, most=2**40)
    turns = watch_turns(speed)
    upload, download, _ = await measured(speed)
    assert upload["value"] > 0 and download["value"] > 0
    for _, begin, end in (*turns["up"], *turns["down"]):
        assert 0.5 < end - begin < 1.5
    await pool.stop()


async def test_an_account_that_never_answers_ends_too(record, folder, monkeypatch):
    monkeypatch.setattr(telegram_parts, "LATEST_START_SECONDS", 0.2)
    telegram = FakeTelegram()
    silent = FakeAccount("silent", telegram)
    pool = await running(FakeAccount("quick", telegram), silent)

    async def no_answer(*_arguments, **_options):
        await asyncio.Event().wait()

    monkeypatch.setattr(silent, "send_unpublished", no_answer)
    monkeypatch.setattr(silent, "get_messages", no_answer)
    speed = check(pool, record, folder, seconds=0.5, most=4 * MIB)
    upload, download, _ = await asyncio.wait_for(measured(speed), 20)
    for stage in (upload, download):
        assert stage["value"] > 0
        assert stage["accounts"][0]["label"] == "Account 2 (bot)"
        assert stage["accounts"][0]["result"] == "No result"
        assert "The average of 1 of 2 accounts" in stage["detail"]
    await pool.stop()


async def test_accounts_that_come_too_late_are_named(record, folder):
    telegram = FakeTelegram()
    pool = await running(*(FakeAccount(f"b{n}", telegram) for n in range(3)))
    speed = check(pool, record, folder, most=2 * MIB)
    turns = speed._turns

    async def no_time(until):
        sent, received = await turns(until)
        assert await turns(time.monotonic() - 1) == ([], [])
        return sent, received[:1]

    speed._turns = no_time
    upload, download, _ = await measured(speed)
    assert "The average of 3 accounts" in upload["detail"]
    assert "The average of 1 of 3 accounts" in download["detail"]
    late = [row["problem"] for row in download["accounts"]]
    assert late == ["no time was left", "no time was left", ""]
    await pool.stop()


def test_a_short_pause_barely_changes_the_speed():
    steady = moving(55).mbps
    assert steady == pytest.approx(55, rel=0.03)
    for begin in (0.0, 1.0, 1.7, 2.5, 3.9):
        paused = moving(55, pauses=[(begin, 1.0)])
        assert paused.mbps == pytest.approx(steady, rel=0.1), begin


def test_the_start_of_the_connection_is_no_part_of_the_speed():
    assert moving(55, pauses=[(0.0, 0.9)]).mbps == pytest.approx(55, rel=0.03)


def test_a_long_stop_lowers_the_speed():
    half = moving(55, pauses=[(2.0, 3.0)]).mbps
    assert half is not None and half < 25
    # Everything after the first moment was a stop, but something did arrive.
    almost_all = moving(55, pauses=[(0.5, 4.5)]).mbps
    assert almost_all is not None and 0 < almost_all < 6


def test_a_very_slow_account_still_has_a_speed():
    assert moving(1).mbps == pytest.approx(1, rel=0.3)
    assert Transfer(ACCOUNTS[0], started=0.0, ended=5.0).mbps is None


def test_the_parts_of_a_file_are_added():
    accounts = [
        moving(speed, account=account)
        for speed, account in zip((60, 60, 20, 2), ACCOUNTS, strict=False)
    ]
    joint = usual_mbps(accounts, 0.0, 5.0)
    assert joint == pytest.approx(142, rel=0.05)
    # An account that fails is not replaced by a guess.
    accounts[0].steps = [step for step in accounts[0].steps if step[0] < 1.5]
    assert usual_mbps(accounts, 0.0, 5.0) == pytest.approx(82, rel=0.08)


def test_only_clearly_slow_accounts_are_named():
    others = [
        moving(speed, account=ACCOUNTS[n]) for n, speed in enumerate((50, 55, 60))
    ]
    slow = moving(5, account=ACCOUNTS[5])
    assert slow_accounts([*others, slow]) == {
        "Account 6 (bot)": pytest.approx(55, rel=0.03)
    }
    assert not slow_accounts([*others, moving(35, account=ACCOUNTS[5])])
    # A pause is no reason, and three accounts are too few to compare.
    pause = moving(55, account=ACCOUNTS[5], pauses=[(2.0, 1.0)])
    assert not slow_accounts([*others, pause])
    assert not slow_accounts([*others[:2], slow])


async def test_a_slow_account_says_so_but_not_while_others_use_the_line(
    record, folder, monkeypatch
):
    monkeypatch.setattr(telegram_parts, "WAIT_LOOK_SECONDS", 0.05)
    telegram = FakeTelegram()
    bots = [FakeAccount(f"bot-{n}", telegram, seconds_per_mib=0.02) for n in range(5)]
    bots[3].seconds_per_mib = 0.2
    pool = await running(*bots)
    speed = check(pool, record, folder, seconds=0.6, most=2**40)
    upload, _, _ = await measured(speed)
    first, *others = upload["accounts"]
    assert first["label"] == "Account 4 (bot)"
    assert first["note"].startswith("much slower than the others, which usually")
    assert not any(row["note"] for row in others)
    assert "Account 4 (bot) was much slower than the others." in upload["detail"]
    assert "Other transfers" not in upload["detail"]
    async with pool.lease(download=True, client_name="bot-0"):
        busy = check(pool, record, folder / "..", seconds=0.6, most=2**40)
        upload, _, _ = await measured(busy)
    assert busy.disturbed and not speed.disturbed
    assert not any(row["note"] for row in upload["accounts"])
    assert "Other transfers of this drive ran at the same time" in upload["detail"]
    await pool.stop()


# --------------------------------------------------------------------- memory


async def test_little_memory_during_a_measurement_ends_it(record, folder, monkeypatch):
    monkeypatch.setattr(telegram_parts, "WAIT_LOOK_SECONDS", 0.01)
    trims = []
    monkeypatch.setattr(telegram_parts.heap, "trim", lambda: trims.append(free[0]))
    telegram = FakeTelegram()
    pool = await running(FakeAccount("bot", telegram, seconds_per_mib=0.02))
    free = [500 * MIB]
    speed = check(
        pool, record, folder, seconds=30, most=2**40, free_memory=lambda: free[0]
    )
    checking = asyncio.create_task(measured(speed))
    await asyncio.sleep(0.3)
    assert not trims
    free[0] = LEAST_MEMORY - 1
    upload, _, _ = await asyncio.wait_for(checking, 10)
    assert trims and upload["value"] > 0
    assert "had little free memory" in upload["detail"]
    await pool.stop()


async def test_freed_memory_is_given_back_and_the_measurement_goes_on(
    record, folder, monkeypatch
):
    monkeypatch.setattr(telegram_parts, "WAIT_LOOK_SECONDS", 0.01)
    free = [LEAST_MEMORY - 1]
    monkeypatch.setattr(
        telegram_parts.heap, "trim", lambda: free.__setitem__(0, 500 * MIB)
    )
    pool = await running(FakeAccount("bot", FakeTelegram(), seconds_per_mib=0.02))
    speed = check(
        pool, record, folder, seconds=0.3, most=2**40, free_memory=lambda: free[0]
    )
    upload, _, _ = await measured(speed)
    assert free == [500 * MIB] and "memory" not in upload["detail"]
    await pool.stop()


async def test_the_test_file_stays_small(record, folder):
    pool = await running(FakeAccount("bot", FakeTelegram()))
    await check(pool, record, folder, most=100 * MIB).measure()
    assert (folder / "telegram.bin").stat().st_size == SOURCE_BYTES
    await pool.stop()


async def test_another_account_sends_the_message_if_the_first_one_fails(record, folder):
    telegram = FakeTelegram()
    pool = await running(
        FakeAccount("broken", telegram, error=ConnectionError()),
        FakeAccount("second", telegram),
        FakeAccount("third", telegram),
    )
    speed = check(pool, record, folder)
    upload, download, _ = await measured(speed)
    assert len(telegram.requests) == 1
    assert "broken" not in {account for account, _ in telegram.requests}
    # It is no part of the average, and the text says so.
    first, *others = upload["accounts"]
    assert (first["label"], first["result"]) == ("Account 1 (bot)", "No result")
    assert first["problem"] == "the transfer failed"
    average = sum(row["value"] for row in others) / 2
    assert upload["value"] == pytest.approx(average, rel=0.01)
    assert "The average of 2 of 3 accounts" in upload["detail"]
    assert "1 could not be tested" in upload["detail"]
    # The broken account can still read.
    assert "The average of 3 accounts" in download["detail"]
    await pool.stop()


async def test_the_first_answer_leaves_out_the_download_of_the_rest(record, folder):
    telegram = FakeTelegram()
    pool = await running(FakeAccount("bot", telegram, seconds_per_mib=0.1))
    speed = check(pool, record, folder, most=4 * MIB)
    _, _, first = await measured(speed)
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
    upload, _, _ = await measured(speed)
    assert time.monotonic() - started < 5
    assert upload["value"] > 0
    assert upload["readings"]["waits"] == {"Account 2 (bot)": 4000}
    assert "The average of 1 of 2 accounts" in upload["detail"]
    assert "a wait of 4000 s" in upload["accounts"][0]["problem"]
    assert upload["readings"]["failed"] == 1
    await pool.stop()


async def test_a_wait_during_an_upload_ends_it_at_once(record, folder):
    """The client itself waits out a limit on file parts, so its error never comes."""
    telegram = FakeTelegram()
    pool = await running(
        FakeAccount("first", telegram, seconds_per_mib=0.02),
        FakeAccount("second", telegram, seconds_per_mib=0.02),
    )
    speed = check(pool, record, folder, seconds=1, most=2**40)
    checking = asyncio.create_task(measured(speed))
    await asyncio.sleep(0.3)
    await pool.defer_client("first", time.time() + 300)
    upload, download, _ = await checking
    [(label, seconds)] = upload["readings"]["waits"].items()
    assert label == "Account 1 (bot)" and 290 < seconds <= 300
    for stage in (upload, download):
        assert "a wait of" in stage["accounts"][0]["problem"]
        assert "The average of 1 of 2 accounts" in stage["detail"]
    # The waiting account gets no second file; the other one sends the message.
    assert {account for account, _ in telegram.requests} == {"second"}
    assert pool._slots[0].active == 0
    await pool.stop()


async def test_a_short_pause_that_telegram_asks_for_ends_nothing(
    record, folder, monkeypatch
):
    monkeypatch.setattr(telegram_parts, "WAIT_LOOK_SECONDS", 0.01)
    telegram = FakeTelegram()
    account = FakeAccount("bot", telegram, seconds_per_mib=0.02)
    pool = await running(account)
    speed = check(pool, record, folder, seconds=1.2, most=2**40)
    # A download hears of it as an error, and goes on after the pause.
    read, refusals = account.stream_media, [FloodWaitError(request=None, capture=0)]

    async def refuse_once(*arguments, **options):
        number = 0
        async for block in read(*arguments, **options):
            yield block
            number += 1
            if number == 3 and refusals:
                raise refusals.pop()

    monkeypatch.setattr(account, "stream_media", refuse_once)
    checking = asyncio.create_task(measured(speed))
    await asyncio.sleep(0.2)
    await pool.defer_client("bot", time.time() + 0.3)
    upload, download, _ = await checking
    assert not refusals
    for stage in (upload, download):
        assert stage["accounts"][0]["note"] == "Telegram asked for a short pause"
        assert stage["value"] > 0 and stage["verdict"] != "problem"
        assert not stage["readings"]["failed"] and not stage["readings"]["waits"]
    await pool.stop()


async def test_a_wait_for_the_channel_ends_the_search_for_a_sender(record, folder):
    telegram = FakeTelegram()
    error = FloodWaitError(request=None, capture=60)
    setattr(error, "tgdrive_channel_flood", True)  # noqa: B010 - like the client
    pool = await running(
        FakeAccount("first", telegram, publish_error=error),
        FakeAccount("second", telegram, seconds_per_mib=0.1),
    )
    speed = check(pool, record, folder)
    upload, download, first = await measured(speed)
    assert upload["value"] > 0
    assert download["verdict"] == "skipped" and first is None
    assert "Telegram asked for a wait of 60 s" in download["detail"]
    assert not telegram.requests
    await pool.stop()


async def test_a_waiting_account_is_not_used(record, folder):
    telegram = FakeTelegram()
    pool = await running(FakeAccount("cooling", telegram))
    await pool.defer_client("cooling", time.time() + 500)
    stages = await check(pool, record, folder).measure()
    assert [stage["id"] for stage in stages] == ["telegram_upload", "telegram_download"]
    assert stages[0]["verdict"] == "problem"
    assert "asked every connected account to wait" in stages[0]["detail"]
    assert not telegram.requests
    await pool.stop()


async def test_wrong_bytes_from_telegram_are_a_problem(record, folder):
    telegram = FakeTelegram()
    pool = await running(FakeAccount("damaged", telegram, damage=True))
    speed = check(pool, record, folder)
    _, download, _ = await measured(speed)
    assert download["verdict"] == "problem"
    assert "different bytes" in download["detail"]
    await pool.stop()


async def test_a_lost_answer_is_found_again_and_removed(record, folder, monkeypatch):
    monkeypatch.setattr(telegram_parts, "MESSAGE_LIMIT_SECONDS", 0.2)
    telegram = FakeTelegram()
    account = FakeAccount("lossy", telegram, lose_answer=True)
    pool = await running(account, FakeAccount("slow", telegram, seconds_per_mib=0.1))
    await check(pool, record, folder).measure()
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
    await check(pool, record, folder).measure()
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


async def test_the_owners_own_speed_limit_explains_a_low_speed(record, folder):
    speed = check(
        ClientPool([FakeAccount("bot", FakeTelegram())]),
        record,
        folder,
        limits={"telegram_upload": 32},
    )
    advice = speed._advice("telegram_upload", 30)
    assert advice is not None and "Your own speed limit of 32 Mbps" in advice
    assert speed._advice("telegram_upload", 20) is None
    assert speed._advice("telegram_download", 30) is None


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
    await check(pool, record, folder).measure()
    assert seen == [True]
    await asyncio.sleep(0)
    await pool.stop()

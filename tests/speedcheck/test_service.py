"""One bounded check at a time, that cleans up after success, failure and crashes."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI, Request

from tests.support.app_fixtures import make_settings
from tests.support.mongo_fixtures import new_store
from tests.support.speedcheck_fakes import MIB, FakeAccount, FakeTelegram
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.speedcheck import last_result, server_parts, service, telegram_parts
from tgdrive.speedcheck.api import register_speed_check_routes
from tgdrive.speedcheck.cleanup_record import RECORD_FILE, CleanupRecord
from tgdrive.speedcheck.last_result import LAST_FILE
from tgdrive.speedcheck.service import Options, SpeedCheck
from tgdrive.speedcheck.sizes import SOURCE_BYTES, Sizes, limits
from tgdrive.telegram.client_pool import ClientPool

# Read before the tests below replace the sizes with smaller ones.
LIMITS = (service.NORMAL, service.SMALL)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(server_parts, "PROCESSOR_SECONDS", 0.002)
    monkeypatch.setattr(server_parts, "CACHE_READ_SECONDS", 0.002)
    monkeypatch.setattr(service, "REACTION_INTERVAL", 0.002)
    monkeypatch.setattr(service, "RETRY_PAUSES", (0.01, 0.01))
    monkeypatch.setattr(
        service, "NORMAL", Sizes(2 * MIB, 2 * MIB, 5, 2 * MIB, 5, 32 * MIB)
    )
    monkeypatch.setattr(service, "SMALL", Sizes(MIB, MIB, 5, MIB, 5, 16 * MIB))


class Drive:
    """The parts of a running app that the check borrows."""

    def __init__(self, tmp_path, *accounts: FakeAccount, **settings: Any) -> None:
        self.telegram = accounts[0].telegram
        self.settings = make_settings(tmp_path).model_copy(
            update={"min_free_bytes": 0, "cache_min_free_bytes": 0, **settings}
        )
        self.settings.resolved_data_dir.mkdir()
        store = new_store()
        self.pool = ClientPool(list(accounts))
        self.transfers = SimpleNamespace(settings=self.settings, _pending_staging={})
        self.runtime = SimpleNamespace(
            ready=True,
            store=store,
            mongo=store.backend,
            pool=self.pool,
            transfers=self.transfers,
        )
        self.check = self.new_check()

    def new_check(self) -> SpeedCheck:
        return SpeedCheck(SimpleNamespace(runtime=self.runtime), self.settings)

    async def run(self, options: Options | None = None) -> dict[str, Any]:
        await self.check.start(options or Options())
        await self.finished()
        return self.check.snapshot()

    def lose_answers(self) -> None:
        for slot in self.pool._slots:
            assert isinstance(slot.client, FakeAccount)
            slot.client.lose_answer = True

    async def finished(self) -> None:
        assert self.check._task is not None
        await asyncio.wait({self.check._task})

    def leftovers(self) -> list[str]:
        directories = (
            self.settings.resolved_data_dir,
            self.settings.resolved_cache_dir,
        )
        return sorted(
            path.name
            for directory in directories
            if directory.exists()
            for path in directory.iterdir()
            if path.name != LAST_FILE  # The result of the check stays.
        )


@pytest.fixture
async def drive(tmp_path):
    telegram = FakeTelegram()
    drive = Drive(
        tmp_path, FakeAccount("secret-bot", telegram), FakeAccount("other", telegram)
    )
    await drive.pool.start()
    yield drive
    await drive.check.close()
    await drive.pool.stop()


async def test_a_check_measures_every_part_and_leaves_nothing_behind(drive):
    state = await drive.run(Options(browser=(("browser_answer", 40.0),)))
    assert state["phase"] == "finished"
    report = state["report"]
    assert {stage["id"] for stage in report["stages"]} >= {
        "browser_answer",
        "database_answer",
        "database_change",
        "processor",
        "page_folder",
        "disk_write",
        "cache_read",
        "telegram_upload",
        "telegram_download",
        "telegram_first_block",
        "reaction",
    }
    assert {found["id"] for found in report["answers"]} == {"viewers", "start"}
    assert report["environment"]["Bots"] == 2
    assert not report["small"] and not report["busy"]
    assert drive.leftovers() == []
    assert not drive.telegram.messages and drive.telegram.requests
    assert not drive.transfers._pending_staging


async def test_the_report_names_no_account_channel_host_or_directory(drive, tmp_path):
    text = json.dumps((await drive.run())["report"])
    for private in (
        "secret-bot",
        str(drive.settings.storage_channel),
        "synthetic.invalid",
        str(tmp_path),
        "a" * 32,
        "e" * 64,
    ):
        assert private not in text


async def test_a_second_check_is_refused_while_one_runs(drive):
    await drive.check.start(Options())
    with pytest.raises(SettingsProblem) as refused:
        await drive.check.start(Options())
    assert refused.value.code == "SPEED_CHECK_RUNNING"
    await drive.finished()


@pytest.mark.parametrize(
    "state",
    [
        {"ready": False},
        {"archive_restore_restart_required": True},
        {"recovery_only": True},
        {"replica": SimpleNamespace(blocked=True)},
    ],
)
async def test_a_restore_or_recovery_refuses_the_check(drive, state):
    vars(drive.runtime).update(state)
    with pytest.raises(SettingsProblem) as refused:
        await drive.check.start(Options())
    assert refused.value.code == "SPEED_CHECK_PAUSED"
    assert drive.leftovers() == []


async def test_a_restore_that_starts_later_ends_the_remaining_parts(drive, monkeypatch):
    measure = server_parts.measure_database

    def restore_starts(*arguments):
        drive.runtime.archive_restore_restart_required = True
        return measure(*arguments)

    monkeypatch.setattr(server_parts, "measure_database", restore_starts)
    report = (await drive.run())["report"]
    skipped = {
        stage["id"] for stage in report["stages"] if stage["verdict"] == "skipped"
    }
    assert {"disk_write", "telegram_upload", "telegram_download"} <= skipped
    assert not drive.telegram.requests


async def test_a_nearly_full_disk_shrinks_the_check(drive, monkeypatch):
    claimed = []
    claim = service.pending_staging_claim

    def limited(manager, identity, size):
        claimed.append(size)
        if size > SOURCE_BYTES:
            raise service.StorageUnavailable("synthetic")
        return claim(manager, identity, size)

    monkeypatch.setattr(service, "pending_staging_claim", limited)
    larger = replace(service.NORMAL, disk=SOURCE_BYTES + 1)
    monkeypatch.setattr(service, "NORMAL", larger)
    report = (await drive.run())["report"]
    assert claimed == [SOURCE_BYTES + 1, SOURCE_BYTES]
    assert report["small"]
    assert any("A small check ran" in note for note in report["notes"])


async def test_a_full_disk_is_the_result_and_nothing_is_written(tmp_path):
    drive = Drive(tmp_path, FakeAccount("bot", FakeTelegram()), min_free_bytes=2**60)
    await drive.pool.start()
    report = (await drive.run())["report"]
    assert report["slowest"] == "disk_write"
    assert "not enough free space" in report["summary"]
    assert not drive.telegram.requests
    assert drive.leftovers() == []
    await drive.pool.stop()


async def test_demo_mode_always_uses_the_small_check(tmp_path):
    drive = Drive(tmp_path, FakeAccount("bot", FakeTelegram()), demo_mode=True)
    await drive.pool.start()
    assert (await drive.run())["report"]["small"]
    await drive.pool.stop()


# --------------------------------------------------- visitors of a public demo


def count_checks(drive, monkeypatch) -> list[Options]:
    measured_with = []
    measure = drive.check._measure

    def counted(options):
        measured_with.append(options)
        return measure(options)

    monkeypatch.setattr(drive.check, "_measure", counted)
    return measured_with


async def test_twenty_visitors_at_once_share_one_measurement(drive, monkeypatch):
    checks = count_checks(drive, monkeypatch)
    monkeypatch.setattr("tgdrive.speedcheck.api.is_demo_restricted", lambda _: True)

    async def signed_in(request: Request) -> None:
        del request

    app = FastAPI()
    register_speed_check_routes(app, require_admin=signed_in)
    app.state.speed_check = drive.check
    route = "/api/v1/speedcheck"

    async def visitor(client, number):
        own = {"answer_ms": number, "download_mbps": 50, "upload_mbps": 50}
        started = await client.post(route, json={"browser": own})
        assert started.status_code == 202
        assert started.json()["phase"] == "running"
        await drive.finished()
        state = (await client.get(route, params=own)).json()
        assert state["phase"] == "finished"
        return state["report"]

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app), base_url="https://demo.invalid"
    ) as client:
        reports = await asyncio.gather(
            *(visitor(client, number) for number in range(1, 21))
        )
        # Somebody who only looks gets no connection of another visitor.
        shared = (await client.get(route)).json()["report"]
    assert checks == [Options(small=True, visitor=True)]
    assert len({stage["id"] for stage in shared["stages"]}) == len(shared["stages"])

    def split(report):
        rows = {stage["id"]: stage for stage in report["stages"]}
        own = {key: rows.pop(key) for key in tuple(rows) if key.startswith("browser_")}
        return own, rows

    assert split(shared)[0] == {}
    for number, report in enumerate(reports, 1):
        own, rows = split(report)
        assert own["browser_answer"]["value"] == number
        assert rows == split(shared)[1]


async def test_a_visitor_gets_a_recent_result_and_later_a_new_check(drive, monkeypatch):
    checks = count_checks(drive, monkeypatch)
    now = 1000.0
    # Only the clock of the check stands still, not the one of the event loop.
    clock = SimpleNamespace(monotonic=lambda: now, perf_counter=time.perf_counter)
    monkeypatch.setattr(service, "time", clock)
    visitor = Options(small=True, visitor=True)
    report = (await drive.run(visitor))["report"]
    assert any("A visitor started this small" in note for note in report["notes"])
    now += service.VISITOR_PAUSE_SECONDS - 1
    again = await drive.check.start(visitor)
    assert again["phase"] == "finished"
    assert again["report"] is report
    assert again["report_age_seconds"] == service.VISITOR_PAUSE_SECONDS - 1
    assert len(checks) == 1

    # The owner never waits, and a visitor joins the check of the owner.
    assert (await drive.check.start(Options()))["phase"] == "running"
    assert (await drive.check.start(visitor))["phase"] == "running"
    with pytest.raises(SettingsProblem):
        await drive.check.start(Options())
    await drive.finished()
    assert len(checks) == 2

    now += service.VISITOR_PAUSE_SECONDS
    assert (await drive.check.start(visitor))["phase"] == "running"
    await drive.finished()
    assert len(checks) == 3


def answer_in(drive, monkeypatch, milliseconds: float) -> None:
    """MongoDB seems to need this long, so that two checks clearly differ."""

    def measure(*_arguments):
        return [service.measured("database_answer", milliseconds)]

    monkeypatch.setattr(server_parts, "measure_database", measure)


def answer_of(report) -> dict[str, Any]:
    return next(row for row in report["stages"] if row["id"] == "database_answer")


async def test_a_check_says_what_changed_also_after_a_restart(drive, monkeypatch):
    options = Options(telegram=False, browser=(("browser_answer", 40.0),))
    answer_in(drive, monkeypatch, 60)
    assert "previous" not in answer_of((await drive.run(options))["report"])
    drive.check = drive.new_check()
    answer_in(drive, monkeypatch, 4)
    report = (await drive.run(options))["report"]
    assert answer_of(report)["previous"] == {
        "value": 60.0,
        "result": "60 ms",
        "better": True,
    }
    # The result on the page has the numbers of the browser, the file does not.
    assert any(stage["id"] == "browser_answer" for stage in report["stages"])
    saved = (drive.settings.resolved_data_dir / LAST_FILE).read_text()
    assert "browser_answer" not in saved


async def test_a_visitor_does_not_change_what_the_owner_compares(drive, monkeypatch):
    owner = Options(telegram=False)
    answer_in(drive, monkeypatch, 60)
    await drive.run(owner)
    answer_in(drive, monkeypatch, 5)
    visitor = Options(telegram=False, small=True, visitor=True)
    drive.check = drive.new_check()
    # A small check is not compared with a full one.
    assert "previous" not in answer_of((await drive.run(visitor))["report"])
    answer_in(drive, monkeypatch, 5)
    report = (await drive.run(owner))["report"]
    assert answer_of(report)["previous"]["result"] == "60 ms"


async def test_a_busy_drive_is_not_compared(drive, monkeypatch):
    answer_in(drive, monkeypatch, 60)
    await drive.run(Options(telegram=False))
    answer_in(drive, monkeypatch, 4)
    monkeypatch.setattr(
        drive.pool, "performance_snapshot", lambda: {"active": 1, "queued": 0}
    )
    report = (await drive.run(Options(telegram=False)))["report"]
    assert report["busy"] and "previous" not in answer_of(report)


async def test_transfers_during_the_telegram_parts_are_named(drive, monkeypatch):
    monkeypatch.setattr(telegram_parts, "WAIT_LOOK_SECONDS", 0.001)
    client = drive.pool._slots[0].client
    assert isinstance(client, FakeAccount)
    client.seconds_per_mib = 0.05
    started = asyncio.Event()

    async def visitor_plays() -> None:
        # The check began on a quiet drive.
        while "Sending" not in drive.check.snapshot()["step"]:  # noqa: ASYNC110
            await asyncio.sleep(0.001)
        async with drive.pool.lease(download=True, client_name="other"):
            started.set()
            await drive.finished()

    await drive.check.start(Options())
    playing = asyncio.create_task(visitor_plays())
    await asyncio.wait_for(started.wait(), 10)
    await playing
    report = drive.check.snapshot()["report"]
    assert report["busy"]
    assert any("lower because of that" in note for note in report["notes"])
    upload = next(row for row in report["stages"] if row["id"] == "telegram_upload")
    assert "Other transfers of this drive ran at the same time" in upload["detail"]


async def test_the_progress_moves_while_telegram_is_measured(drive, monkeypatch):
    sizes = Sizes(MIB, MIB, 0.3, 2**40, 0.3, 2**40)
    monkeypatch.setattr(service, "NORMAL", sizes)
    await drive.check.start(Options())
    seen = []
    while drive.check.running:
        state = drive.check.snapshot()
        seen.append((state["step"], state["progress"]))
        await asyncio.sleep(0.02)
    shares = [share for _, share in seen]
    assert shares == sorted(shares) and 0 <= shares[0] < shares[-1] <= 1
    for step in (
        "Sending like one large file",
        "Reading like one large file",
        "Testing account 1 of 2",
        "Testing account 2 of 2",
    ):
        found = {share for name, share in seen if name == step}
        assert len(found) > 3, step
    assert drive.check.snapshot()["progress"] is None


async def test_the_report_says_how_much_was_moved(drive):
    notes = (await drive.run())["report"]["notes"]
    assert any(
        note.startswith("The check sent ") and note.endswith(" MiB back.")
        for note in notes
    )
    assert not any(
        "The check sent" in note
        for note in (await drive.run(Options(telegram=False)))["report"]["notes"]
    )


async def test_a_result_that_cannot_be_saved_is_still_a_result(drive, monkeypatch):
    def full(*_arguments):
        raise OSError("/private/path")

    monkeypatch.setattr(last_result, "save", full)
    state = await drive.run(Options(telegram=False))
    assert state["phase"] == "finished" and state["report"]


async def test_a_stopped_check_saves_nothing(drive):
    drive.lose_answers()
    await drive.check.start(Options())
    await asyncio.wait_for(drive.telegram.published.wait(), 10)
    await drive.check.cancel()
    assert not (drive.settings.resolved_data_dir / LAST_FILE).exists()


async def test_a_failed_check_is_not_repeated_at_once_for_visitors(drive, monkeypatch):
    async def broken(_options):
        raise OSError("synthetic")

    monkeypatch.setattr(drive.check, "_measure", broken)
    visitor = Options(small=True, visitor=True)
    assert (await drive.run(visitor))["phase"] == "failed"
    task = drive.check._task
    assert (await drive.check.start(visitor))["phase"] == "failed"
    assert drive.check._task is task


async def test_the_check_can_leave_out_telegram(drive):
    report = (await drive.run(Options(telegram=False)))["report"]
    assert not {stage["id"] for stage in report["stages"]} & {
        "telegram_upload",
        "telegram_download",
    }
    assert not drive.telegram.requests


async def test_one_broken_part_does_not_end_the_check(drive, monkeypatch):
    def broken(*_arguments):
        raise ConnectionError("mongodb://secret-host refused")

    monkeypatch.setattr(server_parts, "measure_database", broken)
    report = (await drive.run())["report"]
    failed = next(
        stage for stage in report["stages"] if stage["id"] == "database_answer"
    )
    assert failed["verdict"] == "problem"
    assert "secret-host" not in json.dumps(report)
    assert any(stage["id"] == "telegram_download" for stage in report["stages"])


async def test_parts_after_the_time_limit_are_skipped(drive, monkeypatch):
    monkeypatch.setattr(service, "TOTAL_SECONDS", 0)
    report = (await drive.run())["report"]
    assert all(
        stage["verdict"] == "skipped"
        for stage in report["stages"]
        if stage["id"] != "reaction"
    )
    assert not drive.telegram.requests


async def test_cancelling_removes_files_and_messages(drive):
    drive.lose_answers()
    await drive.check.start(Options())
    await asyncio.wait_for(drive.telegram.published.wait(), 10)
    state = await drive.check.cancel()
    assert state["phase"] == "cancelled"
    assert not drive.telegram.messages
    assert drive.leftovers() == []


async def test_a_start_after_a_crash_removes_the_test_messages(drive):
    drive.settings.resolved_cache_dir.mkdir(exist_ok=True)
    (drive.settings.resolved_cache_dir / "speedcheck").mkdir()
    record = CleanupRecord(drive.settings.resolved_data_dir)
    record.begin(drive.settings.storage_channel)
    # One message was confirmed, one was sent without an answer, one never arrived.
    identity = drive.telegram.publish("secret-bot", 1, b"x")
    drive.telegram.publish("secret-bot", 2, b"y")
    for random_id in (1, 2, 3):
        record.sending("secret-bot", random_id)
    record.sent(1, identity)
    drive.check.recover()
    assert drive.check._leftovers is not None
    await asyncio.wait_for(drive.check._leftovers, 10)
    assert not drive.telegram.messages
    assert drive.leftovers() == []


async def test_a_second_stop_does_not_interrupt_the_cleanup(drive):
    drive.telegram.may_delete.clear()
    await drive.check.start(Options())
    await asyncio.wait_for(drive.telegram.deleting.wait(), 20)
    stops = [asyncio.create_task(drive.check.cancel()) for _ in range(2)]
    await asyncio.sleep(0.05)
    drive.telegram.may_delete.set()
    await asyncio.gather(*stops)
    assert not drive.telegram.messages
    assert drive.leftovers() == []
    assert drive.check._leftovers is None


async def test_a_new_check_waits_for_the_cleanup_of_an_old_one(drive):
    record = CleanupRecord(drive.settings.resolved_data_dir)
    record.begin(drive.settings.storage_channel)
    record.sending("secret-bot", 1)
    record.sent(1, drive.telegram.publish("secret-bot", 1, b"x"))
    drive.telegram.may_delete.clear()
    drive.check.recover()
    await asyncio.wait_for(drive.telegram.deleting.wait(), 10)
    await drive.check.start(Options())
    await asyncio.sleep(0.05)
    # The old record must not be replaced or removed under the new check.
    assert record.load() and len(record.messages) == 1
    assert len(drive.telegram.requests) == 1
    drive.telegram.may_delete.set()
    await drive.finished()
    assert drive.check.snapshot()["phase"] == "finished"
    assert len(drive.telegram.requests) > 1
    assert not drive.telegram.messages
    assert drive.leftovers() == []


async def test_messages_that_stay_are_removed_later(drive):
    drive.telegram.deletions_fail = True
    await drive.run()
    assert (drive.settings.resolved_data_dir / RECORD_FILE).exists()
    assert drive.telegram.messages
    drive.telegram.deletions_fail = False
    assert drive.check._leftovers is not None
    await asyncio.wait_for(drive.check._leftovers, 10)
    assert not drive.telegram.messages
    assert drive.leftovers() == []


async def test_old_test_messages_block_new_ones(drive, monkeypatch):
    monkeypatch.setattr(service, "RETRY_PAUSES", (60.0,))
    drive.telegram.deletions_fail = True
    await drive.run()
    requests = len(drive.telegram.requests)
    report = (await drive.run())["report"]
    assert len(drive.telegram.requests) == requests
    stage = next(
        stage for stage in report["stages"] if stage["id"] == "telegram_upload"
    )
    assert "earlier check" in stage["detail"]


async def test_shutdown_stops_the_check_and_starts_no_new_cleanup(drive):
    drive.lose_answers()
    drive.telegram.deletions_fail = True
    await drive.check.start(Options())
    await asyncio.wait_for(drive.telegram.published.wait(), 10)
    await drive.check.close()
    assert not drive.check.running
    assert drive.check._leftovers is None
    # The next start still knows which message it has to remove.
    assert CleanupRecord(drive.settings.resolved_data_dir).load()
    with pytest.raises(SettingsProblem):
        await drive.check.start(Options())


async def test_an_unwritable_directory_is_explained(drive, monkeypatch):
    def refuse(_parent):
        raise PermissionError("/private/path")

    monkeypatch.setattr(service, "prepare_folder", refuse)
    state = await drive.run()
    assert state["phase"] == "failed"
    assert "DATA_DIR and CACHE_DIR" in state["detail"]
    assert "/private/path" not in state["detail"]


async def test_other_work_and_speed_limits_are_mentioned(drive, monkeypatch):
    monkeypatch.setattr(
        drive.pool, "performance_snapshot", lambda: {"active": 1, "queued": 0}
    )
    drive.runtime.bandwidth = SimpleNamespace(
        snapshot=lambda: {
            "upload": {"configured_bytes_per_second": 1_000_000},
            "download": {"configured_bytes_per_second": None},
        }
    )
    assert drive.check._speed_limits() == {
        "telegram_upload": 8.0,
        "telegram_download": None,
    }
    report = (await drive.run())["report"]
    assert report["busy"]
    assert "ran at the same time" in " ".join(report["notes"])


def test_a_check_grows_with_the_number_of_accounts():
    normal, small = LIMITS
    for accounts, most, less in (
        (1, 108, 68),  # Its own turn is also the large file.
        (4, 920, 568),
        (11, 1620, 988),
        (30, 3520, 2128),
    ):
        assert normal.telegram(accounts) == most * MIB, accounts
        assert small.telegram(accounts) == less * MIB, accounts
    assert normal.largest == 32 * MIB
    assert (normal.turn_seconds, small.turn_seconds) == (4, 3)
    # Two minutes with 11 accounts, and five with 30.
    assert normal.telegram_seconds(11) < 120 and normal.telegram_seconds(30) < 290
    assert normal.longest(30) > 1.4 * normal.telegram_seconds(30)


def test_people_read_the_limits_of_their_own_drive():
    assert limits(1)["normal"] == {
        "seconds": 4,
        "most": "108 MB",
        "takes": "about a minute",
    }
    assert limits(11)["normal"]["most"] == "1.6 GB"
    assert limits(30)["normal"]["most"] == "3.5 GB"
    assert limits(30)["normal"]["takes"] == "about 5 minutes"
    # Never less than what the check may move.
    assert limits(4)["small"]["most"] == "568 MB"
    demo = limits(3, demo=True)
    assert demo["normal"] == demo["small"]
    guide = Path(__file__).parents[2] / "docs/performance-tuning.md"
    text = guide.read_text("utf-8")
    for words in ("4 seconds", "1.6 GB each way", "3.5 GB with 30", "32 MiB"):
        assert words in text, words

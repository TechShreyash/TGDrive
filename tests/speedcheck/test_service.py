"""One bounded check at a time, that cleans up after success, failure and crashes."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from tests.support.app_fixtures import make_settings
from tests.support.mongo_fixtures import new_store
from tests.support.speedcheck_fakes import MIB, FakeAccount, FakeTelegram
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.speedcheck import server_parts, service
from tgdrive.speedcheck.cleanup_record import RECORD_FILE, CleanupRecord
from tgdrive.speedcheck.service import Options, Sizes, SpeedCheck
from tgdrive.telegram.client_pool import ClientPool

# Read before the tests below replace the sizes with smaller ones.
LIMITS = (
    3 * service.NORMAL.telegram_file,
    3 * service.SMALL.telegram_file,
    service.NORMAL.largest,
)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(server_parts, "PROCESSOR_SECONDS", 0.002)
    monkeypatch.setattr(server_parts, "CACHE_READ_SECONDS", 0.002)
    monkeypatch.setattr(service, "REACTION_INTERVAL", 0.002)
    monkeypatch.setattr(service, "RETRY_PAUSES", (0.01, 0.01))
    monkeypatch.setattr(service, "NORMAL", Sizes(2 * MIB, 2 * MIB, 2 * MIB))
    monkeypatch.setattr(service, "SMALL", Sizes(MIB, MIB, MIB))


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
        "reaction",
    }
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
        if size > MIB:
            raise service.StorageUnavailable("synthetic")
        return claim(manager, identity, size)

    monkeypatch.setattr(service, "pending_staging_claim", limited)
    report = (await drive.run())["report"]
    assert claimed == [2 * MIB, MIB]
    assert report["small"]
    assert "A small check ran" in report["notes"][0]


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
    account = drive.pool._slots[0].client
    account.lose_answer = True
    await drive.check.start(Options())
    await asyncio.wait_for(account.published.wait(), 10)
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
    account = drive.pool._slots[0].client
    account.lose_answer = True
    drive.telegram.deletions_fail = True
    await drive.check.start(Options())
    await asyncio.wait_for(account.published.wait(), 10)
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


def test_the_largest_check_fits_the_documented_limits():
    assert LIMITS == (24 * MIB, 6 * MIB, 32 * MIB)
    assert service.TOTAL_SECONDS < 120

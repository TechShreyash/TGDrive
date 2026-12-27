"""The Logs page says when a service of the drive fails and when it works again."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from tgdrive.observability.event_watch import EventWatch
from tgdrive.observability.owner_logs import OwnerLogs
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.telegram.client_pool import ClientStatus


def account(name: str, **values: Any) -> ClientStatus:
    row = {
        "kind": "bot",
        "started": True,
        "healthy": True,
        "connected": True,
        "active_leases": 0,
        "last_error_type": None,
    }
    return ClientStatus(name=name, **row | values)


class Services:
    """The in-memory state that the watch reads, without any provider."""

    def __init__(self, directory) -> None:
        self.owner_logs = OwnerLogs(directory)
        self.mongo = self.pool = self.backup = self
        self.storage_channel_error: str | None = None
        self.ownership_lost = False
        self.database = True
        self.accounts = (account("bot-1"), account("bot-2"))
        self.waits: dict[str, float] = {}
        self.saved: tuple[float, bool, bool] = (0.0, False, False)
        self.now = 1_800_000_000.0
        self.watch = EventWatch(self, clock=lambda: self.now)  # type: ignore[arg-type]

    def check_owner(self) -> None:
        if not self.database:
            raise DatabaseUnavailable("private database address")

    async def status(self):
        return self.accounts

    async def account_retry_at(self, name: str) -> float:
        return self.waits.get(name, 0.0)

    def health(self) -> tuple[float, bool, bool]:
        return self.saved

    async def look(self, seconds: float = 0) -> list[tuple[str, str]]:
        """Let time pass, look once, and return the new events, oldest first."""
        self.now += seconds
        known = {event.event_id for event in self.events()}
        await self.watch.look()
        await self.owner_logs.flush()
        return [
            (event.outcome, event.describe()[0])
            for event in reversed(self.events())
            if event.event_id not in known
        ]

    def events(self):
        return self.owner_logs.read()["events"]


@pytest.fixture
def services(tmp_path, monkeypatch):
    from tgdrive.observability import owner_logs

    result = Services(tmp_path)
    monkeypatch.setattr(owner_logs, "time", lambda: result.now)
    return result


async def test_a_healthy_drive_adds_no_events(services):
    for _ in range(5):
        assert await services.look(15) == []


async def test_a_database_outage_is_reported_once_with_its_length(services):
    services.database = False
    assert await services.look() == []
    assert await services.look(15) == [
        (
            "Failed",
            "TGDrive lost its connection to MongoDB. File changes wait until it is "
            "back.",
        )
    ]
    assert await services.look(15) == []
    services.database = True
    assert await services.look(270) == [
        ("Completed", "MongoDB answers again. Paused work continues.")
    ]
    assert services.events()[0].details.seconds == 300
    # A short interruption is not worth an event.
    services.database = False
    await services.look(3600)
    services.database = True
    assert await services.look(5) == []
    assert "private" not in services.owner_logs.path.read_text()


async def test_a_lost_owner_is_not_also_reported_as_an_outage(services):
    services.database, services.ownership_lost = False, True
    assert await services.look() == []
    assert await services.look(60) == []


async def test_accounts_that_fail_together_are_one_event(services):
    services.accounts = (
        account("bot-1", healthy=False, display_name="First storage bot"),
        account("bot-2", healthy=False),
    )
    assert await services.look() == []
    assert await services.look(30) == [
        ("Failed", "Telegram accounts lost their connection 2 times.")
    ]
    services.accounts = (account("bot-1"), account("bot-2"))
    assert await services.look(30) == [
        ("Completed", "Telegram accounts connected again 2 times.")
    ]


async def test_an_account_problem_names_the_account_and_the_repair(services):
    services.accounts = (
        account(
            "bot-1",
            healthy=False,
            display_name="First storage bot",
            error_code="TELEGRAM_CREDENTIALS_REVOKED",
        ),
        account("bot-2"),
    )
    assert await services.look() == [
        ("Failed", "Telegram no longer accepts the sign-in of an account.")
    ]
    event = services.events()[0]
    assert event.details.account == "First storage bot"
    assert "replace the bot token" in event.describe()[1]
    assert "First storage bot" not in event.format_support_details()
    # Removing the account is not a repair.
    services.accounts = (account("bot-2"),)
    assert await services.look(60) == []


async def test_only_a_long_telegram_pause_is_reported(services):
    services.waits = {"bot-1": services.now + 45}
    assert await services.look() == []
    services.waits = {"bot-1": services.now + 3700}
    assert await services.look(1) == [
        ("Warning", "Telegram asked an account to pause for 1 h 1 min.")
    ]
    assert await services.look(15) == []


async def test_storage_channel_problems_and_their_end_are_reported(services):
    services.storage_channel_error = "The channel -100123 is gone"
    assert await services.look() == [
        ("Failed", "TGDrive could not use the storage channel.")
    ]
    services.storage_channel_error = None
    assert await services.look(15) == [
        ("Completed", "The storage channel can be used again.")
    ]
    assert "-100123" not in services.owner_logs.path.read_text()


async def test_backups_of_a_day_are_one_event_until_a_failure(services):
    started = services.now
    # A backup from before this start is old news.
    services.saved = (started - 60, False, False)
    assert await services.look(15) == []
    services.saved = (started + 60, False, False)
    assert await services.look(60) == [
        ("Completed", "A backup of the drive was saved in Telegram.")
    ]
    services.saved = (started + 120, False, False)
    assert await services.look(60) == []
    assert services.events()[0].describe()[0] == (
        "2 backups of the drive were saved in Telegram."
    )
    services.saved = (started + 120, False, True)
    assert await services.look(60) == []
    assert await services.look(600) == [
        ("Failed", "Automatic backups are failing. TGDrive keeps trying.")
    ]
    services.saved = (services.now + 5, False, False)
    assert await services.look(60) == [
        ("Completed", "A backup of the drive was saved in Telegram.")
    ]
    # Backup Now writes its own event.
    services.saved = (services.now + 5, True, False)
    assert await services.look(60) == []


async def test_the_watch_keeps_running_after_an_unexpected_error(services, monkeypatch):
    import asyncio

    from tgdrive.observability import event_watch

    monkeypatch.setattr(event_watch, "LOOK_SECONDS", 0)
    looked = asyncio.Event()
    calls = 0

    async def look() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("unexpected")
        looked.set()

    monkeypatch.setattr(services.watch, "look", look)
    services.watch.start()
    await asyncio.wait_for(looked.wait(), 5)
    await services.watch.stop()


def test_backup_health_reads_the_channel_backup_from_memory():
    from tgdrive.recovery.mongo_backup import MongoProtection

    status: dict[str, Any] = {"last_success_at": "2026-01-01T00:00:00+00:00"}
    state = {"config": {"enabled": True}, "status": status}
    backup: Any = MongoProtection.__new__(MongoProtection)
    backup.replica = SimpleNamespace(
        journal=SimpleNamespace(get_many=lambda _defaults: state)
    )
    assert backup.health() == (1767225600.0, False, False)
    status["error"] = {"code": "REPLICA_FAILED"}
    assert backup.health()[2] is True
    # Telegram only asked for a pause.
    status["error"] = {"code": "REPLICA_FLOOD_WAIT"}
    assert backup.health()[2] is False

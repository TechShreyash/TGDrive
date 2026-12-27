from __future__ import annotations

import asyncio
import time
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, cast
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr
from telethon.errors import FloodPremiumWaitError, FloodWaitError

import tgdrive.telegram.clients as clients
from tests.support.mongo_fixtures import register_test_backend
from tgdrive.core import governor
from tgdrive.core.config import Settings
from tgdrive.media import media_scheduler
from tgdrive.settings.performance_preferences import get_performance_settings
from tgdrive.telegram.connection_errors import TelegramConnectionError
from tgdrive.telegram.telethon_client import SessionFile


@pytest.fixture(autouse=True)
def mongo_backend(tmp_path, monkeypatch):
    return register_test_backend(monkeypatch, settings(tmp_path))


def settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "MONGODB_URI": "mongodb://synthetic.invalid",
        "API_ID": 12345,
        "API_HASH": "a" * 32,
        "BOT_TOKENS": "123456:" + "x" * 30 + ",654321:" + "y" * 30,
        "STORAGE_CHANNEL": -1001234567890,
        "ADMIN_PASSWORD": "correct horse battery staple",
        "SESSION_SECRET": "s" * 48,
        "ENCRYPTION_KEY": "e" * 64,
        "STRING_SESSIONS": "session-A,session-B",
        "DATA_DIR": tmp_path / "data",
        "CACHE_DIR": tmp_path / "cache",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


class NativeClient:
    instances: ClassVar[list[NativeClient]] = []

    def __init__(self, session: Any, api_id: int, api_hash: str, **options: Any):
        self.options = options
        self.connected = False
        self._disconnected: asyncio.Future | None = None
        self.authorized = True
        self.sign_ins: list[dict[str, str]] = []
        if isinstance(session, SessionFile):
            session.close()
            path = Path(session.filename)
            path.chmod(0o644)
            account_id = int(path.stem.rsplit("-", 1)[1])
            self.session = SimpleNamespace(filename=str(path))
            self.me = SimpleNamespace(id=account_id, bot=True, premium=False)
        else:
            self.session = session
            self.me = SimpleNamespace(id=session.account_id, bot=False, premium=True)
        self.instances.append(self)
        self.get_me = AsyncMock(side_effect=lambda: self.me)

    def is_connected(self) -> bool:
        return self.connected

    @property
    def disconnected(self):
        if self._disconnected is None:
            self._disconnected = asyncio.get_running_loop().create_future()
        return asyncio.shield(self._disconnected)

    async def connect(self) -> None:
        if self._disconnected is None or self._disconnected.done():
            self._disconnected = asyncio.get_running_loop().create_future()
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False
        if self._disconnected is not None and not self._disconnected.done():
            self._disconnected.set_result(None)

    async def is_user_authorized(self) -> bool:
        return self.authorized

    async def sign_in(self, **kwargs: str) -> None:
        assert set(kwargs) == {"bot_token"}
        self.sign_ins.append(kwargs)
        self.authorized = True

    async def start(self, **_kwargs: Any) -> None:
        raise AssertionError("Interactive TelegramClient.start must never be called")


class FixtureClient(clients.Client):
    native: NativeClient


@pytest.fixture(autouse=True)
def native_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    NativeClient.instances.clear()
    monkeypatch.setattr(clients, "MediaTelegramClient", NativeClient)
    monkeypatch.setattr(
        clients,
        "StringSession",
        lambda value: SimpleNamespace(
            account_id={"session-A": 101, "session-B": 202}[value]
        ),
    )


@pytest.mark.asyncio
async def test_pool_identity_survives_credential_reordering(tmp_path: Path) -> None:
    original = settings(tmp_path)
    pool = clients.build_client_pool(original)
    await pool.start()
    names = {item.name for item in await pool.status()}
    paths = {
        item.session.filename
        for item in NativeClient.instances
        if hasattr(item.session, "filename")
    }
    assert names == {
        "storage-bot-123456",
        "storage-bot-654321",
        "premium-user-101",
        "premium-user-202",
    }
    assert all(
        item.options["receive_updates"] is False for item in NativeClient.instances
    )
    assert all(
        item.options["flood_sleep_threshold"] == 0
        and item.options["raise_last_call_error"] is True
        and item.options["catch_up"] is False
        for item in NativeClient.instances
    )
    assert all(Path(path).stat().st_mode & 0o777 == 0o600 for path in paths)
    await pool.stop()

    NativeClient.instances.clear()
    reordered = settings(
        tmp_path,
        BOT_TOKENS=",".join(reversed(original.bot_tokens)),
        STRING_SESSIONS="session-B,session-A",
    )
    pool = clients.build_client_pool(reordered)
    await pool.start()
    assert {item.name for item in await pool.status()} == names
    assert {
        item.session.filename
        for item in NativeClient.instances
        if hasattr(item.session, "filename")
    } == paths
    await pool.stop()


@pytest.mark.asyncio
async def test_rotated_bot_token_retains_the_account_session_path(
    tmp_path: Path,
) -> None:
    first = FixtureClient(
        name="old-position", settings=settings(tmp_path), bot_token="123456:" + "x" * 30
    )
    second = FixtureClient(
        name="new-position", settings=settings(tmp_path), bot_token="123456:" + "z" * 30
    )
    assert first.name == second.name == "storage-bot-123456"
    assert first.native.session.filename == second.native.session.filename
    assert "x" * 30 not in first.native.session.filename


@pytest.mark.asyncio
async def test_bot_authorization_never_enters_interactive_login(tmp_path: Path) -> None:
    token = "123456:" + "x" * 30
    client = FixtureClient(name="unused", settings=settings(tmp_path), bot_token=token)
    client.native.authorized = False
    await client.start()
    assert client.native.sign_ins == [{"bot_token": token}]
    assert client.is_connected
    await client.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("wrong_id,is_bot", [(123, True), (123456, False)])
async def test_wrong_authorized_account_fails_closed(
    tmp_path: Path,
    wrong_id: int,
    is_bot: bool,
) -> None:
    client = FixtureClient(
        name="unused", settings=settings(tmp_path), bot_token="123456:" + "x" * 30
    )
    client.native.me = SimpleNamespace(id=wrong_id, bot=is_bot, premium=True)
    with pytest.raises(RuntimeError, match="identity mismatch"):
        await client.start()
    assert not client.is_connected


@pytest.mark.asyncio
async def test_user_session_must_already_be_authorized(tmp_path: Path) -> None:
    client = FixtureClient(
        name="unused", settings=settings(tmp_path), session_string="session-A"
    )
    client.native.authorized = False
    with pytest.raises(
        TelegramConnectionError, match="no longer authorized"
    ) as captured:
        await client.start()
    assert captured.value.code == "TELEGRAM_CREDENTIALS_REVOKED"
    assert not client.native.sign_ins
    assert not client.is_connected


@pytest.mark.asyncio
@pytest.mark.parametrize("is_bot,premium", [(True, True), (False, False)])
async def test_premium_session_capability_is_checked(
    tmp_path: Path,
    is_bot: bool,
    premium: bool,
) -> None:
    client = FixtureClient(
        name="unused", settings=settings(tmp_path), session_string="session-A"
    )
    client.native.me = SimpleNamespace(id=101, bot=is_bot, premium=premium)
    with pytest.raises(RuntimeError, match="not a Premium"):
        await client.start()
    assert not client.is_connected


def test_optional_bot_mode_has_separate_update_session(tmp_path: Path) -> None:
    assert clients.build_bot_mode_client(settings(tmp_path)) is None
    value = settings(
        tmp_path, MAIN_BOT_TOKEN="123456:" + "x" * 30, TELEGRAM_ADMIN_IDS="1"
    )
    client = clients.build_bot_mode_client(value)
    assert client is not None
    native = cast(NativeClient, client.native)
    assert native.options["receive_updates"] is True
    # Files sent while TGDrive was not running arrive after it starts.
    assert native.options["catch_up"] is True
    assert client.name == "bot-mode-123456"
    assert Path(native.session.filename).name == "bot-mode-123456.session"


@pytest.mark.asyncio
async def test_main_bot_bootstraps_storage_with_a_separate_bot_mode_session(
    tmp_path: Path,
) -> None:
    value = settings(
        tmp_path,
        BOT_TOKENS="",
        STRING_SESSIONS="",
        MAIN_BOT_TOKEN="123456:" + "x" * 30,
        TELEGRAM_ADMIN_IDS="1",
    )
    pool = clients.build_client_pool(value)
    bot = clients.build_bot_mode_client(value)
    assert bot is not None
    try:
        await pool.start()
        await bot.start()
        assert {row.name for row in await pool.status()} == {"storage-bot-123456"}
        assert bot.name == "bot-mode-123456"
        assert {item.options["receive_updates"] for item in NativeClient.instances} == {
            False,
            True,
        }
        assert len({item.session.filename for item in NativeClient.instances}) == 2
    finally:
        await bot.stop()
        await pool.stop()


async def test_live_request_limit_reaches_main_bot_and_replaced_pool_client(
    tmp_path, monkeypatch, mongo_backend
):
    value = settings(
        tmp_path,
        BOT_TOKENS="123456:" + "x" * 30,
        STRING_SESSIONS="",
        MAIN_BOT_TOKEN="123456:" + "x" * 30,
        TELEGRAM_ADMIN_IDS="1",
        TELEGRAM_REQUEST_LIMIT=2,
    )
    pool = clients.build_client_pool(value)
    bot = clients.build_bot_mode_client(value)
    assert bot is not None
    state = SimpleNamespace(
        mongo=mongo_backend, pool=pool, bot_mode=SimpleNamespace(client=bot)
    )
    service = get_performance_settings(value, state)
    await service.initialize()

    # Feed the normal governor application path a changed effective ceiling.
    decide = governor.decide

    request_limit = 1

    def change_request_limit(measurements, previous, policy):
        report = decide(measurements, previous, policy)
        report["values"]["telegram_request_limit"] = request_limit
        return report

    monkeypatch.setattr(governor, "decide", change_request_limit)
    monkeypatch.setattr(
        governor,
        "measure",
        lambda *_: {
            "memory_available": None,
            "cpus": 1,
            "disk_total": 100 * governor.GIB,
            "disk_free": 50 * governor.GIB,
        },
    )

    # Advance past request-rate spacing without wall-clock waits.
    clock = count()
    monkeypatch.setattr(
        media_scheduler,
        "time",
        SimpleNamespace(monotonic=lambda: next(clock), time=time.time),
    )

    async def admitted_requests(client):
        release = asyncio.Event()
        first_started = asyncio.Event()
        second_requested = asyncio.Event()
        admitted = []

        async def lookup(channel, *, ids):
            admitted.append(ids)
            if ids == 1:
                first_started.set()
            await release.wait()

        async def second_request():
            second_requested.set()
            await client.get_messages(value.storage_channel, message_ids=2)

        monkeypatch.setattr(client.native, "get_messages", lookup, raising=False)
        async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
            tasks.create_task(client.get_messages(value.storage_channel, message_ids=1))
            try:
                await first_started.wait()
                tasks.create_task(second_request())
                await second_requested.wait()
                return admitted.copy()
            finally:
                release.set()

    try:
        await pool.start()
        await bot.start()
        async with pool.lease() as lease:
            existing = cast(clients.Client, lease)
            assert await admitted_requests(existing) == [1, 2]
            assert await admitted_requests(bot) == [1, 2]

            tuning = governor.Governor(value, state)
            await tuning.tick()
            assert await admitted_requests(existing) == [1]
            assert await admitted_requests(bot) == [1]

            value.bot_tokens_csv = SecretStr("654321:" + "y" * 30)
            await pool.reconfigure(*clients.client_entries(value))
            async with pool.lease() as replacement:
                assert isinstance(replacement, clients.Client)
                assert replacement is not existing
                assert await admitted_requests(replacement) == [1]

                request_limit = 2
                await tuning.tick()
                assert await admitted_requests(existing) == [1, 2]
                assert await admitted_requests(replacement) == [1, 2]
                assert await admitted_requests(bot) == [1, 2]
    finally:
        await bot.stop()
        await state.preloads.close()
        await pool.stop()


@pytest.mark.asyncio
async def test_optional_session_failure_does_not_disable_working_storage_bots(
    tmp_path: Path,
) -> None:
    pool = clients.build_client_pool(
        settings(tmp_path, STRING_SESSIONS="synthetic-invalid-session")
    )
    await pool.start()
    assert (await pool.health()).ready
    assert (await pool.health()).healthy_clients == 2
    async with pool.lease(prefer_premium=True) as client:
        assert pool.kind_of(client) == "bot"
    await pool.stop()


@pytest.mark.parametrize("wait_type", [FloodWaitError, FloodPremiumWaitError])
async def test_metadata_flood_wait_persists_account_delay(
    tmp_path, monkeypatch, wait_type
):
    pool = clients.build_client_pool(settings(tmp_path, STRING_SESSIONS=""))
    async with pool:
        async with pool.lease(media=True) as client:
            assert isinstance(client, clients.Client)
            failure = wait_type(request=None, capture=60)
            monkeypatch.setattr(
                client.native,
                "get_messages",
                AsyncMock(side_effect=failure),
                raising=False,
            )
            with pytest.raises(wait_type):
                await client.get_messages(-1001234567890, message_ids=42)
            deadline = await pool.account_retry_at(client.name)
            assert deadline > time.time() + 50
            assert client._identity_cache.retry_at(client.name) == deadline
        async with pool.lease(media=True) as other:
            assert other is not client


async def test_pool_applies_saved_cooldown_before_first_download_lease(
    tmp_path, monkeypatch, mongo_backend
):
    cooled = "storage-bot-123456"
    deadline = time.time() + 60
    mongo_backend.db.identities.insert_one({"_id": cooled, "retry_at": deadline})
    # Display-name refresh may still be waiting when the pool accepts work.
    monkeypatch.setattr(
        clients.Client, "_start_identity_refresh", lambda *_a, **_kw: None
    )
    pool = clients.build_client_pool(settings(tmp_path, STRING_SESSIONS=""))
    async with pool:
        assert await pool.account_retry_at(cooled) == deadline
        async with pool.lease(download=True, media=True) as client:
            assert isinstance(client, clients.Client)
            assert client.name == "storage-bot-654321"


@pytest.mark.asyncio
async def test_client_start_times_out_and_bounds_disconnect_cleanup(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(clients, "STARTUP_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(clients, "DISCONNECT_TIMEOUT_SECONDS", 0.05)
    client = clients.Client(
        name="storage-bot-123456",
        settings=settings(tmp_path, STRING_SESSIONS=""),
        bot_token="123456:token",
    )
    disconnect_called = False

    async def hung_connect():
        await asyncio.Event().wait()

    async def hung_disconnect():
        nonlocal disconnect_called
        disconnect_called = True
        await asyncio.Event().wait()

    monkeypatch.setattr(client.native, "connect", hung_connect)
    monkeypatch.setattr(client.native, "disconnect", hung_disconnect)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(client.start(), 2)
    assert disconnect_called

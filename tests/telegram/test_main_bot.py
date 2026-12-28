"""The Main Bot's lifecycle: permissions, status and saved token changes."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import SecretStr
from telethon.errors import AccessTokenExpiredError, ChannelPrivateError

from tests.support.mongo_fixtures import register_test_backend
from tests.telegram.test_bot_intake import configured_intake, settled
from tests.telegram.test_bot_mode import FakeMessage
from tests.transfers.test_multipart_transfers import dispose
from tgdrive.settings.bot_settings import AllowedUser
from tgdrive.telegram.clients import build_bot_mode_client
from tgdrive.telegram.connection_errors import TelegramConnectionError
from tgdrive.telegram.main_bot import MainBot, main_bot_status
from tgdrive.transfers.staging import staging_usage
from tgdrive.transfers.tasks import TransferStatus

RENEWED = "123456:" + "n" * 30
OTHER = "654321:" + "o" * 30
RIGHTS = ("CHANNEL_RIGHTS", "Every storage bot must be an administrator.")


@asynccontextmanager
async def supervised(tmp_path, monkeypatch):
    """A supervisor over the real bot mode, with a synthetic Telegram client."""
    register_test_backend(monkeypatch, tmp_path)
    register_test_backend(monkeypatch, tmp_path / "data")
    mode, manager, client = await configured_intake(tmp_path)
    created: list[Any] = [mode]
    runtime: Any = SimpleNamespace(
        settings=mode.settings,
        transfers=manager,
        bot_mode=None,
        telegram_ready=True,
        retry_connections=Mock(),
    )

    def create():
        settings = runtime.settings
        wanted = settings.main_bot_token_value and settings.managed_main_bot_enabled
        return created.pop(0) if wanted else None

    runtime.main_bot = MainBot(runtime, create)
    try:
        yield SimpleNamespace(
            runtime=runtime,
            bot=runtime.main_bot,
            mode=mode,
            manager=manager,
            client=client,
            created=created,
        )
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


def save_token(run, token):
    run.runtime.settings.main_bot_token = SecretStr(token)


async def test_status_follows_the_connection_without_exposing_the_token(
    tmp_path, monkeypatch
):
    async with supervised(tmp_path, monkeypatch) as run:
        token = run.runtime.settings.main_bot_token_value
        run.client.display_name, run.client.username = "Drive", "drive_bot"
        assert run.bot.status()["state"] == "reconnecting"
        await run.bot.start()
        status = run.bot.status()
        assert status == {
            "state": "connected",
            "error": None,
            "display_name": "Drive",
            "username": "drive_bot",
        }
        assert main_bot_status(run.runtime, run.runtime.settings) == status
        for code, state in {
            "TELEGRAM_RECONNECTING": "reconnecting",
            "TELEGRAM_CREDENTIALS_REVOKED": "credentials_revoked",
            "TELEGRAM_CONNECTION_UNAVAILABLE": "unavailable",
        }.items():
            run.client.connection_error = TelegramConnectionError("Reason.", code)
            status = run.bot.status()
            assert status["state"] == state and status["error"]
            assert token not in str(status)


async def test_an_unset_token_is_not_configured_and_refuses_retries(
    tmp_path, monkeypatch
):
    async with supervised(tmp_path, monkeypatch) as run:
        run.runtime.settings.main_bot_token = None
        run.bot.detach()
        await run.bot.start()
        assert run.runtime.bot_mode is None
        assert run.bot.status()["state"] == "not_configured"
        record = await run.manager.registry.create(
            "queued", total=1, context={"source_kind": "telegram"}
        )
        await run.manager.registry.update(record.id, status=TransferStatus.ERROR)
        view = record.as_dict()
        assert view["is_retryable"] is False
        assert "Set up the Main Bot in Connections" in view["retry_help"]


@pytest.mark.parametrize(
    "problem",
    [RIGHTS, ChannelPrivateError(request=None), ValueError("no such entity")],
)
async def test_a_bot_without_permissions_stays_off_until_they_are_fixed(
    tmp_path, monkeypatch, problem
):
    async with supervised(tmp_path, monkeypatch) as run:
        probe = AsyncMock(
            side_effect=problem if isinstance(problem, Exception) else None,
            return_value=problem,
        )
        run.client.storage_channel_problem = probe
        with pytest.raises(TelegramConnectionError):
            await run.bot.start()
        assert not run.client.accepting and not run.client.is_connected
        status = run.bot.status()
        assert status["state"] == "missing_permissions"
        assert "Post Messages and Delete Messages" in status["error"]

        probe.side_effect, probe.return_value = None, None
        await run.bot.check()  # Refresh asks for another try right away.
        run.runtime.retry_connections.assert_called_once_with(now=True)
        await run.bot.start()
        assert run.bot.status()["state"] == "connected"
        assert len(run.client.handlers) == 1 and run.client.accepting


async def test_permissions_lost_while_running_pause_new_files_only(
    tmp_path, monkeypatch
):
    async with supervised(tmp_path, monkeypatch) as run:
        await run.bot.start()
        run.client.problem = RIGHTS
        await run.bot.check()
        assert run.bot.status()["state"] == "missing_permissions"
        refused = run.client.source(1)
        await run.mode._file(run.client, refused)
        assert "Open Connections" in refused.replies[-1][0]
        assert run.manager.registry.list() == []

        run.client.problem = None  # Fixed in Telegram; the next file goes through.
        await run.mode._file(run.client, run.client.source(2))
        await settled(run.mode.intake)
        [record] = run.manager.registry.list()
        assert record.status is TransferStatus.COMPLETED
        assert run.bot.status()["state"] == "connected"


async def test_an_outage_during_a_check_does_not_blame_permissions(
    tmp_path, monkeypatch
):
    async with supervised(tmp_path, monkeypatch) as run:
        await run.bot.start()
        run.client.storage_channel_problem = AsyncMock(side_effect=TimeoutError)
        await run.bot.check()
        assert run.bot.status()["state"] == "connected"


async def test_a_new_token_for_the_same_bot_keeps_pending_imports(
    tmp_path, monkeypatch
):
    async with supervised(tmp_path, monkeypatch) as run:
        await run.bot.start()
        run.manager.settings.min_free_bytes = 2**60  # Hold the queued import.
        await run.mode._file(run.client, run.client.source(1))
        run.client.renew_token = AsyncMock()
        save_token(run, RENEWED)
        await run.bot.apply()
        run.client.renew_token.assert_awaited_once_with(RENEWED)
        assert run.runtime.bot_mode is run.mode and run.client.stops == 0
        run.manager.settings.min_free_bytes = 0
        await settled(run.mode.intake)
        assert run.manager.registry.list()[0].status is TransferStatus.COMPLETED
        await run.bot.apply()  # Nothing changed, so nothing reconnects.
        run.client.renew_token.assert_awaited_once()


async def test_a_failed_renewal_is_shown_and_started_again(tmp_path, monkeypatch):
    async with supervised(tmp_path, monkeypatch) as run:
        await run.bot.start()
        run.client.renew_token = AsyncMock(
            side_effect=AccessTokenExpiredError(request=None)
        )
        save_token(run, RENEWED)
        await run.bot.apply()
        run.runtime.retry_connections.assert_called_once_with(now=True)
        assert run.bot.status()["state"] == "credentials_revoked"
        await run.bot.start()
        assert run.bot.status()["state"] == "connected"
        assert len(run.client.handlers) == 1


async def test_a_different_bot_replaces_the_running_one(tmp_path, monkeypatch):
    async with supervised(tmp_path, monkeypatch) as run:
        await run.bot.start()
        old_client = run.client
        old_client.download_media = AsyncMock(side_effect=TimeoutError)
        await run.mode._file(old_client, old_client.source(1))
        await settled(run.mode.intake)
        [failed] = run.manager.registry.list()
        assert failed.as_dict()["is_retryable"] is True

        replacement = Mock(
            start=AsyncMock(),
            stop=AsyncMock(),
            started=True,
            access_problem=None,
            client=SimpleNamespace(
                connection_error=None,
                is_connected=True,
                display_name="New",
                username="new_bot",
            ),
        )
        run.created.append(replacement)
        save_token(run, OTHER)
        await run.bot.apply()
        assert old_client.stops == 1 and not old_client.is_connected
        assert run.runtime.bot_mode is replacement
        assert run.bot.status()["display_name"] == "New"
        assert failed.as_dict()["is_retryable"] is False


async def test_a_file_from_an_earlier_bot_must_be_sent_again(tmp_path, monkeypatch):
    async with supervised(tmp_path, monkeypatch) as run:
        run.client.download_media = AsyncMock(side_effect=TimeoutError)
        await run.bot.start()
        await run.mode._file(run.client, run.client.source(1))
        await settled(run.mode.intake)
        [failed] = run.manager.registry.list()
        run.client.name = "bot-mode-654321"
        view = failed.as_dict()
        assert view["is_retryable"] is False
        assert "sent to a different bot" in view["retry_help"]


async def test_saving_before_storage_is_ready_leaves_the_start_to_the_runtime(
    tmp_path, monkeypatch
):
    async with supervised(tmp_path, monkeypatch) as run:
        run.runtime.telegram_ready = False
        save_token(run, RENEWED)
        await run.bot.apply()
        assert run.runtime.bot_mode is None and run.client.starts == 0
        assert "verified the storage channel" in run.bot.status()["error"]


async def test_unknown_senders_never_reach_the_permission_check(tmp_path, monkeypatch):
    async with supervised(tmp_path, monkeypatch) as run:
        await run.bot.start()
        run.client.problem = RIGHTS
        await run.bot.check()
        run.client.storage_channel_problem = AsyncMock()
        stranger = FakeMessage(999)
        stranger.document = SimpleNamespace(file_name="x.bin", file_size=1)
        await run.mode._queue_file(run.client, stranger)
        run.client.storage_channel_problem.assert_not_awaited()
        assert "999" in stranger.replies[-1][0]
        await asyncio.sleep(0)


def turn(run, *, on):
    run.runtime.settings.managed_main_bot_enabled = on


async def test_turning_off_cancels_pending_imports_and_keeps_saved_files(
    tmp_path, monkeypatch
):
    async with supervised(tmp_path, monkeypatch) as run:
        await run.bot.start()
        await run.mode._file(run.client, run.client.source(1))
        await settled(run.mode.intake)
        receiving = asyncio.Event()

        async def download(message, *, file_name, progress):
            Path(file_name).write_bytes(b"part")
            receiving.set()
            await asyncio.Event().wait()

        run.client.download_media = download
        run.manager.registry._cancel_grace = 0.05
        await run.mode._file(run.client, run.client.source(2))
        await asyncio.wait_for(receiving.wait(), 3)
        await run.mode._file(run.client, run.client.source(3))
        assert run.bot.pending_imports == 2

        await run.bot.retire()
        assert run.client.is_connected  # Its settings still name this bot.
        late = run.client.source(4)
        await run.mode._file(run.client, late)
        assert "turned off or replaced" in late.replies[-1][0]
        turn(run, on=False)
        await run.bot.apply()

        states = {
            row.context["name"]: row.status.value for row in run.manager.registry.list()
        }
        assert states == {
            "1.bin": "completed",
            "2.bin": "cancelled",
            "3.bin": "cancelled",
        }
        staged = run.mode.settings.resolved_cache_dir / "bot-imports"
        assert list(staged.iterdir()) == []
        assert staging_usage(run.manager) == (0, 0)
        assert run.manager.store.statistics()["files"] == 1
        assert run.bot.pending_imports == 0
        assert run.runtime.bot_mode is None and not run.client.is_connected
        assert run.bot.status()["state"] == "off"
        assert "2 cancelled" in run.client.chats.texts()[-1]


async def test_an_off_bot_starts_only_after_it_is_turned_on(tmp_path, monkeypatch):
    async with supervised(tmp_path, monkeypatch) as run:
        turn(run, on=False)
        await run.bot.apply()
        assert build_bot_mode_client(run.runtime.settings) is None
        run.bot.detach()
        record = await run.manager.registry.create(
            "queued", total=1, context={"source_kind": "telegram"}
        )
        await run.manager.registry.update(record.id, status=TransferStatus.ERROR)
        assert "Turn on the Main Bot" in record.as_dict()["retry_help"]
        await run.bot.retire()  # Nothing is running, so nothing has to settle.
        turn(run, on=True)
        await run.bot.apply()
        assert run.bot.status()["state"] == "connected"


async def test_files_sent_while_the_bot_was_off_are_not_imported_later(
    tmp_path, monkeypatch
):
    async with supervised(tmp_path, monkeypatch) as run:
        settings = run.runtime.settings
        await run.bot.start()
        # After an ordinary start Telegram may deliver what was sent meanwhile.
        assert run.client.skipped == 0
        save_token(run, RENEWED)
        await run.bot.apply()
        assert run.client.skipped == 0  # Still the same bot.
        settings.managed_main_bot_enabled = False
        await run.bot.apply()
        run.created.append(run.mode)
        settings.managed_main_bot_enabled = True
        run.client.start = AsyncMock(side_effect=ConnectionError("synthetic outage"))
        await run.bot.apply()
        assert run.client.skipped == 1
        run.client.start = AsyncMock()
        await run.bot.start()  # The retry must not skip files sent since then.
        assert run.client.skipped == 1 and run.client.accepting


async def test_turning_off_cancels_every_waiting_import_before_the_running_one(
    tmp_path, monkeypatch
):
    async with supervised(tmp_path, monkeypatch) as run:
        entered, release = asyncio.Event(), asyncio.Event()

        async def held(message, *, file_name, progress):
            entered.set()
            await release.wait()

        run.client.download_media = held
        await run.bot.start()
        for identity in range(1, 31):
            await run.mode._file(run.client, run.client.source(identity))
        await asyncio.wait_for(entered.wait(), 5)
        cancel, refused = run.manager.cancel_job, 0

        async def flaky(identity):
            nonlocal refused
            if refused == 0:
                refused += 1
                raise ConnectionError("synthetic database outage")
            record = await cancel(identity)
            if record.task is not None:  # Only the running one downloads.
                release.set()
            return record

        monkeypatch.setattr(run.manager, "cancel_job", flaky)
        await asyncio.wait_for(run.bot.retire(), 10)
        rows = run.manager.registry.list()
        assert refused == 1 and len(rows) == 30
        assert {row.status for row in rows} == {TransferStatus.CANCELLED}
        assert len([row for row in rows if row.task is not None]) == 1
        assert staging_usage(run.manager)[0] == 0


async def test_allowed_users_change_reaches_an_open_transfers_page(
    tmp_path, monkeypatch
):
    async with supervised(tmp_path, monkeypatch) as run:
        run.client.download_media = AsyncMock(side_effect=OSError("synthetic"))
        await run.bot.start()
        await run.mode._file(run.client, run.client.source(1))
        await settled(run.mode.intake)
        registry = run.manager.registry
        [record] = registry.list()
        await asyncio.gather(record.task, return_exceptions=True)
        assert record.as_dict()["is_retryable"] is True
        cursor = registry.changes().cursor
        assert registry.changes(cursor).records == []
        await run.mode.folder_settings.remove_allowed_user(1)
        # The page asks only for changes, so this must count as one.
        changes = registry.changes(cursor)
        assert changes.records == [record]
        assert record.as_dict()["is_retryable"] is False
        await run.mode.folder_settings.set_allowed_user(AllowedUser(id=1))
        assert registry.changes(changes.cursor).records == [record]
        assert record.as_dict()["is_retryable"] is True


@pytest.mark.parametrize("after", ["switched", "off"])
async def test_a_received_file_can_still_upload_without_its_bot(
    tmp_path, monkeypatch, after
):
    async with supervised(tmp_path, monkeypatch) as run:
        await run.bot.start()
        upload = run.manager._upload_path
        run.manager._upload_path = AsyncMock(side_effect=OSError("channel paused"))
        await run.mode._file(run.client, run.client.source(1))
        await settled(run.mode.intake)
        [failed] = run.manager.registry.list()
        assert failed.status is TransferStatus.ERROR
        assert failed.context["kind"] == "upload"

        if after == "switched":
            save_token(run, OTHER)
            run.client.name = "bot-mode-654321"
        else:
            await run.bot.retire()
            turn(run, on=False)
            await run.bot.apply()
        assert failed.as_dict()["is_retryable"] is True
        run.manager._upload_path = upload
        await run.manager.retry_job(failed.id)
        await settled(run.mode.intake)
        assert failed.status is TransferStatus.COMPLETED
        assert run.manager.store.statistics()["files"] == 1


@pytest.mark.parametrize("after", ["switched", "off"])
async def test_cancelling_an_earlier_bots_sent_copy_ends_for_review(
    tmp_path, monkeypatch, after
):
    async with supervised(tmp_path, monkeypatch) as run:
        run.mode.folder_settings.value.encrypt = False
        await run.bot.start()
        source = run.client.source(1)
        source.copy = AsyncMock(side_effect=OSError("no answer"))
        await run.mode._file(run.client, source)
        await settled(run.mode.intake)
        [failed] = run.manager.registry.list()
        assert failed.context["send_started"] is True
        if after == "switched":
            save_token(run, OTHER)
            run.client.name = "bot-mode-654321"
        else:
            await run.bot.retire()
            turn(run, on=False)
            await run.bot.apply()
        # The owner's Cancel must not leave a job that never ends.
        await run.manager.registry.update(failed.id, status=TransferStatus.QUEUED)
        await run.manager.cancel_job(failed.id)
        await settled(run.mode.intake)
        assert failed.status is TransferStatus.ERROR


async def test_saving_and_refreshing_recover_a_bot_that_gave_up(tmp_path, monkeypatch):
    async with supervised(tmp_path, monkeypatch) as run:
        await run.bot.start()

        async def sign_in(_token):
            run.client.connection_error, run.client.is_connected = None, True

        run.client.renew_token = AsyncMock(side_effect=sign_in)
        for recover in (run.bot.apply, run.bot.check):
            run.client.is_connected = False
            run.client.connection_error = TelegramConnectionError(
                "Session ended.", "TELEGRAM_CREDENTIALS_REVOKED"
            )
            assert run.bot.status()["state"] == "credentials_revoked"
            await recover()
            assert run.bot.status()["state"] == "connected"
        assert run.client.renew_token.await_count == 2

        # Fixed permissions show as soon as the same token is saved again.
        run.client.problem = RIGHTS
        await run.bot.check()
        run.client.problem = None
        await run.bot.apply()
        assert run.bot.status()["state"] == "connected"

        # An ordinary outage already reconnects by itself.
        run.client.connection_error = TelegramConnectionError(
            "Offline.", "TELEGRAM_RECONNECTING"
        )
        before = run.client.renew_token.await_count
        await run.bot.apply()
        assert run.client.renew_token.await_count == before

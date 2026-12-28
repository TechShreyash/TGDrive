"""One progress message and one summary per chat, never affecting an import."""

import asyncio
import re
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon.errors import (
    ButtonUrlInvalidError,
    FloodWaitError,
    UserIsBlockedError,
)
from telethon.extensions import html as telegram_html

from tests.support.mongo_fixtures import register_test_backend
from tests.telegram.test_bot_intake import configured_intake, settled
from tests.telegram.test_bot_mode import FakeMessage, root_mode
from tests.transfers.test_multipart_transfers import dispose, registry_for
from tgdrive.settings.bot_settings import AllowedUser, BotUploadPreferences
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.telegram import bot_chat, bot_mode
from tgdrive.transfers.manager import TransferError
from tgdrive.transfers.tasks import TransferStatus

GB = 1024**3


@pytest.fixture(autouse=True)
def fast_chat(tmp_path, monkeypatch):
    backend = register_test_backend(monkeypatch, tmp_path)
    register_test_backend(monkeypatch, tmp_path / "data", backend)
    for name, value in {
        "TICK_SECONDS": 0.01,
        "SETTLE_SECONDS": 0.05,
        "MAX_SETTLE_SECONDS": 0.2,
        "EDIT_SECONDS": ((0.0, 0.0),),
        "RETRY_SECONDS": 0.02,
    }.items():
        monkeypatch.setattr(bot_chat, name, value)


@asynccontextmanager
async def running(tmp_path, *, encrypted=True):
    mode, manager, client = await configured_intake(tmp_path, encrypted=encrypted)
    mode.folder_settings.value = BotUploadPreferences(
        folder_path="/", encrypt=encrypted, site_url="https://drive.example"
    )
    # The uploads these tests hold never notice a cancellation themselves.
    manager.registry._cancel_grace = 0.05
    await mode.start()
    try:
        yield mode, manager, client
    finally:
        client.chats.before = None
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def until(
    condition, message: str | Callable[[], str] = "chat did not reach the state"
):
    try:
        async with asyncio.timeout(5):
            while not condition():  # noqa: ASYNC110 - bounded chat observation.
                await asyncio.sleep(0.005)
    except TimeoutError:
        detail = message() if callable(message) else message
        raise AssertionError(detail) from None


def summaries(client, chat=1):
    return [row for row in client.chats.visible(chat) if not row.silent]


async def summary(client, chat=1, count=1):
    await until(
        lambda: (
            len(summaries(client, chat)) == count
            and len(client.chats.visible(chat)) == count
        ),
        lambda: f"expected {count} summaries, got {client.chats.visible(chat)}",
    )
    return summaries(client, chat)[-1]


def labels(message):
    return [button.text for row in message.buttons or () for button in row]


async def tap(mode, message, label, *, chat=1, sender=None):
    """Press a chat button, by label or raw data, and return the shown answer."""
    data = label
    if isinstance(label, str):
        assert label in labels(message)
        data = next(
            button.type.data
            for row in message.buttons
            for button in row
            if button.text == label
        )
    answers = []

    async def answer(text):
        assert len(text) <= 200  # Telegram's limit for button answers.
        answers.append(text)

    await mode._button(
        mode.client,
        SimpleNamespace(
            chat_id=chat,
            sender_id=chat if sender is None else sender,
            message_id=message.id,
            data=data,
            answer=answer,
        ),
    )
    [text] = answers
    return text


def statuses(manager, chat=1):
    return sorted(
        row.status.value
        for row in manager.registry.list()
        if row.context["bot_source"]["chat_id"] == chat
    )


async def progress_with(client, label, chat=1):
    await until(
        lambda: any(label in labels(row) for row in client.chats.visible(chat)),
        lambda: f"no {label!r} button in {client.chats.visible(chat)}",
    )
    return next(row for row in client.chats.visible(chat) if label in labels(row))


def plain(text):
    return telegram_html.parse(text)[0]


def hold_uploads(manager, *, except_name=None):
    """Hold uploads after receipt so a test can observe unfinished imports."""
    entered, release = asyncio.Event(), asyncio.Event()

    async def upload(record, local_path, _destination, name, size):
        await manager.registry.update(record.id, phase="uploading", current=0)
        if name != except_name:
            entered.set()
            await release.wait()
        await asyncio.to_thread(local_path.unlink, missing_ok=True)
        await manager.registry.update(
            record.id, status=TransferStatus.COMPLETED, phase="completed", current=size
        )

    manager._upload_path = upload
    return entered, release


@pytest.mark.parametrize("encrypted", [False, True])
@pytest.mark.parametrize("failure", ["flood", "timeout", "blocked"])
async def test_failed_chat_messages_never_change_an_import(
    tmp_path, encrypted, failure
):
    errors = {
        "flood": FloodWaitError(request=None, capture=3600),
        "timeout": TimeoutError("chat timed out"),
        "blocked": UserIsBlockedError(request=None),
    }
    async with running(tmp_path, encrypted=encrypted) as (mode, manager, client):
        attempts = []

        def refuse(action, _chat):
            attempts.append(action)
            raise errors[failure]

        client.chats.before = refuse
        source = client.source(1)
        source.reply_text = AsyncMock(side_effect=errors[failure])
        await mode._file(mode.client, source)
        await settled(mode.intake)
        await until(lambda: attempts)
        record = manager.registry.list()[0]
        assert record.status is TransferStatus.COMPLETED
        assert record.context.get("bot_retry_at") is None
        assert len(manager.store.list_directory("/")) == 1
        source.reply_text.assert_not_awaited()

        await mode._file(mode.client, client.source(2))
        await settled(mode.intake)
        assert len(manager.store.list_directory("/")) == 2


async def test_an_import_does_not_wait_for_a_stalled_chat(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        stalled = asyncio.Event()

        async def stall():
            stalled.set()
            await asyncio.Event().wait()

        client.chats.before = lambda *_: stall()
        _, release = hold_uploads(manager)
        await mode._file(mode.client, client.source(1))
        await asyncio.wait_for(stalled.wait(), 5)
        release.set()
        await settled(mode.intake)
        assert manager.registry.list()[0].status is TransferStatus.COMPLETED


async def test_a_refused_file_is_still_reported_when_nothing_was_accepted(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        source = client.source(1, size=500)  # Above this drive's upload limit.
        await mode._file(mode.client, source)
        assert "Import not queued" in source.replies[-1][0]
        assert manager.registry.list() == []


async def test_one_reason_for_many_refused_files_is_told_twice_at_most(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(bot_mode, "_REFUSAL_SECONDS", 0.03)
    async with running(tmp_path) as (mode, _manager, client):
        sources = [client.source(identity, size=500) for identity in range(1, 21)]
        await asyncio.gather(*(mode._file(mode.client, row) for row in sources))
        replies = [text for row in sources for text, _ in row.replies]
        assert len(replies) == 1 and "Import not queued" in replies[0]
        await until(lambda: not mode._refusals)
        replies = [text for row in sources for text, _ in row.replies]
        assert len(replies) == 2 and "19 more files were not queued" in replies[1]
        assert all("exceeds the upload limit" in text for text in replies)

        # A later file with the same problem gets its own answer again.
        late = client.source(30, size=500)
        await mode._file(mode.client, late)
        assert "Import not queued" in late.replies[0][0]
        assert client.chats.history == []


async def test_a_full_transfer_list_is_explained(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        manager.registry._max_entries = 0
        source = client.source(1)
        await mode._file(mode.client, source)
        assert "There are too many active transfers" in source.replies[-1][0]


async def test_many_files_share_one_progress_message_then_one_summary(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        entered, release = hold_uploads(manager)
        for identity in (1, 2, 3):
            source = client.source(identity)
            await mode._file(mode.client, source)
            assert source.replies == []
        await asyncio.wait_for(entered.wait(), 5)
        await until(lambda: client.chats.visible())
        assert "Importing 3 files" in plain(client.chats.visible()[0].text)
        progress = client.chats.visible()[0]
        assert progress.silent
        assert labels(progress) == ["Open Transfers", "Cancel remaining"]
        assert progress.buttons[0][0].type.url == "https://drive.example/?view=activity"
        assert "Folder · My Files" in plain(progress.text)
        assert "Encryption · On" in plain(progress.text)

        await mode._file(mode.client, client.source(4))
        await until(lambda: "Importing 4 files" in client.chats.visible()[-1].text)
        assert len(client.chats.visible()) == 1

        release.set()
        result = await summary(client)
        assert "4 saved" in plain(result.text)
        assert "failed" not in plain(result.text)
        assert result.buttons[0][0].text == "Open in TGDrive"
        assert result.id == client.chats._next


async def test_one_small_file_gets_only_a_summary_with_its_name_and_size(tmp_path):
    async with running(tmp_path) as (mode, _manager, client):
        name = '<b>A & "notes"<b>.txt'
        await mode._file(mode.client, client.source(1, name=name))
        result = await summary(client)
        text, entities = telegram_html.parse(result.text)
        assert text.splitlines() == ["Saved ✓", name, "80 B · My Files"]
        assert [type(row).__name__ for row in entities or ()].count(
            "MessageEntityBold"
        ) == 1


async def test_percentage_never_drops_between_receiving_and_uploading(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        shown = asyncio.Event()

        async def pause(value, expected):
            await until(
                lambda: (
                    f"· {expected}%" in client.chats.visible()[-1].text
                    if client.chats.visible()
                    else False
                ),
                f"{value} bytes should show {expected}%: {client.chats.texts()[-3:]}",
            )

        async def download(message, *, file_name, progress):
            await progress(40, 80)
            await pause(40, 25)
            await asyncio.to_thread(Path(file_name).write_bytes, b"x" * 80)
            await progress(80, 80)
            await pause(80, 50)

        async def upload(record, local_path, destination, file_name, size):
            await manager.registry.update(record.id, phase="uploading", current=0)
            await asyncio.sleep(0.05)
            await manager.registry.update(record.id, current=60)
            await pause(60, 87)
            shown.set()
            local_path.unlink()
            await manager.registry.update(
                record.id, status=TransferStatus.COMPLETED, current=size
            )

        client.download_media, manager._upload_path = download, upload
        await mode._file(mode.client, client.source(1))
        await asyncio.wait_for(shown.wait(), 5)
        await summary(client)
        percents = [
            int(match[1])
            for text in client.chats.texts()
            if (match := re.search(r"· (\d+)%", text))
        ]
        assert percents == sorted(percents)
        # The size always describes the same share as the percentage.
        assert any(
            "20 of 80 B" in text and "25%" in text for text in client.chats.texts()
        )
        assert any(
            "40 of 80 B" in text and "50%" in text for text in client.chats.texts()
        )


async def test_unencrypted_files_count_in_full_when_they_finish(tmp_path):
    async with running(tmp_path, encrypted=False) as (mode, _manager, client):
        release = asyncio.Event()
        first, second = client.source(1), client.source(2)
        copy = second.copy

        async def held(*args, **kwargs):
            await release.wait()
            return await copy(*args, **kwargs)

        second.copy = held
        await mode._file(mode.client, first)
        await mode._file(mode.client, second)
        await until(lambda: any("50%" in text for text in client.chats.texts()))
        text = plain(client.chats.visible()[-1].text)
        assert "80 of 160 B" in text and "1 saved" in text
        assert "Encryption · Off" in text
        release.set()
        assert "2 saved" in (await summary(client)).text


async def test_time_left_uses_recent_throughput_and_hides_while_waiting(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        now = 1000.0
        assert mode.chats is not None
        mode.chats.clock = lambda: now
        entered, release = hold_uploads(manager)
        await mode._file(mode.client, client.source(1))
        await asyncio.wait_for(entered.wait(), 5)
        record = manager.registry.list()[0]
        record.total = 4 * GB

        async def at(seconds, current, **changes):
            nonlocal now
            now = 1000.0 + seconds
            await manager.registry.update(record.id, current=current, **changes)
            await asyncio.sleep(0.06)
            return plain(client.chats.visible()[-1].text)

        assert "left" not in await at(1, 0)
        assert "left" not in await at(4, GB // 2)  # Too little history to trust.
        # 1 GB uploaded in 9 seconds counts as half; 3 of 4 GB remain to upload.
        assert "2.5 of 4.0 GB · less than a minute left" in await at(10, GB)
        waiting = await at(20, GB, phase="waiting_for_telegram")
        assert "Waiting for Telegram" in waiting and "left" not in waiting
        # The first moments after a pause have no trustworthy rate yet.
        assert "left" not in await at(21, GB, phase="uploading")
        assert "about 5 min left" in await at(31, GB + GB // 10)
        release.set()


@pytest.mark.parametrize("cancel", [False, True])
async def test_waiting_for_server_space_is_explained(tmp_path, cancel):
    async with running(tmp_path) as (mode, manager, client):
        manager.settings.min_free_bytes = 2**60
        await mode._file(mode.client, client.source(1))
        await until(
            lambda: any("temporary storage" in text for text in client.chats.texts())
        )
        if cancel:
            await manager.cancel_job(manager.registry.list()[0].id)
        else:
            manager.settings.min_free_bytes = 0
        result = await summary(client)
        expected = "Import cancelled" if cancel else "Saved ✓"
        assert plain(result.text).startswith(expected)


async def test_progress_returns_to_the_bottom_after_a_newer_message(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        entered, release = hold_uploads(manager)
        await mode._file(mode.client, client.source(1))
        await asyncio.wait_for(entered.wait(), 5)
        await until(lambda: client.chats.visible())
        before = client.chats.visible()[0].id

        command = FakeMessage(1, text="/help")
        command.native = SimpleNamespace(chat_id=1)
        await mode._help(mode.client, command)
        await until(lambda: client.chats.visible()[-1].id != before)
        await until(lambda: len(client.chats.visible()) == 1)
        moved = client.chats.visible()[0]
        assert moved.id > before and moved.silent
        release.set()
        await summary(client)


async def test_a_burst_moves_progress_once(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        entered, release = hold_uploads(manager)
        await mode._file(mode.client, client.source(1))
        await asyncio.wait_for(entered.wait(), 5)
        await until(lambda: client.chats.visible())
        for identity in range(2, 12):
            await mode._file(mode.client, client.source(identity))
        await until(lambda: "Importing 11 files" in client.chats.visible()[-1].text)
        sent = [row for row in client.chats.history if row[0] == "send"]
        assert len(sent) == 2
        release.set()
        await summary(client)


async def test_a_deleted_progress_message_is_shown_again(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        entered, release = hold_uploads(manager)
        await mode._file(mode.client, client.source(1))
        await asyncio.wait_for(entered.wait(), 5)
        await until(lambda: client.chats.visible())
        client.chats.messages[1] = []
        await manager.registry.update(manager.registry.list()[0].id, current=40)
        await until(lambda: client.chats.visible())
        assert "Importing 1 file" in client.chats.visible()[0].text
        release.set()
        await summary(client)


async def test_missing_original_and_cancelled_files_reach_the_summary(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        entered, release = hold_uploads(manager)
        await mode._file(mode.client, client.source(1, name="kept.bin"))
        await asyncio.wait_for(entered.wait(), 5)
        await mode._file(mode.client, client.source(2, name="gone.bin"))
        await mode._file(mode.client, client.source(3, name="stopped.bin"))
        del client.sources[(1, 2)]
        stopped = next(
            row for row in manager.registry.list() if row.context["name"][0] == "s"
        )
        await manager.cancel_job(stopped.id)
        release.set()
        text = plain((await summary(client)).text)
        assert "1 saved · 1 failed · 1 cancelled" in text
        assert "original file is missing or changed. Send the file again." in text
        assert "• gone.bin" in text
        assert "stopped.bin" not in text and "kept.bin" not in text


async def test_summary_of_many_failures_fits_one_message(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        manager.settings.min_free_bytes = 2**60  # Hold the queue while filling it.
        for identity in range(1, 81):
            name = f"{identity:03d}-" + "&😀 long name" * 12 + ".bin"
            await mode._file(mode.client, client.source(identity, name=name))
            del client.sources[(1, identity)]
        manager.settings.min_free_bytes = 0
        result = await summary(client)
        text = plain(result.text)
        assert len(text.encode("utf-16-le")) // 2 <= 4096
        listed = text.count("\n• ")
        assert listed > 10 and "80 failed" in text
        assert f"see {80 - listed} more" in text
        assert [row.text for row in result.buttons[0]] == [
            "Open in TGDrive",
            "Open Transfers",
        ]


async def test_website_retry_joins_the_chat_again(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        download = client.download_media
        client.download_media = AsyncMock(side_effect=TimeoutError("deadline"))
        await mode._file(mode.client, client.source(1))
        failed = plain((await summary(client)).text)
        assert failed.startswith("Import failed")
        assert "Telegram timed out. Try again." in failed

        client.download_media = download
        await manager.retry_job(manager.registry.list()[0].id)
        assert plain((await summary(client, count=2)).text).startswith("Saved ✓")


async def test_chats_are_separate_and_one_limit_does_not_hold_the_other(tmp_path):
    async with running(tmp_path) as (mode, manager, client):

        def limit(_action, chat):
            if chat == 1:
                raise FloodWaitError(request=None, capture=3600)

        client.chats.before = limit
        await mode._file(mode.client, client.source(1, name="mine.bin"))
        await mode._file(mode.client, client.source(2, chat=2, name="yours.bin"))
        result = await summary(client, chat=2)
        assert "yours.bin" in result.text and "mine.bin" not in result.text
        assert client.chats.visible(1) == []
        assert len(manager.store.list_directory("/")) == 2


@pytest.mark.parametrize("files", [1, 3])
async def test_restart_replaces_progress_with_the_files_to_send_again(tmp_path, files):
    mode, manager, client = await configured_intake(tmp_path)
    try:
        await mode.start()
        entered, release = hold_uploads(manager, except_name="saved.bin")
        await mode._file(mode.client, client.source(9, name="saved.bin"))
        if files == 1:
            await summary(client)
            client.chats.messages[1] = []
        for identity in range(1, files + 1):
            await mode._file(
                mode.client, client.source(identity, name=f"lost-{identity}")
            )
        await asyncio.wait_for(entered.wait(), 5)
        await until(
            lambda: any(
                row.silent and f"Importing {4 if files == 3 else 1} file" in row.text
                for row in client.chats.visible()
            )
        )
        if files == 3:
            await until(lambda: "1 saved" in client.chats.visible()[-1].text)
        old = client.chats.visible()[-1].id
        await manager.close()
        await mode.stop()
        assert client.chats.visible()[-1].id == old  # Shutdown is not a result.

        manager.registry.close()
        manager.registry = registry_for(tmp_path)
        replacement = root_mode(
            client=client,
            settings=manager.settings,
            store=manager.store,
            transfers=manager,
        )
        await manager.recover()
        await replacement.start()
        try:
            text = plain((await summary(client)).text)
            assert old not in {row.id for row in client.chats.visible()}
            assert "again. TGDrive restarted before" in text
            assert all(f"lost-{n}" in text for n in range(1, files + 1))
            if files > 1:
                assert "1 saved · 3 failed" in text
            assert "saved.bin" not in text
            assert client.downloads.count(9) == 1
        finally:
            await manager.close()
            await replacement.stop()

        # The summary is sent once, not after every later restart.
        manager.registry.close()
        manager.registry = registry_for(tmp_path)
        again = root_mode(
            client=client,
            settings=manager.settings,
            store=manager.store,
            transfers=manager,
        )
        await manager.recover()
        await again.start()
        await asyncio.sleep(0.15)
        assert len(client.chats.visible()) == 1
        await again.stop()
        release.set()
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def restarted(tmp_path, manager, client):
    """A new process with the same database, Telegram account and chat."""
    manager.registry.close()
    manager.registry = registry_for(tmp_path)
    mode = root_mode(
        client=client,
        settings=manager.settings,
        store=manager.store,
        transfers=manager,
    )
    await manager.recover()
    await mode.start()
    return mode


async def test_a_lost_reply_never_leaves_two_progress_messages(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        _, release = hold_uploads(manager)
        lost = 0

        async def lose(_identity):
            nonlocal lost
            lost += 1
            if lost == 1:
                raise TimeoutError("synthetic lost reply")

        client.chats.after = lose
        chats = mode.chats
        assert chats is not None
        await mode._file(mode.client, client.source(1))
        await until(lambda: chats._chats[1].message_id is not None)
        assert len(client.chats.visible()) == 1 and lost == 1
        # Its text may be older than the last request, so it is brought up to date.
        await until(lambda: "· 50%" in client.chats.visible()[0].text)

        # The same applies to a summary: the sender is notified once.
        lost = 0
        release.set()
        await summary(client)
        await until(lambda: not chats._chats)
        assert len(client.chats.visible()) == 1 and lost == 1


async def test_a_progress_message_sent_during_a_crash_is_still_removed(tmp_path):
    mode, manager, client = await configured_intake(tmp_path)
    replacement = None
    try:
        await mode.start()
        hold_uploads(manager)

        async def crash(_identity):
            # Telegram stored the message, but this process never learns its ID.
            await asyncio.Event().wait()

        client.chats.after = crash
        await mode._file(mode.client, client.source(1, name="lost.bin"))
        await until(lambda: client.chats.visible())
        [orphan] = client.chats.visible()
        assert mode.chats is not None
        sending = mode.chats._chats[1].task
        assert sending is not None
        sending.cancel()
        await manager.close()
        await mode.stop()
        client.chats.after = None
        replacement = await restarted(tmp_path, manager, client)
        text = plain((await summary(client)).text)
        assert "lost.bin" in text and "Send this file again" in text
        assert orphan.id not in {row.id for row in client.chats.visible()}
    finally:
        await manager.close()
        if replacement is not None:
            await replacement.stop()
        await dispose(manager)


async def test_imports_from_before_an_update_are_reported_after_it(tmp_path):
    """Earlier versions saved the import, but nothing about its chat."""
    mode, manager, client = await configured_intake(tmp_path)
    replacement = again = None
    try:
        for chat, identity in ((1, 1), (1, 2), (2, 3)):
            source = client.source(identity, chat=chat, name=f"file-{identity}")
            await mode._file(mode.client, source)
        await manager.registry.cancel(mode._operation_id(client.source(2))[:32])
        await manager.close()
        await mode.stop()
        assert client.chats.history == []
        replacement = await restarted(tmp_path, manager, client)
        first = plain((await summary(client)).text)
        assert "file-1" in first and "Send this file again" in first
        assert "file-2" not in first  # It had already ended.
        assert "file-3" in plain((await summary(client, chat=2)).text)
        await manager.close()
        await replacement.stop()
        again = await restarted(tmp_path, manager, client)
        await asyncio.sleep(0.15)
        assert len(client.chats.visible()) == len(client.chats.visible(2)) == 1
    finally:
        await manager.close()
        for item in (replacement, again):
            if item is not None:
                await item.stop()
        await dispose(manager)


async def test_a_message_delivered_twice_is_not_answered_again(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        source = client.source(1)
        await mode._file(mode.client, source)
        await summary(client)
        await mode._file(mode.client, source)
        await asyncio.sleep(0.15)
        assert source.replies == [] and len(client.chats.visible()) == 1
        assert client.downloads == [1] and len(manager.registry.list()) == 1


async def test_a_refused_website_address_only_removes_the_link_buttons(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        mode.folder_settings.value = BotUploadPreferences(
            folder_path="/", site_url="http://localhost:8080"
        )
        send, edit = client.send_chat, client.edit_chat

        def check(buttons):
            for button in (item for row in buttons or () for item in row):
                if "localhost" in getattr(button.type, "url", ""):
                    raise ButtonUrlInvalidError(request=None)

        async def send_chat(chat_id, text, *, buttons=None, **options):
            check(buttons)
            return await send(chat_id, text, buttons=buttons, **options)

        async def edit_chat(chat_id, message_id, text, *, buttons=None):
            check(buttons)
            await edit(chat_id, message_id, text, buttons=buttons)

        client.send_chat, client.edit_chat = send_chat, edit_chat
        _, release = hold_uploads(manager)
        await mode._file(mode.client, client.source(1))
        progress = await progress_with(client, "Cancel remaining")
        assert labels(progress) == ["Cancel remaining"]
        release.set()
        assert "Saved ✓" in (await summary(client)).text
        mode.folder_settings.value = BotUploadPreferences(
            folder_path="/", site_url="https://drive.example"
        )
        await mode._file(mode.client, client.source(2))
        assert labels(await summary(client, count=2)) == ["Open in TGDrive"]


async def test_edits_are_spaced_out_and_pause_when_telegram_asks(tmp_path, monkeypatch):
    monkeypatch.setattr(bot_chat, "EDIT_SECONDS", ((60.0, 10.0), (0.0, 5.0)))
    async with running(tmp_path) as (mode, manager, client):
        now = 1000.0
        assert mode.chats is not None
        mode.chats.clock = lambda: now
        entered, release = hold_uploads(manager)
        await mode._file(mode.client, client.source(1))
        await asyncio.wait_for(entered.wait(), 5)
        record = manager.registry.list()[0]
        limited = False

        def limit(action, _chat):
            nonlocal limited
            if action == "edit" and limited:
                limited = False
                raise FloodWaitError(request=None, capture=30)

        client.chats.before = limit

        async def at(seconds, current):
            nonlocal now
            now = 1000.0 + seconds
            await manager.registry.update(record.id, current=current)
            await asyncio.sleep(0.06)
            return client.chats.visible()[-1].text

        assert "· 50%" in await at(1, 0)
        assert "· 50%" in await at(4, 40)  # Too soon for another edit.
        assert "· 75%" in await at(7, 40)
        limited = True
        assert "· 75%" in await at(13, 60)
        assert not limited
        assert "· 75%" in await at(40, 60)  # Telegram's pause is not over.
        assert "· 87%" in await at(45, 60)
        # The rate limit doubled the time between edits, and long batches slow down.
        assert "· 87%" in await at(54, 70)
        assert "· 93%" in await at(56, 70)
        assert "· 93%" in await at(75, 78)
        assert "· 98%" in await at(77, 78)
        release.set()


async def test_unknown_size_shows_counts_without_a_percentage(tmp_path):
    async with running(tmp_path, encrypted=False) as (mode, _manager, client):
        release = asyncio.Event()
        source = client.source(1, size=0)
        copy = source.copy

        async def held(*args, **kwargs):
            await release.wait()
            return await copy(*args, **kwargs)

        source.copy = held
        await mode._file(mode.client, source)
        await until(lambda: client.chats.visible())
        text = plain(client.chats.visible()[0].text)
        assert text.startswith("Importing 1 file\n0 saved\n") and "%" not in text
        release.set()
        assert plain((await summary(client)).text).startswith("Saved ✓\n1.bin\n")


async def test_summary_opens_the_folder_and_escapes_its_name(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        name = "<i>Inbox & reports<i>"
        folder = manager.store.create_folder("/", name)
        mode.folder_settings.value = BotUploadPreferences(
            folder_path=f"/{folder['id']}", site_url="https://drive.example"
        )
        await mode._file(mode.client, client.source(1))
        result = await summary(client)
        text, entities = telegram_html.parse(result.text)
        assert f"My Files / {name}" in text
        assert not any(
            type(row).__name__ == "MessageEntityItalic" for row in entities or ()
        )
        [[button]] = result.buttons
        assert button.text == "Open in TGDrive"
        assert button.type.url == f"https://drive.example/?path=%2F{folder['id']}"


async def test_failure_reasons_are_escaped(tmp_path):
    async with running(tmp_path) as (mode, _manager, client):
        detail = '<a href="https://unexpected.example">repair & retry</a>'
        client.download_media = AsyncMock(side_effect=TransferError(detail))
        await mode._file(mode.client, client.source(1))
        text, entities = telegram_html.parse((await summary(client)).text)
        assert detail in text
        assert not any(
            type(row).__name__ == "MessageEntityTextUrl" for row in entities or ()
        )


async def test_chat_still_works_while_its_state_cannot_be_saved(tmp_path, monkeypatch):
    async with running(tmp_path) as (mode, manager, client):
        backend = mode.folder_settings.runtime.mongo
        write = backend.write

        def refuse(collection, *args, **kwargs):
            if collection is backend.db.bot_chats:
                raise DatabaseUnavailable("synthetic outage")
            return write(collection, *args, **kwargs)

        monkeypatch.setattr(backend, "write", refuse)
        _, release = hold_uploads(manager)
        await mode._file(mode.client, client.source(1))
        await until(lambda: client.chats.visible())
        release.set()
        assert "Saved ✓" in (await summary(client)).text


async def test_stopping_right_after_a_progress_message_still_replaces_it(
    tmp_path, monkeypatch
):
    mode, manager, client = await configured_intake(tmp_path)
    backend = mode.folder_settings.runtime.mongo
    write = backend.write

    def slow(collection, *args, **kwargs):
        if collection is backend.db.bot_chats:
            time.sleep(0.1)
        return write(collection, *args, **kwargs)

    monkeypatch.setattr(backend, "write", slow)
    replacement = None
    try:
        await mode.start()
        hold_uploads(manager)
        await mode._file(mode.client, client.source(1))
        await until(lambda: client.chats.visible())
        [progress] = client.chats.visible()
        await mode.stop()
        await manager.close()
        manager.registry.close()
        manager.registry = registry_for(tmp_path)
        replacement = root_mode(
            client=client,
            settings=manager.settings,
            store=manager.store,
            transfers=manager,
        )
        await manager.recover()
        await replacement.start()
        assert (await summary(client)).id != progress.id
    finally:
        await manager.close()
        if replacement is not None:
            await replacement.stop()
        await dispose(manager)


async def test_stuck_chat_message_does_not_hold_up_shutdown(tmp_path, monkeypatch):
    monkeypatch.setattr(bot_chat, "STOP_SECONDS", 0.05, raising=False)
    async with running(tmp_path) as (mode, manager, client):
        sending = asyncio.Event()

        async def stuck(*_args, **_kwargs):
            sending.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(client, "send_chat", stuck)
        hold_uploads(manager)
        await mode._file(mode.client, client.source(1))
        await asyncio.wait_for(sending.wait(), 5)
        async with asyncio.timeout(2):
            assert mode.chats is not None
            await mode.chats.stop()


async def test_lost_connection_does_not_abandon_an_old_progress_message(
    tmp_path, monkeypatch
):
    async with running(tmp_path) as (mode, manager, client):
        _, release = hold_uploads(manager)
        await mode._file(mode.client, client.source(1))
        await until(lambda: client.chats.visible())
        [progress] = client.chats.visible()
        delete, edit = client.delete_messages, client.edit_chat
        attempts = 0

        async def disconnected(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts <= 2:
                raise ConnectionError("synthetic disconnect")
            await delete(*args, **kwargs)

        async def edit_chat(*args, **kwargs):
            if attempts:
                raise ConnectionError("synthetic disconnect")
            await edit(*args, **kwargs)

        monkeypatch.setattr(client, "delete_messages", disconnected)
        monkeypatch.setattr(client, "edit_chat", edit_chat)
        release.set()
        assert (await summary(client)).id != progress.id
        assert attempts == 3


async def test_cancel_remaining_asks_first_and_keeps_saved_files(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        entered, _ = hold_uploads(manager, except_name="saved.bin")
        await mode._file(mode.client, client.source(1, name="saved.bin"))
        await summary(client)
        await mode._file(mode.client, client.source(9, chat=2))
        for identity in (2, 3, 4):
            await mode._file(mode.client, client.source(identity))
        await asyncio.wait_for(entered.wait(), 5)
        progress = await progress_with(client, "Cancel remaining")
        assert await tap(mode, progress, "Cancel remaining") == (
            "Confirm to cancel 3 imports."
        )
        question = await progress_with(client, "Cancel 3 files")
        assert "Cancel 3 files? Files already saved stay in your drive." in plain(
            question.text
        )
        assert "cancelled" not in statuses(manager)

        # Changing your mind restores the ordinary progress message.
        assert await tap(mode, question, "Keep importing") == "Your imports continue."
        progress = await progress_with(client, "Cancel remaining")
        assert "Cancel 3 files?" not in plain(progress.text)

        await tap(mode, progress, "Cancel remaining")
        question = await progress_with(client, "Cancel 3 files")
        assert (await tap(mode, question, "Cancel 3 files")).startswith(
            "Cancelling 3 imports."
        )
        assert "3 cancelled" in plain((await summary(client, count=2)).text)
        assert statuses(manager) == ["cancelled"] * 3 + ["completed"]
        assert statuses(manager, chat=2) != ["cancelled"]
        # The finished message's buttons stay harmless.
        for data in (bot_chat.CANCEL, bot_chat.CANCEL_ALL, bot_chat.KEEP):
            assert await tap(mode, question, data) == "Nothing is left to cancel."


async def test_one_import_is_cancelled_without_a_question(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        hold_uploads(manager)
        await mode._file(mode.client, client.source(1))
        progress = await progress_with(client, "Cancel remaining")
        assert (await tap(mode, progress, "Cancel remaining")).startswith(
            "Cancelling 1 import."
        )
        assert plain((await summary(client)).text).startswith("Import cancelled")


@pytest.mark.parametrize("files", [1, 2])
async def test_cancel_reply_to_the_progress_message_works_like_its_button(
    tmp_path, files
):
    async with running(tmp_path) as (mode, manager, client):
        hold_uploads(manager)
        for identity in range(1, files + 1):
            await mode._file(mode.client, client.source(identity))
        await until(
            lambda: any(
                f"Importing {files} file" in row.text for row in client.chats.visible()
            )
        )
        [progress] = client.chats.visible()
        command = FakeMessage(1, text="/cancel")
        command.native = SimpleNamespace(chat_id=1, reply_to_msg_id=progress.id)
        await mode._cancel(mode.client, command)
        if files == 1:
            assert command.replies[0][0].startswith("Cancelling 1 import.")
        else:
            question = await progress_with(client, "Cancel 2 files")
            assert question.id != progress.id  # Below the command, in view.
            assert command.replies == []
            await tap(mode, question, "Cancel 2 files")
        await summary(client)
        assert statuses(manager) == ["cancelled"] * files


async def test_an_expired_question_is_asked_again(tmp_path, monkeypatch):
    async with running(tmp_path) as (mode, manager, client):
        hold_uploads(manager)
        for identity in (1, 2):
            await mode._file(mode.client, client.source(identity))
        await until(
            lambda: any("Importing 2" in row.text for row in client.chats.visible())
        )
        await tap(mode, client.chats.visible()[-1], "Cancel remaining")
        question = await progress_with(client, "Cancel 2 files")
        # A press which arrives after the question lapsed only asks again.
        assert mode.chats is not None
        mode.chats._chats[1].confirm_until = 0
        assert (await tap(mode, question, "Cancel 2 files")).startswith("Confirm")
        assert "cancelled" not in statuses(manager)


async def test_buttons_refuse_other_chats_and_removed_users(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        hold_uploads(manager)
        await mode._file(mode.client, client.source(1))
        progress = await progress_with(client, "Cancel remaining")
        refused = "Only Allowed Users can use these buttons."
        assert await tap(mode, progress, "Cancel remaining", sender=2) == refused
        assert await tap(mode, progress, "Cancel remaining", chat=2) == (
            "Nothing is left to cancel."
        )
        await mode.folder_settings.remove_allowed_user(1)
        assert await tap(mode, progress, "Cancel remaining") == refused
        assert "cancelled" not in statuses(manager)
        await mode.folder_settings.set_allowed_user(AllowedUser(id=1))
        assert await tap(mode, progress, b"unknown") == "This button no longer works."
        assert "cancelled" not in statuses(manager)


async def test_retry_failed_retries_only_what_can_work(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        manager.settings.min_free_bytes = 2**60  # Hold the queue while filling it.
        for identity, name in enumerate(("slow.bin", "gone.bin", "late.bin"), 1):
            await mode._file(mode.client, client.source(identity, name=name))
        del client.sources[(1, 2)]
        download = client.download_media
        client.download_media = AsyncMock(side_effect=TimeoutError("deadline"))
        manager.settings.min_free_bytes = 0
        result = await summary(client)
        assert labels(result) == ["Open in TGDrive", "Open Transfers", "Retry failed"]

        client.download_media = download
        _, release = hold_uploads(manager)
        assert await tap(mode, result, "Retry failed") == "Retrying 2 imports."
        progress = await progress_with(client, "Cancel remaining")
        assert "Importing 2 files" in plain(progress.text)
        assert (await tap(mode, result, "Retry failed")).startswith(
            "No failed import can be retried now."
        )
        release.set()
        final = await summary(client, count=2)
        assert "2 saved" in plain(final.text)
        assert "Retry failed" not in labels(final)
        gone = next(
            row for row in manager.registry.list() if row.context["name"] == "gone.bin"
        )
        assert gone.as_dict()["is_retryable"] is False
        with pytest.raises(ValueError, match="Send the file again"):
            await manager.retry_job(gone.id)


async def test_a_summary_without_a_possible_retry_has_no_button(tmp_path):
    async with running(tmp_path) as (mode, _manager, client):
        source = client.source(1)
        client.sources.clear()
        await mode._file(mode.client, source)
        assert labels(await summary(client)) == ["Open in TGDrive", "Open Transfers"]


async def test_removed_sender_cannot_retry_until_added_again(tmp_path):
    async with running(tmp_path) as (mode, manager, client):
        client.download_media = AsyncMock(side_effect=TimeoutError("deadline"))
        await mode._file(mode.client, client.source(1))
        await summary(client)
        [record] = manager.registry.list()
        assert record.as_dict()["is_retryable"] is True
        assert "retry_help" not in record.as_dict()
        await mode.folder_settings.remove_allowed_user(1)
        view = record.as_dict()
        assert view["is_retryable"] is False
        assert "Then send the file again." in view["retry_help"]
        with pytest.raises(ValueError, match="no longer an Allowed User"):
            await manager.retry_job(record.id)
        await mode.folder_settings.set_allowed_user(AllowedUser(id=1))
        assert record.as_dict()["is_retryable"] is True


@pytest.mark.parametrize("failure", [None, OSError("synthetic")])
async def test_the_command_menu_is_published_without_affecting_startup(
    tmp_path, failure
):
    mode, manager, client = await configured_intake(tmp_path)
    publish = AsyncMock(side_effect=failure)
    client.set_commands = publish
    try:
        await mode.start()
        await until(lambda: publish.await_count)
        [commands] = publish.await_args_list[0].args
        assert [name for name, _ in commands] == [
            "current_folder",
            "set_folder",
            "cancel",
            "help",
        ]
        await mode._file(mode.client, client.source(1))
        assert plain((await summary(client)).text).startswith("Saved")
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)

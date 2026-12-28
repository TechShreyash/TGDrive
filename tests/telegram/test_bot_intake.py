"""Sequential bot intake reuses durable jobs and their cancellation owner."""

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import types
from telethon.errors import ChatForwardsRestrictedError

from tests.media.test_pooled_media import account
from tests.media.test_telegram_cache import message
from tests.support.bot_chats import ChatLog
from tests.support.mongo_fixtures import register_test_backend
from tests.telegram.test_bot_mode import (
    FakeLifecycleClient,
    FakeMessage,
    root_mode,
    settings,
)
from tests.transfers.test_multipart_transfers import dispose, manager_for, registry_for
from tgdrive.settings.bot_settings import (
    AllowedUser,
    BotUploadChange,
    BotUploadPreferences,
)
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.telegram.bot_intake import BotIntake
from tgdrive.transfers.background import BackgroundAdmission
from tgdrive.transfers.staging import staging_usage
from tgdrive.transfers.tasks import TransferStatus


@pytest.fixture(autouse=True)
def mongo_backend(tmp_path, monkeypatch):
    backend = register_test_backend(monkeypatch, tmp_path)
    return register_test_backend(monkeypatch, tmp_path / "data", backend)


async def test_batch_has_one_full_pipeline_and_pending_cancel_is_immediate(tmp_path):
    manager, _ = await manager_for(tmp_path)
    entered, finish = asyncio.Event(), asyncio.Event()
    started = []
    active = peak = 0

    async def process(record):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        started.append(record.id)
        await manager.registry.update(record.id, status=TransferStatus.RUNNING)
        # Receiving is finished; publishing must still hold the intake worker.
        record.context["kind"] = "upload"
        await manager.registry.persist(record)
        entered.set()
        await finish.wait()
        await manager.registry.update(record.id, status=TransferStatus.COMPLETED)
        active -= 1

    queue = BotIntake(manager, process, AsyncMock(return_value=True))
    try:
        records = [
            await queue.submit(
                f"{index:032x}",
                80,
                {
                    "kind": "receiving",
                    "bot_source": {"message_id": index + 1},
                    "staging_size": 0,
                },
            )
            for index in range(50)
        ]
        replay = await queue.submit(records[0].id, 80, records[0].context)
        assert replay is records[0]
        queue.start()
        await asyncio.wait_for(entered.wait(), 2)
        assert len(started) == 1
        assert sum(row.task is not None for row in records) == 1
        cancelled = await manager.cancel_job(records[1].id)
        assert cancelled.status is TransferStatus.CANCELLED
        assert records[1].id not in started
        finish.set()
        async with asyncio.timeout(5):
            while queue.pending():  # noqa: ASYNC110 - bounded journal observation.
                await asyncio.sleep(0.01)
        assert len(started) == 49
        assert peak == 1
    finally:
        finish.set()
        await manager.close()
        await queue.stop()
        await dispose(manager)


class IntakeClient(FakeLifecycleClient):
    name = "bot-mode-123456"

    def __init__(self):
        super().__init__()
        self.sources = {}
        self.downloads = []
        self.copies = []
        self.get_messages = AsyncMock(side_effect=self.lookup)
        self.chats = ChatLog()

    async def send_chat(self, chat_id, text, *, random_id, buttons=None, silent=False):
        return await self.chats.send(chat_id, text, buttons, silent, random_id)

    async def edit_chat(self, chat_id, message_id, text, *, buttons=None):
        await self.chats.edit(chat_id, message_id, text, buttons)

    async def delete_messages(self, channel, message_id):
        if channel > 0:
            await self.chats.delete(channel, message_id)
        else:
            await super().delete_messages(channel, message_id)

    async def lookup(self, channel, *, message_ids):
        return self.sources.get((channel, message_ids))

    async def download_media(self, message, *, file_name, progress):
        self.downloads.append(message.id)
        data = b"x" * message.document.file_size
        await asyncio.to_thread(Path(file_name).write_bytes, data)
        await progress(len(data), len(data))

    def source(self, identity, size=80, *, chat=1, name=None):
        name = name or f"{identity}.bin"
        message = FakeMessage(chat)
        message.id = identity
        message.document = SimpleNamespace(file_name=name, file_size=size)
        message.native = SimpleNamespace(
            chat_id=chat, document=SimpleNamespace(id=100 + identity)
        )
        copied = SimpleNamespace(
            id=1000 + identity,
            document=SimpleNamespace(file_name=name, file_size=size),
        )

        async def copy(*args, **kwargs):
            self.copies.append(identity)
            self.sources[(-1001234567890, copied.id)] = copied
            return copied

        message.copy = copy
        self.sources[(chat, identity)] = message
        return message


async def configured_intake(tmp_path, *, encrypted=True, backend=None):
    manager, _ = await manager_for(tmp_path, backend=backend)
    configured = settings(tmp_path).model_copy(
        update={
            "max_file_size": 100,
            "staging_budget_bytes": 100,
            "min_free_bytes": 0,
        }
    )
    manager.settings = configured
    client = IntakeClient()
    mode = root_mode(
        client=client, settings=configured, store=manager.store, transfers=manager
    )
    mode.folder_settings.value = BotUploadPreferences(
        folder_path="/", encrypt=encrypted
    )
    return mode, manager, client


async def settled(queue):
    async with asyncio.timeout(5):
        while queue.pending():  # noqa: ASYNC110 - bounded journal observation.
            await asyncio.sleep(0.01)


async def test_queued_private_document_uses_main_bot_block_reader(
    tmp_path, monkeypatch
):
    mode, manager, client = await configured_intake(tmp_path)
    payload = b"private document"
    source = client.source(1, size=len(payload))
    document = message(1, len(payload))
    monkeypatch.setattr(
        source,
        "native",
        types.Message(
            id=source.id,
            peer_id=types.PeerUser(1),
            date=document.date,
            message="",
            media=document.media,
        ),
    )
    reader = account(client.name, payload)
    monkeypatch.setattr(client, "stream_media", reader.stream_media, raising=False)

    async def upload(record, local_path, _destination, _file_name, size):
        assert size == len(payload)
        assert local_path.read_bytes() == payload
        assert local_path.stat().st_mode & 0o777 == 0o600
        local_path.unlink()
        await manager.registry.update(record.id, status=TransferStatus.COMPLETED)

    monkeypatch.setattr(manager, "_upload_path", upload)
    try:
        await mode.start()
        await mode._file(mode.client, source)
        assert mode.intake is not None
        await settled(mode.intake)
        record = manager.registry.list()[0]
        assert record.status is TransferStatus.COMPLETED
        assert reader.native.requests
        assert client.downloads == []
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


@pytest.mark.parametrize("encrypted", [False, True])
async def test_live_entry_serializes_full_pipeline_and_keeps_only_active_claim(
    tmp_path, encrypted
):
    mode, manager, client = await configured_intake(tmp_path, encrypted=encrypted)
    entered, release = asyncio.Event(), asyncio.Event()
    first, second = client.source(1), client.source(2)
    if encrypted:

        async def protect(revision):
            entered.set()
            await release.wait()
            return revision

        manager._ensure_backup = protect
    else:
        copy = first.copy

        async def protected_copy(*args, **kwargs):
            entered.set()
            await release.wait()
            return await copy(*args, **kwargs)

        first.copy = protected_copy
    try:
        await mode.start()
        await mode._file(mode.client, first)
        await mode._file(mode.client, second)
        await asyncio.wait_for(entered.wait(), 3)
        assert mode.intake is not None
        assert len(mode.intake.pending()) == 2
        assert all(
            row.context["bot_encrypt"] is encrypted for row in mode.intake.pending()
        )
        assert staging_usage(manager)[0] <= 80
        assert client.downloads == ([1] if encrypted else [])
        assert client.copies == []
        release.set()
        await settled(mode.intake)
        assert client.downloads == ([1, 2] if encrypted else [])
        assert client.copies == ([] if encrypted else [1, 2])
        assert len(manager.store.list_directory("/")) == 2
        assert all(
            row.status is TransferStatus.COMPLETED for row in manager.registry.list()
        )
        # Terminal status can precede staged-file removal by a disk worker.
        await asyncio.gather(*(row.task for row in manager.registry.list() if row.task))
        assert staging_usage(manager) == (0, 0)
    finally:
        release.set()
        await manager.close()
        await mode.stop()
        await dispose(manager)


@pytest.mark.parametrize("stage", ["queued", "receiving", "published", "legacy retry"])
async def test_restarted_bot_intake_fails_and_a_new_message_imports(tmp_path, stage):
    mode, manager, client = await configured_intake(tmp_path)
    source = client.source(1)
    try:
        await mode._file(mode.client, source)
        record = manager.registry.list()[0]
        path = Path(record.context["local_path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"partial")
        poster = path.with_name(path.name + ".poster.jpg")
        poster.write_bytes(b"poster")
        unowned = path.parent / "keep.part"
        unowned.write_bytes(b"keep")
        record.context.update(staging_size=40, staging_written=7)
        saved = None
        if stage == "published":
            saved = manager.store.add_file("/", "kept.bin", 88, 8)
            record.context.update(kind="upload", metadata_committed=True)
        if stage == "legacy retry":
            record.context.update(kind="upload", restart_retryable=True)
        status = {
            "queued": TransferStatus.QUEUED,
            "legacy retry": TransferStatus.ERROR,
        }.get(stage, TransferStatus.RUNNING)
        await manager.registry.update(record.id, status=status, phase=stage)
        await manager.close()
        await mode.stop()
        manager.registry.close()
        manager.registry = registry_for(tmp_path)
        replacement = root_mode(
            client=client,
            settings=manager.settings,
            store=manager.store,
            transfers=manager,
        )
        replacement.folder_settings.value = mode.folder_settings.value
        await manager.recover()
        await replacement.start()
        try:
            old = manager.registry.get(record.id)
            assert old.status is TransferStatus.ERROR
            assert old.as_dict()["phase"] == "interrupted"
            assert old.as_dict()["interrupted_upload_recovery"] == "start_again"
            assert old.error and "Send the file again" in old.error
            assert old.task is None
            assert client.downloads == []
            assert not path.exists() and not poster.exists()
            assert unowned.read_bytes() == b"keep"
            assert staging_usage(manager) == (0, 0)
            with pytest.raises(ValueError, match="Send the file again"):
                await manager.retry_job(old.id)
            await replacement._file(replacement.client, source)
            assert len(manager.registry.list()) == 1
            await replacement._file(replacement.client, client.source(2))
            await settled(replacement.intake)
            assert client.downloads == [2]
            assert old.status is TransferStatus.ERROR
            assert len(manager.store.list_directory("/")) == (2 if saved else 1)
            if saved:
                assert manager.store.get_file("/" + saved["id"]) == saved
        finally:
            await manager.close()
            await replacement.stop()
    finally:
        await dispose(manager)


@pytest.mark.parametrize("evidence", ["send_started", "bot_copy_message_id"])
async def test_restarted_unencrypted_copy_tells_owner_to_check_my_files(
    tmp_path, monkeypatch, evidence
):
    mode, manager, client = await configured_intake(tmp_path, encrypted=False)
    source = client.source(1)
    try:
        await mode._file(mode.client, source)
        row = manager.registry.list()[0]
        saved = manager.store.add_file("/", "saved.bin", 88, 8)
        row.context[evidence] = True if evidence == "send_started" else 88
        await manager.registry.update(row.id, status=TransferStatus.RUNNING)
        await manager.close()
        manager.registry.close()
        manager.registry = registry_for(tmp_path)
        client.get_messages = AsyncMock(wraps=client.get_messages)
        delete = AsyncMock()
        monkeypatch.setattr(client, "delete_messages", delete, raising=False)
        await manager.recover()
        await mode.start()
        restored = manager.registry.get(row.id)
        assert restored.status is TransferStatus.ERROR
        assert restored.requires_new_upload
        assert restored.error and "Check My Files" in restored.error
        assert not restored.bot_intake_review_required
        assert manager.store.get_file("/" + saved["id"]) == saved
        client.get_messages.assert_not_awaited()
        assert client.copies == []
        delete.assert_not_awaited()
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def test_interrupted_bot_staging_cleanup_retries_after_disk_error(
    tmp_path, monkeypatch
):
    mode, manager, client = await configured_intake(tmp_path)
    try:
        await mode._file(mode.client, client.source(1))
        record = manager.registry.list()[0]
        path = Path(record.context["local_path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"partial")
        await manager.close()
        manager.registry.close()
        manager.registry = registry_for(tmp_path)

        unlink = Path.unlink

        def blocked(candidate, *args, **kwargs):
            if candidate == path:
                raise PermissionError("simulated staging error")
            return unlink(candidate, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "unlink", blocked)
            await manager.recover()
            assert path.read_bytes() == b"partial"

        restored = manager.registry.get(record.id)
        assert restored.status is TransferStatus.ERROR
        assert staging_usage(manager) == (7, 0)
        await manager.reclaim_interrupted_bot_staging()
        assert not path.exists()
        assert staging_usage(manager) == (0, 0)
    finally:
        await mode.stop()
        await dispose(manager)


async def test_unknown_plaintext_copy_outcome_is_not_replayed(tmp_path):
    mode, manager, client = await configured_intake(tmp_path, encrypted=False)
    source = client.source(1)
    try:
        await mode._file(mode.client, source)
        record = manager.registry.list()[0]
        record.context["send_started"] = True
        await manager.registry.persist(record)
        await mode.start()
        await settled(mode.intake)
        assert record.status is TransferStatus.ERROR
        assert client.copies == []
        assert manager.store.list_directory("/") == {}
        assert record.error is not None
        assert "review" in record.error.lower()
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def test_private_bot_download_yields_to_waiting_previews(tmp_path, monkeypatch):
    mode, manager, client = await configured_intake(tmp_path)
    source = client.source(1)
    admission = manager.pool.background = BackgroundAdmission()
    paused, resume = asyncio.Event(), asyncio.Event()

    async def yield_once(_record):
        paused.set()
        await resume.wait()

    monkeypatch.setattr(mode, "_background_pause", yield_once)
    admission.preview_started()
    try:
        await mode._file(mode.client, source)
        await mode.start()
        await asyncio.wait_for(paused.wait(), 2)
        assert client.downloads == []
        admission.preview_finished()
        resume.set()
        await settled(mode.intake)
        assert client.downloads == [1]
    finally:
        resume.set()
        await manager.close()
        await mode.stop()
        await dispose(manager)


@pytest.mark.parametrize("during", ["source lookup", "download"])
async def test_bot_timeout_fails_with_manual_retry_message(tmp_path, during):
    mode, manager, client = await configured_intake(tmp_path)
    source = client.source(1)
    lookup, download = client.get_messages, client.download_media

    async def timed_out(*args, **kwargs):
        raise TimeoutError("provider deadline")

    try:
        await mode._file(mode.client, source)
        if during == "source lookup":
            client.get_messages = AsyncMock(side_effect=timed_out)
        else:
            client.download_media = timed_out
        await mode.start()
        await settled(mode.intake)
        record = manager.registry.list()[0]
        assert record.status is TransferStatus.ERROR
        assert record.as_dict()["error"] == "Telegram timed out. Try again."
        assert not record.context.get("restart_retryable")
        assert not Path(record.context["local_path"]).exists()
        assert record.phase == "bot_intake_timeout"
        assert source.replies == []

        await manager.close()
        await mode.stop()
        manager.registry.close()
        manager.registry = registry_for(tmp_path)
        record = manager.registry.get(record.id)
        client.get_messages, client.download_media = lookup, download
        await manager.recover()
        await mode.start()
        assert record.status is TransferStatus.ERROR
        assert not client.downloads
        assert mode.intake is not None
        assert not mode.intake.pending()
        assert not manager.store.list_directory("/")

        await asyncio.gather(manager.retry_job(record.id), manager.retry_job(record.id))
        await settled(mode.intake)
        assert record.status is TransferStatus.COMPLETED
        assert client.downloads == [1]
        assert len(manager.store.list_directory("/")) == 1
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def test_bot_lookup_timeout_is_saved_even_if_the_chat_is_unavailable(tmp_path):
    mode, manager, client = await configured_intake(tmp_path)
    source = client.source(1)
    client.get_messages = AsyncMock(side_effect=TimeoutError("lookup timed out"))
    client.send_chat = AsyncMock(side_effect=TimeoutError("chat timed out"))
    try:
        await mode._file(mode.client, source)
        await mode.start()
        await settled(mode.intake)
        row = manager.registry.list()[0]
        assert row.phase == "bot_intake_timeout"
        assert row.error == "Telegram timed out. Try again."
        assert row.task is not None
        await row.task
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


@pytest.mark.parametrize("encrypted", [False, True])
async def test_active_cancel_advances_queue_without_replaying_unknown_copy(
    tmp_path, encrypted
):
    mode, manager, client = await configured_intake(tmp_path, encrypted=encrypted)
    entered, release = asyncio.Event(), asyncio.Event()
    manager.registry._cancel_grace = 0.01
    first, second = client.source(1), client.source(2)
    if encrypted:
        original = client.download_media

        async def blocked(message, *, file_name, progress):
            if message.id == 1:
                client.downloads.append(1)
                await asyncio.to_thread(Path(file_name).write_bytes, b"part")
                await progress(4, 80)
                entered.set()
                await release.wait()
            else:
                await original(message, file_name=file_name, progress=progress)

        client.download_media = blocked
    else:
        copy = first.copy

        async def blocked_copy(*args, **kwargs):
            entered.set()
            await release.wait()
            return await copy(*args, **kwargs)

        first.copy = blocked_copy
    try:
        await mode._file(mode.client, first)
        await mode._file(mode.client, second)
        first_record = next(
            row
            for row in manager.registry.list()
            if row.context["bot_source"]["message_id"] == 1
        )
        await mode.start()
        await asyncio.wait_for(entered.wait(), 3)
        command = FakeMessage(1, text="/cancel")
        command.native = SimpleNamespace(chat_id=1, reply_to_msg_id=1)
        await mode._cancel(mode.client, command)
        await settled(mode.intake)
        assert "Cancellation requested" in command.replies[-1][0]
        assert first_record.status is (
            TransferStatus.CANCELLED if encrypted else TransferStatus.ERROR
        )
        if not encrypted:
            assert first_record.error is not None
            assert "review" in first_record.error.lower()
            assert client.copies == [2]
        assert len(manager.store.list_directory("/")) == 1
        assert not Path(first_record.context["local_path"]).exists()
    finally:
        release.set()
        await manager.close()
        await mode.stop()
        await dispose(manager)


@pytest.mark.parametrize("mutation", ["path", "account", "sender", "content"])
async def test_recovered_source_or_path_changes_never_start_provider_effects(
    tmp_path, mutation
):
    mode, manager, client = await configured_intake(tmp_path)
    source = client.source(1)
    preserved = tmp_path / "preserved"
    preserved.write_bytes(b"keep")
    try:
        await mode._file(mode.client, source)
        record = manager.registry.list()[0]
        if mutation == "path":
            record.context["local_path"] = str(preserved)
        elif mutation == "account":
            record.context["bot_source"]["account"] = "another-bot"
        elif mutation == "sender":
            record.context["bot_source"]["sender_id"] = 2
        else:
            source.native.document.id += 1
        await manager.registry.persist(record)
        await mode.start()
        await settled(mode.intake)
        assert record.status is TransferStatus.ERROR
        assert client.downloads == client.copies == []
        assert preserved.read_bytes() == b"keep"
        assert manager.store.list_directory("/") == {}
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def test_known_copy_retries_metadata_without_copying_again(tmp_path, monkeypatch):
    mode, manager, client = await configured_intake(tmp_path, encrypted=False)
    source = client.source(1)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(
                manager.store,
                "add_file",
                lambda *a, **kw: (_ for _ in ()).throw(
                    OSError("isolated metadata failure")
                ),
            )
            await mode._file(mode.client, source)
            await mode.start()
            await settled(mode.intake)
        record = manager.registry.list()[0]
        assert record.status is TransferStatus.ERROR
        assert record.context["bot_copy_message_id"] == 1001
        assert client.copies == [1]
        await manager.retry_job(record.id)
        await settled(mode.intake)
        assert record.status is TransferStatus.COMPLETED
        assert client.copies == [1]
        assert len(manager.store.list_directory("/")) == 1
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


@pytest.mark.parametrize("cancel", [False, True])
async def test_storage_wait_resumes_or_cancels_without_leaking_claim(tmp_path, cancel):
    mode, manager, client = await configured_intake(tmp_path)
    source = client.source(1)
    try:
        await mode._file(mode.client, source)
        record = manager.registry.list()[0]
        manager.settings.staging_budget_bytes = 40
        await mode.start()
        async with asyncio.timeout(2):
            while record.phase != "waiting_for_staging":  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        assert record.status is TransferStatus.QUEUED
        assert client.downloads == []
        assert staging_usage(manager) == (0, 0)
        if cancel:
            await manager.cancel_job(record.id)
        else:
            manager.settings.staging_budget_bytes = 100
        assert record.task is not None
        await record.task
        assert record.status is (
            TransferStatus.CANCELLED if cancel else TransferStatus.COMPLETED
        )
        assert client.downloads == ([] if cancel else [1])
        assert not Path(record.context["local_path"]).exists()
        assert staging_usage(manager) == (0, 0)
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def test_pending_import_resumes_when_main_bot_reconnects(tmp_path, monkeypatch):
    mode, manager, client = await configured_intake(tmp_path)
    source = client.source(1)
    disconnected, reconnected = asyncio.Event(), asyncio.Event()

    async def pause(_record):
        disconnected.set()
        await reconnected.wait()

    monkeypatch.setattr(mode, "_background_pause", pause)
    try:
        await mode.start()
        client.is_connected = False
        await mode._file(mode.client, source)
        await asyncio.wait_for(disconnected.wait(), timeout=3)
        record = manager.registry.list()[0]
        assert record.status is TransferStatus.QUEUED
        assert record.as_dict()["phase"] == "waiting_for_telegram"
        client.get_messages.assert_not_awaited()
        assert staging_usage(manager) == (0, 0)
        client.is_connected = True
        reconnected.set()
        assert record.task is not None
        await asyncio.wait_for(record.task, timeout=3)
        assert record.status is TransferStatus.COMPLETED
        assert client.downloads == [1]
        assert len(manager.store.list_directory("/")) == 1
    finally:
        reconnected.set()
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def test_staged_file_restarts_publication_without_original_source(tmp_path):
    mode, manager, client = await configured_intake(tmp_path)
    source = client.source(1)
    try:
        await mode._file(mode.client, source)
        record = manager.registry.list()[0]
        path = Path(record.context["local_path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 80)
        record.context.update(
            kind="upload", size=80, staging_size=80, staging_written=80
        )
        await manager.registry.persist(record)
        client.sources.clear()
        await mode.start()
        await settled(mode.intake)
        assert record.status is TransferStatus.COMPLETED
        client.get_messages.assert_not_awaited()
        assert not path.exists()
        assert len(manager.store.list_directory("/")) == 1
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def test_explicit_provider_wait_is_durable_and_blocks_new_requests(tmp_path):
    from telethon.errors import FloodWaitError

    mode, manager, client = await configured_intake(tmp_path)
    source = client.source(1)
    lookup = client.lookup
    calls = 0

    async def limited(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise FloodWaitError(request=None, capture=100)
        return await lookup(*args, **kwargs)

    client.get_messages.side_effect = limited
    try:
        await mode._file(mode.client, source)
        record = manager.registry.list()[0]
        await mode.start()
        async with asyncio.timeout(2):
            while record.context.get("bot_retry_at", 0) <= time.time():  # noqa: ASYNC110 - bounded journal observation.
                await asyncio.sleep(0.01)
        assert calls == 1
        assert record.status is TransferStatus.QUEUED
        assert record.phase == "waiting_for_telegram"
        assert manager.registry._mongo is not None
        saved = manager.registry._mongo.find_one({"_id": record.id})
        assert (
            saved["data"]["lifecycle"]["bot_retry_at"] == record.context["bot_retry_at"]
        )
        record.context["bot_retry_at"] = time.time() - 1
        await manager.registry.persist(record)
        assert mode.intake is not None
        mode.intake.wake()
        await settled(mode.intake)
        assert record.status is TransferStatus.COMPLETED
        assert calls == 2
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


@pytest.mark.parametrize("encrypted", [False, True])
async def test_replayed_message_does_not_import_a_saved_file_again(tmp_path, encrypted):
    mode, manager, client = await configured_intake(tmp_path, encrypted=encrypted)
    source = client.source(1)
    try:
        await mode.start()
        await mode._file(mode.client, source)
        assert mode.intake is not None
        await settled(mode.intake)
        record = manager.registry.list()[0]
        assert record.status is TransferStatus.COMPLETED
        assert record.task is not None
        await asyncio.gather(record.task, return_exceptions=True)
        used = client.downloads.copy(), client.copies.copy()
        # The finished job has left the journal when Telegram repeats the message.
        await manager.registry._archive([record])
        await mode._file(mode.client, source)
        await settled(mode.intake)
        assert manager.registry.get(record.id).status is TransferStatus.COMPLETED
        assert (client.downloads, client.copies) == used
        assert len(manager.store.list_directory("/")) == 1
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def test_removed_sender_stops_queued_imports_while_running_ones_finish(tmp_path):
    mode, manager, client = await configured_intake(tmp_path)
    started, release = asyncio.Event(), asyncio.Event()
    download = client.download_media

    async def held(message, *, file_name, progress):
        started.set()
        await release.wait()
        await download(message, file_name=file_name, progress=progress)

    client.download_media = held
    await mode.start()
    try:
        await mode._file(mode.client, client.source(1))
        await asyncio.wait_for(started.wait(), 5)
        await mode._file(mode.client, client.source(2))
        await mode._file(mode.client, client.source(3, chat=2))
        running, queued, other = sorted(
            manager.registry.list(), key=lambda row: row.created_at
        )
        await mode.folder_settings.remove_allowed_user(1)
        async with asyncio.timeout(5):
            while not queued.terminal:  # noqa: ASYNC110 - bounded observation.
                await asyncio.sleep(0.01)
        # The running import still holds the only slot at this point.
        assert not running.terminal and not other.terminal
        assert queued.status is TransferStatus.ERROR
        assert queued.error is not None
        assert "no longer an Allowed User" in queued.error
        assert "Settings → Bot imports" in queued.error

        late = client.source(4)
        await mode._file(mode.client, late)
        assert "Your Telegram ID" in late.replies[-1][0]
        release.set()
        await settled(mode.intake)
        assert running.status is TransferStatus.COMPLETED
        assert other.status is TransferStatus.COMPLETED
        assert client.downloads == [1, 3]

        # Adding the sender back makes the stopped import retryable.
        await mode.folder_settings.set_allowed_user(AllowedUser(id=1))
        await manager.retry_job(queued.id)
        assert mode.intake is not None
        mode.intake.wake()
        await settled(mode.intake)
        assert queued.status is TransferStatus.COMPLETED
    finally:
        release.set()
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def test_bot_without_allowed_users_accepts_nothing_and_shows_the_id(tmp_path):
    mode, manager, client = await configured_intake(tmp_path)
    mode.settings.telegram_admin_ids_csv = ""
    await mode.start()
    try:
        message = client.source(1)
        await mode._file(mode.client, message)
        reply = message.replies[-1][0]
        assert "<code>1</code>" in reply and "Settings → Bot imports" in reply
        assert manager.registry.list() == [] and client.downloads == []
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def test_bot_does_not_listen_until_its_allowed_users_can_be_read(
    tmp_path, monkeypatch
):
    mode, manager, client = await configured_intake(tmp_path)
    mode.folder_settings._loaded = False

    def unavailable():
        raise OSError("synthetic outage")

    monkeypatch.setattr(mode.folder_settings, "_read", unavailable)
    try:
        with pytest.raises(SettingsProblem):
            await mode.start()
        assert client.starts == 0 and client.handlers == []
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


@pytest.mark.parametrize("avoid", [False, True])
async def test_owner_can_keep_unencrypted_copies_out_of_the_channel(
    tmp_path, monkeypatch, avoid
):
    monkeypatch.setattr("tgdrive.telegram.shared_intake._channel_guard", AsyncMock())
    monkeypatch.setattr("tgdrive.telegram.bot_mode.SHARED_COPY_MIN_BYTES", 80)
    mode, manager, client = await configured_intake(tmp_path)
    monkeypatch.setattr(
        manager.pool,
        "health",
        AsyncMock(return_value=SimpleNamespace(healthy_clients=3)),
        raising=False,
    )
    # A refused copy falls back to the Main Bot, so both cases can finish.
    copy_media = AsyncMock(side_effect=ChatForwardsRestrictedError(None))
    monkeypatch.setattr(client, "copy_media", copy_media, raising=False)
    await mode.folder_settings.save(BotUploadChange(avoid_temporary_copies=avoid))
    try:
        await mode._file(mode.client, client.source(1))
        # The choice was recorded with the file, so this affects only later ones.
        await mode.folder_settings.save(
            BotUploadChange(avoid_temporary_copies=not avoid)
        )
        await mode.start()
        await settled(mode.intake)
        [record] = manager.registry.list()
        assert record.status is TransferStatus.COMPLETED
        assert copy_media.await_count == (0 if avoid else 1)
        assert client.downloads == [1] and client.copies == []
        assert ("bot_intake" in record.context) is not avoid
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)

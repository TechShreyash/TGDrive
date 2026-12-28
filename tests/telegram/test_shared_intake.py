"""Offline shared relay checks: real pooled reader, durable journal, fake Telegram."""

import asyncio
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx2
import pytest
from telethon import types, utils
from telethon.errors import FloodWaitError

from tests.media.test_pooled_media import account
from tests.media.test_telegram_cache import MIB, message
from tests.storage.test_mongodb import backend as mongo_test_backend  # noqa: F401
from tests.support.app_fixtures import FakeRuntime
from tests.support.mongo_fixtures import register_test_backend
from tests.telegram.test_bot_intake import configured_intake, settled
from tests.transfers.test_multipart_transfers import dispose, registry_for
from tgdrive.media.media_reader import media_cache_for
from tgdrive.media.media_scheduler import effective_priority, media_priority
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.telegram.clients import TelegramMessage, _block_identity
from tgdrive.telegram.shared_intake import (
    SharedIntakeError,
    _copy,
    cleanup_shared,
    download_shared,
    intake_plan,
)
from tgdrive.transfers.background import BackgroundAdmission
from tgdrive.transfers.staging import staging_usage
from tgdrive.transfers.tasks import TransferStatus
from tgdrive.web.app import create_app

CHANNEL = -1000000000123


@pytest.fixture(autouse=True)
def mongo_backend(tmp_path, monkeypatch):
    backend = register_test_backend(monkeypatch, tmp_path)
    return register_test_backend(monkeypatch, tmp_path / "data", backend)


@pytest.fixture(autouse=True)
def pool_small_files(monkeypatch):
    """These checks use tiny payloads; only larger files are normally pooled."""
    monkeypatch.setattr("tgdrive.telegram.bot_mode.SHARED_COPY_MIN_BYTES", 0)


async def shared(tmp_path, *, payload=b"relay payload", gate=None, backend=None):
    mode, manager, original = await configured_intake(tmp_path, backend=backend)
    client: Any = original
    mode.settings.storage_channel = CHANNEL
    mode.settings.max_file_size = 16 * MIB
    mode.settings.staging_budget_bytes = 16 * MIB
    await manager.pool.stop()
    accounts = [account(f"reader-{i}", payload, gate) for i in range(3)]
    pool = ClientPool(accounts, media_cache_dir=tmp_path / "media-cache")
    await pool.start()
    manager.pool = pool
    source = client.source(1, size=len(payload))
    source.native.document.id = 1
    copied = TelegramMessage(mode.client, message(1, len(payload)))
    client.sources[(CHANNEL, copied.id)] = copied
    client.storage_channel_problem = AsyncMock(return_value=None)

    async def copy(channel, original, *, caption, on_confirmed, **options):
        assert (channel, original) == (CHANNEL, source.native)
        copied.native.message = caption
        client.sources[(channel, copied.id)] = copied
        await on_confirmed(copied.id)
        return copied

    client.copy_media = AsyncMock(return_value=copied, side_effect=copy)

    async def delete(channel, identity):
        assert channel == CHANNEL and identity == copied.id
        client.sources.pop((channel, identity), None)

    client.delete_messages = AsyncMock(side_effect=delete)
    await mode._file(mode.client, source)
    record = manager.registry.list()[0]
    record.context["bot_intake"] = intake_plan(
        record.context["bot_operation_id"], CHANNEL, client.name, same_channel=True
    )
    await manager.registry.persist(record)
    target = Path(record.context["local_path"])
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    return mode, manager, client, accounts, source, record, target


async def cleaned(manager, row):
    """Wait until the cleanup result is saved, not only set in memory."""
    saved = manager.registry._durable
    async with asyncio.timeout(5):
        while not saved[row.id]["lifecycle"]["bot_intake"].get("cleaned"):  # noqa: ASYNC110
            await asyncio.sleep(0.01)


async def test_shared_receipt_distributes_chunks_and_cleans_only_its_copy(tmp_path):
    payload = b"".join(bytes([i]) * MIB for i in range(8)) + b"tail"
    mode, manager, client, accounts, source, row, target = await shared(
        tmp_path, payload=payload
    )

    async def dispatch(*args, **kwargs):
        saved = manager.registry._durable[row.id]["lifecycle"]["bot_intake"]
        assert saved["dispatched"] and saved["random_id"] == kwargs["random_id"]
        return await original_dispatch(*args, **kwargs)

    original_dispatch = client.copy_media.side_effect
    client.copy_media.side_effect = dispatch
    progress = AsyncMock()
    cache = media_cache_for(manager.pool)
    unrelated = TelegramMessage(mode.client, message(2, 4))
    unrelated.native.id = 88
    block = _block_identity(unrelated, 0)
    assert block is not None
    await cache.get(block[0], 4, AsyncMock(return_value=b"keep"))
    retained = set(cache._files)
    try:
        await download_shared(mode, row, source, target, progress)
        assert target.read_bytes() == payload
        assert target.stat().st_mode & 0o777 == 0o600
        assert sum(bool(item.native.requests) for item in accounts) >= 2
        client.copy_media.assert_awaited_once()
        client.delete_messages.assert_not_awaited()
        assert await cleanup_shared(mode, row)
        client.delete_messages.assert_awaited_once_with(CHANNEL, 77)
        assert client.sources[(1, source.id)] is source
        assert row.context["bot_intake"]["cleaned"]
        assert set(cache._files) == retained
        assert (
            await cache.get(block[0], 4, AsyncMock(side_effect=AssertionError))
            == b"keep"
        )
        assert progress.await_args is not None
        assert progress.await_args.args == (len(payload), len(payload))
    finally:
        await dispose(manager)


async def test_unknown_dispatch_is_retained_and_never_copied_or_deleted_again(tmp_path):
    mode, manager, client, _, source, row, target = await shared(tmp_path)
    client.copy_media.side_effect = TimeoutError("lost provider acknowledgement")
    try:
        with pytest.raises(SharedIntakeError, match="did not confirm"):
            await download_shared(mode, row, source, target, AsyncMock())
        assert row.context["bot_intake"]["dispatched"]
        assert "message_id" not in row.context["bot_intake"]
        await manager.registry.update(row.id, status=TransferStatus.ERROR)
        assert await manager.registry.clear_history() == 0
        assert not row.history_hidden
        await manager.registry.prune(now=time.time() + 10**9)
        assert manager.registry.get(row.id) is row
        with pytest.raises(SharedIntakeError, match="did not confirm"):
            await _copy(mode, row, source)
        client.copy_media.assert_awaited_once()
        client.delete_messages.assert_not_awaited()
    finally:
        await dispose(manager)


async def test_known_copy_timeout_exposes_retry_after_cleanup(tmp_path, monkeypatch):
    mode, manager, client, _, source, row, _ = await shared(tmp_path)
    cleanup_started, release_cleanup, cleaned = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    intake = mode.intake
    assert intake is not None

    async def timed_out(mode, record, message, target, progress):
        await _copy(mode, record, message)
        raise TimeoutError("download timed out after copy")

    async def cleanup(record):
        cleanup_started.set()
        await release_cleanup.wait()
        result = await cleanup_shared(mode, record)
        cleaned.set()
        return result

    monkeypatch.setattr("tgdrive.telegram.bot_mode.download_shared", timed_out)
    monkeypatch.setattr(intake, "cleanup", cleanup)
    try:
        await mode.start()
        await asyncio.wait_for(cleanup_started.wait(), timeout=3)
        assert row.status is TransferStatus.ERROR
        assert row.as_dict()["phase"] == "bot_intake_timeout"
        assert row.as_dict()["error"] == "Telegram timed out. Try again."
        assert not row.bot_intake_review_required
        release_cleanup.set()
        await asyncio.wait_for(cleaned.wait(), timeout=3)
        assert row.as_dict()["phase"] == "bot_intake_timeout"
        client.copy_media.assert_awaited_once()
        client.delete_messages.assert_awaited_once_with(CHANNEL, 77)
        assert client.sources[(1, source.id)] is source
    finally:
        release_cleanup.set()
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def test_successful_import_cleanup_survives_restart_and_preserves_saved_file(
    tmp_path,
):
    mode, manager, client, _, source, row, _ = await shared(tmp_path)
    try:
        await _copy(mode, row, source)
        await manager.registry.update(
            row.id, status=TransferStatus.COMPLETED, phase="completed"
        )
        saved = manager.store.add_file("/", "saved.bin", 88, 8)
        client.delete_messages.side_effect = ConnectionError("offline")
        assert not await cleanup_shared(mode, row)
        deadline = row.context["bot_intake"]["retry_at"]
        assert deadline > time.time()
        assert row.as_dict()["phase"] == "completed"
        assert await manager.registry.clear_history() == 0
        assert not row.history_hidden
        await manager.registry.prune(now=time.time() + 10**9)
        await manager.close()
        manager.registry.close()
        manager.registry = registry_for(tmp_path)
        await manager.recover()
        restored = manager.registry.get(row.id)
        assert restored.context["bot_intake"]["retry_at"] == deadline
        assert restored.as_dict()["phase"] == "completed"
        client.delete_messages.reset_mock()
        assert mode.intake is not None
        mode.intake.start()
        await asyncio.sleep(0.05)
        client.delete_messages.assert_not_awaited()

        async def remove(channel, identity):
            client.sources.pop((channel, identity), None)

        client.delete_messages.side_effect = remove
        restored.context["bot_intake"]["retry_at"] = 0
        await manager.registry.persist(restored)
        mode.intake.wake()
        async with asyncio.timeout(3):
            while not restored.context["bot_intake"].get("cleaned"):  # noqa: ASYNC110 - bounded journal observation.
                await asyncio.sleep(0.01)
        assert restored.status is TransferStatus.COMPLETED
        assert restored.as_dict()["phase"] == "completed"
        client.copy_media.assert_awaited_once()
        client.delete_messages.assert_awaited_once_with(CHANNEL, 77)
        assert client.sources[(1, source.id)] is source
        assert manager.store.get_file("/" + saved["id"]) == saved
    finally:
        await mode.stop()
        await dispose(manager)


@pytest.mark.parametrize("status", [TransferStatus.RUNNING, TransferStatus.CANCELLED])
async def test_restarted_unsuccessful_import_preserves_confirmed_copy_for_review(
    tmp_path, status
):
    mode, manager, client, _, source, row, target = await shared(tmp_path)
    try:
        await _copy(mode, row, source)
        await manager.registry.update(row.id, status=status, phase=status.value)
        if status is TransferStatus.RUNNING:
            target.write_bytes(b"interrupted download")
        await manager.close()
        manager.registry.close()
        manager.registry = registry_for(tmp_path)
        private_lookup = client.get_messages
        client.get_messages = AsyncMock(wraps=private_lookup)
        await manager.recover()
        await mode.start()
        restored = manager.registry.get(row.id)
        assert restored.status is (
            TransferStatus.ERROR if status is TransferStatus.RUNNING else status
        )
        assert restored.bot_intake_review_required
        assert await manager.registry.clear_history() == 0
        assert not restored.history_hidden
        assert not target.exists()
        assert (CHANNEL, 77) in client.sources
        assert client.sources[(1, source.id)] is source
        client.delete_messages.assert_not_awaited()
        await manager.review_bot_intake(row.id)
        assert not restored.bot_intake_review_required
        assert (CHANNEL, 77) in client.sources
        client.get_messages.assert_not_awaited()
        client.delete_messages.assert_not_awaited()
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


@pytest.mark.parametrize("fail_once", [False, True])
@pytest.mark.parametrize("published", [False, True])
async def test_restart_purges_only_legacy_cache_blocks_even_after_owner_review(
    tmp_path, monkeypatch, fail_once, published
):
    mode, manager, client, _, source, row, _ = await shared(tmp_path)
    try:
        copied = await _copy(mode, row, source)
        block = _block_identity(copied, 0)
        assert block is not None
        plan = row.context["bot_intake"]
        plan["cache_prefix"] = list(block[0][:-1])
        if published:
            plan["review_required"] = True
            await manager.registry.update(
                row.id, status=TransferStatus.COMPLETED, phase="completed"
            )
            await manager.review_bot_intake(row.id)
        else:
            await manager.registry.update(row.id, status=TransferStatus.RUNNING)
        cache = media_cache_for(manager.pool)
        assert cache.disk is not None
        ours = block[0]
        unrelated = (*ours[:3], ours[3] + 1, *ours[4:])
        assert cache.disk.write(ours, b"private")
        assert cache.disk.write(unrelated, b"keep")
        own_path = cache.disk.directory / (cache.disk._key(ours) + ".block")
        keep_path = cache.disk.directory / (cache.disk._key(unrelated) + ".block")
        await manager.close()
        manager.registry.close()
        manager.registry = registry_for(tmp_path)
        client.get_messages = AsyncMock(wraps=client.get_messages)
        unlink = Path.unlink

        def denied(candidate, *args, **kwargs):
            if candidate == own_path:
                raise PermissionError("synthetic unavailable cache deletion")
            return unlink(candidate, *args, **kwargs)

        with monkeypatch.context() as patch:
            if fail_once:
                patch.setattr(Path, "unlink", denied)
            await manager.recover()
            await mode.start()
            assert own_path.exists() is fail_once
            assert keep_path.exists()
            restored = manager.registry.get(row.id)
            if published:
                assert restored.status is TransferStatus.COMPLETED
                assert not restored.bot_intake_review_required
            else:
                assert restored.status is TransferStatus.ERROR
                assert restored.bot_intake_review_required
                await manager.review_bot_intake(row.id)
                assert not restored.bot_intake_review_required
            assert own_path.exists() is fail_once

        if fail_once:
            await manager.registry.clear_history()
            await manager.registry.prune(now=time.time() + 10**9)
            await manager.close()
            manager.registry.close()
            manager.registry = registry_for(tmp_path)
        await manager.reclaim_interrupted_bot_staging()
        assert not own_path.exists() and keep_path.exists()
        assert (CHANNEL, 77) in client.sources
        assert client.sources[(1, source.id)] is source
        client.get_messages.assert_not_awaited()
        client.delete_messages.assert_not_awaited()
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


@pytest.mark.parametrize("unsafe", ["wrong media", "symlink"])
async def test_restart_refuses_cleanup_outside_exact_legacy_cache_identity(
    tmp_path, unsafe
):
    mode, manager, client, _, source, row, _ = await shared(tmp_path)
    linked_root = None
    outside = tmp_path / "redirected"
    try:
        copied = await _copy(mode, row, source)
        block = _block_identity(copied, 0)
        assert block is not None
        candidate = block[0]
        prefix = list(candidate[:-1])
        if unsafe == "wrong media":
            assert isinstance(prefix[3], int)
            prefix[3] += 1
            candidate = (*prefix, 0)
        row.context["bot_intake"]["cache_prefix"] = prefix
        await manager.registry.update(row.id, status=TransferStatus.RUNNING)
        cache = media_cache_for(manager.pool)
        assert cache.disk is not None
        assert cache.disk.write(candidate, b"keep")
        block_path = cache.disk.directory / (cache.disk._key(candidate) + ".block")
        if unsafe == "symlink":
            linked_root = cache.disk.directory
            linked_root.rename(outside)
            linked_root.symlink_to(outside, target_is_directory=True)
        await manager.close()
        manager.registry.close()
        manager.registry = registry_for(tmp_path)
        await manager.recover()
        assert block_path.exists()
        restored = manager.registry.get(row.id)
        assert restored.bot_intake_review_required
        assert restored.context["bot_intake"]["cache_prefix"] == prefix
        client.delete_messages.assert_not_awaited()
    finally:
        if linked_root is not None and linked_root.is_symlink():
            linked_root.unlink()
            outside.rename(linked_root)
        await mode.stop()
        await dispose(manager)


async def test_successful_import_keeps_unverifiable_copy_for_owner_review(tmp_path):
    mode, manager, client, _, source, row, _ = await shared(tmp_path)
    try:
        await _copy(mode, row, source)
        await manager.registry.update(
            row.id, status=TransferStatus.COMPLETED, phase="completed"
        )
        client.sources[(CHANNEL, 77)].native.message = "A different caption"
        assert not await cleanup_shared(mode, row)
        assert row.bot_intake_review_required
        assert row.status is TransferStatus.COMPLETED
        assert await manager.registry.clear_history() == 0
        client.delete_messages.assert_not_awaited()
    finally:
        await dispose(manager)


@pytest.mark.parametrize("state", ["removed", "refused", "revoked", "unconfirmed"])
async def test_retiring_a_bot_removes_its_copies_or_leaves_them_for_review(
    tmp_path, state
):
    mode, manager, client, _, source, row, _ = await shared(tmp_path)
    client.is_connected = True
    try:
        await _copy(mode, row, source)
        plan = row.context["bot_intake"]
        if state == "refused":
            client.delete_messages.side_effect = TimeoutError
        elif state == "revoked":
            client.is_connected = False
            client.get_messages = AsyncMock(side_effect=ConnectionError)
        elif state == "unconfirmed":
            plan.pop("message_id")
        await manager.registry.persist(row)
        if state == "removed":
            # A copy whose import finished is removed as well.
            await manager.registry.update(
                row.id, status=TransferStatus.COMPLETED, phase="completed"
            )
        await mode.retire()
        assert client.stops == 0
        assert row.status is (
            TransferStatus.COMPLETED if state == "removed" else TransferStatus.CANCELLED
        )
        if state == "removed":
            client.delete_messages.assert_awaited_once_with(CHANNEL, 77)
            assert row.committed.context["bot_intake"]["cleaned"]
        else:
            assert row.committed.bot_intake_review_required
        if state in {"revoked", "unconfirmed"}:
            client.delete_messages.assert_not_awaited()
    finally:
        await mode.stop()
        await dispose(manager)


@pytest.mark.parametrize(
    "unsafe", ["wrong-channel", "backup", "public", "changed", "marker"]
)
async def test_shared_copy_rejects_unsafe_channel_or_media(tmp_path, unsafe):
    mode, manager, client, _, source, row, _ = await shared(tmp_path)
    if unsafe == "wrong-channel":
        mode.settings.storage_channel = -1000000000999
    elif unsafe == "backup":
        mode.folder_settings.runtime.replica = SimpleNamespace(
            journal=SimpleNamespace(get=lambda _: {"channel": CHANNEL})
        )
    elif unsafe == "public":
        client.storage_channel_problem.return_value = ("CHANNEL_PUBLIC", "public")
    elif unsafe == "changed":
        client.sources[(CHANNEL, 77)].native.document.id = 999
    else:
        original = client.copy_media.side_effect

        async def wrong_marker(*args, **kwargs):
            result = await original(*args, **kwargs)
            result.native.message = "Another message"
            return result

        client.copy_media.side_effect = wrong_marker
    try:
        with pytest.raises(SharedIntakeError):
            await _copy(mode, row, source)
        if unsafe not in {"changed", "marker"}:
            client.copy_media.assert_not_awaited()
        else:
            assert not await cleanup_shared(mode, row)
            client.delete_messages.assert_not_awaited()
    finally:
        await dispose(manager)


async def test_cancelled_shared_receipt_drains_readers_and_removes_owned_copy(tmp_path):
    gate = asyncio.Event()
    mode, manager, client, accounts, source, row, target = await shared(
        tmp_path, payload=b"x" * (4 * MIB), gate=gate
    )
    task = asyncio.create_task(download_shared(mode, row, source, target, AsyncMock()))
    try:
        async with asyncio.timeout(3):
            while not any(item.native.active for item in accounts):  # noqa: ASYNC110 - bounded provider observation.
                await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert all(item.native.active == 0 for item in accounts)
        assert await cleanup_shared(mode, row)
        assert row.context["bot_intake"]["cleaned"]
        client.delete_messages.assert_awaited_once_with(CHANNEL, 77)
    finally:
        gate.set()
        await asyncio.gather(task, return_exceptions=True)
        await dispose(manager)


async def test_confirmed_cleanup_allows_new_attempt_without_reusing_deleted_id(
    tmp_path,
):
    mode, manager, client, _, source, row, _ = await shared(tmp_path)
    try:
        await _copy(mode, row, source)
        first = row.context["bot_intake"]["random_id"]
        assert await cleanup_shared(mode, row)
        client.sources[(CHANNEL, 77)] = client.copy_media.return_value
        row.context["bot_intake"] = intake_plan(
            row.context["bot_operation_id"], CHANNEL, client.name, 1, same_channel=True
        )
        client.copy_media.return_value.native.id = 78
        client.copy_media.return_value.id = 78

        async def delete(channel, identity):
            assert (channel, identity) == (CHANNEL, 78)
            del client.sources[(channel, identity)]

        client.delete_messages.side_effect = delete
        await _copy(mode, row, source)
        assert row.context["bot_intake"]["random_id"] != first
        assert row.context["bot_intake"]["attempt"] == 1
        assert await cleanup_shared(mode, row)
    finally:
        await dispose(manager)


@pytest.mark.parametrize(
    "live_mongo", [False, True], ids=["fixture-journal", "mongo-journal"]
)
async def test_adaptive_shared_intake_runs_two_imports_alongside_preview(
    tmp_path, monkeypatch, request, live_mongo
):
    backend = None
    if live_mongo:
        if os.environ.get("TGDRIVE_MONGO_TESTS") != "1":
            pytest.skip("Set TGDRIVE_MONGO_TESTS=1 for isolated MongoDB checks")
        backend = request.getfixturevalue("mongo_test_backend")
        register_test_backend(monkeypatch, tmp_path, backend)
        register_test_backend(monkeypatch, tmp_path / "data", backend)
    receiving, gate = asyncio.Event(), asyncio.Event()
    intake_priorities = set()

    async def wait_for_intake():
        priority = effective_priority(media_priority.get())
        if priority != "playback":
            intake_priorities.add(priority)
            receiving.set()
            await gate.wait()

    payload = b"x" * (8 * MIB)
    mode, manager, client, accounts, first, first_row, _ = await shared(
        tmp_path,
        payload=payload,
        gate=SimpleNamespace(wait=wait_for_intake),
        backend=backend,
    )
    admission = BackgroundAdmission()
    assert mode.intake is not None
    mode.intake.background = manager.pool.background = admission
    manager.settings.staging_budget_bytes = 2 * len(payload)
    second_dispatched = asyncio.Event()
    second = client.source(2, size=first.document.file_size)
    second.native.document.id = 1
    copied = client.copy_media.return_value
    second_native = message(1, second.document.file_size)
    second_native.id = 78
    copied_second = TelegramMessage(mode.client, second_native)
    video_bytes = b"v" * (2 * MIB)
    video_native = types.Message(
        id=79,
        peer_id=types.PeerChannel(
            utils.resolve_id(manager.settings.storage_channel)[0]
        ),
        date=copied.native.date,
        message="",
        media=message(2, len(video_bytes)).media,
    )
    video = TelegramMessage(mode.client, video_native)
    video_channel = video.chat_id

    def lookup(channel, *, message_ids):
        if (channel, message_ids) == (video_channel, video.id):
            return video
        return client.sources[(channel, message_ids)]

    for reader in accounts:
        reader.native.payloads[2] = video_bytes
        monkeypatch.setattr(reader, "get_messages", AsyncMock(side_effect=lookup))

    async def copy(channel, original, *, caption, on_confirmed, **_options):
        assert original is first.native or original is second.native
        temporary = copied if original is first.native else copied_second
        temporary.native.message = caption
        client.sources[(channel, temporary.id)] = temporary
        await on_confirmed(temporary.id)
        if original is second.native:
            second_dispatched.set()
        return temporary

    async def delete(channel, identity):
        assert channel == CHANNEL and identity in {copied.id, copied_second.id}
        del client.sources[(channel, identity)]

    client.copy_media.side_effect = copy
    client.delete_messages.side_effect = delete
    completed = []

    async def upload(record, local_path, destination, file_name, size):
        completed.append((record.id, local_path.read_bytes()))
        local_path.unlink()
        await manager.registry.update(
            record.id, status=TransferStatus.COMPLETED, phase="completed"
        )

    manager._upload_path = upload
    folder = manager.store.create_folder("/", "Playback")
    folder_path = "/" + folder["id"]
    stored_video = manager.store.add_file(
        folder_path, "video.mp4", video.id, len(video_bytes)
    )
    runtime = FakeRuntime(manager.store)
    runtime.pool = manager.pool
    monkeypatch.setattr(runtime, "background", admission, raising=False)
    monkeypatch.setattr(runtime, "transfers", manager)
    app = create_app(manager.settings, runtime=runtime)
    browser = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    )
    try:
        login = await browser.post(
            "/api/checkPassword", json={"pass": "correct horse battery staple"}
        )
        assert login.status_code == 200
        await mode.start()
        await mode._file(mode.client, second)
        await asyncio.wait_for(receiving.wait(), 3)
        assert client.copy_media.await_count == 1
        assert mode.intake is not None
        assert len(mode.intake.pending()) == 2
        second_row = mode.intake.pending()[1]
        assert first_row.context["staging_size"] == len(payload)
        assert second_row.context["staging_size"] == 0
        assert staging_usage(manager) == (len(payload), len(payload))
        admission.sample(
            {
                "cpus": 2,
                "stream_memory_available": 128 * MIB,
                "disk_effective_free": 1024 * MIB,
            },
            lanes=9,
            cpu_percent=20,
            preview_waiting=False,
            disk_reserve=0,
        )
        await asyncio.wait_for(second_dispatched.wait(), 3)
        assert admission.active == 2
        assert staging_usage(manager) == (2 * len(payload), 2 * len(payload))
        async with asyncio.timeout(3):
            listing = await browser.get(
                "/api/v1/nodes", params={"parent_id": folder_path}
            )
            assert listing.status_code == 200
            assert [item["id"] for item in listing.json()["items"]] == [
                stored_video["id"]
            ]
            response = await browser.get(
                "/file",
                params={"path": f"{folder_path}/{stored_video['id']}", "preview": "1"},
                headers={"Range": "bytes=0-1048575"},
            )
            assert response.status_code == 206
            assert response.content == video_bytes[:MIB]
        assert client.copy_media.await_count == 2
        assert not completed
        gate.set()
        await settled(mode.intake)
        await asyncio.gather(*(row.task for row in (first_row, second_row) if row.task))
        assert dict(completed) == {first_row.id: payload, second_row.id: payload}
        await asyncio.gather(
            *(cleaned(manager, row) for row in (first_row, second_row))
        )
        assert intake_priorities == {"preload"}
        assert staging_usage(manager) == (0, 0)
        reopened = registry_for(tmp_path)
        assert all(
            reopened.get(row.id).status is TransferStatus.COMPLETED
            and reopened.get(row.id).context["bot_intake"]["cleaned"]
            for row in (first_row, second_row)
        )
        assert (
            sum(
                any(identity == 1 for identity, _offset in reader.native.requests)
                for reader in accounts
            )
            >= 2
        )
        assert client.copy_media.await_count == 2
        # On a slow run the bot also removes its own progress message from the chat.
        assert {
            call.args
            for call in client.delete_messages.await_args_list
            if call.args[0] == CHANNEL
        } == {(CHANNEL, copied.id), (CHANNEL, copied_second.id)}
        assert (CHANNEL, copied.id) not in client.sources
        assert (CHANNEL, copied_second.id) not in client.sources
        assert client.sources[(1, first.id)] is first
        assert client.sources[(1, second.id)] is second
        assert client.downloads == []
    finally:
        gate.set()
        await browser.aclose()
        app.state.sessions.close()
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def test_copy_cancellation_drains_dispatch_and_keeps_returned_identity(tmp_path):
    mode, manager, client, _, source, row, target = await shared(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()

    async def copy(*args, **kwargs):
        entered.set()
        await release.wait()
        return await original_copy(*args, **kwargs)

    original_copy = client.copy_media.side_effect
    client.copy_media.side_effect = copy
    task = asyncio.create_task(download_shared(mode, row, source, target, AsyncMock()))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert row.context["bot_intake"]["message_id"] == 77
        assert await cleanup_shared(mode, row)
        assert row.context["bot_intake"]["cleaned"]
        client.delete_messages.assert_awaited_once_with(CHANNEL, 77)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await dispose(manager)


async def test_copy_floodwait_is_definite_rejection_and_retries_after_deadline(
    tmp_path,
    monkeypatch,
):
    mode, manager, client, _, _, row, _ = await shared(tmp_path)
    original = client.copy_media.side_effect

    async def flood_once(*args, **kwargs):
        if client.copy_media.await_count == 1:
            error = FloodWaitError(request=None, capture=60)
            monkeypatch.setattr(error, "tgdrive_channel_flood", True, raising=False)
            raise error
        return await original(*args, **kwargs)

    client.copy_media.side_effect = flood_once

    async def upload(record, local_path, destination, file_name, size):
        local_path.unlink()
        await manager.registry.update(
            record.id, status=TransferStatus.COMPLETED, phase="completed"
        )

    manager._upload_path = upload
    try:
        await mode.start()
        assert mode.intake is not None
        async with asyncio.timeout(3):
            while row.phase != "waiting_for_telegram":  # noqa: ASYNC110 - bounded journal observation.
                await asyncio.sleep(0.01)
        assert not row.context["bot_intake"].get("dispatched")
        assert row.context["bot_retry_at"] > time.time()
        await asyncio.sleep(0.02)
        client.copy_media.assert_awaited_once()
        row.context["bot_retry_at"] = 0
        await manager.registry.persist(row)
        mode.intake.wake()
        async with asyncio.timeout(3):
            while mode.intake.pending():  # noqa: ASYNC110 - bounded journal observation.
                await asyncio.sleep(0.01)
        assert row.status is TransferStatus.COMPLETED
        assert client.copy_media.await_count == 2
        await cleaned(manager, row)
        client.delete_messages.assert_awaited_once_with(CHANNEL, 77)
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


@pytest.mark.parametrize("fail", [False, True])
async def test_crash_orphan_cache_blocks_are_strictly_removed_or_retained(
    tmp_path, monkeypatch, fail
):
    mode, manager, _, _, source, row, _ = await shared(tmp_path)
    unlink = Path.unlink
    try:
        copied = await _copy(mode, row, source)
        block = _block_identity(copied, 0)
        assert block is not None
        row.context["bot_intake"]["cache_prefix"] = list(block[0][:-1])
        await manager.registry.persist(row)
        cache = media_cache_for(manager.pool)
        assert cache.disk is not None
        cache.disk.write(block[0], b"x" * block[1])
        # Simulate the block reaching disk before media inventory was committed.
        assert not cache._blocks and not cache._files
        path = cache.disk.directory / (cache.disk._key(block[0]) + ".block")
        assert path.exists()
        if fail:

            def denied(candidate, *args, **kwargs):
                if candidate == path:
                    raise PermissionError("synthetic unavailable cache deletion")
                return unlink(candidate, *args, **kwargs)

            monkeypatch.setattr(Path, "unlink", denied)
        assert await cleanup_shared(mode, row) is not fail
        assert path.exists() is fail
        assert bool(row.context["bot_intake"].get("cleaned")) is not fail
        if fail:
            assert manager.registry._retained(row)
            assert row.context["bot_intake"]["retry_at"] > time.time()
    finally:
        if fail:
            monkeypatch.setattr(Path, "unlink", unlink)
        await dispose(manager)


async def test_small_encrypted_import_skips_the_temporary_plaintext_copy(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("tgdrive.telegram.bot_mode.SHARED_COPY_MIN_BYTES", 14)
    mode, manager, client, _, first, _, _ = await shared(tmp_path, payload=b"x" * 13)
    copied = client.copy_media

    async def upload(record, local_path, destination, file_name, size):
        local_path.unlink()
        await manager.registry.update(
            record.id, status=TransferStatus.COMPLETED, phase="completed"
        )

    manager._upload_path = upload
    try:
        await mode.start()
        assert mode.intake is not None
        await settled(mode.intake)
        assert client.downloads == [first.id]
        copied.assert_not_awaited()
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def test_unknown_copy_does_not_block_private_imports_or_change_success(tmp_path):
    mode, manager, client, _, first, first_row, _ = await shared(tmp_path)
    intake = mode.intake
    assert intake is not None
    client.copy_media.side_effect = TimeoutError("lost copy response")

    async def upload(record, local_path, destination, file_name, size):
        assert local_path.read_bytes() == b"x" * size
        local_path.unlink()
        await manager.registry.update(
            record.id, status=TransferStatus.COMPLETED, phase="completed"
        )

    manager._upload_path = upload
    try:
        await mode.start()
        await mode._file(mode.client, client.source(2))
        await settled(intake)
        assert client.downloads == [first.id, 2]
        client.copy_media.assert_awaited_once()
        client.delete_messages.assert_not_awaited()
        assert first_row.status is TransferStatus.COMPLETED
        assert first_row.as_dict()["phase"] == "completed"
        assert first_row.as_dict()["bot_intake_cleanup_pending"]
        assert first_row.bot_intake_review_required
        assert await manager.registry.clear_history() == 1
        assert not first_row.history_hidden

        await manager.close()
        await mode.stop()
        manager.registry.close()
        manager.registry = registry_for(tmp_path)
        restored = manager.registry.get(first_row.id)
        assert restored.bot_intake_review_required
        assert restored.phase == "completed"
        with pytest.raises(DatabaseUnavailable):
            from unittest.mock import patch

            with patch.object(
                manager.registry,
                "_write",
                AsyncMock(side_effect=DatabaseUnavailable("offline")),
            ):
                await manager.review_bot_intake(first_row.id)
        assert restored.bot_intake_review_required
        await manager.review_bot_intake(first_row.id)
        reviewed_at = restored.context["bot_intake"]["reviewed_at"]
        await manager.review_bot_intake(first_row.id)
        assert restored.context["bot_intake"]["reviewed_at"] == reviewed_at
        assert not restored.bot_intake_review_required
        assert restored.status is TransferStatus.COMPLETED
        assert restored.phase == "completed"
        assert not restored.as_dict().get("bot_intake_cleanup_pending")
        client.delete_messages.assert_not_awaited()
    finally:
        await manager.close()
        await mode.stop()
        await dispose(manager)


async def test_confirmed_dispatch_is_retained_after_flood_on_validation(tmp_path):
    mode, manager, client, _, source, row, _ = await shared(tmp_path)
    original = client.copy_media.side_effect

    async def flood_after_send(*args, **kwargs):
        await original(*args, **kwargs)
        raise FloodWaitError(request=None, capture=60)

    client.copy_media.side_effect = flood_after_send
    try:
        with pytest.raises(SharedIntakeError, match="confirmed copy could not be read"):
            await _copy(mode, row, source)
        assert row.context["bot_intake"]["dispatched"]
        assert row.context["bot_intake"]["message_id"] == 77
        assert await cleanup_shared(mode, row)
        client.delete_messages.assert_awaited_once_with(CHANNEL, 77)
    finally:
        await dispose(manager)

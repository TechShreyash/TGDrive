"""Video posters share the original upload's durable publication and cleanup."""

from __future__ import annotations

import asyncio
import hashlib
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from telethon.errors import FloodWaitError

import tests.transfers.test_multipart_transfers as multipart_tests
import tgdrive.transfers.tasks as tasks_module
from tests.support.mongo_fixtures import register_test_backend, reopen_store
from tgdrive.media import generated_thumbnails as covers
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.telegram.connection_errors import TelegramConnectionError
from tgdrive.transfers import multipart_transfer
from tgdrive.transfers.manager import TransferManager
from tgdrive.transfers.remote import RemoteClient
from tgdrive.transfers.tasks import TransferStatus, upload_effects

THUMBNAIL = b"\xff\xd8\xffsmall\xff\xd9"
POSTER = b"\xff\xd8\xfflarge\xff\xd9"
PAYLOAD = b"original video payload"


class PosterLedger(multipart_tests.Ledger):
    def __init__(self):
        super().__init__()
        self.options = []
        self.lose_poster_reply = False
        self.poster_failure: Exception | None = None
        self.hold_poster = False


class PosterAccount(multipart_tests.Account):
    supports_generated_thumbnails = True

    async def send_staged(
        self,
        *args,
        preview_name=None,
        thumbnail=None,
        generate_thumbnail=True,
        **kwargs,
    ):
        state = self.ledger
        state.options.append(
            dict(
                sender=self.name,
                file_name=kwargs["file_name"],
                random_id=kwargs["random_id"],
                thumbnail=thumbnail,
                generate_thumbnail=generate_thumbnail,
            )
        )
        if kwargs["file_name"] == "tgdrive-poster.jpg":
            if state.poster_failure is not None:
                raise state.poster_failure
            if state.lose_poster_reply:
                state.lose_poster_reply = False
                state.lose_once = True
            if state.hold_poster:
                state.hold = True
        return await super().send_staged(*args, **kwargs)


@pytest.fixture(autouse=True)
def poster_backend(tmp_path, monkeypatch):
    register_test_backend(monkeypatch, tmp_path)
    monkeypatch.setattr(multipart_tests, "Account", PosterAccount)


@pytest.fixture
def images(monkeypatch):
    generate = AsyncMock(return_value=(THUMBNAIL, POSTER))
    monkeypatch.setattr(covers, "generate_video_images", generate)
    return generate


async def manager_for(tmp_path):
    manager, ledger = await multipart_tests.manager_for(tmp_path, ledger=PosterLedger())
    assert isinstance(ledger, PosterLedger)
    cast(SimpleNamespace, manager.settings).bot_upload_limit = 1024**2
    return manager, ledger


async def test_single_video_commits_two_documents_without_changing_original(
    tmp_path, images
):
    manager, ledger = await manager_for(tmp_path)
    source = multipart_tests.staged(manager, PAYLOAD)
    image_paths = multipart_transfer.upload_image_paths(source)
    try:
        record = await manager.enqueue_upload(source, "/", "clip.mp4", len(PAYLOAD))
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.COMPLETED
        item = multipart_tests.stored(manager)
        assert len(ledger.requests) == len(ledger.messages) == 3
        assert item["size"] == record.current == len(PAYLOAD)
        assert item["sha256"] == hashlib.sha256(PAYLOAD).hexdigest()
        assert len(item["parts"]) == 1
        assert ledger.messages[item["message_id"]].content == PAYLOAD
        thumbnail = item["thumbnail"]
        assert thumbnail["message_id"] != item["message_id"]
        assert ledger.messages[thumbnail["message_id"]].content == THUMBNAIL
        assert thumbnail["sha256"] == hashlib.sha256(THUMBNAIL).hexdigest()
        poster = item["poster"]
        assert poster["message_id"] != item["message_id"]
        assert ledger.messages[poster["message_id"]].content == POSTER
        assert poster["sha256"] == hashlib.sha256(POSTER).hexdigest()
        assert ledger.options[0]["thumbnail"] is None
        assert all(not row["generate_thumbnail"] for row in ledger.options)
        images.assert_awaited_once_with(source, "clip.mp4", background=True)
        assert (
            covers.read(
                covers.preview_cache_dir(manager.cache_dir),
                manager.settings.storage_channel,
                poster["message_id"],
                maximum=covers.MAX_POSTER_BYTES,
            )
            == POSTER
        )
        assert not source.exists()
        assert not any(path.exists() for path in image_paths)
    finally:
        await multipart_tests.dispose(manager)


async def test_lost_poster_reply_reuses_identity_and_does_not_regenerate(
    tmp_path, images, monkeypatch
):
    monkeypatch.setattr(tasks_module, "UPLOAD_RETRY_DELAYS", (0.0, 0.0, 0.0))
    manager, ledger = await manager_for(tmp_path)
    ledger.lose_poster_reply = True
    source = multipart_tests.staged(manager, PAYLOAD)
    try:
        record = await manager.enqueue_upload(source, "/", "clip.mp4", len(PAYLOAD))
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.COMPLETED
        attempts = [
            row for row in ledger.options if row["file_name"] == "tgdrive-poster.jpg"
        ]
        identities = [(row["sender"], row["random_id"]) for row in attempts]
        assert len(identities) == 2
        assert identities[0] == identities[1]
        assert len(ledger.messages) == len(ledger.requests) == 3
        assert images.await_count == 1
        poster_id = multipart_tests.stored(manager)["poster"]["message_id"]
        assert poster_id in ledger.messages
        assert "retry_at" not in record.context
    finally:
        await multipart_tests.dispose(manager)


@pytest.mark.parametrize("available", [False, True], ids=["no-images", "small-only"])
async def test_missing_poster_does_not_block_original(tmp_path, images, available):
    manager, ledger = await manager_for(tmp_path)
    images.return_value = (THUMBNAIL if available else None, None)
    try:
        record = await manager.enqueue_upload(
            multipart_tests.staged(manager, PAYLOAD), "/", "clip.mp4", len(PAYLOAD)
        )
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.COMPLETED
        assert not multipart_tests.stored(manager).get("poster")
        assert len(ledger.messages) == (2 if available else 1)
        assert ledger.options[0]["thumbnail"] is None
        assert ledger.options[0]["generate_thumbnail"] is False
    finally:
        await multipart_tests.dispose(manager)


@pytest.mark.parametrize("failure", ["staging", "upload", "connection"])
async def test_predispatch_poster_failures_fall_back_to_original(
    tmp_path, monkeypatch, images, failure
):
    manager, ledger = await manager_for(tmp_path)
    if failure == "staging":
        stage_image = multipart_transfer._stage_image

        def stage(path, content, **kwargs):
            if path.name.endswith(".poster.jpg"):
                raise OSError("synthetic optional image staging failure")
            stage_image(path, content, **kwargs)

        monkeypatch.setattr(multipart_transfer, "_stage_image", stage)
    else:
        ledger.poster_failure = (
            TelegramConnectionError("synthetic unavailable account", "TEST_ACCOUNT")
            if failure == "connection"
            else OSError("synthetic optional image upload failure")
        )
    source = multipart_tests.staged(manager, PAYLOAD)
    try:
        record = await manager.enqueue_upload(source, "/", "clip.mp4", len(PAYLOAD))
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.COMPLETED
        assert not multipart_tests.stored(manager).get("poster")
        assert len(ledger.messages) == 2
        assert (
            ledger.messages[multipart_tests.stored(manager)["message_id"]].content
            == PAYLOAD
        )
        assert not source.exists()
        assert not any(
            path.exists() for path in multipart_transfer.upload_image_paths(source)
        )
    finally:
        await multipart_tests.dispose(manager)


@pytest.mark.parametrize("flood_seconds", [0, 300], ids=["short-pause", "long-pause"])
async def test_flood_limited_preview_never_fails_a_stored_file(
    tmp_path, images, monkeypatch, flood_seconds
):
    window = multipart_transfer.payload_timeout
    monkeypatch.setattr(multipart_transfer, "payload_timeout", lambda _: window(0.1))
    send_staged = PosterAccount.send_staged
    attempts = []

    async def send(self, *args, **kwargs):
        if kwargs["file_name"] == "tgdrive-poster.jpg":
            attempts.append(kwargs["random_id"])
            if flood_seconds or len(attempts) == 1:
                await kwargs["before_dispatch"]()
                raise FloodWaitError(request=None, capture=flood_seconds)
        return await send_staged(self, *args, **kwargs)

    monkeypatch.setattr(PosterAccount, "send_staged", send)
    manager, ledger = await manager_for(tmp_path)
    manager.keep_previews = AsyncMock()
    source = multipart_tests.staged(manager, PAYLOAD)
    try:
        record = await manager.enqueue_upload(source, "/", "clip.mp4", len(PAYLOAD))
        assert record.task is not None
        await asyncio.wait_for(record.task, 10)
        assert record.status is TransferStatus.COMPLETED
        item = multipart_tests.stored(manager)
        assert ledger.messages[item["message_id"]].content == PAYLOAD
        assert item["thumbnail"]
        failures = item.get("preview_failures") or {}
        if flood_seconds:
            manager.keep_previews.assert_awaited_once_with(
                item["id"], {"poster": POSTER}
            )
            assert "poster" not in item
            assert failures["poster"] == "upload_failed"
            assert len(attempts) == 1
        else:
            manager.keep_previews.assert_not_awaited()
            assert item["poster"] and "poster" not in failures
            assert len(attempts) == 2 and len(set(attempts)) == 1
        assert not source.exists()
    finally:
        await multipart_tests.dispose(manager)


async def test_storyboard_budget_excludes_waiting_behind_other_previews(
    tmp_path, images, monkeypatch
):
    monkeypatch.setattr(covers, "STORYBOARD_TIMEOUT_SECONDS", 0.05)
    budgets = []

    async def run_worker(args, *, slot, run_timeout, on_start=None, **_):
        async with slot:
            if on_start is not None:
                on_start()
            budgets.append(run_timeout)
            meta = b'{"skipped": true}'
            header = covers.STORYBOARD_HEADER
            return header.pack(covers.STORYBOARD_MAGIC, len(meta), 0) + meta, 0

    monkeypatch.setattr(covers, "_run_worker", run_worker)
    slot = covers._background_slots.setdefault(
        asyncio.get_running_loop(), asyncio.Semaphore(1)
    )
    manager, _ = await manager_for(tmp_path)
    await slot.acquire()
    try:
        record = await manager.enqueue_upload(
            multipart_tests.staged(manager, PAYLOAD), "/", "clip.mp4", len(PAYLOAD)
        )
        assert record.task is not None
        # Another upload's preview holds the only slot well past the whole budget.
        done, _pending = await asyncio.wait({record.task}, timeout=0.3)
        assert not done and not budgets
        slot.release()
        await asyncio.wait_for(record.task, 10)
        assert record.status is TransferStatus.COMPLETED
        assert budgets == [0.05]
        # The fake renderer reports a short video, which is remembered.
        assert multipart_tests.stored(manager)["preview_failures"] == {
            "storyboard": "too_short"
        }
    finally:
        await multipart_tests.dispose(manager)


async def test_cancellation_deletes_original_poster_and_owned_image_sources(
    tmp_path, images
):
    manager, ledger = await manager_for(tmp_path)
    ledger.hold_poster = True
    source = multipart_tests.staged(manager, PAYLOAD)
    try:
        record = await manager.enqueue_upload(source, "/", "clip.mp4", len(PAYLOAD))
        await asyncio.wait_for(ledger.both_dispatched.wait(), 2)
        await manager.cancel_job(record.id)
        assert source.exists()
        ledger.release.set()
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.CANCELLED
        assert not ledger.messages
        assert not manager.store.list_directory("/")
        assert not source.exists()
        assert not any(
            path.exists() for path in multipart_transfer.upload_image_paths(source)
        )
        assert all(
            part["deleted"]
            for part in upload_effects(record.context["multipart_plan"])
            if part.get("message_id")
        )
    finally:
        ledger.release.set()
        await multipart_tests.dispose(manager)


async def test_restart_continues_with_the_staged_poster(tmp_path, images):
    manager, ledger = await manager_for(tmp_path)
    ledger.hold_poster = True
    source = multipart_tests.staged(manager, PAYLOAD)
    record = await manager.enqueue_upload(source, "/", "clip.mp4", len(PAYLOAD))
    await asyncio.wait_for(ledger.both_dispatched.wait(), 2)
    poster = record.context["multipart_plan"]["poster"]
    identity = poster["random_id"], poster["sha256"]
    record_id = record.id
    await manager.close()
    requests, messages = dict(ledger.requests), dict(ledger.messages)
    manager.registry.close()
    manager.store.close()
    await manager.pool.stop()
    assert source.exists()
    assert all(path.exists() for path in multipart_transfer.upload_image_paths(source))
    ledger.hold_poster = ledger.hold = False
    ledger.release.set()
    pool = ClientPool(
        [PosterAccount("bot-one", ledger), PosterAccount("bot-two", ledger)]
    )
    await pool.start()
    recovered = TransferManager(
        settings=manager.settings,
        pool=pool,
        store=reopen_store(tmp_path / "drive"),
        registry=multipart_tests.registry_for(tmp_path),
        remote=cast(RemoteClient, SimpleNamespace(close=AsyncMock())),
    )
    try:
        await recovered.recover()
        record = recovered.registry.get(record_id)
        assert record.task is not None
        await asyncio.wait_for(record.task, 2)
        assert record.status == TransferStatus.COMPLETED
        poster = record.context["multipart_plan"]["poster"]
        assert (poster["random_id"], poster["sha256"]) == identity
        # Nothing that Telegram has already is sent again under another identity.
        assert requests.items() <= ledger.requests.items()
        assert messages.items() <= ledger.messages.items()
        assert len(ledger.requests) == len(ledger.messages)
        assert len(recovered.store.list_directory("/")) == 1
        assert images.await_count == 1
        assert not source.exists()
        assert not any(
            path.exists() for path in multipart_transfer.upload_image_paths(source)
        )
    finally:
        await multipart_tests.dispose(recovered)

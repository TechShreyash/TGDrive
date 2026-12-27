"""Previews that Telegram refused with their file are sent quietly later."""

from __future__ import annotations

import asyncio
import itertools
import os
import time
from types import SimpleNamespace

import pytest

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import make_settings
from tests.support.mongo_fixtures import new_store
from tgdrive.media import preview_retry as module
from tgdrive.media.thumbnail_rebuild import ThumbnailRebuild
from tgdrive.media.thumbnails import ThumbnailCache
from tgdrive.transfers.tasks import TransferRegistry, TransferStatus

THUMBNAIL = b"\xff\xd8\xffsmall\xff\xd9"
POSTER = b"\xff\xd8\xfflarge\xff\xd9"
FAILED = {"thumbnail": "upload_failed", "poster": "upload_failed"}


@pytest.fixture
async def drive(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    store = new_store(tmp_path / "store.json")
    registry = TransferRegistry()
    runtime = SimpleNamespace(store=store, pool=object(), registry=registry)
    rebuild = ThumbnailRebuild(settings, lambda: runtime, ThumbnailCache())
    sent: list[tuple[str, bytes]] = []
    refused: list[Exception] = []
    numbers = itertools.count(1001)

    async def upload_sidecar(kind, content, *, meta=None):
        if refused:
            raise refused.pop()
        sent.append((kind, content))
        number = next(numbers)
        return {
            "message_id": number,
            "size": len(content),
            "sha256": "a" * 64,
            "document_id": 10 * number,
            "nonce": "f" * 32,
        }

    monkeypatch.setattr(rebuild, "upload_sidecar", upload_sidecar)
    retry = module.PreviewRetry(settings, lambda: runtime, rebuild)

    def add(name="clip.mp4"):
        number = 1 + len(store.list_directory("/"))
        return store.add_file("/", name, number, 10, preview_failures=FAILED)["id"]

    namespace = SimpleNamespace(
        retry=retry,
        rebuild=rebuild,
        store=store,
        registry=registry,
        sent=sent,
        refused=refused,
        add=add,
    )
    yield namespace
    await namespace.retry.close()
    await rebuild.close()
    await rebuild.thumbnails.close()
    store.close()
    registry.close()


def kept(drive):
    return sorted(path.name for path in drive.retry.directory.iterdir())


async def all_sent(drive):
    async with asyncio.timeout(5):
        while kept(drive):  # noqa: ASYNC110 - bounded observation of the folder.
            await asyncio.sleep(0.01)


async def test_kept_pictures_are_stored_with_their_file_without_reading_it(
    drive, monkeypatch
):
    item_id = drive.add()
    await drive.retry.keep(item_id, {"thumbnail": THUMBNAIL, "poster": POSTER})
    assert kept(drive) == [item_id + ".poster", item_id + ".thumbnail"]
    for path in drive.retry.directory.iterdir():
        assert b"small" not in path.read_bytes() and b"large" not in path.read_bytes()

    # A later start of the server finds them.
    await drive.retry.close()
    monkeypatch.setattr(module, "FIRST_WAIT_SECONDS", 0)
    first = drive.retry
    drive.retry = module.PreviewRetry(first.settings, first.runtime, drive.rebuild)
    await drive.retry.start()
    await all_sent(drive)
    assert drive.sent == [("thumbnail", THUMBNAIL), ("poster", POSTER)]
    item = drive.store.get_file("/" + item_id)
    assert item["thumbnail"]["message_id"] == 1001
    assert item["poster"]["message_id"] == 1002
    assert item.get("preview_failures") is None

    # The same task also takes pictures that arrive afterwards.
    second = drive.add("other.mp4")
    await drive.retry.keep(second, {"thumbnail": THUMBNAIL})
    await all_sent(drive)
    assert drive.store.get_file("/" + second)["preview_failures"] == {
        "poster": "upload_failed"
    }


async def test_a_refused_picture_waits_and_only_the_missing_one_is_sent_again(drive):
    item_id = drive.add()
    await drive.retry.keep(item_id, {"thumbnail": THUMBNAIL, "poster": POSTER})
    drive.refused.append(OSError("Telegram is busy"))
    assert await drive.retry.send_waiting() is True
    assert drive.sent == [] and len(kept(drive)) == 2
    assert drive.store.get_file("/" + item_id)["preview_failures"] == FAILED

    # The owner's rebuild made one of them in the meantime.
    await drive.rebuild.store_assets(
        drive.store.get_file("/" + item_id), {"thumbnail": THUMBNAIL}
    )
    drive.sent.clear()
    assert await drive.retry.send_waiting() is False
    assert drive.sent == [("poster", POSTER)]
    assert kept(drive) == []


async def test_a_round_ends_early_while_telegram_refuses_everything(drive):
    for index in range(5):
        await drive.retry.keep(drive.add(f"{index}.mp4"), {"thumbnail": THUMBNAIL})
    drive.refused.extend(OSError("Telegram is busy") for _ in range(5))
    assert await drive.retry.send_waiting() is True
    assert len(drive.refused) == 5 - module.FAILURES_PER_ROUND
    assert len(kept(drive)) == 5


async def test_pictures_of_removed_files_and_old_pictures_are_dropped(drive):
    trashed, gone, old = drive.add("a.mp4"), "0" * 32, drive.add("c.mp4")
    for item_id in (trashed, gone, old):
        await drive.retry.keep(item_id, {"thumbnail": THUMBNAIL})
    drive.store.set_trashed("/" + trashed, True)
    past = time.time() - module.KEEP_SECONDS - 1
    os.utime(drive.retry.directory / (old + ".thumbnail"), (past, past))
    assert await drive.retry.send_waiting() is False
    assert drive.sent == [] and kept(drive) == []


async def test_transfers_and_a_running_rebuild_come_first(drive, monkeypatch):
    item_id = drive.add()
    await drive.retry.keep(item_id, {"thumbnail": THUMBNAIL})
    drive.rebuild.task = asyncio.create_task(asyncio.sleep(60))
    assert await drive.retry.send_waiting() is True
    drive.rebuild.task.cancel()
    await asyncio.gather(drive.rebuild.task, return_exceptions=True)

    active = await drive.registry.create("uploading")
    active.status = TransferStatus.RUNNING
    pauses = []
    sleep = asyncio.sleep

    async def pause(seconds):
        pauses.append(seconds)
        assert drive.sent == []
        active.status = TransferStatus.COMPLETED
        await sleep(0)

    monkeypatch.setattr(module.asyncio, "sleep", pause)
    assert await drive.retry.send_waiting() is False
    assert pauses[0] == 5 and len(drive.sent) == 1


async def test_the_number_of_kept_pictures_is_limited(drive, monkeypatch):
    monkeypatch.setattr(module, "MAX_PICTURES", 2)
    for name in ("a.mp4", "b.mp4", "c.mp4"):
        await drive.retry.keep(drive.add(name), {"thumbnail": THUMBNAIL})
    assert len(kept(drive)) == 2


async def test_nothing_runs_without_kept_pictures(drive):
    await drive.retry.start()
    assert drive.retry._task is None


async def test_an_upload_that_ends_during_shutdown_keeps_its_picture(drive):
    await drive.retry.close()
    await drive.retry.keep(drive.add(), {"thumbnail": THUMBNAIL})
    assert drive.retry._task is None and len(kept(drive)) == 1


def test_the_running_app_keeps_previews_of_finished_uploads(app_client):
    client, _, runtime, _ = app_client
    assert runtime.transfers.keep_previews == client.app.state.preview_retry.keep

"""Imports from several links become separate jobs with one database write."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest

from tests.transfers.test_multipart_transfers import dispose, manager_for, registry_for
from tests.transfers.test_multipart_transfers import mongo_backend as mongo_backend
from tests.transfers.test_remote_names import source
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.transfers import torrent
from tgdrive.transfers.manager import TransferManager
from tgdrive.transfers.remote import UnsafeRemoteURL
from tgdrive.transfers.tasks import TransferStatus
from tgdrive.transfers.torrent import TorrentError

MAGNET = "magnet:?xt=urn:btih:" + "a" * 40


@pytest.fixture
async def manager(tmp_path) -> AsyncIterator[TransferManager]:
    manager, _ = await manager_for(tmp_path)
    try:
        yield manager
    finally:
        await dispose(manager)


async def test_links_are_saved_together_and_run_on_their_own(
    manager, monkeypatch, tmp_path
):
    saves = AsyncMock(wraps=manager.registry._history_store.save_new_group)
    monkeypatch.setattr(manager.registry._history_store, "save_new_group", saves)
    release = asyncio.Event()

    async def pipeline(record, *, url, destination, filename):
        await release.wait()
        if url.endswith("bad.bin"):
            raise ValueError("This source is gone")
        await manager.registry.update(record.id, status=TransferStatus.COMPLETED)

    monkeypatch.setattr(manager, "_remote_pipeline", pipeline)
    urls = [f"https://files.example/{name}.bin" for name in ("one", "bad", "two")]
    records = await manager.start_links("url", urls, "/", single_threaded=True)
    assert [record.lifecycle.name for record in records] == [
        "one.bin",
        "bad.bin",
        "two.bin",
    ]
    assert saves.await_count == 1
    assert all(record.context["single_threaded"] for record in records)
    assert not any(record.context.get("folder_upload") for record in records)
    assert len({record.id for record in records}) == 3
    assert registry_for(tmp_path).get(records[2].id).context["url"] == urls[2]
    release.set()
    await asyncio.gather(*(record.task for record in records if record.task))
    # One failure never stops the others.
    assert [record.status for record in records] == [
        TransferStatus.COMPLETED,
        TransferStatus.ERROR,
        TransferStatus.COMPLETED,
    ]


async def test_links_beyond_the_transfer_limit_get_no_job(manager, monkeypatch):
    monkeypatch.setattr(manager.registry, "_max_entries", 2)
    monkeypatch.setattr(manager, "_torrent_pipeline", AsyncMock())
    monkeypatch.setattr(torrent, "available", lambda: True)
    records = await manager.start_links(
        "torrent", [MAGNET, MAGNET, MAGNET], "/", select_files=True
    )
    assert len(records) == 2
    assert all(record.context["select_files"] for record in records)


async def test_a_paused_drive_refuses_all_links_before_saving(manager, monkeypatch):
    def refuse():
        raise SettingsProblem("Backups need attention", code="PAUSED", status=409)

    monkeypatch.setattr(manager, "_check_upload_allowed", refuse)
    with pytest.raises(SettingsProblem):
        await manager.start_links("url", ["https://files.example/a"], "/")
    assert manager.registry.list() == []


async def test_links_that_can_never_work_are_refused_at_once(manager):
    manager.remote = source()
    manager.check_link("url", "https://files.example/a.bin")
    manager.check_link("torrent", MAGNET)
    for url in ("http://127.0.0.1/a", "http://[::1]/a", "https://a:b@files.example/"):
        for kind in ("url", "torrent"):
            with pytest.raises((UnsafeRemoteURL, TorrentError)):
                manager.check_link(kind, url)
    with pytest.raises(TorrentError):
        manager.check_link("torrent", "magnet:?dn=nothing")

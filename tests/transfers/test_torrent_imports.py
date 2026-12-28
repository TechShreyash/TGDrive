"""Torrent parents reuse durable upload jobs without duplicating stored files."""

from __future__ import annotations

import asyncio
import fcntl
import os
import time
from itertools import repeat
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from pymongo.errors import ConnectionFailure

from tests.support.mongo_fixtures import FakeMongoBackend, reopen_store
from tests.transfers.test_multipart_transfers import (
    Account,
    dispose,
    manager_for,
    registry_for,
)
from tests.transfers.test_multipart_transfers import mongo_backend as mongo_backend
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.transfers.manager import TransferManager
from tgdrive.transfers.staging import staging_usage
from tgdrive.transfers.tasks import TransferStatus
from tgdrive.transfers.torrent import (
    TorrentCancelled,
    TorrentError,
    TorrentFile,
    TorrentManifest,
    TorrentMetadataTimeout,
    TorrentStalled,
    TorrentTransportError,
)

SOURCE = "magnet:?xt=urn:btih:" + "a" * 40


async def test_transient_download_retries_reuse_reservation_and_release_slot(
    tmp_path, monkeypatch
):
    manager, ledger = await manager_for(tmp_path)
    manifest = TorrentManifest("file.bin", (TorrentFile("file.bin", 4),), 4, False)
    attempts, waits = [], []
    monkeypatch.setattr("tgdrive.transfers.torrent.available", lambda: True)

    async def download(source, directory, *, admit, **_kwargs):
        attempts.append((source, directory))
        await admit(manifest)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "file.bin"
        if len(attempts) == 1:
            path.write_bytes(b"pa")
            raise TorrentTransportError("Synthetic transport timeout")
        assert path.read_bytes() == b"pa"
        path.write_bytes(b"data")
        return manifest

    async def wait(delay, cancel_event):
        parent = next(
            job
            for job in manager.registry.list()
            if job.context.get("kind") == "torrent"
        )
        waits.append(delay)
        assert (
            manager._torrent_slots._value == manager.settings.max_concurrent_transfers
        )
        assert parent.status is TransferStatus.QUEUED
        assert parent.phase == "source_retry_wait"
        assert parent.as_dict()["source_attempt"] == 2
        assert parent.as_dict()["retry_at"] > 0
        durable = manager.registry._durable[parent.id]["lifecycle"]
        assert durable["source_attempt"] == 2
        assert durable["source_retry_at"] == parent.context["source_retry_at"]
        assert staging_usage(manager)[0] == 4
        assert not cancel_event.is_set()

    manager.remote._wait_for_retry = wait
    monkeypatch.setattr("tgdrive.transfers.torrent.download_torrent", download)
    try:
        record = await manager.start_torrent(source=SOURCE, destination="/")
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.COMPLETED, record.error
        assert attempts == [(SOURCE, manager.cache_dir / "torrents" / record.id)] * 2
        assert len(waits) == 1 and 14 <= waits[0] <= 15
        assert len(ledger.messages) == 1
    finally:
        await dispose(manager)


@pytest.mark.parametrize("transient", [False, True])
async def test_permanent_failure_stops_and_transient_failures_use_three_retries(
    tmp_path, monkeypatch, transient
):
    manager, ledger = await manager_for(tmp_path)
    attempts = []
    monkeypatch.setattr("tgdrive.transfers.torrent.available", lambda: True)

    async def failed(*_args, **_kwargs):
        attempts.append(True)
        error = TorrentTransportError if transient else TorrentError
        raise error("Synthetic source failure")

    manager.remote._wait_for_retry = AsyncMock()
    monkeypatch.setattr("tgdrive.transfers.torrent.download_torrent", failed)
    try:
        record = await manager.start_torrent(source=SOURCE, destination="/")
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.ERROR
        assert len(attempts) == (4 if transient else 1)
        assert manager.remote._wait_for_retry.await_count == (3 if transient else 0)
        if transient:
            delays = [
                call.args[0] for call in manager.remote._wait_for_retry.await_args_list
            ]
            assert all(
                expected - 1 <= actual <= expected
                for actual, expected in zip(delays, [15, 30, 60], strict=True)
            )
        assert ledger.calls == []
        assert not record.context.get("restart_retryable")
    finally:
        await dispose(manager)


PAGE = 4096


async def stalling_import(tmp_path, monkeypatch, outcomes):
    """Each attempt writes the next number of pages; only 8 pages finish it."""
    size = 8 * PAGE
    manifest = TorrentManifest(
        "file.bin", (TorrentFile("file.bin", size),), size, False
    )
    manager, ledger = await manager_for(tmp_path)
    settings = cast(Any, manager.settings)
    settings.upload_limit = settings.bot_upload_limit = size
    clock = SimpleNamespace(now=time.time())
    monkeypatch.setattr("tgdrive.transfers.torrent.available", lambda: True)
    monkeypatch.setattr(
        "tgdrive.transfers.torrent_pipeline.time",
        SimpleNamespace(time=lambda: clock.now),
    )

    async def download(_source, directory, *, admit, progress, **_kwargs):
        await admit(manifest)
        received = next(outcomes) * PAGE
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "file.bin").write_bytes(b"x" * received)
        await progress(received, size)
        if received < size:
            raise TorrentStalled("Synthetic stall")
        return manifest

    monkeypatch.setattr("tgdrive.transfers.torrent.download_torrent", download)
    return manager, ledger, clock


async def test_stalled_torrent_waits_without_its_slot_and_unused_space(
    tmp_path, monkeypatch
):
    manager, ledger, clock = await stalling_import(
        tmp_path, monkeypatch, iter([2, 2, 2, 5, 8])
    )
    waits = []

    async def wait(delay, cancel_event):
        assert (
            manager._torrent_slots._value == manager.settings.max_concurrent_transfers
        )
        row = record.as_dict()
        assert row["phase"] == "source_retry_wait" and row["status"] == "queued"
        assert row["source_stalled"] is True and row["retry_at"] > clock.now
        # Only the pieces on disk stay claimed.
        claimed, unwritten = staging_usage(manager)
        assert unwritten == 0 and claimed in {2 * PAGE, 5 * PAGE}
        waits.append(round(delay))
        clock.now += delay

    manager.remote._wait_for_retry = wait
    try:
        record = await manager.start_torrent(source=SOURCE, destination="/")
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.COMPLETED, record.error
        # New data starts the waits over.
        assert waits == [300, 900, 3600, 300]
        assert "source_stalled" not in record.as_dict()
        assert record.context.get("source_attempt") is None
        assert len(ledger.messages) == 1
    finally:
        await dispose(manager)


async def test_torrent_without_new_data_for_a_day_fails(tmp_path, monkeypatch):
    manager, ledger, clock = await stalling_import(tmp_path, monkeypatch, repeat(2))

    async def wait(delay, cancel_event):
        clock.now += delay

    manager.remote._wait_for_retry = wait
    started = clock.now
    try:
        record = await manager.start_torrent(source=SOURCE, destination="/")
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.ERROR
        assert "24 hours" in (record.error or "")
        assert 24 <= (clock.now - started) / 3600 <= 25
        assert ledger.calls == []
    finally:
        await dispose(manager)


async def test_woken_torrent_waits_again_while_storage_is_full(tmp_path, monkeypatch):
    manager, _ledger, clock = await stalling_import(tmp_path, monkeypatch, iter([2, 8]))
    manager.settings.staging_budget_bytes = 10 * PAGE
    waits = []

    async def wait(delay, cancel_event):
        waits.append(round(delay))
        clock.now += delay
        manager._pending_staging["other"] = 7 * PAGE if len(waits) == 1 else 0

    manager.remote._wait_for_retry = wait
    try:
        record = await manager.start_torrent(source=SOURCE, destination="/")
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.COMPLETED, record.error
        assert waits == [300, 900]
    finally:
        await dispose(manager)


async def test_magnet_without_metadata_is_tried_twice(tmp_path, monkeypatch):
    manager, _ledger = await manager_for(tmp_path)
    attempts = []
    monkeypatch.setattr("tgdrive.transfers.torrent.available", lambda: True)

    async def failed(*_args, **_kwargs):
        attempts.append(True)
        raise TorrentMetadataTimeout("No torrent metadata arrived")

    manager.remote._wait_for_retry = AsyncMock()
    monkeypatch.setattr("tgdrive.transfers.torrent.download_torrent", failed)
    try:
        record = await manager.start_torrent(source=SOURCE, destination="/")
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.ERROR
        assert len(attempts) == 2
    finally:
        await dispose(manager)


async def test_cancel_during_torrent_backoff_never_starts_another_attempt(
    tmp_path, monkeypatch
):
    from tgdrive.transfers.remote import RemoteClient

    manager, ledger = await manager_for(tmp_path)
    manager.remote = RemoteClient()
    waiting = asyncio.Event()
    attempts = []
    monkeypatch.setattr("tgdrive.transfers.torrent.available", lambda: True)

    async def failed(*_args, **_kwargs):
        attempts.append(True)
        raise TorrentTransportError("Synthetic timeout")

    original_wait = manager.remote._wait_for_retry

    async def wait(delay, cancel_event):
        waiting.set()
        await original_wait(delay, cancel_event)

    monkeypatch.setattr(manager.remote, "_wait_for_retry", wait)
    monkeypatch.setattr("tgdrive.transfers.torrent.download_torrent", failed)
    try:
        record = await manager.start_torrent(source=SOURCE, destination="/")
        await asyncio.wait_for(waiting.wait(), 2)
        await manager.cancel_job(record.id)
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.CANCELLED
        assert attempts == [True] and ledger.calls == []
        assert (
            manager._torrent_slots._value == manager.settings.max_concurrent_transfers
        )
    finally:
        await dispose(manager)


def torrent_source(monkeypatch, *, manifest=None):
    manifest = manifest or TorrentManifest(
        "Album",
        (TorrentFile("Album/readme.txt", 3), TorrentFile("Album/Disc/song.bin", 3)),
        6,
        True,
        "a" * 40,
    )
    calls = []

    async def download(
        source, directory, *, remote, cancel_event, progress, admit, check_capacity=None
    ):
        calls.append(source)
        await admit(manifest)
        current = 0
        for file in manifest.files:
            target = directory / file.path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"x" * file.size)
            current += file.size
            await progress(current, manifest.total_size)
        return manifest

    monkeypatch.setattr("tgdrive.transfers.torrent.available", lambda: True)
    monkeypatch.setattr("tgdrive.transfers.torrent.download_torrent", download)
    return calls


async def test_nested_torrent_keeps_existing_folder_and_shows_one_task(
    tmp_path, monkeypatch
):
    calls = torrent_source(monkeypatch)
    manager, ledger = await manager_for(tmp_path)
    existing = manager.store.create_folder("/", "Album")
    try:
        record = await manager.start_torrent(source=SOURCE, destination="/")
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.COMPLETED
        tree = record.context["torrent_tree"]
        assert tree["root"]["name"] == "Album (1)"
        assert tree["root"]["id"] != existing["id"]
        assert manager.store.list_directory("/" + existing["id"]) == {}
        assert record.context["destination"] == tree["folders"][""]
        assert [
            item["name"]
            for item in manager.store.list_directory(tree["folders"]["Disc"]).values()
        ] == ["song.bin"]
        assert len(ledger.messages) == 2
        assert calls == [SOURCE]
        assert record.as_dict()["torrent_files"] == {"total": 2, "completed": 2}
        history = await manager.registry.task_history()
        assert history["total_tasks"] == 1
        assert [job["id"] for job in history["jobs"]] == [record.id]
        assert history["jobs"][0]["kind"] == "torrent"
        assert staging_usage(manager) == (0, 0)
    finally:
        await dispose(manager)


@pytest.mark.parametrize("restart", [False, True])
async def test_torrent_retry_skips_completed_files_even_after_child_pruning(
    tmp_path, monkeypatch, restart
):
    calls = torrent_source(monkeypatch)
    monkeypatch.setattr("tgdrive.transfers.tasks.UPLOAD_RETRY_DELAYS", ())
    manager, ledger = await manager_for(tmp_path)
    original = manager._upload_path
    failed = False

    async def fail_second(record, local_path, destination, file_name, size):
        nonlocal failed
        if file_name == "song.bin" and not failed:
            failed = True
            raise ConnectionError("synthetic interrupted upload")
        await original(record, local_path, destination, file_name, size)

    monkeypatch.setattr(manager, "_upload_path", fail_second)
    record = await manager.start_torrent(source=SOURCE, destination="/")
    assert record.task is not None
    await record.task
    assert record.status is TransferStatus.ERROR
    assert record.context["torrent_completed"] == [0]
    # The uploaded file is gone from the disk, so only the other one is reserved.
    left = record.context["torrent_manifest"]["files"][1]["size"]
    assert record.context["staging_size"] == left
    assert record.context["staging_written"] == left
    assert len(ledger.messages) == 1
    await manager.registry._archive([manager.registry.get(f"{record.id}_0")])
    if restart:
        settings = manager.settings
        await dispose(manager)
        pool = ClientPool([Account("bot-one", ledger), Account("bot-two", ledger)])
        await pool.start()
        manager = TransferManager(
            settings=settings,
            pool=pool,
            store=reopen_store(tmp_path / "drive"),
            registry=registry_for(tmp_path),
            remote=manager.remote,
        )
    try:
        if restart:
            await manager.recover()
        retried = await manager.retry_job(record.id)
        assert retried.task is not None
        await retried.task
        assert retried.status is TransferStatus.COMPLETED
        assert retried.context["torrent_completed"] == [0, 1]
        assert len(ledger.messages) == len(ledger.calls) == 2
        assert calls == [SOURCE]
        assert len(manager.store.list_directory("/")) == 1
    finally:
        await dispose(manager)


@pytest.mark.parametrize("per_file", [False, True])
async def test_torrent_limits_reject_before_writing_payload(
    tmp_path, monkeypatch, per_file
):
    torrent_source(monkeypatch)
    manager, ledger = await manager_for(tmp_path)
    if per_file:
        cast(SimpleNamespace, manager.settings).upload_limit = 2
    else:
        manager.settings.staging_budget_bytes = 5
    try:
        record = await manager.start_torrent(source=SOURCE, destination="/")
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.ERROR
        assert not record.context.get("torrent_downloaded")
        assert not (manager.cache_dir / "torrents" / record.id / "Album").exists()
        assert ledger.calls == []
        assert manager.store.list_directory("/") == {}
    finally:
        await dispose(manager)


async def test_cancelling_torrent_download_stops_and_removes_its_stage(
    tmp_path, monkeypatch
):
    ready = asyncio.Event()
    monkeypatch.setattr("tgdrive.transfers.torrent.available", lambda: True)

    async def downloading(source, directory, *, cancel_event, progress, admit, **_):
        manifest = TorrentManifest("file.bin", (TorrentFile("file.bin", 4),), 4, False)
        await admit(manifest)
        directory.mkdir(parents=True)
        (directory / "file.bin").write_bytes(b"part")
        await progress(4, 4)
        ready.set()
        await cancel_event.wait()
        raise TorrentCancelled("cancelled")

    monkeypatch.setattr("tgdrive.transfers.torrent.download_torrent", downloading)
    manager, ledger = await manager_for(tmp_path)
    try:
        record = await manager.start_torrent(source=SOURCE, destination="/")
        await asyncio.wait_for(ready.wait(), 2)
        await manager.cancel_job(record.id)
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.CANCELLED
        assert not (manager.cache_dir / "torrents" / record.id).exists()
        assert ledger.calls == []
        assert staging_usage(manager) == (0, 0)
    finally:
        await dispose(manager)


async def test_cancelled_parent_preserves_error_child_and_its_storage_claim(tmp_path):
    manager, _ = await manager_for(tmp_path)
    try:
        parent = await manager.registry.create(
            "torrent_metadata", context={"kind": "torrent"}
        )
        directory = manager.cache_dir / "torrents" / parent.id
        directory.mkdir(parents=True)
        staged = directory / "retained.bin"
        staged.write_bytes(b"keep")
        parent.context.update(staging_directory=str(directory), staging_size=4)
        child = await manager.registry.create(
            "cleanup_pending",
            context=dict(
                kind="upload",
                torrent_parent_id=parent.id,
                local_path=str(staged),
                send_started=True,
            ),
        )
        await manager.registry.update(child.id, status=TransferStatus.ERROR)
        await manager.registry.update(parent.id, status=TransferStatus.CANCELLED)
        manager._discard_torrent_stage(parent)
        assert staged.read_bytes() == b"keep"
        assert staging_usage(manager) == (4, 0)
        assert manager.registry._retained(parent)
    finally:
        await dispose(manager)


async def test_torrent_resume_counts_retained_allocation_during_zero_hash_progress(
    tmp_path, monkeypatch
):
    manager, ledger = await manager_for(tmp_path)
    cast(SimpleNamespace, manager.settings).upload_limit = 8192
    manager.settings.min_free_bytes = 100
    monkeypatch.setattr("tgdrive.transfers.torrent.available", lambda: True)
    observed = []

    async def resume(source, directory, *, progress, admit, **_):
        directory.mkdir(parents=True)
        payload = directory / "retained.bin"
        with payload.open("wb") as output:
            output.write(b"x" * 4096)
            output.truncate(8192)
        info = payload.stat()
        blocks = getattr(info, "st_blocks", None)
        allocated = min(8192, info.st_size if blocks is None else blocks * 512)
        monkeypatch.setattr(
            "tgdrive.storage.capacity.shutil.disk_usage",
            lambda _: SimpleNamespace(
                total=100 + 8192, used=allocated, free=100 + 8192 - allocated
            ),
        )
        manifest = TorrentManifest(
            "retained.bin", (TorrentFile("retained.bin", 8192),), 8192, False
        )
        parent = next(
            job
            for job in manager.registry.list()
            if job.context.get("kind") == "torrent"
        )
        assert parent.context.get("staging_written", 0) == 0
        await admit(manifest)
        assert parent.context["staging_written"] == allocated
        assert staging_usage(manager) == (8192, 8192 - allocated)
        for current in (0, 1024, min(8192, allocated + 1024)):
            await progress(current, 8192)
            assert parent.current == current
            assert parent.context["staging_written"] == max(allocated, current)
            assert staging_usage(manager) == (8192, 8192 - max(allocated, current))
            observed.append(current)
        raise TorrentError("synthetic stop after verifying resume admission")

    monkeypatch.setattr("tgdrive.transfers.torrent.download_torrent", resume)
    try:
        record = await manager.start_torrent(source=SOURCE, destination="/")
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.ERROR
        assert observed[:2] == [0, 1024]
        assert len(observed) == 3
        assert ledger.calls == []
    finally:
        await dispose(manager)


async def test_busy_torrent_slots_keep_next_queued_and_allow_local_uploads(
    tmp_path, monkeypatch
):
    manager, ledger = await manager_for(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    downloads = []
    monkeypatch.setattr("tgdrive.transfers.torrent.available", lambda: True)

    async def download(source, directory, *, progress, admit, **_):
        manifest = TorrentManifest(
            "torrent.bin", (TorrentFile("torrent.bin", 3),), 3, False
        )
        await admit(manifest)
        downloads.append(directory)
        if len(downloads) == 2:
            entered.set()
        await release.wait()
        directory.mkdir(parents=True)
        (directory / "torrent.bin").write_bytes(b"abc")
        await progress(3, 3)
        return manifest

    monkeypatch.setattr("tgdrive.transfers.torrent.download_torrent", download)
    try:
        torrents = [
            await manager.start_torrent(source=SOURCE, destination="/")
            for _ in range(3)
        ]
        await asyncio.wait_for(entered.wait(), 2)
        local = manager.cache_dir / "device.upload"
        local.write_bytes(b"abc")
        upload = await manager.enqueue_upload(local, "/", "device.bin", 3)
        assert upload.task is not None
        await asyncio.wait_for(upload.task, 2)
        assert upload.status is TransferStatus.COMPLETED
        assert len(downloads) == 2
        assert torrents[2].status is TransferStatus.QUEUED
        assert torrents[2].phase == "torrent_metadata"
        release.set()
        assert all(record.task is not None for record in torrents)
        await asyncio.gather(
            *(cast(asyncio.Task[None], record.task) for record in torrents)
        )
        assert all(record.status is TransferStatus.COMPLETED for record in torrents)
        assert len(ledger.messages) == 4
    finally:
        release.set()
        await dispose(manager)


async def test_chosen_torrent_files_are_the_only_ones_reserved_and_imported(
    tmp_path, monkeypatch
):
    manifest = TorrentManifest(
        "Album",
        (
            TorrentFile("Album/a.txt", 3),
            TorrentFile("Album/Disc/b.bin", 4),
            TorrentFile("Album/Extra/c.bin", 5),
        ),
        12,
        True,
        "a" * 40,
    )
    selections = []

    async def download(
        source, directory, *, remote, cancel_event, progress, admit, check_capacity=None
    ):
        selected = await admit(manifest)
        selections.append(selected)
        for index, file in enumerate(manifest.files):
            if selected is None or index in selected:
                target = directory / file.path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"x" * file.size)
        return manifest

    monkeypatch.setattr("tgdrive.transfers.torrent.available", lambda: True)
    monkeypatch.setattr("tgdrive.transfers.torrent.download_torrent", download)
    manager, ledger = await manager_for(tmp_path)
    try:
        record = await manager.start_torrent(
            source=SOURCE, destination="/", select_files=True
        )
        assert record.task is not None
        await record.task
        # Paused after metadata: nothing reserved, the choice is offered.
        assert record.phase == "torrent_select"
        assert record.context["staging_size"] == 0
        offered = record.as_dict()["torrent_choice"]
        assert [row["path"] for row in offered] == [f.path for f in manifest.files]
        assert not ledger.messages

        for invalid in ([], [0, 0], [3], [-1]):
            with pytest.raises(ValueError):
                await manager.select_torrent_files(record.id, invalid)

        await manager.select_torrent_files(record.id, [2, 0])
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.COMPLETED
        assert selections == [[0, 2]]
        assert record.total == 8
        assert record.as_dict()["torrent_files"] == {"total": 2, "completed": 2}
        tree = record.context["torrent_tree"]
        assert set(tree["folders"]) == {"", "Extra"}  # No empty "Disc" folder.
        # Only the two chosen files reach Telegram (plus any generated covers).
        backend = cast(FakeMongoBackend, manager.store.backend)
        stored = [row for row in backend.db.nodes.rows if row["kind"] == "file"]
        assert sorted(row["name"] for row in stored) == ["a.txt", "c.bin"]
        with pytest.raises(ValueError, match="not waiting"):
            await manager.select_torrent_files(record.id, [1])
    finally:
        await dispose(manager)


async def test_single_file_torrent_starts_without_waiting_for_a_choice(
    tmp_path, monkeypatch
):
    manifest = TorrentManifest(
        "song.bin", (TorrentFile("song.bin", 3),), 3, False, "a" * 40
    )
    torrent_source(monkeypatch, manifest=manifest)
    manager, ledger = await manager_for(tmp_path)
    try:
        record = await manager.start_torrent(
            source=SOURCE, destination="/", select_files=True
        )
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.COMPLETED
        assert len(ledger.messages) == 1
    finally:
        await dispose(manager)


async def test_zero_byte_subfolder_is_omitted_from_choice_and_folder_tree(
    tmp_path, monkeypatch
):
    from tgdrive.transfers import torrent

    source = {
        b"info": {
            b"name": b"Album",
            b"piece length": 16,
            b"pieces": b"x" * 20,
            b"files": [
                {b"length": 3, b"path": [b"a.txt"]},
                {b"length": 0, b"path": [b"EmptySub", b"placeholder.txt"]},
                {b"length": 5, b"path": [b"Extra", b"c.bin"]},
            ],
        }
    }
    manifest = torrent._manifest(source)
    torrent_source(monkeypatch, manifest=manifest)
    manager, _ledger = await manager_for(tmp_path)
    try:
        record = await manager.start_torrent(
            source=SOURCE, destination="/", select_files=True
        )
        assert record.task is not None
        await record.task
        assert record.phase == "torrent_select"
        offered = record.as_dict()["torrent_choice"]
        assert offered == [
            {"path": "Album/a.txt", "size": 3},
            {"path": "Album/Extra/c.bin", "size": 5},
        ]

        await manager.select_torrent_files(record.id, [0, 1])
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.COMPLETED
        tree = record.context["torrent_tree"]
        assert set(tree["folders"]) == {"", "Extra"}
    finally:
        await dispose(manager)


@pytest.mark.parametrize(
    "phase", ["torrent_metadata", "torrent_select", "source_retry_wait"]
)
async def test_restart_fails_queued_torrent_without_reopening_source(
    tmp_path, monkeypatch, phase
):
    calls = torrent_source(monkeypatch)
    manager, ledger = await manager_for(tmp_path)
    if phase == "torrent_select":
        job = await manager.start_torrent(
            source=SOURCE, destination="/", select_files=True
        )
        assert job.task is not None
        await job.task
    else:
        job = await manager.registry.create(
            phase,
            context={
                "kind": "torrent",
                "source_kind": "torrent",
                "source": SOURCE,
                "destination": "/",
                "source_attempt": 3,
                "source_retry_at": time.time() + 30,
            },
        )
    assert job.phase == phase and job.status is TransferStatus.QUEUED
    calls_before_restart = list(calls)
    stage = manager.cache_dir / "torrents" / job.id
    stage.mkdir(parents=True, exist_ok=True)
    (stage / "partial.bin").write_bytes(b"partial")
    manager.registry = registry_for(tmp_path)
    try:
        await manager.recover()
        failed = manager.registry.get(job.id)
        assert failed.status is TransferStatus.ERROR
        assert failed.task is None
        assert failed.as_dict()["interrupted_upload_recovery"] == "start_again"
        assert "torrent_choice" not in failed.as_dict()
        with pytest.raises(ValueError, match="new torrent import"):
            await manager.retry_job(job.id)
        with pytest.raises(ValueError, match="not waiting"):
            await manager.select_torrent_files(job.id, [0])
        assert not stage.exists()
        assert calls == calls_before_restart and ledger.calls == []
    finally:
        await dispose(manager)


async def test_restart_fails_active_torrent_and_child_and_keeps_saved_files(
    tmp_path, monkeypatch
):
    calls = torrent_source(monkeypatch)
    finalizing = asyncio.Event()
    protect_calls = []

    async def protect(revision):
        protect_calls.append(revision)
        if len(protect_calls) == 2:
            finalizing.set()
            await asyncio.Future()
        return revision

    manager, ledger = await manager_for(tmp_path, callback=protect)
    job = await manager.start_torrent(source=SOURCE, destination="/")
    try:
        await asyncio.wait_for(finalizing.wait(), 3)
        # Either file can finish first. Wait until its completion is saved.
        children = [manager.registry.get(f"{job.id}_{index}") for index in range(2)]
        tasks = [child.task for child in children if child.task is not None]
        await asyncio.wait(tasks, timeout=5, return_when=asyncio.FIRST_COMPLETED)
        complete, unfinished = sorted(
            children, key=lambda child: child.status is not TransferStatus.COMPLETED
        )
        saved_snapshot = complete.as_dict()
        assert complete.status is TransferStatus.COMPLETED
        assert unfinished.phase == "finalizing"
        assert job.phase == "torrent_uploading"
        stage = manager.cache_dir / "torrents" / job.id
        assert stage.exists()
        tree = job.context["torrent_tree"]
        published = dict(ledger.messages)
        sends = list(ledger.calls)
        settings = manager.settings
        client = manager.remote
    finally:
        await dispose(manager)

    async def unexpected_delete(*_args, **_kwargs):
        pytest.fail("Startup must not delete Telegram messages")

    monkeypatch.setattr(Account, "delete_messages", unexpected_delete)
    pool = ClientPool([Account("bot-one", ledger), Account("bot-two", ledger)])
    await pool.start()
    manager = TransferManager(
        settings=settings,
        pool=pool,
        store=reopen_store(tmp_path / "drive"),
        registry=registry_for(tmp_path),
        remote=client,
    )
    try:
        await manager.recover()
        for identity in (job.id, unfinished.id):
            failed = manager.registry.get(identity)
            assert failed.status is TransferStatus.ERROR
            assert failed.task is None
            with pytest.raises(ValueError, match="new torrent import"):
                await manager.retry_job(identity)
        assert manager.registry.get(complete.id).as_dict() == saved_snapshot
        assert calls == [SOURCE] and ledger.calls == sends
        assert ledger.messages == published
        assert not stage.exists()
        assert staging_usage(manager) == (0, 0)
        assert len(manager.store.list_directory(tree["folders"]["Disc"])) == 1

        fresh = await manager.start_torrent(source=SOURCE, destination="/")
        assert fresh.id != job.id
        assert fresh.task is not None
        await fresh.task
        assert fresh.status is TransferStatus.COMPLETED
        assert calls == [SOURCE, SOURCE]
        assert {
            item["name"] for item in manager.store.list_directory("/").values()
        } == {"Album", "Album (1)"}
        assert all(ledger.messages[key] == value for key, value in published.items())
    finally:
        await dispose(manager)


async def test_restart_settles_failed_torrent_parent_with_unfinished_child(
    tmp_path, monkeypatch, mongo_backend
):
    manager, ledger = await manager_for(tmp_path)
    parent = await manager.registry.create(
        "torrent_uploading",
        context={
            "kind": "torrent",
            "source_kind": "torrent",
            "source": SOURCE,
            "destination": "/",
        },
    )
    await manager.registry.update(parent.id, status=TransferStatus.ERROR)
    stage = manager.cache_dir / "torrents" / parent.id
    stage.mkdir(parents=True)
    child_path = stage / "partial.bin"
    child_path.write_bytes(b"partial")
    child = await manager.registry.create(
        "cleanup_pending",
        transfer_id=f"{parent.id}_0",
        context={
            "kind": "upload",
            "torrent_parent_id": parent.id,
            "torrent_file_index": 0,
            "local_path": str(child_path),
            "send_started": True,
            "cancel_requested": True,
        },
    )
    manager.registry = registry_for(tmp_path)
    try:
        with monkeypatch.context() as fault:
            replace = mongo_backend.db.jobs.replace_one

            def interrupt_child_write(query, row, **kwargs):
                if query["_id"] == child.id:
                    raise ConnectionFailure("synthetic second-process stop")
                return replace(query, row, **kwargs)

            fault.setattr(mongo_backend.db.jobs, "replace_one", interrupt_child_write)
            with pytest.raises(DatabaseUnavailable):
                await manager.recover()
        manager.registry = registry_for(tmp_path)
        assert (
            manager.registry.get(parent.id).as_dict()["interrupted_upload_recovery"]
            == "start_again"
        )
        assert manager.registry.get(child.id).status is TransferStatus.QUEUED
        assert stage.exists()
        await manager.recover()
        for identity in (parent.id, child.id):
            failed = manager.registry.get(identity)
            assert failed.status is TransferStatus.ERROR and failed.task is None
            with pytest.raises(ValueError, match="new torrent import"):
                await manager.retry_job(identity)
        assert not stage.exists()
        assert ledger.calls == []
    finally:
        await dispose(manager)


async def test_restart_keeps_torrent_workspace_reserved_until_writer_exits(tmp_path):
    manager, ledger = await manager_for(tmp_path)
    record = await manager.registry.create(
        "downloading",
        context={
            "kind": "torrent",
            "source_kind": "torrent",
            "source": SOURCE,
            "destination": "/",
            "staging_size": 8,
            "staging_written": 4,
        },
    )
    stage = manager.cache_dir / "torrents" / record.id
    stage.mkdir(parents=True)
    partial = stage / "partial.bin"
    partial.write_bytes(b"part")
    await manager.registry.update(record.id, status=TransferStatus.RUNNING)
    manager.registry = registry_for(tmp_path)
    try:
        writer = os.open(stage, os.O_RDONLY)
        try:
            fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
            await manager.recover()
            failed = manager.registry.get(record.id)
            assert failed.status is TransferStatus.ERROR and failed.task is None
            assert partial.read_bytes() == b"part"
            assert staging_usage(manager) == (8, 0)
        finally:
            os.close(writer)
        await manager.recover()
        assert not stage.exists()
        assert staging_usage(manager) == (0, 0)
        assert ledger.calls == []
    finally:
        await dispose(manager)

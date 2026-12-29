"""Synthetic, offline regeneration: bounded reads, isolation and owner controls."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import struct
import time
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
from fastapi.testclient import TestClient
from pymongo.errors import AutoReconnect

from tests.support.app_fixtures import FakeRuntime, login, make_settings
from tests.support.mongo_fixtures import (
    commit_unseen_change,
    new_store,
    register_test_backend,
)
from tgdrive.core.errors import TrashedItemError
from tgdrive.media import rebuild_source as source_module
from tgdrive.media import thumbnail_rebuild as module
from tgdrive.media.generated_thumbnails import read, save
from tgdrive.media.posters import poster_identity
from tgdrive.media.thumbnails import Thumbnail, ThumbnailCache
from tgdrive.transfers.tasks import TransferRegistry, TransferStatus
from tgdrive.web.app import create_app

COVER = b"\xff\xd8\xffnew cover\xff\xd9"


@pytest.fixture
async def rebuild(tmp_path):
    settings = make_settings(tmp_path)
    store = new_store(tmp_path / "store.json")
    registry = TransferRegistry()
    runtime = SimpleNamespace(store=store, pool=object(), registry=registry)
    manager = module.ThumbnailRebuild(settings, lambda: runtime, ThumbnailCache())
    yield manager, store, runtime
    await manager.close()
    await manager.thumbnails.close()
    store.close()
    registry.close()


def _install_fake_uploader(manager, monkeypatch):
    next_id = 1000

    async def upload_sidecar(kind: str, content: bytes, *, meta: dict | None = None):
        nonlocal next_id
        next_id += 1
        record = {
            "message_id": next_id,
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "document_id": next_id * 10,
            "nonce": "f" * 32,
        }
        if meta:
            record.update(meta)
        return record

    monkeypatch.setattr(manager, "upload_sidecar", upload_sidecar)


async def test_force_replaces_existing_covers_counts_skips_and_ignores_trash(
    rebuild, monkeypatch
):
    manager, store, _ = rebuild
    _install_fake_uploader(manager, monkeypatch)
    folder = store.create_folder("/", "Nested")
    photo = store.add_file("/" + folder["id"], "photo.jpg", 2, 10)
    store.add_file("/", "notes.txt", 3, 10)
    hidden = store.create_folder("/", "Hidden")
    store.add_file("/" + hidden["id"], "hidden.jpg", 4, 10)
    store.set_trashed("/" + hidden["id"], True)
    save(manager.directory, manager.settings.storage_channel, 2, b"\xff\xd8\xffold")
    calls = []

    async def render(source):
        calls.append(source.data["id"])
        return COVER

    monkeypatch.setattr(manager, "render_file", render)
    await manager.start()
    assert manager.task is not None
    await manager.task
    assert calls == [photo["id"]]
    assert manager.state["status"] == "completed"
    assert manager.state["total"] == manager.state["processed"] == 2
    assert manager.state["generated"] == manager.state["skipped"] == 1
    updated = store.get_file(store.resolve_id(photo["id"]))
    assert updated["message_id"] == 2
    assert (
        read(
            manager.directory,
            manager.settings.storage_channel,
            updated["thumbnail"]["message_id"],
        )
        == COVER
    )
    assert json.loads(manager.path.read_text())["status"] == "completed"
    if os.name == "posix":
        assert manager.path.stat().st_mode & 0o077 == 0


async def test_single_run_yields_to_active_work_and_can_be_cancelled(
    rebuild, monkeypatch
):
    manager, store, runtime = rebuild
    store.add_file("/", "photo.jpg", 2, 10)
    active = await runtime.registry.create("uploading")
    active.status = TransferStatus.RUNNING
    calls = []

    async def render(source):
        calls.append(source)
        return COVER

    monkeypatch.setattr(manager, "render_file", render)
    waiting = asyncio.Event()
    persist_progress = manager.persist_progress

    async def observe_wait():
        if manager.state["phase"] == "Waiting for active transfers or playback":
            waiting.set()
        await persist_progress()

    monkeypatch.setattr(manager, "persist_progress", observe_wait)
    first, second = await asyncio.gather(manager.start(), manager.start())
    assert first["id"] == second["id"]
    await asyncio.wait_for(waiting.wait(), 2)
    assert not calls
    stopped = await manager.cancel()
    assert stopped["status"] == "cancelled"
    assert stopped["processed"] == 0
    assert manager.task.done()


async def test_sparse_reader_bounds_origin_work_and_reuses_hot_blocks(
    rebuild, monkeypatch
):
    manager, store, _ = rebuild
    item = store.add_file("/", "movie.mov", 9, 5 * 1024**3)
    manager.drive_id = store.drive_id
    manager.state["source_bytes"] = 0
    source = module.RebuildSource(manager, item)
    source.budget = module.BLOCK
    calls = []

    async def fetch(pool, channel, data, start, length, authorize, *, background):
        assert background is True
        await authorize()
        calls.append((start, length))
        return b"x" * length

    monkeypatch.setattr(source_module, "read_range", fetch)
    monkeypatch.setattr(source_module, "RATE", 10**12)
    offset = 3 * 1024**3
    assert await source.read(offset, 16) == b"x" * 16
    assert await source.read(offset + 10, 16) == b"x" * 16
    with pytest.raises(module.SourceLimit):
        await source.read(offset + module.BLOCK, 1)
    assert calls == [(offset, module.BLOCK)]
    assert manager.state["source_bytes"] == module.BLOCK
    store.set_trashed(store.resolve_id(item["id"]), True)
    with pytest.raises(TrashedItemError):
        await source.read(offset, 1)


async def test_loopback_decoder_source_checks_token_and_exact_http_ranges(
    rebuild, monkeypatch
):
    manager, store, _ = rebuild
    item = store.add_file("/", "picture.png", 10, 6)
    manager.drive_id = store.drive_id

    async def fetch(*args, **kwargs):
        return b"abcdef"

    monkeypatch.setattr(source_module, "read_range", fetch)
    monkeypatch.setattr(source_module, "RATE", 10**12)
    source = module.RebuildSource(manager, item)
    url = await source.open()
    try:
        async with aiohttp.ClientSession() as client:
            async with client.get(url, headers={"Range": "bytes=2-4"}) as response:
                assert response.status == 206
                assert response.headers["Content-Range"] == "bytes 2-4/6"
                assert await response.read() == b"cde"
            async with client.head(url) as response:
                assert response.headers["Content-Length"] == "6"
                assert await response.read() == b""
            async with client.get(url + "wrong") as response:
                assert response.status == 404
            async with client.get(url, headers={"Range": "bytes=99-"}) as response:
                assert response.status == 416
    finally:
        await source.close()


@pytest.mark.parametrize("name", ["photo.png", "movie.mov"])
async def test_native_rebuild_uses_selected_bytes_and_preserves_originals(
    rebuild, monkeypatch, name
):
    from tests.support.book_samples import png

    if not shutil.which("ffmpeg"):
        pytest.skip("native decoder unavailable")
    manager, store, _ = rebuild
    _install_fake_uploader(manager, monkeypatch)
    original = (
        png()
        if name.endswith("png")
        else (
            Path(__file__).resolve().parents[1] / "fixtures/movtext-subtitles.mp4"
        ).read_bytes()
    )
    item = store.add_file("/", name, 12, len(original))
    calls = []

    async def fetch(pool, channel, data, start, count, authorize, *, background):
        assert background is True
        await authorize()
        calls.append((start, count))
        return original[start : start + count]

    monkeypatch.setattr(source_module, "read_range", fetch)
    monkeypatch.setattr(source_module, "RATE", 10**12)
    await manager.start()
    assert manager.task is not None
    await manager.task
    assert manager.state["generated"] == 1, manager.snapshot()
    assert manager.state["failed"] == manager.state["skipped"] == 0
    updated = store.get_file(store.resolve_id(item["id"]))
    assert read(
        manager.directory,
        manager.settings.storage_channel,
        updated["thumbnail"]["message_id"],
    )
    assert sum(count for _, count in calls) < 4 * module.BLOCK
    assert original.startswith(b"\x89PNG" if name.endswith("png") else b"\x00")
    assert not list(manager.directory.glob(".repair-*.source"))


@pytest.mark.parametrize("suffix", [".heic", ".png", ".tif", ".webp"])
async def test_rebuild_reads_each_source_byte_once_from_local_staging(
    rebuild, monkeypatch, suffix
):
    manager, store, _ = rebuild
    _install_fake_uploader(manager, monkeypatch)
    original = bytes(range(256)) * 6000
    store.add_file("/", "photo" + suffix, 12, len(original))
    reads = []

    async def fetch(pool, channel, data, start, count, authorize, *, background):
        reads.append((start, count))
        return original[start : start + count]

    async def generate(path, name, *, background, remote_url=None, **_):
        assert remote_url is None and name.endswith(suffix)
        assert path.read_bytes() == original
        return b"\xff\xd8\xffnew\xff\xd9"

    monkeypatch.setattr(source_module, "read_range", fetch)
    monkeypatch.setattr(source_module, "RATE", 10**12)
    monkeypatch.setattr(module.covers, "generate", generate)
    await manager.start()
    assert manager.task is not None
    await manager.task
    assert manager.state["thumbnails_generated"] == 1, manager.snapshot()
    assert sum(count for _, count in reads) == len(original)
    assert not list(manager.directory.glob(".repair-*.source"))


async def test_failed_optional_render_retains_existing_thumbnail(rebuild, monkeypatch):
    manager, store, _ = rebuild
    store.add_file("/", "broken.jpg", 3, 1)
    save(manager.directory, manager.settings.storage_channel, 3, COVER)

    async def render(source):
        return None

    monkeypatch.setattr(manager, "render_file", render)
    await manager.start()
    assert manager.task is not None
    await manager.task
    assert manager.state["skipped"] == 1
    assert manager.state["status"] == "completed"
    assert read(manager.directory, manager.settings.storage_channel, 3) == COVER


@pytest.mark.parametrize(
    "poster_result", ["valid", "invalid", "unavailable", "decode_failure"]
)
async def test_rebuild_prefers_verified_poster_and_retains_native_fallback(
    rebuild, monkeypatch, poster_result
):
    manager, store, _ = rebuild
    _install_fake_uploader(manager, monkeypatch)
    poster = dict(
        message_id=21,
        size=len(COVER),
        sha256=hashlib.sha256(COVER).hexdigest(),
        document_id=1234,
        nonce="a" * 32,
    )
    item = store.add_file("/", "large.mkv", 20, 9_000_000_000, poster=poster)
    reads, renders = [], []

    async def fetch(pool, channel, data, start, count, authorize, *, background):
        assert background and data["message_id"] == poster["message_id"]
        await authorize()
        reads.append(count)
        if poster_result == "unavailable":
            raise OSError("isolated transport outage")
        return COVER if poster_result != "invalid" else COVER[:-1] + b"x"

    async def generate(path, name, **kwargs):
        renders.append((name, kwargs.get("remote_url")))
        if name == "cover.jpg":
            assert path.read_bytes() == COVER
            return None if poster_result == "decode_failure" else COVER
        return COVER

    monkeypatch.setattr("tgdrive.media.file_range.read_range", fetch)
    monkeypatch.setattr(module.covers, "generate", generate)
    await manager.start()
    assert manager.task is not None
    await manager.task
    assert manager.state["generated"] == 1 and manager.state["skipped"] == 0
    assert reads == [len(COVER)]
    updated = store.get_file(store.resolve_id(item["id"]))
    assert (
        read(
            manager.directory,
            manager.settings.storage_channel,
            updated["thumbnail"]["message_id"],
        )
        == COVER
    )
    if poster_result == "valid":
        assert renders == [("cover.jpg", None)]
    else:
        assert renders[-1][0] == "large.mkv" and renders[-1][1]
    assert not list(manager.directory.glob(".repair-*.source"))


async def test_poster_retries_reuse_verified_bytes_and_keep_admission(
    rebuild, monkeypatch
):
    manager, store, _ = rebuild
    _install_fake_uploader(manager, monkeypatch)
    poster = dict(
        message_id=21, size=len(COVER), sha256=hashlib.sha256(COVER).hexdigest()
    )
    item = store.add_file("/", "large.mkv", 20, module.BLOCK, poster=poster)
    manager.drive_id = store.drive_id
    source = module.RebuildSource(manager, item)
    reads, renders = [], []

    async def fetch(*args, **kwargs):
        reads.append(True)
        return COVER

    async def render(content, *, authorize, background):
        await authorize()
        renders.append(content)
        if len(renders) == 1:
            source.deferred = True
            return None
        return COVER

    async def no_cover(*args, **kwargs):
        return None

    monkeypatch.setattr("tgdrive.media.file_range.read_range", fetch)
    monkeypatch.setattr(manager.staging, "render_image", render)
    monkeypatch.setattr(module.covers, "generate", no_cover)
    assert await manager.render_when_runnable(source) == COVER
    assert len(reads) == 1 and renders == [COVER, COVER]
    assert source.admitted_bytes == source.used == len(COVER)
    assert source.cover_version == poster_identity(item)
    source.budget = len(COVER)
    with pytest.raises(module.SourceLimit, match="Source read budget reached"):
        await source.read(0, 1)


async def test_poster_budget_and_identity_fail_before_publication(rebuild, monkeypatch):
    manager, store, _ = rebuild
    _install_fake_uploader(manager, monkeypatch)
    poster = dict(
        message_id=21, size=len(COVER), sha256=hashlib.sha256(COVER).hexdigest()
    )
    item = store.add_file("/", "large.mkv", 20, module.BLOCK, poster=poster)
    manager.drive_id = store.drive_id
    source = module.RebuildSource(manager, item)
    source.budget = 0
    with pytest.raises(module.SourceLimit, match="Source read budget reached"):
        await source.read_poster()
    original = store.get_file

    def changed(path, **kwargs):
        data = original(path, **kwargs)
        return {**data, "poster": {**data["poster"], "nonce": "a" * 32}}

    monkeypatch.setattr(store, "get_file", changed)
    commit_unseen_change(store)
    with pytest.raises(module.SourceLimit, match="File removed or changed"):
        await source.read_poster()
    assert source.admitted_bytes == source.used == 0


@pytest.mark.parametrize("cancel", [False, True])
async def test_foreground_after_native_admission_defers_without_skipping(
    rebuild, monkeypatch, cancel
):

    if not shutil.which("ffmpeg"):
        pytest.skip("native decoder unavailable")
    manager, store, runtime = rebuild
    # A kind that is read while it renders: a few white pixels.
    payload = struct.pack("<2s4I2i2H", b"BM", 246, 0, 54, 40, 8, 8, 1, 24) + bytes(24)
    payload += b"\xff" * 192
    item = store.add_file("/", "picture.bmp", 10, len(payload))
    foreground = False
    runtime.pool = SimpleNamespace(
        performance_snapshot=lambda: {"active": int(foreground)}
    )
    monkeypatch.setattr(source_module, "RATE", 10**12)
    fetches = []

    async def fetch(pool, channel, data, start, count, authorize, *, background):
        await authorize()
        fetches.append((start, count))
        return payload[start : start + count]

    monkeypatch.setattr(source_module, "read_range", fetch)
    _install_fake_uploader(manager, monkeypatch)
    generate = module.covers.generate
    attempts = 0

    def foreground_started():
        nonlocal foreground
        foreground = True

    async def render(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        return await generate(
            *args, **kwargs, on_start=foreground_started if attempts == 1 else None
        )

    monkeypatch.setattr(module.covers, "generate", render)
    sources = []
    render_file = manager.render_file

    async def track_source(source):
        sources.append(source)
        return await render_file(source)

    monkeypatch.setattr(manager, "render_file", track_source)
    waiting = asyncio.Event()
    persist_progress = manager.persist_progress

    async def observe_wait():
        if manager.state["phase"] == "Waiting for active transfers or playback":
            waiting.set()
        await persist_progress()

    monkeypatch.setattr(manager, "persist_progress", observe_wait)
    await manager.start()
    assert manager.task is not None
    await asyncio.wait_for(waiting.wait(), 5)
    assert sources[0].runner is None
    assert not module.covers._background_slots[asyncio.get_running_loop()].locked()
    assert not list(manager.directory.glob(".repair-*.source"))
    assert not fetches
    assert manager.state["processed"] == manager.state["skipped"] == 0
    if cancel:
        await asyncio.wait_for(manager.cancel(), 2)
        assert manager.state["status"] == "cancelled"
        assert len(sources) == 1
    else:
        foreground = False
        await asyncio.wait_for(manager.task, 5)
        assert attempts == 2 and sources[0] is sources[1]
        assert sources[0].admitted_bytes == len(payload)
        assert manager.state["generated"] == 1
        assert manager.state["processed"] == 1
        assert manager.state["source_bytes"] == len(payload)
        updated = store.get_file(store.resolve_id(item["id"]))
        assert read(
            manager.directory,
            manager.settings.storage_channel,
            updated["thumbnail"]["message_id"],
        )
    assert manager.state["skipped"] == manager.state["failed"] == 0


async def test_interrupted_source_read_does_not_refund_its_budget(rebuild, monkeypatch):
    manager, store, _ = rebuild
    item = store.add_file("/", "picture.png", 10, module.BLOCK)
    manager.drive_id = store.drive_id
    source = module.RebuildSource(manager, item)
    source.budget = module.BLOCK
    started, cleaned = asyncio.Event(), asyncio.Event()

    async def fetch(*args, **kwargs):
        started.set()
        try:
            await asyncio.Future()
        finally:
            cleaned.set()

    monkeypatch.setattr(source_module, "read_range", fetch)
    task = asyncio.create_task(source.read(0, 1))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned.is_set()
    with pytest.raises(module.SourceLimit, match="Source read budget reached"):
        await source.read(0, 1)
    assert source.admitted_bytes == module.BLOCK
    assert source.used == manager.state["source_bytes"] == 0


async def test_pdf_deferral_closes_staging_before_wait_and_reuses_source(
    rebuild, monkeypatch
):
    manager, store, runtime = rebuild
    item = store.add_file("/", "document.pdf", 10, 2 * module.BLOCK)
    manager.drive_id = store.drive_id
    source = module.RebuildSource(manager, item)
    source.budget = 2 * module.BLOCK
    foreground = False
    runtime.pool = SimpleNamespace(
        performance_snapshot=lambda: {"active": int(foreground)}
    )
    monkeypatch.setattr(source_module, "RATE", 10**12)
    opened = []
    open_source = manager.staging._open_source

    def track_source(*args, **kwargs):
        result = open_source(*args, **kwargs)
        opened.append(result)
        return result

    monkeypatch.setattr(manager.staging, "_open_source", track_source)
    fetches = []

    async def fetch(pool, channel, data, start, count, authorize, *, background):
        nonlocal foreground
        fetches.append(start)
        foreground = start == 0
        return b"x" * count

    monkeypatch.setattr(source_module, "read_range", fetch)

    async def wait_turn():
        nonlocal foreground
        assert foreground
        assert all(output.closed and not path.exists() for output, path in opened)
        foreground = False

    monkeypatch.setattr(manager, "wait_turn", wait_turn)

    async def generate(*args, **kwargs):
        return COVER

    monkeypatch.setattr(module.covers, "generate", generate)
    assert await manager.render_when_runnable(source) == COVER
    assert fetches == [0, module.BLOCK]
    assert len(opened) == 2
    assert all(output.closed and not path.exists() for output, path in opened)
    assert source.used == source.admitted_bytes == manager.state["source_bytes"]
    assert source.used == 2 * module.BLOCK


async def test_loopback_cleanup_drains_before_repeated_cancellation_returns(
    rebuild, monkeypatch
):
    manager, store, _ = rebuild
    item = store.add_file("/", "picture.png", 10, 10)
    source = module.RebuildSource(manager, item)
    cleaning, release, cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def cleanup():
        cleaning.set()
        await release.wait()
        cleaned.set()

    monkeypatch.setattr(source, "runner", SimpleNamespace(cleanup=cleanup))
    pending = asyncio.create_task(source.close())
    await asyncio.wait_for(cleaning.wait(), 2)
    pending.cancel()
    await asyncio.sleep(0)
    pending.cancel()
    assert not pending.done() and not cleaned.is_set()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(pending, 2)
    assert cleaned.is_set()


async def test_retries_reuse_hot_blocks_identity_and_cumulative_budget(
    rebuild, monkeypatch
):
    manager, store, _ = rebuild
    item = store.add_file("/", "movie.mkv", 10, 3 * module.BLOCK)
    manager.drive_id = store.drive_id
    source = module.RebuildSource(manager, item)
    source.budget = 2 * module.BLOCK
    monkeypatch.setattr(source_module, "RATE", 10**12)
    fetches = []

    async def fetch(pool, channel, data, start, count, authorize, *, background):
        fetches.append(start)
        return b"x" * count

    monkeypatch.setattr(source_module, "read_range", fetch)
    attempts = 0

    async def render(current):
        nonlocal attempts
        attempts += 1
        assert current is source
        assert await current.read(0, 1) == b"x"
        if attempts == 1:
            current.deferred = True
            raise module.SourceDeferred
        assert await current.read(module.BLOCK, 1) == b"x"
        await current.read(2 * module.BLOCK, 1)

    monkeypatch.setattr(manager, "render_file", render)
    with pytest.raises(module.SourceLimit, match="Source read budget reached"):
        await manager.render_when_runnable(source)
    assert attempts == 2
    assert fetches == [0, module.BLOCK]
    assert source.used == source.admitted_bytes == 2 * module.BLOCK


@pytest.mark.parametrize("timeout", [False, True])
@pytest.mark.parametrize("limit", ["budget", "identity"])
async def test_http_source_limit_takes_precedence_over_transient_deferral(
    rebuild, monkeypatch, timeout, limit
):
    manager, store, runtime = rebuild
    item = store.add_file("/", "picture.png", 10, 10)
    manager.drive_id = store.drive_id
    source = module.RebuildSource(manager, item)
    source.budget = 0
    if limit == "identity":
        manager.drive_id = "changed"
    runtime.pool = SimpleNamespace(performance_snapshot=lambda: {"active": 1})

    async def render(current):
        url = await current.open()
        try:
            async with (
                aiohttp.ClientSession() as client,
                client.get(url) as response,
            ):
                if limit == "identity":
                    assert response.status == 409
                    await response.read()
                else:
                    with pytest.raises(aiohttp.ClientPayloadError):
                        await response.read()
            current.deferred = True
            if timeout:
                raise TimeoutError
        finally:
            await current.close()

    monkeypatch.setattr(manager, "render_file", render)
    reason = (
        "File removed or changed"
        if limit == "identity"
        else "Source read budget reached"
    )
    with pytest.raises(module.SourceLimit, match=reason):
        await manager.render_when_runnable(source)
    assert source.admitted_bytes == source.used == 0
    assert source.runner is None


async def test_active_render_budget_is_cumulative_and_excludes_only_policy_wait(
    rebuild, monkeypatch
):
    manager, store, _ = rebuild
    item = store.add_file("/", "movie.mkv", 10, 10)
    manager.drive_id = store.drive_id
    source = module.RebuildSource(manager, item)
    clock = 0.0
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock))
    attempts = 0
    waits = 0

    async def render(current):
        nonlocal attempts, clock
        attempts += 1
        clock += 500
        current.deferred = True
        raise module.SourceDeferred

    async def wait_turn():
        nonlocal clock, waits
        waits += 1
        clock += 2000

    monkeypatch.setattr(manager, "render_file", render)
    monkeypatch.setattr(manager, "wait_turn", wait_turn)
    with pytest.raises(
        module.SourceLimit, match="Thumbnail rendering time budget reached"
    ):
        await manager.render_when_runnable(source)
    assert attempts == 2 and waits == 1


async def test_restart_retains_progress_and_cursor_as_paused_without_autostart(
    rebuild, monkeypatch
):
    manager, store, _ = rebuild
    first = store.add_file("/", "a.jpg", 2, 10)
    second = store.add_file("/", "b.jpg", 3, 10)
    first_id, second_id = sorted([first["id"], second["id"]])
    manager.state.update(
        status="running",
        mode="missing_or_failed",
        phase="Regenerating thumbnails, posters, and storyboards",
        total=2,
        processed=1,
        generated=1,
        thumbnails_generated=1,
        cursor=first_id,
        elapsed_seconds=12.5,
    )
    await manager.persist()
    restored = module.ThumbnailRebuild(
        manager.settings, manager.runtime, manager.thumbnails
    )
    await restored.restore()
    snap = restored.snapshot()
    assert snap["status"] == "paused"
    assert snap["processed"] == 1
    assert snap["cursor"] == first_id
    assert snap["elapsed_seconds"] == 12.5
    before_resume = restored.task
    assert before_resume is None

    seen = []

    async def render(source):
        seen.append(source.data["id"])
        return COVER

    monkeypatch.setattr(restored, "render_file", render)
    _install_fake_uploader(restored, monkeypatch)
    resumed = await restored.resume()
    assert resumed["status"] == "running"
    assert restored.task is not None
    await restored.task
    assert seen == [second_id]
    assert restored.snapshot()["status"] == "completed"
    assert restored.snapshot()["processed"] == 2
    assert restored.snapshot()["thumbnails_generated"] == 2


async def test_mode_selection_missing_or_failed_vs_force(rebuild, monkeypatch):
    manager, store, _ = rebuild
    thumb_doc = dict(
        message_id=50,
        size=len(COVER),
        sha256=hashlib.sha256(COVER).hexdigest(),
        document_id=500,
        nonce="b" * 32,
    )
    poster_doc = dict(
        message_id=51,
        size=len(COVER),
        sha256=hashlib.sha256(COVER).hexdigest(),
        document_id=501,
        nonce="c" * 32,
    )
    sb_doc = dict(
        message_id=52,
        size=len(COVER),
        sha256=hashlib.sha256(COVER).hexdigest(),
        document_id=502,
        nonce="d" * 32,
        cols=2,
        rows=2,
        count=4,
        interval_sec=5,
        tile_w=240,
        tile_h=150,
    )
    complete_video = store.add_file(
        "/",
        "done.mp4",
        10,
        100,
        thumbnail=thumb_doc,
        poster=poster_doc,
        storyboard=sb_doc,
    )
    missing_thumb_video = store.add_file(
        "/", "missing_thumb.mp4", 11, 100, poster=poster_doc, storyboard=sb_doc
    )
    older_shape_video = store.add_file(
        "/",
        "older_shape.mp4",
        12,
        100,
        thumbnail=thumb_doc,
        poster=poster_doc,
        storyboard={**sb_doc, "tile_w": 160, "tile_h": 90},
    )
    seen = []

    async def render(source):
        seen.append(
            (
                source.data["id"],
                source.mode,
                source.need_thumb,
                source.need_poster,
                source.need_storyboard,
            )
        )
        return COVER

    monkeypatch.setattr(manager, "render_file", render)
    _install_fake_uploader(manager, monkeypatch)
    await manager.start(mode="missing_or_failed")
    assert manager.task is not None
    await manager.task
    # The rebuild goes by file ID, and those are random.
    assert sorted(seen) == sorted(
        [
            (missing_thumb_video["id"], "missing_or_failed", True, False, False),
            (older_shape_video["id"], "missing_or_failed", False, False, True),
        ]
    )
    assert manager.state["skipped"] == 1

    seen.clear()
    await manager.start(mode="force")
    assert manager.task is not None
    await manager.task
    assert {row[0] for row in seen} == {
        complete_video["id"],
        missing_thumb_video["id"],
        older_shape_video["id"],
    }
    assert all(row[1:] == ("force", True, True, True) for row in seen)


async def test_pause_and_resume_persists_cursor_and_full_failure_list(
    rebuild, monkeypatch
):
    manager, store, _ = rebuild
    for i in range(8):
        store.add_file("/", f"file_{i}.jpg", 20 + i, 10)
    paused_event = asyncio.Event()
    calls = 0

    async def render(source):
        nonlocal calls
        calls += 1
        if calls == 7:
            paused_event.set()
            await asyncio.sleep(5)
        return None

    monkeypatch.setattr(manager, "render_file", render)
    _install_fake_uploader(manager, monkeypatch)
    await manager.start(mode="force")
    await asyncio.wait_for(paused_event.wait(), 5)
    paused = await manager.pause()
    assert paused["status"] == "paused"
    assert paused["processed"] == 6
    # Full list of failed/skipped files is preserved (not truncated to 5).
    assert len(paused["failed_files"]) == 6
    assert paused["cursor"] is not None

    monkeypatch.setattr(manager, "render_file", lambda _source: asyncio.sleep(0, COVER))
    _install_fake_uploader(manager, monkeypatch)
    await manager.resume()
    assert manager.task is not None
    await manager.task
    done = manager.snapshot()
    assert done["status"] == "completed"
    assert done["processed"] == 8
    assert done["thumbnails_generated"] == 2
    assert len(done["failed_files"]) == 6


async def test_set_file_previews_updates_pointers_without_touching_original(rebuild):
    _, store, _ = rebuild
    item = store.add_file("/", "clip.mp4", 30, 1000)
    old_thumb = dict(
        message_id=31,
        size=len(COVER),
        sha256=hashlib.sha256(COVER).hexdigest(),
        document_id=310,
        nonce="1" * 32,
    )
    new_thumb = dict(
        message_id=32,
        size=len(COVER),
        sha256=hashlib.sha256(COVER).hexdigest(),
        document_id=320,
        nonce="2" * 32,
    )
    store.set_file_previews("/" + item["id"], thumbnail=old_thumb)
    assert store.get_file("/" + item["id"])["thumbnail"]["message_id"] == 31
    store.set_file_previews("/" + item["id"], thumbnail=new_thumb)
    updated = store.get_file("/" + item["id"])
    assert updated["thumbnail"]["message_id"] == 32
    assert updated["message_id"] == 30
    assert updated["size"] == 1000


async def test_updating_one_preview_keeps_the_others(rebuild):
    _, store, _ = rebuild
    item = store.add_file("/", "movie.mp4", 30, 1000)
    path = "/" + item["id"]

    def pointer(message_id):
        return {
            "message_id": message_id,
            "size": 200,
            "sha256": f"{message_id:064x}",
            "document_id": message_id * 10,
            "nonce": f"{message_id:032x}",
        }

    thumbnail, poster = pointer(31), pointer(32)
    store.set_file_previews(path, thumbnail=thumbnail)
    store.set_file_previews(path, poster=poster)
    store.set_file_previews(path, preview_failures={"storyboard": "source_limit"})
    updated = store.get_file(path)
    assert updated["thumbnail"] == thumbnail
    assert updated["poster"] == poster
    assert updated["preview_failures"] == {"storyboard": "source_limit"}
    store.set_file_previews(path, preview_failures=None)
    updated = store.get_file(path)
    assert updated["thumbnail"] == thumbnail and updated["poster"] == poster
    assert "preview_failures" not in updated


async def test_pdf_256_mib_cap_and_video_64_mib_storyboard_cap(rebuild, monkeypatch):
    manager, store, _ = rebuild
    big_pdf = store.add_file("/", "huge.pdf", 40, module.PDF_BUDGET + 1)
    source = module.RebuildSource(manager, big_pdf)
    with pytest.raises(module.SourceLimit, match="256 MiB"):
        await manager.render_file(source)

    big_video = store.add_file("/", "huge.mp4", 41, module.SOURCE_BUDGET + 1)
    vsource = module.RebuildSource(
        manager,
        big_video,
        mode="force",
        need_thumb=False,
        need_poster=False,
        need_storyboard=True,
    )
    result = await manager._render_storyboard(vsource)
    assert result == {"failures": {"storyboard": "source_limit"}}


async def test_force_invalidates_the_small_cover_cache():
    cache = ThumbnailCache()
    key = (-100, 2, 100, ())

    async def old():
        return Thumbnail(b"old", "image/jpeg")

    async def new():
        return Thumbnail(b"new", "image/jpeg")

    await cache.get(key, old)
    await cache.invalidate_file(-100, 2)
    thumbnail = await cache.get(key, new)
    assert thumbnail is not None and thumbnail.content == b"new"
    assert cache.bytes == 3
    await cache.close()


def test_rebuild_routes_require_owner_confirmation_and_offer_progress(
    tmp_path, monkeypatch
):
    settings = make_settings(tmp_path)
    store = new_store(tmp_path / "store.json")
    runtime = FakeRuntime(store)
    register_test_backend(monkeypatch, settings, runtime.mongo)
    app = create_app(settings, runtime=runtime)
    url = "/api/v1/settings/thumbnails/rebuild"
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get(url).status_code == 401
        assert client.post(url, json={"confirmed": True}).status_code == 401
        login(client)
        assert client.post(url, json={"confirmed": False}).status_code == 422
        assert client.post(url, json={}).status_code == 422
        assert client.get(url).json()["status"] == "idle"
        response = client.post(url, json={"confirmed": True, "mode": "force"})
        assert response.status_code == 202
        assert response.json()["id"]
        assert response.json()["mode"] == "force"
        assert client.post(url + "/pause", json={}).status_code == 200
        assert client.post(url + "/resume", json={}).status_code == 200
        assert client.post(url + "/cancel", json={}).status_code == 200
    store.close()


def test_rebuild_state_preserves_last_snapshot_when_backing_is_unavailable(tmp_path):
    probe = tmp_path / "probe"
    probe.mkdir()
    path = tmp_path / "data" / "thumbnail-rebuild.json"
    module.write_state(path, {"status": "idle"}, backing_capacity_dir=probe)
    previous = path.read_bytes()
    (probe / "unexpected").write_bytes(b"x")
    with pytest.raises(OSError):
        module.write_state(path, {"status": "running"}, backing_capacity_dir=probe)
    assert path.read_bytes() == previous
    assert not list(path.parent.glob(".thumbnail-job-*"))


async def test_failed_files_is_capped_and_tracks_omitted_count(rebuild):
    manager, _, _ = rebuild
    for i in range(module.MAX_FAILED_FILES + 25):
        manager.issue(f"file_{i}.mp4", "generation_failed")
    assert len(manager.state["failed_files"]) == module.MAX_FAILED_FILES
    assert manager.state["failed_files_omitted"] == 25
    assert manager.state["failed_files"][0]["name"] == "file_25.mp4"
    assert manager.state["failed_files"][-1]["name"] == (
        f"file_{module.MAX_FAILED_FILES + 24}.mp4"
    )
    assert len(manager.state["recent_issues"]) == 5


async def test_short_video_storyboard_skip_does_not_record_issue(rebuild, monkeypatch):
    manager, store, _ = rebuild
    thumb_doc = dict(
        message_id=60,
        size=len(COVER),
        sha256=hashlib.sha256(COVER).hexdigest(),
        document_id=600,
        nonce="a" * 32,
    )
    poster_doc = dict(
        message_id=61,
        size=len(COVER),
        sha256=hashlib.sha256(COVER).hexdigest(),
        document_id=601,
        nonce="b" * 32,
    )
    store.add_file("/", "short.mp4", 15, 100, thumbnail=thumb_doc, poster=poster_doc)

    async def render(source):
        renders.append(source.data["name"])
        return {"settled": ["storyboard"]}

    renders = []
    monkeypatch.setattr(manager, "render_file", render)
    for _ in range(2):
        await manager.start(mode="missing_or_failed")
        assert manager.task is not None
        await manager.task
        assert manager.state["status"] == "completed"
        assert manager.state["skipped"] == 1
        assert manager.state["failed"] == 0
        assert manager.state["failed_files"] == []
        # The second run remembers the result instead of downloading again.
        assert len(renders) == 1
    await manager.start(mode="force")
    assert manager.task is not None
    await manager.task
    assert len(renders) == 2


async def test_missing_only_run_settles_music_without_artwork(rebuild, monkeypatch):
    manager, store, _ = rebuild
    song = store.add_file("/", "song.mp3", 15, 100)
    calls = []

    async def generate(path, name, **_):
        calls.append(name)
        raise module.covers.NoArtwork

    monkeypatch.setattr(module.covers, "generate", generate)
    for _ in range(2):
        await manager.start()
        assert manager.task is not None
        await manager.task
        assert manager.state["skipped"] == 1
        assert manager.state["failed_files"] == []
    assert calls == ["song.mp3"]
    updated = store.get_file(store.resolve_id(song["id"]))
    assert updated["preview_failures"] == {"thumbnail": "no_artwork"}


def test_oversize_storyboard_is_reported_once_then_skipped(rebuild):
    manager, _, _ = rebuild
    data = {
        "name": "movie.mkv",
        "size": module.SOURCE_BUDGET + 1,
        "thumbnail": {},
        "poster": {},
    }
    assert manager._needed_assets(data, "missing_or_failed") == (False, False, True)
    data["preview_failures"] = {"storyboard": "source_limit"}
    assert manager._needed_assets(data, "missing_or_failed") == (False, False, False)
    assert manager._needed_assets(data, "force") == (True, True, True)
    # Files within the limit, or still missing something else, are tried again.
    assert manager._needed_assets(
        {**data, "size": module.SOURCE_BUDGET}, "missing_or_failed"
    ) == (False, False, True)
    assert manager._needed_assets({**data, "poster": None}, "missing_or_failed") == (
        False,
        True,
        True,
    )


async def test_upload_sidecar_none_records_upload_failed_without_local_fallback(
    rebuild, monkeypatch
):
    manager, store, _ = rebuild
    photo = store.add_file("/", "photo.jpg", 22, 100)

    async def render(source):
        return COVER

    monkeypatch.setattr(manager, "render_file", render)
    await manager.start(mode="missing_or_failed")
    assert manager.task is not None
    await manager.task
    assert manager.state["thumbnails_generated"] == 0
    assert manager.state["generated"] == 0
    assert manager.state["failed"] == 1
    assert manager.state["skipped"] == 0
    assert read(manager.directory, manager.settings.storage_channel, 22) is None
    updated = store.get_file(store.resolve_id(photo["id"]))
    assert updated.get("preview_failures") == {"thumbnail": "upload_failed"}
    assert len(manager.state["failed_files"]) == 1


async def test_pause_and_cancel_acquire_start_lock(rebuild):
    manager, _, _ = rebuild
    await manager.start_lock.acquire()
    try:
        pause_task = asyncio.create_task(manager.pause())
        cancel_task = asyncio.create_task(manager.cancel())
        await asyncio.sleep(0.05)
        assert not pause_task.done()
        assert not cancel_task.done()
    finally:
        manager.start_lock.release()
    paused, cancelled = await asyncio.gather(pause_task, cancel_task)
    assert paused["status"] == "idle"
    assert cancelled["status"] == "idle"


async def test_finished_files_need_no_lookup_or_pause_of_their_own(
    rebuild, monkeypatch
):
    manager, store, _ = rebuild
    cover = dict(message_id=50, size=3, sha256="a" * 64, document_id=500)
    for index in range(300):
        store.add_file("/", f"{index}.txt", 1000 + index, 10)
        store.add_file("/", f"{index}.jpg", 2000 + index, 10, thumbnail=cover)
    wanted = store.add_file("/", "new.jpg", 5000, 10)
    lookups, saves = [], []
    get_file, persist = store.get_file, manager.persist

    def counted(path, **kwargs):
        lookups.append(path)
        return get_file(path, **kwargs)

    async def counted_persist():
        saves.append(manager.state["processed"])
        await persist()

    monkeypatch.setattr(store, "get_file", counted)
    monkeypatch.setattr(manager, "persist", counted_persist)
    monkeypatch.setattr(manager, "render_file", lambda _source: asyncio.sleep(0, COVER))
    _install_fake_uploader(manager, monkeypatch)
    began = time.monotonic()
    await manager.start()
    assert manager.task is not None
    await manager.task
    # The old loop slept 0.1 s per file, so this took over a minute.
    assert time.monotonic() - began < 5
    state = manager.snapshot()
    assert state["status"] == "completed"
    assert (state["total"], state["processed"]) == (601, 601)
    assert (state["generated"], state["skipped"]) == (1, 600)
    assert set(lookups) == {"/" + wanted["id"]}
    assert len(saves) < 15


@pytest.mark.parametrize("operation", ["list_directory", "preview_states", "get_file"])
async def test_a_short_database_outage_does_not_end_a_rebuild(
    rebuild, monkeypatch, operation
):
    manager, store, _ = rebuild
    store.add_file("/", "a.jpg", 2, 10)
    monkeypatch.setattr(module, "DATABASE_RETRY_SECONDS", (0, 0))
    original, failures = getattr(store, operation), [None, None]

    def flaky(*args, **kwargs):
        if failures:
            failures.pop()
            raise AutoReconnect("synthetic outage")
        return original(*args, **kwargs)

    monkeypatch.setattr(store, operation, flaky)
    monkeypatch.setattr(manager, "render_file", lambda _source: asyncio.sleep(0, COVER))
    _install_fake_uploader(manager, monkeypatch)
    await manager.start()
    assert manager.task is not None
    await manager.task
    assert manager.state["status"] == "completed"
    assert manager.state["generated"] == 1 and not failures


async def test_a_long_database_outage_pauses_and_resumes_at_the_same_file(
    rebuild, monkeypatch
):
    manager, store, _ = rebuild
    files = sorted(store.add_file("/", f"{n}.jpg", n, 10)["id"] for n in (2, 3))
    monkeypatch.setattr(module, "DATABASE_RETRY_SECONDS", (0,))
    save, down = store.set_file_previews, [True]

    def failing(path, **kwargs):
        if path == "/" + files[1] and down:
            raise AutoReconnect("synthetic outage")
        return save(path, **kwargs)

    monkeypatch.setattr(store, "set_file_previews", failing)
    monkeypatch.setattr(manager, "render_file", lambda _source: asyncio.sleep(0, COVER))
    _install_fake_uploader(manager, monkeypatch)
    await manager.start()
    assert manager.task is not None
    await manager.task
    state = manager.snapshot()
    assert state["status"] == "paused" and "database" in state["phase"]
    assert state["cursor"] == files[0] and state["failed"] == 0
    down.clear()
    await manager.resume()
    await manager.task
    state = manager.snapshot()
    assert state["status"] == "completed"
    assert state["processed"] == state["generated"] == 2


async def test_video_reads_check_each_block_once_and_keep_the_documented_pace(
    rebuild, monkeypatch
):
    manager, store, _ = rebuild
    size = 3 * module.BLOCK
    item = store.add_file("/", "movie.mov", 9, size)
    manager.drive_id = store.drive_id
    lookups, get_file = [], store.get_file

    def counted(path, **kwargs):
        lookups.append(path)
        return get_file(path, **kwargs)

    async def fetch(pool, channel, data, start, length, authorize, *, background):
        await authorize()
        return bytes([start // module.BLOCK]) * length

    monkeypatch.setattr(store, "get_file", counted)
    monkeypatch.setattr(source_module, "read_range", fetch)
    monkeypatch.setattr(source_module, "RATE", 4 * module.BLOCK)
    source = module.RebuildSource(manager, item)
    url = await source.open()
    try:
        async with aiohttp.ClientSession() as client:
            began = time.monotonic()
            async with client.get(url) as response:
                body = await response.read()
            elapsed = time.monotonic() - began
        assert body == b"".join(bytes([n]) * module.BLOCK for n in range(3))
        # Three blocks at four a second; pacing them twice needs 1.5 s.
        assert 0.7 < elapsed < 1.4
        assert len(lookups) == 1
        # A move to Trash still ends the next block.
        store.set_trashed(store.resolve_id(item["id"]), True)
        with pytest.raises(TrashedItemError):
            await source.read(0, 1)
    finally:
        await source.close()

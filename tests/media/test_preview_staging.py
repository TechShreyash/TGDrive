"""Previews render from locked private files that never outlive their work."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

import tgdrive.media.generated_thumbnails as module
from tgdrive.media.generated_thumbnails import CachedThumbnailRepair
from tgdrive.media.media_reader import BLOCK
from tgdrive.media.thumbnails import ThumbnailBusy

JPEG = b"\xff\xd8\xffsmall cover\xff\xd9"


async def render(helper):
    async def authorize():
        pass

    return await helper.render_image(JPEG, authorize=authorize)


async def ready(*_args, **_kwargs):
    return JPEG


@pytest.mark.parametrize("stage", ["open", "write", "cleanup"])
async def test_repeated_cancellation_drains_owned_files_before_releasing_slot(
    tmp_path, monkeypatch, stage
):
    helper = CachedThumbnailRepair(tmp_path / "covers")
    entered, release = threading.Event(), threading.Event()
    outputs, paths = [], []
    original_open, original_cleanup = helper._open_source, helper._cleanup_source

    def pause():
        entered.set()
        assert release.wait(5)

    class Writer:
        def __init__(self, output):
            self.output = output

        def write(self, data):
            if stage == "write":
                pause()
            return self.output.write(data)

        def close(self):
            self.output.close()

        def flush(self):
            self.output.flush()

    def opening(size, reserve, **kwargs):
        if stage == "open":
            pause()
        output, path = original_open(size, reserve, **kwargs)
        outputs.append(output)
        paths.append(path)
        return Writer(output), path

    def cleanup(output, path):
        if stage == "cleanup":
            pause()
        original_cleanup(output, path)

    monkeypatch.setattr(helper, "_open_source", opening)
    monkeypatch.setattr(helper, "_cleanup_source", cleanup)
    monkeypatch.setattr(module, "generate", ready)
    task = asyncio.create_task(render(helper))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done() and helper._slot.locked()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not helper._slot.locked()
    assert outputs and all(output.closed for output in outputs)
    assert paths and all(not path.exists() for path in paths)


async def test_a_busy_renderer_is_reported_and_leaves_nothing_behind(
    tmp_path, monkeypatch
):
    helper = CachedThumbnailRepair(tmp_path / "covers")
    held = asyncio.Semaphore(0)
    monkeypatch.setitem(module._slots, asyncio.get_running_loop(), held)
    monkeypatch.setattr(module, "NATIVE_ADMISSION_SECONDS", 0.02)
    with pytest.raises(ThumbnailBusy):
        await render(helper)
    assert not helper._slot.locked()
    assert not list(tmp_path.rglob(".repair-*"))


async def test_only_one_image_renders_at_once_without_a_long_queue(
    tmp_path, monkeypatch
):
    helper = CachedThumbnailRepair(tmp_path / "covers")
    entered = asyncio.Event()

    async def blocked(*_args, **_kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(module, "generate", blocked)
    task = asyncio.create_task(render(helper))
    await entered.wait()
    with pytest.raises(ThumbnailBusy):
        await render(helper)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not list(tmp_path.rglob(".repair-*"))
    monkeypatch.setattr(module, "generate", ready)
    assert await render(helper) == JPEG


async def test_staging_respects_the_configured_floor_and_recovers_with_space(
    tmp_path, monkeypatch
):
    helper = CachedThumbnailRepair(
        tmp_path / "covers",
        storage_settings=SimpleNamespace(
            cache_backing_capacity_dir=None,
            min_free_bytes=128 * BLOCK,
            resolved_cache_dir=tmp_path / "covers",
        ),
    )
    free = 64 * BLOCK + len(JPEG)
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda _directory: SimpleNamespace(total=1024**5, used=0, free=free),
    )
    monkeypatch.setattr(module, "generate", ready)
    with pytest.raises(ThumbnailBusy):
        await render(helper)
    free = 129 * BLOCK
    assert await render(helper) == JPEG


def test_only_unlocked_owned_repair_leftovers_are_removed(tmp_path):
    fcntl = pytest.importorskip("fcntl")
    directory = tmp_path / "covers"
    directory.mkdir()
    orphan = directory / (".repair-" + "a" * 32 + ".source")
    active = directory / (".repair-" + "b" * 32 + ".source")
    symlink = directory / (".repair-" + "c" * 32 + ".source")
    other = directory / ".repair-unowned.source"
    private = directory / "private.txt"
    for path in (orphan, active, other, private):
        path.write_bytes(b"retained")
    symlink.symlink_to(private)
    helper = CachedThumbnailRepair(directory)
    with active.open("r+b") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        output, path = helper._open_source(20, 64 * BLOCK)
        try:
            assert not orphan.exists()
            assert active.exists() and other.exists() and symlink.is_symlink()
            assert private.read_bytes() == b"retained"
            assert path.exists()
            helper._cleanup_stale_sources()
            assert path.exists(), "An active current source must retain its lock"
        finally:
            helper._cleanup_source(output, path)
    helper._cleanup_stale_sources()
    assert not active.exists() and not path.exists()
    assert other.exists() and private.exists() and symlink.is_symlink()


async def test_startup_removes_owned_crash_leftovers_before_any_cache_fill(tmp_path):
    directory = tmp_path / "covers"
    directory.mkdir()
    orphan = directory / (".repair-" + "d" * 32 + ".source")
    orphan.write_bytes(b"abandoned source")
    await CachedThumbnailRepair(directory).start()
    assert not orphan.exists()


def test_repair_source_rechecks_backing_before_growing_existing_tempfile(tmp_path):
    probe = tmp_path / "probe"
    probe.mkdir()
    helper = CachedThumbnailRepair(
        tmp_path / "covers",
        storage_settings=SimpleNamespace(
            cache_backing_capacity_dir=probe,
            min_free_bytes=0,
            resolved_cache_dir=tmp_path / "covers",
        ),
    )
    output, path = helper._open_source(20, 0)
    try:
        output.write(b"old")
        output.flush()
        (probe / "unexpected").write_bytes(b"x")
        with pytest.raises(OSError):
            helper._write_source(output, b"next", 17, 0)
        output.seek(0)
        assert output.read() == b"old"
    finally:
        helper._cleanup_source(output, path)
    assert not path.exists()

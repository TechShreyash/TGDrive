"""Cache bookkeeping stays small and never delays bytes a viewer waits for."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.media.test_cache_policy import CHANNEL, key
from tgdrive.media import media_reader
from tgdrive.media.media_policy import MediaCachePolicy
from tgdrive.media.media_reader import BLOCK, MediaReadCache
from tgdrive.media.preloading import PreloadManager


@pytest.fixture
def ample_memory(monkeypatch):
    monkeypatch.setattr(media_reader, "_effective_memory", lambda value: value)


def policy(**options):
    return MediaCachePolicy(
        **{
            "memory_max_bytes": 64 * BLOCK,
            "disk_max_bytes": 64 * BLOCK,
            "min_free_bytes": 0,
            **options,
        }
    )


async def fill(cache, index, blocks=40, **options):
    async def remote():
        return bytes([index]) * BLOCK

    return await cache.get(key(index, blocks * BLOCK), BLOCK, remote, **options)


async def written(cache):
    """Wait for the disk copies, without the index save that flush() makes."""
    assert cache._writer is not None
    await cache._writer


def count_saves(cache, monkeypatch):
    saves = []
    write = cache._write_index

    def counted(value, **options):
        saves.append(len(value["blocks"]))
        write(value, **options)

    monkeypatch.setattr(cache, "_write_index", counted)
    return saves


async def test_a_stream_saves_the_index_once_per_interval(
    tmp_path, monkeypatch, ample_memory
):
    cache = MediaReadCache(tmp_path, policy())
    saves = count_saves(cache, monkeypatch)
    for index in range(10):
        await fill(cache, index)
        await written(cache)
    assert saves == []
    assert cache._index_timer is not None
    # The interval ends: one save covers every block written since the last one.
    cache._index_timer.cancel()
    cache._start_index_save()
    assert cache._index_save is not None
    await cache._index_save
    assert saves == [10]
    await fill(cache, 10)
    await written(cache)
    assert saves == [10] and cache._index_timer is not None
    await cache.close()
    assert saves == [10, 11] and cache._index_timer is None

    restarted = MediaReadCache(tmp_path, policy())
    try:
        [row] = (await restarted.snapshot())["files"]
        assert row["ready_ranges"] == [[0, 11 * BLOCK]]
    finally:
        await restarted.close()


async def test_blocks_survive_a_crash_before_their_index_is_saved(
    tmp_path, ample_memory
):
    cache = MediaReadCache(tmp_path, policy())
    await fill(cache, 0)
    await written(cache)
    assert cache._index_timer is not None
    cache._index_timer.cancel()  # The process ends here, without close().

    async def must_not_download():
        raise AssertionError("A verified disk block was downloaded again")

    restarted = MediaReadCache(tmp_path, policy())
    try:
        data = await restarted.get(key(0, 40 * BLOCK), BLOCK, must_not_download)
        assert data == bytes(BLOCK)
    finally:
        await restarted.close()


async def test_a_full_write_queue_never_holds_back_a_viewer(
    tmp_path, monkeypatch, ample_memory
):
    cache = MediaReadCache(tmp_path, policy())
    release = threading.Event()
    assert cache.disk is not None
    write = cache.disk.write

    def slow_disk(*args, **options):
        assert release.wait(5)
        return write(*args, **options)

    monkeypatch.setattr(cache.disk, "write", slow_disk)
    try:
        # Sixteen blocks may wait for the disk; later ones stay in RAM alone.
        async with asyncio.timeout(3):
            for index in range(20):
                assert await fill(cache, index) == bytes([index]) * BLOCK
        assert len(cache._pending) == 16
        prepared = asyncio.create_task(fill(cache, 20, background=True))
        await asyncio.sleep(0.05)
        assert not prepared.done()
        release.set()
        assert await prepared == bytes([20]) * BLOCK
        await cache.flush()
        disk = {
            identity[-1]
            for identity in cache.disk.ready([key(i, 40 * BLOCK) for i in range(21)])
        }
        assert disk == {*range(16), 20}
        assert (key(19, 40 * BLOCK), None) in cache.memory.entries
    finally:
        release.set()
        await cache.close()


async def test_read_ahead_checks_capacity_without_listing_every_block(
    tmp_path, monkeypatch, ample_memory
):
    cache = MediaReadCache(tmp_path, policy())
    manager = PreloadManager(object(), cache=cache, policy=cache.policy)

    async def unexpected():
        raise AssertionError("Read-ahead listed the whole cache")

    try:
        await fill(cache, 0)
        monkeypatch.setattr(cache, "snapshot", unexpected)
        assert await manager._capacity() == 64 * BLOCK
    finally:
        await manager.close()


async def test_holds_reports_only_complete_cached_ranges(tmp_path, ample_memory):
    cache = MediaReadCache(tmp_path, policy())
    file_id = cache.register_file(
        channel_id=CHANNEL, message_id=77, size=40 * BLOCK, name="film.mkv"
    )
    try:
        for index in (0, 1, 3):
            await fill(cache, index)
        await cache.flush()
        # One copy in RAM and one on disk count the same.
        cache.memory.discard(key(1, 40 * BLOCK))
        assert await cache.holds(file_id, 5, 2 * BLOCK)
        assert not await cache.holds(file_id, 0, 3 * BLOCK)
        assert await cache.holds(file_id, 3 * BLOCK, 4 * BLOCK)
        assert not await cache.holds("another-file", 0, BLOCK)
    finally:
        await cache.close()


async def test_cached_bytes_do_not_wait_behind_stalled_database_calls(
    tmp_path, ample_memory
):
    cache = MediaReadCache(tmp_path, policy())
    await fill(cache, 0)
    await cache.flush()
    cache.memory.discard(key(0, 40 * BLOCK))
    stalled, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))

    def database_call():
        loop.call_soon_threadsafe(stalled.set)
        release.wait(5)

    call = asyncio.create_task(asyncio.to_thread(database_call))
    try:
        async with asyncio.timeout(2):
            await stalled.wait()

            async def must_not_download():
                raise AssertionError("The disk copy was not used")

            data = await cache.get(key(0, 40 * BLOCK), BLOCK, must_not_download)
        assert data == bytes(BLOCK)
        assert not call.done()
    finally:
        release.set()
        await call
        await cache.close()

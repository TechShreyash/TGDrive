"""Viewers that stop reading may not keep everyone else out of memory."""

import asyncio

import pytest

from tests.media.test_media_scheduler import wait_until
from tests.media.test_multipart_streaming import MultipartClient, stream
from tests.media.test_streaming import response_body
from tgdrive.media import stream_pipeline
from tgdrive.media.media_policy import MediaCachePolicy
from tgdrive.media.media_reader import (
    BLOCK,
    MediaReadCache,
    media_cache_for,
    set_media_cache_for,
)
from tgdrive.observability.traffic import TrafficCounters, TrafficMiddleware
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.transfers.bandwidth import FileBandwidth
from tgdrive.web.file_bandwidth import FileBandwidthMiddleware

CONTENTS = [b"v" * (4 * BLOCK)]


@pytest.fixture
async def pool(tmp_path):
    pool = ClientPool([MultipartClient(CONTENTS)])
    # Room for exactly two blocks, so two stopped viewers hold all of it.
    policy = MediaCachePolicy(
        disk_max_bytes=0, min_free_bytes=0, scratch_max_bytes=2 * BLOCK
    )
    set_media_cache_for(pool, MediaReadCache(tmp_path, policy))
    await pool.start()
    yield pool
    await media_cache_for(pool).close()
    await pool.stop()


class Viewer:
    """One HTTP client behind the real middleware that can stop reading."""

    def __init__(self, pool, *, reads=0):
        self.body = b""
        self.reads = reads
        self.reading = asyncio.Event()
        self.task = asyncio.create_task(self._run(pool))

    async def _run(self, pool):
        async def app(scope, receive, send):
            response = await stream(pool, CONTENTS)
            await response(scope, receive, send)

        async def connected():
            await asyncio.Event().wait()

        async def send(message):
            if self.reads <= 0:
                await self.reading.wait()
            self.reads -= 1
            self.body += message.get("body", b"")

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/file",
            "query_string": b"",
            "headers": [],
            "asgi": {"version": "3.0", "spec_version": "2.4"},
        }
        bandwidth = FileBandwidth()
        await TrafficMiddleware(
            FileBandwidthMiddleware(app, bandwidth=bandwidth), TrafficCounters()
        )(scope, connected, send)

    async def leave(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


async def test_a_waiting_viewer_takes_the_place_of_the_longest_stopped_one(
    pool, monkeypatch
):
    scratch = media_cache_for(pool).scratch
    first = Viewer(pool)
    await wait_until(lambda: scratch.used == 1)
    second = Viewer(pool)
    try:
        await wait_until(lambda: scratch.used == 2)
        # A short stop, such as a paused video, keeps its place.
        monkeypatch.setattr(stream_pipeline, "HEAD_WAIT_SECONDS", 0.05)
        assert (await stream(pool, CONTENTS)).status_code == 503
        assert not first.task.done() and not second.task.done()

        monkeypatch.setattr(stream_pipeline, "HEAD_WAIT_SECONDS", 5)
        monkeypatch.setattr(stream_pipeline, "STALLED_SECONDS", 0.1)
        # An active viewer would have freed a block within this time.
        waiting = asyncio.create_task(scratch.acquire())
        await asyncio.sleep(0.2)
        assert not first.task.done() and not waiting.done()
        waiting.cancel()
        monkeypatch.setattr(stream_pipeline, "PATIENCE_SECONDS", 0.1)
        async with asyncio.timeout(4):
            body = await response_body(await stream(pool, CONTENTS))
        assert body == CONTENTS[0]
        # The connection ends with an error, so the browser asks for the rest.
        with pytest.raises(TimeoutError):
            await first.task
        assert len(first.body) < len(CONTENTS[0])
        assert not second.task.done()
        second.reading.set()
        await asyncio.wait_for(second.task, 4)
        assert second.body == CONTENTS[0]
    finally:
        await first.leave()
        await second.leave()
    assert scratch.used == scratch.waiters == 0 and not scratch._streams


async def test_a_stopped_viewer_stays_connected_while_nobody_waits(pool, monkeypatch):
    monkeypatch.setattr(stream_pipeline, "STALLED_SECONDS", 0)
    scratch = media_cache_for(pool).scratch
    paused = Viewer(pool, reads=2)
    try:
        await wait_until(lambda: paused.body and scratch.used == 1)
        # Another viewer fits in the free memory.
        assert await response_body(await stream(pool, CONTENTS)) == CONTENTS[0]
        assert not paused.task.done()
        paused.reading.set()
        await asyncio.wait_for(paused.task, 4)
        assert paused.body == CONTENTS[0]
    finally:
        await paused.leave()


async def test_background_work_never_ends_a_viewer(pool, monkeypatch):
    monkeypatch.setattr(stream_pipeline, "STALLED_SECONDS", 0)
    scratch = media_cache_for(pool).scratch
    viewers = [Viewer(pool)]
    await wait_until(lambda: scratch.used == 1)
    viewers.append(Viewer(pool))
    try:
        await wait_until(lambda: scratch.used == 2)
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.1):
                await scratch.acquire(foreground=False)
        assert not any(viewer.task.done() for viewer in viewers)
    finally:
        for viewer in viewers:
            await viewer.leave()

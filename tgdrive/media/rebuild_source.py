"""Loopback HTTP source adapter with bounded per-file read budget for rebuilds."""

from __future__ import annotations

import asyncio
import re
import secrets
import time
from collections import OrderedDict
from pathlib import Path
from typing import Literal

from aiohttp import web

from tgdrive.core.concurrency import await_owned
from tgdrive.media import generated_thumbnails as covers
from tgdrive.media.file_range import read_range
from tgdrive.media.posters import load_poster, poster_identity
from tgdrive.media.thumbnails import ThumbnailBusy
from tgdrive.storage import pacing

RebuildMode = Literal["missing_or_failed", "force"]
BLOCK = 1024**2
SOURCE_BUDGET = 64 * BLOCK
PDF_BUDGET = 256 * BLOCK
RATE = 2 * BLOCK
CHUNK = 64 * 1024
# Reuse a file check for this long while the catalog has not changed.
CHECK_SECONDS = 30


def file_identity(data):
    return data["message_id"], data["size"], data.get("parts"), poster_identity(data)


class SourceLimit(Exception):
    pass


class SourceDeferred(Exception):
    pass


class RebuildSource:
    """Four hot blocks and a cumulative per-file read limit, including repeat reads."""

    def __init__(
        self,
        owner,
        data,
        *,
        mode: RebuildMode = "missing_or_failed",
        need_thumb: bool = True,
        need_poster: bool = False,
        need_storyboard: bool = False,
    ):
        self.owner, self.data = owner, data
        self.mode = mode
        self.need_thumb = need_thumb
        self.need_poster = need_poster
        self.need_storyboard = need_storyboard
        self.blocks = OrderedDict()
        self.used = 0
        self.admitted_bytes = 0
        self.deferred = False
        self.failure_reason = None
        self.poster_loaded = False
        self.poster_content = None
        self.cover_version = None
        self.budget = (
            PDF_BUDGET if Path(data["name"]).suffix.lower() == ".pdf" else SOURCE_BUDGET
        )
        self.lock = asyncio.Lock()
        self.token = secrets.token_urlsafe(32)
        self.runner = None
        self.checked = None

    async def authorize(self):
        store = self.owner.runtime().store
        # Read before the lookup, so a change during it is checked next time.
        version, now = store.change_token, time.monotonic()
        if self.checked is not None:
            checked_store, checked_version, checked_at = self.checked
            if (
                checked_store is store
                and checked_version == version
                and now - checked_at < CHECK_SECONDS
            ):
                return
        await pacing.background.wait()
        current = await asyncio.to_thread(store.get_file, "/" + self.data["id"])
        if store.drive_id != self.owner.drive_id or file_identity(
            current
        ) != file_identity(self.data):
            raise SourceLimit("File removed or changed")
        self.checked = store, version, now

    async def read(self, start, count, *, paced=True):
        if start < 0 or count < 1 or start + count > self.data["size"]:
            raise SourceLimit("Invalid source range")
        output = bytearray()
        async with self.lock:
            await self.authorize()
            while len(output) < count:
                offset = start + len(output)
                index = offset // BLOCK
                if index not in self.blocks:
                    length = min(BLOCK, self.data["size"] - index * BLOCK)
                    if self.admitted_bytes + length > self.budget:
                        raise SourceLimit("Source read budget reached")
                    if self.owner.busy():
                        self.deferred = True
                        raise SourceDeferred
                    # Interrupted reads still consume admission across retries.
                    self.admitted_bytes += length
                    began = time.monotonic()
                    data = await read_range(
                        self.owner.runtime().pool,
                        self.owner.settings.storage_channel,
                        self.data,
                        index * BLOCK,
                        length,
                        self.authorize,
                        background=True,
                    )
                    if len(data) != length:
                        raise SourceLimit("Source ended early")
                    self.used += len(data)
                    self.owner.state["source_bytes"] += len(data)
                    self.owner.state["current_bytes"] = self.used
                    self.blocks[index] = data
                    while len(self.blocks) > 4:
                        self.blocks.popitem(last=False)
                    await self.owner.persist_progress()
                    if paced:
                        await asyncio.sleep(
                            max(0, length / RATE - (time.monotonic() - began))
                        )
                self.blocks.move_to_end(index)
                block = self.blocks[index]
                position = offset % BLOCK
                output.extend(
                    block[
                        position : position
                        + min(count - len(output), len(block) - position)
                    ]
                )
        return bytes(output)

    async def read_poster(self):
        await self.authorize()
        if self.poster_loaded:
            return self.poster_content
        poster = self.data.get("poster")
        if poster is None:
            return None
        if self.admitted_bytes + poster["size"] > self.budget:
            raise SourceLimit("Source read budget reached")
        if self.owner.busy():
            self.deferred = True
            raise SourceDeferred
        self.admitted_bytes += poster["size"]
        self.poster_loaded = True
        began = time.monotonic()
        try:
            image = await load_poster(
                pool=self.owner.runtime().pool,
                channel_id=self.owner.settings.storage_channel,
                poster=poster,
                directory=covers.preview_cache_dir(
                    self.owner.settings.resolved_cache_dir
                ),
                authorize=self.authorize,
                name=self.data["name"],
                background=True,
            )
        except ThumbnailBusy:
            return None
        if image is not None:
            self.poster_content = image.content
            self.used += len(image.content)
            self.owner.state["source_bytes"] += len(image.content)
            self.owner.state["current_bytes"] = self.used
            await self.owner.persist_progress()
            await asyncio.sleep(
                max(0, len(image.content) / RATE - (time.monotonic() - began))
            )
        return self.poster_content

    async def serve(self, request):
        if request.path != "/" + self.token or request.method not in {"GET", "HEAD"}:
            raise web.HTTPNotFound()
        size = self.data["size"]
        start, end, partial = 0, size - 1, False
        if value := request.headers.get("Range"):
            match = (
                re.fullmatch(r"bytes=(\d+)-(\d*)", value) if len(value) < 128 else None
            )
            if not match:
                raise web.HTTPRequestRangeNotSatisfiable()
            start, raw_end = match.groups()
            start, end = int(start), min(int(raw_end), end) if raw_end else end
            partial = True
        if not 0 <= start <= end < size:
            raise web.HTTPRequestRangeNotSatisfiable()
        try:
            await self.authorize()
        except SourceLimit as error:
            self.failure_reason = str(error)
            raise web.HTTPConflict() from None
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(end - start + 1),
            "Content-Type": "application/octet-stream",
        }
        if partial:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        response = web.StreamResponse(status=206 if partial else 200, headers=headers)
        await response.prepare(request)
        if request.method == "HEAD":
            return response
        try:
            due = time.monotonic()
            while start <= end:
                count = min(BLOCK - start % BLOCK, end - start + 1)
                block = await self.read(start, count, paced=False)
                # Send the block gradually: a seek in the local decoder closes
                # this stream before another origin block is read. Time spent
                # fetching the block counts towards the pace.
                for position in range(0, count, CHUNK):
                    chunk = block[position : position + CHUNK]
                    await response.write(chunk)
                    now = time.monotonic()
                    due = max(due + len(chunk) / RATE, now - BLOCK / RATE)
                    await asyncio.sleep(max(0, due - now))
                start += count
            await response.write_eof()
        except SourceLimit as error:
            self.failure_reason = str(error)
            response.force_close()
        except ConnectionError, SourceDeferred, asyncio.CancelledError:
            response.force_close()
        return response

    async def open(self):
        app = web.Application(client_max_size=1024)
        app.router.add_route("*", "/{tail:.*}", self.serve)
        self.runner = web.AppRunner(
            app, access_log=None, shutdown_timeout=0.1, handler_cancellation=True
        )
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        addresses = self.runner.addresses
        port = addresses[0][1]
        return f"http://127.0.0.1:{port}/{self.token}"

    async def close(self):
        if self.runner is not None:
            runner, self.runner = self.runner, None
            await await_owned(asyncio.create_task(runner.cleanup()))

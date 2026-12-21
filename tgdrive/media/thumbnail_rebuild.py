"""Owner-started, bounded thumbnail regeneration, separate from transfer admission."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
import secrets
import time
from collections import OrderedDict
from contextlib import suppress
from pathlib import Path
from typing import Literal

from aiohttp import web

from tgdrive.core import encryption
from tgdrive.core.errors import (
    NotDirectoryError,
    NotFileError,
    NotFoundError,
    TrashedItemError,
)
from tgdrive.media import generated_thumbnails as covers
from tgdrive.media.file_range import read_range
from tgdrive.media.media_cache import write_checked_atomic
from tgdrive.media.media_reader import media_capacity_options
from tgdrive.media.media_scheduler import media_priority
from tgdrive.media.port import MediaUnavailableError
from tgdrive.media.posters import load_poster, poster_identity
from tgdrive.media.thumbnail_worker import (
    AUDIO_FORMATS,
    IMAGE_CODECS,
    IMAGE_FORMATS,
    MAX_POSTER_BYTES,
    MAX_STORYBOARD_BYTES,
    VIDEO_FORMATS,
)
from tgdrive.media.thumbnails import ThumbnailBusy
from tgdrive.storage import pacing
from tgdrive.storage.file_parts import STORYBOARD_META_KEYS

RebuildMode = Literal["missing_or_failed", "force"]
VALID_MODES = {"missing_or_failed", "force"}
STATE_MAX_BYTES = 1024 * 1024

BLOCK = 1024**2
SOURCE_BUDGET = 64 * BLOCK
PDF_BUDGET = 256 * BLOCK
RATE = 2 * BLOCK
SUPPORTED = covers.SUPPORTED


def file_identity(data):
    return data["message_id"], data["size"], data.get("parts"), poster_identity(data)


def write_state(
    path,
    data,
    *,
    backing_capacity_dir=None,
    storage_settings=None,
    min_free_bytes=0,
    outstanding_bytes=0,
):
    payload = json.dumps(data, allow_nan=False).encode()
    write_checked_atomic(
        path,
        payload,
        storage_settings=storage_settings,
        backing_capacity_dir=backing_capacity_dir,
        min_free_bytes=min_free_bytes,
        outstanding_bytes=outstanding_bytes,
        prefix=".thumbnail-job-",
    )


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

    async def authorize(self):
        await pacing.background.wait()
        store = self.owner.runtime().store
        current = await asyncio.to_thread(store.get_file, "/" + self.data["id"])
        if store.drive_id != self.owner.drive_id or file_identity(
            current
        ) != file_identity(self.data):
            raise SourceLimit("File removed or changed")

    async def read(self, start, count):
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
            while start <= end:
                # Keep at most one chunk queued to the local decoder; its seeks
                # close abandoned streams before another origin block is read.
                data = await self.read(start, min(65536, end - start + 1))
                await response.write(data)
                start += len(data)
                await asyncio.sleep(len(data) / RATE)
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
            await covers._owned_task(asyncio.create_task(runner.cleanup()))


class ThumbnailRebuild:
    def __init__(self, settings, runtime, thumbnails):
        self.settings, self.runtime, self.thumbnails = settings, runtime, thumbnails
        self.path = settings.resolved_data_dir / "thumbnail-rebuild.json"
        self.directory = covers.preview_cache_dir(settings.resolved_cache_dir)
        self.staging = covers.CachedThumbnailRepair(
            self.directory,
            storage_settings=settings,
            remaining_staging_bytes=self._outstanding_staging,
        )
        self.state = {
            "status": "idle",
            "mode": "missing_or_failed",
            "phase": "Ready",
            "total": 0,
            "processed": 0,
            "generated": 0,
            "thumbnails_generated": 0,
            "posters_generated": 0,
            "storyboards_generated": 0,
            "skipped": 0,
            "failed": 0,
            "source_bytes": 0,
            "elapsed_seconds": 0.0,
            "eta_seconds": None,
            "cursor": None,
            "failed_files": [],
            "recent_issues": [],
        }
        self.task: asyncio.Task[None] | None = None
        self.drive_id = None
        self.last_saved = 0
        self.stopping = False
        self.pausing = False
        self._run_started_mono: float | None = None
        self._base_elapsed = 0.0
        self.start_lock = asyncio.Lock()

    def _refresh_timing(self) -> None:
        if self._run_started_mono is not None and self.state.get("status") == "running":
            elapsed = self._base_elapsed + max(
                0.0, time.monotonic() - self._run_started_mono
            )
            self.state["elapsed_seconds"] = round(elapsed, 2)
        else:
            elapsed = float(self.state.get("elapsed_seconds") or 0.0)
        processed = int(self.state.get("processed") or 0)
        total = int(self.state.get("total") or 0)
        if processed > 0 and total > processed and elapsed > 0:
            rate = processed / elapsed
            self.state["eta_seconds"] = round((total - processed) / rate, 1)
        else:
            self.state["eta_seconds"] = None

    def snapshot(self):
        self._refresh_timing()
        return copy.deepcopy(self.state)

    async def restore(self):
        try:
            if (
                await asyncio.to_thread(lambda: self.path.stat().st_size)
                > STATE_MAX_BYTES
            ):
                return
            value = json.loads(await asyncio.to_thread(self.path.read_text))
            if isinstance(value, dict) and value.get("status") in {
                "running",
                "paused",
                "completed",
                "cancelled",
                "interrupted",
                "failed",
            }:
                if value.get("mode") not in VALID_MODES:
                    value["mode"] = "missing_or_failed"
                value.setdefault("thumbnails_generated", value.get("generated", 0))
                value.setdefault("posters_generated", 0)
                value.setdefault("storyboards_generated", 0)
                value.setdefault("elapsed_seconds", 0.0)
                value.setdefault("eta_seconds", None)
                value.setdefault("cursor", None)
                value.setdefault("failed_files", list(value.get("recent_issues") or []))
                self.state = value
                self._base_elapsed = float(self.state.get("elapsed_seconds") or 0.0)
                self._run_started_mono = None
                if value["status"] == "running":
                    self.state.update(
                        status="paused",
                        phase="Paused after server restart; resume to continue",
                    )
                    await self.persist()
        except OSError, ValueError:
            pass

    def _outstanding_staging(self) -> int:
        runtime = self.runtime()
        remaining = getattr(runtime, "remaining_staging_bytes", None)
        if callable(remaining):
            value = remaining()
            return value if isinstance(value, int) else 0
        return 0

    async def persist(self):
        try:
            await covers._owned_disk_call(
                write_state,
                self.path,
                self.snapshot(),
                storage_settings=self.settings,
                min_free_bytes=self.settings.min_free_bytes,
                outstanding_bytes=self._outstanding_staging(),
            )
            self.state.pop("persistence_warning", None)
        except OSError:
            self.state["persistence_warning"] = (
                "Progress could not be saved to disk; keep this server running."
            )
        self.last_saved = time.monotonic()

    async def persist_progress(self):
        if time.monotonic() - self.last_saved >= 1:
            await self.persist()

    def busy(self):
        runtime = self.runtime()
        registry = getattr(runtime, "registry", None)
        if registry is not None and any(
            str(row.status) == "running" for row in registry.list()
        ):
            return True
        pool = getattr(runtime, "pool", None)
        if pool is not None and callable(getattr(pool, "performance_snapshot", None)):
            return bool(pool.performance_snapshot().get("active", 0))
        return False

    async def wait_turn(self):
        while self.busy():
            self.state["phase"] = "Waiting for active transfers or playback"
            await self.persist_progress()
            await asyncio.sleep(0.5)
        self.state["phase"] = "Regenerating thumbnails, posters, and storyboards"

    async def start(self, mode: RebuildMode = "missing_or_failed"):
        async with self.start_lock:
            return await self._start(mode=mode)

    async def _start(self, *, mode: RebuildMode = "missing_or_failed"):
        if mode not in VALID_MODES:
            raise ValueError(f"Invalid rebuild mode: {mode}")
        if self.task is not None and not self.task.done():
            return self.snapshot()
        if (
            getattr(self.runtime(), "store", None) is None
            or getattr(self.runtime(), "pool", None) is None
        ):
            raise MediaUnavailableError("TGDrive is not ready")
        self.state = {
            "id": secrets.token_urlsafe(12),
            "mode": mode,
            "status": "running",
            "phase": "Finding files",
            "total": 0,
            "processed": 0,
            "generated": 0,
            "thumbnails_generated": 0,
            "posters_generated": 0,
            "storyboards_generated": 0,
            "skipped": 0,
            "failed": 0,
            "source_bytes": 0,
            "current_bytes": 0,
            "started_at": time.time(),
            "elapsed_seconds": 0.0,
            "eta_seconds": None,
            "cursor": None,
            "failed_files": [],
            "recent_issues": [],
        }
        self._base_elapsed = 0.0
        self._run_started_mono = time.monotonic()
        self.stopping = False
        self.pausing = False
        await self.persist()
        self.task = asyncio.create_task(self.run(), name="tgdrive-thumbnail-rebuild")
        return self.snapshot()

    async def resume(self):
        async with self.start_lock:
            if self.task is not None and not self.task.done():
                return self.snapshot()
            if self.state.get("status") not in {"paused", "interrupted"}:
                return self.snapshot()
            if (
                getattr(self.runtime(), "store", None) is None
                or getattr(self.runtime(), "pool", None) is None
            ):
                raise MediaUnavailableError("TGDrive is not ready")
            self._base_elapsed = float(self.state.get("elapsed_seconds") or 0.0)
            self._run_started_mono = time.monotonic()
            self.stopping = False
            self.pausing = False
            self.state.update(
                status="running",
                phase="Resuming",
                current_bytes=0,
            )
            self.state.pop("finished_at", None)
            await self.persist()
            self.task = asyncio.create_task(
                self.run(), name="tgdrive-thumbnail-rebuild"
            )
            return self.snapshot()

    async def pause(self):
        if self.task is not None and not self.task.done():
            self.pausing = True
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            if self.state["status"] == "running":
                self._refresh_timing()
                self._base_elapsed = float(self.state.get("elapsed_seconds") or 0.0)
                self._run_started_mono = None
                self.state.update(status="paused", phase="Paused")
                await self.persist()
        elif self.state.get("status") == "running":
            self._refresh_timing()
            self._base_elapsed = float(self.state.get("elapsed_seconds") or 0.0)
            self._run_started_mono = None
            self.state.update(status="paused", phase="Paused")
            await self.persist()
        self.pausing = False
        return self.snapshot()

    async def upload_sidecar(
        self, kind: str, content: bytes, *, meta: dict | None = None
    ) -> dict | None:
        pool = getattr(self.runtime(), "pool", None)
        if pool is None or not callable(getattr(pool, "lease", None)):
            return None
        sha256 = hashlib.sha256(content).hexdigest()
        nonce = encryption.new_nonce()
        random_id = secrets.randbits(63)
        output = tmp_path = None
        try:
            opening = asyncio.create_task(
                asyncio.to_thread(
                    self.staging._open_source,
                    len(content),
                    64 * BLOCK,
                    outstanding_bytes=self._outstanding_staging(),
                )
            )
            opened, interrupted = await covers._finish_owned(opening)
            if opened is not None:
                output, tmp_path = opened
            if interrupted:
                raise asyncio.CancelledError
            assert output is not None and tmp_path is not None
            await covers._owned_disk_call(output.write, content)
            await covers._owned_disk_call(output.flush)
            async with pool.lease(
                allow_users=True,
                prefer_premium=True,
                media=True,
                priority="preload",
            ) as client:
                image_options = {}
                if getattr(client, "supports_generated_thumbnails", False):
                    image_options["generate_thumbnail"] = False
                message = await client.send_staged(
                    self.settings.storage_channel,
                    tmp_path,
                    file_name=f"tgdrive-{kind}.jpg",
                    random_id=random_id,
                    offset=0,
                    size=len(content),
                    expected_sha256=sha256,
                    nonce=nonce,
                    **image_options,
                )
            if message is None or type(getattr(message, "id", None)) is not int:
                return None
            document = getattr(getattr(message, "native", message), "document", None)
            document_id = getattr(document, "id", None)
            if type(document_id) is not int:
                return None
            record = {
                "message_id": message.id,
                "size": len(content),
                "sha256": sha256,
                "document_id": document_id,
                "nonce": nonce,
            }
            if meta:
                for key in STORYBOARD_META_KEYS:
                    if key in meta:
                        record[key] = meta[key]
            return record
        finally:
            if output is not None:
                await covers._owned_disk_call(
                    self.staging._cleanup_source, output, tmp_path
                )

    async def render_file(self, source):
        data = source.data
        suffix = Path(data["name"]).suffix.lower()
        is_video = suffix in VIDEO_FORMATS and suffix != ".avif"
        source.cover_version = None
        if (
            source.mode == "missing_or_failed"
            and source.need_thumb
            and not source.need_poster
            and is_video
            and data.get("poster") is not None
        ):
            content = await source.read_poster()
            if content is not None:
                try:
                    cover = await self.staging.render_image(
                        content, authorize=source.authorize, background=True
                    )
                except ThumbnailBusy:
                    cover = None
                if cover:
                    source.cover_version = poster_identity(data)
                    if not source.need_storyboard:
                        return cover
                    result = {"thumbnail": cover}
                    sb = await self._render_storyboard(source)
                    result.update(sb)
                    return result
        temporary = output = None
        try:
            if is_video and source.need_poster:
                result: dict = {}
                if source.need_thumb or source.need_poster:
                    url = await source.open()
                    small, poster = await covers.generate_video_images(
                        Path("remote"),
                        data["name"],
                        background=True,
                        remote_url=url,
                        source_size=data["size"],
                    )
                    await source.close()
                    if source.need_thumb and small:
                        result["thumbnail"] = small
                    if source.need_poster and poster:
                        result["poster"] = poster
                if source.need_storyboard:
                    result.update(await self._render_storyboard(source))
                return result or None
            if (
                suffix in IMAGE_CODECS
                or suffix in IMAGE_FORMATS
                or suffix in VIDEO_FORMATS
                or suffix in AUDIO_FORMATS
            ):
                thumb = None
                if source.need_thumb:
                    url = await source.open()
                    thumb = await covers.generate(
                        Path("remote"),
                        data["name"],
                        background=True,
                        remote_url=url,
                        source_size=data["size"],
                    )
                    await source.close()
                if is_video and source.need_storyboard:
                    result = await self._render_storyboard(source)
                    if thumb:
                        result["thumbnail"] = thumb
                    return result or None
                return thumb
            if suffix != ".pdf":
                return None
            if data["size"] > PDF_BUDGET:
                raise SourceLimit("PDF exceeds 256 MiB rebuild limit")
            opening = asyncio.create_task(
                asyncio.to_thread(self.staging._open_source, data["size"], 64 * BLOCK)
            )
            opened, interrupted = await covers._finish_owned(opening)
            if opened is not None:
                output, temporary = opened
            if interrupted:
                raise asyncio.CancelledError
            assert output is not None and temporary is not None
            for start in range(0, data["size"], BLOCK):
                block = await source.read(start, min(BLOCK, data["size"] - start))
                await covers._owned_disk_call(output.write, block)
            await covers._owned_disk_call(output.flush)
            return await covers.generate(temporary, "cover" + suffix, background=True)
        finally:
            try:
                await source.close()
            finally:
                if output is not None:
                    await covers._owned_disk_call(
                        self.staging._cleanup_source, output, temporary
                    )

    async def _render_storyboard(self, source) -> dict:
        data = source.data
        if (
            data["size"] > SOURCE_BUDGET
            or source.admitted_bytes + data["size"] > source.budget
        ):
            return {"failures": {"storyboard": "source_limit"}}
        output = temporary = None
        try:
            opening = asyncio.create_task(
                asyncio.to_thread(self.staging._open_source, data["size"], 64 * BLOCK)
            )
            opened, interrupted = await covers._finish_owned(opening)
            if opened is not None:
                output, temporary = opened
            if interrupted:
                raise asyncio.CancelledError
            assert output is not None and temporary is not None
            for start in range(0, data["size"], BLOCK):
                block = await source.read(start, min(BLOCK, data["size"] - start))
                await covers._owned_disk_call(output.write, block)
            await covers._owned_disk_call(output.flush)
            status, sb_bytes, sb_meta = await covers.generate_storyboard(
                temporary, data["name"]
            )
            if status == "ok" and sb_bytes and sb_meta:
                return {"storyboard": sb_bytes, "storyboard_meta": sb_meta}
            if status == "failed":
                return {"failures": {"storyboard": "generation_failed"}}
            return {}
        except SourceLimit:
            return {"failures": {"storyboard": "source_limit"}}
        finally:
            if output is not None:
                await covers._owned_disk_call(
                    self.staging._cleanup_source, output, temporary
                )

    def _needed_assets(self, data: dict, mode: str) -> tuple[bool, bool, bool]:
        suffix = Path(data["name"]).suffix.lower()
        is_video = suffix in VIDEO_FORMATS and suffix != ".avif"
        if mode == "force":
            return True, is_video, is_video
        return (
            data.get("thumbnail") is None,
            is_video and data.get("poster") is None,
            is_video and data.get("storyboard") is None,
        )

    async def _store_assets(self, source, data: dict, rendered) -> tuple[int, int, int]:
        payload: dict = (
            {"thumbnail": rendered} if isinstance(rendered, bytes) else dict(rendered)
        )
        store = self.runtime().store
        pool = self.runtime().pool
        capacity = media_capacity_options(pool)
        updates: dict = {}
        failures: dict[str, str] = dict(data.get("preview_failures") or {})
        new_failures = payload.get("failures") or {}
        thumbs = posters = storyboards = 0
        old_ids = [data["message_id"]]
        for kind, max_bytes in (
            ("thumbnail", covers.MAX_BYTES),
            ("poster", MAX_POSTER_BYTES),
            ("storyboard", MAX_STORYBOARD_BYTES),
        ):
            content = payload.get(kind)
            if not content:
                if kind in new_failures:
                    failures[kind] = new_failures[kind]
                continue
            meta = payload.get("storyboard_meta") if kind == "storyboard" else None
            sidecar = await self.upload_sidecar(kind, content, meta=meta)
            if sidecar is not None:
                old = data.get(kind)
                if isinstance(old, dict) and isinstance(old.get("message_id"), int):
                    old_ids.append(old["message_id"])
                updates[kind] = sidecar
                failures.pop(kind, None)
                await asyncio.to_thread(
                    covers.save,
                    self.directory,
                    self.settings.storage_channel,
                    sidecar["message_id"],
                    content,
                    maximum=max_bytes,
                    **capacity,
                )
                if kind == "thumbnail":
                    thumbs += 1
                elif kind == "poster":
                    posters += 1
                else:
                    storyboards += 1
            elif kind == "thumbnail":
                await asyncio.to_thread(
                    covers.save,
                    self.directory,
                    self.settings.storage_channel,
                    data["message_id"],
                    content,
                    version=source.cover_version,
                    **capacity,
                )
                stored = await asyncio.to_thread(
                    covers.read,
                    self.directory,
                    self.settings.storage_channel,
                    data["message_id"],
                    version=source.cover_version,
                )
                if stored != content:
                    raise SourceLimit("Thumbnail cache is full or unavailable")
                thumbs += 1
        if updates or new_failures:
            setter = getattr(store, "set_file_previews", None)
            if callable(setter):
                kwargs = {**updates}
                if new_failures or failures != (data.get("preview_failures") or {}):
                    kwargs["preview_failures"] = failures or None
                await asyncio.to_thread(setter, "/" + data["id"], **kwargs)
        for msg_id in old_ids:
            await self.thumbnails.invalidate_file(self.settings.storage_channel, msg_id)
        return thumbs, posters, storyboards

    async def render_when_runnable(self, source):
        remaining_seconds = 960.0
        while remaining_seconds > 0:
            source.deferred = False
            began = time.monotonic()
            try:
                async with asyncio.timeout(remaining_seconds):
                    try:
                        cover = await self.render_file(source)
                    except SourceDeferred:
                        cover = None
            except TimeoutError:
                raise SourceLimit(
                    source.failure_reason or "Thumbnail rendering time budget reached"
                ) from None
            finally:
                remaining_seconds -= time.monotonic() - began
            if source.failure_reason:
                raise SourceLimit(source.failure_reason)
            if remaining_seconds <= 0:
                break
            if cover or not (source.deferred or self.busy()):
                return cover
            # render_file has drained native work and temporary sources.
            await self.wait_turn()
        raise SourceLimit("Thumbnail rendering time budget reached")

    async def run(self):
        priority = media_priority.set("preload")
        try:
            self.drive_id = self.runtime().store.drive_id
            mode = self.state.get("mode", "missing_or_failed")
            cursor = self.state.get("cursor")
            pending, visited, files = ["/"], set(), set()
            while pending:
                path = pending.pop()
                if path in visited:
                    continue
                visited.add(path)
                try:
                    await pacing.background.wait(2)
                    rows = await asyncio.to_thread(
                        self.runtime().store.list_directory, path
                    )
                except NotFoundError, NotDirectoryError, TrashedItemError:
                    # A concurrent move/deletion can invalidate this directory.
                    continue
                for row in rows.values():
                    if row["type"] == "file":
                        files.add(row["id"])
                    else:
                        pending.append(path.rstrip("/") + "/" + row["id"])
                self.state["total"] = len(files)
                await self.persist_progress()
                await asyncio.sleep(0)
            await self.persist()
            for item_id in sorted(files):
                if cursor is not None and item_id <= cursor:
                    continue
                try:
                    await pacing.background.wait()
                    store = self.runtime().store
                    data = await asyncio.to_thread(store.get_file, "/" + item_id)
                except NotFoundError, NotFileError, TrashedItemError:
                    self.state["skipped"] += 1
                    self.state["processed"] += 1
                    self.state["cursor"] = item_id
                    await self.persist()
                    continue
                self.state.update(current_name=data["name"], current_bytes=0)
                if Path(data["name"]).suffix.lower() not in SUPPORTED:
                    self.state["skipped"] += 1
                else:
                    need_thumb, need_poster, need_storyboard = self._needed_assets(
                        data, mode
                    )
                    if not (need_thumb or need_poster or need_storyboard):
                        self.state["skipped"] += 1
                    else:
                        await self.wait_turn()
                        source = RebuildSource(
                            self,
                            data,
                            mode=mode,
                            need_thumb=need_thumb,
                            need_poster=need_poster,
                            need_storyboard=need_storyboard,
                        )
                        try:
                            rendered = await self.render_when_runnable(source)
                            await source.authorize()
                            if rendered:
                                thumbs, posters, storyboards = await self._store_assets(
                                    source, data, rendered
                                )
                                asset_count = thumbs + posters + storyboards
                                self.state["thumbnails_generated"] += thumbs
                                self.state["posters_generated"] += posters
                                self.state["storyboards_generated"] += storyboards
                                if asset_count > 0:
                                    self.state["generated"] += 1
                                else:
                                    self.state["skipped"] += 1
                                    self.issue(
                                        data["name"],
                                        "No thumbnail within the rendering/read limits",
                                    )
                            else:
                                self.state["skipped"] += 1
                                self.issue(
                                    data["name"],
                                    "No thumbnail within the rendering/read limits",
                                )
                        except SourceLimit as error:
                            self.state["skipped"] += 1
                            self.issue(data["name"], str(error))
                        except Exception:
                            self.state["failed"] += 1
                            self.issue(
                                data["name"],
                                "File unavailable or preview generation failed",
                            )
                self.state["processed"] += 1
                self.state["cursor"] = item_id
                await self.persist()
                await asyncio.sleep(0.1)
            self._refresh_timing()
            self._base_elapsed = float(self.state.get("elapsed_seconds") or 0.0)
            self._run_started_mono = None
            self.state.update(
                status="completed",
                phase="Finished",
                current_name="",
                eta_seconds=0.0,
                finished_at=time.time(),
            )
        except asyncio.CancelledError:
            self._refresh_timing()
            self._base_elapsed = float(self.state.get("elapsed_seconds") or 0.0)
            self._run_started_mono = None
            if self.pausing or self.stopping:
                self.state.update(
                    status="paused",
                    phase=(
                        "Paused after server restart; resume to continue"
                        if self.stopping
                        else "Paused"
                    ),
                )
            else:
                self.state.update(
                    status="cancelled",
                    phase="Stopped",
                    finished_at=time.time(),
                )
        except Exception:
            self._refresh_timing()
            self._base_elapsed = float(self.state.get("elapsed_seconds") or 0.0)
            self._run_started_mono = None
            self.state.update(
                status="failed",
                phase="Could not continue; start a new rebuild",
                finished_at=time.time(),
            )
        finally:
            media_priority.reset(priority)
            await self.persist()

    def issue(self, name, reason):
        entry = {"name": name, "reason": reason}
        self.state["failed_files"] = [*self.state.get("failed_files", []), entry]
        self.state["recent_issues"] = [
            *self.state.get("recent_issues", []),
            entry,
        ][-5:]

    async def cancel(self):
        if self.task is not None and not self.task.done():
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            if self.state["status"] == "running":
                self._refresh_timing()
                self._base_elapsed = float(self.state.get("elapsed_seconds") or 0.0)
                self._run_started_mono = None
                self.state.update(
                    status="paused" if self.stopping else "cancelled",
                    phase=(
                        "Paused after server restart; resume to continue"
                        if self.stopping
                        else "Stopped"
                    ),
                    **({} if self.stopping else {"finished_at": time.time()}),
                )
                await self.persist()
        elif (
            self.state.get("status") in {"paused", "interrupted"} and not self.stopping
        ):
            self.state.update(
                status="cancelled",
                phase="Stopped",
                finished_at=time.time(),
            )
            await self.persist()
        return self.snapshot()

    async def close(self):
        self.stopping = True
        await self.cancel()

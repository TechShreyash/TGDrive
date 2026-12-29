"""Owner-started, bounded thumbnail regeneration, separate from transfer admission."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import itertools
import json
import secrets
import time
from contextlib import suppress
from pathlib import Path

from pymongo.errors import PyMongoError

from tgdrive.core import encryption
from tgdrive.core.concurrency import finish_owned, owned_worker
from tgdrive.core.errors import (
    NotDirectoryError,
    NotFileError,
    NotFoundError,
    TrashedItemError,
)
from tgdrive.media import generated_thumbnails as covers
from tgdrive.media.media_cache import write_checked_atomic
from tgdrive.media.media_reader import media_capacity_options
from tgdrive.media.media_scheduler import media_priority
from tgdrive.media.port import MediaUnavailableError
from tgdrive.media.posters import poster_identity
from tgdrive.media.rebuild_source import (
    BLOCK,
    PDF_BUDGET,
    RATE,
    SOURCE_BUDGET,
    RebuildMode,
    RebuildSource,
    SourceDeferred,
    SourceLimit,
    file_identity,
)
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
from tgdrive.storage.file_parts import STORYBOARD_META_KEYS, current_storyboard
from tgdrive.storage.mongo import DatabaseUnavailable

__all__ = [
    "BLOCK",
    "MAX_FAILED_FILES",
    "PDF_BUDGET",
    "RATE",
    "SOURCE_BUDGET",
    "RebuildMode",
    "RebuildSource",
    "SourceDeferred",
    "SourceLimit",
    "ThumbnailRebuild",
    "file_identity",
    "write_state",
]

VALID_MODES = {"missing_or_failed", "force"}
STATE_MAX_BYTES = 1024 * 1024
MAX_FAILED_FILES = 500
SUPPORTED = covers.SUPPORTED
STAGED_PICTURES = {".png", ".tif", ".tiff", ".webp"}
# Recorded results that no retry can change. "Everything" still checks again.
SETTLED = {"thumbnail": "no_artwork", "storyboard": "too_short"}
CHECK_BATCH = 500
# Wait out a short database outage; a longer one pauses the rebuild.
DATABASE_ERRORS = (DatabaseUnavailable, PyMongoError)
DATABASE_RETRY_SECONDS = (2, 5, 15, 30, 60)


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
            "failed_files_omitted": 0,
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
                failed = list(
                    value.get("failed_files", value.get("recent_issues") or [])
                )
                omitted = int(value.get("failed_files_omitted") or 0)
                if len(failed) > MAX_FAILED_FILES:
                    omitted += len(failed) - MAX_FAILED_FILES
                    failed = failed[-MAX_FAILED_FILES:]
                value["failed_files"] = failed
                value["failed_files_omitted"] = omitted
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
            await owned_worker(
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
            "failed_files_omitted": 0,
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
        async with self.start_lock:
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
            opened, interrupted = await finish_owned(opening)
            if opened is not None:
                output, tmp_path = opened
            if interrupted:
                raise asyncio.CancelledError
            assert output is not None and tmp_path is not None
            await owned_worker(output.write, content)
            await owned_worker(output.flush)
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
                await owned_worker(self.staging._cleanup_source, output, tmp_path)

    async def render_file(self, source):
        data = source.data
        suffix = Path(data["name"]).suffix.lower()
        is_video = suffix in VIDEO_FORMATS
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
                (suffix in IMAGE_CODECS and suffix not in STAGED_PICTURES)
                or suffix in VIDEO_FORMATS
                or suffix in AUDIO_FORMATS
            ):
                thumb = None
                if source.need_thumb:
                    url = await source.open()
                    try:
                        thumb = await covers.generate(
                            Path("remote"),
                            data["name"],
                            background=True,
                            remote_url=url,
                            source_size=data["size"],
                            raise_no_artwork=True,
                        )
                    except covers.NoArtwork:
                        return {"settled": ["thumbnail"]}
                    await source.close()
                if is_video and source.need_storyboard:
                    result = await self._render_storyboard(source)
                    if thumb:
                        result["thumbnail"] = thumb
                    return result or None
                return thumb
            # The renderer jumps around in these files, or first looks how large the
            # picture is. They are staged locally like PDFs instead of repeating
            # Telegram reads.
            if suffix != ".pdf" and suffix not in STAGED_PICTURES | {*IMAGE_FORMATS}:
                return None
            if data["size"] > source.budget:
                raise SourceLimit(
                    "PDF exceeds 256 MiB rebuild limit"
                    if suffix == ".pdf"
                    else "Image exceeds 64 MiB rebuild limit"
                )
            opening = asyncio.create_task(
                asyncio.to_thread(
                    self.staging._open_source,
                    data["size"],
                    64 * BLOCK,
                    outstanding_bytes=self._outstanding_staging(),
                )
            )
            opened, interrupted = await finish_owned(opening)
            if opened is not None:
                output, temporary = opened
            if interrupted:
                raise asyncio.CancelledError
            assert output is not None and temporary is not None
            for start in range(0, data["size"], BLOCK):
                block = await source.read(start, min(BLOCK, data["size"] - start))
                await owned_worker(output.write, block)
            await owned_worker(output.flush)
            return await covers.generate(temporary, "cover" + suffix, background=True)
        finally:
            try:
                await source.close()
            finally:
                if output is not None:
                    await owned_worker(self.staging._cleanup_source, output, temporary)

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
                asyncio.to_thread(
                    self.staging._open_source,
                    data["size"],
                    64 * BLOCK,
                    outstanding_bytes=self._outstanding_staging(),
                )
            )
            opened, interrupted = await finish_owned(opening)
            if opened is not None:
                output, temporary = opened
            if interrupted:
                raise asyncio.CancelledError
            assert output is not None and temporary is not None
            for start in range(0, data["size"], BLOCK):
                block = await source.read(start, min(BLOCK, data["size"] - start))
                await owned_worker(output.write, block)
            await owned_worker(output.flush)
            status, sb_bytes, sb_meta = await covers.generate_storyboard(
                temporary, data["name"]
            )
            if status == "ok" and sb_bytes and sb_meta:
                return {"storyboard": sb_bytes, "storyboard_meta": sb_meta}
            if status == "skipped":
                return {"settled": ["storyboard"]}
            if status == "failed":
                return {"failures": {"storyboard": "generation_failed"}}
            return {}
        except SourceLimit:
            return {"failures": {"storyboard": "source_limit"}}
        finally:
            if output is not None:
                await owned_worker(self.staging._cleanup_source, output, temporary)

    def _needed_assets(self, data: dict, mode: str) -> tuple[bool, bool, bool]:
        suffix = Path(data["name"]).suffix.lower()
        is_video = suffix in VIDEO_FORMATS
        if mode == "force":
            return True, is_video, is_video
        recorded = data.get("preview_failures") or {}

        def missing(kind):
            stored = (
                current_storyboard(data) if kind == "storyboard" else data.get(kind)
            )
            return stored is None and (
                kind not in SETTLED or recorded.get(kind) != SETTLED[kind]
            )

        need_thumb = missing("thumbnail")
        need_poster = is_video and missing("poster")
        need_storyboard = is_video and missing("storyboard")
        if (
            not (need_thumb or need_poster)
            and recorded.get("storyboard") == "source_limit"
            and data["size"] > SOURCE_BUDGET
        ):
            # Already reported once, and the file is still over the read limit.
            need_storyboard = False
        return need_thumb, need_poster, need_storyboard

    async def store_assets(
        self, data: dict, rendered
    ) -> tuple[int, int, int, dict[str, str]]:
        payload: dict = (
            {"thumbnail": rendered} if isinstance(rendered, bytes) else dict(rendered)
        )
        store = self.runtime().store
        pool = self.runtime().pool
        capacity = media_capacity_options(pool)
        updates: dict = {}
        failures: dict[str, str] = dict(data.get("preview_failures") or {})
        new_failures: dict[str, str] = dict(payload.get("failures") or {})
        settled = payload.get("settled") or ()
        failures.update({kind: SETTLED[kind] for kind in settled})
        thumbs = posters = storyboards = 0
        old_ids = [data["message_id"]]
        try:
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
                else:
                    failures[kind] = "upload_failed"
                    new_failures[kind] = "upload_failed"
        finally:
            if updates or new_failures or settled:
                setter = getattr(store, "set_file_previews", None)
                if callable(setter):
                    kwargs = {**updates}
                    if new_failures or failures != (data.get("preview_failures") or {}):
                        kwargs["preview_failures"] = failures or None
                    await asyncio.to_thread(setter, "/" + data["id"], **kwargs)
            for msg_id in old_ids:
                await self.thumbnails.invalidate_file(
                    self.settings.storage_channel, msg_id
                )
        return thumbs, posters, storyboards, new_failures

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

    async def _lookup(self, function, *args):
        """Read the catalog, waiting out a short database outage."""
        for delay in DATABASE_RETRY_SECONDS:
            try:
                return await asyncio.to_thread(function, *args)
            except DATABASE_ERRORS:
                self.state["phase"] = "Waiting for the database"
                await self.persist_progress()
                await asyncio.sleep(delay)
        return await asyncio.to_thread(function, *args)

    def _wanted_assets(self, data: dict, mode: str) -> dict[str, bool] | None:
        """What to make for a file, or None when it needs nothing."""
        if Path(data["name"]).suffix.lower() not in SUPPORTED:
            return None
        thumb, poster, storyboard = self._needed_assets(data, mode)
        if not (thumb or poster or storyboard):
            return None
        return {
            "need_thumb": thumb,
            "need_poster": poster,
            "need_storyboard": storyboard,
        }

    async def _rebuild_file(self, item_id: str, mode) -> bool:
        """Make one file's missing previews; False if it needs none after all."""
        try:
            await pacing.background.wait()
            data = await self._lookup(self.runtime().store.get_file, "/" + item_id)
        except NotFoundError, NotFileError, TrashedItemError:
            return False
        wanted = self._wanted_assets(data, mode)
        if wanted is None:
            return False
        self.state.update(current_name=data["name"], current_bytes=0)
        await self.wait_turn()
        source = RebuildSource(self, data, mode=mode, **wanted)
        try:
            rendered = await self.render_when_runnable(source)
            await source.authorize()
            if rendered:
                (
                    thumbs,
                    posters,
                    storyboards,
                    asset_failures,
                ) = await self.store_assets(data, rendered)
                asset_count = thumbs + posters + storyboards
                self.state["thumbnails_generated"] += thumbs
                self.state["posters_generated"] += posters
                self.state["storyboards_generated"] += storyboards
                settled = isinstance(rendered, dict) and rendered.get("settled")
                if asset_count > 0:
                    self.state["generated"] += 1
                    if asset_failures:
                        summary = ", ".join(
                            f"{k}: {v}" for k, v in sorted(asset_failures.items())
                        )
                        self.issue(
                            data["name"],
                            f"Partial preview failure ({summary})",
                        )
                elif asset_failures:
                    summary = ", ".join(
                        f"{k}: {v}" for k, v in sorted(asset_failures.items())
                    )
                    self.state["failed"] += 1
                    self.issue(
                        data["name"],
                        f"Preview failure ({summary})",
                    )
                elif settled:
                    self.state["skipped"] += 1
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
        except DATABASE_ERRORS:
            raise  # Not this file's fault; resuming tries it again.
        except Exception:
            self.state["failed"] += 1
            self.issue(
                data["name"],
                "File unavailable or preview generation failed",
            )
        return True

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
                    rows = await self._lookup(self.runtime().store.list_directory, path)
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
            remaining = sorted(files)
            if cursor is not None:
                remaining = [item_id for item_id in remaining if item_id > cursor]
            for batch in itertools.batched(remaining, CHECK_BATCH, strict=False):
                await pacing.background.wait()
                states = await self._lookup(
                    self.runtime().store.preview_states, list(batch)
                )
                for item_id in batch:
                    state = states.get(item_id)
                    worked = (
                        state is not None
                        and self._wanted_assets(state, mode) is not None
                        and await self._rebuild_file(item_id, mode)
                    )
                    if not worked:
                        self.state["skipped"] += 1
                    self.state["processed"] += 1
                    self.state["cursor"] = item_id
                    if worked:
                        await self.persist()
                        await asyncio.sleep(0.1)
                await self.persist_progress()
            self._refresh_timing()
            self._base_elapsed = float(self.state.get("elapsed_seconds") or 0.0)
            self._run_started_mono = None
            self.state.update(
                status="completed",
                phase="Finished",
                current_name="",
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
        except DATABASE_ERRORS:
            self._refresh_timing()
            self._base_elapsed = float(self.state.get("elapsed_seconds") or 0.0)
            self._run_started_mono = None
            self.state.update(
                status="paused",
                phase="Paused because the database is unavailable; resume to continue",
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
        failed = [*self.state.get("failed_files", []), entry]
        if len(failed) > MAX_FAILED_FILES:
            omitted = len(failed) - MAX_FAILED_FILES
            failed = failed[-MAX_FAILED_FILES:]
            self.state["failed_files_omitted"] = (
                int(self.state.get("failed_files_omitted") or 0) + omitted
            )
        self.state["failed_files"] = failed
        self.state["recent_issues"] = [
            *self.state.get("recent_issues", []),
            entry,
        ][-5:]

    async def cancel(self):
        async with self.start_lock:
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
                self.state.get("status") in {"paused", "interrupted"}
                and not self.stopping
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

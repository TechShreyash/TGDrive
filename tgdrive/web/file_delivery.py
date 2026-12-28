"""File, media, preview, archive-book, thumbnail, and poster delivery routes."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import mimetypes
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from functools import partial
from typing import Annotated, Any, cast

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse

from tgdrive.core import sizing
from tgdrive.core.errors import DriveError
from tgdrive.core.helper_memory import LISTING_BYTES, helpers
from tgdrive.core.runtime import drive_admission
from tgdrive.core.security import SESSION_COOKIE, InvalidSession, SessionManager
from tgdrive.media.archive_preview import ArchivePreviewCache
from tgdrive.media.generated_thumbnails import preview_cache_dir
from tgdrive.media.generated_thumbnails import read as read_preview_image
from tgdrive.media.media_cache import disk_call
from tgdrive.media.port import (
    MediaConflictError,
    MediaInvalidError,
    MediaUnsupportedError,
    TelegramFileNotFound,
    TelegramVariantNotFound,
)
from tgdrive.media.posters import (
    load_poster,
    load_storyboard,
    load_thumbnail_document,
    poster_identity,
    read_sidecar,
    thumbnail_identity,
)
from tgdrive.media.previews import describe_media, describe_preview
from tgdrive.media.ranges import RangeNotSatisfiable, parse_byte_range
from tgdrive.media.thumbnails import (
    Thumbnail,
    ThumbnailBusy,
    ThumbnailCache,
    load_thumbnail,
)
from tgdrive.recovery.backup import RecoveryConflict
from tgdrive.storage.catalog_shares import CatalogShareDomain, ShareDenied
from tgdrive.storage.file_parts import current_storyboard
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.web.context import WebContext
from tgdrive.web.file_bandwidth import FILE_DELIVERY_CHECK
from tgdrive.web.media_streaming import (
    _content_disposition,
    _is_playback_request,
    _not_modified,
    _record_request_error,
    _request_range,
    media_etag,
    stream_telegram_file,
)
from tgdrive.web.share_links import share_unlock, unlock_cookie_name

logger = logging.getLogger(__name__)
RECENT_WRITE_SECONDS = 600
# A catalog lookup is reused only while nothing changed, and never for longer.
ACCESS_LOOKUP_SECONDS = 30
_UNKNOWN: Any = object()


class StoredFileMissing(HTTPException):
    """A file the catalog knows, but Telegram no longer has."""

    def __init__(self, auth: str | None) -> None:
        missing = TelegramFileNotFound
        super().__init__(404, missing.visitor_detail if auth else missing.public_detail)


async def _stored_file_missing(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StoredFileMissing)
    return JSONResponse(
        {"detail": exc.detail, "code": TelegramFileNotFound.code},
        status_code=exc.status_code,
        headers={"Cache-Control": "no-store"},
    )


@dataclass
class ZipPreviewState:
    """Bounded concurrency and cache state for ZIP/book previews."""

    cache: ArchivePreviewCache = field(
        default_factory=lambda: ArchivePreviewCache(
            maximum=sizing.current().listing_cache_bytes,
            entries=max(16, sizing.current().listing_cache_bytes // (4 * 1024**2)),
        )
    )
    slots: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(2 * sizing.current().previews)
    )
    pending_requests: int = 0


@dataclass
class OpenedTracker:
    """Rate-limited background recorder for recently opened file IDs."""

    opened_at: dict[str, float] = field(default_factory=dict)
    opened_pending: dict[str, MongoStore] = field(default_factory=dict)
    opened_tasks: set[asyncio.Task[None]] = field(default_factory=set)

    async def _write_opened(self) -> None:
        while self.opened_pending:
            item_id, store = next(iter(self.opened_pending.items()))
            try:
                await asyncio.to_thread(store.mark_opened, item_id)
            except Exception:
                logger.debug("Could not record a file open", exc_info=True)
            else:
                self.opened_at[item_id] = time.monotonic()
                if len(self.opened_at) > 10_000:
                    self.opened_at.pop(next(iter(self.opened_at)))
            finally:
                self.opened_pending.pop(item_id, None)

    def record(self, store: MongoStore, item_id: str) -> None:
        now = time.monotonic()
        if (
            item_id in self.opened_pending
            or len(self.opened_pending) >= 128
            or now - self.opened_at.get(item_id, -1e9) < RECENT_WRITE_SECONDS
        ):
            return
        self.opened_pending[item_id] = store
        if not any(not task.done() for task in self.opened_tasks):
            task = asyncio.create_task(self._write_opened(), name="record-file-open")
            self.opened_tasks.add(task)
            task.add_done_callback(self.opened_tasks.discard)


@dataclass(frozen=True, slots=True)
class FileDeliveryHooks:
    """Optional indirection hooks so app-level test patches remain effective."""

    stream_file: Callable[..., Awaitable[Response]] = stream_telegram_file
    describe_preview: Callable[..., Awaitable[dict[str, object]]] = describe_preview
    describe_media: Callable[..., Awaitable[dict[str, object]]] = describe_media
    load_thumbnail: Callable[..., Awaitable[Thumbnail | None]] = load_thumbnail
    load_poster: Callable[..., Awaitable[Thumbnail | None]] = load_poster
    load_storyboard: Callable[..., Awaitable[Thumbnail | None]] = load_storyboard
    load_thumbnail_document: Callable[..., Awaitable[Thumbnail | None]] = (
        load_thumbnail_document
    )


@dataclass(frozen=True, slots=True)
class FileGrant:
    """One successful catalog lookup and the facts that must still hold."""

    store: MongoStore
    change_token: tuple[int, int]
    checked_at: float
    data: dict[str, Any]
    shared: bool
    expires_at: Any
    password_hash: str | None


def stored_file_identity(
    data: dict[str, Any],
) -> tuple[int, int, list[dict[str, Any]] | None]:
    return data["message_id"], data["size"], data.get("parts")


class FileDeliveryService:
    """Owns file authorization, access revalidation, open tracking, and ZIP cache."""

    def __init__(
        self,
        context: WebContext,
        *,
        sessions: SessionManager,
        stream_fair_key: bytes,
        opened_tracker: OpenedTracker | None = None,
        zip_state: ZipPreviewState | None = None,
    ) -> None:
        self.context = context
        self.sessions = sessions
        self.stream_fair_key = stream_fair_key
        self.opened_tracker = opened_tracker or OpenedTracker()
        self.zip_state = zip_state or ZipPreviewState()
        self._grants: OrderedDict[tuple[str | None, str], FileGrant] = OrderedDict()

    def record_opened(self, store: MongoStore, item_id: str) -> None:
        self.opened_tracker.record(store, item_id)

    def _open_store(self, request: Request) -> MongoStore:
        store = self.context.store(request)
        if drive_admission(
            self.context.runtime(request), check_replica=False
        ).blocks_media_and_shares:
            raise RecoveryConflict(
                "File access is paused until this installation is recovered. "
                "Preserve local data and recover the latest Telegram checkpoint."
            )
        return store

    def _look_up(self, request: Request, path: str, auth: str | None) -> FileGrant:
        """Read the file and its access from the catalog, in one lookup."""
        context = self.context
        store = self._open_store(request)
        shared = auth is not None or not context.is_admin(request)
        unlock = share_unlock(request, context.settings, auth)
        password_hash = None

        def check_password(value: str) -> bool:
            nonlocal password_hash
            password_hash = value
            return unlock is not None and unlock(value)

        # Taken before the lookup: a change during it makes the grant stale.
        change_token, checked_at = store.change_token, time.monotonic()
        try:
            data = store.get_file(
                path,
                share_token=(auth or "") if shared else None,
                share_unlock=check_password,
            )
        except ShareDenied, DriveError:
            if shared:
                raise HTTPException(
                    status_code=403, detail="Invalid share link"
                ) from None
            raise
        return FileGrant(
            store=store,
            change_token=change_token,
            checked_at=checked_at,
            data=data,
            shared=shared,
            expires_at=data.pop("share_expires_at", _UNKNOWN) if shared else None,
            password_hash=password_hash,
        )

    def _still_valid(
        self, request: Request, auth: str | None, grant: FileGrant
    ) -> bool:
        """Repeat every check that needs no database; False asks for a lookup."""
        store = self._open_store(request)
        if (
            store is not grant.store
            or store.change_token != grant.change_token
            or time.monotonic() - grant.checked_at >= ACCESS_LOOKUP_SECONDS
            or drive_admission(
                self.context.runtime(request), check_replica=False
            ).pauses_admission
        ):
            return False
        try:
            # Without ownership, another process may be changing the catalog.
            store.backend.check_owner()
        except DatabaseUnavailable:
            return False
        if not grant.shared:
            return auth is None and self.context.is_admin(request)
        if (
            grant.expires_at is _UNKNOWN
            or CatalogShareDomain.unexpired_share({"expires_at": grant.expires_at})
            is None
        ):
            return False
        if grant.password_hash is None:
            return True
        unlock = share_unlock(request, self.context.settings, auth)
        return unlock is not None and unlock(grant.password_hash)

    def _set_fair_group(
        self, request: Request, auth: str | None, data: dict[str, Any]
    ) -> None:
        fair_scope = request.scope.get("tgdrive.media_fair_scope")
        if fair_scope is None or fair_scope.group is not None:
            return
        token = request.cookies.get(SESSION_COOKIE)
        nonce = None
        if token:
            with suppress(InvalidSession):
                nonce = self.sessions.verify(token).get("nonce")
        identity = (
            ("session", nonce)
            if nonce is not None
            else ("share", auth)
            if auth is not None
            else None
        )
        if identity is not None:
            content = (identity, data["id"], data["message_id"], data["size"])
            fair_scope.group = hmac.new(
                self.stream_fair_key, repr(content).encode(), hashlib.sha256
            ).hexdigest()

    @staticmethod
    def _lookup_path(path: str) -> str:
        """An item is addressed by its ID alone, so a moved file still opens."""
        return path if path == "/" else "/" + path.rstrip("/").rsplit("/", 1)[-1]

    def authorized_file(
        self, request: Request, path: str, auth: str | None
    ) -> tuple[str, dict[str, object]]:
        """Look the file up now, in the calling thread."""
        data = self._look_up(request, self._lookup_path(path), auth).data
        self._set_fair_group(request, auth, data)
        return data["path"].rstrip("/") + "/" + data["id"], data

    async def open_file(
        self, request: Request, path: str, auth: str | None
    ) -> tuple[str, dict[str, Any]]:
        """Authorize this request now, without a lookup if nothing changed.

        Runs on the event loop, which owns the grants. Callers must not modify
        the returned record.
        """
        key = auth, self._lookup_path(path)
        grant = self._grants.get(key)
        if grant is None or not self._still_valid(request, auth, grant):
            grant = await asyncio.to_thread(self._look_up, request, key[1], auth)
            self._grants[key] = grant
            if len(self._grants) > sizing.current().access_grants:
                self._grants.popitem(last=False)
        self._grants.move_to_end(key)
        data = grant.data
        self._set_fair_group(request, auth, data)
        return data["path"].rstrip("/") + "/" + data["id"], data

    def file_access_check(
        self,
        request: Request,
        path: str,
        auth: str | None,
        file_data: dict[str, Any] | None = None,
        *,
        source_identity: Callable[[dict[str, Any]], object] = stored_file_identity,
        changed_detail: str = "File changed; refresh the directory",
    ) -> Callable[[], Awaitable[None]]:
        expected = source_identity(file_data) if file_data is not None else None

        async def recheck() -> None:
            _, current = await self.open_file(request, path, auth)
            if (
                expected is not None
                and current is not file_data
                and source_identity(current) != expected
            ):
                raise HTTPException(409, changed_detail)

        return recheck

    def image_load_scope(
        self, request: Request, file_id: str, auth: str | None
    ) -> tuple[str, bytes]:
        credentials = (
            (request.cookies.get(SESSION_COOKIE),)
            if auth is None
            else (auth, request.cookies.get(unlock_cookie_name(auth)))
        )
        return file_id, hmac.digest(
            self.stream_fair_key, repr(credentials).encode(), "sha256"
        )


def build_file_delivery_router(
    app: FastAPI,
    service: FileDeliveryService,
    *,
    hooks: FileDeliveryHooks | None = None,
) -> APIRouter:
    app.add_exception_handler(StoredFileMissing, _stored_file_missing)
    router = APIRouter()
    context = service.context
    settings = context.settings
    resolved_hooks = hooks or FileDeliveryHooks()
    app.state.zip_preview = service.zip_state

    @router.get("/api/v1/embed")
    async def embed_file(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str, Query(min_length=1, max_length=512)],
    ) -> dict[str, object]:
        _, data = await service.open_file(request, path, auth)
        return {
            "path": "",
            **{key: data[key] for key in ("id", "name", "type", "size", "upload_date")},
        }

    @router.get("/api/v1/preview")
    async def file_preview(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
    ) -> dict[str, object]:
        path, file_data = await service.open_file(request, path, auth)
        if auth is None:
            service.record_opened(context.store(request), file_data["id"])
        recheck = service.file_access_check(request, path, auth)
        try:
            runtime = context.runtime(request)
            result = await resolved_hooks.describe_preview(
                pool=runtime.pool,
                channel_id=settings.storage_channel,
                message_id=file_data["message_id"],
                parts=file_data.get("parts"),
                file_name=file_data["name"],
                size=file_data["size"],
                path=path,
                auth=auth,
                cache=getattr(runtime, "media_cache", None),
            )
        except TelegramFileNotFound as exc:
            await recheck()
            raise StoredFileMissing(auth) from exc
        await recheck()
        return result

    @router.get("/api/v1/books")
    async def zip_preview(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
        entry: Annotated[str | None, Query(min_length=1, max_length=1024)] = None,
    ) -> Response:
        from tgdrive.media.archive_preview import parse_archive
        from tgdrive.media.file_range import read_range

        path, data = await service.open_file(request, path, auth)
        if auth is None:
            service.record_opened(context.store(request), data["id"])
        zip_state = service.zip_state
        key = zip_state.cache.key(data, entry)
        if zip_state.pending_requests >= 16 * sizing.current().previews:
            raise HTTPException(
                503,
                "The ZIP preview is busy. Try again shortly.",
                headers={"Retry-After": "2"},
            )
        authorize = service.file_access_check(
            request,
            path,
            auth,
            data,
            changed_detail="The stored ZIP changed. Reopen it.",
        )
        request.scope[FILE_DELIVERY_CHECK] = authorize
        zip_state.pending_requests += 1
        acquired = False
        memory = 0

        async def fetch(start: int, count: int) -> bytes:
            runtime = context.runtime(request)
            return await read_range(
                runtime.pool,
                settings.storage_channel,
                data,
                start,
                count,
                authorize,
                cache=getattr(runtime, "media_cache", None),
            )

        def response(payload: tuple[bytes, str]) -> Response:
            content, etag = payload
            headers = {
                "Cache-Control": "private, no-cache",
                "Vary": "Cookie",
                "ETag": etag,
                "X-Content-Type-Options": "nosniff",
            }
            if etag in [
                value.strip()
                for value in request.headers.get("if-none-match", "").split(",")
            ]:
                return Response(status_code=304, headers=headers)
            return Response(content, media_type="application/json", headers=headers)

        try:
            # Waiters hold only descriptors; no parser slot or page buffer.
            async with asyncio.timeout(55), zip_state.cache.hold(key):
                await authorize()
                cached = zip_state.cache.get(key)
                if cached is not None:
                    return response(cached)
                try:
                    async with asyncio.timeout(10):
                        await zip_state.slots.acquire()
                        acquired = True
                        memory = await helpers.acquire(LISTING_BYTES)
                except TimeoutError as exc:
                    raise HTTPException(
                        503,
                        "The ZIP preview is busy. Try again shortly.",
                        headers={"Retry-After": "2"},
                    ) from exc
                await authorize()
                try:
                    result = await parse_archive(data, fetch, entry)
                except MediaUnsupportedError as exc:
                    await authorize()
                    raise HTTPException(415, str(exc)) from exc
                except MediaInvalidError as exc:
                    await authorize()
                    raise HTTPException(422, str(exc)) from exc
                except MediaConflictError as exc:
                    await authorize()
                    raise HTTPException(409, str(exc)) from exc
                except TelegramFileNotFound as exc:
                    await authorize()
                    raise StoredFileMissing(auth) from exc
                except HTTPException:
                    await authorize()
                    raise
                await authorize()
                return response(zip_state.cache.put(key, result))
        except TimeoutError as exc:
            raise HTTPException(
                503,
                "The ZIP preview is busy. Try again shortly.",
                headers={"Retry-After": "2"},
            ) from exc
        finally:
            if memory:
                helpers.release(memory)
            if acquired:
                zip_state.slots.release()
            zip_state.pending_requests -= 1

    @router.get("/api/v1/thumbnail")
    async def file_thumbnail(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
        version: Annotated[str | None, Query(pattern=r"^[0-9a-f]{16}$")] = None,
    ) -> Response:
        path, file_data = await service.open_file(request, path, auth)
        headers = {"Cache-Control": "private, no-cache", "Vary": "Cookie"}

        def file_identity(data: dict[str, Any]) -> object:
            return (
                data["message_id"],
                data["size"],
                tuple(
                    (part["message_id"], part["offset"], part["size"], part["sha256"])
                    for part in data.get("parts") or []
                ),
                poster_identity(data),
                thumbnail_identity(data),
            )

        identity = cast(tuple[object, ...], file_identity(file_data))
        key = (settings.storage_channel, *identity)
        pool = context.runtime(request).pool

        recheck = service.file_access_check(
            request, path, auth, file_data, source_identity=file_identity
        )
        request.scope[FILE_DELIVERY_CHECK] = recheck

        cache_dir = preview_cache_dir(settings.resolved_cache_dir)
        thumb_doc = file_data.get("thumbnail")

        async def read_local() -> Thumbnail | None:
            if thumb_doc is not None:
                return await read_sidecar(
                    directory=cache_dir,
                    channel_id=settings.storage_channel,
                    sidecar=thumb_doc,
                    max_bytes=app.state.thumbnails.max_image_bytes,
                )
            # Pre-v2.3 images. Startup moves them into the shared cache; the
            # old folder is read only when that move was not possible.
            for directory in (cache_dir, settings.resolved_cache_dir / "thumbnails"):
                for source in (poster_identity(file_data), None):
                    content = await disk_call(
                        read_preview_image,
                        directory,
                        settings.storage_channel,
                        file_data["message_id"],
                        version=source,
                    )
                    if content:
                        return Thumbnail(content, "image/jpeg")
            return None

        async def load_cover() -> Thumbnail | None:
            """Ask Telegram, or return None for the 204 that means an icon."""
            if thumb_doc is not None:
                return await resolved_hooks.load_thumbnail_document(
                    pool=pool,
                    channel_id=settings.storage_channel,
                    thumbnail=thumb_doc,
                    directory=cache_dir,
                    authorize=recheck,
                    name=file_data["name"],
                )
            # Telegram makes no image from encrypted bytes, and TGDrive has
            # already found no artwork in this file.
            if (
                any("nonce" in part for part in file_data.get("parts") or [])
                or (file_data.get("preview_failures") or {}).get("thumbnail")
                == "no_artwork"
            ):
                return None
            return await resolved_hooks.load_thumbnail(
                pool=pool,
                channel_id=settings.storage_channel,
                message_id=file_data["message_id"],
            )

        try:
            thumbnail = await app.state.thumbnails.get(
                key,
                load_cover,
                read_local=read_local,
                load_scope=service.image_load_scope(request, file_data["id"], auth),
            )
        except ThumbnailBusy:
            await recheck()
            return JSONResponse(
                {
                    "code": "THUMBNAIL_BUSY",
                    "detail": "Thumbnail temporarily unavailable",
                },
                status_code=503,
                headers={**headers, "Retry-After": "5"},
            )
        # Even a cache hit or conditional 304 must pass today's share/session
        # authorization. Nothing in the payload cache grants access to a file.
        await recheck()
        if thumbnail is None:
            # Optional derivative absence is a successful icon fallback, not a
            # missing original. Keep real authorization/file failures distinct.
            return Response(status_code=204, headers=headers)
        if (
            auth is None
            and version is not None
            and thumb_doc is not None
            and thumb_doc["sha256"].startswith(version)
        ):
            # The address names these exact bytes, so the owner's browser can
            # keep them. Shares keep asking: their access can end at any time.
            headers["Cache-Control"] = "private, max-age=31536000, immutable"
        headers["ETag"] = thumbnail.etag
        if _not_modified(request, thumbnail.etag):
            return Response(status_code=304, headers=headers)
        return Response(
            thumbnail.content, media_type=thumbnail.media_type, headers=headers
        )

    async def _serve_sidecar_route(
        request: Request,
        path: str,
        auth: str | None,
        *,
        field_name: str,
        cache: ThumbnailCache,
        loader: Callable[..., Awaitable[Thumbnail | None]],
        busy_code: str,
        busy_detail: str,
        extra_headers: Callable[[dict[str, Any]], dict[str, str]] | None = None,
    ) -> Response:
        path, file_data = await service.open_file(request, path, auth)
        headers = {"Cache-Control": "private, no-cache", "Vary": "Cookie"}

        def sidecar_source(data: dict[str, Any]) -> object:
            return stored_file_identity(data), data.get(field_name)

        authorize = service.file_access_check(
            request, path, auth, file_data, source_identity=sidecar_source
        )
        request.scope[FILE_DELIVERY_CHECK] = authorize
        sidecar = (
            current_storyboard(file_data)
            if field_name == "storyboard"
            else file_data.get(field_name)
        )
        if sidecar is None:
            await authorize()
            return Response(status_code=204, headers=headers)
        if extra_headers is not None:
            headers.update(extra_headers(sidecar))
        key = (
            settings.storage_channel,
            sidecar["message_id"],
            sidecar["size"],
            sidecar["sha256"],
            sidecar.get("document_id"),
        )

        directory = preview_cache_dir(settings.resolved_cache_dir)

        async def load() -> Thumbnail | None:
            return await loader(
                pool=context.runtime(request).pool,
                channel_id=settings.storage_channel,
                **{field_name: sidecar},
                directory=directory,
                authorize=authorize,
                name=file_data["name"],
            )

        try:
            image = await cache.get(
                key,
                load,
                read_local=partial(
                    read_sidecar,
                    directory=directory,
                    channel_id=settings.storage_channel,
                    sidecar=sidecar,
                    max_bytes=cache.max_image_bytes,
                ),
                load_scope=service.image_load_scope(request, file_data["id"], auth),
            )
        except ThumbnailBusy:
            await authorize()
            return JSONResponse(
                {"code": busy_code, "detail": busy_detail},
                status_code=503,
                headers={**headers, "Retry-After": "5"},
            )
        await authorize()
        if image is None:
            return Response(status_code=204, headers=headers)
        headers["ETag"] = image.etag
        if _not_modified(request, image.etag):
            return Response(status_code=304, headers=headers)
        return Response(image.content, media_type="image/jpeg", headers=headers)

    @router.get("/api/v1/poster")
    async def file_poster(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
    ) -> Response:
        return await _serve_sidecar_route(
            request,
            path,
            auth,
            field_name="poster",
            cache=app.state.posters,
            loader=resolved_hooks.load_poster,
            busy_code="POSTER_BUSY",
            busy_detail="Poster temporarily unavailable",
        )

    @router.get("/api/v1/storyboard")
    async def file_storyboard(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
    ) -> Response:
        return await _serve_sidecar_route(
            request,
            path,
            auth,
            field_name="storyboard",
            cache=app.state.storyboards,
            loader=resolved_hooks.load_storyboard,
            busy_code="STORYBOARD_BUSY",
            busy_detail="Storyboard temporarily unavailable",
            extra_headers=lambda sb: {
                "X-Storyboard-Cols": str(sb["cols"]),
                "X-Storyboard-Rows": str(sb["rows"]),
                "X-Storyboard-Count": str(sb["count"]),
                "X-Storyboard-Interval-Sec": str(sb["interval_sec"]),
                "X-Storyboard-Tile-W": str(sb["tile_w"]),
                "X-Storyboard-Tile-H": str(sb["tile_h"]),
            },
        )

    @router.get("/api/v1/media")
    async def file_media(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
    ) -> dict[str, object]:
        path, file_data = await service.open_file(request, path, auth)
        if auth is None:
            service.record_opened(context.store(request), file_data["id"])
        recheck = service.file_access_check(request, path, auth)
        try:
            result = await resolved_hooks.describe_media(
                pool=context.runtime(request).pool,
                channel_id=settings.storage_channel,
                message_id=file_data["message_id"],
                parts=file_data.get("parts"),
                file_name=file_data["name"],
                size=file_data["size"],
            )
        except TelegramFileNotFound as exc:
            await recheck()
            raise StoredFileMissing(auth) from exc
        await recheck()
        storyboard = current_storyboard(file_data)
        if storyboard is not None:
            result = {
                **result,
                "storyboard": {
                    key: storyboard[key]
                    for key in (
                        "cols",
                        "rows",
                        "count",
                        "interval_sec",
                        "tile_w",
                        "tile_h",
                    )
                },
            }
        return result

    @router.api_route("/file", methods=["GET", "HEAD"])
    async def download_file(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
        download: bool = False,
        preview: bool = False,
        quality: Annotated[str | None, Query(max_length=128)] = None,
        request_id: Annotated[
            str | None, Query(max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
        ] = None,
    ) -> Response:
        path, file_data = await service.open_file(request, path, auth)
        if request.method == "GET":
            mime = (
                mimetypes.guess_type(file_data["name"])[0] or "application/octet-stream"
            )
            if download:
                kind = "download_requests"
            elif _is_playback_request(
                request, mime, download=download, preview=preview
            ):
                kind = "playback_requests"
            else:
                kind = "unknown_file_requests"
            request.app.state.traffic.classify(request.scope, kind)
        if auth is None and request.method == "GET":
            service.record_opened(context.store(request), file_data["id"])

        progress = None
        if request_id and request.method == "GET":
            progress = app.state.file_requests.begin(
                request_id,
                (settings.storage_channel, file_data["message_id"], file_data["size"]),
                request.headers.get("range", ""),
            )

        authorize = service.file_access_check(
            request,
            path,
            auth,
            file_data,
            changed_detail="The stored file changed. Restart the download.",
        )
        request.scope[FILE_DELIVERY_CHECK] = authorize

        if request.method == "HEAD" and quality is None:
            total = file_data["size"]
            tag = media_etag(
                settings.storage_channel,
                file_data["message_id"],
                total,
                parts=file_data.get("parts"),
            )
            mime = (
                mimetypes.guess_type(file_data["name"])[0] or "application/octet-stream"
            )
            headers = {
                "Accept-Ranges": "bytes",
                "Content-Encoding": "identity",
                "ETag": tag,
                "Cache-Control": "private, no-store, no-transform",
                "Content-Disposition": _content_disposition(
                    file_data["name"], mime, download=download, preview=preview
                ),
            }
            if _not_modified(request, tag):
                return Response(status_code=304, headers=headers)
            try:
                selected = parse_byte_range(_request_range(request, tag), total)
            except RangeNotSatisfiable as exc:
                return Response(
                    status_code=416,
                    headers=headers | {"Content-Range": exc.content_range},
                )
            headers["Content-Length"] = str(selected.length)
            if selected.content_range:
                headers["Content-Range"] = selected.content_range
            return Response(
                status_code=206 if selected.is_partial else 200,
                headers=headers,
                media_type=mime,
            )
        try:
            runtime = context.runtime(request)
            response = await resolved_hooks.stream_file(
                pool=runtime.pool,
                channel_id=settings.storage_channel,
                message_id=file_data["message_id"],
                parts=file_data.get("parts"),
                file_name=file_data["name"],
                expected_size=file_data["size"],
                request=request,
                download=download,
                preview=preview,
                quality=quality,
                authorize=authorize,
                request_id=request_id,
                request_status=progress,
                cache=getattr(runtime, "media_cache", None),
                preloads=getattr(runtime, "preloads", None),
            )
            if progress is not None and progress["phase"] == "checking_file":
                progress["phase"] = None
            return response
        except BaseException as exc:
            _record_request_error(progress, exc)
            if isinstance(exc, TelegramVariantNotFound):
                raise HTTPException(404, "This media quality is unavailable") from exc
            if isinstance(exc, TelegramFileNotFound):
                raise StoredFileMissing(auth) from exc
            raise

    @router.get("/api/v1/file-status")
    async def file_status(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        request_id: Annotated[
            str, Query(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
        ],
        auth: Annotated[str | None, Query(max_length=512)] = None,
    ) -> JSONResponse:
        _, data = await service.open_file(request, path, auth)
        pool = context.runtime(request).pool
        estimate = getattr(pool, "queue_estimate", None)
        status = app.state.file_requests.status(
            request_id,
            (settings.storage_channel, data["message_id"], data["size"]),
            estimate,
        )
        if status["code"] == TelegramFileNotFound.code:
            status["detail"] = StoredFileMissing(auth).detail
        return JSONResponse(
            status,
            headers={"Cache-Control": "no-store"},
        )

    return router

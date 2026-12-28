"""List the files in a stored archive, and deliver one of them on its own."""

from __future__ import annotations

import asyncio
import json
import mimetypes
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, Response

from tgdrive.core import sizing
from tgdrive.core.helper_memory import LISTING_BYTES, helpers
from tgdrive.media.archive_entry import ArchiveEntry, read_entry
from tgdrive.media.port import (
    MediaConflictError,
    MediaInvalidError,
    MediaUnsupportedError,
    TelegramFileNotFound,
)
from tgdrive.web.file_bandwidth import FILE_DELIVERY_CHECK
from tgdrive.web.file_delivery import FileDeliveryService, StoredFileMissing
from tgdrive.web.media_streaming import (
    SAFE_INLINE_IMAGE_TYPES,
    _content_disposition,
    _prime_response,
)

_BUSY = "The archive preview is busy. Try again shortly."
_CHANGED = "The stored archive changed. Reopen it."
_MEDIA_STATUS: tuple[tuple[type[Exception], int], ...] = (
    (MediaUnsupportedError, 415),
    (MediaInvalidError, 422),
    (MediaConflictError, 409),
)


def _busy() -> HTTPException:
    return HTTPException(503, _BUSY, headers={"Retry-After": "2"})


def _http_error(error: Exception, auth: str | None) -> HTTPException | None:
    if isinstance(error, TelegramFileNotFound):
        return StoredFileMissing(auth)
    for kind, status in _MEDIA_STATUS:
        if isinstance(error, kind):
            return HTTPException(status, str(error))
    return None


async def _nothing() -> AsyncGenerator[bytes]:
    return
    yield b""


async def _release_nothing() -> None:
    """Pooled reads own and release their accounts themselves."""


def build_archive_delivery_router(service: FileDeliveryService) -> APIRouter:
    router = APIRouter()
    context = service.context
    settings = context.settings
    zip_state = service.zip_state

    async def read_directory(
        request: Request,
        data: dict[str, Any],
        auth: str | None,
        entry: str | None,
        authorize: Callable[[], Awaitable[None]],
    ) -> tuple[bytes, str]:
        """All entries of an archive, or the place of one, as JSON with its tag."""
        from tgdrive.media.archive_preview import parse_archive
        from tgdrive.media.file_range import read_range

        key = zip_state.cache.key(data, entry)
        if zip_state.pending_requests >= 16 * sizing.current().previews:
            raise _busy()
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

        try:
            # Waiters hold only descriptors; no parser slot or page buffer.
            async with asyncio.timeout(55), zip_state.cache.hold(key):
                await authorize()
                cached = zip_state.cache.get(key)
                if cached is not None:
                    return cached
                try:
                    async with asyncio.timeout(10):
                        await zip_state.slots.acquire()
                        acquired = True
                        memory = await helpers.acquire(LISTING_BYTES)
                except TimeoutError as exc:
                    raise _busy() from exc
                await authorize()
                try:
                    result = await parse_archive(data, fetch, entry)
                except HTTPException:
                    await authorize()
                    raise
                except Exception as exc:
                    problem = _http_error(exc, auth)
                    if problem is None:
                        raise
                    await authorize()
                    raise problem from exc
                await authorize()
                return zip_state.cache.put(key, result)
        except TimeoutError as exc:
            raise _busy() from exc
        finally:
            if memory:
                helpers.release(memory)
            if acquired:
                zip_state.slots.release()
            zip_state.pending_requests -= 1

    @router.get("/api/v1/books")
    async def zip_preview(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
    ) -> Response:
        path, data = await service.open_file(request, path, auth)
        if auth is None:
            service.record_opened(context.store(request), data["id"])
        authorize = service.file_access_check(
            request, path, auth, data, changed_detail=_CHANGED
        )
        request.scope[FILE_DELIVERY_CHECK] = authorize
        content, etag = await read_directory(request, data, auth, None, authorize)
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

    @router.get("/api/v1/archive-entry")
    async def archive_entry(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        entry: Annotated[str, Query(min_length=1, max_length=1024)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
        preview: bool = False,
    ) -> Response:
        """Send one file out of an archive, always as a download.

        Whoever made the archive chose its content, so nothing but a plain picture
        gets a type that a browser would act on.
        """
        from tgdrive.media.file_range import stream_range

        path, data = await service.open_file(request, path, auth)
        if not preview:
            request.app.state.traffic.classify(request.scope, "download_requests")
        authorize = service.file_access_check(
            request, path, auth, data, changed_detail=_CHANGED
        )
        request.scope[FILE_DELIVERY_CHECK] = authorize
        content, _ = await read_directory(request, data, auth, entry, authorize)
        try:
            found = ArchiveEntry.from_worker(
                json.loads(content), archive_size=data["size"]
            )
            runtime = context.runtime(request)
            stored = (
                stream_range(
                    runtime.pool,
                    settings.storage_channel,
                    data,
                    found.start,
                    found.stored_size,
                    authorize,
                    transfer="preview" if preview else "download",
                    cache=getattr(runtime, "media_cache", None),
                )
                if found.stored_size
                else _nothing()
            )
            guessed = mimetypes.guess_type(found.name)[0]
            mime_type = (
                guessed
                if guessed in SAFE_INLINE_IMAGE_TYPES
                else "application/octet-stream"
            )
            return await _prime_response(
                read_entry(found, stored),
                release=_release_nothing,
                status=200,
                mime_type=mime_type,
                headers={
                    "Accept-Ranges": "none",
                    "Content-Length": str(found.size),
                    "Content-Encoding": "identity",
                    "Content-Disposition": _content_disposition(
                        found.name, mime_type, download=True
                    ),
                    "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer",
                    "Content-Security-Policy": "sandbox; default-src 'none'",
                    "Cache-Control": "private, no-store, no-transform",
                },
                authorize=authorize,
            )
        except Exception as exc:
            problem = _http_error(exc, auth)
            if problem is None:
                raise
            await authorize()
            raise problem from exc

    return router

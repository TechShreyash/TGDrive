"""Safe, range-aware streaming from Telegram's supported client API."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import mimetypes
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, aclosing
from typing import Any
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from tgdrive.core.concurrency import finish_owned
from tgdrive.core.security import safe_name
from tgdrive.media.logical_media import PartLease, part_ranges, read_logical_range
from tgdrive.media.media_metadata import get_message
from tgdrive.media.media_scheduler import (
    MediaPriority,
    MediaTransfer,
    effective_priority,
    media_fair_scope,
    media_priority,
)
from tgdrive.media.port import (
    PDF_PREVIEW_BYTES,
    MediaQueueFull,
    TelegramFileNotFound,
    TelegramMediaPort,
    TelegramVariantNotFound,
    block_identity_for,
    classify_media_error,
    extract_media,
    is_retryable_media_error,
)
from tgdrive.media.ranges import (
    RangeNotSatisfiable,
    parse_byte_range,
    plan_telegram_chunks,
)
from tgdrive.storage.file_parts import validate_parts

logger = logging.getLogger(__name__)

SAFE_INLINE_IMAGE_TYPES = {
    "image/avif",
    "image/gif",
    "image/jpeg",
    "image/png",
    "image/webp",
}


def queue_full_response(error: MediaQueueFull) -> JSONResponse:
    """Shared retryable 503 payload for origin queue overload."""
    return JSONResponse(
        {
            "detail": MediaQueueFull.detail,
            "code": MediaQueueFull.code,
            "retry_after": error.retry_after,
        },
        status_code=503,
        headers={
            "Retry-After": str(error.retry_after),
            "Cache-Control": "no-store",
        },
    )


def _record_request_error(status, error):
    if status is None:
        return
    status.update(phase="error", code=None, retry_at=None)
    if isinstance(error, asyncio.CancelledError):
        status["phase"] = None
    elif isinstance(error, MediaQueueFull):
        status.update(
            phase="retry_wait",
            code=error.code,
            retry_at=time.monotonic() + error.retry_after,
        )
    elif isinstance(error, TelegramFileNotFound):
        status["code"] = error.code


class _LeasedStreamingResponse(StreamingResponse):
    def __init__(
        self,
        *args: Any,
        release: Callable[[], Awaitable[None]],
        authorize=None,
        request_status=None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._release = release
        self._authorize = authorize
        self._request_status = request_status

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        viewer = media_fair_scope.get()
        try:
            if self._authorize is not None:
                await self._authorize()
            async with asyncio.timeout(None) as sending:
                if viewer is not None:
                    viewer.end_response = lambda: sending.reschedule(0)
                try:
                    await super().__call__(scope, receive, send)
                finally:
                    if viewer is not None:
                        viewer.end_response = None
                    if sending.expired():
                        logger.info("Ended a stopped file response to free memory")
        except BaseException as error:
            _record_request_error(self._request_status, error)
            raise
        finally:
            # ASGI send can fail while the body is suspended at a yield.
            # Explicitly close it so bounded prefetch work is not left to GC.
            try:
                close = getattr(self.body_iterator, "aclose", None)
                if close is not None:
                    await close()
            finally:
                try:
                    await self._release()
                finally:
                    if (
                        self._request_status is not None
                        and self._request_status["phase"] == "receiving"
                    ):
                        self._request_status["phase"] = None


class _PrimedBody:
    """Own a started iterator even if ASGI fails before its first body send."""

    def __init__(self, iterator, first, authorize=None):
        self.iterator, self.first, self.authorize = iterator, first, authorize

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            if self.first is not None:
                if self.authorize is not None:
                    await self.authorize()
                first, self.first = self.first, None
                return first
            return await anext(self.iterator)
        except BaseException:
            await self.aclose()
            raise

    async def aclose(self):
        self.first = None
        await self.iterator.aclose()


class _ActivityBody:
    """Track one HTTP consumer across a logical multipart response."""

    def __init__(self, iterator, activity):
        self.iterator, self.activity = iterator, activity
        self.observation = None
        self.started = self.closed = self.completed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.started:
            self.started = True
            if self.activity is not None:
                manager, identity, viewer = self.activity
                self.observation = manager.begin(identity, viewer)
        try:
            return await anext(self.iterator)
        except StopAsyncIteration:
            self.completed = True
            await self.aclose()
            raise
        except BaseException:
            await self.aclose()
            raise

    def delivered(self, **values):
        if self.activity is not None and self.observation is not None:
            manager, _identity, viewer = self.activity
            manager.delivered(**values, request_id=viewer, observation=self.observation)

    async def aclose(self):
        try:
            await self.iterator.aclose()
        finally:
            if self.started and not self.closed:
                self.closed = True
                if self.activity is not None and self.observation is not None:
                    manager, identity, viewer = self.activity
                    manager.finished(
                        identity,
                        viewer,
                        completed=self.completed,
                        observation=self.observation,
                    )


def _media_etag(identity):
    return '"tg-' + hashlib.sha256(repr(identity).encode()).hexdigest() + '"'


def media_etag(
    channel_id, message_id, total, parts=None, quality=None, document_identity=None
):
    quality = quality if quality not in (None, "") else "original"
    if parts is not None:
        manifest = tuple(
            (
                p["index"],
                p["offset"],
                p["size"],
                p["message_id"],
                p["sha256"],
                p.get("document_id"),
            )
            for p in parts
        )
        return _media_etag((channel_id, message_id, total, quality, manifest))
    tag = _media_etag((channel_id, message_id, total, quality, document_identity))
    # A catalog-only HEAD cannot prove the immutable Telegram document identity.
    return tag if document_identity is not None else "W/" + tag


def _request_range(request, etag):
    value = request.headers.get("if-range")
    # A weak tag or an unverifiable date cannot prove byte identity.
    if value is not None and (value.strip().startswith("W/") or value.strip() != etag):
        return None
    return request.headers.get("range")


def _not_modified(request, etag):
    value = request.headers.get("if-none-match")
    return value is not None and any(
        tag.strip() == "*" or tag.strip().removeprefix("W/") == etag.removeprefix("W/")
        for tag in value.split(",")
    )


def _response_transfer(file_name, mime_type, *, download, preview) -> MediaTransfer:
    # The player also handles these containers on systems whose MIME database
    # classifies them as text, a model, or an unknown binary attachment.
    player_container = preview and file_name.lower().endswith(
        (".ts", ".mts", ".m2ts", ".vob", ".weba", ".asf")
    )
    if not download and (
        mime_type.startswith(("audio/", "video/")) or player_container
    ):
        return "playback"
    if not download and (
        preview or effective_priority(media_priority.get()) == "playback"
    ):
        return "preview"
    return "download"


def _is_playback_request(request, mime_type, *, download=False, preview=False):
    """Only explicit player requests may warm beyond their HTTP byte range."""
    return (
        not download
        and mime_type.startswith(("audio/", "video/"))
        and (preview or request.headers.get("sec-fetch-dest") in {"audio", "video"})
    )


def _media_byte_rate(message, size):
    """Use media duration for average bitrate instead of network burst speed."""
    native = getattr(message, "native", message)
    document = getattr(native, "document", None)
    for attribute in getattr(document, "attributes", ()):
        duration = getattr(attribute, "duration", None)
        if (
            (type(duration) is int or type(duration) is float)
            and math.isfinite(duration)
            and duration > 0
        ):
            rate = size / duration
            return rate if math.isfinite(rate) and rate > 0 else None
    return None


def _observe_media_request(
    pool,
    *,
    channel_id,
    message_id,
    size,
    name,
    request,
    start,
    end,
    parts=None,
    authorize=None,
    request_id=None,
    allow_preload=True,
    media_rate=None,
    cache=None,
    preloads=None,
):
    manager = preloads
    if manager is not None:
        if not allow_preload:
            # Downloads and unclassified clients retain their requested blocks.
            # Only identified playback may schedule work outside its HTTP range.
            manager.register_file(
                channel_id=channel_id,
                message_id=message_id,
                size=size,
                name=name,
                parts=parts,
            )
            return None
        viewer = request_id or secrets.token_urlsafe(12)
        identity = manager.observe(
            channel_id=channel_id,
            message_id=message_id,
            size=size,
            name=name,
            parts=parts,
            start=start,
            end=end,
            method=request.method,
            authorize=authorize,
            request_id=viewer,
            media_rate=media_rate,
        )
        return (manager, identity, viewer) if request.method == "GET" else None
    elif cache is not None or callable(getattr(pool, "download_capacity", None)):
        from tgdrive.media.media_reader import media_cache_for

        active_cache = cache if cache is not None else media_cache_for(pool)
        active_cache.register_file(
            channel_id=channel_id,
            message_id=message_id,
            size=size,
            name=name,
            parts=parts,
            purpose="original",
        )


async def _prime_response(
    iterator,
    *,
    release,
    status,
    mime_type,
    headers,
    authorize=None,
    request_status=None,
):
    try:
        try:
            first = await anext(iterator)
        except StopAsyncIteration:
            first = None
    except BaseException as error:
        _record_request_error(request_status, error)
        try:
            await iterator.aclose()
        finally:
            await release()
        if isinstance(error, MediaQueueFull):
            return queue_full_response(error)
        raise
    if request_status is not None:
        request_status.update(phase="receiving", started=True)
    return _LeasedStreamingResponse(
        _PrimedBody(iterator, first, authorize),
        release=release,
        authorize=authorize,
        request_status=request_status,
        status_code=status,
        media_type=mime_type,
        headers=headers,
    )


def _content_disposition(
    file_name: str, mime_type: str, *, download: bool = False, preview: bool = False
) -> str:
    normalized = safe_name(file_name)
    disposition = (
        "inline"
        if not download
        and (
            mime_type.startswith(("audio/", "video/"))
            or mime_type in SAFE_INLINE_IMAGE_TYPES
            or (preview and mime_type == "application/pdf")
        )
        else "attachment"
    )
    encoded = quote(normalized, safe="")
    ascii_fallback = normalized.encode("ascii", "replace").decode().replace('"', "'")
    return f"{disposition}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"


def _media_cache_control(mime_type: str, *, download: bool, preview: bool) -> str:
    """Only a previewed photo may stay in the browser, which still asks each time."""
    keep = preview and not download and mime_type in SAFE_INLINE_IMAGE_TYPES
    return f"private, {'no-cache' if keep else 'no-store'}, no-transform"


def _build_media_headers(
    file_name: str,
    mime_type: str,
    byte_range,
    etag: str,
    *,
    download: bool = False,
    preview: bool = False,
) -> dict[str, str]:
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(byte_range.length),
        "Content-Encoding": "identity",
        "Content-Disposition": _content_disposition(
            file_name, mime_type, download=download, preview=preview
        ),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "sandbox; default-src 'none'",
        "Cache-Control": _media_cache_control(
            mime_type, download=download, preview=preview
        ),
        "ETag": etag,
    }
    if (
        mime_type.startswith(("audio/", "video/"))
        or mime_type in SAFE_INLINE_IMAGE_TYPES
    ) and not download:
        # Passive media may also be opened directly in the browser's native
        # media document. A default-src none sandbox prevents that document
        # from loading its own source in Chromium.
        headers["Content-Security-Policy"] = (
            "default-src 'none'; media-src 'self' blob:; img-src 'self' data:; "
            "style-src 'unsafe-inline'; frame-ancestors 'self'"
        )
    elif preview and mime_type == "application/pdf" and not download:
        headers["X-Frame-Options"] = "SAMEORIGIN"
        headers["Content-Security-Policy"] = (
            "sandbox; default-src 'none'; frame-ancestors 'self'"
        )
    if byte_range.content_range is not None:
        headers["Content-Range"] = byte_range.content_range
    return headers


def _check_media_preconditions(
    request: Request, etag: str, total: int, cache_control: str
):
    """Evaluate If-None-Match (304) and Range / If-Range (416) before reading."""
    if _not_modified(request, etag):
        return None, Response(
            status_code=304,
            headers={"ETag": etag, "Cache-Control": cache_control},
        )
    try:
        return parse_byte_range(_request_range(request, etag), total), None
    except RangeNotSatisfiable as exc:
        return None, Response(
            status_code=416,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": exc.content_range,
            },
        )


async def _finalize_media_response(
    *,
    pool: Any,
    channel_id: int,
    message_id: int,
    file_name: str,
    total: int,
    mime_type: str,
    byte_range: Any,
    etag: str,
    request: Request,
    download: bool,
    preview: bool,
    parts: list[dict[str, Any]] | None,
    allow_preload: bool,
    media_rate: float | None,
    authorize: Any,
    request_id: str | None,
    request_status: Any,
    cache: Any,
    preloads: Any,
    release: Callable[[], Awaitable[None]],
    release_before_stream: bool,
    make_body: Callable[[Any, Any], AsyncIterator[bytes]],
) -> Response:
    activity = _observe_media_request(
        pool,
        channel_id=channel_id,
        message_id=message_id,
        size=total,
        name=file_name,
        parts=parts,
        request=request,
        start=byte_range.start,
        end=byte_range.end + 1,
        allow_preload=allow_preload,
        media_rate=media_rate,
        authorize=authorize,
        request_id=request_id,
        cache=cache,
        preloads=preloads,
    )
    if release_before_stream:
        await release()
    headers = _build_media_headers(
        file_name,
        mime_type,
        byte_range,
        etag,
        download=download,
        preview=preview,
    )
    status = 206 if byte_range.is_partial else 200
    if request.method == "HEAD":
        try:
            if authorize is not None:
                await authorize()
        finally:
            await release()
        return Response(status_code=status, media_type=mime_type, headers=headers)

    tracked_holder: list[_ActivityBody] = []

    def report_delivered(offset: int, length: int) -> None:
        if activity is not None and tracked_holder:
            tracked_holder[0].delivered(
                channel_id=channel_id,
                message_id=message_id,
                offset=offset,
                length=length,
            )

    tracked_body = _ActivityBody(make_body(activity, report_delivered), activity)
    tracked_holder.append(tracked_body)
    return await _prime_response(
        tracked_body,
        release=release,
        status=status,
        mime_type=mime_type,
        headers=headers,
        authorize=authorize,
        request_status=request_status,
    )


async def stream_multipart_file(
    *,
    pool: Any,
    channel_id: int,
    message_id: int,
    file_name: str,
    expected_size: int,
    parts: list[dict[str, Any]],
    request: Request,
    download: bool = False,
    preview: bool = False,
    quality: str | None = None,
    authorize=None,
    request_id: str | None = None,
    request_status=None,
    cache: Any = None,
    preloads: Any = None,
) -> Response:
    if authorize is not None:
        await authorize()
    manifest = validate_parts(parts, size=expected_size, message_id=message_id)
    if quality not in (None, "", "original") and not download:
        raise TelegramVariantNotFound("Separate file parts have no alternate rendition")
    etag = media_etag(channel_id, message_id, expected_size, parts=manifest)
    # The tag depends only on the catalog manifest: answer revalidation before
    # range parsing or a Telegram lease.
    mime_type = mimetypes.guess_type(file_name)[0] or "application/octet-stream"
    selected, early = _check_media_preconditions(
        request,
        etag,
        expected_size,
        _media_cache_control(mime_type, download=download, preview=preview),
    )
    if early is not None:
        return early
    assert selected is not None
    if (
        preview
        and not download
        and mime_type == "application/pdf"
        and expected_size > PDF_PREVIEW_BYTES
    ):
        return Response(status_code=413, content="PDF preview limit is 256 MiB")
    transfer = (
        _response_transfer(file_name, mime_type, download=download, preview=preview)
        if request.method == "GET"
        else None
    )
    spans = part_ranges(manifest, selected)
    first = await PartLease(
        pool,
        channel_id,
        spans[0][0],
        authorize=authorize,
        request_id=request_id,
        transfer=transfer,
        cache=cache,
    ).open()

    def make_body(_activity: Any, report_delivered: Callable[[int, int], None]):
        async def body() -> AsyncIterator[bytes]:
            emitted = 0
            async with aclosing(
                read_logical_range(
                    pool,
                    channel_id,
                    spans,
                    authorize=authorize,
                    request_id=request_id,
                    transfer=transfer,
                    first=first,
                    cache=cache,
                )
            ) as stream:
                async for chunk in stream:
                    yield chunk
                    report_delivered(selected.start + emitted, len(chunk))
                    emitted += len(chunk)

        return body()

    return await _finalize_media_response(
        pool=pool,
        channel_id=channel_id,
        message_id=message_id,
        file_name=file_name,
        total=expected_size,
        mime_type=mime_type,
        byte_range=selected,
        etag=etag,
        request=request,
        download=download,
        preview=preview,
        parts=manifest,
        allow_preload=_is_playback_request(
            request, mime_type, download=download, preview=preview
        ),
        media_rate=None,
        authorize=authorize,
        request_id=request_id,
        request_status=request_status,
        cache=cache,
        preloads=preloads,
        release=first.close,
        release_before_stream=False,
        make_body=make_body,
    )


async def stream_telegram_file(
    *,
    pool: TelegramMediaPort,
    channel_id: int,
    message_id: int,
    file_name: str,
    expected_size: int,
    request: Request,
    download: bool = False,
    preview: bool = False,
    quality: str | None = None,
    parts: list[dict[str, Any]] | None = None,
    authorize=None,
    request_id: str | None = None,
    request_status=None,
    cache: Any = None,
    preloads: Any = None,
) -> Response:
    """Stream with an optional Premium user and a balanced client lease."""
    if parts is not None:
        return await stream_multipart_file(
            pool=pool,
            channel_id=channel_id,
            message_id=message_id,
            file_name=file_name,
            expected_size=expected_size,
            parts=parts,
            request=request,
            download=download,
            preview=preview,
            quality=quality,
            authorize=authorize,
            request_id=request_id,
            request_status=request_status,
            cache=cache,
            preloads=preloads,
        )

    if authorize is not None:
        await authorize()

    mime_type = mimetypes.guess_type(file_name)[0] or "application/octet-stream"
    transfer = _response_transfer(
        file_name, mime_type, download=download, preview=preview
    )
    priority: MediaPriority = (
        "playback" if transfer in {"preview", "playback"} else "demand"
    )
    lease: AbstractAsyncContextManager[Any] = pool.lease(
        prefer_premium=True, respect_cooldown=True, priority=priority
    )
    client = await lease.__aenter__()
    release_task: asyncio.Task[Any] | None = None

    async def release() -> None:
        nonlocal release_task
        if release_task is None:
            release_task = asyncio.create_task(lease.__aexit__(None, None, None))
        _result, interrupted = await finish_owned(release_task)
        if interrupted:
            raise asyncio.CancelledError

    try:

        async def fetch_media() -> tuple[Any, Any]:
            message = await get_message(
                client,
                channel_id,
                message_id,
                playback=request.method == "GET" and transfer == "playback",
            )
            media = extract_media(message)
            if message is None or getattr(message, "empty", False) or media is None:
                raise TelegramFileNotFound(
                    f"Telegram message {message_id} has no media"
                )
            actual_size = getattr(media, "file_size", None)
            if type(actual_size) is int and actual_size != expected_size:
                raise TelegramFileNotFound(
                    "Stored Telegram media size differs from the catalog"
                )
            return message, media

        message = media = None
        for attempt in range(3):
            try:
                message, media = await fetch_media()
                break
            except Exception as error:
                if not is_retryable_media_error(pool, error):
                    raise
                problem = await pool.report_failure(client, error)
                info = classify_media_error(pool, error)
                if info is not None and info.kind == "flood_wait":
                    await pool.defer_client(
                        getattr(client, "name", ""), time.time() + max(1, info.seconds)
                    )
                elif isinstance(error, TimeoutError):
                    await pool.defer_client(
                        getattr(client, "name", ""), time.time() + 2
                    )
                elif problem is None and pool.kind_of(client) != "user":
                    raise
                if attempt == 2:
                    if problem is not None:
                        raise problem from None
                    raise
                # Switch before headers, preserving optional-user fallback.
                await release()
                lease = pool.lease(respect_cooldown=True, priority=priority)
                client = await lease.__aenter__()
                release_task = None

        if quality not in (None, "", "original") and not download:
            select = getattr(client, "select_media_variant", None)
            # Alternate sizes are available for Telegram photos. Document
            # playback always uses the stored original, including legacy videos.
            if getattr(message, "photo", None) is None or not callable(select):
                raise TelegramVariantNotFound("This media quality is unavailable")
            try:
                message = select(message, quality)
            except (ValueError, KeyError) as exc:
                raise TelegramVariantNotFound(
                    "This media quality is unavailable"
                ) from exc
            media = extract_media(message)
            if media is None:
                raise TelegramVariantNotFound("This media quality is unavailable")
        telegram_size = getattr(media, "file_size", None)
        total = telegram_size if isinstance(telegram_size, int) else expected_size
        if total < 0:
            raise TelegramFileNotFound("Telegram media has an invalid size")

        immutable = block_identity_for(pool, message, 0)
        selected_quality = quality if not download else "original"
        etag = media_etag(
            channel_id,
            message_id,
            total,
            quality=selected_quality,
            document_identity=immutable[0][2:-1] if immutable else None,
        )
        byte_range, early = _check_media_preconditions(
            request,
            etag,
            total,
            _media_cache_control(mime_type, download=download, preview=preview),
        )
        if early is not None:
            if early.status_code == 304 and authorize is not None:
                await authorize()
            await release()
            return early
        assert byte_range is not None

        plan = plan_telegram_chunks(byte_range)
        selected_mime = getattr(media, "mime_type", None)
        if (
            quality not in (None, "", "original")
            and not download
            and isinstance(selected_mime, str)
            and re.fullmatch(r"(video|audio|image)/[a-zA-Z0-9.+-]+", selected_mime)
        ):
            mime_type = selected_mime
            transfer = _response_transfer(
                file_name, mime_type, download=download, preview=preview
            )
        if (
            preview
            and not download
            and mime_type == "application/pdf"
            and total > PDF_PREVIEW_BYTES
        ):
            await release()
            return Response(status_code=413, content="PDF preview limit is 256 MiB")

        def make_body(_activity: Any, report_delivered: Callable[[int, int], None]):
            async def body() -> AsyncIterator[bytes]:
                emitted = 0
                from tgdrive.media.media_reader import stream_pooled_media

                stream = stream_pooled_media(
                    pool,
                    client,
                    message,
                    channel=channel_id,
                    limit=plan.part_count,
                    offset=plan.offset // plan.chunk_size,
                    transfer=transfer,
                    authorize=authorize,
                    request_id=request_id,
                    cache=cache,
                )
                try:
                    for planned in plan.iter_chunks():
                        chunk = await anext(stream, None)
                        if chunk is None:
                            break
                        selected = chunk[planned.cut_start : planned.cut_end]
                        emitted += len(selected)
                        if selected:
                            yield selected
                            report_delivered(
                                byte_range.start + emitted - len(selected),
                                len(selected),
                            )
                    if emitted != plan.requested_length:
                        raise OSError(
                            "Telegram stream ended early "
                            f"({emitted}/{plan.requested_length} bytes)"
                        )
                except Exception as error:
                    status_code = getattr(error, "status_code", None)
                    if isinstance(error, PermissionError):
                        logger.debug("File delivery ended: access was withdrawn")
                    elif isinstance(status_code, int):
                        logger.debug(
                            "File delivery ended with HTTP status %d", status_code
                        )
                    else:
                        logger.exception("Telegram response stream failed")
                    raise
                finally:
                    try:
                        await stream.aclose()
                    finally:
                        await release()

            return body()

        return await _finalize_media_response(
            pool=pool,
            channel_id=channel_id,
            message_id=message_id,
            file_name=file_name,
            total=total,
            mime_type=mime_type,
            byte_range=byte_range,
            etag=etag,
            request=request,
            download=download,
            preview=preview,
            parts=None,
            allow_preload=_is_playback_request(
                request, mime_type, download=download, preview=preview
            )
            and quality in (None, "", "original"),
            media_rate=_media_byte_rate(message, total),
            authorize=authorize,
            request_id=request_id,
            request_status=request_status,
            cache=cache,
            preloads=preloads,
            release=release,
            # Pooled reads own their origin leases. A long warm response must not
            # retain the account used for its short, fresh metadata validation.
            release_before_stream=immutable is not None,
            make_body=make_body,
        )
    except BaseException:
        await release()
        raise

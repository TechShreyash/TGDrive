"""Compress interface files and JSON answers, never the bytes of stored files."""

from __future__ import annotations

import asyncio
import gzip
from compression import zstd
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import FileResponse, Response
from starlette.staticfiles import NotModifiedResponse, StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tgdrive.core.concurrency import SingleFlight

# Smaller bodies fit in one network packet anyway.
MIN_BYTES = 1024
# Larger bodies are compressed in a worker, so streams keep moving meanwhile.
INLINE_BYTES = 64 * 1024
ASSET_CACHE = "public, max-age=31536000, immutable"
# Fonts keep their name when they change; PDF.js files are in a version folder.
MONTH_CACHE = "public, max-age=2592000"
_MONTH_PATHS = ("fonts/", "pdfjs/")
_TEXT_TYPES = ("text/", "application/javascript", "application/json")
_OTHER_TYPES = {"image/svg+xml", "application/wasm", "application/xml"}
# This route answers with content read from a stored file.
_STORED_CONTENT = "/api/v1/books"


def accepted_encoding(header: str) -> str | None:
    """The best encoding both sides know, following RFC 9110 weights."""
    weights: dict[str, float] = {}
    for part in header.lower().split(","):
        name, _, options = part.partition(";")
        weight = 1.0
        key, _, value = options.partition("=")
        if key.strip() == "q":
            try:
                weight = float(value)
            except ValueError:
                weight = 0.0
        weights[name.strip()] = weight
    # Old clients that send "*" may not know zstd. It wins a tie otherwise,
    # because it is both smaller and faster.
    gzip_weight = weights.get("gzip", weights.get("*", 0.0))
    zstd_weight = weights.get("zstd", 0.0)
    if zstd_weight > 0 and zstd_weight >= gzip_weight:
        return "zstd"
    return "gzip" if gzip_weight > 0 else None


def compress(data: bytes, encoding: str, *, once: bool) -> bytes:
    """``once`` spends more time on files that are compressed only one time."""
    if encoding == "zstd":
        return zstd.compress(data, 12 if once else 3)
    return gzip.compress(data, 6 if once else 4, mtime=0)


def _compressible(content_type: str) -> bool:
    kind = content_type.partition(";")[0].strip().lower()
    return kind.startswith(_TEXT_TYPES) or kind in _OTHER_TYPES


class CompressedStaticFiles(StaticFiles):
    """Static files with a cache policy, compressed once and kept in memory."""

    def __init__(self, *, cache_control: str | None = None, **options: Any) -> None:
        super().__init__(**options)
        self._cache_control = cache_control
        # The interface has a fixed set of files, a few MiB when compressed.
        self._ready: dict[tuple[str, str, str], bytes] = {}
        self._compressing: SingleFlight[tuple[str, str, str], bytes] = SingleFlight()

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        cache_control = (
            MONTH_CACHE if path.startswith(_MONTH_PATHS) else self._cache_control
        )
        if cache_control is not None:
            response.headers["Cache-Control"] = cache_control
        if isinstance(response, NotModifiedResponse):
            response.headers.add_vary_header("Accept-Encoding")
            return response
        headers = response.headers
        if (
            not isinstance(response, FileResponse)
            or not _compressible(headers.get("content-type", ""))
            or int(headers["content-length"]) < MIN_BYTES
        ):
            return response
        headers.add_vary_header("Accept-Encoding")
        request = Headers(scope=scope)
        encoding = accepted_encoding(request.get("accept-encoding", ""))
        if encoding is None or "range" in request:
            return response
        key = (str(response.path), headers["etag"], encoding)
        content = self._ready.get(key)
        if content is None:
            content = await self._compressing.run(key, lambda: self._load(key))
        etag = f'{headers["etag"][:-1]}-{encoding}"'
        variant = Response(
            content,
            headers={
                name: value
                for name, value in headers.items()
                if name not in {"content-length", "etag", "accept-ranges"}
            }
            | {"etag": etag, "content-encoding": encoding},
        )
        if "if-none-match" in request and self.is_not_modified(
            variant.headers, request
        ):
            return NotModifiedResponse(variant.headers)
        return variant

    async def _load(self, key: tuple[str, str, str]) -> bytes:
        path, _, encoding = key

        def load() -> bytes:
            with open(path, "rb") as source:
                return compress(source.read(), encoding, once=True)

        content = self._ready[key] = await asyncio.to_thread(load)
        return content


class JsonCompressionMiddleware:
    """Compress complete JSON answers of the API.

    Streams, ranges, other content types and answers that already have an
    encoding pass through unchanged.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or scope.get("method") == "HEAD"
            or not path.startswith("/api/")
            or path == _STORED_CONTENT
        ):
            await self.app(scope, receive, send)
            return
        request = Headers(scope=scope)
        encoding = accepted_encoding(request.get("accept-encoding", ""))
        if encoding is None or "range" in request:
            await self.app(scope, receive, send)
            return
        held: Message | None = None

        async def compressed_send(message: Message) -> None:
            nonlocal held
            if message["type"] == "http.response.start":
                if self._wanted(message):
                    held = message
                else:
                    await send(message)
                return
            start, held = held, None
            if start is None:
                await send(message)
                return
            body = message.get("body", b"")
            if (
                message["type"] == "http.response.body"
                and not message.get("more_body", False)
                and len(body) >= MIN_BYTES
            ):
                body = (
                    compress(body, encoding, once=False)
                    if len(body) <= INLINE_BYTES
                    else await asyncio.to_thread(compress, body, encoding, once=False)
                )
                headers = MutableHeaders(scope=start)
                headers["Content-Length"] = str(len(body))
                headers["Content-Encoding"] = encoding
                headers.add_vary_header("Accept-Encoding")
                message = {**message, "body": body}
            await send(start)
            await send(message)

        await self.app(scope, receive, compressed_send)

    @staticmethod
    def _wanted(start: Message) -> bool:
        headers = Headers(raw=start.get("headers", []))
        return (
            headers.get("content-type", "").startswith("application/json")
            and start["status"] not in {204, 206, 304}
            and "content-encoding" not in headers
            and "content-range" not in headers
            and "no-transform" not in headers.get("cache-control", "")
        )

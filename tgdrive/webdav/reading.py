"""PROPFIND, GET and HEAD."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, BinaryIO

from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response, StreamingResponse

from tgdrive.core.config import Settings
from tgdrive.media.port import TelegramFileNotFound
from tgdrive.media.ranges import ByteRange, RangeNotSatisfiable, parse_byte_range
from tgdrive.observability.traffic import TrafficCounters
from tgdrive.storage.store import ROOT_ID
from tgdrive.web.file_bandwidth import FILE_DELIVERY_CHECK
from tgdrive.web.file_delivery import FileDeliveryService
from tgdrive.webdav.call import Call, Refused, request_body
from tgdrive.webdav.locks import LockTable
from tgdrive.webdav.paths import href
from tgdrive.webdav.view import DriveView, PendingEntry
from tgdrive.webdav.xml import (
    CONTENT_TYPE,
    HEADER,
    MULTISTATUS_END,
    MULTISTATUS_START,
    QUOTA_AVAILABLE,
    QUOTA_USED,
    Entry,
    Name,
    PropertyRequest,
    describe,
    read_propfind,
)

_READ_BYTES = 1024 * 1024
# Telegram has no limit, so there is always this much space. rclone uses the same
# number for such storage. Without one, Windows shows the size of its own disk C: and
# refuses a copy that is larger than what is free there.
_FREE_SPACE = 2**50
_BROWSER_TEXT = (
    "This address is for WebDAV programs such as rclone or your file manager.\n"
    "Open the TGDrive website to use the drive in a browser.\n"
)


async def _quota(
    view: DriveView, wanted: PropertyRequest, *, scoped: bool = False
) -> dict[Name, str]:
    """The size of the drive, from the totals that every change keeps up to date."""
    requested = set(wanted.names or ())
    if not {QUOTA_USED, QUOTA_AVAILABLE} & requested:
        return {}
    if scoped:
        return (
            {QUOTA_AVAILABLE: str(_FREE_SPACE)} if QUOTA_AVAILABLE in requested else {}
        )
    totals = await asyncio.to_thread(view.store.statistics)
    return {
        QUOTA_USED: str(totals["total_bytes"]),
        QUOTA_AVAILABLE: str(_FREE_SPACE),
    }


async def propfind(call: Call, view: DriveView, table: LockTable) -> Response:
    depth = call.request.headers.get("depth", "infinity").strip().lower()
    if depth not in {"0", "1"}:
        # A whole drive in one answer could have a million items.
        raise Refused(
            403,
            "List one folder at a time (Depth: 0 or 1).",
            condition="propfind-finite-depth",
        )
    wanted = read_propfind(await request_body(call.request))
    place = await view.find(call.names, root_id=call.root_id)
    entry = place.entry
    if entry is None:
        raise Refused(404, "There is nothing with this name.")

    def locks(names: list[str]) -> str | None:
        return (
            None
            if call.password.read_only
            else table.describe(call.canonical_names(names), prefix=call.root_prefix)
        )

    address = href(call.names, folder=entry.folder)
    quota = (
        await _quota(view, wanted, scoped=call.root_id != ROOT_ID)
        if entry.folder
        else {}
    )
    item = describe(entry, address, wanted, locks=locks(call.names), more=quota)
    start = HEADER + MULTISTATUS_START + item
    if depth == "0" or not entry.folder:
        return Response(start + MULTISTATUS_END, 207, media_type=CONTENT_TYPE)
    pages = view.listing(entry, call.names, wanted, locks=locks)
    # The first page before the headers, so that a failure still has its status.
    first = await anext(pages, b"")

    async def body() -> AsyncIterator[bytes]:
        yield start.encode() + first
        async for page in pages:
            call.check_access()
            yield page
        yield MULTISTATUS_END.encode()

    return StreamingResponse(body(), 207, media_type=CONTENT_TYPE)


def _headers(entry: Entry) -> dict[str, str]:
    return {
        "Accept-Ranges": "bytes",
        "ETag": entry.etag,
        "Last-Modified": entry.last_modified,
        "Cache-Control": "private, no-store, no-transform",
        # A browser must never run a stored page on this website's address.
        "Content-Disposition": "attachment",
        "Content-Encoding": "identity",
    }


def _unchanged(request: Request, entry: Entry) -> bool:
    """Whether the client has this version already.

    A date counts only if it is exactly the same: programs set the dates, so another
    file with an older date can replace this one.
    """
    if (header := request.headers.get("if-none-match")) is not None:
        tags = [tag.strip().removeprefix("W/") for tag in header.split(",")]
        return "*" in tags or entry.etag in tags
    return request.headers.get("if-modified-since") == entry.last_modified


def _selected(request: Request, entry: Entry) -> ByteRange:
    value = request.headers.get("range")
    condition = request.headers.get("if-range")
    if condition is not None and condition.strip() != entry.etag:
        # The client may have part of another version. Its date does not tell, because
        # programs can give two versions the same one.
        value = None
    return parse_byte_range(value, entry.size)


class FileReader:
    def __init__(
        self,
        settings: Settings,
        delivery: FileDeliveryService,
        stream_file: Callable[..., Awaitable[Response]],
        traffic: Callable[[], TrafficCounters],
    ) -> None:
        self.settings = settings
        self.delivery = delivery
        self.stream_file = stream_file
        self.traffic = traffic

    async def read(self, call: Call, view: DriveView) -> Response:
        request = call.request
        entry = (await view.find(call.names, root_id=call.root_id)).entry
        if entry is None:
            raise Refused(404, "There is nothing with this name.")
        if entry.folder:
            return PlainTextResponse(_BROWSER_TEXT)
        headers = _headers(entry)
        if _unchanged(request, entry):
            return Response(status_code=304, headers=headers)
        try:
            selected = _selected(request, entry)
        except RangeNotSatisfiable as error:
            return Response(
                status_code=416,
                headers=headers | {"Content-Range": error.content_range},
            )
        headers["Content-Length"] = str(selected.length)
        if selected.content_range is not None:
            headers["Content-Range"] = selected.content_range
        status = 206 if selected.is_partial else 200
        if request.method == "HEAD" or entry.size == 0:
            return Response(
                status_code=status, headers=headers, media_type=entry.content_type
            )
        self.traffic().classify(request.scope, "download_requests")
        if isinstance(entry, PendingEntry):
            try:
                source = await asyncio.to_thread(entry.path.open, "rb")
            except FileNotFoundError:
                # Telegram has the file since a moment ago.
                entry = (await view.find_in(entry.parent_id or "", entry.name)).entry
                if entry is None or isinstance(entry, PendingEntry):
                    raise Refused(503, "Try again in a moment.") from None
                headers = _headers(entry) | {
                    key: headers[key]
                    for key in ("Content-Length", "Content-Range")
                    if key in headers
                }
            else:
                return StreamingResponse(
                    _staged_bytes(call, source, selected),
                    status,
                    headers=headers,
                    media_type=entry.content_type,
                )
        return await self._stored(call, entry, selected, headers)

    async def _stored(
        self, call: Call, entry: Entry, selected: ByteRange, headers: dict[str, str]
    ) -> Response:
        """Bytes from Telegram, through the same cache and limits as the website."""
        scope = call.request.scope
        path, data = await self.delivery.open_file(call.request, "/" + entry.id, None)
        authorize = self.delivery.file_access_check(
            call.request,
            path,
            None,
            data,
            changed_detail="The stored file changed. Restart the download.",
        )
        scope[FILE_DELIVERY_CHECK] = authorize
        if (viewer := scope.get("tgdrive.media_fair_scope")) is not None:
            viewer.group = f"{call.password.id}/{entry.id}"
        # The conditions of the request are answered already; only the range is left.
        kept = [
            (name, value)
            for name, value in scope["headers"]
            if not name.startswith(b"if-") and name not in {b"range", b"sec-fetch-dest"}
        ]
        if selected.is_partial:
            value = f"bytes={selected.start}-{selected.end}"
            kept.append((b"range", value.encode()))
        runtime = call.runtime
        try:
            response = await self.stream_file(
                pool=runtime.pool,
                channel_id=self.settings.storage_channel,
                message_id=data["message_id"],
                parts=data.get("parts"),
                file_name=data["name"],
                expected_size=data["size"],
                request=Request({**scope, "headers": kept}, call.request.receive),
                download=True,
                preview=False,
                quality=None,
                authorize=authorize,
                request_id=None,
                request_status=None,
                cache=getattr(runtime, "media_cache", None),
                preloads=getattr(runtime, "preloads", None),
            )
        except TelegramFileNotFound:
            raise Refused(404, TelegramFileNotFound.public_detail) from None
        for name in ("ETag", "Last-Modified", "Content-Disposition"):
            response.headers[name] = headers[name]
        return response


async def _staged_bytes(
    call: Call, source: BinaryIO, selected: ByteRange
) -> AsyncIterator[bytes]:
    """The accepted bytes on this server, until Telegram has them.

    The open file stays readable when the upload ends and its name is removed.
    """

    def read(count: int) -> bytes:
        return source.read(count)

    try:
        await asyncio.to_thread(source.seek, selected.start)
        left = selected.length
        while left:
            call.check_access()
            block: Any = await asyncio.to_thread(read, min(left, _READ_BYTES))
            if not block:
                raise OSError("The staged file is shorter than its accepted size")
            left -= len(block)
            yield block
    finally:
        await asyncio.to_thread(source.close)

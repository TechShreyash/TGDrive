"""PUT, MKCOL, DELETE, MOVE, and the answers that Windows and macOS need to write."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from typing import Any
from unicodedata import normalize
from weakref import WeakValueDictionary

from starlette.requests import Request
from starlette.responses import Response

from tgdrive.core.concurrency import (
    ResizableSemaphore,
    finish_owned,
    journalled,
    owned_write,
)
from tgdrive.core.errors import DuplicateNameError, InvalidNameError
from tgdrive.storage.store import ROOT_ID, _name_key, _normalize_name
from tgdrive.telegram.client_pool import current_upload_limit
from tgdrive.transfers.uploads import CHUNK_SIZE, ResumableUploads
from tgdrive.web.file_bandwidth import paced_body
from tgdrive.webdav.call import Call, Refused, request_body
from tgdrive.webdav.paths import destination_names, href
from tgdrive.webdav.pending import StillBusy, upload_details
from tgdrive.webdav.view import (
    CatalogEntry,
    DriveView,
    EmptyEntry,
    PendingEntry,
    Place,
)
from tgdrive.webdav.xml import (
    CONTENT_TYPE,
    Entry,
    lock_answer,
    patched,
    read_elements,
    read_proppatch,
)

logger = logging.getLogger(__name__)

# A client that sends nothing for this long is gone, whatever its connection says.
STALLED_SECONDS = 120.0
# How long a folder may wait for uploads inside it before the client must try again.
FOLDER_WAIT_SECONDS = 20.0
LOCK_SECONDS = 3600


def storable_name(name: str) -> str:
    try:
        return _normalize_name(name)
    except InvalidNameError as error:
        raise Refused(400, f"TGDrive cannot store this name: {error}.") from None


def _folder_path(identity: str) -> str:
    return "/" if identity == ROOT_ID else "/" + identity


def _one_inside_the_other(first: Sequence[str], second: Sequence[str]) -> bool:
    """Whether one address is below the other. Replacing it would lose the item."""
    shorter = min(len(first), len(second))
    return len(first) != len(second) and all(
        normalize("NFC", one) == normalize("NFC", other)
        for one, other in zip(first[:shorter], second[:shorter], strict=True)
    )


def body_size(request: Request) -> int:
    """The announced size of a file. Space is reserved for it before the first byte."""
    headers = request.headers
    # macOS sends the size in a header of its own beside a chunked body.
    value = headers.get("content-length") or headers.get("x-expected-entity-length")
    if value is None:
        if "transfer-encoding" not in headers:
            return 0
        raise Refused(
            411, "Send the file size (Content-Length). Unknown sizes are not accepted."
        )
    if not (value.isascii() and value.isdigit()) or len(value) > 18:
        raise Refused(400, "The file size is not a number.")
    return int(value)


def _check_target(place: Place, *, overwrite_folder: bool = False) -> str:
    """The folder to write into, if the client may use this name there."""
    if place.parent_id is None:
        raise Refused(409, "The folder does not exist. Create it first.")
    if place.other_spelling is not None:
        raise Refused(
            409,
            f"“{place.other_spelling}” is already here. Names that differ only in "
            "capital letters cannot be in one folder.",
        )
    if place.entry is not None and place.entry.folder and not overwrite_folder:
        raise Refused(405, "A folder has this name.")
    return place.parent_id


class DriveWriter:
    def __init__(
        self,
        view: DriveView,
        uploads: ResumableUploads,
        receivers: Callable[[], ResizableSemaphore],
    ) -> None:
        self.view = view
        self.store = view.store
        self.pending = view.pending
        self.empty = view.empty
        self.uploads = uploads
        self.receivers = receivers
        # Two changes of one name take turns; others never wait for each other.
        self._names: WeakValueDictionary[tuple[str, str], asyncio.Lock] = (
            WeakValueDictionary()
        )

    @asynccontextmanager
    async def _hold(self, *names: tuple[str, str]) -> AsyncIterator[None]:
        # Always in the same order, so that two moves cannot wait for each other.
        keys = sorted({(folder, _name_key(name)) for folder, name in names})
        locks = [self._names.setdefault(key, asyncio.Lock()) for key in keys]
        async with AsyncExitStack() as held:
            for lock in locks:
                await held.enter_async_context(lock)
            yield

    # ----------------------------------------------------------------- files

    async def put(self, call: Call) -> Response:
        request = call.request
        if "content-range" in request.headers:
            raise Refused(400, "Send the whole file, not a part of it.")
        if not call.names:
            raise Refused(405, "A folder has this name.")
        name = storable_name(call.names[-1])
        size = body_size(request)
        place = await self.view.find(call.names)
        folder = _check_target(place)
        self._check_conditions(request, place.entry)
        if size == 0:
            if await request_body(request):
                raise Refused(411, "Send the file size (Content-Length).")
            return await self._put_empty(folder, name)
        settings = self.uploads.settings
        limit = await current_upload_limit(
            settings, getattr(call.runtime, "pool", None)
        )
        if size > limit:
            raise Refused(413, f"The file is larger than the limit of {limit} bytes.")
        item = await self.uploads.create_async(
            name, _folder_path(folder), size, webdav=True
        )
        accepted = False

        @journalled
        async def accept() -> tuple[Entry | None, Any]:
            """Even if the client leaves now: it has sent everything."""
            nonlocal accepted
            async with self._hold((folder, name)):
                before = await self.view.find_in(folder, name)
                _check_target(before)
                self._check_conditions(request, before.entry)
                details = upload_details(await self._replaced(folder, name, before))
                record = await self.uploads.complete(item["id"], webdav=details)
                accepted = True
                self.pending.add(record)
                if isinstance(before.entry, (PendingEntry, EmptyEntry)):
                    # If this upload is being stored right now, the new one replaces
                    # it like any other file.
                    with suppress(StillBusy):
                        await self._displace(before.entry)
                return before.entry, record

        try:
            await self._receive(call, item["id"], size)
            replaced, record = await accept()
        except BaseException:
            if not accepted:
                await self._abandon(item["id"])
            raise
        return Response(
            status_code=201 if replaced is None else 204,
            headers={"ETag": f'"{record.id}"'},
        )

    async def _replaced(self, folder: str, name: str, before: Place) -> list[str]:
        """The files that go to Trash when a new upload of this name is stored."""
        entry = before.entry
        if isinstance(entry, CatalogEntry):
            return [entry.id]
        if not isinstance(entry, PendingEntry):
            return []
        # The earlier upload can still end before or after the new one.
        stored = await asyncio.to_thread(self.store.find_named_in, folder, name)
        return [entry.id, *([stored.item["id"]] if stored.item is not None else [])]

    @staticmethod
    def _check_conditions(request: Request, entry: Entry | None) -> None:
        def tags(header: str) -> set[str]:
            values = request.headers.get(header, "").split(",")
            return {value.strip().removeprefix("W/") for value in values} - {""}

        unwanted, wanted = tags("if-none-match"), tags("if-match")
        etag = entry.etag if entry is not None else None
        if (entry is not None and unwanted & {"*", etag}) or (
            wanted and (entry is None or not wanted & {"*", etag})
        ):
            raise Refused(412, "The file has changed.")

    async def _put_empty(
        self, folder: str, name: str, *, replace: bool = True
    ) -> Response:
        async with self._hold((folder, name)):
            before = await self.view.find_in(folder, name)
            _check_target(before)
            if before.entry is not None and (
                isinstance(before.entry, EmptyEntry) or not replace
            ):
                return Response(status_code=204, headers={"ETag": before.entry.etag})
            # A stored file can hide an empty one, which is then used again.
            file = self.empty.named(folder, name) or await self.empty.add(folder, name)
            if before.entry is not None:
                await self._remove(before.entry)
        return Response(
            status_code=201 if before.entry is None else 204,
            headers={"ETag": f'"{file.id}"'},
        )

    async def _receive(self, call: Call, upload_id: str, size: int) -> None:
        """Stage the body in the same checked chunks as a browser upload."""
        bandwidth = getattr(call.runtime, "bandwidth", None)
        budget = bandwidth.download if bandwidth is not None else None

        async def blocks() -> AsyncIterator[bytes]:
            stream = aiter(call.request.stream())
            while True:
                try:
                    async with asyncio.timeout(STALLED_SECONDS):
                        part = await anext(stream, None)
                except TimeoutError:
                    raise Refused(408, "The upload stopped.") from None
                if part is None:
                    return
                async for block in paced_body(part, budget):
                    yield block

        source = blocks()
        rest = bytearray()
        offset = 0
        while offset < size:
            wanted = min(CHUNK_SIZE, size - offset)
            # Memory is limited by the number of chunks received at the same time.
            async with self.receivers():
                while len(rest) < wanted:
                    block = await anext(source, None)
                    if block is None:
                        raise Refused(400, "The upload ended before the whole file.")
                    rest += block
                body, rest = rest, rest[wanted:]
                del body[wanted:]
                call.check_access()
                await self.uploads.append(upload_id, offset, body)
            offset += wanted
        if not rest:
            async for block in source:
                rest += block
                if rest:
                    break
        if rest:
            raise Refused(400, "The upload is longer than its announced size.")

    async def _abandon(self, upload_id: str) -> None:
        """Remove what arrived of an interrupted upload and free its space."""

        async def cancel() -> None:
            try:
                await self.uploads.cancel(upload_id)
            except Exception:
                # The receipt ends on its own later and frees the space then.
                logger.warning("Could not remove an interrupted WebDAV upload yet")

        await finish_owned(asyncio.create_task(cancel()))

    # --------------------------------------------------------------- folders

    async def mkcol(self, call: Call) -> Response:
        if await request_body(call.request):
            raise Refused(415, "Folders are created without a request body.")
        if not call.names:
            raise Refused(405, "This folder already exists.")
        name = storable_name(call.names[-1])
        place = await self.view.find(call.names)
        if place.entry is not None:
            raise Refused(405, "This name is already in use.")
        folder = _check_target(place)
        async with self._hold((folder, name)):
            if (await self.view.find_in(folder, name)).entry is not None:
                raise Refused(405, "This name is already in use.")
            try:
                await owned_write(self.store.create_folder, _folder_path(folder), name)
            except DuplicateNameError:
                raise Refused(405, "This name is already in use.") from None
        return Response(status_code=201)

    async def _uploads_inside(self, folder: str) -> None:
        """Wait until no upload is on its way to this folder or one below it.

        A stored file moves to Trash together with its folder. An upload whose folder
        is gone would be cancelled, and its only copy with it.
        """
        deadline = time.monotonic() + FOLDER_WAIT_SECONDS
        while targets := self.pending.folders():
            paths = await asyncio.to_thread(self.store.resolve_ids, targets)
            if not any(folder in path.split("/") for path in paths.values()):
                return
            if time.monotonic() >= deadline:
                raise StillBusy
            await asyncio.sleep(0.2)

    # ---------------------------------------------------------- delete, move

    async def _remove(self, entry: Entry) -> None:
        """Move an item to Trash. Nothing here deletes a file permanently."""
        assert entry.parent_id is not None
        if isinstance(entry, EmptyEntry):
            await self.empty.remove(entry.id)
            return
        if isinstance(entry, PendingEntry):
            on_its_way = await self.pending.trash(entry.id)
            # What it would have replaced is deleted now, or else it would reappear.
            stored = await asyncio.to_thread(
                self.store.find_named_in, entry.parent_id, entry.name
            )
            if stored.item is not None and (
                on_its_way or stored.item["id"] == entry.id
            ):
                await self._trash(stored.item["id"])
            return
        if entry.folder:
            await self._uploads_inside(entry.id)
        await self._trash(entry.id)

    async def _forget_empty(self, entry: Entry) -> None:
        """Drop an empty file that this one hides, or else it would reappear.

        Both exist when the website added a file with the name of an empty one.
        """
        assert entry.parent_id is not None
        hidden = self.empty.named(entry.parent_id, entry.name)
        if hidden is not None and hidden.id != entry.id:
            await self.empty.remove(hidden.id)

    async def _trash(self, identity: str) -> None:
        await owned_write(self.store.set_trashed, "/" + identity, True)

    async def delete(self, call: Call) -> Response:
        entry = (await self.view.find(call.names)).entry
        if entry is None:
            raise Refused(404, "There is nothing with this name.")
        if entry.id == ROOT_ID or entry.parent_id is None:
            raise Refused(403, "The whole drive cannot be deleted.")
        async with self._hold((entry.parent_id, entry.name)):
            entry = (await self.view.find(call.names)).entry
            if entry is None:
                raise Refused(404, "There is nothing with this name.")
            await self._remove(entry)
            await self._forget_empty(entry)
        return Response(status_code=204)

    async def move(self, call: Call) -> Response:
        header = call.request.headers.get("destination")
        if header is None:
            raise Refused(400, "MOVE needs a Destination.")
        target = destination_names(header)
        if not call.names or not target:
            raise Refused(403, "The whole drive cannot be moved or replaced.")
        if _one_inside_the_other(call.names, target):
            raise Refused(403, "A folder cannot replace itself or go into itself.")
        name = storable_name(target[-1])
        overwrite = call.request.headers.get("overwrite", "T").strip().upper() != "F"
        source = await self.view.find(call.names)
        if source.entry is None:
            raise Refused(404, "There is nothing with this name.")
        folder = (await self.view.find(target[:-1])).entry
        if folder is None or not folder.folder:
            raise Refused(409, "The destination folder does not exist.")
        assert source.parent_id is not None
        async with self._hold((source.parent_id, source.entry.name), (folder.id, name)):
            entry = (await self.view.find(call.names)).entry
            if entry is None:
                raise Refused(404, "There is nothing with this name.")
            before = await self.view.find_in(folder.id, name)
            if before.entry is not None and before.entry.id == entry.id:
                raise Refused(403, "The item already has this name.")
            if before.other_spelling is None or before.other_spelling != entry.name:
                # Only the item itself may change its capital letters.
                _check_target(before, overwrite_folder=True)
            elif entry.parent_id != folder.id:
                _check_target(before)
            if before.entry is not None and not overwrite:
                raise Refused(412, "The destination already exists.")
            await self._move(entry, folder.id, name, before.entry)
            await self._forget_empty(entry)
        return Response(status_code=201 if before.entry is None else 204)

    async def _move(
        self, entry: Entry, folder: str, name: str, replaced: Entry | None
    ) -> None:
        if replaced is not None and replaced.folder:
            await self._remove(replaced)
            replaced = None
        if isinstance(entry, PendingEntry):
            replaces = await self._replaced(folder, name, Place(folder, replaced))
            hidden = await asyncio.to_thread(
                self.store.find_named_in, entry.parent_id or ROOT_ID, entry.name
            )
            if await self.pending.move(entry.id, folder, name, replaces):
                if isinstance(replaced, (PendingEntry, EmptyEntry)):
                    await self._displace(replaced)
                if hidden.item is not None and hidden.item["id"] != entry.id:
                    # This upload had replaced a file, whose name is free now.
                    await self._trash(hidden.item["id"])
                return
        elif isinstance(entry, EmptyEntry):
            if replaced is not None:
                await self._remove(replaced)
                await self._forget_empty(replaced)
            await self.empty.move(entry.id, folder, name)
            return
        if isinstance(replaced, (PendingEntry, EmptyEntry)):
            await self._displace(replaced)
        # An upload that is on its way can hide a stored file with the same name.
        await self._place(entry.id, folder, name, replace=replaced is not None)

    async def _place(
        self, identity: str, folder: str, name: str, *, replace: bool
    ) -> None:
        await owned_write(
            self.store.place,
            "/" + identity,
            _folder_path(folder),
            name,
            replace=replace,
        )

    async def _displace(self, entry: PendingEntry | EmptyEntry) -> None:
        if isinstance(entry, EmptyEntry):
            await self.empty.remove(entry.id)
        else:
            await self.pending.trash(entry.id)

    # ------------------------------------------------- what file managers need

    async def proppatch(self, call: Call) -> Response:
        names = read_proppatch(await request_body(call.request))
        entry = (await self.view.find(call.names)).entry
        if entry is None:
            raise Refused(404, "There is nothing with this name.")
        address = href(call.names, folder=entry.folder)
        return Response(patched(address, names), 207, media_type=CONTENT_TYPE)

    async def lock(self, call: Call) -> Response:
        """Say yes. Windows and macOS write only to servers with locks.

        TGDrive has one owner, and an overwritten file stays in Trash, so nothing
        remembers or enforces these locks.
        """
        body = await request_body(call.request)
        status = 200
        if body.strip():
            read_elements(body)  # Refuses what is not XML.
            place = await self.view.find(call.names)
            if place.entry is None:
                # A lock reserves a new name, which clients then expect to exist.
                name = storable_name(call.names[-1])
                await self._put_empty(_check_target(place), name, replace=False)
                status = 201
            token = f"opaquelocktoken:{uuid.uuid4()}"
            headers = {"Lock-Token": f"<{token}>"}
        else:
            # The client renews a lock that it names in this header.
            _, _, token = call.request.headers.get("if", "").rpartition("<")
            token, headers = token.partition(">")[0], {}
            if not token:
                raise Refused(400, "A lock request needs a body or an If header.")
        return Response(
            lock_answer(token, href(call.names, folder=False), LOCK_SECONDS),
            status,
            headers=headers,
            media_type=CONTENT_TYPE,
        )

    async def unlock(self, _call: Call) -> Response:
        return Response(status_code=204)

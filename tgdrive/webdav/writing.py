"""PUT, MKCOL, DELETE, MOVE, COPY, and what Windows and macOS need to write."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from datetime import UTC, datetime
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
from tgdrive.storage.catalog_copies import copy_id
from tgdrive.storage.client_facts import client_time, stored_time
from tgdrive.storage.store import ROOT_ID, _name_key, _normalize_name
from tgdrive.telegram.client_pool import current_upload_limit
from tgdrive.transfers.copies import copy_items
from tgdrive.transfers.manager import TransferManager
from tgdrive.transfers.tasks import (
    TransferCapacityError,
    TransferRecord,
    TransferStatus,
)
from tgdrive.transfers.uploads import CHUNK_SIZE, UploadError
from tgdrive.web.file_bandwidth import paced_body
from tgdrive.webdav.call import Call, Refused, request_body
from tgdrive.webdav.empty import TooManyEmptyFiles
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
    refused_properties,
)

logger = logging.getLogger(__name__)

# A client that sends nothing for this long is gone, whatever its connection says.
STALLED_SECONDS = 120.0
# How long a folder may wait for uploads inside it before the client must try again.
FOLDER_WAIT_SECONDS = 20.0
# How long an upload waits for earlier ones that still use the space or the queue.
# Proxies end a request after 60 seconds without an answer.
ROOM_WAIT_SECONDS = 50.0
ROOM_CHECK_SECONDS = 0.25
# rclone asks for the removal of a failed upload after one second.
FAILED_UPLOAD_SECONDS = 15.0
MAX_FAILED_UPLOADS = 1000
# Clients and proxies give up after about a minute without an answer.
COPY_WAIT_SECONDS = 50.0
LOCK_SECONDS = 3600


def _is_rclone(request: Request) -> bool:
    return request.headers.get("user-agent", "").startswith("rclone/")


def _time_answer(modified_at: str | None) -> dict[str, str]:
    """Tell the client that it need not send the date again."""
    return {} if modified_at is None else {"X-OC-Mtime": "accepted"}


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


def body_size(request: Request) -> int | None:
    """The announced size of a file, or None if the client does not know it yet."""
    headers = request.headers
    # macOS sends the size in a header of its own beside a chunked body.
    value = headers.get("content-length") or headers.get("x-expected-entity-length")
    if value is None:
        return None if "transfer-encoding" in headers else 0
    if not (value.isascii() and value.isdigit()) or len(value) > 18:
        raise Refused(400, "The file size is not a number.")
    return int(value)


def client_checksums(request: Request) -> dict[str, str]:
    """What the client says that it sends, for example ``SHA1:…`` from rclone."""
    found = {}
    for value in request.headers.get("oc-checksum", "").lower().split():
        kind, _, digest = value.partition(":")
        found[kind] = digest
    return found


class _Body:
    """The bytes of an upload, kept only until the next chunk is complete."""

    def __init__(self, call: Call) -> None:
        self._blocks = self._read(call)
        self._waiting = bytearray()

    async def _read(self, call: Call) -> AsyncIterator[bytes]:
        bandwidth = getattr(call.runtime, "bandwidth", None)
        budget = bandwidth.download if bandwidth is not None else None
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

    async def fill(self, count: int) -> int:
        """Wait for this many bytes. Fewer mean that the body has ended."""
        while len(self._waiting) < count:
            block = await anext(self._blocks, None)
            if block is None:
                break
            self._waiting += block
        return len(self._waiting)

    def take(self, count: int) -> bytearray:
        taken, self._waiting = self._waiting, self._waiting[count:]
        del taken[count:]
        return taken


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
        manager: TransferManager,
        receivers: Callable[[], ResizableSemaphore],
    ) -> None:
        self.view = view
        self.store = view.store
        self.pending = view.pending
        self.empty = view.empty
        self.manager = manager
        self.uploads = manager.uploads
        self.receivers = receivers
        # Uploads of rclone that failed a moment ago, and when.
        self._failed: OrderedDict[tuple[str, ...], float] = OrderedDict()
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
        try:
            answer = await self._put(call)
        except BaseException:
            self._note_failed_upload(call)
            raise
        self._failed.pop(self._failed_key(call), None)
        return answer

    async def _put(self, call: Call) -> Response:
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
        modified_at = client_time(request.headers.get("x-oc-mtime"))
        if size == 0:
            if await request_body(request):
                raise Refused(400, "The upload is longer than its announced size.")
            return await self._put_empty(folder, name, modified_at=modified_at)
        settings = self.uploads.settings
        limit = await current_upload_limit(
            settings, getattr(call.runtime, "pool", None)
        )
        if size is not None and size > limit:
            raise Refused(413, f"The file is larger than the limit of {limit} bytes.")
        item = await self._open_upload(
            name,
            _folder_path(folder),
            min(CHUNK_SIZE, limit) if size is None else size,
            # Always with a date. The upload date would change when Telegram has the
            # file, and programs would take that for a change.
            modified_at or stored_time(datetime.now(UTC)),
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
            if size is not None:
                await self._receive(call, item["id"], size)
            elif not await self._receive_unsized(call, item["id"], limit):
                await self._abandon(item["id"])
                return await self._put_empty(folder, name, modified_at=modified_at)
            self._check_received(request, item["id"])
            replaced, record = await accept()
        except BaseException:
            if not accepted:
                await self._abandon(item["id"])
            raise
        return Response(
            status_code=201 if replaced is None else 204,
            headers={"ETag": f'"{record.id}"'} | _time_answer(modified_at),
        )

    async def _open_upload(
        self, name: str, folder: str, size: int, modified_at: str
    ) -> dict[str, Any]:
        """Reserve space, and wait for it if earlier uploads still use it.

        Clients send small files much faster than Telegram takes them. Waiting here
        slows them down. A refusal would make rclone give up on the file.
        """
        deadline = time.monotonic() + ROOM_WAIT_SECONDS
        while True:
            try:
                return await self.uploads.create_async(
                    name, folder, size, modified_at=modified_at, webdav=True
                )
            except TransferCapacityError:
                if time.monotonic() >= deadline:
                    raise
            except UploadError as error:
                if error.status != 507 or not self.uploads.reservations():
                    raise  # Waiting would not free any space.
                if time.monotonic() >= deadline:
                    raise Refused(
                        503, str(error), headers={"Retry-After": "15"}
                    ) from None
            await asyncio.sleep(ROOM_CHECK_SECONDS)

    def _check_received(self, request: Request, upload_id: str) -> None:
        """Refuse a file that changed between the client and this server."""
        wanted = client_checksums(request)
        received = self.uploads.received_checksums(upload_id) or {}
        for kind in wanted.keys() & received.keys():
            if wanted[kind] != received[kind]:
                raise Refused(
                    400,
                    f"The file arrived damaged: its {kind.upper()} checksum does not "
                    "match. Send it again.",
                )

    # rclone deletes the name after every upload that failed, to remove a part of the
    # file. TGDrive never keeps a part, so this would move the earlier file to Trash.

    @staticmethod
    def _failed_key(call: Call) -> tuple[str, ...]:
        return (call.password.id, *(normalize("NFC", name) for name in call.names))

    def _note_failed_upload(self, call: Call) -> None:
        if _is_rclone(call.request):
            self._failed[self._failed_key(call)] = time.monotonic()
            while len(self._failed) > MAX_FAILED_UPLOADS:
                self._failed.popitem(last=False)

    def _follows_failed_upload(self, call: Call) -> bool:
        failed_at = self._failed.pop(self._failed_key(call), None)
        return (
            failed_at is not None
            and time.monotonic() - failed_at < FAILED_UPLOAD_SECONDS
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
        self,
        folder: str,
        name: str,
        *,
        replace: bool = True,
        modified_at: str | None = None,
    ) -> Response:
        async with self._hold((folder, name)):
            before = await self.view.find_in(folder, name)
            _check_target(before)
            if before.entry is not None and (
                isinstance(before.entry, EmptyEntry) or not replace
            ):
                if modified_at is not None and isinstance(before.entry, EmptyEntry):
                    await self.empty.set_modified(before.entry.id, modified_at)
                return Response(
                    status_code=204,
                    headers={"ETag": before.entry.etag} | _time_answer(modified_at),
                )
            # A stored file can hide an empty one, which is then used again.
            file = self.empty.named(folder, name)
            if file is None:
                file = await self.empty.add(folder, name, modified_at)
            elif modified_at is not None:
                await self.empty.set_modified(file.id, modified_at)
            if before.entry is not None:
                await self._remove(before.entry)
        return Response(
            status_code=201 if before.entry is None else 204,
            headers={"ETag": f'"{file.id}"'} | _time_answer(modified_at),
        )

    async def _receive(self, call: Call, upload_id: str, size: int) -> None:
        """Stage the body in the same checked chunks as a browser upload."""
        body = _Body(call)
        offset = 0
        while offset < size:
            wanted = min(CHUNK_SIZE, size - offset)
            # Memory is limited by the number of chunks received at the same time.
            async with self.receivers():
                if await body.fill(wanted) < wanted:
                    raise Refused(400, "The upload ended before the whole file.")
                call.check_access()
                await self.uploads.append(upload_id, offset, body.take(wanted))
            offset += wanted
        if await body.fill(1):
            raise Refused(400, "The upload is longer than its announced size.")

    async def _receive_unsized(self, call: Call, upload_id: str, limit: int) -> int:
        """Stage a body whose end nobody knows; return its size.

        Space is reserved while the bytes arrive, never for the whole limit at once.
        """
        body = _Body(call)
        offset = 0
        while True:
            async with self.receivers():
                waiting = await body.fill(CHUNK_SIZE + 1)
                ended = waiting <= CHUNK_SIZE
                if offset + waiting > limit:
                    raise Refused(
                        413, f"The file is larger than the limit of {limit} bytes."
                    )
                if not waiting:
                    return offset  # Only an empty body: a chunk leaves a byte here.
                wanted = min(waiting, CHUNK_SIZE)
                call.check_access()
                await self.uploads.resize(upload_id, offset + wanted, ended=ended)
                await self.uploads.append(upload_id, offset, body.take(wanted))
            offset += wanted
            if ended:
                return offset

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
        if self._follows_failed_upload(call) and not entry.folder:
            raise Refused(412, "The upload failed, so TGDrive keeps the earlier file.")
        async with self._hold((entry.parent_id, entry.name)):
            entry = (await self.view.find(call.names)).entry
            if entry is None:
                raise Refused(404, "There is nothing with this name.")
            await self._remove(entry)
            await self._forget_empty(entry)
        return Response(status_code=204)

    async def _target(self, call: Call) -> tuple[Place, Entry, str, bool]:
        """What MOVE or COPY takes, its new folder and name, and if it may replace."""
        method = call.request.method
        header = call.request.headers.get("destination")
        if header is None:
            raise Refused(400, f"{method} needs a Destination.")
        target = destination_names(header)
        if not call.names or not target:
            raise Refused(403, "The whole drive cannot be moved, copied or replaced.")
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
        return source, folder, name, overwrite

    async def move(self, call: Call) -> Response:
        source, folder, name, overwrite = await self._target(call)
        assert source.parent_id is not None and source.entry is not None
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

    # ------------------------------------------------------------------ copy

    async def copy(self, call: Call) -> Response:
        """Copy in the drive, without any bytes through this server or Telegram.

        Only a very large folder takes longer than clients wait for an answer. Its
        job goes on without them, and a client that asks again waits for it again.
        """
        depth = call.request.headers.get("depth", "infinity").strip().lower()
        if depth not in {"0", "infinity"}:
            raise Refused(400, "COPY needs Depth 0 or infinity.")
        _, folder, name, overwrite = await self._target(call)
        entry = await self._stored(call.names)
        async with self._hold((folder.id, name)):
            before = await self.view.find_in(folder.id, name)
            replaced = before.entry
            if replaced is not None and replaced.id == entry.id:
                raise Refused(403, "An item cannot be copied onto itself.")
            _check_target(before, overwrite_folder=True)
            if replaced is not None and not overwrite:
                raise Refused(412, "The destination already exists.")
            if replaced is not None and replaced.folder:
                await self._uploads_inside(replaced.id)
            job = None
            if isinstance(entry, EmptyEntry) or (entry.folder and depth == "0"):
                if replaced is not None:
                    await self._remove(replaced)
                    await self._forget_empty(replaced)
                if entry.folder:
                    await owned_write(
                        self.store.create_folder, _folder_path(folder.id), name
                    )
                else:
                    await self.empty.add(folder.id, name, stored_time(entry.modified))
            else:
                job = await self._copy(
                    entry, folder.id, name, replace=replaced is not None
                )
                if job is None or job.status is TransferStatus.COMPLETED:
                    if isinstance(replaced, (PendingEntry, EmptyEntry)):
                        await self._displace(replaced)
                    elif replaced is not None:
                        await self._forget_empty(replaced)
        if job is not None and job.status is not TransferStatus.COMPLETED:
            if job.terminal:
                raise Refused(409, job.error or "The copy did not finish.")
            return Response("The copy continues. Transfers shows its progress.", 202)
        return Response(status_code=201 if replaced is None else 204)

    async def _stored(self, names: list[str]) -> Entry:
        """The item as soon as Telegram has all of it."""
        deadline = time.monotonic() + FOLDER_WAIT_SECONDS
        while isinstance(entry := (await self.view.find(names)).entry, PendingEntry):
            if time.monotonic() >= deadline:
                raise StillBusy
            await asyncio.sleep(0.2)
        if entry is None:
            raise Refused(404, "There is nothing with this name.")
        if entry.folder:
            await self._uploads_inside(entry.id)
        return entry

    async def _copy(
        self, entry: Entry, folder: str, name: str, *, replace: bool
    ) -> TransferRecord | None:
        """Copy a stored item. The answer is its job if it is a very large one."""
        wanted = {
            "copy_items": [entry.id],
            "destination_id": folder,
            "copy_name": name,
        }
        jobs = self.manager.registry.list() if entry.folder else []
        job = next(
            (
                record
                for record in jobs
                if not record.terminal and wanted.items() <= record.context.items()
            ),
            None,
        )
        if job is None:
            copy = await copy_items(
                self.manager,
                ["/" + entry.id],
                _folder_path(folder),
                name=name,
                replace=replace,
            )
            job = copy.job
            if entry.folder:
                await self._copy_empty(copy.id, entry.id)
        if job is not None and job.task is not None:
            await asyncio.wait({job.task}, timeout=COPY_WAIT_SECONDS)
        return job

    async def _copy_empty(self, copy: str, folder: str) -> None:
        """Copy the empty files in a folder, which are not in the catalog."""
        files = self.empty.all()
        if not files:
            return
        paths = await asyncio.to_thread(
            self.store.resolve_ids, {file.parent_id for file in files}
        )
        for file in files:
            if folder in paths.get(file.parent_id, "").split("/"):
                with suppress(TooManyEmptyFiles):
                    parent = copy_id(copy, file.parent_id)
                    await self.empty.add(parent, file.name, file.modified_at)

    # ------------------------------------------------- what file managers need

    async def proppatch(self, call: Call) -> Response:
        change = read_proppatch(await request_body(call.request))
        entry = (await self.view.find(call.names)).entry
        if entry is None:
            raise Refused(404, "There is nothing with this name.")
        # A change of properties succeeds completely or not at all.
        refused = refused_properties(change, folder=entry.folder)
        if change.modified_at is not None and not refused and not entry.folder:
            await self._set_modified(call, entry, change.modified_at)
        address = href(call.names, folder=entry.folder)
        content = patched(address, change.names, refused)
        return Response(content, 207, media_type=CONTENT_TYPE)

    async def _set_modified(self, call: Call, entry: Entry, modified_at: str) -> None:
        """Keep the date of a file, wherever its bytes are at the moment."""
        assert entry.parent_id is not None
        async with self._hold((entry.parent_id, entry.name)):
            current = (await self.view.find(call.names)).entry
            if current is None or current.folder:
                raise Refused(404, "There is nothing with this name.")
            if isinstance(current, EmptyEntry):
                await self.empty.set_modified(current.id, modified_at)
            elif not (
                isinstance(current, PendingEntry)
                and await self.pending.set_modified(current.id, modified_at)
            ):
                await owned_write(
                    self.store.set_modified, "/" + current.id, modified_at
                )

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

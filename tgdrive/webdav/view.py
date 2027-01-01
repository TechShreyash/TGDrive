"""One view of the drive for clients: the catalog, uploads on their way, empty files."""

from __future__ import annotations

import asyncio
import mimetypes
import unicodedata
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tgdrive.storage.catalog_names import NamedPlace
from tgdrive.storage.client_facts import EMPTY_CHECKSUMS
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.store import ROOT_ID, _name_key
from tgdrive.transfers.tasks import TransferRecord
from tgdrive.webdav.empty import EmptyFile, EmptyFiles
from tgdrive.webdav.paths import href
from tgdrive.webdav.pending import PendingFiles, staged_path
from tgdrive.webdav.xml import CHECKSUMS, Entry, PropertyRequest, describe

# Each page is one short database query, and its XML is about 250 KB.
PAGE_ITEMS = 500


@dataclass(frozen=True, slots=True)
class CatalogEntry(Entry):
    """A file that Telegram has, or a folder."""


@dataclass(frozen=True, slots=True)
class PendingEntry(Entry):
    path: Path


@dataclass(frozen=True, slots=True)
class EmptyEntry(Entry):
    """A file that exists only for WebDAV clients."""


@dataclass(frozen=True, slots=True)
class Place:
    """A name in a folder and what has it now."""

    parent_id: str | None
    entry: Entry | None = None
    # Another item has this name with other capital letters.
    other_spelling: str | None = None


def content_type(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _catalog_entry(item: dict[str, Any], parent_id: str | None) -> CatalogEntry:
    folder = item["type"] == "folder"
    return CatalogEntry(
        id=item["id"],
        parent_id=parent_id,
        name="TGDrive" if item["id"] == ROOT_ID else item["name"],
        folder=folder,
        size=item["size"],
        modified=datetime.fromisoformat(item.get("modified_at") or item["upload_date"]),
        content_type="" if folder else content_type(item["name"]),
        checksums=item.get("checksums"),
    )


def _pending_entry(record: TransferRecord, folder: str) -> PendingEntry:
    name = record.context["name"]
    modified = record.context.get("modified_at")
    return PendingEntry(
        id=record.id,
        parent_id=folder,
        name=name,
        folder=False,
        size=record.context["size"],
        modified=(
            datetime.fromisoformat(modified)
            if modified is not None
            else datetime.fromtimestamp(int(record.created_at), UTC)
        ),
        content_type=content_type(name),
        checksums=record.context.get("checksums"),
        path=staged_path(record),
    )


def _empty_entry(file: EmptyFile) -> EmptyEntry:
    return EmptyEntry(
        id=file.id,
        parent_id=file.parent_id,
        name=file.name,
        folder=False,
        size=0,
        modified=datetime.fromisoformat(file.modified_at),
        content_type=content_type(file.name),
        checksums=EMPTY_CHECKSUMS,
    )


class DriveView:
    def __init__(
        self, store: MongoStore, pending: PendingFiles, empty: EmptyFiles
    ) -> None:
        self.store = store
        self.pending = pending
        self.empty = empty

    async def find(self, names: list[str], *, root_id: str = ROOT_ID) -> Place:
        while True:
            token = self.store.change_token
            place = await asyncio.to_thread(
                self.store.find_named, names, root_id=root_id
            )
            result = self._with_overlay(place, names[-1] if names else "")
            if not self._outdated(result, token):
                return result

    async def find_in(self, folder: str, name: str) -> Place:
        while True:
            token = self.store.change_token
            place = await asyncio.to_thread(self.store.find_named_in, folder, name)
            result = self._with_overlay(place, name)
            if not self._outdated(result, token):
                return result

    def _outdated(self, place: Place, token: tuple[int, int]) -> bool:
        """Nothing was found, but an upload may have been stored in between."""
        return (
            place.parent_id is not None
            and place.entry is None
            and place.other_spelling is None
            and self.store.change_token != token
        )

    def _with_overlay(self, place: NamedPlace, name: str) -> Place:
        folder = place.parent_id
        if folder is None:
            return Place(None)
        name = unicodedata.normalize("NFC", name)
        found: Entry | None = None
        if name and (record := self.pending.named(folder, name)) is not None:
            found = _pending_entry(record, folder)
        elif place.item is not None:
            return Place(folder, _catalog_entry(place.item, folder))
        elif place.other_spelling is not None:
            return Place(folder, other_spelling=place.other_spelling)
        elif name and (file := self.empty.named(folder, name)) is not None:
            found = _empty_entry(file)
        if found is not None and found.name != name:
            return Place(folder, other_spelling=found.name)
        return Place(folder, found)

    async def listing(
        self,
        folder: Entry,
        names: list[str],
        request: PropertyRequest,
        *,
        locks: Callable[[list[str]], str | None],
    ) -> AsyncIterator[bytes]:
        """The XML of everything in a folder, one database page at a time.

        ``locks`` describes the locks at an address, as in ``xml.describe``.
        """
        extra: dict[str, Entry] = {
            _name_key(file.name): _empty_entry(file)
            for file in self.empty.inside(folder.id)
        }
        waiting = {record.id: record for record in self.pending.inside(folder.id)}
        pending = {
            _name_key(record.context["name"]): identity
            for identity, record in waiting.items()
        }
        for key, identity in pending.items():
            extra[key] = _pending_entry(waiting[identity], folder.id)
        previous: tuple[str, str] | None = None
        with_checksums = CHECKSUMS in (request.names or ())

        def render(entry: Entry) -> str:
            path = [*names, entry.name]
            address = href(path, folder=entry.folder)
            return describe(entry, address, request, locks=locks(path))

        def page(after: str | None) -> tuple[bytes, str | None]:
            nonlocal previous
            path = "/" if folder.id == ROOT_ID else "/" + folder.id
            result = self.store.list_page(
                path, limit=PAGE_ITEMS, after=after, checksums=with_checksums
            )
            rows = []
            for item in result["items"]:
                key = _name_key(item["name"])
                position = item["type"], key
                if position == previous:
                    # Only very old drives have this. One name opens one item.
                    continue
                previous = position
                if key in pending and item["id"] != pending[key]:
                    continue  # An upload on its way replaces this file.
                extra.pop(key, None)
                rows.append(render(_catalog_entry(item, folder.id)))
            return "".join(rows).encode(), result["next_cursor"]

        cursor: str | None = None
        while True:
            content, cursor = await asyncio.to_thread(page, cursor)
            if content:
                yield content
            if cursor is None:
                break
        if extra:
            entries = sorted(extra.values(), key=lambda entry: entry.name)
            yield await asyncio.to_thread(
                lambda: "".join(map(render, entries)).encode()
            )

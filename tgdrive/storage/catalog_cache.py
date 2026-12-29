"""Folders, files, links and pending deletions remembered between changes.

Only this process changes the catalog while it owns the database, so an answer
from MongoDB stays true until this process commits a change. The rules:

- Changed entries are dropped once a commit is acknowledged. After a commit with
  no known outcome everything is dropped and nothing is remembered until the
  outcome is known.
- ``version`` rises just before every commit and again when it ends. A reader
  keeps what it read only if no commit ran in between, so a slow read can never
  replace a newer state.
- Callers skip the cache when ownership is not certain, and inside a transaction
  that already changed the tree.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable
from typing import Any

from tgdrive.storage.store import ROOT_ID

# About 25 MB when full. Folders beyond this are read from MongoDB again.
MAX_FOLDERS = 50_000
MAX_FILES = 1_000
MAX_COUNTS = 5_000
# About 5 MB when full. Larger pages are for programs that read a folder once.
MAX_PAGE_ROWS = 4_000
MAX_ROWS_IN_PAGE = 500

_FOLDER_FIELDS = (
    "parent_id",
    "name",
    "size",
    "trashed",
    "starred",
    "upload_date",
    "part_count",
)
# Everything a file answer needs. Reading positions and the last-opened time
# change without a catalog revision, so they are never remembered.
_FILE_FIELDS = (
    "_id",
    "kind",
    *_FOLDER_FIELDS,
    "message_id",
    "modified_at",
    "sha256",
    "parts",
    "poster",
    "thumbnail",
    "storyboard",
    "preview_failures",
)

type Row = dict[str, Any]
# A folder and its type filter; the number of folders and of all items.
type CountKey = tuple[str, str | None]
type Counts = tuple[int, int]
# The rows of one page as MongoDB sent them, and the counts. Do not change them.
type Page = tuple[tuple[Row, ...], Counts]


def join_chains(
    items: dict[str, Row], folder: Callable[[str], Row | None]
) -> dict[str, list[Row]]:
    """The ancestry of each item from the root down, without the incomplete ones.

    A search asks for 1,000 folders that are often in the same few places, so their
    chains share the rows above the item itself. Do not change those.
    """
    joined: dict[str, list[Row]] = {}
    above: dict[str | None, list[Row] | None] = {None: []}
    for identity, item in items.items():
        way = []
        parent = item["parent_id"]
        while parent not in above and (row := folder(parent)) is not None:
            way.append(row)
            parent = row["parent_id"]
        rows = above.get(parent)  # None: a folder is missing.
        for row in reversed(way):
            if rows is not None:
                rows = [*rows, row]
            above[row["_id"]] = rows
        if rows is not None and (rows or [item])[0]["_id"] == ROOT_ID:
            joined[identity] = [*rows, item]
    return joined


class CatalogCache:
    """Shared by every store opened on one database connection."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._folders: OrderedDict[str, tuple[Any, ...]] = OrderedDict()
        self._files: OrderedDict[str, Row] = OrderedDict()
        self._deletions: dict[str, str] | None = None
        self._links: dict[str, str | None] | None = None
        # Counting reads every entry of a folder, so a large one is slow to count.
        self._counts: OrderedDict[CountKey, Counts] = OrderedDict()
        self._pages: OrderedDict[tuple[Any, ...], Page] = OrderedDict()
        self._page_rows = 0
        self._version = 0
        self._committing = False
        self._suspended = False
        # The last revision that could change a Starred or Trash listing.
        self.listing_revision = 0

    # -------------------------------------------------------------- readers

    def version(self) -> int | None:
        """The state a read starts from, or None while it is about to change."""
        with self._lock:
            return None if self._committing or self._suspended else self._version

    def chain(
        self, identity: str, *, full: bool = False, version: int | None = None
    ) -> list[Row] | None:
        """Copies of the root-first ancestry of a remembered item."""
        return self.chains((identity,), full=full, version=version).get(identity)

    def chains(
        self,
        identities: Iterable[str],
        *,
        full: bool = False,
        version: int | None = None,
    ) -> dict[str, list[Row]]:
        """The ancestry of every remembered item among these; see ``join_chains``.

        With ``version`` the answer must still belong to that state.
        """
        items: dict[str, Row] = {}
        with self._lock:
            if self._suspended or (version is not None and version != self._version):
                return {}
            for identity in identities:
                if (file := self._files.get(identity)) is not None:
                    self._files.move_to_end(identity)
                    items[identity] = dict(file, _full=True)
                elif identity in self._folders:
                    items[identity] = self._folder(identity)
                    if full:
                        items[identity]["_full"] = True
            return join_chains(
                items, lambda key: self._folder(key) if key in self._folders else None
            )

    def _folder(self, identity: str) -> Row:
        row = {"_id": identity, "kind": "folder"}
        row.update(zip(_FOLDER_FIELDS, self._folders[identity], strict=True))
        return row

    def deletions(self, *, version: int | None = None) -> dict[str, str] | None:
        """State of each unfinished permanent deletion by its item ID."""
        with self._lock:
            if (
                self._suspended
                or self._deletions is None
                or (version is not None and version != self._version)
            ):
                return None
            return self._deletions.copy()

    def links(self, *, version: int | None = None) -> dict[str, str | None] | None:
        """Every item with a link and when its last link ends. Do not change it."""
        with self._lock:
            if self._suspended or (version is not None and version != self._version):
                return None
            return self._links

    def counts(self, key: CountKey, *, version: int | None = None) -> Counts | None:
        """How many folders and items one folder shows."""
        with self._lock:
            if self._suspended or (version is not None and version != self._version):
                return None
            if (found := self._counts.get(key)) is not None:
                self._counts.move_to_end(key)
            return found

    def page(self, key: tuple[Any, ...], *, version: int | None = None) -> Page | None:
        """The rows of a page that was read before. Opening it again is instant."""
        with self._lock:
            if self._suspended or (version is not None and version != self._version):
                return None
            if (found := self._pages.get(key)) is not None:
                self._pages.move_to_end(key)
            return found

    def remember(
        self,
        version: int | None,
        folders: Iterable[Row] = (),
        *,
        file: Row | None = None,
        deletions: dict[str, str] | None = None,
        links: dict[str, str | None] | None = None,
        counts: tuple[CountKey, Counts] | None = None,
        page: tuple[tuple[Any, ...], Page] | None = None,
    ) -> None:
        """Keep rows read since ``version``, unless a commit ran meanwhile."""
        with self._lock:
            if (
                version is None
                or version != self._version
                or self._committing
                or self._suspended
            ):
                return
            for row in folders:
                self._folders[row["_id"]] = tuple(
                    row.get(field) for field in _FOLDER_FIELDS
                )
                self._folders.move_to_end(row["_id"])
            if file is not None:
                self._files[file["_id"]] = {
                    field: file[field] for field in _FILE_FIELDS if field in file
                }
                self._files.move_to_end(file["_id"])
            if deletions is not None:
                self._deletions = deletions
            if links is not None:
                self._links = links
            if counts is not None:
                self._counts[counts[0]] = counts[1]
                self._counts.move_to_end(counts[0])
                if len(self._counts) > MAX_COUNTS:
                    self._counts.popitem(last=False)
            if page is not None and len(page[1][0]) <= MAX_ROWS_IN_PAGE:
                if page[0] not in self._pages:
                    self._page_rows += 1 + len(page[1][0])  # An empty page counts.
                    self._pages[page[0]] = page[1]
                while self._page_rows > MAX_PAGE_ROWS:
                    _, (rows, _) = self._pages.popitem(last=False)
                    self._page_rows -= 1 + len(rows)
            while len(self._folders) > MAX_FOLDERS:
                self._folders.popitem(last=False)
            while len(self._files) > MAX_FILES:
                self._files.popitem(last=False)

    # -------------------------------------------------------------- writers

    def begin_commit(self) -> None:
        with self._lock:
            self._version += 1
            self._committing = True

    def end_commit(
        self,
        nodes: Iterable[str] | None = None,
        *,
        deletions: bool = True,
        links: bool = True,
    ) -> None:
        """Forget what the finished commit changed; ``None`` means everything."""
        with self._lock:
            self._version += 1
            self._committing = False
            self._forget(nodes, deletions, links)

    def suspend(self) -> None:
        """Remember nothing until the last commit's outcome is known."""
        with self._lock:
            self._version += 1
            self._committing = False
            self._suspended = True
            self._forget(None, True, True)

    def reset(self, revision: int) -> None:
        """Start empty, when a store opens or an unknown outcome is settled."""
        with self._lock:
            self.listing_revision = revision
            self._version += 1
            self._suspended = False
            self._forget(None, True, True)

    def _forget(
        self, nodes: Iterable[str] | None, deletions: bool, links: bool
    ) -> None:
        # A new item is in no list of changed items, but its folder grew.
        self._counts.clear()
        self._pages.clear()
        self._page_rows = 0
        if nodes is None:
            self._folders.clear()
            self._files.clear()
        else:
            for identity in nodes:
                self._folders.pop(identity, None)
                self._files.pop(identity, None)
        if deletions:
            self._deletions = None
        if links:
            self._links = None

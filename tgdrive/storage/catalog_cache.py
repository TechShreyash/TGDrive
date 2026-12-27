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
from collections.abc import Iterable
from typing import Any

from tgdrive.storage.store import ROOT_ID

# About 25 MB when full. Folders beyond this are read from MongoDB again.
MAX_FOLDERS = 50_000
MAX_FILES = 1_000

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
    "sha256",
    "parts",
    "poster",
    "thumbnail",
    "storyboard",
    "preview_failures",
)

type Row = dict[str, Any]


class CatalogCache:
    """Shared by every store opened on one database connection."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._folders: OrderedDict[str, tuple[Any, ...]] = OrderedDict()
        self._files: OrderedDict[str, Row] = OrderedDict()
        self._deletions: dict[str, str] | None = None
        self._links: dict[str, str | None] | None = None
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
        """Copies of the root-first ancestry of a remembered item.

        With ``version`` the answer must still belong to that state.
        """
        with self._lock:
            if self._suspended or (version is not None and version != self._version):
                return None
            if (file := self._files.get(identity)) is not None:
                self._files.move_to_end(identity)
                node = dict(file, _full=True)
            elif identity in self._folders:
                node = self._folder(identity)
                if full:
                    node["_full"] = True
            else:
                return None
            chain = [node]
            while (parent := chain[-1]["parent_id"]) is not None:
                if parent not in self._folders:
                    return None
                chain.append(self._folder(parent))
        chain.reverse()
        return chain if chain[0]["_id"] == ROOT_ID else None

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

    def remember(
        self,
        version: int | None,
        folders: Iterable[Row] = (),
        *,
        file: Row | None = None,
        deletions: dict[str, str] | None = None,
        links: dict[str, str | None] | None = None,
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

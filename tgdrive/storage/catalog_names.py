"""Find items by their names, for clients that know paths instead of IDs."""

from __future__ import annotations

import threading
import unicodedata
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from tgdrive.core.errors import NotFoundError
from tgdrive.storage.catalog_common import (
    CHECKSUM_PROJECTION,
    CatalogGraph,
    Chain,
    is_hidden,
    node_record,
)
from tgdrive.storage.catalog_session import CatalogSession
from tgdrive.storage.store import ROOT_ID, _name_key

# Folder paths whose IDs are remembered. Each one saves a query for each level.
MAX_PATHS = 4096


@dataclass(frozen=True, slots=True)
class NamedPlace:
    """What the catalog has at a path of names."""

    # The folder that holds the last name; None if it does not exist.
    parent_id: str | None
    # The item with exactly this name.
    item: dict[str, Any] | None = None
    # An item whose name differs only in capital letters. My Files keeps one of them.
    other_spelling: str | None = None


class CatalogNames:
    def __init__(self, session: CatalogSession, graph: CatalogGraph) -> None:
        self._session = session
        self._graph = graph
        # Only a hint: every use compares it with the folder's current names.
        self._folders: OrderedDict[tuple[str, tuple[str, ...]], str] = OrderedDict()
        self._lock = threading.Lock()

    def folder_scope(self, folder_id: str) -> tuple[str, list[str]]:
        """Resolve a scoped WebDAV root folder ID to ``(status, path_names)``."""
        if folder_id == ROOT_ID:
            return "ok", []
        try:
            chain = self._graph.ancestors(folder_id)
        except NotFoundError:
            return "deleted", []
        if not chain or chain[-1].get("kind") != "folder":
            return "deleted", []
        parts = [row["name"] for row in chain[1:]]
        if is_hidden(chain):
            return "trashed", parts
        return "ok", parts

    def find(self, names: Sequence[str], *, root_id: str = ROOT_ID) -> NamedPlace:
        """Look up a path in one query, if its folder was used before."""
        wanted = tuple(unicodedata.normalize("NFC", name) for name in names)
        if not wanted:
            if root_id == ROOT_ID:
                [root] = self._graph.ancestors(ROOT_ID)
                return NamedPlace(ROOT_ID, node_record(root, "/"))
            try:
                chain = self._graph.ancestors(root_id)
            except NotFoundError:
                return NamedPlace(None)
            if not chain or chain[-1].get("kind") != "folder" or is_hidden(chain):
                return NamedPlace(None)
            return NamedPlace(root_id, node_record(chain[-1], "/" + root_id))
        if (chain := self._remembered(root_id, wanted)) is not None:
            return NamedPlace(chain[-2]["_id"], node_record(chain[-1], ""))
        *above, name = wanted
        folder = self._folder(root_id, tuple(above))
        if folder is None:
            return NamedPlace(None)
        place = self.find_in(folder, name)
        if place.item is not None and place.item["type"] == "folder":
            self._remember(root_id, wanted, place.item["id"])
        return place

    def find_in(self, folder: str, name: str) -> NamedPlace:
        """Look up a name in the folder with this ID."""
        name = unicodedata.normalize("NFC", name)
        row = self._child(folder, name)
        if row is None:
            return NamedPlace(folder)
        if row["name"] != name:
            return NamedPlace(folder, other_spelling=row["name"])
        return NamedPlace(folder, node_record(row, "", checksums=True))

    def _child(self, folder: str, name: str) -> dict[str, Any] | None:
        # The database refuses a second item with the name. Very old drives can still
        # have one: then the folder counts, and among files always the same one.
        return self._session.db.nodes.find_one(
            {"parent_id": folder, "name_key": _name_key(name), "trashed": False},
            CHECKSUM_PROJECTION,
            sort=[("kind", -1), ("_id", 1)],
            session=self._session.session,
        )

    def _folder(self, root_id: str, names: tuple[str, ...]) -> str | None:
        """The ID of a folder, from its nearest parent that is remembered."""
        identity, known = root_id, 0
        if root_id != ROOT_ID:
            try:
                chain = self._graph.ancestors(root_id)
            except NotFoundError:
                return None
            if not chain or chain[-1].get("kind") != "folder" or is_hidden(chain):
                return None
        for end in range(len(names), 0, -1):
            if (chain := self._remembered(root_id, names[:end])) is not None:
                identity, known = chain[-1]["_id"], end
                break
        for end in range(known + 1, len(names) + 1):
            row = self._child(identity, names[end - 1])
            if row is None or row["name"] != names[end - 1] or row["kind"] != "folder":
                return None
            identity = row["_id"]
            self._remember(root_id, names[:end], identity)
        return identity

    def _remember(self, root_id: str, names: tuple[str, ...], identity: str) -> None:
        key = (root_id, names)
        with self._lock:
            self._folders[key] = identity
            self._folders.move_to_end(key)
            if len(self._folders) > MAX_PATHS:
                self._folders.popitem(last=False)

    def _remembered(self, root_id: str, names: tuple[str, ...]) -> Chain | None:
        key = (root_id, names)
        with self._lock:
            identity = self._folders.get(key)
        if identity is None:
            return None
        try:
            chain = self._graph.ancestors(identity)
        except NotFoundError:
            chain = []
        root_idx = -1
        for index, row in enumerate(chain):
            if row["_id"] == root_id:
                root_idx = index
                break
        if (
            root_idx >= 0
            and len(chain) - (root_idx + 1) == len(names)
            and not is_hidden(chain)
            and all(
                row["name"] == name
                for row, name in zip(chain[root_idx + 1 :], names, strict=True)
            )
        ):
            with self._lock:
                if key in self._folders:
                    self._folders.move_to_end(key)
            return chain
        with self._lock:
            self._folders.pop(key, None)
        return None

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
        self._folders: OrderedDict[tuple[str, ...], str] = OrderedDict()
        self._lock = threading.Lock()

    def find(self, names: Sequence[str]) -> NamedPlace:
        """Look up a path in one query, if its folder was used before."""
        wanted = tuple(unicodedata.normalize("NFC", name) for name in names)
        if not wanted:
            [root] = self._graph.ancestors(ROOT_ID)
            return NamedPlace(ROOT_ID, node_record(root, "/"))
        if (chain := self._remembered(wanted)) is not None:
            return NamedPlace(chain[-2]["_id"], node_record(chain[-1], ""))
        *above, name = wanted
        folder = self._folder(tuple(above))
        if folder is None:
            return NamedPlace(None)
        place = self.find_in(folder, name)
        if place.item is not None and place.item["type"] == "folder":
            self._remember(wanted, place.item["id"])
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

    def _folder(self, names: tuple[str, ...]) -> str | None:
        """The ID of a folder, from its nearest parent that is remembered."""
        identity, known = ROOT_ID, 0
        for end in range(len(names), 0, -1):
            if (chain := self._remembered(names[:end])) is not None:
                identity, known = chain[-1]["_id"], end
                break
        for end in range(known + 1, len(names) + 1):
            row = self._child(identity, names[end - 1])
            if row is None or row["name"] != names[end - 1] or row["kind"] != "folder":
                return None
            identity = row["_id"]
            self._remember(names[:end], identity)
        return identity

    def _remember(self, names: tuple[str, ...], identity: str) -> None:
        with self._lock:
            self._folders[names] = identity
            self._folders.move_to_end(names)
            if len(self._folders) > MAX_PATHS:
                self._folders.popitem(last=False)

    def _remembered(self, names: tuple[str, ...]) -> Chain | None:
        with self._lock:
            identity = self._folders.get(names)
        if identity is None:
            return None
        try:
            chain = self._graph.ancestors(identity)
        except NotFoundError:
            chain = []
        if (
            len(chain) == len(names) + 1
            and not is_hidden(chain)
            and all(
                row["name"] == name for row, name in zip(chain[1:], names, strict=True)
            )
        ):
            with self._lock:
                if names in self._folders:
                    self._folders.move_to_end(names)
            return chain
        with self._lock:
            self._folders.pop(names, None)
        return None

"""Copy files and folders in the catalog.

A copy is a new item that lists the same Telegram messages as its original. That is
safe because TGDrive never removes the messages of a file that is in the catalog; see
docs/adr/0008-copies-share-telegram-messages.md.

The ID of each copied item follows from the job and its original. A step that is
repeated after an interruption finds what it already added.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Collection, Iterable, Sequence
from typing import Any, NamedTuple

from tgdrive.core.errors import (
    InvalidPathError,
    NotDirectoryError,
    NotFoundError,
    RootMutationError,
)
from tgdrive.storage.catalog_common import (
    CatalogGraph,
    chain_path,
    ensure_visible,
    node_record,
)
from tgdrive.storage.catalog_session import CatalogSession
from tgdrive.storage.catalog_tree import CatalogTreeDomain
from tgdrive.storage.portable_catalog import PortableCatalog
from tgdrive.storage.store import ROOT_ID

PAGE_ITEMS = 500
# What belongs to the bytes of a file. Stars, links and activity stay behind.
_CONTENT = (
    "message_id",
    "size",
    "sha256",
    "checksums",
    "modified_at",
    "part_count",
    "parts",
    "thumbnail",
    "poster",
    "storyboard",
    "preview_failures",
)
_FIELDS = dict.fromkeys(
    ("parent_id", "name", "name_key", "kind", "trashed", *_CONTENT), 1
)

type Node = dict[str, Any]


class CopiedPage(NamedTuple):
    """One step through a folder: what it held, and where the next one begins."""

    folders: list[str]
    files: int
    after: list[str] | None


def copy_id(job: str, source: str) -> str:
    digest = hashlib.blake2b(f"tgdrive-copy:{job}:{source}".encode(), digest_size=16)
    return base64.urlsafe_b64encode(digest.digest()).decode().rstrip("=")


def _copied(job: str, source: Node, parent: str, name: str) -> Node:
    return PortableCatalog.node_document(
        copy_id(job, source["_id"]),
        parent,
        name,
        source["kind"],
        **{key: source[key] for key in _CONTENT if key in source},
    )


class CatalogCopyDomain:
    def __init__(
        self, session: CatalogSession, graph: CatalogGraph, tree: CatalogTreeDomain
    ) -> None:
        self._session = session
        self._graph = graph
        self._tree = tree

    def check(
        self, paths: Sequence[str], destination: str
    ) -> tuple[list[Node], dict[str, str]]:
        """The separate items of a selection, and the folder that receives them."""
        with self._session.transaction():
            *selection, target = self._graph.resolve_all([*paths, destination])
            parent, parent_path, parent_chain = target
            if parent["kind"] != "folder":
                raise NotDirectoryError("Destination must be a folder")
            for _, _, chain_nodes in (*selection, target):
                ensure_visible(chain_nodes)
            self._graph.ensure_mutable(parent_chain)
        nodes = {node["_id"]: node for node, _, _ in selection}
        if ROOT_ID in nodes:
            raise RootMutationError("The root folder cannot be copied")
        self._outside(nodes, parent_chain)
        for _, _, chain_nodes in selection:
            if any(row["_id"] in nodes for row in chain_nodes[:-1]):
                nodes.pop(chain_nodes[-1]["_id"], None)  # It comes with its folder.
        return list(nodes.values()), {"id": parent["_id"], "path": parent_path}

    @staticmethod
    def _outside(sources: Collection[str], chain_nodes: Iterable[Node]) -> None:
        if any(row["_id"] in sources for row in chain_nodes):
            raise InvalidPathError("A folder cannot be copied into itself")

    def files(self, identities: Sequence[str]) -> int:
        """How many files these items hold, without those that are in Trash."""
        with self._session.transaction():
            nodes = list(
                self._session.find(
                    "nodes",
                    {"_id": {"$in": list(identities)}},
                    {"_id": 1, "kind": 1, "size": 1},
                )
            )
            counted = self._tree.totals(nodes, skip=lambda row: row["trashed"])
        assert counted is not None
        return counted[0]

    def _open_folder(self, identity: str, roots: Collection[str]) -> list[Node]:
        """The chain of a folder that receives copies, checked again right now.

        It may have been moved into one of the copied items since the copy began.
        """
        if (chain_nodes := self._graph.chains({identity}).get(identity)) is None:
            raise NotFoundError("The destination folder no longer exists")
        ensure_visible(chain_nodes)
        self._outside(roots, chain_nodes)
        self._graph.ensure_mutable(chain_nodes)
        return chain_nodes

    def _insert(self, rows: Sequence[Node]) -> None:
        if rows:
            files = [row for row in rows if row["kind"] == "file"]
            self._tree._insert(
                list(rows),
                files=len(files),
                folders=len(rows) - len(files),
                total_bytes=sum(row["size"] for row in files),
            )

    def _named(self, job: str, sources: Sequence[tuple[Node, str]]) -> list[Node]:
        """New rows in these folders; a name that is taken there gets a number."""
        names = self._tree.available_names(
            [(parent, source["name"], source["kind"]) for source, parent in sources]
        )
        return [
            _copied(job, source, parent, name)
            for (source, parent), name in zip(sources, names, strict=True)
            if name is not None
        ]

    def add(
        self,
        job: str,
        identities: Sequence[str],
        parent: str,
        name: str | None = None,
        *,
        replace: bool = False,
        limit: int | None = None,
    ) -> list[dict[str, Any]] | None:
        """Copy these items into a folder in one change.

        With ``limit`` everything in them is copied too, or the answer is None and
        nothing is, if that is more. Without it a folder's copy starts out empty.
        ``name`` is for the copy of a single item. With ``replace`` the item that
        has it goes to Trash.
        """

        def change() -> list[dict[str, Any]] | None:
            chain_nodes = self._open_folder(parent, identities)
            chains = self._graph.chains(set(identities))
            for identity in identities:
                if identity not in chains:
                    raise NotFoundError("An item to copy no longer exists")
                ensure_visible(chains[identity])
            # With them, the copies that this job added before.
            copies = [copy_id(job, identity) for identity in identities]
            found = {
                row["_id"]: row
                for row in self._session.find(
                    "nodes", {"_id": {"$in": [*identities, *copies]}}
                )
            }
            sources = [found[identity] for identity in identities]
            if name is not None:
                sources = [source | {"name": name} for source in sources]
            missing = [
                (source, parent)
                for source, copied in zip(sources, copies, strict=True)
                if copied not in found
            ]
            if limit is not None and missing:
                walk = self._graph.walk(
                    [row["_id"] for row, _ in missing if row["kind"] == "folder"],
                    _FIELDS,
                    skip=lambda row: row["trashed"],
                )
                for row in walk:
                    if len(missing) >= limit:
                        return None
                    missing.append((row, copy_id(job, row["parent_id"])))
            added = self._named(job, missing)
            self._insert(added)
            path = chain_path(chain_nodes)
            if replace and limit is not None:
                assert name is not None
                [root] = identities
                return [self.finish(job, root, parent, name)]
            found |= {row["_id"]: row for row in added}
            return [
                node_record(found[copied], path.rstrip("/") + "/" + copied)
                for copied in copies
            ]

        return self._session.run(change)

    def finish(self, job: str, root: str, parent: str, name: str) -> dict[str, Any]:
        """Give a complete copy the name of the item that it replaces."""
        folder = "/" if parent == ROOT_ID else "/" + parent
        return self._tree.place("/" + copy_id(job, root), folder, name, replace=True)

    def add_page(
        self, job: str, folder: str, after: list[str] | None, roots: Collection[str]
    ) -> CopiedPage:
        """Copy the next items of a folder, whose own copy exists already.

        Items that this job copied before stay as they are.
        """

        def change() -> CopiedPage:
            source = self._graph.chains({folder}).get(folder)
            if source is None:
                raise NotFoundError("A folder was deleted while it was copied")
            # Permanent deletion empties folders in Trash step by step.
            ensure_visible(source)
            parent = copy_id(job, folder)
            self._open_folder(parent, roots)
            query: Node = {"parent_id": folder, "trashed": False}
            if after is not None:
                key, identity = after
                query["$or"] = [
                    {"name_key": {"$gt": key}},
                    {"name_key": key, "_id": {"$gt": identity}},
                ]
            page = list(
                self._session.find("nodes", query, _FIELDS)
                .sort([("name_key", 1), ("_id", 1)])
                .limit(PAGE_ITEMS)
            )
            copies = [copy_id(job, row["_id"]) for row in page]
            present = {
                row["_id"]
                for row in self._session.find(
                    "nodes", {"_id": {"$in": copies}}, {"_id": 1}
                )
            }
            self._insert(
                self._named(
                    job,
                    [
                        (row, parent)
                        for row, copied in zip(page, copies, strict=True)
                        if copied not in present
                    ],
                )
            )
            folders = [row["_id"] for row in page if row["kind"] == "folder"]
            last = page[-1] if len(page) == PAGE_ITEMS else None
            return CopiedPage(
                folders,
                len(page) - len(folders),
                [last["name_key"], last["_id"]] if last else None,
            )

        return self._session.run(change)

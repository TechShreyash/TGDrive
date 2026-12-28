"""Catalog tree mutations, idempotent uploads, folder preparation, and transfers."""

from __future__ import annotations

import copy
import hashlib
import hmac
import re
import secrets
from collections import defaultdict
from collections.abc import Collection, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from itertools import batched, chain, islice
from pathlib import Path
from typing import Any

from pymongo import DeleteMany, InsertOne, UpdateMany, UpdateOne

from tgdrive.core.errors import (
    DriveError,
    DuplicateNameError,
    InvalidPathError,
    NotDirectoryError,
    NotFileError,
    NotFoundError,
    RootMutationError,
    TrashedItemError,
    ValidationError,
)
from tgdrive.storage import store as _store_mod
from tgdrive.storage.catalog_common import (
    RECORD_RETENTION,
    CatalogGraph,
    Chain,
    activity_now,
    chain_path,
    ensure_visible,
    is_hidden,
    node_record,
)
from tgdrive.storage.catalog_session import CatalogSession, Statement
from tgdrive.storage.client_facts import client_facts
from tgdrive.storage.demo_files import DEMO_FILES_ID, DEMO_FILES_NAME
from tgdrive.storage.file_parts import (
    validate_parts,
    validate_poster,
    validate_preview_failures,
    validate_sha256,
    validate_storyboard,
    validate_thumbnail,
)
from tgdrive.storage.portable_catalog import PortableCatalog
from tgdrive.storage.store import (
    MAX_NAME_LENGTH,
    ROOT_ID,
    FolderTreeConflictError,
    FolderUploadDestinationError,
    _folder_manifest,
    _join_path,
    _manifest_json,
    _name_key,
    _normalize_name,
    _normalize_path,
    _parent_path,
    _strict_int,
    _validate_file_rename,
    _validate_id,
)

_UNSET: Any = object()
_FOLDER_NAMES = 256

# A change looks at this many items below a folder while other changes wait.
# With more, the totals follow later and links are found from their own list.
COUNTED_AT_ONCE = 5_000


class CatalogTreeDomain:
    """Tree mutations, sibling uniqueness, uploads, and location resolution."""

    def __init__(self, session: CatalogSession, graph: CatalogGraph):
        self._session = session
        self._graph = graph
        # Lets diagnostics name a destination without asking the database.
        self._folder_names: dict[str, str] = {}

    def recent_folder_name(self, identity: str) -> str | None:
        """The name of a folder that was used as a destination a short time ago."""
        return (
            "My Files"
            if identity in {"", ROOT_ID}
            else self._folder_names.get(identity)
        )

    def _remember_folder(self, identity: str, name: str) -> None:
        self._folder_names.pop(identity, None)
        self._folder_names[identity] = name
        # Another thread can change the names at the same time.
        with suppress(KeyError, RuntimeError):
            while len(self._folder_names) > _FOLDER_NAMES:
                del self._folder_names[next(iter(self._folder_names))]

    def unique_name(self, parent: str, name: str, exclude: str = "") -> bool:
        query: dict[str, Any] = {
            "parent_id": parent,
            "name_key": _name_key(name),
            "trashed": False,
        }
        if exclude:
            query["_id"] = {"$ne": exclude}
        return self._session.find_one("nodes", query, {"_id": 1}) is None

    def available_name(self, parent: str, name: str, kind: str) -> str:
        free = self.available_names([(parent, name, kind)])[0]
        assert free is not None
        return free

    def _taken(self, clauses: Sequence[dict[str, Any]]) -> dict[str, set[str]]:
        """Names in use that match these ``parent_id`` and ``name_key`` clauses."""
        taken: dict[str, set[str]] = defaultdict(set)
        for batch in batched(clauses, 200, strict=False):
            for row in self._session.find(
                "nodes",
                {"$or": [clause | {"trashed": False} for clause in batch]},
                {"parent_id": 1, "name_key": 1},
            ):
                taken[row["parent_id"]].add(row["name_key"])
        return taken

    def available_names(
        self, wanted: Sequence[tuple[str, str, str]], *, rename: bool = True
    ) -> list[str | None]:
        """A free name for each ``(parent, name, kind)``, in at most two queries.

        Items also avoid each other's names. The first item to ask for a free
        name gets it; the others are numbered, or ``None`` without ``rename``.
        """
        keys: dict[str, set[str]] = defaultdict(set)
        for parent, name, _ in wanted:
            keys[parent].add(_name_key(name))
        taken = self._taken(
            [
                {"parent_id": parent, "name_key": {"$in": sorted(names)}}
                for parent, names in keys.items()
            ]
        )
        result: list[str | None] = []
        for parent, name, _ in wanted:
            key = _name_key(name)
            free = key not in taken[parent]
            taken[parent].add(key)
            result.append(name if free else None)
        clashes = [index for index, name in enumerate(result) if name is None]
        if not clashes or not rename:
            return result

        def split(index: int) -> tuple[str, str, str]:
            parent, name, kind = wanted[index]
            suffix = Path(name).suffix if kind == "file" else ""
            return parent, name[: -len(suffix)] if suffix else name, suffix

        # One indexed query for every "stem (n)" sibling instead of a probe per n.
        prefixes = {
            (parent, _name_key(stem[: MAX_NAME_LENGTH - 12]))
            for parent, stem, _ in map(split, clashes)
        }
        numbered = self._taken(
            [
                {"parent_id": parent, "name_key": {"$regex": "^" + re.escape(prefix)}}
                for parent, prefix in sorted(prefixes)
            ]
        )
        for parent, names in numbered.items():
            taken[parent] |= names
        counters: dict[tuple[str, str, str], int] = {}
        for index in clashes:
            parent, stem, suffix = key = split(index)
            number = counters.get(key, 1)
            while True:
                label = f" ({number})"
                # A cut extension may end in whitespace, which names cannot.
                ending = suffix[: MAX_NAME_LENGTH - len(label) - 1].rstrip()
                value = (
                    stem[: MAX_NAME_LENGTH - len(label) - len(ending)] + label + ending
                )
                number += 1
                if _name_key(value) not in taken[parent]:
                    break
            counters[key] = number
            taken[parent].add(_name_key(value))
            result[index] = value
        return result

    def subtree_totals(self, identity: str) -> tuple[int, int, int]:
        """Files, folders and bytes under a node, including the node itself."""
        node = self._graph.get(identity)
        if node is None:
            raise NotFoundError("Catalog item is unavailable")
        counted = self.totals([node])
        assert counted is not None
        return counted

    def totals(
        self, nodes: Collection[dict[str, Any]], *, skip=None, limit: int | None = None
    ) -> tuple[int, int, int] | None:
        """Files, folders and bytes in these separate subtrees together.

        Totals count each item once, so a change to a visible folder must
        ``skip`` what was put in Trash separately: it was moved over then.
        The answer is None if there are more than ``limit`` items.
        """
        files = folders = size = 0
        below = self._graph.walk(
            [node["_id"] for node in nodes if node["kind"] == "folder"],
            {"_id": 1, "kind": 1, "size": 1, "trashed": 1},
            skip=skip,
        )
        for row in chain(nodes, below):
            if files + folders == limit:
                return None
            if row["kind"] == "file":
                files += 1
                size += row["size"]
            else:
                folders += 1
        return files, folders, size

    def revoke_under(self, nodes: Collection[dict[str, Any]]) -> list[tuple]:
        """Statements that revoke every link to these items and their contents.

        More links than fit one statement are revoked right away, in batches.
        """
        session, batch_size = self._session, self._graph.batch_size
        identities = [node["_id"] for node in nodes]
        folders = [node["_id"] for node in nodes if node["kind"] == "folder"]

        def revoke(query: dict[str, Any]) -> tuple[str, Statement]:
            return "shares", DeleteMany(query, namespace=session.namespace("shares"))

        if not folders:
            return [revoke({"node_id": {"$in": identities}})]
        # Usually there are few links, so ask where they are, not what is below.
        links = list(session.find("shares", {}, {"node_id": 1}).limit(batch_size + 1))
        if len(links) > batch_size:
            below = (row["_id"] for row in self._graph.walk(folders))
            found = list(islice(chain(identities, below), COUNTED_AT_ONCE + 1))
            if len(found) <= COUNTED_AT_ONCE:
                for batch in batched(found, batch_size, strict=False):
                    query = {"node_id": {"$in": list(batch)}}
                    session.change("shares", "delete_many", query)
                return []
            links = session.find("shares", {}, {"node_id": 1})
        selected = set(identities)
        removed: list[str] = []
        for batch in batched(links, batch_size, strict=False):
            chains = self._graph.chains({row["node_id"] for row in batch})
            removed += [
                row["_id"]
                for row in batch
                if any(
                    ancestor["_id"] in selected
                    for ancestor in chains.get(row["node_id"], ())
                )
            ]
        if len(removed) <= batch_size:
            return [revoke({"_id": {"$in": removed}})] if removed else []
        for batch in batched(removed, batch_size, strict=False):
            session.change("shares", "delete_many", {"_id": {"$in": list(batch)}})
        return []

    def ensure_demo_files(self) -> dict[str, Any]:
        return self._session.run(self._ensure_demo_files)

    def _ensure_demo_files(self) -> dict[str, Any]:
        node = self._graph.get(DEMO_FILES_ID)
        if node is not None:
            if node["kind"] != "folder":
                raise ValidationError(
                    "The reserved Demo Files identity is not a folder"
                )
            return node_record(node, self._graph.path(DEMO_FILES_ID))
        if not self.unique_name(ROOT_ID, DEMO_FILES_NAME):
            raise DuplicateNameError(
                "A different item named Demo Files already exists. "
                "Disable demo mode and rename that item before enabling it again."
            )
        self._graph.ensure_mutable(self._graph.resolve("/")[2])
        node = PortableCatalog.node_document(
            DEMO_FILES_ID, ROOT_ID, DEMO_FILES_NAME, "folder"
        )
        self._insert([node], folders=1)
        return node_record(node, "/" + DEMO_FILES_ID)

    def _insert(
        self,
        rows: list[dict[str, Any]],
        *others: tuple[str, dict],
        listed: bool = False,
        **counters: int,
    ) -> None:
        """Add new nodes, related records and their totals together."""
        self._session.apply(
            [
                (name, InsertOne(row, namespace=self._session.namespace(name)))
                for name, row in (*(("nodes", row) for row in rows), *others)
            ],
            nodes=(),  # A new ID was never remembered.
            listed=listed,
            **counters,
        )

    def transfer_location(
        self,
        operation_id: str | None,
        destination: str = "/",
        *,
        completed: bool = False,
    ) -> dict[str, Any]:
        """Resolve committed upload identities against current MongoDB state."""
        if operation_id is not None:
            _validate_id(operation_id)
        with self._session.transaction():
            operation = (
                self._session.find_one("operations", {"_id": operation_id})
                if operation_id is not None
                else None
            )
            if operation is not None:
                chain_nodes = self._graph.ancestors(operation["node_id"])
            elif completed:
                raise NotFoundError("Uploaded item is unavailable")
            else:
                parts, _ = _normalize_path(destination)
                chain_nodes = self._graph.ancestors(parts[-1] if parts else ROOT_ID)
            ensure_visible(chain_nodes)
            from tgdrive.transfers.transfer_locations import location_record

            return location_record(
                chain_nodes[-1],
                chain_path(chain_nodes),
                chain_nodes,
                stored=operation is not None,
            )

    def transfer_locations(self, requests: list[tuple[Any, Any, bool]]) -> list[Any]:
        """Resolve one response's locations from fresh, bounded catalog batches."""
        from tgdrive.transfers.transfer_locations import location_record

        batch_size = self._graph.batch_size
        result: list[Any] = []
        with self._session.transaction(snapshot=True):
            for start in range(0, len(requests), batch_size):
                batch = requests[start : start + batch_size]
                identities = {
                    identity for identity, _, _ in batch if identity is not None
                }
                for identity in identities:
                    _validate_id(identity)
                operations = (
                    {
                        row["_id"]: row["node_id"]
                        for row in self._session.find(
                            "operations",
                            {"_id": {"$in": sorted(identities)}},
                            {"_id": 1, "node_id": 1},
                        ).batch_size(batch_size)
                    }
                    if identities
                    else {}
                )
                targets: list[tuple[str, bool] | DriveError] = []
                for identity, destination, completed in batch:
                    try:
                        stored = identity in operations
                        if stored:
                            target = operations[identity]
                        elif completed:
                            raise NotFoundError("Uploaded item is unavailable")
                        else:
                            parts, _ = _normalize_path(destination)
                            target = parts[-1] if parts else ROOT_ID
                        _validate_id(target, allow_root=True)
                        targets.append((target, stored))
                    except DriveError as error:
                        targets.append(error.with_traceback(None))
                chains = self._graph.chains(
                    {target[0] for target in targets if isinstance(target, tuple)}
                )
                for target in targets:
                    if isinstance(target, DriveError):
                        result.append(target)
                        continue
                    identity, stored = target
                    try:
                        chain_nodes = chains.get(identity)
                        if chain_nodes is None:
                            raise NotFoundError("Item not found")
                        ensure_visible(chain_nodes)
                        result.append(
                            location_record(
                                chain_nodes[-1],
                                chain_path(chain_nodes),
                                chain_nodes,
                                stored=stored,
                            )
                        )
                    except DriveError as error:
                        result.append(error.with_traceback(None))
        return result

    def upload_destination(
        self, path: str, *, directory_id: str | None = None
    ) -> dict[str, str]:
        with self._session.transaction():
            if directory_id is not None:
                _validate_id(directory_id, allow_root=True)
                path = "/" if directory_id == ROOT_ID else "/" + directory_id
            node, resolved_path, chain_nodes = self._graph.resolve(path)
            if node["kind"] != "folder":
                raise NotDirectoryError("Upload destination must be a folder")
            ensure_visible(chain_nodes)
            self._graph.ensure_mutable(chain_nodes)
            self._remember_folder(node["_id"], node["name"])
            return {"id": node["_id"], "path": resolved_path}

    def add_file(
        self,
        parent_path: str,
        name: str,
        message_id: int,
        size: int,
        *,
        operation_id: str | None = None,
        keep_both: bool = False,
        parts: list[dict[str, Any]] | None = None,
        sha256: str | None = None,
        poster: dict[str, Any] | None = None,
        thumbnail: dict[str, Any] | None = None,
        storyboard: dict[str, Any] | None = None,
        preview_failures: dict[str, str] | None = None,
        identity: str | None = None,
        replaces: Sequence[str] = (),
        trashed: bool = False,
        modified_at: str | None = None,
        checksums: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Add a stored file. The last options serve WebDAV clients.

        ``modified_at`` is the file's own date, and ``checksums`` has the MD5 and
        SHA-1 of its content. ``identity`` is the ID that the client already knows.
        Files in ``replaces`` that still have this name and folder go to Trash in the
        same change. A file that the client has deleted meanwhile is added in Trash
        (``trashed``).
        """
        if type(keep_both) is not bool:
            raise ValidationError("keep_both must be a boolean")
        message_id = _strict_int(message_id, "message_id", 1)
        size = _strict_int(size, "size")
        sha256 = validate_sha256(sha256)
        if parts is not None:
            parts = validate_parts(parts, size=size, message_id=message_id)
        poster = validate_poster(poster, message_id=message_id, parts=parts)
        thumbnail = validate_thumbnail(
            thumbnail, message_id=message_id, parts=parts, poster=poster
        )
        storyboard = validate_storyboard(
            storyboard,
            message_id=message_id,
            parts=parts,
            poster=poster,
            thumbnail=thumbnail,
        )
        preview_failures = validate_preview_failures(preview_failures)
        return self._add_node(
            parent_path,
            name,
            message_id,
            size,
            operation_id,
            keep_both,
            parts,
            sha256,
            poster,
            thumbnail,
            storyboard,
            preview_failures,
            identity,
            replaces,
            trashed,
            client_facts({"modified_at": modified_at, "checksums": checksums}),
        )

    def set_modified(self, path: str, modified_at: str) -> None:
        """Keep the date that a client gives a file. Its bytes stay the same."""
        facts = client_facts({"modified_at": modified_at})
        if not facts:
            raise ValidationError("modified_at must be a date since 1970")

        def change() -> None:
            node, _, chain_nodes = self._graph.resolve(path)
            if node["kind"] != "file":
                raise NotFileError("Only files have a date of their own")
            ensure_visible(chain_nodes)
            self._graph.ensure_mutable(chain_nodes)
            if node.get("modified_at") != facts["modified_at"]:
                self._update(node["_id"], {"$set": facts}, listed=False)

        self._session.run(change)

    def set_file_previews(
        self,
        path: str,
        *,
        thumbnail: dict[str, Any] | None = _UNSET,
        poster: dict[str, Any] | None = _UNSET,
        storyboard: dict[str, Any] | None = _UNSET,
        preview_failures: dict[str, str] | None = _UNSET,
    ) -> dict[str, Any]:
        """Update sidecar preview pointers on a file without deleting old messages."""

        def change() -> dict[str, Any]:
            # Light nodes omit preview pointers, which would read here as removed.
            node, resolved_path, chain_nodes = self._graph.resolve(
                path, full=True, fresh=True
            )
            if node["kind"] != "file":
                raise NotFileError("Preview pointers apply only to files")
            self._graph.ensure_mutable(chain_nodes)
            next_poster = node.get("poster") if poster is _UNSET else poster
            next_thumbnail = node.get("thumbnail") if thumbnail is _UNSET else thumbnail
            next_storyboard = (
                node.get("storyboard") if storyboard is _UNSET else storyboard
            )
            next_failures = (
                node.get("preview_failures")
                if preview_failures is _UNSET
                else preview_failures
            )
            message_id = node["message_id"]
            parts = node.get("parts")
            next_poster = validate_poster(
                next_poster,
                message_id=message_id,
                parts=parts,
            )
            next_thumbnail = validate_thumbnail(
                next_thumbnail,
                message_id=message_id,
                parts=parts,
                poster=next_poster,
            )
            next_storyboard = validate_storyboard(
                next_storyboard,
                message_id=message_id,
                parts=parts,
                poster=next_poster,
                thumbnail=next_thumbnail,
            )
            next_failures = validate_preview_failures(next_failures)
            to_set: dict[str, Any] = {}
            to_unset: dict[str, str] = {}
            for key, value in (
                ("poster", next_poster),
                ("thumbnail", next_thumbnail),
                ("storyboard", next_storyboard),
                ("preview_failures", next_failures),
            ):
                if value is None:
                    to_unset[key] = ""
                    node.pop(key, None)
                else:
                    to_set[key] = value
                    node[key] = value
            update: dict[str, Any] = {}
            if to_set:
                update["$set"] = to_set
            if to_unset:
                update["$unset"] = to_unset
            if update:
                self._update(node["_id"], update, listed=False)
            return self._graph.file_record(node, resolved_path)

        return self._session.run(change)

    def _update(
        self, identity: str, update: dict[str, Any], *, listed: bool = True
    ) -> None:
        self._session.apply(
            [
                (
                    "nodes",
                    UpdateOne(
                        {"_id": identity},
                        update,
                        namespace=self._session.namespace("nodes"),
                    ),
                )
            ],
            nodes=[identity],
            listed=listed,
        )

    def create_folder(self, parent_path: str, name: str) -> dict[str, Any]:
        return self._add_node(parent_path, name, None)

    def _add_node(
        self,
        parent_path: str,
        name: str,
        message_id: int | None,
        size: int = 0,
        operation_id: str | None = None,
        keep_both: bool = False,
        parts: list[dict[str, Any]] | None = None,
        sha256: str | None = None,
        poster: dict[str, Any] | None = None,
        thumbnail: dict[str, Any] | None = None,
        storyboard: dict[str, Any] | None = None,
        preview_failures: dict[str, str] | None = None,
        new_identity: str | None = None,
        replaces: Sequence[str] = (),
        trashed: bool = False,
        facts: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        name = _normalize_name(name)
        if operation_id is not None:
            _validate_id(operation_id)
        if new_identity is not None:
            _validate_id(new_identity)

        def change() -> dict[str, Any]:
            if operation_id is not None:
                previous = self._session.find_one("operations", {"_id": operation_id})
                if previous is not None:
                    node = self._graph.get(previous["node_id"], full=True)
                    if node is None:
                        raise ValidationError(
                            "This operation's file was already deleted"
                        )
                    result = self._graph.file_record(
                        node, self._graph.path(node["_id"])
                    )
                    if (
                        node["message_id"] != message_id
                        or node["size"] != size
                        or result.get("parts") != parts
                        or result.get("sha256") != sha256
                        or result.get("poster") != poster
                        or result.get("thumbnail") != thumbnail
                        or result.get("storyboard") != storyboard
                        or result.get("preview_failures") != preview_failures
                    ):
                        raise ValidationError(
                            "Operation already committed different media"
                        )
                    return result
            parent, folder_path, chain_nodes = self._graph.resolve(parent_path)
            if parent["kind"] != "folder":
                raise NotDirectoryError("Destination must be a folder")
            ensure_visible(chain_nodes)
            self._graph.ensure_mutable(chain_nodes)
            kind = "folder" if message_id is None else "file"
            free_name = name
            if not trashed:  # Names in Trash can repeat.
                if replaces:
                    self._trash_replaced(replaces, parent["_id"], name)
                if keep_both:
                    free_name = self.available_name(parent["_id"], name, kind)
                elif not self.unique_name(parent["_id"], name):
                    raise DuplicateNameError("An item with this name already exists")
            identity = new_identity or secrets.token_urlsafe(16)
            row = PortableCatalog.node_document(
                identity,
                parent["_id"],
                free_name,
                kind,
                message_id=message_id,
                size=size,
                sha256=sha256,
                part_count=len(parts) if parts else 1,
                **(facts or {}),
            )
            if parts:
                row["parts"] = copy.deepcopy(parts)
            if poster:
                row["poster"] = copy.deepcopy(poster)
            if thumbnail:
                row["thumbnail"] = copy.deepcopy(thumbnail)
            if storyboard:
                row["storyboard"] = copy.deepcopy(storyboard)
            if preview_failures:
                row["preview_failures"] = copy.deepcopy(preview_failures)
            if trashed:
                row["trashed"] = True
            if kind == "file":
                row["active_at"] = activity_now()  # Shows in Recent.
            operation = (
                ()
                if operation_id is None
                else (
                    (
                        "operations",
                        {
                            "_id": operation_id,
                            "operation_id": operation_id,
                            "node_id": identity,
                        },
                    ),
                )
            )
            if trashed:
                self._insert(
                    [row],
                    *operation,
                    listed=True,
                    trashed_files=1,
                    trashed_bytes=size,
                )
            elif kind == "file":
                self._insert([row], *operation, files=1, total_bytes=size)
            else:
                self._insert([row], *operation, folders=1)
            path = _join_path(folder_path, identity)
            return (
                self._graph.file_record(row, path)
                if message_id is not None
                else node_record(row, path)
            )

        return self._session.run(change)

    def _trash_replaced(
        self, identities: Sequence[str], parent_id: str, name: str
    ) -> None:
        """Trash these files, unless the owner has moved or renamed them since."""
        found = self._session.find(
            "nodes",
            {
                "_id": {"$in": list(identities)},
                "parent_id": parent_id,
                "name_key": _name_key(name),
                "kind": "file",
                "trashed": False,
            },
            {"_id": 1},
        )
        if paths := ["/" + row["_id"] for row in found]:
            self._set_trashed(paths, True)

    def place(
        self, path: str, folder: str, name: str, *, replace: bool = False
    ) -> dict[str, Any]:
        """Move an item into a folder under exactly this name, in one change.

        With ``replace`` the item that has the name goes to Trash first. Unlike
        ``rename`` this allows another file extension, because programs save a
        temporary file and then give it its real name.
        """
        name = _normalize_name(name)

        def change() -> dict[str, Any]:
            moved, target = self._graph.resolve_all([path, folder])
            node, _, chain_nodes = moved
            parent, parent_path, parent_chain = target
            if node["_id"] == ROOT_ID:
                raise RootMutationError("The root folder cannot be moved")
            if parent["kind"] != "folder":
                raise NotDirectoryError("Destination must be a folder")
            ensure_visible(chain_nodes)
            ensure_visible(parent_chain)
            self._graph.ensure_mutable(chain_nodes, descendants=True)
            self._graph.ensure_mutable(parent_chain)
            if any(row["_id"] == node["_id"] for row in parent_chain):
                raise InvalidPathError("A folder cannot move into its subtree")
            taken = self._session.find_one(
                "nodes",
                {
                    "_id": {"$ne": node["_id"]},
                    "parent_id": parent["_id"],
                    "name_key": _name_key(name),
                    "trashed": False,
                },
                {"_id": 1},
            )
            if taken is not None:
                if not replace:
                    raise DuplicateNameError("An item with this name already exists")
                if any(row["_id"] == taken["_id"] for row in chain_nodes):
                    raise InvalidPathError("An item cannot replace its own folder")
                self._set_trashed(["/" + taken["_id"]], True)
            fields = PortableCatalog.name_fields(name, node["kind"])
            fields["parent_id"] = parent["_id"]
            self._update(node["_id"], {"$set": fields})
            node.update(fields)
            return node_record(node, _join_path(parent_path, node["_id"]))

        return self._session.run(change)

    def prepare_folder_tree(
        self, destination: str, root_name: str, folders: Any, client_request_id: str
    ) -> dict[str, Any]:
        manifest = _folder_manifest(destination, root_name, folders)
        request_id = _validate_id(client_request_id)
        if len(request_id) < 16:
            raise ValidationError(
                "Folder request id must contain at least 16 characters"
            )
        fingerprint = hashlib.sha256(_manifest_json(manifest).encode()).hexdigest()
        batch_size = self._graph.batch_size

        def change() -> dict[str, Any]:
            prior = self._session.find_one("preparations", {"_id": request_id})
            if prior:
                if not hmac.compare_digest(prior["fingerprint"], fingerprint):
                    raise FolderTreeConflictError("Folder request id was already used")
                result = prior["result"]
                mapping: dict[str, str] = {}
                try:
                    prepared = result["folders"].items()
                    current = self._graph.resolve_all(
                        ["/" + path.rsplit("/", 1)[-1] for _, path in prepared]
                    )
                    self._graph.ensure_mutable(*(row[2] for row in current))
                    for (relative, path), (node, current_path, chain_nodes) in zip(
                        prepared, current, strict=True
                    ):
                        ensure_visible(chain_nodes)
                        parent_id = _parent_path(path).rsplit("/", 1)[-1] or ROOT_ID
                        expected = (
                            relative.rsplit("/", 1)[-1]
                            if relative
                            else result["root"]["name"]
                        )
                        if (
                            node["kind"] != "folder"
                            or node["name"] != expected
                            or node["parent_id"] != parent_id
                        ):
                            raise ValidationError("Prepared folder changed")
                        mapping[relative] = current_path
                except (
                    NotFoundError,
                    NotDirectoryError,
                    ValidationError,
                    TrashedItemError,
                ):
                    raise FolderTreeConflictError(
                        "The prepared folder tree changed"
                    ) from None
                return {
                    "root": result["root"] | {"path": _parent_path(mapping[""])},
                    "folders": mapping,
                }
            parent = self.upload_destination(manifest["destination"])
            resolved_root_name = self.available_name(
                parent["id"], manifest["root_name"], "folder"
            )
            mapping, rows, root = {}, [], None
            for segments in [[], *manifest["folders"]]:
                parent_path = (
                    mapping["/".join(segments[:-1])] if segments else parent["path"]
                )
                parent_id = (
                    parent_path.rsplit("/", 1)[-1] if parent_path != "/" else ROOT_ID
                )
                identity = secrets.token_urlsafe(16)
                node = PortableCatalog.node_document(
                    identity,
                    parent_id,
                    segments[-1] if segments else resolved_root_name,
                    "folder",
                    folder_preparation_root_id=rows[0]["_id"] if rows else identity,
                )
                rows.append(node)
                mapping["/".join(segments)] = _join_path(parent_path, identity)
                if not segments:
                    root = node_record(node, mapping[""])
            result = {"root": root, "folders": mapping}
            preparation = {
                "_id": request_id,
                "request_id": request_id,
                "fingerprint": fingerprint,
                "manifest": manifest,
                "result": result,
                "created_at": _store_mod._utc_now(),
                "expire_at": datetime.now(UTC) + RECORD_RETENTION,
            }
            *earlier, last = range(0, len(rows), batch_size)
            for start in earlier:
                self._session.change(
                    "nodes",
                    "insert_many",
                    rows[start : start + batch_size],
                    nodes=(),
                    listed=False,
                )
            self._insert(rows[last:], ("preparations", preparation), folders=len(rows))
            return copy.deepcopy(result)

        return self._session.run(change)

    def bind_folder_upload(
        self, parent_path: str, metadata: dict[str, Any]
    ) -> tuple[dict[str, str], dict[str, Any]]:
        """Bind a new file receipt to its prepared folder and current parent."""
        root_parts, root_path = _normalize_path(metadata["root_path"])
        if not root_parts:
            raise FolderUploadDestinationError(
                "A folder upload requires a non-root folder"
            )
        root_id = root_parts[-1]
        parent_parts, parent_path = _normalize_path(parent_path)
        with self._session.transaction(snapshot=True):
            prepared = self._session.find_one(
                "preparations", {"_id": metadata["id"]}, {"result.root": 1}
            )
            if prepared is not None:
                root = prepared["result"]["root"]
                if root["id"] != root_id:
                    raise FolderUploadDestinationError(
                        "The folder upload does not match its prepared root"
                    )
                metadata = metadata | {
                    "name": root["name"],
                    "created_at": datetime.fromisoformat(
                        root["upload_date"]
                    ).timestamp(),
                }

            # The browser may still hold paths from before an ancestor moved.
            current_root = self.upload_destination(root_path, directory_id=root_id)
            parent = self.upload_destination(
                parent_path,
                directory_id=parent_parts[-1] if parent_parts else ROOT_ID,
            )
            root_path, parent_path = current_root["path"], parent["path"]
            if parent_path != root_path and not parent_path.startswith(root_path + "/"):
                raise FolderUploadDestinationError(
                    "The file is outside its folder upload"
                )
            if prepared is not None and parent["id"] != root_id:
                member = self._session.find_one(
                    "nodes", {"_id": parent["id"]}, {"folder_preparation_root_id": 1}
                )
                if (member or {}).get("folder_preparation_root_id") != root_id:
                    # Older or imported catalog rows can lack the fast membership check.
                    saved = self._session.find_one(
                        "preparations",
                        {"_id": metadata["id"]},
                        {"result.folders": 1},
                    )
                    assert saved is not None  # Same snapshot as the preparation above.
                    if not any(
                        path.rsplit("/", 1)[-1] == parent["id"]
                        for path in saved["result"]["folders"].values()
                    ):
                        raise FolderUploadDestinationError(
                            "The file is outside its prepared folder upload"
                        )
            return parent, metadata | {"root_path": root_path}

    def rename(self, path: str, new_name: str) -> dict[str, Any]:
        name = _normalize_name(new_name)

        def change() -> dict[str, Any]:
            node, resolved_path, chain_nodes = self._graph.resolve(path)
            if node["_id"] == ROOT_ID:
                raise RootMutationError("The root folder cannot be renamed")
            self._graph.ensure_demo_mutable(chain_nodes, descendants=True)
            self._graph.ensure_mutable(chain_nodes)
            if node["kind"] == "file":
                _validate_file_rename(node["name"], name)
            if not node["trashed"] and not self.unique_name(
                node["parent_id"], name, node["_id"]
            ):
                raise DuplicateNameError("An item with this name already exists")
            if node["name"] != name:
                names = PortableCatalog.name_fields(name, node["kind"])
                self._update(node["_id"], {"$set": names})
                node.update(names)
            return node_record(node, resolved_path)

        return self._session.run(change)

    def set_trashed(self, path: str, trashed: bool) -> dict[str, Any]:
        return self.set_trashed_many([path], trashed)[0]

    def set_trashed_many(
        self, paths: Sequence[str], trashed: bool
    ) -> list[dict[str, Any]]:
        """Trash or restore a selection together, whatever its size."""
        if type(trashed) is not bool:
            raise ValidationError("trashed must be a boolean")
        return self._session.run(lambda: self._set_trashed(paths, trashed))

    def _set_trashed(self, paths: Sequence[str], trashed: bool) -> list[dict[str, Any]]:
        selection = self._graph.resolve_all(paths)
        nodes = {node["_id"]: node for node, _, _ in selection}
        if ROOT_ID in nodes:
            raise RootMutationError("The root folder cannot be trashed")
        self._graph.ensure_mutable(*(row[2] for row in selection), descendants=True)
        changed = {key for key, node in nodes.items() if node["trashed"] != trashed}
        # The topmost changed items, whose contents become hidden or visible.
        tops: dict[str, dict[str, Any]] = {}
        for node, _, chain_nodes in selection:
            above = chain_nodes[:-1]
            if not trashed:
                # A folder may be restored together with the items inside it.
                ensure_visible([row for row in above if row["_id"] not in changed])
            if (
                node["_id"] in changed
                and changed.isdisjoint(row["_id"] for row in above)
                and not is_hidden(above)
            ):
                tops[node["_id"]] = node
        if changed:
            # In the selected order, which decides who keeps a contested name.
            self._save_trashed(
                [node for key, node in nodes.items() if key in changed], tops, trashed
            )
        return [node_record(nodes[node["_id"]], path) for node, path, _ in selection]

    def _save_trashed(
        self,
        changed: list[dict[str, Any]],
        tops: dict[str, dict[str, Any]],
        trashed: bool,
    ) -> None:
        identities = {node["_id"] for node in changed}

        def separate(row: dict[str, Any]) -> bool:
            # Trashed on its own, so it was and stays in Trash either way.
            return row["trashed"] and row["_id"] not in identities

        counted = self.totals(tops.values(), skip=separate, limit=COUNTED_AT_ONCE)
        sign = 1 if trashed else -1
        counters = {"totals_pending": 1}
        if counted is not None:
            files, folders, size = counted
            counters = {
                "files": -sign * files,
                "total_bytes": -sign * size,
                "folders": -sign * folders,
                "trashed_files": sign * files,
                "trashed_bytes": sign * size,
            }
        # Restoring an older catalog item must not revive any stale links.
        revoked = self.revoke_under(changed)
        names: Sequence[str | None] = (
            [node["name"] for node in changed]
            if trashed
            else self.available_names(
                [(node["parent_id"], node["name"], node["kind"]) for node in changed]
            )
        )
        # Only the selected items change; their contents are hidden through them.
        self._session.apply(
            [*self._place(changed, names, {"trashed": trashed}), *revoked],
            nodes=identities,
            listed=True,
            revisions=len(changed),
            **counters,
        )

    def _place(
        self,
        nodes: Sequence[dict[str, Any]],
        names: Sequence[str | None],
        fields: dict[str, Any],
    ) -> list[tuple[str, Statement]]:
        """Statements that set the same fields on each item, and its new name."""
        namespace = self._session.namespace("nodes")
        kept: list[str] = []
        statements: list[tuple[str, Statement]] = []
        for node, name in zip(nodes, names, strict=True):
            assert name is not None
            if name == node["name"]:
                kept.append(node["_id"])
            else:
                renamed = PortableCatalog.name_fields(name, node["kind"])
                statements.append(
                    (
                        "nodes",
                        UpdateOne(
                            {"_id": node["_id"]},
                            {"$set": fields | renamed},
                            namespace=namespace,
                        ),
                    )
                )
                node.update(renamed)
            node.update(fields)
        if kept:
            query = {"_id": {"$in": kept}}
            statements.append(
                ("nodes", UpdateMany(query, {"$set": fields}, namespace=namespace))
            )
        return statements

    def move(
        self, path: str, destination: str, *, conflict: str = "keep_both"
    ) -> dict[str, Any] | None:
        return self.move_many([path], destination, conflict=conflict)[0]

    def move_many(
        self, paths: Sequence[str], destination: str, *, conflict: str = "keep_both"
    ) -> list[dict[str, Any] | None]:
        """Move a selection together; ``None`` marks an item that was skipped."""
        if conflict not in {"keep_both", "skip"}:
            raise ValidationError("Invalid conflict policy")
        return self._session.run(
            lambda: self._move(paths, destination, rename=conflict == "keep_both")
        )

    def _move(
        self, paths: Sequence[str], destination: str, *, rename: bool
    ) -> list[dict[str, Any] | None]:
        *selection, target = self._graph.resolve_all([*paths, destination])
        parent, parent_path, parent_chain = target
        chains: list[Chain] = [chain_nodes for _, _, chain_nodes in selection]
        if any(node["_id"] == ROOT_ID for node, _, _ in selection):
            raise RootMutationError("The root folder cannot be moved")
        if parent["kind"] != "folder":
            raise NotDirectoryError("Destination must be a folder")
        for chain_nodes in (*chains, parent_chain):
            ensure_visible(chain_nodes)
        self._graph.ensure_mutable(*chains, descendants=True)
        self._graph.ensure_mutable(parent_chain)
        nodes = {node["_id"]: node for node, _, _ in selection}
        if any(row["_id"] in nodes for row in parent_chain):
            raise InvalidPathError("A folder cannot move into its subtree")
        paths_after = {node["_id"]: path for node, path, _ in selection}
        moving = [node for node in nodes.values() if node["parent_id"] != parent["_id"]]
        names = self.available_names(
            [(parent["_id"], node["name"], node["kind"]) for node in moving],
            rename=rename,
        )
        moved = [
            (node, name)
            for node, name in zip(moving, names, strict=True)
            if name is not None
        ]
        skipped = {
            node["_id"]
            for node, name in zip(moving, names, strict=True)
            if name is None
        }
        if moved:
            identities = [node["_id"] for node, _ in moved]
            self._session.apply(
                self._place(
                    [node for node, _ in moved],
                    [name for _, name in moved],
                    {"parent_id": parent["_id"]},
                ),
                nodes=identities,
                revisions=len(moved),
            )
            for identity in identities:
                paths_after[identity] = _join_path(parent_path, identity)
        return [
            None
            if node["_id"] in skipped
            else node_record(nodes[node["_id"]], paths_after[node["_id"]])
            for node, _, _ in selection
        ]

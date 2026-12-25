"""Catalog tree mutations, idempotent uploads, folder preparation, and transfers."""

from __future__ import annotations

import copy
import hashlib
import hmac
import re
import secrets
from contextlib import closing
from datetime import UTC, datetime
from itertools import batched, chain, islice
from pathlib import Path
from typing import Any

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
    activity_now,
    chain_path,
    ensure_visible,
    is_hidden,
    node_record,
)
from tgdrive.storage.catalog_session import CatalogSession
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


class CatalogTreeDomain:
    """Tree mutations, sibling uniqueness, uploads, and location resolution."""

    def __init__(self, session: CatalogSession, graph: CatalogGraph):
        self._session = session
        self._graph = graph

    def unique_name(self, parent: str, name: str, exclude: str = "") -> bool:
        query: dict[str, Any] = {
            "parent_id": parent,
            "name_key": _name_key(name),
            "trashed": False,
        }
        if exclude:
            query["_id"] = {"$ne": exclude}
        return self._session.find_one("nodes", query, {"_id": 1}) is None

    def available_name(
        self, parent: str, name: str, kind: str, exclude: str = ""
    ) -> str:
        if self.unique_name(parent, name, exclude):
            return name
        suffix = Path(name).suffix if kind == "file" else ""
        stem = name[: -len(suffix)] if suffix else name
        # One indexed query for every "stem (n)" sibling instead of a probe per n.
        prefix = _name_key(stem[: MAX_NAME_LENGTH - 12])
        query: dict[str, Any] = {
            "parent_id": parent,
            "trashed": False,
            "name_key": {"$regex": "^" + re.escape(prefix)},
        }
        if exclude:
            query["_id"] = {"$ne": exclude}
        taken = {
            row["name_key"]
            for row in self._session.find("nodes", query, {"name_key": 1})
        }
        index = 1
        while True:
            label = f" ({index})"
            # A cut extension may end in whitespace, which names cannot.
            ending = suffix[: MAX_NAME_LENGTH - len(label) - 1].rstrip()
            value = stem[: MAX_NAME_LENGTH - len(label) - len(ending)] + label + ending
            if _name_key(value) not in taken:
                return value
            index += 1

    def subtree_totals(self, identity: str) -> tuple[int, int, int]:
        """Files, folders and bytes under a node, including the node itself."""
        node = self._graph.get(identity)
        if node is None:
            raise NotFoundError("Catalog item is unavailable")
        files = int(node["kind"] == "file")
        folders = int(node["kind"] == "folder")
        size = node["size"] if files else 0
        if folders:
            for row in self._graph.walk(identity, {"_id": 1, "kind": 1, "size": 1}):
                if row["kind"] == "file":
                    files += 1
                    size += row["size"]
                else:
                    folders += 1
        return files, folders, size

    def revoke_under(self, identity: str) -> None:
        """Revoke subtree links without scanning a large unrelated share catalog."""
        batch_size = self._graph.batch_size
        with closing(self._graph.walk(identity)) as descendants:
            identities = chain((identity,), (row["_id"] for row in descendants))
            first = list(islice(identities, batch_size + 1))
            if len(first) > batch_size:
                with closing(
                    self._session.find("shares", {}, {"node_id": 1}).limit(
                        batch_size + 1
                    )
                ) as cursor:
                    shares = list(cursor)
                if len(shares) <= batch_size:
                    chains = self._graph.chains({row["node_id"] for row in shares})
                    removed = [
                        row["_id"]
                        for row in shares
                        if any(
                            ancestor["_id"] == identity
                            for ancestor in chains.get(row["node_id"], ())
                        )
                    ]
                    if removed:
                        self._session.db.shares.delete_many(
                            {"_id": {"$in": removed}}, session=self._session.session
                        )
                    return
            for batch in batched(chain(first, identities), batch_size, strict=False):
                self._session.db.shares.delete_many(
                    {"node_id": {"$in": list(batch)}}, session=self._session.session
                )

    def ensure_demo_files(self) -> dict[str, Any]:
        with self._session.transaction(write=True):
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
            self._session.db.nodes.insert_one(node, session=self._session.session)
            self._session.bump(folders=1)
            return node_record(node, "/" + DEMO_FILES_ID)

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
    ) -> dict[str, Any]:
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
        )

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
        with self._session.transaction(write=True):
            # Light nodes omit preview pointers, which would read here as removed.
            node, resolved_path, chain_nodes = self._graph.resolve(path, full=True)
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
                self._session.db.nodes.update_one(
                    {"_id": node["_id"]}, update, session=self._session.session
                )
                self._session.bump()
            return self._graph.file_record(node, resolved_path)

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
    ) -> dict[str, Any]:
        name = _normalize_name(name)
        if operation_id is not None:
            _validate_id(operation_id)
        with self._session.transaction(write=True):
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
            parent, parent_path, chain_nodes = self._graph.resolve(parent_path)
            if parent["kind"] != "folder":
                raise NotDirectoryError("Destination must be a folder")
            ensure_visible(chain_nodes)
            self._graph.ensure_mutable(chain_nodes)
            kind = "folder" if message_id is None else "file"
            if keep_both:
                name = self.available_name(parent["_id"], name, kind)
            elif not self.unique_name(parent["_id"], name):
                raise DuplicateNameError("An item with this name already exists")
            identity = secrets.token_urlsafe(16)
            row = PortableCatalog.node_document(
                identity,
                parent["_id"],
                name,
                kind,
                message_id=message_id,
                size=size,
                sha256=sha256,
                part_count=len(parts) if parts else 1,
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
            if kind == "file":
                row["active_at"] = activity_now()  # Shows in Recent.
            self._session.db.nodes.insert_one(row, session=self._session.session)
            if operation_id is not None:
                self._session.db.operations.insert_one(
                    {
                        "_id": operation_id,
                        "operation_id": operation_id,
                        "node_id": identity,
                    },
                    session=self._session.session,
                )
            if kind == "file":
                self._session.bump(files=1, total_bytes=size)
            else:
                self._session.bump(folders=1)
            path = _join_path(parent_path, identity)
            return (
                self._graph.file_record(row, path)
                if message_id is not None
                else node_record(row, path)
            )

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
        with self._session.transaction(write=True):
            prior = self._session.find_one("preparations", {"_id": request_id})
            if prior:
                if not hmac.compare_digest(prior["fingerprint"], fingerprint):
                    raise FolderTreeConflictError("Folder request id was already used")
                result = prior["result"]
                mapping: dict[str, str] = {}
                try:
                    for relative, path in result["folders"].items():
                        identity = path.rsplit("/", 1)[-1]
                        node, current_path, chain_nodes = self._graph.resolve(
                            "/" + identity
                        )
                        ensure_visible(chain_nodes)
                        self._graph.ensure_mutable(chain_nodes)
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
            for start in range(0, len(rows), batch_size):
                self._session.db.nodes.insert_many(
                    rows[start : start + batch_size], session=self._session.session
                )
            result = {"root": root, "folders": mapping}
            self._session.db.preparations.insert_one(
                {
                    "_id": request_id,
                    "request_id": request_id,
                    "fingerprint": fingerprint,
                    "manifest": manifest,
                    "result": result,
                    "created_at": _store_mod._utc_now(),
                    "expire_at": datetime.now(UTC) + RECORD_RETENTION,
                },
                session=self._session.session,
            )
            self._session.bump(folders=len(rows))
            return copy.deepcopy(result)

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
        with self._session.transaction(write=True):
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
                self._session.db.nodes.update_one(
                    {"_id": node["_id"]},
                    {"$set": names},
                    session=self._session.session,
                )
                node.update(names)
                self._session.bump()
            return node_record(node, resolved_path)

    def set_trashed(self, path: str, trashed: bool) -> dict[str, Any]:
        with self._session.transaction(write=True):
            return self._set_trashed(path, trashed)

    def set_trashed_many(self, paths: list[str], trashed: bool) -> list[dict[str, Any]]:
        with self._session.transaction(write=True):
            return [self._set_trashed(path, trashed) for path in paths]

    def _set_trashed(self, path: str, trashed: bool) -> dict[str, Any]:
        if type(trashed) is not bool:
            raise ValidationError("trashed must be a boolean")
        node, resolved_path, chain_nodes = self._graph.resolve(path)
        if node["_id"] == ROOT_ID:
            raise RootMutationError("The root folder cannot be trashed")
        self._graph.ensure_mutable(chain_nodes, descendants=True)
        if not trashed:
            ensure_visible(chain_nodes[:-1])
        if node["trashed"] != trashed:
            name = (
                node["name"]
                if trashed
                else self.available_name(
                    node["parent_id"], node["name"], node["kind"], node["_id"]
                )
            )
            # Only the selected item changes; descendants are hidden through it.
            names = PortableCatalog.name_fields(name, node["kind"])
            self._session.db.nodes.update_one(
                {"_id": node["_id"]},
                {"$set": {"trashed": trashed, **names}},
                session=self._session.session,
            )
            node.update(trashed=trashed, **names)
            counters: dict[str, int] = {}
            if not is_hidden(chain_nodes[:-1]):
                files, folders, size = self.subtree_totals(node["_id"])
                sign = 1 if trashed else -1
                counters = {
                    "files": -sign * files,
                    "total_bytes": -sign * size,
                    "folders": -sign * folders,
                    "trashed_files": sign * files,
                    "trashed_bytes": sign * size,
                }
            # Restoring an older catalog item must not revive any stale links.
            self.revoke_under(node["_id"])
            self._session.bump(**counters)
        return node_record(node, resolved_path)

    def move(
        self, path: str, destination: str, *, conflict: str = "keep_both"
    ) -> dict[str, Any] | None:
        with self._session.transaction(write=True):
            return self._move(path, destination, conflict=conflict)

    def move_many(
        self, paths: list[str], destination: str, *, conflict: str = "keep_both"
    ) -> list[dict[str, Any] | None]:
        with self._session.transaction(write=True):
            return [self._move(path, destination, conflict=conflict) for path in paths]

    def _move(
        self, path: str, destination: str, *, conflict: str = "keep_both"
    ) -> dict[str, Any] | None:
        if conflict not in {"keep_both", "skip"}:
            raise ValidationError("Invalid conflict policy")
        node, resolved_path, chain_nodes = self._graph.resolve(path)
        parent, resolved_dest, parent_chain = self._graph.resolve(destination)
        if node["_id"] == ROOT_ID:
            raise RootMutationError("The root folder cannot be moved")
        if parent["kind"] != "folder":
            raise NotDirectoryError("Destination must be a folder")
        ensure_visible(chain_nodes)
        ensure_visible(parent_chain)
        self._graph.ensure_mutable(chain_nodes, descendants=True)
        self._graph.ensure_mutable(parent_chain)
        if node["_id"] in {row["_id"] for row in parent_chain}:
            raise InvalidPathError("A folder cannot move into its subtree")
        if node["parent_id"] == parent["_id"]:
            return node_record(node, resolved_path)
        name = node["name"]
        if not self.unique_name(parent["_id"], name):
            if conflict == "skip":
                return None
            name = self.available_name(parent["_id"], name, node["kind"])
        names = PortableCatalog.name_fields(name, node["kind"])
        self._session.db.nodes.update_one(
            {"_id": node["_id"]},
            {"$set": {"parent_id": parent["_id"], **names}},
            session=self._session.session,
        )
        node.update(parent_id=parent["_id"], **names)
        self._session.bump()
        return node_record(node, _join_path(resolved_dest, node["_id"]))

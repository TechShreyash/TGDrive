"""Pure in-memory portable catalog validation and MongoDB record conversion."""

from __future__ import annotations

import copy
import hashlib
import re
import unicodedata
from typing import Any

from tgdrive.core.errors import (
    CorruptStoreError,
    UnsupportedSchemaError,
    ValidationError,
)
from tgdrive.storage import store as _store_mod
from tgdrive.storage.deletion_batches import (
    batched_count,
    is_unlisted,
    validate_batch,
)
from tgdrive.storage.store import (
    ROOT_ID,
    SCHEMA_VERSION,
    _FileNode,
    _fold,
    _folder_manifest,
    _FolderNode,
    _join_path,
    _manifest_json,
    _name_key,
    _normalize_name,
    _parse_node,
    _parse_one,
    _share_label,
    _strict_int,
    _tokens,
    _validate_channel_id,
    _validate_id,
    _validate_path,
    _validate_share_hashes,
    _validate_timestamp,
    _validate_tree,
)

CATALOG_TABLES = ("nodes", "shares", "operations", "deletions", "preparations")
COUNTER_FIELDS = ("files", "folders", "total_bytes", "trashed_files", "trashed_bytes")

# File type groups for listing filters; the web UI's chips use the same
# extension lists (website/src/shared/components.tsx FILE_ICON_GROUPS).
_GROUP_EXTENSIONS = {
    "media": "mp4 mkv webm mov avi wmv m4v 3gp ts png jpg jpeg gif webp avif heic svg",
    "audio": "mp3 wav ogg flac m4a",
    "docs": "pdf epub cbz cbr txt md doc docx csv xlsx xls ods ppt pptx odp",
}
_EXTENSION_GROUP = {
    extension: group
    for group, extensions in _GROUP_EXTENSIONS.items()
    for extension in extensions.split()
}
GROUPS = ("folder", "media", "docs", "audio", "other")


def node_group(name: str, kind: str) -> str:
    if kind == "folder":
        return "folder"
    return _EXTENSION_GROUP.get(name.rsplit(".", 1)[-1].lower(), "other")


def natural_name(name: str) -> str:
    """Length-prefix digit runs so lexicographic index order sorts numbers naturally."""

    def number(match: re.Match[str]) -> str:
        digits = "".join(str(unicodedata.decimal(char)) for char in match[0])
        digits = digits.lstrip("0") or "0"
        return f"0{len(digits):04d}{digits}"

    return re.sub(r"\d+", number, _fold(name))


def validate_share_password_hash(value: object) -> None:
    from argon2 import Type, extract_parameters
    from argon2.exceptions import InvalidHashError

    if not isinstance(value, str) or len(value) > 255:
        raise ValidationError("Invalid share password hash")
    try:
        parameters = extract_parameters(value)
    except (InvalidHashError, ValueError) as exc:
        raise ValidationError("Invalid share password hash") from exc
    if (
        parameters.type is not Type.ID
        or not 19456 <= parameters.memory_cost <= 65536
        or not 2 <= parameters.time_cost <= 4
        or not 1 <= parameters.parallelism <= 4
    ):
        raise ValidationError("Unsupported share password hash")


class PortableCatalog:
    """Pure in-memory validation and conversion for portable schema-5 catalogs."""

    @staticmethod
    def name_fields(name: str, kind: str) -> dict[str, Any]:
        return {
            "name": name,
            "name_key": _name_key(name),
            "natural_name": natural_name(name),
            "tokens": _tokens(name),
            "group": node_group(name, kind),
        }

    @staticmethod
    def node_document(
        identity: str, parent: str | None, name: str, kind: str, **values: Any
    ) -> dict[str, Any]:
        return {
            "_id": identity,
            "parent_id": parent,
            "name": name,
            "name_key": _name_key(name),
            "natural_name": natural_name(name),
            "tokens": _tokens(name) if parent is not None else [],
            "kind": kind,
            "group": node_group(name, kind),
            "trashed": False,
            "upload_date": _store_mod._utc_now(),
            "size": 0,
            "message_id": None,
            "part_count": 1,
            "sha256": None,
            **values,
        }

    @classmethod
    def mongo_nodes(cls, catalog: dict[str, Any]) -> list[dict[str, Any]]:
        """MongoDB node documents (with search keys) for a portable catalog."""
        stack: list[tuple[dict[str, Any], str | None]] = [(catalog["root"], None)]
        rows: list[dict[str, Any]] = []
        while stack:
            node, parent = stack.pop()
            values: dict[str, Any] = {
                key: copy.deepcopy(node[key])
                for key in (
                    "upload_date",
                    "trashed",
                    "starred",
                    "message_id",
                    "size",
                    "parts",
                    "sha256",
                    "poster",
                    "thumbnail",
                    "storyboard",
                    "preview_failures",
                )
                if key in node
            }
            values["part_count"] = len(node.get("parts") or [None])
            rows.append(
                cls.node_document(
                    node["id"], parent, node["name"], node["type"], **values
                )
            )
            if node["type"] == "folder":
                stack.extend((child, node["id"]) for child in node["children"].values())
        return rows

    @staticmethod
    def counters(catalog: dict[str, Any]) -> dict[str, int]:
        """Drive totals for a portable catalog: visible versus inside Trash."""
        totals: dict[str, int] = dict.fromkeys(COUNTER_FIELDS, 0)
        stack: list[tuple[dict[str, Any], bool]] = [(catalog["root"], False)]
        while stack:
            node, hidden = stack.pop()
            hidden = hidden or node["trashed"]
            if node["type"] == "file":
                totals["trashed_files" if hidden else "files"] += 1
                totals["trashed_bytes" if hidden else "total_bytes"] += node["size"]
            else:
                if node["id"] != ROOT_ID and not hidden:
                    totals["folders"] += 1
                stack.extend((child, hidden) for child in node["children"].values())
        return totals

    @staticmethod
    def strip_deletion(row: dict[str, Any]) -> dict[str, Any]:
        return copy.deepcopy(
            {k: v for k, v in row.items() if k not in {"_id", "expire_at"}}
        )

    @staticmethod
    def validate_node(node: object) -> _FileNode | _FolderNode:
        parsed, _ = _parse_one(node)
        return parsed

    @staticmethod
    def portable_node(row: dict[str, Any]) -> dict[str, Any]:
        """Derive one portable catalog node from a MongoDB node document."""
        from tgdrive.storage.reader_progress import validate_progress_state

        validate_progress_state(row)
        identity = row["_id"]
        if row.get("id", identity) != identity or row.get("name_key") != _name_key(
            row["name"]
        ):
            raise CorruptStoreError("Catalog node identity or index is invalid")
        starred = row.get("starred", False)
        if type(starred) is not bool:
            raise ValidationError("starred must be a boolean")
        value: dict[str, Any] = {
            "id": identity,
            "name": row["name"],
            "type": row["kind"],
            "upload_date": row["upload_date"],
            "trashed": row["trashed"],
            "share_hashes": [],
        }
        if starred:
            value["starred"] = True
        if row["kind"] == "file":
            value.update(message_id=row["message_id"], size=row["size"])
            parts, checksum = row.get("parts"), row.get("sha256")
            if parts is not None:
                value["parts"] = parts
            if checksum is not None:
                value["sha256"] = checksum
            if row.get("poster") is not None:
                value["poster"] = row["poster"]
            if row.get("thumbnail") is not None:
                value["thumbnail"] = row["thumbnail"]
            if row.get("storyboard") is not None:
                value["storyboard"] = row["storyboard"]
            if row.get("preview_failures") is not None:
                value["preview_failures"] = row["preview_failures"]
        else:
            value["children"] = {}
        return value

    @classmethod
    def portable_deletions(cls, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        headers: dict[str, dict[str, Any]] = {}
        batches: dict[str, list[dict[str, Any]]] = {}
        # Nothing of these is removed or completely listed yet, so a copy of the
        # catalog holds the whole item in Trash instead.
        unlisted = {row["_id"] for row in rows if is_unlisted(row)}
        for row in rows:
            if row.get("intent_id", row["_id"]) in unlisted:
                continue
            if "intent_id" in row:
                batch = validate_batch(row)
                batches.setdefault(batch["intent_id"], []).append(batch)
            else:
                identity = row["id"]
                if row["_id"] != identity or identity in headers:
                    raise ValidationError("Invalid deletion identity")
                headers[identity] = cls.strip_deletion(row)
        for identity, header in headers.items():
            count = batched_count(header)
            if count is None:
                continue
            del header["message_count"]
            parts = batches.pop(identity, [])
            for field in ("message_ids", "pending_message_ids"):
                header[field] = sorted(value for part in parts for value in part[field])
            if len(header["message_ids"]) != count:
                raise ValidationError("Deletion batch count does not match")
        if batches:
            raise ValidationError("Deletion batch has no matching intent")
        return list(headers.values())

    @classmethod
    def from_records(
        cls,
        metadata: dict[str, Any] | None,
        nodes: list[dict[str, Any]],
        shares: list[dict[str, Any]],
        operations: list[dict[str, Any]],
        deletions: list[dict[str, Any]],
        preparations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Portable schema-5 catalog from raw rows; also validates their shape."""
        if metadata is None:
            raise CorruptStoreError("MongoDB catalog metadata is missing")
        try:
            portable: dict[str, dict[str, Any]] = {}
            parents: dict[str, str | None] = {}
            for row in nodes:
                value = cls.portable_node(row)
                for field in (
                    "parts",
                    "poster",
                    "thumbnail",
                    "storyboard",
                    "preview_failures",
                ):
                    if field in value:
                        value[field] = copy.deepcopy(value[field])
                key = value["id"]
                portable[key] = value
                parents[key] = row["parent_id"]
            if ROOT_ID not in portable or parents[ROOT_ID] is not None:
                raise CorruptStoreError("MongoDB catalog root is missing")
            for row in shares:
                portable[row["node_id"]]["share_hashes"].append(row["token_hash"])
            for key, parent in parents.items():
                if parent is not None:
                    folder = portable.get(parent)
                    if folder is None or folder["type"] != "folder":
                        raise CorruptStoreError("Invalid catalog parent")
                    folder["children"][key] = portable[key]
            result: dict[str, Any] = {
                "schema_version": SCHEMA_VERSION,
                "drive_id": metadata["drive_id"],
                "revision": metadata["revision"],
                "backed_up_revision": metadata["revision"],
                "root": portable[ROOT_ID],
                "shares": [
                    {k: v for k, v in row.items() if k not in {"_id", "expire_at"}}
                    for row in shares
                ],
                "operations": [
                    {k: v for k, v in row.items() if k not in {"_id", "expire_at"}}
                    for row in operations
                ],
                "deletions": cls.portable_deletions(deletions),
            }
            if metadata.get("storage_channel_id") is not None:
                result["storage_channel_id"] = metadata["storage_channel_id"]
            if preparations:
                result["folder_preparations"] = [
                    {
                        k: copy.deepcopy(v)
                        for k, v in row.items()
                        if k not in {"_id", "expire_at"}
                    }
                    for row in preparations
                ]
        except (KeyError, TypeError, AttributeError) as error:
            raise CorruptStoreError("Catalog contains a malformed record") from error
        cls.validate_payload(result)
        if cls._count(result["root"]) != len(portable):
            raise CorruptStoreError(
                "Catalog contains unreachable nodes or invalid roots"
            )
        return result

    @staticmethod
    def _count(root: dict[str, Any]) -> int:
        total, pending = 0, [root]
        while pending:
            node = pending.pop()
            total += 1
            if node["type"] == "folder":
                pending.extend(node["children"].values())
        return total

    @staticmethod
    def validate_snapshot_metadata(metadata: dict[str, Any]) -> None:
        if (
            metadata.get("_id") != "catalog"
            or type(metadata.get("schema_version")) is not int
            or metadata["schema_version"] != SCHEMA_VERSION
            or type(metadata.get("generation")) is not int
            or metadata["generation"] < 0
            or type(metadata.get("revision")) is not int
        ):
            raise ValidationError("Archive catalog metadata is invalid")
        _validate_id(metadata["drive_id"])
        _strict_int(metadata["revision"], "revision", 1)

    @classmethod
    def validate_snapshot_records(
        cls, records: dict[str, list[dict[str, Any]]]
    ) -> dict[str, Any]:
        """Validate archived records and return their portable catalog without I/O."""
        catalogs = records["catalog"]
        if len(catalogs) != 1:
            raise CorruptStoreError("Archive catalog metadata is invalid")
        metadata = catalogs[0]
        try:
            cls.validate_snapshot_metadata(metadata)
        except ValidationError as error:
            raise CorruptStoreError("Archive catalog metadata is invalid") from error
        return cls.from_records(metadata, *(records[name] for name in CATALOG_TABLES))

    @classmethod
    def validate_payload(cls, payload: object) -> tuple[_FolderNode, dict[str, Any]]:
        try:
            if not isinstance(payload, dict):
                raise ValidationError("top-level metadata must be an object")
            required = {
                "backed_up_revision",
                "revision",
                "root",
                "schema_version",
                "drive_id",
                "shares",
            }
            optional = {
                "deletions",
                "operations",
                "folder_preparations",
                "storage_channel_id",
            }
            if not required <= set(payload) or set(payload) - required - optional:
                raise ValidationError(
                    "top-level metadata has missing or unknown fields"
                )
            version = payload["schema_version"]
            if type(version) is not int or version != SCHEMA_VERSION:
                raise UnsupportedSchemaError(f"unsupported metadata schema {version}")
            _validate_id(payload["drive_id"])
            if "storage_channel_id" in payload:
                _validate_channel_id(payload["storage_channel_id"])
            revision = _strict_int(payload["revision"], "revision", 1)
            backed_up = _strict_int(payload["backed_up_revision"], "backed_up_revision")
            if backed_up > revision:
                raise ValidationError("backed_up_revision cannot exceed revision")
            root = _parse_node(payload["root"])
            if not isinstance(root, _FolderNode):
                raise ValidationError("root node must be a folder")
            _validate_tree(root)
            cls._validate_records(root, payload)
            return root, payload
        except UnsupportedSchemaError:
            raise
        except (ValidationError, TypeError) as exc:
            raise CorruptStoreError(f"metadata validation failed: {exc}") from exc

    @classmethod
    def _validate_records(cls, root: _FolderNode, payload: dict[str, Any]) -> None:
        """Check recovery records against the tree without opening a database."""
        nodes: dict[str, _FileNode | _FolderNode] = {}
        parents: dict[str, str | None] = {}
        expected_hashes: dict[str, str] = {}
        stack: list[tuple[_FileNode | _FolderNode, str | None]] = [(root, None)]
        while stack:
            node, parent = stack.pop()
            nodes[node.id], parents[node.id] = node, parent
            expected_hashes.update((value, node.id) for value in node.share_hashes)
            if isinstance(node, _FolderNode):
                stack.extend((child, node.id) for child in node.children.values())

        shares = payload["shares"]
        if not isinstance(shares, list):
            raise ValidationError("shares must be a list")
        actual_hashes: dict[str, str] = {}
        share_ids: set[str] = set()
        for raw in shares:
            share = cls.validate_share_record(raw)
            if share["id"] in share_ids or share["token_hash"] in actual_hashes:
                raise ValidationError("duplicate share identity or credential")
            share_ids.add(share["id"])
            actual_hashes[share["token_hash"]] = share["node_id"]
        if actual_hashes != expected_hashes:
            raise ValidationError("share records do not match node credentials")

        operations = payload.get("operations", [])
        if not isinstance(operations, list):
            raise ValidationError("operations must be a list")
        operation_ids: set[str] = set()
        operation_nodes: set[str] = set()
        for operation in operations:
            if not isinstance(operation, dict) or set(operation) != {
                "operation_id",
                "node_id",
            }:
                raise ValidationError("invalid file operation")
            identity = _validate_id(operation["operation_id"])
            node_id = _validate_id(operation["node_id"])
            if identity in operation_ids or node_id in operation_nodes:
                raise ValidationError("duplicate file operation")
            operation_ids.add(identity)
            operation_nodes.add(node_id)
            if node_id in nodes and not isinstance(nodes[node_id], _FileNode):
                raise ValidationError("file operation must reference a file")

        deletions = payload.get("deletions", [])
        if not isinstance(deletions, list):
            raise ValidationError("deletions must be a list")
        deletion_ids: set[str] = set()
        active_roots: set[str] = set()
        for raw in deletions:
            intent = cls.validate_deletion_record(raw)
            if intent["id"] in deletion_ids:
                raise ValidationError("duplicate deletion identity")
            deletion_ids.add(intent["id"])
            target = nodes.get(intent["root_id"])
            if intent["state"] == "completed":
                if target is not None:
                    raise ValidationError("completed deletion still has a live root")
                continue
            if target is None or not target.trashed or target.id in active_roots:
                raise ValidationError("invalid active deletion root")
            active_roots.add(target.id)
            ancestry, parent = [target.id], parents[target.id]
            while parent != ROOT_ID:
                if parent is None or nodes[parent].trashed:
                    raise ValidationError("deletion root has invalid ancestry")
                ancestry.append(parent)
                parent = parents[parent]
            if "/" + "/".join(reversed(ancestry)) != intent["path"]:
                raise ValidationError("deletion root has invalid ancestry")
            messages: set[int] = set()
            pending: list[_FileNode | _FolderNode] = [target]
            while pending:
                current = pending.pop()
                if isinstance(current, _FolderNode):
                    pending.extend(current.children.values())
                else:
                    messages.add(current.message_id)
                    messages.update(part["message_id"] for part in current.parts or [])
                    if current.poster:
                        messages.add(current.poster["message_id"])
                    if current.thumbnail:
                        messages.add(current.thumbnail["message_id"])
                    if current.storyboard:
                        messages.add(current.storyboard["message_id"])
            if messages != set(intent["message_ids"]):
                raise ValidationError(
                    "deletion references do not match retained subtree"
                )
        for identity in active_roots:
            parent = parents[identity]
            while parent is not None:
                if parent in active_roots:
                    raise ValidationError("overlapping active deletion roots")
                parent = parents[parent]

        preparations = payload.get("folder_preparations", [])
        if not isinstance(preparations, list):
            raise ValidationError("folder_preparations must be a list")
        preparation_ids: set[str] = set()
        for preparation in preparations:
            cls.validate_folder_preparation(preparation)
            if preparation["request_id"] in preparation_ids:
                raise ValidationError("duplicate folder preparation")
            preparation_ids.add(preparation["request_id"])

    @staticmethod
    def validate_share_record(share: object) -> dict[str, Any]:
        if not isinstance(share, dict) or set(share) - {
            "label",
            "password_hash",
            "open_count",
            "opens_since",
        } != {
            "id",
            "node_id",
            "token_hash",
            "created_at",
            "expires_at",
        }:
            raise ValidationError("invalid share record")
        _validate_id(share["id"])
        _validate_id(share["node_id"], allow_root=True)
        _validate_share_hashes([share["token_hash"]])
        if "password_hash" in share:
            validate_share_password_hash(share["password_hash"])
        if "open_count" in share:
            _strict_int(share["open_count"], "share open count")
        if "opens_since" in share:
            _validate_timestamp(share["opens_since"])
        created = _validate_timestamp(share["created_at"])
        expiry = (
            _validate_timestamp(share["expires_at"])
            if share["expires_at"] is not None
            else None
        )
        if expiry is not None and expiry <= created:
            raise ValidationError("invalid share expiry")
        return dict(
            share,
            created_at=created,
            expires_at=expiry,
            label=_share_label(share.get("label", "")),
        )

    @staticmethod
    def validate_deletion_record(intent: object) -> dict[str, Any]:
        keys = {
            "id",
            "root_id",
            "path",
            "channel_id",
            "state",
            "created_at",
            "error",
            "message_ids",
            "pending_message_ids",
        }
        if not isinstance(intent, dict) or set(intent) != keys:
            raise ValidationError("invalid deletion intent")
        _validate_id(intent["id"])
        _validate_id(intent["root_id"])
        _validate_path(intent["path"])
        created = _validate_timestamp(intent["created_at"])
        if intent["state"] not in {"pending", "failed", "completed"}:
            raise ValidationError("invalid deletion state")
        if intent["channel_id"] is not None and (
            type(intent["channel_id"]) is not int or intent["channel_id"] == 0
        ):
            raise ValidationError("invalid deletion channel")
        if intent["error"] is not None and (
            not isinstance(intent["error"], str) or len(intent["error"]) > 500
        ):
            raise ValidationError("invalid deletion error")
        if not isinstance(intent["message_ids"], list) or not isinstance(
            intent["pending_message_ids"], list
        ):
            raise ValidationError("invalid deletion message list")
        messages = {
            _strict_int(value, "message_id", 1) for value in intent["message_ids"]
        }
        pending = {
            _strict_int(value, "message_id", 1)
            for value in intent["pending_message_ids"]
        }
        if not pending <= messages or len(messages) != len(intent["message_ids"]):
            raise ValidationError("invalid deletion confirmations")
        if intent["state"] == "completed" and pending:
            raise ValidationError("completed deletion has pending messages")
        return dict(intent, created_at=created)

    @staticmethod
    def validate_folder_preparation(record: object) -> dict[str, Any]:
        if not isinstance(record, dict) or set(record) != {
            "request_id",
            "fingerprint",
            "manifest",
            "result",
            "created_at",
        }:
            raise ValidationError("invalid folder preparation")
        request_id = _validate_id(record["request_id"])
        if len(request_id) < 16:
            raise ValidationError(
                "folder request id must contain at least 16 characters"
            )
        manifest = record["manifest"]
        if not isinstance(manifest, dict) or set(manifest) != {
            "destination",
            "root_name",
            "folders",
        }:
            raise ValidationError("invalid folder preparation manifest")
        normalized = _folder_manifest(**manifest)
        if normalized != manifest:
            raise ValidationError("folder preparation manifest is not canonical")
        encoded = _manifest_json(normalized)
        fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
        if record["fingerprint"] != fingerprint:
            raise ValidationError("folder preparation fingerprint does not match")
        result = record["result"]
        if not isinstance(result, dict) or set(result) != {"root", "folders"}:
            raise ValidationError("invalid folder preparation result")
        root = result["root"]
        if not isinstance(root, dict) or set(root) != {
            "id",
            "name",
            "path",
            "size",
            "type",
            "upload_date",
        }:
            raise ValidationError("invalid prepared root")
        _validate_id(root["id"])
        parent = _validate_path(root["path"])
        if (
            _normalize_name(root["name"]) != root["name"]
            or parent != root["path"]
            or normalized["destination"]
            not in {parent, "/" + parent.rsplit("/", 1)[-1]}
            or type(root["size"]) is not int
            or root["size"] != 0
            or root["type"] != "folder"
        ):
            raise ValidationError("invalid prepared root fields")
        _validate_timestamp(root["upload_date"])
        mapping = result["folders"]
        expected = {"", *("/".join(path) for path in normalized["folders"])}
        if not isinstance(mapping, dict) or set(mapping) != expected:
            raise ValidationError("prepared folder map does not match manifest")
        if mapping[""] != _join_path(root["path"], root["id"]):
            raise ValidationError("prepared root path does not match")
        ids = {root["id"]}
        for segments in normalized["folders"]:
            relative = "/".join(segments)
            full_path = _validate_path(mapping[relative])
            parent = mapping["/".join(segments[:-1])]
            separator = full_path.rfind("/")
            identity = full_path[separator + 1 :]
            if (
                not identity
                or full_path != mapping[relative]
                or separator != (0 if parent == "/" else len(parent))
                or not full_path.startswith(parent)
                or identity in ids
            ):
                raise ValidationError("invalid prepared folder ancestry")
            ids.add(identity)
        _validate_timestamp(record["created_at"])
        return record

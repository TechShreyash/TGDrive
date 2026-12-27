"""Shared cursor codecs, ancestry lookups, and node helpers for catalog domains."""

from __future__ import annotations

import base64
import copy
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from tgdrive.core.errors import (
    CorruptStoreError,
    NotDirectoryError,
    NotFoundError,
    TrashedItemError,
    ValidationError,
)
from tgdrive.storage.catalog_session import CatalogSession
from tgdrive.storage.demo_files import DEMO_FILES_ID, check_ids, restricted_writes
from tgdrive.storage.store import (
    MAX_NAME_LENGTH,
    ROOT_ID,
    _normalize_path,
    _parent_path,
    _validate_id,
    _validate_timestamp,
)

LIGHT_NODE_PROJECTION = {
    "parts": 0,
    "poster": 0,
    # The checksum stays: it versions the thumbnail's address in a listing.
    "thumbnail.message_id": 0,
    "thumbnail.document_id": 0,
    "thumbnail.size": 0,
    "thumbnail.nonce": 0,
    "storyboard": 0,
    "preview_failures": 0,
    "tokens": 0,
}
BATCH_SIZE = 1000
RECORD_RETENTION = timedelta(days=7)
# 255 characters, up to three case-folded characters each and JSON escapes.
MAX_CURSOR_LENGTH = 16384


def encode_cursor(kind: str, position: tuple[Any, ...]) -> str:
    raw = json.dumps([kind, *position], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(
    value: object, sort: str, *, max_length: int = MAX_CURSOR_LENGTH
) -> tuple[Any, ...]:
    """Validate a client cursor; its values reach MongoDB queries."""
    try:
        if not isinstance(value, str) or len(value) > max_length:
            raise ValueError
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        decoded = json.loads(raw)
        if not isinstance(decoded, list):
            raise ValueError
    except ValueError, TypeError:
        raise ValidationError("Invalid cursor") from None

    if sort == "recent":
        if len(decoded) != 3 or decoded[0] != "recent":
            raise ValidationError("Invalid cursor")
        _, stamp, identity = decoded
        if type(stamp) is not str or type(identity) is not str:
            raise ValidationError("Invalid cursor")
        try:
            moment = datetime.fromisoformat(stamp)
        except ValueError, TypeError:
            raise ValidationError("Invalid cursor") from None
        _validate_id(identity)
        return moment, identity

    if len(decoded) != 4:
        raise ValidationError("Invalid cursor")
    cursor_sort, kind, key, identity = decoded
    expected = int if sort == "size" else str
    if (
        cursor_sort != sort
        or type(kind) is not str
        or kind not in {"folder", "file"}
        or type(key) is not expected
        or type(identity) is not str
    ):
        raise ValidationError("Invalid cursor")
    _validate_id(identity)
    if isinstance(key, int):
        if not 0 <= key < 2**63:
            raise ValidationError("Invalid cursor size")
    else:
        if sort in {"name", "starred", "trash"} and len(key) > 3 * MAX_NAME_LENGTH:
            raise ValidationError("Invalid cursor name")
        if sort == "type":
            _validate_id(key)
        if sort in {"date", "shares"}:
            try:
                _validate_timestamp(key)
            except OverflowError:
                raise ValidationError("Invalid cursor date") from None
    return kind, key, identity


def activity_now() -> datetime:
    # MongoDB keeps dates to the millisecond; match it so values round-trip.
    now = datetime.now(UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def expiry_date(timestamp: str) -> datetime:
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00"))


def chain_path(chain: list[dict[str, Any]]) -> str:
    return "/" + "/".join(row["_id"] for row in chain[1:])


def is_hidden(chain: list[dict[str, Any]]) -> bool:
    return any(row["trashed"] for row in chain)


def ensure_visible(chain: list[dict[str, Any]], include_trashed: bool = False) -> None:
    if not include_trashed and is_hidden(chain):
        raise TrashedItemError("item or one of its ancestors is trashed")


def node_record(
    row: dict[str, Any], full_path: str, *, message: bool = False
) -> dict[str, Any]:
    result = dict(
        id=row["_id"],
        name=row["name"],
        path=_parent_path(full_path),
        size=row["size"],
        type=row["kind"],
        upload_date=row["upload_date"],
    )
    if row.get("starred"):
        result["starred"] = True
    if row["kind"] == "file":
        result["part_count"] = row["part_count"]
        if row.get("thumbnail"):
            result["thumbnail_version"] = row["thumbnail"]["sha256"][:16]
    if message:
        result["message_id"] = row["message_id"]
        if row.get("sha256") is not None:
            result["sha256"] = row["sha256"]
    return result


class CatalogGraph:
    """Ancestry lookups, subtree walks, and mutation guards over MongoDB nodes."""

    def __init__(self, catalog_session: CatalogSession, batch_size: int | None = None):
        self._session = catalog_session
        self._batch_size = batch_size

    @property
    def batch_size(self) -> int:
        return BATCH_SIZE if self._batch_size is None else self._batch_size

    @batch_size.setter
    def batch_size(self, value: int) -> None:
        self._batch_size = value

    def get(self, identity: str, *, full: bool = False) -> dict[str, Any] | None:
        return self._session.find_one(
            "nodes", {"_id": identity}, None if full else LIGHT_NODE_PROJECTION
        )

    def _lookup_chains(
        self,
        match: dict[str, Any],
        *,
        full: bool = False,
        batch_projection: bool = False,
        share_hash: str | None = None,
    ) -> list[list[dict[str, Any]]]:
        if batch_projection:
            project: dict[str, Any] = {
                "_id": 1,
                "parent_id": 1,
                "name": 1,
                "kind": 1,
                "size": 1,
                "trashed": 1,
                "up._id": 1,
                "up.parent_id": 1,
                "up.name": 1,
                "up.trashed": 1,
                "up.depth": 1,
            }
        else:
            project = {
                "tokens": 0,
                "up.tokens": 0,
                "up.parts": 0,
                "up.poster": 0,
                "up.thumbnail": 0,
                "up.storyboard": 0,
                "up.preview_failures": 0,
                **(
                    {}
                    if full
                    else {
                        "parts": 0,
                        "poster": 0,
                        "thumbnail": 0,
                        "storyboard": 0,
                        "preview_failures": 0,
                    }
                ),
            }
        stages: list[dict[str, Any]] = [
            {"$match": match},
            {
                "$graphLookup": {
                    "from": "nodes",
                    "startWith": "$parent_id",
                    "connectFromField": "parent_id",
                    "connectToField": "_id",
                    "as": "up",
                    "depthField": "depth",
                }
            },
            {"$project": project},
        ]
        if share_hash is not None:
            stages.append(
                {
                    "$lookup": {
                        "from": "shares",
                        "pipeline": [
                            {"$match": {"token_hash": share_hash}},
                            {
                                "$project": {
                                    "_id": 0,
                                    "node_id": 1,
                                    "expires_at": 1,
                                    "password_hash": 1,  # nosec B105
                                }
                            },
                        ],
                        "as": "requested_share",
                    }
                }
            )
        rows = list(
            self._session.db.nodes.aggregate(stages, session=self._session.session)
        )
        chains: list[list[dict[str, Any]]] = []
        for node in rows:
            if not batch_projection:
                node["_full"] = full
            up = sorted(node.pop("up"), key=lambda row: -row["depth"])
            chain = [*up, node]
            if chain[0]["_id"] != ROOT_ID or any(
                chain[index]["parent_id"] != chain[index - 1]["_id"]
                for index in range(1, len(chain))
            ):
                raise CorruptStoreError("Invalid catalog ancestry")
            chains.append(chain)
        return chains

    def ancestors(
        self, identity: str, *, full: bool = False, share_hash: str | None = None
    ) -> list[dict[str, Any]]:
        """Root-first chain ending at ``identity`` in one MongoDB round trip."""
        chains = self._lookup_chains(
            {"_id": identity}, full=full, share_hash=share_hash
        )
        if not chains:
            raise NotFoundError("Item not found")
        return chains[0]

    def chains(
        self, identities: set[str] | list[str]
    ) -> dict[str, list[dict[str, Any]]]:
        """Root-first ancestor chains (names, trash state) for many folders at once."""
        ordered = sorted(identities)
        result: dict[str, list[dict[str, Any]]] = {}
        for start in range(0, len(ordered), self.batch_size):
            for chain in self._lookup_chains(
                {"_id": {"$in": ordered[start : start + self.batch_size]}},
                batch_projection=True,
            ):
                result[chain[-1]["_id"]] = chain
        return result

    def resolve(
        self, path: object, *, full: bool = False, share_hash: str | None = None
    ) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
        parts, _ = _normalize_path(path)
        if not parts:
            root = self.get(ROOT_ID, full=full)
            if root is None:
                raise CorruptStoreError("MongoDB catalog root is missing")
            return root, "/", [root]
        chain = self.ancestors(parts[-1], full=full, share_hash=share_hash)
        # "/<id>" addresses an item at any depth, so URLs stay short however
        # deep the folder is. A longer path must be the item's exact ID chain;
        # a stale prefix means it moved.
        if len(parts) > 1 and tuple(row["_id"] for row in chain[1:]) != parts:
            if any(row["kind"] != "folder" for row in chain[:-1]):
                raise NotDirectoryError("A path component is not a folder")
            raise NotFoundError("Item not found")
        return chain[-1], chain_path(chain), chain

    def path(self, identity: str) -> str:
        if identity == ROOT_ID:
            return "/"
        return chain_path(self.ancestors(identity))

    def children(self, parent_ids: list[str], projection=None):
        for start in range(0, len(parent_ids), self.batch_size):
            yield from self._session.find(
                "nodes",
                {"parent_id": {"$in": parent_ids[start : start + self.batch_size]}},
                projection or {"_id": 1, "kind": 1},
            )

    def walk(self, identity: str, projection=None):
        """Every descendant in bounded batches; memory holds one level of folders."""
        level = [identity]
        while level:
            following = []
            for row in self.children(level, projection):
                yield row
                if row["kind"] == "folder":
                    following.append(row["_id"])
            level = following

    def contains(self, ancestor: str, identity: str) -> bool:
        """True when ``identity`` is ``ancestor`` or inside it (one lookup)."""
        if ancestor == identity:
            return True
        try:
            return any(row["_id"] == ancestor for row in self.ancestors(identity))
        except NotFoundError:
            return False

    def active_deletion_roots(self) -> list[str]:
        return [
            row["root_id"]
            for row in self._session.find(
                "deletions",
                {"state": {"$in": ["pending", "failed"]}},
                {"root_id": 1},
            )
        ]

    def ensure_demo_mutable(
        self, chain: list[dict[str, Any]], *, descendants: bool = False
    ) -> None:
        if not restricted_writes.get():
            return
        check_ids(row["_id"] for row in chain)
        if descendants and self.contains(chain[-1]["_id"], DEMO_FILES_ID):
            check_ids([DEMO_FILES_ID])

    def ensure_mutable(
        self, chain: list[dict[str, Any]], *, descendants: bool = False
    ) -> None:
        self.ensure_demo_mutable(chain, descendants=descendants)
        roots = set(self.active_deletion_roots())
        if not roots:
            return
        if roots.intersection(row["_id"] for row in chain) or (
            descendants and any(self.contains(chain[-1]["_id"], root) for root in roots)
        ):
            raise ValidationError("Item is pending permanent deletion")

    def file_record(self, node: dict[str, Any], path: str) -> dict[str, Any]:
        # Light reads omit parts/poster; load them only when a file is returned.
        if "tokens" not in node and not node.get("_full"):
            node = self.get(node["_id"], full=True) or node
        result = node_record(node, path, message=True)
        if node.get("parts"):
            result["parts"] = copy.deepcopy(node["parts"])
        if node.get("poster"):
            result["poster"] = copy.deepcopy(node["poster"])
        if node.get("thumbnail"):
            result["thumbnail"] = copy.deepcopy(node["thumbnail"])
        if node.get("storyboard"):
            result["storyboard"] = copy.deepcopy(node["storyboard"])
        if node.get("preview_failures"):
            result["preview_failures"] = copy.deepcopy(node["preview_failures"])
        return result

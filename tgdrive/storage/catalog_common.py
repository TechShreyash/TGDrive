"""Shared cursor codecs, ancestry lookups, and node helpers for catalog domains."""

from __future__ import annotations

import base64
import copy
import json
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from tgdrive.core.errors import (
    CorruptStoreError,
    NotDirectoryError,
    NotFoundError,
    TrashedItemError,
    ValidationError,
)
from tgdrive.storage.catalog_cache import join_chains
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
    "checksums": 0,
    "tokens": 0,
}
# WebDAV clients compare files by checksum. Nobody else needs them in a listing.
CHECKSUM_PROJECTION = {
    field: value
    for field, value in LIGHT_NODE_PROJECTION.items()
    if field != "checksums"
}
BATCH_SIZE = 1000
RECORD_RETENTION = timedelta(days=7)
# What an access decision needs to know about a share.
_SHARE_ACCESS_FIELDS = {
    "_id": 0,
    "node_id": 1,
    "expires_at": 1,
    "password_hash": 1,  # nosec B105
}
# 255 characters, up to three case-folded characters each and JSON escapes.
MAX_CURSOR_LENGTH = 16384


def encode_cursor(kind: str, position: tuple[Any, ...]) -> str:
    raw = json.dumps([kind, *position], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_page_cursor(
    value: object, sort: str
) -> tuple[tuple[str, Any, str], tuple[int, int] | None]:
    """A folder page's position, and its folder and item counts when it has them.

    Cursors from before the counts were added stay valid.
    """
    totals = None
    try:
        if isinstance(value, str) and len(value) <= MAX_CURSOR_LENGTH:
            raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
            decoded = json.loads(raw)
            if isinstance(decoded, list) and len(decoded) == 6:
                *position, folders, total = decoded
                if (
                    type(folders) is not int
                    or type(total) is not int
                    or not 0 <= folders <= total < 2**63
                ):
                    raise ValueError
                totals = folders, total
                value = encode_cursor(position[0], tuple(position[1:]))
    except ValueError, TypeError, RecursionError:
        raise ValidationError("Invalid cursor") from None
    kind, key, identity = decode_cursor(value, sort)
    return (kind, key, identity), totals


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
    except ValueError, TypeError, RecursionError:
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
    row: dict[str, Any],
    full_path: str,
    *,
    message: bool = False,
    checksums: bool = False,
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
        if row.get("modified_at") is not None:
            result["modified_at"] = row["modified_at"]
        if row.get("thumbnail"):
            result["thumbnail_version"] = row["thumbnail"]["sha256"][:16]
    if message:
        result["message_id"] = row["message_id"]
        if row.get("sha256") is not None:
            result["sha256"] = row["sha256"]
    if checksums and row.get("checksums"):
        result["checksums"] = row["checksums"]
    return result


type Chain = list[dict[str, Any]]
type Resolved = tuple[dict[str, Any], str, Chain]

# Every field of a listed item. File answers need the whole document.
_CHAIN_FIELDS = (
    "_id",
    "parent_id",
    "name",
    "kind",
    "size",
    "trashed",
    "starred",
    "upload_date",
    "modified_at",
    "part_count",
)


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

    def _lookup_chain(
        self, identity: str, *, full: bool = False, share_hash: str | None = None
    ) -> Chain | None:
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
            {"$match": {"_id": identity}},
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
                            {"$project": _SHARE_ACCESS_FIELDS},
                        ],
                        "as": "requested_share",
                    }
                }
            )
        for node in self._session.db.nodes.aggregate(
            stages, session=self._session.session
        ):
            node["_full"] = full
            up = sorted(node.pop("up"), key=lambda row: -row["depth"])
            chain = [*up, node]
            if chain[0]["_id"] != ROOT_ID or any(
                chain[index]["parent_id"] != chain[index - 1]["_id"]
                for index in range(1, len(chain))
            ):
                raise CorruptStoreError("Invalid catalog ancestry")
            return chain
        return None

    def _lookup_rows(self, identities: list[str]) -> dict[str, dict[str, Any]]:
        """These items and every folder above them, each one once.

        A search finds items in up to 1,000 folders. One path for each of them
        repeated the folders near the root 1,000 times.
        """
        rows = self._session.db.nodes.aggregate(
            [
                {"$match": {"_id": ROOT_ID}},  # One document to start from.
                {
                    "$graphLookup": {
                        "from": "nodes",
                        "startWith": {"$literal": identities},
                        "connectFromField": "parent_id",
                        "connectToField": "_id",
                        "as": "row",
                    }
                },
                {"$unwind": "$row"},
                {"$replaceRoot": {"newRoot": "$row"}},
                {"$project": dict.fromkeys(_CHAIN_FIELDS, 1)},
            ],
            session=self._session.session,
        )
        return {row["_id"]: row for row in rows}

    def _state(self) -> int | None:
        """The version that remembered rows must have inside a snapshot."""
        return self._session.version() if self._session.session is not None else None

    def ancestors(
        self,
        identity: str,
        *,
        full: bool = False,
        share_hash: str | None = None,
        fresh: bool = False,
    ) -> Chain:
        """Root-first chain ending at ``identity``, in at most one round trip.

        ``fresh`` asks MongoDB even when the answer is remembered. Use it for
        fields that are never remembered and before removing anything.
        """
        version = self._session.version()
        if not fresh and (cache := self._session.cache()) is not None:
            chain = cache.chain(identity, full=full, version=self._state())
            if chain is not None:
                if share_hash is None:
                    return chain
                chain[-1]["requested_share"] = list(
                    self._session.find(
                        "shares", {"token_hash": share_hash}, _SHARE_ACCESS_FIELDS
                    )
                )
                # Both answers are one state only if nothing changed in between.
                if version is not None and cache.version() == version:
                    return chain
        chain = self._lookup_chain(identity, full=full, share_hash=share_hash)
        if chain is None:
            raise NotFoundError("Item not found")
        if (cache := self._session.cache()) is not None:
            folder = chain[-1]["kind"] == "folder"
            cache.remember(
                version,
                chain if folder else chain[:-1],
                file=chain[-1] if full and not folder else None,
            )
        return chain

    def chains(self, identities: set[str] | list[str]) -> dict[str, Chain]:
        """Root-first ancestor chains (names, trash state) for many items at once.

        Chains can share the rows of the folders above their items.
        """
        return self._chains(identities)

    def _chains(
        self, identities: Iterable[str], *, fresh: bool = False
    ) -> dict[str, Chain]:
        result: dict[str, Chain] = {}
        cache = None if fresh else self._session.cache()
        if cache is not None:
            result = cache.chains(identities, version=self._state())
        missing = sorted(set(identities) - result.keys())
        for start in range(0, len(missing), self.batch_size):
            version = self._session.version()
            wanted = missing[start : start + self.batch_size]
            rows = self._lookup_rows(wanted)
            # Callers may change the row of an item, but not the folders above it.
            items = {key: dict(rows[key]) for key in wanted if key in rows}
            found = join_chains(items, rows.get)
            if len(found) != len(items):
                raise CorruptStoreError("Invalid catalog ancestry")
            if (cache := self._session.cache()) is not None:
                cache.remember(
                    version, [row for row in rows.values() if row["kind"] == "folder"]
                )
            result |= found
        return result

    @staticmethod
    def _check_path(parts: tuple[str, ...], chain: Chain) -> None:
        # "/<id>" addresses an item at any depth, so URLs stay short however
        # deep the folder is. A longer path must be the item's exact ID chain;
        # a stale prefix means it moved.
        if len(parts) > 1 and tuple(row["_id"] for row in chain[1:]) != parts:
            if any(row["kind"] != "folder" for row in chain[:-1]):
                raise NotDirectoryError("A path component is not a folder")
            raise NotFoundError("Item not found")

    def resolve(
        self,
        path: object,
        *,
        full: bool = False,
        share_hash: str | None = None,
        fresh: bool = False,
    ) -> Resolved:
        parts, _ = _normalize_path(path)
        if not parts:
            try:
                chain = self.ancestors(ROOT_ID, full=full, fresh=fresh)
            except NotFoundError:
                raise CorruptStoreError("MongoDB catalog root is missing") from None
            return chain[-1], "/", chain
        chain = self.ancestors(parts[-1], full=full, share_hash=share_hash, fresh=fresh)
        self._check_path(parts, chain)
        return chain[-1], chain_path(chain), chain

    def resolve_all(
        self, paths: Sequence[object], *, fresh: bool = False
    ) -> list[Resolved]:
        """``resolve`` for a whole selection, in one round trip."""
        wanted = [_normalize_path(path)[0] for path in paths]
        chains = self._chains(
            [parts[-1] if parts else ROOT_ID for parts in wanted], fresh=fresh
        )
        result = []
        for parts in wanted:
            chain = chains.get(parts[-1] if parts else ROOT_ID)
            if chain is None:
                raise NotFoundError("Item not found")
            self._check_path(parts, chain)
            result.append((chain[-1], chain_path(chain), chain))
        return result

    def path(self, identity: str) -> str:
        if identity == ROOT_ID:
            return "/"
        return chain_path(self.ancestors(identity))

    def children(self, parent_ids: list[str], projection=None):
        for start in range(0, len(parent_ids), self.batch_size):
            # Small replies, for a caller that stops at some number of items.
            yield from self._session.find(
                "nodes",
                {"parent_id": {"$in": parent_ids[start : start + self.batch_size]}},
                projection or {"_id": 1, "kind": 1},
            ).batch_size(BATCH_SIZE)

    def walk(
        self,
        identity: str | Iterable[str],
        projection=None,
        *,
        skip: Callable[[dict[str, Any]], bool] | None = None,
    ):
        """Every descendant in bounded batches; memory holds one level of folders.

        ``skip`` leaves out an item together with everything below it.
        """
        level = [identity] if isinstance(identity, str) else list(identity)
        while level:
            following = []
            for row in self.children(level, projection):
                if skip is not None and skip(row):
                    continue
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

    def deletion_states(self) -> dict[str, str]:
        """``pending`` or ``failed`` for each item being permanently deleted."""
        version = self._session.version()
        cache = self._session.cache()
        if cache is not None:
            known = cache.deletions(version=self._state())
            if known is not None:
                return known
        # Requests first: one that is listed meanwhile is then found twice.
        requests = self._session.deletion_requests.values()
        states = {row["root_id"]: row["state"] for row in requests} | {
            row["root_id"]: row["state"]
            for row in self._session.find(
                "deletions",
                {"state": {"$in": ["pending", "failed"]}},
                {"root_id": 1, "state": 1},
            )
        }
        if cache is not None:
            cache.remember(version, deletions=states.copy())
        return states

    def active_deletion_roots(self) -> list[str]:
        return list(self.deletion_states())

    def ensure_demo_mutable(self, *chains: Chain, descendants: bool = False) -> None:
        if not restricted_writes.get():
            return
        for chain in chains:
            check_ids(row["_id"] for row in chain)
        if descendants:
            demo = self.chains([DEMO_FILES_ID]).get(DEMO_FILES_ID, [])
            inside = {row["_id"] for row in demo}
            if any(chain[-1]["_id"] in inside for chain in chains):
                check_ids([DEMO_FILES_ID])

    def ensure_mutable(self, *chains: Chain, descendants: bool = False) -> None:
        """Refuse items inside, or with ``descendants`` around, a pending deletion."""
        self.ensure_demo_mutable(*chains, descendants=descendants)
        roots = set(self.active_deletion_roots())
        if not roots:
            return
        # Every item that holds a pending deletion somewhere below it.
        holders = (
            {row["_id"] for chain in self.chains(roots).values() for row in chain}
            if descendants
            else set()
        )
        for chain in chains:
            if roots.intersection(row["_id"] for row in chain):
                raise ValidationError("Item is pending permanent deletion")
            if chain[-1]["_id"] in holders:
                raise ValidationError(
                    f"{chain[-1]['name']} contains an item pending permanent deletion. "
                    "Open Trash and wait for it or retry it."
                )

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

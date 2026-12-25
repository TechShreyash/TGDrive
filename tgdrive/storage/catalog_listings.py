"""Folder listings, server-sorted Starred/Trash views, Recent, and search."""

from __future__ import annotations

import hashlib
import heapq
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from itertools import batched, dropwhile
from operator import itemgetter
from typing import Any, Literal, TypedDict

from pymongo import ASCENDING, DESCENDING

from tgdrive.core.errors import (
    CorruptStoreError,
    DriveError,
    NotDirectoryError,
    NotFileError,
    NotFoundError,
    RootMutationError,
    ValidationError,
)
from tgdrive.storage.catalog_common import (
    LIGHT_NODE_PROJECTION,
    CatalogGraph,
    activity_now,
    chain_path,
    decode_cursor,
    encode_cursor,
    ensure_visible,
    is_hidden,
    node_record,
)
from tgdrive.storage.catalog_session import CatalogSession
from tgdrive.storage.catalog_shares import CatalogShareDomain, ShareDenied
from tgdrive.storage.portable_catalog import GROUPS, natural_name
from tgdrive.storage.store import (
    MAX_NAME_LENGTH,
    MAX_SEARCH_RESULTS,
    ROOT_ID,
    _fold,
    _join_path,
    _normalize_name,
    _number,
    _validate_id,
    _validate_timestamp,
)

# Search ranks at most this many matches; broader queries are told to narrow.
MAX_SEARCH_MATCHES = 1000

MarkedView = Literal["starred", "trash"]
MarkedSort = Literal["name", "size", "date"]
MarkedOrder = Literal["asc", "desc"]
MarkedType = Literal["folder", "media", "docs", "audio", "other"]


class MarkedPage(TypedDict):
    contents: dict[str, dict[str, Any]]
    next_cursor: str | None
    revision: int


class MarkedCounts(TypedDict):
    total: int
    type_counts: dict[str, int]


class StaleMarkedCursor(DriveError):
    """The owner must begin a new sorted listing after a catalog change."""


MARKED_SORT_FIELDS = {"name": "natural_name", "size": "size", "date": "upload_date"}
_MARKED_FLAGS = {"starred": "starred", "trash": "trashed"}


def marked_order(sort: str, direction: int) -> list[tuple[str, int]]:
    if sort == "name":
        return [("natural_name", direction), ("_id", ASCENDING)]
    return [
        (MARKED_SORT_FIELDS[sort], direction),
        ("natural_name", ASCENDING),
        ("_id", ASCENDING),
    ]


def _marked_after(ordering: list[tuple[str, int]], key: list[Any]) -> dict[str, Any]:
    terms = []
    equal: dict[str, Any] = {}
    for (field, direction), value in zip(ordering, key, strict=True):
        operator = "$gt" if direction == ASCENDING else "$lt"
        terms.append(equal | {field: {operator: value}})
        equal[field] = value
    return {"$or": terms}


def _ordered_words(name: str, patterns: list[re.Pattern[str]]) -> bool:
    position = 0
    for pattern in patterns:
        match = pattern.search(name, position)
        if match is None:
            return False
        position = match.end()
    return True


class CatalogListingsDomain:
    """Folder pages, Starred/Trash listings and counts, Recent, and search."""

    def __init__(
        self,
        session: CatalogSession,
        graph: CatalogGraph,
        shares: CatalogShareDomain,
    ):
        self._session = session
        self._graph = graph
        self._shares = shares

    def _listing_folder(
        self,
        path: str,
        *,
        include_trashed: bool = False,
        share_token: str | None = None,
        share_unlock=None,
    ):
        node, resolved_path, chain = self._graph.resolve(path)
        if node["kind"] != "folder":
            raise NotDirectoryError("Not a directory")
        ensure_visible(chain, include_trashed)
        home = None
        if share_token is not None:
            home = self._shares.authorized_home(chain, share_token, share_unlock)
            if home is None:
                raise ShareDenied("Invalid share link")
        return node, resolved_path, chain, home

    @staticmethod
    def _listing_item(
        row: dict[str, Any], path: str, *, shared: bool
    ) -> dict[str, Any]:
        item = node_record(row, path)
        if shared:
            item.pop("starred", None)
        return item

    def _listing_folder_record(
        self,
        node: dict[str, Any],
        path: str,
        chain: list[dict[str, Any]],
        home: str | None,
    ) -> dict[str, Any]:
        record = self._listing_item(node, path, shared=home is not None)
        trail = [
            {
                "id": row["_id"],
                "name": row["name"],
                "path": chain_path(chain[: i + 1]),
            }
            for i, row in enumerate(chain)
        ]
        if home is not None:
            home_id = home.rstrip("/").rsplit("/", 1)[-1] or ROOT_ID
            ids = [crumb["id"] for crumb in trail]
            trail = trail[ids.index(home_id) :] if home_id in ids else []
        record["breadcrumbs"] = trail
        return record

    def whole_directory(
        self,
        path: str,
        *,
        include_trashed: bool = False,
        share_token: str | None = None,
        share_unlock=None,
    ) -> tuple[dict[str, Any], str | None]:
        with self._session.transaction(snapshot=share_token is not None):
            node, resolved_path, chain, home = self._listing_folder(
                path,
                include_trashed=include_trashed,
                share_token=share_token,
                share_unlock=share_unlock,
            )
            result = self._listing_folder_record(node, resolved_path, chain, home)
            query: dict[str, Any] = {"parent_id": node["_id"]}
            if not include_trashed:
                query["trashed"] = False
            result["contents"] = {
                row["_id"]: self._listing_item(
                    row, _join_path(resolved_path, row["_id"]), shared=home is not None
                )
                for row in self._session.find(
                    "nodes", query, LIGHT_NODE_PROJECTION
                ).sort("name_key", 1)
            }
            return result, home

    def list_page(
        self,
        path: str,
        *,
        offset: int = 0,
        limit: int = 100,
        sort: str = "name",
        order: str = "asc",
        after: str | None = None,
        group: str | None = None,
        share_token: str | None = None,
        share_unlock=None,
        around: str | None = None,
    ) -> dict[str, Any]:
        fields = {
            "name": "name_key",
            "size": "size",
            "date": "upload_date",
            "type": "_id",
        }
        if sort not in fields or order not in {"asc", "desc"}:
            raise ValidationError("Invalid sort")
        if type(offset) is not int or offset < 0 or type(limit) is not int or limit < 1:
            raise ValidationError("Invalid pagination")
        if group is not None and group not in GROUPS:
            raise ValidationError("Invalid type filter")
        field = fields[sort]
        start = None if after is None else decode_cursor(after, sort)
        if sum((start is not None, bool(offset), around is not None)) > 1:
            raise ValidationError("Use only one of offset, cursor or around")
        if around is not None:
            _validate_id(around)
        with self._session.transaction(snapshot=share_token is not None):
            node, resolved_path, chain, home = self._listing_folder(
                path, share_token=share_token, share_unlock=share_unlock
            )
            direction = ASCENDING if order == "asc" else DESCENDING
            beyond = "$gt" if order == "asc" else "$lt"
            # The tie-break follows the sort direction so one index serves both.
            ordering = [(field, direction)]
            if field != "_id":
                ordering.append(("_id", direction))
            query: dict[str, Any] = {"parent_id": node["_id"], "trashed": False}
            if group is not None:
                # One group is one kind, so folders-first ordering still holds.
                query["group"] = group
            # Both counts in one round trip; the $match uses the listing index.
            counts = {
                row["_id"]: row["n"]
                for row in self._session.db.nodes.aggregate(
                    [
                        {"$match": query},
                        {"$group": {"_id": "$kind", "n": {"$sum": 1}}},
                    ],
                    session=self._session.session,
                )
            }
            folders = counts.get("folder", 0)
            total = sum(counts.values())

            before = "$lt" if beyond == "$gt" else "$gt"

            def after_row(kind, value, identity, *, earlier=False, inclusive=False):
                """Rows after (or ``earlier``: before) a position in page order."""
                operator = before if earlier else beyond
                id_operator = operator + "e" if inclusive else operator
                rest = dict(query, kind=kind)
                if field == "_id":
                    rest["_id"] = {id_operator: identity}
                else:
                    rest["$or"] = [
                        {field: {operator: value}},
                        {field: value, "_id": {id_operator: identity}},
                    ]
                return rest

            index = None
            if around is not None:
                target = self._session.find_one(
                    "nodes", dict(query, _id=around), {"kind": 1, field: 1}
                )
                if target is None:
                    raise NotFoundError("Item not found in this folder")
                start = (target["kind"], target[field], target["_id"])
                index = self._session.db.nodes.count_documents(
                    after_row(*start, earlier=True), session=self._session.session
                ) + (folders if target["kind"] == "file" else 0)

            items, last = [], None
            kinds = ("folder", "file")
            if start is not None:
                kinds = kinds[kinds.index(start[0]) :]
            for kind in kinds:
                if len(items) >= limit:
                    break
                if not counts.get(kind):
                    continue  # Known empty: skip the round trip.
                if start is not None and kind == start[0]:
                    # ``around`` starts at the target itself, a cursor after it.
                    selection = after_row(*start, inclusive=around is not None)
                    skip = 0
                else:
                    selection = dict(query, kind=kind)
                    skip = 0 if start is not None else offset
                    if kind == "file" and start is None:
                        skip = max(0, offset - folders)
                    elif kind == "folder" and offset >= folders:
                        continue
                cursor = (
                    self._session.find("nodes", selection, LIGHT_NODE_PROJECTION)
                    .sort(ordering)
                    .skip(skip)
                    .limit(limit - len(items))
                )
                for row in cursor:
                    items.append(
                        self._listing_item(
                            row,
                            _join_path(resolved_path, row["_id"]),
                            shared=home is not None,
                        )
                    )
                    last = row
            following = None
            if last is not None and len(items) == limit:
                position = (last["kind"], last[field], last["_id"])
                if start is None:
                    # Offset paging knows its position, so no extra lookup.
                    more = offset + len(items) < total
                else:
                    more = self._session.find_one(
                        "nodes", after_row(*position), {"_id": 1}
                    ) or (last["kind"] == "folder" and total > folders)
                if more:
                    following = encode_cursor(sort, position)
            result: dict[str, Any] = {
                "items": items,
                "total": total,
                "offset": offset,
                "next_cursor": following,
            }
            if index is not None:
                result["index"] = index
            if after is None:
                result["folder"] = self._listing_folder_record(
                    node, resolved_path, chain, home
                )
            if home is not None:
                result["share_home"] = home
            return result

    def get_file(
        self,
        path: str,
        *,
        include_trashed: bool = False,
        share_token: str | None = None,
        share_unlock=None,
    ) -> dict[str, Any]:
        share_hash = self._shares.share_hash(share_token)
        with self._session.transaction(snapshot=share_hash is not None):
            node, resolved_path, chain = self._graph.resolve(
                path, full=True, share_hash=share_hash
            )
            if node["kind"] != "file":
                raise NotFileError("Not a file")
            if share_token is not None:
                matches = (
                    node.pop("requested_share", []) if share_hash is not None else []
                )
                share = (
                    self._shares.unexpired_share(matches[0])
                    if len(matches) == 1
                    else None
                )
                if (
                    is_hidden(chain)
                    or self._shares.check_share_scope(chain, share, share_unlock)
                    is None
                ):
                    raise ShareDenied("Invalid share link")
            ensure_visible(chain, include_trashed)
            return self._graph.file_record(node, resolved_path)

    def _listed(
        self, node: dict[str, Any], chain: list[dict[str, Any]]
    ) -> dict[str, Any]:
        return node_record(node, chain_path(chain)) | {
            "parent_names": [item["name"] for item in chain[1:-1]]
        }

    def _marked_deletions(self, view: str) -> set[str]:
        if view != "trash":
            return set()
        return {
            row["root_id"]
            for row in self._session.find(
                "deletions", {"state": "pending"}, {"root_id": 1}
            )
        }

    def _marked_matches(
        self,
        view: str,
        needle: str,
        filters: dict[str, Any],
        deleting: set[str],
        ordering: list[tuple[str, int]] | tuple[()] = (),
        *,
        count: bool = False,
    ):
        projection = (
            {field: 1 for field in ("name", "parent_id", "trashed", "group")}
            if count
            else LIGHT_NODE_PROJECTION
        )
        cursor = self._session.find("nodes", filters, projection).batch_size(100)
        if ordering:
            cursor = cursor.sort(ordering)
        with closing(cursor):
            for batch in batched(cursor, 100, strict=False):
                matches = [
                    node
                    for node in batch
                    if node["_id"] != ROOT_ID
                    and node["_id"] not in deleting
                    and needle in _fold(node["name"])
                ]
                chains = self._graph.chains({node["parent_id"] for node in matches})
                for node in matches:
                    parents = chains.get(node["parent_id"])
                    if parents is None:
                        raise CorruptStoreError("Invalid catalog ancestry")
                    if not is_hidden(parents) and not (
                        view == "starred" and node["trashed"]
                    ):
                        yield node, parents

    def list_marked_page(
        self,
        view: str,
        query: str = "",
        *,
        limit: int | None = None,
        after: str | None = None,
    ) -> dict[str, Any]:
        flag = _MARKED_FLAGS[view]
        if not isinstance(query, str) or len(query) > MAX_NAME_LENGTH:
            raise ValidationError("Invalid listing search")
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 500):
            raise ValidationError("Invalid listing page size")
        needle = _fold(query.strip())
        filters: dict[str, Any] = {flag: True}
        if after is not None:
            _, key, identity = decode_cursor(after, view)
            filters["$or"] = [
                {"name_key": {"$gt": key}},
                {"name_key": key, "_id": {"$gt": identity}},
            ]
        with self._session.transaction(snapshot=True):
            contents: dict[str, dict[str, Any]] = {}
            last = None
            deleting = self._marked_deletions(view)
            with closing(
                self._marked_matches(
                    view, needle, filters, deleting, [("name_key", 1), ("_id", 1)]
                )
            ) as matches:
                for node, parents in matches:
                    if limit is not None and len(contents) == limit:
                        return {"contents": contents, "next_cursor": last}
                    contents[node["_id"]] = self._listed(node, [*parents, node])
                    last = encode_cursor(view, ("file", node["name_key"], node["_id"]))
            return {"contents": contents, "next_cursor": None}

    def marked_counts(
        self,
        view: MarkedView,
        query: str,
        group: MarkedType | None,
        *,
        revision: int | None = None,
    ) -> MarkedCounts:
        flag = _MARKED_FLAGS[view]
        with self._session.transaction(snapshot=True):
            if (
                revision is not None
                and self._session.current_metadata()["revision"] != revision
            ):
                raise StaleMarkedCursor
            deleting = self._marked_deletions(view)
            with closing(
                self._marked_matches(
                    view, _fold(query.strip()), {flag: True}, deleting, count=True
                )
            ) as matches:
                counts = Counter(node["group"] for node, _ in matches)
        return {
            "total": sum(counts.values()) if group is None else counts[group],
            "type_counts": dict(counts),
        }

    def sorted_marked_page(
        self,
        view: MarkedView,
        query: str,
        *,
        sort: MarkedSort,
        order: MarkedOrder,
        group: MarkedType | None,
        limit: int,
        after: str | None,
    ) -> MarkedPage:
        flag = _MARKED_FLAGS[view]
        needle = _fold(query.strip())
        direction = ASCENDING if order == "asc" else DESCENDING
        ordering = marked_order(sort, direction)
        scope = hashlib.sha256(
            json.dumps([view, needle, sort, order, group, limit]).encode()
        ).hexdigest()
        position = None
        cursor_revision = None
        if after is not None:
            kind, raw_key, identity = decode_cursor(after, scope)
            try:
                if not isinstance(raw_key, str):
                    raise ValueError
                key = json.loads(raw_key)
                if type(key) is not list:
                    raise ValueError
                if len(key) == len(ordering) - 1:
                    # Sorted cursors issued before revision checks also need a refresh.
                    raise StaleMarkedCursor
                if len(key) != len(ordering) or type(key[0]) is not int:
                    raise ValueError
                cursor_revision = key.pop(0)
                if type(key[-1]) is not str:
                    raise ValueError
                key[-1] = natural_name(_normalize_name(key[-1]))
                if sort == "size":
                    if type(key[0]) is not int or not 0 <= key[0] < 2**63:
                        raise ValueError
                elif sort == "date":
                    _validate_timestamp(key[0])
            except ValueError, OverflowError, RecursionError:
                raise ValidationError("Invalid cursor") from None
            position = (kind, [*key, identity])

        filters: dict[str, Any] = {flag: True}
        if group is not None:
            filters["group"] = group
        contents: dict[str, dict[str, Any]] = {}
        last = None
        with self._session.transaction(snapshot=True):
            revision = self._session.current_metadata()["revision"]
            if cursor_revision is not None and cursor_revision != revision:
                raise StaleMarkedCursor
            deleting = self._marked_deletions(view)
            kinds = (
                ("file",) if position and position[0] == "file" else ("folder", "file")
            )
            for kind in kinds:
                section = filters | {"kind": kind}
                if position and position[0] == kind:
                    section |= _marked_after(ordering, position[1])
                with closing(
                    self._marked_matches(view, needle, section, deleting, ordering)
                ) as matches:
                    for node, parents in matches:
                        if len(contents) == limit:
                            return {
                                "contents": contents,
                                "next_cursor": last,
                                "revision": revision,
                            }
                        identity = node["_id"]
                        contents[identity] = self._listed(node, [*parents, node])
                        # Use the source name to bound the cursor size.
                        key = [node["name"]]
                        if sort != "name":
                            key.insert(0, node[ordering[0][0]])
                        raw_key = json.dumps(
                            [revision, *key], ensure_ascii=False, separators=(",", ":")
                        )
                        last = encode_cursor(scope, (kind, raw_key, identity))
            return {"contents": contents, "next_cursor": None, "revision": revision}

    def set_starred(self, path: str, starred: bool) -> dict[str, Any]:
        if type(starred) is not bool:
            raise ValidationError("starred must be a boolean")
        with self._session.transaction(write=True):
            node, resolved_path, chain = self._graph.resolve(path)
            if node["_id"] == ROOT_ID:
                raise RootMutationError("the drive root cannot be starred")
            self._graph.ensure_mutable(chain)
            ensure_visible(chain)
            if bool(node.get("starred", False)) != starred:
                change = (
                    {"$set": {"starred": True}}
                    if starred
                    else {"$unset": {"starred": ""}}
                )
                self._session.db.nodes.update_one(
                    {"_id": node["_id"]}, change, session=self._session.session
                )
                if starred:
                    node["starred"] = True
                else:
                    node.pop("starred", None)
                self._session.bump()
            return node_record(node, resolved_path)

    def mark_opened(self, item_id: str) -> None:
        """Record that the owner opened a file, for Recent."""
        _validate_id(item_id)
        self._session.write(
            "nodes",
            "update_one",
            {"_id": item_id, "kind": "file"},
            {"$set": {"active_at": activity_now()}},
        )

    def list_recent(
        self, *, limit: int = 50, after: str | None = None, group: str | None = None
    ) -> dict[str, Any]:
        """Files by latest activity (opened or uploaded), one cursor page."""
        if type(limit) is not int or limit not in (25, 50, 100):
            raise ValidationError("Results per page must be 25, 50 or 100")
        if group is not None and group not in GROUPS:
            raise ValidationError("Invalid type filter")
        query: dict[str, Any] = {
            "active_at": {"$exists": True},
            "trashed": False,
            "kind": "file",
        }
        if group is not None:
            query["group"] = group
        if after is not None:
            moment, identity = decode_cursor(after, "recent", max_length=256)
            query["$or"] = [
                {"active_at": {"$lt": moment}},
                {"active_at": moment, "_id": {"$lt": identity}},
            ]
        items, last = [], None
        with self._session.transaction():
            cursor = iter(
                self._session.find("nodes", query, LIGHT_NODE_PROJECTION).sort(
                    [("active_at", -1), ("_id", -1)]
                )
            )
            # Files inside trashed folders are skipped, so read in batches until
            # the page is full; each batch's folder paths come from one query.
            while len(items) < limit:
                batch = []
                for row in cursor:
                    batch.append(row)
                    if len(batch) == limit:
                        break
                if not batch:
                    break
                chains = self._graph.chains({node["parent_id"] for node in batch})
                for node in batch:
                    last = node
                    chain = chains.get(node["parent_id"])
                    if chain is None or is_hidden(chain):
                        continue
                    record = node_record(
                        node, _join_path(chain_path(chain), node["_id"])
                    )
                    record["parent_names"] = [item["name"] for item in chain[1:]]
                    record["active_at"] = (
                        node["active_at"].isoformat().replace("+00:00", "Z")
                    )
                    items.append(record)
                    if len(items) == limit:
                        break
                if len(batch) < limit:
                    break
            following = None
            if len(items) == limit and last is not None:
                following = encode_cursor(
                    "recent", (last["active_at"].isoformat(), last["_id"])
                )
                probe = dict(query)
                probe["$or"] = [
                    {"active_at": {"$lt": last["active_at"]}},
                    {"active_at": last["active_at"], "_id": {"$lt": last["_id"]}},
                ]
                if self._session.find_one("nodes", probe, {"_id": 1}) is None:
                    following = None
            return {"items": items, "next_cursor": following}

    def _shared_folder(self, share_token: str, share_unlock) -> list[dict[str, Any]]:
        """Chain of the folder a link shares, if the link may be used right now."""
        share = self._shares.active_share(share_token)
        if share is None:
            raise ShareDenied("Invalid share link")
        chain = self._graph.ancestors(share["node_id"])
        if is_hidden(chain) or chain[-1]["kind"] != "folder":
            raise ShareDenied("Invalid share link")
        self._shares.check_share_scope(chain, share, share_unlock)
        return chain

    def _search_scopes(self, home: str | None) -> Iterator[dict[str, Any]]:
        """Filters that together match everything visible inside ``home``."""
        if home is None or home == ROOT_ID:
            yield {}
            return
        level = [home]
        while level:
            following: list[str] = []
            for batch in batched(level, self._graph.batch_size, strict=False):
                inside = {"parent_id": {"$in": list(batch)}}
                yield inside
                folders = {**inside, "trashed": False, "kind": "folder"}
                following.extend(
                    row["_id"]
                    for row in self._session.find("nodes", folders, {"_id": 1})
                )
            level = following

    def search_page(
        self,
        query: str,
        *,
        offset: int = 0,
        limit: int = 100,
        sort: str = "name",
        order: str | None = None,
        include_trashed: bool = False,
        share_token: str | None = None,
        share_unlock=None,
    ) -> dict[str, Any]:
        """Matches in the whole drive or, with a link, inside its shared folder."""
        if not isinstance(query, str):
            raise ValidationError("Search query must be a string")
        query = unicodedata.normalize("NFC", query).strip()
        if (
            not query
            or len(query) > MAX_NAME_LENGTH
            or any(unicodedata.category(c) in {"Cc", "Cs"} for c in query)
        ):
            raise ValidationError("Search query is empty, too long or invalid")
        if (
            type(offset) is not int
            or offset < 0
            or type(limit) is not int
            or not 1 <= limit <= MAX_SEARCH_RESULTS
            or type(include_trashed) is not bool
            or sort not in {"name", "date", "size"}
            or (
                order is not None
                and (not isinstance(order, str) or order not in {"asc", "desc"})
            )
        ):
            raise ValidationError("Invalid search pagination or sort")
        folded = _fold(query)
        words = [word for word in re.split(r"[\W_]+", folded) if word]
        clauses = []
        if not words:
            # Only punctuation (for example "%"): a literal match on the name.
            # No letters to fold, so a case-insensitive name match is exact.
            clauses.append({"name": {"$regex": re.escape(query), "$options": "i"}})
        for word in dict.fromkeys(words):
            # Words match the start of a word in the name; numbers also match
            # without leading zeros, so "3" finds "- 03" and "1080" finds "1080p".
            number = _number(word)
            if number is None:
                clauses.append({"tokens": {"$regex": "^" + re.escape(word)}})
            elif len(word) >= 3:
                options: list[dict[str, Any]] = [{"tokens": number}]
                options.append({"tokens": {"$regex": "^" + re.escape(word)}})
                clauses.append({"$or": options})
            else:
                clauses.append({"tokens": number})
        order_patterns = (
            [
                re.compile(
                    r"(?<!\d)0*" + re.escape(numeric_word)
                    if (numeric_word := _number(word))
                    else r"(?<![^\W_])" + re.escape(word)
                )
                for word in words
            ]
            if len(words) > 1
            else []
        )
        direction = order or ("asc" if sort == "name" else "desc")
        with self._session.transaction(snapshot=True):
            home_chain = (
                None
                if share_token is None
                else self._shared_folder(share_token, share_unlock)
            )
            home = home_chain[-1]["_id"] if home_chain else None
            projection = {
                "_id": 1,
                "name_key": 1,
                "kind": 1,
                "size": 1,
                "upload_date": 1,
                "parent_id": 1,
                "name": 1,
                "trashed": 1,
                "tokens": 1,
            }
            # Deterministic bounded candidates; relevance is local to this set.
            candidate_query: dict[str, Any] = {
                "$and": clauses,
                "_id": {"$ne": ROOT_ID},
            }
            if not include_trashed:
                candidate_query["trashed"] = False
            candidates = heapq.nsmallest(
                MAX_SEARCH_MATCHES + 1,
                (
                    node
                    for scope in self._search_scopes(home)
                    for node in self._session.find(
                        "nodes", {**candidate_query, **scope}, projection
                    )
                    .sort("_id", 1)
                    .limit(MAX_SEARCH_MATCHES + 1)
                ),
                key=itemgetter("_id"),
            )
            capped = len(candidates) > MAX_SEARCH_MATCHES
            candidates = [
                node
                for node in candidates[:MAX_SEARCH_MATCHES]
                if node["_id"] != ROOT_ID
            ]
            # One query for every parent folder chain, however many folders match.
            chains = self._graph.chains({node["parent_id"] for node in candidates})
            found = []
            for node in candidates:
                chain = chains.get(node["parent_id"])
                if chain is None:
                    continue
                if not include_trashed and (node["trashed"] or is_hidden(chain)):
                    continue
                fold, tokens = _fold(node["name"]), node["tokens"]
                stem = fold.rsplit(".", 1)[0] if node["kind"] == "file" else fold
                whole = all(
                    word in tokens or (_number(word) or word) in tokens
                    for word in words
                )
                ordered = _ordered_words(fold, order_patterns)
                rank = (
                    0
                    if folded in (fold, stem)
                    # A name starting with the query only outranks other
                    # whole-word matches when it starts with whole words too.
                    else 1
                    if whole and fold.startswith(folded)
                    else 2
                    if whole and ordered
                    else 3
                    if whole
                    else 4
                    if ordered
                    else 5
                )
                found.append(
                    (
                        node["kind"] != "folder",
                        rank,
                        node["name_key"],
                        node["_id"],
                        {"size": node["size"], "date": node["upload_date"]},
                    )
                )
            # Sorts are stable, so each key below breaks ties of the next one.
            found.sort(key=lambda item: (item[2], item[3]))
            if sort == "name" and order is None:
                # Relevance: best match first, newest first among equals.
                found.sort(key=lambda item: item[4]["date"], reverse=True)
                found.sort(key=lambda item: item[1])
            elif sort != "name":
                found.sort(key=lambda item: item[4][sort], reverse=direction == "desc")
            elif direction == "desc":
                found.sort(key=lambda item: item[2], reverse=True)
            found.sort(key=lambda item: item[0])  # Folders first.
            page = [item[3] for item in found[offset : offset + limit]]
            rows = {
                row["_id"]: row
                for row in self._session.find(
                    "nodes", {"_id": {"$in": page}}, LIGHT_NODE_PROJECTION
                )
            }
            items = []
            for identity in page:
                node = rows[identity]
                chain = chains[node["parent_id"]]
                row = self._listing_item(
                    node,
                    _join_path(chain_path(chain), identity),
                    shared=home is not None,
                )
                parents = chain[1:]
                if home is not None and home != ROOT_ID:
                    # Folders above the shared one stay private.
                    parents = list(dropwhile(lambda item: item["_id"] != home, parents))
                row["parent_names"] = [item["name"] for item in parents]
                items.append(row)
            more = len(found) > offset + limit
            result: dict[str, Any] = {
                "items": items,
                "query": query,
                "has_more": more,
                "next_offset": offset + len(items) if more else None,
                "total": len(found),
                "capped": capped,
            }
            if home_chain is not None:
                result["share_home"] = chain_path(home_chain)
            return result

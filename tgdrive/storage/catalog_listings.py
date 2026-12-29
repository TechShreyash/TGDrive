"""Folder listings, server-sorted Starred/Trash views, Recent, and search."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from functools import partial
from itertools import batched, dropwhile, islice
from operator import itemgetter
from typing import Any, Literal, TypedDict

from pymongo import ASCENDING, DESCENDING, UpdateOne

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
    CHECKSUM_PROJECTION,
    LIGHT_NODE_PROJECTION,
    CatalogGraph,
    Chain,
    activity_now,
    chain_path,
    decode_cursor,
    decode_page_cursor,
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
# Matches inside trashed folders do not count. Skipping them stops after this
# many queries, so one search stays bounded however much is in Trash.
_SEARCH_ROUNDS = 10
# A visitor's search asks for the contents of this many shared folders at once.
_SHARED_FOLDER_BATCH = 5000
_SEARCH_FIELDS = dict.fromkeys(
    (
        "name",
        "name_key",
        "kind",
        "size",
        "upload_date",
        "modified_at",
        "parent_id",
        "trashed",
        "starred",
        "part_count",
        "tokens",
        "natural_name",
    ),
    1,
)
# A visitor's search starts from the matching words when the whole drive has at most
# this many matches, and from the shared folder otherwise. MongoDB is told which
# index to use: on its own it may read the entire drive to find a few shared files.
_FEW_MATCHES = 5000
_WORD_INDEX = [("tokens", 1)]
_FOLDER_INDEX = [
    ("parent_id", 1),
    ("trashed", 1),
    ("kind", 1),
    ("name_key", 1),
    ("_id", 1),
]
# Files inside trashed folders are skipped in batches of this size.
_RECENT_BATCH = 1000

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
        row: dict[str, Any], path: str, *, shared: bool, checksums: bool = False
    ) -> dict[str, Any]:
        item = node_record(row, path, checksums=checksums)
        if shared:
            item.pop("starred", None)
            item.pop("modified_at", None)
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
        def read() -> tuple[dict[str, Any], str | None]:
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

        return self._read(read, shared=share_token is not None)

    def _read[T](
        self, read: Callable[[], T], *, shared: bool, snapshot: bool = False
    ) -> T:
        if shared:
            return self._session.consistent(read)
        with self._session.transaction(snapshot=snapshot):
            return read()

    @staticmethod
    def _count_stages(query: dict[str, Any]) -> list[dict[str, Any]]:
        """Number of folders and files; an index alone can answer both forms."""
        # Each type is of one kind, and only folders have the type "folder".
        kind = "$group" if "group" in query else "$kind"
        return [{"$match": query}, {"$group": {"_id": kind, "n": {"$sum": 1}}}]

    @staticmethod
    def _indexed(query: dict[str, Any], kind: str, field: str) -> dict[str, Any]:
        """The folders or files of a listing, by fields that share one index."""
        implied = "folder" if query.get("group") == "folder" else "file"
        if "group" in query and kind == implied and field in {"name_key", "_id"}:
            # The index for a type filter has no kind, but the type implies it.
            return query.copy()
        return query | {"kind": kind}

    def _rows_at(
        self,
        query: dict[str, Any],
        ordering: list[tuple[str, int]],
        offset: int,
        limit: int,
        folders: int,
        total: int,
    ) -> list[dict[str, Any]]:
        """The rows from ``offset`` on; the items before them are never read.

        MongoDB skips over index entries, starting from the nearer end.
        """
        indexed = {"_id": 1} | {field: 1 for field, _ in ordering}
        identities: list[str] = []
        for kind, count in (("folder", folders), ("file", total - folders)):
            skip, offset = offset, max(0, offset - count)
            size = min(limit - len(identities), count - skip)
            if size <= 0:
                continue
            wanted = self._indexed(query, kind, ordering[0][0])
            behind = count - skip - size
            order = ordering
            if behind < skip:
                order = [(field, -direction) for field, direction in ordering]
            found = [
                row["_id"]
                for row in self._session.find("nodes", wanted, indexed)
                .sort(order)
                .skip(min(skip, behind))
                .limit(size)
            ]
            identities += found if order is ordering else reversed(found)
        rows = {
            row["_id"]: row
            for row in self._session.find(
                "nodes", {"_id": {"$in": identities}}, LIGHT_NODE_PROJECTION
            )
        }
        return [rows[identity] for identity in identities if identity in rows]

    def _page_rows(
        self,
        selections: list[dict[str, Any]],
        ordering: list[tuple[str, int]],
        limit: int,
        count: dict[str, Any] | None,
        projection: dict[str, int],
    ) -> tuple[list[dict[str, Any]], dict[str, int]]:
        """Rows of each query in page order, and counts, in one trip."""
        if not selections and count is None:
            return [], {}
        parts = [
            [
                {"$match": query},
                {"$sort": dict(ordering)},
                {"$limit": limit},
                {"$project": projection},
            ]
            for query in selections
        ]
        if count is not None:
            parts.append(self._count_stages(count))
        if self._session.writing:
            pipelines = parts  # MongoDB refuses $unionWith in a transaction.
        else:
            first, *others = parts
            union = ({"$unionWith": {"coll": "nodes", "pipeline": p}} for p in others)
            pipelines = [[*first, *union]]
        found, counts = [], {}
        for pipeline in pipelines:
            for row in self._session.db.nodes.aggregate(
                pipeline, session=self._session.session
            ):
                if "n" in row:
                    counts[row["_id"]] = row["n"]
                else:
                    found.append(row)
        # The union promises no order. Python compares these keys like MongoDB.
        fields = [field for field, _ in ordering]
        found.sort(
            key=lambda row: tuple(row[field] for field in fields),
            reverse=ordering[0][1] == DESCENDING,
        )
        found.sort(key=lambda row: row["kind"] != "folder")
        return found, counts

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
        checksums: bool = False,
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
        position, totals = (
            (None, None) if after is None else decode_page_cursor(after, sort)
        )
        if sum((position is not None, bool(offset), around is not None)) > 1:
            raise ValidationError("Use only one of offset, cursor or around")
        if around is not None:
            _validate_id(around)
        return self._read(
            lambda: self._list_page(
                path,
                offset=offset,
                limit=limit,
                sort=sort,
                field=fields[sort],
                direction=ASCENDING if order == "asc" else DESCENDING,
                position=position,
                totals=totals,
                group=group,
                share_token=share_token,
                share_unlock=share_unlock,
                around=around,
                checksums=checksums,
            ),
            shared=share_token is not None,
            # A jump counts first, and the page must fit that count.
            snapshot=offset > 0,
        )

    def _list_page(
        self,
        path: str,
        *,
        offset: int,
        limit: int,
        sort: str,
        field: str,
        direction: int,
        position: tuple[str, Any, str] | None,
        totals: tuple[int, int] | None,
        group: str | None,
        share_token: str | None,
        share_unlock,
        around: str | None,
        checksums: bool,
    ) -> dict[str, Any]:
        node, resolved_path, chain, home = self._listing_folder(
            path, share_token=share_token, share_unlock=share_unlock
        )
        # The tie-break follows the sort direction so one index serves both.
        ordering = [(field, direction)]
        if field != "_id":
            ordering.append(("_id", direction))
        query: dict[str, Any] = {"parent_id": node["_id"], "trashed": False}
        if group is not None:
            # One group is one kind, so folders-first ordering still holds.
            query["group"] = group

        def beyond(kind, value, identity, *, earlier=False, inclusive=False):
            """Rows after (or ``earlier``: before) a position in page order."""
            operator = "$gt" if (direction == ASCENDING) != earlier else "$lt"
            id_operator = operator + "e" if inclusive else operator
            rest = self._indexed(query, kind, field)
            if field == "_id":
                rest["_id"] = {id_operator: identity}
            else:
                rest["$or"] = [
                    {field: {operator: value}},
                    {field: value, "_id": {id_operator: identity}},
                ]
            return rest

        # No version means that a change is being saved right now.
        version = self._session.version()
        cache = None if version is None else self._session.cache()
        key = (node["_id"], group)
        if totals is None and cache is not None:
            totals = cache.counts(key, version=version)

        def counted(found: dict[str, int]) -> tuple[int, int]:
            result = found.get("folder", 0), sum(found.values())
            if cache is not None:
                cache.remember(version, counts=(key, result))
            return result

        start = position
        earlier = 0
        if around is not None:
            target = self._session.find_one(
                "nodes", dict(query, _id=around), {"kind": 1, field: 1}
            )
            if target is None:
                raise NotFoundError("Item not found in this folder")
            start = (target["kind"], target[field], target["_id"])
            earlier = self._session.db.nodes.count_documents(
                beyond(*start, earlier=True), session=self._session.session
            )

        # ``around`` names one item, so nobody asks for the same page twice.
        opened = (*key, field, direction, position, offset, limit, checksums)
        page = (
            cache.page(opened, version=version)
            if cache is not None and around is None
            else None
        )
        if page is not None:
            rows = list(page[0])
            folders, total = totals or page[1]
        elif offset:
            folders, total = totals or counted(
                {
                    row["_id"]: row["n"]
                    for row in self._session.db.nodes.aggregate(
                        self._count_stages(query), session=self._session.session
                    )
                }
            )
            rows = self._rows_at(query, ordering, offset, limit + 1, folders, total)
        else:
            files = dict(query, kind="file")
            if start is None:
                selections = [dict(query, kind="folder"), files]
            else:
                # ``around`` starts at the target itself, a cursor after it.
                selections = [beyond(*start, inclusive=around is not None)]
                if start[0] == "folder":
                    selections.append(files)
            if totals is not None and start is None:
                # Leave out a kind that this page cannot show.
                folders, total = totals
                selections = [
                    selection
                    for selection, needed in zip(
                        selections,
                        (folders > 0, total > folders and folders <= limit),
                        strict=True,
                    )
                    if needed
                ]
            # The first page counts the folder and its cursor carries the result.
            rows, counts = self._page_rows(
                selections,
                ordering,
                limit + 1,
                query if totals is None else None,
                CHECKSUM_PROJECTION if checksums else LIGHT_NODE_PROJECTION,
            )
            folders, total = totals or counted(counts)
        if page is None and cache is not None and around is None:
            cache.remember(version, page=(opened, (tuple(rows), (folders, total))))
        more = len(rows) > limit
        del rows[limit:]
        following = None
        if more:
            last = rows[-1]
            following = encode_cursor(
                sort, (last["kind"], last[field], last["_id"], folders, total)
            )
        result: dict[str, Any] = {
            "items": [
                self._listing_item(
                    row,
                    _join_path(resolved_path, row["_id"]),
                    shared=home is not None,
                    checksums=checksums,
                )
                for row in rows
            ],
            "total": total,
            "offset": offset,
            "next_cursor": following,
        }
        if around is not None:
            assert start is not None
            result["index"] = earlier + (folders if start[0] == "file" else 0)
        if position is None:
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
        share = None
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
            record = self._graph.file_record(node, resolved_path)
            if share is not None:
                # Lets the caller notice expiry without another lookup.
                record["share_expires_at"] = share["expires_at"]
            return record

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
            root
            for root, state in self._graph.deletion_states().items()
            if state == "pending"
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
        size: int = 1000,
    ):
        projection = (
            {field: 1 for field in ("name", "parent_id", "trashed", "group")}
            if count
            else LIGHT_NODE_PROJECTION
        )
        cursor = self._session.find("nodes", filters, projection).batch_size(size)
        if ordering:
            cursor = cursor.sort(ordering)
        with closing(cursor):
            for batch in batched(cursor, size, strict=False):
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
                    view,
                    needle,
                    filters,
                    deleting,
                    [("name_key", 1), ("_id", 1)],
                    size=1000 if limit is None else limit + 1,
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
        # Uploads and other changes that cannot alter this view do not count.
        if revision is not None and self._session.listing_revision != revision:
            raise StaleMarkedCursor
        with self._session.transaction(snapshot=True):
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
        # Read before the snapshot, so it can only be too old, never too new.
        revision = self._session.listing_revision
        if cursor_revision is not None and cursor_revision != revision:
            raise StaleMarkedCursor
        with self._session.transaction(snapshot=True):
            deleting = self._marked_deletions(view)
            kinds = (
                ("file",) if position and position[0] == "file" else ("folder", "file")
            )
            for kind in kinds:
                section = filters | {"kind": kind}
                if position and position[0] == kind:
                    section |= _marked_after(ordering, position[1])
                with closing(
                    self._marked_matches(
                        view, needle, section, deleting, ordering, size=limit + 1
                    )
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

        def change() -> dict[str, Any]:
            node, resolved_path, chain = self._graph.resolve(path)
            if node["_id"] == ROOT_ID:
                raise RootMutationError("the drive root cannot be starred")
            self._graph.ensure_mutable(chain)
            ensure_visible(chain)
            if bool(node.get("starred", False)) != starred:
                update = (
                    {"$set": {"starred": True}}
                    if starred
                    else {"$unset": {"starred": ""}}
                )
                namespace = self._session.namespace("nodes")
                self._session.apply(
                    [
                        (
                            "nodes",
                            UpdateOne(
                                {"_id": node["_id"]}, update, namespace=namespace
                            ),
                        )
                    ],
                    nodes=[node["_id"]],
                )
                if starred:
                    node["starred"] = True
                else:
                    node.pop("starred", None)
            return node_record(node, resolved_path)

        return self._session.run(change)

    def preview_states(self, item_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Which stored previews these files have, without checking their folders."""
        fields = "name", "size", "thumbnail", "poster", "storyboard", "preview_failures"
        with self._session.transaction():
            rows = self._session.find(
                "nodes",
                {"_id": {"$in": item_ids}, "kind": "file"},
                dict.fromkeys(fields, 1),
            )
            return {row["_id"]: row for row in rows}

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

        def position(node: dict[str, Any]) -> list[dict[str, Any]]:
            return [
                {"active_at": {"$lt": node["active_at"]}},
                {"active_at": node["active_at"], "_id": {"$lt": node["_id"]}},
            ]

        # One item more than the page shows whether another page follows.
        items: list[tuple[dict[str, Any], dict[str, Any]]] = []
        size = limit + 1
        with self._session.transaction():
            while len(items) <= limit:
                batch = list(
                    self._session.find("nodes", query, LIGHT_NODE_PROJECTION)
                    .sort([("active_at", -1), ("_id", -1)])
                    .limit(size)
                    .batch_size(size)
                )
                # Files inside trashed folders are skipped; one query finds the
                # folder paths for a whole batch.
                chains = self._graph.chains({node["parent_id"] for node in batch})
                for node in batch:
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
                    items.append((node, record))
                if len(batch) < size:
                    break
                query["$or"] = position(batch[-1])
                size = _RECENT_BATCH
        following = None
        if len(items) > limit:
            last = items[limit - 1][0]
            following = encode_cursor(
                "recent", (last["active_at"].isoformat(), last["_id"])
            )
        return {
            "items": [record for _, record in items[:limit]],
            "next_cursor": following,
        }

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

    def _folders_inside(self, home: str) -> list[str]:
        """This folder and every visible one below it, one request per level."""
        found, level = [home], [home]
        while level:
            level = sorted(
                row["_id"]
                for batch in batched(level, _SHARED_FOLDER_BATCH, strict=False)
                for row in self._session.find(
                    "nodes",
                    {
                        "parent_id": {"$in": list(batch)},
                        "trashed": False,
                        "kind": "folder",
                    },
                    {"_id": 1},
                )
            )
            found += level
        return found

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
        different = list(dict.fromkeys(words))
        for word in different:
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
        # The longest word usually has the fewest matches.
        longest = clauses[different.index(max(different, key=len))] if words else None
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
            home = home_chain[-1]["_id"] if home_chain else ROOT_ID
            matching: dict[str, Any] = {"$and": clauses}
            if not include_trashed or home_chain is not None:
                matching["trashed"] = False
            if home == ROOT_ID:
                # A link to the whole drive covers what the owner's search does.
                search = partial(self._search_matches, include_trashed=include_trashed)
            else:
                search = partial(
                    self._shared_matches,
                    self._folders_inside(home),
                    few=longest is not None and self._few_matches(longest),
                )
            candidates, chains, capped = search(matching)
            if capped:
                # Matches arrive in no useful order, so the best one may be among
                # those left out. Names that start with the query go first; in the
                # whole drive they have an index of their own.
                best, best_chains, _ = search(
                    matching
                    | {
                        "natural_name": {"$regex": "^" + re.escape(natural_name(query))}
                    },
                    by_name=True,
                )
                chains |= best_chains
                unique = {node["_id"]: node for node in (*best, *candidates)}
                candidates = list(unique.values())[:MAX_SEARCH_MATCHES]
            found = []
            for node in candidates:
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
                        node,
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
            items = []
            page = [node for *_, node in found[offset : offset + limit]]
            chains |= self._graph.chains(
                {node["parent_id"] for node in page} - chains.keys()
            )
            for node in page:
                chain = chains[node["parent_id"]]
                row = self._listing_item(
                    node,
                    _join_path(chain_path(chain), node["_id"]),
                    shared=home_chain is not None,
                )
                row["parent_names"] = [
                    item["name"]
                    # Folders above the shared one stay private.
                    for item in dropwhile(lambda item: item["_id"] != home, chain)
                    if item["_id"] != ROOT_ID
                ]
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

    def _search_matches(
        self,
        matching: dict[str, Any],
        *,
        include_trashed: bool,
        by_name: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[str, Chain], bool]:
        """Up to 1,000 visible matches, their folders, and whether more exist.

        They come in the order of the index that finds them. Any other order would
        make MongoDB read every match of a common word first.
        """
        size = MAX_SEARCH_MATCHES + 1
        chains: dict[str, Chain] = {}
        left_out: set[str] = set()
        batch: list[dict[str, Any]] = []
        found: list[dict[str, Any]] = []
        query = dict(matching)
        for _ in range(_SEARCH_ROUNDS):
            cursor = self._session.find("nodes", query, _SEARCH_FIELDS)
            if by_name:
                cursor = cursor.sort("natural_name", ASCENDING)
            batch = list(cursor.limit(size).batch_size(size))
            # One query for every parent folder chain, however many folders match.
            parents = {node["parent_id"] for node in batch if node["_id"] != ROOT_ID}
            chains |= self._graph.chains(parents - chains.keys())
            left_out |= {
                parent
                for parent in parents
                if parent not in chains
                or (not include_trashed and is_hidden(chains[parent]))
            }
            shown = parents - left_out
            found = [node for node in batch if node["parent_id"] in shown]
            if len(batch) < size or len(found) == size:
                break
            # Trashed folders took places of visible items, so ask without them.
            query["parent_id"] = {"$nin": list(left_out)}
        return found[:MAX_SEARCH_MATCHES], chains, len(batch) == size

    def _few_matches(self, clause: dict[str, Any]) -> bool:
        """Whether the whole drive has only a few items with this word."""
        count = self._session.db.nodes.count_documents(
            clause,
            limit=_FEW_MATCHES + 1,
            hint=_WORD_INDEX,
            session=self._session.session,
        )
        return count <= _FEW_MATCHES

    def _shared_matches(
        self,
        folders: list[str],
        matching: dict[str, Any],
        *,
        few: bool,
        by_name: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[str, Chain], bool]:
        """``_search_matches`` inside these folders only; the caller finds paths.

        It reads at most these folders or, with ``few``, the few matches. Matches
        elsewhere in the drive neither push out a shared one nor change how often
        it asks.
        """
        size = MAX_SEARCH_MATCHES + 1
        order = [("natural_name", 1), ("_id", 1)]
        index = _WORD_INDEX if few else _FOLDER_INDEX

        def read(query: dict[str, Any]):
            rows = self._session.find("nodes", query, _SEARCH_FIELDS, hint=index)
            return rows.sort(order) if by_name else rows

        found: list[dict[str, Any]] = []
        if few and len(folders) > _SHARED_FOLDER_BATCH:
            # One pass over the few matches is cheaper than one for each batch.
            inside = set(folders)
            with closing(read(matching)) as rows:
                shared = (row for row in rows if row["parent_id"] in inside)
                found += islice(shared, size)
        else:
            for batch in batched(folders, _SHARED_FOLDER_BATCH, strict=False):
                where = {"parent_id": {"$in": list(batch)}}
                found += read(matching | where).limit(size).batch_size(size)
                if by_name:
                    # The first names overall may be in any of the folders.
                    found.sort(key=itemgetter(*(field for field, _ in order)))
                    del found[size:]
                elif len(found) >= size:
                    break
        return found[:MAX_SEARCH_MATCHES], {}, len(found) >= size

"""Catalog shares, token authorization, and public open tracking."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from itertools import batched
from typing import Any, TypedDict

from pymongo import DeleteMany, InsertOne, UpdateMany, UpdateOne

from tgdrive.core.errors import (
    NotDirectoryError,
    NotFileError,
    NotFoundError,
    ValidationError,
)
from tgdrive.storage import store as _store_mod
from tgdrive.storage.catalog_common import (
    CatalogGraph,
    Chain,
    chain_path,
    decode_cursor,
    encode_cursor,
    ensure_visible,
    expiry_date,
    is_hidden,
)
from tgdrive.storage.catalog_session import CatalogSession, Statement
from tgdrive.storage.portable_catalog import validate_share_password_hash
from tgdrive.storage.store import (
    _SHARE_UNSET,
    ROOT_ID,
    ShareKind,
    _share_kind,
    _share_label,
    _validate_timestamp,
)

logger = logging.getLogger(__name__)

EXPIRED_SHARE_RETENTION = timedelta(days=30)
SHARE_OPEN_RETRY_WINDOW = timedelta(days=1)
# Visitor counts are collected in memory and saved together this often.
SHARE_OPEN_SAVE_SECONDS = 10
# Opens beyond this between two saves are not counted.
MAX_UNSAVED_OPENS = 1000
# With more links than this, each listing looks up only its own items.
MAX_REMEMBERED_LINKS = 10_000
# Older versions know a Download Link only by this label.
DOWNLOAD_LINK_LABEL = "Download link"
DOWNLOAD_LINK_IS_OPEN = (
    "Download Links cannot have a password. Create a Share Link instead."
)


def share_kind(row: dict[str, Any], node: dict[str, Any]) -> ShareKind:
    """Whether a link is a Share Link or a Download Link.

    A record without a kind is told apart by its label, item and password, like
    every link saved before v2.3. The kind is recorded only where those would
    give the wrong answer, when a link is created and whenever it is edited.
    Earlier 2.3 builds refuse to back up a drive with a link that has one, so new
    links stay free of it and going back to such a build keeps working.
    """
    if row.get("password_hash"):
        # Download Links never ask for a password. An older version that opened
        # this drive may have added one, and the link must stay protected.
        return "share"
    if "kind" in row:
        return _share_kind(row["kind"])
    labelled = row.get("label") == DOWNLOAD_LINK_LABEL and node["kind"] == "file"
    return "download" if labelled else "share"


class DownloadLinkState(TypedDict):
    link: dict[str, Any] | None
    # Whether an active Share Link with a password covers the file.
    password_link: bool


class ShareDenied(PermissionError):
    """A share token does not cover the requested folder."""


class SharePasswordRequired(PermissionError):
    """A valid, in-scope share needs a current password unlock."""


class CatalogShareDomain:
    """Share creation, listing, authorization, and revocation."""

    _DEFAULT_EXPIRY = object()

    def __init__(self, session: CatalogSession, graph: CatalogGraph):
        self._session = session
        self._graph = graph
        self._opens_lock = threading.Lock()
        self._opens: dict[str, str] = {}  # Hashed event ID to share ID.
        self._open_counts: Counter[str] = Counter()
        self._opens_timer: threading.Timer | None = None

    @staticmethod
    def share_hash(token: object) -> str | None:
        if not isinstance(token, str) or not token or len(token) > 1024:
            return None
        # The token's SHA-256 is the indexed lookup key.
        return hashlib.sha256(token.encode()).hexdigest()

    @staticmethod
    def unexpired_share(row: dict[str, Any] | None) -> dict[str, Any] | None:
        return (
            None
            if (
                row is None
                or (
                    row["expires_at"] is not None
                    and row["expires_at"] <= _store_mod._utc_now()
                )
            )
            else row
        )

    @staticmethod
    def default_share_expiry() -> str:
        return (
            (datetime.now(UTC) + timedelta(days=7))
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )

    def active_share(self, token: object) -> dict[str, Any] | None:
        digest = self.share_hash(token)
        if digest is None:
            return None
        return self.unexpired_share(
            self._session.find_one("shares", {"token_hash": digest})
        )

    @staticmethod
    def check_share_scope(
        chain: list[dict[str, Any]], row: dict[str, Any] | None, unlock
    ) -> dict[str, Any] | None:
        if row is None or not any(item["_id"] == row["node_id"] for item in chain):
            return None
        if "password_hash" in row and (
            unlock is None
            or not isinstance(row["password_hash"], str)
            or not unlock(row["password_hash"])
        ):
            raise SharePasswordRequired("This link requires a password.")
        return row

    def authorized_share(
        self, chain: list[dict[str, Any]], token: object, unlock
    ) -> dict[str, Any] | None:
        if is_hidden(chain):
            return None
        return self.check_share_scope(chain, self.active_share(token), unlock)

    def authorized_home(
        self, chain: list[dict[str, Any]], token: object, unlock=None
    ) -> str | None:
        row = self.authorized_share(chain, token, unlock)
        if row is None:
            return None
        ids = [item["_id"] for item in chain]
        return chain_path(chain[: ids.index(row["node_id"]) + 1])

    def create_share(
        self,
        path: str,
        *,
        expires_at: Any = _DEFAULT_EXPIRY,
        token_factory=None,
        label: str = "",
        replace_existing: bool = False,
        password_hash: str | None = None,
        kind: ShareKind = "share",
    ) -> tuple[str, dict[str, Any]]:
        """Create a link; returns its token and the listed record."""
        expiry = (
            self.default_share_expiry()
            if expires_at is self._DEFAULT_EXPIRY
            else _validate_timestamp(expires_at)
            if expires_at is not None
            else None
        )
        label = _share_label(label)
        kind = _share_kind(kind)
        if password_hash is not None:
            validate_share_password_hash(password_hash)
            if kind == "download":
                raise ValidationError(DOWNLOAD_LINK_IS_OPEN)
        created = _store_mod._utc_now()
        if expiry is not None and expiry <= created:
            raise ValidationError("Share expiry must be in the future")
        if kind == "download" and not label:
            label = DOWNLOAD_LINK_LABEL

        def change() -> tuple[str, dict[str, Any]]:
            node, _, chain = self._graph.resolve(path)
            ensure_visible(chain)
            if kind == "download" and node["kind"] != "file":
                raise ValidationError("Download Links are for files only.")
            self._graph.ensure_demo_mutable(chain, descendants=True)
            self._graph.ensure_mutable(chain)
            namespace = self._session.namespace("shares")
            statements: list[tuple[str, Statement]] = []
            if replace_existing:
                statements.append(
                    (
                        "shares",
                        DeleteMany({"node_id": node["_id"]}, namespace=namespace),
                    )
                )
            identity = secrets.token_urlsafe(16)
            token = (
                token_factory(identity) if token_factory else secrets.token_urlsafe(32)
            )
            row: dict[str, Any] = {
                "_id": identity,
                "id": identity,
                "node_id": node["_id"],
                "token_hash": hashlib.sha256(token.encode()).hexdigest(),
                "created_at": created,
                "expires_at": expiry,
                "open_count": 0,
                "opens_since": created,
                **({"label": label} if label else {}),
                **({"password_hash": password_hash} if password_hash else {}),
            }
            if share_kind(row, node) != kind:
                row["kind"] = kind
            if expiry is not None:
                row["expire_at"] = expiry_date(expiry) + EXPIRED_SHARE_RETENTION
            self._session.apply(
                [*statements, ("shares", InsertOne(row, namespace=namespace))]
            )
            return token, self._listed(row, chain, token_factory)

        return self._session.run(change)

    def _listed(
        self, row: dict[str, Any], chain: list[dict[str, Any]], token_factory
    ) -> dict[str, Any]:
        details = self._share_details(row, chain, token_factory)
        label = row.get("label", "")
        if details["kind"] == "download" and label == DOWNLOAD_LINK_LABEL:
            label = ""  # It says no more than the kind.
        return {
            "id": row["id"],
            "label": label,
            "node_id": row["node_id"],
            "path": chain_path(chain),
            **details,
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
        }

    def share(self, share_id: str, *, token_factory=None) -> dict[str, Any] | None:
        """The listed record of one active, visible link."""
        with self._session.transaction():
            row = self.unexpired_share(
                self._session.find_one("shares", {"_id": share_id})
            )
            if row is None:
                return None
            chain = self._graph.chains([row["node_id"]]).get(row["node_id"])
            if chain is None or is_hidden(chain):
                return None
            return self._listed(row, chain, token_factory)

    def _shared_ids(self, chains: Iterable[Chain]) -> set[str]:
        """The items on these paths that have an active link of their own."""
        identities = {row["_id"] for chain in chains for row in chain}
        return {
            row["node_id"]
            for row in self._session.find(
                "shares",
                {"node_id": {"$in": sorted(identities)}},
                {"node_id": 1, "expires_at": 1},
            )
            if self.unexpired_share(row) is not None
        }

    def _destinations(self, paths: Sequence[str]) -> list[Chain]:
        chains = []
        for node, _, chain in self._graph.resolve_all(paths):
            if node["kind"] != "folder":
                raise NotDirectoryError("Upload destination must be a folder")
            ensure_visible(chain)
            chains.append(chain)
        return chains

    def is_public(self, *paths: str) -> bool:
        """Whether an active link covers any of these visible folders."""
        with self._session.transaction():
            return bool(self._shared_ids(self._destinations(paths)))

    def move_adds_access(self, paths: Sequence[str], destination: str) -> bool:
        """Whether an active link would cover an item it did not cover before."""
        with self._session.transaction():
            shared = self._shared_ids(self._destinations([destination]))
            # Links on the item itself or inside it go with it and add nobody.
            return bool(shared) and any(
                not shared <= {row["_id"] for row in chain}
                for _, _, chain in self._graph.resolve_all(paths)
            )

    def count_active_links(self, paths: Sequence[str]) -> int:
        """Active links to these items or anything inside them.

        Moving the items to Trash revokes exactly these.
        """
        selected = {path.rstrip("/").rsplit("/", 1)[-1] for path in paths}
        total = 0
        with self._session.transaction(snapshot=True):
            links = self._session.find("shares", {}, {"node_id": 1, "expires_at": 1})
            for batch in batched(links, self._graph.batch_size, strict=False):
                active = Counter(
                    row["node_id"]
                    for row in batch
                    if self.unexpired_share(row) is not None
                )
                chains = self._graph.chains(set(active))
                total += sum(
                    count
                    for node, count in active.items()
                    if (chain := chains.get(node)) is not None
                    and not is_hidden(chain)
                    and not selected.isdisjoint(row["_id"] for row in chain)
                )
        return total

    def download_link(self, path: str, *, token_factory) -> DownloadLinkState:
        """What to tell the owner before copying a file's Download Link."""
        with self._session.transaction():
            # A complete file record is remembered, so asking again reads only links.
            node, _, chain = self._graph.resolve(path, full=True)
            if node["kind"] != "file":
                raise NotFileError("Not a file")
            ensure_visible(chain)
            covering = [
                row
                for row in self._session.find(
                    "shares", {"node_id": {"$in": [row["_id"] for row in chain]}}
                )
                if self.unexpired_share(row) is not None
            ]
            usable = [
                link
                for row in covering
                if row["node_id"] == node["_id"]
                and share_kind(row, node) == "download"
                and (link := self._listed(row, chain, token_factory))["copyable"]
            ]
        return {
            # A link without an expiry outlasts all others.
            "link": max(
                usable,
                key=lambda link: (link["expires_at"] is None, link["expires_at"] or ""),
                default=None,
            ),
            "password_link": any(row.get("password_hash") for row in covering),
        }

    def mark_shared(self, items: Iterable[dict[str, Any]]) -> None:
        """Add ``shared`` to every listed item that an active link covers."""
        covering = [
            (item, [item["id"], ROOT_ID, *filter(None, item["path"].split("/"))])
            for item in items
        ]
        links = self._links({identity for _, ids in covering for identity in ids})
        now = _store_mod._utc_now()
        for item, identities in covering:
            ends = {
                identity: links[identity]
                for identity in identities
                if identity in links and ((end := links[identity]) is None or end > now)
            }
            if ends:
                known = [end for end in ends.values() if end is not None]
                item["shared"] = {
                    "by": "link" if item["id"] in ends else "folder",
                    "expires_at": max(known) if len(known) == len(ends) else None,
                }

    def _links(self, identities: set[str]) -> dict[str, str | None]:
        """When the last link of each item ends; None is never. Has expired ones."""
        if not identities:
            return {}
        with self._session.transaction():
            version = self._session.version()
            cache = self._session.cache()
            if cache is not None and (known := cache.links()) is not None:
                return known
            whole = (
                cache is not None
                and self._session.db.shares.estimated_document_count()
                <= MAX_REMEMBERED_LINKS
            )
            links: dict[str, str | None] = {}
            for row in self._session.find(
                "shares",
                {} if whole else {"node_id": {"$in": sorted(identities)}},
                {"node_id": 1, "expires_at": 1},
            ):
                node, end = row["node_id"], row["expires_at"]
                earlier = links.get(node, "")
                links[node] = None if None in (end, earlier) else max(end, earlier)
            if whole and cache is not None:
                cache.remember(version, links=links)
            return links

    def list_shares_page(
        self,
        path: str | None = None,
        *,
        include_expired: bool = False,
        token_factory=None,
        limit: int | None = None,
        after: str | None = None,
    ) -> dict[str, Any]:
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 500):
            raise ValidationError("Invalid listing page size")
        with self._session.transaction(snapshot=True):
            query: dict[str, Any] = {}
            if path is not None:
                query["node_id"] = self._graph.resolve(path)[0]["_id"]
            if after is not None:
                _, key, identity = decode_cursor(after, "shares")
                query["$or"] = [
                    {"created_at": {"$gt": key}},
                    {"created_at": key, "_id": {"$gt": identity}},
                ]
            now = _store_mod._utc_now()
            result: list[dict[str, Any]] = []
            last = None
            size = 1000 if limit is None else limit + 1
            cursor = (
                self._session.find("shares", query)
                .sort([("created_at", 1), ("_id", 1)])
                .batch_size(size)
            )
            try:
                for batch in batched(cursor, size, strict=False):
                    active = [
                        row
                        for row in batch
                        if include_expired
                        or row["expires_at"] is None
                        or row["expires_at"] > now
                    ]
                    chains = self._graph.chains({row["node_id"] for row in active})
                    for row in active:
                        chain = chains.get(row["node_id"])
                        if chain is None:
                            raise NotFoundError("Item not found")
                        if is_hidden(chain):
                            continue
                        if limit is not None and len(result) == limit:
                            return {"shares": result, "next_cursor": last}
                        result.append(self._listed(row, chain, token_factory))
                        last = encode_cursor(
                            "shares", ("file", row["created_at"], row["_id"])
                        )
            finally:
                cursor.close()
            return {"shares": result, "next_cursor": None}

    def _share_details(
        self, row: dict[str, Any], chain: list[dict[str, Any]], factory
    ) -> dict[str, Any]:
        node, path = chain[-1], chain_path(chain)
        return {
            "name": node["name"],
            "kind": share_kind(row, node),
            "type": node["kind"],
            "size": node.get("size"),
            "folder_path": path.rsplit("/", 1)[0] or "/",
            "folder_label": " / ".join(["My Files", *(n["name"] for n in chain[1:-1])]),
            "password_required": bool(row.get("password_hash")),
            "open_count": row.get("open_count", 0) + self._open_counts[row["_id"]],
            "opens_since": row.get("opens_since"),
            "copyable": bool(
                factory
                and hmac.compare_digest(
                    row["token_hash"],
                    hashlib.sha256(factory(row["id"]).encode()).hexdigest(),
                )
            ),
        }

    def update_share(
        self,
        share_id: str,
        *,
        label: Any = _SHARE_UNSET,
        expires_at: Any = _SHARE_UNSET,
        password_hash: Any = _SHARE_UNSET,
    ) -> None:
        if label is not _SHARE_UNSET:
            label = _share_label(label)
        expiry = expires_at
        if password_hash is not _SHARE_UNSET and password_hash is not None:
            validate_share_password_hash(password_hash)
        if expires_at is not _SHARE_UNSET and expires_at is not None:
            expiry = _validate_timestamp(expires_at)
            if expiry <= _store_mod._utc_now():
                raise ValidationError("Link expiry must be in the future")

        def change_link() -> None:
            row = self._session.find_one("shares", {"_id": share_id})
            if row is None:
                raise NotFoundError("Link not found")
            chain = self._graph.ancestors(row["node_id"])
            ensure_visible(chain)
            self._graph.ensure_demo_mutable(chain, descendants=True)
            self._graph.ensure_mutable(chain)
            if label is expiry is password_hash is _SHARE_UNSET:
                return
            kind = share_kind(row, chain[-1])
            if kind == "download" and password_hash not in (_SHARE_UNSET, None):
                raise ValidationError(DOWNLOAD_LINK_IS_OPEN)
            change: dict[str, Any] = {}
            unset: dict[str, Any] = {}
            if expiry is not _SHARE_UNSET:
                change["expires_at"] = expiry
                if expiry is None:
                    unset["expire_at"] = ""
                else:
                    change["expire_at"] = expiry_date(expiry) + EXPIRED_SHARE_RETENTION
            if label is not _SHARE_UNSET:
                if label:
                    change["label"] = label
                else:
                    unset["label"] = ""
            if password_hash is not _SHARE_UNSET:
                if password_hash is None:
                    unset["password_hash"] = ""  # nosec B105 - MongoDB unset placeholder
                else:
                    change["password_hash"] = password_hash
            edited = {
                field: value
                for field, value in (row | change).items()
                if field not in unset
            }
            if share_kind(edited, chain[-1]) != kind:
                change["kind"] = kind
            update = {
                operator: fields
                for operator, fields in (("$set", change), ("$unset", unset))
                if fields
            }
            namespace = self._session.namespace("shares")
            self._session.apply(
                [
                    (
                        "shares",
                        UpdateOne({"_id": share_id}, update, namespace=namespace),
                    )
                ]
            )

        self._session.run(change_link)

    def revoke_share(self, share_id: str) -> bool:
        def change() -> bool:
            if share_id.startswith("/"):
                node, _, chain = self._graph.resolve(share_id)
                self._graph.ensure_demo_mutable(chain, descendants=True)
                query: dict[str, Any] = {"node_id": node["_id"]}
            else:
                row = self._session.find_one("shares", {"_id": share_id})
                if row is None:
                    return False
                self._graph.ensure_demo_mutable(
                    self._graph.ancestors(row["node_id"]), descendants=True
                )
                query = {"_id": share_id}
            removed = self._session.change("shares", "delete_many", query).deleted_count
            if removed:
                self._session.bump()
            return bool(removed)

        return self._session.run(change)

    def share_password_hash(self, token: object) -> str | None:
        def read() -> str | None:
            row = self.active_share(token)
            if row is None or is_hidden(self._graph.ancestors(row["node_id"])):
                raise ShareDenied("Invalid share link")
            value = row.get("password_hash")
            if value is not None:
                validate_share_password_hash(value)
            return value

        return self._session.consistent(read)

    def record_share_open(
        self, path: str, token: object, event_id: str, *, share_unlock=None
    ) -> None:
        """Count one visit. Counts are saved together a few seconds later."""

        def read() -> dict[str, Any] | None:
            row = self.active_share(token)
            if row is None:
                return None
            _, _, chain = self._graph.resolve(path)
            if is_hidden(chain):
                return None
            return self.check_share_scope(chain, row, share_unlock)

        row = self._session.consistent(read)
        if row is None:
            raise ShareDenied("Invalid share link")
        key = hashlib.sha256(f"{row['id']}:{event_id}".encode()).hexdigest()
        with self._opens_lock:
            if len(self._opens) < MAX_UNSAVED_OPENS and key not in self._opens:
                self._opens[key] = row["id"]
                self._open_counts[row["id"]] += 1
            if self._opens_timer is None:
                self._opens_timer = threading.Timer(
                    SHARE_OPEN_SAVE_SECONDS, self._save_opens_later
                )
                self._opens_timer.daemon = True
                self._opens_timer.start()

    def _save_opens_later(self) -> None:
        try:
            self.save_opens()
        except Exception:
            logger.warning("Could not save shared link opens; trying again later")

    def save_opens(self) -> None:
        """Save collected visits in one transaction, each event only once."""
        with self._opens_lock:
            opens, self._opens = self._opens, {}
            counted, self._open_counts = self._open_counts, Counter()
            if self._opens_timer is not None:
                self._opens_timer.cancel()
                self._opens_timer = None
        if not opens:
            return

        def change() -> None:
            known = {
                row["_id"]
                for row in self._session.find(
                    "share_open_events", {"_id": {"$in": sorted(opens)}}, {"_id": 1}
                )
            }
            new = {key: share for key, share in opens.items() if key not in known}
            if not new:
                return
            deadline = datetime.now(UTC) + SHARE_OPEN_RETRY_WINDOW
            self._session.change(
                "share_open_events",
                "insert_many",
                [{"_id": key, "expire_at": deadline} for key in new],
            )
            counts = Counter(new.values())
            shares = {"_id": {"$in": sorted(counts)}, "opens_since": {"$exists": False}}
            self._session.change(
                "shares",
                "bulk_write",
                [
                    UpdateMany(
                        shares, {"$set": {"opens_since": _store_mod._utc_now()}}
                    ),
                    *(
                        UpdateOne({"_id": share}, {"$inc": {"open_count": count}})
                        for share, count in counts.items()
                    ),
                ],
                listed=False,
            )

        try:
            self._session.run(change)
        except Exception:
            # The next visit starts another attempt.
            with self._opens_lock:
                self._opens = opens | self._opens
                self._open_counts += counted
            raise

    def authorize_directory(self, path: str, token: object, *, share_unlock=None):
        def read() -> str | None:
            node, _, chain = self._graph.resolve(path)
            if node["kind"] != "folder":
                raise NotDirectoryError("Not a directory")
            return self.authorized_home(chain, token, share_unlock)

        return self._session.consistent(read)

    def authorize_file(self, path: str, token: object, *, share_unlock=None) -> bool:
        def read() -> bool:
            node, _, chain = self._graph.resolve(path)
            if node["kind"] != "file":
                raise NotFileError("Not a file")
            return self.authorized_home(chain, token, share_unlock) is not None

        return self._session.consistent(read)

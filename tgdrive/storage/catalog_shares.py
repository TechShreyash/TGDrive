"""Catalog shares, token authorization, and public open tracking."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from itertools import batched
from typing import Any

from tgdrive.core.errors import (
    NotDirectoryError,
    NotFileError,
    NotFoundError,
    ValidationError,
)
from tgdrive.storage import store as _store_mod
from tgdrive.storage.catalog_common import (
    CatalogGraph,
    chain_path,
    decode_cursor,
    encode_cursor,
    ensure_visible,
    expiry_date,
    is_hidden,
)
from tgdrive.storage.catalog_session import CatalogSession
from tgdrive.storage.portable_catalog import validate_share_password_hash
from tgdrive.storage.store import (
    _SHARE_UNSET,
    ShareKind,
    _share_kind,
    _share_label,
    _validate_timestamp,
)

EXPIRED_SHARE_RETENTION = timedelta(days=30)
SHARE_OPEN_RETRY_WINDOW = timedelta(days=1)
DOWNLOAD_LINK_IS_OPEN = (
    "Download Links cannot have a password. Create a Share Link instead."
)


def share_kind(row: dict[str, Any], node: dict[str, Any]) -> ShareKind:
    """Whether a link is a Share Link or a Download Link.

    Links saved before the kind was recorded are told apart by the label, item
    and password they had then. ``update_share`` records the answer before any
    of those can change.
    """
    if "kind" in row:
        return _share_kind(row["kind"])
    older_download_link = (
        row.get("label") == "Download link"
        and node["kind"] == "file"
        and not row.get("password_hash")
    )
    return "download" if older_download_link else "share"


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
    ) -> str:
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
        with self._session.transaction(write=True):
            node, _, chain = self._graph.resolve(path)
            ensure_visible(chain)
            if kind == "download" and node["kind"] != "file":
                raise ValidationError("Download Links are for files only.")
            self._graph.ensure_demo_mutable(chain, descendants=True)
            self._graph.ensure_mutable(chain)
            if replace_existing:
                self._session.db.shares.delete_many(
                    {"node_id": node["_id"]}, session=self._session.session
                )
            identity = secrets.token_urlsafe(16)
            token = (
                token_factory(identity) if token_factory else secrets.token_urlsafe(32)
            )
            row: dict[str, Any] = {
                "_id": identity,
                "id": identity,
                "kind": kind,
                "node_id": node["_id"],
                "token_hash": hashlib.sha256(token.encode()).hexdigest(),
                "created_at": created,
                "expires_at": expiry,
                "open_count": 0,
                "opens_since": created,
                **({"label": label} if label else {}),
                **({"password_hash": password_hash} if password_hash else {}),
            }
            if expiry is not None:
                row["expire_at"] = expiry_date(expiry) + EXPIRED_SHARE_RETENTION
            self._session.db.shares.insert_one(row, session=self._session.session)
            self._session.bump()
            return token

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
            cursor = (
                self._session.find("shares", query)
                .sort([("created_at", 1), ("_id", 1)])
                .batch_size(100)
            )
            try:
                for batch in batched(cursor, 100, strict=False):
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
                        result.append(
                            {
                                "id": row["id"],
                                "label": row.get("label", ""),
                                "node_id": row["node_id"],
                                "path": chain_path(chain),
                                **self._share_details(row, chain, token_factory),
                                "created_at": row["created_at"],
                                "expires_at": row["expires_at"],
                            }
                        )
                        last = encode_cursor(
                            "shares", ("file", row["created_at"], row["_id"])
                        )
            finally:
                cursor.close()
            return {"shares": result, "next_cursor": None}

    @staticmethod
    def _share_details(
        row: dict[str, Any], chain: list[dict[str, Any]], factory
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
            "open_count": row.get("open_count", 0),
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
        with self._session.transaction(write=True):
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
            change: dict[str, Any] = {"kind": kind}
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
            update: dict[str, Any] = {"$set": change}
            if unset:
                update["$unset"] = unset
            self._session.db.shares.update_one(
                {"_id": share_id}, update, session=self._session.session
            )
            self._session.bump()

    def revoke_share(self, share_id: str) -> bool:
        with self._session.transaction(write=True):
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
            removed = self._session.db.shares.delete_many(
                query, session=self._session.session
            ).deleted_count
            if removed:
                self._session.bump()
            return bool(removed)

    def share_password_hash(self, token: object) -> str | None:
        with self._session.transaction():
            row = self.active_share(token)
            if row is None or is_hidden(self._graph.ancestors(row["node_id"])):
                raise ShareDenied("Invalid share link")
            value = row.get("password_hash")
            if value is not None:
                validate_share_password_hash(value)
            return value

    def record_share_open(
        self, path: str, token: object, event_id: str, *, share_unlock=None
    ) -> None:
        # Unknown tokens do not enter the write transaction.
        if self.active_share(token) is None:
            raise ShareDenied("Invalid share link")
        with self._session.transaction(write=True):
            _, _, chain = self._graph.resolve(path)
            row = self.authorized_share(chain, token, share_unlock)
            if row is None:
                raise ShareDenied("Invalid share link")
            key = hashlib.sha256(f"{row['id']}:{event_id}".encode()).hexdigest()
            if self._session.find_one("share_open_events", {"_id": key}):
                return
            self._session.db.share_open_events.insert_one(
                {
                    "_id": key,
                    "expire_at": datetime.now(UTC) + SHARE_OPEN_RETRY_WINDOW,
                },
                session=self._session.session,
            )
            update: dict[str, Any] = {"$inc": {"open_count": 1}}
            if "opens_since" not in row:
                update["$set"] = {"opens_since": _store_mod._utc_now()}
            self._session.db.shares.update_one(
                {"_id": row["id"]}, update, session=self._session.session
            )

    def authorize_directory(self, path: str, token: object, *, share_unlock=None):
        with self._session.transaction():
            node, _, chain = self._graph.resolve(path)
            if node["kind"] != "folder":
                raise NotDirectoryError("Not a directory")
            return self.authorized_home(chain, token, share_unlock)

    def authorize_file(self, path: str, token: object, *, share_unlock=None) -> bool:
        with self._session.transaction():
            node, _, chain = self._graph.resolve(path)
            if node["kind"] != "file":
                raise NotFileError("Not a file")
            return self.authorized_home(chain, token, share_unlock) is not None

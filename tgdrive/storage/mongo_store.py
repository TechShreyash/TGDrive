"""Native MongoDB catalog facade over decomposed internal domains.

MongoDB holds the catalog. Folder listings, names, search and shares use indexes,
ancestry is one ``$graphLookup`` and drive totals are counters updated inside each
write transaction. A bounded cache remembers folders and recent files between
changes (see ``catalog_cache``). TGDrive
imposes no item-count, depth or snapshot-size limit; MongoDB's storage is the
limit. Writes run in majority transactions fenced by the ownership lease.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from typing import Any, Literal

from pymongo import ASCENDING

from tgdrive.core.errors import CorruptStoreError, ValidationError
from tgdrive.storage import catalog_schema
from tgdrive.storage.catalog_common import (
    LIGHT_NODE_PROJECTION as _LIGHT,
)
from tgdrive.storage.catalog_common import CatalogGraph, chain_path
from tgdrive.storage.catalog_copies import CatalogCopyDomain, CopiedPage
from tgdrive.storage.catalog_deletions import CatalogDeletionDomain
from tgdrive.storage.catalog_listings import (
    CatalogListingsDomain,
    MarkedCounts,
    MarkedOrder,
    MarkedPage,
    MarkedSort,
    MarkedType,
    MarkedView,
)
from tgdrive.storage.catalog_names import CatalogNames, NamedPlace
from tgdrive.storage.catalog_progress import CatalogProgressDomain
from tgdrive.storage.catalog_session import CatalogSession
from tgdrive.storage.catalog_shares import CatalogShareDomain, DownloadLinkState
from tgdrive.storage.catalog_totals import CatalogTotals
from tgdrive.storage.catalog_tree import _UNSET as _PREVIEW_UNSET
from tgdrive.storage.catalog_tree import CatalogTreeDomain
from tgdrive.storage.mongo import DatabaseUnavailable, MongoBackend
from tgdrive.storage.portable_catalog import (
    CATALOG_TABLES,
    COUNTER_FIELDS,
    PortableCatalog,
)
from tgdrive.storage.store import (
    _SHARE_UNSET,
    MAX_NAME_LENGTH,
    ROOT_ID,
    SCHEMA_VERSION,
    ShareKind,
    _strict_int,
    _validate_channel_id,
    _validate_id,
)

logger = logging.getLogger(__name__)

__all__ = ["MongoStore"]


class MongoStore:
    backend_name = "mongodb"
    _DEFAULT_EXPIRY = CatalogShareDomain._DEFAULT_EXPIRY

    def __init__(self, backend: MongoBackend):
        self.backend = backend
        metadata = self._open_catalog(backend)
        self._catalog_session = CatalogSession(backend, metadata)
        self._graph = CatalogGraph(self._catalog_session)
        self._shares = CatalogShareDomain(self._catalog_session, self._graph)
        self._tree = CatalogTreeDomain(self._catalog_session, self._graph)
        self._listings = CatalogListingsDomain(
            self._catalog_session, self._graph, self._shares
        )
        self._names = CatalogNames(self._catalog_session, self._graph)
        self._progress = CatalogProgressDomain(self._catalog_session, self._graph)
        self._deletions = CatalogDeletionDomain(
            self._catalog_session, self._graph, self._tree
        )
        self._copies = CatalogCopyDomain(self._catalog_session, self._graph, self._tree)
        self._totals = CatalogTotals(self._catalog_session)
        self._catalog_session.totals_incomplete = self._totals.recount_soon
        if metadata.get("totals_pending"):
            self._totals.recount_soon()

    @staticmethod
    def _open_catalog(backend: MongoBackend) -> dict[str, Any]:
        """Check the saved catalog and bring it up to date, then read its totals."""
        metadata = backend.db.catalog.find_one({"_id": "catalog"})
        if metadata is None:
            raise CorruptStoreError(
                "MongoDB has no TGDrive catalog. Open owner recovery to "
                "restore a confirmed backup."
            )
        if metadata.get("schema_version") != SCHEMA_VERSION:
            raise CorruptStoreError(
                "This database uses an unsupported TGDrive catalog version. "
                "TGDrive upgrades 2.0-2.2 drives automatically at startup; "
                "check the startup log for the upgrade error."
            )
        try:
            root = backend.db.nodes.find_one({"_id": ROOT_ID}, _LIGHT)
            if (
                root is None
                or root.get("parent_id") is not None
                or root.get("kind") != "folder"
            ):
                raise CorruptStoreError("MongoDB catalog root is missing")
        except (KeyError, TypeError, AttributeError) as error:
            raise CorruptStoreError("Catalog contains a malformed record") from error
        if metadata.get("node_fields_version", 0) < 1:
            catalog_schema.migrate_node_fields(backend)
        if metadata.get("node_fields_version", 0) < 2:
            catalog_schema.backfill_natural_names(backend)
        catalog_schema.ensure_indexes(backend)
        catalog_schema.drop_stale_requests(backend, metadata)
        if metadata.get("totals_version", 0) < catalog_schema.TOTALS_VERSION:
            catalog_schema.repair_totals(backend)
        return backend.db.catalog.find_one({"_id": "catalog"}) or metadata

    # ----------------------------------------------------------- lifecycle

    @classmethod
    def create(
        cls,
        backend: MongoBackend,
        *,
        storage_channel: int | None = None,
        initial_settings: list[dict[str, Any]] | None = None,
    ) -> MongoStore:
        cls.initialize_catalog(
            backend,
            storage_channel=storage_channel,
            initial_settings=initial_settings,
        )
        return cls(backend)

    @classmethod
    def initialize_catalog(
        cls,
        backend: MongoBackend,
        *,
        storage_channel: int | None = None,
        initial_settings: list[dict[str, Any]] | None = None,
    ) -> None:
        """Commit a new catalog. Opening the store ensures its indexes."""
        catalog_schema.initialize_catalog(
            backend,
            storage_channel=storage_channel,
            initial_settings=initial_settings,
        )

    def close(self):
        try:
            self._shares.save_opens()
        except DatabaseUnavailable:
            logger.warning("Could not save the last shared link opens")
        finally:
            self._totals.close()
            self._catalog_session.close()

    # --------------------------------------------------------- transactions

    @property
    def _session(self):
        return self._catalog_session.session

    @contextmanager
    def _transaction(self, *, write=False, snapshot=False):
        with self._catalog_session.transaction(
            write=write, snapshot=snapshot
        ) as session:
            yield session

    @contextmanager
    def metadata_snapshot(self):
        """Several reads of one catalog state; writers do not wait for them."""
        with self._transaction(snapshot=True):
            yield

    @contextmanager
    def metadata_batch(self):
        """Several changes in one transaction; see ``metadata_change``."""
        with self._transaction(write=True):
            yield

    def metadata_change[T](self, change: Callable[[], T]) -> T:
        """Run several changes in one transaction, again after a brief conflict.

        ``change`` may run more than once, so it must only touch this store.
        """
        return self._catalog_session.run(change)

    @property
    def db(self):
        return self.backend.db

    # --------------------------------------------------------------- reads

    def cache_metadata_page(self, after_id, source_keys):
        """One small catalog page; return display labels, never access grants."""
        if after_id is not None:
            _validate_id(after_id, allow_root=True)
        wanted = {
            (_strict_int(message_id, "message_id", 1), _strict_int(size, "size", 0))
            for message_id, size in source_keys
        }
        if not wanted:
            return None, {}
        message_ids = sorted({message_id for message_id, _ in wanted})
        projection = {
            "_id": 1,
            "kind": 1,
            "name": 1,
            "message_id": 1,
            "size": 1,
            "poster.message_id": 1,
            "poster.size": 1,
            "thumbnail.message_id": 1,
            "thumbnail.size": 1,
            "storyboard.message_id": 1,
            "storyboard.size": 1,
            "parts": {
                "$map": {
                    "input": {
                        "$filter": {
                            "input": {"$ifNull": ["$parts", []]},
                            "as": "part",
                            "cond": {"$in": ["$$part.message_id", message_ids]},
                        }
                    },
                    "as": "part",
                    "in": {"message_id": "$$part.message_id", "size": "$$part.size"},
                }
            },
        }
        matches = {}

        def add(message_id, size, name, purpose):
            if type(message_id) is not int or type(size) is not int:
                return
            key, label = (message_id, size), (name, purpose)
            if key not in wanted:
                return
            matches[key] = (
                label if key not in matches or matches[key] == label else None
            )

        last_id = None
        with self._transaction():
            cursor = (
                self._catalog_session.find(
                    "nodes",
                    {"_id": {"$gt": after_id}} if after_id is not None else {},
                    projection,
                    max_time_ms=2000,
                )
                .sort("_id", ASCENDING)
                .limit(64)
                .batch_size(64)
            )
            try:
                for row in cursor:
                    last_id = row["_id"]
                    name = row.get("name")
                    if (
                        row.get("kind") != "file"
                        or not isinstance(name, str)
                        or not 0 < len(name) <= MAX_NAME_LENGTH
                    ):
                        continue
                    add(row.get("message_id"), row.get("size"), name, "original")
                    for part in row.get("parts") or []:
                        add(part.get("message_id"), part.get("size"), name, "original")
                    if poster := row.get("poster"):
                        add(
                            poster.get("message_id"), poster.get("size"), name, "poster"
                        )
                    if thumbnail := row.get("thumbnail"):
                        add(
                            thumbnail.get("message_id"),
                            thumbnail.get("size"),
                            name,
                            "thumbnail",
                        )
                    if storyboard := row.get("storyboard"):
                        add(
                            storyboard.get("message_id"),
                            storyboard.get("size"),
                            name,
                            "storyboard",
                        )
            finally:
                cursor.close()
        return last_id, matches

    @property
    def drive_id(self):
        return self._catalog_session.current_metadata()["drive_id"]

    @property
    def revision(self):
        """Rises with every saved change that can alter content or access."""
        return self._catalog_session.current_metadata()["revision"]

    @property
    def change_token(self) -> tuple[int, int]:
        """Equal tokens mean nothing that can alter access was saved in between.

        To keep an access decision, read the token first, then decide. It holds
        while the token is the same and ``backend.check_owner()`` passes. Links
        also expire by time, which changes no token.
        """
        return self._catalog_session.change_token

    @property
    def storage_channel_id(self):
        return self._catalog_session.current_metadata().get("storage_channel_id")

    def bind_storage_channel(self, channel_id):
        channel_id = _validate_channel_id(channel_id)

        def change() -> None:
            current = self.storage_channel_id
            if current == channel_id:
                return
            if current is not None:
                raise ValidationError(
                    "The drive belongs to a different storage channel"
                )
            self._catalog_session.change(
                "catalog",
                "update_one",
                {"_id": "catalog"},
                {"$set": {"storage_channel_id": channel_id}},
            )
            self._catalog_session.bump()

        self._catalog_session.run(change)

    def has_file_operation(self, operation_id, *, message_id=None):
        _validate_id(operation_id)
        if message_id is not None:
            message_id = _strict_int(message_id, "message_id", 1)
        with self._transaction():
            operation = self._catalog_session.find_one(
                "operations", {"_id": operation_id}
            )
            if operation is None:
                return False
            if message_id is None:
                return True
            node = self._catalog_session.find_one(
                "nodes", {"_id": operation["node_id"]}, {"message_id": 1}
            )
            return node is not None and node.get("message_id") == message_id

    def resolve_ids(self, item_ids) -> dict[str, str]:
        """Current path of each item that still exists, in one round trip."""
        with self._transaction():
            chains = self._graph.chains(set(item_ids))
            return {identity: chain_path(chain) for identity, chain in chains.items()}

    def resolve_id(self, item_id):
        _validate_id(item_id, allow_root=True)
        with self._transaction():
            return self._graph.path(item_id)

    def ensure_demo_files(self):
        return self._tree.ensure_demo_files()

    def transfer_location(self, operation_id, destination="/", *, completed=False):
        return self._tree.transfer_location(
            operation_id, destination, completed=completed
        )

    def transfer_locations(self, requests):
        return self._tree.transfer_locations(requests)

    def recent_folder_name(self, identity: str) -> str | None:
        return self._tree.recent_folder_name(identity)

    def upload_destination(self, path, *, directory_id=None):
        return self._tree.upload_destination(path, directory_id=directory_id)

    def get_directory(self, path, *, include_trashed=False):
        directory, _ = self._listings.whole_directory(
            path, include_trashed=include_trashed
        )
        return directory

    def get_shared_directory(self, path, token, *, share_unlock=None):
        """Read a legacy listing and its share home in one catalog snapshot."""
        return self._listings.whole_directory(
            path, share_token=token or "", share_unlock=share_unlock
        )

    def list_directory(self, path, *, include_trashed=False):
        return self.get_directory(path, include_trashed=include_trashed)["contents"]

    def list_page(
        self,
        path,
        *,
        offset=0,
        limit=100,
        sort="name",
        order="asc",
        after=None,
        group=None,
        share_token=None,
        share_unlock=None,
        around=None,
        checksums=False,
    ):
        """One indexed page of a folder; folders first, then the sort field."""
        return self._listings.list_page(
            path,
            offset=offset,
            limit=limit,
            sort=sort,
            order=order,
            after=after,
            group=group,
            share_token=share_token,
            share_unlock=share_unlock,
            around=around,
            checksums=checksums,
        )

    def get_file(
        self, path, *, include_trashed=False, share_token=None, share_unlock=None
    ):
        return self._listings.get_file(
            path,
            include_trashed=include_trashed,
            share_token=share_token,
            share_unlock=share_unlock,
        )

    # -------------------------------------------------------------- writes

    def prepare_folder_tree(self, destination, root_name, folders, client_request_id):
        return self._tree.prepare_folder_tree(
            destination, root_name, folders, client_request_id
        )

    def bind_folder_upload(
        self, parent_path: str, metadata: dict[str, Any]
    ) -> tuple[dict[str, str], dict[str, Any]]:
        """Bind a new file receipt to its prepared folder and current parent."""
        return self._tree.bind_folder_upload(parent_path, metadata)

    def rename(self, path, new_name):
        return self._tree.rename(path, new_name)

    def set_trashed(self, path, trashed):
        return self._tree.set_trashed(path, trashed)

    def set_trashed_many(self, paths, trashed):
        return self._tree.set_trashed_many(paths, trashed)

    def list_trash(self, query=""):
        return self.list_marked_page("trash", query)["contents"]

    def list_marked_page(self, view, query="", *, limit=None, after=None):
        return self._listings.list_marked_page(view, query, limit=limit, after=after)

    def marked_counts(
        self,
        view: MarkedView,
        query: str,
        group: MarkedType | None,
        *,
        revision: int | None = None,
    ) -> MarkedCounts:
        return self._listings.marked_counts(view, query, group, revision=revision)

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
        return self._listings.sorted_marked_page(
            view,
            query,
            sort=sort,
            order=order,
            group=group,
            limit=limit,
            after=after,
        )

    def set_starred(self, path, starred):
        return self._listings.set_starred(path, starred)

    # ---------------------------------------------------- reading progress

    def reader_progress(self, item_id, kind="video"):
        return self._progress.reader_progress(item_id, kind=kind)

    def reader_progress_summaries(self, item_ids, kind="video"):
        return self._progress.reader_progress_summaries(item_ids, kind=kind)

    def reader_progress_generation(self, item_id, kind="video"):
        return self._progress.generation(item_id, kind=kind)

    def begin_reader_progress(self, item_id, expected_generation, *, kind="video"):
        return self._progress.begin(
            item_id, expected_generation, kind=kind, now=time.time
        )

    def save_reader_progress(
        self,
        item_id: str,
        session_id: str,
        sequence: int,
        values: tuple[float, float] | tuple[int, int],
        *,
        kind: Literal["video", "pdf"] = "video",
        final: bool = False,
    ):
        return self._progress.save(
            item_id,
            session_id,
            sequence,
            values,
            kind=kind,
            final=final,
            now=time.time,
        )

    # -------------------------------------------------------------- recent

    def mark_opened(self, item_id):
        """Record that the owner opened a file, for Recent."""
        self._listings.mark_opened(item_id)

    def preview_states(self, item_ids):
        """Which stored previews these files have, without checking their folders."""
        return self._listings.preview_states(item_ids)

    def list_recent(self, *, limit=50, after=None, group=None):
        """Files by latest activity (opened or uploaded), one cursor page."""
        return self._listings.list_recent(limit=limit, after=after, group=group)

    # -------------------------------------------------------------- search

    def search_page(
        self,
        query,
        *,
        offset=0,
        limit=100,
        sort="name",
        order=None,
        include_trashed=False,
        share_token=None,
        share_unlock=None,
    ):
        return self._listings.search_page(
            query,
            offset=offset,
            limit=limit,
            sort=sort,
            order=order,
            include_trashed=include_trashed,
            share_token=share_token,
            share_unlock=share_unlock,
        )

    # ------------------------------------------------------ messages/delete

    def message_ids(self, path, *, include_trashed=False):
        return self._deletions.message_ids(path, include_trashed=include_trashed)

    def delete(self, path):
        return self._deletions.delete(path)

    def move(self, path, destination, *, conflict="keep_both"):
        return self._tree.move(path, destination, conflict=conflict)

    def move_many(self, paths, destination, *, conflict="keep_both"):
        return self._tree.move_many(paths, destination, conflict=conflict)

    def place(self, path, folder, name, *, replace=False):
        return self._tree.place(path, folder, name, replace=replace)

    # ------------------------------------------------------------------ copy

    def check_copy(self, paths, destination):
        """The items to copy and their new folder, or why this is not possible."""
        return self._copies.check(paths, destination)

    def copy_files(self, item_ids) -> int:
        return self._copies.files(item_ids)

    def add_copies(self, job_id, item_ids, parent_id, name=None, **options):
        """Copy items in one change; see ``CatalogCopyDomain.add``."""
        return self._copies.add(job_id, item_ids, parent_id, name, **options)

    def add_copied_page(self, job_id, folder_id, after, roots) -> CopiedPage:
        return self._copies.add_page(job_id, folder_id, after, roots)

    def finish_copy(self, job_id, item_id, parent_id, name):
        return self._copies.finish(job_id, item_id, parent_id, name)

    def folder_scope(self, folder_id: str) -> tuple[str, list[str]]:
        return self._names.folder_scope(folder_id)

    def find_named(self, names: Sequence[str], *, root_id: str = ROOT_ID) -> NamedPlace:
        return self._names.find(names, root_id=root_id)

    def find_named_in(self, folder_id: str, name: str) -> NamedPlace:
        return self._names.find_in(folder_id, name)

    # -------------------------------------------------------------- shares

    def create_share(
        self,
        path,
        *,
        expires_at=_DEFAULT_EXPIRY,
        token_factory=None,
        label="",
        replace_existing=False,
        password_hash=None,
        kind: ShareKind = "share",
    ):
        return self.create_share_record(
            path,
            expires_at=expires_at,
            token_factory=token_factory,
            label=label,
            replace_existing=replace_existing,
            password_hash=password_hash,
            kind=kind,
        )[0]

    def create_share_record(self, path, **options) -> tuple[str, dict[str, Any]]:
        """Create a link; returns its token and its entry in Shared Links."""
        return self._shares.create_share(path, **options)

    def share(self, share_id, *, token_factory=None) -> dict[str, Any] | None:
        """One active link as listed, or None."""
        return self._shares.share(share_id, token_factory=token_factory)

    def is_public(self, *paths: str) -> bool:
        """Whether an active link covers any of these folders."""
        return self._shares.is_public(*paths)

    def move_adds_access(self, paths: list[str], destination: str) -> bool:
        """Whether an active link would cover an item it did not cover before."""
        return self._shares.move_adds_access(paths, destination)

    def count_active_links(self, paths: list[str]) -> int:
        """Active links to these items or anything inside them."""
        return self._shares.count_active_links(paths)

    def download_link(self, path, *, token_factory) -> DownloadLinkState:
        """The file's Download Link that lasts longest, and its password notice."""
        return self._shares.download_link(path, token_factory=token_factory)

    def mark_shared(self, items):
        """Add ``shared`` to the listed items that an active link covers."""
        self._shares.mark_shared(items)

    def list_shares(self, path=None, *, include_expired=False, token_factory=None):
        return self.list_shares_page(
            path, include_expired=include_expired, token_factory=token_factory
        )["shares"]

    def list_shares_page(
        self,
        path=None,
        *,
        include_expired=False,
        token_factory=None,
        limit=None,
        after=None,
    ):
        return self._shares.list_shares_page(
            path,
            include_expired=include_expired,
            token_factory=token_factory,
            limit=limit,
            after=after,
        )

    def update_share(
        self,
        share_id,
        *,
        label=_SHARE_UNSET,
        expires_at=_SHARE_UNSET,
        password_hash=_SHARE_UNSET,
    ):
        return self._shares.update_share(
            share_id,
            label=label,
            expires_at=expires_at,
            password_hash=password_hash,
        )

    def revoke_share(self, share_id):
        return self._shares.revoke_share(share_id)

    def share_password_hash(self, token):
        return self._shares.share_password_hash(token)

    def record_share_open(self, path, token, event_id, *, share_unlock=None):
        return self._shares.record_share_open(
            path, token, event_id, share_unlock=share_unlock
        )

    def save_share_opens(self):
        """Save visits that are still collected in memory."""
        self._shares.save_opens()

    def authorize_directory(self, path, token, *, share_unlock=None):
        return self._shares.authorize_directory(path, token, share_unlock=share_unlock)

    def authorize_file(self, path, token, *, share_unlock=None):
        return self._shares.authorize_file(path, token, share_unlock=share_unlock)

    # ----------------------------------------------------------- deletions

    def validate_deletion(self, path):
        return self._deletions.validate_deletion(path)

    def validate_deletions(self, paths):
        return self._deletions.validate_deletions(paths)

    def begin_deletions(self, paths, *, channel_id=None):
        """Start deleting a selection permanently, all of it or nothing."""
        return self._deletions.begin_deletions(paths, channel_id=channel_id)

    def withdraw_deletions(self, intent_ids):
        """Take back new intents that no transfer works on."""
        return self._deletions.withdraw_deletions(intent_ids)

    def begin_deletion(self, path, *, channel_id=None):
        return self._deletions.begin_deletion(path, channel_id=channel_id)

    def deletion_intent(self, identity, *, include_completed=False):
        return self._deletions.deletion_intent(
            identity, include_completed=include_completed
        )

    def pending_deletions(self):
        return self._deletions.pending_deletions()

    def confirm_deletion_messages(self, intent_id, message_ids):
        return self._deletions.confirm_deletion_messages(intent_id, message_ids)

    def fail_deletion(self, intent_id, error):
        return self._deletions.fail_deletion(intent_id, error)

    def finish_deletion(self, intent_id, **options):
        """Forget a trashed subtree while retaining its Telegram documents."""
        return self._deletions.finish_deletion(intent_id, **options)

    # ------------------------------------------------------ export / stats

    def export(self):
        """Whole portable catalog, read in one snapshot transaction."""

        def read(session):
            return PortableCatalog.from_records(
                self.db.catalog.find_one({"_id": "catalog"}, session=session),
                *(
                    list(self.db[name].find({}, session=session))
                    for name in CATALOG_TABLES
                ),
            )

        if self._session is not None:
            return read(self._session)
        return self.backend.transaction(read)

    def statistics(self):
        """Drive totals; after a very large change they follow within seconds."""
        metadata = (
            self._catalog_session.find_one("catalog", {"_id": "catalog"})
            if self._session is not None
            else self.db.catalog.find_one({"_id": "catalog"})
        )
        if metadata is None:
            raise CorruptStoreError("MongoDB catalog metadata is missing")
        # Part of an uncounted folder can already be gone from Trash.
        return {name: max(0, metadata.get(name, 0)) for name in COUNTER_FIELDS}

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
        return self._tree.add_file(
            parent_path,
            name,
            message_id,
            size,
            operation_id=operation_id,
            keep_both=keep_both,
            parts=parts,
            sha256=sha256,
            poster=poster,
            thumbnail=thumbnail,
            storyboard=storyboard,
            preview_failures=preview_failures,
            identity=identity,
            replaces=replaces,
            trashed=trashed,
            modified_at=modified_at,
            checksums=checksums,
        )

    def set_modified(self, path: str, modified_at: str) -> None:
        self._tree.set_modified(path, modified_at)

    def set_file_previews(
        self,
        path: str,
        *,
        thumbnail: dict[str, Any] | None = _PREVIEW_UNSET,
        poster: dict[str, Any] | None = _PREVIEW_UNSET,
        storyboard: dict[str, Any] | None = _PREVIEW_UNSET,
        preview_failures: dict[str, str] | None = _PREVIEW_UNSET,
    ) -> dict[str, Any]:
        return self._tree.set_file_previews(
            path,
            thumbnail=thumbnail,
            poster=poster,
            storyboard=storyboard,
            preview_failures=preview_failures,
        )

    def create_folder(self, parent_path: str, name: str) -> dict[str, Any]:
        return self._tree.create_folder(parent_path, name)

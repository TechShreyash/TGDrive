"""Transaction, snapshot, and ownership-fenced write session for MongoStore."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from contextlib import contextmanager
from itertools import groupby
from typing import Any

from pymongo import DeleteMany, InsertOne, UpdateMany, UpdateOne

from tgdrive.core.errors import CorruptStoreError, DriveError
from tgdrive.storage.catalog_cache import CatalogCache
from tgdrive.storage.mongo import (
    CommitUnknown,
    DatabaseUnavailable,
    MongoBackend,
    TransactionConflict,
)

logger = logging.getLogger(__name__)

# A change that keeps meeting conflicts, for example during a database failover,
# is repeated for this long before the caller sees an error.
RETRY_SECONDS = 20

type Statement = InsertOne[Any] | UpdateOne | UpdateMany | DeleteMany


class _Change:
    """What one write transaction has done so far."""

    def __init__(self) -> None:
        # IDs whose remembered copies end with this commit; None means all.
        self.nodes: set[str] | None = set()
        self.deletions = False
        self.links = False
        # False while no Starred or Trash listing can look different.
        self.listed = False
        self.metadata: dict[str, Any] | None = None
        # Known only after a commit that MongoDB never answered is settled.
        self.saved: bool | None = None

    @property
    def touched(self) -> bool:
        return self.nodes is None or bool(self.nodes) or self.deletions or self.links

    def note(
        self, collection: str, nodes: Iterable[str] | None, *, listed: bool
    ) -> None:
        if collection == "deletions":
            self.deletions = self.listed = True
        elif collection == "shares":
            self.links |= listed
        elif collection == "nodes":
            if nodes is None or self.nodes is None:
                self.nodes = None
            else:
                self.nodes.update(nodes)
            self.listed |= listed


class CatalogSession:
    """Owns MongoDB session state, read snapshots, and unconditionally fenced writes."""

    def __init__(self, backend: MongoBackend, metadata: dict[str, Any]):
        self.backend = backend
        self._metadata = metadata
        self._lock = threading.RLock()
        self._local = threading.local()
        self._closed = False
        self._unconfirmed = 0
        # Called when a saved change was too large to count; see catalog_totals.
        self.totals_incomplete: Callable[[], object] = lambda: None
        # Stores opened on the same connection see each other's changes.
        self._cache: CatalogCache = (
            getattr(backend, "catalog_cache", None) or CatalogCache()
        )
        backend.catalog_cache = self._cache
        self._cache.reset(metadata["revision"])
        if getattr(backend, "catalog_unsettled", None) is not None:
            # The store before this one closed without an answer to its commit.
            self._settle_in_background()

    @property
    def db(self) -> Any:
        return self.backend.db

    @property
    def session(self) -> Any:
        return getattr(self._local, "session", None)

    @property
    def _pending(self) -> _Change | None:
        """The open write transaction's changes."""
        return getattr(self._local, "change", None)

    @property
    def writing(self) -> bool:
        """Whether this thread is inside a write transaction."""
        return self._pending is not None

    def close(self) -> None:
        self._closed = True

    def write(self, collection: str, operation: str, *args: Any, **kwargs: Any) -> Any:
        """Perform an ownership-fenced single write outside a multi-doc transaction.

        Only for fields that the catalog cache never remembers.
        """
        if self._closed:
            raise DatabaseUnavailable("The catalog is closed")
        self.backend.check_owner()
        return self.backend.write(self.db[collection], operation, *args, **kwargs)

    # -------------------------------------------------------- transactions

    def run[T](self, change: Callable[[], T]) -> T:
        """Run one catalog change in its own transaction, or join an open one.

        A transient conflict saved nothing, so the change simply runs again. When
        a commit was never answered, its outcome is looked up before replying.
        """
        if self.session is not None:
            return change()
        deadline = time.monotonic() + RETRY_SECONDS
        delay = 0.05
        while True:
            results: list[T] = []
            try:
                with self.transaction(write=True):
                    results.append(change())
                return results[0]
            except TransactionConflict:
                if time.monotonic() + delay >= deadline:
                    raise
            except CommitUnknown:
                saved = self._settled(self._local.unknown, deadline)
                if saved is None:
                    raise
                if saved:
                    return results[0]
            time.sleep(delay)
            delay = min(delay * 2, 1.0)

    @contextmanager
    def transaction(
        self, *, write: bool = False, snapshot: bool = False, remembered: bool = True
    ):
        """Open a write transaction, a read snapshot, or neither.

        A snapshot with ``remembered=False`` answers everything from MongoDB.
        """
        if self._closed:
            raise DatabaseUnavailable("The catalog is closed")
        if self.session is not None:
            # Nested work joins the open transaction; a failure aborts all of it.
            yield self.session
            return
        if not write:
            if snapshot:
                # Taken before the snapshot exists, so it can only be too old.
                version = self._cache.version() if remembered else None
                with self.backend.client.start_session(snapshot=True) as session:
                    self._local.session = session
                    self._local.version = version
                    try:
                        yield session
                    finally:
                        self._local.session = None
            else:
                yield None
            return
        with self._lock:
            self.settle()
            self.backend.check_owner()
            change = _Change()
            committing = noticed = False
            try:
                with self.backend.session_transaction() as session:
                    self._local.session = session
                    self._local.version = self._cache.version()
                    self._local.change = change
                    try:
                        # First, so ownership cannot move until the commit.
                        self.backend.fence(session)
                        yield session
                    finally:
                        self._local.session = self._local.change = None
                    # Reading positions and visit counts are never remembered.
                    noticed = change.touched or change.metadata is not None
                    if noticed:
                        self._cache.begin_commit()
                    committing = True
            except TransactionConflict:
                if committing and noticed:
                    self._cache.end_commit((), deletions=False, links=False)
                raise
            except BaseException:
                if committing:
                    self._outcome_unknown(change)
                raise
            # Forget old entries before publishing the new revision. A reader that
            # sees this revision can then never find an answer from before it.
            if noticed:
                self._cache.end_commit(
                    change.nodes, deletions=change.deletions, links=change.links
                )
            if change.metadata is not None:
                if change.listed:
                    self._cache.listing_revision = change.metadata["revision"]
                self._publish(change.metadata)

    def _publish(self, metadata: dict[str, Any]) -> None:
        self._metadata = metadata
        if metadata.get("totals_pending"):
            self.totals_incomplete()

    def _outcome_unknown(self, change: _Change) -> None:
        """Stop trusting local state until MongoDB shows what was saved."""
        self._unconfirmed += 1
        self._cache.suspend()
        self.backend.catalog_unsettled = self._local.unknown = change
        self._settle_in_background()

    def _settle_in_background(self) -> None:
        threading.Thread(
            target=self._settle_soon, name="catalog-settle", daemon=True
        ).start()

    def _settle_soon(self) -> None:
        while not self._closed and not getattr(self.backend, "ownership_lost", False):
            try:
                self.settle()
                return
            except DatabaseUnavailable:
                time.sleep(1)
            except Exception:
                logger.exception("Could not confirm the last catalog change")
                return

    def settle(self) -> None:
        """Wait out a commit with no known outcome, then reload the totals.

        That transaction locked the ownership document. This one changes the same
        document, so it can only succeed after the other was saved or dropped.
        """
        with self._lock:
            unknown: _Change | None = getattr(self.backend, "catalog_unsettled", None)
            if unknown is None:
                return
            try:
                with self.backend.session_transaction() as session:
                    self.backend.fence(session)
                    metadata = self.db.catalog.find_one(
                        {"_id": "catalog"}, session=session
                    )
            except CommitUnknown as error:
                raise DatabaseUnavailable(str(error)) from None
            if metadata is None:
                raise CorruptStoreError("MongoDB catalog metadata is missing")
            if unknown.metadata is not None:
                # Only this process raises the revision, once per change.
                unknown.saved = metadata["revision"] >= unknown.metadata["revision"]
            self._cache.reset(metadata["revision"])
            self._publish(metadata)
            self.backend.catalog_unsettled = None

    def _settled(self, change: _Change, deadline: float) -> bool | None:
        """Whether an unanswered commit was saved, or None if that is unclear."""
        while True:
            try:
                self.settle()
                return change.saved
            except TransactionConflict:
                if time.monotonic() >= deadline:
                    return None
                time.sleep(0.2)
            except DatabaseUnavailable:
                return None

    # ---------------------------------------------------- remembered reads

    def cache(self) -> CatalogCache | None:
        """The shared cache, or None while only MongoDB can answer correctly."""
        change = self._pending
        if (change is not None and change.touched) or (
            # This snapshot belongs to no remembered state.
            self.session is not None and self._local.version is None
        ):
            return None
        try:
            self.backend.check_owner()
        except DatabaseUnavailable:
            return None
        return self._cache

    def version(self) -> int | None:
        """The cache version that reads in this scope reflect."""
        return (
            self._local.version if self.session is not None else self._cache.version()
        )

    def consistent[T](self, read: Callable[[], T]) -> T:
        """Answer from one catalog state, even when ``read`` needs several requests.

        A decision about a public link must never combine an item's old location
        with newer contents, or the reverse. If the catalog changed meanwhile, the
        whole answer comes again from one MongoDB snapshot.
        """
        if self.session is not None:
            return read()
        if (cache := self.cache()) is not None and (
            version := cache.version()
        ) is not None:
            # Nothing changed here, and nobody else could have changed anything.
            def unchanged() -> bool:
                return self.cache() is cache and cache.version() == version

            try:
                result = read()
            except DriveError, PermissionError:
                if unchanged():
                    raise
            else:
                if unchanged():
                    return result
        with self.transaction(snapshot=True, remembered=False):
            return read()

    @property
    def change_token(self) -> tuple[int, int]:
        """In-memory value that differs once content or access may have changed."""
        return self._metadata["revision"], self._unconfirmed

    @property
    def listing_revision(self) -> int:
        """The last revision that could change a Starred or Trash listing."""
        return self._cache.listing_revision

    # ------------------------------------------------- transaction changes

    def namespace(self, collection: str) -> str:
        return f"{getattr(self.db, 'name', 'tgdrive')}.{collection}"

    def change(
        self,
        collection: str,
        operation: str,
        *args: Any,
        nodes: Iterable[str] | None = None,
        listed: bool = True,
        **kwargs: Any,
    ) -> Any:
        """Run one write in the open transaction.

        Every catalog write goes through here or ``apply``. For the ``nodes``
        collection, ``nodes`` names the changed items; leaving it out forgets
        all remembered items. ``listed=False`` keeps what listings show.
        """
        change = self._pending
        assert change is not None, "Catalog changes need a write transaction"
        change.note(collection, nodes, listed=listed)
        return getattr(self.db[collection], operation)(
            *args, session=self.session, **kwargs
        )

    def apply(
        self,
        statements: Sequence[tuple[str, Statement]],
        *,
        nodes: Iterable[str] | None = None,
        listed: bool = True,
        revisions: int = 1,
        **counters: int,
    ) -> None:
        """Run these writes in order together with the new revision and totals.

        Build each statement with ``namespace()``. MongoDB 8 takes them all in one
        command; older servers get one command per collection.
        """
        change = self._pending
        assert change is not None, "Catalog changes need a write transaction"
        for collection, _ in statements:
            change.note(collection, nodes, listed=listed)
        if getattr(self.backend, "single_commands", False):
            base = change.metadata or self._metadata
            increments = self._increments(revisions, counters)
            totals = UpdateOne(
                {"_id": "catalog", "revision": base["revision"]},
                {"$inc": increments},
                namespace=self.namespace("catalog"),
            )
            result = self.backend.client.bulk_write(
                [*(statement for _, statement in statements), totals],
                session=self.session,
                ordered=True,
                verbose_results=True,
            )
            if result.update_results[len(statements)].matched_count == 1:
                # Only this transaction can change them, so no read is needed.
                change.metadata = base | {
                    name: base.get(name, 0) + value
                    for name, value in increments.items()
                }
                return
        else:
            for collection, group in groupby(statements, key=lambda item: item[0]):
                self.db[collection].bulk_write(
                    [statement for _, statement in group],
                    ordered=True,
                    session=self.session,
                )
        self.bump(revisions=revisions, **counters)

    def _increments(self, revisions: int, counters: dict[str, int]) -> dict[str, int]:
        change = self._pending
        assert change is not None
        increments = {"revision": revisions, "backed_up_revision": revisions}
        if change.metadata is None and revisions:
            increments["generation"] = 1  # Once per transaction.
        if (change.metadata or self._metadata).get("deletion_requests"):
            increments["deletion_requests_revision"] = revisions
        increments.update({name: value for name, value in counters.items() if value})
        return increments

    def bump(self, *, revisions: int = 1, **counters: int) -> None:
        """Raise the catalog revision, once per changed item, and the totals.

        Every change that can alter access must do this: readers may keep an
        access decision while ``change_token`` stays the same and ``check_owner``
        passes. They must read the token before they decide, and still compare
        the expiry time of a link themselves.
        """
        change = self._pending
        assert change is not None, "Catalog changes need a write transaction"
        # One round trip updates the totals and returns them for publishing.
        change.metadata = self.db.catalog.find_one_and_update(
            {"_id": "catalog"},
            {"$inc": self._increments(revisions, counters)},
            session=self.session,
            return_document=True,
        )
        if change.metadata is None:
            raise CorruptStoreError("MongoDB catalog metadata is missing")

    def change_requests(self, update: dict[str, Any]) -> None:
        """Change ``deletion_requests`` in this transaction, after its ``bump``.

        The revision beside them stays equal to the catalog's. If it differs, an
        older version, which does not know the requests, has changed something.
        """
        change = self._pending
        assert change is not None and change.metadata is not None
        change.note("deletions", None, listed=True)
        stamp = {"deletion_requests_revision": change.metadata["revision"]}
        change.metadata = self.db.catalog.find_one_and_update(
            {"_id": "catalog"},
            update | {"$set": update.get("$set", {}) | stamp},
            session=self.session,
            return_document=True,
        )

    # --------------------------------------------------------------- reads

    @property
    def deletion_requests(self) -> dict[str, dict[str, Any]]:
        """Accepted deletions whose messages are not listed yet, by their ID."""
        change = self._pending
        metadata = (
            self.current_metadata()
            if change is None
            # Nobody else can have changed the catalog document.
            else change.metadata or self._metadata
        )
        return metadata.get("deletion_requests") or {}

    def current_metadata(self) -> dict[str, Any]:
        metadata = (
            self.find_one("catalog", {"_id": "catalog"})
            if self.session is not None
            else self._metadata
        )
        if metadata is None:
            raise CorruptStoreError("MongoDB catalog metadata is missing")
        return metadata

    def find(
        self, collection: str, query: dict[str, Any], projection=None, **options: Any
    ):
        return self.db[collection].find(
            query, projection, session=self.session, **options
        )

    def find_one(
        self, collection: str, query: dict[str, Any], projection=None
    ) -> dict[str, Any] | None:
        return self.db[collection].find_one(query, projection, session=self.session)

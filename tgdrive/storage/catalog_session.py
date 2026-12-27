"""Transaction, snapshot, and ownership-fenced write session for MongoStore."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any

from tgdrive.core.errors import CorruptStoreError
from tgdrive.storage.mongo import DatabaseUnavailable, MongoBackend


class CatalogSession:
    """Owns MongoDB session state, read snapshots, and unconditionally fenced writes."""

    def __init__(self, backend: MongoBackend, metadata: dict[str, Any]):
        self.backend = backend
        self._metadata = metadata
        self._lock = threading.RLock()
        self._local = threading.local()
        self._closed = False
        self._unconfirmed_writes = 0

    @property
    def db(self) -> Any:
        return self.backend.db

    @property
    def session(self) -> Any:
        return getattr(self._local, "session", None)

    def close(self) -> None:
        self._closed = True

    def write(self, collection: str, operation: str, *args: Any, **kwargs: Any) -> Any:
        """Perform an ownership-fenced single write outside a multi-doc transaction."""
        if self._closed:
            raise DatabaseUnavailable("The catalog is closed")
        self.backend.check_owner()
        return self.backend.write(self.db[collection], operation, *args, **kwargs)

    @contextmanager
    def transaction(self, *, write: bool = False, snapshot: bool = False):
        if self._closed:
            raise DatabaseUnavailable("The catalog is closed")
        if self.session is not None:
            # Nested work joins the open transaction; a failure aborts all of it.
            yield self.session
            return
        if not write:
            if snapshot:
                with self.backend.client.start_session(snapshot=True) as session:
                    self._local.session = session
                    try:
                        yield session
                    finally:
                        self._local.session = None
            else:
                yield None
            return
        with self._lock:
            self.backend.check_owner()
            with (
                self._count_unconfirmed(),
                self.backend.session_transaction() as session,
            ):
                self._local.session = session
                self._local.bumped_generation = False
                self._local.metadata = None
                try:
                    yield session
                    self.backend.fence(session)
                except BaseException:
                    self._local.metadata = None
                    raise
                finally:
                    self._local.session = None
                    self._local.bumped_generation = False
            # Publish the committed counters only after MongoDB acknowledged them.
            if committed := getattr(self._local, "metadata", None):
                self._metadata = committed
            self._local.metadata = None

    @contextmanager
    def _count_unconfirmed(self):
        try:
            yield
        except BaseException:
            # MongoDB may have committed even though its reply was lost.
            self._unconfirmed_writes += 1
            raise

    @property
    def change_token(self) -> tuple[int, int]:
        """In-memory value that differs once the catalog may have changed."""
        return self._metadata["revision"], self._unconfirmed_writes

    def current_metadata(self) -> dict[str, Any]:
        metadata = (
            self.find_one("catalog", {"_id": "catalog"})
            if self.session is not None
            else self._metadata
        )
        if metadata is None:
            raise CorruptStoreError("MongoDB catalog metadata is missing")
        return metadata

    def bump(self, **counters: int) -> None:
        changes: dict[str, int] = {"revision": 1, "backed_up_revision": 1}
        if not getattr(self._local, "bumped_generation", False):
            changes["generation"] = 1  # Once per committing transaction.
        for name, value in counters.items():
            if value:
                changes[name] = value
        # One round trip updates the totals and returns them for publishing.
        self._local.metadata = self.db.catalog.find_one_and_update(
            {"_id": "catalog"},
            {"$inc": changes},
            session=self.session,
            return_document=True,
        )
        self._local.bumped_generation = True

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

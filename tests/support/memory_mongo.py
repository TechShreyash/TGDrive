"""In-memory MongoDB adapter for the offline browser app."""

from __future__ import annotations

import threading
from contextlib import contextmanager

from tests.support.mongo_fixtures import FakeMongoBackend


class FixtureMongoBackend(FakeMongoBackend):
    """Share the catalog's fixture operations and enforce active write fencing."""

    def __init__(self):
        super().__init__()
        self._transaction = threading.local()

    @contextmanager
    def session_transaction(self):
        if getattr(self._transaction, "session", None) is not None:
            raise AssertionError("Nested fixture transactions are unsupported")
        with super().session_transaction() as session:
            self._transaction.session = session
            try:
                yield session
            finally:
                self._transaction.session = None

    def fence(self, session):
        if session is None or session is not getattr(
            self._transaction, "session", None
        ):
            raise AssertionError("Fixture fence requires its active transaction")

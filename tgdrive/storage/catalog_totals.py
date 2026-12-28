"""Finish the drive totals after changes that were too large to count at once.

Every change adds what it counted to the totals. Counting a very large folder would
keep all other changes waiting, so such a change only raises ``totals_pending`` in
the catalog document. A background thread then counts the whole drive in a snapshot
and adds the difference. Changes counted in the meantime are steps as well, so they
stay right. The mark survives a restart, and nothing depends on the last attempt.
"""

from __future__ import annotations

import logging
import threading
import time

from tgdrive.storage.catalog_schema import recount_totals
from tgdrive.storage.catalog_session import CatalogSession
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.portable_catalog import COUNTER_FIELDS

logger = logging.getLogger(__name__)

# One count then covers several large changes, or a change and its undo.
_DELAY_SECONDS = 1.0
_RETRY_SECONDS = 60.0


class CatalogTotals:
    """Owns the background recount of the drive totals."""

    def __init__(self, session: CatalogSession):
        self._session = session
        self._guard = threading.Lock()
        self._counting = threading.Lock()
        self._closed = threading.Event()
        self._wanted = self._running = False

    def close(self) -> None:
        self._closed.set()

    def recount_soon(self) -> None:
        """Count in the background; returns at once."""
        with self._guard:
            self._wanted = True
            if self._running or self._closed.is_set():
                return
            self._running = True
        threading.Thread(target=self._work, name="drive-totals", daemon=True).start()

    def _work(self) -> None:
        pause = _DELAY_SECONDS
        while True:
            if self._closed.wait(pause):
                return
            with self._guard:
                if not self._wanted:
                    self._running = False
                    return
                self._wanted = False
            started = time.monotonic()
            try:
                self.recount()
                # Use at most a third of the time, however often this is needed.
                pause = max(_DELAY_SECONDS, 2 * (time.monotonic() - started))
            except Exception as error:
                if self._closed.is_set():
                    return
                logger.warning(
                    "Could not count the drive totals yet; trying again later",
                    exc_info=not isinstance(error, DatabaseUnavailable),
                )
                pause = _RETRY_SECONDS
                with self._guard:
                    self._wanted = True

    def recount(self) -> None:
        """Count until no large change is left out of the totals."""
        with self._counting:
            while (found := self._count()) is not None:
                self._add(*found)

    def _count(self) -> tuple[int, dict[str, int]] | None:
        """What the totals of one saved state lack, or None if they are complete."""
        with self._session.transaction(snapshot=True, remembered=False) as snapshot:
            saved = self._session.current_metadata()
            if not (pending := saved.get("totals_pending")):
                return None
            counted = recount_totals(self._session.backend, session=snapshot)
        return pending, {
            name: counted[name] - saved.get(name, 0) for name in COUNTER_FIELDS
        }

    def _add(self, pending: int, missing: dict[str, int]) -> None:
        def change() -> None:
            # A further large change is not in this count, so count again.
            if self._session.current_metadata().get("totals_pending") != pending:
                return
            self._session.change(
                "catalog",
                "update_one",
                {"_id": "catalog"},
                # The field stays: a prepared restore must notice that only the
                # totals changed.
                {"$set": {"totals_pending": 0}},
            )
            # No item changed, so there is no new revision to back up or show.
            self._session.bump(revisions=0, **missing)

        self._session.run(change)

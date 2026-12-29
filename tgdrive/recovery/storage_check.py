"""Slow background checks: are all files, and the newest backup, really there?

One small request a minute looks for files whose stored parts are gone. Once a
week the pinned backup is downloaded, decrypted and staged like in a restore,
without changing anything. Between two rounds only one request an hour is sent,
which asks what is pinned.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from typing import Any

from tgdrive.core.concurrency import owned_worker
from tgdrive.recovery.missing_files import MissingFiles, lost_documents
from tgdrive.recovery.schedule import retry_seconds, timestamp
from tgdrive.recovery.stopping import WorkStopped
from tgdrive.replication.replica_state import parts_in

logger = logging.getLogger(__name__)

FIRST_CHECK_SECONDS = 10 * 60
PAUSE_SECONDS = 60
# A restore of a large drive finishes before every file was checked.
PAUSE_AFTER_RESTORE_SECONDS = 5
ROUND_SECONDS = 7 * 24 * 60 * 60
PIN_CHECK_SECONDS = 60 * 60
RETRY_FAILED_TEST_SECONDS = 24 * 60 * 60
LONGEST_PAUSE_SECONDS = 60 * 60
FILES_PER_STEP = 100
# A restart repeats at most this many steps.
STEPS_PER_SAVE = 10


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _elapsed(value, seconds: float) -> bool:
    """Return whether a saved time is this long ago, or in the future."""
    return not 0 <= time.time() - timestamp(value) < seconds


class StorageCheck:
    def __init__(self, protection):
        self._protection = protection
        self._progress: dict[str, Any] | None = None
        self._unsaved_steps = 0
        self._pin_check_at = 0.0

    @property
    def _journal(self):
        return self._protection.replica.journal

    async def run(self, store):
        delay: float = FIRST_CHECK_SECONDS
        failures = 0
        while True:
            await asyncio.sleep(delay)
            try:
                delay = await self.step(store)
                failures = 0
            except asyncio.CancelledError:
                raise
            except WorkStopped:
                return
            except Exception as error:
                failures += 1
                wait = getattr(error, "retry_after", 0) or getattr(error, "seconds", 0)
                delay = max(PAUSE_SECONDS, retry_seconds(failures), wait or 0)
                logger.info(
                    "Storage check will continue later (%s)", type(error).__name__
                )

    async def step(self, store) -> float:
        """Do one small piece of work and return the pause before the next one."""
        replica = self._protection.replica
        if replica is None or await asyncio.to_thread(lambda: replica.blocked):
            return LONGEST_PAUSE_SECONDS
        if await asyncio.to_thread(self._test_due) or await self._pin_is_lost():
            await self._test_backup()
            return PAUSE_SECONDS
        saved = await asyncio.to_thread(
            self._journal.get_many, {"document_check": None, "missing_files": None}
        )
        progress = self._progress or saved["document_check"] or {}
        restored = (saved["missing_files"] or {}).get("complete") is False
        if (
            "finished_at" in progress
            and not restored
            and not _elapsed(progress["finished_at"], ROUND_SECONDS)
        ):
            return LONGEST_PAUSE_SECONDS
        if "finished_at" in progress:
            progress = {}
        await self._check_page(store, progress)
        return PAUSE_AFTER_RESTORE_SECONDS if restored else PAUSE_SECONDS

    async def _check_page(self, store, progress):
        """Check the next files, in the order of their IDs."""
        nodes = self._protection.backend.db.nodes

        def page():
            wanted: dict[str, Any] = {"kind": "file"}
            if progress.get("after"):
                wanted["_id"] = {"$gt": progress["after"]}
            return list(nodes.find(wanted).sort("_id", 1).limit(FILES_PER_STEP))

        rows = await asyncio.to_thread(page)
        found = MissingFiles(progress.get("missing"))
        if not rows:
            await self._finish(found)
            return
        documents = [
            (part["message_id"], part["size"], row["_id"], row["name"], index < parts)
            for row in rows
            for parts in [len(row.get("parts") or [None])]
            for index, part in enumerate(parts_in(row))
        ]
        lost = await lost_documents(self._read, documents)
        if lost:
            lost, documents = await self._confirm(store, lost, documents)
        found.add(documents, lost)
        self._progress = {"after": rows[-1]["_id"], "missing": found.value()}
        self._unsaved_steps += 1
        if self._unsaved_steps >= STEPS_PER_SAVE:
            await self._save({"document_check": self._progress})

    async def _confirm(self, store, lost, documents):
        """Ask again before a file is listed: it can also have changed meanwhile."""
        protection = self._protection
        # Without access to the channel every message would look lost.
        await protection.verify_lineage(store)
        wanted = [document for document in documents if document[0] in lost]
        lost = await lost_documents(self._read, wanted)

        def current():
            identities = {document[2] for document in wanted}
            rows = protection.backend.db.nodes.find({"_id": {"$in": [*identities]}})
            return {
                (row["_id"], part["message_id"])
                for row in rows
                for part in parts_in(row)
            }

        used = await asyncio.to_thread(current)
        return lost, [
            document
            for document in documents
            if document[0] not in lost or (document[2], document[0]) in used
        ]

    async def _read(self, group):
        protection = self._protection
        async with protection.pool.lease() as client:
            messages = await client.get_messages(
                protection.settings.storage_channel,
                message_ids=[message for message, _ in group],
            )
        if len(messages) != len(group):
            raise RuntimeError("Telegram returned an incomplete list of messages")
        lost = {}
        for (identity, size), message in zip(group, messages, strict=True):
            document = getattr(message, "document", None)
            if document is None:
                lost[identity] = "missing"
            elif document.file_size != size:
                lost[identity] = "changed"
        return lost

    async def _finish(self, found):
        value = found.value()
        await self._save(
            {
                "missing_files": value | {"complete": True, "checked_at": _now()},
                "document_check": {"finished_at": _now()},
            }
        )
        if value["count"]:
            logger.warning(
                "%s stored files are missing in Telegram; see Backups", value["count"]
            )

    async def _save(self, values):
        if "document_check" in values:
            self._progress, self._unsaved_steps = None, 0
        await owned_worker(self._journal.set_many, values)

    def _test_due(self) -> bool:
        saved_at = self._protection.last_restore_point()
        test = self._journal.get("restore_test") or {}
        if not saved_at or not test:
            return bool(saved_at)
        if test["ok"]:
            return _elapsed(test["checked_at"], ROUND_SECONDS)
        # A failed test asks for a new backup, which is then tested as well.
        return saved_at > timestamp(test["checked_at"]) or _elapsed(
            test["checked_at"], RETRY_FAILED_TEST_SECONDS
        )

    async def _pin_is_lost(self) -> bool:
        """Look every hour whether a restore would find the newest backup."""
        if time.monotonic() < self._pin_check_at:
            return False
        test = await asyncio.to_thread(self._journal.get, "restore_test") or {}
        if not test.get("ok"):
            return False  # A failed test is repeated on its own.
        current, newest = await self._protection.pinned_and_newest()
        lost = bool(newest) and current != newest
        self._pin_check_at = time.monotonic() + PIN_CHECK_SECONDS
        return lost

    async def _test_backup(self):
        """Open the pinned backup the way a restore does, then discard it."""
        found = await self._protection.read_current_pin()
        drive_id = await asyncio.to_thread(self._protection.drive_id)
        problem = None
        if found is None:
            problem = "No TGDrive backup is pinned in the storage channel."
        elif found["drive_id"] is None:
            problem = (
                "The pinned backup cannot be opened. It is damaged, or was made with "
                "another ENCRYPTION_KEY."
            )
        elif found["drive_id"] != drive_id:
            problem = "The pinned backup belongs to another drive."
        elif found["message_id"] < found["newest"]:
            # Unpinning or deleting the newest message shows the one before it.
            problem = "An older backup is pinned instead of the newest one."
        elif 0 < found["newest"] < found["message_id"]:
            problem = "The pinned backup was made by another installation."
        await self._save(
            {
                "restore_test": {
                    "checked_at": _now(),
                    "ok": problem is None,
                    "revision": found["revision"] if found else None,
                    "files": found["files"] if found else None,
                    "error": problem,
                }
            }
        )
        if problem:
            logger.warning("The test of the pinned backup failed: %s", problem)
            self._protection.request_backup()

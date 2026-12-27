"""Notice deleted storage messages before someone opens the damaged file."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 24 * 60 * 60
CHECK_TIMEOUT_SECONDS = 10.0
# Telegram returns up to 100 messages for one request.
MESSAGES_PER_CHECK = 100


class StoredMessageCheck:
    """Look up a small random sample of stored files once a day."""

    def __init__(self) -> None:
        self._next = 0.0
        self.notice: str | None = None

    async def run(self, pool: Any, mongo: Any, channel: int) -> str | None:
        """Return the current warning; a failed lookup keeps the previous one."""
        if time.monotonic() < self._next:
            return self.notice
        self._next = time.monotonic() + CHECK_INTERVAL_SECONDS
        try:
            async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
                files = await asyncio.to_thread(sample_files, mongo)
                if not files:
                    return self.notice
                wanted = sorted(set().union(*files.values()))
                async with pool.lease() as client:
                    found = await client.get_messages(channel, message_ids=wanted)
                missing = {
                    identity
                    for identity, message in zip(wanted, found, strict=True)
                    if message is None or getattr(message, "empty", False)
                }
                damaged = [
                    identity
                    for identity, messages in files.items()
                    if not missing.isdisjoint(messages)
                ]
                if damaged:
                    # A file deleted during the lookup is not damaged.
                    damaged = await asyncio.to_thread(
                        mongo.db.nodes.distinct, "_id", {"_id": {"$in": damaged}}
                    )
        except Exception as error:
            logger.debug("Stored message check skipped: %s", type(error).__name__)
            return self.notice
        self.notice = (
            f"{len(damaged)} of {len(files)} checked files are missing from the "
            "storage channel. Do not clear or replace the channel. Restore these "
            "files from a confirmed independent copy, or upload them again. This "
            "check runs once a day."
            if damaged
            else None
        )
        if damaged:
            logger.warning(
                "Storage channel is missing messages of %d of %d checked files",
                len(damaged),
                len(files),
            )
        return self.notice


def sample_files(mongo: Any) -> dict[Any, set[int]]:
    """Message IDs of random stored files, together at most one request."""
    rows = mongo.db.nodes.aggregate(
        [
            {"$sample": {"size": MESSAGES_PER_CHECK}},
            {"$project": {"kind": 1, "message_id": 1, "parts.message_id": 1}},
        ]
    )
    files: dict[Any, set[int]] = {}
    total = 0
    for row in rows:
        if row.get("kind") != "file":
            continue
        messages = {row["message_id"]}
        messages.update(part["message_id"] for part in row.get("parts") or ())
        total += len(messages)
        if total > MESSAGES_PER_CHECK:
            break
        files[row["_id"]] = messages
    return files

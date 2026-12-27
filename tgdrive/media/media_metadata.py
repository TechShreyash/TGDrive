"""Shared Telegram message lookups, never an authorization cache."""

from __future__ import annotations

import asyncio
import time
import weakref
from collections import OrderedDict
from typing import Any

from tgdrive.core.concurrency import SingleFlight
from tgdrive.media.media_scheduler import (
    MediaPriorityScope,
    effective_priority,
    media_priority,
)
from tgdrive.media.port import MediaQueueFull

_FLIGHTS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop,
    SingleFlight[tuple[int, int, int], Any],
] = weakref.WeakKeyDictionary()

# Messages whose document the catalog identifies. Their file references stay
# valid for hours and the transport refreshes an expired one.
RECENT_MESSAGE_SECONDS = 300
MAX_RECENT_MESSAGES = 512


class RecentMessages:
    """Reuse an account's message for a few minutes, across seeks and ranges."""

    def __init__(self) -> None:
        # The entry keeps its client, so that id cannot be reused meanwhile.
        self._entries: OrderedDict[tuple[int, int, int], tuple[float, Any, Any]] = (
            OrderedDict()
        )

    async def get(self, client: Any, channel: int, message_id: int) -> Any:
        key = (id(client), channel, message_id)
        entry = self._entries.get(key)
        if entry is not None and entry[0] > time.monotonic():
            return entry[2]
        message = await get_message(client, channel, message_id)
        now = time.monotonic()
        self._entries.pop(key, None)
        while self._entries:
            oldest = next(iter(self._entries))
            if (
                len(self._entries) < MAX_RECENT_MESSAGES
                and self._entries[oldest][0] > now
            ):
                break
            del self._entries[oldest]
        self._entries[key] = (now + RECENT_MESSAGE_SECONDS, client, message)
        return message

    def forget(self, client: Any, channel: int, message_id: int) -> None:
        """Drop a message that failed, so the next read asks Telegram again."""
        self._entries.pop((id(client), channel, message_id), None)

    def clear(self) -> None:
        self._entries.clear()


async def get_message(
    client: Any, channel: int, message_id: int, *, playback: bool = False
) -> Any:
    inherited = "playback" if playback else media_priority.get()
    loop = asyncio.get_running_loop()
    flights = _FLIGHTS.get(loop)
    if flights is None:
        flights = SingleFlight()
        _FLIGHTS[loop] = flights
    pool = getattr(client, "_identity_pool", None)
    flights.max_pending = getattr(pool, "_max_media_queue", 256)
    key = (id(client), channel, message_id)

    def new_scope() -> MediaPriorityScope:
        return (
            inherited
            if isinstance(inherited, MediaPriorityScope)
            else MediaPriorityScope(inherited)
        )

    async def load(priority: MediaPriorityScope) -> Any:
        token = media_priority.set(priority)
        try:
            return await client.get_messages(channel, message_ids=message_id)
        finally:
            media_priority.reset(token)

    async def promote(scope: MediaPriorityScope) -> None:
        await scope.promote(effective_priority(inherited))

    return await flights.run(
        key,
        load,
        context_factory=new_scope,
        on_full=lambda: MediaQueueFull(retry_after=1),
        on_join=promote,
    )

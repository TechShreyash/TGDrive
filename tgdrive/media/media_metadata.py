"""Concurrent-only Telegram metadata coalescing, never an authorization cache."""

from __future__ import annotations

import asyncio
import weakref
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

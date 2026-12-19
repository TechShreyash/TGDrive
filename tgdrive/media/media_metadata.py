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
    tuple[
        SingleFlight[tuple[int, int, int], Any],
        dict[tuple[int, int, int], MediaPriorityScope],
    ],
] = weakref.WeakKeyDictionary()


async def get_message(
    client: Any, channel: int, message_id: int, *, playback: bool = False
) -> Any:
    inherited = "playback" if playback else media_priority.get()
    loop = asyncio.get_running_loop()
    entry = _FLIGHTS.get(loop)
    if entry is None:
        entry = (SingleFlight(), {})
        _FLIGHTS[loop] = entry
    flights, scopes = entry
    pool = getattr(client, "_identity_pool", None)
    flights.max_pending = getattr(pool, "_max_media_queue", 256)
    key = (id(client), channel, message_id)

    if key not in flights.flights:
        scopes[key] = (
            inherited
            if isinstance(inherited, MediaPriorityScope)
            else MediaPriorityScope(inherited)
        )

    async def load() -> Any:
        priority = scopes[key]
        token = media_priority.set(priority)
        try:
            return await client.get_messages(channel, message_ids=message_id)
        finally:
            media_priority.reset(token)

    async def promote() -> None:
        scope = scopes.get(key)
        if scope is not None:
            await scope.promote(effective_priority(inherited))

    def cleanup(_value: Any, _abandoned: bool) -> None:
        scopes.pop(key, None)

    try:
        return await flights.run(
            key,
            load,
            on_full=lambda: MediaQueueFull(retry_after=1),
            on_join=promote,
            on_complete=cleanup,
        )
    finally:
        if key not in flights.flights:
            scopes.pop(key, None)

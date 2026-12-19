"""Bounded, authorized reads of uploaded poster documents; never read the video."""

from __future__ import annotations

import asyncio
import hashlib
from contextlib import suppress
from typing import TypeGuard

from tgdrive.media import file_range
from tgdrive.media.generated_thumbnails import read, save
from tgdrive.media.media_reader import media_capacity_options
from tgdrive.media.port import (
    MediaError,
    TelegramFileNotFound,
    is_retryable_media_error,
)
from tgdrive.media.thumbnails import Thumbnail, ThumbnailBusy
from tgdrive.storage.file_parts import MAX_POSTER_BYTES, validate_poster


def poster_identity(data):
    poster = validate_poster(
        data.get("poster"), message_id=data["message_id"], parts=data.get("parts")
    )
    return tuple(sorted(poster.items())) if poster is not None else None


async def load_poster(*, pool, channel_id, poster, directory, authorize, name=""):
    def valid(content) -> TypeGuard[bytes]:
        return (
            isinstance(content, bytes)
            and 0 < len(content) == poster["size"] <= MAX_POSTER_BYTES
            and content.startswith(b"\xff\xd8\xff")
            and content.endswith(b"\xff\xd9")
            and hashlib.sha256(content).hexdigest() == poster["sha256"]
        )

    await authorize()
    content = await asyncio.to_thread(
        read, directory, channel_id, poster["message_id"], maximum=MAX_POSTER_BYTES
    )
    await authorize()
    if valid(content):
        return Thumbnail(content, "image/jpeg")
    # A virtual single part retains checksum and immutable document-id checks.
    source = {
        "message_id": poster["message_id"],
        "size": poster["size"],
        "parts": [{"index": 0, "offset": 0, **poster}],
    }
    if name:
        source.update(name=name, purpose="poster")
    try:
        content = await file_range.read_range(
            pool,
            channel_id,
            source,
            0,
            poster["size"],
            authorize,
            background=True,
        )
    except TelegramFileNotFound:
        return None
    except Exception as exc:
        if (
            isinstance(exc, (MediaError, ValueError))
            or is_retryable_media_error(pool, exc)
        ):
            raise ThumbnailBusy from exc
        raise
    await authorize()
    if not valid(content):
        return None
    with suppress(OSError):
        await asyncio.to_thread(
            save,
            directory,
            channel_id,
            poster["message_id"],
            content,
            maximum=MAX_POSTER_BYTES,
            **media_capacity_options(pool),
        )
    return Thumbnail(content, "image/jpeg")

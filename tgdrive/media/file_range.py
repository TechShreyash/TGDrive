"""Read an authorized range from a 1..N part Telegram-backed file."""

from __future__ import annotations

from contextlib import aclosing
from typing import Any

from tgdrive.media.logical_media import part_ranges, read_logical_range
from tgdrive.media.media_reader import media_cache_for
from tgdrive.media.port import MediaConflictError, TelegramFileNotFound
from tgdrive.media.ranges import ByteRange
from tgdrive.storage.file_parts import validate_parts


def normalize_parts(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Represent both single-part and multipart files as a 1..N part list."""
    if data.get("parts") is not None:
        return validate_parts(
            data["parts"], size=data["size"], message_id=data["message_id"]
        )
    return [
        {
            "index": 0,
            "offset": 0,
            "size": data["size"],
            "message_id": data["message_id"],
        }
    ]


async def read_range(
    pool,
    channel,
    data,
    start,
    count,
    authorize,
    *,
    background: bool = False,
    cache: Any = None,
):
    await authorize()
    single_part = data.get("parts") is None
    parts = normalize_parts(data)
    active_cache = cache
    if active_cache is None and callable(getattr(pool, "download_capacity", None)):
        active_cache = media_cache_for(pool)
    if active_cache is not None:
        active_cache.register_file(
            channel_id=channel,
            message_id=data["message_id"],
            size=data["size"],
            name=data.get("name", ""),
            parts=parts if not single_part else None,
            purpose=data.get("purpose", "original" if data.get("name") else "unknown"),
        )
    selection = ByteRange(start, start + count - 1, data["size"], is_partial=True)
    result = bytearray()
    try:
        async with aclosing(
            read_logical_range(
                pool,
                channel,
                part_ranges(parts, selection),
                authorize=authorize,
                background=background,
                cache=active_cache,
            )
        ) as stream:
            async for block in stream:
                result.extend(block)
    except TelegramFileNotFound as error:
        if single_part and "changed size" in str(error):
            raise MediaConflictError("The stored file changed. Reopen it.") from error
        raise
    if len(result) != count:
        raise MediaConflictError(
            "The file ended early. Reopen it or download the original."
        )
    await authorize()
    return bytes(result)

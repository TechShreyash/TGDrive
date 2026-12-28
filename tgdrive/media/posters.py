"""Bounded, authorized reads of uploaded poster documents; never read the video."""

from __future__ import annotations

import hashlib
from contextlib import suppress
from typing import TypeGuard

from tgdrive.media import file_range
from tgdrive.media.generated_thumbnails import read, save
from tgdrive.media.media_cache import disk_call
from tgdrive.media.media_reader import media_capacity_options
from tgdrive.media.port import (
    MediaError,
    TelegramFileNotFound,
    is_retryable_media_error,
)
from tgdrive.media.thumbnails import Thumbnail, ThumbnailBusy
from tgdrive.storage.file_parts import (
    MAX_POSTER_BYTES,
    MAX_STORYBOARD_BYTES,
    MAX_THUMBNAIL_BYTES,
    validate_poster,
    validate_storyboard,
    validate_thumbnail,
)


def poster_identity(data):
    poster = validate_poster(
        data.get("poster"), message_id=data["message_id"], parts=data.get("parts")
    )
    return tuple(sorted(poster.items())) if poster is not None else None


def thumbnail_identity(data):
    thumbnail = validate_thumbnail(
        data.get("thumbnail"),
        message_id=data["message_id"],
        parts=data.get("parts"),
        poster=data.get("poster"),
    )
    return tuple(sorted(thumbnail.items())) if thumbnail is not None else None


def storyboard_identity(data):
    storyboard = validate_storyboard(
        data.get("storyboard"),
        message_id=data["message_id"],
        parts=data.get("parts"),
        poster=data.get("poster"),
        thumbnail=data.get("thumbnail"),
    )
    return tuple(sorted(storyboard.items())) if storyboard is not None else None


def _checked(content, sidecar, max_bytes: int) -> TypeGuard[bytes]:
    return (
        isinstance(content, bytes)
        and 0 < len(content) == sidecar["size"] <= max_bytes
        and content.startswith(b"\xff\xd8\xff")
        and content.endswith(b"\xff\xd9")
        and hashlib.sha256(content).hexdigest() == sidecar["sha256"]
    )


_PART_FIELDS = ("message_id", "size", "sha256", "document_id", "nonce")


async def read_sidecar(
    *, directory, channel_id, sidecar, max_bytes: int
) -> Thumbnail | None:
    """A stored preview image from this server's disk, if it is there intact."""
    content = await disk_call(
        read, directory, channel_id, sidecar["message_id"], maximum=max_bytes
    )
    if _checked(content, sidecar, max_bytes):
        return Thumbnail(content, "image/jpeg")
    return None


async def _load_sidecar(
    *,
    pool,
    channel_id,
    sidecar,
    directory,
    authorize,
    max_bytes: int,
    purpose: str,
    name="",
    background: bool = False,
):
    await authorize()
    stored = await read_sidecar(
        directory=directory,
        channel_id=channel_id,
        sidecar=sidecar,
        max_bytes=max_bytes,
    )
    await authorize()
    if stored is not None:
        return stored
    # A virtual single part retains checksum and immutable document-id checks. The
    # reader refuses other fields, such as the grid of a storyboard.
    part = {key: sidecar[key] for key in _PART_FIELDS if key in sidecar}
    source = {
        "message_id": sidecar["message_id"],
        "size": sidecar["size"],
        "parts": [{"index": 0, "offset": 0, **part}],
    }
    if name:
        source.update(name=name, purpose=purpose)
    try:
        content = await file_range.read_range(
            pool,
            channel_id,
            source,
            0,
            sidecar["size"],
            authorize,
            # A viewer is waiting, so only rebuilds may yield to downloads.
            background=background,
        )
    except TelegramFileNotFound:
        return None
    except Exception as exc:
        if isinstance(exc, (MediaError, ValueError)) or is_retryable_media_error(
            pool, exc
        ):
            raise ThumbnailBusy from exc
        raise
    await authorize()
    if not _checked(content, sidecar, max_bytes):
        return None
    with suppress(OSError):
        await disk_call(
            save,
            directory,
            channel_id,
            sidecar["message_id"],
            content,
            maximum=max_bytes,
            **media_capacity_options(pool),
        )
    return Thumbnail(content, "image/jpeg")


async def load_poster(
    *, pool, channel_id, poster, directory, authorize, name="", background=False
):
    return await _load_sidecar(
        pool=pool,
        channel_id=channel_id,
        sidecar=poster,
        directory=directory,
        authorize=authorize,
        max_bytes=MAX_POSTER_BYTES,
        purpose="poster",
        name=name,
        background=background,
    )


async def load_thumbnail_document(
    *, pool, channel_id, thumbnail, directory, authorize, name=""
):
    return await _load_sidecar(
        pool=pool,
        channel_id=channel_id,
        sidecar=thumbnail,
        directory=directory,
        authorize=authorize,
        max_bytes=MAX_THUMBNAIL_BYTES,
        purpose="thumbnail",
        name=name,
    )


async def load_storyboard(
    *, pool, channel_id, storyboard, directory, authorize, name=""
):
    return await _load_sidecar(
        pool=pool,
        channel_id=channel_id,
        sidecar=storyboard,
        directory=directory,
        authorize=authorize,
        max_bytes=MAX_STORYBOARD_BYTES,
        purpose="storyboard",
        name=name,
    )

"""Pure validation for logical-file parts and their optional poster sidecar."""

from __future__ import annotations

import math
import re
from typing import Any

from tgdrive.core.errors import ValidationError

MAX_FILE_SIZE = (1 << 63) - 1
MAX_THUMBNAIL_BYTES = 64 * 1024
MAX_POSTER_BYTES = 1024 * 1024
MAX_STORYBOARD_BYTES = 1024 * 1024
STORYBOARD_TILE_SIZE = (240, 150)
STORYBOARD_MAX_COLS = 10
STORYBOARD_MAX_ROWS = 10
STORYBOARD_MAX_FRAMES = 100
STORYBOARD_META_KEYS = frozenset(
    {"cols", "rows", "count", "interval_sec", "tile_w", "tile_h"}
)
PREVIEW_FAILURE_KINDS = frozenset({"thumbnail", "poster", "storyboard"})
_PART_KEYS = {"index", "offset", "size", "message_id", "sha256"}
_OPTIONAL_KEYS = {"document_id", "nonce"}
_SHA256 = re.compile(r"[0-9a-fA-F]{64}")
_NONCE = re.compile(r"[0-9a-f]{32}")


def _validate_nonce(record: dict[str, Any]) -> None:
    if "nonce" in record and (
        not isinstance(record["nonce"], str) or not _NONCE.fullmatch(record["nonce"])
    ):
        raise ValidationError("nonce must contain exactly 32 lowercase hex characters")


def validate_sha256(value: Any, *, optional: bool = True) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValidationError("sha256 must contain exactly 64 hexadecimal characters")
    return value.lower()


def _validate_sidecar(
    name: str,
    value: Any,
    *,
    max_bytes: int,
    max_label: str,
    message_id: int,
    parts: list[dict[str, Any]] | None = None,
    other_sidecars: list[dict[str, Any] | None]
    | tuple[dict[str, Any] | None, ...] = (),
    extra_required: frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    if value is None:
        return None
    required = {"message_id", "size", "sha256"} | extra_required
    if (
        not isinstance(value, dict)
        or not required <= value.keys()
        or value.keys() - required - _OPTIONAL_KEYS
    ):
        raise ValidationError(f"{name} has missing or unknown fields")
    _validate_nonce(value)
    if (
        type(value["message_id"]) is not int
        or not 0 < value["message_id"] <= MAX_FILE_SIZE
        or type(value["size"]) is not int
        or not 0 < value["size"] <= max_bytes
    ):
        raise ValidationError(
            f"{name} must have a positive message id and size up to {max_label}"
        )
    if value["message_id"] == message_id or any(
        value["message_id"] == part["message_id"] for part in parts or []
    ):
        raise ValidationError(f"{name} cannot reuse an original file message")
    if any(
        sidecar is not None and value["message_id"] == sidecar.get("message_id")
        for sidecar in other_sidecars
    ):
        raise ValidationError(f"{name} cannot reuse another preview message")
    if "document_id" in value and (
        type(value["document_id"]) is not int
        or value["document_id"] == 0
        or not -(1 << 63) <= value["document_id"] < (1 << 63)
    ):
        raise ValidationError(
            f"{name} document_id must be a non-zero signed 64-bit integer"
        )
    return {**value, "sha256": validate_sha256(value["sha256"], optional=False)}


def validate_storyboard_meta(value: dict[str, Any]) -> None:
    """Validate Storyboard grid layout metadata."""
    cols, rows, count = value.get("cols"), value.get("rows"), value.get("count")
    tile_w, tile_h = value.get("tile_w"), value.get("tile_h")
    interval_sec = value.get("interval_sec")
    if (
        type(cols) is not int
        or not 1 <= cols <= STORYBOARD_MAX_COLS
        or type(rows) is not int
        or not 1 <= rows <= STORYBOARD_MAX_ROWS
        or type(count) is not int
        or not 1 <= count <= cols * rows <= STORYBOARD_MAX_FRAMES
        or type(tile_w) is not int
        or tile_w <= 0
        or type(tile_h) is not int
        or tile_h <= 0
        or not isinstance(interval_sec, (int, float))
        or isinstance(interval_sec, bool)
        or not math.isfinite(interval_sec)
        or interval_sec <= 0
    ):
        raise ValidationError("storyboard grid metadata is invalid")


def validate_poster(
    value: Any,
    *,
    message_id: int,
    parts: list[dict[str, Any]] | None = None,
    thumbnail: dict[str, Any] | None = None,
    storyboard: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    return _validate_sidecar(
        "poster",
        value,
        max_bytes=MAX_POSTER_BYTES,
        max_label="1 MiB",
        message_id=message_id,
        parts=parts,
        other_sidecars=[thumbnail, storyboard],
    )


def validate_thumbnail(
    value: Any,
    *,
    message_id: int,
    parts: list[dict[str, Any]] | None = None,
    poster: dict[str, Any] | None = None,
    storyboard: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    return _validate_sidecar(
        "thumbnail",
        value,
        max_bytes=MAX_THUMBNAIL_BYTES,
        max_label="64 KiB",
        message_id=message_id,
        parts=parts,
        other_sidecars=[poster, storyboard],
    )


def validate_storyboard(
    value: Any,
    *,
    message_id: int,
    parts: list[dict[str, Any]] | None = None,
    poster: dict[str, Any] | None = None,
    thumbnail: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    result = _validate_sidecar(
        "storyboard",
        value,
        max_bytes=MAX_STORYBOARD_BYTES,
        max_label="1 MiB",
        message_id=message_id,
        parts=parts,
        other_sidecars=[poster, thumbnail],
        extra_required=STORYBOARD_META_KEYS,
    )
    if result is not None:
        validate_storyboard_meta(result)
    return result


def current_storyboard(data: dict[str, Any]) -> dict[str, Any] | None:
    """The 16:10 Storyboard, or None: sheets in an older shape count as missing."""
    storyboard = data.get("storyboard")
    if (
        storyboard is None
        or (storyboard["tile_w"], storyboard["tile_h"]) != STORYBOARD_TILE_SIZE
    ):
        return None
    return storyboard


def validate_preview_failures(value: Any) -> dict[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or not value:
        raise ValidationError("preview_failures must be a non-empty object")
    if value.keys() - PREVIEW_FAILURE_KINDS:
        raise ValidationError("preview_failures has unknown preview kind")
    result: dict[str, str] = {}
    for key, reason in value.items():
        if not isinstance(reason, str) or not 0 < len(reason.strip()) <= 256:
            raise ValidationError(
                "preview_failures values must be non-empty strings up to 256 characters"
            )
        result[key] = reason.strip()
    return result


def validate_parts(parts: Any, *, size: int, message_id: int) -> list[dict[str, Any]]:
    """Return independent canonical records; reject gaps, overlaps and aliases."""
    if type(size) is not int or not 0 < size <= MAX_FILE_SIZE:
        raise ValidationError("multipart file size must be a positive 64-bit integer")
    if type(message_id) is not int or not 0 < message_id <= MAX_FILE_SIZE:
        raise ValidationError("multipart anchor must be a positive message id")
    if not isinstance(parts, list) or not parts:
        raise ValidationError("file parts must contain at least one record")
    result = []
    offset = 0
    identities = set()
    for index, part in enumerate(parts):
        if (
            not isinstance(part, dict)
            or not set(part) >= _PART_KEYS
            or set(part) - _PART_KEYS - _OPTIONAL_KEYS
        ):
            raise ValidationError("file part has missing or unknown fields")
        if any(
            type(part[key]) is not int
            for key in ("index", "offset", "size", "message_id")
        ):
            raise ValidationError("file part offsets, sizes and ids must be integers")
        if part["index"] != index or part["offset"] != offset:
            raise ValidationError(
                "file parts must be contiguous and start at index/offset zero"
            )
        if (
            not 0 < part["size"] <= MAX_FILE_SIZE
            or not 0 < part["message_id"] <= MAX_FILE_SIZE
        ):
            raise ValidationError(
                "file part size and message id must be positive 64-bit integers"
            )
        if "document_id" in part and (
            type(part["document_id"]) is not int
            or part["document_id"] == 0
            or not -(1 << 63) <= part["document_id"] < (1 << 63)
        ):
            raise ValidationError(
                "document_id must be a non-zero signed 64-bit integer"
            )
        _validate_nonce(part)
        if part["message_id"] in identities:
            raise ValidationError("file parts cannot repeat a Telegram message")
        identities.add(part["message_id"])
        offset += part["size"]
        if offset > size:
            raise ValidationError("file parts exceed the logical file size")
        result.append(
            {**part, "sha256": validate_sha256(part["sha256"], optional=False)}
        )
    if offset != size or result[0]["message_id"] != message_id:
        raise ValidationError(
            "file parts must match the logical size and first message id"
        )
    return result

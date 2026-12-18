"""Bounded owner reading and playback progress metadata stored on file nodes."""

from __future__ import annotations

import math
import mimetypes
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from tgdrive.core.errors import ValidationError

ReaderKind = Literal["video", "pdf"]

SAVE_INTERVAL_SECONDS = 5
MAX_SUMMARY_FILES = 128
MAX_SEQUENCE = 2**53 - 1
MAX_PDF_PAGES = 10_000
SESSION_PATTERN = r"[A-Za-z0-9_-]{32}"


class ReaderProgressError(RuntimeError):
    """Conflict or pacing failure while acquiring or saving reader progress."""

    def __init__(
        self,
        detail: str,
        *,
        code: str,
        status: int = 409,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(detail)
        self.code = code
        self.status = status
        self.retry_after = retry_after


def _seconds(value: Any, name: str, *, positive: bool = False) -> int | float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or abs(value) > 1.7976931348623157e308
        or not math.isfinite(value)
        or value < 0
        or (positive and value == 0)
    ):
        kind = "positive" if positive else "nonnegative"
        raise ValidationError(f"{name} must be a finite {kind} number")
    return value


def position_record(
    position_seconds: Any, duration_seconds: Any, updated_at: Any
) -> dict[str, int | float]:
    """Validate and construct a video playback position record."""
    _seconds(position_seconds, "position_seconds")
    _seconds(duration_seconds, "duration_seconds", positive=True)
    _seconds(updated_at, "updated_at")
    if position_seconds > duration_seconds:
        raise ValidationError("position_seconds cannot exceed duration_seconds")
    return {
        "position_seconds": position_seconds,
        "duration_seconds": duration_seconds,
        "updated_at": updated_at,
    }


def page_record(
    page_number: Any, page_count: Any, updated_at: Any
) -> dict[str, int | float]:
    """Validate and construct a PDF page position record."""
    if (
        isinstance(page_number, bool)
        or not isinstance(page_number, int)
        or isinstance(page_count, bool)
        or not isinstance(page_count, int)
        or not 1 <= page_number <= page_count <= MAX_PDF_PAGES
    ):
        raise ValidationError("PDF pages must be integers within 1..page_count<=10000")
    _seconds(updated_at, "updated_at")
    return {
        "page_number": page_number,
        "page_count": page_count,
        "updated_at": updated_at,
    }


@dataclass(frozen=True, slots=True)
class ReaderSpec:
    """Metadata schema and error vocabulary for one reader progress kind."""

    kind: ReaderKind
    field: str
    session_field: str
    label: str
    activity: str
    code_prefix: str
    record_keys: frozenset[str]
    build_record: Callable[[Any, Any, Any], dict[str, int | float]]
    validate_record: Callable[[dict[str, Any]], dict[str, int | float]]
    matches_name: Callable[[str], bool]

    def extract_values(self, payload: tuple[Any, Any]) -> tuple[Any, Any]:
        return payload


def _validate_position_dict(value: dict[str, Any]) -> dict[str, int | float]:
    return position_record(
        value["position_seconds"], value["duration_seconds"], value["updated_at"]
    )


def _validate_page_dict(value: dict[str, Any]) -> dict[str, int | float]:
    return page_record(value["page_number"], value["page_count"], value["updated_at"])


def _is_video_name(name: str) -> bool:
    return (mimetypes.guess_type(name)[0] or "").startswith("video/")


def _is_pdf_name(name: str) -> bool:
    return mimetypes.guess_type(name)[0] == "application/pdf"


PROGRESS_SPECS: dict[ReaderKind, ReaderSpec] = {
    "video": ReaderSpec(
        kind="video",
        field="video_progress",
        session_field="video_progress_session",
        label="video",
        activity="playback",
        code_prefix="VIDEO_PROGRESS",
        record_keys=frozenset({"position_seconds", "duration_seconds", "updated_at"}),
        build_record=position_record,
        validate_record=_validate_position_dict,
        matches_name=_is_video_name,
    ),
    "pdf": ReaderSpec(
        kind="pdf",
        field="pdf_progress",
        session_field="pdf_progress_session",
        label="PDF",
        activity="reading",
        code_prefix="PDF_PROGRESS",
        record_keys=frozenset({"page_number", "page_count", "updated_at"}),
        build_record=page_record,
        validate_record=_validate_page_dict,
        matches_name=_is_pdf_name,
    ),
}


def reader_spec(kind: str) -> ReaderSpec:
    """Return the ReaderSpec for ``kind`` or raise ValidationError."""
    spec = PROGRESS_SPECS.get(kind)  # type: ignore[arg-type]
    if spec is None:
        raise ValidationError(f"Unsupported reader kind: {kind}")
    return spec


def validate_writer_state(value: Any, has_progress: bool, *, label: str) -> None:
    """Validate persisted writer ordering, pacing, and activation state."""
    if not isinstance(value, dict) or set(value) != {
        "id",
        "sequence",
        "started_at",
        "saved_at",
        "closed",
    }:
        raise ValidationError(f"Invalid {label} writer session")
    if (
        not isinstance(value["id"], str)
        or re.fullmatch(SESSION_PATTERN, value["id"]) is None
    ):
        raise ValidationError(f"Invalid {label} writer identity")
    if (
        isinstance(value["sequence"], bool)
        or not isinstance(value["sequence"], int)
        or not 0 <= value["sequence"] <= MAX_SEQUENCE
        or type(value["closed"]) is not bool
    ):
        raise ValidationError(f"Invalid {label} writer sequence")
    _seconds(value["started_at"], "started_at")
    if value["saved_at"] is not None:
        _seconds(value["saved_at"], "saved_at")
    if value["sequence"] == 0:
        if value["closed"] or value["saved_at"] is not None:
            raise ValidationError(f"Invalid unused {label} writer")
    elif value["saved_at"] is None or not has_progress:
        raise ValidationError(f"{label.capitalize()} writer has no saved position")


def _validate_spec_state(node: dict[str, Any], spec: ReaderSpec) -> None:
    if not {spec.field, spec.session_field}.intersection(node):
        return
    if node.get("kind") != "file":
        prefix = "Video" if spec.kind == "video" else "PDF"
        raise ValidationError(f"{prefix} progress belongs to a file")
    if spec.field in node:
        value = node[spec.field]
        if not isinstance(value, dict) or set(value) != spec.record_keys:
            raise ValidationError(f"Invalid saved {spec.label} progress")
        spec.validate_record(value)
    if spec.session_field in node:
        validate_writer_state(
            node[spec.session_field], spec.field in node, label=spec.label
        )


def validate_progress_state(
    node: dict[str, Any], *, kind: ReaderKind | None = None
) -> None:
    """Validate optional progress and writer fields on a catalog node."""
    specs = (reader_spec(kind),) if kind is not None else tuple(PROGRESS_SPECS.values())
    for spec in specs:
        _validate_spec_state(node, spec)


def check_writer(session_id: Any, sequence: Any, final: Any, *, label: str) -> None:
    """Validate writer session identifier, sequence number, and final flag."""
    if (
        not isinstance(session_id, str)
        or re.fullmatch(SESSION_PATTERN, session_id) is None
    ):
        raise ValidationError(f"Invalid {label} writer identity")
    if (
        isinstance(sequence, bool) or not isinstance(sequence, int)
    ) or not 1 <= sequence <= MAX_SEQUENCE:
        raise ValidationError(f"Invalid {label} writer sequence")
    if type(final) is not bool:
        raise ValidationError("final must be a boolean")


def check_interval(
    previous: float | None,
    now: float,
    interval: float,
    *,
    code_prefix: str,
    label: str,
) -> None:
    """Enforce minimum save pacing for non-final progress writes."""
    if previous is not None and 0 <= now - previous < interval:
        retry_after = max(1, math.ceil(interval - (now - previous)))
        raise ReaderProgressError(
            f"Wait before saving {label} progress again.",
            code=f"{code_prefix}_RATE_LIMITED",
            status=429,
            retry_after=retry_after,
        )

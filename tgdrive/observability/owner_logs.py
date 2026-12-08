"""Bounded, local owner diagnostics independent of Telegram and MongoDB."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from threading import Lock
from time import time
from typing import Literal, TypedDict
from unicodedata import category

from pydantic import BaseModel, ConfigDict, Field, ValidationError

logger = logging.getLogger(__name__)
RETENTION_SECONDS = 30 * 86400
MAX_BYTES = 256 * 1024
Area = Literal[
    "Uploads",
    "URL imports",
    "Torrents",
    "Bot imports",
    "Archives",
    "Trash",
    "Transfers",
]
Outcome = Literal["Failed", "Completed", "Cancelled"]
TRANSFER_AREAS: dict[str, Area] = {
    "receiving": "Uploads",
    "upload": "Uploads",
    "remote": "URL imports",
    "torrent": "Torrents",
    "telegram": "Bot imports",
    "archive": "Archives",
    "extract": "Archives",
    "pdf_password": "Archives",
    "delete": "Trash",
}
_SECRET_NAME = re.compile(
    r"\b(?:bearer\s+\S+|(?:password|secret|token|session(?:id)?)\s*[:=])"
    r"|\b\d{6,10}:[\w-]{30,}\b|\beyJ[\w-]+\.[\w-]+\.[\w-]+\b",
    re.IGNORECASE,
)


def _filename(value: object) -> str | None:
    if not isinstance(value, str) or "/" in value or "\\" in value:
        return None
    clean = "".join(
        char for char in value if not category(char).startswith("C")
    ).strip()
    return clean[:160] if clean and not _SECRET_NAME.search(clean) else None


class LogEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    at: float
    area: Area
    outcome: Outcome
    filename: str | None = Field(default=None, max_length=160)
    code: str | None = Field(default=None, max_length=64, pattern=r"^[A-Z0-9_]+$")
    next_step: str | None = Field(default=None, max_length=160)


class LogSnapshot(TypedDict):
    events: list[LogEvent]
    oldest_at: float | None


class OwnerLogs:
    def __init__(self, directory: Path) -> None:
        self.path = directory / "owner-transfer-logs.jsonl"
        self._lock = Lock()

    def record(
        self,
        *,
        area: Area,
        outcome: Outcome,
        name: object,
        diagnostic: tuple[str, str] | None = None,
    ) -> None:
        code, next_step = diagnostic or (None, None)
        try:
            event = LogEvent(
                at=time(),
                area=area,
                outcome=outcome,
                filename=_filename(name),
                code=code,
                next_step=next_step,
            )
            with self._lock:
                self._load(event)
        except OSError, ValidationError:
            # The transfer has already committed. A local diagnostic write must
            # never change its outcome or introduce another retry.
            logger.warning("Could not retain a transfer event for owner Logs")

    def read(self) -> LogSnapshot:
        with self._lock:
            events = self._load()
        return {
            "events": events[::-1],
            "oldest_at": events[0].at if events else None,
        }

    def _load(self, added: LogEvent | None = None) -> list[LogEvent]:
        try:
            with os.fdopen(
                os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW), "rb"
            ) as source:
                original = source.read(MAX_BYTES + 1)
        except FileNotFoundError:
            original = b""
        cutoff = time() - RETENTION_SECONDS
        events: list[LogEvent] = []
        for line in original[:MAX_BYTES].splitlines():
            try:
                event = LogEvent.model_validate_json(line)
            except ValidationError:
                continue
            if event.at > cutoff:
                events.append(event)
        if added is not None:
            events.append(added)
        events.sort(key=lambda event: event.at)
        encoded: list[bytes] = []
        size = 0
        for event in reversed(events):
            line = event.model_dump_json().encode("utf-8") + b"\n"
            if size + len(line) > MAX_BYTES:
                break
            encoded.append(line)
            size += len(line)
        result = b"".join(reversed(encoded))
        if result != original:
            self._replace(result)
        return events[len(events) - len(encoded) :]

    def _replace(self, content: bytes) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # One owner holds DATA_DIR's runtime lock. A fixed staging filename also
        # bounds the leftover bytes if the process stops mid-replacement.
        temporary = self.path.with_suffix(".tmp")
        try:
            descriptor = os.open(
                temporary,
                os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW,
                0o600,
            )
            with os.fdopen(descriptor, "wb") as destination:
                destination.write(content)
                destination.flush()
                os.fsync(destination.fileno())
            temporary.replace(self.path)
            descriptor = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        finally:
            temporary.unlink(missing_ok=True)

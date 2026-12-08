"""Bounded, local owner diagnostics independent of Telegram and MongoDB."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections import deque
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from time import time
from typing import Literal, TypedDict
from unicodedata import category
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tgdrive.observability.log_descriptions import (
    SYSTEM_OPERATIONS,
    TRANSFER_DIAGNOSTICS,
    SystemArea,
    SystemOperation,
)

logger = logging.getLogger(__name__)
RETENTION_SECONDS = 30 * 86400
MAX_BYTES = 256 * 1024
_MAX_PENDING = 256
Area = (
    Literal[
        "Uploads",
        "URL imports",
        "Torrents",
        "Bot imports",
        "Archives",
        "Trash",
        "Transfers",
    ]
    | SystemArea
)
Outcome = Literal["Failed", "Completed", "Cancelled"]
TRANSFER_AREAS: dict[str, Area] = {
    "receiving": "Uploads",
    "upload": "Uploads",
    "remote": "URL imports",
    "torrent": "Torrents",
    "telegram": "Bot imports",
    "archive": "Archives",
    "extract": "Archives",
    "pdf_password": "Archives",  # nosec B105 - operation-to-area label
    "delete": "Trash",
}
_SECRET_NAME = re.compile(
    r"\b(?:bearer\s+\S+|(?:password|secret|token|session(?:id)?)\s*[:=])"
    r"|(?<![0-9])[1-9][0-9]{4,14}:[A-Za-z0-9_-]{20,}"
    r"|\beyJ[\w-]+\.[\w-]{43}(?:\.[\w-]+)?\b"
    # An 18-byte session nonce may be embedded after a filename separator.
    r"|(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{24}(?![A-Za-z0-9_-])",
    re.IGNORECASE,
)


def _filename(value: object) -> str | None:
    if not isinstance(value, str) or "/" in value or "\\" in value:
        return None
    clean = "".join(
        char for char in value if not category(char).startswith("C")
    ).strip()
    if not clean or _SECRET_NAME.search(clean):
        return None

    # A Telethon StringSession starts with its version, followed by
    # a padded IPv4 or IPv6 payload.
    stem = clean.partition(".")[0]
    if re.fullmatch(r"1(?:[A-Za-z0-9_-]{351}|[A-Za-z0-9_-]{367})=?", stem):
        return None
    if re.fullmatch(r"[A-Za-z0-9_-]{32,}", clean) and len(set(clean)) >= 14:
        return None
    return clean[:160]


class LogEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    event_id: str | None = Field(
        default=None, pattern=r"^(?:[0-9a-f]{32}|legacy-[0-9]+)$"
    )
    at: float = Field(ge=0, le=253402300799)
    area: Area
    outcome: Outcome
    filename: str | None = Field(default=None, max_length=160)
    code: str | None = Field(default=None, max_length=64, pattern=r"^[A-Z0-9_]+$")
    next_step: str | None = Field(default=None, max_length=160)
    connection_position: int | None = Field(default=None, ge=1)

    def _description(self) -> tuple[str | None, str]:
        code = self.code or ""
        operation = SYSTEM_OPERATIONS.get(code)
        if operation is not None and self.area == operation.area:
            if self.outcome == "Failed":
                return operation.failed, operation.failed_next_step
            if self.outcome == "Completed":
                return operation.completed, operation.completed_next_step

        if self.outcome == "Failed":
            if re.fullmatch(r"REMOTE_HTTP_[1-5][0-9]{2}", code):
                return (
                    f"The source returned HTTP {code[-3:]}.",
                    "Check source availability and access before retrying.",
                )
            return TRANSFER_DIAGNOSTICS.get(
                code, (None, "Check the transfer in Transfers.")
            )
        return None, "Review the transfer in Transfers."

    def describe(self) -> str | None:
        return self._description()[0]

    def format_support_details(self) -> str:
        summary, next_step = self._description()
        if summary is None:
            summary = {
                "Failed": "The transfer failed.",
                "Cancelled": "The transfer was cancelled.",
                "Completed": "The transfer completed.",
            }[self.outcome]
        timestamp = datetime.fromtimestamp(self.at, UTC).isoformat(timespec="seconds")
        return "\n".join(
            (
                f"Time: {timestamp}",
                f"Area: {self.area}",
                f"Outcome: {self.outcome}",
                f"Event: {summary}",
                f"Next step: {next_step}",
            )
        )


class LogSnapshot(TypedDict):
    events: list[LogEvent]
    oldest_at: float | None


class OwnerLogs:
    def __init__(self, directory: Path) -> None:
        self.path = directory / "owner-transfer-logs.jsonl"
        self._lock = Lock()
        self._pending: deque[LogEvent] = deque(maxlen=_MAX_PENDING)
        self._writer: asyncio.Task[None] | None = None
        self._maintenance: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()

    def start(self) -> None:
        if self._maintenance is None:
            self._stopping.clear()
            self._maintenance = asyncio.create_task(
                self._maintain(), name="owner-logs-retention"
            )

    async def close(self) -> None:
        # Signal rather than cancel: cancelling the asyncio waiter cannot
        # stop a filesystem operation already running in the worker thread.
        self._stopping.set()
        try:
            if self._maintenance is not None:
                await self._maintenance
        finally:
            self._maintenance = None
            await self.flush()

    def record(
        self,
        *,
        area: Area,
        outcome: Outcome,
        name: object,
        diagnostic: tuple[str, str] | None = None,
        connection_position: int | None = None,
    ) -> None:
        code, next_step = diagnostic or (None, None)
        try:
            event = LogEvent(
                event_id=uuid4().hex,
                at=time(),
                area=area,
                outcome=outcome,
                filename=_filename(name),
                code=code,
                next_step=next_step,
                connection_position=connection_position,
            )
        except ValidationError:
            logger.warning("Could not retain an invalid event for owner Logs")
            return
        self._pending.append(event)
        if self._writer is None or self._writer.done():
            self._writer = asyncio.create_task(self._drain(), name="owner-logs-write")

    def record_system(
        self,
        operation: SystemOperation,
        outcome: Literal["Failed", "Completed"],
        *,
        connection_position: int | None = None,
    ) -> None:
        details = SYSTEM_OPERATIONS[operation]
        next_step = (
            details.failed_next_step
            if outcome == "Failed"
            else details.completed_next_step
        )
        self.record(
            area=details.area,
            outcome=outcome,
            name=None,
            diagnostic=(operation.value, next_step),
            connection_position=connection_position,
        )

    async def flush(self) -> None:
        if self._writer is not None:
            await asyncio.shield(self._writer)

    async def _maintain(self) -> None:
        """Remove expired events even when no owner has the page open."""
        try:
            await asyncio.to_thread(self._remove_abandoned_write)
        except OSError:
            logger.warning("Could not remove unfinished owner Logs storage")
        while not self._stopping.is_set():
            try:
                snapshot = await asyncio.to_thread(self.read, prune=True)
                oldest = snapshot["oldest_at"]
                delay = (
                    max(1.0, oldest + RETENTION_SECONDS - time())
                    if oldest is not None
                    else RETENTION_SECONDS
                )
            except OSError:
                delay = 60
            with suppress(TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), timeout=delay)

    def _remove_abandoned_write(self) -> None:
        with self._lock:
            self.path.with_suffix(".tmp").unlink(missing_ok=True)

    async def _drain(self) -> None:
        while self._pending:
            pending = tuple(self._pending)
            self._pending.clear()
            await asyncio.to_thread(self._write_events, pending)

    def _write_events(self, events: tuple[LogEvent, ...]) -> None:
        try:
            with self._lock:
                self._load(events, persist=True)
        except OSError:
            # Local diagnostics cannot change the operation's outcome.
            logger.warning("Could not retain events for owner Logs")

    def read(self, *, prune: bool = False) -> LogSnapshot:
        with self._lock:
            events = self._load(persist=prune)
        return {
            "events": events[::-1],
            "oldest_at": events[0].at if events else None,
        }

    def _load(
        self, added: tuple[LogEvent, ...] = (), *, persist: bool = False
    ) -> list[LogEvent]:
        try:
            with os.fdopen(
                os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW), "rb"
            ) as source:
                original = source.read(MAX_BYTES + 1)
        except FileNotFoundError:
            original = b""
        cutoff = time() - RETENTION_SECONDS
        events: list[LogEvent] = []
        for line_number, line in enumerate(original[:MAX_BYTES].splitlines(), 1):
            try:
                event = LogEvent.model_validate_json(line)
            except ValidationError:
                continue
            if event.at > cutoff:
                # Use the original line position until the next write preserves the ID.
                if event.event_id is None:
                    event.event_id = f"legacy-{line_number}"
                events.append(event)
        events.extend(event for event in added if event.at > cutoff)
        events.sort(key=lambda event: event.at)
        encoded: list[bytes] = []
        size = 0
        for event in reversed(events):
            line = event.model_dump_json(exclude_none=True).encode("utf-8") + b"\n"
            if size + len(line) > MAX_BYTES:
                break
            encoded.append(line)
            size += len(line)
        if persist and (result := b"".join(reversed(encoded))) != original:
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

"""Bounded, local owner diagnostics independent of Telegram and MongoDB."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections import deque
from collections.abc import Mapping, MutableSequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from time import time
from typing import Annotated, Any, Literal, TypedDict
from unicodedata import category
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tgdrive import __version__
from tgdrive.observability.log_descriptions import (
    SYSTEM_OPERATIONS,
    TRANSFER_DIAGNOSTICS,
    TRANSFER_TEXTS,
    OperationDetails,
    SystemArea,
    SystemOperation,
)

logger = logging.getLogger(__name__)
RETENTION_SECONDS = 30 * 86400
MAX_BYTES = 256 * 1024
_MAX_PENDING = 256
# Many small files can finish every second. The file is written once per pause.
WRITE_PAUSE_SECONDS = 2.0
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
Outcome = Literal["Failed", "Warning", "Completed", "Cancelled"]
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


def _duration(seconds: float) -> str:
    total = max(1, round(seconds))
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, rest = divmod(rest, 60)
    parts = [
        f"{value} {unit}"
        for value, unit in (
            (days, "d"),
            (hours, "h"),
            (minutes, "min"),
            (rest, "s"),
        )
        if value
    ]
    return " ".join(parts[:2])


def _size(value: float) -> str:
    unit = 0
    while value >= 1024 and unit < 4:
        value /= 1024
        unit += 1
    amount = f"{value:.0f}" if unit == 0 or value >= 100 else f"{value:.1f}"
    return amount + " " + ("B", "KB", "MB", "GB", "TB")[unit]


_Count = Annotated[int, Field(ge=1, le=2**53 - 1)]
_Bytes = Annotated[int, Field(ge=0, le=2**53 - 1)]
_Seconds = Annotated[float, Field(ge=0, le=253402300799)]


class LogDetails(BaseModel):
    """Optional facts about an event. Names of people and links never belong here."""

    # A later version can store more; showing what this one knows is still useful.
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

    size: _Bytes | None = None
    seconds: _Seconds | None = None
    # Files inside one torrent, archive or extraction.
    items: _Count | None = None
    destination: str | None = Field(default=None, max_length=160)
    # How many events were joined into this one, and when the first one started.
    count: _Count | None = None
    first_at: _Seconds | None = None
    # Up to three file names of a joined failure.
    examples: list[str] | None = Field(default=None, max_length=3)
    # How long Telegram asked an account to pause.
    wait: _Seconds | None = None
    version: str | None = Field(default=None, pattern=r"^[0-9A-Za-z.+-]{1,32}$")
    # The limits that automatic tuning chose.
    uploads: _Count | None = None
    downloads: _Count | None = None
    disk_cache: _Bytes | None = None
    memory_cache: _Bytes | None = None
    staging: _Bytes | None = None
    # For finding the same work in the container log.
    job: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:-]{1,64}$")
    account: str | None = Field(default=None, max_length=160)
    attempt: _Count | None = None
    error: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_]{1,64}$")


class LogEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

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
    details: LogDetails | None = None

    def _facts(self) -> dict[str, str]:
        details = self.details or LogDetails()
        return {
            "count": f"{details.count or 1:,}",
            "version": details.version or "",
            "wait": _duration(details.wait) if details.wait else "a while",
        }

    @property
    def _operation(self) -> OperationDetails | None:
        operation = SYSTEM_OPERATIONS.get(self.code or "")
        return operation if operation and operation.area == self.area else None

    def _reason(self) -> tuple[str | None, str] | None:
        """Why a transfer failed and what helps, if its code is a known one."""
        code = self.code or ""
        if re.fullmatch(r"REMOTE_HTTP_[1-5][0-9]{2}", code):
            return (
                f"The source returned HTTP {code[-3:]}.",
                "Check source availability and access before retrying.",
            )
        return TRANSFER_DIAGNOSTICS.get(code)

    def describe(self) -> tuple[str, str | None]:
        """What happened and what to do next, in fixed words without private values."""
        several = bool(self.details and (self.details.count or 1) > 1)
        if operation := self._operation:
            if self.outcome in {"Completed", "Cancelled"}:
                text = operation.completed_many if several else None
                text, next_step = (
                    text or operation.completed,
                    operation.completed_next_step,
                )
            else:
                text = operation.failed_many if several else None
                text, next_step = text or operation.failed, operation.failed_next_step
        else:
            texts = TRANSFER_TEXTS.get(self.area, TRANSFER_TEXTS["Transfers"])
            next_step = None
            if self.outcome == "Completed":
                text = texts.completed_many if several else texts.completed
            elif self.outcome == "Cancelled":
                text = texts.cancelled_many if several else texts.cancelled
            else:
                text = texts.failed_many if several else texts.failed
                reason, next_step = self._reason() or (
                    None,
                    "Check the transfer in Transfers.",
                )
                text = f"{text} {reason}" if reason else text
        # A start without a known version still reads well.
        summary = " ".join(text.format(**self._facts()).split())
        # Older events store short notes in lower case. The fixed text for the same
        # code says more.
        if self.next_step and self.next_step[0].isupper():
            next_step = self.next_step
        return summary, next_step

    def format_support_details(self) -> str:
        """A copy for a public report: fixed words, codes and measurements only."""
        # The stored next step can come from a caller, so it is not repeated here.
        summary, next_step = self.model_copy(update={"next_step": None}).describe()
        timestamp = datetime.fromtimestamp(self.at, UTC).isoformat(timespec="seconds")
        details = self.details or LogDetails()
        known = self._operation is not None or self._reason() is not None
        lines = {
            "Time": timestamp,
            "Area": self.area,
            "Outcome": self.outcome,
            "Event": summary,
            "Next step": next_step or "None needed.",
            "Code": self.code if known else None,
            "Error type": details.error,
            "Size": None if details.size is None else _size(details.size),
            "Duration": None if details.seconds is None else _duration(details.seconds),
            "Files": details.items,
            "Attempt": details.attempt,
            "TGDrive": __version__,
        }
        return "\n".join(
            f"{label}: {value}" for label, value in lines.items() if value is not None
        )


class StoredEvent(LogEvent):
    """One line of the log file."""

    # Events with the same group become one event with a count.
    group: str | None = Field(default=None, max_length=120)


# What a server does all day. These events make room for problems first.
_ROUTINE_AREAS = frozenset(TRANSFER_TEXTS)


def _routine(event: LogEvent) -> bool:
    return event.outcome == "Completed" and event.area in _ROUTINE_AREAS


def _joined(first: StoredEvent, second: StoredEvent) -> StoredEvent:
    old, new = first.details or LogDetails(), second.details or LogDetails()

    def total(name: str) -> int | None:
        values = [getattr(row, name) for row in (old, new)]
        known = [value for value in values if value is not None]
        return sum(known) if known else None

    def same(name: str) -> Any:
        value = getattr(old, name)
        return value if value == getattr(new, name) else None

    started = min(
        old.first_at or first.at - (old.seconds or 0),
        new.first_at or second.at - (new.seconds or 0),
    )
    names = [*(old.examples or ()), first.filename, *(new.examples or ())]
    names = list(dict.fromkeys(name for name in (*names, second.filename) if name))
    timed = old.seconds is not None and new.seconds is not None
    details = new.model_copy(
        update={
            "count": (old.count or 1) + (new.count or 1),
            "first_at": started,
            "size": total("size"),
            "items": total("items"),
            "seconds": max(0.0, second.at - started) if timed else None,
            "destination": same("destination"),
            "account": same("account"),
            "job": same("job"),
            "examples": names[:3] if second.outcome == "Failed" and names else None,
        }
    )
    return second.model_copy(
        update={
            "event_id": first.event_id,
            "filename": first.filename if first.filename == second.filename else None,
            "details": details,
        }
    )


def _add(events: MutableSequence[StoredEvent], event: StoredEvent) -> None:
    """Append an event, or join it with a recent one of the same group."""
    if event.group is not None:
        for index in range(len(events) - 1, -1, -1):
            known = events[index]
            if known.group == event.group and (
                known.area,
                known.outcome,
                known.code,
            ) == (event.area, event.outcome, event.code):
                del events[index]
                events.append(_joined(known, event))
                return
    events.append(event)


class LogSnapshot(TypedDict):
    events: list[StoredEvent]
    oldest_at: float | None


class OwnerLogs:
    def __init__(self, directory: Path) -> None:
        self.path = directory / "owner-transfer-logs.jsonl"
        self._lock = Lock()
        self._pending: deque[StoredEvent] = deque(maxlen=_MAX_PENDING)
        self._write_now = asyncio.Event()
        self._flushing = 0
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
        diagnostic: tuple[str, str | None] | None = None,
        connection_position: int | None = None,
        details: Mapping[str, object] | None = None,
        group: str | None = None,
    ) -> None:
        """Keep one event. The event loop only queues it.

        Names pass the same checks as file names, so a secret never reaches the
        file. ``group`` joins repeated events, such as the files of one folder.
        """
        code, next_step = diagnostic or (None, None)
        try:
            event = StoredEvent(
                event_id=uuid4().hex,
                at=time(),
                area=area,
                outcome=outcome,
                filename=_filename(name),
                code=code,
                next_step=next_step,
                connection_position=connection_position,
                details=self._screened(details),
                group=group,
            )
        except ValidationError:
            logger.warning("Could not retain an invalid event for owner Logs")
            return
        _add(self._pending, event)
        if len(self._pending) >= _MAX_PENDING // 2:
            self._write_now.set()
        if self._writer is None or self._writer.done():
            self._writer = asyncio.create_task(self._drain(), name="owner-logs-write")

    @staticmethod
    def _screened(details: Mapping[str, object] | None) -> LogDetails | None:
        known = {
            key: _filename(value) if key in {"destination", "account"} else value
            for key, value in (details or {}).items()
        }
        known = {key: value for key, value in known.items() if value is not None}
        try:
            return LogDetails.model_validate(known) if known else None
        except ValidationError:
            # The event itself still says what happened.
            logger.warning("Could not retain the details of an event for owner Logs")
            return None

    def record_system(
        self,
        operation: SystemOperation,
        outcome: Literal["Failed", "Warning", "Completed"],
        *,
        connection_position: int | None = None,
        details: Mapping[str, object] | None = None,
        group: str | None = None,
    ) -> None:
        # The texts belong to the code, so only the code is stored.
        self.record(
            area=SYSTEM_OPERATIONS[operation].area,
            outcome=outcome,
            name=None,
            diagnostic=(operation.value, None),
            connection_position=connection_position,
            details=details,
            group=group,
        )

    async def flush(self) -> None:
        if self._writer is None:
            return
        self._flushing += 1
        self._write_now.set()
        try:
            await asyncio.shield(self._writer)
        finally:
            self._flushing -= 1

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
            if self._flushing or len(self._pending) >= _MAX_PENDING // 2:
                continue
            self._write_now.clear()
            with suppress(TimeoutError):
                await asyncio.wait_for(self._write_now.wait(), WRITE_PAUSE_SECONDS)

    def _write_events(self, events: tuple[StoredEvent, ...]) -> None:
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
        self, added: tuple[StoredEvent, ...] = (), *, persist: bool = False
    ) -> list[StoredEvent]:
        try:
            with os.fdopen(
                os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW), "rb"
            ) as source:
                original = source.read(MAX_BYTES + 1)
        except FileNotFoundError:
            original = b""
        cutoff = time() - RETENTION_SECONDS
        events: list[StoredEvent] = []
        for line_number, line in enumerate(original[:MAX_BYTES].splitlines(), 1):
            try:
                event = StoredEvent.model_validate_json(line)
            except ValidationError:
                continue
            if event.at > cutoff:
                # Use the original line position until the next write preserves the ID.
                if event.event_id is None:
                    event.event_id = f"legacy-{line_number}"
                events.append(event)
        for event in added:
            if event.at > cutoff:
                _add(events, event)
        events.sort(key=lambda event: event.at)
        lines = [
            event.model_dump_json(exclude_none=True).encode("utf-8") + b"\n"
            for event in events
        ]
        kept = self._kept(events, [len(line) for line in lines])
        if persist and (result := b"".join(lines[index] for index in kept)) != original:
            self._replace(result)
        return [events[index] for index in kept]

    @staticmethod
    def _kept(events: list[StoredEvent], sizes: list[int]) -> list[int]:
        """Which events fit, newest first.

        Problems and system events may keep half of the space, so uploading many
        files does not push out the one event that explains a failure.
        """
        kept: set[int] = set()
        used = 0
        for limit, skip_routine in ((MAX_BYTES // 2, True), (MAX_BYTES, False)):
            for index in range(len(events) - 1, -1, -1):
                if index in kept or (skip_routine and _routine(events[index])):
                    continue
                if used + sizes[index] > limit:
                    break
                kept.add(index)
                used += sizes[index]
        return sorted(kept)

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

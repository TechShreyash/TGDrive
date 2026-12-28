"""Bounded idempotency keys and cancellation intents for transfer starts."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from tgdrive.transfers.tasks import TransferRecord


class RequestIdConflict(ValueError):
    pass


class RequestIdNotFound(KeyError):
    pass


class RequestIdCancelled(ValueError):
    pass


class RequestCapacityError(RuntimeError):
    pass


@dataclass(slots=True)
class TransferStart:
    request_id: str
    fingerprint: tuple[str, ...] | None = None
    record: TransferRecord | None = None
    cancelled: bool = False
    error: str | None = None
    updated_at: float = field(default_factory=time.time)

    @property
    def active(self) -> bool:
        return self.record is not None and not self.record.terminal

    def snapshot(self) -> dict[str, str | int | None]:
        if self.record is not None:
            return self.record.as_dict()
        status = "cancelled" if self.cancelled else "error" if self.error else "queued"
        return {
            "id": "",
            "status": status,
            "phase": status if status != "queued" else "accepting",
            "current": 0,
            "total": 0,
            "error": "Transfer cancelled" if self.cancelled else self.error,
        }


class TransferStarts:
    """Single-event-loop state; active records are never expired or evicted.

    Ages use the wall clock, like the ``updated_at`` of the transfer records that
    they are compared with.
    """

    def __init__(self, *, ttl_seconds: int = 3600, max_entries: int = 1000) -> None:
        self._ttl = ttl_seconds
        self._max_entries = max_entries
        self._entries: dict[str, TransferStart] = {}
        self._pruned_at = 0.0

    def _prune(self) -> None:
        now = time.time()
        if 0 <= now - self._pruned_at < 1:
            return  # A group of links claims many IDs at once.
        self._pruned_at = now
        deadline = now - self._ttl
        for key, entry in list(self._entries.items()):
            updated = entry.record.updated_at if entry.record else entry.updated_at
            if not entry.active and updated <= deadline:
                del self._entries[key]

    def _new(self, request_id: str) -> TransferStart:
        if len(self._entries) >= self._max_entries:
            raise RequestCapacityError("Too many transfer requests; try again later")
        entry = TransferStart(request_id)
        self._entries[request_id] = entry
        return entry

    def claim(
        self, request_id: str, fingerprint: tuple[str, ...]
    ) -> tuple[TransferStart, bool]:
        self._prune()
        entry = self._entries.get(request_id)
        created = entry is None
        if entry is None:
            entry = self._new(request_id)
        if entry.cancelled:
            raise RequestIdCancelled("Transfer cancelled")
        if entry.fingerprint is not None and entry.fingerprint != fingerprint:
            raise RequestIdConflict(
                "Request ID was already used for a different upload"
            )
        entry.fingerprint = fingerprint
        if entry.error is not None and entry.record is None:
            # The earlier start made no job, so this one cannot import twice.
            entry.error = None
            created = True
        return entry, created

    def bind(self, entry: TransferStart, record: TransferRecord) -> bool:
        entry.record = record
        entry.updated_at = time.time()
        return entry.cancelled

    def fail(self, entry: TransferStart, detail: str) -> None:
        entry.error = detail[:500]
        entry.updated_at = time.time()

    def get(self, request_id: str) -> TransferStart:
        self._prune()
        try:
            return self._entries[request_id]
        except KeyError as exc:
            raise RequestIdNotFound(request_id) from exc

    def cancel(self, request_id: str) -> TransferStart:
        self._prune()
        entry = self._entries.get(request_id) or self._new(request_id)
        if entry.record is not None and entry.record.terminal:
            return entry
        entry.cancelled = True
        entry.updated_at = time.time()
        return entry

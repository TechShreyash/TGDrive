"""Files that a client has uploaded and that are still on their way to Telegram.

A PUT is answered when TGDrive has checked and saved the whole file on this server.
Sending it to Telegram takes longer than clients wait. Until then these records make
the file visible: a listing shows its name and size, and it can already be read,
renamed, replaced and deleted. Clients check that right after an upload.

The job in the transfer registry holds everything, so this also works after a restart.
Its ``webdav`` context has the IDs of the files that it ``replaces`` when it is stored,
and ``trashed`` if the client has deleted it before that. A failed upload is not shown,
because the drive does not have it; what it would have replaced is still there.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from tgdrive.storage.store import ROOT_ID, _name_key
from tgdrive.transfers.tasks import TransferNotFound, TransferRecord, TransferStatus

# Adding a stored file to the catalog is one short database change.
SETTLE_SECONDS = 20.0
_ON_ITS_WAY = {TransferStatus.QUEUED, TransferStatus.RUNNING}


def upload_details(
    replaces: Iterable[str] = (), *, password_name: str | None = None
) -> dict[str, Any]:
    details: dict[str, Any] = {
        "replaces": list(dict.fromkeys(replaces)),
        "trashed": False,
    }
    if password_name:
        details["password_name"] = password_name
    return details


class StillBusy(RuntimeError):
    """An upload must finish before the client's change is possible."""


def _on_its_way(record: TransferRecord) -> bool:
    context = record.context
    return (
        "webdav" in context
        and record.status in _ON_ITS_WAY
        and not context.get("cancel_requested")
        and not context.get("metadata_committed")
    )


class PendingFiles:
    """Runs on the event loop, which also owns the transfer records."""

    def __init__(self, registry: Any) -> None:
        self._registry = registry
        # Where each file is shown; None for one that the client has deleted.
        self._shown: dict[str, tuple[str, str] | None] = {}
        self._named: dict[str, dict[str, str]] = {}
        self._sweep_at = 256
        for record in registry.list():
            if _on_its_way(record):
                self.add(record)

    def add(self, record: TransferRecord) -> None:
        place = None
        if not record.context["webdav"]["trashed"]:
            place = (
                record.context.get("destination_id") or ROOT_ID,
                _name_key(record.context["name"]),
            )
            self._named.setdefault(place[0], {})[place[1]] = record.id
        self._shown[record.id] = place
        if len(self._shown) >= self._sweep_at:
            for identity in tuple(self._shown):
                self.get(identity)
            self._sweep_at = max(256, 2 * len(self._shown))

    def _hide(self, identity: str) -> None:
        """Free the name, unless a newer upload has it already."""
        if (place := self._shown.get(identity)) is None:
            return
        self._shown[identity] = None
        folder, key = place
        names = self._named.get(folder, {})
        if names.get(key) == identity:
            del names[key]
            if not names:
                del self._named[folder]

    def get(self, identity: str) -> TransferRecord | None:
        """The record while Telegram does not have the file yet."""
        if identity not in self._shown:
            return None
        try:
            record = self._registry.get(identity)
        except TransferNotFound:
            record = None
        if record is not None and _on_its_way(record):
            return record
        self._hide(identity)
        del self._shown[identity]
        return None

    def given_up(self, identity: str) -> list[str] | None:
        """What an upload would have replaced, if it failed or was cancelled."""
        try:
            record = self._registry.get(identity)
        except TransferNotFound:
            return None
        if (
            "webdav" not in record.context
            or _on_its_way(record)
            or record.status is TransferStatus.COMPLETED
            or record.context.get("metadata_committed")
        ):
            return None
        return record.context["webdav"]["replaces"]

    def named(self, folder: str, name: str) -> TransferRecord | None:
        identity = self._named.get(folder, {}).get(_name_key(name))
        return self.get(identity) if identity is not None else None

    def inside(self, folder: str) -> Iterator[TransferRecord]:
        for identity in tuple(self._named.get(folder, {}).values()):
            if (record := self.get(identity)) is not None:
                yield record

    def folders(self) -> set[str]:
        """The folders that will receive a file, also one that was deleted since."""
        return {
            record.context.get("destination_id") or ROOT_ID
            for identity in tuple(self._shown)
            if (record := self.get(identity)) is not None
        }

    async def _changeable(self, identity: str) -> TransferRecord | None:
        """The record while it can still be changed; None once it is a catalog file."""
        deadline = time.monotonic() + SETTLE_SECONDS
        while (record := self.get(identity)) is not None:
            if not record.context.get("catalog_started"):
                return record
            if time.monotonic() >= deadline:
                raise StillBusy
            await asyncio.sleep(0.05)
        return None

    async def trash(self, identity: str) -> bool:
        """Put the file in Trash when it is stored. False: it is stored already."""
        record = await self._changeable(identity)
        if record is None:
            return False
        self._hide(identity)
        record.context["webdav"] = record.context["webdav"] | {"trashed": True}
        await self._registry.persist(record)
        return True

    async def set_modified(self, identity: str, modified_at: str) -> bool:
        """Store the file with this date. False: it is stored already."""
        record = await self._changeable(identity)
        if record is None:
            return False
        record.context["modified_at"] = modified_at
        await self._registry.persist(record)
        return True

    async def move(
        self, identity: str, folder: str, name: str, replaces: Iterable[str]
    ) -> bool:
        """Store the file under another name. False: it is stored already."""
        record = await self._changeable(identity)
        if record is None:
            return False
        self._hide(identity)
        existing = record.context.get("webdav")
        password_name = (
            existing.get("password_name") if isinstance(existing, dict) else None
        )
        record.context.update(
            name=name,
            destination_id=folder,
            destination="/" if folder == ROOT_ID else "/" + folder,
            webdav=upload_details(replaces, password_name=password_name),
        )
        self.add(record)
        await self._registry.persist(record)
        return True


def staged_path(record: TransferRecord) -> Path:
    return Path(record.context["local_path"])

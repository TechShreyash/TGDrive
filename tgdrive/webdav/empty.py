"""Files without content, which Telegram cannot store.

Programs create an empty file first and fill it afterwards, and folders to synchronize
often contain some. Refusing them would make every such copy fail. They are therefore
kept as small records in the ``webdav`` collection. Only WebDAV clients see them: they
are not part of the catalog or its backups.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import batched
from typing import Any

from tgdrive.core.concurrency import owned_write
from tgdrive.storage.client_facts import client_time, stored_time
from tgdrive.storage.store import ROOT_ID, _name_key

# All of them are in memory, at about 400 bytes each.
MAX_EMPTY_FILES = 10_000


class TooManyEmptyFiles(RuntimeError):
    """The limit is reached; the client may delete some."""


@dataclass(frozen=True, slots=True)
class EmptyFile:
    id: str
    parent_id: str
    name: str
    # The date that the client gave, or else when it created the file.
    modified_at: str


class EmptyFiles:
    def __init__(self, backend: Callable[[], Any]) -> None:
        self._backend = backend
        self._files: dict[str, EmptyFile] = {}
        self._named: dict[str, dict[str, str]] = {}
        self._loaded = False
        self._lock = asyncio.Lock()

    async def load(self) -> None:
        if self._loaded:
            return
        async with self._lock:
            if not self._loaded:
                for file in await asyncio.to_thread(self._read):
                    self._keep(file)
                self._loaded = True

    def _read(self) -> list[EmptyFile]:
        """The saved files whose folder still exists."""
        db = self._backend().db
        files = [
            EmptyFile(
                row["_id"],
                row["parent_id"],
                row["name"],
                client_time(row.get("modified_at")) or row["created_at"],
            )
            for row in db.webdav.find({"kind": "empty"})
        ]
        folders = {ROOT_ID}
        for batch in batched({file.parent_id for file in files}, 1000, strict=False):
            found = db.nodes.find({"_id": {"$in": list(batch)}}, {"_id": 1})
            folders.update(row["_id"] for row in found)
        return [file for file in files if file.parent_id in folders]

    async def _write(self, *args: Any, **kwargs: Any) -> None:
        backend = self._backend()
        await owned_write(backend.write, backend.db.webdav, *args, **kwargs)

    def _keep(self, file: EmptyFile) -> None:
        self._files[file.id] = file
        self._named.setdefault(file.parent_id, {})[_name_key(file.name)] = file.id

    def _forget(self, identity: str) -> EmptyFile | None:
        file = self._files.pop(identity, None)
        if file is not None:
            names = self._named[file.parent_id]
            if names.get(_name_key(file.name)) == identity:
                del names[_name_key(file.name)]
            if not names:
                del self._named[file.parent_id]
        return file

    def named(self, folder: str, name: str) -> EmptyFile | None:
        identity = self._named.get(folder, {}).get(_name_key(name))
        return self._files[identity] if identity is not None else None

    def all(self) -> list[EmptyFile]:
        return list(self._files.values())

    def inside(self, folder: str) -> list[EmptyFile]:
        return [self._files[key] for key in self._named.get(folder, {}).values()]

    async def add(
        self, folder: str, name: str, modified_at: str | None = None
    ) -> EmptyFile:
        if len(self._files) >= MAX_EMPTY_FILES:
            raise TooManyEmptyFiles
        now = stored_time(datetime.now(UTC))
        identity = "empty-" + secrets.token_hex(12)
        file = EmptyFile(identity, folder, name, modified_at or now)
        await self._write(
            "insert_one",
            {
                "_id": file.id,
                "kind": "empty",
                "parent_id": folder,
                "name": name,
                "created_at": now,
                "modified_at": file.modified_at,
            },
        )
        self._keep(file)
        return file

    async def move(self, identity: str, folder: str, name: str) -> None:
        file = self._files[identity]
        await self._write(
            "update_one",
            {"_id": identity},
            {"$set": {"parent_id": folder, "name": name}},
        )
        self._forget(identity)
        self._keep(replace(file, parent_id=folder, name=name))

    async def set_modified(self, identity: str, modified_at: str) -> None:
        await self._write(
            "update_one", {"_id": identity}, {"$set": {"modified_at": modified_at}}
        )
        if (file := self._files.get(identity)) is not None:
            self._files[identity] = replace(file, modified_at=modified_at)

    async def remove(self, identity: str) -> None:
        if identity in self._files:
            await self._write("delete_one", {"_id": identity})
            self._forget(identity)

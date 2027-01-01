"""App passwords: the only credentials that open the drive over WebDAV.

They are long random strings that TGDrive makes itself, so one SHA-256 hash is a safe
form to keep and checking it costs almost nothing. That matters because rclone sends
the password with every request.

They are in the ``webdav`` collection, which backups leave out. A restored drive has
none, so a password that was revoked after the backup cannot come back.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import string
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from pymongo.errors import PyMongoError

from tgdrive.core.concurrency import owned_write
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.store import ROOT_ID

logger = logging.getLogger(__name__)

MAX_PASSWORDS = 20
# 32 letters and digits have about 190 bits, and no character needs quotes in a shell.
_ALPHABET = string.ascii_letters + string.digits
_LENGTH = 32
# The owner sees roughly when a password was used. Every request would be a write.
LAST_USED_SECONDS = 600
_SETTINGS_ID = "settings"


@dataclass(frozen=True, slots=True)
class AppPassword:
    id: str
    name: str
    digest: str
    read_only: bool
    created_at: float
    last_used_at: float | None = None
    folder_id: str | None = None

    def shown(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "read_only": self.read_only,
            "created_at": self.created_at,
            "last_used_at": self.last_used_at,
            "folder_id": self.folder_id,
        }


def _digest(password: str) -> str:
    """One fast hash is enough: these passwords are random and cannot be guessed.

    A slow hash protects passwords that people choose, and would delay every request.
    """
    return hashlib.sha256(password.encode("utf-8", "surrogatepass")).hexdigest()


class WebDavAccess:
    """Whether WebDAV is on, and who may use it. Requests read only memory."""

    def __init__(self, backend: Callable[[], Any]) -> None:
        self._backend = backend
        self._enabled = False
        self._passwords: dict[str, AppPassword] = {}
        self._loaded = False
        self._lock = asyncio.Lock()
        self._used_saved: dict[str, float] = {}
        self._saving: set[asyncio.Task[None]] = set()

    @property
    def _collection(self) -> Any:
        return self._backend().db.webdav

    async def load(self) -> None:
        if self._loaded:
            return
        async with self._lock:
            if self._loaded:
                return

            def read() -> tuple[bool, dict[str, AppPassword]]:
                collection = self._collection
                saved = collection.find_one({"_id": _SETTINGS_ID}) or {}
                rows = collection.find({"kind": "password"})
                return saved.get("enabled") is True, {
                    row["_id"]: AppPassword(
                        id=row["_id"],
                        name=row["name"],
                        digest=row["digest"],
                        read_only=row["read_only"],
                        created_at=row["created_at"],
                        last_used_at=row.get("last_used_at"),
                        folder_id=row.get("folder_id") or None,
                    )
                    for row in rows
                }

            self._enabled, self._passwords = await asyncio.to_thread(read)
            self._loaded = True

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def _write(self, *args: Any, **kwargs: Any) -> None:
        backend = self._backend()
        await owned_write(backend.write, backend.db.webdav, *args, **kwargs)

    async def _save(self, *args: Any, **kwargs: Any) -> None:
        try:
            await self._write(*args, **kwargs)
        except PyMongoError, DatabaseUnavailable:
            # The change may still be saved. Read it again before the next use.
            self._loaded = False
            raise SettingsProblem(
                "Could not save the WebDAV settings. Try again.", status=503
            ) from None

    async def snapshot(self) -> dict[str, Any]:
        await self.load()
        rows = sorted(self._passwords.values(), key=lambda row: row.created_at)
        return {
            "available": True,
            "enabled": self._enabled,
            "passwords": [row.shown() for row in rows],
        }

    async def set_enabled(self, enabled: bool) -> None:
        await self.load()
        async with self._lock:
            if not enabled:
                self._enabled = False  # At once, even if saving fails.
            await self._save(
                "replace_one",
                {"_id": _SETTINGS_ID},
                {"_id": _SETTINGS_ID, "kind": "settings", "enabled": enabled},
                upsert=True,
            )
            self._enabled = enabled

    async def create(
        self, name: str, *, read_only: bool, folder_id: str | None = None
    ) -> tuple[AppPassword, str]:
        """Save a new password; only this answer ever contains it."""
        await self.load()
        normalized_folder = (
            None if not folder_id or folder_id in {ROOT_ID, "/"} else folder_id
        )
        async with self._lock:
            if len(self._passwords) >= MAX_PASSWORDS:
                raise SettingsProblem(
                    f"You can have up to {MAX_PASSWORDS} app passwords. "
                    "Revoke one that you no longer use.",
                    code="WEBDAV_PASSWORD_LIMIT",
                    status=409,
                )
            password = "".join(secrets.choice(_ALPHABET) for _ in range(_LENGTH))
            row = AppPassword(
                id="password-" + secrets.token_hex(8),
                name=name,
                digest=_digest(password),
                read_only=read_only,
                created_at=time.time(),
                folder_id=normalized_folder,
            )
            doc: dict[str, Any] = {
                "_id": row.id,
                "kind": "password",
                "digest": row.digest,
                "name": row.name,
                "read_only": row.read_only,
                "created_at": row.created_at,
                "last_used_at": row.last_used_at,
            }
            if row.folder_id is not None:
                doc["folder_id"] = row.folder_id
            await self._save("insert_one", doc)
            self._passwords[row.id] = row
        return row, password

    async def revoke(self, identity: str) -> None:
        await self.load()
        async with self._lock:
            # First in memory: requests in progress stop now.
            if self._passwords.pop(identity, None) is None:
                raise SettingsProblem(
                    "This app password was already revoked.",
                    code="WEBDAV_PASSWORD_NOT_FOUND",
                    status=404,
                )
            await self._save("delete_one", {"_id": identity})

    def check(self, password: str) -> AppPassword | None:
        """The app password that this is, compared in constant time with each one."""
        supplied = _digest(password)
        found = None
        for row in self._passwords.values():
            if hmac.compare_digest(supplied, row.digest):
                found = row
        return found if self.enabled else None

    def allows(self, identity: object, *, write: bool = False) -> bool:
        """Whether a request that began with this password may still continue."""
        row = self._passwords.get(identity) if isinstance(identity, str) else None
        return row is not None and self.enabled and not (write and row.read_only)

    def note_used(self, identity: str) -> None:
        row = self._passwords.get(identity)
        if row is None:
            return
        now = time.time()
        self._passwords[identity] = replace(row, last_used_at=now)
        if now - self._used_saved.get(identity, 0) < LAST_USED_SECONDS:
            return
        self._used_saved[identity] = now
        task = asyncio.create_task(self._save_used(identity, now))
        self._saving.add(task)
        task.add_done_callback(self._saving.discard)

    async def _save_used(self, identity: str, now: float) -> None:
        try:
            await self._write(
                "update_one", {"_id": identity}, {"$set": {"last_used_at": now}}
            )
        except PyMongoError, DatabaseUnavailable:
            logger.debug("Could not save when an app password was used")

    async def close(self) -> None:
        await asyncio.gather(*self._saving, return_exceptions=True)

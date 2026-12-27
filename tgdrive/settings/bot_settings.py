"""Owner-managed bot upload destination, applied to the next import."""

from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from tgdrive.core.concurrency import journalled
from tgdrive.core.errors import (
    DuplicateNameError,
    NotDirectoryError,
    NotFoundError,
    TrashedItemError,
)
from tgdrive.core.errors import ValidationError as DriveValidationError
from tgdrive.core.workers import write_thread
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.store import ROOT_ID, _name_key, _normalize_path

DEFAULT_FOLDER_NAME = "TGDriveBotModeFiles"
SETTINGS_LOCATION = "/?view=settings&section=transfers#bot-mode"
_MISSING = (
    NotDirectoryError,
    NotFoundError,
    TrashedItemError,
    DriveValidationError,  # The folder is being deleted for good.
)


class BotUploadPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    folder_path: str | None = Field(default=None, max_length=17000)
    site_url: str | None = Field(default=None, max_length=2048)
    encrypt: bool = True

    @field_validator("folder_path")
    @classmethod
    def valid_folder(cls, value):
        return _normalize_path(value)[1] if value is not None else None

    @field_validator("site_url")
    @classmethod
    def valid_site(cls, value):
        if value is None:
            return None
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or any(ord(char) < 33 for char in value)
        ):
            raise ValueError("Use the HTTP or HTTPS address of your TGDrive website")
        return value.rstrip("/")


def folder_label(store, path):
    """The names from My Files to a usable folder, without reading its contents."""
    store.upload_destination(path)
    label = store.transfer_location(None, path)["folder_label"]
    return label if len(label) <= 600 else "…" + label[-599:]


class BotSettings:
    def __init__(self, settings, runtime):
        self.settings = settings
        self.runtime = runtime
        self.value = BotUploadPreferences()
        self._loaded = False
        self._lock = asyncio.Lock()

    def _read(self):
        backend = self.runtime.mongo
        row = backend.db.settings.find_one({"_id": "bot-preferences"})
        raw = row["document"] if row else {}
        return BotUploadPreferences.model_validate(raw)

    def _write(self, value):
        document = value.model_dump()
        backend = self.runtime.mongo
        backend.write(
            backend.db.settings,
            "replace_one",
            {"_id": "bot-preferences"},
            {"_id": "bot-preferences", "document": document},
            upsert=True,
        )

    async def _load(self):
        if not self._loaded:
            try:
                self.value = await asyncio.to_thread(self._read)
            except Exception:
                raise SettingsProblem(
                    "Could not read bot upload settings.", status=503
                ) from None
            self._loaded = True

    def _destination(self):
        store = self.runtime.store
        path = self.value.folder_path
        if path is None:
            item = store.db.nodes.find_one(
                {
                    "parent_id": ROOT_ID,
                    "name_key": _name_key(DEFAULT_FOLDER_NAME),
                    "trashed": False,
                },
                {"kind": 1},
            )
            if item is not None:
                if item["kind"] != "folder":
                    raise SettingsProblem(
                        f"A file named {DEFAULT_FOLDER_NAME} already exists. "
                        "Choose a bot upload folder on the website."
                    )
                path = f"/{item['_id']}"
        if path is None:
            return None, f"My Files / {DEFAULT_FOLDER_NAME}"
        return path, folder_label(store, path)

    async def snapshot(self):
        async with self._lock:
            await self._load()
            try:
                path, label = await asyncio.to_thread(self._destination)
                available = True
            except (*_MISSING, SettingsProblem):
                path, label, available = (
                    self.value.folder_path,
                    "Folder unavailable",
                    False,
                )
            site_url = getattr(self.settings, "public_url", None) or self.value.site_url
            return {
                "folder_path": self.value.folder_path,
                "resolved_path": path,
                "folder_label": label,
                "available": available,
                "enabled": bool(self.settings.main_bot_token_value),
                "encrypt": self.value.encrypt,
                "settings_url": site_url + SETTINGS_LOCATION if site_url else None,
            }

    async def save(self, value: BotUploadPreferences):
        async with self._lock:
            await self._load()
            for name in ("site_url", "encrypt"):
                if name not in value.model_fields_set:
                    value = value.model_copy(update={name: getattr(self.value, name)})
            if value.folder_path is not None:
                try:
                    await asyncio.to_thread(
                        self.runtime.store.upload_destination, value.folder_path
                    )
                except _MISSING:
                    raise SettingsProblem(
                        "Choose an existing folder outside Trash.", status=409
                    ) from None

            @journalled
            async def commit():
                try:
                    await write_thread(self._write, value)
                except Exception:
                    raise SettingsProblem(
                        "Could not save the bot upload folder. Try again.", status=503
                    ) from None
                self.value = value

            await commit()
        return await self.snapshot()

    async def encrypt(self):
        async with self._lock:
            await self._load()
            return self.value.encrypt

    async def destination(self):
        """Create the dedicated default lazily, then pin its stable folder ID."""
        async with self._lock:
            await self._load()
            try:
                path, label = await asyncio.to_thread(self._destination)
            except _MISSING:
                raise SettingsProblem(
                    "The bot upload folder was moved or deleted. "
                    "Use /set_folder to choose another on the website.",
                    status=409,
                ) from None
            if path is not None and self.value.folder_path is not None:
                return path, label
            if path is None:
                replica = getattr(self.runtime, "replica", None)
                if replica is not None:
                    await replica.before_mutation()

            @journalled
            async def commit_destination():
                nonlocal path, label
                if path is None:
                    try:
                        folder = await write_thread(
                            self.runtime.store.create_folder, "/", DEFAULT_FOLDER_NAME
                        )
                        path = f"/{folder['id']}"
                    except DuplicateNameError:
                        path, label = await asyncio.to_thread(self._destination)
                if self.value.folder_path is None:
                    value = self.value.model_copy(update={"folder_path": path})
                    try:
                        await write_thread(self._write, value)
                    except Exception:
                        raise SettingsProblem(
                            "Could not save the bot upload folder.", status=503
                        ) from None
                    self.value = value
                return path, label

            return await commit_destination()


def get_bot_settings(settings, runtime):
    service = getattr(runtime, "bot_settings", None)
    if service is None:
        service = BotSettings(settings, runtime)
        runtime.bot_settings = service
    return service

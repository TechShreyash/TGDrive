"""Owner-managed Allowed Users and import choices, applied without a restart."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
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
from tgdrive.settings.managed_settings import (
    SettingsProblem,
    saved_value,
    settings_row,
)
from tgdrive.storage.store import ROOT_ID, _name_key, _normalize_path
from tgdrive.telegram.main_bot import main_bot_status

DEFAULT_FOLDER_NAME = "TGDriveBotModeFiles"
SETTINGS_LOCATION = "/?view=settings&section=bot-imports#bot-mode"
# Telegram user IDs use at most 52 bits, so browsers can hold them exactly.
USER_ID_LIMIT = 2**52
MAX_ALLOWED_USERS = 500
_MISSING = (
    NotDirectoryError,
    NotFoundError,
    TrashedItemError,
    DriveValidationError,  # The folder is being deleted for good.
)


class AllowedUserName(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str | None = Field(default=None, max_length=64)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        if value is None:
            return None
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("Use a nickname without control characters")
        return value.strip() or None


class AllowedUser(AllowedUserName):
    id: int = Field(gt=0, lt=USER_ID_LIMIT)


class BotUploadChange(BaseModel):
    """What one settings request may change; fields left out keep their value."""

    model_config = ConfigDict(extra="forbid", strict=True)
    folder_path: str | None = Field(default=None, max_length=17000)
    site_url: str | None = Field(default=None, max_length=2048)
    encrypt: bool = True
    avoid_temporary_copies: bool = False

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


class BotUploadPreferences(BotUploadChange):
    """The saved record, also carried inside encrypted backups."""

    # None means never saved, so TELEGRAM_ADMIN_IDS still applies (ADR 0006).
    # The limit applies when adding: a longer environment list must stay readable.
    allowed_users: list[AllowedUser] | None = None

    @field_validator("allowed_users")
    @classmethod
    def unique_users(cls, value):
        if value is not None and len({row.id for row in value}) != len(value):
            raise ValueError("Allowed Users must not repeat")
        return value


def environment_users(settings) -> list[AllowedUser]:
    return [
        AllowedUser(id=identity)
        for identity in dict.fromkeys(settings.telegram_admin_ids)
        if identity < USER_ID_LIMIT
    ]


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
        self.changed: Callable[[], None] = lambda: None
        # The IDs of the saved list, so checking many imports stays cheap.
        self._listed: list[AllowedUser] | None = None
        self._ids: frozenset[int] = frozenset()
        self._loaded = False
        self._lock = asyncio.Lock()

    def _read(self):
        backend = self.runtime.mongo
        row = backend.db.settings.find_one({"_id": "bot-preferences"})
        raw = saved_value(row) if row else {}
        return BotUploadPreferences.model_validate(raw)

    def _write(self, value):
        backend = self.runtime.mongo
        backend.write(
            backend.db.settings,
            "replace_one",
            {"_id": "bot-preferences"},
            settings_row("bot-preferences", value.model_dump()),
            upsert=True,
        )

    async def _load(self):
        if not self._loaded:
            try:
                self.value = await asyncio.to_thread(self._read)
            except Exception:
                raise SettingsProblem(
                    "Could not read the bot settings.", status=503
                ) from None
            self._loaded = True

    async def load(self) -> None:
        """Read the saved record, so later access checks need no database."""
        async with self._lock:
            await self._load()

    @property
    def allowed_users(self) -> list[AllowedUser]:
        """The saved list, or the environment's until one is saved."""
        if self.value.allowed_users is not None:
            return self.value.allowed_users
        return environment_users(self.settings)

    @property
    def site_url(self) -> str | None:
        """The website address for links in chat messages, if it is known."""
        return getattr(self.settings, "public_url", None) or self.value.site_url

    @property
    def settings_url(self) -> str | None:
        return self.site_url + SETTINGS_LOCATION if self.site_url else None

    def allows(self, user_id: object) -> bool:
        saved = self.value.allowed_users
        if saved is None:
            return user_id in self.settings.telegram_admin_ids
        if saved is not self._listed:
            self._listed, self._ids = saved, frozenset(row.id for row in saved)
        return user_id in self._ids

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
                        "Choose a bot import folder on the website."
                    )
                path = f"/{item['_id']}"
        if path is None:
            return None, f"My Files / {DEFAULT_FOLDER_NAME}"
        return path, folder_label(store, path)

    async def snapshot(self, *, include_users: bool = True):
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
            return {
                "folder_path": self.value.folder_path,
                "resolved_path": path,
                "folder_label": label,
                "available": available,
                "main_bot": main_bot_status(self.runtime, self.settings),
                "encrypt": self.value.encrypt,
                "avoid_temporary_copies": self.value.avoid_temporary_copies,
                "allowed_users": (
                    [row.model_dump() for row in self.allowed_users]
                    if include_users
                    else None
                ),
                "allowed_users_saved": self.value.allowed_users is not None,
                "settings_url": self.settings_url,
            }

    @journalled
    async def _commit(self, **changes) -> None:
        value = self.value.model_copy(update=changes)
        try:
            await write_thread(self._write, value)
        except Exception:
            raise SettingsProblem(
                "Could not save the bot settings. Try again.", status=503
            ) from None
        self.value = value
        self.changed()

    async def save(self, change: BotUploadChange):
        async with self._lock:
            await self._load()
            if change.folder_path is not None:
                try:
                    await asyncio.to_thread(
                        self.runtime.store.upload_destination, change.folder_path
                    )
                except _MISSING:
                    raise SettingsProblem(
                        "Choose an existing folder outside Trash.", status=409
                    ) from None
            await self._commit(
                **{name: getattr(change, name) for name in change.model_fields_set}
            )
        return await self.snapshot()

    async def set_allowed_user(self, user: AllowedUser):
        """Add someone, or change the nickname of someone already listed."""
        async with self._lock:
            await self._load()
            users = self.allowed_users
            if self.allows(user.id):
                users = [user if row.id == user.id else row for row in users]
            elif len(users) >= MAX_ALLOWED_USERS:
                raise SettingsProblem(
                    f"TGDrive supports up to {MAX_ALLOWED_USERS} Allowed Users. "
                    "Remove one first.",
                    status=409,
                )
            else:
                users = [*users, user]
            await self._commit(allowed_users=users)
        return await self.snapshot()

    async def rename_allowed_user(self, user: AllowedUser):
        """Change a nickname without ever granting access to someone removed."""
        async with self._lock:
            await self._load()
            if not self.allows(user.id):
                raise SettingsProblem(
                    "This person is no longer an Allowed User. Reload the page.",
                    status=404,
                )
            await self._commit(
                allowed_users=[
                    user if row.id == user.id else row for row in self.allowed_users
                ]
            )
        return await self.snapshot()

    async def remove_allowed_user(self, user_id: int):
        async with self._lock:
            await self._load()
            if self.allows(user_id):
                await self._commit(
                    allowed_users=[
                        row for row in self.allowed_users if row.id != user_id
                    ]
                )
        return await self.snapshot()

    async def current(self) -> BotUploadPreferences:
        async with self._lock:
            await self._load()
            return self.value

    async def destination(self):
        """Create the dedicated default lazily, then pin its stable folder ID."""
        async with self._lock:
            await self._load()
            try:
                path, label = await asyncio.to_thread(self._destination)
            except _MISSING:
                raise SettingsProblem(
                    "The bot import folder was moved or deleted. "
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
                            "Could not save the bot import folder.", status=503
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

"""Saved owner policies and ceilings, plus unsaved governor resource budgets."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

from tgdrive.core import sizing
from tgdrive.core.concurrency import journalled
from tgdrive.core.workers import write_thread
from tgdrive.settings.managed_settings import SettingsProblem


class PerformancePreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    timezone: str = "Asia/Kolkata"
    cache_disk_limit_bytes: int | None = Field(default=None, ge=0, le=2**53 - 1)
    cache_memory_limit_bytes: int | None = Field(default=None, ge=0, le=2**53 - 1)
    staging_limit_bytes: int | None = Field(default=None, gt=0, le=2**53 - 1)
    stream_memory_limit_bytes: int | None = Field(
        default=None, ge=2 * 1024**2, le=2**53 - 1
    )
    protected_free_bytes: int | None = Field(default=None, ge=0, le=2**53 - 1)
    cache_memory_bytes: int = Field(default=256 * 1024**2, ge=0)
    cache_disk_bytes: int = Field(default=10 * 1024**3, ge=0)
    cache_min_free_bytes: int = Field(default=1024**3, ge=0)
    cache_ttl_seconds: int = Field(default=86400, ge=60, le=2**53 - 1)
    auto_preload: bool = True
    preload_max_jobs: int = Field(default=2, ge=1)
    remote_download_concurrency: int = Field(default=2, ge=1)
    # None follows the server's size.
    max_concurrent_transfers: int | None = Field(default=None, ge=1, le=64)
    telegram_upload_pipeline: int = Field(default=4, ge=1)
    telegram_request_limit: int = Field(default=8, ge=1)
    telegram_parts_per_second: int = Field(default=48, ge=1)
    telegram_media_per_bot: int = Field(default=3, ge=1)
    telegram_max_queue: int = Field(default=256, ge=1)
    upload_split_mib: int = Field(default=2000, ge=0, le=2000)
    upload_limit_bytes_per_second: int | None = Field(
        default=None, ge=1024, le=2**53 - 1
    )
    download_limit_bytes_per_second: int | None = Field(
        default=None, ge=1024, le=2**53 - 1
    )
    max_file_size: int = Field(default=16 * 1024**3, ge=1)
    staging_budget_bytes: int = Field(default=16 * 1024**3, ge=1)
    min_free_bytes: int = Field(default=1024**3, ge=0)

    @field_validator("timezone")
    @classmethod
    def timezone_exists(cls, value):
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as error:
            raise ValueError(
                "Choose a valid IANA timezone, such as Asia/Kolkata"
            ) from error
        return value

    def cache_policy(self):
        from tgdrive.media.media_policy import MediaCachePolicy

        return MediaCachePolicy(
            disk_max_bytes=self.cache_disk_bytes,
            memory_max_bytes=self.cache_memory_bytes,
            min_free_bytes=self.cache_min_free_bytes,
            ttl_seconds=self.cache_ttl_seconds,
            max_background_jobs=self.preload_max_jobs,
            auto_preload=self.auto_preload,
            scratch_max_bytes=self.stream_memory_limit_bytes
            if self.stream_memory_limit_bytes is not None
            else sizing.current().stream_bytes,
        )


def readable_by_older_versions(policy: dict[str, Any]) -> dict[str, Any]:
    """Return a policy to save that TGDrive 2.3 can open after a downgrade.

    It accepts one to eight transfers or no value, and otherwise refuses to start.
    The real number is a field of the saved row, beside this document.
    """
    transfers = policy.get("max_concurrent_transfers")
    readable = {k: v for k, v in policy.items() if k != "max_concurrent_transfers"}
    if transfers is not None:
        readable["max_concurrent_transfers"] = min(8, transfers)
    return readable


class PerformanceSettings:
    def __init__(self, settings, runtime):
        self.settings, self.runtime = settings, runtime
        initial = PerformancePreferences().model_dump()
        initial.update(
            {key: getattr(settings, key) for key in initial if hasattr(settings, key)}
        )
        transfers = getattr(settings, "max_concurrent_transfers", None)
        self._transfers_from_environment = transfers is not None
        initial["max_concurrent_transfers"] = transfers and min(64, transfers)
        initial["max_file_size"] = (
            settings.max_file_size or settings.staging_budget_bytes
        )
        self.value = PerformancePreferences.model_validate(initial)
        self._lock = asyncio.Lock()
        self._loaded = False
        self._sizes = sizing.current()
        from tgdrive.core.governor import automatic_limits

        # The governor replaces these when it has measured the disks.
        self.automatic_limits = automatic_limits({})

    @property
    def outgrown(self) -> bool:
        """The server's size changed since these settings were applied."""
        return self._sizes != sizing.current()

    def _read(self):
        backend = self.runtime.mongo
        row = backend.db.settings.find_one({"_id": "performance-preferences"})
        raw = row["document"] if row else None
        if raw is not None:
            from tgdrive.core.governor import MANAGED

            # Resource values are the governor's; ignore any saved copies.
            raw = {k: v for k, v in raw.items() if k not in MANAGED}
            if "max_concurrent_transfers" in row:
                raw["max_concurrent_transfers"] = row["max_concurrent_transfers"]
            elif raw.get("max_concurrent_transfers") == 2 and (
                not self._transfers_from_environment
            ):
                # Up to v2.3 every save stored the default of 2, chosen or not.
                del raw["max_concurrent_transfers"]
        return (
            PerformancePreferences.model_validate(self.value.model_dump() | raw)
            if raw is not None
            else self.value
        )

    def _write(self, value):
        from tgdrive.core.governor import MANAGED

        document = {k: v for k, v in value.model_dump().items() if k not in MANAGED}
        row = {
            "_id": "performance-preferences",
            "document": readable_by_older_versions(document),
        }
        transfers = value.max_concurrent_transfers
        # Automatic is saved only when it replaces a number from the environment.
        if transfers is not None or self._transfers_from_environment:
            row["max_concurrent_transfers"] = transfers
        backend = self.runtime.mongo
        backend.write(
            backend.db.settings,
            "replace_one",
            {"_id": "performance-preferences"},
            row,
            upsert=True,
        )

    async def _apply(self, value):
        from tgdrive.core.governor import constrain, measure

        pool = getattr(self.runtime, "pool", None)
        values = value.model_dump()
        measurements = None
        if value.protected_free_bytes != self.value.protected_free_bytes and (
            value.protected_free_bytes is None
        ):
            media = getattr(pool, "media_cache_dir", None) or (
                self.settings.resolved_data_dir / "media-cache"
            )
            directory = self.settings.resolved_cache_dir
            while not directory.exists():
                directory = directory.parent
            measurements = await asyncio.to_thread(measure, directory, media)
        values = constrain(values, values, self.automatic_limits, measurements)
        value = PerformancePreferences.model_validate(values)
        changed = {
            key
            for key, item in values.items()
            if getattr(self.settings, key, None) != item
            or getattr(self.value, key) != item
        }
        sizes = sizing.current()
        everything = not self._loaded or sizes != self._sizes
        for key, item in values.items():
            setattr(self.settings, key, item)
        slots = sizing.transfer_slots(self.settings)
        if not self._loaded or changed.intersection(
            {
                "telegram_upload_pipeline",
                "telegram_request_limit",
                "telegram_parts_per_second",
            }
        ):
            main_bot = getattr(getattr(self.runtime, "bot_mode", None), "client", None)
            for target in (pool, main_bot):
                configure = getattr(target, "configure_transport", None)
                if callable(configure):
                    configure(
                        upload_pipeline=value.telegram_upload_pipeline,
                        request_limit=value.telegram_request_limit,
                        parts_per_second=value.telegram_parts_per_second,
                    )
        bandwidth = getattr(self.runtime, "bandwidth", None)
        if bandwidth is not None:
            await bandwidth.configure(
                value.upload_limit_bytes_per_second,
                value.download_limit_bytes_per_second,
            )
        manager = getattr(self.runtime, "transfers", None)
        uploads = getattr(manager, "uploads", None) or getattr(
            self.runtime, "uploads", None
        )
        chunk_receivers = getattr(self.runtime, "chunk_receivers", None)
        for limiter in (
            getattr(manager, "_semaphore", None),
            getattr(manager, "_torrent_slots", None),
            getattr(uploads, "slots", None),
        ):
            set_limit = getattr(limiter, "set_limit", None)
            if callable(set_limit):
                set_limit(slots)
        archive_slots = getattr(manager, "_archive_slots", None)
        if archive_slots is not None:
            archive_slots.set_limit(sizing.archive_slots(self.settings))
        if chunk_receivers is not None:
            chunk_receivers.set_limit(sizing.chunk_slots(self.settings))
        remote = getattr(manager, "remote", None) or getattr(
            self.runtime, "remote", None
        )
        if remote is not None:
            remote.max_bytes = self.settings.upload_limit
            remote.min_free_bytes = value.min_free_bytes
            scheduler = getattr(remote, "scheduler", None)
            if scheduler is not None and (
                everything or "max_concurrent_transfers" in changed
            ):
                await scheduler.configure(slots)
        if pool is None or not hasattr(pool, "__dict__"):
            self.value, self._sizes = value, sizes
            return
        for method, key in (
            ("set_media_per_bot", "telegram_media_per_bot"),
            ("set_media_queue_limit", "telegram_max_queue"),
        ):
            setter = getattr(pool, method, None)
            if callable(setter) and (not self._loaded or key in changed):
                pending = setter(getattr(value, key))
                if not inspect.isawaitable(pending):
                    raise TypeError("Pool setters must be asynchronous")
                await pending
        from tgdrive.media.media_reader import MediaReadCache, set_media_cache_for
        from tgdrive.media.preloading import PreloadManager

        policy = value.cache_policy()
        cache = getattr(self.runtime, "media_cache", None)
        manager = getattr(self.runtime, "preloads", None)
        if manager is None:
            if cache is None:
                directory = getattr(pool, "media_cache_dir", None)
                if directory is None:
                    directory = self.settings.resolved_data_dir / "media-cache"
                remaining = getattr(self.runtime, "remaining_staging_bytes", None)
                cache = MediaReadCache(
                    directory,
                    policy,
                    storage_settings=self.settings,
                    remaining_staging_bytes=remaining,
                )
                self.runtime.media_cache = cache
                set_media_cache_for(pool, cache)
            else:
                await cache.reconfigure(policy)
                set_media_cache_for(pool, cache)
            cache.deferred_writes = True
            self.runtime.preloads = PreloadManager(pool, cache=cache, policy=policy)
        elif everything or changed.intersection(
            {
                "cache_memory_bytes",
                "cache_disk_bytes",
                "cache_min_free_bytes",
                "cache_ttl_seconds",
                "stream_memory_limit_bytes",
                "preload_max_jobs",
                "auto_preload",
            }
        ):
            await manager.reconfigure(policy)
        self.value, self._sizes = value, sizes

    async def initialize(self):
        async with self._lock:
            if not self._loaded:
                try:
                    value = await asyncio.to_thread(self._read)
                    await self._apply(value)
                except Exception:
                    raise SettingsProblem(
                        "Could not load performance settings; "
                        "check MongoDB access and saved settings, then retry.",
                        status=503,
                    ) from None
                self._loaded = True

    def etag(self):
        from tgdrive.core.governor import MANAGED

        raw = json.dumps(
            {
                key: value
                for key, value in self.value.model_dump().items()
                if key not in MANAGED
            },
            sort_keys=True,
        ).encode()
        return '"' + hashlib.sha256(raw).hexdigest() + '"'

    async def snapshot(self):
        await self.initialize()
        from tgdrive.core.governor import AUTO_FREE_SPACE_RESERVE, MANAGED

        return {
            key: value
            for key, value in self.value.model_dump().items()
            if key not in MANAGED
        } | {
            "revision": self.etag(),
            "auto_resource_limits": self.automatic_limits
            | {
                "stream_memory_limit_bytes": sizing.current().stream_bytes,
                "max_concurrent_transfers": sizing.current().transfers,
            },
            "auto_free_space_reserve": dict(AUTO_FREE_SPACE_RESERVE),
            "defaults": {
                key: value
                for key, value in PerformancePreferences().model_dump().items()
                if key not in MANAGED
            },
            "documentation_url": "https://github.com/TechShreyash/TGDrive/blob/main/docs/configuration.md",
        }

    async def save(self, changes, *, expected=None):
        from tgdrive.core.governor import MANAGED

        if MANAGED.intersection(changes):
            raise SettingsProblem(
                "TGDrive tunes effective budgets automatically. "
                "Save resource ceilings instead of effective budget fields.",
                status=422,
            )
        await self.initialize()
        async with self._lock:
            if expected is not None and expected != self.etag():
                raise SettingsProblem(
                    "Settings changed in another tab. Reload before saving.", status=409
                )
            value = PerformancePreferences.model_validate(
                self.value.model_dump() | changes
            )

            @journalled
            async def commit_and_apply():
                try:
                    await write_thread(self._write, value)
                except SettingsProblem:
                    raise
                except ValueError:
                    raise
                except Exception:
                    raise SettingsProblem(
                        "Could not save performance settings. No changes were applied.",
                        status=503,
                    ) from None
                try:
                    await self._apply(value)
                except Exception:
                    restored = True
                    try:
                        await write_thread(self._write, self.value)
                        await self._apply(self.value)
                    except Exception:
                        restored = False
                    detail = (
                        "Could not apply performance settings. "
                        "The previous policy was restored."
                        if restored
                        else "Could not apply performance settings. "
                        "Restart the service to reconcile the saved policy."
                    )
                    raise SettingsProblem(detail, status=503) from None

            await commit_and_apply()
        return await self.snapshot()


def get_performance_settings(settings, runtime):
    service = getattr(runtime, "performance_settings", None)
    if service is None:
        service = PerformanceSettings(settings, runtime)
        runtime.performance_settings = service
    return service

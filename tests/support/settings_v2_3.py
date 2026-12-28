"""The rules that TGDrive 2.3 applies to saved settings. Do not change this copy.

An owner may go back to 2.3 after an update. It refuses to start, or refuses a
backup, when a saved policy breaks one of these rules.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

_LARGEST = 2**53 - 1


class PerformancePreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    timezone: str = "Asia/Kolkata"
    cache_disk_limit_bytes: int | None = Field(default=None, ge=0, le=_LARGEST)
    cache_memory_limit_bytes: int | None = Field(default=None, ge=0, le=_LARGEST)
    staging_limit_bytes: int | None = Field(default=None, gt=0, le=_LARGEST)
    stream_memory_limit_bytes: int | None = Field(
        default=None, ge=2 * 1024**2, le=_LARGEST
    )
    protected_free_bytes: int | None = Field(default=None, ge=0, le=_LARGEST)
    cache_memory_bytes: int = Field(default=256 * 1024**2, ge=0)
    cache_disk_bytes: int = Field(default=10 * 1024**3, ge=0)
    cache_min_free_bytes: int = Field(default=1024**3, ge=0)
    cache_ttl_seconds: int = Field(default=86400, ge=60, le=_LARGEST)
    auto_preload: bool = True
    # The media cache of 2.3 accepts at most 8.
    preload_max_jobs: int = Field(default=2, ge=1, le=8)
    remote_download_concurrency: int = Field(default=2, ge=1)
    max_concurrent_transfers: int = Field(default=2, ge=1, le=8)
    telegram_upload_pipeline: int = Field(default=4, ge=1)
    telegram_request_limit: int = Field(default=8, ge=1)
    telegram_parts_per_second: int = Field(default=48, ge=1)
    telegram_media_per_bot: int = Field(default=3, ge=1)
    telegram_max_queue: int = Field(default=256, ge=1)
    upload_split_mib: int = Field(default=2000, ge=0, le=2000)
    upload_limit_bytes_per_second: int | None = Field(
        default=None, ge=1024, le=_LARGEST
    )
    download_limit_bytes_per_second: int | None = Field(
        default=None, ge=1024, le=_LARGEST
    )
    max_file_size: int = Field(default=16 * 1024**3, ge=1)
    staging_budget_bytes: int = Field(default=16 * 1024**3, ge=1)
    min_free_bytes: int = Field(default=1024**3, ge=0)


class BotUploadPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    folder_path: str | None = Field(default=None, max_length=17000)
    site_url: str | None = Field(default=None, max_length=2048)
    encrypt: bool = True


# A backup must hold exactly these policies.
POLICIES: dict[str, type[BaseModel]] = {
    "performance-preferences.json": PerformancePreferences,
    "bot-preferences.json": BotUploadPreferences,
}

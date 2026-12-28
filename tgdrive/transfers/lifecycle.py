"""Typed lifecycle records for durable transfer jobs with legacy dict compatibility."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from typing import Any, ClassVar

ARCHIVE_KINDS: frozenset[str] = frozenset({"archive", "extract", "pdf_password"})
WORKSPACE_KINDS: frozenset[str] = ARCHIVE_KINDS | {"torrent"}

_COMMON_DEFAULT_SKIP_FALSE = frozenset(
    {
        "send_started",
        "metadata_committed",
        "cancel_requested",
        "restart_retryable",
        "history_cleared",
        "demo_read_only",
        "interrupted_workspace_cleanup_pending",
        "interrupted_bot_cleanup_pending",
        "allow_public_exposure",
        "copy_replace",
        "archive_password_required",
        "archive_ready",
        "archive_downloaded",
        "archive_extracted",
        "select_files",
        "torrent_downloaded",
        "source_stalled",
        "single_threaded",
        "name_from_source",
        "bot_copy_deleted",
        "bot_resend",
        "deletion_cleanup_started",
    }
)


@dataclass(frozen=True, slots=True)
class _LifecycleBase:
    kind: str | None = None
    source_kind: str | None = None
    name: str | None = None
    destination: str | None = None
    destination_id: str | None = None
    local_path: str | None = None
    staging_directory: str | None = None
    staging_size: int = 0
    staging_written: int = 0
    size: int | None = None
    send_started: bool = False
    remote_message_id: int | None = None
    sender: str | None = None
    random_id: int | None = None
    multipart_plan: dict[str, Any] | None = None
    metadata_committed: bool = False
    catalog_revision: int | None = None
    protected_revision: int | None = None
    cancel_requested: bool = False
    restart_retryable: bool = False
    interrupted_upload_recovery: str | None = None
    history_cleared: bool = False
    demo_read_only: bool = False
    retry_at: float | None = None
    channel_retry_at: float | None = None
    backup_retry_at: float | None = None
    lineage_retry_at: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DeviceUpload(_LifecycleBase):
    """Ordinary browser/device upload or receipt handoff."""

    lifecycle_type: ClassVar[str] = "device_upload"
    folder_upload: dict[str, Any] | None = None
    retry_attempt: int | None = None


@dataclass(frozen=True, slots=True)
class WorkspaceJob(_LifecycleBase):
    """Workspace parent or child job (archive, extract, PDF password, torrent)."""

    lifecycle_type: ClassVar[str] = "workspace_job"
    workspace_kind: str = "archive"
    parent_id: str | None = None
    file_index: int | None = None
    interrupted_workspace_cleanup_pending: bool = False
    # Archive & PDF password fields
    members: list[dict[str, Any]] | None = None
    allow_public_exposure: bool = False
    archive_source: dict[str, Any] | None = None
    folder_name: str | None = None
    archive_password_required: bool = False
    archive_ready: bool = False
    archive_downloaded: bool = False
    archive_extracted: bool = False
    archive_plan: dict[str, Any] | None = None
    archive_folders: dict[str, str] | None = None
    archive_completed: list[int] | None = None
    pdf_password_operation: str | None = None
    pdf_output_limit: int | None = None
    # Torrent fields
    source: str | None = None
    select_files: bool = False
    torrent_manifest: dict[str, Any] | None = None
    torrent_selection: list[int] | None = None
    torrent_downloaded: bool = False
    torrent_tree: dict[str, Any] | None = None
    torrent_completed: list[int] | None = None
    source_attempt: int | None = None
    source_retry_at: float | None = None
    source_stalled: bool = False


@dataclass(frozen=True, slots=True)
class UrlImport(_LifecycleBase):
    """Server-side HTTP(S) URL import."""

    lifecycle_type: ClassVar[str] = "url_import"
    kind: str | None = "remote"
    source_kind: str | None = "remote"
    url: str | None = None
    single_threaded: bool = False
    # The owner chose no name, so a retry asks the source again.
    name_from_source: bool = False
    download_mode: str | None = None
    source_attempt: int | None = None
    source_retry_at: float | None = None
    interrupted_workspace_cleanup_pending: bool = False


@dataclass(frozen=True, slots=True)
class BotIntake(_LifecycleBase):
    """Telegram bot-mode ingestion and temporary copy cleanup tracking."""

    lifecycle_type: ClassVar[str] = "bot_intake"
    kind: str | None = "receiving"
    source_kind: str | None = "telegram"
    bot_source: dict[str, Any] | None = None
    bot_operation_id: str | None = None
    bot_encrypt: bool | None = None
    bot_avoid_copy: bool | None = None
    # The original in Telegram can no longer be read, so a retry cannot work.
    bot_resend: bool = False
    bot_folder_label: str | None = None
    bot_retry_at: float | None = None
    bot_copy_message_id: int | None = None
    bot_copy_deleted: bool = False
    bot_intake: dict[str, Any] | None = None
    interrupted_bot_cleanup_pending: bool = False


@dataclass(frozen=True, slots=True)
class DeletionIntent(_LifecycleBase):
    """Permanent Trash deletion job backed by a catalog deletion intent."""

    lifecycle_type: ClassVar[str] = "deletion_intent"
    kind: str | None = "delete"
    deletion_id: str | None = None
    deletion_cleanup_started: bool = False


@dataclass(frozen=True, slots=True)
class CopyJob(_LifecycleBase):
    """Copy of more items than one request adds to the catalog."""

    lifecycle_type: ClassVar[str] = "copy_job"
    kind: str | None = "copy"
    copy_items: list[str] | None = None
    # A WebDAV client chooses the name, and may replace the item that has it.
    copy_name: str | None = None
    copy_replace: bool = False


type TransferLifecycle = (
    DeviceUpload | WorkspaceJob | UrlImport | BotIntake | DeletionIntent | CopyJob
)

_LIFECYCLE_CLASSES: dict[str, type[TransferLifecycle]] = {
    DeviceUpload.lifecycle_type: DeviceUpload,
    WorkspaceJob.lifecycle_type: WorkspaceJob,
    UrlImport.lifecycle_type: UrlImport,
    BotIntake.lifecycle_type: BotIntake,
    DeletionIntent.lifecycle_type: DeletionIntent,
    CopyJob.lifecycle_type: CopyJob,
}

_FIELD_NAMES: dict[type[TransferLifecycle], frozenset[str]] = {
    cls: frozenset(f.name for f in fields(cls)) for cls in _LIFECYCLE_CLASSES.values()
}


def _classify(data: Mapping[str, Any]) -> type[TransferLifecycle]:
    if data.get("kind") == "copy":
        return CopyJob  # An older version saves another type for it.
    explicit = data.get("lifecycle_type")
    if isinstance(explicit, str) and explicit in _LIFECYCLE_CLASSES:
        return _LIFECYCLE_CLASSES[explicit]
    if data.get("kind") == "delete" or data.get("deletion_id"):
        return DeletionIntent
    if data.get("torrent_parent_id") or data.get("archive_parent_id"):
        return WorkspaceJob
    if data.get("source_kind") == "telegram" or data.get("bot_source"):
        return BotIntake
    if (
        data.get("source_kind") in WORKSPACE_KINDS
        or data.get("kind") in WORKSPACE_KINDS
    ):
        return WorkspaceJob
    if data.get("source_kind") == "remote" or data.get("kind") == "remote":
        return UrlImport
    return DeviceUpload


def _workspace_kind_from_dict(data: Mapping[str, Any]) -> str:
    explicit = data.get("workspace_kind")
    if isinstance(explicit, str) and explicit in WORKSPACE_KINDS:
        return explicit
    if data.get("torrent_parent_id"):
        return "torrent"
    if data.get("archive_parent_id"):
        return "extract"
    for candidate in (data.get("source_kind"), data.get("kind")):
        if isinstance(candidate, str) and candidate in WORKSPACE_KINDS:
            return candidate
    return "archive"


def _int_or_zero(value: Any) -> int:
    return value if type(value) is int and value >= 0 else 0


def _same[T](value: T) -> T:
    return value


def lifecycle_from_dict(
    data: Mapping[str, Any], *, shared: bool = False
) -> TransferLifecycle:
    """Parse either a typed lifecycle payload or a legacy untyped context dict.

    ``shared`` keeps references to values that no caller will change, instead of
    copying long file lists.
    """
    keep = _same if shared else copy.deepcopy
    cls = _classify(data)
    allowed = _FIELD_NAMES[cls]
    kwargs: dict[str, Any] = {}
    extra: dict[str, Any] = {}
    workspace_cleanup_pending = False

    for key, value in data.items():
        if key == "lifecycle_type":
            continue
        if key in (
            "interrupted_import_cleanup_pending",
            "interrupted_workspace_cleanup_pending",
        ):
            if "interrupted_workspace_cleanup_pending" in allowed:
                workspace_cleanup_pending = workspace_cleanup_pending or bool(value)
            else:
                extra[key] = keep(value)
            continue
        if key in ("torrent_parent_id", "archive_parent_id") and cls is WorkspaceJob:
            if value is not None:
                kwargs.setdefault("parent_id", value)
            continue
        if key in ("torrent_file_index", "archive_file_index") and cls is WorkspaceJob:
            if value is not None:
                kwargs.setdefault("file_index", value)
            continue
        if key in allowed and key != "extra":
            if key in ("staging_size", "staging_written"):
                kwargs[key] = _int_or_zero(value)
            elif key in _COMMON_DEFAULT_SKIP_FALSE:
                kwargs[key] = bool(value)
            elif key in ("destination", "kind") and value is None:
                continue
            else:
                kwargs[key] = keep(value)
        else:
            extra[key] = keep(value)

    if workspace_cleanup_pending:
        kwargs["interrupted_workspace_cleanup_pending"] = True
    if cls is WorkspaceJob:
        kwargs["workspace_kind"] = _workspace_kind_from_dict(data)
    if extra:
        kwargs["extra"] = extra
    return cls(**kwargs)


def lifecycle_from_persisted(item: Mapping[str, Any]) -> TransferLifecycle:
    """Deserialize either new typed ``lifecycle`` or legacy ``context`` rows."""
    raw_lifecycle = item.get("lifecycle")
    raw_context = item.get("context")
    if isinstance(raw_lifecycle, Mapping) and "lifecycle_type" in raw_lifecycle:
        return lifecycle_from_dict(raw_lifecycle)
    if isinstance(raw_context, Mapping):
        merged: dict[str, Any] = dict(raw_context)
        if isinstance(raw_lifecycle, Mapping) and raw_lifecycle.get("history_cleared"):
            merged["history_cleared"] = True
        return lifecycle_from_dict(merged)
    raise ValueError("invalid job lifecycle")


def _dump_fields(
    lifecycle: TransferLifecycle,
    *,
    include_type: bool,
    legacy_parent_keys: bool,
    shared: bool = False,
) -> dict[str, Any]:
    keep = _same if shared else copy.deepcopy
    result: dict[str, Any] = {}
    if include_type:
        result["lifecycle_type"] = lifecycle.lifecycle_type
    for item in fields(lifecycle):
        name = item.name
        if name == "extra":
            continue
        value = getattr(lifecycle, name)
        if value is None:
            continue
        if name in _COMMON_DEFAULT_SKIP_FALSE and value is False:
            continue
        if name in ("staging_size", "staging_written") and value == 0:
            continue
        if legacy_parent_keys and isinstance(lifecycle, WorkspaceJob):
            if name == "parent_id":
                key = (
                    "torrent_parent_id"
                    if lifecycle.workspace_kind == "torrent"
                    else "archive_parent_id"
                )
                result[key] = keep(value)
                continue
            if name == "file_index":
                key = (
                    "torrent_file_index"
                    if lifecycle.workspace_kind == "torrent"
                    else "archive_file_index"
                )
                result[key] = keep(value)
                continue
            if name == "workspace_kind":
                continue
        result[name] = keep(value)
    for key, value in lifecycle.extra.items():
        if key not in result:
            result[key] = keep(value)
    return result


def lifecycle_to_dict(
    lifecycle: TransferLifecycle, *, shared: bool = False
) -> dict[str, Any]:
    """Serialize a typed lifecycle record for durable MongoDB persistence."""
    return _dump_fields(
        lifecycle, include_type=True, legacy_parent_keys=False, shared=shared
    )


def lifecycle_to_context_dict(lifecycle: TransferLifecycle) -> dict[str, Any]:
    """Project a typed lifecycle record to the in-memory compatibility dict."""
    return _dump_fields(lifecycle, include_type=False, legacy_parent_keys=True)


def bot_cleanup_pending_for(lifecycle: TransferLifecycle) -> bool:
    if not isinstance(lifecycle, BotIntake):
        return False
    plan = lifecycle.bot_intake
    return bool(
        isinstance(plan, dict)
        and (plan.get("dispatched") or plan.get("message_id"))
        and not plan.get("cleaned")
        and not plan.get("reviewed_at")
    )

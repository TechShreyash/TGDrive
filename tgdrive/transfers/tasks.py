"""Bounded transfer state and background-task supervision."""

from __future__ import annotations

import asyncio
import copy
import errno
import logging
import math
import secrets
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from aiohttp import ClientConnectionError, ClientPayloadError
from pymongo.errors import PyMongoError
from telethon.errors import RpcCallFailError, ServerError, TimedOutError

from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.core.workers import write_thread
from tgdrive.observability.log_descriptions import BOT_CHECK_MY_FILES
from tgdrive.observability.owner_logs import TRANSFER_AREAS, Outcome, OwnerLogs
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.transfers.history_store import TransferHistoryStore
from tgdrive.transfers.lifecycle import (
    ARCHIVE_KINDS,
    BotIntake,
    DeletionIntent,
    DeviceUpload,
    TransferLifecycle,
    UrlImport,
    WorkspaceJob,
    bot_cleanup_pending_for,
    lifecycle_from_dict,
    lifecycle_from_persisted,
    lifecycle_to_context_dict,
    lifecycle_to_dict,
)
from tgdrive.transfers.task_history import (
    CursorHistoryPage,
    HistoryCursor,
    NumberedHistoryPage,
    folder_identity,
)
from tgdrive.transfers.task_history_index import TaskHistoryIndex

logger = logging.getLogger(__name__)
_DEFAULT_CANCEL_GRACE_SECONDS = 10.0
_SHUTDOWN_DRAIN_SECONDS = 5.0
_PROGRESS_JOURNAL_SECONDS = 0.5
_PROGRESS_STALE_SECONDS = 15.0
UPLOAD_RETRY_DELAYS = (5.0, 15.0, 45.0)

_BYTE_PHASES = frozenset(
    {
        "saving",
        "downloading",
        "uploading",
        "torrent_uploading",
        "archiving",
        "extracting",
    }
)
_ERROR_UNSET = object()
UPLOAD_RESTART_ERROR = (
    "TGDrive stopped before this transfer finished. Start a new upload."
)
_RESTART_PDF_HINT = "Start a new PDF password operation."
_WORKSPACE_RESTART_GUIDANCE = {
    "remote": "Start a new URL import.",
    "torrent": "Start a new torrent import.",
    "archive": "Create the ZIP again.",
    "extract": "Start a new extraction.",
    "pdf_password": _RESTART_PDF_HINT,
}
BOT_RESTART_GUIDANCE = "Send the attachment again in Telegram."
BOT_INTAKE_CLEANUP_PENDING = "Temporary plaintext cleanup is pending; review Transfers."


def upload_effects(plan):
    """Original messages and optional sidecars share retry/cleanup ownership."""
    if not isinstance(plan, dict) or not isinstance(plan.get("parts"), list):
        return []
    sidecars = [
        plan[key]
        for key in ("poster", "thumbnail", "storyboard")
        if isinstance(plan.get(key), dict)
    ]
    return plan["parts"] + sidecars


# Backward-compatible aliases for callers importing transfer-task internals.
_journalled = journalled
_owned_worker = owned_worker


def _retry_after_restart(error: Exception) -> bool:
    """Only known temporary transport failures may restart without owner input."""
    from tgdrive.recovery.backup import BackupError, RecoveryConflict
    from tgdrive.transfers.remote import (
        RemoteHTTPError,
        RemoteResolutionError,
        RemoteTimeout,
    )

    if isinstance(error, RecoveryConflict):
        return False
    if isinstance(error, BackupError) and isinstance(error.__cause__, Exception):
        # Checkpoint publication wraps provider errors in a safe domain exception.
        error = error.__cause__
    if isinstance(
        error,
        (
            ConnectionError,
            TimeoutError,
            ClientConnectionError,
            ClientPayloadError,
            ServerError,
            RpcCallFailError,
            TimedOutError,
            RemoteResolutionError,
            RemoteTimeout,
        ),
    ):
        return True
    if isinstance(error, RemoteHTTPError):
        return error.status in {408, 429} or 500 <= error.status <= 599
    return isinstance(error, OSError) and error.errno in {
        errno.ENETDOWN,
        errno.ENETUNREACH,
        errno.ENETRESET,
        errno.ECONNABORTED,
        errno.ECONNRESET,
        errno.ETIMEDOUT,
        errno.EHOSTUNREACH,
    }


def _failure_diagnostic(error: Exception) -> tuple[str, str]:
    """Stable categories/actions without formatting private exception messages."""
    from tgdrive.recovery.backup import BackupError, RecoveryConflict
    from tgdrive.telegram.connection_errors import connection_problem
    from tgdrive.transfers.remote import (
        RemoteHTTPError,
        RemoteRetriesExhausted,
        RemoteTooLarge,
        UnsafeRemoteURL,
    )

    if isinstance(error, RecoveryConflict):
        return (
            "RECOVERY_REQUIRED",
            "check Backups and follow recovery guidance",
        )
    if isinstance(error, (DatabaseUnavailable, PyMongoError)):
        return "DATABASE_UNAVAILABLE", "restore MongoDB access and retry the transfer"
    if isinstance(error, OSError) and error.errno in {errno.ENOSPC, errno.EDQUOT}:
        return "STAGING_FULL", "free unrelated disk space; preserve unfinished uploads"
    problem = connection_problem(error, "bot")
    if problem is not None and problem.code in {
        "TELEGRAM_CREDENTIALS_REVOKED",
        "TELEGRAM_CHANNEL_ACCESS",
        "TELEGRAM_ACCOUNT_REMOVED",
    }:
        return problem.code, "repair the account or channel in Connections and retry"
    if isinstance(error, RemoteHTTPError):
        code = (
            f"REMOTE_HTTP_{error.status}"
            if type(error.status) is int and 100 <= error.status <= 599
            else "REMOTE_HTTP_ERROR"
        )
        return code, "check source availability and access before retrying"
    if isinstance(error, RemoteRetriesExhausted):
        return (
            "REMOTE_RETRIES_EXHAUSTED",
            "check source availability or use another link",
        )
    if isinstance(error, UnsafeRemoteURL):
        return "REMOTE_URL_BLOCKED", "check the source URL and outbound network policy"
    if isinstance(error, RemoteTooLarge):
        return "REMOTE_FILE_TOO_LARGE", "check the configured upload limit"
    if isinstance(error, BackupError):
        return "CHECKPOINT_FAILED", "check Backups before retrying"
    if _retry_after_restart(error):
        return "TRANSPORT_INTERRUPTED", "restore the connection and retry the transfer"
    return "TRANSFER_FAILED", "inspect the transfer error in Transfers"


class TransferStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    COMPLETED = "completed"
    ERROR = "error"
    CANCELLED = "cancelled"


_TERMINAL = {
    TransferStatus.COMPLETED,
    TransferStatus.ERROR,
    TransferStatus.CANCELLED,
}

_LOG_OUTCOMES: dict[TransferStatus, Outcome] = {
    TransferStatus.ERROR: "Failed",
    TransferStatus.COMPLETED: "Completed",
    TransferStatus.CANCELLED: "Cancelled",
}


@dataclass(slots=True)
class TransferRecord:
    id: str
    phase: str
    status: TransferStatus = TransferStatus.QUEUED
    current: int = 0
    total: int = 0
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    progress_updated_at: float | None = None
    _progress_samples: deque[tuple[float, int]] = field(
        default_factory=lambda: deque(maxlen=64), repr=False
    )
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    task: asyncio.Task[None] | None = field(default=None, repr=False)
    cancel_handle: asyncio.TimerHandle | None = field(default=None, repr=False)

    context: dict[str, Any] = field(default_factory=dict)
    _lifecycle: TransferLifecycle | None = field(default=None, init=False, repr=False)
    _lifecycle_snapshot: dict[str, Any] | None = field(
        default=None, init=False, repr=False
    )
    _accepted: bool = field(default=True, repr=False)
    _committed: TransferRecord | None = field(default=None, repr=False)

    def _seed_lifecycle(self, value: TransferLifecycle) -> None:
        self._lifecycle = value
        self._lifecycle_snapshot = copy.deepcopy(self.context)

    @property
    def lifecycle(self) -> TransferLifecycle:
        cached = self._lifecycle
        if cached is not None and self.context == self._lifecycle_snapshot:
            return cached
        parsed = lifecycle_from_dict(self.context)
        self._lifecycle = parsed
        self._lifecycle_snapshot = copy.deepcopy(self.context)
        return parsed

    @lifecycle.setter
    def lifecycle(self, value: TransferLifecycle) -> None:
        self.context = lifecycle_to_context_dict(value)
        self._lifecycle = value
        self._lifecycle_snapshot = copy.deepcopy(self.context)

    @property
    def committed(self) -> TransferRecord:
        return self._committed or self

    @property
    def ordinary_upload(self) -> bool:
        lc = self.lifecycle
        return (
            isinstance(lc, DeviceUpload)
            and lc.kind in {"receiving", "upload"}
            and lc.source_kind in {None, "upload"}
        )

    @property
    def staged_upload(self) -> bool:
        """An upload whose bytes are complete on this server, so it can repeat."""
        if self.ordinary_upload:
            return True
        lc = self.lifecycle
        if isinstance(lc, UrlImport):
            return bool(lc.local_path and lc.size)
        return isinstance(lc, WorkspaceJob) and (
            lc.parent_id is not None or lc.archive_ready
        )

    @property
    def remote_import_kind(self) -> str | None:
        lc = self.lifecycle
        if isinstance(lc, UrlImport):
            return "remote"
        if isinstance(lc, WorkspaceJob) and lc.workspace_kind == "torrent":
            return "torrent"
        return None

    @property
    def bot_import(self) -> bool:
        return isinstance(self.lifecycle, BotIntake)

    @property
    def bot_import_interrupted_on_restart(self) -> bool:
        lc = self.lifecycle
        return isinstance(lc, BotIntake) and (
            not self.terminal
            or (
                self.status is TransferStatus.ERROR
                and not self.requires_new_upload
                and (self.phase == "interrupted" or lc.restart_retryable)
            )
        )

    @property
    def bot_restart_guidance(self) -> str:
        lc = self.lifecycle
        if isinstance(lc, BotIntake) and (
            lc.bot_copy_message_id or (lc.bot_encrypt is False and lc.send_started)
        ):
            return BOT_CHECK_MY_FILES
        return BOT_RESTART_GUIDANCE

    @property
    def workspace_job_kind(self) -> str | None:
        lc = self.lifecycle
        if isinstance(lc, WorkspaceJob):
            return lc.workspace_kind
        if isinstance(lc, UrlImport):
            return "remote"
        return None

    @property
    def workspace_parent_id(self) -> str | None:
        lc = self.lifecycle
        if isinstance(lc, WorkspaceJob) and isinstance(lc.parent_id, str):
            return lc.parent_id
        return None

    @property
    def workspace_cleanup_pending(self) -> bool:
        lc = self.lifecycle
        return isinstance(lc, (WorkspaceJob, UrlImport)) and (
            lc.interrupted_workspace_cleanup_pending
        )

    @property
    def requires_new_upload(self) -> bool:
        return self.lifecycle.interrupted_upload_recovery == "start_again"

    @property
    def terminal(self) -> bool:
        return self.committed.status in _TERMINAL

    @property
    def history_hidden(self) -> bool:
        committed_lc = self.committed.lifecycle
        is_child = (
            isinstance(committed_lc, WorkspaceJob)
            and committed_lc.parent_id is not None
        )
        return is_child or (self.terminal and committed_lc.history_cleared)

    @property
    def history_visible(self) -> bool:
        return not self.history_hidden and not isinstance(
            self.committed.lifecycle, DeletionIntent
        )

    @property
    def history_kind(self) -> str:
        lc = self.committed.lifecycle
        return lc.source_kind or lc.kind or "upload"

    @property
    def history_folder(self) -> str | None:
        lc = self.committed.lifecycle
        folder = lc.folder_upload if isinstance(lc, DeviceUpload) else None
        return folder_identity(self.history_kind, folder)

    @property
    def bot_intake_copy_uncertain(self) -> bool:
        return self._bot_intake_copy_uncertain(self.lifecycle)

    @staticmethod
    def _bot_intake_copy_uncertain(lc: TransferLifecycle) -> bool:
        if not isinstance(lc, BotIntake):
            return False
        plan = lc.bot_intake
        return isinstance(plan, dict) and (
            plan.get("review_required") is True
            or (plan.get("dispatched") is True and not plan.get("message_id"))
        )

    @property
    def bot_intake_review_required(self) -> bool:
        return self._bot_intake_review_required(self.lifecycle)

    def _bot_intake_review_required(self, lc: TransferLifecycle) -> bool:
        return (
            self._bot_intake_copy_uncertain(lc)
            and bot_cleanup_pending_for(lc)
            and (self.task is None or self.task.done())
        )

    @property
    def archive_needs_password(self) -> bool:
        return self._archive_needs_password(self.lifecycle)

    @staticmethod
    def _archive_needs_password(lc: TransferLifecycle) -> bool:
        return isinstance(lc, WorkspaceJob) and bool(
            lc.archive_password_required
            and not (lc.archive_ready or lc.archive_extracted)
        )

    def _structural_stage(
        self,
        *,
        lc: TransferLifecycle,
        phase: str,
        cleanup_pending: bool,
        review_required: bool,
        download_mode: str | None,
        is_byte_transfer: bool,
        needs_password: bool,
    ) -> dict[str, Any]:
        if isinstance(lc, DeletionIntent):
            stage_kind = "delete"
            workspace_kind = None
        elif isinstance(lc, BotIntake):
            stage_kind = "bot_intake"
            workspace_kind = None
        elif isinstance(lc, WorkspaceJob):
            stage_kind = "workspace"
            workspace_kind = lc.workspace_kind
        elif isinstance(lc, UrlImport):
            stage_kind = "url_import"
            workspace_kind = None
        else:
            stage_kind = "upload"
            workspace_kind = None

        wait_reason: str | None = None
        if phase in {"cleanup_pending", "bot_intake_cleanup"} or (
            cleanup_pending and review_required
        ):
            stage_state = "cleanup_pending"
            if review_required:
                wait_reason = "intake_review"
            elif cleanup_pending:
                wait_reason = "intake_cleanup"
        elif self.status is TransferStatus.COMPLETED:
            stage_state = "completed"
        elif self.status is TransferStatus.CANCELLED:
            stage_state = "cancelled"
        elif self.status is TransferStatus.ERROR:
            stage_state = "interrupted" if phase == "interrupted" else "failed"
        elif self.status is TransferStatus.CANCELLING:
            stage_state = "cleanup_pending"
        elif phase == "finalizing":
            stage_state = "finalizing"
        elif phase == "waiting_for_telegram":
            stage_state = "waiting"
            wait_reason = "telegram_reconnect"
        elif phase == "waiting_for_staging" or (
            phase in {"checking_source", "downloading"}
            and download_mode == "waiting_storage"
        ):
            stage_state = "waiting"
            wait_reason = "staging_space"
        elif phase == "waiting_for_memory":
            stage_state = "waiting"
            wait_reason = "server_memory"
        elif phase == "checking_source" and download_mode == "queued":
            stage_state = "waiting"
            wait_reason = "source_queue"
        elif phase in {
            "retry_wait",
            "source_retry_wait",
            "backup_pending",
            "deletion_retry_pending",
        }:
            stage_state = "waiting"
            wait_reason = "retry_backoff"
        elif phase == "torrent_select":
            stage_state = "waiting"
            wait_reason = "file_selection"
        elif phase == "checking_backup":
            stage_state = "waiting"
            wait_reason = "backup_check"
        elif phase == "waiting_for_uploads":
            stage_state = "waiting"
            wait_reason = "active_uploads"
        elif self.status is TransferStatus.QUEUED:
            stage_state = "queued"
        else:
            stage_state = "active"

        if (
            needs_password
            and wait_reason is None
            and phase != "archiving"
            and self.status not in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}
        ):
            wait_reason = "password_required"

        recovery = lc.interrupted_upload_recovery
        unretryable_upload = recovery in {
            "start_again",
            "original_required",
            "restore_staging",
        }
        uncertain_bot = (
            self._bot_intake_copy_uncertain(lc)
            and isinstance(lc, BotIntake)
            and not (isinstance(lc.bot_intake, dict) and "marker" in lc.bot_intake)
        )
        is_retryable = (
            self.status in {TransferStatus.ERROR, TransferStatus.QUEUED}
            and not unretryable_upload
            and not uncertain_bot
            and not (self.status is TransferStatus.QUEUED and phase == "torrent_select")
        ) or (
            isinstance(lc, DeletionIntent) and self.status is TransferStatus.CANCELLED
        )

        return {
            "stage_kind": stage_kind,
            "stage_state": stage_state,
            "stage_phase": phase,
            "wait_reason": wait_reason,
            "workspace_kind": workspace_kind,
            "is_waiting": stage_state in {"queued", "waiting", "cleanup_pending"},
            "is_byte_transfer": is_byte_transfer,
            "is_terminal": self.status in _TERMINAL,
            "is_retryable": is_retryable,
        }

    def as_dict(self) -> dict[str, Any]:
        if self._committed is not None:
            return self._committed.as_dict()
        lc = self.lifecycle
        now = time.time()
        elapsed = (
            max(0.0, (self.finished_at or now) - self.started_at)
            if self.started_at is not None
            else 0.0
        )
        is_terminal = self.status in _TERMINAL
        is_byte_transfer = (
            self.status is TransferStatus.RUNNING
            and self.phase in _BYTE_PHASES
            and not isinstance(lc, DeletionIntent)
        )
        speed = None
        eta = None
        if (
            is_byte_transfer
            and self.progress_updated_at is not None
            and len(self._progress_samples) >= 2
            and time.monotonic() - self._progress_samples[-1][0]
            <= _PROGRESS_STALE_SECONDS
        ):
            first_at, first_bytes = self._progress_samples[0]
            last_at, last_bytes = self._progress_samples[-1]
            duration = last_at - first_at
            if duration > 0 and last_bytes > first_bytes:
                speed = (last_bytes - first_bytes) / duration
                if self.total > self.current:
                    eta = (self.total - self.current) / speed
        download_mode = (
            lc.download_mode
            if isinstance(lc, UrlImport)
            and self.phase in {"checking_source", "downloading"}
            else None
        )
        if download_mode in {"warm", "queued", "waiting_storage"}:
            eta = None
        candidate_deadlines: list[float | None] = [
            lc.retry_at,
            lc.backup_retry_at,
            lc.lineage_retry_at,
        ]
        if self.phase == "source_retry_wait" and isinstance(
            lc, (UrlImport, WorkspaceJob)
        ):
            candidate_deadlines.append(lc.source_retry_at)
        deadlines = [
            value
            for value in candidate_deadlines
            if (type(value) is int or type(value) is float) and math.isfinite(value)
        ]
        phase, error = self.phase, self.error
        cleanup_pending = bot_cleanup_pending_for(lc)
        review_required = self._bot_intake_review_required(lc)
        needs_password = self._archive_needs_password(lc)
        if (
            cleanup_pending
            and isinstance(lc, BotIntake)
            and isinstance(lc.bot_intake, dict)
            and "marker" not in lc.bot_intake
            and (review_required or is_terminal)
            and self.status is not TransferStatus.COMPLETED
        ):
            phase = "bot_intake_cleanup"
        elif not cleanup_pending:
            if phase == "bot_intake_cleanup":
                phase = self.status.value
            if error == BOT_INTAKE_CLEANUP_PENDING:
                error = None
        is_byte_transfer = (
            self.status is TransferStatus.RUNNING
            and phase in _BYTE_PHASES
            and not isinstance(lc, DeletionIntent)
        )
        result: dict[str, Any] = {
            "retry_at": max(deadlines, default=None),
            "id": self.id,
            "status": self.status.value,
            "phase": phase,
            "current": self.current,
            "total": self.total,
            "error": error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "progress_updated_at": self.progress_updated_at,
            "elapsed_seconds": elapsed,
            "speed_bytes_per_second": speed,
            "eta_seconds": eta,
        }
        result.update(
            self._structural_stage(
                lc=lc,
                phase=phase,
                cleanup_pending=cleanup_pending,
                review_required=review_required,
                download_mode=download_mode,
                is_byte_transfer=is_byte_transfer,
                needs_password=needs_password,
            )
        )
        if is_terminal and cleanup_pending:
            result["bot_intake_cleanup_pending"] = True
        recovery = lc.interrupted_upload_recovery
        workspace_kind = (
            lc.workspace_kind
            if isinstance(lc, WorkspaceJob)
            else ("remote" if isinstance(lc, UrlImport) else None)
        )
        if (
            self.status is TransferStatus.ERROR
            and recovery
            and (
                self.phase == "interrupted"
                or (recovery == "start_again" and workspace_kind in ARCHIVE_KINDS)
            )
        ):
            result["interrupted_upload_recovery"] = recovery
        if needs_password and isinstance(lc, WorkspaceJob):
            result["archive_password_required"] = True
            if lc.pdf_password_operation:
                result["pdf_password_operation"] = lc.pdf_password_operation
        if self.phase in {"checking_source", "source_retry_wait", "downloading"}:
            from tgdrive.transfers.remote import REMOTE_MAX_ATTEMPTS

            attempt = (
                lc.source_attempt
                if isinstance(lc, (UrlImport, WorkspaceJob))
                and lc.source_attempt is not None
                else 1
            )
            result["source_attempt"] = attempt
            result["source_max_attempts"] = REMOTE_MAX_ATTEMPTS
            if isinstance(lc, WorkspaceJob) and lc.source_stalled:
                result["source_stalled"] = True
        if download_mode in {"full", "warm", "queued", "waiting_storage"}:
            result["download_mode"] = download_mode
        plan = lc.multipart_plan
        parts = plan.get("parts") if isinstance(plan, dict) else None
        if isinstance(parts, list) and len(parts) > 1:
            result["telegram_parts"] = {
                "total": len(parts),
                "stored": sum(bool(part.get("confirmed")) for part in parts),
            }
        folder_upload = lc.folder_upload if isinstance(lc, DeviceUpload) else None
        folder_fields = ("id", "name", "root_path", "created_at")
        if isinstance(folder_upload, dict) and all(
            key in folder_upload for key in folder_fields
        ):
            result["folder_upload"] = {
                key: copy.deepcopy(folder_upload[key]) for key in folder_fields
            }
        if isinstance(lc, WorkspaceJob) and lc.source_kind == "torrent":
            result["name"] = lc.name or "Torrent import"
            manifest = lc.torrent_manifest
            if isinstance(manifest, dict):
                selection = lc.torrent_selection
                result["torrent_files"] = {
                    "total": len(selection or manifest["files"]),
                    "completed": len(lc.torrent_completed or ()),
                }
                if self.phase == "torrent_select":
                    result["torrent_choice"] = [
                        {"path": file["path"], "size": file["size"]}
                        for file in manifest["files"]
                    ]
        return result


class TransferNotFound(KeyError):
    pass


class TransferRegistry:
    """Own transfer records and ensure spawned tasks are observed and drained."""

    def __init__(
        self,
        *,
        ttl_seconds: int = 3600,
        max_entries: int = 1000,
        cancel_grace_seconds: float = _DEFAULT_CANCEL_GRACE_SECONDS,
        database_path: Path | None = None,
        mongo=None,
        mongo_backend=None,
        demo_mode: bool = False,
        owner_logs: OwnerLogs | None = None,
    ) -> None:
        if cancel_grace_seconds < 0:
            raise ValueError("cancel_grace_seconds cannot be negative")
        self._ttl = ttl_seconds
        self._max_entries = max_entries
        self._cancel_grace = cancel_grace_seconds
        self.demo_mode = demo_mode
        self.owner_logs = owner_logs
        self._records: dict[str, TransferRecord] = {}
        self._interrupted_on_open: set[str] = set()
        self._uploads_on_open: set[str] = set()
        self._workspace_jobs_on_open: set[str] = set()
        self._bot_imports_on_open: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self._finalizers: set[asyncio.Task[None]] = set()
        self._journal_lock = asyncio.Lock()
        self._shutting_down = False
        self._mongo = mongo
        self._mongo_backend = mongo_backend
        self._durable: dict[str, dict[str, Any]] = {}
        self._durable_context: dict[str, dict[str, Any]] = {}
        self._last_progress_commit: dict[str, float] = {}
        self._logged: dict[str, tuple[TransferStatus, str, bool, float, bool]] = {}
        from tgdrive.transfers.recovery import TransferRecovery

        self._recovery = TransferRecovery(self)
        self._history_store = TransferHistoryStore(
            mongo=mongo,
            mongo_backend=mongo_backend,
            max_entries=max_entries,
            write=self._write,
        )
        if database_path is not None:
            raise ValueError(
                "Transfer persistence requires MongoDB, not a local database path"
            )
        if mongo is not None:
            for row in mongo.find({"archived": {"$ne": True}}):
                self._load_record(row["_id"], row["data"])
            if mongo_backend is not None:
                mongo.create_index([("archived", 1), ("created_at", -1), ("_id", -1)])
                mongo.create_index(
                    [("archived", 1), ("status", 1), ("created_at", -1), ("_id", -1)]
                )

    # Compatibility pass-throughs kept for external tests outside tgdrive/transfers/
    # (tests/storage/test_mongodb.py, tests/support/mixed_workload_probe.py).
    @property
    def _history_index(self) -> TaskHistoryIndex | None:
        return self._history_store._index

    @property
    def _history_builder(self) -> asyncio.Task[None] | None:
        return self._history_store._builder

    def _load_record(self, identity, item):
        if not isinstance(item, dict) or item.get("id") != identity:
            raise ValueError("job identity does not match its row")
        for field_name in ("current", "total"):
            if type(item.get(field_name)) is not int or item[field_name] < 0:
                raise ValueError("invalid byte count")
        for field_name in ("created_at", "updated_at"):
            if type(item.get(field_name)) not in (
                int,
                float,
            ) or not math.isfinite(item[field_name]):
                raise ValueError("invalid job timestamp")
        for field_name in (
            "started_at",
            "finished_at",
            "progress_updated_at",
        ):
            timestamp = item.get(field_name)
            if timestamp is not None and (
                (type(timestamp) is not int and type(timestamp) is not float)
                or not math.isfinite(timestamp)
            ):
                raise ValueError("invalid optional job timestamp")
        if not isinstance(item.get("phase"), str):
            raise ValueError("invalid job phase")
        lifecycle = lifecycle_from_persisted(item)
        item_copy = {
            key: value
            for key, value in item.items()
            if key not in ("context", "lifecycle")
        }
        item_copy["status"] = TransferStatus(item_copy["status"])
        item_copy.setdefault("started_at", None)
        item_copy.setdefault(
            "finished_at",
            item_copy["updated_at"] if item_copy["status"] in _TERMINAL else None,
        )
        item_copy.setdefault("progress_updated_at", None)
        record = TransferRecord(
            **item_copy, context=lifecycle_to_context_dict(lifecycle)
        )
        record._seed_lifecycle(lifecycle)
        if lifecycle.cancel_requested:
            record.cancel_event.set()
        elif (
            not record.terminal
            and not record.ordinary_upload
            and not record.bot_import
            and record.workspace_job_kind is None
            and not isinstance(lifecycle, DeletionIntent)
            and (
                record.status is TransferStatus.RUNNING
                or record.phase == "interrupted"
                or (
                    record.status is TransferStatus.QUEUED
                    and record.started_at is not None
                    and record.phase != "torrent_select"
                )
            )
        ):
            self._interrupted_on_open.add(record.id)
        if record.ordinary_upload and (
            not record.terminal
            or record.requires_new_upload
            or (
                record.status is TransferStatus.ERROR
                and (record.phase == "interrupted" or lifecycle.restart_retryable)
            )
        ):
            self._uploads_on_open.add(record.id)
        workspace_kind = record.workspace_job_kind
        if workspace_kind and (
            not record.terminal
            or record.workspace_cleanup_pending
            or (
                record.status is TransferStatus.ERROR
                and not record.requires_new_upload
                and (
                    record.phase == "interrupted"
                    or (
                        workspace_kind in ARCHIVE_KINDS
                        and (
                            lifecycle.staging_directory
                            or lifecycle.staging_size
                            or lifecycle.local_path
                            or lifecycle.restart_retryable
                        )
                    )
                )
            )
        ):
            self._workspace_jobs_on_open.add(record.id)
        if record.bot_import and (
            record.bot_import_interrupted_on_restart
            or self._legacy_bot_cache_pending(record)
            or (
                record.status is not TransferStatus.COMPLETED
                and bot_cleanup_pending_for(lifecycle)
            )
        ):
            self._bot_imports_on_open.add(record.id)
        self._records[item_copy["id"]] = record
        durable_item = dict(item_copy)
        durable_item["lifecycle"] = lifecycle_to_dict(lifecycle)
        self._durable[item_copy["id"]] = copy.deepcopy(durable_item)
        self._durable_context[item_copy["id"]] = copy.deepcopy(record.context)
        self._logged[record.id] = self._log_snapshot(record)

    async def _write(self, operation, *args, **kwargs):
        if self._mongo_backend is not None:
            return await write_thread(
                self._mongo_backend.write, self._mongo, operation, *args, **kwargs
            )
        return await asyncio.to_thread(getattr(self._mongo, operation), *args, **kwargs)

    def uploads_interrupted_on_open(self) -> list[TransferRecord]:
        return self._recovery.uploads_interrupted_on_open()

    def upload_staging_reclaimed(self, identity: str) -> None:
        self._recovery.upload_staging_reclaimed(identity)

    @staticmethod
    def _mark_interrupted(
        record: TransferRecord,
        error: str,
        *,
        require_new_upload: bool = False,
    ) -> None:
        from tgdrive.transfers.recovery import TransferRecovery

        TransferRecovery.mark_interrupted(
            record, error, require_new_upload=require_new_upload
        )

    async def fail_interrupted_upload(
        self, identity: str, *, receipt_record: TransferRecord | None = None
    ) -> None:
        await self._recovery.fail_interrupted_upload(
            identity, receipt_record=receipt_record
        )

    async def fail_interrupted_workspace_jobs(self) -> None:
        await self._recovery.fail_interrupted_workspace_jobs()

    def interrupted_workspace_staging(self) -> list[TransferRecord]:
        return self._recovery.interrupted_workspace_staging()

    @staticmethod
    def _legacy_bot_cache_pending(record: TransferRecord) -> bool:
        from tgdrive.transfers.recovery import TransferRecovery

        return TransferRecovery.legacy_bot_cache_pending(record)

    async def fail_interrupted_bot_imports(self) -> None:
        await self._recovery.fail_interrupted_bot_imports()

    def interrupted_bot_staging(self) -> list[TransferRecord]:
        return self._recovery.interrupted_bot_staging()

    async def fail_interrupted_jobs(self) -> None:
        await self._recovery.fail_interrupted_jobs()

    @_journalled
    async def persist(self, record: TransferRecord) -> None:
        context = record.context
        async with self._journal_lock:
            if record.context is not context:
                raise DatabaseUnavailable(
                    "Transfer state changed after a failed commit"
                )
            await self._persist(record)

    @_journalled
    async def prune(self, *, now: float | None = None) -> None:
        async with self._journal_lock:
            await self._prune(now=now)

    @staticmethod
    def _journal_item(record: TransferRecord) -> dict[str, Any]:
        return {
            key: getattr(record, key)
            for key in (
                "id",
                "phase",
                "status",
                "current",
                "total",
                "error",
                "created_at",
                "updated_at",
                "started_at",
                "finished_at",
                "progress_updated_at",
            )
        } | {"lifecycle": lifecycle_to_dict(record.lifecycle)}

    async def _persist(
        self,
        record: TransferRecord,
        *,
        diagnostic: tuple[str, str] | None = None,
        saved: bool = False,
    ) -> None:
        """Commit one job. ``saved`` means a group insert already stored it."""
        # Lifecycle/context commits are immediate; byte counters are advisory.
        if record.status is TransferStatus.RUNNING and record.started_at is None:
            record.started_at = time.time()
        if record.terminal:
            if record.finished_at is None:
                record.finished_at = time.time()
            record._progress_samples.clear()
        else:
            record.finished_at = None
            record.context.pop("history_cleared", None)
        self._last_progress_commit[record.id] = time.monotonic()
        if self._mongo is None:
            record._accepted = True
            self._log_record(record, diagnostic)
            return
        item = self._journal_item(record)
        previous = self._durable.get(record.id)
        if previous is not None:
            previous_copy = copy.deepcopy(previous)
            previous_lc = lifecycle_from_persisted(previous_copy)
            previous_fields = {
                key: value
                for key, value in previous_copy.items()
                if key not in ("context", "lifecycle")
            }
            record._committed = TransferRecord(
                **previous_fields,
                context=lifecycle_to_context_dict(previous_lc),
                task=record.task,
                cancel_event=record.cancel_event,
            )
        try:
            document = {"_id": record.id, "data": item}
            if saved:
                pass
            elif previous is None:
                await self._history_store.save_new_live(document)
            else:
                await self._write(
                    "replace_one", {"_id": record.id}, document, upsert=True
                )
        except (
            PyMongoError,
            DatabaseUnavailable,
            ValueError,
            TypeError,
        ):
            if previous is not None:
                for key, value in previous.items():
                    if key in ("context", "lifecycle"):
                        continue
                    setattr(
                        record,
                        key,
                        TransferStatus(value) if key == "status" else value,
                    )
                record.context = lifecycle_to_context_dict(
                    lifecycle_from_persisted(previous)
                )
                if record.context.get("cancel_requested"):
                    record.cancel_event.set()
                else:
                    record.cancel_event.clear()
            raise DatabaseUnavailable(
                "Transfer state could not be saved to MongoDB"
            ) from None
        finally:
            record._committed = None
        self._durable[record.id] = copy.deepcopy(item)
        self._durable_context[record.id] = copy.deepcopy(record.context)
        record._accepted = True
        self._log_record(record, diagnostic)

    @staticmethod
    def _log_snapshot(
        record: TransferRecord,
    ) -> tuple[TransferStatus, str, bool, float, bool]:
        deadlines = [
            record.context.get(key)
            for key in (
                "retry_at",
                "channel_retry_at",
                "backup_retry_at",
                "lineage_retry_at",
            )
        ]
        plan = record.context.get("multipart_plan")
        if isinstance(plan, dict) and isinstance(plan.get("parts"), list):
            deadlines.extend(
                part.get("retry_at")
                for part in upload_effects(plan)
                if isinstance(part, dict)
            )
        retry_at = max(
            (
                value
                for value in deadlines
                if (type(value) is int or type(value) is float) and math.isfinite(value)
            ),
            default=0.0,
        )
        return (
            record.status,
            record.phase,
            record.started_at is not None,
            retry_at,
            record.requires_new_upload
            and record.phase == "interrupted"
            and (record.bot_import or record.workspace_job_kind is not None),
        )

    def _log_record(
        self, record: TransferRecord, diagnostic: tuple[str, str] | None
    ) -> None:
        """Log committed lifecycle changes, never byte callbacks or poll snapshots."""
        current = self._log_snapshot(record)
        previous = self._logged.get(record.id)
        self._logged[record.id] = current
        outcome = _LOG_OUTCOMES.get(record.status)
        newly_interrupted_workspace = (
            previous is not None and current[4] and not previous[4]
        )
        if (
            self.owner_logs is not None
            and outcome is not None
            and (
                previous is None
                or previous[0] != record.status
                or newly_interrupted_workspace
            )
            and not record.context.get("demo_read_only")
        ):
            scope = (
                "telegram"
                if record.context.get("bot_source")
                else record.context.get("source_kind") or record.context.get("kind")
            )
            if outcome == "Failed" and record.requires_new_upload:
                workspace_kind = record.workspace_job_kind
                if record.bot_import:
                    guidance = record.bot_restart_guidance
                    diagnostic = (
                        "BOT_IMPORT_INTERRUPTED_AFTER_SEND"
                        if guidance == BOT_CHECK_MY_FILES
                        else "IMPORT_INTERRUPTED",
                        guidance,
                    )
                elif workspace_kind is not None:
                    scope = workspace_kind
                    diagnostic = (
                        "ARCHIVE_INTERRUPTED"
                        if workspace_kind in ARCHIVE_KINDS
                        else "IMPORT_INTERRUPTED",
                        _WORKSPACE_RESTART_GUIDANCE[workspace_kind],
                    )
                else:
                    diagnostic = ("UPLOAD_INTERRUPTED", "Start a new upload.")
            elif outcome == "Failed" and diagnostic is None:
                diagnostic = ("TRANSFER_FAILED", "Check the transfer in Transfers.")
            self.owner_logs.record(
                area=TRANSFER_AREAS.get(scope, "Transfers")
                if isinstance(scope, str)
                else "Transfers",
                outcome=outcome,
                name=record.context.get("name"),
                diagnostic=diagnostic,
            )
        if previous is None:
            logger.debug("Transfer queued id=%s bytes=%s", record.id, record.total)
            return
        kind = record.context.get("kind")
        kind = (
            kind
            if kind in {"upload", "remote", "torrent", "delete", "receiving"}
            else "transfer"
        )
        now = time.time()
        if current[2] and not previous[2]:
            logger.info(
                "Transfer started id=%s kind=%s phase=%s bytes=%s queue_seconds=%.3f",
                record.id,
                kind,
                record.phase,
                record.total,
                max(0.0, (record.started_at or now) - record.created_at),
            )
        if record.status != previous[0] and record.status in {
            TransferStatus.COMPLETED,
            TransferStatus.CANCELLED,
        }:
            logger.info(
                "Transfer finished id=%s kind=%s status=%s bytes=%s/%s "
                "elapsed_seconds=%.3f",
                record.id,
                kind,
                record.status.value,
                record.current,
                record.total,
                max(0.0, (record.finished_at or now) - record.created_at),
            )
        if current[3] > max(now, previous[3]):
            if record.context.get("retry_attempt"):
                reason = "upload_retry"
            elif record.context.get("backup_retry_at") == current[3]:
                reason = "recovery_checkpoint"
            elif record.context.get("lineage_retry_at") == current[3]:
                reason = "catalog_verification"
            else:
                reason = "telegram_cooldown"
            logger.warning(
                "Transfer retry scheduled id=%s reason=%s retry_after_seconds=%s; "
                "retry is automatic",
                record.id,
                reason,
                math.ceil(current[3] - now),
            )
        if record.phase == "waiting_for_telegram" and previous[1] != record.phase:
            logger.warning(
                "Transfer waiting id=%s reason=no_telegram_client; "
                "check Connections; retry is automatic",
                record.id,
            )
        if current[:2] != previous[:2]:
            logger.debug(
                "Transfer state id=%s status=%s phase=%s bytes=%s/%s",
                record.id,
                record.status.value,
                record.phase,
                record.current,
                record.total,
            )

    def _retained(self, record: TransferRecord) -> bool:
        record = record.committed
        context = record.context
        if (
            bot_cleanup_pending_for(record.lifecycle)
            or record.workspace_cleanup_pending
            or context.get("interrupted_bot_cleanup_pending")
        ):
            return True
        lifecycle = record.lifecycle
        if isinstance(lifecycle, WorkspaceJob) and lifecycle.parent_id:
            parent = self._records.get(lifecycle.parent_id)
            if parent is not None:
                parent_committed = parent.committed
                parent_lc = parent_committed.lifecycle
                completed = (
                    (
                        parent_lc.torrent_completed
                        if lifecycle.workspace_kind == "torrent"
                        else parent_lc.archive_completed
                    )
                    if isinstance(parent_lc, WorkspaceJob)
                    else None
                )
                if (
                    not parent_committed.requires_new_upload
                    and lifecycle.file_index not in (completed or ())
                    and parent.status
                    not in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}
                ):
                    return True
        deadlines = [context.get("retry_at"), context.get("channel_retry_at")]
        plan = context.get("multipart_plan")
        if isinstance(plan, dict) and isinstance(plan.get("parts"), list):
            deadlines.extend(
                part.get("retry_at")
                for part in upload_effects(plan)
                if isinstance(part, dict)
            )
        if any(
            (type(deadline) is int or type(deadline) is float)
            and math.isfinite(deadline)
            and deadline > time.time()
            for deadline in deadlines
        ):
            return True
        if (
            not record.requires_new_upload
            and record.context.get("kind")
            in {
                "upload",
                "remote",
                "torrent",
                "archive",
                "extract",
                "pdf_password",
                "delete",
            }
            and record.status
            not in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}
        ):
            return True
        source = record.context.get("local_path")
        directory = record.context.get("staging_directory")
        return bool(
            (source and Path(source).exists())
            or (directory and Path(directory).exists())
        )

    @staticmethod
    def history_snapshot(
        record: TransferRecord, *, retained: bool = True
    ) -> dict[str, Any]:
        """Public summary without source URLs, credentials or payload context."""
        return TransferHistoryStore.snapshot(record, retained=retained)

    @staticmethod
    def history_archive(record: TransferRecord) -> dict[str, Any]:
        return TransferHistoryStore.archive_document(record)

    async def _remove(self, transfer_id: str) -> None:
        record = self._records[transfer_id]
        await self._history_store.remove_record(record)
        self._records.pop(transfer_id, None)
        self._durable.pop(transfer_id, None)
        self._durable_context.pop(transfer_id, None)
        self._last_progress_commit.pop(transfer_id, None)
        self._logged.pop(transfer_id, None)

    async def history(
        self,
        *,
        status: str = "all",
        before: HistoryCursor | None = None,
        limit: int = 50,
        query: str = "",
    ) -> CursorHistoryPage:
        return await self._history_store.history(
            self.list(), status=status, before=before, limit=limit, query=query
        )

    async def task_history(
        self,
        *,
        status: str = "all",
        page: int = 1,
        limit: int = 20,
        query: str = "",
        offset: int | None = None,
        exclude_folders: Iterable[str] = (),
    ) -> NumberedHistoryPage:
        return await self._history_store.task_history(
            self.list(),
            status=status,
            page=page,
            limit=limit,
            query=query,
            offset=offset,
            exclude_folders=exclude_folders,
        )

    @_journalled
    async def clear_history(self, *, exclude_folders=()) -> int:
        """Forget finished display history without discarding recovery contexts."""
        async with self._journal_lock:
            cleared = await self._history_store.clear(
                self.list(), self._durable, exclude_folders=exclude_folders
            )
            for identity, saved in self._durable.items():
                if (
                    saved.get("lifecycle", {}).get("history_cleared")
                    and (ctx := self._durable_context.get(identity)) is not None
                ):
                    ctx["history_cleared"] = True
            return cleared

    def close(self) -> None:
        if self._tasks or self._finalizers:
            raise RuntimeError("Drain transfer tasks before closing the journal")

    @_journalled
    async def review_bot_intake(self, transfer_id: str) -> TransferRecord:
        async with self._journal_lock:
            record = self.get(transfer_id)
            if not record.bot_intake_copy_uncertain:
                raise ValueError(
                    "This transfer has no uncertain intake copy to review."
                )
            plan = record.context["bot_intake"]
            if plan.get("reviewed_at"):
                return record
            if not record.bot_intake_review_required:
                raise ValueError(
                    "Wait for the bot import to finish before confirming review."
                )
            if not record.terminal and "marker" not in plan:
                # Legacy dispatches could leave a job waiting for owner review.
                record.status = TransferStatus.ERROR
            if (
                record.terminal
                and record.status is not TransferStatus.COMPLETED
                and not record.requires_new_upload
            ):
                record.phase = "bot_intake_reviewed"
            record.updated_at = time.time()
            plan["reviewed_at"] = record.updated_at
            await self._persist(record)
            return record

    def list(self) -> list[TransferRecord]:
        return sorted(
            (record for record in self._records.values() if record._accepted),
            key=lambda item: item.created_at,
            reverse=True,
        )

    def staging_records(self) -> list[TransferRecord]:
        """Include unacknowledged reservations when admitting another upload."""
        return list(self._records.values())

    @_journalled
    async def retry(
        self, transfer_id: str, *, demo_read_only: bool | None = None
    ) -> TransferRecord:
        async with self._journal_lock:
            record = self.get(transfer_id)
            lc = record.lifecycle
            if record.bot_intake_copy_uncertain and not (
                isinstance(lc, BotIntake)
                and isinstance(lc.bot_intake, dict)
                and "marker" in lc.bot_intake
            ):
                raise ValueError("An uncertain intake copy cannot be retried.")
            if lc.interrupted_upload_recovery == "start_again":
                raise ValueError(record.error or UPLOAD_RESTART_ERROR)
            deletion = isinstance(lc, DeletionIntent)
            if record.status not in {
                TransferStatus.ERROR,
                TransferStatus.QUEUED,
            } and not (deletion and record.status is TransferStatus.CANCELLED):
                raise ValueError("Only failed or interrupted transfers can be retried")
            record.status = TransferStatus.QUEUED
            record.error = None
            record.context.pop("restart_retryable", None)
            if deletion:
                record.context.pop("cancel_requested", None)
            if demo_read_only is not None:
                record.context["demo_read_only"] = demo_read_only
            record._progress_samples.clear()
            record.cancel_event.clear()
            await self._persist(record)
            logger.info("Transfer retry requested id=%s", record.id)
            return record

    @_journalled
    async def create(
        self,
        phase: str,
        *,
        total: int = 0,
        transfer_id: str | None = None,
        context: dict[str, Any] | None = None,
        restoring_deletion: bool = False,
    ) -> TransferRecord:
        async with self._journal_lock:
            await self._prune()
            if transfer_id is not None and transfer_id in self._records:
                return self._records[transfer_id]
            if self._shutting_down:
                raise RuntimeError("Transfer registry is shutting down")
            if not restoring_deletion:
                await self._make_room(1)
            transfer_id = transfer_id or secrets.token_urlsafe(18)
            if transfer_id in self._records:
                return self._records[transfer_id]
            record = self._new_record(transfer_id, phase, total, context)
            await self._insert(record)
            return record

    @_journalled
    async def create_group(
        self, phase: str, jobs: list[tuple[str, int, dict[str, Any]]]
    ) -> None:
        """Create a workspace's next child jobs in one database transaction.

        Each job is ``(id, total, context)``. Known IDs are kept as they are. Jobs
        at the end of the list are left out while the registry has no room.
        """
        async with self._journal_lock:
            await self._prune()
            if self._shutting_down:
                raise RuntimeError("Transfer registry is shutting down")
            jobs = [job for job in jobs if job[0] not in self._records]
            if not jobs:
                return
            room = await self._make_room(len(jobs))
            records = [
                self._new_record(identity, phase, total, context)
                for identity, total, context in jobs[:room]
            ]
            for record in records:
                record._accepted = False
                self._records[record.id] = record
            try:
                if self._mongo is not None:
                    await self._history_store.save_new_group(
                        [
                            {"_id": record.id, "data": self._journal_item(record)}
                            for record in records
                        ]
                    )
                for record in records:
                    await self._persist(record, saved=True)
            except BaseException as error:
                for record in records:
                    self._records.pop(record.id, None)
                if isinstance(error, PyMongoError):
                    raise DatabaseUnavailable(
                        "Transfer state could not be saved to MongoDB"
                    ) from None
                raise

    async def _make_room(self, wanted: int) -> int:
        """Archive the oldest finished jobs and return how many new ones fit."""
        missing = len(self._records) - self._max_entries + wanted
        if missing <= 0:
            return wanted
        finished = sorted(
            (
                record
                for record in self._records.values()
                if record.terminal
                and not self._retained(record)
                and (record.task is None or record.task.done())
            ),
            key=lambda record: record.updated_at,
        )
        room = wanted - max(0, missing - len(finished))
        if room < 1:
            raise RuntimeError("too many active transfers")
        for record in finished[:missing]:
            await self._remove(record.id)
        return room

    def _new_record(
        self, identity: str, phase: str, total: int, context: dict[str, Any] | None
    ) -> TransferRecord:
        record = TransferRecord(
            id=identity,
            phase=phase,
            total=max(0, total),
            context=copy.deepcopy(context) if context is not None else {},
        )
        from tgdrive.storage.demo_files import restricted_writes

        if self.demo_mode and restricted_writes.get():
            record.context["demo_read_only"] = True
        return record

    async def _insert(self, record: TransferRecord) -> None:
        record._accepted = False
        self._records[record.id] = record
        try:
            await self._persist(record)
        except BaseException:
            self._records.pop(record.id, None)
            raise

    def get(self, transfer_id: str) -> TransferRecord:
        try:
            record = self._records[transfer_id]
        except KeyError as exc:
            raise TransferNotFound(transfer_id) from exc
        if not record._accepted:
            raise TransferNotFound(transfer_id)
        return record

    @_journalled
    async def update(
        self,
        transfer_id: str,
        *,
        status: TransferStatus | None = None,
        phase: str | None = None,
        current: int | None = None,
        total: int | None = None,
        error=_ERROR_UNSET,
        checkpoint_progress: bool = True,
        diagnostic: tuple[str, str] | None = None,
    ) -> TransferRecord:
        async with self._journal_lock:
            record = self.get(transfer_id)
            # Terminal snapshots are immutable.  In particular, a late progress
            # callback from a transport that is winding down after cancellation
            # must not change the phase/bytes the API has already reported.
            if record.terminal:
                return record
            previous_phase = record.phase
            previous_status = record.status
            previous_current = record.current
            previous_total = record.total
            previous_error = record.error
            if status is not None:
                record.status = status
            if phase is not None:
                record.phase = phase
            if current is not None:
                record.current = max(0, current)
            if total is not None:
                record.total = max(0, total)
            if error is not _ERROR_UNSET:
                if error is not None and not isinstance(error, str):
                    raise TypeError("Transfer errors must be strings or None")
                record.error = error[:500] if error is not None else None
            now = time.time()
            monotonic = time.monotonic()
            record.updated_at = now
            transition = (
                record.phase != previous_phase or record.status != previous_status
            )
            if (
                transition
                or record.current < previous_current
                or record.total != previous_total
                or record.phase not in _BYTE_PHASES
                or record.status is not TransferStatus.RUNNING
            ):
                record._progress_samples.clear()
            if (
                record.phase in _BYTE_PHASES
                and record.status is TransferStatus.RUNNING
                and current is not None
            ):
                record.progress_updated_at = now
                record._progress_samples.append((monotonic, record.current))
                while (
                    len(record._progress_samples) > 2
                    and record._progress_samples[1][0] < monotonic - 5
                ):
                    record._progress_samples.popleft()
            # Never throttle phase/status/error or recovery-context changes. Staging
            # write counts are advisory, like current; they are not resumable receipt
            # offsets or Telegram send identities. URL retrieval restarts from zero.
            durable_ctx = self._durable_context.get(record.id)
            if durable_ctx is not None:
                context_changed = {
                    key: value
                    for key, value in durable_ctx.items()
                    if key != "staging_written"
                } != {
                    key: value
                    for key, value in record.context.items()
                    if key != "staging_written"
                }
            else:
                context_changed = False
            if (
                transition
                or record.error != previous_error
                or context_changed
                or (
                    checkpoint_progress
                    and self._mongo is None
                    and monotonic - self._last_progress_commit.get(record.id, 0)
                    >= _PROGRESS_JOURNAL_SECONDS
                )
            ):
                await self._persist(record, diagnostic=diagnostic)
            return record

    @_journalled
    async def acknowledge_deletion(self, transfer_id: str) -> TransferRecord:
        # The catalog may have committed after the last transfer update failed.
        async with self._journal_lock:
            record = self.get(transfer_id)
            if not isinstance(record.lifecycle, DeletionIntent):
                raise ValueError(
                    "Only permanent deletions have a catalog acknowledgement"
                )
            if record.status is not TransferStatus.COMPLETED:
                record.status = TransferStatus.COMPLETED
                record.phase = "completed"
                record.current = record.total
                record.error = None
                record.updated_at = record.finished_at = time.time()
                record.context.pop("restart_retryable", None)
                record.context.pop("cancel_requested", None)
                record.context.pop("deletion_cleanup_started", None)
                record.cancel_event.clear()
                await self._persist(record)
            return record

    @_journalled
    async def cancel(self, transfer_id: str) -> TransferRecord:
        async with self._journal_lock:
            record = self.get(transfer_id)
            if record.phase == "bot_intake_reviewed" or record.requires_new_upload:
                return record
            if isinstance(record.lifecycle, DeletionIntent) and record.status not in {
                TransferStatus.COMPLETED,
                TransferStatus.CANCELLED,
            }:
                raise ValueError(
                    "Permanent deletion cannot be cancelled after it starts"
                )
            if not record.terminal or (
                record.status == TransferStatus.ERROR and self._retained(record)
            ):
                candidate = replace(
                    record,
                    context=dict(record.context, cancel_requested=True),
                    cancel_event=asyncio.Event(),
                    _progress_samples=record._progress_samples.copy(),
                )
                running = record.task is not None and not record.task.done()
                ambiguous = bool(record.context.get("send_started"))
                if ambiguous:
                    candidate.status = (
                        TransferStatus.CANCELLING if running else TransferStatus.QUEUED
                    )
                    candidate.phase = "cleanup_pending"
                    candidate.error = (
                        "Cancellation requested; Telegram cleanup is pending"
                    )
                else:
                    candidate.status = (
                        TransferStatus.CANCELLING
                        if running
                        else TransferStatus.CANCELLED
                    )
                    candidate.phase = "cancelling"
                    candidate.error = "Transfer cancelled"
                candidate.updated_at = time.time()
                await self._persist(candidate)
                for key in ("status", "phase", "error", "updated_at", "finished_at"):
                    setattr(record, key, getattr(candidate, key))
                record.context["cancel_requested"] = True
                record.cancel_event.set()
                if record.terminal:
                    record._progress_samples.clear()
                if running:
                    record.cancel_handle = asyncio.get_running_loop().call_later(
                        self._cancel_grace, self._force_cancel, record
                    )
            return record

    def spawn(
        self,
        transfer_id: str,
        work: Callable[[TransferRecord], Awaitable[None]],
    ) -> asyncio.Task[None]:
        record = self.get(transfer_id)
        if record.task is not None and not record.task.done():
            return record.task
        if record.terminal:
            raise ValueError("Terminal transfers cannot be started again without retry")

        started = False

        async def runner() -> None:
            nonlocal started
            started = True
            retries = 0

            def clear_upload_retry() -> None:
                record.context.pop("retry_at", None)
                record.context.pop("retry_attempt", None)

            async def settle_interruption() -> None:
                clear_upload_retry()
                if (
                    self._mongo is not None
                    and self._shutting_down
                    and not record.cancel_event.is_set()
                ):
                    if not record.terminal and (
                        record.started_at is not None or record.phase != "queued"
                    ):
                        record.status = TransferStatus.QUEUED
                        record.phase = "interrupted"
                        await self.persist(record)
                elif record.context.get("send_started"):
                    record.status = TransferStatus.QUEUED
                    record.phase = (
                        "cleanup_pending"
                        if record.cancel_event.is_set()
                        else "interrupted"
                    )
                    await self.persist(record)
                elif not record.terminal:
                    await self.update(
                        record.id,
                        status=TransferStatus.CANCELLED,
                        error="Transfer cancelled",
                    )

            async def wait_for_upload_retry(retryable: bool) -> bool:
                nonlocal retries
                if not (
                    retryable
                    and record.staged_upload
                    and not record.terminal
                    and retries < len(UPLOAD_RETRY_DELAYS)
                    and not record.cancel_event.is_set()
                    and not record.context.get("cancel_requested")
                ):
                    return False
                delay = max(0.0, UPLOAD_RETRY_DELAYS[retries])
                retries += 1
                record.context["retry_at"] = time.time() + delay
                record.context["retry_attempt"] = retries
                try:
                    await self.update(
                        record.id,
                        status=TransferStatus.QUEUED,
                        phase="retry_wait",
                        error=None,
                    )
                    if delay > 0:
                        with suppress(TimeoutError):
                            await asyncio.wait_for(record.cancel_event.wait(), delay)
                    if record.cancel_event.is_set():
                        clear_upload_retry()
                        return True
                    clear_upload_retry()
                    await self.update(
                        record.id,
                        status=TransferStatus.RUNNING,
                        phase="queued",
                        error=None,
                    )
                except asyncio.CancelledError:
                    await settle_interruption()
                    raise
                return True

            try:
                from tgdrive.storage.demo_files import write_policy

                while True:
                    try:
                        with write_policy(
                            self.demo_mode
                            and record.context.get("demo_read_only") is True
                        ):
                            await work(record)
                        return
                    except asyncio.CancelledError:
                        await settle_interruption()
                        raise
                    except Exception as exc:
                        retryable = _retry_after_restart(exc)
                        if retryable and await wait_for_upload_retry(retryable):
                            if record.cancel_event.is_set():
                                return
                            continue
                        code, action = _failure_diagnostic(exc)
                        logger.error(
                            "Transfer failed id=%s phase=%s error_type=%s retryable=%s "
                            "code=%s; %s",
                            record.id,
                            record.phase,
                            type(exc).__name__,
                            retryable,
                            code,
                            action,
                        )
                        logger.debug(
                            "Transfer failure detail id=%s",
                            record.id,
                            exc_info=True,
                        )
                        if record.cancel_event.is_set() and record.context.get(
                            "send_started"
                        ):
                            record.status = TransferStatus.QUEUED
                            record.phase = "cleanup_pending"
                            record.error = str(exc)[:500] or type(exc).__name__
                            await self.persist(record)
                        else:
                            if retryable:
                                workspace_kind = record.workspace_job_kind
                                if workspace_kind is None or (
                                    workspace_kind in ARCHIVE_KINDS
                                    and record.context.get("send_started") is True
                                ):
                                    record.context["restart_retryable"] = True
                                recovery = (
                                    "Restore the connection and retry this transfer."
                                    if record.ordinary_upload or workspace_kind
                                    else (
                                        "Retry this transfer, or restart TGDrive "
                                        "after restoring the connection."
                                    )
                                )
                                error = "The connection was interrupted. " + recovery
                            else:
                                record.context.pop("restart_retryable", None)
                                error = str(exc) or type(exc).__name__
                            await self.update(
                                record.id,
                                status=TransferStatus.ERROR,
                                error=error,
                                diagnostic=(code, action),
                            )
                        return
            finally:
                await self._settle_cancelled(record)

        task = asyncio.create_task(runner(), name=f"transfer:{transfer_id}")
        record.task = task
        self._tasks.add(task)
        task.add_done_callback(
            lambda done: self._task_done(record, done, started=started)
        )
        return task

    def _force_cancel(self, record: TransferRecord) -> None:
        task = record.task
        if task is not None and not task.done() and record.cancel_event.is_set():
            logger.warning(
                "Transfer %s did not stop cooperatively; forcing task cancellation",
                record.id,
            )
            task.cancel()

    def _task_done(
        self,
        record: TransferRecord,
        task: asyncio.Task[None],
        *,
        started: bool,
    ) -> None:
        self._tasks.discard(task)
        if record.cancel_handle is not None:
            record.cancel_handle.cancel()
            record.cancel_handle = None
        if not started and record.cancel_event.is_set() and not record.terminal:
            finalizer = asyncio.create_task(self._settle_cancelled(record))
            self._finalizers.add(finalizer)
            finalizer.add_done_callback(self._finalizer_done)
        if not task.cancelled():
            error = task.exception()
            if error is not None:
                logger.error(
                    "Transfer task %s failed during supervision",
                    record.id,
                    exc_info=(type(error), error, error.__traceback__),
                )

    @_journalled
    async def _settle_cancelled(self, record: TransferRecord) -> None:
        async with self._journal_lock:
            if record.cancel_event.is_set() and not record.terminal:
                if record.context.get("send_started"):
                    record.status = TransferStatus.QUEUED
                    record.phase = "cleanup_pending"
                else:
                    record.status = TransferStatus.CANCELLED
                    record.phase = "cancelled"
                await self._persist(record)

    def track_finalizer(
        self,
        task: asyncio.Task[Any],
        *,
        on_done: Callable[[asyncio.Task[Any]], None] | None = None,
    ) -> None:
        self._finalizers.add(task)

        def finished(done: asyncio.Task[Any]) -> None:
            if on_done is not None:
                on_done(done)
            self._finalizer_done(done)

        task.add_done_callback(finished)

    def _finalizer_done(self, task: asyncio.Task[None]) -> None:
        self._finalizers.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error(
                "Transfer cancellation journal failed",
                exc_info=(type(error), error, error.__traceback__),
            )

    async def _prune(self, *, now: float | None = None) -> None:
        current = time.time() if now is None else now
        expired = [
            transfer_id
            for transfer_id, record in self._records.items()
            if record.terminal
            and not self._retained(record)
            and (record.task is None or record.task.done())
            and record.updated_at <= current - self._ttl
        ]
        for transfer_id in expired:
            await self._remove(transfer_id)

    async def shutdown(self) -> None:
        self._shutting_down = True
        await self._history_store.shutdown()
        if self._mongo is None:
            for record in list(self._records.values()):
                if not record.terminal:
                    await self.cancel(record.id)
        pending = set(self._tasks)
        for _ in range(2):
            for task in pending:
                task.cancel()
            if not pending:
                break
            _, pending = await asyncio.wait(pending, timeout=_SHUTDOWN_DRAIN_SECONDS)
        if pending:
            logger.error("Shutdown left %s stalled transfer task(s)", len(pending))
        while self._finalizers:
            await asyncio.gather(*tuple(self._finalizers), return_exceptions=True)

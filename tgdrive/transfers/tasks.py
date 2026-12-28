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
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Any

from aiohttp import ClientConnectionError, ClientPayloadError
from pymongo import IndexModel
from pymongo.errors import ConnectionFailure, PyMongoError
from telethon.errors import RpcCallFailError, ServerError, TimedOutError

from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.core.workers import write_thread
from tgdrive.observability.log_descriptions import BOT_CHECK_MY_FILES
from tgdrive.observability.owner_logs import TRANSFER_AREAS, Outcome, OwnerLogs
from tgdrive.observability.transfer_events import transfer_facts
from tgdrive.storage.catalog_common import RECORD_RETENTION
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.transfers.history_store import TransferHistoryStore
from tgdrive.transfers.lifecycle import (
    ARCHIVE_KINDS,
    BotIntake,
    CopyJob,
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
    can_be_replaced,
    folder_identity,
)
from tgdrive.transfers.task_history_index import TaskHistoryIndex

logger = logging.getLogger(__name__)
_DEFAULT_CANCEL_GRACE_SECONDS = 10.0
_SHUTDOWN_DRAIN_SECONDS = 5.0
_PROGRESS_STALE_SECONDS = 15.0
UPLOAD_RETRY_DELAYS = (5.0, 15.0, 45.0)
# Finished jobs move to history in groups, one transaction each.
_PRUNE_BATCH = 100
_PRUNE_INTERVAL_SECONDS = 60.0
# A result that MongoDB could not save, or a Telegram cleanup that failed, is
# tried again after this many seconds; later attempts wait longer, up to the cap.
_SETTLE_RETRY_SECONDS = 5.0
_SETTLE_RETRY_LIMIT_SECONDS = 300.0
_CLEANUP_TRIES = 10
_REMOVED_REMEMBERED = 5000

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
BOT_RESTART_GUIDANCE = "Send the file again in Telegram."
_BOT_REVIEW_FIRST = "Choose Review temporary copy first."
BOT_INTAKE_CLEANUP_PENDING = "Temporary plaintext cleanup is pending; review Transfers."


_SAVED_FIELDS = (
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
_LONG_LISTS = ("archive_plan", "torrent_manifest")


def _copy_changed(
    context: dict[str, Any], saved: dict[str, Any] | None
) -> dict[str, Any]:
    """Copy job data for a save, reusing values that match the saved copy."""
    unchanged = {
        key: value
        for key, value in (saved or {}).items()
        if key in context and context[key] == value
    }
    return {
        key: unchanged[key] if key in unchanged else copy.deepcopy(value)
        for key, value in context.items()
    }


def _row_changes(previous: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    old, new = previous["lifecycle"], item["lifecycle"]
    changed = {
        f"data.{key}": item[key]
        for key in _SAVED_FIELDS
        if key not in previous or previous[key] != item[key]
    } | {
        f"data.lifecycle.{key}": value
        for key, value in new.items()
        if key not in old or old[key] != value
    }
    # MongoDB refuses an empty change.
    update: dict[str, Any] = {"$set": changed or {"data.id": item["id"]}}
    if removed := {f"data.lifecycle.{key}": "" for key in old if key not in new}:
        update["$unset"] = removed
    return update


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


@dataclass(frozen=True, slots=True)
class JobChanges:
    records: list[TransferRecord]
    removed: tuple[str, ...]
    cursor: str
    # False when jobs were left out because they did not change.
    complete: bool


class TransferCapacityError(RuntimeError):
    """The server already tracks as many unfinished transfers as it allows."""

    code = "TRANSFER_LIMIT_REACHED"
    retry_after = 15

    def __init__(self) -> None:
        super().__init__(
            "There are too many active transfers. "
            "Wait for some to finish or cancel them, then try again."
        )


def _database_error(error: BaseException) -> bool:
    """A lost or slow database connection; the same save can work a moment later."""
    return isinstance(error, (DatabaseUnavailable, ConnectionFailure)) or (
        isinstance(error, PyMongoError) and error.timeout
    )


def _retry_after_restart(error: Exception) -> bool:
    """Only known temporary failures may restart without owner input."""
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
    if _database_error(error):
        return True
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
    from tgdrive.core.errors import NotFoundError, TrashedItemError
    from tgdrive.recovery.backup import BackupError, RecoveryConflict
    from tgdrive.telegram.client_pool import ClientPoolError
    from tgdrive.telegram.connection_errors import connection_problem
    from tgdrive.transfers.archives import ArchiveError
    from tgdrive.transfers.manager import TransferEmptyFile, TransferTooLarge
    from tgdrive.transfers.multipart_transfer import StagedFileChanged
    from tgdrive.transfers.remote import (
        RemoteHTTPError,
        RemoteIncompleteResponse,
        RemoteResolutionError,
        RemoteRetriesExhausted,
        RemoteTooLarge,
        UnsafeRemoteURL,
    )
    from tgdrive.transfers.staging import StorageUnavailable
    from tgdrive.transfers.torrent import (
        TorrentError,
        TorrentMetadataTimeout,
        TorrentStalled,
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
    if isinstance(error, StorageUnavailable):
        return "STAGING_FULL", "free unrelated disk space; preserve unfinished uploads"
    problem = connection_problem(error, "bot")
    if problem is not None and problem.code in {
        "TELEGRAM_CREDENTIALS_REVOKED",
        "TELEGRAM_CHANNEL_ACCESS",
        "TELEGRAM_ACCOUNT_REMOVED",
    }:
        return problem.code, "repair the account or channel in Connections and retry"
    if isinstance(error, ClientPoolError):
        return "TELEGRAM_NOT_CONNECTED", "check Connections and retry the transfer"
    if isinstance(error, TransferEmptyFile):
        return "EMPTY_FILE", "choose a file that has content"
    if isinstance(error, TransferTooLarge):
        return "FILE_TOO_LARGE", "check the configured upload limit"
    if isinstance(error, StagedFileChanged):
        return "FILE_CHANGED", "upload the file again"
    if isinstance(error, (NotFoundError, TrashedItemError)):
        return "DESTINATION_MISSING", "choose another folder and start again"
    if isinstance(error, (TorrentMetadataTimeout, TorrentStalled)):
        return "TORRENT_NO_PEERS", "check that the torrent has seeders and retry"
    if isinstance(error, TorrentError):
        return "TORRENT_FAILED", "inspect the transfer error in Transfers"
    if isinstance(error, ArchiveError):
        return "ARCHIVE_FAILED", "check the archive and its password"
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
    if isinstance(error, RemoteResolutionError):
        return "REMOTE_ADDRESS", "check the source URL"
    if isinstance(error, RemoteIncompleteResponse):
        return "REMOTE_INCOMPLETE", "retry the import or use another link"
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


class BotAccess:
    """What records cannot know about retrying, such as a removed sender.

    Records share this rather than their registry, which they must not keep alive.
    """

    def __init__(self) -> None:
        self.refusal: Callable[[TransferRecord], str | None] = lambda _record: None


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
    # The staged bytes are gone, so storage checks need not look for them.
    staging_released: bool = field(default=False, repr=False)
    # Staged before a restart, and not yet compared with the saved checksum.
    resumed: bool = field(default=False, repr=False)
    # The class of the last failure, for the owner's Logs. It is not saved.
    error_type: str | None = field(default=None, repr=False)
    _lifecycle: TransferLifecycle | None = field(default=None, init=False, repr=False)
    _lifecycle_snapshot: dict[str, Any] | None = field(
        default=None, init=False, repr=False
    )
    _accepted: bool = field(default=True, repr=False)
    # Serializes saves of this job. Other jobs never wait for it.
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)
    # Display fields changed since the last save, and the saved view to show while
    # the next save is in flight.
    _shown: dict[str, Any] = field(default_factory=dict, repr=False)
    _saving: dict[str, Any] | None = field(default=None, repr=False)
    _committed: TransferRecord | None = field(default=None, repr=False)
    _saved_state: tuple[Any, ...] | None = field(default=None, repr=False)
    # Saves asked for so far, and the newest one that a finished save included.
    _saves_requested: int = field(default=0, repr=False)
    _saves_done: int = field(default=0, repr=False)
    _changed_at: int = field(default=0, repr=False)
    # Tries to save a result or to finish a Telegram cleanup after the task ended.
    _settle_tries: int = field(default=0, repr=False)
    _bot_access: BotAccess | None = field(default=None, repr=False, compare=False)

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
        """This job without the changes that a save in flight has not confirmed."""
        if self._saving is None:
            return self
        if self._committed is None:
            fields = {k: v for k, v in self._saving.items() if k != "lifecycle"}
            fields.update(self._shown)
            view = TransferRecord(
                **fields,
                context=lifecycle_to_context_dict(
                    lifecycle_from_dict(self._saving["lifecycle"])
                ),
                task=self.task,
                cancel_event=self.cancel_event,
                _bot_access=self._bot_access,
            )
            view._progress_samples = self._progress_samples
            self._committed = view
        return self._committed

    def show(self, **changes: Any) -> None:
        """Publish display fields from memory; the next save includes them."""
        for key, value in changes.items():
            setattr(self, key, value)
        self._shown.update(changes)
        self._committed = None

    @property
    def ordinary_upload(self) -> bool:
        lc = self.lifecycle
        return (
            isinstance(lc, DeviceUpload)
            and lc.kind in {"receiving", "upload"}
            and lc.source_kind in {None, "upload"}
        )

    @property
    def accepted_upload(self) -> bool:
        """An unfinished device upload that has received and checked every byte."""
        lc = self.lifecycle
        return (
            self.ordinary_upload
            and lc.kind == "upload"
            and bool(lc.local_path and lc.size)
            and not (lc.cancel_requested or lc.history_cleared)
            and not self.requires_new_upload
            and self.status not in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}
        )

    @property
    def staged_upload(self) -> bool:
        """A transfer that can repeat with what this server and Telegram have."""
        if self.ordinary_upload:
            return True
        lc = self.lifecycle
        if isinstance(lc, CopyJob):
            return True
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
    def retry_refusal(self) -> str | None:
        """Why retrying this Bot Import cannot work, or None when it can.

        The bot chat, the website and the retry route all follow this answer.
        """
        lc = self.lifecycle
        if not isinstance(lc, BotIntake):
            return None
        if self.requires_new_upload:
            return self.bot_restart_guidance
        if self._bot_intake_copy_uncertain(lc):
            plan = lc.bot_intake
            reviewed = isinstance(plan, dict) and plan.get("reviewed_at")
            return BOT_RESTART_GUIDANCE if reviewed else _BOT_REVIEW_FIRST
        if lc.bot_resend or self.phase == "bot_intake_reviewed":
            return BOT_RESTART_GUIDANCE
        if lc.bot_encrypt is False and not lc.metadata_committed:
            if lc.bot_copy_deleted:
                return BOT_RESTART_GUIDANCE
            if lc.send_started and not lc.bot_copy_message_id:
                return BOT_CHECK_MY_FILES
        return self._bot_access.refusal(self) if self._bot_access else None

    @property
    def retryable(self) -> bool:
        lc = self.lifecycle
        if isinstance(lc, DeletionIntent) and self.status is TransferStatus.CANCELLED:
            return True
        return (
            self.status in {TransferStatus.ERROR, TransferStatus.QUEUED}
            and lc.interrupted_upload_recovery
            not in {"start_again", "original_required", "restore_staging"}
            and not (
                self.status is TransferStatus.QUEUED and self.phase == "torrent_select"
            )
            and self.retry_refusal is None
        )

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
        elif isinstance(lc, CopyJob):
            stage_kind = "copy"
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

        return {
            "stage_kind": stage_kind,
            "stage_state": stage_state,
            "stage_phase": phase,
            "wait_reason": wait_reason,
            "workspace_kind": workspace_kind,
            "is_waiting": stage_state in {"queued", "waiting", "cleanup_pending"},
            "is_byte_transfer": is_byte_transfer,
            "is_terminal": self.status in _TERMINAL,
            "is_retryable": self.retryable,
        }

    def as_dict(self) -> dict[str, Any]:
        if (committed := self.committed) is not self:
            return committed.as_dict()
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
        if (
            (isinstance(lc, DeletionIntent) and phase == "deleting")
            or isinstance(lc, CopyJob)
        ) and self.current:
            # Large folders are handled in batches, counted in items.
            result["percentage"] = min(100, 100 * self.current / max(1, self.total))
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
        if (
            self.status is TransferStatus.ERROR
            and not self.requires_new_upload
            and not review_required
            and (help_text := self.retry_refusal)
            and help_text not in (error or "")
        ):
            result["retry_help"] = help_text
        recovery = lc.interrupted_upload_recovery
        workspace_kind = (
            lc.workspace_kind
            if isinstance(lc, WorkspaceJob)
            else ("remote" if isinstance(lc, UrlImport) else None)
        )
        if self.phase == "replaced":
            result["replaced_by"] = lc.extra.get("replaced_by")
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
        if isinstance(lc, WorkspaceJob) and lc.archive_plan is not None:
            # Saved with the job and its history row, so it outlives a restart.
            result["archive_files"] = {
                "total": len(lc.archive_plan["files"]),
                "saved": len(lc.archive_completed or ()),
                "skipped": dict(lc.archive_plan.get("skipped") or {}),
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
        # The name of a folder by its ID, from memory only.
        self.folder_name: Callable[[str], str | None] | None = None
        self._records: dict[str, TransferRecord] = {}
        self.bot_access = BotAccess()
        self._interrupted_on_open: set[str] = set()
        self._uploads_on_open: set[str] = set()
        self._workspace_jobs_on_open: set[str] = set()
        self._bot_imports_on_open: set[str] = set()
        # Bot Imports that the last stop interrupted, for the chats to report.
        self.bot_imports_ended: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self._finalizers: set[asyncio.Task[None]] = set()
        # Retry saves and cleanups for jobs whose own task has already ended.
        self._settlers: set[asyncio.Task[None]] = set()
        # Lock order: journal, batch, then the lock of each job. The journal lock
        # covers adding jobs and work on every job; the batch lock keeps two groups
        # of job locks from being taken at the same time. Saving or updating one
        # job takes only that job's lock.
        self._journal_lock = asyncio.Lock()
        self._batch_lock = asyncio.Lock()
        self._prune_timer: asyncio.TimerHandle | None = None
        self._pruner: asyncio.Task[None] | None = None
        self._pruned_at = -math.inf
        self.resume_cleanup: Callable[[TransferRecord], Awaitable[None]] | None = None
        self._shutting_down = False
        self._mongo = mongo
        self._mongo_backend = mongo_backend
        # Saved rows and job data. Their values are never changed in place.
        self._durable: dict[str, dict[str, Any]] = {}
        self._durable_context: dict[str, dict[str, Any]] = {}
        self._untyped_rows: set[str] = set()
        # Lets a client ask only for what changed. A restart starts a new sequence.
        self._epoch = secrets.token_hex(4)
        self._revision = 0
        self._removed: deque[tuple[int, str]] = deque()
        self._removed_before = 0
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
            # Live rows have no "archived" field. Matching null uses the index;
            # "$ne" would read past every archived row.
            for row in mongo.find({"archived": None}):
                self._load_record(row["_id"], row["data"])
            if mongo_backend is not None:
                newest = [("created_at", -1), ("_id", -1)]
                mongo.create_indexes(
                    [
                        IndexModel([("archived", 1), *newest]),
                        IndexModel([("archived", 1), ("status", 1), *newest]),
                    ]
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
            and not isinstance(lifecycle, (DeletionIntent, CopyJob))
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
        record._bot_access = self.bot_access
        self._records[item_copy["id"]] = record
        durable_item = dict(item_copy)
        durable_item["lifecycle"] = lifecycle_to_dict(lifecycle)
        self._durable[item_copy["id"]] = copy.deepcopy(durable_item)
        self._durable_context[item_copy["id"]] = copy.deepcopy(record.context)
        if "lifecycle_type" not in (item.get("lifecycle") or {}):
            self._untyped_rows.add(record.id)
        record._saved_state = (record.status, record.phase, record.error)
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

    @asynccontextmanager
    async def _locked(self, record: TransferRecord) -> AsyncIterator[None]:
        """Hold one job; another job's save never delays this one."""
        async with record._lock:
            if self._records.get(record.id) is not record:
                raise TransferNotFound(record.id)
            yield

    @asynccontextmanager
    async def exclusive(self) -> AsyncIterator[None]:
        """Hold every job, for work that spans all of them."""
        async with (
            self._journal_lock,
            self._batch_lock,
            self._hold(self._records.values()),
        ):
            yield

    @asynccontextmanager
    async def _hold(self, records: Iterable[TransferRecord]) -> AsyncIterator[None]:
        held: list[TransferRecord] = []
        try:
            for record in list(records):
                await record._lock.acquire()
                held.append(record)
            yield
        finally:
            for record in held:
                record._lock.release()

    async def persist(self, record: TransferRecord) -> None:
        """Save a job. Callers waiting for the same job share one save."""
        record._saves_requested += 1
        await self._save_requested(record, record.context, record._saves_requested)

    @_journalled
    async def _save_requested(
        self, record: TransferRecord, context: dict[str, Any], ticket: int
    ) -> None:
        async with record._lock:
            if record.context is not context:
                raise DatabaseUnavailable(
                    "Transfer state changed after a failed commit"
                )
            if record._accepted and self._records.get(record.id) is not record:
                return  # Already in history; a late save must not bring it back.
            if record._saves_done < ticket:
                await self._persist(record)

    @staticmethod
    def _saved_row(
        record: TransferRecord, lifecycle: TransferLifecycle
    ) -> dict[str, Any]:
        return {key: getattr(record, key) for key in _SAVED_FIELDS} | {
            "lifecycle": lifecycle_to_dict(lifecycle, shared=True)
        }

    async def _persist(
        self,
        record: TransferRecord,
        *,
        diagnostic: tuple[str, str] | None = None,
        saved: bool = False,
    ) -> None:
        """Save the whole job. The caller holds its lock.

        ``saved`` means that a group insert already stored it.
        """
        if record.status is TransferStatus.RUNNING and record.started_at is None:
            record.started_at = time.time()
        if record.status in _TERMINAL:
            if record.finished_at is None:
                record.finished_at = time.time()
            record._progress_samples.clear()
        else:
            record.finished_at = None
            record.context.pop("history_cleared", None)
        requested = record._saves_requested
        state = (record.status, record.phase, record.error)
        if self._mongo is not None:
            # Copy before waiting: work on this job continues during the save.
            context = _copy_changed(
                record.context, self._durable_context.get(record.id)
            )
            lifecycle = lifecycle_from_dict(context, shared=True)
            item = self._saved_row(record, lifecycle)
            previous = self._durable.get(record.id)
            shown, record._shown = record._shown, {}
            if previous is not None:
                record._saving = previous | shown
            try:
                if not saved:
                    await self._save_row(record.id, previous, item)
            except (
                PyMongoError,
                DatabaseUnavailable,
                ValueError,
                TypeError,
            ):
                if previous is not None:
                    self._restore_saved(record, previous, shown)
                raise DatabaseUnavailable(
                    "Transfer state could not be saved to MongoDB"
                ) from None
            finally:
                record._saving = record._committed = None
            self._durable[record.id] = item
            self._durable_context[record.id] = context
            record._lifecycle, record._lifecycle_snapshot = lifecycle, context
        else:
            record._shown = {}
        record._saves_done = requested
        record._saved_state = state
        record._accepted = True
        self._touch(record)
        if state[0] in _TERMINAL:
            self._schedule_prune()
        self._log_record(record, diagnostic)

    async def _save_row(
        self, identity: str, previous: dict[str, Any] | None, item: dict[str, Any]
    ) -> None:
        document = {"_id": identity, "data": item}
        if previous is None:
            await self._history_store.save_new_live(document)
            return
        if identity not in self._untyped_rows and any(
            item["lifecycle"].get(key) for key in _LONG_LISTS
        ):
            # Extraction and torrent jobs save after every file. Send what
            # changed, not the list of all files again.
            result = await self._write(
                "update_one", {"_id": identity}, _row_changes(previous, item)
            )
            if result.matched_count:
                return
        await self._write("replace_one", {"_id": identity}, document, upsert=True)
        self._untyped_rows.discard(identity)

    @staticmethod
    def _restore_saved(
        record: TransferRecord, previous: dict[str, Any], shown: dict[str, Any]
    ) -> None:
        """Undo changes that MongoDB did not accept; keep published progress."""
        record._shown = shown | record._shown
        for key, value in (previous | record._shown).items():
            if key != "lifecycle":
                setattr(record, key, value)
        record.context = lifecycle_to_context_dict(
            lifecycle_from_dict(previous["lifecycle"])
        )
        if record.context.get("cancel_requested"):
            record.cancel_event.set()
        else:
            record.cancel_event.clear()

    def _touch(self, record: TransferRecord) -> None:
        self._revision += 1
        record._changed_at = self._revision

    def refresh_bot_retries(self) -> None:
        """Report failed Bot Imports again after what allows a retry changed."""
        for record in self._records.values():
            if record.status is TransferStatus.ERROR and record.bot_import:
                self._touch(record)

    def _note_removed(self, identity: str) -> None:
        self._revision += 1
        self._removed.append((self._revision, identity))
        if len(self._removed) > _REMOVED_REMEMBERED:
            self._removed_before, _ = self._removed.popleft()

    def changes(
        self,
        cursor: str = "",
        *,
        include: Callable[[TransferRecord], bool] = lambda _record: False,
    ) -> JobChanges:
        """Unfinished jobs, and finished ones that changed after ``cursor``.

        ``include`` adds finished jobs that did not change themselves. Without a
        cursor from this process that is recent enough, this is every job.
        """
        records = self.list()
        current = f"{self._epoch}-{self._revision}"
        epoch, _, number = cursor.partition("-")
        since = int(number) if number.isascii() and number.isdecimal() else -1
        if epoch != self._epoch or not self._removed_before <= since <= self._revision:
            return JobChanges(records, (), current, complete=True)
        return JobChanges(
            [
                record
                for record in records
                if not record.terminal or record._changed_at > since or include(record)
            ],
            tuple(identity for revision, identity in self._removed if revision > since),
            current,
            complete=False,
        )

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
        self, record: TransferRecord, diagnostic: tuple[str, str | None] | None
    ) -> None:
        """Log committed lifecycle changes, never byte callbacks or poll snapshots."""
        current = self._log_snapshot(record)
        previous = self._logged.get(record.id)
        self._logged[record.id] = current
        if record.phase == "replaced":
            return  # Its new upload reports the result.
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
            # The torrent or archive reports the files that it saved.
            and (outcome == "Failed" or record.workspace_parent_id is None)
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
            elif outcome == "Failed":
                # The owner reads the fixed text for the code.
                diagnostic = (diagnostic or ("TRANSFER_FAILED",))[0], None
            facts = transfer_facts(
                record,
                error_type=record.error_type if outcome == "Failed" else None,
                folder_name=self.folder_name,
            )
            self.owner_logs.record(
                area=TRANSFER_AREAS.get(scope, "Transfers")
                if isinstance(scope, str)
                else "Transfers",
                outcome=outcome,
                name=record.context.get("name"),
                diagnostic=diagnostic,
                details=facts.details,
                group=facts.group,
            )
        if previous is None:
            logger.debug("Transfer queued id=%s bytes=%s", record.id, record.total)
            return
        kind = record.context.get("kind")
        kind = (
            kind
            if kind in {"upload", "remote", "torrent", "delete", "receiving", "copy"}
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

    def leftover_parts(self, record: TransferRecord) -> list[dict[str, Any]]:
        """Telegram messages of an upload that ended for good, which nothing lists.

        Only parts whose sender and document are known are returned. The answer is
        empty once the catalog could have forgotten that it saved the file: its
        operation record lives at least this long.
        """
        context = record.context
        if (
            not record.requires_new_upload
            or context.get("metadata_committed")
            or context.get("catalog_started")
            or context.get("leftover_parts_kept")
            or time.time() >= record.created_at + RECORD_RETENTION.total_seconds()
        ):
            return []
        parent = self._records.get(record.workspace_parent_id or "")
        if (
            parent is not None
            and not parent.requires_new_upload
            and parent.status
            not in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}
        ):
            return []  # A retry of the parent can still use this child.
        return [
            part
            for part in upload_effects(context.get("multipart_plan"))
            if part.get("message_id")
            and part.get("document_id")
            and part.get("sender")
            and not part.get("deleted")
        ]

    def _retained(self, record: TransferRecord) -> bool:
        released = record.staging_released
        record = record.committed
        context = record.context
        if (
            bot_cleanup_pending_for(record.lifecycle)
            or record.workspace_cleanup_pending
            or context.get("interrupted_bot_cleanup_pending")
            or self.leftover_parts(record)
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
                "copy",
            }
            and record.status
            not in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}
        ):
            return True
        if released:
            return False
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

    def _archivable(self) -> list[TransferRecord]:
        """Finished jobs that nothing needs any more, oldest first."""
        return sorted(
            (record for record in self._records.values() if self._can_archive(record)),
            key=lambda record: record.updated_at,
        )

    def _can_archive(self, record: TransferRecord) -> bool:
        return (
            record.terminal
            and (record.task is None or record.task.done())
            and not self._retained(record)
        )

    async def _archive(self, records: list[TransferRecord]) -> None:
        """Move finished jobs to history in one transaction."""
        async with self._batch_lock, self._hold(records):
            # A retry can have claimed one of them while this waited.
            records = [
                record
                for record in records
                if self._records.get(record.id) is record and self._can_archive(record)
            ]
            if not records:
                return
            await self._history_store.remove_records(records)
            for record in records:
                identity = record.id
                del self._records[identity]
                self._note_removed(identity)
                self._durable.pop(identity, None)
                self._durable_context.pop(identity, None)
                self._logged.pop(identity, None)
                self._untyped_rows.discard(identity)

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
        async with self.exclusive():
            cleared = await self._history_store.clear(
                self.list(), self._durable, exclude_folders=exclude_folders
            )
            for identity, saved in self._durable.items():
                context = self._durable_context[identity]
                if saved["lifecycle"].get("history_cleared") and not context.get(
                    "history_cleared"
                ):
                    self._durable_context[identity] = context | {
                        "history_cleared": True
                    }
                    self._touch(self._records[identity])
            return cleared

    async def expire_history(self) -> int:
        """Delete finished history that is too old; returns the number of rows."""
        return await self._history_store.expire(lambda: self._records.values())

    def close(self) -> None:
        if self._tasks or self._finalizers:
            raise RuntimeError("Drain transfer tasks before closing the journal")
        if self._prune_timer is not None:
            self._prune_timer.cancel()
            self._prune_timer = None

    @_journalled
    async def review_bot_intake(self, transfer_id: str) -> TransferRecord:
        record = self.get(transfer_id)
        async with self._locked(record):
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
        record = self.get(transfer_id)
        async with self._locked(record):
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
    async def mark_replaced(self, identity: str, by: TransferRecord) -> bool:
        """Show an upload that a restart ended as sent again by a new job.

        Only an upload of the same file to the same folder counts as sent again.
        """
        from tgdrive.storage.demo_files import restricted_writes

        replacement = self.history_snapshot(by)
        record = self._records.get(identity)
        if record is not None:
            with suppress(TransferNotFound):  # It moved to history meanwhile.
                async with self._locked(record):
                    if not can_be_replaced(
                        self.history_snapshot(record), replacement
                    ) or bool(record.context.get("demo_read_only")) != bool(
                        by.context.get("demo_read_only")
                    ):
                        return False
                    record.status = TransferStatus.CANCELLED
                    record.phase = "replaced"
                    record.error = None
                    record.updated_at = time.time()
                    record.context["replaced_by"] = by.id
                    if record.history_folder is not None:
                        # The folder shows the new upload of this file instead.
                        record.context["history_cleared"] = True
                    await self._persist(record)
                    return True
        if restricted_writes.get():
            return False
        return await self._history_store.mark_replaced(identity, replacement)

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
        self._schedule_prune()
        return record

    @_journalled
    async def create_group(
        self, phase: str, jobs: list[tuple[str, int, dict[str, Any]]]
    ) -> list[TransferRecord]:
        """Create several jobs in one database transaction and return the new ones.

        Each job is ``(id, total, context)``. Known IDs are kept as they are. Jobs
        at the end of the list are left out while the registry has no room.
        """
        async with self._journal_lock:
            if self._shutting_down:
                raise RuntimeError("Transfer registry is shutting down")
            jobs = [job for job in jobs if job[0] not in self._records]
            if not jobs:
                return []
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
                            {
                                "_id": record.id,
                                "data": self._saved_row(record, record.lifecycle),
                            }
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
        self._schedule_prune()
        return records

    async def _make_room(self, wanted: int) -> int:
        """Move the oldest finished jobs to history; return how many new ones fit."""
        self.require_room()
        unfinished = sum(not record.terminal for record in self._records.values())
        room = min(wanted, self._max_entries - unfinished)
        excess = len(self._records) - self._max_entries + room
        if excess > 0:
            await self._archive(
                self._archivable()[: max(excess, self._max_entries // 10)]
            )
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

    def require_room(self, waiting: int = 0) -> None:
        """Refuse new work while too many jobs are unfinished.

        ``waiting`` counts accepted uploads that will become jobs later. Failed jobs
        wait for the owner, so they never use up this limit.
        """
        unfinished = sum(not record.terminal for record in self._records.values())
        if unfinished + waiting >= self._max_entries:
            raise TransferCapacityError

    async def _insert(self, record: TransferRecord) -> None:
        record._accepted = False
        record._bot_access = self.bot_access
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
        save: bool = True,
        diagnostic: tuple[str, str] | None = None,
    ) -> TransferRecord:
        """Change a job, and save it unless only byte counts changed.

        Byte counts are published from memory, so a transfer never waits for
        MongoDB to report progress. ``save=False`` does the same for stages that
        recovery does not read; the next save includes them.
        ``checkpoint_progress`` is accepted from callers that mark advisory counts.
        """
        record = self.get(transfer_id)
        if error is not _ERROR_UNSET:
            if error is not None and not isinstance(error, str):
                raise TypeError("Transfer errors must be strings or None")
            error = error[:500] if error is not None else None
        changes: dict[str, Any] = {}
        for key, value in (("status", status), ("phase", phase)):
            if value is not None:
                changes[key] = value
        for key, count in (("current", current), ("total", total)):
            if count is not None:
                changes[key] = max(0, count)
        if error is not _ERROR_UNSET:
            changes["error"] = error
        if not save or not self._needs_save(record, changes):
            self._publish(record, changes)
            return record
        return await self._save_update(record, changes, diagnostic)

    def _needs_save(self, record: TransferRecord, changes: dict[str, Any]) -> bool:
        if record._saved_state != tuple(
            changes.get(key, getattr(record, key))
            for key in ("status", "phase", "error")
        ):
            return True
        # Staging write counts are advisory, like byte progress: a restart does not
        # resume from them. Every other change to the job data must be saved.
        saved = self._durable_context.get(record.id)
        if saved is None:
            return False
        return any(
            key not in saved or saved[key] != value
            for key, value in record.context.items()
            if key != "staging_written"
        ) or any(key not in record.context for key in saved if key != "staging_written")

    def _publish(self, record: TransferRecord, changes: dict[str, Any]) -> None:
        """Show a change from memory, without waiting for a save in flight."""
        # A late callback must not alter a result that is saved or being saved.
        if record.terminal or record.status in _TERMINAL:
            return
        if record.status is TransferStatus.CANCELLING:
            changes = {
                key: value
                for key, value in changes.items()
                if key not in {"status", "phase"}
            }
        before = record.status, record.phase
        record.show(**self._changed_fields(record, changes))
        self._touch(record)
        if (record.status, record.phase) != before:
            self._log_record(record, None)

    @_journalled
    async def _save_update(
        self,
        record: TransferRecord,
        changes: dict[str, Any],
        diagnostic: tuple[str, str] | None,
    ) -> TransferRecord:
        async with self._locked(record):
            # Finished jobs do not change, even when a transport reports late.
            if record.terminal:
                return record
            if self._needs_save(record, changes):
                for key, value in self._changed_fields(record, changes).items():
                    setattr(record, key, value)
                await self._persist(record, diagnostic=diagnostic)
            else:
                self._publish(record, changes)
            return record

    @staticmethod
    def _changed_fields(
        record: TransferRecord, changes: dict[str, Any]
    ) -> dict[str, Any]:
        """Add timestamps to a change and keep the samples that measure speed."""
        now, monotonic = time.time(), time.monotonic()
        status = changes.get("status", record.status)
        phase = changes.get("phase", record.phase)
        current = changes.get("current", record.current)
        fields = changes | {"updated_at": now}
        if status is TransferStatus.RUNNING and record.started_at is None:
            fields["started_at"] = now
        moving = phase in _BYTE_PHASES and status is TransferStatus.RUNNING
        samples = record._progress_samples
        if (
            not moving
            or (status, phase) != (record.status, record.phase)
            or current < record.current
            or changes.get("total", record.total) != record.total
        ):
            samples.clear()
        if moving and "current" in changes:
            fields["progress_updated_at"] = now
            samples.append((monotonic, current))
            while len(samples) > 2 and samples[1][0] < monotonic - 5:
                samples.popleft()
        return fields

    @_journalled
    async def acknowledge_deletion(self, transfer_id: str) -> TransferRecord:
        # The catalog may have committed after the last transfer update failed.
        record = self.get(transfer_id)
        async with self._locked(record):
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
        record = self.get(transfer_id)
        async with self._locked(record):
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
                    _shown={},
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
                record._shown.clear()
                record._saved_state = candidate._saved_state
                record._changed_at = candidate._changed_at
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

            async def wait_for_upload_retry(retryable: bool, database: bool) -> bool:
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
                try:
                    # Saving to a database that just failed would only wait for it
                    # and drop the parts confirmed in memory.
                    for save in (False,) if database else (True, False):
                        record.context["retry_at"] = time.time() + delay
                        record.context["retry_attempt"] = retries
                        try:
                            await self.update(
                                record.id,
                                status=TransferStatus.QUEUED,
                                phase="retry_wait",
                                error=None,
                                save=save,
                            )
                            break
                        except DatabaseUnavailable:
                            continue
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
                        save=False,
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
                        database = _database_error(exc)
                        if retryable and await wait_for_upload_retry(
                            retryable, database
                        ):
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
                            await self._save_failure(
                                record,
                                exc,
                                retryable=retryable,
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

    async def _save_failure(
        self,
        record: TransferRecord,
        exc: BaseException,
        *,
        retryable: bool,
        diagnostic: tuple[str, str],
    ) -> None:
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
            subject = "database connection" if _database_error(exc) else "connection"
            error = f"The {subject} was interrupted. {recovery}"
        else:
            record.context.pop("restart_retryable", None)
            error = str(exc) or type(exc).__name__
        record.error_type = type(exc).__name__
        await self.update(
            record.id,
            status=TransferStatus.ERROR,
            error=error,
            diagnostic=diagnostic,
        )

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
        error = None if task.cancelled() else task.exception()
        if error is not None:
            logger.error(
                "Transfer task %s failed during supervision",
                record.id,
                exc_info=(type(error), error, error.__traceback__),
            )
        if record.terminal:
            record._settle_tries = 0
            # Some of what a client shows, such as a needed review, starts only now.
            self._touch(record)
            return
        if error is not None:
            # The result could not be saved. Without another try the job would
            # stay "running" with nothing working on it.
            self._publish(
                record,
                {
                    "status": TransferStatus.QUEUED,
                    "phase": "retry_wait",
                    "error": "The result of this transfer could not be saved yet. "
                    "TGDrive will try again.",
                },
            )
            self._settle_later(record, partial(self._save_result, record, error))
        elif (
            record.cancel_event.is_set()
            and record.context.get("send_started")
            and record.workspace_parent_id is None
            and record._settle_tries < _CLEANUP_TRIES
        ):
            self._settle_later(record, partial(self._resume_cleanup, record))

    async def _save_result(self, record: TransferRecord, error: BaseException) -> None:
        if record.cancel_event.is_set():
            await self._settle_cancelled(record)
            if not record.terminal:
                await self._resume_cleanup(record)
            return
        if not isinstance(error, Exception):
            error = RuntimeError("The transfer stopped unexpectedly.")
        await self._save_failure(
            record,
            error,
            retryable=_retry_after_restart(error),
            diagnostic=_failure_diagnostic(error),
        )

    async def _resume_cleanup(self, record: TransferRecord) -> None:
        if self.resume_cleanup is not None:
            await self.resume_cleanup(record)

    def _settle_later(
        self, record: TransferRecord, settle: Callable[[], Awaitable[None]]
    ) -> None:
        """Finish a job whose own task has ended, once its cause may have passed."""

        async def attempt() -> None:
            while True:
                delay = min(
                    _SETTLE_RETRY_LIMIT_SECONDS,
                    _SETTLE_RETRY_SECONDS * 2**record._settle_tries,
                )
                record._settle_tries = min(record._settle_tries + 1, 16)
                await asyncio.sleep(delay)
                if (
                    record.terminal
                    or self._records.get(record.id) is not record
                    or (record.task is not None and not record.task.done())
                ):
                    return
                try:
                    await settle()
                    return
                except Exception as error:
                    logger.warning(
                        "Could not settle transfer id=%s (%s); TGDrive will try again",
                        record.id,
                        type(error).__name__,
                    )

        if self._shutting_down:
            return
        task = asyncio.create_task(attempt(), name=f"transfer-settle:{record.id}")
        self._settlers.add(task)
        task.add_done_callback(self._settlers.discard)

    @_journalled
    async def _settle_cancelled(self, record: TransferRecord) -> None:
        async with record._lock:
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

    @_journalled
    async def prune(self, *, now: float | None = None) -> None:
        """Move expired jobs to history. New work never waits for this."""
        deadline = (time.time() if now is None else now) - self._ttl
        while batch := [
            record for record in self._archivable() if record.updated_at <= deadline
        ][:_PRUNE_BATCH]:
            await self._archive(batch)

    def _schedule_prune(self, *, checked: bool = False) -> None:
        """Arrange one background pass for when the next finished job expires."""
        if self._shutting_down or self._pruner is not None:
            return
        now = time.time()
        waits = [
            record.updated_at + self._ttl - now
            for record in self._records.values()
            if record.terminal
        ]
        ahead = [wait for wait in waits if wait > 0]
        if len(ahead) < len(waits) and not checked:
            # Something expired already. Jobs that must stay, such as failed ones,
            # would match every time, so passes keep a minimum distance.
            delay = max(
                0.0, self._pruned_at + _PRUNE_INTERVAL_SECONDS - time.monotonic()
            )
        elif ahead:
            delay = max(_PRUNE_INTERVAL_SECONDS, min(ahead))
        else:
            return
        loop = asyncio.get_running_loop()
        if self._prune_timer is not None:
            if self._prune_timer.when() <= loop.time() + delay:
                return
            self._prune_timer.cancel()
        self._prune_timer = loop.call_later(delay, self._start_prune)

    def _start_prune(self) -> None:
        self._prune_timer = None
        if not self._shutting_down:
            self._pruner = asyncio.create_task(
                self._prune_expired(), name="transfer-history-prune"
            )

    async def _prune_expired(self) -> None:
        try:
            await self.prune()
        except (DatabaseUnavailable, PyMongoError) as error:
            logger.warning(
                "Could not move finished transfers to history (%s); "
                "TGDrive will try again",
                type(error).__name__,
            )
        finally:
            self._pruner = None
            self._pruned_at = time.monotonic()
            self._schedule_prune(checked=True)

    async def shutdown(self) -> None:
        self._shutting_down = True
        if self._prune_timer is not None:
            self._prune_timer.cancel()
            self._prune_timer = None
        await self._history_store.shutdown()
        background = [*self._settlers, *([self._pruner] if self._pruner else [])]
        for task in background:
            task.cancel()
        await asyncio.gather(*background, return_exceptions=True)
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

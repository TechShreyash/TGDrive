"""HTTP route admission policy derived from DriveAdmission."""

from __future__ import annotations

from fastapi import HTTPException

from tgdrive.core.runtime import (
    CHANNEL_RECOVERY_PAUSED_DETAIL,
    RECOVERY_REQUIRED_DETAIL,
    RESTART_REQUIRED_DETAIL,
    DriveAdmission,
    drive_admission,
)
from tgdrive.recovery.backup import RecoveryConflict
from tgdrive.settings.managed_settings import SettingsProblem

_SHELL_RECOVERY_ALLOWED_POSTS = frozenset(
    {
        "/api/v1/start-new",
        "/api/checkPassword",
        "/api/logout",
        "/api/cancelUpload",
        "/api/v1/transfers/cancel",
    }
)
_REPLICA_RECOVERY_POSTS = frozenset(
    {
        "/api/v1/replica/import",
        "/api/v1/replica/recover",
        "/api/v1/replica/action",
        "/api/v1/replica/restore",
    }
)
_BACKUP_RECOVERY_READ_POSTS = frozenset(
    {
        "/api/getDirectory",
        "/api/getFileInfoFromUrl",
        "/api/getTransferByRequest",
        "/api/getTransferProgress",
        "/api/v1/transfers/requests/lookup",
        "/api/v1/progress/summaries",
    }
)
_CHANNEL_PAUSE_READ_POSTS = _BACKUP_RECOVERY_READ_POSTS | frozenset(
    {
        "/api/v1/transfers/history/tasks",
        "/api/v1/transfers/location",
    }
)


def enforce_route_admission(
    admission: DriveAdmission, route_path: str, method: str
) -> None:
    """Enforce Drive Mode route allowlists for authenticated mutating requests."""
    if method in {"GET", "HEAD", "OPTIONS"}:
        return
    if admission.mode == "restart_required":
        if route_path == "/api/logout":
            return
        raise SettingsProblem(
            RESTART_REQUIRED_DETAIL,
            code="DATABASE_RESTORE_RESTART_REQUIRED",
            status=409,
        )
    is_shell_or_cancel = (
        route_path in _SHELL_RECOVERY_ALLOWED_POSTS or route_path.endswith("/cancel")
    )
    if admission.recovery_only:
        if is_shell_or_cancel or route_path.startswith("/api/v1/replica"):
            return
        raise HTTPException(409, CHANNEL_RECOVERY_PAUSED_DETAIL)
    if admission.mode == "recovery_required":
        if (
            is_shell_or_cancel
            or route_path in _REPLICA_RECOVERY_POSTS
            or route_path in _BACKUP_RECOVERY_READ_POSTS
        ):
            return
        raise RecoveryConflict(RECOVERY_REQUIRED_DETAIL)
    if admission.mode == "channel_recovery_paused":
        if (
            is_shell_or_cancel
            or route_path.startswith("/api/v1/replica")
            or route_path in _CHANNEL_PAUSE_READ_POSTS
        ):
            return
        raise HTTPException(409, CHANNEL_RECOVERY_PAUSED_DETAIL)


def enforce_share_mutation_admission(runtime: object) -> None:
    """Enforce restart and recovery blocks on public share mutating endpoints."""
    admission = drive_admission(runtime, check_replica=False)
    if admission.mode == "restart_required":
        raise SettingsProblem(
            RESTART_REQUIRED_DETAIL,
            code="DATABASE_RESTORE_RESTART_REQUIRED",
            status=409,
        )
    if admission.blocks_media_and_shares:
        raise HTTPException(409, "Shared access is paused until recovery completes")

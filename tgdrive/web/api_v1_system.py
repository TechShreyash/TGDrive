"""System session, status, and backup routes for /api/v1."""

from __future__ import annotations

import asyncio
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field

from tgdrive.core.runtime import admission_status, drive_admission
from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.observability.owner_logs_api import log_operation
from tgdrive.recovery.backup import RecoveryConflict
from tgdrive.recovery.mongo_backup import failure_reason
from tgdrive.settings.managed_settings import PrivateModel
from tgdrive.telegram.client_pool import current_upload_limit
from tgdrive.web.context import WebContext
from tgdrive.web.demo_access import session_access

# Proxies commonly end a request after 60 to 100 seconds. A backup that takes
# longer continues, and the status shows its progress.
BACKUP_REPLY_SECONDS = 25


class UseThisDrive(PrivateModel):
    # The pinned backups that the owner saw before the confirmation.
    message_ids: list[int] = Field(min_length=1, max_length=2)


async def _back_up(service, replica, store) -> dict[str, bool | None]:
    """Make a restore point in both channels, or at least in the main channel.

    Returns where the drive is saved now; ``None`` for a channel that is not used.
    """
    in_channel = None
    if replica is not None:
        saved = await asyncio.to_thread(
            replica.journal.get_many,
            {"config": {}, "recovery": None, "activation": None},
        )
        if saved["recovery"] or saved["activation"]:
            raise HTTPException(
                409, "Finish channel recovery before creating a new backup"
            )
        if saved["config"].get("enabled"):
            in_channel = await replica.back_up_now()
    if not in_channel:
        try:
            await service.snapshot_now(store)
        except RecoveryConflict:
            raise
        except Exception as error:
            # A lost confirmation does not prove that Telegram received nothing. The
            # saved progress owns retries and reconciliation.
            detail = "Backup is not confirmed yet. " + failure_reason(error)
            if replica is not None and in_channel is not None:
                status = await asyncio.to_thread(replica.journal.get, "status", {})
                problem = (status.get("error") or {}).get("detail")
                detail += " The backup channel could not save it either"
                detail += f": {problem}" if problem else "."
            raise HTTPException(503, detail) from None
    return {"main_channel": True, "backup_channel": in_channel}


def build_system_router(context: WebContext) -> APIRouter:
    router = APIRouter()
    settings = context.settings
    admin = [Depends(context.require_admin)]

    @router.get("/api/v1/session")
    async def session(request: Request, response: Response) -> dict[str, bool]:
        response.headers["Cache-Control"] = "no-store"
        if settings.demo_mode:
            return session_access(request)
        return {"authenticated": context.is_admin(request)}

    @router.get("/api/v1/status", dependencies=admin)
    async def status(request: Request) -> dict[str, object]:
        runtime = context.runtime(request)
        snapshot_admission = drive_admission(runtime, check_replica=False)
        restart_required = snapshot_admission.mode == "restart_required"
        if snapshot_admission.recovery_only:
            return {
                "recovery_only": True,
                "telegram_ready": False,
                "restart_required": restart_required,
                "admission_paused": True,
                "metadata_revision": 0,
                "backup": [],
                "recovery": None,
                "clients": None,
            }
        admission = (
            "recovery"
            if snapshot_admission.pauses_admission
            else await asyncio.to_thread(admission_status, runtime)
        )
        pool = getattr(runtime, "pool", None)
        health = await pool.health() if pool else None
        statuses = (
            await pool.status()
            if pool is not None and callable(getattr(pool, "status", None))
            else ()
        )
        telegram_issues = [
            {
                "code": getattr(item, "error_code", None) or "TELEGRAM_DISCONNECTED",
                "detail": getattr(item, "error", None)
                or "A Telegram account is disconnected. Open Connections and "
                "Refresh to check credentials, channel permissions and network access.",
            }
            for item in statuses
            if not item.healthy
        ]
        backup = getattr(runtime, "backup", None)
        latest = getattr(backup, "latest_history", None)
        history = latest() if callable(latest) else []
        return {
            "admission_paused": admission != "ok",
            "restart_required": restart_required,
            "telegram_ready": bool(health and health.ready),
            "telegram_issues": telegram_issues,
            "demo": bool(getattr(runtime, "synthetic", False)),
            "max_file_size": await current_upload_limit(settings, pool),
            "staging_budget_bytes": settings.staging_budget_bytes,
            # True when an update of the container deletes the data directory.
            "temporary_data": bool(getattr(runtime, "temporary_data", False)),
            "metadata_revision": context.store(request).revision,
            "backup": history,
            "recovery": await asyncio.to_thread(
                backup.protection_status, context.store(request)
            )
            if admission != "not ready"
            and backup
            and hasattr(backup, "protection_status")
            else None,
            "clients": asdict(health) if health else None,
        }

    @router.post(
        "/api/v1/backup",
        dependencies=[
            *admin,
            Depends(log_operation(SystemOperation.BACKUP_NOW), scope="function"),
        ],
    )
    async def back_up_now(request: Request, response: Response) -> dict[str, object]:
        """Make a restore point now, and answer before a proxy gives up."""
        runtime = context.runtime(request)
        service = getattr(runtime, "backup", None)
        if service is None or not hasattr(service, "ensure_revision"):
            raise HTTPException(503, "Drive backup is not available yet")
        store = context.store(request)
        running: asyncio.Task | None = getattr(service, "running", None)
        if running is None or running.done():
            running = asyncio.create_task(
                _back_up(service, getattr(runtime, "replica", None), store),
                name="backup-now",
            )
            # Nobody may be left to ask for the result; the status shows it.
            running.add_done_callback(lambda task: task.cancelled() or task.exception())
            # Shutdown stops it here. A second request follows the same backup.
            service.running = running
        done, _ = await asyncio.wait({running}, timeout=BACKUP_REPLY_SECONDS)
        saved = None
        if not done:
            response.status_code = 202
        else:
            try:
                saved = running.result()
            except HTTPException, RecoveryConflict:
                raise
            except asyncio.CancelledError, Exception:
                raise HTTPException(
                    503,
                    "Backup is not confirmed yet. "
                    "Check the backup status and try again.",
                ) from None
        return {
            "saved": saved,
            "recovery": await asyncio.to_thread(service.protection_status, store),
        }

    @router.post(
        "/api/v1/backup/use-this-drive",
        dependencies=[
            *admin,
            Depends(log_operation(SystemOperation.BACKUP_CONFIGURE), scope="function"),
        ],
    )
    async def use_this_drive(
        payload: UseThisDrive, request: Request
    ) -> dict[str, object]:
        """Pin this drive's backup above those of another installation."""
        service = getattr(context.runtime(request), "backup", None)
        if service is None or not hasattr(service, "use_this_drive"):
            raise HTTPException(503, "Drive backup is not available yet")
        await service.use_this_drive(payload.message_ids)
        return {
            "recovery": await asyncio.to_thread(
                service.protection_status, context.store(request)
            )
        }

    return router

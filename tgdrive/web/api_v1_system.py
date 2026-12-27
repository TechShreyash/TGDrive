"""System session, status, and backup routes for /api/v1."""

from __future__ import annotations

import asyncio
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from tgdrive.core.concurrency import owned_worker
from tgdrive.core.runtime import admission_status, drive_admission
from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.observability.owner_logs_api import log_operation
from tgdrive.recovery.backup import RecoveryConflict
from tgdrive.telegram.client_pool import current_upload_limit
from tgdrive.web.context import WebContext
from tgdrive.web.demo_access import session_access

# Proxies commonly end a request after 60 to 100 seconds. A backup that takes
# longer continues, and the status shows its progress.
BACKUP_REPLY_SECONDS = 25


async def _back_up(service, replica, store) -> None:
    if replica is None:
        await service.snapshot_now(store)
        return
    # Only the operation lock, so that Pause works during a long copy.
    async with replica._operation:
        saved = await asyncio.to_thread(
            replica.journal.get_many,
            {"config": {}, "status": {}, "recovery": None, "activation": None},
        )
        config = saved["config"]
        if saved["recovery"] or saved["activation"]:
            raise HTTPException(
                409, "Finish channel recovery before creating a new backup"
            )
        if not config.get("enabled"):
            await service.snapshot_now(store)
            return
        if saved["status"].get("phase") == "paused":
            raise HTTPException(
                409,
                "Resume the independent backup before creating a new restore point",
            )
        required = store.revision
        for _ in range(2):
            try:
                await replica._sync(config, force_snapshot=True)
            except Exception as error:
                raise await owned_worker(replica._record_failure, error) from None
            status = await asyncio.to_thread(replica.status)
            if status["protected_revision"] >= required:
                return
        raise HTTPException(503, "The requested backup revision is still pending")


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
        running: asyncio.Task[None] | None = getattr(service, "running", None)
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
        if not done:
            response.status_code = 202
        else:
            try:
                running.result()
            except HTTPException, RecoveryConflict:
                raise
            except asyncio.CancelledError, Exception:
                # A lost confirmation does not prove that Telegram received nothing.
                # The durable checkpoint journal owns retries and reconciliation.
                raise HTTPException(
                    503,
                    "Backup is not confirmed yet. "
                    "Check the backup status and try again.",
                ) from None
        return {"recovery": await asyncio.to_thread(service.protection_status, store)}

    return router

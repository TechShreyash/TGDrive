"""Resumable upload, job lifecycle, and transfer history routes for /api/v1."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import PyMongoError
from starlette.requests import ClientDisconnect

from tgdrive.core import sizing
from tgdrive.core.concurrency import ResizableSemaphore
from tgdrive.core.errors import DriveError
from tgdrive.core.security import SESSION_COOKIE
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.client_facts import client_time
from tgdrive.storage.demo_files import (
    check_path,
    check_receipt,
    check_transfer,
    restricted_writes,
    write_policy,
)
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.store import MAX_NAME_LENGTH
from tgdrive.telegram.client_pool import current_upload_limit
from tgdrive.transfers.history_store import webdav_summary
from tgdrive.transfers.manager import BackupPending
from tgdrive.transfers.task_history import HistoryPage
from tgdrive.transfers.tasks import TransferNotFound, TransferRecord
from tgdrive.transfers.transfer_locations import enrich_locations, locate_transfer
from tgdrive.transfers.uploads import (
    CHUNK_SIZE,
    ResumableUploads,
    UploadError,
)
from tgdrive.web.archive_api import ArchivePassword
from tgdrive.web.context import WebContext
from tgdrive.web.schemas import (
    FolderUploadMetadata,
    TransferIdentity,
    TransferTaskHistoryRequest,
)
from tgdrive.web.transfer_api import check_writable

logger = logging.getLogger("tgdrive.web.api_v1")


class TorrentFileChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    files: list[int] = Field(min_length=1)


class TransferLocationRequest(BaseModel):
    transfer_id: str | None = Field(
        default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"
    )
    destination: str = Field(default="/")
    completed: bool = False


class ClearTransferHistoryRequest(BaseModel):
    exclude_folders: list[str] = Field(default_factory=list)


class RetryJobRequest(BaseModel):
    password: ArchivePassword | None = None
    new_password: ArchivePassword | None = None


class UploadCreate(BaseModel):
    name: str = Field(min_length=1, max_length=1024)
    parent_id: str = Field(default="/")
    total_size: int = Field(gt=0)
    folder_upload: FolderUploadMetadata | None = None
    client_request_id: str | None = Field(
        default=None, min_length=16, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"
    )
    # An upload of the same file that a server restart ended.
    replaces_upload_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    # The file's own date. A date that cannot be true is ignored.
    modified_at: str | None = Field(default=None, max_length=64)


def _request_key(request: Request, client_request_id: str | None) -> str | None:
    """A creation request is repeated only by the sign-in that sent it."""
    if client_request_id is None:
        return None
    session = request.cookies.get(SESSION_COOKIE, "")
    return hashlib.sha256(f"{session}\n{client_request_id}".encode()).hexdigest()


def _receipt(item: dict[str, object]) -> dict[str, object]:
    private = {"request", "replaces"}
    return {key: value for key, value in item.items() if key not in private}


class CancelTransfersRequest(BaseModel):
    ids: list[TransferIdentity] = Field(min_length=1, max_length=1000)


# Each cancellation saves a few small rows, so a group must not take every thread.
_CANCELLATIONS_AT_ONCE = 8
_CANCELLATION_SECONDS = 20.0


def _refused_cancellation(identity: str, exc: Exception) -> dict[str, object]:
    """Report one item with the status that its own request would have."""
    status, code, detail = 409, "CANCELLATION_REFUSED", str(exc)
    if isinstance(exc, TransferNotFound):
        status, code, detail = 404, "TRANSFER_NOT_FOUND", "Transfer not found"
    elif isinstance(exc, (UploadError, SettingsProblem)):
        status, code = exc.status, exc.code
    elif isinstance(exc, BackupPending):
        code = exc.code
    elif isinstance(exc, (DatabaseUnavailable, PyMongoError)):
        status, code = 503, "DATABASE_UNAVAILABLE"
        detail = "MongoDB is unavailable. Check its connection and retry."
    elif isinstance(exc, TimeoutError):
        status, code = 503, "CANCELLATION_PENDING"
        detail = "This transfer is still busy. Try again in a moment."
    elif not isinstance(exc, (ValueError, DriveError)):
        logger.error(
            "Could not cancel transfer id=%s",
            identity,
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        status, code, detail = 500, "CANCELLATION_FAILED", "Could not cancel this item"
    return {"id": identity, "status": status, "code": code, "error": detail}


async def _enrich_history_jobs(
    pool: object, store: MongoStore, jobs: list[dict[str, object]]
) -> None:
    estimates = getattr(pool, "queue_estimates", None)
    estimate = getattr(pool, "queue_estimate", None)
    if callable(estimates):
        queues = estimates(row["id"] for row in jobs)
        if isinstance(queues, Mapping):
            for row in jobs:
                row["queue"] = queues.get(row["id"])
    elif callable(estimate):
        for row in jobs:
            row["queue"] = estimate(row["id"])
    await asyncio.to_thread(enrich_locations, store, jobs)


# Their rows name the folder that receives the result.
_LOCATED_KINDS = {"archive", "extract", "pdf_password", "copy"}
JobSnapshot = Callable[[TransferRecord, Request], Awaitable[dict[str, object]]]


def _shows_location(record: TransferRecord) -> bool:
    lc = record.lifecycle
    return (lc.source_kind or lc.kind) in _LOCATED_KINDS


def _job_row(record: TransferRecord, queue: object) -> dict[str, object]:
    committed = record.committed
    snapshot = committed.as_dict()
    lc = committed.lifecycle
    result: dict[str, object] = snapshot | {
        "name": lc.name or "Transfer",
        "kind": lc.source_kind or lc.kind or "upload",
        "queue": queue,
        "destination": lc.destination or "/",
        "history_cleared": committed.history_hidden,
    }
    webdav = webdav_summary(committed)
    if webdav is not None:
        result["webdav"] = webdav
    if snapshot["wait_reason"] == "intake_review" and not restricted_writes.get():
        result["bot_intake_review_required"] = True
    return result


async def _add_locations(
    context: WebContext, request: Request, rows: list[dict[str, object]]
) -> None:
    """Read the folders of all rows together, away from the event loop."""
    located = [row for row in rows if row["kind"] in _LOCATED_KINDS]
    if located:
        await asyncio.to_thread(enrich_locations, context.store(request), located)


def make_job_snapshot(context: WebContext) -> JobSnapshot:
    async def job_snapshot(
        record: TransferRecord, request: Request
    ) -> dict[str, object]:
        estimate = getattr(context.runtime(request).pool, "queue_estimate", None)
        row = _job_row(record, estimate(record.id) if callable(estimate) else None)
        await _add_locations(context, request, [row])
        return row

    return job_snapshot


def build_transfers_router(
    context: WebContext,
    *,
    job_snapshot: JobSnapshot,
) -> APIRouter:
    router = APIRouter()
    settings = context.settings
    admin = [Depends(context.require_admin)]

    def chunk_receivers(request: Request) -> ResizableSemaphore:
        runtime = context.runtime(request)
        limiter = getattr(runtime, "chunk_receivers", None)
        if limiter is None:
            limiter = ResizableSemaphore(sizing.chunk_slots(settings))
            if hasattr(runtime, "__dict__"):
                runtime.chunk_receivers = limiter
        return limiter

    def uploads(request: Request) -> ResumableUploads:
        manager = context.transfers(request)
        if not hasattr(manager, "uploads"):
            manager.uploads = ResumableUploads(settings, manager)
        return manager.uploads

    @router.post("/api/v1/uploads", dependencies=admin, status_code=201)
    async def create_upload(
        payload: UploadCreate, request: Request
    ) -> dict[str, object]:
        await check_writable(check_path, context.store(request), payload.parent_id)
        limit = await current_upload_limit(
            settings, getattr(context.runtime(request), "pool", None)
        )
        await context.require_admin(request)  # Recheck after awaiting live health.
        await check_writable(check_path, context.store(request), payload.parent_id)
        if payload.total_size > limit:
            raise UploadError(
                f"File exceeds the currently available {limit}-byte upload limit", 413
            )
        item = await uploads(request).create_async(
            payload.name,
            payload.parent_id,
            payload.total_size,
            folder_upload=(
                payload.folder_upload.model_dump() if payload.folder_upload else None
            ),
            request_key=_request_key(request, payload.client_request_id),
            replaces=payload.replaces_upload_id,
            modified_at=client_time(payload.modified_at),
        )
        return _receipt(item)

    @router.get("/api/v1/uploads/{upload_id}", dependencies=admin)
    async def inspect_upload(upload_id: str, request: Request) -> dict[str, object]:
        with write_policy(False):
            return _receipt(await uploads(request).inspect(upload_id))

    @router.head("/api/v1/uploads/{upload_id}", dependencies=admin)
    async def upload_offset(upload_id: str, request: Request) -> Response:
        with write_policy(False):
            item = await uploads(request).inspect(upload_id)
        return Response(
            headers={
                "Upload-Offset": str(item["offset"]),
                "Upload-Length": str(item["total_size"]),
                "Cache-Control": "no-store",
            }
        )

    @router.patch("/api/v1/uploads/{upload_id}", dependencies=admin)
    async def append_upload(upload_id: str, request: Request) -> Response:
        try:
            offset = int(request.headers["upload-offset"])
        except (KeyError, ValueError) as exc:
            raise HTTPException(422, "Upload-Offset is required") from exc
        if (
            request.headers.get("content-type", "").split(";")[0]
            != "application/octet-stream"
        ):
            raise HTTPException(415, "Use application/octet-stream")
        if restricted_writes.get():
            await check_writable(
                check_receipt,
                context.store(request),
                uploads(request).get_unchecked(upload_id),
            )
        uploads(request).ensure_receiving(upload_id)
        async with chunk_receivers(request):
            body = bytearray()
            try:
                async for part in request.stream():
                    if len(body) + len(part) > CHUNK_SIZE:
                        raise UploadError("Upload chunk is too large", 413)
                    from tgdrive.web.file_bandwidth import paced_body

                    bandwidth = getattr(context.runtime(request), "bandwidth", None)
                    async for block in paced_body(
                        part, bandwidth.download if bandwidth is not None else None
                    ):
                        body.extend(block)
            except ClientDisconnect:
                logger.debug("Client disconnected during upload chunk id=%s", upload_id)
                return Response(status_code=499)
            await context.require_admin(request)
            await check_writable(
                check_receipt,
                context.store(request),
                uploads(request).get_unchecked(upload_id),
            )
            item = await uploads(request).append(upload_id, offset, body)
        return Response(status_code=204, headers={"Upload-Offset": str(item["offset"])})

    @router.post(
        "/api/v1/uploads/{upload_id}/complete", dependencies=admin, status_code=202
    )
    async def complete_upload(upload_id: str, request: Request) -> dict[str, object]:
        await context.require_admin(request)
        await check_writable(
            check_receipt,
            context.store(request),
            uploads(request).get_unchecked(upload_id),
        )
        record = await uploads(request).complete(upload_id)
        return {"id": record.id, "job": await job_snapshot(record, request)}

    @router.post("/api/v1/uploads/{upload_id}/cancel", dependencies=admin)
    async def cancel_upload(upload_id: str, request: Request) -> dict[str, object]:
        await check_writable(
            check_receipt,
            context.store(request),
            uploads(request).get_unchecked(upload_id),
        )
        return _receipt(await uploads(request).cancel(upload_id))

    @router.get("/api/v1/jobs", dependencies=admin)
    async def jobs(
        request: Request,
        response: Response,
        since: str = Query(default="", max_length=64),
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        # The list stays available while the drive itself waits for recovery.
        store = getattr(context.runtime(request), "store", None)
        cursor, _, catalog = since.partition(".")
        catalog_revision = str(getattr(store, "revision", 0))

        def folder_may_have_moved(record: TransferRecord) -> bool:
            return catalog != catalog_revision and _shows_location(record)

        changes = context.transfers(request).registry.changes(
            cursor, include=folder_may_have_moved
        )
        records = [
            record for record in changes.records if record.workspace_parent_id is None
        ]
        estimate = getattr(context.runtime(request).pool, "queue_estimates", None)
        queues: Any = (
            estimate(record.id for record in records) if callable(estimate) else {}
        )
        rows = [_job_row(record, queues.get(record.id)) for record in records]
        await _add_locations(context, request, rows)
        return {
            "jobs": rows,
            "revision": f"{changes.cursor}.{catalog_revision}",
            "removed": list(changes.removed),
            "complete": changes.complete,
        }

    @router.get("/api/v1/transfers/history", dependencies=admin)
    async def transfer_history(
        request: Request,
        response: Response,
        status: Literal[
            "all", "finished", "queued", "running", "completed", "error", "cancelled"
        ] = "all",
        limit: int = Query(default=50, ge=1, le=200),
        before: float | None = Query(default=None, ge=0, allow_inf_nan=False),
        before_id: str | None = Query(
            default=None,
            max_length=135,
            pattern=r"^(?:(?:job|folder):)?[A-Za-z0-9_-]{1,128}$",
        ),
        q: str = Query(default="", max_length=MAX_NAME_LENGTH),
        page: int | None = Query(default=None, ge=1),
    ) -> dict[str, object]:
        if (before is None) != (before_id is None):
            raise HTTPException(400, "Both history cursor fields are required")
        if page is not None and before is not None:
            raise HTTPException(400, "Use either a numbered page or a history cursor")
        response.headers["Cache-Control"] = "no-store"
        registry = context.transfers(request).registry
        result: HistoryPage
        if page is not None:
            result = await registry.task_history(
                status=status,
                limit=limit,
                page=page,
                query=q,
            )
        else:
            result = await registry.history(
                status=status,
                limit=limit,
                before=(before, before_id)
                if before is not None and before_id is not None
                else None,
                query=q,
            )
        await _enrich_history_jobs(
            context.runtime(request).pool, context.store(request), result["jobs"]
        )
        return dict(result)

    @router.delete("/api/v1/transfers/history", dependencies=admin)
    async def clear_transfer_history(
        payload: ClearTransferHistoryRequest, request: Request, response: Response
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        cleared = await context.transfers(request).registry.clear_history(
            exclude_folders=payload.exclude_folders
        )
        return {"cleared": cleared}

    @router.post("/api/v1/transfers/history/tasks", dependencies=admin)
    async def transfer_task_history(
        payload: TransferTaskHistoryRequest, request: Request, response: Response
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        result = await context.transfers(request).registry.task_history(
            status=payload.status,
            page=payload.page,
            limit=payload.limit,
            query=payload.q,
            offset=payload.offset,
            exclude_folders=payload.exclude_folders,
        )
        await _enrich_history_jobs(
            context.runtime(request).pool, context.store(request), result["jobs"]
        )
        return dict(result)

    @router.post("/api/v1/transfers/location", dependencies=admin)
    async def transfer_location(
        payload: TransferLocationRequest, request: Request, response: Response
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        return await asyncio.to_thread(
            locate_transfer,
            context.store(request),
            {
                "id": payload.transfer_id,
                "destination": payload.destination,
                "status": "completed" if payload.completed else "queued",
            },
        )

    @router.get("/api/v1/jobs/{job_id}", dependencies=admin)
    async def job(
        job_id: str, request: Request, response: Response
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        return await job_snapshot(
            context.transfers(request).registry.get(job_id), request
        )

    @router.post("/api/v1/jobs/cancel", dependencies=admin)
    async def cancel_transfers(
        payload: CancelTransfersRequest, request: Request
    ) -> dict[str, object]:
        """Cancel jobs, and receipts that have no job yet, in one request."""
        store = context.store(request)
        registry = context.transfers(request).registry
        receipts = uploads(request)
        slots = asyncio.Semaphore(_CANCELLATIONS_AT_ONCE)
        outage: Exception | None = None

        async def cancel(identity: str) -> TransferRecord | None:
            try:
                record = registry.get(identity)
            except TransferNotFound:
                item = receipts.get_unchecked(identity)
                await check_writable(check_receipt, store, item)
                await receipts.cancel(identity)
                # The upload may have been accepted while this waited for it.
                try:
                    return registry.get(identity)
                except TransferNotFound:
                    return None
            await check_writable(check_transfer, store, record)
            return await context.transfers(request).cancel_job(identity)

        async def outcome(identity: str) -> dict[str, object]:
            nonlocal outage
            async with slots:
                try:
                    if outage is not None:
                        raise outage
                    async with asyncio.timeout(_CANCELLATION_SECONDS):
                        record = await cancel(identity)
                except (DatabaseUnavailable, PyMongoError) as exc:
                    outage = exc  # The other items would only wait for it too.
                    return _refused_cancellation(identity, exc)
                except Exception as exc:
                    return _refused_cancellation(identity, exc)
            row = _job_row(record, None) if record is not None else None
            return {"id": identity, "status": 200, "job": row}

        results = await asyncio.gather(*map(outcome, dict.fromkeys(payload.ids)))
        rows = [row for result in results if (row := result.get("job"))]
        await _add_locations(context, request, cast(list[dict[str, object]], rows))
        return {"results": results}

    @router.post("/api/v1/jobs/{job_id}/cancel", dependencies=admin)
    async def cancel_job(job_id: str, request: Request) -> dict[str, object]:
        manager = context.transfers(request)
        await check_writable(
            check_transfer, context.store(request), manager.registry.get(job_id)
        )
        try:
            return await job_snapshot(await manager.cancel_job(job_id), request)
        except ValueError as exc:
            if getattr(exc, "code", None) == "BACKUP_PENDING":
                raise
            raise HTTPException(409, str(exc)) from exc

    @router.post("/api/v1/jobs/{job_id}/torrent-files", dependencies=admin)
    async def choose_torrent_files(
        job_id: str, payload: TorrentFileChoice, request: Request
    ) -> dict[str, object]:
        manager = context.transfers(request)
        await check_writable(
            check_transfer, context.store(request), manager.registry.get(job_id)
        )
        try:
            record = await manager.select_torrent_files(job_id, payload.files)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return await job_snapshot(record, request)

    @router.post("/api/v1/jobs/{job_id}/review-bot-intake", dependencies=admin)
    async def review_bot_intake(job_id: str, request: Request) -> dict[str, object]:
        if restricted_writes.get():
            raise HTTPException(403, "Only the owner can confirm an intake review.")
        try:
            record = await context.transfers(request).review_bot_intake(job_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return await job_snapshot(record, request)

    @router.post("/api/v1/jobs/{job_id}/retry", dependencies=admin)
    async def retry_job(
        job_id: str, request: Request, payload: RetryJobRequest | None = None
    ) -> dict[str, object]:
        manager = context.transfers(request)
        record = manager.registry.get(job_id)
        await check_writable(check_transfer, context.store(request), record)
        password = (
            payload.password.get_secret_value()
            if payload and payload.password is not None
            else None
        )
        new_password = (
            payload.new_password.get_secret_value()
            if payload and payload.new_password is not None
            else None
        )
        try:
            if settings.demo_mode:
                retried = await manager.retry_job(
                    job_id,
                    password=password,
                    new_password=new_password,
                    demo_read_only=restricted_writes.get(),
                )
            else:
                retried = await manager.retry_job(
                    job_id,
                    password=password,
                    new_password=new_password,
                )
            return await job_snapshot(retried, request)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    return router

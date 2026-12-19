"""Typed owner API for durable uploads, jobs and drive actions."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool
from starlette.requests import ClientDisconnect

from tgdrive.core.concurrency import owned_worker
from tgdrive.core.errors import NotDirectoryError, NotFoundError, TrashedItemError
from tgdrive.core.errors import ValidationError as DriveValidationError
from tgdrive.core.runtime import admission_status, drive_admission
from tgdrive.core.security import LoginLimiter, verify_password
from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.observability.owner_logs_api import log_operation
from tgdrive.recovery.backup import RecoveryConflict
from tgdrive.settings.management_api import register_management_routes
from tgdrive.storage.catalog_common import MAX_CURSOR_LENGTH
from tgdrive.storage.catalog_listings import (
    MarkedOrder,
    MarkedSort,
    MarkedType,
    MarkedView,
    StaleMarkedCursor,
)
from tgdrive.storage.catalog_shares import ShareDenied, SharePasswordRequired
from tgdrive.storage.demo_files import (
    annotate,
    check_path,
    check_receipt,
    check_transfer,
    restricted_writes,
    write_policy,
)
from tgdrive.storage.store import (
    MAX_NAME_LENGTH,
    ROOT_ID,
    FolderTreeConflictError,
)
from tgdrive.telegram.client_pool import current_upload_limit
from tgdrive.transfers.manager import PartialDeletionError
from tgdrive.transfers.task_history import HistoryPage
from tgdrive.transfers.transfer_locations import enrich_locations, locate_transfer
from tgdrive.transfers.uploads import CHUNK_SIZE, ResumableUploads, UploadError
from tgdrive.web.admission import enforce_share_mutation_admission
from tgdrive.web.archive_api import ArchivePassword
from tgdrive.web.demo_access import session_access
from tgdrive.web.schemas import (
    FolderCreateRequest,
    FolderTreeRequest,
    FolderUploadMetadata,
    RenameRequest,
    TransferTaskHistoryRequest,
)
from tgdrive.web.share_links import (
    SHARE_UNLOCK_TTL,
    create_unlock,
    share_password_hasher,
    share_unlock,
    token_factory,
    unlock_cookie_name,
)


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


class StarItem(BaseModel):
    path: str = Field(min_length=1)
    starred: StrictBool


class ShareCreate(BaseModel):
    path: str = Field(min_length=1)
    expires_in_days: int | None = Field(default=7, ge=1, le=3650)
    expires_at: datetime | None = None
    label: str = Field(default="", max_length=80)
    password: ArchivePassword | None = None


class MarkedQuery(BaseModel):
    q: str = Field(default="", max_length=MAX_NAME_LENGTH)
    limit: int | None = Field(default=None, ge=1, le=500)
    cursor: str | None = Field(default=None, max_length=MAX_CURSOR_LENGTH)
    sort: MarkedSort | None = None
    order: MarkedOrder | None = None
    type: MarkedType | None = None
    counts: bool = False
    revision: int | None = Field(default=None, ge=0)


class MoveItems(BaseModel):
    paths: list[str] = Field(min_length=1)
    destination: str = Field(min_length=1)
    conflict: Literal["keep_both", "skip"] = "keep_both"
    allow_public_exposure: bool = False


class BulkItems(BaseModel):
    paths: list[str] = Field(min_length=1)
    action: Literal["trash", "restore", "delete"]
    allow_public_exposure: bool = False


class RevokeShare(BaseModel):
    path: str | None = Field(default=None, min_length=1)
    share_id: str | None = Field(
        default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"
    )


class ShareUpdate(BaseModel):
    share_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    label: str = Field(default="", max_length=80)
    expires_at: datetime | None = None
    password: ArchivePassword | None = None


class ShareOpen(BaseModel):
    auth: SecretStr = Field(min_length=1, max_length=512)
    path: str = Field(min_length=1, max_length=128)
    event_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ShareUnlock(BaseModel):
    auth: str = Field(min_length=1, max_length=512)
    password: ArchivePassword
    embedded: bool = False


logger = logging.getLogger(__name__)
# Fixed choices keep pages predictable; the cap of 1,000 matches is 10 pages.
SEARCH_PAGE_SIZES = (25, 50, 100)


async def create_folder_node(store: Any, path: str, name: str) -> dict[str, str]:
    check_path(store, path)
    await asyncio.to_thread(store.create_folder, path, name)
    return {"status": "ok"}


async def rename_node(store: Any, path: str, name: str) -> dict[str, str]:
    check_path(store, path, descendants=True)
    await asyncio.to_thread(store.rename, path, name)
    return {"status": "ok"}


async def _enrich_history_jobs(
    request: Request, get_runtime: Any, get_store: Any, jobs: list[dict[str, Any]]
) -> None:
    pool = get_runtime(request).pool
    estimates = getattr(pool, "queue_estimates", None)
    estimate = getattr(pool, "queue_estimate", None)
    if callable(estimates):
        queues: Any = estimates(row["id"] for row in jobs)
        for row in jobs:
            row["queue"] = queues.get(row["id"])
    elif callable(estimate):
        for row in jobs:
            row["queue"] = estimate(row["id"])
    await asyncio.to_thread(enrich_locations, get_store(request), jobs)


def register_routes(
    app: Any,
    settings: Any,
    *,
    require_admin: Any,
    is_admin: Any,
    get_store: Any,
    get_manager: Any,
    get_runtime: Any,
) -> None:
    share_attempts = LoginLimiter()
    share_verify = asyncio.Lock()

    @app.exception_handler(SharePasswordRequired)
    async def share_locked(_request: Request, _exc: SharePasswordRequired) -> Response:
        return JSONResponse(
            {
                "code": "SHARE_PASSWORD_REQUIRED",
                "detail": "This link requires a password.",
            },
            status_code=403,
            headers={"Cache-Control": "private, no-store"},
        )

    register_management_routes(
        app, settings, require_admin=require_admin, get_runtime=get_runtime
    )
    from tgdrive.observability.performance_api import register_performance_routes

    register_performance_routes(
        app,
        settings,
        require_admin=require_admin,
        get_runtime=get_runtime,
        get_store=get_store,
    )
    admin = [Depends(require_admin)]
    chunk_receivers = asyncio.Semaphore(settings.max_concurrent_transfers)

    def describe(value):
        return annotate(value) if settings.demo_mode else value

    def uploads(request: Request) -> ResumableUploads:
        manager = get_manager(request)
        if not hasattr(manager, "uploads"):
            manager.uploads = ResumableUploads(settings, manager)
        return manager.uploads

    @app.exception_handler(UploadError)
    async def upload_error(request: Request, exc: UploadError) -> JSONResponse:
        headers = (
            {"Upload-Error": exc.code}
            if request.method == "HEAD" and exc.code == "UPLOAD_INTERRUPTED"
            else None
        )
        return JSONResponse(
            {"detail": str(exc), "code": exc.code},
            status_code=exc.status,
            headers=headers,
        )

    @app.get("/api/v1/session")
    async def session(request: Request, response: Response) -> dict[str, bool]:
        response.headers["Cache-Control"] = "no-store"
        if settings.demo_mode:
            return session_access(request)
        return {"authenticated": is_admin(request)}

    @app.get("/api/v1/status", dependencies=admin)
    async def status(request: Request) -> dict[str, Any]:
        runtime = get_runtime(request)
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
            "metadata_revision": get_store(request).revision,
            "backup": history,
            "recovery": await asyncio.to_thread(
                backup.protection_status, get_store(request)
            )
            if admission != "not ready"
            and backup
            and hasattr(backup, "protection_status")
            else None,
            "clients": asdict(health) if health else None,
        }

    @app.post(
        "/api/v1/backup",
        dependencies=[
            *admin,
            Depends(log_operation(SystemOperation.BACKUP_NOW), scope="function"),
        ],
    )
    async def back_up_now(request: Request) -> dict[str, Any]:
        runtime = get_runtime(request)
        service = getattr(runtime, "backup", None)
        if service is None or not hasattr(service, "ensure_revision"):
            raise HTTPException(503, "Drive backup is not available yet")
        store = get_store(request)
        try:
            replica = getattr(runtime, "replica", None)
            if replica is not None:
                async with replica.control, replica._operation:
                    saved = await asyncio.to_thread(
                        replica.journal.get_many,
                        {
                            "config": {},
                            "status": {},
                            "recovery": None,
                            "activation": None,
                        },
                    )
                    config = saved["config"]
                    if saved["recovery"] or saved["activation"]:
                        raise HTTPException(
                            409, "Finish channel recovery before creating a new backup"
                        )
                    if config.get("enabled"):
                        if saved["status"].get("phase") == "paused":
                            raise HTTPException(
                                409,
                                "Resume the independent backup "
                                "before creating a new restore point",
                            )
                        required = store.revision
                        for _ in range(2):
                            try:
                                await replica._sync(config, force_snapshot=True)
                            except Exception as error:
                                raise await owned_worker(
                                    replica._record_failure, error
                                ) from None
                            if (await asyncio.to_thread(replica.status))[
                                "protected_revision"
                            ] >= required:
                                break
                        else:
                            raise HTTPException(
                                503, "The requested backup revision is still pending"
                            )
                    else:
                        await service.snapshot_now(store)
            else:
                await service.snapshot_now(store)
        except HTTPException:
            raise
        except RecoveryConflict:
            raise
        except Exception:
            # A lost confirmation does not prove that Telegram received nothing.
            # The durable checkpoint journal owns retries and reconciliation.
            raise HTTPException(
                503,
                "Backup is not confirmed yet. Check the backup status and try again.",
            ) from None
        return {"recovery": await asyncio.to_thread(service.protection_status, store)}

    @app.get("/api/v1/search", dependencies=admin)
    async def search(
        request: Request,
        q: str = Query(min_length=1, max_length=MAX_NAME_LENGTH),
        offset: int = Query(default=0, ge=0),
        limit: int = 50,
        sort: Literal["name", "date", "size"] = "name",
        order: Literal["asc", "desc"] | None = None,
    ) -> dict[str, Any]:
        if limit not in SEARCH_PAGE_SIZES:
            raise HTTPException(422, "Results per page must be 25, 50 or 100")
        try:
            return describe(
                await asyncio.to_thread(
                    get_store(request).search_page,
                    q,
                    offset=offset,
                    limit=limit,
                    sort=sort,
                    order=order,
                )
            )
        except DriveValidationError as error:
            raise HTTPException(422, str(error)) from None

    @app.get("/api/v1/recent", dependencies=admin)
    async def recent_items(
        request: Request,
        response: Response,
        limit: int = 50,
        cursor: str | None = Query(default=None, max_length=256),
        type: Literal["folder", "media", "docs", "audio", "other"] | None = None,
    ) -> dict[str, Any]:
        """Files the owner opened or uploaded, newest activity first."""
        response.headers["Cache-Control"] = "no-store"
        if limit not in SEARCH_PAGE_SIZES:
            raise HTTPException(422, "Results per page must be 25, 50 or 100")
        try:
            return describe(
                await asyncio.to_thread(
                    get_store(request).list_recent,
                    limit=limit,
                    after=cursor,
                    group=type,
                )
            )
        except DriveValidationError as error:
            raise HTTPException(422, str(error)) from None

    async def marked_page(
        request: Request, response: Response, view: MarkedView, options: MarkedQuery
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        store = get_store(request)
        q, limit, cursor = options.q, options.limit, options.cursor
        try:
            if options.counts:
                return await asyncio.to_thread(
                    store.marked_counts,
                    view,
                    q,
                    options.type,
                    revision=options.revision,
                )
            sorted_page = (
                options.sort is not None
                or options.order is not None
                or options.type is not None
            )
            if sorted_page:
                page = await asyncio.to_thread(
                    store.sorted_marked_page,
                    view,
                    q,
                    sort=options.sort or "name",
                    order=options.order or "asc",
                    group=options.type,
                    limit=limit or 100,
                    after=cursor,
                )
            else:
                page = await asyncio.to_thread(
                    store.list_marked_page,
                    view,
                    q,
                    limit=(limit or 100) if cursor is not None else limit,
                    after=cursor,
                )
        except StaleMarkedCursor:
            response.status_code = 409
            return {
                "code": "MARKED_CURSOR_STALE",
                "detail": "Files changed. Refresh the listing to continue.",
            }
        except DriveValidationError as error:
            raise HTTPException(422, str(error)) from None
        if sorted_page:
            return describe(
                {
                    "items": list(page["contents"].values()),
                    "next_cursor": page["next_cursor"],
                    "revision": page["revision"],
                }
            )
        result = {"data": {"contents": page["contents"]}}
        if limit is not None or cursor is not None:
            result["next_cursor"] = page["next_cursor"]
        return describe(result)

    @app.get("/api/v1/starred", dependencies=admin)
    async def starred_items(
        request: Request,
        response: Response,
        options: Annotated[MarkedQuery, Query()],
    ):
        return await marked_page(request, response, "starred", options)

    @app.patch("/api/v1/starred", dependencies=admin)
    async def star_item(body: StarItem, request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        check_path(get_store(request), body.path)
        result = await asyncio.to_thread(
            get_store(request).set_starred, body.path, body.starred
        )
        return {"item": result}

    @app.get("/api/v1/trash", dependencies=admin)
    async def search_trash(
        request: Request,
        response: Response,
        options: Annotated[MarkedQuery, Query()],
    ):
        return await marked_page(request, response, "trash", options)

    async def folder_page(request, parent_id, *, share_token=None, **options):
        sort = options["sort"]
        if (
            options["offset"] < 0
            or not 1 <= options["limit"] <= 500
            or sort not in {"name", "size", "type", "date"}
        ):
            raise HTTPException(422, "Invalid pagination or sort")
        # One indexed MongoDB page off the event loop; no folder is read whole.
        try:
            return await asyncio.to_thread(
                get_store(request).list_page,
                parent_id,
                share_token=share_token,
                **options,
            )
        except DriveValidationError as error:
            raise HTTPException(422, str(error)) from None

    @app.get("/api/v1/nodes", dependencies=admin)
    async def nodes(
        request: Request,
        parent_id: str = "/",
        offset: int = 0,
        limit: int = 100,
        sort: str = "name",
        order: Literal["asc", "desc"] = "asc",
        cursor: str | None = Query(default=None, max_length=MAX_CURSOR_LENGTH),
        type: Literal["folder", "media", "docs", "audio", "other"] | None = None,
        around: str | None = Query(default=None, max_length=64),
    ) -> dict[str, Any]:
        return describe(
            await folder_page(
                request,
                parent_id,
                offset=offset,
                limit=limit,
                sort=sort,
                order=order,
                after=cursor,
                group=type,
                around=around,
            )
        )

    @app.get("/api/v1/shared/nodes")
    async def shared_nodes(
        request: Request,
        response: Response,
        auth: str = Query(min_length=1, max_length=512),
        parent_id: str = "/",
        offset: int = 0,
        limit: int = 100,
        sort: str = "name",
        order: Literal["asc", "desc"] = "asc",
        cursor: str | None = Query(default=None, max_length=MAX_CURSOR_LENGTH),
        type: Literal["folder", "media", "docs", "audio", "other"] | None = None,
        around: str | None = Query(default=None, max_length=64),
    ) -> dict[str, Any]:
        """A paged folder listing inside a share, authorized by its token."""
        response.headers["Cache-Control"] = "private, no-store"
        if drive_admission(
            get_runtime(request), check_replica=False
        ).blocks_media_and_shares:
            raise HTTPException(409, "Shared access is paused until recovery completes")
        try:
            page = await folder_page(
                request,
                parent_id,
                share_token=auth,
                share_unlock=share_unlock(request, settings, auth),
                offset=offset,
                limit=limit,
                sort=sort,
                order=order,
                after=cursor,
                group=type,
                around=around,
            )
        except ShareDenied, NotFoundError, NotDirectoryError, TrashedItemError:
            # One answer for "no such folder" and "not shared": IDs stay secret.
            raise HTTPException(403, "Invalid share link") from None
        return describe(page)

    @app.post("/api/v1/shared/opens", status_code=204)
    async def open_shared_link(payload: ShareOpen, request: Request) -> Response:
        enforce_share_mutation_admission(get_runtime(request))
        auth = payload.auth.get_secret_value()
        try:
            await asyncio.to_thread(
                get_store(request).record_share_open,
                payload.path,
                auth,
                payload.event_id,
                share_unlock=share_unlock(request, settings, auth),
            )
        except (
            ShareDenied,
            DriveValidationError,
            NotFoundError,
            NotDirectoryError,
            TrashedItemError,
        ):
            raise HTTPException(403, "Invalid share link") from None
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @app.post("/api/v1/shared/unlock")
    async def unlock_share(payload: ShareUnlock, request: Request) -> Response:
        enforce_share_mutation_admission(get_runtime(request))
        client = request.client.host if request.client else "unknown"
        cookie_name = unlock_cookie_name(payload.auth)
        attempt_key = client + ":" + cookie_name
        attempt = share_attempts.check(attempt_key)
        if not attempt.allowed or share_verify.locked():
            raise HTTPException(
                429,
                "Try again shortly.",
                headers={"Retry-After": str(attempt.retry_after or 1)},
            )
        async with share_verify:
            try:
                password_hash = await asyncio.to_thread(
                    get_store(request).share_password_hash, payload.auth
                )
            except ShareDenied:
                raise HTTPException(403, "Invalid share link") from None
            if password_hash is None:
                return JSONResponse(
                    {"status": "ok"}, headers={"Cache-Control": "no-store"}
                )
            valid = await asyncio.to_thread(
                verify_password, payload.password.get_secret_value(), password_hash
            )
            if not valid:
                share_attempts.failure(attempt_key)
                return JSONResponse(
                    {
                        "code": "SHARE_PASSWORD_INCORRECT",
                        "detail": "Incorrect share password.",
                    },
                    status_code=403,
                    headers={"Cache-Control": "private, no-store"},
                )
            share_attempts.success(attempt_key)
        secure = settings.cookie_secure or request.url.scheme == "https"
        partitioned = secure and payload.embedded
        response = JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})
        response.set_cookie(
            cookie_name,
            create_unlock(settings, payload.auth, password_hash),
            max_age=SHARE_UNLOCK_TTL,
            httponly=True,
            secure=secure,
            samesite="none" if partitioned else "lax",
            partitioned=partitioned,
        )
        return response

    @app.post("/api/v1/folders", dependencies=admin)
    async def create_folder(
        payload: FolderCreateRequest, request: Request
    ) -> dict[str, str]:
        return await create_folder_node(get_store(request), payload.path, payload.name)

    @app.post("/api/v1/nodes/rename", dependencies=admin)
    async def rename_item(payload: RenameRequest, request: Request) -> dict[str, str]:
        return await rename_node(get_store(request), payload.path, payload.name)

    @app.post("/api/v1/folders/tree", dependencies=admin, status_code=201)
    async def prepare_folder_tree(payload: FolderTreeRequest, request: Request) -> Any:
        check_path(get_store(request), payload.destination)
        try:
            return await asyncio.to_thread(
                get_store(request).prepare_folder_tree,
                payload.destination,
                payload.root_name,
                payload.folders,
                payload.client_request_id,
            )
        except FolderTreeConflictError as exc:
            return JSONResponse(
                {"detail": str(exc), "code": "FOLDER_TREE_CONFLICT"}, status_code=409
            )

    @app.post("/api/v1/uploads", dependencies=admin, status_code=201)
    async def create_upload(payload: UploadCreate, request: Request) -> dict[str, Any]:
        check_path(get_store(request), payload.parent_id)
        limit = await current_upload_limit(
            settings, getattr(get_runtime(request), "pool", None)
        )
        await require_admin(request)  # Recheck after awaiting live account health.
        check_path(get_store(request), payload.parent_id)
        if payload.total_size > limit:
            raise UploadError(
                f"File exceeds the currently available {limit}-byte upload limit", 413
            )
        return await uploads(request).create_async(
            payload.name,
            payload.parent_id,
            payload.total_size,
            folder_upload=(
                payload.folder_upload.model_dump() if payload.folder_upload else None
            ),
        )

    @app.get("/api/v1/uploads/{upload_id}", dependencies=admin)
    async def inspect_upload(upload_id: str, request: Request) -> dict[str, Any]:
        with write_policy(False):
            return await uploads(request).inspect(upload_id)

    @app.head("/api/v1/uploads/{upload_id}", dependencies=admin)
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

    @app.patch("/api/v1/uploads/{upload_id}", dependencies=admin)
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
            check_receipt(get_store(request), uploads(request).get_unchecked(upload_id))
        async with chunk_receivers:
            body = bytearray()
            try:
                async for part in request.stream():
                    if len(body) + len(part) > CHUNK_SIZE:
                        raise UploadError("Upload chunk is too large", 413)
                    from tgdrive.web.file_bandwidth import paced_body

                    bandwidth = getattr(get_runtime(request), "bandwidth", None)
                    async for block in paced_body(
                        part, bandwidth.download if bandwidth is not None else None
                    ):
                        body.extend(block)
            except ClientDisconnect:
                logger.debug("Client disconnected during upload chunk id=%s", upload_id)
                return Response(status_code=499)
            await require_admin(request)
            check_receipt(get_store(request), uploads(request).get_unchecked(upload_id))
            item = await uploads(request).append(upload_id, offset, body)
        return Response(status_code=204, headers={"Upload-Offset": str(item["offset"])})

    @app.post(
        "/api/v1/uploads/{upload_id}/complete", dependencies=admin, status_code=202
    )
    async def complete_upload(upload_id: str, request: Request) -> dict[str, Any]:
        await require_admin(request)
        check_receipt(get_store(request), uploads(request).get_unchecked(upload_id))
        record = await uploads(request).complete(upload_id)
        return {"id": record.id, "job": job_snapshot(record, request)}

    @app.post("/api/v1/uploads/{upload_id}/cancel", dependencies=admin)
    async def cancel_upload(upload_id: str, request: Request) -> dict[str, Any]:
        check_receipt(get_store(request), uploads(request).get_unchecked(upload_id))
        return await uploads(request).cancel(upload_id)

    def job_snapshot(record: Any, request: Request, queues=None) -> dict[str, Any]:
        record = record.committed
        if queues is None:
            estimate = getattr(get_runtime(request).pool, "queue_estimate", None)
            queue = estimate(record.id) if callable(estimate) else None
        else:
            queue = queues.get(record.id)
        result = record.as_dict() | {
            "name": record.context.get("name") or "Transfer",
            "kind": record.context.get(
                "source_kind", record.context.get("kind", "upload")
            ),
            "queue": queue,
            "destination": record.context.get("destination", "/"),
            "history_cleared": record.history_hidden,
        }
        if result["kind"] in {"archive", "extract", "pdf_password"}:
            result["location"] = locate_transfer(get_store(request), result)
        if record.bot_intake_review_required and not restricted_writes.get():
            result["bot_intake_review_required"] = True
        return result

    from tgdrive.web.archive_api import register_archive_routes

    register_archive_routes(
        app,
        require_admin=require_admin,
        get_store=get_store,
        get_manager=get_manager,
        job_snapshot=job_snapshot,
    )

    @app.get("/api/v1/jobs", dependencies=admin)
    async def jobs(request: Request, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        records = [
            record
            for record in get_manager(request).registry.list()
            if not record.context.get("torrent_parent_id")
            and not record.context.get("archive_parent_id")
        ]
        estimate = getattr(get_runtime(request).pool, "queue_estimates", None)
        queues = (
            estimate(record.id for record in records) if callable(estimate) else None
        )
        return {"jobs": [job_snapshot(record, request, queues) for record in records]}

    @app.get("/api/v1/transfers/history", dependencies=admin)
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
    ) -> dict[str, Any]:
        if (before is None) != (before_id is None):
            raise HTTPException(400, "Both history cursor fields are required")
        if page is not None and before is not None:
            raise HTTPException(400, "Use either a numbered page or a history cursor")
        response.headers["Cache-Control"] = "no-store"
        registry = get_manager(request).registry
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
        await _enrich_history_jobs(request, get_runtime, get_store, result["jobs"])
        return dict(result)

    @app.delete("/api/v1/transfers/history", dependencies=admin)
    async def clear_transfer_history(
        payload: ClearTransferHistoryRequest, request: Request, response: Response
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        cleared = await get_manager(request).registry.clear_history(
            exclude_folders=payload.exclude_folders
        )
        return {"cleared": cleared}

    @app.post("/api/v1/transfers/history/tasks", dependencies=admin)
    async def transfer_task_history(
        payload: TransferTaskHistoryRequest, request: Request, response: Response
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        result = await get_manager(request).registry.task_history(
            status=payload.status,
            page=payload.page,
            limit=payload.limit,
            query=payload.q,
            offset=payload.offset,
            exclude_folders=payload.exclude_folders,
        )
        await _enrich_history_jobs(request, get_runtime, get_store, result["jobs"])
        return dict(result)

    @app.post("/api/v1/transfers/location", dependencies=admin)
    async def transfer_location(
        payload: TransferLocationRequest, request: Request, response: Response
    ):
        response.headers["Cache-Control"] = "no-store"
        return await asyncio.to_thread(
            locate_transfer,
            get_store(request),
            {
                "id": payload.transfer_id,
                "destination": payload.destination,
                "status": "completed" if payload.completed else "queued",
            },
        )

    @app.get("/api/v1/jobs/{job_id}", dependencies=admin)
    async def job(job_id: str, request: Request, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return job_snapshot(get_manager(request).registry.get(job_id), request)

    @app.post("/api/v1/jobs/{job_id}/cancel", dependencies=admin)
    async def cancel_job(job_id: str, request: Request) -> dict[str, Any]:
        check_transfer(get_store(request), get_manager(request).registry.get(job_id))
        try:
            return job_snapshot(await get_manager(request).cancel_job(job_id), request)
        except ValueError as exc:
            if getattr(exc, "code", None) == "BACKUP_PENDING":
                raise
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/v1/jobs/{job_id}/torrent-files", dependencies=admin)
    async def choose_torrent_files(
        job_id: str, payload: TorrentFileChoice, request: Request
    ) -> dict[str, Any]:
        manager = get_manager(request)
        check_transfer(get_store(request), manager.registry.get(job_id))
        try:
            record = await manager.select_torrent_files(job_id, payload.files)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return job_snapshot(record, request)

    @app.post("/api/v1/jobs/{job_id}/review-bot-intake", dependencies=admin)
    async def review_bot_intake(job_id: str, request: Request) -> dict[str, Any]:
        if restricted_writes.get():
            raise HTTPException(403, "Only the owner can confirm an intake review.")
        try:
            record = await get_manager(request).review_bot_intake(job_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return job_snapshot(record, request)

    @app.post("/api/v1/jobs/{job_id}/retry", dependencies=admin)
    async def retry_job(
        job_id: str, request: Request, payload: RetryJobRequest | None = None
    ) -> dict[str, Any]:
        manager = get_manager(request)
        record = manager.registry.get(job_id)
        check_transfer(get_store(request), record)
        record.context["demo_read_only"] = restricted_writes.get()
        await manager.registry.persist(record)
        try:
            password = payload.password if payload else None
            new_password = payload.new_password if payload else None
            retried = (
                await manager.retry_job(
                    job_id,
                    password=password.get_secret_value() if password else None,
                    new_password=new_password.get_secret_value()
                    if new_password
                    else None,
                )
                if password or new_password
                else await manager.retry_job(job_id)
            )
            return job_snapshot(retried, request)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/v1/shares", dependencies=admin)
    async def shares(
        request: Request,
        limit: int | None = Query(default=None, ge=1, le=500),
        cursor: str | None = Query(default=None, max_length=MAX_CURSOR_LENGTH),
    ) -> Response:
        try:
            page = await asyncio.to_thread(
                get_store(request).list_shares_page,
                include_expired=True,
                token_factory=token_factory(settings),
                limit=(limit or 100) if cursor is not None else limit,
                after=cursor,
            )
        except DriveValidationError as error:
            raise HTTPException(422, str(error)) from None
        if limit is None and cursor is None:
            del page["next_cursor"]
        return JSONResponse(page, headers={"Cache-Control": "no-store"})

    def selected_share(store, payload):
        rows = store.list_shares(token_factory=token_factory(settings))
        if payload.share_id:
            rows = [row for row in rows if row["id"] == payload.share_id]
        elif payload.path:
            path = store.resolve_id(
                ROOT_ID
                if payload.path == "/"
                else payload.path.rstrip("/").rsplit("/", 1)[-1]
            )
            rows = [row for row in rows if row["path"] == path]
            if len(rows) > 1:
                raise HTTPException(409, "Choose the individual link in Shared Links.")
        else:
            raise HTTPException(422, "A link ID or item path is required.")
        if not rows:
            raise HTTPException(410, "This link has expired or been revoked.")
        return rows[0]

    @app.post("/api/v1/shares/link", dependencies=admin)
    async def copy_share(payload: RevokeShare, request: Request) -> Response:
        def lookup():
            row = selected_share(get_store(request), payload)
            if not row["copyable"]:
                raise HTTPException(
                    409,
                    "The original link URL is unavailable. Existing copies still "
                    "work until this link expires or is revoked.",
                )
            return {
                "auth": token_factory(settings)(row["id"]),
                "id": row["id"],
                "path": row["path"],
                "type": row["type"],
                "node_id": row["node_id"],
            }

        return JSONResponse(
            await asyncio.to_thread(lookup), headers={"Cache-Control": "no-store"}
        )

    @app.post(
        "/api/v1/shares",
        dependencies=[
            *admin,
            Depends(log_operation(SystemOperation.SHARE_CREATE), scope="function"),
        ],
        status_code=201,
    )
    async def create_share(payload: ShareCreate, request: Request) -> Response:
        check_path(get_store(request), payload.path, descendants=True)
        password_hash = (
            await asyncio.to_thread(
                share_password_hasher.hash, payload.password.get_secret_value()
            )
            if payload.password is not None
            else None
        )
        expires = (
            payload.expires_at.isoformat()
            if payload.expires_at
            else (
                datetime.now(UTC) + timedelta(days=payload.expires_in_days)
            ).isoformat()
            if payload.expires_in_days
            else None
        )

        def create():
            store = get_store(request)
            with store.metadata_batch():
                factory = token_factory(settings)
                token = store.create_share(
                    payload.path,
                    expires_at=expires,
                    label=payload.label,
                    token_factory=factory,
                    password_hash=password_hash,
                )
                row = next(
                    row
                    for row in store.list_shares(payload.path, token_factory=factory)
                    if factory(row["id"]) == token
                )
                return {
                    "auth": token,
                    "id": row["id"],
                    "path": row["path"],
                    "expires_at": row["expires_at"],
                    "label": row["label"],
                    "password_required": row["password_required"],
                }

        created = await asyncio.to_thread(create)
        # Never log the link token; the share ID identifies it.
        logger.info(
            "Share link created id=%s expires=%s",
            created["id"],
            created["expires_at"] or "never",
        )
        return JSONResponse(
            created, status_code=201, headers={"Cache-Control": "no-store"}
        )

    @app.patch(
        "/api/v1/shares",
        dependencies=[
            *admin,
            Depends(log_operation(SystemOperation.SHARE_UPDATE), scope="function"),
        ],
    )
    async def update_share(payload: ShareUpdate, request: Request) -> dict[str, str]:
        changes = {}
        if "label" in payload.model_fields_set:
            changes["label"] = payload.label
        if "expires_at" in payload.model_fields_set:
            changes["expires_at"] = (
                payload.expires_at.isoformat() if payload.expires_at else None
            )
        if "password" in payload.model_fields_set:
            changes["password_hash"] = (
                await asyncio.to_thread(
                    share_password_hasher.hash, payload.password.get_secret_value()
                )
                if payload.password is not None
                else None
            )
        await asyncio.to_thread(
            get_store(request).update_share, payload.share_id, **changes
        )
        return {"status": "ok"}

    @app.post("/api/v1/download-links", dependencies=admin)
    async def download_link(payload: RevokeShare, request: Request) -> Response:
        def create_or_reuse():
            store = get_store(request)
            with store.metadata_batch():
                if not payload.path:
                    raise HTTPException(422, "An item path is required.")
                path = store.resolve_id(payload.path.rstrip("/").rsplit("/", 1)[-1])
                store.get_file(path)
                rows = [
                    row
                    for row in store.list_shares(
                        path, token_factory=token_factory(settings)
                    )
                    if row.get("label") == "Download link" and row["copyable"]
                ]
                if rows:
                    row = rows[0]
                    token, expires = (
                        token_factory(settings)(row["id"]),
                        row["expires_at"],
                    )
                else:
                    expires = (datetime.now(UTC) + timedelta(days=1)).isoformat()
                    token = store.create_share(
                        path,
                        expires_at=expires,
                        token_factory=token_factory(settings),
                        label="Download link",
                    )
            from urllib.parse import urlencode

            url = (
                str(request.base_url).rstrip("/")
                + "/file?"
                + urlencode({"path": path, "auth": token, "download": "1"})
            )
            return {"url": url, "expires_at": expires, "path": path}

        return JSONResponse(
            await asyncio.to_thread(create_or_reuse),
            headers={"Cache-Control": "no-store"},
        )

    @app.delete(
        "/api/v1/shares",
        dependencies=[
            *admin,
            Depends(log_operation(SystemOperation.SHARE_REVOKE), scope="function"),
        ],
    )
    async def revoke_share(payload: RevokeShare, request: Request) -> dict[str, Any]:
        def revoke():
            store = get_store(request)
            if payload.share_id:
                store.revoke_share(payload.share_id)
            elif payload.path:
                path = store.resolve_id(
                    ROOT_ID
                    if payload.path == "/"
                    else payload.path.rstrip("/").rsplit("/", 1)[-1]
                )
                store.revoke_share(path)
            else:
                raise HTTPException(422, "A link ID or item path is required.")

        await asyncio.to_thread(revoke)
        logger.info("Share link revoked id=%s", payload.share_id or "all for an item")
        return {"status": "ok"}

    def public_destination(store: Any, path: str) -> bool:
        destination = store.upload_destination(path)["path"]
        return any(
            destination == share["path"].rstrip("/")
            or destination.startswith(share["path"].rstrip("/") + "/")
            for share in store.list_shares()
        )

    def selection(paths: list[str]) -> list[str]:
        selected = sorted(
            dict.fromkeys("/" + path.strip("/") for path in paths), key=len
        )
        return [
            path
            for path in selected
            if not any(
                path.startswith(parent.rstrip("/") + "/")
                for parent in selected
                if parent != path
            )
        ]

    @app.post("/api/v1/nodes/move", dependencies=admin)
    def move_items(payload: MoveItems, request: Request) -> Any:
        store = get_store(request)
        check_path(store, payload.destination)
        for path in payload.paths:
            check_path(store, path, descendants=True)
        with store.metadata_batch():
            if (
                public_destination(store, payload.destination)
                and not payload.allow_public_exposure
            ):
                return JSONResponse(
                    {
                        "detail": "This destination is publicly shared. "
                        "Confirm to expose these items.",
                        "code": "PUBLIC_EXPOSURE_CONFIRMATION_REQUIRED",
                    },
                    status_code=409,
                )
            selected = selection(payload.paths)
            moved = store.move_many(
                selected, payload.destination, conflict=payload.conflict
            )
            results = [
                {
                    "path": path,
                    "status": "moved" if result else "skipped",
                    "item": result,
                }
                for path, result in zip(selected, moved, strict=True)
            ]
        return {"results": results}

    @app.post("/api/v1/nodes/bulk", dependencies=admin)
    async def bulk_items(payload: BulkItems, request: Request) -> Any:
        store = get_store(request)
        selected = selection(payload.paths)
        for path in selected:
            check_path(store, path, descendants=True)
        results = []
        if payload.action == "delete":
            for path in selected:
                await asyncio.to_thread(store.validate_deletion, path)
            try:
                records = await get_manager(request).start_deletions(selected)
            except PartialDeletionError as error:
                records = error.accepted
                logger.warning("Could not start the full deletion batch", exc_info=True)
            logger.info("Permanent deletion started for %d item(s)", len(records))
            for path, record in zip(selected, records, strict=False):
                results.append({"path": path, "id": record.id, "status": "deleting"})
            results.extend(
                {"path": path, "status": "error", "error": "Deletion did not start."}
                for path in selected[len(records) :]
            )
        else:

            def apply_metadata():
                with store.metadata_batch():
                    if (
                        payload.action == "restore"
                        and not payload.allow_public_exposure
                    ):
                        for path in selected:
                            current = store.resolve_id(
                                ROOT_ID if path == "/" else path.rsplit("/", 1)[-1]
                            )
                            parent = current.rsplit("/", 1)[0] or "/"
                            if public_destination(store, parent):
                                return JSONResponse(
                                    {
                                        "detail": (
                                            "Restoring here makes content "
                                            "publicly accessible."
                                        ),
                                        "code": "PUBLIC_EXPOSURE_CONFIRMATION_REQUIRED",
                                    },
                                    status_code=409,
                                )
                    store.set_trashed_many(selected, payload.action == "trash")
                    results.extend(
                        [
                            {
                                "path": path,
                                "status": "trashed"
                                if payload.action == "trash"
                                else "restored",
                            }
                            for path in selected
                        ]
                    )
                return None

            response = await asyncio.to_thread(apply_metadata)
            if response is None:
                logger.info(
                    "%s %d item(s)",
                    "Trashed" if payload.action == "trash" else "Restored",
                    len(selected),
                )
            if response is not None:
                return response
        return JSONResponse(
            {"results": results}, status_code=202 if payload.action == "delete" else 200
        )

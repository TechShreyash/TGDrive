"""FastAPI application factory and owner/share HTTP routes."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import inspect
import logging
import math
import mimetypes
import secrets
import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Any, cast

from argon2 import PasswordHasher
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError as SettingsValidationError

from tgdrive import __version__
from tgdrive.core.config import Settings, get_settings
from tgdrive.core.errors import (
    DriveError,
    DuplicateNameError,
    InvalidPathError,
    NotDirectoryError,
    NotFileError,
    NotFoundError,
    RootMutationError,
    TrashedItemError,
)
from tgdrive.core.errors import (
    ValidationError as DriveValidationError,
)
from tgdrive.core.logging import configure_logging
from tgdrive.core.runtime import Runtime, admission_status
from tgdrive.core.security import (
    SESSION_COOKIE,
    InvalidSession,
    LoginLimiter,
    SessionManager,
    credential_session_key,
    demo_admin_session_key,
    verify_password,
)
from tgdrive.media.posters import load_poster, poster_identity
from tgdrive.media.previews import describe_media, describe_preview
from tgdrive.media.streaming import (
    TelegramFileNotFound,
    TelegramVariantNotFound,
    _is_playback_request,
    _not_modified,
    _record_request_error,
    stream_telegram_file,
)
from tgdrive.media.thumbnails import ThumbnailBusy, ThumbnailCache, load_thumbnail
from tgdrive.recovery.backup import RecoveryConflict
from tgdrive.storage.demo_files import (
    annotate,
    check_path,
    check_transfer,
    request_policy,
)
from tgdrive.storage.file_parts import MAX_POSTER_BYTES
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.store import ROOT_ID
from tgdrive.telegram.client_pool import (
    ClientPoolNotRunning,
    NoClientAvailable,
    current_upload_limit,
)
from tgdrive.telegram.connection_errors import TelegramConnectionError
from tgdrive.transfers.manager import (
    BackupPending,
    TransferCancelled,
    TransferEmptyFile,
    TransferManager,
    TransferTooLarge,
)
from tgdrive.transfers.remote import RemoteError, RemoteTooLarge, UnsafeRemoteURL
from tgdrive.transfers.tasks import TransferNotFound, TransferRecord, _journalled
from tgdrive.web.api_v1 import register_routes
from tgdrive.web.demo_access import session_access
from tgdrive.web.http_guard import (
    ApiBodyGuardMiddleware,
    SameOriginMiddleware,
    SecurityHeadersMiddleware,
    UploadGuardMiddleware,
)
from tgdrive.web.request_ids import (
    RequestCapacityError,
    RequestIdCancelled,
    RequestIdConflict,
    RequestIdNotFound,
    TransferStart,
    TransferStarts,
)
from tgdrive.web.schemas import (
    DirectoryRequest,
    FolderCreateRequest,
    ItemPathRequest,
    LoginRequest,
    RemoteInspectRequest,
    RemoteStartRequest,
    RenameRequest,
    TorrentStartRequest,
    TransferCancelRequest,
    TransferLookupRequest,
    TransferRequest,
    TrashRequest,
)
from tgdrive.web.share_links import share_unlock, unlock_cookie_name

logger = logging.getLogger(__name__)
RECENT_WRITE_SECONDS = 600
PROJECT_DIR = Path(__file__).resolve().parents[2]
WEBSITE_DIR = PROJECT_DIR / "website"
STATIC_DIR = (
    WEBSITE_DIR / "dist" / "static"
    if (WEBSITE_DIR / "dist" / "static").exists()
    else WEBSITE_DIR / "public" / "static"
)


def _json_error(detail: str, status_code: int) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"status": detail, "detail": detail},
    )


def _runtime(request: Request) -> Any:
    return request.app.state.runtime


def _store(request: Request) -> MongoStore:
    store = getattr(_runtime(request), "store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="TGDrive is not ready")
    return cast(MongoStore, store)


def _transfers(request: Request) -> TransferManager:
    manager = getattr(_runtime(request), "transfers", None)
    if manager is None:
        raise HTTPException(status_code=503, detail="TGDrive is not ready")
    return cast(TransferManager, manager)


def _is_admin(request: Request) -> bool:
    return session_access(request)["authenticated"]


async def require_admin(request: Request) -> None:
    access = session_access(request)
    if not access["authenticated"]:
        raise HTTPException(status_code=401, detail="Not authenticated")
    request_policy(restricted=access["demo_read_only"])
    # Use the matched route so proxy root paths cannot bypass demo restrictions.
    path = request.scope["route"].path
    if access["demo_read_only"]:
        management_path = any(
            path == root or path.startswith(root + "/")
            for root in ("/api/v1/settings", "/api/v1/replica", "/api/v1/backup")
        )
        secret_export = path in {
            "/api/v1/replica/file",
        }
        if secret_export or (
            management_path and request.method not in {"GET", "HEAD", "OPTIONS"}
        ):
            from tgdrive.settings.managed_settings import SettingsProblem

            raise SettingsProblem(
                "Configuration and management are read-only in the public demo.",
                code="DEMO_MODE_READ_ONLY",
                status=403,
            )
    runtime = _runtime(request)
    if (
        getattr(runtime, "archive_restore_restart_required", False)
        and request.method not in {"GET", "HEAD", "OPTIONS"}
        and request.url.path != "/api/logout"
    ):
        from tgdrive.settings.managed_settings import SettingsProblem

        raise SettingsProblem(
            "Database restore has paused this installation. Restart TGDrive "
            "through Docker or Coolify before making further changes.",
            code="DATABASE_RESTORE_RESTART_REQUIRED",
            status=409,
        )
    replica = getattr(runtime, "replica", None)
    if (
        request.method not in {"GET", "HEAD", "OPTIONS"}
        and not request.url.path.startswith("/api/v1/replica")
        and request.url.path != "/api/v1/start-new"
        and request.url.path
        not in {
            "/api/checkPassword",
            "/api/logout",
        }
        and not request.url.path.endswith("/cancel")
    ) and (
        getattr(runtime, "recovery_only", False)
        or (replica is not None and await asyncio.to_thread(lambda: replica.blocked))
    ):
        raise HTTPException(
            409, "Channel recovery has paused file changes. Open Storage & Backups."
        )
    service = getattr(runtime, "backup", None)
    if not getattr(service, "recovery_required", False):
        return
    path = request.url.path
    read_posts = {
        "/api/getDirectory",
        "/api/getFileInfoFromUrl",
        "/api/getTransferByRequest",
        "/api/getTransferProgress",
        "/api/logout",
    }
    if (
        request.method in {"GET", "HEAD", "OPTIONS"}
        or path in read_posts
        or path
        in {
            "/api/v1/replica/import",
            "/api/v1/start-new",
            "/api/v1/replica/recover",
            "/api/v1/replica/action",
        }
    ):
        return
    if path == "/api/cancelUpload" or path.endswith("/cancel"):
        return
    raise RecoveryConflict(
        "This installation needs recovery before changes are allowed. "
        "Preserve its local data and recover the latest Telegram checkpoint."
    )


Admin = Annotated[None, Depends(require_admin)]


def create_app(
    settings: Settings | None = None,
    *,
    runtime: Any | None = None,
) -> FastAPI:
    configure_logging(settings.log_level if settings is not None else "INFO")
    try:
        settings = settings or get_settings()
    except SettingsValidationError as error:
        fields = sorted({str(item["loc"][0]) for item in error.errors() if item["loc"]})
        detail = "Invalid TGDrive configuration: " + ", ".join(fields)
        logging.getLogger(__name__).error(
            "%s. Correct the private environment settings and redeploy.", detail
        )
        raise RuntimeError(detail) from None
    except DatabaseUnavailable as error:
        logging.getLogger(__name__).error("TGDrive startup rejected: %s", error)
        raise
    from tgdrive.replication.replica_activation import (
        ActivationError,
        effective_settings,
    )

    activation_unavailable = None
    try:
        settings = effective_settings(settings)
    except DatabaseUnavailable as error:
        logging.getLogger(__name__).error("TGDrive startup rejected: %s", error)
        raise
    except ActivationError as error:
        # Retain the actionable public error without retaining the decoded
        # private catalog and credentials through an exception traceback.
        activation_unavailable = error.with_traceback(None)
        activation_unavailable.__context__ = None
        logging.getLogger(__name__).warning(
            "Saved recovery activation needs review; opening owner recovery."
        )
    configure_logging(settings.log_level)
    app_runtime = runtime or Runtime(settings)
    from tgdrive.observability.owner_logs import OwnerLogs
    from tgdrive.observability.owner_logs_api import register_owner_logs

    runtime_logs: OwnerLogs | None = getattr(app_runtime, "owner_logs", None)
    logs = (
        runtime_logs
        if runtime_logs is not None
        else OwnerLogs(settings.resolved_data_dir)
    )
    if runtime_logs is None:
        # Development and test runtimes can supply their own transfer registry.
        registry = getattr(getattr(app_runtime, "transfers", None), "registry", None)
        if registry is not None:
            registry.owner_logs = logs
    if activation_unavailable:
        app_runtime._activation_unavailable = activation_unavailable
    owner_credential = (
        settings.admin_password_hash.get_secret_value()
        if settings.admin_password_hash
        else settings.admin_password.get_secret_value()
    )
    demo_credential = (
        settings.demo_admin_password_hash or settings.demo_admin_password
        if settings.demo_mode
        else None
    )
    stream_fair_key = secrets.token_bytes(32)
    sessions = SessionManager(
        credential_session_key(settings.session_key, owner_credential),
        settings.session_ttl_seconds,
        mongo_backend=getattr(app_runtime, "mongo", None),
        demo_admin_key=(
            demo_admin_session_key(
                settings.session_key, demo_credential.get_secret_value()
            )
            if demo_credential
            else None
        ),
    )
    password_hash = (
        settings.admin_password_hash.get_secret_value()
        if settings.admin_password_hash
        else PasswordHasher().hash(settings.admin_password.get_secret_value())
    )
    demo_password_hash = (
        settings.demo_admin_password_hash.get_secret_value()
        if settings.demo_admin_password_hash and demo_credential
        else (
            PasswordHasher().hash(demo_credential.get_secret_value())
            if demo_credential
            else None
        )
    )
    limiter = LoginLimiter()
    # Argon2 is deliberately expensive. Bound its memory/CPU use and keep it off
    # the HTTP event loop so a login does not stall streams and health checks.
    login_lock = asyncio.Lock()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        from tgdrive.observability.traffic import checkpoint_history, sample_performance

        @_journalled
        async def close(sampler, log_maintenance):
            async with AsyncExitStack() as cleanup:
                cleanup.push_async_callback(logs.flush)
                cleanup.push_async_callback(app_runtime.stop)
                if log_maintenance is not None:
                    log_maintenance.cancel()
                    cleanup.push_async_callback(
                        asyncio.gather, log_maintenance, return_exceptions=True
                    )
                cleanup.push_async_callback(_app.state.posters.close)
                cleanup.push_async_callback(_app.state.thumbnails.close)
                cleanup.push_async_callback(_app.state.thumbnail_rebuild.close)
                cleanup.push_async_callback(
                    asyncio.gather, *opened_tasks, return_exceptions=True
                )
                connection_manager = getattr(app_runtime, "connection_manager", None)
                if connection_manager is not None:
                    cleanup.push_async_callback(connection_manager.close)
                login_service = getattr(_app.state, "premium_login_service", None)
                if login_service is not None:
                    cleanup.push_async_callback(login_service.close)
                if sampler is not None:
                    sampler.cancel()
                    with suppress(asyncio.CancelledError):
                        await sampler
                    try:
                        await checkpoint_history(
                            _app.state.traffic,
                            app_runtime.pool,
                            _app.state.telemetry_history,
                            force=True,
                        )
                    except Exception:
                        logger.exception(
                            "Could not checkpoint performance history on shutdown"
                        )

        try:
            await _app.state.thumbnail_repair.start()
            await app_runtime.start()
            sampler = log_maintenance = None
            try:
                await _app.state.thumbnail_rebuild.restore()
                demo_store = app_runtime.store if settings.demo_mode else None
                if demo_store is not None:
                    await _journalled(asyncio.to_thread)(demo_store.ensure_demo_files)
                sampler = asyncio.create_task(
                    sample_performance(
                        _app.state.traffic,
                        app_runtime.pool,
                        history=_app.state.telemetry_history,
                    ),
                    name="tgdrive-performance-sampler",
                )
                log_maintenance = asyncio.create_task(
                    logs.maintain(), name="tgdrive-owner-logs-retention"
                )
                yield
            finally:
                await close(sampler, log_maintenance)
        finally:
            sessions.close()

    app = FastAPI(
        title="TGDrive",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.runtime = app_runtime
    app.state.sessions = sessions
    app.state.login_limiter = limiter
    register_owner_logs(app, logs)
    app.state.thumbnails = ThumbnailCache()
    app.state.posters = ThumbnailCache(max_image_bytes=MAX_POSTER_BYTES)
    from tgdrive.media.generated_thumbnails import CachedThumbnailRepair

    def remaining_staging_bytes():
        pool = getattr(app.state.runtime, "pool", None)
        remaining = getattr(pool, "remaining_staging_bytes", None)
        return remaining() if remaining else 0

    app.state.thumbnail_repair = CachedThumbnailRepair(
        settings.resolved_cache_dir / "thumbnails",
        storage_settings=settings,
        remaining_staging_bytes=remaining_staging_bytes,
    )
    from tgdrive.media.thumbnail_rebuild import register_thumbnail_routes

    register_thumbnail_routes(app, settings, require_admin)
    starts = TransferStarts(ttl_seconds=settings.transfer_ttl_seconds)
    app.state.transfer_starts = starts
    from tgdrive.recovery.start_new import register_start_new_route

    register_start_new_route(app, settings, require_admin, password_hash)
    from tgdrive.web.video_progress import register_video_progress_routes

    register_video_progress_routes(app, require_admin=require_admin, get_store=_store)
    from tgdrive.web.pdf_progress import register_pdf_progress_routes

    register_pdf_progress_routes(app, require_admin=require_admin, get_store=_store)

    @app.exception_handler(DatabaseUnavailable)
    async def database_unavailable(_request: Request, _error: Exception):
        return JSONResponse(
            {
                "detail": "MongoDB is unavailable. Check its connection and retry.",
                "code": "DATABASE_UNAVAILABLE",
            },
            status_code=503,
        )

    from pymongo.errors import PyMongoError

    app.add_exception_handler(PyMongoError, database_unavailable)

    @app.exception_handler(RecoveryConflict)
    async def recovery_conflict(
        _request: Request, exc: RecoveryConflict
    ) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=409)

    @app.exception_handler(BackupPending)
    async def checkpoint_pending(_request: Request, exc: BackupPending) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=409)

    @app.exception_handler(DriveError)
    async def drive_error_handler(_request: Request, exc: DriveError) -> JSONResponse:
        if isinstance(exc, DuplicateNameError):
            code = 409
        elif isinstance(
            exc,
            (NotFoundError, NotDirectoryError, NotFileError, TrashedItemError),
        ):
            code = 404
        elif isinstance(
            exc,
            (DriveValidationError, InvalidPathError, RootMutationError),
        ):
            code = 400
        else:
            code = 500
            logger.error(
                "Unexpected drive error type: %s",
                type(exc).__name__,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
        return _json_error(str(exc), code)

    @app.exception_handler(TelegramConnectionError)
    async def telegram_connection_error(
        _request: Request, exc: TelegramConnectionError
    ) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=503)

    @app.exception_handler(ClientPoolNotRunning)
    @app.exception_handler(NoClientAvailable)
    async def telegram_unavailable(_request: Request, _exc: Exception) -> JSONResponse:
        if getattr(_exc, "code", None) == "TELEGRAM_QUEUE_FULL":
            return JSONResponse(
                {
                    "detail": "Telegram is busy and its waiting queue is full. "
                    "Retry shortly.",
                    "code": "TELEGRAM_QUEUE_FULL",
                },
                status_code=503,
                headers={"Retry-After": str(getattr(_exc, "retry_after", 1))},
            )
        return _json_error(
            "No usable Telegram account is connected. Open Connections and Refresh "
            "to check bot tokens, Premium sessions and storage-channel permissions. "
            "Restore the connection, then retry.",
            503,
        )

    from tgdrive.transfers.staging import StorageUnavailable

    @app.exception_handler(StorageUnavailable)
    async def staging_error_handler(_request: Request, exc: StorageUnavailable):
        return _json_error(str(exc), exc.status)

    @app.exception_handler(RemoteError)
    async def remote_error_handler(_request: Request, exc: RemoteError) -> JSONResponse:
        if isinstance(exc, RemoteTooLarge):
            code = 413
        elif isinstance(exc, UnsafeRemoteURL):
            code = 400
        else:
            code = 502
        return _json_error(str(exc), code)

    from tgdrive.transfers.torrent import TorrentError
    from tgdrive.transfers.torrent import available as torrent_available

    @app.exception_handler(TorrentError)
    async def torrent_error_handler(
        _request: Request, exc: TorrentError
    ) -> JSONResponse:
        return _json_error(str(exc), 400 if torrent_available() else 503)

    @app.exception_handler(TransferNotFound)
    @app.exception_handler(RequestIdNotFound)
    async def transfer_not_found_handler(
        _request: Request, _exc: TransferNotFound
    ) -> JSONResponse:
        return _json_error("Transfer not found", 404)

    @app.exception_handler(RequestIdConflict)
    @app.exception_handler(RequestIdCancelled)
    async def transfer_start_conflict(
        _request: Request, exc: RequestIdConflict | RequestIdCancelled
    ) -> JSONResponse:
        return _json_error(str(exc), 409)

    @app.exception_handler(RequestCapacityError)
    async def transfer_capacity_error(
        _request: Request, exc: RequestCapacityError
    ) -> JSONResponse:
        return _json_error(str(exc), 503)

    @app.exception_handler(RequestValidationError)
    async def request_validation_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # SecretStr values stay hidden; avoid echoing rejected input as well.
        message = "; ".join(error["msg"] for error in exc.errors())
        return _json_error(message or "Invalid request", 422)

    @app.get("/embed")
    @app.get("/")
    async def home_page() -> Response:
        index = WEBSITE_DIR / "dist" / "index.html"
        if index.exists():
            return FileResponse(index, headers={"Cache-Control": "no-store"})
        return HTMLResponse(
            "<!doctype html><html lang='en'><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>TGDrive setup</title>"
            "<link rel='icon' type='image/svg+xml' href='/static/brand/favicon.svg'>"
            "<main><p><img src='/static/brand/tgdrive-logo.svg' "
            "width='251' height='50' alt='TGDrive'></p>"
            "<h1>Build the TGDrive interface</h1>"
            "<p>In the website folder, run <code>npm ci</code>, then "
            "<code>npm run build</code>, and restart TGDrive.</p></main></html>",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/stream")
    async def video_player(
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
    ) -> FileResponse:
        # Authorization happens when the native player requests /file.
        del path, auth
        return FileResponse(
            (
                WEBSITE_DIR / "dist" / "VideoPlayer.html"
                if (WEBSITE_DIR / "dist" / "VideoPlayer.html").exists()
                else WEBSITE_DIR / "public" / "VideoPlayer.html"
            ),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/health/live")
    async def health_live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    @app.get("/healthz")
    async def health_ready(request: Request) -> JSONResponse:
        current_runtime = _runtime(request)
        state = await asyncio.to_thread(admission_status, current_runtime)
        if state == "recovery":
            # Keep the owner recovery UI reachable through container health checks.
            return JSONResponse(
                status_code=200 if request.scope["route"].path == "/healthz" else 503,
                content={"status": state},
            )
        ready = state == "ok" and bool(getattr(current_runtime, "ready", False))
        pool_health = getattr(getattr(current_runtime, "pool", None), "health", None)
        if ready and callable(pool_health):
            pending_health = pool_health()
            if inspect.isawaitable(pending_health):
                health = await pending_health
                ready = bool(getattr(health, "ready", False))
            else:
                ready = False
        return JSONResponse(
            status_code=200 if ready else 503,
            content={"status": "ok" if ready else "not ready"},
        )

    @app.get("/api/config")
    async def public_config(request: Request, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        access = session_access(request)
        return {
            "status": "ok",
            "max_file_size": await current_upload_limit(
                settings, getattr(_runtime(request), "pool", None)
            ),
            "timezone": settings.timezone,
            "demo_mode": settings.demo_mode,
            "demo_read_only": access["demo_read_only"],
            "demo_admin": access["demo_admin"],
            "recovery_only": bool(getattr(_runtime(request), "recovery_only", False)),
        }

    @app.post("/api/checkPassword")
    async def check_password(payload: LoginRequest, request: Request) -> JSONResponse:
        client_key = request.client.host if request.client else "unknown"
        decision = limiter.check(client_key)
        if not decision.allowed:
            logger.warning(
                "Owner login blocked after repeated failures; retry in %s s",
                decision.retry_after,
            )
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": str(decision.retry_after)},
                content={
                    "status": "Too many login attempts",
                    "detail": "Too many login attempts",
                },
            )
        expected = password_hash
        if login_lock.locked():
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": "1"},
                content={
                    "status": "Login busy; retry shortly",
                    "detail": "Login busy; retry shortly",
                    "code": "LOGIN_BUSY",
                },
            )
        async with login_lock:
            valid = await asyncio.to_thread(verify_password, payload.password, expected)
            demo_admin = False
            if not valid and demo_password_hash is not None:
                demo_admin = await asyncio.to_thread(
                    verify_password, payload.password, demo_password_hash
                )
                valid = demo_admin
        if not valid:
            limiter.failure(client_key)
            # No address: proxies make it meaningless and it is personal data.
            logger.warning("Owner login failed: wrong password")
            return _json_error("Invalid password", 401)
        limiter.success(client_key)
        logger.info("Owner signed in%s", " (demo administrator)" if demo_admin else "")
        response = JSONResponse({"status": "ok"})
        response.set_cookie(
            SESSION_COOKIE,
            await asyncio.to_thread(sessions.create, demo_admin=demo_admin),
            max_age=settings.session_ttl_seconds,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="strict",
            path="/",
        )
        return response

    @app.post("/api/logout")
    async def logout(request: Request) -> JSONResponse:
        # Invalid cookies must not turn this public route into database work.
        if _is_admin(request):
            await asyncio.to_thread(sessions.revoke, request.cookies[SESSION_COOKIE])
        response = JSONResponse({"status": "ok"})
        response.delete_cookie(
            SESSION_COOKIE,
            secure=settings.cookie_secure,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return response

    @app.post("/api/getDirectory")
    async def get_directory(
        payload: DirectoryRequest, request: Request
    ) -> JSONResponse:
        requested = payload.path
        if _is_admin(request) or not requested.startswith("/share_"):
            await require_admin(request)
        store = _store(request)

        def read_directory():
            auth_home_path: str | None = None
            if requested == "/trash":
                data: dict[str, Any] = {"contents": store.list_trash()}
            elif requested.startswith("/search_"):
                query = requested.removeprefix("/search_")
                page = store.search_page(query, limit=500)
                data = {
                    "contents": {row["id"]: row for row in page["items"]},
                    "search": {
                        key: value for key, value in page.items() if key != "items"
                    },
                }
            elif requested.startswith("/share_"):
                if getattr(
                    getattr(_runtime(request), "backup", None),
                    "recovery_required",
                    False,
                ):
                    raise RecoveryConflict(
                        "Shared access is paused until recovery completes"
                    )
                real_path = "/" + requested.removeprefix("/share_").lstrip("/")
                if real_path != "/":
                    real_path = store.resolve_id(
                        real_path.rstrip("/").rsplit("/", 1)[-1]
                    )
                auth_home_path = store.authorize_directory(
                    real_path,
                    payload.auth or "",
                    share_unlock=share_unlock(request, settings, payload.auth),
                )
                if auth_home_path is None:
                    raise HTTPException(status_code=403, detail="Invalid share link")
                data = store.get_directory(real_path)
                # Never reveal folder names above the shared folder.
                home = auth_home_path.rstrip("/").rsplit("/", 1)[-1] or ROOT_ID
                trail = data.get("breadcrumbs", [])
                ids = [crumb["id"] for crumb in trail]
                data["breadcrumbs"] = trail[ids.index(home) :] if home in ids else []
                for item in data.get("contents", {}).values():
                    item.pop("starred", None)
            else:
                data = store.get_directory(requested)
            if settings.demo_mode:
                annotate(data)
            return JSONResponse(
                {
                    "status": "ok",
                    "data": data,
                    "auth_home_path": auth_home_path,
                }
            )

        return await asyncio.to_thread(read_directory)

    @app.post("/api/createNewFolder")
    async def create_folder(
        payload: FolderCreateRequest,
        request: Request,
        _admin: Admin,
    ) -> dict[str, str]:
        check_path(_store(request), payload.path)
        await asyncio.to_thread(
            _store(request).create_folder, payload.path, payload.name
        )
        return {"status": "ok"}

    @app.post("/api/renameFileFolder")
    async def rename_item(
        payload: RenameRequest,
        request: Request,
        _admin: Admin,
    ) -> dict[str, str]:
        check_path(_store(request), payload.path, descendants=True)
        await asyncio.to_thread(_store(request).rename, payload.path, payload.name)
        return {"status": "ok"}

    @app.post("/api/trashFileFolder")
    async def trash_item(
        payload: TrashRequest,
        request: Request,
        _admin: Admin,
    ) -> dict[str, str]:
        check_path(_store(request), payload.path, descendants=True)
        await asyncio.to_thread(
            _store(request).set_trashed, payload.path, payload.trash
        )
        return {"status": "ok"}

    @app.post("/api/deleteFileFolder")
    async def delete_item(
        payload: ItemPathRequest,
        request: Request,
        _admin: Admin,
    ) -> JSONResponse:
        store = _store(request)
        check_path(store, payload.path, descendants=True)
        manager = _transfers(request)
        try:
            await asyncio.to_thread(store.validate_deletion, payload.path)
        except NotFoundError, RootMutationError, TrashedItemError:
            raise HTTPException(
                status_code=409,
                detail="Item must be in trash before permanent deletion",
            ) from None
        record = await manager.start_deletion(payload.path)
        return JSONResponse({"status": "ok", "id": record.id}, status_code=202)

    async def create_share(
        payload: ItemPathRequest,
        request: Request,
        expected_type: str,
    ) -> dict[str, str]:
        store = _store(request)
        check_path(store, payload.path, descendants=True)
        await asyncio.to_thread(
            store.get_directory if expected_type == "folder" else store.get_file,
            payload.path,
        )
        from tgdrive.web.share_links import token_factory

        token = await asyncio.to_thread(
            store.create_share,
            payload.path,
            token_factory=token_factory(settings),
        )
        return {"status": "ok", "auth": token}

    @app.post("/api/getFolderShareAuth")
    async def folder_share(
        payload: ItemPathRequest,
        request: Request,
        _admin: Admin,
    ) -> dict[str, str]:
        return await create_share(payload, request, "folder")

    @app.post("/api/getFileShareAuth")
    async def file_share(
        payload: ItemPathRequest,
        request: Request,
        _admin: Admin,
    ) -> dict[str, str]:
        return await create_share(payload, request, "file")

    @app.post("/api/upload")
    async def upload_file(
        request: Request,
        _admin: Admin,
        file: Annotated[UploadFile, File()],
        path: Annotated[str, Form(min_length=1)],
        client_request_id: Annotated[
            str | None,
            Form(min_length=16, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"),
        ] = None,
    ) -> JSONResponse:
        check_path(_store(request), path)
        manager = _transfers(request)
        entry: TransferStart | None = None
        if client_request_id:
            entry, created = starts.claim(
                client_request_id,
                ("local", path, file.filename or "", str(file.size)),
            )
            if not created:
                await file.close()
                snapshot = entry.snapshot()
                return JSONResponse(
                    {"status": "ok", "id": snapshot["id"], "data": snapshot}
                )

        async def bind_created(record: TransferRecord) -> None:
            if entry is not None and starts.bind(entry, record):
                await manager.registry.cancel(record.id)

        try:
            record = await manager.receive_browser_upload(
                file,
                path,
                is_disconnected=request.is_disconnected,
                on_created=bind_created,
            )
        except TransferTooLarge as exc:
            if entry:
                starts.fail(entry, str(exc))
            return _json_error(str(exc), 413)
        except TransferEmptyFile as exc:
            if entry:
                starts.fail(entry, str(exc))
            return _json_error(str(exc), 422)
        except TransferCancelled as exc:
            if entry:
                starts.cancel(entry.request_id)
            return _json_error(str(exc), 409)
        except Exception as exc:
            if entry:
                starts.fail(entry, str(exc) or type(exc).__name__)
            raise
        if entry and entry.record is None:
            await bind_created(record)
        return JSONResponse({"status": "ok", "id": record.id})

    @app.post("/api/getFileInfoFromUrl")
    async def inspect_remote(
        payload: RemoteInspectRequest,
        request: Request,
        _admin: Admin,
    ) -> dict[str, Any]:
        info = await _transfers(request).inspect_remote(str(payload.url))
        return {
            "status": "ok",
            "data": {
                "file_name": info.filename,
                "file_size": info.size if info.size is not None else -1,
                "content_type": info.content_type,
            },
        }

    @app.post("/api/startFileDownloadFromUrl")
    async def start_remote(
        payload: RemoteStartRequest,
        request: Request,
        _admin: Admin,
    ) -> dict[str, Any]:
        check_path(_store(request), payload.path)
        entry: TransferStart | None = None
        if payload.client_request_id:
            entry, created = starts.claim(
                payload.client_request_id,
                (
                    "remote",
                    payload.path,
                    str(payload.url),
                    payload.filename or "",
                    str(payload.single_threaded),
                ),
            )
            if not created:
                snapshot = entry.snapshot()
                return {"status": "ok", "id": snapshot["id"], "data": snapshot}
        try:
            manager = _transfers(request)
            # Source DNS, headers and size admission belong to the cancellable
            # server job. Return its identity without waiting on an external host.
            record = await manager.start_remote(
                url=str(payload.url),
                destination=payload.path,
                filename=payload.filename,
                single_threaded=payload.single_threaded,
            )
        except Exception as exc:
            if entry:
                starts.fail(entry, str(exc) or type(exc).__name__)
            raise
        if entry and starts.bind(entry, record):
            await manager.cancel_job(record.id)
        return {"status": "ok", "id": record.id}

    @app.post("/api/startTorrentDownload")
    async def start_torrent(
        payload: TorrentStartRequest,
        request: Request,
        _admin: Admin,
    ) -> dict[str, Any]:
        check_path(_store(request), payload.path)
        entry: TransferStart | None = None
        if payload.client_request_id:
            entry, created = starts.claim(
                payload.client_request_id,
                ("torrent", payload.path, payload.url, str(payload.select_files)),
            )
            if not created:
                snapshot = entry.snapshot()
                return {"status": "ok", "id": snapshot["id"], "data": snapshot}
        try:
            manager = _transfers(request)
            record = await manager.start_torrent(
                source=payload.url,
                destination=payload.path,
                select_files=payload.select_files,
            )
        except Exception as exc:
            if entry:
                starts.fail(entry, str(exc) or type(exc).__name__)
            raise
        if entry and starts.bind(entry, record):
            await manager.cancel_job(record.id)
        return {"status": "ok", "id": record.id}

    @app.post("/api/getTransferByRequest")
    async def transfer_by_request(
        payload: TransferLookupRequest, request: Request, _admin: Admin
    ) -> dict[str, Any]:
        del request
        snapshot = starts.get(payload.client_request_id).snapshot()
        return {"status": "ok", "id": snapshot["id"], "data": snapshot}

    @app.post("/api/getTransferProgress")
    async def transfer_progress(
        payload: TransferRequest,
        request: Request,
        _admin: Admin,
    ) -> dict[str, Any]:
        record = _transfers(request).registry.get(payload.id)
        return {"status": "ok", "data": record.as_dict()}

    @app.post("/api/cancelUpload")
    async def cancel_transfer(
        payload: TransferCancelRequest,
        request: Request,
        _admin: Admin,
    ) -> dict[str, Any]:
        manager = _transfers(request)
        cancel = getattr(manager, "cancel_job", manager.registry.cancel)
        if payload.client_request_id:
            try:
                existing = starts.get(payload.client_request_id)
            except RequestIdNotFound:
                existing = None
            # Refuse a committed upload before setting any cancellation intent.
            if existing is not None and existing.record is not None:
                check_transfer(_store(request), existing.record)
                await cancel(existing.record.id)
            entry = starts.cancel(payload.client_request_id)
            snapshot = entry.snapshot()
        else:
            assert payload.id is not None
            check_transfer(_store(request), manager.registry.get(payload.id))
            snapshot = (await cancel(payload.id)).as_dict()
        return {"status": "ok", "id": snapshot["id"], "data": snapshot}

    # Recent: at most one write per file per this many seconds, so a long video
    # (many range requests) costs one database write.
    opened_at: dict[str, float] = {}
    opened_pending: dict[str, MongoStore] = {}
    opened_tasks: set[asyncio.Task] = set()

    async def write_opened():
        while opened_pending:
            item_id, store = next(iter(opened_pending.items()))
            try:
                await asyncio.to_thread(store.mark_opened, item_id)
            except Exception:
                logger.debug("Could not record a file open", exc_info=True)
            else:
                opened_at[item_id] = time.monotonic()
                if len(opened_at) > 10_000:
                    opened_at.pop(next(iter(opened_at)))
            finally:
                opened_pending.pop(item_id, None)

    def record_opened(store, item_id):
        now = time.monotonic()
        if (
            item_id in opened_pending
            or len(opened_pending) >= 128
            or now - opened_at.get(item_id, -1e9) < RECENT_WRITE_SECONDS
        ):
            return
        opened_pending[item_id] = store
        if not any(not task.done() for task in opened_tasks):
            task = asyncio.create_task(write_opened(), name="record-file-open")
            opened_tasks.add(task)
            task.add_done_callback(opened_tasks.discard)

    def authorized_file(
        request: Request, path: str, auth: str | None
    ) -> tuple[str, dict[str, Any]]:
        store = _store(request)
        if getattr(
            getattr(_runtime(request), "backup", None), "recovery_required", False
        ):
            raise RecoveryConflict(
                "File access is paused until this installation is recovered. "
                "Preserve local data and recover the latest Telegram checkpoint."
            )
        from tgdrive.storage.mongo_store import ShareDenied

        shared = auth is not None or not _is_admin(request)
        if path != "/":
            path = "/" + path.rstrip("/").rsplit("/", 1)[-1]
        try:
            data = store.get_file(
                path,
                share_token=(auth or "") if shared else None,
                share_unlock=share_unlock(request, settings, auth),
            )
        except ShareDenied, DriveError:
            if shared:
                raise HTTPException(
                    status_code=403, detail="Invalid share link"
                ) from None
            raise
        fair_scope = request.scope.get("tgdrive.media_fair_scope")
        if fair_scope is not None:
            token = request.cookies.get(SESSION_COOKIE)
            nonce = None
            if token:
                with suppress(InvalidSession):
                    nonce = sessions.verify(token).get("nonce")
            identity = (
                ("session", nonce)
                if nonce is not None
                else ("share", auth)
                if auth is not None
                else None
            )
            if identity is not None:
                content = (identity, data["id"], data["message_id"], data["size"])
                fair_scope.group = hmac.new(
                    stream_fair_key, repr(content).encode(), hashlib.sha256
                ).hexdigest()
        path = data["path"].rstrip("/") + "/" + data["id"]
        return path, data

    def stored_file_identity(
        data: dict[str, Any],
    ) -> tuple[int, int, list[dict[str, Any]] | None]:
        return data["message_id"], data["size"], data.get("parts")

    def buffered_access_check(
        request: Request,
        path: str,
        auth: str | None,
        file_data: dict[str, Any] | None = None,
        *,
        source_identity: Callable[[dict[str, Any]], object] = stored_file_identity,
        changed_detail: str = "File changed; refresh the directory",
    ) -> Callable[[], Awaitable[None]]:
        expected = source_identity(file_data) if file_data is not None else None

        async def recheck() -> None:
            _, current = await asyncio.to_thread(authorized_file, request, path, auth)
            if expected is not None and source_identity(current) != expected:
                raise HTTPException(409, changed_detail)

        return recheck

    def image_load_scope(
        request: Request, file_id: str, auth: str | None
    ) -> tuple[str, bytes]:
        credentials = (
            (request.cookies.get(SESSION_COOKIE),)
            if auth is None
            else (auth, request.cookies.get(unlock_cookie_name(auth)))
        )
        return file_id, hmac.digest(
            stream_fair_key, repr(credentials).encode(), "sha256"
        )

    from tgdrive.media.compatible_playback import register_compatibility_routes

    register_compatibility_routes(app, settings, _runtime, authorized_file)

    @app.get("/api/v1/embed")
    async def embed_file(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str, Query(min_length=1, max_length=512)],
    ) -> dict[str, Any]:
        _, data = await asyncio.to_thread(authorized_file, request, path, auth)
        return {
            key: data[key] for key in ("id", "name", "type", "size", "upload_date")
        } | {"path": ""}

    @app.get("/api/v1/preview")
    async def file_preview(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
    ) -> dict[str, Any]:
        path, file_data = await asyncio.to_thread(authorized_file, request, path, auth)
        if auth is None:
            record_opened(_store(request), file_data["id"])
        recheck = buffered_access_check(request, path, auth)
        try:
            result = await describe_preview(
                pool=_runtime(request).pool,
                channel_id=settings.storage_channel,
                message_id=file_data["message_id"],
                parts=file_data.get("parts"),
                file_name=file_data["name"],
                size=file_data["size"],
                path=path,
                auth=auth,
            )
        except TelegramFileNotFound as exc:
            await recheck()
            raise HTTPException(404, exc.public_detail) from exc
        await recheck()
        return result

    @app.get("/api/v1/books")
    async def zip_preview(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
        entry: Annotated[str | None, Query(min_length=1, max_length=1024)] = None,
    ) -> Response:
        from tgdrive.media.archive_preview import ArchivePreviewCache, parse_archive
        from tgdrive.media.file_range import read_range

        path, data = await asyncio.to_thread(authorized_file, request, path, auth)
        if auth is None:
            record_opened(_store(request), data["id"])
        cache = getattr(app.state, "zip_cache", None)
        if cache is None:
            cache = app.state.zip_cache = ArchivePreviewCache()
        key = cache.key(data, entry)
        pending = getattr(app.state, "zip_requests", 0)
        if pending >= 16:
            raise HTTPException(
                503,
                "The ZIP preview is busy. Try again shortly.",
                headers={"Retry-After": "2"},
            )
        semaphore = getattr(app.state, "zip_slots", None)
        if semaphore is None:
            semaphore = app.state.zip_slots = asyncio.Semaphore(2)
        authorize = buffered_access_check(
            request,
            path,
            auth,
            data,
            changed_detail="The stored ZIP changed. Reopen it.",
        )
        app.state.zip_requests = pending + 1
        acquired = False

        async def fetch(start, count):
            return await read_range(
                _runtime(request).pool,
                settings.storage_channel,
                data,
                start,
                count,
                authorize,
            )

        def response(payload):
            content, etag = payload
            headers = {
                "Cache-Control": "private, no-cache",
                "Vary": "Cookie",
                "ETag": etag,
                "X-Content-Type-Options": "nosniff",
            }
            if etag in [
                value.strip()
                for value in request.headers.get("if-none-match", "").split(",")
            ]:
                return Response(status_code=304, headers=headers)
            return Response(content, media_type="application/json", headers=headers)

        try:
            # Waiters hold only descriptors; no parser slot or page buffer.
            async with asyncio.timeout(55), cache.hold(key):
                await authorize()
                cached = cache.get(key)
                if cached is not None:
                    return response(cached)
                try:
                    await asyncio.wait_for(semaphore.acquire(), timeout=10)
                    acquired = True
                except TimeoutError as exc:
                    raise HTTPException(
                        503,
                        "The ZIP preview is busy. Try again shortly.",
                        headers={"Retry-After": "2"},
                    ) from exc
                await authorize()
                try:
                    result = await parse_archive(data, fetch, entry)
                except HTTPException, TelegramFileNotFound:
                    await authorize()
                    raise
                await authorize()
                return response(cache.put(key, result))
        except TimeoutError as exc:
            raise HTTPException(
                503,
                "The ZIP preview is busy. Try again shortly.",
                headers={"Retry-After": "2"},
            ) from exc
        finally:
            if acquired:
                semaphore.release()
            app.state.zip_requests -= 1

    @app.get("/api/v1/thumbnail")
    async def file_thumbnail(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
    ) -> Response:
        path, file_data = await asyncio.to_thread(authorized_file, request, path, auth)
        # A verified poster can supply a small cover without reading the video.
        headers = {"Cache-Control": "private, no-cache", "Vary": "Cookie"}

        def file_identity(data):
            return (
                data["message_id"],
                data["size"],
                tuple(
                    (part["message_id"], part["offset"], part["size"], part["sha256"])
                    for part in data.get("parts") or []
                ),
                poster_identity(data),
            )

        identity = file_identity(file_data)
        key = (settings.storage_channel, *identity)
        pool = _runtime(request).pool
        cache = getattr(pool, "_media_read_cache", None)
        source = {
            "channel_id": settings.storage_channel,
            "message_id": file_data["message_id"],
            "size": file_data["size"],
            "parts": file_data.get("parts"),
        }
        version = cache.cached_source_version(**source) if cache is not None else None

        recheck = buffered_access_check(
            request, path, auth, file_data, source_identity=file_identity
        )

        async def load_cover():
            from tgdrive.media.generated_thumbnails import _owned_disk_call, read, save
            from tgdrive.media.media_reader import media_capacity_options
            from tgdrive.media.thumbnails import Thumbnail

            content = await asyncio.to_thread(
                read,
                settings.resolved_cache_dir / "thumbnails",
                settings.storage_channel,
                file_data["message_id"],
                version=poster_identity(file_data),
            )
            if content:
                return Thumbnail(content, "image/jpeg")
            provider_error = None
            if file_data.get("poster") is not None:
                try:
                    image = await load_poster(
                        pool=pool,
                        channel_id=settings.storage_channel,
                        poster=file_data["poster"],
                        directory=settings.resolved_cache_dir / "posters",
                        authorize=recheck,
                        name=file_data["name"],
                    )
                    if image is not None:
                        content = await app.state.thumbnail_repair.render_image(
                            image.content, authorize=recheck
                        )
                        if content:
                            await recheck()
                            await _owned_disk_call(
                                save,
                                settings.resolved_cache_dir / "thumbnails",
                                settings.storage_channel,
                                file_data["message_id"],
                                content,
                                version=poster_identity(file_data),
                                **media_capacity_options(app.state.runtime.pool),
                            )
                            await recheck()
                            return Thumbnail(content, "image/jpeg")
                except ThumbnailBusy as exc:
                    provider_error = exc
                # Preserve older upload/native covers as a fallback, separately
                # from a cover verified against this exact poster identity.
                content = await asyncio.to_thread(
                    read,
                    settings.resolved_cache_dir / "thumbnails",
                    settings.storage_channel,
                    file_data["message_id"],
                )
                if content:
                    return Thumbnail(content, "image/jpeg")
            try:
                provider = await load_thumbnail(
                    pool=pool,
                    channel_id=settings.storage_channel,
                    message_id=file_data["message_id"],
                )
                if provider is not None:
                    return provider
            except ThumbnailBusy as exc:
                provider_error = exc
            if cache is not None:
                content = await app.state.thumbnail_repair.get(
                    cache,
                    source=source,
                    name=file_data["name"],
                    version=version,
                    authorize=recheck,
                )
                if content:
                    return Thumbnail(content, "image/jpeg")
            if provider_error is not None:
                raise provider_error
            return None

        try:
            thumbnail = await app.state.thumbnails.get(
                key,
                load_cover,
                load_scope=image_load_scope(request, file_data["id"], auth),
                missing_revision=version.data_revision if version is not None else None,
            )
        except ThumbnailBusy:
            await recheck()
            return JSONResponse(
                {
                    "code": "THUMBNAIL_BUSY",
                    "detail": "Thumbnail temporarily unavailable",
                },
                status_code=503,
                headers={**headers, "Retry-After": "5"},
            )
        # Even a cache hit or conditional 304 must pass today's share/session
        # authorization. Nothing in the payload cache grants access to a file.
        await recheck()
        if thumbnail is None:
            # Optional derivative absence is a successful icon fallback, not a
            # missing original. Keep real authorization/file failures distinct.
            return Response(status_code=204, headers=headers)
        headers["ETag"] = thumbnail.etag
        if _not_modified(request, thumbnail.etag):
            return Response(status_code=304, headers=headers)
        return Response(
            thumbnail.content, media_type=thumbnail.media_type, headers=headers
        )

    @app.get("/api/v1/poster")
    async def file_poster(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
    ) -> Response:
        path, file_data = await asyncio.to_thread(authorized_file, request, path, auth)
        headers = {"Cache-Control": "private, no-cache", "Vary": "Cookie"}

        def poster_source(data: dict[str, Any]):
            return stored_file_identity(data), data.get("poster")

        authorize = buffered_access_check(
            request, path, auth, file_data, source_identity=poster_source
        )
        poster = file_data.get("poster")
        if poster is None:
            await authorize()
            return Response(status_code=204, headers=headers)
        key = (
            settings.storage_channel,
            poster["message_id"],
            poster["size"],
            poster["sha256"],
            poster.get("document_id"),
        )

        async def load():
            return await load_poster(
                pool=_runtime(request).pool,
                channel_id=settings.storage_channel,
                poster=poster,
                directory=settings.resolved_cache_dir / "posters",
                authorize=authorize,
                name=file_data["name"],
            )

        try:
            image = await app.state.posters.get(
                key, load, load_scope=image_load_scope(request, file_data["id"], auth)
            )
        except ThumbnailBusy:
            await authorize()
            return JSONResponse(
                {"code": "POSTER_BUSY", "detail": "Poster temporarily unavailable"},
                status_code=503,
                headers={**headers, "Retry-After": "5"},
            )
        await authorize()
        if image is None:
            return Response(status_code=204, headers=headers)
        headers["ETag"] = image.etag
        if _not_modified(request, image.etag):
            return Response(status_code=304, headers=headers)
        return Response(image.content, media_type="image/jpeg", headers=headers)

    @app.get("/api/v1/media")
    async def file_media(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
    ) -> dict[str, Any]:
        path, file_data = await asyncio.to_thread(authorized_file, request, path, auth)
        if auth is None:
            record_opened(_store(request), file_data["id"])
        recheck = buffered_access_check(request, path, auth)
        try:
            result = await describe_media(
                pool=_runtime(request).pool,
                channel_id=settings.storage_channel,
                message_id=file_data["message_id"],
                parts=file_data.get("parts"),
                file_name=file_data["name"],
                size=file_data["size"],
            )
        except TelegramFileNotFound as exc:
            await recheck()
            raise HTTPException(404, exc.public_detail) from exc
        await recheck()
        return result

    @app.api_route("/file", methods=["GET", "HEAD"])
    async def download_file(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        auth: Annotated[str | None, Query(max_length=512)] = None,
        download: bool = False,
        preview: bool = False,
        quality: Annotated[str | None, Query(max_length=128)] = None,
        request_id: Annotated[
            str | None, Query(max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
        ] = None,
    ) -> Response:
        path, file_data = await asyncio.to_thread(authorized_file, request, path, auth)
        if request.method == "GET":
            mime = (
                mimetypes.guess_type(file_data["name"])[0] or "application/octet-stream"
            )
            if download:
                kind = "download_requests"
            elif _is_playback_request(
                request, mime, download=download, preview=preview
            ):
                kind = "playback_requests"
            else:
                kind = "unknown_file_requests"
            request.app.state.traffic.classify(request.scope, kind)
        if auth is None and request.method == "GET":
            record_opened(_store(request), file_data["id"])

        pool = _runtime(request).pool
        progress = None
        if request_id and request.method == "GET":
            requests = getattr(pool, "_request_files", None)
            if requests is None:
                requests = {}
                try:
                    pool._request_files = requests
                except AttributeError:
                    requests = None
            if requests is not None:
                progress = requests[request_id] = dict(
                    file=(
                        settings.storage_channel,
                        file_data["message_id"],
                        file_data["size"],
                    ),
                    phase="checking_file",
                    code=None,
                    retry_at=None,
                )
                while len(requests) > 4096:
                    requests.pop(next(iter(requests)))

        async def authorize():
            _, current = await asyncio.to_thread(authorized_file, request, path, auth)
            if any(
                current.get(key) != file_data.get(key)
                for key in ("message_id", "size", "parts")
            ):
                raise HTTPException(
                    409, "The stored file changed. Restart the download."
                )

        if request.method == "HEAD" and quality is None:
            from tgdrive.media.ranges import (
                RangeNotSatisfiable,
                parse_byte_range,
            )
            from tgdrive.media.streaming import (
                _content_disposition,
                _request_range,
                media_etag,
            )

            total = file_data["size"]
            tag = media_etag(
                settings.storage_channel,
                file_data["message_id"],
                total,
                parts=file_data.get("parts"),
            )
            mime = (
                mimetypes.guess_type(file_data["name"])[0] or "application/octet-stream"
            )
            headers = {
                "Accept-Ranges": "bytes",
                "Content-Encoding": "identity",
                "ETag": tag,
                "Cache-Control": "private, no-store, no-transform",
                "Content-Disposition": _content_disposition(
                    file_data["name"], mime, download=download, preview=preview
                ),
            }
            if _not_modified(request, tag):
                return Response(status_code=304, headers=headers)
            try:
                selected = parse_byte_range(_request_range(request, tag), total)
            except RangeNotSatisfiable as exc:
                return Response(
                    status_code=416,
                    headers=headers | {"Content-Range": exc.content_range},
                )
            headers["Content-Length"] = str(selected.length)
            if selected.content_range:
                headers["Content-Range"] = selected.content_range
            return Response(
                status_code=206 if selected.is_partial else 200,
                headers=headers,
                media_type=mime,
            )
        try:
            response = await stream_telegram_file(
                pool=_runtime(request).pool,
                channel_id=settings.storage_channel,
                message_id=file_data["message_id"],
                parts=file_data.get("parts"),
                file_name=file_data["name"],
                expected_size=file_data["size"],
                request=request,
                download=download,
                preview=preview,
                quality=quality,
                authorize=authorize,
                request_id=request_id,
                request_status=progress,
            )
            if progress is not None and progress["phase"] == "checking_file":
                progress["phase"] = None
            return response
        except BaseException as exc:
            _record_request_error(progress, exc)
            if isinstance(exc, TelegramVariantNotFound):
                raise HTTPException(404, "This media quality is unavailable") from exc
            if isinstance(exc, TelegramFileNotFound):
                raise HTTPException(status_code=404, detail=exc.public_detail) from exc
            raise

    @app.get("/api/v1/file-status")
    async def file_status(
        request: Request,
        path: Annotated[str, Query(min_length=1)],
        request_id: Annotated[
            str, Query(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
        ],
        auth: Annotated[str | None, Query(max_length=512)] = None,
    ):
        _, data = await asyncio.to_thread(authorized_file, request, path, auth)
        pool = _runtime(request).pool
        estimate = getattr(pool, "queue_estimate", None)
        request_files = getattr(pool, "_request_files", None)
        progress = (
            request_files.get(request_id) if isinstance(request_files, dict) else None
        )
        if progress is not None and progress["file"] != (
            settings.storage_channel,
            data["message_id"],
            data["size"],
        ):
            progress = None
        queue = (
            estimate(request_id)
            if progress is not None and callable(estimate)
            else None
        )
        phase = progress["phase"] if progress is not None else None
        if (
            isinstance(queue, dict)
            and queue.get("queued_operations")
            and not queue.get("active_operations")
            and phase in {"checking_file", "receiving"}
        ):
            phase = "waiting_for_telegram"
        return JSONResponse(
            {
                "queue": queue,
                "size": data["size"],
                "phase": phase,
                "code": progress["code"] if progress is not None else None,
                "retry_after": (
                    max(0, math.ceil(progress["retry_at"] - time.monotonic()))
                    if progress is not None and progress["retry_at"] is not None
                    else None
                ),
            },
            headers={"Cache-Control": "no-store"},
        )

    from tgdrive.replication.replica_api import register_replica_routes

    register_replica_routes(app, settings, require_admin, _runtime)
    register_routes(
        app,
        settings,
        require_admin=require_admin,
        is_admin=_is_admin,
        get_store=_store,
        get_manager=_transfers,
        get_runtime=_runtime,
    )
    if (WEBSITE_DIR / "dist" / "assets").exists():
        app.mount(
            "/assets",
            StaticFiles(directory=WEBSITE_DIR / "dist" / "assets"),
            name="assets",
        )
    app.mount(
        "/static",
        StaticFiles(directory=STATIC_DIR, check_dir=True),
        name="static",
    )
    notices = WEBSITE_DIR / "dist" / "third-party"
    if not notices.is_dir():
        notices = WEBSITE_DIR / "public" / "third-party"
    if notices.is_dir():
        app.mount(
            "/third-party",
            StaticFiles(directory=notices, check_dir=True),
            name="third-party",
        )
    app.add_middleware(
        UploadGuardMiddleware,
        sessions=sessions,
        upload_limit=settings.upload_limit,
        max_concurrent=settings.max_concurrent_transfers,
        bandwidth=getattr(app_runtime, "bandwidth", None),
    )
    from tgdrive.web.file_bandwidth import FileBandwidthMiddleware

    app.add_middleware(
        FileBandwidthMiddleware, bandwidth=getattr(app_runtime, "bandwidth", None)
    )
    from tgdrive.observability.traffic import TrafficCounters, TrafficMiddleware

    app.state.traffic = TrafficCounters()
    from tgdrive.observability.telemetry_history import TelemetryHistory

    app.state.telemetry_history = TelemetryHistory(settings.resolved_data_dir)
    background = getattr(app_runtime, "background", None)
    if background is not None:
        app_runtime.traffic = app.state.traffic
    app.add_middleware(
        TrafficMiddleware, counters=app.state.traffic, background=background
    )
    app.add_middleware(SameOriginMiddleware)
    app.add_middleware(ApiBodyGuardMiddleware, sessions=sessions)
    app.add_middleware(SecurityHeadersMiddleware, secure=settings.cookie_secure)
    return app

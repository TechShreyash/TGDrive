"""FastAPI application factory and owner/share HTTP routes."""

from __future__ import annotations

import asyncio
import inspect
import logging
import secrets
import time
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Any, cast

from argon2 import PasswordHasher
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError as SettingsValidationError

from tgdrive import __version__
from tgdrive.core import sizing
from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.core.config import Settings, get_settings, setting_problems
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
from tgdrive.core.runtime import Runtime, admission_status, drive_admission
from tgdrive.core.security import (
    SESSION_COOKIE,
    LoginLimiter,
    SessionManager,
    client_group,
    credential_session_key,
    demo_admin_session_key,
    demo_visitor_session_key,
    verify_password,
)
from tgdrive.core.workers import (
    close_worker_pools,
    hash_thread,
    install_default_pool,
    write_thread,
)
from tgdrive.media.port import MediaQueueFull
from tgdrive.media.posters import load_poster, load_storyboard
from tgdrive.media.previews import describe_media, describe_preview
from tgdrive.media.thumbnails import ThumbnailCache, load_thumbnail
from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.recovery.backup import RecoveryConflict
from tgdrive.speedcheck.api import (
    close_speed_check,
    register_speed_check_routes,
    resume_speed_check_cleanup,
)
from tgdrive.storage.demo_files import request_policy
from tgdrive.storage.file_parts import MAX_POSTER_BYTES, MAX_STORYBOARD_BYTES
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.telegram.client_pool import (
    ClientPoolNotRunning,
    NoClientAvailable,
    current_upload_limit,
)
from tgdrive.telegram.connection_errors import TelegramConnectionError
from tgdrive.transfers.manager import BackupPending, TransferManager
from tgdrive.transfers.remote import RemoteError, RemoteTooLarge, UnsafeRemoteURL
from tgdrive.transfers.tasks import TransferCapacityError, TransferNotFound
from tgdrive.web.admission import enforce_route_admission
from tgdrive.web.api_v1 import register_routes_with_context
from tgdrive.web.archive_delivery import build_archive_delivery_router
from tgdrive.web.compression import (
    ASSET_CACHE,
    CompressedStaticFiles,
    InterfacePage,
    JsonCompressionMiddleware,
)
from tgdrive.web.context import AppWebContext
from tgdrive.web.demo_access import build_demo_router, session_access
from tgdrive.web.file_delivery import (
    RECENT_WRITE_SECONDS,
    FileDeliveryHooks,
    FileDeliveryService,
    OpenedTracker,
    ZipPreviewState,
    build_file_delivery_router,
)
from tgdrive.web.file_requests import FileRequests
from tgdrive.web.http_guard import (
    ApiBodyGuardMiddleware,
    SameOriginMiddleware,
    SecurityHeadersMiddleware,
    UploadGuardMiddleware,
    security_headers,
)
from tgdrive.web.legacy_api import build_legacy_router
from tgdrive.web.media_streaming import queue_full_response, stream_telegram_file
from tgdrive.web.request_ids import (
    RequestCapacityError,
    RequestIdCancelled,
    RequestIdConflict,
    RequestIdNotFound,
    TransferStarts,
)
from tgdrive.web.routing import add_router, shorten_routing
from tgdrive.web.schemas import LoginRequest
from tgdrive.web.service_gate import ServiceGate, ServiceGateMiddleware
from tgdrive.web.transfer_api import register_transfer_routes

__all__ = ["RECENT_WRITE_SECONDS", "create_app", "require_admin"]

logger = logging.getLogger(__name__)
# How long, and how many at once, sign-ins wait for the one password check.
LOGIN_WAIT_SECONDS = 2.0
# Refused sign-ins of the same six hours are one event in the owner's Logs.
SIGN_IN_GROUP_SECONDS = 6 * 3600
LOGIN_QUEUE = 8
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


def _runtime(request: Request) -> Runtime:
    return cast(Runtime, request.app.state.runtime)


def _store(request: Request) -> MongoStore:
    runtime = _runtime(request)
    store = getattr(runtime, "store", None)
    if store is None or drive_admission(runtime, check_replica=False).recovery_only:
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
    # Use the matched route so proxy root paths cannot bypass restrictions.
    route_path = request.scope["route"].path
    if access["demo_read_only"]:
        management_path = any(
            route_path == root or route_path.startswith(root + "/")
            for root in ("/api/v1/settings", "/api/v1/replica", "/api/v1/backup")
        )
        # Visitors manage files only. The cache belongs to the server.
        owner_only = route_path in {
            "/api/v1/replica/file",
            "/api/v1/preloads/clear",
        }
        if owner_only or (
            management_path and request.method not in {"GET", "HEAD", "OPTIONS"}
        ):
            from tgdrive.settings.managed_settings import SettingsProblem

            raise SettingsProblem(
                "Configuration and management are read-only in the public demo.",
                code="DEMO_MODE_READ_ONLY",
                status=403,
            )
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    runtime = _runtime(request)
    admission = await asyncio.to_thread(drive_admission, runtime)
    enforce_route_admission(admission, route_path, request.method)


def create_app(
    settings: Settings | None = None,
    *,
    runtime: Any | None = None,
) -> FastAPI:
    configure_logging(settings.log_level if settings is not None else "INFO")
    try:
        settings = settings or get_settings()
    except SettingsValidationError as error:
        detail = "Invalid TGDrive configuration. " + " ".join(setting_problems(error))
        logging.getLogger(__name__).error(
            "%s Correct the environment settings and start TGDrive again.", detail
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
        demo_visitor_key=(
            demo_visitor_session_key(settings.session_key, owner_credential)
            if settings.open_demo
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
    login_queue = asyncio.Semaphore(LOGIN_QUEUE)
    opened_tracker = OpenedTracker()

    @asynccontextmanager
    async def services(_app: FastAPI):
        from tgdrive.observability.traffic import checkpoint_history, sample_performance

        @journalled
        async def close(sampler: asyncio.Task[None] | None) -> None:
            async with AsyncExitStack() as cleanup:
                if runtime_logs is None:
                    cleanup.push_async_callback(logs.close)
                cleanup.push_async_callback(app_runtime.stop)
                cleanup.push_async_callback(close_speed_check, _app)
                cleanup.push_async_callback(_app.state.storyboards.close)
                cleanup.push_async_callback(_app.state.posters.close)
                cleanup.push_async_callback(_app.state.thumbnails.close)
                cleanup.push_async_callback(_app.state.thumbnail_rebuild.close)
                cleanup.push_async_callback(_app.state.preview_retry.close)
                cleanup.push_async_callback(
                    asyncio.gather, *opened_tracker.opened_tasks, return_exceptions=True
                )
                connection_manager = getattr(app_runtime, "connection_manager", None)
                if connection_manager is not None:
                    cleanup.push_async_callback(connection_manager.close)
                cleanup.push_async_callback(webdav.close)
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
            sampler = None
            try:
                await owned_worker(sessions.reload)
                await _app.state.thumbnail_rebuild.restore()
                await _app.state.preview_retry.start()
                transfers = getattr(app_runtime, "transfers", None)
                if transfers is not None:
                    transfers.keep_previews = _app.state.preview_retry.keep
                demo_store = app_runtime.store if settings.demo_mode else None
                if demo_store is not None:
                    await owned_worker(demo_store.ensure_demo_files)
                sampler = asyncio.create_task(
                    sample_performance(
                        _app.state.traffic,
                        app_runtime.pool,
                        history=_app.state.telemetry_history,
                        media_cache=getattr(app_runtime, "media_cache", None),
                    ),
                    name="tgdrive-performance-sampler",
                )
                _app.state.event_loop.start()
                await resume_speed_check_cleanup(_app)
                yield
            finally:
                _app.state.event_loop.stop()
                await close(sampler)
        finally:
            sessions.close()
            await owned_worker(close_worker_pools)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        install_default_pool()
        stop_process = _app.state.stop_process
        if stop_process is None:
            async with services(_app):
                yield
            return
        app_runtime.stop_process = stop_process
        async with gate.background_start(services(_app), on_failure=stop_process):
            yield

    app = FastAPI(
        title="TGDrive",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    gate = app.state.gate = ServiceGate()
    # The container launcher replaces this with a function that stops the server.
    # It also makes the web port open before the drive is ready.
    app.state.stop_process = None
    app.state.runtime = app_runtime
    app.state.sessions = sessions
    app.state.login_limiter = limiter
    register_owner_logs(app, logs)
    app.state.thumbnails = ThumbnailCache()
    app.state.posters = ThumbnailCache(max_image_bytes=MAX_POSTER_BYTES)
    app.state.storyboards = ThumbnailCache(max_image_bytes=MAX_STORYBOARD_BYTES)
    app.state.zip_preview = ZipPreviewState()
    from tgdrive.media.generated_thumbnails import (
        CachedThumbnailRepair,
        preview_cache_dir,
    )

    def remaining_staging_bytes() -> int:
        current_runtime = app.state.runtime
        remaining = getattr(current_runtime, "remaining_staging_bytes", None)
        return cast(int, remaining()) if callable(remaining) else 0

    app.state.thumbnail_repair = CachedThumbnailRepair(
        preview_cache_dir(settings.resolved_cache_dir),
        storage_settings=settings,
        remaining_staging_bytes=remaining_staging_bytes,
    )
    from tgdrive.web.thumbnail_api import register_thumbnail_routes

    register_thumbnail_routes(app, settings, require_admin)
    starts = TransferStarts(ttl_seconds=settings.transfer_ttl_seconds)
    app.state.transfer_starts = starts
    from tgdrive.recovery.start_new import register_start_new_route

    register_start_new_route(app, settings, require_admin, password_hash)
    from tgdrive.web.reader_progress import register_reader_progress_routes

    register_reader_progress_routes(app, require_admin=require_admin, get_store=_store)

    @app.exception_handler(DatabaseUnavailable)
    async def database_unavailable(
        _request: Request, _error: Exception
    ) -> JSONResponse:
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

    @app.exception_handler(TimeoutError)
    async def waited_too_long(_request: Request, _exc: TimeoutError) -> JSONResponse:
        return _json_error("The answer took too long. Try again in a minute.", 503)

    @app.exception_handler(MediaQueueFull)
    async def media_queue_full(_request: Request, exc: MediaQueueFull) -> JSONResponse:
        return queue_full_response(exc)

    @app.exception_handler(ClientPoolNotRunning)
    @app.exception_handler(NoClientAvailable)
    async def telegram_unavailable(_request: Request, _exc: Exception) -> JSONResponse:
        return _json_error(
            "No usable Telegram account is connected. Open Connections and Refresh "
            "to check bot tokens, Premium sessions and storage-channel permissions. "
            "Restore the connection, then retry.",
            503,
        )

    from tgdrive.transfers.staging import StorageUnavailable

    @app.exception_handler(StorageUnavailable)
    async def staging_error_handler(
        _request: Request, exc: StorageUnavailable
    ) -> JSONResponse:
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

    @app.exception_handler(TransferCapacityError)
    async def transfer_limit_reached(
        _request: Request, exc: TransferCapacityError
    ) -> JSONResponse:
        return JSONResponse(
            {"status": str(exc), "detail": str(exc), "code": exc.code},
            status_code=429,
            headers={"Retry-After": str(exc.retry_after)},
        )

    @app.exception_handler(RequestValidationError)
    async def request_validation_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # SecretStr values stay hidden; avoid echoing rejected input as well.
        message = "; ".join(error["msg"] for error in exc.errors())
        return _json_error(message or "Invalid request", 422)

    error_headers = {
        name.decode(): value.decode()
        for name, value in security_headers(
            secure=settings.cookie_secure, embeddable=False
        )
    }

    @app.exception_handler(Exception)
    async def unexpected_error(_request: Request, _error: Exception) -> Response:
        # Starlette sends this outside the middleware that adds these headers.
        return PlainTextResponse(
            "Internal Server Error",
            500,
            headers=error_headers | {"Cache-Control": "no-store"},
        )

    index_page = InterfacePage(WEBSITE_DIR / "dist" / "index.html")

    @app.get("/embed")
    @app.get("/")
    async def home_page() -> Response:
        index = index_page.content()
        if index is not None:
            return HTMLResponse(index, headers={"Cache-Control": "no-store"})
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

    @app.get("/healthz")
    async def health_served(request: Request) -> dict[str, str]:
        # Docker and the proxy drop a server that fails this check, so it must
        # not depend on MongoDB or Telegram: during an outage the owner still
        # needs the pages that explain it. /health/ready reports the outage.
        admission = drive_admission(_runtime(request), check_replica=False)
        return {"status": "recovery" if admission.pauses_admission else "ok"}

    @app.get("/health/ready")
    async def health_ready(request: Request) -> JSONResponse:
        current_runtime = _runtime(request)
        state = await asyncio.to_thread(admission_status, current_runtime)
        if state == "recovery":
            return JSONResponse({"status": state}, status_code=503)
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
    async def public_config(request: Request, response: Response) -> dict[str, object]:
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
            "demo_open": access["demo_open"],
            "recovery_only": drive_admission(
                _runtime(request), check_replica=False
            ).recovery_only,
        }

    def login_blocked(client_key: str) -> JSONResponse | None:
        decision = limiter.check(client_key)
        if decision.allowed:
            return None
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

    @app.post("/api/checkPassword")
    async def check_password(payload: LoginRequest, request: Request) -> JSONResponse:
        client_key = client_group(request.client.host if request.client else "unknown")
        blocked = login_blocked(client_key)
        if blocked is not None:
            return blocked
        try:
            # People signing in at the same moment wait for each other; a flood of
            # attempts is refused so it cannot build a long queue.
            if login_queue.locked():
                raise TimeoutError
            async with login_queue, asyncio.timeout(LOGIN_WAIT_SECONDS):
                await login_lock.acquire()
        except TimeoutError:
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": "1"},
                content={
                    "status": "Login busy; retry shortly",
                    "detail": "Login busy; retry shortly",
                    "code": "LOGIN_BUSY",
                },
            )
        try:
            # Earlier attempts from this visitor may have failed during the wait.
            blocked = login_blocked(client_key)
            if blocked is not None:
                return blocked
            valid = await hash_thread(verify_password, payload.password, password_hash)
            demo_admin = False
            if not valid and demo_password_hash is not None:
                demo_admin = await hash_thread(
                    verify_password, payload.password, demo_password_hash
                )
                valid = demo_admin
            if not valid:
                limiter.failure(client_key)
        finally:
            login_lock.release()
        if not valid:
            # No address: proxies make it meaningless and it is personal data.
            logger.warning("Owner login failed: wrong password")
            logs.record_system(
                SystemOperation.OWNER_SIGN_IN,
                "Warning",
                group=f"refused-{int(time.time() // SIGN_IN_GROUP_SECONDS)}",
            )
            return _json_error("Invalid password", 401)
        limiter.success(client_key)
        logger.info("Owner signed in%s", " (demo administrator)" if demo_admin else "")
        response = JSONResponse({"status": "ok"})
        response.set_cookie(
            SESSION_COOKIE,
            await write_thread(
                sessions.create,
                demo_admin=demo_admin,
                recovery_shell=drive_admission(
                    _runtime(request), check_replica=False
                ).recovery_only,
            ),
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
            await write_thread(sessions.revoke, request.cookies[SESSION_COOKIE])
        response = JSONResponse({"status": "ok"})
        response.delete_cookie(
            SESSION_COOKIE,
            secure=settings.cookie_secure,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return response

    add_router(app, build_demo_router(settings, sessions))

    base_context = AppWebContext(
        settings=settings,
        _runtime=_runtime,
        _store=_store,
        _transfers=_transfers,
        _is_admin=_is_admin,
        _require_admin=require_admin,
    )
    file_delivery = FileDeliveryService(
        base_context,
        sessions=sessions,
        stream_fair_key=stream_fair_key,
        opened_tracker=opened_tracker,
        zip_state=app.state.zip_preview,
    )
    context = AppWebContext(
        settings=settings,
        _runtime=_runtime,
        _store=_store,
        _transfers=_transfers,
        _is_admin=_is_admin,
        _require_admin=require_admin,
        _authorized_file=file_delivery.authorized_file,
    )
    hooks = FileDeliveryHooks(
        stream_file=lambda **kwargs: stream_telegram_file(**kwargs),
        describe_preview=lambda **kwargs: describe_preview(**kwargs),
        describe_media=lambda **kwargs: describe_media(**kwargs),
        load_thumbnail=lambda **kwargs: load_thumbnail(**kwargs),
        load_poster=lambda **kwargs: load_poster(**kwargs),
        load_storyboard=lambda **kwargs: load_storyboard(**kwargs),
    )

    add_router(app, build_legacy_router(context, starts=starts))
    add_router(app, build_file_delivery_router(app, file_delivery, hooks=hooks))
    add_router(app, build_archive_delivery_router(file_delivery))

    from tgdrive.webdav.setup import register_webdav

    webdav = register_webdav(
        app,
        context,
        sessions=sessions,
        stream_fair_key=stream_fair_key,
        stream_file=hooks.stream_file,
    )

    from tgdrive.replication.replica_api import register_replica_routes

    register_replica_routes(app, settings, require_admin, _runtime)
    register_routes_with_context(app, context)
    register_speed_check_routes(app, require_admin=require_admin)
    register_transfer_routes(
        app,
        require_admin=require_admin,
        get_store=_store,
        get_manager=_transfers,
        starts=starts,
    )
    if (WEBSITE_DIR / "dist" / "assets").exists():
        app.mount(
            "/assets",
            # Vite puts a content hash in every name, so a file never changes.
            CompressedStaticFiles(
                directory=WEBSITE_DIR / "dist" / "assets", cache_control=ASSET_CACHE
            ),
            name="assets",
        )
    app.mount(
        "/static",
        CompressedStaticFiles(directory=STATIC_DIR, check_dir=True),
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
    shorten_routing(app)
    app.add_middleware(
        UploadGuardMiddleware,
        sessions=sessions,
        upload_limit=lambda: settings.upload_limit,
        max_concurrent=lambda: sizing.transfer_slots(settings),
        bandwidth=getattr(app_runtime, "bandwidth", None),
    )
    from tgdrive.web.file_bandwidth import FileBandwidthMiddleware

    app.add_middleware(
        FileBandwidthMiddleware, bandwidth=getattr(app_runtime, "bandwidth", None)
    )
    from tgdrive.observability.server_timings import (
        EventLoopMonitor,
        RequestTimingMiddleware,
        RouteTimings,
    )
    from tgdrive.observability.traffic import TrafficCounters, TrafficMiddleware

    app.state.traffic = TrafficCounters()
    app.state.route_timings = RouteTimings()
    app.state.event_loop = EventLoopMonitor()
    app.state.file_requests = FileRequests()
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
    app.add_middleware(JsonCompressionMiddleware)
    app.add_middleware(RequestTimingMiddleware, routes=app.state.route_timings)
    app.add_middleware(ServiceGateMiddleware, gate=gate)
    app.add_middleware(SecurityHeadersMiddleware, secure=settings.cookie_secure)
    return app

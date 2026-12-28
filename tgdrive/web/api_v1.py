"""Typed owner API registration facade composing domain /api/v1 routers."""

from __future__ import annotations

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from tgdrive.core.config import Settings
from tgdrive.observability.performance_api import register_performance_routes
from tgdrive.settings.management_api import register_management_routes
from tgdrive.storage.catalog_shares import SharePasswordRequired
from tgdrive.transfers.uploads import UploadError
from tgdrive.web.api_v1_catalog import (
    build_catalog_router,
    create_folder_node,
    rename_node,
)
from tgdrive.web.api_v1_shares import build_shares_router
from tgdrive.web.api_v1_system import build_system_router
from tgdrive.web.api_v1_transfers import build_transfers_router, make_job_snapshot
from tgdrive.web.archive_api import register_archive_routes
from tgdrive.web.context import (
    AdminDependency,
    AppWebContext,
    IsAdminGetter,
    RuntimeGetter,
    StoreGetter,
    TransferGetter,
    WebContext,
)
from tgdrive.web.routing import add_router

__all__ = [
    "create_folder_node",
    "register_routes",
    "register_routes_with_context",
    "rename_node",
]


def register_routes_with_context(app: FastAPI, context: WebContext) -> None:
    """Register /api/v1 domain routers and exception handlers using WebContext."""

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

    register_management_routes(
        app,
        context.settings,
        require_admin=context.require_admin,
        get_runtime=context.runtime,
    )
    register_performance_routes(
        app,
        context.settings,
        require_admin=context.require_admin,
        get_runtime=context.runtime,
        get_store=context.store,
    )

    job_snapshot = make_job_snapshot(context)
    register_archive_routes(
        app,
        require_admin=context.require_admin,
        get_store=context.store,
        get_manager=context.transfers,
        job_snapshot=job_snapshot,
    )

    add_router(app, build_system_router(context))
    add_router(app, build_catalog_router(context, job_snapshot=job_snapshot))
    add_router(app, build_transfers_router(context, job_snapshot=job_snapshot))
    add_router(app, build_shares_router(context))


def register_routes(
    app: FastAPI,
    settings: Settings,
    *,
    require_admin: AdminDependency,
    is_admin: IsAdminGetter,
    get_store: StoreGetter,
    get_manager: TransferGetter,
    get_runtime: RuntimeGetter,
) -> None:
    """Compatibility facade constructing AppWebContext for direct callers."""
    context = AppWebContext(
        settings=settings,
        _runtime=get_runtime,
        _store=get_store,
        _transfers=get_manager,
        _is_admin=is_admin,
        _require_admin=require_admin,
    )
    register_routes_with_context(app, context)

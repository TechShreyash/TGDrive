"""Connect WebDAV to the application: its address and the owner's settings."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.routing import Mount, Route

from tgdrive.core.security import SessionManager
from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.observability.owner_logs_api import log_operation
from tgdrive.web.context import AppWebContext
from tgdrive.web.demo_access import is_demo_restricted
from tgdrive.web.file_delivery import FileDeliveryService
from tgdrive.webdav.app import CLASSES, WebDav, signed_in
from tgdrive.webdav.passwords import WebDavAccess
from tgdrive.webdav.paths import PREFIX
from tgdrive.webdav.reading import FileReader

_SETTINGS = "/api/v1/settings/webdav"


class WebDavChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


class NewAppPassword(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=64)
    read_only: bool = False

    @field_validator("name")
    @classmethod
    def visible(cls, value: str) -> str:
        value = value.strip()
        if not value or not value.isprintable():
            raise ValueError("Give the app password a name")
        return value


def register_webdav(
    app: FastAPI,
    context: AppWebContext,
    *,
    sessions: SessionManager,
    stream_fair_key: bytes,
    stream_file: Callable[..., Awaitable[Response]],
) -> WebDavAccess:
    settings = context.settings
    access = WebDavAccess(lambda: app.state.runtime.mongo)
    app.state.webdav = access
    # The file rules of the website, for requests with an app password instead of a
    # session. A cookie never opens this address, and a password no other one.
    delivery = FileDeliveryService(
        replace(context, _is_admin=lambda request: signed_in(access, request)),
        sessions=sessions,
        stream_fair_key=stream_fair_key,
    )
    reader = FileReader(settings, delivery, stream_file, lambda: app.state.traffic)
    webdav = WebDav(settings, context, access, reader)

    async def website_root(_request: Request) -> Response:
        """Tell Windows that this server has WebDAV.

        Windows asks the root of a server before it opens the address below it. It
        gives up on an error and reads nothing else there.
        https://github.com/nextcloud/server/issues/2979
        """
        await access.load()
        if not access.enabled:
            # The same answer as for any other method that a page does not have.
            raise HTTPException(405, headers={"Allow": "GET"})
        return Response(headers=CLASSES | {"Allow": "GET, OPTIONS"})

    app.router.routes += [
        Route("/", website_root, methods=["OPTIONS"]),
        Route(PREFIX, webdav),
        Mount(PREFIX, webdav),
    ]
    _register_settings(app, context, access)
    return access


def _register_settings(
    app: FastAPI, context: AppWebContext, access: WebDavAccess
) -> None:
    admin = Depends(context.require_admin)

    def logged(operation: SystemOperation) -> list:
        return [admin, Depends(log_operation(operation), scope="function")]

    @app.get(_SETTINGS, dependencies=[admin])
    async def webdav_settings(
        request: Request, response: Response
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        shown = await access.snapshot()
        if is_demo_restricted(request):
            # Only the owner of a demo connects. Visitors see no password names.
            return shown | {"available": False, "passwords": []}
        return shown

    @app.patch(_SETTINGS, dependencies=logged(SystemOperation.WEBDAV_SETTINGS))
    async def change_webdav(
        change: WebDavChange, response: Response
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        await access.set_enabled(change.enabled)
        return await access.snapshot()

    @app.post(
        _SETTINGS + "/passwords",
        dependencies=logged(SystemOperation.WEBDAV_ACCESS_CREATE),
        status_code=201,
    )
    async def create_app_password(
        wanted: NewAppPassword, response: Response
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        row, password = await access.create(wanted.name, read_only=wanted.read_only)
        return await access.snapshot() | {"created": row.id, "password": password}

    @app.delete(
        _SETTINGS + "/passwords/{password_id}",
        dependencies=logged(SystemOperation.WEBDAV_ACCESS_REVOKE),
    )
    async def revoke_app_password(
        password_id: Annotated[str, Path(max_length=64)],
        _request: Request,
        response: Response,
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        await access.revoke(password_id)
        return await access.snapshot()

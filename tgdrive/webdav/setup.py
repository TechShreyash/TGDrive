"""Connect WebDAV to the application: its address and the owner's settings."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.routing import Mount, Route

from tgdrive.core.security import SessionManager
from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.observability.owner_logs_api import log_operation
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.store import ROOT_ID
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
    folder_id: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("name")
    @classmethod
    def visible(cls, value: str) -> str:
        value = value.strip()
        if not value or not value.isprintable():
            raise ValueError("Give the app password a name")
        return value

    @field_validator("folder_id")
    @classmethod
    def normalize_folder(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().strip("/")
        if not cleaned or cleaned == ROOT_ID:
            return None
        return cleaned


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

    async def enriched_snapshot(request: Request) -> dict[str, Any]:
        shown = await access.snapshot()
        passwords = shown["passwords"]
        if not passwords:
            return shown
        store = context.store(request)

        def describe_folders() -> list[dict[str, Any]]:
            enriched: list[dict[str, Any]] = []
            for row in passwords:
                folder_id = row.get("folder_id")
                if not folder_id:
                    enriched.append(
                        row
                        | {
                            "folder_id": None,
                            "folder_label": "Entire drive",
                            "folder_status": "ok",
                        }
                    )
                    continue
                status, parts = store.folder_scope(folder_id)
                label = " / ".join(parts) if parts else None
                enriched.append(
                    row
                    | {
                        "folder_id": folder_id,
                        "folder_label": label,
                        "folder_status": status,
                    }
                )
            return enriched

        return shown | {"passwords": await asyncio.to_thread(describe_folders)}

    @app.get(_SETTINGS, dependencies=[admin])
    async def webdav_settings(
        request: Request, response: Response
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        if is_demo_restricted(request):
            shown = await access.snapshot()
            # Only the owner of a demo connects. Visitors see no password names.
            return shown | {"available": False, "passwords": []}
        return await enriched_snapshot(request)

    @app.patch(_SETTINGS, dependencies=logged(SystemOperation.WEBDAV_SETTINGS))
    async def change_webdav(
        change: WebDavChange, request: Request, response: Response
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        await access.set_enabled(change.enabled)
        return await enriched_snapshot(request)

    @app.post(
        _SETTINGS + "/passwords",
        dependencies=logged(SystemOperation.WEBDAV_ACCESS_CREATE),
        status_code=201,
    )
    async def create_app_password(
        wanted: NewAppPassword, request: Request, response: Response
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        folder_id = wanted.folder_id
        if folder_id is not None:
            store = context.store(request)
            status, _parts = await asyncio.to_thread(store.folder_scope, folder_id)
            if status != "ok":
                raise SettingsProblem(
                    "Choose an existing folder that is not in Trash.",
                    code="WEBDAV_FOLDER_INVALID",
                    status=400,
                )
        row, password = await access.create(
            wanted.name, read_only=wanted.read_only, folder_id=folder_id
        )
        return await enriched_snapshot(request) | {
            "created": row.id,
            "password": password,
        }

    @app.delete(
        _SETTINGS + "/passwords/{password_id}",
        dependencies=logged(SystemOperation.WEBDAV_ACCESS_REVOKE),
    )
    async def revoke_app_password(
        password_id: Annotated[str, Path(max_length=64)],
        request: Request,
        response: Response,
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        await access.revoke(password_id)
        return await enriched_snapshot(request)

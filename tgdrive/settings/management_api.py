"""Narrow owner routes; credentials are write-only and never serialized."""

from typing import Annotated

from fastapi import Depends, Path, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.observability.owner_logs_api import log_operation
from tgdrive.settings.bot_settings import (
    USER_ID_LIMIT,
    AllowedUser,
    AllowedUserName,
    BotUploadChange,
    get_bot_settings,
)
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.settings.management import SettingsChange, get_connection_manager
from tgdrive.settings.premium_login_api import register_premium_routes
from tgdrive.web.demo_access import is_demo_restricted

UserId = Annotated[int, Path(gt=0, lt=USER_ID_LIMIT)]


def register_management_routes(app, settings, *, require_admin, get_runtime):
    register_premium_routes(
        app,
        require_admin=require_admin,
        get_service=lambda request: get_connection_manager(
            settings, get_runtime(request)
        ),
    )
    admin = [Depends(require_admin)]

    @app.get("/api/v1/settings/bot-mode", dependencies=admin)
    async def bot_preferences(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        # Personal Telegram IDs and nicknames stay out of the public demo.
        return await get_bot_settings(settings, get_runtime(request)).snapshot(
            include_users=not is_demo_restricted(request)
        )

    bot_change = [
        *admin,
        Depends(log_operation(SystemOperation.BOT_SETTINGS), scope="function"),
    ]

    @app.patch("/api/v1/settings/bot-mode", dependencies=bot_change)
    async def save_bot_preferences(
        change: BotUploadChange, request: Request, response: Response
    ):
        response.headers["Cache-Control"] = "no-store"
        return await get_bot_settings(settings, get_runtime(request)).save(change)

    # One user per request, so an outdated tab cannot restore someone removed.
    @app.put(
        "/api/v1/settings/bot-mode/allowed-users/{user_id}", dependencies=bot_change
    )
    async def set_allowed_user(
        user_id: UserId, value: AllowedUserName, request: Request, response: Response
    ):
        response.headers["Cache-Control"] = "no-store"
        return await get_bot_settings(settings, get_runtime(request)).set_allowed_user(
            AllowedUser(id=user_id, name=value.name)
        )

    @app.patch(
        "/api/v1/settings/bot-mode/allowed-users/{user_id}", dependencies=bot_change
    )
    async def rename_allowed_user(
        user_id: UserId, value: AllowedUserName, request: Request, response: Response
    ):
        response.headers["Cache-Control"] = "no-store"
        return await get_bot_settings(
            settings, get_runtime(request)
        ).rename_allowed_user(AllowedUser(id=user_id, name=value.name))

    @app.delete(
        "/api/v1/settings/bot-mode/allowed-users/{user_id}", dependencies=bot_change
    )
    async def remove_allowed_user(
        user_id: UserId, request: Request, response: Response
    ):
        response.headers["Cache-Control"] = "no-store"
        return await get_bot_settings(
            settings, get_runtime(request)
        ).remove_allowed_user(user_id)

    @app.exception_handler(SettingsProblem)
    async def settings_problem(_request: Request, error: SettingsProblem):
        return JSONResponse(
            {"detail": str(error), "code": error.code},
            status_code=error.status,
            headers={"Retry-After": str(error.retry_after)}
            if error.retry_after
            else None,
        )

    @app.get("/api/v1/settings", dependencies=admin)
    async def connection_settings(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        manager = get_connection_manager(settings, get_runtime(request))
        return await manager.snapshot()

    @app.patch(
        "/api/v1/settings",
        dependencies=[
            *admin,
            Depends(
                log_operation(SystemOperation.CONNECTION_SETTINGS), scope="function"
            ),
        ],
    )
    async def update_connection_settings(
        change: SettingsChange, request: Request, response: Response
    ):
        response.headers["Cache-Control"] = "no-store"
        manager = get_connection_manager(settings, get_runtime(request))
        try:
            return await manager.save(change)
        except ValidationError:
            raise SettingsProblem("Invalid connection settings") from None

    @app.post("/api/v1/settings/refresh", dependencies=admin, status_code=202)
    async def refresh_connections(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        manager = get_connection_manager(settings, get_runtime(request))
        return await manager.refresh_connections(
            owner_logs=getattr(request.app.state, "owner_logs", None)
        )

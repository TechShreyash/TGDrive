"""Routes of the speed check, for the owner's page and for the local command.

This module is loaded with the app, so it stays small: the measuring code is
imported when somebody starts the first check.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.speedcheck.local_access import is_direct, is_loopback, token_matches
from tgdrive.web.demo_access import is_demo_restricted
from tgdrive.web.routing import add_router

if TYPE_CHECKING:
    from tgdrive.speedcheck.service import SpeedCheck

LOCAL_PATH = "/api/v1/speedcheck/local"
BLOCK_BYTES = 256 * 1024
MAX_BROWSER_DOWNLOAD = 16 * 1024**2
IDLE: dict[str, Any] = {
    "phase": "idle",
    "step": "",
    "detail": "",
    "steps_done": 0,
    "steps": 0,
    "elapsed_seconds": None,
    "report": None,
}


class BrowserReadings(BaseModel):
    """What the page measured between the browser and the server."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    answer_ms: float | None = Field(default=None, ge=0, le=600_000)
    download_mbps: float | None = Field(default=None, ge=0, le=1_000_000)
    upload_mbps: float | None = Field(default=None, ge=0, le=1_000_000)

    def parts(self) -> tuple[tuple[str, float], ...]:
        readings = {
            "browser_answer": self.answer_ms,
            "browser_download": self.download_mbps,
            "browser_upload": self.upload_mbps,
        }
        return tuple(
            (part, value) for part, value in readings.items() if value is not None
        )


class StartSpeedCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    telegram: bool = True
    small: bool = False
    browser: BrowserReadings | None = None


class LocalSpeedCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["start", "cancel"]
    telegram: bool = True
    small: bool = False


def _service(app: FastAPI) -> SpeedCheck:
    from tgdrive.speedcheck.service import SpeedCheck

    if app.state.speed_check is None:
        app.state.speed_check = SpeedCheck(app.state, app.state.settings)
    return app.state.speed_check


async def resume_speed_check_cleanup(app: FastAPI) -> None:
    """After a crash during a check, remove its test messages in the background."""
    from tgdrive.speedcheck.cleanup_record import RECORD_FILE

    record = app.state.settings.resolved_data_dir / RECORD_FILE
    if await asyncio.to_thread(record.exists):
        _service(app).recover()


async def close_speed_check(app: FastAPI) -> None:
    if app.state.speed_check is not None:
        await app.state.speed_check.close()


def _reply(value: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(
        value, status_code=status, headers={"Cache-Control": "no-store"}
    )


async def _start(
    app: FastAPI,
    *,
    telegram: bool,
    small: bool,
    browser: tuple[tuple[str, float], ...] = (),
) -> JSONResponse:
    service = _service(app)
    from tgdrive.speedcheck.service import Options

    options = Options(telegram=telegram, small=small, browser=browser)
    return _reply(await service.start(options), 202)


def _state(app: FastAPI) -> dict[str, Any]:
    service = app.state.speed_check
    return IDLE if service is None else service.snapshot()


def register_speed_check_routes(
    app: FastAPI, *, require_admin: Callable[[Request], Awaitable[None]]
) -> None:
    app.state.speed_check = None
    router = APIRouter()

    async def require_owner(request: Request) -> None:
        """Visitors of a public demo can neither start a check nor read a result."""
        await require_admin(request)
        if is_demo_restricted(request):
            raise SettingsProblem(
                "The speed check is not available in the public demo.",
                code="DEMO_MODE_READ_ONLY",
                status=403,
            )

    async def require_local(request: Request) -> None:
        """Only a command that runs as the app's own user on this server."""
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        client = request.client.host if request.client else None
        if (
            scheme != "Bearer"
            or not is_loopback(client)
            or not is_direct(request.headers)
            or not await asyncio.to_thread(
                token_matches, request.app.state.settings.resolved_data_dir, token
            )
        ):
            raise HTTPException(403, "Run this command as TGDrive's user on its server")

    owner = [Depends(require_owner)]
    local = [Depends(require_local)]

    @router.get("/api/v1/speedcheck", dependencies=owner)
    async def state(request: Request) -> Response:
        return _reply(_state(request.app))

    @router.post("/api/v1/speedcheck", dependencies=owner)
    async def start(body: StartSpeedCheck, request: Request) -> Response:
        return await _start(
            request.app,
            telegram=body.telegram,
            small=body.small,
            browser=body.browser.parts() if body.browser else (),
        )

    @router.post("/api/v1/speedcheck/cancel", dependencies=owner)
    async def cancel(request: Request) -> Response:
        service = request.app.state.speed_check
        return _reply(IDLE if service is None else await service.cancel())

    @router.get("/api/v1/speedcheck/report", dependencies=owner)
    async def report(
        request: Request, format: Literal["markdown", "json"] = "markdown"
    ) -> Response:
        """The last result as a file to save or attach to a bug report."""
        found = _state(request.app)["report"]
        if found is None:
            raise HTTPException(404, "There is no speed check result yet")
        from tgdrive.speedcheck.report import to_markdown

        content, media_type, name = (
            (to_markdown(found), "text/markdown; charset=utf-8", "md")
            if format == "markdown"
            else (json.dumps(found, indent=2) + "\n", "application/json", "json")
        )
        return Response(
            content,
            media_type=media_type,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": (
                    f'attachment; filename="tgdrive-speed-check.{name}"'
                ),
            },
        )

    @router.get("/api/v1/speedcheck/browser", dependencies=owner)
    async def send_test_bytes(
        size: Annotated[int, Query(ge=1, le=MAX_BROWSER_DOWNLOAD)],
    ) -> Response:
        """Random bytes that measure the way from the server to the browser."""

        async def body() -> AsyncIterator[bytes]:
            block = await asyncio.to_thread(os.urandom, BLOCK_BYTES)
            for offset in range(0, size, BLOCK_BYTES):
                yield block[: size - offset]

        return StreamingResponse(
            body(),
            media_type="application/octet-stream",
            headers={
                "Cache-Control": "no-store, no-transform",
                "Content-Length": str(size),
            },
        )

    @router.post("/api/v1/speedcheck/browser", dependencies=owner)
    async def receive_test_bytes(request: Request) -> Response:
        """Count and forget the bytes that the browser sends."""
        received = 0
        async for block in request.stream():
            received += len(block)
        return _reply({"received": received})

    @router.get(LOCAL_PATH, dependencies=local)
    async def local_state(request: Request) -> Response:
        return _reply(_state(request.app))

    @router.post(LOCAL_PATH, dependencies=local)
    async def local_action(body: LocalSpeedCheck, request: Request) -> Response:
        if body.action == "start":
            return await _start(request.app, telegram=body.telegram, small=body.small)
        service = request.app.state.speed_check
        return _reply(IDLE if service is None else await service.cancel())

    add_router(app, router)

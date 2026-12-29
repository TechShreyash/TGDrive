"""Routes of the speed check, for the page and for the local command.

This module is loaded with the app, so it stays small: the measuring code is
imported when somebody starts the first check.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from tgdrive import __version__
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.speedcheck.local_access import is_direct, is_loopback, token_matches
from tgdrive.speedcheck.sizes import limits
from tgdrive.speedcheck.visitor_traffic import VisitorTraffic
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
    "progress": None,
    "elapsed_seconds": None,
    "report": None,
    "report_age_seconds": None,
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


class OwnReadings(BrowserReadings):
    """The same numbers in the address of a page, next to other parameters."""

    model_config = ConfigDict(extra="ignore")


async def _own_readings(own: Annotated[OwnReadings, Query()]) -> OwnReadings:
    # Alone in this function, so its fields are single parameters of the address.
    return own


Own = Annotated[OwnReadings, Depends(_own_readings)]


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
    visitor: bool = False,
) -> dict[str, Any]:
    service = _service(app)
    from tgdrive.speedcheck.service import Options

    options = Options(telegram=telegram, small=small, browser=browser, visitor=visitor)
    return await _with_last(app, await service.start(options))


async def _with_last(app: FastAPI, state: dict[str, Any]) -> dict[str, Any]:
    """Add the limits of a check, and the saved result if there is no newer one.

    There is none after a restart or a check that did not finish.
    """
    pool = getattr(getattr(app.state, "runtime", None), "pool", None)
    accounts = getattr(pool, "account_count", 0)
    demo = bool(getattr(getattr(app.state, "settings", None), "demo_mode", False))
    state = state | {"limits": limits(accounts, demo=demo)}
    if state["report"] is not None or state["phase"] == "running":
        return state
    from tgdrive.speedcheck import last_result

    data_dir = app.state.settings.resolved_data_dir
    if (last := await asyncio.to_thread(last_result.load, data_dir)) is None:
        return state
    return state | {"report": last.report, "report_age_seconds": last.age_seconds}


async def _state(app: FastAPI) -> dict[str, Any]:
    service = app.state.speed_check
    return await _with_last(app, IDLE if service is None else service.snapshot())


async def _cancel(app: FastAPI) -> dict[str, Any]:
    service = app.state.speed_check
    return await _with_last(app, IDLE if service is None else await service.cancel())


def _for_visitor(state: dict[str, Any], own: BrowserReadings | None) -> dict[str, Any]:
    """The shared state without private readings, and with this visitor's own."""
    if (report := state["report"]) is not None:
        from tgdrive.speedcheck.report import visitor_report

        report = visitor_report(report, own.parts() if own else ())
    elif own and (parts := own.parts()) and state["phase"] != "running":
        # The server part failed or was stopped. This visitor still measured a lot.
        from tgdrive.speedcheck.report import connection_report

        finished_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
        report = connection_report(parts, version=__version__, finished_at=finished_at)
    # The detail of a failure names settings that only the owner can change.
    return state | {"report": report, "detail": ""}


def register_speed_check_routes(
    app: FastAPI, *, require_admin: Callable[[Request], Awaitable[None]]
) -> None:
    app.state.speed_check = None
    app.state.speed_check_traffic = traffic = VisitorTraffic()
    router = APIRouter()

    async def require_owner(request: Request) -> None:
        """Other people may be waiting for the check that a visitor would stop."""
        await require_admin(request)
        if is_demo_restricted(request):
            raise SettingsProblem(
                "Only the owner can stop a speed check in the public demo.",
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

    signed_in = [Depends(require_admin)]
    owner = [Depends(require_owner)]
    local = [Depends(require_local)]

    @router.get("/api/v1/speedcheck", dependencies=signed_in)
    async def state(request: Request, own: Own) -> Response:
        found = await _state(request.app)
        if is_demo_restricted(request):
            found = _for_visitor(found, own)
        return _reply(found)

    @router.post("/api/v1/speedcheck", dependencies=signed_in)
    async def start(body: StartSpeedCheck, request: Request) -> Response:
        if is_demo_restricted(request):
            # The server chooses the check. The numbers of this browser are only in
            # this answer and never become part of the shared result.
            found = await _start(request.app, telegram=True, small=True, visitor=True)
            return _reply(_for_visitor(found, body.browser), 202)
        found = await _start(
            request.app,
            telegram=body.telegram,
            small=body.small,
            browser=body.browser.parts() if body.browser else (),
        )
        return _reply(found, 202)

    @router.post("/api/v1/speedcheck/cancel", dependencies=owner)
    async def cancel(request: Request) -> Response:
        return _reply(await _cancel(request.app))

    @router.get("/api/v1/speedcheck/report", dependencies=signed_in)
    async def report(
        request: Request,
        own: Own,
        format: Literal["markdown", "json"] = "markdown",
    ) -> Response:
        """The last result as a file to save or attach to a bug report."""
        state = await _state(request.app)
        if is_demo_restricted(request):
            state = _for_visitor(state, own)
        found = state["report"]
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

    @router.get("/api/v1/speedcheck/browser", dependencies=signed_in)
    async def send_test_bytes(
        request: Request,
        size: Annotated[int, Query(ge=1, le=MAX_BROWSER_DOWNLOAD)],
    ) -> Response:
        """Random bytes that measure the way from the server to the browser."""

        async def body() -> AsyncIterator[bytes]:
            block = await asyncio.to_thread(os.urandom, BLOCK_BYTES)
            for offset in range(0, size, BLOCK_BYTES):
                yield block[: size - offset]

        response = (
            traffic.download(request, size, body())
            if is_demo_restricted(request)
            else StreamingResponse(body())
        )
        response.headers["Content-Type"] = "application/octet-stream"
        response.headers["Cache-Control"] = "no-store, no-transform"
        response.headers["Content-Length"] = str(size)
        return response

    @router.post("/api/v1/speedcheck/browser", dependencies=signed_in)
    async def receive_test_bytes(request: Request) -> Response:
        """Count and forget the bytes that the browser sends."""
        if is_demo_restricted(request):
            return _reply({"received": await traffic.upload(request)})
        received = 0
        async for block in request.stream():
            received += len(block)
        return _reply({"received": received})

    @router.get(LOCAL_PATH, dependencies=local)
    async def local_state(request: Request) -> Response:
        return _reply(await _state(request.app))

    @router.post(LOCAL_PATH, dependencies=local)
    async def local_action(body: LocalSpeedCheck, request: Request) -> Response:
        if body.action == "start":
            found = await _start(request.app, telegram=body.telegram, small=body.small)
            return _reply(found, 202)
        return _reply(await _cancel(request.app))

    add_router(app, router)

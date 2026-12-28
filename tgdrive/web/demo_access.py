"""Request permissions from server-verified demo session capabilities."""

from __future__ import annotations

import time
from contextlib import suppress

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from tgdrive.core.config import Settings
from tgdrive.core.security import (
    SESSION_COOKIE,
    InvalidSession,
    LoginLimiter,
    SessionManager,
    client_group,
)

# New visits from one address in five minutes. A school or an office can share an
# address, so this is far above what people need and only stops a flood.
VISITS_PER_ADDRESS = 60
VISIT_WINDOW_SECONDS = 300


def session_access(request: Request) -> dict[str, bool]:
    settings = request.app.state.settings
    demo_mode = bool(settings.demo_mode)
    token = request.cookies.get(SESSION_COOKIE)
    claims = None
    if token:
        with suppress(InvalidSession):
            claims = request.app.state.sessions.verify(token)
    demo_admin = demo_mode and claims is not None and claims.get("demo_admin") is True
    return {
        "authenticated": claims is not None,
        "demo_mode": demo_mode,
        "demo_admin": demo_admin,
        "demo_read_only": demo_mode and not demo_admin,
        # Visitors may ask for a session without a password.
        "demo_open": bool(settings.open_demo),
    }


def is_demo_restricted(request: Request) -> bool:
    return session_access(request)["demo_read_only"]


def build_demo_router(settings: Settings, sessions: SessionManager) -> APIRouter:
    """Let the website start a visit to an open demo.

    Only this route creates a visitor session. The pages, files, share links,
    embeds, health checks and every other API route never do.
    """
    router = APIRouter()
    visits = LoginLimiter(VISITS_PER_ADDRESS, VISIT_WINDOW_SECONDS)

    def started(remaining: float) -> JSONResponse:
        renew_after = max(1, int(remaining - sessions.visitor_seconds / 2))
        return JSONResponse(
            {"status": "ok", "renew_after": renew_after},
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/api/demo/session")
    async def start_visit(request: Request) -> JSONResponse:
        if not settings.open_demo:
            raise HTTPException(404, "Not found")
        with suppress(InvalidSession):
            claims = sessions.verify(request.cookies.get(SESSION_COOKIE, ""))
            remaining = int(claims["exp"]) - time.time()
            # A signed-in administrator must not become a visitor.
            if (
                not claims.get("demo_visitor")
                or remaining > sessions.visitor_seconds / 2
            ):
                return started(remaining)
        address = client_group(request.client.host if request.client else "unknown")
        decision = visits.check(address)
        if not decision.allowed:
            return JSONResponse(
                {
                    "detail": "Too many visits from your network. "
                    "Try again in a few minutes.",
                    "code": "DEMO_BUSY",
                },
                status_code=429,
                headers={
                    "Retry-After": str(decision.retry_after),
                    "Cache-Control": "no-store",
                },
            )
        visits.failure(address)
        response = started(sessions.visitor_seconds)
        response.set_cookie(
            SESSION_COOKIE,
            sessions.create_visitor(),
            max_age=sessions.visitor_seconds,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="strict",
            path="/",
        )
        return response

    return router

"""Authenticate and bound multipart bodies before FastAPI starts parsing them."""

from __future__ import annotations

import logging
from collections.abc import Callable
from urllib.parse import urlsplit

from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException
from starlette.requests import cookie_parser
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tgdrive.core.concurrency import ResizableSemaphore
from tgdrive.core.security import SESSION_COOKIE, InvalidSession, SessionManager

logger = logging.getLogger(__name__)


def _authenticated(scope: Scope, sessions: SessionManager) -> bool:
    try:
        # Starlette's parser, like the routes: one malformed sibling cookie
        # must not hide the session cookie.
        header = "; ".join(
            value.decode("latin-1")
            for key, value in scope.get("headers", [])
            if key.lower() == b"cookie"
        )
        token = cookie_parser(header).get(SESSION_COOKIE)
        if token is None:
            return False
        sessions.verify(token)
    except InvalidSession, ValueError:
        return False
    return True


class ApiBodyGuardMiddleware:
    """Bound JSON requests and authenticate private routes before body decoding."""

    _PUBLIC_POST_PATHS = frozenset(
        {
            "/api/checkPassword",
            "/api/logout",
            "/api/demo/session",
            "/api/getDirectory",
            "/api/v1/shared/unlock",
            "/api/v1/shared/opens",
            # The route checks a token that only the server's own user can have.
            "/api/v1/speedcheck/local",
        }
    )

    def __init__(
        self, app: ASGIApp, *, sessions: SessionManager, body_limit: int = 65536
    ) -> None:
        self.app = app
        self.sessions = sessions
        self.body_limit = body_limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or not path.startswith("/api/")
            or path == "/api/upload"
            or (path.startswith("/api/v1/uploads/") and scope.get("method") == "PATCH")
            or scope.get("method") not in {"POST", "PUT", "PATCH", "DELETE"}
        ):
            await self.app(scope, receive, send)
            return
        if path not in self._PUBLIC_POST_PATHS and not _authenticated(
            scope, self.sessions
        ):
            await UploadGuardMiddleware._reject(
                scope, receive, send, "Not authenticated", 401
            )
            return
        if path == "/api/v1/replica/import":
            # The binary recovery handler streams to disk under its own budget.
            await self.app(scope, receive, send)
            return
        body_limit = self.body_limit
        if path in {
            "/api/v1/folders/tree",
            "/api/v1/nodes/active-links",
            "/api/v1/nodes/bulk",
            "/api/v1/nodes/copy",
            "/api/v1/nodes/move",
            "/api/v1/archives",
            "/api/v1/speedcheck/browser",
        }:
            # Lists of paths and folder components need more room than controls. The
            # speed check counts test bytes and keeps none of them.
            body_limit = max(body_limit, 4 * 1024**2)
        elif path == "/api/v1/shared/opens":
            body_limit = 4096
        elif path in {"/api/v1/transfers/history/tasks", "/api/v1/jobs/cancel"}:
            body_limit = max(body_limit, 256 * 1024)
        elif path == "/api/v1/transfers/links":
            # A magnet link with many trackers can use 16 KiB.
            body_limit = max(body_limit, 2 * 1024**2)
        lengths = [
            value
            for key, value in scope.get("headers", [])
            if key.lower() == b"content-length"
        ]
        if lengths:
            try:
                parsed = [int(value) for value in lengths]
                if len(set(parsed)) != 1 or parsed[0] < 0:
                    raise ValueError("Invalid Content-Length")
            except ValueError:
                await UploadGuardMiddleware._reject(
                    scope, receive, send, "Invalid Content-Length", 400
                )
                return
            if parsed[0] > body_limit:
                await UploadGuardMiddleware._reject(
                    scope, receive, send, "API request body is too large", 413
                )
                return
        count = 0
        too_large = False
        rejected = False

        async def limited_receive() -> Message:
            nonlocal count, too_large
            message = await receive()
            if message["type"] == "http.request":
                count += len(message.get("body", b""))
                if count > body_limit:
                    too_large = True
                    raise HTTPException(413, "API request body is too large")
            return message

        async def limited_send(message: Message) -> None:
            nonlocal rejected
            if too_large:
                if not rejected:
                    rejected = True
                    await UploadGuardMiddleware._reject(
                        scope, receive, send, "API request body is too large", 413
                    )
                return
            await send(message)

        await self.app(scope, limited_receive, limited_send)


class SameOriginMiddleware:
    """Reject browser-originated mutations from another origin, including subdomains."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    @staticmethod
    def _matches_origin(raw: bytes, scope: Scope, *, referrer: bool = False) -> bool:
        headers = scope.get("headers", [])
        hosts = [value for name, value in headers if name.lower() == b"host"]
        if len(hosts) != 1:
            return False
        try:
            origin = urlsplit(raw.decode("ascii"))
            host = urlsplit("//" + hosts[0].decode("ascii"))
            scheme = scope.get("scheme", "http")
            default_port = 443 if scheme == "https" else 80
            return (
                origin.scheme == scheme
                and origin.hostname == host.hostname
                and (origin.port if origin.port is not None else default_port)
                == (host.port if host.port is not None else default_port)
                and (referrer or (origin.path in {"", "/"} and not origin.query))
                and not origin.fragment
                and origin.username is None
                and host.username is None
                and not host.path
                and not host.query
                and not host.fragment
                and host.hostname is not None
            )
        except UnicodeError, ValueError:
            return False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope.get("path", "").startswith("/api/")
            and scope.get("method") in {"POST", "PUT", "PATCH", "DELETE"}
        ):
            raw_headers = scope.get("headers", [])
            headers = dict(raw_headers)
            origins = [
                value for name, value in raw_headers if name.lower() == b"origin"
            ]
            referrers = [
                value for name, value in raw_headers if name.lower() == b"referer"
            ]
            if origins:
                same = len(origins) == 1 and self._matches_origin(origins[0], scope)
            elif headers.get(b"sec-fetch-site") in {b"cross-site", b"same-site"}:
                # SameSite cookies include sibling subdomains. Without Origin,
                # Fetch Metadata must not treat those siblings as trusted.
                same = False
            elif referrers:
                same = len(referrers) == 1 and self._matches_origin(
                    referrers[0], scope, referrer=True
                )
            else:
                # CLI/API clients do not send browser-origin headers.
                same = True
            if not same:
                await UploadGuardMiddleware._reject(
                    scope, receive, send, "Cross-origin requests are not allowed", 403
                )
                return
        await self.app(scope, receive, send)


class UploadGuardMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        sessions: SessionManager,
        upload_limit: Callable[[], int],
        max_concurrent: Callable[[], int],
        bandwidth=None,
    ) -> None:
        self.app = app
        self.sessions = sessions
        self.upload_limit = upload_limit
        self.max_concurrent = max_concurrent
        self.slots = ResizableSemaphore(max_concurrent())
        self.bandwidth = bandwidth

    @staticmethod
    async def _reject(
        scope: Scope, receive: Receive, send: Send, detail: str, code: int
    ) -> None:
        response = JSONResponse(
            {"status": detail, "detail": detail},
            status_code=code,
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
            },
        )
        await response(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("path") != "/api/upload"
            or scope.get("method") != "POST"
        ):
            await self.app(scope, receive, send)
            return

        headers = scope.get("headers", [])
        if not _authenticated(scope, self.sessions):
            await self._reject(scope, receive, send, "Not authenticated", 401)
            return

        # Both limits follow the settings, which can change while the server runs.
        body_limit = self.upload_limit() + 2 * 1024**2
        lengths = [value for key, value in headers if key.lower() == b"content-length"]
        if lengths:
            try:
                parsed = [int(value) for value in lengths]
                if len(set(parsed)) != 1 or parsed[0] < 0:
                    raise ValueError("Invalid Content-Length")
            except ValueError:
                await self._reject(scope, receive, send, "Invalid Content-Length", 400)
                return
            if parsed[0] > body_limit:
                await self._reject(
                    scope, receive, send, "Upload body is too large", 413
                )
                return

        body_bytes = 0
        too_large = False
        response_started = False
        rejected = False

        async def bounded_receive() -> Message:
            nonlocal body_bytes, too_large
            message = await receive()
            if message["type"] == "http.request":
                body_bytes += len(message.get("body", b""))
                if body_bytes > body_limit:
                    too_large = True
                    # Starlette's multipart parser closes all files already
                    # opened when this exact exception type is raised.
                    raise MultiPartException("Upload body is too large")
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal response_started, rejected
            if too_large:
                if not rejected:
                    rejected = True
                    await self._reject(
                        scope, receive, send, "Upload body is too large", 413
                    )
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        self.slots.set_limit(self.max_concurrent())
        async with self.slots:
            try:
                from tgdrive.web.file_bandwidth import PacedReceive

                reader = (
                    PacedReceive(bounded_receive, self.bandwidth.download)
                    if self.bandwidth is not None
                    else bounded_receive
                )
                await self.app(scope, reader, guarded_send)
            except MultiPartException:
                if too_large and not response_started and not rejected:
                    await self._reject(
                        scope, receive, send, "Upload body is too large", 413
                    )
                else:
                    raise


def security_headers(
    *, secure: bool, embeddable: bool
) -> tuple[tuple[bytes, bytes], ...]:
    """Headers for every answer that does not set its own."""
    frame_ancestors = "*" if embeddable else "'none'"
    headers = {
        # A personal drive stays out of search results even when someone posts a
        # link publicly. A crawler must be able to read this, so robots.txt does
        # not turn it away.
        "x-robots-tag": "noindex",
        "x-content-type-options": "nosniff",
        "referrer-policy": "no-referrer",
        "permissions-policy": (
            "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        ),
        "content-security-policy": (
            "default-src 'self'; base-uri 'none'; object-src 'none'; "
            f"frame-ancestors {frame_ancestors}; "
            "form-action 'self'; "
            "script-src 'self' 'wasm-unsafe-eval'; worker-src 'self' blob:; "
            "style-src 'self'; style-src-elem 'self'; "
            "style-src-attr 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; "
            # Player frame conversion and local subtitle files use
            # in-memory data/blob URLs. No remote origin is permitted.
            "connect-src 'self' data: blob:"
        ),
    }
    if not embeddable:
        headers["x-frame-options"] = "DENY"
    if secure:
        headers["strict-transport-security"] = "max-age=31536000; includeSubDomains"
    return tuple(
        (name.encode("latin-1"), value.encode("latin-1"))
        for name, value in headers.items()
    )


class SecurityHeadersMiddleware:
    """Set headers directly in ASGI without buffering streaming response bodies."""

    def __init__(self, app: ASGIApp, *, secure: bool) -> None:
        self.app = app
        self._defaults = security_headers(secure=secure, embeddable=False)
        self._embed_defaults = security_headers(secure=secure, embeddable=True)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower() != b"alt-svc"
                ]
                present = {name.lower() for name, _ in headers}
                # Keep the established HTTPS route instead of advertising an
                # alternative whose UDP path may be unavailable. The deployment
                # edge must preserve this policy after proxy-generated headers.
                headers.append((b"alt-svc", b"clear"))
                embeddable = (
                    getattr(scope.get("route"), "path", None) == "/embed"
                    and message["status"] == 200
                )
                headers.extend(
                    row
                    for row in (self._embed_defaults if embeddable else self._defaults)
                    if row[0] not in present
                )
                path = scope.get("path", "")
                if b"cache-control" in present:
                    pass
                elif path.startswith("/api/") or (
                    # During an update a page can ask for a file that this
                    # version does not have. Caches must not remember that.
                    path.startswith(("/assets/", "/static/"))
                    and message["status"] >= 400
                ):
                    headers.append((b"cache-control", b"no-store"))
                elif path.startswith("/static/"):
                    headers.append((b"cache-control", b"public, max-age=3600"))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, with_headers)

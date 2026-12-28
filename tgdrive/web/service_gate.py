"""Answer requests while the drive opens, and end media streams when it stops."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import (
    AbstractAsyncContextManager,
    asynccontextmanager,
    contextmanager,
)

from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tgdrive.core import heap
from tgdrive.observability.traffic import FILE_STREAM_ROUTES
from tgdrive.webdav.paths import is_webdav

logger = logging.getLogger(__name__)
# Short responses can still finish; players and browsers resume longer ones.
STREAM_GRACE_SECONDS = 2.0
_STATIC_PATHS = ("/assets/", "/static/", "/third-party/")
_STARTING_DETAIL = "TGDrive is starting. Try again in a few seconds."
# The page reloads itself, so an open tab continues where it was.
_STARTING_PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta http-equiv="refresh" content="3">
<title>TGDrive is starting</title>
<link rel="icon" type="image/svg+xml" href="/static/brand/favicon.svg">
<main style="max-width:32rem;margin:20vh auto 0;padding:0 1rem;text-align:center;\
font-family:system-ui,sans-serif">
<h1 style="font-size:1.25rem">TGDrive is starting</h1>
<p>This page opens on its own in a few seconds.</p>
</main>
</html>
"""


class ServiceGate:
    """Whether the drive is still opening, and which streams must end on stop."""

    def __init__(self) -> None:
        self.starting = False
        self._stopping = False
        self._streams_ended = False
        self._streams: set[asyncio.Event] = set()

    def begin_shutdown(self) -> None:
        """End media streams soon, so one open video cannot hold up a restart."""
        if not self._stopping:
            self._stopping = True
            asyncio.get_running_loop().call_later(
                STREAM_GRACE_SECONDS, self._end_streams
            )

    def _end_streams(self) -> None:
        self._streams_ended = True
        if self._streams:
            logger.info("Ending %d media stream(s) for shutdown", len(self._streams))
        for ended in self._streams:
            ended.set()

    @contextmanager
    def stream(self) -> Iterator[asyncio.Event]:
        """An event that is set when this stream has to end."""
        ended = asyncio.Event()
        if self._streams_ended:
            ended.set()
        self._streams.add(ended)
        try:
            yield ended
        finally:
            self._streams.discard(ended)

    @asynccontextmanager
    async def background_start(
        self,
        services: AbstractAsyncContextManager[None],
        *,
        on_failure: Callable[[], None],
    ) -> AsyncIterator[None]:
        """Open the web port at once while ``services`` starts behind this gate."""
        closing = asyncio.Event()

        async def run() -> None:
            async with services:
                heap.settle()
                self.starting = False
                await closing.wait()

        def finished(task: asyncio.Task[None]) -> None:
            if closing.is_set() or task.cancelled():
                return
            # The process cannot serve the drive; let the container restart it.
            logger.critical("TGDrive could not start", exc_info=task.exception())
            on_failure()

        self.starting = True
        task = asyncio.create_task(run(), name="tgdrive-services")
        task.add_done_callback(finished)
        try:
            yield
        finally:
            failed = task.done()
            closing.set()
            if self.starting:
                task.cancel()
            await asyncio.wait({task})
            if not failed and not task.cancelled():
                task.result()


class ServiceGateMiddleware:
    def __init__(self, app: ASGIApp, *, gate: ServiceGate) -> None:
        self.app = app
        self.gate = gate

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if (
            self.gate.starting
            and path != "/health/live"
            and not path.startswith(_STATIC_PATHS)
        ):
            await self._starting_response(path)(scope, receive, send)
            return
        if scope.get("method") == "GET" and (
            path in FILE_STREAM_ROUTES or is_webdav(path)
        ):
            await self._stream(scope, receive, send)
            return
        await self.app(scope, receive, send)

    @staticmethod
    def _starting_response(path: str) -> Response:
        if path == "/healthz":
            return JSONResponse({"status": "starting"})
        if path == "/health/ready":
            return JSONResponse({"status": "not ready"}, status_code=503)
        headers = {"Cache-Control": "no-store", "Retry-After": "3"}
        if path == "/file" or path.startswith("/api/"):
            return JSONResponse(
                {
                    "status": _STARTING_DETAIL,
                    "detail": _STARTING_DETAIL,
                    "code": "STARTING",
                },
                status_code=503,
                headers=headers,
            )
        return HTMLResponse(_STARTING_PAGE, status_code=503, headers=headers)

    async def _stream(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def read() -> Message:
            # A stopping server looks like a closed connection, which every
            # reader already handles by releasing its Telegram work.
            receiving = asyncio.ensure_future(receive())
            stopping = asyncio.ensure_future(ended.wait())
            try:
                await asyncio.wait(
                    {receiving, stopping}, return_when=asyncio.FIRST_COMPLETED
                )
                if receiving.done():
                    return receiving.result()
                return {"type": "http.disconnect"}
            finally:
                receiving.cancel()
                stopping.cancel()

        with self.gate.stream() as ended:
            await self.app(scope, read, send)

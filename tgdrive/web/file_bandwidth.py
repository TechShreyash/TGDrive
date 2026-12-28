"""Pace explicit file routes without buffering a response or changing its owner."""

from __future__ import annotations

import asyncio

from tgdrive.observability.traffic import FILE_STREAM_ROUTES, PREVIEW_IMAGE_ROUTES
from tgdrive.transfers.bandwidth import PayloadBudget
from tgdrive.webdav.paths import is_webdav

FILE_DELIVERY_CHECK = "tgdrive.file_delivery_check"
DELIVERY_RECHECK_SECONDS = 0.5
FILE_ROUTES = frozenset(
    {
        "/api/v1/books",
        "/api/v1/replica/file",
        *FILE_STREAM_ROUTES,
        *PREVIEW_IMAGE_ROUTES,
    }
)


async def paced_body(body: bytes, budget: PayloadBudget | None):
    offset = 0
    while offset < len(body):
        size = min(
            len(body) - offset, budget.quantum() if budget is not None else len(body)
        )
        block = body[offset : offset + size]
        if budget is not None:
            await budget.acquire(len(block))
        offset += size
        yield block


class PacedReceive:
    def __init__(self, receive, budget: PayloadBudget):
        self.receive, self.budget = receive, budget
        self.pending = None
        self.offset = 0

    async def __call__(self):
        if self.pending is None:
            self.pending = await self.receive()
            self.offset = 0
        message = self.pending
        body = message.get("body", b"")
        if message["type"] != "http.request" or not body:
            self.pending = None
            return message
        stop = min(len(body), self.offset + self.budget.quantum())
        block = body[self.offset : stop]
        await self.budget.acquire(len(block))
        self.offset = stop
        result = {
            **message,
            "body": block,
            "more_body": stop < len(body) or message.get("more_body", False),
        }
        if stop == len(body):
            self.pending = None
        return result


class FileBandwidthMiddleware:
    def __init__(self, app, *, bandwidth):
        self.app, self.bandwidth = app, bandwidth

    async def __call__(self, scope, receive, send):
        if (
            self.bandwidth is None
            or scope["type"] != "http"
            or scope.get("method") != "GET"
            or (
                scope.get("path") not in FILE_ROUTES
                and not is_webdav(scope.get("path", ""))
            )
        ):
            return await self.app(scope, receive, send)
        scope = {
            **scope,
            "extensions": {
                k: v
                for k, v in scope.get("extensions", {}).items()
                if k != "http.response.pathsend"
            },
        }
        messages = []
        condition = asyncio.Condition()
        disconnected = asyncio.Event()
        success = False
        headers_started_at: float | None = None
        clock = asyncio.get_running_loop().time

        async def relay():
            # Only this task reads upstream; StreamingResponse receives the relay.
            while True:
                message = await receive()
                async with condition:
                    if message["type"] == "http.disconnect":
                        disconnected.set()
                        condition.notify_all()
                        return
                    while messages:
                        await condition.wait()
                    messages.append(message)
                    condition.notify_all()

        async def read():
            async with condition:
                while not messages and not disconnected.is_set():
                    await condition.wait()
                if messages:
                    message = messages.pop()
                    condition.notify_all()
                    return message
                return {"type": "http.disconnect"}

        async def write(message):
            nonlocal headers_started_at, success
            if message["type"] == "http.response.start":
                success = message["status"] in {200, 206}
                headers_started_at = clock()
            if (
                success
                and message["type"] == "http.response.body"
                and message.get("body")
            ):
                body = message["body"]
                offset = 0
                authorize = scope.get(FILE_DELIVERY_CHECK)
                checked_at = (
                    headers_started_at if headers_started_at is not None else clock()
                )
                headers_started_at = None
                async for block in paced_body(body, self.bandwidth.upload):
                    # The reader checked this ASGI message. Check again if
                    # pacing or downstream backpressure delays its delivery.
                    if (
                        authorize is not None
                        and clock() - checked_at >= DELIVERY_RECHECK_SECONDS
                    ):
                        await authorize()
                        checked_at = clock()
                    offset += len(block)
                    await send(
                        {
                            **message,
                            "body": block,
                            "more_body": offset < len(body)
                            or message.get("more_body", False),
                        }
                    )
            else:
                await send(message)

        pump = asyncio.create_task(relay())
        closed = asyncio.create_task(disconnected.wait())
        application = asyncio.create_task(self.app(scope, read, write))
        try:
            await asyncio.wait(
                (application, closed, pump), return_when=asyncio.FIRST_COMPLETED
            )
            if pump.done() and not disconnected.is_set():
                await pump
            if disconnected.is_set():
                if not application.done():
                    application.cancel()
                try:
                    await application
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if current is not None and current.cancelling() > 0:
                        raise
            else:
                await application
        finally:
            for task in (pump, closed, application):
                task.cancel()
            await asyncio.gather(pump, closed, application, return_exceptions=True)

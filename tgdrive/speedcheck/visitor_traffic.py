"""Bound the test bytes between the server and visitors of a public demo.

Every visitor may measure their own connection, but all of them share one small
server: few transfers run at the same time, none for long, and one address gets
only a limited number of them.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress

from fastapi import Request
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from tgdrive.core.security import LoginLimiter, client_group
from tgdrive.settings.managed_settings import SettingsProblem

MAX_DOWNLOAD = 8 * 1024**2
MAX_UPLOAD = 2 * 1024**2
AT_THE_SAME_TIME = 2
LONGEST_SECONDS = 10.0
# One measurement needs three requests, so this is ten of them in five minutes.
REQUESTS_PER_ADDRESS = 30
WINDOW_SECONDS = 300


def _refused(
    detail: str, code: str, status: int = 429, retry_after: int | None = None
) -> SettingsProblem:
    problem = SettingsProblem(detail, code=code, status=status)
    problem.retry_after = retry_after
    return problem


class _BoundedStream(StreamingResponse):
    """Holds a place only while it sends, so an unread answer cannot keep it."""

    places: asyncio.Semaphore

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async with self.places:
            # The server closes a connection whose answer is not complete.
            with suppress(TimeoutError):
                async with asyncio.timeout(LONGEST_SECONDS):
                    await super().__call__(scope, receive, send)


class VisitorTraffic:
    def __init__(self) -> None:
        self.places = asyncio.Semaphore(AT_THE_SAME_TIME)
        self._requests = LoginLimiter(REQUESTS_PER_ADDRESS, WINDOW_SECONDS)

    def _admit(self, request: Request) -> None:
        address = client_group(request.client.host if request.client else "unknown")
        decision = self._requests.check(address)
        if not decision.allowed:
            raise _refused(
                "Too many connection tests from your network.",
                "SPEED_CHECK_LIMIT",
                retry_after=decision.retry_after,
            )
        if self.places.locked():
            # The page asks again shortly; this does not count as a request.
            raise _refused(
                "Other visitors are testing their connection.",
                "SPEED_CHECK_BUSY",
                retry_after=1,
            )
        self._requests.failure(address)

    def download(
        self, request: Request, size: int, body: AsyncIterator[bytes]
    ) -> StreamingResponse:
        if size > MAX_DOWNLOAD:
            raise _refused("The test is too large.", "SPEED_CHECK_TOO_LARGE", 413)
        self._admit(request)
        response = _BoundedStream(body)
        response.places = self.places
        return response

    async def upload(self, request: Request) -> int:
        """Count and forget the bytes of one visitor."""
        self._admit(request)
        received = 0
        try:
            async with self.places, asyncio.timeout(LONGEST_SECONDS):
                async for block in request.stream():
                    received += len(block)
                    if received > MAX_UPLOAD:
                        raise _refused(
                            "The test is too large.", "SPEED_CHECK_TOO_LARGE", 413
                        )
        except TimeoutError:
            raise _refused(
                "The test took too long.", "SPEED_CHECK_TOO_SLOW", 408
            ) from None
        return received

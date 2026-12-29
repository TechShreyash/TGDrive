"""One authenticated WebDAV request, and how to refuse one."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from starlette.requests import Request

from tgdrive.webdav.passwords import AppPassword, WebDavAccess
from tgdrive.webdav.xml import MAX_REQUEST_BYTES


class Refused(Exception):
    """An answer with a status that the client understands and text for its log."""

    def __init__(
        self,
        status: int,
        detail: str,
        *,
        condition: str = "",
        address: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status = status
        # The precondition of RFC 4918 that failed, and the item that is the reason.
        self.condition = condition
        self.address = address
        self.headers = headers or {}


@dataclass(frozen=True, slots=True)
class Call:
    request: Request
    runtime: Any
    access: WebDavAccess
    password: AppPassword
    # As the client sent them: its answers must repeat the same address.
    names: list[str]
    writes: bool = False

    def check_access(self) -> None:
        """End a long request at once when its password is revoked."""
        if not self.access.allows(self.password.id, write=self.writes):
            raise PermissionError("The app password was revoked")


async def request_body(request: Request) -> bytes:
    """A small XML request. Files never come through here."""
    body = bytearray()
    async for block in request.stream():
        body += block
        if len(body) > MAX_REQUEST_BYTES:
            raise Refused(413, "The request is too large.")
    return bytes(body)

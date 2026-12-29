"""A small HTTP/1.1 client that keeps connections open and times the first byte."""

from __future__ import annotations

import asyncio
import json
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

BLOCK = 256 * 1024
LOST = (ConnectionError, asyncio.IncompleteReadError)
#: Everything that a load test counts as a failed request instead of ending.
FAILED = (OSError, TimeoutError, asyncio.IncompleteReadError, ValueError)


@dataclass(frozen=True)
class Answer:
    status: int
    headers: dict[str, str]
    body: bytes
    #: Bytes received, also when a sink took them instead of ``body``.
    size: int
    seconds: float
    #: Until the first byte of the body, or of the headers without a body.
    first_byte: float

    def json(self) -> Any:
        return json.loads(self.body)


@dataclass
class Target:
    """The private instance under test and the session that the suite uses."""

    url: str
    cookie: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        parts = urlsplit(self.url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("Use an address like http://127.0.0.1:8000")
        if parts.path.strip("/") or parts.query or parts.username:
            raise ValueError("Use only the scheme, host and port of the address")
        self.tls = parts.scheme == "https"
        self.host = parts.hostname
        self.port = parts.port or (443 if self.tls else 80)
        self.authority = parts.netloc
        self.origin = f"{parts.scheme}://{parts.netloc}"

    def connect(self) -> Connection:
        return Connection(self)

    async def login(self, password: str) -> None:
        connection = self.connect()
        answer = await connection.request(
            "POST", "/api/checkPassword", {"pass": password}
        )
        connection.close()
        cookie = answer.headers.get("set-cookie", "").split(";")[0]
        if answer.status != 200 or not cookie:
            raise SystemExit("TGDrive did not accept the password.")
        self.cookie = cookie


class Connection:
    """One kept-alive connection, like one tab of a browser."""

    def __init__(self, target: Target) -> None:
        self.target = target
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._received = 0

    async def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        headers: dict[str, str] | None = None,
        seconds: float = 30,
        sink: Callable[[bytes], object] | None = None,
    ) -> Answer:
        """Send one request; a kept connection that the server closed is reopened."""
        fields = {
            "Host": self.target.authority,
            "Origin": self.target.origin,
            "Cookie": self.target.cookie,
            **(headers or {}),
        }
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
            fields["Content-Type"] = "application/json"
        if method != "GET":
            fields["Content-Length"] = str(len(body or b""))
        lines = [f"{method} {path} HTTP/1.1"]
        lines += [f"{name}: {value}" for name, value in fields.items() if value]
        message = "\r\n".join([*lines, "", ""]).encode() + (body or b"")
        started = time.perf_counter()
        reused = self._writer is not None
        try:
            async with asyncio.timeout(seconds):
                try:
                    return await self._exchange(method, message, started, sink)
                except LOST:
                    self.close()
                    # A sink keeps what it got, so a second try would double it.
                    if not reused or self._received:
                        raise
                    return await self._exchange(method, message, started, sink)
        except BaseException:
            self.close()
            raise

    async def _exchange(
        self,
        method: str,
        message: bytes,
        started: float,
        sink: Callable[[bytes], object] | None,
    ) -> Answer:
        if self._writer is None or self._reader is None:
            self._reader, self._writer = await asyncio.open_connection(
                self.target.host,
                self.target.port,
                ssl=ssl.create_default_context() if self.target.tls else None,
                limit=2 * BLOCK,
            )
        reader, writer = self._reader, self._writer
        self._received = 0
        writer.write(message)
        await writer.drain()
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        first_byte = time.perf_counter() - started
        status_line, *rows = head.rstrip("\r\n").split("\r\n")
        headers = {
            name.strip().lower(): value.strip()
            for name, _, value in (row.partition(":") for row in rows)
        }
        status = int(status_line.split()[1])
        kept: list[bytes] = []
        size = 0
        if method != "HEAD" and status not in {204, 304}:
            async for block in _body(reader, headers):
                if not size:
                    # The headers can come long before the file does.
                    first_byte = time.perf_counter() - started
                size += len(block)
                self._received = size
                (sink or kept.append)(block)
        if headers.get("connection", "").lower() == "close":
            self.close()
        return Answer(
            status,
            headers,
            b"".join(kept),
            size,
            time.perf_counter() - started,
            first_byte,
        )

    def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
        self._reader = self._writer = None


async def _body(reader: asyncio.StreamReader, headers: dict[str, str]):
    if "chunked" in headers.get("transfer-encoding", "").lower():
        while length := int((await reader.readline()).split(b";")[0], 16):
            async for block in _exactly(reader, length):
                yield block
            await reader.readline()
        await reader.readline()
    else:
        async for block in _exactly(reader, int(headers.get("content-length", "0"))):
            yield block


async def _exactly(reader: asyncio.StreamReader, length: int):
    while length:
        block = await reader.read(min(length, BLOCK))
        if not block:
            raise ConnectionError("The answer ended early")
        length -= len(block)
        yield block

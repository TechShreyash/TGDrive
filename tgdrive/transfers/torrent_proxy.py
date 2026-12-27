"""Loopback-only HTTP/CONNECT validating proxy for aria2c HTTP(S) traffic."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import re
import secrets
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from tgdrive.transfers.remote import address_is_forbidden

MAX_REQUEST_LINE_BYTES = 8 * 1024
MAX_HEADER_BYTES = 64 * 1024
MAX_REQUEST_BODY_BYTES = 1 * 1024 * 1024
CONNECT_TIMEOUT_SECONDS = 10.0
READ_TIMEOUT_SECONDS = 15.0
RELAY_IDLE_TIMEOUT_SECONDS = 60.0
RELAY_CHUNK_BYTES = 64 * 1024

_SUPPORTED_HTTP_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS"})
_HOP_BY_HOP_HEADERS = frozenset(
    {"connection", "keep-alive", "proxy-authorization", "proxy-connection", "host"}
)

type Resolver = Callable[[str, int], Awaitable[list[str]]]
type ForbiddenCheck = Callable[[str], bool]


class _ProxyError(Exception):
    def __init__(self, status: int, reason: str) -> None:
        self.status = status
        self.reason = reason
        super().__init__(reason)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _validate_hostname(host: str) -> str:
    if (
        not host
        or len(host) > 253
        or _has_control_chars(host)
        or any(ch in host for ch in " \t@/?#\\,[]:")
    ):
        raise _ProxyError(400, "Bad Request")
    return host


async def _default_resolve(host: str, port: int) -> list[str]:
    answers = await asyncio.get_running_loop().getaddrinfo(
        host, port, family=socket.AF_INET, type=socket.SOCK_STREAM
    )
    return [str(item[4][0]) for item in answers]


def _parse_connect_target(target: str) -> tuple[str, int]:
    if not target or _has_control_chars(target):
        raise _ProxyError(400, "Bad Request")
    if any(ch in target for ch in "@/?#\\ "):
        raise _ProxyError(400, "Bad Request")
    if target.startswith("["):
        raise _ProxyError(400, "Bad Request")
    host, sep, port_text = target.rpartition(":")
    if not sep or not port_text.isdigit():
        raise _ProxyError(400, "Bad Request")
    port = int(port_text)
    if not 1 <= port <= 65535:
        raise _ProxyError(400, "Bad Request")
    return _validate_hostname(host), port


def _parse_http_target(target: str) -> tuple[str, int, str, str]:
    if not target or _has_control_chars(target):
        raise _ProxyError(400, "Bad Request")
    try:
        parsed = urlsplit(target)
        port = parsed.port if parsed.port is not None else 80
    except ValueError:
        raise _ProxyError(400, "Bad Request") from None
    if (
        parsed.scheme.lower() != "http"
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.hostname
        or not 1 <= port <= 65535
        or ":" in parsed.hostname
    ):
        raise _ProxyError(400, "Bad Request")
    host = _validate_hostname(parsed.hostname)
    origin_path = parsed.path or "/"
    if parsed.query:
        origin_path = f"{origin_path}?{parsed.query}"
    return host, port, parsed.netloc, origin_path


async def _send_error(writer: asyncio.StreamWriter, status: int, reason: str) -> None:
    if writer.is_closing():
        return
    body = f"{status} {reason}\n".encode("ascii", "replace")
    response = (
        f"HTTP/1.1 {status} {reason}\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("ascii") + body
    with contextlib.suppress(OSError):
        writer.write(response)
        await writer.drain()


async def _pipe(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    idle_timeout_seconds: float | None,
    on_activity: Callable[[], None] = lambda: None,
) -> None:
    try:
        while True:
            chunk = await asyncio.wait_for(
                reader.read(RELAY_CHUNK_BYTES), timeout=idle_timeout_seconds
            )
            if not chunk:
                break
            on_activity()
            writer.write(chunk)
            await asyncio.wait_for(writer.drain(), timeout=idle_timeout_seconds)
            on_activity()
    except OSError, TimeoutError, asyncio.CancelledError:
        pass
    finally:
        if not writer.is_closing():
            with contextlib.suppress(OSError):
                if writer.can_write_eof():
                    writer.write_eof()


class LoopbackValidatingProxy:
    """Loopback HTTP/CONNECT proxy that validates resolved IPv4 addresses."""

    def __init__(
        self,
        *,
        resolver: Resolver | None = None,
        allow_private: bool = False,
        is_forbidden: ForbiddenCheck | None = None,
        connect_timeout_seconds: float = CONNECT_TIMEOUT_SECONDS,
        read_timeout_seconds: float = READ_TIMEOUT_SECONDS,
        relay_timeout_seconds: float = RELAY_IDLE_TIMEOUT_SECONDS,
        max_request_line_bytes: int = MAX_REQUEST_LINE_BYTES,
        max_header_bytes: int = MAX_HEADER_BYTES,
    ) -> None:
        self._resolver: Resolver = resolver or _default_resolve
        if is_forbidden is not None:
            self._is_forbidden: ForbiddenCheck = is_forbidden
        elif allow_private:
            self._is_forbidden = lambda _ip: False
        else:
            self._is_forbidden = address_is_forbidden
        self._connect_timeout_seconds = connect_timeout_seconds
        self._read_timeout_seconds = read_timeout_seconds
        self._relay_timeout_seconds = relay_timeout_seconds
        self._max_request_line_bytes = max_request_line_bytes
        self._max_header_bytes = max_header_bytes
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        # Unguessable, so torrent metadata cannot name it as a web seed.
        self._padding_host = f"padding-{secrets.token_hex(16)}.invalid"
        self.port: int | None = None

    @property
    def url(self) -> str:
        if self.port is None:
            raise RuntimeError("LoopbackValidatingProxy has not been started.")
        return f"http://127.0.0.1:{self.port}"

    def padding_url(self, size: int) -> str:
        """URL this proxy answers with ``size`` zero bytes and no network access."""
        return f"http://{self._padding_host}/{size}"

    async def start(self) -> LoopbackValidatingProxy:
        if self._server is not None:
            return self
        self._server = await asyncio.start_server(
            self._on_client, "127.0.0.1", 0, limit=self._max_request_line_bytes + 2
        )
        sockets = self._server.sockets
        self.port = sockets[0].getsockname()[1] if sockets else None
        return self

    async def close(self) -> None:
        server, self._server = self._server, None
        self.port = None
        if server is not None:
            server.close()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if server is not None:
            await server.wait_closed()

    async def __aenter__(self) -> LoopbackValidatingProxy:
        return await self.start()

    async def __aexit__(self, *_args: object) -> None:
        await self.close()

    def _on_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.create_task(self._handle_client(reader, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _resolve_and_validate(self, host: str, port: int) -> list[str]:
        try:
            answers = await asyncio.wait_for(
                self._resolver(host, port), timeout=self._connect_timeout_seconds
            )
        except OSError, TimeoutError:
            raise _ProxyError(502, "Bad Gateway") from None
        if not answers:
            raise _ProxyError(502, "Bad Gateway")
        validated: list[str] = []
        for raw_ip in answers:
            try:
                address = ipaddress.IPv4Address(raw_ip)
            except ValueError:
                raise _ProxyError(403, "Forbidden") from None
            ip_text = str(address)
            if self._is_forbidden(ip_text):
                raise _ProxyError(403, "Forbidden")
            validated.append(ip_text)
        return list(dict.fromkeys(validated))

    async def _connect(
        self, addresses: list[str], port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Try each validated address in turn within one connect timeout."""
        share = self._connect_timeout_seconds / len(addresses)
        failure: OSError | None = None
        for address in addresses:
            try:
                async with asyncio.timeout(share):
                    return await asyncio.open_connection(address, port)
            except OSError as error:
                failure = error
        raise failure or OSError("no address to connect to")

    async def _read_request_head(
        self, reader: asyncio.StreamReader
    ) -> tuple[str, str, list[tuple[str, str]]]:
        try:
            raw_line = await asyncio.wait_for(
                reader.readline(), timeout=self._read_timeout_seconds
            )
        except ValueError:
            raise _ProxyError(414, "URI Too Long") from None
        if not raw_line:
            raise _ProxyError(400, "Bad Request")
        if len(raw_line) > self._max_request_line_bytes:
            raise _ProxyError(414, "URI Too Long")
        if not raw_line.endswith(b"\n"):
            raise _ProxyError(400, "Bad Request")
        line = raw_line.decode("latin-1").rstrip("\r\n")
        if _has_control_chars(line):
            raise _ProxyError(400, "Bad Request")
        parts = line.split(" ")
        if len(parts) != 3:
            raise _ProxyError(400, "Bad Request")
        method, target, version = parts
        if version not in {"HTTP/1.0", "HTTP/1.1"}:
            raise _ProxyError(400, "Bad Request")

        headers: list[tuple[str, str]] = []
        total_bytes = 0
        while True:
            try:
                raw_header = await asyncio.wait_for(
                    reader.readline(), timeout=self._read_timeout_seconds
                )
            except ValueError:
                raise _ProxyError(431, "Request Header Fields Too Large") from None
            if not raw_header:
                raise _ProxyError(400, "Bad Request")
            total_bytes += len(raw_header)
            if total_bytes > self._max_header_bytes:
                raise _ProxyError(431, "Request Header Fields Too Large")
            if raw_header in (b"\r\n", b"\n"):
                break
            header_line = raw_header.decode("latin-1").rstrip("\r\n")
            if _has_control_chars(header_line) or ":" not in header_line:
                raise _ProxyError(400, "Bad Request")
            name, value = header_line.split(":", 1)
            headers.append((name.strip(), value.strip()))
        return method.upper(), target, headers

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        upstream_writer: asyncio.StreamWriter | None = None
        try:
            peer = writer.get_extra_info("peername")
            if peer is not None and peer[0] != "127.0.0.1":
                return
            method, target, headers = await self._read_request_head(reader)
            if method == "CONNECT":
                host, port = _parse_connect_target(target)
                upstream_reader, upstream_writer = await self._connect(
                    await self._resolve_and_validate(host, port), port
                )
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await self._relay_bidirectional(
                    reader, writer, upstream_reader, upstream_writer
                )
                return

            if method not in _SUPPORTED_HTTP_METHODS:
                raise _ProxyError(405, "Method Not Allowed")

            host, port, netloc, origin_path = _parse_http_target(target)
            if host == self._padding_host:
                await self._send_padding(writer, origin_path, headers)
                return
            addresses = await self._resolve_and_validate(host, port)
            content_length: int | None = None
            filtered_headers: list[tuple[str, str]] = []
            for name, value in headers:
                lower = name.lower()
                if lower in _HOP_BY_HOP_HEADERS:
                    continue
                if lower == "transfer-encoding":
                    raise _ProxyError(400, "Bad Request")
                if lower == "content-length":
                    if content_length is not None or not value.isdigit():
                        raise _ProxyError(400, "Bad Request")
                    content_length = int(value)
                    if content_length > MAX_REQUEST_BODY_BYTES:
                        raise _ProxyError(413, "Payload Too Large")
                filtered_headers.append((name, value))
            body_length = content_length or 0

            upstream_reader, upstream_writer = await self._connect(addresses, port)

            request_lines = [
                f"{method} {origin_path} HTTP/1.1",
                f"Host: {netloc}",
                *(f"{name}: {value}" for name, value in filtered_headers),
                "Connection: close",
                "",
                "",
            ]
            upstream_writer.write("\r\n".join(request_lines).encode("latin-1"))
            if body_length > 0:
                body = await asyncio.wait_for(
                    reader.readexactly(body_length), timeout=self._read_timeout_seconds
                )
                upstream_writer.write(body)
            await asyncio.wait_for(
                upstream_writer.drain(), timeout=self._connect_timeout_seconds
            )
            await _pipe(upstream_reader, writer, self._relay_timeout_seconds)
        except _ProxyError as error:
            await _send_error(writer, error.status, error.reason)
        except OSError, TimeoutError, asyncio.IncompleteReadError:
            await _send_error(writer, 502, "Bad Gateway")
        finally:
            if upstream_writer is not None:
                upstream_writer.close()
                with contextlib.suppress(OSError, asyncio.CancelledError):
                    await upstream_writer.wait_closed()
            writer.close()
            with contextlib.suppress(OSError, asyncio.CancelledError):
                await writer.wait_closed()

    async def _send_padding(
        self,
        writer: asyncio.StreamWriter,
        origin_path: str,
        headers: list[tuple[str, str]],
    ) -> None:
        path = re.fullmatch(r"/([0-9]{1,19})", origin_path)
        if path is None:
            raise _ProxyError(404, "Not Found")
        size = int(path[1])
        start, end, status = 0, size - 1, "200 OK"
        for name, value in headers:
            if name.lower() == "range" and (
                span := re.fullmatch(r"bytes=([0-9]{1,19})-([0-9]{0,19})", value)
            ):
                start, end = int(span[1]), min(end, int(span[2] or end))
                status = "206 Partial Content"
        if start > end:
            raise _ProxyError(416, "Range Not Satisfiable")
        remaining = end - start + 1
        writer.write(
            (
                f"HTTP/1.1 {status}\r\n"
                f"Content-Length: {remaining}\r\n"
                f"Content-Range: bytes {start}-{end}/{size}\r\n"
                "Accept-Ranges: bytes\r\n"
                "Connection: close\r\n"
                "\r\n"
            ).encode("ascii")
        )
        while remaining:
            chunk = min(RELAY_CHUNK_BYTES, remaining)
            writer.write(bytes(chunk))
            await asyncio.wait_for(writer.drain(), timeout=self._relay_timeout_seconds)
            remaining -= chunk

    async def _relay_bidirectional(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        upstream_reader: asyncio.StreamReader,
        upstream_writer: asyncio.StreamWriter,
    ) -> None:
        loop = asyncio.get_running_loop()
        pipes: list[asyncio.Task[None]] = []
        try:
            # One deadline for both directions: a TLS download sends nothing
            # upstream while its response is still arriving.
            async with asyncio.timeout(self._relay_timeout_seconds) as idle:

                def active() -> None:
                    if not idle.expired():
                        idle.reschedule(loop.time() + self._relay_timeout_seconds)

                pipes = [
                    asyncio.create_task(
                        _pipe(client_reader, upstream_writer, None, active)
                    ),
                    asyncio.create_task(
                        _pipe(upstream_reader, client_writer, None, active)
                    ),
                ]
                await asyncio.wait(pipes, return_when=asyncio.FIRST_COMPLETED)
        except TimeoutError:
            pass
        finally:
            for pipe in pipes:
                pipe.cancel()
            await asyncio.gather(*pipes, return_exceptions=True)

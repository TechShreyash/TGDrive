"""Offline tests for the loopback HTTP/CONNECT validating proxy."""

from __future__ import annotations

import asyncio
import socket

import pytest

from tgdrive.transfers.remote import address_is_forbidden
from tgdrive.transfers.torrent_proxy import LoopbackValidatingProxy


async def _start_echo_server():
    """Start a simple loopback TCP server that echoes received bytes."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            while data := await reader.read(4096):
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port


async def _start_http_server(handler):
    """Start a minimal loopback HTTP/1.1 server for proxy tests."""
    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port


async def _send_raw(port: int, payload: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(payload)
        await writer.drain()
        return await asyncio.wait_for(reader.read(), timeout=3)
    finally:
        writer.close()
        await writer.wait_closed()


async def test_plain_http_forwards_origin_form_and_host_header():
    seen: list[bytes] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        request = await reader.readuntil(b"\r\n\r\n")
        seen.append(request)
        body = b"hello from upstream"
        writer.write(
            b"HTTP/1.1 200 OK\r\n"
            + f"Content-Length: {len(body)}\r\n".encode()
            + b"\r\n"
            + body
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    upstream, upstream_port = await _start_http_server(handle)

    async def resolver(host: str, _port: int) -> list[str]:
        assert host == "tracker.public.example"
        return ["127.0.0.1"]

    async with (
        upstream,
        LoopbackValidatingProxy(resolver=resolver, allow_private=True) as proxy,
    ):
        assert proxy.port is not None
        response = await _send_raw(
            proxy.port,
            f"GET http://tracker.public.example:{upstream_port}"
            "/announce?info_hash=abc HTTP/1.1\r\n"
            f"Host: tracker.public.example:{upstream_port}\r\n"
            "Proxy-Connection: keep-alive\r\n"
            "\r\n".encode(),
        )

    assert b"HTTP/1.1 200 OK" in response
    assert response.endswith(b"hello from upstream")
    assert len(seen) == 1
    first_line = seen[0].split(b"\r\n", 1)[0]
    assert first_line == b"GET /announce?info_hash=abc HTTP/1.1"
    assert f"Host: tracker.public.example:{upstream_port}".encode() in seen[0]
    assert b"Connection: close" in seen[0]
    assert b"Proxy-Connection" not in seen[0]


async def test_plain_http_post_forwards_body():
    received_body = b""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        nonlocal received_body
        headers = await reader.readuntil(b"\r\n\r\n")
        assert b"Content-Length: 11" in headers
        received_body = await reader.readexactly(11)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    upstream, upstream_port = await _start_http_server(handle)

    async def resolver(_host: str, _port: int) -> list[str]:
        return ["127.0.0.1"]

    async with (
        upstream,
        LoopbackValidatingProxy(resolver=resolver, allow_private=True) as proxy,
    ):
        assert proxy.port is not None
        response = await _send_raw(
            proxy.port,
            f"POST http://seed.public.example:{upstream_port}/submit HTTP/1.1\r\n"
            f"Host: seed.public.example:{upstream_port}\r\n"
            "Content-Length: 11\r\n"
            "\r\n"
            "hello world".encode(),
        )

    assert received_body == b"hello world"
    assert response.endswith(b"ok")


async def test_connect_tunnel_relays_bytes_bidirectionally():
    echo, echo_port = await _start_echo_server()

    async def resolver(host: str, _port: int) -> list[str]:
        assert host == "secure.public.example"
        return ["127.0.0.1"]

    async with (
        echo,
        LoopbackValidatingProxy(resolver=resolver, allow_private=True) as proxy,
    ):
        assert proxy.port is not None
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        try:
            writer.write(
                f"CONNECT secure.public.example:{echo_port} HTTP/1.1\r\n"
                f"Host: secure.public.example:{echo_port}\r\n"
                "\r\n".encode()
            )
            await writer.drain()
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=3)
            assert head.startswith(b"HTTP/1.1 200 Connection Established")

            writer.write(b"ping-through-tunnel")
            await writer.drain()
            echoed = await asyncio.wait_for(reader.readexactly(19), timeout=3)
            assert echoed == b"ping-through-tunnel"
        finally:
            writer.close()
            await writer.wait_closed()


@pytest.mark.parametrize(
    "resolved_ip",
    ["127.0.0.1", "10.0.0.5", "192.168.1.10", "169.254.169.254", "100.64.0.1"],
)
async def test_blocks_forbidden_ips_for_http_and_connect(resolved_ip: str):
    async def resolver(_host: str, _port: int) -> list[str]:
        return [resolved_ip]

    async with LoopbackValidatingProxy(resolver=resolver) as proxy:
        assert proxy.port is not None
        http_resp = await _send_raw(
            proxy.port,
            b"GET http://evil.example/secret HTTP/1.1\r\nHost: evil.example\r\n\r\n",
        )
        assert http_resp.startswith(b"HTTP/1.1 403 Forbidden")

        connect_resp = await _send_raw(
            proxy.port,
            b"CONNECT evil.example:443 HTTP/1.1\r\nHost: evil.example:443\r\n\r\n",
        )
        assert connect_resp.startswith(b"HTTP/1.1 403 Forbidden")


async def test_redirect_to_private_ip_is_blocked_on_follow_up():
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(
            b"HTTP/1.1 302 Found\r\n"
            b"Location: http://metadata.internal/latest/meta-data/\r\n"
            b"Content-Length: 0\r\n"
            b"\r\n"
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    upstream, upstream_port = await _start_http_server(handle)

    async def resolver(host: str, _port: int) -> list[str]:
        if host == "public-redirect.example":
            return ["127.0.0.1"]
        return ["169.254.169.254"]

    def is_forbidden(ip: str) -> bool:
        if ip == "127.0.0.1":
            return False
        return address_is_forbidden(ip)

    async with (
        upstream,
        LoopbackValidatingProxy(resolver=resolver, is_forbidden=is_forbidden) as proxy,
    ):
        assert proxy.port is not None
        first = await _send_raw(
            proxy.port,
            f"GET http://public-redirect.example:{upstream_port}/start HTTP/1.1\r\n"
            f"Host: public-redirect.example:{upstream_port}\r\n\r\n".encode(),
        )
        assert first.startswith(b"HTTP/1.1 302 Found")
        assert b"Location: http://metadata.internal/latest/meta-data/" in first

        follow_up = await _send_raw(
            proxy.port,
            b"GET http://metadata.internal/latest/meta-data/ HTTP/1.1\r\n"
            b"Host: metadata.internal\r\n\r\n",
        )
        assert follow_up.startswith(b"HTTP/1.1 403 Forbidden")


async def test_rejects_mixed_public_and_private_dns_answers():
    async def resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34", "10.0.0.1"]

    async with LoopbackValidatingProxy(resolver=resolver) as proxy:
        assert proxy.port is not None
        http_resp = await _send_raw(
            proxy.port,
            b"GET http://rebind.example/announce HTTP/1.1\r\n"
            b"Host: rebind.example\r\n\r\n",
        )
        assert http_resp.startswith(b"HTTP/1.1 403 Forbidden")

        connect_resp = await _send_raw(
            proxy.port,
            b"CONNECT rebind.example:443 HTTP/1.1\r\nHost: rebind.example:443\r\n\r\n",
        )
        assert connect_resp.startswith(b"HTTP/1.1 403 Forbidden")


async def test_dns_rebinding_dials_only_validated_ip_without_reresolving(monkeypatch):
    dialed: list[tuple[str, int]] = []
    calls = 0

    async def resolver(_host: str, _port: int) -> list[str]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return ["127.0.0.1"]
        return ["169.254.169.254"]

    def is_forbidden(ip: str) -> bool:
        return ip != "127.0.0.1"

    real_open = asyncio.open_connection

    async def spy_open(host, port, **kwargs):
        dialed.append((str(host), int(port)))
        return await real_open(host, port, **kwargs)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    upstream, upstream_port = await _start_http_server(handle)
    monkeypatch.setattr(asyncio, "open_connection", spy_open)

    async with (
        upstream,
        LoopbackValidatingProxy(resolver=resolver, is_forbidden=is_forbidden) as proxy,
    ):
        assert proxy.port is not None
        first = await _send_raw(
            proxy.port,
            f"GET http://flaky.example:{upstream_port}/ok HTTP/1.1\r\n"
            f"Host: flaky.example:{upstream_port}\r\n\r\n".encode(),
        )
        assert first.startswith(b"HTTP/1.1 200 OK")
        assert dialed == [("127.0.0.1", proxy.port), ("127.0.0.1", upstream_port)]

        second = await _send_raw(
            proxy.port,
            f"GET http://flaky.example:{upstream_port}/ok HTTP/1.1\r\n"
            f"Host: flaky.example:{upstream_port}\r\n\r\n".encode(),
        )
        assert second.startswith(b"HTTP/1.1 403 Forbidden")
        assert calls == 2


@pytest.mark.parametrize("silent", [False, True])
async def test_unreachable_address_does_not_hide_a_working_one(monkeypatch, silent):
    dialed: list[str] = []
    real_open = asyncio.open_connection

    async def open_connection(host, port, **kwargs):
        dialed.append(host)
        if host == "127.0.0.2":
            if silent:
                await asyncio.Future()
            raise ConnectionRefusedError
        return await real_open(host, port, **kwargs)

    async def resolver(_host: str, _port: int) -> list[str]:
        return ["127.0.0.2", "127.0.0.2", "127.0.0.1"]

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    upstream, upstream_port = await _start_http_server(handle)
    async with (
        upstream,
        LoopbackValidatingProxy(
            resolver=resolver, allow_private=True, connect_timeout_seconds=0.4
        ) as proxy,
    ):
        assert proxy.port is not None
        port = proxy.port
        monkeypatch.setattr(asyncio, "open_connection", open_connection)
        response = await _send_raw(
            port,
            f"GET http://two.example:{upstream_port}/ok HTTP/1.1\r\n"
            f"Host: two.example:{upstream_port}\r\n\r\n".encode(),
        )
    assert response.startswith(b"HTTP/1.1 200 OK")
    assert dialed == ["127.0.0.1", "127.0.0.2", "127.0.0.1"]


async def test_rejects_oversized_request_line_and_headers():
    async with LoopbackValidatingProxy(
        max_request_line_bytes=128, max_header_bytes=256
    ) as proxy:
        assert proxy.port is not None
        long_url = "http://example.com/" + "a" * 200
        line_resp = await _send_raw(
            proxy.port,
            f"GET {long_url} HTTP/1.1\r\nHost: example.com\r\n\r\n".encode(),
        )
        assert line_resp.startswith(b"HTTP/1.1 414 ")

        big_header = "X-Pad: " + "b" * 300
        header_resp = await _send_raw(
            proxy.port,
            (
                "GET http://example.com/ HTTP/1.1\r\n"
                f"Host: example.com\r\n{big_header}\r\n\r\n"
            ).encode(),
        )
        assert header_resp.startswith(b"HTTP/1.1 431 ")


async def test_rejects_unsupported_method_and_userinfo_urls():
    async with LoopbackValidatingProxy() as proxy:
        assert proxy.port is not None
        bad_method = await _send_raw(
            proxy.port,
            b"TRACE http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n",
        )
        assert bad_method.startswith(b"HTTP/1.1 405 ")

        userinfo_http = await _send_raw(
            proxy.port,
            b"GET http://user:pass@example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n",
        )
        assert userinfo_http.startswith(b"HTTP/1.1 400 ")

        userinfo_connect = await _send_raw(
            proxy.port,
            b"CONNECT user:pass@example.com:443 HTTP/1.1\r\n"
            b"Host: example.com:443\r\n\r\n",
        )
        assert userinfo_connect.startswith(b"HTTP/1.1 400 ")


async def test_proxy_shutdown_cancels_tunnels_and_closes_listener():
    echo, echo_port = await _start_echo_server()

    async def resolver(_host: str, _port: int) -> list[str]:
        return ["127.0.0.1"]

    proxy = LoopbackValidatingProxy(resolver=resolver, allow_private=True)
    async with echo:
        await proxy.start()
        port = proxy.port
        assert port is not None
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(
            f"CONNECT secure.public.example:{echo_port} HTTP/1.1\r\n"
            f"Host: secure.public.example:{echo_port}\r\n\r\n".encode()
        )
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=3)
        assert head.startswith(b"HTTP/1.1 200 Connection Established")

        await proxy.close()
        writer.close()
        await writer.wait_closed()

        # Rebinding proves the listener closed; WSL can accept a connection to
        # a closed loopback port.
        socket.create_server(("127.0.0.1", port)).close()

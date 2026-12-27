"""Only trusted proxies and Cloudflare itself may name the visitor."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from tgdrive.web import client_address
from tgdrive.web.client_address import TrustedProxyMiddleware

PROXY = "10.0.2.2"
MOVED_PROXY = "10.0.2.9"
EDGE = "172.70.1.1"
VISITOR = "203.0.113.7"


async def seen(middleware: Any, peer: str, **headers: str) -> tuple[str, str]:
    """The client address and scheme the application receives."""
    scope: dict[str, Any] = {
        "type": "http",
        "client": (peer, 1234),
        "scheme": "http",
        "headers": [
            (name.replace("_", "-").encode(), value.encode())
            for name, value in headers.items()
        ],
    }
    await middleware(scope, None, None)
    return scope["client"][0], scope["scheme"]


async def application(_scope, _receive, _send) -> None:
    pass


def middleware(**options: Any) -> TrustedProxyMiddleware:
    return TrustedProxyMiddleware(
        application, **{"trusted": f"127.0.0.1,{PROXY}", **options}
    )


@pytest.mark.parametrize(
    ("peer", "headers", "expected"),
    [
        # Cloudflare in front of a trusted proxy names the real visitor.
        (PROXY, {"x_forwarded_for": EDGE, "cf_connecting_ip": VISITOR}, VISITOR),
        # Cloudflare connects directly to TGDrive.
        (EDGE, {"cf_connecting_ip": VISITOR}, VISITOR),
        # A direct visitor of the proxy cannot choose an address.
        (
            PROXY,
            {"x_forwarded_for": "198.51.100.9", "cf_connecting_ip": VISITOR},
            "198.51.100.9",
        ),
        # Neither can anyone who reaches TGDrive without the proxy.
        (
            "198.51.100.9",
            {"x_forwarded_for": EDGE, "cf_connecting_ip": VISITOR},
            "198.51.100.9",
        ),
        (PROXY, {"x_forwarded_for": EDGE, "cf_connecting_ip": "not-an-ip"}, EDGE),
        (PROXY, {"x_forwarded_for": EDGE}, EDGE),
        (
            PROXY,
            {"x_forwarded_for": "2606:4700::1", "cf_connecting_ip": "2001:db8::5"},
            "2001:db8::5",
        ),
    ],
)
async def test_visitor_address_comes_only_from_cloudflare(peer, headers, expected):
    assert (await seen(middleware(), peer, **headers))[0] == expected


async def test_repeated_cloudflare_header_is_ignored_and_option_can_be_off():
    scope: dict[str, Any] = {
        "type": "http",
        "client": (EDGE, 1),
        "scheme": "http",
        "headers": [(b"cf-connecting-ip", b"203.0.113.7")] * 2,
    }
    repeated: Any = middleware()
    await repeated(scope, None, None)
    assert scope["client"][0] == EDGE
    off = middleware(cloudflare=False)
    assert (await seen(off, EDGE, cf_connecting_ip=VISITOR))[0] == EDGE


async def test_moved_proxy_is_trusted_before_its_first_request_is_answered():
    now = [0.0]
    lookups = []

    def lookup():
        lookups.append(now[0])
        return f"127.0.0.1,{MOVED_PROXY}"

    app = middleware(lookup=lookup, clock=lambda: now[0])
    forwarded = {"x_forwarded_for": VISITOR, "x_forwarded_proto": "https"}
    assert await seen(app, PROXY, **forwarded) == (VISITOR, "https")
    now[0] = 10
    # Requests that arrive together share one lookup, and each gets its result.
    together = await asyncio.gather(
        *(seen(app, MOVED_PROXY, **forwarded) for _ in range(5))
    )
    assert together == [(VISITOR, "https")] * 5
    assert lookups == [10]
    # The old address belongs to someone else now.
    assert await seen(app, PROXY, **forwarded) == (PROXY, "http")


async def test_strangers_cannot_cause_lookups_or_gain_trust():
    now = [100.0]
    lookups = []

    def lookup():
        lookups.append(now[0])
        return f"127.0.0.1,{PROXY}"

    app = middleware(lookup=lookup, clock=lambda: now[0])
    forwarded = {"x_forwarded_for": VISITOR, "x_forwarded_proto": "https"}
    now[0] += 30
    assert await seen(app, "8.8.4.4", **forwarded) == ("8.8.4.4", "http")
    assert await seen(app, "10.9.9.9") == ("10.9.9.9", "http")
    assert lookups == []
    # A private neighbour is looked up at most once every few seconds.
    for _ in range(3):
        assert await seen(app, "10.9.9.9", **forwarded) == ("10.9.9.9", "http")
    assert len(lookups) == 1


async def test_trusted_proxy_is_looked_up_again_without_waiting(monkeypatch):
    now = [0.0]
    release = asyncio.Event()
    looked_up = asyncio.Event()

    async def held(callback):
        await release.wait()
        result = callback()
        looked_up.set()
        return result

    monkeypatch.setattr(client_address.asyncio, "to_thread", held)
    app = middleware(lookup=lambda: MOVED_PROXY, clock=lambda: now[0])
    now[0] = client_address.REFRESH_SECONDS
    forwarded = {"x_forwarded_for": VISITOR, "x_forwarded_proto": "https"}
    assert await seen(app, PROXY, **forwarded) == (VISITOR, "https")
    release.set()
    await asyncio.wait_for(looked_up.wait(), 2)
    await asyncio.sleep(0)
    assert await seen(app, MOVED_PROXY, **forwarded) == (VISITOR, "https")


async def test_failed_lookup_keeps_the_known_proxy(caplog):
    now = [0.0]

    def lookup():
        raise OSError("synthetic resolver failure")

    app = middleware(lookup=lookup, clock=lambda: now[0])
    now[0] = 10
    forwarded = {"x_forwarded_for": VISITOR, "x_forwarded_proto": "https"}
    assert await seen(app, MOVED_PROXY, **forwarded) == (MOVED_PROXY, "http")
    assert "Could not look up the reverse proxy" in caplog.text
    assert await seen(app, PROXY, **forwarded) == (VISITOR, "https")

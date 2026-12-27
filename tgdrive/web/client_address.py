"""Take the visitor's address and scheme from trusted proxies only."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from collections.abc import Callable
from contextlib import suppress
from functools import lru_cache
from typing import Any, cast

from starlette.types import ASGIApp, Receive, Scope, Send
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

logger = logging.getLogger(__name__)
# A proxy can get a new address at any time, so look it up again regularly, and
# sooner when an unknown private address sends proxy headers.
REFRESH_SECONDS = 60.0
RETRY_SECONDS = 5.0
LOOKUP_TIMEOUT = 2.0

# https://www.cloudflare.com/ips/. An address missing here is only a visitor who
# is counted together with others on the same Cloudflare server.
_CLOUDFLARE = tuple(
    ipaddress.ip_network(network)
    for network in (
        "173.245.48.0/20",
        "103.21.244.0/22",
        "103.22.200.0/22",
        "103.31.4.0/22",
        "141.101.64.0/18",
        "108.162.192.0/18",
        "190.93.240.0/20",
        "188.114.96.0/20",
        "197.234.240.0/22",
        "198.41.128.0/17",
        "162.158.0.0/15",
        "104.16.0.0/13",
        "104.24.0.0/14",
        "172.64.0.0/13",
        "131.0.72.0/22",
        "2400:cb00::/32",
        "2606:4700::/32",
        "2803:f800::/32",
        "2405:b500::/32",
        "2405:8100::/32",
        "2a06:98c0::/29",
        "2c0f:f248::/32",
    )
)


@lru_cache(maxsize=1024)
def _from_cloudflare(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(address in network for network in _CLOUDFLARE)


def _is_private(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def _header(scope: Scope, name: bytes) -> list[bytes]:
    return [value for key, value in scope.get("headers", []) if key.lower() == name]


class CloudflareVisitor:
    """Use CF-Connecting-IP when the connection itself came from Cloudflare.

    The address in ``client`` is the real connection or what a trusted proxy
    reported. Anyone else who sends this header keeps their own address.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        client = scope.get("client")
        if client and _from_cloudflare(client[0]):
            values = _header(scope, b"cf-connecting-ip")
            if len(values) == 1:
                with suppress(ValueError):
                    visitor = ipaddress.ip_address(values[0].decode("latin-1").strip())
                    scope["client"] = (str(visitor), 0)
        await self.app(scope, receive, send)


class TrustedProxyMiddleware:
    """Uvicorn's proxy headers, with trusted addresses that stay up to date."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        trusted: str,
        lookup: Callable[[], str] | None = None,
        cloudflare: bool = True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._app = CloudflareVisitor(app) if cloudflare else app
        self._lookup = lookup
        self._clock = clock
        self._looked_up_at = clock()
        self._refreshing: asyncio.Task[None] | None = None
        self._trust(trusted)

    def _trust(self, trusted: str) -> None:
        self._trusted = trusted
        self._headers = ProxyHeadersMiddleware(
            cast(Any, self._app), trusted_hosts=trusted
        )

    async def _refresh(self) -> None:
        assert self._lookup is not None
        try:
            trusted = await asyncio.to_thread(self._lookup)
        except Exception:
            logger.exception("Could not look up the reverse proxy")
            return
        if trusted != self._trusted:
            logger.info("The reverse proxy has a new address; it is trusted now")
            self._trust(trusted)

    def _start_refresh(self) -> asyncio.Task[None]:
        if self._refreshing is None or self._refreshing.done():
            self._looked_up_at = self._clock()
            self._refreshing = asyncio.create_task(self._refresh())
        return self._refreshing

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._lookup is not None and scope["type"] == "http":
            peer = scope["client"][0] if scope.get("client") else ""
            age = self._clock() - self._looked_up_at
            if peer in self._headers.trusted_hosts:
                if age >= REFRESH_SECONDS:
                    self._start_refresh()
            elif _is_private(peer) and _header(scope, b"x-forwarded-proto"):
                # Probably the proxy at a new address. Without its headers every
                # sign-in and change from an HTTPS page would be refused.
                if age >= RETRY_SECONDS:
                    self._start_refresh()
                if self._refreshing is not None:
                    await asyncio.wait({self._refreshing}, timeout=LOOKUP_TIMEOUT)
        await self._headers(cast(Any, scope), cast(Any, receive), cast(Any, send))

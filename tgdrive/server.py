"""Single-worker container launcher with narrowly scoped proxy discovery."""

from __future__ import annotations

import contextlib
import ctypes
import ipaddress
import logging
import os
import resource
import socket
import sys
from typing import Any

import uvicorn

logger = logging.getLogger(__name__)
# The listener is reachable within the container network; Compose controls ingress.
_CONTAINER_BIND = "0.0.0.0"  # noqa: S104  # nosec B104
# Longer than the 90 s for which reverse proxies commonly reuse a connection. A
# server that closes first makes the proxy fail an upload chunk now and then.
KEEP_ALIVE_SECONDS = 100
# Open requests may finish for this long before the drive stops. Together with
# closing the drive this stays below the 30 s that Docker hosts often allow.
GRACEFUL_SHUTDOWN_SECONDS = 10
MAX_OPEN_FILES = 65536
# uvloop accepts one new connection for each listener in a turn of the event loop,
# and a turn takes long when many people click. With one listener, 1,000 people at
# once let newcomers wait for 15 seconds. The others cost 0.2 ms per new connection.
LISTENERS = 128


# This name in TGDRIVE_PROXY_HOSTS means the container's own network gateway: Docker
# passes on connections from the server itself with that address.
_GATEWAY = "@gateway"
_ROUTES = "/proc/net/route"


def _gateway() -> set[str]:
    """The IPv4 address of the default route, or nothing outside of Linux."""
    try:
        with open(_ROUTES, encoding="ascii") as routes:
            rows = [line.split() for line in routes][1:]
        return {
            str(ipaddress.IPv4Address(int(row[2], 16).to_bytes(4, sys.byteorder)))
            for row in rows
            if row[1] == row[7] == "00000000" and row[2] != "00000000"
        }
    except OSError, ValueError, IndexError:
        return set()


class ProxyAddresses:
    """Addresses whose forwarded headers are trusted, looked up on each call."""

    def __init__(self) -> None:
        explicit = os.environ.get("FORWARDED_ALLOW_IPS", "").strip()
        self.fixed = explicit if explicit != "auto" else ""
        self.hosts = [
            host.strip()
            for host in os.environ.get("TGDRIVE_PROXY_HOSTS", "").split(",")
            if host.strip()
        ]
        self._known: dict[str, set[str]] = {}
        self._unresolved: set[str] = set()

    @property
    def can_change(self) -> bool:
        return bool(self.hosts) and not self.fixed

    def __call__(self) -> str:
        if self.fixed:
            return self.fixed
        trusted = {"127.0.0.1", "::1"}
        for host in self.hosts:
            if host == _GATEWAY:
                trusted |= _gateway()
                continue
            try:
                found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            except socket.gaierror:
                # A short DNS failure must not lock the owner out.
                trusted |= self._known.get(host, set())
                if host not in self._unresolved:
                    self._unresolved.add(host)
                    logger.warning(
                        "Configured proxy hostname could not be resolved; only "
                        "loopback and other resolved proxies are trusted. TGDrive "
                        "keeps looking; check that the proxy has joined the "
                        "application network."
                    )
                continue
            self._unresolved.discard(host)
            addresses = {ipaddress.ip_address(row[4][0]) for row in found}
            self._known[host] = {
                str(ip)
                for ip in addresses
                if ip.is_private and not ip.is_unspecified and not ip.is_multicast
            }
            trusted |= self._known[host]
        return ",".join(sorted(trusted))


def trusted_proxy_ips() -> str:
    return ProxyAddresses()()


def listeners(config: uvicorn.Config) -> list[socket.socket]:
    """The server's port, several times. All copies share one queue of newcomers."""
    port = config.bind_socket()
    port.set_inheritable(False)  # Helper programs must not keep the port open.
    return [port, *(port.dup() for _ in range(LISTENERS - 1))]


class Server(uvicorn.Server):
    """Uvicorn, plus an early shutdown signal and a stop after a fatal error."""

    app: Any = None
    exit_code = 0

    def fail(self) -> None:
        """Stop cleanly with an error, so the container is started again."""
        self.exit_code = 1
        self.should_exit = True

    def run(self, sockets: list[socket.socket] | None = None) -> None:
        super().run(sockets or listeners(self.config))

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        state = self.app.state
        state.gate.begin_shutdown()
        # A drive that is still opening is stopped by the end of its start task.
        if not state.gate.starting:
            state.runtime.stop_backups()
        await super().shutdown(sockets)


def create_server() -> Server:
    addresses = ProxyAddresses()

    def load() -> Any:
        # Uvicorn sets up its logging before it calls this; the application then
        # replaces those handlers with redacted ones.
        from tgdrive.web.app import create_app
        from tgdrive.web.client_address import TrustedProxyMiddleware

        server.app = create_app()
        server.app.state.stop_process = server.fail
        return TrustedProxyMiddleware(
            server.app,
            trusted=addresses(),
            lookup=addresses if addresses.can_change else None,
            cloudflare=os.environ.get("TGDRIVE_TRUST_CLOUDFLARE", "").strip().lower()
            not in {"0", "false", "no", "off"},
        )

    server = Server(
        uvicorn.Config(
            load,
            factory=True,
            host=_CONTAINER_BIND,
            port=8000,
            workers=1,
            # TrustedProxyMiddleware does this and follows a proxy that moves.
            proxy_headers=False,
            timeout_keep_alive=KEEP_ALIVE_SECONDS,
            timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
            access_log=False,
        )
    )
    return server


def hide_process_secrets() -> None:
    """Keep other programs of this user, such as FFmpeg, out of this process.

    The environment and memory hold the encryption key and database address. The
    setting ends at exec, so the programs TGDrive starts are not affected.
    """
    pr_set_dumpable = 4
    with contextlib.suppress(OSError, AttributeError):  # Linux only.
        ctypes.CDLL(None).prctl(pr_set_dumpable, 0, 0, 0, 0)


def allow_many_open_files() -> None:
    """Use the full allowance: some hosts start programs with only 1024 files.

    Every viewer, database connection and import connection needs one.
    """
    limit, most = resource.getrlimit(resource.RLIMIT_NOFILE)
    if most == resource.RLIM_INFINITY or most > MAX_OPEN_FILES:
        most = MAX_OPEN_FILES
    if limit != resource.RLIM_INFINITY and limit < most:
        with contextlib.suppress(OSError, ValueError):
            hard = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
            resource.setrlimit(resource.RLIMIT_NOFILE, (most, hard))


def main() -> None:
    hide_process_secrets()
    allow_many_open_files()
    from tgdrive.core import heap, sizing

    heap.limit_arenas(sizing.current().malloc_arenas)
    server = create_server()
    with contextlib.suppress(KeyboardInterrupt):
        server.run()
    if server.exit_code or not server.started:
        sys.exit(server.exit_code or 3)


if __name__ == "__main__":
    main()

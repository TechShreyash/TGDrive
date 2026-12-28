"""Prove to the running app that a command runs as its own user on its server.

The command writes a random token into a private file in DATA_DIR and sends the same
token over the loopback connection. Only a process that can write there as the app's
user can do that. No password or session is involved, and the file is removed when
the command ends; the app also ignores it after a few minutes.
"""

from __future__ import annotations

import contextlib
import hmac
import ipaddress
import os
import secrets
import stat
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from urllib.parse import urlsplit

TOKEN_FILE = ".speedcheck-token"  # noqa: S105 - a file name, not a secret.
TOKEN_SECONDS = 600
_TOKEN_BYTES = 32
# A reverse proxy or tunnel on the same server also connects from this machine.
_PROXY_HEADERS = (
    "forwarded",
    "via",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
    "cf-connecting-ip",
)


@contextlib.contextmanager
def local_token(data_dir: Path) -> Iterator[str]:
    """Publish a token for the duration of one command."""
    path = data_dir / TOKEN_FILE
    owner = data_dir.stat()
    token = secrets.token_hex(_TOKEN_BYTES)
    # A command that was killed leaves its file behind; its token is worthless.
    path.unlink(missing_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w") as target:
            if os.geteuid() == 0:
                # "docker exec -u root": the app's user must be able to read it.
                os.fchown(target.fileno(), owner.st_uid, owner.st_gid)
            target.write(token)
        yield token
    finally:
        path.unlink(missing_ok=True)


def token_matches(data_dir: Path, presented: str) -> bool:
    """Compare a presented token with the file, which must be private and recent."""
    try:
        descriptor = os.open(
            data_dir / TOKEN_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
        )
    except OSError:
        return False
    with os.fdopen(descriptor, "rb") as source:
        status = os.fstat(source.fileno())
        age = time.time() - status.st_mtime
        if (
            not stat.S_ISREG(status.st_mode)
            or status.st_uid != os.geteuid()
            or status.st_mode & 0o077
            or not -5 <= age <= TOKEN_SECONDS
        ):
            return False
        expected = source.read(2 * _TOKEN_BYTES + 1)
    return len(expected) == 2 * _TOKEN_BYTES and hmac.compare_digest(
        expected, presented.encode("utf-8", "replace")
    )


def is_direct(headers: Mapping[str, str]) -> bool:
    """False for a request that a proxy passed on, whoever sent it first."""
    try:
        host = urlsplit("//" + headers.get("host", "")).hostname
    except ValueError:
        return False
    return is_loopback(host) and not any(name in headers for name in _PROXY_HEADERS)


def is_loopback(host: str | None) -> bool:
    try:
        return host is not None and ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False

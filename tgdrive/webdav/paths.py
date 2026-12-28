"""The addresses that WebDAV clients use: names below ``/dav/``, percent-encoded."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, unquote_to_bytes, urlsplit

PREFIX = "/dav"


class BadAddress(ValueError):
    """A client sent an address that can never name an item."""


def is_webdav(path: str) -> bool:
    return path == PREFIX or path.startswith(PREFIX + "/")


def split_path(path: str) -> list[str]:
    """The names in a percent-encoded path. An empty list is the whole drive."""
    if not is_webdav(path):
        raise BadAddress("The address must begin with /dav/")
    names = []
    # Split first: an encoded slash belongs to a name and is not a separator.
    for part in path[len(PREFIX) :].split("/"):
        if not part:
            continue
        try:
            name = unquote_to_bytes(part).decode("utf-8")
        except UnicodeDecodeError:
            raise BadAddress("Names must be sent as UTF-8") from None
        if name in {".", ".."}:
            raise BadAddress("The address must not contain relative parts")
        names.append(name)
    return names


def requested_names(scope: Mapping[str, Any]) -> list[str]:
    raw = scope.get("raw_path")
    if raw is None:
        return split_path(quote(scope["path"]))
    return split_path(raw.decode("latin-1").partition("?")[0])


def destination_names(header: str) -> list[str]:
    """The names in a ``Destination`` header, a full address or only its path.

    A proxy may change the host, and the drive is the only possible target.
    """
    try:
        path = urlsplit(header.strip()).path
    except ValueError:
        raise BadAddress("The Destination header is not an address") from None
    return split_path(path)


def href(names: list[str], *, folder: bool) -> str:
    encoded = "".join("/" + quote(name, safe="") for name in names)
    return PREFIX + encoded + ("/" if folder else "")

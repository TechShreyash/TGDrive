"""File names and gzip bodies as sent by remote sources."""

from __future__ import annotations

import re
import zlib
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit

from tgdrive.transfers.remote import RemoteIncompleteResponse, RemoteProtocolError

_READ_SIZE = 64 * 1024
_GZIP_TYPES = frozenset(
    {"application/gzip", "application/x-gzip", "application/x-gtar-compressed"}
)
_EXTENSION = re.compile(r"\.(?=[a-z0-9]*[a-z])[a-z0-9]{1,10}", re.IGNORECASE)
_SCRIPTS = frozenset({".php", ".asp", ".aspx", ".jsp", ".cgi", ".do"})


def naming_url(url: str, final_url: str) -> str:
    """Choose the link to name a file after.

    Storage links often end in an ID, while the entered link has the real name.
    """

    def extension(link: str) -> str:
        suffix = PurePosixPath(unquote(urlsplit(link).path)).suffix
        return suffix.lower() if _EXTENSION.fullmatch(suffix) else ""

    if not extension(final_url) and extension(url) not in {"", *_SCRIPTS}:
        return url
    return final_url


def stored_as_gzip(name: str, content_type: str | None) -> bool:
    """Whether the file itself is a gzip file, so its label describes the file."""
    kind = (content_type or "").split(";", 1)[0].strip().lower()
    return name.lower().endswith((".gz", ".tgz", ".svgz")) or kind in _GZIP_TYPES


class GzipBody:
    """Read decoded bytes, never more than asked for, so size limits still apply."""

    def __init__(self, source: Any) -> None:
        self._source = source
        self._decoder = zlib.decompressobj(wbits=31)
        self._input = b""

    async def read(self, size: int) -> bytes:
        while True:
            if self._decoder.eof and not await self._next_member():
                return b""
            if not self._input:
                self._input = await self._source.read(_READ_SIZE)
                if not self._input:
                    raise RemoteIncompleteResponse(
                        "remote compressed response ended early"
                    )
            try:
                data = self._decoder.decompress(self._input, size)
            except zlib.error as error:
                raise RemoteProtocolError(
                    "remote compressed response is damaged"
                ) from error
            self._input = self._decoder.unconsumed_tail
            if data:
                return data

    async def _next_member(self) -> bool:
        """A gzip file can hold several members, or end with zero padding."""
        self._input = self._decoder.unused_data.lstrip(b"\0")
        while not self._input:
            chunk = await self._source.read(_READ_SIZE)
            if not chunk:
                return False
            self._input = chunk.lstrip(b"\0")
        self._decoder = zlib.decompressobj(wbits=31)
        return True

"""One staged source file, kept between attempts while its version is proven."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path
from re import IGNORECASE
from re import compile as pattern
from typing import Any
from urllib.parse import urlsplit

_RANGE = pattern(r"bytes\s+(\d+)-(\d+)/(\d+)", IGNORECASE)
_STRONG_ETAG = pattern(r'"[\x21\x23-\x7e\x80-\xff]*"')


def header(headers: Mapping[str, str], name: str) -> str | None:
    direct = headers.get(name)
    if direct is not None:
        return str(direct)
    lowered = name.lower()
    for key, value in headers.items():
        if str(key).lower() == lowered:
            return str(value)
    return None


def _seconds(value: str) -> float | None:
    try:
        return parsedate_to_datetime(value).timestamp()
    except ValueError, TypeError, OverflowError:
        return None


@dataclass(frozen=True, slots=True)
class SourceVersion:
    """Headers that prove a later response continues the same bytes.

    A strong ETag names one exact version. Last-Modified does too when it was
    already a minute old at the first response (RFC 9110, section 8.8.2.2).
    """

    condition: str
    etag: str
    modified: str

    @classmethod
    def from_headers(cls, headers: Mapping[str, str]) -> SourceVersion | None:
        ranges = (header(headers, "Accept-Ranges") or "").strip().lower()
        if ranges == "none":
            return None
        etag = (header(headers, "ETag") or "").strip()
        modified = (header(headers, "Last-Modified") or "").strip()
        if _STRONG_ETAG.fullmatch(etag):
            return cls(etag, etag, modified)
        changed, answered = _seconds(modified), _seconds(header(headers, "Date") or "")
        if (
            ranges == "bytes"
            and changed is not None
            and answered is not None
            and answered - changed >= 60
        ):
            return cls(modified, etag, modified)
        return None

    def matches(self, headers: Mapping[str, str]) -> bool:
        if (header(headers, "ETag") or "").strip() != self.etag:
            return False
        return (
            self.condition == self.etag
            or (header(headers, "Last-Modified") or "").strip() == self.modified
        )


@dataclass(slots=True)
class PartialFile:
    """Received bytes of one source file, and which ranges are still missing.

    ``size`` is None for a source that did not state it. Such a file is only
    written in order and can never continue after an interruption.
    """

    path: Path
    file: Any
    name: str
    url: str
    size: int | None
    version: SourceVersion | None
    content_type: str | None
    written: int = 0
    missing: list[tuple[int, int]] = field(init=False)
    # The most connections this source accepted since it last refused one.
    connections: int | None = None
    # The resolved URL stopped working; follow the owner's URL again.
    renew: bool = False
    empty_replies: int = 0

    def __post_init__(self) -> None:
        self.missing = [(0, self.size)] if self.size else []

    @property
    def resumable(self) -> bool:
        return self.version is not None and self.size is not None and self.written > 0

    def take(
        self, limit: int | None = None, *, at: int | None = None
    ) -> tuple[int, int] | None:
        """Claim up to ``limit`` of the first missing bytes, or only those ``at``."""
        if not self.missing or (at is not None and self.missing[0][0] != at):
            return None
        start, end = self.missing[0]
        stop = end if limit is None else min(end, start + limit)
        if stop == end:
            del self.missing[0]
        else:
            self.missing[0] = (stop, end)
        return start, stop

    def take_last(self, limit: int) -> tuple[int, int] | None:
        """Claim up to ``limit`` of the last missing bytes."""
        if not self.missing:
            return None
        start, end = self.missing.pop()
        if end - start > limit:
            self.missing.append((start, end - limit))
            start = end - limit
        return start, end

    def give_back(self, start: int, end: int) -> None:
        """Return the unwritten rest of a claim."""
        if start >= end:
            return
        merged: list[tuple[int, int]] = []
        for low, high in sorted([*self.missing, (start, end)]):
            if merged and merged[-1][1] == low:
                merged[-1] = (merged[-1][0], high)
            else:
                merged.append((low, high))
        self.missing = merged

    def append(self, length: int) -> None:
        """Record bytes written in order by the first full response."""
        self.take(length)
        self.written += length

    def continues(self, response: Any, start: int, end: int) -> bool:
        """Whether a response holds exactly this range of the same version."""
        headers = response.headers
        if response.status != 206 or self.version is None:
            return False
        found = _RANGE.fullmatch((header(headers, "Content-Range") or "").strip())
        encoding = (header(headers, "Content-Encoding") or "identity").strip().lower()
        length = header(headers, "Content-Length")
        return (
            found is not None
            and tuple(map(int, found.groups())) == (start, end - 1, self.size)
            and self.version.matches(headers)
            and encoding == "identity"
            and (length is None or length.strip() == str(end - start))
        )

    def same_source(self, url: str) -> bool:
        """Whether a URL is this file with, at most, a renewed signature."""
        return urlsplit(self.url)[:3] == urlsplit(url)[:3]

    def discard(self) -> None:
        self.file.close()
        self.path.unlink(missing_ok=True)

"""Turn the entry names of archives into names for the drive."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from pathlib import PurePosixPath

MAX_NAME = 255
# Two characters in a row; Western names read as Japanese give at most lone ones.
_JAPANESE = re.compile("[\u3040-\u30ff\u4e00-\u9fff]{2}")


def _utf8(raw: bytes) -> str | None:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def legacy_charset(names: Iterable[bytes]) -> str:
    """Choose one charset for the names of a ZIP that are not UTF-8.

    Old ZIP programs use the code page of their computer and do not say which one.
    Japanese can be recognised. Other names use cp437, as the ZIP format says.
    """
    try:
        decoded = [name.decode("cp932") for name in names if _utf8(name) is None]
    except UnicodeDecodeError:
        return "cp437"
    return "cp932" if any(map(_JAPANESE.search, decoded)) else "cp437"


def decode_name(raw: bytes, charset: str) -> str:
    """Decode a name as UTF-8, or with ``charset``; this never fails."""
    name = _utf8(raw)
    if name is not None:
        return name
    try:
        return raw.decode(charset)
    except UnicodeDecodeError:
        return raw.decode("cp437")


def name_key(name: str) -> str:
    """Names with the same key cannot share a folder."""
    return unicodedata.normalize("NFC", name).casefold()


def available_name(name: str, used: set[str], *, folder: bool = False) -> str:
    """Add " (1)", " (2)" and so on until the name is free, then mark it as used."""
    suffix = "" if folder else PurePosixPath(name).suffix
    stem = name[: -len(suffix)] if suffix else name
    candidate, index = name, 1
    while name_key(candidate) in used:
        label = f" ({index})"
        ending = label + suffix[: MAX_NAME - len(label) - 1]
        candidate = stem[: MAX_NAME - len(ending)] + ending
        index += 1
    used.add(name_key(candidate))
    return candidate

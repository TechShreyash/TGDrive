"""What programs know about a file: its own date and the checksums of its content.

Both are optional fields of a file in MongoDB, ``modified_at`` and ``checksums``. The
portable catalog does not have them, because released versions refuse fields that they
do not know. Backups and Channel Replicas contain the MongoDB records themselves, so
the fields travel with them, and a version without them ignores them.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

# Programs send zero or nonsense for files without a date. A date after this year is
# a broken clock, and some clients cannot show it.
_LAST = datetime(2100, 1, 1, tzinfo=UTC).timestamp()
_LENGTHS = {"md5": 32, "sha1": 40}


def stored_time(moment: datetime) -> str:
    """The form of every date in the catalog, in whole seconds."""
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def client_time(value: object) -> str | None:
    """A file date in any form that clients send, or None if it cannot be true.

    rclone and the ownCloud family send Unix seconds, Windows an HTTP date, and
    browsers ISO 8601.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not 0 < len(value) <= 64 or not value.isascii():
            return None
    try:
        seconds = float(value)
    except OverflowError:
        return None
    except ValueError:
        seconds = _written_date(str(value))
    if not (math.isfinite(seconds) and 0 <= seconds < _LAST):
        return None
    return stored_time(datetime.fromtimestamp(int(seconds), UTC))


def _written_date(value: str) -> float:
    for read in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            moment = read(value)
            # Without a zone it is GMT, like every HTTP date.
            zoned = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
            return zoned.timestamp()
        except ValueError, TypeError, IndexError, OverflowError:
            continue
    return math.nan


def valid_checksums(value: object) -> dict[str, str] | None:
    """The checksums of a stored record, without anything that is not one."""
    if not isinstance(value, Mapping):
        return None
    return {
        kind: digest
        for kind, length in _LENGTHS.items()
        if isinstance(digest := value.get(kind), str)
        and re.fullmatch(f"[0-9a-f]{{{length}}}", digest)
    } or None


def client_facts(row: Mapping[str, Any]) -> dict[str, Any]:
    """The valid optional fields of a file record, for example from a backup."""
    facts = {
        "modified_at": client_time(row.get("modified_at")),
        "checksums": valid_checksums(row.get("checksums")),
    }
    return {name: value for name, value in facts.items() if value is not None}


class ContentDigests:
    """MD5 and SHA-1 of a file while its bytes arrive in order.

    They only find damage and compare copies. Nothing trusts them for security.
    """

    def __init__(self) -> None:
        self.size = 0
        self._digests = {
            kind: hashlib.new(kind, usedforsecurity=False) for kind in _LENGTHS
        }

    def update(self, content: bytes | bytearray) -> None:
        for digest in self._digests.values():
            digest.update(content)
        self.size += len(content)

    def result(self) -> dict[str, str]:
        return {kind: digest.hexdigest() for kind, digest in self._digests.items()}


EMPTY_CHECKSUMS = ContentDigests().result()

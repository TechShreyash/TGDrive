"""How long a check measures, and the most that it moves.

The page and the command name these limits before a check starts, so they come from
here, and this module stays small.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

MIB = 1024 * 1024
# All uploads repeat one file of this size, so a long test needs no large disk. The
# message that is read back is the start of it.
SOURCE_BYTES = 8 * MIB


@dataclass(frozen=True, slots=True)
class Sizes:
    disk: int
    cache: int
    # Each account works alone in both directions, for this time or until it moved this
    # much, whichever comes first.
    turn_seconds: float
    turn_bytes: int
    # One more measurement works like a large file, with several accounts at once.
    file_seconds: float
    file_bytes: int

    @property
    def largest(self) -> int:
        """The most disk space at a time."""
        return max(self.disk, SOURCE_BYTES)

    def telegram(self, accounts: int) -> int:
        """The most that goes to Telegram; the same amount can come back."""
        # One account is a large file at the same time.
        file = self.file_bytes if accounts > 1 else 0
        return max(1, accounts) * self.turn_bytes + file + SOURCE_BYTES

    def telegram_seconds(self, accounts: int) -> float:
        """About how long the part with Telegram takes."""
        file = 2 * self.file_seconds + 3 if accounts > 1 else 0
        return 2 * max(1, accounts) * (self.turn_seconds + 0.4) + file

    def longest(self, accounts: int) -> float:
        """After this, no further account begins."""
        return 1.5 * self.telegram_seconds(accounts) + 10


# A turn ends after its time or at its limit, whichever comes first. The time gives good
# numbers, the limit only holds down the traffic, which can cost money.
NORMAL = Sizes(
    disk=32 * MIB,
    cache=16 * MIB,
    turn_seconds=4,
    turn_bytes=100 * MIB,
    file_seconds=8,
    file_bytes=512 * MIB,
)
SMALL = Sizes(
    disk=8 * MIB,
    cache=4 * MIB,
    turn_seconds=3,
    turn_bytes=60 * MIB,
    file_seconds=5,
    file_bytes=320 * MIB,
)
# Everything else in a check, on a usual server.
OTHER_SECONDS = 12


def amount(size: int) -> str:
    """A limit in words, never less than it is."""
    if size < 1024 * MIB:
        return f"{math.ceil(size / MIB)} MB"
    return f"{math.ceil(size / MIB / 102.4) / 10:g} GB"


def _about(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    return "about a minute" if minutes == 1 else f"about {minutes} minutes"


def limits(accounts: int, *, demo: bool = False) -> dict[str, Any]:
    """What people read before a check. In a public demo every check is a small one."""
    return {
        name: {
            "seconds": sizes.turn_seconds,
            "most": amount(sizes.telegram(accounts)),
            "takes": _about(sizes.telegram_seconds(accounts) + OTHER_SECONDS),
        }
        for name, sizes in (("normal", SMALL if demo else NORMAL), ("small", SMALL))
    }

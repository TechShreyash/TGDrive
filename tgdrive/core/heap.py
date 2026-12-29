"""Give memory that Python has freed back to the server, and keep its cleanup short.

The C library keeps freed memory for later use, in one arena for each busy thread.
TGDrive moves many 1 MiB blocks between threads, so without this module it held
more than 100 MB that nothing used. Only glibc on Linux has these functions.
"""

from __future__ import annotations

import ctypes
import gc
import os
import time
from pathlib import Path

_M_ARENA_MAX = -8
# Trimming stops the whole server: 0.3 s for 1.5 GB after heavy downloads. So wait
# until nobody uses a file, but not forever, and never when memory is low.
TRIM_SECONDS = 60.0
BUSY_TRIM_SECONDS = 1800.0
PRESSURE_TRIM_SECONDS = 10.0
WORTH_TRIMMING_BYTES = 32 * 1024**2


def limit_arenas(count: int) -> bool:
    """Call this before other threads start. A deployment setting wins."""
    if "MALLOC_ARENA_MAX" in os.environ or "GLIBC_TUNABLES" in os.environ:
        return False
    mallopt = getattr(ctypes.CDLL(None), "mallopt", None)
    return mallopt is not None and mallopt(_M_ARENA_MAX, count) == 1


def settle() -> None:
    """Call this once, when the program has started.

    From time to time Python looks through all objects for unused ones, and every
    request waits. Most of them are the program itself: about 170,000 that never go
    away. Leaving them out halves that wait.
    """
    gc.collect()
    gc.freeze()


def private_bytes() -> int:
    """Memory of this process that is not a file, or 0 when it is unknown."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("RssAnon:"):
                return int(line.split()[1]) * 1024
    except OSError, ValueError, IndexError:
        pass
    return 0


def trim() -> bool:
    """Return freed memory now. Run this in a worker thread."""
    release = getattr(ctypes.CDLL(None), "malloc_trim", None)
    return release is not None and release(0) == 1


class HeapTrimmer:
    """Return freed memory when the process has grown since the last time."""

    def __init__(self) -> None:
        self._trim = getattr(ctypes.CDLL(None), "malloc_trim", None)
        self._size = 0
        self._trimmed_at = float("-inf")

    def trim_if_grown(self, *, pressure: bool, busy: bool = False) -> bool:
        """Run this in a worker thread, one call at a time."""
        now = time.monotonic()
        wait = BUSY_TRIM_SECONDS if busy else TRIM_SECONDS
        if pressure:
            wait = PRESSURE_TRIM_SECONDS
        if self._trim is None or now - self._trimmed_at < wait:
            return False
        if private_bytes() < self._size + WORTH_TRIMMING_BYTES:
            return False
        self._trim(0)
        self._trimmed_at = now
        self._size = private_bytes()
        return True

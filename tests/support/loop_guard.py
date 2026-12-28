"""Find product code that calls the database on the event loop.

Such a call is quick on a developer's computer. On a server whose MongoDB does
not answer, it stops every page, upload and video until the call gives up.
"""

import asyncio
import inspect
import sys
from pathlib import Path

from pymongo import monitoring

_ROOT = Path(__file__).resolve().parents[2]
_PRODUCT = str(_ROOT / "tgdrive") + "/"
_TESTS = str(_ROOT / "tests") + "/"
_SUPPORT = _TESTS + "support/"
# The runtime prepares the uploads in a worker thread. Only an application with a
# test runtime does it with the first request.
_LAZY_UPLOADS = "build_transfers_router.<locals>.uploads"
_found: set[str] = set()


def check() -> None:
    """Record the caller if product code runs this on the event loop.

    A test may call the store directly, so the innermost coroutine decides. A test
    that replaces the worker threads with plain calls is skipped as well.
    """
    if asyncio._get_running_loop() is None:
        return
    places = []
    frame = sys._getframe(1)
    while frame is not None:
        code = frame.f_code
        if code.co_filename.startswith(_PRODUCT):
            name = code.co_filename.removeprefix(_PRODUCT)
            places.append(f"{name}:{frame.f_lineno} {code.co_qualname}")
        elif code.co_filename.startswith(_TESTS) and not (
            code.co_filename.startswith(_SUPPORT)
        ):
            return
        if code.co_flags & (inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR):
            if code.co_filename.startswith(_PRODUCT) and not any(
                place.endswith(_LAZY_UPLOADS) for place in places
            ):
                _found.add(" <- ".join(places))
            return
        frame = frame.f_back


def take() -> list[str]:
    """The calls found since the last time."""
    found = sorted(_found)
    _found.clear()
    return found


class _Commands(monitoring.CommandListener):
    def started(self, event: monitoring.CommandStartedEvent) -> None:
        check()

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


monitoring.register(_Commands())

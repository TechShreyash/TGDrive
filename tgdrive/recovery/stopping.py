"""Let long backup work in a thread end soon after a shutdown or a pause.

Cancelling a task does not interrupt the thread that works for it. Long loops ask
``check_stop`` between small pieces of work, so nobody waits for the whole step.
"""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import IO

READ_BYTES = 1024 * 1024
# SQLite asks after this many of its own steps, which take a few milliseconds.
_SQLITE_STEPS = 100_000

# Worker threads get a copy of the context of the task that starts them.
_conditions: ContextVar[tuple[Callable[[], bool], ...]] = ContextVar(
    "stop_conditions", default=()
)


class WorkStopped(BaseException):
    """Long work ended early, as asked. Handlers of real failures must not see it."""


@contextmanager
def stop_when(condition: Callable[[], bool]) -> Iterator[None]:
    """End long work that starts in this block as soon as ``condition`` is true."""
    token = _conditions.set((*_conditions.get(), condition))
    try:
        yield
    finally:
        _conditions.reset(token)


def stop_requested() -> bool:
    return any(condition() for condition in _conditions.get())


def check_stop() -> None:
    if stop_requested():
        raise WorkStopped


@contextmanager
def stoppable_queries(db: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Also end a long statement or a long loop over a cursor of ``db``."""
    db.set_progress_handler(stop_requested, _SQLITE_STEPS)
    try:
        yield db
    except sqlite3.OperationalError:
        check_stop()
        raise


def file_sha256(source: IO[bytes]) -> str:
    """Return the checksum of the rest of an open file."""
    digest = hashlib.sha256()
    while block := source.read(READ_BYTES):
        check_stop()
        digest.update(block)
    return digest.hexdigest()


async def stoppable[T](
    work: Awaitable[T], condition: Callable[[], bool] | None = None
) -> T:
    """Await a worker that ends early on ``condition`` or when this task is cancelled.

    ``work`` must be a coroutine that has not started its thread yet.
    """
    task = asyncio.current_task()

    def cancelled() -> bool:
        return task is not None and task.cancelling() > 0

    with stop_when(lambda: cancelled() or bool(condition and condition())):
        try:
            return await work
        except WorkStopped:
            if cancelled():
                raise asyncio.CancelledError from None
            raise

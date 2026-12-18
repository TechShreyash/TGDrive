"""Cancellation-draining async and thread-worker coordination primitives."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from functools import wraps
from typing import Any


async def await_owned[T](
    work: asyncio.Task[T] | asyncio.Future[T],
    *,
    on_cancel: Callable[[], None] | None = None,
    cancel_on_exception: bool = False,
) -> T:
    """Wait for an owned background task, draining through repeated cancellations."""
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(work)
            break
        except asyncio.CancelledError:
            if not cancelled and on_cancel is not None:
                on_cancel()
            cancelled = True
            if work.done():
                if not work.cancelled():
                    work.exception()
                raise
        except Exception:
            if cancelled and cancel_on_exception:
                raise asyncio.CancelledError from None
            raise
    if cancelled:
        raise asyncio.CancelledError
    return result


def journalled[**P, T](
    operation: Callable[P, Coroutine[Any, Any, T]],
) -> Callable[P, Coroutine[Any, Any, T]]:
    """Run an operation in a child task so cancellation drains before returning."""

    @wraps(operation)
    async def owned(*args: P.args, **kwargs: P.kwargs) -> T:
        task = asyncio.create_task(operation(*args, **kwargs))
        return await await_owned(task)

    return owned


async def owned_worker[**P, T](
    callback: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """Run a blocking callback in a worker thread, draining through cancellation."""
    task = asyncio.create_task(asyncio.to_thread(callback, *args, **kwargs))
    return await await_owned(task)

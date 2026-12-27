"""Own a transfer subprocess from launch until its pipes close and it is reaped."""

import asyncio
from contextlib import suppress
from typing import Any

from tgdrive.core.concurrency import journalled
from tgdrive.core.helper_memory import HelperMemory

_YIELD = 'echo 1000 2>/dev/null >/proc/self/oom_score_adj; exec nice -n 10 "$@"'


def yielding(*command: str) -> tuple[str, ...]:
    """Run a helper at low CPU priority, and end it first when memory runs out.

    The shell replaces itself, so the process ID and inherited files stay the same.
    """
    return ("/bin/sh", "-c", _YIELD, "sh", *command)


def job_memory(
    manager: Any,
    record: Any,
    memory: HelperMemory,
    need: int,
    *,
    budgeted: bool = True,
):
    """Wait for room to run a job's helper, and show that in Transfers.

    The caller sets the next phase when the wait is over.
    """

    from tgdrive.transfers.manager import TransferCancelled

    async def waiting() -> None:
        await manager.registry.update(record.id, phase="waiting_for_memory")

    def check() -> None:
        if record.cancel_event.is_set():
            raise TransferCancelled("Transfer cancelled")

    return memory.reserve(
        need, background=True, budgeted=budgeted, on_wait=waiting, check=check
    )


async def _drain(reader: asyncio.StreamReader | None) -> None:
    if reader is not None:
        while await reader.read(64 * 1024):
            pass


async def _close_stdin(writer: asyncio.StreamWriter | None) -> None:
    if writer is not None:
        writer.close()
        with suppress(BrokenPipeError, ConnectionResetError):
            await writer.wait_closed()


@journalled
async def stop_worker(
    process: asyncio.subprocess.Process, *tasks: asyncio.Task
) -> None:
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.kill()
    if tasks:
        await cancel_worker_tasks(*tasks)
    # A full output pipe can otherwise stop asyncio from reaping the child.
    await asyncio.gather(
        process.wait(),
        _close_stdin(process.stdin),
        _drain(process.stdout),
        _drain(process.stderr),
    )


async def start_worker(*arguments: str, **options: Any) -> asyncio.subprocess.Process:
    launch = asyncio.create_task(asyncio.create_subprocess_exec(*arguments, **options))
    interrupted = False
    while True:
        try:
            process = await asyncio.shield(launch)
            break
        except asyncio.CancelledError:
            if launch.cancelled():
                raise
            interrupted = True
    if interrupted:
        await stop_worker(process)
        raise asyncio.CancelledError
    return process


@journalled
async def cancel_worker_tasks(*tasks: asyncio.Task) -> None:
    """Stop pipe I/O before the process owner drains the same streams."""
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)

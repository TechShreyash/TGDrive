"""Archive jobs on a small server wait for memory and explain a failure."""

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tgdrive.core import helper_memory
from tgdrive.core.helper_memory import HelperMemory
from tgdrive.transfers.manager import TransferCancelled
from tgdrive.transfers.worker_process import job_memory

ROOT = Path(__file__).resolve().parents[2]


async def test_a_waiting_job_says_that_it_waits_for_memory():
    phases = []

    async def update(job_id, *, phase):
        phases.append((job_id, phase))

    manager = SimpleNamespace(registry=SimpleNamespace(update=update))
    record = SimpleNamespace(id="job", cancel_event=asyncio.Event())
    memory = HelperMemory(lambda: 100, free_memory=lambda: None)
    async with job_memory(manager, record, memory, 100) as granted:
        assert granted == 100 and phases == []

        async def next_job():
            async with job_memory(manager, record, memory, 100):
                return memory.running

        second = asyncio.create_task(next_job())
        await asyncio.sleep(0.01)
        assert phases == [("job", "waiting_for_memory")]
        assert not second.done()
    assert await asyncio.wait_for(second, 1) == 1
    assert memory.running == memory.reserved == 0


async def test_cancelling_a_waiting_job_does_not_wait_for_memory(monkeypatch):
    monkeypatch.setattr(helper_memory, "CHECK_SECONDS", 0.01)
    manager = SimpleNamespace(registry=SimpleNamespace(update=AsyncMock()))
    record = SimpleNamespace(id="job", cancel_event=asyncio.Event())
    memory = HelperMemory(lambda: 100, free_memory=lambda: None)
    async with memory.reserve(100):

        async def job():
            async with job_memory(manager, record, memory, 100):
                pytest.fail("a cancelled job must not start")

        waiting = asyncio.create_task(job())
        await asyncio.sleep(0.03)
        assert not waiting.done()
        record.cancel_event.set()
        with pytest.raises(TransferCancelled):
            await asyncio.wait_for(waiting, 1)
        assert (memory.running, memory.waiting) == (1, 0)


@pytest.mark.parametrize(
    ("memory", "raised", "expected"),
    [
        (None, "", "result"),
        (100 * 1024**2, "", "needs more memory than this server has free"),
        (None, "worker.WorkerError('Its own reason, not memory')", "Its own reason"),
    ],
)
def test_the_archive_worker_names_a_lack_of_memory(memory, raised, expected):
    script = f"""
from tgdrive.transfers import archive_worker as worker

def extract(request):
    if {bool(raised)}:
        raise {raised or None}
    return len(bytearray(200 * 1024**2))

worker.extract = extract
worker.run()
"""
    result = subprocess.run(  # noqa: S603 - this interpreter and a fixed script
        [sys.executable, "-c", script],
        input=json.dumps({"limit": 1000, "memory": memory}).encode() + b"\n",
        capture_output=True,
        cwd=ROOT,
        timeout=60,
    )
    [(kind, message)] = json.loads(result.stdout).items()
    assert expected in (kind if kind == "result" else message)

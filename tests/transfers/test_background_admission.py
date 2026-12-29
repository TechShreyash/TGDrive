import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest

from tgdrive.media.media_scheduler import media_priority
from tgdrive.observability.traffic import TrafficCounters, TrafficMiddleware
from tgdrive.telegram.bot_intake import BotIntake
from tgdrive.transfers.background import BackgroundAdmission
from tgdrive.transfers.bandwidth import PayloadBudget
from tgdrive.transfers.manager import TransferManager
from tgdrive.transfers.tasks import TransferRegistry, TransferStatus


def sample(admission, *, cpu=25, preview_waiting=False, lanes=50, memory=1024**3):
    admission.sample(
        {"cpus": 8, "stream_memory_available": memory, "disk_effective_free": 10**12},
        lanes=lanes,
        cpu_percent=cpu,
        preview_waiting=preview_waiting,
        disk_reserve=1024**3,
    )


@pytest.mark.parametrize(
    ("room", "places"),
    [
        ({}, 16),
        ({"lanes": 3}, 3),  # One bot.
        ({"memory": 40 * 1024**2}, 2),  # A very small server.
        ({"cpu": 90}, 1),
        ({"preview_waiting": True}, 1),
    ],
)
def test_the_first_files_after_a_start_do_not_wait_for_each_other(room, places):
    admission = BackgroundAdmission()
    sample(admission, lanes=0)  # Telegram is not connected yet.
    assert admission.limit == 1
    sample(admission, **room)
    assert admission.limit == places
    # Afterwards only demand adds places.
    sample(admission, **room)
    assert admission.limit == places


async def test_bot_jobs_grow_under_demand_and_keep_active_work_under_pressure():
    admission = BackgroundAdmission()
    sample(admission, lanes=1)
    registry = TransferRegistry(ttl_seconds=60)
    manager = cast(
        TransferManager,
        SimpleNamespace(pool=SimpleNamespace(background=admission), registry=registry),
    )
    started = asyncio.Queue()
    finish = asyncio.Event()

    async def process(record):
        # Publishing within an admitted import must not take a second slot.
        async with admission.slot():
            started.put_nowait(record.id)
            await finish.wait()
        await registry.update(record.id, status=TransferStatus.COMPLETED)

    queue = BotIntake(manager, process, AsyncMock())
    records = [
        await queue.submit(f"{i:032x}", 5, {"bot_source": {"account": "main"}})
        for i in range(3)
    ]
    queue.start()
    try:
        assert await asyncio.wait_for(started.get(), 2) == records[0].id
        assert admission.active == admission.limit == 1
        sample(admission)
        assert await asyncio.wait_for(started.get(), 2) == records[1].id
        assert admission.active == admission.limit == 2
        admission.preview_started()
        sample(admission, preview_waiting=True)
        assert admission.active == 2
        assert admission.limit == 1
        assert records[2].task is None
        admission.preview_finished()
        finish.set()
        assert await asyncio.wait_for(started.get(), 2) == records[2].id
        await asyncio.gather(
            *(record.task for record in records if record.task is not None)
        )
        assert admission.active == 0
    finally:
        finish.set()
        await queue.stop()
        await registry.shutdown()


async def test_waiting_background_stage_is_cancellable_without_leaking_admission():
    gate = BackgroundAdmission()
    entered = asyncio.Event()

    async def work():
        async with gate.slot():
            entered.set()

    async with gate.slot():
        # A task spawned from this scope must still own its own slot.
        task = asyncio.create_task(work())
        await asyncio.sleep(0)
        assert gate.snapshot()["waiting"] == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert gate.active == 1
        assert not entered.is_set()
    async with gate.slot():
        assert gate.active == 1
    assert gate.active == 0


@pytest.mark.parametrize(
    ("path", "query", "preview"),
    [
        ("/file", b"preview=1", True),
        ("/file", b"preview=1&download=1", False),
        ("/file", b"path=%2Fvideo", False),
        ("/api/v1/preview", b"", True),
        ("/api/v1/books", b"", True),
        ("/api/v1/archive-entry", b"preview=1", True),
        ("/api/v1/archive-entry", b"entry=a.txt", False),
        ("/api/v1/thumbnail", b"", True),
        ("/api/v1/poster", b"", True),
        ("/api/v1/media", b"", True),
    ],
)
async def test_preview_intent_reaches_body_pacing_and_releases_pressure_at_first_bytes(
    path, query, preview
):
    gate = BackgroundAdmission()
    observed = []

    async def app(scope, receive, send):
        observed.append((media_priority.get(), gate.pending_previews))
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b"", "more_body": True})
        assert gate.pending_previews == int(preview)
        await send({"type": "http.response.body", "body": b"abc", "more_body": True})
        assert gate.pending_previews == 0

    middleware = TrafficMiddleware(app, TrafficCounters(), gate)
    await middleware(
        {"type": "http", "method": "GET", "path": path, "query_string": query},
        AsyncMock(),
        AsyncMock(),
    )
    assert observed == [("playback" if preview else "demand", int(preview))]
    assert media_priority.get() == "demand"
    assert gate.pending_previews == 0


async def test_capped_payload_finishes_current_quantum_then_prefers_waiting_preview():
    budget = PayloadBudget()
    await budget.configure(1024)
    admissions = []

    async def transfer(label, priority):
        with media_priority.set(priority):
            await budget.acquire(budget.quantum())
        admissions.append(label)

    tasks = [
        asyncio.create_task(transfer("running download", "demand")),
        asyncio.create_task(transfer("queued download", "demand")),
        asyncio.create_task(transfer("preview", "playback")),
    ]
    await asyncio.wait_for(asyncio.gather(*tasks), 2)
    assert admissions == ["running download", "preview", "queued download"]

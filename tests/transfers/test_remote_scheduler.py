"""Offline admission and pacing checks; no network timing benchmarks."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager

import pytest

from tgdrive.transfers.remote_scheduler import (
    WARM_BYTES_PER_SECOND,
    URLDownloadScheduler,
)


async def wait(operation):
    return await operation


async def test_two_full_speed_slots_promote_waiting_sources_fifo():
    scheduler = URLDownloadScheduler()
    contexts = [scheduler.admit(wait) for _ in range(4)]
    tickets = [await context.__aenter__() for context in contexts]
    try:
        assert [ticket.full_speed for ticket in tickets] == [True, True, False, False]
        await contexts.pop(0).__aexit__(None, None, None)
        assert [ticket.full_speed for ticket in tickets] == [True, True, True, False]
    finally:
        for context in reversed(contexts):
            await context.__aexit__(None, None, None)
    assert scheduler._tickets == []
    assert scheduler._monitor is None


async def test_storage_eligibility_and_live_settings_control_promotions():
    scheduler = URLDownloadScheduler(1)
    ready = False
    async with AsyncExitStack() as stack:
        first = await stack.enter_async_context(scheduler.admit(wait))
        held = await stack.enter_async_context(scheduler.admit(wait, lambda: ready))
        eligible = await stack.enter_async_context(scheduler.admit(wait))
        await scheduler.configure(2)
        assert first.full_speed and eligible.full_speed and not held.full_speed
        ready = True
        await scheduler.configure(3)
        assert held.full_speed
        await scheduler.configure(1)
        fourth = await stack.enter_async_context(scheduler.admit(wait))
        assert not fourth.full_speed  # Existing full-speed work drains normally.
        assert sum(ticket.full_speed for ticket in scheduler._tickets) == 3


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_concurrency_is_a_positive_integer(limit):
    with pytest.raises(ValueError):
        URLDownloadScheduler(limit)


async def test_source_connections_are_bounded_and_queued_cancellation_is_clean():
    scheduler = URLDownloadScheduler(1)
    modes = []
    async with AsyncExitStack() as stack:
        for _ in range(9):
            await stack.enter_async_context(scheduler.admit(wait))
        entered = asyncio.Event()

        async def extra():
            async with scheduler.admit(wait, changed=modes.append):
                entered.set()

        pending = asyncio.create_task(extra())
        try:
            await asyncio.sleep(0)
            assert modes == ["queued"]
            assert not entered.is_set()
            assert len(scheduler._tickets) == 9
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert len(scheduler._tickets) == 9
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


async def test_waiting_reads_are_paced_and_promotion_wakes_them(monkeypatch):
    scheduler = URLDownloadScheduler(1)
    async with scheduler.admit(wait, lambda: False) as ticket:
        monkeypatch.setattr(
            "tgdrive.transfers.remote_scheduler.time.monotonic", lambda: 10
        )
        ticket.received(WARM_BYTES_PER_SECOND)
        assert ticket.next_read == 11
        waiting = asyncio.create_task(ticket.pace())
        await asyncio.sleep(0)
        assert not waiting.done()
        ticket.can_promote = lambda: True
        await scheduler.refresh()
        await asyncio.wait_for(waiting, 1)
        assert ticket.full_speed


async def test_warm_url_connections_open_while_background_admission_is_full(
    tmp_path, monkeypatch
):
    from aiohttp import web

    from tests.transfers.test_transfers import make_manager
    from tgdrive.transfers.background import BackgroundAdmission
    from tgdrive.transfers.remote import RemoteClient
    from tgdrive.transfers.tasks import TransferStatus

    chunk = 16 * 1024
    payloads = {
        "one.bin": (b"1" * chunk) + (b"A" * chunk),
        "two.bin": (b"2" * chunk) + (b"B" * chunk),
        "three.bin": (b"3" * chunk) + (b"C" * chunk),
    }
    got_request = {name: asyncio.Event() for name in payloads}
    release = {name: asyncio.Event() for name in payloads}
    uploaded: dict[str, bytes] = {}

    async def handle_file(request: web.Request) -> web.StreamResponse:
        name = request.match_info["name"]
        data = payloads[name]
        got_request[name].set()
        response = web.StreamResponse(
            status=200,
            headers={
                "Content-Length": str(len(data)),
                "Content-Type": "application/octet-stream",
            },
        )
        await response.prepare(request)
        await response.write(data[:chunk])
        await release[name].wait()
        await response.write(data[chunk:])
        await response.write_eof()
        return response

    app = web.Application()
    app.router.add_get("/files/{name}", handle_file)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

    manager, store, transport, pool = await make_manager(tmp_path, max_size=1024 * 1024)
    original_send_staged = transport.send_staged

    async def capture_send_staged(
        channel, path, *, file_name, progress, offset=0, size=None, **kwargs
    ):
        end = offset + size if size is not None else None
        uploaded[file_name] = path.read_bytes()[offset:end]
        return await original_send_staged(
            channel,
            path,
            file_name=file_name,
            progress=progress,
            offset=offset,
            size=size,
            **kwargs,
        )

    monkeypatch.setattr(transport, "send_staged", capture_send_staged)

    admission = BackgroundAdmission()
    # Scheduler allows 2 concurrent full-speed downloads, so BackgroundAdmission
    # (limit=1) is the sole gate preventing premature promotion.
    pool.background = admission
    manager.remote = RemoteClient(
        allow_private=True,
        download_concurrency=2,
        chunk_size=chunk,
    )

    async def wait_until(predicate, timeout=3.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while not predicate():
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("condition not met before timeout")
            await asyncio.sleep(0.01)

    records = {}
    try:
        one = await manager.start_remote(
            url=f"http://127.0.0.1:{port}/files/one.bin",
            destination="/",
            filename="one.bin",
        )
        records["one.bin"] = one
        await asyncio.wait_for(got_request["one.bin"].wait(), 3)
        await wait_until(
            lambda: one.context.get("download_mode") == "full" and admission.active == 1
        )

        # Submit two more URL imports while one.bin holds the only background slot.
        for name in ("two.bin", "three.bin"):
            records[name] = await manager.start_remote(
                url=f"http://127.0.0.1:{port}/files/{name}",
                destination="/",
                filename=name,
            )
            # Each warm connection must open immediately even though limit == 1.
            await asyncio.wait_for(got_request[name].wait(), 3)

        await wait_until(
            lambda: (
                records["two.bin"].current >= chunk
                and records["three.bin"].current >= chunk
            )
        )
        assert records["two.bin"].context.get("download_mode") == "warm"
        assert records["three.bin"].context.get("download_mode") == "warm"
        assert admission.active == 1

        # Preview pressure caps limit to 1 even if target grows to 2.
        admission.target = 2
        admission.preview_started()
        await manager.remote.scheduler.refresh()
        assert records["two.bin"].context.get("download_mode") == "warm"
        assert records["three.bin"].context.get("download_mode") == "warm"
        assert admission.active == 1

        # Release one.bin: oldest warm connection (two.bin) promotes FIFO,
        # while three.bin stays warm because preview keeps limit == 1.
        release["one.bin"].set()
        await wait_until(
            lambda: records["two.bin"].context.get("download_mode") == "full"
        )
        assert records["three.bin"].context.get("download_mode") == "warm"
        assert admission.active == 1

        # Clear preview pressure and release remaining files; warm bytes preserved.
        admission.preview_finished()
        release["two.bin"].set()
        release["three.bin"].set()
        await asyncio.wait_for(
            asyncio.gather(*(r.task for r in records.values() if r.task is not None)),
            5,
        )
        for name, expected in payloads.items():
            assert records[name].status is TransferStatus.COMPLETED, records[name].error
            assert uploaded[name] == expected
        assert admission.active == 0
    finally:
        for event in release.values():
            event.set()
        for record in records.values():
            if record.task is not None and not record.task.done():
                record.cancel_event.set()
        await manager.close()
        await pool.stop()
        store.close()
        await runner.cleanup()


async def test_job_in_line_for_a_background_slot_keeps_its_full_speed_turn():
    scheduler = URLDownloadScheduler(1)
    asked = []

    async with (
        scheduler.admit(wait, lambda: asked.append("first")) as first,
        scheduler.admit(wait, lambda: asked.append("second") or True) as second,
    ):
        await scheduler.refresh()
        assert set(asked) == {"first"}
        assert not first.full_speed and not second.full_speed


@asynccontextmanager
async def held_url_imports(tmp_path, names):
    """Start URL imports that stay open, with one background slot already taken."""
    from aiohttp import web

    from tests.transfers.test_transfers import make_manager
    from tgdrive.transfers.background import BackgroundAdmission
    from tgdrive.transfers.remote import RemoteClient

    finish = asyncio.Event()

    async def handle(request):
        response = web.StreamResponse(headers={"Content-Length": "2"})
        await response.prepare(request)
        await response.write(b"a")
        await finish.wait()
        await response.write(b"b")
        return response

    app = web.Application()
    app.router.add_get("/{name}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]
    manager, store, _transport, pool = await make_manager(tmp_path, max_size=1024)
    admission = pool.background = BackgroundAdmission()
    manager.remote = RemoteClient(allow_private=True, download_concurrency=len(names))
    await admission.acquire()
    records = []
    try:
        for name in names:
            record = await manager.start_remote(
                url=f"http://127.0.0.1:{port}/{name}", destination="/", filename=name
            )
            records.append(record)
            waiting = len(records)
            await until(
                lambda waiting=waiting: admission.snapshot()["waiting"] == waiting
            )
        yield manager, admission, records
        finish.set()
        async with asyncio.timeout(5):
            await asyncio.gather(*(record.task for record in records))
        assert admission.active == 0
        assert admission.snapshot()["waiting"] == 0
    finally:
        finish.set()
        for record in records:
            record.cancel_event.set()
        await manager.close()
        await pool.stop()
        store.close()
        await runner.cleanup()


async def until(ready):
    async with asyncio.timeout(5):
        while not ready():  # noqa: ASYNC110 - observe committed state
            await asyncio.sleep(0.001)


async def test_url_import_takes_its_turn_between_other_background_jobs(tmp_path):
    async with held_url_imports(tmp_path, ["one.bin"]) as (_manager, admission, [url]):
        later = asyncio.create_task(admission.acquire())
        await asyncio.sleep(0)
        assert url.context["download_mode"] == "warm"

        admission.release()
        await until(lambda: url.context["download_mode"] == "full")
        assert not later.done()
        assert admission.active == 1

        admission.target = 2
        admission._notify()
        await asyncio.wait_for(later, 1)
        admission.release()


async def test_lowered_limit_returns_a_slot_the_url_import_cannot_use(tmp_path):
    async with held_url_imports(tmp_path, ["one.bin", "two.bin"]) as (
        manager,
        admission,
        [one, two],
    ):
        await manager.remote.scheduler.configure(1)
        admission.target = 2
        admission.release()
        await until(lambda: one.context["download_mode"] == "full")
        await until(lambda: admission.active == 1)
        assert two.context["download_mode"] == "warm"


async def test_cancelled_url_import_leaves_the_background_line(tmp_path):
    async with held_url_imports(tmp_path, ["one.bin"]) as (_manager, admission, [url]):
        url.cancel_event.set()
        await asyncio.wait_for(url.task, 5)
        assert admission.snapshot()["waiting"] == 0
        assert admission.active == 1
        admission.release()

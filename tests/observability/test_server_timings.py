"""Slow databases, freezes and long changes must be visible to the owner."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest
from fastapi import FastAPI
from pymongo.monitoring import CommandFailedEvent, CommandSucceededEvent
from starlette.responses import StreamingResponse

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login
from tgdrive.core.timings import RecentTimings
from tgdrive.observability import server_timings
from tgdrive.observability.server_timings import (
    DATABASE,
    EventLoopMonitor,
    MeasuredWriteLock,
    RequestTimingMiddleware,
    RouteTimings,
    measure_round_trip,
    warn_about_distance,
)


def command(milliseconds: float, *, failed: bool = False) -> None:
    """Report one finished MongoDB command, as PyMongo does in the calling thread."""
    event = SimpleNamespace(duration_micros=milliseconds * 1000)
    if failed:
        DATABASE.failed(cast(CommandFailedEvent, event))
    else:
        DATABASE.succeeded(cast(CommandSucceededEvent, event))


def test_mongodb_client_reports_every_command_to_the_timings():
    from tgdrive.storage.mongo import MongoBackend

    # No server is contacted before the first command.
    backend = MongoBackend("mongodb://127.0.0.1:1/?serverSelectionTimeoutMS=1", "x")
    try:
        listeners = backend.client.options.event_listeners
        assert DATABASE in listeners
        assert isinstance(backend._write_lock, MeasuredWriteLock)
    finally:
        backend.client.close()


async def test_routes_show_their_time_errors_and_database_work(monkeypatch):
    monkeypatch.setattr(DATABASE, "commands", RecentTimings())
    routes = RouteTimings()
    app = FastAPI()
    app.add_middleware(RequestTimingMiddleware, routes=routes)
    background: list[asyncio.Task[None]] = []

    @app.get("/api/items/{item}")
    async def item(item: str):
        await asyncio.to_thread(command, 2)
        await asyncio.gather(
            asyncio.to_thread(command, 3), asyncio.to_thread(command, 4, failed=True)
        )

        async def later():
            await asyncio.sleep(0.05)
            await asyncio.to_thread(command, 100)

        background.append(asyncio.create_task(later()))
        return {"item": item}

    @app.get("/api/broken")
    async def broken():
        raise RuntimeError("synthetic failure")

    @app.get("/file")
    async def media():
        async def body():
            yield b"first"
            await asyncio.sleep(0.1)
            yield b"last"

        return StreamingResponse(body())

    transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx2.AsyncClient(transport=transport, base_url="http://x") as client:
        for name in ("private-id-1", "private-id-2"):
            assert (await client.get(f"/api/items/{name}")).is_success
        assert (await client.get("/api/broken")).status_code == 500
        assert (await client.get("/file")).content == b"firstlast"
        assert (await client.get("/unknown-private-path")).status_code == 404
    await asyncio.gather(*background)

    rows = {row["route"]: row for row in routes.snapshot()}
    # Paths can hold share tokens and IDs, so only route templates are kept.
    assert set(rows) == {
        "GET /api/items/{item}",
        "GET /api/broken",
        "GET /file",
        "Other",
    }
    items = rows["GET /api/items/{item}"]
    assert (items["count"], items["errors"]) == (2, 0)
    # Work that the request left running in the background is not its own.
    assert items["average_database_commands"] == 3
    assert items["average_database_ms"] == pytest.approx(9)
    assert rows["GET /api/broken"]["errors"] == 1
    # A stream counts until its first byte, not for as long as it plays.
    assert rows["GET /file"]["max_ms"] < 90
    summary = DATABASE.commands.snapshot()
    assert summary["count"] == 8 and summary["max_ms"] == pytest.approx(100)


async def test_cancelled_requests_are_not_counted_as_errors():
    routes = RouteTimings()
    entered = asyncio.Event()

    async def app(_scope, _receive, _send):
        entered.set()
        await asyncio.Event().wait()

    middleware: Any = RequestTimingMiddleware(app, routes=routes)
    request = asyncio.create_task(
        middleware({"type": "http", "method": "GET"}, None, None)
    )
    await entered.wait()
    request.cancel()
    await asyncio.gather(request, return_exceptions=True)
    assert request.cancelled() and routes.snapshot() == []


def test_write_lock_measures_waiting_and_holding_once_per_change(monkeypatch, caplog):
    lock = MeasuredWriteLock()
    entered = threading.Event()

    def change():
        entered.set()
        with lock, lock:
            pass

    with lock:
        waiting = threading.Thread(target=change)
        waiting.start()
        assert entered.wait(2)
        assert lock._is_owned()
        time.sleep(0.05)
    waiting.join(2)
    assert not waiting.is_alive() and not lock._is_owned()
    waited, held = lock.waited.snapshot(), lock.held.snapshot()
    assert waited["count"] == held["count"] == 2
    assert waited["max_ms"] >= 30 and held["max_ms"] >= 45
    assert "catalog change" not in caplog.text

    monkeypatch.setattr(server_timings, "SLOW_WRITE_LOCK_SECONDS", 0.0)
    with pytest.raises(RuntimeError, match="synthetic"), lock:
        raise RuntimeError("synthetic failed change")
    assert not lock._is_owned() and "One catalog change took" in caplog.text


async def test_blocked_event_loop_is_reported_without_flooding_the_log(caplog):
    monitor = EventLoopMonitor()
    monitor.start()
    try:
        await asyncio.sleep(0.12)
        assert monitor.delays.snapshot()["count"] >= 1
        assert "did not react" not in caplog.text
        time.sleep(0.4)  # noqa: ASYNC251 - the freeze under test
        await asyncio.sleep(0.1)
        assert caplog.text.count("did not react") == 1
        assert monitor.delays.snapshot()["max_ms"] >= 300
        for _ in range(3):
            monitor.observe(1.0)
        assert caplog.text.count("did not react") == 1
        assert monitor._warned_at is not None
        monitor._warned_at -= server_timings.FREEZE_WARNING_INTERVAL
        monitor.observe(1.0)
        assert "since the last message: 4" in caplog.text
    finally:
        monitor.stop()
    count = monitor.delays.snapshot()["count"]
    await asyncio.sleep(0.12)
    assert monitor.delays.snapshot()["count"] == count


@pytest.mark.parametrize(("milliseconds", "warned"), [(0.3, False), (64, True)])
def test_only_a_distant_database_causes_a_warning(caplog, milliseconds, warned):
    pauses = iter([0.2, *[milliseconds / 1000 + extra for extra in (0.01, 0, 0.02)]])

    class Backend:
        def ping(self):
            # The first answer also opens the connection, so it does not count.
            time.sleep(next(pauses))

    seconds = measure_round_trip(cast(Any, Backend()))
    assert milliseconds <= seconds * 1000 < milliseconds + 9
    warn_about_distance(seconds)
    assert ("MongoDB takes" in caplog.text) is warned


def test_performance_api_returns_chosen_sections_and_new_samples(
    app_client, monkeypatch
):
    client, store, _, _ = app_client
    login(client)
    calls: list[str] = []
    statistics = store.statistics
    monkeypatch.setattr(
        store, "statistics", lambda: calls.append("drive") or statistics()
    )
    from tgdrive.observability import performance_api

    monkeypatch.setattr(
        performance_api,
        "database_snapshot",
        lambda _runtime: calls.append("database") or {"used_bytes": 1},
    )
    whole = client.get("/api/v1/performance").json()
    assert set(performance_api.PERFORMANCE_SECTIONS) < set(whole)
    assert {"resource_summary", "drive_sampled_at", "history_scope"} < set(whole)
    timings = whole["timings"]
    assert set(timings["threads"]) == {"io", "write", "hash"}
    assert timings["event_loop_delay"]["count"] >= 0
    assert "POST /api/checkPassword" in {row["route"] for row in timings["routes"]}
    # MongoDB computes its size; asking again within a minute reuses the answer.
    assert client.get("/api/v1/performance").json()["database"] == {"used_bytes": 1}
    assert calls.count("database") == 1

    calls.clear()
    part = client.get("/api/v1/performance?include=traffic,timings").json()
    assert set(part) == {"traffic", "timings", "history_scope", "reported_at"}
    assert calls == []
    newest = part["traffic"]["history"][-1]["at"]
    later = client.get(
        "/api/v1/performance", params={"include": "traffic", "history_since": newest}
    ).json()
    assert all(row["at"] > newest for row in later["traffic"]["history"])
    earlier = client.get(
        "/api/v1/performance", params={"include": "traffic", "history_since": 0}
    ).json()
    assert newest in {row["at"] for row in earlier["traffic"]["history"]}
    usage = client.get("/api/v1/performance?include=cache_usage").json()
    assert set(usage) == {"cache", "history_scope", "reported_at"}
    assert set(whole["cache"]) - set(usage["cache"]) == {"files"}
    assert usage["cache"]["file_counts"] == {"ready": 0, "partial": 0}
    for wrong in ("include=traffic,unknown", "include=", "history_since=-1"):
        assert client.get(f"/api/v1/performance?{wrong}").status_code == 422


def test_new_samples_leave_out_what_each_account_sent_before(app_client):
    client, _store, runtime, _settings = app_client
    login(client)
    samples = [{"at": at, "active": 0} for at in (10.0, 13.0, 16.0)]
    account = {"name": "one", "requests": {"active": 1, "history": samples}}
    runtime.pool = SimpleNamespace(
        performance_snapshot=lambda: {
            "history": samples,
            "accounts": [account, {"name": "offline", "requests": None}],
        }
    )
    url = "/api/v1/performance?include=telegram"
    assert client.get(url).json()["telegram"]["accounts"][0] == account
    telegram = client.get(url + "&history_since=13").json()["telegram"]
    assert telegram["history"] == samples[2:]
    assert telegram["accounts"] == [
        {"name": "one", "requests": {"active": 1, "history": samples[2:]}},
        {"name": "offline", "requests": None},
    ]

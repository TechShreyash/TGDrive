"""The web port opens before the drive, and stopping never waits for a player."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from starlette.responses import StreamingResponse

from tests.support.app_fixtures import FakeRuntime, make_settings
from tests.support.mongo_fixtures import new_store, register_test_backend
from tgdrive.transfers.bandwidth import FileBandwidth
from tgdrive.web import service_gate
from tgdrive.web.app import create_app
from tgdrive.web.file_bandwidth import FileBandwidthMiddleware
from tgdrive.web.service_gate import ServiceGate, ServiceGateMiddleware


class SlowRuntime(FakeRuntime):
    """A drive whose startup finishes, or fails, when the test says so."""

    def __init__(self, store) -> None:
        super().__init__(store)
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.failure: BaseException | None = None
        self.cancelled = False
        self.stop_process: Any = None

    async def start(self) -> None:
        self.entered.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        if self.failure is not None:
            raise self.failure
        await super().start()


@pytest.fixture
def served(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    runtime = SlowRuntime(new_store(tmp_path / "drive.json"))
    register_test_backend(monkeypatch, settings, runtime.mongo)
    app = create_app(settings, runtime=runtime)
    stopped = asyncio.Event()
    app.state.stop_process = stopped.set
    return app, runtime, stopped


def browser(app) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    )


async def test_port_opens_at_once_and_nothing_reaches_the_unready_drive(served):
    app, runtime, stopped = served
    password = {"pass": "correct horse battery staple"}
    async with app.router.lifespan_context(app), browser(app) as client:
        await asyncio.wait_for(runtime.entered.wait(), 5)
        assert (await client.get("/health/live")).json() == {"status": "ok"}
        healthy = await client.get("/healthz")
        assert (healthy.status_code, healthy.json()) == (200, {"status": "starting"})
        assert (await client.get("/health/ready")).status_code == 503

        page = await client.get("/share", headers={"Accept": "text/html"})
        assert page.status_code == 503 and "TGDrive is starting" in page.text
        assert 'http-equiv="refresh"' in page.text
        assert page.headers["cache-control"] == "no-store"
        assert page.headers["x-frame-options"] == "DENY"
        assert (await client.get("/static/brand/favicon.svg")).status_code == 200

        # Sign-in, shares and recovery stay closed until ownership is settled.
        for response in (
            await client.post("/api/checkPassword", json=password),
            await client.get("/api/v1/session"),
            await client.get("/api/v1/replica"),
            await client.get("/file", params={"path": "/x", "auth": "token"}),
            await client.post("/api/getDirectory", json={"path": "/share_x"}),
        ):
            assert response.status_code == 503
            assert response.json()["code"] == "STARTING"
            assert response.headers["retry-after"] == "3"
        assert client.cookies.get("tgdrive_session") is None

        runtime.release.set()
        while app.state.gate.starting:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        assert (await client.post("/api/checkPassword", json=password)).is_success
        assert (await client.get("/api/v1/session")).json()["authenticated"] is True
        assert (await client.get("/healthz")).json() == {"status": "ok"}
        assert runtime.stop_process == stopped.set
        assert not runtime.stopped
    assert runtime.stopped and not stopped.is_set()


async def test_failed_start_stops_the_process(served, caplog):
    app, runtime, stopped = served
    runtime.failure = RuntimeError("synthetic startup failure")
    async with app.router.lifespan_context(app):
        runtime.release.set()
        await asyncio.wait_for(stopped.wait(), 5)
        assert "TGDrive could not start" in caplog.text
        assert app.state.gate.starting


async def test_stop_during_startup_does_not_wait_for_it(served):
    app, runtime, stopped = served

    async def serve():
        async with app.router.lifespan_context(app):
            await runtime.entered.wait()

    await asyncio.wait_for(serve(), 5)
    assert runtime.cancelled and not runtime.ready and not stopped.is_set()


async def test_shutdown_failure_is_still_reported():
    gate = ServiceGate()

    @asynccontextmanager
    async def services():
        yield
        raise RuntimeError("synthetic shutdown failure")

    with pytest.raises(RuntimeError, match="shutdown failure"):
        async with gate.background_start(services(), on_failure=lambda: None):
            while gate.starting:  # noqa: ASYNC110
                await asyncio.sleep(0)


@pytest.mark.parametrize("limited", [False, True])
async def test_shutdown_ends_playing_media_but_lets_short_responses_finish(
    monkeypatch, limited
):
    monkeypatch.setattr(service_gate, "STREAM_GRACE_SECONDS", 0.05)
    playing, closed = asyncio.Event(), asyncio.Event()

    async def body():
        try:
            yield b"first"
            playing.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    async def media(scope, receive, send):
        await StreamingResponse(body())(scope, receive, send)

    application = (
        FileBandwidthMiddleware(media, bandwidth=FileBandwidth()) if limited else media
    )
    gate = ServiceGate()
    guarded = ServiceGateMiddleware(application, gate=gate)
    delivered = []

    async def receive():
        if not delivered:
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.Event().wait()

    async def send(message):
        delivered.append(message)

    def request(app, path):
        scope = {
            "type": "http",
            "method": "GET",
            "path": path,
            "headers": [],
            "asgi": {"spec_version": "2.3"},
        }
        return asyncio.create_task(app(scope, receive, send))

    stream = request(guarded, "/file")
    await asyncio.wait_for(playing.wait(), 5)
    gate.begin_shutdown()
    await asyncio.sleep(0)
    assert not stream.done()
    await asyncio.wait_for(stream, 5)
    assert closed.is_set()
    # Not a complete answer, so the player asks for the rest with a Range request.
    assert not any(
        message["type"] == "http.response.body" and not message.get("more_body")
        for message in delivered
    )
    closed.clear()
    await asyncio.wait_for(request(guarded, "/file"), 5)
    await asyncio.wait_for(request(guarded, "/api/v1/archive-entry"), 5)

    async def short(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"done"})

    delivered.clear()
    await request(ServiceGateMiddleware(short, gate=gate), "/api/v1/session")
    assert delivered[-1]["body"] == b"done"


@pytest.mark.parametrize("starting", [False, True])
async def test_backups_are_told_to_stop_before_open_requests_finish(
    monkeypatch, starting
):
    """Requests may take ten seconds. A long backup step must not begin after that."""
    import uvicorn

    from tgdrive.server import Server

    events = []

    async def drain(_server, _sockets=None):
        events.append("requests")

    monkeypatch.setattr(uvicorn.Server, "shutdown", drain)
    gate = ServiceGate()
    gate.starting = starting
    server = Server(uvicorn.Config(lambda: None))
    runtime = SimpleNamespace(stop_backups=lambda: events.append("backups"))
    server.app = SimpleNamespace(state=SimpleNamespace(gate=gate, runtime=runtime))
    await server.shutdown()
    # The end of its start task stops a drive that is still opening.
    assert events == (["requests"] if starting else ["backups", "requests"])

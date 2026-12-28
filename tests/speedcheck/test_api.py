"""Who may start a check and read its result, and what an unused check costs."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.support.app_fixtures import FakeRuntime, app_client, login, make_settings
from tests.support.mongo_fixtures import new_store, register_test_backend
from tgdrive.speedcheck.api import LOCAL_PATH
from tgdrive.speedcheck.cleanup_record import RECORD_FILE
from tgdrive.speedcheck.local_access import local_token
from tgdrive.speedcheck.report import build_report, measured
from tgdrive.speedcheck.service import Options
from tgdrive.web.app import create_app

__all__ = ["app_client"]

REPORT = build_report(
    [measured("database_answer", 64)],
    version="2.3.0",
    finished_at="2026-12-27 10:00 UTC",
    seconds=60,
    small=False,
    busy=False,
    environment={},
)


class FakeCheck:
    """Stands in for the measuring service."""

    def __init__(self) -> None:
        self.started: list[Options] = []
        self.cancelled = self.closed = False
        self.report: dict[str, Any] | None = None

    def snapshot(self):
        return {"phase": "running", "report": self.report}

    async def start(self, options):
        self.started.append(options)
        return self.snapshot()

    async def cancel(self):
        self.cancelled = True
        return {"phase": "cancelled", "report": None}

    async def close(self):
        self.closed = True


@pytest.fixture
def check(app_client):
    client, _, _, settings = app_client
    settings.resolved_data_dir.mkdir(exist_ok=True)
    client.app.state.speed_check = found = FakeCheck()
    yield found


def test_every_page_route_needs_the_owner(app_client):
    client = app_client[0]
    for path in ("", "/report", "/browser?size=5"):
        assert client.get("/api/v1/speedcheck" + path).status_code == 401
    for path in ("", "/cancel", "/browser"):
        assert client.post("/api/v1/speedcheck" + path, json={}).status_code == 401


def test_the_owner_starts_follows_stops_and_exports_a_check(app_client, check):
    client = app_client[0]
    login(client)
    started = client.post(
        "/api/v1/speedcheck",
        json={"telegram": False, "browser": {"answer_ms": 12.5, "upload_mbps": None}},
    )
    assert started.status_code == 202
    assert check.started == [
        Options(telegram=False, browser=(("browser_answer", 12.5),))
    ]
    assert client.get("/api/v1/speedcheck").json()["phase"] == "running"
    assert client.get("/api/v1/speedcheck/report").status_code == 404
    check.report = REPORT
    markdown = client.get("/api/v1/speedcheck/report")
    assert markdown.headers["content-type"].startswith("text/markdown")
    assert "tgdrive-speed-check.md" in markdown.headers["content-disposition"]
    assert markdown.text.startswith("# TGDrive speed check")
    exported = client.get("/api/v1/speedcheck/report?format=json")
    assert exported.json() == REPORT
    assert client.post("/api/v1/speedcheck/cancel").json()["phase"] == "cancelled"
    assert check.cancelled


@pytest.mark.parametrize(
    "browser", [{"answer_ms": -1}, {"answer_ms": "Infinity"}, {"name": "x"}]
)
def test_browser_readings_are_validated(app_client, check, browser):
    client = app_client[0]
    login(client)
    answer = client.post("/api/v1/speedcheck", json={"browser": browser})
    assert answer.status_code == 422
    assert not check.started


def test_browser_bytes_are_bounded_in_both_directions(app_client):
    client = app_client[0]
    login(client)
    answer = client.get("/api/v1/speedcheck/browser?size=300000")
    assert len(answer.content) == 300000
    assert "no-transform" in answer.headers["cache-control"]
    assert client.get("/api/v1/speedcheck/browser?size=99999999").status_code == 422
    sent = client.post("/api/v1/speedcheck/browser", content=b"x" * 1_000_000)
    assert sent.json() == {"received": 1_000_000}
    too_large = client.post(
        "/api/v1/speedcheck/browser", content=b"x" * (4 * 1024**2 + 1)
    )
    assert too_large.status_code == 413


def test_an_unused_check_answers_without_loading_the_measuring_code(app_client):
    client = app_client[0]
    login(client)
    assert client.get("/api/v1/speedcheck").json()["phase"] == "idle"
    assert client.post("/api/v1/speedcheck/cancel").json()["phase"] == "idle"
    assert client.app.state.speed_check is None


def test_the_app_does_not_import_the_measuring_code():
    code = (
        "import sys, tgdrive.web.app\n"
        "print([name for name in sys.modules if name.startswith('tgdrive.speedcheck')])"
    )
    found = subprocess.run(  # noqa: S603 - this interpreter and a fixed program
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert sorted(json.loads(found.stdout.replace("'", '"'))) == [
        "tgdrive.speedcheck",
        "tgdrive.speedcheck.api",
        "tgdrive.speedcheck.local_access",
    ]


# ------------------------------------------------------------ local command


@pytest.fixture
def local_client(app_client, monkeypatch):
    """The same app, reached over the loopback connection without a session."""
    client, _, _, settings = app_client
    monkeypatch.setattr("tgdrive.speedcheck.api.is_loopback", lambda _host: True)
    client.headers["host"] = "127.0.0.1:8000"
    return client, settings


def test_the_local_command_needs_its_token(local_client, check):
    client, settings = local_client
    body = {"action": "start"}
    assert client.get(LOCAL_PATH).status_code == 403
    assert client.post(LOCAL_PATH, json=body).status_code == 403
    with local_token(settings.resolved_data_dir) as token:
        wrong = {"Authorization": "Bearer " + "0" * 64}
        right = {"Authorization": "Bearer " + token}
        assert client.post(LOCAL_PATH, json=body, headers=wrong).status_code == 403
        assert not check.started
        assert client.post(LOCAL_PATH, json=body, headers=right).status_code == 202
        assert client.get(LOCAL_PATH, headers=right).json()["phase"] == "running"
        stop = client.post(LOCAL_PATH, json={"action": "cancel"}, headers=right)
        assert stop.json()["phase"] == "cancelled"
        # The token opens nothing else.
        assert client.get("/api/v1/speedcheck", headers=right).status_code == 401
        assert client.get("/api/v1/nodes", headers=right).status_code == 401
    assert client.get(LOCAL_PATH, headers=right).status_code == 403
    assert check.started == [Options()]


def test_the_token_does_not_work_through_a_proxy(local_client, check):
    client, settings = local_client
    with local_token(settings.resolved_data_dir) as token:
        headers = {"Authorization": "Bearer " + token}
        assert client.get(LOCAL_PATH, headers=headers).status_code == 200
        for proxied in ({"host": "drive.example"}, {"x-forwarded-for": "127.0.0.1"}):
            answer = client.get(LOCAL_PATH, headers=headers | proxied)
            assert answer.status_code == 403


def test_the_token_does_not_work_from_another_address(app_client, check):
    client, _, _, settings = app_client
    with local_token(settings.resolved_data_dir) as token:
        headers = {"Authorization": "Bearer " + token, "host": "127.0.0.1:8000"}
        # The test client is "testclient", which is not this machine.
        assert client.get(LOCAL_PATH, headers=headers).status_code == 403


# -------------------------------------------------------------------- demo


def test_demo_visitors_never_reach_the_check(tmp_path, monkeypatch):
    settings = make_settings(tmp_path).model_copy(update={"demo_mode": True})
    runtime = FakeRuntime(new_store())
    register_test_backend(monkeypatch, settings, runtime.mongo)
    app = create_app(settings, runtime=runtime)
    with TestClient(app, base_url="https://testserver") as client:
        login(client)
        app.state.speed_check = check = FakeCheck()
        check.report = REPORT
        for answer in (
            client.get("/api/v1/speedcheck"),
            client.get("/api/v1/speedcheck/report"),
            client.post("/api/v1/speedcheck", json={}),
            client.post("/api/v1/speedcheck/cancel"),
            client.post("/api/v1/speedcheck/browser", content=b"x"),
        ):
            assert answer.status_code == 403
            assert answer.json()["code"] == "DEMO_MODE_READ_ONLY"
        assert not check.started and not check.cancelled


# --------------------------------------------------------------- lifecycle


def test_a_start_resumes_only_a_recorded_cleanup(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    settings.resolved_data_dir.mkdir()
    runtime = FakeRuntime(new_store())
    register_test_backend(monkeypatch, settings, runtime.mongo)
    recovered = []
    monkeypatch.setattr(
        "tgdrive.speedcheck.service.SpeedCheck.recover",
        lambda self: recovered.append(self),
    )
    with TestClient(create_app(settings, runtime=runtime)) as client:
        assert client.app.state.speed_check is None  # type: ignore[attr-defined]
    assert not recovered
    (settings.resolved_data_dir / RECORD_FILE).write_text("{}")
    with TestClient(create_app(settings, runtime=runtime)):
        assert len(recovered) == 1


def test_shutdown_closes_a_check_before_telegram(app_client, check):
    client, _, runtime, _ = app_client
    order = []
    stop, close = runtime.stop, check.close

    async def stopping():
        order.append("runtime")
        await stop()

    async def closing():
        order.append("check")
        await close()

    runtime.stop, check.close = stopping, closing
    client.__exit__(None, None, None)
    assert order == ["check", "runtime"]
    client.__enter__()

"""Who may start a check and read its result, and what an unused check costs."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from tests.support.app_fixtures import FakeRuntime, app_client, login, make_settings
from tests.support.mongo_fixtures import new_store, register_test_backend
from tests.web.test_demo_admin_auth import ADMIN, ORIGIN, auth_client, sign_in
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.speedcheck import visitor_traffic
from tgdrive.speedcheck.api import LOCAL_PATH
from tgdrive.speedcheck.cleanup_record import RECORD_FILE
from tgdrive.speedcheck.last_result import LAST_FILE, save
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


def test_the_last_result_is_there_after_a_restart(app_client):
    client, _, _, settings = app_client
    settings.resolved_data_dir.mkdir(exist_ok=True)
    save(settings.resolved_data_dir, REPORT, None)
    login(client)
    route = "/api/v1/speedcheck"
    for state in (client.get(route).json(), client.post(route + "/cancel").json()):
        assert state["phase"] == "idle"
        assert state["report"]["slowest"] == "database_answer"
        assert state["report_age_seconds"] < 60
    assert "MongoDB answer" in client.get(route + "/report").text
    assert client.app.state.speed_check is None
    (settings.resolved_data_dir / LAST_FILE).write_text("damaged")
    assert client.get(route).json()["report"] is None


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
        "tgdrive.speedcheck.visitor_traffic",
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


OWNER_REPORT = build_report(
    [
        measured("database_answer", 20, slowest_ms=31.25),
        measured("browser_download", 0.5),
        measured(
            "telegram_upload",
            90,
            speeds=[
                {"label": label, "accounts": count, "value": value, "result": ""}
                for label, count, value in (
                    ("One account", 1, 45.0),
                    ("Both accounts", 2, 90.0),
                )
            ],
            accounts=[
                {
                    "label": "Account 1 (bot)",
                    "value": 46.0,
                    "result": "46 Mbps",
                    "problem": "a problem of this account",
                }
            ],
            large_file_accounts=2,
        )
        | {"previous": {"value": 11, "result": "11 Mbps", "better": True}},
    ],
    version="2.3.0",
    finished_at="2026-12-27 10:00 UTC",
    seconds=60,
    small=True,
    busy=False,
    environment={"Files": 4, "Python": "3.14.9", "MongoDB": "8.0.99", "New": "x"},
)


@contextmanager
def demo(tmp_path):
    with auth_client(tmp_path) as (client, _, _):
        client.headers.update(ORIGIN)
        assert client.post("/api/demo/session", json={}).status_code == 200
        assert isinstance(client.app, FastAPI)
        client.app.state.speed_check = check = FakeCheck()
        yield client, check


def test_a_visitor_starts_the_small_check_whatever_the_request_says(tmp_path):
    with demo(tmp_path) as (client, check):
        started = client.post(
            "/api/v1/speedcheck",
            json={
                "telegram": False,
                "small": False,
                "browser": {"answer_ms": 7, "download_mbps": 9},
            },
        )
        assert started.status_code == 202
        # The numbers of the visitor's browser never reach the shared check.
        assert check.started == [Options(telegram=True, small=True, visitor=True)]
        assert client.get("/api/v1/speedcheck").json()["phase"] == "running"


def test_only_the_owner_stops_a_check_of_a_demo(tmp_path):
    with demo(tmp_path) as (client, check):
        refused = client.post("/api/v1/speedcheck/cancel", json={})
        assert refused.status_code == 403
        assert refused.json()["code"] == "DEMO_MODE_READ_ONLY"
        assert not check.cancelled
        assert sign_in(client, ADMIN).status_code == 200
        body = {"telegram": False, "browser": {"answer_ms": 7}}
        assert client.post("/api/v1/speedcheck", json=body).status_code == 202
        assert check.started == [
            Options(telegram=False, browser=(("browser_answer", 7),))
        ]
        assert client.post("/api/v1/speedcheck/cancel", json={}).status_code == 200
        assert check.cancelled


def test_a_visitor_sees_no_private_reading_and_only_the_own_connection(tmp_path):
    with demo(tmp_path) as (client, check):
        check.report = OWNER_REPORT
        route = "/api/v1/speedcheck"
        own = "answer_ms=40&download_mbps=3"
        for answer in (
            client.get(route),
            client.get(route + "/report"),
            client.get(route + "/report?format=json"),
        ):
            assert answer.status_code == 200
            for private in (
                "0.5 Mbps",
                "3.14.9",
                "8.0.99",
                "New",
                "a problem of this account",
                "11 Mbps",
                "large_file_accounts",
                "31.25",
            ):
                assert private not in answer.text
        shared = client.get(route).json()["report"]
        assert shared["slowest"] == "database_answer"
        assert shared["environment"] == {"Files": 4}
        assert len(shared["stages"]) == 2
        # Chosen on purpose: what one account and all accounts reach, as numbers.
        [upload] = [row for row in shared["stages"] if row["id"] == "telegram_upload"]
        assert [row["value"] for row in upload["speeds"]] == [45, 90]
        assert upload["accounts"] == [
            {"label": "Account 1 (bot)", "value": 46.0, "result": "46 Mbps"}
        ]
        assert shared["answers"] == []

        mine = client.get(f"{route}?{own}").json()["report"]
        # The headline takes both parts into account.
        assert mine["slowest"] == "browser_download"
        assert "3 Mbps" in mine["summary"]
        values = {stage["id"]: stage["value"] for stage in mine["stages"]}
        assert values["browser_answer"] == 40
        assert values["browser_upload"] is None
        # An answer from the shared speed and the own one is only for this visitor.
        own_upload = client.get(f"{route}?upload_mbps=90").json()["report"]
        assert [found["id"] for found in own_upload["answers"]] == ["upload"]
        assert "3 min to Telegram" in own_upload["answers"][0]["reason"]
        exported = client.get(f"{route}/report?format=markdown&{own}").text
        assert "| Server to your browser | 3 Mbps |" in exported
        started = client.post(route, json={"browser": {"download_mbps": 3}})
        assert started.json()["report"]["slowest"] == "browser_download"

        # The next visitor, and the owner, see nothing of it.
        assert client.get(route).json()["report"] == shared
        assert check.report == OWNER_REPORT
        assert client.get(route + "?answer_ms=-1").status_code == 422
        assert sign_in(client, ADMIN).status_code == 200
        assert client.get(f"{route}?{own}").json()["report"] == OWNER_REPORT


def test_a_failure_tells_a_visitor_no_setting_of_the_server(tmp_path, monkeypatch):
    with demo(tmp_path) as (client, check):
        state = {"phase": "failed", "detail": "Check DATA_DIR.", "report": None}
        monkeypatch.setattr(check, "snapshot", lambda: state)
        assert client.get("/api/v1/speedcheck").json()["detail"] == ""
        assert client.get("/api/v1/speedcheck").json()["report"] is None
        # What this browser measured is shown all the same.
        own = client.get("/api/v1/speedcheck?download_mbps=3").json()["report"]
        assert own["slowest"] == "browser_download"
        assert own["notes"] == ["Only your own connection was measured."]
        assert sign_in(client, ADMIN).status_code == 200
        assert client.get("/api/v1/speedcheck").json() == state


def test_a_visitor_gets_the_saved_result_with_the_own_connection(tmp_path):
    with demo(tmp_path) as (client, _):
        assert isinstance(client.app, FastAPI)
        client.app.state.speed_check = None
        data_dir = client.app.state.settings.resolved_data_dir
        data_dir.mkdir(exist_ok=True)
        save(data_dir, OWNER_REPORT, None)
        report = client.get("/api/v1/speedcheck?download_mbps=3").json()["report"]
        values = {stage["id"]: stage["value"] for stage in report["stages"]}
        assert values["browser_download"] == 3
        assert values["database_answer"] == 20
        # The note about the saved connection is for the owner.
        assert report["notes"] == []
        assert "Python" not in report["environment"]


def test_the_test_bytes_of_visitors_are_bounded(tmp_path):
    route = "/api/v1/speedcheck/browser"
    with demo(tmp_path) as (client, _):
        for answer in (
            client.get(f"{route}?size={visitor_traffic.MAX_DOWNLOAD + 1}"),
            client.post(route, content=b"x" * (visitor_traffic.MAX_UPLOAD + 1)),
        ):
            assert answer.status_code == 413
        assert isinstance(client.app, FastAPI) and client.portal is not None
        places = client.app.state.speed_check_traffic.places
        for _ in range(visitor_traffic.AT_THE_SAME_TIME):
            client.portal.call(places.acquire)
        for _ in range(2 * visitor_traffic.REQUESTS_PER_ADDRESS):
            busy = client.get(route + "?size=5")
            assert busy.status_code == 429
            assert busy.json()["code"] == "SPEED_CHECK_BUSY"
            assert busy.headers["retry-after"] == "1"
        for _ in range(visitor_traffic.AT_THE_SAME_TIME):
            places.release()

        # Waiting for a place does not use up requests; the large upload did.
        assert len(client.get(route + "?size=300000").content) == 300000
        for _ in range(visitor_traffic.REQUESTS_PER_ADDRESS - 2):
            assert client.post(route, content=b"xyz").json() == {"received": 3}
        for limited in (client.get(route + "?size=5"), client.post(route)):
            assert limited.status_code == 429
            assert limited.json()["code"] == "SPEED_CHECK_LIMIT"
            assert int(limited.headers["retry-after"]) > 60
        assert not places.locked()
        assert sign_in(client, ADMIN).status_code == 200
        size = visitor_traffic.MAX_DOWNLOAD + 1
        assert len(client.get(f"{route}?size={size}").content) == size


async def test_a_slow_visitor_loses_the_place_after_a_while(monkeypatch):
    monkeypatch.setattr(visitor_traffic, "LONGEST_SECONDS", 0.01)
    traffic = visitor_traffic.VisitorTraffic()

    async def body():
        yield b"x"

    async def never(*_message) -> Any:
        await asyncio.Event().wait()

    scope = {
        "type": "http",
        "client": ("192.0.2.1", 1),
        "headers": [],
        "method": "POST",
    }
    request = Request(scope, never)
    await asyncio.wait_for(traffic.download(request, 1, body())(scope, never, never), 5)
    with pytest.raises(SettingsProblem) as slow:
        await asyncio.wait_for(traffic.upload(request), 5)
    assert slow.value.code == "SPEED_CHECK_TOO_SLOW"
    for _ in range(visitor_traffic.AT_THE_SAME_TIME):
        assert not traffic.places.locked()
        await traffic.places.acquire()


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

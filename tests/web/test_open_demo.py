"""An open demo gives restricted visits without a password, and nothing else does."""

from __future__ import annotations

import base64
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from tests.core.test_config import settings_values
from tests.web.test_demo_admin_auth import (
    ADMIN,
    ORIGIN,
    VISITOR,
    sign_in,
)
from tests.web.test_demo_admin_auth import auth_client as demo_client
from tgdrive.core.config import Settings
from tgdrive.core.security import (
    SESSION_COOKIE,
    InvalidSession,
    SessionManager,
    credential_session_key,
    demo_visitor_session_key,
)
from tgdrive.speedcheck.api import LOCAL_PATH
from tgdrive.storage.demo_files import DEMO_FILES_ID
from tgdrive.storage.mongo import bootstrap_values
from tgdrive.web.demo_access import VISITS_PER_ADDRESS

VISIT = "/api/demo/session"
# What anyone may ask for without a session. Every other route must refuse.
PUBLIC = {
    ("GET", "/"),
    ("GET", "/embed"),
    ("GET", "/stream"),
    ("GET", "/health/live"),
    ("GET", "/health/ready"),
    ("GET", "/healthz"),
    ("GET", "/api/config"),
    ("GET", "/api/v1/session"),
    ("POST", "/api/checkPassword"),
    ("POST", "/api/logout"),
}


def auth_client(directory, **overrides):
    return demo_client(directory, **({"DEMO_OPEN": True} | overrides))


def visit(client: TestClient, **options):
    return client.post(VISIT, json={}, headers=ORIGIN, **options)


def sessions_of(client: TestClient) -> SessionManager:
    assert isinstance(client.app, FastAPI)
    return client.app.state.sessions


def test_a_visit_needs_no_password_and_has_only_visitor_rights(tmp_path):
    with auth_client(tmp_path) as (client, _, runtime):
        assert client.get("/api/v1/session").json() == {
            "authenticated": False,
            "demo_mode": True,
            "demo_admin": False,
            "demo_read_only": True,
            "demo_open": True,
        }
        started = visit(client)
        assert started.status_code == 200
        assert started.headers["cache-control"] == "no-store"
        cookie = started.headers["set-cookie"]
        assert "HttpOnly" in cookie and "Secure" in cookie
        assert "SameSite=strict" in cookie

        session = client.get("/api/v1/session").json()
        assert session["authenticated"] and session["demo_read_only"]
        assert not session["demo_admin"]
        assert client.get("/api/v1/nodes?parent_id=/").status_code == 200
        folder = client.post(
            "/api/v1/folders",
            json={"path": "/", "name": "Visitor folder"},
            headers=ORIGIN,
        )
        assert folder.is_success
        for method, path, body, code in (
            (
                "POST",
                "/api/v1/folders",
                {"path": "/" + DEMO_FILES_ID, "name": "Change"},
                "DEMO_FILES_READ_ONLY",
            ),
            (
                "PATCH",
                "/api/v1/settings/performance",
                {"timezone": "UTC"},
                "DEMO_MODE_READ_ONLY",
            ),
            ("POST", "/api/v1/backup", {}, "DEMO_MODE_READ_ONLY"),
            ("GET", "/api/v1/replica/file", None, "DEMO_MODE_READ_ONLY"),
        ):
            refused = client.request(method, path, json=body, headers=ORIGIN)
            assert refused.status_code == 403, path
            assert refused.json()["code"] == code
        assert client.get("/api/v1/logs").status_code == 403
        # Visits are proven by their signature and never become database rows.
        assert runtime.mongo.db.sessions.count_documents({}) == 0


def test_only_the_visit_route_creates_a_session(tmp_path):
    with auth_client(tmp_path) as (client, _, _):
        for path in (
            "/",
            "/?path=/share_any&auth=any",
            "/embed",
            "/stream?path=/any",
            "/file?path=/any",
            "/health/live",
            "/health/ready",
            "/healthz",
            "/api/config",
            "/api/v1/session",
            "/api/v1/nodes?parent_id=/",
            "/api/v1/shared/nodes?auth=any",
        ):
            answer = client.get(path)
            assert "set-cookie" not in answer.headers, path
        assert client.get("/api/v1/nodes?parent_id=/").status_code == 401
        assert client.get(VISIT).status_code == 405
        for headers in (
            {"Origin": "https://other.example"},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            refused = client.post(VISIT, json={}, headers=headers)
            assert refused.status_code == 403
            assert "set-cookie" not in refused.headers


def test_visits_are_short_renewed_late_and_limited_per_address(tmp_path, monkeypatch):
    now = float(int(time.time()))
    monkeypatch.setattr("tgdrive.core.security.time.time", lambda: now)
    with auth_client(tmp_path, SESSION_TTL_SECONDS=30 * 86400) as (client, _, _):
        sessions = sessions_of(client)
        assert visit(client).json()["renew_after"] == 3 * 3600
        token = client.cookies[SESSION_COOKIE]
        claims = sessions.verify(token)
        assert int(claims["exp"]) - int(claims["iat"]) == 6 * 3600

        now += 3600
        kept = visit(client)
        assert "set-cookie" not in kept.headers
        assert kept.json()["renew_after"] == 2 * 3600
        now += 2 * 3600 + 1
        assert SESSION_COOKIE in visit(client).headers["set-cookie"]
        assert client.cookies[SESSION_COOKIE] != token
        now += 3 * 3600
        with pytest.raises(InvalidSession, match="expired"):
            sessions.verify(token)

        for _ in range(VISITS_PER_ADDRESS - 2):
            client.cookies.clear()
            assert visit(client).status_code == 200
        client.cookies.clear()
        busy = visit(client)
        assert busy.status_code == 429
        assert busy.json()["code"] == "DEMO_BUSY"
        assert int(busy.headers["retry-after"]) > 0
        assert "set-cookie" not in busy.headers
        # Visitor sessions do not use up sign-in attempts.
        assert sign_in(client, ADMIN).status_code == 200


def test_a_short_configured_session_time_also_limits_visits(tmp_path):
    with auth_client(tmp_path, SESSION_TTL_SECONDS=300) as (client, _, _):
        assert visit(client).json()["renew_after"] == 150
        claims = sessions_of(client).verify(client.cookies[SESSION_COOKIE])
        assert int(claims["exp"]) - int(claims["iat"]) == 300


def test_an_owner_signs_in_over_a_visit_and_signs_out_to_a_new_one(tmp_path):
    with auth_client(tmp_path) as (client, _, runtime):
        assert visit(client).status_code == 200
        visitor = client.cookies[SESSION_COOKIE]
        assert client.post("/api/logout", json={}, headers=ORIGIN).status_code == 200
        assert SESSION_COOKIE not in client.cookies
        assert runtime.mongo.db.sessions.count_documents({}) == 0

        client.cookies.set(SESSION_COOKIE, visitor, domain="testserver.local")
        assert sign_in(client, ADMIN).status_code == 200
        assert client.get("/api/v1/session").json()["demo_admin"] is True
        administrator = client.cookies[SESSION_COOKIE]
        kept = visit(client)
        assert kept.status_code == 200
        assert "set-cookie" not in kept.headers
        assert client.cookies[SESSION_COOKIE] == administrator

        assert client.post("/api/logout", json={}, headers=ORIGIN).status_code == 200
        assert client.get("/api/v1/session").json()["authenticated"] is False
        assert visit(client).status_code == 200
        session = client.get("/api/v1/session").json()
        assert session["authenticated"] and not session["demo_admin"]


def test_closing_the_demo_keeps_the_login_and_ends_open_visits(tmp_path):
    (tmp_path / "open").mkdir()
    (tmp_path / "closed").mkdir()
    with auth_client(tmp_path / "open") as (client, _, _):
        assert visit(client).status_code == 200
        token = client.cookies[SESSION_COOKIE]
    with auth_client(tmp_path / "closed", DEMO_OPEN=False) as (client, _, _):
        assert client.get("/api/config").json()["demo_open"] is False
        assert visit(client).status_code == 404
        client.cookies.set(SESSION_COOKIE, token, domain="testserver.local")
        assert client.get("/api/v1/nodes?parent_id=/").status_code == 401
        client.cookies.clear()
        assert sign_in(client, VISITOR).status_code == 200
        assert client.get("/api/v1/session").json()["demo_read_only"] is True


@pytest.mark.parametrize("opened", [False, True])
def test_no_route_answers_without_a_session_outside_demo_mode(tmp_path, opened):
    """DEMO_OPEN alone must not open a private drive."""
    (tmp_path / "demo").mkdir()
    (tmp_path / "private").mkdir()
    with auth_client(tmp_path / "demo") as (client, _, _):
        assert visit(client).status_code == 200
        token = client.cookies[SESSION_COOKIE]
    with auth_client(tmp_path / "private", DEMO_MODE=False, DEMO_OPEN=opened) as (
        client,
        settings,
        _,
    ):
        assert settings.open_demo is False
        assert client.get("/api/config").json()["demo_open"] is False
        assert visit(client).status_code == 404
        with pytest.raises(ValueError, match="not enabled"):
            sessions_of(client).create_visitor()
        assert isinstance(client.app, FastAPI)
        checked = 0
        for cookie in (None, token):
            client.cookies.clear()
            if cookie is not None:
                client.cookies.set(SESSION_COOKIE, cookie, domain="testserver.local")
            for route in client.app.routes:
                if not isinstance(route, APIRoute):
                    continue
                path = route.path.format(
                    **dict.fromkeys(route.param_convertors, "0" * 32)
                )
                for method in (route.methods or set()) - {"HEAD", "OPTIONS"}:
                    if (method, route.path) in PUBLIC or "/shared/" in route.path:
                        continue
                    # The legacy listing also serves share links.
                    body = {"path": "/"} if path == "/api/getDirectory" else None
                    answer = client.request(method, path, json=body, headers=ORIGIN)
                    checked += 1
                    assert "set-cookie" not in answer.headers
                    if route.path == LOCAL_PATH:
                        # For a command on the server, which proves itself with a
                        # private file instead of a session.
                        assert answer.status_code == 403, (method, route.path)
                        continue
                    # A file also opens with a share link, so without one the
                    # request is incomplete, unknown or refused.
                    allowed = {401, 403, 404, 422}
                    assert answer.status_code in allowed, (method, route.path)
                    if method != "GET":
                        assert answer.status_code in {401, 404}, (method, route.path)
        assert checked > 150


def test_a_visitor_signature_proves_no_other_capability():
    owner_key = credential_session_key(b"s" * 32, VISITOR)
    visitor_key = demo_visitor_session_key(b"s" * 32, VISITOR)
    open_demo = SessionManager(owner_key, 86400, demo_visitor_key=visitor_key)
    token = open_demo.create_visitor(now=1000)
    assert open_demo.verify(token, now=1001)["demo_visitor"] is True
    with pytest.raises(InvalidSession):
        SessionManager(owner_key, 86400).verify(token, now=1001)

    encoded, _ = token.split(".")
    payload = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    for change in (
        {"demo_visitor": False},
        {"demo_admin": True},
        {"demo_visitor": False, "demo_admin": True},
    ):
        forged = SessionManager._sign(payload | change, visitor_key)
        with pytest.raises(InvalidSession, match="signature"):
            open_demo.verify(forged, now=1001)


def test_the_open_demo_setting_belongs_to_the_deployment():
    values = settings_values(DEMO_MODE=True)
    # An update must not open a demo that asked its visitors for a password.
    assert Settings(_env_file=None, **values).open_demo is False
    opened = Settings(_env_file=None, **values, DEMO_OPEN=True)
    assert opened.open_demo is True
    assert "DEMO_OPEN" not in bootstrap_values(opened)

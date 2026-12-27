"""Shorter routing must pick the same endpoint as trying each route in order."""

from __future__ import annotations

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from starlette.routing import Match, Mount, NoMatchFound

from tests.support.app_fixtures import FakeRuntime, make_settings
from tests.support.mongo_fixtures import new_store
from tgdrive.web import app as app_module
from tgdrive.web.routing import FixedPaths, add_router, shorten_routing


def endpoint(routes, method, path):
    """The endpoint that Starlette would call, and whether only the method differs."""
    scope = {"type": "http", "method": method, "path": path, "headers": []}
    partial = None
    for route in routes:
        match, child = route.matches(dict(scope))
        if match is Match.FULL:
            return child["endpoint"], False
        if match is Match.PARTIAL and partial is None:
            partial = child["endpoint"], True
    return partial


@pytest.fixture
def routes(tmp_path, monkeypatch):
    """The application's routes in the order in which they were added."""
    added = []

    def remember(app):
        added.extend(app.router.routes)
        shorten_routing(app)

    monkeypatch.setattr(app_module, "shorten_routing", remember)
    store = new_store(tmp_path / "drive.json")
    app = app_module.create_app(make_settings(tmp_path), runtime=FakeRuntime(store))
    return added, app.router.routes


def test_every_request_reaches_the_same_endpoint_as_before(routes):
    added, shortened = routes
    paths = {route.path.replace("{", "").replace("}", "") for route in added}
    paths |= {path + suffix for path in paths for suffix in ("/", "/extra", "\n")}
    paths |= {"/static/brand/favicon.svg", "/file/", "/API/v1/nodes", "//file", "*"}
    for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
        for path in paths:
            assert endpoint(shortened, method, path) == endpoint(added, method, path)


def test_fixed_paths_are_found_without_trying_other_routes(routes):
    _added, shortened = routes
    direct = shortened[0]
    assert isinstance(direct, FixedPaths)
    for method, path in [
        ("GET", "/file"),
        ("HEAD", "/file"),
        ("GET", "/api/v1/nodes"),
        ("GET", "/api/v1/jobs"),
        ("POST", "/api/v1/nodes/bulk"),
        ("GET", "/"),
    ]:
        assert endpoint([direct], method, path) == endpoint(shortened, method, path)
    # Only fixed paths: the rest, and other methods, need the complete list.
    assert endpoint([direct], "PATCH", "/api/v1/uploads/abc") is None
    assert endpoint([direct], "DELETE", "/api/v1/nodes") is None
    with pytest.raises(NoMatchFound):
        direct.url_path_for("nodes")


def test_an_earlier_route_with_a_parameter_keeps_its_requests():
    app = FastAPI()

    @app.get("/items/{name}")
    async def by_name(name: str):
        return {"name": name}

    @app.get("/items/special")
    async def special():
        raise AssertionError("The route above answers this path")

    router = APIRouter()

    @router.post("/items/special")
    async def change():
        return {"changed": True}

    add_router(app, router)
    shorten_routing(app)
    with TestClient(app) as client:
        assert client.get("/items/special").json() == {"name": "special"}
        assert client.post("/items/special").json() == {"changed": True}
        refused = client.put("/items/special")
        assert refused.status_code == 405 and "GET" in refused.headers["allow"]
        assert client.get("/missing").status_code == 404


def test_routing_follows_a_proxy_root_path(tmp_path):
    store = new_store(tmp_path / "drive.json")
    app = app_module.create_app(make_settings(tmp_path), runtime=FakeRuntime(store))
    with TestClient(app, root_path="/drive") as client:
        assert client.get("/drive/health/live").json() == {"status": "ok"}
        assert client.get("/drive/api/v1/nodes").status_code == 401


def test_static_folders_are_tried_first(routes):
    added, shortened = routes
    mounts = [route for route in added if isinstance(route, Mount)]
    assert mounts and shortened[1 : 1 + len(mounts)] == mounts

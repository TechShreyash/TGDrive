"""Find the route of a request without trying every route in turn."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Never

from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from starlette.routing import BaseRoute, Match, Mount, NoMatchFound
from starlette.types import Receive, Scope, Send


def add_router(app: FastAPI, router: APIRouter) -> None:
    """Add the routes of a router that has no prefix or dependencies of its own.

    ``include_router`` keeps the router as one route, which looks for the matching
    route twice: once to answer whether there is one, and once to call it.
    """
    app.router.routes.extend(router.routes)


def _first_match(routes: Sequence[BaseRoute], method: str, path: str) -> object:
    scope = {"type": "http", "method": method, "path": path, "headers": []}
    return next(
        (route for route in routes if route.matches(scope)[0] is Match.FULL), None
    )


class FixedPaths(BaseRoute):
    """Look up routes without path parameters by method and path.

    Starlette compares the path with one regular expression per route. TGDrive has
    about 100 routes, so that took a fifth of the time of a page request. Requests
    that are not listed here still go through all routes in their order.
    """

    def __init__(self, routes: Sequence[BaseRoute]) -> None:
        self._routes = {
            (method, route.path): route
            for route in routes
            if isinstance(route, APIRoute) and not route.param_convertors
            for method in route.methods or ()
            # An earlier route may answer the same path; the first one wins.
            if _first_match(routes, method, route.path) is route
        }

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] != "http" or scope.get("root_path"):
            return Match.NONE, {}
        route = self._routes.get((scope["method"], scope["path"]))
        return (Match.NONE, {}) if route is None else route.matches(scope)

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        # The route put itself in the scope when it matched.
        await scope["route"].handle(scope, receive, send)

    def url_path_for(self, name: str, /, **path_params: Any) -> Never:
        raise NoMatchFound(name, path_params)


def shorten_routing(app: FastAPI) -> None:
    """Call this once, after the last route was added."""
    routes = app.router.routes
    # No other route starts with the name of a mounted folder of static files.
    routes.sort(key=lambda route: not isinstance(route, Mount))
    routes.insert(0, FixedPaths(routes))

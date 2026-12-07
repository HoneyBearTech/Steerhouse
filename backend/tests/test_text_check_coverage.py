"""Every route is covered by the handling of text the database can't store (a NUL, half of a
two-part character): every route of the public API runs the shared check first
(app.request_text.check_request_text), and every JSON request form of the workers' API replaces
such text (app.internal_api.WorkerReport). A new route or form without it fails here. The only
exceptions are named: FastAPI's own pages (no input), the live run output's websocket (it gets
the check, which lets it through) and the workers' two raw uploads (files, not JSON)."""

import typing

from fastapi.params import Form
from fastapi.routing import APIRoute, APIWebSocketRoute
from pydantic import BaseModel

from app.internal_api import WorkerReport, internal_app
from app.internal_api import router as internal_router
from app.main import app as public_app
from app.request_text import check_request_text
from tests.routes import _walk, iter_api_routes

# --- every route is covered ---------------------------------------------------------------

# The public app's routes that aren't API routes (FastAPI's own pages), and so take no input
# the check would look at. The websocket gets the check too, which lets it through.
NOT_API_ROUTES = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
WEBSOCKETS = {"/api/runs/{run_id}/ws"}
# The workers' API routes that read a raw body themselves (application/octet-stream), not a
# JSON request form: a run's artifacts and a refresh's output, stored as files.
RAW_BODY_ROUTES = {
    "POST /internal/runs/{run_id}/artifacts",
    "POST /internal/refreshes/{refresh_id}/output",
}


def _public_routes() -> tuple[list, list, list]:
    """The public app's API routes (as served), websocket routes and any other routes."""
    api, websockets, other = iter_api_routes(public_app), [], []
    for item, in_group in _walk(public_app):
        if type(item).__name__ == "_IncludedRouter":
            continue
        route = item.original_route if in_group else item
        if isinstance(route, APIWebSocketRoute):
            # As served: with the app's and the include's dependencies.
            websockets.append(item.starlette_route if in_group else item)
        elif not isinstance(route, APIRoute):
            other.append(item)
    return api, websockets, other


def test_every_public_route_checks_text_first() -> None:
    """The check is the first dependency of every route, before sign-in and the database: a
    new route can't miss it (it comes from the app, app.main)."""
    api, websockets, other = _public_routes()
    assert len(api) > 100
    for route in [*api, *websockets]:
        first = route.dependant.dependencies[0].call
        assert first is check_request_text, f"{route.path}: the text check doesn't come first"
    assert {route.path for route in websockets} == WEBSOCKETS
    assert {route.path for route in other} <= NOT_API_ROUTES


def test_the_check_sees_every_public_routes_body() -> None:
    """The check reads a body only where the matched route (scope["route"]) has a body field,
    which is where FastAPI has already read it: that must be every route that takes one as
    served (no body from a router's own dependencies), and none takes a form, which the check
    doesn't read (it refuses one)."""
    with_body = 0
    for route in iter_api_routes(public_app):
        matched = getattr(route, "original_route", route)  # what scope["route"] holds
        takes_body = bool(route.dependant.body_params)
        assert (matched.body_field is not None) == takes_body, route.path
        with_body += takes_body
        for param in route.dependant.body_params:
            assert not isinstance(param.field_info, Form), f"{route.path} takes a form"
    assert with_body > 50


def _internal_routes() -> list:
    routes = [r for r in internal_router.routes if hasattr(r, "dependant")]
    served = sum(len(operations) for operations in internal_app.openapi()["paths"].values())
    assert sum(len(r.methods) for r in routes) == served, "missed workers' API routes"
    return routes


def _models_in(annotation, found: set) -> None:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if annotation not in found:
            found.add(annotation)
            for field in annotation.model_fields.values():
                _models_in(field.annotation, found)
        return
    for arg in typing.get_args(annotation):
        _models_in(arg, found)


def test_every_worker_request_form_replaces_what_cant_be_stored() -> None:
    """Every JSON body of the workers' API is a WorkerReport (and so is every form nested in
    one); a route reading its body itself is one of the named raw uploads."""
    forms: set = set()
    raw = set()
    for route in _internal_routes():
        dependants = [route.dependant]
        while dependants:
            dependant = dependants.pop()
            dependants += dependant.dependencies
            if dependant.request_param_name:
                raw |= {f"{method} {route.path}" for method in route.methods}
            for param in dependant.body_params:
                annotation = param.field_info.annotation
                assert isinstance(annotation, type) and issubclass(annotation, WorkerReport), (
                    f"{route.path}: {param.name} isn't a WorkerReport"
                )
                _models_in(annotation, forms)
    assert raw == RAW_BODY_ROUTES
    assert len(forms) > 20
    plain = sorted(f.__name__ for f in forms if not issubclass(f, WorkerReport))
    assert not plain, f"request forms that don't replace: {plain}"

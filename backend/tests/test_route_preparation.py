"""The test session builds every route group of both APIs before any test runs
(tests/conftest.py, prepare_routes()). These checks lean on how FastAPI builds route groups
inside; if an upgrade changes that, they fail and say so instead of passing while the
warm-up does nothing."""

import pytest
from fastapi import APIRouter, FastAPI
from pydantic import BaseModel

from app.internal_api import internal_app
from app.main import app
from tests.routes import prepare_routes, route_groups

pytestmark = pytest.mark.no_worker

CHANGED = (
    "FastAPI changed how it builds route groups (_IncludedRouter) lazily; "
    "update prepare_routes() in tests/routes.py and this test"
)


def _prepared(group) -> bool:
    """A group's routes are built for its router's current routes (_IncludedRouter's
    effective_candidates() caches them under the router's routes version)."""
    for name in ("_effective_candidates_version", "original_router"):
        assert hasattr(group, name), f"{CHANGED}: no {name} on {type(group).__name__}"
    return group._effective_candidates_version == group.original_router._get_routes_version()


class _Body(BaseModel):
    name: str


def test_a_route_group_is_built_on_first_use_and_prepare_routes_builds_it() -> None:
    router = APIRouter()

    @router.post("/things")
    def create(body: _Body) -> _Body:
        return body

    fresh = FastAPI()
    fresh.include_router(router, prefix="/api")
    groups = [route for route in fresh.routes if type(route).__name__ == "_IncludedRouter"]
    assert len(groups) == 1, f"{CHANGED}: include_router no longer adds an _IncludedRouter"
    assert not _prepared(groups[0]), (
        "FastAPI now builds route groups up front; the warm-up in tests/conftest.py "
        "(prepare_routes) may no longer be needed"
    )
    prepare_routes(fresh)
    assert _prepared(groups[0]), CHANGED


def _unprepared(routes) -> list[str]:
    """The route groups among routes, nested ones too, that aren't built yet, found without
    building any (effective_candidates() would)."""
    found: list[str] = []
    for route in routes:
        if type(route).__name__ != "_IncludedRouter":
            continue
        if not _prepared(route):
            found.append(route.include_context.prefix + route.original_router.prefix or "/")
        else:
            found += _unprepared(route._effective_candidates)
    return found


@pytest.mark.parametrize(
    ("api", "at_least"),
    # the public API has 26 include_router calls; the internal API one
    [(app, 26), (internal_app, 1)],
    ids=["public", "internal"],
)
def test_every_route_group_is_prepared_once_the_session_has_started(api, at_least) -> None:
    top_level = [route for route in api.routes if type(route).__name__ == "_IncludedRouter"]
    assert len(top_level) >= at_least, f"{CHANGED}: found {len(top_level)} route groups"
    assert _unprepared(api.routes) == []
    assert len(route_groups(api)) >= len(top_level)

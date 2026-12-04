"""The test session builds every route group of both APIs before any test runs
(tests/conftest.py, prepare_routes()). These checks lean on how FastAPI builds route groups
inside; if an upgrade changes that, they fail and say so instead of passing while the
warm-up does nothing."""

import pytest
from fastapi import APIRouter, FastAPI
from pydantic import BaseModel

from app.internal_api import internal_app
from app.main import app
from tests.routes import AFTER_WARM_UP, CHANGED, prepare_routes, route_group_prepared

pytestmark = pytest.mark.no_worker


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
    assert not route_group_prepared(groups[0]), (
        "FastAPI now builds route groups up front; the warm-up in tests/conftest.py "
        "(prepare_routes) may no longer be needed"
    )
    prepare_routes(fresh)
    assert route_group_prepared(groups[0]), CHANGED


@pytest.mark.parametrize(
    ("name", "api", "at_least"),
    # the public API has 26 include_router calls; the internal API one
    [("public", app, 26), ("internal", internal_app, 1)],
    ids=["public", "internal"],
)
def test_every_route_group_is_prepared_once_the_session_has_started(name, api, at_least) -> None:
    top_level = [route for route in api.routes if type(route).__name__ == "_IncludedRouter"]
    assert len(top_level) >= at_least, f"{CHANGED}: found {len(top_level)} route groups"
    # Recorded right after the warm-up, before any test: whatever ran earlier in this session
    # (a test that walks the routes, a worker test) can't build the groups for it.
    assert name in AFTER_WARM_UP, "tests/conftest.py recorded nothing after its warm-up"
    unprepared = AFTER_WARM_UP[name]
    assert isinstance(unprepared, list), unprepared
    assert unprepared == [], f"not prepared before the first test: {unprepared}"

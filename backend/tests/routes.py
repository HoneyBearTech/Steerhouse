"""The app's real API routes, for tests that inspect guards and scopes.

FastAPI (0.141) wraps every included router in a lazy `_IncludedRouter`, so `app.routes`
contains no `APIRoute` at all: a test that loops over it and skips non-APIRoutes passes
while checking nothing. This flattens the wrappers into objects exposing the same
`.path`, `.methods` and `.dependant` a route has, as actually served (prefix and
include-level dependencies applied), and cross-checks the count against the public
OpenAPI schema so it can never silently return too few again.
"""

from collections.abc import Iterator

from fastapi import FastAPI
from fastapi.routing import APIRoute


def _is_route_group(route) -> bool:
    return type(route).__name__ == "_IncludedRouter"


def _walk(app: FastAPI) -> Iterator[tuple[object, bool]]:
    """Every route group and route of the app in serving order, with whether it sits in a
    group. Walking a group builds its routes (effective_candidates())."""

    def visit(group) -> Iterator[tuple[object, bool]]:
        yield group, False
        for item in group.effective_candidates():
            if _is_route_group(item):
                yield from visit(item)
            else:
                yield item, True

    for route in app.routes:
        if _is_route_group(route):
            yield from visit(route)
        else:
            yield route, False


def route_groups(app: FastAPI) -> list:
    """Every route group (one `_IncludedRouter` per include_router, nested ones too)."""
    return [item for item, _ in _walk(app) if _is_route_group(item)]


def prepare_routes(app: FastAPI) -> None:
    """Builds every route group's routes now, on this thread. FastAPI otherwise builds a group
    on the first request that reaches it, and while building it briefly changes Python's
    process-wide warning filters, which isn't safe with two threads at once: one can see a
    warning FastAPI hides, and the test settings turn warnings into errors."""
    route_groups(app)


CHANGED = (
    "FastAPI changed how it builds route groups (_IncludedRouter) lazily; "
    "update prepare_routes() in tests/routes.py and tests/test_route_preparation.py"
)


def route_group_prepared(group) -> bool:
    """A group's routes are built for its router's current routes (_IncludedRouter's
    effective_candidates() caches them under the router's routes version)."""
    for name in ("_effective_candidates_version", "original_router"):
        assert hasattr(group, name), f"{CHANGED}: no {name} on {type(group).__name__}"
    return group._effective_candidates_version == group.original_router._get_routes_version()


def unprepared_route_groups(routes) -> list[str]:
    """The route groups among routes, nested ones too, that aren't built yet, found without
    building any (effective_candidates() would)."""
    found: list[str] = []
    for route in routes:
        if not _is_route_group(route):
            continue
        if not route_group_prepared(route):
            found.append(route.include_context.prefix + route.original_router.prefix or "/")
        else:
            found += unprepared_route_groups(route._effective_candidates)
    return found


# Per API, what tests/conftest.py found right after its warm-up (prepare_routes), before any
# test ran: the route groups still unprepared, or why it couldn't tell.
# tests/test_route_preparation.py checks it.
AFTER_WARM_UP: dict[str, list[str] | str] = {}


def record_after_warm_up(name: str, app: FastAPI) -> None:
    try:
        AFTER_WARM_UP[name] = unprepared_route_groups(app.routes)
    except AssertionError as exc:  # FastAPI changed inside; the test reports it
        AFTER_WARM_UP[name] = str(exc)


def iter_api_routes(app: FastAPI) -> list:
    found: list = []
    for item, in_group in _walk(app):
        if _is_route_group(item):
            continue
        route = item.original_route if in_group else item
        if isinstance(route, APIRoute):
            found.append(item)

    served = {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    }
    flattened = {(method, route.path) for route in found for method in route.methods}
    missing = served - flattened
    assert not missing, f"route enumeration is missing served operations: {sorted(missing)}"
    assert len(flattened) > 30, "route enumeration returned suspiciously few routes"
    return found

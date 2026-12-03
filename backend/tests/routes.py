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

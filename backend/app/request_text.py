"""The public API refuses text the database can't store (app.storable_text) anywhere in a
request: the path, the query string and a JSON body, keys included, at any depth. A 422 in the
shape of any other refused request (app.main), naming where, never what: a key that holds such
a character is shown as "<key>", and no value is sent back.

`check_request_text` is a dependency of every route of the public app (app.main), so it runs
before the route's own dependencies (sign-in included) and before anything is read from or
written to the database. It is built to change nothing else:

- a websocket (the live run output) is let through: it has no body, its path and query values are
  numbers, and FastAPI doesn't give a websocket's dependencies a Request;
- a body is looked at only on a route that takes one (FastAPI then has already read it, before
  any dependency runs), and only when FastAPI parsed it as JSON. So it never reads a body the
  route wouldn't, and never parses one twice (Starlette caches both the bytes and the JSON on
  the request). An empty body, or one that isn't JSON, is left to FastAPI as before;
- a form body is refused outright: no route takes one, and one that did would need its own
  look (tests/test_text_check_coverage.py checks there is none).
"""

import email.message

from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.params import Form
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.requests import HTTPConnection, Request

from app.storable_text import BAD_KEY, find_unstorable, replace_unstorable, unstorable

# Kept short: a body full of NULs gets the first few places, not one per value.
MAX_ERRORS = 20


def _is_json(request: Request) -> bool:
    """Whether FastAPI parses this request's body as JSON (fastapi.routing, strict content
    type: no Content-Type is not JSON)."""
    content_type = request.headers.get("content-type")
    if not content_type:
        return False
    message = email.message.Message()
    message["content-type"] = content_type
    if message.get_content_maintype() != "application":
        return False
    subtype = message.get_content_subtype()
    return subtype == "json" or subtype.endswith("+json")


def _query_and_path(connection: HTTPConnection) -> list[tuple[tuple[str | int, ...], str]]:
    found: list[tuple[tuple[str | int, ...], str]] = []
    for name, value in connection.path_params.items():
        if isinstance(value, str) and (problem := unstorable(value)):
            found.append((("path", name), problem))
    if not found and (problem := unstorable(connection.scope.get("path", ""))):
        found.append((("path",), problem))
    for key, value in connection.query_params.multi_items():
        name = key
        if problem := unstorable(key):
            found.append((("query", BAD_KEY), problem))
            name = BAD_KEY
        if problem := unstorable(value):
            found.append((("query", name), problem))
    return found


async def _body(request: Request) -> list[tuple[tuple[str | int, ...], str]]:
    route = request.scope.get("route")
    body_field = route.body_field if isinstance(route, APIRoute) else None
    if body_field is None:
        return []  # FastAPI didn't read the body: neither do we
    if isinstance(body_field.field_info, Form):
        return [(("body",), "This form can't be checked")]
    # Both cached: FastAPI read the bytes and, when JSON, parsed them before any dependency.
    if not await request.body() or not _is_json(request):
        return []
    return find_unstorable(await request.json(), ("body",), MAX_ERRORS)


async def check_request_text(connection: HTTPConnection) -> None:
    """Refuses a request whose path, query string or JSON body holds a NUL character or half
    of a two-part character (a 422 naming where)."""
    if not isinstance(connection, Request):  # a websocket
        return
    found = _query_and_path(connection)
    if len(found) < MAX_ERRORS:
        found += await _body(connection)
    if found:
        raise RequestValidationError(
            [
                {"type": "unstorable_text", "loc": loc, "msg": message}
                for loc, message in found[:MAX_ERRORS]
            ]
        )


def _where(part: object) -> object:
    return BAD_KEY if isinstance(part, str) and unstorable(part) else part


async def invalid_request(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """The 422 of both APIs (app.main, app.internal_api). FastAPI's own echoes what was sent
    ("input", sometimes "ctx"): a private key or vault password in a refused request would come
    back, into proxy and client logs. Where and why only. A place named by a key that holds
    text the database can't store is shown as "<key>", and a message can't carry such text
    either (it couldn't even be sent as UTF-8)."""
    errors = [
        {
            **{k: v for k, v in e.items() if k not in ("input", "ctx", "loc", "msg")},
            "loc": [_where(part) for part in e.get("loc", ())],
            "msg": replace_unstorable(str(e.get("msg", ""))),
        }
        for e in exc.errors()
    ]
    return JSONResponse({"detail": jsonable_encoder(errors)}, status_code=422)

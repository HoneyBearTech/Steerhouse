"""Text the database can't store: a NUL character ("\\x00"), which Postgres refuses in a text
column and breaks reads of a JSON one, and half of a two-part character (a lone surrogate,
U+D800-U+DFFF on its own in a Python str), which JSON can carry as "\\ud800" but UTF-8 can't
hold. The public API refuses either (app.request_text); the workers' API and the worker replace
them with "?" (run output is never refused); inventory sources drop variables holding them.

Plain Python only: the worker imports this module too (app.worker.client). Every walk here uses
an explicit stack, so a deeply nested value can't exhaust Python's recursion limit, and takes
time linear in the size of the value."""

import re
from typing import Any

_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")
_SURROGATE_RUN = re.compile("[\ud800-\udfff]+")

NUL_MESSAGE = "Text can't contain a NUL character"
HALF_CHARACTER_MESSAGE = "Text can't contain half of a two-part character"
# Shown in an error's location instead of a key that holds either character, so the character
# itself is never sent back.
BAD_KEY = "<key>"


def unstorable(text: str) -> str | None:
    """Why text can't be stored (a plain message), or None if it can."""
    found = _UNSTORABLE.search(text)
    if found is None:
        return None
    return NUL_MESSAGE if found.group() == "\x00" else HALF_CHARACTER_MESSAGE


def holds_unstorable(value: Any) -> bool:
    """Whether a JSON-like value (str, list, dict, anything else) holds either character in a
    text value or a key, at any depth."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if _UNSTORABLE.search(item):
                return True
        elif isinstance(item, dict):
            for key, child in item.items():
                if isinstance(key, str) and _UNSTORABLE.search(key):
                    return True
                stack.append(child)
        elif isinstance(item, list | tuple):
            stack.extend(item)
    return False


def find_unstorable(
    value: Any, where: tuple[str | int, ...], limit: int = 20
) -> list[tuple[tuple[str | int, ...], str]]:
    """Where in a JSON-like value text can't be stored, as (location, message) pairs in the
    value's own order, at most `limit` of them. A location is `where` followed by the keys and
    indexes leading to the text; a key that holds either character is shown as BAD_KEY."""
    found: list[tuple[tuple[str | int, ...], str]] = []
    stack: list[tuple[Any, tuple[str | int, ...]]] = [(value, where)]
    while stack and len(found) < limit:
        item, loc = stack.pop()
        if isinstance(item, str):
            if problem := unstorable(item):
                found.append((loc, problem))
        elif isinstance(item, dict):
            children: list[tuple[Any, tuple[str | int, ...]]] = []
            for key, child in item.items():
                if isinstance(key, str) and (problem := unstorable(key)):
                    children.append((_KeyProblem(problem), (*loc, BAD_KEY)))
                    children.append((child, (*loc, BAD_KEY)))
                else:
                    children.append((child, (*loc, key)))
            stack.extend(reversed(children))
        elif isinstance(item, list | tuple):
            stack.extend(reversed([(child, (*loc, i)) for i, child in enumerate(item)]))
        elif isinstance(item, _KeyProblem):
            found.append((loc, item.message))
    return found


class _KeyProblem:
    """A key's own problem, queued in find_unstorable so it's reported before its value's."""

    __slots__ = ("message",)

    def __init__(self, message: str) -> None:
        self.message = message


def _replaced(text: str) -> str:
    if not _UNSTORABLE.search(text):
        return text
    return _SURROGATE_RUN.sub("?", text.replace("\x00", "?"))


def replace_unstorable(value: Any) -> Any:
    """A copy of a JSON-like value with each NUL and each run of lone surrogates in its text
    turned into one "?" (as Ansible prints such bytes), in keys too. A key that comes to another
    key's name gets a "#n" suffix (as when hiding secrets), so no value is overwritten. Lists
    and dicts are copied; everything else (tuples included) is returned as it is."""
    root: list[Any] = [None]
    stack: list[tuple[Any, Any, Any]] = [(value, root, 0)]
    while stack:
        item, parent, slot = stack.pop()
        if isinstance(item, str):
            parent[slot] = _replaced(item)
        elif isinstance(item, list):
            out_list: list[Any] = [None] * len(item)
            parent[slot] = out_list
            stack.extend((child, out_list, i) for i, child in enumerate(item))
        elif isinstance(item, dict):
            out: dict[Any, Any] = {}
            parent[slot] = out
            for key, child in item.items():
                new_key = _replaced(key) if isinstance(key, str) else key
                if new_key != key:
                    base, n = new_key, 2
                    while new_key in out or new_key in item:
                        new_key, n = f"{base}#{n}", n + 1
                out[new_key] = None  # keeps the key's place; filled in from the stack
                stack.append((child, out, new_key))
        else:
            parent[slot] = item
    return root[0]

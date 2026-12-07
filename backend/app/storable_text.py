"""Text the database can't store: a NUL character ("\\x00"), which Postgres refuses in a text
column and breaks reads of a JSON one, and half of a two-part character (a lone surrogate,
U+D800-U+DFFF on its own in a Python str), which JSON can carry as "\\ud800" but UTF-8 can't
hold. The public API refuses either (app.request_text); the workers' API and the worker replace
them with "?" (run output is never refused); inventory sources drop variables holding them.

Plain Python only: the worker imports this module too (app.worker.client). Every walk here uses
an explicit stack, so a deeply nested value can't exhaust Python's recursion limit, and takes
time and memory linear in the number of values and keys, whatever the value's shape: these walks
run on request bodies before sign-in, and rely on no limit on their depth (Python's JSON reader
has none of its own on some builds)."""

import re
from collections.abc import Iterator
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


_DONE = object()


def _entries(item: dict | list | tuple) -> Iterator[tuple[Any, Any]]:
    """A container's (key or index, value) pairs, taken one at a time."""
    return iter(item.items()) if isinstance(item, dict) else enumerate(item)


def find_unstorable(
    value: Any, where: tuple[str | int, ...], limit: int = 20
) -> list[tuple[tuple[str | int, ...], str]]:
    """Where in a JSON-like value text can't be stored, as (location, message) pairs in the
    value's own order, at most `limit` of them. A location is `where` followed by the keys and
    indexes leading to the text; a key that holds either character is shown as BAD_KEY, its own
    problem listed before any under it.

    One path is kept and changed as the walk goes down and back up, and each container's
    entries are taken one at a time (a built-in iterator per open container), so time and
    memory stay linear in the number of values however deep or wide the value is; a path is
    copied only for a problem found."""
    found: list[tuple[tuple[str | int, ...], str]] = []
    if limit <= 0:
        return found
    if isinstance(value, str):
        if problem := unstorable(value):
            found.append((where, problem))
        return found
    if not isinstance(value, dict | list | tuple):
        return found
    path = list(where)
    stack = [(_entries(value), isinstance(value, dict))]
    while stack and len(found) < limit:
        entries, is_dict = stack[-1]
        entry = next(entries, _DONE)
        if entry is _DONE:
            stack.pop()
            if stack:  # back up out of a container: its place leaves the path
                path.pop()
            continue
        place, child = entry
        if is_dict and isinstance(place, str) and (problem := unstorable(place)):
            path.append(BAD_KEY)
            found.append((tuple(path), problem))
        else:
            path.append(place)
        if isinstance(child, dict | list | tuple):
            # Its place stays on the path until its entries are done.
            stack.append((_entries(child), isinstance(child, dict)))
            continue
        if isinstance(child, str) and (problem := unstorable(child)):
            found.append((tuple(path), problem))
        path.pop()
    return found[:limit]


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
            # Per replaced key: the suffix to try next. A name tried and found taken stays
            # taken (out only grows, item doesn't change), so each name is tried once at most
            # and many keys coming to one name take linear time. That holds for text keys, the
            # only kind JSON has; other keys are never replaced, so never numbered.
            next_suffix: dict[str, int] = {}
            for key, child in item.items():
                new_key = _replaced(key) if isinstance(key, str) else key
                if new_key != key:
                    base, n = new_key, next_suffix.get(new_key, 1)
                    if n > 1:
                        new_key = f"{base}#{n}"
                    while new_key in out or new_key in item:
                        n += 1
                        new_key = f"{base}#{n}"
                    next_suffix[base] = n + 1
                out[new_key] = None  # keeps the key's place; filled in from the stack
                stack.append((child, out, new_key))
        else:
            parent[slot] = item
    return root[0]

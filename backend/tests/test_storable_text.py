"""app.storable_text: what the database can't store (a NUL, half of a two-part character),
found and replaced in nested values without recursion and in linear time."""

import itertools
import re
import time
import tracemalloc

import pytest

from app.storable_text import (
    BAD_KEY,
    HALF_CHARACTER_MESSAGE,
    NUL_MESSAGE,
    find_unstorable,
    holds_unstorable,
    replace_unstorable,
    unstorable,
)


def test_what_cant_be_stored() -> None:
    assert unstorable("a\x00b") == NUL_MESSAGE
    assert unstorable("a\ud800b") == HALF_CHARACTER_MESSAGE
    assert unstorable("a\udfffb") == HALF_CHARACTER_MESSAGE
    assert unstorable("\ud800\x00") == HALF_CHARACTER_MESSAGE  # the first one found
    for fine in ("", "plain", "ünïcode 😀", "\ufffd", "\u200b", "\x01\x7f", "\U0010ffff"):
        assert unstorable(fine) is None


def test_places_are_found_in_order_with_bad_keys_hidden() -> None:
    value = {
        "a": ["ok", "x\x00", {"b\ud800": "\x00", "c": 1}],
        "d": ("t\x00",),
        5: None,
        "e": 1.5,
    }
    assert find_unstorable(value, ("body",)) == [
        (("body", "a", 1), NUL_MESSAGE),
        (("body", "a", 2, BAD_KEY), HALF_CHARACTER_MESSAGE),
        (("body", "a", 2, BAD_KEY), NUL_MESSAGE),
        (("body", "d", 0), NUL_MESSAGE),
    ]
    assert find_unstorable(value, (), limit=2) == [
        (("a", 1), NUL_MESSAGE),
        (("a", 2, BAD_KEY), HALF_CHARACTER_MESSAGE),
    ]
    assert find_unstorable({"fine": ["text", 1, None]}, ()) == []
    # No places wanted, none given: a bad text on its own too.
    assert find_unstorable("a\x00", ("body",), limit=0) == []
    assert find_unstorable(["a\x00"], ("body",), limit=0) == []
    assert find_unstorable("a\x00", ("body",), limit=1) == [(("body",), NUL_MESSAGE)]
    assert holds_unstorable(value)
    assert holds_unstorable({"k\x00": 1})
    assert holds_unstorable(("\ud800",))
    assert not holds_unstorable({"k": ["v", 1, None, {"x": True}]})


def test_replacing_keeps_everything_else_and_names_colliding_keys_apart() -> None:
    value = {"?": 1, "\x00": 2, "\udfff\ud800": 3, "a\x00\x00": ["\udcff\udcfe", ("\x00",)]}
    assert replace_unstorable(value) == {
        "?": 1,
        "?#2": 2,
        # two halves that make no pair: one run
        "?#3": 3,
        "a??": ["?", ("\x00",)],  # tuples are left as they are (JSON gives none)
    }
    plain = {"k": ["v", 1, None, 1.5, {"x": "ünïcode 😀"}]}
    assert replace_unstorable(plain) == plain
    assert replace_unstorable("a\x00") == "a?"
    assert replace_unstorable(7) == 7


def _old_numbering(value):
    """The replacement as app.worker.client.deliverable numbered colliding keys before (from
    #2 again for each key: time growing with the square of their count), NUL included."""
    if isinstance(value, str):
        return re.sub("[\ud800-\udfff]+", "?", value.replace("\x00", "?"))
    if isinstance(value, list):
        return [_old_numbering(v) for v in value]
    if isinstance(value, dict):
        out: dict = {}
        for k, v in value.items():
            new_k = _old_numbering(k) if isinstance(k, str) else k
            if new_k != k:
                base, n = new_k, 2
                while new_k in out or new_k in value:
                    new_k, n = f"{base}#{n}", n + 1
            out[new_k] = _old_numbering(v)
        return out
    return value


@pytest.mark.parametrize(
    "keys",
    [
        # "?" and "?#2" are taken by keys of their own; "??" is a second name.
        ["\x00", "\ud800", "?", "?#2", "\udc00\x00", "?#3"],
        # Names of two replaced keys whose suffixed forms meet: "a?#2" is both "a?" with #2
        # and a key's own replaced name.
        ["a\x00", "a\ud800", "a\x00#2", "a?#2", "a\udfff", "a?#2#2"],
    ],
)
def test_colliding_keys_get_the_same_names_as_before_in_any_order(keys: list[str]) -> None:
    for order in itertools.permutations(keys):
        value = {key: i for i, key in enumerate(order)}
        assert replace_unstorable(value) == _old_numbering(value), order
        assert list(replace_unstorable(value)) == list(_old_numbering(value)), order


def test_many_colliding_keys_take_linear_time() -> None:
    # 50,000 different keys (a high and a low half, not a pair in a Python str) that all come
    # to "?", with some of the suffixed names already taken by keys of their own.
    value = {chr(0xD800 + i % 1024) + chr(0xDC00 + i // 1024): i for i in range(50_000)}
    value.update({f"?#{n}": -n for n in range(2, 2000, 7)})
    start = time.monotonic()
    out = replace_unstorable(value)
    assert time.monotonic() - start < 2
    assert len(out) == len(value)
    assert all(out[f"?#{n}"] == -n for n in range(2, 2000, 7))  # never overwritten
    assert sorted(v for v in out.values() if v >= 0) == list(range(50_000))


def _nested(depth: int, inner: object) -> object:
    for _ in range(depth):
        inner = [inner]
    return inner


@pytest.mark.parametrize(
    ("depth", "inner", "problems"),
    [
        (50_000, "\x00", 1),  # far past Python's recursion limit
        (20_000, [0] * 5_000, 0),  # deep and wide: every path copied would be 100M entries
        (20_000, ["\x00"] * 5_000, 20),
        (900, [0] * 100_000, 0),
    ],
    ids=["deep-nul", "deep-and-wide", "deep-and-wide-nuls", "wide"],
)
def test_deep_and_wide_values_take_linear_time_and_memory(
    depth: int, inner: object, problems: int
) -> None:
    value = _nested(depth, inner)

    def timed(walk, *args):
        start = time.monotonic()
        result = walk(value, *args)
        assert time.monotonic() - start < 2, walk.__name__  # well under 1 s unloaded
        return result

    found = timed(find_unstorable, ("body",))
    holds = timed(holds_unstorable)
    replaced = timed(replace_unstorable)
    assert len(found) == problems and holds == bool(problems)
    if problems:
        assert found[0][0][: depth + 1] == ("body", *[0] * depth)
    assert not holds_unstorable(replaced)

    tracemalloc.start()
    try:
        find_unstorable(value, ("body",))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    # A path and an open entry per level, and a path copy per problem found (at most 20):
    # tens of MB at most here, where a path per value took hundreds.
    assert peak < 64 * 1024 * 1024

"""app.storable_text: what the database can't store (a NUL, half of a two-part character),
found and replaced in nested values without recursion and in linear time."""

import time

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


def test_deep_and_wide_values_take_linear_time_without_recursion() -> None:
    deep: object = "\x00"
    for _ in range(100_000):  # far past Python's recursion limit
        deep = {"k": [deep]}
    assert holds_unstorable(deep)
    assert len(find_unstorable(deep, ())) == 1
    out = replace_unstorable(deep)
    for _ in range(100_000):
        out = out["k"][0]
    assert out == "?"

    wide = {f"k{i}\x00": ["v\ud800"] * 10 for i in range(20_000)}  # 200,000 values
    start = time.monotonic()
    replaced = replace_unstorable(wide)
    assert find_unstorable(wide, (), limit=10**9).__len__() == 220_000
    assert time.monotonic() - start < 10
    assert len(replaced) == 20_000 and not holds_unstorable(replaced)

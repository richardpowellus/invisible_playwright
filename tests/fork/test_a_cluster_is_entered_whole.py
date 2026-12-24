"""A character with no key goes in as its whole grapheme cluster, in one insert.

Before: "🇿🇦" was two `Page.insertText` (two compositions) and Lexical kept it
as "🇿🇦🇦"; "🛍️" committed a lone U+FE0F; "é" written decomposed was the key
`e` and then an inserted U+0301. Text with only keyed characters must send
exactly what it sent before.
"""
from __future__ import annotations

import pytest

from invisible_core.juggler._behaviour import PageActs
from invisible_core.juggler.keyboard import Keyboard

from invisible_playwright._juggler._grapheme_keyboard import (
    REPLACES_CORE_TYPE, GuardedKeyboard, install)
from invisible_playwright._juggler._graphemes import graphemes

pytestmark = pytest.mark.unit


class _Fake:
    def __init__(self):
        self.sent = []

    def send(self, method, params, **kw):
        self.sent.append((method, params))
        return {}


def _kb(cls=GuardedKeyboard):
    c = _Fake()
    return c, cls(c, "S", acts=PageActs(1))


def _what(sent):
    return [("insert", p["text"]) if m == "Page.insertText" else (p["type"], p["key"])
            for m, p in sent]


@pytest.mark.parametrize("text, want", [
    ("🇿🇦", ["🇿🇦"]),
    ("🇿🇦🇺🇸", ["🇿🇦", "🇺🇸"]),
    ("🇿🇦🇦", ["🇿🇦", "🇦"]),
    ("🛍️ a", ["🛍️", " ", "a"]),
    ("é", ["é"]),
    ("1️⃣", ["1️⃣"]),
    ("👍🏽", ["👍🏽"]),
    ("👩‍💻!", ["👩‍💻", "!"]),
    ("🏴\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f",
     ["🏴\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f"]),
    ("a\ń", ["a", "\n", "́"]),
    ("\r\n", ["\r", "\n"]),
    ("Brett's\n\nWhile", list("Brett's\n\nWhile")),
])
def test_text_is_split_where_a_person_enters_it(text, want):
    assert graphemes(text) == want
    assert "".join(graphemes(text)) == text


def test_a_flag_is_one_insert():
    c, kb = _kb()
    kb.type("X 🇿🇦")
    assert _what(c.sent) == [("keydown", "Shift"), ("keydown", "X"), ("keyup", "X"),
                             ("keyup", "Shift"), ("keydown", " "), ("keyup", " "),
                             ("insert", "🇿🇦")]


def test_an_emoji_with_its_variation_selector_is_one_insert_and_the_space_a_key():
    c, kb = _kb()
    kb.type("🛍️ B")
    assert _what(c.sent) == [("insert", "🛍️"), ("keydown", " "), ("keyup", " "),
                             ("keydown", "Shift"), ("keydown", "B"), ("keyup", "B"),
                             ("keyup", "Shift")]


def test_a_base_with_a_combining_mark_is_not_a_key_then_a_mark():
    c, kb = _kb()
    kb.type("é")
    assert _what(c.sent) == [("insert", "é")]


def _plain(sent):
    """What was sent, without the stroke's id (one per stroke, by design)."""
    return [(m, {k: v for k, v in p.items() if k != "stroke"}) for m, p in sent]


@pytest.mark.parametrize("text", [
    "Brett's Biltong!\n\nWhile stocks last.", "café 中a\U0001f600", "ABC !! a@b",
])
def test_text_without_clusters_sends_what_the_core_sends(text):
    new_c, new = _kb()
    old_c, old = _kb(Keyboard)
    new.type(text)
    old.type(text)
    assert _plain(new_c.sent) == _plain(old_c.sent)


def test_the_core_or_the_fork_types_clusters_and_not_both():
    """⛔ When this fails the pinned core changed `Keyboard.type` without
    typing clusters: port `_type_clusters` to the new loop. When the core does
    type them, drop `_type_clusters` and `_graphemes`; the guard stays."""
    c, kb = _kb(Keyboard)
    kb.type("🇿🇦")
    core_does = _what(c.sent) == [("insert", "🇿🇦")]
    assert core_does is not REPLACES_CORE_TYPE


def test_it_is_installed_on_the_core_keyboard_only():
    kb = Keyboard(_Fake(), "S", acts=PageActs(1))
    assert install(kb) is True
    assert type(kb) is GuardedKeyboard
    assert install(kb) is False

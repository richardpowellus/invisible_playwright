"""Fork-only: the keyboard types whole grapheme clusters, and checks the focus.

Two additions to the core's `Keyboard`, installed on the instance:

1. THE FOCUS GUARD. While `guard` is set, it is asked before every unit of a
   `type` after the first whether the field still has the focus
   (`_credential_fill._FocusGuard`). It hooks `press` and `insert_text`, the
   two calls the core's loop makes for a unit, so it needs no copy of the loop.
2. CLUSTERS. The core at the version pinned here inserts a character with no
   key one code point at a time (see `_graphemes`). `_type_clusters` is the
   core's own `Keyboard.type` as merged in oss-invisible/core#391, which types
   clusters; it stands in for the pinned core's loop only while that loop is
   the one it replaces (`COPIED_TYPE_SHA256`). With any other core, the core's
   own `type` runs.
   ⛔ Drop `_type_clusters` and `_graphemes` once the pinned core has #391;
   `test_a_cluster_is_entered_whole` fails if a core has neither.
"""
from __future__ import annotations

import hashlib
import inspect

from invisible_core.juggler.keyboard import Keyboard

from ._graphemes import graphemes

#: SHA-256 of the source of the core `Keyboard.type` that `_type_clusters`
#: stands in for. A digest, not a version: the core version is declared in
#: pyproject.toml only (`tests/test_core_pin.py`).
COPIED_TYPE_SHA256 = "1dedeb86e5b9540c8dfe8e0a52ccd1a7e97a910ae2d1f27919070f065b1e42e6"

#: How long before a unit's planned instant the guard is asked. The read is a
#: round trip, so asking at the instant itself would make every key late.
GUARD_LEAD_MS = 20.0


def core_type_sha256() -> str:
    try:
        return hashlib.sha256(inspect.getsource(Keyboard.type).encode()).hexdigest()
    except (OSError, TypeError):  # no source to read: cannot show it matches
        return ""


#: Whether the pinned core still needs `_type_clusters`.
REPLACES_CORE_TYPE = core_type_sha256() == COPIED_TYPE_SHA256


class GuardedKeyboard(Keyboard):
    #: Called with the number of characters typed so far, before every unit of
    #: a `type` after the first, when set.
    guard = None
    _in_type = False
    _typed = 0
    #: How far a guard that had to wait has pushed the rest of the text back.
    #: Without it the units after the wait would all be due in the past and
    #: leave in one burst.
    _late = 0.0

    def type(self, text: str, *, delay_ms: float = 0.0) -> None:
        held = "Shift" in self.modifiers
        self._in_type, self._typed, self._late = True, 0, 0.0
        try:
            if REPLACES_CORE_TYPE:
                self._type_clusters(text, delay_ms)
            else:
                super().type(text, delay_ms=delay_ms)
        except BaseException:
            # Shift is held between a run's first and last key: a stop inside
            # a run must not leave it down.
            self._in_type, self._late = False, 0.0
            if not held and "Shift" in self.modifiers:
                self.up("Shift")
            raise
        finally:
            self._in_type, self._late = False, 0.0

    def press(self, key: str, *, dwell_ms=None, _start_ms=None) -> None:
        if self._in_type and _start_ms is not None:
            self._ask_guard(_start_ms + self._late)
            self._typed += len(key)
        super().press(key, dwell_ms=dwell_ms, _start_ms=_start_ms)

    def insert_text(self, text: str) -> None:
        if self._in_type:
            self._ask_guard(self._mark)
            self._typed += len(text)
        super().insert_text(text)

    def _due(self, planned_ms: float) -> None:
        super()._due(planned_ms + self._late)

    def _ask_guard(self, at_ms: float) -> None:
        if self.guard is None or not self._typed:
            return
        self._stroke.hold_until(at_ms - GUARD_LEAD_MS)
        self.guard(self._typed)
        self._late += max(0.0, self._stroke.elapsed_ms() - at_ms)

    def _type_clusters(self, text: str, delay_ms: float) -> None:
        # ⛔ BY GRAPHEME CLUSTER, NOT BY CODE POINT (`_graphemes`). A flag, an
        # emoji with its variation selector or a letter with a combining mark
        # used to be one insert per code point - several compositions, which
        # Lexical kept as "🇿🇦🇦" - where a picker or an IME commits the
        # cluster once. A cluster of one character is what it always was;
        # every longer one has no key and goes in whole.
        units = graphemes(text)
        # The plan draws one (dwell, gap) per unit; a cluster stands in as its
        # first code point, which has no key, as it had none before either.
        plan = self._plan("".join(u[0] for u in units))
        # The keyboard each character is typed on, decided before the first
        # key: the Shift runs below depend on it.
        boards, active, current = [], self._active, dict(self._current)
        for ch in units:
            board = self._keyboard_of(ch, active, current) if len(ch) == 1 else None
            boards.append(board)
            if board is not None and board != active:
                _a, _c, active, current = self._steps(board, active, current)
        # ⛔ A RUN OF CHARACTERS THAT ONLY EXIST WITH SHIFT IS TYPED UNDER ONE
        # SHIFT, the way a hand types `ABC` or `!!` (B270). Shift goes down
        # its lead before the run's first key and comes up its lag after the
        # run's last; both are taken out of the gaps around the run, so the
        # per-key rhythm `plan_typing` drew stays what it was.
        shifted = [board is not None
                   and bool(self._closures[board][ch].get("needs_shift"))
                   and "Shift" not in self.modifiers
                   for ch, board in zip(units, boards)]
        # A run ends where the keyboard changes: the switch is pressed with
        # Shift up.
        starts = [s and (i == 0 or not shifted[i - 1] or boards[i - 1] != boards[i])
                  for i, s in enumerate(shifted)]
        ends = [s and (i == len(units) - 1 or not shifted[i + 1]
                       or boards[i + 1] != boards[i])
                for i, s in enumerate(shifted)]
        timing = iter(self._plan_shift(sum(starts)))
        lead_at, lag_at = {}, {}
        for i in range(len(units)):
            if starts[i]:
                lead_at[i], lag = next(timing)
            if ends[i]:
                lag_at[i] = lag
        # ⛔ EVERY EVENT IS SENT AT ITS PLANNED TIME FROM THE START OF THE ACTION, on this client's clock, and none waits for the reply of
        # another. The engine holds the reply of a key event for its `latency` (about 11 ms, PageAgent `_dispatchKeyEvent`) and a loaded
        # host answers later still (1.7 s, measured, with the page already holding the key): sending the next key behind that reply
        # made every key after it late, and what a page read as the rhythm was the host's. Key i goes down at `start`, the sum of the
        # plan's `dwell + gap` before it; its keyup at `start + dwell`; a Shift run's Shift goes down `lead` before its first key and
        # up `lag` after the last keyup. The instants are the stroke's (`_stroke.Stroke`): each command carries its own, and the
        # replies are collected when the text is typed.
        # The first key is at 0; a first Shift run's Shift goes down `lead` before it, so the plan starts that much later.
        base = lead_at[0] if starts and starts[0] else 0.0
        with self._stroking():
            start = 0.0
            for i, ch in enumerate(units):
                dwell_ms, gap_ms = plan[i]
                wait_ms = delay_ms if delay_ms else gap_ms
                # A keyboard switch (Alt+Shift, `_switch_to`) is not in the plan: its keys go at this character's turn, after the
                # event before them, and the key is late by what they take, as it always was; the keys after it are not.
                self._due(base + start - (lead_at[i] if starts[i] else 0.0))
                self._switch_to(boards[i])
                if starts[i]:
                    self.down("Shift")
                if boards[i] is not None:
                    self.press(ch, dwell_ms=dwell_ms, _start_ms=base + start)
                else:
                    self._due(base + start)
                    self.insert_text(ch)
                if ends[i]:
                    self._due(base + start + dwell_ms + lag_at[i])
                    self.up("Shift")
                start += dwell_ms + wait_ms


def install(keyboard) -> bool:
    """Give `keyboard` the guard and the clusters. Answers whether it did."""
    if type(keyboard) is not Keyboard:
        return False
    keyboard.__class__ = GuardedKeyboard
    return True

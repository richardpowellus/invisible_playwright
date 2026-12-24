"""A click inside a web component's shadow tree lands on the component.

The engine judges `node.contains(target)`, and `contains` stops at a shadow
boundary, so Partner Center's `he-button` raised ActionMissed on every click
("mousedown landed on path") while the click worked.
"""
from __future__ import annotations

import pytest

from invisible_core.juggler.actions import ActionMissed
from invisible_playwright._juggler import _credential_fill as cf

pytestmark = pytest.mark.unit


class _Inj:
    def __init__(self, scope, log):
        self.scope, self.log = scope, log

    def call(self, frame, js, args, x, y, by_value=True):
        assert js is cf._LANDING_SCOPE_JS and by_value is False
        assert (args["objectId"], x, y) == ("element", 10.0, 20.0)
        self.log.append("scope")
        return self.scope

    def dispose(self, frame, handle):
        self.log.append("dispose " + handle)


def _actions(scope, log):
    a = object.__new__(cf.CredentialActions)
    a.inj = _Inj(scope, log)
    a.hit_target = lambda f, el, point: log.append("check") or "done"
    a._hit_point = lambda f, point: point
    return a


def _commit(a, log, landed=True):
    def commit():
        log.append("commit on %s" % (a._landing_target or ("", "nothing"))[1])
        for kind in ("mousedown", "mouseup"):
            a._landings[kind] = {"landed": landed, "on": "path"}
        return "ok"
    return commit


@pytest.mark.parametrize("scope, want", [
    ("root", ["approach", "check", "scope", "commit on root", "dispose root"]),
    (None, ["approach", "check", "scope", "commit on element"]),
])
def test_the_landing_names_the_shadow_tree_the_point_is_in(scope, want):
    log = []
    a = _actions(scope, log)
    assert a._act_on_target("F", "element", (10.0, 20.0),
                            approach=lambda: log.append("approach"),
                            commit=_commit(a, log)) == "ok"
    assert log == want
    assert a._landing_target is None


def test_a_real_miss_is_still_a_miss_and_the_root_is_released():
    log = []
    a = _actions("root", log)
    with pytest.raises(ActionMissed):
        a._act_on_target("F", "element", (10.0, 20.0), approach=lambda: None,
                         commit=_commit(a, log, landed=False))
    assert log[-1] == "dispose root"


def test_force_asks_nothing():
    log = []
    a = _actions("root", log)
    a._landings = {}
    a._act_on_target("F", "element", (10.0, 20.0), approach=lambda: None,
                     commit=_commit(a, log), force=True)
    assert log == ["commit on nothing"]

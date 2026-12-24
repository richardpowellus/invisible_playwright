"""2Captcha's CoordinatesTask through a fake transport and fake time."""
from __future__ import annotations

import base64

import pytest

from invisible_playwright.recaptcha import (
    CapSolver,
    SolverAuthError,
    SolverBalanceError,
    SolverError,
    SolverRequestError,
    SolverUnsolvableError,
    TwoCaptcha,
)

pytestmark = pytest.mark.unit
KEY = "test-key-not-for-logs"


def client(cls, *replies):
    calls, sleeps, left = [], [], list(replies)

    def transport(url, payload, timeout):
        calls.append((url, payload))
        return left.pop(0)

    solver = cls(KEY, transport=transport, sleep=sleeps.append, clock=lambda: float(sum(sleeps)))
    return solver, calls, sleeps


def ready(*points):
    return {"errorId": 0, "status": "ready", "solution": {"coordinates": list(points)}}


def test_points_come_back_in_order_and_the_numeric_task_id_goes_back_as_a_number():
    solver, calls, sleeps = client(
        TwoCaptcha, {"errorId": 0, "taskId": 74372499131}, {"errorId": 0, "status": "processing"},
        ready({"x": 358, "y": 268}, {"x": "12", "y": 4.5}))
    assert solver.locate_points(b"picture", " pick two ", max_clicks=2) == [(358.0, 268.0), (12.0, 4.5)]
    assert calls[0] == ("https://api.2captcha.com/createTask", {
        "clientKey": KEY, "task": {
            "type": "CoordinatesTask", "body": base64.b64encode(b"picture").decode(),
            "comment": "pick two", "minClicks": 1, "maxClicks": 2}})
    assert calls[1] == ("https://api.2captcha.com/getTaskResult",
                        {"clientKey": KEY, "taskId": 74372499131})
    assert sleeps == [5.0, 5.0]


@pytest.mark.parametrize(("code", "error"), [
    ("ERROR_KEY_DOES_NOT_EXIST", SolverAuthError), ("ERROR_ZERO_BALANCE", SolverBalanceError),
    ("ERROR_CAPTCHA_UNSOLVABLE", SolverUnsolvableError), ("ERROR_BAD_PARAMETERS", SolverRequestError),
])
def test_refusals_are_typed_and_never_carry_the_key(code, error):
    solver, _, _ = client(TwoCaptcha, {"errorId": 1, "errorCode": code, "errorDescription": KEY})
    with pytest.raises(error) as caught:
        solver.locate_points(b"picture", "pick")
    assert caught.value.provider == "2captcha" and caught.value.code == code
    assert KEY not in str(caught.value)


@pytest.mark.parametrize("points", [[], [{"x": 1}], [{"x": 1, "y": 2}, "no"], [{"x": "nan", "y": 1}]])
def test_an_unusable_answer_is_an_error_not_a_click(points):
    solver, _, _ = client(TwoCaptcha, {"errorId": 0, "taskId": 5}, ready(*points))
    with pytest.raises(SolverError, match="no usable coordinates"):
        solver.locate_points(b"picture", "pick")


@pytest.mark.parametrize(("image", "text"), [(b"", "pick"), (b"x" * 600_001, "pick"), (b"x", "  ")])
def test_a_task_that_would_be_refused_is_never_sent(image, text):
    solver, calls, _ = client(TwoCaptcha)
    with pytest.raises(SolverRequestError):
        solver.locate_points(image, text)
    assert not calls


def test_the_two_services_read_their_own_keys(monkeypatch):
    monkeypatch.delenv("TWOCAPTCHA_API_KEY", raising=False)
    monkeypatch.setenv("CAPSOLVER_API_KEY", KEY)
    assert repr(CapSolver()).startswith("CapSolver(")
    with pytest.raises(SolverAuthError, match="TWOCAPTCHA_API_KEY"):
        TwoCaptcha()


def test_capsolver_turnstile_task_and_token():
    solver, calls, _ = client(CapSolver, {"errorId": 0, "taskId": "t"},
                              {"errorId": 0, "status": "ready", "solution": {"token": "0.abc"}})
    assert solver.solve_turnstile("https://x.test/", "0x4AAA", action="login") == "0.abc"
    assert calls[0][1]["task"] == {
        "type": "AntiTurnstileTaskProxyLess", "websiteURL": "https://x.test/",
        "websiteKey": "0x4AAA", "metadata": {"action": "login"}}

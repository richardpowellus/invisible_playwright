"""Blocking clients for paid solving services, independent of pages and browser state.

`_TaskClient` is the createTask/getTaskResult protocol CapSolver and 2Captcha
share; `CapSolver` is below and `TwoCaptcha` is in `_twocaptcha.py`.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import math
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from http.client import HTTPException
from typing import Any, ClassVar

from ._types import (
    RecaptchaChallenge,
    RecaptchaSolution,
    SolverAuthError,
    SolverBalanceError,
    SolverError,
    SolverRequestError,
    SolverTimeoutError,
    SolverUnavailableError,
    SolverUnsolvableError,
)

_LOG = logging.getLogger(__name__)
_ERRORS: dict[str, type[SolverError]] = {
    **dict.fromkeys((
        "ERROR_KEY_DENIED_ACCESS", "ERROR_KEY_TEMP_BLOCKED", "ERROR_IP_BANNED",
    ), SolverAuthError),
    **dict.fromkeys((
        "ERROR_ZERO_BALANCE", "ERROR_SETTLEMENT_FAILED",
    ), SolverBalanceError),
    **dict.fromkeys((
        "ERROR_CAPTCHA_UNSOLVABLE", "ERROR_TASK_TIMEOUT", "ERROR_UNKNOWN_QUESTION",
    ), SolverUnsolvableError),
    **dict.fromkeys((
        "ERROR_INVALID_TASK_DATA", "ERROR_BAD_REQUEST", "ERROR_TASK_NOT_SUPPORTED",
        "ERROR_TASKID_INVALID", "ERROR_INVALID_IMAGE", "ERROR_PARSE_IMAGE_FAIL",
        "ERROR_PROXY_BANNED",
    ), SolverRequestError),
    **dict.fromkeys((
        "ERROR_SERVICE_UNAVALIABLE", "ERROR_RATE_LIMIT",
    ), SolverUnavailableError),
}

_Transport = Callable[[str, dict[str, Any], float], dict[str, Any]]


def _post_json(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        with error:
            if 400 <= error.code < 500:
                response = json.load(error)
                if isinstance(response, dict) and response.get("errorCode"):
                    # A rejected HTTP request can still carry the useful API error.
                    response["errorId"] = 1
                    return response
                raise SolverRequestError(
                    f"HTTP {error.code}: request rejected", provider="capsolver",
                    code=f"HTTP_{error.code}",
                ) from None
            raise SolverUnavailableError(
                f"HTTP {error.code}: service unavailable", provider="capsolver",
                code=f"HTTP_{error.code}",
            ) from None


class _TaskClient:
    """The createTask / getTaskResult protocol, with retries and one deadline.

    The deadline covers creation, retries, polling and the waits between them;
    a single HTTP read is bounded by a socket timeout taken from what is left
    of it, which stops a silent server but not one that keeps trickling bytes.

    A lost reply to ``createTask`` is retried (three attempts at most), and
    the service may already have accepted - and will charge for - the task whose
    reply was lost. Only the task whose id came back is polled.
    """

    name: ClassVar[str]
    _label: ClassVar[str]
    _key_env: ClassVar[str]
    _default_url: ClassVar[str]
    _min_poll: ClassVar[float]
    _errors: ClassVar[Mapping[str, type[SolverError]]]
    _numeric_ids: ClassVar[bool] = False

    def __init__(
        self, api_key: str | None = None, *,
        base_url: str | None = None,
        poll_interval: float | None = None,
        transport: _Transport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        key = os.environ.get(self._key_env) if api_key is None else api_key
        if not key or not key.strip():
            raise SolverAuthError(
                f"Set {self._key_env} or supply a non-blank api_key.",
                provider=self.name,
            )
        poll_interval = self._min_poll if poll_interval is None else poll_interval
        if math.isnan(poll_interval):
            raise ValueError("poll_interval must not be NaN")
        self._api_key = key
        self.base_url = (base_url or self._default_url).rstrip("/")
        # Each service names its shortest wait between polls. Faster polling only
        # burns the queries a task allows and gives up on a slow one sooner.
        self.poll_interval = min(10.0, max(self._min_poll, float(poll_interval)))
        self._transport = _post_json if transport is None else transport
        self._sleep = sleep
        self._clock = clock

    def _redact(self, value: str) -> str:
        return value.replace(self._api_key, "<redacted>")

    def __repr__(self) -> str:
        return (f"{type(self).__name__}(provider={self.name!r}, "
                f"base_url={self._redact(self.base_url)!r})")

    def _create_options(self) -> dict[str, Any]:
        return {}

    def _request(self, endpoint: str, payload: dict[str, Any],
                 timeout: float, *, private: bool = False) -> dict[str, Any]:
        failure: SolverError | None = None
        try:
            response = self._transport(
                self.base_url + endpoint, {"clientKey": self._api_key, **payload},
                min(30.0, timeout),
            )
        except SolverError as error:
            # Raise outside the handler so even __context__ cannot retain a key.
            code = error.code if not private or error.code in self._errors else None
            failure = type(error)(
                self._redact(f"{self._label} request failed" if private else str(error)),
                provider=self.name, code=self._redact(code) if code else None,
            )
        except (urllib.error.URLError, OSError, HTTPException):
            failure = SolverUnavailableError(
                f"{self._label} network request failed", provider=self.name,
            )
        except (json.JSONDecodeError, UnicodeError):
            failure = SolverUnavailableError(
                f"{self._label} returned a non-JSON response", provider=self.name,
            )
        except ValueError:  # after JSONDecodeError, its subclass
            # A malformed base_url; urllib's message quotes the URL, which a
            # caller may have built around the key.
            failure = SolverRequestError(
                f"{self._label} base_url is not a valid http(s) URL", provider=self.name,
            )
        if failure is not None:
            raise failure from None
        if not isinstance(response, dict):
            raise SolverUnavailableError(
                f"{self._label} returned a non-object response", provider=self.name,
            )
        if response.get("errorId", 0) != 0:
            code = response.get("errorCode")
            code = code if isinstance(code, str) else None
            error_type = self._errors.get(code or "", SolverError)
            description = response.get("errorDescription")
            if not isinstance(description, str):
                description = f"{self._label} returned an error"
            if private:
                code = code if code in self._errors else None
                description = f"{self._label} returned an error"
            raise error_type(
                self._redact(f"{code}: {description}" if code else description),
                provider=self.name, code=self._redact(code) if code else None,
            )
        return response

    def _remaining(self, started: float, deadline: float,
                   task_id: str | None) -> float:
        now = self._clock()
        if now >= deadline:
            raise SolverTimeoutError(
                f"{self._label} task {self._redact(task_id or '<not created>')} "
                f"timed out after {now - started:.1f}s", provider=self.name,
            )
        return deadline - now

    def _pause(self, delay: float, started: float, deadline: float,
               task_id: str | None) -> None:
        self._sleep(min(delay, self._remaining(started, deadline, task_id)))
        self._remaining(started, deadline, task_id)

    def _run_task(
        self, task: dict[str, Any], timeout: float, *, private: bool = False,
    ) -> tuple[dict[str, Any], str | None, float]:
        if not 0 < timeout <= 300:
            raise ValueError("timeout must be greater than 0 and at most 300 seconds")
        started = self._clock()
        deadline = started + timeout
        payload: dict[str, Any] = {"task": task, **self._create_options()}

        # Creation retries may create another paid task when the reply was lost.
        # Bound them separately from the poll budget for that reason.
        for attempt in range(3):
            remaining = self._remaining(started, deadline, None)
            try:
                response = self._request("/createTask", payload, remaining, private=private)
            except SolverUnavailableError:
                self._remaining(started, deadline, None)
                if attempt == 2:
                    raise
                self._pause(min(10.0, self.poll_interval * 2 ** attempt),
                            started, deadline, None)
            else:
                break
        task_id = response.get("taskId")
        # 2Captcha numbers its tasks and wants the number back.
        wire_id = task_id
        if self._numeric_ids and isinstance(task_id, int) and not isinstance(task_id, bool):
            task_id = str(task_id)
        if task_id is not None and (not isinstance(task_id, str) or not task_id.strip()):
            raise SolverError(f"{self._label} returned an invalid taskId", provider=self.name)
        # A ready token is returned even when it landed on the deadline: it has
        # been paid for, and the caller's deadline exists to stop waiting, not
        # to discard a result already in hand.
        if response.get("status") == "ready":
            return response, task_id, started
        self._remaining(started, deadline,
                        "<redacted>" if private and task_id is not None else task_id)
        if task_id is None:
            raise SolverError(f"{self._label} returned no taskId", provider=self.name)
        safe_task_id = "<redacted>" if private else task_id
        _LOG.debug("task_id=%s status=created elapsed=%.1fs",
                   self._redact(safe_task_id), self._clock() - started)

        delay = self.poll_interval
        for _ in range(120):
            self._pause(delay, started, deadline, safe_task_id)
            remaining = self._remaining(started, deadline, safe_task_id)
            try:
                response = self._request(
                    "/getTaskResult", {"taskId": wire_id}, remaining, private=private,
                )
            except SolverUnavailableError:
                self._remaining(started, deadline, safe_task_id)
                delay = min(10.0, delay * 2)
                continue
            status = response.get("status")
            if status not in ("idle", "processing", "ready"):
                raise SolverError(f"{self._label} returned an invalid task status", provider=self.name)
            _LOG.debug("task_id=%s status=%s elapsed=%.1fs",
                       self._redact(safe_task_id), status, self._clock() - started)
            if status == "ready":
                return response, task_id, started
            delay = self.poll_interval
        raise SolverTimeoutError(
            f"{self._label} task {self._redact(safe_task_id)} exhausted 120 result queries "
            f"after {self._clock() - started:.1f}s", provider=self.name,
        )

    def balance(self) -> float:
        response = self._request("/getBalance", {}, 30.0)
        try:
            balance = float(response["balance"])
        except (KeyError, TypeError, ValueError):
            balance = None
        if balance is None or not math.isfinite(balance):
            raise SolverError(f"{self._label} returned an invalid balance", provider=self.name) from None
        return balance


class CapSolver(_TaskClient):
    """Solve proxyless reCAPTCHA, Turnstile and image tasks.

    The browser's user agent is never sent. Cookies leave the browser only when
    the caller supplies ``send_cookies``.
    """

    name = "capsolver"
    _label = "CapSolver"
    _key_env = "CAPSOLVER_API_KEY"
    _default_url = "https://api.capsolver.com"
    # "if processing, wait 3 seconds"
    _min_poll = 3.0
    _errors = _ERRORS

    def __init__(self, api_key: str | None = None, *, app_id: str | None = None,
                 send_cookies: Mapping[str, str] | None = None, **options: Any) -> None:
        super().__init__(api_key, **options)
        self._app_id = app_id
        self._cookies = None if send_cookies is None else dict(send_cookies)

    def _create_options(self) -> dict[str, Any]:
        return {} if self._app_id is None else {"appId": self._app_id}

    def task_for(self, challenge: RecaptchaChallenge) -> dict[str, Any]:
        enterprise = "Enterprise" if challenge.enterprise else ""
        task: dict[str, Any] = {
            "type": f"ReCaptcha{challenge.version.upper()}{enterprise}TaskProxyLess",
            "websiteURL": challenge.website_url,
            "websiteKey": challenge.sitekey,
        }
        if challenge.action:
            task["pageAction"] = challenge.action
        if challenge.is_invisible:
            task["isInvisible"] = True
        if challenge.data_s:
            if challenge.enterprise:
                task["enterprisePayload"] = {"s": challenge.data_s}
            elif challenge.version == "v2":
                task["recaptchaDataSValue"] = challenge.data_s
        if challenge.api_domain and challenge.api_domain not in (
            "www.google.com", "google.com",
        ):
            task["apiDomain"] = challenge.api_domain
        if self._cookies is not None:
            task["cookies"] = [
                {"name": name, "value": value}
                for name, value in self._cookies.items()
            ]
        return task

    def _solution(self, response: dict[str, Any], task_id: str | None,
                  started: float) -> RecaptchaSolution:
        solution = response.get("solution")
        if not isinstance(solution, dict):
            raise SolverError("CapSolver ready result has no solution", provider=self.name)
        token = solution.get("gRecaptchaResponse")
        if not isinstance(token, str) or not token.strip():
            raise SolverError("CapSolver ready result has no token", provider=self.name)
        for field in ("userAgent", "secChUa", "recaptcha-ca-t", "recaptcha-ca-e"):
            if field in solution and not isinstance(solution[field], str):
                raise SolverError(
                    f"CapSolver solution has invalid {field}", provider=self.name,
                )
        created = solution.get("createTime")
        if created is not None and (not isinstance(created, int) or isinstance(created, bool)):
            raise SolverError(
                "CapSolver solution has invalid createTime", provider=self.name,
            )
        return RecaptchaSolution(
            token=token, provider=self.name,
            task_id=self._redact(task_id) if task_id is not None else None,
            user_agent=solution.get("userAgent"), sec_ch_ua=solution.get("secChUa"),
            cookies={key: solution[key] for key in ("recaptcha-ca-t", "recaptcha-ca-e")
                     if key in solution},
            created_at_ms=created, elapsed_s=self._clock() - started,
        )

    def solve(self, challenge: RecaptchaChallenge, *, timeout: float) -> RecaptchaSolution:
        response, task_id, started = self._run_task(self.task_for(challenge), timeout)
        return self._solution(response, task_id, started)

    def solve_image_to_text(
        self, body_b64: str, *, module: str | None = None,
        case_sensitive: bool = False,
    ) -> str:
        """Recognise a base64-encoded image with CapSolver."""
        try:
            if not isinstance(body_b64, str) or not body_b64:
                raise ValueError
            base64.b64decode(body_b64, validate=True)
        except (binascii.Error, ValueError):
            raise SolverRequestError(
                "Image body must be non-empty base64 without a data URL prefix",
                provider=self.name,
            ) from None
        task: dict[str, Any] = {
            "type": "ImageToTextTask", "body": body_b64, "case": case_sensitive,
        }
        if module is not None:
            task["module"] = module
        response, _, _ = self._run_task(task, 120.0, private=True)
        solution = response.get("solution")
        text = solution.get("text") if isinstance(solution, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise SolverError("CapSolver ready result has no text", provider=self.name)
        return text.strip()

    def solve_turnstile(
        self, website_url: str, sitekey: str, *, action: str | None = None,
        cdata: str | None = None, timeout: float = 120.0,
    ) -> str:
        """A token for a standalone Turnstile widget (not a Cloudflare challenge page)."""
        task: dict[str, Any] = {
            "type": "AntiTurnstileTaskProxyLess",
            "websiteURL": website_url, "websiteKey": sitekey,
        }
        metadata = {key: value for key, value in (("action", action), ("cdata", cdata)) if value}
        if metadata:
            task["metadata"] = metadata
        response, _, _ = self._run_task(task, timeout)
        solution = response.get("solution")
        token = solution.get("token") if isinstance(solution, dict) else None
        if not isinstance(token, str) or not token.strip():
            raise SolverError("CapSolver ready result has no token", provider=self.name)
        return token

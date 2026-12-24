"""Find a standalone Cloudflare Turnstile widget and hand it a service's token.

Like `_inject.py`, delivering the token is a script action: the response field
is hidden and the callback is JavaScript. A widget drawn with
`turnstile.render(el, {callback})` keeps that callback in a closure nothing
outside can reach, so only a callback NAMED in `data-callback` is called and
the result says which happened. The widget's iframe sits in a closed shadow
root, so its sitekey is read from the frame's URL, never from inside it.

A full-page Cloudflare challenge ("Just a moment...") is not a widget: its
token is bound to values only Cloudflare's own render call sees. It is refused.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urlsplit

from .._pw._impl._errors import Error
from ._types import (
    RecaptchaAmbiguousError,
    RecaptchaError,
    RecaptchaInjectionError,
    RecaptchaNotFoundError,
)

if TYPE_CHECKING:
    from .._pw.async_api import Page as AsyncPage

# A read of a frame the page removes can hang instead of raising.
_READ = 10.0
_SITEKEY = re.compile(r"/([0-3]x[0-9A-Za-z_-]{16,})(?=/|$)")

# `cType` is set only by a challenge page. Cloudflare's JavaScript Detections
# also defines `_cf_chl_opt`, in a hidden iframe it adds to ordinary pages.
_COLLECT_JS = """() => ({
    url: location.href, origin: performance.timeOrigin,
    challenge: Boolean(window._cf_chl_opt && window._cf_chl_opt.cType),
    widgets: [...document.querySelectorAll('.cf-turnstile[data-sitekey]')].map(el => ({
        sitekey: el.getAttribute('data-sitekey'), action: el.getAttribute('data-action'),
        cdata: el.getAttribute('data-cdata')}))
})"""

# `index` picks the widget's own container out of the `count` seen before (a
# handle passed as an argument arrives as null in this engine), and is null for
# a widget drawn by script, whose container carries no marks. A reCAPTCHA field is Turnstile's only beside a
# Turnstile field (its compatibility mode); any other belongs to a real
# reCAPTCHA. The callback is resolved as a property path, never eval: a name is
# data, not code. With no token this only reports what a token would reach.
_DELIVER_JS = r"""({index, count, sitekey, token, origin}) => {
    const all = document.querySelectorAll('.cf-turnstile[data-sitekey]');
    const el = index === null ? null : all[index];
    // Not the address: a one-page form may rewrite that and stay the same document.
    if (performance.timeOrigin !== origin || all.length !== count
            || (index !== null && el.getAttribute('data-sitekey') !== sitekey))
        throw new Error('The Turnstile document changed during solving');
    const name = el?.getAttribute('data-response-field-name') || 'cf-turnstile-response';
    const own = [...(el || document).querySelectorAll('input, textarea')].filter(f => f.name === name);
    const fields = own.concat(own.flatMap(f =>
        [...f.parentElement.querySelectorAll(':scope > [name="g-recaptcha-response"]')]));
    const path = el?.getAttribute('data-callback') || '';
    let owner = window;
    const parts = path.split('.');
    for (const part of parts.slice(0, -1)) owner = owner?.[part];
    const fn = path ? owner?.[parts[parts.length - 1]] : null;
    const callback = typeof fn === 'function' ? path : null;
    let threw = false;
    if (token) {
        for (const field of fields) field.value = token;
        // The page's own bug, and the token is delivered all the same. Its message
        // is not passed on: it can carry the token.
        try { if (callback) fn.call(owner, token); } catch { threw = true; }
    }
    return {own: own.length, filled: fields.length, callback, threw};
}"""


class TurnstileSolver(Protocol):
    def solve_turnstile(self, website_url: str, sitekey: str, *, action: str | None = None,
                        cdata: str | None = None, timeout: float = 120.0) -> str:
        ...


@dataclass(frozen=True)
class TurnstileResult:
    sitekey: str
    fields_filled: int
    #: The page callback called with the token, or None when none was reachable.
    callback_called: str | None
    #: That callback threw. The token was delivered, so solving again changes nothing.
    callback_threw: bool = False


def _frame_sitekey(url: str) -> str | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.hostname != "challenges.cloudflare.com":
        return None
    match = _SITEKEY.search(parts.path)
    return match[1] if match else None


async def _find(page: AsyncPage, sitekey: str | None) -> tuple[Any, dict[str, Any], int | None, dict[str, Any]]:
    """The one matching widget: its frame, document, index (None when drawn by script) and settings."""
    found: list[tuple[Any, dict[str, Any], int | None, dict[str, Any]]] = []
    drawn: dict[tuple[int, str], int] = {}
    for frame in page.frames:
        key = _frame_sitekey(frame.url)
        if key and frame.parent_frame:
            each = (id(frame.parent_frame), key)
            drawn[each] = drawn.get(each, 0) + 1
    challenged = False
    for frame in dict.fromkeys(page.frames):
        if (urlsplit(frame.url).hostname or "") == "challenges.cloudflare.com":
            continue
        try:
            document = await asyncio.wait_for(frame.evaluate(_COLLECT_JS), _READ)
        except (TimeoutError, Error):
            continue  # navigation and detachment are ordinary during a scan
        if document["challenge"]:
            challenged = challenged or frame == page.main_frame
            continue
        for index, widget in enumerate(document["widgets"]):
            found.append((frame, document, index, widget))
            each = (id(frame), widget["sitekey"])
            drawn[each] = drawn.get(each, 0) - 1
        # Whatever Cloudflare drew here beyond the marked containers came from script.
        for (owner, key), count in drawn.items():
            if owner == id(frame):
                found.extend([(frame, document, None, {
                    "sitekey": key, "action": None, "cdata": None})] * max(0, count))
    matches = [item for item in found if sitekey is None or item[3]["sitekey"] == sitekey]
    if len(matches) > 1:
        raise RecaptchaAmbiguousError("Multiple Turnstile widgets match; the token would have "
                                      "to guess between them")
    if matches:
        return matches[0]
    if challenged:
        raise RecaptchaError(
            "This is a Cloudflare challenge page, not a Turnstile widget; a token cannot "
            "be delivered to it")
    raise RecaptchaNotFoundError("No matching Turnstile widget was found")


async def solve_turnstile_async(
    page: AsyncPage, *, solver: TurnstileSolver | None = None,
    sitekey: str | None = None, timeout: float = 120.0,
) -> TurnstileResult:
    """Solve one unambiguous widget; the caller submits with a real click."""
    if solver is None:
        from ._capsolver import CapSolver

        solver = CapSolver()
    frame, document, index, widget = await _find(page, sitekey)
    delivery = {"index": index, "count": len(document["widgets"]), "sitekey": widget["sitekey"],
                "token": None, "origin": document["origin"]}
    reach = await _deliver(frame, delivery)
    # Asked before paying: a token nothing can receive is money for nothing.
    if not reach["own"] and reach["callback"] is None:
        raise RecaptchaInjectionError("No Turnstile response field or named callback was found")
    if index is None and reach["own"] > 1:
        raise RecaptchaAmbiguousError("Several Turnstile response fields, and nothing says "
                                      "which one is this widget's")
    token = await asyncio.to_thread(
        solver.solve_turnstile, document["url"], widget["sitekey"],
        action=widget["action"], cdata=widget["cdata"], timeout=timeout)
    result = await _deliver(frame, {**delivery, "token": token})
    if not result["own"] and result["callback"] is None:
        raise RecaptchaInjectionError("The Turnstile widget went away during solving")
    return TurnstileResult(widget["sitekey"], result["filled"], result["callback"],
                           result["threw"])


async def _deliver(frame: Any, delivery: dict[str, Any]) -> dict[str, Any]:
    result = None
    try:
        result = await asyncio.wait_for(frame.evaluate(_DELIVER_JS, delivery), _READ)
    except (TimeoutError, Error):
        pass  # raised below, outside the handler: a page's error can carry the token
    if result is None and delivery["token"]:
        # The field is filled and the callback called inside the same script, and
        # either can take the frame away before it answers.
        raise RecaptchaInjectionError("The Turnstile frame went away as the token was delivered; "
                                      "it may have been accepted, so look before solving again")
    if result is None:
        raise RecaptchaInjectionError("The Turnstile frame did not answer; nothing was sent")
    return result

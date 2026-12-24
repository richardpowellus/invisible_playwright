"""Turnstile widgets on loopback pages; Cloudflare and the solver are never reached."""
from __future__ import annotations

import asyncio
import http.server
import threading
import time

import pytest

from invisible_playwright.async_api import InvisiblePlaywright
from invisible_playwright.recaptcha import (
    RecaptchaAmbiguousError,
    RecaptchaError,
    RecaptchaInjectionError,
    RecaptchaNotFoundError,
    solve_turnstile_async,
)
from invisible_playwright.recaptcha._turnstile import _frame_sitekey

FIELD = '<input type="hidden" name="cf-turnstile-response">'
OPEN = '<div class="cf-turnstile" data-sitekey="%s" data-action="login" data-callback="app.done"%s>'
WIDGET = OPEN + "<div>" + FIELD + '<input type="hidden" name="g-recaptcha-response"></div></div>'
SCRIPT = "<script>window.got=[]; window.app={done(t){got.push(t)}}</script>"
REAL = '<textarea name="g-recaptcha-response" id="real">google</textarea>'
PAGES = {
    # JavaScript Detections defines the same global in a hidden frame.
    "/one": SCRIPT + REAL + WIDGET % ("0xOne", "")
            + "<iframe hidden srcdoc='<script>window._cf_chl_opt={cFPWv:1}</script>'></iframe>",
    "/two": WIDGET % ("0xOne", "") + WIDGET % ("0xTwo", ""),
    "/twins": SCRIPT + WIDGET % ("0xOne", "") + WIDGET % ("0xOne", ""),
    "/none": "<p>nothing</p>",
    "/challenge": "<script>window._cf_chl_opt={cType:'managed'}</script>" + WIDGET % ("0xOne", ""),
    "/bare": REAL + '<div class="cf-turnstile" data-sitekey="0xOne"></div>',
    "/throws": "<script>window.app={done(t){throw new Error(t)}}</script>" + WIDGET % ("0xOne", ""),
    "/outer": '<iframe id="inner" src="/closes"></iframe>',
    "/closes": "<script>window.app={done(t){parent.got = t; frameElement.remove(); "
               "for (const end = Date.now() + 300; Date.now() < end;);}}</script>" + WIDGET % ("0xOne", ""),
    "/named": '<div class="cf-turnstile" data-sitekey="0xOne" data-response-field-name="cf-token">'
              '<input type="hidden" name="cf-token"></div>',
}


@pytest.mark.unit
@pytest.mark.parametrize(("url", "key"), [
    (("https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/turnstile/if/ov2/av0/rcv/x1/"
      "0x4AAAAAAAVrOwQWPlm3Bnr5/light/fbE/new/normal/auto/"), "0x4AAAAAAAVrOwQWPlm3Bnr5"),
    ("https://challenges.cloudflare.com/turnstile/v0/api.js", None),
    ("https://evil.test/0x4AAAAAAAVrOwQWPlm3Bnr5/", None), ("about:blank", None),
])
def test_sitekey_is_read_from_cloudflares_frame_only(url, key):
    assert _frame_sitekey(url) == key


class Solver:
    def __init__(self):
        self.asked = []
        self.pause = 0.0

    def solve_turnstile(self, website_url, sitekey, *, action=None, cdata=None, timeout=120.0):
        time.sleep(self.pause)
        self.asked.append((website_url, sitekey, action, cdata))
        return "fixture-token"


@pytest.mark.e2e
def test_widgets_are_found_refused_and_filled():
    asyncio.run(_widgets())


async def _widgets():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = ("<!doctype html>" + PAGES.get(self.path, "")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base, solver = f"http://127.0.0.1:{httpd.server_port}", Solver()
    try:
        async with InvisiblePlaywright(headless=True) as browser:
            page = await browser.new_page()
            for path, error in (("/two", RecaptchaAmbiguousError), ("/twins", RecaptchaAmbiguousError),
                                ("/none", RecaptchaNotFoundError), ("/challenge", RecaptchaError),
                                ("/bare", RecaptchaInjectionError)):
                await page.goto(base + path)
                with pytest.raises(error):
                    await solve_turnstile_async(page, solver=solver)
            assert not solver.asked
            solver.pause = 0.6
            await page.goto(base + "/named")
            result = await solve_turnstile_async(page, solver=solver)
            assert (result.fields_filled, result.callback_called) == (1, None)
            assert await page.evaluate(
                "() => document.querySelector('[name=cf-token]').value") == "fixture-token"
            await page.goto(base + "/throws")
            result = await solve_turnstile_async(page, solver=solver)
            assert (result.fields_filled, result.callback_threw) == (2, True)
            await page.goto(base + "/outer")
            try:
                result = await solve_turnstile_async(page, solver=solver)
                assert result.callback_called == "app.done"
            except RecaptchaInjectionError as error:
                assert "may have been accepted" in str(error)
            assert await page.evaluate("() => got") == "fixture-token"
            await page.goto(base + "/one")
            await page.evaluate("() => { setTimeout(() => history.replaceState(0, '', '/one#2'), 300) }")
            result = await solve_turnstile_async(page, solver=solver)
            assert solver.asked[-1] == (base + "/one", "0xOne", "login", None)
            assert (result.fields_filled, result.callback_called, result.callback_threw) == (
                2, "app.done", False)
            assert await page.evaluate("() => got") == ["fixture-token"]
            assert await page.evaluate(
                "() => document.querySelector('[name=cf-turnstile-response]').value") == "fixture-token"
            assert await page.evaluate("() => real.value") == "google"
    finally:
        httpd.shutdown()
        httpd.server_close()

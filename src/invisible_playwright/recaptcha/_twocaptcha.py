"""2Captcha: a human looks at a picture and clicks on it.

Always a human, confirmed by phone with the service on 2026-12-24.

For the puzzles no token service covers from outside the page: Arkose's
rotate-the-object, hCaptcha's image challenges, sliders. The answer is where to
click, so the caller clicks it in its own browser, and the challenge's own
session, address and pointer telemetry stay the browser's.
https://2captcha.com/api-docs/coordinates
"""
from __future__ import annotations

import base64
import math
from typing import Any

from ._capsolver import _TaskClient
from ._types import (
    SolverAuthError,
    SolverBalanceError,
    SolverError,
    SolverRequestError,
    SolverUnavailableError,
    SolverUnsolvableError,
)

#: CoordinatesTask's documented limits.
MAX_IMAGE_BYTES = 600_000
MAX_IMAGE_SIDE = 1000

_ERRORS: dict[str, type[SolverError]] = {
    **dict.fromkeys((
        "ERROR_KEY_DOES_NOT_EXIST", "ERROR_IP_NOT_ALLOWED", "ERROR_IP_BLOCKED",
        "ERROR_ACCOUNT_SUSPENDED",
    ), SolverAuthError),
    "ERROR_ZERO_BALANCE": SolverBalanceError,
    **dict.fromkeys((
        "ERROR_CAPTCHA_UNSOLVABLE", "ERROR_BAD_DUPLICATES",
    ), SolverUnsolvableError),
    **dict.fromkeys((
        "ERROR_ZERO_CAPTCHA_FILESIZE", "ERROR_TOO_BIG_CAPTCHA_FILESIZE",
        "ERROR_IMAGE_TYPE_NOT_SUPPORTED", "ERROR_TASK_ABSENT",
        "ERROR_TASK_NOT_SUPPORTED", "ERROR_BAD_PARAMETERS", "ERROR_NO_SUCH_METHOD",
        "ERROR_NO_SUCH_CAPCHA_ID", "ERROR_BAD_IMGINSTRUCTIONS",
    ), SolverRequestError),
    "ERROR_NO_SLOT_AVAILABLE": SolverUnavailableError,
}


class TwoCaptcha(_TaskClient):
    """Ask where to click on a picture."""

    name = "2captcha"
    _label = "2Captcha"
    _key_env = "TWOCAPTCHA_API_KEY"
    _default_url = "https://api.2captcha.com"
    # "Wait at least 5 seconds and repeat the request."
    _min_poll = 5.0
    _errors = _ERRORS
    _numeric_ids = True

    def locate_points(
        self, image: bytes, instruction: str, *, min_clicks: int = 1,
        max_clicks: int | None = None, timeout: float = 180.0,
    ) -> list[tuple[float, float]]:
        """Points in the picture's own pixels, in the order they were clicked."""
        if not image or len(image) > MAX_IMAGE_BYTES:
            raise SolverRequestError(
                f"The picture must be 1 to {MAX_IMAGE_BYTES} bytes", provider=self.name)
        if not instruction.strip():
            raise SolverRequestError("An instruction is required", provider=self.name)
        task: dict[str, Any] = {
            "type": "CoordinatesTask", "body": base64.b64encode(image).decode("ascii"),
            "comment": instruction.strip(), "minClicks": min_clicks,
        }
        if max_clicks is not None:
            task["maxClicks"] = max_clicks
        response, _, _ = self._run_task(task, timeout, private=True)
        solution = response.get("solution")
        found = solution.get("coordinates") if isinstance(solution, dict) else None
        points = [_point(each) for each in found] if isinstance(found, list) else []
        if not points or None in points:
            raise SolverError("2Captcha ready result has no usable coordinates", provider=self.name)
        return [point for point in points if point is not None]


def _point(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, dict):
        return None
    try:
        x, y = float(value["x"]), float(value["y"])
    except (KeyError, TypeError, ValueError):
        return None
    return (x, y) if math.isfinite(x) and math.isfinite(y) else None

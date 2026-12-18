# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

"""``preview_widget`` reading a placement in the canvas page.

Playwright is replaced by stand-ins for the browser, the page and the
placement's element; the guard rails, sign-in and URL building are the real
ones.
"""

from __future__ import annotations

import base64
import threading
import time
from collections.abc import Iterator
from io import BytesIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import create_autospec, MagicMock, patch

import pytest
from flask import g
from PIL import Image

from superset.app import SupersetApp
from superset.canvas.data import PlacementData
from superset.mcp_service.canvas.widget_inspect import (
    describe_view,
    KIT_CHECKS,
    look_at_placement,
    NO_KIT,
    OWN_FILTERS,
    PageView,
)
from superset.mcp_service.chart import png_capture
from superset.models.canvas import Canvas
from superset.security.manager import SupersetSecurityManager

PREVIEW = "superset.mcp_service.canvas.tool.preview_widget"
PNG = BytesIO()
Image.new("RGB", (320, 180), "white").save(PNG, format="PNG")
OUTLINE = '- heading "Revenue" [level=3]\n- img "Bar chart of revenue by region"'
SALES = Canvas(id=7, slug="sales")


class StandInTimeoutError(Exception):
    """Playwright's TimeoutError, which a host without Playwright lacks."""


class Page(MagicMock):
    """The canvas page, with what the test reads back from the browser."""

    widget: MagicMock
    browser: MagicMock
    context: MagicMock
    manager: MagicMock
    auth: MagicMock


@pytest.fixture
def browser_host(app: SupersetApp) -> Iterator[None]:
    """A host that may open pages: previews on, Playwright installed."""
    png_capture.reset_state_for_tests()
    with (
        patch.dict(
            app.config,
            {
                "MCP_PNG_PREVIEW_ENABLED": True,
                "WEBDRIVER_BASEURL": "http://superset:8088/",
                "WEBDRIVER_WINDOW": {"dashboard": (1600, 2000), "pixel_density": 2},
            },
        ),
        patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True),
    ):
        g.user = SimpleNamespace(id=11)
        yield
    png_capture.reset_state_for_tests()


@pytest.fixture
def page(browser_host: None) -> Iterator[Page]:
    """The canvas page the browser opens, showing the placement."""
    page = Page(name="page")
    page.widget = page.locator.return_value.first
    page.widget.aria_snapshot.return_value = OUTLINE
    page.widget.screenshot.return_value = PNG.getvalue()
    page.evaluate.return_value = [
        {"kind": "clipped", "message": "The table is cut off.", "ref": "e4"}
    ]
    page.context = MagicMock(name="context")
    page.context.new_page.return_value = page
    page.browser = MagicMock(name="browser")
    page.browser.new_context.return_value = page.context
    page.manager = MagicMock(name="manager")
    page.manager.get_browser.return_value = page.browser
    # Autospec keeps the user lookup to an API the real manager has.
    security = create_autospec(SupersetSecurityManager, instance=True)
    security.get_user_by_id.return_value = SimpleNamespace(id=11, is_active=True)
    with (
        patch(
            "superset.mcp_service.chart.png_capture.TrackedBrowserManager",
            return_value=page.manager,
        ),
        patch("superset.security_manager", new=security),
        patch("superset.utils.webdriver.WebDriverPlaywright.auth") as auth,
        patch("superset.utils.webdriver.PlaywrightTimeout", StandInTimeoutError),
    ):
        page.auth = auth
        yield page


def test_the_page_is_read_as_the_caller_in_the_reports_browser(page: Page) -> None:
    view = look_at_placement(SALES, None, "chart", outline=True, image=False, dark=True)

    assert view == PageView(
        outline=OUTLINE,
        checks=[{"kind": "clipped", "message": "The table is cut off."}],
    )
    page.browser.new_context.assert_called_once_with(
        bypass_csp=True,
        ignore_https_errors=False,
        viewport={"width": 1600, "height": 2000},
        device_scale_factor=2,
        color_scheme="dark",
    )
    user, context = page.auth.call_args.args
    assert (user.id, context) == (11, page.context)
    assert page.goto.call_args.args[0] == "http://superset:8088/canvas/sales/"
    page.locator.assert_called_once_with('[data-node-id="chart"] .canvas-content')
    script, (node_id, timeout) = page.evaluate.call_args.args
    assert (script, node_id) == (KIT_CHECKS, "chart")
    assert 0 < timeout <= 5000
    page.widget.screenshot.assert_not_called()
    page.context.close.assert_called_once()
    page.manager._cleanup.assert_called_once()


def test_a_draft_opens_with_its_token_in_the_fragment(page: Page) -> None:
    draft: Any = SimpleNamespace(token="tok-1")  # noqa: S106

    look_at_placement(SALES, draft, "chart", outline=True, image=False, dark=False)

    assert (
        page.goto.call_args.args[0] == "http://superset:8088/canvas/sales/#draft=tok-1"
    )


def test_a_picture_is_taken_only_when_asked_for(page: Page) -> None:
    view = look_at_placement(
        SALES, None, "chart", outline=False, image=True, dark=False
    )

    assert view.image == PNG.getvalue()
    assert view.outline is None
    page.widget.aria_snapshot.assert_not_called()
    page.widget.screenshot.assert_called_once()
    assert page.widget.screenshot.call_args.kwargs["type"] == "png"


def test_the_kits_checks_are_kept_to_their_shape_and_size(page: Page) -> None:
    page.evaluate.return_value = [
        {"kind": "error", "message": "x" * 1000},
        {"kind": "made-up", "message": "dropped"},
        {"kind": "empty"},
        "not a check",
        *[{"kind": "busy", "message": f"busy {i}"} for i in range(30)],
    ]

    view = look_at_placement(
        SALES, None, "chart", outline=True, image=False, dark=False
    )

    assert len(view.checks) == 20
    assert view.checks[0] == {"kind": "error", "message": "x" * 300}
    assert view.checks[1] == {"kind": "busy", "message": "busy 0"}


def test_a_page_without_the_kit_still_gives_its_outline(page: Page) -> None:
    page.evaluate.return_value = None

    view = look_at_placement(
        SALES, None, "chart", outline=True, image=False, dark=False
    )

    assert view.outline == OUTLINE
    assert view.checks == []
    assert view.notes == [NO_KIT]


def test_a_long_outline_is_shortened(page: Page) -> None:
    page.widget.aria_snapshot.return_value = "\n".join(
        f"- row: {i}" for i in range(450)
    )

    view = look_at_placement(
        SALES, None, "chart", outline=True, image=False, dark=False
    )

    assert view.outline is not None
    lines = view.outline.splitlines()
    assert len(lines) == 401
    assert lines[-1] == "# 50 more lines not shown"


def test_an_outline_of_long_lines_is_kept_to_a_bounded_size(page: Page) -> None:
    page.widget.aria_snapshot.return_value = "\n".join(
        f"- cell: {'x' * 1000}" for _ in range(100)
    )

    view = look_at_placement(
        SALES, None, "chart", outline=True, image=False, dark=False
    )

    assert view.outline is not None
    assert len(view.outline) < 41_000
    assert view.outline.endswith("more lines not shown")


def test_a_placement_the_page_does_not_show_is_reported(page: Page) -> None:
    page.widget.wait_for.side_effect = StandInTimeoutError("Timeout 30000ms")

    view = look_at_placement(SALES, None, "chart", outline=True, image=True, dark=False)

    assert view.unavailable is not None
    assert "didn't show this placement" in view.unavailable
    page.evaluate.assert_not_called()


def test_previews_stay_off_unless_the_operator_turns_them_on(
    app: SupersetApp, page: Page
) -> None:
    app.config["MCP_PNG_PREVIEW_ENABLED"] = False

    view = look_at_placement(SALES, None, "chart", outline=True, image=True, dark=False)

    assert view.unavailable is not None
    assert "MCP_PNG_PREVIEW_ENABLED" in view.unavailable
    page.manager.get_browser.assert_not_called()


def test_without_playwright_the_answer_keeps_its_rows_and_one_warning(
    browser_host: None,
) -> None:
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    node = {"widgetType": "table", "props": {"dataBinding": {"datasetId": 13}}}
    with (
        patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", False),
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(
            f"{PREVIEW}.run_binding",
            return_value=PlacementData([{"region": "EMEA"}], None, None),
        ),
    ):
        dao.find_by_id_or_uuid.return_value = SALES
        dao.load.return_value = {"nodes": {"chart": node}}
        result, image = _preview_widget_impl(
            7, "chart", False, include_outline=True, include_image=True
        )

    assert image is None
    assert result["row_count"] == 1
    assert result["rendered"] is False
    [warning] = result["warnings"]
    assert "Playwright" in warning
    assert "don't report the widget as seen" in warning


def test_one_capture_per_user_at_a_time(page: Page) -> None:
    assert png_capture.admission.acquire(11) is None
    try:
        view = look_at_placement(
            SALES, None, "chart", outline=True, image=False, dark=False
        )
    finally:
        png_capture.admission.release(11)

    assert view.unavailable is not None
    assert "busy" in view.unavailable
    page.manager.get_browser.assert_not_called()


def test_a_hung_page_is_killed_and_its_slot_freed_once_it_ends(
    app: SupersetApp, page: Page
) -> None:
    killed = threading.Event()

    class Handle(png_capture.CaptureHandle):
        def request_kill(self) -> None:
            super().request_kill()
            killed.set()

    # A browser hung on navigation returns once it is killed.
    page.goto.side_effect = lambda *args, **kwargs: killed.wait(10)
    app.config["MCP_PNG_PREVIEW_TIMEOUT_SECONDS"] = 0.2
    with patch.object(png_capture, "CaptureHandle", Handle):
        view = look_at_placement(
            SALES, None, "chart", outline=True, image=False, dark=False
        )

    assert killed.is_set()
    assert view.unavailable is not None
    assert "took too long" in view.unavailable
    deadline = time.monotonic() + 5
    while png_capture.admission._active and time.monotonic() < deadline:
        time.sleep(0.01)
    assert png_capture.admission._active == 0


def test_browser_errors_never_carry_the_draft_token_out(
    page: Page, caplog: pytest.LogCaptureFixture
) -> None:
    draft: Any = SimpleNamespace(token="tok-secret")  # noqa: S106
    page.goto.side_effect = RuntimeError(
        "page.goto: net::ERR_CONNECTION_REFUSED at "
        "http://superset:8088/canvas/sales/#draft=tok-secret"
    )

    view = look_at_placement(
        SALES, draft, "chart", outline=True, image=False, dark=False
    )

    assert view.unavailable is not None
    assert "WEBDRIVER_BASEURL" in view.unavailable
    assert "tok-secret" not in view.unavailable
    assert "tok-secret" not in caplog.text


def test_what_the_page_showed_joins_the_answer() -> None:
    result: dict[str, Any] = {"warnings": ["The widget's query returned no rows"]}
    checks = [{"kind": "empty", "message": "A drawing is blank."}]

    image = describe_view(
        result,
        PageView(outline=OUTLINE, checks=checks, image=PNG.getvalue()),
        filtered=True,
    )

    assert image is not None
    assert base64.b64decode(image) == PNG.getvalue()
    assert result == {
        "warnings": ["The widget's query returned no rows", OWN_FILTERS],
        "rendered": True,
        "outline": OUTLINE,
        "checks": checks,
        "image": "attached, 320x180 PNG",
    }


def test_a_page_not_seen_is_never_reported_as_seen() -> None:
    result: dict[str, Any] = {}

    image = describe_view(
        result, PageView(unavailable="Not checked in the canvas page"), filtered=True
    )

    assert image is None
    assert result == {
        "warnings": ["Not checked in the canvas page"],
        "rendered": False,
    }

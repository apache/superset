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

import atexit
import io
import struct
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from importlib import reload
from typing import Any
from unittest.mock import ANY, MagicMock, patch
from uuid import UUID

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from PIL import Image, ImageDraw

from superset.utils import screenshot_utils, webdriver
from superset.utils.report_execution import (
    ReportArtifactKind,
    ReportExecutionContext,
    ReportExecutionDeadline,
)
from superset.utils.screenshot_utils import (
    BrowserCrashedError,
    CHART_HOLDERS_MOUNTED_JS,
    REPORT_CAPTURE_READINESS_STABILITY_MS,
    REPORT_LAYOUT_READY_JS,
    ScreenshotBlankCaptureError,
    ScreenshotCaptureReadinessChangedError,
    ScreenshotTaskBudgetExceededError,
    validate_report_screenshot,
)
from superset.utils.webdriver import (
    _PlaywrightBrowserManager,
    check_playwright_availability,
    PLAYWRIGHT_AVAILABLE,
    PLAYWRIGHT_INSTALL_MESSAGE,
    PlaywrightError,
    WebDriverPlaywright,
)


@contextmanager
def _playwright_unavailable() -> Iterator[None]:
    """Reload the Playwright-dependent modules as if it were not installed.

    Reloading rebinds every class in a module, and a second reload would create
    yet another set, so the original namespaces are put back on exit. That keeps
    the names other tests imported identical to the ones in the modules.
    """
    # screenshot_utils goes first: webdriver imports its fallback exceptions.
    modules = (screenshot_utils, webdriver)
    namespaces = [dict(vars(module)) for module in modules]
    try:
        with patch.dict("sys.modules", {"playwright.sync_api": None}):
            for module in modules:
                reload(module)
        yield
    finally:
        # Reloading webdriver registers an exit handler for its new manager. If
        # the reload failed before that, the manager is still the original one.
        manager = webdriver._browser_manager
        if manager is not namespaces[1]["_browser_manager"]:
            atexit.unregister(manager._cleanup_at_exit)
        for module, namespace in zip(modules, namespaces, strict=True):
            vars(module).clear()
            vars(module).update(namespace)


def _report_context(
    *,
    dashboard_id: int | None = 805,
    chart_id: int | None = None,
    expected_chart_count: int = 52,
) -> ReportExecutionContext:
    """Return a deterministic scheduled-report context."""

    return ReportExecutionContext(
        execution_id=UUID("084e7ee6-5557-4ecd-9632-b7f39c9ec524"),
        report_schedule_id=11,
        dashboard_id=dashboard_id,
        chart_id=chart_id,
        expected_chart_count=expected_chart_count,
        deadline=ReportExecutionDeadline(
            total_seconds=900,
            started_at=0,
            _clock=lambda: 0,
        ),
        capture_reserve_seconds=60,
        delivery_reserve_seconds=120,
        cleanup_reserve_seconds=30,
    )


def _png(color: str) -> bytes:
    image = Image.new("RGB", (100, 100), color)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


@pytest.fixture()
def mock_app():
    """Mock Flask app with webdriver configuration."""
    app = MagicMock()
    app.config = {
        "WEBDRIVER_OPTION_ARGS": [],
        "SCREENSHOT_LOCATE_WAIT": 10,
        "SCREENSHOT_LOAD_WAIT": 10,
    }
    return app


def test_non_timeout_navigation_error_propagates_without_logging_url(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Navigation errors bypass the post-navigation screenshot error logger."""
    manager = MagicMock()
    context = manager.get_browser.return_value.new_context.return_value
    page = context.new_page.return_value
    url = "https://fixture:synthetic@host.invalid/?token=example#fragment"
    error = PlaywrightError(f"Page.goto failed navigating to {url}")
    page.goto.side_effect = error
    driver = WebDriverPlaywright("", (80, 60), browser_manager=manager)

    with (
        patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True),
        patch("superset.utils.webdriver.logger") as logger,
        pytest.raises(PlaywrightError) as caught,
    ):
        driver.get_screenshot(url, "chart-container")

    assert caught.value is error
    page.goto.assert_called_once()
    page.locator.assert_not_called()
    context.close.assert_called_once()
    logger.exception.assert_not_called()
    assert url not in caplog.text


class TestPlaywrightAvailabilityCheck:
    """Test comprehensive Playwright availability checking."""

    @patch("superset.utils.webdriver.sync_playwright", None)
    def test_check_playwright_availability_returns_false_when_module_not_available(
        self,
    ):
        """Test check_playwright_availability returns False when no module."""
        result = check_playwright_availability()
        assert result is False

    @patch("superset.utils.webdriver.sync_playwright")
    @patch("superset.utils.webdriver.logger")
    def test_check_playwright_availability_returns_true_when_module_importable(
        self, mock_logger, mock_sync_playwright
    ):
        """Test check_playwright_availability returns True when module is importable."""
        result = check_playwright_availability()
        assert result is True
        # Only checks sync_playwright is not None — never launches browser
        mock_sync_playwright.assert_not_called()


class TestStandardScreenshotValidation:
    def test_blank_capture_retries_then_accepts_content(self):
        page = MagicMock()
        element = MagicMock()
        valid = Image.new("RGB", (100, 100), "white")
        for x in range(20, 80):
            for y in range(20, 80):
                valid.putpixel((x, y), (50, 50, 50))
        output = io.BytesIO()
        valid.save(output, format="PNG")
        page.screenshot.side_effect = [_png("white"), output.getvalue()]

        result = WebDriverPlaywright._get_validated_screenshot(
            page,
            element,
            "standalone",
            "execution_id=test",
            _report_context(),
        )

        assert result == output.getvalue()
        assert page.screenshot.call_count == 2
        page.bring_to_front.assert_called_once_with()
        assert any(
            call.args == ("() => window.__supersetRepaintComplete === true",)
            and call.kwargs == {"timeout": 5000}
            for call in page.wait_for_function.call_args_list
        )
        stable_calls = [
            call
            for call in page.wait_for_function.call_args_list
            if "__supersetCaptureReadiness" in call.args[0]
        ]
        assert len(stable_calls) == 2

    def test_readiness_change_aborts_before_standard_capture(self):
        from superset.utils.webdriver import PlaywrightTimeout

        page = MagicMock()
        element = MagicMock()
        page.wait_for_function.side_effect = PlaywrightTimeout("spinner returned")

        with pytest.raises(PlaywrightTimeout, match="spinner returned"):
            WebDriverPlaywright._get_validated_screenshot(
                page,
                element,
                "standalone",
                "execution_id=test",
                _report_context(),
            )

        page.screenshot.assert_not_called()

    @pytest.mark.parametrize("color", ["white", "navy", "#1b1b2e", "gray", "lightblue"])
    def test_repeated_blank_capture_fails_closed(self, color):
        page = MagicMock()
        element = MagicMock()
        page.screenshot.return_value = _png(color)
        report_context = _report_context()

        with pytest.raises(
            ScreenshotBlankCaptureError,
            match="blank standard screenshot after 3 attempts",
        ):
            WebDriverPlaywright._get_validated_screenshot(
                page,
                element,
                "standalone",
                "execution_id=test",
                report_context,
            )

        assert page.screenshot.call_count == 3
        assert report_context.capture_rejection_reasons == ("blank_standard",)

    def test_blank_empty_state_capture_is_allowed(self):
        page = MagicMock()
        element = MagicMock()
        page.screenshot.return_value = _png("white")
        page.evaluate.return_value = False
        context = _report_context()

        result = WebDriverPlaywright._get_validated_screenshot(
            page,
            element,
            "standalone",
            "execution_id=test",
            context,
        )

        assert result == _png("white")
        assert context.artifact_was_validated(
            result,
            ReportArtifactKind.SCREENSHOT,
        )
        page.screenshot.assert_called_once()
        page.bring_to_front.assert_not_called()

    @pytest.mark.parametrize("element_name", ["standalone", "chart-container"])
    def test_terminal_blank_capture_rejects_invalid_png_checksum(self, element_name):
        screenshot = bytearray(_png("white"))
        offset = 8
        while offset < len(screenshot):
            size = struct.unpack(">I", screenshot[offset : offset + 4])[0]
            if screenshot[offset + 4 : offset + 8] == b"IDAT":
                screenshot[offset + 8 + size] ^= 1
                break
            offset += size + 12
        else:
            pytest.fail("PNG contains no IDAT chunk")
        corrupt = bytes(screenshot)
        page, element = MagicMock(), MagicMock()
        page.screenshot.return_value = corrupt
        element.screenshot.return_value = corrupt
        page.evaluate.return_value = False
        context = _report_context()

        with pytest.raises(ScreenshotBlankCaptureError):
            WebDriverPlaywright._get_validated_screenshot(
                page,
                element,
                element_name,
                "execution_id=test",
                context,
            )
        assert context.capture_rejection_reasons == ("invalid_image",)
        assert not context.artifact_was_validated(
            corrupt, ReportArtifactKind.SCREENSHOT
        )
        with pytest.raises(ScreenshotBlankCaptureError):
            validate_report_screenshot(corrupt, context)

    def test_repaint_timeout_is_bounded_and_retry_continues(self):
        from superset.utils.webdriver import PlaywrightTimeout

        page = MagicMock()
        element = MagicMock()
        valid = Image.new("RGB", (100, 100), "white")
        ImageDraw.Draw(valid).rectangle((20, 20, 80, 80), fill="black")
        output = io.BytesIO()
        valid.save(output, format="PNG")
        page.screenshot.side_effect = [_png("white"), output.getvalue()]
        page.evaluate.return_value = True

        def wait_for_function(script, *_args, **_kwargs):
            if "__supersetRepaintComplete" in script:
                raise PlaywrightTimeout("stalled repaint")
            return None

        page.wait_for_function.side_effect = wait_for_function

        result = WebDriverPlaywright._get_validated_screenshot(
            page,
            element,
            "standalone",
            "execution_id=test",
            _report_context(),
        )

        assert result == output.getvalue()
        assert any(
            call.args == ("() => window.__supersetRepaintComplete === true",)
            and call.kwargs == {"timeout": 5000}
            for call in page.wait_for_function.call_args_list
        )

    def test_repaint_preserves_celery_soft_timeout(self):
        page = MagicMock()
        element = MagicMock()
        page.screenshot.return_value = _png("white")
        page.evaluate.return_value = True
        page.wait_for_function.side_effect = SoftTimeLimitExceeded()

        with pytest.raises(SoftTimeLimitExceeded):
            WebDriverPlaywright._get_validated_screenshot(
                page,
                element,
                "standalone",
                "execution_id=test",
                _report_context(),
            )

    def test_non_report_capture_preserves_existing_behavior(self):
        page = MagicMock()
        element = MagicMock()
        page.screenshot.return_value = _png("white")

        result = WebDriverPlaywright._get_validated_screenshot(
            page,
            element,
            "standalone",
            None,
            None,
        )

        assert result == _png("white")
        page.screenshot.assert_called_once_with(full_page=True)

    def test_api_capture_rejects_blank_rendered_content(self):
        page = MagicMock()
        element = MagicMock()
        page.screenshot.return_value = _png("white")
        page.evaluate.return_value = True

        with pytest.raises(
            ScreenshotBlankCaptureError,
            match="blank standard screenshot after 3 attempts",
        ):
            WebDriverPlaywright._get_validated_screenshot(
                page,
                element,
                "standalone",
                "cache_key=test",
                None,
                validate_rendered_content=True,
                require_complete_capture=True,
                load_wait_seconds=5,
            )

        assert page.screenshot.call_count == 3

    def test_api_capture_fails_closed_when_content_probe_errors(self):
        from superset.utils.webdriver import PlaywrightError

        page = MagicMock()
        element = MagicMock()
        page.screenshot.return_value = _png("white")
        page.evaluate.side_effect = [
            True,
            PlaywrightError("content probe failed"),
        ]

        with pytest.raises(PlaywrightError, match="content probe failed"):
            WebDriverPlaywright._get_validated_screenshot(
                page,
                element,
                "standalone",
                "cache_key=test",
                None,
                validate_rendered_content=True,
                require_complete_capture=True,
                load_wait_seconds=5,
            )

        page.screenshot.assert_called_once()

    @pytest.mark.parametrize("report_context", [None, _report_context()])
    def test_browser_crash_during_content_check_is_reported_as_crash(
        self, report_context
    ):
        page = MagicMock()
        element = MagicMock()
        page.screenshot.return_value = _png("white")
        crash = PlaywrightError("Page.evaluate: Target crashed \nCall log:\n  - x")
        page.evaluate.side_effect = crash

        with pytest.raises(
            BrowserCrashedError, match="while checking the rendered content"
        ) as ei:
            WebDriverPlaywright._get_validated_screenshot(
                page,
                element,
                "standalone",
                "execution_id=test",
                report_context,
                validate_rendered_content=True,
            )

        assert "Call log" not in str(ei.value)
        assert ei.value.__cause__ is crash

    def test_non_crash_content_check_error_still_reports_blank_capture(self):
        page = MagicMock()
        element = MagicMock()
        page.screenshot.return_value = _png("white")
        page.evaluate.side_effect = PlaywrightError("content probe failed")

        report_context = _report_context()
        with pytest.raises(
            ScreenshotBlankCaptureError,
            match="Unable to establish capture content state",
        ):
            WebDriverPlaywright._get_validated_screenshot(
                page,
                element,
                "standalone",
                "execution_id=test",
                report_context,
            )

        assert report_context.capture_rejection_reasons == ("content_state_unknown",)

    def test_api_capture_discards_chart_that_returns_to_loading(self):
        page = MagicMock()
        element = MagicMock()
        page.screenshot.return_value = _png("black")
        page.evaluate.return_value = False

        with pytest.raises(ScreenshotCaptureReadinessChangedError):
            WebDriverPlaywright._get_validated_screenshot(
                page,
                element,
                "standalone",
                "cache_key=test",
                None,
                validate_rendered_content=True,
                require_complete_capture=True,
                load_wait_seconds=5,
            )

        assert page.screenshot.call_count == 3

    def test_api_capture_retries_share_one_timeout_budget(self):
        page = MagicMock()
        element = MagicMock()
        page.screenshot.return_value = _png("black")
        page.evaluate.return_value = False

        with (
            patch(
                "superset.utils.webdriver.time.monotonic",
                side_effect=[
                    100.0,
                    100.0,
                    100.1,
                    100.2,
                    102.0,
                    103.0,
                    103.1,
                    103.2,
                    105.0,
                    105.1,
                ],
            ),
            pytest.raises(ScreenshotTaskBudgetExceededError, match="budget exhausted"),
        ):
            WebDriverPlaywright._get_validated_screenshot(
                page,
                element,
                "standalone",
                "cache_key=test",
                None,
                validate_rendered_content=True,
                require_complete_capture=True,
                load_wait_seconds=3,
                capture_wait_seconds=2,
            )

        stability_timeouts = [
            call.kwargs["timeout"]
            for call in page.wait_for_function.call_args_list
            if "stabilityMs" in call.kwargs.get("arg", {})
        ]
        assert stability_timeouts == [3000.0, 2000.0]
        assert page.screenshot.call_count == 2

    def test_api_capture_reserves_time_after_slow_stability(self):
        page = MagicMock()
        element = MagicMock()
        valid = Image.new("RGB", (100, 100), "white")
        ImageDraw.Draw(valid).rectangle((20, 20, 80, 80), fill="black")
        output = io.BytesIO()
        valid.save(output, format="PNG")
        page.screenshot.return_value = output.getvalue()
        page.evaluate.return_value = True

        with patch(
            "superset.utils.webdriver.time.monotonic",
            side_effect=[100.0, 102.9, 103.1, 103.1, 104.0],
        ):
            result = WebDriverPlaywright._get_validated_screenshot(
                page,
                element,
                "standalone",
                "cache_key=test",
                None,
                validate_rendered_content=True,
                require_complete_capture=True,
                load_wait_seconds=3,
                capture_wait_seconds=2,
            )

        assert result == output.getvalue()
        page.screenshot.assert_called_once_with(
            full_page=True,
            timeout=pytest.approx(1900),
        )

    def test_api_capture_is_capped_by_existing_task_deadline(self):
        page = MagicMock()
        element = MagicMock()
        valid = Image.new("RGB", (100, 100), "white")
        ImageDraw.Draw(valid).rectangle((20, 20, 80, 80), fill="black")
        output = io.BytesIO()
        valid.save(output, format="PNG")
        page.screenshot.return_value = output.getvalue()
        page.evaluate.return_value = True

        with patch("superset.utils.webdriver.time.monotonic", return_value=103.0):
            result = WebDriverPlaywright._get_validated_screenshot(
                page,
                element,
                "standalone",
                "cache_key=test",
                None,
                validate_rendered_content=True,
                require_complete_capture=True,
                load_wait_seconds=60,
                capture_wait_seconds=60,
                task_deadline=104.0,
            )

        assert result == output.getvalue()
        stability_call = next(
            call
            for call in page.wait_for_function.call_args_list
            if "stabilityMs" in call.kwargs.get("arg", {})
        )
        assert stability_call.kwargs["timeout"] == pytest.approx(1000)
        page.screenshot.assert_called_once_with(
            full_page=True,
            timeout=pytest.approx(1000),
        )


class TestWebDriverPlaywrightFallback:
    """Test WebDriverPlaywright fallback behavior when unavailable."""

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", False)
    @patch("superset.utils.webdriver.logger")
    def test_get_screenshot_raises_when_unavailable(self, mock_logger, mock_app):
        """Test get_screenshot raises RuntimeError when Playwright is unavailable."""
        mock_user = MagicMock()
        mock_user.username = "test_user"

        driver = WebDriverPlaywright("chrome")
        with pytest.raises(RuntimeError, match="Playwright is required"):
            driver.get_screenshot("http://example.com", "test-element", mock_user)

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_get_screenshot_surfaces_the_browser_launch_error(
        self, mock_app, mock_browser_manager
    ):
        """Chromium is installed but refuses to start, here because the worker
        runs as root without --no-sandbox. Every launch failure used to be
        reported as a missing dependency, sending operators after a reinstall
        that fixes nothing, so Playwright's own error is passed through instead
        (#44244). A missing browser binary takes the same path: Playwright names
        the expected path and the install command in its message, which is more
        than Superset can say about it."""
        mock_app.config = {
            "WEBDRIVER_OPTION_ARGS": [],
            "SCREENSHOT_LOCATE_WAIT": 10,
            "SCREENSHOT_LOAD_WAIT": 10,
        }
        mock_browser_manager.get_browser.side_effect = PlaywrightError(
            "BrowserType.launch: Running as root without --no-sandbox is not supported."
        )

        driver = WebDriverPlaywright("chrome")
        with pytest.raises(RuntimeError) as excinfo:
            driver.get_screenshot("http://example.com", "test-element")

        message = str(excinfo.value)
        assert "Running as root without --no-sandbox" in message
        assert PLAYWRIGHT_INSTALL_MESSAGE not in message

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_get_screenshot_works_when_available(self, mock_app, mock_browser_manager):
        """Test WebDriverPlaywright.get_screenshot works when Playwright available."""
        # Setup mocks
        mock_user = MagicMock()
        mock_user.username = "test_user"

        mock_app.config = {
            "WEBDRIVER_OPTION_ARGS": [],
            "WEBDRIVER_WINDOW": {"pixel_density": 1},
            "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
            "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
            "SCREENSHOT_SELENIUM_HEADSTART": 5,
            "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 1,
            "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": False,
            "SCREENSHOT_TILED_ENABLED": False,
            "SCREENSHOT_LOCATE_WAIT": 10,
            "SCREENSHOT_LOAD_WAIT": 10,
        }

        # Setup playwright mocks
        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_element = MagicMock()

        mock_browser_manager.get_browser.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page
        mock_page.locator.return_value = mock_element
        mock_element.screenshot.return_value = b"fake_screenshot"

        # Mock the auth method
        with patch.object(WebDriverPlaywright, "auth") as mock_auth:
            mock_auth.return_value = mock_context

            driver = WebDriverPlaywright("chrome")
            result = driver.get_screenshot(
                "http://example.com", "test-element", mock_user
            )

        assert result == b"fake_screenshot"
        mock_page.goto.assert_called_once_with(
            "http://example.com", wait_until="networkidle"
        )

    @pytest.mark.parametrize(
        ("element_name", "expected_order"),
        [
            # Dashboards never run the table-clip pass.
            ("standalone", ["expand", "expand", "capture"]),
            (
                "chart-container",
                ["expand", "table_clip", "expand", "table_clip", "capture"],
            ),
        ],
    )
    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_get_screenshot_expands_scrollable_content_before_capture(
        self, mock_app, mock_browser_manager, element_name, expected_order
    ):
        """A dense table taller than its dashboard tile renders fully in the
        DOM but is visually clipped by a fixed height + internal scrollbar.
        `get_screenshot` must un-clip that content (ag-Grid print layout /
        CSS overflow reset, see EXPAND_SCROLLABLE_CONTENT_JS) before taking
        the screenshot, and must do so *before* the capture call so the
        expanded layout is what actually gets captured (#38090). It runs
        twice: once before the tiling decision, and again after chart
        readiness confirms every ag-Grid has actually mounted its API
        (@aminghadersohi's review on #43979 -- the earlier call can miss a
        grid whose GridReady hasn't fired yet).

        The generic script runs for every capture target. The table-clip
        script runs only for a single-chart capture (`chart-container`), at
        both expansion points, and never for a dashboard (`standalone`)."""
        from superset.utils.screenshot_utils import (
            EXPAND_CHART_TABLE_CLIP_JS,
            expand_chart_table_max_pixels,
            EXPAND_SCROLLABLE_CONTENT_JS,
        )

        mock_user = MagicMock()
        mock_user.username = "test_user"

        mock_app.config = {
            "WEBDRIVER_OPTION_ARGS": [],
            "WEBDRIVER_WINDOW": {"pixel_density": 1},
            "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
            "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
            "SCREENSHOT_SELENIUM_HEADSTART": 0,
            "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 0,
            "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": False,
            "SCREENSHOT_TILED_ENABLED": False,
            "SCREENSHOT_LOCATE_WAIT": 10,
            "SCREENSHOT_LOAD_WAIT": 10,
        }

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_element = MagicMock()

        mock_browser_manager.get_browser.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page
        mock_page.locator.return_value = mock_element

        capture_order: list[str] = []

        def evaluate_side_effect(script, *args, **kwargs):
            if script == EXPAND_SCROLLABLE_CONTENT_JS:
                capture_order.append("expand")
                return None
            if script == EXPAND_CHART_TABLE_CLIP_JS:
                capture_order.append("table_clip")
                return None
            # FIND_CHART_HOLDER_STATES_JS (readiness diagnostics) expects an
            # iterable of holder states; every other call in this (non-tiled,
            # non-report) path is only ever logged, not branched on.
            return []

        mock_page.evaluate.side_effect = evaluate_side_effect

        def capture(**_kwargs):
            capture_order.append("capture")
            return b"fake_screenshot"

        mock_page.screenshot.side_effect = capture
        mock_element.screenshot.side_effect = capture

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            driver = WebDriverPlaywright("chrome")
            result = driver.get_screenshot(
                "http://example.com", element_name, mock_user
            )

        assert result == b"fake_screenshot"
        expand_calls = [
            call
            for call in mock_page.evaluate.call_args_list
            if call.args[0] == EXPAND_SCROLLABLE_CONTENT_JS
        ]
        assert len(expand_calls) == 2
        # A concrete millisecond budget is passed as the second arg (bounded
        # by the report deadline when one exists; a fixed default otherwise).
        assert all(isinstance(call.args[1], float) for call in expand_calls)
        # The table-clip script takes no wait budget -- it has nothing to poll
        # -- only the pixel budget at which the lift must stop.
        assert all(
            call.args[1:] == (expand_chart_table_max_pixels(),)
            for call in mock_page.evaluate.call_args_list
            if call.args[0] == EXPAND_CHART_TABLE_CLIP_JS
        )
        assert capture_order == expected_order

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.logger")
    def test_get_screenshot_handles_playwright_timeout(
        self, mock_logger: MagicMock, mock_browser_manager: MagicMock
    ) -> None:
        """Test WebDriverPlaywright handles PlaywrightTimeout gracefully."""
        from superset.utils.webdriver import PlaywrightTimeout

        mock_user = MagicMock()
        mock_user.username = "test_user"

        # Setup playwright mocks to raise timeout
        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()

        mock_browser_manager.get_browser.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page
        mock_page.goto.side_effect = PlaywrightTimeout("timeout")

        with patch("superset.utils.webdriver.app") as mock_app:
            mock_app.config = {
                "WEBDRIVER_OPTION_ARGS": [],
                "WEBDRIVER_WINDOW": {"pixel_density": 1},
                "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
                "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
                "SCREENSHOT_SELENIUM_HEADSTART": 5,
                "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 1,
                "SCREENSHOT_LOCATE_WAIT": 10,
                "SCREENSHOT_LOAD_WAIT": 10,
                "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": True,
                "SCREENSHOT_TILED_ENABLED": False,
            }

            with patch.object(WebDriverPlaywright, "auth") as mock_auth:
                mock_auth.return_value = mock_context

                driver = WebDriverPlaywright("chrome")
                result = driver.get_screenshot(
                    "http://example.com", "test-element", mock_user
                )

        # page.goto() timeout is caught and logged without aborting; execution
        # continues to the element waits, which succeed here, so a screenshot
        # is taken and returned (not None).
        assert result is not None
        mock_logger.exception.assert_not_called()
        mock_logger.warning.assert_any_call(
            "Web event %s not detected. Page %s might not have been fully loaded%s",
            "networkidle",
            "http://example.com",
            "",
        )


class TestWebDriverConstantsWithImportError:
    """Test module-level constants behavior with import errors."""

    def test_playwright_constants_defined_when_import_fails(self):
        """Test constants are properly defined even when Playwright import fails."""
        # These should be available even when playwright is not installed
        assert PLAYWRIGHT_INSTALL_MESSAGE is not None
        assert isinstance(PLAYWRIGHT_INSTALL_MESSAGE, str)

        # PLAYWRIGHT_AVAILABLE should be boolean regardless of installation
        assert isinstance(PLAYWRIGHT_AVAILABLE, bool)

    def test_dummy_classes_when_playwright_unavailable(self) -> None:
        """Test that dummy classes are defined when Playwright unavailable."""
        with _playwright_unavailable():
            assert webdriver.sync_playwright is None
            assert webdriver.PLAYWRIGHT_AVAILABLE is False
            assert webdriver.BrowserContext is Any
            assert webdriver.Locator is Any
            assert webdriver.Page is Any

    def test_fallback_exceptions_when_playwright_unavailable(self) -> None:
        """Test the fallback exceptions are shared with screenshot_utils."""
        with _playwright_unavailable():
            error = webdriver.PlaywrightError
            timeout = webdriver.PlaywrightTimeout

            # Defined by the fallback branch, not imported from Playwright.
            assert error.__module__ == screenshot_utils.__name__
            assert timeout.__module__ == screenshot_utils.__name__

            assert error is screenshot_utils.PlaywrightError
            assert timeout is screenshot_utils.PlaywrightTimeout

            # Same hierarchy as Playwright's own Error and TimeoutError.
            assert issubclass(error, Exception)
            assert issubclass(timeout, error)

            # Handlers in webdriver catch what screenshot_utils raises.
            with pytest.raises(error, match="page died"):
                raise screenshot_utils.BrowserCrashedError("page died")
            with pytest.raises(timeout, match="no holders"):
                raise screenshot_utils.ChartHoldersNeverMountedError("no holders")

    def test_modules_restored_after_playwright_unavailable(self) -> None:
        """Test the reload leaves nothing behind, even when a test fails."""
        modules = (screenshot_utils, webdriver)
        originals = [dict(vars(module)) for module in modules]

        def fail_while_reloaded() -> None:
            with _playwright_unavailable():
                assert webdriver.WebDriverPlaywright is not WebDriverPlaywright
                raise AssertionError("failed test")

        with (
            patch.object(atexit, "register") as register,
            patch.object(atexit, "unregister") as unregister,
            pytest.raises(AssertionError, match="failed test"),
        ):
            fail_while_reloaded()

        assert register.call_args_list
        assert unregister.call_args_list == register.call_args_list

        for module, original in zip(modules, originals, strict=True):
            restored = vars(module)
            assert restored.keys() == original.keys()
            assert all(restored[name] is value for name, value in original.items())
        assert webdriver.WebDriverPlaywright is WebDriverPlaywright


class TestWebDriverPlaywrightErrorHandling:
    """Test error handling in WebDriverPlaywright methods."""

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver.sync_playwright")
    @patch("superset.utils.webdriver.logger")
    def test_find_unexpected_errors_handles_playwright_error(
        self, mock_logger, mock_sync_playwright
    ):
        """Test find_unexpected_errors handles PlaywrightError gracefully."""
        from superset.utils.webdriver import PlaywrightError

        mock_page = MagicMock()
        mock_page.get_by_role.side_effect = PlaywrightError("Test error")

        result = WebDriverPlaywright.find_unexpected_errors(mock_page)

        assert result == []
        mock_logger.exception.assert_called_once_with(
            "Failed to capture unexpected errors%s", ""
        )

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver.logger")
    def test_expand_scrollable_content_swallows_playwright_error(self, mock_logger):
        """A failure while un-clipping scrollable content must not abort the
        screenshot -- a clipped-but-present capture beats none at all."""
        from superset.utils.webdriver import PlaywrightError

        mock_page = MagicMock()
        mock_page.evaluate.side_effect = PlaywrightError("boom")

        WebDriverPlaywright._expand_scrollable_content(
            mock_page, log_context="execution_id=abc-123"
        )

        mock_logger.warning.assert_called_once()
        warning_args = mock_logger.warning.call_args.args
        assert "Failed to expand scrollable chart content" in warning_args[0]
        assert warning_args[1] == " [execution_id=abc-123]"

    def test_expand_scrollable_content_defaults_wait_without_report_context(self):
        """Absent a report deadline to bound it against, the ag-Grid
        stabilization poll gets the fixed default ceiling."""
        from superset.utils.screenshot_utils import (
            EXPAND_SCROLLABLE_CONTENT_JS,
            EXPAND_SCROLLABLE_CONTENT_MAX_WAIT_SECONDS,
        )

        mock_page = MagicMock()

        WebDriverPlaywright._expand_scrollable_content(mock_page)

        mock_page.evaluate.assert_called_once_with(
            EXPAND_SCROLLABLE_CONTENT_JS,
            EXPAND_SCROLLABLE_CONTENT_MAX_WAIT_SECONDS * 1000,
        )

    def test_expand_scrollable_content_runs_table_clip_only_for_chart_container(
        self,
    ):
        """The table-clip script is gated on the capture target: a dashboard
        (`standalone`) or an unspecified target gets the generic script only."""
        from superset.utils.screenshot_utils import (
            EXPAND_CHART_TABLE_CLIP_JS,
            EXPAND_SCROLLABLE_CONTENT_JS,
        )

        for element_name in (None, "standalone"):
            mock_page = MagicMock()
            WebDriverPlaywright._expand_scrollable_content(
                mock_page, element_name=element_name
            )
            scripts = [call.args[0] for call in mock_page.evaluate.call_args_list]
            assert scripts == [EXPAND_SCROLLABLE_CONTENT_JS]

        mock_page = MagicMock()
        WebDriverPlaywright._expand_scrollable_content(
            mock_page, element_name="chart-container"
        )
        scripts = [call.args[0] for call in mock_page.evaluate.call_args_list]
        assert scripts == [EXPAND_SCROLLABLE_CONTENT_JS, EXPAND_CHART_TABLE_CLIP_JS]

    @patch("superset.utils.webdriver.logger")
    def test_expand_scrollable_content_failures_are_independent(self, mock_logger):
        """Neither script's failure aborts the screenshot or skips the other:
        a clipped-but-present capture beats none at all."""
        from superset.utils.screenshot_utils import (
            EXPAND_CHART_TABLE_CLIP_JS,
            EXPAND_SCROLLABLE_CONTENT_JS,
        )
        from superset.utils.webdriver import PlaywrightError

        for failing_script, warning in (
            (
                EXPAND_SCROLLABLE_CONTENT_JS,
                "Failed to expand scrollable chart content",
            ),
            (EXPAND_CHART_TABLE_CLIP_JS, "Failed to expand clipped table content"),
        ):
            mock_logger.reset_mock()
            mock_page = MagicMock()

            def evaluate(script, *_args, _failing=failing_script):
                if script == _failing:
                    raise PlaywrightError("boom")

            mock_page.evaluate.side_effect = evaluate

            WebDriverPlaywright._expand_scrollable_content(
                mock_page, element_name="chart-container"
            )

            assert mock_page.evaluate.call_count == 2
            mock_logger.warning.assert_called_once()
            assert warning in mock_logger.warning.call_args.args[0]

    def test_expand_scrollable_content_bounds_wait_to_report_deadline(self):
        """This step must respect the report's remaining budget like every
        other wait in the capture path, rather than an unconditional fixed
        sleep (Thread A / @aminghadersohi's review on #43979)."""
        mock_page = MagicMock()
        report_execution_context = _report_context()
        # Only 2s left for this phase after other phases' reserves.
        report_execution_context = replace(
            report_execution_context,
            deadline=replace(
                report_execution_context.deadline,
                total_seconds=2
                + report_execution_context.capture_reserve_seconds
                + report_execution_context.delivery_reserve_seconds
                + report_execution_context.cleanup_reserve_seconds,
                started_at=0,
                _clock=lambda: 0,
            ),
        )

        WebDriverPlaywright._expand_scrollable_content(
            mock_page, report_execution_context=report_execution_context
        )

        max_wait_ms = mock_page.evaluate.call_args.args[1]
        assert max_wait_ms == pytest.approx(2000)

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver.sync_playwright")
    @patch("superset.utils.webdriver.logger")
    def test_find_unexpected_errors_processes_alerts(
        self, mock_logger, mock_sync_playwright
    ):
        """Test find_unexpected_errors processes alert elements correctly."""
        mock_page = MagicMock()
        mock_alert_div = MagicMock()
        mock_button = MagicMock()
        mock_modal_content = MagicMock()
        mock_modal_body = MagicMock()
        mock_close_button = MagicMock()

        # Setup the mock chain
        mock_page.get_by_role.return_value.all.return_value = [mock_alert_div]
        mock_alert_div.get_by_role.return_value = mock_button
        mock_page.locator.side_effect = [
            mock_modal_content,
            mock_modal_body,
            mock_close_button,
            mock_modal_content,
        ]
        mock_modal_body.text_content.return_value = "Error message"
        mock_modal_body.inner_html.return_value = "Error message"

        result = WebDriverPlaywright.find_unexpected_errors(mock_page)

        assert result == ["Error message"]
        mock_button.click.assert_called_once()
        mock_close_button.click.assert_called_once()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_uses_wait_for_function_to_detect_spinners(
        self, mock_app, mock_browser_manager
    ):
        """wait_for_function polls for chart-holder readiness, not snapshotting."""
        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_app.config = {
            "WEBDRIVER_OPTION_ARGS": [],
            "WEBDRIVER_WINDOW": {"pixel_density": 1},
            "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
            "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
            "SCREENSHOT_SELENIUM_HEADSTART": 0,
            "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 0,
            "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": False,
            "SCREENSHOT_TILED_ENABLED": False,
            "SCREENSHOT_LOCATE_WAIT": 10,
            "SCREENSHOT_LOAD_WAIT": 60,
        }

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_element = MagicMock()

        mock_browser_manager.get_browser.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page
        mock_page.locator.return_value = mock_element
        mock_element.screenshot.return_value = b"screenshot"

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            driver = WebDriverPlaywright("chrome")
            driver.get_screenshot("http://example.com", "test-element", mock_user)

        mock_page.wait_for_function.assert_called_once()
        call_args, call_kwargs = mock_page.wait_for_function.call_args
        js = call_args[0]
        # The old absence-of-`.loading` predicate passed vacuously when a
        # chart holder hadn't mounted anything yet; the fix requires a
        # positive terminal-state check instead (same predicate as the tiled
        # path, #42119).
        assert "dashboard-component-chart-holder" in js
        assert ".slice_container" in js
        assert "data-test" not in js
        assert call_kwargs["timeout"] == 60 * 1000
        # Guard against reintroducing the old snapshot-based approach
        loading_locator_calls = [
            c for c in mock_page.locator.call_args_list if c.args == (".loading",)
        ]
        assert loading_locator_calls == []

    @pytest.mark.parametrize(
        "option_args, ignore_https_errors",
        [([], False), (["--ignore-certificate-errors"], True)],
    )
    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_context_skips_certificate_checks_with_the_chromium_flag(
        self,
        mock_app: MagicMock,
        mock_browser_manager: MagicMock,
        option_args: list[str],
        ignore_https_errors: bool,
    ) -> None:
        """Requests the context sends itself (``route.fetch``) skip certificate
        checks exactly when Chromium is told to."""
        mock_app.config = {
            "WEBDRIVER_OPTION_ARGS": option_args,
            "WEBDRIVER_WINDOW": {"pixel_density": 1},
            "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
            "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
            "SCREENSHOT_SELENIUM_HEADSTART": 0,
            "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 0,
            "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": False,
            "SCREENSHOT_TILED_ENABLED": False,
            "SCREENSHOT_LOCATE_WAIT": 10,
            "SCREENSHOT_LOAD_WAIT": 60,
        }
        mock_browser = MagicMock()
        mock_browser_manager.get_browser.return_value = mock_browser
        mock_context = mock_browser.new_context.return_value
        mock_context.new_page.return_value.locator.return_value.screenshot.return_value = b"x"  # noqa: E501

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            WebDriverPlaywright("chrome").get_screenshot(
                "http://example.com", "test-element", MagicMock()
            )

        assert (
            mock_browser.new_context.call_args.kwargs["ignore_https_errors"]
            is ignore_https_errors
        )

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.logger")
    @patch("superset.utils.webdriver.app")
    def test_spinner_timeout_logs_warning_and_raises(
        self, mock_app, mock_logger, mock_browser_manager
    ):
        """Readiness timeout is logged as a warning, with per-chart diagnostics,
        and re-raised rather than silently capturing."""
        from superset.utils.webdriver import PlaywrightTimeout

        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_app.config = {
            "WEBDRIVER_OPTION_ARGS": [],
            "WEBDRIVER_WINDOW": {"pixel_density": 1},
            "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
            "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
            "SCREENSHOT_SELENIUM_HEADSTART": 0,
            "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 0,
            "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": False,
            "SCREENSHOT_TILED_ENABLED": False,
            "SCREENSHOT_LOCATE_WAIT": 10,
            "SCREENSHOT_LOAD_WAIT": 60,
        }

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_element = MagicMock()

        mock_browser_manager.get_browser.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page
        mock_page.locator.return_value = mock_element

        timeout = PlaywrightTimeout("Timeout exceeded")
        mock_page.wait_for_function.side_effect = timeout
        mock_page.evaluate.return_value = [
            {"chartId": "42", "state": "nothing_mounted"}
        ]

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            driver = WebDriverPlaywright("chrome")
            with pytest.raises(PlaywrightTimeout) as exc_info:
                driver.get_screenshot("http://example.com", "test-element", mock_user)

        assert exc_info.value is timeout
        mock_logger.error.assert_not_called()
        warning_call = mock_logger.warning.call_args
        assert "terminal_reason=readiness_timeout" in warning_call.args[0]
        assert warning_call.args[1] == "http://example.com"
        assert warning_call.args[3] == 1  # mounted holders
        assert warning_call.args[4] == 0  # ready holders
        message = warning_call.args[0] % warning_call.args[1:]
        assert "effective_wait_seconds=60.00" in message
        assert (
            "unready_holder_states=[{'chartId': '42', 'state': 'nothing_mounted'}]"
            in message
        )

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.logger")
    def test_get_screenshot_raises_on_element_wait_timeout(
        self, mock_logger, mock_browser_manager
    ):
        """Test that PlaywrightTimeout propagates when waiting for page elements."""
        from superset.utils.webdriver import PlaywrightTimeout

        mock_user = MagicMock()
        mock_user.username = "test_user"

        # Setup mocks
        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_element = MagicMock()

        mock_browser_manager.get_browser.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        # Keep a reference to the exact instance so we can verify identity below.
        timeout = PlaywrightTimeout("Timeout exceeded")
        mock_page.locator.return_value = mock_element
        mock_element.wait_for.side_effect = timeout

        with patch("superset.utils.webdriver.app") as mock_app:
            mock_app.config = {
                "WEBDRIVER_OPTION_ARGS": [],
                "WEBDRIVER_WINDOW": {"pixel_density": 1},
                "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
                "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
                "SCREENSHOT_SELENIUM_HEADSTART": 5,
                "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 1,
                "SCREENSHOT_LOCATE_WAIT": 10,
                "SCREENSHOT_LOAD_WAIT": 10,
                "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": True,
                "SCREENSHOT_TILED_ENABLED": False,
            }

            with patch.object(WebDriverPlaywright, "auth") as mock_auth:
                mock_auth.return_value = mock_context

                driver = WebDriverPlaywright("chrome")
                with pytest.raises(PlaywrightTimeout) as exc_info:
                    driver.get_screenshot(
                        "http://example.com", "test-element", mock_user
                    )

        # The exact injected instance must propagate.
        assert exc_info.value is timeout
        mock_logger.exception.assert_any_call(
            "Timed out requesting url %s%s", "http://example.com", ""
        )

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.logger")
    def test_missing_element_for_dashboard_height_falls_back_without_crashing(
        self, mock_logger, mock_browser_manager
    ):
        """Missing dashboard element should not crash height evaluation."""
        mock_user = MagicMock()
        mock_user.username = "test_user"

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_element = MagicMock()
        mock_chart_container = MagicMock()

        mock_browser_manager.get_browser.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        def locator_side_effect(selector):
            if selector == ".dashboard":
                return mock_element
            if selector == ".chart-container":
                locator = MagicMock()
                locator.all.return_value = [mock_chart_container]
                return locator
            if selector == ".loading":
                locator = MagicMock()
                locator.all.return_value = []
                return locator
            return MagicMock()

        mock_page.locator.side_effect = locator_side_effect
        mock_element.wait_for.return_value = None
        mock_element.screenshot.return_value = b"fake_screenshot"
        mock_chart_container.wait_for.return_value = None
        mock_page.wait_for_timeout.return_value = None

        def evaluate_side_effect(script, *_args):
            if script == 'document.querySelectorAll(".chart-container").length':
                return 1
            if "const target = document.querySelector" in script:
                return 0
            if "dashboard-component-chart-holder" in script:
                return []
            return None

        mock_page.evaluate.side_effect = evaluate_side_effect

        with patch("superset.utils.webdriver.app") as mock_app:
            mock_app.config = {
                "WEBDRIVER_OPTION_ARGS": [],
                "WEBDRIVER_WINDOW": {"pixel_density": 1},
                "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
                "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
                "SCREENSHOT_SELENIUM_HEADSTART": 5,
                "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 1,
                "SCREENSHOT_LOCATE_WAIT": 10,
                "SCREENSHOT_LOAD_WAIT": 10,
                "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": False,
                "SCREENSHOT_TILED_ENABLED": True,
                "SCREENSHOT_TILED_CHART_THRESHOLD": 20,
                "SCREENSHOT_TILED_HEIGHT_THRESHOLD": 5000,
                "SCREENSHOT_TILED_VIEWPORT_HEIGHT": 600,
            }

            with patch.object(WebDriverPlaywright, "auth") as mock_auth:
                mock_auth.return_value = mock_context

                driver = WebDriverPlaywright("chrome")
                result = driver.get_screenshot(
                    "http://example.com", "dashboard", mock_user
                )

        assert result == b"fake_screenshot"
        # chart_count (1) is well below the tiling threshold (20), so this is
        # the benign/expected case and must not be logged as a WARNING.
        mock_logger.debug.assert_any_call(
            "Could not determine dashboard height for element %s "
            "at url %s (%s chart containers found); %s%s",
            "dashboard",
            "http://example.com",
            1,
            "falling back to standard screenshot behavior",
            "",
        )
        assert not any(
            call.args and "Could not determine dashboard height" in call.args[0]
            for call in mock_logger.warning.call_args_list
        )

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.logger")
    @patch("superset.utils.webdriver.take_tiled_screenshot")
    def test_unknown_height_does_not_veto_tiling_for_large_dashboard(
        self, mock_take_tiled, mock_logger, mock_browser_manager
    ):
        """
        A large dashboard (by chart_count) whose height can't be measured
        must still attempt tiling instead of being silently downgraded to a
        standard screenshot, since below-the-fold charts may not have
        rendered without the scroll-driven tiling pass.
        """
        mock_user = MagicMock()
        mock_user.username = "test_user"

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_element = MagicMock()
        mock_chart_container = MagicMock()

        mock_browser_manager.get_browser.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        def locator_side_effect(selector):
            if selector == ".chart-container":
                locator = MagicMock()
                locator.all.return_value = [mock_chart_container]
                return locator
            return mock_element

        mock_page.locator.side_effect = locator_side_effect
        mock_element.wait_for.return_value = None
        mock_chart_container.wait_for.return_value = None
        mock_page.wait_for_timeout.return_value = None
        mock_take_tiled.return_value = b"tiled_screenshot"

        def evaluate_side_effect(script, *_args):
            if script == 'document.querySelectorAll(".chart-container").length':
                return 25  # chart_count >= threshold
            if "const target = document.querySelector" in script:
                return 0  # height could not be determined
            return None

        mock_page.evaluate.side_effect = evaluate_side_effect

        with patch("superset.utils.webdriver.app") as mock_app:
            mock_app.config = {
                "WEBDRIVER_OPTION_ARGS": [],
                "WEBDRIVER_WINDOW": {"pixel_density": 1},
                "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
                "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
                "SCREENSHOT_SELENIUM_HEADSTART": 5,
                "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 1,
                "SCREENSHOT_LOCATE_WAIT": 10,
                "SCREENSHOT_LOAD_WAIT": 10,
                "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": False,
                "SCREENSHOT_TILED_ENABLED": True,
                "SCREENSHOT_TILED_CHART_THRESHOLD": 20,
                "SCREENSHOT_TILED_HEIGHT_THRESHOLD": 5000,
                "SCREENSHOT_TILED_VIEWPORT_HEIGHT": 600,
            }

            with patch.object(WebDriverPlaywright, "auth") as mock_auth:
                mock_auth.return_value = mock_context

                driver = WebDriverPlaywright("chrome")
                result = driver.get_screenshot(
                    "http://example.com", "dashboard", mock_user
                )

        assert result == b"tiled_screenshot"
        mock_take_tiled.assert_called_once()
        mock_logger.warning.assert_any_call(
            "Could not determine dashboard height for element %s "
            "at url %s (%s chart containers found); %s%s",
            "dashboard",
            "http://example.com",
            25,
            "attempting tiled screenshot anyway",
            "",
        )

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.take_tiled_screenshot")
    def test_large_report_dashboard_tiles_even_when_measured_height_is_short(
        self, mock_take_tiled, mock_browser_manager
    ):
        """Regression: the GOOD (full) report path is the tiled one; BAD
        (blank/partial) runs mis-route a large dashboard to the single-shot
        non-tiled capture because ``scrollHeight`` is measured while charts are
        still virtualized/collapsed (<= one tile). A scheduled report whose
        dashboard is large by chart count must take the tiled path regardless
        of that stale height measurement, so every region is scrolled into
        view and waited on instead of captured as a windowed partial.
        """
        mock_user = MagicMock()
        mock_user.username = "test_user"

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_element = MagicMock()
        mock_chart_container = MagicMock()

        mock_browser_manager.get_browser.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        def locator_side_effect(selector):
            if selector == ".chart-container":
                locator = MagicMock()
                locator.all.return_value = [mock_chart_container]
                return locator
            return mock_element

        mock_page.locator.side_effect = locator_side_effect
        mock_take_tiled.return_value = b"tiled_screenshot"

        def evaluate_side_effect(script, *_args):
            if script == 'document.querySelectorAll(".chart-container").length':
                return 52  # mounted containers
            if "const target = document.querySelector" in script:
                # Non-zero but <= one tile: the classic mid-layout measurement
                # that previously vetoed tiling and dropped to the non-tiled
                # path.
                return 1500
            return None

        mock_page.evaluate.side_effect = evaluate_side_effect

        with patch("superset.utils.webdriver.app") as mock_app:
            mock_app.config = {
                "WEBDRIVER_OPTION_ARGS": [],
                "WEBDRIVER_WINDOW": {"pixel_density": 1},
                "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
                "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
                "SCREENSHOT_SELENIUM_HEADSTART": 1,
                "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 1,
                "SCREENSHOT_LOCATE_WAIT": 10,
                "SCREENSHOT_LOAD_WAIT": 10,
                "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": False,
                "SCREENSHOT_TILED_ENABLED": True,
                "SCREENSHOT_TILED_CHART_THRESHOLD": 20,
                "SCREENSHOT_TILED_HEIGHT_THRESHOLD": 5000,
                # Larger than the measured 1500px height, so only the new
                # report-mode branch (not `dashboard_height > tile_height`) can
                # select tiling here.
                "SCREENSHOT_TILED_VIEWPORT_HEIGHT": 2000,
            }

            with patch.object(WebDriverPlaywright, "auth") as mock_auth:
                mock_auth.return_value = mock_context

                driver = WebDriverPlaywright("chrome")
                result = driver.get_screenshot(
                    "http://example.com/dashboard/805",
                    "standalone",
                    mock_user,
                    report_execution_context=_report_context(),
                )

        assert result == b"tiled_screenshot"
        mock_take_tiled.assert_called_once()
        # The non-tiled single-shot capture must not run for this large report.
        mock_page.screenshot.assert_not_called()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.logger")
    def test_chart_container_timeout_logs_warning_with_progress_and_raises(
        self, mock_logger, mock_browser_manager
    ):
        """
        Timing out while waiting for `.chart-container` elements to draw must
        be logged as a WARNING (matching the other locate-wait timeouts in
        this method, and the customer-side-slowness convention established
        for these Playwright timeouts) with rendered/total progress, and must
        still fail the screenshot by re-raising.
        """
        from superset.utils.webdriver import PlaywrightTimeout

        mock_user = MagicMock()
        mock_user.username = "test_user"

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_element = MagicMock()

        mock_browser_manager.get_browser.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        timeout = PlaywrightTimeout("Timeout exceeded")
        rendered_ok = MagicMock()
        rendered_ok.wait_for.return_value = None
        never_renders = MagicMock()
        never_renders.wait_for.side_effect = timeout

        def locator_side_effect(selector):
            if selector == ".chart-container":
                locator = MagicMock()
                locator.all.return_value = [rendered_ok, never_renders]
                return locator
            return mock_element

        mock_page.locator.side_effect = locator_side_effect
        mock_element.wait_for.return_value = None

        with patch("superset.utils.webdriver.app") as mock_app:
            mock_app.config = {
                "WEBDRIVER_OPTION_ARGS": [],
                "WEBDRIVER_WINDOW": {"pixel_density": 1},
                "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
                "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
                "SCREENSHOT_SELENIUM_HEADSTART": 5,
                "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 1,
                "SCREENSHOT_LOCATE_WAIT": 10,
                "SCREENSHOT_LOAD_WAIT": 10,
                "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": False,
                "SCREENSHOT_TILED_ENABLED": False,
            }

            with patch.object(WebDriverPlaywright, "auth") as mock_auth:
                mock_auth.return_value = mock_context

                driver = WebDriverPlaywright("chrome")
                with pytest.raises(PlaywrightTimeout) as exc_info:
                    driver.get_screenshot(
                        "http://example.com", "test-element", mock_user
                    )

        assert exc_info.value is timeout
        mock_logger.warning.assert_any_call(
            "Timed out waiting for chart containers to draw at url %s "
            "(%s of %s chart containers rendered before the timeout)%s",
            "http://example.com",
            1,
            2,
            "",
            exc_info=True,
        )
        mock_logger.exception.assert_not_called()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.logger")
    @patch("superset.utils.webdriver.take_tiled_screenshot")
    def test_tiled_screenshot_failure_raises_without_fallback(
        self, mock_take_tiled, mock_logger, mock_browser_manager
    ) -> None:
        """When take_tiled_screenshot returns None, fail loudly instead of
        falling back to an unguarded standard screenshot."""
        from superset.utils.webdriver import PlaywrightTimeout

        mock_user = MagicMock()
        mock_user.username = "test_user"

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_element = MagicMock()

        mock_browser_manager.get_browser.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page
        mock_page.locator.return_value = mock_element
        mock_element.wait_for.return_value = None
        # page.screenshot is used by _get_screenshot for the "standalone" element;
        # it must never be reached by the failure path under test.
        mock_page.screenshot.return_value = b"fallback_screenshot"

        def evaluate_side_effect(script, *_args):
            if "querySelectorAll" in script:
                return 25  # chart_count >= threshold
            if "const target" in script:
                return 6000  # dashboard_height > height_threshold and > tile_height
            return None

        mock_page.evaluate.side_effect = evaluate_side_effect
        mock_take_tiled.return_value = None  # tiled screenshot returns None

        with patch("superset.utils.webdriver.app") as mock_app:
            mock_app.config = {
                "WEBDRIVER_OPTION_ARGS": [],
                "WEBDRIVER_WINDOW": {"pixel_density": 1},
                "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
                "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
                "SCREENSHOT_SELENIUM_HEADSTART": 0,
                "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 0,
                "SCREENSHOT_LOCATE_WAIT": 10,
                "SCREENSHOT_LOAD_WAIT": 10,
                "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": False,
                "SCREENSHOT_TILED_ENABLED": True,
                "SCREENSHOT_TILED_CHART_THRESHOLD": 20,
                "SCREENSHOT_TILED_HEIGHT_THRESHOLD": 5000,
                "SCREENSHOT_TILED_VIEWPORT_HEIGHT": 600,
            }

            with patch.object(WebDriverPlaywright, "auth") as mock_auth:
                mock_auth.return_value = mock_context

                driver = WebDriverPlaywright("chrome")
                with pytest.raises(
                    PlaywrightTimeout, match="Tiled screenshot failed for url"
                ):
                    driver.get_screenshot(
                        "http://example.com",
                        "standalone",
                        mock_user,
                        report_execution_context=_report_context(),
                    )

        mock_take_tiled.assert_called_once()
        mock_page.screenshot.assert_not_called()
        mock_element.screenshot.assert_not_called()
        assert any(
            "no safe fallback exists" in call.args[0]
            for call in mock_logger.warning.call_args_list
        )

    @staticmethod
    def _crash_config(**overrides):
        return {
            "WEBDRIVER_OPTION_ARGS": [],
            "WEBDRIVER_WINDOW": {"pixel_density": 1},
            "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
            "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
            "SCREENSHOT_SELENIUM_HEADSTART": 0,
            "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 0,
            "SCREENSHOT_LOCATE_WAIT": 10,
            "SCREENSHOT_LOAD_WAIT": 10,
            "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": False,
            "SCREENSHOT_TILED_ENABLED": False,
            **overrides,
        }

    def _run_crash_capture(self, mock_browser_manager, element_name="test-element"):
        """Run get_screenshot with mocked Playwright; return (page, element,
        context, call) where call() invokes the capture."""
        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_element = MagicMock()
        mock_browser_manager.get_browser.return_value.new_context.return_value = (
            mock_context
        )
        mock_context.new_page.return_value = mock_page
        mock_page.locator.return_value = mock_element
        mock_element.wait_for.return_value = None

        def call(config=None):
            with patch("superset.utils.webdriver.app") as mock_app:
                mock_app.config = config or self._crash_config()
                with patch.object(WebDriverPlaywright, "auth") as mock_auth:
                    mock_auth.return_value = mock_context
                    return WebDriverPlaywright("chrome").get_screenshot(
                        "http://example.com", element_name, mock_user
                    )

        return mock_page, mock_element, mock_context, call

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    def test_get_screenshot_raises_browser_crash_on_standard_path(
        self, mock_browser_manager
    ) -> None:
        """A crash during the standard capture surfaces as BrowserCrashedError."""
        _, mock_element, mock_context, call = self._run_crash_capture(
            mock_browser_manager
        )
        crash = PlaywrightError("Locator.wait_for: Target crashed ")
        mock_element.wait_for.side_effect = crash

        with pytest.raises(
            BrowserCrashedError, match="while taking a screenshot"
        ) as ei:
            call()

        assert ei.value.__cause__ is crash
        mock_context.close.assert_called_once()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.take_tiled_screenshot")
    def test_get_screenshot_passes_tiled_browser_crash_through(
        self, mock_take_tiled, mock_browser_manager
    ) -> None:
        """A BrowserCrashedError from the tiled path is re-raised as is, not
        swallowed into a None screenshot."""
        mock_page, _, mock_context, call = self._run_crash_capture(
            mock_browser_manager, "standalone"
        )

        def evaluate_side_effect(script, *_args):
            if "querySelectorAll" in script:
                return 25
            if "const target" in script:
                return 6000
            return None

        mock_page.evaluate.side_effect = evaluate_side_effect
        # Text lacks "Target crashed": only the wrapper type marks the crash.
        crash_error = BrowserCrashedError("Target page, context or browser closed")
        mock_take_tiled.side_effect = crash_error
        config = self._crash_config(
            SCREENSHOT_TILED_ENABLED=True,
            SCREENSHOT_TILED_CHART_THRESHOLD=20,
            SCREENSHOT_TILED_HEIGHT_THRESHOLD=5000,
            SCREENSHOT_TILED_VIEWPORT_HEIGHT=600,
        )

        with pytest.raises(BrowserCrashedError) as ei:
            call(config)

        assert ei.value is crash_error
        mock_context.close.assert_called_once()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    def test_get_screenshot_raises_browser_crash_during_page_load(
        self, mock_browser_manager
    ) -> None:
        """A crash in page.goto is reported as a crash, without the call log."""
        mock_page, _, mock_context, call = self._run_crash_capture(mock_browser_manager)
        closed = PlaywrightError(
            "Page.goto: Target page, context or browser has been closed\n"
            "Call log:\n  - navigating ..."
        )
        # Matches is_browser_crash by class name, as Playwright's real error does.
        closed.__class__ = type("TargetClosedError", (PlaywrightError,), {})
        mock_page.goto.side_effect = closed

        with pytest.raises(BrowserCrashedError, match="while loading the page") as ei:
            call()

        assert "Call log" not in str(ei.value)
        assert ei.value.__cause__ is closed
        mock_context.close.assert_called_once()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    def test_get_screenshot_load_timeout_is_not_a_crash(
        self, mock_browser_manager
    ) -> None:
        """A page.goto timeout is still tolerated, never turned into a crash."""
        from superset.utils.webdriver import PlaywrightTimeout

        mock_page, mock_element, _, call = self._run_crash_capture(mock_browser_manager)
        mock_page.goto.side_effect = PlaywrightTimeout("Page.goto: Timeout 1ms")
        later = PlaywrightTimeout("element never appeared")
        mock_element.wait_for.side_effect = later

        with pytest.raises(PlaywrightTimeout) as ei:
            call()

        assert ei.value is later
        assert not isinstance(ei.value, BrowserCrashedError)
        mock_element.wait_for.assert_called_once()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    def test_get_screenshot_load_error_that_is_not_a_crash_passes_through(
        self, mock_browser_manager
    ) -> None:
        """A non-crash page.goto error is re-raised unchanged."""
        mock_page, _, mock_context, call = self._run_crash_capture(mock_browser_manager)
        err = PlaywrightError("Page.goto: net::ERR_NAME_NOT_RESOLVED")
        mock_page.goto.side_effect = err

        with pytest.raises(PlaywrightError) as ei:
            call()

        assert ei.value is err
        mock_context.close.assert_called_once()


class TestWebDriverPlaywrightChartReadiness:
    """Regression tests for the non-tiled vacuous-pass fix.

    The readiness predicate itself (`CHART_HOLDERS_READY_JS` /
    `FIND_UNREADY_CHART_HOLDERS_JS` in screenshot_utils.py) is exercised
    directly in test_screenshot_utils.py; these tests confirm the standard
    (non-tiled) `get_screenshot` path wires up to that *same* shared
    predicate instead of the old absence-of-`.loading` check, which passed
    vacuously for a chart holder that hadn't mounted anything yet.
    """

    _base_config = {
        "WEBDRIVER_OPTION_ARGS": [],
        "WEBDRIVER_WINDOW": {"pixel_density": 1},
        "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
        "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
        "SCREENSHOT_SELENIUM_HEADSTART": 0,
        "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 0,
        "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": False,
        "SCREENSHOT_TILED_ENABLED": False,
        "SCREENSHOT_LOCATE_WAIT": 10,
        "SCREENSHOT_LOAD_WAIT": 5,
    }

    def _make_pw_mocks(self, mock_browser_manager):
        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_element = MagicMock()

        mock_browser_manager.get_browser.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page
        mock_page.locator.return_value = mock_element
        mock_element.screenshot.return_value = b"screenshot"
        return mock_context, mock_page

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_chart_holder_with_nothing_mounted_does_not_satisfy_wait(
        self, mock_app, mock_browser_manager
    ):
        """A chart holder present in the DOM but with nothing mounted yet (no
        spinner, no rendered content -- e.g. the gap between page-load
        completing and React/query bootstrap) must not satisfy the readiness
        wait. The old `.loading`-absence check passed immediately in this
        case, producing a silently blank screenshot.
        """
        from superset.utils.webdriver import PlaywrightTimeout

        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_app.config = {**self._base_config}

        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)

        def fake_wait_for_function(js, timeout=None):
            # Confirm the predicate sent is the shared terminal-state check
            # (not the old absence-of-`.loading` check), then simulate it
            # correctly reporting "not ready" for a chart holder that hasn't
            # mounted anything.
            assert "dashboard-component-chart-holder" in js
            raise PlaywrightTimeout("Timeout waiting for chart holders")

        mock_page.wait_for_function.side_effect = fake_wait_for_function
        mock_page.evaluate.return_value = [{"chartId": "7", "state": "nothing_mounted"}]

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            driver = WebDriverPlaywright("chrome")
            with pytest.raises(PlaywrightTimeout):
                driver.get_screenshot("http://example.com", "test-element", mock_user)

        # No screenshot should be captured -- fail loudly instead of
        # silently returning a blank image.
        mock_page.screenshot.assert_not_called()
        mock_page.locator.return_value.screenshot.assert_not_called()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_all_chart_holders_ready_passes(self, mock_app, mock_browser_manager):
        """All chart holders rendered or errored -> wait passes, screenshot taken."""
        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_app.config = {**self._base_config}

        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)
        # mock_page.wait_for_function is a no-op MagicMock by default, i.e.
        # the readiness predicate is satisfied immediately.

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            driver = WebDriverPlaywright("chrome")
            result = driver.get_screenshot(
                "http://example.com", "test-element", mock_user
            )

        assert result == b"screenshot"
        # Readiness diagnostics are emitted before polling so a task killed by
        # an outer limit still leaves useful state in the logs. Two additional
        # evaluate() calls expand scrollable content before capture: once
        # before the tiling decision, once after readiness (#38090).
        readiness_calls = [
            call
            for call in mock_page.evaluate.call_args_list
            if "state: 'rendered'" in call.args[0]
        ]
        assert len(readiness_calls) == 2
        assert mock_page.evaluate.call_count == 4

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_chart_capture_uses_positive_terminal_state_predicate(
        self, mock_app, mock_browser_manager
    ):
        """Chart captures require a terminal marker and no loading marker."""
        from superset.utils.webdriver import PlaywrightTimeout

        mock_app.config = {**self._base_config}
        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)
        timeout = PlaywrightTimeout("chart not ready")
        mock_page.wait_for_function.side_effect = timeout

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            with pytest.raises(PlaywrightTimeout):
                WebDriverPlaywright("chrome").get_screenshot(
                    "http://example.com",
                    "chart-container",
                    MagicMock(),
                    report_execution_context=_report_context(
                        dashboard_id=None,
                        chart_id=7,
                        expected_chart_count=1,
                    ),
                )

        predicate = mock_page.wait_for_function.call_args.args[0]
        assert "document.querySelector('.chart-container')" in predicate
        assert ".slice_container" in predicate
        assert ".loading" in predicate
        assert '[role="alert"]' in predicate
        assert ".ant-empty" in predicate
        assert ".missing-chart-container" in predicate
        mock_page.locator.return_value.screenshot.assert_not_called()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.logger")
    @patch("superset.utils.webdriver.app")
    def test_standalone_zero_holders_remain_not_ready_and_skip_capture(
        self, mock_app, mock_logger, mock_browser_manager
    ):
        from superset.utils.webdriver import PlaywrightTimeout

        mock_app.config = {**self._base_config}
        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)
        mock_page.evaluate.return_value = []
        mock_page.wait_for_function.side_effect = _layout_ready_then(
            PlaywrightTimeout("zero holders")
        )

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            with pytest.raises(PlaywrightTimeout):
                WebDriverPlaywright("chrome").get_screenshot(
                    "http://example.com",
                    "standalone",
                    MagicMock(),
                    report_execution_context=_report_context(),
                )

        assert any(
            "report_readiness_waiting_for_mount" in call.args[0]
            for call in mock_logger.info.call_args_list
        )
        assert (
            "terminal_reason=zero_holders_timeout"
            in mock_logger.warning.call_args.args[0]
        )
        mock_page.screenshot.assert_not_called()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_thumbnail_zero_holders_preserves_existing_capture_behavior(
        self,
        mock_app,
        mock_browser_manager,
    ):
        mock_app.config = {**self._base_config}
        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)
        mock_page.evaluate.return_value = []

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            result = WebDriverPlaywright("chrome").get_screenshot(
                "http://example.com",
                "standalone",
                MagicMock(),
            )

        predicate = mock_page.wait_for_function.call_args.args[0]
        assert "holders.length > 0" not in predicate
        assert result == mock_page.screenshot.return_value

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_api_capture_allows_hydrated_selected_tab_without_charts(
        self,
        mock_app,
        mock_browser_manager,
    ):
        mock_app.config = {**self._base_config}
        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)
        mock_page.screenshot.return_value = _png("black")

        def evaluate(script, *_args):
            if "unready.length === 0" in script:
                return True
            return []

        mock_page.evaluate.side_effect = evaluate

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            result = WebDriverPlaywright(
                "chrome",
                require_complete_capture=True,
            ).get_screenshot(
                "http://example.com",
                "standalone",
                MagicMock(),
            )

        readiness_calls = [
            call
            for call in mock_page.wait_for_function.call_args_list
            if ".dashboard-grid" in call.args[0]
            and "unready.length === 0" in call.args[0]
        ]
        assert readiness_calls
        assert "holders.length > 0" not in readiness_calls[0].args[0]
        assert result == _png("black")

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_api_capture_threads_task_deadline_to_standard_capture(
        self,
        mock_app,
        mock_browser_manager,
    ):
        import superset.utils.webdriver as webdriver_module

        webdriver_class = webdriver_module.WebDriverPlaywright
        mock_app.config = {**self._base_config}
        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)
        mock_page.evaluate.return_value = []

        with (
            patch.object(webdriver_class, "auth", return_value=mock_context),
            patch.object(
                webdriver_class,
                "_get_validated_screenshot",
                return_value=_png("black"),
            ) as validated_capture,
            patch(
                "superset.utils.webdriver.resolve_screenshot_task_budget_seconds",
                return_value=240.0,
            ),
            patch("superset.utils.webdriver.time.monotonic", return_value=100.0),
        ):
            result = webdriver_class(
                "chrome",
                require_complete_capture=True,
            ).get_screenshot(
                "http://example.com",
                "standalone",
                MagicMock(),
            )

        assert result == _png("black")
        assert validated_capture.call_args.kwargs["task_deadline"] == 340.0

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_api_capture_waits_for_all_selected_tab_holders(
        self,
        mock_app,
        mock_browser_manager,
    ):
        from superset.utils.webdriver import PlaywrightTimeout

        mock_app.config = {**self._base_config}
        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)
        mock_page.evaluate.return_value = [
            {"chartId": "7", "state": "waiting_on_database"}
        ]
        mock_page.wait_for_function.side_effect = PlaywrightTimeout("spinner")

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            with pytest.raises(PlaywrightTimeout):
                WebDriverPlaywright(
                    "chrome",
                    require_complete_capture=True,
                ).get_screenshot(
                    "http://example.com",
                    "standalone",
                    MagicMock(),
                )

        predicate = mock_page.wait_for_function.call_args.args[0]
        assert ".dashboard-grid" in predicate
        assert "getBoundingClientRect" not in predicate
        mock_page.screenshot.assert_not_called()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_readiness_check_scoped_to_viewport_visible_holders(
        self, mock_app, mock_browser_manager
    ):
        """The non-tiled readiness check only requires viewport-intersecting
        chart holders to be ready, mirroring the tiled path's reasoning
        (#42119). `get_screenshot`'s standard (non-tiled) branch never
        resizes the browser viewport to the full dashboard height before
        capturing -- only the tiled branch's `set_viewport_size` call does
        that -- so a below-the-fold chart holder is a
        DashboardVirtualization placeholder that hasn't mounted anything
        real yet by design and must not block this wait.
        """
        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_app.config = {**self._base_config}

        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            driver = WebDriverPlaywright("chrome")
            driver.get_screenshot("http://example.com", "test-element", mock_user)

        js = mock_page.wait_for_function.call_args[0][0]
        # The predicate skips any chart holder whose bounding rect doesn't
        # intersect the current viewport -- an off-screen/below-fold holder
        # is excluded from the readiness requirement rather than blocking it.
        assert "getBoundingClientRect" in js
        assert "window.innerHeight" in js
        # set_viewport_size is only ever called on the tiled branch (to
        # resize to tile_height); confirming it's untouched here is what
        # makes the viewport-scoped predicate necessary for this branch.
        mock_page.set_viewport_size.assert_not_called()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.logger")
    @patch("superset.utils.webdriver.app")
    def test_log_context_threaded_into_readiness_wait(
        self, mock_app, mock_logger, mock_browser_manager
    ):
        """log_context (e.g. report execution id) is threaded through the
        non-tiled readiness wait for correlation, matching #42119's
        convention for the tiled path."""
        from superset.utils.webdriver import PlaywrightTimeout

        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_app.config = {**self._base_config}

        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)
        mock_page.wait_for_function.side_effect = PlaywrightTimeout("timed out")
        mock_page.evaluate.return_value = [{"chartId": "7", "state": "nothing_mounted"}]

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            driver = WebDriverPlaywright("chrome")
            with pytest.raises(PlaywrightTimeout):
                driver.get_screenshot(
                    "http://example.com",
                    "test-element",
                    mock_user,
                    log_context="execution_id=abc-123",
                )

        args = mock_logger.warning.call_args.args
        assert " [execution_id=abc-123]" in args[0] % args[1:]

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.logger")
    @patch("superset.utils.webdriver.app")
    def test_wait_is_capped_to_remaining_runtime_task_budget(
        self, mock_app, mock_logger, mock_browser_manager
    ):
        """Elapsed setup time is removed from the task-derived safe budget."""
        from itertools import chain, repeat

        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_app.config = {
            **self._base_config,
            "SCREENSHOT_LOAD_WAIT": 600,
        }
        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)

        with (
            patch.object(WebDriverPlaywright, "auth", return_value=mock_context),
            patch(
                "superset.utils.webdriver.resolve_screenshot_task_budget_seconds",
                return_value=240,
            ),
            patch(
                "superset.utils.webdriver.time.monotonic",
                side_effect=chain([100.0], repeat(110.0)),
            ),
        ):
            WebDriverPlaywright("chrome").get_screenshot(
                "http://example.com", "test-element", mock_user
            )

        assert mock_page.wait_for_function.call_args.kwargs["timeout"] == 230_000

    def test_report_readiness_uses_shared_deadline_and_phase_reserves(self):
        from uuid import UUID

        from superset.utils.report_execution import (
            ReportExecutionContext,
            ReportExecutionDeadline,
        )

        page = MagicMock()
        page.evaluate.return_value = [{"chartId": "7", "state": "rendered"}]
        deadline = ReportExecutionDeadline(
            total_seconds=900,
            started_at=0,
            _clock=lambda: 100,
        )
        report_context = ReportExecutionContext(
            execution_id=UUID("084e7ee6-5557-4ecd-9632-b7f39c9ec524"),
            report_schedule_id=11,
            dashboard_id=805,
            expected_chart_count=52,
            deadline=deadline,
            capture_reserve_seconds=60,
            delivery_reserve_seconds=120,
            cleanup_reserve_seconds=30,
        )

        WebDriverPlaywright._wait_for_charts_ready(
            page,
            "http://example.com/dashboard/805",
            5,
            "standalone",
            report_execution_context=report_context,
        )

        assert page.wait_for_function.call_args.kwargs["timeout"] == 590_000

    def test_capture_readiness_wires_stable_predicate_and_timeout(self):
        page = MagicMock()
        element = MagicMock()
        page.screenshot.return_value = _png("white")
        page.evaluate.return_value = False

        def signature_checked_wait(
            expression,
            *,
            arg=None,
            timeout=None,
            polling=None,
        ):
            assert "__supersetCaptureReadiness" in expression
            assert arg["stabilityMs"] == REPORT_CAPTURE_READINESS_STABILITY_MS

        page.wait_for_function.side_effect = signature_checked_wait

        result = WebDriverPlaywright._get_validated_screenshot(
            page,
            element,
            "standalone",
            "execution_id=test",
            report_execution_context=_report_context(),
        )

        assert result == _png("white")
        readiness_call = page.wait_for_function.call_args
        assert "__supersetCaptureReadiness" in readiness_call.args[0]
        assert (
            readiness_call.kwargs["arg"]["stabilityMs"]
            == REPORT_CAPTURE_READINESS_STABILITY_MS
        )
        assert readiness_call.kwargs["timeout"] == 690_000

    def test_bootstrap_capture_preserves_deadline_without_delivery_validation(self):
        from dataclasses import replace

        page = MagicMock()
        element = MagicMock()
        element.screenshot.return_value = _png("white")
        context = replace(_report_context(), validate_for_delivery=False)

        WebDriverPlaywright._wait_for_charts_ready(
            page,
            "http://example.com/chart",
            60,
            "chart-container",
            report_execution_context=context,
        )
        assert page.wait_for_function.call_args.kwargs["timeout"] == 690_000
        page.evaluate.reset_mock()

        result = WebDriverPlaywright._get_validated_screenshot(
            page,
            element,
            "chart-container",
            "execution_id=test",
            report_execution_context=context,
        )

        assert result == _png("white")
        assert element.screenshot.call_args.kwargs["timeout"] == 750_000
        page.evaluate.assert_not_called()
        assert context.capture_was_rejected is False

    @patch("superset.utils.webdriver.logger")
    def test_standard_dashboard_logs_offscreen_terminal_errors(self, mock_logger):
        from superset.utils.screenshot_utils import FIND_ALL_CHART_HOLDER_STATES_JS

        page = MagicMock()
        page.evaluate.side_effect = lambda script: (
            [{"chartId": "1", "state": "rendered"}, {"chartId": "2", "state": "error"}]
            if script == FIND_ALL_CHART_HOLDER_STATES_JS
            else [
                {"chartId": "1", "state": "rendered"},
                {"chartId": "2", "state": "virtualized"},
            ]
        )
        WebDriverPlaywright._wait_for_charts_ready(
            page,
            "http://example.com/dashboard",
            60,
            "standalone",
            report_execution_context=_report_context(),
        )

        warning = next(
            call
            for call in mock_logger.warning.call_args_list
            if call.args[0].startswith("report_semantic_status")
        )
        assert warning.args[3:6] == (1, 0, 1)

    def test_chart_capture_uses_chart_container_stable_predicate(self):
        page = MagicMock()
        element = MagicMock()
        element.screenshot.return_value = _png("white")
        page.evaluate.return_value = False

        WebDriverPlaywright._get_validated_screenshot(
            page,
            element,
            "chart-container",
            "execution_id=test",
            report_execution_context=_report_context(chart_id=7),
        )

        predicate = page.wait_for_function.call_args.args[0]
        assert "document.querySelector('.chart-container')" in predicate

    def test_capture_skips_stability_dwell_when_budget_is_too_short(self):
        page = MagicMock()
        element = MagicMock()
        page.screenshot.return_value = _png("white")
        page.evaluate.return_value = False
        context = _report_context()
        context = replace(
            context,
            deadline=replace(context.deadline, _clock=lambda: 689.6),
        )

        result = WebDriverPlaywright._get_validated_screenshot(
            page,
            element,
            "standalone",
            "execution_id=test",
            report_execution_context=context,
        )

        assert result == _png("white")
        page.wait_for_function.assert_not_called()

    def test_report_readiness_budget_exhaustion_skips_poll_and_capture(self):
        from uuid import UUID

        from superset.utils.report_execution import (
            ReportExecutionBudgetExceededError,
            ReportExecutionContext,
            ReportExecutionDeadline,
        )

        page = MagicMock()
        page.evaluate.return_value = []
        deadline = ReportExecutionDeadline(
            total_seconds=900,
            started_at=0,
            _clock=lambda: 700,
        )
        report_context = ReportExecutionContext(
            execution_id=UUID("084e7ee6-5557-4ecd-9632-b7f39c9ec524"),
            report_schedule_id=11,
            dashboard_id=805,
            expected_chart_count=52,
            deadline=deadline,
            capture_reserve_seconds=60,
            delivery_reserve_seconds=120,
            cleanup_reserve_seconds=30,
        )

        with pytest.raises(ReportExecutionBudgetExceededError):
            WebDriverPlaywright._wait_for_charts_ready(
                page,
                "http://example.com/dashboard/805",
                600,
                "standalone",
                report_execution_context=report_context,
            )

        page.wait_for_function.assert_not_called()
        page.screenshot.assert_not_called()

    def test_report_readiness_forces_below_fold_render_and_waits_for_all_holders(
        self,
    ):
        """Regression for blank/partial report PDFs.

        The non-tiled report capture takes a single full-page screenshot that
        includes below-the-fold holders, so the readiness gate must (a) force
        every virtualized row to render up front and (b) require *all* mounted
        holders -- not just the viewport-visible ones -- to reach a terminal
        state. Otherwise an off-screen holder that never rendered is captured
        blank and silently delivered as a Success.
        """
        from superset.utils.screenshot_utils import (
            FORCE_ALL_CHART_HOLDERS_IN_VIEW_JS,
            REPORT_ALL_CHART_HOLDERS_READY_JS,
        )

        page = MagicMock()
        page.evaluate.return_value = [{"chartId": "7", "state": "rendered"}]

        WebDriverPlaywright._wait_for_charts_ready(
            page,
            "http://example.com/dashboard/805",
            5,
            "standalone",
            report_execution_context=_report_context(),
        )

        # (a) Off-screen rows are forced to render before the wait.
        assert any(
            call.args and call.args[0] == FORCE_ALL_CHART_HOLDERS_IN_VIEW_JS
            for call in page.evaluate.call_args_list
        )
        # (b) The readiness predicate is the all-holders variant: it must not
        # skip below-the-fold holders (no viewport-intersection test), so a
        # virtualized/unrendered off-screen holder cannot satisfy the gate.
        predicate = page.wait_for_function.call_args.args[0]
        assert predicate == REPORT_ALL_CHART_HOLDERS_READY_JS
        assert "getBoundingClientRect" not in predicate
        assert "window.innerHeight" not in predicate

    @patch("superset.utils.webdriver.logger")
    def test_report_readiness_below_fold_unrendered_fails_loudly(self, mock_logger):
        """When an off-screen holder never renders within budget the report
        must fail loudly (raise) rather than capture/deliver a blank
        screenshot, and the terminal log must surface the below-the-fold
        unready holders that the viewport-scoped diagnostic hides as
        'virtualized'.
        """
        from superset.utils.screenshot_utils import (
            CHART_HOLDERS_MOUNTED_JS,
            FIND_ALL_UNREADY_CHART_HOLDERS_JS,
            FIND_CHART_HOLDER_STATES_JS,
        )
        from superset.utils.webdriver import PlaywrightTimeout

        page = MagicMock()
        # 22 on-screen rendered holders + 30 off-screen holders that the
        # viewport-scoped diagnostic labels 'virtualized' (and would otherwise
        # count as "ready").
        holder_states = [
            {"chartId": str(i), "state": "rendered"} for i in range(22)
        ] + [{"chartId": str(i), "state": "virtualized"} for i in range(22, 52)]
        below_fold_unready = [
            {"chartId": str(i), "state": "nothing_mounted"} for i in range(22, 52)
        ]

        def _evaluate(script, *args):
            if script == FIND_ALL_UNREADY_CHART_HOLDERS_JS:
                return below_fold_unready
            if script == FIND_CHART_HOLDER_STATES_JS:
                return holder_states
            return None

        page.evaluate.side_effect = _evaluate

        def _wait_for_function(predicate, timeout=None):
            if predicate in (REPORT_LAYOUT_READY_JS, CHART_HOLDERS_MOUNTED_JS):
                return None
            raise PlaywrightTimeout("below-fold holders never rendered")

        page.wait_for_function.side_effect = _wait_for_function

        with pytest.raises(PlaywrightTimeout):
            WebDriverPlaywright._wait_for_charts_ready(
                page,
                "http://example.com/dashboard/805",
                5,
                "standalone",
                report_execution_context=_report_context(),
            )

        terminal_call = next(
            call
            for call in mock_logger.warning.call_args_list
            if call.args and call.args[0].startswith("report_readiness_terminal")
        )
        assert "terminal_reason=readiness_timeout" in terminal_call.args[0]
        # The below-the-fold offenders are surfaced explicitly.
        assert "all_unready_holders=" in terminal_call.args[0]
        assert below_fold_unready in terminal_call.args

    @patch("superset.utils.webdriver.logger")
    def test_chart_capture_ready_logs_container_state_not_holder_counts(
        self, mock_logger
    ):
        """Chart pages have no dashboard grid holders, so the ready line must
        report the `.chart-container` state instead of vacuous zero counters
        (which read as "no charts" in customer logs)."""
        from superset.utils.screenshot_utils import CHART_CONTAINER_STATE_JS

        page = MagicMock()
        page.wait_for_function.return_value = None
        page.evaluate.side_effect = lambda script: (
            "terminal" if script == CHART_CONTAINER_STATE_JS else []
        )

        with patch(
            "superset.utils.webdriver.resolve_screenshot_task_budget_seconds",
            return_value=None,
        ):
            WebDriverPlaywright._wait_for_charts_ready(
                page,
                "http://example.com",
                10,
                "chart-container",
                log_context="capture_kind=alert execution_id=abc-123",
            )

        ready_call = next(
            call
            for call in mock_logger.info.call_args_list
            if call.args and call.args[0].startswith("report_readiness_ready")
        )
        assert "target=chart-container" in ready_call.args[0]
        assert "mounted_holders" not in ready_call.args[0]
        assert "terminal" in ready_call.args
        assert " [capture_kind=alert execution_id=abc-123]" in ready_call.args

    @patch("superset.utils.webdriver.logger")
    def test_chart_capture_timeout_logs_container_state(self, mock_logger):
        from superset.utils.screenshot_utils import CHART_CONTAINER_STATE_JS
        from superset.utils.webdriver import PlaywrightTimeout

        page = MagicMock()
        page.wait_for_function.side_effect = PlaywrightTimeout("Timeout exceeded")
        page.evaluate.side_effect = lambda script: (
            "loading" if script == CHART_CONTAINER_STATE_JS else []
        )

        with (
            patch(
                "superset.utils.webdriver.resolve_screenshot_task_budget_seconds",
                return_value=None,
            ),
            pytest.raises(PlaywrightTimeout),
        ):
            WebDriverPlaywright._wait_for_charts_ready(
                page,
                "http://example.com",
                10,
                "chart-container",
            )

        terminal_call = next(
            call
            for call in mock_logger.warning.call_args_list
            if call.args and call.args[0].startswith("report_readiness_terminal")
        )
        assert "target=chart-container" in terminal_call.args[0]
        assert "terminal_reason=readiness_timeout" in terminal_call.args[0]
        assert "mounted_holders" not in terminal_call.args[0]
        assert "loading" in terminal_call.args

    def test_zero_load_wait_without_task_budget_preserves_playwright_no_timeout(self):
        page = MagicMock()
        page.evaluate.return_value = []

        with patch(
            "superset.utils.webdriver.resolve_screenshot_task_budget_seconds",
            return_value=None,
        ):
            WebDriverPlaywright._wait_for_charts_ready(
                page,
                "http://example.com",
                0,
                "chart-container",
            )

        page.wait_for_function.assert_called_once()
        assert page.wait_for_function.call_args.kwargs["timeout"] == 0

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.logger")
    @patch("superset.utils.webdriver.app")
    def test_exhausted_task_budget_raises_before_capture(
        self, mock_app, mock_logger, mock_browser_manager
    ):
        """An exhausted budget fails loudly while cleanup time remains."""
        from superset.utils.webdriver import ScreenshotTaskBudgetExceededError

        mock_user = MagicMock()
        mock_app.config = {**self._base_config, "SCREENSHOT_LOAD_WAIT": 600}
        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)
        diagnostics = [{"chartId": "17", "state": "nothing_mounted"}]
        mock_page.evaluate.return_value = diagnostics

        with (
            patch.object(WebDriverPlaywright, "auth", return_value=mock_context),
            patch(
                "superset.utils.webdriver.resolve_screenshot_task_budget_seconds",
                return_value=240,
            ),
            patch(
                "superset.utils.webdriver.time.monotonic",
                side_effect=[100.0, 341.0],
            ),
        ):
            with pytest.raises(ScreenshotTaskBudgetExceededError):
                WebDriverPlaywright("chrome").get_screenshot(
                    "http://example.com", "test-element", mock_user
                )

        mock_page.wait_for_function.assert_not_called()
        mock_page.locator.return_value.screenshot.assert_not_called()
        mock_context.close.assert_called_once()
        warning_args = mock_logger.warning.call_args.args
        assert "budget exhausted" in warning_args[0]
        assert warning_args[5] == diagnostics

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.logger")
    @patch("superset.utils.webdriver.app")
    def test_unready_diagnostics_logged_early_and_at_failure(
        self, mock_app, mock_logger, mock_browser_manager
    ):
        """Unready IDs/states are logged before polling and on timeout."""
        from superset.utils.webdriver import PlaywrightTimeout

        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_app.config = {**self._base_config}
        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)
        diagnostics = [{"chartId": "17", "state": "waiting_on_database"}]
        mock_page.evaluate.return_value = diagnostics
        mock_page.wait_for_function.side_effect = PlaywrightTimeout("timed out")

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            driver = WebDriverPlaywright("chrome")
            with pytest.raises(PlaywrightTimeout):
                driver.get_screenshot("http://example.com", "test-element", mock_user)

        mock_logger.info.assert_any_call(
            "Chart holders not ready before polling at url %s%s: %s",
            "http://example.com",
            "",
            diagnostics,
        )
        failure_args = mock_logger.warning.call_args.args
        message = failure_args[0] % failure_args[1:]
        assert f"unready_holder_states={diagnostics}" in message
        assert f"all_unready_holders={diagnostics}" in message
        mock_page.locator.return_value.screenshot.assert_not_called()


class TestWebDriverPlaywrightAnimationWaitOrder:
    """Animation wait must run after the spinner wait, not before."""

    _base_config = {
        "WEBDRIVER_OPTION_ARGS": [],
        "WEBDRIVER_WINDOW": {"pixel_density": 1},
        "SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT": 30000,
        "SCREENSHOT_PLAYWRIGHT_WAIT_EVENT": "networkidle",
        "SCREENSHOT_SELENIUM_HEADSTART": 0,
        "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 2,
        "SCREENSHOT_REPLACE_UNEXPECTED_ERRORS": False,
        "SCREENSHOT_LOCATE_WAIT": 10,
        "SCREENSHOT_LOAD_WAIT": 30,
    }

    def _make_pw_mocks(self, mock_browser_manager):
        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_element = MagicMock()

        mock_browser_manager.get_browser.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page
        mock_page.locator.return_value = mock_element
        mock_element.screenshot.return_value = b"screenshot"
        return mock_context, mock_page

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_animation_wait_after_spinner_wait_tiled_disabled(
        self, mock_app, mock_browser_manager
    ):
        """Non-tiled path: animation wait runs after spinner wait_for_function."""
        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_app.config = {**self._base_config, "SCREENSHOT_TILED_ENABLED": False}

        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)

        call_order: list[str] = []

        def record_wait_for_function(*args, **kwargs):
            call_order.append("spinner_wait")

        def record_wait_for_timeout(ms):
            if ms == 2 * 1000:
                call_order.append("animation_wait")

        mock_page.wait_for_function.side_effect = record_wait_for_function
        mock_page.wait_for_timeout.side_effect = record_wait_for_timeout

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            WebDriverPlaywright("chrome").get_screenshot(
                "http://example.com", "test-element", mock_user
            )

        assert "spinner_wait" in call_order
        assert "animation_wait" in call_order
        spinner_idx = call_order.index("spinner_wait")
        anim_idx = call_order.index("animation_wait")
        assert spinner_idx < anim_idx, (
            "spinner wait must precede animation wait in non-tiled path"
        )

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_animation_wait_after_spinner_wait_tiled_enabled_small_dashboard(
        self, mock_app, mock_browser_manager
    ):
        """Non-tiled path (tiled on, small dashboard): animation after spinner."""
        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_app.config = {
            **self._base_config,
            "SCREENSHOT_TILED_ENABLED": True,
            "SCREENSHOT_TILED_CHART_THRESHOLD": 20,
            "SCREENSHOT_TILED_HEIGHT_THRESHOLD": 5000,
            "SCREENSHOT_TILED_VIEWPORT_HEIGHT": 600,
        }

        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)

        # Small dashboard: 3 charts, 1000px height — below both thresholds.
        def evaluate_side_effect(script, *_args):
            if script == 'document.querySelectorAll(".chart-container").length':
                return 3
            if "const target = document.querySelector" in script:
                return 1000
            if "dashboard-component-chart-holder" in script:
                return []
            return None

        mock_page.evaluate.side_effect = evaluate_side_effect

        call_order: list[str] = []

        def record_wait_for_function(*args, **kwargs):
            call_order.append("spinner_wait")

        def record_wait_for_timeout(ms):
            if ms == 2 * 1000:
                call_order.append("animation_wait")

        mock_page.wait_for_function.side_effect = record_wait_for_function
        mock_page.wait_for_timeout.side_effect = record_wait_for_timeout

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            WebDriverPlaywright("chrome").get_screenshot(
                "http://example.com", "test-element", mock_user
            )

        assert "spinner_wait" in call_order
        assert "animation_wait" in call_order
        assert call_order.index("spinner_wait") < call_order.index("animation_wait")

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.take_tiled_screenshot")
    @patch("superset.utils.webdriver.app")
    def test_chart_threshold_does_not_tile_short_dashboard(
        self, mock_app, mock_take_tiled, mock_browser_manager
    ):
        """Preserve the historical height guard for reports and thumbnails."""

        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_app.config = {
            **self._base_config,
            "SCREENSHOT_TILED_ENABLED": True,
            "SCREENSHOT_TILED_CHART_THRESHOLD": 20,
            "SCREENSHOT_TILED_HEIGHT_THRESHOLD": 5000,
            "SCREENSHOT_TILED_VIEWPORT_HEIGHT": 600,
        }
        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)

        def evaluate_side_effect(script, *_args):
            if script == 'document.querySelectorAll(".chart-container").length':
                return 25
            if "const target = document.querySelector" in script:
                return 500
            if "dashboard-component-chart-holder" in script:
                return []
            return None

        mock_page.evaluate.side_effect = evaluate_side_effect

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            result = WebDriverPlaywright("chrome").get_screenshot(
                "http://example.com", "test-element", mock_user
            )

        assert result == b"screenshot"
        mock_take_tiled.assert_not_called()
        mock_page.set_viewport_size.assert_not_called()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.take_tiled_screenshot")
    @patch("superset.utils.webdriver.app")
    def test_tiled_path_passes_animation_wait_per_tile_no_global_wait(
        self, mock_app, mock_take_tiled, mock_browser_manager
    ):
        """Tiled path delegates animation_wait to take_tiled_screenshot; no global."""
        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_app.config = {
            **self._base_config,
            "SCREENSHOT_TILED_ENABLED": True,
            "SCREENSHOT_TILED_CHART_THRESHOLD": 20,
            "SCREENSHOT_TILED_HEIGHT_THRESHOLD": 5000,
            "SCREENSHOT_TILED_VIEWPORT_HEIGHT": 600,
        }

        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)

        # Large dashboard: 25 charts, 6000px height. First item is consumed
        # by the pre-capture scrollable-content expansion.
        mock_page.evaluate.side_effect = [None, 25, 6000]
        mock_take_tiled.return_value = b"tiled_screenshot"

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            result = WebDriverPlaywright("chrome").get_screenshot(
                "http://example.com", "standalone", mock_user
            )

        assert result == b"tiled_screenshot"
        mock_take_tiled.assert_called_once_with(
            mock_page,
            "standalone",
            600,
            load_wait=30,
            animation_wait=2,
            log_context=None,
            report_execution_context=None,
            url="http://example.com",
            screenshot_started_at=ANY,
            require_complete_capture=False,
        )
        # The only wait_for_timeout call should be the 0ms headstart; no global
        # animation wait should be issued (handled per-tile by take_tiled_screenshot)
        animation_waits = [
            call[0][0]
            for call in mock_page.wait_for_timeout.call_args_list
            if call[0][0] == 2 * 1000
        ]
        assert animation_waits == [], (
            "No global 2s animation wait_for_timeout should fire on the tiled path"
        )

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.take_tiled_screenshot")
    @patch("superset.utils.webdriver.app")
    def test_tiled_empty_bytes_raises_without_fallback(
        self, mock_app, mock_take_tiled, mock_browser_manager
    ):
        """Tiled failure raises when take_tiled_screenshot returns b"" (not None),
        instead of silently falling through to an unguarded raw capture."""
        from superset.utils.webdriver import PlaywrightTimeout

        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_app.config = {
            **self._base_config,
            "SCREENSHOT_TILED_ENABLED": True,
            "SCREENSHOT_TILED_CHART_THRESHOLD": 20,
            "SCREENSHOT_TILED_HEIGHT_THRESHOLD": 5000,
            "SCREENSHOT_TILED_VIEWPORT_HEIGHT": 600,
        }

        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)
        # First item is consumed by the pre-capture scrollable-content expansion.
        mock_page.evaluate.side_effect = [None, 25, 6000]
        # Empty bytes — falsy but not None; was silently passed through before the fix
        mock_take_tiled.return_value = b""
        # _get_screenshot("standalone") calls page.screenshot(full_page=True); it
        # must never be reached by the failure path under test.
        mock_page.screenshot.return_value = b"fallback"

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            with pytest.raises(
                PlaywrightTimeout, match="Tiled screenshot failed for url"
            ):
                WebDriverPlaywright("chrome").get_screenshot(
                    "http://example.com", "standalone", mock_user
                )

        # Tiled path was taken (take_tiled_screenshot was called)
        mock_take_tiled.assert_called_once()
        # Standard screenshot must never be called as a fallback
        mock_page.screenshot.assert_not_called()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_animation_wait_skipped_when_zero(self, mock_app, mock_browser_manager):
        """No extra wait_for_timeout call when SCREENSHOT_SELENIUM_ANIMATION_WAIT=0."""
        mock_user = MagicMock()
        mock_user.username = "test_user"
        mock_app.config = {
            **self._base_config,
            "SCREENSHOT_SELENIUM_ANIMATION_WAIT": 0,
            "SCREENSHOT_TILED_ENABLED": False,
        }

        mock_context, mock_page = self._make_pw_mocks(mock_browser_manager)

        with patch.object(WebDriverPlaywright, "auth", return_value=mock_context):
            WebDriverPlaywright("chrome").get_screenshot(
                "http://example.com", "test-element", mock_user
            )

        # Only headstart (0ms) should be called; no animation wait call
        timeout_values = [
            call[0][0] for call in mock_page.wait_for_timeout.call_args_list
        ]
        assert timeout_values == [0], (
            f"Expected only [0] (headstart), got {timeout_values}"
        )


class TestWebDriverPlaywrightScreenshotLock:
    """Screenshots and browser cleanup in one process run one at a time
    (#46302)."""

    CONFIG = {
        "WEBDRIVER_OPTION_ARGS": [],
        "SCREENSHOT_LOCATE_WAIT": 10,
        "SCREENSHOT_LOAD_WAIT": 10,
    }

    @staticmethod
    def _lock_is_free(manager: _PlaywrightBrowserManager) -> bool:
        """Probe the manager lock from another thread, where a non-blocking
        acquire fails while the test thread holds it."""
        probe: list[bool] = []

        def attempt() -> None:
            lock = manager.exclusive()
            acquired = lock.acquire(blocking=False)
            probe.append(acquired)
            if acquired:
                lock.release()

        thread = threading.Thread(target=attempt)
        thread.start()
        thread.join()
        return probe == [True]

    @patch("superset.utils.webdriver.app")
    def test_get_screenshot_holds_the_lock_while_capturing(self, mock_app):
        mock_app.config = dict(self.CONFIG)
        manager = _PlaywrightBrowserManager()
        driver = WebDriverPlaywright("chrome", browser_manager=manager)
        lock_free_during_capture: list[bool] = []

        def capture(*_args, **_kwargs):
            lock_free_during_capture.append(self._lock_is_free(manager))
            return b"png"

        with patch.object(
            WebDriverPlaywright, "_get_screenshot_locked", side_effect=capture
        ):
            result = driver.get_screenshot("http://example.com", "standalone")

        assert result == b"png"
        assert lock_free_during_capture == [False]
        assert self._lock_is_free(manager)

    @patch("superset.utils.webdriver.app")
    def test_get_screenshot_releases_the_lock_on_failure(self, mock_app):
        mock_app.config = dict(self.CONFIG)
        manager = _PlaywrightBrowserManager()
        driver = WebDriverPlaywright("chrome", browser_manager=manager)

        with (
            patch.object(
                WebDriverPlaywright,
                "_get_screenshot_locked",
                side_effect=RuntimeError("browser gone"),
            ),
            pytest.raises(RuntimeError, match="browser gone"),
        ):
            driver.get_screenshot("http://example.com", "standalone")

        assert self._lock_is_free(manager)

    def test_cleanup_waits_for_a_capture_in_progress(self):
        """The cache warmup task cleans the shared browser up when it is done;
        that must not close the browser under a report still capturing."""
        manager = _PlaywrightBrowserManager()
        manager._browser = MagicMock()
        manager._playwright = MagicMock()

        with manager.exclusive():
            cleanup = threading.Thread(target=manager._cleanup)
            cleanup.start()
            cleanup.join(timeout=0.2)
            assert cleanup.is_alive()
            manager._browser.close.assert_not_called()

        cleanup.join(timeout=5)
        assert not cleanup.is_alive()
        assert manager._browser is None
        # Another thread started Playwright, so the driver is kept for reuse.
        manager._playwright.stop.assert_not_called()

    def test_cleanup_at_exit_gives_up_on_a_held_lock(self):
        """Interpreter shutdown must not hang on a lock an abandoned task
        still holds."""
        manager = _PlaywrightBrowserManager()
        manager._browser = MagicMock()
        held_elsewhere = threading.Event()
        release = threading.Event()

        def hold() -> None:
            with manager.exclusive():
                held_elsewhere.set()
                release.wait(timeout=5)

        holder = threading.Thread(target=hold)
        holder.start()
        assert held_elsewhere.wait(timeout=5)
        try:
            manager._cleanup_at_exit(timeout=0.1)
            manager._browser.close.assert_not_called()
        finally:
            release.set()
            holder.join(timeout=5)

        manager._cleanup_at_exit(timeout=0.1)
        assert manager._browser is None


def _layout_ready_then(error: Exception):
    """Let the dashboard layout wait pass, then raise ``error`` on any other wait."""

    def wait_for_function(predicate, *args, **kwargs):
        if predicate == REPORT_LAYOUT_READY_JS:
            return None
        raise error

    return wait_for_function


def _roomy_report_context(
    *, expected_chart_count: int = 30, empty_tab_pane_suffix: str | None = None
) -> ReportExecutionContext:
    """A scheduled-report context with ~56 minutes of readiness budget."""
    return ReportExecutionContext(
        execution_id=UUID("084e7ee6-5557-4ecd-9632-b7f39c9ec524"),
        report_schedule_id=11,
        dashboard_id=805,
        expected_chart_count=expected_chart_count,
        deadline=ReportExecutionDeadline(
            total_seconds=3600,
            started_at=0,
            _clock=lambda: 0,
        ),
        capture_reserve_seconds=60,
        delivery_reserve_seconds=120,
        cleanup_reserve_seconds=30,
        empty_tab_pane_suffix=empty_tab_pane_suffix,
    )


def _text_only_png() -> bytes:
    """A mostly white page with a few lines of text."""
    image = Image.new("RGB", (800, 600), "white")
    ImageDraw.Draw(image).rectangle((20, 20, 300, 40), fill="black")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _busy_png() -> bytes:
    """A chart-like page with plenty of varied content."""
    image = Image.new("RGB", (800, 600), "white")
    draw = ImageDraw.Draw(image)
    for index in range(40):
        draw.rectangle(
            (index * 20, 600 - index * 13, index * 20 + 12, 600),
            fill=(index * 6 % 256, 80, 255 - index * 5),
        )
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class TestEmptyTabReportCapture:
    """Reports on a selected tab without charts must finish and stay bounded."""

    _base_config = {
        **TestWebDriverPlaywrightChartReadiness._base_config,
        "SCREENSHOT_LOAD_WAIT": 5,
    }

    @staticmethod
    def _make_pw_mocks_for(mock_browser_manager):
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_browser_manager.get_browser.return_value.new_context.return_value = (
            mock_context
        )
        mock_context.new_page.return_value = mock_page
        mock_page.locator.return_value = MagicMock()
        return mock_context, mock_page

    @staticmethod
    def _evaluate(holder_states=()):
        def evaluate(script, *_args):
            if 'querySelectorAll(".chart-container")' in script:
                return 0
            if "const target" in script:
                return 1000
            if "scrollWidth" in script:
                return {"width": 800, "height": 1000, "left": 0, "top": 0}
            if "unready.length === 0" in script:
                return True
            return list(holder_states)

        return evaluate

    def _capture(
        self,
        mock_app,
        mock_browser_manager,
        context: ReportExecutionContext,
        *,
        wait_side_effect=None,
        tiled: bool = False,
        **driver_kwargs,
    ):
        mock_app.config = {**self._base_config, "SCREENSHOT_TILED_ENABLED": tiled}
        browser_context, page = self._make_pw_mocks_for(mock_browser_manager)
        page.screenshot.return_value = _text_only_png()
        page.evaluate.side_effect = self._evaluate()
        if wait_side_effect is not None:
            page.wait_for_function.side_effect = wait_side_effect
        with patch.object(WebDriverPlaywright, "auth", return_value=browser_context):
            result = WebDriverPlaywright("chrome", **driver_kwargs).get_screenshot(
                "http://example.com",
                "standalone",
                MagicMock(),
                report_execution_context=context,
            )
        return result, page

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_standard_path_captures_empty_tab_with_capped_waits(
        self, mock_app, mock_browser_manager
    ) -> None:
        context = _roomy_report_context(empty_tab_pane_suffix="1")

        result, page = self._capture(mock_app, mock_browser_manager, context)

        assert result == _text_only_png()
        predicates = [call.args[0] for call in page.wait_for_function.call_args_list]
        assert any(
            "emptyPaneReady" in p and "__supersetCaptureReadiness" in p
            for p in predicates
        )
        layout_call, *capped_calls = [
            call
            for call in page.wait_for_function.call_args_list
            if call.kwargs.get("timeout") is not None
        ]
        # Bootstrap keeps the budget; every wait after the layout is capped.
        assert layout_call.args[0] == REPORT_LAYOUT_READY_JS
        assert layout_call.kwargs["timeout"] > 5_000
        assert capped_calls
        assert max(call.kwargs["timeout"] for call in capped_calls) <= 5_000

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_zero_holder_cap_is_not_applied_without_suffix(
        self, mock_app, mock_browser_manager
    ) -> None:
        """Without a known-empty tab, mounted-but-slow charts keep the budget."""
        context = _roomy_report_context()
        mock_app.config = {**self._base_config, "SCREENSHOT_TILED_ENABLED": False}
        browser_context, page = self._make_pw_mocks_for(mock_browser_manager)
        page.screenshot.return_value = _busy_png()
        page.evaluate.side_effect = self._evaluate(
            [{"chartId": "7", "state": "rendered"}]
        )
        with patch.object(WebDriverPlaywright, "auth", return_value=browser_context):
            WebDriverPlaywright("chrome").get_screenshot(
                "http://example.com",
                "standalone",
                MagicMock(),
                report_execution_context=context,
            )

        by_predicate = {
            call.args[0]: call.kwargs.get("timeout")
            for call in page.wait_for_function.call_args_list
            if call.kwargs.get("timeout") is not None
        }
        assert by_predicate[CHART_HOLDERS_MOUNTED_JS] <= 5_000
        readiness = [
            timeout
            for predicate, timeout in by_predicate.items()
            if "unready.length === 0" in predicate
            and "__supersetCaptureReadiness" not in predicate
        ]
        assert readiness
        assert min(readiness) > 5_000

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_never_mounted_stage_raises_bounded_timeout(
        self, mock_app, mock_browser_manager
    ) -> None:
        from superset.utils.screenshot_utils import ChartHoldersNeverMountedError
        from superset.utils.webdriver import PlaywrightTimeout

        wait = MagicMock(side_effect=_layout_ready_then(PlaywrightTimeout("never")))

        with pytest.raises(ChartHoldersNeverMountedError):
            self._capture(
                mock_app,
                mock_browser_manager,
                _roomy_report_context(),
                wait_side_effect=wait,
            )

        (layout_call, mount_call) = wait.call_args_list
        assert layout_call.args[0] == REPORT_LAYOUT_READY_JS
        assert mount_call.args[0] == CHART_HOLDERS_MOUNTED_JS
        assert mount_call.kwargs["timeout"] == 5_000

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_slow_layout_keeps_budget_and_readiness_is_rederived(
        self, mock_app, mock_browser_manager
    ) -> None:
        """Bootstrap slower than load_wait succeeds; later waits use what is left."""
        now = [0.0]
        context = replace(
            _roomy_report_context(),
            deadline=ReportExecutionDeadline(
                total_seconds=3600, started_at=0, _clock=lambda: now[0]
            ),
        )
        timeouts: dict[str, float] = {}

        def wait(predicate, **kwargs):
            timeouts.setdefault(predicate, kwargs.get("timeout"))
            if predicate == REPORT_LAYOUT_READY_JS:
                now[0] += 1000  # layout renders long after SCREENSHOT_LOAD_WAIT

        mock_app.config = {**self._base_config, "SCREENSHOT_TILED_ENABLED": False}
        browser_context, page = self._make_pw_mocks_for(mock_browser_manager)
        page.screenshot.return_value = _busy_png()
        page.evaluate.side_effect = self._evaluate(
            [{"chartId": "7", "state": "rendered"}]
        )
        page.wait_for_function.side_effect = wait
        with patch.object(WebDriverPlaywright, "auth", return_value=browser_context):
            result = WebDriverPlaywright("chrome").get_screenshot(
                "http://example.com",
                "standalone",
                MagicMock(),
                report_execution_context=context,
            )

        assert result == _busy_png()
        assert timeouts[REPORT_LAYOUT_READY_JS] > 5_000
        assert timeouts[CHART_HOLDERS_MOUNTED_JS] == 5_000
        readiness = next(
            timeout
            for predicate, timeout in timeouts.items()
            if "unready.length === 0" in predicate
            and "__supersetCaptureReadiness" not in predicate
        )
        assert readiness == pytest.approx((3600 - 210 - 1000) * 1000)

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_layout_never_rendering_keeps_base_timeout(
        self, mock_app, mock_browser_manager
    ) -> None:
        """No layout within the budget raises the plain timeout, as before."""
        from superset.utils.screenshot_utils import ChartHoldersNeverMountedError
        from superset.utils.webdriver import PlaywrightTimeout

        wait = MagicMock(side_effect=PlaywrightTimeout("no layout"))

        with pytest.raises(PlaywrightTimeout) as exc_info:
            self._capture(
                mock_app,
                mock_browser_manager,
                _roomy_report_context(),
                wait_side_effect=wait,
            )

        assert not isinstance(exc_info.value, ChartHoldersNeverMountedError)
        (layout_call,) = wait.call_args_list
        assert layout_call.args[0] == REPORT_LAYOUT_READY_JS
        assert layout_call.kwargs["timeout"] == pytest.approx(3_390_000)

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_crashed_page_ends_layout_wait_with_friendly_error(
        self, mock_app, mock_browser_manager
    ) -> None:
        """An error boundary never yields a layout; it must not hold the worker."""
        from superset.utils.screenshot_utils import (
            ChartHoldersNeverMountedError,
            DashboardRenderCrashedError,
            REPORT_LAYOUT_READY_JS,
        )

        mock_app.config = {**self._base_config, "SCREENSHOT_TILED_ENABLED": False}
        browser_context, page = self._make_pw_mocks_for(mock_browser_manager)
        page.evaluate.side_effect = self._evaluate()
        page.wait_for_function.return_value.json_value.return_value = "crashed"
        with (
            patch.object(WebDriverPlaywright, "auth", return_value=browser_context),
            pytest.raises(DashboardRenderCrashedError) as exc_info,
        ):
            WebDriverPlaywright("chrome").get_screenshot(
                "http://example.com",
                "standalone",
                MagicMock(),
                report_execution_context=_roomy_report_context(),
            )

        assert isinstance(exc_info.value, ChartHoldersNeverMountedError)
        (layout_call,) = page.wait_for_function.call_args_list
        assert layout_call.args[0] == REPORT_LAYOUT_READY_JS
        page.screenshot.assert_not_called()

    @pytest.mark.parametrize("suffix", [None, "GRID_ID"])
    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_whole_dashboard_slice_count_only_forces_tiling_without_suffix(
        self, mock_app, mock_browser_manager, suffix
    ) -> None:
        context = _roomy_report_context(
            expected_chart_count=30, empty_tab_pane_suffix=suffix
        )
        with patch("superset.utils.webdriver.take_tiled_screenshot") as tiled:
            tiled.return_value = _text_only_png()
            result, _page = self._capture(
                mock_app, mock_browser_manager, context, tiled=True
            )

        assert tiled.called is (suffix is None)
        assert result == _text_only_png()

    @patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True)
    @patch("superset.utils.webdriver._browser_manager")
    @patch("superset.utils.webdriver.app")
    def test_mount_prewait_is_skipped_for_complete_capture_without_report(
        self, mock_app, mock_browser_manager
    ) -> None:
        """Zero holders is a valid state for API/thumbnail/complete captures."""
        mock_app.config = {**self._base_config, "SCREENSHOT_TILED_ENABLED": False}
        browser_context, page = self._make_pw_mocks_for(mock_browser_manager)
        page.screenshot.return_value = _png("black")
        page.evaluate.side_effect = self._evaluate()
        with patch.object(WebDriverPlaywright, "auth", return_value=browser_context):
            WebDriverPlaywright("chrome", require_complete_capture=True).get_screenshot(
                "http://example.com", "standalone", MagicMock()
            )
            WebDriverPlaywright("chrome").get_screenshot(
                "http://example.com", "standalone", MagicMock()
            )

        predicates = [call.args[0] for call in page.wait_for_function.call_args_list]
        assert CHART_HOLDERS_MOUNTED_JS not in predicates


def test_browser_manager_starts_and_reuses_driver() -> None:
    """The default lifecycle hook preserves shared-browser startup and cleanup."""
    manager = _PlaywrightBrowserManager()
    with patch("superset.utils.webdriver.sync_playwright") as factory:
        playwright = factory.return_value.start.return_value
        browser = playwright.chromium.launch.return_value
        assert manager.get_browser(["--example"]) is browser
        assert manager.get_browser(["--example"]) is browser
        factory.return_value.start.assert_called_once_with()
        playwright.chromium.launch.assert_called_once_with(args=["--example"])
        manager._cleanup()
        browser.close.assert_called_once_with()
        playwright.stop.assert_called_once_with()

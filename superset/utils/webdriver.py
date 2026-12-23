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

from __future__ import annotations

import atexit
import logging
import threading
import time
from abc import ABC, abstractmethod
from enum import Enum
from typing import Any, TYPE_CHECKING

from flask import current_app as app

from superset.extensions import machine_auth_provider_factory
from superset.utils.report_execution import (
    CHART_HOLDER_SEMANTIC_POLICY,
    ChartHolderDiagnostics,
    ReportExecutionContext,
    TERMINAL_CHART_HOLDER_STATES,
)
from superset.utils.screenshot_utils import (
    _stable_readiness_js,
    BrowserCrashedError,
    CHART_CONTAINER_HAS_RENDERED_CONTENT_JS,
    CHART_CONTAINER_READY_JS,
    CHART_CONTAINER_STATE_JS,
    CHART_HOLDERS_READY_JS,
    ChartHoldersNeverMountedError,
    DASHBOARD_ALL_CHART_HOLDERS_READY_JS,
    DASHBOARD_LAYOUT_READY_JS,
    EXPAND_CHART_TABLE_CLIP_JS,
    expand_chart_table_max_pixels,
    EXPAND_SCROLLABLE_CONTENT_JS,
    EXPAND_SCROLLABLE_CONTENT_MAX_WAIT_SECONDS,
    FIND_ALL_CHART_HOLDER_STATES_JS,
    FIND_ALL_UNREADY_CHART_HOLDERS_JS,
    FIND_CHART_HOLDER_STATES_JS,
    FORCE_ALL_CHART_HOLDERS_IN_VIEW_JS,
    get_screenshot_blankness_metrics,
    is_browser_crash,
    raise_if_dashboard_crashed,
    REPORT_CAPTURE_READINESS_STABILITY_MS,
    REPORT_HAS_RENDERED_CHART_HOLDERS_JS,
    REPORT_LAYOUT_READY_JS,
    report_mounted_js,
    report_ready_js,
    resolve_screenshot_task_budget_seconds,
    ScreenshotBlankCaptureError,
    ScreenshotCaptureReadinessChangedError,
    ScreenshotTaskBudgetExceededError,
    STABLE_CHART_CONTAINER_READY_JS,
    STABLE_DASHBOARD_ALL_CHART_HOLDERS_READY_JS,
    take_tiled_screenshot,
    TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS,
    trim_report_screenshot_to_content,
    validate_report_screenshot,
    wait_for_stable_readiness,
)
from superset.utils.urls import sanitize_url_for_logging

WindowSize = tuple[int, int]
logger = logging.getLogger(__name__)

# Installation hint for the one failure that carries no error of its own: the
# Playwright import failed, so there is nothing to report but this. Launch
# failures raise Playwright's own error instead, which already says whether the
# browser binary is missing and which command installs it.
PLAYWRIGHT_INSTALL_MESSAGE = (
    "Install Playwright and Chromium with: "
    "pip install playwright && playwright install chromium"
)


if TYPE_CHECKING:
    from typing import Any

    from flask_appbuilder.security.sqla.models import User

try:
    from playwright.sync_api import (
        BrowserContext,
        Error as PlaywrightError,
        Locator,
        Page,
        sync_playwright,
        TimeoutError as PlaywrightTimeout,
    )
except ImportError:
    from typing import Any

    # Define dummy classes when playwright is not available. The exception
    # types are shared with screenshot_utils so subclasses raised there are
    # caught by handlers here.
    BrowserContext = Any

    from superset.utils.screenshot_utils import (  # noqa: F401
        PlaywrightError,
        PlaywrightTimeout,
    )

    Locator = Any
    Page = Any
    sync_playwright = None


def check_playwright_availability() -> bool:
    """Check Playwright availability by verifying the module is importable."""
    return sync_playwright is not None


PLAYWRIGHT_AVAILABLE = check_playwright_availability()


class _PlaywrightBrowserManager:
    """Manages a long-lived Playwright browser instance per worker process.

    In Celery's prefork model, each worker process runs tasks sequentially,
    so a single browser instance per process is safe and avoids the overhead
    of launching/destroying Chromium on every screenshot task. Each task
    creates a lightweight, isolated browser context instead of a full browser.

    Playwright's sync API drives one asyncio event loop per OS thread and this
    manager keeps one Playwright instance per process, so neither tolerates
    concurrent use. On green-thread pools (gevent, eventlet) every task shares
    the thread, and without serialization a second screenshot fails at once
    with "Playwright Sync API inside the asyncio loop", or a cache warmup's
    cleanup closes the browser under a report that is still capturing. The
    lock below makes those callers wait for each other; on the prefork pool it
    is never contended.
    """

    def __init__(self) -> None:
        self._playwright: Any = None
        self._browser: Any = None
        self._lock = threading.RLock()
        # Greenlet that started Playwright: only it can stop it (see _cleanup).
        self._owner: Any = None

    def exclusive(self) -> threading.RLock:
        """Lock to hold around any use of the browser or of Playwright."""
        return self._lock

    def _start_playwright(self) -> Any:
        """Start the driver before launching a browser, allowing lifecycle hooks."""
        return sync_playwright().start()

    def get_browser(self, browser_args: list[str]) -> Any:
        """Return a reusable browser, creating one if needed."""
        with self._lock:
            if self._browser is not None and self._browser.is_connected():
                return self._browser

            self._cleanup()
            if self._playwright is not None:
                # Kept by a cleanup from another greenlet; reuse the driver.
                try:
                    self._browser = self._playwright.chromium.launch(args=browser_args)
                    return self._browser
                except Exception:  # noqa: BLE001
                    self._playwright = None
            from greenlet import getcurrent

            self._playwright = self._start_playwright()
            self._owner = getcurrent()
            self._browser = self._playwright.chromium.launch(args=browser_args)
            return self._browser

    def _cleanup(self) -> None:
        with self._lock:
            if self._browser is not None:
                try:
                    self._browser.close()
                except Exception:  # noqa: S110
                    pass
                self._browser = None
            if self._playwright is not None:
                from greenlet import getcurrent

                # stop() returns through the greenlet that started Playwright.
                # On green-thread pools that is usually a finished task, so a
                # stop() from any other greenlet never returns and this lock
                # stays held. Only the starting greenlet stops the driver;
                # get_browser reuses a kept one.
                if self._owner is getcurrent():
                    try:
                        self._playwright.stop()
                    except Exception:  # noqa: S110
                        pass
                    self._playwright = None
                    self._owner = None

    def _cleanup_at_exit(self, timeout: float = 30) -> None:
        """Cleanup for interpreter shutdown: never hang on a lock that an
        abandoned task still holds; the OS reclaims the browser anyway."""
        if not self._lock.acquire(timeout=timeout):
            return
        try:
            self._cleanup()
        finally:
            self._lock.release()


_browser_manager = _PlaywrightBrowserManager()
atexit.register(_browser_manager._cleanup_at_exit)


class DashboardStandaloneMode(Enum):
    HIDE_NAV = 1
    HIDE_NAV_AND_TITLE = 2
    REPORT = 3


class ChartStandaloneMode(Enum):
    SHOW_NAV = 0
    HIDE_NAV = 1
    HIDE_NAV_SHOW_CONTROLS = 2
    # Report/thumbnail captures, mirroring DashboardStandaloneMode.REPORT. Kept
    # distinct from HIDE_NAV so the frontend can tell an automated capture from a
    # live chart-only embed: ECharts suppresses animation for captures only, and
    # treating a live embed as a capture would disable its animation too.
    REPORT = 3


# pylint: disable=too-few-public-methods
class WebDriverProxy(ABC):
    def __init__(self, driver_type: str, window: WindowSize | None = None):
        self._driver_type = driver_type
        self._window: WindowSize = window or (800, 600)
        self._screenshot_locate_wait = app.config["SCREENSHOT_LOCATE_WAIT"]
        self._screenshot_load_wait = app.config["SCREENSHOT_LOAD_WAIT"]

    @abstractmethod
    def get_screenshot(
        self,
        url: str,
        element_name: str,
        user: User | None = None,
        log_context: str | None = None,
        report_execution_context: ReportExecutionContext | None = None,
    ) -> bytes | None:
        """
        Run webdriver and return a screenshot

        :param log_context: Optional identifier (e.g. report execution id, or
            a cache key for thumbnails) included in log lines for tracing.
        """


class WebDriverPlaywright(WebDriverProxy):
    def __init__(
        self,
        driver_type: str,
        window: WindowSize | None = None,
        *,
        require_complete_capture: bool = False,
        trim_to_content: bool = False,
        browser_manager: _PlaywrightBrowserManager | None = None,
    ) -> None:
        super().__init__(driver_type, window)
        self._browser_manager = browser_manager or _browser_manager
        self._require_complete_capture = require_complete_capture
        self._trim_to_content = trim_to_content

    @staticmethod
    def auth(user: User, context: BrowserContext) -> BrowserContext:
        return machine_auth_provider_factory.instance.authenticate_browser_context(
            context, user
        )

    @staticmethod
    def find_unexpected_errors(page: Page, log_context: str | None = None) -> list[str]:
        error_messages = []
        context_suffix = f" [{log_context}]" if log_context else ""

        try:
            alert_divs = page.get_by_role("alert").all()

            logger.debug(
                "%i alert elements have been found in the screenshot%s",
                len(alert_divs),
                context_suffix,
            )

            for alert_div in alert_divs:
                # See More button
                alert_div.get_by_role("button").click()

                # wait for modal to show up
                page.locator(".ant-modal-container").wait_for(state="visible")
                err_msg_div = page.locator(".ant-modal-container .ant-modal-body")
                #
                # # collect error message
                error_messages.append(err_msg_div.text_content())
                #
                # # Use HTML so that error messages are shown in the same style (color)
                error_as_html = err_msg_div.inner_html().replace("'", "\\'")
                #
                # # close modal after collecting error messages
                page.locator(".ant-modal-container .ant-modal-close").click()
                #
                # # wait until the modal becomes invisible
                page.locator(".ant-modal-container").wait_for(state="detached")
                try:
                    # Even if some errors can't be updated in the screenshot,
                    # keep all the errors in the server log and do not fail the loop
                    alert_div.evaluate(
                        "(node, error_html) => node.innerHtml = error_html",
                        [error_as_html],
                    )
                except PlaywrightError:
                    logger.exception(
                        "Failed to update error messages using alert_div%s",
                        context_suffix,
                    )
        except PlaywrightError:
            logger.exception("Failed to capture unexpected errors%s", context_suffix)

        return error_messages

    @staticmethod
    def _get_screenshot(
        page: Page,
        element: Locator,
        element_name: str,
        timeout_seconds: float | None = None,
    ) -> bytes:
        timeout_kwargs = (
            {"timeout": timeout_seconds * 1000} if timeout_seconds is not None else {}
        )
        if element_name == "standalone":
            return page.screenshot(full_page=True, **timeout_kwargs)
        else:
            return element.screenshot(**timeout_kwargs)

    @staticmethod
    def _get_validated_screenshot(  # noqa: C901
        page: Page,
        element: Locator,
        element_name: str,
        log_context: str | None,
        report_execution_context: ReportExecutionContext | None,
        *,
        validate_rendered_content: bool = False,
        require_complete_capture: bool = False,
        load_wait_seconds: float = 60.0,
        capture_wait_seconds: float = 60.0,
        task_deadline: float | None = None,
    ) -> bytes:
        """Capture a standard screenshot and reject incomplete rendered output."""

        context_suffix = f" [{log_context}]" if log_context else ""
        # Readiness may legitimately consume its full configured wait. Keep all
        # retries bounded by one deadline while reserving one browser-operation
        # timeout for capture/repaint after readiness becomes stable.
        api_capture_deadline: float | None = None
        if require_complete_capture and report_execution_context is None:
            local_capture_deadline = (
                time.monotonic() + load_wait_seconds + capture_wait_seconds
            )
            api_capture_deadline = (
                min(local_capture_deadline, task_deadline)
                if task_deadline is not None
                else local_capture_deadline
            )

        def api_capture_timeout(
            phase: str,
            requested_seconds: float | None = None,
        ) -> float | None:
            if api_capture_deadline is None:
                return requested_seconds
            remaining_seconds = api_capture_deadline - time.monotonic()
            if remaining_seconds <= 0:
                raise ScreenshotTaskBudgetExceededError(
                    f"Screenshot capture budget exhausted before {phase}"
                )
            if requested_seconds is None:
                return remaining_seconds
            return min(requested_seconds, remaining_seconds)

        for attempt in range(1, TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS + 1):
            if report_execution_context or require_complete_capture:
                stable_timeout = (
                    report_execution_context.deadline.timeout_seconds(
                        "capture_readiness_stability",
                        requested_seconds=(
                            load_wait_seconds
                            if report_execution_context.empty_tab_pane_suffix
                            else None
                        ),
                        reserve_seconds=(
                            report_execution_context.readiness_reserve_seconds
                        ),
                    )
                    if report_execution_context
                    else api_capture_timeout(
                        "capture_readiness_stability",
                        load_wait_seconds,
                    )
                )
                assert stable_timeout is not None
                if element_name == "chart-container":
                    capture_readiness_predicate = CHART_CONTAINER_READY_JS
                    stable_predicate = STABLE_CHART_CONTAINER_READY_JS
                elif require_complete_capture:
                    capture_readiness_predicate = DASHBOARD_ALL_CHART_HOLDERS_READY_JS
                    stable_predicate = STABLE_DASHBOARD_ALL_CHART_HOLDERS_READY_JS
                else:
                    capture_readiness_predicate = report_ready_js(
                        True,
                        report_execution_context.empty_tab_pane_suffix
                        if report_execution_context
                        else None,
                    )
                    stable_predicate = _stable_readiness_js(capture_readiness_predicate)
                try:
                    waited_for_stability = wait_for_stable_readiness(
                        page,
                        stable_predicate,
                        stable_timeout,
                    )
                    if require_complete_capture and not waited_for_stability:
                        raise ScreenshotTaskBudgetExceededError(
                            "Screenshot task budget cannot satisfy capture "
                            "readiness stability"
                        )
                    logger.info(
                        "report_capture_readiness_stable capture=standard "
                        "attempt=%s/%s stability_ms=%s skipped=%s%s",
                        attempt,
                        TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS,
                        REPORT_CAPTURE_READINESS_STABILITY_MS,
                        not waited_for_stability,
                        context_suffix,
                    )
                except PlaywrightTimeout:
                    logger.warning(
                        "report_capture_readiness_changed capture=standard "
                        "attempt=%s/%s%s; aborting before capture or delivery",
                        attempt,
                        TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS,
                        context_suffix,
                        exc_info=True,
                    )
                    raise
            capture_timeout = (
                report_execution_context.deadline.timeout_seconds(
                    "screenshot_capture",
                    reserve_seconds=(
                        report_execution_context.post_capture_reserve_seconds
                    ),
                )
                if report_execution_context
                else api_capture_timeout("screenshot_capture")
            )
            capture_started_at = time.monotonic()
            image = WebDriverPlaywright._get_screenshot(
                page,
                element,
                element_name,
                timeout_seconds=capture_timeout,
            )
            capture_elapsed = time.monotonic() - capture_started_at
            if require_complete_capture and not bool(
                page.evaluate(capture_readiness_predicate)
            ):
                logger.warning(
                    "report_capture_readiness_changed capture=standard "
                    "attempt=%s/%s%s; discarding candidate captured during a "
                    "render transition",
                    attempt,
                    TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS,
                    context_suffix,
                )
                if attempt == TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS:
                    raise ScreenshotCaptureReadinessChangedError(
                        "Dashboard readiness changed during standard screenshot "
                        f"capture after {attempt} attempts"
                    )
                continue
            if (report_execution_context is None and not validate_rendered_content) or (
                report_execution_context is not None
                and not report_execution_context.validate_for_delivery
            ):
                return image

            blankness = get_screenshot_blankness_metrics(image)
            try:
                has_rendered_content = bool(
                    page.evaluate(
                        CHART_CONTAINER_HAS_RENDERED_CONTENT_JS
                        if element_name == "chart-container"
                        else REPORT_HAS_RENDERED_CHART_HOLDERS_JS
                    )
                )
            except PlaywrightError as ex:
                if is_browser_crash(ex):
                    first_line = str(ex).partition("\n")[0]
                    raise BrowserCrashedError(
                        "Browser crashed while checking the rendered content "
                        f"(possibly out of memory): {first_line}"
                    ) from ex
                has_rendered_content = False
                logger.warning(
                    "report_capture_content_state_failed capture=standard%s",
                    context_suffix,
                    exc_info=True,
                )
                if report_execution_context:
                    report_execution_context.reject_capture("content_state_unknown")
                    raise ScreenshotBlankCaptureError(
                        "Unable to establish capture content state"
                    ) from ex
                if require_complete_capture:
                    raise
            is_blank = has_rendered_content and blankness.is_blank
            logger.info(
                "report_capture_validation capture=standard attempt=%s/%s "
                "capture_elapsed_seconds=%.2f has_rendered_content=%s is_blank=%s "
                "dominant_pixel_ratio=%.5f near_white_pixel_ratio=%.5f "
                "mean_luminance=%.2f luminance_stddev=%.2f entropy=%.3f "
                "structural_edge_ratio=%.5f%s",
                attempt,
                TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS,
                capture_elapsed,
                has_rendered_content,
                is_blank,
                blankness.dominant_pixel_ratio,
                blankness.near_white_pixel_ratio,
                blankness.mean_luminance,
                blankness.luminance_stddev,
                blankness.entropy,
                blankness.structural_edge_ratio,
                context_suffix,
            )
            if not is_blank:
                if blankness.is_blank and report_execution_context:
                    validate_report_screenshot(
                        image,
                        report_execution_context,
                        content_validated=True,
                    )
                return image

            logger.warning(
                "report_capture_blank_standard attempt=%s/%s "
                "capture_elapsed_seconds=%.2f dominant_pixel_ratio=%.5f "
                "near_white_pixel_ratio=%.5f mean_luminance=%.2f "
                "luminance_stddev=%.2f entropy=%.3f structural_edge_ratio=%.5f%s",
                attempt,
                TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS,
                capture_elapsed,
                blankness.dominant_pixel_ratio,
                blankness.near_white_pixel_ratio,
                blankness.mean_luminance,
                blankness.luminance_stddev,
                blankness.entropy,
                blankness.structural_edge_ratio,
                context_suffix,
            )
            if attempt == TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS:
                if report_execution_context:
                    report_execution_context.reject_capture("blank_standard")
                raise ScreenshotBlankCaptureError(
                    "Chromium returned a blank standard screenshot "
                    f"after {attempt} attempts"
                )
            repaint_timeout = (
                report_execution_context.deadline.timeout_seconds(
                    "screenshot_repaint",
                    requested_seconds=5.0,
                    reserve_seconds=(
                        report_execution_context.post_capture_reserve_seconds
                    ),
                )
                if report_execution_context
                else api_capture_timeout("screenshot_repaint", 5.0)
            )
            assert repaint_timeout is not None
            try:
                page.bring_to_front()
                page.evaluate(
                    """() => {
                        window.scrollBy(0, 1);
                        window.scrollBy(0, -1);
                        window.__supersetRepaintComplete = false;
                        requestAnimationFrame(() => requestAnimationFrame(() => {
                            window.__supersetRepaintComplete = true;
                        }));
                    }"""
                )
                page.wait_for_function(
                    "() => window.__supersetRepaintComplete === true",
                    timeout=repaint_timeout * 1000,
                )
            except PlaywrightError:
                logger.warning(
                    "report_capture_repaint_timeout capture=standard attempt=%s/%s%s",
                    attempt,
                    TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS,
                    context_suffix,
                    exc_info=True,
                )

        raise AssertionError("standard screenshot retry loop did not return or raise")

    @staticmethod
    def _expand_scrollable_content(
        page: Page,
        log_context: str | None = None,
        report_execution_context: ReportExecutionContext | None = None,
        element_name: str | None = None,
    ) -> None:
        """
        Un-clip chart content that is fully present in the DOM but visually
        cropped by a fixed height + internal scrollbar (e.g. a table taller
        than the space its dashboard tile gives it) before the page is
        captured.

        When the capture target is a single chart (`element_name` is
        "chart-container"), table content clipped by class-styled containers
        is un-clipped as well, up to `expand_chart_table_max_pixels()` device
        pixels -- content past that height is truncated by design, because an
        unbounded capture is rejected outright as a decompression bomb.
        Dashboard captures never run that extra step.

        The ag-Grid branch of this step polls for a stable row count, so it
        is bounded by the report's own deadline the same way every other
        wait in this method is, rather than an unconditional fixed sleep.

        Best-effort: a failure here should not abort the screenshot, since a
        clipped-but-present capture beats none at all.
        """
        max_wait_seconds = (
            report_execution_context.deadline.timeout_seconds(
                "scrollable_content_expansion",
                requested_seconds=EXPAND_SCROLLABLE_CONTENT_MAX_WAIT_SECONDS,
                reserve_seconds=report_execution_context.readiness_reserve_seconds,
            )
            if report_execution_context
            else EXPAND_SCROLLABLE_CONTENT_MAX_WAIT_SECONDS
        )
        try:
            page.evaluate(EXPAND_SCROLLABLE_CONTENT_JS, max_wait_seconds * 1000)
        except PlaywrightError:
            logger.warning(
                "Failed to expand scrollable chart content before screenshot%s",
                f" [{log_context}]" if log_context else "",
                exc_info=True,
            )
        if element_name != "chart-container":
            return
        try:
            page.evaluate(EXPAND_CHART_TABLE_CLIP_JS, expand_chart_table_max_pixels())
        except PlaywrightError:
            logger.warning(
                "Failed to expand clipped table content before screenshot%s",
                f" [{log_context}]" if log_context else "",
                exc_info=True,
            )

    @staticmethod
    def _wait_for_charts_ready(  # noqa: C901
        page: Page,
        url: str,
        load_wait: int,
        element_name: str,
        log_context: str | None = None,
        screenshot_started_at: float | None = None,
        report_execution_context: ReportExecutionContext | None = None,
        require_complete_capture: bool = False,
    ) -> None:
        """
        Wait for every viewport-visible chart holder to reach a terminal state
        (rendered, or errored/empty) before taking a standard (non-tiled)
        screenshot.

        Uses the same positive readiness predicate as the tiled screenshot
        path (see `take_tiled_screenshot` in screenshot_utils.py, #42119)
        instead of checking for the mere absence of a `.loading` element: a
        chart holder that hasn't mounted anything yet (no spinner, no
        rendered content -- e.g. in the gap between page-load completing and
        React/query bootstrap) would otherwise satisfy an absence-of-spinner
        check immediately, producing a silently blank screenshot with no
        timeout, warning, or error anywhere.

        Scoped to viewport-intersecting chart holders only, same as the tiled
        path: this method's caller never resizes the browser viewport to the
        full dashboard height before capturing, so DashboardVirtualization
        placeholders below the fold haven't mounted anything real yet by
        design and must not block this wait.
        """
        task_budget: float | None
        remaining_budget: float | None
        if report_execution_context:
            log_context = report_execution_context.log_context
        context_suffix = f" [{log_context}]" if log_context else ""
        strict_dashboard_capture = element_name == "standalone" and (
            report_execution_context is not None or require_complete_capture
        )
        initial_chart_holder_states = page.evaluate(FIND_CHART_HOLDER_STATES_JS)
        initial_unready_chart_holders = [
            holder
            for holder in initial_chart_holder_states
            if holder.get("state") not in TERMINAL_CHART_HOLDER_STATES
        ]
        initial_diagnostics = ChartHolderDiagnostics.from_holder_states(
            initial_chart_holder_states
        )
        initial_semantic_success = (
            initial_diagnostics.semantic_success
            if element_name == "standalone"
            else None
        )
        expected_holders = (
            report_execution_context.expected_chart_count
            if report_execution_context
            else None
        )
        deadline = (
            report_execution_context.deadline if report_execution_context else None
        )
        deadline_elapsed = deadline.elapsed_seconds if deadline else None
        deadline_remaining = deadline.remaining_seconds if deadline else None
        logger.info(
            "report_readiness_poll url=%s expected_holders=%s mounted_holders=%s "
            "ready_holders=%s rendered_holders=%s empty_holders=%s "
            "error_holders=%s virtualized_holders=%s unready_holders=%s "
            "semantic_success=%s semantic_policy=%s elapsed_seconds=%s "
            "remaining_seconds=%s%s states=%s",
            url,
            expected_holders,
            initial_diagnostics.mounted_holders,
            initial_diagnostics.ready_holders,
            initial_diagnostics.rendered_holders,
            initial_diagnostics.empty_holders,
            initial_diagnostics.error_holders,
            initial_diagnostics.virtualized_holders,
            initial_diagnostics.unready_holders,
            initial_semantic_success,
            CHART_HOLDER_SEMANTIC_POLICY,
            f"{deadline_elapsed:.2f}" if deadline_elapsed is not None else None,
            f"{deadline_remaining:.2f}" if deadline_remaining is not None else None,
            context_suffix,
            initial_chart_holder_states,
        )
        if element_name == "standalone" and not initial_chart_holder_states:
            logger.info(
                "report_readiness_waiting_for_mount url=%s expected_holders=%s "
                "mounted_holders=0 ready_holders=0 elapsed_seconds=%s "
                "remaining_seconds=%s%s",
                url,
                expected_holders,
                f"{deadline_elapsed:.2f}" if deadline_elapsed is not None else None,
                (
                    f"{deadline_remaining:.2f}"
                    if deadline_remaining is not None
                    else None
                ),
                context_suffix,
            )
        if initial_unready_chart_holders:
            logger.info(
                "Chart holders not ready before polling at url %s%s: %s",
                url,
                context_suffix,
                initial_unready_chart_holders,
            )
        empty_tab_suffix = (
            report_execution_context.empty_tab_pane_suffix
            if report_execution_context
            else None
        )
        if report_execution_context:
            effective_load_wait = report_execution_context.deadline.timeout_seconds(
                "chart_readiness",
                requested_seconds=float(load_wait) if empty_tab_suffix else None,
                reserve_seconds=report_execution_context.readiness_reserve_seconds,
            )
            task_budget = report_execution_context.deadline.total_seconds
            elapsed = report_execution_context.deadline.elapsed_seconds
            remaining_budget = report_execution_context.deadline.remaining_seconds
        else:
            task_budget = resolve_screenshot_task_budget_seconds(log_context)
            elapsed = (
                max(0.0, time.monotonic() - screenshot_started_at)
                if task_budget is not None and screenshot_started_at is not None
                else 0.0
            )
            remaining_budget = (
                task_budget - elapsed if task_budget is not None else None
            )
            effective_load_wait = (
                min(float(load_wait), remaining_budget)
                if remaining_budget is not None
                else float(load_wait)
            )
            if remaining_budget is not None and effective_load_wait <= 0:
                logger.warning(
                    "Screenshot task budget exhausted before chart readiness wait "
                    "at url %s%s (%.2fs elapsed of %.2fs safe budget); unready chart "
                    "holders (chart id, state): %s; all chart holder states: %s. "
                    "Aborting before capture so cleanup and cache error transition "
                    "can complete.",
                    url,
                    context_suffix,
                    elapsed,
                    task_budget,
                    initial_unready_chart_holders,
                    initial_chart_holder_states,
                )
                raise ScreenshotTaskBudgetExceededError(
                    f"Screenshot task budget of {task_budget:.2f}s exhausted "
                    "before chart readiness"
                )
        logger.debug(
            "Waiting for all chart holders to reach a terminal state at "
            "url: %s (SCREENSHOT_LOAD_WAIT=%ss, effective_wait=%.2fs, "
            "task_budget=%s, elapsed=%.2fs)%s",
            url,
            load_wait,
            effective_load_wait,
            task_budget,
            elapsed,
            context_suffix,
        )
        if element_name == "chart-container":
            readiness_predicate = CHART_CONTAINER_READY_JS
        elif strict_dashboard_capture:
            # This non-tiled path captures the whole element in one shot
            # (`_get_screenshot` uses `full_page=True` / `element.screenshot()`),
            # so below-the-fold holders end up in the image. Force every
            # virtualized row to render up front -- mirroring the client-side
            # "Download as Image/PDF" path -- and then require *all* mounted
            # holders (not just the viewport-visible ones) to reach a terminal
            # state. If an off-screen holder never renders, the wait times out
            # and the report fails loudly instead of silently delivering a
            # blank/partial screenshot as a Success. The tiled path keeps the
            # viewport-scoped predicate because it scrolls each region into view
            # before capturing it.
            page.evaluate(FORCE_ALL_CHART_HOLDERS_IN_VIEW_JS)
            if report_execution_context:
                # Bootstrap (dashboard/charts APIs, native filters that select
                # their first value) gates the layout and keeps the remaining
                # budget. Only "layout rendered, nothing mounted" is bounded,
                # so a layout we cannot reason about never holds a worker for
                # the whole budget. Mounted charts keep the full budget below.
                layout_wait = report_execution_context.deadline.timeout_seconds(
                    "dashboard_layout",
                    reserve_seconds=report_execution_context.readiness_reserve_seconds,
                )
                try:
                    layout_state = page.wait_for_function(
                        REPORT_LAYOUT_READY_JS,
                        timeout=layout_wait * 1000,
                    )
                except PlaywrightTimeout:
                    logger.warning(
                        "report_readiness_terminal url=%s terminal_reason="
                        "layout_timeout effective_wait_seconds=%.2f%s; "
                        "aborting before capture or delivery",
                        url,
                        layout_wait,
                        context_suffix,
                    )
                    raise
                raise_if_dashboard_crashed(layout_state, url, context_suffix)
                mount_wait = report_execution_context.deadline.timeout_seconds(
                    "chart_holder_mount",
                    requested_seconds=float(load_wait),
                    reserve_seconds=report_execution_context.readiness_reserve_seconds,
                )
                try:
                    page.wait_for_function(
                        report_mounted_js(empty_tab_suffix),
                        timeout=mount_wait * 1000,
                    )
                except PlaywrightTimeout:
                    logger.warning(
                        "report_readiness_terminal url=%s terminal_reason="
                        "zero_holders_timeout effective_wait_seconds=%.2f%s; "
                        "aborting before capture or delivery",
                        url,
                        mount_wait,
                        context_suffix,
                    )
                    raise ChartHoldersNeverMountedError(
                        f"No chart holder mounted within {mount_wait:.0f}s"
                    ) from None
                # Re-derive the readiness wait: the stages above consumed part
                # of the budget it was computed from.
                effective_load_wait = report_execution_context.deadline.timeout_seconds(
                    "chart_readiness",
                    requested_seconds=float(load_wait) if empty_tab_suffix else None,
                    reserve_seconds=report_execution_context.readiness_reserve_seconds,
                )
            readiness_predicate = (
                report_ready_js(True, empty_tab_suffix)
                if report_execution_context
                else DASHBOARD_ALL_CHART_HOLDERS_READY_JS
            )
        else:
            # Preserve the thumbnail behavior introduced by #42253. The
            # stricter zero-holder gate is report-specific because an empty
            # dashboard thumbnail is still a valid cache artifact.
            readiness_predicate = CHART_HOLDERS_READY_JS
        try:
            page.wait_for_function(
                readiness_predicate,
                timeout=effective_load_wait * 1000,
            )
        except PlaywrightTimeout:
            if element_name == "chart-container":
                # Chart captures have no dashboard grid holders; the holder
                # counters below would read as vacuous zeros. Log the actual
                # `.chart-container` state instead.
                logger.warning(
                    "report_readiness_terminal url=%s target=chart-container "
                    "container_state=%s elapsed_seconds=%.2f "
                    "remaining_seconds=%s effective_wait_seconds=%.2f%s "
                    "terminal_reason=readiness_timeout; "
                    "aborting before capture or delivery",
                    url,
                    page.evaluate(CHART_CONTAINER_STATE_JS),
                    deadline.elapsed_seconds if deadline else elapsed,
                    (
                        f"{deadline.remaining_seconds:.2f}"
                        if deadline
                        else (
                            f"{remaining_budget:.2f}"
                            if remaining_budget is not None
                            else None
                        )
                    ),
                    effective_load_wait,
                    context_suffix,
                )
                raise
            chart_holder_states = page.evaluate(FIND_CHART_HOLDER_STATES_JS)
            unready_chart_holders = [
                holder
                for holder in chart_holder_states
                if holder.get("state") not in TERMINAL_CHART_HOLDER_STATES
            ]
            diagnostics = ChartHolderDiagnostics.from_holder_states(chart_holder_states)
            semantic_success = (
                diagnostics.semantic_success if element_name == "standalone" else None
            )
            # `FIND_CHART_HOLDER_STATES_JS` short-circuits off-screen holders to
            # "virtualized" (counted as ready above), so on the report path -- a
            # full-page capture that includes below-the-fold holders -- the real
            # culprits (off-screen holders that never rendered) would be hidden.
            # Surface them explicitly using the non-viewport-scoped scan.
            below_fold_unready = (
                page.evaluate(FIND_ALL_UNREADY_CHART_HOLDERS_JS)
                if strict_dashboard_capture
                else unready_chart_holders
            )
            deadline_elapsed = deadline.elapsed_seconds if deadline else elapsed
            deadline_remaining = (
                deadline.remaining_seconds if deadline else remaining_budget
            )
            logger.warning(
                "report_readiness_terminal url=%s expected_holders=%s "
                "mounted_holders=%s ready_holders=%s rendered_holders=%s "
                "empty_holders=%s error_holders=%s virtualized_holders=%s "
                "unready_holders=%s semantic_success=%s semantic_policy=%s "
                "elapsed_seconds=%.2f remaining_seconds=%s "
                "effective_wait_seconds=%.2f%s "
                "terminal_reason=readiness_timeout "
                "unready_holder_states=%s all_unready_holders=%s states=%s; "
                "aborting before capture or delivery",
                url,
                expected_holders,
                diagnostics.mounted_holders,
                diagnostics.ready_holders,
                diagnostics.rendered_holders,
                diagnostics.empty_holders,
                diagnostics.error_holders,
                diagnostics.virtualized_holders,
                diagnostics.unready_holders,
                semantic_success,
                CHART_HOLDER_SEMANTIC_POLICY,
                deadline_elapsed,
                (
                    f"{deadline_remaining:.2f}"
                    if deadline_remaining is not None
                    else None
                ),
                effective_load_wait,
                context_suffix,
                unready_chart_holders,
                below_fold_unready,
                chart_holder_states,
            )
            raise
        if element_name == "chart-container":
            # Chart captures have no dashboard grid holders; the holder
            # counters below would read as vacuous zeros. Log the actual
            # `.chart-container` state instead.
            logger.info(
                "report_readiness_ready url=%s target=chart-container "
                "container_state=%s elapsed_seconds=%.2f remaining_seconds=%s%s",
                url,
                page.evaluate(CHART_CONTAINER_STATE_JS),
                deadline.elapsed_seconds if deadline else elapsed,
                (
                    f"{deadline.remaining_seconds:.2f}"
                    if deadline
                    else (
                        f"{remaining_budget:.2f}"
                        if remaining_budget is not None
                        else None
                    )
                ),
                context_suffix,
            )
            return
        chart_holder_states = page.evaluate(
            FIND_ALL_CHART_HOLDER_STATES_JS
            if strict_dashboard_capture
            else FIND_CHART_HOLDER_STATES_JS
        )
        diagnostics = ChartHolderDiagnostics.from_holder_states(chart_holder_states)
        semantic_success = (
            diagnostics.semantic_success if element_name == "standalone" else None
        )
        deadline_elapsed = deadline.elapsed_seconds if deadline else elapsed
        deadline_remaining = (
            deadline.remaining_seconds if deadline else remaining_budget
        )
        logger.info(
            "report_readiness_ready url=%s expected_holders=%s mounted_holders=%s "
            "ready_holders=%s rendered_holders=%s empty_holders=%s "
            "error_holders=%s virtualized_holders=%s unready_holders=%s "
            "semantic_success=%s semantic_policy=%s elapsed_seconds=%.2f "
            "remaining_seconds=%s%s",
            url,
            expected_holders,
            diagnostics.mounted_holders,
            diagnostics.ready_holders,
            diagnostics.rendered_holders,
            diagnostics.empty_holders,
            diagnostics.error_holders,
            diagnostics.virtualized_holders,
            diagnostics.unready_holders,
            semantic_success,
            CHART_HOLDER_SEMANTIC_POLICY,
            deadline_elapsed,
            (f"{deadline_remaining:.2f}" if deadline_remaining is not None else None),
            context_suffix,
        )
        if diagnostics.error_holders:
            logger.warning(
                "report_semantic_status url=%s expected_holders=%s "
                "rendered_holders=%s empty_holders=%s error_holders=%s "
                "semantic_success=false semantic_policy=%s%s; "
                "capture readiness is satisfied, but the report contains "
                "terminal chart errors",
                url,
                expected_holders,
                diagnostics.rendered_holders,
                diagnostics.empty_holders,
                diagnostics.error_holders,
                CHART_HOLDER_SEMANTIC_POLICY,
                context_suffix,
            )

    def get_screenshot(
        self,
        url: str,
        element_name: str,
        user: User | None = None,
        log_context: str | None = None,
        report_execution_context: ReportExecutionContext | None = None,
    ) -> bytes | None:
        # One screenshot at a time per browser manager; see the manager's doc.
        # The clock is only read when the lock is contended, so an uncontended
        # capture (the prefork pool) runs exactly as before.
        lock = self._browser_manager.exclusive()
        waited_from: float | None = None
        if not lock.acquire(blocking=False):
            waited_from = time.monotonic()
            lock.acquire()
        try:
            if waited_from is not None:
                logger.info(
                    "Waited %.1fs for another screenshot in this process to finish%s",
                    time.monotonic() - waited_from,
                    f" [{log_context}]" if log_context else "",
                )
            return self._get_screenshot_locked(
                url,
                element_name,
                user=user,
                log_context=log_context,
                report_execution_context=report_execution_context,
            )
        finally:
            lock.release()

    def _get_screenshot_locked(  # pylint: disable=too-many-locals, too-many-statements  # noqa: C901
        self,
        url: str,
        element_name: str,
        user: User | None = None,
        log_context: str | None = None,
        report_execution_context: ReportExecutionContext | None = None,
    ) -> bytes | None:
        screenshot_started_at = time.monotonic()
        require_complete_capture = self._require_complete_capture
        task_deadline: float | None = None
        if require_complete_capture and report_execution_context is None:
            task_budget = resolve_screenshot_task_budget_seconds(log_context)
            if task_budget is not None:
                task_deadline = screenshot_started_at + task_budget
        if report_execution_context:
            log_context = report_execution_context.log_context
            report_execution_context.deadline.available_seconds(
                "browser_setup",
                reserve_seconds=report_execution_context.readiness_reserve_seconds,
            )
        context_suffix = f" [{log_context}]" if log_context else ""
        if not PLAYWRIGHT_AVAILABLE:
            raise RuntimeError(
                f"Playwright is required for screenshots. "
                f"{PLAYWRIGHT_INSTALL_MESSAGE}{context_suffix}"
            )

        browser_args = app.config["WEBDRIVER_OPTION_ARGS"]
        try:
            browser = self._browser_manager.get_browser(browser_args)
        except Exception as ex:
            logger.exception(
                "Failed to launch the headless browser with args %s%s",
                browser_args,
                context_suffix,
            )
            raise RuntimeError(
                f"Failed to launch the headless browser for screenshots: "
                f"{ex}{context_suffix}"
            ) from ex
        pixel_density = app.config["WEBDRIVER_WINDOW"].get("pixel_density", 1)
        viewport_height = self._window[1]
        viewport_width = self._window[0]
        context = browser.new_context(
            bypass_csp=True,
            # Requests sent through the context (``route.fetch``) do not go
            # through Chromium, so they only skip certificate checks when the
            # context is told to, as Chromium is by this flag.
            ignore_https_errors="--ignore-certificate-errors" in browser_args,
            viewport={
                "height": viewport_height,
                "width": viewport_width,
            },
            device_scale_factor=pixel_density,
        )
        context.set_default_timeout(app.config["SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT"])
        if user:
            self.auth(user, context)
        page = context.new_page()
        img: bytes | None = None
        try:
            try:
                navigation_timeout = (
                    report_execution_context.deadline.timeout_seconds(
                        "browser_navigation",
                        reserve_seconds=(
                            report_execution_context.readiness_reserve_seconds
                        ),
                    )
                    if report_execution_context
                    else None
                )
                page.goto(
                    url,
                    wait_until=app.config["SCREENSHOT_PLAYWRIGHT_WAIT_EVENT"],
                    **(
                        {"timeout": navigation_timeout * 1000}
                        if navigation_timeout is not None
                        else {}
                    ),
                )
            except PlaywrightTimeout:
                # Navigation tracebacks contain the original URL's credentials.
                logger.warning(
                    "Web event %s not detected. Page %s might not have been fully loaded%s",  # noqa: E501
                    app.config["SCREENSHOT_PLAYWRIGHT_WAIT_EVENT"],
                    sanitize_url_for_logging(url),
                    context_suffix,
                )

            # Only navigation needs the original URL; subsequent uses are diagnostics.
            url = sanitize_url_for_logging(url)
            selenium_headstart = app.config["SCREENSHOT_SELENIUM_HEADSTART"]
            if report_execution_context:
                selenium_headstart = min(
                    selenium_headstart,
                    report_execution_context.deadline.available_seconds(
                        "browser_headstart",
                        reserve_seconds=(
                            report_execution_context.readiness_reserve_seconds
                        ),
                    ),
                )
            logger.debug(
                "Sleeping for %i seconds%s", selenium_headstart, context_suffix
            )
            page.wait_for_timeout(selenium_headstart * 1000)
            element: Locator
            try:
                try:
                    # page didn't load
                    logger.debug(
                        "Wait for the presence of %s at url: %s%s",
                        element_name,
                        url,
                        context_suffix,
                    )
                    element = page.locator(f".{element_name}")
                    element_wait_timeout = (
                        report_execution_context.deadline.timeout_seconds(
                            "dashboard_mount",
                            reserve_seconds=(
                                report_execution_context.readiness_reserve_seconds
                            ),
                        )
                        if report_execution_context
                        else None
                    )
                    element.wait_for(
                        **(
                            {"timeout": element_wait_timeout * 1000}
                            if element_wait_timeout is not None
                            else {}
                        )
                    )
                except PlaywrightTimeout:
                    logger.exception(
                        "Timed out requesting url %s%s", url, context_suffix
                    )
                    raise

                slice_container_elems: list[Locator] = []
                rendered_chart_count = 0
                try:
                    # chart containers didn't render
                    logger.debug(
                        "Wait for chart containers to draw at url: %s%s",
                        url,
                        context_suffix,
                    )
                    slice_container_locator = page.locator(".chart-container")
                    # One-time snapshot: containers mounting after this point
                    # are neither waited on nor counted, so the progress
                    # numbers below describe the snapshot, not the final DOM.
                    slice_container_elems = slice_container_locator.all()
                    for slice_container_elem in slice_container_elems:
                        slice_wait_timeout = (
                            report_execution_context.deadline.timeout_seconds(
                                "chart_mount",
                                reserve_seconds=(
                                    report_execution_context.readiness_reserve_seconds
                                ),
                            )
                            if report_execution_context
                            else None
                        )
                        slice_container_elem.wait_for(
                            **(
                                {"timeout": slice_wait_timeout * 1000}
                                if slice_wait_timeout is not None
                                else {}
                            )
                        )
                        rendered_chart_count += 1
                except PlaywrightTimeout:
                    # Customer-side chart loading is often just slow, not a
                    # Superset bug, so this is a WARNING (matching the other
                    # locate-wait timeouts below) rather than an ERROR -- but
                    # it still fails the screenshot; see the `raise` below.
                    logger.warning(
                        "Timed out waiting for chart containers to draw at url %s "
                        "(%s of %s chart containers rendered before the timeout)%s",
                        url,
                        rendered_chart_count,
                        len(slice_container_elems),
                        context_suffix,
                        exc_info=True,
                    )
                    raise
                selenium_animation_wait = app.config[
                    "SCREENSHOT_SELENIUM_ANIMATION_WAIT"
                ]
                if app.config["SCREENSHOT_REPLACE_UNEXPECTED_ERRORS"]:
                    unexpected_errors = WebDriverPlaywright.find_unexpected_errors(
                        page, log_context=log_context
                    )
                    if unexpected_errors:
                        logger.warning(
                            "%i errors found in the screenshot. URL: %s. Errors are: %s%s",  # noqa: E501
                            len(unexpected_errors),
                            url,
                            unexpected_errors,
                            context_suffix,
                        )
                # Un-clip scrollable/virtualized chart content (dense tables
                # taller than their dashboard tile) before measuring height,
                # so the tiling decision below sees the full content when
                # possible. A chart whose ag-Grid hasn't fired GridReady yet
                # at this point is re-expanded below, after readiness --
                # `.chart-container` elements attaching (waited on above) is
                # not the same as ag-Grid finishing its own internal init.
                WebDriverPlaywright._expand_scrollable_content(
                    page,
                    log_context=log_context,
                    report_execution_context=report_execution_context,
                    element_name=element_name,
                )

                # Detect large dashboards and use tiled screenshots if enabled
                tiled_enabled = app.config.get("SCREENSHOT_TILED_ENABLED", False)

                if tiled_enabled:
                    if element_name == "standalone" and require_complete_capture:
                        # The permalink's selected-tab state must hydrate before
                        # chart count/height decide between tiled and full-page
                        # capture. Inactive-tab charts are intentionally absent.
                        page.wait_for_function(
                            DASHBOARD_LAYOUT_READY_JS,
                            timeout=self._screenshot_load_wait * 1000,
                        )
                    mounted_chart_count = page.evaluate(
                        'document.querySelectorAll(".chart-container").length'
                    )
                    expected_chart_count = (
                        report_execution_context.expected_chart_count
                        if report_execution_context
                        and not report_execution_context.empty_tab_pane_suffix
                        else None
                    )
                    chart_count = max(
                        mounted_chart_count,
                        expected_chart_count or 0,
                    )
                    dashboard_height = page.evaluate(
                        f"""() => {{
                            const target = document.querySelector(\".{element_name}\");
                            return target ? target.scrollHeight : 0;
                        }}"""
                    )
                    chart_threshold = app.config.get(
                        "SCREENSHOT_TILED_CHART_THRESHOLD", 20
                    )
                    height_threshold = app.config.get(
                        "SCREENSHOT_TILED_HEIGHT_THRESHOLD", 5000
                    )
                    tile_height = app.config.get(
                        "SCREENSHOT_TILED_VIEWPORT_HEIGHT", viewport_height
                    )

                    # A height of 0 means the DOM query above found no matching
                    # element (or it hadn't laid out yet), not that the
                    # dashboard is actually empty. Treat it as "unknown" rather
                    # than "fits in a single tile": chart_count alone already
                    # tells us whether this looks like a large dashboard, and
                    # that signal must not be silently vetoed just because we
                    # couldn't measure height, or a large dashboard could skip
                    # tiling and ship with unrendered below-the-fold charts.
                    height_unknown = dashboard_height == 0
                    likely_large_dashboard = (
                        chart_count >= chart_threshold
                        or dashboard_height > height_threshold
                    )
                    if height_unknown:
                        log_fn = (
                            logger.warning if likely_large_dashboard else logger.debug
                        )
                        log_fn(
                            "Could not determine dashboard height for element %s "
                            "at url %s (%s chart containers found); %s%s",
                            element_name,
                            url,
                            chart_count,
                            "attempting tiled screenshot anyway"
                            if likely_large_dashboard
                            else "falling back to standard screenshot behavior",
                            context_suffix,
                        )

                    # Use tiled screenshots for large dashboards. For scheduled
                    # reports a likely-large dashboard whose measured height is
                    # at or below a single tile is almost always mid-layout
                    # (charts still virtualized/collapsed at measurement time),
                    # not genuinely short -- a 52-chart dashboard is never really
                    # <one viewport tall. Routing it to the single-shot,
                    # full-page non-tiled capture risks shipping a windowed
                    # partial render. Prefer the tiled path, which scrolls every
                    # region into view and waits per tile; worst case it is a
                    # single tile. The tiled decision for thumbnails is
                    # unchanged.
                    # The strict tiled path gates on dashboard chart holders
                    # and the dashboard grid, which a chart-only page never
                    # renders, so a tall single-chart capture would time out
                    # there. The standard path has chart-container readiness.
                    strict_chart_capture = element_name == "chart-container" and (
                        report_execution_context is not None or require_complete_capture
                    )
                    use_tiled = (
                        likely_large_dashboard
                        and not strict_chart_capture
                        and (
                            height_unknown
                            or dashboard_height > tile_height
                            or report_execution_context is not None
                            or require_complete_capture
                        )
                    )

                    if use_tiled:
                        logger.info(
                            "Large dashboard detected: expected_charts=%s "
                            "mounted_chart_containers=%s effective_chart_count=%s "
                            "height_px=%s url=%s%s; using tiled screenshots",
                            expected_chart_count,
                            mounted_chart_count,
                            chart_count,
                            dashboard_height,
                            url,
                            f" [{log_context}]" if log_context else "",
                        )
                        # set viewport height to tile height for easier calculations
                        page.set_viewport_size(
                            {"height": tile_height, "width": viewport_width}
                        )
                        img = take_tiled_screenshot(
                            page,
                            element_name,
                            tile_height,
                            load_wait=self._screenshot_load_wait,
                            animation_wait=selenium_animation_wait,
                            log_context=log_context,
                            report_execution_context=report_execution_context,
                            url=url,
                            screenshot_started_at=screenshot_started_at,
                            require_complete_capture=require_complete_capture,
                        )
                        if not img:
                            # _get_screenshot() has no wait/readiness logic at
                            # all, so falling back to it here would risk
                            # silently delivering a screenshot of spinners or
                            # a blank dashboard. Fail the capture loudly
                            # (report error, thumbnail cache ERROR) instead of
                            # guessing at a "safer" fallback (#42273) -- for
                            # thumbnails too, since the caller treats the
                            # raise as a clean cache-ERROR, never caching or
                            # serving a blank.
                            logger.warning(
                                "Tiled screenshot failed for url %s%s and no safe "
                                "fallback exists; "
                                "terminal_reason=tiled_capture_failed",
                                url,
                                f" [{log_context}]" if log_context else "",
                            )
                            raise PlaywrightTimeout(
                                f"Tiled screenshot failed for url {url}"
                            )
                        logger.debug(
                            "Tiled screenshot result: %d bytes for url: %s%s",
                            len(img),
                            url,
                            context_suffix,
                        )
                    else:
                        logger.debug(
                            "Dashboard below tiling threshold "
                            "(%s charts, %spx height); using standard screenshot "
                            "for url: %s%s",
                            chart_count,
                            dashboard_height,
                            url,
                            context_suffix,
                        )
                        # Standard screenshot captures the full element including
                        # below-the-fold content, so wait for all viewport-visible
                        # chart holders to reach a terminal state.
                        WebDriverPlaywright._wait_for_charts_ready(
                            page,
                            url,
                            self._screenshot_load_wait,
                            element_name,
                            log_context=log_context,
                            screenshot_started_at=screenshot_started_at,
                            report_execution_context=report_execution_context,
                            require_complete_capture=require_complete_capture,
                        )
                        # Re-run now that readiness has confirmed every chart
                        # actually rendered: a grid whose GridReady hadn't
                        # fired yet at the earlier call above is expanded here.
                        WebDriverPlaywright._expand_scrollable_content(
                            page,
                            log_context=log_context,
                            report_execution_context=report_execution_context,
                            element_name=element_name,
                        )
                        if selenium_animation_wait > 0:
                            if report_execution_context:
                                selenium_animation_wait = min(
                                    selenium_animation_wait,
                                    report_execution_context.deadline.available_seconds(
                                        "chart_animation",
                                        reserve_seconds=(
                                            report_execution_context.readiness_reserve_seconds
                                        ),
                                    ),
                                )
                            logger.debug(
                                "Wait %i seconds for chart animation%s",
                                selenium_animation_wait,
                                context_suffix,
                            )
                            page.wait_for_timeout(selenium_animation_wait * 1000)
                        logger.debug(
                            "Taking screenshot of url %s as user %s%s",
                            url,
                            user.username if user else "None",
                            context_suffix,
                        )
                        img = WebDriverPlaywright._get_validated_screenshot(
                            page,
                            element,
                            element_name,
                            log_context,
                            report_execution_context,
                            validate_rendered_content=require_complete_capture,
                            require_complete_capture=require_complete_capture,
                            load_wait_seconds=self._screenshot_load_wait,
                            capture_wait_seconds=(
                                app.config["SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT"]
                                / 1000
                            ),
                            task_deadline=task_deadline,
                        )
                        logger.debug(
                            "Screenshot result: %d bytes for url: %s%s",
                            len(img) if img else 0,
                            url,
                            context_suffix,
                        )
                else:
                    logger.debug(
                        "Tiled screenshots disabled; using standard screenshot "
                        "for url: %s%s",
                        url,
                        context_suffix,
                    )
                    # Standard screenshot captures the full element including
                    # below-the-fold content, so wait for all viewport-visible
                    # chart holders to reach a terminal state.
                    WebDriverPlaywright._wait_for_charts_ready(
                        page,
                        url,
                        self._screenshot_load_wait,
                        element_name,
                        log_context=log_context,
                        screenshot_started_at=screenshot_started_at,
                        report_execution_context=report_execution_context,
                        require_complete_capture=require_complete_capture,
                    )
                    # Re-run now that readiness has confirmed every chart
                    # actually rendered: a grid whose GridReady hadn't fired
                    # yet at the earlier call above is expanded here.
                    WebDriverPlaywright._expand_scrollable_content(
                        page,
                        log_context=log_context,
                        report_execution_context=report_execution_context,
                        element_name=element_name,
                    )
                    if selenium_animation_wait > 0:
                        if report_execution_context:
                            selenium_animation_wait = min(
                                selenium_animation_wait,
                                report_execution_context.deadline.available_seconds(
                                    "chart_animation",
                                    reserve_seconds=(
                                        report_execution_context.readiness_reserve_seconds
                                    ),
                                ),
                            )
                        logger.debug(
                            "Wait %i seconds for chart animation%s",
                            selenium_animation_wait,
                            context_suffix,
                        )
                        page.wait_for_timeout(selenium_animation_wait * 1000)
                    logger.debug(
                        "Taking screenshot of url %s as user %s%s",
                        url,
                        user.username if user else "None",
                        context_suffix,
                    )
                    img = WebDriverPlaywright._get_validated_screenshot(
                        page,
                        element,
                        element_name,
                        log_context,
                        report_execution_context,
                        validate_rendered_content=require_complete_capture,
                        require_complete_capture=require_complete_capture,
                        load_wait_seconds=self._screenshot_load_wait,
                        capture_wait_seconds=(
                            app.config["SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT"] / 1000
                        ),
                        task_deadline=task_deadline,
                    )
                    logger.debug(
                        "Screenshot result: %d bytes for url: %s%s",
                        len(img) if img else 0,
                        url,
                        context_suffix,
                    )

                # A full-page capture is never shorter than the capture window,
                # so a dashboard that ends above the window bottom comes with a
                # band of empty page background. Runs after the capture and its
                # validation, for the tiled and both standard branches alike.
                if self._trim_to_content and img:
                    img = trim_report_screenshot_to_content(
                        page,
                        img,
                        report_execution_context=report_execution_context,
                        log_context=log_context,
                    )

            except (PlaywrightTimeout, BrowserCrashedError):
                raise
            except PlaywrightError as ex:
                logger.exception(
                    "Encountered an unexpected error when requesting url %s%s",
                    url,
                    context_suffix,
                )
                if is_browser_crash(ex):
                    raise BrowserCrashedError(
                        f"Browser crashed while taking a screenshot "
                        f"(possibly out of memory): {ex}"
                    ) from ex
        except PlaywrightError as ex:
            # Navigation and the headstart wait run outside the handler above.
            if isinstance(ex, BrowserCrashedError) or not is_browser_crash(ex):
                raise
            first_line = str(ex).partition("\n")[0]
            raise BrowserCrashedError(
                "Browser crashed while loading the page (possibly out of memory): "
                f"{first_line}"
            ) from ex
        finally:
            context.close()
        return img

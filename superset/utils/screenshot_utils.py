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

import io
import logging
import math
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from celery import current_task
from celery.exceptions import SoftTimeLimitExceeded
from PIL import Image, ImageChops, ImageStat, UnidentifiedImageError

from superset.utils import json
from superset.utils.report_execution import (
    CHART_HOLDER_SEMANTIC_POLICY,
    ChartHolderDiagnostics,
    ReportArtifactKind,
    ReportExecutionBudgetExceededError,
    ReportExecutionContext,
)

logger = logging.getLogger(__name__)

# Time to wait after scrolling for content to settle and load (in milliseconds)
SCROLL_SETTLE_TIMEOUT_MS = 1000

# Ceiling for un-clipping scrollable chart content (ag-Grid stabilization
# polling) before a screenshot, absent a report deadline to bound it against.
EXPAND_SCROLLABLE_CONTENT_MAX_WAIT_SECONDS = 5.0

# Chromium can occasionally return a valid but uniformly blank PNG for an
# off-screen clip. Retry after forcing a compositor frame, but keep each CDP
# capture bounded so a wedged compositor cannot consume the report deadline.
TILED_SCREENSHOT_CAPTURE_TIMEOUT_SECONDS = 120
TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS = 3
TILED_SCREENSHOT_BLANK_DOMINANT_PIXEL_RATIO = 0.995
SCREENSHOT_BLANK_MIN_LUMINANCE = 240
SCREENSHOT_BLANK_MIN_MEAN_LUMINANCE = 250.0
SCREENSHOT_BLANK_MIN_NEUTRAL_MEAN_LUMINANCE = 230.0
SCREENSHOT_BLANK_MAX_LUMINANCE_STDDEV = 8.0
SCREENSHOT_BLANK_MAX_ENTROPY = 1.5
SCREENSHOT_BLANK_MIN_EDGE_DIFFERENCE = 8
SCREENSHOT_BLANK_MIN_STRUCTURAL_EDGE_RATIO = 0.02
SCREENSHOT_BLANK_SAMPLE_SIZES = (256, 1024)
REPORT_CAPTURE_READINESS_STABILITY_MS = 500

# Runtime task-budget policy shared with the approach introduced in #42118.
# Celery exposes the effective per-task hard/soft limits only on the running
# task, so a static Superset timeout cannot reliably stay below task-level
# overrides. Reserve at most 20% (capped at five minutes) for browser cleanup,
# cache error transition, and the remaining report pipeline.
SCREENSHOT_TASK_BUDGET_MARGIN_FRACTION = 0.2
SCREENSHOT_TASK_BUDGET_MAX_MARGIN_SECONDS = 300


def resolve_screenshot_task_budget_seconds(
    log_context: str | None = None,
) -> float | None:
    """
    Return the safe screenshot budget derived from the active Celery task.

    Celery exposes ``request.timelimit`` as ``(hard, soft)``. Prefer the soft
    limit because cleanup must finish before Celery raises it, falling back to
    the hard limit when no soft limit is configured. Outside Celery, or when
    the metadata is absent or malformed, return ``None`` so callers preserve
    their configured standalone timeout.
    """
    context_suffix = f" [{log_context}]" if log_context else ""
    try:
        if not current_task:
            return None
        timelimit = current_task.request.timelimit
        if not isinstance(timelimit, (tuple, list)) or len(timelimit) != 2:
            return None
        hard_limit, soft_limit = timelimit
        limit = soft_limit or hard_limit
        if isinstance(limit, bool) or not isinstance(limit, (int, float)) or limit <= 0:
            return None
        margin = min(
            SCREENSHOT_TASK_BUDGET_MAX_MARGIN_SECONDS,
            limit * SCREENSHOT_TASK_BUDGET_MARGIN_FRACTION,
        )
        budget = max(0.0, float(limit) - margin)
        logger.debug(
            "Screenshot budget derived from Celery task %s=%.1fs: %.1fs "
            "(cleanup margin=%.1fs)%s",
            "soft_time_limit" if soft_limit else "time_limit",
            limit,
            budget,
            margin,
            context_suffix,
        )
        return budget
    except Exception:
        logger.debug(
            "Failed to derive screenshot budget from Celery task context; "
            "using the configured screenshot timeout%s",
            context_suffix,
            exc_info=True,
        )
        return None


# Fallback wall-clock budget, in seconds, for the entire tiled-screenshot
# operation (element lookup plus all per-tile readiness/animation waits
# combined), used when resolve_screenshot_task_budget_seconds() returns None
# (no Celery task context -- e.g. synchronous thumbnail generation -- or no
# usable task limit). The non-tiled readiness path treats None as "keep the
# configured SCREENSHOT_LOAD_WAIT" because it makes exactly one bounded wait;
# the tiled path cannot, because its per-tile waits accumulate: with N tiles,
# an uncapped load_wait allows N * load_wait of total wall-clock time, so the
# operation still needs one fixed total ceiling. Sized against the longest
# Celery hard task_time_limit observed in production for report execution
# (1740s), minus the same 300s cleanup margin the runtime derivation reserves
# for combining tiles, building the PDF, and delivering the notification.
TILED_SCREENSHOT_TOTAL_WAIT_BUDGET_SECONDS = 1440  # 1740s limit - 300s margin


class ScreenshotTaskBudgetExceededError(RuntimeError):
    """Raised when no safe task budget remains before screenshot capture."""


class TiledScreenshotBudgetExceededError(ScreenshotTaskBudgetExceededError):
    """Raised when the tiled-screenshot time budget runs out mid-capture."""


class ScreenshotCaptureTimeoutError(RuntimeError):
    """Raised when Chromium repeatedly times out while capturing a tile."""


class ScreenshotCaptureReadinessChangedError(RuntimeError):
    """Raised when chart readiness repeatedly changes during capture."""


class ScreenshotBlankCaptureError(RuntimeError):
    """Raised when Chromium repeatedly returns a perceptually blank capture."""


def validate_report_screenshot(
    screenshot: bytes,
    context: ReportExecutionContext,
    *,
    content_validated: bool = False,
) -> None:
    """Decode exact bytes, preserving an explicit region-level content verdict."""
    if context.capture_was_rejected:
        raise ScreenshotBlankCaptureError("Capture was already rejected")
    if context.artifact_was_validated(screenshot, ReportArtifactKind.SCREENSHOT):
        return
    try:
        with Image.open(io.BytesIO(screenshot)) as image:
            image.verify()
        blankness = get_screenshot_blankness_metrics(
            screenshot,
            raise_on_decode_error=True,
        )
    except (SoftTimeLimitExceeded, ReportExecutionBudgetExceededError):
        context.reject_capture("validation_interrupted")
        raise
    except Exception as ex:
        context.reject_capture("invalid_image")
        raise ScreenshotBlankCaptureError("Unable to validate screenshot bytes") from ex
    if blankness.is_blank and not content_validated:
        context.reject_capture("blank_final_image")
        raise ScreenshotBlankCaptureError("Final screenshot is perceptually blank")
    context.approve_artifact(screenshot, ReportArtifactKind.SCREENSHOT)


@dataclass(frozen=True)
class ScreenshotBlanknessMetrics:
    """Metrics used to decide whether a screenshot is perceptually blank."""

    is_blank: bool
    dominant_pixel_ratio: float
    near_white_pixel_ratio: float
    mean_luminance: float
    luminance_stddev: float
    entropy: float
    structural_edge_ratio: float


def get_screenshot_blankness_metrics(
    screenshot: bytes,
    *,
    raise_on_decode_error: bool = False,
) -> ScreenshotBlanknessMetrics:
    """Measure exact-color and perceptual blankness on a sampled screenshot."""

    try:
        with Image.open(io.BytesIO(screenshot)) as image:
            sample_metrics: list[ScreenshotBlanknessMetrics] = []
            for sample_size in SCREENSHOT_BLANK_SAMPLE_SIZES:
                sample = image.convert("RGB")
                sample.thumbnail((sample_size, sample_size))
                pixel_count = sample.width * sample.height
                colors = sample.getcolors(maxcolors=pixel_count) or []
                dominant_pixels = max(
                    (count for count, _color in colors),
                    default=0,
                )
                dominant_ratio = dominant_pixels / pixel_count

                grayscale = sample.convert("L")
                histogram = grayscale.histogram()
                near_white_ratio = (
                    sum(histogram[SCREENSHOT_BLANK_MIN_LUMINANCE:]) / pixel_count
                )
                statistics = ImageStat.Stat(grayscale)
                mean_luminance = float(statistics.mean[0])
                luminance_stddev = float(statistics.stddev[0])
                entropy = -sum(
                    (count / pixel_count) * math.log2(count / pixel_count)
                    for count in histogram
                    if count
                )
                horizontal_edges = ImageChops.difference(
                    grayscale, ImageChops.offset(grayscale, 1, 0)
                )
                vertical_edges = ImageChops.difference(
                    grayscale, ImageChops.offset(grayscale, 0, 1)
                )
                edge_histogram = ImageChops.lighter(
                    horizontal_edges, vertical_edges
                ).histogram()
                structural_edge_ratio = (
                    sum(edge_histogram[SCREENSHOT_BLANK_MIN_EDGE_DIFFERENCE:])
                    / pixel_count
                )
                low_information = (
                    luminance_stddev <= SCREENSHOT_BLANK_MAX_LUMINANCE_STDDEV
                    and entropy <= SCREENSHOT_BLANK_MAX_ENTROPY
                    and structural_edge_ratio
                    <= SCREENSHOT_BLANK_MIN_STRUCTURAL_EDGE_RATIO
                )
                # Keep uniform-fill rejection independent of theme or hue.
                # Neutral light-grey backgrounds also indicate missing paint.
                channel_means = ImageStat.Stat(sample).mean
                perceptually_blank = low_information and (
                    dominant_ratio >= TILED_SCREENSHOT_BLANK_DOMINANT_PIXEL_RATIO
                    or mean_luminance >= SCREENSHOT_BLANK_MIN_MEAN_LUMINANCE
                    or (
                        mean_luminance >= SCREENSHOT_BLANK_MIN_NEUTRAL_MEAN_LUMINANCE
                        and max(channel_means) - min(channel_means) <= 16
                    )
                )
                sample_metrics.append(
                    ScreenshotBlanknessMetrics(
                        is_blank=perceptually_blank,
                        dominant_pixel_ratio=dominant_ratio,
                        near_white_pixel_ratio=near_white_ratio,
                        mean_luminance=mean_luminance,
                        luminance_stddev=luminance_stddev,
                        entropy=entropy,
                        structural_edge_ratio=structural_edge_ratio,
                    )
                )

            metrics = sample_metrics[-1]
            return ScreenshotBlanknessMetrics(
                is_blank=all(sample.is_blank for sample in sample_metrics),
                dominant_pixel_ratio=metrics.dominant_pixel_ratio,
                near_white_pixel_ratio=metrics.near_white_pixel_ratio,
                mean_luminance=metrics.mean_luminance,
                luminance_stddev=metrics.luminance_stddev,
                entropy=metrics.entropy,
                structural_edge_ratio=metrics.structural_edge_ratio,
            )
    except (OSError, UnidentifiedImageError):
        if raise_on_decode_error:
            raise
        # Combining the tiles remains responsible for rejecting corrupt image
        # bytes. This check only identifies valid images with blank pixels.
        return ScreenshotBlanknessMetrics(False, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)


def is_screenshot_nearly_uniform(screenshot: bytes) -> tuple[bool, float]:
    """Return the blank decision and dominant-color ratio for compatibility."""

    metrics = get_screenshot_blankness_metrics(screenshot)
    return metrics.is_blank, metrics.dominant_pixel_ratio


try:
    from playwright.sync_api import (
        Error as PlaywrightError,
        TimeoutError as PlaywrightTimeout,
    )
except ImportError:

    class PlaywrightError(Exception):  # type: ignore[no-redef]
        """Fallback Playwright error that excludes unrelated exceptions."""

    class PlaywrightTimeout(PlaywrightError):  # type: ignore[no-redef]  # noqa: N818
        """Fallback matching Playwright's timeout error hierarchy."""


class BrowserCrashedError(PlaywrightError):
    """The headless browser or its page died mid-capture (e.g. OOM-killed).

    Raised instead of a generic timeout so the report error names the cause.
    """


def is_browser_crash(ex: BaseException) -> bool:
    """Whether a Playwright error means the page or browser process died."""
    if not isinstance(ex, PlaywrightError) or isinstance(ex, PlaywrightTimeout):
        return False
    # TargetClosedError is not exported by the public Playwright API.
    return type(ex).__name__ == "TargetClosedError" or "Target crashed" in str(ex)


class ChartHoldersNeverMountedError(PlaywrightTimeout):
    """No chart holder mounted within the load wait of a report capture.

    Subclasses the Playwright timeout so existing handlers keep working, while
    letting report callers tell this bounded stage apart from slow charts.
    """


class DashboardRenderCrashedError(ChartHoldersNeverMountedError):
    """The dashboard page crashed into an error boundary instead of rendering.

    A crashed page never produces a dashboard grid, so waiting on the layout
    for the remaining budget would hold the worker without any chance of
    success.
    """


if TYPE_CHECKING:
    try:
        from playwright.sync_api import JSHandle, Page
    except ImportError:
        JSHandle = None
        Page = None

# Production dashboard builds run ``babel-plugin-jsx-remove-data-test-id``
# under the production BABEL_ENV (including Docker builds), so readiness must
# never depend on ``data-test`` attributes. These runtime classes are the
# production contract shared by readiness polling and diagnostics.
CHART_HOLDER_SELECTOR = (
    r'.dashboard-component-chart-holder[class*="dashboard-chart-id-"]'
)
SLICE_CONTAINER_SELECTOR = r".slice_container"
LOADING_SELECTOR = r".loading"
ALERT_SELECTOR = r'[role="alert"]'
EMPTY_SELECTOR = r".ant-empty, .ag-overlay-no-rows-wrapper:not(.ag-hidden)"
MISSING_CHART_SELECTOR = r".missing-chart-container"
CONTENTFUL_CHART_HOLDERS_IN_CLIP_JS = f"""clip => {{
    const holders = Array.from(
        document.querySelectorAll('{CHART_HOLDER_SELECTOR}')
    );
    const contentful = holders.filter(holder => {{
        const rect = holder.getBoundingClientRect();
        const overlap = Math.min(rect.bottom, clip.bottom)
            - Math.max(rect.top, clip.top);
        const meaningfulOverlap = overlap > Math.min(
            rect.height,
            clip.bottom - clip.top,
        ) * 0.1;
        const isEmptyOrError = holder.querySelector(
            '{ALERT_SELECTOR}, {EMPTY_SELECTOR}, {MISSING_CHART_SELECTOR}'
        ) !== null;
        return meaningfulOverlap && !isEmptyOrError;
    }}).length;
    return {{total: holders.length, contentful}};
}}"""
TERMINAL_MARKER_SELECTOR = (
    f"{SLICE_CONTAINER_SELECTOR}, {ALERT_SELECTOR}, {EMPTY_SELECTOR}, "
    f"{MISSING_CHART_SELECTOR}"
)
CHART_ID_CLASS_PATTERN = r"\bdashboard-chart-id-(\d+)\b"

# ECharts paint marker. The frontend
# (plugins/plugin-chart-echarts/src/components/Echart.tsx) tags the canvas host
# ``.echarts-host`` and adds ``.echarts-render-finished`` only in the ECharts
# ``finished`` event -- the sole signal that the canvas is fully painted.
# ``.slice_container`` alone is a pre-paint signal (it mounts when data arrives,
# before the canvas is drawn; chartStatus/onRenderSuccess fire pre-paint too), so
# a holder that still contains an unpainted host is treated as not-yet-rendered and
# the report screenshot waits for it instead of capturing a blank chart. Only
# ECharts hosts are gated; DOM/SVG vizzes paint on commit and non-ECharts canvas
# vizzes (deck.gl/mapbox/etc.) have no ``.echarts-host`` so they are unaffected.
ECHARTS_UNPAINTED_HOST_SELECTOR = r".echarts-host:not(.echarts-render-finished)"
AG_GRID_HOST_SELECTOR = r'[data-themed-ag-grid="true"]'
CHART_ERROR_OR_EMPTY_SELECTOR = (
    f"{ALERT_SELECTOR}, {EMPTY_SELECTOR}, {MISSING_CHART_SELECTOR}"
)
# Runtime contract with the dashboard frontend. Dispatching this window event
# forces every DashboardVirtualization row to render regardless of whether it
# intersects the headless viewport, mirroring the client-side "Download as
# Image/PDF" path (see FORCE_IN_VIEW_EVENT in
# superset-frontend/src/dashboard/constants.ts and forceLoadAllCharts in
# superset-frontend/src/utils/downloadUtils.ts). The non-tiled report capture
# takes a single full-page screenshot that includes below-the-fold holders, so
# those holders must be forced to render before the readiness wait -- otherwise
# a virtualized (or still-loading) off-screen holder is captured blank. A plain
# Event with no `detail.rowIds` means "force every row", matching the frontend's
# single-pass branch.
FORCE_ALL_CHART_HOLDERS_IN_VIEW_EVENT = "superset-force-all-in-view"
FORCE_ALL_CHART_HOLDERS_IN_VIEW_JS = (
    f"() => window.dispatchEvent(new Event('{FORCE_ALL_CHART_HOLDERS_IN_VIEW_EVENT}'))"
)


def _unready_chart_holders_js_body(*, viewport_only: bool) -> str:
    """Return the shared holder-readiness scan body.

    A holder is ready only after a terminal marker appears and its loading
    marker disappears. When ``viewport_only`` is True the scan skips holders
    that do not intersect the current viewport: correct for the tiled path,
    which scrolls every region into view before capturing it, and for
    thumbnails, which only ever capture the viewport. The non-tiled *report*
    capture takes a single full-page screenshot that includes below-the-fold
    holders, so it must scan every mounted holder (``viewport_only=False``) --
    otherwise an off-screen holder that never rendered is captured blank and
    silently delivered as a Success.
    """
    viewport_skip = (
        """
        const r = holder.getBoundingClientRect();
        if (!(r.top < window.innerHeight && r.bottom > 0)) {
            continue;
        }"""
        if viewport_only
        else ""
    )
    return f"""
    const holders = document.querySelectorAll('{CHART_HOLDER_SELECTOR}');
    const unready = [];
    for (const holder of holders) {{{viewport_skip}
        const hasSliceContainer = holder.querySelector(
            '{SLICE_CONTAINER_SELECTOR}'
        ) !== null;
        const stillLoading = holder.querySelector('{LOADING_SELECTOR}') !== null;
        const hasErrorOrEmpty = holder.querySelector(
            '{CHART_ERROR_OR_EMPTY_SELECTOR}'
        ) !== null;
        const hasUnpaintedEchart = holder.querySelector(
            '{ECHARTS_UNPAINTED_HOST_SELECTOR}'
        ) !== null;
        const agGrids = Array.from(holder.querySelectorAll(
            '{AG_GRID_HOST_SELECTOR}'
        ));
        const unpaintedAgGrids = agGrids.filter(
            grid => grid._agGridFirstDataRendered !== true
        );
        unpaintedAgGrids.forEach(grid => {{
            grid._supersetAgGridWaitObserved = true;
        }});
        const hasUnpaintedAgGrid = unpaintedAgGrids.length > 0;
        // Ready = a settled error/empty/missing state, or a slice container
        // whose renderer has painted. ECharts and AG Grid expose explicit
        // completion signals; keep either host unready until its signal fires.
        const isReady = !stillLoading && (
            hasErrorOrEmpty || (
                hasSliceContainer && !hasUnpaintedEchart && !hasUnpaintedAgGrid
            )
        );
        if (!isReady) {{
            const chartIdMatch = holder.className.match(/{CHART_ID_CLASS_PATTERN}/);
            const chartId = chartIdMatch ? chartIdMatch[1] : null;
            let state;
            if (stillLoading && hasSliceContainer) {{
                state = 'spinner_mounted';
            }} else if (stillLoading) {{
                state = 'waiting_on_database';
            }} else if (hasSliceContainer && hasUnpaintedEchart) {{
                state = 'mounted_unpainted';
            }} else if (hasSliceContainer && hasUnpaintedAgGrid) {{
                state = 'ag_grid_unpainted';
            }} else {{
                state = 'nothing_mounted';
            }}
            unready.push({{
                chartId: chartId,
                state: state,
            }});
        }}
    }}
"""


# Viewport-scoped scan (tiled path + thumbnails).
UNREADY_CHART_HOLDERS_JS_BODY = _unready_chart_holders_js_body(viewport_only=True)
# Full-dashboard scan (non-tiled report capture, which screenshots the whole
# element in one shot and therefore cannot ignore below-the-fold holders).
UNREADY_ALL_CHART_HOLDERS_JS_BODY = _unready_chart_holders_js_body(viewport_only=False)


# Diagnostic query for every chart holder, including terminal and virtualized
# states. It interpolates the same selector constants as the predicates.
def _chart_holder_states_js(*, viewport_only: bool) -> str:
    """Build holder diagnostics for either a tile or a full-dashboard capture."""
    viewport_check = (
        """
        const r = holder.getBoundingClientRect();
        if (!(r.top < window.innerHeight && r.bottom > 0)) {
            return { chartId, state: 'virtualized', agGridWaitObserved };
        }
    """
        if viewport_only
        else ""
    )
    return f"""
() => {{
    const holders = document.querySelectorAll('{CHART_HOLDER_SELECTOR}');
    return Array.from(holders).map(holder => {{
        const chartIdMatch = holder.className.match(/{CHART_ID_CLASS_PATTERN}/);
        const chartId = chartIdMatch ? chartIdMatch[1] : null;
        const agGridWaitObserved = Array.from(holder.querySelectorAll(
            '{AG_GRID_HOST_SELECTOR}'
        )).some(grid => grid._supersetAgGridWaitObserved === true);
        {viewport_check}
        const hasSliceContainer = holder.querySelector(
            '{SLICE_CONTAINER_SELECTOR}'
        ) !== null;
        const stillLoading = holder.querySelector('{LOADING_SELECTOR}') !== null;
        const hasUnpaintedAgGrid = Array.from(holder.querySelectorAll(
            '{AG_GRID_HOST_SELECTOR}'
        )).some(grid => grid._agGridFirstDataRendered !== true);
        if (stillLoading && hasSliceContainer) {{
            return {{ chartId, state: 'spinner_mounted', agGridWaitObserved }};
        }}
        if (stillLoading) {{
            return {{ chartId, state: 'waiting_on_database', agGridWaitObserved }};
        }}
        if (holder.querySelector('{ALERT_SELECTOR}') !== null) {{
            return {{ chartId, state: 'error', agGridWaitObserved }};
        }}
        if (holder.querySelector(
            '{EMPTY_SELECTOR}, {MISSING_CHART_SELECTOR}'
        ) !== null) {{
            return {{ chartId, state: 'empty', agGridWaitObserved }};
        }}
        if (hasSliceContainer && holder.querySelector(
            '{ECHARTS_UNPAINTED_HOST_SELECTOR}'
        ) !== null) {{
            return {{ chartId, state: 'mounted_unpainted', agGridWaitObserved }};
        }}
        if (hasSliceContainer && hasUnpaintedAgGrid) {{
            return {{ chartId, state: 'ag_grid_unpainted', agGridWaitObserved }};
        }}
        if (hasSliceContainer) {{
            return {{ chartId, state: 'rendered', agGridWaitObserved }};
        }}
        return {{ chartId, state: 'nothing_mounted', agGridWaitObserved }};
    }});
}}
"""


FIND_CHART_HOLDER_STATES_JS = _chart_holder_states_js(viewport_only=True)
FIND_ALL_CHART_HOLDER_STATES_JS = _chart_holder_states_js(viewport_only=False)

CHART_HOLDERS_READY_JS = (
    f"() => {{ {UNREADY_CHART_HOLDERS_JS_BODY} return unready.length === 0; }}"
)
REPORT_CHART_HOLDERS_READY_JS = (
    f"() => {{ {UNREADY_CHART_HOLDERS_JS_BODY} "
    "return holders.length > 0 && unready.length === 0; }"
)
# Report readiness for the non-tiled full-page capture: every mounted holder --
# including below-the-fold ones -- must be terminally rendered. Off-screen
# holders are forced to render first (FORCE_ALL_CHART_HOLDERS_IN_VIEW_JS); if any
# still fails to render within budget the wait times out and the report fails
# loudly rather than shipping a blank/partial screenshot as a Success.
REPORT_ALL_CHART_HOLDERS_READY_JS = (
    f"() => {{ {UNREADY_ALL_CHART_HOLDERS_JS_BODY} "
    "return holders.length > 0 && unready.length === 0; }"
)
# API/UI exports capture the selected tab state from a permalink. A selected
# tab may intentionally contain no charts, so layout hydration is the non-
# vacuous mount signal while holder readiness applies to every chart actually
# rendered by that state.
DASHBOARD_LAYOUT_READY_JS = "() => document.querySelector('.dashboard-grid') !== null"
# A render error replaces the whole dashboard with the error boundary's
# ``ErrorAlert`` (an error ``role="alert"`` Alert) and no grid. Chart errors
# also use alerts but live inside a hydrated grid, so an alert only signals a
# crash while the grid is absent.
DASHBOARD_CRASH_ALERT_SELECTOR = '.ant-alert-error[role="alert"]'
DASHBOARD_LAYOUT_READY_STATE = "ready"
DASHBOARD_LAYOUT_CRASHED_STATE = "crashed"
# Report layout wait: resolves with ``ready`` once the layout hydrated, or with
# ``crashed`` when the page fell into an error boundary. The latter ends the
# wait early so a crash cannot consume the whole report budget; callers pass
# the resolved handle to ``raise_if_dashboard_crashed``.
REPORT_LAYOUT_READY_JS = (
    "() => document.querySelector('.dashboard-grid') !== null "
    f"? '{DASHBOARD_LAYOUT_READY_STATE}' "
    f": (document.querySelector('{DASHBOARD_CRASH_ALERT_SELECTOR}') !== null "
    f"? '{DASHBOARD_LAYOUT_CRASHED_STATE}' : false)"
)
DASHBOARD_CHART_HOLDERS_READY_JS = (
    "() => { if (document.querySelector('.dashboard-grid') === null) "
    f"return false; {UNREADY_CHART_HOLDERS_JS_BODY} "
    "return unready.length === 0; }"
)
DASHBOARD_ALL_CHART_HOLDERS_READY_JS = (
    "() => { if (document.querySelector('.dashboard-grid') === null) "
    f"return false; {UNREADY_ALL_CHART_HOLDERS_JS_BODY} "
    "return unready.length === 0; }"
)


def _stable_readiness_js(readiness_predicate: str) -> str:
    """Require a readiness predicate to remain true for a capture dwell."""

    return f"""
    args => {{
        const ready = ({readiness_predicate})();
        const now = performance.now();
        const previous = window.__supersetCaptureReadiness;
        if (!ready) {{
            window.__supersetCaptureReadiness = {{token: args.token, since: null}};
            return false;
        }}
        if (!previous || previous.token !== args.token || previous.since === null) {{
            window.__supersetCaptureReadiness = {{token: args.token, since: now}};
            return false;
        }}
        return now - previous.since >= args.stabilityMs;
    }}
    """


STABLE_REPORT_CHART_HOLDERS_READY_JS = _stable_readiness_js(
    REPORT_CHART_HOLDERS_READY_JS
)
STABLE_REPORT_ALL_CHART_HOLDERS_READY_JS = _stable_readiness_js(
    REPORT_ALL_CHART_HOLDERS_READY_JS
)
STABLE_DASHBOARD_CHART_HOLDERS_READY_JS = _stable_readiness_js(
    DASHBOARD_CHART_HOLDERS_READY_JS
)
STABLE_DASHBOARD_ALL_CHART_HOLDERS_READY_JS = _stable_readiness_js(
    DASHBOARD_ALL_CHART_HOLDERS_READY_JS
)
CHART_HOLDERS_MOUNTED_JS = (
    f"() => document.querySelectorAll('{CHART_HOLDER_SELECTOR}').length > 0"
)


def _empty_tab_pane_ready_js_body(suffix: str) -> str:
    """JS statements defining ``emptyPaneReady`` for a chart-free selected tab.

    The pane id (``<TabsId>-panel-<key>``) is generated by antd/rc-tabs: root
    level tabs use ``GRID_ID`` for the first pane and the tab index otherwise,
    nested tabs use the tab id. The pane and every enclosing tab pane must be
    active, and the pane must have rendered dashboard content. Panes are the
    ``role="tabpanel"`` elements; the active marker is
    ``ant-tabs-content-active`` (``@rc-component/tabs``, used by antd 6) or
    ``ant-tabs-tabpane-active`` (older rc-tabs), so both are accepted.
    """

    return f"""
    const emptyPaneSuffix = {json.dumps(suffix)};
    const emptyPaneReady = (() => {{
        const rootKey = emptyPaneSuffix === 'GRID_ID'
            || /^[0-9]+$/.test(emptyPaneSuffix);
        const expectedId = 'GRID_ID-panel-' + emptyPaneSuffix;
        const pane = Array.from(
            document.querySelectorAll('[role="tabpanel"]')
        ).find(candidate => rootKey
            ? candidate.id === expectedId
            : typeof candidate.id === 'string'
                && candidate.id.endsWith('-panel-' + emptyPaneSuffix));
        if (!pane) {{
            return false;
        }}
        const isPane = el => el === pane
            || el.classList.contains('ant-tabs-tabpane')
            || (typeof el.getAttribute === 'function'
                && el.getAttribute('role') === 'tabpanel');
        const isActive = el => el.classList.contains('ant-tabs-content-active')
            || el.classList.contains('ant-tabs-tabpane-active');
        for (let el = pane; el; el = el.parentElement) {{
            if (isPane(el) && !isActive(el)) {{
                return false;
            }}
        }}
        return pane.querySelector(
            '.dashboard-grid, .dashboard-component-tabs-content'
        ) !== null;
    }})();
"""


def report_ready_js(all_holders: bool, empty_tab_suffix: str | None = None) -> str:
    """Return the report readiness predicate.

    Zero chart holders are normally "not mounted yet". With ``empty_tab_suffix``
    (a selected tab known to contain no charts) an active, rendered pane with
    zero holders is ready; any mounted holder must still be terminal.
    """

    if empty_tab_suffix is None:
        return (
            REPORT_ALL_CHART_HOLDERS_READY_JS
            if all_holders
            else REPORT_CHART_HOLDERS_READY_JS
        )
    body = (
        UNREADY_ALL_CHART_HOLDERS_JS_BODY
        if all_holders
        else UNREADY_CHART_HOLDERS_JS_BODY
    )
    return (
        f"() => {{ {body} {_empty_tab_pane_ready_js_body(empty_tab_suffix)} "
        "return unready.length === 0 "
        "&& (holders.length > 0 || emptyPaneReady); }"
    )


def report_mounted_js(empty_tab_suffix: str | None = None) -> str:
    """Return the "something to wait on has mounted" predicate for reports."""

    if empty_tab_suffix is None:
        return CHART_HOLDERS_MOUNTED_JS
    return (
        f"() => {{ {_empty_tab_pane_ready_js_body(empty_tab_suffix)} "
        f"return document.querySelectorAll('{CHART_HOLDER_SELECTOR}').length > 0 "
        "|| emptyPaneReady; }"
    )


def raise_if_dashboard_crashed(
    layout_state: JSHandle | None, url: str | None, context_suffix: str = ""
) -> None:
    """Fail a report capture whose layout wait resolved on a crashed page."""
    if (
        layout_state is None
        or layout_state.json_value() != DASHBOARD_LAYOUT_CRASHED_STATE
    ):
        return
    logger.warning(
        "report_readiness_terminal url=%s terminal_reason=dashboard_render_crashed%s; "
        "aborting before capture or delivery",
        url,
        context_suffix,
    )
    raise DashboardRenderCrashedError("Dashboard render crashed")


FIND_UNREADY_CHART_HOLDERS_JS = (
    f"() => {{ {UNREADY_CHART_HOLDERS_JS_BODY} return unready; }}"
)
FIND_ALL_UNREADY_CHART_HOLDERS_JS = (
    f"() => {{ {UNREADY_ALL_CHART_HOLDERS_JS_BODY} return unready; }}"
)

# A chart capture has one target rather than dashboard holders, but needs the
# same positive terminal-state guarantee and loading exclusion.
CHART_CONTAINER_READY_JS = f"""
() => {{
    const chart = document.querySelector('.chart-container');
    return chart !== null
        && chart.querySelector('{LOADING_SELECTOR}') === null
        && chart.querySelector('{TERMINAL_MARKER_SELECTOR}') !== null
        && (
            chart.querySelector('{CHART_ERROR_OR_EMPTY_SELECTOR}') !== null
            || (
                chart.querySelector('{ECHARTS_UNPAINTED_HOST_SELECTOR}') === null
                && !Array.from(
                    chart.querySelectorAll('{AG_GRID_HOST_SELECTOR}')
                ).some(grid => grid._agGridFirstDataRendered !== true)
            )
        );
}}
"""
STABLE_CHART_CONTAINER_READY_JS = _stable_readiness_js(CHART_CONTAINER_READY_JS)


def wait_for_stable_readiness(
    page: Page,
    readiness_predicate: str,
    timeout_seconds: float,
) -> bool:
    """Wait for capture readiness when the available budget can satisfy the dwell.

    Returns ``False`` when less than one stability window plus a polling-interval
    margin remains. The caller may proceed because the preceding readiness gate has
    already completed; starting an impossible dwell would only convert a usable
    capture budget into a timeout.
    """

    # The first poll only records the dwell start, so success needs the full
    # stability window plus at least one polling interval on top of it.
    minimum_timeout_seconds = (REPORT_CAPTURE_READINESS_STABILITY_MS + 250) / 1000
    if timeout_seconds <= minimum_timeout_seconds:
        return False

    page.wait_for_function(
        readiness_predicate,
        arg={
            "token": str(time.monotonic_ns()),
            "stabilityMs": REPORT_CAPTURE_READINESS_STABILITY_MS,
        },
        timeout=timeout_seconds * 1000,
    )
    return True


# Diagnostic companion to CHART_CONTAINER_READY_JS: reports why a chart
# capture is (or is not) ready. Chart pages have no dashboard grid holders,
# so the holder-count diagnostics read as vacuous zeros there.
CHART_CONTAINER_STATE_JS = f"""
() => {{
    const chart = document.querySelector('.chart-container');
    if (chart === null) {{ return 'missing'; }}
    if (chart.querySelector('{LOADING_SELECTOR}') !== null) {{ return 'loading'; }}
    if (chart.querySelector('{CHART_ERROR_OR_EMPTY_SELECTOR}') !== null) {{
        return 'terminal';
    }}
    if (chart.querySelector('{ECHARTS_UNPAINTED_HOST_SELECTOR}') !== null) {{
        return 'mounted_unpainted';
    }}
    if (Array.from(chart.querySelectorAll('{AG_GRID_HOST_SELECTOR}')).some(
        grid => grid._agGridFirstDataRendered !== true
    )) {{
        return 'ag_grid_unpainted';
    }}
    if (chart.querySelector('{TERMINAL_MARKER_SELECTOR}') !== null) {{
        return 'terminal';
    }}
    return 'mounted_pre_terminal';
}}
"""

CHART_CONTAINER_HAS_RENDERED_CONTENT_JS = f"""
() => {{
    const chart = document.querySelector('.chart-container');
    return chart !== null
        && chart.querySelector('{CHART_ERROR_OR_EMPTY_SELECTOR}') === null
        && chart.querySelector('{SLICE_CONTAINER_SELECTOR}') !== null;
}}
"""

REPORT_HAS_RENDERED_CHART_HOLDERS_JS = f"""
() => Array.from(document.querySelectorAll('{CHART_HOLDER_SELECTOR}')).some(
    holder => holder.querySelector(
        '{CHART_ERROR_OR_EMPTY_SELECTOR}'
    ) === null && holder.querySelector('{SLICE_CONTAINER_SELECTOR}') !== null
)
"""

CHART_CONTAINER_SELECTOR = ".chart-container"

# `.slice_container` (superset-frontend/src/components/Chart/Chart.tsx) is
# the one ancestor every chart type shares, directly inside `.chart-container`,
# with an explicit pixel height matching the dashboard tile. A locator-bounded
# capture (`element.screenshot()`, used for single-chart exports) clips to
# `.chart-container`'s own bounding box, which only has a `min-height` --
# so it stays exactly `.slice_container`'s fixed height unless that fixed
# height is lifted too. Un-clipping a scrollable *descendant* (the ag-Grid
# host, a table's own scroll body) is not enough on its own: the descendant
# can grow, but its ancestor's box does not, and the extra content just
# overflows the ancestor unseen by a bounding-box screenshot (#38090).
SLICE_CONTAINER_SELECTOR_FOR_EXPANSION = ".slice_container"

# Legacy/other chart-table implementations that scroll via an inline style
# rather than a stable class name (e.g. plugin-chart-table's sticky body,
# `superset-frontend/plugins/plugin-chart-table/src/DataTable/hooks/useSticky.tsx`)
# aren't reachable by a fixed class-selector list, so this catches any
# descendant of a chart that is *actually* clipping its own content
# (scrollHeight > clientHeight) rather than guessing at class names that may
# not exist in every plugin version. `.ant-table-body` is kept alongside it
# for a real Ant Design `<Table>` if one ever renders inside a chart.
GENERIC_SCROLLABLE_DESCENDANT_SELECTOR = (
    f'{CHART_CONTAINER_SELECTOR} [style*="overflow"], '
    f"{CHART_CONTAINER_SELECTOR} .ant-table-body"
)

# ag-Grid virtualizes rows for performance, so a plain height/overflow reset
# would still leave off-screen rows unrendered. `domLayout: "print"` is
# ag-Grid's own "render every row into the DOM" mode -- the same mode the
# client-side "download as image" export switches to via the GridApi that
# ThemedAgGridReact (superset-ui-core) stashes on the grid's host element
# specifically so screenshot/export code can reach it. The grid's own host
# element and its immediate parent (the ag-Grid table plugin's container,
# which sets an explicit pixel height via inline style -- see
# `plugin-chart-ag-grid-table/src/AgGridTable/index.tsx`) are reset for the
# same ancestor-box reason as `.slice_container` above.
#
# `page.screenshot(full_page=True)` already expands the outer dashboard
# scroll to include every below-the-fold chart (#31158); it has no effect on
# a chart's own internal scroll container, which is what this JS unrolls
# in-place before the page is captured.
EXPAND_SCROLLABLE_CONTENT_JS = f"""
async (maxWaitMs) => {{
    const agGrids = Array.from(
        document.querySelectorAll('{AG_GRID_HOST_SELECTOR}')
    );
    await Promise.all(agGrids.map(async (grid) => {{
        const api = grid._agGridApi;
        if (!api) {{ return; }}
        api.setGridOption('domLayout', 'print');
        if (api.resetRowHeights) {{ api.resetRowHeights(); }}
        grid.style.height = 'auto';
        if (grid.parentElement) {{ grid.parentElement.style.height = 'auto'; }}
        // ag-Grid's autoHeight rows batch-measure asynchronously, so this
        // polls for a stable scrollHeight instead of a fixed sleep. Five
        // consecutive unchanged 100ms polls is a deliberate match for the
        // client-side export's own
        // waitForStableScrollHeight(agRootWrapper, 5000, 5) (downloadAsImage.tsx):
        // always paid in full even when nothing is still settling, so both
        // paths trust the measurement after the same wait rather than
        // racing a batch that hasn't finished yet.
        let lastHeight = grid.scrollHeight;
        let stableCount = 0;
        const deadline = Date.now() + maxWaitMs;
        while (Date.now() < deadline && stableCount < 5) {{
            await new Promise((resolve) => setTimeout(resolve, 100));
            const height = grid.scrollHeight;
            if (height === lastHeight) {{
                stableCount += 1;
            }} else {{
                stableCount = 0;
                lastHeight = height;
            }}
        }}
    }}));

    document.querySelectorAll('{SLICE_CONTAINER_SELECTOR_FOR_EXPANSION}').forEach(
        (el) => {{ el.style.height = 'auto'; }}
    );

    // A single pass can miss an ancestor whose own fixed height was
    // computed as the sum of its (still-clipped) children -- e.g.
    // plugin-chart-table's sticky wrapper (useSticky.tsx) is a
    // `role="table"` div with a fixed height + `overflow: hidden` around
    // its scrollable body. Before this loop runs, that wrapper's own
    // scrollHeight already equals its clientHeight (nothing has grown yet),
    // so the scrollHeight > clientHeight gate below skips it on the pass
    // that also expands its child. Only after the child's height resolves
    // to 'auto' does the wrapper's own overflow become visible to a
    // re-check -- so repeat until a pass makes no further changes, capped
    // to bound the cost of a pathologically deep DOM.
    let changedInPass = true;
    let passes = 0;
    while (changedInPass && passes < 5) {{
        changedInPass = false;
        passes += 1;
        document.querySelectorAll('{GENERIC_SCROLLABLE_DESCENDANT_SELECTOR}').forEach(
            (el) => {{
                if (el.scrollHeight > el.clientHeight) {{
                    el.style.overflow = 'visible';
                    el.style.height = 'auto';
                    el.style.maxHeight = 'none';
                    changedInPass = true;
                }}
            }}
        );
    }}
}}
"""


# Nominates the colour of the page behind the dashboard, for trimming a capture.
# Every ``.dashboard-grid`` in the document walks up through itself and its
# ancestors to the innermost box with an opaque background whose border box
# covers the whole page (``html`` always counts; ``body`` counts whenever
# ``html`` paints nothing, per CSS canvas propagation). The body colour alone is
# not enough: the app shell paints ``body`` one colour and covers it with layout
# boxes of another. The colour is returned only if every grid nominates exactly
# the same one, otherwise ``null``. No grid is trusted to be the real one: a tab
# that is not selected, or a grid that paints nothing for any other reason
# (transparent, off the page, empty, skipped), would decide the colour, and the
# ways not to paint cannot be listed. The grids of a tabbed dashboard sit in the
# same shell and agree; one outside it nominates another colour, or none, and
# the trim declines. The result is only a nomination; the image must confirm it
# row by row.
PAGE_BACKGROUND_COLOR_JS = r"""
() => {
    const grids = Array.from(document.querySelectorAll('.dashboard-grid'));
    if (grids.length === 0) { return null; }
    const root = document.documentElement;
    const pageWidth = root.scrollWidth;
    const pageHeight = root.scrollHeight;
    const coversPage = (el) => {
        const rect = el.getBoundingClientRect();
        return rect.left + window.scrollX <= 0.5 && rect.top + window.scrollY <= 0.5
            && rect.right + window.scrollX >= pageWidth - 0.5
            && rect.bottom + window.scrollY >= pageHeight - 0.5;
    };
    const rootStyle = getComputedStyle(root);
    const rootPaints = rootStyle.backgroundImage !== 'none'
        || !/^rgba\(\d+, \d+, \d+, 0\)$/.test(rootStyle.backgroundColor);
    const nominate = (grid) => {
        for (let el = grid; el; el = el.parentElement) {
            const isCanvas = el === root || (el === document.body && !rootPaints);
            if (!isCanvas && !coversPage(el)) { continue; }
            const style = getComputedStyle(el);
            if (style.backgroundImage !== 'none') { return null; }
            const match = /^rgba?\((\d+), (\d+), (\d+)(?:, ([0-9.]+))?\)$/
                .exec(style.backgroundColor);
            if (!match) { return null; }
            const alpha = match[4] === undefined ? 1 : Number(match[4]);
            if (alpha === 0) { continue; }
            if (alpha !== 1) { return null; }
            return [Number(match[1]), Number(match[2]), Number(match[3])];
        }
        return null;
    };
    const colors = grids.map(nominate);
    const [first] = colors;
    const agrees = (color) => color !== null
        && color.every((channel, index) => channel === first[index]);
    return first !== null && colors.every(agrees) ? first : null;
}
"""


def expand_chart_table_max_pixels() -> int:
    """
    Device-pixel budget for an un-clipped single-chart capture.

    Pillow's `Image.MAX_IMAGE_PIXELS` (its decompression-bomb warning
    threshold), read at call time so an operator override applies; 0, meaning
    no cap, when the operator has disabled the check. The script turns it into
    a height using the capture's width and device pixel ratio, so a wide
    window or a raised `pixel_density` cannot push the PNG past the limit.
    """
    return Image.MAX_IMAGE_PIXELS or 0


# A table-shaped chart (e.g. a pivot table) can be clipped by containers that
# carry their height and overflow in stylesheet classes rather than inline
# `style`, so neither `GENERIC_SCROLLABLE_DESCENDANT_SELECTOR` nor the
# `.slice_container` reset above reaches them and `.chart-container`, the box a
# single-chart capture is clipped to, stays at the window height.
#
# This is a separate script, run only when `.chart-container` is the capture
# target, because the generic pass above cannot be widened to computed styles:
# it also runs for dashboard captures, where tiles clip their charts on purpose
# (`.dashboard-chart` is `overflow: hidden`), and it would un-clip scrolling
# legends and other bounded widgets that hold no table. Hence the scope: only
# the parent chain from each table up to `.chart-container`, only nodes that
# actually clip, and a no-op unless exactly one chart container exists outside a
# dashboard tile. ag-Grid is excluded (its own print layout handles it above).
#
# Nothing above `.chart-container` is touched. The chart-only page's shell
# grows with its content, so lifting the chain below it is enough; shells that
# pin ancestors to the viewport height (e.g. 6.1.0's `html, body, #app`) are out
# of scope.
EXPAND_CHART_TABLE_CLIP_JS = f"""
(maxPixels) => {{
    const containers = document.querySelectorAll('{CHART_CONTAINER_SELECTOR}');
    if (containers.length !== 1 || containers[0].closest('.dashboard-chart')) {{
        return;
    }}
    const chain = new Set();
    containers[0].querySelectorAll('table, [role="table"]').forEach((table) => {{
        if (table.closest('{AG_GRID_HOST_SELECTOR}')) {{ return; }}
        for (let el = table.parentElement; el && el !== containers[0];
             el = el.parentElement) {{
            chain.add(el);
        }}
    }});
    // One pass lifts one nesting level at most: an outer wrapper whose fixed
    // height is exactly its (still-clipped) child's reports no overflow of
    // its own until that child has grown, so it is invisible to the gate
    // below on the pass that lifts the child. A chart nested deeper than a
    // fixed pass count would keep an outer wrapper clipped and cut rows --
    // hence a bound taken from the chain itself. A node is lifted once: one
    // that still reports overflow afterwards (e.g. an absolutely positioned
    // descendant hanging past its bottom, or an `!important` height) has
    // nothing more to give, and re-checking it would keep every pass alive
    // until the bound -- one read per chain node per pass. So each pass lifts
    // at least one new node or breaks out.
    const pending = new Set(chain);
    for (let pass = 0; pass <= chain.size; pass += 1) {{
        // Read every node before writing any, so each pass costs one layout.
        const clipped = Array.from(pending).filter(
            (el) => el.scrollHeight > el.clientHeight + 1
        );
        if (!clipped.length) {{ break; }}
        clipped.forEach((el) => {{
            pending.delete(el);
            el.style.overflow = 'visible';
            el.style.height = 'auto';
            el.style.maxHeight = 'none';
        }});
    }}
    // Cap the outermost lifted node so `.chart-container` (and its
    // scrollHeight, which the tiling decision reads) stays bounded. The
    // budget arrives in device pixels, so the height it allows depends on the
    // capture's width and on how many device pixels each CSS pixel costs: a
    // fixed CSS-pixel ceiling would both truncate captures that are nowhere
    // near the limit and overshoot it on a wide or high-density window.
    //
    // That node is `.slice_container`, a centered flex column (Chart.tsx), so
    // the cap alone would window the middle of the table and crop its
    // headings and first rows away along with the tail; align it to the top
    // so what is dropped is only the tail. The property is inert on a
    // non-flex node.
    const top = Array.from(chain).find(
        (el) => el.parentElement === containers[0]
    );
    const width = containers[0].getBoundingClientRect().width;
    const dpr = window.devicePixelRatio || 1;
    const maxHeightPx = maxPixels > 0 && width > 0
        ? Math.floor(maxPixels / (width * dpr * dpr))
        : 0;
    if (top && maxHeightPx > 0 && top.scrollHeight > maxHeightPx) {{
        top.style.maxHeight = maxHeightPx + 'px';
        top.style.overflow = 'hidden';
        top.style.justifyContent = 'flex-start';
    }}
}}
"""


def combine_screenshot_tiles(
    screenshot_tiles: list[bytes],
    *,
    allow_partial_fallback: bool = True,
    log_context: str | None = None,
) -> bytes:
    """
    Combine multiple screenshot tiles into a single vertical image.

    Args:
        screenshot_tiles: List of screenshot bytes in PNG format
        log_context: Optional identifier (e.g. report execution id, or a
            thumbnail cache key) appended to log lines for tracing.

    Returns:
        Combined screenshot as bytes
    """
    if not screenshot_tiles:
        return b""

    if len(screenshot_tiles) == 1:
        return screenshot_tiles[0]

    context_suffix = f" [{log_context}]" if log_context else ""
    try:
        # Open all images
        images = [Image.open(io.BytesIO(tile)) for tile in screenshot_tiles]

        # Calculate total dimensions
        total_width = max(img.width for img in images)
        total_height = sum(img.height for img in images)

        # Create combined image
        combined = Image.new("RGB", (total_width, total_height), "white")

        # Paste each tile
        y_offset = 0
        for img in images:
            combined.paste(img, (0, y_offset))
            y_offset += img.height

        # Convert back to bytes
        output = io.BytesIO()
        combined.save(output, format="PNG")
        return output.getvalue()

    except Exception as e:
        logger.exception("Failed to combine screenshot tiles: %s%s", e, context_suffix)
        if allow_partial_fallback:
            # Preserve the historical thumbnail behavior. Scheduled reports
            # opt out because delivering only the first tile is incomplete.
            return screenshot_tiles[0]
        raise


def read_page_background_color(
    page: "Page", log_context: str | None = None
) -> tuple[int, int, int] | None:
    """Read the colour of the page behind the dashboard, or None if unknown.

    Anything other than three integers in 0..255 is treated as unknown, so a
    page that cannot be read only costs the trim.
    """
    try:
        color = page.evaluate(PAGE_BACKGROUND_COLOR_JS)
    except (SoftTimeLimitExceeded, ReportExecutionBudgetExceededError):
        raise
    except Exception:  # noqa: BLE001  # an unreadable page only costs the trim
        logger.warning(
            "Unable to read the page background colour%s",
            f" [{log_context}]" if log_context else "",
            exc_info=True,
        )
        return None
    if (
        isinstance(color, list)
        and len(color) == 3
        and all(
            isinstance(channel, int)
            and not isinstance(channel, bool)
            and 0 <= channel <= 255
            for channel in color
        )
    ):
        return color[0], color[1], color[2]
    return None


def trim_trailing_background_rows(
    screenshot: bytes,
    background: tuple[int, int, int],
    log_context: str | None = None,
) -> bytes:
    """Remove the blank band below the content of a PNG capture.

    A row is blank only if every pixel is exactly ``background``. As many
    background rows as lead the image (the top margin) are kept below the last
    row that differs, so the frame stays symmetric. Every failure, and every
    capture with nothing to remove, returns the original bytes object: trimming
    only ever errs toward leaving blank space.
    """
    try:
        with Image.open(io.BytesIO(screenshot)) as probe:
            # The integrity check delivery validation applies. Decoding alone
            # tolerates a bad checksum or a missing IEND, so re-encoding without
            # it would turn bytes validation rejects into bytes it accepts.
            probe.verify()
        with Image.open(io.BytesIO(screenshot)) as image:
            # 8-bit truecolour only: what Chromium emits and the tile combiner
            # writes. Pillow reports a 16-bit capture as plain RGB and narrows
            # it, so the raw sample format is checked rather than the mode.
            raw_modes: list[object] = [tile.args for tile in image.tile]
            if (
                raw_modes not in (["RGB"], ["RGBA"])
                or getattr(image, "n_frames", 1) != 1
                or "transparency" in image.info
            ):
                return screenshot
            width, height = image.size
            background_row = (
                bytes(background) + (b"\xff" if image.mode == "RGBA" else b"")
            ) * width

            def is_background(row: int) -> bool:
                return image.crop((0, row, width, row + 1)).tobytes() == background_row

            top_margin = 0
            while top_margin < height and is_background(top_margin):
                top_margin += 1
            if top_margin == height:
                return screenshot  # nothing but background: validation judges it
            content_bottom = height
            while is_background(content_bottom - 1):
                content_bottom -= 1
            kept_height = content_bottom + top_margin
            if kept_height >= height:
                return screenshot
            output = io.BytesIO()
            image.crop((0, 0, width, kept_height)).save(output, format="PNG")
            logger.info(
                "report_capture_trimmed height_px=%s->%s%s",
                height,
                kept_height,
                f" [{log_context}]" if log_context else "",
            )
            return output.getvalue()
    except (SoftTimeLimitExceeded, ReportExecutionBudgetExceededError):
        raise
    except Exception:  # noqa: BLE001  # an image that cannot be read is left as it is
        logger.warning(
            "Unable to trim the screenshot to its content%s",
            f" [{log_context}]" if log_context else "",
            exc_info=True,
        )
        return screenshot


def trim_report_screenshot_to_content(
    page: "Page",
    screenshot: bytes,
    report_execution_context: ReportExecutionContext | None = None,
    log_context: str | None = None,
) -> bytes:
    """End a finished report capture at its content instead of the capture window.

    A full-page capture is never shorter than the capture window, so a dashboard
    that ends above the window bottom comes with a band of empty page background.
    The page nominates the background colour and the image confirms it on every
    removed row; when either is unavailable the capture is returned untouched.
    """
    context = report_execution_context
    delivery_context = (
        context if context is not None and context.validate_for_delivery else None
    )
    if delivery_context is not None:
        # The blank-capture verdict belongs to the capture as taken: one that
        # fails here is never trimmed into one that passes. Returns at once for
        # bytes this context already approved (the tiled combined image).
        validate_report_screenshot(screenshot, delivery_context)
    background = read_page_background_color(page, log_context)
    if background is None:
        return screenshot
    trimmed = trim_trailing_background_rows(screenshot, background, log_context)
    if trimmed is screenshot:
        return screenshot
    if delivery_context is not None:
        # Approval is keyed to exact bytes. The original was approved just
        # above, so the rows that remain carry its content verdict; the new
        # bytes still have to pass the decode checks.
        validate_report_screenshot(trimmed, delivery_context, content_validated=True)
    return trimmed


def take_tiled_screenshot(  # noqa: C901
    page: "Page",
    element_name: str,
    tile_height: int,
    load_wait: int = 60,
    animation_wait: int = 0,
    log_context: str | None = None,
    report_execution_context: ReportExecutionContext | None = None,
    url: str | None = None,
    screenshot_started_at: float | None = None,
    require_complete_capture: bool = False,
) -> bytes | None:
    """
    Take a tiled screenshot of a large dashboard by scrolling and capturing sections.

    Args:
        page: Playwright page object
        element_name: CSS class name of the element to screenshot
        tile_height: Height of each tile in pixels
        load_wait: Seconds to wait for charts to load per tile (default 60)
        animation_wait: Seconds to wait for chart animations per tile (default 0)
        log_context: Optional identifier (e.g. report execution id, or a
            cache key for thumbnails) appended to log lines so a slow/timed-out
            capture can be traced back to the run that produced it.
        report_execution_context: Shared report identifiers, phase reserves,
            and end-to-end deadline. Thumbnail callers leave this unset.
        url: Dashboard URL included in structured capture logs.
        screenshot_started_at: Optional time.monotonic() timestamp taken at
            the start of the overall screenshot operation (before browser
            navigation), so pre-capture time counts against the non-report
            task budget -- the same clock _wait_for_charts_ready uses.
            Ignored when a report_execution_context provides its own
            deadline; falls back to "now" when omitted.
        require_complete_capture: Use fail-closed readiness, stability, and
            blank-capture behavior for API/UI dashboard exports.

    Returns:
        Combined screenshot bytes or None if failed

    Raises:
        TiledScreenshotBudgetExceededError: If the total time budget for the
            tiled-screenshot operation runs out before every tile has been
            verifiably captured. Callers must treat this as a hard failure
            rather than fall back to an unchecked/partial screenshot.
    """
    if report_execution_context:
        log_context = report_execution_context.log_context
    expected_chart_count = (
        report_execution_context.expected_chart_count
        if report_execution_context
        else None
    )
    strict_capture = report_execution_context is not None or require_complete_capture
    empty_tab_suffix = (
        report_execution_context.empty_tab_pane_suffix
        if report_execution_context
        else None
    )
    # Reports otherwise wait on the whole remaining budget for slow charts. A
    # selected tab known to be chart-free is bounded like any other wait.
    readiness_wait_cap = (
        float(load_wait)
        if report_execution_context is None or empty_tab_suffix is not None
        else None
    )
    context_suffix = f" [{log_context}]" if log_context else ""
    # Set right before re-raising the per-tile readiness timeout below, and
    # checked in the except block at the bottom of this function.
    readiness_timeout = False
    if screenshot_started_at is None:
        screenshot_started_at = time.monotonic()
    observed_holder_states: dict[str, str] = {}
    task_budget = (
        None
        if report_execution_context
        else resolve_screenshot_task_budget_seconds(log_context)
    )
    # Non-report callers (thumbnails) have no execution deadline; cap the
    # whole tiled operation against the running Celery task's own limit,
    # falling back to a fixed total ceiling when no usable limit exists --
    # per-tile waits accumulate, so "no budget" must not mean "uncapped"
    # (#42118; see TILED_SCREENSHOT_TOTAL_WAIT_BUDGET_SECONDS).
    if report_execution_context is None and task_budget is None:
        task_budget = float(TILED_SCREENSHOT_TOTAL_WAIT_BUDGET_SECONDS)

    def _deadline_values() -> tuple[float, float | None]:
        if report_execution_context:
            deadline = report_execution_context.deadline
            return deadline.elapsed_seconds, deadline.remaining_seconds
        elapsed = max(0.0, time.monotonic() - screenshot_started_at)
        remaining = task_budget - elapsed if task_budget is not None else None
        return elapsed, remaining

    def _timeout_seconds(
        phase: str,
        *,
        requested_seconds: float | None = None,
        reserve_seconds: float = 0.0,
    ) -> float:
        if report_execution_context:
            return report_execution_context.deadline.timeout_seconds(
                phase,
                requested_seconds=requested_seconds,
                reserve_seconds=reserve_seconds,
            )
        elapsed, remaining = _deadline_values()
        if remaining is not None and remaining <= 0:
            raise TiledScreenshotBudgetExceededError(
                f"Tiled screenshot budget of {task_budget:.2f}s exhausted "
                f"before {phase} after {elapsed:.2f}s"
            )
        if remaining is None:
            return float(requested_seconds or load_wait)
        if requested_seconds is None or requested_seconds <= 0:
            return remaining
        return min(float(requested_seconds), remaining)

    def _record_visible_holder_states(
        holder_states: object,
        *,
        tile_number: int,
    ) -> None:
        """Record each report holder's strongest visible terminal state."""

        if not isinstance(holder_states, list):
            return
        state_priority = {"rendered": 1, "empty": 2, "error": 3}
        for position, holder in enumerate(holder_states):
            if not isinstance(holder, dict):
                continue
            state = holder.get("state")
            if not isinstance(state, str) or state not in state_priority:
                continue
            chart_id = holder.get("chartId")
            holder_key = (
                f"chart:{chart_id}"
                if chart_id is not None
                else f"tile:{tile_number}:holder:{position}"
            )
            existing_state = observed_holder_states.get(holder_key)
            if (
                existing_state is None
                or state_priority[state] > state_priority[existing_state]
            ):
                observed_holder_states[holder_key] = state

    try:
        # Get the target element
        element = page.locator(f".{element_name}")
        element.wait_for(
            timeout=_timeout_seconds(
                "dashboard_mount",
                requested_seconds=30,
                reserve_seconds=(
                    report_execution_context.readiness_reserve_seconds
                    if report_execution_context
                    else 0.0
                ),
            )
            * 1000
        )

        if strict_capture:
            if report_execution_context:
                # Bootstrap gates the layout and keeps the remaining budget;
                # only "layout rendered, nothing mounted" is bounded below.
                layout_wait = _timeout_seconds(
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
                        "aborting before dimensions, capture, or delivery",
                        url,
                        layout_wait,
                        context_suffix,
                    )
                    readiness_timeout = True
                    raise
                try:
                    raise_if_dashboard_crashed(layout_state, url, context_suffix)
                except DashboardRenderCrashedError:
                    readiness_timeout = True
                    raise
            mount_wait = _timeout_seconds(
                "chart_holder_mount",
                requested_seconds=float(load_wait),
                reserve_seconds=(
                    report_execution_context.readiness_reserve_seconds
                    if report_execution_context
                    else 0.0
                ),
            )
            try:
                page.wait_for_function(
                    (
                        report_mounted_js(empty_tab_suffix)
                        if report_execution_context
                        else DASHBOARD_LAYOUT_READY_JS
                    ),
                    timeout=mount_wait * 1000,
                )
            except PlaywrightTimeout:
                holder_states = page.evaluate(FIND_CHART_HOLDER_STATES_JS)
                diagnostics = ChartHolderDiagnostics.from_holder_states(holder_states)
                elapsed, remaining = _deadline_values()
                logger.warning(
                    "report_readiness_terminal url=%s expected_holders=%s "
                    "mounted_holders=%s ready_holders=%s rendered_holders=%s "
                    "empty_holders=%s error_holders=%s virtualized_holders=%s "
                    "unready_holders=%s semantic_success=%s semantic_policy=%s "
                    "elapsed_seconds=%.2f remaining_seconds=%s "
                    "effective_wait_seconds=%.2f%s "
                    "terminal_reason=zero_holders_timeout states=%s; "
                    "aborting before dimensions, capture, or delivery",
                    url,
                    expected_chart_count,
                    diagnostics.mounted_holders,
                    diagnostics.ready_holders,
                    diagnostics.rendered_holders,
                    diagnostics.empty_holders,
                    diagnostics.error_holders,
                    diagnostics.virtualized_holders,
                    diagnostics.unready_holders,
                    diagnostics.semantic_success,
                    CHART_HOLDER_SEMANTIC_POLICY,
                    elapsed,
                    f"{remaining:.2f}" if remaining is not None else None,
                    mount_wait,
                    context_suffix,
                    holder_states,
                )
                readiness_timeout = True
                if report_execution_context:
                    raise ChartHoldersNeverMountedError(
                        f"No chart holder mounted within {mount_wait:.0f}s"
                    ) from None
                raise

        # Get dashboard dimensions and position
        element_info = page.evaluate(f"""() => {{
            const el = document.querySelector(".{element_name}");
            const rect = el.getBoundingClientRect();
            return {{
                width: el.scrollWidth,
                height: el.scrollHeight,
                left: rect.left + window.scrollX,
                top: rect.top + window.scrollY,
            }};
        }}""")

        dashboard_width = element_info["width"]
        dashboard_height = element_info["height"]
        dashboard_left = element_info["left"]
        dashboard_top = element_info["top"]

        logger.info(
            "Dashboard: %sx%spx at (%s, %s)%s",
            dashboard_width,
            dashboard_height,
            dashboard_left,
            dashboard_top,
            context_suffix,
        )

        # Calculate number of tiles needed
        num_tiles = max(1, (dashboard_height + tile_height - 1) // tile_height)
        logger.info("Taking %s screenshot tiles%s", num_tiles, context_suffix)

        screenshot_tiles: list[bytes] = []
        blank_tile_retries = 0
        contentful_tile_indexes: list[int] = []

        def _raise_if_budget_exhausted() -> None:
            elapsed, remaining = _deadline_values()
            if remaining is None or remaining > 0:
                return
            # A customer-side chart-loading issue (a slow/hung dashboard),
            # not a Superset system fault, so this is a WARNING rather
            # than an ERROR -- consistent with #38130/#38441, which
            # deliberately downgraded screenshot timeout logs the same way.
            logger.warning(
                "Tiled screenshot time budget exhausted on tile %s/%s: "
                "%s/%s tiles captured so far, %.1fs elapsed. Aborting "
                "instead of capturing remaining tiles unchecked.%s",
                i + 1,
                num_tiles,
                len(screenshot_tiles),
                num_tiles,
                elapsed,
                context_suffix,
            )
            raise TiledScreenshotBudgetExceededError(
                f"Tiled screenshot budget exhausted "
                f"after {len(screenshot_tiles)}/{num_tiles} tiles"
            )

        for i in range(num_tiles):
            # Check the time budget before starting this tile's readiness wait.
            # If it's already exhausted, we can no longer verify this (or any
            # later) tile is actually ready to capture -- fail loudly instead
            # of silently snapshotting a spinner or blank chart, or running
            # past the Celery task time limit and getting SIGKILLed.
            _raise_if_budget_exhausted()

            # Calculate scroll position to show this tile's content
            scroll_y = dashboard_top + (i * tile_height)

            page.evaluate(f"window.scrollTo(0, {scroll_y})")
            logger.debug(
                "Scrolled window to %s for tile %s/%s%s",
                scroll_y,
                i + 1,
                num_tiles,
                context_suffix,
            )
            # Wait for scroll to settle and content to load
            page.wait_for_timeout(SCROLL_SETTLE_TIMEOUT_MS)

            # Re-check after the scroll-settle sleep -- which itself consumes
            # real wall-clock time -- so the readiness-check timeout below is
            # derived from a fresh remaining value instead of a stale one
            # that would let each tile overrun the budget by up to one settle
            # interval (_timeout_seconds also recomputes at call time).
            _raise_if_budget_exhausted()

            # Wait for every chart holder visible in the current viewport to reach
            # a terminal state (rendered chart or error/empty state), capped at
            # whatever remains of the total time budget so a slow dashboard
            # degrades gracefully instead of exceeding it. Only check
            # viewport-visible chart holders to avoid blocking on virtualization
            # placeholders rendered for off-screen charts. A holder that hasn't
            # mounted anything yet does not satisfy this check -- unlike checking
            # for the absence of `.loading`, which passes vacuously in that case.
            tile_wait_start = time.monotonic()
            tile_load_wait = _timeout_seconds(
                "chart_readiness",
                requested_seconds=readiness_wait_cap,
                reserve_seconds=(
                    report_execution_context.readiness_reserve_seconds
                    if report_execution_context
                    else 0.0
                ),
            )
            tile_readiness_predicate = (
                report_ready_js(False, empty_tab_suffix)
                if report_execution_context
                else (
                    DASHBOARD_CHART_HOLDERS_READY_JS
                    if require_complete_capture
                    else CHART_HOLDERS_READY_JS
                )
            )
            try:
                page.wait_for_function(
                    tile_readiness_predicate,
                    timeout=tile_load_wait * 1000,
                )
            except PlaywrightTimeout:
                tile_elapsed = time.monotonic() - tile_wait_start
                unready_chart_holders = page.evaluate(FIND_UNREADY_CHART_HOLDERS_JS)
                holder_states = page.evaluate(FIND_CHART_HOLDER_STATES_JS)
                diagnostics = ChartHolderDiagnostics.from_holder_states(holder_states)
                elapsed, remaining = _deadline_values()
                # A chart failing to load in time is a customer chart-loading
                # issue (slow query, error state, etc.), not a Superset system
                # fault, so this stays at WARNING -- the report still fails
                # loudly via the `raise` below. See #38130 / #38441, which
                # made the same call for the other screenshot timeout paths.
                logger.warning(
                    "report_readiness_terminal url=%s expected_holders=%s "
                    "mounted_holders=%s ready_holders=%s rendered_holders=%s "
                    "empty_holders=%s error_holders=%s virtualized_holders=%s "
                    "unready_holders=%s semantic_success=%s semantic_policy=%s "
                    "tile=%s/%s tiles_captured=%s/%s "
                    "tile_elapsed_seconds=%.2f elapsed_seconds=%.2f "
                    "remaining_seconds=%s effective_wait_seconds=%.2f%s "
                    "terminal_reason=readiness_timeout "
                    "unready_holder_states=%s states=%s; "
                    "aborting before capture or delivery",
                    url,
                    (
                        report_execution_context.expected_chart_count
                        if report_execution_context
                        else None
                    ),
                    diagnostics.mounted_holders,
                    diagnostics.ready_holders,
                    diagnostics.rendered_holders,
                    diagnostics.empty_holders,
                    diagnostics.error_holders,
                    diagnostics.virtualized_holders,
                    diagnostics.unready_holders,
                    diagnostics.semantic_success,
                    CHART_HOLDER_SEMANTIC_POLICY,
                    i + 1,
                    num_tiles,
                    len(screenshot_tiles),
                    num_tiles,
                    tile_elapsed,
                    elapsed,
                    f"{remaining:.2f}" if remaining is not None else None,
                    tile_load_wait,
                    context_suffix,
                    unready_chart_holders,
                    holder_states,
                )
                readiness_timeout = True
                raise
            else:
                tile_elapsed = time.monotonic() - tile_wait_start
                if report_execution_context:
                    try:
                        holder_states = page.evaluate(FIND_CHART_HOLDER_STATES_JS)
                        if not isinstance(holder_states, list):
                            holder_states = []
                    except (SoftTimeLimitExceeded, ReportExecutionBudgetExceededError):
                        raise
                    except Exception:  # noqa: BLE001  # diagnostics must not discard valid tiles
                        logger.warning(
                            "Unable to collect per-tile chart-holder diagnostics%s",
                            context_suffix,
                            exc_info=True,
                        )
                        holder_states = []
                    diagnostics = ChartHolderDiagnostics.from_holder_states(
                        holder_states
                    )
                    _record_visible_holder_states(
                        holder_states,
                        tile_number=i + 1,
                    )
                    elapsed, remaining = _deadline_values()
                    logger.info(
                        "report_readiness_tile url=%s expected_holders=%s "
                        "mounted_holders=%s ready_holders=%s rendered_holders=%s "
                        "empty_holders=%s error_holders=%s "
                        "virtualized_holders=%s unready_holders=%s "
                        "semantic_success=%s semantic_policy=%s tile=%s/%s "
                        "tile_elapsed_seconds=%.2f elapsed_seconds=%.2f "
                        "remaining_seconds=%s%s",
                        url,
                        report_execution_context.expected_chart_count,
                        diagnostics.mounted_holders,
                        diagnostics.ready_holders,
                        diagnostics.rendered_holders,
                        diagnostics.empty_holders,
                        diagnostics.error_holders,
                        diagnostics.virtualized_holders,
                        diagnostics.unready_holders,
                        diagnostics.semantic_success,
                        CHART_HOLDER_SEMANTIC_POLICY,
                        i + 1,
                        num_tiles,
                        tile_elapsed,
                        elapsed,
                        f"{remaining:.2f}" if remaining is not None else None,
                        context_suffix,
                    )
                logger.debug(
                    "Tile %s/%s chart holders ready after %.2fs "
                    "(effective_wait=%.2fs)%s",
                    i + 1,
                    num_tiles,
                    tile_elapsed,
                    tile_load_wait,
                    context_suffix,
                )
            readiness_wait_elapsed = time.monotonic() - tile_wait_start

            # Wait for chart animations (e.g. ECharts) to finish after spinner clears.
            # The global animation wait before tiling only covers the first tile;
            # subsequent tiles need their own wait after data loads. Capped at
            # whatever remains of the budget; unlike the readiness wait above this
            # is cosmetic settling, not a readiness check, so we simply skip it
            # (rather than raise) once the budget runs out.
            animation_wait_elapsed = 0.0
            if animation_wait > 0:
                # Cosmetic settling, not a readiness check: cap at whatever
                # remains and simply skip (rather than raise) once the
                # deadline/budget runs out.
                if report_execution_context:
                    try:
                        tile_animation_wait = min(
                            float(animation_wait),
                            _timeout_seconds(
                                "chart_animation",
                                reserve_seconds=(
                                    report_execution_context.readiness_reserve_seconds
                                ),
                            ),
                        )
                    except ReportExecutionBudgetExceededError:
                        tile_animation_wait = 0.0
                else:
                    try:
                        tile_animation_wait = _timeout_seconds(
                            "chart_animation",
                            requested_seconds=float(animation_wait),
                        )
                    except TiledScreenshotBudgetExceededError:
                        tile_animation_wait = 0.0
                if tile_animation_wait > 0:
                    animation_wait_start = time.monotonic()
                    page.wait_for_timeout(tile_animation_wait * 1000)
                    animation_wait_elapsed = time.monotonic() - animation_wait_start

            # Per-tile timing breakdown so slow dashboards can be profiled from
            # logs alone. DEBUG rather than INFO: this fires once per tile, and
            # large dashboards can have dozens of tiles per report run.
            logger.debug(
                "Tile %s/%s timing: %.2fs waiting for chart readiness, "
                "%.2fs waiting for animations.%s",
                i + 1,
                num_tiles,
                readiness_wait_elapsed,
                animation_wait_elapsed,
                context_suffix,
            )

            # Calculate what portion of the element we want to capture for this tile
            tile_start_in_element = i * tile_height
            remaining_content = dashboard_height - tile_start_in_element
            clip_height = min(tile_height, remaining_content)
            clip_y = (
                0
                if tile_height < remaining_content
                else tile_height - remaining_content
            )
            clip_x = dashboard_left

            # Skip tile if dimensions are invalid (width or height <= 0)
            # This can happen if element is completely scrolled out of viewport
            if clip_height <= 0 or clip_y < 0:
                logger.warning(
                    "Skipping tile %s/%s due to invalid clip dimensions: "
                    "x=%s, y=%s, width=%s, height=%s "
                    "(element may be scrolled out of viewport).%s",
                    i + 1,
                    num_tiles,
                    clip_x,
                    clip_y,
                    dashboard_width,
                    clip_height,
                    context_suffix,
                )
                continue

            # Clip to capture only the current tile portion of the element
            clip = {
                "x": clip_x,
                "y": clip_y,
                "width": dashboard_width,
                "height": clip_height,
            }

            holder_count_failed = False
            try:
                holder_counts = page.evaluate(
                    CONTENTFUL_CHART_HOLDERS_IN_CLIP_JS,
                    {"top": clip_y, "bottom": clip_y + clip_height},
                )
                if not (
                    isinstance(holder_counts, dict)
                    and isinstance(holder_counts.get("total"), int)
                    and isinstance(holder_counts.get("contentful"), int)
                ):
                    raise ValueError("Unexpected chart-holder count result")
                total_chart_holders = holder_counts["total"]
                contentful_chart_holders = holder_counts["contentful"]
            except Exception:  # noqa: BLE001
                logger.warning(
                    "Unable to count chart holders intersecting tile %s/%s%s",
                    i + 1,
                    num_tiles,
                    context_suffix,
                    exc_info=True,
                )
                holder_count_failed = True
                total_chart_holders = 0
                contentful_chart_holders = 0

            if (
                total_chart_holders == 0
                and report_execution_context
                and report_execution_context.expected_chart_count
            ):
                logger.warning(
                    "report_capture_no_chart_holders tile=%s/%s "
                    "expected_holders=%s holder_count_failed=%s%s",
                    i + 1,
                    num_tiles,
                    report_execution_context.expected_chart_count,
                    holder_count_failed,
                    context_suffix,
                )

            # Take screenshot with clipping to capture only this tile's content
            tile_screenshot: bytes | None = None
            for capture_attempt in range(1, TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS + 1):
                if strict_capture:
                    stable_wait = _timeout_seconds(
                        "capture_readiness_stability",
                        requested_seconds=readiness_wait_cap,
                        reserve_seconds=(
                            report_execution_context.readiness_reserve_seconds
                            if report_execution_context
                            else 0.0
                        ),
                    )
                    try:
                        waited_for_stability = wait_for_stable_readiness(
                            page,
                            (
                                _stable_readiness_js(
                                    report_ready_js(False, empty_tab_suffix)
                                )
                                if report_execution_context
                                else STABLE_DASHBOARD_CHART_HOLDERS_READY_JS
                            ),
                            stable_wait,
                        )
                        if require_complete_capture and not waited_for_stability:
                            raise TiledScreenshotBudgetExceededError(
                                "Screenshot task budget cannot satisfy capture "
                                "readiness stability"
                            )
                        logger.info(
                            "report_capture_readiness_stable tile=%s/%s "
                            "attempt=%s/%s stability_ms=%s skipped=%s%s",
                            i + 1,
                            num_tiles,
                            capture_attempt,
                            TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS,
                            REPORT_CAPTURE_READINESS_STABILITY_MS,
                            not waited_for_stability,
                            context_suffix,
                        )
                    except PlaywrightTimeout:
                        logger.warning(
                            "report_capture_readiness_changed tile=%s/%s "
                            "attempt=%s/%s%s; aborting before capture or delivery",
                            i + 1,
                            num_tiles,
                            capture_attempt,
                            TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS,
                            context_suffix,
                            exc_info=True,
                        )
                        readiness_timeout = True
                        raise
                capture_timeout = (
                    _timeout_seconds(
                        "screenshot_capture",
                        requested_seconds=TILED_SCREENSHOT_CAPTURE_TIMEOUT_SECONDS,
                        reserve_seconds=(
                            report_execution_context.post_capture_reserve_seconds
                            if report_execution_context
                            else 0.0
                        ),
                    )
                    if report_execution_context or task_budget is not None
                    else None
                )
                capture_started_at = time.monotonic()
                try:
                    candidate = page.screenshot(
                        type="png",
                        clip=clip,
                        **(
                            {"timeout": capture_timeout * 1000}
                            if capture_timeout is not None
                            else {}
                        ),
                    )
                except PlaywrightTimeout as ex:
                    capture_elapsed = time.monotonic() - capture_started_at
                    logger.warning(
                        "report_capture_tile_timeout tile=%s/%s attempt=%s/%s "
                        "capture_elapsed_seconds=%.2f%s",
                        i + 1,
                        num_tiles,
                        capture_attempt,
                        TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS,
                        capture_elapsed,
                        context_suffix,
                    )
                    if capture_attempt == TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS:
                        raise ScreenshotCaptureTimeoutError(
                            f"Chromium timed out capturing tile {i + 1}/{num_tiles} "
                            f"after {capture_attempt} attempts"
                        ) from ex
                else:
                    capture_elapsed = time.monotonic() - capture_started_at
                    if require_complete_capture and not bool(
                        page.evaluate(tile_readiness_predicate)
                    ):
                        logger.warning(
                            "report_capture_readiness_changed capture=tile "
                            "tile=%s/%s attempt=%s/%s%s; discarding candidate "
                            "captured during a render transition",
                            i + 1,
                            num_tiles,
                            capture_attempt,
                            TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS,
                            context_suffix,
                        )
                        if capture_attempt == TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS:
                            raise ScreenshotCaptureReadinessChangedError(
                                "Dashboard readiness changed during tile "
                                f"{i + 1}/{num_tiles} capture after "
                                f"{capture_attempt} attempts"
                            )
                        continue
                    blankness = get_screenshot_blankness_metrics(candidate)
                    is_blank = blankness.is_blank and (
                        contentful_chart_holders > 0 or holder_count_failed
                    )
                    logger.info(
                        "report_capture_validation capture=tile tile=%s/%s "
                        "attempt=%s/%s capture_elapsed_seconds=%.2f "
                        "contentful_chart_holders=%s is_blank=%s "
                        "dominant_pixel_ratio=%.5f near_white_pixel_ratio=%.5f "
                        "mean_luminance=%.2f luminance_stddev=%.2f entropy=%.3f "
                        "structural_edge_ratio=%.5f%s",
                        i + 1,
                        num_tiles,
                        capture_attempt,
                        TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS,
                        capture_elapsed,
                        contentful_chart_holders,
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
                        tile_screenshot = candidate
                        break
                    blank_tile_retries += 1
                    logger.warning(
                        "report_capture_blank_tile tile=%s/%s attempt=%s/%s "
                        "capture_elapsed_seconds=%.2f contentful_chart_holders=%s "
                        "dominant_pixel_ratio=%.5f near_white_pixel_ratio=%.5f "
                        "mean_luminance=%.2f luminance_stddev=%.2f entropy=%.3f "
                        "structural_edge_ratio=%.5f%s",
                        i + 1,
                        num_tiles,
                        capture_attempt,
                        TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS,
                        capture_elapsed,
                        contentful_chart_holders,
                        blankness.dominant_pixel_ratio,
                        blankness.near_white_pixel_ratio,
                        blankness.mean_luminance,
                        blankness.luminance_stddev,
                        blankness.entropy,
                        blankness.structural_edge_ratio,
                        context_suffix,
                    )
                    if capture_attempt == TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS:
                        if strict_capture:
                            # Exhausted retries must never turn a rejected report
                            # tile into accepted content. Only thumbnails may
                            # retain a blank capture below.
                            if report_execution_context:
                                report_execution_context.reject_capture(
                                    f"blank_tile:{i + 1}/{num_tiles}"
                                )
                            raise ScreenshotBlankCaptureError(
                                "Chromium returned a blank tile "
                                f"{i + 1}/{num_tiles} after {capture_attempt} attempts"
                            )
                        tile_screenshot = candidate
                        logger.warning(
                            "thumbnail_capture_blank_tile_retained tile=%s/%s "
                            "attempts=%s contentful_chart_holders=%s "
                            "dominant_pixel_ratio=%.5f near_white_pixel_ratio=%.5f "
                            "mean_luminance=%.2f luminance_stddev=%.2f entropy=%.3f "
                            "structural_edge_ratio=%.5f%s",
                            i + 1,
                            num_tiles,
                            capture_attempt,
                            contentful_chart_holders,
                            blankness.dominant_pixel_ratio,
                            blankness.near_white_pixel_ratio,
                            blankness.mean_luminance,
                            blankness.luminance_stddev,
                            blankness.entropy,
                            blankness.structural_edge_ratio,
                            context_suffix,
                        )
                        break

                _raise_if_budget_exhausted()
                repaint_timeout = _timeout_seconds(
                    "screenshot_repaint",
                    requested_seconds=5.0,
                    reserve_seconds=(
                        report_execution_context.post_capture_reserve_seconds
                        if report_execution_context
                        else 0.0
                    ),
                )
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
                        "report_capture_repaint_timeout tile=%s/%s attempt=%s/%s%s",
                        i + 1,
                        num_tiles,
                        capture_attempt,
                        TILED_SCREENSHOT_MAX_CAPTURE_ATTEMPTS,
                        context_suffix,
                        exc_info=True,
                    )

            assert tile_screenshot is not None
            screenshot_tiles.append(tile_screenshot)
            if contentful_chart_holders > 0 or holder_count_failed:
                contentful_tile_indexes.append(i)

            logger.debug(
                "Captured tile %s/%s with clip %s%s",
                i + 1,
                num_tiles,
                clip,
                context_suffix,
            )

        # Combine all tiles
        try:
            holder_states = page.evaluate(FIND_CHART_HOLDER_STATES_JS)
            if not isinstance(holder_states, list):
                holder_states = []
        except Exception:  # noqa: BLE001  # diagnostics must not discard valid tiles
            logger.warning(
                "Unable to collect final chart-holder diagnostics%s",
                context_suffix,
                exc_info=True,
            )
            holder_states = []
        diagnostics = ChartHolderDiagnostics.from_holder_states(
            (
                [{"state": state} for state in observed_holder_states.values()]
                if observed_holder_states
                else holder_states
            )
        )
        elapsed, remaining = _deadline_values()
        if blank_tile_retries:
            logger.info(
                "report_capture_blank_tile_retries count=%s%s",
                blank_tile_retries,
                context_suffix,
            )
        logger.info(
            "report_readiness_ready url=%s expected_holders=%s mounted_holders=%s "
            "ready_holders=%s rendered_holders=%s empty_holders=%s "
            "error_holders=%s virtualized_holders=%s unready_holders=%s "
            "semantic_success=%s semantic_policy=%s ag_grid_waited_holders=%s "
            "blank_tile_retries=%s "
            "elapsed_seconds=%.2f "
            "remaining_seconds=%s%s",
            url,
            (
                report_execution_context.expected_chart_count
                if report_execution_context
                else None
            ),
            diagnostics.mounted_holders,
            diagnostics.ready_holders,
            diagnostics.rendered_holders,
            diagnostics.empty_holders,
            diagnostics.error_holders,
            diagnostics.virtualized_holders,
            diagnostics.unready_holders,
            diagnostics.semantic_success,
            CHART_HOLDER_SEMANTIC_POLICY,
            sum(holder.get("agGridWaitObserved") is True for holder in holder_states),
            blank_tile_retries,
            elapsed,
            f"{remaining:.2f}" if remaining is not None else None,
            context_suffix,
        )
        if diagnostics.error_holders:
            logger.warning(
                "report_semantic_status url=%s expected_holders=%s "
                "rendered_holders=%s empty_holders=%s error_holders=%s "
                "semantic_success=false semantic_policy=%s%s; "
                "capture completed, but the report contains terminal chart errors",
                url,
                (
                    report_execution_context.expected_chart_count
                    if report_execution_context
                    else None
                ),
                diagnostics.rendered_holders,
                diagnostics.empty_holders,
                diagnostics.error_holders,
                CHART_HOLDER_SEMANTIC_POLICY,
                context_suffix,
            )
        logger.info("Combining screenshot tiles...%s", context_suffix)
        combined_screenshot = combine_screenshot_tiles(
            screenshot_tiles,
            allow_partial_fallback=not strict_capture,
            log_context=log_context,
        )

        if strict_capture and contentful_tile_indexes:
            contentful_indexes = set(contentful_tile_indexes)
            rejected_combined_tiles: list[int] = []
            y_offset = 0
            with Image.open(io.BytesIO(combined_screenshot)) as combined_image:
                for tile_index, tile in enumerate(screenshot_tiles):
                    with Image.open(io.BytesIO(tile)) as source_tile:
                        tile_width, tile_height = source_tile.size
                    if tile_index in contentful_indexes:
                        combined_region = combined_image.crop(
                            (0, y_offset, tile_width, y_offset + tile_height)
                        )
                        output = io.BytesIO()
                        combined_region.save(output, format="PNG")
                        blankness = get_screenshot_blankness_metrics(output.getvalue())
                        logger.info(
                            "report_capture_validation capture=combined_region "
                            "tile=%s/%s is_blank=%s dominant_pixel_ratio=%.5f "
                            "near_white_pixel_ratio=%.5f mean_luminance=%.2f "
                            "luminance_stddev=%.2f entropy=%.3f "
                            "structural_edge_ratio=%.5f%s",
                            tile_index + 1,
                            num_tiles,
                            blankness.is_blank,
                            blankness.dominant_pixel_ratio,
                            blankness.near_white_pixel_ratio,
                            blankness.mean_luminance,
                            blankness.luminance_stddev,
                            blankness.entropy,
                            blankness.structural_edge_ratio,
                            context_suffix,
                        )
                        if blankness.is_blank:
                            rejected_combined_tiles.append(tile_index + 1)
                    y_offset += tile_height

            if rejected_combined_tiles:
                logger.warning(
                    "report_capture_blank_combined_rejected contentful_tiles=%s "
                    "rejected_tiles=%s%s",
                    len(contentful_tile_indexes),
                    rejected_combined_tiles,
                    context_suffix,
                )
                if report_execution_context:
                    report_execution_context.reject_capture("blank_combined")
                raise ScreenshotBlankCaptureError(
                    "Combined report screenshot lost content from validated tiles"
                )

        if report_execution_context and report_execution_context.validate_for_delivery:
            # Region checks preserve sparse content and terminal empty/error states;
            # still decode the combined bytes before approving them for delivery.
            validate_report_screenshot(
                combined_screenshot,
                report_execution_context,
                content_validated=True,
            )
        return combined_screenshot

    except (ReportExecutionBudgetExceededError, TiledScreenshotBudgetExceededError):
        # Budget/deadline exhaustion must fail cleanly, not be swallowed into
        # the generic `return None` degradation below -- the raise carries the
        # diagnostics to the caller, which fails the capture loudly (#42273)
        # instead of receiving an anonymous empty result.
        elapsed, remaining = _deadline_values()
        logger.warning(
            "report_capture_terminal url=%s elapsed_seconds=%.2f "
            "remaining_seconds=%s%s terminal_reason=budget_exhausted; "
            "aborting before unchecked capture or delivery",
            url,
            elapsed,
            f"{remaining:.2f}" if remaining is not None else None,
            context_suffix,
        )
        raise
    except (
        ScreenshotBlankCaptureError,
        ScreenshotCaptureReadinessChangedError,
        ScreenshotCaptureTimeoutError,
    ):
        # Preserve the explicit blank-capture or timeout reason for report execution
        # history instead of degrading it to an anonymous None screenshot.
        logger.exception("Tiled screenshot capture rejected%s", context_suffix)
        if strict_capture:
            raise
        return None
    except SoftTimeLimitExceeded:
        raise
    except Exception as e:
        if readiness_timeout:
            # Let the per-tile readiness timeout propagate so the caller
            # fails the report instead of silently falling back to a
            # degraded screenshot -- already logged as a WARNING above.
            raise
        # Any other exception is a genuine system-level fault (or a setup
        # failure unrelated to chart readiness, e.g. the dashboard element
        # itself never appearing), not a customer chart taking too long to
        # load, so it stays at ERROR/exception level.
        logger.exception("Tiled screenshot failed: %s%s", e, context_suffix)
        if is_browser_crash(e):
            raise BrowserCrashedError(
                f"Browser crashed during tiled screenshot (possibly out of memory): {e}"
            ) from e
        return None

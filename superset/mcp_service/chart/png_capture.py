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
"""Operational guard rails for the MCP PNG chart preview.

A PNG preview drives a headless Chromium, which is expensive and can hang. This
module holds everything that keeps one slow or abusive caller from taking the
MCP host down: the kill switch, admission control (a per-process concurrency cap
and a per-user rate limit), the hard capture timeout that kills the browser, and
the translation of browser setup failures into actionable errors.

All limits are read from the Flask config on every call, except the pool size,
which is fixed when the first capture runs.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import psutil
from flask import current_app, has_app_context

from superset.mcp_service.chart.schemas import ChartError
from superset.utils.webdriver import _PlaywrightBrowserManager

logger = logging.getLogger(__name__)

DEFAULT_ENABLED = False
DEFAULT_TIMEOUT_SECONDS = 60
DEFAULT_MAX_CONCURRENT = 2
DEFAULT_RATE_LIMIT_PER_USER = 10
DEFAULT_RATE_LIMIT_WINDOW_SECONDS = 60

# After the browser is killed the worker thread normally returns within
# milliseconds. This only bounds how long the caller waits to confirm it.
KILL_GRACE_SECONDS = 10

# Markers that identify a browser installation problem in Playwright errors.
_MISSING_BROWSER_MARKERS = (
    "executable doesn't exist",
    "playwright install",
    "browsertype.launch",
    "failed to launch the headless browser",
)


def _config(key: str, default: Any) -> Any:
    if not has_app_context():
        return default
    value = current_app.config.get(key)
    return default if value is None else value


def png_preview_enabled() -> bool:
    """Kill switch. Off unless the operator sets ``MCP_PNG_PREVIEW_ENABLED``."""
    return bool(_config("MCP_PNG_PREVIEW_ENABLED", DEFAULT_ENABLED))


def capture_timeout_seconds() -> float:
    return float(_config("MCP_PNG_PREVIEW_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS))


def max_concurrent_captures() -> int:
    return max(
        1, int(_config("MCP_PNG_PREVIEW_MAX_CONCURRENT", DEFAULT_MAX_CONCURRENT))
    )


def disabled_error() -> ChartError:
    return ChartError(
        error=(
            "PNG chart previews are disabled on this server. Use the ascii, table "
            "or vega_lite preview format, or ask an administrator to set "
            "MCP_PNG_PREVIEW_ENABLED = True."
        ),
        error_type="Disabled",
    )


def prerequisite_error() -> ChartError | None:
    """Return an actionable error when the host cannot capture, else None.

    This checks configuration only; an absent Chromium binary is only visible
    when the browser launches and is reported by ``capture_failure_error``.
    """
    from superset.utils.webdriver import PLAYWRIGHT_AVAILABLE

    if not PLAYWRIGHT_AVAILABLE:
        return ChartError(
            error=(
                "PNG chart previews need Playwright, which is not installed on the "
                "MCP host. An administrator must run: pip install playwright && "
                "playwright install chromium"
            ),
            error_type="BrowserUnavailable",
        )
    base_url = _config("WEBDRIVER_BASEURL", "")
    parsed = urlparse(base_url) if isinstance(base_url, str) else None
    if parsed is None or parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ChartError(
            error=(
                "PNG chart previews need WEBDRIVER_BASEURL set to the URL the MCP "
                "host's browser can reach Superset at (for example "
                "http://superset:8088/). An administrator must set it in "
                "superset_config.py."
            ),
            error_type="ConfigurationError",
        )
    return None


def capture_failure_error(ex: BaseException) -> ChartError:
    """Map a capture exception to a client error without leaking page details."""
    chain: list[str] = []
    cause: BaseException | None = ex
    while cause is not None and len(chain) < 5:
        chain.append(str(cause).lower())
        cause = cause.__cause__ or cause.__context__
    text = " ".join(chain)
    if "playwright is required" in text:
        return prerequisite_error() or ChartError(
            error="Chart rendering failed", error_type="RenderError"
        )
    if any(marker in text for marker in _MISSING_BROWSER_MARKERS):
        return ChartError(
            error=(
                "PNG chart previews could not start Chromium on the MCP host. An "
                "administrator must run: playwright install chromium (and install "
                "its system dependencies with: playwright install-deps chromium)."
            ),
            error_type="BrowserUnavailable",
        )
    return ChartError(error="Chart rendering failed", error_type="RenderError")


@dataclass(frozen=True)
class AdmissionDenied:
    """Why a capture was refused, as a client-facing error."""

    error: ChartError


class _Admission:
    """Per-process concurrency cap plus a sliding-window per-user rate limit.

    Both limits are enforced in memory, per MCP process: with several MCP
    replicas the effective limits are multiplied by the replica count.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = 0
        self._hits: dict[int, deque[float]] = {}

    def acquire(self, user_id: int) -> AdmissionDenied | None:
        now = time.monotonic()
        limit = int(
            _config("MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER", DEFAULT_RATE_LIMIT_PER_USER)
        )
        window = float(
            _config(
                "MCP_PNG_PREVIEW_RATE_LIMIT_WINDOW_SECONDS",
                DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
            )
        )
        with self._lock:
            self._forget_idle_users(now, window)
            hits = self._hits.get(user_id)
            if limit > 0 and hits is not None:
                while hits and now - hits[0] >= window:
                    hits.popleft()
                if len(hits) >= limit:
                    retry_in = max(1, int(window - (now - hits[0]) + 0.999))
                    return AdmissionDenied(
                        ChartError(
                            error=(
                                f"PNG preview rate limit reached: at most {limit} "
                                f"per {int(window)} seconds per user. Retry in "
                                f"about {retry_in} seconds."
                            ),
                            error_type="RateLimited",
                        )
                    )
            if self._active >= max_concurrent_captures():
                return AdmissionDenied(
                    ChartError(
                        error=(
                            "The server is already rendering the maximum number of "
                            "PNG previews. Retry in a few seconds, or use the "
                            "ascii, table or vega_lite preview format."
                        ),
                        error_type="ServerBusy",
                    )
                )
            # Only an admitted capture counts toward the user's quota.
            if limit > 0:
                self._hits.setdefault(user_id, deque()).append(now)
            self._active += 1
        return None

    def release(self) -> None:
        with self._lock:
            self._active = max(0, self._active - 1)

    def _forget_idle_users(self, now: float, window: float) -> None:
        for uid in [
            uid
            for uid, hits in self._hits.items()
            if not hits or now - hits[-1] >= window
        ]:
            del self._hits[uid]

    def reset(self) -> None:
        with self._lock:
            self._active = 0
            self._hits.clear()


admission = _Admission()

_executor_lock = threading.Lock()
_executor: ThreadPoolExecutor | None = None


def get_executor() -> ThreadPoolExecutor:
    """Dedicated capture pool, kept apart from the transport-auth pool."""
    global _executor  # noqa: PLW0603
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(
                max_workers=max_concurrent_captures(), thread_name_prefix="mcp-png"
            )
        return _executor


def reset_state_for_tests() -> None:
    """Drop the pool and counters so a test can apply its own limits."""
    global _executor  # noqa: PLW0603
    with _executor_lock:
        if _executor is not None:
            _executor.shutdown(wait=False)
        _executor = None
    admission.reset()


class CaptureHandle:
    """Identifies the processes one capture started so they can be killed.

    ``kill`` is safe from any thread, may run before the browser exists (the
    browser is then killed as soon as it registers), and is idempotent.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._roots: list[psutil.Process] = []
        self._killed = False

    @property
    def killed(self) -> bool:
        return self._killed

    def register(self, roots: list[psutil.Process]) -> None:
        with self._lock:
            self._roots.extend(roots)
            killed = self._killed
        if killed:
            self._terminate(roots)

    def kill(self) -> None:
        with self._lock:
            self._killed = True
            roots = list(self._roots)
        self._terminate(roots)

    @staticmethod
    def _terminate(roots: list[psutil.Process]) -> None:
        victims: list[psutil.Process] = []
        for root in roots:
            try:
                victims.extend(root.children(recursive=True))
            except psutil.Error:
                pass
            victims.append(root)
        for victim in victims:
            try:
                victim.kill()
            except psutil.Error:
                pass


# Process discovery diffs this process's children around the browser launch, so
# launches are serialized: the new child is then unambiguously this capture's.
_launch_lock = threading.Lock()


class TrackedBrowserManager(_PlaywrightBrowserManager):
    """Per-capture browser manager whose browser a ``CaptureHandle`` can kill.

    The only addition to the shared manager's behavior is recording the
    Playwright driver process (the root of the browser's process tree) that the
    launch starts.
    """

    def __init__(self, handle: CaptureHandle) -> None:
        super().__init__()
        self._handle = handle

    def _start_playwright(self) -> Any:
        """Register the driver before Chromium launch can block on it."""
        me = psutil.Process()
        before = {child.pid for child in me.children()}
        try:
            return super()._start_playwright()
        finally:
            self._handle.register(
                [child for child in me.children() if child.pid not in before]
            )

    def _launch(self, browser_args: list[str]) -> Any:
        return super().get_browser(browser_args)

    def get_browser(self, browser_args: list[str]) -> Any:
        me = psutil.Process()
        with _launch_lock:
            before = {child.pid for child in me.children()}
            try:
                return self._launch(browser_args)
            finally:
                # Register even when the launch failed part-way: a driver that
                # started must still be reaped.
                self._handle.register(
                    [child for child in me.children() if child.pid not in before]
                )

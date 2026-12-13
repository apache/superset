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
and per-user concurrency and rate limits), the hard capture timeout that kills
the browser, and actionable errors for browser setup failures.

All limits are read from the Flask config on every call. Admission also respects
the pool capacity, pinned by the first admission or pool initialization.
"""

from __future__ import annotations

import functools
import logging
import math
import os
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, TYPE_CHECKING
from urllib.parse import urlparse

from flask import current_app, has_app_context

from superset.mcp_service.chart.schemas import ChartError
from superset.utils.screenshot_utils import (
    ScreenshotCaptureTimeoutError,
    ScreenshotTaskBudgetExceededError,
)
from superset.utils.urls import sanitize_url_for_logging
from superset.utils.webdriver import _PlaywrightBrowserManager, PlaywrightTimeout

if TYPE_CHECKING:
    import psutil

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

_UNREACHABLE_HOST_MARKERS = (
    "net::err_connection_refused",
    "net::err_name_not_resolved",
    "net::err_address_unreachable",
    "net::err_connection_timed_out",
    "net::err_internet_disconnected",
    "net::err_proxy_connection_failed",
)


def _config(key: str, default: Any) -> Any:
    if not has_app_context():
        return default
    value = current_app.config.get(key)
    return default if value is None else value


def png_preview_enabled() -> bool:
    """Kill switch. Off unless the operator sets ``MCP_PNG_PREVIEW_ENABLED``."""
    return _config("MCP_PNG_PREVIEW_ENABLED", DEFAULT_ENABLED) is True


def _number_config(
    key: str, default: float, *, integer: bool = False, allow_zero: bool = False
) -> float:
    """Validate operator limits without exposing their values in errors."""
    minimum = "nonnegative" if allow_zero else "positive"
    kind = "integer" if integer else "number"
    message = f"{key} must be a {minimum}, finite {kind}."
    value = _config(key, default)
    if integer and (isinstance(value, bool) or not isinstance(value, int)):
        raise ValueError(message)
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as ex:
        raise ValueError(message) from ex
    if (
        isinstance(value, bool)
        or not math.isfinite(number)
        or number < 0
        or (not allow_zero and number == 0)
        or (integer and not number.is_integer())
    ):
        raise ValueError(message)
    return number


def capture_timeout_seconds() -> float:
    """Read a valid capture budget before reserving any capture resources."""
    return _number_config("MCP_PNG_PREVIEW_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS)


def capture_budget(timeout: float, remaining: float | None) -> float:
    """Fit a capture's timeout inside the enclosing tool call's deadline.

    Part of what remains (at most a second) is kept back to kill the browser and
    reply, so the caller gets the capture's own Timeout error. Teardown runs
    independently if it outlasts that budget. Zero or less means no time is left.
    """
    if remaining is None:
        return timeout
    return min(timeout, remaining - min(1.0, max(remaining, 0.0) * 0.2))


def max_concurrent_captures() -> int:
    """Read a positive, integral process-wide capture limit."""
    return int(
        _number_config(
            "MCP_PNG_PREVIEW_MAX_CONCURRENT", DEFAULT_MAX_CONCURRENT, integer=True
        )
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
    try:
        import psutil  # noqa: F401
    except ImportError:
        return ChartError(
            error="PNG chart previews need psutil. An administrator must install "
            "apache-superset[fastmcp] on the MCP host.",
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
    timed_out = False
    cause: BaseException | None = ex
    while cause is not None and len(chain) < 5:
        chain.append(str(cause).lower())
        timed_out |= isinstance(
            cause,
            (
                PlaywrightTimeout,
                ScreenshotTaskBudgetExceededError,
                ScreenshotCaptureTimeoutError,
            ),
        )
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
    if "page.goto:" in text:
        # Log only the sanitized configured destination; clients see the setting
        # name, never URLs, credentials, query parameters, or page content.
        base_url = sanitize_url_for_logging(_config("WEBDRIVER_BASEURL", ""))
        unreachable = any(marker in text for marker in _UNREACHABLE_HOST_MARKERS)
        action = "reach" if unreachable else "navigate to"
        logger.warning(
            "PNG navigation could not %s WEBDRIVER_BASEURL (%s)", action, base_url
        )
        return ChartError(
            error=(
                f"PNG chart previews could not {action} "
                "WEBDRIVER_BASEURL. Check that the MCP host's browser "
                "can reach Superset at the configured address and that its TLS "
                "configuration is valid."
            ),
            error_type="ConfigurationError" if unreachable else "NavigationError",
        )
    if timed_out:
        return ChartError(
            error=(
                "PNG chart preview timed out waiting for page or chart readiness. "
                "Check WEBDRIVER_BASEURL and the chart, or try a smaller chart."
            ),
            error_type="Timeout",
        )
    return ChartError(error="Chart rendering failed", error_type="RenderError")


@dataclass(frozen=True)
class AdmissionDenied:
    """Why a capture was refused, as a client-facing error."""

    error: ChartError


class _Admission:
    """Per-process and single-capture per-user caps plus a per-user rate limit.

    Both limits are enforced in memory, per MCP process: with several MCP
    replicas the effective limits are multiplied by the replica count.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = 0
        self._active_users: set[int] = set()
        self._hits: dict[int, deque[float]] = {}

    def acquire(self, user_id: int) -> AdmissionDenied | None:
        now = time.monotonic()
        try:
            concurrent = max_concurrent_captures()
            limit = int(
                _number_config(
                    "MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER",
                    DEFAULT_RATE_LIMIT_PER_USER,
                    integer=True,
                    allow_zero=True,
                )
            )
            window = _number_config(
                "MCP_PNG_PREVIEW_RATE_LIMIT_WINDOW_SECONDS",
                DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
            )
        except ValueError:
            return AdmissionDenied(
                ChartError(
                    error=(
                        "Invalid PNG preview admission configuration. Check "
                        "MCP_PNG_PREVIEW_MAX_CONCURRENT, "
                        "MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER and "
                        "MCP_PNG_PREVIEW_RATE_LIMIT_WINDOW_SECONDS."
                    ),
                    error_type="ConfigurationError",
                )
            )
        with self._lock:
            # Pin capacity before admitting work: config changes between
            # admission and submission must not create a smaller worker pool.
            concurrent = min(concurrent, _capture_pool_capacity(concurrent))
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
            if self._active >= concurrent or user_id in self._active_users:
                return AdmissionDenied(
                    ChartError(
                        error=(
                            "The server or this user is already rendering the maximum "
                            "number of PNG previews. Retry shortly, or use the ascii, "
                            "table or vega_lite preview format."
                        ),
                        error_type="ServerBusy",
                    )
                )
            # Only an admitted capture counts toward the user's quota.
            if limit > 0:
                self._hits.setdefault(user_id, deque()).append(now)
            self._active += 1
            self._active_users.add(user_id)
        return None

    def release(self, user_id: int) -> None:
        """Return this user's slot only after its worker has exited."""
        with self._lock:
            if user_id in self._active_users:
                self._active_users.remove(user_id)
                self._active -= 1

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
            self._active_users.clear()
            self._hits.clear()


admission = _Admission()

_executor_lock = threading.Lock()
_executor: ThreadPoolExecutor | None = None
_executor_capacity: int | None = None


def _capture_pool_capacity(configured: int) -> int:
    """Pin a shared capacity for admission and the pool, without starting workers."""
    global _executor_capacity  # noqa: PLW0603
    with _executor_lock:
        if _executor_capacity is None:
            _executor_capacity = configured
        return _executor_capacity


def get_executor() -> ThreadPoolExecutor:
    """Dedicated capture pool, kept apart from the transport-auth pool."""
    global _executor  # noqa: PLW0603
    capacity = _capture_pool_capacity(max_concurrent_captures())
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(
                max_workers=capacity, thread_name_prefix="mcp-png"
            )
        return _executor


def reset_state_for_tests() -> None:
    """Drop the pool and counters so a test can apply its own limits."""
    global _executor, _executor_capacity  # noqa: PLW0603
    with _executor_lock:
        if _executor is not None:
            _executor.shutdown(wait=False)
        _executor = None
        _executor_capacity = None
    admission.reset()


class CaptureHandle:
    """Owns the processes one capture started so they can be killed.

    ``kill`` is safe from any thread, may run before the browser exists (the
    driver is then killed as soon as it is spawned), and is idempotent.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._roots: list[psutil.Process] = []
        self._killed = False

    @property
    def killed(self) -> bool:
        return self._killed

    @property
    def owns_processes(self) -> bool:
        with self._lock:
            return bool(self._roots)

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

    def request_kill(self) -> None:
        """Mark abandoned immediately, but tear down processes off the event loop.

        One daemon thread per abandoned capture avoids queueing teardown behind
        captures or making an asyncio.run shutdown wait for a default executor.
        Late process registrations still see the killed flag and stop themselves.
        """
        with self._lock:
            if self._killed:
                return
            self._killed = True
        threading.Thread(
            target=self._kill_in_background, name="mcp-png-kill", daemon=True
        ).start()

    def _kill_in_background(self) -> None:
        """Retrieve teardown errors without logging process details or tracebacks."""
        try:
            self.kill()
        except Exception as ex:  # noqa: BLE001
            logger.error("PNG browser teardown failed (%s)", type(ex).__name__)

    def reap_after(self, cleanup: Callable[[], None]) -> None:
        """Remember owned descendants before normal close detaches their tree."""
        with self._lock:
            roots = list(self._roots)
        descendants = self._descendants(roots)
        try:
            cleanup()
        finally:
            self._reap_descendants(descendants, roots)

    @staticmethod
    def _descendants(roots: list[psutil.Process]) -> list[psutil.Process]:
        """Only enumerate children of driver processes owned by this capture."""
        import psutil

        descendants: list[psutil.Process] = []
        for root in roots:
            try:
                descendants.extend(root.children(recursive=True))
            except psutil.Error:
                pass
        return descendants

    @classmethod
    def _terminate(cls, roots: list[psutil.Process]) -> None:
        import psutil

        descendants = cls._descendants(roots)
        for victim in [*descendants, *roots]:
            try:
                victim.kill()
            except psutil.Error:
                pass
        cls._reap_descendants(descendants, roots)

    @staticmethod
    def _reap_descendants(
        descendants: list[psutil.Process], roots: list[psutil.Process]
    ) -> None:
        """Wait only on tracked descendants adopted by this process."""
        if descendants:
            # The roots are this process's children and are reaped by whoever
            # spawned them (Playwright, or Popen). Their descendants are not.
            threading.Thread(
                target=_reap_orphans,
                args=(descendants, {root.pid for root in roots}),
                name="mcp-png-reaper",
                daemon=True,
            ).start()


def _reap_orphans(
    victims: list[psutil.Process],
    roots: set[int],
    timeout: float = KILL_GRACE_SECONDS,
) -> None:
    """Collect exited descendants that the kernel re-parented to this process.

    A closed or killed browser's descendants are re-parented to the nearest child
    subreaper, normally the container's PID 1. When this process is that
    reaper (for example the MCP server running as PID 1 without an init),
    nothing else would ever wait on them and they would stay zombies. A
    descendant re-parented to any other process is left to that process.
    """
    import psutil

    me = os.getpid()
    tree = roots | {victim.pid for victim in victims}
    pending = {victim.pid: victim for victim in victims}
    deadline = time.monotonic() + timeout
    while pending and time.monotonic() < deadline:
        for pid, victim in list(pending.items()):
            try:
                # is_running() is False once the pid belongs to another
                # process, so a reused pid is never waited on.
                parent = victim.ppid() if victim.is_running() else None
            except psutil.Error:
                parent = None
            if parent == me:
                try:
                    if os.waitpid(pid, os.WNOHANG)[0] == pid:
                        del pending[pid]
                except ChildProcessError:
                    del pending[pid]
            elif parent is None or parent not in tree:
                # Gone, or another reaper's responsibility.
                del pending[pid]
            # Otherwise its parent in the tree is still dying: retry.
        if pending:
            time.sleep(0.02)


# Which capture is starting a Playwright driver on this thread. Playwright's
# sync API spawns the driver on the calling thread (inside its own greenlet), so
# a thread-local reaches the spawn without touching other threads.
_spawn_owner = threading.local()
_spawn_hook_lock = threading.Lock()


def _driver_transport() -> Any:
    """Playwright's driver transport, whose ``connect`` spawns the driver."""
    try:
        from playwright._impl.transport import PipeTransport
    except ImportError:  # Playwright releases before the module was renamed
        from playwright._impl._transport import PipeTransport

    return PipeTransport


def _own_driver_spawns(transport: Any) -> None:
    """Hand each driver process to the capture whose thread spawned it.

    The driver is the root of the browser's process tree. Recording its exact
    pid when it is spawned, before the protocol handshake, means a driver that
    hangs in the handshake is still killable, and no other thread's subprocess
    is ever mistaken for it. Playwright use outside a capture is unaffected.
    """
    with _spawn_hook_lock:
        original = transport.connect
        if getattr(original, "_mcp_png_owned", False):
            return

        @functools.wraps(original)
        async def connect(self: Any) -> None:
            await original(self)
            handle: CaptureHandle | None = getattr(_spawn_owner, "handle", None)
            # Without a pid the capture stays unowned and is then refused.
            pid = getattr(getattr(self, "_proc", None), "pid", None)
            if handle is not None and isinstance(pid, int):
                import psutil

                try:
                    handle.register([psutil.Process(pid)])
                except psutil.NoSuchProcess:
                    pass

        connect._mcp_png_owned = True  # type: ignore[attr-defined]
        transport.connect = connect


class TrackedBrowserManager(_PlaywrightBrowserManager):
    """Per-capture browser manager whose browser a ``CaptureHandle`` can kill.

    The only addition to the shared manager's behavior is owning the Playwright
    driver process (the root of the browser's process tree) from the moment it
    is spawned.
    """

    def __init__(self, handle: CaptureHandle) -> None:
        super().__init__()
        self._handle = handle

    def _cleanup(self) -> None:
        """Close normally, then reap owned orphans just as on forced teardown."""
        self._handle.reap_after(super()._cleanup)

    def _start_playwright(self) -> Any:
        _own_driver_spawns(_driver_transport())
        _spawn_owner.handle = self._handle
        try:
            playwright = super()._start_playwright()
        finally:
            _spawn_owner.handle = None
        if not self._handle.owns_processes:
            # Without the driver's pid the hard timeout could not stop this
            # capture, so refuse to run it rather than risk a stuck browser.
            try:
                playwright.stop()
            except Exception:  # noqa: BLE001
                logger.debug("Stopping an unowned Playwright driver failed")
            raise RuntimeError(
                "Could not identify the Playwright driver process; this "
                "Playwright version is not supported by the MCP PNG preview."
            )
        return playwright

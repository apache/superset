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

Covers the kill switch, hard capture timeout, concurrency cap, per-user rate
limit and missing-browser errors. Process teardown tests use real child
processes: a capture hung inside Playwright is simulated by a worker that blocks
until the browser process it registered is dead.
"""

import asyncio
import importlib
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from io import BytesIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import create_autospec, MagicMock, Mock, patch

import psutil
import pytest
from fastmcp.exceptions import ToolError
from flask import g
from PIL import Image

from superset.mcp_service.chart import png_capture
from superset.mcp_service.chart.schemas import ChartError, GetChartPreviewRequest
from superset.security.manager import SupersetSecurityManager

module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_preview")

PNG = BytesIO()
Image.new("RGB", (80, 60), "white").save(PNG, format="PNG")


def request() -> GetChartPreviewRequest:
    return GetChartPreviewRequest(identifier=104, format="png")


yield_manager: list[Any] = []


@contextmanager
def capture_environment(
    screenshot: Callable[..., bytes | None],
    browser_manager: Any = None,
) -> Iterator[None]:
    """Everything a capture needs except the browser itself."""
    with (
        # Autospec enforces the real method signatures, so a lookup the real
        # security manager does not support (it has no find_user(id=...)) fails
        # here instead of only in a live deployment.
        patch.object(
            module,
            "security_manager",
            new=create_autospec(SupersetSecurityManager, instance=True),
        ) as manager,
        patch.object(
            module, "find_chart_by_identifier", return_value=SimpleNamespace(id=104)
        ),
        patch.object(module.guest_scope, "is_guest_read", return_value=False),
        patch("superset.is_feature_enabled", return_value=False),
        patch(
            "superset.utils.urls.get_url_path",
            return_value="http://localhost/superset/slice/104/?standalone=true",
        ),
        patch(
            "superset.mcp_service.chart.png_capture.TrackedBrowserManager",
            browser_manager or MagicMock(),
        ),
        patch("superset.utils.webdriver.WebDriverPlaywright") as driver,
    ):
        manager.get_user_by_id.return_value = SimpleNamespace(id=11, is_active=True)
        yield_manager.append(manager)

        def get_screenshot(url: str, element: str, *, user: Any) -> bytes | None:
            return screenshot(driver.call_args.kwargs["browser_manager"])

        driver.return_value.get_screenshot.side_effect = get_screenshot
        yield


# A "driver" that never answers: it runs until it is killed.
DRIVER_SLEEPS = "import time; time.sleep(120)"
# A driver that starts its own child (as the driver starts Chromium) and reports
# the child's pid on stdout.
DRIVER_WITH_CHILD = (
    "import subprocess, sys, time; "
    "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); "
    "print(c.pid, flush=True); time.sleep(120)"
)
# The production driver transport, before this module's fixture replaces it.
REAL_DRIVER_TRANSPORT = getattr(png_capture, "_driver_transport", None)


class FakeDriverTransport:
    """Plays Playwright's PipeTransport: ``connect`` spawns the driver process."""

    script = DRIVER_SLEEPS
    spawned: list[subprocess.Popen[bytes]] = []

    async def connect(self) -> None:
        self._proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", self.script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        FakeDriverTransport.spawned.append(self._proc)


class FakeSyncPlaywright:
    """Plays ``sync_playwright()``: start() spawns the driver, then handshakes.

    ``handshake`` plays the protocol handshake with the spawned driver and
    ``launch`` plays ``chromium.launch``; both default to returning at once.
    """

    def __init__(
        self,
        handshake: Callable[[subprocess.Popen[bytes]], None] | None = None,
        launch: Callable[..., Any] | None = None,
    ) -> None:
        self._handshake = handshake
        self._launch = launch

    def start(self) -> Any:
        transport = FakeDriverTransport()
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(transport.connect())
        finally:
            loop.close()
        if self._handshake is not None:
            self._handshake(transport._proc)
        playwright = MagicMock()
        playwright.driver = transport._proc
        if self._launch is not None:
            playwright.chromium.launch.side_effect = self._launch
        return playwright


def use_playwright(**fake: Any) -> Any:
    return patch(
        "superset.utils.webdriver.sync_playwright", lambda: FakeSyncPlaywright(**fake)
    )


def driver_hangs_in_handshake(driver: subprocess.Popen[bytes]) -> None:
    """Block like Playwright's handshake does until the driver answers or dies."""
    assert driver.stdout is not None
    if not driver.stdout.readline():
        raise RuntimeError("Connection closed while reading from the driver")


class ChromiumStandIn(png_capture.TrackedBrowserManager):
    """Per-capture manager whose "browser" is the fake driver process.

    The real launch path runs unchanged against ``FakeSyncPlaywright``.
    ``block`` then plays a capture that is hung inside Playwright: it returns
    only when that process is gone, as Playwright's calls do when the browser
    dies.
    """

    instances: list["ChromiumStandIn"] = []

    def __init__(self, handle: png_capture.CaptureHandle) -> None:
        super().__init__(handle)
        self.process: subprocess.Popen[bytes] | None = None
        self.cleaned_up = False
        ChromiumStandIn.instances.append(self)

    def get_browser(self, browser_args: list[str]) -> Any:
        browser = super().get_browser(browser_args)
        self.process = self._playwright.driver
        return browser

    def _cleanup(self) -> None:
        # The real cleanup also drops the capture thread's greenlet, which must
        # not be left for the main thread to collect.
        self.cleaned_up = True
        super()._cleanup()

    def block(self) -> None:
        assert self.process is not None
        self.process.wait()
        raise RuntimeError("Target page, context or browser has been closed")


@pytest.fixture(autouse=True)
def _fake_playwright() -> Iterator[None]:
    ChromiumStandIn.instances.clear()
    FakeDriverTransport.spawned.clear()
    with (
        use_playwright(),
        patch.object(
            png_capture,
            "_driver_transport",
            return_value=FakeDriverTransport,
            create=True,
        ),
    ):
        yield
    for process in FakeDriverTransport.spawned:
        if process.poll() is None:
            process.kill()
        process.wait()


def hang_in_browser(manager: Any) -> bytes | None:
    manager.get_browser([])
    manager.block()
    return None


async def wait_until(predicate: Callable[[], bool], timeout: float = 30) -> None:
    """Poll until ``predicate`` holds; the timeout only bounds a real hang.

    The condition is checked before every deadline test, and it is reached in
    milliseconds when the code works, so a generous timeout costs nothing on a
    passing run while a loaded runner cannot turn a slow poll into a failure.
    """
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not met in time"
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_png_preview_is_off_by_default(app_context: None) -> None:
    """No flag set: no browser, no executor, a clear error."""
    png_capture.reset_state_for_tests()
    g.user = SimpleNamespace(id=11)
    with (
        patch(
            "superset.mcp_service.chart.png_capture.TrackedBrowserManager"
        ) as browser,
        patch.object(module, "_run_png_render") as run,
    ):
        result = await module._generate_png_preview(104, request())
    assert isinstance(result, ChartError)
    assert result.error_type == "Disabled"
    assert "MCP_PNG_PREVIEW_ENABLED" in result.error
    browser.assert_not_called()
    run.assert_not_called()
    assert png_capture._executor is None


@pytest.mark.asyncio
async def test_kill_switch_is_checked_before_everything_else(
    png_preview_enabled: Any,
) -> None:
    """Even an unauthenticated or guest request sees Disabled, not a leak."""
    with patch.dict(png_preview_enabled.config, {"MCP_PNG_PREVIEW_ENABLED": False}):
        g.user = None
        with patch.object(module.guest_scope, "is_guest_read", return_value=True):
            result = await module._generate_png_preview(0, request())
    assert result.error_type == "Disabled"


@pytest.mark.asyncio
async def test_disabled_error_lists_alternative_formats(app_context: None) -> None:
    """A disabled PNG renderer suggests other preview formats."""
    g.user = SimpleNamespace(id=11)
    result = await module._generate_png_preview(104, request())
    assert result.error_type == "Disabled"
    assert "ascii" in result.error


@pytest.mark.asyncio
async def test_timeout_kills_hung_browser_and_frees_the_worker(
    png_preview_enabled: Any,
) -> None:
    g.user = SimpleNamespace(id=11)
    with (
        patch.dict(
            png_preview_enabled.config,
            {
                "MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 0.5,
                "MCP_PNG_PREVIEW_MAX_CONCURRENT": 1,
            },
        ),
        capture_environment(hang_in_browser, browser_manager=ChromiumStandIn),
    ):
        started = time.monotonic()
        result = await module._generate_png_preview(104, request())
        elapsed = time.monotonic() - started

        stand_in = ChromiumStandIn.instances[0]
        assert isinstance(result, ChartError)
        assert result.error_type == "Timeout"
        assert elapsed < 5
        assert stand_in.process is not None
        assert stand_in.process.poll() is not None, "browser process was left running"
        assert stand_in.cleaned_up
        # The single slot is free again: the worker exited because the browser
        # was killed, not because the capture's own timeouts ran out.
        await wait_until(lambda: png_capture.admission._active == 0)
        again = await module._generate_png_preview(
            104,
            GetChartPreviewRequest(identifier=104, format="png", width=100),
        )
        assert again.error_type == "Timeout"


@pytest.mark.asyncio
async def test_timeout_kills_the_whole_browser_tree(png_preview_enabled: Any) -> None:
    """Chromium's own children die with it, not just the driver process."""
    g.user = SimpleNamespace(id=11)
    grandchildren: list[int] = []

    def handshake(driver: subprocess.Popen[bytes]) -> None:
        assert driver.stdout is not None
        grandchildren.append(int(driver.stdout.readline()))

    with (
        patch.dict(
            png_preview_enabled.config, {"MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 0.5}
        ),
        patch.object(FakeDriverTransport, "script", DRIVER_WITH_CHILD),
        use_playwright(handshake=handshake),
        capture_environment(hang_in_browser, browser_manager=ChromiumStandIn),
    ):
        result = await module._generate_png_preview(104, request())
    assert result.error_type == "Timeout"
    await wait_until(lambda: not psutil.pid_exists(grandchildren[0]))


@pytest.mark.asyncio
async def test_cancellation_kills_the_browser_and_releases_the_slot(
    png_preview_enabled: Any,
) -> None:
    g.user = SimpleNamespace(id=11)
    with capture_environment(hang_in_browser, browser_manager=ChromiumStandIn):
        task = asyncio.create_task(module._generate_png_preview(104, request()))
        await wait_until(
            lambda: (
                bool(ChromiumStandIn.instances)
                and ChromiumStandIn.instances[0].process is not None
            )
        )
        process = ChromiumStandIn.instances[0].process
        assert process is not None
        assert process.poll() is None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Exit must precede the capture timeout; startup keeps its longer allowance.
        await wait_until(lambda: process.poll() is not None, timeout=5)
        await wait_until(lambda: png_capture.admission._active == 0, timeout=5)


def test_kill_before_launch_registers_still_kills_the_browser() -> None:
    """A timeout that fires while Chromium is still starting must not leak it."""
    handle = png_capture.CaptureHandle()
    manager = ChromiumStandIn(handle)
    handle.kill()
    manager.get_browser([])
    process = ChromiumStandIn.instances[0].process
    assert process is not None
    process.wait(timeout=5)
    assert process.returncode is not None


def test_launch_registers_only_this_captures_processes() -> None:
    first, second = png_capture.CaptureHandle(), png_capture.CaptureHandle()
    a = ChromiumStandIn(first)
    b = ChromiumStandIn(second)
    a.get_browser([])
    b.get_browser([])
    first.kill()
    a_process, b_process = (s.process for s in ChromiumStandIn.instances)
    assert a_process is not None
    assert b_process is not None
    a_process.wait(timeout=5)
    assert b_process.poll() is None, "killing one capture must not touch another"


@pytest.mark.asyncio
async def test_concurrency_cap_rejects_instead_of_queueing(
    png_preview_enabled: Any,
) -> None:
    g.user = SimpleNamespace(id=11)
    release = threading.Event()
    entered = threading.Event()

    def slow(manager: Any) -> bytes | None:
        entered.set()
        assert release.wait(timeout=10)
        return PNG.getvalue()

    with (
        patch.dict(png_preview_enabled.config, {"MCP_PNG_PREVIEW_MAX_CONCURRENT": 1}),
        capture_environment(slow),
    ):
        first = asyncio.create_task(module._generate_png_preview(104, request()))
        assert await asyncio.to_thread(entered.wait, 5)
        started = time.monotonic()
        refused = await module._generate_png_preview(104, request())
        assert time.monotonic() - started < 1, "must fail fast, not wait for a slot"
        assert refused.error_type == "ServerBusy"
        release.set()
        assert (await first).width == 80
        await wait_until(lambda: png_capture.admission._active == 0)
        assert (await module._generate_png_preview(104, request())).width == 80


@pytest.mark.asyncio
async def test_per_user_rate_limit_is_per_user_with_retry_hint(
    png_preview_enabled: Any,
) -> None:
    clock = [1000.0]
    with (
        patch.dict(
            png_preview_enabled.config,
            {
                "MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER": 2,
                "MCP_PNG_PREVIEW_RATE_LIMIT_WINDOW_SECONDS": 60,
            },
        ),
        patch.object(png_capture.time, "monotonic", side_effect=lambda: clock[0]),
        capture_environment(lambda manager: PNG.getvalue()),
    ):
        g.user = SimpleNamespace(id=11)
        assert (await module._generate_png_preview(104, request())).width == 80
        clock[0] += 10
        assert (await module._generate_png_preview(104, request())).width == 80
        limited = await module._generate_png_preview(104, request())
        assert limited.error_type == "RateLimited"
        assert "2 per 60 seconds" in limited.error
        assert "50 seconds" in limited.error

        g.user = SimpleNamespace(id=29)
        assert (await module._generate_png_preview(104, request())).width == 80

        g.user = SimpleNamespace(id=11)
        clock[0] += 51
        assert (await module._generate_png_preview(104, request())).width == 80


@pytest.mark.asyncio
async def test_refused_requests_do_not_consume_the_users_quota(
    png_preview_enabled: Any,
) -> None:
    g.user = SimpleNamespace(id=11)
    with (
        patch.dict(
            png_preview_enabled.config,
            {
                "MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER": 2,
                "MCP_PNG_PREVIEW_MAX_CONCURRENT": 1,
            },
        ),
        capture_environment(lambda manager: PNG.getvalue()),
    ):
        assert png_capture.admission.acquire(99) is None  # fills the only slot
        for _ in range(5):
            busy = await module._generate_png_preview(104, request())
            assert busy.error_type == "ServerBusy"
        png_capture.admission.release(99)
        assert (await module._generate_png_preview(104, request())).width == 80
        await wait_until(lambda: png_capture.admission._active == 0)
        assert (await module._generate_png_preview(104, request())).width == 80


@pytest.mark.asyncio
async def test_config_increase_does_not_queue_or_charge_rate_limit(
    png_preview_enabled: Any,
) -> None:
    """Admission must not exceed the worker count of an existing capture pool."""
    entered = threading.Event()
    release = threading.Event()

    def slow(manager: Any) -> bytes:
        """Occupy the capture pool until the second request has been checked."""
        entered.set()
        assert release.wait(10)
        return PNG.getvalue()

    with (
        patch.dict(png_preview_enabled.config, {"MCP_PNG_PREVIEW_MAX_CONCURRENT": 1}),
        capture_environment(slow),
    ):
        g.user = SimpleNamespace(id=11)
        first = asyncio.create_task(module._generate_png_preview(104, request()))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            png_preview_enabled.config["MCP_PNG_PREVIEW_MAX_CONCURRENT"] = 2
            g.user = SimpleNamespace(id=29)
            # A queued capture would eventually finish after release; inspect
            # admission before letting the occupied worker finish instead.
            denied = png_capture.admission.acquire(29)
            try:
                assert denied is not None
                assert denied.error.error_type == "ServerBusy"
                assert 29 not in png_capture.admission._hits
                assert png_capture.admission._active == 1
            finally:
                png_capture.admission.release(29)
        finally:
            release.set()
            assert (await first).width == 80
            await wait_until(lambda: png_capture.admission._active == 0)
        assert (await module._generate_png_preview(104, request())).width == 80


@pytest.mark.parametrize("configured", [1, 3])
def test_admission_and_pool_share_capacity_before_submission(
    png_preview_enabled: Any, configured: int
) -> None:
    """A config change between admission and pool creation cannot shrink workers."""
    with patch.dict(png_preview_enabled.config, {"MCP_PNG_PREVIEW_MAX_CONCURRENT": 2}):
        assert png_capture.admission.acquire(11) is None
        png_preview_enabled.config["MCP_PNG_PREVIEW_MAX_CONCURRENT"] = configured
        try:
            assert png_capture.get_executor()._max_workers == 2
            denied = png_capture.admission.acquire(29)
            if configured == 1:
                assert denied is not None
                assert denied.error.error_type == "ServerBusy"
            else:
                assert denied is None
                denied = png_capture.admission.acquire(31)
                assert denied is not None
                assert denied.error.error_type == "ServerBusy"
                assert 31 not in png_capture.admission._hits
        finally:
            for user_id in (11, 29, 31):
                png_capture.admission.release(user_id)


@pytest.mark.asyncio
async def test_rate_limit_zero_disables_the_limit(png_preview_enabled: Any) -> None:
    g.user = SimpleNamespace(id=11)
    with (
        patch.dict(
            png_preview_enabled.config, {"MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER": 0}
        ),
        capture_environment(lambda manager: PNG.getvalue()),
    ):
        for _ in range(15):
            assert (await module._generate_png_preview(104, request())).width == 80


@pytest.mark.asyncio
async def test_missing_playwright_is_actionable_and_starts_nothing(
    png_preview_enabled: Any,
) -> None:
    g.user = SimpleNamespace(id=11)
    with (
        patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", False),
        patch(
            "superset.mcp_service.chart.png_capture.TrackedBrowserManager"
        ) as browser,
    ):
        result = await module._generate_png_preview(104, request())
    assert result.error_type == "BrowserUnavailable"
    assert "playwright install chromium" in result.error
    browser.assert_not_called()
    assert png_capture.admission._active == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("base_url", ["", None, "localhost:8088", "ftp://host/", "/x"])
async def test_missing_webdriver_baseurl_is_actionable(
    png_preview_enabled: Any, base_url: Any
) -> None:
    g.user = SimpleNamespace(id=11)
    with (
        patch.dict(png_preview_enabled.config, {"WEBDRIVER_BASEURL": base_url}),
        patch(
            "superset.mcp_service.chart.png_capture.TrackedBrowserManager"
        ) as browser,
    ):
        result = await module._generate_png_preview(104, request())
    assert result.error_type == "ConfigurationError"
    assert "WEBDRIVER_BASEURL" in result.error
    browser.assert_not_called()
    assert png_capture.admission._active == 0


@pytest.mark.asyncio
async def test_uninstalled_chromium_is_actionable_and_does_not_leak_paths(
    png_preview_enabled: Any,
) -> None:
    g.user = SimpleNamespace(id=11)

    def launch_fails(manager: Any) -> bytes | None:
        # What WebDriverPlaywright raises when chromium.launch() fails.
        cause = Exception(
            "BrowserType.launch: Executable doesn't exist at "
            "/secret/path/ms-playwright/chromium/chrome"
        )
        raise RuntimeError(
            "Failed to launch the headless browser for screenshots: cause"
        ) from cause

    with capture_environment(launch_fails):
        result = await module._generate_png_preview(104, request())
    assert result.error_type == "BrowserUnavailable"
    assert "playwright install chromium" in result.error
    assert "secret" not in result.error
    await wait_until(lambda: png_capture.admission._active == 0)


@pytest.mark.asyncio
async def test_other_render_failures_stay_generic(png_preview_enabled: Any) -> None:
    g.user = SimpleNamespace(id=11)

    def fails(manager: Any) -> bytes | None:
        raise RuntimeError("page said: sensitive")

    with capture_environment(fails):
        result = await module._generate_png_preview(104, request())
    assert result.error_type == "RenderError"
    assert "sensitive" not in result.error


@pytest.mark.asyncio
async def test_png_looks_up_the_caller_with_a_supported_security_manager_api(
    png_preview_enabled: Any,
) -> None:
    """The caller is resolved by id through an API FAB's SecurityManager has."""
    g.user = SimpleNamespace(id=11)
    yield_manager.clear()
    with capture_environment(lambda manager: PNG.getvalue()):
        result = await module._generate_png_preview(104, request())
    assert result.width == 80
    yield_manager[0].get_user_by_id.assert_called_once_with(11)


@pytest.mark.asyncio
async def test_timeout_kills_driver_while_chromium_launch_is_blocked(
    png_preview_enabled: Any,
) -> None:
    """Track the driver before launch returns, not after the capture has hung."""
    g.user = SimpleNamespace(id=11)

    def launch(**kwargs: Any) -> None:
        FakeDriverTransport.spawned[0].wait()
        raise RuntimeError("browser launch interrupted")

    def capture(manager: Any) -> bytes | None:
        manager.get_browser([])
        return None

    with (
        patch.dict(
            png_preview_enabled.config, {"MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 0.5}
        ),
        use_playwright(launch=launch),
        capture_environment(capture, browser_manager=png_capture.TrackedBrowserManager),
    ):
        result = await module._generate_png_preview(104, request())
        assert result.error_type == "Timeout"
        assert FakeDriverTransport.spawned
        assert FakeDriverTransport.spawned[0].poll() is not None
        await wait_until(lambda: png_capture.admission._active == 0)


async def preview_through_auth_hook() -> Any:
    """The production tool wrapper: a shielded worker with its own deadline."""
    from superset.mcp_service.auth import mcp_auth_hook

    async def preview() -> Any:
        return await module._generate_png_preview(104, request())

    with patch(
        "superset.mcp_service.auth.get_user_from_request",
        return_value=Mock(id=11, username="png-user", is_active=True),
    ):
        return await mcp_auth_hook(preview)()


# The worker enforces the tool deadline from WorkerCall.deadline; only capture
# budgeting reads WorkerCall.remaining(). Tests that pit the capture's Timeout
# against the tool deadline give the call this much real time, so a loaded
# runner cannot turn the race the other way.
TOOL_DEADLINE_SECONDS = 10

# A tool deadline far shorter than the PNG timeout, yet long enough that a
# runner stalling the capture thread for a second or so still launches the
# browser before the deadline: with no time left at capture start no browser is
# launched, and a test waiting for one would fail.
SHORT_TOOL_DEADLINE_SECONDS = 3


@contextmanager
def capture_sees_seconds_left(seconds: float) -> Iterator[None]:
    """Make every tool call look at most ``seconds`` from its deadline.

    Capture budgeting reads ``WorkerCall.remaining()``, so the capture and its
    teardown grace are each cut to fit this shorter view, while the worker still
    enforces the call's real deadline from ``WorkerCall.deadline``. The capture's
    own Timeout reply then has seconds of margin instead of a fraction of one.
    The view is a cap, not a countdown from the call's creation, so a stall
    before the capture starts does not use it up.
    """
    from superset.mcp_service.worker import WorkerCall

    real_remaining = WorkerCall.remaining

    def remaining(call: WorkerCall) -> float:
        return min(real_remaining(call), seconds)

    with patch.object(WorkerCall, "remaining", remaining):
        yield


async def first_browser() -> subprocess.Popen[bytes]:
    await wait_until(
        lambda: (
            bool(ChromiumStandIn.instances)
            and ChromiumStandIn.instances[0].process is not None
        )
    )
    process = ChromiumStandIn.instances[0].process
    assert process is not None
    return process


@pytest.mark.asyncio
async def test_client_cancel_through_the_tool_wrapper_kills_the_browser(
    png_preview_enabled: Any,
) -> None:
    """Cancelling the shielded tool call must still reach the capture."""
    with (
        patch.dict(
            png_preview_enabled.config,
            {"MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 30, "SQLLAB_TIMEOUT": 30},
        ),
        capture_environment(hang_in_browser, browser_manager=ChromiumStandIn),
    ):
        task = asyncio.create_task(preview_through_auth_hook())
        process = await first_browser()
        assert process.poll() is None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Exit must precede the capture timeout; startup keeps its longer allowance.
        await wait_until(lambda: process.poll() is not None, timeout=5)
        await wait_until(lambda: png_capture.admission._active == 0, timeout=5)


@pytest.mark.asyncio
async def test_client_cancellation_requests_kill_before_capture_timeout(
    png_preview_enabled: Any,
) -> None:
    """Client cancellation requests a kill without relying on capture expiry."""
    with (
        patch.dict(
            png_preview_enabled.config,
            {"MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 30, "SQLLAB_TIMEOUT": 30},
        ),
        capture_environment(hang_in_browser, browser_manager=ChromiumStandIn),
        patch.object(
            png_capture.CaptureHandle,
            "request_kill",
            autospec=True,
            side_effect=png_capture.CaptureHandle.request_kill,
        ) as request_kill,
    ):
        task = asyncio.create_task(preview_through_auth_hook())
        process = await first_browser()
        request_kill.assert_not_called()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        request_kill.assert_called()
        await wait_until(lambda: process.poll() is not None, timeout=5)
        await wait_until(lambda: png_capture.admission._active == 0, timeout=5)


@pytest.mark.parametrize("launch_stall", [0, 0.6])
@pytest.mark.asyncio
async def test_tool_deadline_shorter_than_capture_timeout_kills_the_browser(
    png_preview_enabled: Any, launch_stall: float
) -> None:
    """The tool call's own deadline bounds the capture, not only the PNG timeout.

    ``launch_stall`` delays the capture's start against the call's clock, as a
    loaded runner does; the deadline must leave room for it rather than race it.
    With a deadline under the stall no time is left, no browser is launched and
    the test would wait for one in vain.
    """
    real_bind = module._bind_to_tool_call

    def stalled_bind(*args: Any, **kwargs: Any) -> Any:
        time.sleep(launch_stall)
        return real_bind(*args, **kwargs)

    with (
        patch.dict(
            png_preview_enabled.config,
            {
                "MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 30,
                "SQLLAB_TIMEOUT": SHORT_TOOL_DEADLINE_SECONDS,
            },
        ),
        capture_environment(hang_in_browser, browser_manager=ChromiumStandIn),
        patch.object(module, "_bind_to_tool_call", stalled_bind),
    ):
        try:
            outcome: Any = await preview_through_auth_hook()
        except (ToolError, TimeoutError) as ex:
            # The tool deadline and the capture's own timeout end together; the
            # worker reports whichever it sees first.
            outcome = ex
        process = await first_browser()
        await wait_until(lambda: process.poll() is not None)
        await wait_until(lambda: png_capture.admission._active == 0)
    assert isinstance(outcome, Exception) or outcome.error_type == "Timeout"


@pytest.mark.asyncio
async def test_capture_timeout_is_cut_to_fit_the_tool_deadline(
    png_preview_enabled: Any,
) -> None:
    """The caller gets the PNG Timeout error, sent before the tool deadline."""
    with (
        patch.dict(
            png_preview_enabled.config,
            {
                "MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 30,
                "SQLLAB_TIMEOUT": TOOL_DEADLINE_SECONDS,
            },
        ),
        capture_sees_seconds_left(0.5),
        capture_environment(hang_in_browser, browser_manager=ChromiumStandIn),
    ):
        started = time.monotonic()
        result = await preview_through_auth_hook()
        elapsed = time.monotonic() - started
        process = await first_browser()
        assert isinstance(result, ChartError)
        assert result.error_type == "Timeout"
        assert elapsed < TOOL_DEADLINE_SECONDS
        await wait_until(lambda: process.poll() is not None)


@pytest.mark.parametrize(
    ("timeout", "remaining", "budget"),
    [
        pytest.param(30, None, 30, id="no tool deadline"),
        pytest.param(30, 10, 9, id="large budget keeps back one second"),
        pytest.param(5, 10, 5, id="capture timeout already fits"),
        pytest.param(30, 0.5, 0.4, id="small budget keeps back a fifth"),
        pytest.param(30, 0, 0, id="deadline reached"),
        pytest.param(30, -1, -1, id="deadline passed"),
    ],
)
def test_capture_budget_keeps_time_to_reply(
    timeout: float, remaining: float | None, budget: float
) -> None:
    """The capture ends early enough to report its own Timeout."""
    assert png_capture.capture_budget(timeout, remaining) == pytest.approx(budget)


@pytest.mark.asyncio
async def test_capture_is_not_started_for_an_abandoned_tool_call(
    png_preview_enabled: Any,
) -> None:
    """A call abandoned before the capture runs must not launch a browser."""
    from superset.mcp_service.worker import _active_call, _get_pool, WorkerCall

    g.user = SimpleNamespace(id=11)
    launched: list[Any] = []

    def capture(manager: Any) -> bytes | None:
        launched.append(manager)
        return PNG.getvalue()

    call = WorkerCall(png_preview_enabled, _get_pool(png_preview_enabled), 30)
    call.abandon()
    token = _active_call.set(call)
    try:
        with capture_environment(capture):
            result = await module._generate_png_preview(104, request())
    finally:
        _active_call.reset(token)
    assert isinstance(result, ChartError)
    assert result.error_type == "Cancelled"
    assert not launched
    assert png_capture.admission._active == 0


@pytest.mark.asyncio
async def test_killing_a_capture_spares_another_threads_subprocess(
    png_preview_enabled: Any,
) -> None:
    """Only the driver this capture spawned is owned, not every new child."""
    g.user = SimpleNamespace(id=11)
    unrelated: list[subprocess.Popen[bytes]] = []

    def launch(**kwargs: Any) -> Any:
        # Another thread starts its own subprocess while this capture launches.
        thread = threading.Thread(
            target=lambda: unrelated.append(
                subprocess.Popen([sys.executable, "-c", DRIVER_SLEEPS])  # noqa: S603
            )
        )
        thread.start()
        thread.join()
        return MagicMock()

    try:
        with (
            patch.dict(
                png_preview_enabled.config, {"MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 0.5}
            ),
            use_playwright(launch=launch),
            capture_environment(hang_in_browser, browser_manager=ChromiumStandIn),
        ):
            result = await module._generate_png_preview(104, request())
        assert result.error_type == "Timeout"
        driver = ChromiumStandIn.instances[0].process
        assert driver is not None
        await wait_until(lambda: driver.poll() is not None)
        assert unrelated[0].poll() is None, "another thread's subprocess was killed"
    finally:
        for process in unrelated:
            process.kill()
            process.wait()


@pytest.mark.asyncio
async def test_timeout_kills_a_driver_hung_in_its_handshake(
    png_preview_enabled: Any,
) -> None:
    """The driver is owned from its spawn, before the handshake can hang."""
    g.user = SimpleNamespace(id=11)
    with (
        patch.object(png_capture, "KILL_GRACE_SECONDS", 0.2),
        patch.dict(
            png_preview_enabled.config, {"MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 0.2}
        ),
        use_playwright(handshake=driver_hangs_in_handshake),
        capture_environment(
            lambda manager: manager.get_browser([]),
            browser_manager=png_capture.TrackedBrowserManager,
        ),
    ):
        result = await module._generate_png_preview(104, request())
        assert result.error_type == "Timeout"
        driver = FakeDriverTransport.spawned[0]
        await wait_until(lambda: driver.poll() is not None)
        await wait_until(lambda: png_capture.admission._active == 0)


@pytest.mark.asyncio
async def test_a_driver_hung_in_its_handshake_does_not_block_other_captures(
    png_preview_enabled: Any,
) -> None:
    g.user = SimpleNamespace(id=11)
    calls: list[int] = []

    def first_hangs(driver: subprocess.Popen[bytes]) -> None:
        calls.append(1)
        if len(calls) == 1:
            driver_hangs_in_handshake(driver)

    def capture(manager: Any) -> bytes | None:
        manager.get_browser([])
        return PNG.getvalue()

    with (
        patch.dict(png_preview_enabled.config, {"MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 10}),
        use_playwright(handshake=first_hangs),
        capture_environment(capture, browser_manager=png_capture.TrackedBrowserManager),
    ):
        hung = asyncio.create_task(module._generate_png_preview(104, request()))
        await wait_until(lambda: len(calls) == 1)
        started = time.monotonic()
        g.user = SimpleNamespace(id=29)
        second = await module._generate_png_preview(104, request())
        assert second.width == 80
        assert time.monotonic() - started < 3
        hung.cancel()
        with pytest.raises(asyncio.CancelledError):
            await hung
        await wait_until(lambda: png_capture.admission._active == 0)


def test_capture_without_an_identified_driver_is_refused() -> None:
    """Never run a capture the hard timeout could not stop."""
    handle = png_capture.CaptureHandle()
    manager = png_capture.TrackedBrowserManager(handle)
    with (
        patch(
            "superset.utils.webdriver.sync_playwright",
            return_value=MagicMock(),
        ),
        pytest.raises(RuntimeError, match="Playwright driver process"),
    ):
        manager.get_browser([])


@pytest.mark.asyncio
async def test_real_playwright_driver_is_owned_from_its_spawn(
    png_preview_enabled: Any, tmp_path: Any
) -> None:
    """Against Playwright's own transport, with a driver that never answers."""
    sync_api = pytest.importorskip("playwright.sync_api")
    g.user = SimpleNamespace(id=11)
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER_SLEEPS)

    def driver_processes() -> list[psutil.Process]:
        found = []
        for process in psutil.Process().children(recursive=True):
            try:
                if str(driver) in process.cmdline():
                    found.append(process)
            except psutil.Error:
                pass
        return found

    try:
        transport_module = importlib.import_module("playwright._impl.transport")
    except ImportError:  # Playwright releases before the module was renamed
        transport_module = importlib.import_module("playwright._impl._transport")
    with (
        patch("superset.utils.webdriver.sync_playwright", sync_api.sync_playwright),
        patch.object(
            png_capture, "_driver_transport", REAL_DRIVER_TRANSPORT, create=True
        ),
        patch.object(
            transport_module,
            "compute_driver_executable",
            return_value=(sys.executable, str(driver)),
        ),
        patch.dict(png_preview_enabled.config, {"MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 1}),
        capture_environment(
            lambda manager: manager.get_browser([]),
            browser_manager=png_capture.TrackedBrowserManager,
        ),
    ):
        task = asyncio.create_task(module._generate_png_preview(104, request()))
        await wait_until(lambda: bool(driver_processes()))
        result = await task
        assert result.error_type == "Timeout"
        await wait_until(
            lambda: all(p.status() == psutil.STATUS_ZOMBIE for p in driver_processes())
        )
        await wait_until(lambda: png_capture.admission._active == 0)


# Runs as its own process: it makes itself a child subreaper, which is what a
# container's PID 1 is, so orphans of the killed tree are re-parented to it.
REAPER_HARNESS = f"""
import ctypes, subprocess, sys, time
import psutil
from superset.mcp_service.chart.png_capture import CaptureHandle

PR_SET_CHILD_SUBREAPER = 36
libc = ctypes.CDLL(None, use_errno=True)
assert libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0
other = subprocess.Popen([sys.executable, "-c", "raise SystemExit(7)"])
parent = subprocess.Popen([sys.executable, "-c", {DRIVER_WITH_CHILD!r}],
                          stdout=subprocess.PIPE)
child = int(parent.stdout.readline())
handle = CaptureHandle()
handle.register([psutil.Process(parent.pid)])
handle.kill()
parent.wait()
time.sleep(1)
try:
    status = psutil.Process(child).status()
except psutil.NoSuchProcess:
    status = "gone"
print(status, other.wait())
"""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="prctl is Linux")
def test_killed_descendants_are_reaped_when_this_process_is_their_reaper() -> None:
    """Without an init, the killed tree must not leave zombies behind."""
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", REAPER_HARNESS],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    # The killed descendant is reaped; an unrelated child's exit status is not
    # taken from its owner.
    assert result.stdout.split() == ["gone", "7"]


def test_transport_without_a_driver_pid_is_refused_not_crashed() -> None:
    """A Playwright whose transport hides the driver is refused with a reason."""

    class OpaqueTransport:
        async def connect(self) -> None:
            pass

    class OpaquePlaywright:
        def start(self) -> Any:
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(OpaqueTransport().connect())
            finally:
                loop.close()
            return MagicMock()

    manager = png_capture.TrackedBrowserManager(png_capture.CaptureHandle())
    with (
        patch.object(png_capture, "_driver_transport", return_value=OpaqueTransport),
        patch("superset.utils.webdriver.sync_playwright", OpaquePlaywright),
        pytest.raises(RuntimeError, match="Playwright driver process"),
    ):
        manager.get_browser([])


@pytest.mark.asyncio
async def test_invalid_timeout_does_not_leak_admission(
    png_preview_enabled: Any,
) -> None:
    """A malformed operator setting must not strand the only capture slot."""
    g.user = SimpleNamespace(id=11)
    with patch.dict(
        png_preview_enabled.config,
        {"MCP_PNG_PREVIEW_TIMEOUT_SECONDS": "abc", "MCP_PNG_PREVIEW_MAX_CONCURRENT": 1},
    ):
        # Tolerate the old conversion error to pin the leaked slot itself.
        try:
            await module._generate_png_preview(104, request())
        except ValueError:
            pass
        active_after_failure = png_capture.admission._active
        png_preview_enabled.config["MCP_PNG_PREVIEW_TIMEOUT_SECONDS"] = 60
        with capture_environment(lambda manager: PNG.getvalue()):
            following = await module._generate_png_preview(104, request())
        assert active_after_failure == 0
        assert not isinstance(following, ChartError), following
        assert following.width == 80


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [0, -1])
@pytest.mark.parametrize("inside_tool_call", [False, True])
async def test_nonpositive_timeout_is_configuration_error(
    png_preview_enabled: Any, timeout: float, inside_tool_call: bool
) -> None:
    """Invalid server budgets are not blamed on the caller's tool lifecycle."""
    g.user = SimpleNamespace(id=11)
    with (
        patch.dict(
            png_preview_enabled.config, {"MCP_PNG_PREVIEW_TIMEOUT_SECONDS": timeout}
        ),
        capture_environment(lambda manager: PNG.getvalue()),
    ):
        result = (
            await preview_through_auth_hook()
            if inside_tool_call
            else await module._generate_png_preview(104, request())
        )
    assert isinstance(result, ChartError)
    assert result.error_type == "ConfigurationError"
    assert "MCP_PNG_PREVIEW_TIMEOUT_SECONDS" in result.error
    assert png_capture.admission._active == 0


def test_normal_cleanup_reaps_only_tracked_descendants() -> None:
    """Snapshot the owned tree before close makes orphaned children invisible."""
    handle = png_capture.CaptureHandle()
    root = Mock(spec=psutil.Process, pid=101)
    child = Mock(spec=psutil.Process, pid=102)
    root.children.return_value = [child]
    handle.register([root])
    manager = png_capture.TrackedBrowserManager(handle)
    reaped = threading.Event()

    def close() -> None:
        root.children.return_value = []

    def reap(victims: list[psutil.Process], roots: set[int]) -> None:
        assert victims == [child]
        assert roots == {101}
        reaped.set()

    with (
        patch.object(
            png_capture._PlaywrightBrowserManager, "_cleanup", side_effect=close
        ),
        patch.object(png_capture, "_reap_orphans", side_effect=reap) as reaper,
    ):
        manager._cleanup()
        assert reaped.wait(2), "normal completion did not reap its tracked children"
        reaper.assert_called_once()
    root.kill.assert_not_called()
    child.kill.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base_url", "reason"),
    [
        ("http://0.0.0.0:8080/", "net::ERR_CONNECTION_REFUSED"),
        ("http://unresolvable.invalid:8088/", "net::ERR_NAME_NOT_RESOLVED"),
    ],
)
async def test_unreachable_webdriver_baseurl_is_configuration_error(
    png_preview_enabled: Any, base_url: str, reason: str
) -> None:
    """Navigation failures identify the setting, not page or exception content."""
    from superset.utils.webdriver import PlaywrightError

    g.user = SimpleNamespace(id=11)

    def navigate(manager: Any) -> bytes | None:
        raise PlaywrightError(f"Page.goto: {reason} at {base_url}?sensitive=value")

    with (
        patch.dict(png_preview_enabled.config, {"WEBDRIVER_BASEURL": base_url}),
        capture_environment(navigate),
    ):
        result = await module._generate_png_preview(104, request())
    assert result.error_type == "ConfigurationError"
    assert "WEBDRIVER_BASEURL" in result.error
    assert "at the configured address" in result.error
    assert base_url not in result.error
    assert "sensitive" not in result.error
    assert png_capture.admission._active == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout_kind", ["playwright", "task_budget", "capture"])
async def test_readiness_timeout_is_named_without_page_details(
    png_preview_enabled: Any,
    timeout_kind: str,
) -> None:
    """A readiness wait has a distinct failure from an invalid screenshot."""
    from superset.utils.screenshot_utils import (
        ScreenshotCaptureTimeoutError,
        ScreenshotTaskBudgetExceededError,
    )
    from superset.utils.webdriver import PlaywrightTimeout

    g.user = SimpleNamespace(id=11)

    def wait_for_readiness(manager: Any) -> bytes | None:
        timeout = {
            "playwright": PlaywrightTimeout,
            "task_budget": ScreenshotTaskBudgetExceededError,
            "capture": ScreenshotCaptureTimeoutError,
        }[timeout_kind]
        raise timeout("Locator.wait_for: sensitive page content")

    with capture_environment(wait_for_readiness):
        result = await module._generate_png_preview(104, request())
    assert result.error_type == "Timeout"
    assert "readiness" in result.error
    assert "sensitive" not in result.error


@pytest.mark.asyncio
async def test_other_navigation_failure_is_named_without_page_details(
    png_preview_enabled: Any,
) -> None:
    """Non-connectivity navigation failures are not blamed on rendering."""
    from superset.utils.webdriver import PlaywrightError

    g.user = SimpleNamespace(id=11)

    def navigate(manager: Any) -> bytes | None:
        raise PlaywrightError("Page.goto: net::ERR_CERT_AUTHORITY_INVALID sensitive")

    with capture_environment(navigate):
        result = await module._generate_png_preview(104, request())
    assert result.error_type == "NavigationError"
    assert "at the configured address" in result.error
    assert "WEBDRIVER_BASEURL" in result.error
    assert "sensitive" not in result.error


def test_navigation_error_redacts_configured_url_secrets(
    png_preview_enabled: Any,
) -> None:
    """Only the public part of the operator's URL belongs in a client error."""
    with patch.dict(
        png_preview_enabled.config,
        {
            "WEBDRIVER_BASEURL": "https://user:private@host:8088/prefix/?token=value#hidden"
        },
    ):
        result = png_capture.capture_failure_error(
            RuntimeError("Page.goto: net::ERR_CONNECTION_REFUSED")
        )
    assert "https://host:8088/prefix/" not in result.error
    assert "host:8088" not in result.error
    for sensitive in ("user", "private", "token", "value", "hidden"):
        assert sensitive not in result.error


@pytest.mark.asyncio
async def test_reachable_wildcard_webdriver_baseurl_is_allowed(
    png_preview_enabled: Any,
) -> None:
    """Do not reject a wildcard host that works in the operator's container."""
    g.user = SimpleNamespace(id=11)
    with (
        patch.dict(
            png_preview_enabled.config, {"WEBDRIVER_BASEURL": "http://0.0.0.0:8080/"}
        ),
        capture_environment(lambda manager: PNG.getvalue()),
    ):
        result = await module._generate_png_preview(104, request())
    assert result.width == 80


@pytest.mark.asyncio
async def test_navigation_error_logs_redact_configured_url_secrets(
    png_preview_enabled: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """Navigation diagnostics must not expose credentials, even in tracebacks."""
    from superset.utils.webdriver import PlaywrightError

    g.user = SimpleNamespace(id=11)
    password = "s3cr3tpw"  # noqa: S105
    base_url = f"http://vuser:{password}@127.0.0.1:18999/"

    def navigate(manager: Any) -> bytes | None:
        """Simulate Playwright including the navigation URL in its call log."""
        raise PlaywrightError(
            f"Page.goto: net::ERR_CONNECTION_REFUSED\n"
            f'Call log:\n  - navigating to "{base_url}superset/slice/104/"'
        )

    with (
        patch.dict(png_preview_enabled.config, {"WEBDRIVER_BASEURL": base_url}),
        capture_environment(navigate),
    ):
        result = await module._generate_png_preview(104, request())

    assert result.error_type == "ConfigurationError"
    assert caplog.records
    for record in caplog.records:
        # Formatting populates exc_text from exc_info, just as a log handler does.
        logged = caplog.handler.format(record)
        assert password not in logged
        assert "vuser:" not in logged
        assert password not in (record.exc_text or "")
        assert "vuser:" not in (record.exc_text or "")
    assert f"({PlaywrightError.__name__})" in caplog.text
    assert "http://127.0.0.1:18999/" in caplog.text


@pytest.mark.parametrize("navigation_timeout", [False, True])
def test_screenshot_navigation_logs_redact_configured_url_secrets(
    png_preview_enabled: Any,
    caplog: pytest.LogCaptureFixture,
    navigation_timeout: bool,
) -> None:
    """The screenshot utility must sanitize timeout and subsequent debug logs."""
    import logging

    from superset.utils import webdriver

    password = "s3cr3tpw"  # noqa: S105
    url = f"http://vuser:{password}@127.0.0.1:18999/?token=hidden#fragment"
    manager = MagicMock()
    page = (
        manager.get_browser.return_value.new_context.return_value.new_page.return_value
    )
    if navigation_timeout:
        page.goto.side_effect = webdriver.PlaywrightTimeout(
            f'Page.goto: Timeout exceeded navigating to "{url}"'
        )
    page.locator.side_effect = RuntimeError("stop after navigation diagnostics")
    driver = webdriver.WebDriverPlaywright("", (80, 60), browser_manager=manager)
    caplog.set_level(logging.DEBUG, logger=webdriver.__name__)
    with (
        patch.object(webdriver, "PLAYWRIGHT_AVAILABLE", True),
        pytest.raises(RuntimeError, match="stop after navigation diagnostics"),
    ):
        driver.get_screenshot(url, "chart-container")

    assert page.goto.call_args.args[0] == url
    assert "http://127.0.0.1:18999/" in caplog.text
    for record in caplog.records:
        logged = caplog.handler.format(record)
        for sensitive in (password, "vuser:", "token=hidden", "#fragment"):
            assert sensitive not in logged
            assert sensitive not in (record.exc_text or "")


@pytest.mark.asyncio
async def test_capture_deadline_includes_submission_stalls(
    png_preview_enabled: Any,
) -> None:
    """Submitting work must not restart the budget computed at tool binding."""
    executor = png_capture.get_executor()

    def delayed_executor() -> Any:
        time.sleep(0.8)  # Longer than the tool budget's 0.6 second reserve.
        return executor

    with (
        patch.dict(
            png_preview_enabled.config,
            {"MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 30, "SQLLAB_TIMEOUT": 3},
        ),
        patch.object(png_capture, "get_executor", side_effect=delayed_executor),
        capture_environment(hang_in_browser, browser_manager=ChromiumStandIn),
    ):
        try:
            result = await preview_through_auth_hook()
            assert isinstance(result, ChartError)
            assert result.error_type == "Timeout"
        finally:
            await wait_until(lambda: png_capture.admission._active == 0)


@pytest.mark.asyncio
async def test_per_user_concurrency_leaves_capacity_for_another_user(
    png_preview_enabled: Any,
) -> None:
    """One user cannot reserve both slots; completion returns its user slot."""
    release = threading.Event()
    entered = threading.Event()

    def slow(manager: Any) -> bytes | None:
        entered.set()
        assert release.wait(10)
        return PNG.getvalue()

    g.user = SimpleNamespace(id=11)
    with capture_environment(slow):
        first = asyncio.create_task(module._generate_png_preview(104, request()))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            refused = await module._generate_png_preview(104, request())
            assert isinstance(refused, ChartError)
            assert refused.error_type == "ServerBusy"
            assert len(png_capture.admission._hits[11]) == 1
            g.user = SimpleNamespace(id=29)
            release.set()
            assert (await module._generate_png_preview(104, request())).width == 80
            assert (await first).width == 80
            await wait_until(lambda: png_capture.admission._active == 0)
            g.user = SimpleNamespace(id=11)
            assert (await module._generate_png_preview(104, request())).width == 80
        finally:
            release.set()
            await first


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", ["false", "0", "no", "true", 1, [], {}])
async def test_kill_switch_requires_boolean_true(
    png_preview_enabled: Any,
    enabled: Any,
) -> None:
    """Ambiguous operator values fail closed rather than starting a browser."""
    with (
        patch.dict(png_preview_enabled.config, {"MCP_PNG_PREVIEW_ENABLED": enabled}),
        patch.object(png_capture, "get_executor") as executor,
    ):
        result = await module._generate_png_preview(104, request())
    assert isinstance(result, ChartError)
    assert result.error_type == "Disabled"
    executor.assert_not_called()


@pytest.mark.asyncio
async def test_disabled_preview_import_does_not_require_psutil(
    png_preview_enabled: Any,
) -> None:
    """An optional process inspector cannot break text-only preview hosts."""
    import builtins

    original_import = builtins.__import__

    def without_psutil(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "psutil":
            raise ImportError("optional process inspector absent")
        return original_import(name, *args, **kwargs)

    with (
        patch.object(builtins, "__import__", side_effect=without_psutil),
        patch.dict(png_preview_enabled.config, {"MCP_PNG_PREVIEW_ENABLED": False}),
    ):
        importlib.reload(png_capture)
        assert (
            await module._generate_png_preview(104, request())
        ).error_type == "Disabled"
        strategy = MagicMock()
        with patch.dict(module.PreviewFormatGenerator.STRATEGIES, {"table": strategy}):
            preview = module.PreviewFormatGenerator(
                MagicMock(), GetChartPreviewRequest(identifier=104, format="table")
            ).generate()
        assert preview is strategy.return_value.generate.return_value


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "setting",
    [
        "MCP_PNG_PREVIEW_MAX_CONCURRENT",
        "MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER",
        "MCP_PNG_PREVIEW_RATE_LIMIT_WINDOW_SECONDS",
    ],
)
@pytest.mark.parametrize("value", ["abc", float("nan"), float("inf"), [], -1])
async def test_invalid_admission_setting_is_configuration_error(
    png_preview_enabled: Any,
    setting: str,
    value: Any,
) -> None:
    """Invalid limits are actionable and never consume a slot or rate quota."""
    g.user = SimpleNamespace(id=11)
    with (
        patch.dict(png_preview_enabled.config, {setting: value}),
        patch.object(png_capture, "get_executor") as executor,
    ):
        result = await module._generate_png_preview(104, request())
    assert isinstance(result, ChartError)
    assert result.error_type == "ConfigurationError"
    assert setting in result.error
    assert png_capture.admission._active == 0
    assert not png_capture.admission._hits
    executor.assert_not_called()


@pytest.mark.asyncio
async def test_admission_configuration_error_does_not_expose_exception_text(
    png_preview_enabled: Any,
) -> None:
    """Admission errors expose fixed guidance, not the caught exception's text."""
    g.user = SimpleNamespace(id=11)
    with (
        patch.object(
            png_capture,
            "max_concurrent_captures",
            side_effect=ValueError("private configuration detail"),
        ),
        patch.object(png_capture, "get_executor") as executor,
    ):
        result = await module._generate_png_preview(104, request())
    assert isinstance(result, ChartError)
    assert result.error_type == "ConfigurationError"
    assert "private configuration detail" not in result.error
    assert "MCP_PNG_PREVIEW_MAX_CONCURRENT" in result.error
    assert png_capture.admission._active == 0
    assert not png_capture.admission._hits
    executor.assert_not_called()


@pytest.mark.asyncio
async def test_unexpected_render_failure_logs_stack_without_exception_values(
    png_preview_enabled: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Keep the failing frame for debugging without logging messages or locals."""
    import logging

    g.user = SimpleNamespace(id=11)

    def unexpected_render_bug(manager: Any) -> bytes | None:
        raise AttributeError("private-render-value")

    caplog.set_level(logging.DEBUG, logger=module.__name__)
    with capture_environment(unexpected_render_bug):
        result = await module._generate_png_preview(104, request())
    assert result.error_type == "RenderError"
    assert "unexpected_render_bug" in caplog.text
    assert "test_get_chart_preview_png_guards.py" in caplog.text
    assert "private-render-value" not in caplog.text
    assert "private-render-value" not in result.error


@pytest.mark.asyncio
async def test_enabled_preview_without_psutil_is_actionable(
    png_preview_enabled: Any,
) -> None:
    """Missing optional process control fails before reserving resources."""
    g.user = SimpleNamespace(id=11)
    with (
        patch.dict(sys.modules, {"psutil": None}),
        patch.object(png_capture, "get_executor") as executor,
    ):
        result = await module._generate_png_preview(104, request())
    assert result.error_type == "BrowserUnavailable"
    assert "psutil" in result.error
    assert png_capture.admission._active == 0
    executor.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("MCP_PNG_PREVIEW_MAX_CONCURRENT", 0),
        ("MCP_PNG_PREVIEW_MAX_CONCURRENT", 1.5),
        ("MCP_PNG_PREVIEW_MAX_CONCURRENT", "2"),
        ("MCP_PNG_PREVIEW_MAX_CONCURRENT", 2.0),
        ("MCP_PNG_PREVIEW_MAX_CONCURRENT", True),
        ("MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER", 1.5),
        ("MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER", "2"),
        ("MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER", "0"),
        ("MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER", 2.0),
        ("MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER", False),
        ("MCP_PNG_PREVIEW_RATE_LIMIT_WINDOW_SECONDS", 0),
        ("MCP_PNG_PREVIEW_TIMEOUT_SECONDS", True),
    ],
)
async def test_numeric_limit_boundaries_fail_closed(
    png_preview_enabled: Any,
    setting: str,
    value: Any,
) -> None:
    """Counts require integers, and time budgets cannot be zero or boolean."""
    g.user = SimpleNamespace(id=11)
    with patch.dict(png_preview_enabled.config, {setting: value}):
        result = await module._generate_png_preview(104, request())
    assert result.error_type == "ConfigurationError"
    assert setting in result.error
    assert png_capture.admission._active == 0


@pytest.mark.asyncio
async def test_user_slot_is_retained_until_cancelled_worker_exits(
    png_preview_enabled: Any,
) -> None:
    """Cancellation cannot bypass the user cap while a worker is still running."""
    entered = threading.Event()
    release = threading.Event()

    def slow(manager: Any) -> bytes | None:
        entered.set()
        assert release.wait(10)
        return PNG.getvalue()

    g.user = SimpleNamespace(id=11)
    with capture_environment(slow):
        first = asyncio.create_task(module._generate_png_preview(104, request()))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            refused = await module._generate_png_preview(104, request())
            assert refused.error_type == "ServerBusy"
        finally:
            release.set()
            await wait_until(lambda: png_capture.admission._active == 0)
        assert (await module._generate_png_preview(104, request())).width == 80


@pytest.mark.asyncio
async def test_stuck_user_lookup_returns_png_timeout_before_tool_deadline(
    png_preview_enabled: Any,
) -> None:
    """Killing a browser cannot unblock metadata I/O that precedes its launch."""
    release = threading.Event()

    def lookup(user_id: int) -> SimpleNamespace:
        """Hold metadata I/O independently of browser teardown."""
        assert release.wait(timeout=10)
        return SimpleNamespace(id=user_id, is_active=True)

    # The capture and then its teardown grace are each cut to fit the 0.5 seconds
    # the capture sees (0.4 seconds apiece), so the Timeout reply comes about
    # 9 seconds before the real tool deadline.
    with (
        patch.dict(
            png_preview_enabled.config,
            {
                "MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 30,
                "SQLLAB_TIMEOUT": TOOL_DEADLINE_SECONDS,
            },
        ),
        capture_sees_seconds_left(0.5),
        capture_environment(lambda manager: PNG.getvalue()),
        patch.object(yield_manager[-1], "get_user_by_id", side_effect=lookup),
    ):
        try:
            result = await preview_through_auth_hook()
            assert isinstance(result, ChartError)
            assert result.error_type == "Timeout"
            assert png_capture.admission._active == 1
        finally:
            release.set()
            await wait_until(lambda: png_capture.admission._active == 0)


@pytest.mark.parametrize("stop", ["timeout", "cancel", "abandon"])
@pytest.mark.asyncio
async def test_slow_capture_teardown_does_not_block_event_loop(
    png_preview_enabled: Any, stop: str
) -> None:
    """A blocked process-tree teardown must leave the caller's loop responsive."""
    from superset.mcp_service.worker import _active_call, _get_pool, WorkerCall

    render_started = threading.Event()
    release_render = threading.Event()
    release_kill = threading.Event()
    kill_threads: list[int] = []
    handle = png_capture.CaptureHandle()
    call = WorkerCall(png_preview_enabled, _get_pool(png_preview_enabled), 30)
    token = _active_call.set(call)
    loop_thread = threading.get_ident()
    tick = asyncio.Event()
    finished = threading.Event()

    def render() -> ChartError:
        """Keep the capture slot occupied until the test releases it."""
        render_started.set()
        assert release_render.wait(timeout=10)
        return ChartError(error="Stopped", error_type="Cancelled")

    def slow_kill() -> None:
        """Simulate process enumeration that cannot finish promptly."""
        kill_threads.append(threading.get_ident())
        release_kill.wait(timeout=1)

    try:
        with (
            patch.object(handle, "kill", side_effect=slow_kill),
            patch.object(png_capture, "KILL_GRACE_SECONDS", 0.03),
        ):
            task = asyncio.create_task(
                module._run_png_render(
                    render,
                    handle=handle,
                    timeout=0.03 if stop == "timeout" else 30,
                    on_done=finished.set,
                )
            )
            await wait_until(render_started.is_set)
            if stop == "cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            elif stop == "abandon":
                call.abandon()
            else:
                result = await task
                assert result.error_type == "Timeout"
            await wait_until(lambda: bool(kill_threads))
            assert all(thread != loop_thread for thread in kill_threads)
            asyncio.get_running_loop().call_soon(tick.set)
            await asyncio.wait_for(tick.wait(), timeout=0.2)
            assert not release_kill.is_set()
    finally:
        _active_call.reset(token)
        release_kill.set()
        release_render.set()
        await wait_until(finished.is_set)
        if not task.done():
            await task


@pytest.mark.parametrize("stop", ["timeout", "cancel"])
@pytest.mark.parametrize("with_handle", [False, True])
@pytest.mark.asyncio
async def test_late_png_worker_exception_is_retrieved(
    png_preview_enabled: Any, stop: str, with_handle: bool
) -> None:
    """An abandoned render must not bypass redaction through asyncio diagnostics."""
    import gc

    started = threading.Event()
    release = threading.Event()
    wrapped: list[asyncio.Future[Any]] = []
    diagnostics: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    original_wrap = asyncio.wrap_future

    def render() -> ChartError:
        """Fail with private browser details only after the caller has left."""
        started.set()
        assert release.wait(timeout=10)
        raise RuntimeError("Navigation failed at https://example.invalid/private-query")

    def track_wrap(*args: Any, **kwargs: Any) -> asyncio.Future[Any]:
        """Retain wrappers until their source futures have completed."""
        future = original_wrap(*args, **kwargs)
        wrapped.append(future)
        return future

    loop.set_exception_handler(lambda event_loop, context: diagnostics.append(context))
    try:
        with (
            patch.object(asyncio, "wrap_future", side_effect=track_wrap) as wrap_mock,
            patch.object(png_capture, "KILL_GRACE_SECONDS", 0.03),
        ):
            task = asyncio.create_task(
                module._run_png_render(
                    render,
                    handle=png_capture.CaptureHandle() if with_handle else None,
                    timeout=0.03 if stop == "timeout" else 30,
                )
            )
            await wait_until(started.is_set)
            if stop == "cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                result = await task
                assert result.error_type == "Timeout"
            release.set()
            await wait_until(lambda: all(future.done() for future in wrapped))
            # Let done callbacks retrieve errors before collecting the futures.
            await asyncio.sleep(0)
            wrapped.clear()
            wrap_mock.reset_mock()
            gc.collect()
            await asyncio.sleep(0)
            assert not diagnostics
    finally:
        release.set()
        loop.set_exception_handler(previous_handler)

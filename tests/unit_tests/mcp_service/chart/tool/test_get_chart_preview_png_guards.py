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
from unittest.mock import create_autospec, MagicMock, patch

import psutil
import pytest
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


class ChromiumStandIn(png_capture.TrackedBrowserManager):
    """Per-capture manager whose launch starts a real child process.

    ``_launch`` plays Playwright's role: it starts a "browser" process and
    returns. ``block`` then plays a capture that is hung inside Playwright: it
    returns only when that process is gone, as Playwright's calls do when the
    browser dies.
    """

    instances: list["ChromiumStandIn"] = []

    def __init__(self, handle: png_capture.CaptureHandle) -> None:
        super().__init__(handle)
        self.process: subprocess.Popen[bytes] | None = None
        self.cleaned_up = False
        ChromiumStandIn.instances.append(self)

    def _launch(self, browser_args: list[str]) -> Any:
        self.process = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", "import time; time.sleep(120)"]
        )
        return MagicMock()

    def _cleanup(self) -> None:
        self.cleaned_up = True

    def block(self) -> None:
        assert self.process is not None
        self.process.wait()
        raise RuntimeError("Target page, context or browser has been closed")


@pytest.fixture(autouse=True)
def _reap_stand_ins() -> Iterator[None]:
    ChromiumStandIn.instances.clear()
    yield
    for stand_in in ChromiumStandIn.instances:
        if stand_in.process is not None and stand_in.process.poll() is None:
            stand_in.process.kill()
            stand_in.process.wait()


def hang_in_browser(manager: Any) -> bytes | None:
    manager.get_browser([])
    manager.block()
    return None


async def wait_until(predicate: Callable[[], bool], timeout: float = 5) -> None:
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

    class WithChild(ChromiumStandIn):
        def _launch(self, browser_args: list[str]) -> Any:
            self.process = subprocess.Popen(  # noqa: S603
                [
                    sys.executable,
                    "-c",
                    "import subprocess, sys, time; "
                    "c = subprocess.Popen([sys.executable, '-c', "
                    "'import time; time.sleep(120)']); "
                    "print(c.pid, flush=True); time.sleep(120)",
                ],
                stdout=subprocess.PIPE,
            )
            assert self.process.stdout is not None
            grandchildren.append(int(self.process.stdout.readline()))
            return MagicMock()

    with (
        patch.dict(
            png_preview_enabled.config, {"MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 0.5}
        ),
        capture_environment(hang_in_browser, browser_manager=WithChild),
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
            lambda: bool(ChromiumStandIn.instances)
            and ChromiumStandIn.instances[0].process is not None
        )
        process = ChromiumStandIn.instances[0].process
        assert process is not None
        assert process.poll() is None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await wait_until(lambda: process.poll() is not None)
        await wait_until(lambda: png_capture.admission._active == 0)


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
        png_capture.admission.release()
        assert (await module._generate_png_preview(104, request())).width == 80
        await wait_until(lambda: png_capture.admission._active == 0)
        assert (await module._generate_png_preview(104, request())).width == 80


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
    processes: list[subprocess.Popen[bytes]] = []
    playwright = MagicMock()

    def start() -> Any:
        process = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", "import time; time.sleep(120)"]
        )
        processes.append(process)
        return playwright

    def launch(**kwargs: Any) -> None:
        processes[0].wait()
        raise RuntimeError("browser launch interrupted")

    def capture(manager: Any) -> bytes | None:
        manager.get_browser([])
        return None

    playwright.chromium.launch.side_effect = launch
    try:
        with (
            patch.dict(
                png_preview_enabled.config, {"MCP_PNG_PREVIEW_TIMEOUT_SECONDS": 0.5}
            ),
            patch("superset.utils.webdriver.sync_playwright") as sync,
            capture_environment(
                capture, browser_manager=png_capture.TrackedBrowserManager
            ),
        ):
            sync.return_value.start.side_effect = start
            result = await module._generate_png_preview(104, request())
            assert result.error_type == "Timeout"
            assert processes
            assert processes[0].poll() is not None
            await wait_until(lambda: png_capture.admission._active == 0)
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)

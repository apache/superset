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

import threading
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from superset.canvas_print import renderer
from superset.commands.canvas_print.exceptions import (
    CanvasPdfBusyError,
    CanvasPdfRenderError,
    CanvasPdfTimeoutError,
    CanvasPdfUnavailableError,
)
from tests.unit_tests.canvas_print.fixtures import valid_payload

URL = "http://superset:8088/dashboard/v2/print/abc/"
PDF = b"%PDF-1.7 fake"


class PlaywrightError(Exception):
    pass


class PlaywrightTimeoutError(PlaywrightError):
    pass


@pytest.fixture
def area() -> dict[str, Any]:
    return valid_payload()["layout"]["area"]


@pytest.fixture
def pw(mocker: MockerFixture) -> dict[str, MagicMock]:
    """Mock the Playwright chain: sync_playwright → browser → context → page."""
    renderer._render_slots = None  # pylint: disable=protected-access
    # Without the playwright package both names alias Exception; use distinct
    # classes mirroring Playwright's hierarchy so tests don't depend on it.
    mocker.patch.object(renderer, "PlaywrightError", PlaywrightError)
    mocker.patch.object(renderer, "PlaywrightTimeout", PlaywrightTimeoutError)
    mocker.patch.object(renderer.webdriver, "PLAYWRIGHT_AVAILABLE", True)
    page = MagicMock()
    page.wait_for_function.return_value.json_value.return_value = "ready"
    page.pdf.return_value = PDF
    context = MagicMock()
    context.new_page.return_value = page
    # The page authenticate_browser_context leaves open on /login/.
    context.pages = [MagicMock()]
    browser = MagicMock()
    browser.new_context.return_value = context
    playwright = MagicMock()
    playwright.chromium.launch.return_value = browser
    sync_playwright = mocker.patch.object(renderer.webdriver, "sync_playwright")
    sync_playwright.return_value.__enter__.return_value = playwright
    auth = mocker.patch.object(renderer, "machine_auth_provider_factory")
    return {
        "page": page,
        "context": context,
        "browser": browser,
        "playwright": playwright,
        "auth": auth.instance,
    }


def _slots_free() -> bool:
    slots = renderer._get_render_slots()  # pylint: disable=protected-access
    acquired = slots.acquire(blocking=False)
    if acquired:
        slots.release()
    return acquired


def test_ready_page_is_printed(pw: dict[str, MagicMock], area: dict[str, Any]) -> None:
    user = MagicMock()

    assert renderer.render_canvas_pdf(URL, user, area, 30) == PDF

    page = pw["page"]
    page.emulate_media.assert_called_once_with(media="print")
    page.goto.assert_called_once()
    assert page.goto.call_args.args == (URL,)
    assert page.goto.call_args.kwargs["wait_until"] == "domcontentloaded"
    page.pdf.assert_called_once_with(
        width=f"{area['pageWidthPx']}px",
        height=f"{area['pageHeightPx']}px",
        margin={
            side: f"{area['marginsPx'][side]}px"
            for side in ("top", "right", "bottom", "left")
        },
        print_background=True,
        prefer_css_page_size=True,
    )
    pw["auth"].authenticate_browser_context.assert_called_once_with(pw["context"], user)
    pw["browser"].new_context.assert_called_once_with(
        viewport={
            "width": int(area["pageWidthPx"]),
            "height": int(area["pageHeightPx"]),
        },
        device_scale_factor=1,
        service_workers="block",
    )
    pw["context"].pages[0].close.assert_called_once()
    pw["context"].close.assert_called_once()
    pw["browser"].close.assert_called_once()
    assert _slots_free()


def test_failed_print_status_raises_render_error(
    pw: dict[str, MagicMock], area: dict[str, Any]
) -> None:
    page = pw["page"]
    page.wait_for_function.return_value.json_value.return_value = "failed"
    page.locator.return_value.all_inner_texts.return_value = ["Missing node"]
    page.locator.return_value.evaluate_all.return_value = [
        {"node_id": "chart-1", "reason": "render_failed"}
    ]

    with pytest.raises(CanvasPdfRenderError) as failure:
        renderer.render_canvas_pdf(URL, MagicMock(), area, 30)
    assert failure.value.blocks == [{"node_id": "chart-1", "reason": "render_failed"}]

    page.pdf.assert_not_called()
    pw["context"].close.assert_called_once()
    pw["browser"].close.assert_called_once()
    assert _slots_free()


def test_readiness_timeout_raises_timeout_error(
    pw: dict[str, MagicMock], area: dict[str, Any]
) -> None:
    pw["page"].wait_for_function.side_effect = PlaywrightTimeoutError("timed out")
    pw["page"].locator.return_value.evaluate_all.return_value = [
        {"node_id": "slow-chart", "reason": "not_ready"}
    ]

    with pytest.raises(CanvasPdfTimeoutError) as failure:
        renderer.render_canvas_pdf(URL, MagicMock(), area, 30)
    assert failure.value.blocks == [{"node_id": "slow-chart", "reason": "not_ready"}]

    pw["context"].close.assert_called_once()
    pw["browser"].close.assert_called_once()
    assert _slots_free()


def test_playwright_error_raises_render_error(
    pw: dict[str, MagicMock], area: dict[str, Any]
) -> None:
    pw["page"].goto.side_effect = PlaywrightError("net::ERR_CONNECTION_REFUSED")

    with pytest.raises(CanvasPdfRenderError):
        renderer.render_canvas_pdf(URL, MagicMock(), area, 30)

    pw["context"].close.assert_called_once()
    pw["browser"].close.assert_called_once()


def test_expired_deadline_raises_before_printing(
    pw: dict[str, MagicMock], area: dict[str, Any]
) -> None:
    with pytest.raises(CanvasPdfTimeoutError):
        renderer.render_canvas_pdf(URL, MagicMock(), area, 0)

    pw["page"].pdf.assert_not_called()
    assert _slots_free()


def test_non_pdf_output_raises_render_error(
    pw: dict[str, MagicMock], area: dict[str, Any]
) -> None:
    pw["page"].pdf.return_value = b"<html>error</html>"

    with pytest.raises(CanvasPdfRenderError):
        renderer.render_canvas_pdf(URL, MagicMock(), area, 30)


def test_close_errors_do_not_mask_result(
    pw: dict[str, MagicMock], area: dict[str, Any]
) -> None:
    pw["context"].close.side_effect = PlaywrightError("already closed")

    assert renderer.render_canvas_pdf(URL, MagicMock(), area, 30) == PDF
    pw["browser"].close.assert_called_once()


def test_playwright_unavailable(
    pw: dict[str, MagicMock], area: dict[str, Any], mocker: MockerFixture
) -> None:
    mocker.patch.object(renderer.webdriver, "PLAYWRIGHT_AVAILABLE", False)

    with pytest.raises(CanvasPdfUnavailableError):
        renderer.render_canvas_pdf(URL, MagicMock(), area, 30)

    pw["playwright"].chromium.launch.assert_not_called()


def test_busy_when_all_slots_taken(
    pw: dict[str, MagicMock], area: dict[str, Any], mocker: MockerFixture
) -> None:
    mocker.patch.object(renderer, "_render_slots", threading.BoundedSemaphore(1))
    renderer._get_render_slots().acquire()  # pylint: disable=protected-access

    with pytest.raises(CanvasPdfBusyError):
        renderer.render_canvas_pdf(URL, MagicMock(), area, 30)

    pw["playwright"].chromium.launch.assert_not_called()

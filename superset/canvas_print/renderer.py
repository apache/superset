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
"""
Headless Chromium rendering of the Canvas print route to PDF.

Each export launches its own short-lived Playwright browser instead of using
``superset.utils.webdriver._browser_manager``: that manager is a per-process
singleton built for Celery prefork workers, and Playwright's sync API is bound to
the thread that started it, while this runs inside threaded web requests.

TODO(#43762): once native browser-print PDF for dashboard reports lands, move the
shared print-media/``page.pdf`` handling into a common helper.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, TYPE_CHECKING

from flask import current_app as app

from superset.commands.canvas_print.exceptions import (
    CanvasPdfBlockFailure,
    CanvasPdfBusyError,
    CanvasPdfRenderError,
    CanvasPdfTimeoutError,
    CanvasPdfUnavailableError,
)
from superset.commands.exceptions import CommandException
from superset.extensions import machine_auth_provider_factory
from superset.utils import webdriver
from superset.utils.webdriver import PlaywrightError, PlaywrightTimeout

if TYPE_CHECKING:
    from flask_appbuilder.security.sqla.models import User

logger = logging.getLogger(__name__)

# Readiness contract exposed by CanvasPrintView (printing/CanvasPrintView.tsx)
PRINT_STATUS_JS = """() => {
  const doc = document.querySelector('.canvas-print-document');
  const status = doc && doc.getAttribute('data-print-status');
  return status === 'ready' || status === 'failed' ? status : null;
}"""
# True once the document height is unchanged for two consecutive frames, so
# late reflows (e.g. charts resizing after data loads) finish before printing
LAYOUT_STABLE_JS = """() => {
  const height = document.documentElement.scrollHeight;
  const state = (window.__canvasPrintSettle ||= { height: -1, frames: 0 });
  state.frames = state.height === height ? state.frames + 1 : 0;
  state.height = height;
  return state.frames >= 2;
}"""
ERROR_SELECTOR = '.canvas-print-error, [role="alert"]'
MAX_ERROR_DETAIL_CHARS = 500


def _block_failures(page: Any) -> list[CanvasPdfBlockFailure]:
    """Read bounded block diagnostics without returning raw renderer errors."""
    try:
        values = page.locator("[data-print-block-id]").evaluate_all(
            """elements => elements.filter(el =>
              el.dataset.printBlockStatus !== 'ready').slice(0, 50).map(el => ({
                node_id: el.dataset.printBlockId,
                reason: el.dataset.printBlockStatus === 'failed'
                  ? 'render_failed' : 'not_ready'
              }))"""
        )
        return values if isinstance(values, list) else []
    except Exception:  # pylint: disable=broad-except
        return []


_render_slots: threading.BoundedSemaphore | None = None
_render_slots_lock = threading.Lock()


def _get_render_slots() -> threading.BoundedSemaphore:
    """Per-process cap on concurrent renders (CANVAS_PDF_MAX_CONCURRENT_RENDERS)."""
    global _render_slots  # pylint: disable=global-statement
    with _render_slots_lock:
        if _render_slots is None:
            _render_slots = threading.BoundedSemaphore(
                app.config["CANVAS_PDF_MAX_CONCURRENT_RENDERS"]
            )
        return _render_slots


def _remaining_ms(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise CanvasPdfTimeoutError()
    return remaining * 1000


def _print_page(page: Any, area: dict[str, Any], deadline: float) -> bytes:
    """Wait for the print view to settle on an already-opened page, then print it.

    :raises CanvasPdfRenderError: the view reported failure or produced no PDF
    :raises CanvasPdfTimeoutError: the deadline passed
    """
    try:
        status = page.wait_for_function(
            PRINT_STATUS_JS, timeout=_remaining_ms(deadline)
        ).json_value()
    except (PlaywrightTimeout, CanvasPdfTimeoutError) as ex:
        raise CanvasPdfTimeoutError(_block_failures(page)) from ex
    if status == "failed":
        details = "; ".join(page.locator(ERROR_SELECTOR).all_inner_texts())
        logger.warning("Canvas print view failed: %s", details[:MAX_ERROR_DETAIL_CHARS])
        raise CanvasPdfRenderError(_block_failures(page))

    page.wait_for_function(
        LAYOUT_STABLE_JS, polling="raf", timeout=_remaining_ms(deadline)
    )
    _remaining_ms(deadline)
    pdf = page.pdf(
        width=f"{area['pageWidthPx']}px",
        height=f"{area['pageHeightPx']}px",
        # Page margins repeat on every fragment, unlike document padding.
        margin={
            side: f"{area['marginsPx'][side]}px"
            for side in ("top", "right", "bottom", "left")
        },
        print_background=True,
        prefer_css_page_size=True,
    )
    if not pdf.startswith(b"%PDF-"):
        raise CanvasPdfRenderError()
    return pdf


def render_canvas_pdf(
    url: str,
    user: User,
    area: dict[str, Any],
    timeout_s: float,
) -> bytes:
    """Render ``url`` as ``user`` in headless Chromium and return the PDF bytes.

    Never returns partial output: any failure raises a ``CanvasPdf*`` error.
    """
    if not webdriver.PLAYWRIGHT_AVAILABLE:
        logger.warning(webdriver.PLAYWRIGHT_INSTALL_MESSAGE)
        raise CanvasPdfUnavailableError()

    slots = _get_render_slots()
    if not slots.acquire(blocking=False):
        raise CanvasPdfBusyError()

    deadline = time.monotonic() + timeout_s
    try:
        with webdriver.sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                args=app.config["WEBDRIVER_OPTION_ARGS"]
            )
            context = None
            try:
                context = browser.new_context(
                    viewport={
                        "width": int(area["pageWidthPx"]),
                        "height": int(area["pageHeightPx"]),
                    },
                    device_scale_factor=1,
                    # A service worker registered by the login page used for
                    # authentication can respond after the auth cookie is set
                    # and overwrite it with an anonymous session.
                    service_workers="block",
                )
                # Bounds authentication and every navigation/wait without its
                # own explicit timeout.
                context.set_default_timeout(_remaining_ms(deadline))
                machine_auth_provider_factory.instance.authenticate_browser_context(
                    context, user
                )
                # Stop the helper page from issuing further requests that could
                # replace the auth cookie.
                for auth_page in context.pages:
                    auth_page.close()
                page = context.new_page()
                page.emulate_media(media="print")
                page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=_remaining_ms(deadline),
                )
                return _print_page(page, area, deadline)
            finally:
                _close_quietly(context)
                _close_quietly(browser)
    except CommandException:
        raise
    except PlaywrightTimeout as ex:
        raise CanvasPdfTimeoutError() from ex
    except PlaywrightError as ex:
        logger.warning("Canvas PDF rendering failed", exc_info=True)
        raise CanvasPdfRenderError() from ex
    finally:
        slots.release()


def _close_quietly(resource: Any) -> None:
    """Close a browser or context without masking the original error."""
    if resource is None:
        return
    try:
        resource.close()
    except Exception:  # pylint: disable=broad-except
        logger.warning("Failed to close Playwright resource", exc_info=True)

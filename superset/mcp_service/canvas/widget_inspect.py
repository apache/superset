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

"""A canvas placement as the canvas page shows it, for ``preview_widget``.

Asked for an outline or an image, ``preview_widget`` opens the canvas page, or
the draft, in core's headless Chromium, signed in as the caller as reports and
thumbnails are, and reads the placement there: Playwright's aria snapshot for
the outline, the inspect kit's checks (``canvas.inspectWidget``, the same code
extensions call in the browser) for problems, and a screenshot when asked.
Whatever renders the widget, it is read the way the person will see it.

The browser runs under the chart PNG preview's guard rails
(``superset.mcp_service.chart.png_capture``): off unless
``MCP_PNG_PREVIEW_ENABLED``, one capture per user and
``MCP_PNG_PREVIEW_MAX_CONCURRENT`` per process, rate limited per user, and
killed once it outlasts ``MCP_PNG_PREVIEW_TIMEOUT_SECONDS`` or the tool call.
"""

from __future__ import annotations

import base64
import logging
import re
import time
from concurrent.futures import Future, TimeoutError as FutureTimeoutError, wait
from contextvars import copy_context
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any, TYPE_CHECKING

from flask import current_app, g
from PIL import Image

from superset.canvas.definition.schemas import NODE_ID_PATTERN
from superset.mcp_service.chart import png_capture
from superset.utils.urls import get_url_path

if TYPE_CHECKING:
    from superset.commands.canvas.draft import CanvasDraft
    from superset.models.canvas import Canvas

logger = logging.getLogger(__name__)

CHECK_KINDS = frozenset({"empty", "overflow", "clipped", "error", "busy"})
MAX_CHECKS = 20
MAX_CHECK_LENGTH = 300
MAX_OUTLINE_LINES = 400
MAX_OUTLINE_CHARS = 40_000
# How long the page's kit waits for the widget to stop loading and drawing.
SETTLE_MS = 5000
# How long to wait for the page to hand its kit to extensions.
KIT_WAIT_MS = 5000

NOT_SEEN = (
    "Not checked in the canvas page, so there is no outline or image: {reason} "
    "The rest of this answer comes from the widget's query and props; don't "
    "report the widget as seen."
)
REASONS = {
    "Disabled": (
        "in-page previews are off on this server; an administrator turns them "
        "on with MCP_PNG_PREVIEW_ENABLED."
    ),
    "BrowserUnavailable": (
        "the MCP host can't start its headless browser (Playwright with Chromium)."
    ),
    "ConfigurationError": (
        "the MCP host's browser isn't set up: check WEBDRIVER_BASEURL and the "
        "MCP_PNG_PREVIEW_* limits."
    ),
    "NavigationError": "the browser couldn't open the canvas page.",
    "RateLimited": "too many in-page previews just now; try again in a minute.",
    "ServerBusy": "the server is busy with other in-page previews; try again shortly.",
    "Timeout": "the canvas page took too long to show the widget.",
    "Cancelled": "the tool call ended before the page could be opened.",
    "Forbidden": "the canvas page needs a signed-in user.",
    "NotShown": (
        "the canvas page didn't show this placement; it may be inside a "
        "collapsed or hidden container."
    ),
}
UNREADABLE = "the canvas page couldn't be read."
NO_KIT = (
    "The canvas page didn't offer its inspect kit, so the page wasn't checked "
    "for problems; the outline and image are still from the page."
)
OWN_FILTERS = (
    "The page shows the widget with the canvas's own filter values, not with "
    "`filters`: the outline and image may not match `sample_rows`."
)

# The kit settles the widget first, so the outline and the screenshot that
# follow see it done loading and drawing.
KIT_CHECKS = """async ([nodeId, timeout]) => {
  const canvas = window.superset && window.superset.canvas;
  if (!canvas || typeof canvas.inspectWidget !== 'function') return null;
  const { checks } = await canvas.inspectWidget(nodeId, {
    layers: ['checks'],
    timeout,
  });
  return checks;
}"""
KIT_READY = "() => Boolean(window.superset && window.superset.canvas)"


@dataclass
class PageView:
    """What the canvas page showed of a placement, or why it wasn't looked at."""

    outline: str | None = None
    checks: list[dict[str, str]] = field(default_factory=list)
    image: bytes | None = None
    notes: list[str] = field(default_factory=list)
    unavailable: str | None = None


def _not_seen(error_type: str) -> PageView:
    """A view saying, in plain words, why the page wasn't looked at."""
    return PageView(
        unavailable=NOT_SEEN.format(reason=REASONS.get(error_type, UNREADABLE))
    )


def page_url(canvas: Canvas, draft: CanvasDraft | None) -> str:
    """The canvas page as the headless browser reaches it, with the draft open.

    The token rides in the fragment, as in the link people get: browsers
    never send it to the server, and log sanitizing drops it.
    """
    url = get_url_path("CanvasView.show", id_or_slug=canvas.slug or canvas.id)
    return f"{url}#draft={draft.token}" if draft else url


def _checks(found: Any) -> list[dict[str, str]]:
    """The kit's checks, kept to their documented shape and size."""
    if not isinstance(found, list):
        return []
    return [
        {"kind": check["kind"], "message": check["message"][:MAX_CHECK_LENGTH]}
        for check in found
        if isinstance(check, dict)
        and check.get("kind") in CHECK_KINDS
        and isinstance(check.get("message"), str)
    ][:MAX_CHECKS]


def _shorten(outline: str) -> str:
    """Keep a long outline, such as a big table's, to a readable length."""
    lines = outline.splitlines()
    kept: list[str] = []
    size = 0
    for line in lines[:MAX_OUTLINE_LINES]:
        size += len(line) + 1
        if size > MAX_OUTLINE_CHARS:
            break
        kept.append(line)
    if len(kept) == len(lines):
        return outline
    return "\n".join([*kept, f"# {len(lines) - len(kept)} more lines not shown"])


def _read(
    page: Any, placement_id: str, outline: bool, image: bool, deadline: float
) -> PageView:
    """Read a placement in an open canvas page."""
    from superset.utils.webdriver import PlaywrightTimeout

    def budget_ms() -> float:
        return max(1000.0, (deadline - time.monotonic()) * 1000)

    widget = page.locator(f'[data-node-id="{placement_id}"] .canvas-content').first
    try:
        widget.wait_for(state="visible", timeout=budget_ms())
    except PlaywrightTimeout:
        return _not_seen("NotShown")
    view = PageView()
    try:
        page.wait_for_function(KIT_READY, timeout=min(KIT_WAIT_MS, budget_ms()))
        found = page.evaluate(
            KIT_CHECKS, [placement_id, min(SETTLE_MS, budget_ms() / 2)]
        )
    except PlaywrightTimeout:
        found = None
    if found is None:
        view.notes.append(NO_KIT)
    view.checks = _checks(found)
    if outline:
        view.outline = _shorten(widget.aria_snapshot(timeout=budget_ms()))
    if image:
        view.image = widget.screenshot(
            type="png", animations="disabled", timeout=budget_ms()
        )
    return view


def _open(
    url: str,
    placement_id: str,
    user_id: int,
    outline: bool,
    image: bool,
    dark: bool,
    handle: png_capture.CaptureHandle,
    deadline: float,
) -> PageView:
    """Open the canvas page as the user and read the placement. Blocks."""
    from superset import security_manager
    from superset.mcp_service.auth import _mcp_tool_call_context
    from superset.utils.webdriver import WebDriverPlaywright

    # A fresh app context: the request's session and Flask's ``g`` stay with
    # the tool call's own thread.
    with _mcp_tool_call_context():
        user = security_manager.get_user_by_id(user_id)
        if user is None or not user.is_active:
            return _not_seen("Forbidden")
        config = current_app.config
        browser_args = config["WEBDRIVER_OPTION_ARGS"]
        width, height = config["WEBDRIVER_WINDOW"]["dashboard"]
        manager = png_capture.TrackedBrowserManager(handle)
        try:
            browser = manager.get_browser(browser_args)
            # The context reports and thumbnails capture in, as a browser
            # preferring the theme asked for sees the page.
            context = browser.new_context(
                bypass_csp=True,
                ignore_https_errors="--ignore-certificate-errors" in browser_args,
                viewport={"width": width, "height": height},
                device_scale_factor=config["WEBDRIVER_WINDOW"].get("pixel_density", 1),
                color_scheme="dark" if dark else "light",
            )
            try:
                context.set_default_timeout(
                    config["SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT"]
                )
                WebDriverPlaywright.auth(user, context)
                page = context.new_page()
                page.goto(
                    url,
                    wait_until=config["SCREENSHOT_PLAYWRIGHT_WAIT_EVENT"],
                    timeout=max(1000.0, (deadline - time.monotonic()) * 1000),
                )
                return _read(page, placement_id, outline, image, deadline)
            finally:
                context.close()
        finally:
            manager._cleanup()


def look_at_placement(  # noqa: C901
    canvas: Canvas,
    draft: CanvasDraft | None,
    placement_id: str,
    *,
    outline: bool,
    image: bool,
    dark: bool,
) -> PageView:
    """Read a placement in the canvas page, as the caller sees it.

    Never raises for a page that can't be read: the view says why instead, so
    the tool still answers from the widget's query.
    """
    from superset.mcp_service.worker import active_call

    if not png_capture.png_preview_enabled():
        return _not_seen("Disabled")
    if (missing := png_capture.prerequisite_error()) is not None:
        return _not_seen(missing.error_type or "")
    if not re.fullmatch(NODE_ID_PATTERN, placement_id):
        return _not_seen("NotShown")
    user_id = getattr(getattr(g, "user", None), "id", None)
    if not isinstance(user_id, int):
        return _not_seen("Forbidden")
    try:
        timeout = png_capture.capture_timeout_seconds()
    except ValueError:
        return _not_seen("ConfigurationError")
    call = active_call()
    if call is not None:
        timeout = png_capture.capture_budget(timeout, call.remaining())
    if timeout <= 0:
        return _not_seen("Cancelled")
    url = page_url(canvas, draft)
    if (denied := png_capture.admission.acquire(user_id)) is not None:
        return _not_seen(denied.error.error_type or "")
    handle = png_capture.CaptureHandle()
    forget = call.on_abandon(handle.request_kill) if call is not None else None

    def finished(_: Future[PageView]) -> None:
        # Not before the worker exits: until then the browser may still run.
        if forget is not None:
            forget()
        png_capture.admission.release(user_id)

    deadline = time.monotonic() + timeout
    try:
        worker = png_capture.get_executor().submit(
            copy_context().run,
            _open,
            url,
            placement_id,
            user_id,
            outline,
            image,
            dark,
            handle,
            deadline,
        )
    except BaseException:
        if forget is not None:
            forget()
        png_capture.admission.release(user_id)
        raise
    worker.add_done_callback(finished)
    try:
        return worker.result(timeout=timeout)
    except FutureTimeoutError:
        logger.error(
            "Canvas page inspection exceeded %ss; killing its browser", timeout
        )
        handle.request_kill()
        wait([worker], timeout=png_capture.KILL_GRACE_SECONDS)
        return _not_seen("Timeout")
    except Exception as ex:  # pylint: disable=broad-except
        error = png_capture.capture_failure_error(ex)
        # Browser errors can carry the page URL, draft token included.
        logger.error(
            "Canvas page inspection failed (%s): %s",
            type(ex).__name__,
            error.error_type,
        )
        return _not_seen(error.error_type or "")


def describe_view(
    result: dict[str, Any], view: PageView, *, filtered: bool
) -> str | None:
    """Add what the page showed to the tool's answer; return the image, if any.

    The image comes back base64-encoded, for the tool's image content.
    """
    warnings = result.setdefault("warnings", [])
    if view.unavailable:
        result["rendered"] = False
        warnings.append(view.unavailable)
        return None
    result["rendered"] = True
    if view.outline is not None:
        result["outline"] = view.outline
    result["checks"] = view.checks
    warnings.extend(view.notes)
    if filtered:
        warnings.append(OWN_FILTERS)
    if view.image is None:
        return None
    with Image.open(BytesIO(view.image)) as picture:
        width, height = picture.size
    result["image"] = f"attached, {width}x{height} PNG"
    return base64.b64encode(view.image).decode("ascii")

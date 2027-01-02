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

"""preview_widget against a stub widget renderer: a real HTTP server on this
machine that answers ``POST /render/<widget type>`` as the developer docs page
``extensions/extension-points/canvas-widget-renderer.md`` says a renderer does.
Only the canvas and the widget's query are replaced; the request and the answer
go over the wire."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from typing import Any, ClassVar
from unittest.mock import patch
from urllib.parse import unquote

import pandas as pd
import pytest

from superset.app import SupersetApp
from superset.canvas.data import PlacementData
from superset.canvas.field_metadata import FieldMetadata
from superset.mcp_service.canvas.tool.preview_widget import (
    _preview_widget_impl,
    RENDERER_ANSWERED_NOTHING_REASON,
    RENDERER_FAILED_REASON,
    UNSUPPORTED_REASON,
)
from superset.models.canvas import Canvas
from superset.utils import json

PREVIEW = "superset.mcp_service.canvas.tool.preview_widget"
ROWS = [{"region": "EMEA", "revenue": 1200}]
# Each column's GenericDataType, as the canvas page gets it with the rows.
COLTYPES = {"region": 1, "revenue": 0}
FIELDS: dict[str, FieldMetadata] = {"revenue": {"role": "metric", "d3format": ",.0f"}}
TABLE = {
    "widgetType": "table",
    "props": {"title": "Revenue", "dataBinding": {"datasetId": 13}},
}
ECHARTS = {
    "widgetType": "echarts",
    "props": {"dataBinding": {"datasetId": 13}, "chartType": "bar"},
}
COLORS = {"scheme": "supersetColors", "labelColors": {"EMEA": "#1f77b4"}}
THEMES = {
    "THEME_DEFAULT": {"algorithm": "default"},
    "THEME_DARK": {"algorithm": "dark"},
}
# Every field the contract says a request carries.
REQUEST_FIELDS = {
    "widgetType",
    "props",
    "rows",
    "coltypes",
    "fields",
    "theme",
    "scheme",
    "labelColors",
    "width",
    "height",
    "layers",
}
# The PNG signature, base64: Superset passes the image on without decoding it.
PNG = "iVBORw0KGgo="
CHECK = {"kind": "clipped", "message": "A cell is cut off."}
OUTLINE = '- table "Revenue":\n  - row "EMEA 1200"'
# Half the canvas width and eight rows, as the canvas page lays it out.
SIZE = (672, 432)

DRAWN = {"table", "echarts"}
# Types the stub knows but doesn't draw: the contract's 501. It knows no other.
NOT_IMPLEMENTED = {"metric-tile"}
# Text a failure log must not repeat.
PRIVATE_TEXT = "renderer-private-text"
# How a broken renderer answers a widget it would draw: status and body.
FAULTS: dict[str, tuple[int, bytes]] = {
    "server-error": (500, PRIVATE_TEXT.encode()),
    "odd-status": (600, json.dumps({"png": PNG, "note": PRIVATE_TEXT}).encode()),
    "not-json": (
        200,
        f"<html><body>Bad gateway: {PRIVATE_TEXT}</body></html>".encode(),
    ),
    "not-an-object": (200, json.dumps([PNG, PRIVATE_TEXT]).encode()),
    "too-deep": (200, b"[" * 100_000 + b"]" * 100_000),
    "cannot-draw": (
        200,
        json.dumps({"error": "The rows have no revenue column"}).encode(),
    ),
    # Every field, of a type the contract doesn't allow.
    "wrong-types": (
        200,
        json.dumps(
            {
                "png": 7,
                "width": "wide",
                "height": None,
                "outline": ["- table"],
                "checks": [{"kind": ["error"], "message": "x"}, "clipped"],
                "warnings": "Tooltip prints [object Object]",
                "option": "bar",
            }
        ).encode(),
    ),
}


@dataclass
class Received:
    path: str
    query: str
    content_type: str
    body: dict[str, Any]


@dataclass
class StubRenderer:
    """
    A renderer following the contract: it draws ``table`` and ``echarts``
    widgets and answers with the layers asked for. ``fault`` makes it break
    the contract the way a broken renderer would: one of ``FAULTS``, or
    ``"slow"`` to never answer.
    """

    url: str = ""
    received: list[Received] = field(default_factory=list)
    fault: str | None = None
    release: Event = field(default_factory=Event)


def drawn(request: dict[str, Any]) -> dict[str, Any]:
    """The stub's answer for a widget it draws."""
    layers = request["layers"]
    answer: dict[str, Any] = {}
    if "image" in layers:
        answer.update(png=PNG, width=request["width"], height=request["height"])
    if "outline" in layers:
        answer["outline"] = OUTLINE
    if "checks" in layers:
        answer["checks"] = [CHECK]
    if request["widgetType"] == "echarts":
        answer["option"] = {"series": [{"type": "bar"}]}
        answer["warnings"] = ["Tooltip prints [object Object]"]
    return answer


class _Handler(BaseHTTPRequestHandler):
    stub: ClassVar[StubRenderer]

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length))
        path, _, query = self.path.partition("?")
        self.stub.received.append(
            Received(path, query, self.headers.get("Content-Type", ""), body)
        )
        if self.stub.fault == "slow":
            self.stub.release.wait(10)
            return
        if not path.startswith("/render/"):
            self._send(404, b"Not Found")
            return
        widget_type = unquote(path.removeprefix("/render/"))
        if widget_type in NOT_IMPLEMENTED:
            self._send(501, b"Not Implemented")
        elif widget_type not in DRAWN:
            self._send(404, b"Not Found")
        elif self.stub.fault is not None:
            self._send(*FAULTS[self.stub.fault])
        else:
            self._send(200, json.dumps(drawn(body)).encode())

    def _send(self, status: int, content: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def renderer(
    app: SupersetApp, monkeypatch: pytest.MonkeyPatch
) -> Iterator[StubRenderer]:
    stub = StubRenderer()
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), type("Handler", (_Handler,), {"stub": stub})
    )
    # Polled often, so shutting it down after each test is quick.
    Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    stub.url = f"http://127.0.0.1:{server.server_port}"
    # A proxy set up on the machine must not take the stub's requests.
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    try:
        with patch.dict(app.config, {**THEMES, "CANVAS_WIDGET_RENDERER_URL": stub.url}):
            yield stub
    finally:
        stub.release.set()
        server.shutdown()
        server.server_close()


def preview(
    node: dict[str, Any],
    dark: bool = False,
    rows: list[dict[str, Any]] = ROWS,
    **kwargs: Any,
) -> tuple[dict[str, Any], str | None]:
    data = PlacementData(rows, None, None, COLTYPES, FIELDS)
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.run_binding", return_value=data),
        # These tests preview types they never register; test_canvas_tools.py
        # covers the availability check.
        patch(f"{PREVIEW}.widget_type_available", return_value=True),
    ):
        dao.find_by_id_or_uuid.return_value = Canvas(id=7, slug="sales")
        dao.load.return_value = {
            "version": 1,
            "root": {"layout": {"columns": 24}, "children": ["chart"]},
            "nodes": {"chart": {**node, "layout": {"colSpan": 12, "rowSpan": 8}}},
            "settings": {"colors": COLORS},
        }
        return _preview_widget_impl(7, "chart", dark, **kwargs)


def logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What preview_widget logged at WARNING."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == PREVIEW and record.levelno == logging.WARNING
    ]


@pytest.mark.parametrize(
    ("include_outline", "include_image", "layers"),
    [
        (False, True, ["checks", "image"]),
        (True, True, ["outline", "checks", "image"]),
        (True, False, ["outline", "checks"]),
        (False, False, ["checks"]),
    ],
    ids=["image", "outline-and-image", "outline", "checks-only"],
)
def test_each_layer_asked_for_comes_back(
    renderer: StubRenderer,
    include_outline: bool,
    include_image: bool,
    layers: list[str],
) -> None:
    result, image = preview(
        TABLE, include_outline=include_outline, include_image=include_image
    )

    [request] = renderer.received
    assert request.path == "/render/table"
    assert request.content_type == "application/json"
    assert set(request.body) == REQUEST_FIELDS
    assert request.body["widgetType"] == "table"
    assert request.body["props"] == TABLE["props"]
    assert request.body["rows"] == ROWS
    assert request.body["coltypes"] == COLTYPES
    assert request.body["fields"] == FIELDS
    assert request.body["theme"] == THEMES["THEME_DEFAULT"]
    assert request.body["scheme"] == COLORS["scheme"]
    assert request.body["labelColors"] == COLORS["labelColors"]
    assert (request.body["width"], request.body["height"]) == SIZE
    assert request.body["layers"] == layers

    assert result["rendered"] is True
    assert result["row_count"] == 1
    assert result["checks"] == [CHECK]
    assert result.get("outline") == (OUTLINE if include_outline else None)
    assert image == (PNG if include_image else None)
    assert result.get("image") == ("attached, 672x432 PNG" if include_image else None)
    assert result["warnings"] == []


def test_rows_arrive_as_the_canvas_page_gets_them(renderer: StubRenderer) -> None:
    rows = [
        {
            "sold_at": pd.Timestamp("2026-01-02 03:04:05"),
            "sold_on": date(2026, 1, 2),
            "price": Decimal("9.5"),
            "discount": float("nan"),
        }
    ]

    result, image = preview(TABLE, rows=rows)

    [request] = renderer.received
    # Dates as epoch milliseconds, and NaN as null.
    assert request.body["rows"] == [
        {
            "sold_at": 1767323045000.0,
            "sold_on": 1767312000000.0,
            "price": 9.5,
            "discount": None,
        }
    ]
    assert image == PNG
    assert result["rendered"] is True


def test_the_renderer_urls_query_string_is_kept(
    app: SupersetApp, renderer: StubRenderer
) -> None:
    app.config["CANVAS_WIDGET_RENDERER_URL"] = f"{renderer.url}/?token=abc#ignored"

    _, image = preview(TABLE)

    [request] = renderer.received
    assert (request.path, request.query) == ("/render/table", "token=abc")
    assert image == PNG


def test_a_widget_type_is_sent_url_encoded(renderer: StubRenderer) -> None:
    widget_type = "extensions.acme.kpi.kpi v2/beta"

    node = {"widgetType": widget_type, "props": {"dataBinding": {"datasetId": 13}}}

    result, _ = preview(node)

    assert renderer.received[0].path == "/render/extensions.acme.kpi.kpi%20v2%2Fbeta"
    # The stub decodes it, knows no such type and answers 404.
    assert result["not_rendered_reason"] == UNSUPPORTED_REASON.format(
        widget_type=widget_type
    )


def test_an_echarts_widget_also_gets_its_option_and_repair_hints(
    renderer: StubRenderer,
) -> None:
    result, image = preview(ECHARTS, dark=True)

    [request] = renderer.received
    assert request.path == "/render/echarts"
    assert request.body["theme"] == THEMES["THEME_DARK"]
    assert image == PNG
    assert result["option"] == {"series": [{"type": "bar"}]}
    assert result["warnings"] == ["Tooltip prints [object Object]"]


@pytest.mark.parametrize(
    ("widget_type", "status"),
    [("metric-tile", 501), ("extensions.acme.kpi.kpi", 404)],
)
def test_a_type_the_renderer_does_not_draw_is_a_reason_and_a_log(
    renderer: StubRenderer,
    caplog: pytest.LogCaptureFixture,
    widget_type: str,
    status: int,
) -> None:
    node = {"widgetType": widget_type, "props": {"dataBinding": {"datasetId": 13}}}

    with caplog.at_level(logging.WARNING, logger=PREVIEW):
        result, image = preview(node, include_outline=True)

    assert [request.path for request in renderer.received] == [f"/render/{widget_type}"]
    assert image is None
    assert result["rendered"] is False
    assert result["not_rendered_reason"] == UNSUPPORTED_REASON.format(
        widget_type=widget_type
    )
    assert result["row_count"] == 1
    assert result["warnings"] == []
    assert "error" not in result
    [message] = logged(caplog)
    assert f"{renderer.url} answered {status} for widget type {widget_type!r}" in (
        message
    )


def test_a_wrong_base_path_is_logged_with_the_url_to_check(
    app: SupersetApp, renderer: StubRenderer, caplog: pytest.LogCaptureFixture
) -> None:
    host = renderer.url.removeprefix("http://")
    app.config["CANVAS_WIDGET_RENDERER_URL"] = f"http://bot:s3cret@{host}/renderer/"

    with caplog.at_level(logging.WARNING, logger=PREVIEW):
        results = [preview(node)[0] for node in (TABLE, ECHARTS)]

    assert [request.path for request in renderer.received] == [
        "/renderer/render/table",
        "/renderer/render/echarts",
    ]
    # Every type gets a 404, and each reads as a type the renderer doesn't draw.
    assert [result["not_rendered_reason"] for result in results] == [
        UNSUPPORTED_REASON.format(widget_type="table"),
        UNSUPPORTED_REASON.format(widget_type="echarts"),
    ]
    messages = logged(caplog)
    assert len(messages) == 2
    for message in messages:
        assert f"http://{host}/renderer/ answered 404" in message
        assert "check CANVAS_WIDGET_RENDERER_URL" in message
        assert "s3cret" not in message


def test_a_renderer_that_does_not_answer_in_time_is_given_up_on(
    renderer: StubRenderer, caplog: pytest.LogCaptureFixture
) -> None:
    renderer.fault = "slow"

    with (
        patch(f"{PREVIEW}.RENDER_TIMEOUT_SECONDS", 0.3),
        caplog.at_level(logging.WARNING, logger=PREVIEW),
    ):
        result, image = preview(TABLE)

    assert len(renderer.received) == 1
    assert image is None
    assert result["rendered"] is False
    assert result["not_rendered_reason"] == RENDERER_FAILED_REASON
    assert result["row_count"] == 1
    assert result["warnings"] == []
    assert logged(caplog) == ["Canvas widget renderer failed (ReadTimeout)"]


@pytest.mark.parametrize(
    ("fault", "logged_as"),
    [
        ("server-error", "failed (HTTPError)"),
        ("odd-status", "failed (HTTPError)"),
        ("not-json", "failed (JSONDecodeError)"),
        ("not-an-object", "returned an unsuccessful result"),
        ("too-deep", "failed (RecursionError)"),
    ],
)
def test_a_failed_or_malformed_answer_is_not_a_type_it_does_not_draw(
    renderer: StubRenderer,
    caplog: pytest.LogCaptureFixture,
    fault: str,
    logged_as: str,
) -> None:
    renderer.fault = fault

    with caplog.at_level(logging.WARNING, logger=PREVIEW):
        result, image = preview(TABLE, include_outline=True)

    assert image is None
    assert result["rendered"] is False
    assert result["not_rendered_reason"] == RENDERER_FAILED_REASON
    assert result["row_count"] == 1
    assert result["warnings"] == []
    assert "outline" not in result
    assert "checks" not in result
    # The failure's kind only: no URL, no answer.
    [message] = logged(caplog)
    assert message == f"Canvas widget renderer {logged_as}"


def test_an_answer_with_nothing_of_the_right_type_is_not_a_check(
    renderer: StubRenderer, caplog: pytest.LogCaptureFixture
) -> None:
    renderer.fault = "wrong-types"

    with caplog.at_level(logging.WARNING, logger=PREVIEW):
        result, image = preview(ECHARTS, include_outline=True)

    assert image is None
    for name in ("image", "outline", "checks", "option"):
        assert name not in result
    assert result["rendered"] is False
    assert result["not_rendered_reason"] == RENDERER_ANSWERED_NOTHING_REASON
    assert result["warnings"] == []
    assert logged(caplog) == ["Canvas widget renderer answered with no layer asked for"]


def test_an_error_the_renderer_reports_is_passed_on(renderer: StubRenderer) -> None:
    renderer.fault = "cannot-draw"

    result, image = preview(TABLE)

    assert image is None
    assert result["rendered"] is False
    assert result["error"] == "The rows have no revenue column"
    assert result["error_type"] == "RendererError"

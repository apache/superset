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

"""preview_widget's widget renderer: every widget type, the layers asked for,
and a renderer that doesn't draw a type. Only the HTTP call is replaced."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from superset.app import SupersetApp
from superset.canvas.data import PlacementData
from superset.mcp_service.canvas.schemas import PreviewWidgetResponse
from superset.mcp_service.canvas.tool.preview_widget import (
    _loggable_url,
    _preview_widget_impl,
    NO_RENDERER_MESSAGE,
    RENDERER_ANSWERED_NOTHING_REASON,
    SAVED_CHART_ID_REASON,
    SAVED_CHART_REASON,
    UNSUPPORTED_REASON,
)
from superset.mcp_service.constants import DEFAULT_MAX_RESPONSE_BYTES
from superset.mcp_service.utils.response_size_utils import get_response_size_bytes
from superset.models.canvas import Canvas
from superset.utils import json

PREVIEW = "superset.mcp_service.canvas.tool.preview_widget"
ROWS = [{"region": "EMEA", "revenue": 1200}]
TABLE = {"widgetType": "table", "props": {"dataBinding": {"datasetId": 13}}}
# Half the canvas width and eight rows, as the canvas page lays it out.
SIZE = {"width": 672, "height": 432}


@pytest.fixture(autouse=True)
def renderer(app: SupersetApp) -> Iterator[None]:
    with patch.dict(app.config, {"CANVAS_WIDGET_RENDERER_URL": "http://renderer/"}):
        yield


def answer(status: int = 200, body: Any = None) -> MagicMock:
    """The renderer's HTTP answer."""
    response = MagicMock(status_code=status)
    response.json.return_value = {} if body is None else body
    return response


def sent(post: MagicMock) -> dict[str, Any]:
    """The JSON body the renderer was sent."""
    return json.loads(post.call_args.kwargs["data"])


def preview(
    node: dict[str, Any], response: MagicMock, **kwargs: Any
) -> tuple[dict[str, Any], str | None, MagicMock]:
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.run_binding", return_value=PlacementData(ROWS, None, None)),
        # These tests preview types they never register; test_canvas_tools.py
        # covers the availability check.
        patch(f"{PREVIEW}.widget_type_available", return_value=True),
        patch(f"{PREVIEW}.requests.post", return_value=response) as post,
    ):
        dao.find_by_id_or_uuid.return_value = Canvas(id=7, slug="sales")
        dao.load.return_value = {
            "version": 1,
            "root": {"layout": {"columns": 24}, "children": ["chart"]},
            "nodes": {"chart": {**node, "layout": {"colSpan": 12, "rowSpan": 8}}},
        }
        result, image = _preview_widget_impl(7, "chart", False, **kwargs)
    return result, image, post


def test_any_widget_type_is_drawn_with_the_layers_asked_for() -> None:
    result, image, post = preview(
        TABLE,
        answer(
            body={
                "png": "aGk=",
                **SIZE,
                "outline": '- table "Revenue"',
                "checks": [{"kind": "clipped", "message": "A cell is cut off."}],
            }
        ),
    )

    url = post.call_args.args[0]
    body = sent(post)
    assert url == "http://renderer/render/table"
    assert body["widgetType"] == "table"
    assert body["layers"] == ["checks", "image"]
    assert body["props"] == TABLE["props"]
    assert body["rows"] == ROWS
    assert (body["width"], body["height"]) == (672, 432)
    assert image == "aGk="
    assert result["rendered"] is True
    assert result["image"] == "attached, 672x432 PNG"
    assert result["checks"] == [{"kind": "clipped", "message": "A cell is cut off."}]
    # Not asked for, so not passed on.
    assert "outline" not in result


def test_a_saved_chart_is_left_undrawn_instead_of_drawn_empty() -> None:
    """Its rows come from the saved chart's own query, which the preview
    doesn't run: drawn without them, it would pass as checked."""
    result, image, post = preview(
        {"widgetType": "chart", "props": {"chartId": 3}},
        answer(body={"png": "aGk=", **SIZE, "checks": []}),
    )

    post.assert_not_called()
    assert image is None
    response = PreviewWidgetResponse.model_validate(result)
    assert response.rendered is False
    assert response.not_rendered_reason == SAVED_CHART_ID_REASON.format(chart_id=3)
    assert response.warnings == []


@pytest.mark.parametrize("include_outline", [False, True])
def test_a_saved_chart_is_left_undrawn_without_a_renderer_too(
    app: SupersetApp, include_outline: bool
) -> None:
    """Without a renderer, an answer with no rows and nothing else would read
    as the saved chart's query having run."""
    app.config["CANVAS_WIDGET_RENDERER_URL"] = None

    result, image, post = preview(
        {"widgetType": "chart", "props": {"chartId": 3}},
        answer(),
        include_outline=include_outline,
    )

    post.assert_not_called()
    assert image is None
    assert result["rendered"] is False
    assert result["not_rendered_reason"] == SAVED_CHART_ID_REASON.format(chart_id=3)
    # Not the outline note, which would say the answer came from its query.
    assert NO_RENDERER_MESSAGE not in result.get("warnings", [])
    assert "row_count" not in result


@pytest.mark.parametrize("chart_id", [None, "3", True, 0])
def test_a_saved_chart_without_a_usable_id_points_at_its_chart_id(
    chart_id: object,
) -> None:
    props = {} if chart_id is None else {"chartId": chart_id}

    result, _, _ = preview({"widgetType": "chart", "props": props}, answer())

    assert result["rendered"] is False
    assert result["not_rendered_reason"] == SAVED_CHART_REASON


@pytest.mark.asyncio
async def test_the_description_says_what_an_undrawn_widget_means() -> None:
    """Answers give only the reason: what it means for the caller is said once,
    in the description, early enough for tool search's shortened one too."""
    from superset.mcp_service.app import mcp
    from superset.mcp_service.mcp_config import MCP_TOOL_SEARCH_CONFIG
    from superset.mcp_service.server import _create_search_result_serializer

    tool = await mcp.get_tool("preview_widget")

    assert tool is not None
    searched = _create_search_result_serializer(MCP_TOOL_SEARCH_CONFIG)([tool])[0]
    rule = (
        "``rendered: false`` means the widget wasn't drawn, for the reason in "
        "``not_rendered_reason`` or ``error``: don't present it as checked."
    )
    for description in (tool.description or "", searched["description"]):
        assert rule in " ".join(description.split())


def test_renderer_hints_with_nothing_to_check_by_leave_the_widget_undrawn() -> None:
    """Ten hints and nothing to check the widget by: the reason has its own
    field, so the hints keep all ten places under the cap."""
    hints = [f"Hint {number}" for number in range(10)]

    result, image, _ = preview(TABLE, answer(body={"warnings": hints}))

    assert image is None
    assert result["rendered"] is False
    assert result["not_rendered_reason"] == RENDERER_ANSWERED_NOTHING_REASON
    assert result["warnings"] == hints


def test_include_outline_asks_for_the_widget_as_text() -> None:
    result, _, post = preview(
        TABLE,
        answer(body={"png": "aGk=", **SIZE, "outline": '- table "Revenue"'}),
        include_outline=True,
    )

    assert sent(post)["layers"] == ["outline", "checks", "image"]
    assert result["outline"] == '- table "Revenue"'


def test_include_image_false_asks_for_no_picture_and_attaches_none() -> None:
    checks = [{"kind": "empty", "message": "Nothing shows."}]
    # A renderer that doesn't read layers sends a picture anyway.
    result, image, post = preview(
        TABLE,
        answer(body={"png": "aGk=", **SIZE, "checks": checks}),
        include_image=False,
    )

    assert sent(post)["layers"] == ["checks"]
    assert image is None
    assert "image" not in result
    assert result["rendered"] is True
    assert result["checks"] == checks


def test_an_answer_with_no_layer_asked_for_is_not_a_check() -> None:
    # Only a picture, which wasn't asked for.
    result, image, _ = preview(
        TABLE, answer(body={"png": "aGk=", **SIZE}), include_image=False
    )

    assert image is None
    assert result["rendered"] is False
    assert result["not_rendered_reason"] == RENDERER_ANSWERED_NOTHING_REASON
    assert result["warnings"] == []


@pytest.mark.parametrize("status", [404, 501])
def test_a_type_the_renderer_does_not_draw_gives_a_reason(status: int) -> None:
    result, image, _ = preview(TABLE, answer(status=status), include_outline=True)

    assert image is None
    assert result["row_count"] == 1
    assert result["rendered"] is False
    assert result["not_rendered_reason"] == UNSUPPORTED_REASON.format(
        widget_type="table"
    )
    assert result["warnings"] == []
    assert "error" not in result
    assert "error_type" not in result


@pytest.mark.parametrize("status", [404, 501])
def test_a_type_the_renderer_does_not_draw_is_logged_for_the_operator(
    app: SupersetApp, caplog: pytest.LogCaptureFixture, status: int
) -> None:
    # A wrong base URL also answers 404, so the log names the URL it used.
    app.config["CANVAS_WIDGET_RENDERER_URL"] = (
        "https://bot:s3cret@renderer.internal:8443/v1/?token=abc#top"
    )

    with caplog.at_level(logging.WARNING, logger=PREVIEW):
        result, _, _ = preview(TABLE, answer(status=status))

    assert result["not_rendered_reason"] == UNSUPPORTED_REASON.format(
        widget_type="table"
    )
    [record] = [record for record in caplog.records if record.name == PREVIEW]
    assert record.levelno == logging.WARNING
    message = record.getMessage()
    assert "https://renderer.internal:8443/v1/ " in message
    assert f"answered {status} for widget type 'table'" in message
    assert "If every widget type gets a 404, check CANVAS_WIDGET_RENDERER_URL" in (
        message
    )
    for secret in ("bot:", "s3cret", "token=abc", "#top"):
        assert secret not in message


@pytest.mark.parametrize(
    ("url", "logged"),
    [
        (
            "https://bot:s3cret@renderer.internal:8443/v1/?token=abc#top",
            "https://renderer.internal:8443/v1/",
        ),
        ("http://renderer.internal/v1", "http://renderer.internal/v1"),
        # urlparse refuses an unclosed IPv6 host.
        ("http://[::1/v1/", "(unparsable URL)"),
    ],
)
def test_the_renderer_url_is_redacted_for_logs(url: str, logged: str) -> None:
    assert _loggable_url(url) == logged


def test_echarts_requests_and_answers_keep_their_shape() -> None:
    node = {
        "widgetType": "echarts",
        "props": {"dataBinding": {"datasetId": 13}, "chartType": "bar"},
    }
    result, image, post = preview(
        node,
        answer(
            body={
                "png": "aGk=",
                **SIZE,
                "option": {"series": [{"type": "bar"}]},
                "warnings": ["Tooltip prints [object Object]"],
            }
        ),
    )

    assert post.call_args.args[0] == "http://renderer/render/echarts"
    assert set(sent(post)) == {
        "props",
        "rows",
        "coltypes",
        "fields",
        "theme",
        "scheme",
        "labelColors",
        "width",
        "height",
        "widgetType",
        "layers",
    }
    assert image == "aGk="
    assert result["option"] == {"series": [{"type": "bar"}]}
    assert result["warnings"] == ["Tooltip prints [object Object]"]
    assert result["image"] == "attached, 672x432 PNG"
    assert "checks" not in result


def test_an_extension_widget_type_is_addressed_by_its_full_id() -> None:
    node = {"widgetType": "extensions.acme.kpi.kpi", "props": {}}

    _, _, post = preview(node, answer(body={"png": "aGk=", **SIZE}))

    assert post.call_args.args[0] == "http://renderer/render/extensions.acme.kpi.kpi"
    assert sent(post)["rows"] == []


def test_what_a_renderer_reads_is_kept_to_its_shape_and_size() -> None:
    checks = [
        {"kind": "error", "message": "x" * 1000},
        {"kind": "made-up", "message": "dropped"},
        {"kind": "empty"},
        "not a check",
        *[{"kind": "busy", "message": f"busy {i}"} for i in range(30)],
    ]
    outline = "\n".join(f"- row: {i}" for i in range(450))

    result, _, _ = preview(
        TABLE,
        answer(body={"outline": outline, "checks": checks}),
        include_outline=True,
    )

    assert len(result["checks"]) == 20
    assert result["checks"][0] == {"kind": "error", "message": "x" * 300}
    assert result["checks"][1] == {"kind": "busy", "message": "busy 0"}
    lines = result["outline"].splitlines()
    assert len(lines) == 401
    assert lines[-1] == "# 50 more lines not shown"


def test_outline_and_checks_are_cut_to_their_size_in_the_response() -> None:
    # Escaped in the JSON response, each of these characters takes six bytes.
    line = "- cell: " + "表" * 100
    checks = [{"kind": "clipped", "message": "表" * 300}] * 20

    result, _, _ = preview(
        TABLE,
        answer(body={"outline": "\n".join([line] * 300), "checks": checks}),
        include_outline=True,
    )

    assert result["outline"].splitlines() == [line] * 32 + [
        "# 268 more lines not shown"
    ]
    assert result["checks"] == checks[:4]
    response = PreviewWidgetResponse.model_validate(result)
    assert get_response_size_bytes(response) < DEFAULT_MAX_RESPONSE_BYTES


def test_one_line_left_out_is_one_line() -> None:
    outline = "\n".join(f"- row: {i}" for i in range(401))

    result, _, _ = preview(
        TABLE, answer(body={"outline": outline, "checks": []}), include_outline=True
    )

    assert result["outline"].splitlines()[-1] == "# 1 more line not shown"


def test_an_image_is_attached_only_as_a_string_and_its_size_only_as_numbers() -> None:
    result, image, _ = preview(
        TABLE, answer(body={"png": "aGk=", "width": "wide", "height": {"px": 4}})
    )
    assert image == "aGk="
    assert result["image"] == "attached, PNG"

    result, _, _ = preview(
        TABLE, answer(body={"png": "aGk=", "width": True, "height": False})
    )
    assert result["image"] == "attached, PNG"

    result, image, _ = preview(TABLE, answer(body={"png": ["aGk="], **SIZE}))
    assert image is None
    assert "image" not in result


def test_an_outline_asked_for_without_a_renderer_says_why(app: SupersetApp) -> None:
    app.config["CANVAS_WIDGET_RENDERER_URL"] = None

    result, image, post = preview(TABLE, answer(), include_outline=True)

    post.assert_not_called()
    assert image is None
    assert result["warnings"] == [NO_RENDERER_MESSAGE]
    assert "rendered" not in result

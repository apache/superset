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


"""Tests for get_canvas_data."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from superset_core.canvas import StoredWidget

from superset.canvas.data import PlacementData
from superset.commands.canvas.exceptions import (
    CanvasDraftNotFoundError,
    CanvasForbiddenError,
    CanvasNotFoundError,
)
from superset.mcp_service.canvas.schemas import GetCanvasDataResponse
from superset.mcp_service.canvas.tool.canvas_draft_common import NOT_FOUND
from superset.mcp_service.canvas.tool.canvas_ops_common import UNREAD_REASON
from superset.mcp_service.canvas.tool.get_canvas_data import (
    _get_canvas_data_impl,
    MAX_LISTED,
    MAX_RESPONSE_BYTES,
)
from superset.utils import json

MODULE = "superset.mcp_service.canvas.tool.get_canvas_data"
BINDING = {"datasetId": 13, "metrics": ["revenue"]}


@pytest.fixture(autouse=True)
def base_url() -> Iterator[None]:
    with patch(
        "superset.mcp_service.canvas.tool.canvas_ops_common.get_superset_base_url",
        return_value="https://superset.example",
    ):
        yield


def _canvas() -> dict[str, Any]:
    chart = {"widgetType": "echarts", "props": {"dataBinding": BINDING}}
    return {
        "version": 1,
        "root": {"layout": {"columns": 24}, "children": ["intro", "tabs", "kpi"]},
        "nodes": {
            "intro": {"widgetType": "markdown", "props": {"markdown": "# Hi"}},
            "tabs": {"widgetType": "tabs", "props": {}, "children": ["inner"]},
            "inner": chart,
            "kpi": {"widgetId": "w1"},
        },
    }


def _run(
    query_error: Exception | None = None,
    definition: dict[str, Any] | None = None,
    **kwargs: Any,
) -> tuple[dict[str, Any], MagicMock]:
    resolver = MagicMock()
    resolver.widgets.return_value = {
        "w1": StoredWidget("echarts", 1, "KPI", {"dataBinding": BINDING})
    }
    rows = [{"revenue": float(i)} for i in range(5)]
    canvas = MagicMock(id=7, title="Sales", url="/canvas/sales/")
    args: dict[str, Any] = {
        "canvas_id": 7,
        "draft_token": None,
        "placement_ids": None,
        "max_rows": 50,
        "max_widgets": 20,
        "runtime_filters": None,
        **kwargs,
    }
    with (
        patch(f"{MODULE}.CanvasDAO") as dao,
        patch(f"{MODULE}.get_widget_resolver", return_value=resolver),
        patch(f"{MODULE}.render_context", return_value={"titles": {"kpi": "KPI"}}),
        patch(
            f"{MODULE}.run_binding",
            return_value=PlacementData(rows, None, None),
            side_effect=query_error,
        ) as run,
    ):
        dao.find_by_id_or_uuid.return_value = canvas
        dao.load.return_value = definition or _canvas()
        return _get_canvas_data_impl(**args), run


def test_returns_data_for_every_bound_placement_in_layout_order() -> None:
    result, run = _run()

    assert result["url"] == "https://superset.example/canvas/sales/"
    assert [w["placement_id"] for w in result["widgets"]] == ["inner", "kpi"]
    kpi = result["widgets"][1]
    assert kpi["title"] == "KPI"
    assert kpi["row_count"] == 5
    assert kpi["columns"] == ["revenue"]
    assert run.call_count == 2


def test_lists_extension_widgets_it_cannot_read() -> None:
    definition = _canvas()
    definition["root"]["children"].append("ext")
    definition["nodes"]["ext"] = {
        "widgetType": "extensions.acme.kpis.board",
        "props": {"bindings": [{"datasetId": 3}]},
    }

    result, _ = _run(definition=definition)

    assert result["unread"] == [
        {
            "placement_id": "ext",
            "widget_type": "extensions.acme.kpis.board",
            "reason": UNREAD_REASON,
        }
    ]
    assert "unread" not in _run()[0]


def test_a_widget_type_unavailable_to_the_caller_is_left_out() -> None:
    from superset.widgets.registry import registry

    definition = _canvas()
    definition["root"]["children"].append("ext")
    definition["nodes"]["ext"] = {"widgetType": "markdown", "props": {}}

    with patch.object(registry["echarts"], "is_available", return_value=False):
        result, run = _run(definition=definition)

    # Neither read nor listed as unread: the caller learns nothing of them.
    assert result["widgets"] == []
    assert "unread" not in result
    run.assert_not_called()


def test_a_widget_type_the_host_doesnt_know_isnt_run() -> None:
    definition = _canvas()
    definition["root"]["children"].append("ext")
    definition["nodes"]["ext"] = {
        "widgetType": "extensions.acme.kpis.board",
        "props": {"dataBinding": BINDING},
    }

    result, run = _run(definition=definition)

    # What an uninstalled type stored was never checked by this host.
    assert [w["placement_id"] for w in result["widgets"]] == ["inner", "kpi"]
    assert run.call_count == 2


def test_a_canvas_full_of_unread_widgets_stays_within_the_size_budget() -> None:
    definition = _canvas()
    for index in range(400):
        node_id = f"extension-widget-number-{index}"
        definition["root"]["children"].append(node_id)
        definition["nodes"][node_id] = {
            "widgetType": "extensions.acme.kpis.board",
            "props": {},
        }

    result, _ = _run(definition=definition)

    assert len(result["unread"]) == MAX_LISTED
    assert result["unread_count"] == 400
    assert len(json.dumps(result)) < MAX_RESPONSE_BYTES


def test_caps_rows_and_widgets() -> None:
    result, run = _run(max_rows=2, max_widgets=1)

    only = result["widgets"][0]
    assert len(only["rows"]) == 2
    assert only["truncated"] is True
    assert result["skipped"] == ["kpi"]
    assert result["skipped_count"] == 1
    assert run.call_count == 1


def test_limits_to_the_placements_asked_for() -> None:
    result, _ = _run(placement_ids=["kpi"])

    assert [w["placement_id"] for w in result["widgets"]] == ["kpi"]


def test_reports_unknown_placements() -> None:
    result, run = _run(placement_ids=["nope"])

    assert "nope" in result["error"]
    run.assert_not_called()


@pytest.mark.parametrize("view_query", [True, False])
def test_a_failing_query_is_reported_per_widget(view_query: bool) -> None:
    # Unexpected driver errors stay generic even with permission to view SQL.
    with patch(
        "superset.mcp_service.canvas.tool.canvas_ops_common.can_view_query",
        return_value=view_query,
    ):
        result, _ = _run(query_error=ValueError("boom"))

    assert all(
        w["error"]
        == (
            "The widget's query failed: An error occurred while fetching the data."
            if view_query
            else "The widget's query failed."
        )
        for w in result["widgets"]
    )

    assert all(w["error_type"] == "QueryError" for w in result["widgets"])
    assert all("rows" not in w for w in result["widgets"])


def test_rows_are_trimmed_to_fit_the_response_budget() -> None:
    from superset.mcp_service.canvas.tool.get_canvas_data import _fit

    entries = [
        {"placement_id": "big", "rows": [{"v": "x" * 100}] * 100},
        {"placement_id": "small", "rows": [{"v": 1}] * 3},
    ]
    result = {"widgets": entries}

    _fit(result, 2_000)

    assert len(json.dumps(result)) <= 2_000
    assert entries[0]["truncated"] is True
    assert entries[1]["rows"] == [{"v": 1}] * 3
    assert "truncated" not in entries[1]


def test_a_long_skipped_list_is_capped_so_full_rows_still_fit() -> None:
    """Rows that fill the whole budget plus a thousand skipped ids: the list is
    capped and counted rather than wiping the rows and still going over."""
    from superset.mcp_service.canvas.tool.get_canvas_data import _fit

    result: dict[str, Any] = {
        "widgets": [{"placement_id": "big", "rows": [{"v": "x" * 100}] * 400}],
        "skipped": [f"placement-{i}" for i in range(1000)],
        "skipped_count": 1000,
    }

    _fit(result, MAX_RESPONSE_BYTES)

    assert len(json.dumps(result)) <= MAX_RESPONSE_BYTES
    assert len(result["skipped"]) == MAX_LISTED
    assert result["skipped_count"] == 1000
    assert result["widgets"][0]["rows"]


def test_entries_too_heavy_without_rows_are_dropped_into_skipped() -> None:
    """Columns and errors are not rows; once the rows are gone, an entry that
    still does not fit is dropped and reported as skipped, not sent over."""
    from superset.mcp_service.canvas.tool.get_canvas_data import _fit

    result: dict[str, Any] = {
        "widgets": [
            {"placement_id": f"w{i}", "error": "e" * 3_000, "rows": []}
            for i in range(10)
        ],
        "skipped": ["later"],
        "skipped_count": 1,
    }

    _fit(result, 10_000)

    assert len(json.dumps(result)) <= 10_000
    kept = [entry["placement_id"] for entry in result["widgets"]]
    assert kept == ["w0", "w1", "w2"]
    assert result["skipped"] == ["w3", "w4", "w5", "w6", "w7", "w8", "w9", "later"]
    assert result["skipped_count"] == 8


@pytest.mark.parametrize(
    "refusal,error",
    [
        (CanvasDraftNotFoundError(), NOT_FOUND),
        (CanvasNotFoundError(), "Canvas not found, or no access to it"),
        (CanvasForbiddenError(), "Only the canvas' editors can draft changes to it"),
    ],
    ids=["missing_draft", "deleted_canvas", "lost_editorship"],
)
def test_an_unusable_draft_token_reads_nothing(refusal: Exception, error: str) -> None:
    """Only a missing draft is told to start a new one: a new draft of a
    deleted canvas, or of one the caller can no longer edit, fails too."""
    unusable = "token-load-draft-refuses"
    with patch(f"{MODULE}.load_draft", side_effect=refusal):
        result, run = _run(draft_token=unusable)

    assert result == {"error": error}
    assert GetCanvasDataResponse.model_validate(result).model_dump() == {
        "widgets": [],
        **result,
    }
    run.assert_not_called()


def test_a_draft_reads_only_the_canvas_it_belongs_to() -> None:
    draft = MagicMock()
    draft.canvas.id, draft.canvas.uuid = 8, "uuid-of-canvas-8"
    elsewhere = "draft-of-canvas-8"
    with patch(f"{MODULE}.load_draft", return_value=draft):
        result, run = _run(draft_token=elsewhere)

    # The draft still works, so the answer names its canvas instead of
    # saying the token can't be used.
    assert set(result) == {"error"}
    assert result["error"] != NOT_FOUND
    assert "canvas_id 8" in result["error"]
    run.assert_not_called()

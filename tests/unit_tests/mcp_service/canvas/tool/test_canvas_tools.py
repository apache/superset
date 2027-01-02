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

"""Tests for the canvas MCP tools."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from superset.app import SupersetApp
from superset.canvas.data import PlacementData
from superset.mcp_service.canvas.tool.get_canvas import _get_canvas_impl
from superset.models.canvas import Canvas
from superset.utils import json

DAO = "superset.mcp_service.canvas.tool.get_canvas.CanvasDAO"
BASE_URL = "https://workspace.example/prefix"


@pytest.fixture(autouse=True)
def workspace_url(app: SupersetApp) -> None:
    app.config["WEBDRIVER_BASEURL_USER_FRIENDLY"] = f"{BASE_URL}/"


def test_get_canvas_is_lean_unless_resolution_is_asked_for() -> None:
    canvas = MagicMock(id=1, title="Sales", url="/canvas/1/", revision=2)
    definition = {
        "version": 1,
        "root": {"layout": {"columns": 24}, "children": []},
        "nodes": {},
    }
    with patch(DAO) as dao:
        dao.find_by_id_or_uuid.return_value = canvas
        dao.load.return_value = definition
        lean = _get_canvas_impl(1, include_resolved=False)
        full = _get_canvas_impl(1, include_resolved=True)

    assert set(lean) == {"id", "title", "url", "revision", "definition"}
    assert {"placements", "filterScopes", "widgetTypes"} <= set(full)


def test_get_canvas_hides_missing_or_inaccessible_canvases() -> None:
    with patch(DAO) as dao:
        dao.find_by_id_or_uuid.return_value = None
        assert _get_canvas_impl(9, include_resolved=False) == {
            "error": "Canvas 9 not found, or no access to it",
            "error_type": "CanvasNotFoundError",
        }


CREATE = "superset.mcp_service.canvas.tool.create_canvas"
UPDATE = "superset.mcp_service.canvas.tool.update_canvas"


def test_list_canvases_returns_summaries() -> None:
    from superset.mcp_service.canvas.tool.list_canvases import _list_canvases_impl

    canvas = MagicMock(
        id=1,
        title="Sales",
        slug="sales",
        url="/canvas/sales/",
        revision=3,
        description=None,
        changed_on=None,
    )
    with patch("superset.mcp_service.canvas.tool.list_canvases.CanvasDAO") as dao:
        dao.list.return_value = ([canvas], 1)
        result = _list_canvases_impl("sal", page=1, page_size=500)

    assert dao.list.call_args.kwargs["search"] == "sal"
    assert dao.list.call_args.kwargs["page"] == 0
    assert dao.list.call_args.kwargs["page_size"] == 100
    assert result["count"] == 1
    assert result["canvases"][0]["url"] == f"{BASE_URL}/canvas/sales/"


def test_create_canvas_puts_initial_ops_in_a_draft() -> None:
    from superset.mcp_service.canvas.tool.create_canvas import _create_canvas_impl

    canvas = MagicMock(id=5, url="/canvas/demo/", revision=0)
    draft = MagicMock(token="tok", revision=0)  # noqa: S106
    with (
        patch(f"{CREATE}.CreateCanvasCommand") as create,
        patch(f"{CREATE}.CreateCanvasDraftCommand") as create_draft,
        patch(f"{CREATE}._apply_canvas_draft_ops_impl") as apply,
        patch(f"{CREATE}.draft_url", return_value=f"{BASE_URL}/canvas/demo/#draft=tok"),
    ):
        create.return_value.run.return_value = canvas
        create_draft.return_value.run.return_value = draft
        apply.return_value = {
            "draft_revision": 1,
            "ops": [{"op": "add", "id": "intro"}],
            "placements": {},
        }
        result = _create_canvas_impl("Demo", "demo", None, [{"op": "add"}])

    assert create.call_args.args[0] == {"title": "Demo", "slug": "demo"}
    create_draft.assert_called_once_with(5)
    apply.assert_called_once_with("tok", 0, [{"op": "add"}])
    assert result == {
        "id": 5,
        "url": f"{BASE_URL}/canvas/demo/",
        "revision": 0,
        "token": "tok",
        "draft_url": f"{BASE_URL}/canvas/demo/#draft=tok",
        "draft_revision": 1,
        "ops": [{"op": "add", "id": "intro"}],
    }


def test_create_canvas_rolls_back_when_initial_ops_fail() -> None:
    from superset.mcp_service.canvas.tool.create_canvas import _create_canvas_impl

    with (
        patch(f"{CREATE}.CreateCanvasCommand") as create,
        patch(f"{CREATE}.DeleteCanvasCommand") as delete,
        patch(f"{CREATE}.CreateCanvasDraftCommand") as create_draft,
        patch(f"{CREATE}.DeleteCanvasDraftCommand") as delete_draft,
        patch(f"{CREATE}._apply_canvas_draft_ops_impl") as apply,
    ):
        create.return_value.run.return_value = MagicMock(id=5, revision=0)
        create_draft.return_value.run.return_value = MagicMock(token="tok", revision=0)  # noqa: S106
        apply.return_value = {"error": "Invalid operations", "operation": 0}
        result = _create_canvas_impl("Demo", None, None, [{"op": "add"}])

    delete_draft.assert_called_once_with("tok")
    delete.assert_called_once_with([5])
    assert result == {"error": "Invalid operations", "operation": 0}


def test_create_canvas_reports_invalid_metadata() -> None:
    from superset.mcp_service.canvas.tool.create_canvas import _create_canvas_impl

    with patch(f"{CREATE}.CreateCanvasCommand") as create:
        result = _create_canvas_impl("", None, None, None)

    create.assert_not_called()
    assert result["error"] == "Invalid canvas"


def test_update_canvas_changes_only_given_fields() -> None:
    from superset.mcp_service.canvas.tool.update_canvas import _update_canvas_impl

    with (
        patch(f"{UPDATE}.CanvasDAO") as dao,
        patch(f"{UPDATE}.UpdateCanvasCommand") as update,
    ):
        dao.find_by_id_or_uuid.return_value = MagicMock(id=5)
        update.return_value.run.return_value = MagicMock(
            id=5, url="/canvas/5/", revision=4
        )
        result = _update_canvas_impl("5", {"title": "Renamed"})

    update.assert_called_once_with(5, {"title": "Renamed"})
    assert result == {"id": 5, "url": f"{BASE_URL}/canvas/5/", "revision": 4}


def test_update_canvas_needs_editorship() -> None:
    from superset.commands.canvas.exceptions import CanvasForbiddenError
    from superset.mcp_service.canvas.tool.update_canvas import _update_canvas_impl

    with (
        patch(f"{UPDATE}.CanvasDAO") as dao,
        patch(f"{UPDATE}.UpdateCanvasCommand") as update,
    ):
        dao.find_by_id_or_uuid.return_value = MagicMock(id=5)
        update.return_value.run.side_effect = CanvasForbiddenError()
        result = _update_canvas_impl("5", {"title": "Renamed"})

    assert "editors" in result["error"]
    assert result["error_type"] == "CanvasForbiddenError"


PREVIEW = "superset.mcp_service.canvas.tool.preview_widget"


def _writable() -> Any:
    """
    A draft payload reports whether the caller may write canvases, which reads
    the security context. These tests call the tool implementations directly,
    with no request behind them, so there is none to read.
    """
    return patch("superset.commands.canvas.draft.security_manager")


REVENUE = {"expressionType": "SQL", "sqlExpression": "SUM(sales)", "label": "revenue"}


def _preview_canvas(node: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": 1,
        "root": {"layout": {"columns": 24}, "children": ["chart"]},
        "nodes": {"chart": {**node, "layout": {"colSpan": 12, "rowSpan": 8}}},
    }


def test_preview_query_matches_the_canvas_request() -> None:
    from superset.canvas.data import query_context_payload

    payload = query_context_payload(
        {
            "datasetId": 13,
            "metrics": [REVENUE],
            "dimensions": ["country"],
            "filters": [
                {"sql": "territory IS NOT NULL"},
                {"column": "deal_size", "op": "IN", "value": ["Large"]},
            ],
            "orderBy": [{"field": "revenue", "descending": True}],
            "rowLimit": 5,
        }
    )

    query = payload["queries"][0]
    assert payload["datasource"] == {"id": 13, "type": "table"}
    assert query["columns"] == ["country"]
    assert query["filters"] == [{"col": "deal_size", "op": "IN", "val": ["Large"]}]
    assert query["extras"] == {"where": "(territory IS NOT NULL)"}
    assert query["orderby"] == [[REVENUE, False]]
    assert query["row_limit"] == 5


def test_preview_without_a_renderer_returns_rows_only() -> None:
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    node = {
        "widgetType": "echarts",
        "props": {"dataBinding": {"datasetId": 13, "metrics": [REVENUE]}},
    }
    rows = [{"revenue": float(i)} for i in range(12)]
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.run_binding", return_value=PlacementData(rows, None, None)),
        patch(f"{PREVIEW}.current_app") as app,
        patch(f"{PREVIEW}._render") as render,
    ):
        dao.load.return_value = _preview_canvas(node)
        app.config = {"CANVAS_WIDGET_RENDERER_URL": None}
        result, image = _preview_widget_impl(1, "chart", dark=False)

    render.assert_not_called()
    assert image is None
    assert result["row_count"] == 12
    assert len(result["sample_rows"]) == 10
    assert result["columns"] == ["revenue"]


def test_preview_warns_about_an_option_with_nothing_to_draw() -> None:
    """Without a renderer the agent can't see empty axes, so say so."""
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    def preview(props: dict[str, Any]) -> list[str]:
        node = {"widgetType": "echarts", "props": props}
        with (
            patch(f"{PREVIEW}.CanvasDAO") as dao,
            patch(
                f"{PREVIEW}.run_binding",
                return_value=PlacementData([{"x": 1}], None, None),
            ),
            patch(f"{PREVIEW}.current_app") as app,
        ):
            dao.load.return_value = _preview_canvas(node)
            app.config = {"CANVAS_WIDGET_RENDERER_URL": None}
            result, _ = _preview_widget_impl(1, "chart", dark=False)
        return result.get("warnings", [])

    binding = {"datasetId": 13, "metrics": [REVENUE]}
    assert any(
        "no series" in warning
        for warning in preview({"dataBinding": binding, "echartsOptions": {}})
    )
    assert preview({"dataBinding": binding, "chartType": "line"}) == []
    assert (
        preview(
            {
                "dataBinding": binding,
                "echartsOptions": {"series": [{"type": "bar"}]},
            }
        )
        == []
    )


def test_preview_refuses_an_option_holding_a_javascript_function() -> None:
    """Stored before the check existed, it would be drawn as text on the page."""
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    node = {
        "widgetType": "echarts",
        "props": {
            "dataBinding": {"datasetId": 13, "metrics": [REVENUE]},
            "echartsOptions": {
                "series": [{"type": "bar"}],
                "tooltip": {"formatter": "function (p) { return p.value; }"},
            },
        },
    }
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.run_binding") as run_binding,
    ):
        dao.load.return_value = _preview_canvas(node)
        result, image = _preview_widget_impl(1, "chart", dark=False)

    assert image is None
    assert result["error_type"] == "WidgetContentError"
    assert (
        "echartsOptions.tooltip.formatter is a JavaScript function" in result["error"]
    )
    assert "$template" in result["error"]
    run_binding.assert_not_called()


def test_preview_reads_the_widget_a_placement_holds() -> None:
    from superset_core.canvas import StoredWidget

    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    binding = {"datasetId": 13, "metrics": [REVENUE]}
    resolver = MagicMock()
    resolver.widgets.return_value = {
        "w1": StoredWidget("echarts", 1, "Revenue", {"dataBinding": binding})
    }
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.get_widget_resolver", return_value=resolver),
        patch(
            f"{PREVIEW}.run_binding", return_value=PlacementData([], None, None)
        ) as run,
        patch(f"{PREVIEW}.current_app") as app,
    ):
        dao.load.return_value = _preview_canvas({"widgetId": "w1"})
        app.config = {"CANVAS_WIDGET_RENDERER_URL": None}
        result, _ = _preview_widget_impl(1, "chart", dark=False)

    assert result["widget_type"] == "echarts"
    assert run.call_args.args[0] == binding


def test_preview_merges_renderer_warnings_and_image() -> None:
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    node = {
        "widgetType": "echarts",
        "props": {
            "dataBinding": {"datasetId": 13, "metrics": [REVENUE]},
            "chartType": "bar",
        },
    }
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.run_binding", return_value=PlacementData([], None, None)),
        patch(f"{PREVIEW}.current_app") as app,
        patch(f"{PREVIEW}._render") as render,
    ):
        dao.load.return_value = _preview_canvas(node)
        app.config = {"CANVAS_WIDGET_RENDERER_URL": "http://renderer"}
        render.return_value = {
            "png": "aGk=",
            "width": 672,
            "height": 600,
            "option": {"series": []},
            "warnings": ["Tooltip prints [object Object]"],
        }
        result, image = _preview_widget_impl(1, "chart", dark=True)

    assert image == "aGk="
    assert result["rendered"] is True
    assert result["warnings"] == [
        "The widget's query returned no rows",
        "Tooltip prints [object Object]",
    ]
    assert result["image"] == "attached, 672x600 PNG"
    assert result["option"] == {"series": []}


@pytest.mark.parametrize("unavailable", [True, False])
def test_preview_refuses_a_widget_type_that_isnt_available(unavailable: bool) -> None:
    from superset.mcp_service.canvas.schemas import PreviewWidgetResponse
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl
    from superset.widgets.registry import registry

    # Turned off for the caller, or an uninstalled extension's.
    widget_type = "echarts" if unavailable else "extensions.acme.kpis.board"
    node = {
        "widgetType": widget_type,
        "props": {"dataBinding": {"datasetId": 13, "metrics": [REVENUE]}},
    }
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.run_binding") as run,
        patch.object(registry["echarts"], "is_available", return_value=False),
    ):
        dao.load.return_value = _preview_canvas(node)
        result, image = _preview_widget_impl(1, "chart", dark=False)

    assert image is None
    # As the tool answers it: through its response schema, whose error types
    # must admit the refusal for the caller to get it at all.
    response = PreviewWidgetResponse.model_validate(result)
    assert response.error_type == "WidgetTypeUnavailableError"
    # The caller learns nothing of the type.
    assert response.widget_type is None
    assert widget_type not in response.model_dump_json()
    run.assert_not_called()


def test_preview_reports_unknown_placements() -> None:
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    with patch(f"{PREVIEW}.CanvasDAO") as dao:
        dao.load.return_value = _preview_canvas({"widgetType": "markdown"})
        result, _ = _preview_widget_impl(1, "nope", dark=False)

    assert "No placement" in result["error"]


def test_create_canvas_draft_returns_a_token_and_a_fragment_url() -> None:
    from superset.commands.canvas.draft import CanvasDraft
    from superset.mcp_service.canvas.tool.create_canvas_draft import (
        _create_canvas_draft_impl,
    )

    draft = CanvasDraft(
        token="tok",  # noqa: S106
        owner_id=1,
        canvas=Canvas(id=7, slug="sales"),
        base_revision=3,
        revision=0,
        definition={"version": 1, "root": {}, "nodes": {}},
    )
    with (
        _writable(),
        patch(
            "superset.mcp_service.canvas.tool.create_canvas_draft."
            "CreateCanvasDraftCommand"
        ) as command,
    ):
        command.return_value.run.return_value = draft
        result = _create_canvas_draft_impl(7)

    assert result["token"] == "tok"  # noqa: S105
    assert result["url"] == f"{BASE_URL}/canvas/sales/#draft=tok"
    assert (result["base_revision"], result["revision"]) == (3, 0)


def test_create_canvas_draft_says_when_it_resumed_and_what_a_rebase_dropped() -> None:
    from superset.commands.canvas.draft import CanvasDraft
    from superset.mcp_service.canvas.schemas import CanvasDraftResponse
    from superset.mcp_service.canvas.tool.create_canvas_draft import (
        _create_canvas_draft_impl,
    )

    dropped = [{"op": "place", "nodeId": "b", "title": None, "reason": "gone"}]
    draft = CanvasDraft(
        token="tok",  # noqa: S106
        owner_id=1,
        canvas=Canvas(id=7, slug="sales"),
        base_revision=4,
        revision=3,
        definition={"version": 1, "root": {}, "nodes": {}},
        resumed=True,
        dropped=dropped,
    )
    with (
        _writable(),
        patch(
            "superset.mcp_service.canvas.tool.create_canvas_draft."
            "CreateCanvasDraftCommand"
        ) as command,
    ):
        command.return_value.run.return_value = draft
        result = _create_canvas_draft_impl(7)

    assert (result["resumed"], result["dropped"]) == (True, dropped)
    response = CanvasDraftResponse.model_validate(result).model_dump()
    assert (response["resumed"], response["dropped"]) == (True, dropped)


def test_draft_errors_come_back_as_data() -> None:
    from superset.commands.canvas.exceptions import (
        CanvasDraftNotFoundError,
        DraftConflictError,
    )
    from superset.mcp_service.canvas.tool.commit_canvas_draft import (
        _commit_canvas_draft_impl,
    )

    module = "superset.mcp_service.canvas.tool.commit_canvas_draft"
    with patch(f"{module}.load_draft", side_effect=CanvasDraftNotFoundError()):
        assert "not found" in _commit_canvas_draft_impl("tok", 1)["error"]

    with (
        patch(f"{module}.load_draft"),
        patch(f"{module}.CommitCanvasDraftCommand") as command,
    ):
        command.return_value.run.side_effect = DraftConflictError(
            5, canvas_changed=True, draft_revision=1, current_canvas_revision=5
        )
        result = _commit_canvas_draft_impl("tok", 1)

    assert result["canvas_changed"] is True
    assert result["revision"] == result["current_canvas_revision"] == 5
    assert result["draft_revision"] == 1
    assert all(key.islower() for key in result)


def test_preview_returns_the_query_to_users_who_can_view_queries() -> None:
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    node = {
        "widgetType": "metric-tile",
        "props": {"dataBinding": {"datasetId": 13, "metrics": [REVENUE]}},
    }
    data = PlacementData([{"revenue": 1.0}], "SELECT SUM(price) FROM sales", "sql")
    for allowed, expected in ((True, data.query), (False, None)):
        with (
            patch(f"{PREVIEW}.CanvasDAO") as dao,
            patch(f"{PREVIEW}.run_binding", return_value=data),
            # A LocalProxy would otherwise be patched with an AsyncMock.
            patch(
                "superset.mcp_service.canvas.tool.canvas_ops_common.security_manager",
                new_callable=MagicMock,
            ) as security,
        ):
            dao.load.return_value = _preview_canvas(node)
            security.can_access.return_value = allowed
            result, _ = _preview_widget_impl(1, "chart", dark=False)

        security.can_access.assert_called_with("can_view_query", "Dashboard")
        assert result.get("query") == expected


def test_preview_says_when_the_renderer_failed() -> None:
    import requests

    from superset.mcp_service.canvas.tool.preview_widget import (
        _preview_widget_impl,
        RENDERER_FAILED_REASON,
    )

    node = {
        "widgetType": "echarts",
        "props": {
            "dataBinding": {"datasetId": 13, "metrics": [REVENUE]},
            "chartType": "bar",
        },
    }
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.run_binding", return_value=PlacementData([{}], None, None)),
        patch(f"{PREVIEW}.current_app") as app,
        patch(f"{PREVIEW}._render", side_effect=requests.ConnectionError("refused")),
    ):
        dao.load.return_value = _preview_canvas(node)
        app.config = {"CANVAS_WIDGET_RENDERER_URL": "http://renderer"}
        result, image = _preview_widget_impl(1, "chart", dark=False)

    assert image is None
    assert result["rendered"] is False
    assert result["not_rendered_reason"] == RENDERER_FAILED_REASON
    assert "error_type" not in result
    assert "error" not in result


DRAFT_TOOL = "superset.mcp_service.canvas.tool.apply_canvas_draft_ops"


def test_apply_draft_ops_returns_placements_and_what_got_pushed() -> None:
    from superset.commands.canvas.draft import CanvasDraft
    from superset.mcp_service.canvas.tool.apply_canvas_draft_ops import (
        _apply_canvas_draft_ops_impl,
    )

    draft = CanvasDraft(
        token="tok",  # noqa: S106
        owner_id=1,
        canvas=Canvas(id=7, slug="sales"),
        base_revision=3,
        revision=1,
        definition={},
    )
    a = {"col": 1, "row": 1, "colSpan": 12, "rowSpan": 4}
    b = {"col": 13, "row": 1, "colSpan": 12, "rowSpan": 4}
    pushed = {**b, "row": 5}
    with (
        _writable(),
        patch(f"{DRAFT_TOOL}.load_draft"),
        patch(f"{DRAFT_TOOL}.ApplyCanvasDraftOperationsCommand") as command,
        patch(
            f"{DRAFT_TOOL}.render_context",
            side_effect=[
                {"placements": {"a": a, "b": b}, "gridColumns": {}},
                {
                    "placements": {"a": {**a, "colSpan": 24}, "b": pushed},
                    "gridColumns": {},
                },
            ],
        ),
    ):
        command.return_value.run.return_value = (
            draft,
            [{"op": "place", "id": "a", "layout": {**a, "colSpan": 24}}],
        )
        result = _apply_canvas_draft_ops_impl(
            "tok", 0, [{"op": "place", "id": "a", "layout": {**a, "colSpan": 24}}]
        )

    assert result["displaced"] == ["b"]
    assert result["placements"]["b"] == pushed
    assert result["revision"] == 1


def test_apply_draft_ops_echoes_ids_but_not_props() -> None:
    from superset.commands.canvas.draft import CanvasDraft
    from superset.mcp_service.canvas.tool.apply_canvas_draft_ops import (
        _apply_canvas_draft_ops_impl,
    )

    draft = CanvasDraft(
        token="tok",  # noqa: S106
        owner_id=1,
        canvas=Canvas(id=7, slug="sales"),
        base_revision=3,
        revision=1,
        definition={},
    )
    op = {"op": "add", "widgetType": "markdown", "props": {"content": "Hi"}}
    with (
        _writable(),
        patch(f"{DRAFT_TOOL}.load_draft"),
        patch(f"{DRAFT_TOOL}.ApplyCanvasDraftOperationsCommand") as command,
        patch(
            f"{DRAFT_TOOL}.render_context",
            return_value={"placements": {}, "gridColumns": {}},
        ),
    ):
        command.return_value.run.return_value = (draft, [{**op, "id": "markdown"}])
        result = _apply_canvas_draft_ops_impl("tok", 0, [op])

    assert result["ops"] == [{"op": "add", "widgetType": "markdown", "id": "markdown"}]


def test_commit_returns_the_canvas_url_and_revision() -> None:
    from superset.mcp_service.canvas.tool.commit_canvas_draft import (
        _commit_canvas_draft_impl,
    )

    module = "superset.mcp_service.canvas.tool.commit_canvas_draft"
    with (
        patch(f"{module}.load_draft") as load,
        patch(f"{module}.CommitCanvasDraftCommand") as command,
        patch(f"{module}.CanvasDAO") as dao,
    ):
        load.return_value.canvas_id = 7
        load.return_value.base_revision = 3
        command.return_value.run.return_value = MagicMock(revision=9)
        # A later published write must not replace the commit's own revision.
        dao.find_by_id.return_value = MagicMock(url="/canvas/sales/", revision=10)
        result = _commit_canvas_draft_impl("tok", 1)

    assert result == {
        "canvas_id": 7,
        "url": f"{BASE_URL}/canvas/sales/",
        "canvas_revision": 9,
    }


def test_responses_leave_out_empty_fields() -> None:
    from superset.mcp_service.canvas.schemas import CanvasDraftResponse

    response = CanvasDraftResponse.model_validate({"canvas_id": 7, "revision": 2})

    assert response.model_dump() == {"canvas_id": 7, "revision": 2}


@pytest.mark.parametrize("slug", [None, "sales"])
def test_canvas_urls_follow_each_workspace_without_losing_prefixes(
    app: SupersetApp, slug: str | None
) -> None:
    from superset.mcp_service.canvas.tool.canvas_ops_common import absolute_url
    from superset.models.canvas import Canvas

    canvas = Canvas(id=7, slug=slug)
    for base in ("https://first.example/", "https://second.example/superset/"):
        app.config["WEBDRIVER_BASEURL_USER_FRIENDLY"] = base
        expected = f"{base.rstrip('/')}/canvas/{slug or 7}/"
        assert absolute_url(canvas.url) == expected
        assert (
            absolute_url(f"{canvas.url}#draft=draft-token")
            == f"{expected}#draft=draft-token"
        )
        assert canvas.url == f"/canvas/{slug or 7}/"


def test_preview_resolves_the_drafts_authorized_canvas_once() -> None:
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl
    from superset.models.canvas import Canvas

    draft = MagicMock(canvas=Canvas(id=7, slug="authorized"), token="tok")  # noqa: S106
    draft.definition = _preview_canvas({"widgetId": "saved"})
    draft.resolver.return_value.widgets.return_value = {
        "saved": MagicMock(widget_type="markdown", props={}, schema_version=1)
    }
    with (
        patch(f"{PREVIEW}.load_draft", return_value=draft) as load,
        patch(f"{PREVIEW}.CanvasDAO") as dao,
    ):
        result, image = _preview_widget_impl(7, "chart", False, "tok")
        elsewhere, _ = _preview_widget_impl(999, "chart", False, "tok")

    load.assert_called_with("tok")
    dao.find_by_id.assert_not_called()
    dao.find_by_id_or_uuid.assert_not_called()
    assert result["canvas_id"] == 7
    assert result["url"] == f"{BASE_URL}/canvas/authorized/#draft=tok"
    assert image is None
    # A token reads only the canvas it belongs to; naming another refuses and
    # names the canvas to call again with.
    assert elsewhere["error_type"] == "ValidationError"
    assert "canvas_id 7" in elsewhere["error"]


@pytest.mark.parametrize(
    "exception_name,error_type",
    [
        ("CanvasDraftNotFoundError", "DraftUnavailable"),
        ("CanvasNotFoundError", "CanvasNotFoundError"),
        ("CanvasForbiddenError", "CanvasForbiddenError"),
    ],
)
def test_preview_unavailable_drafts_never_return_canvas_identity(
    exception_name: str, error_type: str
) -> None:
    from superset.commands.canvas import exceptions
    from superset.mcp_service.canvas.schemas import PreviewWidgetResponse
    from superset.mcp_service.canvas.tool.canvas_draft_common import (
        error_result,
        NOT_FOUND,
    )
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    refusal = getattr(exceptions, exception_name)()
    with patch(f"{PREVIEW}.load_draft", side_effect=refusal):
        result, image = _preview_widget_impl(999, "chart", False, "unknown")
    # The answer the draft tools give, so a deleted canvas or lost edit access
    # isn't told a new draft would work.
    assert result == error_result(refusal)
    assert result["error_type"] == error_type
    assert (result["error"] == NOT_FOUND) == (error_type == "DraftUnavailable")
    assert PreviewWidgetResponse.model_validate(result).model_dump() == {
        "warnings": [],
        **result,
    }
    assert image is None


@pytest.mark.parametrize(
    "failure,expected",
    [
        ("missing_canvas", "CanvasNotFoundError"),
        ("missing_placement", "CanvasPlacementNotFoundError"),
        ("missing_widget", "WidgetNotFoundError"),
        ("query", "QueryError"),
        ("renderer", "RendererError"),
    ],
)
def test_preview_failures_survive_the_response_schema(
    failure: str, expected: str
) -> None:
    from superset.mcp_service.canvas.schemas import PreviewWidgetResponse
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl
    from superset.models.canvas import Canvas

    node = {"widgetType": "echarts", "props": {"dataBinding": {"datasetId": 13}}}
    if failure == "missing_widget":
        node = {"widgetId": "missing"}
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.get_widget_resolver") as resolver,
        patch(
            f"{PREVIEW}.run_binding", return_value=PlacementData([], None, None)
        ) as query,
        patch(f"{PREVIEW}.current_app") as app,
        patch(f"{PREVIEW}._render", return_value={"error": "Invalid chart"}),
        patch(
            "superset.mcp_service.canvas.tool.canvas_ops_common.can_view_query",
            return_value=False,
        ),
    ):
        dao.find_by_id_or_uuid.return_value = (
            None if failure == "missing_canvas" else Canvas(id=7, slug="sales")
        )
        dao.load.return_value = _preview_canvas(node)
        resolver.return_value.widgets.return_value = {}
        app.config = {"CANVAS_WIDGET_RENDERER_URL": "http://renderer"}
        if failure == "query":
            query.side_effect = ValueError("Invalid query")
        result, _ = _preview_widget_impl(
            7, "absent" if failure == "missing_placement" else "chart", False
        )
    payload = PreviewWidgetResponse.model_validate(result).model_dump()
    assert payload["error_type"] == expected
    if failure == "missing_canvas":
        assert "url" not in payload
        assert "canvas_id" not in payload
    else:
        assert payload["url"] == f"{BASE_URL}/canvas/sales/"


def test_discard_returns_published_canvas_url_only_after_authorized_load() -> None:
    from superset.commands.canvas.exceptions import CanvasDraftNotFoundError
    from superset.mcp_service.canvas.tool.delete_canvas_draft import (
        _delete_canvas_draft_impl,
    )
    from superset.models.canvas import Canvas

    module = "superset.mcp_service.canvas.tool.delete_canvas_draft"
    with patch(f"{module}.DeleteCanvasDraftCommand") as command:
        command.return_value.run.return_value = MagicMock(
            canvas_id=7, canvas=Canvas(id=7, slug="sales")
        )
        assert _delete_canvas_draft_impl("tok") == {
            "canvas_id": 7,
            "url": f"{BASE_URL}/canvas/sales/",
        }
        command.assert_called_once_with("tok")
        command.return_value.run.assert_called_once_with()
        command.return_value.run.side_effect = CanvasDraftNotFoundError()
        result = _delete_canvas_draft_impl("tok")
        assert set(result) == {"error", "error_type"}
        assert result["error_type"] == "DraftUnavailable"


@pytest.mark.parametrize("preview", [False, True])
def test_unsupported_definition_errors_survive_response_validation(
    preview: bool,
) -> None:
    from superset.canvas.definition.versions import DefinitionVersionError
    from superset.mcp_service.canvas.schemas import (
        GetCanvasResponse,
        PreviewWidgetResponse,
    )
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl
    from superset.models.canvas import Canvas

    response: GetCanvasResponse | PreviewWidgetResponse
    module = "preview_widget" if preview else "get_canvas"
    with patch(f"superset.mcp_service.canvas.tool.{module}.CanvasDAO") as dao:
        dao.find_by_id_or_uuid.return_value = Canvas(id=1)
        dao.load.side_effect = DefinitionVersionError(999, 1)
        if preview:
            result, image = _preview_widget_impl(1, "chart", False)
            assert image is None
            response = PreviewWidgetResponse.model_validate(result)
        else:
            response = GetCanvasResponse.model_validate(_get_canvas_impl(1, False))
    assert response.error_type == "DefinitionVersionError"
    assert response.error is not None
    assert "999" in response.error


@pytest.mark.parametrize("failure", ["lookup", "command"])
def test_update_canvas_missing_results_preserve_concealment(failure: str) -> None:
    from superset.commands.canvas.exceptions import CanvasNotFoundError
    from superset.mcp_service.canvas.schemas import CanvasWriteResponse
    from superset.mcp_service.canvas.tool.update_canvas import _update_canvas_impl

    with (
        patch(f"{UPDATE}.CanvasDAO") as dao,
        patch(f"{UPDATE}.UpdateCanvasCommand") as update,
    ):
        dao.find_by_id_or_uuid.return_value = (
            None if failure == "lookup" else MagicMock(id=5)
        )
        update.return_value.run.side_effect = CanvasNotFoundError()
        response = CanvasWriteResponse.model_validate(
            _update_canvas_impl("5", {"title": "Renamed"})
        )
    assert response.model_dump() == {
        "error": "Canvas 5 not found, or no access to it",
        "error_type": "CanvasNotFoundError",
    }
    if failure == "lookup":
        update.assert_not_called()
    else:
        update.return_value.run.assert_called_once()


@pytest.mark.parametrize(
    "reason,expected",
    [
        ("DATASOURCE_SECURITY_ACCESS_ERROR", "DatasetNotAccessible"),
        ("TABLE_SECURITY_ACCESS_ERROR", "DatasetNotAccessible"),
        ("DATABASE_SECURITY_ACCESS_ERROR", "DatasetNotAccessible"),
        ("ADHOC_SUBQUERY_NOT_ALLOWED_ERROR", "QueryError"),
        ("GENERIC_DB_ENGINE_ERROR", "QueryError"),
    ],
)
def test_preview_security_errors_stop_before_query_and_render(
    reason: str, expected: str
) -> None:
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException
    from superset.mcp_service.canvas.schemas import PreviewWidgetResponse
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl
    from superset.models.canvas import Canvas

    denied = SupersetSecurityException(
        SupersetError(
            message="You do not have access to this dataset",
            error_type=SupersetErrorType[reason],
            level=ErrorLevel.ERROR,
        )
    )
    node = {"widgetType": "echarts", "props": {"dataBinding": {"datasetId": 13}}}
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch("superset.charts.schemas.ChartDataQueryContextSchema") as schema,
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as command,
        patch(f"{PREVIEW}._render") as render,
    ):
        dao.find_by_id_or_uuid.return_value = Canvas(id=7, slug="sales")
        dao.load.return_value = _preview_canvas(node)
        command.return_value.validate.side_effect = denied
        result, image = _preview_widget_impl(7, "chart", False)
    schema.return_value.load.assert_called_once()
    command.return_value.validate.assert_called_once()
    command.return_value.run.assert_not_called()
    render.assert_not_called()
    assert image is None
    payload = PreviewWidgetResponse.model_validate(result).model_dump()
    assert payload["error_type"] == expected
    assert payload["error"] == (
        "The widget's dataset does not exist, or you have no access to it."
        if expected == "DatasetNotAccessible"
        else f"The widget's query was refused ({reason})."
    )
    assert "access to this dataset" not in payload["error"]
    assert payload["url"] == f"{BASE_URL}/canvas/sales/"
    assert payload["canvas_id"] == 7
    assert not {"sample_rows", "row_count", "query", "image", "option"} & payload.keys()


@pytest.mark.parametrize("view_query", [True, False])
def test_preview_shows_driver_errors_only_to_who_can_view_the_query(
    view_query: bool,
) -> None:
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    node = {
        "widgetType": "metric-tile",
        "props": {"dataBinding": {"datasetId": 13, "metrics": [REVENUE]}},
    }
    failure = RuntimeError("no such column: secret in SELECT secret FROM payroll")
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.run_binding", side_effect=failure),
        patch(
            "superset.mcp_service.canvas.tool.canvas_ops_common.security_manager",
            new_callable=MagicMock,
        ) as security,
    ):
        dao.load.return_value = _preview_canvas(node)
        security.can_access.return_value = view_query
        result, _ = _preview_widget_impl(1, "chart", dark=False)

    assert result["error_type"] == "QueryError"
    assert result["error"] == (
        "The widget's query failed: An error occurred while fetching the data."
        if view_query
        else "The widget's query failed."
    )


@pytest.mark.parametrize("empty_rows", [False, True])
def test_preview_reports_duplicate_currency_without_a_renderer(
    empty_rows: bool,
) -> None:
    """Agent-facing lint survives empty data and does not depend on rendering."""
    from superset.mcp_service.canvas.schemas import PreviewWidgetResponse
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    template = '${{formatNumber value "$,.2s"}}'
    node: dict[str, Any] = {
        "widgetType": "echarts",
        "props": {
            "dataBinding": {"datasetId": 13, "metrics": [REVENUE]},
            "echartsOptions": {
                "yAxis": {"axisLabel": {"formatter": {"$template": template}}}
            },
        },
    }
    rows = [] if empty_rows else [{"revenue": 1200000}]
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.run_binding", return_value=PlacementData(rows, None, None)),
        patch(f"{PREVIEW}.current_app") as app,
        patch(f"{PREVIEW}._render") as render,
    ):
        dao.load.return_value = _preview_canvas(node)
        app.config = {"CANVAS_WIDGET_RENDERER_URL": None}
        result, image = _preview_widget_impl(1, "chart", dark=False)
    payload = PreviewWidgetResponse.model_validate(result).model_dump()
    assert any(
        "/props/echartsOptions/yAxis/axisLabel/formatter/$template" in warning
        and "two currency symbols" in warning
        for warning in payload["warnings"]
    )
    assert (
        node["props"]["echartsOptions"]["yAxis"]["axisLabel"]["formatter"]["$template"]
        == template
    )
    assert payload["sample_rows"] == rows
    assert image is None
    render.assert_not_called()


def test_preview_format_warning_is_bounded_and_survives_query_failure() -> None:
    """Static format diagnostics remain useful when data or image checks fail."""
    from superset.mcp_service.canvas.tool.preview_widget import (
        _preview_widget_impl,
        MAX_RENDER_WARNING_LENGTH,
        MAX_RENDER_WARNINGS,
    )

    node = {
        "widgetType": "echarts",
        "props": {
            "dataBinding": {"datasetId": 13, "metrics": [REVENUE]},
            "echartsOptions": {
                "x" * 600: [
                    {"formatter": {"$template": '${{formatNumber value "$,.2s"}}'}}
                    for _ in range(20)
                ],
            },
        },
    }
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.run_binding", side_effect=ValueError("query failed")),
        patch(
            "superset.mcp_service.canvas.tool.canvas_ops_common.can_view_query",
            return_value=False,
        ),
    ):
        dao.load.return_value = _preview_canvas(node)
        result, image = _preview_widget_impl(1, "chart", dark=False)
    assert image is None
    assert "error" in result
    assert len(result["warnings"]) == MAX_RENDER_WARNINGS
    assert all(
        len(warning) <= MAX_RENDER_WARNING_LENGTH for warning in result["warnings"]
    )


def test_preview_caps_the_combined_warning_sources() -> None:
    from superset.mcp_service.canvas.tool.preview_widget import (
        _preview_widget_impl,
        MAX_RENDER_WARNINGS,
    )

    node = {
        "widgetType": "echarts",
        "props": {
            "dataBinding": {"datasetId": 13, "metrics": [REVENUE]},
            "echartsOptions": {
                "x": [
                    {"$template": '${{formatNumber value "$,.2s"}}'} for _ in range(8)
                ]
            },
        },
    }
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.run_binding", return_value=PlacementData([], None, None)),
        patch(f"{PREVIEW}.current_app") as app,
        patch(
            f"{PREVIEW}._render",
            return_value={"warnings": ["renderer warning"] * 10, "option": {}},
        ),
    ):
        dao.load.return_value = _preview_canvas(node)
        app.config = {"CANVAS_WIDGET_RENDERER_URL": "http://renderer"}
        result, _ = _preview_widget_impl(1, "chart", False)
    warnings = result["warnings"]
    assert len(warnings) == MAX_RENDER_WARNINGS
    # The advisory format warnings go last, so the query, series and renderer
    # warnings survive the cap.
    assert warnings[0] == "The widget's query returned no rows"
    assert warnings[1].startswith("The ECharts option has no series")
    assert warnings[2:] == ["renderer warning"] * (MAX_RENDER_WARNINGS - 2)


@pytest.mark.parametrize("rows", [[], [{"amount": 10032628.85}]])
def test_preview_sends_field_metadata_to_the_renderer_and_agent(
    rows: list[dict[str, Any]],
) -> None:
    from superset.canvas.field_metadata import FieldMetadata
    from superset.mcp_service.canvas.schemas import PreviewWidgetResponse
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    fields: dict[str, FieldMetadata] = {
        "amount": {
            "role": "metric",
            "verbose_name": "Amount",
            "d3format": ",.2f",
            "currency": {"symbol": "USD"},
        }
    }
    data = PlacementData(
        rows=rows, query=None, language=None, coltypes={"amount": 0}, fields=fields
    )
    node = {
        "widgetType": "echarts",
        "props": {
            "dataBinding": {"datasetId": 13, "metrics": ["amount"]},
            "chartType": "bar",
        },
    }
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.run_binding", return_value=data),
        patch(f"{PREVIEW}.current_app") as app,
        patch(f"{PREVIEW}.requests.post") as post,
    ):
        dao.load.return_value = _preview_canvas(node)
        app.config = {
            "CANVAS_WIDGET_RENDERER_URL": "http://renderer",
            "THEME_DEFAULT": {},
        }
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"option": {}}
        result, _ = _preview_widget_impl(1, "chart", False)
    payload = json.loads(post.call_args.kwargs["data"])
    response = PreviewWidgetResponse.model_validate(result).model_dump(
        exclude_none=True
    )
    assert payload["fields"] == response["fields"] == fields
    assert payload["coltypes"] == response["coltypes"] == data.coltypes
    assert payload["rows"] == rows
    assert payload["props"] == node["props"]


@pytest.mark.parametrize("version", [2, 99])
def test_preview_renders_stored_widgets_as_the_canvas_page_does(version: int) -> None:
    """Older props are upgraded before the renderer sees them; newer stay as stored."""
    from superset_core.canvas import StoredWidget

    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl
    from superset.widgets.registry import registry

    stored = {
        "dataBinding": {"datasetId": 13, "metrics": ["amount"]},
        "chartType": "bar",
    }
    resolver = MagicMock()
    resolver.widgets.return_value = {
        "w1": StoredWidget("echarts", version, "Revenue", dict(stored))
    }
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.get_widget_resolver", return_value=resolver),
        patch(f"{PREVIEW}.run_binding", return_value=PlacementData([], None, None)),
        patch(f"{PREVIEW}.current_app") as app,
        patch(f"{PREVIEW}._render", return_value={"option": {}}) as render,
    ):
        dao.load.return_value = _preview_canvas({"widgetId": "w1"})
        app.config = {"CANVAS_WIDGET_RENDERER_URL": "http://renderer"}
        _preview_widget_impl(1, "chart", dark=False)

    props = render.call_args.args[1]
    if version > registry["echarts"].schema_version:
        assert props == stored
    else:
        # The v2-to-v3 migrator pins legacy number displays, as the page sees.
        assert props["inheritMetricFormats"] is False
        assert props["dataBinding"]["datasetId"] == 13

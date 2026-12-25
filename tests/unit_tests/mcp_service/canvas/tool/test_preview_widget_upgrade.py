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
"""Preview renders saved monthly charts with the labels the canvas shows."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from superset_core.canvas import StoredWidget

from superset.canvas.data import PlacementData

PREVIEW = "superset.mcp_service.canvas.tool.preview_widget"


@pytest.mark.parametrize("version", [2, 3])
def test_preview_keeps_saved_monthly_axes_on_their_canonical_labels(
    app: Any, version: int
) -> None:
    """A v2/v3 monthly chart is pinned to `YYYY-MM`, not the new `Jan 2003`."""
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    stored = {
        "chartType": "line",
        "dataBinding": {
            "datasetId": 13,
            "metrics": ["count"],
            "dimensions": ["month"],
            "timeGrain": "P1M",
        },
    }
    resolver = MagicMock()
    resolver.widgets.return_value = {
        "w1": StoredWidget("echarts", version, "Monthly", stored)
    }
    definition = {
        "version": 1,
        "root": {"layout": {"columns": 24}, "children": ["chart"]},
        "nodes": {"chart": {"widgetId": "w1", "layout": {"colSpan": 12, "rowSpan": 8}}},
    }
    with (
        patch(f"{PREVIEW}.CanvasDAO") as dao,
        patch(f"{PREVIEW}.get_widget_resolver", return_value=resolver),
        patch(f"{PREVIEW}.run_binding", return_value=PlacementData([], None, None)),
        patch(f"{PREVIEW}.current_app") as flask_app,
        patch(f"{PREVIEW}.absolute_url", return_value="http://superset/canvas/1/"),
        patch(f"{PREVIEW}._render", return_value={"option": {}}) as render,
    ):
        dao.load.return_value = definition
        flask_app.config = {"CANVAS_WIDGET_RENDERER_URL": "http://renderer"}
        _preview_widget_impl(1, "chart", dark=False)

    props = render.call_args.args[1]
    assert props["echartsOptions"]["xAxis"]["axisLabel"]["formatter"] == "{value}"

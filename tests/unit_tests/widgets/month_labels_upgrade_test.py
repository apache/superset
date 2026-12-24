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
"""Monthly display defaults preserve saved ECharts instances through every step."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest
from pytest_mock import MockerFixture

from superset.widgets.registry import registry


def monthly(**overrides: Any) -> dict[str, Any]:
    """A structured monthly chart with no authored display overrides."""
    return {
        "chartType": "line",
        "dataBinding": {
            "datasetId": 1,
            "metrics": ["count"],
            "dimensions": ["month", "region"],
            "timeGrain": "P1M",
            "orderBy": [{"field": "month", "descending": True}],
        },
        **overrides,
    }


def category(alias: str = "month", **overrides: Any) -> dict[str, Any]:
    """An authored axis bound to a dimension, matching the renderer's lineage."""
    return {
        "type": "category",
        "data": {"$bind": {"source": "dimension", "alias": alias}},
        **overrides,
    }


@pytest.mark.parametrize("version", [1, 2, 3])
def test_monthly_migration_chain_is_idempotent_and_preserves_rows(version: int) -> None:
    """Earlier filter and metric migrations run before the monthly display pin."""
    widget = registry["echarts"]
    stored = monthly()
    if version == 1:
        stored["dataBinding"]["filters"] = [
            {
                "expressionType": "SIMPLE",
                "subject": "region",
                "operator": "==",
                "comparator": "FR",
            }
        ]
    before = deepcopy(stored)
    upgraded = widget.upgrade_props(stored, version)
    assert widget.schema_version == 4
    assert set(widget.migrators) == {1, 2, 3}
    assert upgraded["echartsOptions"] == {
        "xAxis": {"axisLabel": {"formatter": "{value}"}}
    }
    if version < 3:
        assert upgraded["inheritMetricFormats"] is False
    else:
        assert "inheritMetricFormats" not in upgraded
    if version == 1:
        assert upgraded["dataBinding"]["filters"] == [
            {"column": "region", "op": "=", "value": "FR"}
        ]
    for field in ("metrics", "dimensions", "timeGrain", "orderBy"):
        assert upgraded["dataBinding"][field] == stored["dataBinding"][field]
    assert widget.upgrade_props(upgraded, 3) == upgraded
    assert widget.upgrade_props(upgraded, 4) == upgraded
    assert widget.validate_control_values(upgraded) == []
    assert stored == before


@pytest.mark.parametrize(
    "formatter",
    ["{value} period", "", None, {"$template": '{{formatDate value "%Y/%m"}}'}],
)
def test_authored_axis_formats_are_untouched(formatter: Any) -> None:
    """Even empty and null formatters opt out of the monthly default."""
    stored = monthly(
        echartsOptions={"xAxis": category(axisLabel={"formatter": formatter})}
    )
    assert registry["echarts"].upgrade_props(stored, 3) == stored


@pytest.mark.parametrize("axis", ["xAxis", "yAxis"])
def test_chrome_formats_and_explicit_tooltips_are_untouched(axis: str) -> None:
    """Per-axis migration must not override chrome or tooltip author intent."""
    stored = monthly(
        chartType=None,
        chrome={f"{axis}Format": "Period {value}", "tooltipTemplate": "{{axisValue}}"},
        echartsOptions={axis: category()},
    )
    assert registry["echarts"].upgrade_props(stored, 3) == stored


def test_multiple_horizontal_axes_are_pinned_individually() -> None:
    """Chrome applies only to the first axis; unrelated dimensions are unchanged."""
    stored = monthly(
        chartType=None,
        chrome={"yAxisFormat": "First {value}"},
        echartsOptions={
            "yAxis": [
                category(),
                category(
                    axisLabel={"color": "red"},
                    axisPointer={"label": {"formatter": "Pointer {value}"}},
                ),
                category("region"),
            ]
        },
    )
    upgraded = registry["echarts"].upgrade_props(stored, 3)
    axes = upgraded["echartsOptions"]["yAxis"]
    assert axes[0] == stored["echartsOptions"]["yAxis"][0]
    assert axes[1]["axisLabel"] == {"color": "red", "formatter": "{value}"}
    assert axes[1]["axisPointer"] == stored["echartsOptions"]["yAxis"][1]["axisPointer"]
    assert axes[2] == stored["echartsOptions"]["yAxis"][2]


@pytest.mark.parametrize(
    "axis",
    [
        category(type="time"),
        category(type="value"),
        category("region"),
        category(data=["2003-01"]),
        category(data=None),
        category(data={"$bind": {"source": "metric", "alias": "month"}}),
        category(
            data={"$bind": {"source": "dimension", "alias": "month", "single": True}}
        ),
        category(data={"$bind": {"source": "records", "fields": {"value": "month"}}}),
        category(data={"$bind": {"source": "tuples", "fields": ["month"]}}),
        [{}],
        None,
    ],
)
def test_nonmonthly_axis_lineage_is_untouched(axis: Any) -> None:
    """The migrator follows bindings, never date-looking category values."""
    stored = monthly(echartsOptions={"xAxis": axis})
    assert registry["echarts"].upgrade_props(stored, 3) == stored


@pytest.mark.parametrize("grain", [None, "PT1H", "P1D", "P1W", "P3M", "P1Y"])
def test_other_grains_are_untouched(grain: str | None) -> None:
    """Only monthly defaults change in version 4."""
    stored = monthly()
    stored["dataBinding"]["timeGrain"] = grain
    assert registry["echarts"].upgrade_props(stored, 3) == stored


@pytest.mark.parametrize(
    "axis",
    [
        {},
        {"axisLabel": {"rotate": 45}},
        {"data": {"$bind": {"source": "dimension", "alias": "month"}}},
    ],
)
def test_implicit_and_explicit_category_axes_keep_styles(axis: dict[str, Any]) -> None:
    """Structured missing-data axes and raw implicit categories are both pinned."""
    stored = monthly(echartsOptions={"xAxis": axis})
    upgraded = registry["echarts"].upgrade_props(stored, 3)
    assert upgraded["echartsOptions"]["xAxis"] == {
        **axis,
        "axisLabel": {**axis.get("axisLabel", {}), "formatter": "{value}"},
    }


@pytest.mark.parametrize("version", [1, 2, 3])
def test_monthly_pin_survives_read_normalization_and_resave(
    version: int, mocker: MockerFixture
) -> None:
    """Entity/inline read upgrades and writes retain the compatibility pin."""
    from superset_core.canvas import StoredWidget

    from superset.canvas.definition.ops import entity_props
    from superset.canvas.definition.placements import (
        upgrade_entities,
        upgrade_inline_props,
    )

    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    widget = registry["echarts"]
    stored = monthly()
    definition = {
        "nodes": {
            "a": {"widgetType": "echarts", "schemaVersion": version, "props": stored}
        }
    }
    inline = upgrade_inline_props(definition, {"echarts": widget})["nodes"]["a"]
    entity = upgrade_entities(
        {"w": StoredWidget("echarts", version, "Monthly", stored)}, {"echarts": widget}
    )["w"]
    assert inline["schemaVersion"] == entity.schema_version == 4
    assert inline["props"] == entity.props
    normalized = widget.normalize_control_values(entity.props)
    saved, saved_version = entity_props("echarts", normalized, 4, previous=normalized)
    assert saved_version == 4
    assert saved["echartsOptions"]["xAxis"]["axisLabel"]["formatter"] == "{value}"
    assert widget.upgrade_props(saved, 4) == saved


def test_new_instances_receive_no_legacy_monthly_pin() -> None:
    """New v4 props use the frontend default; querying widget versions agree."""
    widget = registry["echarts"]
    stored = monthly()
    assert widget.upgrade_props(stored, 4) == stored
    assert "xAxis" not in widget.normalize_control_values(stored).get(
        "echartsOptions", {}
    )
    assert registry["ag-grid-table"].schema_version == 4
    assert registry["metric-tile"].schema_version == 4


@pytest.mark.parametrize("widget_type", ["echarts", "metric-tile", "ag-grid-table"])
def test_time_grain_schema_explains_the_monthly_default(widget_type: str) -> None:
    """Axis guidance is served only by the widget that draws the axis."""
    schema = registry[widget_type].get_control_schema(for_mcp=True)
    time_grain = schema["$defs"]["DataBinding"]["properties"]["timeGrain"]
    binding = schema["properties"]["dataBinding"]["description"]
    # The shared binding describes row values, true for every widget.
    assert "YYYY-MM" in time_grain["description"]
    assert "axis" not in time_grain["description"]
    assert "Jan 2003" not in time_grain["description"]
    if widget_type == "echarts":
        assert "Jan 2003" in binding
        assert "YYYY-MM" in binding
        assert "Do not add an axis formatter" in binding
    else:
        assert "Jan 2003" not in binding
        assert "axis" not in binding

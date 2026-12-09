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

"""Full native Mixed state regressions shared by copy and update paths."""

from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest
import yaml

from superset.mcp_service.chart.chart_utils import (
    map_config_to_form_data,
    merge_form_data_for_update,
)
from superset.mcp_service.chart.schemas import (
    MixedTimeseriesChartConfig,
    UpdateChartRequest,
)
from superset.mcp_service.chart.tool.update_chart import (
    _build_preview_form_data,
    _build_update_payload,
)
from superset.utils import json


def mixed_yoy_percentage_form_data() -> dict[str, Any]:
    """Load the public Explore export plus synthetic YoY comparison controls."""
    return yaml.safe_load(
        (Path(__file__).parent / "fixtures/mixed_yoy_percentage.yaml").read_text()
    )


def mixed_yoy_percentage_config(**overrides: Any) -> MixedTimeseriesChartConfig:
    """Replace two saved metrics while retaining the exact native adhoc identity."""
    return MixedTimeseriesChartConfig.model_validate(
        {
            "x": {"name": "order_date"},
            "y": [
                {"name": "new_primary", "saved_metric": True},
                {
                    "name": "sales",
                    "aggregate": "SUM",
                    "label": "SUM(sales)",
                    "has_custom_label": False,
                },
                {
                    "name": "sales",
                    "aggregate": "AVG",
                    "label": "Average sale",
                    "has_custom_label": True,
                },
            ],
            "y_secondary": [{"name": "new_secondary", "saved_metric": True}],
            **overrides,
        }
    )


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("absent", [False, True])
def test_update_mixed_yoy_percentage_full_native_diff(
    preview: bool, absent: bool
) -> None:
    """Both update paths change only requested metrics and operation identity."""
    original = mixed_yoy_percentage_form_data()
    if absent:
        for key in ("zoomable", "rich_tooltip", "yAxisIndex", "yAxisIndexB"):
            original.pop(key)
    before = deepcopy(original)
    chart = Mock(
        id=42,
        datasource_id=22,
        datasource_type="table",
        viz_type="mixed_timeseries",
        slice_name="YoY mixed chart",
        params=json.dumps(original),
    )
    config = mixed_yoy_percentage_config()
    request = UpdateChartRequest(identifier=42, config=config, generate_preview=preview)
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        result = (_build_preview_form_data if preview else _build_update_payload)(
            request, chart, config
        )
    assert isinstance(result, dict)
    actual = result if preview else json.loads(result["params"])
    expected = deepcopy(original)
    expected.update(
        metrics=["new_primary", *original["metrics"][1:]],
        metrics_b=["new_secondary"],
        slice_id=42,
    )
    if preview:
        expected["slice_name"] = "YoY mixed chart"
    assert actual == expected
    assert original == before
    assert json.loads(chart.params) == before


@pytest.mark.parametrize(
    "overrides,removed",
    [
        ({"groupby": []}, {"columns", "series_columns"}),
        ({"group_by": [{"name": "country"}]}, {"columns", "series_columns"}),
        ({"filters_b": []}, {"where_b", "having_b"}),
        (
            {"filters_secondary": [{"column": "sales", "op": ">", "value": 10}]},
            {"where_b", "having_b"},
        ),
        ({"adhoc_filters_b": None}, {"where_b", "having_b"}),
    ],
)
def test_mixed_replacement_clears_alias_family(
    overrides: dict[str, Any], removed: set[str]
) -> None:
    """Explicit replacement suppresses every saved alias in the same role family."""
    original = mixed_yoy_percentage_form_data()
    original.update(
        series_limit_metric_b="ranking", order_by_cols_b=['["sales", false]']
    )
    config = mixed_yoy_percentage_config(**overrides)
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    assert not removed & result.keys()
    # Primary and secondary predicate/ranking families are independent.
    assert result["series_limit_metric"] == "ranking"


def test_mixed_metric_matching_is_not_label_only() -> None:
    """Changing an expression while reusing a label must not resurrect old SQL."""
    original = mixed_yoy_percentage_form_data()
    config = mixed_yoy_percentage_config(
        y=[
            {
                "name": "sales",
                "aggregate": "AVG",
                "label": "SUM(sales)",
                "has_custom_label": False,
            }
        ]
    )
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    assert result["metrics"][0]["aggregate"] == "AVG"


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("suffix", ["", "_b"])
@pytest.mark.parametrize("clear", [False, True])
def test_update_filter_edit_preserves_native_time_window(
    preview: bool, suffix: str, clear: bool
) -> None:
    """Predicate replacement/clear leaves each query's Explore time window intact."""
    original = mixed_yoy_percentage_form_data()
    chart = Mock(
        id=42,
        datasource_id=22,
        datasource_type="table",
        viz_type="mixed_timeseries",
        slice_name="YoY mixed chart",
        params=json.dumps(original),
    )
    field = "filters_secondary" if suffix else "filters"
    config = mixed_yoy_percentage_config(
        **{field: [] if clear else [{"column": "region", "op": "=", "value": "East"}]}
    )
    request = UpdateChartRequest(identifier=42, config=config, generate_preview=preview)
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        result = (_build_preview_form_data if preview else _build_update_payload)(
            request, chart, config
        )
    actual = result if preview else json.loads(result["params"])
    assert original[f"adhoc_filters{suffix}"][0] in actual[f"adhoc_filters{suffix}"]
    from superset.commands.chart.query_context_builder import build_query_context_config

    context = build_query_context_config(actual, "mixed_timeseries", 22)
    assert context is not None
    for query in context["queries"]:
        assert any(
            f["op"] == "TEMPORAL_RANGE"
            and f["val"] == original["adhoc_filters"][0]["comparator"]
            for f in query["filters"]
        )


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize(
    "field", ["orderby_b", "series_limit_metric_b", "timeseries_limit_metric_b"]
)
@pytest.mark.parametrize("clear", [False, True])
def test_update_query_b_replacement_blocks_primary_aliases(
    preview: bool, field: str, clear: bool
) -> None:
    """The actual B query uses its replacement/clear, never A's competing alias."""
    original = mixed_yoy_percentage_form_data()
    original.update(
        groupby_b=["region"],
        series_limit_b=1,
        series_limit_metric_b="old_secondary_rank",
        timeseries_limit_metric_b="old_secondary_rank",
        order_by_cols_b=['["sales", false]'],
    )
    value: object
    if field == "orderby_b":
        value = [] if clear else [["new_secondary", True]]
    else:
        value = None if clear else {"name": "new_secondary_rank", "saved_metric": True}
    config = mixed_yoy_percentage_config(**{field: value})
    chart = Mock(
        id=42,
        datasource_id=22,
        datasource_type="table",
        viz_type="mixed_timeseries",
        slice_name="YoY mixed chart",
        params=json.dumps(original),
    )
    request = UpdateChartRequest(identifier=42, config=config, generate_preview=preview)
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        result = (_build_preview_form_data if preview else _build_update_payload)(
            request, chart, config
        )
    actual = result if preview else json.loads(result["params"])
    from superset.commands.chart.query_context_builder import build_query_context_config

    context = build_query_context_config(actual, "mixed_timeseries", 22)
    assert context is not None
    primary, secondary = context["queries"]
    assert primary["series_limit_metric"] == "ranking"
    if field == "orderby_b":
        # The native builder defaults an empty ordering to B's own rank metric.
        assert secondary["orderby"] == (
            [["old_secondary_rank", False]] if clear else [["new_secondary", True]]
        )
    else:
        assert secondary.get("series_limit_metric") == (
            None if clear else "new_secondary_rank"
        )


@pytest.mark.parametrize("time_range", [None, "No filter", "Last year"])
@pytest.mark.parametrize("replace_filters", [False, True])
def test_explicit_query_b_time_edit_replaces_saved_temporal_filter(
    time_range: str | None,
    replace_filters: bool,
) -> None:
    """An explicit time edit/clear must not resurrect the saved adhoc comparator."""
    original = mixed_yoy_percentage_form_data()
    config = mixed_yoy_percentage_config(
        time_range_b=time_range,
        **({"filters_secondary": []} if replace_filters else {}),
    )
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    expected_filter = {
        **original["adhoc_filters_b"][0],
        "comparator": time_range or "No filter",
    }
    assert result["adhoc_filters_b"] == [expected_filter]
    from superset.commands.chart.query_context_builder import build_query_context_config

    context = build_query_context_config(result, "mixed_timeseries", 22)
    assert context is not None
    assert {
        "col": "order_date",
        "op": "TEMPORAL_RANGE",
        "val": time_range or "No filter",
    } in context["queries"][1]["filters"]
    assert result["time_range_b"] == time_range
    assert result["adhoc_filters"] == original["adhoc_filters"]


def test_mixed_null_primary_filters_preserve_saved_predicates() -> None:
    """Null primary filters retain the existing update omission semantics."""
    original = mixed_yoy_percentage_form_data()
    original["adhoc_filters"].append(
        {
            "clause": "WHERE",
            "expressionType": "SIMPLE",
            "subject": "region",
            "operator": "==",
            "comparator": "East",
        }
    )
    config = mixed_yoy_percentage_config(filters=None)
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    assert result["adhoc_filters"] == original["adhoc_filters"]


@pytest.mark.parametrize("comparator", ["No filter", "Last year"])
def test_mixed_explicit_native_temporal_filter_wins(comparator: str) -> None:
    """A native Query B temporal replacement does not compete with the old range."""
    original = mixed_yoy_percentage_form_data()
    replacement = {**original["adhoc_filters_b"][0], "comparator": comparator}
    config = mixed_yoy_percentage_config(adhoc_filters_b=[replacement])
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    assert result["adhoc_filters_b"] == [replacement]
    assert result["adhoc_filters"] == original["adhoc_filters"]


@pytest.mark.parametrize(
    "axis, native, alias",
    [
        ("x_axis", "x_axis_title", "xAxisTitle"),
        ("y_axis", "y_axis_title", "yAxisTitle"),
        ("y_axis_secondary", "yAxisTitleSecondary", "yAxisTitleSecondary"),
    ],
)
@pytest.mark.parametrize("title", ["Replacement", "", None])
@pytest.mark.parametrize("reverse", [False, True])
def test_mixed_explicit_axis_title_replaces_aliases(
    axis: str, native: str, alias: str, title: str | None, reverse: bool
) -> None:
    """Explore hydrates native controls and ChartProps has no competing alias."""
    original = mixed_yoy_percentage_form_data()
    titles = {native: "Native title", alias: "Legacy title"}
    original.update(dict(reversed(list(titles.items()))) if reverse else titles)
    config = mixed_yoy_percentage_config(**{axis: {"title": title}})
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    assert result.get(native) == title
    if alias != native:
        assert alias not in result
    assert result["yAxisIndex"] == 1
    assert result["yAxisIndexB"] == 0
    # The creation mapper uses the same native Explore controls.
    assert mapped.get(native) == title


@pytest.mark.parametrize("axis", ["x_axis", "y_axis", "y_axis_secondary"])
def test_mixed_format_only_retains_native_title(axis: str) -> None:
    """Changing a format must not set, clear or normalize an omitted title."""
    original = mixed_yoy_percentage_form_data()
    original.update(xAxisTitle="legacy x", yAxisTitle="legacy y")
    config = mixed_yoy_percentage_config(**{axis: {"format": ".2f"}})
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    for key in (
        "x_axis_title",
        "y_axis_title",
        "xAxisTitle",
        "yAxisTitle",
        "yAxisTitleSecondary",
    ):
        assert (key in result, result.get(key)) == (key in original, original.get(key))

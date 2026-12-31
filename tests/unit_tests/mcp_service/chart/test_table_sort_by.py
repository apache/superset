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
"""Table ``sort_by`` must reach the control each query mode actually reads."""

from typing import Any

import pytest
from fastmcp import Client, FastMCP
from pydantic import ValidationError

from superset.common.form_data_query_context import build_query_objects_from_form_data
from superset.mcp_service.app import mcp
from superset.mcp_service.chart.chart_utils import (
    map_table_config,
    merge_form_data_for_update,
)
from superset.mcp_service.chart.schemas import TableChartConfig
from superset.mcp_service.chart.semantic_reselection import prove_table_reselection
from superset.mcp_service.chart.validation.dataset_validator import DatasetValidator
from superset.mcp_service.common.error_schemas import DatasetContext
from superset.mcp_service.middleware import GlobalErrorHandlerMiddleware

REGION: dict[str, Any] = {"name": "region"}
SALES: dict[str, Any] = {"name": "sales", "aggregate": "SUM"}
PROFIT: dict[str, Any] = {"name": "profit", "aggregate": "AVG", "label": "Avg Profit"}
MARGIN: dict[str, Any] = {"name": "margin", "saved_metric": True}
RATIO: dict[str, Any] = {"sql_expression": "SUM(a) / SUM(b)", "label": "Ratio"}


def _config(columns: list[dict[str, Any]], **kwargs: Any) -> TableChartConfig:
    return TableChartConfig.model_validate({"columns": columns, **kwargs})


def _orderby(form_data: dict[str, Any]) -> list[tuple[str, bool]]:
    """Return the ordering the chart queries with, as (label, ascending)."""
    query = build_query_objects_from_form_data(form_data)[0]
    return [
        (target["label"] if isinstance(target, dict) else target, ascending)
        for target, ascending in query.get("orderby") or []
    ]


@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table"])
@pytest.mark.parametrize(
    "sort,expected",
    [
        ("Avg Profit", ("Avg Profit", False)),
        ("avg profit", ("Avg Profit", False)),
        ("profit", ("Avg Profit", False)),
        ("AVG(profit)", ("Avg Profit", False)),
        ({"column": "Avg Profit", "ascending": True}, ("Avg Profit", True)),
        ({"column": "SUM(sales)", "ascending": True}, ("SUM(sales)", True)),
        ("margin", ("margin", False)),
        ({"column": "margin", "saved_metric": True}, ("margin", False)),
        ("Ratio", ("Ratio", False)),
        # A saved metric can rank the table without being displayed.
        (
            {"column": "orders", "saved_metric": True, "ascending": True},
            ("orders", True),
        ),
    ],
)
def test_aggregate_sort_orders_the_query(
    viz_type: str, sort: Any, expected: tuple[str, bool]
) -> None:
    config = _config(
        [REGION, SALES, PROFIT, MARGIN, RATIO], viz_type=viz_type, sort_by=[sort]
    )
    form_data = map_table_config(config)

    assert _orderby(form_data) == [expected]
    # The frontend's aggregate mode reads only these two controls.
    assert form_data["order_desc"] is not expected[1]
    assert "order_by_cols" not in form_data


def test_aggregate_sort_reuses_the_displayed_metric_object() -> None:
    form_data = map_table_config(_config([SALES, PROFIT], sort_by=["profit"]))
    assert form_data["timeseries_limit_metric"] == form_data["metrics"][1]


def test_aggregate_without_sort_ranks_by_first_metric() -> None:
    form_data = map_table_config(_config([REGION, SALES, PROFIT]))
    assert "timeseries_limit_metric" not in form_data
    assert _orderby(form_data) == [("SUM(sales)", False)]


@pytest.mark.parametrize(
    "columns,query_mode",
    [
        ([REGION, {"name": "sales"}], None),
        ([REGION, SALES], "raw"),
        # Without metrics there is nothing to aggregate; the mapper uses raw mode.
        ([REGION, {"name": "sales"}], "aggregate"),
    ],
)
def test_raw_sort_supports_several_columns(
    columns: list[dict[str, Any]], query_mode: str | None
) -> None:
    form_data = map_table_config(
        _config(
            columns,
            query_mode=query_mode,
            sort_by=["sales", {"column": "region", "ascending": True}],
        )
    )
    assert form_data["query_mode"] == "raw"
    assert "timeseries_limit_metric" not in form_data
    assert _orderby(form_data) == [("sales", False), ("region", True)]


@pytest.mark.parametrize(
    "columns,sort_by,message",
    [
        ([REGION, SALES], ["region"], "'region' is a dimension"),
        ([REGION, SALES, PROFIT], ["sales", "profit"], "only one metric"),
        ([REGION, SALES], ["missing"], "'missing' is not a metric"),
        (
            [SALES, {"name": "sales", "aggregate": "MAX"}],
            ["sales"],
            "matches several metrics",
        ),
        # Saved and SQL metrics have no aggregate to name them by.
        ([REGION, MARGIN], ["SUM(margin)"], "is not a metric"),
        ([REGION, RATIO], ["SUM(None)"], "is not a metric"),
    ],
)
def test_aggregate_sort_rejects_what_the_chart_cannot_express(
    columns: list[dict[str, Any]], sort_by: list[Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        _config(columns, sort_by=sort_by)


@pytest.mark.parametrize(
    "update,expected",
    [
        ({}, ("Avg Profit", True)),
        ({"sort_by": []}, ("SUM(sales)", False)),
        ({"sort_by": ["profit"]}, ("Avg Profit", False)),
    ],
)
def test_update_keeps_omitted_aggregate_sort(
    update: dict[str, Any], expected: tuple[str, bool]
) -> None:
    columns = [REGION, SALES, PROFIT]
    saved = map_table_config(
        _config(columns, sort_by=[{"column": "profit", "ascending": True}])
    )
    config = _config(columns, **update)
    merged = merge_form_data_for_update(saved, map_table_config(config), config)
    assert _orderby(merged) == [expected]


@pytest.mark.parametrize(
    "saved_viz,new_viz", [("table", "ag-grid-table"), ("ag-grid-table", "table")]
)
@pytest.mark.parametrize(
    "columns,sort,default",
    [
        ([REGION, SALES, PROFIT], ("Avg Profit", True), [("SUM(sales)", False)]),
        ([REGION, {"name": "sales"}], ("region", True), []),
    ],
)
def test_switching_table_variant_keeps_the_sort(
    saved_viz: str,
    new_viz: str,
    columns: list[dict[str, Any]],
    sort: tuple[str, bool],
    default: list[tuple[str, bool]],
) -> None:
    saved = map_table_config(
        _config(
            columns,
            viz_type=saved_viz,
            sort_by=[{"column": sort[0], "ascending": sort[1]}],
        )
    )

    def update(**kwargs: Any) -> list[tuple[str, bool]]:
        config = _config(columns, viz_type=new_viz, **kwargs)
        merged = merge_form_data_for_update(saved, map_table_config(config), config)
        assert merged["viz_type"] == new_viz
        return _orderby(merged)

    assert update() == [sort]
    assert update(sort_by=[]) == default


@pytest.mark.parametrize("columns", [[REGION, SALES], [REGION, {"name": "sales"}]])
def test_rebind_does_not_carry_the_sort(columns: list[dict[str, Any]]) -> None:
    """A saved sort names members of the old dataset."""
    saved = map_table_config(_config(columns, sort_by=["sales"]))
    config = _config([{"name": "other"}, PROFIT] if SALES in columns else [REGION])
    config = config.model_copy(update={"viz_type": "ag-grid-table"})
    merged = merge_form_data_for_update(
        saved, map_table_config(config), config, dataset_rebind=True
    )
    assert "timeseries_limit_metric" not in merged
    assert "order_by_cols" not in merged


def test_update_drops_the_sort_with_its_metric() -> None:
    """Removing the ranking metric must not leave the table ranked by it."""
    saved = map_table_config(
        _config(
            [REGION, SALES, PROFIT], sort_by=[{"column": "profit", "ascending": True}]
        )
    )
    config = _config([REGION, SALES])
    merged = merge_form_data_for_update(saved, map_table_config(config), config)
    assert "timeseries_limit_metric" not in merged
    assert _orderby(merged) == [("SUM(sales)", False)]


def test_update_keeps_the_sort_when_its_metric_is_relabeled() -> None:
    saved = map_table_config(
        _config(
            [REGION, SALES, {"name": "profit", "aggregate": "AVG"}],
            sort_by=[{"column": "AVG(profit)", "ascending": True}],
        )
    )
    config = _config([REGION, SALES, PROFIT])
    merged = merge_form_data_for_update(saved, map_table_config(config), config)
    assert _orderby(merged) == [("Avg Profit", True)]


def test_update_keeps_the_sort_when_its_sql_metric_is_relabeled() -> None:
    saved = map_table_config(
        _config(
            [REGION, SALES, RATIO], sort_by=[{"column": "Ratio", "ascending": True}]
        )
    )
    config = _config([REGION, SALES, {**RATIO, "label": "Sales Ratio"}])
    merged = merge_form_data_for_update(saved, map_table_config(config), config)
    assert _orderby(merged) == [("Sales Ratio", True)]


def test_update_follows_the_sort_metric_when_labels_are_swapped() -> None:
    """The definition identifies the metric even if another one took its label."""
    saved = map_table_config(
        _config([REGION, SALES, PROFIT], sort_by=[{"column": "Avg Profit"}])
    )
    config = _config(
        [REGION, {**SALES, "label": "Avg Profit"}, {**PROFIT, "label": "Profit"}]
    )
    merged = merge_form_data_for_update(saved, map_table_config(config), config)
    assert _orderby(merged) == [("Profit", False)]


@pytest.mark.parametrize(
    "removed,kept",
    [
        (PROFIT, {"name": "profit", "aggregate": "MAX"}),
        (PROFIT, {"name": "profit", "aggregate": "MAX", "label": "Avg Profit"}),
        (RATIO, {**RATIO, "sql_expression": "SUM(a)", "label": "Total"}),
    ],
)
def test_update_drops_the_sort_when_only_a_different_metric_remains(
    removed: dict[str, Any], kept: dict[str, Any]
) -> None:
    saved = map_table_config(
        _config(
            [REGION, SALES, removed],
            sort_by=[{"column": removed["label"], "ascending": True}],
        )
    )
    config = _config([REGION, SALES, kept])
    merged = merge_form_data_for_update(saved, map_table_config(config), config)
    assert "timeseries_limit_metric" not in merged
    assert _orderby(merged) == [("SUM(sales)", False)]


def test_update_drops_the_sort_with_a_metric_displayed_under_another_label() -> None:
    """The saved sort metric can be the displayed one without its custom label."""
    saved = map_table_config(
        _config([REGION, {**SALES, "label": "Revenue"}, PROFIT], sort_by=["Revenue"])
    )
    unlabeled = map_table_config(_config([REGION, SALES]))["metrics"][0]
    saved["timeseries_limit_metric"] = unlabeled
    assert _orderby(saved) == [("SUM(sales)", False)]
    config = _config([REGION, PROFIT])
    merged = merge_form_data_for_update(saved, map_table_config(config), config)
    assert "timeseries_limit_metric" not in merged
    assert _orderby(merged) == [("Avg Profit", False)]


def test_update_keeps_an_undisplayed_sort_metric() -> None:
    saved = map_table_config(
        _config([REGION, SALES], sort_by=[{"column": "margin", "saved_metric": True}])
    )
    config = _config([REGION, PROFIT])
    merged = merge_form_data_for_update(saved, map_table_config(config), config)
    assert _orderby(merged) == [("margin", False)]


def test_update_drops_an_undisplayed_sort_metric_when_its_label_is_reused() -> None:
    """Two different metrics with one label would make the query fail."""
    saved = map_table_config(
        _config([REGION, SALES], sort_by=[{"column": "margin", "saved_metric": True}])
    )
    config = _config([REGION, {**PROFIT, "label": "margin"}])
    merged = merge_form_data_for_update(saved, map_table_config(config), config)
    assert "timeseries_limit_metric" not in merged


def test_update_to_raw_does_not_carry_the_aggregate_sort() -> None:
    saved = map_table_config(_config([REGION, SALES, PROFIT], sort_by=["profit"]))
    config = _config([REGION])
    merged = merge_form_data_for_update(saved, map_table_config(config), config)
    assert "timeseries_limit_metric" not in merged
    assert _orderby(merged) == []


def test_saved_metric_sort_may_share_a_dimension_name() -> None:
    config = _config(
        [{"name": "margin"}, SALES],
        sort_by=[{"column": "margin", "saved_metric": True}],
    )
    assert map_table_config(config)["timeseries_limit_metric"] == "margin"


@pytest.mark.parametrize("margin_columns", [[], [{**MARGIN, "label": "Margin %"}]])
@pytest.mark.parametrize("label", ["margin", None])
@pytest.mark.parametrize(
    "sort_name,expected", [("margin", "margin"), ("Gross Margin", "margin")]
)
def test_saved_metric_sort_uses_the_name_not_another_metrics_label(
    margin_columns: list[dict[str, Any]],
    label: str | None,
    sort_name: str,
    expected: str,
) -> None:
    revenue = {"name": "revenue", "saved_metric": True, "label": label}
    config = _config(
        [REGION, revenue, *margin_columns],
        sort_by=[{"column": sort_name, "saved_metric": True}],
    )
    dataset = _dataset()
    dataset.available_metrics.append({"name": "revenue", "expression": "SUM(r)"})
    normalized = DatasetValidator.normalize_column_names(config, 1, dataset)
    assert _orderby(map_table_config(normalized)) == [(expected, False)]


def test_plain_sort_still_uses_the_displayed_label() -> None:
    revenue = {"name": "revenue", "saved_metric": True, "label": "margin"}
    form_data = map_table_config(_config([REGION, revenue], sort_by=["margin"]))
    assert _orderby(form_data) == [("revenue", False)]


def test_saved_metric_sort_rejects_the_label_of_an_unsaved_metric() -> None:
    """The query would hold two different metrics named margin."""
    with pytest.raises(ValidationError, match="Change that label"):
        _config(
            [REGION, {**SALES, "label": "margin"}],
            sort_by=[{"column": "margin", "saved_metric": True}],
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("generate_chart", {"dataset_id": 1}),
        ("update_chart", {"identifier": 1}),
        ("update_chart_preview", {"dataset_id": 1}),
        ("generate_explore_link", {"dataset_id": 1}),
    ],
)
async def test_clients_are_told_why_a_sort_is_rejected(
    tool: str, arguments: dict[str, Any]
) -> None:
    """Custom validator text is masked, so the reason must be registered."""
    request = {
        **arguments,
        "config": {
            "chart_type": "table",
            "columns": [REGION, SALES],
            "sort_by": ["region"],
        },
    }
    server = FastMCP("test", middleware=[GlobalErrorHandlerMiddleware()])
    server.add_tool(await mcp.get_tool(tool))
    async with Client(server) as client:
        result = await client.call_tool(
            tool, {"request": request}, raise_on_error=False
        )
    assert result.is_error
    assert "can only be sorted by one of its metrics" in result.content[0].text


def _dataset() -> DatasetContext:
    return DatasetContext(
        id=1,
        table_name="sales",
        schema=None,
        database_name="db",
        available_columns=[
            {"name": name, "type": "FLOAT", "is_temporal": False, "is_numeric": True}
            for name in ("Region", "Sales")
        ],
        available_metrics=[
            {"name": "margin", "expression": "SUM(m)", "verbose_name": "Gross Margin"}
        ],
    )


@pytest.mark.parametrize(
    "column,sort,expected",
    [
        (SALES, "SUM(sales)", "SUM(Sales)"),
        (SALES, "sales", "SUM(Sales)"),
        ({"name": "Gross Margin", "saved_metric": True}, "Gross Margin", "margin"),
    ],
)
def test_normalization_keeps_the_sort_target(
    column: dict[str, Any], sort: str, expected: str
) -> None:
    """Canonicalizing a metric's name must not detach the sort that names it."""
    config = _config([REGION, column], sort_by=[sort])
    normalized = DatasetValidator.normalize_column_names(config, 1, _dataset())
    assert _orderby(map_table_config(normalized)) == [(expected, False)]


def test_undisplayed_sort_metric_is_validated() -> None:
    config = _config([SALES], sort_by=[{"column": "nope", "saved_metric": True}])
    valid, error = DatasetValidator.validate_against_dataset(config, 1, _dataset())
    assert not valid
    assert error is not None
    assert error.error_type == "invalid_saved_metric"


@pytest.mark.parametrize(
    "sort,expected", [({"sort_by": ["margin"]}, None), ({}, "sorting")]
)
def test_semantic_reselection_checks_aggregate_sort(
    sort: dict[str, Any], expected: str | None
) -> None:
    """A repicked sort is proven; an inherited one is reported as sorting."""
    saved = {
        "viz_type": "table",
        "query_mode": "aggregate",
        "metrics": ["sales"],
        "timeseries_limit_metric": "old",
        "order_desc": True,
    }
    config = _config([MARGIN], filters=[], row_limit=1000, **sort)
    merged = merge_form_data_for_update(saved, map_table_config(config), config)
    assert prove_table_reselection(config, config, saved, merged) == expected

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

"""Tests for chart utilities module"""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from superset.constants import NO_TIME_RANGE
from superset.mcp_service.chart.chart_utils import (
    _add_adhoc_filters,
    _ensure_temporal_adhoc_filter,
    _humanize_column,
    _summarize_filters,
    add_xy_sort_config,
    adhoc_filters_to_query_filters,
    configure_temporal_handling,
    create_metric_object,
    generate_chart_name,
    generate_explore_link,
    get_table_chart_type_label,
    is_column_truly_temporal,
    map_config_to_form_data,
    map_filter_operator,
    map_pie_config,
    map_table_config,
    map_xy_config,
    merge_chart_form_data,
    merge_form_data_for_update,
    merge_interactive_pivot_ui_config,
    merge_table_column_config,
    validate_chart_dataset,
)
from superset.mcp_service.chart.plugins.xy import XYChartPlugin
from superset.mcp_service.chart.schemas import (
    AxisConfig,
    ColumnRef,
    FilterConfig,
    LegendConfig,
    PieChartConfig,
    SortByConfig,
    TableChartConfig,
    XYChartConfig,
)
from superset.mcp_service.chart.validation.dataset_validator import DatasetValidator
from superset.mcp_service.common.error_schemas import DatasetContext
from superset.utils.core import ColumnSpec, FilterOperator, GenericDataType


@pytest.mark.parametrize(
    "updates,expected",
    [
        ({}, {"color_scheme": "lyftColors", "row_limit": 42}),
        (
            {"color_scheme": "googleCategory10c", "row_limit": 200},
            {"color_scheme": "googleCategory10c", "row_limit": 200},
        ),
        (
            {"color_scheme": None, "row_limit": 100},
            {"color_scheme": "supersetColors", "row_limit": 100},
        ),
    ],
)
def test_merge_chart_preserves_omitted_defaults(
    updates: dict[str, Any], expected: dict[str, Any]
) -> None:
    config = PieChartConfig(
        dimension=ColumnRef(name="product"),
        metric=ColumnRef(name="revenue", aggregate="SUM"),
        **updates,
    )
    config = DatasetValidator.normalize_column_names(
        config,
        dataset_id=1,
        dataset_context=DatasetContext(
            id=1,
            table_name="sales",
            database_name="db",
            available_columns=[{"name": "Product"}, {"name": "Revenue"}],
            available_metrics=[],
        ),
    )
    assert config.dimension.name == "Product"
    assert config.metric.name == "Revenue"
    new_form_data = map_pie_config(config)
    existing = {
        "viz_type": new_form_data["viz_type"],
        "color_scheme": "lyftColors",
        "row_limit": 42,
    }
    merged = merge_chart_form_data(existing, new_form_data, config)
    assert {key: merged[key] for key in expected} == expected
    assert merged["metric"] == new_form_data["metric"]


@pytest.mark.parametrize(
    "updates,expected",
    [
        ({}, {"color_scheme": "lyftColors", "row_limit": 42}),
        (
            {"color_scheme": "googleCategory10c", "row_limit": 200},
            {"color_scheme": "googleCategory10c", "row_limit": 200},
        ),
    ],
)
def test_merge_bubble_preserves_omitted_defaults(
    updates: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Normalizing a bubble config must not mark unsent fields as set.

    ``merge_chart_form_data`` keeps an omitted color scheme or row limit only
    when the field is absent from ``model_fields_set``. Dumping the config
    without ``exclude_unset`` hands back one where every field is set, so an
    update that mentions neither still resets both.
    """
    from superset.mcp_service.chart.chart_utils import map_bubble_config
    from superset.mcp_service.chart.schemas import BubbleChartConfig

    config = BubbleChartConfig(
        chart_type="bubble_v2",
        entity=ColumnRef(name="product"),
        x=ColumnRef(name="revenue", aggregate="SUM"),
        y=ColumnRef(name="revenue", aggregate="AVG"),
        size=ColumnRef(name="revenue", aggregate="COUNT"),
        **updates,
    )
    config = DatasetValidator.normalize_column_names(
        config,
        dataset_id=1,
        dataset_context=DatasetContext(
            id=1,
            table_name="sales",
            database_name="db",
            available_columns=[{"name": "Product"}, {"name": "Revenue"}],
            available_metrics=[],
        ),
    )
    assert config.entity.name == "Product"
    new_form_data = map_bubble_config(config)
    existing = {
        "viz_type": new_form_data["viz_type"],
        "color_scheme": "lyftColors",
        "row_limit": 42,
    }

    merged = merge_chart_form_data(existing, new_form_data, config)

    assert {key: merged[key] for key in expected} == expected


@pytest.mark.parametrize(
    "updates,expected",
    [
        ({}, {"row_limit": 42}),
        ({"row_limit": 200}, {"row_limit": 200}),
    ],
)
def test_merge_heatmap_preserves_omitted_row_limit(
    updates: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Normalizing a heatmap config must not mark unsent fields as set.

    ``merge_chart_form_data`` keeps an omitted row limit only when the field
    is absent from ``model_fields_set``. Dumping the config without
    ``exclude_unset`` hands back one where every field is set, so an update
    that never mentions the row limit still resets it. (Heatmap has no
    ``color_scheme`` control, so only the row limit applies here.)
    """
    from superset.mcp_service.chart.chart_utils import map_heatmap_config
    from superset.mcp_service.chart.schemas import HeatmapChartConfig
    from superset.mcp_service.common.error_schemas import DatasetContext

    config = HeatmapChartConfig(
        chart_type="heatmap_v2",
        x_axis=ColumnRef(name="product"),
        y_axis=ColumnRef(name="revenue"),
        metric=ColumnRef(name="revenue", aggregate="SUM"),
        **updates,
    )
    config = DatasetValidator.normalize_column_names(
        config,
        dataset_id=1,
        dataset_context=DatasetContext(
            id=1,
            table_name="sales",
            database_name="db",
            available_columns=[{"name": "Product"}, {"name": "Revenue"}],
            available_metrics=[],
        ),
    )
    new_form_data = map_heatmap_config(config)
    existing = {"viz_type": new_form_data["viz_type"], "row_limit": 42}

    merged = merge_chart_form_data(existing, new_form_data, config)

    assert {key: merged[key] for key in expected} == expected


@pytest.mark.parametrize(
    "updates,expected",
    [
        ({}, {"color_scheme": "lyftColors", "row_limit": 42}),
        (
            {"color_scheme": "googleCategory10c", "row_limit": 200},
            {"color_scheme": "googleCategory10c", "row_limit": 200},
        ),
    ],
)
def test_merge_funnel_preserves_omitted_defaults(
    updates: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Normalizing a funnel config must not mark unsent fields as set.

    ``merge_chart_form_data`` keeps an omitted color scheme or row limit only
    when the field is absent from ``model_fields_set``. Dumping the config
    without ``exclude_unset`` hands back one where every field is set, so an
    update that mentions neither still resets both.
    """
    from superset.mcp_service.chart.chart_utils import map_funnel_config
    from superset.mcp_service.chart.schemas import FunnelChartConfig

    config = FunnelChartConfig(
        chart_type="funnel",
        dimension=ColumnRef(name="product"),
        metric=ColumnRef(name="revenue", aggregate="SUM"),
        **updates,
    )
    config = DatasetValidator.normalize_column_names(
        config,
        dataset_id=1,
        dataset_context=DatasetContext(
            id=1,
            table_name="sales",
            database_name="db",
            available_columns=[{"name": "Product"}, {"name": "Revenue"}],
            available_metrics=[],
        ),
    )
    new_form_data = map_funnel_config(config)
    existing = {
        "viz_type": new_form_data["viz_type"],
        "color_scheme": "lyftColors",
        "row_limit": 42,
    }

    merged = merge_chart_form_data(existing, new_form_data, config)

    assert {key: merged[key] for key in expected} == expected


@pytest.mark.parametrize(
    "updates,expected",
    [
        ({}, {"color_scheme": "lyftColors", "row_limit": 42}),
        (
            {"color_scheme": "googleCategory10c", "row_limit": 200},
            {"color_scheme": "googleCategory10c", "row_limit": 200},
        ),
    ],
)
def test_merge_radar_preserves_omitted_defaults(
    updates: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Normalizing a radar config must not mark unsent fields as set.

    ``merge_chart_form_data`` keeps an omitted color scheme or row limit only
    when the field is absent from ``model_fields_set``. A plugin that dumps
    without ``exclude_unset`` hands back a config where every field is set, so
    an update that mentions neither still resets both.
    """
    from superset.mcp_service.chart.chart_utils import map_radar_config
    from superset.mcp_service.chart.schemas import RadarChartConfig

    config = RadarChartConfig(
        chart_type="radar",
        metrics=[ColumnRef(name="revenue", aggregate="SUM")],
        groupby=[ColumnRef(name="product")],
        **updates,
    )
    config = DatasetValidator.normalize_column_names(
        config,
        dataset_id=1,
        dataset_context=DatasetContext(
            id=1,
            table_name="sales",
            database_name="db",
            available_columns=[{"name": "Product"}, {"name": "Revenue"}],
            available_metrics=[],
        ),
    )
    assert config.groupby is not None
    assert config.groupby[0].name == "Product"
    new_form_data = map_radar_config(config)
    existing = {
        "viz_type": new_form_data["viz_type"],
        "color_scheme": "lyftColors",
        "row_limit": 42,
    }

    merged = merge_chart_form_data(existing, new_form_data, config)

    assert {key: merged[key] for key in expected} == expected


@pytest.mark.parametrize(
    "updates,expected",
    [
        (
            {},
            {"color_scheme": "bnbColors", "row_limit": 50, "sort_by_metric": False},
        ),
        (
            {"color_scheme": "googleCategory10c", "row_limit": 200},
            {
                "color_scheme": "googleCategory10c",
                "row_limit": 200,
                "sort_by_metric": False,
            },
        ),
        (
            {"sort_by_metric": True},
            {"color_scheme": "bnbColors", "row_limit": 50, "sort_by_metric": True},
        ),
    ],
)
def test_merge_sankey_preserves_omitted_defaults(
    updates: dict[str, Any], expected: dict[str, Any]
) -> None:
    """A metric-only sankey update must keep the saved sankey controls.

    ``update_chart`` merges through ``merge_form_data_for_update``, which keeps
    an omitted control only when ``SankeyChartConfig`` registers it in
    ``_MODELED_UPDATE_CONTROL_PATHS`` and the field is absent from
    ``model_fields_set``. Normalizing the config must therefore not mark unsent
    fields as set either, or a update that mentions none of them resets the
    row limit, sort flag and color scheme to the schema defaults.
    """
    from superset.mcp_service.chart.chart_utils import map_sankey_config
    from superset.mcp_service.chart.schemas import SankeyChartConfig

    config = SankeyChartConfig(
        chart_type="sankey_v2",
        source=ColumnRef(name="product"),
        target=ColumnRef(name="revenue"),
        metric=ColumnRef(name="revenue", aggregate="SUM"),
        **updates,
    )
    config = DatasetValidator.normalize_column_names(
        config,
        dataset_id=1,
        dataset_context=DatasetContext(
            id=1,
            table_name="sales",
            database_name="db",
            available_columns=[{"name": "Product"}, {"name": "Revenue"}],
            available_metrics=[],
        ),
    )
    new_form_data = map_sankey_config(config)
    existing = {
        "viz_type": new_form_data["viz_type"],
        "source": "Product",
        "target": "Revenue",
        "groupby": ["Product", "Revenue"],
        "metric": "count",
        "color_scheme": "bnbColors",
        "row_limit": 50,
        "sort_by_metric": False,
    }

    merged = merge_form_data_for_update(existing, new_form_data, config)

    assert {key: merged[key] for key in expected} == expected
    assert merged["metric"] == new_form_data["metric"]


@pytest.mark.parametrize("dataset_rebind", [False, True])
def test_merge_chart_defaults_on_viz_change_or_dataset_rebind(
    dataset_rebind: bool,
) -> None:
    config = PieChartConfig(
        dimension=ColumnRef(name="product"),
        metric=ColumnRef(name="revenue", aggregate="SUM"),
    )
    new_form_data = map_pie_config(config)
    existing = {
        "viz_type": new_form_data["viz_type"] if dataset_rebind else "table",
        "color_scheme": "lyftColors",
        "row_limit": 42,
    }
    assert (
        merge_chart_form_data(
            existing, new_form_data, config, dataset_rebind=dataset_rebind
        )
        == new_form_data
    )


class TestGetTableChartTypeLabel:
    """Test user-facing labels for table-family chart types."""

    def test_regular_table_label(self) -> None:
        assert get_table_chart_type_label("table") == "table chart"

    def test_ag_grid_table_label(self) -> None:
        assert get_table_chart_type_label("ag-grid-table") == (
            "interactive table chart"
        )

    def test_non_table_viz_type_has_no_label(self) -> None:
        assert get_table_chart_type_label("echarts_timeseries_bar") is None

    def test_unknown_viz_type_has_no_label(self) -> None:
        assert get_table_chart_type_label("my-custom-chart") is None

    def test_missing_viz_type_has_no_label(self) -> None:
        assert get_table_chart_type_label(None) is None


class TestCreateMetricObject:
    """Test create_metric_object function"""

    def test_create_metric_object_with_aggregate(self) -> None:
        """Test creating metric object with specified aggregate"""
        col = ColumnRef(name="revenue", aggregate="SUM", label="Total Revenue")
        result = create_metric_object(col)

        assert isinstance(result, dict)
        assert result["aggregate"] == "SUM"
        assert result["column"]["column_name"] == "revenue"
        assert result["label"] == "Total Revenue"
        assert result["optionName"] == "metric_revenue"
        assert result["expressionType"] == "SIMPLE"

    def test_create_metric_object_normalizes_stddev_var_shorthand(self) -> None:
        """
        Pre-SIP "STDDEV"/"VAR" shorthand is normalized to the real,
        unambiguous aggregate names ("STDDEV_SAMP"/"VAR_SAMP") this chart
        can actually query -- see docs/sip/median-stddev-variance-aggregates.md.
        Before this, a chart built with "STDDEV"/"VAR" always errored at
        query time, since that name was never a real Superset aggregate.
        """
        stddev_col = ColumnRef(name="price", aggregate="STDDEV", label="Std Dev")
        result = create_metric_object(stddev_col)
        assert isinstance(result, dict)
        assert result["aggregate"] == "STDDEV_SAMP"

        var_col = ColumnRef(name="price", aggregate="VAR", label="Variance")
        result = create_metric_object(var_col)
        assert isinstance(result, dict)
        assert result["aggregate"] == "VAR_SAMP"

    def test_create_metric_object_default_aggregate(self) -> None:
        """Test creating metric object with default aggregate"""
        col = ColumnRef(name="orders")
        result = create_metric_object(col)

        assert isinstance(result, dict)
        assert result["aggregate"] == "SUM"
        assert result["column"]["column_name"] == "orders"
        assert result["label"] == "SUM(orders)"
        assert result["optionName"] == "metric_orders"

    def test_create_metric_object_saved_metric_returns_string(self) -> None:
        """Test that saved metrics return a plain string metric name"""
        col = ColumnRef(name="total_revenue", saved_metric=True)
        result = create_metric_object(col)

        assert result == "total_revenue"
        assert isinstance(result, str)

    def test_create_metric_object_saved_metric_ignores_aggregate(self) -> None:
        """Test that saved metrics ignore aggregate even if somehow set"""
        col = ColumnRef(name="total_revenue", saved_metric=True, aggregate="SUM")
        result = create_metric_object(col)

        # saved_metric validator clears aggregate, result is plain string
        assert result == "total_revenue"


class TestMapFilterOperator:
    """Test map_filter_operator function"""

    def test_map_filter_operators(self) -> None:
        """Test mapping of various filter operators"""
        assert map_filter_operator("=") == "=="
        assert map_filter_operator(">") == ">"
        assert map_filter_operator("<") == "<"
        assert map_filter_operator(">=") == ">="
        assert map_filter_operator("<=") == "<="
        assert map_filter_operator("!=") == "!="

    def test_map_filter_operators_pattern_matching(self) -> None:
        """Test mapping of pattern matching operators"""
        assert map_filter_operator("LIKE") == "LIKE"
        assert map_filter_operator("ILIKE") == "ILIKE"
        assert map_filter_operator("NOT LIKE") == "NOT LIKE"

    def test_map_filter_operators_set(self) -> None:
        """Test mapping of set operators"""
        assert map_filter_operator("IN") == "IN"
        assert map_filter_operator("NOT IN") == "NOT IN"

    def test_map_filter_operator_unknown(self) -> None:
        """Test mapping of unknown operator returns original"""
        assert map_filter_operator("UNKNOWN") == "UNKNOWN"


class TestMergeTableColumnConfig:
    def test_currency_update_keeps_the_number_format(self) -> None:
        currency = {"symbol": "AUTO", "symbolPosition": "prefix"}
        existing = {
            "viz_type": "table",
            "column_config": {"Revenue": {"d3NumberFormat": ",.2f"}},
        }
        updated = {
            "viz_type": "table",
            "column_config": {"Revenue": {"currencyFormat": currency}},
        }

        merge_table_column_config(existing, updated)

        assert updated["column_config"] == {
            "Revenue": {"d3NumberFormat": ",.2f", "currencyFormat": currency}
        }

    def test_partial_update_preserves_other_labels_and_settings(self) -> None:
        existing = {
            "viz_type": "table",
            "column_config": {
                "Revenue": {"columnWidth": 80, "visible": False},
                "Region": {"customColumnName": "Sales region"},
            },
        }
        updated = {
            "viz_type": "table",
            "column_config": {
                "Revenue": {"columnWidth": 120, "d3NumberFormat": "$,.2f"}
            },
        }

        merge_table_column_config(existing, updated)

        assert updated["column_config"] == {
            "Revenue": {
                "columnWidth": 120,
                "d3NumberFormat": "$,.2f",
                "visible": False,
            },
            "Region": {"customColumnName": "Sales region"},
        }

    def test_omitted_preserves_and_explicit_empty_clears(self) -> None:
        existing = {
            "viz_type": "table",
            "column_config": {"Revenue": {"columnWidth": 80}},
        }
        omitted: dict[str, Any] = {"viz_type": "table"}
        explicit_empty: dict[str, Any] = {
            "viz_type": "table",
            "column_config": {},
        }

        merge_table_column_config(existing, omitted)
        merge_table_column_config(existing, explicit_empty)

        assert omitted["column_config"] == existing["column_config"]
        assert explicit_empty["column_config"] == {}

    @pytest.mark.parametrize("existing_viz_type", ["line", None])
    def test_does_not_copy_config_from_non_table_chart(
        self, existing_viz_type: str | None
    ) -> None:
        existing = {
            "viz_type": existing_viz_type,
            "column_config": {"Revenue": {"columnWidth": 80}},
        }
        updated: dict[str, Any] = {"viz_type": "table"}

        merge_table_column_config(existing, updated)

        assert "column_config" not in updated

    def test_does_not_copy_config_to_non_table_chart(self) -> None:
        existing = {
            "viz_type": "table",
            "column_config": {"Revenue": {"columnWidth": 80}},
        }
        updated: dict[str, Any] = {"viz_type": "line"}

        merge_table_column_config(existing, updated)

        assert "column_config" not in updated


class TestMergeInteractivePivotUiConfig:
    @pytest.mark.parametrize(
        "existing_viz_type,updated_viz_type",
        [
            ("ag-grid-pivot-table", "pivot_table_v2"),
            ("pivot_table_v2", "ag-grid-pivot-table"),
        ],
    )
    def test_does_not_cross_visualization_types(
        self, existing_viz_type: str, updated_viz_type: str
    ) -> None:
        updated = {
            "viz_type": updated_viz_type,
            "pivot_table_state": {"rowGroup": {"groupColIds": ["new"]}},
        }

        merge_interactive_pivot_ui_config(
            {
                "viz_type": existing_viz_type,
                "pivot_table_state": {"filter": {"filterModel": {}}},
            },
            updated,
        )

        assert "filter" not in updated["pivot_table_state"]

    def test_preserves_ui_only_formatting_when_omitted(self) -> None:
        existing = {
            "viz_type": "ag-grid-pivot-table",
            "column_config": {"Revenue": {"d3NumberFormat": "$,.2f"}},
            "conditional_formatting": [
                {"column": "Revenue", "operator": ">", "targetValue": 1000}
            ],
        }
        updated: dict[str, Any] = {
            "viz_type": "ag-grid-pivot-table",
            "pivot_table_state": {},
        }

        merge_interactive_pivot_ui_config(existing, updated)

        assert updated["column_config"] == existing["column_config"]
        assert updated["conditional_formatting"] == existing["conditional_formatting"]

    def test_merges_state_with_new_declarative_sections_winning(self) -> None:
        existing = {
            "viz_type": "ag-grid-pivot-table",
            "pivot_table_state": {
                "sort": {"sortModel": [{"colId": "Revenue", "sort": "desc"}]},
                "rowGroup": {"groupColIds": ["old_region"]},
            },
        }
        updated = {
            "viz_type": "ag-grid-pivot-table",
            "pivot_table_state": {
                "rowGroup": {"groupColIds": ["region"]},
                "pivot": {"pivotMode": True, "pivotColIds": ["quarter"]},
            },
        }

        merge_interactive_pivot_ui_config(existing, updated)

        assert updated["pivot_table_state"] == {
            "sort": {"sortModel": [{"colId": "Revenue", "sort": "desc"}]},
            "rowGroup": {"groupColIds": ["region"]},
            "pivot": {"pivotMode": True, "pivotColIds": ["quarter"]},
        }


class TestMapTableConfig:
    """Test map_table_config function"""

    def test_map_table_config_basic(self) -> None:
        """Test basic table config mapping with aggregated columns"""
        config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="product", aggregate="COUNT"),
                ColumnRef(name="revenue", aggregate="SUM"),
            ],
        )

        result = map_table_config(config)

        assert result["viz_type"] == "table"
        assert result["query_mode"] == "aggregate"
        # Aggregated columns should be in metrics, not all_columns
        assert "all_columns" not in result
        assert len(result["metrics"]) == 2
        assert result["metrics"][0]["aggregate"] == "COUNT"
        assert result["metrics"][1]["aggregate"] == "SUM"

    def test_map_table_config_raw_columns(self) -> None:
        """Test table config mapping with raw columns (no aggregates)"""
        config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="product"),
                ColumnRef(name="category"),
            ],
        )

        result = map_table_config(config)

        assert result["viz_type"] == "table"
        assert result["query_mode"] == "raw"
        # Raw columns should be in all_columns
        assert result["all_columns"] == ["product", "category"]
        assert "metrics" not in result

    def test_map_table_config_with_filters(self) -> None:
        """Test table config mapping with filters"""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="product")],
            filters=[FilterConfig(column="status", op="=", value="active")],
        )

        result = map_table_config(config)

        assert "adhoc_filters" in result
        assert len(result["adhoc_filters"]) == 1
        filter_obj = result["adhoc_filters"][0]
        assert filter_obj["subject"] == "status"
        assert filter_obj["operator"] == "=="
        assert filter_obj["comparator"] == "active"
        assert filter_obj["expressionType"] == "SIMPLE"

    def test_map_table_config_with_like_filter(self) -> None:
        """Test table config mapping with LIKE filter for pattern matching"""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="name")],
            filters=[FilterConfig(column="name", op="LIKE", value="%mario%")],
        )

        result = map_table_config(config)

        assert "adhoc_filters" in result
        assert len(result["adhoc_filters"]) == 1
        filter_obj = result["adhoc_filters"][0]
        assert filter_obj["subject"] == "name"
        assert filter_obj["operator"] == "LIKE"
        assert filter_obj["comparator"] == "%mario%"
        assert filter_obj["expressionType"] == "SIMPLE"

    def test_map_table_config_with_ilike_filter(self) -> None:
        """Test table config mapping with ILIKE filter for case-insensitive matching"""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="name")],
            filters=[FilterConfig(column="name", op="ILIKE", value="%mario%")],
        )

        result = map_table_config(config)

        assert "adhoc_filters" in result
        filter_obj = result["adhoc_filters"][0]
        assert filter_obj["operator"] == "ILIKE"
        assert filter_obj["comparator"] == "%mario%"

    def test_map_table_config_with_in_filter(self) -> None:
        """Test table config mapping with IN filter for list matching"""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="platform")],
            filters=[
                FilterConfig(
                    column="platform", op="IN", value=["Wii", "PS3", "Xbox360"]
                )
            ],
        )

        result = map_table_config(config)

        assert "adhoc_filters" in result
        filter_obj = result["adhoc_filters"][0]
        assert filter_obj["subject"] == "platform"
        assert filter_obj["operator"] == "IN"
        assert filter_obj["comparator"] == ["Wii", "PS3", "Xbox360"]

    def test_map_table_config_with_not_in_filter(self) -> None:
        """Test table config mapping with NOT IN filter"""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="status")],
            filters=[
                FilterConfig(
                    column="status", op="NOT IN", value=["archived", "deleted"]
                )
            ],
        )

        result = map_table_config(config)

        assert "adhoc_filters" in result
        filter_obj = result["adhoc_filters"][0]
        assert filter_obj["operator"] == "NOT IN"
        assert filter_obj["comparator"] == ["archived", "deleted"]

    def test_map_table_config_with_mixed_filters(self) -> None:
        """Test table config mapping with mixed filter operators"""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="name"), ColumnRef(name="sales")],
            filters=[
                FilterConfig(column="platform", op="=", value="Wii"),
                FilterConfig(column="name", op="ILIKE", value="%mario%"),
                FilterConfig(column="genre", op="IN", value=["Sports", "Racing"]),
            ],
        )

        result = map_table_config(config)

        assert len(result["adhoc_filters"]) == 3
        assert result["adhoc_filters"][0]["operator"] == "=="
        assert result["adhoc_filters"][1]["operator"] == "ILIKE"
        assert result["adhoc_filters"][1]["comparator"] == "%mario%"
        assert result["adhoc_filters"][2]["operator"] == "IN"
        assert result["adhoc_filters"][2]["comparator"] == ["Sports", "Racing"]

    def test_map_table_config_with_sort(self) -> None:
        """Bare strings default to descending."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="product")],
            sort_by=["product", "revenue"],
        )

        result = map_table_config(config)
        assert result["order_by_cols"] == ['["product", false]', '["revenue", false]']

    def test_map_table_config_with_sort_direction(self) -> None:
        """SortByConfig entries honor the explicit ascending flag."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="product")],
            sort_by=[
                SortByConfig(column="product", ascending=True),
                SortByConfig(column="revenue", ascending=False),
                "category",
            ],
        )

        result = map_table_config(config)
        assert result["order_by_cols"] == [
            '["product", true]',
            '["revenue", false]',
            '["category", false]',
        ]

    def test_map_table_config_ag_grid_table(self) -> None:
        """Test table config mapping with AG Grid Interactive Table viz_type"""
        config = TableChartConfig(
            chart_type="table",
            viz_type="ag-grid-table",
            columns=[
                ColumnRef(name="product_line"),
                ColumnRef(name="sales", aggregate="SUM", label="Total Sales"),
            ],
        )

        result = map_table_config(config)

        # AG Grid tables use 'ag-grid-table' viz_type
        assert result["viz_type"] == "ag-grid-table"
        assert result["query_mode"] == "aggregate"
        assert len(result["metrics"]) == 1
        assert result["metrics"][0]["aggregate"] == "SUM"
        # Non-aggregated columns should be in groupby
        assert "groupby" in result
        assert "product_line" in result["groupby"]

    def test_map_table_config_ag_grid_raw_mode(self) -> None:
        """Test AG Grid table with raw columns (no aggregates)"""
        config = TableChartConfig(
            chart_type="table",
            viz_type="ag-grid-table",
            columns=[
                ColumnRef(name="product_line"),
                ColumnRef(name="category"),
                ColumnRef(name="region"),
            ],
        )

        result = map_table_config(config)

        assert result["viz_type"] == "ag-grid-table"
        assert result["query_mode"] == "raw"
        assert result["all_columns"] == ["product_line", "category", "region"]
        assert "metrics" not in result

    def test_map_table_config_default_viz_type(self) -> None:
        """Test that default viz_type is 'table' not 'ag-grid-table'"""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="product")],
        )

        result = map_table_config(config)

        assert result["viz_type"] == "table"

    def test_map_table_config_row_limit(self) -> None:
        """Test that row_limit is mapped to form_data."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="product")],
            row_limit=500,
        )

        result = map_table_config(config)

        assert result["row_limit"] == 500

    def test_map_table_config_supports_null_filter(self) -> None:
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="optional_value")],
            filters=[FilterConfig(column="optional_value", op="IS NOT NULL")],
        )

        result = map_table_config(config)

        assert result["adhoc_filters"] == [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "optional_value",
                "operator": "IS NOT NULL",
                "comparator": None,
            }
        ]

    def test_map_table_config_default_row_limit(self) -> None:
        """Test that default row_limit is mapped to form_data."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="product", aggregate="SUM")],
        )

        result = map_table_config(config)

        assert result["row_limit"] == 1000

    def test_map_table_config_saved_metric_as_metric(self) -> None:
        """Test that saved metrics are routed to metrics, not raw columns."""
        config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="product_line"),
                ColumnRef(name="total_revenue", saved_metric=True),
            ],
        )

        result = map_table_config(config)

        assert result["query_mode"] == "aggregate"
        assert result["metrics"] == ["total_revenue"]
        assert "product_line" in result["groupby"]

    def test_map_table_config_saved_metric_only(self) -> None:
        """Test table with only saved metrics (no raw columns)."""
        config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="total_revenue", saved_metric=True),
                ColumnRef(name="avg_order_value", saved_metric=True),
            ],
        )

        result = map_table_config(config)

        assert result["query_mode"] == "aggregate"
        assert result["metrics"] == ["total_revenue", "avg_order_value"]
        assert "all_columns" not in result

    def test_map_table_config_explicit_raw_mode(self) -> None:
        """Test that explicit query_mode='raw' forces raw mode."""
        config = TableChartConfig(
            chart_type="table",
            query_mode="raw",
            columns=[
                ColumnRef(name="product"),
                ColumnRef(name="category"),
            ],
        )

        result = map_table_config(config)

        assert result["viz_type"] == "table"
        assert result["query_mode"] == "raw"
        assert result["all_columns"] == ["product", "category"]
        assert result["columns"] == ["product", "category"]
        assert "metrics" not in result

    def test_map_table_config_explicit_raw_mode_ignores_aggregates(self) -> None:
        """Test that explicit query_mode='raw' ignores aggregate settings on columns."""
        config = TableChartConfig(
            chart_type="table",
            query_mode="raw",
            columns=[
                ColumnRef(name="product"),
                ColumnRef(name="sales", aggregate="SUM"),
            ],
        )

        result = map_table_config(config)

        assert result["query_mode"] == "raw"
        # Both columns treated as raw; aggregate setting on "sales" is ignored
        assert result["all_columns"] == ["product", "sales"]
        assert result["columns"] == ["product", "sales"]
        assert "metrics" not in result

    def test_map_table_config_explicit_aggregate_mode(self) -> None:
        """Test that explicit query_mode='aggregate' uses inference logic."""
        config = TableChartConfig(
            chart_type="table",
            query_mode="aggregate",
            columns=[
                ColumnRef(name="product"),
                ColumnRef(name="revenue", aggregate="SUM"),
            ],
        )

        result = map_table_config(config)

        assert result["query_mode"] == "aggregate"
        assert len(result["metrics"]) == 1
        assert result["metrics"][0]["aggregate"] == "SUM"
        assert "product" in result["groupby"]


class TestAddAdhocFilters:
    """Test _add_adhoc_filters helper function"""

    def test_adds_filters_to_form_data(self) -> None:
        """Test that filters are correctly added to form_data."""
        form_data: dict[str, Any] = {}
        filters = [
            FilterConfig(column="region", op="=", value="US"),
            FilterConfig(column="year", op=">", value=2020),
        ]

        _add_adhoc_filters(form_data, filters)

        assert "adhoc_filters" in form_data
        assert len(form_data["adhoc_filters"]) == 2
        assert form_data["adhoc_filters"][0]["subject"] == "region"
        assert form_data["adhoc_filters"][0]["operator"] == "=="
        assert form_data["adhoc_filters"][1]["subject"] == "year"
        assert form_data["adhoc_filters"][1]["operator"] == ">"

    def test_no_filters_does_nothing(self) -> None:
        """Test that None filters leave form_data unchanged."""
        form_data: dict[str, Any] = {"viz_type": "table"}

        _add_adhoc_filters(form_data, None)

        assert "adhoc_filters" not in form_data

    def test_empty_list_does_nothing(self) -> None:
        """Test that empty filter list leaves form_data unchanged."""
        form_data: dict[str, Any] = {"viz_type": "table"}

        _add_adhoc_filters(form_data, [])

        assert "adhoc_filters" not in form_data


class TestMapXYConfig:
    """Test map_xy_config function"""

    def test_map_xy_config_line_chart(self) -> None:
        """Test XY config mapping for line chart"""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="line",
        )

        result = map_xy_config(config)

        assert result["viz_type"] == "echarts_timeseries_line"
        assert result["x_axis"] == "date"
        assert len(result["metrics"]) == 1
        assert result["metrics"][0]["aggregate"] == "SUM"

    def test_map_xy_config_with_groupby(self) -> None:
        """Test XY config mapping with group by"""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue")],
            kind="bar",
            group_by=ColumnRef(name="region"),
        )

        result = map_xy_config(config)

        assert result["viz_type"] == "echarts_timeseries_bar"
        assert result["groupby"] == ["region"]

    def test_map_xy_config_with_axes(self) -> None:
        """Test XY config mapping with axis configurations"""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue")],
            kind="area",
            x_axis=AxisConfig(title="Date", format="%Y-%m-%d"),
            y_axis=AxisConfig(title="Revenue", scale="log", format="$,.2f"),
        )

        result = map_xy_config(config)

        assert result["viz_type"] == "echarts_area"
        assert result["x_axis_title"] == "Date"
        assert result["x_axis_format"] == "%Y-%m-%d"
        assert result["y_axis_title"] == "Revenue"
        assert result["y_axis_format"] == "$,.2f"
        assert result["y_axis_scale"] == "log"

    def test_map_xy_config_with_legend(self) -> None:
        """Test XY config mapping with legend configuration"""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue")],
            kind="scatter",
            legend=LegendConfig(show=False, position="top"),
        )

        result = map_xy_config(config)

        assert result["viz_type"] == "echarts_timeseries_scatter"
        assert result["show_legend"] is False
        assert result["legendOrientation"] == "top"

    def test_map_xy_config_with_legend_orientation(self) -> None:
        config = XYChartConfig.model_validate(
            {
                "chart_type": "xy",
                "x": {"name": "date"},
                "y": [{"name": "revenue", "aggregate": "SUM"}],
                "show_legend": True,
                "legend_orientation": "bottom",
            }
        )

        result = map_xy_config(config)

        assert config.legend is not None
        assert config.legend.show is True
        assert result["legendOrientation"] == "bottom"

    def test_map_xy_config_with_color_scheme(self) -> None:
        """color_scheme propagates to form_data when set."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue")],
            kind="line",
            color_scheme="lyftColors",
        )

        result = map_xy_config(config)

        assert result["color_scheme"] == "lyftColors"

    def test_map_xy_config_without_color_scheme(self) -> None:
        """color_scheme key omitted when not set, leaving Superset default."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue")],
            kind="line",
        )

        result = map_xy_config(config)

        assert "color_scheme" not in result

    def test_map_xy_config_with_time_grain_month(self) -> None:
        """Test XY config mapping with monthly time grain"""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="order_date"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="bar",
            time_grain="P1M",
        )

        result = map_xy_config(config)

        assert result["viz_type"] == "echarts_timeseries_bar"
        assert result["x_axis"] == "order_date"
        assert result["time_grain_sqla"] == "P1M"

    def test_map_xy_config_with_time_grain_day(self) -> None:
        """Test XY config mapping with daily time grain"""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="created_at"),
            y=[ColumnRef(name="count", aggregate="COUNT")],
            kind="line",
            time_grain="P1D",
        )

        result = map_xy_config(config)

        assert result["viz_type"] == "echarts_timeseries_line"
        assert result["x_axis"] == "created_at"
        assert result["time_grain_sqla"] == "P1D"

    def test_map_xy_config_with_time_grain_hour(self) -> None:
        """Test XY config mapping with hourly time grain"""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="timestamp"),
            y=[ColumnRef(name="requests", aggregate="SUM")],
            kind="area",
            time_grain="PT1H",
        )

        result = map_xy_config(config)

        assert result["time_grain_sqla"] == "PT1H"

    def test_map_xy_config_without_time_grain(self) -> None:
        """Test XY config mapping without time grain (should not set time_grain_sqla)"""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue")],
            kind="line",
        )

        result = map_xy_config(config)

        assert "time_grain_sqla" not in result

    def test_map_xy_config_with_time_grain_and_groupby(self) -> None:
        """Test XY config mapping with time grain and group by"""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="order_date"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="line",
            time_grain="P1W",
            group_by=ColumnRef(name="category"),
        )

        result = map_xy_config(config)

        assert result["time_grain_sqla"] == "P1W"
        assert result["groupby"] == ["category"]
        assert result["x_axis"] == "order_date"

    def test_map_xy_config_bar_horizontal_orientation(self) -> None:
        """Test XY config mapping for horizontal bar chart"""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="department"),
            y=[ColumnRef(name="headcount", aggregate="SUM")],
            kind="bar",
            orientation="horizontal",
        )

        result = map_xy_config(config)

        assert result["viz_type"] == "echarts_timeseries_bar"
        assert result["orientation"] == "horizontal"

    def test_map_xy_config_bar_vertical_orientation(self) -> None:
        """Test XY config mapping for vertical bar chart (explicit)"""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
            orientation="vertical",
        )

        result = map_xy_config(config)

        assert result["viz_type"] == "echarts_timeseries_bar"
        assert result["orientation"] == "vertical"

    def test_map_xy_config_bar_no_orientation(self) -> None:
        """Test XY config mapping for bar chart without orientation."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
        )

        result = map_xy_config(config)

        assert result["viz_type"] == "echarts_timeseries_bar"
        assert "orientation" not in result

    def test_map_xy_config_line_orientation_ignored(self) -> None:
        """Test that orientation is ignored for non-bar chart types"""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="line",
            orientation="horizontal",
        )

        result = map_xy_config(config)

        assert result["viz_type"] == "echarts_timeseries_line"
        assert "orientation" not in result

    def test_map_xy_config_bar_horizontal_with_stacked(self) -> None:
        """Test horizontal bar chart with stacked option"""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="department"),
            y=[ColumnRef(name="headcount", aggregate="SUM")],
            kind="bar",
            orientation="horizontal",
            stacked=True,
            group_by=ColumnRef(name="level"),
        )

        result = map_xy_config(config)

        assert result["viz_type"] == "echarts_timeseries_bar"
        assert result["orientation"] == "horizontal"
        assert result["stack"] == "Stack"
        assert result["groupby"] == ["level"]

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_map_xy_config_with_filters(self, mock_is_temporal) -> None:
        """Test that filters are mapped to adhoc_filters in XY form_data."""
        mock_is_temporal.return_value = True
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="line",
            filters=[FilterConfig(column="region", op="=", value="US")],
        )

        result = map_xy_config(config)

        assert "adhoc_filters" in result
        # User filter + auto-added TEMPORAL_RANGE filter for temporal x-axis
        assert len(result["adhoc_filters"]) == 2
        assert result["adhoc_filters"][0]["subject"] == "region"
        assert result["adhoc_filters"][0]["operator"] == "=="
        assert result["adhoc_filters"][0]["comparator"] == "US"
        assert result["adhoc_filters"][1]["operator"] == "TEMPORAL_RANGE"
        assert result["adhoc_filters"][1]["subject"] == "date"

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_map_xy_config_row_limit(self, mock_is_temporal) -> None:
        """Test that row_limit is mapped to form_data."""
        mock_is_temporal.return_value = True
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="line",
            row_limit=250,
        )

        result = map_xy_config(config)

        assert result["row_limit"] == 250

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_map_xy_config_default_row_limit(self, mock_is_temporal) -> None:
        """Test that default row_limit is mapped to form_data."""
        mock_is_temporal.return_value = True
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="bar",
        )

        result = map_xy_config(config)

        assert result["row_limit"] == 10000

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_map_xy_config_series_limit(self, mock_is_temporal) -> None:
        """Test that series_limit is mapped to form_data when set."""
        mock_is_temporal.return_value = True
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="line",
            group_by=[ColumnRef(name="region")],
            series_limit=10,
        )

        result = map_xy_config(config)

        assert result["series_limit"] == 10

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_map_xy_config_no_series_limit_by_default(self, mock_is_temporal) -> None:
        """Test that series_limit is omitted from form_data when not set."""
        mock_is_temporal.return_value = True
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="line",
        )

        result = map_xy_config(config)

        assert "series_limit" not in result

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_map_xy_config_saved_metric(self, mock_is_temporal: Any) -> None:
        """Test XY config with saved metric emits string in metrics list"""
        mock_is_temporal.return_value = True
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="order_date"),
            y=[ColumnRef(name="total_revenue", saved_metric=True)],
            kind="line",
        )

        result = map_xy_config(config, dataset_id=1)

        assert result["metrics"] == ["total_revenue"]

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_map_xy_config_mixed_saved_and_adhoc_metrics(
        self, mock_is_temporal: Any
    ) -> None:
        """Test XY config with both saved and ad-hoc metrics"""
        mock_is_temporal.return_value = True
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="order_date"),
            y=[
                ColumnRef(name="total_revenue", saved_metric=True),
                ColumnRef(name="quantity", aggregate="SUM"),
            ],
            kind="line",
        )

        result = map_xy_config(config, dataset_id=1)

        assert len(result["metrics"]) == 2
        assert result["metrics"][0] == "total_revenue"
        assert isinstance(result["metrics"][1], dict)
        assert result["metrics"][1]["aggregate"] == "SUM"


class TestMapConfigToFormData:
    """Test map_config_to_form_data function"""

    def test_map_table_config_type(self) -> None:
        """Test mapping table config type"""
        config = TableChartConfig(chart_type="table", columns=[ColumnRef(name="test")])
        result = map_config_to_form_data(config)
        assert result["viz_type"] == "table"

    def test_map_xy_config_type(self) -> None:
        """Test mapping XY config type"""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue")],
            kind="line",
        )
        result = map_config_to_form_data(config)
        assert result["viz_type"] == "echarts_timeseries_line"

    def test_map_unsupported_config_type(self) -> None:
        """Test mapping unsupported config type raises error"""
        with pytest.raises(ValueError, match="Unsupported config type"):
            map_config_to_form_data("invalid_config")  # type: ignore

    @patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    )
    @patch("superset.daos.dataset.DatasetDAO.find_by_id_or_uuid")
    def test_map_xy_config_x_none_defaults_to_main_dttm_col(
        self, mock_find_by_id_or_uuid: Any, mock_is_temporal: Any
    ) -> None:
        """When x is None, map_xy_config resolves it from dataset.main_dttm_col."""
        mock_dataset = MagicMock()
        mock_dataset.main_dttm_col = "order_date"
        mock_find_by_id_or_uuid.return_value = mock_dataset

        config = XYChartConfig(
            chart_type="xy",
            x=None,
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="bar",
        )

        result = map_xy_config(config, dataset_id=42)

        assert result["x_axis"] == "order_date"
        mock_find_by_id_or_uuid.assert_called_once_with("42")

    @patch("superset.daos.dataset.DatasetDAO.find_by_id_or_uuid")
    def test_map_xy_config_x_none_reuses_dataset_for_temporal_check(
        self, mock_find_by_id_or_uuid: Any
    ) -> None:
        """The main_dttm_col fallback and the is_column_truly_temporal guard
        must share a single dataset lookup rather than each re-querying
        DatasetDAO for the same dataset_id (mirrors the dedup fix applied to
        map_big_number_config's _resolve_big_number_temporal_column)."""

        mock_column = MagicMock()
        mock_column.column_name = "order_date"
        mock_column.type = "TIMESTAMP"

        mock_db_engine_spec = MagicMock()
        mock_db_engine_spec.get_column_spec.return_value = ColumnSpec(
            sqla_type=MagicMock(),
            generic_type=GenericDataType.TEMPORAL,
            is_dttm=False,
        )
        mock_database = MagicMock()
        mock_database.db_engine_spec = mock_db_engine_spec

        mock_dataset = MagicMock()
        mock_dataset.main_dttm_col = "order_date"
        mock_dataset.columns = [mock_column]
        mock_dataset.database = mock_database
        mock_find_by_id_or_uuid.return_value = mock_dataset

        config = XYChartConfig(
            chart_type="xy",
            x=None,
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="bar",
        )

        result = map_xy_config(config, dataset_id=42)

        assert result["x_axis"] == "order_date"
        mock_find_by_id_or_uuid.assert_called_once_with("42")

    def test_map_xy_config_x_none_no_dataset_id_raises(self) -> None:
        """When x is None and no dataset_id, raise ValueError."""
        config = XYChartConfig(
            chart_type="xy",
            x=None,
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="line",
        )

        with pytest.raises(ValueError, match="x-axis column is required"):
            map_xy_config(config, dataset_id=None)

    @patch("superset.daos.dataset.DatasetDAO.find_by_id_or_uuid")
    def test_map_xy_config_x_none_no_main_dttm_col_raises(
        self, mock_find_by_id_or_uuid: Any
    ) -> None:
        """When x is None and dataset has no main_dttm_col, raise ValueError."""
        mock_dataset = MagicMock()
        mock_dataset.main_dttm_col = None
        mock_find_by_id_or_uuid.return_value = mock_dataset

        config = XYChartConfig(
            chart_type="xy",
            x=None,
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="line",
        )

        with pytest.raises(ValueError, match="no primary datetime column"):
            map_xy_config(config, dataset_id=42)


class TestGenerateChartName:
    """Test generate_chart_name function"""

    def test_table_no_aggregates(self) -> None:
        """Table without aggregates uses column names."""
        config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="product"),
                ColumnRef(name="revenue"),
            ],
        )

        result = generate_chart_name(config)
        assert result == "Product, Revenue Table"

    def test_table_no_aggregates_with_dataset_name(self) -> None:
        """Table without aggregates includes dataset name when available."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="product")],
        )

        result = generate_chart_name(config, dataset_name="Orders")
        assert result == "Orders Records"

    def test_table_with_aggregates(self) -> None:
        """Table with aggregates produces a summary name."""
        config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="product"),
                ColumnRef(name="revenue", aggregate="SUM"),
            ],
        )

        result = generate_chart_name(config)
        assert result == "Sum(Revenue) Summary"

    def test_name_collapses_repeated_underscores(self) -> None:
        """Generated names keep single spaces for double-underscore names."""
        config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="order__region"),
                ColumnRef(name="order__total", aggregate="SUM"),
            ],
            filters=[FilterConfig(column="ship__country", op="=", value="US")],
        )

        result = generate_chart_name(config)
        assert result == "Sum(Order Total) Summary \u2013 Ship Country US"

    def test_line_chart_over_time(self) -> None:
        """Line chart without group_by uses 'Over Time' format."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="order_date"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="line",
        )

        result = generate_chart_name(config)
        assert result == "Sum(Revenue) Over Time"

    def test_bar_chart_by_dimension(self) -> None:
        """Bar chart uses 'by [X]' format."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="product_category"),
            y=[ColumnRef(name="order_count", aggregate="COUNT")],
            kind="bar",
        )

        result = generate_chart_name(config)
        assert result == "Count(Order Count) by Product Category"

    def test_line_chart_with_group_by(self) -> None:
        """Line chart with group_by uses 'by [group]' format."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="line",
            group_by=ColumnRef(name="sales_rep"),
        )

        result = generate_chart_name(config)
        assert result == "Sum(Revenue) by Sales Rep"

    def test_scatter_plot(self) -> None:
        """Scatter plot uses 'Y vs X' format."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="age"),
            y=[ColumnRef(name="income")],
            kind="scatter",
        )

        result = generate_chart_name(config)
        assert result == "Income vs Age"

    def test_time_grain_in_context(self) -> None:
        """Time grain is appended as context."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="line",
            time_grain="P1M",
        )

        result = generate_chart_name(config)
        assert result == "Sum(Revenue) Over Time \u2013 Monthly"

    def test_filter_context(self) -> None:
        """Filters are appended as context."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="product")],
            filters=[FilterConfig(column="region", op="=", value="West")],
        )

        result = generate_chart_name(config, dataset_name="Orders")
        assert result == "Orders Records \u2013 Region West"

    def test_name_truncation(self) -> None:
        """Names exceeding 60 chars are truncated."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[
                ColumnRef(
                    name="very_long_metric_name_that_goes_on_and_on", aggregate="SUM"
                )
            ],
            kind="line",
            group_by=ColumnRef(name="another_very_long_dimension_name_here"),
        )

        result = generate_chart_name(config)
        assert len(result) <= 60

    def test_unsupported_config_type(self) -> None:
        """Unsupported config type returns generic name."""
        result = generate_chart_name("invalid_config")
        assert result == "Chart"

    def test_custom_labels_used(self) -> None:
        """Column labels are preferred over names."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="ds", label="Date"),
            y=[ColumnRef(name="cnt", aggregate="COUNT", label="Order Count")],
            kind="bar",
        )

        result = generate_chart_name(config)
        assert result == "Order Count by Date"


class TestGenerateExploreLink:
    """Test generate_explore_link function"""

    @pytest.mark.parametrize("source_type", ["query", "saved_query", "future_family"])
    def test_other_source_families_keep_identity_without_writes(
        self, source_type: str
    ) -> None:
        """Non-table sources fall back without table lookup or cached state."""
        lookup: MagicMock
        permalink: MagicMock
        form_data_command: MagicMock
        with (
            patch(
                "superset.mcp_service.chart.chart_utils.get_superset_base_url",
                return_value="https://superset.example.com",
            ),
            patch("superset.daos.dataset.DatasetDAO.find_by_id") as lookup,
            patch(
                "superset.commands.explore.permalink.create.CreateExplorePermalinkCommand"
            ) as permalink,
            patch(
                "superset.mcp_service.commands.create_form_data.MCPCreateFormDataCommand"
            ) as form_data_command,
        ):
            result: str = generate_explore_link(
                17, {"viz_type": "table"}, datasource_type=source_type
            )
        assert result == (
            "https://superset.example.com/explore/"
            f"?datasource_type={source_type}&datasource_id=17"
        )
        lookup.assert_not_called()
        permalink.assert_not_called()
        form_data_command.assert_not_called()

    @patch("superset.mcp_service.chart.chart_utils.get_superset_base_url")
    def test_generate_explore_link_uses_base_url(self, mock_get_base_url) -> None:
        """Test that generate_explore_link uses the configured base URL"""
        from urllib.parse import urlparse

        mock_get_base_url.return_value = "https://superset.example.com"
        form_data = {"viz_type": "table", "metrics": ["count"]}

        # Mock dataset not found to trigger fallback URL
        with patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=None):
            result = generate_explore_link("123", form_data)

        # Should use the configured base URL - use urlparse to avoid CodeQL warning
        parsed_url = urlparse(result)
        expected_netloc = "superset.example.com"
        assert parsed_url.scheme == "https"
        assert parsed_url.netloc == expected_netloc
        assert "/explore/" in parsed_url.path
        assert "datasource_id=123" in result

    @patch("superset.mcp_service.chart.chart_utils.get_superset_base_url")
    def test_generate_explore_link_fallback_url(self, mock_get_base_url) -> None:
        """Test generate_explore_link returns fallback URL when dataset not found"""
        mock_get_base_url.return_value = "http://localhost:9001"
        form_data = {"viz_type": "table"}

        with patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=None):
            result = generate_explore_link("999", form_data)

        assert (
            result
            == "http://localhost:9001/explore/?datasource_type=table&datasource_id=999"
        )

    @patch("superset.mcp_service.chart.chart_utils.get_superset_base_url")
    @patch("superset.mcp_service.commands.create_form_data.MCPCreateFormDataCommand")
    def test_generate_explore_link_with_form_data_key(
        self, mock_command, mock_get_base_url
    ) -> None:
        """Test generate_explore_link creates form_data_key when dataset exists"""
        from superset.explore.permalink.exceptions import (
            ExplorePermalinkCreateFailedError,
        )

        mock_get_base_url.return_value = "http://localhost:9001"
        mock_command.return_value.run.return_value = "test_form_data_key"

        # Mock dataset exists; force the durable-permalink path to fail so the
        # function falls back to the ephemeral form_data_key.
        mock_dataset = type("Dataset", (), {"id": 123})()
        with (
            patch(
                "superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_dataset
            ),
            patch(
                "superset.commands.explore.permalink.create."
                "CreateExplorePermalinkCommand.run",
                side_effect=ExplorePermalinkCreateFailedError("permalink unavailable"),
            ),
        ):
            result = generate_explore_link(123, {"viz_type": "table"})

        assert (
            result == "http://localhost:9001/explore/?form_data_key=test_form_data_key"
        )
        mock_command.assert_called_once()

    @patch("superset.mcp_service.chart.chart_utils.get_superset_base_url")
    @patch("superset.mcp_service.commands.create_form_data.MCPCreateFormDataCommand")
    def test_generate_explore_link_prefer_permalink_false(
        self, mock_command, mock_get_base_url
    ) -> None:
        """prefer_permalink=False skips the permalink path and returns a
        form_data_key URL, so preview callers that re-parse the key keep working."""
        mock_get_base_url.return_value = "http://localhost:9001"
        mock_command.return_value.run.return_value = "test_form_data_key"

        mock_dataset = type("Dataset", (), {"id": 123})()
        with (
            patch(
                "superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_dataset
            ),
            patch(
                "superset.commands.explore.permalink.create."
                "CreateExplorePermalinkCommand.run"
            ) as mock_permalink,
        ):
            result = generate_explore_link(
                123, {"viz_type": "table"}, prefer_permalink=False
            )

        assert (
            result == "http://localhost:9001/explore/?form_data_key=test_form_data_key"
        )
        mock_command.assert_called_once()
        mock_permalink.assert_not_called()

    @patch("superset.mcp_service.chart.chart_utils.get_superset_base_url")
    def test_generate_explore_link_exception_handling(self, mock_get_base_url) -> None:
        """Test generate_explore_link handles SQLAlchemy exceptions gracefully"""
        from sqlalchemy.exc import SQLAlchemyError

        mock_get_base_url.return_value = "http://localhost:9001"

        # Mock SQLAlchemy exception during dataset lookup
        with patch(
            "superset.daos.dataset.DatasetDAO.find_by_id",
            side_effect=SQLAlchemyError("DB error"),
        ):
            result = generate_explore_link("123", {"viz_type": "table"})

        # Should fallback to basic URL
        assert (
            result
            == "http://localhost:9001/explore/?datasource_type=table&datasource_id=123"
        )


class TestCriticalBugFixes:
    """Test critical bug fixes for chart utilities."""

    def test_time_series_aggregation_fix(self) -> None:
        """Test that time series charts preserve temporal dimension."""
        config = XYChartConfig(
            chart_type="xy",
            kind="line",
            x=ColumnRef(name="order_date"),
            y=[ColumnRef(name="sales", aggregate="SUM", label="Total Sales")],
        )

        form_data = map_xy_config(config)

        assert form_data["x_axis"] == "order_date"

        # Verify the fix: groupby should not duplicate x_axis
        # This prevents the "Duplicate column/metric labels" error
        assert "groupby" not in form_data or "order_date" not in form_data.get(
            "groupby", []
        )

        assert form_data["viz_type"] == "echarts_timeseries_line"

    def test_time_series_with_explicit_group_by(self) -> None:
        """Test time series with explicit group_by different from x_axis."""
        config = XYChartConfig(
            chart_type="xy",
            kind="line",
            x=ColumnRef(name="order_date"),
            y=[ColumnRef(name="sales", aggregate="SUM", label="Total Sales")],
            group_by=ColumnRef(name="category"),
        )

        form_data = map_xy_config(config)

        assert form_data["x_axis"] == "order_date"

        # Verify groupby only contains the explicit group_by, not x_axis
        assert form_data.get("groupby") == ["category"]
        assert "order_date" not in form_data.get("groupby", [])

    def test_duplicate_label_prevention(self) -> None:
        """Test that duplicate column/metric labels are prevented."""
        # This configuration would previously cause:
        # "Duplicate column/metric labels: 'price_each'"
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="price_each", label="Price Each"),  # Custom label
            y=[
                ColumnRef(name="sales", aggregate="SUM", label="Total Sales"),
                ColumnRef(name="quantity", aggregate="COUNT", label="Order Count"),
            ],
            group_by=ColumnRef(name="price_each"),  # Same column as x_axis
            kind="line",
        )

        form_data = map_xy_config(config)

        assert form_data["x_axis"] == "price_each"

        # Verify the fix: groupby is empty because group_by == x_axis
        # This prevents the duplicate label error
        assert "groupby" not in form_data or not form_data["groupby"]

    def test_metric_object_creation_with_labels(self) -> None:
        """Test that metric objects are created correctly with proper labels."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[
                ColumnRef(name="sales", aggregate="SUM", label="Total Sales"),
                ColumnRef(name="profit", aggregate="AVG"),  # No custom label
            ],
            kind="bar",
        )

        form_data = map_xy_config(config)

        metrics = form_data["metrics"]
        assert len(metrics) == 2

        # First metric with custom label
        assert metrics[0]["label"] == "Total Sales"
        assert metrics[0]["aggregate"] == "SUM"
        assert metrics[0]["column"]["column_name"] == "sales"

        # Second metric with auto-generated label
        assert metrics[1]["label"] == "AVG(profit)"
        assert metrics[1]["aggregate"] == "AVG"
        assert metrics[1]["column"]["column_name"] == "profit"

    def test_chart_type_mapping_comprehensive(self) -> None:
        """Test that chart types are mapped correctly to Superset viz types."""
        test_cases = [
            ("line", "echarts_timeseries_line"),
            ("bar", "echarts_timeseries_bar"),
            ("area", "echarts_area"),
            ("scatter", "echarts_timeseries_scatter"),
        ]

        for kind, expected_viz_type in test_cases:
            config = XYChartConfig(
                chart_type="xy",
                x=ColumnRef(name="date"),
                y=[ColumnRef(name="value", aggregate="SUM")],
                kind=kind,
            )

            form_data = map_xy_config(config)
            assert form_data["viz_type"] == expected_viz_type


class TestIsColumnTrulyTemporal:
    """Test is_column_truly_temporal function using db_engine_spec"""

    def _create_mock_dataset(
        self,
        column_name: str,
        column_type: str,
        generic_type: GenericDataType,
        is_dttm: bool = False,
        python_date_format: str | None = None,
    ):
        """Helper to create a mock dataset with proper db_engine_spec"""
        mock_column = MagicMock()
        mock_column.column_name = column_name
        mock_column.type = column_type
        mock_column.is_dttm = is_dttm
        mock_column.python_date_format = python_date_format

        mock_db_engine_spec = MagicMock()
        mock_column_spec = ColumnSpec(
            sqla_type=MagicMock(), generic_type=generic_type, is_dttm=False
        )
        mock_db_engine_spec.get_column_spec.return_value = mock_column_spec

        mock_database = MagicMock()
        mock_database.db_engine_spec = mock_db_engine_spec

        mock_dataset = MagicMock()
        mock_dataset.columns = [mock_column]
        mock_dataset.database = mock_database

        return mock_dataset

    def test_returns_true_when_no_dataset_id(self) -> None:
        """Test returns True (default) when dataset_id is None"""
        result = is_column_truly_temporal("year", None)
        assert result is True

    @patch("superset.daos.dataset.DatasetDAO")
    def test_returns_true_when_dataset_not_found(self, mock_dao) -> None:
        """Test returns True when dataset is not found"""
        mock_dao.find_by_id_or_uuid.return_value = None
        result = is_column_truly_temporal("year", 123)
        assert result is True

    @patch("superset.daos.dataset.DatasetDAO")
    def test_returns_false_for_numeric_column(self, mock_dao) -> None:
        """Test returns False for NUMERIC generic type (e.g., BIGINT)"""
        mock_dataset = self._create_mock_dataset(
            "year", "BIGINT", GenericDataType.NUMERIC
        )
        mock_dao.find_by_id_or_uuid.return_value = mock_dataset

        result = is_column_truly_temporal("year", 123)
        assert result is False

    @patch("superset.daos.dataset.DatasetDAO")
    def test_returns_false_for_integer_column(self, mock_dao) -> None:
        """Test returns False for INTEGER column (NUMERIC generic type)"""
        mock_dataset = self._create_mock_dataset(
            "month", "INTEGER", GenericDataType.NUMERIC
        )
        mock_dao.find_by_id_or_uuid.return_value = mock_dataset

        result = is_column_truly_temporal("month", 123)
        assert result is False

    @patch("superset.daos.dataset.DatasetDAO")
    def test_returns_true_for_temporal_column(self, mock_dao) -> None:
        """Test returns True for TEMPORAL generic type (e.g., TIMESTAMP)"""
        mock_dataset = self._create_mock_dataset(
            "created_at", "TIMESTAMP", GenericDataType.TEMPORAL
        )
        mock_dao.find_by_id_or_uuid.return_value = mock_dataset

        result = is_column_truly_temporal("created_at", 123)
        assert result is True

    @patch("superset.daos.dataset.DatasetDAO")
    def test_returns_true_for_date_column(self, mock_dao) -> None:
        """Test returns True for DATE column (TEMPORAL generic type)"""
        mock_dataset = self._create_mock_dataset(
            "order_date", "DATE", GenericDataType.TEMPORAL
        )
        mock_dao.find_by_id_or_uuid.return_value = mock_dataset

        result = is_column_truly_temporal("order_date", 123)
        assert result is True

    @patch("superset.daos.dataset.DatasetDAO")
    def test_case_insensitive_column_name_lookup(self, mock_dao) -> None:
        """Test column name lookup is case insensitive"""
        mock_dataset = self._create_mock_dataset(
            "Year", "BIGINT", GenericDataType.NUMERIC
        )
        mock_dao.find_by_id_or_uuid.return_value = mock_dataset

        result = is_column_truly_temporal("year", 123)
        assert result is False

    @pytest.mark.parametrize("reverse", [False, True])
    @patch("superset.daos.dataset.DatasetDAO")
    def test_exact_temporal_case_twin_wins_regardless_orm_order(
        self, mock_dao, reverse: bool
    ) -> None:
        """The exact ORM column, not the first folded twin, controls its type."""
        temporal = MagicMock(
            column_name="eventtime",
            type="TIMESTAMP",
            is_dttm=True,
            python_date_format=None,
        )
        text = MagicMock(
            column_name="EventTime",
            type="VARCHAR",
            is_dttm=False,
            python_date_format=None,
        )
        columns = [temporal, text]
        if reverse:
            columns.reverse()
        db_engine_spec = MagicMock()
        db_engine_spec.get_column_spec.side_effect = lambda type_: ColumnSpec(
            sqla_type=MagicMock(),
            generic_type=(
                GenericDataType.TEMPORAL
                if type_ == "TIMESTAMP"
                else GenericDataType.STRING
            ),
            is_dttm=False,
        )
        mock_dao.find_by_id_or_uuid.return_value = MagicMock(
            columns=columns,
            database=MagicMock(db_engine_spec=db_engine_spec),
        )

        assert is_column_truly_temporal("eventtime", 123) is True
        assert is_column_truly_temporal("EventTime", 123) is False
        assert is_column_truly_temporal("EVENTTIME", 123) is False

    @patch("superset.daos.dataset.DatasetDAO")
    def test_unicode_casefold_temporal_lookup(self, mock_dao) -> None:
        mock_dataset = self._create_mock_dataset(
            "Straße", "TIMESTAMP", GenericDataType.TEMPORAL
        )
        mock_dao.find_by_id_or_uuid.return_value = mock_dataset

        assert is_column_truly_temporal("STRASSE", 123) is True

    @patch("superset.daos.dataset.DatasetDAO")
    def test_returns_true_on_value_error(self, mock_dao) -> None:
        """Test returns True (default) when ValueError occurs"""
        mock_dao.find_by_id_or_uuid.side_effect = ValueError("Invalid ID")
        result = is_column_truly_temporal("year", 123)
        assert result is True

    @patch("superset.daos.dataset.DatasetDAO")
    def test_returns_true_on_attribute_error(self, mock_dao) -> None:
        """Test returns True (default) when AttributeError occurs"""
        mock_dao.find_by_id_or_uuid.side_effect = AttributeError("Missing attribute")
        result = is_column_truly_temporal("year", 123)
        assert result is True

    @patch("superset.daos.dataset.DatasetDAO")
    def test_handles_uuid_dataset_id(self, mock_dao) -> None:
        """Test handles UUID string as dataset_id"""
        mock_dataset = self._create_mock_dataset(
            "year", "BIGINT", GenericDataType.NUMERIC
        )
        mock_dao.find_by_id_or_uuid.return_value = mock_dataset

        result = is_column_truly_temporal("year", "abc-123-uuid")
        assert result is False
        mock_dao.find_by_id_or_uuid.assert_called_with("abc-123-uuid")

    @patch("superset.daos.dataset.DatasetDAO")
    def test_falls_back_to_is_dttm_when_no_column_spec(self, mock_dao) -> None:
        """Test falls back to is_dttm flag when get_column_spec returns None"""
        from unittest.mock import MagicMock

        mock_column = MagicMock()
        mock_column.column_name = "year"
        mock_column.type = "UNKNOWN_TYPE"
        mock_column.is_dttm = False

        mock_db_engine_spec = MagicMock()
        mock_db_engine_spec.get_column_spec.return_value = None

        mock_database = MagicMock()
        mock_database.db_engine_spec = mock_db_engine_spec

        mock_dataset = MagicMock()
        mock_dataset.columns = [mock_column]
        mock_dataset.database = mock_database
        mock_dao.find_by_id_or_uuid.return_value = mock_dataset

        result = is_column_truly_temporal("year", 123)
        assert result is False

    @patch("superset.daos.dataset.DatasetDAO")
    def test_falls_back_to_is_dttm_when_no_type(self, mock_dao) -> None:
        """Test falls back to is_dttm flag when column has no type"""
        from unittest.mock import MagicMock

        mock_column = MagicMock()
        mock_column.column_name = "year"
        mock_column.type = None
        mock_column.is_dttm = True

        mock_dataset = MagicMock()
        mock_dataset.columns = [mock_column]
        mock_dao.find_by_id_or_uuid.return_value = mock_dataset

        result = is_column_truly_temporal("year", 123)
        assert result is True

    @patch("superset.daos.dataset.DatasetDAO")
    def test_returns_true_for_varchar_ds_column_with_is_dttm_and_date_format(
        self, mock_dao
    ) -> None:
        """VARCHAR 'ds' column explicitly marked is_dttm with a date format
        (e.g. Hive/Presto string partition column) should be treated as
        temporal, mirroring TableColumn.is_temporal in Superset core."""
        mock_dataset = self._create_mock_dataset(
            "ds",
            "VARCHAR",
            GenericDataType.STRING,
            is_dttm=True,
            python_date_format="%Y-%m-%d",
        )
        mock_dao.find_by_id_or_uuid.return_value = mock_dataset

        result = is_column_truly_temporal("ds", 123)
        assert result is True

    @patch("superset.daos.dataset.DatasetDAO")
    def test_returns_true_for_varchar_ds_column_with_is_dttm_no_date_format(
        self, mock_dao
    ) -> None:
        """VARCHAR column marked is_dttm without a python_date_format is
        still trusted as temporal -- only NUMERIC columns require a date
        format before being trusted (guards against name-based
        misdetection like a plain integer 'year' column)."""
        mock_dataset = self._create_mock_dataset(
            "ds", "VARCHAR", GenericDataType.STRING, is_dttm=True
        )
        mock_dao.find_by_id_or_uuid.return_value = mock_dataset

        result = is_column_truly_temporal("ds", 123)
        assert result is True

    @patch("superset.daos.dataset.DatasetDAO")
    def test_returns_false_for_varchar_column_without_is_dttm(self, mock_dao) -> None:
        """A plain VARCHAR column not marked temporal stays non-temporal."""
        mock_dataset = self._create_mock_dataset(
            "description", "VARCHAR", GenericDataType.STRING, is_dttm=False
        )
        mock_dao.find_by_id_or_uuid.return_value = mock_dataset

        result = is_column_truly_temporal("description", 123)
        assert result is False

    @patch("superset.daos.dataset.DatasetDAO")
    def test_returns_false_for_numeric_column_with_is_dttm_no_date_format(
        self, mock_dao
    ) -> None:
        """A numeric 'year' column mis-flagged is_dttm=True by naming
        heuristics, with no python_date_format to parse it, is still
        rejected to avoid an invalid DATE_TRUNC on a numeric column."""
        mock_dataset = self._create_mock_dataset(
            "year", "BIGINT", GenericDataType.NUMERIC, is_dttm=True
        )
        mock_dao.find_by_id_or_uuid.return_value = mock_dataset

        result = is_column_truly_temporal("year", 123)
        assert result is False

    @patch("superset.daos.dataset.DatasetDAO")
    def test_returns_true_for_numeric_column_with_is_dttm_and_date_format(
        self, mock_dao
    ) -> None:
        """A numeric epoch column explicitly marked is_dttm with a
        python_date_format (e.g. 'epoch_s') is trusted as temporal."""
        mock_dataset = self._create_mock_dataset(
            "created_epoch",
            "BIGINT",
            GenericDataType.NUMERIC,
            is_dttm=True,
            python_date_format="epoch_s",
        )
        mock_dao.find_by_id_or_uuid.return_value = mock_dataset

        result = is_column_truly_temporal("created_epoch", 123)
        assert result is True


class TestConfigureTemporalHandling:
    """Test configure_temporal_handling function"""

    def test_temporal_column_with_time_grain(self) -> None:
        """Test temporal column sets time_grain_sqla and granularity_sqla"""
        form_data: dict[str, Any] = {"x_axis": "order_date"}
        configure_temporal_handling(form_data, x_is_temporal=True, time_grain="P1M")
        assert form_data["time_grain_sqla"] == "P1M"
        assert form_data["granularity_sqla"] == "order_date"

    def test_temporal_column_without_time_grain(self) -> None:
        """Test temporal column sets granularity_sqla but not time_grain_sqla"""
        form_data: dict[str, Any] = {"x_axis": "order_date"}
        configure_temporal_handling(form_data, x_is_temporal=True, time_grain=None)
        assert "time_grain_sqla" not in form_data
        assert form_data["granularity_sqla"] == "order_date"

    def test_non_temporal_column_sets_categorical_config(self) -> None:
        """Test non-temporal column sets categorical configuration"""
        form_data: dict[str, Any] = {}
        configure_temporal_handling(form_data, x_is_temporal=False, time_grain=None)

        assert form_data["x_axis_sort_series_type"] == "name"
        assert form_data["x_axis_sort_series_ascending"] is True
        assert form_data["time_grain_sqla"] is None
        assert form_data["granularity_sqla"] is None

    def test_non_temporal_column_ignores_time_grain(self) -> None:
        """Test non-temporal column ignores time_grain parameter"""
        form_data: dict[str, Any] = {}
        configure_temporal_handling(form_data, x_is_temporal=False, time_grain="P1M")

        # Should still set categorical config, not time_grain
        assert form_data["time_grain_sqla"] is None
        assert form_data["x_axis_sort_series_type"] == "name"


class TestMapXYConfigWithNonTemporalColumn:
    """Test map_xy_config with non-temporal columns (DATE_TRUNC fix)"""

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_non_temporal_column_disables_time_grain(self, mock_is_temporal) -> None:
        """Test non-temporal column sets categorical config"""
        mock_is_temporal.return_value = False

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="year"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
        )

        result = map_xy_config(config, dataset_id=123)

        assert result["x_axis"] == "year"
        assert result["x_axis_sort_series_type"] == "name"
        assert result["x_axis_sort_series_ascending"] is True
        assert result["time_grain_sqla"] is None
        assert result["granularity_sqla"] is None

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_temporal_column_allows_time_grain(self, mock_is_temporal) -> None:
        """Test temporal column allows time_grain to be set"""
        mock_is_temporal.return_value = True

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="created_at"),
            y=[ColumnRef(name="count", aggregate="COUNT")],
            kind="line",
            time_grain="P1W",
        )

        result = map_xy_config(config, dataset_id=123)

        assert result["x_axis"] == "created_at"
        assert result["time_grain_sqla"] == "P1W"
        assert result["granularity_sqla"] == "created_at"
        assert "x_axis_sort_series_type" not in result
        # Temporal x-axis should have a TEMPORAL_RANGE adhoc filter
        temporal_filters = [
            f
            for f in result.get("adhoc_filters", [])
            if f.get("operator") == "TEMPORAL_RANGE"
        ]
        assert len(temporal_filters) == 1
        assert temporal_filters[0]["subject"] == "created_at"

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_non_temporal_ignores_time_grain_param(self, mock_is_temporal) -> None:
        """Test non-temporal column ignores time_grain even if specified"""
        mock_is_temporal.return_value = False

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="year"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
            time_grain="P1M",  # This should be ignored for non-temporal
        )

        result = map_xy_config(config, dataset_id=123)

        # time_grain_sqla should be None, not P1M
        assert result["time_grain_sqla"] is None
        assert result["x_axis_sort_series_type"] == "name"


class TestEnsureTemporalAdhocFilter:
    """Test _ensure_temporal_adhoc_filter helper and its integration in map_xy_config"""

    def test_adds_filter_to_empty_form_data(self) -> None:
        """Test adds TEMPORAL_RANGE filter when no adhoc_filters exist"""
        form_data: dict[str, Any] = {}
        _ensure_temporal_adhoc_filter(form_data, "order_date")

        assert len(form_data["adhoc_filters"]) == 1
        f = form_data["adhoc_filters"][0]
        assert f["operator"] == FilterOperator.TEMPORAL_RANGE.value
        assert f["subject"] == "order_date"
        assert f["comparator"] == NO_TIME_RANGE
        assert f["expressionType"] == "SIMPLE"
        assert f["clause"] == "WHERE"

    def test_appends_to_existing_filters(self) -> None:
        """Test appends temporal filter after existing user filters"""
        form_data: dict[str, Any] = {
            "adhoc_filters": [
                {"subject": "region", "operator": "==", "comparator": "US"}
            ]
        }
        _ensure_temporal_adhoc_filter(form_data, "order_date")

        assert len(form_data["adhoc_filters"]) == 2
        assert form_data["adhoc_filters"][0]["subject"] == "region"
        assert (
            form_data["adhoc_filters"][1]["operator"]
            == FilterOperator.TEMPORAL_RANGE.value
        )

    def test_does_not_duplicate_existing_temporal_filter(self) -> None:
        """Test skips adding if a TEMPORAL_RANGE filter already exists for the column"""
        form_data: dict[str, Any] = {
            "adhoc_filters": [
                {
                    "subject": "order_date",
                    "operator": FilterOperator.TEMPORAL_RANGE.value,
                    "comparator": "Last 7 days",
                }
            ]
        }
        _ensure_temporal_adhoc_filter(form_data, "order_date")

        # Should still be just 1 filter (no duplicate)
        assert len(form_data["adhoc_filters"]) == 1

    def test_adds_filter_for_different_column(self) -> None:
        """Test adds filter when existing temporal filter is on a different column"""
        form_data: dict[str, Any] = {
            "adhoc_filters": [
                {
                    "subject": "created_at",
                    "operator": FilterOperator.TEMPORAL_RANGE.value,
                    "comparator": NO_TIME_RANGE,
                }
            ]
        }
        _ensure_temporal_adhoc_filter(form_data, "order_date")

        assert len(form_data["adhoc_filters"]) == 2

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_temporal_x_axis_adds_filter_in_map_xy(self, mock_is_temporal) -> None:
        """Test map_xy_config adds TEMPORAL_RANGE filter for temporal x-axis"""
        mock_is_temporal.return_value = True
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="order_date"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="bar",
        )

        result = map_xy_config(config, dataset_id=123)

        temporal_filters = [
            f
            for f in result.get("adhoc_filters", [])
            if f.get("operator") == FilterOperator.TEMPORAL_RANGE.value
        ]
        assert len(temporal_filters) == 1
        assert temporal_filters[0]["subject"] == "order_date"
        assert temporal_filters[0]["comparator"] == NO_TIME_RANGE

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_non_temporal_x_axis_no_temporal_filter(self, mock_is_temporal) -> None:
        """Test non-temporal x-axis skips TEMPORAL_RANGE filter"""
        mock_is_temporal.return_value = False
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="year"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
        )

        result = map_xy_config(config, dataset_id=123)

        temporal_filters = [
            f
            for f in result.get("adhoc_filters", [])
            if f.get("operator") == FilterOperator.TEMPORAL_RANGE.value
        ]
        assert len(temporal_filters) == 0


class TestFilterConfigValidation:
    """Test FilterConfig validation for new operators"""

    def test_like_operator_with_wildcard(self) -> None:
        """Test LIKE operator accepts string with % wildcards"""
        f = FilterConfig(column="name", op="LIKE", value="%mario%")
        assert f.op == "LIKE"
        assert f.value == "%mario%"

    def test_ilike_operator(self) -> None:
        """Test ILIKE operator accepts string value"""
        f = FilterConfig(column="name", op="ILIKE", value="%Mario%")
        assert f.op == "ILIKE"
        assert f.value == "%Mario%"

    def test_not_like_operator(self) -> None:
        """Test NOT LIKE operator accepts string value"""
        f = FilterConfig(column="name", op="NOT LIKE", value="%test%")
        assert f.op == "NOT LIKE"

    def test_in_operator_with_list(self) -> None:
        """Test IN operator accepts list of values"""
        f = FilterConfig(column="platform", op="IN", value=["Wii", "PS3", "Xbox360"])
        assert f.op == "IN"
        assert f.value == ["Wii", "PS3", "Xbox360"]

    def test_not_in_operator_with_list(self) -> None:
        """Test NOT IN operator accepts list of values"""
        f = FilterConfig(column="status", op="NOT IN", value=["archived", "deleted"])
        assert f.op == "NOT IN"
        assert f.value == ["archived", "deleted"]

    def test_in_operator_rejects_scalar_value(self) -> None:
        """Test IN operator rejects non-list value"""
        with pytest.raises(ValueError, match="requires a list of values"):
            FilterConfig(column="platform", op="IN", value="Wii")

    def test_not_in_operator_rejects_scalar_value(self) -> None:
        """Test NOT IN operator rejects non-list value"""
        with pytest.raises(ValueError, match="requires a list of values"):
            FilterConfig(column="status", op="NOT IN", value="active")

    def test_equals_operator_rejects_list_value(self) -> None:
        """Test = operator rejects list value"""
        with pytest.raises(ValueError, match="requires a single value, not a list"):
            FilterConfig(column="name", op="=", value=["a", "b"])

    def test_like_operator_rejects_list_value(self) -> None:
        """Test LIKE operator rejects list value"""
        with pytest.raises(ValueError, match="requires a single value, not a list"):
            FilterConfig(column="name", op="LIKE", value=["%a%", "%b%"])

    def test_in_operator_with_numeric_list(self) -> None:
        """Test IN operator with numeric values"""
        f = FilterConfig(column="year", op="IN", value=[2020, 2021, 2022])
        assert f.value == [2020, 2021, 2022]

    def test_in_operator_with_empty_list(self) -> None:
        """Test IN operator with empty list"""
        f = FilterConfig(column="platform", op="IN", value=[])
        assert f.value == []


class TestValidateChartDataset:
    """Test validate_chart_dataset function"""

    @patch("superset.mcp_service.auth.has_dataset_access")
    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    def test_validate_chart_dataset_no_datasource_id(
        self, mock_find: MagicMock, mock_access: MagicMock
    ) -> None:
        """A chart with no datasource_id returns invalid result."""
        result = validate_chart_dataset(None)
        assert not result.is_valid
        assert result.dataset_id is None
        assert "no dataset reference" in (result.error or "").lower()
        mock_find.assert_not_called()

    @patch("superset.mcp_service.auth.has_dataset_access")
    @patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=None)
    def test_validate_chart_dataset_deleted_dataset(
        self, mock_find: MagicMock, mock_access: MagicMock
    ) -> None:
        """Chart whose dataset was deleted returns invalid result."""
        result = validate_chart_dataset(42)
        assert not result.is_valid
        assert result.dataset_id == 42
        assert "deleted" in (result.error or "").lower()

    @patch("superset.mcp_service.auth.has_dataset_access")
    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    def test_validate_chart_dataset_database_error_hides_exception_text(
        self, mock_find: MagicMock, mock_access: MagicMock
    ) -> None:
        """A database failure returns a host message, not the driver text."""
        from sqlalchemy.exc import OperationalError

        mock_find.side_effect = OperationalError(
            "password=hunter2 host=db.internal", None, Exception("boom")
        )
        result = validate_chart_dataset(42)
        assert not result.is_valid
        assert result.dataset_id == 42
        assert "hunter2" not in (result.error or "")
        assert "db.internal" not in (result.error or "")
        assert "Error validating dataset (ID: 42)" in (result.error or "")
        assert "A database error occurred" in (result.error or "")

    @patch("superset.mcp_service.auth.has_dataset_access", return_value=True)
    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    def test_validate_chart_dataset_valid(
        self, mock_find: MagicMock, mock_access: MagicMock
    ) -> None:
        """Valid chart with accessible dataset returns valid result."""
        dataset = MagicMock()
        dataset.table_name = "my_table"
        dataset.sql = None
        mock_find.return_value = dataset
        result = validate_chart_dataset(7)
        assert result.is_valid
        assert result.dataset_id == 7
        assert result.dataset_name == "my_table"
        assert result.warnings == []
        # check_access=True keeps the DatasourceFilter base filter and the RBAC check.
        mock_find.assert_called_once_with(7, skip_base_filter=False)
        mock_access.assert_called_once_with(dataset)

    @patch("superset.mcp_service.auth.has_dataset_access")
    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    def test_validate_chart_dataset_no_access_check_is_existence_only(
        self, mock_find: MagicMock, mock_access: MagicMock
    ) -> None:
        """check_access=False (embedded guests) resolves the dataset with the base
        filter skipped and never runs the RBAC check. DatasetDAO's DatasourceFilter
        returns nothing for a principal without datasource grants, so leaving it on
        would turn the existence check into an access check and deny every guest."""
        dataset = MagicMock(table_name="orders", sql=None)
        mock_find.return_value = dataset
        result = validate_chart_dataset(7, check_access=False)
        assert result.is_valid
        mock_find.assert_called_once_with(7, skip_base_filter=True)
        mock_access.assert_not_called()

    @patch("superset.mcp_service.auth.has_dataset_access", return_value=True)
    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    def test_validate_chart_dataset_virtual_warns(
        self, mock_find: MagicMock, mock_access: MagicMock
    ) -> None:
        """Virtual dataset emits a warning."""
        dataset = MagicMock()
        dataset.table_name = "virt_ds"
        dataset.sql = "SELECT 1"
        mock_find.return_value = dataset
        result = validate_chart_dataset(10)
        assert result.is_valid
        assert len(result.warnings) == 1
        assert "virtual" in result.warnings[0].lower()

    @patch("superset.mcp_service.auth.has_dataset_access")
    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    def test_validate_chart_dataset_sqlalchemy_error(
        self, mock_find: MagicMock, mock_access: MagicMock
    ) -> None:
        """SQLAlchemy errors are caught and produce an invalid result."""
        from sqlalchemy.exc import SQLAlchemyError

        mock_find.side_effect = SQLAlchemyError("connection lost")
        result = validate_chart_dataset(99)
        assert not result.is_valid
        assert result.dataset_id == 99
        assert "error" in (result.error or "").lower()

    @patch(
        "superset.mcp_service.chart.chart_utils.get_superset_base_url",
        return_value="http://localhost:8088",
    )
    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    def test_generate_explore_link_sqlalchemy_error(
        self,
        mock_find: MagicMock,
        mock_base_url: MagicMock,
    ) -> None:
        """SQLAlchemy errors in generate_explore_link fall back to basic URL."""
        from sqlalchemy.exc import SQLAlchemyError

        mock_find.side_effect = SQLAlchemyError("db gone")
        url = generate_explore_link(5, {"viz_type": "table"})
        assert "datasource_id=5" in url


class TestAdhocFiltersToQueryFilters:
    """Tests for adhoc_filters_to_query_filters conversion."""

    def test_converts_simple_filters(self) -> None:
        adhoc = [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "genre",
                "operator": "==",
                "comparator": "Action",
            }
        ]
        result = adhoc_filters_to_query_filters(adhoc)
        assert result == [{"col": "genre", "op": "==", "val": "Action"}]

    def test_keeps_the_grain_of_a_drilled_bucket(self) -> None:
        """A chart saved from a Drill by compares its time bucket by grain."""
        adhoc = [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "order_date",
                "operator": "==",
                "comparator": 1072915200000,
                "timeGrain": "P1M",
            }
        ]
        assert adhoc_filters_to_query_filters(adhoc) == [
            {"col": "order_date", "op": "==", "val": 1072915200000, "grain": "P1M"}
        ]

    def test_converts_multiple_filters(self) -> None:
        adhoc = [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "genre",
                "operator": "==",
                "comparator": "Action",
            },
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "year",
                "operator": ">=",
                "comparator": "2010",
            },
        ]
        result = adhoc_filters_to_query_filters(adhoc)
        assert len(result) == 2
        assert result[0] == {"col": "genre", "op": "==", "val": "Action"}
        assert result[1] == {"col": "year", "op": ">=", "val": "2010"}

    def test_empty_list(self) -> None:
        assert adhoc_filters_to_query_filters([]) == []

    def test_skips_non_simple_expression_types(self) -> None:
        adhoc = [
            {
                "clause": "WHERE",
                "expressionType": "SQL",
                "sqlExpression": "col > 5",
            }
        ]
        result = adhoc_filters_to_query_filters(adhoc)
        assert result == []


# ---------------------------------------------------------------------------
# Custom SQL metrics (sql_expression) — Ticket #3.
#
# Locks in the spec for how create_metric_object and the display helpers
# behave when a ColumnRef carries sql_expression instead of name+aggregate.
# ---------------------------------------------------------------------------


_SQL_EXPR = "COUNT(CASE WHEN closed_won THEN 1 END)::numeric / NULLIF(COUNT(*),0)"


class TestSqlExpressionMetrics:
    """create_metric_object + display helpers handle sql_expression metrics."""

    def _sql_metric(self) -> ColumnRef:
        return ColumnRef(sql_expression=_SQL_EXPR, label="Win Rate")

    def test_create_metric_object_emits_sql_adhoc_dict(self) -> None:
        result = create_metric_object(self._sql_metric())

        assert isinstance(result, dict)
        assert result["expressionType"] == "SQL"
        assert result["sqlExpression"] == _SQL_EXPR
        assert result["label"] == "Win Rate"
        assert result["aggregate"] is None
        assert result["column"] is None
        assert result["hasCustomLabel"] is True

    def test_sql_metric_option_name_is_deterministic(self) -> None:
        """``optionName`` must be the same digest every time the same SQL
        expression is mapped, including across processes. Regression test
        for an earlier version that used Python's ``hash()`` (randomized
        per process via PYTHONHASHSEED)."""
        first = create_metric_object(self._sql_metric())
        second = create_metric_object(self._sql_metric())

        assert isinstance(first, dict)
        assert isinstance(second, dict)
        assert first["optionName"] == second["optionName"]
        # md5 hex prefix is stable across runs; assert the exact digest so
        # any change to the hashing scheme is caught explicitly.
        assert first["optionName"] == "metric_sql_daa2cf81"

    def test_humanize_column_returns_label_for_sql_metric(self) -> None:
        assert _humanize_column(self._sql_metric()) == "Win Rate"

    def test_metric_display_label_returns_label_for_sql_metric(self) -> None:
        # _metric_display_label lives in chart.schemas; import locally so the
        # red test fails for the right reason (sql_expression rejected) rather
        # than a top-level ImportError.
        from superset.mcp_service.chart.schemas import _metric_display_label

        assert _metric_display_label(self._sql_metric()) == "Win Rate"


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        (ColumnRef(name="order__total"), "Order Total"),
        (ColumnRef(name="_order_total_"), "Order Total"),
        (ColumnRef(name="order__total", aggregate="SUM"), "Sum(Order Total)"),
        (ColumnRef(name="__net__revenue__", saved_metric=True), "Net Revenue"),
        (ColumnRef(name="order__total", label="order__total"), "order__total"),
    ],
    ids=["plain", "edge_underscores", "aggregate", "saved_metric", "explicit_label"],
)
def test_humanize_column_collapses_repeated_underscores(
    column: ColumnRef, expected: str
) -> None:
    assert _humanize_column(column) == expected


def test_humanize_column_unlabelled_sql_expression_returns_sql() -> None:
    """Schema validation requires a label; the helper still keeps SQL as-is."""
    column = ColumnRef.model_construct(sql_expression="SUM(a__b)", label=None)
    assert _humanize_column(column) == "SUM(a__b)"


def test_humanize_column_empty_name_gives_empty_string() -> None:
    column = ColumnRef(name="order_total")
    column.name = None
    assert _humanize_column(column) == ""


def test_summarize_filters_collapses_repeated_underscores() -> None:
    filters = [
        FilterConfig(column="order__region", op="=", value="west__coast"),
        FilterConfig(column="_status_", op="IN", value=["open", "a__b"]),
    ]
    assert _summarize_filters(filters) == "Order Region west__coast, Status open, a__b"


def test_summarize_filters_keeps_raw_name_for_underscore_only_column() -> None:
    filters = [
        FilterConfig(column="status", op="=", value="open"),
        FilterConfig(column="___", op="=", value="US"),
    ]
    assert _summarize_filters(filters) == "Status open, ___ US"


class TestSqlExpressionAcrossChartMappers:
    """Every chart-type mapper produces a SQL adhoc metric for sql_expression."""

    def _sql_metric(self) -> ColumnRef:
        return ColumnRef(sql_expression=_SQL_EXPR, label="Win Rate")

    @staticmethod
    def _assert_sql_adhoc(metric: Any) -> None:
        assert isinstance(metric, dict)
        assert metric["expressionType"] == "SQL"
        assert metric["sqlExpression"] == _SQL_EXPR
        assert metric["label"] == "Win Rate"
        assert metric["aggregate"] is None
        assert metric["column"] is None

    def test_map_xy_config(self) -> None:
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="ds"),
            y=[self._sql_metric()],
            kind="line",
        )
        form_data = map_xy_config(config, dataset_id="1")
        assert len(form_data["metrics"]) == 1
        self._assert_sql_adhoc(form_data["metrics"][0])

    def test_map_table_config(self) -> None:
        config = TableChartConfig(
            chart_type="table",
            columns=[self._sql_metric()],
        )
        form_data = map_table_config(config)
        assert len(form_data["metrics"]) == 1
        self._assert_sql_adhoc(form_data["metrics"][0])

    def test_map_pie_config(self) -> None:
        from superset.mcp_service.chart.chart_utils import map_pie_config
        from superset.mcp_service.chart.schemas import PieChartConfig

        config = PieChartConfig(
            chart_type="pie",
            dimension=ColumnRef(name="region"),
            metric=self._sql_metric(),
        )
        form_data = map_pie_config(config)
        self._assert_sql_adhoc(form_data["metric"])

    def test_map_big_number_config(self) -> None:
        from superset.mcp_service.chart.chart_utils import map_big_number_config
        from superset.mcp_service.chart.schemas import BigNumberChartConfig

        config = BigNumberChartConfig(
            chart_type="big_number",
            metric=self._sql_metric(),
        )
        form_data = map_big_number_config(config)
        self._assert_sql_adhoc(form_data["metric"])

    def test_map_pivot_table_config(self) -> None:
        from superset.mcp_service.chart.chart_utils import map_pivot_table_config
        from superset.mcp_service.chart.schemas import PivotTableChartConfig

        config = PivotTableChartConfig(
            chart_type="pivot_table",
            rows=[ColumnRef(name="region")],
            metrics=[self._sql_metric()],
        )
        form_data = map_pivot_table_config(config)
        assert len(form_data["metrics"]) == 1
        self._assert_sql_adhoc(form_data["metrics"][0])

    def test_map_mixed_timeseries_config(self) -> None:
        from superset.mcp_service.chart.chart_utils import (
            map_mixed_timeseries_config,
        )
        from superset.mcp_service.chart.schemas import MixedTimeseriesChartConfig

        config = MixedTimeseriesChartConfig(
            chart_type="mixed_timeseries",
            x=ColumnRef(name="ds"),
            y=[self._sql_metric()],
            y_secondary=[ColumnRef(name="profit", aggregate="SUM")],
        )
        form_data = map_mixed_timeseries_config(config, dataset_id="1")
        assert len(form_data["metrics"]) == 1
        self._assert_sql_adhoc(form_data["metrics"][0])


class TestDatasetValidatorSkipsSqlMetrics:
    """DatasetValidator skips SQL metrics (no underlying column to check)."""

    @staticmethod
    def _ctx():
        from superset.mcp_service.common.error_schemas import DatasetContext

        return DatasetContext(
            id=1,
            table_name="t",
            database_name="db",
            available_columns=[{"name": "ds", "is_numeric": False, "type": "DATE"}],
            available_metrics=[],
        )

    def test_validate_columns_exist_skips_sql_metric(self) -> None:
        from superset.mcp_service.chart.validation.dataset_validator import (
            DatasetValidator,
        )

        refs = [ColumnRef(sql_expression=_SQL_EXPR, label="Win Rate")]
        # Would crash on col_ref.name.lower() if sql_expression weren't skipped.
        assert DatasetValidator._validate_columns_exist(refs, self._ctx()) is None

    def test_superset_core_accepts_our_sql_adhoc_dict(self) -> None:
        """The dict shape ``create_metric_object`` produces must satisfy
        Superset core's ``is_adhoc_metric`` / ``get_metric_name`` helpers,
        which the query engine uses to resolve the metric. Exercises the
        cross-module contract without needing a real database."""
        from superset.utils.core import get_metric_name, is_adhoc_metric

        adhoc = create_metric_object(
            ColumnRef(sql_expression=_SQL_EXPR, label="Win Rate")
        )
        assert isinstance(adhoc, dict)
        # ``create_metric_object``'s declared return is ``dict | str``;
        # narrow for mypy so the next two assertions type-check.
        assert is_adhoc_metric(adhoc)  # type: ignore[arg-type]
        # When ``label`` is set, core returns it directly.
        assert get_metric_name(adhoc) == "Win Rate"

    def test_normalize_column_names_skips_sql_metric_dicts(self) -> None:
        """A SQL-metric ColumnRef dumps to {name: None, sql_expression: ...};
        get_canonical_column_name(None, ...) would crash without the guard."""
        from superset.mcp_service.chart.validation.dataset_validator import (
            DatasetValidator,
        )

        ctx = self._ctx()
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="ds"),
            y=[ColumnRef(sql_expression=_SQL_EXPR, label="Win Rate")],
            kind="line",
        )
        # Just asserting it doesn't raise — the normalized config still parses.
        normalized = DatasetValidator.normalize_column_names(
            config, dataset_id=1, dataset_context=ctx
        )
        assert normalized.y[0].sql_expression == _SQL_EXPR
        assert normalized.y[0].name is None


class TestAddXYSortConfig:
    """Test add_xy_sort_config helper function."""

    def test_no_sort_by_does_nothing(self) -> None:
        """Verify omitting sort_by leaves series-sort defaults intact."""
        form_data: dict[str, Any] = {
            "x_axis_sort_series_type": "name",
            "x_axis_sort_series_ascending": True,
        }
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
        )
        add_xy_sort_config(form_data, config, x_is_temporal=False)

        assert "x_axis_sort" not in form_data
        assert "x_axis_sort_asc" not in form_data
        assert form_data["x_axis_sort_series_type"] == "name"
        assert form_data["x_axis_sort_series_ascending"] is True

    def test_non_temporal_sort_by_metric_descending(self) -> None:
        """Verify sorting by metric name defaults to descending order."""
        form_data: dict[str, Any] = {}
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
            sort_by="sales",
        )
        add_xy_sort_config(form_data, config, x_is_temporal=False)

        assert form_data["x_axis_sort"] == "SUM(sales)"
        assert form_data["x_axis_sort_asc"] is False
        assert "x_axis_sort_series_type" not in form_data
        assert "x_axis_sort_series_ascending" not in form_data

    def test_non_temporal_sort_by_metric_ascending(self) -> None:
        """Verify sorting by metric with explicit ascending=True."""
        form_data: dict[str, Any] = {}
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
            sort_by=SortByConfig(column="sales", ascending=True),
        )
        add_xy_sort_config(form_data, config, x_is_temporal=False)

        assert form_data["x_axis_sort"] == "SUM(sales)"
        assert form_data["x_axis_sort_asc"] is True
        assert "x_axis_sort_series_type" not in form_data
        assert "x_axis_sort_series_ascending" not in form_data

    def test_non_temporal_sort_by_metric_with_custom_label(self) -> None:
        """Verify sort target resolves to custom metric label when defined."""
        form_data: dict[str, Any] = {}
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM", label="Total Sales")],
            kind="bar",
            sort_by="sales",
        )
        add_xy_sort_config(form_data, config, x_is_temporal=False)

        assert form_data["x_axis_sort"] == "Total Sales"
        assert form_data["x_axis_sort_asc"] is False
        assert "x_axis_sort_series_type" not in form_data
        assert "x_axis_sort_series_ascending" not in form_data

    def test_non_temporal_sort_by_saved_metric(self) -> None:
        """Verify sorting by a saved metric name maps directly to x_axis_sort."""
        form_data: dict[str, Any] = {}
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="total_revenue", saved_metric=True)],
            kind="bar",
            sort_by="total_revenue",
        )
        add_xy_sort_config(form_data, config, x_is_temporal=False)

        assert form_data["x_axis_sort"] == "total_revenue"
        assert form_data["x_axis_sort_asc"] is False
        assert "x_axis_sort_series_type" not in form_data
        assert "x_axis_sort_series_ascending" not in form_data

    def test_non_temporal_sort_by_x_axis_column(self) -> None:
        """Verify sorting by x-axis dimension column sets sort target and asc flag."""
        form_data: dict[str, Any] = {}
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
            sort_by=SortByConfig(column="category", ascending=True),
        )
        add_xy_sort_config(form_data, config, x_is_temporal=False)

        assert form_data["x_axis_sort"] == "category"
        assert form_data["x_axis_sort_asc"] is True
        assert "x_axis_sort_series_type" not in form_data
        assert "x_axis_sort_series_ascending" not in form_data

    def test_non_temporal_sort_by_x_axis_case_insensitive(self) -> None:
        """Verify case-insensitive matching for x-axis column name and label."""
        form_data: dict[str, Any] = {}
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="Category", label="ProductCategory"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
            sort_by="category",
        )
        add_xy_sort_config(form_data, config, x_is_temporal=False)
        assert form_data["x_axis_sort"] == "Category"

        form_data2: dict[str, Any] = {}
        config2 = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="Category", label="ProductCategory"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
            sort_by="productcategory",
        )
        add_xy_sort_config(form_data2, config2, x_is_temporal=False)
        assert form_data2["x_axis_sort"] == "Category"

    def test_non_temporal_sort_by_sql_expression(self) -> None:
        """Verify sorting by SQL expression metric resolves to the metric label."""
        form_data: dict[str, Any] = {}
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[
                ColumnRef(
                    sql_expression="COUNT(DISTINCT user_id)", label="unique_users"
                )
            ],
            kind="bar",
            sort_by="count(distinct user_id)",
        )
        add_xy_sort_config(form_data, config, x_is_temporal=False)
        assert form_data["x_axis_sort"] == "unique_users"

    def test_non_temporal_sort_by_pair_format(self) -> None:
        """Verify pair format [column, ascending] is correctly handled."""
        form_data: dict[str, Any] = {}
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
            sort_by=["sales", True],
        )
        add_xy_sort_config(form_data, config, x_is_temporal=False)
        assert form_data["x_axis_sort"] == "SUM(sales)"
        assert form_data["x_axis_sort_asc"] is True

    def test_non_temporal_sort_by_metric_aggregate_alias(self) -> None:
        """Verify aggregate aliases (e.g. STDDEV for STDDEV_SAMP) match metric label."""
        form_data: dict[str, Any] = {}
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="height", aggregate="STDDEV")],
            kind="bar",
            sort_by="stddev(height)",
        )
        add_xy_sort_config(form_data, config, x_is_temporal=False)
        assert form_data["x_axis_sort"] == "STDDEV_SAMP(height)"
        assert form_data["x_axis_sort_asc"] is False

    def test_temporal_sort_by_ignored_with_warning(self) -> None:
        """Verify sort_by is ignored with a warning for temporal x-axis."""
        form_data: dict[str, Any] = {}
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="order_date"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="line",
            sort_by="sales",
        )
        add_xy_sort_config(form_data, config, x_is_temporal=True)

        assert "x_axis_sort" not in form_data
        assert "x_axis_sort_asc" not in form_data
        assert "x_axis_sort_series_type" not in form_data
        assert len(form_data.get("_mcp_warnings", [])) == 1
        expected_msg = "was ignored because the x-axis column 'order_date' is temporal"
        assert expected_msg in form_data["_mcp_warnings"][0]

    def test_group_by_sort_by_ignored_with_warning(self) -> None:
        """Verify sort_by is ignored with a warning when group_by is set."""
        form_data: dict[str, Any] = {"groupby": ["region"]}
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            group_by=ColumnRef(name="region"),
            kind="bar",
            sort_by="sales",
        )
        add_xy_sort_config(form_data, config, x_is_temporal=False)

        assert "x_axis_sort" not in form_data
        assert "x_axis_sort_asc" not in form_data
        assert len(form_data.get("_mcp_warnings", [])) == 1
        expected_msg = (
            "was ignored because group_by is set; the x-axis sort applies only "
            "to single-series charts"
        )
        assert expected_msg in form_data["_mcp_warnings"][0]

    def test_unmatched_sort_by_ignored_with_warning(self) -> None:
        """Verify sort_by is ignored when target is not in x or y."""
        form_data: dict[str, Any] = {}
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
            sort_by="profit",
        )
        add_xy_sort_config(form_data, config, x_is_temporal=False)

        assert "x_axis_sort" not in form_data
        assert "x_axis_sort_asc" not in form_data
        assert len(form_data.get("_mcp_warnings", [])) == 1
        expected_msg = (
            "was ignored: XY charts can only sort by the x-axis or a y-axis metric"
        )
        assert expected_msg in form_data["_mcp_warnings"][0]


class TestMapXYConfigWithSortBy:
    """Test map_xy_config integration with sort_by."""

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_map_xy_config_non_temporal_sort_by_metric(
        self, mock_is_temporal: MagicMock
    ) -> None:
        """Verify non-temporal chart with sort_by metric maps to x_axis_sort label."""
        mock_is_temporal.return_value = False
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="department"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="bar",
            sort_by="revenue",
        )
        form_data = map_xy_config(config, dataset_id=1)

        assert form_data["x_axis_sort"] == "SUM(revenue)"
        assert form_data["x_axis_sort_asc"] is False
        assert "x_axis_sort_series_type" not in form_data
        assert "x_axis_sort_series_ascending" not in form_data

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_map_xy_config_non_temporal_sort_by_x_axis(
        self, mock_is_temporal: MagicMock
    ) -> None:
        """Verify non-temporal chart sorting by x-axis dimension maps column name."""
        mock_is_temporal.return_value = False
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="department"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="bar",
            sort_by=SortByConfig(column="department", ascending=True),
        )
        form_data = map_xy_config(config, dataset_id=1)

        assert form_data["x_axis_sort"] == "department"
        assert form_data["x_axis_sort_asc"] is True
        assert "x_axis_sort_series_type" not in form_data
        assert "x_axis_sort_series_ascending" not in form_data

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_map_xy_config_temporal_ignores_sort_by(
        self, mock_is_temporal: MagicMock
    ) -> None:
        """Verify temporal chart ignores sort_by and produces warning."""
        mock_is_temporal.return_value = True
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="order_date"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="line",
            sort_by="revenue",
        )
        form_data = map_xy_config(config, dataset_id=1)

        assert "x_axis_sort" not in form_data
        assert "x_axis_sort_asc" not in form_data
        assert len(form_data.get("_mcp_warnings", [])) == 1
        expected_msg = "was ignored because the x-axis column 'order_date' is temporal"
        assert expected_msg in form_data["_mcp_warnings"][0]

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_map_xy_config_without_sort_by_keeps_defaults(
        self, mock_is_temporal: MagicMock
    ) -> None:
        """
        Verify omitting sort_by keeps default series sort keys and leaves
        x_axis_sort unset.
        """
        mock_is_temporal.return_value = False
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="department"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="bar",
        )
        form_data = map_xy_config(config, dataset_id=1)

        assert form_data["x_axis_sort_series_type"] == "name"
        assert form_data["x_axis_sort_series_ascending"] is True
        assert "x_axis_sort" not in form_data

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_map_xy_config_with_group_by_ignores_sort_by(
        self, mock_is_temporal: MagicMock
    ) -> None:
        """Verify chart with group_by ignores sort_by and produces warning."""
        mock_is_temporal.return_value = False
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="department"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            group_by=ColumnRef(name="region"),
            kind="bar",
            sort_by="revenue",
        )
        form_data = map_xy_config(config, dataset_id=1)

        assert "x_axis_sort" not in form_data
        assert "x_axis_sort_asc" not in form_data
        assert len(form_data.get("_mcp_warnings", [])) == 1
        expected_msg = (
            "was ignored because group_by is set; the x-axis sort applies only "
            "to single-series charts"
        )
        assert expected_msg in form_data["_mcp_warnings"][0]

    @patch("superset.mcp_service.chart.chart_utils.is_column_truly_temporal")
    def test_map_xy_config_unmatched_sort_by_ignores_and_warns(
        self, mock_is_temporal: MagicMock
    ) -> None:
        """Verify sort_by targeting a non-x and non-y column produces warning."""
        mock_is_temporal.return_value = False
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="department"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="bar",
            sort_by="profit",
        )
        form_data = map_xy_config(config, dataset_id=1)

        assert "x_axis_sort" not in form_data
        assert "x_axis_sort_asc" not in form_data
        assert len(form_data.get("_mcp_warnings", [])) == 1
        expected_msg = (
            "was ignored: XY charts can only sort by the x-axis or a y-axis metric"
        )
        assert expected_msg in form_data["_mcp_warnings"][0]


class TestXYChartPluginSortBy:
    """Test XYChartPlugin extract_column_refs and normalize_column_refs with sort_by."""

    def test_extract_column_refs_excludes_matching_y_metric(self) -> None:
        """Verify extract_column_refs excludes sort target when covered by y metric."""
        plugin: XYChartPlugin = XYChartPlugin()
        config: XYChartConfig = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            sort_by=SortByConfig(column="sales", ascending=False),
        )
        refs: list[ColumnRef] = plugin.extract_column_refs(config)
        ref_names: list[str | None] = [r.name for r in refs]

        assert ref_names == ["category", "sales"]

    def test_extract_column_refs_excludes_metric_label(self) -> None:
        """
        Verify extract_column_refs excludes sort target matching formatted
        metric label.
        """
        plugin: XYChartPlugin = XYChartPlugin()
        config: XYChartConfig = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            sort_by="SUM(sales)",
        )
        refs: list[ColumnRef] = plugin.extract_column_refs(config)
        ref_names: list[str | None] = [r.name for r in refs]

        assert ref_names == ["category", "sales"]

    def test_extract_column_refs_includes_independent_sort_column(self) -> None:
        """
        Verify independent sort column not covered by x or y is extracted as
        ColumnRef.
        """
        plugin: XYChartPlugin = XYChartPlugin()
        config: XYChartConfig = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            sort_by=SortByConfig(column="profit", ascending=False),
        )
        refs: list[ColumnRef] = plugin.extract_column_refs(config)
        ref_names: list[str | None] = [r.name for r in refs]

        assert ref_names == ["category", "sales", "profit"]

    def test_extract_column_refs_without_sort_by(self) -> None:
        """Verify extract_column_refs works unchanged when sort_by is absent."""
        plugin: XYChartPlugin = XYChartPlugin()
        config: XYChartConfig = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
        )
        refs: list[ColumnRef] = plugin.extract_column_refs(config)
        ref_names: list[str | None] = [r.name for r in refs]

        assert ref_names == ["category", "sales"]

    def test_normalize_column_refs_canonicalizes_sort_by_column(self) -> None:
        """
        Verify normalize_column_refs canonicalizes column casing against dataset
        columns.
        """
        ctx: DatasetContext = DatasetContext(
            id=1,
            table_name="sales_data",
            database_name="examples",
            available_columns=[
                {"name": "Category", "type": "VARCHAR"},
                {"name": "TotalRevenue", "type": "BIGINT"},
            ],
            available_metrics=[{"name": "TotalSales", "expression": "SUM(sales)"}],
        )

        plugin: XYChartPlugin = XYChartPlugin()
        config: XYChartConfig = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="TotalSales", saved_metric=True)],
            sort_by="totalrevenue",
        )
        normalized: XYChartConfig = plugin.normalize_column_refs(config, ctx)

        assert normalized.sort_by is not None
        assert isinstance(normalized.sort_by, SortByConfig)
        assert normalized.sort_by.column == "TotalRevenue"

    def test_normalize_column_refs_matches_y_metric_label(self) -> None:
        """Verify normalize_column_refs matches sort target to y metric custom label."""
        ctx: DatasetContext = DatasetContext(
            id=1,
            table_name="sales_data",
            database_name="examples",
            available_columns=[{"name": "department", "type": "VARCHAR"}],
            available_metrics=[],
        )

        plugin: XYChartPlugin = XYChartPlugin()
        config: XYChartConfig = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="department"),
            y=[ColumnRef(name="sales", aggregate="SUM", label="Total Sales")],
            sort_by="total sales",
        )
        normalized: XYChartConfig = plugin.normalize_column_refs(config, ctx)

        assert normalized.sort_by is not None
        assert isinstance(normalized.sort_by, SortByConfig)
        assert normalized.sort_by.column == "Total Sales"

    def test_normalize_column_refs_matches_saved_metric(self) -> None:
        """
        Verify normalize_column_refs resolves saved metrics and sets
        saved_metric=True.
        """
        ctx: DatasetContext = DatasetContext(
            id=1,
            table_name="sales_data",
            database_name="examples",
            available_columns=[{"name": "department", "type": "VARCHAR"}],
            available_metrics=[{"name": "TotalRevenue", "expression": "SUM(rev)"}],
        )

        plugin: XYChartPlugin = XYChartPlugin()
        config: XYChartConfig = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="department"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            sort_by="totalrevenue",
        )
        normalized: XYChartConfig = plugin.normalize_column_refs(config, ctx)

        assert normalized.sort_by is not None
        assert isinstance(normalized.sort_by, SortByConfig)
        assert normalized.sort_by.column == "TotalRevenue"
        assert normalized.sort_by.saved_metric is True

    def test_extract_column_refs_excludes_sql_expression_metric(self) -> None:
        """
        Verify extract_column_refs does not duplicate adhoc SQL expression
        metrics.
        """
        plugin: XYChartPlugin = XYChartPlugin()
        config: XYChartConfig = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[
                ColumnRef(
                    sql_expression="COUNT(DISTINCT user_id)", label="unique_users"
                )
            ],
            sort_by="count(distinct user_id)",
        )
        refs: list[ColumnRef] = plugin.extract_column_refs(config)
        assert len(refs) == 2
        assert refs[0].name == "category"
        assert refs[1].sql_expression == "COUNT(DISTINCT user_id)"

    def test_extract_column_refs_preserves_saved_metric_flag(self) -> None:
        """
        Verify extract_column_refs preserves saved_metric flag on independent
        sort ref.
        """
        plugin: XYChartPlugin = XYChartPlugin()
        config: XYChartConfig = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="category"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            sort_by=SortByConfig(
                column="total_sales", ascending=True, saved_metric=True
            ),
        )
        refs: list[ColumnRef] = plugin.extract_column_refs(config)
        sort_refs: list[ColumnRef] = [r for r in refs if r.name == "total_sales"]
        assert len(sort_refs) == 1
        assert sort_refs[0].saved_metric is True


class TestValidationPipelineWithXYChartSortBy:
    """Test full ValidationPipeline flow with XY chart sort_by configurations."""

    @pytest.fixture
    def dataset_context(self) -> Any:
        from superset.mcp_service.chart.validation.dataset_validator import (
            DatasetContext,
        )

        return DatasetContext(
            id=1,
            table_name="sales_data",
            schema=None,
            database_name="examples",
            available_columns=[
                {"name": "department", "type": "VARCHAR"},
                {"name": "sales", "type": "BIGINT"},
            ],
            available_metrics=[
                {"name": "TotalRevenue", "expression": "SUM(rev)"},
            ],
        )

    def test_pipeline_sort_by_metric_name_resolves_to_metric_label(
        self, dataset_context: Any
    ) -> None:
        from superset.mcp_service.chart.validation.pipeline import ValidationPipeline

        request_data = {
            "dataset_id": 1,
            "config": {
                "chart_type": "xy",
                "x": {"name": "department"},
                "y": [{"name": "sales", "aggregate": "SUM"}],
                "sort_by": "sales",
            },
        }
        with (
            patch.object(
                ValidationPipeline, "_get_dataset_context", return_value=dataset_context
            ),
            patch(
                "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
                return_value=False,
            ),
        ):
            result = ValidationPipeline.validate_request_with_warnings(request_data)
            assert result.is_valid is True
            assert result.error is None
            assert result.request is not None

            form_data = map_xy_config(result.request.config, dataset_id=1)
            assert form_data["x_axis_sort"] == "SUM(sales)"
            assert form_data["x_axis_sort_asc"] is False

    def test_pipeline_sort_by_metric_label_resolves_correctly(
        self, dataset_context: Any
    ) -> None:
        from superset.mcp_service.chart.validation.pipeline import ValidationPipeline

        request_data = {
            "dataset_id": 1,
            "config": {
                "chart_type": "xy",
                "x": {"name": "department"},
                "y": [{"name": "sales", "aggregate": "SUM"}],
                "sort_by": "SUM(sales)",
            },
        }
        with (
            patch.object(
                ValidationPipeline, "_get_dataset_context", return_value=dataset_context
            ),
            patch(
                "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
                return_value=False,
            ),
        ):
            result = ValidationPipeline.validate_request_with_warnings(request_data)
            assert result.is_valid is True
            assert result.error is None
            assert result.request is not None

            form_data = map_xy_config(result.request.config, dataset_id=1)
            assert form_data["x_axis_sort"] == "SUM(sales)"

    def test_pipeline_sort_by_custom_metric_label_resolves_correctly(
        self, dataset_context: Any
    ) -> None:
        from superset.mcp_service.chart.validation.pipeline import ValidationPipeline

        request_data = {
            "dataset_id": 1,
            "config": {
                "chart_type": "xy",
                "x": {"name": "department"},
                "y": [{"name": "sales", "aggregate": "SUM", "label": "Total Sales"}],
                "sort_by": "Total Sales",
            },
        }
        with (
            patch.object(
                ValidationPipeline, "_get_dataset_context", return_value=dataset_context
            ),
            patch(
                "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
                return_value=False,
            ),
        ):
            result = ValidationPipeline.validate_request_with_warnings(request_data)
            assert result.is_valid is True
            assert result.error is None
            assert result.request is not None

            form_data = map_xy_config(result.request.config, dataset_id=1)
            assert form_data["x_axis_sort"] == "Total Sales"

    def test_pipeline_sort_by_saved_metric_in_y_resolves_correctly(
        self, dataset_context: Any
    ) -> None:
        from superset.mcp_service.chart.validation.pipeline import ValidationPipeline

        request_data = {
            "dataset_id": 1,
            "config": {
                "chart_type": "xy",
                "x": {"name": "department"},
                "y": [{"name": "totalrevenue", "saved_metric": True}],
                "sort_by": "totalrevenue",
            },
        }
        with (
            patch.object(
                ValidationPipeline, "_get_dataset_context", return_value=dataset_context
            ),
            patch(
                "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
                return_value=False,
            ),
        ):
            result = ValidationPipeline.validate_request_with_warnings(request_data)
            assert result.is_valid is True
            assert result.error is None
            assert result.request is not None

            form_data = map_xy_config(result.request.config, dataset_id=1)
            assert form_data["x_axis_sort"] == "TotalRevenue"

    def test_pipeline_sort_by_x_axis_dimension_resolves_correctly(
        self, dataset_context: Any
    ) -> None:
        from superset.mcp_service.chart.validation.pipeline import ValidationPipeline

        request_data = {
            "dataset_id": 1,
            "config": {
                "chart_type": "xy",
                "x": {"name": "department"},
                "y": [{"name": "sales", "aggregate": "SUM"}],
                "sort_by": "department",
            },
        }
        with (
            patch.object(
                ValidationPipeline, "_get_dataset_context", return_value=dataset_context
            ),
            patch(
                "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
                return_value=False,
            ),
        ):
            result = ValidationPipeline.validate_request_with_warnings(request_data)
            assert result.is_valid is True
            assert result.error is None
            assert result.request is not None

            form_data = map_xy_config(result.request.config, dataset_id=1)
            assert form_data["x_axis_sort"] == "department"

    def test_pipeline_sort_by_non_existent_column_fails_validation(
        self, dataset_context: Any
    ) -> None:
        from superset.mcp_service.chart.validation.pipeline import ValidationPipeline

        request_data = {
            "dataset_id": 1,
            "config": {
                "chart_type": "xy",
                "x": {"name": "department"},
                "y": [{"name": "sales", "aggregate": "SUM"}],
                "sort_by": "non_existent_column",
            },
        }
        with patch.object(
            ValidationPipeline, "_get_dataset_context", return_value=dataset_context
        ):
            result = ValidationPipeline.validate_request_with_warnings(request_data)
            assert result.is_valid is False
            assert result.error is not None
            assert result.error.error_type == "column_not_found"

    def test_pipeline_multi_item_sort_by_fails_schema_validation(
        self, dataset_context: Any
    ) -> None:
        from superset.mcp_service.chart.validation.pipeline import ValidationPipeline

        request_data = {
            "dataset_id": 1,
            "config": {
                "chart_type": "xy",
                "x": {"name": "department"},
                "y": [{"name": "sales", "aggregate": "SUM"}],
                "sort_by": ["sales", "department"],
            },
        }
        with patch.object(
            ValidationPipeline, "_get_dataset_context", return_value=dataset_context
        ):
            result = ValidationPipeline.validate_request_with_warnings(request_data)
            assert result.is_valid is False
            assert result.error is not None
            assert result.error.error_type == "validation_error"


@pytest.mark.parametrize(
    "updates,expected",
    [
        ({}, {"series": "region", "row_limit": 42, "color_scheme": "lyftColors"}),
        (
            {
                "series": {"name": "country"},
                "row_limit": 200,
                "color_scheme": "googleCategory10c",
            },
            {
                "series": "country",
                "row_limit": 200,
                "color_scheme": "googleCategory10c",
            },
        ),
        (
            {"series": None, "color_scheme": None},
            {"row_limit": 42, "color_scheme": "supersetColors"},
        ),
    ],
)
def test_bubble_update_preserves_omitted_controls_and_applies_clears(
    updates: dict[str, Any], expected: dict[str, Any]
) -> None:
    """The update tool's shared merge must distinguish omission from clearing."""
    from superset.mcp_service.chart.chart_utils import map_bubble_config
    from superset.mcp_service.chart.schemas import BubbleChartConfig

    config = BubbleChartConfig.model_validate(
        {
            "chart_type": "bubble_v2",
            "entity": {"name": "product"},
            "x": {"name": "profit", "aggregate": "SUM"},
            "y": {"name": "revenue", "aggregate": "AVG"},
            "size": {"name": "revenue", "aggregate": "COUNT"},
            **updates,
        }
    )
    saved = {
        "viz_type": "bubble_v2",
        "entity": "product",
        "series": "region",
        "row_limit": 42,
        "color_scheme": "lyftColors",
    }
    merged = merge_form_data_for_update(saved, map_bubble_config(config), config)
    assert {key: merged[key] for key in expected} == expected
    assert ("series" in merged) == ("series" in expected)
    assert merged["x"]["column"]["column_name"] == "profit"

    rebound = merge_form_data_for_update(
        saved, map_bubble_config(config), config, dataset_rebind=True
    )
    if "series" not in updates:
        assert "series" not in rebound
    cross_viz = merge_form_data_for_update(
        {**saved, "viz_type": "table"}, map_bubble_config(config), config
    )
    if "series" not in updates:
        assert "series" not in cross_viz

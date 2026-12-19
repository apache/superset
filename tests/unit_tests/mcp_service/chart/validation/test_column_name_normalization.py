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

"""Tests for column name normalization in the MCP service.

This tests the fix for the issue where time series charts would incorrectly
prompt to add the x-axis to filters when the column name case didn't match
exactly (e.g., 'order_date' vs 'OrderDate').
"""

from typing import Any, Dict
from unittest.mock import patch

import pytest
from pydantic import TypeAdapter, ValidationError

from superset.extensions import feature_flag_manager
from superset.mcp_service.chart.schemas import (
    ChartConfig,
    ColumnRef,
    FilterConfig,
    GenerateChartRequest,
    PivotTableChartConfig,
    SortByConfig,
    TableChartConfig,
    TableColumnConfig,
    XYChartConfig,
)
from superset.mcp_service.chart.validation.dataset_validator import DatasetValidator
from superset.mcp_service.chart.validation.pipeline import ValidationPipeline
from superset.mcp_service.common.error_schemas import DatasetContext


@pytest.fixture
def mock_dataset_context() -> DatasetContext:
    """Create a mock dataset context with mixed-case column names."""
    return DatasetContext(
        id=18,
        table_name="Vehicle Sales",
        schema="public",
        database_name="examples",
        available_columns=[
            {"name": "OrderDate", "type": "DATE", "is_temporal": True},
            {"name": "ProductLine", "type": "VARCHAR", "is_temporal": False},
            {"name": "Sales", "type": "DECIMAL", "is_numeric": True},
            {"name": "quantity_ordered", "type": "INTEGER", "is_numeric": True},
        ],
        available_metrics=[
            {"name": "TotalRevenue", "expression": "SUM(Sales)", "description": None},
        ],
    )


@pytest.mark.parametrize(
    "chart_type,roles",
    [
        ("pie", {"dimension": "column", "metric": "metric"}),
        ("xy", {"x": "column", "y": "metrics"}),
        ("table", {"columns": "columns"}),
        ("big_number", {"metric": "metric"}),
        ("gauge", {"metric": "metric"}),
        ("histogram", {"column": "column"}),
        ("box_plot", {"metrics": "metrics", "distribute_across": "columns"}),
        ("treemap_v2", {"groupby": "columns", "metric": "metric"}),
        ("pivot_table", {"rows": "columns", "metrics": "metrics"}),
        ("interactive_pivot", {"rows": "columns", "metrics": "metrics"}),
        ("mixed_timeseries", {"x": "column", "y": "metrics", "y_secondary": "metrics"}),
        ("waterfall", {"x_axis": "column", "metric": "metric"}),
        ("handlebars", {"metrics": "metrics"}),
    ],
)
@pytest.mark.parametrize("updates", [{}, {"filters": []}, {"filters": None}])
def test_normalization_preserves_explicit_fields(
    chart_type: str,
    roles: dict[str, str],
    updates: dict[str, Any],
    mock_dataset_context: DatasetContext,
) -> None:
    """Column normalization must not turn omitted controls into explicit updates."""
    column = {"name": "orderdate"}
    metric = {"name": "sales", "aggregate": "SUM"}
    values = {
        "column": column,
        "columns": [column],
        "metric": metric,
        "metrics": [metric],
    }
    data = {
        "chart_type": chart_type,
        **{key: values[role] for key, role in roles.items()},
    }
    if chart_type == "handlebars":
        data["handlebars_template"] = "{{#each data}}{{Sales}}{{/each}}"
    config = TypeAdapter(ChartConfig).validate_python({**data, **updates})
    original = config.model_dump()
    with patch.object(feature_flag_manager, "is_feature_enabled", return_value=True):
        normalized = DatasetValidator.normalize_column_names(
            config, dataset_id=18, dataset_context=mock_dataset_context
        )
    assert normalized.model_fields_set == config.model_fields_set
    assert normalized.filters == config.filters
    assert config.model_dump() == original
    for key, role in roles.items():
        refs = getattr(normalized, key)
        if not isinstance(refs, list):
            refs = [refs]
        expected_name = "Sales" if role.startswith("metric") else "OrderDate"
        assert all(ref.name == expected_name for ref in refs)


class TestGetCanonicalColumnName:
    """Test get_canonical_column_name static method."""

    def test_exact_match_returns_same_name(
        self, mock_dataset_context: DatasetContext
    ) -> None:
        """Test that exact match returns the same column name."""
        result = DatasetValidator.get_canonical_column_name(
            "OrderDate", mock_dataset_context
        )
        assert result == "OrderDate"

    def test_lowercase_returns_canonical_name(
        self, mock_dataset_context: DatasetContext
    ) -> None:
        """Test that lowercase input returns the canonical (dataset) column name."""
        result = DatasetValidator.get_canonical_column_name(
            "orderdate", mock_dataset_context
        )
        assert result == "OrderDate"

    def test_snake_case_returns_canonical_name(
        self, mock_dataset_context: DatasetContext
    ) -> None:
        """Test that snake_case input returns the canonical column name."""
        # 'order_date' won't match 'OrderDate' directly, but would match if
        # the dataset had 'order_date'. This test verifies case-insensitive matching.
        result = DatasetValidator.get_canonical_column_name(
            "productline", mock_dataset_context
        )
        assert result == "ProductLine"

    def test_uppercase_returns_canonical_name(
        self, mock_dataset_context: DatasetContext
    ) -> None:
        """Test that uppercase input returns the canonical column name."""
        result = DatasetValidator.get_canonical_column_name(
            "SALES", mock_dataset_context
        )
        assert result == "Sales"

    def test_metric_name_normalization(
        self, mock_dataset_context: DatasetContext
    ) -> None:
        """Test that metric names are also normalized."""
        result = DatasetValidator.get_canonical_column_name(
            "totalrevenue", mock_dataset_context
        )
        assert result == "TotalRevenue"

    def test_unknown_column_returns_original(
        self, mock_dataset_context: DatasetContext
    ) -> None:
        """Test that unknown columns return the original name."""
        result = DatasetValidator.get_canonical_column_name(
            "unknown_column", mock_dataset_context
        )
        assert result == "unknown_column"


class TestNormalizeFilters:
    """Test normalize_filters static method."""

    def test_normalize_filter_columns(
        self, mock_dataset_context: DatasetContext
    ) -> None:
        """Test that filter column names are normalized."""
        config_dict: Dict[str, Any] = {
            "filters": [
                {"column": "productline", "op": "=", "value": "Classic Cars"},
                {"column": "ORDERDATE", "op": ">", "value": "2023-01-01"},
            ],
        }

        DatasetValidator.normalize_filters(config_dict, mock_dataset_context)

        assert config_dict["filters"][0]["column"] == "ProductLine"
        assert config_dict["filters"][1]["column"] == "OrderDate"


class TestNormalizeColumnNames:
    """Test the main normalize_column_names method."""

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_normalize_xy_chart_config(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Test full normalization of XY chart config."""
        mock_get_context.return_value = mock_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="orderdate"),  # lowercase - should normalize to OrderDate
            y=[
                ColumnRef(name="sales", aggregate="SUM")
            ],  # lowercase - should normalize to Sales
            kind="line",
            filters=[FilterConfig(column="productline", op="=", value="Classic Cars")],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.x is not None
        assert normalized.x.name == "OrderDate"
        assert normalized.y[0].name == "Sales"
        assert normalized.filters is not None
        assert normalized.filters[0].column == "ProductLine"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_normalize_xy_chart_config_with_sort_by(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Test normalization of XY chart config with sort_by."""
        mock_get_context.return_value = mock_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="orderdate"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
            sort_by="productline",
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert isinstance(normalized.sort_by, SortByConfig)
        assert normalized.sort_by.column == "ProductLine"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_normalize_table_chart_config(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Test full normalization of table chart config."""
        mock_get_context.return_value = mock_dataset_context

        config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="orderdate"),
                ColumnRef(name="productline"),
                ColumnRef(name="sales", aggregate="SUM"),
            ],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.columns[0].name == "OrderDate"
        assert normalized.columns[1].name == "ProductLine"
        assert normalized.columns[2].name == "Sales"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_table_normalization_preserves_partial_column_config(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Normalization must not materialize omitted formatting fields as null."""
        mock_get_context.return_value = mock_dataset_context
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="sales", aggregate="SUM")],
            column_config={"SUM(Sales)": TableColumnConfig(columnWidth=120)},
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.columns[0].name == "Sales"
        assert normalized.column_config is not None
        assert normalized.column_config["SUM(Sales)"].model_dump(
            by_alias=True, exclude_unset=True
        ) == {"columnWidth": 120}

    def test_pipeline_preserves_partial_table_column_config(
        self, mock_dataset_context: DatasetContext
    ) -> None:
        """The request round trip must not turn omitted formats into nulls."""
        request = GenerateChartRequest.model_validate(
            {
                "dataset_id": 18,
                "config": {
                    "chart_type": "table",
                    "columns": [{"name": "sales", "aggregate": "SUM"}],
                    "column_config": {"SUM(Sales)": {"columnWidth": 120}},
                },
            }
        )

        normalized = ValidationPipeline._normalize_column_names(
            request,
            mock_dataset_context,
            typed_config=request.config,
        )

        assert isinstance(normalized.config, TableChartConfig)
        assert normalized.config.column_config is not None
        assert normalized.config.column_config["SUM(Sales)"].model_dump(
            by_alias=True, exclude_unset=True
        ) == {"columnWidth": 120}

    @pytest.mark.parametrize(
        "chart_name", ["Weekly <img src=x>KPIs", "Q3 <b>revenue</b> &amp; costs"]
    )
    def test_pipeline_keeps_single_sanitized_chart_name(
        self, mock_dataset_context: DatasetContext, chart_name: str
    ) -> None:
        """Normalization must not sanitize an already-sanitized name again."""
        from superset.mcp_service.utils.sanitization import sanitize_user_input

        request = GenerateChartRequest.model_validate(
            {
                "dataset_id": 18,
                "chart_name": chart_name,
                "config": {"chart_type": "table", "columns": [{"name": "sales"}]},
            }
        )

        with patch(
            "superset.mcp_service.utils.sanitization.sanitize_user_input",
            wraps=sanitize_user_input,
        ) as sanitize:
            normalized = ValidationPipeline._normalize_column_names(
                request,
                mock_dataset_context,
                typed_config=request.config,
            )

        assert not [c for c in sanitize.call_args_list if c.args[1] == "Chart name"]
        assert isinstance(normalized.config, TableChartConfig)
        assert normalized.config.columns[0].name == "Sales"
        assert normalized.chart_name == request.chart_name

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_table_normalization_canonicalizes_raw_column_config_key(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        mock_get_context.return_value = mock_dataset_context
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="orderdate")],
            column_config={"orderdate": TableColumnConfig(d3TimeFormat="%Y-%m-%d")},
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.columns[0].name == "OrderDate"
        assert normalized.column_config is not None
        assert "orderdate" not in normalized.column_config
        assert normalized.column_config["OrderDate"].d3_time_format == "%Y-%m-%d"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_table_sql_expression_column_skips_name_normalization(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """sql_expression columns have name=None; normalization must skip them."""
        mock_get_context.return_value = mock_dataset_context

        config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="orderdate"),
                ColumnRef(sql_expression="SUM(sales)/COUNT(*)", label="Avg Sale"),
            ],
        )
        # Must not raise — get_canonical_column_name(None, ...) crashes without guard.
        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.columns[0].name == "OrderDate"
        assert normalized.columns[1].sql_expression == "SUM(sales)/COUNT(*)"
        assert normalized.columns[1].name is None

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_handlebars_sql_expression_metric_skips_name_normalization(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """sql_expression metrics in handlebars charts must not cause a crash.

        HandlebarsChartConfig rejects sql_expression on columns/groupby, but
        allows it on metrics; that is the live code path where name=None can occur.
        """
        from superset.mcp_service.chart.schemas import HandlebarsChartConfig

        mock_get_context.return_value = mock_dataset_context

        config = HandlebarsChartConfig(
            chart_type="handlebars",
            handlebars_template="{{col}}",
            query_mode="aggregate",
            groupby=[ColumnRef(name="orderdate")],
            metrics=[
                ColumnRef(name="sales", aggregate="SUM"),
                ColumnRef(sql_expression="COUNT(DISTINCT id)", label="Unique IDs"),
            ],
        )
        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.groupby is not None
        assert normalized.groupby[0].name == "OrderDate"
        assert normalized.metrics is not None
        assert normalized.metrics[1].sql_expression == "COUNT(DISTINCT id)"
        assert normalized.metrics[1].name is None

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_returns_original_when_dataset_not_found(self, mock_get_context) -> None:
        """Test that original config is returned when dataset context is unavailable."""
        mock_get_context.return_value = None

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="orderdate"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="line",
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=999)

        # Should return original config unchanged
        assert normalized.x is not None
        assert normalized.x.name == "orderdate"
        assert normalized.y[0].name == "sales"


class TestTimeSeriesFilterPromptFix:
    """Test the fix for time series charts incorrectly prompting x-axis filters."""

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_x_axis_matches_existing_filter_after_normalization(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """
        Test the core fix: when creating a time series chart with
        'order_date' as x-axis, and there's already a filter with
        'OrderDate', after normalization they should match.

        This is the exact scenario from the bug report where:
        - User creates chart with x_axis = 'order_date'
        - Dataset has column named 'OrderDate'
        - Existing filter has subject = 'OrderDate'
        - Without normalization: 'order_date' != 'OrderDate' -> prompt shown
        - With normalization: 'OrderDate' == 'OrderDate' -> no prompt
        """
        mock_get_context.return_value = mock_dataset_context

        # Simulate what the MCP service receives from user
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="orderdate"),  # User provides lowercase
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="line",
            # Simulating an existing filter with the canonical name
            filters=[
                FilterConfig(column="OrderDate", op=">", value="2023-01-01"),
            ],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        # After normalization, x.name should match the filter column exactly
        assert normalized.x is not None
        assert normalized.x.name == "OrderDate"
        assert normalized.filters is not None
        assert normalized.filters[0].column == "OrderDate"

        # This equality is what the frontend checks - now they match!
        assert normalized.x.name == normalized.filters[0].column


@pytest.fixture
def uppercase_dataset_context() -> DatasetContext:
    """Create a mock dataset context with all-uppercase column names (like flights)."""
    return DatasetContext(
        id=24,
        table_name="flights",
        schema="public",
        database_name="examples",
        available_columns=[
            {"name": "DEPARTURE_DELAY", "type": "FLOAT", "is_numeric": True},
            {"name": "ARRIVAL_DELAY", "type": "FLOAT", "is_numeric": True},
            {"name": "DISTANCE", "type": "BIGINT", "is_numeric": True},
            {"name": "AIRLINE", "type": "VARCHAR", "is_temporal": False},
            {"name": "ds", "type": "TIMESTAMP", "is_temporal": True},
        ],
        available_metrics=[
            {"name": "count", "expression": "COUNT(*)", "description": None},
        ],
    )


class TestNormalizeMultipleYAxisColumns:
    """Test normalization of multiple y-axis columns."""

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_normalize_multiple_y_columns(
        self, mock_get_context, uppercase_dataset_context: DatasetContext
    ) -> None:
        """Test that all y-axis columns are normalized."""
        mock_get_context.return_value = uppercase_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="ds"),
            y=[
                ColumnRef(name="departure_delay", aggregate="AVG"),
                ColumnRef(name="arrival_delay", aggregate="AVG"),
            ],
            kind="area",
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=24)

        assert normalized.y[0].name == "DEPARTURE_DELAY"
        assert normalized.y[1].name == "ARRIVAL_DELAY"


class TestNormalizeUppercaseDataset:
    """Test normalization against dataset with all-uppercase column names."""

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_lowercase_to_uppercase(
        self, mock_get_context, uppercase_dataset_context: DatasetContext
    ) -> None:
        """Test lowercase input normalizes to uppercase canonical names."""
        mock_get_context.return_value = uppercase_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="ds"),
            y=[ColumnRef(name="distance", aggregate="AVG")],
            kind="bar",
            group_by=ColumnRef(name="airline"),
            filters=[FilterConfig(column="airline", op="=", value="AA")],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=24)

        assert normalized.x is not None
        assert normalized.x.name == "ds"
        assert normalized.y[0].name == "DISTANCE"
        assert normalized.group_by is not None
        assert normalized.group_by[0].name == "AIRLINE"
        assert normalized.filters is not None
        assert normalized.filters[0].column == "AIRLINE"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_exact_match_preserved(
        self, mock_get_context, uppercase_dataset_context: DatasetContext
    ) -> None:
        """Test that already-correct names are preserved unchanged."""
        mock_get_context.return_value = uppercase_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="ds"),
            y=[ColumnRef(name="DEPARTURE_DELAY", aggregate="AVG")],
            kind="line",
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=24)

        assert normalized.x is not None
        assert normalized.x.name == "ds"
        assert normalized.y[0].name == "DEPARTURE_DELAY"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_metric_normalized_in_y_axis(
        self, mock_get_context, uppercase_dataset_context: DatasetContext
    ) -> None:
        """Test that metric names used in y-axis are normalized."""
        mock_get_context.return_value = uppercase_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="ds"),
            y=[ColumnRef(name="COUNT", aggregate="SUM")],
            kind="bar",
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=24)

        # 'COUNT' should normalize to 'count' (the metric name)
        assert normalized.y[0].name == "count"


class TestNormalizeEdgeCases:
    """Test edge cases for column name normalization."""

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_config_with_no_filters(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Test normalization when config has no filters."""
        mock_get_context.return_value = mock_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="orderdate"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="line",
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.x is not None
        assert normalized.x.name == "OrderDate"
        assert normalized.y[0].name == "Sales"
        assert normalized.filters is None

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_config_with_empty_filters(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Test normalization when config has empty filters list."""
        mock_get_context.return_value = mock_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="orderdate"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="line",
            filters=[],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.x is not None
        assert normalized.x.name == "OrderDate"
        assert normalized.filters is not None
        assert len(normalized.filters) == 0

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_config_with_no_group_by(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Test normalization when config has no group_by."""
        mock_get_context.return_value = mock_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="orderdate"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="bar",
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.x is not None
        assert normalized.x.name == "OrderDate"
        assert normalized.group_by is None

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_all_fields_normalized_together(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Test that x, y, group_by, and filters are all normalized in one call."""
        mock_get_context.return_value = mock_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="ORDERDATE"),
            y=[
                ColumnRef(name="sales", aggregate="SUM"),
                ColumnRef(name="QUANTITY_ORDERED", aggregate="COUNT"),
            ],
            kind="bar",
            group_by=ColumnRef(name="PRODUCTLINE"),
            filters=[
                FilterConfig(column="productline", op="=", value="Classic Cars"),
                FilterConfig(column="ORDERDATE", op=">", value="2023-01-01"),
            ],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.x is not None
        assert normalized.x.name == "OrderDate"
        assert normalized.y[0].name == "Sales"
        assert normalized.y[1].name == "quantity_ordered"
        assert normalized.group_by is not None
        assert normalized.group_by[0].name == "ProductLine"
        assert normalized.filters is not None
        assert normalized.filters[0].column == "ProductLine"
        assert normalized.filters[1].column == "OrderDate"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_normalization_is_idempotent(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Test that normalizing already-normalized config returns same result."""
        mock_get_context.return_value = mock_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="orderdate"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="line",
            filters=[FilterConfig(column="productline", op="=", value="Cars")],
        )

        first = DatasetValidator.normalize_column_names(config, dataset_id=18)
        second = DatasetValidator.normalize_column_names(first, dataset_id=18)

        assert first.x is not None
        assert second.x is not None
        assert first.x.name == second.x.name == "OrderDate"
        assert first.y[0].name == second.y[0].name == "Sales"
        assert first.filters is not None
        assert second.filters is not None
        assert first.filters[0].column == second.filters[0].column == "ProductLine"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_aggregate_preserved_after_normalization(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Test that aggregate functions are preserved during normalization."""
        mock_get_context.return_value = mock_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="orderdate"),
            y=[
                ColumnRef(name="sales", aggregate="SUM"),
                ColumnRef(name="QUANTITY_ORDERED", aggregate="AVG"),
            ],
            kind="bar",
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.y[0].aggregate == "SUM"
        assert normalized.y[1].aggregate == "AVG"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_filter_operator_and_value_preserved(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Test that filter op and value are preserved during normalization."""
        mock_get_context.return_value = mock_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="orderdate"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="line",
            filters=[
                FilterConfig(column="ORDERDATE", op=">=", value="2023-01-01"),
                FilterConfig(column="sales", op=">", value=1000),
            ],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.filters is not None
        assert normalized.filters[0].column == "OrderDate"
        assert normalized.filters[0].op == ">="
        assert normalized.filters[0].value == "2023-01-01"
        assert normalized.filters[1].column == "Sales"
        assert normalized.filters[1].op == ">"
        assert normalized.filters[1].value == 1000


class TestNormalizeXAxisFilterConsistency:
    """Test that x-axis and filter column names are consistent after normalization.

    These tests verify the core bug fix: when x-axis and filter reference
    the same column but with different cases, normalization ensures they match.
    """

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_both_wrong_case_normalized_to_same(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Both x-axis and filter in wrong case normalize to same canonical name."""
        mock_get_context.return_value = mock_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="ORDERDATE"),
            y=[ColumnRef(name="sales", aggregate="SUM")],
            kind="line",
            filters=[FilterConfig(column="orderdate", op=">", value="2023-01-01")],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.filters is not None
        assert normalized.x is not None
        assert normalized.x.name == normalized.filters[0].column == "OrderDate"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_uppercase_dataset_x_filter_match(
        self, mock_get_context, uppercase_dataset_context: DatasetContext
    ) -> None:
        """On uppercase-column dataset, both lowercase refs normalize to uppercase."""
        mock_get_context.return_value = uppercase_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="ds"),
            y=[ColumnRef(name="departure_delay", aggregate="AVG")],
            kind="line",
            filters=[FilterConfig(column="ds", op=">", value="2015-01-01")],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=24)

        assert normalized.filters is not None
        assert normalized.x is not None
        assert normalized.x.name == normalized.filters[0].column == "ds"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_group_by_matches_filter_after_normalization(
        self, mock_get_context, uppercase_dataset_context: DatasetContext
    ) -> None:
        """group_by and filter for same column normalize to same canonical name."""
        mock_get_context.return_value = uppercase_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="ds"),
            y=[ColumnRef(name="distance", aggregate="AVG")],
            kind="bar",
            group_by=ColumnRef(name="Airline"),
            filters=[FilterConfig(column="airline", op="=", value="AA")],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=24)

        assert normalized.group_by is not None
        assert normalized.filters is not None
        assert normalized.group_by[0].name == normalized.filters[0].column == "AIRLINE"


class TestValidateSavedMetrics:
    """Test that saved_metric refs are validated against dataset metrics."""

    def test_valid_saved_metric_passes(
        self, mock_dataset_context: DatasetContext
    ) -> None:
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="OrderDate"),
            y=[ColumnRef(name="TotalRevenue", saved_metric=True)],
        )
        is_valid, error = DatasetValidator.validate_against_dataset(
            config, dataset_id=18, dataset_context=mock_dataset_context
        )
        assert is_valid
        assert error is None

    def test_column_name_as_saved_metric_fails(
        self, mock_dataset_context: DatasetContext
    ) -> None:
        """A regular column marked as saved_metric should be rejected."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="OrderDate"),
            y=[ColumnRef(name="Sales", saved_metric=True)],
        )
        is_valid, error = DatasetValidator.validate_against_dataset(
            config, dataset_id=18, dataset_context=mock_dataset_context
        )
        assert not is_valid
        assert error is not None
        assert error.error_code == "INVALID_SAVED_METRIC"

    def test_nonexistent_saved_metric_fails(
        self, mock_dataset_context: DatasetContext
    ) -> None:
        """A nonexistent saved metric should produce a specific error."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="OrderDate"),
            y=[ColumnRef(name="nonexistent_metric", saved_metric=True)],
        )
        is_valid, error = DatasetValidator.validate_against_dataset(
            config, dataset_id=18, dataset_context=mock_dataset_context
        )
        assert not is_valid
        assert error is not None
        assert error.error_code == "INVALID_SAVED_METRIC"
        # Uses the saved-metric template, so the message names a metric (not a
        # column) and the metric list has no "Did you mean" wrapper around it.
        assert error.message == "Saved metric 'nonexistent_metric' not found in dataset"
        assert "Available saved metrics: TotalRevenue" in error.suggestions
        assert all(not s.startswith("Did you mean:") for s in error.suggestions)


class TestGetCanonicalMetricName:
    """Tests for get_canonical_metric_name — metrics-only lookup."""

    def test_exact_match(self, mock_dataset_context: DatasetContext) -> None:
        result = DatasetValidator.get_canonical_metric_name(
            "TotalRevenue", mock_dataset_context
        )
        assert result == "TotalRevenue"

    def test_case_insensitive_match(self, mock_dataset_context: DatasetContext) -> None:
        result = DatasetValidator.get_canonical_metric_name(
            "totalrevenue", mock_dataset_context
        )
        assert result == "TotalRevenue"

    def test_unknown_metric_returns_original(
        self, mock_dataset_context: DatasetContext
    ) -> None:
        result = DatasetValidator.get_canonical_metric_name(
            "no_such_metric", mock_dataset_context
        )
        assert result == "no_such_metric"

    def test_column_name_not_matched(
        self, mock_dataset_context: DatasetContext
    ) -> None:
        """A name that matches a column but not a metric returns the original."""
        result = DatasetValidator.get_canonical_metric_name(
            "Sales", mock_dataset_context
        )
        assert result == "Sales"


@pytest.fixture
def collision_dataset_context() -> DatasetContext:
    """Dataset where a column and a metric share the same case-insensitive name
    but have different casing — the scenario that exposed the saved-metric bug."""
    return DatasetContext(
        id=99,
        table_name="sales_data",
        schema="public",
        database_name="examples",
        available_columns=[
            {"name": "totalrevenue", "type": "DECIMAL", "is_numeric": True},
        ],
        available_metrics=[
            {
                "name": "TotalRevenue",
                "expression": "SUM(amount)",
                "description": None,
            },
        ],
    )


class TestSavedMetricNormalizationCorrectness:
    """Saved metrics must resolve against available_metrics, not available_columns.

    When a column and a metric share the same case-insensitive name but have
    different casing, get_canonical_column_name (columns-first) returns the
    column's casing.  For saved_metric=True refs this is wrong — downstream
    metric resolution is exact-name based and expects the metric's casing.
    """

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_xy_saved_metric_uses_metric_casing(
        self,
        mock_get_context: Any,
        collision_dataset_context: DatasetContext,
    ) -> None:
        mock_get_context.return_value = collision_dataset_context

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="totalrevenue"),
            y=[ColumnRef(name="totalrevenue", saved_metric=True)],
        )
        normalized = DatasetValidator.normalize_column_names(config, dataset_id=99)

        # x is a regular column ref — gets column casing
        assert normalized.x is not None
        assert normalized.x.name == "totalrevenue"
        # y is a saved metric — must get metric casing, not column casing
        assert normalized.y[0].name == "TotalRevenue"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_table_saved_metric_uses_metric_casing(
        self,
        mock_get_context: Any,
        collision_dataset_context: DatasetContext,
    ) -> None:
        from superset.mcp_service.chart.schemas import TableChartConfig

        mock_get_context.return_value = collision_dataset_context

        config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="totalrevenue"),
                ColumnRef(name="totalrevenue", saved_metric=True),
            ],
        )
        normalized = DatasetValidator.normalize_column_names(config, dataset_id=99)

        assert normalized.columns[0].name == "totalrevenue"
        assert normalized.columns[1].name == "TotalRevenue"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_pie_saved_metric_uses_metric_casing(
        self,
        mock_get_context: Any,
        collision_dataset_context: DatasetContext,
    ) -> None:
        from superset.mcp_service.chart.schemas import PieChartConfig

        mock_get_context.return_value = collision_dataset_context

        config = PieChartConfig(
            chart_type="pie",
            dimension=ColumnRef(name="totalrevenue"),
            metric=ColumnRef(name="totalrevenue", saved_metric=True),
        )
        normalized = DatasetValidator.normalize_column_names(config, dataset_id=99)

        assert normalized.dimension.name == "totalrevenue"
        assert normalized.metric.name == "TotalRevenue"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_big_number_saved_metric_uses_metric_casing(
        self,
        mock_get_context: Any,
        collision_dataset_context: DatasetContext,
    ) -> None:
        from superset.mcp_service.chart.schemas import BigNumberChartConfig

        mock_get_context.return_value = collision_dataset_context

        config = BigNumberChartConfig(
            chart_type="big_number",
            metric=ColumnRef(name="totalrevenue", saved_metric=True),
        )
        normalized = DatasetValidator.normalize_column_names(config, dataset_id=99)

        assert normalized.metric.name == "TotalRevenue"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_mixed_timeseries_saved_metrics_use_metric_casing(
        self,
        mock_get_context: Any,
        collision_dataset_context: DatasetContext,
    ) -> None:
        from superset.mcp_service.chart.schemas import (
            ColumnRef,
            MixedTimeseriesChartConfig,
        )

        context = DatasetContext(
            id=99,
            table_name="sales_data",
            schema="public",
            database_name="examples",
            available_columns=[
                {"name": "ds", "type": "TIMESTAMP", "is_temporal": True},
                {"name": "totalrevenue", "type": "DECIMAL", "is_numeric": True},
            ],
            available_metrics=[
                {
                    "name": "TotalRevenue",
                    "expression": "SUM(amount)",
                    "description": None,
                },
                {
                    "name": "OrderCount",
                    "expression": "COUNT(*)",
                    "description": None,
                },
            ],
        )
        mock_get_context.return_value = context

        config = MixedTimeseriesChartConfig(
            chart_type="mixed_timeseries",
            x=ColumnRef(name="ds"),
            y=[ColumnRef(name="totalrevenue", saved_metric=True)],
            y_secondary=[ColumnRef(name="ordercount", saved_metric=True)],
        )
        normalized = DatasetValidator.normalize_column_names(config, dataset_id=99)

        assert normalized.y[0].name == "TotalRevenue"
        assert normalized.y_secondary[0].name == "OrderCount"


class TestPreValidateAliasHandling:
    """pre_validate must accept schema field aliases, not just canonical names."""

    def test_xy_pre_validate_accepts_metrics_alias(self) -> None:
        from superset.mcp_service.chart.registry import get_registry

        plugin = get_registry().get("xy")
        assert plugin is not None

        config_with_alias = {
            "chart_type": "xy",
            "metrics": [{"name": "revenue", "aggregate": "SUM"}],
        }
        error = plugin.pre_validate(config_with_alias)
        assert error is None, f"pre_validate rejected 'metrics' alias: {error}"

    def test_mixed_timeseries_pre_validate_accepts_x_axis_alias(self) -> None:
        from superset.mcp_service.chart.registry import get_registry

        plugin = get_registry().get("mixed_timeseries")
        assert plugin is not None

        config_with_alias = {
            "chart_type": "mixed_timeseries",
            "x_axis": {"name": "ds"},
            "metrics": [{"name": "revenue", "aggregate": "SUM"}],
            "metrics_b": [{"name": "orders", "aggregate": "COUNT"}],
        }
        error = plugin.pre_validate(config_with_alias)
        assert error is None, f"pre_validate rejected aliases: {error}"

    def test_mixed_timeseries_pre_validate_still_rejects_truly_missing(self) -> None:
        from superset.mcp_service.chart.registry import get_registry

        plugin = get_registry().get("mixed_timeseries")
        assert plugin is not None

        config_missing_secondary = {
            "chart_type": "mixed_timeseries",
            "x": {"name": "ds"},
            "y": [{"name": "revenue", "aggregate": "SUM"}],
        }
        error = plugin.pre_validate(config_missing_secondary)
        assert error is not None


class TestNormalizePivotTableColumnRefs:
    """Test normalize_column_refs for PivotTableChartPlugin.

    Covers rows, metrics, columns, and filters — the four field groups that
    PivotTableChartPlugin.normalize_column_refs() processes.
    """

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_normalize_rows_case_mismatch(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Rows with wrong case are normalized to the canonical dataset column name."""
        mock_get_context.return_value = mock_dataset_context

        config = PivotTableChartConfig(
            chart_type="pivot_table",
            rows=[ColumnRef(name="productline")],
            metrics=[ColumnRef(name="sales", aggregate="SUM")],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.rows[0].name == "ProductLine"
        assert normalized.metrics[0].name == "Sales"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_normalize_columns_case_mismatch(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Optional column-grouping field is normalized when present."""
        mock_get_context.return_value = mock_dataset_context

        config = PivotTableChartConfig(
            chart_type="pivot_table",
            rows=[ColumnRef(name="ProductLine")],
            metrics=[ColumnRef(name="Sales", aggregate="SUM")],
            columns=[ColumnRef(name="PRODUCTLINE")],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.columns is not None
        assert normalized.columns[0].name == "ProductLine"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_normalize_filters_alongside_rows(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """Filters are normalized together with rows and metrics."""
        mock_get_context.return_value = mock_dataset_context

        config = PivotTableChartConfig(
            chart_type="pivot_table",
            rows=[ColumnRef(name="PRODUCTLINE")],
            metrics=[ColumnRef(name="QUANTITY_ORDERED", aggregate="SUM")],
            filters=[FilterConfig(column="orderdate", op=">", value="2023-01-01")],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.rows[0].name == "ProductLine"
        assert normalized.metrics[0].name == "quantity_ordered"
        assert normalized.filters is not None
        assert normalized.filters[0].column == "OrderDate"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_normalize_saved_metric_uses_canonical_metric_name(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """A saved_metric=True entry in metrics uses get_canonical_metric_name."""
        mock_get_context.return_value = mock_dataset_context

        config = PivotTableChartConfig(
            chart_type="pivot_table",
            rows=[ColumnRef(name="ProductLine")],
            metrics=[ColumnRef(name="totalrevenue", saved_metric=True)],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        assert normalized.metrics[0].name == "TotalRevenue"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_normalize_sql_expression_metric_skipped(
        self, mock_get_context, mock_dataset_context: DatasetContext
    ) -> None:
        """sql_expression metrics are skipped — no AttributeError on name=None."""
        mock_get_context.return_value = mock_dataset_context

        config = PivotTableChartConfig(
            chart_type="pivot_table",
            rows=[ColumnRef(name="ProductLine")],
            metrics=[
                ColumnRef(
                    name=None,
                    sql_expression="SUM(Sales * 1.1)",
                    label="Adjusted Sales",
                ),
                ColumnRef(name="sales", aggregate="AVG"),
            ],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=18)

        # sql_expression metric is passed through unchanged (name stays None)
        assert normalized.metrics[0].name is None
        assert normalized.metrics[0].sql_expression == "SUM(Sales * 1.1)"
        # ad-hoc metric is normalized
        assert normalized.metrics[1].name == "Sales"

    @patch.object(DatasetValidator, "_get_dataset_context")
    def test_normalize_multiple_rows_and_metrics(
        self, mock_get_context, uppercase_dataset_context: DatasetContext
    ) -> None:
        """Multiple rows and metrics entries are all normalized."""
        mock_get_context.return_value = uppercase_dataset_context

        config = PivotTableChartConfig(
            chart_type="pivot_table",
            rows=[
                ColumnRef(name="airline"),
                ColumnRef(name="distance", aggregate="AVG"),
            ],
            metrics=[
                ColumnRef(name="departure_delay", aggregate="AVG"),
                ColumnRef(name="arrival_delay", aggregate="SUM"),
            ],
        )

        normalized = DatasetValidator.normalize_column_names(config, dataset_id=24)

        assert normalized.rows[0].name == "AIRLINE"
        assert normalized.rows[1].name == "DISTANCE"
        assert normalized.metrics[0].name == "DEPARTURE_DELAY"
        assert normalized.metrics[1].name == "ARRIVAL_DELAY"


@pytest.mark.parametrize(
    "name", ["gross_margin", "Gross Margin", "  gRoSs MaRgIn  ", " GROSS_MARGIN "]
)
def test_saved_metric_display_name_normalization(name: str) -> None:
    """Display aliases resolve to saved identity, never an adhoc SQL metric."""
    context = DatasetContext(
        id=1,
        table_name="sales",
        schema=None,
        database_name="test",
        available_columns=[],
        available_metrics=[{"name": "gross_margin", "verbose_name": " Gross Margin "}],
    )
    ref = ColumnRef(name=name, saved_metric=True)
    assert DatasetValidator._validate_saved_metrics([ref], context) is None
    assert DatasetValidator.get_canonical_metric_name(name, context) == "gross_margin"


@pytest.mark.parametrize(
    ("name", "metrics", "expected"),
    [
        (
            "Gross Margin",
            [
                {"name": "Gross Margin"},
                {"name": "other", "verbose_name": "Gross Margin"},
            ],
            "Gross Margin",
        ),
        (
            "gross_margin",
            [
                {"name": "gross_margin", "verbose_name": "Margin"},
                {"name": "other", "verbose_name": "Margin"},
            ],
            "gross_margin",
        ),
        ("Total", [{"name": "total", "verbose_name": "TOTAL"}], "total"),
        ("missing", [{"name": "gross_margin", "verbose_name": None}], "missing"),
    ],
)
def test_saved_metric_exact_name_precedence(
    name: str, metrics: list[dict[str, str | None]], expected: str
) -> None:
    """Exact canonical spelling wins, and one metric's own aliases do not collide."""
    context = DatasetContext(
        id=1,
        table_name="sales",
        schema=None,
        database_name="test",
        available_columns=[],
        available_metrics=metrics,
    )
    assert DatasetValidator.get_canonical_metric_name(name, context) == expected


@pytest.mark.parametrize(
    "metrics",
    [
        [
            {"name": "gross_margin", "verbose_name": "Margin"},
            {"name": "net_margin", "verbose_name": " margin "},
        ],
        [{"name": "Margin"}, {"name": "net_margin", "verbose_name": "Margin"}],
    ],
)
def test_saved_metric_display_name_ambiguity(metrics: list[dict[str, str]]) -> None:
    """Non-exact aliases cannot hide another metric's technical or display name."""
    from superset.mcp_service.chart.validation.dataset_validator import (
        AmbiguousDatasetReferenceError,
    )

    context = DatasetContext(
        id=1,
        table_name="sales",
        schema=None,
        database_name="test",
        available_columns=[],
        available_metrics=metrics,
    )
    with pytest.raises(AmbiguousDatasetReferenceError) as exc:
        DatasetValidator.get_canonical_metric_name(" MARGIN ", context)
    assert exc.value.matches == sorted(metric["name"] for metric in metrics)
    error = DatasetValidator._validate_unambiguous_references(
        [ColumnRef(name=" MARGIN ", saved_metric=True)], context
    )
    assert error is not None
    assert error.error_code == "AMBIGUOUS_DATASET_REFERENCE"
    assert "matches multiple technical or display names" in error.details
    for metric in metrics:
        assert metric["name"] in error.details


@pytest.mark.parametrize("chart_type", ["xy", "bullet", "gantt"])
def test_chart_config_saved_metric_display_name(chart_type: str) -> None:
    """Shared and specialized plugin normalizers preserve saved metric identity."""
    from superset.mcp_service.chart.registry import get_registry
    from superset.mcp_service.chart.schemas import BulletChartConfig, GanttChartConfig

    metric = ColumnRef(name=" Gross Margin ", saved_metric=True)
    configs = {
        "xy": XYChartConfig(x=ColumnRef(name="date"), y=[metric]),
        "bullet": BulletChartConfig(metric=metric),
        "gantt": GanttChartConfig(
            start_time=ColumnRef(name="date"),
            end_time=ColumnRef(name="end_date"),
            category=ColumnRef(name="category"),
            tooltip_metrics=[" Gross Margin "],
        ),
    }
    context = DatasetContext(
        id=1,
        table_name="sales",
        schema=None,
        database_name="test",
        available_columns=[
            {"name": "date"},
            {"name": "end_date"},
            {"name": "category"},
        ],
        available_metrics=[{"name": "gross_margin", "verbose_name": "Gross Margin"}],
    )
    plugin = get_registry().get(chart_type, include_disabled=True)
    assert plugin is not None
    normalized = plugin.normalize_column_refs(configs[chart_type], context)
    metrics = [
        ref for ref in plugin.extract_column_refs(normalized) if ref.saved_metric
    ]
    assert len(metrics) == 1
    assert metrics[0].name == "gross_margin"
    assert metrics[0].aggregate is None


@pytest.mark.parametrize("name", ["Gross Margin", "  gRoSs MaRgIn  "])
def test_unmarked_metric_display_name_hint(name: str) -> None:
    """An unmarked saved alias suggests the canonical saved-metric reference."""
    context = DatasetContext(
        id=1,
        table_name="sales",
        schema=None,
        database_name="test",
        available_columns=[],
        available_metrics=[{"name": "gross_margin", "verbose_name": "Gross Margin"}],
    )
    ref = ColumnRef(name=name, aggregate="SUM")
    error = DatasetValidator._validate_columns_exist([ref], context)
    assert error is not None
    assert error.error_code == "SAVED_METRIC_NOT_MARKED"
    assert '{"name": "gross_margin", "saved_metric": true}' in error.suggestions[0]
    context.available_columns = [{"name": ref.name}]
    assert DatasetValidator._validate_columns_exist([ref], context) is None


@pytest.mark.parametrize("key", ["name", "column_name", "column"])
@pytest.mark.parametrize("saved_metric", [False, True])
def test_metric_name_whitespace_is_trimmed_through_schema_round_trip(
    key: str, saved_metric: bool
) -> None:
    """Columns and saved references share trimming and sanitization."""
    ref = ColumnRef.model_validate(
        {key: " \x0b<b>Gross\u200b Margin</b> ", "saved_metric": saved_metric}
    )
    expected = "Gross Margin"
    assert ref.name == expected
    assert ColumnRef.model_validate(ref.model_dump()).name == expected


@pytest.mark.parametrize(
    "name", ["  ", " \u200b ", " DROP table ", " javascript:alert(1) ", "x" * 256]
)
def test_saved_metric_names_reject_invalid_sanitized_input(name: str) -> None:
    """Saved metric names obey the same input validation as column names."""
    with pytest.raises(ValidationError):
        ColumnRef(name=name, saved_metric=True)


@pytest.mark.parametrize("bare", [False, True])
def test_xy_saved_display_name_sort_survives_mapping(bare: bool) -> None:
    """A saved-metric display-name sort must reach native x-axis sorting."""
    from superset.mcp_service.chart.chart_utils import map_config_to_form_data

    context = DatasetContext(
        id=1,
        table_name="sales",
        schema=None,
        database_name="test",
        available_columns=[{"name": "region", "type": "STRING"}],
        available_metrics=[{"name": "gross_margin", "verbose_name": "Gross Margin"}],
    )
    config = XYChartConfig(
        kind="bar",
        x=ColumnRef(name="region"),
        y=[ColumnRef(name="gross_margin", saved_metric=True)],
        sort_by=(
            "Gross Margin"
            if bare
            else SortByConfig(column="Gross Margin", saved_metric=True, ascending=True)
        ),
    )
    normalized = DatasetValidator.normalize_column_names(
        config, 1, dataset_context=context
    )
    form_data = map_config_to_form_data(normalized, temporal_columns=set())
    assert form_data["x_axis_sort"] == "gross_margin"
    assert form_data["x_axis_sort_asc"] is (not bare)
    assert not form_data.get("_mcp_warnings")


def test_bullet_saved_metric_whitespace_matches_order_by() -> None:
    """Trim saved names before schema-level order-by label validation."""
    from superset.mcp_service.chart.schemas import BulletChartConfig

    config = BulletChartConfig(
        metric=ColumnRef(name=" Revenue ", saved_metric=True),
        order_by=[{"column": "Revenue"}],
    )
    assert config.metric.name == "Revenue"


def test_xy_saved_metric_whitespace_cannot_hide_duplicate_labels() -> None:
    """Schema validation rejects identical output names with different padding."""
    with pytest.raises(ValidationError, match="[Dd]uplicate"):
        XYChartConfig(
            x=ColumnRef(name="region"),
            y=[
                ColumnRef(name="Revenue", saved_metric=True),
                ColumnRef(name=" Revenue ", saved_metric=True),
            ],
        )


@pytest.mark.parametrize("saved_metric", [False, True])
def test_empty_markup_column_name_is_rejected(saved_metric: bool) -> None:
    """An empty sanitized name is invalid for both columns and saved metrics."""
    with pytest.raises(ValidationError):
        ColumnRef(name=" <b></b> ", saved_metric=saved_metric)


def test_unmarked_ambiguous_metric_display_name_lists_candidates() -> None:
    """Missing saved_metric must not hide an ambiguous display-name match."""
    context = DatasetContext(
        id=1,
        table_name="sales",
        schema=None,
        database_name="test",
        available_columns=[],
        available_metrics=[
            {"name": "gross_margin", "verbose_name": "Margin"},
            {"name": "net_margin", "verbose_name": "Margin"},
        ],
    )
    error = DatasetValidator._validate_columns_exist(
        [ColumnRef(name="Margin")], context
    )
    assert error is not None
    assert error.error_code == "AMBIGUOUS_DATASET_REFERENCE"
    assert "gross_margin" in error.details
    assert "net_margin" in error.details


def test_padded_exact_technical_metric_wins_over_display_alias() -> None:
    """Trim schema names before choosing exact technical names over display aliases."""
    context = DatasetContext(
        id=1,
        table_name="sales",
        schema=None,
        database_name="test",
        available_columns=[],
        available_metrics=[
            {"name": "Revenue", "verbose_name": "Gross Revenue"},
            {"name": "net_revenue", "verbose_name": "Revenue"},
        ],
    )
    refs, error = DatasetValidator.normalize_metric_references(
        [ColumnRef(name=" Revenue ", saved_metric=True)], 1, dataset_context=context
    )
    assert error is None
    assert refs[0].name == "Revenue"
    assert refs[0].saved_metric is True


@pytest.mark.parametrize("ambiguous", [False, True])
def test_xy_bare_display_sort_respects_metric_ambiguity(ambiguous: bool) -> None:
    """Bare metric sorts use the same candidate rules as explicit saved sorts."""
    from superset.mcp_service.chart.validation.dataset_validator import (
        AmbiguousDatasetReferenceError,
    )

    context = DatasetContext(
        id=1,
        table_name="sales",
        schema=None,
        database_name="test",
        available_columns=[{"name": "region", "type": "STRING"}],
        available_metrics=[
            {"name": "gross_margin", "verbose_name": "Margin"},
            {
                "name": "net_margin",
                "verbose_name": "Margin" if ambiguous else "Net Margin",
            },
        ],
    )
    config = XYChartConfig(
        x=ColumnRef(name="region"),
        y=[ColumnRef(name="gross_margin", saved_metric=True)],
        sort_by="Margin",
    )
    if ambiguous:
        with pytest.raises(
            AmbiguousDatasetReferenceError, match="gross_margin.*net_margin"
        ):
            DatasetValidator.normalize_column_names(config, 1, dataset_context=context)
    else:
        normalized = DatasetValidator.normalize_column_names(
            config, 1, dataset_context=context
        )
        assert isinstance(normalized.sort_by, SortByConfig)
        assert normalized.sort_by.column == "gross_margin"


def test_ungrouped_bullet_display_metric_order_survives_mapping() -> None:
    """Ungrouped Bullet order_by follows the normalized metric output."""
    from superset.mcp_service.chart.chart_utils import map_config_to_form_data
    from superset.mcp_service.chart.schemas import BulletChartConfig

    context = DatasetContext(
        id=1,
        table_name="sales",
        schema=None,
        database_name="test",
        available_columns=[],
        available_metrics=[{"name": "gross_margin", "verbose_name": "Gross Margin"}],
    )
    config = BulletChartConfig(
        metric=ColumnRef(name="Gross Margin", saved_metric=True),
        order_by=[{"column": "Gross Margin", "ascending": True}],
    )
    normalized = DatasetValidator.normalize_column_names(
        config, 1, dataset_context=context
    )
    assert normalized.order_by[0].column == "gross_margin"
    form_data = map_config_to_form_data(normalized, temporal_columns=set())
    assert form_data["orderby"] == [["gross_margin", True]]


def test_dataset_pipeline_rejects_canonical_duplicate_labels() -> None:
    """The dataset creation pipeline must not fall back to unresolved aliases."""
    context = DatasetContext(
        id=1,
        table_name="sales",
        schema=None,
        database_name="test",
        available_columns=[{"name": "region", "type": "STRING"}],
        available_metrics=[{"name": "gross_margin", "verbose_name": "Gross Margin"}],
    )
    request = GenerateChartRequest(
        dataset_id=1,
        config=XYChartConfig(
            x=ColumnRef(name="region"),
            y=[
                ColumnRef(name="gross_margin", saved_metric=True),
                ColumnRef(name="Gross Margin", saved_metric=True),
            ],
        ),
    )
    with patch.object(ValidationPipeline, "_get_dataset_context", return_value=context):
        result = ValidationPipeline.validate_request_with_warnings(request.model_dump())
    assert not result.is_valid
    assert result.error is not None
    assert result.error.error_code == "VALIDATION_ERROR"
    assert "Duplicate column/metric labels:" in result.error.details
    assert "input_value" not in result.error.details
    assert "errors.pydantic.dev" not in result.error.details


def test_non_schema_normalization_error_uses_safe_error_response() -> None:
    """Non-Pydantic failures have a stable code without leaking exception text."""
    error = ValueError("private normalization failure")
    with patch(
        "superset.utils.error_sanitization.is_sanitization_required", return_value=False
    ):
        response = DatasetValidator.normalization_error(error)
    assert response.error_code == "CHART_NORMALIZATION_ERROR"
    assert response.error_type == "chart_normalization_error"
    assert "private normalization failure" not in response.details
    assert response.suggestions

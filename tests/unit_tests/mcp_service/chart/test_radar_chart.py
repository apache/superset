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

"""Tests for the radar chart type plugin.

Schema validation, form_data mapping (matching the frontend Radar buildQuery
contract for viz_type ``radar`` — multiple ``metrics`` forming the axes plus
an optional ``groupby`` for the series polygons), and registry integration.
"""

from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from superset.mcp_service.chart.chart_utils import (
    map_radar_config,
    merge_form_data_for_update,
)
from superset.mcp_service.chart.schemas import ChartConfig, RadarChartConfig


class TestRadarChartConfigSchema:
    """RadarChartConfig schema validation."""

    def test_basic_radar_config(self) -> None:
        config = RadarChartConfig(
            chart_type="radar",
            metrics=[
                {"name": "speed", "aggregate": "AVG"},
                {"name": "power", "aggregate": "AVG"},
                {"name": "range", "aggregate": "AVG"},
            ],
        )
        assert len(config.metrics) == 3
        assert config.groupby is None  # series grouping is optional
        assert config.row_limit == 10  # frontend controlPanel default

    def test_radar_missing_metrics(self) -> None:
        with pytest.raises(ValidationError):
            RadarChartConfig(chart_type="radar", groupby=[{"name": "model"}])

    def test_radar_empty_metrics_rejected(self) -> None:
        with pytest.raises(ValidationError):
            RadarChartConfig(chart_type="radar", metrics=[])

    def test_radar_rejects_extra_fields(self) -> None:
        with pytest.raises(ValidationError):
            RadarChartConfig(
                chart_type="radar",
                metrics=[{"name": "speed", "aggregate": "AVG"}],
                bogus=1,
            )

    def test_radar_groupby_rejects_aggregate(self) -> None:
        """An aggregate makes a series column metric-like; reject it."""
        with pytest.raises(ValidationError):
            RadarChartConfig(
                chart_type="radar",
                metrics=[{"name": "speed", "aggregate": "AVG"}],
                groupby=[{"name": "model", "aggregate": "SUM"}],
            )

    def test_radar_bare_axis_records_sum(self) -> None:
        """Each axis is a metric slot, so a bare column is summed.

        create_metric_object applies that default when it builds form_data.
        Recording it here keeps the aggregate-compatibility check from
        skipping the ref, so SUM of a text column is rejected up front
        instead of rendering a polygon of zeros.
        """
        config = RadarChartConfig(
            chart_type="radar",
            metrics=[{"name": "speed"}, {"name": "power", "aggregate": "AVG"}],
        )

        assert config.metrics[0].aggregate == "SUM"
        assert config.metrics[0].is_metric
        assert config.metrics[1].aggregate == "AVG"  # explicit one untouched

    def test_radar_bare_axis_is_aggregate_checked(self) -> None:
        """The recorded SUM must reach the dataset aggregate check."""
        from superset.mcp_service.chart.plugins.radar import RadarChartPlugin
        from superset.mcp_service.chart.validation.dataset_validator import (
            DatasetValidator,
        )
        from superset.mcp_service.common.error_schemas import DatasetContext

        context = DatasetContext(
            id=1,
            table_name="cars",
            schema=None,
            database_name="database",
            available_columns=[
                {"name": "model", "type": "VARCHAR", "is_numeric": False},
                {"name": "speed", "type": "BIGINT", "is_numeric": True},
            ],
            available_metrics=[],
        )
        config = RadarChartConfig(chart_type="radar", metrics=[{"name": "model"}])

        errors = DatasetValidator._validate_aggregations(
            RadarChartPlugin().extract_column_refs(config), context
        )

        assert errors, "SUM(model) on a VARCHAR column must be rejected"
        assert errors[0].error_type == "invalid_aggregation"

    def test_radar_groupby_rejects_saved_metric(self) -> None:
        with pytest.raises(ValidationError):
            RadarChartConfig(
                chart_type="radar",
                metrics=[{"name": "speed", "aggregate": "AVG"}],
                groupby=[{"name": "count", "saved_metric": True}],
            )

    def test_radar_metric_accepts_saved_metric(self) -> None:
        """A saved metric is a valid radar axis."""
        config = RadarChartConfig(
            chart_type="radar",
            metrics=[{"name": "efficiency_score", "saved_metric": True}],
        )
        assert config.metrics[0].saved_metric is True

    def test_chart_config_union_dispatches_radar(self) -> None:
        config = TypeAdapter(ChartConfig).validate_python(
            {
                "chart_type": "radar",
                "metrics": [{"name": "speed", "aggregate": "AVG"}],
            }
        )
        assert isinstance(config, RadarChartConfig)


class TestMapRadarConfig:
    """form_data mapping must match the frontend Radar buildQuery."""

    def test_basic_radar_form_data(self) -> None:
        config = RadarChartConfig(
            chart_type="radar",
            metrics=[
                {"name": "speed", "aggregate": "AVG"},
                {"name": "power", "aggregate": "AVG"},
            ],
        )
        form_data = map_radar_config(config)
        assert form_data["viz_type"] == "radar"
        assert [m["label"] for m in form_data["metrics"]] == [
            "AVG(speed)",
            "AVG(power)",
        ]
        assert form_data["groupby"] == []
        assert form_data["row_limit"] == 10

    def test_radar_form_data_with_series_and_filters(self) -> None:
        config = RadarChartConfig(
            chart_type="radar",
            metrics=[{"name": "speed", "aggregate": "AVG"}],
            groupby=[{"name": "model"}],
            filters=[{"column": "year", "op": "=", "value": 2026}],
        )
        form_data = map_radar_config(config)
        assert form_data["groupby"] == ["model"]
        assert form_data["adhoc_filters"], "filters must map to adhoc_filters"

    def test_radar_saved_metric_maps_to_name_string(self) -> None:
        config = RadarChartConfig(
            chart_type="radar",
            metrics=[{"name": "efficiency_score", "saved_metric": True}],
        )
        assert map_radar_config(config)["metrics"] == ["efficiency_score"]


class TestRadarQueryContext:
    """The built query must ORDER BY the first metric descending.

    Radar's frontend buildQuery always orders by the first metric; the MCP
    mapper emits sort_by_metric so the shared builder does the same, keeping
    the top-N polygons deterministic under a row_limit.
    """

    def test_orders_by_first_metric_descending(self, monkeypatch) -> None:
        from superset.mcp_service.chart import chart_helpers

        monkeypatch.setattr(
            chart_helpers,
            "resolve_datasource_engine",
            lambda datasource_id, datasource_type: "base",
        )
        config = RadarChartConfig(
            chart_type="radar",
            metrics=[
                {"name": "speed", "aggregate": "AVG"},
                {"name": "power", "aggregate": "AVG"},
            ],
            groupby=[{"name": "model"}],
        )
        form_data = map_radar_config(config)
        assert form_data["sort_by_metric"] is True
        queries = chart_helpers.build_query_dicts_from_form_data(form_data, 1, "table")
        orderby = queries[0].get("orderby")
        assert orderby, "sort_by_metric must produce an orderby"
        assert orderby[0][1] is False, "ordering must be descending by first metric"


class TestRadarPluginRegistry:
    """Plugin registration and viz-type resolution."""

    def test_radar_plugin_registered(self) -> None:
        from superset.mcp_service.chart import registry

        plugin = registry.get("radar")
        assert plugin is not None
        assert plugin.resolve_viz_type(None) == "radar"

    def test_display_name_resolves(self) -> None:
        from superset.mcp_service.chart.registry import display_name_for_viz_type

        assert display_name_for_viz_type("radar") == "Radar Chart"

    def test_pre_validate_missing_metrics(self) -> None:
        from superset.mcp_service.chart import registry

        plugin = registry.get("radar")
        assert plugin is not None
        error = plugin.pre_validate({"chart_type": "radar"})
        assert error is not None
        assert "metrics" in error.message


class TestRadarRecommendationCategory:
    """Radar is discoverable through the chart type schema tool."""

    def test_get_chart_type_schema_includes_radar(self) -> None:
        from superset.mcp_service.chart.tool.get_chart_type_schema import (
            _CHART_TYPE_ADAPTERS,
        )

        assert "radar" in _CHART_TYPE_ADAPTERS


class TestRadarPartialUpdate:
    """update_chart keeps saved radar controls the update leaves out."""

    _SAVED = {
        "chart_type": "radar",
        "metrics": [
            {"name": "speed", "aggregate": "AVG"},
            {"name": "power", "aggregate": "AVG"},
        ],
        "groupby": [{"name": "car"}],
        "row_limit": 7,
        "color_scheme": "bnbColors",
    }

    def _merge(self, update: dict[str, Any]) -> dict[str, Any]:
        existing = map_radar_config(RadarChartConfig.model_validate(self._SAVED))
        config = RadarChartConfig.model_validate(update)
        return merge_form_data_for_update(existing, map_radar_config(config), config)

    def test_metric_only_update_keeps_omitted_controls(self) -> None:
        merged = self._merge(
            {"chart_type": "radar", "metrics": [{"name": "range", "aggregate": "MAX"}]}
        )
        assert [m["label"] for m in merged["metrics"]] == ["MAX(range)"]
        assert merged["row_limit"] == 7
        assert merged["color_scheme"] == "bnbColors"
        assert merged["groupby"] == ["car"]

    def test_explicit_values_replace_saved_controls(self) -> None:
        merged = self._merge(
            {
                "chart_type": "radar",
                "metrics": [{"name": "range", "aggregate": "MAX"}],
                "groupby": [],
                "row_limit": 10,
                "color_scheme": "supersetColors",
            }
        )
        assert merged["row_limit"] == 10
        assert merged["color_scheme"] == "supersetColors"
        assert merged["groupby"] == []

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

"""Tests for the funnel chart type plugin.

Schema validation, form_data mapping (matching the frontend Funnel
buildQuery contract for viz_type ``funnel`` — a single ``groupby`` dimension
plus one ``metric``), native ``groupby`` aliasing, and registry integration.
"""

import pytest
from pydantic import TypeAdapter, ValidationError

from superset.mcp_service.chart.chart_utils import map_funnel_config
from superset.mcp_service.chart.schemas import ChartConfig, FunnelChartConfig


class TestFunnelChartConfigSchema:
    """FunnelChartConfig schema validation."""

    def test_basic_funnel_config(self) -> None:
        config = FunnelChartConfig(
            chart_type="funnel",
            dimension={"name": "stage"},
            metric={"name": "leads", "aggregate": "SUM"},
        )
        assert config.dimension.name == "stage"
        assert config.sort_by_metric is True  # frontend controlPanel default
        assert config.row_limit == 10  # frontend controlPanel default

    def test_funnel_missing_dimension(self) -> None:
        with pytest.raises(ValidationError):
            FunnelChartConfig(
                chart_type="funnel",
                metric={"name": "leads", "aggregate": "SUM"},
            )

    def test_funnel_missing_metric(self) -> None:
        with pytest.raises(ValidationError):
            FunnelChartConfig(chart_type="funnel", dimension={"name": "stage"})

    def test_funnel_rejects_extra_fields(self) -> None:
        with pytest.raises(ValidationError):
            FunnelChartConfig(
                chart_type="funnel",
                dimension={"name": "stage"},
                metric={"name": "leads", "aggregate": "SUM"},
                bogus=1,
            )

    def test_funnel_dimension_rejects_aggregate(self) -> None:
        """An aggregate makes the dimension metric-like; reject it."""
        with pytest.raises(ValidationError):
            FunnelChartConfig(
                chart_type="funnel",
                dimension={"name": "stage", "aggregate": "COUNT"},
                metric={"name": "leads", "aggregate": "SUM"},
            )

    def test_funnel_dimension_rejects_saved_metric(self) -> None:
        """The dimension is a category, not a metric."""
        with pytest.raises(ValidationError):
            FunnelChartConfig(
                chart_type="funnel",
                dimension={"name": "count", "saved_metric": True},
                metric={"name": "leads", "aggregate": "SUM"},
            )

    def test_groupby_alias_for_dimension(self) -> None:
        """Superset-native 'groupby' is accepted for the dimension field."""
        config = FunnelChartConfig.model_validate(
            {
                "chart_type": "funnel",
                "groupby": {"name": "stage"},
                "metric": {"name": "leads", "aggregate": "SUM"},
            }
        )
        assert config.dimension.name == "stage"

    def test_chart_config_union_dispatches_funnel(self) -> None:
        config = TypeAdapter(ChartConfig).validate_python(
            {
                "chart_type": "funnel",
                "dimension": {"name": "stage"},
                "metric": {"name": "leads", "aggregate": "SUM"},
            }
        )
        assert isinstance(config, FunnelChartConfig)


class TestMapFunnelConfig:
    """form_data mapping must match the frontend Funnel buildQuery."""

    def test_basic_funnel_form_data(self) -> None:
        config = FunnelChartConfig(
            chart_type="funnel",
            dimension={"name": "stage"},
            metric={"name": "leads", "aggregate": "SUM"},
        )
        form_data = map_funnel_config(config)
        assert form_data["viz_type"] == "funnel"
        # frontend funnel buildQuery reads a groupby list + a single metric
        assert form_data["groupby"] == ["stage"]
        assert form_data["metric"]["label"] == "SUM(leads)"
        assert form_data["sort_by_metric"] is True
        assert form_data["row_limit"] == 10

    def test_funnel_form_data_with_filters_and_no_sort(self) -> None:
        config = FunnelChartConfig(
            chart_type="funnel",
            dimension={"name": "stage"},
            metric={"name": "leads", "aggregate": "SUM"},
            sort_by_metric=False,
            filters=[{"column": "year", "op": "=", "value": 2026}],
        )
        form_data = map_funnel_config(config)
        assert form_data["sort_by_metric"] is False
        assert form_data["adhoc_filters"], "filters must map to adhoc_filters"

    def test_funnel_saved_metric_maps_to_name_string(self) -> None:
        config = FunnelChartConfig(
            chart_type="funnel",
            dimension={"name": "stage"},
            metric={"name": "conversion_rate", "saved_metric": True},
        )
        form_data = map_funnel_config(config)
        # saved metrics are passed as a bare name string for query resolution
        assert form_data["metric"] == "conversion_rate"


class TestFunnelQueryContext:
    """sort_by_metric must reach the built query as an orderby.

    The MCP query builder never reads a top-level form_data['orderby'], so the
    ordering has to be emitted into the query dict — otherwise row_limit
    truncates an unordered result (arbitrary stages instead of the top-N).
    """

    def test_sort_by_metric_becomes_orderby(self, monkeypatch) -> None:
        from superset.mcp_service.chart import chart_helpers

        monkeypatch.setattr(
            chart_helpers,
            "resolve_datasource_engine",
            lambda datasource_id, datasource_type: "base",
        )
        config = FunnelChartConfig(
            chart_type="funnel",
            dimension={"name": "stage"},
            metric={"name": "leads", "aggregate": "SUM"},
        )
        form_data = map_funnel_config(config)
        queries = chart_helpers.build_query_dicts_from_form_data(form_data, 1, "table")
        orderby = queries[0].get("orderby")
        assert orderby, "sort_by_metric must produce an orderby"
        assert orderby[0][1] is False, "ordering must be descending by the metric"


class TestFunnelPluginRegistry:
    """Plugin registration and viz-type resolution."""

    def test_funnel_plugin_registered(self) -> None:
        from superset.mcp_service.chart import registry

        plugin = registry.get("funnel")
        assert plugin is not None
        assert plugin.resolve_viz_type(None) == "funnel"

    def test_display_name_resolves(self) -> None:
        from superset.mcp_service.chart.registry import display_name_for_viz_type

        assert display_name_for_viz_type("funnel") == "Funnel Chart"

    def test_pre_validate_missing_fields(self) -> None:
        from superset.mcp_service.chart import registry

        plugin = registry.get("funnel")
        assert plugin is not None
        error = plugin.pre_validate({"chart_type": "funnel"})
        assert error is not None
        assert "dimension" in error.message
        assert "metric" in error.message

    def test_to_form_data_via_plugin(self) -> None:
        from superset.mcp_service.chart import registry

        plugin = registry.get("funnel")
        assert plugin is not None
        config = FunnelChartConfig(
            chart_type="funnel",
            dimension={"name": "stage"},
            metric={"name": "leads", "aggregate": "SUM"},
        )
        form_data = plugin.to_form_data(config)
        assert form_data["viz_type"] == "funnel"

    def test_plugin_owns_vega_lite_preview(self) -> None:
        """The plugin renders the funnel Vega-Lite preview itself."""
        from superset.mcp_service.chart import registry
        from superset.mcp_service.chart.schemas import VegaLitePreview

        plugin = registry.get("funnel")
        assert plugin is not None
        preview = plugin.vega_lite_preview(
            [{"stage": "Qualified", "revenue": 5}],
            {"viz_type": "funnel", "groupby": ["stage"], "metric": "revenue"},
        )
        assert isinstance(preview, VegaLitePreview)
        assert preview.specification["encoding"]["y"]["field"] == "stage"


class TestFunnelRecommendationCategory:
    """Funnel is categorized for chart recommendations."""

    def test_funnel_in_recommendation_category_map(self) -> None:
        from superset.mcp_service.chart.tool.get_chart_data import _VIZ_CATEGORY

        assert _VIZ_CATEGORY.get("funnel") == "funnel"

    def test_get_chart_type_schema_includes_funnel(self) -> None:
        from superset.mcp_service.chart.tool.get_chart_type_schema import (
            _CHART_TYPE_ADAPTERS,
        )

        assert "funnel" in _CHART_TYPE_ADAPTERS


def test_funnel_sort_by_metric_false_sends_no_orderby(monkeypatch) -> None:
    """Explore's Funnel buildQuery emits no orderby when sort_by_metric is off."""
    from superset.mcp_service.chart import chart_helpers

    monkeypatch.setattr(
        chart_helpers,
        "resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    config = FunnelChartConfig(
        chart_type="funnel",
        dimension={"name": "stage"},
        metric={"name": "leads", "aggregate": "SUM"},
        sort_by_metric=False,
    )
    queries = chart_helpers.build_query_dicts_from_form_data(
        map_funnel_config(config), 1, "table"
    )
    assert not queries[0].get("orderby")


def test_funnel_metric_only_update_keeps_saved_controls() -> None:
    """A metric-only update keeps the saved row_limit, palette and sorting."""
    from superset.mcp_service.chart.chart_utils import merge_form_data_for_update

    existing = map_funnel_config(
        FunnelChartConfig(
            chart_type="funnel",
            dimension={"name": "stage"},
            metric={"name": "leads", "aggregate": "SUM"},
            sort_by_metric=False,
            row_limit=25,
            color_scheme="lyftColors",
        )
    )
    update = FunnelChartConfig(
        chart_type="funnel",
        dimension={"name": "stage"},
        metric={"name": "revenue", "aggregate": "SUM"},
    )
    merged = merge_form_data_for_update(existing, map_funnel_config(update), update)
    assert merged["metric"]["label"] == "SUM(revenue)"
    assert merged["row_limit"] == 25
    assert merged["color_scheme"] == "lyftColors"
    assert merged["sort_by_metric"] is False


def test_funnel_rejects_bare_column_metric() -> None:
    """A bare column metric is rejected rather than silently becoming SUM()."""
    with pytest.raises(ValidationError, match="metric must define an aggregate"):
        FunnelChartConfig(
            chart_type="funnel",
            dimension={"name": "stage"},
            metric={"name": "leads"},
        )

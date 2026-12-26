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

"""
Unit tests for update_chart MCP tool
"""

import importlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from fastmcp import Client
from pydantic import ValidationError
from pytest_mock import MockerFixture

from superset.exceptions import SupersetSecurityException
from superset.mcp_service.app import mcp
from superset.mcp_service.chart.chart_helpers import (
    build_query_dicts_from_form_data,
    find_chart_by_identifier,
)
from superset.mcp_service.chart.chart_utils import DatasetValidationResult
from superset.mcp_service.chart.compile import CompileResult
from superset.mcp_service.chart.datasource_resolver import (
    ChartDatasource,
    resolve_semantic_view,
)
from superset.mcp_service.chart.schemas import (
    AxisConfig,
    ColumnRef,
    FilterConfig,
    GaugeChartConfig,
    GenerateChartResponse,
    LegendConfig,
    MixedTimeseriesChartConfig,
    TableChartConfig,
    UpdateChartRequest,
    XYChartConfig,
)
from superset.mcp_service.chart.tool.update_chart import (
    _build_preview_form_data,
    _build_update_payload,
)
from superset.utils import json
from superset.utils.core import DatasourceType
from tests.unit_tests.mcp_service.conftest import regular_user

# The __init__.py re-exports the update_chart *function*, so a plain
# `from ... import update_chart` gives the function, not the module.
# Use importlib to get the module for patch.object().
update_chart_module = importlib.import_module(
    "superset.mcp_service.chart.tool.update_chart"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("preview_mode", [False, True])
@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table"])
@pytest.mark.parametrize("row_filter", [False, True])
@pytest.mark.parametrize("saved_predicate", [None, "where", "having", "adhoc_filters"])
@pytest.mark.parametrize("explicit_source", [False, True])
@pytest.mark.parametrize(
    "saved_version,source_rebind",
    [(None, False), ("older-format", False), ("target-v1", True), (None, True)],
)
async def test_semantic_table_reselection_filter_intent(
    mocker: MockerFixture,
    preview_mode: bool,
    viz_type: str,
    saved_version: str | None,
    source_rebind: bool,
    row_filter: bool,
    explicit_source: bool,
    saved_predicate: str | None,
) -> None:
    """Certify complete selections only when saved predicate removal is explicit."""
    existing: dict[str, Any] = {
        "viz_type": viz_type,
        "datasource": "7__semantic_view",
        "all_columns": ["legacy_label"],
        "query_mode": "raw",
        "semantic_selection_version": saved_version,
    }
    if saved_predicate is not None:
        existing[saved_predicate] = (
            [
                {
                    "clause": "HAVING",
                    "expressionType": "SQL",
                    "sqlExpression": "legacy_label > 10",
                }
            ]
            if saved_predicate == "adhoc_filters"
            else "legacy_label > 10"
        )
    chart: Mock = Mock(
        id=12,
        uuid=None,
        slice_name="Revenue",
        viz_type=viz_type,
        datasource_id=7,
        datasource_type="semantic_view",
        params=json.dumps(existing),
    )
    target: ChartDatasource = ChartDatasource(
        Mock(
            columns=[Mock(column_name="member_id", type="STRING", is_dttm=False)],
            metrics=[],
            implementation=Mock(selection_identity_version="target-v1"),
        ),
        DatasourceType.SEMANTIC_VIEW,
        9 if source_rebind else 7,
        "Revenue",
    )
    mocker.patch.object(
        update_chart_module, "find_chart_by_identifier", return_value=chart
    )
    mocker.patch.object(
        update_chart_module, "resolve_semantic_view", return_value=target
    )
    mocker.patch("superset.utils.log.DBEventLogger.log")
    preview: MagicMock = mocker.patch.object(
        update_chart_module,
        "_create_preview_url",
        return_value=("http://localhost/explore/?form_data_key=key", "key", []),
    )
    write: MagicMock = mocker.patch("superset.commands.chart.update.UpdateChartCommand")
    write.return_value.run.return_value = chart

    def compile_candidate(
        form_data: dict[str, Any], *args: Any, **kwargs: Any
    ) -> CompileResult:
        assert form_data.get("semantic_selection_version") == "target-v1"
        assert form_data["all_columns"] == ["member_id"]
        queries: list[dict[str, Any]] = build_query_dicts_from_form_data(
            form_data, target.id, "semantic_view"
        )
        assert queries
        for query in queries:
            assert query["extras"]["semantic_selection_version"] == "target-v1"
            assert query["columns"] == ["member_id"]
            assert query["filters"] == (
                [{"col": "member_id", "op": "==", "val": "selected"}]
                if row_filter
                else []
            )
            assert not query["extras"].get("having")
            assert not query["extras"].get("where")
        return CompileResult(success=True)

    mocker.patch.object(
        update_chart_module, "_compile_chart", side_effect=compile_candidate
    )
    response: GenerateChartResponse = await update_chart_module.update_chart(
        UpdateChartRequest(
            identifier=12,
            view_id=9 if source_rebind else (7 if explicit_source else None),
            chart_name="Renamed",
            config=TableChartConfig.model_validate(
                {
                    "columns": [{"name": "member_id"}],
                    "filters": (
                        [{"column": "member_id", "op": "=", "value": "selected"}]
                        if row_filter
                        else []
                    ),
                }
            ),
            generate_preview=preview_mode,
            preview_formats=[],
        ),
        ctx=MagicMock(
            info=AsyncMock(),
            debug=AsyncMock(),
            error=AsyncMock(),
            report_progress=AsyncMock(),
        ),
    )
    if row_filter and saved_predicate is not None:
        assert not response.success
        assert response.error is not None
        assert "saved WHERE/HAVING predicates" in response.error.details
        write.assert_not_called()
        preview.assert_not_called()
        assert json.loads(chart.params) == existing
        return
    assert response.success, response.error
    candidate: dict[str, Any] = (
        preview.call_args.args[1]
        if preview_mode
        else json.loads(write.call_args.args[1]["params"])
    )
    assert candidate["semantic_selection_version"] == "target-v1"
    assert candidate["all_columns"] == ["member_id"]
    assert candidate["datasource"] == target.form_data_datasource
    assert candidate["viz_type"] == viz_type
    if preview_mode:
        assert candidate["slice_name"] == "Renamed"
    else:
        assert write.call_args.args[1]["slice_name"] == "Renamed"
        assert write.call_args.kwargs["expected_basis"] is not None
        assert write.call_args.kwargs["expected_basis"].params == chart.params
        assert write.call_args.kwargs["expected_basis"].datasource_id == 7
    assert json.loads(chart.params) == existing


@pytest.mark.asyncio
@pytest.mark.parametrize("preview_mode", [False, True])
@pytest.mark.parametrize(
    "case",
    [
        "filter_omission",
        "retained_time",
        "retained_external",
        "secondary",
        "source_only",
        "target_changed",
        "candidate_changed",
        "invalid_saved_json",
        "target_missing",
        "metadata_failure",
        "target_denied",
    ],
)
async def test_semantic_reselection_refuses_before_publication(
    mocker: MockerFixture, preview_mode: bool, case: str
) -> None:
    """Incomplete intent and changed target contracts cannot publish success."""
    existing: dict[str, Any] = {
        "viz_type": "table",
        "datasource": "7__semantic_view",
        "all_columns": ["member_id"],
        "query_mode": "raw",
        "semantic_selection_version": "target-v1" if case == "source_only" else None,
    }
    retained: dict[str, dict[str, Any]] = {
        "retained_time": {"granularity_sqla": "member_id"},
        "retained_external": {
            "extra_form_data": {
                "filters": [{"col": "member_id", "op": "==", "val": "x"}]
            }
        },
        "secondary": {"metrics_b": ["member_id"]},
    }
    existing.update(retained.get(case, {}))
    chart: Mock = Mock(
        id=12,
        uuid=None,
        slice_name="Revenue",
        viz_type="table",
        datasource_id=7,
        datasource_type="semantic_view",
        params="[" if case == "invalid_saved_json" else json.dumps(existing),
    )
    implementation: Mock = Mock(selection_identity_version="target-v1")
    target: ChartDatasource = ChartDatasource(
        Mock(
            columns=[Mock(column_name="member_id", type="STRING", is_dttm=False)],
            metrics=[],
            implementation=implementation,
        ),
        DatasourceType.SEMANTIC_VIEW,
        9 if case == "source_only" else 7,
        "Revenue",
    )
    mocker.patch.object(
        update_chart_module, "find_chart_by_identifier", return_value=chart
    )
    resolve: MagicMock = mocker.patch.object(
        update_chart_module, "resolve_semantic_view", return_value=target
    )
    mocker.patch("superset.utils.log.DBEventLogger.log")
    preview: MagicMock = mocker.patch.object(update_chart_module, "_create_preview_url")
    write: MagicMock = mocker.patch("superset.commands.chart.update.UpdateChartCommand")

    def compile_candidate(*args: Any, **kwargs: Any) -> CompileResult:
        if case == "target_changed":
            implementation.selection_identity_version = "target-v2"
        if case == "candidate_changed":
            args[0]["all_columns"] = ["legacy_label"]
        if case == "target_missing":
            resolve.return_value = None
        if case == "metadata_failure":
            resolve.side_effect = ValueError("Target metadata unavailable")
        if case == "target_denied":
            mocker.patch(
                "superset.mcp_service.chart.datasource_resolver.DatasourceDAO.get_datasource",
                return_value=target.explorable,
            )
            mocker.patch.object(
                target.explorable,
                "raise_for_access",
                side_effect=SupersetSecurityException(Mock()),
            )
            resolve.side_effect = resolve_semantic_view
        return CompileResult(success=True)

    compile_query: MagicMock = mocker.patch.object(
        update_chart_module, "_compile_chart", side_effect=compile_candidate
    )
    config: TableChartConfig | None = (
        None
        if case == "source_only"
        else TableChartConfig.model_validate(
            {
                "columns": [{"name": "member_id"}],
                **({} if case == "filter_omission" else {"filters": []}),
            }
        )
    )
    response: GenerateChartResponse = await update_chart_module.update_chart(
        UpdateChartRequest(
            identifier=12,
            config=config,
            view_id=9 if case == "source_only" else None,
            generate_preview=preview_mode,
            preview_formats=[],
        ),
        ctx=MagicMock(
            info=AsyncMock(),
            debug=AsyncMock(),
            error=AsyncMock(),
            report_progress=AsyncMock(),
        ),
    )
    preview.assert_not_called()
    write.assert_not_called()
    assert not response.success
    assert response.error is not None
    if case != "metadata_failure":
        assert "Explore" in response.error.details
    if case == "source_only":
        assert "no reselection supplied" in response.error.details
    assert compile_query.called is (
        case
        in {
            "target_changed",
            "candidate_changed",
            "target_missing",
            "metadata_failure",
            "target_denied",
        }
    )
    assert chart.params == (
        "[" if case == "invalid_saved_json" else json.dumps(existing)
    )


@pytest.mark.asyncio
async def test_semantic_update_refuses_off_chart_sort_metric(
    mocker: MockerFixture,
) -> None:
    """An update whose series ranking metric is off the chart is not written."""
    existing: dict[str, Any] = {
        "viz_type": "echarts_timeseries_line",
        "datasource": "7__semantic_view",
        "x_axis": "metric_time",
        "groupby": ["region"],
        "metrics": ["revenue"],
    }
    chart: Mock = Mock(
        id=12,
        uuid=None,
        slice_name="Revenue",
        viz_type="echarts_timeseries_line",
        datasource_id=7,
        datasource_type="semantic_view",
        params=json.dumps(existing),
    )
    target: ChartDatasource = ChartDatasource(
        Mock(
            columns=[
                Mock(column_name="region", type="STRING", is_dttm=False),
                Mock(column_name="metric_time", type="TIMESTAMP", is_dttm=True),
            ],
            metrics=[
                Mock(metric_name=name, expression=name, description=None, **extra)
                for name, extra in (
                    ("revenue", {"verbose_name": None}),
                    ("orders", {"verbose_name": "Order count"}),
                )
            ],
            implementation=Mock(selection_identity_version=None),
        ),
        DatasourceType.SEMANTIC_VIEW,
        7,
        "Revenue",
    )
    mocker.patch.object(
        update_chart_module, "find_chart_by_identifier", return_value=chart
    )
    mocker.patch.object(
        update_chart_module, "resolve_semantic_view", return_value=target
    )
    mocker.patch("superset.utils.log.DBEventLogger.log")
    write: MagicMock = mocker.patch("superset.commands.chart.update.UpdateChartCommand")
    compile_query: MagicMock = mocker.patch.object(
        update_chart_module, "_compile_chart", return_value=CompileResult(success=True)
    )
    response: GenerateChartResponse = await update_chart_module.update_chart(
        UpdateChartRequest(
            identifier=12,
            generate_preview=False,
            config=XYChartConfig(
                chart_type="xy",
                kind="line",
                x=ColumnRef(name="metric_time"),
                y=[ColumnRef(name="revenue", saved_metric=True)],
                group_by=[ColumnRef(name="region")],
                series_limit=5,
                series_limit_metric=ColumnRef(name="orders", saved_metric=True),
            ),
        ),
        ctx=MagicMock(
            info=AsyncMock(),
            debug=AsyncMock(),
            warning=AsyncMock(),
            error=AsyncMock(),
            report_progress=AsyncMock(),
        ),
    )
    assert not response.success
    assert response.error is not None
    assert response.error.message == (
        "Cannot sort by metric Order count because it is not among the chart's "
        "metrics. Add it to the chart's metrics or change the sort."
    )
    compile_query.assert_not_called()
    write.assert_not_called()


@pytest.mark.parametrize("operation", ["rename", "add_columns", "config"])
@pytest.mark.parametrize("saved_version", [None, "older-format"])
def test_existing_semantic_updates_do_not_stamp_selection_version(
    operation: str,
    saved_version: str | None,
) -> None:
    """Partial updates cannot bless retained selections with a current version."""
    existing: dict[str, Any] = {
        "viz_type": "ag-grid-table",
        "datasource": "1__semantic_view",
        "query_mode": "raw",
        "all_columns": ["region"],
    }
    if saved_version is not None:
        existing["semantic_selection_version"] = saved_version
    chart: Mock = Mock(
        id=7,
        datasource_id=1,
        datasource_type="semantic_view",
        viz_type="ag-grid-table",
        slice_name="Existing",
        params=json.dumps(existing),
    )
    config: TableChartConfig | None = (
        TableChartConfig(chart_type="table", columns=[ColumnRef(name="region")])
        if operation == "config"
        else None
    )
    request: UpdateChartRequest = UpdateChartRequest(
        identifier=7,
        chart_name="Renamed" if operation == "rename" else None,
        add_columns=[ColumnRef(name="country")] if operation == "add_columns" else None,
        config=config,
    )
    payload: dict[str, Any] | GenerateChartResponse = _build_update_payload(
        request, chart, parsed_config=config, temporal_columns=set()
    )
    preview: dict[str, Any] | GenerateChartResponse = _build_preview_form_data(
        request, chart, parsed_config=config, temporal_columns=set()
    )
    assert isinstance(payload, dict)
    assert isinstance(preview, dict)
    persisted: dict[str, Any] = json.loads(payload.get("params", chart.params))
    for form_data in (persisted, preview):
        # The existing config merge may drop the old marker; neither retaining
        # nor dropping it certifies these selections as current.
        assert form_data.get("semantic_selection_version") in (None, saved_version)
        assert (
            form_data.get("semantic_selection_version")
            != "snowflake-table-qualified-v1"
        )


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("operation", ["rename", "add_columns", "config"])
@pytest.mark.parametrize("saved_version", [None, "older-format", "target-v1"])
def test_partial_semantic_certification_dispatch(
    preview: bool, operation: str, saved_version: str | None
) -> None:
    """Only an outdated config update requires fresh certification."""
    chart: Mock = Mock(
        id=7,
        datasource_id=1,
        datasource_type="semantic_view",
        viz_type="table",
        slice_name="Existing",
        params=json.dumps(
            {
                "viz_type": "table",
                "datasource": "1__semantic_view",
                "all_columns": ["region"],
                "semantic_selection_version": saved_version,
            }
        ),
    )
    before: str = chart.params
    config: TableChartConfig | None = (
        TableChartConfig(columns=[ColumnRef(name="region")])
        if operation == "config"
        else None
    )
    request: UpdateChartRequest = UpdateChartRequest(
        identifier=7,
        chart_name="Renamed" if operation == "rename" else None,
        add_columns=[ColumnRef(name="country")] if operation == "add_columns" else None,
        config=config,
        generate_preview=preview,
    )
    target: ChartDatasource = ChartDatasource(
        Mock(implementation=Mock(selection_identity_version="target-v1")),
        DatasourceType.SEMANTIC_VIEW,
        1,
        "View",
    )
    result: dict[str, Any] | GenerateChartResponse | None = (
        update_chart_module._prepare_semantic_reselection(
            request, chart, config, target, set(), False
        )
    )
    if operation == "config" and saved_version != "target-v1":
        assert isinstance(result, GenerateChartResponse)
        assert not result.success
    else:
        assert result is None
    assert chart.params == before
    # Neither an unversioned target nor a physical dataset acquires a marker.
    target.explorable.implementation.selection_identity_version = None
    assert (
        update_chart_module._prepare_semantic_reselection(
            request, chart, config, target, set(), False
        )
        is None
    )
    assert (
        update_chart_module._prepare_semantic_reselection(
            request, chart, config, None, set(), False
        )
        is None
    )


@pytest.mark.parametrize(
    "saved_version", [None, "older-format", "snowflake-table-qualified-v1"]
)
@pytest.mark.parametrize("external_sources", [False, True])
def test_cross_viz_update_preserves_saved_semantic_version(
    saved_version: str | None,
    external_sources: bool,
) -> None:
    """A visualization change transports provenance without certifying it."""
    existing: dict[str, Any] = {
        "viz_type": "echarts_timeseries_bar",
        "datasource": "1__semantic_view",
        "x_axis": "region",
        "metrics": ["revenue"],
    }
    if saved_version is not None:
        existing["semantic_selection_version"] = saved_version
    if external_sources:
        existing["filters"] = [{"col": "region", "op": "IN", "val": ["West"]}]
        existing["semantic_selection_sources"] = [
            {"datasource": "2__semantic_view", "version": saved_version}
        ]
    chart: Mock = Mock(
        id=7,
        datasource_id=1,
        datasource_type="semantic_view",
        viz_type="echarts_timeseries_bar",
        slice_name="Existing",
        params=json.dumps(existing),
    )
    config: XYChartConfig = XYChartConfig(
        chart_type="xy",
        kind="line",
        x=ColumnRef(name="region"),
        y=[ColumnRef(name="revenue", saved_metric=True)],
    )
    request: UpdateChartRequest = UpdateChartRequest(identifier=7, config=config)
    payload: dict[str, Any] | GenerateChartResponse = _build_update_payload(
        request, chart, parsed_config=config, temporal_columns=set()
    )
    preview: dict[str, Any] | GenerateChartResponse = _build_preview_form_data(
        request, chart, parsed_config=config, temporal_columns=set()
    )
    assert isinstance(payload, dict)
    assert isinstance(preview, dict)
    persisted: dict[str, Any] = json.loads(payload["params"])
    form_data: dict[str, Any]
    for form_data in (persisted, preview):
        assert form_data["viz_type"] == "echarts_timeseries_line"
        assert form_data.get("semantic_selection_version") == saved_version
        assert ("semantic_selection_version" in form_data) == (
            saved_version is not None
        )

        if external_sources:
            queries: list[dict[str, Any]] = build_query_dicts_from_form_data(
                form_data, 1, "semantic_view"
            )
            assert queries
            query: dict[str, Any]
            for query in queries:
                assert query.get("extras", {}).get("semantic_selection_version") == (
                    "unverified-external-selections"
                    if saved_version is not None
                    else None
                )
            assert (
                form_data["semantic_selection_sources"]
                == existing["semantic_selection_sources"]
            )


class TestUpdateChart:
    """Tests for update_chart MCP tool."""

    @pytest.mark.asyncio
    async def test_update_chart_request_structure(self):
        """Test that chart update request structures are properly formed."""
        # Table chart update with numeric ID
        table_config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="region", label="Region"),
                ColumnRef(name="sales", label="Sales", aggregate="SUM"),
            ],
            filters=[FilterConfig(column="year", op="=", value="2024")],
            sort_by=["sales"],
        )
        table_request = UpdateChartRequest(identifier=123, config=table_config)
        assert table_request.identifier == 123
        # config is now Dict[str, Any] in the schema; validate via dict access
        assert table_request.config.chart_type == "table"
        assert len(table_request.config.columns) == 2
        assert table_request.config.columns[0].name == "region"
        assert table_request.config.columns[1].aggregate == "SUM"

        # Dataset column names may contain punctuation supported by Superset.
        parenthesized = ColumnRef(name="New Draft Apps (This Week)")
        assert parenthesized.name == "New Draft Apps (This Week)"

        # XY chart update with UUID
        xy_config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="value", aggregate="SUM")],
            kind="line",
            group_by=ColumnRef(name="category"),
            x_axis=AxisConfig(title="Date", format="smart_date"),
            y_axis=AxisConfig(title="Value", format="$,.2f"),
            legend=LegendConfig(show=True, position="top"),
        )
        xy_request = UpdateChartRequest(
            identifier="a1b2c3d4-e5f6-7890-abcd-ef1234567890", config=xy_config
        )
        assert xy_request.identifier == "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
        assert xy_request.config.chart_type == "xy"
        assert xy_request.config.x.name == "date"
        assert xy_request.config.y[0].aggregate == "SUM"
        assert xy_request.config.kind == "line"

    @pytest.mark.asyncio
    async def test_update_chart_with_chart_name(self):
        """Test updating chart with custom chart name."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )

        # Without custom name
        request1 = UpdateChartRequest(identifier=123, config=config)
        assert request1.chart_name is None

        # With custom name
        request2 = UpdateChartRequest(
            identifier=123, config=config, chart_name="Updated Sales Report"
        )
        assert request2.chart_name == "Updated Sales Report"

    def test_unrelated_config_update_preserves_existing_column_config(self) -> None:
        chart = Mock(
            datasource_id=7,
            params='{"viz_type":"table","column_config":{"Revenue":{"columnWidth":160}}}',
            slice_name="Revenue table",
        )
        request = UpdateChartRequest(
            identifier=123,
            config=TableChartConfig(
                chart_type="table",
                columns=[ColumnRef(name="revenue", aggregate="SUM")],
                row_limit=500,
            ),
        )

        payload = _build_update_payload(request, chart, request.config)

        assert isinstance(payload, dict)
        assert '"column_config": {"Revenue": {"columnWidth": 160}}' in payload["params"]

    @pytest.mark.parametrize("params", ["null", "[]", '"text"', "1", "true"])
    def test_config_update_treats_non_object_params_as_empty(self, params: str) -> None:
        chart = Mock(datasource_id=7, params=params, slice_name="Revenue table", id=123)
        request = UpdateChartRequest(
            identifier=123,
            config=TableChartConfig(
                chart_type="table", columns=[ColumnRef(name="revenue")]
            ),
        )

        payload = _build_update_payload(request, chart, request.config)

        assert isinstance(payload, dict)
        assert "column_config" not in json.loads(payload["params"])

    def test_explicit_column_update_merges_saved_ui_settings(self) -> None:
        chart = Mock(
            datasource_id=7,
            params=json.dumps(
                {
                    "viz_type": "table",
                    "column_config": {
                        "Revenue": {"columnWidth": 80, "visible": False},
                        "Region": {"customColumnName": "Sales region"},
                    },
                }
            ),
            slice_name="Revenue table",
        )
        config = TableChartConfig.model_validate(
            {
                "chart_type": "table",
                "columns": [{"name": "revenue", "aggregate": "SUM"}],
                "column_config": {"Revenue": {"columnWidth": 120}},
            }
        )
        request = UpdateChartRequest(identifier=123, config=config)

        payload = _build_update_payload(request, chart, config)

        assert isinstance(payload, dict)
        assert json.loads(payload["params"])["column_config"] == {
            "Revenue": {"columnWidth": 120, "visible": False},
            "Region": {"customColumnName": "Sales region"},
        }

    def test_explicit_null_clears_saved_column_setting(self) -> None:
        chart = Mock(
            datasource_id=7,
            params=json.dumps(
                {
                    "viz_type": "table",
                    "column_config": {"Revenue": {"columnWidth": 80, "visible": False}},
                }
            ),
            slice_name="Revenue table",
        )
        config = TableChartConfig.model_validate(
            {
                "chart_type": "table",
                "columns": [{"name": "revenue", "aggregate": "SUM"}],
                "column_config": {"Revenue": {"columnWidth": None}},
            }
        )
        request = UpdateChartRequest(identifier=123, config=config)

        payload = _build_update_payload(request, chart, config)

        assert isinstance(payload, dict)
        assert json.loads(payload["params"])["column_config"]["Revenue"] == {
            "columnWidth": None,
            "visible": False,
        }

    @pytest.mark.asyncio
    async def test_update_chart_preview_formats(self):
        """Test preview_formats options in update request."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )

        # Default preview formats
        request1 = UpdateChartRequest(identifier=123, config=config)
        assert request1.preview_formats == ["url"]

        # Custom preview formats
        request2 = UpdateChartRequest(
            identifier=123,
            config=config,
            preview_formats=["url", "ascii", "table"],
        )
        assert set(request2.preview_formats) == {"url", "ascii", "table"}

        # Empty preview formats (no extra previews after save)
        request3 = UpdateChartRequest(identifier=123, config=config, preview_formats=[])
        assert request3.preview_formats == []

    @pytest.mark.asyncio
    async def test_update_chart_identifier_types(self):
        """Test that identifier can be int or string (UUID)."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )

        # Integer ID
        request1 = UpdateChartRequest(identifier=123, config=config)
        assert request1.identifier == 123
        assert isinstance(request1.identifier, int)

        # String numeric ID
        request2 = UpdateChartRequest(identifier="456", config=config)
        assert request2.identifier == "456"
        assert isinstance(request2.identifier, str)

        # UUID string
        request3 = UpdateChartRequest(
            identifier="a1b2c3d4-e5f6-7890-abcd-ef1234567890", config=config
        )
        assert request3.identifier == "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
        assert isinstance(request3.identifier, str)

    @pytest.mark.asyncio
    async def test_update_chart_config_variations(self):
        """Test various chart configuration options in updates."""
        # Test all XY chart types
        chart_types = ["line", "bar", "area", "scatter"]
        for chart_type in chart_types:
            config = XYChartConfig(
                chart_type="xy",
                x=ColumnRef(name="x_col"),
                y=[ColumnRef(name="y_col")],
                kind=chart_type,
            )
            request = UpdateChartRequest(identifier=1, config=config)
            assert request.config.kind == chart_type

        # Test multiple Y columns
        multi_y_config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[
                ColumnRef(name="sales", aggregate="SUM"),
                ColumnRef(name="profit", aggregate="AVG"),
                ColumnRef(name="quantity", aggregate="COUNT"),
            ],
            kind="line",
        )
        request = UpdateChartRequest(identifier=1, config=multi_y_config)
        assert len(request.config.y) == 3
        assert request.config.y[1].aggregate == "AVG"

        # Test filter operators
        operators = ["=", "!=", ">", ">=", "<", "<="]
        filters = [FilterConfig(column="col", op=op, value="val") for op in operators]
        table_config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
            filters=filters,
        )
        request = UpdateChartRequest(identifier=1, config=table_config)
        assert len(request.config.filters) == 6

    @pytest.mark.asyncio
    async def test_update_chart_response_structure(self):
        """Test the expected response structure for chart updates."""
        # The response should contain these fields
        expected_response = {
            "chart": {
                "id": int,
                "slice_name": str,
                "viz_type": str,
                "url": str,
                "uuid": str,
                "updated": bool,
            },
            "error": None,
            "success": bool,
            "schema_version": str,
            "api_version": str,
        }

        # When chart update succeeds, these additional fields may be present
        optional_fields = [
            "previews",
            "capabilities",
            "semantics",
            "explore_url",
            "api_endpoints",
            "performance",
            "accessibility",
        ]

        # Validate structure expectations
        assert "chart" in expected_response
        assert "success" in expected_response
        assert len(optional_fields) > 0

    @pytest.mark.asyncio
    async def test_update_chart_axis_configurations(self):
        """Test axis configuration updates."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="sales")],
            x_axis=AxisConfig(
                title="Date",
                format="smart_date",
                scale="linear",
            ),
            y_axis=AxisConfig(
                title="Sales Amount",
                format="$,.2f",
                scale="log",
            ),
        )
        request = UpdateChartRequest(identifier=1, config=config)
        assert request.config.x_axis.title == "Date"
        assert request.config.x_axis.format == "smart_date"
        assert request.config.x_axis.scale == "linear"
        assert request.config.y_axis.title == "Sales Amount"
        assert request.config.y_axis.format == "$,.2f"
        assert request.config.y_axis.scale == "log"

    @pytest.mark.asyncio
    async def test_update_chart_legend_configurations(self):
        """Test legend configuration updates."""
        positions = ["top", "bottom", "left", "right"]
        for pos in positions:
            config = XYChartConfig(
                chart_type="xy",
                x=ColumnRef(name="x"),
                y=[ColumnRef(name="y")],
                legend=LegendConfig(show=True, position=pos),
            )
            request = UpdateChartRequest(identifier=1, config=config)
            assert request.config.legend.position == pos
            assert request.config.legend.show is True

        # Hidden legend
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="x"),
            y=[ColumnRef(name="y")],
            legend=LegendConfig(show=False),
        )
        request = UpdateChartRequest(identifier=1, config=config)
        assert request.config.legend.show is False

    @pytest.mark.asyncio
    async def test_update_chart_aggregation_functions(self):
        """Test all supported aggregation functions in updates."""
        aggs = ["SUM", "AVG", "COUNT", "MIN", "MAX", "COUNT_DISTINCT"]
        for agg in aggs:
            config = TableChartConfig(
                chart_type="table",
                columns=[ColumnRef(name="value", aggregate=agg)],
            )
            request = UpdateChartRequest(identifier=1, config=config)
            assert request.config.columns[0].aggregate == agg

    @pytest.mark.asyncio
    async def test_update_chart_error_responses(self):
        """Test expected error response structures use ChartGenerationError."""
        # Chart not found error
        error_response = GenerateChartResponse.model_validate(
            {
                "chart": None,
                "error": {
                    "error_type": "NotFound",
                    "message": "No chart found with identifier: 999",
                    "details": "No chart found with identifier: 999",
                },
                "success": False,
                "schema_version": "2.0",
                "api_version": "v1",
            }
        )
        assert error_response.success is False
        assert error_response.chart is None
        assert error_response.error is not None
        assert error_response.error.error_type == "NotFound"
        assert "chart found" in error_response.error.message.lower()

        # General update error
        update_error = GenerateChartResponse.model_validate(
            {
                "chart": None,
                "error": {
                    "error_type": "ValueError",
                    "message": "Chart update failed: Permission denied",
                    "details": "Permission denied",
                },
                "success": False,
                "schema_version": "2.0",
                "api_version": "v1",
            }
        )
        assert update_error.success is False
        assert update_error.error is not None
        assert "failed" in update_error.error.message.lower()

    @pytest.mark.asyncio
    async def test_chart_name_sanitization(self):
        """Test that chart names are properly sanitized."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )

        # Test with potentially problematic characters
        test_names = [
            "Normal Chart Name",
            "Chart with 'quotes'",
            'Chart with "double quotes"',
            "Chart with <brackets>",
        ]

        for name in test_names:
            request = UpdateChartRequest(identifier=1, config=config, chart_name=name)
            # Chart name should be set (sanitization happens in the validator)
            assert request.chart_name is not None

    @pytest.mark.asyncio
    async def test_update_chart_with_filters(self):
        """Test updating chart with various filter configurations."""
        filters = [
            FilterConfig(column="region", op="=", value="North"),
            FilterConfig(column="sales", op=">=", value=1000),
            FilterConfig(column="date", op=">", value="2024-01-01"),
        ]

        config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="region"),
                ColumnRef(name="sales"),
                ColumnRef(name="date"),
            ],
            filters=filters,
        )

        request = UpdateChartRequest(identifier=1, config=config)
        assert len(request.config.filters) == 3
        assert request.config.filters[0].column == "region"
        assert request.config.filters[1].op == ">="
        assert request.config.filters[2].value == "2024-01-01"

    @pytest.mark.asyncio
    async def test_update_chart_cache_control(self):
        """Test cache control parameters in update request."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )

        # Default cache settings
        request1 = UpdateChartRequest(identifier=1, config=config)
        assert request1.use_cache is True
        assert request1.force_refresh is False
        assert request1.cache_timeout is None

        # Custom cache settings
        request2 = UpdateChartRequest(
            identifier=1,
            config=config,
            use_cache=False,
            force_refresh=True,
            cache_timeout=300,
        )
        assert request2.use_cache is False
        assert request2.force_refresh is True
        assert request2.cache_timeout == 300


@pytest.fixture
def mcp_server():
    return mcp


@pytest.fixture(autouse=True)
def mock_auth():
    """Mock authentication for all tests."""
    with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
        mock_user = regular_user()
        mock_user.id = 1
        mock_user.username = "admin"
        mock_get_user.return_value = mock_user
        yield mock_get_user


class TestUpdateChartDatasetAccess:
    """Tests for dataset access validation in update_chart."""

    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_update_chart_dataset_access_denied(
        self, mock_db_session, mock_find_by_id, mock_validate, mcp_server
    ):
        """Test that update_chart returns error when dataset is inaccessible."""
        mock_chart = Mock()
        mock_chart.id = 1
        mock_chart.datasource_id = 10
        mock_find_by_id.return_value = mock_chart

        mock_validate.return_value = DatasetValidationResult(
            is_valid=False,
            dataset_id=10,
            dataset_name="restricted_dataset",
            warnings=[],
            error="Access denied to dataset 'restricted_dataset' (ID: 10). "
            "You do not have permission to view this dataset.",
        )

        request = {
            "identifier": 1,
            "config": {
                "chart_type": "table",
                "columns": [{"name": "col1"}],
            },
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("update_chart", {"request": request})

            assert result.structured_content["success"] is False
            assert result.structured_content["chart"] is None
            error = result.structured_content["error"]
            assert error["error_type"] == "DatasetNotAccessible"
            assert "Access denied" in error["message"]

    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_update_chart_dataset_not_found(
        self, mock_db_session, mock_find_by_id, mock_validate, mcp_server
    ):
        """Test that update_chart returns error when dataset is deleted."""
        mock_chart = Mock()
        mock_chart.id = 1
        mock_chart.datasource_id = 99
        mock_find_by_id.return_value = mock_chart

        mock_validate.return_value = DatasetValidationResult(
            is_valid=False,
            dataset_id=99,
            dataset_name=None,
            warnings=[],
            error="Dataset (ID: 99) has been deleted or does not exist.",
        )

        request = {
            "identifier": 1,
            "config": {
                "chart_type": "table",
                "columns": [{"name": "col1"}],
            },
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("update_chart", {"request": request})

            assert result.structured_content["success"] is False
            assert result.structured_content["chart"] is None
            error = result.structured_content["error"]
            assert error["error_type"] == "DatasetNotAccessible"
            assert "deleted" in error["message"]


class TestFindChart:
    """Tests for find_chart_by_identifier helper (moved to chart_helpers)."""

    @patch("superset.daos.chart.ChartDAO.find_by_id")
    def test_find_chart_by_numeric_id(self, mock_find):
        """Numeric int identifier calls find_by_id with int."""
        mock_chart = Mock()
        mock_find.return_value = mock_chart

        result = find_chart_by_identifier(42)

        mock_find.assert_called_once_with(42)
        assert result is mock_chart

    @patch("superset.daos.chart.ChartDAO.find_by_id")
    def test_find_chart_by_numeric_string(self, mock_find):
        """String-digit identifier is converted to int."""
        mock_chart = Mock()
        mock_find.return_value = mock_chart

        result = find_chart_by_identifier("123")

        mock_find.assert_called_once_with(123)
        assert result is mock_chart

    @patch("superset.daos.chart.ChartDAO.find_by_id")
    def test_find_chart_by_uuid(self, mock_find):
        """Non-digit string identifier looks up by uuid column."""
        mock_chart = Mock()
        mock_find.return_value = mock_chart

        uuid = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
        result = find_chart_by_identifier(uuid)

        mock_find.assert_called_once_with(uuid, id_column="uuid")
        assert result is mock_chart

    @patch("superset.daos.chart.ChartDAO.find_by_id")
    def test_find_chart_returns_none(self, mock_find):
        """Returns None when chart is not found."""
        mock_find.return_value = None

        result = find_chart_by_identifier(999)

        assert result is None


class TestBuildUpdatePayload:
    """Tests for _build_update_payload helper."""

    def test_name_only_update(self):
        """Name-only update returns a dict with just slice_name."""
        request = UpdateChartRequest(
            identifier=1,
            chart_name="New Name",
        )
        chart = Mock()

        result = _build_update_payload(request, chart)

        assert isinstance(result, dict)
        assert result == {"slice_name": "New Name"}

    def test_error_when_no_config_and_no_name(self):
        """Returns error when neither config, chart_name, nor dataset_id is provided."""
        request = UpdateChartRequest(identifier=1)
        chart = Mock()

        result = _build_update_payload(request, chart)

        assert isinstance(result, GenerateChartResponse)
        assert result.success is False
        assert result.error is not None
        assert result.error.error_type == "ValidationError"
        assert "config" in result.error.message.lower()
        assert "chart_name" in result.error.message.lower()
        assert "dataset_id" in result.error.message.lower()

    def test_config_update_uses_request_chart_name(self):
        """When config and chart_name are both provided, uses chart_name."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )
        request = UpdateChartRequest(
            identifier=1,
            config=config,
            chart_name="My Custom Name",
        )
        chart = Mock()
        chart.datasource_id = None  # Avoid dataset lookup

        result = _build_update_payload(request, chart, parsed_config=config)

        assert isinstance(result, dict)
        assert result["slice_name"] == "My Custom Name"
        assert "viz_type" in result
        assert "params" in result
        # query_context must be cleared so get_chart_data uses updated params
        assert result["query_context"] is None

    def test_config_update_keeps_existing_name(self):
        """When config is provided but no chart_name, keeps existing slice_name."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )
        request = UpdateChartRequest(identifier=1, config=config)
        chart = Mock()
        chart.datasource_id = None
        chart.slice_name = "Existing Name"

        result = _build_update_payload(request, chart, parsed_config=config)

        assert isinstance(result, dict)
        assert result["slice_name"] == "Existing Name"
        # query_context must be cleared so get_chart_data uses updated params
        assert result["query_context"] is None

    def test_same_viz_mixed_timeseries_preserves_native_controls_in_both_paths(
        self,
    ) -> None:
        """Simplified updates retain valid controls owned by the same plugin."""
        config = MixedTimeseriesChartConfig(
            x=ColumnRef(name="ds"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            y_secondary=[ColumnRef(name="profit", aggregate="SUM")],
        )
        request = UpdateChartRequest(identifier=11, config=config)
        chart = Mock(
            id=11,
            datasource_id=7,
            datasource_type="table",
            slice_name="Comparison",
            params=json.dumps(
                {
                    "viz_type": "mixed_timeseries",
                    "metrics": ["old_primary"],
                    "metrics_b": ["old_secondary"],
                    "time_compare": ["1 year ago"],
                    "comparison_type_b": "percentage",
                    "y_axis_format": ",.2f",
                }
            ),
        )

        payload = _build_update_payload(request, chart, parsed_config=config)
        preview = _build_preview_form_data(request, chart, parsed_config=config)

        assert isinstance(payload, dict)
        assert isinstance(preview, dict)
        for form_data in (json.loads(payload["params"]), preview):
            assert form_data["time_compare"] == ["1 year ago"]
            assert form_data["comparison_type_b"] == "percentage"
            assert form_data["y_axis_format"] == ",.2f"
            assert form_data["metrics"][0]["column"] == {"column_name": "revenue"}
            assert form_data["metrics_b"][0]["column"] == {"column_name": "profit"}

    def test_add_columns_rejected_for_non_table_chart(self):
        """add_columns on a non-table chart points the caller at config."""
        request = UpdateChartRequest(
            identifier=1, add_columns=[ColumnRef(name="region")]
        )
        chart = Mock()
        chart.slice_name = "Existing"
        chart.params = json.dumps({"viz_type": "pie", "metric": "count"})

        result = _build_update_payload(request, chart)

        assert isinstance(result, GenerateChartResponse)
        assert result.success is False
        assert result.error is not None
        assert result.error.message == (
            "'add_columns' is only supported for table charts."
        )
        assert "omitted settings keep their saved values" in result.error.details

    def test_add_columns_preserves_existing_columns_and_metrics(self):
        """An additive update does not require reconstructing the table."""
        request = UpdateChartRequest(
            identifier=1,
            add_columns=[
                ColumnRef(
                    name="go_live_date", aggregate="MIN", label="Earliest Go Live Date"
                )
            ],
        )
        chart = Mock()
        chart.slice_name = "Existing"
        chart.params = json.dumps(
            {
                "viz_type": "ag-grid-table",
                "query_mode": "aggregate",
                "groupby": ["employer"],
                "metrics": ["count"],
            }
        )

        result = _build_update_payload(request, chart)

        assert isinstance(result, dict)
        params = json.loads(result["params"])
        assert params["groupby"] == ["employer"]
        assert params["metrics"][0] == "count"
        assert params["metrics"][1]["label"] == "Earliest Go Live Date"
        assert params["metrics"][1]["aggregate"] == "MIN"

    def test_add_columns_rebind_requires_complete_config(self):
        """An additive patch cannot safely replace old dataset-bound roles."""
        request = UpdateChartRequest(
            identifier=1,
            dataset_id=22,
            add_columns=[ColumnRef(name="region")],
        )
        chart = Mock(
            datasource_id=10,
            slice_name="Existing",
            params=json.dumps(
                {
                    "viz_type": "table",
                    "query_mode": "aggregate",
                    "groupby": ["employer"],
                    "metrics": [],
                }
            ),
        )

        result = _build_update_payload(request, chart)

        preview = _build_preview_form_data(request, chart)

        for response in (result, preview):
            assert isinstance(response, GenerateChartResponse)
            assert response.success is False
            assert response.error is not None
            assert response.error.error_type == "ValidationError"
            assert "complete table configuration" in response.error.details

    def test_add_columns_recognizes_implicit_raw_query_mode(self) -> None:
        """A table with all_columns and no query_mode still has raw semantics."""
        request = UpdateChartRequest(
            identifier=1,
            add_columns=[ColumnRef(name="amount", aggregate="SUM")],
        )
        chart = Mock(
            slice_name="Raw table",
            params=json.dumps(
                {
                    "viz_type": "table",
                    "all_columns": ["employer", "state"],
                }
            ),
        )

        result = _build_update_payload(request, chart)

        assert isinstance(result, GenerateChartResponse)
        assert result.success is False
        assert result.error is not None
        assert (
            result.error.message == "Cannot add metrics to a table in raw query mode."
        )

    @pytest.mark.parametrize(
        "metric",
        [
            ColumnRef(name="go_live_date", aggregate="MIN"),
            ColumnRef(name="saved_count", saved_metric=True),
            ColumnRef(sql_expression="COUNT(*)", label="Count"),
        ],
    )
    def test_add_metric_to_raw_table_returns_actionable_error(
        self, metric: ColumnRef
    ) -> None:
        """Raw tables must not silently discard aggregate semantics."""
        request = UpdateChartRequest(identifier=1, add_columns=[metric])
        chart = Mock(
            slice_name="Raw table",
            params=json.dumps(
                {
                    "viz_type": "table",
                    "query_mode": "raw",
                    "all_columns": ["employer"],
                }
            ),
        )

        result = _build_update_payload(request, chart)

        assert isinstance(result, GenerateChartResponse)
        assert result.success is False
        assert result.error is not None
        assert (
            result.error.message == "Cannot add metrics to a table in raw query mode."
        )
        assert "query_mode='aggregate'" in result.error.details

    def test_add_dimension_only_column_to_aggregate_table(self):
        """A dimension-only append compiles to a raw patch on its own, so it
        must be routed by is_metric rather than the patch's inferred mode."""
        request = UpdateChartRequest(
            identifier=1, add_columns=[ColumnRef(name="region")]
        )
        chart = Mock(
            slice_name="Existing",
            params=json.dumps(
                {
                    "viz_type": "table",
                    "query_mode": "aggregate",
                    "groupby": ["employer"],
                    "metrics": ["count"],
                }
            ),
        )

        result = _build_update_payload(request, chart)

        assert isinstance(result, dict)
        params = json.loads(result["params"])
        assert params["groupby"] == ["employer", "region"]
        assert params["metrics"] == ["count"]
        # The chart must not be flipped to raw by the append.
        assert params["query_mode"] == "aggregate"

    def test_add_mixed_dimension_and_metric_to_aggregate_table(self):
        """Dimensions land in groupby and metrics in metrics, in one call."""
        request = UpdateChartRequest(
            identifier=1,
            add_columns=[
                ColumnRef(name="region"),
                ColumnRef(name="go_live_date", aggregate="MIN", label="Earliest"),
            ],
        )
        chart = Mock(
            slice_name="Existing",
            params=json.dumps(
                {
                    "viz_type": "table",
                    "query_mode": "aggregate",
                    "groupby": ["employer"],
                    "metrics": ["count"],
                }
            ),
        )

        result = _build_update_payload(request, chart)

        assert isinstance(result, dict)
        params = json.loads(result["params"])
        assert params["groupby"] == ["employer", "region"]
        assert params["metrics"][0] == "count"
        assert params["metrics"][1]["label"] == "Earliest"

    def test_add_columns_skips_entries_already_on_the_chart(self):
        """Re-adding a saved column must not duplicate it in the table."""
        request = UpdateChartRequest(
            identifier=1,
            add_columns=[ColumnRef(name="employer"), ColumnRef(name="region")],
        )
        chart = Mock(
            slice_name="Existing",
            params=json.dumps(
                {
                    "viz_type": "table",
                    "query_mode": "aggregate",
                    "groupby": ["employer"],
                    "metrics": ["count"],
                }
            ),
        )

        result = _build_update_payload(request, chart)

        assert isinstance(result, dict)
        params = json.loads(result["params"])
        # "employer" is already present, so only "region" is appended.
        assert params["groupby"] == ["employer", "region"]
        assert params["metrics"] == ["count"]

    def test_add_columns_dedupes_adhoc_metric_dicts(self):
        """Adhoc metrics are dicts -- unhashable, so identity is structural."""
        request = UpdateChartRequest(
            identifier=1,
            add_columns=[
                ColumnRef(
                    name="go_live_date", aggregate="MIN", label="Earliest Go Live Date"
                )
            ],
        )
        chart = Mock(slice_name="Existing")
        chart.params = json.dumps(
            {
                "viz_type": "table",
                "query_mode": "aggregate",
                "groupby": [],
                "metrics": [],
            }
        )

        first = _build_update_payload(request, chart)
        assert isinstance(first, dict)
        # Feed the result back in to emulate the same additive call twice.
        chart.params = first["params"]
        second = _build_update_payload(request, chart)

        assert isinstance(second, dict)
        metrics = json.loads(second["params"])["metrics"]
        assert len(metrics) == 1
        assert metrics[0]["label"] == "Earliest Go Live Date"

    def test_add_columns_dedupes_raw_mode_all_columns(self):
        """Raw tables append into all_columns and must not duplicate either."""
        request = UpdateChartRequest(
            identifier=1,
            add_columns=[ColumnRef(name="employer"), ColumnRef(name="region")],
        )
        chart = Mock(
            slice_name="Raw table",
            params=json.dumps(
                {
                    "viz_type": "table",
                    "query_mode": "raw",
                    "all_columns": ["employer"],
                }
            ),
        )

        result = _build_update_payload(request, chart)

        assert isinstance(result, dict)
        assert json.loads(result["params"])["all_columns"] == ["employer", "region"]


class TestUpdateChartRequestColumnPatchValidation:
    """The config/add_columns validator on UpdateChartRequest."""

    def test_config_and_add_columns_together_rejected(self):
        """Full replacement and additive append are mutually exclusive."""
        with pytest.raises(ValidationError, match="not both"):
            UpdateChartRequest(
                identifier=1,
                config=TableChartConfig(columns=[ColumnRef(name="region")]),
                add_columns=[ColumnRef(name="employer")],
            )

    def test_empty_add_columns_rejected(self):
        """An empty append is a no-op the caller almost certainly didn't mean."""
        with pytest.raises(ValidationError, match="at least one column"):
            UpdateChartRequest(identifier=1, add_columns=[])

    def test_add_columns_alone_accepted(self):
        """The valid additive shape still passes validation."""
        request = UpdateChartRequest(
            identifier=1, add_columns=[ColumnRef(name="region")]
        )

        assert request.config is None
        assert request.add_columns is not None
        assert request.add_columns[0].name == "region"


class TestUpdateChartNameOnly:
    """Integration-style tests for name-only update via MCP tool."""

    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch(
        "superset.commands.chart.update.UpdateChartCommand",
        new_callable=Mock,
    )
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.asyncio
    @pytest.mark.parametrize("sanitized", [False, True])
    async def test_name_only_update_success(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_update_cmd_cls,
        mock_check_access,
        mcp_server,
        sanitized: bool,
    ):
        """Successful name-only update (identifier + chart_name, no config)."""
        mock_chart = Mock()
        mock_chart.id = 1
        mock_chart.datasource_id = 10
        mock_chart.slice_name = "Old Name"
        mock_chart.viz_type = "table"
        mock_chart.uuid = "abc-123"
        mock_find_by_id.return_value = mock_chart

        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True,
            dataset_id=10,
            dataset_name="my_dataset",
            warnings=[],
        )

        updated_chart = Mock()
        updated_chart.id = 1
        updated_chart.slice_name = "Renamed Chart"
        updated_chart.viz_type = "table"
        updated_chart.uuid = "abc-123"
        mock_update_cmd_cls.return_value.run.return_value = updated_chart

        request = {
            "identifier": 1,
            "chart_name": "Renamed Chart <img src=x>" if sanitized else "Renamed Chart",
            "generate_preview": False,
        }

        async with Client(mcp) as client:
            result = await client.call_tool("update_chart", {"request": request})

            if sanitized:
                assert any(
                    "sanitization" in warning
                    for warning in result.structured_content["warnings"]
                )
            assert result.structured_content["success"] is True
            assert result.structured_content["chart"]["slice_name"] == "Renamed Chart"
            assert result.structured_content["chart"]["is_unsaved_state"] is False
            # Rename-only: form_data should be empty (visualization unchanged)
            assert result.structured_content["form_data"] == {}

            # Verify UpdateChartCommand was called with name-only payload
            mock_update_cmd_cls.assert_called_once_with(
                1, {"slice_name": "Renamed Chart"}
            )

    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_no_config_no_name_returns_error(
        self,
        mock_db_session,
        mock_find_by_id,
        mcp_server,
    ):
        """Error when neither config nor chart_name is provided."""
        mock_chart = Mock()
        mock_chart.id = 1
        mock_chart.datasource_id = 10
        mock_find_by_id.return_value = mock_chart

        with patch(
            "superset.mcp_service.auth.check_chart_data_access",
            new_callable=Mock,
        ) as mock_check_access:
            mock_check_access.return_value = DatasetValidationResult(
                is_valid=True,
                dataset_id=10,
                dataset_name="my_dataset",
                warnings=[],
            )

            request = {
                "identifier": 1,
            }

            async with Client(mcp) as client:
                result = await client.call_tool("update_chart", {"request": request})

                assert result.structured_content["success"] is False
                error = result.structured_content["error"]
                assert error["error_type"] == "ValidationError"
                assert "config" in error["message"].lower()
                assert "chart_name" in error["message"].lower()


class TestUpdateChartPreviewFirst:
    """Integration-style tests for the preview-first default flow."""

    @patch.object(
        update_chart_module, "_validate_update_against_dataset", return_value=None
    )
    @patch.object(update_chart_module, "_create_preview_url", new_callable=Mock)
    @patch(
        "superset.commands.chart.update.UpdateChartCommand",
        new_callable=Mock,
    )
    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_default_generates_preview_without_saving(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_check_access,
        mock_update_cmd_cls,
        mock_create_preview,
        unused_validate_mock,
        mcp_server,
    ):
        """Default update flow returns a preview URL and does NOT save."""
        mock_chart = Mock()
        mock_chart.id = 1
        mock_chart.datasource_id = 10
        mock_chart.slice_name = "Existing Chart"
        mock_chart.viz_type = "table"
        mock_chart.uuid = "abc-123"
        mock_chart.params = '{"viz_type": "table", "datasource": "10__table"}'
        mock_find_by_id.return_value = mock_chart

        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True,
            dataset_id=10,
            dataset_name="my_dataset",
            warnings=[],
        )

        preview_url = (
            "http://localhost:8088/explore/?form_data_key=preview_key&slice_id=1"
        )
        mock_create_preview.return_value = (preview_url, "preview_key", [])

        request = {
            "identifier": 1,
            "config": {
                "chart_type": "table",
                "columns": [{"name": "col1"}],
            },
        }

        async with Client(mcp) as client:
            result = await client.call_tool("update_chart", {"request": request})

            assert result.structured_content["success"] is True
            assert result.structured_content["chart"]["is_unsaved_state"] is True
            assert result.structured_content["chart"]["id"] == 1
            assert result.structured_content["chart"]["form_data_key"] == "preview_key"
            assert result.structured_content["explore_url"] == preview_url
            assert result.structured_content["form_data_key"] == "preview_key"

            # Ensure the chart was NOT persisted
            mock_update_cmd_cls.assert_not_called()
            mock_create_preview.assert_called_once()

    @patch.object(update_chart_module, "_create_preview_url", new_callable=Mock)
    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_preview_missing_config_and_name_returns_error(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_check_access,
        mock_create_preview,
        mcp_server,
    ):
        """Preview flow also errors when neither config nor chart_name given."""
        mock_chart = Mock()
        mock_chart.id = 1
        mock_chart.datasource_id = 10
        mock_chart.params = "{}"
        mock_find_by_id.return_value = mock_chart

        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True,
            dataset_id=10,
            dataset_name="my_dataset",
            warnings=[],
        )

        async with Client(mcp) as client:
            result = await client.call_tool(
                "update_chart", {"request": {"identifier": 1}}
            )

            assert result.structured_content["success"] is False
            error = result.structured_content["error"]
            assert error["error_type"] == "ValidationError"
            mock_create_preview.assert_not_called()


class TestBuildPreviewFormData:
    """Unit tests for _build_preview_form_data helper."""

    def test_merges_existing_params_with_new_config(self):
        """New config values override existing form_data keys."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="region")],
        )
        request = UpdateChartRequest(identifier=1, config=config)
        chart = Mock()
        chart.id = 42
        chart.datasource_id = 7
        chart.slice_name = "Existing"
        chart.params = '{"viz_type": "line", "custom_flag": true}'

        result = _build_preview_form_data(request, chart, parsed_config=config)

        assert isinstance(result, dict)
        # A type change starts from mapped target state; arbitrary source-plugin
        # keys must not leak into the new chart's query or UI controls.
        assert "custom_flag" not in result
        # New config overrides existing keys
        assert result["viz_type"] == "table"
        # slice_id and datasource are always stamped onto the preview
        assert result["slice_id"] == 42
        assert result["datasource"] == "7__table"
        assert result["slice_name"] == "Existing"

    def test_partial_column_config_merges_saved_ui_settings(self) -> None:
        config = TableChartConfig.model_validate(
            {
                "chart_type": "table",
                "columns": [{"name": "revenue", "aggregate": "SUM"}],
                "column_config": {
                    "Revenue": {"columnWidth": 120, "d3NumberFormat": "$,.2f"}
                },
            }
        )
        request = UpdateChartRequest(identifier=1, config=config)
        chart = Mock(
            id=42,
            datasource_id=7,
            slice_name="Existing",
            params=json.dumps(
                {
                    "viz_type": "table",
                    "column_config": {
                        "Revenue": {"columnWidth": 80, "visible": False},
                        "Region": {"customColumnName": "Sales region"},
                    },
                }
            ),
        )

        result = _build_preview_form_data(request, chart, parsed_config=config)

        assert isinstance(result, dict)
        assert result["column_config"] == {
            "Revenue": {
                "columnWidth": 120,
                "d3NumberFormat": "$,.2f",
                "visible": False,
            },
            "Region": {"customColumnName": "Sales region"},
        }

    def test_switching_from_table_removes_column_config(self) -> None:
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="region"),
            y=[ColumnRef(name="revenue", aggregate="SUM")],
            kind="bar",
        )
        request = UpdateChartRequest(identifier=1, config=config)
        chart = Mock(
            id=42,
            datasource_id=7,
            slice_name="Existing",
            params=json.dumps(
                {
                    "viz_type": "table",
                    "column_config": {"Revenue": {"columnWidth": 80}},
                }
            ),
        )

        result = _build_preview_form_data(request, chart, parsed_config=config)

        assert isinstance(result, dict)
        assert "column_config" not in result

    def test_name_only_preview_keeps_existing_form_data(self):
        """Name-only preview preserves existing form_data and renames."""
        request = UpdateChartRequest(identifier=1, chart_name="Brand New Name")
        chart = Mock()
        chart.id = 5
        chart.datasource_id = 3
        chart.slice_name = "Old"
        chart.params = '{"viz_type": "big_number", "metric": "count"}'

        result = _build_preview_form_data(request, chart)

        assert isinstance(result, dict)
        assert result["viz_type"] == "big_number"
        assert result["metric"] == "count"
        assert result["slice_name"] == "Brand New Name"
        assert result["slice_id"] == 5

    def test_missing_config_and_name_returns_validation_error(self):
        """Matches the _build_update_payload validation behavior."""
        request = UpdateChartRequest(identifier=1)
        chart = Mock()
        chart.id = 1
        chart.datasource_id = 10
        chart.params = "{}"

        result = _build_preview_form_data(request, chart)

        assert isinstance(result, GenerateChartResponse)
        assert result.success is False
        assert result.error is not None
        assert result.error.error_type == "ValidationError"

    def test_handles_invalid_existing_params(self):
        """Gracefully recovers when chart.params is not valid JSON."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )
        request = UpdateChartRequest(identifier=1, config=config)
        chart = Mock()
        chart.id = 9
        chart.datasource_id = 4
        chart.slice_name = "Broken"
        chart.params = "not-json"

        result = _build_preview_form_data(request, chart, parsed_config=config)

        assert isinstance(result, dict)
        assert result["slice_id"] == 9
        assert result["slice_name"] == "Broken"

    def test_explicit_empty_filters_clear_saved_filters(self):
        """filters=[] must honor the remedy advertised by validation errors."""
        config = TableChartConfig(
            columns=[ColumnRef(name="region")],
            filters=[],
        )
        request = UpdateChartRequest(identifier=1, config=config)
        chart = Mock(
            id=9,
            datasource_id=4,
            slice_name="Filtered",
            params=json.dumps(
                {
                    "viz_type": "table",
                    "adhoc_filters": [
                        {
                            "expressionType": "SIMPLE",
                            "subject": "dropped_column",
                            "operator": "TEMPORAL_RANGE",
                            "comparator": "No filter",
                        }
                    ],
                }
            ),
        )

        result = _build_preview_form_data(request, chart, parsed_config=config)

        assert isinstance(result, dict)
        assert "adhoc_filters" not in result


class TestUpdateChartSaveWithConfig:
    """Save-path integration tests for update_chart with a full config payload."""

    @patch.object(
        update_chart_module, "_validate_update_against_dataset", return_value=None
    )
    @patch(
        "superset.commands.chart.update.UpdateChartCommand",
        new_callable=Mock,
    )
    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.asyncio
    @pytest.mark.parametrize("oversized_response", [False, True])
    async def test_save_chart_with_config_success(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_check_access,
        mock_update_cmd_cls,
        unused_validate_mock,
        mcp_server,
        oversized_response: bool,
    ):
        """generate_preview=False with config persists and returns saved chart."""
        mock_chart = Mock()
        mock_chart.id = 77
        mock_chart.datasource_id = 10
        mock_chart.slice_name = "Pre-save"
        mock_chart.viz_type = "table"
        mock_chart.uuid = "uuid-77"
        mock_chart.params = '{"viz_type": "table"}'
        mock_find_by_id.return_value = mock_chart

        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True,
            dataset_id=10,
            dataset_name="my_dataset",
            warnings=[],
        )

        updated_chart = Mock()
        updated_chart.id = 77
        updated_chart.slice_name = "After-save"
        updated_chart.viz_type = "table"
        updated_chart.uuid = "uuid-77"
        mock_update_cmd_cls.return_value.run.return_value = updated_chart

        request: dict[str, Any] = {
            "identifier": 77,
            "generate_preview": False,
            "config": {
                "chart_type": "table",
                "columns": [{"name": "col1"}],
            },
        }

        if oversized_response:
            request["config"]["column_config"] = {"x" * 4097: {}}

        async with Client(mcp) as client:
            result = await client.call_tool("update_chart", {"request": request})

        assert result.structured_content["success"] is True
        chart = result.structured_content["chart"]
        assert chart["is_unsaved_state"] is False
        assert chart["id"] == 77
        mock_update_cmd_cls.assert_called_once()
        if oversized_response:
            assert result.structured_content["warnings"]
            assert result.structured_content["form_data"] == {}
            payload = mock_update_cmd_cls.call_args[0][1]
            assert "x" * 4097 in json.loads(payload["params"])["column_config"]
            return
        assert chart["slice_name"] == "After-save"
        assert "slice_id=77" in result.structured_content["explore_url"]
        mock_update_cmd_cls.assert_called_once()

        # Verify query_context is cleared so get_chart_data uses updated params
        payload = mock_update_cmd_cls.call_args[0][1]
        assert payload["query_context"] is None

        # Verify form_data is returned in the response
        form_data = result.structured_content["form_data"]
        assert isinstance(form_data, dict)
        assert "viz_type" in form_data

    @patch(
        "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
        return_value=None,
    )
    @patch.object(
        update_chart_module, "_validate_update_against_dataset", return_value=None
    )
    @patch.object(update_chart_module, "_create_preview_url", new_callable=Mock)
    @patch(
        "superset.commands.chart.update.UpdateChartCommand",
        new_callable=Mock,
    )
    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.asyncio
    @pytest.mark.parametrize("generate_preview", [False, True])
    async def test_sql_trendline_is_kept_by_an_update_that_omits_it(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_check_access,
        mock_update_cmd_cls,
        mock_create_preview,
        unused_validate_mock,
        unused_find_dataset_mock,
        mcp_server,
        generate_preview: bool,
    ):
        """An update that only changes the metric keeps a SQL trendline column."""
        sql_time_column = {
            "expressionType": "SQL",
            "sqlExpression": "DATE(ds)",
            "label": "day",
        }
        mock_chart = Mock()
        mock_chart.id = 77
        mock_chart.datasource_id = 10
        mock_chart.datasource_type = "table"
        mock_chart.slice_name = "Daily signups"
        mock_chart.viz_type = "big_number"
        mock_chart.uuid = "uuid-77"
        mock_chart.params = json.dumps(
            {
                "viz_type": "big_number",
                "metric": "count",
                "x_axis": sql_time_column,
                "compare_lag": 7,
            }
        )
        mock_find_by_id.return_value = mock_chart
        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True,
            dataset_id=10,
            dataset_name="my_dataset",
            warnings=[],
        )
        mock_update_cmd_cls.return_value.run.return_value = Mock(
            id=77, slice_name="Daily signups", viz_type="big_number", uuid="uuid-77"
        )
        mock_create_preview.return_value = (
            "http://localhost:8088/explore/?form_data_key=preview_key&slice_id=77",
            "preview_key",
            [],
        )

        async with Client(mcp) as client:
            result = await client.call_tool(
                "update_chart",
                {
                    "request": {
                        "identifier": 77,
                        "generate_preview": generate_preview,
                        "config": {
                            "chart_type": "big_number",
                            "metric": {"name": "revenue", "aggregate": "SUM"},
                        },
                    }
                },
            )

        data = result.structured_content
        assert data["success"] is True, data
        form_data = data["form_data"]
        assert form_data["viz_type"] == "big_number"
        assert form_data["x_axis"] == sql_time_column
        assert form_data["metric"]["label"] == "SUM(revenue)"
        assert form_data["compare_lag"] == 7
        if generate_preview:
            mock_update_cmd_cls.assert_not_called()
            return
        payload = mock_update_cmd_cls.call_args[0][1]
        assert payload["viz_type"] == "big_number"
        assert json.loads(payload["params"])["x_axis"] == sql_time_column


class TestUpdateChartErrorPaths:
    """Integration tests for error-handling branches in update_chart."""

    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_chart_not_found_returns_notfound_error(
        self,
        mock_db_session,
        mock_find_by_id,
        mcp_server,
    ):
        """Missing chart returns a structured NotFound error without raising."""
        mock_find_by_id.return_value = None

        async with Client(mcp) as client:
            result = await client.call_tool(
                "update_chart", {"request": {"identifier": 9999}}
            )

        assert result.structured_content["success"] is False
        error = result.structured_content["error"]
        assert error["error_type"] == "NotFound"
        assert "9999" in error["message"]

    @patch(
        "superset.commands.chart.update.UpdateChartCommand",
        new_callable=Mock,
    )
    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
    @pytest.mark.asyncio
    async def test_update_command_exception_is_caught(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_check_access,
        mock_update_cmd_cls,
        mcp_server,
        guest,
    ):
        """CommandException text reaches signed-in users; guests get a generic one."""
        from superset.commands.exceptions import CommandException
        from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

        mock_chart = Mock()
        mock_chart.id = 5
        mock_chart.datasource_id = 10
        mock_chart.slice_name = "Name"
        mock_chart.viz_type = "table"
        mock_chart.uuid = "uuid-5"
        mock_chart.params = "{}"
        mock_find_by_id.return_value = mock_chart

        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True,
            dataset_id=10,
            dataset_name="my_dataset",
            warnings=[],
        )

        mock_update_cmd_cls.return_value.run.side_effect = CommandException("boom")

        request = {
            "identifier": 5,
            "generate_preview": False,
            "chart_name": "Retry",
        }
        notifications: list[str] = []

        async def log_handler(message: Any) -> None:
            notifications.append(str(message.data))

        with patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ):
            async with Client(mcp, log_handler=log_handler) as client:
                result = await client.call_tool("update_chart", {"request": request})

        assert result.structured_content["success"] is False
        error = result.structured_content["error"]
        assert "Chart update failed" in error["message"]
        if guest:
            assert error["details"] == str(GENERIC_ERROR_MESSAGE)
            for text in [str(result.structured_content), *notifications]:
                assert "boom" not in text
        else:
            assert error["error_type"] == "GENERIC_COMMAND_ERROR"
            assert "boom" in error["details"]

    @patch.object(
        update_chart_module, "_validate_update_against_dataset", return_value=None
    )
    @patch.object(update_chart_module, "_create_preview_url", new_callable=Mock)
    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_preview_extracts_form_data_key_from_url_fallback(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_check_access,
        mock_create_preview,
        unused_validate_mock,
        mcp_server,
    ):
        """If _create_preview_url returns (url, None), form_data_key comes from url."""
        mock_chart = Mock()
        mock_chart.id = 8
        mock_chart.datasource_id = 10
        mock_chart.slice_name = "Chart"
        mock_chart.viz_type = "table"
        mock_chart.uuid = "uuid-8"
        mock_chart.params = '{"viz_type": "table"}'
        mock_find_by_id.return_value = mock_chart

        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True,
            dataset_id=10,
            dataset_name="my_dataset",
            warnings=[],
        )

        preview_url = (
            "http://localhost:8088/explore/?form_data_key=url_embedded_key&slice_id=8"
        )
        mock_create_preview.return_value = (preview_url, None, [])

        request = {
            "identifier": 8,
            "config": {
                "chart_type": "table",
                "columns": [{"name": "col1"}],
            },
        }

        async with Client(mcp) as client:
            result = await client.call_tool("update_chart", {"request": request})

        assert result.structured_content["success"] is True
        assert result.structured_content["form_data_key"] == "url_embedded_key"


class TestUpdateChartValidationGate:
    """Tier-1+2 validation prevents bad config from reaching DB or cache."""

    @staticmethod
    def _mock_chart_with_dataset(chart_id: int = 1) -> Mock:
        chart = Mock()
        chart.id = chart_id
        chart.datasource_id = 10
        chart.slice_name = "Existing"
        chart.viz_type = "table"
        chart.uuid = "abc-123"
        chart.params = '{"viz_type": "table", "datasource": "10__table"}'
        # validate_and_compile is mocked, so dataset shape doesn't matter.
        chart.datasource = Mock()
        return chart

    @patch.object(update_chart_module, "validate_and_compile")
    @patch.object(update_chart_module, "_create_preview_url", new_callable=Mock)
    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @patch(
        "superset.mcp_service.chart.validation.dataset_validator"
        ".DatasetValidator.validate_against_dataset",
        new=Mock(return_value=(True, None)),
    )
    @pytest.mark.asyncio
    async def test_preview_path_validation_failure_skips_cache(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_check_access,
        mock_create_preview,
        mock_validate,
        mcp_server,
    ):
        """Preview path: bad column → structured error, _create_preview_url
        must NOT be called."""
        from superset.mcp_service.chart.compile import CompileResult
        from superset.mcp_service.common.error_schemas import ChartGenerationError

        mock_find_by_id.return_value = self._mock_chart_with_dataset()
        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True, dataset_id=10, dataset_name="ds", warnings=[]
        )
        mock_validate.return_value = CompileResult(
            success=False,
            error="Column 'num_boys' does not exist",
            error_code="CHART_VALIDATION_FAILED",
            tier="validation",
            error_obj=ChartGenerationError(
                error_type="invalid_column",
                message="Column 'num_boys' does not exist",
                details="Available: ds, gender, sum_boys",
                suggestions=["sum_boys"],
                error_code="CHART_VALIDATION_FAILED",
            ),
        )

        request = {
            "identifier": 1,
            "config": {
                "chart_type": "xy",
                "x": {"name": "ds"},
                "y": [{"name": "num_boys", "aggregate": "SUM"}],
                "kind": "line",
            },
        }

        async with Client(mcp) as client:
            result = await client.call_tool("update_chart", {"request": request})

            assert result.structured_content["success"] is False
            error = result.structured_content["error"]
            assert error["error_code"] == "CHART_VALIDATION_FAILED"
            assert "sum_boys" in error["suggestions"]
            mock_create_preview.assert_not_called()

    @patch.object(update_chart_module, "validate_and_compile")
    @patch(
        "superset.commands.chart.update.UpdateChartCommand",
        new_callable=Mock,
    )
    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @patch(
        "superset.mcp_service.chart.validation.dataset_validator"
        ".DatasetValidator.validate_against_dataset",
        new=Mock(return_value=(True, None)),
    )
    @pytest.mark.asyncio
    async def test_persist_path_validation_failure_skips_db_write(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_check_access,
        mock_update_cmd_cls,
        mock_validate,
        mcp_server,
    ):
        """Persist path: validation failure → UpdateChartCommand NOT called."""
        from superset.mcp_service.chart.compile import CompileResult
        from superset.mcp_service.common.error_schemas import ChartGenerationError

        mock_find_by_id.return_value = self._mock_chart_with_dataset(chart_id=42)
        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True, dataset_id=10, dataset_name="ds", warnings=[]
        )
        mock_validate.return_value = CompileResult(
            success=False,
            error="Column 'bad_col' does not exist",
            error_code="CHART_VALIDATION_FAILED",
            tier="validation",
            error_obj=ChartGenerationError(
                error_type="invalid_column",
                message="Column 'bad_col' does not exist",
                details="Available: a, b, c",
                suggestions=["a"],
                error_code="CHART_VALIDATION_FAILED",
            ),
        )

        request = {
            "identifier": 42,
            "generate_preview": False,
            "config": {
                "chart_type": "table",
                "columns": [{"name": "bad_col"}],
            },
        }

        async with Client(mcp) as client:
            result = await client.call_tool("update_chart", {"request": request})

            assert result.structured_content["success"] is False
            error = result.structured_content["error"]
            assert error["error_code"] == "CHART_VALIDATION_FAILED"
            mock_update_cmd_cls.assert_not_called()

    @pytest.mark.asyncio
    async def test_persist_path_status_failure_skips_db_write(self, mcp_server):
        """A status-only compile failure must block generate_preview=False."""
        chart = self._mock_chart_with_dataset(chart_id=42)
        chart.datasource.id = 10
        access = DatasetValidationResult(
            is_valid=True, dataset_id=10, dataset_name="ds", warnings=[]
        )

        with (
            patch("superset.db.session"),
            patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart),
            patch(
                "superset.mcp_service.auth.check_chart_data_access",
                return_value=access,
            ),
            patch(
                "superset.mcp_service.chart.compile.build_dataset_context_from_orm",
                return_value=None,
            ),
            patch(
                "superset.mcp_service.chart.compile."
                "DatasetValidator.validate_against_dataset",
                return_value=(True, None),
            ),
            patch(
                "superset.common.query_context_factory.QueryContextFactory"
            ) as factory,
            patch(
                "superset.commands.chart.data.get_data_command.ChartDataCommand"
            ) as chart_data_command,
            patch("superset.commands.chart.update.UpdateChartCommand") as update,
        ):
            factory.return_value.create.return_value = Mock()
            chart_data_command.return_value.run.return_value = {
                "queries": [{"status": "failed", "message": "boom", "data": []}]
            }
            request = {
                "identifier": 42,
                "generate_preview": False,
                "config": {
                    "chart_type": "table",
                    "columns": [{"name": "region"}],
                },
            }

            async with Client(mcp) as client:
                result = await client.call_tool("update_chart", {"request": request})

        assert result.structured_content["success"] is False
        error = result.structured_content["error"]
        assert error["error_code"] == "CHART_COMPILE_FAILED"
        assert error["error_type"] == "compile_error"
        assert "boom" not in str(result.structured_content)
        assert "boom" not in str(result.content)
        update.assert_not_called()

    @pytest.mark.asyncio
    async def test_persist_path_limit_rejection_skips_db_write(self, mcp_server):
        """A compile check outside the time range limits blocks the update
        with the limit error."""
        from superset.time_range_limits.policy import TimeRangeLimitError

        message = "Range can't be longer than 7 days. This one is 30 days."
        chart = self._mock_chart_with_dataset(chart_id=42)
        chart.datasource.id = 10
        access = DatasetValidationResult(
            is_valid=True, dataset_id=10, dataset_name="ds", warnings=[]
        )

        with (
            patch("superset.db.session"),
            patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart),
            patch(
                "superset.mcp_service.auth.check_chart_data_access",
                return_value=access,
            ),
            patch(
                "superset.mcp_service.chart.compile.build_dataset_context_from_orm",
                return_value=None,
            ),
            patch(
                "superset.mcp_service.chart.compile."
                "DatasetValidator.validate_against_dataset",
                return_value=(True, None),
            ),
            patch(
                "superset.common.query_context_factory.QueryContextFactory"
            ) as factory,
            patch(
                "superset.commands.chart.data.get_data_command.ChartDataCommand"
            ) as chart_data_command,
            patch("superset.commands.chart.update.UpdateChartCommand") as update,
        ):
            factory.return_value.create.return_value = Mock()
            chart_data_command.return_value.validate.side_effect = TimeRangeLimitError(
                "MAX_SPAN_EXCEEDED", message, {"rule": "max_span"}
            )
            request = {
                "identifier": 42,
                "generate_preview": False,
                "config": {
                    "chart_type": "table",
                    "columns": [{"name": "region"}],
                },
            }

            async with Client(mcp) as client:
                result = await client.call_tool("update_chart", {"request": request})

        assert result.structured_content["success"] is False
        error = result.structured_content["error"]
        assert error["error_type"] == "TIME_RANGE_LIMIT_ERROR"
        assert error["message"] == message
        chart_data_command.return_value.run.assert_not_called()
        update.assert_not_called()


# ---------------------------------------------------------------------------
# Column normalization in update_chart
# ---------------------------------------------------------------------------


class TestUpdateChartColumnNormalization:
    """Column names are normalized to dataset canonical case before validation."""

    @staticmethod
    def _mock_chart(datasource_id: int | None = 10) -> Mock:
        chart = Mock()
        chart.id = 1
        chart.datasource_id = datasource_id
        chart.slice_name = "Existing"
        chart.viz_type = "table"
        chart.uuid = "abc-123"
        chart.params = '{"viz_type": "table", "datasource": "10__table"}'
        chart.datasource = Mock()
        return chart

    @patch.object(update_chart_module, "validate_and_compile")
    @patch.object(update_chart_module, "_create_preview_url", new_callable=Mock)
    @patch("superset.mcp_service.auth.check_chart_data_access", new_callable=Mock)
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @patch(
        "superset.mcp_service.chart.validation.dataset_validator"
        ".DatasetValidator.validate_against_dataset",
        new=Mock(return_value=(True, None)),
    )
    @patch(
        "superset.mcp_service.chart.validation.dataset_validator"
        ".DatasetValidator.normalize_column_names",
    )
    @pytest.mark.asyncio
    async def test_normalization_called_with_guarded_datasource_id(
        self,
        mock_normalize,
        mock_db_session,
        mock_find_by_id,
        mock_check_access,
        mock_create_preview,
        mock_validate,
        mcp_server,
    ):
        """normalize_column_names receives the locally-guarded datasource_id, not
        chart.datasource_id re-accessed from the ORM object (which could raise on
        mock/partial objects)."""
        from superset.mcp_service.chart.compile import CompileResult

        chart = self._mock_chart(datasource_id=10)
        mock_find_by_id.return_value = chart
        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True, dataset_id=10, dataset_name="ds", warnings=[]
        )
        mock_validate.return_value = CompileResult(
            success=True, error=None, error_code=None, tier="validation", error_obj=None
        )
        mock_create_preview.return_value = ("http://example.com/explore", None, [])

        # normalize_column_names returns the config unchanged
        def _passthrough(config, dataset_id):
            return config

        mock_normalize.side_effect = _passthrough

        request = {
            "identifier": 1,
            "config": {
                "chart_type": "xy",
                "x": {"name": "ds"},
                "y": [{"name": "num_boys", "aggregate": "SUM"}],
                "kind": "line",
            },
        }

        async with Client(mcp) as client:
            await client.call_tool("update_chart", {"request": request})

        mock_normalize.assert_called_once()
        _, call_dataset_id = mock_normalize.call_args.args
        assert call_dataset_id == 10  # guarded local var, not re-read from ORM

    @patch.object(update_chart_module, "validate_and_compile")
    @patch.object(update_chart_module, "_create_preview_url", new_callable=Mock)
    @patch("superset.mcp_service.auth.check_chart_data_access", new_callable=Mock)
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @patch(
        "superset.mcp_service.chart.validation.dataset_validator"
        ".DatasetValidator.validate_against_dataset",
        new=Mock(return_value=(True, None)),
    )
    @patch(
        "superset.mcp_service.chart.validation.dataset_validator"
        ".DatasetValidator.normalize_column_names",
    )
    @pytest.mark.asyncio
    async def test_normalization_exception_is_caught_gracefully(
        self,
        mock_normalize,
        mock_db_session,
        mock_find_by_id,
        mock_check_access,
        mock_create_preview,
        mock_validate,
        mcp_server,
    ):
        """A normalization failure must not propagate — chart update continues."""
        from superset.mcp_service.chart.compile import CompileResult

        chart = self._mock_chart(datasource_id=10)
        mock_find_by_id.return_value = chart
        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True, dataset_id=10, dataset_name="ds", warnings=[]
        )
        mock_validate.return_value = CompileResult(
            success=True, error=None, error_code=None, tier="validation", error_obj=None
        )
        mock_create_preview.return_value = ("http://example.com/explore", None, [])
        mock_normalize.side_effect = ValueError("DB connection failed")

        request = {
            "identifier": 1,
            "config": {
                "chart_type": "xy",
                "x": {"name": "ds"},
                "y": [{"name": "num_boys", "aggregate": "SUM"}],
                "kind": "line",
            },
        }

        async with Client(mcp) as client:
            # Should not raise; normalization failure is a warning only
            await client.call_tool("update_chart", {"request": request})

        # Normalization failed but tool still attempted the update path
        mock_normalize.assert_called_once()

    @patch(
        "superset.mcp_service.chart.validation.dataset_validator"
        ".DatasetValidator.normalize_column_names",
    )
    def test_normalization_skipped_when_no_datasource_id(self, mock_normalize):
        """normalize_column_names is never called when chart has no datasource_id."""
        from superset.mcp_service.chart.schemas import XYChartConfig

        chart = self._mock_chart(datasource_id=None)
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="ds"),
            y=[ColumnRef(name="num_boys", aggregate="SUM")],
            kind="line",
        )

        # Simulate the guard from update_chart
        chart_datasource_id = getattr(chart, "datasource_id", None)
        if config is not None and chart_datasource_id is not None:
            from superset.mcp_service.chart.validation.dataset_validator import (
                DatasetValidator,
            )

            DatasetValidator.normalize_column_names(config, chart_datasource_id)

        mock_normalize.assert_not_called()

    @patch.object(update_chart_module, "validate_and_compile")
    @patch.object(update_chart_module, "_create_preview_url", new_callable=Mock)
    @patch("superset.mcp_service.auth.check_chart_data_access", new_callable=Mock)
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @patch(
        "superset.mcp_service.chart.validation.dataset_validator"
        ".DatasetValidator.validate_against_dataset",
        new=Mock(return_value=(True, None)),
    )
    @patch(
        "superset.mcp_service.chart.validation.dataset_validator"
        ".DatasetValidator.normalize_column_names",
    )
    @pytest.mark.asyncio
    async def test_normalization_uses_request_dataset_id_when_rebinding(
        self,
        mock_normalize,
        mock_db_session,
        mock_find_by_id,
        mock_check_access,
        mock_create_preview,
        mock_validate,
        mcp_server,
    ):
        """When dataset_id is in the request, normalization must use it — not the
        chart's current datasource — so column names are resolved against the
        target schema after rebind."""
        from superset.mcp_service.chart.compile import CompileResult

        chart = self._mock_chart(datasource_id=10)
        mock_find_by_id.return_value = chart
        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True, dataset_id=99, dataset_name="new_ds", warnings=[]
        )
        mock_validate.return_value = CompileResult(
            success=True, error=None, error_code=None, tier="validation", error_obj=None
        )
        mock_create_preview.return_value = ("http://example.com/explore", None, [])

        def _passthrough(config, dataset_id):
            return config

        mock_normalize.side_effect = _passthrough

        request = {
            "identifier": 1,
            "dataset_id": 99,
            "config": {
                "chart_type": "xy",
                "x": {"name": "ds"},
                "y": [{"name": "num_boys", "aggregate": "SUM"}],
                "kind": "line",
            },
        }

        async with Client(mcp) as client:
            await client.call_tool("update_chart", {"request": request})

        mock_normalize.assert_called_once()
        _, call_dataset_id = mock_normalize.call_args.args
        # Must use the request's dataset_id (99), not the chart's current one (10)
        assert call_dataset_id == 99


# ---------------------------------------------------------------------------
# Custom SQL metrics (sql_expression) — Ticket #3, update_chart side.
# ---------------------------------------------------------------------------


class TestUpdateChartSqlMetric:
    """update_chart accepts a sql_expression on y[*] metrics."""

    def test_update_chart_request_via_dict_accepts_sql_metric(self) -> None:
        sql_expr = (
            "COUNT(CASE WHEN closed_won THEN 1 END)::numeric / NULLIF(COUNT(*),0)"
        )
        request = UpdateChartRequest.model_validate(
            {
                "identifier": 42,
                "generate_preview": False,
                "config": {
                    "chart_type": "xy",
                    "x": {"name": "ds"},
                    "y": [{"sql_expression": sql_expr, "label": "Win Rate"}],
                    "kind": "line",
                },
            }
        )
        assert request.config.y[0].sql_expression == sql_expr
        assert request.config.y[0].label == "Win Rate"
        assert request.config.y[0].name is None

    def test_response_form_data_preserves_sql_metric_strings(self) -> None:
        from superset.mcp_service.chart.tool.update_chart import (
            _wrapped_form_data_for_response,
        )

        result = _wrapped_form_data_for_response(
            {
                "viz_type": "echarts_timeseries_line",
                "metrics": [
                    {
                        "expressionType": "SQL",
                        "sqlExpression": "COUNT(*)",
                        "label": "Win Rate",
                        "aggregate": None,
                        "column": None,
                        "optionName": "metric_sql_abcd1234",
                        "hasCustomLabel": True,
                        "datasourceWarning": False,
                    }
                ],
            }
        )
        m = result["metrics"][0]
        assert m["sqlExpression"] == "COUNT(*)"
        assert m["label"] == "Win Rate"
        assert m["optionName"] == "metric_sql_abcd1234"


class TestBuildUpdatePayloadDatasetId:
    """Tests for dataset_id support in _build_update_payload."""

    def test_dataset_only_update_requires_config(self) -> None:
        """Changing the dataset without config returns an explicit error."""
        request: UpdateChartRequest = UpdateChartRequest(identifier=1, dataset_id=42)
        chart: Mock = Mock()
        chart.id = 1
        chart.datasource_id = 10
        chart.datasource_type = "table"
        chart.params = json.dumps({"viz_type": "table", "datasource": "10__table"})

        result: dict[str, Any] | GenerateChartResponse = _build_update_payload(
            request, chart
        )

        assert isinstance(result, GenerateChartResponse)
        assert result.success is False
        assert result.error is not None
        assert "complete" in result.error.message

    def test_dataset_and_name_update(self) -> None:
        """A rename cannot bypass the complete-config rebind requirement."""
        request: UpdateChartRequest = UpdateChartRequest(
            identifier=1, dataset_id=42, chart_name="Renamed"
        )
        chart: Mock = Mock()
        chart.id = 1
        chart.datasource_id = 10
        chart.datasource_type = "table"
        chart.params = json.dumps({"viz_type": "table", "datasource": "10__table"})

        result: dict[str, Any] | GenerateChartResponse = _build_update_payload(
            request, chart
        )

        assert isinstance(result, GenerateChartResponse)
        assert result.success is False
        assert result.error is not None
        assert "complete" in result.error.message

    def test_dataset_and_config_update_includes_datasource(self):
        """dataset_id + config: payload includes datasource_id and datasource_type."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )
        request = UpdateChartRequest(identifier=1, config=config, dataset_id=99)
        chart = Mock()
        chart.datasource_id = 10
        chart.slice_name = "Old Name"

        result = _build_update_payload(request, chart, parsed_config=config)

        assert isinstance(result, dict)
        assert result["datasource_id"] == 99
        assert result["datasource_type"] == "table"
        assert "params" in result
        assert "viz_type" in result

    def test_config_without_dataset_does_not_include_datasource(self):
        """When dataset_id is None, payload must NOT include datasource_id."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )
        request = UpdateChartRequest(identifier=1, config=config)
        chart = Mock()
        chart.datasource_id = 10
        chart.slice_name = "Old Name"

        result = _build_update_payload(request, chart, parsed_config=config)

        assert isinstance(result, dict)
        assert "datasource_id" not in result
        assert "datasource_type" not in result


class TestBuildPreviewFormDataDatasetId:
    """Tests for dataset_id support in _build_preview_form_data."""

    def test_dataset_only_preview_requires_config(self):
        """Dataset-only previews reject an incomplete rebind."""
        request = UpdateChartRequest(identifier=1, dataset_id=55)
        chart = Mock()
        chart.datasource_id = 10
        chart.slice_name = "Chart"
        chart.id = 1
        chart.params = None

        result = _build_preview_form_data(request, chart)

        assert isinstance(result, GenerateChartResponse)
        assert result.success is False
        assert result.error is not None
        assert "complete" in result.error.message

    def test_config_and_dataset_uses_new_dataset(self):
        """config + dataset_id: datasource field reflects the new dataset."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )
        request = UpdateChartRequest(identifier=1, config=config, dataset_id=77)
        chart = Mock()
        chart.datasource_id = 10
        chart.slice_name = "Chart"
        chart.id = 1
        chart.params = None

        result = _build_preview_form_data(request, chart, parsed_config=config)

        assert isinstance(result, dict)
        assert result["datasource"] == "77__table"

    def test_no_dataset_keeps_existing_datasource(self):
        """When dataset_id is None, datasource reflects the existing chart dataset."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )
        request = UpdateChartRequest(identifier=1, config=config)
        chart = Mock()
        chart.datasource_id = 10
        chart.slice_name = "Chart"
        chart.id = 1
        chart.params = None

        result = _build_preview_form_data(request, chart, parsed_config=config)

        assert isinstance(result, dict)
        assert result["datasource"] == "10__table"

    @pytest.mark.parametrize(
        "saved_form_data",
        [
            {
                "viz_type": "table",
                "query_mode": "aggregate",
                "groupby": ["region"],
                "metrics": ["revenue"],
                "order_by_cols": ['["revenue", false]'],
                "adhoc_filters": [{"subject": "region"}],
                "column_config": {"revenue": {"visible": False}},
            },
            {
                "viz_type": "deck_path",
                "line_column": "path",
                "line_width": {"type": "metric", "value": "width"},
                "breakpoint_metric": "breakpoint",
                "dimension": "region",
                "tooltip_contents": ["label"],
                "adhoc_filters": [{"subject": "region"}],
            },
            {
                "viz_type": "pie",
                "groupby": ["region"],
                "metric": "revenue",
                "adhoc_filters": [{"subject": "region"}],
                "color_scheme": "supersetColors",
            },
        ],
        ids=["table", "deck", "registered-pie"],
    )
    @pytest.mark.parametrize("chart_name", [None, "Renamed chart"])
    def test_same_dataset_id_preserves_all_populated_roles(
        self, saved_form_data: dict[str, Any], chart_name: str | None
    ) -> None:
        """Idempotent datasource updates and renames never trigger a scrub."""
        request = UpdateChartRequest(
            identifier=11,
            dataset_id=10,
            chart_name=chart_name,
        )
        chart = Mock(
            id=11,
            datasource_id=10,
            datasource_type="table",
            slice_name="Original",
            params=json.dumps(saved_form_data),
        )

        payload = _build_update_payload(request, chart)
        preview = _build_preview_form_data(request, chart)

        assert isinstance(payload, dict)
        assert "params" not in payload
        assert isinstance(preview, dict)
        for key, value in saved_form_data.items():
            assert preview[key] == value
        assert preview["datasource"] == "10__table"
        if chart_name:
            assert payload["slice_name"] == chart_name
            assert preview["slice_name"] == chart_name

    def test_same_dataset_add_columns_preserves_table_roles(self) -> None:
        """An additive update preserves filters, ordering, and saved roles."""
        saved_form_data = {
            "viz_type": "table",
            "query_mode": "aggregate",
            "groupby": ["region"],
            "metrics": ["revenue"],
            "order_by_cols": ['["revenue", false]'],
            "adhoc_filters": [{"subject": "region"}],
            "column_config": {"revenue": {"visible": False}},
        }
        request = UpdateChartRequest(
            identifier=11,
            dataset_id=10,
            add_columns=[ColumnRef(name="country")],
        )
        chart = Mock(
            id=11,
            datasource_id=10,
            datasource_type="table",
            slice_name="Table",
            params=json.dumps(saved_form_data),
        )

        payload = _build_update_payload(request, chart)
        preview = _build_preview_form_data(request, chart)

        assert isinstance(payload, dict)
        assert isinstance(preview, dict)
        for form_data in (json.loads(payload["params"]), preview):
            assert form_data["groupby"] == ["region", "country"]
            for key in (
                "metrics",
                "order_by_cols",
                "adhoc_filters",
                "column_config",
            ):
                assert form_data[key] == saved_form_data[key]

    @pytest.mark.parametrize(
        "saved_form_data,stale_roles",
        [
            (
                {
                    "viz_type": "deck_path",
                    "line_column": "old_path",
                    "line_width": {"type": "metric", "value": "old_width"},
                    "breakpoint_metric": "old_breakpoint",
                    "dimension": "old_dimension",
                    "tooltip_contents": ["old_tooltip"],
                    "adhoc_filters": [{"subject": "old_region"}],
                    "color_scheme": "supersetColors",
                },
                {
                    "line_column",
                    "line_width",
                    "breakpoint_metric",
                    "dimension",
                    "tooltip_contents",
                    "adhoc_filters",
                },
            ),
            (
                {
                    "viz_type": "table",
                    "query_mode": "aggregate",
                    "groupby": ["old_region"],
                    "metrics": ["old_revenue"],
                    "order_by_cols": ['["old_revenue", false]'],
                    "column_config": {"old_revenue": {"visible": False}},
                    "adhoc_filters": [{"subject": "old_region"}],
                    "show_legend": True,
                },
                {
                    "query_mode",
                    "groupby",
                    "metrics",
                    "order_by_cols",
                    "column_config",
                    "adhoc_filters",
                },
            ),
            (
                {
                    "viz_type": "pie",
                    "groupby": ["old_region"],
                    "metric": "old_revenue",
                    "adhoc_filters": [{"subject": "old_region"}],
                    "color_scheme": "supersetColors",
                },
                {"groupby", "metric", "adhoc_filters"},
            ),
        ],
    )
    def test_dataset_only_rebind_rejects_populated_roles_in_preview_and_save(
        self,
        saved_form_data: dict[str, Any],
        stale_roles: set[str],
    ) -> None:
        """Populated roles cannot turn an incomplete rebind into an empty query."""
        request = UpdateChartRequest(identifier=11, dataset_id=99)
        chart = Mock(
            id=11,
            datasource_id=10,
            datasource_type="table",
            slice_name="Rebound chart",
            params=json.dumps(saved_form_data),
        )

        payload = _build_update_payload(request, chart)
        preview = _build_preview_form_data(request, chart)

        for result in (payload, preview):
            assert isinstance(result, GenerateChartResponse)
            assert result.success is False
            assert result.error is not None
            assert "complete" in result.error.message
        assert json.loads(chart.params) == saved_form_data

    def test_complete_config_rebind_replaces_roles_in_preview_and_save(self) -> None:
        """Only roles explicitly mapped for the target dataset survive."""
        config = TableChartConfig(
            chart_type="table", columns=[ColumnRef(name="new_region")]
        )
        request = UpdateChartRequest(identifier=12, dataset_id=99, config=config)
        chart = Mock(
            id=12,
            datasource_id=10,
            datasource_type="table",
            slice_name="Rebound table",
            params=json.dumps(
                {
                    "viz_type": "table",
                    "query_mode": "aggregate",
                    "groupby": ["old_region"],
                    "metrics": ["old_revenue"],
                    "column_config": {"old_revenue": {"visible": False}},
                    "adhoc_filters": [{"subject": "old_region"}],
                }
            ),
        )

        payload = _build_update_payload(request, chart, parsed_config=config)
        preview = _build_preview_form_data(request, chart, parsed_config=config)

        assert isinstance(payload, dict)
        assert isinstance(preview, dict)
        for form_data in (json.loads(payload["params"]), preview):
            assert form_data["all_columns"] == ["new_region"]
            assert form_data["datasource"] == "99__table"
            assert "old_region" not in json.dumps(form_data)
            assert "old_revenue" not in json.dumps(form_data)


class TestUpdateChartDatasetIdIntegration:
    """Integration test verifying dataset_id is plumbed into UpdateChartCommand."""

    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch(
        "superset.commands.chart.update.UpdateChartCommand",
        new_callable=Mock,
    )
    @patch.object(
        update_chart_module,
        "_validate_update_against_dataset",
        return_value=None,
    )
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_dataset_id_passed_to_update_command(
        self,
        mock_db_session: Any,
        mock_find_by_id: Mock,
        mock_validate: Mock,
        mock_update_cmd_cls: Mock,
        mock_check_access: Mock,
        mcp_server: Any,
    ) -> None:
        """dataset_id in request is forwarded to UpdateChartCommand payload."""
        mock_chart = Mock()
        mock_chart.id = 55
        mock_chart.datasource_id = 10
        mock_chart.slice_name = "Old Chart"
        mock_chart.viz_type = "table"
        mock_chart.uuid = "uuid-55"
        mock_find_by_id.return_value = mock_chart

        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True,
            dataset_id=10,
            dataset_name="old_dataset",
            warnings=[],
        )

        updated_chart = Mock()
        updated_chart.id = 55
        updated_chart.slice_name = "Old Chart"
        updated_chart.viz_type = "table"
        updated_chart.uuid = "uuid-55"
        mock_update_cmd_cls.return_value.run.return_value = updated_chart

        request = {
            "identifier": 55,
            "dataset_id": 1041,
            "config": {"chart_type": "table", "columns": [{"name": "region"}]},
            "generate_preview": False,
        }

        async with Client(mcp) as client:
            result = await client.call_tool("update_chart", {"request": request})

            assert result.structured_content["success"] is True

            call_args = mock_update_cmd_cls.call_args
            payload = call_args[0][1]
            assert payload.get("datasource_id") == 1041
            assert payload.get("datasource_type") == "table"
            validated_form_data = mock_validate.call_args.args[1]
            assert validated_form_data["datasource"] == "1041__table"
            assert validated_form_data["slice_id"] == 55
            assert mock_validate.call_args.kwargs.get("run_compile_check", True)

    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch(
        "superset.commands.chart.update.UpdateChartCommand",
        new_callable=Mock,
    )
    @patch.object(
        update_chart_module,
        "_validate_update_against_dataset",
        return_value=None,
    )
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_same_dataset_save_validates_preserved_final_form_data(
        self,
        mock_db_session: Any,
        mock_find_by_id: Mock,
        mock_validate: Mock,
        mock_update_cmd_cls: Mock,
        mock_check_access: Mock,
        mcp_server: Any,
    ) -> None:
        """The immediate-save path compiles preserved state without rewriting it."""
        saved_form_data = {
            "viz_type": "table",
            "query_mode": "aggregate",
            "groupby": ["region"],
            "metrics": ["revenue"],
            "order_by_cols": ['["revenue", false]'],
            "adhoc_filters": [{"subject": "region"}],
        }
        chart = Mock(
            id=55,
            datasource_id=10,
            datasource_type="table",
            slice_name="Old Chart",
            viz_type="table",
            uuid="uuid-55",
            params=json.dumps(saved_form_data),
        )
        mock_find_by_id.return_value = chart
        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True,
            dataset_id=10,
            dataset_name="dataset",
            warnings=[],
        )
        mock_update_cmd_cls.return_value.run.return_value = chart

        async with Client(mcp) as client:
            result = await client.call_tool(
                "update_chart",
                {
                    "request": {
                        "identifier": 55,
                        "dataset_id": 10,
                        "chart_name": "Renamed",
                        "generate_preview": False,
                    }
                },
            )

        assert result.structured_content["success"] is True
        payload = mock_update_cmd_cls.call_args.args[1]
        assert payload["slice_name"] == "Renamed"
        assert "params" not in payload
        validated_form_data = mock_validate.call_args.args[1]
        for key, value in saved_form_data.items():
            assert validated_form_data[key] == value
        assert validated_form_data["datasource"] == "10__table"

    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch("superset.daos.dataset.DatasetDAO.find_by_id", new_callable=Mock)
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_complete_rebind_invalid_dataset_returns_error(
        self,
        mock_db_session: Any,
        mock_chart_find: Mock,
        mock_dataset_find: Mock,
        mock_check_access: Mock,
        mcp_server: Any,
    ) -> None:
        """dataset_id pointing to a non-existent dataset returns
        DatasetNotAccessible."""
        mock_chart = Mock()
        mock_chart.id = 55
        mock_chart.datasource_id = 10
        mock_chart.slice_name = "Old Chart"
        mock_chart.viz_type = "table"
        mock_chart.uuid = "uuid-55"
        mock_chart_find.return_value = mock_chart

        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True,
            dataset_id=10,
            dataset_name="old_dataset",
            warnings=[],
        )

        # Target dataset does not exist
        mock_dataset_find.return_value = None

        request = {
            "identifier": 55,
            "dataset_id": 9999,
            "config": {"chart_type": "table", "columns": [{"name": "region"}]},
            "generate_preview": False,
        }

        async with Client(mcp) as client:
            result = await client.call_tool("update_chart", {"request": request})

            assert result.structured_content["success"] is False
            error_type = result.structured_content["error"]["error_type"]
            assert error_type == "DatasetNotAccessible"
            assert "9999" in result.structured_content["error"]["details"]

    @patch(
        "superset.mcp_service.auth.check_chart_data_access",
        new_callable=Mock,
    )
    @patch("superset.daos.dataset.DatasetDAO.find_by_id", new_callable=Mock)
    @patch("superset.daos.chart.ChartDAO.find_by_id", new_callable=Mock)
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_complete_rebind_invalid_dataset_preview_returns_error(
        self,
        mock_db_session: Any,
        mock_chart_find: Mock,
        mock_dataset_find: Mock,
        mock_check_access: Mock,
        mcp_server: Any,
    ) -> None:
        """dataset_id pointing to a non-existent dataset returns error in
        preview path."""
        mock_chart = Mock()
        mock_chart.id = 55
        mock_chart.datasource_id = 10
        mock_chart.slice_name = "Old Chart"
        mock_chart.viz_type = "table"
        mock_chart.uuid = "uuid-55"
        mock_chart.params = None
        mock_chart_find.return_value = mock_chart

        mock_check_access.return_value = DatasetValidationResult(
            is_valid=True,
            dataset_id=10,
            dataset_name="old_dataset",
            warnings=[],
        )

        # Target dataset does not exist
        mock_dataset_find.return_value = None

        request = {
            "identifier": 55,
            "dataset_id": 9999,
            "config": {"chart_type": "table", "columns": [{"name": "region"}]},
            "generate_preview": True,
        }

        async with Client(mcp) as client:
            result = await client.call_tool("update_chart", {"request": request})

            assert result.structured_content["success"] is False
            error_type = result.structured_content["error"]["error_type"]
            assert error_type == "DatasetNotAccessible"
            assert "9999" in result.structured_content["error"]["details"]


@pytest.mark.parametrize("has_finite", [True, False])
@pytest.mark.parametrize("preview_path", [True, False])
def test_gauge_update_compile_keeps_finite_groups(
    has_finite: bool,
    preview_path: bool,
) -> None:
    """Both update payload paths execute the real finite-dial compile contract."""
    config = GaugeChartConfig(metric={"name": "saved_sla", "saved_metric": True})
    request = UpdateChartRequest(identifier=1, config=config)
    dataset = Mock(
        id=7,
        table_name="scores",
        schema=None,
        columns=[],
        metrics=[],
        database=Mock(database_name="examples"),
    )
    chart = Mock(
        id=1,
        datasource_id=7,
        datasource=dataset,
        slice_name="Gauge",
        params=json.dumps({"viz_type": "gauge_chart", "metric": "saved_sla"}),
    )
    if preview_path:
        form_data = _build_preview_form_data(request, chart, parsed_config=config)
    else:
        payload = _build_update_payload(request, chart, parsed_config=config)
        assert isinstance(payload, dict)
        form_data = json.loads(payload["params"])
    assert isinstance(form_data, dict)
    with (
        patch(
            "superset.mcp_service.chart.compile.DatasetValidator.validate_against_dataset",
            return_value=(True, None),
        ),
        patch(
            "superset.mcp_service.chart.chart_helpers.build_query_context_from_form_data",
            return_value=Mock(),
        ) as build,
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as command,
    ):
        command.return_value.run.return_value = {
            "queries": [
                {
                    "data": [{"saved_sla": None}, {"saved_sla": float("nan")}]
                    + ([{"saved_sla": 0}] if has_finite else [])
                }
            ]
        }
        result = update_chart_module._validate_update_against_dataset(
            config, form_data, chart
        )
    if has_finite:
        assert result is None
    else:
        assert result is not None
        assert result.success is False
        assert result.error.error_type == "NonNumericGaugeMetric"
    assert build.call_args.kwargs["row_limit"] == 10
    command.return_value.validate.assert_called_once()


def test_append_metrics_retains_disabled_table_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Appending to a saved aggregate table does not enable chart creation."""
    from superset.mcp_service.chart import registry

    monkeypatch.setattr(registry, "_is_plugin_enabled", lambda chart_type: False)
    request = UpdateChartRequest(
        identifier=1, add_columns=[ColumnRef(name="amount", aggregate="SUM")]
    )
    chart = Mock(
        slice_name="Aggregate table",
        params=json.dumps(
            {"viz_type": "table", "query_mode": "aggregate", "groupby": ["region"]}
        ),
    )
    result = _build_update_payload(request, chart)
    assert isinstance(result, dict)
    form_data = json.loads(result["params"])
    assert form_data["groupby"] == ["region"]
    assert form_data["metrics"][0]["column"]["column_name"] == "amount"
    assert registry.get("table") is None


def test_plugin_value_error_returns_validation_response() -> None:
    """Non-Gantt plugins share the documented ValueError validation contract."""
    plugin = Mock()
    plugin.normalize_saved_form_data.return_value = None
    plugin.validate_merged_form_data.side_effect = ValueError("Invalid role")
    chart = Mock(datasource=Mock(id=1))
    with patch.object(update_chart_module, "plugin_for_viz_type", return_value=plugin):
        response = update_chart_module._validate_update_against_dataset(
            TableChartConfig(columns=[ColumnRef(name="region")]),
            {"viz_type": "table"},
            chart,
        )
    assert response is not None
    assert response.error is not None
    assert response.error.error_type == "ValidationError"
    assert response.error.details == "Invalid role"


@pytest.mark.parametrize(
    ("access", "accessible"),
    [
        pytest.param({"return_value": True}, True, id="granted"),
        pytest.param({"return_value": False}, False, id="denied"),
        pytest.param({"side_effect": RuntimeError("boom")}, False, id="raises"),
    ],
)
def test_rebind_target_dataset_requires_data_level_access(
    access: dict[str, Any], accessible: bool
) -> None:
    """A rebind enforces the same access check as the sibling chart tools.

    Patching ``find_by_id`` to return the dataset regardless of the acting user
    simulates a dataset the DAO's ``DatasourceFilter`` admits while the security
    manager's access check denies it. Without the tool-level check a column
    error would carry the target's table, schema, database and column names.
    """
    dataset = Mock(
        id=77,
        table_name="rebind_target",
        schema=None,
        database=Mock(database_name="fixture", db_engine_spec=None),
        columns=[Mock(column_name="region", type="VARCHAR", is_temporal=False)],
        metrics=[],
    )
    chart = Mock(datasource=Mock(id=1), datasource_id=1)
    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset),
        patch("superset.mcp_service.auth.g", Mock(user=Mock(id=1))),
        patch(
            "superset.mcp_service.auth.security_manager.can_access_datasource",
            **access,
        ) as checked,
        patch.object(update_chart_module, "plugin_for_viz_type", return_value=None),
        patch(
            "superset.mcp_service.chart.compile.DatasetValidator"
            ".validate_against_dataset",
            return_value=(True, None),
        ),
    ):
        response = update_chart_module._validate_update_against_dataset(
            TableChartConfig(columns=[ColumnRef(name="region")]),
            {"viz_type": "table"},
            chart,
            dataset_id=77,
            run_compile_check=False,
        )

    checked.assert_called_with(datasource=dataset)
    if accessible:
        assert response is None
    else:
        assert response is not None
        assert response.error is not None
        assert response.error.error_type == "DatasetNotAccessible"
        assert "rebind_target" not in response.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize("preview", [True, False])
@pytest.mark.parametrize("viz_type", ["table", "pie", "deck_path", "unknown_viz"])
async def test_dataset_only_rebind_requires_complete_config(
    preview: bool, viz_type: str
) -> None:
    """Reject incomplete rebinds before generating a preview or saving a chart."""
    chart = Mock(id=11, datasource_id=10, viz_type=viz_type)
    request = UpdateChartRequest(identifier=11, dataset_id=99, generate_preview=preview)
    with (
        patch.object(
            update_chart_module, "find_chart_by_identifier", return_value=chart
        ),
        patch("superset.mcp_service.auth.check_chart_data_access") as access,
    ):
        result = await update_chart_module.update_chart(request=request, ctx=Mock())
    assert isinstance(result, GenerateChartResponse)
    assert result.success is False
    assert result.error is not None
    assert "complete" in result.error.message
    assert "config" in result.error.message
    access.assert_not_called()


def _saved_variant_update_params(
    saved: dict[str, Any],
    config: dict[str, Any],
    *,
    dataset_id: int | None = None,
    preview: bool = False,
) -> dict[str, Any]:
    """Run a config update through the tool's resolve, normalize and build steps.

    ``preview`` selects the default preview-first builder over the save payload.
    """
    from superset.mcp_service.chart.registry import get_registry
    from superset.mcp_service.chart.validation.dataset_validator import (
        DatasetContext,
    )

    context = DatasetContext(
        id=7,
        table_name="orders",
        schema=None,
        database_name="database",
        available_columns=[
            {"name": name, "type": "TIMESTAMP"} for name in ("ds", "order_date")
        ]
        + [
            {"name": "region", "type": "VARCHAR"},
            {"name": "revenue", "type": "FLOAT", "is_numeric": True},
        ],
        available_metrics=[],
    )
    chart = Mock(
        id=1,
        datasource_id=7,
        datasource_type="table",
        slice_name="Saved chart",
        params=json.dumps(saved),
    )
    request = UpdateChartRequest.model_validate(
        {"identifier": 1, "config": config, "dataset_id": dataset_id}
    )
    assert request.config is not None
    plugin = get_registry().get(request.config.chart_type, include_disabled=True)
    assert plugin is not None
    with (
        patch(
            "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
            return_value=None,
        ),
    ):
        resolved = plugin.resolve_update_config(
            request.config, saved, dataset_rebind=dataset_id is not None
        )
        normalized = plugin.normalize_column_refs(resolved, context)
        if preview:
            form_data = _build_preview_form_data(request, chart, normalized)
            assert isinstance(form_data, dict)
            return form_data
        payload = _build_update_payload(request, chart, normalized)
    assert isinstance(payload, dict)
    return json.loads(payload["params"])


_SAVE_AND_PREVIEW = pytest.mark.parametrize(
    "preview", [False, True], ids=["save", "preview"]
)


_XY_VARIANT_CONFIG: dict[str, Any] = {
    "chart_type": "xy",
    "x": {"name": "ds"},
    "y": [{"name": "revenue", "aggregate": "SUM"}],
}


@pytest.mark.parametrize(
    "viz_type",
    [
        "echarts_timeseries_line",
        "echarts_timeseries_bar",
        "echarts_area",
        "echarts_timeseries_scatter",
    ],
)
@_SAVE_AND_PREVIEW
def test_xy_update_without_kind_keeps_saved_chart_kind(
    viz_type: str, preview: bool
) -> None:
    """An update that names no kind keeps the saved chart and its controls."""
    saved = {
        "viz_type": viz_type,
        "x_axis": "ds",
        "metrics": ["count"],
        "color_scheme": "lyftColors",
        "show_value": True,
        "row_limit": 77,
    }

    params = _saved_variant_update_params(saved, _XY_VARIANT_CONFIG, preview=preview)

    assert params["viz_type"] == viz_type
    assert params["metrics"][0]["label"] == "SUM(revenue)"
    assert params["color_scheme"] == "lyftColors"
    assert params["show_value"] is True
    assert params["row_limit"] == 77


def test_xy_update_with_kind_replaces_saved_chart_kind() -> None:
    saved = {"viz_type": "echarts_timeseries_bar", "x_axis": "ds", "metrics": ["count"]}

    params = _saved_variant_update_params(saved, {**_XY_VARIANT_CONFIG, "kind": "line"})

    assert params["viz_type"] == "echarts_timeseries_line"


def test_xy_rebind_without_kind_keeps_saved_chart_kind() -> None:
    """The kind is not tied to the dataset, so a rebind keeps it too."""
    saved = {
        "viz_type": "echarts_timeseries_bar",
        "x_axis": "old_ds",
        "metrics": ["old_metric"],
        "groupby": ["old_dimension"],
    }

    params = _saved_variant_update_params(saved, _XY_VARIANT_CONFIG, dataset_id=99)

    assert params["viz_type"] == "echarts_timeseries_bar"
    assert params["x_axis"] == "ds"
    assert params["metrics"][0]["label"] == "SUM(revenue)"
    assert "old_dimension" not in params.get("groupby", [])


def test_xy_update_without_kind_defaults_to_line_for_another_chart_type() -> None:
    saved = {"viz_type": "pie", "groupby": ["region"], "metric": "count"}

    params = _saved_variant_update_params(saved, _XY_VARIANT_CONFIG)

    assert params["viz_type"] == "echarts_timeseries_line"


_TABLE_VARIANT_CONFIG: dict[str, Any] = {
    "chart_type": "table",
    "columns": [{"name": "region"}, {"name": "revenue", "aggregate": "SUM"}],
}


@_SAVE_AND_PREVIEW
def test_table_update_without_viz_type_keeps_interactive_table(preview: bool) -> None:
    """An update that names no viz_type keeps a saved ag-grid table."""
    saved = {
        "viz_type": "ag-grid-table",
        "query_mode": "aggregate",
        "groupby": ["region"],
        "metrics": ["count"],
        "page_length": 50,
        "table_timestamp_format": "%Y",
        "row_limit": 77,
    }

    params = _saved_variant_update_params(saved, _TABLE_VARIANT_CONFIG, preview=preview)

    assert params["viz_type"] == "ag-grid-table"
    assert params["metrics"][0]["label"] == "SUM(revenue)"
    assert params["page_length"] == 50
    assert params["table_timestamp_format"] == "%Y"
    assert params["row_limit"] == 77


def test_table_rebind_without_viz_type_keeps_interactive_table() -> None:
    saved = {
        "viz_type": "ag-grid-table",
        "query_mode": "aggregate",
        "groupby": ["old_dimension"],
        "metrics": ["old_metric"],
    }

    params = _saved_variant_update_params(saved, _TABLE_VARIANT_CONFIG, dataset_id=99)

    assert params["viz_type"] == "ag-grid-table"
    assert params["groupby"] == ["region"]
    assert params["metrics"][0]["label"] == "SUM(revenue)"


def test_table_update_without_viz_type_defaults_to_table_for_another_chart_type() -> (
    None
):
    saved = {"viz_type": "pie", "groupby": ["region"], "metric": "count"}

    params = _saved_variant_update_params(saved, _TABLE_VARIANT_CONFIG)

    assert params["viz_type"] == "table"


def test_table_update_with_viz_type_replaces_interactive_table() -> None:
    saved = {"viz_type": "ag-grid-table", "query_mode": "raw", "all_columns": ["a"]}

    params = _saved_variant_update_params(
        saved, {**_TABLE_VARIANT_CONFIG, "viz_type": "table"}
    )

    assert params["viz_type"] == "table"


_BIG_NUMBER_TIME_RANGE_FILTER: dict[str, Any] = {
    "clause": "WHERE",
    "expressionType": "SIMPLE",
    "subject": "ds",
    "operator": "TEMPORAL_RANGE",
    "comparator": "Last week",
}
_BIG_NUMBER_TRENDLINE: dict[str, Any] = {
    "viz_type": "big_number",
    "metric": "count",
    "granularity_sqla": "ds",
    "show_trend_line": True,
    "start_y_axis_at_zero": False,
    "compare_lag": 7,
    "time_grain_sqla": "P1D",
    "adhoc_filters": [_BIG_NUMBER_TIME_RANGE_FILTER],
}
_BIG_NUMBER_VARIANT_CONFIG: dict[str, Any] = {
    "chart_type": "big_number",
    "metric": {"name": "revenue", "aggregate": "SUM"},
}


@_SAVE_AND_PREVIEW
def test_big_number_update_without_show_trendline_keeps_saved_trendline(
    preview: bool,
) -> None:
    """An update that names no trendline setting keeps a saved trendline."""
    params = _saved_variant_update_params(
        _BIG_NUMBER_TRENDLINE, _BIG_NUMBER_VARIANT_CONFIG, preview=preview
    )

    assert params["viz_type"] == "big_number"
    assert params["metric"]["label"] == "SUM(revenue)"
    assert params["granularity_sqla"] == "ds"
    assert params["show_trend_line"] is True
    assert params["start_y_axis_at_zero"] is False
    assert params["compare_lag"] == 7
    assert params["time_grain_sqla"] == "P1D"
    # The inherited column is not a named one, so the saved time range stays.
    assert params["adhoc_filters"] == [_BIG_NUMBER_TIME_RANGE_FILTER]


@pytest.mark.parametrize(
    "x_axis",
    [
        pytest.param("ds", id="column"),
        pytest.param({"column_name": "ds"}, id="column-object"),
    ],
)
def test_big_number_update_keeps_trendline_saved_under_x_axis(x_axis: Any) -> None:
    """Explore saves the trendline column as x_axis, not granularity_sqla."""
    from superset.mcp_service.chart.chart_helpers import resolve_big_number_columns

    saved = {
        "viz_type": "big_number",
        "metric": "count",
        "x_axis": x_axis,
        "compare_lag": 7,
        "adhoc_filters": [_BIG_NUMBER_TIME_RANGE_FILTER],
    }

    params = _saved_variant_update_params(saved, _BIG_NUMBER_VARIANT_CONFIG)

    assert params["viz_type"] == "big_number"
    assert params["metric"]["label"] == "SUM(revenue)"
    assert resolve_big_number_columns(params) == ["ds"]
    assert params["compare_lag"] == 7
    assert params["adhoc_filters"] == [_BIG_NUMBER_TIME_RANGE_FILTER]


_BIG_NUMBER_SQL_TRENDLINE: dict[str, Any] = {
    "viz_type": "big_number",
    "metric": "count",
    "x_axis": {
        "expressionType": "SQL",
        "sqlExpression": "DATE(ds)",
        "label": "day",
    },
    "compare_lag": 7,
    "adhoc_filters": [_BIG_NUMBER_TIME_RANGE_FILTER],
}


@_SAVE_AND_PREVIEW
def test_big_number_update_keeps_a_sql_trendline_column(preview: bool) -> None:
    """A SQL expression x_axis has no column name the typed config can carry.

    The update inherits the saved expression as it is, so the chart keeps its
    trendline and the settings that depend on it.
    """
    params = _saved_variant_update_params(
        _BIG_NUMBER_SQL_TRENDLINE, _BIG_NUMBER_VARIANT_CONFIG, preview=preview
    )

    assert params["viz_type"] == "big_number"
    assert params["metric"]["label"] == "SUM(revenue)"
    assert params["x_axis"] == _BIG_NUMBER_SQL_TRENDLINE["x_axis"]
    assert "granularity_sqla" not in params
    assert params["compare_lag"] == 7
    assert params["adhoc_filters"] == [_BIG_NUMBER_TIME_RANGE_FILTER]


def test_big_number_update_replaces_a_sql_trendline_column() -> None:
    from superset.mcp_service.chart.chart_helpers import resolve_big_number_columns

    params = _saved_variant_update_params(
        _BIG_NUMBER_SQL_TRENDLINE,
        {**_BIG_NUMBER_VARIANT_CONFIG, "temporal_column": "order_date"},
    )

    assert params["viz_type"] == "big_number"
    assert resolve_big_number_columns(params) == ["order_date"]
    assert "x_axis" not in params
    assert params["compare_lag"] == 7


def test_big_number_update_with_show_trendline_false_drops_a_sql_trendline() -> None:
    params = _saved_variant_update_params(
        _BIG_NUMBER_SQL_TRENDLINE,
        {**_BIG_NUMBER_VARIANT_CONFIG, "show_trendline": False},
    )

    assert params["viz_type"] == "big_number_total"


def test_big_number_rebind_does_not_reject_a_sql_trendline_column() -> None:
    """A rebind already replaces the saved time column, SQL expression or not."""
    params = _saved_variant_update_params(
        _BIG_NUMBER_SQL_TRENDLINE, _BIG_NUMBER_VARIANT_CONFIG, dataset_id=99
    )

    assert params["viz_type"] == "big_number_total"


def test_big_number_update_without_a_saved_time_column_becomes_total() -> None:
    """A saved trendline chart with no time column has no trendline to keep."""
    saved = {"viz_type": "big_number", "metric": "count"}

    params = _saved_variant_update_params(saved, _BIG_NUMBER_VARIANT_CONFIG)

    assert params["viz_type"] == "big_number_total"


def test_big_number_update_keeps_trendline_on_a_new_temporal_column() -> None:
    params = _saved_variant_update_params(
        _BIG_NUMBER_TRENDLINE,
        {**_BIG_NUMBER_VARIANT_CONFIG, "temporal_column": "order_date"},
    )

    assert params["viz_type"] == "big_number"
    assert params["granularity_sqla"] == "order_date"


def test_big_number_update_with_show_trendline_false_removes_trendline() -> None:
    params = _saved_variant_update_params(
        _BIG_NUMBER_TRENDLINE, {**_BIG_NUMBER_VARIANT_CONFIG, "show_trendline": False}
    )

    assert params["viz_type"] == "big_number_total"


def test_big_number_total_update_without_show_trendline_stays_total() -> None:
    """A temporal column on a saved plain big number is not a trendline."""
    saved = {
        "viz_type": "big_number_total",
        "metric": "count",
        "granularity_sqla": "ds",
    }

    params = _saved_variant_update_params(saved, _BIG_NUMBER_VARIANT_CONFIG)

    assert params["viz_type"] == "big_number_total"
    assert "show_trend_line" not in params


def test_big_number_rebind_does_not_inherit_saved_temporal_column() -> None:
    """The saved trendline column belongs to the previous dataset."""
    params = _saved_variant_update_params(
        _BIG_NUMBER_TRENDLINE, _BIG_NUMBER_VARIANT_CONFIG, dataset_id=99
    )

    assert params["viz_type"] == "big_number_total"
    assert "granularity_sqla" not in params


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "title",
    [
        "Users aged <30",
        "Revenue <$1M",
        "Love <3 charts",
        "Users aged >30",
        "Revenue\u00a0>\u00a0$1M",
    ],
)
async def test_update_chart_literal_less_than_storage_round_trip(title: str) -> None:
    """Rename persistence and the tool response use the same literal text."""
    chart = Mock(id=1, datasource_id=10, slice_name="Old", viz_type="table", uuid="abc")

    def update(_: int, payload: dict[str, Any]) -> Mock:
        """Emulate the update command's persisted attribute mutation."""
        chart.slice_name = payload["slice_name"]
        return Mock(run=Mock(return_value=chart))

    with (
        patch("superset.db.session"),
        patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart),
        patch(
            "superset.mcp_service.auth.check_chart_data_access",
            return_value=DatasetValidationResult(
                is_valid=True, dataset_id=10, dataset_name="ds", warnings=[]
            ),
        ),
        patch(
            "superset.commands.chart.update.UpdateChartCommand", side_effect=update
        ) as command,
    ):
        async with Client(mcp) as client:
            result = await client.call_tool(
                "update_chart",
                {
                    "request": {
                        "identifier": 1,
                        "chart_name": title,
                        "generate_preview": False,
                    }
                },
            )
    assert command.call_args.args[1]["slice_name"] == title
    assert chart.slice_name == title
    assert result.structured_content["success"] is True
    assert result.structured_content["chart"]["slice_name"] == title


def _case_collision_columns() -> list[Mock]:
    """Physical columns whose names differ only by case."""
    columns = []
    for name in ("Sales", "SALES"):
        column = Mock(column_name=name, type="VARCHAR", is_temporal=False)
        column.is_numeric = False
        columns.append(column)
    return columns


_AMBIGUOUS_COLUMN_GUIDANCE = (
    "reference 'sales' is ambiguous because it matches multiple names that "
    "differ only by case: 'SALES', 'Sales'."
)


@pytest.mark.parametrize("generate_preview", [False, True])
@pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
@pytest.mark.asyncio
async def test_ambiguous_column_guidance_reaches_signed_in_caller(
    guest: bool, generate_preview: bool
) -> None:
    """An ambiguous column in an update keeps its guidance for a signed-in user.

    The dataset validator raises it while the Sunburst references of the
    updated state are canonicalized; the tool's outer handler reports it, and
    an embedded guest gets the generic message.
    """
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    dataset = Mock(
        id=10,
        table_name="orders",
        schema=None,
        database=Mock(database_name="main", db_engine_spec=None),
        columns=[
            *_case_collision_columns(),
            Mock(column_name="amount", type="BIGINT", is_temporal=False),
        ],
        metrics=[],
    )
    chart = Mock(
        id=1,
        uuid="abc-123",
        slice_name="Orders",
        viz_type="sunburst_v2",
        datasource_id=10,
        datasource_type="table",
        datasource=dataset,
        params=json.dumps({"viz_type": "sunburst_v2", "datasource": "10__table"}),
    )
    request = {
        "identifier": 1,
        "config": {
            "chart_type": "sunburst",
            "hierarchy": [{"name": "sales"}],
            "metric": {"name": "amount", "aggregate": "SUM"},
        },
        "generate_preview": generate_preview,
    }
    with (
        patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart),
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset),
        patch(
            "superset.mcp_service.auth.check_chart_data_access",
            return_value=DatasetValidationResult(
                is_valid=True, dataset_id=10, dataset_name="orders", warnings=[]
            ),
        ),
        patch("superset.mcp_service.auth.has_dataset_access", return_value=True),
        patch("superset.commands.chart.update.UpdateChartCommand") as update_command,
        patch.object(update_chart_module, "_create_preview_url") as preview_url,
        patch("superset.db.session"),
        patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ),
    ):
        async with Client(mcp) as client:
            result = await client.call_tool("update_chart", {"request": request})

    update_command.assert_not_called()
    preview_url.assert_not_called()
    content = result.structured_content
    assert content["success"] is False
    error = content["error"]
    if guest:
        assert _AMBIGUOUS_COLUMN_GUIDANCE not in str(error)
        assert error["details"] == str(GENERIC_ERROR_MESSAGE)
    else:
        assert error["message"].startswith("Chart update failed: ")
        assert _AMBIGUOUS_COLUMN_GUIDANCE in error["message"]
        assert _AMBIGUOUS_COLUMN_GUIDANCE in error["details"]


@pytest.mark.parametrize("generate_preview", [False, True])
@pytest.mark.parametrize("datasource_type", ["druid", "query", "saved_query"])
@pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
@pytest.mark.asyncio
async def test_unsupported_datasource_type_guidance_reaches_signed_in_caller(
    guest: bool,
    datasource_type: str,
    generate_preview: bool,
) -> None:
    """A chart on a source family update_chart cannot edit says so."""
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    chart = Mock(
        id=1,
        uuid="abc-123",
        slice_name="Legacy",
        viz_type="table",
        datasource_id=10,
        datasource_type=datasource_type,
        params=json.dumps({"viz_type": "table"}),
    )
    request = {
        "identifier": 1,
        "generate_preview": generate_preview,
        "config": {"chart_type": "table", "columns": [{"name": "region"}]},
    }
    with (
        patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart),
        patch.object(
            update_chart_module.security_manager, "raise_for_access"
        ) as access,
        patch("superset.commands.chart.update.UpdateChartCommand") as update_command,
        patch("superset.db.session"),
        patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ),
    ):
        async with Client(mcp) as client:
            result = await client.call_tool("update_chart", {"request": request})

    if datasource_type == "druid":
        access.assert_not_called()
    else:
        access.assert_called_once_with(chart=chart)
    update_command.assert_not_called()
    error = result.structured_content["error"]
    guidance = f"Unsupported chart datasource type: {datasource_type}"
    if guest:
        assert guidance not in str(error)
        assert error["details"] == str(GENERIC_ERROR_MESSAGE)
    else:
        assert error["message"].startswith(f"Chart update failed: {guidance}")
        assert error["details"] == guidance


@pytest.mark.parametrize("preview", [False, True])
async def test_update_mixed_yoy_percentage_tool_preserves_complete_native_state(
    mocker: MockerFixture, preview: bool
) -> None:
    """The real tool passes the complete native candidate to validation and output."""
    from copy import deepcopy

    from tests.unit_tests.mcp_service.chart.test_mixed_copy_merge import (
        mixed_yoy_percentage_config,
        mixed_yoy_percentage_form_data,
    )

    original = mixed_yoy_percentage_form_data()
    chart = Mock(
        id=42,
        uuid=None,
        datasource_id=22,
        datasource_type="table",
        viz_type="mixed_timeseries",
        slice_name="YoY mixed chart",
        params=json.dumps(original),
    )
    mocker.patch.object(
        update_chart_module, "find_chart_by_identifier", return_value=chart
    )
    mocker.patch(
        "superset.mcp_service.auth.check_chart_data_access",
        return_value=DatasetValidationResult(True, 22, "Data", []),
    )
    mocker.patch(
        "superset.mcp_service.chart.validation.dataset_validator.DatasetValidator.normalize_column_names",
        side_effect=lambda config, _: config,
    )
    mocker.patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    )
    mocker.patch("superset.utils.log.DBEventLogger.log")
    validate = mocker.patch.object(
        update_chart_module, "_validate_update_against_target", return_value=None
    )
    cache = mocker.patch.object(
        update_chart_module,
        "_create_preview_url",
        return_value=(
            "http://localhost/explore/?slice_id=42&form_data_key=key",
            "key",
            [],
        ),
    )
    write = mocker.patch("superset.commands.chart.update.UpdateChartCommand")
    write.return_value.run.return_value = chart
    response = await update_chart_module.update_chart(
        UpdateChartRequest(
            identifier=42,
            config=mixed_yoy_percentage_config(),
            generate_preview=preview,
            preview_formats=[],
        ),
        AsyncMock(),
    )
    assert response.success, response.error
    expected = deepcopy(original)
    expected.update(
        slice_id=42,
        metrics=["new_primary", *original["metrics"][1:]],
        metrics_b=["new_secondary"],
    )
    if preview:
        expected["slice_name"] = "YoY mixed chart"
        assert cache.call_args.args[1] == expected
        write.assert_not_called()
    else:
        assert json.loads(write.call_args.args[1]["params"]) == expected
        write.return_value.run.assert_called_once()
    assert validate.call_args.args[1] == expected
    assert json.loads(chart.params) == original


@pytest.mark.parametrize("preview", [False, True])
def test_update_uses_authoritative_viz_type_for_merge(preview: bool) -> None:
    """A stale params viz_type cannot select a different update merge contract."""
    from superset.mcp_service.chart.schemas import TableChartConfig

    original = {
        "viz_type": "ag-grid-table",
        "datasource": "22__table",
        "all_columns": ["region"],
        "page_length": 37,
    }
    chart = Mock(
        id=42,
        datasource_id=22,
        datasource_type="table",
        viz_type="table",
        slice_name="Table",
        params=json.dumps(original),
    )
    config = TableChartConfig.model_validate({"columns": [{"name": "region"}]})
    request = UpdateChartRequest(identifier=42, config=config, generate_preview=preview)
    result = (
        update_chart_module._build_preview_form_data
        if preview
        else update_chart_module._build_update_payload
    )(request, chart, config)
    actual = result if preview else json.loads(result["params"])
    assert actual["viz_type"] == "table"
    assert actual["page_length"] == 37
    assert json.loads(chart.params) == original

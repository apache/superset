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
Unit tests for get_chart_info MCP tool: dashboard-filter resolution and
privacy behavior.
"""

import importlib
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from fastmcp import Client
from jsonschema import validate

from superset.commands.dashboard.exceptions import DashboardNotFoundError
from superset.mcp_service.app import mcp
from superset.mcp_service.chart.chart_helpers import (
    _resolve_filter_operator_and_value,
    build_applied_dashboard_filters,
    ChartNotOnDashboardError,
    count_fixed_dashboard_filters,
)
from superset.mcp_service.chart.schemas import (
    AppliedDashboardFilter,
    ChartError,
    ChartFiltersInfo,
    ChartInfo,
    extract_filters_from_form_data,
    GetChartInfoRequest,
)
from superset.utils import json
from tests.unit_tests.mcp_service.conftest import regular_user

get_chart_info_module = importlib.import_module(
    "superset.mcp_service.chart.tool.get_chart_info"
)


def _wrapped(value: str) -> str:
    """Return the expected clean MCP value for assertions."""
    return value


@pytest.fixture
def mcp_server():
    return mcp


@pytest.fixture(autouse=True)
def mock_auth():
    with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
        mock_user = regular_user()
        mock_user.id = 1
        mock_user.username = "admin"
        mock_get_user.return_value = mock_user
        yield


@pytest.fixture(autouse=True)
def dashboard_access_filter_passthrough():
    """These tests mock the session, so the access filter has nothing to query.

    ``test_chart_dashboards.py`` runs the real filter against a database.
    """
    with patch(
        "superset.dashboards.filters.DashboardAccessFilter.apply",
        side_effect=lambda query, _value: query,
    ):
        yield


def _make_chart_info() -> ChartInfo:
    form_data = {
        "viz_type": "table",
        "datasource": "12__table",
        "datasource_name": "vehicle_sales",
        "filters": [{"col": "state", "op": "IN", "val": ["CA"]}],
    }
    return ChartInfo(
        id=123,
        slice_name="Vehicle Sales",
        viz_type="table",
        datasource_name="vehicle_sales",
        datasource_type="table",
        filters=extract_filters_from_form_data(form_data),
        form_data=form_data,
    )


class TestGetChartInfoRequestSchema:
    def test_dashboard_id_optional(self):
        request = GetChartInfoRequest(identifier=1)
        assert request.dashboard_id is None

    def test_dashboard_id_accepted(self):
        request = GetChartInfoRequest(identifier=1, dashboard_id=42)
        assert request.dashboard_id == 42


class TestAttachActiveFilters:
    """_attach_active_filters surfaces the caller's forwarded live dashboard
    filters under result.filters.active_filters, so a metadata answer reflects
    the filtered view rather than the full dataset. No query is run."""

    def test_filters_are_surfaced_as_active_filters(self):
        result = _make_chart_info()
        get_chart_info_module._attach_active_filters(
            result, {"filters": [{"col": "gender", "op": "IN", "val": ["Female"]}]}
        )
        assert result.filters.active_filters == [
            {"col": "gender", "op": "IN", "val": ["Female"]}
        ]

    def test_adhoc_filters_are_included(self):
        result = _make_chart_info()
        get_chart_info_module._attach_active_filters(
            result,
            {
                "filters": [{"col": "gender", "op": "IN", "val": ["Female"]}],
                "adhoc_filters": [
                    {"expressionType": "SQL", "sqlExpression": "age > 18"}
                ],
            },
        )
        assert {
            "col": "gender",
            "op": "IN",
            "val": ["Female"],
        } in result.filters.active_filters
        assert {
            "expressionType": "SQL",
            "sqlExpression": "age > 18",
        } in result.filters.active_filters

    def test_time_range_is_surfaced_as_active_time_range(self):
        result = _make_chart_info()
        get_chart_info_module._attach_active_filters(
            result,
            {
                "filters": [{"col": "gender", "op": "IN", "val": ["Female"]}],
                "time_range": "Last year",
            },
        )
        assert result.filters.active_time_range == "Last year"
        assert result.filters.active_filters == [
            {"col": "gender", "op": "IN", "val": ["Female"]}
        ]

    def test_time_range_only_still_surfaced(self):
        result = _make_chart_info()
        get_chart_info_module._attach_active_filters(
            result, {"time_range": "Last 7 days"}
        )
        assert result.filters.active_time_range == "Last 7 days"
        assert result.filters.active_filters == []

    def test_empty_extra_form_data_leaves_active_filters_empty(self):
        result = _make_chart_info()
        get_chart_info_module._attach_active_filters(result, {"filters": []})
        assert result.filters.active_filters == []
        assert result.filters.active_time_range is None

    def test_creates_filters_container_when_absent(self):
        result = _make_chart_info()
        result.filters = None
        get_chart_info_module._attach_active_filters(
            result, {"filters": [{"col": "gender", "op": "IN", "val": ["Female"]}]}
        )
        assert result.filters is not None
        assert result.filters.active_filters == [
            {"col": "gender", "op": "IN", "val": ["Female"]}
        ]


class TestResolveFilterOperatorAndValue:
    def test_matches_adhoc_filter_by_subject(self):
        efd = {
            "adhoc_filters": [
                {
                    "subject": "country",
                    "operator": "IN",
                    "comparator": ["US", "CA"],
                }
            ]
        }
        assert _resolve_filter_operator_and_value(efd, "country") == (
            "IN",
            ["US", "CA"],
        )

    def test_matches_legacy_filter_by_col(self):
        efd = {"filters": [{"col": "state", "op": "==", "val": "NY"}]}
        assert _resolve_filter_operator_and_value(efd, "state") == ("==", "NY")

    def test_time_range_when_no_column(self):
        efd = {"time_range": "Last 7 days"}
        assert _resolve_filter_operator_and_value(efd, None) == (
            "TIME_RANGE",
            "Last 7 days",
        )

    def test_column_not_in_extra_form_data(self):
        efd = {
            "adhoc_filters": [{"subject": "other", "operator": "==", "comparator": 1}]
        }
        assert _resolve_filter_operator_and_value(efd, "country") == (None, None)

    def test_none_extra_form_data(self):
        assert _resolve_filter_operator_and_value(None, "country") == (None, None)

    def test_ignores_non_dict_entries(self):
        efd = {
            "adhoc_filters": ["not-a-dict", None],
            "filters": [42, "foo"],
        }
        assert _resolve_filter_operator_and_value(efd, "country") == (None, None)


class TestBuildAppliedDashboardFilters:
    """The helper validates access, checks chart-on-dashboard, iterates
    native filters, resolves scope, and maps each to AppliedDashboardFilter."""

    def _make_dashboard(self, json_metadata=None, position_json=None, slice_ids=None):
        dashboard = MagicMock()
        dashboard.json_metadata = json_metadata or "{}"
        dashboard.position_json = position_json or "{}"
        dashboard.slices = [MagicMock(id=sid) for sid in (slice_ids or [])]
        return dashboard

    def test_chart_not_on_dashboard_raises(self):
        dashboard = self._make_dashboard(slice_ids=[2, 3])
        with (
            patch("superset.db") as mock_db,
            patch("superset.security_manager"),
        ):
            mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value = dashboard  # noqa: E501
            with pytest.raises(ChartNotOnDashboardError, match="not on dashboard"):
                build_applied_dashboard_filters(dashboard_id=10, chart_id=1)

    def test_dashboard_not_found_raises(self):
        with (
            patch("superset.db") as mock_db,
            patch("superset.security_manager"),
        ):
            mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value = None  # noqa: E501
            with pytest.raises(DashboardNotFoundError):
                build_applied_dashboard_filters(dashboard_id=10, chart_id=1)

    def test_in_scope_filter_with_static_default(self):
        native_filter = {
            "id": "NATIVE_FILTER-1",
            "name": "Country",
            "type": "NATIVE_FILTER",
            "filterType": "filter_select",
            "chartsInScope": [1],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
            "targets": [{"column": {"name": "country"}, "datasetId": 7}],
            "defaultDataMask": {
                "filterState": {"value": ["US"]},
                "extraFormData": {
                    "adhoc_filters": [
                        {
                            "subject": "country",
                            "operator": "IN",
                            "comparator": ["US"],
                        }
                    ]
                },
            },
        }
        dashboard = self._make_dashboard(
            json_metadata='{"native_filter_configuration": %s}'
            % _json(native_filter_list=[native_filter]),
            slice_ids=[1],
        )

        with (
            patch("superset.db") as mock_db,
            patch("superset.security_manager"),
        ):
            mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value = dashboard  # noqa: E501
            result = build_applied_dashboard_filters(dashboard_id=10, chart_id=1)

        assert len(result) == 1
        flt = result[0]
        assert flt.id == "NATIVE_FILTER-1"
        assert flt.name == "Country"
        assert flt.filter_type == "filter_select"
        assert flt.column == "country"
        assert flt.operator == "IN"
        assert flt.value == ["US"]
        assert flt.status == "applied"

    def test_excluded_chart_filter_skipped(self):
        native_filter = {
            "id": "NATIVE_FILTER-1",
            "name": "Region",
            "type": "NATIVE_FILTER",
            "filterType": "filter_select",
            "chartsInScope": [2, 3],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": [1]},  # chart 1 excluded
            "targets": [{"column": {"name": "region"}, "datasetId": 7}],
            "defaultDataMask": {
                "filterState": {"value": ["NA"]},
                "extraFormData": {
                    "filters": [{"col": "region", "op": "==", "val": "NA"}]
                },
            },
        }
        dashboard = self._make_dashboard(
            json_metadata='{"native_filter_configuration": %s}'
            % _json(native_filter_list=[native_filter]),
            slice_ids=[1],
        )

        with (
            patch("superset.db") as mock_db,
            patch("superset.security_manager"),
        ):
            mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value = dashboard  # noqa: E501
            result = build_applied_dashboard_filters(dashboard_id=10, chart_id=1)

        assert result == []

    def test_default_to_first_item_marks_prequery(self):
        native_filter = {
            "id": "NATIVE_FILTER-1",
            "name": "Region",
            "type": "NATIVE_FILTER",
            "filterType": "filter_select",
            "chartsInScope": [1],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
            "targets": [{"column": {"name": "region"}, "datasetId": 7}],
            "controlValues": {"defaultToFirstItem": True},
            "defaultDataMask": {},
        }
        dashboard = self._make_dashboard(
            json_metadata='{"native_filter_configuration": %s}'
            % _json(native_filter_list=[native_filter]),
            slice_ids=[1],
        )

        with (
            patch("superset.db") as mock_db,
            patch("superset.security_manager"),
        ):
            mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value = dashboard  # noqa: E501
            result = build_applied_dashboard_filters(dashboard_id=10, chart_id=1)

        assert len(result) == 1
        assert result[0].status == "not_applied_uses_default_to_first_item_prequery"
        assert result[0].operator is None
        assert result[0].value is None

    def test_divider_entry_skipped(self):
        divider = {
            "id": "DIVIDER-1",
            "name": "Section header",
            "type": "DIVIDER",
        }
        dashboard = self._make_dashboard(
            json_metadata='{"native_filter_configuration": %s}'
            % _json(native_filter_list=[divider]),
            slice_ids=[1],
        )

        with (
            patch("superset.db") as mock_db,
            patch("superset.security_manager"),
        ):
            mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value = dashboard  # noqa: E501
            result = build_applied_dashboard_filters(dashboard_id=10, chart_id=1)

        assert result == []

    def test_no_native_filters_returns_empty_list(self):
        dashboard = self._make_dashboard(
            json_metadata="{}",
            slice_ids=[1],
        )

        with (
            patch("superset.db") as mock_db,
            patch("superset.security_manager"),
        ):
            mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value = dashboard  # noqa: E501
            result = build_applied_dashboard_filters(dashboard_id=10, chart_id=1)

        assert result == []


@pytest.mark.asyncio
async def test_get_chart_info_description_requests_form_data_before_write() -> None:
    """The tool description tells callers to select form_data before editing."""
    tool = next(t for t in await mcp.list_tools() if t.name == "get_chart_info")

    assert "Before editing or copying a chart" in tool.description
    assert "not returned by default" in tool.description
    assert '"form_data"' in tool.description
    assert "_response_truncated" in tool.description


@pytest.mark.asyncio
async def test_attach_dashboard_filters_warns_when_metadata_unreadable() -> None:
    """Unreadable filter config is reported to the caller, not just the log."""
    result = ChartInfo(id=1, slice_name="c")
    ctx = SimpleNamespace(warning=AsyncMock())
    with patch.object(
        get_chart_info_module, "build_applied_dashboard_filters", return_value=None
    ):
        error = await get_chart_info_module._attach_dashboard_filters(
            result, dashboard_id=10, ctx=ctx
        )

    assert error is None
    assert result.filters is None or not result.filters.dashboard_filters
    ctx.warning.assert_awaited_once()
    assert "malformed" in ctx.warning.await_args.args[0]


@pytest.mark.asyncio
async def test_attach_dashboard_filters_skips_a_chart_without_an_id() -> None:
    """An unsaved chart is on no dashboard, so nothing is looked up."""
    result = ChartInfo(slice_name="unsaved")
    ctx = SimpleNamespace(warning=AsyncMock())
    with patch.object(
        get_chart_info_module, "build_applied_dashboard_filters"
    ) as lookup:
        error = await get_chart_info_module._attach_dashboard_filters(
            result, dashboard_id=10, ctx=ctx
        )

    assert error is None
    assert result.filters is None
    lookup.assert_not_called()
    ctx.warning.assert_not_awaited()


@pytest.mark.asyncio
async def test_attach_dashboard_filters_keeps_the_charts_own_filters() -> None:
    """Dashboard filters are added next to filters the chart already reports."""
    applied = AppliedDashboardFilter(
        id="NATIVE_FILTER-1", column="country", status="applied"
    )
    result = ChartInfo(
        id=1, slice_name="c", filters=ChartFiltersInfo(time_range="Last week")
    )
    ctx = SimpleNamespace(warning=AsyncMock())
    with patch.object(
        get_chart_info_module, "build_applied_dashboard_filters", return_value=[applied]
    ):
        error = await get_chart_info_module._attach_dashboard_filters(
            result, dashboard_id=10, ctx=ctx
        )

    assert error is None
    assert result.filters is not None
    assert result.filters.time_range == "Last week"
    assert result.filters.dashboard_filters == [applied]


@pytest.mark.asyncio
async def test_attach_dashboard_filters_populates_dashboard_filters() -> None:
    """Well-formed filter config and layout resolve onto result.filters."""
    native_filter = {
        "id": "NATIVE_FILTER-1",
        "name": "Country",
        "type": "NATIVE_FILTER",
        "filterType": "filter_select",
        "scope": {"rootPath": ["TAB-1"], "excluded": []},
        "targets": [{"column": {"name": "country"}, "datasetId": 7}],
        "defaultDataMask": {
            "filterState": {"value": ["US"]},
            "extraFormData": {
                "filters": [{"col": "country", "op": "IN", "val": ["US"]}]
            },
        },
    }
    position_json = {
        "CHART-1": {
            "type": "CHART",
            "meta": {"chartId": 1},
            "parents": ["ROOT_ID", "TABS-1", "TAB-1"],
        },
    }
    dashboard = MagicMock()
    dashboard.json_metadata = json.dumps(
        {"native_filter_configuration": [native_filter]}
    )
    dashboard.position_json = json.dumps(position_json)
    dashboard.slices = [MagicMock(id=1)]
    result = ChartInfo(id=1, slice_name="c")
    ctx = SimpleNamespace(warning=AsyncMock())

    with (
        patch("superset.db") as mock_db,
        patch("superset.security_manager"),
    ):
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value = dashboard  # noqa: E501
        error = await get_chart_info_module._attach_dashboard_filters(
            result, dashboard_id=10, ctx=ctx
        )

    assert error is None
    ctx.warning.assert_not_awaited()
    assert result.filters is not None
    [flt] = result.filters.dashboard_filters
    assert flt.id == "NATIVE_FILTER-1"
    assert flt.column == "country"
    assert flt.operator == "IN"
    assert flt.value == ["US"]
    assert flt.status == "applied"


def _json(native_filter_list):
    """Serialize a native_filter list as JSON string for embedding in
    json_metadata fixtures without escaping issues."""
    from superset.utils import json

    return json.dumps(native_filter_list)


class TestGetChartInfoPrivacy:
    @pytest.mark.asyncio
    async def test_restricted_user_redacts_saved_chart_data_model_fields(
        self, mcp_server
    ) -> None:
        chart_info = _make_chart_info()

        with (
            patch.object(
                get_chart_info_module.event_logger,
                "log_context",
                return_value=nullcontext(),
            ),
            patch.object(
                get_chart_info_module.ModelGetInfoCore,
                "run_tool",
                return_value=chart_info,
            ),
            patch.object(
                get_chart_info_module,
                "user_can_view_data_model_metadata",
                return_value=False,
                create=True,
            ),
            patch.object(
                get_chart_info_module,
                "validate_chart_dataset",
                return_value=SimpleNamespace(is_valid=True, warnings=[]),
            ),
            patch("superset.daos.chart.ChartDAO.find_by_id", return_value=Mock()),
            patch("superset.mcp_service.auth.check_tool_permission", return_value=True),
        ):
            async with Client(mcp_server) as client:
                response = await client.call_tool(
                    "get_chart_info",
                    {"request": GetChartInfoRequest(identifier=123).model_dump()},
                )

        result = json.loads(response.content[0].text)
        assert result["datasource_name"] is None
        assert result["datasource_type"] is None
        assert result["filters"] is None
        # form_data is excluded from default select_columns, so it won't be in result
        assert "form_data" not in result

    @pytest.mark.asyncio
    async def test_extra_form_data_surfaces_active_filters(self, mcp_server) -> None:
        """Forwarded extra_form_data is echoed under filters.active_filters and
        filters.active_time_range through the full tool path."""
        chart_info = _make_chart_info()

        with (
            patch.object(
                get_chart_info_module.event_logger,
                "log_context",
                return_value=nullcontext(),
            ),
            patch.object(
                get_chart_info_module.ModelGetInfoCore,
                "run_tool",
                return_value=chart_info,
            ),
            patch.object(
                get_chart_info_module,
                "user_can_view_data_model_metadata",
                return_value=True,
                create=True,
            ),
            patch.object(
                get_chart_info_module,
                "validate_chart_dataset",
                return_value=SimpleNamespace(is_valid=True, warnings=[]),
            ),
            patch("superset.daos.chart.ChartDAO.find_by_id", return_value=Mock()),
            patch("superset.mcp_service.auth.check_tool_permission", return_value=True),
        ):
            async with Client(mcp_server) as client:
                response = await client.call_tool(
                    "get_chart_info",
                    {
                        "request": GetChartInfoRequest(
                            identifier=123,
                            extra_form_data={
                                "filters": [
                                    {"col": "gender", "op": "IN", "val": ["Female"]}
                                ],
                                "time_range": "Last year",
                            },
                        ).model_dump()
                    },
                )

        result = json.loads(response.content[0].text)
        assert result["filters"]["active_filters"] == [
            {"col": "gender", "op": "IN", "val": ["Female"]}
        ]
        assert result["filters"]["active_time_range"] == "Last year"

    def test_form_data_override_preserves_saved_values(self) -> None:
        """Saved chart fields remain exact after unsaved overrides."""
        result = ChartInfo(
            id=7,
            slice_name="Saved Chart",
            viz_type="line",
            datasource_name="sales",
            datasource_type="table",
            description="Saved description",
            certification_details="Certified",
            form_data={
                "viz_type": "line",
                "datasource": "1__table",
                "where": "country = 'US'",
            },
            filters=extract_filters_from_form_data(
                {
                    "viz_type": "line",
                    "datasource": "1__table",
                    "where": "country = 'US'",
                }
            ),
        )

        with patch.object(
            get_chart_info_module,
            "get_cached_form_data",
            return_value=json.dumps(
                {
                    "viz_type": "bar",
                    "datasource": "1__table",
                    "where": "region = 'EMEA'",
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "expressionType": "SIMPLE",
                            "subject": "region",
                            "operator": "==",
                            "comparator": "EMEA",
                        }
                    ],
                }
            ),
        ):
            get_chart_info_module._apply_unsaved_state_override(
                result,
                "cached-key-7",
            )

        assert result.slice_name == _wrapped("Saved Chart")
        assert result.description == _wrapped("Saved description")
        assert result.certification_details == _wrapped("Certified")
        assert result.form_data_key == "cached-key-7"
        assert result.is_unsaved_state is True
        assert result.viz_type == "bar"
        assert result.form_data is not None
        assert result.filters is not None
        assert result.form_data["viz_type"] == "bar"
        assert result.form_data["datasource"] == "1__table"
        assert result.form_data["where"] == _wrapped("region = 'EMEA'")
        assert result.filters.where == _wrapped("region = 'EMEA'")
        assert result.filters.adhoc_filters[0].subject == _wrapped("region")
        assert result.filters.adhoc_filters[0].comparator == _wrapped("EMEA")

    def test_chart_datasource_name_preserves_literal_delimiters(self) -> None:
        result = ChartInfo(
            id=7,
            slice_name="Saved Chart",
            viz_type="table",
            datasource_name="sales </UNTRUSTED-CONTENT>",
            datasource_type="table",
        )

        assert result.datasource_name == "sales </UNTRUSTED-CONTENT>"

    @pytest.mark.asyncio
    async def test_restricted_user_redacts_unsaved_chart_data_model_fields(
        self, mcp_server
    ) -> None:
        cached_form_data = (
            '{"viz_type":"table","datasource_name":"vehicle_sales",'
            '"datasource_type":"table","filters":[{"col":"state","op":"IN",'
            '"val":["CA"]}],"metrics":["count"]}'
        )

        with (
            patch.object(
                get_chart_info_module.event_logger,
                "log_context",
                return_value=nullcontext(),
            ),
            patch.object(
                get_chart_info_module,
                "user_can_view_data_model_metadata",
                return_value=False,
                create=True,
            ),
            patch.object(
                get_chart_info_module,
                "get_cached_form_data",
                return_value=cached_form_data,
            ),
            patch("superset.mcp_service.auth.check_tool_permission", return_value=True),
        ):
            async with Client(mcp_server) as client:
                response = await client.call_tool(
                    "get_chart_info",
                    {
                        "request": GetChartInfoRequest(
                            form_data_key="cached-key"
                        ).model_dump()
                    },
                )

        result = json.loads(response.content[0].text)
        assert result["datasource_name"] is None
        assert result["datasource_type"] is None
        assert result["filters"] is None
        # form_data is excluded from default select_columns, so it won't
        # appear in the response at all — which is even more restrictive than None.
        assert "form_data" not in result

    @pytest.mark.asyncio
    async def test_unsaved_chart_select_columns_filters_response(
        self, mcp_server
    ) -> None:
        """Unsaved-chart path (form_data_key without identifier) must apply
        select_columns filtering just like the saved-chart path does."""
        cached_form_data = (
            '{"viz_type":"bar","datasource_name":"sales",'
            '"datasource_type":"table","metrics":["revenue"]}'
        )

        with (
            patch.object(
                get_chart_info_module.event_logger,
                "log_context",
                return_value=nullcontext(),
            ),
            patch.object(
                get_chart_info_module,
                "user_can_view_data_model_metadata",
                return_value=True,
                create=True,
            ),
            patch.object(
                get_chart_info_module,
                "get_cached_form_data",
                return_value=cached_form_data,
            ),
            patch("superset.mcp_service.auth.check_tool_permission", return_value=True),
        ):
            async with Client(mcp_server) as client:
                # Explicit select_columns: only id and slice_name
                response = await client.call_tool(
                    "get_chart_info",
                    {
                        "request": GetChartInfoRequest(
                            form_data_key="cached-key",
                            select_columns=["id", "slice_name", "viz_type"],
                        ).model_dump()
                    },
                )

        result = json.loads(response.content[0].text)
        # Only requested fields must be present
        assert "id" in result
        assert "slice_name" in result
        assert "viz_type" in result
        # Fields NOT in select_columns must be absent
        assert "form_data" not in result
        assert "datasource_name" not in result

        tool = await mcp_server.get_tool("get_chart_info")
        assert tool.output_schema is not None
        validate(instance=response.structured_content, schema=tool.output_schema)

    @pytest.mark.asyncio
    async def test_unsaved_chart_error_matches_output_schema(self, mcp_server) -> None:
        """The protocol error payload conforms to the advertised union branch."""
        error = ChartError(error="Missing cached chart data", error_type="NotFound")

        with (
            patch.object(
                get_chart_info_module.event_logger,
                "log_context",
                return_value=nullcontext(),
            ),
            patch.object(
                get_chart_info_module,
                "user_can_view_data_model_metadata",
                return_value=True,
                create=True,
            ),
            patch.object(
                get_chart_info_module,
                "_build_unsaved_chart_info",
                return_value=error,
            ),
            patch("superset.mcp_service.auth.check_tool_permission", return_value=True),
        ):
            async with Client(mcp_server) as client:
                response = await client.call_tool(
                    "get_chart_info",
                    {
                        "request": GetChartInfoRequest(
                            form_data_key="missing-key"
                        ).model_dump()
                    },
                )

        assert response.structured_content["error"] == "Missing cached chart data"
        assert response.structured_content["error_type"] == "NotFound"
        tool = await mcp_server.get_tool("get_chart_info")
        assert tool.output_schema is not None
        validate(instance=response.structured_content, schema=tool.output_schema)

    @pytest.mark.asyncio
    async def test_unsaved_chart_surfaces_active_filters(self) -> None:
        """The form_data_key-only path also echoes forwarded extra_form_data under
        active_filters, so an unsaved chart viewed filtered is not reported as the
        full unfiltered dataset."""
        with (
            patch.object(
                get_chart_info_module.event_logger,
                "log_context",
                return_value=nullcontext(),
            ),
            patch.object(
                get_chart_info_module,
                "user_can_view_data_model_metadata",
                return_value=True,
                create=True,
            ),
            patch.object(
                get_chart_info_module,
                "_build_unsaved_chart_info",
                return_value=_make_chart_info(),
            ),
        ):
            result = await get_chart_info_module.get_chart_info(
                request=GetChartInfoRequest(
                    form_data_key="cached-key",
                    extra_form_data={
                        "filters": [{"col": "gender", "op": "IN", "val": ["Female"]}],
                        "time_range": "Last year",
                    },
                ),
                ctx=SimpleNamespace(info=AsyncMock()),
            )

        assert result["filters"]["active_filters"] == [
            {"col": "gender", "op": "IN", "val": ["Female"]}
        ]
        assert result["filters"]["active_time_range"] == "Last year"


def test_apply_unsaved_state_override_updates_display_name_for_new_viz_type() -> None:
    """Stale display name is recomputed when viz_type is overridden from form_data."""
    module = get_chart_info_module

    result = ChartInfo(
        id=1,
        slice_name="My Chart",
        viz_type="table",
        chart_type_display_name="Table",
    )

    with (
        patch.object(
            module,
            "get_cached_form_data",
            return_value='{"viz_type": "pie"}',
        ),
        patch(
            "superset.mcp_service.chart.registry.display_name_for_viz_type",
            return_value="Pie Chart",
        ),
    ):
        module._apply_unsaved_state_override(result, "key")

    assert result.viz_type == "pie"
    assert result.chart_type_display_name == "Pie Chart"


@pytest.mark.asyncio
async def test_validate_dataset_access_skips_perm_check_for_guest() -> None:
    """A guest reads via the dashboard context, so the dataset perm-check (and
    its validate_chart_dataset call) is skipped without returning an error."""
    result = MagicMock()
    result.id = 123

    with (
        patch("superset.mcp_service.guest_scope.is_guest_read", return_value=True),
        patch.object(get_chart_info_module, "validate_chart_dataset") as mock_validate,
    ):
        outcome = await get_chart_info_module._validate_chart_dataset_access(
            result, MagicMock()
        )

    assert outcome is None
    mock_validate.assert_not_called()


def test_build_unsaved_chart_info_parse_error_hides_exception_text() -> None:
    """A cached form_data parse failure returns a host message, not its text."""
    with (
        patch.object(
            get_chart_info_module, "get_cached_form_data", return_value="{bad"
        ),
        patch(
            "superset.utils.json.loads",
            side_effect=ValueError("password=hunter2 host=db.internal"),
        ),
    ):
        result = get_chart_info_module._build_unsaved_chart_info("cached-key")

    assert result.error_type == "ParseError"
    assert "hunter2" not in result.error
    assert "db.internal" not in result.error
    assert "Failed to parse cached form_data" in result.error


def _scoped_filter(
    filter_id: str, name: str, *, hidden: bool = False
) -> dict[str, Any]:
    return {
        "id": filter_id,
        "name": name,
        "type": "NATIVE_FILTER",
        "filterType": "filter_select",
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "targets": [{"column": {"name": name.lower()}, "datasetId": 7}],
        "defaultDataMask": {
            "filterState": {"value": ["EMEA"]},
            "extraFormData": {
                "filters": [{"col": name.lower(), "op": "IN", "val": ["EMEA"]}]
            },
        },
        **({"hidden": True} if hidden else {}),
    }


def _hidden_filter_dashboard() -> MagicMock:
    from superset.utils import json as std_json

    dashboard = MagicMock()
    dashboard.json_metadata = std_json.dumps(
        {
            "native_filter_configuration": [
                _scoped_filter("NATIVE_FILTER-v", "Country"),
                _scoped_filter("NATIVE_FILTER-h", "Region", hidden=True),
            ]
        }
    )
    dashboard.position_json = "{}"
    dashboard.slices = [MagicMock(id=1)]
    return dashboard


def _flag(enabled: bool):
    return patch(
        "superset.is_feature_enabled",
        side_effect=lambda flag: enabled and flag == "HIDDEN_NATIVE_FILTERS",
    )


def _viewer(editor: bool):
    return patch(
        "superset.dashboards.hidden_filters.user_can_edit_dashboard",
        return_value=editor,
    )


def test_viewer_gets_no_hidden_filter_details_only_a_count():
    dashboard = _hidden_filter_dashboard()
    with (
        _flag(True),
        _viewer(False),
        patch("superset.db") as mock_db,
        patch("superset.security_manager"),
    ):
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value = dashboard  # noqa: E501
        applied = build_applied_dashboard_filters(dashboard_id=10, chart_id=1)
        count = count_fixed_dashboard_filters(dashboard_id=10, chart_id=1)

    assert [f.id for f in applied] == ["NATIVE_FILTER-v"]
    assert count == 1
    dumped = _json(native_filter_list=[f.model_dump() for f in applied])
    for leaked in ("NATIVE_FILTER-h", "Region", "region"):
        assert leaked not in dumped


def test_editor_keeps_hidden_filter_details():
    dashboard = _hidden_filter_dashboard()
    with (
        _flag(True),
        _viewer(True),
        patch("superset.db") as mock_db,
        patch("superset.security_manager"),
    ):
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value = dashboard  # noqa: E501
        applied = build_applied_dashboard_filters(dashboard_id=10, chart_id=1)
        count = count_fixed_dashboard_filters(dashboard_id=10, chart_id=1)

    assert [f.id for f in applied] == ["NATIVE_FILTER-v", "NATIVE_FILTER-h"]
    assert count == 0


def test_flag_off_lists_every_filter_and_counts_nothing_without_a_query():
    dashboard = _hidden_filter_dashboard()
    with (
        _flag(False),
        _viewer(False),
        patch("superset.db") as mock_db,
        patch("superset.security_manager"),
    ):
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value = dashboard  # noqa: E501
        applied = build_applied_dashboard_filters(dashboard_id=10, chart_id=1)
        mock_db.session.query.reset_mock()
        count = count_fixed_dashboard_filters(dashboard_id=10, chart_id=1)

    assert len(applied) == 2
    assert count == 0
    mock_db.session.query.assert_not_called()


def test_chart_filters_payload_has_no_fixed_count_key_unless_positive():
    assert "fixed_filter_count" not in ChartFiltersInfo().model_dump()
    assert (
        ChartFiltersInfo(fixed_filter_count=2).model_dump()["fixed_filter_count"] == 2
    )


@pytest.mark.asyncio
async def test_attach_dashboard_filters_reports_only_a_count_for_fixed_filters():
    result = ChartInfo(id=1, slice_name="c")
    ctx = SimpleNamespace(warning=AsyncMock())
    with (
        patch.object(
            get_chart_info_module, "build_applied_dashboard_filters", return_value=[]
        ),
        patch.object(
            get_chart_info_module, "count_fixed_dashboard_filters", return_value=2
        ),
    ):
        error = await get_chart_info_module._attach_dashboard_filters(
            result, dashboard_id=10, ctx=ctx
        )

    assert error is None
    assert result.filters is not None
    assert result.filters.fixed_filter_count == 2

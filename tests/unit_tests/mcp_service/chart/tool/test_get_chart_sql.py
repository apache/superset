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
Unit tests for get_chart_sql MCP tool
"""

import importlib
from typing import Any, TYPE_CHECKING
from unittest.mock import AsyncMock, Mock, patch

import pytest
from flask_babel import lazy_gettext
from flask_babel.speaklater import LazyString

from tests.unit_tests.mcp_service.conftest import regular_user

if TYPE_CHECKING:
    from fastmcp import FastMCP
    from fastmcp.client.client import CallToolResult

from superset.commands.exceptions import CommandException
from superset.mcp_service.auth import CLASS_PERMISSION_ATTR, METHOD_PERMISSION_ATTR
from superset.mcp_service.chart.query_result import (
    MAX_QUERY_RESULTS,
)
from superset.mcp_service.chart.schemas import (
    ChartError,
    ChartSql,
    GetChartSqlRequest,
)
from superset.mcp_service.chart.tool.get_chart_sql import (
    _build_query_context_from_form_data,
    _extract_sql_from_result,
    _extract_x_axis_col,
    _find_chart_by_identifier,
    _resolve_datasource_name,
    _resolve_effective_form_data,
    _resolve_groupby,
    _resolve_metrics,
    _resolve_metrics_and_groupby,
    get_chart_sql,
)

_get_chart_sql_mod = importlib.import_module(
    "superset.mcp_service.chart.tool.get_chart_sql"
)
_query_result_mod = importlib.import_module("superset.mcp_service.chart.query_result")


def _can_access_with_view_query(granted: bool) -> Any:
    """Wrap ``security_manager.can_access`` so "can view query on Dashboard"
    resolves to ``granted`` and every other check keeps its real answer."""
    from superset import security_manager

    original = security_manager.can_access

    def can_access(permission_name: str, view_name: str) -> bool:
        if (permission_name, view_name) == ("can_view_query", "Dashboard"):
            return granted
        return original(permission_name, view_name)

    return patch.object(security_manager, "can_access", side_effect=can_access)


@pytest.fixture(autouse=True)
def _grant_can_view_query():
    """Most tests here exercise SQL generation for a caller who may see it."""
    with _can_access_with_view_query(True):
        yield


def _base_axis(column: str) -> dict[str, object]:
    return {
        "columnType": "BASE_AXIS",
        "sqlExpression": column,
        "label": column,
        "expressionType": "SQL",
        "isColumnReference": True,
    }


def test_get_chart_sql_requires_sql_lab_execute_permission():
    """Rendered SQL should not be exposed through basic chart read permission."""
    assert getattr(get_chart_sql, CLASS_PERMISSION_ATTR) == "SQLLab"
    assert getattr(get_chart_sql, METHOD_PERMISSION_ATTR) == "execute_sql_query"


class TestGetChartSqlRequestSchema:
    """Tests for GetChartSqlRequest schema validation."""

    def test_valid_request_with_identifier(self):
        """Test creating request with a numeric identifier."""
        request = GetChartSqlRequest(identifier=123)
        assert request.identifier == 123
        assert request.form_data_key is None

    def test_valid_request_with_uuid_identifier(self):
        """Test creating request with a UUID string identifier."""
        request = GetChartSqlRequest(identifier="abc-def-123")
        assert request.identifier == "abc-def-123"
        assert request.form_data_key is None

    def test_valid_request_with_form_data_key_only(self):
        """Test creating request with form_data_key only (unsaved chart)."""
        request = GetChartSqlRequest(form_data_key="some-key")
        assert request.identifier is None
        assert request.form_data_key == "some-key"

    def test_valid_request_with_both(self):
        """Test creating request with both identifier and form_data_key."""
        request = GetChartSqlRequest(identifier=42, form_data_key="some-key")
        assert request.identifier == 42
        assert request.form_data_key == "some-key"

    def test_invalid_request_neither_provided(self):
        """Test request fails when neither identifier nor key given."""
        with pytest.raises(ValueError, match="At least one of"):
            GetChartSqlRequest()

    def test_extra_form_data_defaults_to_none(self):
        """extra_form_data is optional and defaults to None."""
        request = GetChartSqlRequest(identifier=123)
        assert request.extra_form_data is None

    def test_extra_form_data_is_accepted(self):
        """extra_form_data is a real field, not silently dropped.

        Regression test: previously GetChartSqlRequest had no extra_form_data
        field at all, so callers passing filters got no error and no effect —
        get_chart_sql always rendered the chart's unfiltered baseline SQL.
        """
        request = GetChartSqlRequest(
            identifier=123,
            extra_form_data={"filters": [{"col": "country", "op": "==", "val": "USA"}]},
        )
        assert request.extra_form_data == {
            "filters": [{"col": "country", "op": "==", "val": "USA"}]
        }


class TestExtractSqlFromResult:
    """Tests for the _extract_sql_from_result helper."""

    def test_successful_sql_extraction(self):
        """Test extracting SQL from a normal result."""
        result = {
            "queries": [
                {
                    "query": "SELECT * FROM my_table WHERE x > 1",
                    "language": "sql",
                }
            ]
        }
        output = _extract_sql_from_result(
            result,
            chart_id=10,
            chart_name="Sales Chart",
            datasource_name="my_table",
        )
        assert isinstance(output, ChartSql)
        assert output.sql == ("SELECT * FROM my_table WHERE x > 1")
        assert output.language == "sql"
        assert output.chart_id == 10
        assert output.chart_name == ("Sales Chart")
        assert output.datasource_name == ("my_table")
        assert output.error is None

    def test_sql_over_source_cell_cap_is_bounded_only_by_response_budget(self):
        sql = "SELECT '" + "x" * (70 * 1024) + "'"

        output = _extract_sql_from_result(
            {"queries": [{"query": sql, "language": "sql"}]},
            chart_id=10,
            chart_name="Large SQL",
            datasource_name="virtual_dataset",
        )

        assert isinstance(output, ChartSql)
        assert output.sql == sql
        assert len(output.model_dump_json().encode()) < 16 * 1024 * 1024

    def test_successful_sql_extraction_preserves_datasource_name(self):
        """Chart SQL preserves datasource names as domain values."""
        result = {
            "queries": [
                {
                    "query": "SELECT * FROM orders",
                    "language": "sql",
                    "error": "Missing optional predicate",
                }
            ]
        }

        output = _extract_sql_from_result(
            result,
            chart_id=10,
            chart_name="Orders",
            datasource_name="analytics.orders",
        )

        assert isinstance(output, ChartSql)
        assert output.datasource_name == ("analytics.orders")
        assert output.error == ("Query 1: Missing optional predicate")

    def test_empty_queries_returns_error(self):
        """Test that empty query results return a ChartError."""
        result = {"queries": []}
        output = _extract_sql_from_result(
            result, chart_id=1, chart_name="Test", datasource_name="ds"
        )
        assert isinstance(output, ChartError)
        assert output.error_type == "EmptyQuery"

    def test_missing_queries_key_returns_error(self):
        """Test that missing 'queries' key returns a ChartError."""
        result = {}
        output = _extract_sql_from_result(
            result, chart_id=1, chart_name="Test", datasource_name="ds"
        )
        assert isinstance(output, ChartError)
        assert output.error_type == "EmptyQuery"

    def test_no_sql_with_error_returns_chart_error(self):
        """Test that empty sql with an error message returns ChartError."""
        result = {
            "queries": [
                {
                    "query": "",
                    "language": "sql",
                    "error": "Unknown column 'foo'",
                }
            ]
        }
        output = _extract_sql_from_result(
            result, chart_id=5, chart_name="Bad Chart", datasource_name="ds"
        )
        assert isinstance(output, ChartError)
        assert output.error_type == "QueryGenerationFailed"
        assert "Unknown column" in output.error

    def test_sql_with_error_returns_chart_sql(self):
        """Test that partial SQL with a non-fatal error returns ChartSql with error."""
        result = {
            "queries": [
                {
                    "query": "SELECT col1 FROM tbl",
                    "language": "sql",
                    "error": "Warning: column col2 not found",
                }
            ]
        }
        output = _extract_sql_from_result(
            result, chart_id=7, chart_name="Partial", datasource_name="tbl"
        )
        assert isinstance(output, ChartSql)
        assert output.sql == ("SELECT col1 FROM tbl")
        assert output.error is not None

    def test_null_chart_metadata(self):
        """Test extraction when chart metadata is None."""
        result = {"queries": [{"query": "SELECT 1", "language": "sql"}]}
        output = _extract_sql_from_result(
            result, chart_id=None, chart_name=None, datasource_name=None
        )
        assert isinstance(output, ChartSql)
        assert output.chart_id is None
        assert output.chart_name is None
        assert output.datasource_name is None


@pytest.mark.parametrize("container", [dict, list])
def test_extract_sql_rejects_hostile_top_level_containers_without_hooks(
    container: type[dict[str, object]] | type[list[object]],
) -> None:
    class HostileDict(dict[str, object]):
        def get(self, key, default=None):
            raise AssertionError("hostile mapping access executed")

        def __iter__(self):
            raise AssertionError("hostile mapping iteration executed")

    class HostileList(list[object]):
        def __getitem__(self, key):
            raise AssertionError("hostile list access executed")

        def __iter__(self):
            raise AssertionError("hostile list iteration executed")

    value = HostileDict(queries=[]) if container is dict else HostileList()

    output = _extract_sql_from_result(value, 1, "chart", "dataset")

    assert isinstance(output, ChartError)
    assert output.error_type == "MalformedQueryResult"


def test_extract_sql_rejects_every_malformed_query_entry_without_hooks() -> None:
    class HostileQuery(dict[str, object]):
        def get(self, key, default=None):
            raise AssertionError("hostile query access executed")

    class HostileString(str):
        def __str__(self) -> str:
            raise AssertionError("hostile string conversion executed")

    class HostileError:
        def __str__(self) -> str:
            raise AssertionError("hostile error conversion executed")

    for query in (
        HostileQuery(query="SELECT 1"),
        {"query": HostileString("SELECT 1")},
        {"query": "", "error": HostileError()},
        7,
    ):
        output = _extract_sql_from_result({"queries": [query]}, 1, "chart", "dataset")
        assert isinstance(output, ChartError)
        assert output.error_type == "MalformedQueryResult"


def test_extract_sql_enforces_query_count_and_aggregate_source_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    test_limit = 4 * 1024
    monkeypatch.setattr(_get_chart_sql_mod, "MAX_QUERY_RESULT_VALUE_BYTES", test_limit)
    too_many = _extract_sql_from_result(
        {"queries": [{} for _ in range(MAX_QUERY_RESULTS + 1)]},
        1,
        "chart",
        "dataset",
    )
    oversized = _extract_sql_from_result(
        {
            "queries": [
                {"query": "x" * (test_limit // 2 + 1)},
                {"query": "y" * (test_limit // 2 + 1)},
            ]
        },
        1,
        "chart",
        "dataset",
    )

    assert isinstance(too_many, ChartError)
    assert too_many.error_type == "MalformedQueryResult"
    assert isinstance(oversized, ChartError)
    assert oversized.error_type == "MalformedQueryResult"


@pytest.mark.parametrize(
    ("extra_bytes", "expected_error_type"),
    [(0, "InvalidQueryResult"), (1, "MalformedQueryResult")],
    ids=["exact-16-mib", "16-mib-plus-one"],
)
def test_error_only_sql_result_is_bounded_at_exact_source_limit(
    monkeypatch: pytest.MonkeyPatch,
    extra_bytes: int,
    expected_error_type: str,
) -> None:
    """A source-sized error cannot double into an oversized final response."""
    test_limit = 4 * 1024
    monkeypatch.setattr(_get_chart_sql_mod, "MAX_QUERY_RESULT_VALUE_BYTES", test_limit)
    monkeypatch.setattr(
        "superset.mcp_service.chart.query_result.MAX_QUERY_RESULT_VALUE_BYTES",
        test_limit,
    )
    output = _extract_sql_from_result(
        {
            "queries": [
                {
                    "query": "",
                    "error": "x" * (test_limit + extra_bytes),
                }
            ]
        },
        1,
        "chart",
        "dataset",
    )

    assert isinstance(output, ChartError)
    assert output.error_type == expected_error_type
    assert len(output.model_dump_json().encode()) <= test_limit


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "oversized",
    [False, True],
    ids=["realistic", "hostile-oversized"],
)
async def test_get_chart_sql_preflights_every_returned_chart_error_once(
    monkeypatch: pytest.MonkeyPatch,
    oversized: bool,
) -> None:
    """The public finalizer bounds ChartError without recursively preflighting."""
    from fastmcp import Client

    from superset.mcp_service.app import mcp

    test_limit = 4 * 1024
    monkeypatch.setattr(
        "superset.mcp_service.chart.query_result.MAX_QUERY_RESULT_VALUE_BYTES",
        test_limit,
    )
    handler_result = ChartError(
        error="x" * test_limit if oversized else "warehouse parser rejected query",
        error_type="QueryError",
    )
    original_preflight = _get_chart_sql_mod.response_json_failure
    with (
        patch(
            "superset.mcp_service.auth.get_user_from_request",
            return_value=Mock(id=1, username="admin", roles=[], groups=[]),
        ),
        patch.object(
            _get_chart_sql_mod,
            "_handle_chart_sql_request",
            AsyncMock(return_value=handler_result),
        ),
        patch.object(
            _get_chart_sql_mod,
            "response_json_failure",
            wraps=original_preflight,
        ) as preflight,
    ):
        async with Client(mcp) as client:
            result = await client.call_tool(
                "get_chart_sql", {"request": {"identifier": 1}}
            )

    assert preflight.call_count == 1
    output = result.structured_content.get("result", result.structured_content)
    assert len(str(output).encode()) <= test_limit
    if len(handler_result.model_dump_json().encode()) > test_limit:
        assert output["error_type"] == "InvalidQueryResult"
    else:
        assert output["error_type"] == handler_result.error_type
        assert output["error"] == handler_result.error


def test_extract_sql_accepts_multi_query_and_near_response_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    test_limit = 4 * 1024
    monkeypatch.setattr(_get_chart_sql_mod, "MAX_QUERY_RESULT_VALUE_BYTES", test_limit)
    multi = _extract_sql_from_result(
        {
            "queries": [
                {"query": "SELECT 1", "language": "sql"},
                {"query": "SELECT 2", "language": "sql"},
            ]
        },
        1,
        "chart",
        "dataset",
    )
    boundary_sql = "x" * (test_limit - 512)
    boundary = _extract_sql_from_result(
        {"queries": [{"query": boundary_sql, "language": "sql"}]},
        1,
        "chart",
        "dataset",
    )

    assert isinstance(multi, ChartSql)
    assert multi.sql == "-- Query 1\nSELECT 1\n\n-- Query 2\nSELECT 2"
    assert isinstance(boundary, ChartSql)
    assert boundary.sql == boundary_sql


@pytest.mark.asyncio
async def test_get_chart_sql_maps_hostile_exception_without_string_hook() -> None:
    from fastmcp import Client

    from superset.mcp_service.app import mcp

    class HostileValueError(ValueError):
        def __str__(self) -> str:
            raise AssertionError("hostile exception conversion executed")

    with (
        patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user,
        patch.object(
            _get_chart_sql_mod,
            "_handle_chart_sql_request",
            side_effect=HostileValueError("bounded failure"),
        ),
    ):
        mock_get_user.return_value = Mock(id=1, username="admin")
        async with Client(mcp) as client:
            result = await client.call_tool(
                "get_chart_sql", {"request": {"identifier": 1}}
            )

    data = result.structured_content.get("result", result.structured_content)
    assert data["error_type"] == "QueryGenerationFailed"
    assert "bounded failure" not in data["error"]
    assert "Failed to generate chart SQL" in data["error"]


class TestFindChartByIdentifier:
    """Tests for the _find_chart_by_identifier helper."""

    @patch("superset.daos.chart.ChartDAO.find_by_id")
    def test_find_by_numeric_id(self, mock_find):
        """Test finding chart by numeric ID."""
        mock_chart = Mock()
        mock_find.return_value = mock_chart

        result = _find_chart_by_identifier(42)

        mock_find.assert_called_once_with(42)
        assert result == mock_chart

    @patch("superset.daos.chart.ChartDAO.find_by_id")
    def test_find_by_digit_string(self, mock_find):
        """Test finding chart by digit string (treated as numeric ID)."""
        mock_chart = Mock()
        mock_find.return_value = mock_chart

        result = _find_chart_by_identifier("123")

        mock_find.assert_called_once_with(123)
        assert result == mock_chart

    @patch("superset.daos.chart.ChartDAO.find_by_id")
    def test_find_by_uuid_string(self, mock_find):
        """Test finding chart by UUID string."""
        mock_chart = Mock()
        mock_find.return_value = mock_chart

        result = _find_chart_by_identifier("abc-123-def")

        mock_find.assert_called_once_with("abc-123-def", id_column="uuid")
        assert result == mock_chart

    @patch("superset.daos.chart.ChartDAO.find_by_id")
    def test_not_found_returns_none(self, mock_find):
        """Test that None is returned when chart is not found."""
        mock_find.return_value = None

        result = _find_chart_by_identifier(999)

        assert result is None


class TestResolveEffectiveFormData:
    """Tests for the _resolve_effective_form_data helper."""

    def test_returns_saved_params_when_no_form_data_key(self):
        """Test that saved chart params are returned when no form_data_key."""
        mock_chart = Mock()
        mock_chart.params = '{"metrics": ["count"], "viz_type": "table"}'

        form_data, using_unsaved = _resolve_effective_form_data(
            mock_chart, form_data_key=None
        )

        assert form_data == {"metrics": ["count"], "viz_type": "table"}
        assert using_unsaved is False

    def test_returns_empty_dict_when_no_params(self):
        """Test that empty dict is returned when chart has no params."""
        mock_chart = Mock()
        mock_chart.params = None

        form_data, using_unsaved = _resolve_effective_form_data(
            mock_chart, form_data_key=None
        )

        assert form_data == {}
        assert using_unsaved is False

    def test_returns_empty_dict_for_invalid_json_params(self):
        """Test that invalid JSON in params returns empty dict."""
        mock_chart = Mock()
        mock_chart.params = "not-valid-json"

        form_data, using_unsaved = _resolve_effective_form_data(
            mock_chart, form_data_key=None
        )

        assert form_data == {}
        assert using_unsaved is False

    @patch.object(_get_chart_sql_mod, "_get_cached_form_data")
    def test_returns_cached_form_data_when_key_provided(self, mock_get_cached):
        """Test that cached form_data is used when form_data_key is provided."""
        mock_get_cached.return_value = '{"metrics": ["sum_sales"], "unsaved": true}'
        mock_chart = Mock()
        mock_chart.params = '{"metrics": ["count"]}'

        form_data, using_unsaved = _resolve_effective_form_data(
            mock_chart, form_data_key="test-key-123"
        )

        assert form_data == {"metrics": ["sum_sales"], "unsaved": True}
        assert using_unsaved is True

    @patch.object(_get_chart_sql_mod, "_get_cached_form_data")
    def test_falls_back_to_saved_when_cache_miss(self, mock_get_cached):
        """Test fallback to saved params when cache returns nothing."""
        mock_get_cached.return_value = None
        mock_chart = Mock()
        mock_chart.params = '{"metrics": ["count"]}'

        form_data, using_unsaved = _resolve_effective_form_data(
            mock_chart, form_data_key="expired-key"
        )

        assert form_data == {"metrics": ["count"]}
        assert using_unsaved is False


class TestResolveMetricsAndGroupby:
    """Tests for metric/groupby resolution helpers."""

    def test_bubble_chart_extracts_x_y_size(self):
        """Bubble charts store measures in x, y, size fields."""
        form_data = {
            "viz_type": "bubble",
            "x": "col_x",
            "y": "col_y",
            "size": "col_size",
        }
        metrics = _resolve_metrics(form_data, "bubble")
        assert metrics == ["col_x", "col_y", "col_size"]

    def test_bubble_chart_via_resolve_metrics_and_groupby(self):
        """Integration: _resolve_metrics_and_groupby handles bubble type."""
        form_data = {
            "viz_type": "bubble",
            "x": "metric_a",
            "y": "metric_b",
            "size": "metric_c",
            "groupby": ["dim1"],
        }
        metrics, groupby = _resolve_metrics_and_groupby(form_data, chart=None)
        assert metrics == ["metric_a", "metric_b", "metric_c"]
        assert groupby == ["dim1"]

    def test_bubble_chart_missing_fields(self):
        """Bubble charts with missing x/y/size fields produce partial metrics."""
        form_data = {"viz_type": "bubble", "x": "only_x"}
        metrics = _resolve_metrics(form_data, "bubble")
        assert metrics == ["only_x"]

    def test_string_groupby_normalised_to_list(self):
        """A scalar string groupby must become a single-item list, not chars."""
        groupby = _resolve_groupby({"groupby": "country"})
        assert groupby == ["country"]

    def test_list_groupby_unchanged(self):
        """A list groupby should pass through normally."""
        groupby = _resolve_groupby({"groupby": ["col_a", "col_b"]})
        assert groupby == ["col_a", "col_b"]

    def test_empty_groupby_falls_back_to_entity_series(self):
        """Missing groupby falls back to entity/series/columns."""
        form_data = {"entity": "country", "series": "year"}
        groupby = _resolve_groupby(form_data)
        assert groupby == ["country", "year"]

    def test_empty_groupby_falls_back_to_columns(self):
        """Missing groupby falls back to columns list."""
        form_data = {"columns": ["a", "b"]}
        groupby = _resolve_groupby(form_data)
        assert groupby == ["a", "b"]


class TestBuildQueryContextFromFormData:
    """Regression tests for fallback query context construction.

    Verifies that temporal fields, adhoc_filters, and legacy filters from
    form_data are passed through to QueryContextFactory (not dropped).
    """

    @patch("superset.common.query_context_factory.QueryContextFactory")
    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_temporal_fields_passed_to_factory(self, mock_get_ds, mock_factory_cls):
        """time_range, adhoc_filters from form_data are processed and
        forwarded to the factory — not dropped."""
        mock_ds = Mock()
        mock_ds.database.db_engine_spec.engine = "postgresql"
        mock_get_ds.return_value = mock_ds

        mock_factory = Mock()
        mock_factory.create.return_value = Mock()
        mock_factory_cls.return_value = mock_factory

        form_data = {
            "datasource_id": 1,
            "datasource_type": "table",
            "metrics": ["count"],
            "groupby": ["country"],
            "time_range": "Last 7 days",
            "granularity_sqla": "created_at",
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    "subject": "status",
                    "operator": "==",
                    "comparator": "active",
                }
            ],
            "where": "region = 'US'",
            "having": "count > 10",
            "filters": [{"col": "city", "op": "==", "val": "NYC"}],
        }

        with patch(
            "superset.common.chart_data.ChartDataResultType"
        ) as mock_result_type:
            mock_result_type.QUERY = "QUERY"
            _build_query_context_from_form_data(form_data, chart=None)

        call_kwargs = mock_factory.create.call_args[1]
        assert call_kwargs["form_data"] is form_data
        assert call_kwargs["form_data"]["time_range"] == "Last 7 days"
        assert call_kwargs["form_data"]["granularity_sqla"] == "created_at"

        # adhoc_filters are preprocessed by split_adhoc_filters_into_base_filters
        # into form_data["filters"]/["where"]/["having"], then included
        # in the query dict as concrete filter clauses.
        queries = call_kwargs["queries"]
        assert len(queries) == 1
        assert queries[0]["time_range"] == "Last 7 days"
        assert "adhoc_filters" not in queries[0]
        # The simple adhoc WHERE filter (status == active) should be
        # merged into filters by split_adhoc_filters_into_base_filters.
        filters = queries[0].get("filters", [])
        assert {"col": "status", "op": "==", "val": "active"} in filters

    @patch("superset.common.query_context_factory.QueryContextFactory")
    def test_metrics_and_groupby_in_queries(self, mock_factory_cls):
        """Resolved metrics and groupby are passed in queries parameter."""
        mock_factory = Mock()
        mock_factory.create.return_value = Mock()
        mock_factory_cls.return_value = mock_factory

        form_data = {
            "datasource_id": 1,
            "datasource_type": "table",
            "metrics": ["sum_revenue"],
            "groupby": ["product"],
        }

        with patch(
            "superset.common.chart_data.ChartDataResultType"
        ) as mock_result_type:
            mock_result_type.QUERY = "QUERY"
            _build_query_context_from_form_data(form_data, chart=None)

        call_kwargs = mock_factory.create.call_args[1]
        queries = call_kwargs["queries"]
        assert len(queries) == 1
        assert queries[0]["metrics"] == ["sum_revenue"]
        assert queries[0]["columns"] == ["product"]

    @patch("superset.common.query_context_factory.QueryContextFactory")
    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_extra_form_data_merged_into_query(self, mock_get_ds, mock_factory_cls):
        """extra_form_data (e.g. dashboard-style filters) reaches the rendered
        query, not just chart.params.

        Regression test: _build_query_context_from_form_data previously never
        forwarded its caller's extra_form_data to build_query_context_from_form_data,
        so get_chart_sql could not preview SQL with request-supplied filters applied.
        """
        mock_ds = Mock()
        mock_ds.database.db_engine_spec.engine = "postgresql"
        mock_get_ds.return_value = mock_ds

        mock_factory = Mock()
        mock_factory.create.return_value = Mock()
        mock_factory_cls.return_value = mock_factory

        form_data = {
            "datasource_id": 1,
            "datasource_type": "table",
            "metrics": ["count"],
            "groupby": ["country"],
        }
        extra_form_data = {"filters": [{"col": "country", "op": "==", "val": "USA"}]}

        with patch(
            "superset.common.chart_data.ChartDataResultType"
        ) as mock_result_type:
            mock_result_type.QUERY = "QUERY"
            _build_query_context_from_form_data(
                form_data, chart=None, extra_form_data=extra_form_data
            )

        call_kwargs = mock_factory.create.call_args[1]
        queries = call_kwargs["queries"]
        assert len(queries) == 1
        filters = queries[0].get("filters", [])
        assert {"col": "country", "op": "==", "val": "USA", "isExtra": True} in filters


class TestExtractXAxisCol:
    """Tests for the _extract_x_axis_col helper."""

    def test_string_x_axis(self):
        """Plain string x_axis returns the string directly."""
        assert _extract_x_axis_col({"x_axis": "order_date"}) == "order_date"

    def test_dict_x_axis(self):
        """Adhoc column dict x_axis returns column_name."""
        assert (
            _extract_x_axis_col(
                {
                    "x_axis": {
                        "column_name": "ds",
                        "label": "ds",
                        "expressionType": "SIMPLE",
                    }
                }
            )
            == "ds"
        )

    def test_missing_x_axis_returns_none(self):
        """Missing x_axis key returns None."""
        assert _extract_x_axis_col({}) is None

    def test_none_x_axis_returns_none(self):
        """Explicit None x_axis returns None."""
        assert _extract_x_axis_col({"x_axis": None}) is None

    def test_empty_string_x_axis_returns_none(self):
        """Empty string x_axis returns None."""
        assert _extract_x_axis_col({"x_axis": ""}) is None

    def test_dict_missing_column_name_returns_none(self):
        """Adhoc column dict without column_name returns None."""
        assert _extract_x_axis_col({"x_axis": {"label": "ds"}}) is None

    def test_sql_expression_x_axis_returns_none(self):
        """SQL expression adhoc columns have no column_name; returns None."""
        assert (
            _extract_x_axis_col(
                {
                    "x_axis": {
                        "expressionType": "SQL",
                        "sqlExpression": "DATE_TRUNC('day', created_at)",
                        "label": "day",
                    }
                }
            )
            is None
        )


class TestBuildQueryContextTimeseriesAndMixed:
    """Regression tests for x_axis and mixed_timeseries query-context fixes.

    Guards against two bugs: x_axis column dropped for echarts_timeseries_*
    charts, and only one query rendered for mixed_timeseries charts.
    """

    @patch("superset.common.query_context_factory.QueryContextFactory")
    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_echarts_timeseries_x_axis_included_in_columns(
        self, mock_get_ds, mock_factory_cls
    ):
        """x_axis column is prepended to query columns for echarts_timeseries charts."""
        mock_ds = Mock()
        mock_ds.database.db_engine_spec.engine = "postgresql"
        mock_get_ds.return_value = mock_ds

        mock_factory = Mock()
        mock_factory.create.return_value = Mock()
        mock_factory_cls.return_value = mock_factory

        form_data = {
            "datasource_id": 1,
            "datasource_type": "table",
            "viz_type": "echarts_timeseries_line",
            "x_axis": "ds",
            "metrics": ["sum__sales"],
            "groupby": ["region"],
        }

        with patch("superset.common.chart_data.ChartDataResultType") as mock_rt:
            mock_rt.QUERY = "QUERY"
            _build_query_context_from_form_data(form_data, chart=None)

        queries = mock_factory.create.call_args[1]["queries"]
        assert len(queries) == 1
        assert queries[0]["columns"][0] == _base_axis("ds")
        assert "region" in queries[0]["columns"]

    @patch("superset.common.query_context_factory.QueryContextFactory")
    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_echarts_timeseries_dict_x_axis_included_in_columns(
        self, mock_get_ds, mock_factory_cls
    ):
        """Adhoc-column x_axis dict is resolved and prepended for echarts_timeseries."""
        mock_ds = Mock()
        mock_ds.database.db_engine_spec.engine = "postgresql"
        mock_get_ds.return_value = mock_ds

        mock_factory = Mock()
        mock_factory.create.return_value = Mock()
        mock_factory_cls.return_value = mock_factory

        form_data = {
            "datasource_id": 1,
            "datasource_type": "table",
            "viz_type": "echarts_timeseries_bar",
            "x_axis": {"column_name": "order_date", "expressionType": "SIMPLE"},
            "metrics": ["count"],
            "groupby": [],
        }

        with patch("superset.common.chart_data.ChartDataResultType") as mock_rt:
            mock_rt.QUERY = "QUERY"
            _build_query_context_from_form_data(form_data, chart=None)

        queries = mock_factory.create.call_args[1]["queries"]
        assert queries[0]["columns"][0]["sqlExpression"] == "order_date"
        assert queries[0]["columns"][0]["isColumnReference"] is True

    @patch("superset.common.query_context_factory.QueryContextFactory")
    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_echarts_timeseries_x_axis_not_duplicated_if_already_in_groupby(
        self, mock_get_ds, mock_factory_cls
    ):
        """x_axis is not duplicated if it is already in groupby."""
        mock_ds = Mock()
        mock_ds.database.db_engine_spec.engine = "postgresql"
        mock_get_ds.return_value = mock_ds

        mock_factory = Mock()
        mock_factory.create.return_value = Mock()
        mock_factory_cls.return_value = mock_factory

        form_data = {
            "datasource_id": 1,
            "datasource_type": "table",
            "viz_type": "echarts_timeseries_line",
            "x_axis": "ds",
            "metrics": ["count"],
            "groupby": ["ds"],  # already present
        }

        with patch("superset.common.chart_data.ChartDataResultType") as mock_rt:
            mock_rt.QUERY = "QUERY"
            _build_query_context_from_form_data(form_data, chart=None)

        queries = mock_factory.create.call_args[1]["queries"]
        assert queries[0]["columns"] == [_base_axis("ds")]

    @patch("superset.common.query_context_factory.QueryContextFactory")
    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_non_timeseries_x_axis_not_added(self, mock_get_ds, mock_factory_cls):
        """x_axis is not added for non-timeseries chart types (e.g. table)."""
        mock_ds = Mock()
        mock_ds.database.db_engine_spec.engine = "postgresql"
        mock_get_ds.return_value = mock_ds

        mock_factory = Mock()
        mock_factory.create.return_value = Mock()
        mock_factory_cls.return_value = mock_factory

        form_data = {
            "datasource_id": 1,
            "datasource_type": "table",
            "viz_type": "table",
            "x_axis": "ds",
            "metrics": ["count"],
            "groupby": ["region"],
        }

        with patch("superset.common.chart_data.ChartDataResultType") as mock_rt:
            mock_rt.QUERY = "QUERY"
            _build_query_context_from_form_data(form_data, chart=None)

        queries = mock_factory.create.call_args[1]["queries"]
        assert "ds" not in queries[0]["columns"]

    @patch("superset.common.query_context_factory.QueryContextFactory")
    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_mixed_timeseries_produces_two_queries(self, mock_get_ds, mock_factory_cls):
        """mixed_timeseries builds two query dicts — one per series layer."""
        mock_ds = Mock()
        mock_ds.database.db_engine_spec.engine = "postgresql"
        mock_get_ds.return_value = mock_ds

        mock_factory = Mock()
        mock_factory.create.return_value = Mock()
        mock_factory_cls.return_value = mock_factory

        form_data = {
            "datasource_id": 1,
            "datasource_type": "table",
            "viz_type": "mixed_timeseries",
            "x_axis": "ds",
            "metrics": ["sum__revenue"],
            "groupby": ["country"],
            "metrics_b": ["count"],
            "groupby_b": ["channel"],
            "time_range": "Last 30 days",
        }

        with patch("superset.common.chart_data.ChartDataResultType") as mock_rt:
            mock_rt.QUERY = "QUERY"
            _build_query_context_from_form_data(form_data, chart=None)

        queries = mock_factory.create.call_args[1]["queries"]
        assert len(queries) == 2

        # Primary query
        assert _base_axis("ds") in queries[0]["columns"]
        assert "country" in queries[0]["columns"]
        assert queries[0]["metrics"] == ["sum__revenue"]
        assert queries[0]["time_range"] == "Last 30 days"

        # Secondary query
        assert _base_axis("ds") in queries[1]["columns"]
        assert "channel" in queries[1]["columns"]
        assert queries[1]["metrics"] == ["count"]
        assert queries[1]["time_range"] == "Last 30 days"

    @patch("superset.common.query_context_factory.QueryContextFactory")
    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_mixed_timeseries_x_axis_not_duplicated_in_secondary(
        self, mock_get_ds, mock_factory_cls
    ):
        """x_axis is not duplicated in the secondary query if already in groupby_b."""
        mock_ds = Mock()
        mock_ds.database.db_engine_spec.engine = "postgresql"
        mock_get_ds.return_value = mock_ds

        mock_factory = Mock()
        mock_factory.create.return_value = Mock()
        mock_factory_cls.return_value = mock_factory

        form_data = {
            "datasource_id": 1,
            "datasource_type": "table",
            "viz_type": "mixed_timeseries",
            "x_axis": "ds",
            "metrics": ["count"],
            "groupby": [],
            "metrics_b": ["sum__sales"],
            "groupby_b": ["ds"],  # x_axis already present
        }

        with patch("superset.common.chart_data.ChartDataResultType") as mock_rt:
            mock_rt.QUERY = "QUERY"
            _build_query_context_from_form_data(form_data, chart=None)

        queries = mock_factory.create.call_args[1]["queries"]
        assert queries[1]["columns"] == [_base_axis("ds")]

    @patch("superset.common.query_context_factory.QueryContextFactory")
    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_mixed_timeseries_absent_secondary_inherits_primary(
        self, mock_get_ds, mock_factory_cls
    ):
        """Absent B controls inherit primary values like the frontend helper."""
        mock_ds = Mock()
        mock_ds.database.db_engine_spec.engine = "postgresql"
        mock_get_ds.return_value = mock_ds

        mock_factory = Mock()
        mock_factory.create.return_value = Mock()
        mock_factory_cls.return_value = mock_factory

        form_data = {
            "datasource_id": 1,
            "datasource_type": "table",
            "viz_type": "mixed_timeseries",
            "x_axis": "ds",
            "metrics": ["count"],
            "groupby": [],
        }

        with patch("superset.common.chart_data.ChartDataResultType") as mock_rt:
            mock_rt.QUERY = "QUERY"
            _build_query_context_from_form_data(form_data, chart=None)

        queries = mock_factory.create.call_args[1]["queries"]
        assert len(queries) == 2
        assert queries[1]["metrics"] == ["count"]
        assert queries[1]["columns"] == [_base_axis("ds")]

    @patch("superset.common.query_context_factory.QueryContextFactory")
    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_mixed_timeseries_time_range_b_overrides_secondary(
        self, mock_get_ds, mock_factory_cls
    ):
        """time_range_b overrides the primary time_range for the secondary query."""
        mock_ds = Mock()
        mock_ds.database.db_engine_spec.engine = "postgresql"
        mock_get_ds.return_value = mock_ds

        mock_factory = Mock()
        mock_factory.create.return_value = Mock()
        mock_factory_cls.return_value = mock_factory

        form_data = {
            "datasource_id": 1,
            "datasource_type": "table",
            "viz_type": "mixed_timeseries",
            "x_axis": "ds",
            "metrics": ["sum__revenue"],
            "groupby": [],
            "metrics_b": ["count"],
            "groupby_b": [],
            "time_range": "Last 30 days",
            "time_range_b": "Last 7 days",
        }

        with patch("superset.common.chart_data.ChartDataResultType") as mock_rt:
            mock_rt.QUERY = "QUERY"
            _build_query_context_from_form_data(form_data, chart=None)

        queries = mock_factory.create.call_args[1]["queries"]
        assert len(queries) == 2
        assert queries[0]["time_range"] == "Last 30 days"
        assert queries[1]["time_range"] == "Last 7 days"

    @patch("superset.common.query_context_factory.QueryContextFactory")
    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_mixed_timeseries_row_limit_b_overrides_secondary(
        self, mock_get_ds, mock_factory_cls
    ):
        """row_limit_b overrides the primary row_limit for the secondary query."""
        mock_ds = Mock()
        mock_ds.database.db_engine_spec.engine = "postgresql"
        mock_get_ds.return_value = mock_ds

        mock_factory = Mock()
        mock_factory.create.return_value = Mock()
        mock_factory_cls.return_value = mock_factory

        form_data = {
            "datasource_id": 1,
            "datasource_type": "table",
            "viz_type": "mixed_timeseries",
            "x_axis": "ds",
            "metrics": ["sum__revenue"],
            "groupby": [],
            "metrics_b": ["count"],
            "groupby_b": [],
            "row_limit": 100,
            "row_limit_b": 50,
        }

        with patch("superset.common.chart_data.ChartDataResultType") as mock_rt:
            mock_rt.QUERY = "QUERY"
            _build_query_context_from_form_data(form_data, chart=None)

        queries = mock_factory.create.call_args[1]["queries"]
        assert len(queries) == 2
        assert queries[0]["row_limit"] == 100
        assert queries[1]["row_limit"] == 50

    @patch("superset.common.query_context_factory.QueryContextFactory")
    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_mixed_timeseries_adhoc_filters_b_applied_to_secondary(
        self, mock_get_ds, mock_factory_cls
    ):
        """adhoc_filters_b is processed and applied to the secondary query filters."""
        mock_ds = Mock()
        mock_ds.database.db_engine_spec.engine = "postgresql"
        mock_get_ds.return_value = mock_ds

        mock_factory = Mock()
        mock_factory.create.return_value = Mock()
        mock_factory_cls.return_value = mock_factory

        form_data = {
            "datasource_id": 1,
            "datasource_type": "table",
            "viz_type": "mixed_timeseries",
            "x_axis": "ds",
            "metrics": ["sum__revenue"],
            "groupby": [],
            "metrics_b": ["count"],
            "groupby_b": [],
            "adhoc_filters_b": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    "subject": "channel",
                    "operator": "==",
                    "comparator": "organic",
                }
            ],
        }

        with patch("superset.common.chart_data.ChartDataResultType") as mock_rt:
            mock_rt.QUERY = "QUERY"
            _build_query_context_from_form_data(form_data, chart=None)

        queries = mock_factory.create.call_args[1]["queries"]
        assert len(queries) == 2
        secondary_filters = queries[1].get("filters", [])
        assert {"col": "channel", "op": "==", "val": "organic"} in secondary_filters

    @patch("superset.common.query_context_factory.QueryContextFactory")
    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_mixed_timeseries_adhoc_filters_b_replaces_primary_sql_clauses(
        self, mock_get_ds, mock_factory_cls
    ):
        """Secondary adhoc filters should not inherit primary SQL where/having."""
        mock_ds = Mock()
        mock_ds.database.db_engine_spec.engine = "postgresql"
        mock_get_ds.return_value = mock_ds

        mock_factory = Mock()
        mock_factory.create.return_value = Mock()
        mock_factory_cls.return_value = mock_factory

        form_data = {
            "datasource_id": 1,
            "datasource_type": "table",
            "viz_type": "mixed_timeseries",
            "x_axis": "ds",
            "metrics": ["sum__revenue"],
            "groupby": [],
            "metrics_b": ["count"],
            "groupby_b": [],
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SQL",
                    "sqlExpression": "country = 'US'",
                },
                {
                    "clause": "HAVING",
                    "expressionType": "SQL",
                    "sqlExpression": "SUM(revenue) > 100",
                },
            ],
            "adhoc_filters_b": [
                {
                    "clause": "WHERE",
                    "expressionType": "SQL",
                    "sqlExpression": "channel = 'organic'",
                }
            ],
        }

        with patch("superset.common.chart_data.ChartDataResultType") as mock_rt:
            mock_rt.QUERY = "QUERY"
            _build_query_context_from_form_data(form_data, chart=None)

        primary, secondary = mock_factory.create.call_args[1]["queries"]
        assert primary["where"] == "(country = 'US')"
        assert primary["having"] == "(SUM(revenue) > 100)"
        assert secondary["where"] == "(channel = 'organic')"
        assert "country = 'US'" not in secondary["where"]
        assert "having" not in secondary


class TestResolveDatasourceName:
    """Tests for _resolve_datasource_name helper."""

    def test_returns_chart_datasource_name_when_chart_exists(self):
        """When a chart object is provided, use its datasource_name."""
        chart = Mock()
        chart.datasource_name = "my_dataset"
        result = _resolve_datasource_name({"datasource_id": 1}, chart)
        assert result == "my_dataset"

    @patch(
        "superset.mcp_service.chart.tool.get_chart_sql.DatasourceDAO",
        create=True,
    )
    def test_resolves_from_form_data_when_chart_is_none(self, mock_dao):
        """Unsaved charts resolve datasource name via DAO lookup."""
        mock_ds = Mock()
        mock_ds.name = "resolved_dataset"

        with patch(
            "superset.daos.datasource.DatasourceDAO.get_datasource",
            return_value=mock_ds,
        ):
            result = _resolve_datasource_name(
                {"datasource_id": 42, "datasource_type": "table"}, chart=None
            )
        assert result == "resolved_dataset"

    def test_returns_none_when_no_datasource_id(self):
        """Returns None when form_data has no datasource info."""
        result = _resolve_datasource_name({}, chart=None)
        assert result is None

    def test_returns_none_when_datasource_not_found(self):
        """Returns None when DAO raises DatasourceNotFound."""
        from superset.daos.exceptions import DatasourceNotFound

        with patch(
            "superset.daos.datasource.DatasourceDAO.get_datasource",
            side_effect=DatasourceNotFound(),
        ):
            result = _resolve_datasource_name(
                {"datasource_id": 999, "datasource_type": "table"}, chart=None
            )
        assert result is None

    def test_returns_none_on_unsupported_type(self):
        """Returns None when DAO raises DatasourceTypeNotSupportedError."""
        from superset.daos.exceptions import DatasourceTypeNotSupportedError

        with patch(
            "superset.daos.datasource.DatasourceDAO.get_datasource",
            side_effect=DatasourceTypeNotSupportedError(),
        ):
            result = _resolve_datasource_name(
                {"datasource_id": 1, "datasource_type": "invalid"}, chart=None
            )
        assert result is None

    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_resolves_combined_datasource_field(self, mock_get_ds):
        """Handles combined 'datasource' field like '123__table'."""
        mock_ds = Mock()
        mock_ds.name = "combined_dataset"
        mock_get_ds.return_value = mock_ds

        result = _resolve_datasource_name({"datasource": "123__table"}, chart=None)
        assert result == "combined_dataset"


def _run_sql_from_saved_query_context(extra_form_data, datasource=None, form_data=None):
    """Call _sql_from_saved_query_context with schema.load/ChartDataCommand
    stubbed, and return the raw query_context_json dict that was handed to
    ChartDataQueryContextSchema.load."""
    from superset.mcp_service.chart.tool.get_chart_sql import (
        _sql_from_saved_query_context,
    )
    from superset.utils import json as _json

    chart = Mock()
    chart.id = 10
    chart.slice_name = "Sales"
    chart.datasource_name = "sales"
    chart.datasource_id = 7
    chart.datasource_type = "query"
    chart.params = _json.dumps(form_data) if form_data is not None else None
    chart.query_context = _json.dumps(
        {
            "datasource": (
                {"id": 1, "type": "table"} if datasource is None else datasource
            ),
            "queries": [{"columns": ["country"], "metrics": ["count"], "filters": []}],
        }
    )

    captured = {}

    def fake_load(self, data):
        captured["query_context_json"] = data
        fake_qc = Mock()
        fake_qc.result_type = None
        return fake_qc

    class _Command:
        def __init__(self, query_context):
            pass

        def validate(self):
            pass

        def run(self):
            return {"queries": [{"query": "SELECT * FROM sales", "language": "sql"}]}

    with (
        patch(
            "superset.charts.schemas.ChartDataQueryContextSchema.load",
            fake_load,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            _Command,
        ),
        patch(
            "superset.mcp_service.chart.tool.get_chart_sql.set_query_context_form_data"
        ) as mock_set_form_data,
    ):
        _sql_from_saved_query_context(chart, extra_form_data=extra_form_data)

    captured["query_context_json"]["_set_form_data_args"] = mock_set_form_data.call_args

    return captured["query_context_json"]


class TestSqlFromSavedQueryContextExtraFormData:
    """Regression tests: extra_form_data must reach the query built from a
    chart's saved query_context, not just the request-supplied form_data."""

    def test_real_column_filter_via_filters_key(self):
        """A filter on a real column, using the native 'filters' format,
        ends up in the query handed to ChartDataQueryContextSchema.load."""
        query_context_json = _run_sql_from_saved_query_context(
            extra_form_data={"filters": [{"col": "country", "op": "==", "val": "USA"}]}
        )

        filters = query_context_json["queries"][0].get("filters", [])
        assert {"col": "country", "op": "==", "val": "USA", "isExtra": True} in filters
        assert query_context_json["_set_form_data_args"].args[1:] == (1, "table")

    def test_real_column_filter_via_adhoc_filters_key(self):
        """A filter on a real column, using the Explore 'adhoc_filters'
        format, ends up in the query handed to
        ChartDataQueryContextSchema.load too."""
        query_context_json = _run_sql_from_saved_query_context(
            extra_form_data={
                "adhoc_filters": [
                    {
                        "clause": "WHERE",
                        "expressionType": "SIMPLE",
                        "subject": "country",
                        "operator": "==",
                        "comparator": "USA",
                    }
                ]
            }
        )

        filters = query_context_json["queries"][0].get("filters", [])
        assert {"col": "country", "op": "==", "val": "USA", "isExtra": True} in filters

    def test_dashboard_time_range_reads_the_chart_form_data(self):
        """A saved context without form data gets the chart's own, so the
        factory scopes the dashboard time range to the chart's x-axis."""
        chart_form_data = {"x_axis": "ds", "viz_type": "line"}
        query_context_json = _run_sql_from_saved_query_context(
            extra_form_data={"time_range": "Last week"}, form_data=chart_form_data
        )

        assert query_context_json["form_data"] == {
            "x_axis": "ds",
            "viz_type": "line",
            "extra_form_data": {"time_range": "Last week"},
        }

    def test_no_extra_form_data_leaves_query_unchanged(self):
        """Without extra_form_data, the saved query_context is used as-is."""
        query_context_json = _run_sql_from_saved_query_context(extra_form_data=None)

        assert query_context_json["queries"][0]["filters"] == []

    def test_schema_validation_failure_uses_form_data_fallback(self, caplog):
        """A stale saved query context must not prevent form_data fallback."""
        from marshmallow import ValidationError

        from superset.mcp_service.chart.tool.get_chart_sql import (
            _sql_from_saved_query_context,
        )
        from superset.utils import json as _json

        chart = Mock(
            id=42,
            query_context=_json.dumps(
                {
                    "datasource": {"id": 1, "type": "table"},
                    "queries": [{}],
                }
            ),
        )
        with patch(
            "superset.charts.schemas.ChartDataQueryContextSchema.load",
            side_effect=ValidationError("stale query context"),
        ):
            assert _sql_from_saved_query_context(chart) is None
        assert "stale query context" in caplog.text


def _parse_time_range(time_range: str) -> Any:
    """Stand in for the query context builder: run the real date parser on
    ``time_range``, as building a query object does."""

    def build(*args: Any, **kwargs: Any) -> Any:
        from superset.utils.date_parser import get_since_until

        get_since_until(time_range=time_range)
        return Mock()

    return build


class TestGetChartSqlTool:
    """Integration-style tests for the get_chart_sql MCP tool via Client."""

    @pytest.fixture(autouse=True)
    def mock_auth(self):
        """Mock authentication for all tests."""
        with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
            mock_user = regular_user()
            mock_user.id = 1
            mock_user.username = "admin"
            mock_get_user.return_value = mock_user
            yield mock_get_user

    @pytest.fixture
    def mcp_server(self):
        from superset.mcp_service.app import mcp

        return mcp

    @pytest.mark.asyncio
    async def test_semantic_view_chart_is_unsupported(
        self, mcp_server: "FastMCP"
    ) -> None:
        """Reject semantic views before dataset validation or SQL construction."""
        from fastmcp import Client

        chart: Mock = Mock(datasource_type="semantic_view")
        with (
            patch.object(
                _get_chart_sql_mod, "_find_chart_by_identifier", return_value=chart
            ),
            patch.object(_get_chart_sql_mod, "validate_chart_dataset") as validate,
            patch.object(_get_chart_sql_mod, "_resolve_effective_form_data") as resolve,
            patch.object(_get_chart_sql_mod, "_sql_from_saved_query_context") as saved,
            patch.object(_get_chart_sql_mod, "_sql_from_form_data") as form_data,
        ):
            async with Client(mcp_server) as client:
                result: CallToolResult = await client.call_tool(
                    "get_chart_sql", {"request": {"identifier": 10}}
                )
            assert result.structured_content is not None
            data: dict[str, Any] = result.structured_content.get(
                "result", result.structured_content
            )
        assert data["error_type"] == "Unsupported"
        assert data["error"] == (
            "SQL is not available for semantic-layer charts; the query is "
            "compiled by the semantic layer."
        )
        assert data.get("sql") is None
        validate.assert_not_called()
        resolve.assert_not_called()
        saved.assert_not_called()
        form_data.assert_not_called()

    @pytest.mark.parametrize("datasource_type", ["semantic_view", "table"])
    @pytest.mark.parametrize("combined_datasource", [False, True])
    @pytest.mark.parametrize("guest", [False, True])
    @pytest.mark.asyncio
    async def test_saved_chart_with_cached_datasource(
        self,
        mcp_server: "FastMCP",
        datasource_type: str,
        combined_datasource: bool,
        guest: bool,
    ) -> None:
        """Resolve edited datasources while preserving table and guest behavior."""
        from fastmcp import Client

        from superset import security_manager
        from superset.mcp_service.chart.chart_utils import DatasetValidationResult
        from superset.utils import json

        chart: Mock = Mock(
            id=10,
            datasource_id=1,
            datasource_type="table",
            slice_name="Sales",
            viz_type="table",
        )
        cached_data: dict[str, str | int] = (
            {"datasource": f"2__{datasource_type}"}
            if combined_datasource
            else {"datasource_id": 2, "datasource_type": datasource_type}
        )
        with (
            patch.object(security_manager, "is_guest_user", return_value=guest),
            patch.object(
                _get_chart_sql_mod, "_find_chart_by_identifier", return_value=chart
            ) as find,
            patch.object(
                _get_chart_sql_mod,
                "validate_chart_dataset",
                return_value=DatasetValidationResult(
                    is_valid=True, dataset_id=1, dataset_name="sales", warnings=[]
                ),
            ),
            patch.object(
                _get_chart_sql_mod,
                "_get_cached_form_data",
                return_value=json.dumps(cached_data),
            ) as cache,
            patch.object(_get_chart_sql_mod, "_sql_from_saved_query_context") as saved,
            patch.object(
                _get_chart_sql_mod,
                "_sql_from_form_data",
                return_value=ChartSql(sql="SELECT 1", language="sql"),
            ) as build,
        ):
            async with Client(mcp_server) as client:
                result: CallToolResult = await client.call_tool(
                    "get_chart_sql",
                    {"request": {"identifier": 10, "form_data_key": "edited-key"}},
                )
            assert result.structured_content is not None
            data: dict[str, Any] = result.structured_content.get(
                "result", result.structured_content
            )
        saved.assert_not_called()
        if guest:
            assert data["error_type"] == "Forbidden"
            find.assert_not_called()
            cache.assert_not_called()
            build.assert_not_called()
        elif datasource_type == "semantic_view":
            assert data["error_type"] == "Unsupported"
            assert data.get("sql") is None
            build.assert_not_called()
        else:
            assert data["sql"] == "SELECT 1"
            build.assert_called_once_with(cached_data, chart, None)

    @pytest.mark.parametrize(
        "cached_data",
        [
            {"datasource_id": 1, "datasource_type": "semantic_view"},
            {"datasource": "1__semantic_view"},
        ],
    )
    @pytest.mark.asyncio
    async def test_unsaved_semantic_view_is_unsupported(
        self,
        mcp_server: "FastMCP",
        cached_data: dict[str, Any],
    ) -> None:
        """Both form-data datasource encodings short-circuit before SQL building."""
        from fastmcp import Client

        from superset.utils import json

        with (
            patch.object(
                _get_chart_sql_mod,
                "_get_cached_form_data",
                return_value=json.dumps(cached_data),
            ),
            patch.object(_get_chart_sql_mod, "_sql_from_form_data") as build,
            patch.object(_get_chart_sql_mod, "_sql_from_saved_query_context") as saved,
        ):
            async with Client(mcp_server) as client:
                result: CallToolResult = await client.call_tool(
                    "get_chart_sql", {"request": {"form_data_key": "semantic-key"}}
                )
            assert result.structured_content is not None
            data: dict[str, Any] = result.structured_content.get(
                "result", result.structured_content
            )
        assert data["error_type"] == "Unsupported"
        assert data["error"] == (
            "SQL is not available for semantic-layer charts; the query is "
            "compiled by the semantic layer."
        )
        assert data.get("sql") is None
        build.assert_not_called()
        saved.assert_not_called()

    @patch.object(_get_chart_sql_mod, "validate_chart_dataset")
    @patch.object(_get_chart_sql_mod, "_find_chart_by_identifier")
    @pytest.mark.asyncio
    async def test_chart_not_found(self, mock_find, mock_validate, mcp_server):
        """Test that a not-found chart returns an error."""
        from fastmcp import Client

        mock_find.return_value = None

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_chart_sql", {"request": {"identifier": 999}}
            )

            data = result.structured_content.get("result", result.structured_content)
            assert data["error_type"] == "NotFound"
            assert "999" in data["error"]

    @pytest.mark.asyncio
    async def test_guest_denied(self, mcp_server):
        """An embedded guest is denied chart SQL (data-model metadata), even with
        RBAC off — chart SQL exposes tables/columns/joins, like get_dataset_info."""
        from fastmcp import Client

        from superset.extensions import security_manager

        with patch.object(security_manager, "is_guest_user", return_value=True):
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "get_chart_sql", {"request": {"identifier": 123}}
                )

            data = result.structured_content.get("result", result.structured_content)
            assert data["error_type"] == "Forbidden"
            assert "guest" in data["error"].lower()

    @pytest.mark.parametrize(
        "request_body",
        [{"identifier": 123}, {"form_data_key": "abc123"}],
    )
    @pytest.mark.asyncio
    async def test_denied_without_can_view_query(self, mcp_server, request_body):
        """A caller without "can view query on Dashboard" gets no chart SQL,
        matching the chart-data API and the "View query" action, for saved and
        unsaved charts alike, before any chart lookup or SQL generation."""
        from fastmcp import Client

        with (
            _can_access_with_view_query(False),
            patch.object(_get_chart_sql_mod, "_find_chart_by_identifier") as find,
            patch.object(_get_chart_sql_mod, "_get_cached_form_data") as cache,
        ):
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "get_chart_sql", {"request": request_body}
                )

        data = result.structured_content.get("result", result.structured_content)
        assert data["error_type"] == "Forbidden"
        assert "can view query on Dashboard" in data["error"]
        assert "sql" not in data or not data.get("sql")
        find.assert_not_called()
        cache.assert_not_called()

    @patch.object(_get_chart_sql_mod, "_sql_from_form_data")
    @patch.object(_get_chart_sql_mod, "_sql_from_saved_query_context")
    @patch.object(_get_chart_sql_mod, "_resolve_effective_form_data")
    @patch.object(_get_chart_sql_mod, "validate_chart_dataset")
    @patch.object(_get_chart_sql_mod, "_find_chart_by_identifier")
    @pytest.mark.asyncio
    async def test_success_via_saved_query_context(
        self,
        mock_find,
        mock_validate,
        mock_resolve,
        mock_saved_qc,
        mock_form_data_sql,
        mcp_server,
    ):
        """Test successful SQL retrieval via saved query_context."""
        from fastmcp import Client

        from superset.mcp_service.chart.chart_utils import (
            DatasetValidationResult,
        )

        mock_chart = Mock()
        mock_chart.id = 10
        mock_chart.slice_name = "Sales Chart"
        mock_chart.viz_type = "table"
        mock_chart.datasource_type = "table"
        mock_find.return_value = mock_chart

        mock_validate.return_value = DatasetValidationResult(
            is_valid=True, dataset_id=1, dataset_name="ds", warnings=[]
        )
        mock_resolve.return_value = ({"metrics": ["count"]}, False)
        mock_saved_qc.return_value = ChartSql(
            chart_id=10,
            chart_name="Sales Chart",
            sql="SELECT COUNT(*) FROM sales",
            language="sql",
            datasource_name="sales",
        )

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_chart_sql", {"request": {"identifier": 10}}
            )

            data = result.structured_content.get("result", result.structured_content)
            assert "SELECT COUNT(*) FROM sales" in data["sql"]
            assert data["chart_id"] == 10

        mock_saved_qc.assert_called_once_with(mock_chart, None)

    @patch.object(_get_chart_sql_mod, "_sql_from_form_data")
    @patch.object(_get_chart_sql_mod, "_sql_from_saved_query_context")
    @patch.object(_get_chart_sql_mod, "_resolve_effective_form_data")
    @patch.object(_get_chart_sql_mod, "validate_chart_dataset")
    @patch.object(_get_chart_sql_mod, "_find_chart_by_identifier")
    @pytest.mark.asyncio
    async def test_extra_form_data_reaches_saved_query_context_builder(
        self,
        mock_find,
        mock_validate,
        mock_resolve,
        mock_saved_qc,
        mock_form_data_sql,
        mcp_server,
    ):
        """Regression test: request.extra_form_data must be forwarded to the
        saved-query_context SQL builder, not silently dropped by the request
        schema or ignored on the way to the builder call."""
        from fastmcp import Client

        from superset.mcp_service.chart.chart_utils import (
            DatasetValidationResult,
        )

        mock_chart = Mock()
        mock_chart.id = 11
        mock_chart.slice_name = "Sales Chart"
        mock_chart.viz_type = "table"
        mock_find.return_value = mock_chart

        mock_validate.return_value = DatasetValidationResult(
            is_valid=True, dataset_id=1, dataset_name="ds", warnings=[]
        )
        mock_resolve.return_value = ({"metrics": ["count"]}, False)
        mock_saved_qc.return_value = ChartSql(
            chart_id=11,
            chart_name="Sales Chart",
            sql="SELECT COUNT(*) FROM sales WHERE country = 'USA'",
            language="sql",
            datasource_name="sales",
        )

        extra_form_data = {"filters": [{"col": "country", "op": "==", "val": "USA"}]}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_chart_sql",
                {"request": {"identifier": 11, "extra_form_data": extra_form_data}},
            )

            data = result.structured_content.get("result", result.structured_content)
            assert "WHERE country = 'USA'" in data["sql"]

        mock_saved_qc.assert_called_once_with(mock_chart, extra_form_data)

    @patch.object(_get_chart_sql_mod, "_sql_from_form_data")
    @patch.object(_get_chart_sql_mod, "_sql_from_saved_query_context")
    @patch.object(_get_chart_sql_mod, "_resolve_effective_form_data")
    @patch.object(_get_chart_sql_mod, "validate_chart_dataset")
    @patch.object(_get_chart_sql_mod, "_find_chart_by_identifier")
    @pytest.mark.asyncio
    async def test_fallback_to_form_data_when_saved_qc_fails(
        self,
        mock_find,
        mock_validate,
        mock_resolve,
        mock_saved_qc,
        mock_form_data_sql,
        mcp_server,
    ):
        """Test fallback to form_data path when saved query_context returns None."""
        from fastmcp import Client

        from superset.mcp_service.chart.chart_utils import (
            DatasetValidationResult,
        )

        mock_chart = Mock()
        mock_chart.id = 20
        mock_chart.slice_name = "Revenue"
        mock_chart.viz_type = "bar"
        mock_find.return_value = mock_chart

        mock_validate.return_value = DatasetValidationResult(
            is_valid=True, dataset_id=2, dataset_name="revenue", warnings=[]
        )
        mock_resolve.return_value = ({"metrics": ["sum_revenue"]}, False)
        mock_saved_qc.return_value = None
        mock_form_data_sql.return_value = ChartSql(
            chart_id=20,
            chart_name="Revenue",
            sql="SELECT SUM(revenue) FROM orders",
            language="sql",
            datasource_name="orders",
        )

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_chart_sql", {"request": {"identifier": 20}}
            )

            data = result.structured_content.get("result", result.structured_content)
            assert "SELECT SUM(revenue) FROM orders" in data["sql"]
            mock_form_data_sql.assert_called_once()

    @patch.object(_get_chart_sql_mod, "validate_chart_dataset")
    @patch.object(_get_chart_sql_mod, "_find_chart_by_identifier")
    @pytest.mark.asyncio
    async def test_dataset_not_accessible(self, mock_find, mock_validate, mcp_server):
        """Test that inaccessible dataset returns error."""
        from fastmcp import Client

        from superset.mcp_service.chart.chart_utils import (
            DatasetValidationResult,
        )

        mock_chart = Mock()
        mock_chart.id = 30
        mock_chart.slice_name = "Restricted"
        mock_chart.viz_type = "table"
        mock_find.return_value = mock_chart

        mock_validate.return_value = DatasetValidationResult(
            is_valid=False,
            dataset_id=3,
            dataset_name="secret_ds",
            warnings=[],
            error="Access denied to dataset secret_ds",
        )

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_chart_sql", {"request": {"identifier": 30}}
            )

            data = result.structured_content.get("result", result.structured_content)
            assert data["error_type"] == "DatasetNotAccessible"
            assert "Access denied" in data["error"]

    @patch.object(_get_chart_sql_mod, "_sql_from_form_data")
    @patch.object(_get_chart_sql_mod, "_get_cached_form_data")
    @pytest.mark.asyncio
    async def test_unsaved_chart_extra_form_data_reaches_sql_builder(
        self, mock_cached, mock_form_data_sql, mcp_server
    ):
        """Regression test: extra_form_data must reach the SQL builder on the
        form_data_key-only (unsaved chart) path too, not just the saved-chart
        paths."""
        from fastmcp import Client

        from superset.utils import json as _json

        cached_form_data = {"datasource_id": 1, "datasource_type": "table"}
        mock_cached.return_value = _json.dumps(cached_form_data)
        mock_form_data_sql.return_value = ChartSql(
            chart_id=0,
            chart_name=None,
            sql="SELECT * FROM sales WHERE country = 'USA'",
            language="sql",
            datasource_name="sales",
        )

        extra_form_data = {"filters": [{"col": "country", "op": "==", "val": "USA"}]}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_chart_sql",
                {
                    "request": {
                        "form_data_key": "cached-key",
                        "extra_form_data": extra_form_data,
                    }
                },
            )

            data = result.structured_content.get("result", result.structured_content)
            assert "WHERE country = 'USA'" in data["sql"]

        mock_form_data_sql.assert_called_once_with(
            cached_form_data, chart=None, extra_form_data=extra_form_data
        )

    @patch.object(_get_chart_sql_mod, "validate_chart_dataset")
    @patch.object(_get_chart_sql_mod, "_find_chart_by_identifier")
    @pytest.mark.asyncio
    async def test_malformed_extra_form_data_filter_returns_clean_error(
        self, mock_find, mock_validate, mcp_server
    ):
        """A malformed extra_form_data filter (missing 'op') must return a
        structured ChartError, not crash with an unhandled KeyError.

        Regression test: merge_extra_form_data_filters_into_query normalizes
        filters via simple_filter_to_adhoc, which raises KeyError on a filter
        entry missing "col" or "op". That KeyError previously propagated out
        of get_chart_sql uncaught.
        """
        from fastmcp import Client

        from superset.mcp_service.chart.chart_utils import DatasetValidationResult
        from superset.utils import json as _json

        mock_chart = Mock()
        mock_chart.id = 40
        mock_chart.slice_name = "Sales"
        mock_chart.viz_type = "table"
        mock_chart.query_context = _json.dumps(
            {
                "datasource": {"id": 1, "type": "table"},
                "queries": [
                    {"columns": ["country"], "metrics": ["count"], "filters": []}
                ],
            }
        )
        mock_find.return_value = mock_chart

        mock_validate.return_value = DatasetValidationResult(
            is_valid=True, dataset_id=1, dataset_name="ds", warnings=[]
        )

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_chart_sql",
                {
                    "request": {
                        "identifier": 40,
                        # missing "op" — malformed filter entry
                        "extra_form_data": {"filters": [{"col": "country"}]},
                    }
                },
            )

            data = result.structured_content.get("result", result.structured_content)
            assert data["error_type"] == "ValidationError"
            # The saved query_context path names the offending input directly
            # instead of deferring to the form_data fallback's generic message.
            assert "Invalid extra_form_data filter" in data["error"]

    def test_stale_query_context_falls_back_instead_of_erroring(self):
        """A saved query_context missing "datasource" is stale, not bad input.

        Filter merging needs the datasource id/type, so it cannot run. That must
        hand control back to the caller (return None) so the SQL is rebuilt from
        the chart's form_data — not surface a filter ValidationError.
        """
        from superset.utils import json as _json

        mock_chart = Mock()
        mock_chart.id = 41
        mock_chart.query_context = _json.dumps(
            {"queries": [{"columns": ["country"], "filters": []}]}
        )

        result = _get_chart_sql_mod._sql_from_saved_query_context(
            mock_chart,
            {"filters": [{"col": "country", "op": "==", "val": "USA"}]},
        )

        assert result is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("guest", [False, True], ids=["signed_in", "guest"])
    @pytest.mark.parametrize(
        ("bad_range", "guidance"),
        [
            ("foo" * 400 + " : now", "Cannot parse time string [foo"),
            ("Last 3000 years : today", "Date arithmetic out of range"),
        ],
        ids=["over-long", "out-of-range"],
    )
    async def test_rejected_time_range_is_bounded_validation_error(
        self, mcp_server: "FastMCP", guest: bool, bad_range: str, guidance: str
    ) -> None:
        """A time range the date parser rejects comes back as a ValidationError
        with the parser's text cut to ``MAX_MESSAGE_BYTES``, as get_chart_data
        reports it. Embedded guests get the generic message."""
        from fastmcp import Client

        from superset.mcp_service.utils.tool_errors import MAX_MESSAGE_BYTES
        from superset.utils import json as utils_json
        from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

        with (
            patch.object(
                _get_chart_sql_mod,
                "_get_cached_form_data",
                return_value=utils_json.dumps({"datasource": "1__table"}),
            ),
            patch.object(
                _get_chart_sql_mod,
                "resolve_form_data_datasource",
                return_value=(1, "table"),
            ),
            patch.object(
                _get_chart_sql_mod,
                "_build_query_context_from_form_data",
                side_effect=_parse_time_range(bad_range),
            ),
            patch(
                "superset.utils.error_sanitization.is_sanitization_required",
                return_value=guest,
            ),
        ):
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "get_chart_sql", {"request": {"form_data_key": "cached-key"}}
                )
                data = result.structured_content.get(
                    "result", result.structured_content
                )

        assert data["error_type"] == "ValidationError"
        if guest:
            assert str(GENERIC_ERROR_MESSAGE) in data["error"]
            assert guidance not in data["error"]
        else:
            assert data["error"].startswith("Invalid chart query data: ")
            assert guidance in data["error"]
        detail = data["error"].removeprefix("Invalid chart query data: ")
        assert len(detail.encode("utf-8")) <= MAX_MESSAGE_BYTES + len("...")


class TestRejectedFilterColumnsAreSurfaced:
    """A filter naming a column the dataset does not have is dropped during
    query construction. get_chart_sql must not return the resulting unfiltered
    SQL as a success, which would misrepresent it as the SQL for the requested
    filters."""

    BAD_FILTER = {
        "clause": "WHERE",
        "expressionType": "SIMPLE",
        "subject": "does_not_exist",
        "operator": "==",
        "comparator": "value",
    }

    def _result(self, rejected_columns):
        return {
            "queries": [
                {
                    "query": "SELECT country, count(*) FROM sales GROUP BY country",
                    "language": "sql",
                    "rejected_filters": [
                        {
                            "reason": "COL_NOT_IN_DATASOURCE",
                            "column": column,
                        }
                        for column in rejected_columns
                    ],
                }
            ]
        }

    def test_rejected_request_filter_returns_validation_error(self):
        from superset.mcp_service.chart.tool.get_chart_sql import (
            _extract_sql_from_result,
        )

        result = _extract_sql_from_result(
            self._result(["does_not_exist"]),
            chart_id=1,
            chart_name="Sales",
            datasource_name="sales",
            extra_form_data={"adhoc_filters": [self.BAD_FILTER]},
        )

        assert isinstance(result, ChartError)
        assert result.error_type == "ValidationError"
        assert "does_not_exist" in result.error

    def test_rejected_filter_not_requested_by_caller_is_ignored(self):
        """A stale filter saved on the chart must not fail the request."""
        from superset.mcp_service.chart.tool.get_chart_sql import (
            _extract_sql_from_result,
        )

        result = _extract_sql_from_result(
            self._result(["stale_saved_filter"]),
            chart_id=1,
            chart_name="Sales",
            datasource_name="sales",
            extra_form_data={"filters": [{"col": "country", "op": "==", "val": "US"}]},
        )

        assert isinstance(result, ChartSql)
        assert result.sql.startswith("SELECT country")

    def test_temporal_rejection_does_not_match_same_named_request_filter(self):
        """Temporal pseudo-filters and datasource columns have separate origins."""
        from superset.mcp_service.chart.tool.get_chart_sql import (
            _extract_sql_from_result,
        )

        result = self._result(["__time_col"])
        result["queries"][0]["rejected_filter_columns"] = []

        extracted = _extract_sql_from_result(
            result,
            chart_id=1,
            chart_name="Sales",
            datasource_name="sales",
            extra_form_data={
                "filters": [{"col": "__time_col", "op": "==", "val": "value"}]
            },
        )

        assert isinstance(extracted, ChartSql)

    def test_no_rejections_returns_sql(self):
        from superset.mcp_service.chart.tool.get_chart_sql import (
            _extract_sql_from_result,
        )

        result = _extract_sql_from_result(
            self._result([]),
            chart_id=1,
            chart_name="Sales",
            datasource_name="sales",
            extra_form_data={"adhoc_filters": [self.BAD_FILTER]},
        )

        assert isinstance(result, ChartSql)


@pytest.mark.parametrize("sql", ["", "SELECT 1"])
def test_extract_sql_resolves_lazy_validation_error(sql: str) -> None:
    """Return the original lazy query validation message, not a shape error."""
    output = _extract_sql_from_result(
        {"queries": [{"query": sql, "error": lazy_gettext("Empty query?")}]},
        1,
        "chart",
        "dataset",
    )

    if sql:
        assert isinstance(output, ChartSql)
        assert output.sql == sql
        assert output.error == "Query 1: Empty query?"
    else:
        assert isinstance(output, ChartError)
        assert output.error_type == "QueryGenerationFailed"
        assert output.error == "SQL generation failed: Query 1: Empty query?"


def test_extract_sql_bounds_resolved_lazy_validation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resolved translations remain subject to the SQL source byte budget."""
    monkeypatch.setattr(_get_chart_sql_mod, "MAX_QUERY_RESULT_VALUE_BYTES", 16)
    output = _extract_sql_from_result(
        {"queries": [{"error": lazy_gettext("x" * 17)}]}, 1, "chart", "dataset"
    )

    assert isinstance(output, ChartError)
    assert output.error_type == "MalformedQueryResult"


def test_extract_sql_rejects_unresolvable_lazy_validation_error() -> None:
    """Translation failures produce a structured error rather than escaping."""

    def fail_translation() -> str:
        """Simulate a failed translation lookup."""
        raise ValueError("translation failed")

    output = _extract_sql_from_result(
        {"queries": [{"error": LazyString(fail_translation)}]}, 1, "chart", "dataset"
    )

    assert isinstance(output, ChartError)
    assert output.error_type == "MalformedQueryResult"


@pytest.mark.asyncio
async def test_get_chart_sql_returns_time_range_limit_error() -> None:
    """A saved chart outside the time range limits returns the limit
    error, without falling back to the form-data query."""
    from fastmcp import Client

    from superset.mcp_service.app import mcp
    from superset.mcp_service.chart.chart_utils import DatasetValidationResult
    from superset.time_range_limits.policy import TimeRangeLimitError
    from superset.utils import json as _json

    message = "Range can't be longer than 7 days. This one is 30 days."
    chart = Mock(
        id=10,
        slice_name="Sales",
        viz_type="table",
        datasource_id=1,
        datasource_type="table",
        query_context=_json.dumps(
            {
                "datasource": {"id": 1, "type": "table"},
                "queries": [{"columns": ["country"], "metrics": ["count"]}],
            }
        ),
    )

    class _Command:
        def __init__(self, query_context: Any) -> None: ...

        def validate(self) -> None:
            raise TimeRangeLimitError(
                "MAX_SPAN_EXCEEDED", message, {"rule": "max_span"}
            )

        def run(self) -> dict[str, Any]:
            raise AssertionError("the query must not run")

    with (
        patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user,
        patch.object(
            _get_chart_sql_mod, "_find_chart_by_identifier", return_value=chart
        ),
        patch.object(
            _get_chart_sql_mod,
            "validate_chart_dataset",
            return_value=DatasetValidationResult(
                is_valid=True, dataset_id=1, dataset_name="sales", warnings=[]
            ),
        ),
        patch.object(
            _get_chart_sql_mod,
            "_resolve_effective_form_data",
            return_value=({}, False),
        ),
        patch(
            "superset.charts.schemas.ChartDataQueryContextSchema.load",
            return_value=Mock(result_type=None),
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            _Command,
        ),
        patch.object(_get_chart_sql_mod, "set_query_context_form_data"),
        patch.object(_get_chart_sql_mod, "_sql_from_form_data") as form_data_sql,
    ):
        mock_get_user.return_value = Mock(id=1, username="admin")
        async with Client(mcp) as client:
            result = await client.call_tool(
                "get_chart_sql", {"request": {"identifier": 10}}
            )

    data = result.structured_content.get("result", result.structured_content)
    assert data["error_type"] == "TIME_RANGE_LIMIT_ERROR"
    assert data["error"] == message
    form_data_sql.assert_not_called()


class TestDetachedInstanceError:
    """Tests that DetachedInstanceError is handled gracefully.

    When the SQLAlchemy session commits mid-request (e.g. DBEventLogger.log),
    ORM objects expire and become detached. Accessing lazy attributes on a
    detached Slice raises DetachedInstanceError. The tool must:
    Catch SQLAlchemyError (the base class) and return a ChartError instead
    of propagating the exception.
    """

    @pytest.mark.asyncio
    async def test_detached_instance_error_returns_chart_error(self):
        """DetachedInstanceError during SQL retrieval returns ChartError."""
        from contextlib import nullcontext
        from unittest.mock import MagicMock, patch

        from sqlalchemy.orm.exc import DetachedInstanceError

        from superset.utils import json

        mock_chart = MagicMock()
        mock_chart.id = 42
        mock_chart.slice_name = "Sales Chart"
        mock_chart.viz_type = "table"
        mock_chart.datasource_id = 1

        with (
            patch.object(
                _get_chart_sql_mod,
                "_find_chart_by_identifier",
                return_value=mock_chart,
            ),
            patch.object(
                _get_chart_sql_mod,
                "validate_chart_dataset",
                side_effect=DetachedInstanceError("Instance is not bound to a Session"),
            ),
            patch.object(
                _get_chart_sql_mod.event_logger,
                "log_context",
                return_value=nullcontext(),
            ),
        ):
            from fastmcp import Client

            from superset.mcp_service.app import mcp

            with patch("superset.mcp_service.auth.get_user_from_request") as mu:
                mu.return_value = MagicMock(id=1, username="admin")
                with patch(
                    "superset.mcp_service.auth.check_tool_permission",
                    return_value=True,
                ):
                    async with Client(mcp) as client:
                        response = await client.call_tool(
                            "get_chart_sql",
                            {"request": GetChartSqlRequest(identifier=42).model_dump()},
                        )

        data = json.loads(response.content[0].text)
        assert data["error_type"] == "DatabaseError"
        assert "Chart SQL retrieval failed" in data["error"]
        assert "A database error occurred" in data["error"]
        assert "DetachedInstanceError" not in data["error"]
        assert "not bound to a Session" not in data["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "guest", "client_sees_text"),
    [
        pytest.param(
            ValueError("password=hunter2 host=db.internal"),
            False,
            False,
            id="value-error",
        ),
        pytest.param(
            CommandException("password=hunter2 host=db.internal"),
            False,
            True,
            id="command-signed-in",
        ),
        pytest.param(
            CommandException("password=hunter2 host=db.internal"),
            True,
            False,
            id="command-guest",
        ),
    ],
)
async def test_unsaved_chart_sql_failure_text(
    exc: Exception, guest: bool, client_sees_text: bool
) -> None:
    """Superset's own error text reaches signed-in users only; other text never."""
    from contextlib import nullcontext

    ctx = AsyncMock()
    with (
        patch.object(
            _get_chart_sql_mod,
            "_get_cached_form_data",
            return_value='{"datasource_id": 1, "datasource_type": "table"}',
        ),
        patch.object(_get_chart_sql_mod, "_sql_from_form_data", side_effect=exc),
        patch.object(
            _get_chart_sql_mod.event_logger,
            "log_context",
            return_value=nullcontext(),
        ),
        patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ),
    ):
        result = await _get_chart_sql_mod._handle_unsaved_chart_sql("cached-key", ctx)

    assert isinstance(result, ChartError)
    assert result.error_type == "QueryGenerationFailed"
    assert "Failed to generate SQL from cached form_data" in result.error
    notifications = [
        str(call.args[0])
        for method in (ctx.info, ctx.warning, ctx.error, ctx.debug)
        for call in method.await_args_list
    ]
    assert any("Failed to generate SQL from form_data" in n for n in notifications)
    if client_sees_text:
        assert "hunter2" in result.error
    else:
        for text in [result.error, *notifications]:
            assert "hunter2" not in text
            assert "db.internal" not in text


@pytest.mark.parametrize("guest", [False, True], ids=["signed_in", "guest"])
def test_form_data_marshmallow_guidance_for_principal(
    guest: bool, caplog: pytest.LogCaptureFixture
) -> None:
    """Keep normalized request guidance without exposing it to embedded callers."""
    from marshmallow import ValidationError

    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    messages = {"queries": {0: {"filters": ["Missing data for required field."]}}}
    with (
        patch.object(
            _get_chart_sql_mod,
            "resolve_form_data_datasource",
            return_value=(1, "table"),
        ),
        patch.object(
            _get_chart_sql_mod,
            "_build_query_context_from_form_data",
            side_effect=ValidationError(messages),
        ),
        patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ),
        caplog.at_level("WARNING"),
    ):
        result = _get_chart_sql_mod._sql_from_form_data(
            {"datasource": "1__table"}, None
        )

    assert isinstance(result, ChartError)
    assert result.error_type == "ValidationError"
    if guest:
        assert str(GENERIC_ERROR_MESSAGE) in result.error
        assert "Missing data" not in result.error
    else:
        assert str(messages) in result.error
    assert caplog.records
    assert all(record.levelno < 40 and not record.exc_info for record in caplog.records)

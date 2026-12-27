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
Tests for the list_charts request schema
"""

import importlib
from collections.abc import Callable, Iterator
from copy import copy
from typing import Any
from unittest.mock import Mock, patch

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from superset.commands.exceptions import CommandException
from superset.daos.base import ColumnOperatorEnum
from superset.mcp_service.app import mcp
from superset.mcp_service.chart.schemas import (
    ChartFilter,
    ListChartsRequest,
)
from superset.mcp_service.constants import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from superset.mcp_service.privacy import (
    DATA_MODEL_METADATA_ERROR_TYPE,
    remove_chart_data_model_columns,
    request_uses_chart_data_model_filter,
    user_can_view_data_model_metadata,
)
from superset.mcp_service.utils.tool_errors import safe_error, UNEXPECTED_ERROR_MESSAGE
from superset.security.guest_token import GuestUser
from superset.utils import json
from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE
from tests.unit_tests.mcp_service.conftest import regular_user

list_charts_module = importlib.import_module(
    "superset.mcp_service.chart.tool.list_charts"
)


@pytest.fixture
def mcp_server():
    return mcp


@pytest.fixture(autouse=True)
def mock_auth() -> Iterator[Mock]:
    """Mock authentication for client-based tool tests."""
    with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
        mock_get_user.return_value = regular_user(id=1, username="admin")
        yield mock_get_user


@pytest.fixture
def mock_chart():
    """Create a mock chart object."""
    chart = Mock()
    chart.id = 1
    chart.slice_name = "test_chart"
    chart.viz_type = "bar"
    chart.datasource_name = "test_dataset"
    chart.datasource_type = "table"
    chart.description = "Test chart"
    chart.certified_by = None
    chart.certification_details = None
    chart.url = "/chart/1"
    chart.changed_by_name = "admin"
    chart.changed_on = None
    chart.changed_on_humanized = "1 day ago"
    chart.created_by_name = "admin"
    chart.created_on = None
    chart.created_on_humanized = "2 days ago"
    chart.tags = []
    chart.editors = []
    chart.uuid = "test-uuid-123"
    chart.cache_timeout = None
    chart.form_data = {}
    chart.query_context = {}
    return chart


class TestListChartsRequestSchema:
    """Test the ListChartsRequest schema validation."""

    def test_default_request(self):
        """Test creating request with all defaults.

        Note: select_columns defaults to empty list, which triggers
        minimal default columns (id, slice_name, viz_type, url,
        changed_on_humanized) in the tool.
        """
        request = ListChartsRequest()

        assert request.filters == []
        # select_columns is empty by default - tool applies minimal defaults
        assert request.select_columns == []
        assert request.search is None
        assert request.order_column is None
        assert request.order_direction == "asc"
        assert request.page == 1
        assert request.page_size == DEFAULT_PAGE_SIZE

    def test_request_with_filters(self):
        """Test creating request with filters."""
        filters = [
            ChartFilter(col="slice_name", opr="sw", value="test"),
            ChartFilter(col="viz_type", opr="eq", value="bar"),
        ]

        request = ListChartsRequest(filters=filters)

        assert len(request.filters) == 2
        assert request.filters[0].col == "slice_name"
        assert request.filters[0].opr.value == "sw"
        assert request.filters[0].value == "test"

    def test_request_with_custom_columns(self):
        """Test creating request with custom select columns."""
        columns = ["id", "slice_name", "description"]

        request = ListChartsRequest(select_columns=columns)

        assert request.select_columns == columns

    def test_request_with_search_and_pagination(self):
        """Test creating request with search and pagination."""
        request = ListChartsRequest(
            search="sample",
            order_column="created_on",
            order_direction="desc",
            page=2,
            page_size=50,
        )

        assert request.search == "sample"
        assert request.order_column == "created_on"
        assert request.order_direction == "desc"
        assert request.page == 2
        assert request.page_size == 50

    @pytest.mark.parametrize("value", ["true", "false", 0, 1])
    def test_certified_requires_json_boolean(self, value):
        """Reject values that Pydantic's non-strict bool would coerce."""
        with pytest.raises(ValueError, match="valid boolean"):
            ListChartsRequest(certified=value)

    def test_invalid_order_direction(self):
        """Test that invalid order direction raises validation error."""
        with pytest.raises(ValueError, match="Input should be 'asc' or 'desc'"):
            ListChartsRequest(order_direction="invalid")

    def test_invalid_page_number(self):
        """Test that invalid page numbers raise validation errors."""
        with pytest.raises(ValueError, match="Input should be greater than 0"):
            ListChartsRequest(page=0)

        with pytest.raises(ValueError, match="Input should be greater than 0"):
            ListChartsRequest(page_size=0)

    def test_page_size_exceeds_max(self):
        """Test that page_size over MAX_PAGE_SIZE raises validation error."""
        with pytest.raises(
            ValueError,
            match=f"Input should be less than or equal to {MAX_PAGE_SIZE}",
        ):
            ListChartsRequest(page_size=MAX_PAGE_SIZE + 1)

    def test_page_size_at_max(self):
        """Test that page_size at MAX_PAGE_SIZE is accepted."""
        request = ListChartsRequest(page_size=MAX_PAGE_SIZE)
        assert request.page_size == MAX_PAGE_SIZE

    def test_filter_validation(self):
        """Test that filter validation works correctly."""
        # Valid filter
        valid_filter = ChartFilter(col="slice_name", opr="sw", value="test")
        request = ListChartsRequest(filters=[valid_filter])
        assert len(request.filters) == 1

        # Invalid filter - missing required fields
        with pytest.raises(ValueError, match="Field required"):
            ChartFilter(col="slice_name")  # Missing opr and value

    def test_dashboards_filter_accepted(self):
        """`dashboards` is a valid filter column for finding charts on a dashboard."""
        # The filter is accepted at schema-validation time
        f = ChartFilter(col="dashboards", opr="eq", value=42)
        assert f.col == "dashboards"
        assert f.opr.value == "eq"
        assert f.value == 42

        # And composes into a request like any other filter
        request = ListChartsRequest(filters=[f])
        assert request.filters[0].col == "dashboards"

    def test_invalid_filter_column_rejected(self):
        """Unknown filter columns are rejected by the literal."""
        with pytest.raises(
            ValueError,
            match=(
                "Input should be 'slice_name', 'viz_type', 'datasource_name', "
                "'datasource_id', "
                "'editor', 'created_by_fk', 'changed_by_fk' or 'dashboards'"
            ),
        ):
            ChartFilter(col="nonexistent_column", opr="eq", value=1)

    def test_search_and_filters_conflict_validation(self):
        """Test that using both search and filters raises validation error."""
        with pytest.raises(
            ValueError,
            match="Cannot use both 'search' and 'filters' parameters simultaneously",
        ):
            ListChartsRequest(
                search="sample",
                filters=[ChartFilter(col="slice_name", opr="sw", value="test")],
            )

    def test_model_dump_serialization(self):
        """Test that the request serializes correctly for JSON."""
        request = ListChartsRequest(
            filters=[ChartFilter(col="slice_name", opr="sw", value="test")],
            select_columns=["id", "slice_name"],
            page=1,
            page_size=25,
        )

        data = request.model_dump()

        assert isinstance(data, dict)
        assert "filters" in data
        assert "select_columns" in data
        assert "search" in data
        assert "page" in data
        assert "page_size" in data
        assert data["filters"][0]["col"] == "slice_name"
        assert data["select_columns"] == ["id", "slice_name"]


class TestChartDefaultColumnFiltering:
    """Test default column filtering behavior for charts."""

    def test_minimal_default_columns_constant(self):
        """Test that minimal default columns are properly defined."""
        from superset.mcp_service.common.schema_discovery import CHART_DEFAULT_COLUMNS

        assert set(CHART_DEFAULT_COLUMNS) == {
            "id",
            "slice_name",
            "viz_type",
            "description",
            "certified_by",
            "certification_details",
            "url",
            "changed_on",
            "changed_on_humanized",
        }

        # Heavy columns should NOT be in defaults
        assert "form_data" not in CHART_DEFAULT_COLUMNS
        assert "query_context" not in CHART_DEFAULT_COLUMNS
        assert "datasource_name" not in CHART_DEFAULT_COLUMNS
        assert "uuid" not in CHART_DEFAULT_COLUMNS

    def test_empty_select_columns_default(self):
        """Test that select_columns defaults to empty list which triggers
        minimal defaults in tool."""
        request = ListChartsRequest()
        assert request.select_columns == []

    def test_explicit_select_columns(self):
        """Test that explicit select_columns can include non-default columns."""
        request = ListChartsRequest(
            select_columns=["id", "slice_name", "description", "cache_timeout"]
        )
        # Verify exact columns are present - explicit request should match exactly
        assert set(request.select_columns) == {
            "id",
            "slice_name",
            "description",
            "cache_timeout",
        }


class TestChartDataModelMetadataPrivacy:
    """Test data-model field privacy helpers for chart listing."""

    def test_remove_data_model_columns(self):
        assert remove_chart_data_model_columns(
            ["id", "slice_name", "datasource_name", "form_data", "url"]
        ) == ["id", "slice_name", "url"]

    def test_uses_data_model_filter(self):
        request = ListChartsRequest(
            filters=[
                ChartFilter(
                    col="datasource_name",
                    opr="like",
                    value="Vehicle Sales",
                )
            ]
        )

        assert request_uses_chart_data_model_filter(request.filters) is True

    def test_user_can_view_data_model_metadata_uses_dataset_permission(self):
        with patch("superset.security_manager", new_callable=Mock) as security_manager:
            security_manager.is_guest_user.return_value = False
            security_manager.can_access.side_effect = [False, True, False]

            assert user_can_view_data_model_metadata() is True

        security_manager.can_access.assert_any_call("can_get_drill_info", "Dataset")
        security_manager.can_access.assert_any_call(
            "can_get_or_create_dataset", "Dataset"
        )

    @pytest.mark.asyncio
    async def test_list_charts_returns_structured_privacy_error(self, mcp_server):
        request = ListChartsRequest(
            filters=[
                ChartFilter(
                    col="datasource_name",
                    opr="like",
                    value="Vehicle Sales",
                )
            ]
        )

        with patch.object(
            list_charts_module,
            "user_can_view_data_model_metadata",
            return_value=False,
        ):
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "list_charts",
                    {"request": request.model_dump()},
                )

        data = json.loads(result.content[0].text)
        assert data["error_type"] == DATA_MODEL_METADATA_ERROR_TYPE


@patch("superset.daos.chart.ChartDAO.list")
@pytest.mark.asyncio
async def test_list_charts_no_arguments(mock_list, mcp_server):
    """Regression test: list_charts must accept zero arguments without raising
    pydantic_core.ValidationError: Missing required argument: request."""
    mock_list.return_value = ([], 0)
    async with Client(mcp_server) as client:
        result = await client.call_tool("list_charts", {})
    data = json.loads(result.content[0].text)
    assert "charts" in data


@patch("superset.daos.chart.ChartDAO.list")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("certified", "expected_names"),
    [
        (True, ["Certified"]),
        (False, ["Uncertified"]),
        (None, ["Certified", "Uncertified"]),
    ],
)
async def test_list_charts_certified_filter(
    mock_list, mcp_server, mock_chart, certified, expected_names
):
    """Certification is opt-in and supports certified, uncertified, and all."""
    certified_chart = copy(mock_chart)
    certified_chart.id = 1
    certified_chart.slice_name = "Certified"
    certified_chart.certified_by = "Data Governance"
    certified_chart.deleted_at = None
    uncertified_chart = mock_chart
    uncertified_chart.id = 2
    uncertified_chart.slice_name = "Uncertified"
    uncertified_chart.deleted_at = None
    charts = [certified_chart, uncertified_chart]

    def list_side_effect(**kwargs):
        custom_filter = (kwargs.get("custom_filters") or {}).get("certified")
        if custom_filter is None:
            selected = charts
        else:
            query = Mock()
            custom_filter.apply(query, None)
            predicate = str(query.filter.call_args.args[0])
            expected_predicate = (
                "slices.certified_by IS NOT NULL"
                if certified
                else "slices.certified_by IS NULL"
            )
            assert expected_predicate in predicate
            selected = [charts[0] if certified else charts[1]]
        return selected, len(selected)

    mock_list.side_effect = list_side_effect
    request = ListChartsRequest(certified=certified)
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "list_charts", {"request": request.model_dump()}
        )

    data = json.loads(result.content[0].text)
    actual_names = [chart["slice_name"] for chart in data["charts"]]
    assert len(actual_names) == len(expected_names)
    assert all(
        expected in actual
        for expected, actual in zip(expected_names, actual_names, strict=False)
    )


@patch("superset.daos.chart.ChartDAO.list")
@pytest.mark.asyncio
async def test_list_charts_changed_on_delta_humanized_order_column(
    mock_list, mcp_server
):
    """Regression test: order_column='changed_on_delta_humanized' is the
    "Last modified" column name used by Superset's own REST API and list
    views. Production chatbot calls pass it when asked to sort by "most
    recently modified" and must not be rejected. It resolves to 'changed_on'
    for the DAO, matching REST API sort behaviour (see
    models/helpers.py:changed_on_delta_humanized, @renders("changed_on"))."""
    mock_list.return_value = ([], 0)
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "list_charts",
            {"request": {"order_column": "changed_on_delta_humanized"}},
        )
    mock_list.assert_called_once()
    call_args = mock_list.call_args[1]
    assert call_args["order_column"] == "changed_on"
    data = json.loads(result.content[0].text)
    assert "charts" in data


@patch("superset.daos.chart.ChartDAO.list")
@pytest.mark.asyncio
async def test_list_charts_invalid_order_column_raises_tool_error(
    mock_list, mcp_server
):
    """A genuinely unknown order_column must still be rejected."""
    async with Client(mcp_server) as client:
        with pytest.raises(ToolError) as excinfo:  # noqa: PT012
            await client.call_tool(
                "list_charts", {"request": {"order_column": "random"}}
            )
        assert "Invalid order_column" in str(excinfo.value)
    mock_list.assert_not_called()


@pytest.mark.parametrize(
    ("opr", "value", "expected_ids"),
    [
        ("eq", 10, [1, 2]),
        ("ne", 10, [3, 4]),
        ("in", [10, 30], [1, 2, 4]),
        ("nin", [10, 30], [3]),
    ],
)
@pytest.mark.asyncio
async def test_list_charts_datasource_id_filter(
    mcp_server: Any, opr: str, value: int | list[int], expected_ids: list[int]
) -> None:
    """Dataset filters reach the DAO and use its SQL column operators."""
    from superset.daos.chart import ChartDAO
    from superset.models.slice import Slice

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Slice.__table__.create(engine)
    with Session(engine) as session:
        session.execute(
            Slice.__table__.insert(),
            [
                {"id": 1, "datasource_id": 10, "datasource_type": "table"},
                {"id": 2, "datasource_id": 10, "datasource_type": "table"},
                {"id": 3, "datasource_id": 20, "datasource_type": "table"},
                {"id": 4, "datasource_id": 30, "datasource_type": "table"},
                {"id": 5, "datasource_id": 10, "datasource_type": "semantic_view"},
                {"id": 6, "datasource_id": 20, "datasource_type": "semantic_view"},
            ],
        )

        def list_filtered(**kwargs: Any) -> tuple[list[Slice], int]:
            filters = kwargs["column_operators"]
            assert len(filters) == 1
            assert filters[0].col == "datasource_id"
            assert filters[0].opr.value == opr
            assert filters[0].value == value
            query = ChartDAO.apply_column_operators(
                session.query(Slice.id, Slice.datasource_id), filters
            )
            charts = [
                Slice(id=row.id, datasource_id=row.datasource_id)
                for row in query.order_by(Slice.id).all()
            ]
            return charts, len(charts)

        with (
            patch("superset.daos.chart.ChartDAO.list", side_effect=list_filtered),
            patch.object(
                list_charts_module,
                "user_can_view_data_model_metadata",
                return_value=True,
            ),
        ):
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "list_charts",
                    {
                        "request": {
                            "filters": [
                                {"col": "datasource_id", "opr": opr, "value": value}
                            ],
                            "select_columns": ["id", "datasource_id"],
                        }
                    },
                )

        data = json.loads(result.content[0].text)
        assert [chart["id"] for chart in data["charts"]] == expected_ids
        assert data["total_count"] == len(expected_ids)
    engine.dispose()


@pytest.mark.parametrize(
    "opr",
    [
        operator.value
        for operator in ColumnOperatorEnum
        if operator.value not in {"eq", "ne", "in", "nin"}
    ],
)
def test_datasource_id_rejects_unsupported_operators(opr: str) -> None:
    """An ID supports equality and membership, not text or range operators."""
    with pytest.raises(ValueError, match="datasource_id.*eq, ne, in, nin"):
        ChartFilter(col="datasource_id", opr=opr, value=10)


@pytest.mark.parametrize(
    ("opr", "value"),
    [
        ("eq", [10]),
        ("ne", [10]),
        ("in", 10),
        ("nin", 10),
        ("eq", "10"),
        ("eq", True),
        ("eq", 10.5),
        ("in", [10, "20"]),
    ],
)
def test_datasource_id_rejects_invalid_values(opr: str, value: Any) -> None:
    """Dataset ID filters require an integer or an integer list by operator."""
    with pytest.raises(ValueError, match="datasource_id.*integer"):
        ChartFilter(col="datasource_id", opr=opr, value=value)


def test_datasource_id_filter_description() -> None:
    """The filter schema explains how to find charts on dataset X."""
    col = ChartFilter.model_json_schema()["properties"]["col"]
    assert "datasource_id" in col["enum"]
    assert "charts on dataset X" in col["description"]
    assert "SQL datasets only" in col["description"]


@pytest.mark.asyncio
async def test_datasource_id_filter_preserves_metadata_privacy(mcp_server: Any) -> None:
    """Dataset filters cannot bypass the existing data-model metadata gate."""
    with (
        patch.object(
            list_charts_module, "user_can_view_data_model_metadata", return_value=False
        ),
        patch("superset.daos.chart.ChartDAO.list") as list_dao,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "list_charts",
                {
                    "request": {
                        "filters": [{"col": "datasource_id", "opr": "eq", "value": 10}]
                    }
                },
            )
    assert (
        json.loads(result.content[0].text)["error_type"]
        == DATA_MODEL_METADATA_ERROR_TYPE
    )
    list_dao.assert_not_called()


_LEAK_MARKER = "password=hunter2 host=db.internal"


_TOOL_ERROR_CASES = pytest.mark.parametrize(
    ("dao_target", "tool_name", "arguments", "summary", "raises"),
    [
        (
            "superset.daos.chart.ChartDAO.list",
            "list_charts",
            {},
            "Failed to list charts",
            True,
        ),
    ],
)


@_TOOL_ERROR_CASES
@pytest.mark.asyncio
async def test_tool_errors_hide_exception_text(
    mcp_server, dao_target, tool_name, arguments, summary, raises
):
    """Exception text goes to the server log, never to the client."""
    notifications: list[str] = []

    async def log_handler(message: object) -> None:
        notifications.append(str(getattr(message, "data", message)))

    with patch(dao_target, side_effect=RuntimeError(_LEAK_MARKER)):
        async with Client(mcp_server, log_handler=log_handler) as client:
            if raises:
                # The tool re-raises; rendering the raised error is the job
                # of the error-handling middleware, not of the tool.
                with pytest.raises(ToolError):
                    await client.call_tool(tool_name, arguments)
            else:
                result = await client.call_tool(tool_name, arguments)
                response = result.content[0].text
                assert _LEAK_MARKER not in response
                data = json.loads(response)
                assert data["error_type"] == "InternalError"
                assert data["error"].startswith(f"{summary}: ")
                assert "logged on the server" in data["error"]

    assert not any(_LEAK_MARKER in text for text in notifications)
    assert any(
        summary in text and "logged on the server" in text for text in notifications
    )


@pytest.mark.parametrize("guest", [False, True])
@_TOOL_ERROR_CASES
@pytest.mark.asyncio
async def test_tool_errors_report_superset_message_to_signed_in_users_only(
    mcp_server, dao_target, tool_name, arguments, summary, raises, guest
):
    """A Superset exception's message reaches signed-in users, not guests."""
    notifications: list[str] = []

    async def log_handler(message: object) -> None:
        notifications.append(str(getattr(message, "data", message)))

    with (
        patch(dao_target, side_effect=CommandException(_LEAK_MARKER)),
        patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ),
    ):
        async with Client(mcp_server, log_handler=log_handler) as client:
            if raises:
                with pytest.raises(ToolError):
                    await client.call_tool(tool_name, arguments)
                texts = list(notifications)
            else:
                result = await client.call_tool(tool_name, arguments)
                data = json.loads(result.content[0].text)
                assert data["error_type"] == "InternalError"
                texts = [*notifications, data["error"]]

    reported = [text for text in texts if summary in text]
    assert reported
    if guest:
        assert not any(_LEAK_MARKER in text for text in texts)
        assert all(str(GENERIC_ERROR_MESSAGE) in text for text in reported)
    else:
        assert all(f"{summary}: {_LEAK_MARKER}" in text for text in reported)


@pytest.fixture
def production_middleware():
    """Install the middleware stack the server runs, around the shared app."""
    from superset.mcp_service.server import build_middleware_list

    original_middleware = list(mcp.middleware)
    for middleware in build_middleware_list():
        mcp.add_middleware(middleware)
    try:
        yield
    finally:
        mcp.middleware[:] = original_middleware


@pytest.mark.parametrize(
    ("make_error", "guest", "keeps_text"),
    [
        pytest.param(
            lambda: CommandException(_LEAK_MARKER), True, False, id="command-guest"
        ),
        pytest.param(
            lambda: CommandException(_LEAK_MARKER),
            False,
            True,
            id="command-signed-in",
        ),
        pytest.param(lambda: ValueError(_LEAK_MARKER), True, False, id="value-guest"),
        pytest.param(
            lambda: ValueError(_LEAK_MARKER), False, False, id="value-signed-in"
        ),
        pytest.param(
            lambda: ConnectionError(_LEAK_MARKER), True, False, id="connection-guest"
        ),
        pytest.param(
            lambda: ConnectionError(_LEAK_MARKER),
            False,
            False,
            id="connection-signed-in",
        ),
    ],
)
@pytest.mark.asyncio
async def test_reraised_response_hides_exception_text(
    production_middleware: None,
    mock_auth: Mock,
    make_error: Callable[[], Exception],
    guest: bool,
    keeps_text: bool,
) -> None:
    """The response a re-raised exception produces follows the tool rule too.

    The tool re-raises after reporting; the middleware renders the error the
    client receives, so the response text is classified like the notification:
    Superset's own message for a signed-in user, nothing but a fixed or generic
    message for an embedded guest or for an exception Superset did not write.
    """
    # The middleware trusts the resolved principal after the worker's Flask
    # context is gone. Mocking only is_sanitization_required would leave the
    # auth hook resolving a signed-in user even in the guest cases.
    if guest:
        mock_auth.return_value = GuestUser(
            token={
                "user": {"username": "guest"},
                "resources": [],
                "rls_rules": [],
                "iat": 1,
                "exp": 9_999_999_999,
            },
            roles=[],
        )
    notifications: list[str] = []

    async def log_handler(message: object) -> None:
        notifications.append(str(getattr(message, "data", message)))

    with (
        patch("superset.daos.chart.ChartDAO.list", side_effect=make_error()),
        patch(
            "superset.is_feature_enabled",
            side_effect=lambda flag: flag == "EMBEDDED_SUPERSET",
        ),
        patch(
            "superset.mcp_service.middleware.safe_error", wraps=safe_error
        ) as classify_error,
    ):
        async with Client(mcp, log_handler=log_handler) as client:
            result = await client.call_tool("list_charts", {}, raise_on_error=False)

    assert result.is_error
    assert classify_error.called
    for classification in classify_error.call_args_list:
        assert classification.kwargs["guest"] is guest
    response = result.content[0].text
    assert "list_charts" in response
    assert any(_LEAK_MARKER in text for text in notifications) is keeps_text
    assert (_LEAK_MARKER in response) is keeps_text
    if guest:
        assert str(GENERIC_ERROR_MESSAGE) in response
    elif not keeps_text:
        assert UNEXPECTED_ERROR_MESSAGE in response


@pytest.mark.parametrize(
    "make_error",
    [
        pytest.param(lambda: CommandException(_LEAK_MARKER), id="command"),
        pytest.param(lambda: ValueError(_LEAK_MARKER), id="value"),
        pytest.param(lambda: ConnectionError(_LEAK_MARKER), id="connection"),
    ],
)
@pytest.mark.asyncio
async def test_reraised_response_hides_text_from_a_resolved_guest(
    production_middleware, mock_auth, make_error
):
    """The principal is the one the call resolved, not a mocked flag.

    The tool runs under its own app context, so the response is rendered
    outside the context that holds the resolved guest.
    """
    mock_auth.return_value = GuestUser(
        token={
            "user": {"username": "guest"},
            "resources": [],
            "rls_rules": [],
            "iat": 1,
            "exp": 9_999_999_999,
        },
        roles=[],
    )
    notifications: list[str] = []

    async def log_handler(message: object) -> None:
        notifications.append(str(getattr(message, "data", message)))

    with (
        patch("superset.daos.chart.ChartDAO.list", side_effect=make_error()),
        patch(
            "superset.is_feature_enabled",
            side_effect=lambda flag: flag == "EMBEDDED_SUPERSET",
        ),
    ):
        async with Client(mcp, log_handler=log_handler) as client:
            result = await client.call_tool("list_charts", {}, raise_on_error=False)

    assert result.is_error
    assert not any(_LEAK_MARKER in text for text in notifications)
    assert _LEAK_MARKER not in result.content[0].text


@pytest.mark.parametrize(
    ("tool_name", "request_input", "guidance"),
    [
        pytest.param(
            "list_charts",
            {"order_column": "not_a_sort_column"},
            "Invalid order_column 'not_a_sort_column'. Allowed columns: id, "
            "slice_name, viz_type, description, changed_on, "
            "changed_on_delta_humanized, created_on",
            id="order-column",
        ),
        pytest.param(
            "list_charts",
            {"select_columns": ["not_a_column"]},
            "select_columns contains no valid columns",
            id="select-columns",
        ),
        pytest.param(
            "get_schema",
            {"model_type": "report"},
            "The Alerts & Reports feature is disabled on this instance.",
            id="reports-disabled",
        ),
        pytest.param(
            "get_catalog",
            {"asset_type": "dashboards", "cursor": "!"},
            "Invalid cursor",
            id="malformed-cursor",
        ),
        pytest.param(
            "get_catalog",
            {
                "asset_type": "dashboards",
                "cursor": "eyJ2IjoxLCJ0IjoiY2hhcnRzIiwicyI6IiIsImEiOjF9",
            },
            "Invalid cursor for this combination of asset_type, search and "
            "search_metadata. Restart without a cursor.",
            id="cross-asset-cursor",
        ),
    ],
)
@pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
@pytest.mark.asyncio
async def test_real_validation_guidance_survives(
    production_middleware: None,
    mock_auth: Mock,
    tool_name: str,
    request_input: dict[str, Any],
    guidance: str,
    guest: bool,
) -> None:
    """Real tool refusals retain guidance only for the resolved signed-in user."""

    mock_auth.return_value = regular_user(id=1, username="admin")
    importlib.import_module("superset.mcp_service.catalog.tool.get_catalog")
    importlib.import_module("superset.mcp_service.system.tool.get_schema")
    if guest:
        mock_auth.return_value = GuestUser(
            token={
                "user": {"username": "guest"},
                "resources": [],
                "rls_rules": [],
                "iat": 1,
                "exp": 9_999_999_999,
            },
            roles=[],
        )
    notifications: list[str] = []

    async def log_handler(message: object) -> None:
        notifications.append(str(getattr(message, "data", message)))

    with (
        patch(
            "superset.is_feature_enabled",
            side_effect=lambda flag: guest and flag == "EMBEDDED_SUPERSET",
        ),
        patch("superset.mcp_service.catalog.tool.get_catalog._check_class_permission"),
        patch("superset.daos.chart.ChartDAO.list") as dao_list,
    ):
        async with Client(mcp, log_handler=log_handler) as client:
            result = await client.call_tool(
                tool_name, {"request": request_input}, raise_on_error=False
            )

    dao_list.assert_not_called()
    assert result.is_error
    response = result.content[0].text
    if guest:
        assert guidance not in response
        assert not any(guidance in text for text in notifications)
        if tool_name == "list_charts":
            assert str(GENERIC_ERROR_MESSAGE) in response
        else:
            assert "Permission denied" in response
    else:
        assert guidance in response
        assert UNEXPECTED_ERROR_MESSAGE not in response


@pytest.mark.parametrize(
    "tool_name",
    [
        "list_dashboards",
        "list_databases",
        "list_datasets",
        "list_queries",
        "list_reports",
        "list_rls_filters",
        "list_roles",
        "list_saved_queries",
        "list_tags",
        "list_tasks",
        "list_themes",
        "list_users",
        "list_annotation_layers",
        "list_layer_annotations",
    ],
)
@pytest.mark.asyncio
async def test_list_siblings_preserve_sort_guidance(
    production_middleware: None, mock_auth: Mock, tool_name: str
) -> None:
    """Each shared list entry point carries host validation through middleware."""

    mock_auth.return_value = regular_user(id=1, username="admin")
    request_input: dict[str, Any] = {"order_column": "not_a_sort_column"}
    if tool_name == "list_layer_annotations":
        request_input["layer_id"] = 1
    with (
        patch("superset.is_feature_enabled", return_value=True),
        patch("superset.daos.annotation_layer.AnnotationLayerDAO.find_by_id"),
        patch(
            "superset.mcp_service.database.tool.list_databases."
            "user_can_view_data_model_metadata",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.dataset.tool.list_datasets."
            "user_can_view_data_model_metadata",
            return_value=True,
        ),
    ):
        async with Client(mcp) as client:
            result = await client.call_tool(
                tool_name, {"request": request_input}, raise_on_error=False
            )

    response = result.content[0].text
    assert "Invalid order_column 'not_a_sort_column'. Allowed columns:" in response
    assert UNEXPECTED_ERROR_MESSAGE not in response

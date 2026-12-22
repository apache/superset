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

from unittest.mock import Mock, patch

import pytest

from superset.commands.chart.data.get_data_command import ChartDataCommand
from superset.commands.chart.exceptions import (
    ChartDataQueryFailedError,
    ChartDataQueryValidationError,
)
from superset.common.chart_data import ChartDataResultType
from superset.common.chart_data_timing import (
    QueryContextExecutionResult,
    QueryDataResult,
    QueryTiming,
)
from superset.common.query_context import QueryContext
from superset.dashboards.excel_export.multi_dataset import (
    TWO_DATASET_SINGLE_RESULT_ERROR,
)
from superset.exceptions import (
    QueryObjectValidationError,
    QueryObjectValidationMessage,
)
from superset.utils import json


def _query_timing() -> QueryTiming:
    return QueryTiming(
        query_planning_ns=1_000_000,
        cache_resolution_ns=2_000_000,
        data_acquisition_ns=3_000_000,
        payload_assembly_ns=4_000_000,
        total_ns=10_000_000,
    )


def _chart_data_command(
    *,
    form_data: dict[str, object] | None,
    chart: Mock | None = None,
) -> ChartDataCommand:
    query_context = Mock(spec=QueryContext)
    query_context.form_data = form_data
    query_context.slice_ = chart
    query_context.datasource = Mock(type="table")
    query_context.raise_for_access = Mock()
    return ChartDataCommand(query_context)


def test_unstamped_two_dataset_request_is_refused() -> None:
    """An unstamped two-dataset QueryContext must not run Query A only."""
    command = _chart_data_command(
        form_data={"use_secondary_dataset": True, "datasource_b": "2__table"}
    )
    with pytest.raises(
        QueryObjectValidationError, match=TWO_DATASET_SINGLE_RESULT_ERROR
    ):
        command.validate()


def test_stamped_two_dataset_half_is_allowed() -> None:
    """Query A and Query B halves are the live two-dataset request path."""
    command = _chart_data_command(
        form_data={
            "use_secondary_dataset": True,
            "datasource_b": "2__table",
            "_mixed_target": "B",
        }
    )
    command.validate()


def test_saved_two_dataset_chart_without_form_data_is_refused() -> None:
    """A request that omits form data cannot replay a two-dataset chart."""
    chart = Mock(
        params=json.dumps({"use_secondary_dataset": True, "datasource_b": "2__table"})
    )
    command = _chart_data_command(form_data=None, chart=chart)
    with pytest.raises(
        QueryObjectValidationError, match=TWO_DATASET_SINGLE_RESULT_ERROR
    ):
        command.validate()


def test_query_result_type_allows_validation_error_payload() -> None:
    """
    Regression test: Ensure result_type='query' with error payload returns
    the error instead of raising ChartDataQueryFailedError.

    This locks in the behavior where validation errors are passed through
    to the frontend for display in ViewQueryModal.

    Context:
    - GitHub Issue #35492
    - Superset 4.1.3 allowed errors to pass through
    - Command reorganization in 2023 broke this behavior
    - This test ensures errors pass through for query-only requests
    """
    # Mock QueryContext with result_type=QUERY
    mock_query_context = Mock(spec=QueryContext)
    mock_query_context.result_type = ChartDataResultType.QUERY
    mock_query_context.get_payload.return_value = {
        "queries": [{"error": "Missing temporal column", "language": "sql"}]
    }

    command = ChartDataCommand(mock_query_context)

    # Should NOT raise - this is the key assertion for the regression test
    result = command.run()

    # Verify error is passed through in the response
    assert result["queries"][0]["error"] == "Missing temporal column"
    assert result["queries"][0]["language"] == "sql"
    assert "query" not in result["queries"][0]  # No SQL for validation errors


def test_full_result_type_raises_on_error() -> None:
    """
    Test that result_type='full' with error raises ChartDataQueryFailedError.

    This ensures data requests continue to fail fast when errors occur,
    maintaining existing behavior for non-query requests.
    """
    # Mock QueryContext with result_type=FULL
    mock_query_context = Mock(spec=QueryContext)
    mock_query_context.result_type = ChartDataResultType.FULL
    mock_query_context.get_payload.return_value = {
        "queries": [{"error": "Invalid column name"}]
    }

    command = ChartDataCommand(mock_query_context)

    # Should raise exception for data requests
    with pytest.raises(ChartDataQueryFailedError) as exc_info:
        command.run()

    assert "Invalid column name" in str(exc_info.value)


def test_results_result_type_raises_on_error() -> None:
    """
    Test that result_type='results' with error raises ChartDataQueryFailedError.

    Ensures fail-fast behavior is preserved for results-only requests.
    """
    # Mock QueryContext with result_type=RESULTS
    mock_query_context = Mock(spec=QueryContext)
    mock_query_context.result_type = ChartDataResultType.RESULTS
    mock_query_context.get_payload.return_value = {
        "queries": [{"error": "Database connection failed"}]
    }

    command = ChartDataCommand(mock_query_context)

    # Should raise exception for results requests
    with pytest.raises(ChartDataQueryFailedError) as exc_info:
        command.run()

    assert "Database connection failed" in str(exc_info.value)


def test_query_result_type_returns_successful_query() -> None:
    """
    Test that result_type='query' without error returns query successfully.

    Ensures no regression for successful query requests.
    """
    # Mock QueryContext with result_type=QUERY and successful query
    mock_query_context = Mock(spec=QueryContext)
    mock_query_context.result_type = ChartDataResultType.QUERY
    mock_query_context.get_payload.return_value = {
        "queries": [{"query": "SELECT * FROM table", "language": "sql"}]
    }

    command = ChartDataCommand(mock_query_context)

    # Should return query successfully
    result = command.run()

    assert result["queries"][0]["query"] == "SELECT * FROM table"
    assert result["queries"][0]["language"] == "sql"
    assert "error" not in result["queries"][0]


def test_full_result_type_returns_successful_data() -> None:
    """
    Test that result_type='full' without error returns data successfully.

    Ensures no regression for successful data requests.
    """
    # Mock QueryContext with result_type=FULL and successful data
    mock_query_context = Mock(spec=QueryContext)
    mock_query_context.result_type = ChartDataResultType.FULL
    mock_query_context.get_payload.return_value = {
        "queries": [{"data": [{"col1": "value1"}], "colnames": ["col1"]}]
    }

    command = ChartDataCommand(mock_query_context)

    # Should return data successfully
    result = command.run()

    assert result["queries"][0]["data"] == [{"col1": "value1"}]
    assert result["queries"][0]["colnames"] == ["col1"]
    assert "error" not in result["queries"][0]


def test_execute_returns_timing_sidecar_without_mutating_payload() -> None:
    mock_query_context = Mock(spec=QueryContext)
    mock_query_context.result_type = ChartDataResultType.FULL
    query_payload = {"data": [{"col1": "value1"}], "colnames": ["col1"]}
    mock_query_context.get_payload_result.return_value = QueryContextExecutionResult(
        queries=(QueryDataResult(query_payload, _query_timing()),),
        cache_key="cache-key",
    )

    command = ChartDataCommand(mock_query_context)

    result = command.execute(cache=True)

    assert result.queries[0].payload is query_payload
    assert "timing" not in query_payload

    materialized = result.materialize()
    assert materialized["cache_key"] == "cache-key"
    assert "timing" not in materialized["queries"][0]
    assert "timing" not in query_payload


def test_execute_raises_on_error_payload_for_data_results() -> None:
    mock_query_context = Mock(spec=QueryContext)
    mock_query_context.result_type = ChartDataResultType.FULL
    mock_query_context.get_payload_result.return_value = QueryContextExecutionResult(
        queries=(QueryDataResult({"error": "Invalid column name"}, _query_timing()),),
    )

    command = ChartDataCommand(mock_query_context)

    with pytest.raises(ChartDataQueryFailedError) as exc_info:
        command.execute()

    assert "Invalid column name" in str(exc_info.value)


def test_query_result_type_with_multiple_queries_and_mixed_results() -> None:
    """
    Test that result_type='query' handles multiple queries with mixed results.

    Some queries may succeed while others have validation errors.
    All should be returned without raising exceptions.
    """
    # Mock QueryContext with multiple queries
    mock_query_context = Mock(spec=QueryContext)
    mock_query_context.result_type = ChartDataResultType.QUERY
    mock_query_context.get_payload.return_value = {
        "queries": [
            {"query": "SELECT * FROM table1", "language": "sql"},
            {"error": "Missing required field", "language": "sql"},
            {"query": "SELECT * FROM table2", "language": "sql"},
        ]
    }

    command = ChartDataCommand(mock_query_context)

    # Should return all queries without raising
    result = command.run()

    # Verify first query succeeded
    assert result["queries"][0]["query"] == "SELECT * FROM table1"
    assert "error" not in result["queries"][0]

    # Verify second query has error
    assert result["queries"][1]["error"] == "Missing required field"
    assert "query" not in result["queries"][1]

    # Verify third query succeeded
    assert result["queries"][2]["query"] == "SELECT * FROM table2"
    assert "error" not in result["queries"][2]


def test_full_result_type_fails_fast_on_first_error_in_multiple_queries() -> None:
    """
    Test that result_type='full' raises on first error even with multiple queries.

    Ensures fail-fast behavior when multiple queries are present.
    """
    # Mock QueryContext with multiple queries where first has error
    mock_query_context = Mock(spec=QueryContext)
    mock_query_context.result_type = ChartDataResultType.FULL
    mock_query_context.get_payload.return_value = {
        "queries": [
            {"error": "First query failed"},
            {"data": [{"col1": "value1"}]},
        ]
    }

    command = ChartDataCommand(mock_query_context)

    # Should raise on first error without processing remaining queries
    with pytest.raises(ChartDataQueryFailedError) as exc_info:
        command.run()

    assert "First query failed" in str(exc_info.value)


def _validation_failure_context() -> tuple[Mock, QueryObjectValidationError]:
    """A data request whose query failed validation while it ran."""
    cause = QueryObjectValidationError("Semantic IN/NOT IN filters cannot be empty.")
    payload = {"error": QueryObjectValidationMessage(cause)}
    query_context = Mock(spec=QueryContext)
    query_context.result_type = ChartDataResultType.FULL
    query_context.get_payload.return_value = {"queries": [payload]}
    query_context.get_payload_result.return_value = QueryContextExecutionResult(
        queries=(QueryDataResult(payload, _query_timing()),),
    )
    return query_context, cause


@pytest.mark.parametrize("entry", ["run", "execute"])
def test_validation_failure_raises_typed_error(entry: str) -> None:
    """A query that failed validation keeps that category and its cause."""
    query_context, cause = _validation_failure_context()

    with pytest.raises(ChartDataQueryValidationError) as exc_info:
        getattr(ChartDataCommand(query_context), entry)()

    assert isinstance(exc_info.value, ChartDataQueryFailedError)
    assert exc_info.value.__cause__ is cause
    assert str(exc_info.value) == ("Error: Semantic IN/NOT IN filters cannot be empty.")


@pytest.mark.parametrize("entry", ["run", "execute"])
def test_other_query_failure_stays_untyped(entry: str) -> None:
    """Database and other failures keep the plain query-failed error."""
    query_context = Mock(spec=QueryContext)
    query_context.result_type = ChartDataResultType.FULL
    query_context.get_payload.return_value = {"queries": [{"error": "timeout"}]}
    query_context.get_payload_result.return_value = QueryContextExecutionResult(
        queries=(QueryDataResult({"error": "timeout"}, _query_timing()),),
    )

    with pytest.raises(ChartDataQueryFailedError) as exc_info:
        getattr(ChartDataCommand(query_context), entry)()

    assert type(exc_info.value) is ChartDataQueryFailedError


def test_query_result_type_returns_validation_failure() -> None:
    """Query-only requests still return a validation failure in the payload."""
    query_context, _ = _validation_failure_context()
    query_context.result_type = ChartDataResultType.QUERY

    result = ChartDataCommand(query_context).run()

    assert result["queries"][0]["error"] == (
        "Semantic IN/NOT IN filters cannot be empty."
    )


def test_get_query_catches_parsing_error() -> None:
    """
    Test that _get_query() catches SupersetParseError and returns both SQL and error.

    When SQL generation succeeds but optimization/parsing fails:
    - SQL has already been compiled (stored in error.extra['sql'])
    - Error message describes the parsing failure
    - Both should be returned to the frontend for display
    """
    from superset.common.query_actions import _get_query
    from superset.common.query_object import QueryObject
    from superset.exceptions import SupersetParseError

    # Create mock query_context and query_obj
    mock_query_context = Mock()
    mock_query_obj = Mock(spec=QueryObject)

    # Create SupersetParseError with SQL in error.extra
    parse_error = SupersetParseError(
        sql="SELECT SUM ( Open",  # SQL was generated before parsing failed
        engine="postgresql",
        message="Error parsing near 'Open' at line 1:17",
        line=1,
        column=17,
    )

    # Mock _get_datasource and datasource.get_query_str to raise the error
    with patch("superset.common.query_actions._get_datasource") as mock_get_ds:
        mock_datasource = Mock()
        mock_datasource.query_language = "sql"
        # SQL is compiled through get_query_str_extended so the datasource's
        # applied/rejected filter columns survive into the payload; the parse
        # error surfaces from there.
        mock_datasource.get_query_str_extended.side_effect = parse_error
        mock_get_ds.return_value = mock_datasource

        # GREEN: Exception is caught, values returned (new behavior after fix)
        result = _get_query(mock_query_context, mock_query_obj, False)

        # Should return both query (from error.extra['sql']) and error message
        assert result["query"] == "SELECT SUM ( Open"
        assert result["error"] == "Error parsing near 'Open' at line 1:17"
        assert result["language"] == "sql"


def test_get_query_handles_parsing_error_with_missing_sql_key() -> None:
    """
    Test _get_query() when error.extra exists but 'sql' key is missing.

    Edge case: error.extra = {"other_field": "value"} with no 'sql' key.
    Should NOT set result["query"] - prevents null from reaching TypeScript.
    Should still return error message for display.

    Ensures defensive programming when extracting SQL from exception extra data.
    """
    from superset.common.query_actions import _get_query
    from superset.common.query_object import QueryObject
    from superset.exceptions import SupersetParseError

    mock_query_context = Mock()
    mock_query_obj = Mock(spec=QueryObject)

    parse_error = SupersetParseError(
        sql="SELECT * FROM table",
        message="Parsing error occurred",
    )
    # Mock error.extra to NOT have sql key
    parse_error.error.extra = {"other_field": "some_value"}

    with patch("superset.common.query_actions._get_datasource") as mock_get_ds:
        mock_datasource = Mock()
        mock_datasource.query_language = "sql"
        # SQL is compiled through get_query_str_extended so the datasource's
        # applied/rejected filter columns survive into the payload; the parse
        # error surfaces from there.
        mock_datasource.get_query_str_extended.side_effect = parse_error
        mock_get_ds.return_value = mock_datasource

        result = _get_query(mock_query_context, mock_query_obj, False)

        assert "query" not in result
        assert result["error"] == "Parsing error occurred"
        assert result["language"] == "sql"


def test_get_query_handles_parsing_error_with_null_sql_value() -> None:
    """
    Test _get_query() when error.extra has 'sql': None explicitly set.

    Edge case: error.extra = {"sql": None} with sql key present but value is None.
    Should NOT set result["query"] - prevents null from reaching TypeScript.
    Should still return error message for display.

    Ensures defensive programming when extracting SQL from exception extra data.
    """
    from superset.common.query_actions import _get_query
    from superset.common.query_object import QueryObject
    from superset.exceptions import SupersetParseError

    mock_query_context = Mock()
    mock_query_obj = Mock(spec=QueryObject)

    parse_error = SupersetParseError(
        sql="SELECT * FROM table",
        message="Parsing error occurred",
    )
    # Mock error.extra to have sql key with None value
    parse_error.error.extra = {"sql": None}

    with patch("superset.common.query_actions._get_datasource") as mock_get_ds:
        mock_datasource = Mock()
        mock_datasource.query_language = "sql"
        # SQL is compiled through get_query_str_extended so the datasource's
        # applied/rejected filter columns survive into the payload; the parse
        # error surfaces from there.
        mock_datasource.get_query_str_extended.side_effect = parse_error
        mock_get_ds.return_value = mock_datasource

        result = _get_query(mock_query_context, mock_query_obj, False)

        assert "query" not in result
        assert result["error"] == "Parsing error occurred"
        assert result["language"] == "sql"


@pytest.mark.parametrize("entry", ["run", "execute"])
def test_database_error_while_building_the_query_is_a_failed_query(entry: str) -> None:
    """
    A connection failure while the query is being built -- a virtual dataset's
    default-schema lookup connects -- is reported as a failed query (a 400),
    not left to escape as an unexpected server error (an HTML 500).
    """
    from sqlalchemy.exc import OperationalError

    mock_query_context = Mock(spec=QueryContext)
    mock_query_context.result_type = ChartDataResultType.FULL
    error = OperationalError(
        "connect", {}, Exception("Incorrect username or password was specified.")
    )
    mock_query_context.get_payload.side_effect = error
    mock_query_context.get_payload_result.side_effect = error
    database = Mock()
    database.db_engine_spec.extract_error_message.return_value = (
        "Incorrect username or password was specified."
    )
    mock_query_context.datasource = Mock(database=database)

    with pytest.raises(ChartDataQueryFailedError) as excinfo:
        getattr(ChartDataCommand(mock_query_context), entry)()

    assert "Incorrect username or password" in excinfo.value.message


@pytest.mark.parametrize("entry", ["run", "execute"])
def test_mssql_resource_governor_error_is_a_failed_query_not_a_500(
    entry: str,
) -> None:
    """
    SQL Server error 10928 ("The request limit for the database is %d and
    has been reached") means the database's own resource governor rejected
    a connection, a capacity limit on the database side, not a Superset bug.
    pymssql raises it unwrapped, so it would otherwise escape the existing
    ``except SQLAlchemyError`` handling as an unhandled 500.
    """

    class FakeMssqlDriverError(Exception):
        pass

    # pymssql is an optional extra and may not be installed in every test
    # environment, so the fake exception's module is set directly rather
    # than importing the real driver -- the fix matches on module name and
    # message, not on the real exception type.
    FakeMssqlDriverError.__module__ = "pymssql"

    error = FakeMssqlDriverError(
        '(10928, "The request limit for the database is 400 and has been '
        "reached. See 'http://go.microsoft.com/fwlink/?LinkId=267637' for "
        "assistance. DB-Lib error message 20018, severity 17:\\nGeneral "
        'SQL Server error: Check messages from the SQL Server\\n")'
    )

    mock_query_context = Mock(spec=QueryContext)
    mock_query_context.result_type = ChartDataResultType.FULL
    mock_query_context.get_payload.side_effect = error
    mock_query_context.get_payload_result.side_effect = error
    database = Mock()
    database.db_engine_spec.extract_error_message.return_value = (
        "mssql error: The request limit for the database is 400 and has been reached."
    )
    mock_query_context.datasource = Mock(database=database)

    with pytest.raises(ChartDataQueryFailedError) as excinfo:
        getattr(ChartDataCommand(mock_query_context), entry)()

    assert "request limit for the database" in excinfo.value.message


@pytest.mark.parametrize("entry", ["run", "execute"])
def test_unrecognized_non_sqlalchemy_error_still_propagates(entry: str) -> None:
    """
    Only the recognized MSSQL resource-governor signature is converted to a
    typed failed-query error; any other non-``SQLAlchemyError`` exception
    raised while building the query must keep propagating unchanged, so real
    bugs are not accidentally swallowed as failed queries.
    """

    class SomeOtherDriverError(Exception):
        pass

    SomeOtherDriverError.__module__ = "pymssql"
    error = SomeOtherDriverError("totally unrelated failure")

    mock_query_context = Mock(spec=QueryContext)
    mock_query_context.result_type = ChartDataResultType.FULL
    mock_query_context.get_payload.side_effect = error
    mock_query_context.get_payload_result.side_effect = error
    mock_query_context.datasource = Mock(database=Mock())

    with pytest.raises(SomeOtherDriverError):
        getattr(ChartDataCommand(mock_query_context), entry)()


@pytest.mark.parametrize("entry", ["run", "execute"])
def test_resource_limit_text_from_another_driver_propagates(entry: str) -> None:
    error = RuntimeError("The request limit for the database is 400 (10928)")
    ctx = Mock(spec=QueryContext)
    ctx.get_payload.side_effect = ctx.get_payload_result.side_effect = error
    with pytest.raises(RuntimeError):
        getattr(ChartDataCommand(ctx), entry)()

# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# \"License\"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# \"AS IS\" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
"""Unit tests for SQL Lab Streaming CSV Export Command."""

import csv
import io
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest
from flask import g
from jinja2.exceptions import TemplateSyntaxError
from pytest_mock import MockerFixture

from superset.commands.sql_lab.export import SqlResultExportCommand
from superset.commands.sql_lab.streaming_export_command import (
    StreamingSqlResultExportCommand,
)
from superset.errors import SupersetErrorType
from superset.exceptions import SupersetErrorException, SupersetSecurityException
from superset.sqllab.limiting_factor import LimitingFactor
from superset.utils.core import get_username


def _setup_sqllab_mocks(
    mocker: MockerFixture, mock_query: MagicMock
) -> tuple[MagicMock, MagicMock]:
    """Set up common mocks for SQL Lab streaming export tests."""
    mock_db_base = mocker.patch("superset.commands.streaming_export.base.db")
    mock_session = MagicMock()
    mock_db_base.session.return_value.__enter__.return_value = mock_session
    mock_session.merge.return_value = mock_query.database

    mock_db_sqllab = mocker.patch(
        "superset.commands.sql_lab.streaming_export_command.db"
    )
    mock_query_result = mock_db_sqllab.session.query.return_value.filter_by.return_value
    mock_query_result.one_or_none.return_value = mock_query

    return mock_db_base, mock_session


@pytest.fixture
def mock_query():
    """Create a mock SQL Lab query."""
    query = MagicMock()
    query.client_id = "test_client_123"
    query.select_sql = None
    query.executed_sql = "SELECT * FROM test_table"
    query.limiting_factor = LimitingFactor.NOT_LIMITED
    query.catalog = None
    query.schema = "public"
    query.database = MagicMock()
    query.database.db_engine_spec = MagicMock()
    query.database.db_engine_spec.engine = "postgresql"
    query.database.mutate_sql_based_on_config.side_effect = lambda sql_, **kwargs: sql_
    query.raise_for_results_access = MagicMock()
    return query


@pytest.fixture
def mock_result_proxy():
    """Create a mock database result proxy."""
    result = MagicMock()
    result.keys.return_value = ["id", "name", "value"]
    result.fetchmany.side_effect = [
        [(1, "test1", 100), (2, "test2", 200)],
        [(3, "test3", 300)],
        [],
    ]
    return result


def test_streaming_sql_result_export_command_init():
    """Test command initialization."""
    command = StreamingSqlResultExportCommand("client_123", chunk_size=500)

    assert command._client_id == "client_123"
    assert command._chunk_size == 500
    assert command._query is None


def test_streaming_sql_result_export_command_default_chunk_size():
    """Test command uses default chunk size."""
    command = StreamingSqlResultExportCommand("client_123")

    assert command._chunk_size == 1000


@patch("superset.commands.sql_lab.streaming_export_command.db")
def test_validate_query_not_found(mock_db):
    """Test validate raises exception when query is not found."""
    mock_query_result = mock_db.session.query.return_value.filter_by.return_value
    mock_query_result.one_or_none.return_value = None

    command = StreamingSqlResultExportCommand("nonexistent_client")

    with pytest.raises(SupersetErrorException) as exc_info:
        command.validate()

    assert exc_info.value.error.error_type == SupersetErrorType.RESULTS_BACKEND_ERROR
    assert exc_info.value.status == 404


@patch("superset.commands.sql_lab.streaming_export_command.db")
def test_validate_access_denied(mock_db, mock_query):
    """Test validate raises exception when access is denied."""
    mock_query_result = mock_db.session.query.return_value.filter_by.return_value
    mock_query_result.one_or_none.return_value = mock_query
    mock_query.raise_for_results_access.side_effect = SupersetSecurityException(
        Mock(message="Access denied")
    )

    command = StreamingSqlResultExportCommand("test_client_123")

    with pytest.raises(SupersetErrorException) as exc_info:
        command.validate()

    assert (
        exc_info.value.error.error_type == SupersetErrorType.QUERY_SECURITY_ACCESS_ERROR
    )
    assert exc_info.value.status == 403


@patch("superset.commands.sql_lab.streaming_export_command.db")
def test_validate_jinja_template_error(mock_db, mock_query):
    """Test validate converts a Jinja TemplateError into a 400 error."""
    mock_query_result = mock_db.session.query.return_value.filter_by.return_value
    mock_query_result.one_or_none.return_value = mock_query
    mock_query.raise_for_results_access.side_effect = TemplateSyntaxError(
        "unexpected end of template", lineno=1
    )

    command = StreamingSqlResultExportCommand("test_client_123")

    with pytest.raises(SupersetErrorException) as exc_info:
        command.validate()

    assert exc_info.value.error.error_type == SupersetErrorType.GENERIC_COMMAND_ERROR
    assert exc_info.value.status == 400


@patch("superset.commands.sql_lab.streaming_export_command.db")
def test_validate_success(mock_db, mock_query):
    """Test successful validation."""
    mock_query_result = mock_db.session.query.return_value.filter_by.return_value
    mock_query_result.one_or_none.return_value = mock_query

    command = StreamingSqlResultExportCommand("test_client_123")
    command.validate()
    assert command._query is None
    mock_query.raise_for_results_access.assert_called_once()


def test_csv_generation_with_select_sql(mocker, mock_query, mock_result_proxy):
    """Test CSV generation when query has select_sql."""
    mock_query.select_sql = "SELECT * FROM test WHERE id > 0"
    mock_query.executed_sql = None

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

    mock_connection = MagicMock()
    mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
        mock_result_proxy
    )
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection
    mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
        mock_engine
    )

    command = StreamingSqlResultExportCommand("test_client_123", chunk_size=2)
    command.validate()

    csv_generator_callable = command.run()
    generator = csv_generator_callable()
    chunks = list(generator)

    csv_data = "".join(chunks)
    lines = [line.strip() for line in csv_data.strip().split("\n")]

    assert len(lines) == 4
    assert lines[0] == "id,name,value"
    assert "1,test1,100" in csv_data
    assert "2,test2,200" in csv_data
    assert "3,test3,300" in csv_data


@patch("superset.commands.sql_lab.streaming_export_command.SQLScript")
@pytest.mark.parametrize(
    ("limiting_factor", "query_limit", "expected_rows"),
    [
        (LimitingFactor.QUERY, 2, 2),
        (LimitingFactor.MEMORY, 2, 2),
        (LimitingFactor.MEMORY, None, 3),
    ],
)
def test_csv_generation_with_executed_sql_and_limit(
    mock_sqlscript: MagicMock,
    mocker: MockerFixture,
    mock_query: MagicMock,
    mock_result_proxy: MagicMock,
    limiting_factor: LimitingFactor,
    query_limit: int | None,
    expected_rows: int,
) -> None:
    """Test CSV generation with executed_sql and applies limit."""
    mock_query.select_sql = None
    mock_query.executed_sql = "SELECT * FROM test LIMIT 3"
    mock_query.limit = query_limit
    mock_query.limiting_factor = limiting_factor

    mock_statement = Mock()
    mock_statement.get_limit_value.return_value = 3
    mock_script_instance = Mock()
    mock_script_instance.statements = [mock_statement]
    mock_sqlscript.return_value = mock_script_instance

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

    mock_result = MagicMock()
    mock_result.keys.return_value = ["id", "name"]
    mock_result.fetchmany.side_effect = [
        [(1, "test1"), (2, "test2"), (3, "test3")],
        [],
    ]

    mock_connection = MagicMock()
    mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
        mock_result
    )
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection
    mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
        mock_engine
    )

    command = StreamingSqlResultExportCommand("test_client_123", chunk_size=10)
    command.validate()

    csv_generator_callable = command.run()
    generator = csv_generator_callable()
    csv_data = "".join(generator)

    lines = [line.strip() for line in csv_data.strip().split("\n")]
    assert lines == ["id,name"] + [f"{n},test{n}" for n in range(1, expected_rows + 1)]


def test_csv_generation_with_special_characters(mocker, mock_query):
    """Test CSV generation properly escapes special characters."""
    mock_query.select_sql = "SELECT * FROM test"

    mock_result = MagicMock()
    mock_result.keys.return_value = ["text", "description"]
    mock_result.fetchmany.side_effect = [
        [('Text with "quotes"', "Line\nbreak"), ("Comma,value", "Tab\tchar")],
        [],
    ]

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

    mock_connection = MagicMock()
    mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
        mock_result
    )
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection
    mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
        mock_engine
    )

    command = StreamingSqlResultExportCommand("test_client_123")
    command.validate()

    csv_generator_callable = command.run()
    generator = csv_generator_callable()
    csv_data = "".join(generator)

    assert '"Text with ""quotes"""' in csv_data  # Quotes doubled
    assert "Line\nbreak" in csv_data
    assert '"Comma,value"' in csv_data
    assert "Tab\tchar" in csv_data


def test_limiting_factor_dropdown(mocker, mock_query):
    """Test limit adjustment for DROPDOWN limiting factor."""
    mock_query.select_sql = None
    mock_query.executed_sql = "SELECT * FROM test LIMIT 101"
    mock_query.limiting_factor = LimitingFactor.DROPDOWN

    with patch(
        "superset.commands.sql_lab.streaming_export_command.SQLScript"
    ) as mock_sqlscript:
        mock_statement = Mock()
        mock_statement.get_limit_value.return_value = 101
        mock_script_instance = Mock()
        mock_script_instance.statements = [mock_statement]
        mock_sqlscript.return_value = mock_script_instance

        mock_result = MagicMock()
        mock_result.keys.return_value = ["id"]
        mock_result.fetchmany.side_effect = [[(i,) for i in range(101)], []]

        mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

        mock_connection = MagicMock()
        mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
            mock_result
        )
        mock_connection.__enter__.return_value = mock_connection
        mock_connection.__exit__.return_value = None

        mock_engine = MagicMock()
        mock_engine.connect.return_value = mock_connection
        mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
            mock_engine
        )

        command = StreamingSqlResultExportCommand("test_client_123", chunk_size=200)
        command.validate()

        csv_generator_callable = command.run()
        generator = csv_generator_callable()
        csv_data = "".join(generator)

        lines = [line.strip() for line in csv_data.strip().split("\n")]
        assert len(lines) == 101


@pytest.mark.parametrize(
    ("limiting_factor", "expected_limit"),
    [
        # Memory-truncated results ran with the increased limit, like DROPDOWN.
        (LimitingFactor.MEMORY, 100),
        (LimitingFactor.DROPDOWN, 100),
        (LimitingFactor.NOT_LIMITED, 101),
    ],
)
def test_row_limit_drops_probe_row_for_memory_truncated_results(
    mocker: MockerFixture,
    mock_query: MagicMock,
    limiting_factor: LimitingFactor,
    expected_limit: int,
) -> None:
    """
    A result cut short by an engine fetch memory cap was executed with the
    increased (limit + 1) SQL limit, so the export drops the probe row.
    """
    mock_query.executed_sql = "SELECT * FROM test LIMIT 101"
    mock_query.limiting_factor = limiting_factor
    _setup_sqllab_mocks(mocker, mock_query)
    command = StreamingSqlResultExportCommand("test_client_123")
    command.validate()

    assert command._get_row_limit() == expected_limit


def test_limiting_factor_query_and_dropdown(mocker, mock_query):
    """Test limit adjustment for QUERY_AND_DROPDOWN limiting factor."""
    mock_query.select_sql = None
    mock_query.executed_sql = "SELECT * FROM test LIMIT 51"
    mock_query.limiting_factor = LimitingFactor.QUERY_AND_DROPDOWN

    with patch(
        "superset.commands.sql_lab.streaming_export_command.SQLScript"
    ) as mock_sqlscript:
        mock_statement = Mock()
        mock_statement.get_limit_value.return_value = 51
        mock_script_instance = Mock()
        mock_script_instance.statements = [mock_statement]
        mock_sqlscript.return_value = mock_script_instance

        mock_result = MagicMock()
        mock_result.keys.return_value = ["id"]
        mock_result.fetchmany.side_effect = [[(i,) for i in range(51)], []]

        mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

        mock_connection = MagicMock()
        mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
            mock_result
        )
        mock_connection.__enter__.return_value = mock_connection
        mock_connection.__exit__.return_value = None

        mock_engine = MagicMock()
        mock_engine.connect.return_value = mock_connection
        mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
            mock_engine
        )

        command = StreamingSqlResultExportCommand("test_client_123", chunk_size=100)
        command.validate()

        csv_generator_callable = command.run()
        generator = csv_generator_callable()
        csv_data = "".join(generator)

        lines = [line.strip() for line in csv_data.strip().split("\n")]
        assert len(lines) == 51


def test_empty_result_set(mocker, mock_query):
    """Test CSV generation with empty result set."""
    mock_query.select_sql = "SELECT * FROM empty_table"

    mock_result = MagicMock()
    mock_result.keys.return_value = ["col1", "col2"]
    mock_result.fetchmany.side_effect = [[]]

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

    mock_connection = MagicMock()
    mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
        mock_result
    )
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection
    mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
        mock_engine
    )

    command = StreamingSqlResultExportCommand("test_client_123")
    command.validate()

    csv_generator_callable = command.run()
    generator = csv_generator_callable()
    csv_data = "".join(generator)

    lines = [line.strip() for line in csv_data.strip().split("\n")]
    assert len(lines) == 1
    assert lines[0] == "col1,col2"


def test_error_handling_yields_error_marker(mocker, mock_query):
    """Test that exceptions are caught and error marker is yielded."""
    mock_query.select_sql = "SELECT * FROM test"

    mock_db_base = mocker.patch("superset.commands.streaming_export.base.db")
    mock_session = MagicMock()
    mock_db_base.session.return_value.__enter__.return_value = mock_session
    mock_query.database.get_sqla_engine.side_effect = Exception(
        "Database connection failed"
    )

    mock_db_sqllab = mocker.patch(
        "superset.commands.sql_lab.streaming_export_command.db"
    )
    mock_query_result = mock_db_sqllab.session.query.return_value.filter_by.return_value
    mock_query_result.one_or_none.return_value = mock_query

    command = StreamingSqlResultExportCommand("test_client_123")
    command.validate()

    csv_generator_callable = command.run()
    generator = csv_generator_callable()
    chunks = list(generator)

    error_output = "".join(chunks)
    assert "__STREAM_ERROR__" in error_output
    assert "Export failed" in error_output


def test_connection_is_closed_after_streaming(mocker, mock_query, mock_result_proxy):
    """Test that database connection is properly closed."""
    mock_query.select_sql = "SELECT * FROM test"

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

    mock_connection = MagicMock()
    mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
        mock_result_proxy
    )
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection
    mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
        mock_engine
    )

    command = StreamingSqlResultExportCommand("test_client_123")
    command.validate()

    csv_generator_callable = command.run()
    generator = csv_generator_callable()
    list(generator)

    # With context managers, __exit__ is called to cleanup the connection
    mock_connection.__exit__.assert_called_once()


def test_streaming_execution_options_enabled(mocker, mock_query, mock_result_proxy):
    """Test that streaming execution options are enabled."""
    mock_query.select_sql = "SELECT * FROM test"

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

    mock_connection = MagicMock()
    mock_execution_options = Mock()
    mock_connection.execution_options.return_value = mock_execution_options
    mock_execution_options.exec_driver_sql.return_value = mock_result_proxy
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection
    mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
        mock_engine
    )

    command = StreamingSqlResultExportCommand("test_client_123")
    command.validate()

    csv_generator_callable = command.run()
    generator = csv_generator_callable()
    list(generator)

    mock_connection.execution_options.assert_called_once_with(
        stream_results=True, no_parameters=True
    )


@patch("superset.commands.streaming_export.base.logger")
def test_completion_logging(mock_logger, mocker, mock_query, mock_result_proxy):
    """Test that completion is logged with metrics."""
    mock_query.select_sql = "SELECT * FROM test"

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

    mock_connection = MagicMock()
    mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
        mock_result_proxy
    )
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection
    mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
        mock_engine
    )

    command = StreamingSqlResultExportCommand("test_client_123")
    command.validate()

    csv_generator_callable = command.run()
    generator = csv_generator_callable()
    list(generator)

    assert mock_logger.info.called
    log_message = str(mock_logger.info.call_args)
    assert "Streaming CSV completed" in log_message
    assert "rows" in log_message


def test_null_values_handling(mocker, mock_query):
    """Test CSV generation handles NULL values correctly."""
    mock_query.select_sql = "SELECT * FROM test"

    mock_result = MagicMock()
    mock_result.keys.return_value = ["id", "name", "value"]
    mock_result.fetchmany.side_effect = [
        [(1, None, 100), (2, "test", None), (None, None, None)],
        [],
    ]

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

    mock_connection = MagicMock()
    mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
        mock_result
    )
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection
    mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
        mock_engine
    )

    command = StreamingSqlResultExportCommand("test_client_123")
    command.validate()

    csv_generator_callable = command.run()
    generator = csv_generator_callable()
    csv_data = "".join(generator)

    lines = [line.strip() for line in csv_data.strip().split("\n")]
    assert len(lines) == 4
    assert "1,,100" in csv_data
    assert "2,test," in csv_data
    assert ",," in csv_data


def test_catalog_and_schema_passed_to_engine(mocker, mock_query, mock_result_proxy):
    """Test that catalog and schema are forwarded to get_sqla_engine.

    Prequeries (e.g. SET search_path for PostgreSQL) are now run automatically
    via a connect event listener registered inside get_sqla_engine, not by the
    streaming command itself.
    """
    mock_query.select_sql = "SELECT * FROM test"
    mock_query.catalog = "my_catalog"
    mock_query.schema = "my_schema"

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

    mock_connection = MagicMock()
    mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
        mock_result_proxy
    )
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection
    mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
        mock_engine
    )

    command = StreamingSqlResultExportCommand("test_client_123")
    command.validate()

    list(command.run()())

    mock_query.database.get_sqla_engine.assert_called_once_with(
        catalog="my_catalog",
        schema="my_schema",
    )


def test_csv_export_config_custom_separator(mocker, mock_query) -> None:
    """
    Test that streaming CSV export respects CSV_EXPORT config
    for custom separator (sep).

    This is a regression test for GitHub issue #32371.
    """
    mock_query.select_sql = "SELECT * FROM test"

    mock_result = MagicMock()
    mock_result.keys.return_value = ["id", "name"]
    mock_result.fetchmany.side_effect = [
        [(1, "Alice"), (2, "Bob")],
        [],
    ]

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

    mock_connection = MagicMock()
    mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
        mock_result
    )
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection
    mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
        mock_engine
    )

    # Mock the app config to use semicolon separator
    mocker.patch.dict(
        "superset.commands.streaming_export.base.app.config",
        {"CSV_EXPORT": {"sep": ";", "encoding": "utf-8"}},
    )

    command = StreamingSqlResultExportCommand("test_client_123")
    command.validate()

    csv_generator_callable = command.run()
    generator = csv_generator_callable()
    csv_data = "".join(generator)

    # With sep=";", columns should be separated by semicolon
    assert "id;name" in csv_data
    assert "1;Alice" in csv_data
    assert "2;Bob" in csv_data


def test_csv_export_config_custom_decimal(mocker, mock_query) -> None:
    """
    Test that streaming CSV export respects CSV_EXPORT config
    for custom decimal separator.

    This is a regression test for GitHub issue #32371.
    """
    mock_query.select_sql = "SELECT * FROM test"

    mock_result = MagicMock()
    mock_result.keys.return_value = ["id", "price"]
    mock_result.fetchmany.side_effect = [
        [(1, 12.34), (2, 56.78)],
        [],
    ]

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

    mock_connection = MagicMock()
    mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
        mock_result
    )
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection
    mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
        mock_engine
    )

    # Mock the app config to use comma as decimal separator
    mocker.patch.dict(
        "superset.commands.streaming_export.base.app.config",
        {"CSV_EXPORT": {"sep": ";", "decimal": ",", "encoding": "utf-8"}},
    )

    command = StreamingSqlResultExportCommand("test_client_123")
    command.validate()

    csv_generator_callable = command.run()
    generator = csv_generator_callable()
    csv_data = "".join(generator)

    # With decimal=",", float values should use comma
    assert "12,34" in csv_data
    assert "56,78" in csv_data


def test_csv_export_config_combined_sep_and_decimal(mocker, mock_query) -> None:
    """
    Test that streaming CSV export respects both sep and decimal from CSV_EXPORT.

    This is a regression test for GitHub issue #32371.
    """
    mock_query.select_sql = "SELECT * FROM test"

    mock_result = MagicMock()
    mock_result.keys.return_value = ["id", "name", "price"]
    mock_result.fetchmany.side_effect = [
        [(1, "Widget", 99.99), (2, "Gadget", 149.50)],
        [],
    ]

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

    mock_connection = MagicMock()
    mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
        mock_result
    )
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection
    mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
        mock_engine
    )

    # Mock the app config to use European format
    mocker.patch.dict(
        "superset.commands.streaming_export.base.app.config",
        {"CSV_EXPORT": {"sep": ";", "decimal": ",", "encoding": "utf-8"}},
    )

    command = StreamingSqlResultExportCommand("test_client_123")
    command.validate()

    csv_generator_callable = command.run()
    generator = csv_generator_callable()
    csv_data = "".join(generator)

    # Verify header uses semicolon separator
    assert "id;name;price" in csv_data
    # Verify data uses semicolon separator and comma decimal
    assert "1;Widget;99,99" in csv_data
    assert ";149,5" in csv_data


def test_csv_export_config_custom_decimal_for_decimal_type(mocker, mock_query) -> None:
    """
    Streaming CSV export must respect the custom decimal separator for
    ``decimal.Decimal`` values too — SQLAlchemy commonly returns NUMERIC /
    DECIMAL columns as ``Decimal`` rather than ``float``.

    Regression test for GitHub issue #32371 / PR #38170 review feedback.
    """
    mock_query.select_sql = "SELECT * FROM test"

    mock_result = MagicMock()
    mock_result.keys.return_value = ["id", "price"]
    mock_result.fetchmany.side_effect = [
        [(1, Decimal("12.34")), (2, Decimal("56.78"))],
        [],
    ]

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

    mock_connection = MagicMock()
    mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
        mock_result
    )
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection
    mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
        mock_engine
    )

    mocker.patch.dict(
        "superset.commands.streaming_export.base.app.config",
        {"CSV_EXPORT": {"sep": ";", "decimal": ",", "encoding": "utf-8"}},
    )

    command = StreamingSqlResultExportCommand("test_client_123")
    command.validate()

    csv_generator_callable = command.run()
    generator = csv_generator_callable()
    csv_data = "".join(generator)

    # Decimal values must be formatted with the custom separator, not left
    # with the default ``.`` which would slip through a ``float``-only check.
    assert "1;12,34" in csv_data
    assert "2;56,78" in csv_data
    assert "12.34" not in csv_data
    assert "56.78" not in csv_data


def test_streaming_export_applies_sql_mutator(mocker, mock_query, mock_result_proxy):
    """
    Regression for apache/superset#40465: the non-streaming SQL execution
    path (Database._execute_sql_with_mutation_and_logging, used by get_df())
    calls Database.mutate_sql_based_on_config on every statement before
    executing it -- that's the hook a deployment's SQL_QUERY_MUTATOR runs
    through (e.g. to strip a trailing semicolon some engines' HTTP endpoints
    reject, per the issue's Trino repro). _execute_query_and_stream sends
    the raw SQL straight to engine.connect().exec_driver_sql(sql) instead,
    bypassing it entirely.
    """
    mock_query.select_sql = None
    mock_query.executed_sql = "SELECT * FROM test_table;"
    mock_query.limiting_factor = LimitingFactor.NOT_LIMITED

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)
    mock_query.database.mutate_sql_based_on_config.side_effect = (
        lambda sql_, is_split=False: sql_.rstrip(";")
    )

    mock_connection = MagicMock()
    mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
        mock_result_proxy
    )
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection
    mock_query.database.get_sqla_engine.return_value.__enter__.return_value = (
        mock_engine
    )

    command = StreamingSqlResultExportCommand("test_client_123", chunk_size=10)
    command.validate()

    csv_generator_callable = command.run()
    list(csv_generator_callable())

    executed_sql = str(
        mock_connection.execution_options.return_value.exec_driver_sql.call_args[0][0]
    )
    assert not executed_sql.rstrip().endswith(";"), (
        "streaming export sent the raw, unmutated SQL to the engine -- "
        "Database.mutate_sql_based_on_config was never called on it"
    )
    # Pin the contract the fix relies on: mutate_sql_based_on_config is
    # called exactly once, with is_split=True -- the complement of the
    # is_split=False mutation applied upstream. Without this, the assertion
    # above still passes with is_split=False (rstrip is idempotent).
    mock_query.database.mutate_sql_based_on_config.assert_called_once_with(
        "SELECT * FROM test_table;", is_split=True
    )


def test_streaming_export_preserves_impersonated_user_context(
    app_context, mocker, mock_query, mock_result_proxy
):
    """
    Covers the other half of apache/superset#40465: the streaming path must
    impersonate the acting user. Database.get_sqla_engine resolves the
    impersonated user through get_effective_user()/get_username(), which read
    g.user, so the deferred generator has to see the same g.user as the code
    that created it. A real, ORM-backed user is also detached by the request
    teardown before the body streams; that case is covered by
    test_streaming_export_reloads_a_detached_acting_user in the chart tests.
    """
    g.user = Mock(username="alice")
    assert get_username() == "alice"

    mock_query.select_sql = None
    mock_query.executed_sql = "SELECT * FROM test_table"
    mock_query.limiting_factor = LimitingFactor.NOT_LIMITED

    mock_db, mock_session = _setup_sqllab_mocks(mocker, mock_query)

    mock_connection = MagicMock()
    mock_connection.execution_options.return_value.exec_driver_sql.return_value = (
        mock_result_proxy
    )
    mock_connection.__enter__.return_value = mock_connection
    mock_connection.__exit__.return_value = None

    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_connection

    seen_usernames = []

    def fake_get_sqla_engine(*args, **kwargs):
        # get_sqla_engine is where Database._get_sqla_engine would call
        # get_effective_user() -> get_username() -> g.user.username in the
        # real (unmocked) implementation; capture what g.user resolves to
        # at the moment this is invoked, from inside the generator's
        # restored app/g context.
        seen_usernames.append(get_username())
        cm = MagicMock()
        cm.__enter__.return_value = mock_engine
        cm.__exit__.return_value = None
        return cm

    mock_query.database.get_sqla_engine.side_effect = fake_get_sqla_engine

    command = StreamingSqlResultExportCommand("test_client_123", chunk_size=10)
    command.validate()

    csv_generator_callable = command.run()
    list(csv_generator_callable())

    assert seen_usernames == ["alice"]


@pytest.mark.parametrize("decimal_separator", [None, ".", ","])
def test_streaming_csv_preserves_fixed_point_decimals(
    decimal_separator: str | None,
) -> None:
    """Streaming CSV retains decimal digits and honors the decimal separator."""
    command: StreamingSqlResultExportCommand = StreamingSqlResultExportCommand(
        "client_id"
    )
    result: MagicMock = MagicMock()
    result.fetchmany.side_effect = [
        [(Decimal("0E-18"), Decimal("-1E-7"), Decimal("1E+30"), Decimal("12.3400"))],
        [],
    ]
    buffer: io.StringIO = io.StringIO()
    writer: Any = csv.writer(buffer, delimiter=";")

    chunks: list[tuple[str, int, int]] = list(
        command._process_rows(result, writer, buffer, None, decimal_separator)
    )

    expected: str = (
        "0.000000000000000000;-0.0000001;1000000000000000000000000000000;12.3400"
    )
    if decimal_separator == ",":
        expected = expected.replace(".", ",")
    assert "".join(chunk[0] for chunk in chunks) == expected + "\r\n"


def test_streaming_decimal_formatting_leaves_other_values_unchanged() -> None:
    """Non-finite decimals and non-decimal values retain their representations."""
    command: StreamingSqlResultExportCommand = StreamingSqlResultExportCommand(
        "client_id"
    )
    values: tuple[Any, ...] = (
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        1,
        1e-7,
        None,
        True,
    )

    formatted: list[Any] = command._format_row_values(values, None)

    assert all(
        actual is original for actual, original in zip(formatted, values, strict=True)
    )


@pytest.mark.parametrize("decimal_separator", [None, ".", ",", "::"])
def test_streaming_non_finite_decimal_csv(decimal_separator: str | None) -> None:
    """Non-finite decimal CSV stays unchanged with custom decimal separators."""
    command: StreamingSqlResultExportCommand = StreamingSqlResultExportCommand(
        "client_id"
    )
    values: tuple[Decimal, ...] = (
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        Decimal("12.3400"),
    )
    buffer: io.StringIO = io.StringIO()
    writer: Any = csv.writer(buffer, delimiter=";")
    writer.writerow(command._format_row_values(values, decimal_separator))
    expected: str = "NaN;Infinity;-Infinity;12.3400\r\n"
    if decimal_separator:
        expected = expected.replace(".", decimal_separator)
    assert buffer.getvalue() == expected


@pytest.mark.parametrize("use_select_sql", [False, True])
@pytest.mark.parametrize(
    "sql, engine",
    [
        ("BEGIN INSERT INTO log VALUES (1) END; SELECT n FROM t", "mssql"),
        ("IF TRUE THEN INSERT INTO log VALUES (1); END IF; SELECT n FROM t", "mysql"),
        ("INSERT INTO log VALUES (1); SELECT n FROM t LIMIT 4", "postgresql"),
        ("IF FALSE THEN SELECT 1; ELSE INSERT INTO t VALUES (1); END IF;", "bigquery"),
        ("IF TRUE THEN SELECT 1; ELSE SELECT 2; END IF;", "bigquery"),
        (
            "IF TRUE THEN SELECT 1; ELSE SELECT 2; END IF; DELETE FROM t WHERE TRUE;",
            "bigquery",
        ),
        (
            "LOAD DATA INTO t FROM FILES(format='CSV', uris=['gs://bucket/data.csv']);",
            "bigquery",
        ),
        (
            "LOAD DATA OVERWRITE t FROM FILES(format='CSV', uris=['gs://bucket/data.csv']);",
            "bigquery",
        ),
    ],
)
def test_streaming_export_rejects_mutating_scripts(
    mocker: MockerFixture,
    mock_query: MagicMock,
    use_select_sql: bool,
    sql: str,
    engine: str,
) -> None:
    """Without stored rows, streaming exports must reject repeated writes."""
    mocker.patch("superset.commands.sql_lab.export.results_backend", None)
    mock_db = mocker.patch("superset.commands.sql_lab.export.db")
    query_result = mock_db.session.query.return_value.filter_by.return_value
    query_result.one_or_none.return_value = mock_query
    mock_query.database.db_engine_spec.engine = engine
    mock_query.select_sql = sql if use_select_sql else None
    mock_query.executed_sql = "SELECT 1" if use_select_sql else sql
    command = StreamingSqlResultExportCommand("client_id")
    command._query = mock_query
    execute = mocker.patch.object(command, "_execute_query_and_stream")

    with pytest.raises(SupersetErrorException, match="modify data or schema") as exc:
        command.run()

    assert exc.value.status == 400
    execute.assert_not_called()
    mock_query.database.get_df.assert_not_called()
    mock_query.database.get_sqla_engine.assert_not_called()

    # The streaming executor's direct SQL accessor must reject it as well.
    with pytest.raises(SupersetErrorException, match="modify data or schema"):
        command._get_sql_and_database()


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
@pytest.mark.parametrize("use_select_sql", [False, True])
@pytest.mark.parametrize(
    "sql, engine",
    [
        ("BEGIN INSERT INTO log VALUES (1) END; SELECT n FROM t", "mssql"),
        ("IF TRUE THEN INSERT INTO log VALUES (1); END IF; SELECT n FROM t", "mysql"),
        ("INSERT INTO log VALUES (1); SELECT n FROM t LIMIT 100001", "postgresql"),
        ("BEGIN INSERT INTO log VALUES (1); SELECT n FROM t; END;", "bigquery"),
        ("IF FALSE THEN SELECT 1; ELSE INSERT INTO t VALUES (1); END IF;", "bigquery"),
        ("IF TRUE THEN SELECT 1; ELSE SELECT 2; END IF;", "bigquery"),
        (
            "IF TRUE THEN SELECT 1; ELSE SELECT 2; END IF; DELETE FROM t WHERE TRUE;",
            "bigquery",
        ),
        (
            "LOAD DATA INTO t FROM FILES(format='CSV', uris=['gs://bucket/data.csv']);",
            "bigquery",
        ),
        (
            "LOAD DATA OVERWRITE t FROM FILES(format='CSV', uris=['gs://bucket/data.csv']);",
            "bigquery",
        ),
    ],
)
def test_streaming_export_buffers_mutating_script_results(
    mocker: MockerFixture,
    mock_query: MagicMock,
    encoding: str,
    use_select_sql: bool,
    sql: str,
    engine: str,
) -> None:
    """Large-limit memory-capped scripts export stored rows, never repeat writes."""
    from superset.commands.streaming_export.base import encode_csv_stream

    mock_query.database.db_engine_spec.engine = engine
    mock_query.select_sql = sql if use_select_sql else None
    mock_query.executed_sql = "SELECT 1" if use_select_sql else sql
    mock_query.limiting_factor = LimitingFactor.MEMORY
    mock_query.limit = 100000
    mock_query.rows = 1
    mock_query.results_key = "key"
    _setup_sqllab_mocks(mocker, mock_query)
    mock_db = mocker.patch("superset.commands.sql_lab.export.db")
    query_result = mock_db.session.query.return_value.filter_by.return_value
    query_result.one_or_none.return_value = mock_query
    backend = mocker.patch(
        "superset.commands.sql_lab.export.results_backend", new_callable=MagicMock
    )
    backend.get.return_value = b"blob"
    mocker.patch(
        "superset.commands.sql_lab.export.utils.zlib_decompress", return_value="{}"
    )
    mocker.patch(
        "superset.commands.sql_lab.export._deserialize_results_payload",
        return_value={"data": [{"n": 1}], "columns": [{"name": "n"}]},
    )
    mocker.patch.dict(
        "superset.commands.sql_lab.export.app.config",
        {"CSV_EXPORT": {"encoding": encoding}},
    )
    command = StreamingSqlResultExportCommand("client_id")
    command.validate()
    execute = mocker.patch.object(command, "_execute_query_and_stream")

    result = b"".join(encode_csv_stream(command.run()(), encoding))

    assert result == "n\n1\n".encode(encoding)
    backend.get.assert_called_once_with("key")
    execute.assert_not_called()
    mock_query.database.get_df.assert_not_called()
    mock_query.database.get_sqla_engine.assert_not_called()


@pytest.mark.parametrize(
    "engine, sql",
    [
        ("mysql", "SHOW TABLES FROM some_schema"),
        ("mysql", "SHOW TABLES"),
        ("postgresql", "SHOW server_version"),
        ("kustokql", "print 1"),
    ],
)
@pytest.mark.parametrize("use_select_sql", [False, True])
@pytest.mark.parametrize("missing_results", ["backend", "key", "blob"])
def test_streaming_export_reruns_non_bigquery_metadata_and_kql_reads(
    mocker: MockerFixture,
    mock_query: MagicMock,
    engine: str,
    sql: str,
    use_select_sql: bool,
    missing_results: str,
) -> None:
    """Opaque reads reach the streaming connection, not the stored-row fallback."""
    backend = mocker.patch(
        "superset.commands.sql_lab.export.results_backend", new_callable=MagicMock
    )
    backend.get.return_value = None
    if missing_results == "backend":
        mocker.patch("superset.commands.sql_lab.export.results_backend", None)
    mock_query.results_key = None if missing_results == "key" else "key"
    mocker.patch.dict(
        "superset.commands.streaming_export.base.app.config", {"CSV_EXPORT": {}}
    )
    mock_query.database.db_engine_spec.engine = engine
    mock_query.select_sql = sql if use_select_sql else None
    mock_query.executed_sql = "SELECT 1" if use_select_sql else sql
    _setup_sqllab_mocks(mocker, mock_query)
    connection = MagicMock()
    result = connection.execution_options.return_value.exec_driver_sql.return_value
    result.keys.return_value = ["n"]
    result.fetchmany.side_effect = [[(1,), (2,)], []]
    engine_mock = (
        mock_query.database.get_sqla_engine.return_value.__enter__.return_value
    )
    engine_mock.connect.return_value.__enter__.return_value = connection
    buffered = mocker.spy(SqlResultExportCommand, "run")
    command = StreamingSqlResultExportCommand("client_id")
    command.validate()

    assert command._get_sql_and_database() == (
        sql,
        mock_query.database,
        mock_query.catalog,
        mock_query.schema,
    )
    assert "".join(command.run()()) == "n\r\n1\r\n2\r\n"
    connection.execution_options.return_value.exec_driver_sql.assert_called_once_with(
        sql
    )
    buffered.assert_not_called()
    mock_query.database.get_df.assert_not_called()


@pytest.mark.parametrize("app", [{"SQL_MAX_ROW": 0}], indirect=True)
@pytest.mark.parametrize(
    "limiting_factor", [LimitingFactor.DROPDOWN, LimitingFactor.MEMORY]
)
def test_streaming_export_preserves_rows_with_zero_query_limit(
    mocker: MockerFixture, mock_query: MagicMock, limiting_factor: LimitingFactor
) -> None:
    """A user LIMIT without a configured row cap has no probe to subtract."""
    from superset.commands.sql_lab.execute import ExecuteSqlCommand
    from superset.sqllab.sqllab_execution_context import SqlJsonExecutionContext

    mock_query.select_sql = None
    mock_query.executed_sql = "SELECT n FROM t LIMIT 4"
    mock_query.database.db_engine_spec.engine = "bigquery"
    mock_query.database.db_engine_spec.get_limit_from_sql.return_value = 4
    context = MagicMock(query=mock_query, database=mock_query.database)
    context.limit = SqlJsonExecutionContext._get_limit_param({})
    ExecuteSqlCommand._set_query_limit(
        MagicMock(_execution_context=context), mock_query.executed_sql
    )
    assert mock_query.limit == 0
    assert mock_query.limiting_factor == LimitingFactor.DROPDOWN
    mock_query.limiting_factor = limiting_factor
    _setup_sqllab_mocks(mocker, mock_query)
    command = StreamingSqlResultExportCommand("client_id")
    command.validate()

    assert command._get_row_limit() == 4


def test_streaming_export_buffers_stored_multi_statement_script(
    mocker: MockerFixture, mock_query: MagicMock
) -> None:
    """A stored script runs its statements on one connection, not a stream."""
    import pandas as pd

    script = "SET @v = 'x';\nSELECT c FROM t WHERE c = @v"
    mock_query.database.db_engine_spec.engine = "mysql"
    mock_query.executed_sql = "SELECT c FROM t WHERE c = @v"
    mock_query.extra = {"executed_script": script}
    mock_query.limit = None
    mock_query.database.get_df.return_value = pd.DataFrame({"c": ["x"]})
    _setup_sqllab_mocks(mocker, mock_query)
    mock_db = mocker.patch("superset.commands.sql_lab.export.db")
    query_result = mock_db.session.query.return_value.filter_by.return_value
    query_result.one_or_none.return_value = mock_query
    mocker.patch("superset.commands.sql_lab.export.results_backend", None)
    mocker.patch.dict("superset.commands.sql_lab.export.app.config", {"CSV_EXPORT": {}})
    command = StreamingSqlResultExportCommand("client_id")
    command.validate()
    execute = mocker.patch.object(command, "_execute_query_and_stream")

    assert "".join(command.run()()) == "c\nx\n"
    mock_query.database.get_df.assert_called_once_with(
        script, mock_query.catalog, mock_query.schema
    )
    execute.assert_not_called()

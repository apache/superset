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
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from superset.errors import SupersetErrorType
from superset.exceptions import SupersetErrorException, SupersetErrorsException
from superset.sqllab.command_status import SqlJsonExecutionStatus
from superset.sqllab.sql_json_executer import (
    ASynchronousSqlJsonExecutor,
    SynchronousSqlJsonExecutor,
)
from superset.utils.core import QueryStatus


def _make_executor(data: dict[str, Any]) -> SynchronousSqlJsonExecutor:
    query_dao = MagicMock()
    get_sql_results_task = MagicMock(return_value=data)
    return SynchronousSqlJsonExecutor(
        query_dao,
        get_sql_results_task,
        timeout_duration_in_seconds=60,
        sqllab_backend_persistence_feature_enable=False,
    )


def _make_execution_context() -> MagicMock:
    execution_context = MagicMock()
    execution_context.query.id = 1
    execution_context.expand_data = False
    execution_context.select_as_cta = False
    return execution_context


def test_execute_raises_400_when_all_errors_are_warnings() -> None:
    """
    All-WARNING rich errors (e.g. a Databricks insufficient-permissions
    error) should surface as a 4xx client error, not a 500.
    """
    data = {
        "status": QueryStatus.FAILED,
        "errors": [
            {
                "message": "Insufficient privileges on Catalog 'foo'.",
                "error_type": "CONNECTION_DATABASE_PERMISSIONS_ERROR",
                "level": "warning",
                "extra": {},
            }
        ],
    }
    executor = _make_executor(data)

    with pytest.raises(SupersetErrorsException) as excinfo:
        executor.execute(_make_execution_context(), "SELECT 1", None)

    assert excinfo.value.status == 400


def test_execute_raises_400_when_errors_are_warning_and_info() -> None:
    """
    A mix of WARNING and INFO errors (no ERROR-level entries) should still
    surface as a 4xx, since nothing in the list indicates a server fault.
    """
    data = {
        "status": QueryStatus.FAILED,
        "errors": [
            {
                "message": "Insufficient privileges on Catalog 'foo'.",
                "error_type": "CONNECTION_DATABASE_PERMISSIONS_ERROR",
                "level": "warning",
                "extra": {},
            },
            {
                "message": "For your information.",
                "error_type": "GENERIC_DB_ENGINE_ERROR",
                "level": "info",
                "extra": {},
            },
        ],
    }
    executor = _make_executor(data)

    with pytest.raises(SupersetErrorsException) as excinfo:
        executor.execute(_make_execution_context(), "SELECT 1", None)

    assert excinfo.value.status == 400


def test_execute_raises_500_when_any_error_is_error_level() -> None:
    """
    Existing behavior is preserved: a single ERROR-level rich error still
    surfaces as a 500.
    """
    data = {
        "status": QueryStatus.FAILED,
        "errors": [
            {
                "message": "Something went wrong.",
                "error_type": "GENERIC_DB_ENGINE_ERROR",
                "level": "error",
                "extra": {},
            },
        ],
    }
    executor = _make_executor(data)

    with pytest.raises(SupersetErrorsException) as excinfo:
        executor.execute(_make_execution_context(), "SELECT 1", None)

    assert excinfo.value.status == 500


def test_execute_raises_422_for_invalid_sql_error() -> None:
    """
    A SupersetParseError (e.g. malformed Jinja in a SQL Lab query) surfaces
    as INVALID_SQL_ERROR at ERROR level, but is a client mistake, not a
    server fault -- it should be a 422, not a 500.
    """
    data = {
        "status": QueryStatus.FAILED,
        "errors": [
            {
                "message": "Error parsing near '{%' at line 1:2",
                "error_type": "INVALID_SQL_ERROR",
                "level": "error",
                "extra": {},
            },
        ],
    }
    executor = _make_executor(data)

    with pytest.raises(SupersetErrorsException) as excinfo:
        executor.execute(_make_execution_context(), "SELECT 1", None)

    assert excinfo.value.status == 422


def test_execute_raises_422_for_syntax_error() -> None:
    """
    A SYNTAX_ERROR rich error is also a client mistake and should be a 422,
    not a 500.
    """
    data = {
        "status": QueryStatus.FAILED,
        "errors": [
            {
                "message": "You have an error in your SQL syntax.",
                "error_type": "SYNTAX_ERROR",
                "level": "error",
                "extra": {},
            },
        ],
    }
    executor = _make_executor(data)

    with pytest.raises(SupersetErrorsException) as excinfo:
        executor.execute(_make_execution_context(), "SELECT 1", None)

    assert excinfo.value.status == 422


def test_execute_raises_500_when_errors_are_mixed_warning_and_error() -> None:
    """
    A mix of WARNING and ERROR still surfaces as a 500: any ERROR wins.
    """
    data = {
        "status": QueryStatus.FAILED,
        "errors": [
            {
                "message": "Insufficient privileges on Catalog 'foo'.",
                "error_type": "CONNECTION_DATABASE_PERMISSIONS_ERROR",
                "level": "warning",
                "extra": {},
            },
            {
                "message": "Something went wrong.",
                "error_type": "GENERIC_DB_ENGINE_ERROR",
                "level": "error",
                "extra": {},
            },
        ],
    }
    executor = _make_executor(data)

    with pytest.raises(SupersetErrorsException) as excinfo:
        executor.execute(_make_execution_context(), "SELECT 1", None)

    assert excinfo.value.status == 500


@pytest.mark.parametrize(
    "error", [NotImplementedError(), ConnectionError("the result backend is gone")]
)
def test_async_execute_ignores_a_task_that_cannot_be_forgotten(
    mocker: MockerFixture, error: Exception
) -> None:
    """The query is on the queue by then, so it is reported as running."""
    mocker.patch("superset.sqllab.sql_json_executer.get_username", return_value="user")
    get_sql_results = MagicMock()
    get_sql_results.delay.return_value.forget.side_effect = error
    context = MagicMock()
    context.query.id = 1
    context.query.status = "pending"

    status = ASynchronousSqlJsonExecutor(MagicMock(), get_sql_results).execute(
        context, "SELECT 1", None
    )

    assert status == SqlJsonExecutionStatus.QUERY_IS_RUNNING
    assert context.query.status == "pending"
    context.query.set_extra_json_key.assert_not_called()


def test_async_execute_fails_a_query_that_cannot_be_queued(
    mocker: MockerFixture,
) -> None:
    """An error from the enqueue itself still fails the query."""
    mocker.patch("superset.sqllab.sql_json_executer.get_username", return_value="user")
    get_sql_results = MagicMock()
    get_sql_results.delay.side_effect = ConnectionError("the broker is gone")
    context = MagicMock()
    context.query.id = 1

    with pytest.raises(SupersetErrorException) as excinfo:
        ASynchronousSqlJsonExecutor(MagicMock(), get_sql_results).execute(
            context, "SELECT 1", None
        )

    assert excinfo.value.error.error_type == SupersetErrorType.ASYNC_WORKERS_ERROR
    assert context.query.status == "failed"

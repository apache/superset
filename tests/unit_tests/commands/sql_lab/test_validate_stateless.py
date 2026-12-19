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
"""``validate()`` must not leave command state changed.

SIP-99C: ``validate()`` checks access and does not store what it loaded.
``run()`` loads that data itself.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from pytest_mock import MockerFixture

from superset.commands.sql_lab.estimate import QueryEstimationCommand
from superset.commands.sql_lab.export import SqlResultExportCommand
from superset.commands.sql_lab.results import SqlExecutionResultsCommand
from superset.commands.sql_lab.streaming_export_command import (
    StreamingSqlResultExportCommand,
)
from superset.exceptions import SupersetErrorException


def _assert_unchanged(command: Any) -> None:
    before = copy.deepcopy(command.__dict__)
    assert command.validate() is None
    assert command.__dict__ == before


def _stub_query_lookup(mocker: MockerFixture, module: str, query: Any) -> None:
    lookup = mocker.patch(f"{module}.db").session.query.return_value
    lookup.filter_by.return_value.one_or_none.return_value = query


def test_results_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    query = mocker.MagicMock()
    backend = mocker.patch(
        "superset.commands.sql_lab.results.results_backend",
        new_callable=mocker.MagicMock,
    )
    backend.get.return_value = b"blob"
    mock_app = mocker.patch("superset.commands.sql_lab.results.app")
    mock_app.config = {"STATS_LOGGER": mocker.MagicMock()}
    _stub_query_lookup(mocker, "superset.commands.sql_lab.results", query)
    mocker.patch("superset.commands.sql_lab.results.warm_and_release_connection")

    command = SqlExecutionResultsCommand("key", 10)
    _assert_unchanged(command)
    loaded_query, blob = command._load_query_and_blob()

    assert loaded_query is query
    assert blob == b"blob"
    assert "_query" not in command.__dict__
    assert "_blob" not in command.__dict__


def test_results_validate_leaves_state_when_query_is_missing(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.sql_lab.results.results_backend",
        new_callable=mocker.MagicMock,
    )
    mock_app = mocker.patch("superset.commands.sql_lab.results.app")
    mock_app.config = {"STATS_LOGGER": mocker.MagicMock()}
    _stub_query_lookup(mocker, "superset.commands.sql_lab.results", None)

    command = SqlExecutionResultsCommand("missing", None)
    before = copy.deepcopy(command.__dict__)
    with pytest.raises(SupersetErrorException):
        command.validate()
    assert command.__dict__ == before


def test_export_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    query = mocker.MagicMock()
    _stub_query_lookup(mocker, "superset.commands.sql_lab.export", query)

    command = SqlResultExportCommand("client_id")
    _assert_unchanged(command)
    assert command._load_query() is query
    assert "_query" not in command.__dict__


def test_export_validate_leaves_state_when_query_is_missing(
    mocker: MockerFixture,
) -> None:
    _stub_query_lookup(mocker, "superset.commands.sql_lab.export", None)

    command = SqlResultExportCommand("missing")
    before = copy.deepcopy(command.__dict__)
    with pytest.raises(SupersetErrorException):
        command.validate()
    assert command.__dict__ == before


def test_streaming_export_validate_does_not_mutate_state(
    mocker: MockerFixture,
) -> None:
    query = mocker.MagicMock()
    _stub_query_lookup(
        mocker, "superset.commands.sql_lab.streaming_export_command", query
    )

    command = StreamingSqlResultExportCommand("client_id")
    _assert_unchanged(command)
    assert command._load_query() is query
    assert command._query is None  # noqa: SLF001


def test_streaming_export_validate_leaves_state_when_query_is_missing(
    mocker: MockerFixture,
) -> None:
    _stub_query_lookup(
        mocker, "superset.commands.sql_lab.streaming_export_command", None
    )

    command = StreamingSqlResultExportCommand("missing")
    before = copy.deepcopy(command.__dict__)
    with pytest.raises(SupersetErrorException):
        command.validate()
    assert command.__dict__ == before


def test_estimate_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    database = mocker.MagicMock()
    mocker.patch(
        "superset.commands.sql_lab.estimate.DatabaseDAO.find_by_id",
        return_value=database,
    )
    mocker.patch(
        "superset.commands.sql_lab.estimate.render_and_authorize_sql",
        return_value="SELECT 1",
    )

    command = QueryEstimationCommand(
        {
            "database_id": 1,
            "sql": "SELECT 1",
            "template_params": {},
            "catalog": None,
            "schema": None,
        }
    )
    _assert_unchanged(command)
    loaded_database, rendered_sql = command._load_database_and_render()

    assert loaded_database is database
    assert rendered_sql == "SELECT 1"
    assert "_database" not in command.__dict__
    assert "_rendered_sql" not in command.__dict__


def test_estimate_validate_leaves_state_when_database_is_missing(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.sql_lab.estimate.DatabaseDAO.find_by_id",
        return_value=None,
    )
    command = QueryEstimationCommand(
        {
            "database_id": 1,
            "sql": "SELECT 1",
            "template_params": {},
            "catalog": None,
            "schema": None,
        }
    )
    before = copy.deepcopy(command.__dict__)
    with pytest.raises(SupersetErrorException):
        command.validate()
    assert command.__dict__ == before


def test_streaming_export_run_loads_and_authorizes_once(
    mocker: MockerFixture,
) -> None:
    query = mocker.MagicMock()
    query.select_sql = "SELECT 1"
    query.database.db_engine_spec.engine = "postgresql"
    lookup = mocker.patch.object(
        StreamingSqlResultExportCommand,
        "_load_query",
        autospec=True,
        return_value=query,
    )

    command = StreamingSqlResultExportCommand("client_id")
    command.run()

    lookup.assert_called_once_with(command)
    assert command._query is query  # noqa: SLF001

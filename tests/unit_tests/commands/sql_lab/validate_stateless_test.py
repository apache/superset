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
SIP-99C (#47688): ``validate()`` must not mutate command state.

The SQL Lab result and estimate commands used to load their query (and, for
the estimate command, the resolved database and rendered SQL) onto ``self``
inside ``validate()``, so ``run()`` depended on ``validate()`` having run
first. ``validate()`` now delegates to a helper that returns what it loads,
and ``run()`` calls that helper directly. These tests pin the invariant:
calling ``validate()`` on a passing path leaves the instance ``__dict__``
unchanged.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch


def test_sql_execution_results_validate_is_stateless() -> None:
    from superset.commands.sql_lab.results import SqlExecutionResultsCommand

    query = MagicMock()
    with (
        patch("superset.commands.sql_lab.results.results_backend") as backend,
        patch("superset.commands.sql_lab.results.db") as mock_db,
        patch("superset.commands.sql_lab.results.app") as mock_app,
        patch("superset.commands.sql_lab.results.warm_and_release_connection"),
    ):
        mock_app.config = {"STATS_LOGGER": MagicMock()}
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value = query  # noqa: E501
        backend.get.return_value = b"blob"

        command = SqlExecutionResultsCommand(key="abc", rows=None)
        before = dict(command.__dict__)
        command.validate()

    assert command.__dict__ == before
    assert "_query" not in command.__dict__
    assert "_blob" not in command.__dict__


def test_sql_result_export_validate_is_stateless() -> None:
    from superset.commands.sql_lab.export import SqlResultExportCommand

    query = MagicMock()
    with patch("superset.commands.sql_lab.export.db") as mock_db:
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value = query  # noqa: E501

        command = SqlResultExportCommand("client_id")
        before = dict(command.__dict__)
        command.validate()

    assert command.__dict__ == before
    assert "_query" not in command.__dict__


def test_streaming_sql_result_export_validate_is_stateless() -> None:
    from superset.commands.sql_lab.streaming_export_command import (
        StreamingSqlResultExportCommand,
    )

    query = MagicMock()
    with patch("superset.commands.sql_lab.streaming_export_command.db") as mock_db:
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value = query  # noqa: E501

        command = StreamingSqlResultExportCommand("client_id")
        before = dict(command.__dict__)
        command.validate()

    assert command.__dict__ == before
    # ``_query`` is initialised to ``None`` in ``__init__``; validate() must
    # leave it untouched rather than stashing the loaded query on it.
    assert command._query is None  # noqa: SLF001


@patch("superset.security_manager", new_callable=MagicMock)
@patch("superset.commands.sql_lab.estimate.DatabaseDAO")
def test_query_estimation_validate_is_stateless(
    mock_dao: MagicMock, mock_security_manager: MagicMock
) -> None:
    from superset.commands.sql_lab.estimate import QueryEstimationCommand

    mock_dao.find_by_id.return_value = MagicMock()
    mock_security_manager.raise_for_access.return_value = None

    command = QueryEstimationCommand(
        {
            "database_id": 1,
            "sql": "SELECT 1",
            "template_params": {},
            "catalog": None,
            "schema": None,
        }
    )
    before = dict(command.__dict__)
    command.validate()

    assert command.__dict__ == before
    assert "_database" not in command.__dict__
    assert "_rendered_sql" not in command.__dict__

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

"""``can_force_refresh``: who may skip cached query results, and where it counts."""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask import current_app, g
from flask_appbuilder.security.sqla.models import Role, User
from flask_login import AnonymousUserMixin
from pytest_mock import MockerFixture

from superset.charts.data.api import ChartDataRestApi
from superset.common.query_context import QueryContext
from superset.common.query_context_factory import QueryContextFactory
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.extensions import appbuilder, security_manager
from superset.models.core import Database
from superset.security.manager import SupersetSecurityManager

FORCE_REFRESH = ("can_force_refresh", "Superset")


@pytest.fixture
def allowed(mocker: MockerFixture) -> MagicMock:
    """Whether the current user may force a refresh: set ``return_value``."""
    return mocker.patch.object(security_manager, "can_force_refresh")


@pytest.fixture
def dataset(mocker: MockerFixture) -> SqlaTable:
    dataset = SqlaTable(
        id=1,
        table_name="events",
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
        columns=[TableColumn(column_name="region", type="TEXT")],
    )
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=dataset
    )
    return dataset


def _context(**kwargs: Any) -> QueryContext:
    return QueryContextFactory().create(
        datasource={"id": 1, "type": "table"},
        queries=[{"columns": ["region"]}],
        form_data={},
        **kwargs,
    )


def test_permission_is_registered(app_context: None) -> None:
    manager = SupersetSecurityManager(appbuilder)
    with patch.object(manager, "add_permission_view_menu") as add:
        manager.create_custom_permissions()
    assert FORCE_REFRESH in [call.args[:2] for call in add.call_args_list]


@pytest.mark.parametrize("role", ["admin", "alpha", "gamma", "public"])
def test_built_in_roles_keep_force_refresh(app_context: None, role: str) -> None:
    """They could all force a refresh before the permission existed."""
    pvm = MagicMock()
    pvm.permission.name, pvm.view_menu.name = FORCE_REFRESH
    assert getattr(security_manager, f"_is_{role}_pvm")(pvm) is True


def test_a_query_without_a_user_is_not_restricted(app_context: None) -> None:
    g.pop("user", None)
    with patch.object(security_manager, "can_access") as can_access:
        assert security_manager.can_force_refresh() is True
        can_access.assert_not_called()


@pytest.mark.parametrize("user", [User(id=1, roles=[Role()]), AnonymousUserMixin()])
@pytest.mark.parametrize("granted", [True, False])
def test_users_need_the_permission(
    app_context: None, mocker: MockerFixture, user: Any, granted: bool
) -> None:
    """A visitor who is not logged in is a user too."""
    mocker.patch.object(g._get_current_object(), "user", user, create=True)
    can_access = mocker.patch.object(
        security_manager, "can_access", return_value=granted
    )
    assert security_manager.can_force_refresh() is granted
    can_access.assert_called_once_with(*FORCE_REFRESH)


@pytest.mark.parametrize("granted", [True, False])
def test_query_context_ignores_force_without_the_permission(
    app_context: None, dataset: SqlaTable, allowed: MagicMock, granted: bool
) -> None:
    allowed.return_value = granted
    context = _context(force=True)
    assert context.force is granted
    assert [query.force_query for query in context.queries] == [granted]


@pytest.mark.parametrize("timeout", [-1, 0, 1, 86400])
@pytest.mark.parametrize("granted", [True, False])
def test_query_context_ignores_a_cache_timeout_without_the_permission(
    app_context: None,
    dataset: SqlaTable,
    allowed: MagicMock,
    granted: bool,
    timeout: int,
) -> None:
    """-1 turns the cache off and a short timeout nearly does."""
    allowed.return_value = granted
    context = _context(custom_cache_timeout=timeout)
    assert context.custom_cache_timeout == (timeout if granted else None)


def test_an_ordinary_query_does_not_ask_for_the_permission(
    app_context: None, dataset: SqlaTable, allowed: MagicMock
) -> None:
    assert _context().force is False
    assert _context(force=False).force is False
    allowed.assert_not_called()


@pytest.mark.parametrize("force, use_cache", [(True, True), (False, False)])
@pytest.mark.parametrize("granted", [True, False])
def test_tabular_queries_follow_the_permission(
    app_context: None,
    mocker: MockerFixture,
    dataset: SqlaTable,
    allowed: MagicMock,
    granted: bool,
    force: bool,
    use_cache: bool,
) -> None:
    """The datasource query endpoint and the MCP tools run through these."""
    from superset.common.tabular_query import execute_tabular_query

    allowed.return_value = granted
    command = mocker.patch(
        "superset.commands.chart.data.get_data_command.ChartDataCommand"
    )
    execute_tabular_query(
        1, "table", {"columns": ["region"]}, force=force, use_cache=use_cache
    )
    assert command.call_args.args[0].force is granted


@pytest.mark.parametrize("granted", [True, False])
def test_async_request_reads_the_cache_without_the_permission(
    app_context: None, granted: bool
) -> None:
    """The raw request still says ``force``; the query context has the answer."""
    api = ChartDataRestApi()
    command = MagicMock()
    command.query_context.force = granted
    with (
        patch.object(api, "_send_chart_response") as send,
        patch.object(api, "_log_is_cached"),
        patch.object(api, "_log_query_details"),
        patch.object(api, "response"),
        patch("superset.charts.data.api.submit_chart_data_query_tasks") as submit,
    ):
        submit.return_value = {"task_ids": [], "cursor": None}
        api._run_async({"force": True}, command)
    assert send.called is not granted
    assert submit.called is granted


@pytest.mark.parametrize("granted", [True, False])
def test_filter_options_follow_the_permission(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    dataset: SqlaTable,
    allowed: MagicMock,
    granted: bool,
) -> None:
    """Column values have a cache entry of their own."""
    allowed.return_value = granted
    mocker.patch.object(SqlaTable, "raise_for_access")
    values = mocker.patch.object(SqlaTable, "values_for_column", return_value=["new"])
    data_cache = mocker.patch("superset.datasource.api.cache_manager").data_cache
    data_cache.get.return_value = ["cached"]
    mocker.patch.dict(current_app.config, {"CACHE_DEFAULT_TIMEOUT": 60})

    response = client.get("/api/v1/datasource/table/1/column/region/values/?force=true")

    assert response.status_code == 200
    assert response.json["result"] == (["new"] if granted else ["cached"])
    assert values.called is granted

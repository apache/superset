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
from types import SimpleNamespace
from typing import Any
from unittest.mock import call as mocker_call, MagicMock

import pytest
from pytest_mock import MockerFixture

from superset.commands.dataset.utils import raise_for_dataset_target_access
from superset.sql.parse import Table


def _dataset(**overrides: Any) -> Any:
    return SimpleNamespace(
        **{
            "table_name": "orders",
            "schema": "public",
            "catalog": None,
            "sql": None,
            "template_params": None,
            **overrides,
        }
    )


def _database() -> MagicMock:
    database = MagicMock()
    database.get_default_catalog.return_value = "main"
    return database


@pytest.fixture
def raise_for_access(mocker: MockerFixture) -> MagicMock:
    return mocker.patch(
        "superset.commands.dataset.utils.security_manager.raise_for_access"
    )


@pytest.mark.parametrize(
    "dataset, database_changed, sql, table, template_params",
    [
        # a physical dataset sent back as it is stored
        (_dataset(), False, None, Table("orders", "public", None), None),
        # the default catalog sent back for a dataset stored without one
        (_dataset(), False, None, Table("orders", "public", "main"), None),
        # an empty schema sent back for a dataset stored without one
        (_dataset(schema=None), False, "", Table("orders", "", None), None),
        # a virtual dataset sent back as it is stored
        (
            _dataset(sql="SELECT * FROM t", template_params='{"a": 1}'),
            False,
            "SELECT * FROM t",
            Table("orders", "public", None),
            '{"a": 1}',
        ),
        # a virtual dataset's table name is a label
        (
            _dataset(sql="SELECT * FROM t"),
            False,
            "SELECT * FROM t",
            Table("renamed", "public", None),
            None,
        ),
    ],
)
def test_unchanged_target_is_not_checked(
    raise_for_access: MagicMock,
    dataset: Any,
    database_changed: bool,
    sql: str | None,
    table: Table,
    template_params: str | None,
) -> None:
    raise_for_dataset_target_access(
        dataset, _database(), database_changed, sql, table, template_params
    )

    raise_for_access.assert_not_called()


@pytest.mark.parametrize(
    "dataset, database_changed, table",
    [
        # another database
        (_dataset(), True, Table("orders", "public", None)),
        # another table
        (_dataset(), False, Table("payments", "public", None)),
        # another schema
        (_dataset(), False, Table("orders", "finance", None)),
        # another catalog
        (_dataset(), False, Table("orders", "public", "other")),
        # a virtual dataset whose SQL is removed reads the table it is named for
        (_dataset(sql="SELECT 1"), False, Table("orders", "public", None)),
    ],
)
def test_changed_table_is_checked(
    raise_for_access: MagicMock,
    dataset: Any,
    database_changed: bool,
    table: Table,
) -> None:
    database = _database()

    raise_for_dataset_target_access(
        dataset, database, database_changed, None, table, None
    )

    raise_for_access.assert_called_once_with(database=database, table=table)


@pytest.mark.parametrize(
    "dataset, database_changed, sql, table, template_params",
    [
        # other SQL
        (
            _dataset(sql="SELECT * FROM t"),
            False,
            "SELECT * FROM u",
            Table("orders", "public", None),
            None,
        ),
        # a physical dataset given SQL
        (_dataset(), False, "SELECT * FROM u", Table("orders", "public", None), None),
        # the same SQL in another schema
        (
            _dataset(sql="SELECT * FROM t"),
            False,
            "SELECT * FROM t",
            Table("orders", "finance", None),
            None,
        ),
        # the same SQL in another catalog
        (
            _dataset(sql="SELECT * FROM t"),
            False,
            "SELECT * FROM t",
            Table("orders", "public", "other"),
            None,
        ),
    ],
)
def test_changed_sql_target_is_checked(
    raise_for_access: MagicMock,
    dataset: Any,
    database_changed: bool,
    sql: str,
    table: Table,
    template_params: str | None,
) -> None:
    database = _database()

    raise_for_dataset_target_access(
        dataset, database, database_changed, sql, table, template_params
    )

    raise_for_access.assert_called_once_with(
        database=database,
        sql=sql,
        catalog=table.catalog,
        schema=table.schema,
        template_params=None,
    )


@pytest.mark.parametrize(
    "template_params, expected",
    [
        ('{"table": "u"}', {"table": "u"}),
        ("not json", None),
        ("[1]", None),
    ],
)
def test_changed_template_params_are_checked(
    raise_for_access: MagicMock,
    template_params: str,
    expected: dict[str, Any] | None,
) -> None:
    database = _database()
    sql = "SELECT * FROM {{ table }}"

    raise_for_dataset_target_access(
        _dataset(sql=sql, template_params='{"table": "t"}'),
        database,
        False,
        sql,
        Table("orders", "public", None),
        template_params,
    )

    raise_for_access.assert_called_once_with(
        database=database,
        sql=sql,
        catalog=None,
        schema="public",
        template_params=expected,
    )


def test_virtual_dataset_moved_to_another_database_checks_table_and_sql(
    raise_for_access: MagicMock,
) -> None:
    database = _database()
    sql = "SELECT 1"
    table = Table("orders", "public", None)

    raise_for_dataset_target_access(_dataset(sql=sql), database, True, sql, table, None)

    assert raise_for_access.call_args_list == [
        mocker_call(database=database, table=table),
        mocker_call(
            database=database,
            sql=sql,
            catalog=None,
            schema="public",
            template_params=None,
        ),
    ]

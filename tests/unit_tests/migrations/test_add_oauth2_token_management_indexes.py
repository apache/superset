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
"""Tests for the OAuth2 token ``database_id`` index migration."""

from importlib import import_module
from types import ModuleType
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.dialects.mysql.base import MySQLDialect
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.dialects.sqlite.base import SQLiteDialect

from superset.migrations.shared.utils import create_index_concurrently

migration: ModuleType = import_module(
    "superset.migrations.versions."
    "2026-10-22_12-00_f72b6e9c104a_add_oauth2_token_management_indexes"
)

_PG_CREATE = (
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_oauth2_tokens_database_id "
    "ON database_user_oauth2_tokens (database_id)"
)
_PG_DROP = "DROP INDEX CONCURRENTLY IF EXISTS idx_oauth2_tokens_database_id"
_PG_INVALID_PROBE = (
    "SELECT 1 FROM pg_index WHERE indexrelid = to_regclass(:name) AND NOT indisvalid"
)


def _patch_op(mocker: MockerFixture, dialect: object) -> MagicMock:
    """Route both the migration's and the shared helpers' ``op`` to one mock."""
    op = MagicMock()
    op.get_bind.return_value.dialect = dialect
    op.get_context.return_value.dialect = dialect
    op.get_context.return_value.as_sql = False
    # No INVALID index left over from an earlier failed PostgreSQL build.
    op.get_bind.return_value.scalar.return_value = None
    mocker.patch.object(migration, "op", op)
    mocker.patch("superset.migrations.shared.utils.op", op)
    return op


def test_postgres_upgrade_rebuilds_invalid_index(mocker: MockerFixture) -> None:
    # A failed CREATE INDEX CONCURRENTLY leaves an INVALID index that
    # IF NOT EXISTS would keep, so it has to be dropped and built again.
    op = _patch_op(mocker, PGDialect())
    op.get_bind.return_value.scalar.return_value = 1

    migration.upgrade()

    assert [c.args[0] for c in op.execute.call_args_list] == [_PG_DROP, _PG_CREATE]
    query, params = op.get_bind.return_value.scalar.call_args.args
    assert str(query) == _PG_INVALID_PROBE
    assert params == {"name": "idx_oauth2_tokens_database_id"}
    # CONCURRENTLY can't run in a transaction: the probe, DROP and CREATE all
    # have to happen between entering and leaving the autocommit block.
    calls = [name for name, _, _ in op.mock_calls]
    enter = calls.index("get_context().autocommit_block().__enter__")
    leave = calls.index("get_context().autocommit_block().__exit__")
    inner = [
        i for i, name in enumerate(calls) if name in {"execute", "get_bind().scalar"}
    ]
    assert inner
    assert all(enter < i < leave for i in inner)


@pytest.mark.parametrize("found", [None, 0], ids=["no_index", "valid_index"])
def test_postgres_upgrade_keeps_missing_or_valid_index(
    mocker: MockerFixture, found: int | None
) -> None:
    op = _patch_op(mocker, PGDialect())
    op.get_bind.return_value.scalar.return_value = found

    migration.upgrade()

    op.execute.assert_called_once_with(_PG_CREATE)


def test_offline_postgres_upgrade_runs_no_live_query(mocker: MockerFixture) -> None:
    op = _patch_op(mocker, PGDialect())
    op.get_context.return_value.as_sql = True

    migration.upgrade()

    op.get_bind.return_value.scalar.assert_not_called()
    op.get_context.return_value.autocommit_block.assert_not_called()
    op.execute.assert_called_once_with(
        "CREATE INDEX IF NOT EXISTS idx_oauth2_tokens_database_id "
        "ON database_user_oauth2_tokens (database_id)"
    )


def test_mysql_upgrade_is_a_no_op(mocker: MockerFixture) -> None:
    op = _patch_op(mocker, MySQLDialect())
    create_index = mocker.patch.object(migration, "create_index")

    migration.upgrade()

    op.execute.assert_not_called()
    create_index.assert_not_called()


def test_other_dialects_use_create_index(mocker: MockerFixture) -> None:
    op = _patch_op(mocker, SQLiteDialect())
    create_index = mocker.patch.object(migration, "create_index")

    migration.upgrade()

    op.execute.assert_not_called()
    create_index.assert_called_once_with(
        "database_user_oauth2_tokens", "idx_oauth2_tokens_database_id", ["database_id"]
    )


@pytest.mark.parametrize("as_sql", [False, True], ids=["online", "offline"])
def test_create_index_concurrently_rejects_other_dialects(
    mocker: MockerFixture, as_sql: bool
) -> None:
    # The helper emits PostgreSQL-only SQL, so a caller that forgot its
    # dialect branch gets a clear error before anything runs.
    op = _patch_op(mocker, MySQLDialect())
    op.get_context.return_value.as_sql = as_sql

    with pytest.raises(ValueError, match="PostgreSQL only, not mysql"):
        create_index_concurrently(
            "database_user_oauth2_tokens",
            "idx_oauth2_tokens_database_id",
            "database_id",
        )

    op.execute.assert_not_called()
    op.get_bind.return_value.scalar.assert_not_called()
    op.get_context.return_value.autocommit_block.assert_not_called()

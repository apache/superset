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
"""Tests for the ab_user lower(username) functional index migration."""

from importlib import import_module
from types import ModuleType
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.dialects.mysql.base import MySQLDialect
from sqlalchemy.dialects.postgresql.base import PGDialect

from superset.migrations.shared.utils import mysql_supports_functional_index

migration: ModuleType = import_module(
    "superset.migrations.versions."
    "2026-09-05_00-00_88a01c781622_index_ab_user_lower_username"
)


def _mysql(version: tuple[int, ...] | None, mariadb: bool = False) -> MySQLDialect:
    dialect = MySQLDialect()
    dialect.server_version_info = version
    dialect.is_mariadb = mariadb
    return dialect


def _patch_op(mocker: MockerFixture, dialect: object) -> MagicMock:
    """Route both the migration's and the shared helpers' ``op`` to one mock."""
    op = MagicMock()
    op.get_bind.return_value.dialect = dialect
    op.get_context.return_value.as_sql = False
    # No INVALID index left over from an earlier failed PostgreSQL build.
    op.get_bind.return_value.scalar.return_value = None
    mocker.patch.object(migration, "op", op)
    mocker.patch("superset.migrations.shared.utils.op", op)
    mocker.patch.object(migration, "table_has_index", return_value=False)
    return op


@pytest.mark.parametrize(
    "dialect, expected",
    [
        (_mysql((8, 0, 13)), True),
        (_mysql((8, 4, 2)), True),
        (_mysql((8, 0, 12)), False),
        (_mysql((5, 7, 44)), False),
        (_mysql(None), False),
        (_mysql((10, 11, 6), mariadb=True), False),
        (PGDialect(), False),
    ],
)
def test_mysql_supports_functional_index(
    mocker: MockerFixture, dialect: object, expected: bool
) -> None:
    _patch_op(mocker, dialect)
    assert mysql_supports_functional_index() is expected


@pytest.mark.parametrize(
    "dialect",
    [_mysql((10, 11, 6), mariadb=True), _mysql((8, 0, 12)), _mysql((5, 7, 44))],
)
def test_upgrade_skips_index_where_unsupported(
    mocker: MockerFixture, dialect: MySQLDialect
) -> None:
    op = _patch_op(mocker, dialect)

    migration.upgrade()

    op.execute.assert_not_called()


def test_upgrade_creates_functional_index_on_mysql_8_0_13(
    mocker: MockerFixture,
) -> None:
    op = _patch_op(mocker, _mysql((8, 0, 13)))

    migration.upgrade()

    op.execute.assert_called_once_with(
        f"CREATE INDEX {migration.INDEX_NAME} ON {migration.TABLE_NAME} "
        "((lower(username)))"
    )


def test_offline_mysql_upgrade_warns_with_manual_statement(
    mocker: MockerFixture,
) -> None:
    # alembic --sql has no live server, so the version is unknown.
    op = _patch_op(mocker, _mysql(None))
    op.get_context.return_value.as_sql = True
    warning = mocker.patch.object(migration.logger, "warning")

    migration.upgrade()

    op.execute.assert_not_called()
    warning.assert_called_once()
    message = warning.call_args.args[0] % warning.call_args.args[1:]
    assert "--sql" in message
    assert (
        "CREATE INDEX ix_ab_user_lower_username ON ab_user ((lower(username)))"
        in message
    )


def test_upgrade_skips_existing_index_on_mysql(mocker: MockerFixture) -> None:
    op = _patch_op(mocker, _mysql((8, 0, 36)))
    mocker.patch.object(migration, "table_has_index", return_value=True)

    migration.upgrade()

    op.execute.assert_not_called()


def test_downgrade_is_a_no_op_where_index_was_skipped(mocker: MockerFixture) -> None:
    op = _patch_op(mocker, _mysql((10, 11, 6), mariadb=True))

    migration.downgrade()

    op.drop_index.assert_not_called()


def test_upgrade_skip_warning_gives_manual_statement(mocker: MockerFixture) -> None:
    _patch_op(mocker, _mysql((8, 0, 12)))
    warning = mocker.patch.object(migration.logger, "warning")

    migration.upgrade()

    warning.assert_called_once()
    message = warning.call_args.args[0] % warning.call_args.args[1:]
    assert (
        "CREATE INDEX ix_ab_user_lower_username ON ab_user ((lower(username)))"
        in message
    )


def test_downgrade_drops_existing_index_on_mysql(mocker: MockerFixture) -> None:
    op = _patch_op(mocker, _mysql((8, 0, 36)))
    mocker.patch.object(migration, "table_has_index", return_value=True)

    migration.downgrade()

    op.drop_index.assert_called_once_with(
        migration.INDEX_NAME, table_name=migration.TABLE_NAME
    )


def test_offline_mysql_downgrade_warns_with_manual_statement(
    mocker: MockerFixture,
) -> None:
    op = _patch_op(mocker, _mysql(None))
    op.get_context.return_value.as_sql = True
    has_index = mocker.patch.object(migration, "table_has_index")
    warning = mocker.patch.object(migration.logger, "warning")

    migration.downgrade()

    has_index.assert_not_called()
    op.drop_index.assert_not_called()
    op.execute.assert_not_called()
    warning.assert_called_once()
    message = warning.call_args.args[0] % warning.call_args.args[1:]
    assert "--sql" in message
    assert "DROP INDEX ix_ab_user_lower_username ON ab_user" in message


def test_postgres_upgrade_builds_index_concurrently(mocker: MockerFixture) -> None:
    op = _patch_op(mocker, PGDialect())

    migration.upgrade()

    # CONCURRENTLY cannot run inside a transaction, so the build has to be
    # inside the autocommit block.
    calls = [name for name, _, _ in op.mock_calls]
    enter = calls.index("get_context().autocommit_block().__enter__")
    leave = calls.index("get_context().autocommit_block().__exit__")
    assert enter < calls.index("execute") < leave
    op.execute.assert_called_once_with(
        f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {migration.INDEX_NAME} "
        f"ON {migration.TABLE_NAME} (lower(username))"
    )


_PG_CREATE = (
    f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {migration.INDEX_NAME} "
    f"ON {migration.TABLE_NAME} (lower(username))"
)
_PG_DROP = f"DROP INDEX CONCURRENTLY IF EXISTS {migration.INDEX_NAME}"
_PG_INVALID_PROBE = (
    "SELECT 1 FROM pg_index WHERE indexrelid = to_regclass(:name) AND NOT indisvalid"
)


def test_postgres_upgrade_rebuilds_invalid_index(mocker: MockerFixture) -> None:
    # A failed CREATE INDEX CONCURRENTLY leaves an INVALID index that
    # IF NOT EXISTS would keep, so it has to be dropped and built again.
    op = _patch_op(mocker, PGDialect())
    op.get_bind.return_value.scalar.return_value = 1

    migration.upgrade()

    assert [c.args[0] for c in op.execute.call_args_list] == [_PG_DROP, _PG_CREATE]
    query, params = op.get_bind.return_value.scalar.call_args.args
    assert str(query) == _PG_INVALID_PROBE
    assert params == {"name": migration.INDEX_NAME}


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
    op.get_bind.return_value.execute.assert_not_called()
    op.execute.assert_called_once_with(
        f"CREATE INDEX IF NOT EXISTS {migration.INDEX_NAME} "
        f"ON {migration.TABLE_NAME} (lower(username))"
    )

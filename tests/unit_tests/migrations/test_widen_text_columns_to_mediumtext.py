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
"""Tests for migration ``8e42487476ee_widen_text_columns_to_mediumtext``.

Renders the migration as offline SQL for the MySQL and MariaDB dialects (both
of which ``is_mysql()`` accepts) and checks the column type each ``ALTER``
emits.
"""

from __future__ import annotations

import io
from collections.abc import Callable
from importlib import import_module
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from pytest_mock import MockerFixture
from sqlalchemy.dialects.mysql import MEDIUMTEXT, TEXT

migration = import_module(
    "superset.migrations.versions."
    "2026-12-06_12-00_8e42487476ee_widen_text_columns_to_mediumtext"
)


def _render(
    mocker: MockerFixture,
    dialect_name: str,
    existing_type: Any,
    step: Callable[[], None],
) -> list[str]:
    """Run ``step`` in offline mode and return the ALTER statements it emits."""
    buffer = io.StringIO()
    context = MigrationContext.configure(
        dialect_name=dialect_name,
        opts={"as_sql": True, "output_buffer": buffer},
    )
    mocker.patch.object(migration, "op", Operations(context))
    mocker.patch.object(migration, "is_mysql", return_value=True)
    mocker.patch.object(
        migration,
        "get_table_column",
        return_value={"type": existing_type, "nullable": True},
    )
    step()
    return [
        line.strip()
        for line in buffer.getvalue().splitlines()
        if line.strip().startswith("ALTER TABLE")
    ]


@pytest.mark.parametrize("dialect_name", ["mysql", "mariadb"])
def test_upgrade_widens_to_mediumtext(mocker: MockerFixture, dialect_name: str) -> None:
    """Every TEXT column becomes MEDIUMTEXT, on MariaDB as well as MySQL."""
    statements = _render(mocker, dialect_name, TEXT(), migration.upgrade)

    assert len(statements) == len(migration.TABLE_COLUMNS)
    for item, statement in zip(migration.TABLE_COLUMNS, statements, strict=True):
        table_name, column_name = item.split(".")
        assert statement.replace("`", "").startswith(
            f"ALTER TABLE {table_name} MODIFY {column_name} MEDIUMTEXT"
        )


@pytest.mark.parametrize("dialect_name", ["mysql", "mariadb"])
def test_downgrade_narrows_to_text(mocker: MockerFixture, dialect_name: str) -> None:
    """Downgrade restores TEXT on every widened column."""
    statements = _render(mocker, dialect_name, MEDIUMTEXT(), migration.downgrade)

    assert len(statements) == len(migration.TABLE_COLUMNS)
    for statement in statements:
        assert " TEXT" in statement
        assert "MEDIUMTEXT" not in statement


def test_upgrade_skips_columns_already_widened(mocker: MockerFixture) -> None:
    """Columns that are already MEDIUMTEXT are left alone."""
    assert _render(mocker, "mysql", MEDIUMTEXT(), migration.upgrade) == []

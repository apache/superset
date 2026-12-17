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
"""Add table_id indexes to table_columns and sql_metrics.

Loading a dataset's columns or metrics filters on table_id alone. The only
multi-column indexes on these tables are the unique constraints on
(column_name, table_id) and (metric_name, table_id), which lead with the name
column and so cannot serve that lookup: without a dedicated index, every load
scans the whole table.

Revision ID: 5cbb7533c185
Revises: 5a779852c303
Create Date: 2026-12-17 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from superset.migrations.shared.utils import create_index, drop_index, is_mysql

# revision identifiers, used by Alembic.
revision = "5cbb7533c185"
down_revision = "5a779852c303"

INDEXES = {
    "table_columns": "ix_table_columns_table_id",
    "sql_metrics": "ix_sql_metrics_table_id",
}


def _create_postgres_index(table_name: str, index_name: str) -> None:
    context = op.get_context()
    if context.as_sql:
        op.execute(
            f"CREATE INDEX IF NOT EXISTS {index_name} ON {table_name} (table_id)"
        )
        return

    # Both tables are read on every chart query and written on every dataset
    # save, so avoid blocking writes for the duration of the build.
    with context.autocommit_block():
        # An interrupted concurrent build leaves an INVALID index behind that
        # IF NOT EXISTS would keep, so drop it and build it again.
        invalid = op.get_bind().scalar(
            sa.text(
                "SELECT 1 FROM pg_index "
                "WHERE indexrelid = to_regclass(:name) AND NOT indisvalid"
            ),
            {"name": index_name},
        )
        if invalid:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}")
        op.execute(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {index_name} "
            f"ON {table_name} (table_id)"
        )


def _drop_postgres_index(index_name: str) -> None:
    context = op.get_context()
    if context.as_sql:
        op.execute(f"DROP INDEX IF EXISTS {index_name}")
        return

    with context.autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}")


def upgrade() -> None:
    """Index table_columns and sql_metrics on table_id."""
    # Skipped on MySQL: InnoDB auto-creates a single-column index on
    # table_id to support the table_id foreign key, so the lookup is already
    # indexed there and these indexes would just duplicate it.
    if is_mysql():
        return
    for table_name, index_name in INDEXES.items():
        if op.get_context().dialect.name == "postgresql":
            _create_postgres_index(table_name, index_name)
        else:
            create_index(table_name, index_name, ["table_id"])


def downgrade() -> None:
    """Drop the table_columns and sql_metrics table_id indexes."""
    # Never created on MySQL (see upgrade()), and the foreign key's
    # auto-generated index must stay there or dropping it fails with MySQL
    # error 1553.
    if is_mysql():
        return
    for table_name, index_name in INDEXES.items():
        if op.get_context().dialect.name == "postgresql":
            _drop_postgres_index(index_name)
        else:
            drop_index(table_name, index_name)

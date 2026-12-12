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
"""Add server_only column to extension_storage.

``server_only`` is part of a row's scope, like ``user_fk``: backend code can
keep a server-only value and a regular value under the same key, as two
rows. Upgrade adds the column, false for every existing row, and adds it to
the ``uq_extension_storage_scoped_key`` unique constraint.

Downgrade deletes every server-only row before it drops the column. Without
the column, the REST API of the older release would serve those rows, and
two rows under the same key would break the restored unique constraint.

Revision ID: 7c3e9a1f2b64
Revises: 5a779852c303
Create Date: 2026-12-12 12:00:00.000000
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Boolean, Column
from sqlalchemy.engine.reflection import Inspector

from superset.migrations.migration_utils import (
    create_unique_constraint,
    drop_unique_constraint,
)
from superset.migrations.shared.utils import (
    add_columns,
    drop_columns,
    table_has_column,
)
from superset.utils.core import generic_find_uq_constraint_name

revision = "7c3e9a1f2b64"
down_revision = "5a779852c303"

TABLE_NAME = "extension_storage"
CONSTRAINT_NAME = "uq_extension_storage_scoped_key"
SCOPED_KEY = ["extension_id", "user_fk", "resource_type", "resource_uuid", "key"]


def _replace_scoped_key_constraint(old: list[str], new: list[str]) -> None:
    """Swap the scoped key unique constraint on ``old`` for one on ``new``."""
    inspector = Inspector.from_engine(op.get_bind())
    if name := generic_find_uq_constraint_name(TABLE_NAME, old, inspector):
        drop_unique_constraint(op, name, TABLE_NAME)
    create_unique_constraint(op, CONSTRAINT_NAME, TABLE_NAME, new)


def upgrade() -> None:
    """Add the server_only flag and make it part of the scoped key."""
    add_columns(
        TABLE_NAME,
        Column("server_only", Boolean(), nullable=False, server_default=sa.false()),
    )
    _replace_scoped_key_constraint(SCOPED_KEY, [*SCOPED_KEY, "server_only"])


def downgrade() -> None:
    """Delete server-only rows, restore the old constraint, drop the column."""
    if table_has_column(TABLE_NAME, "server_only"):
        table = sa.table(TABLE_NAME, sa.column("server_only", Boolean()))
        op.execute(table.delete().where(table.c.server_only == sa.true()))
    _replace_scoped_key_constraint([*SCOPED_KEY, "server_only"], SCOPED_KEY)
    drop_columns(TABLE_NAME, "server_only")

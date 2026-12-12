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

Rows with ``server_only`` set are written by extension backend code and are
never returned, overwritten or deleted through the storage REST API.
Existing rows default to false, so they keep their current behavior.
Downgrading drops the column, which makes those rows reachable through the
REST API again.

Revision ID: 7c3e9a1f2b64
Revises: 5a779852c303
Create Date: 2026-12-12 12:00:00.000000
"""

import sqlalchemy as sa
from sqlalchemy import Boolean, Column

from superset.migrations.shared.utils import add_columns, drop_columns

revision = "7c3e9a1f2b64"
down_revision = "5a779852c303"

TABLE_NAME = "extension_storage"


def upgrade() -> None:
    """Add the server_only flag, false for every existing row."""
    add_columns(
        TABLE_NAME,
        Column("server_only", Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    """Reverse ``upgrade``: drop the column."""
    drop_columns(TABLE_NAME, "server_only")

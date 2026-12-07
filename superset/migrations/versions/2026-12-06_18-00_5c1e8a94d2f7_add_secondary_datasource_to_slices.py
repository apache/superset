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
"""Add the trusted secondary datasource columns to chart tables.

Adds nullable ``secondary_datasource_id`` and ``secondary_datasource_type``
columns to ``slices`` and its ``slices_version`` shadow table. They record the
Dataset B a multi-dataset Mixed Timeseries chart was saved with after an access
check. Existing rows stay NULL, so no chart gains access until it is saved
again. Downgrading drops the columns, which removes every recorded secondary
and restores primary-only dashboard access.

Revision ID: 5c1e8a94d2f7
Revises: e399e0f6519e
Create Date: 2026-12-06 18:00:00.000000
"""

from sqlalchemy import Column, Integer, String

from superset.migrations.shared.utils import add_columns, drop_columns

revision = "5c1e8a94d2f7"
down_revision = "e399e0f6519e"

TABLE_NAME = "slices"
VERSION_TABLE_NAME = "slices_version"
TABLE_NAMES = (TABLE_NAME, VERSION_TABLE_NAME)


def upgrade() -> None:
    """Add the nullable secondary datasource columns."""
    for table_name in TABLE_NAMES:
        add_columns(
            table_name,
            Column("secondary_datasource_id", Integer(), nullable=True),
            Column("secondary_datasource_type", String(200), nullable=True),
        )


def downgrade() -> None:
    """Drop the secondary datasource columns."""
    for table_name in reversed(TABLE_NAMES):
        drop_columns(table_name, "secondary_datasource_id", "secondary_datasource_type")

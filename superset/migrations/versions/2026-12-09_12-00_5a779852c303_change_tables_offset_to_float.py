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
"""change tables.offset to float

Lets the dataset "Hours offset" carry fractional values such as 3.5 or 5.75.
The Continuum shadow table `tables_version` changes with `tables`, otherwise
version history would round a fractional offset.

The downgrade is lossy: converting back to an integer column rounds (or, on
some databases, truncates) fractional offsets to whole hours.

Revision ID: 5a779852c303
Revises: 13b4f8cd7ce7
Create Date: 2026-12-09 12:00:00.000000

"""

import logging

import sqlalchemy as sa
from alembic import op

from superset.migrations.shared.utils import get_table_column, has_table

logger = logging.getLogger("alembic.env")

# revision identifiers, used by Alembic.
revision = "5a779852c303"
down_revision = "13b4f8cd7ce7"

TABLES = ("tables", "tables_version")


def _alter_offset(
    existing_type: sa.types.TypeEngine, new_type: sa.types.TypeEngine
) -> None:
    for table_name in TABLES:
        if not has_table(table_name) or get_table_column(table_name, "offset") is None:
            logger.warning("Column %s.offset not found. Skipping.", table_name)
            continue
        with op.batch_alter_table(table_name) as batch_op:
            batch_op.alter_column(
                "offset",
                existing_type=existing_type,
                type_=new_type,
                existing_nullable=True,
            )


def upgrade() -> None:
    """Widen tables.offset and tables_version.offset from integer to float."""
    _alter_offset(sa.Integer(), sa.Float())


def downgrade() -> None:
    """
    Narrow tables.offset and tables_version.offset back to integer.

    Lossy: fractional offsets are rounded to whole hours.
    """
    _alter_offset(sa.Float(), sa.Integer())

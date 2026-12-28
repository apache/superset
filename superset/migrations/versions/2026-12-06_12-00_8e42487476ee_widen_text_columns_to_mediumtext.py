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
"""widen text columns to mediumtext

These model columns are declared as ``MediumText``, but on MySQL they were
created as ``TEXT`` (64 KB) and were left out of 17fcea065655, so larger
virtual dataset SQL, calculated column expressions and metric expressions fail
to save. This widens them to ``MEDIUMTEXT`` on MySQL and MariaDB. Other
dialects already store unbounded text, so the migration does nothing there.

The MySQL ``MEDIUMTEXT`` type is used rather than ``MediumText``, which maps
to ``MEDIUMTEXT`` only for the ``mysql`` dialect and would leave MariaDB at
``TEXT``.

Revision ID: 8e42487476ee
Revises: e399e0f6519e
Create Date: 2026-12-06 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import MEDIUMTEXT, TEXT

from superset.migrations.shared.utils import get_table_column, is_mysql

# revision identifiers, used by Alembic.
revision = "8e42487476ee"
down_revision = "e399e0f6519e"

TABLE_COLUMNS = [
    "tables.sql",
    "table_columns.description",
    "table_columns.expression",
    "sql_metrics.description",
    "sql_metrics.expression",
]


def upgrade() -> None:
    if not is_mysql():
        return

    for item in TABLE_COLUMNS:
        table_name, column_name = item.split(".")

        if (column := get_table_column(table_name, column_name)) and isinstance(
            column["type"],
            TEXT,
        ):
            with op.batch_alter_table(table_name) as batch_op:
                batch_op.alter_column(
                    column_name,
                    existing_type=sa.Text(),
                    type_=MEDIUMTEXT(),
                    existing_nullable=column["nullable"],
                )


def downgrade() -> None:
    if not is_mysql():
        return

    for item in TABLE_COLUMNS:
        table_name, column_name = item.split(".")

        if (column := get_table_column(table_name, column_name)) and isinstance(
            column["type"],
            MEDIUMTEXT,
        ):
            with op.batch_alter_table(table_name) as batch_op:
                batch_op.alter_column(
                    column_name,
                    existing_type=MEDIUMTEXT(),
                    type_=sa.Text(),
                    existing_nullable=column["nullable"],
                )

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
"""Add dimensions to annotation.

An annotation can be tagged with the dimension values it applies to, for
example ``{"country": ["USA"]}``, so an annotation layer that applies
dashboard filters can hide the annotations the filters exclude (SIP-241).

Nullable with no backfill: an untagged annotation matches every filter, which
keeps existing annotations showing everywhere.

Revision ID: 5e8c1f3a9b27
Revises: c4a7e9d21f08
Create Date: 2026-12-02 12:00:00.000000

"""

import sqlalchemy as sa
from sqlalchemy.types import JSON

from superset.migrations.shared.utils import add_columns, drop_columns

revision = "5e8c1f3a9b27"
down_revision = "c4a7e9d21f08"

TABLE = "annotation"
COLUMN = "dimensions"


def upgrade():
    add_columns(TABLE, sa.Column(COLUMN, JSON, nullable=True))


def downgrade():
    drop_columns(TABLE, COLUMN)

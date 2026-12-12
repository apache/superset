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
"""Add the user_totp table for the built-in TOTP second factor.

Revision ID: f1c3a9d27b64
Revises: 5a779852c303
Create Date: 2026-12-13 12:00:00.000000

"""

import sqlalchemy as sa

from superset.extensions import encrypted_field_factory
from superset.migrations.shared.utils import create_table, drop_table

# revision identifiers, used by Alembic.
revision = "f1c3a9d27b64"
down_revision = "5a779852c303"

TABLE_NAME = "user_totp"


def upgrade() -> None:
    create_table(
        TABLE_NAME,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("secret", encrypted_field_factory.create(sa.String(256))),
        sa.Column("last_step", sa.Integer(), nullable=False),
        sa.Column("recovery_codes", sa.Text(), nullable=True),
        sa.Column("pending_secret", encrypted_field_factory.create(sa.String(256))),
        sa.Column("pending_expires_on", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["ab_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", name="uq_user_totp_user_id"),
    )


def downgrade() -> None:
    drop_table(TABLE_NAME)

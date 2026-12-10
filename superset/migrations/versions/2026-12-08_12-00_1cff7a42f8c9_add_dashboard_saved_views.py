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
"""add dashboard_saved_views table

Revision ID: 1cff7a42f8c9
Revises: 5a779852c303
Create Date: 2026-12-08 12:00:00.000000

"""

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy_utils import UUIDType

from superset.migrations.shared.utils import (
    create_fks_for_table,
    create_index,
    create_table,
    drop_table,
)
from superset.utils.core import MediumText

# revision identifiers, used by Alembic.
revision = "1cff7a42f8c9"
down_revision = "5a779852c303"

TABLE_NAME = "dashboard_saved_views"


def upgrade() -> None:
    create_table(
        TABLE_NAME,
        Column("id", Integer, primary_key=True),
        Column("uuid", UUIDType(binary=True), nullable=False, unique=True),
        Column("dashboard_id", Integer, nullable=False),
        Column("user_id", Integer, nullable=False),
        Column("name", String(250), nullable=False),
        Column("is_default", Boolean, nullable=False, default=False),
        Column("json_state", MediumText(), nullable=False),
        # AuditMixinNullable columns
        Column("created_on", DateTime, nullable=True),
        Column("changed_on", DateTime, nullable=True),
        Column("created_by_fk", Integer, nullable=True),
        Column("changed_by_fk", Integer, nullable=True),
        UniqueConstraint(
            "dashboard_id",
            "user_id",
            "name",
            name="uq_dashboard_saved_views_dashboard_user_name",
        ),
    )
    create_index(TABLE_NAME, "ix_dashboard_saved_views_user_id", ["user_id"])
    create_fks_for_table(
        foreign_key_name="fk_dashboard_saved_views_dashboard_id_dashboards",
        table_name=TABLE_NAME,
        referenced_table="dashboards",
        local_cols=["dashboard_id"],
        remote_cols=["id"],
        ondelete="CASCADE",
    )
    create_fks_for_table(
        foreign_key_name="fk_dashboard_saved_views_user_id_ab_user",
        table_name=TABLE_NAME,
        referenced_table="ab_user",
        local_cols=["user_id"],
        remote_cols=["id"],
        ondelete="CASCADE",
    )
    create_fks_for_table(
        foreign_key_name="fk_dashboard_saved_views_created_by_fk_ab_user",
        table_name=TABLE_NAME,
        referenced_table="ab_user",
        local_cols=["created_by_fk"],
        remote_cols=["id"],
        ondelete="SET NULL",
    )
    create_fks_for_table(
        foreign_key_name="fk_dashboard_saved_views_changed_by_fk_ab_user",
        table_name=TABLE_NAME,
        referenced_table="ab_user",
        local_cols=["changed_by_fk"],
        remote_cols=["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    drop_table(TABLE_NAME)

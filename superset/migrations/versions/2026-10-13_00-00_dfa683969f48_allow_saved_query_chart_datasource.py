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
"""allow saved_query chart datasource

Revision ID: dfa683969f48
Revises: b8f3a2c91d64
Create Date: 2026-10-13 00:00:00.000000

"""

import logging

import sqlalchemy as sa
from alembic import op
from sqlalchemy.orm import declarative_base

from superset import db
from superset.migrations.shared.utils import table_has_check_constraint

# revision identifiers, used by Alembic.
revision = "dfa683969f48"
down_revision = "b8f3a2c91d64"

Base = declarative_base()

logger = logging.getLogger("alembic.env")


class Slice(Base):  # type: ignore
    __tablename__ = "slices"

    id = sa.Column(sa.Integer, primary_key=True)
    datasource_type = sa.Column(sa.String(200))


def upgrade() -> None:
    # Update chart datasource constraint to allow saved_query, matching
    # CreateChartCommand/UpdateChartCommand.validate_chart_datasource_type
    # (apache/superset#29697), which now accepts a saved_query as a valid,
    # persistent chart datasource alongside table and semantic_view. The
    # constraint can be missing on MySQL, which ignored CHECK clauses before
    # 8.0.16.
    has_constraint = table_has_check_constraint("slices", "ck_chart_datasource")
    with op.batch_alter_table("slices") as batch_op:
        if has_constraint:
            batch_op.drop_constraint("ck_chart_datasource", type_="check")
        batch_op.create_check_constraint(
            "ck_chart_datasource",
            "datasource_type in ('table', 'semantic_view', 'saved_query')",
        )


def downgrade() -> None:
    # Any chart persisted with datasource_type == saved_query would violate
    # the stricter constraint being restored below, so reassign those rows
    # first (mirrors the cleanup in 7e67aecbf3f1_chart_ds_constraint.py).
    bind = op.get_bind()
    session = db.Session(bind=bind)
    for slc in session.query(Slice).filter(Slice.datasource_type == "saved_query"):
        logger.warning(
            "downgrading slice.id = %s from datasource_type saved_query to table",
            slc.id,
        )
        slc.datasource_type = "table"
        session.add(slc)
    session.commit()
    session.close()

    has_constraint = table_has_check_constraint("slices", "ck_chart_datasource")
    with op.batch_alter_table("slices") as batch_op:
        if has_constraint:
            batch_op.drop_constraint("ck_chart_datasource", type_="check")
        batch_op.create_check_constraint(
            "ck_chart_datasource",
            "datasource_type in ('table', 'semantic_view')",
        )

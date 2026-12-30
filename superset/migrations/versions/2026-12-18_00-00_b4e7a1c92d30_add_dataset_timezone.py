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
"""add the dataset timezone column

A dataset time zone set before this column existed stays in ``extra["timezone"]``,
which is still read.

Revision ID: b4e7a1c92d30
Revises: 2b6281b2a760
Create Date: 2026-12-18 00:00:00.000000
"""

import logging

import sqlalchemy as sa
from alembic import op

from superset.migrations.shared.utils import add_columns, drop_columns
from superset.utils import json

logger = logging.getLogger("alembic.env")

revision = "b4e7a1c92d30"
down_revision = "2b6281b2a760"

# ``tables_version`` mirrors every column of ``tables`` for version history.
TABLES = ("tables", "tables_version")


def upgrade() -> None:
    for table in TABLES:
        add_columns(table, sa.Column("timezone", sa.String(length=255), nullable=True))


def _move_zones_to_extra() -> None:
    """
    Keep each zone in ``extra["timezone"]``, which wins over the older value.

    An empty zone is kept too: it is a choice of no zone.
    """
    datasets = sa.table(
        "tables",
        sa.column("id", sa.Integer),
        sa.column("timezone", sa.String),
        sa.column("extra", sa.Text),
    )
    bind = op.get_bind()
    rows = bind.execute(
        sa.select(datasets.c.id, datasets.c.timezone, datasets.c.extra).where(
            datasets.c.timezone.is_not(None)
        )
    ).all()
    for dataset_id, zone, raw_extra in rows:
        try:
            extra = json.loads(raw_extra or "{}")
            extra = {} if extra is None else extra
        except ValueError:
            extra = None
        if not isinstance(extra, dict):
            logger.warning(
                "Dataset %s: the time zone %r is lost, because its extra settings "
                "are not a JSON object",
                dataset_id,
                zone,
            )
            continue
        bind.execute(
            sa.update(datasets)
            .where(datasets.c.id == dataset_id)
            .values(extra=json.dumps({**extra, "timezone": zone}))
        )


def downgrade() -> None:
    _move_zones_to_extra()
    for table in reversed(TABLES):
        drop_columns(table, "timezone")

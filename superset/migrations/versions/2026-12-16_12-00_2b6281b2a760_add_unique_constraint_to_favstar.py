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
"""add unique constraint to favstar

A user can favorite a given chart or dashboard at most once, but nothing at
the database level enforced it: ``ChartDAO.add_favorite`` and
``DashboardDAO.add_favorite`` checked for an existing row and then inserted,
which races. This adds a unique constraint on
``favstar (user_id, class_name, obj_id)`` (SIP-99C, #25828).

Pre-flight: deletes duplicate rows, keeping the oldest (lowest ``id``) row per
``(user_id, class_name, obj_id)``. Rows with a NULL in any of those columns
are left alone: every supported database treats NULLs as distinct in a unique
constraint, so they cannot violate it.

The downgrade drops the constraint. Rows deleted by the upgrade are not
restored; they were exact duplicates of a row that is kept.

Revision ID: 2b6281b2a760
Revises: 9aa4bdb1ec05
Create Date: 2026-12-16 12:00:00.000000

"""

import logging

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

from superset.migrations.shared.utils import create_index

# revision identifiers, used by Alembic.
revision = "2b6281b2a760"
down_revision = "9aa4bdb1ec05"

logger = logging.getLogger("alembic.env")

TABLE_NAME = "favstar"
CONSTRAINT_NAME = "uq_favstar_user_id_class_name_obj_id"
COLUMNS = ["user_id", "class_name", "obj_id"]
# Created on MySQL downgrade only, if no other index covers the user_id FK.
USER_ID_INDEX_NAME = "idx_favstar_user_id"


def _has_unique_constraint(bind: Connection) -> bool:
    return any(
        uc.get("name") == CONSTRAINT_NAME
        for uc in sa.inspect(bind).get_unique_constraints(TABLE_NAME)
    )


def _delete_duplicates(bind: Connection) -> int:
    """
    Delete duplicate ``(user_id, class_name, obj_id)`` rows, keeping ``MIN(id)``.

    The ids to delete are selected with a positive ``IN`` over a derived
    table: MySQL rejects ``DELETE FROM t WHERE id IN (SELECT ... FROM t ...)``
    with error 1093 unless the inner SELECT is materialized. A ``NOT IN``
    against every kept id is avoided because Postgres plans it as a
    non-hashed subplan (quadratic) once the estimated number of groups no
    longer fits in ``work_mem``.
    """
    favstar = sa.table(TABLE_NAME, sa.column("id"), *(sa.column(c) for c in COLUMNS))
    all_set = sa.and_(*(favstar.c[c].is_not(None) for c in COLUMNS))
    keep = (
        sa.select(
            *(favstar.c[c] for c in COLUMNS),
            sa.func.min(favstar.c.id).label("keep_id"),
        )
        .where(all_set)
        .group_by(*(favstar.c[c] for c in COLUMNS))
        .having(sa.func.count() > 1)
        .subquery("keep")
    )
    dup = favstar.alias("dup")
    doomed = (
        sa.select(dup.c.id)
        .join(keep, sa.and_(*(dup.c[c] == keep.c[c] for c in COLUMNS)))
        .where(dup.c.id != keep.c.keep_id)
        .subquery("doomed")
    )
    result = bind.execute(
        sa.delete(favstar).where(favstar.c.id.in_(sa.select(doomed.c.id)))
    )
    deleted = result.rowcount or 0
    if deleted:
        logger.warning(
            "Deleted %d duplicate row(s) from %s before adding %s",
            deleted,
            TABLE_NAME,
            CONSTRAINT_NAME,
        )
    return deleted


def upgrade() -> None:
    bind = op.get_bind()
    # On MySQL the DELETE commits before the DDL runs, so a failed run can be
    # retried; skip if a previous run already added the constraint.
    if _has_unique_constraint(bind):
        logger.info("%s already has %s; skipping", TABLE_NAME, CONSTRAINT_NAME)
        return

    _delete_duplicates(bind)

    # batch_alter_table recreates the table on SQLite, which cannot add a
    # constraint with ALTER TABLE; other dialects get a plain ALTER TABLE.
    with op.batch_alter_table(TABLE_NAME) as batch_op:
        batch_op.create_unique_constraint(CONSTRAINT_NAME, COLUMNS)


def _has_other_user_id_index(bind: Connection) -> bool:
    return any(
        ix.get("name") != CONSTRAINT_NAME
        and (ix.get("column_names") or [None])[0] == "user_id"
        for ix in sa.inspect(bind).get_indexes(TABLE_NAME)
    )


def downgrade() -> None:
    """
    Drop the unique constraint. Duplicates deleted by the upgrade stay deleted.
    """
    bind = op.get_bind()
    if not _has_unique_constraint(bind):
        logger.info("%s has no %s; skipping", TABLE_NAME, CONSTRAINT_NAME)
        return

    # InnoDB silently drops the implicit index it made for the user_id foreign
    # key once another index with user_id as its first column exists, and
    # then refuses to drop that index (error 1553). Make sure an index for
    # the foreign key survives the drop.
    if bind.dialect.name == "mysql" and not _has_other_user_id_index(bind):
        create_index(TABLE_NAME, USER_ID_INDEX_NAME, ["user_id"])

    with op.batch_alter_table(TABLE_NAME) as batch_op:
        batch_op.drop_constraint(CONSTRAINT_NAME, type_="unique")

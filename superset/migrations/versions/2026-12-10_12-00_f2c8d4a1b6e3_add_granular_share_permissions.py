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
"""add granular share permissions

Revision ID: f2c8d4a1b6e3
Revises: 5a779852c303
Create Date: 2026-12-10 12:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "f2c8d4a1b6e3"
down_revision = "5a779852c303"

from alembic import op  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402
from sqlalchemy.orm import Load, Session  # noqa: E402

from superset.migrations.shared.security_converge import (  # noqa: E402
    _find_pvm,
    add_pvms,
    delete_pvms,
    logger,
    Pvm,
    Role,
)

SHARE_CHART = Pvm("Superset", "can_share_chart")

NEW_PVMS = {
    "Superset": (
        "can_copy_chart_permalink",
        "can_share_chart_email",
        "can_embed_chart",
    )
}


def do_upgrade(session: Session) -> None:
    """
    Grant the granular chart share permissions to every role holding
    ``can_share_chart``.

    Unlike the granular export migration, ``can_share_chart`` is kept: it
    still gates the Share menu as a whole, and the new permissions only
    narrow which of its items a role sees when ``GRANULAR_SHARE_CONTROLS``
    is enabled. Granting all three keeps every role's Share menu as it was
    once the flag is turned on.

    The revision can meet a database it has already converted (e.g. when
    ``alembic_version`` is stamped back to its parent). A role that already
    holds any granular share permission is left as it is, so a re-run does
    not undo an admin's narrowing of that role.
    """
    new_pvms = add_pvms(session, NEW_PVMS)
    share_chart = _find_pvm(session, SHARE_CHART.view, SHARE_CHART.permission)
    if share_chart is None:
        return

    roles = session.query(Role).options(Load(Role).joinedload(Role.permissions)).all()
    for role in roles:
        if share_chart not in role.permissions:
            continue
        if any(new_pvm in role.permissions for new_pvm in new_pvms):
            logger.info("Keeping %s: granular share perms already set", role)
            continue
        logger.info("Adding %s to %s", new_pvms, role)
        role.permissions.extend(new_pvms)


def do_downgrade(session: Session) -> None:
    delete_pvms(
        session,
        [Pvm(view, perm) for view, perms in NEW_PVMS.items() for perm in perms],
    )


def upgrade():
    bind = op.get_bind()
    session = Session(bind=bind)
    do_upgrade(session)
    try:
        session.commit()
    except SQLAlchemyError as ex:
        session.rollback()
        raise Exception(f"An error occurred while upgrading permissions: {ex}") from ex


def downgrade():
    bind = op.get_bind()
    session = Session(bind=bind)
    do_downgrade(session)
    try:
        session.commit()
    except SQLAlchemyError as ex:
        session.rollback()
        raise Exception(
            f"An error occurred while downgrading permissions: {ex}"
        ) from ex

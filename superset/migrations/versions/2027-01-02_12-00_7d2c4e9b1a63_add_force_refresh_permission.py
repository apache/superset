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
"""add force refresh permission

Revision ID: 7d2c4e9b1a63
Revises: 5cbb7533c185
Create Date: 2027-01-02 12:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "7d2c4e9b1a63"
down_revision = "5cbb7533c185"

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

FORCE_REFRESH = Pvm("Superset", "can_force_refresh")


def do_upgrade(session: Session) -> None:
    """
    Grant ``can_force_refresh`` to every role that can read charts.

    Until now those roles could force a refresh without a permission of its own,
    and ``superset init`` only updates the built-in roles.
    """
    (force_refresh,) = add_pvms(
        session, {FORCE_REFRESH.view: (FORCE_REFRESH.permission,)}
    )
    read_chart = _find_pvm(session, "Chart", "can_read")
    if read_chart is None:
        return

    roles = session.query(Role).options(Load(Role).joinedload(Role.permissions)).all()
    for role in roles:
        if read_chart in role.permissions and force_refresh not in role.permissions:
            logger.info("Adding %s to %s", force_refresh, role)
            role.permissions.append(force_refresh)


def do_downgrade(session: Session) -> None:
    delete_pvms(session, [FORCE_REFRESH])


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

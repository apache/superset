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
"""restore can_csv for roles with granular export permissions

Revision ID: 9aa4bdb1ec05
Revises: 13b4f8cd7ce7
Create Date: 2026-12-07 22:35:00.000000

"""

# revision identifiers, used by Alembic.
revision = "9aa4bdb1ec05"
down_revision = "13b4f8cd7ce7"

from alembic import op  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402
from sqlalchemy.orm import Load, Session  # noqa: E402

from superset.migrations.shared.security_converge import (  # noqa: E402
    _find_pvm,
    add_pvms,
    logger,
    Role,
)

# can_csv also gates data export with the flag off, so only roles that can
# already export data get it back.
GRANULAR_EXPORT_PERMISSIONS = ("can_export_data",)


def do_upgrade(session: Session) -> None:
    """
    Grant ``can_csv`` back to every role holding ``can_export_data``.

    ``a1b2c3d4e5f6`` replaced ``can_csv`` with the granular export permissions
    on every role. With ``GRANULAR_EXPORT_CONTROLS`` off, exports are still
    gated on ``can_csv``, and ``superset init`` restores it for the built-in
    roles only, so custom roles lost their export access. Nothing is removed.
    """
    (can_csv,) = add_pvms(session, {"Superset": ("can_csv",)})
    granular_pvms = [
        pvm
        for permission_name in GRANULAR_EXPORT_PERMISSIONS
        if (pvm := _find_pvm(session, "Superset", permission_name)) is not None
    ]

    roles = session.query(Role).options(Load(Role).joinedload(Role.permissions)).all()
    for role in roles:
        if can_csv in role.permissions:
            continue
        if any(pvm in role.permissions for pvm in granular_pvms):
            logger.info("Adding %s to %s", can_csv, role)
            role.permissions.append(can_csv)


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
    """
    Keep ``can_csv`` on the roles: the upgrade cannot tell which roles held it
    before, and removing it would take export access away again.
    """

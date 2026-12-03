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
"""grant can_userinfo on UserInfo to roles that could open Settings > Info

``UserInfoView`` (the ``/user_info/`` profile page behind Settings > Info) was
gated by ``can_read`` on ``user`` and is gated by ``can_userinfo`` on
``UserInfo`` instead (#43089). ``sync_role_definitions`` grants the new
permission to the built-in Admin, Alpha and Gamma roles, but it never touches
custom roles, so a custom role that held the old permission would lose access
to its own profile page on upgrade.

This migration gives every role holding ``can_read`` on ``user`` the new
``can_userinfo`` on ``UserInfo`` as well. It only adds: the old permission is
left on every role and is not deleted. On MySQL/MariaDB's default
case-insensitive collation the ``user`` view menu is the same row as FAB's
``User`` view menu (user management), so deleting it would strip unrelated
access. For the same reason the view-menu name is matched case-insensitively
in Python: on those backends the row may be stored as either spelling, and on
case-sensitive backends a role reading ``User`` already holds more than the
profile page grants.

Revision ID: f3aeb46c8210
Revises: d8b11b8e1abb
Create Date: 2026-12-03 00:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "f3aeb46c8210"
down_revision = "d8b11b8e1abb"

import logging  # noqa: E402

from alembic import op  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402
from sqlalchemy.orm import Load, Session  # noqa: E402

from superset.migrations.shared.security_converge import (  # noqa: E402
    add_pvms,
    Permission,
    PermissionView,
    Role,
    ViewMenu,
)

logger = logging.getLogger("alembic.env")

LEGACY_VIEW_MENU = "user"
LEGACY_PERMISSION = "can_read"
NEW_VIEW_MENU = "UserInfo"
NEW_PERMISSION = "can_userinfo"


def _legacy_pvm_ids(session: Session) -> set[int]:
    """Return the ids of every ``can_read`` PVM on a ``user`` view menu.

    The view-menu name is compared in Python rather than SQL so the match is
    case-insensitive on every backend (see the module docstring).
    """
    rows = (
        session.query(PermissionView.id, ViewMenu.name)
        .join(Permission, PermissionView.permission_id == Permission.id)
        .join(ViewMenu, PermissionView.view_menu_id == ViewMenu.id)
        .filter(Permission.name == LEGACY_PERMISSION)
        .all()
    )
    return {
        pvm_id
        for pvm_id, view_name in rows
        if (view_name or "").lower() == LEGACY_VIEW_MENU
    }


def do_upgrade(session: Session) -> None:
    legacy_ids = _legacy_pvm_ids(session)
    if not legacy_ids:
        logger.info("No legacy Settings > Info permission found; nothing to do.")
        return

    roles = session.query(Role).options(Load(Role).joinedload(Role.permissions)).all()
    roles_to_grant = [
        role for role in roles if any(pvm.id in legacy_ids for pvm in role.permissions)
    ]
    if not roles_to_grant:
        return

    (new_pvm,) = add_pvms(session, {NEW_VIEW_MENU: (NEW_PERMISSION,)})
    for role in roles_to_grant:
        if new_pvm not in role.permissions:
            logger.info("Add %s to %s", new_pvm, role)
            role.permissions.append(new_pvm)


def do_downgrade(session: Session) -> None:
    """Intentionally a no-op.

    The upgrade removes nothing, so roles still hold the old permission the
    previous code checks. The added ``can_userinfo`` on ``UserInfo`` grant is
    also what ``sync_role_definitions`` gives the built-in roles, so it is
    left in place rather than guessed at.
    """


def upgrade() -> None:
    bind = op.get_bind()
    session = Session(bind=bind)
    do_upgrade(session)
    try:
        session.commit()
    except SQLAlchemyError as ex:
        session.rollback()
        raise Exception(f"An error occurred while upgrading permissions: {ex}") from ex


def downgrade() -> None:
    pass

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
"""Custom roles keep Settings > Info after ``UserInfoView`` moves from
``can_read`` on ``user`` to ``can_userinfo`` on ``UserInfo`` (#43089)."""

from __future__ import annotations

from importlib import import_module

import pytest
from sqlalchemy.orm import Session

from superset.migrations.shared.security_converge import (
    Base,
    Permission,
    PermissionView,
    Role,
    ViewMenu,
)

migration = import_module(
    "superset.migrations.versions."
    "2026-12-03_00-00_f3aeb46c8210_grant_userinfo_pvm_to_legacy_profile_roles"
)


@pytest.fixture(autouse=True)
def setup_tables(session: Session) -> None:
    """``security_converge`` has its own declarative ``Base``, so the shared
    in-memory SQLite ``session`` needs its tables created explicitly."""
    Base.metadata.create_all(session.get_bind())


def _make_pvm(session: Session, view_name: str, permission_name: str) -> PermissionView:
    view = session.query(ViewMenu).filter_by(name=view_name).one_or_none()
    if view is None:
        view = ViewMenu(name=view_name)
        session.add(view)
    permission = session.query(Permission).filter_by(name=permission_name).one_or_none()
    if permission is None:
        permission = Permission(name=permission_name)
        session.add(permission)
    session.flush()
    pvm = PermissionView(view_menu=view, permission=permission)
    session.add(pvm)
    session.flush()
    return pvm


def _perm_names(role: Role) -> set[tuple[str, str]]:
    return {(pvm.permission.name, pvm.view_menu.name) for pvm in role.permissions}


def test_custom_role_with_legacy_pvm_gains_new_pvm_and_keeps_old(
    session: Session,
) -> None:
    legacy = _make_pvm(session, "user", "can_read")
    unrelated = _make_pvm(session, "Dashboard", "can_read")
    session.add(Role(name="ProfileReader", permissions=[legacy, unrelated]))
    session.commit()

    migration.do_upgrade(session)
    session.commit()

    role = session.query(Role).filter_by(name="ProfileReader").one()
    assert _perm_names(role) == {
        ("can_read", "user"),
        ("can_read", "Dashboard"),
        ("can_userinfo", "UserInfo"),
    }


def test_view_menu_name_is_matched_case_insensitively(session: Session) -> None:
    """On MySQL's default collation the ``user`` view menu shares a row with
    FAB's ``User``, stored under whichever spelling was inserted first."""
    upper = _make_pvm(session, "User", "can_read")
    session.add(Role(name="UpperCaseRow", permissions=[upper]))
    session.commit()

    migration.do_upgrade(session)
    session.commit()

    role = session.query(Role).filter_by(name="UpperCaseRow").one()
    assert ("can_userinfo", "UserInfo") in _perm_names(role)
    assert ("can_read", "User") in _perm_names(role)


def test_roles_without_legacy_pvm_are_untouched(session: Session) -> None:
    legacy = _make_pvm(session, "user", "can_read")
    other_perm_same_view = _make_pvm(session, "user", "can_write")
    session.add(Role(name="HasLegacy", permissions=[legacy]))
    session.add(Role(name="NoLegacy", permissions=[other_perm_same_view]))
    session.commit()

    migration.do_upgrade(session)
    session.commit()

    role = session.query(Role).filter_by(name="NoLegacy").one()
    assert _perm_names(role) == {("can_write", "user")}


def test_noop_when_no_role_holds_legacy_pvm(session: Session) -> None:
    _make_pvm(session, "user", "can_read")
    session.commit()

    migration.do_upgrade(session)
    session.commit()

    assert session.query(ViewMenu).filter_by(name="UserInfo").count() == 0


def test_idempotent_and_reuses_existing_new_pvm(session: Session) -> None:
    legacy = _make_pvm(session, "user", "can_read")
    existing_new = _make_pvm(session, "UserInfo", "can_userinfo")
    session.add(Role(name="AlreadyGranted", permissions=[legacy, existing_new]))
    session.add(Role(name="NotYetGranted", permissions=[legacy]))
    session.commit()

    migration.do_upgrade(session)
    migration.do_upgrade(session)
    session.commit()

    assert (
        session.query(PermissionView)
        .join(ViewMenu)
        .filter(ViewMenu.name == "UserInfo")
        .count()
        == 1
    )
    for name in ("AlreadyGranted", "NotYetGranted"):
        role = session.query(Role).filter_by(name=name).one()
        assert [
            pvm for pvm in role.permissions if pvm.view_menu.name == "UserInfo"
        ] == [existing_new]

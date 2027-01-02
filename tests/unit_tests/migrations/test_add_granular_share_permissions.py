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
"""Migration-level tests for ``f2c8d4a1b6e3`` (granular share permissions).

The migration grants ``can_copy_chart_permalink``, ``can_share_chart_email``
and ``can_embed_chart`` to every role holding ``can_share_chart``, and keeps
``can_share_chart`` itself, since it still gates the Share menu as a whole.
"""

from __future__ import annotations

from importlib import import_module

import pytest
from pytest_mock import MockerFixture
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
    "2026-12-10_12-00_f2c8d4a1b6e3_add_granular_share_permissions"
)

GRANULAR = {"can_copy_chart_permalink", "can_share_chart_email", "can_embed_chart"}


@pytest.fixture(autouse=True)
def setup_tables(session: Session) -> None:
    engine = session.get_bind()
    Base.metadata.create_all(engine)


def _make_pvm(session: Session, permission_name: str) -> PermissionView:
    view = session.query(ViewMenu).filter_by(name="Superset").one_or_none()
    if view is None:
        view = ViewMenu(name="Superset")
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


def _perm_names(session: Session, role_name: str) -> set[str]:
    role = session.query(Role).filter_by(name=role_name).one()
    return {pvm.permission.name for pvm in role.permissions}


def _pvm_names(session: Session) -> set[str]:
    return {
        name
        for (name,) in session.query(Permission.name)
        .join(PermissionView, PermissionView.permission_id == Permission.id)
        .all()
    }


def test_grants_granular_permissions_to_roles_with_can_share_chart(
    session: Session,
) -> None:
    share_chart = _make_pvm(session, "can_share_chart")
    session.add(Role(name="Sharer", permissions=[share_chart]))
    session.add(Role(name="NoShare", permissions=[]))
    session.commit()

    migration.do_upgrade(session)
    session.commit()

    assert _perm_names(session, "Sharer") == {"can_share_chart"} | GRANULAR
    assert _perm_names(session, "NoShare") == set()
    assert GRANULAR <= _pvm_names(session)


def test_creates_permissions_without_can_share_chart(session: Session) -> None:
    """The new permissions exist even when no ``can_share_chart`` PVM does,
    so an admin can assign them before ``superset init`` runs."""
    session.add(Role(name="NoShare", permissions=[]))
    session.commit()

    migration.do_upgrade(session)
    session.commit()

    assert GRANULAR <= _pvm_names(session)
    assert _perm_names(session, "NoShare") == set()


def test_rerun_keeps_narrowed_roles(session: Session) -> None:
    """A role already holding some granular share permission was narrowed
    on purpose; a re-run must not grant it the others."""
    share_chart = _make_pvm(session, "can_share_chart")
    permalink = _make_pvm(session, "can_copy_chart_permalink")
    _make_pvm(session, "can_share_chart_email")
    _make_pvm(session, "can_embed_chart")
    session.add(Role(name="LinkOnly", permissions=[share_chart, permalink]))
    session.add(Role(name="Sharer", permissions=[share_chart]))
    session.commit()

    migration.do_upgrade(session)
    session.commit()

    assert _perm_names(session, "LinkOnly") == {
        "can_share_chart",
        "can_copy_chart_permalink",
    }
    assert _perm_names(session, "Sharer") == {"can_share_chart"} | GRANULAR


def test_is_idempotent(session: Session) -> None:
    share_chart = _make_pvm(session, "can_share_chart")
    session.add(Role(name="Sharer", permissions=[share_chart]))
    session.commit()

    migration.do_upgrade(session)
    session.commit()
    first = _perm_names(session, "Sharer")
    migration.do_upgrade(session)
    session.commit()

    assert _perm_names(session, "Sharer") == first == {"can_share_chart"} | GRANULAR


def test_downgrade_removes_granular_permissions(session: Session) -> None:
    share_chart = _make_pvm(session, "can_share_chart")
    session.add(Role(name="Sharer", permissions=[share_chart]))
    session.commit()

    migration.do_upgrade(session)
    session.commit()
    migration.do_downgrade(session)
    session.commit()

    assert _perm_names(session, "Sharer") == {"can_share_chart"}
    assert not GRANULAR & _pvm_names(session)


def test_upgrade_commits_its_session(session: Session, mocker: MockerFixture) -> None:
    share_chart = _make_pvm(session, "can_share_chart")
    session.add(Role(name="Sharer", permissions=[share_chart]))
    session.commit()

    mocker.patch.object(migration, "op").get_bind.return_value = session.get_bind()
    migration.upgrade()
    session.expire_all()

    assert _perm_names(session, "Sharer") == {"can_share_chart"} | GRANULAR

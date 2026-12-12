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
"""Migration-level tests for ``9aa4bdb1ec05`` (restore ``can_csv``).

``a1b2c3d4e5f6`` replaced ``can_csv`` with the granular export permissions on
every role. With ``GRANULAR_EXPORT_CONTROLS`` off, exports still check
``can_csv``, and ``superset init`` only gives it back to the built-in roles,
so custom roles lost CSV download. This revision grants ``can_csv`` back to
every role that holds ``can_export_data``.
"""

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
    "2026-12-07_22-35_9aa4bdb1ec05_restore_can_csv_for_granular_export_roles"
)
granular_migration = import_module(
    "superset.migrations.versions."
    "2026-03-02_12-00_a1b2c3d4e5f6_add_granular_export_permissions"
)

GRANULAR = {"can_export_data", "can_export_image", "can_copy_clipboard"}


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


def _perm_names(session: Session, role_name: str) -> list[str]:
    role = session.query(Role).filter_by(name=role_name).one()
    return sorted(pvm.permission.name for pvm in role.permissions)


def _can_csv_count(session: Session) -> int:
    return (
        session.query(PermissionView)
        .join(Permission)
        .filter(Permission.name == "can_csv")
        .count()
    )


def test_custom_role_keeps_csv_export_after_granular_migration(
    session: Session,
) -> None:
    """A custom role that had ``can_csv`` before the granular export migration
    holds ``can_csv`` again, next to the granular permissions."""
    can_csv = _make_pvm(session, "can_csv")
    session.add(Role(name="CustomViewer", permissions=[can_csv]))
    session.commit()

    granular_migration.do_upgrade(session)
    session.commit()
    migration.do_upgrade(session)
    session.commit()

    assert _perm_names(session, "CustomViewer") == sorted(GRANULAR | {"can_csv"})


def test_grants_can_csv_only_to_roles_with_export_data(
    session: Session,
) -> None:
    """``can_csv`` is recreated when missing and granted only to roles holding
    ``can_export_data``; image-only and clipboard-only roles never had data export."""
    export_data = _make_pvm(session, "can_export_data")
    export_image = _make_pvm(session, "can_export_image")
    copy_clipboard = _make_pvm(session, "can_copy_clipboard")
    session.add(
        Role(
            name="AllGranular", permissions=[export_data, export_image, copy_clipboard]
        )
    )
    session.add(Role(name="ImageOnly", permissions=[export_image]))
    session.add(Role(name="ClipboardOnly", permissions=[copy_clipboard]))
    session.add(Role(name="NoExport", permissions=[]))
    session.commit()

    migration.do_upgrade(session)
    session.commit()

    assert _perm_names(session, "AllGranular") == sorted(GRANULAR | {"can_csv"})
    assert _perm_names(session, "ImageOnly") == ["can_export_image"]
    assert _perm_names(session, "ClipboardOnly") == ["can_copy_clipboard"]
    assert _perm_names(session, "NoExport") == []
    assert _can_csv_count(session) == 1


def test_leaves_roles_that_already_hold_can_csv_unchanged(
    session: Session,
) -> None:
    can_csv = _make_pvm(session, "can_csv")
    copy_clipboard = _make_pvm(session, "can_copy_clipboard")
    session.add(Role(name="Gammaish", permissions=[can_csv, copy_clipboard]))
    session.add(Role(name="LegacyOnly", permissions=[can_csv]))
    session.commit()

    migration.do_upgrade(session)
    session.commit()

    assert _perm_names(session, "Gammaish") == ["can_copy_clipboard", "can_csv"]
    assert _perm_names(session, "LegacyOnly") == ["can_csv"]
    assert _can_csv_count(session) == 1


def test_is_idempotent(session: Session) -> None:
    export_data = _make_pvm(session, "can_export_data")
    session.add(Role(name="DataOnly", permissions=[export_data]))
    session.commit()

    migration.do_upgrade(session)
    session.commit()
    migration.do_upgrade(session)
    session.commit()

    assert _perm_names(session, "DataOnly") == ["can_csv", "can_export_data"]
    assert _can_csv_count(session) == 1

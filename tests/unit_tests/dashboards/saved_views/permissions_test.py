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
from unittest.mock import PropertyMock

from flask import current_app
from flask_appbuilder.security.sqla.models import Role
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from superset import security_manager
from superset.security.manager import SupersetSecurityManager


def test_init_migrates_saved_view_grants_and_syncs_builtin_roles(
    app_context: None, session: Session, mocker: MockerFixture
) -> None:
    """Role sync preserves custom grants and provisions the renamed permission."""
    Role.metadata.create_all(session.get_bind())
    mocker.patch.object(
        SupersetSecurityManager,
        "session",
        new_callable=PropertyMock,
        return_value=session,
    )
    sm = security_manager
    reader = sm.add_role("SavedViewReader")
    writer = sm.add_role("SavedViewWriter")
    for role, permission in [(reader, "can_read"), (writer, "can_write")]:
        old = sm.add_permission_view_menu(permission, "DashboardSavedViewRestApi")
        sm.add_permission_role(role, old)
        sm.add_permission_view_menu(permission, "DashboardSavedView")
    mocker.patch.object(sm, "create_custom_permissions")
    mocker.patch.object(sm, "create_missing_perms")
    mocker.patch.object(sm, "clean_perms")
    mocker.patch.dict(current_app.config, {"PUBLIC_ROLE_LIKE": None})

    for _ in range(2):
        sm.sync_role_definitions()
        session.expire_all()
        for name in ["Admin", "Alpha", "Gamma"]:
            grants = {
                (pvm.permission.name, pvm.view_menu.name)
                for pvm in sm.find_role(name).permissions
            }
            assert {
                ("can_read", "DashboardSavedView"),
                ("can_write", "DashboardSavedView"),
            } <= grants
            assert not any(view == "DashboardSavedViewRestApi" for _, view in grants)
        for name, expected in [
            ("SavedViewReader", {"can_read"}),
            ("SavedViewWriter", {"can_write"}),
            ("sql_lab", set()),
        ]:
            grants = {
                pvm.permission.name
                for pvm in sm.find_role(name).permissions
                if pvm.view_menu.name == "DashboardSavedView"
            }
            assert grants == expected
        assert sm.find_view_menu("DashboardSavedViewRestApi") is None

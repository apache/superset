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
"""Tests for the Admin-only permission checks on roles and the guest role."""

import logging
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask import current_app
from flask_appbuilder.security.sqla.models import (
    Permission,
    PermissionView,
    Role,
    ViewMenu,
)
from pytest_mock import MockerFixture

from superset import db, security_manager
from superset.security.manager import _summarize_permissions

MANAGER_LOGGER = "superset.security.manager"


def _pvm(permission: str | None, view_menu: str | None) -> PermissionView:
    return PermissionView(
        permission=Permission(name=permission) if permission else None,
        view_menu=ViewMenu(name=view_menu) if view_menu else None,
    )


def _role(name: str, *pvms: PermissionView) -> Role:
    return Role(name=name, permissions=list(pvms))


def test_get_admin_only_permissions_names_them_sorted() -> None:
    role = _role(
        "User manager",
        _pvm("can_write", "User"),
        _pvm("can_read", "Dashboard"),
        _pvm("can_write", "Role"),
        # A write on a read-only model view is kept for Admin as well.
        _pvm("can_write", "Database"),
        _pvm("can_read", "Database"),
    )

    assert security_manager.get_admin_only_permissions(role) == [
        "can_write on Database",
        "can_write on Role",
        "can_write on User",
    ]


def test_get_admin_only_permissions_skips_what_role_sync_hands_out() -> None:
    """Permissions the stock Alpha, Gamma and sql_lab roles hold are not named."""
    role = _role(
        "Analyst",
        # `_is_accessible_to_all`: on an Admin-only view menu, granted to all.
        _pvm("can_userinfo", "UserDBModelView"),
        _pvm("can_recent_activity", "Log"),
        # `_is_sql_lab_pvm`: on an Admin-only view menu, granted to sql_lab.
        _pvm("menu_access", "SQL Lab"),
        _pvm("can_upload", "Database"),
        _pvm("datasource_access", "[examples].[births](id:1)"),
    )

    assert security_manager.get_admin_only_permissions(role) == []


def test_get_admin_only_permissions_is_empty_for_admin_and_empty_roles() -> None:
    admin = _role(security_manager.auth_role_admin, _pvm("can_write", "Role"))

    assert security_manager.get_admin_only_permissions(admin) == []
    assert security_manager.get_admin_only_permissions(_role("Empty")) == []


def test_get_admin_only_permissions_ignores_dangling_rows() -> None:
    """A permission view missing either side is skipped, not an error."""
    role = _role("Partial", _pvm(None, "Role"), _pvm("can_write", None))

    assert security_manager.get_admin_only_permissions(role) == []


def test_get_admin_only_permissions_skips_legacy_password_rows() -> None:
    """Rows role sync drops before classifying any role are not named."""
    role = _role(
        "Upgraded",
        _pvm("can_this_form_get", "ResetPasswordView"),
        _pvm("can_this_form_post", "ResetPasswordView"),
        _pvm("can_this_form_get", "ResetMyPasswordView"),
        _pvm("can_this_form_post", "ResetMyPasswordView"),
        _pvm("resetpasswords", "UserDBModelView"),
        _pvm("resetmypassword", "UserDBModelView"),
    )

    assert security_manager.get_admin_only_permissions(role) == []


def test_summarize_permissions_caps_the_list() -> None:
    names = [f"can_write on View{i}" for i in range(12)]

    assert _summarize_permissions(names[:2]) == (
        "can_write on View0, can_write on View1"
    )
    assert _summarize_permissions(names) == ", ".join(names[:10]) + " and 2 more"


@pytest.fixture
def embedded(mocker: MockerFixture) -> MagicMock:
    return mocker.patch("superset.is_feature_enabled", return_value=True)


def _set_guest_role(mocker: MockerFixture, name: str) -> None:
    mocker.patch.dict("flask.current_app.config", {"GUEST_ROLE_NAME": name})


def test_guest_role_check_skipped_when_embedding_is_off(
    mocker: MockerFixture, caplog: pytest.LogCaptureFixture
) -> None:
    mocker.patch("superset.is_feature_enabled", return_value=False)
    _set_guest_role(mocker, security_manager.auth_role_admin)
    find_role = mocker.patch.object(security_manager, "find_role")

    with caplog.at_level(logging.WARNING, logger=MANAGER_LOGGER):
        security_manager.check_guest_role_permissions()

    assert caplog.text == ""
    find_role.assert_not_called()


def test_guest_role_check_warns_for_the_admin_role(
    mocker: MockerFixture, embedded: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    _set_guest_role(mocker, security_manager.auth_role_admin)
    find_role = mocker.patch.object(security_manager, "find_role")

    with caplog.at_level(logging.WARNING, logger=MANAGER_LOGGER):
        security_manager.check_guest_role_permissions()

    assert "GUEST_ROLE_NAME is set to the Admin role" in caplog.text
    find_role.assert_not_called()
    embedded.assert_called_once_with("EMBEDDED_SUPERSET")


def test_guest_role_check_warns_for_admin_only_permissions(
    mocker: MockerFixture, embedded: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    _set_guest_role(mocker, "Embedded")
    mocker.patch.object(
        security_manager,
        "find_role",
        return_value=_role(
            "Embedded", _pvm("can_read", "Dashboard"), _pvm("can_write", "Role")
        ),
    )

    with caplog.at_level(logging.WARNING, logger=MANAGER_LOGGER):
        security_manager.check_guest_role_permissions()

    assert (
        "GUEST_ROLE_NAME role Embedded holds 1 permission(s) that role sync "
        "keeps for Admin alone: can_write on Role."
    ) in caplog.text


@pytest.mark.parametrize(
    "role",
    [None, _role("Embedded", _pvm("can_read", "Dashboard"))],
    ids=["missing role", "scoped role"],
)
def test_guest_role_check_is_quiet_otherwise(
    mocker: MockerFixture,
    embedded: MagicMock,
    caplog: pytest.LogCaptureFixture,
    role: Role | None,
) -> None:
    _set_guest_role(mocker, "Embedded")
    mocker.patch.object(security_manager, "find_role", return_value=role)

    with caplog.at_level(logging.WARNING, logger=MANAGER_LOGGER):
        security_manager.check_guest_role_permissions()

    assert caplog.text == ""


@pytest.mark.parametrize("public_role_like", [None, "Public", "Gamma"])
def test_role_sync_runs_the_guest_role_check(
    mocker: MockerFixture, public_role_like: str | None
) -> None:
    """``superset init`` reaches the check once the roles are settled,
    whichever way the Public role is configured."""
    mocker.patch.dict(
        "flask.current_app.config", {"PUBLIC_ROLE_LIKE": public_role_like}
    )
    for name in ("create_custom_permissions", "create_missing_perms", "clean_perms"):
        mocker.patch.object(security_manager, name)
    set_role = mocker.patch.object(security_manager, "set_role")
    copy_role = mocker.patch.object(security_manager, "copy_role")
    mocker.patch.object(security_manager, "_get_all_pvms", return_value=[])
    mocker.patch("superset.extensions.permissions.refresh_recorded_resources")
    check = mocker.patch.object(security_manager, "check_guest_role_permissions")

    security_manager.sync_role_definitions()

    check.assert_called_once_with()
    synced = [call.args[0] for call in set_role.call_args_list]
    assert synced == ["Admin", "Alpha", "Gamma", "sql_lab"] + (
        ["Public"] if public_role_like == "Public" else []
    )
    if public_role_like == "Gamma":
        copy_role.assert_called_once_with("Gamma", "Public", merge=True)
    else:
        copy_role.assert_not_called()


@pytest.fixture
def custom_role() -> Iterator[tuple[Role, dict[str, int]]]:
    """A role plus one Admin-only and one ordinary permission view, persisted."""
    # The role tables live in Flask-AppBuilder's metadata. ``db.metadata`` is a
    # separate registry holding only ``db.Model`` tables that other test modules
    # declare, which this fixture has no use for.
    Role.metadata.create_all(db.engine)
    pvms = {
        "admin_only": _pvm("can_write", "Role"),
        "ordinary": _pvm("can_read", "Dashboard"),
    }
    role = Role(name="Sub admin")
    db.session.add_all([role, *pvms.values()])
    db.session.commit()
    try:
        yield role, {key: pvm.id for key, pvm in pvms.items()}
    finally:
        db.session.rollback()
        role.permissions = []
        db.session.delete(role)
        for pvm in pvms.values():
            db.session.delete(pvm.permission)
            db.session.delete(pvm.view_menu)
            db.session.delete(pvm)
        db.session.commit()


def _post_permissions(client: Any, role_id: int, pvm_ids: list[int]) -> Any:
    return client.post(
        f"/api/v1/security/roles/{role_id}/permissions",
        json={"permission_view_menu_ids": pvm_ids},
    )


def test_role_permissions_api_records_admin_only_permissions(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    custom_role: tuple[Role, dict[str, int]],
) -> None:
    role, pvm_ids = custom_role
    audit = mocker.patch("superset.security.manager._log_audit_event")

    with caplog.at_level(logging.WARNING, logger=MANAGER_LOGGER):
        response = _post_permissions(client, role.id, list(pvm_ids.values()))

    assert response.status_code == 200
    assert response.json == {
        "result": {"permission_view_menu_ids": list(pvm_ids.values())}
    }
    audit.assert_called_once_with(
        "RolePermissionsUpdated",
        {
            "role_name": "Sub admin",
            "role_id": role.id,
            "permission_count": 2,
            "admin_only_permissions": ["can_write on Role"],
        },
    )
    assert (
        "Role Sub admin holds 1 permission(s) that role sync keeps for "
        "Admin alone: can_write on Role"
    ) in caplog.text


def test_role_permissions_api_records_ordinary_permissions_quietly(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    custom_role: tuple[Role, dict[str, int]],
) -> None:
    role, pvm_ids = custom_role
    audit = mocker.patch("superset.security.manager._log_audit_event")

    with caplog.at_level(logging.WARNING, logger=MANAGER_LOGGER):
        response = _post_permissions(client, role.id, [pvm_ids["ordinary"]])

    assert response.status_code == 200
    audit.assert_called_once_with(
        "RolePermissionsUpdated",
        {
            "role_name": "Sub admin",
            "role_id": role.id,
            "permission_count": 1,
            "admin_only_permissions": [],
        },
    )
    assert caplog.text == ""


def test_role_permissions_api_records_nothing_when_refused(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    custom_role: tuple[Role, dict[str, int]],
) -> None:
    role, pvm_ids = custom_role
    audit = mocker.patch("superset.security.manager._log_audit_event")

    with caplog.at_level(logging.WARNING, logger=MANAGER_LOGGER):
        assert _post_permissions(client, role.id + 1000, [1]).status_code == 404
        assert (
            client.post(
                f"/api/v1/security/roles/{role.id}/permissions", json={"nope": []}
            ).status_code
            == 400
        )

    audit.assert_not_called()
    assert caplog.text == ""


def test_role_permissions_api_records_each_save_with_its_own_values(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    custom_role: tuple[Role, dict[str, int]],
) -> None:
    """A second save committed before the first one is recorded does not
    change what the first record says."""
    from flask_appbuilder.models.sqla.interface import SQLAInterface

    role, pvm_ids = custom_role
    role_id = role.id
    audit = mocker.patch("superset.security.manager._log_audit_event")
    original_edit = SQLAInterface.edit
    second_save: list[Any] = []

    def edit_then_save_again(self: SQLAInterface, item: Any, **kwargs: Any) -> None:
        original_edit(self, item, **kwargs)
        if not second_save:
            # The first save has committed and has not been recorded yet.
            second_save.append(None)
            second_save[0] = _post_permissions(
                current_app.test_client(), role_id, list(pvm_ids.values())
            )

    mocker.patch.object(SQLAInterface, "edit", edit_then_save_again)

    first_save = _post_permissions(client, role_id, [pvm_ids["ordinary"]])

    assert first_save.status_code == 200
    assert second_save[0].status_code == 200
    records = {
        call.args[1]["permission_count"]: call.args[1] for call in audit.call_args_list
    }
    assert [call.args[0] for call in audit.call_args_list] == [
        "RolePermissionsUpdated",
        "RolePermissionsUpdated",
    ]
    assert records == {
        1: {
            "role_name": "Sub admin",
            "role_id": role_id,
            "permission_count": 1,
            "admin_only_permissions": [],
        },
        2: {
            "role_name": "Sub admin",
            "role_id": role_id,
            "permission_count": 2,
            "admin_only_permissions": ["can_write on Role"],
        },
    }


def _saved_permission_ids(role_id: int) -> list[int]:
    db.session.expire_all()
    return sorted(pvm.id for pvm in db.session.get(Role, role_id).permissions)


def test_role_permissions_api_saves_when_the_record_cannot_be_prepared(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    custom_role: tuple[Role, dict[str, int]],
) -> None:
    """A failure while classifying the permissions is logged; the save still
    answers 200 and a record of the change is still written."""
    role, pvm_ids = custom_role
    role_id = role.id
    audit = mocker.patch("superset.security.manager._log_audit_event")
    mocker.patch.object(
        security_manager, "_is_admin_only", side_effect=RuntimeError("lookup failed")
    )
    rollback = mocker.spy(db.session, "rollback")

    with caplog.at_level(logging.WARNING, logger=MANAGER_LOGGER):
        response = _post_permissions(client, role_id, list(pvm_ids.values()))

    assert response.status_code == 200
    assert response.json == {
        "result": {"permission_view_menu_ids": list(pvm_ids.values())}
    }
    assert _saved_permission_ids(role_id) == sorted(pvm_ids.values())
    assert f"Could not prepare the audit record for role {role_id}" in caplog.text
    assert "lookup failed" in caplog.text
    # The save starts from a clean transaction.
    rollback.assert_called_once_with()
    audit.assert_called_once_with(
        "RolePermissionsUpdated",
        {
            "role_name": None,
            "role_id": role_id,
            "permission_count": None,
            "admin_only_permissions": None,
        },
    )


def test_role_permissions_api_saves_when_the_record_cannot_be_written(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    custom_role: tuple[Role, dict[str, int]],
) -> None:
    """A failure while writing the record is logged; the save still answers
    200 and the warning about the role is still logged."""
    role, pvm_ids = custom_role
    role_id = role.id
    mocker.patch(
        "superset.security.manager._log_audit_event",
        side_effect=RuntimeError("logger down"),
    )

    with caplog.at_level(logging.WARNING, logger=MANAGER_LOGGER):
        response = _post_permissions(client, role_id, list(pvm_ids.values()))

    assert response.status_code == 200
    assert _saved_permission_ids(role_id) == sorted(pvm_ids.values())
    assert f"Could not write the audit record for role {role_id}" in caplog.text
    assert "logger down" in caplog.text
    assert "Role Sub admin holds 1 permission(s)" in caplog.text


def test_role_permissions_api_leaves_a_malformed_body_to_the_parent(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    custom_role: tuple[Role, dict[str, int]],
) -> None:
    """Preparing the record neither answers for the parent nor logs when the
    body is not what the endpoint accepts."""
    role, pvm_ids = custom_role
    url = f"/api/v1/security/roles/{role.id}/permissions"
    audit = mocker.patch("superset.security.manager._log_audit_event")

    with caplog.at_level(logging.WARNING, logger=MANAGER_LOGGER):
        not_json = client.post(url, data="{", content_type="application/json")
        wrong_type = client.post(url, json={"permission_view_menu_ids": "all"})
        not_an_object = client.post(url, json=[pvm_ids["ordinary"]])

    assert not_json.status_code == 400
    assert wrong_type.status_code == 400
    assert not_an_object.status_code == 400
    assert caplog.text == ""
    audit.assert_not_called()


def test_role_permissions_api_counts_repeated_and_unknown_ids_once(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    custom_role: tuple[Role, dict[str, int]],
) -> None:
    """The record counts what the save stores: an id sent twice is one
    permission and an id that resolves to nothing is none."""
    role, pvm_ids = custom_role
    role_id = role.id
    ordinary = pvm_ids["ordinary"]
    audit = mocker.patch("superset.security.manager._log_audit_event")

    response = _post_permissions(client, role_id, [ordinary, ordinary, 987654])

    assert response.status_code == 200
    assert _saved_permission_ids(role_id) == [ordinary]
    assert audit.call_args.args[1]["permission_count"] == 1


def test_role_permissions_api_records_an_emptied_role(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    custom_role: tuple[Role, dict[str, int]],
) -> None:
    role, _ = custom_role
    audit = mocker.patch("superset.security.manager._log_audit_event")

    assert _post_permissions(client, role.id, []).status_code == 200

    audit.assert_called_once_with(
        "RolePermissionsUpdated",
        {
            "role_name": "Sub admin",
            "role_id": role.id,
            "permission_count": 0,
            "admin_only_permissions": [],
        },
    )


def test_role_permissions_api_saves_when_the_session_cannot_be_reset(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    custom_role: tuple[Role, dict[str, int]],
) -> None:
    role, pvm_ids = custom_role
    role_id = role.id
    mocker.patch("superset.security.manager._log_audit_event")
    mocker.patch.object(
        security_manager, "_is_admin_only", side_effect=RuntimeError("lookup failed")
    )

    with (
        patch.object(
            db.session, "rollback", side_effect=RuntimeError("connection gone")
        ),
        caplog.at_level(logging.WARNING, logger=MANAGER_LOGGER),
    ):
        response = _post_permissions(client, role_id, list(pvm_ids.values()))

    assert response.status_code == 200
    assert (
        f"Could not reset the session after preparing the audit record for "
        f"role {role_id}"
    ) in caplog.text
    assert "connection gone" in caplog.text


def test_role_permissions_api_looks_permissions_up_in_batches(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    custom_role: tuple[Role, dict[str, int]],
) -> None:
    role, pvm_ids = custom_role
    audit = mocker.patch("superset.security.manager._log_audit_event")
    mocker.patch("superset.security.manager._PVM_LOOKUP_BATCH", 1)

    assert _post_permissions(client, role.id, list(pvm_ids.values())).status_code == 200

    assert audit.call_args.args[1]["permission_count"] == 2
    assert audit.call_args.args[1]["admin_only_permissions"] == ["can_write on Role"]


def test_role_permissions_api_prepares_the_record_without_flushing(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    custom_role: tuple[Role, dict[str, int]],
) -> None:
    """Preparing the record reads with autoflush off, so it cannot write
    anything ahead of the save."""
    from flask_appbuilder.models.sqla.interface import SQLAInterface

    role, pvm_ids = custom_role
    mocker.patch("superset.security.manager._log_audit_event")
    original_get = SQLAInterface.get
    autoflush: list[bool] = []

    def get(self: SQLAInterface, *args: Any, **kwargs: Any) -> Any:
        autoflush.append(db.session.autoflush)
        return original_get(self, *args, **kwargs)

    mocker.patch.object(SQLAInterface, "get", get)

    assert _post_permissions(client, role.id, [pvm_ids["ordinary"]]).status_code == 200

    # The first lookup is the record's, the second the parent's.
    assert autoflush == [False, True]

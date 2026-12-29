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
"""Who may change a saved widget: ``WidgetDAO.editable_widget_ids`` through the
widget API, and ``editor_widget_ids``, editorship alone."""

from typing import Any

import pytest
from flask_appbuilder.security.sqla.models import Role
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import security_manager
from superset.daos.widget import editor_widget_ids, WidgetDAO
from superset.subjects.models import Subject
from superset.subjects.types import SubjectType
from superset.utils.core import override_user
from tests.unit_tests.widgets.fixtures import MakeUser, MakeWidget

WIDGETS_ON = pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"WIDGETS": True}}], indirect=True
)


@pytest.fixture
def widget_write(mocker: MockerFixture) -> Any:
    """Grant the role permission the widget API's writes take, and only it."""
    return mocker.patch.object(
        security_manager,
        "can_access",
        side_effect=lambda permission, view: (
            (permission, view) == ("can_write", "Widget")
        ),
    )


@WIDGETS_ON
def test_editors_and_admins_may_edit(
    make_user: MakeUser, make_widget: MakeWidget, widget_write: Any
) -> None:
    admin, _ = make_user("admin", "Admin")
    alice_user, alice = make_user("alice", "Gamma")
    bob_user, bob = make_user("bob", "Gamma")
    widget = str(make_widget("shared", editors=[alice], viewers=[bob]).uuid)

    with override_user(admin):
        assert WidgetDAO.editable_widget_ids([widget]) == {widget}
    with override_user(alice_user):
        assert WidgetDAO.editable_widget_ids([widget]) == {widget}
    with override_user(bob_user):
        assert WidgetDAO.editable_widget_ids([widget]) == set()


@WIDGETS_ON
def test_role_subjects_may_edit(
    tables: Session, make_user: MakeUser, make_widget: MakeWidget, widget_write: Any
) -> None:
    analyst_user, _ = make_user("analyst", "Gamma", "analysts")
    analysts_role = tables.query(Role).filter_by(name="analysts").one()
    analysts = Subject(
        label="analysts", type=SubjectType.ROLE, role_id=analysts_role.id
    )
    tables.add(analysts)
    tables.flush()
    widget = str(make_widget("edited by analysts", editors=[analysts]).uuid)

    with override_user(analyst_user):
        assert WidgetDAO.editable_widget_ids([widget]) == {widget}


@WIDGETS_ON
def test_guests_edit_nothing(
    mocker: MockerFixture,
    make_user: MakeUser,
    make_widget: MakeWidget,
    widget_write: Any,
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    widget = str(make_widget("shared", editors=[alice]).uuid)
    mocker.patch.object(security_manager, "is_guest_user", return_value=True)

    with override_user(alice_user):
        assert WidgetDAO.editable_widget_ids([widget]) == set()
        assert editor_widget_ids([widget]) == set()


@WIDGETS_ON
def test_unknown_and_malformed_ids_are_ignored(
    make_user: MakeUser, make_widget: MakeWidget, widget_write: Any
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    widget = str(make_widget("mine", editors=[alice]).uuid)
    unknown = "00000000-0000-0000-0000-000000000000"

    with override_user(alice_user):
        assert WidgetDAO.editable_widget_ids([widget, unknown, "not-a-uuid"]) == {
            widget
        }
        assert WidgetDAO.editable_widget_ids([]) == set()


@WIDGETS_ON
def test_a_role_without_widget_write_may_edit_nothing(
    mocker: MockerFixture, make_user: MakeUser, make_widget: MakeWidget
) -> None:
    admin, _ = make_user("admin", "Admin")
    alice_user, alice = make_user("alice", "Gamma")
    widget = str(make_widget("mine", editors=[alice]).uuid)
    can_access = mocker.patch.object(security_manager, "can_access", return_value=False)

    for user in (admin, alice_user):
        with override_user(user):
            assert WidgetDAO.editable_widget_ids([widget]) == set()
    can_access.assert_called_with("can_write", "Widget")


@WIDGETS_ON
def test_widgets_whose_props_the_api_refuses_are_left_out(
    make_user: MakeUser, make_widget: MakeWidget, widget_write: Any
) -> None:
    """The widget API takes no props for a structural type, nor for a type no
    longer registered, so neither widget's content can change there."""
    alice_user, alice = make_user("alice", "Gamma")
    tab = str(make_widget("Tab", editors=[alice], widget_type="tab").uuid)
    # Its extension is gone, so its type is no longer registered.
    orphan = str(
        make_widget(
            "Orphan", editors=[alice], widget_type="extensions.gone.kpi.kpi"
        ).uuid
    )
    tile = str(make_widget("Revenue", editors=[alice]).uuid)

    with override_user(alice_user):
        assert WidgetDAO.editable_widget_ids([tab, orphan, tile]) == {tile}
        # Their editor is still their editor.
        assert editor_widget_ids([tab, orphan, tile]) == {tab, orphan, tile}


@pytest.mark.parametrize(
    ("app", "editable"),
    [
        ({"FEATURE_FLAGS": {"WIDGETS": False, "CANVAS": False}}, False),
        # Canvas places saved widgets, so it turns the widget API on too.
        ({"FEATURE_FLAGS": {"WIDGETS": False, "CANVAS": True}}, True),
    ],
    indirect=["app"],
    ids=["neither", "canvas"],
)
def test_the_widget_api_must_be_on(
    make_user: MakeUser, make_widget: MakeWidget, widget_write: Any, editable: bool
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    widget = str(make_widget("mine", editors=[alice]).uuid)

    with override_user(alice_user):
        assert WidgetDAO.editable_widget_ids([widget]) == (
            {widget} if editable else set()
        )


def test_editorship_alone_needs_neither_the_flag_nor_widget_write(
    mocker: MockerFixture, make_user: MakeUser, make_widget: MakeWidget
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    bob_user, bob = make_user("bob", "Gamma")
    widget = str(make_widget("shared", editors=[alice], viewers=[bob]).uuid)
    can_access = mocker.patch.object(security_manager, "can_access", return_value=False)

    # Without WIDGETS or CANVAS, and without can_write on Widget.
    with override_user(alice_user):
        assert editor_widget_ids([widget]) == {widget}
    with override_user(bob_user):
        assert editor_widget_ids([widget]) == set()
    can_access.assert_not_called()

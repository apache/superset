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
"""``WidgetDAO.editable_widget_ids``: who may change a saved widget, without a
canvas."""

from flask_appbuilder.security.sqla.models import Role
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import security_manager
from superset.daos.widget import WidgetDAO
from superset.subjects.models import Subject
from superset.subjects.types import SubjectType
from superset.utils.core import override_user
from tests.unit_tests.widgets.fixtures import MakeUser, MakeWidget


def test_editors_and_admins_may_edit(
    make_user: MakeUser, make_widget: MakeWidget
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


def test_role_subjects_may_edit(
    tables: Session, make_user: MakeUser, make_widget: MakeWidget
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


def test_guests_edit_nothing(
    mocker: MockerFixture, make_user: MakeUser, make_widget: MakeWidget
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    widget = str(make_widget("shared", editors=[alice]).uuid)
    mocker.patch.object(security_manager, "is_guest_user", return_value=True)

    with override_user(alice_user):
        assert WidgetDAO.editable_widget_ids([widget]) == set()


def test_unknown_and_malformed_ids_are_ignored(
    make_user: MakeUser, make_widget: MakeWidget
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    widget = str(make_widget("mine", editors=[alice]).uuid)
    unknown = "00000000-0000-0000-0000-000000000000"

    with override_user(alice_user):
        assert WidgetDAO.editable_widget_ids([widget, unknown, "not-a-uuid"]) == {
            widget
        }
        assert WidgetDAO.editable_widget_ids([]) == set()

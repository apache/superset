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
"""
Changes to users, roles and groups keep at least one active administrator.

Covers the Users, Roles and Groups APIs (/api/v1/security/...) and the legacy
Flask-AppBuilder views (/users/edit/<pk>, /groups/edit/<pk>).
"""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

from flask import current_app
from flask_appbuilder.security.sqla.models import assoc_user_role, Group, Role
from sqlalchemy.exc import DBAPIError

from superset import db, security_manager
from superset.daos.user import ActiveAdminRequiredError, UserDAO
from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.constants import ADMIN_USERNAME

# A role of its own stands in for Admin, so each test controls exactly who the
# administrators are without touching the shared admin user it logs in as.
ADMIN_ROLE = "keep_check_admin"
GROUP = "keep_check_admins"
MESSAGE = (
    "Superset needs at least one active administrator, and this change "
    "would leave none."
)


class KeepActiveAdminTestCase(SupersetTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.user_ids: list[int] = []
        self.role = security_manager.add_role(ADMIN_ROLE)
        self.gamma_id = security_manager.find_role("Gamma").id
        db.session.commit()
        self.role_id = self.role.id
        patcher = patch.dict(current_app.config, {"AUTH_ROLE_ADMIN": ADMIN_ROLE})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.login(ADMIN_USERNAME)

    def tearDown(self) -> None:
        self.logout()
        db.session.rollback()
        for group in db.session.query(Group).filter(Group.name.like(f"{GROUP}%")):
            db.session.delete(group)
        db.session.flush()
        for user_id in self.user_ids:
            if user := db.session.get(security_manager.user_model, user_id):
                user.roles = []
                user.groups = []
                db.session.flush()
                UserDAO.prepare_delete(user)
                db.session.delete(user)
        if role := db.session.query(Role).filter_by(name=ADMIN_ROLE).one_or_none():
            db.session.delete(role)
        db.session.commit()
        super().tearDown()

    def make_user(self, name: str, admin: bool = True, active: bool = True) -> int:
        user = self.create_user(
            f"keep_{name}",
            "general",
            ADMIN_ROLE if admin else "Gamma",
            email=f"keep_{name}@example.org",
        )
        user.active = active
        db.session.commit()
        self.user_ids.append(user.id)
        return user.id

    def make_group(self, user_ids: list[int], admin: bool = True) -> int:
        group = Group(
            name=GROUP,
            roles=[db.session.get(Role, self.role_id)] if admin else [],
            users=[
                db.session.get(security_manager.user_model, user_id)
                for user_id in user_ids
            ],
        )
        db.session.add(group)
        db.session.commit()
        return group.id

    def active_admin_ids(self) -> set[int]:
        db.session.expire_all()
        return {
            user.id
            for user_id in self.user_ids
            if (user := db.session.get(security_manager.user_model, user_id))
            and user.active
            and ADMIN_ROLE in {r.name for r in security_manager.get_user_roles(user)}
        }


class TestKeepActiveAdminApi(KeepActiveAdminTestCase):
    def assert_refused(self, response: Any, still_admin: int) -> None:
        assert response.status_code == 422, response.json
        assert response.json["message"] == MESSAGE
        assert self.active_admin_ids() == {still_admin}

    def test_refuses_to_deactivate_the_last_active_admin(self) -> None:
        admin_id = self.make_user("only")
        # Neither of these counts: one is inactive, the other is not an admin.
        self.make_user("inactive", active=False)
        self.make_user("gamma", admin=False)

        response = self.client.put(
            f"/api/v1/security/users/{admin_id}", json={"active": False}
        )

        self.assert_refused(response, admin_id)

    def test_refuses_to_take_the_role_from_the_last_active_admin(self) -> None:
        admin_id = self.make_user("only")

        response = self.client.put(
            f"/api/v1/security/users/{admin_id}", json={"roles": [self.gamma_id]}
        )

        self.assert_refused(response, admin_id)

    def test_refuses_to_take_the_last_active_admin_out_of_its_group(self) -> None:
        admin_id = self.make_user("via_group", admin=False)
        self.make_group([admin_id])

        response = self.client.put(
            f"/api/v1/security/users/{admin_id}", json={"groups": []}
        )

        self.assert_refused(response, admin_id)

    def test_allows_all_three_while_another_active_admin_remains(self) -> None:
        other_id = self.make_user("other")
        first_id = self.make_user("first")
        second_id = self.make_user("second")
        third_id = self.make_user("third", admin=False)
        self.make_group([third_id])

        for user_id, payload in (
            (first_id, {"active": False}),
            (second_id, {"roles": [self.gamma_id]}),
            (third_id, {"groups": []}),
        ):
            response = self.client.put(
                f"/api/v1/security/users/{user_id}", json=payload
            )
            assert response.status_code == 200, response.json

        assert self.active_admin_ids() == {other_id}

    def test_allows_swapping_the_direct_role_for_a_group(self) -> None:
        admin_id = self.make_user("only")
        group_id = self.make_group([])

        response = self.client.put(
            f"/api/v1/security/users/{admin_id}",
            json={"roles": [self.gamma_id], "groups": [group_id]},
        )

        assert response.status_code == 200, response.json
        assert self.active_admin_ids() == {admin_id}

    def test_edits_are_not_refused_when_there_was_no_active_admin(self) -> None:
        inactive_id = self.make_user("inactive", active=False)
        gamma_id = self.make_user("gamma", admin=False)

        for user_id, payload in (
            (inactive_id, {"roles": [self.gamma_id]}),
            (gamma_id, {"first_name": "Renamed"}),
        ):
            response = self.client.put(
                f"/api/v1/security/users/{user_id}", json=payload
            )
            assert response.status_code == 200, response.json

    def test_refuses_to_leave_the_admin_role_without_an_active_user(self) -> None:
        admin_id = self.make_user("only")
        inactive_id = self.make_user("inactive", admin=False, active=False)
        gamma_id = self.make_user("gamma", admin=False)

        for user_ids in ([], [inactive_id]):
            response = self.client.put(
                f"/api/v1/security/roles/{self.role_id}/users",
                json={"user_ids": user_ids},
            )
            self.assert_refused(response, admin_id)

        # Handing the role to another active user is fine.
        response = self.client.put(
            f"/api/v1/security/roles/{self.role_id}/users",
            json={"user_ids": [gamma_id]},
        )
        assert response.status_code == 200, response.json
        assert self.active_admin_ids() == {gamma_id}

    def test_refuses_to_take_the_admin_role_from_the_last_group(self) -> None:
        admin_id = self.make_user("via_group", admin=False)
        self.make_group([admin_id])

        response = self.client.put(
            f"/api/v1/security/roles/{self.role_id}/groups", json={"group_ids": []}
        )

        self.assert_refused(response, admin_id)

    def test_refuses_group_edits_that_leave_no_active_admin(self) -> None:
        admin_id = self.make_user("via_group", admin=False)
        group_id = self.make_group([admin_id])

        for field in ("roles", "users"):
            response = self.client.put(
                f"/api/v1/security/groups/{group_id}", json={field: []}
            )
            self.assert_refused(response, admin_id)

        response = self.client.delete(f"/api/v1/security/groups/{group_id}")
        self.assert_refused(response, admin_id)

    def test_allows_group_edits_while_another_active_admin_remains(self) -> None:
        other_id = self.make_user("other")
        admin_id = self.make_user("via_group", admin=False)
        group_id = self.make_group([admin_id])

        response = self.client.put(
            f"/api/v1/security/groups/{group_id}", json={"users": []}
        )
        assert response.status_code == 200, response.json
        response = self.client.delete(f"/api/v1/security/groups/{group_id}")
        assert response.status_code == 200, response.json

        assert self.active_admin_ids() == {other_id}

    def test_refuses_to_delete_or_rename_the_admin_role(self) -> None:
        admin_id = self.make_user("via_group", admin=False)
        self.make_group([admin_id])

        response = self.client.put(
            f"/api/v1/security/roles/{self.role_id}", json={"name": "keep_renamed"}
        )
        self.assert_refused(response, admin_id)

        response = self.client.delete(f"/api/v1/security/roles/{self.role_id}")
        self.assert_refused(response, admin_id)

    def test_two_admins_demoted_at_once_leave_one(self) -> None:
        if db.session.get_bind().dialect.name == "sqlite":
            self.skipTest("SQLite has no row locks to make the changes take turns")

        first_id = self.make_user("first")
        second_id = self.make_user("second")
        app = current_app._get_current_object()
        started = threading.Event()
        outcome: dict[str, Any] = {}

        def deactivate_second() -> None:
            with app.app_context():
                try:
                    with UserDAO.keeping_an_active_admin():
                        started.set()
                        user = db.session.get(security_manager.user_model, second_id)
                        user.active = False
                        db.session.commit()
                except Exception as ex:  # noqa: BLE001
                    db.session.rollback()
                    outcome["error"] = ex
                finally:
                    db.session.remove()

        other = threading.Thread(target=deactivate_second)
        try:
            with UserDAO.keeping_an_active_admin():
                db.session.get(security_manager.user_model, first_id).active = False
                db.session.flush()
                other.start()
                # The other change waits for this one's lock on the role.
                assert not started.wait(timeout=2)
                db.session.commit()
            other.join(timeout=60)

            assert not other.is_alive()
            assert isinstance(outcome.get("error"), ActiveAdminRequiredError)
            assert self.active_admin_ids() == {second_id}
        finally:
            other.join(timeout=60)

    def test_two_admins_losing_the_role_at_once_leave_one(self) -> None:
        """
        The membership version of the race above, under REPEATABLE READ: each
        change takes the role from the other administrator, and the second one
        read the tables before the first committed.
        """
        if db.session.get_bind().dialect.name == "sqlite":
            self.skipTest("SQLite has no row locks to make the changes take turns")

        first_id = self.make_user("first")
        second_id = self.make_user("second")
        app = current_app._get_current_object()
        repeatable_read = {"isolation_level": "REPEATABLE READ"}
        has_read = threading.Event()
        started = threading.Event()
        outcome: dict[str, Any] = {}

        def take_the_role_from_first() -> None:
            with app.app_context():
                try:
                    db.session.connection(execution_options=repeatable_read)
                    # A request reads before it reaches the check (its own
                    # user, at least), which is when its snapshot is taken.
                    db.session.query(assoc_user_role).count()
                    has_read.set()
                    with UserDAO.keeping_an_active_admin():
                        started.set()
                        user = db.session.get(security_manager.user_model, first_id)
                        user.roles = []
                        db.session.commit()
                except Exception as ex:  # noqa: BLE001
                    db.session.rollback()
                    outcome["error"] = ex
                finally:
                    db.session.remove()

        other = threading.Thread(target=take_the_role_from_first)
        db.session.connection(execution_options=repeatable_read)
        try:
            with UserDAO.keeping_an_active_admin():
                db.session.get(security_manager.user_model, second_id).roles = []
                db.session.flush()
                other.start()
                assert has_read.wait(timeout=60)
                # The other change waits for this one's lock on the role.
                assert not started.wait(timeout=2)
                db.session.commit()
            other.join(timeout=60)

            assert not other.is_alive()
            # Refused outright where the locking read sees the first change
            # (MySQL), a serialization failure where it cannot (PostgreSQL).
            assert isinstance(
                outcome.get("error"), (ActiveAdminRequiredError, DBAPIError)
            )
            assert self.active_admin_ids() == {first_id}
        finally:
            other.join(timeout=60)
            db.session.rollback()


class TestKeepActiveAdminLegacyViews(KeepActiveAdminTestCase):
    def flashes(self) -> list[str]:
        with self.client.session_transaction() as session:
            return [str(message) for _, message in session.pop("_flashes", [])]

    @contextmanager
    def user_form(self, user_id: int) -> Iterator[dict[str, Any]]:
        """The edit form of ``user_id`` as loaded; posted on exit."""
        user = db.session.get(security_manager.user_model, user_id)
        form: dict[str, Any] = {
            "first_name": user.first_name,
            "last_name": user.last_name,
            "username": user.username,
            "email": user.email,
            "roles": [role.id for role in user.roles],
            "groups": [group.id for group in user.groups],
        }
        if user.active:
            form["active"] = "y"
        db.session.rollback()
        yield form
        self.client.post(f"/users/edit/{user_id}", data=form)

    def test_refuses_to_deactivate_the_last_active_admin(self) -> None:
        admin_id = self.make_user("only")

        with self.user_form(admin_id) as form:
            del form["active"]

        assert MESSAGE in self.flashes()
        assert self.active_admin_ids() == {admin_id}

    def test_refuses_to_take_the_role_from_the_last_active_admin(self) -> None:
        admin_id = self.make_user("only")

        with self.user_form(admin_id) as form:
            form["roles"] = [self.gamma_id]

        assert MESSAGE in self.flashes()
        assert self.active_admin_ids() == {admin_id}

    def test_refuses_to_take_the_last_active_admin_out_of_its_group(self) -> None:
        admin_id = self.make_user("via_group", admin=False)
        self.make_group([admin_id])

        with self.user_form(admin_id) as form:
            form["groups"] = []

        assert MESSAGE in self.flashes()
        assert self.active_admin_ids() == {admin_id}

    def test_allows_all_three_while_another_active_admin_remains(self) -> None:
        other_id = self.make_user("other")
        first_id = self.make_user("first")
        second_id = self.make_user("second")
        third_id = self.make_user("third", admin=False)
        self.make_group([third_id])

        with self.user_form(first_id) as form:
            del form["active"]
        with self.user_form(second_id) as form:
            form["roles"] = [self.gamma_id]
        with self.user_form(third_id) as form:
            form["groups"] = []

        assert MESSAGE not in self.flashes()
        assert self.active_admin_ids() == {other_id}

    def test_edits_are_not_refused_when_there_was_no_active_admin(self) -> None:
        gamma_id = self.make_user("gamma", admin=False)

        with self.user_form(gamma_id) as form:
            form["first_name"] = "Renamed"

        assert MESSAGE not in self.flashes()
        db.session.expire_all()
        user = db.session.get(security_manager.user_model, gamma_id)
        assert user.first_name == "Renamed"

    def test_refuses_group_edits_that_leave_no_active_admin(self) -> None:
        admin_id = self.make_user("via_group", admin=False)
        group_id = self.make_group([admin_id])

        for users, roles in (([admin_id], []), ([], [self.role_id])):
            self.client.post(
                f"/groups/edit/{group_id}",
                data={"name": GROUP, "label": "", "users": users, "roles": roles},
            )
            assert MESSAGE in self.flashes()
            assert self.active_admin_ids() == {admin_id}

    def test_allows_group_edits_while_another_active_admin_remains(self) -> None:
        other_id = self.make_user("other")
        admin_id = self.make_user("via_group", admin=False)
        group_id = self.make_group([admin_id])

        self.client.post(
            f"/groups/edit/{group_id}",
            data={"name": GROUP, "label": "", "users": [], "roles": [self.role_id]},
        )

        assert MESSAGE not in self.flashes()
        assert self.active_admin_ids() == {other_id}

    def test_refuses_to_rename_or_delete_the_admin_role(self) -> None:
        # Flask-AppBuilder itself refuses to delete a role that has users, so
        # this administrator has the role through a group.
        admin_id = self.make_user("via_group", admin=False)
        self.make_group([admin_id])

        self.client.post(f"/roles/edit/{self.role_id}", data={"name": "keep_renamed"})
        assert MESSAGE in self.flashes()
        assert self.active_admin_ids() == {admin_id}

        self.client.post(f"/roles/delete/{self.role_id}")
        assert MESSAGE in self.flashes()
        assert self.active_admin_ids() == {admin_id}

    def test_allows_deleting_the_admin_role_when_nobody_active_has_it(self) -> None:
        self.make_user("inactive", active=False)
        db.session.get(security_manager.user_model, self.user_ids[0]).roles = []
        db.session.commit()

        self.client.post(f"/roles/delete/{self.role_id}")

        assert MESSAGE not in self.flashes()
        db.session.expire_all()
        assert db.session.get(Role, self.role_id) is None

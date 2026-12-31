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
"""Deleting users through the Users API (DELETE /api/v1/security/users/<pk>)."""

import threading
from typing import Any
from unittest.mock import patch

import pytest
from flask import current_app
from flask_appbuilder.security.sqla.models import Group

from superset import db, security_manager
from superset.daos.user import UserDAO, UserDeletionBlockedError
from superset.models.core import FavStar
from superset.models.dashboard import Dashboard
from superset.reports.models import ReportSchedule, ReportScheduleType
from superset.subjects.models import Subject
from superset.subjects.sync import sync_user_subject
from superset.tasks.types import ExecutorType
from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.constants import ADMIN_USERNAME


class TestUserApiDelete(SupersetTestCase):
    def _remove_users(self, *user_ids: int) -> None:
        db.session.rollback()
        users = [
            user
            for user_id in user_ids
            if (user := db.session.get(security_manager.user_model, user_id))
        ]
        if users:
            UserDAO.delete(users)
        db.session.commit()

    def test_deletes_a_user_with_a_dashboard_and_a_favorite(self) -> None:
        user = self.create_user(
            "api_delete_leaver", "general", "Gamma", email="api_delete_leaver@a.org"
        )
        dashboard = Dashboard(
            dashboard_title="api_delete_leaver's dashboard", created_by_fk=user.id
        )
        db.session.add(dashboard)
        db.session.flush()
        db.session.add(
            FavStar(user_id=user.id, class_name="Dashboard", obj_id=dashboard.id)
        )
        db.session.commit()
        user_id, dashboard_id = user.id, dashboard.id

        try:
            self.login(ADMIN_USERNAME)
            response = self.client.delete(f"/api/v1/security/users/{user_id}")

            assert response.status_code == 200, response.json
            db.session.expire_all()
            assert db.session.get(security_manager.user_model, user_id) is None
            kept = db.session.get(Dashboard, dashboard_id)
            assert kept is not None
            assert kept.created_by_fk is None
            assert db.session.query(FavStar).filter_by(user_id=user_id).count() == 0
        finally:
            self.logout()
            db.session.rollback()
            db.session.query(FavStar).filter_by(obj_id=dashboard_id).delete()
            if dashboard := db.session.get(Dashboard, dashboard_id):
                db.session.delete(dashboard)
            db.session.commit()
            self._remove_users(user_id)

    def test_refuses_to_delete_your_own_account(self) -> None:
        # A separate admin, so a regression cannot delete the shared one.
        admin = self.create_user(
            "api_delete_admin", "general", "Admin", email="api_delete_admin@a.org"
        )
        admin_id = admin.id

        try:
            self.login("api_delete_admin", "general")
            response = self.client.delete(f"/api/v1/security/users/{admin_id}")

            assert response.status_code == 422
            assert response.json["message"] == "You cannot delete your own account."
            db.session.expire_all()
            assert db.session.get(security_manager.user_model, admin_id) is not None
        finally:
            self.logout()
            self._remove_users(admin_id)

    def test_refuses_to_delete_the_cache_warmup_user(self) -> None:
        user = self.create_user(
            "api_warmup_user", "general", "Gamma", email="api_warmup_user@a.org"
        )
        user_id = user.id

        try:
            self.login(ADMIN_USERNAME)
            # Spelled differently: the warm-up task finds it case-insensitively.
            with patch.dict(
                current_app.config, {"SUPERSET_CACHE_WARMUP_USER": "API_Warmup_User"}
            ):
                response = self.client.delete(f"/api/v1/security/users/{user_id}")

            assert response.status_code == 422
            assert "SUPERSET_CACHE_WARMUP_USER" in response.json["message"]
            db.session.expire_all()
            assert db.session.get(security_manager.user_model, user_id) is not None
        finally:
            self.logout()
            self._remove_users(user_id)

    def test_deleting_both_users_of_a_report_at_once_deactivates_it(self) -> None:
        if db.session.get_bind().dialect.name == "sqlite":
            self.skipTest("SQLite has no row locks to make the deletes take turns")

        creator = self.create_user(
            "race_creator", "general", "Gamma", email="race_creator@a.org"
        )
        modifier = self.create_user(
            "race_modifier", "general", "Gamma", email="race_modifier@a.org"
        )
        sync_user_subject(creator)
        sync_user_subject(modifier)
        schedule = ReportSchedule(
            type=ReportScheduleType.REPORT,
            name="report shared by two leavers",
            crontab="0 9 * * *",
            active=True,
            created_by_fk=creator.id,
            changed_by_fk=modifier.id,
        )
        db.session.add(schedule)
        db.session.flush()
        schedule.editors = (
            db.session.query(Subject)
            .filter(Subject.user_id.in_([creator.id, modifier.id]))
            .all()
        )
        db.session.commit()
        creator_id, modifier_id, schedule_id = creator.id, modifier.id, schedule.id
        app = current_app._get_current_object()
        outcome: dict[str, Any] = {}

        def delete_modifier() -> None:
            # Its own app context, so its own session and connection, like the
            # parallel request the Users list sends for a bulk delete.
            with app.app_context():
                try:
                    UserDAO.delete(
                        [db.session.get(security_manager.user_model, modifier_id)]
                    )
                    db.session.commit()
                except Exception as ex:  # noqa: BLE001
                    db.session.rollback()
                    outcome["error"] = ex

        other = threading.Thread(target=delete_modifier)
        try:
            with patch.dict(
                current_app.config, {"ALERT_REPORTS_EXECUTORS": [ExecutorType.EDITOR]}
            ):
                UserDAO.delete([creator])
                db.session.flush()
                # The creator's delete has decided but not committed yet.
                other.start()
                other.join(timeout=2)
                db.session.commit()
                other.join(timeout=60)

            assert not other.is_alive()
            assert "error" not in outcome, outcome
            db.session.expire_all()
            assert db.session.get(ReportSchedule, schedule_id).active is False
        finally:
            db.session.rollback()
            if schedule := db.session.get(ReportSchedule, schedule_id):
                db.session.delete(schedule)
            db.session.commit()
            self._remove_users(creator_id, modifier_id)

    def _admin_role_for_test(self, name: str) -> Any:
        # A role of its own stands in for Admin, so the test controls exactly
        # who the administrators are without touching the shared admin user.
        role = security_manager.add_role(name)
        db.session.commit()
        return role

    def _remove_role_and_group(self, role_name: str, group_name: str) -> None:
        db.session.rollback()
        if group := db.session.query(Group).filter_by(name=group_name).one_or_none():
            db.session.delete(group)
        if role := security_manager.find_role(role_name):
            db.session.delete(role)
        db.session.commit()

    def test_refuses_to_delete_the_last_admin_when_admin_comes_from_a_group(
        self,
    ) -> None:
        role = self._admin_role_for_test("group_check_admin")
        user = self.create_user(
            "group_only_admin", "general", "Gamma", email="group_only_admin@a.org"
        )
        group = Group(name="group_check_admins", roles=[role], users=[user])
        db.session.add(group)
        db.session.commit()
        user_id = user.id

        try:
            with patch.dict(
                current_app.config, {"AUTH_ROLE_ADMIN": "group_check_admin"}
            ):
                with pytest.raises(UserDeletionBlockedError):
                    UserDAO.check_can_delete(user)
        finally:
            self._remove_role_and_group("group_check_admin", "group_check_admins")
            self._remove_users(user_id)

    def test_allows_deleting_a_direct_admin_while_a_group_admin_remains(
        self,
    ) -> None:
        role = self._admin_role_for_test("group_check_admin")
        direct = self.create_user(
            "direct_admin", "general", "group_check_admin", email="direct@a.org"
        )
        via_group = self.create_user(
            "group_admin", "general", "Gamma", email="group_admin@a.org"
        )
        db.session.add(
            Group(name="group_check_admins", roles=[role], users=[via_group])
        )
        db.session.commit()
        direct_id, via_group_id = direct.id, via_group.id

        try:
            with patch.dict(
                current_app.config, {"AUTH_ROLE_ADMIN": "group_check_admin"}
            ):
                UserDAO.check_can_delete(direct)
        finally:
            self._remove_role_and_group("group_check_admin", "group_check_admins")
            self._remove_users(direct_id, via_group_id)

    def test_allows_deletes_that_take_no_active_admin_away(self) -> None:
        role = self._admin_role_for_test("group_check_admin")
        inactive = self.create_user(
            "inactive_admin", "general", "group_check_admin", email="inactive@a.org"
        )
        inactive.active = False
        other = self.create_user(
            "not_an_admin", "general", "Gamma", email="not_an_admin@a.org"
        )
        db.session.add(Group(name="group_check_admins", roles=[role], users=[]))
        db.session.commit()
        inactive_id, other_id = inactive.id, other.id

        try:
            with patch.dict(
                current_app.config, {"AUTH_ROLE_ADMIN": "group_check_admin"}
            ):
                # Nobody active holds the role, so neither delete takes the
                # last active administrator away: the inactive one does not
                # count, and the other user does not hold the role.
                UserDAO.check_can_delete(inactive)
                UserDAO.check_can_delete(other)
                UserDAO.check_can_delete(other, together_with=[inactive, other])
        finally:
            self._remove_role_and_group("group_check_admin", "group_check_admins")
            self._remove_users(inactive_id, other_id)

    def test_last_two_admins_deleted_at_once_under_repeatable_read(self) -> None:
        if db.session.get_bind().dialect.name == "sqlite":
            self.skipTest("SQLite has no row locks to make the deletes take turns")

        self._admin_role_for_test("race_check_admin")
        first = self.create_user(
            "race_admin_one", "general", "race_check_admin", email="one@a.org"
        )
        second = self.create_user(
            "race_admin_two", "general", "race_check_admin", email="two@a.org"
        )
        first_id, second_id = first.id, second.id
        db.session.commit()
        app = current_app._get_current_object()
        snapshot_taken = threading.Event()
        outcome: dict[str, Any] = {}

        def delete_second() -> None:
            with app.app_context():
                db.session.connection(
                    execution_options={"isolation_level": "REPEATABLE READ"}
                )
                # Any read now fixes this transaction's snapshot, before the
                # other delete commits.
                user = db.session.get(security_manager.user_model, second_id)
                db.session.query(security_manager.user_model).count()
                snapshot_taken.set()
                try:
                    UserDAO.delete([user])
                    db.session.commit()
                except Exception as ex:  # noqa: BLE001
                    db.session.rollback()
                    outcome["error"] = ex

        other = threading.Thread(target=delete_second)
        try:
            with patch.dict(
                current_app.config, {"AUTH_ROLE_ADMIN": "race_check_admin"}
            ):
                db.session.connection(
                    execution_options={"isolation_level": "REPEATABLE READ"}
                )
                UserDAO.delete([db.session.get(security_manager.user_model, first_id)])
                db.session.flush()
                other.start()
                assert snapshot_taken.wait(timeout=30)
                # Let the second delete reach the lock before this one commits.
                other.join(timeout=2)
                db.session.commit()
                other.join(timeout=60)

            assert not other.is_alive()
            db.session.expire_all()
            assert db.session.get(security_manager.user_model, first_id) is None
            # The second delete has to fail one way or another: refused by the
            # check, or aborted by the database as a conflicting update.
            assert "error" in outcome, "both of the last two admins were deleted"
            assert db.session.get(security_manager.user_model, second_id) is not None
        finally:
            db.session.rollback()
            self._remove_role_and_group("race_check_admin", "no_such_group")
            self._remove_users(first_id, second_id)

    def _delete_on_a_stale_active_flag(self, isolation_level: str) -> Exception:
        """Returns what stopped the delete."""
        if db.session.get_bind().dialect.name == "sqlite":
            self.skipTest("SQLite has no row locks to make the deletes take turns")

        self._admin_role_for_test("stale_check_admin")
        inactive = self.create_user(
            "stale_admin_inactive",
            "general",
            "stale_check_admin",
            email="stale_inactive@a.org",
        )
        inactive.active = False
        active = self.create_user(
            "stale_admin_active",
            "general",
            "stale_check_admin",
            email="stale_active@a.org",
        )
        db.session.commit()
        inactive_id, active_id = inactive.id, active.id
        app = current_app._get_current_object()
        loaded = threading.Event()
        others_committed = threading.Event()
        outcome: dict[str, Any] = {}

        def delete_inactive() -> None:
            with app.app_context():
                try:
                    db.session.connection(
                        execution_options={"isolation_level": isolation_level}
                    )
                    user = db.session.get(security_manager.user_model, inactive_id)
                    outcome["loaded_as_active"] = user.active
                    loaded.set()
                    # Meanwhile the account is reactivated and the other
                    # administrator deleted, both committed.
                    outcome["others_committed"] = others_committed.wait(timeout=30)
                except Exception as ex:  # noqa: BLE001
                    outcome["setup_error"] = ex
                    db.session.remove()
                    return
                try:
                    UserDAO.delete([user])
                    db.session.commit()
                except Exception as ex:  # noqa: BLE001
                    db.session.rollback()
                    outcome["error"] = ex
                finally:
                    db.session.remove()

        other = threading.Thread(target=delete_inactive)
        try:
            with patch.dict(
                current_app.config, {"AUTH_ROLE_ADMIN": "stale_check_admin"}
            ):
                other.start()
                assert loaded.wait(timeout=30)
                db.session.get(security_manager.user_model, inactive_id).active = True
                db.session.commit()
                # Allowed: the reactivated account is an active administrator.
                UserDAO.delete([db.session.get(security_manager.user_model, active_id)])
                db.session.commit()
                others_committed.set()
                other.join(timeout=60)

            assert not other.is_alive()
            # The delete itself ran, on the stale flag, after the other two
            # changes: an error in getting that far would prove nothing.
            assert "setup_error" not in outcome, outcome
            assert outcome["loaded_as_active"] is False
            assert outcome["others_committed"] is True
            db.session.expire_all()
            assert db.session.get(security_manager.user_model, active_id) is None
            assert "error" in outcome, "no active administrator is left"
            remaining = db.session.get(security_manager.user_model, inactive_id)
            assert remaining is not None
            assert remaining.active is True
            return outcome["error"]
        finally:
            others_committed.set()
            other.join(timeout=60)
            db.session.rollback()
            self._remove_role_and_group("stale_check_admin", "no_such_group")
            self._remove_users(inactive_id, active_id)

    def test_deleting_an_admin_reactivated_after_it_was_loaded_is_refused(
        self,
    ) -> None:
        # A locked read sees the reactivation here, so the only right outcome
        # is the refusal itself.
        error = self._delete_on_a_stale_active_flag("READ COMMITTED")

        assert isinstance(error, UserDeletionBlockedError), repr(error)
        assert "changed" in str(error)

    def test_deleting_an_admin_reactivated_after_it_was_loaded_repeatable_read(
        self,
    ) -> None:
        # Refused by the check, or aborted by the database as a conflicting
        # update: either way the delete does not go through.
        self._delete_on_a_stale_active_flag("REPEATABLE READ")

    def _promotion_fixture(self) -> tuple[int, int, int]:
        """
        A role standing in for Admin, the one active user who holds it, and a
        user who does not hold it but belongs to a group. Returns the ids of
        the role, of the user to be promoted and of the administrator.
        """
        role = self._admin_role_for_test("grant_check_admin")
        promoted = self.create_user(
            "grant_check_promoted", "general", "Gamma", email="grant_promoted@a.org"
        )
        admin = self.create_user(
            "grant_check_admin_user",
            "general",
            "grant_check_admin",
            email="grant_admin@a.org",
        )
        db.session.add(Group(name="grant_check_group", users=[promoted]))
        db.session.commit()
        return role.id, promoted.id, admin.id

    def _remove_promotion_fixture(self, *user_ids: int) -> None:
        self._remove_role_and_group("grant_check_admin", "grant_check_group")
        self._remove_users(*user_ids)

    def _grant_the_admin_role(
        self, role_id: int, user_id: int, through_group: bool
    ) -> None:
        role = db.session.get(security_manager.role_model, role_id)
        if through_group:
            group = db.session.query(Group).filter_by(name="grant_check_group").one()
            group.roles.append(role)
        else:
            user = db.session.get(security_manager.user_model, user_id)
            user.roles.append(role)

    def _delete_on_a_stale_membership(
        self, isolation_level: str, through_group: bool
    ) -> Exception:
        """Returns what stopped the delete."""
        if db.session.get_bind().dialect.name == "sqlite":
            self.skipTest("SQLite has no row locks to make the deletes take turns")

        role_id, promoted_id, admin_id = self._promotion_fixture()
        app = current_app._get_current_object()
        loaded = threading.Event()
        others_committed = threading.Event()
        outcome: dict[str, Any] = {}

        def delete_promoted() -> None:
            with app.app_context():
                try:
                    db.session.connection(
                        execution_options={"isolation_level": isolation_level}
                    )
                    user = db.session.get(security_manager.user_model, promoted_id)
                    # Load the roles of the user and of its groups, as a check
                    # of the loaded object would.
                    outcome["loaded_roles"] = {
                        role.name for role in security_manager.get_user_roles(user)
                    }
                    loaded.set()
                    # Meanwhile the user is given the role and the other
                    # administrator deleted, both committed.
                    outcome["others_committed"] = others_committed.wait(timeout=30)
                except Exception as ex:  # noqa: BLE001
                    outcome["setup_error"] = ex
                    db.session.remove()
                    return
                try:
                    UserDAO.delete([user])
                    db.session.commit()
                except Exception as ex:  # noqa: BLE001
                    db.session.rollback()
                    outcome["error"] = ex
                finally:
                    db.session.remove()

        deleter = threading.Thread(target=delete_promoted)
        try:
            with patch.dict(
                current_app.config, {"AUTH_ROLE_ADMIN": "grant_check_admin"}
            ):
                deleter.start()
                assert loaded.wait(timeout=30)
                self._grant_the_admin_role(role_id, promoted_id, through_group)
                db.session.commit()
                # Allowed: the promoted user is an active administrator.
                UserDAO.delete([db.session.get(security_manager.user_model, admin_id)])
                db.session.commit()
                others_committed.set()
                deleter.join(timeout=60)

            assert not deleter.is_alive()
            # The delete itself ran, on the stale roles, after the other two
            # changes: an error in getting that far would prove nothing.
            assert "setup_error" not in outcome, outcome
            assert "grant_check_admin" not in outcome["loaded_roles"]
            assert outcome["others_committed"] is True
            db.session.expire_all()
            assert db.session.get(security_manager.user_model, admin_id) is None
            assert "error" in outcome, "no active administrator is left"
            assert db.session.get(security_manager.user_model, promoted_id) is not None
            return outcome["error"]
        finally:
            others_committed.set()
            deleter.join(timeout=60)
            db.session.rollback()
            self._remove_promotion_fixture(promoted_id, admin_id)

    def test_deleting_a_user_given_the_admin_role_after_it_was_loaded_is_refused(
        self,
    ) -> None:
        # A locked read of the membership tables sees the grant here, so the
        # only right outcome is the refusal itself.
        error = self._delete_on_a_stale_membership("READ COMMITTED", False)

        assert isinstance(error, UserDeletionBlockedError), repr(error)
        assert "last one" in str(error)

    def test_deleting_a_user_whose_group_got_the_admin_role_after_load_is_refused(
        self,
    ) -> None:
        error = self._delete_on_a_stale_membership("READ COMMITTED", True)

        assert isinstance(error, UserDeletionBlockedError), repr(error)
        assert "last one" in str(error)

    def test_deleting_a_user_given_the_admin_role_after_load_repeatable_read(
        self,
    ) -> None:
        # Refused by the check, or aborted by the database as a conflicting
        # update: either way the delete does not go through.
        self._delete_on_a_stale_membership("REPEATABLE READ", False)

    def test_deleting_a_user_whose_group_got_the_admin_role_repeatable_read(
        self,
    ) -> None:
        self._delete_on_a_stale_membership("REPEATABLE READ", True)

    def test_a_role_handoff_started_during_a_delete_waits_for_it(self) -> None:
        """
        A user who is not an administrator is being deleted. Once the delete
        has checked it, another session hands the administrator role over to
        that user (through its group) and deletes the only administrator.
        The handoff has to wait for the delete, and then finds the user gone.
        """
        if db.session.get_bind().dialect.name == "sqlite":
            self.skipTest("SQLite has no row locks to make the changes take turns")

        role_id, promoted_id, admin_id = self._promotion_fixture()
        app = current_app._get_current_object()
        checked = threading.Event()
        handoff_over = threading.Event()
        outcome: dict[str, Any] = {}
        check_can_delete = UserDAO.check_can_delete

        def check_then_pause(user: Any, together_with: Any = None) -> None:
            check_can_delete(user, together_with=together_with)
            if threading.current_thread() is deleter:
                checked.set()
                # Room for the handoff to go through, if nothing holds it up.
                outcome["handoff_ran_during_the_delete"] = handoff_over.wait(timeout=5)

        def delete_promoted() -> None:
            with app.app_context():
                try:
                    user = db.session.get(security_manager.user_model, promoted_id)
                    UserDAO.delete([user])
                    db.session.commit()
                except Exception as ex:  # noqa: BLE001
                    db.session.rollback()
                    outcome["delete_error"] = ex
                finally:
                    checked.set()
                    db.session.remove()

        deleter = threading.Thread(target=delete_promoted)
        try:
            with (
                patch.dict(
                    current_app.config, {"AUTH_ROLE_ADMIN": "grant_check_admin"}
                ),
                patch.object(UserDAO, "check_can_delete", side_effect=check_then_pause),
            ):
                deleter.start()
                assert checked.wait(timeout=30)
                try:
                    with UserDAO.keeping_an_active_admin():
                        self._grant_the_admin_role(role_id, promoted_id, True)
                        db.session.commit()
                    UserDAO.delete(
                        [db.session.get(security_manager.user_model, admin_id)]
                    )
                    db.session.commit()
                except UserDeletionBlockedError as ex:
                    db.session.rollback()
                    outcome["handoff_error"] = ex
                finally:
                    handoff_over.set()
                deleter.join(timeout=60)

            assert not deleter.is_alive()
            assert "delete_error" not in outcome, outcome
            assert outcome["handoff_ran_during_the_delete"] is False
            db.session.expire_all()
            # The delete came first and went through; the administrator the
            # handoff meant to delete is the only one left, so it stays.
            assert db.session.get(security_manager.user_model, promoted_id) is None
            assert "last one" in str(outcome.get("handoff_error"))
            remaining = db.session.get(security_manager.user_model, admin_id)
            assert remaining is not None
            assert remaining.active is True
        finally:
            handoff_over.set()
            deleter.join(timeout=60)
            db.session.rollback()
            self._remove_promotion_fixture(promoted_id, admin_id)

    def test_api_refuses_to_delete_the_last_admin_whose_role_comes_from_a_group(
        self,
    ) -> None:
        role_id, promoted_id, admin_id = self._promotion_fixture()
        self._grant_the_admin_role(role_id, promoted_id, True)
        db.session.commit()

        try:
            self.login(ADMIN_USERNAME)
            with patch.dict(
                current_app.config, {"AUTH_ROLE_ADMIN": "grant_check_admin"}
            ):
                # Allowed: the user in the group is an active administrator.
                response = self.client.delete(f"/api/v1/security/users/{admin_id}")
                assert response.status_code == 200, response.json
                response = self.client.delete(f"/api/v1/security/users/{promoted_id}")

            assert response.status_code == 422, response.json
            assert "last one" in response.json["message"]
            db.session.expire_all()
            assert db.session.get(security_manager.user_model, admin_id) is None
            assert db.session.get(security_manager.user_model, promoted_id) is not None
        finally:
            self.logout()
            db.session.rollback()
            self._remove_promotion_fixture(promoted_id, admin_id)

    def test_users_who_changed_each_other_can_be_deleted_at_once(self) -> None:
        if db.session.get_bind().dialect.name == "sqlite":
            self.skipTest("SQLite has no row locks to make the deletes take turns")

        first = self.create_user(
            "turns_first", "general", "Gamma", email="turns_first@a.org"
        )
        second = self.create_user(
            "turns_second", "general", "Gamma", email="turns_second@a.org"
        )
        # Each account was last changed by the other, so each delete has to
        # clear a column on the other user's row.
        first.changed_by_fk, second.changed_by_fk = second.id, first.id
        db.session.commit()
        user_ids = (first.id, second.id)
        app = current_app._get_current_object()
        errors: list[Exception] = []
        clear_reference = UserDAO._clear_user_reference
        arrived = threading.Condition()
        state = {"arrived": 0}
        local = threading.local()

        def clear_once_both_are_here(column: Any, user_id: int) -> None:
            # Hold each delete at its first cleanup, after it has locked its
            # own user row, until the other one gets there too (or cannot).
            if not getattr(local, "waited", False):
                local.waited = True
                with arrived:
                    state["arrived"] += 1
                    arrived.notify_all()
                    arrived.wait_for(lambda: state["arrived"] >= 2, timeout=3)
            clear_reference(column, user_id)

        def delete(user_id: int) -> None:
            with app.app_context():
                try:
                    UserDAO.delete(
                        [db.session.get(security_manager.user_model, user_id)]
                    )
                    db.session.commit()
                except Exception as ex:  # noqa: BLE001
                    db.session.rollback()
                    errors.append(ex)

        threads = [threading.Thread(target=delete, args=(i,)) for i in user_ids]
        try:
            with patch.object(
                UserDAO,
                "_clear_user_reference",
                staticmethod(clear_once_both_are_here),
            ):
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=60)

            assert not any(thread.is_alive() for thread in threads)
            assert errors == []
            db.session.expire_all()
            for user_id in user_ids:
                assert db.session.get(security_manager.user_model, user_id) is None
        finally:
            self._remove_users(*user_ids)

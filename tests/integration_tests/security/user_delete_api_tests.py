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

from flask import current_app

from superset import db, security_manager
from superset.daos.user import UserDAO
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

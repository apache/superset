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
"""Deleting a user through the legacy Flask-AppBuilder view (/users/delete/<pk>)."""

from unittest.mock import patch

import pytest

from superset import db, security_manager
from superset.daos.user import UserDAO, UserDeletionBlockedError
from superset.key_value.models import KeyValueEntry
from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.constants import ADMIN_USERNAME


class TestLegacyUserViewDelete(SupersetTestCase):
    def flashes(self) -> list[str]:
        with self.client.session_transaction() as session:
            return [message for _, message in session.get("_flashes", [])]

    def test_deletes_a_user_with_history(self) -> None:
        user = self.create_user(
            "legacy_view_leaver",
            "general",
            "Gamma",
            email="legacy_view_leaver@example.org",
        )
        entry = KeyValueEntry(resource="legacy_view", value=b"x", created_by_fk=user.id)
        db.session.add(entry)
        db.session.commit()
        user_id, entry_id = user.id, entry.id

        try:
            self.login(ADMIN_USERNAME)
            self.client.post(f"/users/delete/{user_id}")

            db.session.expire_all()
            assert db.session.get(security_manager.user_model, user_id) is None
            kept = db.session.get(KeyValueEntry, entry_id)
            assert kept is not None
            assert kept.created_by_fk is None
        finally:
            db.session.rollback()
            if entry := db.session.get(KeyValueEntry, entry_id):
                db.session.delete(entry)
            if user := db.session.get(security_manager.user_model, user_id):
                db.session.delete(user)
            db.session.commit()

    def test_refuses_to_delete_your_own_account(self) -> None:
        # A separate admin, so a regression cannot delete the shared one.
        admin = self.create_user(
            "legacy_view_admin",
            "general",
            "Admin",
            email="legacy_view_admin@example.org",
        )
        admin_id = admin.id

        try:
            self.login("legacy_view_admin", "general")
            self.client.post(f"/users/delete/{admin_id}")

            assert "You cannot delete your own account." in self.flashes()
            db.session.expire_all()
            assert db.session.get(security_manager.user_model, admin_id) is not None
        finally:
            self.logout()
            db.session.rollback()
            if admin := db.session.get(security_manager.user_model, admin_id):
                db.session.delete(admin)
            db.session.commit()

    def test_a_refusal_after_writes_rolls_them_back(self) -> None:
        user = self.create_user(
            "legacy_view_refused",
            "general",
            "Gamma",
            email="legacy_view_refused@example.org",
        )
        db.session.commit()
        user_id = user.id

        try:
            # Refuse at the last step, once the roles were cleared and flushed.
            with patch.object(
                UserDAO, "prepare_delete", side_effect=UserDeletionBlockedError("no")
            ):
                with pytest.raises(UserDeletionBlockedError):
                    security_manager.user_view.pre_delete(user)

            assert not db.session().in_transaction()
            assert [role.name for role in user.roles] == ["Gamma"]
        finally:
            db.session.rollback()
            if user := db.session.get(security_manager.user_model, user_id):
                db.session.delete(user)
            db.session.commit()

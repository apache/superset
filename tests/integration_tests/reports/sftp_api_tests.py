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

from unittest.mock import patch
from uuid import uuid4

from superset import security_manager
from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.conftest import with_feature_flags
from tests.integration_tests.test_app import app

SERVER = {
    "key": "finance",
    "label": "Finance drop",
    "host": "sftp.example.com",
    "username": "superset",
    "password": "not-a-secret",
    "host_key": (
        "ssh-ed25519 "
        "AAAAC3NzaC1lZDI1NTE5AAAAIAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4f"
    ),
    "base_path": "/incoming",
}
URL = "/api/v1/report/sftp_servers/"


class TestSftpServersApi(SupersetTestCase):
    def _get_as_user(self, *permissions: tuple[str, str]) -> tuple[int, object]:
        name = f"sftp_{uuid4().hex}"
        password = uuid4().hex
        role = security_manager.add_role(name)
        for permission in permissions:
            security_manager.add_permission_role(
                role, security_manager.find_permission_view_menu(*permission)
            )
        user = security_manager.add_user(
            name, "Sftp", "User", f"{name}@example.com", role, password=password
        )
        assert user
        try:
            self.login(name, password=password)
            with patch.dict(app.config, {"ALERT_REPORTS_SFTP_SERVERS": [SERVER]}):
                response = self.client.get(URL)
            return response.status_code, response.json
        finally:
            security_manager.delete_user(user)
            security_manager.delete_role(role)

    @with_feature_flags(ALERT_REPORTS=True)
    def test_reports_reader_only_sees_key_and_label(self) -> None:
        assert self._get_as_user(("can_read", "ReportSchedule")) == (
            200,
            {"result": [{"key": "finance", "label": "Finance drop"}]},
        )

    @with_feature_flags(ALERT_REPORTS=True)
    def test_user_without_reports_read_is_denied(self) -> None:
        status, _ = self._get_as_user()
        assert status == 403

    @with_feature_flags(ALERT_REPORTS=True)
    def test_anonymous_user_is_denied(self) -> None:
        self.logout()
        assert self.client.get(URL).status_code == 401

    @with_feature_flags(ALERT_REPORTS=False)
    def test_reports_disabled_hides_servers(self) -> None:
        self.login("admin")
        assert self.client.get(URL).status_code == 404

    @with_feature_flags(ALERT_REPORTS=True)
    def test_invalid_configuration_returns_no_servers(self) -> None:
        self.login("admin")
        invalid = [{**SERVER, "host_key": "not-a-key"}]
        with patch.dict(app.config, {"ALERT_REPORTS_SFTP_SERVERS": invalid}):
            response = self.client.get(URL)
        assert response.status_code == 200
        assert response.json == {"result": []}

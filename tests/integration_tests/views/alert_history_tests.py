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

from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.conftest import with_feature_flags
from tests.integration_tests.constants import ADMIN_USERNAME


class TestAlertHistoryView(SupersetTestCase):
    @with_feature_flags(ALERT_REPORTS=True)
    def test_admin_can_open_alert_history(self) -> None:
        self.login(ADMIN_USERNAME)

        response = self.client.get("/alert/1/log/history/")

        assert response.status_code == 200

    @with_feature_flags(ALERT_REPORTS=False)
    def test_feature_flag_disabled_returns_404(self) -> None:
        self.login(ADMIN_USERNAME)

        response = self.client.get("/alert/1/log/history/")

        assert response.status_code == 404

    @with_feature_flags(ALERT_REPORTS=True)
    def test_anonymous_user_is_redirected_to_login(self) -> None:
        self.logout()

        response = self.client.get("/alert/1/log/history/")

        assert response.status_code == 302
        assert "login" in response.headers["Location"]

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
"""Settings > Info (``/user_info/``) is reachable by every built-in role."""

from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.constants import (
    ADMIN_USERNAME,
    ALPHA_USERNAME,
    GAMMA_USERNAME,
)

USER_INFO_URL = "/user_info/"


class TestUserInfoView(SupersetTestCase):
    def _assert_user_info_ok(self, username: str) -> None:
        self.logout()
        self.login(username)
        resp = self.client.get(USER_INFO_URL)
        assert resp.status_code == 200, (username, resp.headers.get("Location"))

    def test_admin_can_open_user_info(self) -> None:
        self._assert_user_info_ok(ADMIN_USERNAME)

    def test_alpha_can_open_user_info(self) -> None:
        self._assert_user_info_ok(ALPHA_USERNAME)

    def test_gamma_can_open_user_info(self) -> None:
        self._assert_user_info_ok(GAMMA_USERNAME)

    def test_user_info_requires_can_userinfo_on_user_info(self) -> None:
        """The page is gated by ``can_userinfo`` on ``UserInfo``: a Gamma clone
        without it gets FAB's 403."""
        self.logout()
        gamma = self.get_user(GAMMA_USERNAME)
        with self.temporary_user(
            gamma,
            pvms_to_remove=[("can_userinfo", "UserInfo")],
            login=True,
        ):
            resp = self.client.get(USER_INFO_URL)
            assert resp.status_code == 403

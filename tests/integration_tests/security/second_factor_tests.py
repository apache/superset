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
"""A second sign-in factor end to end, on the full integration app."""

from superset_core.authentication import (
    FactorPrompt,
    FactorRequirement,
    SecondFactor,
)

from superset import db
from superset.key_value.models import KeyValueEntry
from superset.key_value.types import KeyValueResource
from superset.security import second_factor
from tests.integration_tests.base_tests import SupersetTestCase

USERNAME = "second_factor_user"
PASSWORD = "general"  # noqa: S105
CODE = "246810"


class CodeFactor(SecondFactor):
    def requirement(self, user_id: int) -> FactorRequirement:
        return FactorRequirement.VERIFY

    def prompt(self, user_id: int) -> FactorPrompt:
        return FactorPrompt(label="Enter the code")

    def begin(self, user_id: int) -> None:
        pass

    def verify(self, user_id: int, code: str) -> bool:
        return code == CODE


class TestSecondFactor(SupersetTestCase):
    def setUp(self) -> None:
        self.create_user(
            USERNAME, PASSWORD, "Admin", email="second_factor_user@fab.org"
        )
        db.session.commit()
        second_factor.registry.clear()
        second_factor.second_factor_impl("code", "Code")(CodeFactor)

    def tearDown(self) -> None:
        second_factor.registry.clear()
        db.session.query(KeyValueEntry).filter(
            KeyValueEntry.resource.in_(
                [
                    KeyValueResource.SECOND_FACTOR_ATTEMPT.value,
                    KeyValueResource.SECOND_FACTOR_THROTTLE.value,
                ]
            )
        ).delete(synchronize_session=False)
        if user := self.get_user(USERNAME):
            db.session.delete(user)
        db.session.commit()

    def _sign_in(self) -> None:
        response = self.client.post(
            "/login/", data={"username": USERNAME, "password": PASSWORD}
        )
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/login/second-factor/")

    def _signed_in_as(self) -> str | None:
        # ``/api/v1/me/`` answers anonymous requests with 200 when a public
        # role is configured, so read who it says is signed in.
        response = self.client.get("/api/v1/me/")
        if response.status_code != 200:
            return None
        return response.json["result"].get("username")

    def test_pending_user_is_signed_out_until_verified(self) -> None:
        self._sign_in()
        assert self._signed_in_as() is None
        assert self.client.get("/login/second-factor/").status_code == 200

        wrong = self.client.post(
            "/api/v1/security/second_factor/verify",
            json={"factor": "code", "code": "000000"},
        )
        assert wrong.status_code == 401
        assert self._signed_in_as() is None

        right = self.client.post(
            "/api/v1/security/second_factor/verify",
            json={"factor": "code", "code": CODE},
        )
        assert right.status_code == 200
        assert self._signed_in_as() == USERNAME

    def test_jwt_login_gets_no_tokens(self) -> None:
        response = self.client.post(
            "/api/v1/security/login",
            json={"username": USERNAME, "password": PASSWORD, "provider": "db"},
        )
        assert response.status_code == 401
        assert response.json["second_factor_required"] is True
        assert "access_token" not in response.json

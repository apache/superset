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
# isort:skip_file
"""Tests for security api methods"""

from unittest.mock import MagicMock, patch
import io
from uuid import uuid4

import jwt
import pytest

from flask.ctx import AppContext
from flask_appbuilder.security.sqla.models import PermissionView
from flask_wtf.csrf import generate_csrf
from superset import db, security_manager
from superset.commands.dashboard.embedded.exceptions import (
    EmbeddedDashboardAccessDeniedError,
)
from superset.commands.security.import_roles import MAX_ROLES_PER_IMPORT
from superset.daos.dashboard import EmbeddedDashboardDAO
from superset.daos.role import RoleDAO
from superset.daos.subject import SubjectDAO
from superset.models.dashboard import Dashboard
from superset.security.api import MAX_ROLE_EXPORT_IDS, MAX_ROLE_ID
from superset.utils.urls import get_url_host
from superset.utils import json
from tests.conftest import with_config
from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.constants import ADMIN_USERNAME, GAMMA_USERNAME
from tests.integration_tests.test_app import app
from tests.integration_tests.fixtures.birth_names_dashboard import (
    load_birth_names_dashboard_with_slices,  # noqa: F401
    load_birth_names_data,  # noqa: F401
)


@pytest.fixture
def create_test_roles_with_users(app_context: AppContext):
    """
    Fixture that creates two test roles with specific users, permissions, and groups.
    """
    user1, user2, user3 = [
        security_manager.add_user(
            username=f"test_user_{i}",
            first_name="Test",
            last_name=f"User{i}",
            email=f"test_user_{i}@test.com",
            role=[],
            password="password",  # noqa: S106
        )
        for i in range(3)
    ]
    assert user1
    assert user2
    assert user3

    test_group = security_manager.add_group(
        name="test_group_1",
        label="Test Group 1",
        description="Test group for role testing",
        roles=[],
    )

    pvm1 = security_manager.add_permission_view_menu("can_read", "Dashboard")
    pvm2 = security_manager.add_permission_view_menu("can_write", "Dashboard")
    pvm3 = security_manager.add_permission_view_menu("can_read", "Chart")

    test_role_1 = security_manager.add_role("test_role_1", [pvm1, pvm2])
    test_role_1.user.append(user1)
    test_role_1.user.append(user2)
    test_role_1.groups.append(test_group)

    test_role_2 = security_manager.add_role("test_role_2", [pvm3])
    test_role_2.user.append(user3)

    db.session.commit()

    test_data = {
        "test_role_1": {
            "role": test_role_1,
            "user_ids": sorted([user1.id, user2.id]),
            "permission_ids": sorted([pvm1.id, pvm2.id]),
            "group_ids": [test_group.id],
        },
        "test_role_2": {
            "role": test_role_2,
            "user_ids": [user3.id],
            "permission_ids": [pvm3.id],
            "group_ids": [],
        },
    }

    yield test_data

    # Cleanup
    db.session.delete(test_role_1)
    db.session.delete(test_role_2)
    db.session.delete(user1)
    db.session.delete(user2)
    db.session.delete(user3)
    db.session.delete(test_group)
    db.session.commit()


@pytest.fixture
def inject_test_roles_data(request, create_test_roles_with_users):
    request.instance.test_roles_data = create_test_roles_with_users


class TestSecurityCsrfApi(SupersetTestCase):
    resource_name = "security"

    def _assert_get_csrf_token(self):
        uri = f"api/v1/{self.resource_name}/csrf_token/"
        response = self.client.get(uri)
        self.assert200(response)
        data = json.loads(response.data.decode("utf-8"))
        assert generate_csrf() == data["result"]

    def test_get_csrf_token(self):
        """
        Security API: Test get CSRF token
        """
        self.login(ADMIN_USERNAME)
        self._assert_get_csrf_token()

    def test_get_csrf_token_gamma(self):
        """
        Security API: Test get CSRF token by gamma
        """
        self.login(GAMMA_USERNAME)
        self._assert_get_csrf_token()

    @patch.object(security_manager, "is_item_public", return_value=False)
    def test_get_csrf_unauthorized(self, mock_is_item_public: MagicMock) -> None:
        """
        Security API: Require login when the endpoint is not public.
        """
        uri = f"api/v1/{self.resource_name}/csrf_token/"
        response = self.client.get(uri)
        self.assert401(response)
        mock_is_item_public.assert_called_with("can_read", "SecurityRestApi")

    @patch.object(security_manager, "is_item_public", return_value=True)
    def test_get_csrf_public(self, mock_is_item_public: MagicMock) -> None:
        """Security API: Allow anonymous CSRF tokens for a public endpoint."""
        self._assert_get_csrf_token()
        mock_is_item_public.assert_called_with("can_read", "SecurityRestApi")

    def test_login(self):
        """
        Security API: Test get login
        """
        uri = f"api/v1/{self.resource_name}/login"
        response = self.client.post(
            uri,
            json={"username": ADMIN_USERNAME, "password": "general", "provider": "db"},
        )
        assert response.status_code == 200
        assert "access_token" in response.json


class TestSecurityGuestTokenApi(SupersetTestCase):
    uri = "api/v1/security/guest_token/"

    def test_post_guest_token_unauthenticated(self):
        """
        Security API: Cannot create a guest token without authentication
        """
        response = self.client.post(self.uri)
        self.assert401(response)

    def test_post_guest_token_unauthorized(self):
        """
        Security API: Cannot create a guest token without authorization
        """
        self.login(GAMMA_USERNAME)
        response = self.client.post(self.uri)
        self.assert403(response)

    def test_post_guest_token_wrong_content_type(self):
        """
        Security API: Posting a guest token request with a non-JSON
        Content-Type (or no body) should return a clean 400, not an
        unhandled 500.
        """
        self.login(ADMIN_USERNAME)
        response = self.client.post(
            self.uri, data="not-json", content_type="text/plain"
        )
        self.assert400(response)
        data = json.loads(response.data.decode("utf-8"))
        assert data["errors"][0]["message"] == "Request is not JSON"

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_post_guest_token_authorized(self):
        self.dash = db.session.query(Dashboard).filter_by(slug="births").first()
        self.embedded = EmbeddedDashboardDAO.upsert_for_dashboard(self.dash, [])
        self.login(ADMIN_USERNAME)
        user = {"username": "bob", "first_name": "Bob", "last_name": "Also Bob"}
        resource = {"type": "dashboard", "id": str(self.embedded.uuid)}
        rls_rule = {"dataset": 1, "clause": "1=1"}
        params = {"user": user, "resources": [resource], "rls": [rls_rule]}

        response = self.client.post(
            self.uri, data=json.dumps(params), content_type="application/json"
        )

        self.assert200(response)
        token = json.loads(response.data)["token"]
        decoded_token = jwt.decode(
            token,
            self.app.config["GUEST_TOKEN_JWT_SECRET"],
            audience=get_url_host(),
            algorithms=["HS256"],
        )
        assert user == decoded_token["user"]
        assert resource == decoded_token["resources"][0]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_post_guest_token_with_attributes(self) -> None:
        """
        Security API: Create a guest token with user attributes
        """
        self.dash = db.session.query(Dashboard).filter_by(slug="births").first()
        self.embedded = EmbeddedDashboardDAO.upsert_for_dashboard(self.dash, [])
        self.login(ADMIN_USERNAME)

        user = {
            "username": "bob_with_attrs",
            "first_name": "Bob",
            "last_name": "Also Bob",
            "attributes": {
                "department": "Engineering",
                "region": "US",
                "role": "developer",
                "team": "data-platform",
                "clearance_level": "standard",
                "projects": ["analytics", "ml-platform"],
                "team_lead": True,
            },
        }
        resource = {"type": "dashboard", "id": str(self.embedded.uuid)}
        rls_rule = {"dataset": 1, "clause": "1=1"}
        params = {"user": user, "resources": [resource], "rls": [rls_rule]}

        response = self.client.post(
            self.uri, data=json.dumps(params), content_type="application/json"
        )

        self.assert200(response)
        token = json.loads(response.data)["token"]
        decoded_token = jwt.decode(
            token,
            self.app.config["GUEST_TOKEN_JWT_SECRET"],
            audience=get_url_host(),
            algorithms=["HS256"],
        )

        # Verify user attributes are preserved in the token
        assert user == decoded_token["user"]
        assert "attributes" in decoded_token["user"]
        assert decoded_token["user"]["attributes"]["department"] == "Engineering"
        assert decoded_token["user"]["attributes"]["region"] == "US"
        assert decoded_token["user"]["attributes"]["role"] == "developer"
        assert decoded_token["user"]["attributes"]["team"] == "data-platform"
        assert decoded_token["user"]["attributes"]["clearance_level"] == "standard"
        assert decoded_token["user"]["attributes"]["projects"] == [
            "analytics",
            "ml-platform",
        ]
        assert decoded_token["user"]["attributes"]["team_lead"] is True
        assert resource == decoded_token["resources"][0]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_post_guest_token_with_empty_attributes(self) -> None:
        """
        Security API: Create a guest token with empty user attributes
        """
        self.dash = db.session.query(Dashboard).filter_by(slug="births").first()
        self.embedded = EmbeddedDashboardDAO.upsert_for_dashboard(self.dash, [])
        self.login(ADMIN_USERNAME)

        user = {
            "username": "bob_empty_attrs",
            "first_name": "Bob",
            "last_name": "Also Bob",
            "attributes": {},
        }
        resource = {"type": "dashboard", "id": str(self.embedded.uuid)}
        rls_rule = {"dataset": 1, "clause": "1=1"}
        params = {"user": user, "resources": [resource], "rls": [rls_rule]}

        response = self.client.post(
            self.uri, data=json.dumps(params), content_type="application/json"
        )

        self.assert200(response)
        token = json.loads(response.data)["token"]
        decoded_token = jwt.decode(
            token,
            self.app.config["GUEST_TOKEN_JWT_SECRET"],
            audience=get_url_host(),
            algorithms=["HS256"],
        )

        # Verify empty attributes are preserved in the token
        assert user == decoded_token["user"]
        assert "attributes" in decoded_token["user"]
        assert decoded_token["user"]["attributes"] == {}
        assert resource == decoded_token["resources"][0]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_post_guest_token_with_null_attributes(self) -> None:
        """
        Security API: Create a guest token with null user attributes
        """
        self.dash = db.session.query(Dashboard).filter_by(slug="births").first()
        self.embedded = EmbeddedDashboardDAO.upsert_for_dashboard(self.dash, [])
        self.login(ADMIN_USERNAME)

        user = {
            "username": "bob_null_attrs",
            "first_name": "Bob",
            "last_name": "Also Bob",
            "attributes": None,
        }
        resource = {"type": "dashboard", "id": str(self.embedded.uuid)}
        rls_rule = {"dataset": 1, "clause": "1=1"}
        params = {"user": user, "resources": [resource], "rls": [rls_rule]}

        response = self.client.post(
            self.uri, data=json.dumps(params), content_type="application/json"
        )

        self.assert200(response)
        token = json.loads(response.data)["token"]
        decoded_token = jwt.decode(
            token,
            self.app.config["GUEST_TOKEN_JWT_SECRET"],
            audience=get_url_host(),
            algorithms=["HS256"],
        )

        # Verify null attributes are preserved in the token
        assert user == decoded_token["user"]
        assert "attributes" in decoded_token["user"]
        assert decoded_token["user"]["attributes"] is None
        assert resource == decoded_token["resources"][0]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_post_guest_token_without_attributes_backward_compatibility(self) -> None:
        """
        Security API: Create a guest token without attributes (backward compatibility)
        """
        self.dash = db.session.query(Dashboard).filter_by(slug="births").first()
        self.embedded = EmbeddedDashboardDAO.upsert_for_dashboard(self.dash, [])
        self.login(ADMIN_USERNAME)

        user = {
            "username": "bob_no_attrs",
            "first_name": "Bob",
            "last_name": "Also Bob",
            # Note: no attributes field
        }
        resource = {"type": "dashboard", "id": str(self.embedded.uuid)}
        rls_rule = {"dataset": 1, "clause": "1=1"}
        params = {"user": user, "resources": [resource], "rls": [rls_rule]}

        response = self.client.post(
            self.uri, data=json.dumps(params), content_type="application/json"
        )

        self.assert200(response)
        token = json.loads(response.data)["token"]
        decoded_token = jwt.decode(
            token,
            self.app.config["GUEST_TOKEN_JWT_SECRET"],
            audience=get_url_host(),
            algorithms=["HS256"],
        )

        # Verify user without attributes works and no attributes field is present
        assert user == decoded_token["user"]
        assert "attributes" not in decoded_token["user"]
        assert resource == decoded_token["resources"][0]

    @with_config({"GUEST_TOKEN_IDENTITY_ENFORCE": True})
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_post_guest_token_invalid_identity(self) -> None:
        self.dash = db.session.query(Dashboard).filter_by(slug="births").first()
        self.embedded = EmbeddedDashboardDAO.upsert_for_dashboard(self.dash, [])
        self.login(ADMIN_USERNAME)
        user = {"username": "bob\nalice", "first_name": "Bob", "last_name": "Bob"}
        resource = {"type": "dashboard", "id": str(self.embedded.uuid)}
        params = {"user": user, "resources": [resource], "rls": []}

        response = self.client.post(
            self.uri, data=json.dumps(params), content_type="application/json"
        )

        self.assert400(response)

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_post_guest_token_blank_rls_clause(self) -> None:
        """
        Security API: an RLS rule with an empty or whitespace-only clause is
        rejected with a 400 instead of issuing a token whose queries fail.
        """
        self.dash = db.session.query(Dashboard).filter_by(slug="births").first()
        self.embedded = EmbeddedDashboardDAO.upsert_for_dashboard(self.dash, [])
        self.login(ADMIN_USERNAME)
        user = {"username": "bob", "first_name": "Bob", "last_name": "Also Bob"}
        resource = {"type": "dashboard", "id": str(self.embedded.uuid)}
        for clause in ("", "   "):
            params = {
                "user": user,
                "resources": [resource],
                "rls": [{"dataset": 1, "clause": clause}],
            }
            response = self.client.post(
                self.uri, data=json.dumps(params), content_type="application/json"
            )
            self.assert400(response)
            assert "clause" in response.json["message"]["rls"]["0"]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_post_guest_token_bad_resources(self):
        self.login(ADMIN_USERNAME)
        user = {"username": "bob", "first_name": "Bob", "last_name": "Also Bob"}
        resource = {"type": "dashboard", "id": "bad-id"}
        rls_rule = {"dataset": 1, "clause": "1=1"}
        params = {"user": user, "resources": [resource], "rls": [rls_rule]}

        response = self.client.post(
            self.uri, data=json.dumps(params), content_type="application/json"
        )

        self.assert400(response)

    def test_post_guest_token_dashboard_access_denied(self):
        """
        A minting principal that is not entitled to the scoped dashboard gets
        a 403, not a 500: validate_guest_token_resources raises
        EmbeddedDashboardAccessDeniedError and the endpoint must translate
        it, since @safe would otherwise report it as a server error.
        """
        self.login(ADMIN_USERNAME)
        user = {"username": "bob", "first_name": "Bob", "last_name": "Also Bob"}
        resource = {"type": "dashboard", "id": "any-id"}
        params = {"user": user, "resources": [resource], "rls": []}

        with patch.object(
            security_manager,
            "validate_guest_token_resources",
            side_effect=EmbeddedDashboardAccessDeniedError(),
        ):
            response = self.client.post(
                self.uri, data=json.dumps(params), content_type="application/json"
            )

        self.assert403(response)


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices", scope="class")
class TestSecurityGuestTokenApiTokenValidator(SupersetTestCase):
    uri = "api/v1/security/guest_token/"

    def _get_guest_token_with_rls(self, rls_rule):
        dash = db.session.query(Dashboard).filter_by(slug="births").first()
        self.embedded = EmbeddedDashboardDAO.upsert_for_dashboard(dash, [])
        self.login(ADMIN_USERNAME)
        user = {"username": "bob", "first_name": "Bob", "last_name": "Also Bob"}
        resource = {"type": "dashboard", "id": str(self.embedded.uuid)}
        params = {"user": user, "resources": [resource], "rls": [rls_rule]}
        return self.client.post(
            self.uri, data=json.dumps(params), content_type="application/json"
        )

    @with_config({"GUEST_TOKEN_VALIDATOR_HOOK": lambda x: False})
    def test_guest_token_validator_hook_denied(self):
        """
        Security API: Test False case from validator - should be 400
        """
        rls_rule = {"dataset": 1, "clause": "tenant_id=123"}
        self.assert400(self._get_guest_token_with_rls(rls_rule))

    @with_config({"GUEST_TOKEN_VALIDATOR_HOOK": lambda x: True})
    def test_guest_token_validator_hook_denied_allowed(self):
        """
        Security API: Test True case from validator - should be 200
        """
        rls_rule = {"dataset": 1, "clause": "tenant_id=123"}
        self.assert200(self._get_guest_token_with_rls(rls_rule))

    @with_config(
        {
            "GUEST_TOKEN_VALIDATOR_HOOK": lambda x: (
                x["user"].update(username="bob\nalice") is None
            )
        }
    )
    @with_config({"GUEST_TOKEN_IDENTITY_ENFORCE": True})
    def test_guest_token_invalid_identity_after_hook(self):
        """
        Security API: an identity made invalid by the validator hook is a 400
        """
        rls_rule = {"dataset": 1, "clause": "tenant_id=123"}
        self.assert400(self._get_guest_token_with_rls(rls_rule))

    @with_config({"GUEST_TOKEN_VALIDATOR_HOOK": 123})
    def test_guest_validator_hook_not_callable(self):
        """
        Security API: Test validator throws exception when isn't callable
         should be 500
        """
        rls_rule = {"dataset": 1, "clause": "tenant_id=123"}
        self.assert500(self._get_guest_token_with_rls(rls_rule))

    @with_config({"GUEST_TOKEN_VALIDATOR_HOOK": lambda x: [][0]})
    def test_guest_validator_hook_throws_exception(self):
        """
        Security API: Test validator throws exception - should be 500
        """
        rls_rule = {"dataset": 1, "clause": "tenant_id=123"}
        self.assert500(self._get_guest_token_with_rls(rls_rule))

    @with_config(
        {
            "GUEST_TOKEN_VALIDATOR_HOOK": lambda x: (
                len(x["rls"]) == 1 and "tenant_id=" in x["rls"][0]["clause"]
            )
        }
    )
    def test_guest_validator_hook_real_world_example_positive(self):
        """
        Security API: Test validator real world example, check tenant_id is in clause
            Positive case
        """
        # Test validator real world example, check tenant_id is in clause
        # Should be 200.
        rls_rule = {"dataset": 1, "clause": "tenant_id=123"}
        self.assert200(self._get_guest_token_with_rls(rls_rule))

    @with_config(
        {
            "GUEST_TOKEN_VALIDATOR_HOOK": lambda x: (
                len(x["rls"]) == 1 and "tenant_id=" in x["rls"][0]["clause"]
            )
        }
    )
    def test_guest_validator_hook_real_world_example_negative(self):
        """
        Security API: Test validator real world example, check tenant_id is in clause
            Negative case
        """
        rls_rule = {}
        self.assert400(self._get_guest_token_with_rls(rls_rule))


class TestSecurityRolesApi(SupersetTestCase):
    uri = "api/v1/security/roles/"  # noqa: F541
    show_uri = "api/v1/security/roles/search/"
    export_uri = "api/v1/security/roles/export/"
    import_uri = "api/v1/security/roles/import/"

    @with_config({"FAB_ADD_SECURITY_API": True})
    def test_get_security_roles_admin(self):
        """
        Security API: Admin should be able to get roles
        """
        self.login(ADMIN_USERNAME)
        response = self.client.get(self.uri)
        self.assert200(response)

    @with_config({"FAB_ADD_SECURITY_API": True})
    def test_get_security_roles_gamma(self):
        """
        Security API: Gamma should not be able to get roles
        """
        self.login(GAMMA_USERNAME)
        response = self.client.get(self.uri)
        self.assert403(response)

    @with_config({"FAB_ADD_SECURITY_API": True})
    def test_post_security_roles_gamma(self):
        """
        Security API: Gamma should not be able to create roles
        """
        self.login(GAMMA_USERNAME)
        response = self.client.post(
            self.uri,
            data=json.dumps({"name": "new_role"}),
            content_type="application/json",
        )
        self.assert403(response)

    @with_config({"FAB_ADD_SECURITY_API": True})
    def test_put_security_roles_gamma(self):
        """
        Security API: Gamma shouldnt be able to update roles
        """
        self.login(GAMMA_USERNAME)
        response = self.client.put(
            f"{self.uri}1",
            data=json.dumps({"name": "new_role"}),
            content_type="application/json",
        )
        self.assert403(response)

    @with_config({"FAB_ADD_SECURITY_API": True})
    def test_delete_security_roles_gamma(self):
        """
        Security API: Gamma shouldnt be able to delete roles
        """
        self.login(GAMMA_USERNAME)
        response = self.client.delete(
            f"{self.uri}1",
            data=json.dumps({"name": "new_role"}),
            content_type="application/json",
        )
        self.assert403(response)

    def test_show_roles_unexpected_error_returns_generic_message(self):
        """
        Security API: an unexpected error in role listing returns a generic 500
        body (no raw exception text) and is logged server-side.
        """
        from unittest.mock import patch

        self.login(ADMIN_USERNAME)
        error_detail = "raw-driver-detail-should-not-leak"
        # Patch a symbol used only inside get_list's query construction so the
        # failure happens within the handler's try/except, not in the @protect()
        # auth check (which also touches db.session.query).
        with (
            patch(
                "superset.security.api.selectinload",
                side_effect=Exception(error_detail),
            ),
            patch("superset.security.api.logger") as mock_logger,
        ):
            response = self.client.get(self.show_uri)

        assert response.status_code == 500
        body = response.data.decode("utf-8")
        assert error_detail not in body
        assert "An unexpected error occurred" in body
        mock_logger.exception.assert_called_once()

    def test_show_roles_admin(self):
        """
        Security API: Admin should be able to show roles with permissions and users
        """
        self.login(ADMIN_USERNAME)
        response = self.client.get(self.show_uri)
        self.assert200(response)

    def test_show_roles_gamma(self):
        """
        Security API: Gamma should not be able to show roles
        """
        self.login(GAMMA_USERNAME)
        response = self.client.get(self.show_uri)
        self.assert403(response)

    @pytest.mark.usefixtures("inject_test_roles_data")
    def test_get_roles_with_specific_test_data(self):
        """
        Security API: Test roles endpoint with specific test data
        """
        self.login(ADMIN_USERNAME)
        response = self.client.get(f"{self.show_uri}?q=(page_size:100)")
        self.assert200(response)

        data = json.loads(response.data.decode("utf-8"))

        # Create a mapping of role names to API response
        api_roles_by_name = {role["name"]: role for role in data["result"]}

        # Verify test_role_1
        assert "test_role_1" in api_roles_by_name, (
            f"test_role_1 not found in API response. "
            f"Available roles: {list(api_roles_by_name.keys())}"
        )
        role1_api = api_roles_by_name["test_role_1"]
        role1_expected = self.test_roles_data["test_role_1"]

        assert sorted(role1_api["user_ids"]) == role1_expected["user_ids"]
        assert sorted(role1_api["permission_ids"]) == role1_expected["permission_ids"]
        assert sorted(role1_api["group_ids"]) == role1_expected["group_ids"]

        # Verify test_role_2
        assert "test_role_2" in api_roles_by_name, (
            f"test_role_2 not found in API response. "
            f"Available roles: {list(api_roles_by_name.keys())}"
        )
        role2_api = api_roles_by_name["test_role_2"]
        role2_expected = self.test_roles_data["test_role_2"]

        assert sorted(role2_api["user_ids"]) == role2_expected["user_ids"]
        assert sorted(role2_api["permission_ids"]) == role2_expected["permission_ids"]
        assert role2_api["group_ids"] == role2_expected["group_ids"]

    @patch("superset.security.api._log_audit_event")
    def test_export_roles_admin(self, audit_event):
        """
        Security API: Admin should be able to export roles
        """
        self.login(ADMIN_USERNAME)
        response = self.client.get(self.export_uri)
        self.assert200(response)

        roles = response.json["result"]
        assert any(role["name"] == "Admin" for role in roles)
        audit_action, audit_payload = audit_event.call_args.args
        assert audit_action == "RolesExported"
        assert audit_payload["role_count"] == len(roles)
        assert audit_payload["role_names"] == sorted(role["name"] for role in roles)
        assert all(
            set(role) == {"name", "permissions"}
            and all(
                permission["permission"]["name"] and permission["view_menu"]["name"]
                for permission in role["permissions"]
            )
            for role in roles
        )

        # The export is a full RBAC map; it must not be cacheable.
        cache_control = response.headers.get("Cache-Control", "")
        assert "no-store" in cache_control
        assert "no-cache" in cache_control

    def test_export_roles_gamma(self):
        """
        Security API: Gamma should not be able to export roles
        """
        self.login(GAMMA_USERNAME)
        response = self.client.get(self.export_uri)
        self.assert403(response)

    def test_export_selected_roles(self):
        """
        Security API: Export only the roles requested by ID
        """
        self.login(ADMIN_USERNAME)
        role = security_manager.add_role(
            f"export_test_{uuid4().hex}",
            [security_manager.add_permission_view_menu("can_read", "Dashboard")],
        )
        try:
            response = self.client.get(f"{self.export_uri}?ids={role.id}")
            self.assert200(response)

            assert response.json["result"] == [
                {
                    "name": role.name,
                    "permissions": [
                        {
                            "permission": {"name": "can_read"},
                            "view_menu": {"name": "Dashboard"},
                        }
                    ],
                }
            ]
        finally:
            security_manager.delete_role(role)

    def test_export_roles_invalid_ids(self):
        """
        Security API: Reject malformed role IDs
        """
        self.login(ADMIN_USERNAME)
        response = self.client.get(f"{self.export_uri}?ids=not-a-number")
        self.assert400(response)

        response = self.client.get(f"{self.export_uri}?ids=999999999")
        self.assert404(response)

        # An ID outside the signed 64-bit range cannot exist and would make the
        # database driver raise OverflowError, so it must be rejected as input
        # rather than surface as a 500.
        response = self.client.get(f"{self.export_uri}?ids={MAX_ROLE_ID + 1}")
        self.assert400(response)

        response = self.client.get(f"{self.export_uri}?ids=0")
        self.assert400(response)

    def test_export_roles_rejects_too_many_ids(self):
        """
        Security API: Bound the role IDs a single export can ask for
        """
        self.login(ADMIN_USERNAME)
        ids = ",".join(str(role_id) for role_id in range(1, MAX_ROLE_EXPORT_IDS + 2))
        response = self.client.get(f"{self.export_uri}?ids={ids}")
        self.assert400(response)

    def test_export_roles_deduplicates_ids(self):
        """
        Security API: A repeated role ID does not count against the cap
        """
        self.login(ADMIN_USERNAME)
        role = security_manager.add_role(f"export_dup_{uuid4().hex}")
        try:
            ids = ",".join([str(role.id)] * (MAX_ROLE_EXPORT_IDS + 1))
            response = self.client.get(f"{self.export_uri}?ids={ids}")
            self.assert200(response)
            assert [entry["name"] for entry in response.json["result"]] == [role.name]
        finally:
            security_manager.delete_role(role)

    def test_export_roles_rejects_export_exceeding_import_limits(self):
        """
        Security API: An export that the import endpoint would refuse is
        rejected instead of returning a file that cannot be imported.
        """
        self.login(ADMIN_USERNAME)
        with patch("superset.security.api.MAX_ROLE_IMPORT_BYTES", 10):
            response = self.client.get(self.export_uri)
        self.assert400(response)
        assert "exceed the import limits" in response.json["message"]

    def test_import_roles_admin(self):
        """
        Security API: Admin should be able to import roles
        """
        self.login(ADMIN_USERNAME)
        role_name = f"imported_role_{uuid4().hex}"
        payload = [
            {
                "name": role_name,
                "permissions": [
                    {
                        "permission": {"name": "can_read"},
                        "view_menu": {"name": "Dashboard"},
                    }
                ],
            }
        ]
        response = self.client.post(
            self.import_uri,
            data={
                "file": (
                    io.BytesIO(json.dumps(payload).encode()),
                    "roles.json",
                )
            },
            content_type="multipart/form-data",
        )
        self.assert200(response)
        assert response.json["result"]["roles_created"] == 1
        assert response.json["result"]["permissions_added"] == 1

        role = security_manager.find_role(role_name)
        assert role
        try:
            assert [
                (permission.permission.name, permission.view_menu.name)
                for permission in role.permissions
            ] == [("can_read", "Dashboard")]
        finally:
            RoleDAO.delete([role])
            db.session.commit()

    def test_import_roles_accepts_zero_width_joiners(self):
        """
        Security API: Names may use the joiners that real scripts spell with
        """
        self.login(ADMIN_USERNAME)
        role_name = f"نیم\u200cفاصله_{uuid4().hex}"
        payload = [{"name": role_name, "permissions": []}]
        response = self.client.post(
            self.import_uri,
            data={
                "file": (
                    io.BytesIO(json.dumps(payload).encode()),
                    "roles.json",
                )
            },
            content_type="multipart/form-data",
        )
        self.assert200(response)
        assert response.json["result"]["roles_created"] == 1

        role = security_manager.find_role(role_name)
        assert role
        try:
            assert role.permissions == []
        finally:
            RoleDAO.delete([role])
            db.session.commit()

    def test_import_roles_is_additive(self):
        """
        Security API: Importing a role again adds missing permissions without
        removing existing ones
        """
        self.login(ADMIN_USERNAME)
        role = security_manager.add_role(
            f"imported_additive_{uuid4().hex}",
            [security_manager.add_permission_view_menu("can_write", "Dashboard")],
        )
        payload = [
            {
                "name": role.name,
                "permissions": [
                    {
                        "permission": {"name": "can_read"},
                        "view_menu": {"name": "Dashboard"},
                    }
                ],
            }
        ]
        try:
            response = self.client.post(
                self.import_uri,
                data={
                    "file": (
                        io.BytesIO(json.dumps(payload).encode()),
                        "roles.json",
                    )
                },
                content_type="multipart/form-data",
            )
            self.assert200(response)
            assert response.json["result"]["roles_created"] == 0
            assert response.json["result"]["roles_updated"] == 1
            assert response.json["result"]["permissions_added"] == 1

            db.session.refresh(role)
            assert {
                (permission.permission.name, permission.view_menu.name)
                for permission in role.permissions
            } == {
                ("can_read", "Dashboard"),
                ("can_write", "Dashboard"),
            }

            # Importing the same payload again is a no-op: every pair is
            # already attached, so nothing is created, updated, or added.
            response = self.client.post(
                self.import_uri,
                data={
                    "file": (
                        io.BytesIO(json.dumps(payload).encode()),
                        "roles.json",
                    )
                },
                content_type="multipart/form-data",
            )
            self.assert200(response)
            assert response.json["result"] == {
                "roles_created": 0,
                "roles_updated": 0,
                "permissions_added": 0,
                "roles_skipped": 0,
                "skipped_role_names": [],
                "created_role_names": [],
                "updated_role_names": [],
            }

            db.session.expire_all()
            assert {
                (permission.permission.name, permission.view_menu.name)
                for permission in role.permissions
            } == {
                ("can_read", "Dashboard"),
                ("can_write", "Dashboard"),
            }
        finally:
            RoleDAO.delete([role])
            db.session.commit()

    def test_import_roles_keeps_case_distinct_roles(self):
        """
        Security API: On a case-sensitive database, importing a role whose name
        differs only in case from an existing role creates a new role instead
        of merging its permissions into the existing one.
        """
        self.login(ADMIN_USERNAME)
        existing_name = f"CaseRole_{uuid4().hex}"
        variant_name = existing_name.lower()
        existing_role = security_manager.add_role(existing_name)
        if security_manager.find_role(variant_name) is not None:
            RoleDAO.delete([existing_role])
            db.session.commit()
            pytest.skip("Metadata database compares role names case-insensitively")

        payload = [
            {"name": existing_name, "permissions": []},
            {
                "name": variant_name,
                "permissions": [
                    {
                        "permission": {"name": "can_read"},
                        "view_menu": {"name": "Dashboard"},
                    }
                ],
            },
        ]
        try:
            response = self.client.post(
                self.import_uri,
                data={
                    "file": (
                        io.BytesIO(json.dumps(payload).encode()),
                        "roles.json",
                    )
                },
                content_type="multipart/form-data",
            )
            self.assert200(response)
            assert response.json["result"]["roles_created"] == 1
            assert response.json["result"]["roles_updated"] == 0
            assert response.json["result"]["permissions_added"] == 1

            variant_role = security_manager.find_role(variant_name)
            assert variant_role
            db.session.refresh(existing_role)
            assert {
                (permission.permission.name, permission.view_menu.name)
                for permission in existing_role.permissions
            } == set()
            assert [
                (permission.permission.name, permission.view_menu.name)
                for permission in variant_role.permissions
            ] == [("can_read", "Dashboard")]
        finally:
            roles = [
                role
                for role in (
                    security_manager.find_role(existing_name),
                    security_manager.find_role(variant_name),
                )
                if role
            ]
            if roles:
                RoleDAO.delete(roles)
            db.session.commit()

    def test_import_roles_merges_case_insensitive_names(self):
        """
        Security API: On a case-insensitive database, importing a role whose
        name differs only in case from an existing role adds the permissions to
        that role instead of rejecting the import.
        """
        self.login(ADMIN_USERNAME)
        existing_name = f"CaseRole_{uuid4().hex}"
        variant_name = existing_name.lower()
        existing_role = security_manager.add_role(existing_name)
        if security_manager.find_role(variant_name) is None:
            RoleDAO.delete([existing_role])
            db.session.commit()
            pytest.skip("Metadata database compares role names case-sensitively")

        payload = [
            {
                "name": variant_name,
                "permissions": [
                    {
                        "permission": {"name": "can_read"},
                        "view_menu": {"name": "Dashboard"},
                    }
                ],
            }
        ]
        try:
            response = self.client.post(
                self.import_uri,
                data={
                    "file": (
                        io.BytesIO(json.dumps(payload).encode()),
                        "roles.json",
                    )
                },
                content_type="multipart/form-data",
            )
            self.assert200(response)
            assert response.json["result"]["roles_created"] == 0
            assert response.json["result"]["roles_updated"] == 1
            assert response.json["result"]["permissions_added"] == 1
            assert response.json["result"]["created_role_names"] == []
            assert response.json["result"]["updated_role_names"] == [existing_role.name]

            db.session.refresh(existing_role)
            assert {
                (permission.permission.name, permission.view_menu.name)
                for permission in existing_role.permissions
            } == {("can_read", "Dashboard")}
        finally:
            roles = [
                role
                for role in (
                    security_manager.find_role(existing_name),
                    security_manager.find_role(variant_name),
                )
                if role
            ]
            if roles:
                RoleDAO.delete(roles)
            db.session.commit()

    def test_import_roles_gamma(self):
        """
        Security API: Gamma should not be able to import roles
        """
        self.login(GAMMA_USERNAME)
        role_name = f"imported_role_{uuid4().hex}"
        payload = [{"name": role_name, "permissions": []}]
        response = self.client.post(
            self.import_uri,
            data={
                "file": (
                    io.BytesIO(json.dumps(payload).encode()),
                    "roles.json",
                )
            },
            content_type="multipart/form-data",
        )
        self.assert403(response)
        assert security_manager.find_role(role_name) is None

    @patch("superset.security.api._log_audit_event")
    def test_import_roles_creates_missing_permission_view(self, audit_event):
        """
        Security API: Import creates permissions and view menus that don't
        exist on this instance
        """
        self.login(ADMIN_USERNAME)
        role_name = f"imported_permission_{uuid4().hex}"
        permission_name = f"can_test_{uuid4().hex}"
        view_menu_name = f"TestViewMenu_{uuid4().hex}"
        payload = [
            {
                "name": role_name,
                "permissions": [
                    {
                        "permission": {"name": permission_name},
                        "view_menu": {"name": view_menu_name},
                    }
                ],
            }
        ]
        try:
            response = self.client.post(
                self.import_uri,
                data={
                    "file": (
                        io.BytesIO(json.dumps(payload).encode()),
                        "roles.json",
                    )
                },
                content_type="multipart/form-data",
            )
            self.assert200(response)

            role = security_manager.find_role(role_name)
            assert role
            assert [
                (permission.permission.name, permission.view_menu.name)
                for permission in role.permissions
            ] == [(permission_name, view_menu_name)]

            # Imported roles bypass the FAB hooks, so the command creates the
            # Subject row and the endpoint records the change itself. The audit
            # payload must name the role that was actually created.
            assert SubjectDAO.find_one_or_none(role_id=role.id)
            audit_action, audit_payload = audit_event.call_args.args
            assert audit_action == "RolesImported"
            assert audit_payload["created_role_names"] == [role_name]
            assert audit_payload["updated_role_names"] == []
        finally:
            role = security_manager.find_role(role_name)
            if role:
                RoleDAO.delete([role])
            permission_view = security_manager.find_permission_view_menu(
                permission_name, view_menu_name
            )
            if permission_view:
                db.session.delete(permission_view)
            permission = security_manager.find_permission(permission_name)
            if permission:
                db.session.delete(permission)
            view_menu = security_manager.find_view_menu(view_menu_name)
            if view_menu:
                db.session.delete(view_menu)
            db.session.commit()

    @patch("superset.commands.security.import_roles._NAME_LOOKUP_CHUNK", 2)
    @patch("superset.commands.security.import_roles._PERMISSION_VIEW_LOOKUP_CHUNK", 2)
    def test_import_roles_chunks_lookups(self):
        """
        Security API: Lookups are spread across bounded chunks and still apply
        every role and permission in the file
        """
        self.login(ADMIN_USERNAME)
        # Three distinct pairs span two pair-lookup chunks at the patched chunk
        # size of two. Preseed them so the import reuses the stored rows.
        permission_names = [f"can_test_{uuid4().hex}" for _ in range(3)]
        view_menu_name = f"TestViewMenu_{uuid4().hex}"
        permission_views = [
            security_manager.add_permission_view_menu(permission_name, view_menu_name)
            for permission_name in permission_names
        ]
        permission_view_ids = sorted(
            permission_view.id for permission_view in permission_views
        )
        view_menu_id = permission_views[0].view_menu_id
        role_names = [f"chunked_{uuid4().hex}" for _ in range(3)]
        payload = [
            {
                "name": role_name,
                "permissions": [
                    {
                        "permission": {"name": permission_name},
                        "view_menu": {"name": view_menu_name},
                    }
                    for permission_name in permission_names
                ],
            }
            for role_name in role_names
        ]
        try:
            response = self.client.post(
                self.import_uri,
                data={
                    "file": (
                        io.BytesIO(json.dumps(payload).encode()),
                        "roles.json",
                    )
                },
                content_type="multipart/form-data",
            )
            self.assert200(response)
            assert response.json["result"]["roles_created"] == len(role_names)
            assert response.json["result"]["permissions_added"] == len(
                permission_names
            ) * len(role_names)
            assert response.json["result"]["created_role_names"] == sorted(role_names)
            assert response.json["result"]["updated_role_names"] == []

            for role_name in role_names:
                role = security_manager.find_role(role_name)
                assert role
                assert {
                    (permission.permission.name, permission.view_menu.name)
                    for permission in role.permissions
                } == {
                    (permission_name, view_menu_name)
                    for permission_name in permission_names
                }

            # The preseeded pairs were reused, not duplicated.
            stored_permission_view_ids = sorted(
                permission_view.id
                for permission_view in db.session.query(PermissionView)
                .filter(PermissionView.view_menu_id == view_menu_id)
                .all()
            )
            assert stored_permission_view_ids == permission_view_ids
        finally:
            roles = [
                role
                for role in (security_manager.find_role(name) for name in role_names)
                if role
            ]
            if roles:
                RoleDAO.delete(roles)
            for permission_view in (
                db.session.query(PermissionView)
                .filter(PermissionView.view_menu_id == view_menu_id)
                .all()
            ):
                db.session.delete(permission_view)
            for permission_name in permission_names:
                permission = security_manager.find_permission(permission_name)
                if permission:
                    db.session.delete(permission)
            view_menu = security_manager.find_view_menu(view_menu_name)
            if view_menu:
                db.session.delete(view_menu)
            db.session.commit()

    def test_import_roles_skips_managed_roles(self):
        """
        Security API: Import must not modify any Superset-managed role, whether
        its name is hard-coded or comes from FAB configuration
        """
        self.login(ADMIN_USERNAME)
        fab_roles = sorted(app.config.get("FAB_ROLES", {}))
        assert fab_roles, "test config defines a FAB_ROLES role"
        managed_role_names = [
            "Admin",
            "Alpha",
            "Gamma",
            "Public",
            "sql_lab",
            *fab_roles,
        ]

        for role_name in managed_role_names:
            with self.subTest(role_name=role_name):
                role = security_manager.find_role(role_name)
                original_permissions = (
                    {
                        (permission.permission.name, permission.view_menu.name)
                        for permission in role.permissions
                    }
                    if role
                    else None
                )
                permission_name = f"can_test_{uuid4().hex}"
                view_menu_name = f"TestViewMenu_{uuid4().hex}"
                payload = [
                    {
                        "name": role_name,
                        "permissions": [
                            {
                                "permission": {"name": permission_name},
                                "view_menu": {"name": view_menu_name},
                            }
                        ],
                    }
                ]

                response = self.client.post(
                    self.import_uri,
                    data={
                        "file": (
                            io.BytesIO(json.dumps(payload).encode()),
                            "roles.json",
                        )
                    },
                    content_type="multipart/form-data",
                )
                self.assert200(response)
                assert response.json["result"]["roles_skipped"] == 1
                assert response.json["result"]["skipped_role_names"] == [role_name]
                assert response.json["result"]["roles_created"] == 0
                assert response.json["result"]["permissions_added"] == 0
                assert response.json["result"]["created_role_names"] == []
                assert response.json["result"]["updated_role_names"] == []

                if role:
                    db.session.refresh(role)
                    assert {
                        (permission.permission.name, permission.view_menu.name)
                        for permission in role.permissions
                    } == original_permissions
                # Skipped roles must not create the role, its permission, or
                # its view menu.
                assert (
                    security_manager.find_permission_view_menu(
                        permission_name, view_menu_name
                    )
                    is None
                )
                assert security_manager.find_permission(permission_name) is None
                assert security_manager.find_view_menu(view_menu_name) is None

    def test_import_roles_skips_managed_roles_case_insensitively(self):
        """
        Security API: Import must not reach a managed role through a name that
        only differs in case or padding (MySQL compares both case-insensitively
        and with PAD SPACE)
        """
        self.login(ADMIN_USERNAME)
        gamma_role = security_manager.find_role("Gamma")
        assert gamma_role
        original_permissions = {
            (permission.permission.name, permission.view_menu.name)
            for permission in gamma_role.permissions
        }
        permission_name = f"can_test_{uuid4().hex}"
        view_menu_name = f"TestViewMenu_{uuid4().hex}"

        for role_name in ("gamma", " Gamma "):
            payload = [
                {
                    "name": role_name,
                    "permissions": [
                        {
                            "permission": {"name": permission_name},
                            "view_menu": {"name": view_menu_name},
                        }
                    ],
                }
            ]

            response = self.client.post(
                self.import_uri,
                data={
                    "file": (
                        io.BytesIO(json.dumps(payload).encode()),
                        "roles.json",
                    )
                },
                content_type="multipart/form-data",
            )
            self.assert200(response)
            assert response.json["result"]["roles_skipped"] == 1
            assert response.json["result"]["skipped_role_names"] == [role_name]
            assert response.json["result"]["roles_created"] == 0
            # On a case-insensitive database find_role(role_name) resolves to
            # the existing Gamma row; what matters is that no new role was
            # created under the differently spelled name.
            found_role = security_manager.find_role(role_name)
            assert found_role is None or found_role.id == gamma_role.id

        db.session.refresh(gamma_role)
        assert {
            (permission.permission.name, permission.view_menu.name)
            for permission in gamma_role.permissions
        } == original_permissions
        assert (
            security_manager.find_permission_view_menu(permission_name, view_menu_name)
            is None
        )

    def test_import_roles_invalid_payload(self):
        """
        Security API: Reject malformed import files
        """
        self.login(ADMIN_USERNAME)
        response = self.client.post(
            self.import_uri,
            data={
                "file": (
                    io.BytesIO(b"not json"),
                    "roles.json",
                )
            },
            content_type="multipart/form-data",
        )
        self.assert400(response)

        # An integer literal beyond Python's digit limit raises a plain
        # ValueError inside the parser; it must be a 400 like other bad JSON.
        response = self.client.post(
            self.import_uri,
            data={
                "file": (
                    io.BytesIO(b"[1" + b"0" * 5000 + b"]"),
                    "roles.json",
                )
            },
            content_type="multipart/form-data",
        )
        self.assert400(response)

        response = self.client.post(
            self.import_uri,
            data={
                "file": (
                    io.BytesIO(b'[{"name": "missing-permissions"}]'),
                    "roles.json",
                )
            },
            content_type="multipart/form-data",
        )
        self.assert400(response)

        # A saved export response is an object wrapping the array; name the
        # problem instead of returning a bare schema error.
        response = self.client.post(
            self.import_uri,
            data={
                "file": (
                    io.BytesIO(b'{"result": []}'),
                    "roles.json",
                )
            },
            content_type="multipart/form-data",
        )
        self.assert400(response)
        assert "JSON array of roles" in json.dumps(response.json)

        # Control and format characters cannot be stored on every backend and
        # make one name read like another, so they are rejected as input.
        for name in ("\\ud800", "\\u0000", "\\u200b", "\\u2060", "\\u00ad"):
            response = self.client.post(
                self.import_uri,
                data={
                    "file": (
                        io.BytesIO(
                            f'[{{"name": "{name}", "permissions": []}}]'.encode()
                        ),
                        "roles.json",
                    )
                },
                content_type="multipart/form-data",
            )
            self.assert400(response)

        response = self.client.post(self.import_uri, json=[])
        self.assert400(response)

        # A whitespace-only name is not a usable role name and normalizes to
        # the empty string used by the managed-role comparison.
        response = self.client.post(
            self.import_uri,
            data={
                "file": (
                    io.BytesIO(b'[{"name": "   ", "permissions": []}]'),
                    "roles.json",
                )
            },
            content_type="multipart/form-data",
        )
        self.assert400(response)

    def test_import_roles_rejects_too_many_roles(self):
        """
        Security API: Bound the number of roles one import can describe
        """
        self.login(ADMIN_USERNAME)
        payload = [
            {"name": f"role_{index}", "permissions": []}
            for index in range(MAX_ROLES_PER_IMPORT + 1)
        ]
        response = self.client.post(
            self.import_uri,
            data={
                "file": (
                    io.BytesIO(json.dumps(payload).encode()),
                    "roles.json",
                )
            },
            content_type="multipart/form-data",
        )
        self.assert400(response)
        # Rejected before any write, so none of the roles exist.
        assert security_manager.find_role("role_0") is None


class TestLogoutSessionInvalidation(SupersetTestCase):
    """Regression for #24713: a session cookie captured pre-logout must not grant
    access after the user logs out. The original report describes copying the
    session cookie out, calling /logout/, and successfully reusing the cookie in
    a second browser to bypass authentication."""

    def test_session_cookie_invalidated_after_logout(self):
        self.login(ADMIN_USERNAME)

        resp_authed = self.client.get("api/v1/dashboard/", follow_redirects=False)
        assert resp_authed.status_code == 200, (
            f"Login did not yield an authenticated session "
            f"(got {resp_authed.status_code})"
        )

        # Werkzeug 2.3+ exposes the test client's cookies on `_cookies` as a
        # mapping keyed by (domain, path, key). Snapshot the session cookie
        # value — this is what a malicious actor would copy out of a browser.
        captured = None
        for cookie in self.client._cookies.values():
            if cookie.key == "session":
                captured = cookie.value
                break
        assert captured, "expected a session cookie after login"

        self.client.get("/logout/", follow_redirects=True)

        # Replay the captured cookie in a fresh client (simulates importing
        # the cookie into a second browser).
        replay_client = app.test_client()
        replay_client.set_cookie("session", captured, domain="localhost")

        resp_replay = replay_client.get("api/v1/dashboard/", follow_redirects=False)
        assert resp_replay.status_code != 200, (
            f"Captured session cookie was still accepted after logout "
            f"(status={resp_replay.status_code}); see issue #24713"
        )

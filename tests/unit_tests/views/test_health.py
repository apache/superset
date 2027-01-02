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
"""Tests for what the public ``/version`` endpoint returns to each caller."""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

_FULL_METADATA = {
    "version_string": "4.0.0",
    "version_sha": "abcdef12",
    "build_number": "build-42",
    "full_sha": "abcdef1234567890",
}


def _version_payload(
    *, is_admin: bool, config_opt_in: bool, signed_in: bool
) -> dict[str, object]:
    """Call the /version view and return the decoded JSON body."""
    from flask import g

    from superset.views import health as health_module

    with (
        patch(
            "superset.utils.version.get_version_metadata",
            return_value=dict(_FULL_METADATA),
        ),
        patch("superset.security_manager") as mock_sm,
        patch.dict(
            health_module.app.config,
            {"EXPOSE_BUILD_DETAILS_TO_USERS": config_opt_in},
        ),
    ):
        mock_sm.is_admin = MagicMock(return_value=is_admin)
        with health_module.app.test_request_context():
            g.user = MagicMock(is_anonymous=not signed_in)
            return health_module.version().get_json()


def test_version_endpoint_blanks_everything_for_anonymous() -> None:
    """A signed-out caller gets neither the version string nor build details."""
    payload = _version_payload(is_admin=False, config_opt_in=False, signed_in=False)
    assert payload["version_string"] == ""
    assert payload["version_sha"] == ""
    assert payload["build_number"] is None
    assert "full_sha" not in payload


def test_version_endpoint_blanks_version_string_without_a_user() -> None:
    """With no user on the request at all, the version string is still blank."""
    from superset.views import health as health_module

    with (
        patch(
            "superset.utils.version.get_version_metadata",
            return_value=dict(_FULL_METADATA),
        ),
        patch("superset.security_manager") as mock_sm,
        patch.dict(health_module.app.config, {"EXPOSE_BUILD_DETAILS_TO_USERS": False}),
    ):
        mock_sm.is_admin = MagicMock(return_value=False)
        with health_module.app.test_request_context():
            payload = health_module.version().get_json()
    assert payload["version_string"] == ""
    assert payload["version_sha"] == ""


def test_version_endpoint_gives_signed_in_user_the_version_string_only() -> None:
    """A signed-in non-admin gets the version string, not the build details."""
    payload = _version_payload(is_admin=False, config_opt_in=False, signed_in=True)
    assert payload["version_string"] == "4.0.0"
    assert payload["version_sha"] == ""
    assert payload["build_number"] is None
    assert "full_sha" not in payload


def test_version_endpoint_exposes_build_details_to_admin() -> None:
    """Admins see the version string and the precise build details."""
    payload = _version_payload(is_admin=True, config_opt_in=False, signed_in=True)
    assert payload == _FULL_METADATA


@pytest.mark.parametrize("signed_in", [False, True])
def test_version_endpoint_exposes_everything_when_config_opts_in(
    signed_in: bool,
) -> None:
    """The config opt-in returns everything on /version to every caller."""
    payload = _version_payload(is_admin=False, config_opt_in=True, signed_in=signed_in)
    assert payload == _FULL_METADATA


@pytest.mark.parametrize(
    ("config_opt_in", "expected_version"), [(False, ""), (True, "4.0.0")]
)
def test_version_route_for_signed_out_request(
    client: Any, config_opt_in: bool, expected_version: str
) -> None:
    """GET /version through the test client, with no session."""
    with (
        patch(
            "superset.utils.version.get_version_metadata",
            return_value=dict(_FULL_METADATA),
        ),
        patch.dict(
            client.application.config,
            {"EXPOSE_BUILD_DETAILS_TO_USERS": config_opt_in},
        ),
    ):
        response = client.get("/version")
    assert response.status_code == 200
    assert response.get_json()["version_string"] == expected_version
    assert response.get_json()["version_sha"] == ("abcdef12" if config_opt_in else "")

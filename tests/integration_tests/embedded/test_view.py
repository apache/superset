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
from __future__ import annotations

import html
import re
from typing import TYPE_CHECKING
from unittest import mock

import pytest

from superset import db
from superset.daos.dashboard import EmbeddedDashboardDAO
from superset.extensions import cache_manager
from superset.models.dashboard import Dashboard
from superset.utils import json
from superset.views.base import cached_common_bootstrap_data
from tests.integration_tests.fixtures.birth_names_dashboard import (
    load_birth_names_dashboard_with_slices,  # noqa: F401
    load_birth_names_data,  # noqa: F401
)
from tests.integration_tests.fixtures.client import client  # noqa: F401

if TYPE_CHECKING:
    from typing import Any

    from flask.testing import FlaskClient


def _extract_bootstrap_data(response_data: bytes) -> dict[str, Any]:
    """Parse the JSON bootstrap payload embedded in the SPA template."""
    html_body = response_data.decode("utf-8")
    match = re.search(r'data-bootstrap="([^"]*)"', html_body)
    assert match is not None, "bootstrap payload not found in response"
    return json.loads(html.unescape(match.group(1)))


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@mock.patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    EMBEDDED_SUPERSET=True,
)
@pytest.mark.parametrize("budget", [None, 16384])
def test_get_embedded_dashboard(
    client: FlaskClient[Any],  # noqa: F811
    budget: int | None,
) -> None:
    dash = db.session.query(Dashboard).filter_by(slug="births").first()
    embedded = EmbeddedDashboardDAO.upsert_for_dashboard(dash, [])
    db.session.flush()
    uri = f"embedded/{embedded.uuid}"
    # The shell renders for an anonymous user who lacks the realtime permission;
    # the configured WEBSOCKET_ENABLE is still carried for the guest.
    cache_manager.cache.delete_memoized(cached_common_bootstrap_data)
    try:
        with (
            mock.patch.dict(
                client.application.config,
                GUEST_TOKEN_HEADER_NAME="X-Custom-Guest",  # noqa: S106
                GUEST_TOKEN_HEADER_MAX_BYTES=budget,
                WEBSOCKET_ENABLE=True,
            ),
            mock.patch(
                "superset.views.base.can_access_realtime_notifications",
                return_value=False,
            ),
        ):
            response = client.get(uri)
    finally:
        cache_manager.cache.delete_memoized(cached_common_bootstrap_data)
    assert response.status_code == 200
    # The bootstrap payload exposes the (empty) allowed-domains list so the
    # frontend can validate postMessage origins.
    bootstrap = _extract_bootstrap_data(response.data)
    assert bootstrap["embedded"]["allowed_domains"] == []
    assert bootstrap["config"] == {
        "GUEST_TOKEN_HEADER_NAME": "X-Custom-Guest",
        "GUEST_TOKEN_HEADER_MAX_BYTES": budget,
    }
    assert bootstrap["common"]["conf"]["WEBSOCKET_ENABLE"] is True


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@mock.patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    EMBEDDED_SUPERSET=True,
)
def test_get_embedded_dashboard_bootstrap_includes_allowed_domains(
    client: FlaskClient[Any],  # noqa: F811
):
    dash = db.session.query(Dashboard).filter_by(slug="births").first()
    embedded = EmbeddedDashboardDAO.upsert_for_dashboard(
        dash, ["https://allowed.example.com"]
    )
    db.session.flush()
    uri = f"embedded/{embedded.uuid}"
    response = client.get(uri, headers={"Referer": "https://allowed.example.com"})
    assert response.status_code == 200
    bootstrap = _extract_bootstrap_data(response.data)
    assert bootstrap["embedded"]["allowed_domains"] == ["https://allowed.example.com"]


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@mock.patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    EMBEDDED_SUPERSET=True,
)
@pytest.mark.parametrize(
    "allowed_domain", ["test.example.com", "https://test.example.com"]
)
def test_get_embedded_dashboard_referrer_not_allowed(
    client: FlaskClient[Any],  # noqa: F811
    allowed_domain: str,
) -> None:
    """Reject absent referrers whenever allowed domains restrict embedding."""
    dash = db.session.query(Dashboard).filter_by(slug="births").first()
    embedded = EmbeddedDashboardDAO.upsert_for_dashboard(dash, [allowed_domain])
    db.session.flush()
    uri = f"embedded/{embedded.uuid}"
    response = client.get(uri)
    assert response.status_code == 403


@mock.patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    EMBEDDED_SUPERSET=True,
)
def test_get_embedded_dashboard_non_found(client: FlaskClient[Any]):  # noqa: F811
    uri = "embedded/bad-uuid"  # noqa: F541
    response = client.get(uri)
    assert response.status_code == 404


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@mock.patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    EMBEDDED_SUPERSET=True,
)
def test_get_embedded_dashboard_rejects_bad_sec_fetch_dest(
    client: FlaskClient[Any],  # noqa: F811
):
    dash = db.session.query(Dashboard).filter_by(slug="births").first()
    embedded = EmbeddedDashboardDAO.upsert_for_dashboard(dash, [])
    db.session.flush()
    uri = f"embedded/{embedded.uuid}"
    # A non-embeddable destination (e.g. loaded via <img>/<script>) is rejected.
    response = client.get(uri, headers={"Sec-Fetch-Dest": "image"})
    assert response.status_code == 403


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@mock.patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    EMBEDDED_SUPERSET=True,
)
def test_get_embedded_dashboard_allows_iframe_sec_fetch_dest(
    client: FlaskClient[Any],  # noqa: F811
):
    dash = db.session.query(Dashboard).filter_by(slug="births").first()
    embedded = EmbeddedDashboardDAO.upsert_for_dashboard(dash, [])
    db.session.flush()
    uri = f"embedded/{embedded.uuid}"
    response = client.get(uri, headers={"Sec-Fetch-Dest": "iframe"})
    assert response.status_code == 200


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@mock.patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    EMBEDDED_SUPERSET=True,
)
def test_get_embedded_dashboard_is_neutral_shell(client: FlaskClient[Any]):  # noqa: F811
    """The pre-token page must not disclose dashboard metadata.

    The Referer / Sec-Fetch-Dest checks are browser cooperation only -- a
    non-browser client can forge them -- so anything rendered here is
    effectively public. Title and description belong behind the
    guest-token-authenticated API.
    """
    dash = db.session.query(Dashboard).filter_by(slug="births").first()
    dash.description = "internal-only dashboard description"
    embedded = EmbeddedDashboardDAO.upsert_for_dashboard(dash, [])
    db.session.flush()
    response = client.get(f"embedded/{embedded.uuid}")
    assert response.status_code == 200
    assert dash.dashboard_title.encode() not in response.data
    assert b"internal-only dashboard description" not in response.data

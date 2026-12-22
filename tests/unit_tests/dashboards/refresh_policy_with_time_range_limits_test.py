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
"""Dashboards that hold an auto-refresh policy and time range limits."""

from __future__ import annotations

from typing import Any, Callable

import pytest
from flask import current_app
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db, security_manager
from superset.commands.exceptions import CommandInvalidError
from superset.models.dashboard import Dashboard
from superset.utils import json
from tests.unit_tests.dashboards.refresh_policy_api_test import (
    copy,
    error_codes,
    make_dashboard,  # noqa: F401
    post,
    put,
    stored,
)

POLICY = {"auto_refresh_allowed": True, "minimum_refresh_interval": 300}
FREQUENCY = "json_metadata.refresh_frequency"
SPAN = "json_metadata.time_range_limits.max_span.quantity"
SPAN_ERROR = "Dashboard maximum span must be 60 days or less."


def limits(days: int) -> dict[str, Any]:
    """A maximum span of ``days``."""
    return {
        "schema_version": 1,
        "max_span": {"quantity": days, "time_grain": "P1D"},
        "max_look_back": None,
        "max_look_forward": None,
    }


def set_flags(mocker: MockerFixture, refresh: bool, time_range: bool) -> None:
    """Set both feature flags."""
    from superset.extensions import feature_flag_manager

    mocker.patch.dict(
        feature_flag_manager._feature_flags,
        {"AUTO_REFRESH_POLICY": refresh, "TIME_RANGE_LIMITS": time_range},
    )


@pytest.fixture(autouse=True)
def both_features(app_context: None, mocker: MockerFixture) -> None:
    """Turn both features on, with a 60 day global span limit."""
    set_flags(mocker, True, True)
    mocker.patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": limits(60)})
    mocker.patch("superset.commands.dashboard.create.populate_subjects")


def broken_both() -> dict[str, Any]:
    """Metadata that breaks both features' rules."""
    return {
        "auto_refresh_policy": POLICY,
        "refresh_frequency": 60,
        "time_range_limits": limits(90),
    }


def test_put_reports_both_features_errors_in_one_refusal(
    make_dashboard: Callable[..., Any],  # noqa: F811
    client: Any,
    full_api_access: None,
) -> None:
    """One save names every invalid field, and stores nothing."""
    dashboard = make_dashboard({})
    response = put(client, dashboard, broken_both())
    assert response.status_code == 422
    assert set(response.json["message"]) == {FREQUENCY, SPAN}
    assert response.json["message"][SPAN] == [SPAN_ERROR]
    assert error_codes(response) == [(FREQUENCY, "below_minimum")]
    assert stored(dashboard) == {}


@pytest.mark.parametrize("send", ["post", "copy"])
def test_create_and_copy_report_the_limits_before_the_refresh_settings(
    make_dashboard: Callable[..., Any],  # noqa: F811
    client: Any,
    full_api_access: None,
    send: str,
) -> None:
    """Fixing the first refusal leads to the other feature's refusal."""
    metadata = broken_both()
    source = make_dashboard({})

    def attempt() -> Any:
        """Attempt."""
        if send == "post":
            return post(client, metadata)
        return copy(client, source, metadata)

    response = attempt()
    assert response.status_code == 422
    assert response.json["message"] == {SPAN: [SPAN_ERROR]}
    metadata["time_range_limits"] = limits(30)
    response = attempt()
    assert response.status_code == 422
    assert set(response.json["message"]) == {FREQUENCY}


def test_accepting_refresh_changes_still_asks_about_time_ranges(
    make_dashboard: Callable[..., Any],  # noqa: F811
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A copy asks for each feature's changes, and the copy holds both."""
    source = make_dashboard(
        {
            "auto_refresh_policy": {
                "auto_refresh_allowed": True,
                "minimum_refresh_interval": 60,
            },
            "refresh_frequency": 60,
            "time_range_limits": limits(90),
        }
    )
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 300}
    )
    metadata = stored(source)
    response = copy(client, source, metadata)
    assert response.status_code == 422
    assert response.json["refresh_policy_adjustments"]
    assert "time_range_adjustments" not in response.json

    metadata.update(response.json["adjusted_refresh_settings"])
    response = copy(client, source, metadata)
    assert response.status_code == 422
    assert response.json["time_range_adjustments"]
    assert "refresh_policy_adjustments" not in response.json
    assert db.session.query(Dashboard).count() == 1

    response = client.post(
        f"/api/v1/dashboard/{source.id}/copy/",
        json={
            "dashboard_title": "copy",
            "json_metadata": json.dumps(metadata),
            "adjust_time_ranges": True,
            "time_range_adjustments_fingerprint": response.json[
                "time_range_adjustments_fingerprint"
            ],
        },
    )
    assert response.status_code == 200
    copied = stored(db.session.get(Dashboard, response.json["result"]["id"]))
    assert copied["refresh_frequency"] == 300
    assert copied["auto_refresh_policy"]["minimum_refresh_interval"] == 300
    assert copied["time_range_limits"] == limits(60)


@pytest.mark.parametrize(
    "refresh, time_range, fields",
    [
        (True, False, {FREQUENCY}),
        (False, True, {SPAN}),
        (False, False, None),
    ],
)
def test_each_flag_enforces_its_own_feature_only(
    make_dashboard: Callable[..., Any],  # noqa: F811
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    refresh: bool,
    time_range: bool,
    fields: set[str] | None,
) -> None:
    """Neither feature's checks run while its flag is off."""
    set_flags(mocker, refresh, time_range)
    dashboard = make_dashboard({})
    response = put(client, dashboard, broken_both())
    if fields is None:
        assert response.status_code == 200
        assert stored(dashboard)["auto_refresh_policy"] == POLICY
        assert stored(dashboard)["refresh_frequency"] == 60
    else:
        assert response.status_code == 422
        assert set(response.json["message"]) == fields


def test_v0_import_reports_both_features_errors_per_file(
    session: Session, mocker: MockerFixture
) -> None:
    """One file error holds the refresh and the limits errors."""
    from superset.commands.dashboard.importers import v0

    Dashboard.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch.object(security_manager, "can_access", return_value=True)
    content = json.dumps(
        {
            "datasources": [],
            "dashboards": [
                {
                    "__Dashboard__": {
                        "id": 1,
                        "dashboard_title": "Imported",
                        "json_metadata": json.dumps({"remote_id": 1, **broken_both()}),
                    }
                }
            ],
        }
    )
    with pytest.raises(CommandInvalidError) as excinfo:
        v0.ImportDashboardsCommand({"export.json": content}).run()
    errors = excinfo.value.normalized_messages()["export.json"]
    assert set(errors["json_metadata"]) == {"refresh_frequency"}
    assert errors["dashboards"] == {
        0: {"json_metadata": {"time_range_limits.max_span.quantity": [SPAN_ERROR]}}
    }


def test_v1_schema_reports_both_features_metadata_errors() -> None:
    """A malformed limit doesn't hide an invalid refresh setting."""
    from superset.dashboards.schemas import ImportV1DashboardSchema

    metadata = {**broken_both(), "time_range_limits": {"max_span": "invalid"}}
    errors = ImportV1DashboardSchema().validate(
        {
            "dashboard_title": "Imported",
            "uuid": "c4b28c4e-a1fe-4cf8-a5ac-d6f11d6fdd51",
            "position": {},
            "version": "1.0.0",
            "metadata": metadata,
        }
    )
    assert "refresh_frequency" in errors["metadata"]
    assert any(key.startswith("time_range_limits") for key in errors["metadata"])

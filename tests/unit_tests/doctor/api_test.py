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

from typing import Any

import pytest
from pytest_mock import MockerFixture

from superset.doctor.checks import Result, WARN
from superset.extensions import security_manager

SECRET_RESULT = Result(
    WARN,
    "Celery broker redis://admin:s3cret@redis:6379/0 is shared.",
    "Use redis://admin:s3cret@redis:6379/1 instead.",
    details=("chart 12: Sales",),
    check="shared-keyspace",
    area="Cache",
)
ENDPOINTS = ["/api/v1/doctor/", "/api/v1/doctor/export/"]


@pytest.fixture
def run_checks(mocker: MockerFixture) -> Any:
    mocker.patch("superset.doctor.api.is_feature_enabled", return_value=True)
    mocker.patch("superset.extensions.db")  # environment's engine query
    return mocker.patch("superset.doctor.api.run_checks", return_value=[SECRET_RESULT])


def test_get_payload(client: Any, full_api_access: None, run_checks: Any) -> None:
    response = client.get("/api/v1/doctor/")

    assert response.status_code == 200
    assert set(response.json) == {"results", "generated_at"}
    assert response.json["results"] == [
        {
            "status": "warn",
            "message": "Celery broker redis://***@redis:6379/0 is shared.",
            "fix": "Use redis://***@redis:6379/1 instead.",
            "details": ["chart 12: Sales"],
            "check": "shared-keyspace",
            "area": "Cache",
            "action": None,
        }
    ]
    run_checks.assert_called_once_with(verbose=True)


@pytest.mark.parametrize("url", ENDPOINTS)
def test_requires_can_read_on_doctor(
    client: Any, mocker: MockerFixture, run_checks: Any, url: str
) -> None:
    mocker.patch(
        "flask_appbuilder.security.decorators.verify_jwt_in_request",
        return_value=True,
    )
    mocker.patch.object(security_manager, "is_item_public", return_value=False)
    has_access = mocker.patch.object(security_manager, "has_access", return_value=False)

    response = client.get(url)

    assert response.status_code == 403
    has_access.assert_any_call("can_read", "Doctor")
    run_checks.assert_not_called()


def test_doctor_is_admin_only() -> None:
    from superset.doctor.api import DoctorRestApi
    from superset.doctor.views import DoctorView
    from superset.security.manager import SupersetSecurityManager

    assert "Doctor" in SupersetSecurityManager.ADMIN_ONLY_VIEW_MENUS
    assert DoctorRestApi.class_permission_name == "Doctor"
    assert DoctorView.class_permission_name == "Doctor"


@pytest.mark.parametrize("url", [*ENDPOINTS, "/doctor/", "/doctor/list/"])
def test_feature_flag_off_is_404(
    client: Any, full_api_access: None, mocker: MockerFixture, url: str
) -> None:
    run_checks = mocker.patch("superset.doctor.api.run_checks")

    response = client.get(url)

    assert response.status_code == 404
    run_checks.assert_not_called()


def test_export_markdown(client: Any, full_api_access: None, run_checks: Any) -> None:
    response = client.get("/api/v1/doctor/export/")

    assert response.status_code == 200
    assert response.mimetype == "text/markdown"
    assert "attachment" in response.headers["Content-Disposition"]
    body = response.get_data(as_text=True)
    assert body.startswith("# Superset doctor report")
    assert "## Review request" in body
    assert "s3cret" not in body
    assert "  - chart 12: Sales" in body


def test_export_json(client: Any, full_api_access: None, run_checks: Any) -> None:
    response = client.get("/api/v1/doctor/export/?format=json")

    assert response.status_code == 200
    payload = response.json
    assert payload["results"][0]["details"] == ["chart 12: Sales"]
    assert "s3cret" not in response.get_data(as_text=True)
    assert {"environment", "results", "review_prompt"} <= set(payload)
    run_checks.assert_called_once_with(verbose=True)


def test_export_rejects_unknown_format(
    client: Any, full_api_access: None, run_checks: Any
) -> None:
    response = client.get("/api/v1/doctor/export/?format=html")

    assert response.status_code == 400
    run_checks.assert_not_called()


@pytest.mark.parametrize("url", ENDPOINTS)
@pytest.mark.parametrize(
    "error", [ImportError("No module named 'nope'"), TypeError("not a Check")]
)
def test_bad_extra_check_is_a_422_with_a_message(
    client: Any, full_api_access: None, run_checks: Any, url: str, error: Exception
) -> None:
    run_checks.side_effect = error

    response = client.get(url)

    assert response.status_code == 422
    assert response.json["message"].startswith("DOCTOR_EXTRA_CHECKS is invalid: ")


@pytest.mark.parametrize("url", ["/doctor/", "/doctor/list/"])
def test_page_is_served_at_both_urls(
    client: Any, full_api_access: None, mocker: MockerFixture, url: str
) -> None:
    mocker.patch("superset.doctor.views.is_feature_enabled", return_value=True)
    render = mocker.patch(
        "superset.doctor.views.BaseSupersetView.render_app_template",
        return_value="page",
    )

    response = client.get(url)

    assert response.status_code == 200
    render.assert_called_once()


def test_menu_entry_is_under_manage_and_follows_the_flag(
    mocker: MockerFixture,
) -> None:
    from superset.extensions import appbuilder, feature_flag_manager

    item = appbuilder.menu.find("Doctor")
    assert item is not None
    assert item.get_url().endswith("/doctor/")
    mocker.patch.object(feature_flag_manager, "is_feature_enabled", return_value=True)
    assert item.should_render()
    mocker.patch.object(feature_flag_manager, "is_feature_enabled", return_value=False)
    assert not item.should_render()
    manage = appbuilder.menu.find("Manage")
    assert item in manage.childs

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
import copy
from io import BytesIO
from typing import Any
from unittest.mock import patch
from zipfile import ZipFile

import pytest
import yaml
from flask import current_app
from marshmallow import ValidationError
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db, security_manager
from superset.commands.dashboard.importers.v1.utils import import_dashboard
from superset.dashboards.schemas import ImportV1DashboardSchema
from superset.models.core import Log
from superset.models.dashboard import Dashboard
from superset.utils import json
from tests.integration_tests.fixtures.importexport import dashboard_config

POLICY = {
    "auto_refresh_allowed": True,
    "minimum_refresh_interval": 30,
}
BAD_POLICY = {"minimum_refresh_interval": 45}
MIN = "auto_refresh_policy.minimum_refresh_interval"
BAD_MESSAGE = "45 seconds isn't a standard interval. Select one from the list."
FILE = "dashboards/test.yaml"


def config(policy: Any = None, frequency: Any = 0) -> dict[str, Any]:
    """Config."""
    metadata: dict[str, Any] = {"refresh_frequency": frequency}
    if policy is not None:
        metadata["auto_refresh_policy"] = copy.deepcopy(policy)
    return {
        "dashboard_title": dashboard_config["dashboard_title"],
        "uuid": dashboard_config["uuid"],
        "version": "1.0.0",
        "position": {},
        "metadata": metadata,
    }


@pytest.fixture
def schema(session: Session, mocker: MockerFixture) -> Session:
    """Schema."""
    Dashboard.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch.object(security_manager, "can_access", return_value=True)
    user = security_manager.user_model(
        username="importer", first_name="i", last_name="i", email="i@i.i"
    )
    session.add(user)
    session.commit()
    mocker.patch("flask_login.utils._get_user", return_value=user)
    return session


def history() -> list[dict[str, Any]]:
    """History."""
    rows = (
        db.session.query(Log)
        .filter_by(action="dashboard_refresh_policy_changed")
        .order_by(Log.id)
        .all()
    )
    return [{"dashboard_id": row.dashboard_id, **json.loads(row.json)} for row in rows]


def bundle(kind: str, dashboard: dict[str, Any]) -> BytesIO:
    """Bundle."""
    buf = BytesIO()
    with ZipFile(buf, "w") as zip_file:
        zip_file.writestr(
            "export/metadata.yaml",
            yaml.safe_dump(
                {"version": "1.0.0", "type": kind, "timestamp": "2020-11-04T21:27:44"}
            ),
        )
        zip_file.writestr(f"export/{FILE}", yaml.safe_dump(dashboard))
    buf.seek(0)
    return buf


def test_schema_rejects_an_invalid_policy() -> None:
    """Check schema rejects an invalid policy."""
    with pytest.raises(ValidationError) as excinfo:
        ImportV1DashboardSchema().load(config(BAD_POLICY))
    assert excinfo.value.messages == {"metadata": {MIN: [BAD_MESSAGE]}}


@pytest.mark.parametrize("policy", [None, {"auto_refresh_policy": None}])
@pytest.mark.parametrize("frequency", ["60", -5, 45])
def test_schema_without_policy_behaves_as_before(policy: Any, frequency: Any) -> None:
    """Check schema without policy behaves as before."""
    data = config(frequency=frequency)
    if policy:
        data["metadata"].update(policy)
    ImportV1DashboardSchema().load(data)


def test_schema_checks_against_no_stored_policy(mocker: MockerFixture) -> None:
    """Check schema checks against no stored policy."""
    mocker.patch.dict(
        current_app.config,
        {"DASHBOARD_AUTO_REFRESH_INTERVALS": [[30, "30 s"], [120, "2 min"]]},
    )
    policy = {
        "minimum_refresh_interval": 60,
        "maximum_refresh_interval": 60,
    }
    with pytest.raises(ValidationError) as excinfo:
        ImportV1DashboardSchema().load(config(policy))
    assert set(excinfo.value.messages["metadata"]) == {
        MIN,
        "auto_refresh_policy.maximum_refresh_interval",
    }


@pytest.mark.parametrize(
    "endpoint, upload_key, bundle_type",
    [
        ("/api/v1/dashboard/import/", "formData", "Dashboard"),
        ("/api/v1/assets/import/", "bundle", "assets"),
    ],
)
def test_import_rejects_bound_below_administrator_minimum(
    schema: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    endpoint: str,
    upload_key: str,
    bundle_type: str,
) -> None:
    """Both v1 import routes report the below-minimum policy field."""
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 300}
    )
    response = client.post(
        endpoint,
        data={
            upload_key: (
                bundle(bundle_type, config({"minimum_refresh_interval": 60})),
                "export.zip",
            ),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 422
    extra = response.json["errors"][0]["extra"]
    assert extra[FILE]["metadata"] == {
        MIN: ["The interval must be at least the administrator's minimum of 5 minutes."]
    }
    assert db.session.query(Dashboard).count() == 0


@pytest.mark.parametrize(
    "endpoint, upload_key, bundle_type",
    [
        ("/api/v1/dashboard/import/", "formData", "Dashboard"),
        ("/api/v1/assets/import/", "bundle", "assets"),
    ],
)
def test_import_rejects_default_below_administrator_minimum(
    schema: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    endpoint: str,
    upload_key: str,
    bundle_type: str,
) -> None:
    """Both v1 import routes report a policy default below the minimum."""
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 300}
    )
    response = client.post(
        endpoint,
        data={upload_key: (bundle(bundle_type, config({}, 60)), "export.zip")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 422
    extra = response.json["errors"][0]["extra"]
    assert extra[FILE]["metadata"] == {
        "refresh_frequency": [
            "The interval must be at least the administrator's minimum of 5 minutes."
        ]
    }
    assert db.session.query(Dashboard).count() == 0


def test_dashboard_import_endpoint_rejects_an_invalid_policy(
    schema: Session, client: Any, full_api_access: None
) -> None:
    """Check dashboard import endpoint rejects an invalid policy."""
    response = client.post(
        "/api/v1/dashboard/import/",
        data={"formData": (bundle("Dashboard", config(BAD_POLICY)), "export.zip")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 422
    extra = response.json["errors"][0]["extra"]
    assert extra[FILE]["metadata"] == {MIN: [BAD_MESSAGE]}
    assert db.session.query(Dashboard).count() == 0
    assert history() == []


def test_assets_import_reports_both_invalid_bounds_with_no_administrator_minimum(
    schema: Session, client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    """The asset bundle returns policy field errors even with no admin minimum."""
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 0}
    )
    policy = {"minimum_refresh_interval": 3600, "maximum_refresh_interval": 1800}
    response = client.post(
        "/api/v1/assets/import/",
        data={"bundle": (bundle("assets", config(policy)), "export.zip")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 422
    extra = response.json["errors"][0]["extra"]
    assert set(extra[FILE]["metadata"]) == {
        MIN,
        "auto_refresh_policy.maximum_refresh_interval",
    }
    assert db.session.query(Dashboard).count() == 0


def test_assets_import_endpoint_rejects_an_invalid_policy(
    schema: Session, client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    """Check assets import endpoint rejects an invalid policy."""
    validate = mocker.spy(ImportV1DashboardSchema, "validate_refresh_policy")
    response = client.post(
        "/api/v1/assets/import/",
        data={"bundle": (bundle("assets", config(BAD_POLICY)), "export.zip")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 422
    assert response.json["errors"][0]["extra"][FILE]["metadata"] == {MIN: [BAD_MESSAGE]}
    assert validate.call_count == 1
    assert db.session.query(Dashboard).count() == 0
    assert history() == []

    response = client.post(
        "/api/v1/assets/import/",
        data={"bundle": (bundle("assets", config(POLICY, 60)), "export.zip")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    dashboard = db.session.query(Dashboard).one()
    assert json.loads(dashboard.json_metadata)["auto_refresh_policy"] == POLICY
    assert [row["source"] for row in history()] == ["import_v1"]


def test_import_endpoint_stores_a_valid_policy(
    schema: Session, client: Any, full_api_access: None
) -> None:
    """Check import endpoint stores a valid policy."""
    response = client.post(
        "/api/v1/dashboard/import/",
        data={"formData": (bundle("Dashboard", config(POLICY, 60)), "export.zip")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    dashboard = db.session.query(Dashboard).one()
    assert json.loads(dashboard.json_metadata)["auto_refresh_policy"] == POLICY
    assert history() == [
        {
            "dashboard_id": dashboard.id,
            "old": None,
            "new": POLICY,
            "source": "import_v1",
        }
    ]


def test_import_history_rows(schema: Session, mocker: MockerFixture) -> None:
    """Check import history rows."""
    from superset.utils.core import override_user

    mocker.patch.object(security_manager, "can_access_dashboard", return_value=True)
    mocker.patch.object(security_manager, "is_admin", return_value=True)
    admin = security_manager.user_model(
        username="admin", first_name="a", last_name="a", email="a@a.a"
    )
    db.session.add(admin)
    db.session.flush()

    dashboard = import_dashboard(config())
    assert history() == []

    with override_user(admin):
        import_dashboard(config(POLICY, 60), overwrite=True)
        import_dashboard(config(POLICY, 30), overwrite=True)
        import_dashboard(config(), overwrite=True)

    assert history() == [
        {
            "dashboard_id": dashboard.id,
            "old": None,
            "new": POLICY,
            "source": "import_v1",
        },
        {
            "dashboard_id": dashboard.id,
            "old": POLICY,
            "new": None,
            "source": "import_v1",
        },
    ]


@pytest.fixture(autouse=True)
def enable_policy(mocker: MockerFixture) -> None:
    """Enable policy enforcement for the policy contract tests."""
    from superset.extensions import feature_flag_manager

    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": True}
    )


MALFORMED_MESSAGE = (
    "Auto-refresh policy must be an object with auto_refresh_allowed, "
    "minimum_refresh_interval and maximum_refresh_interval."
)


@pytest.fixture
def disable_policy(mocker: MockerFixture) -> None:
    """Turn the feature flag off."""
    from superset.extensions import feature_flag_manager

    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": False}
    )


def test_flag_off_schema_rejects_a_malformed_policy(disable_policy: None) -> None:
    """With the flag off the import schema refuses a malformed policy."""
    with pytest.raises(ValidationError) as excinfo:
        ImportV1DashboardSchema().load(config("invalid", 45))
    assert excinfo.value.messages == {
        "metadata": {"auto_refresh_policy": [MALFORMED_MESSAGE]}
    }


def test_flag_off_import_stores_a_well_formed_policy_unchecked(
    schema: Session, disable_policy: None
) -> None:
    """With the flag off a well-formed policy is imported without rules or history."""
    imported = ImportV1DashboardSchema().load(config(BAD_POLICY, 10))
    import_dashboard(imported, overwrite=True, ignore_permissions=True)
    assert (
        db.session.query(Dashboard).one().params_dict["auto_refresh_policy"]
        == BAD_POLICY
    )
    assert history() == []


def test_flag_off_dashboard_import_endpoint_rejects_a_malformed_policy(
    schema: Session, client: Any, full_api_access: None, disable_policy: None
) -> None:
    """With the flag off the dashboard import answers 422 on a malformed policy."""
    response = client.post(
        "/api/v1/dashboard/import/",
        data={"formData": (bundle("Dashboard", config("invalid")), "export.zip")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 422
    extra = response.json["errors"][0]["extra"]
    assert extra[FILE]["metadata"] == {"auto_refresh_policy": [MALFORMED_MESSAGE]}
    assert db.session.query(Dashboard).count() == 0

    response = client.post(
        "/api/v1/dashboard/import/",
        data={"formData": (bundle("Dashboard", config(BAD_POLICY, 10)), "export.zip")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    assert (
        db.session.query(Dashboard).one().params_dict["auto_refresh_policy"]
        == BAD_POLICY
    )
    assert history() == []


def test_flag_off_assets_import_endpoint_rejects_a_malformed_policy(
    schema: Session,
    client: Any,
    full_api_access: None,
    disable_policy: None,
    mocker: MockerFixture,
) -> None:
    """With the flag off the assets import refuses a malformed policy."""
    validate = mocker.spy(ImportV1DashboardSchema, "validate_refresh_policy")
    response = client.post(
        "/api/v1/assets/import/",
        data={"bundle": (bundle("assets", config("invalid")), "export.zip")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 422
    assert validate.call_count == 1
    assert db.session.query(Dashboard).count() == 0

    response = client.post(
        "/api/v1/assets/import/",
        data={"bundle": (bundle("assets", config(BAD_POLICY, 10)), "export.zip")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    assert (
        db.session.query(Dashboard).one().params_dict["auto_refresh_policy"]
        == BAD_POLICY
    )
    assert history() == []


@pytest.mark.parametrize("raw", ["[]", "null", "{broken"])
@pytest.mark.parametrize("enabled", [True, False])
def test_import_over_odd_stored_metadata_behaves_as_before(
    schema: Session, mocker: MockerFixture, raw: str, enabled: bool
) -> None:
    """Importing over a dashboard whose stored metadata isn't an object works."""
    from superset.extensions import feature_flag_manager

    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": enabled}
    )
    dashboard = import_dashboard(config(), ignore_permissions=True)
    dashboard.json_metadata = raw
    db.session.flush()

    assert import_dashboard(config(), ignore_permissions=True) is dashboard
    assert dashboard.json_metadata == raw

    import_dashboard(config(POLICY, 60), overwrite=True, ignore_permissions=True)
    assert dashboard.params_dict["auto_refresh_policy"] == POLICY
    assert history() == (
        [
            {
                "dashboard_id": dashboard.id,
                "old": None,
                "new": POLICY,
                "source": "import_v1",
            }
        ]
        if enabled
        else []
    )


KEPT_INVERTED = {
    "auto_refresh_allowed": False,
    "minimum_refresh_interval": 3600,
    "maximum_refresh_interval": 60,
}
KEPT_VALID = {
    "auto_refresh_allowed": False,
    "minimum_refresh_interval": 60,
    "maximum_refresh_interval": 3600,
}
ALLOW_ONLY = {"auto_refresh_allowed": True}


def post_import(client: Any, kind: str, dashboard: dict[str, Any]) -> Any:
    """Post a one-dashboard bundle with overwrite."""
    with (
        patch.object(security_manager, "can_access_dashboard", return_value=True),
        patch.object(security_manager, "is_editor", return_value=True),
    ):
        return _post_import(client, kind, dashboard)


def _post_import(client: Any, kind: str, dashboard: dict[str, Any]) -> Any:
    if kind == "assets":
        return client.post(
            "/api/v1/assets/import/",
            data={"bundle": (bundle("assets", dashboard), "export.zip")},
            content_type="multipart/form-data",
        )
    return client.post(
        "/api/v1/dashboard/import/",
        data={
            "formData": (bundle("Dashboard", dashboard), "export.zip"),
            "overwrite": "true",
        },
        content_type="multipart/form-data",
    )


@pytest.mark.parametrize("kind", ["dashboard", "assets"])
def test_import_allow_only_policy_restores_and_rechecks_the_kept_limits(
    kind: str, schema: Session, client: Any, full_api_access: None
) -> None:
    """An imported "allow" without limits keeps the overwritten dashboard's ones."""
    dashboard = import_dashboard(config(KEPT_INVERTED), ignore_permissions=True)
    db.session.commit()

    response = post_import(client, kind, config(ALLOW_ONLY))
    assert response.status_code == 422
    assert response.json["errors"][0]["extra"][FILE]["metadata"] == {
        f"auto_refresh_policy.{key}": [
            "Shortest interval must be shorter than or equal to the longest interval."
        ]
        for key in ("minimum_refresh_interval", "maximum_refresh_interval")
    }
    db.session.refresh(dashboard)
    assert dashboard.params_dict["auto_refresh_policy"] == KEPT_INVERTED

    dashboard.json_metadata = json.dumps({"auto_refresh_policy": KEPT_VALID})
    db.session.commit()
    assert post_import(client, kind, config(ALLOW_ONLY)).status_code == 200
    db.session.refresh(dashboard)
    assert dashboard.params_dict["auto_refresh_policy"] == {
        **KEPT_VALID,
        "auto_refresh_allowed": True,
    }

    cleared = {**ALLOW_ONLY, "minimum_refresh_interval": None}
    assert post_import(client, kind, config(cleared)).status_code == 200
    db.session.refresh(dashboard)
    assert dashboard.params_dict["auto_refresh_policy"] == {
        **cleared,
        "maximum_refresh_interval": 3600,
    }


def test_import_allow_only_policy_replaces_the_kept_limits_with_the_flag_off(
    schema: Session, client: Any, full_api_access: None, disable_policy: None
) -> None:
    """With the flag off an imported policy replaces the stored one as before."""
    dashboard = import_dashboard(config(KEPT_INVERTED), ignore_permissions=True)
    db.session.commit()

    assert post_import(client, "dashboard", config(ALLOW_ONLY)).status_code == 200
    db.session.refresh(dashboard)
    assert dashboard.params_dict["auto_refresh_policy"] == ALLOW_ONLY


@pytest.mark.parametrize("kind", ["dashboard", "assets"])
def test_import_refuses_a_bound_the_admin_removed_new_or_overwritten(
    kind: str,
    schema: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A bundle with a bound the admin removed is refused with the list message,
    whether it creates a dashboard or overwrites one that keeps that bound."""
    six_hours = {"auto_refresh_allowed": True, "maximum_refresh_interval": 21600}
    mocker.patch.dict(
        current_app.config,
        {"DASHBOARD_AUTO_REFRESH_INTERVALS": [[v, str(v)] for v in [0, 60, 300, 3600]]},
    )
    expected = {
        "auto_refresh_policy.maximum_refresh_interval": [
            "6 hours isn't a standard interval. Select one from the list."
        ]
    }

    response = post_import(client, kind, config(six_hours, 300))
    assert response.status_code == 422
    assert response.json["errors"][0]["extra"][FILE]["metadata"] == expected
    assert db.session.query(Dashboard).count() == 0

    mocker.patch.dict(
        current_app.config, {"DASHBOARD_AUTO_REFRESH_INTERVALS": [[21600, "6h"]]}
    )
    dashboard = import_dashboard(config(six_hours, 0), ignore_permissions=True)
    db.session.commit()
    mocker.patch.dict(
        current_app.config,
        {"DASHBOARD_AUTO_REFRESH_INTERVALS": [[v, str(v)] for v in [0, 60, 300, 3600]]},
    )

    response = post_import(client, kind, config(six_hours, 0))
    assert response.status_code == 422
    assert response.json["errors"][0]["extra"][FILE]["metadata"] == expected
    db.session.refresh(dashboard)
    assert dashboard.params_dict["auto_refresh_policy"] == six_hours


NEW_UUID = "a1b2c3d4-0000-4000-8000-000000000001"


@pytest.mark.parametrize("kind", ["dashboard", "assets"])
@pytest.mark.parametrize("match", ["uuid", "slug"])
def test_import_empty_policy_keeps_the_limits_of_the_dashboard_it_overwrites(
    kind: str, match: str, schema: Session, client: Any, full_api_access: None
) -> None:
    """An overwrite matched by UUID or by slug keeps the stored limits an
    imported empty policy leaves out, and checks the merged policy again."""
    dashboard = import_dashboard(
        {**config(KEPT_INVERTED), "slug": "kept"}, ignore_permissions=True
    )
    db.session.commit()
    incoming = {**config({}), "slug": "kept"}
    if match == "slug":
        incoming["uuid"] = NEW_UUID

    response = post_import(client, kind, incoming)
    assert response.status_code == 422
    assert response.json["errors"][0]["extra"][FILE]["metadata"] == {
        f"auto_refresh_policy.{key}": [
            "Shortest interval must be shorter than or equal to the longest interval."
        ]
        for key in ("minimum_refresh_interval", "maximum_refresh_interval")
    }
    db.session.refresh(dashboard)
    assert dashboard.params_dict["auto_refresh_policy"] == KEPT_INVERTED

    dashboard.json_metadata = json.dumps({"auto_refresh_policy": KEPT_VALID})
    db.session.commit()
    assert post_import(client, kind, incoming).status_code == 200
    db.session.refresh(dashboard)
    assert db.session.query(Dashboard).count() == 1
    assert dashboard.params_dict["auto_refresh_policy"] == {
        "minimum_refresh_interval": 60,
        "maximum_refresh_interval": 3600,
    }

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
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from flask import current_app
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db, security_manager
from superset.commands.dashboard.importers.v0 import ImportDashboardsCommand
from superset.commands.exceptions import CommandInvalidError
from superset.connectors.sqla.models import SqlaTable
from superset.models.core import Log
from superset.models.dashboard import Dashboard
from superset.utils import json

POLICY = {"minimum_refresh_interval": 30}
FILE = "dashboard_export.json"
MIN_MAX = "Shortest interval must be shorter than or equal to the longest interval."


def export(policy: Any = None, frequency: Any = 0, with_dataset: bool = False) -> str:
    """Export."""
    metadata: dict[str, Any] = {"refresh_frequency": frequency, "remote_id": 1}
    if policy is not None:
        metadata["auto_refresh_policy"] = policy
    return json.dumps(
        {
            "dashboards": [
                {
                    "__Dashboard__": {
                        "id": 1,
                        "dashboard_title": "Imported",
                        "json_metadata": json.dumps(metadata),
                        "position_json": None,
                        "slices": [],
                    }
                }
            ],
            "datasources": [
                {
                    "__SqlaTable__": {
                        "table_name": "never_imported",
                        "params": json.dumps({"remote_id": 3, "database_name": "x"}),
                        "columns": [],
                        "metrics": [],
                    }
                }
            ]
            if with_dataset
            else [],
        }
    )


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


@pytest.mark.parametrize(
    "limit, bound, message",
    [
        (0, 45, "45 seconds isn't a standard interval. Select one from the list."),
        (
            300,
            60,
            "The interval must be at least the administrator's minimum of 5 minutes.",
        ),
    ],
)
def test_v0_rejects_an_invalid_policy_before_writing(
    schema: Session, mocker: MockerFixture, limit: int, bound: int, message: str
) -> None:
    """Check v0 rejects an invalid policy before writing."""
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": limit}
    )
    bad = {"minimum_refresh_interval": bound}
    with pytest.raises(CommandInvalidError) as excinfo:
        ImportDashboardsCommand({FILE: export(bad, 300, with_dataset=True)}).run()

    assert excinfo.value.normalized_messages() == {
        FILE: {
            "json_metadata": {
                "auto_refresh_policy.minimum_refresh_interval": [message],
            }
        }
    }
    assert db.session.query(Dashboard).count() == 0
    assert db.session.query(SqlaTable).count() == 0


@pytest.mark.parametrize("policy", [None, {}])
def test_v0_without_policy_or_valid_policy_imports(
    schema: Session, policy: Any
) -> None:
    """Check v0 without policy or valid policy imports."""
    frequency = 45 if policy is None else 60
    ImportDashboardsCommand({FILE: export(policy, frequency)}).run()
    metadata = json.loads(db.session.query(Dashboard).one().json_metadata)
    assert metadata["refresh_frequency"] == frequency
    assert metadata.get("auto_refresh_policy") == policy


def test_v0_format_is_not_exposed_by_http(
    schema: Session, client: Any, full_api_access: None
) -> None:
    """Check v0 format is not exposed by http."""
    bad = {"auto_refresh_allowed": False}
    response = client.post(
        "/api/v1/dashboard/import/",
        data={"formData": (BytesIO(export(bad, 60, True).encode()), FILE)},
        content_type="multipart/form-data",
    )
    assert response.status_code == 422
    assert db.session.query(Dashboard).count() == 0
    assert db.session.query(SqlaTable).count() == 0


def test_v0_history_rows(schema: Session) -> None:
    """Check v0 history rows."""
    ImportDashboardsCommand({FILE: export(POLICY, 60)}).run()
    ImportDashboardsCommand({FILE: export(POLICY, 30)}).run()
    ImportDashboardsCommand({FILE: export()}).run()

    dashboard_id = db.session.query(Dashboard).one().id
    assert history() == [
        {
            "dashboard_id": dashboard_id,
            "old": None,
            "new": POLICY,
            "source": "import_v0",
        },
        {
            "dashboard_id": dashboard_id,
            "old": POLICY,
            "new": None,
            "source": "import_v0",
        },
    ]


@pytest.fixture(autouse=True)
def enable_policy(mocker: MockerFixture) -> None:
    """Enable policy enforcement for the policy contract tests."""
    from superset.extensions import feature_flag_manager

    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": True}
    )


@pytest.fixture
def disable_policy(mocker: MockerFixture) -> None:
    """Turn the feature flag off."""
    from superset.extensions import feature_flag_manager

    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": False}
    )


def test_flag_off_import_rejects_a_malformed_policy(
    schema: Session, disable_policy: None
) -> None:
    """With the flag off a malformed policy is refused before writing."""
    with pytest.raises(CommandInvalidError) as excinfo:
        ImportDashboardsCommand({FILE: export("invalid", 45, with_dataset=True)}).run()
    assert excinfo.value.normalized_messages() == {
        FILE: {
            "json_metadata": {
                "auto_refresh_policy": [
                    "Auto-refresh policy must be an object with auto_refresh_allowed, "
                    "minimum_refresh_interval and maximum_refresh_interval."
                ],
            }
        }
    }
    assert db.session.query(Dashboard).count() == 0
    assert db.session.query(SqlaTable).count() == 0
    assert history() == []


def test_flag_off_import_stores_a_well_formed_policy_unchecked(
    schema: Session, disable_policy: None
) -> None:
    """With the flag off a well-formed policy is imported without rules or history."""
    bad = {"minimum_refresh_interval": 45}
    ImportDashboardsCommand({FILE: export(bad, 10)}).run()
    assert db.session.query(Dashboard).one().params_dict["auto_refresh_policy"] == bad
    assert history() == []


def test_flag_off_import_leaves_malformed_entries_to_the_importer(
    schema: Session, disable_policy: None
) -> None:
    """With the flag off entries without readable metadata aren't refused here."""
    ImportDashboardsCommand(
        {FILE: json.dumps({"dashboards": [{"__Dashboard__": {"json_metadata": "["}}]})}
    ).validate()


@pytest.mark.parametrize(
    "entry",
    [
        "invalid",
        1,
        [],
        {"__Dashboard__": "invalid"},
        {"__Dashboard__": {"json_metadata": "{"}},
        {"__Dashboard__": {"json_metadata": "[]"}},
    ],
)
def test_v0_malformed_dashboard_is_a_validation_error(
    schema: Session, entry: Any
) -> None:
    """Malformed legacy entries fail validation before any writes."""
    with pytest.raises(CommandInvalidError) as excinfo:
        ImportDashboardsCommand({FILE: json.dumps({"dashboards": [entry]})}).validate()
    assert excinfo.value.normalized_messages() == {
        FILE: {"json_metadata": {"json_metadata": ["Invalid dashboard metadata."]}}
    }
    assert db.session.query(Dashboard).count() == 0


def test_v0_allow_only_policy_restores_and_rechecks_the_kept_limits(
    schema: Session,
) -> None:
    """A re-imported "allow" without limits keeps the overwritten dashboard's."""
    ImportDashboardsCommand({FILE: export({})}).run()
    dashboard = db.session.query(Dashboard).one()
    kept = {
        "auto_refresh_allowed": False,
        "minimum_refresh_interval": 3600,
        "maximum_refresh_interval": 60,
    }
    dashboard.json_metadata = json.dumps({"remote_id": 1, "auto_refresh_policy": kept})
    db.session.commit()

    with pytest.raises(CommandInvalidError) as excinfo:
        ImportDashboardsCommand({FILE: export({"auto_refresh_allowed": True})}).run()
    assert excinfo.value.normalized_messages() == {
        "json_metadata": {
            "auto_refresh_policy.minimum_refresh_interval": [MIN_MAX],
            "auto_refresh_policy.maximum_refresh_interval": [MIN_MAX],
        }
    }
    db.session.refresh(dashboard)
    assert dashboard.params_dict["auto_refresh_policy"] == kept

    kept.update(minimum_refresh_interval=60, maximum_refresh_interval=3600)
    dashboard.json_metadata = json.dumps({"remote_id": 1, "auto_refresh_policy": kept})
    db.session.commit()
    ImportDashboardsCommand({FILE: export({"auto_refresh_allowed": True})}).run()
    db.session.refresh(dashboard)
    assert dashboard.params_dict["auto_refresh_policy"] == {
        **kept,
        "auto_refresh_allowed": True,
    }


def test_legacy_import_cli_prints_the_field_errors(
    schema: Session, tmp_path: Path
) -> None:
    """The CLI prints the refusal and each field error, not only a traceback."""
    from superset.cli.importexport import legacy_import_dashboards

    path = tmp_path / FILE
    path.write_text(export({"auto_refresh_allowed": False}, 60))

    result = CliRunner().invoke(legacy_import_dashboards, ["-p", str(path)])

    assert result.exit_code == 1
    assert "Error importing dashboard" in result.output
    assert f"{FILE}.json_metadata.refresh_frequency: " in result.output
    assert db.session.query(Dashboard).count() == 0


def test_legacy_import_cli_over_an_existing_dashboard_prints_the_field_errors(
    schema: Session, tmp_path: Path
) -> None:
    """An import over an existing dashboard, whose policy is combined with the
    stored one, prints its refusal and field errors too."""
    from superset.cli.importexport import legacy_import_dashboards

    ImportDashboardsCommand({FILE: export({})}).run()
    dashboard = db.session.query(Dashboard).one()
    kept = {
        "auto_refresh_allowed": False,
        "minimum_refresh_interval": 3600,
        "maximum_refresh_interval": 60,
    }
    dashboard.json_metadata = json.dumps({"remote_id": 1, "auto_refresh_policy": kept})
    db.session.commit()
    path = tmp_path / FILE
    path.write_text(export({"auto_refresh_allowed": True}))

    result = CliRunner().invoke(legacy_import_dashboards, ["-p", str(path)])

    assert result.exit_code == 1
    assert "Error importing dashboard" in result.output
    assert (
        f"json_metadata.auto_refresh_policy.minimum_refresh_interval: {MIN_MAX}"
    ) in result.output
    db.session.refresh(dashboard)
    assert dashboard.params_dict["auto_refresh_policy"] == kept

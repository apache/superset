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
# pylint: disable=import-outside-toplevel, unused-argument

from pathlib import Path

import pytest
from click.testing import CliRunner
from flask import current_app
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from superset import db
from superset.commands.dashboard.importers import v0
from superset.models.dashboard import Dashboard
from superset.semantic_layers.import_export import export_dashboard_references
from superset.time_range_limits.adjustments import TimeRangeAdjustmentsRequiredError
from superset.utils import json
from tests.fixtures.time_range_policy import days_policy
from tests.unit_tests.conftest import with_feature_flags

# A minimal unversioned dashboard export carrying an embedded dataset. The
# dataset object is enough to drive the datasets loop in ``import_dashboards``.
CONTENT_WITH_DATASET = json.dumps(
    {
        "datasources": [
            {
                "__SqlaTable__": {
                    "table_name": "sample_table",
                    "params": json.dumps({"remote_id": 1, "database_name": "main"}),
                }
            }
        ],
        "dashboards": [],
    }
)


def test_import_dashboards_requires_dataset_write(mocker: MockerFixture) -> None:
    """
    A user must hold dataset write permission to create/update the datasets
    embedded in a legacy dashboard export.
    """
    from superset import security_manager
    from superset.commands.exceptions import ImportFailedError

    mocker.patch.object(v0, "get_user", return_value=object())
    can_access = mocker.patch.object(security_manager, "can_access", return_value=False)
    import_dataset = mocker.patch.object(v0, "import_dataset")

    with pytest.raises(ImportFailedError):
        v0.import_dashboards(CONTENT_WITH_DATASET)

    can_access.assert_called_once_with("can_write", "Dataset")
    import_dataset.assert_not_called()


def test_import_dashboards_allows_dataset_write(mocker: MockerFixture) -> None:
    """
    A user holding dataset write permission proceeds to import the datasets.
    """
    from superset import security_manager

    mocker.patch.object(v0, "get_user", return_value=object())
    mocker.patch.object(security_manager, "can_access", return_value=True)
    import_dataset = mocker.patch.object(v0, "import_dataset", return_value=42)

    v0.import_dashboards(CONTENT_WITH_DATASET)

    import_dataset.assert_called_once()


def test_import_dashboards_skips_check_without_user(mocker: MockerFixture) -> None:
    """
    The command-line import paths run without a request user; the permission
    check is skipped so those paths keep working.
    """
    from superset import security_manager

    mocker.patch.object(v0, "get_user", return_value=None)
    can_access = mocker.patch.object(security_manager, "can_access")
    import_dataset = mocker.patch.object(v0, "import_dataset", return_value=42)

    v0.import_dashboards(CONTENT_WITH_DATASET)

    can_access.assert_not_called()
    import_dataset.assert_called_once()


def legacy_file(
    title: str, days: int, metadata_remote_id: int = 1234, remote_id: int = 1234
) -> str:
    metadata = {"remote_id": metadata_remote_id, "time_range_limits": days_policy(days)}
    return json.dumps(
        {
            "datasources": [],
            "dashboards": [
                {
                    "__Dashboard__": {
                        "id": remote_id,
                        "dashboard_title": title,
                        "json_metadata": json.dumps(metadata),
                    }
                }
            ],
        }
    )


def add_original(
    title: str = "Original", remote_id: int = 1234, days: int | None = 60
) -> str:
    """Commit an existing dashboard with ``remote_id`` and a ``days`` span
    limit (none if ``None``), and give its ``json_metadata``."""
    metadata: dict[str, object] = {"remote_id": remote_id}
    if days is not None:
        metadata["time_range_limits"] = days_policy(days)
    stored = json.dumps(metadata)
    db.session.add(Dashboard(dashboard_title=title, json_metadata=stored))
    db.session.commit()
    return stored


@pytest.fixture
def global_60_days(session: Session, mocker: MockerFixture) -> None:
    """The dashboards table, under a 60 day global span limit."""
    Dashboard.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": days_policy(60)})


@with_feature_flags(TIME_RANGE_LIMITS=True)
def test_legacy_import_lists_every_dashboard_before_clamping(
    global_60_days: None,
) -> None:
    contents: dict[str, str] = {}
    for remote_id in (1234, 5678):
        add_original(f"Original {remote_id}", remote_id, days=90)
        contents[f"dashboard_{remote_id}.json"] = legacy_file(
            f"Imported {remote_id}", 90, remote_id, remote_id
        )

    with pytest.raises(TimeRangeAdjustmentsRequiredError) as excinfo:
        v0.ImportDashboardsCommand(contents).run()

    assert excinfo.value.payload() == [
        {
            "kind": "time_range_limit",
            "dashboard": f"Imported {remote_id}",
            "dashboard_key": str(remote_id),
            "file": f"dashboard_{remote_id}.json",
            "name": f"Imported {remote_id}",
            "filter_id": None,
            "field": "max_span",
            "old": {"quantity": 90, "time_grain": "P1D"},
            "new": {"quantity": 60, "time_grain": "P1D"},
            "old_label": "90 days",
            "new_label": "60 days",
        }
        for remote_id in (1234, 5678)
    ]

    for adjust, titles, days in (
        (False, ["Original 1234", "Original 5678"], 90),
        (True, ["Imported 1234", "Imported 5678"], 60),
    ):
        if adjust:
            v0.ImportDashboardsCommand(contents, adjust_time_ranges=True).run()
        dashboards = db.session.query(Dashboard).order_by(Dashboard.id).all()
        assert [dashboard.dashboard_title for dashboard in dashboards] == titles
        assert all(
            dashboard.params_dict["time_range_limits"] == days_policy(days)
            for dashboard in dashboards
        )


@with_feature_flags(TIME_RANGE_LIMITS=True)
@pytest.mark.parametrize("consent", [False, True], ids=["ask", "cli-consent"])
@pytest.mark.parametrize(
    "stored_days,contents,asked_file,title",
    [
        # Over an existing dashboard whose stored limit an earlier import
        # already fitted, or that has none.
        (
            60,
            {"dashboard.json": legacy_file("Imported", 90)},
            "dashboard.json",
            "Imported",
        ),
        (
            None,
            {"dashboard.json": legacy_file("Imported", 90)},
            "dashboard.json",
            "Imported",
        ),
        # Two entries overwrite the same row; the second is looser and fits the
        # row the first leaves.
        (
            60,
            {
                "first.json": legacy_file("First", 30),
                "second.json": legacy_file("Second", 90),
            },
            "second.json",
            "Second",
        ),
        # The row is re-keyed from 1234 to 5678 and back inside the batch, so
        # the third entry overwrites that same row.
        (
            60,
            {
                "first.json": legacy_file("First", 30, metadata_remote_id=5678),
                "second.json": legacy_file(
                    "Second", 30, metadata_remote_id=1234, remote_id=5678
                ),
                "third.json": legacy_file("Third", 90),
            },
            "third.json",
            "Third",
        ),
    ],
    ids=["fitted", "none", "repeated-target", "re-key-chain"],
)
def test_legacy_import_over_an_existing_dashboard_fits_a_looser_entry(
    global_60_days: None,
    consent: bool,
    stored_days: int | None,
    contents: dict[str, str],
    asked_file: str,
    title: str,
) -> None:
    """A looser entry over an existing row asks, then fits, instead of refusing."""
    add_original(days=stored_days)

    if not consent:
        with pytest.raises(TimeRangeAdjustmentsRequiredError) as excinfo:
            v0.ImportDashboardsCommand(contents).run()
        assert [
            (item["file"], item["old_label"], item["new_label"])
            for item in excinfo.value.payload()
        ] == [(asked_file, "90 days", "60 days")]
        assert db.session.query(Dashboard).one().dashboard_title == "Original"
        return

    v0.ImportDashboardsCommand(contents, adjust_time_ranges=True).run()

    dashboard = db.session.query(Dashboard).one()
    assert dashboard.dashboard_title == title
    assert dashboard.params_dict["time_range_limits"] == days_policy(60)


@with_feature_flags(TIME_RANGE_LIMITS=True)
@pytest.mark.parametrize(
    "existing,first_remote_id",
    [(False, 1234), (True, 5678)],
    ids=["created-by-the-batch", "re-keyed-by-the-first-entry"],
)
def test_legacy_import_looser_entry_on_a_new_row_is_refused(
    global_60_days: None, existing: bool, first_remote_id: int
) -> None:
    """A looser entry whose row the import creates is refused: the row doesn't
    exist yet, or an earlier entry takes its remote id away, so the second entry
    writes a new row."""
    from superset.commands.exceptions import CommandInvalidError

    if existing:
        add_original(days=None)
    before = db.session.query(Dashboard).count()
    contents = {
        "first.json": legacy_file("First", 30, metadata_remote_id=first_remote_id),
        "second.json": legacy_file("Second", 90),
    }

    for adjust in (False, True):
        with pytest.raises(CommandInvalidError) as excinfo:
            v0.ImportDashboardsCommand(contents, adjust_time_ranges=adjust).run()
        assert not isinstance(excinfo.value, TimeRangeAdjustmentsRequiredError)
        assert excinfo.value.normalized_messages() == {
            "second.json": {
                "dashboards": {
                    0: {
                        "json_metadata": {
                            "time_range_limits.max_span.quantity": [
                                "Dashboard maximum span must be 60 days or less."
                            ]
                        }
                    }
                }
            }
        }
        assert db.session.query(Dashboard).count() == before


def cli_import(tmp_path: Path, name: str, content: str) -> str:
    """Run the legacy CLI import on one file; it fails, and give its output."""
    from superset.cli.importexport import legacy_import_dashboards

    path = tmp_path / name
    path.write_text(content)
    result = CliRunner().invoke(legacy_import_dashboards, ["-p", str(path)])
    assert result.exit_code == 1
    return result.output


def with_policy_changes(content: str, **changes: object) -> str:
    """``content`` with ``changes`` made to its dashboard's policy."""
    loaded = json.loads(content)
    dashboard = loaded["dashboards"][0]["__Dashboard__"]
    metadata = json.loads(dashboard["json_metadata"])
    metadata["time_range_limits"].update(changes)
    dashboard["json_metadata"] = json.dumps(metadata)
    return json.dumps(loaded)


@with_feature_flags(TIME_RANGE_LIMITS=True)
@pytest.mark.parametrize(
    "quantity,message",
    [
        (90, "Dashboard maximum span must be 60 days or less."),
        ("ninety", "max_span.quantity: must be a whole number from 1 to 9999"),
    ],
    ids=["looser", "malformed"],
)
def test_legacy_import_cli_prints_the_field_errors(
    global_60_days: None, tmp_path: Path, quantity: object, message: str
) -> None:
    """The CLI prints the refusal and each field error, not only a traceback."""
    content = with_policy_changes(
        legacy_file("Looser", 90),
        max_span={"quantity": quantity, "time_grain": "P1D"},
    )

    output = cli_import(tmp_path, "looser.json", content)

    assert "Error importing dashboard" in output
    assert (
        "looser.json.dashboards.0.json_metadata.time_range_limits.max_span.quantity: "
        f"{message}"
    ) in output
    assert db.session.query(Dashboard).count() == 0


@with_feature_flags(TIME_RANGE_LIMITS=True)
@pytest.mark.parametrize(
    "look_back,line",
    [
        (
            {"quantity": 5, "time_grain": "P1D"},
            "existing.json.dashboards.0.json_metadata.time_range_limits."
            "max_look_forward.quantity: Look-back and look-forward can't both be "
            "0: no time range would fit.",
        ),
        (
            {"quantity": "five", "time_grain": "P1D"},
            "existing.json.dashboards.0.json_metadata.time_range_limits."
            "max_look_back.quantity: max_look_back.quantity: must be a whole "
            "number from 0 to 9999",
        ),
    ],
    ids=["combined", "malformed"],
)
def test_legacy_import_cli_over_an_existing_dashboard_prints_the_field_errors(
    session: Session,
    mocker: MockerFixture,
    tmp_path: Path,
    look_back: dict[str, object],
    line: str,
) -> None:
    """An import over an existing dashboard, whose policy is combined with the
    stored one, prints its refusal and field errors too."""
    Dashboard.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    global_limits = {
        **days_policy(60),
        "max_look_back": {"quantity": 0, "time_grain": "P1D"},
        "max_look_forward": {"quantity": 30, "time_grain": "P1D"},
    }
    mocker.patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": global_limits})
    stored = json.dumps({"remote_id": 1234, "time_range_limits": global_limits})
    db.session.add(Dashboard(dashboard_title="Original", json_metadata=stored))
    db.session.commit()
    content = with_policy_changes(
        legacy_file("Existing", 60),
        max_look_back=look_back,
        max_look_forward={"quantity": 0, "time_grain": "P1D"},
    )

    output = cli_import(tmp_path, "existing.json", content)

    assert "Error importing dashboard" in output
    assert line in output
    assert db.session.query(Dashboard).one().json_metadata == stored


@with_feature_flags(TIME_RANGE_LIMITS=True)
def test_legacy_import_cli_over_an_existing_dashboard_prints_the_consent_hint(
    global_60_days: None, tmp_path: Path
) -> None:
    """A looser file over an existing dashboard asks for consent: the CLI prints
    the changes and the flag that agrees to them."""
    stored = add_original()

    output = cli_import(tmp_path, "looser.json", legacy_file("Looser", 90))

    assert "90 days" in output
    assert "Run the command again with --adjust-time-ranges." in output
    assert db.session.query(Dashboard).one().json_metadata == stored


def test_legacy_import_accepts_null_filter_targets(session: Session) -> None:
    """A native filter with ``"targets": null`` imports like one with none.

    ``legacy-export-dashboards`` writes such filters as they are stored.
    """
    Dashboard.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    metadata = {
        "remote_id": 1234,
        "native_filter_configuration": [{"id": "NATIVE_FILTER-1", "targets": None}],
    }
    content = json.dumps(
        {
            "datasources": [],
            "dashboards": [
                {
                    "__Dashboard__": {
                        "id": 1234,
                        "dashboard_title": "Null targets",
                        "json_metadata": json.dumps(metadata),
                        "position_json": "{}",
                    }
                }
            ],
        }
    )

    v0.import_dashboards(content)

    dashboard = db.session.query(Dashboard).one()
    assert dashboard.dashboard_title == "Null targets"
    (native_filter,) = dashboard.params_dict["native_filter_configuration"]
    assert native_filter["targets"] is None


@pytest.mark.parametrize("mapping", [{7: 23}, {}])
def test_legacy_import_distinguishes_filter_sources(
    session: Session, mapping: dict[int, int], caplog: pytest.LogCaptureFixture
) -> None:
    """Older exports can carry a view id alongside a table with the same id."""
    Dashboard.metadata.create_all(session.get_bind())
    dashboard: Dashboard = Dashboard(
        id=1234,
        dashboard_title="Sales",
        position_json="{}",
        json_metadata=json.dumps(
            {
                "native_filter_configuration": [
                    {
                        "id": "location",
                        "cascadeParentIds": ["date"],
                        "defaultDataMask": {"filterState": {"value": "West"}},
                        "targets": [
                            {"datasetId": 7, "datasourceType": "semantic_view"},
                            {"datasetId": 7, "datasourceType": "table"},
                        ],
                    },
                    {
                        "id": "date",
                        "filterType": "filter_time",
                        "targets": [{"datasourceType": "semantic_view"}],
                    },
                    {"id": "global", "filterType": "filter_time", "targets": []},
                ],
                "chart_customization_config": [
                    {
                        "id": "display",
                        "targets": [
                            {"datasetId": 7, "datasourceType": "semantic_view"},
                            {"datasetId": 7},
                        ],
                    }
                ],
            }
        ),
    )
    v0.import_dashboard(dashboard, dataset_id_mapping=mapping)
    imported: Dashboard = db.session.query(Dashboard).one()
    # The next ZIP export must not encounter a view with a missing id.
    export_dashboard_references(imported.params_dict)
    assert imported.params_dict["native_filter_configuration"] == [
        {
            "id": "location",
            "cascadeParentIds": [],
            "targets": [{"datasetId": mapping.get(7, 7), "datasourceType": "table"}],
        },
        {"id": "global", "filterType": "filter_time", "targets": []},
    ]
    assert imported.params_dict["chart_customization_config"] == [
        {"id": "display", "targets": [{"datasetId": mapping.get(7, 7)}]}
    ]
    assert "location" in caplog.text
    assert "semantic_view" in caplog.text

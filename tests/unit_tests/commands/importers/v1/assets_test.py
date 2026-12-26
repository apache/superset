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
import logging
from typing import Any, cast

import pytest
import yaml
from marshmallow.exceptions import ValidationError
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session
from sqlalchemy.sql import select

from superset.time_range_limits.adjustments import TimeRangeAdjustmentsRequiredError
from superset.utils import json
from tests.fixtures.time_range_policy import DEMO_GLOBAL, set_limits_flag, span_policy
from tests.unit_tests.fixtures.assets_configs import (
    charts_config_1,
    charts_config_2,
    dashboards_config_1,
    dashboards_config_2,
    databases_config,
    datasets_config,
)

saved_queries_config: dict[str, Any] = {
    "queries/examples/my_query.yaml": {
        "schema": "main",
        "label": "My saved query",
        "description": None,
        "sql": "SELECT 1",
        "uuid": "e3e4f1f0-5c9d-4a4c-a4e4-0000000000aa",
        "version": "1.0.0",
        "database_uuid": "a2dc77af-e654-49bb-b321-40f6b559a1ee",
    },
}


def test_import_new_assets(mocker: MockerFixture, session: Session) -> None:
    """
    Test that all new assets are imported correctly.
    """
    from superset import db, security_manager
    from superset.commands.importers.v1.assets import (
        feature_flag_manager,
        ImportAssetsCommand,
    )
    from superset.models.dashboard import dashboard_slices
    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(feature_flag_manager, "is_feature_enabled", return_value=True)

    engine = db.session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member
    configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(dashboards_config_1),
    }
    expected_number_of_dashboards = len(dashboards_config_1)
    expected_number_of_charts = len(charts_config_1)

    ImportAssetsCommand._import(configs)
    dashboard_ids = db.session.scalars(
        select(dashboard_slices.c.dashboard_id).distinct()
    ).all()
    chart_ids = db.session.scalars(select(dashboard_slices.c.slice_id)).all()

    assert len(chart_ids) == expected_number_of_charts
    assert len(dashboard_ids) == expected_number_of_dashboards


def test_import_adds_dashboard_charts(mocker: MockerFixture, session: Session) -> None:
    """
    Test that existing dashboards are updated with new charts.
    """
    from superset import db, security_manager
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.dashboard import dashboard_slices
    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member
    base_configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_2),
        **copy.deepcopy(dashboards_config_2),
    }
    new_configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(dashboards_config_1),
    }
    expected_number_of_dashboards = len(dashboards_config_1)
    expected_number_of_charts = len(charts_config_1)

    ImportAssetsCommand._import(base_configs)
    ImportAssetsCommand._import(new_configs)
    dashboard_ids = db.session.scalars(
        select(dashboard_slices.c.dashboard_id).distinct()
    ).all()
    chart_ids = db.session.scalars(select(dashboard_slices.c.slice_id)).all()

    assert len(chart_ids) == expected_number_of_charts
    assert len(dashboard_ids) == expected_number_of_dashboards


def test_import_assets_imports_tags(mocker: MockerFixture, session: Session) -> None:
    """
    Test that tags on charts and dashboards are imported when importing assets
    via ``ImportAssetsCommand`` (the code path used by the CLI ``sync native``
    command). Previously tags were silently dropped for the CLI path.
    """
    from superset import db, security_manager
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.extensions import feature_flag_manager
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.tags.models import Tag, TaggedObject

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(feature_flag_manager, "is_feature_enabled", return_value=True)

    engine = db.session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member
    Tag.metadata.create_all(engine)  # pylint: disable=no-member

    charts_with_tags = copy.deepcopy(charts_config_1)
    for chart_config in charts_with_tags.values():
        chart_config["tags"] = ["chart_tag"]

    dashboards_with_tags = copy.deepcopy(dashboards_config_1)
    for dashboard_config in dashboards_with_tags.values():
        dashboard_config["tags"] = ["dashboard_tag"]

    configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **charts_with_tags,
        **dashboards_with_tags,
    }
    contents = {
        "tags.yaml": yaml.dump(
            {
                "tags": [
                    {"tag_name": "chart_tag", "description": "Tag for charts"},
                    {
                        "tag_name": "dashboard_tag",
                        "description": "Tag for dashboards",
                    },
                ]
            }
        )
    }

    ImportAssetsCommand._import(configs, contents=contents)

    chart_uuids = {
        cast(str, cast(dict[str, Any], config)["uuid"])
        for config in charts_with_tags.values()
    }
    imported_charts = (
        db.session.query(Slice).filter(cast(Any, Slice.uuid).in_(chart_uuids)).all()
    )
    assert len(imported_charts) == len(chart_uuids)
    for chart in imported_charts:
        assocs = (
            db.session.query(TaggedObject)
            .filter_by(object_id=chart.id, object_type="chart")
            .all()
        )
        assert len(assocs) == 1
        assert assocs[0].tag.name == "chart_tag"

    dashboard_uuids = {
        cast(str, cast(dict[str, Any], config)["uuid"])
        for config in dashboards_with_tags.values()
    }
    imported_dashboards = (
        db.session.query(Dashboard)
        .filter(cast(Any, Dashboard.uuid).in_(dashboard_uuids))
        .all()
    )
    assert len(imported_dashboards) == len(dashboard_uuids)
    for dashboard in imported_dashboards:
        assocs = (
            db.session.query(TaggedObject)
            .filter_by(object_id=dashboard.id, object_type="dashboard")
            .all()
        )
        assert len(assocs) == 1
        assert assocs[0].tag.name == "dashboard_tag"


def test_import_assets_skips_tags_when_feature_disabled(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Test that tag import is skipped when the ``TAGGING_SYSTEM`` feature flag
    is disabled, even when the configs include tags.
    """
    from superset import db, security_manager
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.extensions import feature_flag_manager
    from superset.models.slice import Slice
    from superset.tags.models import Tag, TaggedObject

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(feature_flag_manager, "is_feature_enabled", return_value=False)

    engine = db.session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member
    Tag.metadata.create_all(engine)  # pylint: disable=no-member

    charts_with_tags = copy.deepcopy(charts_config_1)
    for chart_config in charts_with_tags.values():
        chart_config["tags"] = ["chart_tag"]

    configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **charts_with_tags,
        **copy.deepcopy(dashboards_config_1),
    }

    ImportAssetsCommand._import(configs)

    assert db.session.query(TaggedObject).count() == 0


def test_import_overwrite_defaults_to_true(session: Session) -> None:
    """
    ``ImportAssetsCommand.overwrite`` defaults to ``True`` for backwards
    compatibility — historically the command always overwrote existing assets.
    """
    from superset.commands.importers.v1.assets import ImportAssetsCommand

    command = ImportAssetsCommand({})
    assert command.overwrite is True

    explicit_false = ImportAssetsCommand({}, overwrite=False)
    assert explicit_false.overwrite is False


def test_import_threads_overwrite_flag(mocker: MockerFixture, session: Session) -> None:
    """
    ``overwrite`` must be threaded through to ``import_database``,
    ``import_saved_query``, ``import_dataset``, ``import_chart`` and
    ``import_dashboard``. Previously these were hard-coded to ``overwrite=True``
    which caused the API flag to be ignored.
    """
    from superset import security_manager
    from superset.commands.importers.v1 import assets as assets_module
    from superset.commands.importers.v1.assets import ImportAssetsCommand

    mocker.patch.object(security_manager, "can_access", return_value=True)

    mocked_db = mocker.patch.object(assets_module, "import_database")
    mocked_db.return_value.uuid = "a2dc77af-e654-49bb-b321-40f6b559a1ee"
    mocked_db.return_value.id = 1
    mocked_ds = mocker.patch.object(assets_module, "import_dataset")
    mocked_ds.return_value.uuid = "53d47c0c-c03d-47f0-b9ac-81225f808283"
    mocked_ds.return_value.id = 1
    mocked_ds.return_value.datasource_type = "table"
    mocked_ds.return_value.table_name = "video_game_sales"
    mocked_chart = mocker.patch(
        "superset.commands.chart.importers.v1.utils.import_chart"
    )
    mocked_chart.return_value.viz_type = "table"
    mocked_dash = mocker.patch.object(assets_module, "import_dashboard")
    mocked_dash.return_value = (mocker.Mock(), [])
    mocker.patch.object(assets_module, "find_chart_uuids", return_value=[])
    mocker.patch.object(assets_module, "update_id_refs", side_effect=lambda c, *_: c)
    mocker.patch.object(assets_module, "migrate_dashboard")
    # tag import isn't under test here; mock it out so this test doesn't
    # depend on the TAGGING_SYSTEM feature flag default or a real tag table
    mocker.patch.object(assets_module, "import_tag")
    mocker.patch("superset.db.session.execute")

    configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(dashboards_config_1),
    }

    ImportAssetsCommand._import(configs, overwrite=False)

    assert mocked_db.called
    for call in mocked_db.call_args_list:
        assert call.kwargs["overwrite"] is False
    for call in mocked_ds.call_args_list:
        assert call.kwargs["overwrite"] is False
    for call in mocked_chart.call_args_list:
        assert call.kwargs["overwrite"] is False
    for call in mocked_dash.call_args_list:
        assert call.kwargs["overwrite"] is False


def test_prevent_overwrite_flags_existing_assets(
    mocker: MockerFixture, session: Session
) -> None:
    """
    With ``overwrite=False``, ``_prevent_overwrite_existing_assets`` must
    surface a clear ``ValidationError`` for each asset whose UUID already
    exists in the database.
    """
    from superset import db, security_manager
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)
    engine = db.session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member

    # seed the database with the fixture assets
    seed_configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(dashboards_config_1),
    }
    ImportAssetsCommand._import(seed_configs)

    command = ImportAssetsCommand({}, overwrite=False)
    command._configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(dashboards_config_1),
    }

    exceptions: list[ValidationError] = []
    command._prevent_overwrite_existing_assets(exceptions)

    # one exception for each of the seeded assets (db + datasets + charts + dashboards)
    expected_count = (
        len(databases_config)
        + len(datasets_config)
        + len(charts_config_1)
        + len(dashboards_config_1)
    )
    assert len(exceptions) == expected_count
    for exc in exceptions:
        assert isinstance(exc, ValidationError)
        [(_, message)] = exc.messages.items()
        assert "already exists" in message
        assert "`overwrite=true` was not passed" in message


def test_prevent_overwrite_allows_new_assets(
    mocker: MockerFixture, session: Session
) -> None:
    """
    With ``overwrite=False`` and no conflicting UUIDs in the database, the
    validation step must not raise.
    """
    from superset import db, security_manager
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)
    engine = db.session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member

    command = ImportAssetsCommand({}, overwrite=False)
    command._configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(dashboards_config_1),
    }

    exceptions: list[ValidationError] = []
    command._prevent_overwrite_existing_assets(exceptions)

    assert exceptions == []


def test_prevent_overwrite_noop_when_overwrite_true(
    mocker: MockerFixture, session: Session
) -> None:
    """
    With ``overwrite=True`` (the default) the "already exists" validation must
    be a no-op even when assets exist in the database — this preserves the
    historical behavior.
    """
    from superset import db, security_manager
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)
    engine = db.session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member

    seed_configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(dashboards_config_1),
    }
    ImportAssetsCommand._import(seed_configs)

    command = ImportAssetsCommand({})  # overwrite defaults to True
    command._configs = copy.deepcopy(seed_configs)

    exceptions: list[ValidationError] = []
    command._prevent_overwrite_existing_assets(exceptions)

    assert exceptions == []


def test_prevent_overwrite_flags_existing_saved_queries(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Saved queries (``queries/`` prefix) must also be covered by the
    "already exists" validation when ``overwrite=False`` — otherwise
    ``import_saved_query`` silently returns existing rows and the endpoint
    would appear to succeed despite the conflict.
    """
    from superset import db, security_manager
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice
    from superset.models.sql_lab import SavedQuery

    mocker.patch.object(security_manager, "can_access", return_value=True)
    engine = db.session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member
    SavedQuery.metadata.create_all(engine)  # pylint: disable=no-member

    # seed a saved query with a UUID that matches the fixture below
    saved_query_uuid = next(iter(saved_queries_config.values()))["uuid"]
    db.session.add(SavedQuery(uuid=saved_query_uuid, label="seeded"))
    db.session.flush()

    command = ImportAssetsCommand({}, overwrite=False)
    command._configs = copy.deepcopy(saved_queries_config)

    exceptions: list[ValidationError] = []
    command._prevent_overwrite_existing_assets(exceptions)

    assert len(exceptions) == 1
    [(file_name, message)] = exceptions[0].messages.items()
    assert file_name.startswith("queries/")
    assert "SavedQuery already exists" in message


def test_prevent_overwrite_partial_conflict(
    mocker: MockerFixture, session: Session
) -> None:
    """
    When only some of the incoming assets already exist, validation must flag
    exactly the conflicting ones and leave brand-new assets untouched.
    """
    from superset import db, security_manager
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)
    engine = db.session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member

    # seed only databases + datasets; charts and dashboards stay new
    ImportAssetsCommand._import(
        {
            **copy.deepcopy(databases_config),
            **copy.deepcopy(datasets_config),
        }
    )

    command = ImportAssetsCommand({}, overwrite=False)
    command._configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(dashboards_config_1),
    }

    exceptions: list[ValidationError] = []
    command._prevent_overwrite_existing_assets(exceptions)

    flagged_files = {next(iter(exc.messages)) for exc in exceptions}
    assert flagged_files == set(databases_config) | set(datasets_config)


def test_prevent_overwrite_queries_only_bundle_uuids(
    mocker: MockerFixture, session: Session
) -> None:
    """
    The validation must scope its UUID lookup to the UUIDs present in the
    import bundle (one ``WHERE uuid IN (...)`` query per prefix that has
    incoming entries) and skip prefixes with no entries entirely. Otherwise
    every import with ``overwrite=false`` would scan all asset tables in
    full, regardless of bundle size.
    """
    from superset import db, security_manager
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.models.sql_lab import SavedQuery

    mocker.patch.object(security_manager, "can_access", return_value=True)
    engine = db.session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member
    SavedQuery.metadata.create_all(engine)  # pylint: disable=no-member

    # bundle only contains a database — no datasets/charts/dashboards/queries
    bundle = copy.deepcopy(databases_config)

    spy = mocker.spy(db.session, "query")

    command = ImportAssetsCommand({}, overwrite=False)
    command._configs = bundle
    exceptions: list[ValidationError] = []
    command._prevent_overwrite_existing_assets(exceptions)

    # exactly one UUID query — for the only prefix with bundle entries — and
    # it targets the Database UUID column. Empty-bundle prefixes (datasets/
    # charts/dashboards/queries) must not be queried at all, otherwise this
    # validation degrades to a full-table scan per asset type.
    queried_columns = [
        call.args[0]
        for call in spy.call_args_list
        if call.args and getattr(call.args[0], "key", None) == "uuid"
    ]
    assert len(queried_columns) == 1
    assert queried_columns[0].class_ is Database

    queried_models = {col.class_ for col in queried_columns}
    for model_cls in (SqlaTable, Slice, Dashboard, SavedQuery):
        assert model_cls not in queried_models

    # no row matches in an empty table, so no validation errors are raised
    assert exceptions == []


def test_import_without_write_permission_keeps_existing_dashboard_charts(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An import performed without write permission must not modify an existing
    dashboard's charts.

    ``import_dashboard`` returns an existing dashboard unchanged when the caller
    cannot write it; the bulk-assets chart-association rewrite must honor the
    same per-object write check rather than reassigning the dashboard's charts
    from the bundle position regardless of permission.
    """
    from superset import db, security_manager
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.dashboard import Dashboard, dashboard_slices
    from superset.models.slice import Slice

    engine = db.session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member

    base_configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(dashboards_config_1),
    }

    # Seed an existing dashboard (two charts) as a privileged caller.
    can_access = mocker.patch.object(security_manager, "can_access", return_value=True)
    ImportAssetsCommand._import(base_configs)
    # Two separate transactions, as production does (``run()`` is wrapped in
    # ``@transaction``); also avoids the dashboard_slices_version collision the
    # other mutation tests hit when add + remove share a Continuum transaction.
    db.session.commit()

    dashboard = (
        db.session.query(Dashboard)
        .filter_by(uuid="c7bc10f4-6a2d-7569-caae-bbc91864ee11")
        .one()
    )
    dashboard_id = dashboard.id
    original_slice_ids = {s.id for s in dashboard.slices}
    assert len(original_slice_ids) == 2

    # A caller WITHOUT dashboard write permission imports a sparse bundle whose
    # dashboard position drops one chart. The existing dashboard's charts must
    # be left untouched.
    can_access.return_value = False
    sparse_bundle = copy.deepcopy(dashboards_config_2)  # same uuid, one chart
    ImportAssetsCommand._import(sparse_bundle, sparse=True)

    remaining_slice_ids = set(
        db.session.scalars(
            select(dashboard_slices.c.slice_id).where(
                dashboard_slices.c.dashboard_id == dashboard_id
            )
        ).all()
    )
    assert remaining_slice_ids == original_slice_ids


def test_import_removes_dashboard_charts(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Test that existing dashboards are updated without old charts.
    """
    from superset import db, security_manager
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.dashboard import dashboard_slices
    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member
    base_configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(dashboards_config_1),
    }
    new_configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_2),
        **copy.deepcopy(dashboards_config_2),
    }
    expected_number_of_dashboards = len(dashboards_config_2)
    expected_number_of_charts = len(charts_config_2)

    ImportAssetsCommand._import(base_configs)
    # Commit between imports, as production does: ``run()`` carries
    # ``@transaction()``, so two imports are two transactions. Without this the
    # add and the remove of one association share a Continuum transaction and
    # collide on ``dashboard_slices_version``'s composite key.
    db.session.commit()
    ImportAssetsCommand._import(new_configs)
    dashboard_ids = db.session.scalars(
        select(dashboard_slices.c.dashboard_id).distinct()
    ).all()
    chart_ids = db.session.scalars(select(dashboard_slices.c.slice_id)).all()

    assert len(chart_ids) == expected_number_of_charts
    assert len(dashboard_ids) == expected_number_of_dashboards


def assets_bundle(limits: Any, dataset_limits: Any = None) -> dict[str, str]:
    dashboards = copy.deepcopy(dashboards_config_1)
    for config in dashboards.values():
        config["metadata"]["time_range_limits"] = limits
    datasets = copy.deepcopy(datasets_config)
    if dataset_limits is not None:
        for config in datasets.values():
            config["extra"] = {"time_range_limits": dataset_limits}
    configs = {
        **copy.deepcopy(databases_config),
        **datasets,
        **copy.deepcopy(charts_config_1),
        **dashboards,
    }
    return {
        "metadata.yaml": yaml.safe_dump(
            {"version": "1.0.0", "type": "assets", "timestamp": "2026-10-23T00:00:00"}
        ),
        **{name: yaml.safe_dump(config) for name, config in configs.items()},
    }


@pytest.fixture
def limits(mocker: MockerFixture, session: Session) -> None:
    from flask import current_app

    from superset import db, security_manager
    from superset.models.slice import Slice

    set_limits_flag(mocker)
    mocker.patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": DEMO_GLOBAL})
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member


def count_assets() -> tuple[int, int, int]:
    from superset import db
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    return (
        db.session.query(Dashboard).count(),
        db.session.query(Slice).count(),
        db.session.query(SqlaTable).count(),
    )


def test_import_assets_rejects_a_looser_override(limits: None) -> None:
    from superset.commands.exceptions import CommandInvalidError
    from superset.commands.importers.v1.assets import ImportAssetsCommand

    with pytest.raises(CommandInvalidError):
        ImportAssetsCommand(assets_bundle(span_policy(13))).run()
    assert count_assets() == (0, 0, 0)


def test_import_assets_rejects_a_looser_dataset_extra(limits: None) -> None:
    from superset import db
    from superset.commands.exceptions import CommandInvalidError
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.connectors.sqla.models import SqlaTable

    with pytest.raises(CommandInvalidError):
        ImportAssetsCommand(
            assets_bundle(span_policy(9), dataset_limits=span_policy(13))
        ).run()
    assert count_assets() == (0, 0, 0)

    ImportAssetsCommand(
        assets_bundle(span_policy(9), dataset_limits=span_policy(12))
    ).run()
    assert count_assets()[2] > 0
    for dataset in db.session.query(SqlaTable):
        assert json.loads(dataset.extra)["time_range_limits"] == span_policy(12)


def test_import_assets_accepts_a_stricter_override(limits: None) -> None:
    from superset import db
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.dashboard import Dashboard

    ImportAssetsCommand(assets_bundle(span_policy(12))).run()

    dashboard = db.session.query(Dashboard).one()
    assert json.loads(dashboard.json_metadata)["time_range_limits"] == span_policy(12)


def test_import_assets_overwrite_clamps_an_inherited_override(
    limits: None, mocker: MockerFixture
) -> None:
    from flask import current_app

    from superset import db
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.dashboard import Dashboard

    contents = assets_bundle(span_policy(20))
    global_limits = current_app.config["TIME_RANGE_LIMITS_GLOBAL"]
    mocker.patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": None})
    ImportAssetsCommand(contents).run()
    dashboard = db.session.query(Dashboard).one()
    assert dashboard.params_dict["time_range_limits"] == span_policy(20)

    mocker.patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": global_limits})
    with pytest.raises(TimeRangeAdjustmentsRequiredError) as excinfo:
        ImportAssetsCommand(contents, overwrite=True).run()
    assert excinfo.value.status == 422
    assert list(excinfo.value.normalized_messages()) == [
        "dashboards/Video_Game_Sales_11.yaml",
        "time_range_adjustments_fingerprint",
    ]
    assert [item["new_label"] for item in excinfo.value.payload()] == ["12 weeks"]
    dashboard = db.session.query(Dashboard).one()
    assert dashboard.params_dict["time_range_limits"] == span_policy(20)

    ImportAssetsCommand(contents, overwrite=True, adjust_time_ranges=True).run()
    dashboard = db.session.query(Dashboard).one()
    assert dashboard.params_dict["time_range_limits"] == span_policy(12)


def test_import_assets_refuses_an_unfittable_time_default_with_422(
    limits: None, mocker: MockerFixture
) -> None:
    """Like the dashboard import, a Time Range default no rolling range can
    replace is a 422 naming the filter, not the bundle's generic 500."""
    from flask import current_app

    from superset import db
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.dashboard import Dashboard
    from superset.time_range_limits.adjustments import TimeRangeDefaultsInvalidError

    zero_hours = {"quantity": 0, "time_grain": "PT1H"}
    contents = assets_bundle(
        span_policy(20),
        dataset_limits={**span_policy(12), "max_look_forward": zero_hours},
    )
    file_name = "dashboards/Video_Game_Sales_11.yaml"
    config = yaml.safe_load(contents[file_name])
    config["metadata"]["native_filter_configuration"] = [
        {"id": "NATIVE_FILTER-time", "filterType": "filter_time"}
    ]
    contents[file_name] = yaml.safe_dump(config)
    mocker.patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": span_policy(20)})
    ImportAssetsCommand(contents).run()
    mocker.patch.dict(
        current_app.config,
        {"TIME_RANGE_LIMITS_GLOBAL": {**span_policy(12), "max_look_back": zero_hours}},
    )

    with pytest.raises(TimeRangeDefaultsInvalidError) as excinfo:
        ImportAssetsCommand(contents, overwrite=True, adjust_time_ranges=True).run()

    assert excinfo.value.status == 422
    errors = excinfo.value.normalized_messages()[file_name]
    assert list(errors) == [
        "json_metadata.native_filter_configuration.NATIVE_FILTER-time.defaultDataMask"
    ]
    dashboard = db.session.query(Dashboard).one()
    assert dashboard.params_dict["time_range_limits"] == span_policy(20)


def test_import_assets_flag_off_accepts_a_looser_override(
    limits: None, mocker: MockerFixture
) -> None:
    from superset import db
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.dashboard import Dashboard

    set_limits_flag(mocker, False)

    ImportAssetsCommand(assets_bundle(span_policy(13))).run()

    dashboard = db.session.query(Dashboard).one()
    assert json.loads(dashboard.json_metadata)["time_range_limits"] == span_policy(13)


def test_import_assets_under_a_bad_global_writes_nothing(
    limits: None, mocker: MockerFixture
) -> None:
    from flask import current_app

    from superset.commands.exceptions import ImportFailedError
    from superset.commands.importers.v1.assets import ImportAssetsCommand

    mocker.patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": {}})
    with pytest.raises(ImportFailedError):
        ImportAssetsCommand(assets_bundle(span_policy(1))).run()
    assert count_assets() == (0, 0, 0)


@pytest.mark.parametrize(
    "denied", ["Database", "Dataset", "Chart", "Dashboard", "SavedQuery", "Annotation"]
)
def test_assets_import_preserves_permission_failures(
    mocker: MockerFixture, session: Session, denied: str
) -> None:
    """The real transaction handler keeps each asset's permission status and reason."""
    from superset import db, security_manager
    from superset.commands.exceptions import ForbiddenError
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.dashboard import Dashboard

    Dashboard.metadata.create_all(db.session.get_bind())
    mocker.patch.object(
        security_manager,
        "can_access",
        side_effect=lambda permission, resource: resource != denied,
    )
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(dashboards_config_1),
        **copy.deepcopy(saved_queries_config),
    }
    configs["annotation_layers/example.yaml"] = {
        "name": "Example annotations",
        "version": "1.0.0",
        "uuid": "12345678-1234-1234-1234-123456789abc",
    }
    contents = {name: yaml.safe_dump(config) for name, config in configs.items()}
    contents["metadata.yaml"] = yaml.safe_dump({"version": "1.0.0", "type": "assets"})
    with pytest.raises(ForbiddenError) as caught:
        ImportAssetsCommand(contents).run()
    assert caught.value.status == 403
    assert "permission" in caught.value.message
    assert "unknown reason" not in caught.value.message


def test_assets_import_preserves_malformed_yaml_failure(
    mocker: MockerFixture, session: Session
) -> None:
    """A bundle file that is not valid YAML surfaces as a 422 naming the file."""
    from superset import db
    from superset.commands.exceptions import CommandInvalidError
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    contents = {
        "metadata.yaml": yaml.safe_dump({"version": "1.0.0", "type": "assets"}),
        "dashboards/broken.yaml": "dashboard_title: [unclosed\n",
    }
    with pytest.raises(CommandInvalidError) as caught:
        ImportAssetsCommand(contents).run()
    assert caught.value.status == 422
    assert "unknown reason" not in caught.value.message
    messages = caught.value.normalized_messages()
    assert "dashboards/broken.yaml" in messages
    assert "Not a valid YAML file" in str(messages["dashboards/broken.yaml"])


def test_assets_import_preserves_schema_validation_failure(
    mocker: MockerFixture, session: Session
) -> None:
    """A bundle file failing its import schema surfaces as a 422 naming the file."""
    from superset import db
    from superset.commands.exceptions import CommandInvalidError
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    contents = {
        "metadata.yaml": yaml.safe_dump({"version": "1.0.0", "type": "assets"}),
        # missing the required dashboard_title
        "dashboards/no_title.yaml": yaml.safe_dump(
            {
                "version": "1.0.0",
                "uuid": "12345678-1234-1234-1234-123456789abc",
            }
        ),
    }
    with pytest.raises(CommandInvalidError) as caught:
        ImportAssetsCommand(contents).run()
    assert caught.value.status == 422
    assert "unknown reason" not in caught.value.message
    messages = caught.value.normalized_messages()
    assert "dashboards/no_title.yaml" in messages
    assert "dashboard_title" in str(messages["dashboards/no_title.yaml"])


def test_assets_import_preserves_overwrite_validation_failure(
    mocker: MockerFixture, session: Session
) -> None:
    """
    With ``overwrite=False``, a bundle whose UUIDs already exist surfaces as a
    422 naming the conflicting assets, not as a 500.
    """
    from superset import db, security_manager
    from superset.commands.exceptions import CommandInvalidError
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)
    engine = db.session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member

    seed_configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(dashboards_config_1),
    }
    ImportAssetsCommand._import(seed_configs)
    db.session.commit()

    # ``_import`` mutates the configs it is given, so dump a fresh copy.
    fresh_configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(dashboards_config_1),
    }
    contents = {name: yaml.safe_dump(config) for name, config in fresh_configs.items()}
    contents["metadata.yaml"] = yaml.safe_dump({"version": "1.0.0", "type": "assets"})
    with pytest.raises(CommandInvalidError) as caught:
        ImportAssetsCommand(contents, overwrite=False).run()
    assert caught.value.status == 422
    assert "unknown reason" not in caught.value.message
    assert "already exists" in str(caught.value.normalized_messages())


def test_assets_import_preserves_unsupported_version_failure(
    mocker: MockerFixture, session: Session
) -> None:
    """A bundle with an unsupported metadata version surfaces as a 422."""
    from superset.commands.importers.exceptions import IncorrectVersionError
    from superset.commands.importers.v1.assets import ImportAssetsCommand

    contents = {
        "metadata.yaml": yaml.safe_dump({"version": "2.0.0", "type": "assets"}),
    }
    with pytest.raises(IncorrectVersionError) as caught:
        ImportAssetsCommand(contents).run()
    assert caught.value.status == 422
    assert "unknown reason" not in caught.value.message


def test_assets_import_preserves_missing_metadata_failure(
    mocker: MockerFixture, session: Session
) -> None:
    """A bundle without a metadata file surfaces as a 422, not a 500."""
    from superset.commands.importers.exceptions import IncorrectVersionError
    from superset.commands.importers.v1.assets import ImportAssetsCommand

    contents = {
        "dashboards/any.yaml": yaml.safe_dump(
            {
                "dashboard_title": "A dashboard",
                "version": "1.0.0",
                "uuid": "12345678-1234-1234-1234-123456789abc",
            }
        ),
    }
    with pytest.raises(IncorrectVersionError) as caught:
        ImportAssetsCommand(contents).run()
    assert caught.value.status == 422
    assert "metadata.yaml" in caught.value.message


def test_validate_bundle_references_flags_missing_dataset(
    session: Session,
) -> None:
    """
    A chart referencing a dataset that is in neither the bundle nor the
    database must be flagged during validation, instead of crashing the
    import with an unhandled ``KeyError``.
    """
    from superset import db
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    command = ImportAssetsCommand({})
    command._configs = copy.deepcopy(charts_config_1)

    exceptions: list[ValidationError] = []
    command._validate_bundle_references(exceptions)

    dataset_uuid = next(iter(datasets_config.values()))["uuid"]
    assert len(exceptions) == len(charts_config_1)
    for exc in exceptions:
        [(file_name, message)] = exc.messages.items()
        assert file_name in charts_config_1
        assert dataset_uuid in message
        assert "does not exist in the database" in message


def test_validate_bundle_references_flags_missing_database(
    session: Session,
) -> None:
    """
    Datasets and saved queries referencing a database that is in neither
    the bundle nor the database must be flagged during validation.
    """
    from superset import db
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    command = ImportAssetsCommand({})
    command._configs = {
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(saved_queries_config),
    }

    exceptions: list[ValidationError] = []
    command._validate_bundle_references(exceptions)

    database_uuid = next(iter(databases_config.values()))["uuid"]
    messages = {}
    for exc in exceptions:
        messages.update(exc.messages)
    assert set(messages) == {
        *datasets_config.keys(),
        *saved_queries_config.keys(),
    }
    for message in messages.values():
        assert database_uuid in message
        assert "does not exist in the database" in message


def test_validate_bundle_references_allows_bundle_references(
    session: Session,
) -> None:
    """
    References that resolve against assets included in the bundle must
    not be flagged.
    """
    from superset import db
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    command = ImportAssetsCommand({})
    command._configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(saved_queries_config),
    }

    exceptions: list[ValidationError] = []
    command._validate_bundle_references(exceptions)

    assert exceptions == []


def test_validate_bundle_references_flags_dataset_missing_from_bundle(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A non-sparse import cannot resolve a chart reference to a dataset
    that exists in the database but is not included in the bundle, so
    validation must flag it instead of letting the import crash.
    """
    from superset import db, security_manager
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)
    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    # seed the database with the fixture database and dataset
    seed_configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
    }
    ImportAssetsCommand._import(seed_configs)

    command = ImportAssetsCommand({})
    command._configs = copy.deepcopy(charts_config_1)

    exceptions: list[ValidationError] = []
    command._validate_bundle_references(exceptions)

    dataset_uuid = next(iter(datasets_config.values()))["uuid"]
    assert len(exceptions) == len(charts_config_1)
    for exc in exceptions:
        [(_, message)] = exc.messages.items()
        assert dataset_uuid in message
        assert "exists in the database but is not included in the bundle" in message


def test_validate_bundle_references_allows_existing_dataset_when_sparse(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A sparse import resolves chart references against the assets already
    in the database, so a dataset that exists there must not be flagged
    even when it is not included in the bundle.
    """
    from superset import db, security_manager
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)
    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    # seed the database with the fixture database and dataset
    seed_configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
    }
    ImportAssetsCommand._import(seed_configs)

    command = ImportAssetsCommand({}, sparse=True)
    command._configs = copy.deepcopy(charts_config_1)

    exceptions: list[ValidationError] = []
    command._validate_bundle_references(exceptions)

    assert exceptions == []


def test_validate_raises_for_dangling_chart_reference(session: Session) -> None:
    """
    Through ``validate()``, a bundle whose chart references a dataset
    that resolves nowhere raises a ``CommandInvalidError`` naming the
    chart file, instead of reaching ``_import`` and crashing.
    """
    from superset import db
    from superset.commands.exceptions import CommandInvalidError
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    chart_file, chart_config = next(iter(charts_config_1.items()))
    chart_config = copy.deepcopy(chart_config)
    chart_config["dataset_uuid"] = "11111111-2222-3333-4444-555555555555"
    contents = {
        "metadata.yaml": yaml.safe_dump({"version": "1.0.0", "type": "assets"}),
        chart_file: yaml.safe_dump(chart_config),
    }
    with pytest.raises(CommandInvalidError) as caught:
        ImportAssetsCommand(contents).validate()
    assert caught.value.status == 422
    messages = caught.value.normalized_messages()
    assert chart_file in messages
    assert "11111111-2222-3333-4444-555555555555" in str(messages[chart_file])


def test_validate_logs_and_summarizes_per_file_failures(
    session: Session, caplog: pytest.LogCaptureFixture
) -> None:
    """
    Like the per-resource importers, the assets importer logs each per-file
    validation failure and puts the per-file summary in the error message,
    instead of a bare "Error importing assets".
    """
    from superset import db
    from superset.commands.exceptions import CommandInvalidError
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    contents = {
        "metadata.yaml": yaml.safe_dump({"version": "1.0.0", "type": "assets"}),
        "dashboards/broken.yaml": "dashboard_title: [unclosed\n",
    }
    caplog.set_level(logging.WARNING)
    with pytest.raises(CommandInvalidError) as caught:
        ImportAssetsCommand(contents).validate()

    assert caught.value.status == 422
    assert caught.value.message.startswith(
        "Error importing assets: dashboards/broken.yaml: "
    )
    assert "Not a valid YAML file" in caught.value.message
    assert "Re-export the assets" in caught.value.message
    assert "dashboards/broken.yaml" in caught.value.normalized_messages()
    matching = [
        r
        for r in caplog.records
        if "Validation failed for dashboards/broken.yaml" in r.getMessage()
    ]
    assert [r.levelno for r in matching] == [logging.WARNING]


def test_validate_logs_overwrite_rejection_at_debug(
    mocker: MockerFixture, session: Session, caplog: pytest.LogCaptureFixture
) -> None:
    """
    The "already exists, pass `overwrite=true`" rejection is an expected,
    user-recoverable outcome, so the assets importer logs it at DEBUG, as the
    per-resource importers do.
    """
    from superset import db, security_manager
    from superset.commands.exceptions import CommandInvalidError
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)
    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    ImportAssetsCommand._import(copy.deepcopy(databases_config))
    db.session.commit()

    contents = {
        name: yaml.safe_dump(config)
        for name, config in copy.deepcopy(databases_config).items()
    }
    contents["metadata.yaml"] = yaml.safe_dump({"version": "1.0.0", "type": "assets"})
    caplog.set_level(logging.DEBUG)
    with pytest.raises(CommandInvalidError) as caught:
        ImportAssetsCommand(contents, overwrite=False).validate()

    assert "already exists" in caught.value.message
    matching = [
        r for r in caplog.records if r.getMessage().startswith("Validation failed for")
    ]
    assert matching
    assert all(r.levelno == logging.DEBUG for r in matching)


def test_import_assets_overwrite_false_rejects_dashboard_slug_collision(
    mocker: MockerFixture, session: Session
) -> None:
    """
    With overwrite=False, a dashboard carrying a fresh UUID but a slug owned by
    an active dashboard must be rejected by validate() and must not wipe the
    existing dashboard's slices.
    """
    import uuid

    from superset import db, security_manager
    from superset.commands.exceptions import CommandInvalidError
    from superset.commands.importers.v1.assets import (
        feature_flag_manager,
        ImportAssetsCommand,
    )
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "can_access_all_databases", return_value=True)
    mocker.patch.object(feature_flag_manager, "is_feature_enabled", return_value=False)

    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    chart = Slice(
        slice_name="Existing Revenue Chart",
        viz_type="big_number",
        uuid=uuid.uuid4(),
    )
    existing_dash = Dashboard(
        dashboard_title="Existing Sales Dashboard",
        slug="sales-overview",
        uuid=uuid.uuid4(),
        published=True,
        slices=[chart],
    )
    db.session.add(chart)
    db.session.add(existing_dash)
    db.session.commit()

    contents = {
        "metadata.yaml": yaml.safe_dump({"version": "1.0.0", "type": "assets"}),
        "dashboards/sales.yaml": yaml.safe_dump(
            {
                "dashboard_title": "Incoming Dashboard",
                "slug": "sales-overview",
                "uuid": str(uuid.uuid4()),
                "position": {
                    "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": []}
                },
                "metadata": {},
                "version": "1.0.0",
            }
        ),
    }

    with pytest.raises(CommandInvalidError) as caught:
        ImportAssetsCommand(contents, overwrite=False).run()

    assert "already exists" in caught.value.message
    db.session.refresh(existing_dash)
    assert [s.id for s in existing_dash.slices] == [chart.id]


def test_import_assets_direct_import_overwrite_false_preserves_slices(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Even if ImportAssetsCommand._import(..., overwrite=False) is invoked directly
    (bypassing validate()), it must not overwrite dashboard.slices on an
    existing active dashboard matched by UUID or slug.
    """
    import uuid

    from superset import db, security_manager
    from superset.commands.importers.v1.assets import (
        feature_flag_manager,
        ImportAssetsCommand,
    )
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "can_access_all_databases", return_value=True)
    mocker.patch.object(feature_flag_manager, "is_feature_enabled", return_value=False)

    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    chart = Slice(
        slice_name="Existing Chart",
        viz_type="big_number",
        uuid=uuid.uuid4(),
    )
    existing_dash = Dashboard(
        dashboard_title="Existing Dashboard",
        slug="ops-overview",
        uuid=uuid.uuid4(),
        published=True,
        slices=[chart],
    )
    db.session.add(chart)
    db.session.add(existing_dash)
    db.session.commit()

    configs = {
        "dashboards/ops.yaml": {
            "dashboard_title": "Incoming Dashboard",
            "slug": "ops-overview",
            "uuid": str(uuid.uuid4()),
            "position": {"ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": []}},
            "metadata": {},
            "version": "1.0.0",
        }
    }

    ImportAssetsCommand._import(configs, overwrite=False)
    db.session.refresh(existing_dash)
    assert [s.id for s in existing_dash.slices] == [chart.id]


def test_import_assets_overwrite_true_allows_slug_collision_update(
    mocker: MockerFixture, session: Session
) -> None:
    """With overwrite=True, slug collision still updates the dashboard."""
    import uuid

    from superset import db, security_manager
    from superset.commands.importers.v1.assets import (
        feature_flag_manager,
        ImportAssetsCommand,
    )
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "can_access_all_databases", return_value=True)
    mocker.patch.object(feature_flag_manager, "is_feature_enabled", return_value=False)

    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    chart = Slice(
        slice_name="Existing Chart",
        viz_type="big_number",
        uuid=uuid.uuid4(),
    )
    existing_dash = Dashboard(
        dashboard_title="Existing Dashboard",
        slug="exec-overview",
        uuid=uuid.uuid4(),
        published=True,
        slices=[chart],
    )
    db.session.add(chart)
    db.session.add(existing_dash)
    db.session.commit()

    contents = {
        "metadata.yaml": yaml.safe_dump({"version": "1.0.0", "type": "assets"}),
        "dashboards/exec.yaml": yaml.safe_dump(
            {
                "dashboard_title": "Updated Dashboard",
                "slug": "exec-overview",
                "uuid": str(uuid.uuid4()),
                "position": {
                    "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": []}
                },
                "metadata": {},
                "version": "1.0.0",
            }
        ),
    }

    ImportAssetsCommand(contents, overwrite=True).run()
    db.session.refresh(existing_dash)
    assert existing_dash.dashboard_title == "Updated Dashboard"
    assert existing_dash.slices == []

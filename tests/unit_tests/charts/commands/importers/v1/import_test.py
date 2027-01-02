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
# pylint: disable=unused-argument, import-outside-toplevel, unused-import, invalid-name

import copy
import logging
from collections.abc import Generator
from datetime import datetime, timezone
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from flask_appbuilder.security.sqla.models import Role, User
from pytest_mock import MockerFixture
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm.session import Session

from superset import security_manager
from superset.commands.chart.importers.v1.utils import import_chart
from superset.commands.exceptions import ForbiddenError
from superset.commands.importers.v1.utils import import_tag
from superset.connectors.sqla.models import Database, SqlaTable
from superset.extensions import feature_flag_manager
from superset.models.slice import Slice
from superset.tags.models import TaggedObject
from superset.utils import json
from superset.utils.core import override_user
from tests.fixtures.time_range_policy import DEMO_GLOBAL, set_limits_flag
from tests.integration_tests.fixtures.importexport import chart_config


@pytest.fixture
def session_with_data(session: Session) -> Generator[Session, None, None]:
    engine = session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    dataset = SqlaTable(
        table_name="test_table",
        metrics=[],
        main_dttm_col=None,
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
    )
    session.add(dataset)
    session.flush()
    slice = Slice(
        id=1,
        datasource_id=dataset.id,
        datasource_type="table",
        datasource_name="tmp_perm_table",
        slice_name="slice_name",
        uuid=chart_config["uuid"],
    )
    session.add(slice)
    session.flush()

    yield session
    session.rollback()


@pytest.fixture
def session_with_schema(session: Session) -> Generator[Session, None, None]:
    from superset.connectors.sqla.models import SqlaTable

    engine = session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    return session


def test_import_chart(mocker: MockerFixture, session_with_schema: Session) -> None:
    """
    Test importing a chart.
    """

    mock_can_access = mocker.patch.object(
        security_manager, "can_access", return_value=True
    )

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"

    chart = import_chart(config)
    assert chart.slice_name == "Deck Path"
    assert chart.viz_type == "deck_path"
    assert chart.is_managed_externally is False
    assert chart.external_url is None

    mock_can_access.assert_called_once_with("can_write", "Chart")


def test_import_chart_managed_externally(
    mocker: MockerFixture, session_with_schema: Session
) -> None:
    """
    Test importing a chart that is managed externally.
    """
    mock_can_access = mocker.patch.object(
        security_manager, "can_access", return_value=True
    )

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"
    config["is_managed_externally"] = True
    config["external_url"] = "https://example.org/my_chart"

    chart = import_chart(config)
    assert chart.is_managed_externally is True
    assert chart.external_url == "https://example.org/my_chart"

    mock_can_access.assert_called_once_with("can_write", "Chart")


def test_import_chart_without_permission(
    mocker: MockerFixture,
    session_with_schema: Session,
) -> None:
    """
    Test importing a chart when a user doesn't have permissions to create.
    """
    mock_can_access = mocker.patch.object(
        security_manager, "can_access", return_value=False
    )

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"

    with pytest.raises(ForbiddenError) as excinfo:
        import_chart(config)
    assert (
        str(excinfo.value)
        == "Chart doesn't exist and user doesn't have permission to create charts"
    )
    mock_can_access.assert_called_once_with("can_write", "Chart")


def test_filter_chart_annotations(session: Session) -> None:
    """
    Test importing a chart.
    """
    from superset.commands.chart.importers.v1.utils import filter_chart_annotations
    from tests.integration_tests.fixtures.importexport import (
        chart_config_with_mixed_annotations,
    )

    config = copy.deepcopy(chart_config_with_mixed_annotations)
    filter_chart_annotations(config)
    params = config["params"]
    annotation_layers = params["annotation_layers"]

    # Integer IDs come from bundles exported before UUIDs were written and
    # point at rows of the source instance, so only the formula survives.
    assert len(annotation_layers) == 1
    assert all(al["annotationType"] == "FORMULA" for al in annotation_layers)


def test_filter_chart_annotations_warns_on_dropped_reference(
    session: Session, caplog: pytest.LogCaptureFixture
) -> None:
    """
    Every annotation dropped on import is logged with the chart it belonged to.
    """
    from superset.commands.chart.importers.v1.utils import filter_chart_annotations
    from tests.integration_tests.fixtures.importexport import (
        chart_config_with_mixed_annotations,
    )

    config = copy.deepcopy(chart_config_with_mixed_annotations)
    with caplog.at_level(
        logging.WARNING, logger="superset.commands.chart.importers.v1.utils"
    ):
        filter_chart_annotations(config)

    dropped = [
        record.getMessage()
        for record in caplog.records
        if "drops annotation" in record.getMessage()
    ]
    assert len(dropped) == 1
    assert str(config["uuid"]) in dropped[0]
    assert "integer reference" in dropped[0]


def test_import_pivot_table_keeps_aggregate_function_with_dormant_percent_display(
    mocker: MockerFixture, session_with_schema: Session
) -> None:
    """A same-version export/import round-trip must not drop a live
    ``aggregateFunction`` just because a percent ``showValuesAs`` is also
    present in ``params``/``query_context``. Selecting a result aggregation
    (e.g. "Average") only hides the "Show values as" control in Explore --
    it doesn't clear its stored value -- so that pairing is the normal shape
    of any chart saved after the restoring control shipped, not evidence of
    a pre-restoration orphan. ``effective_show_values_as`` in
    ``client_processing.py`` already treats the percent mode as inert
    whenever ``aggregateFunction`` is active, consistently across render,
    export and report paths, so import must preserve both values rather
    than guess and delete one of them.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"
    config["viz_type"] = "pivot_table_v2"
    config["params"]["viz_type"] = "pivot_table_v2"
    config["params"]["aggregateFunction"] = "Average"
    config["params"]["showValuesAs"] = "percent_col"
    config["query_context"] = json.dumps(
        {
            "form_data": {
                "viz_type": "pivot_table_v2",
                "aggregateFunction": "Average",
                "showValuesAs": "percent_col",
            }
        }
    )

    chart = import_chart(config)

    params = json.loads(chart.params)
    assert params["aggregateFunction"] == "Average"
    assert params["showValuesAs"] == "percent_col"

    form_data = json.loads(chart.query_context)["form_data"]
    assert form_data["aggregateFunction"] == "Average"
    assert form_data["showValuesAs"] == "percent_col"


def test_import_existing_chart_without_permission(
    mocker: MockerFixture,
    session_with_data: Session,
) -> None:
    """
    Test importing a chart when a user doesn't have permissions to modify.
    """
    mock_can_access = mocker.patch.object(
        security_manager, "can_access", return_value=True
    )
    mock_can_access_chart = mocker.patch.object(
        security_manager, "can_access_chart", return_value=False
    )

    slice = (
        session_with_data.query(Slice)
        .filter(Slice.uuid == chart_config["uuid"])
        .one_or_none()
    )

    user = User(
        first_name="Alice",
        last_name="Doe",
        email="adoe@example.org",
        username="admin",
        roles=[Role(name="Admin")],
    )

    with override_user(user):
        with pytest.raises(ForbiddenError) as excinfo:
            import_chart(chart_config, overwrite=True)
        assert (
            str(excinfo.value)
            == "A chart already exists and user doesn't have permissions to overwrite it"  # noqa: E501
        )

    mock_can_access.assert_called_once_with("can_write", "Chart")
    mock_can_access_chart.assert_called_once_with(slice)


def test_import_existing_chart_without_owner_permission(
    mocker: MockerFixture,
    session_with_data: Session,
) -> None:
    """
    Test importing a chart when a user doesn't have permissions to modify.
    """
    mock_can_access = mocker.patch.object(
        security_manager, "can_access", return_value=True
    )
    mock_can_access_chart = mocker.patch.object(
        security_manager, "can_access_chart", return_value=True
    )

    slice = (
        session_with_data.query(Slice)
        .filter(Slice.uuid == chart_config["uuid"])
        .one_or_none()
    )

    user = User(
        first_name="Alice",
        last_name="Doe",
        email="adoe@example.org",
        username="admin",
        roles=[Role(name="Gamma")],
    )

    with override_user(user):
        with pytest.raises(ForbiddenError) as excinfo:
            import_chart(chart_config, overwrite=True)
        assert (
            str(excinfo.value)
            == "A chart already exists and user doesn't have permissions to overwrite it"  # noqa: E501
        )

    mock_can_access.assert_called_once_with("can_write", "Chart")
    mock_can_access_chart.assert_called_once_with(slice)


def test_import_existing_chart_with_permission(
    mocker: MockerFixture,
    session_with_data: Session,
) -> None:
    """
    Test importing a chart that exists when a user has access permission to that chart.
    """
    mock_can_access = mocker.patch.object(
        security_manager, "can_access", return_value=True
    )
    mock_can_access_chart = mocker.patch.object(
        security_manager, "can_access_chart", return_value=True
    )

    admin = User(
        first_name="Alice",
        last_name="Doe",
        email="adoe@example.org",
        username="admin",
        roles=[Role(name="Admin")],
    )

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"

    slice = (
        session_with_data.query(Slice)
        .filter(Slice.uuid == config["uuid"])
        .one_or_none()
    )

    with override_user(admin):
        import_chart(config, overwrite=True)
    mock_can_access.assert_called_once_with("can_write", "Chart")
    mock_can_access_chart.assert_called_once_with(slice)


def _soft_delete_existing_chart(session: Session) -> int:
    """Soft-delete the seeded chart (by fixture UUID) and return its original id.

    Shared setup for the soft-delete import tests: locate the chart, stamp
    ``deleted_at``, flush, and return the id so callers can assert the restore
    happened in place (same id).
    """
    existing = (
        session.query(Slice).filter(Slice.uuid == chart_config["uuid"]).one_or_none()
    )
    assert existing is not None
    existing.deleted_at = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    session.flush()
    return existing.id


def test_import_soft_deleted_chart_overwrite_restores_in_place(
    mocker: MockerFixture,
    session_with_data: Session,
) -> None:
    """
    Overwrite-importing a soft-deleted chart must restore the row in place,
    not hard-delete-and-replace. Otherwise out-of-archive references
    (dashboard_slices junctions, report.chart_id) would cascade away.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "can_access_chart", return_value=True)

    original_id = _soft_delete_existing_chart(session_with_data)

    admin = User(
        first_name="Alice",
        last_name="Doe",
        email="adoe@example.org",
        username="admin",
        roles=[Role(name="Admin")],
    )

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"

    with override_user(admin):
        chart = import_chart(config, overwrite=True)

    assert chart.id == original_id
    assert chart.deleted_at is None


def test_import_soft_deleted_chart_ignore_permissions_restores_in_place(
    mocker: MockerFixture,
    session_with_data: Session,
) -> None:
    """
    The example loader path: ignore_permissions=True with no logged-in
    user. The if/elif structure must preserve config["id"] on the
    fallthrough overwrite path so the example loader can re-import over
    a soft-deleted match without colliding on the UUID unique index.
    """
    original_id = _soft_delete_existing_chart(session_with_data)

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"

    chart = import_chart(config, overwrite=True, ignore_permissions=True)

    assert chart.id == original_id
    assert chart.deleted_at is None


def test_import_soft_deleted_chart_non_overwrite_restores_for_editor(
    mocker: MockerFixture,
    session_with_data: Session,
) -> None:
    """
    Non-overwrite re-import of a soft-deleted UUID is implicitly a
    restore-and-update: the user is bringing the chart back by uploading
    it again. The same editorship rule as the overwrite path applies, so
    an editor (or admin) succeeds without setting overwrite=True.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "can_access_chart", return_value=True)

    original_id = _soft_delete_existing_chart(session_with_data)

    admin = User(
        first_name="Alice",
        last_name="Doe",
        email="adoe@example.org",
        username="admin",
        roles=[Role(name="Admin")],
    )

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"

    with override_user(admin):
        chart = import_chart(config, overwrite=False)

    assert chart.id == original_id
    assert chart.deleted_at is None


def test_import_soft_deleted_chart_non_overwrite_raises_for_non_editor(
    mocker: MockerFixture,
    session_with_data: Session,
) -> None:
    """
    Non-overwrite re-import that would resurrect a soft-deleted chart
    must respect editorship: a non-editor without admin role cannot
    restore-via-import. Mirrors the explicit /restore endpoint's check.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "can_access_chart", return_value=True)

    _soft_delete_existing_chart(session_with_data)

    non_editor = User(
        first_name="Bob",
        last_name="Roe",
        email="bob@example.org",
        username="bob",
        roles=[Role(name="Gamma")],
    )

    with override_user(non_editor):
        with pytest.raises(ForbiddenError) as excinfo:
            import_chart(chart_config, overwrite=False)
    assert "permissions to restore" in str(excinfo.value)


def test_import_soft_deleted_chart_raises_when_caller_lacks_can_write(
    mocker: MockerFixture,
    session_with_data: Session,
) -> None:
    """
    Case B: re-import of a soft-deleted UUID by a caller without
    can_write must raise, not silently return the soft-deleted row.

    Real-world scenario: a user has can_write Dashboard but not
    can_write Chart, and they import a dashboard zip that references a
    soft-deleted chart. Silently returning the row would let the
    dashboard importer reattach to it via chart_ids[uuid] = existing.id
    and produce a dashboard with hidden (broken) charts.
    """
    mocker.patch.object(security_manager, "can_access", return_value=False)

    _soft_delete_existing_chart(session_with_data)

    with pytest.raises(ForbiddenError) as excinfo:
        import_chart(chart_config, overwrite=False)
    assert "can_write" in str(excinfo.value)


def test_import_existing_active_chart_overwrite_without_can_write_returns_existing(
    mocker: MockerFixture,
    session_with_data: Session,
) -> None:
    """
    An *active* (not soft-deleted) chart re-imported with overwrite=True by a
    caller without can_write must fall through to returning the existing row,
    not raise the restore error. Case B is keyed on ``is_soft_deleted``, so the
    fused ``needs_mutation`` condition must not pull active rows into the
    restore-without-permission branch (pre-soft-delete overwrite behaviour).
    """
    mocker.patch.object(security_manager, "can_access", return_value=False)

    existing = (
        session_with_data.query(Slice).filter(Slice.uuid == chart_config["uuid"]).one()
    )
    assert existing.deleted_at is None

    result = import_chart(chart_config, overwrite=True)

    assert result.id == existing.id
    assert result.deleted_at is None


def test_import_chart_synthesizes_query_context(
    mocker: MockerFixture, session_with_schema: Session
) -> None:
    """
    #33615: importing a derivable chart that arrives WITHOUT a
    query_context persists a synthesized one naming the resolved datasource.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"
    # Make the chart derivable and strip its persisted context.
    config["viz_type"] = "table"
    config["params"]["viz_type"] = "table"
    config["params"]["metrics"] = ["count"]
    config["params"]["groupby"] = ["gender"]
    config.pop("query_context", None)

    chart = import_chart(config)

    # --- a synthesized context is persisted ---
    assert chart.query_context is not None
    query_context = json.loads(chart.query_context)
    # --- datasource taken from resolved id, not params ---
    assert query_context["datasource"] == {"id": 1, "type": "table"}
    assert query_context["queries"][0]["metrics"] == ["count"]


def test_import_chart_preserves_existing_query_context(
    mocker: MockerFixture, session_with_schema: Session
) -> None:
    """
    An imported chart that already carries a query_context is
    left untouched — synthesis is non-destructive (absent-guard).

    The chart is a *derivable* viz (``table`` with metrics/groupby) carrying a
    deliberately distinctive context, so synthesis WOULD produce one here if the
    absent-guard were removed; the assertion then fails instead of silently
    passing (as it would for a non-derivable viz that synthesis never touches).
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"
    config["viz_type"] = "table"
    config["params"]["viz_type"] = "table"
    config["params"]["metrics"] = ["count"]
    config["params"]["groupby"] = ["name"]
    # A sentinel context the synthesizer would never emit, so an overwrite shows.
    original_query_context = json.dumps(
        {
            "datasource": {"id": 1, "type": "table"},
            "queries": [{"metrics": ["sentinel_preserved"]}],
            "form_data": {"viz_type": "table"},
        }
    )
    config["query_context"] = original_query_context

    chart = import_chart(config)

    # --- existing context is preserved verbatim (idempotent) ---
    assert chart.query_context is not None
    assert json.loads(chart.query_context) == json.loads(original_query_context)


def test_synthesis_runs_after_migration_for_legacy_viz(
    mocker: MockerFixture, session_with_schema: Session
) -> None:
    """
    #33615 review: query_context synthesis must run AFTER ``migrate_chart`` so a
    legacy viz type (``dual_line`` -> ``mixed_timeseries``) derives its context
    from the MIGRATED viz_type/params, not the pre-migration form data. Otherwise
    the persisted context describes a chart shape that no longer exists.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    # Capture the viz_type handed to the synthesis builder.
    builder = mocker.patch(
        "superset.commands.chart.importers.v1.utils.build_query_context_config",
        return_value=None,
    )

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"
    config["viz_type"] = "dual_line"
    config["params"]["viz_type"] = "dual_line"
    config.pop("query_context", None)

    chart = import_chart(config)

    # The chart is migrated to the modern viz type ...
    assert chart.viz_type == "mixed_timeseries"
    # ... and synthesis saw the MIGRATED viz type, never "dual_line".
    assert builder.call_args is not None
    passed_viz_type = builder.call_args.args[1]
    assert passed_viz_type == "mixed_timeseries"


def test_synthesis_drops_foreign_slice_id_and_binds_local(
    mocker: MockerFixture, session_with_schema: Session
) -> None:
    """
    #33615 review: the exported ``slice_id`` must never survive into the
    synthesized context. If that id named an unrelated chart in the destination,
    ``QueryContextFactory`` would resolve that foreign chart from the context,
    changing its cache/guest-access behavior. It is dropped before building, and
    the imported chart's OWN id is bound afterwards (``import_from_dict`` assigns
    it), so the stored context resolves THIS chart — its cache timeout / guest
    access follow the imported chart live, and later ``cache_timeout`` edits take
    effect the same as for a non-imported chart (no frozen import-time value).
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"
    config["viz_type"] = "table"
    config["params"]["viz_type"] = "table"
    config["params"]["metrics"] = ["count"]
    config["params"]["slice_id"] = 999999  # a foreign id from the source export
    config.pop("query_context", None)

    chart = import_chart(config)

    assert chart.query_context is not None
    form_data = json.loads(chart.query_context)["form_data"]
    # The foreign id never survives; the context binds to this chart's own id.
    assert form_data.get("slice_id") == chart.id
    assert form_data.get("slice_id") != 999999


def test_import_non_derivable_chart_leaves_query_context_null(
    mocker: MockerFixture, session_with_schema: Session
) -> None:
    """
    A non-derivable chart (datasource-less viz) imports with a NULL
    query_context — no fabricated context, and no crash.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"
    config["viz_type"] = "markup"
    config["params"]["viz_type"] = "markup"
    config.pop("query_context", None)

    chart = import_chart(config)

    # --- honest-fail leaves NULL, import still succeeds ---
    assert chart.query_context is None


def test_import_sankey_v2_chart_synthesizes_query_context(
    mocker: MockerFixture, session_with_schema: Session
) -> None:
    """
    An imported ``sankey_v2`` chart without a query_context gets one that
    groups by its source/target columns and carries its metric, matching
    ``plugin-chart-echarts/src/Sankey/buildQuery.ts`` (follow-up to #48282).
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"
    config["viz_type"] = "sankey_v2"
    config["params"] = {
        "viz_type": "sankey_v2",
        "source": "origin_country",
        "target": "destination_country",
        "metric": "count",
        "sort_by_metric": True,
        "row_limit": 100,
    }
    config.pop("query_context", None)

    chart = import_chart(config)

    assert chart.query_context is not None
    query = json.loads(chart.query_context)["queries"][0]
    assert query["columns"] == ["origin_country", "destination_country"]
    assert query["metrics"] == ["count"]
    assert query["orderby"] == [
        ["count", False],
        ["origin_country", True],
        ["destination_country", True],
    ]


def test_import_legacy_sankey_chart_synthesizes_query_context(
    mocker: MockerFixture, session_with_schema: Session
) -> None:
    """
    A legacy ``sankey`` chart is migrated to ``sankey_v2`` on import, and the
    synthesized context comes from the migrated source/target controls.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"
    config["viz_type"] = "sankey"
    config["params"] = {
        "viz_type": "sankey",
        "groupby": ["origin_country", "destination_country"],
        "metric": "count",
        "row_limit": 100,
    }
    config.pop("query_context", None)

    chart = import_chart(config)

    assert chart.viz_type == "sankey_v2"
    assert chart.query_context is not None
    query = json.loads(chart.query_context)["queries"][0]
    assert query["columns"] == ["origin_country", "destination_country"]
    assert query["metrics"] == ["count"]
    assert query["orderby"] == [
        ["origin_country", True],
        ["destination_country", True],
    ]


def test_import_legacy_sankey_with_one_groupby_leaves_query_context_null(
    mocker: MockerFixture, session_with_schema: Session
) -> None:
    """
    ``MigrateSankey`` sets source/target only when the legacy ``groupby`` has two
    or more entries, so a single-column chart migrates to an incomplete
    ``sankey_v2`` and must keep a NULL query_context.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"
    config["viz_type"] = "sankey"
    config["params"] = {
        "viz_type": "sankey",
        "groupby": ["origin_country"],
        "metric": "count",
        "row_limit": 100,
    }
    config.pop("query_context", None)

    chart = import_chart(config)

    assert chart.viz_type == "sankey_v2"
    assert chart.query_context is None


@pytest.mark.parametrize(
    "params,columns,metrics,orderby",
    [
        (
            {
                "viz_type": "funnel",
                "groupby": ["status"],
                "metric": "count",
                "sort_by_metric": True,
                "row_limit": 10,
            },
            ["status"],
            ["count"],
            [["count", False]],
        ),
        (
            {
                "viz_type": "radar",
                "groupby": ["product_line"],
                "metrics": ["count", "avg_sales"],
                "row_limit": 10,
            },
            ["product_line"],
            ["count", "avg_sales"],
            [["count", False]],
        ),
        (
            {
                "viz_type": "word_cloud",
                "series": "name",
                "metric": "sum__num",
                "row_limit": 50000,
            },
            ["name"],
            ["sum__num"],
            [["name", True]],
        ),
    ],
    ids=["funnel", "radar", "word_cloud"],
)
def test_import_funnel_radar_word_cloud_synthesizes_query_context(
    mocker: MockerFixture,
    session_with_schema: Session,
    params: dict[str, Any],
    columns: list[str],
    metrics: list[str],
    orderby: list[list[Any]],
) -> None:
    """
    Imported Funnel, Radar and Word Cloud charts (params as in the bundled
    examples) get a query_context matching their frontend ``buildQuery``.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    config = copy.deepcopy(chart_config)
    config["datasource_id"] = 1
    config["datasource_type"] = "table"
    config["viz_type"] = params["viz_type"]
    config["params"] = params
    config.pop("query_context", None)

    chart = import_chart(config)

    assert chart.query_context is not None
    query = json.loads(chart.query_context)["queries"][0]
    assert query["columns"] == columns
    assert query["metrics"] == metrics
    assert query["orderby"] == orderby


def test_import_existing_chart_reuse_requires_read_access(
    mocker: MockerFixture,
    session_with_data: Session,
) -> None:
    """
    Reusing an existing chart matched by UUID (the non-overwrite path that
    returns the existing row unchanged for the bundle to attach) must apply
    the same read-access check the create / update paths enforce: a user who
    cannot read the referenced chart is refused rather than handed the row.
    """
    mock_can_access = mocker.patch.object(
        security_manager, "can_access", return_value=True
    )
    mock_can_access_chart = mocker.patch.object(
        security_manager, "can_access_chart", return_value=False
    )

    slice = (
        session_with_data.query(Slice)
        .filter(Slice.uuid == chart_config["uuid"])
        .one_or_none()
    )

    user = User(
        first_name="Bob",
        last_name="Roe",
        email="bob@example.org",
        username="bob",
        roles=[Role(name="Gamma")],
    )

    with override_user(user):
        with pytest.raises(ForbiddenError) as excinfo:
            import_chart(chart_config)
    assert "permission to read it" in str(excinfo.value)

    mock_can_access.assert_called_once_with("can_write", "Chart")
    mock_can_access_chart.assert_called_once_with(slice)


def test_import_existing_chart_reuse_allows_reader(
    mocker: MockerFixture,
    session_with_data: Session,
) -> None:
    """
    A user who can read the existing chart still gets the row back unchanged
    on the non-overwrite reuse path, so legitimate imports keep working.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mock_can_access_chart = mocker.patch.object(
        security_manager, "can_access_chart", return_value=True
    )

    existing = (
        session_with_data.query(Slice).filter(Slice.uuid == chart_config["uuid"]).one()
    )

    reader = User(
        first_name="Carol",
        last_name="Lee",
        email="carol@example.org",
        username="carol",
        roles=[Role(name="Gamma")],
    )

    with override_user(reader):
        result = import_chart(chart_config)

    assert result.id == existing.id
    mock_can_access_chart.assert_called_once_with(existing)


def test_import_tag_logic_for_charts(session_with_schema: Session):
    contents = {
        "tags.yaml": yaml.dump(
            {"tags": [{"tag_name": "tag_1", "description": "Description for tag_1"}]}
        )
    }

    object_id = 1
    object_type = "chart"

    with patch.object(feature_flag_manager, "is_feature_enabled", return_value=True):
        new_tag_ids = import_tag(
            ["tag_1"], contents, object_id, object_type, session_with_schema
        )
        assert len(new_tag_ids) > 0
        assert (
            session_with_schema.query(TaggedObject)
            .filter_by(object_id=object_id, object_type=object_type)
            .count()
            > 0
        )

    session_with_schema.query(TaggedObject).filter_by(
        object_id=object_id, object_type=object_type
    ).delete()
    session_with_schema.commit()

    with patch.object(feature_flag_manager, "is_feature_enabled", return_value=False):
        new_tag_ids_disabled = import_tag(
            ["tag_1"], contents, object_id, object_type, session_with_schema
        )
        assert len(new_tag_ids_disabled) == 0
        associated_tags = (
            session_with_schema.query(TaggedObject)
            .filter_by(object_id=object_id, object_type=object_type)
            .all()
        )
        assert len(associated_tags) == 0


def test_import_tag_savepoint_keeps_session_usable(
    mocker: MockerFixture, session_with_schema: Session
) -> None:
    """
    When a single tag operation fails with a SQLAlchemyError (e.g. a unique
    constraint violation from a concurrent import), the per-tag SAVEPOINT
    isolates the failure so the session is not left in a pending-rollback
    state, and the remaining tags still import successfully.
    """
    contents = {
        "tags.yaml": yaml.dump(
            {
                "tags": [
                    {"tag_name": "tag_1", "description": "Description for tag_1"},
                    {"tag_name": "tag_2", "description": "Description for tag_2"},
                ]
            }
        )
    }

    object_id = 1
    object_type = "chart"

    # Simulate a unique-constraint violation discovered when the first
    # TaggedObject's SAVEPOINT is flushed (e.g. a concurrent import already
    # created the same association) -- not synchronously from Session.add().
    # `import_tag`'s own pre-insert existence check would normally catch a
    # real duplicate row, so the failure is injected at the point SQLAlchemy
    # actually persists the pending row: `begin_nested()`'s implicit flush
    # on a successful `with` exit, which calls `Session.flush()` directly
    # (see `SessionTransaction._prepare_impl`).
    pending_tagged_objects: list[TaggedObject] = []
    original_add = session_with_schema.add

    def tracking_add(obj: object) -> None:
        if isinstance(obj, TaggedObject):
            pending_tagged_objects.append(obj)
        original_add(obj)

    original_flush = session_with_schema.flush

    def flaky_flush(*args: Any, **kwargs: Any) -> None:
        # Only the first TaggedObject ever added should fail, and only while
        # it's still pending -- once its SAVEPOINT rolls back, SQLAlchemy
        # expunges it from the session, so this does not also fail tag_2's
        # flush.
        if (
            pending_tagged_objects
            and pending_tagged_objects[0] is not None
            and pending_tagged_objects[0] in session_with_schema.new
        ):
            raise SQLAlchemyError("UNIQUE constraint failed: tagged_object")
        original_flush(*args, **kwargs)

    mocker.patch.object(session_with_schema, "add", side_effect=tracking_add)
    mocker.patch.object(session_with_schema, "flush", side_effect=flaky_flush)

    with patch.object(feature_flag_manager, "is_feature_enabled", return_value=True):
        new_tag_ids = import_tag(
            ["tag_1", "tag_2"], contents, object_id, object_type, session_with_schema
        )

    # tag_1 failed on the unique violation, but tag_2 succeeded.
    assert len(new_tag_ids) == 1
    # The session is still usable — no PendingRollbackError.
    assert session_with_schema.query(TaggedObject).count() == 1


def _chart_bundle_configs() -> dict[str, Any]:
    from tests.unit_tests.fixtures.assets_configs import (
        charts_config_1,
        databases_config,
        datasets_config,
    )

    return {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
    }


def test_import_charts_command_names_failing_database(
    mocker: MockerFixture, session: Session
) -> None:
    """A recognized database failure is a 400 that names the file, not a 500."""
    from types import SimpleNamespace

    from sqlalchemy.exc import OperationalError

    from superset.commands.chart.importers.v1 import ImportChartsCommand
    from superset.commands.importers.v1.errors import ImportAssetError
    from superset.databases.error_provenance import mark_database_engine_error

    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    configs = _chart_bundle_configs()
    configs["databases/examples.yaml"]["sqlalchemy_uri"] = "postgresql://user@host/db"
    error = OperationalError(
        None,
        None,
        Exception('password authentication failed for user "hidden-user"'),
    )
    # Raised by the imported connection's engine, which marks its errors.
    mark_database_engine_error(SimpleNamespace(sqlalchemy_exception=error))
    mocker.patch(
        "superset.commands.database.importers.v1.utils.import_database",
        side_effect=error,
    )

    with pytest.raises(ImportAssetError) as caught:
        ImportChartsCommand._import(configs)

    assert caught.value.status == 400
    assert "databases/examples.yaml" in caught.value.message
    assert "credentials" in caught.value.message
    assert "Reference:" in caught.value.message
    assert "hidden-user" not in caught.value.message


def test_import_charts_command_security_failure_is_403(
    mocker: MockerFixture, session: Session
) -> None:
    """A security failure importing a dataset is a 403 that names the file."""
    from superset.commands.chart.importers.v1 import ImportChartsCommand
    from superset.commands.importers.v1.errors import ImportAssetError
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException

    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    configs = _chart_bundle_configs()
    database = mocker.MagicMock(uuid=configs["databases/examples.yaml"]["uuid"], id=1)
    mocker.patch(
        "superset.commands.database.importers.v1.utils.import_database",
        return_value=database,
    )
    mocker.patch(
        "superset.commands.chart.importers.v1.import_dataset",
        side_effect=SupersetSecurityException(
            SupersetError(
                message="internal-detail",
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                level=ErrorLevel.ERROR,
            )
        ),
    )

    with pytest.raises(ImportAssetError) as caught:
        ImportChartsCommand._import(configs)

    assert caught.value.status == 403
    assert "datasets/examples/video_game_sales.yaml" in caught.value.message
    assert "internal-detail" not in caught.value.message


def test_import_charts_command_unexpected_chart_failure_has_reference(
    mocker: MockerFixture, session: Session
) -> None:
    """An unexpected chart failure stays a 500 but carries a log reference."""
    from superset.commands.chart.importers.v1 import ImportChartsCommand
    from superset.commands.importers.v1.errors import ImportAssetError

    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    configs = _chart_bundle_configs()
    mocker.patch(
        "superset.commands.database.importers.v1.utils.import_database",
        return_value=mocker.MagicMock(
            uuid=configs["databases/examples.yaml"]["uuid"], id=1
        ),
    )
    mocker.patch(
        "superset.commands.chart.importers.v1.import_dataset",
        return_value=mocker.MagicMock(id=1, table_name="video_game_sales"),
    )
    mocker.patch(
        "superset.commands.chart.importers.v1.get_default_viewers_for_current_user",
        return_value=[],
    )
    mocker.patch(
        "superset.commands.chart.importers.v1.import_charts",
        side_effect=RuntimeError("internal-secret"),
    )

    with pytest.raises(ImportAssetError) as caught:
        ImportChartsCommand._import(configs)

    assert caught.value.status == 500
    assert "chart bundle" in caught.value.message
    assert "Reference:" in caught.value.message
    assert "internal-secret" not in caught.value.message


def test_import_charts_command_never_overwrites_databases(
    mocker: MockerFixture, session: Session
) -> None:
    """A chart bundle imported with ``overwrite=True`` still reuses its
    databases: only the charts are overwritten."""
    from superset.commands.chart.importers.v1 import ImportChartsCommand

    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    configs = _chart_bundle_configs()
    database_config = copy.deepcopy(configs["databases/examples.yaml"])
    import_database = mocker.patch(
        "superset.commands.database.importers.v1.utils.import_database",
        return_value=mocker.MagicMock(uuid=database_config["uuid"], id=1),
    )
    mocker.patch(
        "superset.commands.chart.importers.v1.import_dataset",
        return_value=mocker.MagicMock(id=1, table_name="video_game_sales"),
    )
    mocker.patch(
        "superset.commands.chart.importers.v1.get_default_viewers_for_current_user",
        return_value=[],
    )
    import_charts = mocker.patch(
        "superset.commands.chart.importers.v1.import_charts", return_value=[]
    )

    ImportChartsCommand._import(configs, overwrite=True)

    import_database.assert_called_once_with(
        database_config, overwrite=False, partial_secure_extra=False
    )
    # the flag still reaches the charts themselves
    assert import_charts.call_args.kwargs["overwrite"] is True


@pytest.mark.parametrize(
    "omitted,asset_type",
    [
        ("datasets/examples/video_game_sales.yaml", "dataset"),
        ("databases/examples.yaml", "database"),
    ],
)
def test_import_charts_command_missing_dependency_is_a_format_error(
    mocker: MockerFixture, session: Session, omitted: str, asset_type: str
) -> None:
    """A chart bundle missing a required dataset/database file fails with a
    400 before writing anything, instead of reporting success while silently
    importing no chart (the dashboard importer already behaves this way)."""
    from superset.commands.chart.importers.v1 import ImportChartsCommand
    from superset.commands.importers.v1.errors import ImportBundleError

    configs = _chart_bundle_configs()
    del configs[omitted]
    create_database = mocker.patch(
        "superset.commands.database.importers.v1.utils.import_database"
    )
    import_dataset = mocker.patch("superset.commands.chart.importers.v1.import_dataset")

    with pytest.raises(ImportBundleError) as caught:
        ImportChartsCommand._import(configs)

    assert caught.value.status == 400
    assert f"missing a {asset_type}" in caught.value.message
    assert "Re-export" in caught.value.message
    create_database.assert_not_called()
    import_dataset.assert_not_called()


def test_import_charts_command_ignores_filter_box_without_dataset(
    mocker: MockerFixture, session: Session
) -> None:
    """Obsolete filter-box charts are skipped on import, so a bundle holding
    only one of them (without its dataset) is not a format error."""
    from superset.commands.chart.importers.v1 import ImportChartsCommand

    configs = _chart_bundle_configs()
    del configs["datasets/examples/video_game_sales.yaml"]
    del configs["databases/examples.yaml"]
    for config in configs.values():
        config["viz_type"] = "filter_box"
    mocker.patch(
        "superset.commands.chart.importers.v1.get_default_viewers_for_current_user",
        return_value=[],
    )
    import_charts = mocker.patch(
        "superset.commands.chart.importers.v1.import_charts", return_value=[]
    )

    ImportChartsCommand._import(configs)

    assert import_charts.call_args.args[0] == []


DATASET_FILE = "datasets/imported_dataset.yaml"


def chart_bundle(max_span_weeks: int) -> dict[str, str]:
    from tests.integration_tests.fixtures.importexport import (
        database_config,
        dataset_config,
        metadata_files,
    )

    dataset = copy.deepcopy(dataset_config)
    dataset["extra"] = {
        "time_range_limits": {
            "schema_version": 1,
            "max_span": {"quantity": max_span_weeks, "time_grain": "P1W"},
            "max_look_back": None,
            "max_look_forward": None,
        }
    }
    return {
        "metadata.yaml": yaml.safe_dump(metadata_files["chart"]),
        "databases/imported_database.yaml": yaml.safe_dump(database_config),
        DATASET_FILE: yaml.safe_dump(dataset),
        "charts/imported_chart.yaml": yaml.safe_dump(chart_config),
    }


@pytest.fixture
def limits(mocker: MockerFixture, session_with_schema: Session) -> None:
    from flask import current_app

    set_limits_flag(mocker)
    mocker.patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": DEMO_GLOBAL})
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")


def count_rows(session: Session) -> tuple[int, int, int]:
    return (
        session.query(Database).count(),
        session.query(SqlaTable).count(),
        session.query(Slice).count(),
    )


def test_import_v1_chart_bundle_rejects_a_looser_dataset_extra(
    limits: None, session_with_schema: Session
) -> None:
    """Reject a looser dataset atomically, then import a valid bundle."""
    from superset.commands.chart.importers.v1 import ImportChartsCommand
    from superset.commands.exceptions import CommandInvalidError

    with pytest.raises(CommandInvalidError) as excinfo:
        ImportChartsCommand(chart_bundle(13)).run()

    assert excinfo.value.normalized_messages()[DATASET_FILE] == {
        "extra": {
            "time_range_limits.max_span.quantity": [
                "Dataset maximum span must be 12 weeks or less."
            ]
        }
    }
    assert count_rows(session_with_schema) == (0, 0, 0)

    ImportChartsCommand(chart_bundle(12)).run()
    assert count_rows(session_with_schema) == (1, 1, 1)


def test_import_v1_chart_bundle_without_dataset_file_fails(
    limits: None, session_with_schema: Session
) -> None:
    """End to end: a bundle whose chart file references a dataset that is
    not in the bundle is a 400 and persists nothing, not a silent success
    that imports no chart."""
    from superset.commands.chart.importers.v1 import ImportChartsCommand
    from superset.commands.importers.v1.errors import ImportBundleError

    contents = chart_bundle(6)
    del contents[DATASET_FILE]
    del contents["databases/imported_database.yaml"]

    with pytest.raises(ImportBundleError) as caught:
        ImportChartsCommand(contents).run()

    assert caught.value.status == 400
    assert "missing a dataset" in caught.value.message
    assert count_rows(session_with_schema) == (0, 0, 0)


def test_import_v1_chart_bundle_bad_global_is_unavailable(
    limits: None, session_with_schema: Session, mocker: MockerFixture
) -> None:
    """Reject an invalid global policy without persisting bundle objects."""
    from flask import current_app

    from superset.commands.chart.importers.dispatcher import ImportChartsCommand
    from superset.time_range_limits.policy import TimeRangeLimitsUnavailableError

    mocker.patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": {}})

    with pytest.raises(TimeRangeLimitsUnavailableError):
        ImportChartsCommand(chart_bundle(12)).run()
    assert count_rows(session_with_schema) == (0, 0, 0)


@pytest.mark.parametrize("physical_identity", [False, True])
def test_chart_import_reuses_dataset_without_validating_unwritten_policy(
    limits: None, session_with_schema: Session, physical_identity: bool
) -> None:
    """A reused dataset retains its own policy despite a looser bundled value."""
    from uuid import uuid4

    from superset.commands.chart.importers.v1 import ImportChartsCommand

    ImportChartsCommand(chart_bundle(6)).run()
    dataset = session_with_schema.query(SqlaTable).one()
    original_extra = dataset.extra
    session_with_schema.query(Slice).delete()
    session_with_schema.flush()
    contents = chart_bundle(13)
    if physical_identity:
        config = yaml.safe_load(contents[DATASET_FILE])
        config["uuid"] = str(uuid4())
        contents[DATASET_FILE] = yaml.safe_dump(config)
        chart = yaml.safe_load(contents["charts/imported_chart.yaml"])
        chart["dataset_uuid"] = config["uuid"]
        contents["charts/imported_chart.yaml"] = yaml.safe_dump(chart)
    ImportChartsCommand(contents).run()
    session_with_schema.refresh(dataset)
    assert dataset.extra == original_extra
    assert count_rows(session_with_schema) == (1, 1, 1)


@pytest.mark.parametrize("operation", ["create", "overwrite", "restore"])
def test_dataset_import_still_checks_policies_it_writes(
    limits: None, session_with_schema: Session, operation: str
) -> None:
    """Skipping a reused policy must not exempt creation or mutation."""
    from superset.commands.chart.importers.v1 import ImportChartsCommand
    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand
    from superset.commands.exceptions import CommandInvalidError
    from tests.integration_tests.fixtures.importexport import metadata_files

    if operation != "create":
        ImportChartsCommand(chart_bundle(6)).run()
        dataset = session_with_schema.query(SqlaTable).one()
        if operation == "restore":
            dataset.deleted_at = datetime(2026, 10, 21, tzinfo=timezone.utc)
            session_with_schema.commit()
    contents = chart_bundle(13)
    contents.pop("charts/imported_chart.yaml")
    contents["metadata.yaml"] = yaml.safe_dump(metadata_files["dataset"])
    with pytest.raises(CommandInvalidError) as excinfo:
        ImportDatasetsCommand(contents, overwrite=operation == "overwrite").run()
    assert excinfo.value.normalized_messages()[DATASET_FILE] == {
        "extra": {
            "time_range_limits.max_span.quantity": [
                "Dataset maximum span must be 12 weeks or less."
            ]
        }
    }


def test_import_command_reports_failed_deferred_data_load(
    mocker: MockerFixture, session_with_schema: Session
) -> None:
    """
    A data load that fails after the bundle's files are imported is reported
    against its dataset file and database, like a failure during the import
    step: a database error is a 400 with connection text and a reference.
    """
    from types import SimpleNamespace

    from sqlalchemy.exc import OperationalError

    from superset.commands.chart.importers.v1 import ImportChartsCommand
    from superset.commands.dataset.importers.v1 import utils
    from superset.commands.importers.v1.errors import ImportAssetError
    from superset.databases.error_provenance import mark_database_engine_error
    from tests.integration_tests.fixtures.importexport import (
        database_config,
        dataset_config,
        metadata_files,
    )

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    dataset = copy.deepcopy(dataset_config)
    dataset["data"] = "https://example.com/data.csv"
    contents = {
        "metadata.yaml": yaml.safe_dump(metadata_files["chart"]),
        "databases/imported_database.yaml": yaml.safe_dump(database_config),
        DATASET_FILE: yaml.safe_dump(dataset),
        "charts/imported_chart.yaml": yaml.safe_dump(chart_config),
    }
    mocker.patch.object(Database, "has_table", return_value=False)
    mocker.patch.object(utils, "_loads_inside_transaction", return_value=False)
    mocker.patch.object(utils, "_drop_table")
    error = OperationalError(None, None, Exception("secret-driver-text"))
    # Raised by the destination connection's engine, which marks its errors.
    mark_database_engine_error(SimpleNamespace(sqlalchemy_exception=error))
    load_data = mocker.patch.object(utils, "load_data", side_effect=error)

    with pytest.raises(ImportAssetError) as excinfo:
        ImportChartsCommand(contents).run()

    load_data.assert_called_once()
    assert excinfo.value.__cause__ is error
    assert excinfo.value.status == 400
    assert (
        f'Could not import {DATASET_FILE} (database "imported_database").'
        in excinfo.value.message
    )
    assert "A database operation failed." in excinfo.value.message
    assert "chart bundle" not in excinfo.value.message
    assert "Reference: " in excinfo.value.message
    assert "secret-driver-text" not in excinfo.value.message

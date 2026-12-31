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
"""Authorization boundaries for Mixed Timeseries secondary datasources."""

from typing import Any
from unittest.mock import MagicMock, PropertyMock

import pytest
from flask import current_app
from pytest_mock import MockerFixture
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from superset.commands.deletion_retention.purge_policy import (
    _detach_dataset_charts,
    detach_semantic_view_charts,
)
from superset.common.chart_data import ChartDataResultType
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.exceptions import SupersetSecurityException
from superset.extensions import appbuilder
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.security.guest_token import GuestToken, GuestUser
from superset.security.manager import (
    _chartless_allowed_extras,
    _matches_chart_datasource_or_secondary,
    _stored_params_for_target,
    query_context_modified,
    SupersetSecurityManager,
)
from superset.semantic_layers.models import SemanticView
from superset.time_range_limits.enforcement import _has_member_chart
from superset.utils import json


def _datasource(kind: str, source_id: int) -> SqlaTable | SemanticView:
    if kind == "table":
        return SqlaTable(
            id=source_id,
            table_name=f"table_{source_id}",
            perm=f"[table_{source_id}](id:{source_id})",
        )
    return SemanticView(
        id=source_id,
        name=f"view_{source_id}",
        perm=f"[view_{source_id}](id:{source_id})",
    )


def _chart(
    *,
    viz_type: str = "mixed_timeseries",
    secondary_id: int | None = 2,
    secondary_type: str | None = "table",
) -> Slice:
    return Slice(
        id=10,
        datasource_id=1,
        datasource_type="table",
        viz_type=viz_type,
        params=json.dumps(
            {
                "viz_type": viz_type,
                "use_secondary_dataset": True,
                "datasource_b": f"{secondary_id}__{secondary_type}",
            }
        ),
        secondary_datasource_id=secondary_id,
        secondary_datasource_type=secondary_type,
    )


@pytest.fixture
def manager(app_context: None, mocker: MockerFixture) -> SupersetSecurityManager:
    """Keep contextual authorization real while closing unrelated grants."""
    security_manager = SupersetSecurityManager(appbuilder)
    mocker.patch.object(security_manager, "can_access_schema", return_value=False)
    mocker.patch.object(security_manager, "can_access", return_value=False)
    mocker.patch.object(
        security_manager, "_semantic_layer_grant_allows", return_value=False
    )
    mocker.patch.object(security_manager, "is_editor", return_value=False)
    mocker.patch.object(security_manager, "is_viewer", return_value=True)
    mocker.patch.object(
        security_manager, "has_promiscuous_dashboard_access", return_value=True
    )
    mocker.patch.object(
        security_manager, "has_promiscuous_chart_access", return_value=True
    )
    mocker.patch.object(security_manager, "can_access_dashboard", return_value=True)
    mocker.patch.object(security_manager, "is_guest_user", return_value=False)
    mocker.patch.object(
        security_manager, "get_current_guest_user_if_guest", return_value=None
    )
    mocker.patch("superset.is_feature_enabled", return_value=True)
    # Keep the chart-viewer fallback closed unless a test explicitly exercises it,
    # so dashboard membership and dashboard access remain the deciding path.
    mocker.patch.dict(current_app.config, {"VIEWER_PROMISCUOUS_MODE": False})
    return security_manager


def _dashboard_context(
    mocker: MockerFixture,
    manager: SupersetSecurityManager,
    *,
    source: SqlaTable | SemanticView,
    chart: Slice,
    member: bool = True,
) -> MagicMock:
    dashboard = Dashboard(id=20, slices=[chart] if member else [])
    lookup = mocker.patch.object(manager.session, "query")
    lookup.side_effect = lambda model: MagicMock(
        **{
            "filter.return_value.one_or_none.return_value": dashboard
            if model is Dashboard
            else chart
        }
    )
    return MagicMock(
        datasource=source,
        form_data={"slice_id": chart.id, "dashboardId": dashboard.id},
        queries=[],
        slice_=chart,
    )


@pytest.mark.parametrize(
    "source_id,source_type,viz_type,secondary_id,secondary_type,expected",
    [
        pytest.param(1, "table", "table", None, None, True, id="primary"),
        pytest.param(2, "table", "mixed_timeseries", 2, "table", True, id="secondary"),
        pytest.param(
            3, "table", "mixed_timeseries", 2, "table", False, id="foreign-id"
        ),
        pytest.param(
            2,
            "semantic_view",
            "mixed_timeseries",
            2,
            "table",
            False,
            id="wrong-type",
        ),
        pytest.param(2, "table", "table", 2, "table", False, id="wrong-viz-type"),
        pytest.param(
            2, "table", "mixed_timeseries", None, "table", False, id="missing-id"
        ),
        pytest.param(2, "table", "mixed_timeseries", 2, None, False, id="missing-type"),
    ],
)
def test_chart_datasource_match_is_bound_to_saved_typed_identity(
    source_id: int,
    source_type: str,
    viz_type: str,
    secondary_id: int | None,
    secondary_type: str | None,
    expected: bool,
) -> None:
    chart = _chart(
        viz_type=viz_type,
        secondary_id=secondary_id,
        secondary_type=secondary_type,
    )

    assert (
        _matches_chart_datasource_or_secondary(
            _datasource(source_type, source_id), chart
        )
        is expected
    )


@pytest.mark.parametrize("kind", ["table", "semantic_view"])
def test_dashboard_viewer_can_query_saved_secondary(
    manager: SupersetSecurityManager,
    mocker: MockerFixture,
    kind: str,
) -> None:
    chart = _chart(secondary_type=kind)
    source = _datasource(kind, 2)
    context = _dashboard_context(
        mocker, manager, source=source, chart=chart, member=True
    )
    rls_guard = mocker.patch.object(manager, "raise_for_unsupported_guest_rls")

    manager.raise_for_access(query_context=context)

    rls_guard.assert_called_once_with(source)


def test_saved_secondary_query_preserves_generated_sql_rls(
    manager: SupersetSecurityManager,
    mocker: MockerFixture,
) -> None:
    """A Dataset B dashboard grant does not bypass its normal RLS predicates."""
    engine = create_engine("sqlite://")
    database = Database(id=1, database_name="analytic", sqlalchemy_uri="sqlite://")
    mocker.patch.object(database, "_get_sqla_engine", return_value=engine)
    secondary = SqlaTable(
        id=2,
        table_name="secondary_rows",
        schema="main",
        database=database,
        columns=[TableColumn(column_name="tenant_id", type="INTEGER")],
    )
    chart = _chart()
    context = _dashboard_context(
        mocker, manager, source=secondary, chart=chart, member=True
    )
    rls_rule = MagicMock(clause="tenant_id = 7", group_key=None)
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_rls_filters",
        side_effect=lambda datasource: [rls_rule] if datasource.id == 2 else [],
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_guest_rls_filters",
        return_value=[],
    )

    try:
        manager.raise_for_access(query_context=context)
        sql = secondary.get_query_str(
            {
                "columns": ["tenant_id"],
                "metrics": [],
                "filter": [],
                "is_timeseries": False,
                "extras": {},
            }
        )
    finally:
        engine.dispose()

    assert "tenant_id = 7" in sql


@pytest.mark.parametrize(
    "source,viz_type,secondary_id,secondary_type,member,dashboard_allowed",
    [
        pytest.param(
            _datasource("table", 3),
            "mixed_timeseries",
            2,
            "table",
            True,
            True,
            id="forged-dataset",
        ),
        pytest.param(
            _datasource("semantic_view", 2),
            "mixed_timeseries",
            2,
            "table",
            True,
            True,
            id="forged-type",
        ),
        pytest.param(
            _datasource("table", 2),
            "mixed_timeseries",
            None,
            None,
            True,
            True,
            id="not-declared",
        ),
        pytest.param(
            _datasource("table", 2),
            "table",
            2,
            "table",
            True,
            True,
            id="not-mixed-timeseries",
        ),
        pytest.param(
            _datasource("table", 2),
            "mixed_timeseries",
            2,
            "table",
            False,
            True,
            id="chart-not-on-dashboard",
        ),
        pytest.param(
            _datasource("table", 2),
            "mixed_timeseries",
            2,
            "table",
            True,
            False,
            id="dashboard-denied",
        ),
    ],
)
def test_dashboard_secondary_access_fails_closed(
    manager: SupersetSecurityManager,
    mocker: MockerFixture,
    source: SqlaTable | SemanticView,
    viz_type: str,
    secondary_id: int | None,
    secondary_type: str | None,
    member: bool,
    dashboard_allowed: bool,
) -> None:
    chart = _chart(
        viz_type=viz_type,
        secondary_id=secondary_id,
        secondary_type=secondary_type,
    )
    context = _dashboard_context(
        mocker, manager, source=source, chart=chart, member=member
    )
    mocker.patch.object(manager, "can_access_dashboard", return_value=dashboard_allowed)

    with pytest.raises(SupersetSecurityException):
        manager.raise_for_access(query_context=context)


@pytest.mark.parametrize(
    "source_id,viewer_mode,expected",
    [
        pytest.param(2, True, True, id="declared-secondary"),
        pytest.param(3, True, False, id="foreign-dataset"),
        pytest.param(2, False, False, id="viewer-mode-disabled"),
    ],
)
def test_chart_viewer_secondary_access_is_scoped_to_saved_chart(
    manager: SupersetSecurityManager,
    mocker: MockerFixture,
    source_id: int,
    viewer_mode: bool,
    expected: bool,
) -> None:
    chart = _chart()
    mocker.patch.object(
        manager.session, "query"
    ).return_value.filter.return_value.one_or_none.return_value = chart
    mocker.patch.dict(current_app.config, {"VIEWER_PROMISCUOUS_MODE": viewer_mode})
    context = MagicMock(
        datasource=_datasource("table", source_id),
        form_data={"slice_id": chart.id},
        queries=[],
        slice_=chart,
    )

    if expected:
        manager.raise_for_access(query_context=context)
    else:
        with pytest.raises(SupersetSecurityException):
            manager.raise_for_access(query_context=context)


@pytest.mark.parametrize(
    "allowed_datasets,expected",
    [
        pytest.param(None, True, id="claim-omitted"),
        pytest.param([2], True, id="secondary-listed"),
        pytest.param([1], False, id="only-primary-listed"),
        pytest.param([], False, id="empty-allowlist"),
    ],
)
def test_guest_secondary_access_preserves_dataset_allowlist(
    manager: SupersetSecurityManager,
    mocker: MockerFixture,
    allowed_datasets: list[int] | None,
    expected: bool,
) -> None:
    chart = _chart()
    source = _datasource("table", 2)
    context = _dashboard_context(
        mocker, manager, source=source, chart=chart, member=True
    )
    token: GuestToken = {
        "user": {},
        "resources": [],
        "rls_rules": [],
        "iat": 0,
        "exp": 1,
    }
    if allowed_datasets is not None:
        token["datasets"] = allowed_datasets
    guest = GuestUser(token=token, roles=[])
    mocker.patch.object(manager, "is_guest_user", return_value=True)
    mocker.patch.object(manager, "is_viewer", return_value=False)
    mocker.patch.object(manager, "get_current_guest_user_if_guest", return_value=guest)
    mocker.patch("superset.security.manager.query_context_modified", return_value=False)

    if expected:
        manager.raise_for_access(query_context=context)
    else:
        with pytest.raises(SupersetSecurityException):
            manager.raise_for_access(query_context=context)


def test_guest_modified_secondary_query_is_denied_before_dashboard_grant(
    manager: SupersetSecurityManager,
    mocker: MockerFixture,
) -> None:
    chart = _chart()
    context = _dashboard_context(
        mocker,
        manager,
        source=_datasource("table", 2),
        chart=chart,
        member=True,
    )
    mocker.patch.object(manager, "is_guest_user", return_value=True)
    dashboard_access = mocker.patch.object(
        manager, "can_access_dashboard", return_value=True
    )
    mocker.patch("superset.security.manager.query_context_modified", return_value=True)

    with pytest.raises(SupersetSecurityException):
        manager.raise_for_access(query_context=context)

    dashboard_access.assert_not_called()


def test_native_filter_does_not_inherit_chart_secondary_grant(
    manager: SupersetSecurityManager,
    mocker: MockerFixture,
) -> None:
    chart = _chart()
    dashboard = Dashboard(
        id=20,
        slices=[chart],
        json_metadata=json.dumps(
            {
                "native_filter_configuration": [
                    {
                        "id": "F1",
                        "targets": [{"datasetId": 1, "datasourceType": "table"}],
                    }
                ]
            }
        ),
    )
    mocker.patch.object(
        manager.session, "query"
    ).return_value.filter.return_value.one_or_none.return_value = dashboard
    context = MagicMock(
        datasource=_datasource("table", 2),
        form_data={
            "dashboardId": dashboard.id,
            "type": "NATIVE_FILTER",
            "native_filter_id": "F1",
        },
        queries=[],
        slice_=None,
    )

    with pytest.raises(SupersetSecurityException):
        manager.raise_for_access(query_context=context)


def test_multilayer_child_does_not_inherit_secondary_grant(
    manager: SupersetSecurityManager,
    mocker: MockerFixture,
) -> None:
    child = _chart()
    parent = Slice(
        id=11, datasource_id=1, datasource_type="table", viz_type="deck_multi"
    )
    dashboard = Dashboard(id=20, slices=[parent])
    lookup = mocker.patch.object(manager.session, "query")
    lookup.return_value.filter.return_value.one_or_none.side_effect = [
        dashboard,
        parent,
        child,
    ]
    mocker.patch.object(
        manager, "_validate_child_in_parent_multilayer", return_value=True
    )
    context = MagicMock(
        datasource=_datasource("table", 2),
        form_data={
            "dashboardId": dashboard.id,
            "slice_id": child.id,
            "parent_slice_id": parent.id,
        },
        queries=[],
        slice_=child,
    )

    with pytest.raises(SupersetSecurityException):
        manager.raise_for_access(query_context=context)


def test_drill_by_does_not_inherit_secondary_grant(
    manager: SupersetSecurityManager,
    mocker: MockerFixture,
) -> None:
    chart = _chart()
    source = _datasource("table", 2)
    mocker.patch.object(type(source), "has_drill_by_columns", return_value=True)
    dashboard = Dashboard(id=20, slices=[chart])
    mocker.patch.object(
        manager.session, "query"
    ).return_value.filter.return_value.one_or_none.return_value = chart

    assert (
        manager.has_drill_access(
            {"slice_id": 0, "chart_id": chart.id, "groupby": ["region"]},
            dashboard,
            source,
        )
        is False
    )


def test_drill_to_detail_does_not_inherit_secondary_grant(
    manager: SupersetSecurityManager,
    mocker: MockerFixture,
) -> None:
    chart = _chart()
    dashboard = Dashboard(id=20, slices=[chart])
    mocker.patch.object(dashboard, "has_member_datasource", return_value=False)
    source = _datasource("table", 2)

    with pytest.raises(SupersetSecurityException):
        manager.raise_for_access(
            datasource=source,
            dashboard=dashboard,
        )


PRIMARY_METRIC = "sum__revenue"
SECONDARY_METRIC = "sum__spend"
PRIMARY_AXIS = "sold_at"
SECONDARY_AXIS = "spent_at"
PRIMARY_GROUP = "region"
SECONDARY_GROUP = "channel"
PRIMARY_FILTER = {
    "clause": "WHERE",
    "expressionType": "SQL",
    "sqlExpression": "region = 'North America'",
}
SECONDARY_FILTER = {
    "clause": "WHERE",
    "expressionType": "SQL",
    "sqlExpression": "channel = 'Search'",
}
SHARED_ANNOTATION = {
    "annotationType": "EVENT",
    "name": "Campaign",
    "sourceType": "NATIVE",
    "value": 7,
}


def _tamper_check_context(
    target: str,
    *,
    form_overrides: dict[str, Any] | None = None,
    query_overrides: dict[str, Any] | None = None,
    datasource_id: int | None = None,
) -> MagicMock:
    """Build a distinct A/B payload for the guest anti-tamper comparator."""
    chart = _chart()
    chart.params = json.dumps(
        {
            "viz_type": "mixed_timeseries",
            "use_secondary_dataset": True,
            "datasource_b": "2__table",
            "metrics": [PRIMARY_METRIC],
            "metrics_b": [SECONDARY_METRIC],
            "x_axis": PRIMARY_AXIS,
            "x_axis_b": SECONDARY_AXIS,
            "groupby": [PRIMARY_GROUP],
            "groupby_b": [SECONDARY_GROUP],
            "series_limit_metric": PRIMARY_METRIC,
            "series_limit_metric_b": SECONDARY_METRIC,
            "orderby": [[PRIMARY_METRIC, False]],
            "orderby_b": [[SECONDARY_METRIC, False]],
            "adhoc_filters": [PRIMARY_FILTER],
            "adhoc_filters_b": [SECONDARY_FILTER],
            "annotation_layers": [SHARED_ANNOTATION],
        }
    )
    chart.query_context = json.dumps(
        {
            "queries": [
                {
                    "metrics": ["primary_snapshot_only"],
                    "columns": ["primary_snapshot_column"],
                }
            ]
        }
    )

    if target == "A":
        metric = PRIMARY_METRIC
        axis = PRIMARY_AXIS
        group = PRIMARY_GROUP
        sql_filter = PRIMARY_FILTER
        source_id = 1
    else:
        metric = SECONDARY_METRIC
        axis = SECONDARY_AXIS
        group = SECONDARY_GROUP
        sql_filter = SECONDARY_FILTER
        source_id = 2

    form_data: dict[str, Any] = {
        "slice_id": chart.id,
        "metrics": [metric],
        "x_axis": axis,
        "groupby": [group],
        "series_limit_metric": metric,
        "orderby": [[metric, False]],
        "adhoc_filters": [sql_filter],
        "annotation_layers": [SHARED_ANNOTATION],
    }
    form_data.update(form_overrides or {})

    query_data: dict[str, Any] = {
        "metrics": [metric],
        "columns": [axis, group],
        "series_limit_metric": metric,
        "orderby": [[metric, False]],
        "annotation_layers": [SHARED_ANNOTATION],
    }
    query_data.update(query_overrides or {})

    context = MagicMock()
    context.datasource = _datasource("table", datasource_id or source_id)
    context.form_data = form_data
    context.queries = [QueryObject(**query_data)]
    context.result_type = ChartDataResultType.FULL
    context.slice_ = chart
    context._from_cache_replay = False
    return context


@pytest.mark.parametrize("target", ["A", "B"])
def test_guest_tamper_check_accepts_saved_target_controls(target: str) -> None:
    assert query_context_modified(_tamper_check_context(target)) is False


@pytest.mark.parametrize(
    "form_overrides,query_overrides",
    [
        pytest.param(
            {"metrics": [PRIMARY_METRIC]},
            {"metrics": [PRIMARY_METRIC]},
            id="metric",
        ),
        pytest.param(
            {"x_axis": PRIMARY_AXIS},
            {"columns": [PRIMARY_AXIS, SECONDARY_GROUP]},
            id="x-axis",
        ),
        pytest.param(
            {"groupby": [PRIMARY_GROUP]},
            {"columns": [SECONDARY_AXIS, PRIMARY_GROUP]},
            id="groupby",
        ),
        pytest.param(
            {"series_limit_metric": PRIMARY_METRIC},
            {"series_limit_metric": PRIMARY_METRIC},
            id="series-limit-metric",
        ),
        pytest.param(
            {"orderby": [[PRIMARY_METRIC, False]]},
            {"orderby": [[PRIMARY_METRIC, False]]},
            id="orderby",
        ),
        pytest.param(
            {"adhoc_filters": [PRIMARY_FILTER]},
            {},
            id="sql-filter",
        ),
    ],
)
def test_guest_tamper_check_rejects_query_b_controls_from_query_a(
    form_overrides: dict[str, Any],
    query_overrides: dict[str, Any],
) -> None:
    context = _tamper_check_context(
        "B",
        form_overrides=form_overrides,
        query_overrides=query_overrides,
    )

    assert query_context_modified(context) is True


def test_guest_tamper_check_rejects_novel_query_b_annotation() -> None:
    injected = {**SHARED_ANNOTATION, "value": 8}
    context = _tamper_check_context(
        "B",
        form_overrides={"annotation_layers": [injected]},
        query_overrides={"annotation_layers": [injected]},
    )

    assert query_context_modified(context) is True


def test_guest_tamper_check_rejects_novel_query_b_sql_extras() -> None:
    context = _tamper_check_context(
        "B",
        query_overrides={"extras": {"where": "(1 = 1)"}},
    )

    assert query_context_modified(context) is True


@pytest.mark.parametrize(
    "form_overrides,query_overrides",
    [
        pytest.param(
            {"metrics": ["primary_snapshot_only"]},
            {"metrics": ["primary_snapshot_only"]},
            id="metric",
        ),
        pytest.param(
            {"x_axis": "primary_snapshot_column"},
            {"columns": ["primary_snapshot_column", SECONDARY_GROUP]},
            id="column",
        ),
    ],
)
def test_guest_tamper_check_does_not_authorize_query_b_from_primary_snapshot(
    form_overrides: dict[str, Any],
    query_overrides: dict[str, Any],
) -> None:
    context = _tamper_check_context(
        "B",
        form_overrides=form_overrides,
        query_overrides=query_overrides,
    )

    assert query_context_modified(context) is True


def test_guest_tamper_check_rejects_datasource_not_saved_on_chart() -> None:
    context = _tamper_check_context("B", datasource_id=3)

    assert query_context_modified(context) is True


def _enable_guest(
    manager: SupersetSecurityManager,
    mocker: MockerFixture,
    context: MagicMock,
) -> None:
    """Bind a target-aware query context to an authorized guest dashboard."""
    dashboard = Dashboard(id=20, slices=[context.slice_])
    context.form_data["dashboardId"] = dashboard.id
    lookup = mocker.patch.object(manager.session, "query")
    lookup.side_effect = lambda model: MagicMock(
        **{
            "filter.return_value.one_or_none.return_value": dashboard
            if model is Dashboard
            else context.slice_
        }
    )
    guest = GuestUser(
        token={
            "user": {},
            "resources": [],
            "rls_rules": [],
            "iat": 0,
            "exp": 1,
        },
        roles=[],
    )
    mocker.patch.object(manager, "is_guest_user", return_value=True)
    mocker.patch.object(manager, "is_viewer", return_value=False)
    mocker.patch.object(manager, "get_current_guest_user_if_guest", return_value=guest)


def test_guest_can_execute_saved_query_b_controls(
    manager: SupersetSecurityManager,
    mocker: MockerFixture,
) -> None:
    context = _tamper_check_context("B")
    _enable_guest(manager, mocker, context)

    manager.raise_for_access(query_context=context)


def test_guest_cannot_execute_query_b_with_query_a_metric(
    manager: SupersetSecurityManager,
    mocker: MockerFixture,
) -> None:
    context = _tamper_check_context(
        "B",
        form_overrides={"metrics": [PRIMARY_METRIC]},
        query_overrides={"metrics": [PRIMARY_METRIC]},
    )
    _enable_guest(manager, mocker, context)

    with pytest.raises(SupersetSecurityException):
        manager.raise_for_access(query_context=context)


@pytest.mark.parametrize(
    "params",
    [
        "{not valid json",
        "[]",
        json.dumps({"use_secondary_dataset": False, "datasource_b": "2__table"}),
        json.dumps({"use_secondary_dataset": True, "datasource_b": "3__table"}),
    ],
)
def test_stale_secondary_columns_grant_nothing(params: str) -> None:
    """Params rewritten outside the update command revoke the saved grant."""
    chart = _chart()
    chart.params = params

    assert chart.secondary_datasource_ref is None


def test_primary_target_does_not_accept_query_b_sql() -> None:
    """Query B's saved SQL must not be replayable against Dataset A."""
    chart = _chart()
    chart.params = json.dumps(
        {
            "use_secondary_dataset": True,
            "datasource_b": "2__table",
            "where_b": "secret = 1",
        }
    )
    params = _stored_params_for_target(chart, _datasource("table", 1))

    assert params is not None
    assert "where_b" not in params


@pytest.mark.parametrize("flow", ["Drill to Detail", "Drill By"])
@pytest.mark.parametrize(
    ("datasource_b", "query_b_allowed"), [("2__table", False), ("1__table", True)]
)
def test_chartless_requests_keep_query_b_sql_with_its_dataset(
    mocker: MockerFixture, flow: str, datasource_b: str, query_b_allowed: bool
) -> None:
    """Chartless callers read Query B's SQL only when it targets the same dataset."""
    chart = _chart()
    chart.id = 10
    chart.params = json.dumps(
        {
            "use_secondary_dataset": True,
            "datasource_b": datasource_b,
            "where": "a = 1",
            "where_b": "secret = 1",
        }
    )
    dashboard = MagicMock(slices=[chart])
    mocker.patch(
        "superset.security.manager._guest_form_data_dashboard",
        return_value=dashboard,
    )
    mocker.patch("superset.security.manager._load_chart", return_value=chart)
    query_context = MagicMock(
        datasource=_datasource("table", 1),
        form_data={"slice_id": 0, "chart_id": 10},
    )

    allowed = _chartless_allowed_extras(query_context, flow)  # type: ignore[arg-type]

    assert "a = 1" in allowed
    assert ("secret = 1" in allowed) is query_b_allowed


@pytest.mark.parametrize(("source_id", "expected"), [(1, True), (2, True), (3, False)])
def test_secondary_counts_as_dashboard_member(
    app_context: None, source_id: int, expected: bool
) -> None:
    """Dashboard time range limits reach both datasets of a chart."""
    chart = _chart()
    dashboard = Dashboard(id=5, slices=[chart])

    assert (
        _has_member_chart(dashboard, _datasource("table", source_id), chart.id)
        is expected
    )


@pytest.mark.parametrize("params_declare_it", [True, False])
def test_unloaded_dashboard_secondary_membership(
    session: Session, params_declare_it: bool
) -> None:
    """The database lookup also requires the params to declare the secondary."""
    Slice.metadata.create_all(session.get_bind())
    chart = _chart()
    if not params_declare_it:
        chart.params = json.dumps({"use_secondary_dataset": False})
    session.add(Dashboard(id=5, slices=[chart]))
    session.commit()
    dashboard = session.get(Dashboard, 5)
    session.expire(dashboard, ["slices"])

    assert (
        _has_member_chart(dashboard, _datasource("table", 2), 10) is params_declare_it
    )


def test_guest_query_b_on_the_primary_dataset() -> None:
    """Query B on the chart's own dataset keeps the saved query context."""
    chart = _chart(secondary_id=1)
    params = {**chart.params_dict, "metrics": ["a"], "metrics_b": ["b"]}
    chart.params = json.dumps(params)
    chart.query_context = json.dumps(
        {"queries": [{"metrics": ["a"]}, {"metrics": ["b"]}]}
    )
    context = MagicMock()
    context.datasource = _datasource("table", 1)
    context.form_data = {"slice_id": chart.id, **params}
    context.queries = [QueryObject(metrics=["b"])]
    context.result_type = ChartDataResultType.FULL
    context.slice_ = chart
    context._from_cache_replay = False

    assert query_context_modified(context) is False


def test_guest_labels_survive_a_saved_secondary(app_context: None) -> None:
    """Member labels of the chart's own dataset stay requestable."""
    chart = _chart()
    chart.params = json.dumps(
        {**chart.params_dict, "groupby": ["country"], "metrics": ["count"]}
    )

    assert SupersetSecurityManager.guest_queryable_chart_members(chart) == (
        {"country"},
        {"count"},
    )


@pytest.mark.parametrize("secondary_allowed", [True, False])
@pytest.mark.parametrize("allowed_datasets", [None, [1, 2], [1]])
def test_guest_token_minting_checks_saved_secondary(
    manager: SupersetSecurityManager,
    mocker: MockerFixture,
    secondary_allowed: bool,
    allowed_datasets: list[int] | None,
) -> None:
    """Minting requires access to a secondary that the token would grant."""
    primary = _datasource("table", 1)
    secondary = _datasource("table", 2)
    mocker.patch.object(manager, "is_admin", return_value=False)
    mocker.patch.object(manager, "is_viewer", return_value=False)
    mocker.patch.object(
        Slice, "resolved_datasource", new_callable=PropertyMock, return_value=primary
    )
    mocker.patch("superset.commands.utils.get_datasource_by_id", return_value=secondary)
    mocker.patch.object(
        manager,
        "can_access_datasource",
        side_effect=lambda source: source is primary or secondary_allowed,
    )
    mocker.patch.object(
        manager, "get_datasource_access_error_object", return_value=MagicMock()
    )
    dashboard = Dashboard(id=20, slices=[_chart()])

    if not secondary_allowed and allowed_datasets != [1]:
        with pytest.raises(SupersetSecurityException):
            manager._raise_for_guest_token_datasource_access(  # noqa: SLF001
                dashboard, allowed_datasets
            )
    else:
        manager._raise_for_guest_token_datasource_access(  # noqa: SLF001
            dashboard, allowed_datasets
        )


@pytest.mark.parametrize("kind", ["table", "semantic_view"])
def test_purge_clears_saved_secondary(session: Session, kind: str) -> None:
    """A purged datasource leaves no secondary grant behind."""
    Slice.metadata.create_all(session.get_bind())
    purged = _chart(secondary_type=kind)
    other = _chart(secondary_id=3, secondary_type=kind)
    other.id = 11
    session.add_all([purged, other])
    session.commit()

    if kind == "table":
        _detach_dataset_charts(session, 2)
    else:
        detach_semantic_view_charts(session, MagicMock(), 2)
    session.expire_all()

    assert purged.secondary_datasource_id is None
    assert purged.secondary_datasource_type is None
    assert other.secondary_datasource_id == 3

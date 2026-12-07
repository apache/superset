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

from unittest.mock import MagicMock

import pytest
from flask import current_app
from pytest_mock import MockerFixture

from superset.connectors.sqla.models import SqlaTable
from superset.exceptions import SupersetSecurityException
from superset.extensions import appbuilder
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.security.guest_token import GuestToken, GuestUser
from superset.security.manager import (
    _matches_chart_datasource_or_secondary,
    SupersetSecurityManager,
)
from superset.semantic_layers.models import SemanticView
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
                "datasource_b": "2__table",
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

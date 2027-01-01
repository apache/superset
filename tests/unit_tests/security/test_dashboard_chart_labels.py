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
"""Direct-call coverage for dashboard chart label authorization."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch, PropertyMock

import pytest
from flask import current_app

from superset.common.query_context import QueryContext
from superset.connectors.sqla.models import SqlaTable
from superset.exceptions import SupersetSecurityException
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.security.guest_token import GuestTokenResourceType, GuestUser
from superset.security.manager import (
    _columns_metrics_modified,
    SupersetSecurityManager,
)
from superset.subjects.models import Subject
from superset.utils import json


@pytest.mark.parametrize("is_guest", [False, True])
@pytest.mark.parametrize(
    "is_member,datasource_type",
    [(False, "table"), (True, "semantic_view"), (True, "table")],
)
def test_chart_labels_require_member_chart(
    is_guest: bool, is_member: bool, datasource_type: str
) -> None:
    """The public hook enforces its scope even without the dataset serializer.

    Semantic-view charts are labelled for guests only, and their allowlist check
    uses no id, since the token allowlist is dataset-id space.
    """
    chart: Slice = Slice(id=11, datasource_id=7, datasource_type=datasource_type)
    dashboard: Dashboard = Dashboard(id=17, slices=[chart] if is_member else [])
    manager: MagicMock = MagicMock(spec=SupersetSecurityManager)
    manager.is_guest_user.return_value = is_guest
    manager.can_access_chart.return_value = True
    manager._guest_token_allows_dataset.return_value = True
    manager._guest_may_query_semantic_chart.return_value = True

    is_table: bool = datasource_type == "table"
    expected: bool = is_member and (is_table or is_guest)
    allowed: bool = SupersetSecurityManager.can_access_dashboard_chart_labels(
        manager, dashboard, chart, guest_dashboard_access=True
    )
    assert allowed is expected
    if expected:
        manager.can_access_chart.assert_called_once_with(chart)
    else:
        manager.can_access_chart.assert_not_called()
        manager._guest_token_allows_dataset.assert_not_called()
    if expected and is_guest and is_table:
        manager._guest_token_allows_dataset.assert_called_once_with(7)
    if expected and not is_table:
        manager._guest_token_allows_dataset.assert_not_called()
        manager._guest_may_query_semantic_chart.assert_called_once_with(chart)


def test_semantic_chart_labels_fail_closed_under_guest_allowlist(
    app_context: None,
) -> None:
    """A dataset allowlist naming the view's id still denies its labels."""
    chart = Slice(id=11, datasource_id=7, datasource_type="semantic_view")
    dashboard = Dashboard(id=17, slices=[chart])
    guest = GuestUser(
        {
            "iat": 0,
            "exp": 9999999999,
            "user": {},
            "resources": [{"type": GuestTokenResourceType.DASHBOARD, "id": "17"}],
            "rls_rules": [],
            "datasets": [7],
        },
        roles=[],
    )
    manager: SupersetSecurityManager = object.__new__(SupersetSecurityManager)
    with (
        patch.object(manager, "is_guest_user", return_value=True),
        patch.object(manager, "get_current_guest_user_if_guest", return_value=guest),
    ):
        assert not manager.can_access_dashboard_chart_labels(
            dashboard, chart, guest_dashboard_access=True
        )


@pytest.mark.parametrize(
    "params,expected",
    [
        pytest.param(
            {"metrics": ["revenue"], "groupby": ["CUSTOMERS.REGION"]},
            ({"CUSTOMERS.REGION"}, {"revenue"}),
            id="list-controls",
        ),
        pytest.param(
            {"metric": "revenue", "x_axis": "order_date", "x": "margin"},
            ({"order_date"}, {"revenue", "margin"}),
            id="scalar-controls",
        ),
        pytest.param(
            {"metrics": ["revenue"], "metric_2": "margin", "metrics_b": ["cost"]},
            (set(), {"revenue"}),
            id="unrequestable-controls-without-stored-query",
        ),
        pytest.param(
            {"metrics": [{"expressionType": "SQL", "sqlExpression": "1"}]},
            (set(), set()),
            id="adhoc",
        ),
    ],
)
def test_guest_queryable_chart_members_follow_guest_tamper_check(
    params: dict[str, object], expected: tuple[set[str], set[str]]
) -> None:
    """Only names the guest chart-data check admits are queryable members."""
    chart: Slice = Slice(
        id=11,
        datasource_id=7,
        datasource_type="semantic_view",
        viz_type="echarts_timeseries_bar",
        params=json.dumps(params),
    )
    assert SupersetSecurityManager.guest_queryable_chart_members(chart) == expected


@pytest.mark.parametrize("overridden_method", ["can_access_chart", "raise_for_access"])
@pytest.mark.parametrize("is_guest", [False, True])
def test_chart_labels_honor_base_class_access_wrappers(
    overridden_method: str, is_guest: bool
) -> None:
    """Replacing a stock method in place must not bypass operator restrictions."""
    chart = Slice(id=11, datasource_id=7, datasource_type="table")
    dashboard = Dashboard(id=17, slices=[chart])
    manager = object.__new__(SupersetSecurityManager)
    custom_check = MagicMock()

    def can_access_chart(self: SupersetSecurityManager, chart: Slice) -> bool:
        """Deny the chart through an operator-installed wrapper."""
        custom_check(chart)
        return False

    def raise_for_access(self: SupersetSecurityManager, *, chart: Slice) -> None:
        """Deny the chart through an operator-installed wrapper."""
        custom_check(chart)
        raise SupersetSecurityException(
            self.get_dashboard_access_error_object(dashboard)
        )

    replacement = (
        can_access_chart
        if overridden_method == "can_access_chart"
        else raise_for_access
    )
    with (
        patch.object(manager, "is_guest_user", return_value=is_guest),
        patch.object(manager, "is_editor", return_value=True),
        patch.object(manager, "_guest_token_allows_dataset", return_value=True),
        patch.object(SupersetSecurityManager, overridden_method, replacement),
    ):
        assert not manager.can_access_dashboard_chart_labels(
            dashboard, chart, guest_dashboard_access=True, datasource_access=False
        )
    custom_check.assert_called_once_with(chart)


@pytest.mark.parametrize(
    "is_admin,is_editor,has_viewers,is_viewer,expected",
    [
        pytest.param(True, False, False, False, True, id="admin"),
        pytest.param(False, True, False, False, True, id="editor"),
        pytest.param(False, False, True, True, True, id="viewer"),
        pytest.param(False, False, True, False, False, id="other-viewer"),
        pytest.param(False, False, False, False, False, id="no-grant"),
        pytest.param(False, False, False, True, False, id="no-viewer-list"),
    ],
)
def test_chart_labels_reuse_denied_datasource_access(
    app_context: None,
    is_admin: bool,
    is_editor: bool,
    has_viewers: bool,
    is_viewer: bool,
    expected: bool,
) -> None:
    """Stock chart grants need no repeated datasource permission queries."""
    chart = Slice(
        id=11,
        datasource_id=7,
        datasource_type="table",
        viewers=[Subject(id=23)] if has_viewers else [],
    )
    dashboard = Dashboard(id=17, slices=[chart])
    manager = object.__new__(SupersetSecurityManager)
    with (
        patch.dict(current_app.config, {"EXTRA_RAISE_FOR_ACCESS_BYPASS": None}),
        patch.object(manager, "is_guest_user", return_value=False),
        patch.object(manager, "is_admin", return_value=is_admin),
        patch.object(manager, "is_editor", return_value=is_editor),
        patch.object(manager, "is_viewer", return_value=is_viewer),
        patch.object(
            Slice, "resolved_datasource", new_callable=PropertyMock
        ) as resolved,
        patch.object(manager, "can_view_all_charts", return_value=False),
        patch.object(manager, "can_access_datasource") as datasource_check,
    ):
        assert (
            manager.can_access_dashboard_chart_labels(
                dashboard, chart, datasource_access=False
            )
            is expected
        )
        resolved.assert_not_called()
        datasource_check.assert_not_called()


@pytest.mark.parametrize("datasource_access", [None, True])
def test_chart_labels_keep_full_check_without_denied_datasource_hint(
    app_context: None, datasource_access: bool | None
) -> None:
    """Only an explicitly denied dataset decision enables the shortcut."""
    table = SqlaTable(id=7)
    chart = Slice(id=11, datasource_id=7, datasource_type="table")
    dashboard = Dashboard(id=17, slices=[chart])
    manager = object.__new__(SupersetSecurityManager)
    with (
        patch.dict(current_app.config, {"EXTRA_RAISE_FOR_ACCESS_BYPASS": None}),
        patch.object(manager, "is_guest_user", return_value=False),
        patch.object(manager, "is_admin", return_value=False),
        patch.object(manager, "is_editor", return_value=False),
        patch.object(
            Slice, "resolved_datasource", new_callable=PropertyMock, return_value=table
        ),
        patch.object(manager, "can_view_all_charts", return_value=False),
        patch.object(manager, "can_access_datasource", return_value=True) as check,
    ):
        assert manager.can_access_dashboard_chart_labels(
            dashboard, chart, datasource_access=datasource_access
        )
        check.assert_called_once_with(table)


@pytest.mark.parametrize("bypass_grants_access", [False, True])
def test_chart_labels_preserve_configured_access_bypass(
    app_context: None, bypass_grants_access: bool
) -> None:
    """An operator bypass may grant a chart despite denied datasource access."""
    table = SqlaTable(id=7)
    chart = Slice(id=11, datasource_id=7, datasource_type="table")
    dashboard = Dashboard(id=17, slices=[chart])
    manager = object.__new__(SupersetSecurityManager)
    bypass = MagicMock(return_value=bypass_grants_access)
    with (
        patch.dict(current_app.config, {"EXTRA_RAISE_FOR_ACCESS_BYPASS": bypass}),
        patch.object(manager, "is_guest_user", return_value=False),
        patch.object(manager, "is_admin", return_value=False),
        patch.object(manager, "is_editor", return_value=False),
        patch.object(
            Slice, "resolved_datasource", new_callable=PropertyMock, return_value=table
        ),
        patch.object(manager, "can_view_all_charts", return_value=False),
        patch.object(manager, "can_access_datasource", return_value=False) as check,
    ):
        assert (
            manager.can_access_dashboard_chart_labels(
                dashboard, chart, datasource_access=False
            )
            is bypass_grants_access
        )
        bypass.assert_called_once()
        assert bypass.call_args.kwargs["chart"] is chart
        if bypass_grants_access:
            check.assert_not_called()
        else:
            check.assert_called_once_with(table)


@pytest.mark.parametrize(
    "query_context,expected",
    [
        pytest.param(
            {
                "queries": [
                    {"columns": ["region"], "metrics": ["revenue"]},
                    {"groupby": ["channel"], "metrics": ["cost"]},
                ]
            },
            ({"region", "channel"}, {"revenue", "cost"}),
            id="stored-queries-by-role",
        ),
        pytest.param(
            {
                "queries": [
                    {
                        "columns": [
                            {
                                "label": "order_date",
                                "sqlExpression": "order_date",
                                "columnType": "BASE_AXIS",
                                "isColumnReference": True,
                            },
                            {"label": "x", "sqlExpression": "UPPER(x)"},
                        ],
                        "metrics": [{"expressionType": "SQL", "sqlExpression": "1"}],
                    }
                ]
            },
            ({"order_date"}, set()),
            id="exact-references-only",
        ),
    ],
)
def test_guest_queryable_chart_members_include_stored_query_context(
    query_context: dict[str, object], expected: tuple[set[str], set[str]]
) -> None:
    """The stored query context admits members per role, as the guest check does."""
    chart: Slice = Slice(
        id=11,
        datasource_id=7,
        datasource_type="semantic_view",
        viz_type="mixed_timeseries",
        params="{}",
        query_context=json.dumps(query_context),
    )
    assert SupersetSecurityManager.guest_queryable_chart_members(chart) == expected


@pytest.mark.parametrize(
    "query_context",
    [
        pytest.param("not json", id="unparsable"),
        pytest.param(json.dumps(["queries"]), id="not-an-object"),
        pytest.param(json.dumps({"queries": {"columns": ["region"]}}), id="queries"),
        pytest.param(json.dumps({"queries": ["region"]}), id="query-entry"),
        pytest.param(json.dumps({"queries": [{"columns": 1}]}), id="number-field"),
        pytest.param(json.dumps({"queries": [{"metrics": True}]}), id="bool-field"),
        pytest.param(json.dumps({"queries": [{"groupby": "region"}]}), id="str-field"),
        pytest.param(
            json.dumps({"queries": [{"columns": {"region": 1}}]}), id="dict-field"
        ),
        # Other stored fields that make the real guest check fail.
        pytest.param(json.dumps({"queries": [{"orderby": 1}]}), id="orderby-field"),
        pytest.param(json.dumps({"queries": [{"extras": 1}]}), id="extras-field"),
    ],
)
def test_guest_queryable_chart_members_refuse_unreadable_stored_query(
    query_context: str,
) -> None:
    """A stored query context the guest check cannot read admits nothing."""
    chart: Slice = Slice(
        id=11,
        datasource_id=7,
        datasource_type="semantic_view",
        params=json.dumps({"metric": "margin", "groupby": ["region"]}),
        query_context=query_context,
    )
    assert SupersetSecurityManager.guest_queryable_chart_members(chart) == (
        set(),
        set(),
    )


BASE_AXIS_ORDER_DATE: dict[str, object] = {
    "label": "order_date",
    "sqlExpression": "order_date",
    "columnType": "BASE_AXIS",
    "isColumnReference": True,
}

DIFFERENTIAL_CHARTS: list[Any] = [
    pytest.param(
        {"groupbyRows": ["category"], "metrics": ["revenue"]},
        {"queries": [{"columns": ["category"], "metrics": ["revenue"]}]},
        ({"category"}, {"revenue"}),
        id="pivot-stored-query",
    ),
    pytest.param(
        {
            "groupbyRows": ["region", "city"],
            "groupbyColumns": ["year"],
            "metrics": ["SUM(n)"],
        },
        None,
        ({"region", "city", "year"}, {"SUM(n)"}),
        id="pivot-without-stored-query",
    ),
    pytest.param(
        {"groupbyRows": ["category"], "metrics_b": ["cost"]},
        {"queries": [{"columns": "category", "metrics": "cost"}]},
        (set(), set()),
        id="string-valued-stored-query",
    ),
    pytest.param(
        {"x_axis": BASE_AXIS_ORDER_DATE, "metrics": ["revenue"]},
        None,
        (set(), {"revenue"}),
        id="base-axis-in-params",
    ),
    pytest.param(
        {"x_axis": "order_date", "metrics": ["revenue"]},
        {"queries": [{"columns": [BASE_AXIS_ORDER_DATE], "metrics": ["revenue"]}]},
        ({"order_date"}, {"revenue"}),
        id="base-axis-in-stored-query",
    ),
    pytest.param(
        {
            "groupby": [
                {
                    "label": "region",
                    "sqlExpression": "region",
                    "isColumnReference": True,
                }
            ],
            "metric": "revenue",
        },
        None,
        (set(), {"revenue"}),
        id="exact-reference-in-params",
    ),
]


@pytest.mark.parametrize("params,query_context,expected", DIFFERENTIAL_CHARTS)
def test_guest_queryable_chart_members_match_guest_tamper_check(
    params: dict[str, object],
    query_context: dict[str, object] | None,
    expected: tuple[set[str], set[str]],
) -> None:
    """Every requestable name passes the real guest check in its own role."""
    chart: Slice = Slice(
        id=11,
        datasource_id=7,
        datasource_type="semantic_view",
        viz_type="pivot_table_v2",
        params=json.dumps(params),
        query_context=json.dumps(query_context) if query_context else None,
    )
    columns, metrics = SupersetSecurityManager.guest_queryable_chart_members(chart)
    assert (columns, metrics) == expected

    def admitted(*, column: str | None = None, metric: str | None = None) -> bool:
        query: SimpleNamespace = SimpleNamespace(
            columns=[column] if column else [],
            groupby=[],
            metrics=[metric] if metric else [],
        )
        return not _columns_metrics_modified(
            cast(QueryContext, SimpleNamespace(queries=[query])),
            {},
            chart,
            query_context,
            is_tree_mode=False,
        )

    for name in columns:
        assert admitted(column=name), name
    for name in metrics:
        assert admitted(metric=name), name

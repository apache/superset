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
"""
Guest chart-data requests with no stored chart and SQL in ``extras``.

``query_context_modified`` compares ``extras.where``/``extras.having`` of such a
request with the saved configuration the request derives from.
"""

from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from superset.models.slice import Slice
from superset.security.manager import query_context_modified
from superset.utils import json

SAVED_WHERE = "country = 'US'"
SAVED_HAVING = "SUM(sales) > 100"
OTHER_WHERE = "country = 'CA'"


def _query(extras: Optional[dict[str, Any]]) -> SimpleNamespace:
    return SimpleNamespace(
        columns=["region"],
        metrics=[],
        groupby=[],
        orderby=[],
        result_type=None,
        extras=extras,
    )


def _chart(
    chart_id: int,
    *,
    datasource_id: int = 20,
    adhoc_filters: Optional[list[dict[str, Any]]] = None,
    query_context: Optional[dict[str, Any]] = None,
) -> Slice:
    """A saved chart with the given SQL adhoc filters."""
    return Slice(
        id=chart_id,
        datasource_id=datasource_id,
        datasource_type="table",
        params=json.dumps({"adhoc_filters": adhoc_filters or []}),
        query_context=json.dumps(query_context) if query_context else None,
    )


def _sql_filter(expression: str, clause: str = "WHERE") -> dict[str, Any]:
    return {"expressionType": "SQL", "clause": clause, "sqlExpression": expression}


def _ctx(
    mocker: MockerFixture,
    form_data: dict[str, Any],
    extras: Optional[dict[str, Any]],
    lookup: Any = None,
) -> MagicMock:
    """
    A chart-data request with no resolved chart. ``lookup`` is what the
    dashboard or chart lookup returns.
    """
    qc: MagicMock = mocker.MagicMock()
    qc.slice_ = None
    qc.form_data = form_data
    qc.result_type = None
    qc.datasource.id = 20
    qc.datasource.type = "table"
    qc.queries = [_query(extras)]
    query_chain: MagicMock = mocker.patch("superset.db.session.query")
    query_chain.return_value.filter.return_value.one_or_none.return_value = lookup
    return qc


def _dashboard(
    mocker: MockerFixture,
    charts: Optional[list[Slice]] = None,
    native_filters: Optional[list[dict[str, Any]]] = None,
) -> MagicMock:
    dashboard: MagicMock = mocker.MagicMock()
    dashboard.slices = charts or []
    dashboard.json_metadata = json.dumps(
        {"native_filter_configuration": native_filters or []}
    )
    return dashboard


DRILL_TO_DETAIL = {"dashboardId": 10}
DRILL_BY = {"dashboardId": 10, "slice_id": 0, "chart_id": 5}
LAYER_CHART = {"dashboardId": 10, "slice_id": 42, "parent_slice_id": 41}
NATIVE_FILTER = {
    "type": "NATIVE_FILTER",
    "native_filter_id": "F1",
    "dashboardId": 10,
}


def _native_filter(adhoc_filters: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": "F1",
        "targets": [{"datasetId": 20, "column": {"name": "region"}}],
        "adhoc_filters": adhoc_filters,
    }


@pytest.mark.parametrize(
    "extras",
    [
        {"where": f"({OTHER_WHERE})"},
        {"having": "(COUNT(*) > 0)"},
        {"where": f"({SAVED_WHERE}) AND ({OTHER_WHERE})"},
    ],
)
def test_drill_to_detail_extras_not_on_dashboard_charts(
    mocker: MockerFixture,
    extras: dict[str, Any],
) -> None:
    """
    A Drill to Detail request whose SQL extras are not saved on a chart of the
    dashboard that uses the request's datasource is treated as modified.
    """
    dashboard = _dashboard(
        mocker, charts=[_chart(1, adhoc_filters=[_sql_filter(SAVED_WHERE)])]
    )
    assert query_context_modified(_ctx(mocker, DRILL_TO_DETAIL, extras, dashboard))


def test_drill_to_detail_extras_without_dashboard(mocker: MockerFixture) -> None:
    """With no dashboard to load, there is nothing the extras can match."""
    extras = {"where": f"({SAVED_WHERE})"}
    assert query_context_modified(_ctx(mocker, DRILL_TO_DETAIL, extras, None))
    assert query_context_modified(_ctx(mocker, {}, extras, None))


@pytest.mark.parametrize(
    "extras",
    [
        None,
        {},
        {"where": "", "having": ""},
        # The empty-filter sentinel of a required-but-empty native filter.
        {"where": "(1 = 0)"},
        {"where": f"({SAVED_WHERE})"},
        {"where": f"({SAVED_WHERE}) AND (1 = 0)"},
        # Drill to Detail drops ``having``, but a saved one is still accepted.
        {"where": f"({SAVED_WHERE})", "having": f"({SAVED_HAVING})"},
    ],
)
def test_drill_to_detail_extras_saved_on_dashboard_chart(
    mocker: MockerFixture,
    extras: Optional[dict[str, Any]],
) -> None:
    """
    Drill to Detail repeats the SQL filters of the chart it was opened from,
    which is one of the dashboard's charts on the request's datasource.
    """
    dashboard = _dashboard(
        mocker,
        charts=[
            _chart(
                1,
                adhoc_filters=[
                    _sql_filter(SAVED_WHERE),
                    _sql_filter(SAVED_HAVING, "HAVING"),
                ],
            ),
            _chart(2),
        ],
    )
    assert not query_context_modified(_ctx(mocker, DRILL_TO_DETAIL, extras, dashboard))


def test_drill_to_detail_extras_from_stored_query_context(
    mocker: MockerFixture,
) -> None:
    """Extras in a chart's stored query context count as saved on it."""
    chart = _chart(
        1, query_context={"queries": [{"extras": {"where": f"({SAVED_WHERE})"}}]}
    )
    qc = _ctx(
        mocker,
        DRILL_TO_DETAIL,
        {"where": f"({SAVED_WHERE})"},
        _dashboard(mocker, charts=[chart]),
    )
    assert not query_context_modified(qc)


def test_drill_to_detail_extras_on_chart_of_other_datasource(
    mocker: MockerFixture,
) -> None:
    """A chart on another datasource does not account for the extras."""
    dashboard = _dashboard(
        mocker,
        charts=[_chart(1, datasource_id=21, adhoc_filters=[_sql_filter(SAVED_WHERE)])],
    )
    qc = _ctx(mocker, DRILL_TO_DETAIL, {"where": f"({SAVED_WHERE})"}, dashboard)
    assert query_context_modified(qc)


def test_drill_to_detail_unreadable_chart_is_skipped(mocker: MockerFixture) -> None:
    """A chart whose params do not parse adds nothing and does not raise."""
    broken = Slice(id=3, datasource_id=20, datasource_type="table", params="{")
    dashboard = _dashboard(
        mocker, charts=[broken, _chart(1, adhoc_filters=[_sql_filter(SAVED_WHERE)])]
    )
    assert not query_context_modified(
        _ctx(mocker, DRILL_TO_DETAIL, {"where": f"({SAVED_WHERE})"}, dashboard)
    )
    assert query_context_modified(
        _ctx(mocker, DRILL_TO_DETAIL, {"where": f"({OTHER_WHERE})"}, dashboard)
    )


@pytest.mark.parametrize("form_data", [DRILL_BY, LAYER_CHART])
def test_named_chart_extras(mocker: MockerFixture, form_data: dict[str, Any]) -> None:
    """
    Drill By and a layer chart reached through its container name a chart, and
    their SQL extras are compared with what that chart was saved with.
    """
    # Drill By also checks the query's columns against the source chart.
    chart = Slice(
        id=form_data.get("chart_id") or form_data["slice_id"],
        datasource_id=20,
        datasource_type="table",
        params=json.dumps(
            {"groupby": ["region"], "adhoc_filters": [_sql_filter(SAVED_WHERE)]}
        ),
    )
    saved = _ctx(mocker, form_data, {"where": f"({SAVED_WHERE})"}, chart)
    saved.datasource.has_drill_by_columns.return_value = False
    assert not query_context_modified(saved)

    other = _ctx(mocker, form_data, {"where": f"({OTHER_WHERE})"}, chart)
    other.datasource.has_drill_by_columns.return_value = False
    assert query_context_modified(other)


def test_layer_chart_extras_saved_on_container(mocker: MockerFixture) -> None:
    """
    The container merges its own filters into each layer's request, so a layer
    request may also repeat what the ``parent_slice_id`` chart was saved with.
    """
    charts = {
        41: _chart(41, adhoc_filters=[_sql_filter(SAVED_WHERE)]),
        42: _chart(42, adhoc_filters=[_sql_filter(SAVED_HAVING, "HAVING")]),
    }
    extras = {"where": f"({SAVED_WHERE})", "having": f"({SAVED_HAVING})"}
    qc = _ctx(mocker, LAYER_CHART, extras)
    one_or_none: MagicMock = mocker.patch(
        "superset.db.session.query"
    ).return_value.filter.return_value.one_or_none
    one_or_none.side_effect = [charts[42], charts[41]]
    assert not query_context_modified(qc)

    # Without the container, its filter is not accounted for.
    one_or_none.side_effect = [charts[42], None]
    assert query_context_modified(qc)


def test_layer_chart_extras_when_chart_not_found(mocker: MockerFixture) -> None:
    """A named chart that cannot be loaded accounts for no extras."""
    extras = {"where": f"({SAVED_WHERE})"}
    assert query_context_modified(_ctx(mocker, LAYER_CHART, extras, None))
    assert query_context_modified(
        _ctx(mocker, {**LAYER_CHART, "slice_id": "42"}, extras, None)
    )


def test_native_filter_extras(mocker: MockerFixture) -> None:
    """
    A native-filter request may repeat the SQL pre-filters configured on that
    filter, and no other SQL.
    """
    dashboard = _dashboard(
        mocker,
        # A chart's saved SQL does not carry over to a native-filter request.
        charts=[_chart(1, adhoc_filters=[_sql_filter(OTHER_WHERE)])],
        native_filters=[
            {"id": "F0", "targets": [], "adhoc_filters": [_sql_filter(OTHER_WHERE)]},
            _native_filter(
                [
                    _sql_filter(SAVED_WHERE),
                    {
                        "expressionType": "SIMPLE",
                        "subject": "a",
                        "operator": "==",
                        "comparator": "b",
                    },
                ]
            ),
        ],
    )
    assert not query_context_modified(
        _ctx(mocker, NATIVE_FILTER, {"where": f"({SAVED_WHERE})"}, dashboard)
    )
    assert not query_context_modified(_ctx(mocker, NATIVE_FILTER, {}, dashboard))
    assert query_context_modified(
        _ctx(mocker, NATIVE_FILTER, {"where": f"({OTHER_WHERE})"}, dashboard)
    )
    assert query_context_modified(
        _ctx(mocker, NATIVE_FILTER, {"having": "(COUNT(*) > 0)"}, dashboard)
    )


def test_cache_replay_is_skipped(mocker: MockerFixture) -> None:
    """
    A cache-replay request already passed the comparison when it was first
    made, and its extras may have been rewritten before caching.
    """
    qc = _ctx(mocker, DRILL_TO_DETAIL, {"where": f"({OTHER_WHERE})"}, None)
    qc._from_cache_replay = True
    assert not query_context_modified(qc)


@pytest.mark.parametrize("param", ["where", "having"])
@pytest.mark.parametrize("value", [["1 = 1"], {"sql": "1 = 1"}, 1, True])
def test_non_string_extras_are_modified(
    mocker: MockerFixture,
    param: str,
    value: Any,
) -> None:
    """
    A non-empty ``extras.where``/``extras.having`` that is not a string cannot
    be compared with saved expressions, so the request is treated as modified.
    """
    chart = _chart(1, adhoc_filters=[_sql_filter(SAVED_WHERE)])
    qc = _ctx(mocker, DRILL_TO_DETAIL, {param: value}, _dashboard(mocker, [chart]))
    assert query_context_modified(qc) is True


@pytest.mark.parametrize("extras", [None, {}, {"where": None}, {"having": ""}])
def test_empty_extras_are_not_modified(
    mocker: MockerFixture,
    extras: Optional[dict[str, Any]],
) -> None:
    """A request with no SQL in ``extras`` is not treated as modified."""
    qc = _ctx(mocker, DRILL_TO_DETAIL, extras, _dashboard(mocker))
    assert query_context_modified(qc) is False

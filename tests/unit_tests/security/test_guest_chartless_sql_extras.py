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

import logging
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.security.manager import (
    _collect_allowed_sql,
    _dashboard_layer_charts,
    _MAX_METADATA_ID,
    _metadata_id,
    _native_filter_allowed_extras,
    query_context_modified,
    SupersetSecurityManager,
)
from superset.utils import json

SAVED_WHERE = "country = 'US'"
SAVED_HAVING = "SUM(sales) > 100"
OTHER_WHERE = "country = 'CA'"

DASHBOARD_ID = 10
OTHER_DASHBOARD_ID = 11
DATASOURCE_ID = 20
CONTAINER_ID = 41
LAYER_ID = 42
SOURCE_CHART_ID = 5


class _Metadata:
    """
    Stands in for the metadata database and the guest token.

    ``superset.db.session.query(Model).filter(Model.id == value)`` returns the
    stored row of that model with that id, so a lookup by the wrong model or
    the wrong identifier finds nothing. ``lookups`` records every one made.
    """

    def __init__(self, mocker: MockerFixture) -> None:
        self.rows: dict[tuple[type, int], Any] = {}
        self.guest_dashboard_ids: set[int] = set()
        self.lookups: list[tuple[type, Any]] = []
        mocker.patch("superset.db.session.query", side_effect=self._query)
        # ``new`` is explicit: patching the proxy otherwise yields an AsyncMock.
        security_manager = MagicMock()
        mocker.patch("superset.security_manager", new=security_manager)
        security_manager.has_guest_access.side_effect = lambda dashboard: (
            dashboard.id in self.guest_dashboard_ids
        )
        security_manager._validate_child_in_parent_multilayer.side_effect = (
            lambda child_slice_id, parent_slice: (
                SupersetSecurityManager._validate_child_in_parent_multilayer(
                    security_manager, child_slice_id, parent_slice
                )
            )
        )

    def _query(self, model: type) -> MagicMock:
        def one_or_none_for(criterion: Any) -> MagicMock:
            assert criterion.left.name == "id"
            assert criterion.left.table.name == model.__tablename__  # type: ignore
            value: Any = criterion.right.value
            self.lookups.append((model, value))
            row: Any = (
                self.rows.get((model, value))
                if isinstance(value, int) and not isinstance(value, bool)
                else None
            )
            filtered = MagicMock()
            filtered.one_or_none.return_value = row
            # ``Model.id.in_(ids)``: every stored row of that model among ``ids``.
            filtered.all.return_value = (
                [
                    self.rows[(model, item)]
                    for item in value
                    if (model, item) in self.rows
                ]
                if isinstance(value, (list, tuple))
                else []
            )
            return filtered

        query = MagicMock()
        query.filter.side_effect = one_or_none_for
        return query

    def add_chart(self, chart: Slice) -> Slice:
        self.rows[(Slice, chart.id)] = chart
        return chart

    def add_dashboard(
        self,
        charts: Optional[list[Slice]] = None,
        native_filters: Any = None,
        *,
        dashboard_id: int = DASHBOARD_ID,
        guest_access: bool = True,
        json_metadata: Optional[str] = None,
    ) -> Dashboard:
        """A dashboard with ``charts`` on it, granted by the guest token or not."""
        dashboard = Dashboard(
            id=dashboard_id,
            slices=charts or [],
            json_metadata=json_metadata
            if json_metadata is not None
            else json.dumps({"native_filter_configuration": native_filters or []}),
        )
        self.rows[(Dashboard, dashboard_id)] = dashboard
        for chart in charts or []:
            self.add_chart(chart)
        if guest_access:
            self.guest_dashboard_ids.add(dashboard_id)
        return dashboard


@pytest.fixture
def metadata(mocker: MockerFixture) -> _Metadata:
    return _Metadata(mocker)


def _query(
    extras: Optional[dict[str, Any]],
    filters: Optional[list[dict[str, Any]]] = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        columns=["region"],
        metrics=[],
        groupby=[],
        orderby=[],
        result_type=None,
        extras=extras,
        filter=filters or [],
    )


def _chart(
    chart_id: int,
    *,
    datasource_id: int = DATASOURCE_ID,
    adhoc_filters: Optional[list[dict[str, Any]]] = None,
    query_context: Optional[dict[str, Any]] = None,
    **params: Any,
) -> Slice:
    """A saved chart with the given SQL adhoc filters and other params."""
    return Slice(
        id=chart_id,
        datasource_id=datasource_id,
        datasource_type="table",
        params=json.dumps(
            {"groupby": ["region"], "adhoc_filters": adhoc_filters or [], **params}
        ),
        query_context=json.dumps(query_context) if query_context else None,
    )


def _sql_filter(expression: str, clause: str = "WHERE") -> dict[str, Any]:
    return {"expressionType": "SQL", "clause": clause, "sqlExpression": expression}


def _ctx(
    mocker: MockerFixture,
    form_data: dict[str, Any],
    extras: Optional[dict[str, Any]],
    filters: Optional[list[dict[str, Any]]] = None,
) -> MagicMock:
    """A chart-data request with no resolved chart."""
    qc: MagicMock = mocker.MagicMock()
    qc.slice_ = None
    qc.form_data = form_data
    qc.result_type = None
    qc.datasource.id = DATASOURCE_ID
    qc.datasource.type = "table"
    # The dataset's own columns, which a chartless query may select by name.
    qc.datasource.column_names = ["region"]
    # Drill By also checks the query's columns against the source chart.
    qc.datasource.has_drill_by_columns.return_value = False
    qc.queries = [_query(extras, filters)]
    return qc


DRILL_TO_DETAIL = {"dashboardId": DASHBOARD_ID}
DRILL_BY = {"dashboardId": DASHBOARD_ID, "slice_id": 0, "chart_id": SOURCE_CHART_ID}
LAYER_CHART = {
    "dashboardId": DASHBOARD_ID,
    "slice_id": LAYER_ID,
    "parent_slice_id": CONTAINER_ID,
}
NATIVE_FILTER = {
    "type": "NATIVE_FILTER",
    "native_filter_id": "F1",
    "dashboardId": DASHBOARD_ID,
}
SAVED_EXTRAS = {"where": f"({SAVED_WHERE})"}


def _native_filter(adhoc_filters: Any) -> dict[str, Any]:
    return {
        "id": "F1",
        "targets": [{"datasetId": DATASOURCE_ID, "column": {"name": "region"}}],
        "adhoc_filters": adhoc_filters,
    }


def _container(layer_ids: list[int], **kwargs: Any) -> Slice:
    """A deck.gl Multiple Layers chart rendering the charts in ``layer_ids``."""
    return _chart(CONTAINER_ID, viz_type="deck_multi", deck_slices=layer_ids, **kwargs)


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
    metadata: _Metadata,
    extras: dict[str, Any],
) -> None:
    """
    A Drill to Detail request whose SQL extras are not saved on a chart of the
    dashboard that uses the request's datasource is treated as modified.
    """
    metadata.add_dashboard([_chart(1, adhoc_filters=[_sql_filter(SAVED_WHERE)])])
    assert query_context_modified(_ctx(mocker, DRILL_TO_DETAIL, extras))


def test_drill_to_detail_extras_without_dashboard(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """With no dashboard to load, there is nothing the extras can match."""
    assert query_context_modified(_ctx(mocker, DRILL_TO_DETAIL, SAVED_EXTRAS))
    assert query_context_modified(_ctx(mocker, {}, SAVED_EXTRAS))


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
    metadata: _Metadata,
    extras: Optional[dict[str, Any]],
) -> None:
    """
    Drill to Detail repeats the SQL filters of the chart it was opened from,
    which is one of the dashboard's charts on the request's datasource.
    """
    metadata.add_dashboard(
        [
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
    assert not query_context_modified(_ctx(mocker, DRILL_TO_DETAIL, extras))


def test_drill_to_detail_extras_from_stored_query_context(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """Extras in a chart's stored query context count as saved on it."""
    metadata.add_dashboard(
        [_chart(1, query_context={"queries": [{"extras": SAVED_EXTRAS}]})]
    )
    assert not query_context_modified(_ctx(mocker, DRILL_TO_DETAIL, SAVED_EXTRAS))


def test_drill_to_detail_extras_on_chart_of_other_datasource(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """A chart on another datasource does not account for the extras."""
    metadata.add_dashboard(
        [_chart(1, datasource_id=21, adhoc_filters=[_sql_filter(SAVED_WHERE)])]
    )
    assert query_context_modified(_ctx(mocker, DRILL_TO_DETAIL, SAVED_EXTRAS))


def test_drill_to_detail_unreadable_chart_is_skipped(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """A chart whose params do not parse adds nothing and does not raise."""
    broken = Slice(
        id=3, datasource_id=DATASOURCE_ID, datasource_type="table", params="{"
    )
    metadata.add_dashboard(
        [broken, _chart(1, adhoc_filters=[_sql_filter(SAVED_WHERE)])]
    )
    assert not query_context_modified(_ctx(mocker, DRILL_TO_DETAIL, SAVED_EXTRAS))
    assert query_context_modified(
        _ctx(mocker, DRILL_TO_DETAIL, {"where": f"({OTHER_WHERE})"})
    )


def test_drill_to_detail_reads_the_dashboard_the_request_names(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """Only the charts of the dashboard named by ``dashboardId`` count."""
    metadata.add_dashboard([_chart(1, adhoc_filters=[_sql_filter(SAVED_WHERE)])])
    metadata.add_dashboard(
        [_chart(2, adhoc_filters=[_sql_filter(OTHER_WHERE)])],
        dashboard_id=OTHER_DASHBOARD_ID,
    )
    other_extras = {"where": f"({OTHER_WHERE})"}
    assert query_context_modified(_ctx(mocker, DRILL_TO_DETAIL, other_extras))
    assert not query_context_modified(
        _ctx(mocker, {"dashboardId": OTHER_DASHBOARD_ID}, other_extras)
    )


@pytest.mark.parametrize("form_data", [DRILL_TO_DETAIL, NATIVE_FILTER])
def test_dashboard_not_granted_to_the_guest_accounts_for_no_extras(
    mocker: MockerFixture,
    metadata: _Metadata,
    form_data: dict[str, Any],
) -> None:
    """
    The saved SQL of a dashboard the guest token does not grant is not read:
    a request naming it cannot repeat that dashboard's expressions.
    """
    metadata.add_dashboard(
        [_chart(1, adhoc_filters=[_sql_filter(SAVED_WHERE)])],
        [_native_filter([_sql_filter(SAVED_WHERE)])],
        guest_access=False,
    )
    assert query_context_modified(_ctx(mocker, form_data, SAVED_EXTRAS))

    metadata.guest_dashboard_ids.add(DASHBOARD_ID)
    assert not query_context_modified(_ctx(mocker, form_data, SAVED_EXTRAS))


@pytest.mark.parametrize("form_data", [DRILL_TO_DETAIL, NATIVE_FILTER])
@pytest.mark.parametrize(
    "dashboard_id",
    [{"id": DASHBOARD_ID}, [DASHBOARD_ID], "ten", "", 10.5, True, 2**40, -DASHBOARD_ID],
)
def test_dashboard_id_that_is_not_an_id_is_not_looked_up(
    mocker: MockerFixture,
    metadata: _Metadata,
    form_data: dict[str, Any],
    dashboard_id: Any,
) -> None:
    """
    ``form_data`` is free-form JSON, so ``dashboardId`` can be any type. A
    value that cannot be a dashboard id is not sent to the database, and the
    request's SQL extras then match nothing.
    """
    metadata.add_dashboard(
        [_chart(1, adhoc_filters=[_sql_filter(SAVED_WHERE)])],
        [_native_filter([_sql_filter(SAVED_WHERE)])],
    )
    qc = _ctx(mocker, {**form_data, "dashboardId": dashboard_id}, SAVED_EXTRAS)
    assert query_context_modified(qc)
    assert metadata.lookups == []


@pytest.mark.parametrize("form_data", [DRILL_TO_DETAIL, NATIVE_FILTER])
@pytest.mark.parametrize(
    "dashboard_id",
    [f" {DASHBOARD_ID} ", f"+{DASHBOARD_ID}", "1_0", "\uff11\uff10", "10.0"],
)
def test_dashboard_id_string_that_is_not_plain_digits_is_not_looked_up(
    mocker: MockerFixture,
    metadata: _Metadata,
    form_data: dict[str, Any],
    dashboard_id: str,
) -> None:
    """
    Only a string of ASCII digits names a dashboard. The other spellings
    ``int()`` accepts (padding, a sign, underscores, other scripts' digits) are
    not ids, so every reader of ``dashboardId`` sees the same dashboard or none.
    """
    metadata.add_dashboard(
        [_chart(1, adhoc_filters=[_sql_filter(SAVED_WHERE)])],
        [_native_filter([_sql_filter(SAVED_WHERE)])],
    )
    qc = _ctx(mocker, {**form_data, "dashboardId": dashboard_id}, SAVED_EXTRAS)
    assert query_context_modified(qc)
    assert metadata.lookups == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, None),
        (1, 1),
        (_MAX_METADATA_ID, 2**31 - 1),
        (_MAX_METADATA_ID + 1, None),
        ("0", None),
        (str(2**31 - 1), 2**31 - 1),
        (str(2**31), None),
    ],
)
def test_metadata_id_range(value: Any, expected: Optional[int]) -> None:
    """An id is between 1 and the largest 32-bit primary key, inclusive."""
    assert _metadata_id(value, parse_str=True) == expected


def test_metadata_id_digit_string_too_long_to_parse() -> None:
    """A digit string longer than ``int()`` will parse is not an id."""
    assert _metadata_id("9" * 4301, parse_str=True) is None


@pytest.mark.parametrize("form_data", [DRILL_TO_DETAIL, NATIVE_FILTER])
def test_dashboard_id_sent_as_a_numeric_string(
    mocker: MockerFixture,
    metadata: _Metadata,
    form_data: dict[str, Any],
) -> None:
    """A numeric string names the same dashboard as the number."""
    metadata.add_dashboard(
        [_chart(1, adhoc_filters=[_sql_filter(SAVED_WHERE)])],
        [_native_filter([_sql_filter(SAVED_WHERE)])],
    )
    qc = _ctx(mocker, {**form_data, "dashboardId": str(DASHBOARD_ID)}, SAVED_EXTRAS)
    assert not query_context_modified(qc)
    assert set(metadata.lookups) == {(Dashboard, DASHBOARD_ID)}


@pytest.mark.parametrize(("expression", "modified"), [("", False), (OTHER_WHERE, True)])
def test_drill_by_blank_custom_sql_filter(
    mocker: MockerFixture, metadata: _Metadata, expression: str, modified: bool
) -> None:
    """An empty saved filter carries no SQL, but an unsaved replacement does."""
    metadata.add_dashboard([_chart(SOURCE_CHART_ID, adhoc_filters=[_sql_filter("")])])
    form_data: dict[str, Any] = {**DRILL_BY, "adhoc_filters": [_sql_filter(expression)]}
    assert query_context_modified(_ctx(mocker, form_data, {})) is modified


def test_drill_by_extras_saved_on_source_chart(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """
    Drill By names its source chart, and its SQL extras are compared with what
    that chart was saved with, not with the other charts of the dashboard.
    """
    metadata.add_dashboard(
        [
            _chart(SOURCE_CHART_ID, adhoc_filters=[_sql_filter(SAVED_WHERE)]),
            _chart(6, adhoc_filters=[_sql_filter(OTHER_WHERE)]),
        ]
    )
    assert not query_context_modified(_ctx(mocker, DRILL_BY, SAVED_EXTRAS))
    assert query_context_modified(_ctx(mocker, DRILL_BY, {"where": f"({OTHER_WHERE})"}))
    assert not query_context_modified(
        _ctx(mocker, {**DRILL_BY, "chart_id": 6}, {"where": f"({OTHER_WHERE})"})
    )


@pytest.mark.parametrize(
    ("control", "saved"),
    [
        ("adhoc_filters_b", [_sql_filter(SAVED_WHERE)]),
        ("adhoc_filters_b", [_sql_filter(SAVED_HAVING, "HAVING")]),
        ("where_b", SAVED_WHERE),
    ],
)
def test_drill_by_extras_saved_on_second_query_controls(
    mocker: MockerFixture,
    metadata: _Metadata,
    control: str,
    saved: Any,
) -> None:
    """
    A Mixed Timeseries chart saves the filters of its second query under
    ``_b``-suffixed controls, and its ``buildQuery`` sends them as that query's
    extras. A chart saved without a stored query context still accounts for
    them.
    """
    metadata.add_dashboard([_chart(SOURCE_CHART_ID, **{control: saved})])
    clause = "having" if saved == [_sql_filter(SAVED_HAVING, "HAVING")] else "where"
    expression = SAVED_HAVING if clause == "having" else SAVED_WHERE
    assert not query_context_modified(
        _ctx(mocker, DRILL_BY, {clause: f"({expression})"})
    )
    assert query_context_modified(_ctx(mocker, DRILL_BY, {"where": f"({OTHER_WHERE})"}))


def test_drill_by_on_a_custom_sql_dimension_is_a_column_filter(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """
    A custom SQL dimension of the source chart is a column, not a filter: its
    expression does not count as a saved ``extras`` predicate. For a click on
    that dimension the embedded Drill By modal sends a filter on the column
    (``col`` is the saved dimension), which adds no SQL to ``extras``.
    """
    dimension = {
        "expressionType": "SQL",
        "label": "region_upper",
        "sqlExpression": "UPPER(region)",
    }
    metadata.add_dashboard(
        [
            Slice(
                id=SOURCE_CHART_ID,
                datasource_id=DATASOURCE_ID,
                datasource_type="table",
                params=json.dumps({"groupby": [dimension, "region"]}),
            )
        ]
    )
    # What the modal sends: the dimension and the clicked value, no SQL extras
    # (``processFilters`` always sends both keys, empty).
    assert not query_context_modified(
        _ctx(
            mocker,
            DRILL_BY,
            {"where": "", "having": ""},
            [{"col": dimension, "op": "==", "val": "US"}],
        )
    )
    # With the chart's own saved SQL filter beside it, as on a chart that has one.
    metadata.add_dashboard(
        [
            _chart(
                SOURCE_CHART_ID,
                adhoc_filters=[_sql_filter(SAVED_WHERE)],
                groupby=[dimension, "region"],
            )
        ]
    )
    assert not query_context_modified(
        _ctx(
            mocker,
            DRILL_BY,
            SAVED_EXTRAS,
            [{"col": dimension, "op": "==", "val": "US"}],
        )
    )
    # The same comparison written as SQL in ``extras`` is not saved anywhere.
    assert query_context_modified(_ctx(mocker, DRILL_BY, {"where": "(UPPER(region))"}))
    assert query_context_modified(
        _ctx(mocker, DRILL_BY, {"where": "((UPPER(region)) = 'US')"})
    )
    assert query_context_modified(
        _ctx(
            mocker,
            DRILL_BY,
            {"where": f"({SAVED_WHERE}) AND ((UPPER(region)) = 'US')"},
        )
    )


def test_collect_allowed_sql_reads_second_query_controls() -> None:
    """The ``_b`` controls count as saved for a resolved chart as well."""
    chart = _chart(
        1,
        adhoc_filters=[_sql_filter(SAVED_WHERE)],
        adhoc_filters_b=[_sql_filter(SAVED_HAVING, "HAVING"), "not a filter"],
        where_b=OTHER_WHERE,
    )
    extras_allowed, col_allowed = _collect_allowed_sql(chart, None)
    assert {SAVED_WHERE, SAVED_HAVING, OTHER_WHERE} <= extras_allowed
    assert extras_allowed <= col_allowed


def test_drill_by_source_chart_not_on_the_dashboard(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """A source chart that is not on the requesting dashboard adds nothing."""
    metadata.add_dashboard([_chart(6)])
    metadata.add_chart(
        _chart(SOURCE_CHART_ID, adhoc_filters=[_sql_filter(SAVED_WHERE)])
    )
    assert query_context_modified(_ctx(mocker, DRILL_BY, SAVED_EXTRAS))


def test_drill_by_source_chart_on_other_datasource(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """A source chart on another datasource adds nothing."""
    metadata.add_dashboard(
        [
            _chart(
                SOURCE_CHART_ID,
                datasource_id=21,
                adhoc_filters=[_sql_filter(SAVED_WHERE)],
            )
        ]
    )
    assert query_context_modified(_ctx(mocker, DRILL_BY, SAVED_EXTRAS))


def test_drill_by_dashboard_not_granted_to_the_guest(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """A source chart on a dashboard the token does not grant adds nothing."""
    metadata.add_dashboard(
        [_chart(SOURCE_CHART_ID, adhoc_filters=[_sql_filter(SAVED_WHERE)])],
        guest_access=False,
    )
    assert query_context_modified(_ctx(mocker, DRILL_BY, SAVED_EXTRAS))


def test_dashboard_layer_lookup_only_uses_valid_ids(metadata: _Metadata) -> None:
    """Invalid layer IDs must not reach the chart lookup alongside a valid ID."""
    dashboard: Dashboard = metadata.add_dashboard(
        [_container([LAYER_ID, True, 0, -1, _MAX_METADATA_ID + 1])]
    )
    layer: Slice = metadata.add_chart(_chart(LAYER_ID))

    assert _dashboard_layer_charts(dashboard) == [layer]
    assert metadata.lookups == [(Slice, [LAYER_ID])]


def test_layer_chart_extras_saved_on_layer_and_container(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """
    A layer chart is reached through its container, which merges its own
    filters into each layer's request: the request may repeat what the layer
    chart and the ``parent_slice_id`` chart were saved with.
    """
    metadata.add_dashboard(
        [_container([LAYER_ID], adhoc_filters=[_sql_filter(SAVED_WHERE)])]
    )
    metadata.add_chart(
        _chart(LAYER_ID, adhoc_filters=[_sql_filter(SAVED_HAVING, "HAVING")])
    )
    extras = {"where": f"({SAVED_WHERE})", "having": f"({SAVED_HAVING})"}
    assert not query_context_modified(_ctx(mocker, LAYER_CHART, extras))
    assert not query_context_modified(_ctx(mocker, LAYER_CHART, SAVED_EXTRAS))
    assert query_context_modified(
        _ctx(mocker, LAYER_CHART, {"where": f"({OTHER_WHERE})"})
    )
    # The container is on the request's datasource or on another one.
    metadata.rows[(Slice, CONTAINER_ID)].datasource_id = 21
    assert not query_context_modified(_ctx(mocker, LAYER_CHART, extras))


def test_layer_chart_extras_use_the_charts_the_request_names(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """Other charts, on the dashboard or not, do not account for the extras."""
    metadata.add_dashboard(
        [_container([LAYER_ID]), _chart(7, adhoc_filters=[_sql_filter(SAVED_WHERE)])]
    )
    metadata.add_chart(_chart(LAYER_ID))
    metadata.add_chart(_chart(8, adhoc_filters=[_sql_filter(SAVED_WHERE)]))
    assert query_context_modified(_ctx(mocker, LAYER_CHART, SAVED_EXTRAS))


@pytest.mark.parametrize(
    "form_data",
    [
        # No container named.
        {"dashboardId": DASHBOARD_ID, "slice_id": LAYER_ID},
        # A container that does not render the named chart.
        {**LAYER_CHART, "slice_id": 43},
        # Identifiers that are not chart ids.
        {**LAYER_CHART, "slice_id": str(LAYER_ID)},
        {**LAYER_CHART, "parent_slice_id": str(CONTAINER_ID)},
        {**LAYER_CHART, "parent_slice_id": True},
        {**LAYER_CHART, "parent_slice_id": 2**40},
        # A chart that cannot be loaded.
        {**LAYER_CHART, "slice_id": 44},
        {**LAYER_CHART, "parent_slice_id": 45},
    ],
)
def test_layer_chart_not_tied_to_a_container_on_the_dashboard(
    mocker: MockerFixture,
    metadata: _Metadata,
    form_data: dict[str, Any],
) -> None:
    """
    A named chart accounts for extras only as a layer of a container that is
    on the requesting dashboard and lists it in ``deck_slices``.
    """
    metadata.add_dashboard(
        [_container([LAYER_ID, 44], adhoc_filters=[_sql_filter(SAVED_WHERE)])]
    )
    metadata.add_chart(_chart(LAYER_ID, adhoc_filters=[_sql_filter(SAVED_WHERE)]))
    metadata.add_chart(_chart(43, adhoc_filters=[_sql_filter(SAVED_WHERE)]))
    assert query_context_modified(_ctx(mocker, form_data, SAVED_EXTRAS))


@pytest.mark.parametrize(
    "scenario",
    ["container_off_dashboard", "dashboard_not_granted", "layer_other_datasource"],
)
def test_layer_chart_extras_guards(
    mocker: MockerFixture,
    metadata: _Metadata,
    scenario: str,
) -> None:
    """
    Neither the layer chart nor its container accounts for extras when the
    container is not on the requesting dashboard, the token does not grant
    that dashboard, or the layer chart uses another datasource.
    """
    container = _container([LAYER_ID], adhoc_filters=[_sql_filter(SAVED_WHERE)])
    layer = _chart(
        LAYER_ID,
        datasource_id=21 if scenario == "layer_other_datasource" else DATASOURCE_ID,
        adhoc_filters=[_sql_filter(SAVED_WHERE)],
    )
    if scenario == "container_off_dashboard":
        metadata.add_dashboard([_chart(7)])
        metadata.add_chart(container)
    else:
        metadata.add_dashboard(
            [container], guest_access=scenario != "dashboard_not_granted"
        )
    metadata.add_chart(layer)
    assert query_context_modified(_ctx(mocker, LAYER_CHART, SAVED_EXTRAS))


def test_layer_chart_container_with_unreadable_params(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """A container whose params are not a JSON object ties no layer to it."""
    container = Slice(
        id=CONTAINER_ID,
        datasource_id=DATASOURCE_ID,
        datasource_type="table",
        params="[1, 2]",
    )
    metadata.add_dashboard([container])
    metadata.add_chart(_chart(LAYER_ID, adhoc_filters=[_sql_filter(SAVED_WHERE)]))
    assert query_context_modified(_ctx(mocker, LAYER_CHART, SAVED_EXTRAS))


def test_native_filter_extras(mocker: MockerFixture, metadata: _Metadata) -> None:
    """
    A native-filter request may repeat the SQL pre-filters configured on that
    filter, and no other SQL.
    """
    metadata.add_dashboard(
        # A chart's saved SQL does not carry over to a native-filter request.
        [_chart(1, adhoc_filters=[_sql_filter(OTHER_WHERE)])],
        [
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
    assert not query_context_modified(_ctx(mocker, NATIVE_FILTER, SAVED_EXTRAS))
    assert not query_context_modified(_ctx(mocker, NATIVE_FILTER, {}))
    assert query_context_modified(
        _ctx(mocker, NATIVE_FILTER, {"where": f"({OTHER_WHERE})"})
    )
    assert query_context_modified(
        _ctx(mocker, NATIVE_FILTER, {"having": "(COUNT(*) > 0)"})
    )


NESTED_WHERE = "(a = 1) AND (b = 2)"


@pytest.mark.parametrize(
    "where",
    [
        f"({NESTED_WHERE})",
        f"({NESTED_WHERE}) AND ({SAVED_WHERE})",
        f"({SAVED_WHERE}) AND ({NESTED_WHERE})",
        f"({SAVED_WHERE}) AND ({NESTED_WHERE}) AND (1 = 0)",
    ],
)
def test_native_filter_extras_with_a_conjunction_inside_a_pre_filter(
    mocker: MockerFixture, metadata: _Metadata, where: str
) -> None:
    """
    A saved pre-filter may itself contain ``) AND (``. The frontend sends it
    wrapped in one pair of parentheses like any other, alone or joined with the
    filter's other pre-filters, and the request is not treated as modified.
    """
    metadata.add_dashboard(
        native_filters=[
            _native_filter([_sql_filter(NESTED_WHERE), _sql_filter(SAVED_WHERE)])
        ]
    )
    assert not query_context_modified(_ctx(mocker, NATIVE_FILTER, {"where": where}))


@pytest.mark.parametrize(
    "where",
    [
        # one half of the saved pre-filter, or a changed half
        "(a = 1)",
        "((a = 1) AND (b = 3))",
        "((a = 1) AND (b = 2) OR (1 = 1))",
        # the saved pre-filter joined by something other than ``AND``
        f"({NESTED_WHERE}) OR ({SAVED_WHERE})",
        f"({NESTED_WHERE}) AND ({OTHER_WHERE})",
        # not wrapped the way the frontend wraps it
        NESTED_WHERE + " ",
        f"({NESTED_WHERE}) AND ",
    ],
)
def test_native_filter_extras_that_only_resemble_a_saved_conjunction(
    mocker: MockerFixture, metadata: _Metadata, where: str
) -> None:
    """
    Only the saved pre-filters, each wrapped once and joined with ``AND``,
    account for a request's extras.
    """
    metadata.add_dashboard(
        native_filters=[
            _native_filter([_sql_filter(NESTED_WHERE), _sql_filter(SAVED_WHERE)])
        ]
    )
    assert query_context_modified(_ctx(mocker, NATIVE_FILTER, {"where": where}))


def test_drill_by_extras_with_a_conjunction_inside_a_saved_filter(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """
    The same holds for a chart saved without a stored query context, which has
    no whole composed clause to fall back on.
    """
    metadata.add_dashboard(
        [_chart(SOURCE_CHART_ID, adhoc_filters=[_sql_filter(NESTED_WHERE)])]
    )
    assert not query_context_modified(
        _ctx(mocker, DRILL_BY, {"where": f"({NESTED_WHERE})"})
    )
    assert query_context_modified(
        _ctx(mocker, DRILL_BY, {"where": "((a = 1) AND (b = 3))"})
    )


@pytest.mark.parametrize(
    "form_data",
    [
        {"dashboardId": DASHBOARD_ID, "slice_id": 0},
        {"dashboardId": DASHBOARD_ID, "chart_id": SOURCE_CHART_ID},
        {"dashboardId": DASHBOARD_ID, "slice_id": 0, "chart_id": 0},
    ],
)
def test_request_of_no_recognized_kind_accounts_for_no_extras(
    mocker: MockerFixture, metadata: _Metadata, form_data: dict[str, Any]
) -> None:
    """
    A request that is none of the kinds the frontend builds (a Drill By
    sentinel with no source chart, a ``chart_id`` with no ``slice_id``) may not
    repeat the SQL saved on the dashboard's charts the way Drill to Detail may.
    """
    metadata.add_dashboard(
        [_chart(SOURCE_CHART_ID, adhoc_filters=[_sql_filter(SAVED_WHERE)])]
    )
    assert not query_context_modified(_ctx(mocker, DRILL_TO_DETAIL, SAVED_EXTRAS))
    metadata.lookups.clear()
    assert query_context_modified(_ctx(mocker, form_data, SAVED_EXTRAS))
    assert metadata.lookups == []


@pytest.mark.parametrize(
    "json_metadata",
    [
        json.dumps({"native_filter_configuration": 5}),
        json.dumps({"native_filter_configuration": {"id": "F1"}}),
        json.dumps({"native_filter_configuration": [5, _native_filter(5)]}),
        json.dumps({"native_filter_configuration": [_native_filter({"a": 1})]}),
        json.dumps([1, 2]),
        "{",
    ],
)
def test_native_filter_configuration_with_unexpected_shape(
    mocker: MockerFixture,
    metadata: _Metadata,
    json_metadata: str,
) -> None:
    """
    Dashboard metadata whose native filter configuration is not a list of
    filters with a list of pre-filters accounts for no extras and does not
    raise.
    """
    metadata.add_dashboard(json_metadata=json_metadata)
    assert _native_filter_allowed_extras(NATIVE_FILTER) == set()
    assert query_context_modified(_ctx(mocker, NATIVE_FILTER, SAVED_EXTRAS))


def test_cache_replay_marker_does_not_skip_the_comparison(
    mocker: MockerFixture, metadata: _Metadata
) -> None:
    """Nothing sets ``_from_cache_replay``; an attribute by that name is ignored."""
    qc = _ctx(mocker, DRILL_TO_DETAIL, {"where": f"({OTHER_WHERE})"})
    qc._from_cache_replay = True
    assert query_context_modified(qc)


@pytest.mark.parametrize(
    ("form_data", "flow"),
    [
        (DRILL_TO_DETAIL, "Drill to Detail"),
        (DRILL_BY, "Drill By"),
        (LAYER_CHART, "unresolved chart"),
        ({"dashboardId": DASHBOARD_ID, "slice_id": 999}, "unresolved chart"),
        (NATIVE_FILTER, "native filter"),
        ({"dashboardId": DASHBOARD_ID, "slice_id": 0}, "unrecognized"),
    ],
)
def test_rejection_log_names_the_flow_and_datasource(
    mocker: MockerFixture,
    metadata: _Metadata,
    caplog: pytest.LogCaptureFixture,
    form_data: dict[str, Any],
    flow: str,
) -> None:
    """
    The rejection is logged with the kind of request and the datasource id,
    and without any value from the request's extras.
    """
    metadata.add_dashboard(
        [_chart(SOURCE_CHART_ID), _container([LAYER_ID])], [_native_filter([])]
    )
    metadata.add_chart(_chart(LAYER_ID))
    with caplog.at_level(logging.WARNING, logger="superset.security.manager"):
        assert query_context_modified(
            _ctx(mocker, form_data, {"where": f"({OTHER_WHERE})"})
        )
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        f"({flow} request)" in message and f"datasource {DATASOURCE_ID}" in message
        for message in messages
    ), messages
    assert not any(OTHER_WHERE in message for message in messages)


@pytest.mark.parametrize(
    ("param", "value"), [("where", ["1 = 1"]), ("having", {"sql": "1 = 1"})]
)
def test_non_string_extras_are_modified(
    mocker: MockerFixture,
    metadata: _Metadata,
    param: str,
    value: Any,
) -> None:
    """
    Defensive: ``ChartDataExtrasSchema`` only loads strings for
    ``extras.where``/``extras.having``, so the chart-data API cannot deliver
    another type. Should a non-empty one arrive some other way, it cannot be
    compared with saved expressions and the request is treated as modified.
    """
    metadata.add_dashboard([_chart(1, adhoc_filters=[_sql_filter(SAVED_WHERE)])])
    qc = _ctx(mocker, DRILL_TO_DETAIL, {param: value})
    assert query_context_modified(qc) is True


@pytest.mark.parametrize("extras", [None, {}, {"where": ""}, {"having": ""}])
def test_empty_extras_are_not_modified(
    mocker: MockerFixture,
    metadata: _Metadata,
    extras: Optional[dict[str, Any]],
) -> None:
    """
    A request with no SQL in ``extras`` is not treated as modified, and no
    dashboard or chart is loaded for the comparison.
    """
    metadata.add_dashboard()
    assert query_context_modified(_ctx(mocker, DRILL_TO_DETAIL, extras)) is False
    assert metadata.lookups == []

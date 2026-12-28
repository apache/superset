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
Guest chart-data requests that name no saved chart may select, aggregate and
sort only by SQL expressions saved on the dashboard's charts.
"""

from types import SimpleNamespace
from typing import Any, Optional

import pytest
from pytest_mock import MockerFixture

from superset.security.manager import (
    _dashboard_allowed_extras_sql,
    _query_has_novel_extras,
    _saved_sql_expressions,
    query_context_modified,
)
from tests.unit_tests.security.manager_test import (
    _chartless_extras_ctx,
    _dashboard_stub,
    _native_filter_ctx,
    _saved_chart,
    _sql_adhoc_filter,
)

_SAVED_COLUMN = {
    "expressionType": "SQL",
    "sqlExpression": "UPPER(name)",
    "label": "Name",
}
_SAVED_METRIC = {
    "expressionType": "SQL",
    "sqlExpression": "SUM(num) / COUNT(*)",
    "label": "Average",
}
_UNSAVED_COLUMN = {"expressionType": "SQL", "sqlExpression": "ssn", "label": "x"}
_UNSAVED_METRIC = {"expressionType": "SQL", "sqlExpression": "MAX(ssn)", "label": "m"}
#: A simple metric as the frontend sends it: ``sqlExpression`` is null.
_SIMPLE_METRIC: dict[str, Any] = {
    "expressionType": "SIMPLE",
    "aggregate": "SUM",
    "column": {"column_name": "num"},
    "sqlExpression": None,
    "label": "SUM(num)",
}


def _request(
    mocker: MockerFixture,
    *,
    columns: Optional[list[Any]] = None,
    series_columns: Optional[list[Any]] = None,
    metrics: Optional[list[Any]] = None,
    orderby: Optional[list[Any]] = None,
    series_limit_metric: Any = None,
    filter: Optional[list[Any]] = None,  # noqa: A002
    charts: Optional[list[Any]] = None,
    form_data: Optional[dict[str, Any]] = None,
) -> Any:
    """A chartless guest request made from dashboard 10."""
    query = SimpleNamespace(
        columns=columns or [],
        series_columns=series_columns or [],
        metrics=metrics or [],
        orderby=orderby or [],
        series_limit_metric=series_limit_metric,
        extras={},
        filter=filter or [],
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data=form_data or {"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(
            mocker,
            charts=charts
            if charts is not None
            else [
                _saved_chart(
                    7,
                    params={
                        "groupbyRows": [_SAVED_COLUMN],
                        "metrics": [_SAVED_METRIC],
                    },
                )
            ],
        ),
    )
    qc.datasource.column_names = ["name", "num", "ds"]
    return qc


@pytest.mark.parametrize(
    "terms",
    [
        {"columns": [_UNSAVED_COLUMN]},
        {"metrics": [_UNSAVED_METRIC]},
        {"orderby": [[_UNSAVED_METRIC, False]]},
        {"orderby": [[_UNSAVED_COLUMN, True]]},
        {"series_limit_metric": _UNSAVED_METRIC},
        {"columns": [{"sqlExpression": "ssn", "isColumnReference": True}]},
        {"metrics": [{"expressionType": "SQL", "sqlExpression": "COUNT(*) + 1"}]},
        {"columns": ["(SELECT MAX(ssn) FROM people)"], "metrics": ["count"]},
        {"columns": ["UPPER(ssn)"]},
        {"columns": [{"sqlExpression": ["x"]}]},
        {"metrics": [{"expressionType": "SQL", "sqlExpression": 1}]},
    ],
)
def test_unsaved_sql_terms_blocked(
    mocker: MockerFixture, terms: dict[str, Any]
) -> None:
    """A chartless request may not select, aggregate or sort by unsaved SQL."""
    assert query_context_modified(_request(mocker, **terms))


def test_unsaved_sql_terms_blocked_without_dashboard(mocker: MockerFixture) -> None:
    """With no dashboard named there is no saved SQL to match."""
    qc = _request(mocker, columns=[_SAVED_COLUMN], form_data={"viz_type": "table"})
    assert query_context_modified(qc)


def test_string_column_holding_saved_sql_allowed(mocker: MockerFixture) -> None:
    """A string column is SQL too; one a chart saved is allowed."""
    qc = _request(mocker, columns=[_SAVED_COLUMN["sqlExpression"], "name"])
    assert not query_context_modified(qc)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("columns", ["UPPER(name)"]),
        ("groupby", ["UPPER(name)"]),
        ("all_columns", ["UPPER(name)"]),
        ("series_columns", ["UPPER(name)"]),
        ("groupbyRows", ["UPPER(name)"]),
        ("groupbyColumns", ["UPPER(name)"]),
        ("x_axis", "UPPER(name)"),
        ("series", "UPPER(name)"),
        ("entity", "UPPER(name)"),
        ("granularity_sqla", "UPPER(name)"),
        ("groupby_b", ["UPPER(name)"]),
    ],
)
@pytest.mark.parametrize("in_query_context", [False, True])
def test_saved_plain_string_column_expression_allowed(
    mocker: MockerFixture, field: str, value: Any, in_query_context: bool
) -> None:
    """Reuse a plain string saved in a column control, not an ad hoc dict."""
    saved: dict[str, Any] = {field: value}
    qc: Any = _request(
        mocker,
        columns=["UPPER(name)"],
        charts=[
            _saved_chart(
                7,
                params={} if in_query_context else saved,
                query_context={"queries": [saved]} if in_query_context else None,
            )
        ],
    )
    assert not query_context_modified(qc)


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"description": "UPPER(name)"},
        {"columns": [{"label": "UPPER(name)", "sqlExpression": None}]},
        {"metrics": ["UPPER(name)"]},
    ],
)
def test_plain_string_outside_saved_column_fields_refused(
    mocker: MockerFixture, params: dict[str, Any]
) -> None:
    """Unrelated saved text does not authorize a selected expression."""
    qc: Any = _request(
        mocker, columns=["UPPER(name)"], charts=[_saved_chart(7, params=params)]
    )
    assert query_context_modified(qc)


def test_plain_string_saved_on_other_dashboard_refused(mocker: MockerFixture) -> None:
    """Only the requesting dashboard's saved expressions contribute."""
    qc: Any = _request(mocker, columns=["UPPER(name)"], charts=[])
    current: Any = _dashboard_stub(mocker, charts=[])
    other: Any = _dashboard_stub(
        mocker, charts=[_saved_chart(8, params={"columns": ["UPPER(name)"]})]
    )
    other.id = 11
    looked_up: list[int] = []

    def dashboard_lookup(criterion: Any) -> Any:
        """Honor the dashboard id in the real lookup's predicate."""
        dashboard_id: int = criterion.right.value
        looked_up.append(dashboard_id)
        result: Any = mocker.MagicMock()
        result.one_or_none.return_value = {10: current, 11: other}.get(dashboard_id)
        return result

    mocker.patch(
        "superset.db.session.query"
    ).return_value.filter.side_effect = dashboard_lookup
    assert query_context_modified(qc)
    assert looked_up == [10]


def test_saved_column_strings_exclude_dataset_references() -> None:
    """Only expression strings, not physical names or labels, add permission."""
    saved: dict[str, Any] = {
        "columns": ["name", "UPPER(name)", {"label": "LOWER(name)"}, None, ""],
        "order_by_cols": ['["name", true]'],
        "description": "LOWER(name)",
        "metrics": [{"sqlExpression": "SUM(num)"}],
    }
    assert _saved_sql_expressions(saved, {"name", "num"}) == {
        "UPPER(name)",
        "SUM(num)",
    }


@pytest.mark.parametrize("field", ["columns", "groupby"])
def test_saved_string_columns_ignore_nested_display_options(field: str) -> None:
    """Nested display labels are not root-level selected column expressions."""
    saved: dict[str, Any] = {
        "columns": ["selected_expression"],
        "post_processing": [
            {"operation": "pivot", "options": {field: ["display_label"]}}
        ],
        "nested": {"sqlExpression": "explicit_expression"},
    }
    assert _saved_sql_expressions(saved, set()) == {
        "selected_expression",
        "explicit_expression",
    }


@pytest.mark.parametrize("in_query_context", [False, True])
def test_saved_display_labels_do_not_contribute_column_strings(
    mocker: MockerFixture, in_query_context: bool
) -> None:
    """Both saved document roots exclude nested post-processing labels."""
    saved: dict[str, Any] = {
        "post_processing": [
            {"operation": "pivot", "options": {"columns": ["display_label"]}}
        ]
    }
    qc: Any = _request(
        mocker,
        columns=["display_label"],
        charts=[
            _saved_chart(
                7,
                params={} if in_query_context else saved,
                query_context={"queries": [saved]} if in_query_context else None,
            )
        ],
    )
    assert query_context_modified(qc)


@pytest.mark.parametrize("in_query_context", [False, True])
@pytest.mark.parametrize(
    ("datasource_id", "datasource_type"), [(21, "table"), (20, "semantic_view")]
)
def test_saved_string_columns_require_matching_datasource(
    mocker: MockerFixture,
    in_query_context: bool,
    datasource_id: int,
    datasource_type: str,
) -> None:
    """Only the matching datasource contributes plain selected strings."""
    saved: dict[str, Any] = {"columns": ["other_column"]}
    chart: Any = _saved_chart(
        7,
        datasource_id=datasource_id,
        params={} if in_query_context else saved,
        query_context={"queries": [saved]} if in_query_context else None,
    )
    chart.datasource_type = datasource_type
    qc: Any = _request(mocker, columns=["other_column"], charts=[chart])
    assert query_context_modified(qc)


@pytest.mark.parametrize("in_query_context", [False, True])
@pytest.mark.parametrize(
    "markers",
    [
        {"isColumnReference": True},
        {"columnType": "BASE_AXIS"},
        {"isColumnReference": True, "columnType": "BASE_AXIS"},
    ],
)
def test_other_dataset_reference_dicts_do_not_contribute_expressions(
    mocker: MockerFixture, in_query_context: bool, markers: dict[str, Any]
) -> None:
    """Physical reference objects retain their source dataset identity."""
    reference: dict[str, Any] = {
        "sqlExpression": "other_column",
        "expressionType": "SQL",
        "label": "other_column",
        **markers,
    }
    saved: dict[str, Any] = {"columns": [reference]}
    qc: Any = _request(
        mocker,
        charts=[
            _saved_chart(
                7,
                datasource_id=21,
                params={} if in_query_context else saved,
                query_context={"queries": [saved]} if in_query_context else None,
            )
        ],
    )
    allowed: tuple[set[str], set[str]] = _dashboard_allowed_extras_sql(
        10, {"name", "num", "ds"}, qc.datasource
    )
    assert "other_column" not in allowed[1]


@pytest.mark.parametrize(
    "stored_datasource",
    [{"id": 99, "type": "table"}, {"id": 20, "type": "semantic_view"}],
)
@pytest.mark.parametrize("as_reference", [False, True])
def test_stale_query_context_does_not_contribute_column_references(
    mocker: MockerFixture, stored_datasource: dict[str, Any], as_reference: bool
) -> None:
    """A stored context must agree with its chart before supplying references."""
    column: str | dict[str, Any] = (
        {"sqlExpression": "old_column", "isColumnReference": True}
        if as_reference
        else "old_column"
    )
    qc: Any = _request(
        mocker,
        charts=[
            _saved_chart(
                7,
                query_context={
                    "datasource": stored_datasource,
                    "queries": [{"columns": [column]}],
                },
            )
        ],
    )
    allowed: tuple[set[str], set[str]] = _dashboard_allowed_extras_sql(
        10, {"name", "num", "ds"}, qc.datasource
    )
    assert "old_column" not in allowed[1]


@pytest.mark.parametrize(
    ("stored_datasource", "expected"),
    [
        ({"id": 20, "type": "table"}, True),
        ({"id": "20", "type": "table"}, True),
        (None, False),
        ({}, False),
        ({"id": 20}, False),
        ({"id": True, "type": "table"}, False),
        ("20__table", False),
    ],
)
def test_stored_context_reference_identity_shapes(
    mocker: MockerFixture, stored_datasource: Any, expected: bool
) -> None:
    """An explicit stored identity must resolve; omission is covered separately."""
    qc: Any = _request(
        mocker,
        charts=[
            _saved_chart(
                7,
                query_context={
                    "datasource": stored_datasource,
                    "queries": [{"columns": ["selected_expression"]}],
                },
            )
        ],
    )
    allowed: tuple[set[str], set[str]] = _dashboard_allowed_extras_sql(
        10, {"name", "num", "ds"}, qc.datasource
    )
    assert ("selected_expression" in allowed[1]) is expected


def test_matching_dataset_keeps_saved_reference_dict(mocker: MockerFixture) -> None:
    """A marked object on the matching datasource remains a saved reference."""
    qc: Any = _request(
        mocker,
        charts=[
            _saved_chart(
                7,
                query_context={
                    "datasource": {"id": 20, "type": "table"},
                    "queries": [
                        {
                            "columns": [
                                {
                                    "sqlExpression": "selected_reference",
                                    "isColumnReference": True,
                                    "columnType": "BASE_AXIS",
                                }
                            ]
                        }
                    ],
                },
            )
        ],
    )
    allowed: tuple[set[str], set[str]] = _dashboard_allowed_extras_sql(
        10, {"name", "num", "ds"}, qc.datasource
    )
    assert "selected_reference" in allowed[1]


def test_query_context_extras_do_not_become_column_expressions(
    mocker: MockerFixture,
) -> None:
    """Keep query-context-only predicates in their existing extras allowlist."""
    qc: Any = _request(
        mocker,
        charts=[
            _saved_chart(
                7,
                query_context={"queries": [{"extras": {"where": "stored_predicate"}}]},
            )
        ],
    )
    allowed: tuple[set[str], set[str]] = _dashboard_allowed_extras_sql(
        10, {"name", "num", "ds"}, qc.datasource
    )
    assert "stored_predicate" in allowed[0]
    assert "stored_predicate" not in allowed[1]


@pytest.mark.parametrize("in_query_context", [False, True])
def test_cross_filter_keeps_other_dataset_custom_sql_dimension(
    mocker: MockerFixture, in_query_context: bool
) -> None:
    """Chartless detail payloads retain another chart's custom SQL filter column."""
    saved: dict[str, Any] = {"columns": [_SAVED_COLUMN]}
    qc: Any = _request(
        mocker,
        columns=["name"],
        filter=[{"col": _SAVED_COLUMN, "op": "IN", "val": ["sample"]}],
        charts=[
            _saved_chart(
                7,
                datasource_id=21,
                params={} if in_query_context else saved,
                query_context={
                    "datasource": {"id": 21, "type": "table"},
                    "queries": [saved],
                }
                if in_query_context
                else None,
            )
        ],
    )
    assert not query_context_modified(qc)


def test_saved_plain_string_column_does_not_authorize_extras(
    mocker: MockerFixture,
) -> None:
    """A saved selected expression is not a saved WHERE predicate."""
    qc: Any = _request(
        mocker,
        columns=["name"],
        charts=[_saved_chart(7, params={"columns": ["UPPER(name)"]})],
    )
    qc.queries[0].extras = {"where": "UPPER(name)"}
    assert query_context_modified(qc)


def test_dataset_columns_and_count_need_no_dashboard(mocker: MockerFixture) -> None:
    """Dataset columns and ``COUNT(*)`` are checked without loading the dashboard."""
    qc = _request(
        mocker,
        columns=["name", {"sqlExpression": "ds", "columnType": "BASE_AXIS"}],
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)"}],
    )
    lookup = mocker.patch("superset.security.manager._dashboard_allowed_extras_sql")
    assert not query_context_modified(qc)
    lookup.assert_not_called()


@pytest.mark.parametrize(
    "terms",
    [
        {"columns": [_SAVED_COLUMN]},
        {"metrics": [_SAVED_METRIC]},
        {"orderby": [[_SAVED_METRIC, False]]},
        {"series_limit_metric": _SAVED_METRIC},
        {"columns": ["name"], "metrics": ["count"], "orderby": [["count", False]]},
        {
            "columns": [
                {
                    "columnType": "BASE_AXIS",
                    "sqlExpression": "ds",
                    "label": "ds",
                    "expressionType": "SQL",
                }
            ]
        },
        {"metrics": [{"expressionType": "SIMPLE", "aggregate": "MAX", "column": {}}]},
        {"metrics": [_SIMPLE_METRIC]},
        {"orderby": [[_SIMPLE_METRIC, False]]},
        {"series_limit_metric": _SIMPLE_METRIC},
        {"columns": [{"label": "name", "sqlExpression": None}]},
        {"series_columns": [{"label": "name", "sqlExpression": None}]},
        {"columns": ["name"], "filter": [{"col": {"sqlExpression": None}}]},
    ],
)
def test_saved_or_plain_terms_allowed(
    mocker: MockerFixture, terms: dict[str, Any]
) -> None:
    """
    Saved SQL, plain names, a Base Axis column named by its dataset column
    (Box Plot omits ``isColumnReference``) and simple aggregates are allowed.
    """
    assert not query_context_modified(_request(mocker, **terms))


def test_drill_to_detail_count_query_allowed(mocker: MockerFixture) -> None:
    """Drill to Detail's row count asks for ``COUNT(*)``, built by the server."""
    qc = _request(
        mocker,
        metrics=[
            {"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "COUNT(*)"}
        ],
    )
    assert not query_context_modified(qc)


def test_deck_layer_saved_metric_allowed(mocker: MockerFixture) -> None:
    """A deck.gl layer chart's saved SQL counts, though only its container is placed."""
    container = _saved_chart(41, params={"viz_type": "deck_multi", "deck_slices": [42]})
    layer = _saved_chart(42, params={"size": _UNSAVED_METRIC})
    qc = _request(mocker, metrics=[_UNSAVED_METRIC], charts=[container])
    qc_layers = _chartless_extras_ctx(
        mocker,
        qc.queries,
        form_data={"dashboardId": 10, "viz_type": "deck_scatter"},
        dashboard=_dashboard_stub(mocker, charts=[container]),
        layer_charts=[layer],
    )
    qc_layers.datasource.column_names = []
    assert not query_context_modified(qc_layers)


def test_stored_query_context_terms_allowed(mocker: MockerFixture) -> None:
    """Terms the chart's stored query context carries count as saved."""
    chart = _saved_chart(
        7,
        query_context={
            "queries": [{"columns": [_UNSAVED_COLUMN], "metrics": [_UNSAVED_METRIC]}]
        },
    )
    qc = _request(
        mocker,
        columns=[_UNSAVED_COLUMN],
        orderby=[[_UNSAVED_METRIC, False]],
        charts=[chart],
    )
    assert not query_context_modified(qc)


@pytest.mark.parametrize(
    "saved",
    [
        ["label = 'north--west('"],
        ["num > 100", "label = 'north--west('"],
        ["label = 'a' -- note", "num > 100"],
    ],
)
def test_saved_filter_with_double_dash_allowed(
    mocker: MockerFixture, saved: list[str]
) -> None:
    """
    ``processFilters`` ends a filter holding ``--`` with a newline, so a
    comment inside it cannot swallow what follows; the saved filter still
    matches.
    """
    where = " AND ".join(f"({sql}\n)" if "--" in sql else f"({sql})" for sql in saved)
    # Drill to Detail forwards a chart's own saved filters, so the SQL is saved
    # on a chart on the request's datasource (as well as on a native filter).
    chart = _saved_chart(
        7, params={"adhoc_filters": [_sql_adhoc_filter(sql) for sql in saved]}
    )
    qc = _chartless_extras_ctx(
        mocker,
        [SimpleNamespace(columns=[], metrics=[], extras={"where": where})],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(
            mocker,
            charts=[chart],
            native_filters=[
                {"adhoc_filters": [_sql_adhoc_filter(sql) for sql in saved]}
            ],
        ),
    )
    assert not query_context_modified(qc)


@pytest.mark.parametrize(
    ("column", "modified"),
    [
        ("REPLACE(name, ' ', '')", False),
        ("REPLACE(ssn, ' ', '')", True),
        ("REPLACE(name, ' ', 'x')", True),
    ],
)
def test_deck_geometry_cross_filter_column(
    mocker: MockerFixture, column: str, modified: bool
) -> None:
    """
    deck.gl Path and GeoJSON cross-filters compare ``REPLACE(<column>, ' ',
    '')``, built in the browser; only that shape over a dataset column passes.
    """
    query = SimpleNamespace(
        columns=[],
        metrics=[],
        extras={},
        filter=[{"col": {"expressionType": "SQL", "sqlExpression": column}}],
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(mocker, charts=[_saved_chart(7)]),
    )
    qc.datasource.column_names = ["name"]
    assert query_context_modified(qc) is modified


def test_second_series_saved_filter_allowed(mocker: MockerFixture) -> None:
    """A mixed chart's second-series Custom SQL filter counts as saved."""
    qc = _chartless_extras_ctx(
        mocker,
        [SimpleNamespace(columns=[], metrics=[], extras={"where": "(num < 5)"})],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(
            mocker,
            charts=[
                _saved_chart(
                    7,
                    params={
                        "viz_type": "mixed_timeseries",
                        "adhoc_filters_b": [_sql_adhoc_filter("num < 5")],
                    },
                )
            ],
        ),
    )
    assert not query_context_modified(qc)


def test_recheck_after_rendering_allowed(mocker: MockerFixture) -> None:
    """
    A streaming export checks its query context again after validation has
    rendered the saved SQL in place; that same context still passes.
    """
    query = SimpleNamespace(
        columns=[], metrics=[], extras={"where": "(name = '{{ current_username() }}')"}
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(
            mocker,
            charts=[
                _saved_chart(
                    7,
                    params={
                        "adhoc_filters": [
                            _sql_adhoc_filter("name = '{{ current_username() }}'")
                        ]
                    },
                )
            ],
        ),
    )
    assert not query_context_modified(qc)
    query.extras["where"] = "(name = 'guest')"
    assert not query_context_modified(qc)


def test_recheck_does_not_carry_to_another_context(mocker: MockerFixture) -> None:
    """Passing once does not pass a different request with unsaved SQL."""
    passed = _request(mocker, columns=[_SAVED_COLUMN])
    assert not query_context_modified(passed)
    assert query_context_modified(_request(mocker, columns=[_UNSAVED_COLUMN]))


@pytest.mark.parametrize("col", ["order_day", "Customer Name", "count"])
def test_string_filter_column_is_a_reference(mocker: MockerFixture, col: str) -> None:
    """
    A string filter column names a column, verbose name, metric or ad hoc
    column label (temporal Drill By filters on ``order_day``); the query
    resolves it or drops it, never runs it as SQL.
    """
    query = SimpleNamespace(
        columns=[
            {
                "expressionType": "SQL",
                "sqlExpression": "DATE_TRUNC('day', order_date)",
                "label": "order_day",
            }
        ],
        metrics=[],
        extras={},
        filter=[{"col": col, "op": "==", "val": "x"}],
    )
    qc = _request(
        mocker,
        charts=[
            _saved_chart(
                7,
                params={
                    "x_axis": {
                        "expressionType": "SQL",
                        "sqlExpression": "DATE_TRUNC('day', order_date)",
                        "label": "order_day",
                    }
                },
            )
        ],
    )
    qc.queries = [query]
    assert not query_context_modified(qc)


@pytest.mark.parametrize(
    "fields",
    [
        {"extras": {"where": 1}},
        {"extras": {"having": ["name = 'x'"]}},
        {"extras": {"where": {"sql": "1 = 1"}}},
        {"extras": "name = 'x'"},
        {"series_columns": "name"},
        {"series_columns": 5},
        {"orderby": 5},
        {"columns": "name"},
        {"metrics": {"expressionType": "SQL", "sqlExpression": "MAX(ssn)"}},
        {"orderby": "name"},
        {"filter": {"col": "name", "op": "==", "val": "x"}},
    ],
)
def test_query_fields_of_the_wrong_type_refused(
    mocker: MockerFixture, fields: dict[str, Any]
) -> None:
    """
    A request built without the chart-data schema can carry a clause that is
    not a string or a list field that is not a list; it is refused rather
    than compared.
    """
    qc: Any = _request(mocker)
    for name, value in fields.items():
        setattr(qc.queries[0], name, value)
    assert query_context_modified(qc)


@pytest.mark.parametrize(
    "fields",
    [{"series_columns": 5}, {"orderby": 5}, {"extras": {"where": 1}}],
)
def test_native_filter_query_fields_of_the_wrong_type_refused(
    mocker: MockerFixture, fields: dict[str, Any]
) -> None:
    """The type check runs before the native filter's own query checks."""
    query: SimpleNamespace = SimpleNamespace(
        **{"columns": ["region"], "metrics": [], "groupby": [], "extras": {}, **fields}
    )
    assert query_context_modified(_native_filter_ctx(mocker, [query]))


def test_adhoc_filters_of_the_wrong_type_refused(mocker: MockerFixture) -> None:
    """A form-data ``adhoc_filters`` that is not a list is refused."""
    qc: Any = _request(
        mocker, form_data={"dashboardId": 10, "viz_type": "table", "adhoc_filters": 5}
    )
    assert query_context_modified(qc)


def test_native_filter_metric_of_the_wrong_shape_refused(
    mocker: MockerFixture,
) -> None:
    """A native-filter metric whose column is not an object is refused."""
    metric: dict[str, Any] = {
        "expressionType": "SIMPLE",
        "aggregate": "MAX",
        "column": "region",
    }
    query: SimpleNamespace = SimpleNamespace(
        columns=[], metrics=[metric], groupby=[], extras={}
    )
    assert query_context_modified(_native_filter_ctx(mocker, [query]))


@pytest.mark.parametrize("clause", [1, ["name = 'x'"], {"sql": "1 = 1"}])
def test_saved_chart_clause_of_the_wrong_type_is_novel(clause: Any) -> None:
    """A saved chart's request whose clause is not a string is not saved SQL."""
    query: SimpleNamespace = SimpleNamespace(extras={"where": clause})
    assert _query_has_novel_extras(query, {"name = 'x'"})

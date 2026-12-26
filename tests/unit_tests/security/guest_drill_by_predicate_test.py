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
Guest chartless requests accept saved SQL and structured dimension filters.

Old-style Drill By SQL comparisons are refused in both ``extras`` and
form-data Custom SQL filters. The embedded modal sends the clicked value as a
structured filter on the saved dimension instead.
"""

from types import SimpleNamespace
from typing import Any, Literal, Optional
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from superset.extensions import appbuilder
from superset.security.manager import (
    _chartless_dashboard_extras_modified,
    _chartless_flow_extras_modified,
    query_context_modified,
    SupersetSecurityManager,
)
from tests.unit_tests.security.manager_test import (
    _chartless_extras_ctx,
    _composed_where,
    _dashboard_stub,
    _saved_chart,
    _SAVED_CHART_SQL,
    _sql_adhoc_filter,
    _SUM_NUM,
)

#: A Custom SQL dimension saved on the source chart.
_DIMENSION = "UPPER(name)"
_SUBJECT = f"({_DIMENSION})"


def _drill_by_ctx(
    mocker: MockerFixture,
    predicate: str,
    *,
    backend: str = "postgresql",
    filters: Optional[list[dict[str, Any]]] = None,
    saved_filters: tuple[str, ...] = (_SAVED_CHART_SQL,),
) -> Any:
    """
    A Drill By request from a chart grouped by the Custom SQL dimension, whose
    ``where`` holds the chart's saved filters and the click's ``predicate``.
    """
    source_chart = _saved_chart(
        5,
        params={
            "viz_type": "table",
            "groupby": [
                {
                    "expressionType": "SQL",
                    "sqlExpression": _DIMENSION,
                    "label": "Name",
                }
            ],
            "metrics": [_SUM_NUM],
            "adhoc_filters": [_sql_adhoc_filter(sql) for sql in saved_filters],
        },
    )
    query = SimpleNamespace(
        columns=["gender"],
        metrics=[_SUM_NUM],
        filter=filters or [],
        extras={"where": _composed_where(*saved_filters, predicate)},
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "slice_id": 0, "chart_id": 5},
        dashboard=_dashboard_stub(mocker, charts=[source_chart]),
        source_chart=source_chart,
    )
    qc.datasource.database.db_engine_spec.engine = backend
    return qc


def _assert_both_rules_refuse(qc: Any) -> None:
    """
    Both the per-flow and dashboard-wide rules refuse the unsaved SQL filter.
    """
    assert query_context_modified(qc)
    assert _chartless_flow_extras_modified(qc)
    assert _chartless_dashboard_extras_modified(qc)


def _assert_the_dashboard_rule_refuses(qc: Any) -> None:
    """
    The request is refused, and the dashboard-wide rule on its own refuses it
    too, so the refusal does not rest on the per-flow rule alone.
    """
    assert query_context_modified(qc)
    assert _chartless_dashboard_extras_modified(qc)


def _with_saved_extras_only(qc: Any) -> Any:
    """``qc`` with only the chart's own saved SQL in ``extras``."""
    qc.queries[0].extras = {"where": _composed_where(_SAVED_CHART_SQL)}
    return qc


@pytest.mark.parametrize(
    "predicate",
    [
        f"{_SUBJECT} = 'BOB'",
        f"{_SUBJECT} <> 'BOB'",
        f"{_SUBJECT} < 10",
        f"{_SUBJECT} <= 10",
        f"{_SUBJECT} > -1.5",
        f"{_SUBJECT} >= 1e-05",
        f"{_SUBJECT} IN ('A', 'B')",
        f"{_SUBJECT} IN ('A')",
        f"{_SUBJECT} NOT IN ('A', NULL, 3)",
        f"{_SUBJECT} LIKE 'B%'",
        f"{_SUBJECT} ILIKE 'b%'",
        f"{_SUBJECT} IS NULL",
        f"{_SUBJECT} IS NOT NULL",
        f"{_SUBJECT} = NULL",
        f"{_SUBJECT} = TRUE",
        f"{_SUBJECT} = 'O''Brien'",
    ],
)
def test_drill_by_predicate_on_saved_dimension_refused(
    mocker: MockerFixture, predicate: str
) -> None:
    """
    A saved dimension does not authorize an unsaved SQL comparison on it.
    """
    _assert_both_rules_refuse(_drill_by_ctx(mocker, predicate))


@pytest.mark.parametrize(
    "predicate",
    [
        "(LOWER(name)) = 'bob'",
        f"{_DIMENSION} = 'BOB'",
        f"{_SUBJECT} = 'BOB' OR 1=1",
        f"{_SUBJECT} = 'BOB' AND (SELECT 1) = 1",
        f"{_SUBJECT} = UPPER('bob')",
        f"{_SUBJECT} = 'BOB' -- trailing",
        f"{_SUBJECT} = 1 /* note */",
        f"{_SUBJECT} = 'BOB'; DROP TABLE t",
        f"{_SUBJECT} = 'BOB' x",
        f"{_SUBJECT} = ssn",
        f"{_SUBJECT} = 1 + 1",
        f"{_SUBJECT} IN (SELECT ssn FROM people)",  # noqa: S608
        f"{_SUBJECT} = ('BOB')",
        f"{_SUBJECT} IN 'BOB'",
        f"{_SUBJECT} IS NULL OR 1=1",
        f"{_SUBJECT} BETWEEN 1 AND 2",
        f"{_SUBJECT} = '{{{{ current_username() }}}}'",
        f"{_SUBJECT} =",
    ],
)
def test_drill_by_predicate_other_sql_blocked(
    mocker: MockerFixture, predicate: str
) -> None:
    """An unsaved subject, or anything but plain values after it, is refused."""
    _assert_the_dashboard_rule_refuses(_drill_by_ctx(mocker, predicate))


@pytest.mark.parametrize("backend", ["mysql", "snowflake", "postgresql", "unknown"])
def test_drill_by_backslash_value_cannot_end_the_literal(
    mocker: MockerFixture, backend: str
) -> None:
    """
    A backslash-escaped quote ends the literal on databases that honour
    backslash escapes, so the value is refused whatever the database reads.
    """
    for predicate in (
        f"{_SUBJECT} = 'x\\'' OR 1=1 --'",
        f"{_SUBJECT} = 'x\\' OR 1=1 --'",
    ):
        qc = _drill_by_ctx(mocker, predicate, backend=backend)
        assert query_context_modified(qc), predicate
        assert _chartless_dashboard_extras_modified(qc), predicate


@pytest.mark.parametrize("saved_filters", [(), (_SAVED_CHART_SQL,)])
@pytest.mark.parametrize("value", ["ACME (West", "a) AND (b", "x)"])
def test_drill_by_value_with_parentheses_refused(
    mocker: MockerFixture, saved_filters: tuple[str, ...], value: str
) -> None:
    """Parentheses in a value do not make an unsaved SQL comparison acceptable."""
    qc = _drill_by_ctx(mocker, f"{_SUBJECT} = '{value}'", saved_filters=saved_filters)
    _assert_both_rules_refuse(qc)


def test_drill_by_on_dimension_also_saved_as_filter_refused(
    mocker: MockerFixture,
) -> None:
    """Saving the dimension as a filter does not save a comparison on it."""
    qc = _drill_by_ctx(
        mocker, f"{_SUBJECT} = FALSE", saved_filters=(_SAVED_CHART_SQL, _DIMENSION)
    )
    _assert_both_rules_refuse(qc)


@pytest.mark.parametrize("backend", ["mysql", "bigquery", "databricks"])
@pytest.mark.parametrize(
    "predicate",
    [f'{_SUBJECT} = "name"', f"{_SUBJECT} = - /*! 1 OR 1=1 OR */ 1"],
)
def test_drill_by_value_that_engine_may_not_read_as_literal_blocked(
    mocker: MockerFixture, backend: str, predicate: str
) -> None:
    """Double-quoted values and comments after a sign are refused."""
    _assert_the_dashboard_rule_refuses(
        _drill_by_ctx(mocker, predicate, backend=backend)
    )


def test_drill_by_backslash_inside_value_refused(mocker: MockerFixture) -> None:
    """Even a plain backslash value does not authorize an unsaved comparison."""
    qc = _drill_by_ctx(mocker, f"{_SUBJECT} = 'C:\\\\temp'", backend="mysql")
    _assert_both_rules_refuse(qc)


def test_structured_filter_on_saved_dimension_allowed(mocker: MockerFixture) -> None:
    """Drill By may filter on a Custom SQL dimension a chart saved."""
    structured_filter: list[dict[str, Any]] = [
        {
            "col": {"sqlExpression": _DIMENSION, "label": "Name"},
            "op": "==",
            "val": "BOB",
        }
    ]
    qc = _drill_by_ctx(mocker, f"{_SUBJECT} = 'BOB'", filters=structured_filter)
    # As the embedded modal sends it: the filter on the dimension, and only the
    # chart's own saved SQL in ``extras``.
    qc.queries[0].extras = {"where": _composed_where(_SAVED_CHART_SQL)}
    assert not query_context_modified(qc)
    # With the same comparison also written as SQL in ``extras``.
    _assert_both_rules_refuse(
        _drill_by_ctx(mocker, f"{_SUBJECT} = 'BOB'", filters=structured_filter)
    )


def test_structured_filter_unsaved_expression_blocked(mocker: MockerFixture) -> None:
    """A structured filter may not carry SQL no chart on the dashboard saved."""
    unsaved_filter: list[dict[str, Any]] = [
        {
            "col": {"sqlExpression": "(SELECT MAX(ssn) FROM people)"},
            "op": "==",
            "val": 1,
        }
    ]
    qc = _drill_by_ctx(mocker, f"{_SUBJECT} = 'BOB'", filters=unsaved_filter)
    _assert_the_dashboard_rule_refuses(qc)
    # With only saved SQL in ``extras``, the filter alone is what is refused.
    _assert_the_dashboard_rule_refuses(
        _with_saved_extras_only(
            _drill_by_ctx(mocker, f"{_SUBJECT} = 'BOB'", filters=unsaved_filter)
        )
    )


def test_structured_filter_unsaved_expression_blocked_without_extras(
    mocker: MockerFixture,
) -> None:
    """The structured-filter check runs even when no WHERE clause is sent."""
    qc = _chartless_extras_ctx(
        mocker,
        [
            SimpleNamespace(
                columns=[],
                metrics=[],
                extras={},
                filter=[{"col": {"sqlExpression": "ssn"}, "op": "==", "val": 1}],
            )
        ],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(mocker, charts=[_saved_chart(7)]),
    )
    assert query_context_modified(qc)


def test_structured_filter_column_name_allowed(mocker: MockerFixture) -> None:
    """A plain column-name filter carries no SQL and is not compared."""
    qc = _chartless_extras_ctx(
        mocker,
        [
            SimpleNamespace(
                columns=[],
                metrics=[],
                extras={},
                filter=[{"col": "gender", "op": "==", "val": "boy"}],
            )
        ],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(mocker, charts=[_saved_chart(7)]),
    )
    assert not query_context_modified(qc)


@pytest.mark.parametrize(
    ("col", "modified"),
    [
        ({"sqlExpression": "ds", "isColumnReference": True}, False),
        ({"sqlExpression": "ds"}, False),
        ({"sqlExpression": "ssn", "isColumnReference": True}, True),
    ],
)
def test_structured_filter_column_reference(
    mocker: MockerFixture, col: dict[str, Any], modified: bool
) -> None:
    """A column reference may name one of the dataset's own columns, nothing else."""
    qc = _chartless_extras_ctx(
        mocker,
        [SimpleNamespace(columns=[], metrics=[], extras={}, filter=[{"col": col}])],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(mocker, charts=[_saved_chart(7)]),
    )
    qc.datasource.column_names = ["ds", "gender"]
    assert query_context_modified(qc) is modified


def test_form_data_sql_adhoc_filter_follows_same_rule(mocker: MockerFixture) -> None:
    """A form-data Custom SQL filter is held to the same rule as ``extras``."""
    dashboard_only = _drill_by_ctx(mocker, f"{_SUBJECT} = 'BOB'")
    dashboard_only.form_data["adhoc_filters"] = [
        _sql_adhoc_filter(_SAVED_CHART_SQL),
        _sql_adhoc_filter(f"{_SUBJECT} = 'BOB'"),
    ]
    _assert_both_rules_refuse(dashboard_only)
    # With only saved SQL in ``extras``, the form-data filter alone is refused.
    refused = _with_saved_extras_only(_drill_by_ctx(mocker, f"{_SUBJECT} = 'BOB'"))
    refused.form_data["adhoc_filters"] = [_sql_adhoc_filter("ssn IS NOT NULL")]
    _assert_the_dashboard_rule_refuses(refused)


@pytest.mark.parametrize("location", ["extras", "form_data"])
def test_old_style_drill_by_comparison_refused(
    mocker: MockerFixture, location: Literal["extras", "form_data"]
) -> None:
    """An unsaved comparison is refused independently in either SQL carrier."""
    predicate: str = f"{_SUBJECT} = 'BOB'"
    qc: MagicMock = _drill_by_ctx(mocker, predicate)
    if location == "form_data":
        _with_saved_extras_only(qc)
        qc.form_data["adhoc_filters"] = [_sql_adhoc_filter(predicate)]
    assert query_context_modified(qc)
    assert _chartless_dashboard_extras_modified(qc)


def test_drill_by_predicate_in_having_refused(mocker: MockerFixture) -> None:
    """An unsaved SQL comparison is refused in HAVING as well as WHERE."""
    qc = _drill_by_ctx(mocker, f"{_SUBJECT} = 'BOB'")
    query = qc.queries[0]
    query.extras = {
        "where": _composed_where(_SAVED_CHART_SQL),
        "having": _composed_where(f"{_SUBJECT} = 'BOB'"),
    }
    _assert_the_dashboard_rule_refuses(qc)


def test_non_guest_chartless_request_not_compared(
    mocker: MockerFixture, app_context: None
) -> None:
    """A logged-in user's chartless request is not held to the guest rules."""
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    mocker.patch.object(sm, "has_datasource_access", return_value=True)
    mocker.patch.object(sm, "raise_for_unsupported_guest_rls")
    compare = mocker.patch(
        "superset.security.manager._chartless_sql_extras_modified", return_value=True
    )
    qc = _drill_by_ctx(
        mocker,
        f"{_SUBJECT} = 'BOB' OR 1=1",
        filters=[{"col": {"sqlExpression": "ssn"}, "op": "==", "val": 1}],
    )
    sm.raise_for_access(query_context=qc)
    compare.assert_not_called()

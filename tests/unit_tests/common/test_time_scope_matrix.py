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
"""Generated cases for where a time range lands (#39681).

Every combination of x-axis kind, Time Column, saved ``TEMPORAL_RANGE``
filters, range source and the "Always filter main datetime column" flag is
checked against the invariants of the time scope and against master's rules
(``master_time_range_rules``). A difference from master must be explained by
the whitelist, which mirrors the #39681 entry in UPDATING.md.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pandas as pd
import pytest

from superset.common.chart_data import ChartDataResultType
from superset.common.db_query_status import QueryStatus
from superset.common.query_context import QueryContext
from superset.common.query_context_factory import QueryContextFactory
from superset.common.query_object import QueryObject
from superset.common.query_serialization import (
    load_serialized_query,
    serialize_query,
)
from superset.common.utils.time_range_utils import get_since_until_from_time_range
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.exceptions import QueryObjectValidationError
from superset.models.core import Database
from superset.utils import json
from superset.utils.date_parser import is_no_time_range
from tests.unit_tests.common import master_time_range_rules as master

R = "2004-01-01 : 2005-01-01"
R2 = "2000-01-01 : 2001-01-01"
R3 = "2002-01-01 : 2003-01-01"
B = "2004-03-01 00:00:00 : 2004-04-01 00:00:00"
NF = "No filter"
TR = "TEMPORAL_RANGE"
COUNT: dict[str, str] = {
    "expressionType": "SQL",
    "sqlExpression": "COUNT(*)",
    "label": "count",
}
LOWER: dict[str, str] = {
    "ds": "ds",
    "created_at": "created_at",
    "updated_at": "updated_at",
}
UPPER: dict[str, str] = {
    "ds": "DS",
    "created_at": "CREATED_AT",
    "updated_at": "UPDATED_AT",
}


@dataclass(frozen=True)
class Axis:
    """An x-axis kind and the datetime column the rules must read from it."""

    kind: str  # "none", "physical" or "sql"
    value: str | None = None  # column name or SQL expression
    axis_column: str | None = None  # the expected usable axis column
    declined: bool = False
    upper: bool = False
    extra_datetime: tuple[str, ...] = ()

    @property
    def names(self) -> dict[str, str]:
        return UPPER if self.upper else LOWER

    def form_data(self) -> dict[str, Any]:
        if self.kind == "none":
            return {}
        x_axis: Any = (
            self.value
            if self.kind == "physical"
            else {"expressionType": "SQL", "sqlExpression": self.value, "label": "x"}
        )
        form_data: dict[str, Any] = {"x_axis": x_axis}
        if self.declined:
            form_data["x_axis_time_filter_declined"] = self.value
        return form_data

    def columns(self) -> list[Any]:
        if self.kind == "none":
            return ["country"]
        label = self.value if self.kind == "physical" else "x"
        return [
            {
                "columnType": "BASE_AXIS",
                "expressionType": "SQL",
                "sqlExpression": self.value,
                "label": label,
            }
        ]

    @property
    def datetime_index(self) -> bool:
        return (
            self.kind == "sql"
            or self.axis_column is not None
            or bool(self.kind == "physical" and self.value in self.names.values())
        )


AXES: dict[str, Axis] = {
    "none": Axis("none"),
    "categorical": Axis("physical", "country"),
    "ds": Axis("physical", "ds", axis_column="ds"),
    "created_at": Axis("physical", "created_at", axis_column="created_at"),
    "created_at declined": Axis("physical", "created_at", declined=True),
    "DATE(created_at)": Axis("sql", "DATE(created_at)", axis_column="created_at"),
    "date(created_at) upper": Axis(
        "sql", "date(created_at)", axis_column="CREATED_AT", upper=True
    ),
    "COALESCE(created_at, ds)": Axis("sql", "COALESCE(created_at, ds)"),
    "value / 10": Axis("sql", "value / 10"),
    "jinja": Axis("sql", "DATE(created_at) {{ '' }}"),
}
TIME_COLUMNS: dict[str, tuple[str, ...]] = {
    "none": ("none", "explicit", "legacy granularity_sqla", "legacy fallback"),
}
SOURCES: tuple[str, ...] = ("none", "native", "cross ds", "sunburst", "no filter")
FILTER_STATES: list[tuple[str | None, str | None, str | None]] = list(
    itertools.product((None, NF, R2), (None, NF, R2), (None, NF, R2))
)


@dataclass
class Case:
    """One generated chart query."""

    axis: Axis
    time_column: str
    states: tuple[str | None, str | None, str | None]
    source: str
    always: bool
    range_value: str = R
    order: tuple[str, ...] = ("ds", "created_at", "updated_at")
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def names(self) -> dict[str, str]:
        return self.axis.names

    @property
    def time_range(self) -> str | None:
        return {
            "none": None,
            "native": self.range_value,
            "cross ds": B,
            "sunburst": B,
            "no filter": NF,
        }[self.source]

    @property
    def cross_column(self) -> str | None:
        return {"cross ds": "ds", "sunburst": "created_at"}.get(self.source)

    def dataset(self) -> SqlaTable:
        names = self.names
        return SqlaTable(
            id=1,
            table_name="events",
            database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
            columns=[
                *(
                    TableColumn(column_name=names[key], type="DATETIME", is_dttm=True)
                    for key in ("ds", "created_at", "updated_at")
                ),
                *(
                    TableColumn(column_name=name, type="DATETIME", is_dttm=True)
                    for name in self.axis.extra_datetime
                ),
                TableColumn(column_name="country", type="VARCHAR"),
                TableColumn(column_name="value", type="INTEGER"),
            ],
            main_dttm_col=names["ds"],
            always_filter_main_dttm=self.always,
        )

    def saved_filters(self) -> list[dict[str, Any]]:
        values = dict(zip(("ds", "created_at", "updated_at"), self.states, strict=True))
        return [
            {"col": self.names[key], "op": TR, "val": values[key]}
            for key in self.order
            if values[key] is not None
        ]

    def query(self, drill: bool = False) -> dict[str, Any]:
        filters = self.saved_filters()
        if self.cross_column:
            filters.append(
                {
                    "col": self.names[self.cross_column],
                    "op": TR,
                    "val": B,
                    "isExtra": True,
                }
            )
        query: dict[str, Any] = {
            "columns": [] if drill else self.axis.columns(),
            "metrics": [] if drill else [COUNT],
            "filters": filters,
        }
        if self.time_range is not None:
            query["time_range"] = self.time_range
        if self.time_column == "explicit":
            query["granularity"] = self.names["created_at"]
        if self.time_column.startswith("legacy") and not drill:
            query["is_timeseries"] = True
        query.update(deepcopy(self.extra.get("query", {})))
        return query

    def form_data(self, drill: bool = False) -> dict[str, Any]:
        form_data: dict[str, Any] = self.axis.form_data()
        if self.time_column == "legacy granularity_sqla" and not drill:
            form_data["granularity_sqla"] = self.names["ds"]
        extra: dict[str, Any] = {}
        if self.source == "native":
            extra["time_range"] = self.range_value
        elif self.cross_column:
            extra["time_range"] = B
            extra["filters"] = [
                {"col": self.names[self.cross_column], "op": TR, "val": B}
            ]
        if extra:
            form_data["extra_form_data"] = extra
        return form_data

    @property
    def explicit_time_column(self) -> str | None:
        if granularity := self.extra.get("query", {}).get("granularity"):
            return granularity
        if self.time_column == "explicit":
            return self.names["created_at"]
        if self.time_column == "legacy granularity_sqla":
            return self.names["ds"]
        return None

    @property
    def axis_column(self) -> str | None:
        """The usable x-axis column: a declined x-axis with its own filter counts.

        Its own filter is one the chart saved: a cross-filter the dashboard
        appends on that column does not count.
        """
        if self.axis.declined and self.axis.value in {
            flt["col"] for flt in self.query()["filters"] if not flt.get("isExtra")
        }:
            return self.axis.value
        return self.axis.axis_column

    def scope(self) -> set[str] | None:
        """The chart's time columns per the rules, or None when unknown."""
        axis_column = self.axis_column
        if self.explicit_time_column is None and axis_column is None:
            return None
        names = self.names
        scope = {names["ds"], *(c for c in (axis_column,) if c)}
        if self.explicit_time_column:
            scope.add(self.explicit_time_column)
        if self.axis.kind == "physical" and self.axis.value:
            scope.add(self.axis.value)
        if self.cross_column:
            scope.add(names[self.cross_column])
        return scope

    def __str__(self) -> str:
        return (
            f"{self.axis.value or self.axis.kind}|{self.time_column}|"
            f"{self.states}|{self.source}|always={self.always}"
        )


REVERSED: tuple[str, ...] = ("updated_at", "created_at", "ds")


def generated_cases(axis: str, source: str, always: bool) -> Iterator[Case]:
    for time_column in TIME_COLUMNS.get(axis, ("none", "explicit")):
        for states in FILTER_STATES:
            yield Case(AXES[axis], time_column, states, source, always)


def reordered_cases(axis: str, source: str, always: bool) -> Iterator[Case]:
    """Cases with two saved filters or more, listed in the reverse order.

    Without a Time Column: with one, the filters it replaces are master's.
    """
    for case in generated_cases(axis, source, always):
        if (
            case.time_column == "none"
            and sum(state is not None for state in case.states) > 1
        ):
            yield Case(
                case.axis, case.time_column, case.states, source, always, order=REVERSED
            )


def _patched(dataset: SqlaTable) -> Any:
    return patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=dataset,
    )


def create(case: Case, drill: bool = False) -> QueryContext:
    """Build the chart's query context as the chart data endpoint does."""
    with _patched(case.dataset()):
        return QueryContextFactory().create(
            datasource={"id": 1, "type": "table"},
            queries=[case.query(drill)],
            form_data=case.form_data(drill),
            # As the samples endpoint builds a Drill to Detail query.
            result_type=ChartDataResultType.DRILL_DETAIL if drill else None,
        )


def describe(context: QueryContext) -> dict[str, Any]:
    """What a query is made of: everything its SQL and cache key depend on."""
    query_object: QueryObject = context.queries[0]
    try:
        query_object.validate()
        key: str | None = context.query_cache_key(query_object)
    except QueryObjectValidationError as ex:
        key = f"invalid: {ex}"
    return {
        "query": json.dumps(query_object.to_dict(), sort_keys=True, default=str),
        "targets": getattr(query_object, "time_range_targets", "unrecorded"),
        "key": key,
    }


def rebuilt(case: Case, context: QueryContext) -> list[QueryContext]:
    """The query rebuilt from what a run leaves behind: async and raw restore."""
    with _patched(context.datasource):  # type: ignore[arg-type]
        from_json = load_serialized_query(
            json.loads(json.dumps(serialize_query(context, 0)))
        )
        from_raw = QueryContextFactory().create(
            **deepcopy(context.cache_values), form_data=deepcopy(context.form_data)
        )
    return [from_json, from_raw]


def master_query_object(case: Case, drill: bool = False) -> QueryObject:
    """The same query processed by master's rules."""
    with (
        _patched(case.dataset()),
        patch.object(
            QueryContextFactory,
            "_process_query_object",
            new=lambda self, datasource, form_data, query_object, **_: query_object,
        ),
    ):
        context = QueryContextFactory().create(
            datasource={"id": 1, "type": "table"},
            queries=[case.query(drill)],
            form_data=case.form_data(drill),
        )
    query_object: QueryObject = context.queries[0]
    query_object.from_dttm, query_object.to_dttm = get_since_until_from_time_range(
        master.get_time_range_from_filters(
            case.time_range, query_object.filter, query_object.columns
        ),
        query_object.time_shift,
        query_object.extras,
    )
    form_data = case.form_data(drill)
    master.apply_granularity(query_object, form_data, context.datasource)
    master.apply_filters(query_object, form_data)
    return query_object


def identifiers(column: object) -> tuple[str, ...]:
    if isinstance(column, str):
        return (column,)
    if isinstance(column, dict):
        return tuple(
            value for key in ("label", "sqlExpression") if (value := column.get(key))
        )
    return ()


def unbounded(value: object) -> bool:
    return value is None or (isinstance(value, str) and is_no_time_range(value))


def bounded_columns(query_object: QueryObject, dataset: SqlaTable) -> set[str]:
    """The datetime columns the query's SQL bounds."""
    datetime_columns = {c.column_name for c in dataset.columns if c.is_dttm}
    bounded: set[str] = set()
    if (granularity := query_object.granularity) and (
        query_object.from_dttm or query_object.to_dttm
    ):
        granularity = (
            granularity
            if granularity in datetime_columns
            else dataset.main_dttm_col or granularity
        )
        bounded.add(granularity)
        if dataset.always_filter_main_dttm and dataset.main_dttm_col:
            bounded.add(dataset.main_dttm_col)
    for flt in query_object.filter:
        if flt["op"] == TR and not unbounded(flt.get("val")):
            bounded.update(identifiers(flt["col"]))
    return bounded


def explain(case: Case, ours: QueryObject, theirs: QueryObject) -> set[str]:  # noqa: C901
    """Return the whitelist entries explaining how ours differs from master's.

    W1 a filter on a datetime column outside the scope keeps its value.
    W2 a filter is added on the temporal x-axis column.
    W3 a filter is added on the main datetime column (always-filter datasets).
    W4 the main datetime column is not inferred for a Custom SQL x-axis that
       reads exactly one datetime column.
    W7 without a time range, a temporal x-axis takes its bounds only from its
       own filter.
    """
    fired: set[str] = set()
    scope = case.scope()
    main = case.names["ds"]
    axis_column = case.axis_column
    input_filters = case.query()["filters"]
    if ours.granularity != theirs.granularity:
        if not (
            case.axis.kind == "sql"
            and axis_column is not None
            and theirs.granularity == main
            and ours.granularity is None
        ):
            raise AssertionError(
                f"granularity {ours.granularity!r} != master {theirs.granularity!r}"
            )
        fired.add("W4")
    filters = list(ours.filter)
    has_input = {c for f in input_filters for c in identifiers(f["col"])}
    for column, entry in ((axis_column, "W2"), (main, "W3")):
        added = next(
            (
                f
                for f in filters
                if column
                and column not in has_input
                and f["col"] == column
                and f["op"] == TR
            ),
            None,
        )
        if added is not None:
            filters.remove(added)
            fired.add(entry)
    if "W4" in fired:
        filters = [f for f in filters if not (f["op"] == TR and f["col"] == main)]
    assert len(filters) == len(theirs.filter), (
        f"filters {filters} != master {theirs.filter}"
    )
    for mine, master_filter in zip(filters, theirs.filter, strict=True):
        if mine == master_filter:
            continue
        if not (
            scope is not None
            and mine["op"] == TR
            and not set(identifiers(mine["col"])) & scope
            and mine in input_filters
            and master_filter["val"] == case.time_range
        ):
            raise AssertionError(f"filter {mine} != master {master_filter}")
        fired.add("W1")
    assert ours.columns == theirs.columns, "columns differ from master"
    if (ours.from_dttm, ours.to_dttm) != (theirs.from_dttm, theirs.to_dttm):
        if case.time_range is not None or axis_column is None:
            raise AssertionError(
                f"bounds {ours.from_dttm}..{ours.to_dttm} != master "
                f"{theirs.from_dttm}..{theirs.to_dttm}"
            )
        fired.add("W7")
    return fired


def check_case(  # noqa: C901
    case: Case, full: bool = True
) -> tuple[list[str], frozenset[str]]:
    """Return every invariant the case violates, and the case's target columns.

    ``full=False`` skips the raw restore, drill parity and the comparison.
    """
    violations: list[str] = []
    context = create(case)
    query_object: QueryObject = context.queries[0]
    sync = describe(context)
    try:
        for restored in rebuilt(case, context)[: None if full else 1]:
            if describe(restored) != sync:
                violations.append("I2 rebuild differs")
    except Exception as ex:  # noqa: BLE001
        violations.append(f"I2 rebuild raised {ex!r}")
    time_range = case.time_range
    input_filters = case.query()["filters"]
    for flt in query_object.filter:
        if (
            flt["op"] == TR
            and time_range is not None
            and flt.get("val") != time_range
            and flt not in input_filters
        ):
            violations.append(f"I8 non-target filter changed: {flt}")
    targets = getattr(query_object, "time_range_targets", "unrecorded")
    rewritten = frozenset(
        c
        for flt in query_object.filter
        if flt["op"] == TR and flt not in input_filters
        for c in identifiers(flt["col"])
    )
    known: bool = case.scope() is not None
    if time_range is not None and (
        targets == "unrecorded"
        or (targets is None) == known
        or not rewritten <= frozenset(targets or rewritten)
    ):
        violations.append(f"targets {targets} for known={known}, {sorted(rewritten)}")
    violations.extend(check_merge_view(case, query_object))
    dataset = context.datasource
    if (
        case.axis.kind == "sql"
        and case.axis.axis_column
        and time_range is not None
        and not unbounded(time_range)
        and case.explicit_time_column is None
        and case.axis.axis_column not in bounded_columns(query_object, dataset)  # type: ignore[arg-type]
    ):
        violations.append("I7 axis column unbounded")
    if full and not case.time_column.startswith("legacy"):
        drill = create(case, drill=True).queries[0]
        if drill.filter != query_object.filter:
            violations.append(f"drill {drill.filter} != chart {query_object.filter}")
    try:
        explain(case, query_object, master_query_object(case))
    except AssertionError as ex:
        violations.append(f"oracle: {ex}")
    if full and known and time_range is not None and not unbounded(time_range):
        violations.extend(
            check_comparison(case, query_object, dataset)  # type: ignore[arg-type]
        )
    recorded: frozenset[str] = (
        frozenset(targets)
        if isinstance(targets, frozenset)
        else frozenset(
            c
            for flt in query_object.filter
            if flt["op"] == TR and time_range is not None
            for c in identifiers(flt["col"])
        )
    )
    return [f"{case}: {violation}" for violation in violations], recorded


def check_merge_view(case: Case, query_object: QueryObject) -> list[str]:
    """The form data merge (macros, MCP) gives each saved filter the query's range.

    Legacy Time Column charts are skipped: the merge leaves their filters to
    the granularity, as before.
    """
    if case.time_column.startswith("legacy"):
        return []
    from superset.utils.core import merge_extra_form_data

    form_data: dict[str, Any] = {
        **case.form_data(),
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "operator": TR,
                "subject": flt["col"],
                "comparator": flt["val"],
            }
            for flt in case.saved_filters()
        ],
    }
    if case.time_range is not None:
        form_data["time_range"] = case.time_range
    if case.explicit_time_column:
        form_data["granularity"] = case.explicit_time_column
    merge_extra_form_data(form_data, case.dataset())
    applied: dict[str, Any] = {
        flt["col"]: flt["val"]
        for flt in query_object.filter
        if flt["op"] == TR and isinstance(flt["col"], str) and not flt.get("isExtra")
    } | {
        flt["col"]: flt["val"]
        for flt in query_object.filter
        if flt["op"] == TR and isinstance(flt["col"], str) and flt.get("isExtra")
    }
    return [
        f"merge view: {flt['subject']} {flt['comparator']!r}"
        f" != query {applied[flt['subject']]!r}"
        for flt in form_data["adhoc_filters"][: len(case.saved_filters())]
        if flt["subject"] in applied
        and (flt["comparator"] or NF) != (applied[flt["subject"]] or NF)
    ]


def compared(flt: Any, query_object: QueryObject) -> bool:
    targets = getattr(query_object, "time_range_targets", None)
    return flt["op"] == TR and (
        targets is None or bool(set(targets) & set(identifiers(flt["col"])))
    )


def check_comparison(
    case: Case, query_object: QueryObject, dataset: SqlaTable
) -> list[str]:
    """I5: the comparison bounds exactly the columns the main query bounds."""
    violations: list[str] = []
    main_bounds = bounded_columns(query_object, dataset)
    for offset in ("1 year ago", "2003-01-01 : 2004-01-01"):
        with patch(
            "superset.extensions.feature_flag_manager.is_feature_enabled",
            return_value=True,
        ):
            try:
                clone, _offset, _alignment = dataset._offset_query_object(
                    query_object,
                    offset,
                    cast(datetime, query_object.from_dttm),
                    cast(datetime, query_object.to_dttm),
                    case.axis.datetime_index,
                )
            except QueryObjectValidationError:
                if main_bounds:
                    violations.append(f"I5 {offset}: no comparison column")
                continue
            except AttributeError as ex:
                violations.append(f"I5 {offset}: {ex}")
                continue
        if bounded_columns(clone, dataset) != main_bounds:
            violations.append(
                f"I5 {offset}: bounds {sorted(bounded_columns(clone, dataset))}"
                f" != main {sorted(main_bounds)}"
            )
        kept = [f for f in query_object.filter if not compared(f, query_object)]
        if [f for f in clone.filter if not compared(f, query_object)] != kept:
            violations.append(f"I5 {offset}: other filters changed")
    return violations


GROUPS: list[tuple[str, str, bool]] = list(
    itertools.product(AXES, SOURCES, (False, True))
)


@pytest.mark.parametrize(
    ("axis", "source", "always"),
    [pytest.param(*group, id="-".join(map(str, group))) for group in GROUPS],
)
def test_generated_cases_hold_the_invariants(
    app_context: None, axis: str, source: str, always: bool
) -> None:
    """Every generated case meets I1, I2, I5, I7, I8, drill parity and the oracle.

    The cases are also listed in the reverse filter order, with lighter checks.
    """
    violations: list[str] = []
    by_presence: dict[tuple[Any, ...], set[frozenset[str]]] = {}
    for full, cases in ((True, generated_cases), (False, reordered_cases)):
        for case in cases(axis, source, always):
            case_violations, targets = check_case(case, full)
            violations.extend(case_violations)
            presence = (
                case.time_column,
                case.order,
                *(state is None for state in case.states),
            )
            by_presence.setdefault(presence, set()).add(targets)
    violations.extend(
        f"I1 {presence}: targets vary with values: {sorted(map(sorted, variants))}"
        for presence, variants in by_presence.items()
        if len(variants) > 1
    )
    assert not violations, "\n".join(violations[:8]) + f"\n({len(violations)} total)"


# Section 3 rows of the plan: (id, axis, time column, saved filters, source,
# always-filter, expected (column, value) filters, expected granularity).
Row = tuple[
    str,
    str,
    str,
    list[tuple[str, str]],
    str,
    bool,
    list[tuple[str, str]],
    str | None,
    dict[str, Any],
]
ROWS: list[Row] = [
    ("M1", "ds", "none", [("ds", NF), ("created_at", R2)], "native", False,
     [("ds", R), ("created_at", R2)], None, {}),
    ("M2", "created_at", "none", [("ds", NF)], "native", False,
     [("created_at", R), ("ds", R)], None, {}),
    ("M2d", "created_at declined", "none", [("ds", NF)], "native", False,
     [("ds", R)], None, {}),
    ("M3", "created_at", "none", [("ds", R2)], "native", False,
     [("created_at", R), ("ds", R)], None, {}),
    ("M4", "ds", "none", [("created_at", R)], "native", False,
     [("ds", R), ("created_at", R)], None, {}),
    ("M5", "created_at", "none", [], "native", False, [("created_at", R)], None, {}),
    ("M5d", "created_at declined", "none", [], "native", False, [], None, {}),
    # a declined x-axis that has a filter of its own is a known axis
    ("M5d filtered", "created_at declined", "none",
     [("created_at", NF), ("updated_at", R2)], "native", False,
     [("created_at", R), ("updated_at", R2)], None, {}),
    # a cross-filter on a declined x-axis is not its own filter: every time
    # filter takes the bucket, as every one takes a plain dashboard range
    ("M5d cross", "created_at declined", "none", [("updated_at", R2)], "sunburst",
     False, [("updated_at", B), ("created_at", B)], None, {}),
    ("M5d filtered cross", "created_at declined", "none",
     [("created_at", NF), ("updated_at", R2)], "sunburst", False,
     [("created_at", B), ("updated_at", R2), ("created_at", B)], None, {}),
    ("M5u", "created_at", "none", [("updated_at", R2)], "native", False,
     [("created_at", R), ("updated_at", R2)], None, {}),
    ("M6", "categorical", "none", [("created_at", NF), ("updated_at", R2)],
     "native", False, [("created_at", R), ("updated_at", R)], None, {}),
    ("M7 totals", "none", "none", [("ds", NF), ("updated_at", R2)], "native",
     False, [("ds", R), ("updated_at", R)], None, {}),
    ("M9", "none", "none", [("ds", NF)], "native", False, [("ds", R)], None, {}),
    ("M10", "ds", "explicit", [("ds", NF), ("updated_at", R2)], "native", False,
     [("updated_at", R2)], "created_at", {}),
    ("M11m", "none", "legacy fallback", [("ds", NF), ("created_at", R2)],
     "native", False, [("ds", R), ("created_at", R)], "ds", {}),
    ("M12", "DATE(created_at)", "none", [], "native", False,
     [("created_at", R)], None, {}),
    ("M12a", "DATE(created_at)", "none", [("created_at", NF)], "native", False,
     [("created_at", R)], None, {}),
    ("M12b", "date(created_at) upper", "none", [("CREATED_AT", NF)], "native",
     False, [("CREATED_AT", R)], None, {}),
    ("M12c jinja", "jinja", "none", [("ds", NF), ("created_at", R2)], "native",
     False, [("created_at", R)], "ds", {}),
    ("M13", "DATE(created_at)", "none", [("ds", NF)], "native", False,
     [("created_at", R), ("ds", R)], None, {}),
    ("M14", "DATE(created_at)", "none", [("ds", R2)], "native", False,
     [("created_at", R), ("ds", R)], None, {}),
    ("M15", "COALESCE(created_at, ds)", "none",
     [("created_at", R2), ("updated_at", R3)], "native", False,
     [("created_at", R), ("updated_at", R)], "ds", {}),
    ("M16", "value / 10", "none", [("updated_at", R2)], "native", False,
     [("updated_at", R)], "ds", {}),
    ("M17", "DATE(created_at)", "none", [], "native", True,
     [("created_at", R), ("ds", R)], None, {}),
    ("M18", "created_at", "none", [("ds", NF)], "native", True,
     [("created_at", R), ("ds", R)], None, {}),
    ("M18n", "created_at", "none", [], "native", True,
     [("created_at", R), ("ds", R)], None, {}),
    ("X2", "created_at", "none", [("created_at", NF)], "cross ds", False,
     [("created_at", B), ("ds", B)], None, {}),
    ("M19s", "ds", "none", [("ds", NF), ("updated_at", R2)], "sunburst", False,
     [("ds", B), ("updated_at", R2), ("created_at", B)], None, {}),
    ("M19c", "categorical", "none", [("ds", NF), ("updated_at", R2)], "cross ds",
     False, [("ds", B), ("updated_at", B), ("ds", B)], None, {}),
    ("M24", "created_at", "none",
     [("ds", R2), ("created_at", R3), ("updated_at", R2)], "no filter", False,
     [("ds", NF), ("created_at", NF), ("updated_at", R2)], None, {}),
    ("M2s", "created_at", "none", [("ds", "Last week")], "native", False,
     [("created_at", "Last year"), ("ds", "Last year")], None,
     {"range": "Last year"}),
    ("M8", "none", "none", [("created_at", "Last week"), ("updated_at", "Last month")],
     "native", False, [("created_at", "Last week"), ("updated_at", "Last week")],
     None, {"range": "Last week"}),
    ("M8 flip", "none", "none",
     [("created_at", "Last week"), ("updated_at", "Last month")], "native", False,
     [("created_at", "Last year"), ("updated_at", "Last year")], None,
     {"range": "Last year"}),
    ("M11", "none", "none", [("ds", R3), ("created_at", R2)], "native", False,
     [("created_at", R2)], "ds",
     {"query": {"granularity": "ds", "is_timeseries": True}}),
    ("M19", "created_at", "none", [("ds", R2), ("created_at", "Last year")],
     "cross ds", False, [("ds", B), ("created_at", B), ("ds", B)], None, {}),
    ("M19u", "created_at", "none",
     [("ds", R2), ("created_at", "Last year"), ("updated_at", R3)], "cross ds", False,
     [("ds", B), ("created_at", B), ("updated_at", R3), ("ds", B)], None, {}),
    # a saved range on the cross-filtered column takes the bucket too
    ("X3", "created_at", "none", [("ds", R2), ("updated_at", R3)], "cross ds",
     False, [("created_at", B), ("ds", B), ("updated_at", R3), ("ds", B)], None, {}),
    ("M19s saved", "ds", "none",
     [("ds", NF), ("created_at", R2), ("updated_at", R3)], "sunburst", False,
     [("ds", B), ("created_at", B), ("updated_at", R3), ("created_at", B)], None,
     {}),
]  # fmt: skip


def row_case(row: Row) -> Case:
    _id, axis, time_column, saved, source, always, _expected, _granularity, more = row
    case = Case(
        AXES[axis],
        time_column,
        (None, None, None),
        source,
        always,
        range_value=more.get("range", R),
    )
    case.extra["query"] = {
        "filters": [{"col": col, "op": TR, "val": val} for col, val in saved]
        + case.query()["filters"],
        **more.get("query", {}),
    }
    return case


ROW_PARAMS: list[Any] = [pytest.param(row, id=row[0]) for row in ROWS]


@pytest.mark.parametrize("row", ROW_PARAMS)
def test_plan_rows(app_context: None, row: Row) -> None:
    """Each section 3 row of the plan gets its target filters and granularity."""
    query_object = create(row_case(row)).queries[0]
    assert [
        (flt["col"], flt["val"]) for flt in query_object.filter if flt["op"] == TR
    ] == row[6]
    assert query_object.granularity == row[7]


@pytest.mark.parametrize("row", ROW_PARAMS)
def test_plan_rows_hold_the_invariants(app_context: None, row: Row) -> None:
    """Each section 3 row also meets every invariant of the generated cases."""
    assert check_case(row_case(row))[0] == []


WHITELIST_CASES: dict[str, Case] = {
    "W1": row_case(ROWS[0]),  # M1: created_at keeps its saved range
    "W2": row_case(next(row for row in ROWS if row[0] == "M5")),
    "W3": row_case(next(row for row in ROWS if row[0] == "M18n")),
    "W4": row_case(next(row for row in ROWS if row[0] == "M12")),
    "W7": Case(AXES["created_at"], "none", (R2, None, None), "none", False),
}


@pytest.mark.parametrize("entry", list(WHITELIST_CASES))
def test_every_factory_whitelist_entry_fires(app_context: None, entry: str) -> None:
    """Each whitelist entry explains a real difference from master."""
    case = WHITELIST_CASES[entry]
    fired = explain(case, create(case).queries[0], master_query_object(case))
    assert entry in fired
    assert check_case(case)[0] == []


def test_comparison_whitelist_fires_without_a_label_bound(app_context: None) -> None:
    """W5: a known scope's comparison bounds the axis column, not the axis label.

    Master gave the clone the x-axis label as granularity, which a Custom SQL
    label turns into the main datetime column; the main query does not bound it.
    """
    from superset.utils.core import get_x_axis_label

    case = row_case(next(row for row in ROWS if row[0] == "M12"))
    context = create(case)
    query_object = context.queries[0]
    dataset = context.datasource
    with patch(
        "superset.extensions.feature_flag_manager.is_feature_enabled",
        return_value=False,
    ):
        clone, _offset, _alignment = dataset._offset_query_object(  # type: ignore[attr-defined]
            query_object,
            "1 year ago",
            query_object.from_dttm,
            query_object.to_dttm,
            True,
        )
    master_granularity = query_object.granularity or get_x_axis_label(
        query_object.columns
    )
    assert master_granularity == "x"
    assert clone.granularity == "created_at"
    assert bounded_columns(clone, dataset) == bounded_columns(  # type: ignore[arg-type]
        query_object,
        dataset,  # type: ignore[arg-type]
    )


def test_comparison_on_the_axis_expression_bounds_no_axis_label(
    app_context: None,
) -> None:
    """A comparison whose only compared filter is on the Custom SQL axis.

    That filter carries the range on the axis expression, not on the column it
    reads, so the comparison has no axis column to bound by granularity. The
    x-axis label must not take its place: as granularity, a Custom SQL label
    turns into the main datetime column, which the main query does not bound.
    """
    axis = AXES["DATE(created_at)"]
    case = Case(axis, "none", (None, None, None), "native", False)
    case.extra["query"] = {
        "filters": [{"col": axis.columns()[0], "op": TR, "val": NF}],
    }
    context = create(case)
    query_object = context.queries[0]
    dataset = context.datasource
    assert query_object.granularity is None
    assert bounded_columns(query_object, dataset) == {  # type: ignore[arg-type]
        "x",
        "DATE(created_at)",
    }
    assert check_comparison(case, query_object, dataset) == []  # type: ignore[arg-type]


def test_dashboard_context_stamps_only_targets(app_context: None) -> None:
    """W6: the server-side dashboard range marks only the filters it fills."""
    from superset.charts.data.dashboard_filter_context import (
        apply_dashboard_filter_context,
    )

    case = Case(AXES["ds"], "none", (NF, NF, None), "none", False)
    query_context: dict[str, Any] = {
        "datasource": {"id": 1, "type": "table"},
        "queries": [case.query()],
        "form_data": case.form_data(),
    }
    apply_dashboard_filter_context(query_context, {"time_range": R})
    with _patched(case.dataset()):
        context = QueryContextFactory().create(
            datasource=query_context["datasource"],
            queries=query_context["queries"],
            form_data=query_context["form_data"],
        )
    assert context.queries[0].filter == [
        {"col": "ds", "op": TR, "val": R, "isExtra": True},
        {"col": "created_at", "op": TR, "val": NF},
    ]


@pytest.mark.parametrize(
    ("x_axis", "saved", "cross_column"),
    [
        # the reviewer's case: a cross-filter on a column that has a saved range
        ("created_at", [("created_at", NF), ("updated_at", R2)], "updated_at"),
        # Sunburst-style: the cross-filtered column is not the x-axis
        ("ds", [("ds", NF), ("created_at", R2), ("updated_at", R3)], "created_at"),
    ],
)
def test_drill_samples_with_extra_form_data_equal_the_chart(
    app_context: None, x_axis: str, saved: list[tuple[str, str]], cross_column: str
) -> None:
    """M20: Drill to Detail sent with extra_form_data gets the chart's filters."""
    from superset.views.datasource.schemas import SamplesPayloadSchema
    from superset.views.datasource.utils import _split_samples_form_data

    cross_filter: dict[str, Any] = {"col": cross_column, "op": TR, "val": B}
    filters: list[dict[str, Any]] = [
        *({"col": col, "op": TR, "val": val} for col, val in saved),
        {**cross_filter, "isExtra": True},
    ]
    extra_form_data: dict[str, Any] = {"time_range": B, "filters": [cross_filter]}
    case = Case(AXES[x_axis], "none", (None, None, None), "none", False)
    dataset = case.dataset()
    with _patched(dataset):
        chart = (
            QueryContextFactory()
            .create(
                datasource={"id": 1, "type": "table"},
                queries=[
                    {
                        "columns": AXES[x_axis].columns(),
                        "metrics": [COUNT],
                        "time_range": B,
                        "filters": deepcopy(filters),
                    }
                ],
                form_data={"x_axis": x_axis, "extra_form_data": extra_form_data},
            )
            .queries[0]
        )
        payload = SamplesPayloadSchema().load(
            {
                "x_axis": x_axis,
                "extra_form_data": extra_form_data,
                "time_range": B,
                "filters": deepcopy(filters),
            }
        )
        query, form_data = _split_samples_form_data(payload, None)
        drill = (
            QueryContextFactory()
            .create(
                datasource={"id": 1, "type": "table"},
                queries=[{**(query or {}), "columns": [], "metrics": []}],
                form_data=form_data,
                result_type=ChartDataResultType.DRILL_DETAIL,
            )
            .queries[0]
        )
    assert drill.filter == chart.filter
    assert [flt["val"] for flt in chart.filter if flt["col"] == cross_column] == [
        B,
        B,
    ]


def test_drill_samples_of_an_mcp_chart_equal_the_chart(app_context: None) -> None:
    """Drill to Detail of an MCP-generated chart bounds the chart's time column.

    The chart binds its dashboard time filter to ds, so created_at keeps its
    saved range; the drill payload carries that binding to the form data.
    """
    from superset.constants import MCP_DASHBOARD_TIME_FILTER_SUBJECT
    from superset.views.datasource.schemas import SamplesPayloadSchema
    from superset.views.datasource.utils import _split_samples_form_data

    filters: list[dict[str, Any]] = [
        {"col": "ds", "op": TR, "val": NF},
        {"col": "created_at", "op": TR, "val": R2},
    ]
    chart_form_data: dict[str, Any] = {
        "x_axis": "country",
        MCP_DASHBOARD_TIME_FILTER_SUBJECT: "ds",
        "extra_form_data": {"time_range": R},
    }
    case = Case(AXES["categorical"], "none", (None, None, None), "none", False)
    with _patched(case.dataset()):
        chart = (
            QueryContextFactory()
            .create(
                datasource={"id": 1, "type": "table"},
                queries=[
                    {
                        "columns": AXES["categorical"].columns(),
                        "metrics": [COUNT],
                        "time_range": R,
                        "filters": deepcopy(filters),
                    }
                ],
                form_data=deepcopy(chart_form_data),
            )
            .queries[0]
        )
        payload = SamplesPayloadSchema().load(
            {**deepcopy(chart_form_data), "time_range": R, "filters": deepcopy(filters)}
        )
        query, form_data = _split_samples_form_data(payload, None)
        drill = (
            QueryContextFactory()
            .create(
                datasource={"id": 1, "type": "table"},
                queries=[{**(query or {}), "columns": [], "metrics": []}],
                form_data=form_data,
                result_type=ChartDataResultType.DRILL_DETAIL,
            )
            .queries[0]
        )
    assert [(flt["col"], flt["val"]) for flt in chart.filter] == [
        ("ds", R),
        ("created_at", R2),
    ]
    assert drill.filter == chart.filter


@pytest.mark.parametrize(
    ("axis", "states", "always", "mcp_subject"),
    [
        # an unbounded saved filter on the x-axis
        ("ds", (NF, R2, None), False, None),
        # a bounded saved filter on the x-axis
        ("ds", (R3, R2, None), False, None),
        # a filter added on the x-axis
        ("created_at", (NF, None, R2), False, None),
        # a declined x-axis
        ("created_at declined", (NF, None, R2), False, None),
        # always filter the main datetime column
        ("created_at", (None, None, R2), True, None),
        # an MCP-generated chart's time filter column
        ("categorical", (NF, R2, None), False, "ds"),
        # a Custom SQL x-axis
        ("DATE(created_at)", (None, NF, R2), False, None),
    ],
    ids=[
        "unbounded",
        "bounded",
        "inserted",
        "declined",
        "always",
        "mcp",
        "custom-sql",
    ],
)
def test_warmed_query_has_the_live_dashboard_cache_key(
    app_context: None,
    axis: str,
    states: tuple[str | None, str | None, str | None],
    always: bool,
    mcp_subject: str | None,
) -> None:
    """Cache warm-up fills the key the live dashboard reads for the same chart.

    The live request is what the dashboard sends: the chart's query and form
    data with the dashboard range. The warmed one is the chart's saved query
    context with the dashboard's Time Range default applied by
    ``apply_dashboard_warm_up_context``.
    """
    from superset.charts.data.dashboard_filter_context import (
        apply_dashboard_warm_up_context,
    )
    from superset.constants import MCP_DASHBOARD_TIME_FILTER_SUBJECT

    live_case = Case(AXES[axis], "none", states, "native", always)
    saved_case = Case(AXES[axis], "none", states, "none", always)
    live_form_data = live_case.form_data()
    saved_form_data = saved_case.form_data()
    if mcp_subject:
        live_form_data[MCP_DASHBOARD_TIME_FILTER_SUBJECT] = mcp_subject
        saved_form_data[MCP_DASHBOARD_TIME_FILTER_SUBJECT] = mcp_subject
    saved: dict[str, Any] = {
        "datasource": {"id": 1, "type": "table"},
        "queries": [saved_case.query()],
        "form_data": saved_form_data,
    }
    apply_dashboard_warm_up_context(saved, [], {"time_range": R})
    with _patched(live_case.dataset()):
        live = QueryContextFactory().create(
            datasource={"id": 1, "type": "table"},
            queries=[live_case.query()],
            form_data=live_form_data,
        )
        warmed = QueryContextFactory().create(**saved)
        live_key = live.query_cache_key(live.queries[0])
        warmed_key = warmed.query_cache_key(warmed.queries[0])
    assert warmed.queries[0].filter == live.queries[0].filter
    assert warmed_key == live_key


_COMPARISON_CHARTS: dict[str, tuple[Any, list[tuple[str, str]]]] = {
    # an x-axis with no filter of its own and a time filter on another column
    "created_at": ("created_at", [("ds", "2000-01-01 : 2006-01-01")]),
    "ds": ("ds", [("created_at", "2004-01-01 : 2005-01-01")]),
    # a relabelled axis over created_at, filtering ds and created_at
    "relabel": (
        {"sqlExpression": "created_at", "label": "day"},
        [("ds", "2000-01-01 : 2006-01-01"), ("created_at", "2004-01-01 : 2005-01-01")],
    ),
}

# What master's time comparison queries for these charts without a time range:
# chart, offset, from, to, granularity and the temporal filters.
_MASTER_COMPARISONS = [
    ("created_at", "1 year ago", "1999-01-01 00:00:00", "2005-01-01 00:00:00", "created_at", [("ds", "1999-01-01 00:00:00 : 2005-01-01 00:00:00")]),  # noqa: E501
    ("created_at", "2003-01-01", "1996-12-31 00:00:00", "2003-01-01 00:00:00", "created_at", [("ds", "1996-12-31 00:00:00 : 2003-01-01 00:00:00")]),  # noqa: E501
    ("created_at", "2003-01-01 : 2004-01-01", "2003-01-01 00:00:00", "2004-01-01 00:00:00", "created_at", [("ds", "2003-01-01 00:00:00 : 2004-01-01 00:00:00")]),  # noqa: E501
    ("created_at", "inherit", "1993-12-31 00:00:00", "2000-01-01 00:00:00", "created_at", [("ds", "1993-12-31 00:00:00 : 2000-01-01 00:00:00")]),  # noqa: E501
    ("ds", "1 year ago", "2003-01-01 00:00:00", "2004-01-01 00:00:00", "ds", [("created_at", "2003-01-01 00:00:00 : 2004-01-01 00:00:00")]),  # noqa: E501
    ("ds", "2003-01-01", "2003-01-01 00:00:00", "2004-01-02 00:00:00", "ds", [("created_at", "2003-01-01 00:00:00 : 2004-01-02 00:00:00")]),  # noqa: E501
    ("ds", "2003-01-01 : 2004-01-01", "2003-01-01 00:00:00", "2004-01-01 00:00:00", "ds", [("created_at", "2003-01-01 00:00:00 : 2004-01-01 00:00:00")]),  # noqa: E501
    ("ds", "inherit", "2002-12-31 00:00:00", "2004-01-01 00:00:00", "ds", [("created_at", "2002-12-31 00:00:00 : 2004-01-01 00:00:00")]),  # noqa: E501
    ("relabel", "1 year ago", "1999-01-01 00:00:00", "2005-01-01 00:00:00", "day", [("ds", "1999-01-01 00:00:00 : 2005-01-01 00:00:00"), ("created_at", "2004-01-01 : 2005-01-01")]),  # noqa: E501
    ("relabel", "2003-01-01", "1996-12-31 00:00:00", "2003-01-01 00:00:00", "day", [("ds", "1996-12-31 00:00:00 : 2003-01-01 00:00:00"), ("created_at", "2004-01-01 : 2005-01-01")]),  # noqa: E501
    ("relabel", "2003-01-01 : 2004-01-01", "2003-01-01 00:00:00", "2004-01-01 00:00:00", "day", [("ds", "2003-01-01 00:00:00 : 2004-01-01 00:00:00")]),  # noqa: E501
    ("relabel", "inherit", "1993-12-31 00:00:00", "2000-01-01 00:00:00", "day", [("ds", "1993-12-31 00:00:00 : 2000-01-01 00:00:00"), ("created_at", "2004-01-01 : 2005-01-01")]),  # noqa: E501
]  # fmt: skip


@pytest.mark.parametrize(
    ("chart", "offset", "from_dttm", "to_dttm", "granularity", "filters"),
    _MASTER_COMPARISONS,
)
def test_comparison_without_a_time_range_queries_what_master_does(  # noqa: PLR0913
    app_context: None,
    chart: str,
    offset: str,
    from_dttm: str,
    to_dttm: str,
    granularity: str,
    filters: list[tuple[str, str]],
) -> None:
    """A time comparison without a recorded time range follows master.

    It rewrites the filter master's rule selects (the x-axis label's, else the
    first), so it starts from that filter's bounds, not the main query's
    x-axis filter. Run through ``processing_time_offsets``; only the query
    execution is faked.
    """
    x_axis, chart_filters = _COMPARISON_CHARTS[chart]
    axis = (
        {"columnType": "BASE_AXIS", "sqlExpression": x_axis, "label": x_axis}
        if isinstance(x_axis, str)
        else {"columnType": "BASE_AXIS", **x_axis}
    )
    case = Case(AXES["none"], "none", (None, None, None), "none", False)
    dataset = case.dataset()
    with _patched(dataset):
        query_object = (
            QueryContextFactory()
            .create(
                datasource={"id": 1, "type": "table"},
                queries=[
                    {
                        "columns": [axis],
                        "metrics": [COUNT],
                        "filters": [
                            {"col": col, "op": TR, "val": val}
                            for col, val in chart_filters
                        ],
                        "time_offsets": [offset],
                    }
                ],
                form_data={
                    "x_axis": x_axis
                    if isinstance(x_axis, str)
                    else {"expressionType": "SQL", **x_axis}
                },
            )
            .queries[0]
        )
    label = axis["label"]
    df = pd.DataFrame(
        {label: pd.to_datetime(["2004-01-01", "2004-06-01"]), "count": [1, 2]}
    )
    queried: list[dict[str, Any]] = []

    def fake_query(query: dict[str, Any]) -> Any:
        queried.append(query)
        return SimpleNamespace(
            df=pd.DataFrame({label: pd.to_datetime(["2003-01-01"]), "count": [1]}),
            query="SELECT 1",
            sql_shifted_temporal_labels=None,
            status=QueryStatus.SUCCESS,
            error_message=None,
        )

    with (
        patch.object(dataset, "query", fake_query),
        patch.object(dataset, "normalize_df", side_effect=lambda df, *_, **__: df),
        patch.object(dataset, "get_time_grain", return_value=None),
        patch(
            "superset.extensions.feature_flag_manager.is_feature_enabled",
            return_value=True,
        ),
        patch("superset.common.utils.query_cache_manager.QueryCacheManager") as cache,
    ):
        cache.get.return_value = SimpleNamespace(is_loaded=False)
        dataset.processing_time_offsets(df, query_object, None, None, False)
    (comparison,) = queried
    assert (str(comparison["from_dttm"]), str(comparison["to_dttm"])) == (
        from_dttm,
        to_dttm,
    )
    assert comparison["granularity"] == granularity
    assert [
        (str(flt["col"]), str(flt["val"]))
        for flt in comparison["filter"]
        if flt["op"] == TR
    ] == filters


def test_warmed_query_without_dashboard_defaults_has_the_live_cache_key(
    app_context: None,
) -> None:
    """A saved query context without form data warms with the chart's own.

    The live request carries the chart's form data; without dashboard
    defaults, warm-up must still fill the key that request reads.
    """
    from superset.models.slice import Slice

    # The x-axis created_at has no filter of its own; ds has a bounded range.
    case = Case(AXES["created_at"], "none", (R2, None, None), "none", False)
    form_data = {**case.form_data(), "viz_type": "echarts_timeseries_bar"}
    slc = Slice(
        id=7,
        slice_name="saved without form data",
        viz_type="echarts_timeseries_bar",
        datasource_id=1,
        datasource_type="table",
        params=json.dumps(form_data),
        query_context=json.dumps(
            {"datasource": {"id": 1, "type": "table"}, "queries": [case.query()]}
        ),
    )
    with (
        _patched(case.dataset()),
        patch.object(QueryContextFactory, "_get_slice", return_value=slc),
    ):
        warmed = slc.get_query_context()
        live = QueryContextFactory().create(
            datasource={"id": 1, "type": "table"},
            queries=[case.query()],
            form_data=slc.form_data,
        )
        assert warmed is not None
        warmed_key = warmed.query_cache_key(warmed.queries[0])
        live_key = live.query_cache_key(live.queries[0])
    assert warmed_key == live_key


@pytest.mark.parametrize(
    ("filters", "time_range", "expected_range", "expected_filters"),
    [
        # a dashboard range: ds is bounded by the inferred granularity only;
        # another column's filter keeps its own range
        ([("updated_at", R2)], R, R, [("updated_at", R2)]),
        ([("ds", NF)], R, R, []),
        # no time range: the dropped ds range is carried as the time range
        ([("ds", R2)], None, R2, []),
    ],
)
def test_custom_sql_axis_over_the_main_column_infers_it_once(
    app_context: None,
    filters: list[tuple[str, str]],
    time_range: str | None,
    expected_range: str,
    expected_filters: list[tuple[str, str]],
) -> None:
    """A Custom SQL x-axis reading the main datetime column infers it, as master.

    The inferred granularity bounds ds; no filter on ds is added next to it.
    """
    axis = {"sqlExpression": "DATE(ds)", "label": "x"}
    case = Case(AXES["none"], "none", (None, None, None), "none", False)
    with _patched(case.dataset()):
        query_object = (
            QueryContextFactory()
            .create(
                datasource={"id": 1, "type": "table"},
                queries=[
                    {
                        "columns": [{"columnType": "BASE_AXIS", **axis}],
                        "metrics": [COUNT],
                        "filters": [
                            {"col": col, "op": TR, "val": val} for col, val in filters
                        ],
                        **({"time_range": time_range} if time_range else {}),
                    }
                ],
                form_data={
                    "x_axis": {"expressionType": "SQL", **axis},
                    **(
                        {"extra_form_data": {"time_range": time_range}}
                        if time_range
                        else {}
                    ),
                },
            )
            .queries[0]
        )
    assert query_object.granularity == "ds"
    assert query_object.time_range == expected_range
    assert [
        (flt["col"], flt["val"]) for flt in query_object.filter if flt["op"] == TR
    ] == expected_filters


@pytest.mark.parametrize(
    ("expression", "uri"),
    [
        ("TIMESTAMPDIFF(DAY, created_at, ds)", "sqlite://"),
        ("TIMESTAMPDIFF(DAY, created_at, ds)", "druid://h/druid/v2/sql"),
        ("DATEDIFF(day, created_at, ds)", "mysql://u@h/d"),
        ("DATEDIFF('day', created_at, ds)", "postgresql://u@h/d"),
    ],
)
def test_a_unit_position_column_leaves_the_axis_unread(
    app_context: None, expression: str, uri: str
) -> None:
    """A dataset column the parse reads as a unit, or drops, may be read by the
    database: the x-axis column is a doubt, and the query infers the main
    datetime column and bounds it, as before (#39681)."""
    dataset = SqlaTable(
        id=1,
        table_name="events",
        database=Database(database_name="test", sqlalchemy_uri=uri),
        columns=[
            TableColumn(column_name=name, type="DATETIME", is_dttm=True)
            for name in ("ds", "created_at", "updated_at")
        ],
        main_dttm_col="ds",
    )
    axis = {"expressionType": "SQL", "sqlExpression": expression, "label": "x"}
    with _patched(dataset):
        query_object = (
            QueryContextFactory()
            .create(
                datasource={"id": 1, "type": "table"},
                queries=[
                    {
                        "columns": [{"columnType": "BASE_AXIS", **axis}],
                        "metrics": [COUNT],
                        "filters": [],
                        "time_range": R,
                    }
                ],
                form_data={"x_axis": axis, "extra_form_data": {"time_range": R}},
            )
            .queries[0]
        )
    assert query_object.granularity == "ds"
    assert query_object.from_dttm == datetime(2004, 1, 1)
    assert query_object.to_dttm == datetime(2005, 1, 1)
    assert not [flt for flt in query_object.filter if flt["op"] == TR]


@pytest.mark.parametrize(
    ("expression", "uri"),
    [
        ("TIMESTAMPDIFF(DAY, created_at, timestamp)", "sqlite://"),
        ("DATEDIFF(day, created_at, date)", "mysql://u@h/d"),
        ("DATEDIFF('day', created_at, timestamp)", "elasticsearch+http://h:9200/"),
        ("date_bin('1 day', created_at, timestamp)", "postgresql://u@h/d"),
    ],
)
def test_a_keyword_named_unit_column_leaves_the_axis_unread(
    app_context: None, expression: str, uri: str
) -> None:
    """A datetime column named like a keyword (``timestamp``, ``date``) that the
    parse reads as a unit, or drops, is a doubt: the query infers the main
    datetime column and bounds it, as before (#39681)."""
    dataset = SqlaTable(
        id=1,
        table_name="events",
        database=Database(database_name="test", sqlalchemy_uri=uri),
        columns=[
            TableColumn(column_name=name, type="DATETIME", is_dttm=True)
            for name in ("timestamp", "created_at", "date")
        ],
        main_dttm_col="timestamp",
    )
    axis = {"expressionType": "SQL", "sqlExpression": expression, "label": "x"}
    with _patched(dataset):
        query_object = (
            QueryContextFactory()
            .create(
                datasource={"id": 1, "type": "table"},
                queries=[
                    {
                        "columns": [{"columnType": "BASE_AXIS", **axis}],
                        "metrics": [COUNT],
                        "filters": [],
                        "time_range": R,
                    }
                ],
                form_data={"x_axis": axis, "extra_form_data": {"time_range": R}},
            )
            .queries[0]
        )
    assert query_object.granularity == "timestamp"
    assert query_object.from_dttm == datetime(2004, 1, 1)
    assert not [flt for flt in query_object.filter if flt["op"] == TR]

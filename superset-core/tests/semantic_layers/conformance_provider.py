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

"""Test-only SQLite adapter for the conformance examples; no external service."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime
from typing import Any

import pyarrow as pa
from example_provider import ExampleView
from superset_core.semantic_layers.errors import (
    SemanticQueryErrorCode,
    SemanticQueryRejectedError,
    SemanticResultCompletenessError,
    SemanticResultCompletenessReason,
)
from superset_core.semantic_layers.types import (
    AdhocExpression,
    AggregationType,
    catalog_selection,
    Dimension,
    DimensionSelection,
    Filter,
    FilterExpression,
    Grain,
    Grains,
    Metric,
    Operator,
    OrFilter,
    SemanticQuery,
    SemanticResult,
)
from superset_core.semantic_layers.view import SemanticViewFeature


class Backend:
    """Controlled backend responses and a changing metadata catalog."""

    def __init__(self) -> None:
        self.revision: int = 0
        self.fault: bool = False
        self.completeness: SemanticResultCompletenessReason | None = None
        # The provider's own row ceiling, as a page size or transport cap would be.
        self.cap: int | None = None

    def execute(self, sql: str, parameters: list[object]) -> list[tuple[Any, ...]]:
        """Execute against deliberately unsorted data, including a NULL group."""
        if self.fault:
            raise ConnectionError("test backend unavailable")
        connection: sqlite3.Connection
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute("PRAGMA case_sensitive_like = ON")
            connection.execute(
                "CREATE TABLE records(category TEXT, occurred TEXT, amount INT)"
            )
            connection.executemany(
                "INSERT INTO records VALUES (?, ?, ?)",
                [
                    ("B", "2026-02-04", 8),
                    ("C", "2026-02-07", 6),
                    ("C", "2026-01-04", 4),
                    (None, "2026-01-03", 3),
                    (None, "2026-02-06", 1),
                    ("A", "2026-02-05", 5),
                    ("A", "2026-01-02", 2),
                ],
            )
            return connection.execute(sql, parameters).fetchall()


class QueryView(ExampleView):
    """Exercise SDK results with an isolated, uncached test backend."""

    features: frozenset[SemanticViewFeature] = frozenset(
        {SemanticViewFeature.ROW_OFFSET}
    )
    selection_identity_version: str | None = "example-v1"

    def __init__(self, backend: Backend, token: str | None = None) -> None:
        self.backend: Backend = backend
        self.token: str | None = token
        self.revision: int = backend.revision

    @property
    def metadata_cache_token(self) -> str | None:
        """Echo discovery identity without relabeling older view objects."""
        return self.token

    def get_dimensions(self) -> set[Dimension]:
        """One catalog member advertises month and quarter beside native selection."""
        return {
            Dimension(
                "private-category", "category", pa.string(), verbose_name="Label"
            ),
            Dimension(
                "private-day",
                "occurred",
                pa.date32(),
                grains=frozenset({Grains.MONTH, Grains.QUARTER}),
            ),
            *{
                Dimension(f"private-{revision}", f"revision_{revision}", pa.string())
                for revision in range(self.revision + 1)
            },
        }

    def get_metrics(self) -> set[Metric]:
        """Metric selection names differ from IDs and display labels."""
        return {
            Metric(
                "private-total",
                "total",
                pa.int64(),
                "SUM(amount)",
                verbose_name="Amount",
                aggregation=AggregationType.SUM,
            ),
            Metric(
                "private-count",
                "row_count",
                pa.int64(),
                "COUNT(*)",
                verbose_name="Rows",
                aggregation=AggregationType.COUNT,
            ),
        }

    def get_table(self, query: SemanticQuery) -> SemanticResult:
        """Compile a bounded subset of queries, then execute through the backend."""
        if (not query.dimensions and not query.metrics) or query.group_limit:
            raise SemanticQueryRejectedError(SemanticQueryErrorCode.UNSUPPORTED_QUERY)
        selection: DimensionSelection
        for selection in [*query.dimensions, *_filter_operands(query.filters)]:
            # Filter operands bind too: caller-supplied capabilities grant nothing.
            catalog_selection(selection, self.get_dimensions())
        if any(m not in self.get_metrics() for m in query.metrics):
            raise SemanticQueryRejectedError(SemanticQueryErrorCode.INVALID_QUERY)
        expressions: list[str] = [
            _GRAIN_SQL.get(d.grain, d.name) for d in query.dimensions
        ]
        columns: list[DimensionSelection | Metric] = [*query.dimensions, *query.metrics]
        selections: list[str] = [
            f'{expression} AS "{d.name}"'
            for expression, d in zip(expressions, query.dimensions, strict=False)
        ]
        selections.extend(f'{m.definition} AS "{m.name}"' for m in query.metrics)
        parameters: list[object] = []
        predicates: list[str] = [
            _predicate(f, parameters) for f in query.filters or set()
        ]
        # Expressions come only from the fixed catalog checked above; values are bound.
        sql: str = "SELECT " + ", ".join(selections) + " FROM records"  # noqa: S608
        if predicates:
            sql += " WHERE " + " AND ".join(predicates)
        if expressions:
            sql += " GROUP BY " + ", ".join(expressions)
        if query.order:
            if any(member not in columns for member, _ in query.order):
                raise SemanticQueryRejectedError(SemanticQueryErrorCode.INVALID_QUERY)
            sql += " ORDER BY " + ", ".join(
                f'"{member.name}" {direction.value}'
                for member, direction in query.order
                if not isinstance(member, AdhocExpression)
            )
        cap: int | None = self.backend.cap
        sql += _window(query, cap, parameters)
        rows: list[tuple[Any, ...]] = self.backend.execute(sql, parameters)
        if self.backend.completeness is not None:
            raise SemanticResultCompletenessError(self.backend.completeness)
        if cap is not None and _capped(query, cap) and len(rows) > cap:
            raise SemanticResultCompletenessError("incomplete")
        return _result(columns, rows)

    def get_values(
        self, dimension: DimensionSelection, filters: set[Filter] | None = None
    ) -> SemanticResult:
        """Use the same backend and error boundary for value discovery."""
        return self.get_table(
            SemanticQuery(
                metrics=[],
                dimensions=[dimension],
                filters=set(filters) if filters else None,
            )
        )

    def get_row_count(self, query: SemanticQuery) -> SemanticResult:
        """Count the requested result window in the ``rowcount`` column."""
        rows: int = self.get_table(replace(query, order=None)).results.num_rows
        return SemanticResult(
            requests=[], results=pa.table({"rowcount": pa.array([rows], pa.int64())})
        )


class CumulativeView(QueryView):
    """Adds a running total that only a bounded time range can answer."""

    def get_metrics(self) -> set[Metric]:
        """The base metrics plus one that requires a time range."""
        return {*super().get_metrics(), _RUNNING_TOTAL}

    def get_table(self, query: SemanticQuery) -> SemanticResult:
        """Refuse an unbounded running total before reaching the backend."""
        if _RUNNING_TOTAL in query.metrics and not any(
            isinstance(leaf, Filter)
            and leaf.operator in _RANGES
            and isinstance(leaf.column, DimensionSelection)
            and leaf.column.name == "occurred"
            for leaf in query.filters or set()
        ):
            raise SemanticQueryRejectedError(SemanticQueryErrorCode.TIME_RANGE_REQUIRED)
        return super().get_table(query)


_RUNNING_TOTAL: Metric = Metric(
    "private-running",
    "running_total",
    pa.int64(),
    "SUM(amount)",
    aggregation=AggregationType.OTHER,
)


def _capped(query: SemanticQuery, cap: int | None) -> bool:
    """Whether the backend ceiling, not the requested limit, bounds this query."""
    return cap is not None and (query.limit is None or query.limit > cap)


def _window(query: SemanticQuery, cap: int | None, parameters: list[object]) -> str:
    """Apply the requested window, or the ceiling plus one probe row."""
    if cap is not None and _capped(query, cap):
        # Fetch one row past the ceiling to learn whether it cut the result.
        parameters.extend([cap + 1, query.offset or 0])
        return " LIMIT ? OFFSET ?"
    if query.limit is not None:
        parameters.extend([query.limit, query.offset or 0])
        return " LIMIT ? OFFSET ?"
    return ""


def _predicate(expression: FilterExpression, parameters: list[object]) -> str:
    """Render only the normalized predicates used by this example."""
    if isinstance(expression, OrFilter):
        return (
            "("
            + " OR ".join(
                _predicate(leaf, parameters)
                for leaf in sorted(
                    expression.filters, key=lambda leaf: leaf.operator.value
                )
            )
            + ")"
        )
    if (
        isinstance(expression.column, DimensionSelection)
        and expression.column.name == "occurred"
    ):
        return _occurred_predicate(expression, expression.column, parameters)
    if (
        isinstance(expression.column, DimensionSelection)
        and expression.column.grain is not None
    ):
        raise SemanticQueryRejectedError(SemanticQueryErrorCode.UNSUPPORTED_QUERY)
    if expression.column is None or expression.column.name != "category":
        raise SemanticQueryRejectedError(SemanticQueryErrorCode.INVALID_FILTER)
    return _category_predicate(expression, parameters)


def _filter_operands(
    filters: set[FilterExpression] | None,
) -> list[DimensionSelection]:
    """Return the dimension operands of a predicate set, including OR leaves."""
    operands: list[DimensionSelection] = []
    expression: FilterExpression
    for expression in filters or set():
        leaf: Filter
        for leaf in (
            expression.filters if isinstance(expression, OrFilter) else {expression}
        ):
            if isinstance(leaf.column, DimensionSelection):
                operands.append(leaf.column)
    return operands


_GRAIN_SQL: dict[Grain | None, str] = {
    Grains.MONTH: "substr(occurred, 1, 7) || '-01'",
    Grains.QUARTER: (
        "substr(occurred, 1, 5) || printf('%02d', "
        "(CAST(substr(occurred, 6, 2) AS INTEGER) - 1) / 3 * 3 + 1) || '-01'"
    ),
}


_RANGES: dict[Operator, str] = {
    Operator.GREATER_THAN: ">",
    Operator.GREATER_THAN_OR_EQUAL: ">=",
    Operator.LESS_THAN: "<",
    Operator.LESS_THAN_OR_EQUAL: "<=",
}


# DATE text padded to the instant format, so datetime bounds compare correctly.
_OCCURRED_INSTANT: str = "occurred || 'T00:00:00.000000'"


def _instant(value: date) -> str:
    """Render a date or datetime bound as sortable instant text."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%S.%f")
    return value.isoformat() + "T00:00:00.000000"


def _occurred_predicate(
    expression: Filter, selection: DimensionSelection, parameters: list[object]
) -> str:
    """Compare ranges on the raw day whatever the grain; grained equality by month."""
    if expression.operator in _RANGES and isinstance(expression.value, date):
        parameters.append(_instant(expression.value))
        return f"{_OCCURRED_INSTANT} {_RANGES[expression.operator]} ?"
    if selection.grain == Grains.MONTH and expression.operator in {
        Operator.EQUALS,
        Operator.IN,
    }:
        raw: list[object] = (
            [expression.value]
            if expression.operator == Operator.EQUALS
            else list(expression.value)
            if isinstance(expression.value, (tuple, frozenset))
            else []
        )
        values: list[date] = sorted(value for value in raw if isinstance(value, date))
        if not values or len(values) != len(raw):
            raise SemanticQueryRejectedError(SemanticQueryErrorCode.INVALID_FILTER)
        parameters.extend(_instant(value) for value in values)
        placeholders: str = ", ".join("?" for _ in values)
        return f"substr(occurred, 1, 7) || '-01T00:00:00.000000' IN ({placeholders})"
    raise SemanticQueryRejectedError(SemanticQueryErrorCode.INVALID_FILTER)


def _category_predicate(expression: Filter, parameters: list[object]) -> str:
    """Render category predicates with SQL NULL semantics and bound operands."""
    if expression.operator == Operator.IS_NULL:
        return "category IS NULL"
    if expression.operator == Operator.IS_NOT_NULL:
        return "category IS NOT NULL"
    if expression.operator in {Operator.IN, Operator.NOT_IN}:
        return _membership(expression, parameters)
    if expression.operator == Operator.EQUALS and expression.value is not None:
        parameters.append(expression.value)
        return "category = ?"
    if expression.operator in {
        Operator.NOT_EQUALS,
        Operator.NOT_LIKE,
        Operator.NOT_ILIKE,
    } and isinstance(expression.value, str):
        parameters.append(expression.value)
        if expression.operator == Operator.NOT_ILIKE:
            return "LOWER(category) NOT LIKE LOWER(?)"
        return f"category {expression.operator.value} ?"
    raise SemanticQueryRejectedError(SemanticQueryErrorCode.INVALID_FILTER)


def _membership(expression: Filter, parameters: list[object]) -> str:
    """Render bound membership values, including empty-set constants."""
    if not isinstance(expression.value, frozenset):
        raise SemanticQueryRejectedError(SemanticQueryErrorCode.INVALID_FILTER)
    if not expression.value:
        # Never an empty SQL list, which many dialects reject.
        return "(1 = 0)" if expression.operator == Operator.IN else "(1 = 1)"
    values: list[str] = sorted(
        value for value in expression.value if isinstance(value, str)
    )
    if len(values) != len(expression.value):
        raise SemanticQueryRejectedError(SemanticQueryErrorCode.INVALID_FILTER)
    parameters.extend(values)
    return (
        f"category {expression.operator.value} (" + ", ".join("?" for _ in values) + ")"
    )


def _result(
    columns: list[DimensionSelection | Metric], rows: list[tuple[Any, ...]]
) -> SemanticResult:
    """Preserve SDK member names and types in the backend result."""
    values: dict[str, pa.Array] = {}
    index: int
    member: DimensionSelection | Metric
    for index, member in enumerate(columns):
        data: list[Any] = [row[index] for row in rows]
        if pa.types.is_date32(member.type):
            data = [date.fromisoformat(value) for value in data]
        values[member.name] = pa.array(data, type=member.type)
    return SemanticResult(requests=[], results=pa.table(values))

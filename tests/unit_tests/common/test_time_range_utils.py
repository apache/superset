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
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest import mock

import pytest
from freezegun import freeze_time

from superset.common.utils.time_range_utils import (
    ColumnTypes,
    get_column_identifiers,
    get_column_types,
    get_own_filter_columns,
    get_since_until_from_query_object,
    get_since_until_from_temporal_filter,
    get_since_until_from_time_range,
    get_time_column_filter,
    get_time_offset_range,
    get_time_range_from_filters,
    get_time_scope,
    resolve_axis_column,
    select_time_range_filters,
    TimeScope,
)
from superset.constants import NO_TIME_RANGE
from superset.exceptions import QueryObjectValidationError
from superset.superset_typing import AdhocColumn
from tests.unit_tests.conftest import with_feature_flags


@pytest.mark.parametrize("invalid_value", [None, 42, True, [], ["2001 : 2002"], {}])
def test_time_range_selection_ignores_non_string_values(invalid_value: object) -> None:
    """Malformed temporal values cannot replace a valid range or reach parsing."""
    filters: list[dict[str, object]] = [
        {"col": "dttm", "op": "TEMPORAL_RANGE", "val": invalid_value},
    ]
    assert get_time_range_from_filters(None, filters, ["dttm"]) == NO_TIME_RANGE
    filters.append({"col": "other", "op": "TEMPORAL_RANGE", "val": "2001 : 2002"})
    selected: str = get_time_range_from_filters(None, filters, ["dttm"])
    assert get_since_until_from_time_range(selected) == (
        datetime(2001, 1, 1),
        datetime(2002, 1, 1),
    )


@pytest.mark.parametrize(
    "time_range",
    [
        "a : b",
        "last 0 days",
        "2024-02-01 : 2024-01-01",
        "DATEADD(DATETIME('today'), 7, bogus) : today",
        "DATETRUNC(DATETIME('today'), bogus) : today",
        "LASTDAY(DATETIME('today'), bogus) : today",
        "HOLIDAY('Nonexistent Holiday', DATETIME('today'))",
        "2024-01-02T00:00:00Z : 2024-01-01",
    ],
)
def test_temporal_filter_range_failure_is_a_bad_request(
    app_context: None, time_range: str
) -> None:
    """
    A range that cannot be parsed is a bad request however it fails, whether as
    a marshmallow ``ValidationError`` or as a bare ``ValueError``. Bounds that
    mix an offset-aware and an offset-naive value are ordered by wall clock, so
    a reversed mixed range is rejected like any other reversed range.
    """
    with pytest.raises(QueryObjectValidationError) as excinfo:
        get_since_until_from_temporal_filter(time_range, column="other_ds")

    # The column is named, because the range reaching this helper belongs to a
    # filter the response would otherwise not identify.
    assert "other_ds" in excinfo.value.message


@pytest.mark.parametrize(
    "time_range,expected",
    [
        (
            "2024-01-01T00:00:00Z : 2024-01-02",
            (datetime(2024, 1, 1, tzinfo=timezone.utc), datetime(2024, 1, 2)),
        ),
        (
            "2024-01-01 : 2024-01-02T00:00:00+02:00",
            (
                datetime(2024, 1, 1),
                datetime(2024, 1, 2, tzinfo=timezone(timedelta(hours=2))),
            ),
        ),
    ],
)
def test_temporal_filter_accepts_mixed_naive_and_aware_bounds(
    app_context: None,
    time_range: str,
    expected: tuple[datetime, datetime],
) -> None:
    """
    A range with one offset-aware and one offset-naive bound is usable, and
    each bound keeps the offset it was written with.
    """
    assert get_since_until_from_temporal_filter(time_range, column="ds") == expected


def test_temporal_filter_range_parses_like_the_plain_helper(app_context: None) -> None:
    """A usable range is parsed, and the bounds are the plain helper's."""
    assert get_since_until_from_temporal_filter(
        "2001 : 2002", column="ds"
    ) == get_since_until_from_time_range("2001 : 2002")


def test_time_range_selection_ignores_missing_value() -> None:
    """An omitted temporal value has the same selection semantics as None."""
    assert (
        get_time_range_from_filters(
            None, [{"col": "dttm", "op": "TEMPORAL_RANGE"}], ["dttm"]
        )
        == NO_TIME_RANGE
    )


def test_time_range_selection_ignores_other_columns_for_axis() -> None:
    """A temporal x-axis without its own range does not borrow another column's."""
    axis: AdhocColumn = {
        "columnType": "BASE_AXIS",
        "label": "ds",
        "sqlExpression": "ds",
    }
    filters: list[dict[str, object]] = [
        {"col": "created_at", "op": "TEMPORAL_RANGE", "val": "2000 : 2001"},
    ]
    assert (
        get_time_range_from_filters(None, filters, [axis], "ds", _COLUMNS)
        == NO_TIME_RANGE
    )


def test_time_range_selection_matches_axis_expression() -> None:
    """A filter on the axis expression selects it when none targets the label."""
    axis: AdhocColumn = {
        "columnType": "BASE_AXIS",
        "label": "dttm2",
        "sqlExpression": "dttm",
    }
    filters: list[dict[str, object]] = [
        {"col": "other", "op": "TEMPORAL_RANGE", "val": "2000 : 2001"},
        {"col": "dttm", "op": "TEMPORAL_RANGE", "val": "2001 : 2002"},
    ]
    assert (
        get_time_range_from_filters(
            None, filters, [axis], dict(axis), {"dttm": True, "other": True}
        )
        == "2001 : 2002"
    )


def test_time_range_selection_matches_adhoc_filter_column() -> None:
    """An adhoc column subject is matched by its label or expression."""
    axis: AdhocColumn = {
        "columnType": "BASE_AXIS",
        "label": "ds",
        "sqlExpression": "ds",
    }
    filters: list[dict[str, object]] = [
        {"col": "other", "op": "TEMPORAL_RANGE", "val": "2000 : 2001"},
        {
            "col": {"label": "ds", "sqlExpression": "ds"},
            "op": "TEMPORAL_RANGE",
            "val": "2001 : 2002",
        },
    ]
    assert (
        get_time_range_from_filters(None, filters, [axis], "ds", _COLUMNS)
        == "2001 : 2002"
    )


def test_time_range_selection_matches_the_column_a_custom_sql_axis_reads() -> None:
    """A Custom SQL x-axis takes the range on the datetime column it reads."""
    axis: AdhocColumn = {
        "columnType": "BASE_AXIS",
        "label": "day",
        "sqlExpression": 'DATE("created_at")',
    }
    filters: list[dict[str, object]] = [
        {"col": "ds", "op": "TEMPORAL_RANGE", "val": "2000 : 2001"},
        {"col": "created_at", "op": "TEMPORAL_RANGE", "val": "2001 : 2002"},
    ]
    x_axis = {"label": "day", "sqlExpression": 'DATE("created_at")'}
    assert (
        get_time_range_from_filters(None, filters, [axis], x_axis, _COLUMNS)
        == "2001 : 2002"
    )
    assert (
        get_time_range_from_filters(None, filters[:1], [axis], x_axis, _COLUMNS)
        == NO_TIME_RANGE
    )


def test__get_since_until_from_time_range():
    assert get_since_until_from_time_range(time_range="2001 : 2002") == (
        datetime(2001, 1, 1),
        datetime(2002, 1, 1),
    )
    assert get_since_until_from_time_range(
        time_range="2001 : 2002", time_shift="8 hours ago"
    ) == (
        datetime(2000, 12, 31, 16, 0, 0),
        datetime(2001, 12, 31, 16, 0, 0),
    )
    with mock.patch(
        "superset.utils.date_parser.EvalDateTruncFunc.eval",
        return_value=datetime(2000, 1, 1, 0, 0, 0),
    ):
        assert (
            get_since_until_from_time_range(
                time_range="Last year",
                extras={
                    "relative_end": "2100",
                },
            )
        )[1] == datetime(2100, 1, 1, 0, 0)
    with mock.patch(
        "superset.utils.date_parser.EvalDateTruncFunc.eval",
        return_value=datetime(2000, 1, 1, 0, 0, 0),
    ):
        assert (
            get_since_until_from_time_range(
                time_range="Next year",
                extras={
                    "relative_start": "2000",
                },
            )
        )[0] == datetime(2000, 1, 1, 0, 0)


@pytest.mark.query_object(
    {
        "time_range": "2001 : 2002",
        "time_shift": "8 hours ago",
    }
)
def test__since_until_from_time_range(dummy_query_object):
    assert get_since_until_from_query_object(dummy_query_object) == (
        datetime(2000, 12, 31, 16, 0, 0),
        datetime(2001, 12, 31, 16, 0, 0),
    )


@pytest.mark.query_object(
    {
        "filters": [{"col": "dttm", "op": "TEMPORAL_RANGE", "val": "2001 : 2002"}],
        "columns": [
            {
                "columnType": "BASE_AXIS",
                "label": "dttm",
                "sqlExpression": "dttm",
            }
        ],
    }
)
def test__since_until_from_adhoc_filters(dummy_query_object):
    assert get_since_until_from_query_object(dummy_query_object) == (
        datetime(2001, 1, 1, 0, 0, 0),
        datetime(2002, 1, 1, 0, 0, 0),
    )


def test_axis_column_reader_uses_no_regular_expression() -> None:
    """A client-supplied axis is parsed with sqlglot, so no pattern can backtrack."""
    from superset.common.utils import time_range_utils

    assert not [
        name
        for name, value in vars(time_range_utils).items()
        if isinstance(value, re.Pattern)
    ]


def _sql(expression: str) -> dict[str, str]:
    return {"label": "x", "sqlExpression": expression}


def _base(label: str, expression: str | None = None) -> dict[str, str]:
    return {
        "columnType": "BASE_AXIS",
        "label": label,
        "sqlExpression": expression or label,
    }


_COLUMNS: dict[str, bool] = {
    "ds": True,
    "created_at": True,
    "updated_at": True,
    "country": False,
}


@pytest.mark.parametrize(
    ("axis", "columns", "expected"),
    [
        ("created_at", _COLUMNS, "created_at"),
        ("country", _COLUMNS, None),
        ("missing", _COLUMNS, None),
        (_sql("created_at"), _COLUMNS, "created_at"),
        (_sql("DATE(created_at)"), _COLUMNS, "created_at"),
        (_sql('DATE("created_at")'), _COLUMNS, "created_at"),
        (_sql("`created_at` + 1"), _COLUMNS, "created_at"),
        # P1b: unquoted names match the dataset's columns ignoring case
        (
            _sql("date(created_at)"),
            {"DS": True, "CREATED_AT": True},
            "CREATED_AT",
        ),
        # string literals are not column names
        (
            _sql("COALESCE(created_at, 'ds')"),
            _COLUMNS,
            "created_at",
        ),
        (
            _sql("DATE_TRUNC('month', created_at)"),
            {**_COLUMNS, "month": True},
            "created_at",
        ),
        (_sql("value / 10"), _COLUMNS, None),
        (_sql("COALESCE(created_at, ds)"), _COLUMNS, None),
        # any doubt is no axis column
        (_sql("DATE(created_at) {{ '' }}"), _COLUMNS, None),
        (_sql("{% if 1 %}created_at{% endif %}"), _COLUMNS, None),
        (_sql("DATE(created_at) -- day"), _COLUMNS, None),
        (_sql("DATE(created_at /* day */)"), _COLUMNS, None),
        (_sql("DATE('x, created_at)"), _COLUMNS, None),
        (_sql('DATE("CreatedAt")'), _COLUMNS, None),
        (
            _sql("date(created_at)"),
            {"created_at": True, "CREATED_AT": True},
            None,
        ),
        # the parser tells a function from a column of the same name
        (
            _sql("date(created_at)"),
            {"created_at": True, "date": True},
            "created_at",
        ),
        # unparsable, or not a single expression
        (_sql("DATE(created_at"), _COLUMNS, None),
        (_sql("created_at FROM t"), _COLUMNS, None),
        ({"sqlExpression": "created_at"}, _COLUMNS, None),
        (None, _COLUMNS, None),
    ],
)  # fmt: skip
def test_resolve_axis_column(
    axis: object, columns: dict[str, bool], expected: str | None
) -> None:
    """The x-axis datetime column is found only when there is no doubt."""
    assert resolve_axis_column(axis, columns) == expected


@pytest.mark.parametrize(
    ("engine", "expected"),
    [
        # a double-quoted name is a column on Postgres and ANSI SQL...
        ("postgresql", "created_at"),
        ("snowflake", "created_at"),
        # ...and a string on MySQL and BigQuery
        ("mysql", None),
        ("bigquery", None),
    ],
)
def test_resolve_axis_column_reads_quotes_in_the_database_dialect(
    engine: str, expected: str | None
) -> None:
    """A Custom SQL x-axis is read with its database's SQL dialect."""
    columns = ColumnTypes({"created_at": True, "status": False}, engine)
    assert (
        resolve_axis_column(_sql('IF(status = "created_at", 1, 0)'), columns)
        == expected
    )


def test_resolve_axis_column_reads_brackets_on_sql_server() -> None:
    """A bracket-quoted name is a column where the dialect quotes with brackets."""
    columns = ColumnTypes({"shipped at": True}, "mssql")
    assert resolve_axis_column(_sql("[shipped at]"), columns) == "shipped at"


def test_column_types_carry_the_database_engine() -> None:
    """The column types of a SQL dataset name the engine its SQL is read with."""
    from types import SimpleNamespace

    dataset = SimpleNamespace(
        columns=[SimpleNamespace(column_name="ds", is_dttm=True)],
        database=SimpleNamespace(db_engine_spec=SimpleNamespace(engine="mysql")),
    )
    assert get_column_types(dataset).engine == "mysql"
    assert get_column_types(SimpleNamespace(columns=[])).engine is None
    assert get_column_types(mock.MagicMock(columns=[])).engine is None


def test_an_overlong_axis_expression_is_not_parsed() -> None:
    """A Custom SQL x-axis past the length limit is a doubt, without parsing it."""
    with mock.patch(
        "superset.sql.parse.SQLStatement.get_expression_column_references"
    ) as references:
        assert resolve_axis_column(_sql("created_at" + " " * 10_000), _COLUMNS) is None
    references.assert_not_called()


def test_column_identifiers_accept_only_names_and_adhoc_columns() -> None:
    """A filter column is a name or an adhoc column, anything else names nothing."""
    assert get_column_identifiers("ds") == ("ds",)
    assert get_column_identifiers(_sql("ds")) == ("x", "ds")
    assert get_column_identifiers({"label": "x"}) == ()
    assert get_column_identifiers(1) == ()


def test_column_types_map_names_to_datetime_flags() -> None:
    """Columns of a model or of a serialized datasource map to their datetime flag."""
    from types import SimpleNamespace

    model = SimpleNamespace(
        columns=[
            SimpleNamespace(column_name="ds", is_dttm=True),
            SimpleNamespace(column_name="country", is_dttm=False),
        ]
    )
    assert get_column_types(model) == {"ds": True, "country": False}
    assert get_column_types(
        SimpleNamespace(columns=[{"column_name": "ds", "is_dttm": True}])
    ) == {"ds": True}
    assert get_column_types(None) == {}


_FILTERS: list[dict[str, object]] = [
    {"col": "ds", "op": "TEMPORAL_RANGE", "val": "2000 : 2001"},
    {"col": "created_at", "op": "TEMPORAL_RANGE", "val": "2001 : 2002"},
]


@pytest.mark.parametrize(
    ("columns", "x_axis", "declined", "expected"),
    [
        # no x-axis: the first range (master)
        (["country"], None, None, "2000 : 2001"),
        # a temporal x-axis takes its own range, else none
        ([_base("created_at")],
         "created_at", None, "2001 : 2002"),
        ([_base("updated_at")],
         "updated_at", None, NO_TIME_RANGE),
        # a declined, doubtful or two-column axis, or a table groupby: master
        ([_base("updated_at")],
         "updated_at", "updated_at", "2000 : 2001"),
        ([_base("x", "COALESCE(created_at, ds)")],
         _sql("COALESCE(created_at, ds)"), None, "2000 : 2001"),
        ([_base("created_at")],
         None, None, "2001 : 2002"),
        ([_base("updated_at")],
         None, None, "2000 : 2001"),
    ],
)  # fmt: skip
def test_time_range_selection_without_a_range(
    columns: list[Any], x_axis: object, declined: str | None, expected: str
) -> None:
    """Without a time range, a known x-axis column takes only its own range."""
    assert (
        get_time_range_from_filters(
            None,
            _FILTERS,
            columns,
            x_axis,
            _COLUMNS,
            declined,
        )
        == expected
    )


def _scope(
    x_axis: object = None,
    declined: str | None = None,
    time_column: str | None = None,
    always: bool = False,
    cross: tuple[str, ...] = (),
) -> TimeScope:
    return get_time_scope(x_axis, declined, time_column, _COLUMNS, "ds", always, cross)


@pytest.mark.parametrize(
    ("scope", "columns"),
    [
        (_scope(), None),
        (_scope("country"), None),
        (_scope("created_at", declined="created_at"), None),
        (_scope(_sql("COALESCE(created_at, ds)")), None),
        (_scope("created_at"), {"created_at", "ds"}),
        (
            _scope(_sql("DATE(created_at)")),
            {"x", "DATE(created_at)", "created_at", "ds"},
        ),
        (_scope("country", time_column="updated_at"), {"country", "updated_at", "ds"}),
        (
            _scope("created_at", cross=("updated_at",)),
            {"created_at", "ds", "updated_at"},
        ),
    ],
)  # fmt: skip
def test_time_scope_columns(scope: TimeScope, columns: set[str] | None) -> None:
    """A chart's time columns are known only with a Time Column or axis column."""
    assert scope.columns == (None if columns is None else frozenset(columns))


@pytest.mark.parametrize(
    ("scope", "time_range", "targets", "inserts"),
    [
        # unknown scope: every range, nothing added
        (_scope(), "Last year", [0, 1, 2], []),
        # the x-axis and main columns take it; a missing axis filter is added
        (_scope("created_at"), "Last year", [0], ["created_at"]),
        (_scope("ds"), "Last year", [0], []),
        (_scope("updated_at"), "Last year", [0, 2], []),
        # always-filter datasets add the main column as well
        (_scope("created_at", always=True), "Last year", [0], ["created_at"]),
        # a Time Column bounds by granularity: nothing is added
        (_scope("created_at", time_column="created_at"), "Last year", [0], []),
        # a 'No filter' range adds nothing
        (_scope("created_at"), "No filter", [0], []),
    ],
)
def test_select_time_range_filters(
    scope: TimeScope, time_range: str, targets: list[int], inserts: list[str]
) -> None:
    """Targets are chosen by column identity, never by the filters' values."""
    identifiers = [("ds",), ("country",), ("updated_at",)]
    assert select_time_range_filters(identifiers, scope, time_range) == (
        targets,
        inserts,
    )


def test_always_filter_adds_the_main_column_without_a_filter_on_it() -> None:
    """On always-filter datasets the main column gets a filter it lacks."""
    assert select_time_range_filters(
        [("updated_at",)], _scope("created_at", always=True), "Last year"
    ) == ([], ["created_at", "ds"])


_WITH_FUNCTION_NAMES: dict[str, bool] = {
    **_COLUMNS,
    "date": True,
    "timestamp": True,
    "year": True,
    "time": True,
}


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        # a function or type name that is also a column name is a doubt
        ("DATE(country)", None),
        ("CAST(value AS date)", None),
        ("CAST(value AS timestamp)", None),
        ("EXTRACT(year FROM country)", None),
        ("TIME(value)", None),
        # function and type names are not read as columns
        ("date(created_at)", "created_at"),
        ("DATE(created_at)", "created_at"),
        ("CAST(created_at AS DATETIME)", "created_at"),
        ("EXTRACT(MONTH FROM created_at)", "created_at"),
        ("created_at + 1", "created_at"),
        ("created_at + INTERVAL 1.5 HOUR", "created_at"),
        ("DATE_TRUNC('month', created_at)", "created_at"),
    ],
)
def test_resolve_axis_column_reads_names_only_in_column_positions(
    expression: str, expected: str | None
) -> None:
    """Function, type and keyword names are not columns; unreadable text is doubt."""
    assert resolve_axis_column(_sql(expression), _WITH_FUNCTION_NAMES) == expected
    assert resolve_axis_column(_sql(expression), _COLUMNS) == expected


def test_time_range_selection_without_axis_information() -> None:
    """Without the chart's x-axis, master's rule: the axis label's range, else first.

    Ported from test_process_time_range, whose helper was removed.
    """
    assert get_time_range_from_filters(None, None, None) == NO_TIME_RANGE
    filters = [
        {"col": "dttm", "op": "TEMPORAL_RANGE", "val": "2001 : 2002"},
        {"col": "dttm2", "op": "TEMPORAL_RANGE", "val": "2002 : 2003"},
    ]
    assert get_time_range_from_filters(None, filters, None) == "2001 : 2002"
    axis: AdhocColumn = {
        "columnType": "BASE_AXIS",
        "label": "dttm2",
        "sqlExpression": "dttm",
    }
    assert get_time_range_from_filters(None, filters, [axis]) == "2002 : 2003"


@pytest.mark.parametrize(
    ("expression", "keyword_column", "engine"),
    [
        ("DATE_ADD(value, INTERVAL 1 DAY)", "day", "mysql"),
        ("DATE_TRUNC(PARSE_DATE('%Y', country), MONTH)", "month", "bigquery"),
        ("TIMESTAMP '2020-01-01'", "timestamp", "postgresql"),
        ("value AT TIME ZONE 'UTC'", "time", "postgresql"),
        ("value > DATE '2020-01-01'", "date", "postgresql"),
    ],
)
def test_resolve_axis_column_does_not_read_keywords_as_columns(
    expression: str, keyword_column: str, engine: str
) -> None:
    """A date-part, type or literal keyword is not read as a column of its name,
    but a database may read it as one, so a datetime column of that name is a
    doubt."""
    columns = ColumnTypes({**_COLUMNS, keyword_column: True}, engine)
    assert resolve_axis_column(_sql(expression), columns) is None
    composite = _sql(f"{expression} + created_at")
    assert resolve_axis_column(composite, columns) is None
    assert resolve_axis_column(composite, ColumnTypes(_COLUMNS, engine)) == (
        "created_at"
    )


# Words in a position no database reads as a column: a cast type, and a
# keyword followed by ``(``.
_NEVER_A_COLUMN: frozenset[str] = frozenset({"int", "varchar", "timestamptz", "in"})


def test_a_date_part_reads_as_a_column_where_the_dialect_says_so() -> None:
    """Postgres's ``DATE_TRUNC`` takes the part as text, so a bare name is a column."""
    expression = _sql("DATE_TRUNC(PARSE_DATE('%Y', country), MONTH)")
    columns = {**_COLUMNS, "month": True}
    assert resolve_axis_column(expression, ColumnTypes(columns, "bigquery")) is None
    assert resolve_axis_column(expression, ColumnTypes(columns, "postgresql")) == (
        "month"
    )


_CASE = "CASE WHEN status = 'a' THEN 'x' ELSE 'y' END"
_NULLS = "ROW_NUMBER() OVER (ORDER BY status {} NULLS {})"


@pytest.mark.parametrize(
    ("expression", "keyword_column"),
    [
        # conditional expressions
        (_CASE, "case"),
        (_CASE, "when"),
        (_CASE, "then"),
        (_CASE, "else"),
        (_CASE, "end"),
        # ordering and window frames
        (_NULLS.format("ASC", "FIRST"), "first"),
        (_NULLS.format("ASC", "LAST"), "last"),
        (_NULLS.format("ASC", "LAST"), "nulls"),
        (_NULLS.format("ASC", "FIRST"), "asc"),
        (_NULLS.format("DESC", "FIRST"), "desc"),
        ("SUM(1) OVER (ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)", "current"),
        ("SUM(1) OVER (ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)", "rows"),
        # predicates
        ("status = 'a' AND status <> 'b'", "and"),
        ("status = 'a' OR status = 'b'", "or"),
        ("NOT status = 'a'", "not"),
        ("status IN ('a', 'b')", "in"),
        ("status IS NULL", "is"),
        ("status IS NULL", "null"),
        ("status BETWEEN 'a' AND 'b'", "between"),
        ("status LIKE 'a%'", "like"),
        # interval units and type names
        ("status + INTERVAL 1 HOUR", "hour"),
        ("status + INTERVAL '1' QUARTER", "quarter"),
        ("status::int", "int"),
        ("status::varchar", "varchar"),
        ("status::timestamptz", "timestamptz"),
    ],
)
def test_resolve_axis_column_does_not_read_sql_keywords_as_columns(
    expression: str, keyword_column: str
) -> None:
    """A SQL keyword is not read as a datetime column of its name, but makes a
    datetime column of that name a doubt, unless it is a cast type or a keyword
    followed by ``(``."""
    columns = ColumnTypes(
        {**_COLUMNS, "status": False, keyword_column: True}, "postgresql"
    )
    assert resolve_axis_column(_sql(expression), columns) is None
    composite = _sql(f"CASE WHEN ({expression}) IS NOT NULL THEN created_at END")
    assert resolve_axis_column(composite, columns) == (
        "created_at" if keyword_column in _NEVER_A_COLUMN else None
    )
    assert resolve_axis_column(
        composite, ColumnTypes({**_COLUMNS, "status": False}, "postgresql")
    ) == ("created_at")


@pytest.mark.parametrize(
    ("unquoted", "quoted"),
    [
        ("DATE_TRUNC('day', date)", "DATE_TRUNC('day', \"date\")"),
        ("DATE_TRUNC('day', month)", "DATE_TRUNC('day', `month`)"),
        ("time + INTERVAL '1' HOUR", "[time] + INTERVAL '1' HOUR"),
    ],
)
def test_a_keyword_named_column_is_read_where_the_parser_reads_a_column(
    unquoted: str, quoted: str
) -> None:
    """A datetime column named like a keyword is read, quoted or not, in a
    position where the dialect reads a column."""
    keyword: str = next(name for name in ("date", "month", "time") if name in quoted)
    columns = {"country": False, keyword: True}
    assert resolve_axis_column(_sql(unquoted), columns) == keyword
    assert resolve_axis_column(_sql(quoted), columns) == keyword


_CROSS_DS = {"filters": [{"col": "ds", "op": "TEMPORAL_RANGE", "val": "2004 : 2005"}]}


@pytest.mark.parametrize(
    ("filters", "extra_form_data", "expected"),
    [
        # a cross-filter appended as extra is not the chart's own filter
        ([("updated_at", False), ("ds", True)], _CROSS_DS, {"updated_at"}),
        # a saved filter on the cross-filtered column is
        ([("ds", False), ("ds", True)], _CROSS_DS, {"ds"}),
        # rebuilt: the rewrite marked the saved filter extra, one is still own
        ([("ds", True), ("ds", True)], _CROSS_DS, {"ds"}),
        # an appended adhoc filter is not own either
        (
            [("ds", True)],
            {
                "adhoc_filters": [
                    {
                        "expressionType": "SIMPLE",
                        "operator": "TEMPORAL_RANGE",
                        "subject": "ds",
                    }
                ]
            },
            set(),
        ),
        # an extra filter the dashboard did not append counts (none to subtract)
        ([("ds", True)], None, {"ds"}),
    ],
)
def test_own_filter_columns_exclude_what_the_dashboard_appends(
    filters: list[tuple[str, bool]], extra_form_data: object, expected: set[str]
) -> None:
    """Only the chart's own temporal filters answer its declined x-axis."""
    assert get_own_filter_columns(filters, extra_form_data) == expected


def _explore_dataset() -> object:
    from types import SimpleNamespace

    return SimpleNamespace(
        columns=[
            SimpleNamespace(column_name=name, is_dttm=name != "country")
            for name in ("ds", "created_at", "updated_at", "country")
        ],
        main_dttm_col="ds",
        always_filter_main_dttm=False,
    )


def _adhoc_time_filter(subject: str) -> dict[str, str]:
    return {
        "clause": "WHERE",
        "expressionType": "SIMPLE",
        "operator": "TEMPORAL_RANGE",
        "subject": subject,
        "comparator": "No filter",
    }


@pytest.mark.parametrize(
    ("form_data", "expected"),
    [
        # a physical temporal x-axis: known
        (
            {"x_axis": "created_at"},
            {
                "known": True,
                "columns": ["created_at", "ds"],
                "time_column": None,
                "axis_time_column": "created_at",
            },
        ),
        # a Custom SQL x-axis the backend cannot read: unknown (master)
        (
            {"x_axis": _sql("UPPER(country)")},
            {
                "known": False,
                "columns": ["x", "UPPER(country)", "ds"],
                "time_column": None,
                "axis_time_column": None,
            },
        ),
        # a readable Custom SQL x-axis: known, on the column it reads
        (
            {"x_axis": _sql("DATE(created_at)")},
            {
                "known": True,
                "columns": ["x", "DATE(created_at)", "created_at", "ds"],
                "time_column": None,
                "axis_time_column": None,
            },
        ),
        # a declined x-axis without its filter: unknown; with it: known
        (
            {"x_axis": "created_at", "x_axis_time_filter_declined": "created_at"},
            {
                "known": False,
                "columns": ["created_at", "ds"],
                "time_column": None,
                "axis_time_column": "created_at",
            },
        ),
        (
            {
                "x_axis": "created_at",
                "x_axis_time_filter_declined": "created_at",
                "adhoc_filters": [_adhoc_time_filter("created_at")],
            },
            {
                "known": True,
                "columns": ["created_at", "ds"],
                "time_column": None,
                "axis_time_column": "created_at",
            },
        ),
        # a dashboard's extra filter on the declined x-axis is not its own
        (
            {
                "x_axis": "created_at",
                "x_axis_time_filter_declined": "created_at",
                "adhoc_filters": [
                    {**_adhoc_time_filter("created_at"), "isExtra": True}
                ],
            },
            {
                "known": False,
                "columns": ["created_at", "ds"],
                "time_column": None,
                "axis_time_column": "created_at",
            },
        ),
        # an MCP generated chart binds its time filter to a declared column
        (
            {"x_axis": "country", "_mcp_dashboard_time_filter_subject": "updated_at"},
            {
                "known": True,
                "columns": ["country", "ds"],
                "time_column": "updated_at",
                "axis_time_column": None,
            },
        ),
        # a chart's own Time Column
        (
            {"granularity_sqla": "updated_at"},
            {
                "known": True,
                "columns": ["ds"],
                "time_column": "updated_at",
                "axis_time_column": None,
            },
        ),
    ],
)
def test_explore_time_scope(
    form_data: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Explore gets the chart's own time scope, as the query context factory sees it."""
    from superset.common.utils.time_range_utils import get_explore_time_scope

    assert get_explore_time_scope(form_data, _explore_dataset()) == expected


def test_explore_time_scope_of_a_mixed_timeseries_query_b() -> None:
    """Query B of a Mixed Timeseries chart has its own scope, from its own filters.

    Query A declined its x-axis filter and has none of its own, so its time
    columns are unknown; query B filters the x-axis, so its are known.
    """
    from superset.common.utils.time_range_utils import get_explore_time_scope

    form_data: dict[str, Any] = {
        "viz_type": "mixed_timeseries",
        "x_axis": "created_at",
        "x_axis_time_filter_declined": "created_at",
        "adhoc_filters": [],
        "adhoc_filters_b": [_adhoc_time_filter("created_at")],
    }
    scope = get_explore_time_scope(form_data, _explore_dataset())
    assert scope["known"] is False
    assert scope["secondary"] == {
        "known": True,
        "columns": ["created_at", "ds"],
        "time_column": None,
        "axis_time_column": "created_at",
    }
    assert "secondary" not in get_explore_time_scope(
        {**form_data, "viz_type": "echarts_timeseries_line"}, _explore_dataset()
    )


@pytest.mark.parametrize(
    ("expression", "engine"),
    [
        # sqlglot reads the last argument as a unit (an ``exp.Var``)
        ("TIMESTAMPDIFF(DAY, created_at, ds)", "sqlite"),
        ("TIMESTAMPDIFF(DAY, created_at, ds)", "druid"),
        ("TIMESTAMPDIFF(DAY, created_at, ds)", "postgresql"),
        ("TIMESTAMPDIFF(DAY, created_at, ds)", None),
        ("DATEDIFF(day, created_at, ds)", "sqlite"),
        ("DATEDIFF('day', created_at, ds)", "druid"),
        # MySQL's DATEDIFF takes two arguments: sqlglot drops the third
        ("DATEDIFF(day, created_at, ds)", "mysql"),
    ],
)
def test_a_column_the_parse_does_not_read_as_one_is_a_doubt(
    expression: str, engine: str | None
) -> None:
    """A dataset column named in the text but not read as a column by the parse
    (a unit position, a dropped argument) makes the columns read uncertain."""
    columns = ColumnTypes(_COLUMNS, engine)
    assert resolve_axis_column(_sql(expression), columns) is None


def test_a_unit_named_like_a_datetime_column_is_a_doubt() -> None:
    """``DATE_TRUNC(month, ...)`` on a dataset with a datetime ``month`` column
    may read that column: a doubt."""
    columns = ColumnTypes({**_COLUMNS, "month": True}, "postgresql")
    assert resolve_axis_column(_sql("DATE_TRUNC(month, created_at)"), columns) is None
    assert resolve_axis_column(_sql("DATE_TRUNC(month, created_at)"), _COLUMNS) == (
        "created_at"
    )


@pytest.mark.parametrize(
    ("expression", "engine"),
    [
        ("created_at # updated_at", "mysql"),
        ("created_at # updated_at", "bigquery"),
        ("created_at {# updated_at #}", "postgresql"),
        ("created_at /* updated_at */", "postgresql"),
    ],
)
def test_comments_are_a_doubt(expression: str, engine: str) -> None:
    """A comment, in any form the dialect or Jinja has, makes the columns read
    uncertain."""
    assert resolve_axis_column(_sql(expression), ColumnTypes(_COLUMNS, engine)) is None


def test_a_qualified_column_is_read_only_on_the_dataset_table() -> None:
    """``payload.created_at`` may be a field of a struct column, not the
    dataset's ``created_at``: only the dataset's own table qualifies it."""
    columns = ColumnTypes(_COLUMNS, "postgresql", frozenset({"events"}))
    assert resolve_axis_column(_sql("DATE(payload.created_at)"), columns) is None
    assert resolve_axis_column(_sql("DATE(events.created_at)"), columns) == (
        "created_at"
    )
    assert (
        resolve_axis_column(
            _sql("DATE(events.created_at)"), ColumnTypes(_COLUMNS, "postgresql")
        )
        is None
    )


def test_column_types_carry_the_table_a_column_may_be_qualified_by() -> None:
    """A physical dataset's table name qualifies its columns; a virtual one's
    query is aliased."""
    from types import SimpleNamespace

    from superset.models.helpers import VIRTUAL_TABLE_ALIAS

    columns = [SimpleNamespace(column_name="ds", is_dttm=True)]
    assert get_column_types(
        SimpleNamespace(columns=columns, table_name="events", sql=None)
    ).qualifiers == frozenset({"events"})
    assert get_column_types(
        SimpleNamespace(columns=columns, table_name="events", sql="SELECT 1")
    ).qualifiers == frozenset({VIRTUAL_TABLE_ALIAS})
    assert get_column_types(SimpleNamespace(columns=columns)).qualifiers == frozenset()


_KEYWORD_COLUMNS: dict[str, bool] = {
    "timestamp": True,
    "created_at": True,
    "date": True,
    "country": False,
}


@pytest.mark.parametrize(
    ("expression", "engine"),
    [
        ("TIMESTAMPDIFF(DAY, created_at, timestamp)", "sqlite"),
        ("TIMESTAMPDIFF(DAY, created_at, timestamp)", "postgresql"),
        ("DATEDIFF(day, created_at, date)", "mysql"),
        ("DATEDIFF(day, created_at, date)", "druid"),
        ("DATEDIFF('day', created_at, timestamp)", None),
        ("date_bin('1 day', created_at, timestamp)", "postgresql"),
    ],
)
def test_a_keyword_named_column_the_parse_does_not_read_is_a_doubt(
    expression: str, engine: str | None
) -> None:
    """A datetime column named like a keyword (``timestamp``, ``date``) that the
    parse reads as a unit or drops may be read by the database: a doubt."""
    columns = ColumnTypes(_KEYWORD_COLUMNS, engine)
    assert resolve_axis_column(_sql(expression), columns) is None


@pytest.mark.parametrize(
    ("expression", "engine"),
    [
        ("date(created_at)", "postgresql"),
        ("YEAR(created_at)", "mysql"),
        ("CAST(created_at AS timestamp)", "postgresql"),
        ("CAST(created_at AS date)", "mysql"),
        ("created_at::timestamp", "postgresql"),
    ],
)
def test_a_function_or_cast_type_named_like_a_column_is_no_doubt(
    expression: str, engine: str
) -> None:
    """A function name or a cast type is not a column, even when a datetime
    column has its name."""
    columns = ColumnTypes({**_KEYWORD_COLUMNS, "year": True}, engine)
    assert resolve_axis_column(_sql(expression), columns) == "created_at"
    assert resolve_axis_column(_sql(expression), ColumnTypes(_COLUMNS, engine)) == (
        "created_at"
    )


@pytest.mark.parametrize(
    ("expression", "engine"),
    [
        ("EXTRACT(year FROM created_at)", "postgresql"),
        ("YEAR(created_at)", "mysql"),
        ("DATE_ADD(created_at, INTERVAL 1 DAY)", "mysql"),
        ("created_at + INTERVAL 1 DAY", "postgresql"),
        ("TIMESTAMP_TRUNC(created_at, DAY)", "bigquery"),
        ("DATE_TRUNC(month, created_at)", "postgresql"),
    ],
)
def test_a_non_datetime_column_named_like_a_unit_is_no_doubt(
    expression: str, engine: str
) -> None:
    """A column the parse may hide cannot add a second datetime column when it
    is not one: only datetime columns among the hidden names are a doubt."""
    columns = ColumnTypes(
        {**_COLUMNS, "year": False, "month": False, "day": False}, engine
    )
    assert resolve_axis_column(_sql(expression), columns) == "created_at"


# Expected values come from the maths processing_time_offsets ran before it
# moved to get_time_offset_range.
@pytest.mark.parametrize(
    "offset,since,until,expected",
    [
        (
            "1 year ago",
            datetime(2026, 7, 18),
            datetime(2026, 10, 16),
            (datetime(2025, 7, 18), datetime(2025, 10, 16)),
        ),
        (
            "1 month ago",
            datetime(2026, 7, 18),
            datetime(2026, 10, 16),
            (datetime(2026, 6, 18), datetime(2026, 9, 16)),
        ),
        (
            "52 weeks ago",
            datetime(2026, 7, 18),
            datetime(2026, 10, 16),
            (datetime(2025, 7, 19), datetime(2025, 10, 17)),
        ),
        (
            "28 days ago",
            datetime(2026, 7, 18),
            datetime(2026, 10, 16),
            (datetime(2026, 6, 20), datetime(2026, 9, 18)),
        ),
        (
            "inherit",
            datetime(2026, 7, 18),
            datetime(2026, 10, 16),
            (datetime(2026, 4, 19), datetime(2026, 7, 18)),
        ),
        (
            "2026-01-01",
            datetime(2026, 7, 18),
            datetime(2026, 10, 16),
            (datetime(2026, 1, 1), datetime(2026, 4, 1)),
        ),
        (
            "2025-01-01 : 2025-03-31",
            datetime(2026, 7, 18),
            datetime(2026, 10, 16),
            (datetime(2025, 1, 1), datetime(2025, 3, 31)),
        ),
        (
            "1 month ago",
            datetime(2026, 3, 31),
            datetime(2026, 5, 31),
            (datetime(2026, 2, 28), datetime(2026, 4, 30)),
        ),
        (
            "1 year ago",
            datetime(2024, 2, 29),
            datetime(2024, 3, 31),
            (datetime(2023, 2, 28), datetime(2023, 3, 31)),
        ),
        (
            "1 year ago",
            datetime(2025, 2, 28, 6),
            datetime(2028, 2, 29, 23, 59),
            (datetime(2024, 2, 28, 6), datetime(2027, 2, 28, 23, 59)),
        ),
    ],
)
@with_feature_flags(DATE_RANGE_TIMESHIFTS_ENABLED=True)
def test_get_time_offset_range(
    offset: str,
    since: datetime,
    until: datetime,
    expected: tuple[datetime, datetime],
) -> None:
    with freeze_time("2026-10-16 14:30"):
        assert get_time_offset_range(offset, since, until) == expected


@with_feature_flags(DATE_RANGE_TIMESHIFTS_ENABLED=False)
def test_get_time_offset_range_date_range_needs_the_flag() -> None:
    with pytest.raises(
        QueryObjectValidationError, match="Date range timeshifts are not enabled"
    ):
        get_time_offset_range(
            "2025-01-01 : 2025-03-31", datetime(2026, 7, 18), datetime(2026, 10, 16)
        )


@with_feature_flags(DATE_RANGE_TIMESHIFTS_ENABLED=True)
def test_get_time_offset_range_rejects_a_reversed_date_range() -> None:
    with pytest.raises(
        QueryObjectValidationError, match="From date cannot be larger than to date"
    ):
        get_time_offset_range(
            "2025-03-31 : 2025-01-01", datetime(2026, 7, 18), datetime(2026, 10, 16)
        )


@pytest.mark.parametrize("offset", ["garbage", "1 fortnight ago", ""])
def test_get_time_offset_range_rejects_an_unparsable_offset(offset: str) -> None:
    with pytest.raises(
        QueryObjectValidationError, match="Unable to interpret the time offset"
    ):
        get_time_offset_range(offset, datetime(2026, 7, 18), datetime(2026, 10, 16))


@with_feature_flags(DATE_RANGE_TIMESHIFTS_ENABLED=False)
def test_get_time_offset_range_relative_offset_ignores_the_flag() -> None:
    with freeze_time("2026-10-16 14:30"):
        assert get_time_offset_range(
            "1 year ago", datetime(2026, 7, 18), datetime(2026, 10, 16)
        ) == (datetime(2025, 7, 18), datetime(2025, 10, 16))


# Expected values come from running these cases through
# processing_time_offsets. A string __timestamp is not a datetime series, so the
# TEMPORAL_RANGE filter is shifted with time_shift=offset.
@pytest.mark.parametrize(
    "timestamp,offset,cache_offset,offset_dfs_key,shifted,inner,filter_value",
    [
        (
            "a",
            "inherit",
            "7776000 seconds ago_inherit",
            "7776000 seconds ago",
            (datetime(2026, 4, 19), datetime(2026, 7, 18)),
            (datetime(2026, 7, 18), datetime(2026, 10, 16)),
            "2026-04-19 00:00:00 : 2026-07-18 00:00:00",
        ),
        (
            "a",
            "2026-01-01",
            "198 days ago_2026-01-01",
            "198 days ago",
            (datetime(2026, 1, 1), datetime(2026, 4, 1)),
            (datetime(2026, 7, 18), datetime(2026, 10, 16)),
            "2026-01-01 00:00:00 : 2026-04-01 00:00:00",
        ),
        (
            "a",
            "1 year ago",
            "1 year ago",
            "1 year ago",
            (datetime(2025, 7, 18), datetime(2025, 10, 16)),
            (datetime(2026, 7, 18), datetime(2026, 10, 16)),
            "2025-07-18 00:00:00 : 2025-10-16 00:00:00",
        ),
        (
            datetime(2026, 7, 18),
            "2025-01-01 : 2025-03-31",
            "2025-01-01 : 2025-03-31",
            "2025-01-01 : 2025-03-31",
            (datetime(2025, 1, 1), datetime(2025, 3, 31)),
            (None, None),
            "2025-01-01 00:00:00 : 2025-03-31 00:00:00",
        ),
    ],
)
@with_feature_flags(DATE_RANGE_TIMESHIFTS_ENABLED=True)
def test_processing_time_offsets_queries_the_shifted_range(
    app_context: None,
    timestamp: str | datetime,
    offset: str,
    cache_offset: str,
    offset_dfs_key: str,
    shifted: tuple[datetime, datetime],
    inner: tuple[datetime | None, datetime | None],
    filter_value: str,
) -> None:
    import pandas as pd

    from superset.common.query_object import QueryObject
    from superset.models.helpers import ExploreMixin

    mixin = ExploreMixin()
    query_object = QueryObject(
        granularity="ds",
        metrics=["m"],
        filters=[
            {"col": "ds", "op": "TEMPORAL_RANGE", "val": "2026-07-18 : 2026-10-16"}
        ],
        time_offsets=[offset],
    )
    cache_key_fn = mock.MagicMock(return_value=None)

    with (
        mock.patch.object(
            mixin, "query", return_value=mock.MagicMock(df=pd.DataFrame())
        ),
        mock.patch.object(mixin, "join_offset_dfs") as join_offset_dfs,
        mock.patch.object(mixin, "_get_temporal_column_for_filter", return_value="ds"),
        mock.patch.object(
            ExploreMixin, "columns", new_callable=mock.PropertyMock, return_value=[]
        ),
        mock.patch(
            "superset.models.helpers.get_since_until_from_query_object",
            return_value=(datetime(2026, 7, 18), datetime(2026, 10, 16)),
        ),
        freeze_time("2026-10-16 14:30"),
    ):
        mixin.processing_time_offsets(
            pd.DataFrame({"__timestamp": [timestamp], "m": [1]}),
            query_object,
            cache_key_fn=cache_key_fn,
        )

    clone, key_offset, _ = cache_key_fn.call_args.args
    assert key_offset == cache_offset
    assert list(join_offset_dfs.call_args.args[1]) == [offset_dfs_key]
    assert (clone.from_dttm, clone.to_dttm) == shifted
    assert (clone.inner_from_dttm, clone.inner_to_dttm) == inner
    assert [flt["val"] for flt in clone.filter] == [filter_value]


def test_time_column_filter_matches_an_adhoc_filter_column() -> None:
    adhoc: AdhocColumn = {
        "label": "shipped",
        "sqlExpression": "shipped_at",
        "expressionType": "SQL",
    }
    assert (
        get_time_column_filter(
            "name", "shipped_at", {"created_at"}, ["created_at", adhoc]
        )
        is adhoc
    )
    assert (
        get_time_column_filter("name", "other", {"created_at"}, ["created_at", adhoc])
        == "created_at"
    )

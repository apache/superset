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
import random
import re
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest import mock

import pytest

from superset.common.utils.time_range_utils import (
    get_column_identifiers,
    get_column_types,
    get_own_filter_columns,
    get_since_until_from_query_object,
    get_since_until_from_temporal_filter,
    get_since_until_from_time_range,
    get_time_range_from_filters,
    get_time_scope,
    resolve_axis_column,
    select_time_range_filters,
    TimeScope,
)
from superset.constants import NO_TIME_RANGE
from superset.exceptions import QueryObjectValidationError
from superset.superset_typing import AdhocColumn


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


def _scan_seconds(expression: str) -> float:
    """The best of three timings of reading the x-axis column of ``expression``."""
    timings: list[float] = []
    for _ in range(3):
        started: float = time.perf_counter()
        resolve_axis_column(_sql(expression), {"ds": True})
        timings.append(time.perf_counter() - started)
    return min(timings)


def _assert_scan_is_linear(build: Callable[[int], str]) -> None:
    """Reading a 4x longer expression takes well under 16x (quadratic) as long.

    Shared CI runners are slow and noisy, so there is no tight absolute
    limit: a generous ceiling, and a ratio a linear scan (about 4x) meets
    while a quadratic one (about 16x) does not. Timings below 5 ms count as
    5 ms, so a scan that stops early is not judged on timer noise.
    """
    short: float = max(_scan_seconds(build(25_000)), 0.005)
    long: float = _scan_seconds(build(100_000))
    assert long < 10
    assert long < 10 * short


@pytest.mark.parametrize("opener", ['"', "`", "[", "'"])
def test_axis_column_scan_is_linear_on_unterminated_quotes(opener: str) -> None:
    """A client-supplied axis with a run of quote characters does not stall."""
    _assert_scan_is_linear(lambda n: opener * (10 * n) + " ds")


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda n: "0" * n, id="digits"),
        pytest.param(lambda n: "0" * n + "a", id="digits-then-name"),
        pytest.param(lambda n: "0." * n, id="fractions"),
        pytest.param(lambda n: "0e" * n, id="exponents"),
        pytest.param(lambda n: "0e+" * n, id="signed-exponents"),
        pytest.param(lambda n: "1" + "0" * n + "$", id="digits-then-dollar"),
        pytest.param(lambda n: "1.0e" + "0" * n + "x", id="long-exponent"),
        pytest.param(lambda n: "(0 " * n, id="parenthesized-digits"),
        pytest.param(lambda n: "a" + "0" * n, id="long-name"),
        pytest.param(lambda n: "DATE(ds) + " + "0" * n + "x", id="call-then-digits"),
        pytest.param(
            lambda n: '"ds" `ds` [ds] 0' * (n // 5) + "0" * n + "x",
            id="quoted-names-then-digits",
        ),
        pytest.param(lambda n: "'0''" * n, id="literals"),
        pytest.param(lambda n: "[0" * n, id="brackets"),
    ],
)
def test_axis_column_scan_is_linear_on_repeated_digits(
    build: Callable[[int], str],
) -> None:
    """Runs of digits, exponents and quotes neither stall the scan nor read a column."""
    _assert_scan_is_linear(build)
    assert resolve_axis_column(_sql(build(1_000)), {"ds": True}) is None


def test_axis_column_scan_uses_no_regular_expression() -> None:
    """A client-supplied axis is scanned by hand, so no pattern can backtrack."""
    from superset.common.utils import time_range_utils

    assert not [
        name
        for name, value in vars(time_range_utils).items()
        if isinstance(value, re.Pattern)
    ]


# The tokenizer and literal stripper the hand scanner replaced, as an oracle.
_ORACLE_TOKEN = re.compile(
    r"(?P<space>\s+)"
    r'|"(?P<double>[^"]{1,255})"'
    r"|`(?P<backtick>[^`]{1,255})`"
    r"|\[(?P<bracket>[^\[\]]{1,255})\]"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_]{0,254})(?![A-Za-z0-9_])"
    r"|(?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?![A-Za-z0-9_])"
    r"|(?P<punctuation>[(),.+\-*/%<>=!|&:;^~])"
)
_ORACLE_LITERAL = re.compile(r"'(?:[^']|''){0,4096}'")


def _oracle_tokenize(expression: str) -> list[tuple[str, str]] | None:
    tokens: list[tuple[str, str]] = []
    position: int = 0
    while position < len(expression):
        match = _ORACLE_TOKEN.match(expression, position)
        if match is None:
            return None
        kind: str = str(match.lastgroup)
        if kind != "space":
            tokens.append((kind, match.group(kind)))
        position = match.end()
    return tokens


def _oracle_strip(expression: str) -> str | None:
    stripped: str = _ORACLE_LITERAL.sub(" ", expression)
    return None if "'" in stripped else stripped


def test_axis_column_scan_tokenizes_as_the_regular_expressions_did() -> None:
    """The hand scanner splits ASCII expressions exactly as the patterns did."""
    from superset.common.utils.time_range_utils import (
        _strip_string_literals,
        _tokenize,
    )

    rng = random.Random(46345)  # noqa: S311
    alphabet: str = "0123456789.eE+-xa_ ()\"`[]',$*/%<>=!|&:;^~#\t\n"
    samples: list[str] = [
        "1.5",
        "1.5x",
        "1e5",
        "1e+5",
        "1e+",
        "1.e5",
        "1.5e5.",
        "1.5ex",
        "12.34e-5 ",
        "x" * 255,
        "x" * 256,
        '"' + "a" * 255 + '"',
        '"' + "a" * 256 + '"',
        '""',
        "[]",
        "[a[b]",
        "'a''b'",
        "'abc''",
        "'a' 'b",
        "''''",
    ]
    samples += [
        "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 24)))
        for _ in range(20_000)
    ]
    for sample in samples:
        assert _tokenize(sample) == _oracle_tokenize(sample), sample
        assert _strip_string_literals(sample) == _oracle_strip(sample), sample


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
        (_sql("[shipped at]"), {"shipped at": True}, "shipped at"),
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
        (
            _sql("date(created_at)"),
            {"created_at": True, "date": True},
            None,
        ),
        ({"sqlExpression": "created_at"}, _COLUMNS, None),
        (None, _COLUMNS, None),
    ],
)  # fmt: skip
def test_resolve_axis_column(
    axis: object, columns: dict[str, bool], expected: str | None
) -> None:
    """The x-axis datetime column is found only when there is no doubt."""
    assert resolve_axis_column(axis, columns) == expected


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
        ("date(created_at)", None),
        # names the reader cannot tokenise are a doubt
        ("COALESCE(été, created_at)", None),
        ("COALESCE(created$at, ds)", None),
        ("coalesce(2fa_time, ds)", None),
        ("DATE(created_at) # day", None),
        # function and type names that are not columns are not read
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
    columns = _COLUMNS if expected else _WITH_FUNCTION_NAMES
    assert resolve_axis_column(_sql(expression), columns) == expected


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
    ("expression", "keyword_column"),
    [
        ("DATE_ADD(value, INTERVAL 1 DAY)", "day"),
        ("DATE_TRUNC(PARSE_DATE('%Y', country), MONTH)", "month"),
        ("TIMESTAMP '2020-01-01'", "timestamp"),
        ("value AT TIME ZONE 'UTC'", "time"),
        ("value > DATE '2020-01-01'", "date"),
    ],
)
def test_resolve_axis_column_doubts_keywords_that_name_columns(
    expression: str, keyword_column: str
) -> None:
    """A date-part, type or literal keyword that is also a column is a doubt."""
    columns = {**_COLUMNS, keyword_column: True}
    assert resolve_axis_column(_sql(expression), columns) is None
    # Without such a column the keyword is not read at all.
    assert resolve_axis_column(_sql(f"{expression} + created_at"), _COLUMNS) == (
        "created_at"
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
def test_resolve_axis_column_doubts_sql_keywords_that_name_columns(
    expression: str, keyword_column: str
) -> None:
    """A SQL keyword that is also a datetime column is a doubt, in any position."""
    columns = {**_COLUMNS, "status": False, keyword_column: True}
    assert resolve_axis_column(_sql(expression), columns) is None
    # Without such a column the keyword is not read at all.
    assert resolve_axis_column(
        _sql(f"{expression} + created_at"), {**_COLUMNS, "status": False}
    ) == ("created_at")


@pytest.mark.parametrize(
    ("unquoted", "quoted"),
    [
        ("DATE_TRUNC('day', date)", "DATE_TRUNC('day', \"date\")"),
        ("DATE_TRUNC('day', month)", "DATE_TRUNC('day', `month`)"),
        ("time + INTERVAL '1' HOUR", "[time] + INTERVAL '1' HOUR"),
    ],
)
def test_quoting_a_keyword_named_column_restores_the_axis_column(
    unquoted: str, quoted: str
) -> None:
    """A datetime column named like a keyword is read once its name is quoted."""
    keyword: str = next(name for name in ("date", "month", "time") if name in quoted)
    columns = {"country": False, keyword: True}
    assert resolve_axis_column(_sql(unquoted), columns) is None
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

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
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import cache, partial
from typing import Any, cast

from flask import current_app
from flask_babel import gettext as _
from marshmallow import ValidationError

from superset.common.query_object import QueryObject
from superset.constants import MCP_DASHBOARD_TIME_FILTER_SUBJECT, NO_TIME_RANGE
from superset.exceptions import QueryObjectValidationError
from superset.superset_typing import Column
from superset.utils.core import (
    FilterOperator,
    get_base_axis_columns,
    get_x_axis_label,
    is_adhoc_column,
)
from superset.utils.date_parser import get_since_until, is_no_time_range


def get_time_range_normalizer(
    datasource: Any,
    time_column: str | None = None,
    *,
    filter_column: object = None,
) -> Callable[[datetime, datetime], tuple[datetime, datetime]] | None:
    """Bind inherited comparisons to the destination column's SQL semantics."""
    normalize = getattr(datasource, "_inherit_time_bounds", None)
    if not callable(normalize):
        return None
    columns = getattr(datasource, "columns", ())
    if not isinstance(columns, (list, tuple)):
        return None
    if time_column is None:
        if isinstance(filter_column, Mapping):
            filter_column = filter_column.get("sqlExpression")
        if isinstance(filter_column, str):
            time_column = filter_column
    time_col = next((col for col in columns if col.column_name == time_column), None)
    return partial(normalize, time_col=time_col)


def get_time_range_from_filters(  # pylint: disable=too-many-arguments
    time_range: str | None,
    filters: Sequence[Mapping[str, object]] | None,
    columns: list[Column] | None,
    x_axis: object = None,
    column_types: Mapping[str, bool] | None = None,
    declined: object = None,
) -> str:
    """Select the original range expression without evaluating relative dates.

    See ``get_time_range_filter`` for the filter whose range it is.
    """
    if time_range is not None:
        return time_range
    selected = get_time_range_filter(filters, columns, x_axis, column_types, declined)
    return cast(str, selected["val"]) if selected is not None else NO_TIME_RANGE


def get_time_range_filter(
    filters: Sequence[Mapping[str, object]] | None,
    columns: list[Column] | None,
    x_axis: object = None,
    column_types: Mapping[str, bool] | None = None,
    declined: object = None,
) -> Mapping[str, object] | None:
    """Return the filter whose range supplies the query bounds, if any.

    An x-axis whose datetime column is known (see ``get_usable_axis_column``)
    takes the range of a filter on it, by its label, its form data identifiers
    or that column, and has no range without one. Otherwise the filter on the
    x-axis label is used, else the first temporal range.
    """
    temporal_filters = [
        filter_
        for filter_ in filters or []
        if filter_.get("op") == FilterOperator.TEMPORAL_RANGE
        and isinstance(filter_.get("val"), str)
    ]
    if not temporal_filters:
        return None
    base_axes: list[Column] = get_base_axis_columns(columns)
    axis_column: str | None = (
        get_usable_axis_column(
            x_axis,
            column_types or {},
            declined,
            # Without a time range nothing is rewritten yet: extra filters are
            # the dashboard's, not the chart's own.
            {
                c
                for f in temporal_filters
                if not f.get("isExtra")
                for c in get_column_identifiers(f.get("col"))
            },
        )
        if base_axes
        else None
    )
    x_axis_label: str | None = get_x_axis_label(columns)
    if axis_column is None:
        return next(
            (f for f in temporal_filters if f.get("col") == x_axis_label),
            temporal_filters[0],
        )
    # The label and the form data x-axis, not the base axis expression, which a
    # Time Column override swaps in place.
    for identifier in (
        *(name for name in (x_axis_label,) if name),
        *get_column_identifiers(x_axis),
        axis_column,
    ):
        for filter_ in temporal_filters:
            if identifier in get_column_identifiers(filter_.get("col")):
                return filter_
    return None


def get_column_identifiers(column: object) -> tuple[str, ...]:
    """Return the names a column is referenced by: its label, then expression."""
    if isinstance(column, str):
        return (column,)
    if is_adhoc_column(column):  # type: ignore[arg-type]
        return tuple(
            value
            for key in ("label", "sqlExpression")
            if isinstance(value := cast(Mapping[str, object], column).get(key), str)
            and value
        )
    return ()


def get_column_types(datasource: object) -> dict[str, bool]:
    """Map a datasource's column names to whether each is a datetime column."""
    columns: object = getattr(datasource, "columns", None)
    return {
        column["column_name"] if isinstance(column, dict) else column.column_name: bool(
            column.get("is_dttm")
            if isinstance(column, dict)
            else getattr(column, "is_dttm", False)
        )
        for column in (columns if isinstance(columns, (list, tuple)) else [])
    }


# The characters of the tokens a Custom SQL expression's axis reader
# understands, scanned by hand in one pass: a regular expression on this
# client-supplied text could backtrack. Text outside these tokens makes the
# columns the expression reads uncertain.
_DIGITS: frozenset[str] = frozenset("0123456789")
_NAME_START: frozenset[str] = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_"
)
_WORD: frozenset[str] = _NAME_START | _DIGITS
_PUNCTUATION: frozenset[str] = frozenset("(),.+-*/%<>=!|&:;^~")
# Quoted name openers, their closers and token kinds.
_QUOTED_NAMES: dict[str, tuple[str, str]] = {
    '"': ('"', "double"),
    "`": ("`", "backtick"),
    "[": ("]", "bracket"),
}
# The longest quoted or unquoted name, and the longest string literal.
_MAX_NAME_LENGTH = 255
_MAX_LITERAL_LENGTH = 4096
# Text that makes the columns an expression reads uncertain.
_DOUBTFUL_SQL: tuple[str, ...] = ("{{", "{%", "--", "/*")
# Date-part, interval-unit, time zone, type and literal-prefix keywords
# (INTERVAL 1 DAY, DATE_TRUNC(x, MONTH), AT TIME ZONE, DATE '2020-01-01') that
# sqlglot's tokenizers read as plain names.
_TEMPORAL_KEYWORDS: frozenset[str] = frozenset(
    {
        "century",
        "date",
        "datetime",
        "day",
        "dayofweek",
        "dayofyear",
        "decade",
        "dow",
        "doy",
        "epoch",
        "hour",
        "interval",
        "isodow",
        "isoyear",
        "microsecond",
        "millennium",
        "millisecond",
        "minute",
        "month",
        "nanosecond",
        "quarter",
        "second",
        "time",
        "timestamp",
        "timestamptz",
        "timezone",
        "week",
        "year",
        "zone",
    }
)
# Ordering and window-frame words sqlglot's tokenizers read as plain names.
_FRAME_KEYWORDS: frozenset[str] = frozenset(
    {
        "at",
        "current",
        "following",
        "last",
        "nulls",
        "preceding",
        "unbounded",
        "within",
    }
)


@cache
def _sql_keywords() -> frozenset[str]:
    """Return the casefolded words of every SQL keyword Superset may meet.

    That is each word of the keywords of sqlglot's tokenizer and of every
    supported dialect's (CASE, END, NULLS FIRST, ORDER BY, DESC, INT, ...),
    and the date-part and frame words they read as names. A column with such
    a name makes the columns an expression reads uncertain, wherever it
    appears.
    """
    # pylint: disable=import-outside-toplevel
    from superset.sql.parse import sql_keyword_words

    return sql_keyword_words().union(_TEMPORAL_KEYWORDS, _FRAME_KEYWORDS)


def resolve_axis_column(axis: object, column_types: Mapping[str, bool]) -> str | None:
    """Return the one datetime column an x-axis is or reads, or None on any doubt.

    A physical x-axis is its own column. A Custom SQL x-axis reads the dataset
    columns named in its expression outside string literals: quoted names
    exactly, unquoted names ignoring case. Jinja, comments, an unterminated
    literal, an unknown quoted name, an unquoted name matching several columns,
    or a second datetime column all mean no axis column.
    """
    if isinstance(axis, str):
        return axis if column_types.get(axis) else None
    if not is_adhoc_column(axis):  # type: ignore[arg-type]
        return None
    expression: object = cast(Mapping[str, object], axis).get("sqlExpression")
    if not isinstance(expression, str):
        return None
    if expression in column_types:
        return expression if column_types[expression] else None
    if any(token in expression for token in _DOUBTFUL_SQL):
        return None
    unquoted: str | None = _strip_string_literals(expression)
    if unquoted is None:
        return None
    found: set[str] | None = _read_datetime_columns(unquoted, column_types)
    return next(iter(found)) if found and len(found) == 1 else None


def _strip_string_literals(expression: str) -> str | None:
    """Replace each string literal with a space, or None on any doubt.

    A literal is quoted with ``'`` and escapes a quote by doubling it. An
    unterminated literal, or one longer than ``_MAX_LITERAL_LENGTH``
    characters, means doubt.
    """
    parts: list[str] = []
    position: int = 0
    while (start := expression.find("'", position)) != -1:
        parts.append(expression[position:start])
        end: int = start + 1
        length: int = 0
        while True:
            if end >= len(expression):
                return None
            if expression[end] != "'":
                end += 1
            elif expression.startswith("''", end):
                end += 2
            else:
                break
            length += 1
            if length > _MAX_LITERAL_LENGTH:
                return None
        parts.append(" ")
        position = end + 1
    parts.append(expression[position:])
    return "".join(parts)


def _run_end(expression: str, start: int, characters: frozenset[str]) -> int:
    """Return where the run of ``characters`` starting at ``start`` ends."""
    end: int = start
    while end < len(expression) and expression[end] in characters:
        end += 1
    return end


def _quoted_name_end(expression: str, start: int) -> int | None:
    """Return the end of the non-empty quoted name opened at ``start``."""
    closer: str = _QUOTED_NAMES[expression[start]][0]
    stop: int = min(len(expression), start + _MAX_NAME_LENGTH + 2)
    for end in range(start + 1, stop):
        if expression[end] == closer:
            return end + 1 if end > start + 1 else None
        if closer == "]" and expression[end] == "[":
            return None
    return None


def _exponent_end(expression: str, start: int) -> int | None:
    """Return the end of an exponent (``e5``, ``E-5``) at ``start``, if any."""
    if start >= len(expression) or expression[start] not in "eE":
        return None
    digits: int = start + 1
    if digits < len(expression) and expression[digits] in "+-":
        digits += 1
    end: int = _run_end(expression, digits, _DIGITS)
    return end if end > digits else None


def _number_end(expression: str, start: int) -> int | None:
    """Return the end of the number at ``start``, or None if a name follows it.

    A number is digits with an optional fraction and exponent, not followed by
    a name character. The longest such number wins, then the integer part
    alone (``1.5x`` is ``1``, ``.``, then ``5x``, which is no token).
    """
    integer: int = _run_end(expression, start, _DIGITS)
    ends: list[int | None]
    if expression.startswith(".", integer) and (
        _run_end(expression, integer + 1, _DIGITS) > integer + 1
    ):
        fraction: int = _run_end(expression, integer + 1, _DIGITS)
        ends = [_exponent_end(expression, fraction), fraction, integer]
    else:
        ends = [_exponent_end(expression, integer), integer]
    return next(
        (
            end
            for end in ends
            if end is not None and expression[end : end + 1] not in _WORD
        ),
        None,
    )


def _next_token(
    expression: str, position: int
) -> tuple[int, tuple[str, str] | None] | None:
    """Return the end of the token at ``position`` and the token, or None.

    The token is None for whitespace, which only separates tokens.
    """
    char: str = expression[position]
    end: int | None
    if char.isspace():
        end = position + 1
        while end < len(expression) and expression[end].isspace():
            end += 1
        return end, None
    if char in _QUOTED_NAMES:
        end = _quoted_name_end(expression, position)
        if end is None:
            return None
        return end, (_QUOTED_NAMES[char][1], expression[position + 1 : end - 1])
    if char in _NAME_START:
        end = _run_end(expression, position, _WORD)
        if end - position > _MAX_NAME_LENGTH:
            return None
        return end, ("name", expression[position:end])
    if char in _DIGITS:
        end = _number_end(expression, position)
        if end is None:
            return None
        return end, ("number", expression[position:end])
    if char in _PUNCTUATION:
        return position + 1, ("punctuation", char)
    return None


def _tokenize(expression: str) -> list[tuple[str, str]] | None:
    """Split an expression into (kind, text) tokens, or None if it has others.

    The kinds are ``double``, ``backtick`` and ``bracket`` quoted names (their
    text unquoted), ``name``, ``number`` and ``punctuation``.
    """
    tokens: list[tuple[str, str]] = []
    position: int = 0
    while position < len(expression):
        scanned: tuple[int, tuple[str, str] | None] | None = _next_token(
            expression, position
        )
        if scanned is None:
            return None
        position, token = scanned
        if token is not None:
            tokens.append(token)
    return tokens


def _names_no_column(tokens: list[tuple[str, str]], index: int) -> bool:
    """Whether the name at ``index`` is a function, type or keyword."""
    before: str = tokens[index - 1][1].casefold() if index else ""
    after: str = tokens[index + 1][1].casefold() if index + 1 < len(tokens) else ""
    return after in ("(", "from") or before == "as"


def _read_datetime_columns(
    expression: str, column_types: Mapping[str, bool]
) -> set[str] | None:
    """Return the datetime columns an expression names, or None on any doubt.

    An unquoted name before ``(``, after ``AS`` or before ``FROM`` is a
    function, type or keyword (``DATE(x)``, ``CAST(x AS date)``,
    ``EXTRACT(year FROM x)``), not a column, and so is any SQL keyword
    (``CASE ... END``, ``NULLS FIRST``, ``INTERVAL 1 DAY``, ``x::int``; see
    ``_sql_keywords``); when it also names a column, which one the
    expression reads is uncertain.
    """
    tokens: list[tuple[str, str]] | None = _tokenize(expression)
    if tokens is None:
        return None
    by_fold: dict[str, list[str]] = {}
    for column_name in column_types:
        by_fold.setdefault(column_name.casefold(), []).append(column_name)
    found: set[str] = set()
    for index in range(len(tokens)):
        names: list[str] | None = _token_columns(tokens, index, column_types, by_fold)
        if names is None or len(names) > 1:
            return None
        if names and column_types[names[0]]:
            found.add(names[0])
    return found


def _token_columns(
    tokens: list[tuple[str, str]],
    index: int,
    column_types: Mapping[str, bool],
    by_fold: Mapping[str, list[str]],
) -> list[str] | None:
    """Return the columns a token may name, or None when that is uncertain."""
    kind, text = tokens[index]
    if kind in ("punctuation", "number"):
        return []
    if kind != "name":  # a quoted name names exactly one column
        return [text] if text in column_types else None
    if text.casefold() in ("as", "from"):
        return []
    names: list[str] = by_fold.get(text.casefold(), [])
    if _names_no_column(tokens, index) or text.casefold() in _sql_keywords():
        return None if names else []
    return names


def get_own_filter_columns(
    filters: Iterable[tuple[object, bool]], extra_form_data: object
) -> set[str]:
    """Return the columns of a chart's own ``TEMPORAL_RANGE`` filters.

    Those are its filters but the ones a dashboard appends: for each temporal
    filter of ``extra_form_data`` (a cross-filter), one extra filter on the
    same column is not the chart's own. ``extra_form_data`` is an input the
    time range rewrite never changes, so the columns are the same when a query
    is rebuilt from its rewritten filters, which the rewrite may mark extra.

    :param filters: the column and the ``isExtra`` flag of each of the chart's
        ``TEMPORAL_RANGE`` filters
    :param extra_form_data: the dashboard's extra form data, if any
    """
    appended: Counter[tuple[str, ...]] = Counter()
    if isinstance(extra_form_data, Mapping):
        for key, column_key, operator_key in (
            ("filters", "col", "op"),
            ("adhoc_filters", "subject", "operator"),
        ):
            entries: object = extra_form_data.get(key)
            for entry in entries if isinstance(entries, list) else []:
                if (
                    isinstance(entry, Mapping)
                    and entry.get(operator_key) == FilterOperator.TEMPORAL_RANGE
                ):
                    appended[get_column_identifiers(entry.get(column_key))] += 1
    columns: set[str] = set()
    for column, is_extra in filters:
        identifiers: tuple[str, ...] = get_column_identifiers(column)
        if is_extra and appended[identifiers] > 0:
            appended[identifiers] -= 1
        else:
            columns.update(identifiers)
    return columns


def get_usable_axis_column(
    axis: object,
    column_types: Mapping[str, bool],
    declined: object = None,
    filter_columns: Collection[str] = (),
) -> str | None:
    """Return the x-axis datetime column, unless its author declined its filter.

    ``declined`` is the ``x_axis_time_filter_declined`` form data value: the
    x-axis for which the author answered No when Explore offered to add it to
    the filters list. The answer no longer matters once the chart has a
    ``TEMPORAL_RANGE`` filter of its own on the x-axis, among
    ``filter_columns`` (see ``get_own_filter_columns``).
    """
    axis_column: str | None = resolve_axis_column(axis, column_types)
    axis_names: tuple[str, ...] = (
        (axis_column, *get_column_identifiers(axis)) if axis_column else ()
    )
    if (
        declined is not None
        and declined in axis_names
        and not set(axis_names).intersection(filter_columns)
    ):
        return None
    return axis_column


def always_bounds_main_time_column(
    time_column: object,
    main_dttm_col: object,
    datetime_columns: Collection[str],
    always: object,
) -> bool:
    """Whether a query bounding ``time_column`` also bounds the main column.

    On a dataset that always filters its main datetime column, a query whose
    time column (granularity) is another column bounds the main datetime
    column with the same range, as ``ExploreMixin.get_sqla_query`` does.
    """
    return bool(
        always
        and time_column
        and isinstance(main_dttm_col, str)
        and main_dttm_col in datetime_columns
        and main_dttm_col != time_column
    )


def infers_main_time_column(
    x_axis: object,
    column_types: Mapping[str, bool],
    main_dttm_col: object,
    declined: object = None,
    filter_columns: Collection[str] = (),
) -> bool:
    """Whether a query takes the main datetime column as its time column.

    That is a Custom SQL x-axis whose datetime column is not known (it cannot
    be read with certainty, or its filter was declined), or is the main
    datetime column itself: with a time range and no granularity, the query
    context factory infers the dataset's main datetime column as granularity
    and bounds it. An x-axis reading another datetime column is bounded on
    that column instead.

    :param filter_columns: the columns of the chart's own ``TEMPORAL_RANGE``
        filters (see ``get_own_filter_columns``)
    """
    return bool(
        is_adhoc_column(x_axis)  # type: ignore[arg-type]
        and isinstance(main_dttm_col, str)
        and column_types.get(main_dttm_col)
        and get_usable_axis_column(x_axis, column_types, declined, filter_columns)
        in (None, main_dttm_col)
    )


@dataclass(frozen=True)
class TimeScope:
    """The time columns of a chart: where a time range lands (#39681).

    ``columns`` is None when the chart has no known time column, in which case
    every ``TEMPORAL_RANGE`` filter takes the range, as before.
    """

    columns: frozenset[str] | None
    axis_column: str | None = None
    axis_identifiers: tuple[str, ...] = ()
    main_column: str | None = None
    insert_axis: bool = False
    insert_main: bool = False


def get_time_scope(  # pylint: disable=too-many-arguments
    x_axis: object,
    declined: object,
    time_column: str | None,
    column_types: Mapping[str, bool],
    main_dttm_col: str | None,
    always_filter_main_dttm: bool,
    cross_filter_columns: Collection[str] = (),
    filter_columns: Collection[str] = (),
) -> TimeScope:
    """Return a chart's time scope from inputs a time range rewrite never changes.

    The time columns are the explicit Time Column, the x-axis (and the datetime
    column it is or reads, unless its author declined its filter), the
    dataset's main datetime column and the cross-filtered columns. They are
    known only with a Time Column or an x-axis datetime column.
    """
    axis_column: str | None = get_usable_axis_column(
        x_axis, column_types, declined, filter_columns
    )
    main_column: str | None = (
        main_dttm_col if main_dttm_col and column_types.get(main_dttm_col) else None
    )
    if time_column is None and axis_column is None:
        return TimeScope(None, main_column=main_column)
    axis_identifiers: tuple[str, ...] = get_column_identifiers(x_axis)
    columns: set[str] = {
        *axis_identifiers,
        *cross_filter_columns,
        *(c for c in (time_column, axis_column, main_column) if c),
    }
    insert_axis: bool = time_column is None and axis_column is not None
    return TimeScope(
        frozenset(columns),
        axis_column,
        axis_identifiers,
        main_column,
        insert_axis=insert_axis,
        insert_main=insert_axis
        and always_filter_main_dttm
        and main_column is not None
        and main_column != axis_column,
    )


def select_time_range_filters(
    identifiers: Sequence[tuple[str, ...]], scope: TimeScope, time_range: str
) -> tuple[list[int], list[str]]:
    """Select which ``TEMPORAL_RANGE`` filters take a time range, by column only.

    :param identifiers: the column identifiers of each ``TEMPORAL_RANGE`` filter
    :returns: the indices of the filters that take the range, and the columns
        that get a new filter: a temporal x-axis without a filter of its own,
        then the main datetime column on "Always filter main datetime column"
        datasets
    """
    if scope.columns is None:
        return list(range(len(identifiers))), []
    columns: frozenset[str] = scope.columns
    targets: list[int] = [
        index for index, names in enumerate(identifiers) if columns.intersection(names)
    ]
    if is_no_time_range(time_range):
        return targets, []
    present: set[str] = {name for names in identifiers for name in names}
    inserts: list[str] = []
    if (
        scope.insert_axis
        and scope.axis_column is not None
        and not present.intersection({scope.axis_column, *scope.axis_identifiers})
    ):
        inserts.append(scope.axis_column)
    if scope.insert_main and scope.main_column and scope.main_column not in present:
        inserts.append(scope.main_column)
    return targets, inserts


def get_chart_time_scope(
    form_data: Mapping[str, object],
    time_range: str | None,
    time_column: str | None,
    datasource: object,
    time_filter_subject: object = None,
    filter_columns: Collection[str] = (),
) -> TimeScope:
    """Return the time scope of a chart from its form data and datasource.

    :param form_data: the chart's form data: its ``x_axis``, the
        ``x_axis_time_filter_declined`` answer and the ``extra_form_data``
        whose temporal filters carrying ``time_range`` are cross-filters
    :param time_column: the chart's explicit Time Column, if any
    :param time_filter_subject: a column the chart declares as its time filter
        subject (MCP generated charts); a Time Column if it is a datetime column
    :param filter_columns: the columns of the chart's ``TEMPORAL_RANGE`` filters
    """
    column_types: dict[str, bool] = get_column_types(datasource)
    extra: object = form_data.get("extra_form_data")
    filters: object = extra.get("filters") if isinstance(extra, Mapping) else None
    if time_column is None and isinstance(time_filter_subject, str):
        time_column = (
            time_filter_subject if column_types.get(time_filter_subject) else None
        )
    return get_time_scope(
        form_data.get("x_axis"),
        form_data.get("x_axis_time_filter_declined"),
        time_column,
        column_types,
        cast(str | None, getattr(datasource, "main_dttm_col", None)),
        bool(getattr(datasource, "always_filter_main_dttm", False)),
        {
            identifier
            for filter_ in (filters if isinstance(filters, list) else [])
            if isinstance(filter_, Mapping)
            and filter_.get("op") == FilterOperator.TEMPORAL_RANGE
            and filter_.get("val") == time_range
            for identifier in get_column_identifiers(filter_.get("col"))
        },
        filter_columns,
    )


def get_explore_time_scope(
    form_data: Mapping[str, object], datasource: object
) -> dict[str, Any]:
    """Return a chart's own time scope, for Explore opened from a dashboard.

    Only the dashboard knows its Time Column override and cross-filters, which
    Explore adds to this scope, as the query context factory does.

    :returns: ``known``, whether the chart's time columns are known without a
        dashboard Time Column; ``columns``, the x-axis identifiers, the x-axis
        datetime column and the main datetime column; ``time_column``, the
        chart's own Time Column; ``axis_time_column``, the x-axis column whose
        time filter a Time Column override replaces (``get_time_column_filter``)
    """
    column_types: dict[str, bool] = get_column_types(datasource)
    adhoc_filters: object = form_data.get("adhoc_filters")
    filter_columns: set[str] = {
        identifier
        for filter_ in (adhoc_filters if isinstance(adhoc_filters, list) else [])
        if isinstance(filter_, Mapping)
        and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE
        and filter_.get("expressionType") == "SIMPLE"
        # Explore appends the dashboard's filters as extra: not the chart's own.
        and not filter_.get("isExtra")
        for identifier in get_column_identifiers(filter_.get("subject"))
    }
    subject: object = form_data.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
    time_column: str | None = next(
        (
            column
            for column in (
                form_data.get("granularity"),
                form_data.get("granularity_sqla"),
                subject
                if isinstance(subject, str) and column_types.get(subject)
                else None,
            )
            if isinstance(column, str) and column
        ),
        None,
    )
    x_axis: object = form_data.get("x_axis")
    scope = get_chart_time_scope(
        form_data, None, time_column, datasource, filter_columns=filter_columns
    )
    axis_column: str | None = get_usable_axis_column(
        x_axis,
        column_types,
        form_data.get("x_axis_time_filter_declined"),
        filter_columns,
    )
    axis_expression: object = (
        cast(Mapping[str, object], x_axis).get("sqlExpression")
        if isinstance(x_axis, Mapping)
        else x_axis
    )
    return {
        "known": scope.columns is not None,
        "columns": list(
            dict.fromkeys(
                [
                    *get_column_identifiers(x_axis),
                    *(c for c in (axis_column, scope.main_column) if c),
                ]
            )
        ),
        "time_column": time_column,
        "axis_time_column": axis_expression
        if isinstance(axis_expression, str) and column_types.get(axis_expression)
        else None,
    }


def get_time_column_filter(
    x_axis: object,
    time_column: str,
    datetime_columns: Collection[str],
    filter_columns: Sequence[object],
) -> object:
    """Return the column of the time filter a Time Column replaces, if any.

    That is a temporal x-axis, else the Time Column itself if a filter is on
    it, else the first temporal filter's column.

    :param filter_columns: the columns of the chart's ``TEMPORAL_RANGE`` filters
    """
    expression: object = (
        cast(Mapping[str, object], x_axis).get("sqlExpression")
        if isinstance(x_axis, Mapping)
        else x_axis
    )
    if isinstance(expression, str) and expression in datetime_columns:
        return expression
    if not filter_columns:
        return None
    return time_column if time_column in filter_columns else filter_columns[0]


def get_since_until_from_time_range(
    time_range: str | None = None,
    time_shift: str | None = None,
    extras: dict[str, Any] | None = None,
    *,
    time_range_normalizer: Callable[[datetime, datetime], tuple[datetime, datetime]]
    | None = None,
) -> tuple[datetime | None, datetime | None]:
    return get_since_until(
        relative_start=(extras or {}).get(
            "relative_start", current_app.config["DEFAULT_RELATIVE_START_TIME"]
        ),
        relative_end=(extras or {}).get(
            "relative_end", current_app.config["DEFAULT_RELATIVE_END_TIME"]
        ),
        time_range=time_range,
        time_shift=time_shift,
        instant_time_comparison_range=(extras or {}).get(
            "instant_time_comparison_range"
        ),
        time_range_normalizer=time_range_normalizer,
    )


# pylint: disable=invalid-name
def get_since_until_from_temporal_filter(
    time_range: str,
    column: str,
    time_shift: str | None = None,
    extras: dict[str, Any] | None = None,
    *,
    time_range_normalizer: Callable[[datetime, datetime], tuple[datetime, datetime]]
    | None = None,
) -> tuple[datetime | None, datetime | None]:
    """Parse one temporal filter's range, reporting a bad range as a bad request.

    ``get_time_range_from_filters`` picks a single temporal filter, and only
    that one is parsed while the query context is built, where
    ``ChartDataRestApi`` answers 400 for a range it cannot parse. Every temporal
    filter is parsed again when the SQL is built, and that runs outside the
    handlers that answer 400, so a bad range in any other filter would reach
    ``app.errorhandler(Exception)`` and answer 500.

    :param time_range: The range expression, as the filter carries it.
    :param column: The filtered column, to say which filter is at fault.
    :param time_shift: An offset to apply to the parsed range.
    :param extras: Query extras holding the relative-date anchors.
    :param time_range_normalizer: Destination column's SQL time semantics.
    :return: The parsed bounds
    :raises QueryObjectValidationError: If the range is unusable
    """
    try:
        return get_since_until_from_time_range(
            time_range=time_range,
            time_shift=time_shift,
            extras=extras,
            time_range_normalizer=time_range_normalizer,
        )
    except (ValidationError, ValueError) as ex:
        # ``TimeRangeParseFailError`` and ``TimeRangeAmbiguousError`` are
        # marshmallow ``ValidationError``s, which only the query-context
        # handlers answer 400 for; the rest arrive as a bare ``ValueError``.
        raise QueryObjectValidationError(
            _(
                "Invalid time range for %(column)s: %(message)s",
                column=column,
                message=str(ex),
            )
        ) from ex


def get_since_until_from_query_object(
    query_object: QueryObject,
) -> tuple[datetime | None, datetime | None]:
    """Resolve the explicit range or the temporal filter used by the main query.

    Without a time range, the filter is selected as on master (the x-axis
    label's, else the first): the time comparison rewrites that filter, so a
    comparison without a recorded range follows master.
    """
    time_range = query_object.time_range
    selected = (
        get_time_range_filter(query_object.filter, query_object.columns)
        if time_range is None
        else None
    )
    if selected is not None:
        time_range = cast(str, selected["val"])

    return get_since_until_from_time_range(
        time_range=time_range,
        time_shift=query_object.time_shift,
        extras=query_object.extras,
        time_range_normalizer=get_time_range_normalizer(
            query_object.datasource,
            query_object.granularity,
            filter_column=selected.get("col") if selected is not None else None,
        ),
    )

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
import logging
import unicodedata
import urllib.request
from collections.abc import Mapping, Sequence
from contextlib import closing
from csv import QUOTE_NONE
from decimal import Decimal
from numbers import Real
from typing import Any, Optional, Union
from urllib.error import URLError

import pandas as pd

from superset.utils import json
from superset.utils.core import GenericDataType

logger = logging.getLogger(__name__)

PROBLEMATIC_CSV_PREFIXES: str = "-@+|=%"


def _starts_with_formula_prefix(value: str) -> bool:
    first = value[0]
    if first in PROBLEMATIC_CSV_PREFIXES:
        return True
    if first == '"' and len(value) > 2:
        return value[1] == '"' and value[2] in PROBLEMATIC_CSV_PREFIXES
    return False


def _starts_like_spreadsheet_formula(value: str) -> bool:
    # A leading tab or carriage return is treated as dangerous on its own
    # because some spreadsheet software trims that leading whitespace and
    # then evaluates the remaining cell content as a formula.
    first = value[0]
    if first in ("\t", "\r"):
        return True
    if first.isspace():
        stripped = value.lstrip()
        return bool(stripped) and _starts_with_formula_prefix(stripped)
    return _starts_with_formula_prefix(value)


def _is_negative_number(value: str) -> bool:
    return (
        len(value) > 1
        and value[0] == "-"
        and all("0" <= character <= "9" or character == "." for character in value[1:])
    )


def _is_formatted_signed_number(value: str) -> bool:
    """Whether ``value`` is a signed number as a number formatter writes it."""
    if value.startswith("+"):
        if len(value) < 2 or not (
            value[1].isdigit()
            or value[1] == "."
            or unicodedata.category(value[1]) == "Sc"
        ):
            return False
    elif not value.startswith("-"):
        return False
    return all(
        character.isalnum()
        or character in " .,%'\u00a0\u2009\u2019\u202f"
        or unicodedata.category(character) == "Sc"
        for character in value[1:]
    )


def escape_value(value: str) -> str:
    """
    Escapes a set of special characters.

    http://georgemauer.net/2017/10/07/csv-injection.html
    """
    if not value:
        return value

    if _starts_like_spreadsheet_formula(value) and not _is_negative_number(value):
        # Escape pipe to be extra safe as this
        # can lead to remote code execution
        value = value.replace("|", "\\|")

        # Precede the line with a single quote. This prevents
        # evaluation of commands and some spreadsheet software
        # will hide this visually from the user. Many articles
        # claim a preceding space will work here too, however,
        # when uploading a csv file in Google sheets, a leading
        # space was ignored and code was still evaluated.
        value = "'" + value

    return value


def format_decimal(value: Any) -> Any:
    """Return finite decimals as exact fixed-point text; preserve other values."""
    return (
        format(value, "f")
        if isinstance(value, Decimal) and value.is_finite()
        else value
    )


def _escape_csv_cell(value: Any, decimal_separator: str) -> Any:
    if isinstance(value, str):
        return escape_value(value)
    if isinstance(value, Decimal) and value.is_finite():
        # Preserve precision without applying formula escaping to numeric text.
        return format_decimal(value).replace(".", decimal_separator)
    if (
        decimal_separator != "."
        and isinstance(value, Real)
        and not isinstance(value, (bool, int))
        and pd.notna(value)
    ):
        return str(value).replace(".", decimal_separator)
    return value


def _with_default_escapechar(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Add an escape character to ``to_csv`` arguments only where one is needed.

    An escape character makes the writer double every backslash in the data
    (C:\\Users becomes C:\\\\Users). Only QUOTE_NONE, which cannot quote a
    delimiter or a line break, needs one; Python 3.10's writer also wanted one
    for a NUL character (#28755), which Python 3.11 writes without it.
    """
    if kwargs.get("quoting") == QUOTE_NONE and kwargs.get("escapechar") is None:
        return {**kwargs, "escapechar": "\\"}
    return kwargs


def df_to_escaped_csv(
    df: pd.DataFrame,
    formatted_cells: Optional[Mapping[int, Sequence[bool]]] = None,
    **kwargs: Any,
) -> Any:
    """Write formula-escaped CSV, sparing signed numbers in ``formatted_cells``."""

    def escape_values(v: Any) -> Union[str, Any]:
        return escape_value(v) if isinstance(v, str) else v

    def needs_escaping(level: pd.Index) -> bool:
        return any(
            isinstance(value, str) and escape_value(value) != value for value in level
        )

    def escape_axis_level(level: pd.Index) -> pd.Index:
        # Rebuilding a level can cost it its dtype, and the dtype is what
        # ``to_csv`` writes through: a ``float32`` row dimension widens to
        # ``float64`` and prints its binary expansion (``1.1`` as
        # ``1.100000023841858``), and a ``datetime64`` one turns into object,
        # which leaves the ``date_format`` from ``CSV_EXPORT`` inert. A level
        # holding nothing to escape is handed back as it is, so only a level
        # that really carries a formula label is rebuilt. A flat index may hold
        # the same label twice, so two labels escaping to one need no
        # factorizing here, unlike the levels of a MultiIndex.
        return level.map(escape_values) if needs_escaping(level) else level

    # Escape csv headers
    df = df.rename(columns=escape_values)

    # Escape by physical position: row labels and verbose column names can
    # repeat after pivot/flatten. Label-based assignment would overwrite every
    # matching cell. Keep numeric dtypes for pandas; explicitly format numbers
    # only in object columns, matching streaming CSV exports.
    decimal_separator = kwargs.get("decimal", ".")
    for column_position, (_, column) in enumerate(df.items()):
        if isinstance(column.dtype, pd.CategoricalDtype):
            # A categorical column is not a string dtype, so the branch below
            # skips it, but its categories can be strings and are written out
            # like any other cell. ``map`` escapes each category once and keeps
            # the column categorical; when two categories escape to the same
            # text it returns a plain column instead, which writes the same
            # values. ``map`` also re-infers the categories' dtype, which would
            # rewrite object categories holding no strings (a big integer as a
            # rounded float, a timestamp without its time), so a column is only
            # mapped when one of its categories needs escaping, as for the axis
            # levels below.
            if needs_escaping(column.cat.categories):
                df.isetitem(column_position, column.map(escape_values))
        elif pd.api.types.is_string_dtype(column.dtype):
            # Iterating a pandas 3 ``str`` column boxes every value on its way
            # out of the Arrow-backed array, which costs about as much as the
            # escaping itself; an object array hands over the same values
            # without it.
            formatted = (formatted_cells or {}).get(column_position)
            escaped = [
                value
                if formatted is not None
                and formatted[row]
                and isinstance(value, str)
                and _is_formatted_signed_number(value)
                else _escape_csv_cell(value, decimal_separator)
                for row, value in enumerate(column.to_numpy(dtype=object))
            ]
            df.isetitem(
                column_position,
                pd.Series(escaped, index=column.index, dtype=column.dtype),
            )

    # Row labels and axis names are written out whenever the caller asks for the
    # index, which both export paths do once post-processing has replaced the
    # range index: pivot_table_v2 promotes the row dimension's warehouse values
    # into index labels and the dimension name into ``index.name``. Escaping
    # happens after the cell loop so the labels ``.at`` addresses stay the ones
    # the frame was handed over with. Every level of a MultiIndex is covered;
    # the axis names are a separate attribute, hence the ``set_names``. This
    # mirrors the four places ``superset.utils.excel.quote_formulas`` covers
    # for the xlsx writer.
    index = df.index
    if isinstance(index, pd.MultiIndex):
        # Every row label is one of its level's distinct values, so a frame with
        # nothing to escape is recognised from ``levels`` without a pass over
        # the rows. The reverse does not hold: ``levels`` keeps values no row
        # uses any more, which a filter or a slice leaves behind.
        if any(needs_escaping(level) for level in index.levels):
            # Only a level carrying a formula label among its row labels is
            # rebuilt, and that is decided from the row labels rather than from
            # ``levels``, because the rebuild costs a level its dtype:
            # ``Index.map`` re-infers it, so a level of integers and nulls comes
            # back ``float64``, which writes an integer id as ``5.0`` and rounds
            # one past 2**53 to a different number. A stale ``levels`` entry
            # would pay that for a label the export does not contain, while a
            # level that does need rebuilding holds a string among its rows,
            # which keeps the re-inferred dtype ``object``.
            #
            # A sibling keeps its own values and codes, and with them its dtype.
            # ``escape_value`` prepends a quote, so two distinct labels can
            # escape to the same text. Mapping ``levels`` in place would keep
            # every label on its own row, since the mapping runs position for
            # position and the original codes go on pointing at the right
            # entries, but it can leave a level holding the same value twice,
            # and the levels of a ``MultiIndex`` have to be unique. Reading the
            # row values and factorizing folds a collision onto one code.
            rebuilt = [
                pd.factorize(row_values.map(escape_values))
                if needs_escaping(row_values := index.get_level_values(position))
                else (index.codes[position], level)
                for position, level in enumerate(index.levels)
            ]
            index = pd.MultiIndex(
                levels=[level for _, level in rebuilt],
                codes=[level_codes for level_codes, _ in rebuilt],
                names=index.names,
            )
    else:
        index = escape_axis_level(index)
    # Assigned onto the frame rather than through ``set_axis`` and
    # ``rename_axis``, which each return a copy of the data while
    # copy-on-write is off, for a change that only touches the axes. ``df`` is
    # already private, the ``rename`` above having copied it, so there is
    # nothing of the caller's to protect. ``set_names`` takes a list for a flat
    # index and a MultiIndex alike, so both branches converge on one assignment.
    df.index = index.set_names([escape_values(name) for name in index.names])
    df.columns = df.columns.set_names(
        [escape_values(name) for name in df.columns.names]
    )

    return df.to_csv(**_with_default_escapechar(kwargs))


def get_chart_csv_data(
    chart_url: str,
    auth_cookies: Optional[dict[str, str]] = None,
    timeout: Optional[float] = None,
) -> Optional[bytes]:
    content = None
    if auth_cookies:
        opener = urllib.request.build_opener()
        cookie_str = ";".join([f"{key}={val}" for key, val in auth_cookies.items()])
        opener.addheaders.append(("Cookie", cookie_str))
        # A missing timeout means the socket blocks forever when the Superset
        # webserver is unreachable, wedging the report schedule in WORKING.
        with closing(opener.open(chart_url, timeout=timeout)) as response:
            content = response.read()
            if response.getcode() != 200:
                raise URLError(response.getcode())
    if content:
        return content
    return None


def get_chart_dataframe(
    chart_url: str,
    auth_cookies: Optional[dict[str, str]] = None,
    timeout: Optional[float] = None,
) -> Optional[pd.DataFrame]:
    """Fetch chart JSON over GET and convert it to a notification table."""
    return chart_data_to_dataframe(get_chart_csv_data(chart_url, auth_cookies, timeout))


def _convert_temporal_columns(df: pd.DataFrame, coltypes: list[Any]) -> None:
    """Cast columns reported as TEMPORAL to datetime64[ms] in place."""
    if GenericDataType.TEMPORAL not in coltypes:
        return
    for i, coltype in enumerate(coltypes):
        if coltype == GenericDataType.TEMPORAL and i < len(df.columns):
            try:
                df.isetitem(i, df.iloc[:, i].astype("datetime64[ms]"))
            except (ValueError, TypeError, OverflowError) as err:
                logger.warning(
                    "Failed to parse column %s as datetime: %s",
                    df.columns[i],
                    err,
                )


def chart_data_to_dataframe(content: bytes | None) -> pd.DataFrame | None:
    """Convert chart-data JSON into the existing notification table representation."""
    if content is None:
        return None

    result: dict[str, Any] = json.loads(content.decode("utf-8"))
    results = result.get("result")
    if not results or not isinstance(results, list):
        return None
    query_result = results[0]
    data = query_result.get("data")
    if not data:
        return None

    df: pd.DataFrame = pd.DataFrame(data)
    if df.empty:
        return None

    if colnames := query_result.get("colnames", []):
        df.columns = pd.MultiIndex.from_tuples(
            tuple(colname) if isinstance(colname, (list, tuple)) else (colname,)
            for colname in colnames
        )

    _convert_temporal_columns(df, query_result.get("coltypes") or [])

    if indexnames := query_result.get("indexnames"):
        df.index = pd.MultiIndex.from_tuples(
            tuple(indexname) if isinstance(indexname, (list, tuple)) else (indexname,)
            for indexname in indexnames
        )

    return df

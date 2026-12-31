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
import io
import math
import numbers
import re
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Optional

import numpy as np
import pandas as pd

from superset.utils.core import GenericDataType

# Fixed, neutral timestamp applied to workbook document properties so that
# exported files do not carry an environment-specific generation time.
NEUTRAL_TIMESTAMP = datetime(2000, 1, 1)

# Document properties that are reset to empty values on export so that
# exported workbooks do not carry identifying information.
NEUTRAL_DOCUMENT_PROPERTIES: dict[str, Any] = {
    "title": "",
    "subject": "",
    "author": "",
    "manager": "",
    "company": "",
    "category": "",
    "keywords": "",
    "comments": "",
    "status": "",
    "created": NEUTRAL_TIMESTAMP,
}

# Leading characters that turn a cell into a formula in spreadsheet apps. Shared
# with the streaming writer (superset.utils.excel_streaming) so both export paths
# guard against the same formula-injection vectors.
FORMULA_PREFIXES = {"=", "+", "-", "@"}


def looks_like_formula(text: str) -> bool:
    """
    Whether ``text`` would go into a workbook, or be read back, as a formula.

    Leading whitespace is stripped first, then two forms are recognised. One is
    a first character in ``FORMULA_PREFIXES``. The other is an array formula:
    XlsxWriter's ``_write_token_as_string`` stores a string that starts with
    ``{=`` and ends with ``}`` as an array formula cell, and a first-character
    test cannot see it, since ``{`` also starts plain text such as JSON.
    """
    stripped = text.lstrip()
    return bool(stripped) and (
        stripped[0] in FORMULA_PREFIXES
        or (stripped.startswith("{=") and stripped.endswith("}"))
    )


def _quote_formula(value: Any) -> Any:
    """Prefix a string with a quote when it would parse as a formula.

    A string whose first character is ``=``, or one wrapped in ``{=`` and
    ``}``, is stored as a formula cell by the writer, so quoting it is what
    keeps a formula out of the workbook. Dropping the quote would put one in.
    ``looks_like_formula`` decides which strings those are.

    Leading whitespace is stripped before the prefix is read, so ``" =cmd"`` is
    quoted like ``"=cmd"``. That part is for consistency across the export paths
    rather than to stop the workbook evaluating it: whitespace in front of the
    prefix stops XlsxWriter recognising a formula at all, so the value is
    written as a plain string cell either way. The CSV writer
    (``_starts_like_spreadsheet_formula``) and the streaming writer both strip
    before reading the prefix, so without this the same cell exports quoted
    from two of the three paths and bare from this one. What the quote guards
    against there is how a downstream viewer or a re-import reads the text, not
    how XlsxWriter stored it.

    The value is quoted as it arrived rather than stripped, so the cell keeps
    whatever spacing came with it.
    """
    if not isinstance(value, str):
        return value
    return f"'{value}" if looks_like_formula(value) else value


def _drop_timezone(value: Any) -> Any:
    """
    Convert one tz-aware timestamp to a naive wall-clock value.

    Excel cannot store timezone offsets. ``tz_localize(None)`` keeps the
    calendar date and time shown in Explore; ``tz_convert(None)`` would shift
    the instant to UTC and can move the date by a day.
    """
    if isinstance(value, pd.Timestamp):
        return value.tz_localize(None) if value.tz is not None else value
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.replace(tzinfo=None)
    if isinstance(value, tuple):
        return tuple(_drop_timezone(item) for item in value)
    return value


def _naive_index(index: pd.Index) -> pd.Index:
    """Return ``index`` with timezone-aware timestamps made naive."""
    if isinstance(index, pd.RangeIndex):
        return index
    if isinstance(index, pd.DatetimeIndex) and index.tz is not None:
        return index.tz_localize(None)
    if isinstance(index, pd.MultiIndex):
        levels = [
            level.tz_localize(None)
            if isinstance(level, pd.DatetimeIndex) and level.tz is not None
            else level
            for level in index.levels
        ]
        index = index.set_levels(levels)
        return index.map(_drop_timezone)
    if not any(
        isinstance(label, (datetime, pd.Timestamp))
        and getattr(label, "tzinfo", None) is not None
        for label in index
    ):
        return index
    return index.map(_drop_timezone)


def strip_timezones_for_excel(df: pd.DataFrame) -> pd.DataFrame:
    """
    Make timestamps timezone-naive so ``DataFrame.to_excel`` can write them.

    Applied to values, column labels, and the row index (pivot exports place
    temporal group-bys on the index). The frame is copied so callers can reuse
    the original.
    """
    df = df.copy()
    df.index = _naive_index(df.index)
    if isinstance(df.columns, pd.MultiIndex) or any(
        isinstance(label, (datetime, pd.Timestamp)) for label in df.columns
    ):
        df.columns = _naive_index(df.columns)
    for position in range(len(df.columns)):
        series = df.iloc[:, position]
        if isinstance(series.dtype, pd.DatetimeTZDtype):
            df.isetitem(position, series.dt.tz_localize(None))
        elif pd.api.types.is_object_dtype(series.dtype):
            df.isetitem(position, series.map(_drop_timezone))
    return df


def quote_formulas(df: pd.DataFrame) -> pd.DataFrame:
    """Quote strings Excel would interpret as formulas.

    Update data cells in place and return a DataFrame with formula-like text
    also quoted in its column labels, index labels, and axis names.
    """
    for idx in range(len(df.columns)):
        series = df.iloc[:, idx]
        if isinstance(series.dtype, pd.CategoricalDtype):
            if any(
                isinstance(category, str) and looks_like_formula(category)
                for category in series.cat.categories
            ):
                df.isetitem(idx, series.map(_quote_formula))
        elif pd.api.types.is_object_dtype(series.dtype) or pd.api.types.is_string_dtype(
            series.dtype
        ):
            df.isetitem(idx, series.map(_quote_formula))

    df = df.rename(columns=_quote_formula, index=_quote_formula)
    return df.rename_axis(index=_quote_formula, columns=_quote_formula)


def _sheet_layout(df: pd.DataFrame, kwargs: Mapping[str, Any]) -> tuple[int, int, int]:
    """Return ``(first_data_column, first_data_row, last_data_row)`` (0-based)."""
    startrow = int(kwargs.get("startrow") or 0)
    startcol = int(kwargs.get("startcol") or 0)
    index_width = df.index.nlevels if kwargs.get("index", True) else 0
    header = kwargs.get("header", True)
    if header is False or header is None:
        header_rows = 0
    else:
        header_rows = getattr(df.columns, "nlevels", 1) or 1
    first_data_column = startcol + index_width
    first_data_row = startrow + header_rows
    last_data_row = first_data_row + max(len(df) - 1, 0)
    return first_data_column, first_data_row, last_data_row


def _is_excel_date(value: Any) -> bool:
    """True for a date or datetime pandas wrote with its own cell format."""
    return (
        isinstance(value, date) and not isinstance(value, bool) and value is not pd.NaT
    )


def without_empty_decimals(number_format: str, value: Any) -> str:
    """Drop optional decimals for a whole value, so Excel shows no bare point."""
    match = re.search(r"\.(#+)", number_format)
    if not match or isinstance(value, bool) or not isinstance(value, numbers.Real):
        return number_format
    scaled = value * 100 if "%" in number_format else value
    if round(scaled, len(match.group(1))) % 1:
        return number_format
    return re.sub(r"\.#+", "", number_format)


def _temporal_num_format(value: date, num_fmt: Optional[str]) -> str:
    """Excel date format for one cell: the column format, else the pandas default."""
    if num_fmt:
        return num_fmt
    if type(value) is date:
        return "YYYY-MM-DD"
    return "YYYY-MM-DD HH:MM:SS"


def _rewrite_whole_number_cells(
    writer: Any,
    worksheet: Any,
    series: pd.Series,
    column: int,
    first_data_row: int,
    num_fmt: Optional[str],
    align: Optional[str],
) -> None:
    """Restamp whole numbers with a format that has no empty decimals.

    The column format reaches every cell, so a whole value in an optional-digit
    column would show a trailing decimal point otherwise.
    """
    if not num_fmt or ".#" not in num_fmt:
        return
    formats: dict[str, Any] = {}
    for row_offset, value in enumerate(series):
        chosen = without_empty_decimals(num_fmt, value)
        if chosen == num_fmt:
            continue
        cell_format = formats.get(chosen)
        if cell_format is None:
            props: dict[str, str] = {"num_format": chosen}
            if align:
                props["align"] = align
            cell_format = writer.book.add_format(props)
            formats[chosen] = cell_format
        number = value.item() if hasattr(value, "item") else value
        worksheet.write_number(first_data_row + row_offset, column, number, cell_format)


def _rewrite_temporal_cells(
    writer: Any,
    worksheet: Any,
    series: pd.Series,
    column: int,
    first_data_row: int,
    num_fmt: Optional[str],
    align: Optional[str],
) -> None:
    """Restamp date cells. Their cell format hides a column format from xlsxwriter."""
    formats: dict[tuple[str, Optional[str]], Any] = {}
    for row_offset, value in enumerate(series):
        if not _is_excel_date(value):
            continue
        excel_value = (
            value.to_pydatetime() if isinstance(value, pd.Timestamp) else value
        )
        chosen = _temporal_num_format(excel_value, num_fmt)
        key = (chosen, align)
        cell_format = formats.get(key)
        if cell_format is None:
            props: dict[str, str] = {"num_format": chosen}
            if align:
                props["align"] = align
            cell_format = writer.book.add_format(props)
            formats[key] = cell_format
        worksheet.write_datetime(
            first_data_row + row_offset, column, excel_value, cell_format
        )


def _written_frame(
    df: pd.DataFrame, kwargs: Mapping[str, Any]
) -> tuple[pd.DataFrame, dict[int, int]]:
    """Return the frame pandas wrote and the ``df`` offset to sheet offset map.

    ``to_excel(columns=...)`` writes a subset, and possibly a reordering, of the
    frame, so an offset in ``df`` is not the offset it lands on. Rewriting a cell
    by the ``df`` offset would put one column's values under another's header.
    """
    columns = kwargs.get("columns")
    if columns is None:
        return df, {offset: offset for offset in range(len(df.columns))}
    written = df.loc[:, list(columns)]
    written_labels = list(written.columns)
    offsets = {
        offset: written_labels.index(label)
        for offset, label in enumerate(df.columns)
        if label in written_labels
    }
    return written, offsets


def _apply_column_format(
    writer: Any,
    worksheet: Any,
    series: pd.Series,
    column: int,
    first_data_row: int,
    num_fmt: Optional[str],
    align: Optional[str],
    fallback_num_fmt: Optional[str],
) -> None:
    """Format a column and restamp the cells whose format has to differ."""
    chosen = num_fmt or fallback_num_fmt
    props: dict[str, str] = {}
    if chosen:
        props["num_format"] = chosen
    if align:
        props["align"] = align
    if not props:
        return
    worksheet.set_column(column, column, None, writer.book.add_format(props))
    _rewrite_temporal_cells(
        writer, worksheet, series, column, first_data_row, chosen, align
    )
    _rewrite_whole_number_cells(
        writer, worksheet, series, column, first_data_row, chosen, align
    )


def _apply_data_bars(
    worksheet: Any,
    data_bars: Mapping[int, str],
    offsets: Mapping[int, int],
    first_data_column: int,
    first_data_row: int,
    last_data_row: int,
) -> None:
    for offset, color in data_bars.items():
        sheet_offset = offsets.get(int(offset))
        if sheet_offset is None:
            continue
        column = first_data_column + sheet_offset
        bar_color = color if str(color).startswith("#") else f"#{color}"
        worksheet.conditional_format(
            first_data_row,
            column,
            last_data_row,
            column,
            {"type": "data_bar", "bar_color": bar_color},
        )


def _apply_writer_formats(
    writer: Any,
    worksheet: Any,
    df: pd.DataFrame,
    kwargs: Mapping[str, Any],
    number_format: Optional[str],
    column_formats: Optional[Mapping[int, tuple[Optional[str], Optional[str]]]],
    data_bars: Optional[Mapping[int, str]],
) -> None:
    """Apply column number formats and data bars on the sheet just written."""
    written, offsets = _written_frame(df, kwargs)
    if float_format := kwargs.get("float_format"):
        # pandas rounds floats as it writes them, so restamp the rounded values
        written = written.map(
            lambda value: (
                float(float_format % value)
                if pd.api.types.is_float(value) and math.isfinite(value)
                else value
            )
        )
    first_data_column, first_data_row, last_data_row = _sheet_layout(written, kwargs)
    styled_columns = {
        offsets[offset] for offset in (column_formats or {}) if offset in offsets
    }
    if number_format:
        number_fmt = writer.book.add_format({"num_format": number_format})
        for offset in range(len(written.columns)):
            if offset in styled_columns:
                continue
            column = first_data_column + offset
            worksheet.set_column(column, column, None, number_fmt)
    for offset, (num_fmt, align) in (column_formats or {}).items():
        sheet_offset = offsets.get(int(offset))
        if sheet_offset is None:
            continue
        _apply_column_format(
            writer,
            worksheet,
            written.iloc[:, sheet_offset],
            first_data_column + sheet_offset,
            first_data_row,
            num_fmt,
            align,
            number_format,
        )
    if data_bars and len(written):
        _apply_data_bars(
            worksheet,
            data_bars,
            offsets,
            first_data_column,
            first_data_row,
            last_data_row,
        )


# ``DataFrame.to_excel`` arguments the direct body writer reproduces. Any other
# argument (a configured ``EXCEL_EXPORT`` such as ``float_format``,
# ``startrow`` or ``freeze_panes``) is left to pandas.
_DIRECT_WRITE_KWARGS = frozenset({"index", "sheet_name", "na_rep", "inf_rep"})

# ``ExcelFormatter.max_rows`` / ``max_cols``: pandas refuses a larger frame, so
# such frames go through pandas to raise its own error.
_EXCEL_MAX_ROWS = 2**20
_EXCEL_MAX_COLS = 2**14


def _writes_body_directly(df: pd.DataFrame, kwargs: Mapping[str, Any]) -> bool:
    """
    Whether ``_write_frame`` can write ``df`` instead of ``DataFrame.to_excel``.

    That covers the shape chart downloads use: one header row and no index
    column. Index columns (pivot exports) and multi-level headers keep
    the pandas writer, which merges and styles those cells.
    """
    sheet_name = kwargs.get("sheet_name", "Sheet1")
    return (
        set(kwargs) <= _DIRECT_WRITE_KWARGS
        # xlsxwriter renames a blank sheet, so the data cells would have no
        # sheet to go to under the name given.
        and isinstance(sheet_name, str)
        and bool(sheet_name)
        and not kwargs.get("index", True)
        and not isinstance(df.columns, pd.MultiIndex)
        and len(df) <= _EXCEL_MAX_ROWS
        and len(df.columns) <= _EXCEL_MAX_COLS
    )


class _BodyWriter:  # pylint: disable=too-few-public-methods
    """
    Write data cells the way ``DataFrame.to_excel`` does, column by column.

    ``to_excel`` builds an ``ExcelCell`` object, a JSON style key and a format
    lookup for every cell before handing it to xlsxwriter, which costs about as
    much as xlsxwriter's own work on a large export. This writer makes the same
    xlsxwriter calls with the same values and formats (``ExcelFormatter``
    ``_format_value`` followed by ``ExcelWriter._value_with_fmt``), so the
    workbook is unchanged, and it uses the typed xlsxwriter methods directly
    for the common cell types.

    It relies on the workbook ``df_to_excel`` creates: ``strings_to_urls`` is
    off and ``strings_to_numbers`` is left at its default (off), so any string
    that xlsxwriter would not read as a formula is written as a plain string.
    """

    def __init__(self, writer: Any, worksheet: Any, na_rep: str, inf_rep: str) -> None:
        self._writer = writer
        self._worksheet = worksheet
        self._na_rep = na_rep
        self._inf_rep = inf_rep
        self._num_formats: dict[str, Any] = {}

    def _num_format(self, num_format: str) -> Any:
        # pandas creates one format per number format string on first use.
        if num_format not in self._num_formats:
            self._num_formats[num_format] = self._writer.book.add_format(
                {"num_format": num_format}
            )
        return self._num_formats[num_format]

    def _formatted_value(self, value: Any) -> Any:
        """Missing and infinite values as ``ExcelFormatter._format_value``."""
        if pd.api.types.is_scalar(value) and pd.isna(value):
            value = self._na_rep
        elif pd.api.types.is_float(value) and math.isinf(value):
            value = self._inf_rep if value > 0 else f"-{self._inf_rep}"
        if getattr(value, "tzinfo", None) is not None:
            raise ValueError(
                "Excel does not support datetimes with "
                "timezones. Please ensure that datetimes "
                "are timezone unaware before writing to Excel."
            )
        return value

    def _cell_value(self, value: Any) -> tuple[Any, Optional[str]]:
        """
        The value and number format ``DataFrame.to_excel`` writes for ``value``:
        ``ExcelFormatter._format_value``, then ``ExcelWriter._value_with_fmt``.
        """
        value = self._formatted_value(value)
        if pd.api.types.is_integer(value):
            return int(value), None
        if pd.api.types.is_float(value):
            return float(value), None
        if pd.api.types.is_bool(value):
            return bool(value), None
        if isinstance(value, Decimal):
            return Decimal(value), None
        if isinstance(value, datetime):
            return value, self._writer.datetime_format
        if isinstance(value, date):
            return value, self._writer.date_format
        if isinstance(value, timedelta):
            return value.total_seconds() / 86400, "0"
        return str(value), None

    def _write_value(self, row: int, col: int, value: Any) -> None:
        """Write one cell exactly as ``DataFrame.to_excel`` would."""
        value, num_format = self._cell_value(value)
        cell_format = self._num_format(num_format) if num_format else None
        self._worksheet.write(row, col, value, cell_format)

    def write_column(self, col: int, first_row: int, series: pd.Series) -> None:
        """Write ``series`` down column ``col``, starting at ``first_row``."""
        rows = range(first_row, first_row + len(series))
        values = series.tolist()
        kind = series.dtype.kind if isinstance(series.dtype, np.dtype) else None
        if kind in ("i", "u"):
            write_number = self._worksheet.write_number
            for row, value in zip(rows, values, strict=True):
                write_number(row, col, value)
        elif kind == "b":
            write_boolean = self._worksheet.write_boolean
            for row, value in zip(rows, values, strict=True):
                write_boolean(row, col, value)
        else:
            self._write_mixed_column(col, rows, values)

    def _write_mixed_column(self, col: int, rows: range, values: list[Any]) -> None:
        """
        Write object, string, float and every other column, checking each
        value's type, so a column mixing strings, numbers and nulls (``str``
        columns hold NaN for nulls, ``apply_column_types`` leaves numbers in
        object columns) still takes the typed calls.
        """
        write = self._worksheet.write
        write_number = self._worksheet.write_number
        write_string = self._worksheet.write_string
        write_value = self._write_value
        for row, value in zip(rows, values, strict=True):
            value_type = type(value)
            if value_type is str:
                # An empty string is a blank cell without a format, which
                # xlsxwriter skips; "=" and "{=...}" go through ``write`` to
                # get the formula handling ``to_excel`` gets.
                if value and value[0] != "=" and value[0] != "{":
                    write_string(row, col, value)
                elif value:
                    write(row, col, value)
            elif (value_type is float and math.isfinite(value)) or value_type is int:
                write_number(row, col, value)
            else:
                write_value(row, col, value)


def _write_frame(writer: Any, df: pd.DataFrame, kwargs: Mapping[str, Any]) -> None:
    """
    Write ``df`` to ``writer`` as ``df.to_excel(writer, **kwargs)`` would.

    pandas writes the header row, so its styling stays pandas' own; the data
    cells are written by ``_BodyWriter``. Only call this when
    ``_writes_body_directly`` holds.
    """
    sheet_name = kwargs.get("sheet_name", "Sheet1")
    df.iloc[:0].to_excel(writer, **kwargs)
    worksheet = writer.book.get_worksheet_by_name(sheet_name)
    body = _BodyWriter(
        writer,
        worksheet,
        na_rep=kwargs.get("na_rep", ""),
        inf_rep=kwargs.get("inf_rep", "inf"),
    )
    # Column by column, like ``ExcelFormatter``, so strings enter the shared
    # string table in the same order.
    for col in range(len(df.columns)):
        body.write_column(col, 1, df.iloc[:, col])


def df_to_excel(
    df: pd.DataFrame,
    number_format: Optional[str] = None,
    *,
    column_formats: Optional[Mapping[int, tuple[Optional[str], Optional[str]]]] = None,
    data_bars: Optional[Mapping[int, str]] = None,
    **kwargs: Any,
) -> Any:
    """
    Serialize a DataFrame to an xlsx workbook.

    :param number_format: optional Excel format code applied to the data
           columns, e.g. ``"0.0%"``. Applying it as a cell format rather than
           writing formatted text keeps the underlying value numeric, so the
           spreadsheet still sums and charts it.
    :param column_formats: optional per data-column ``(num_format, alignment)``
           keyed by the DataFrame column offset. Applied while writing so large
           exports do not reload the workbook.
    :param data_bars: optional per data-column data-bar color (``#RRGGBB``),
           keyed the same way as ``column_formats``.
    """
    output = io.BytesIO()

    # make sure formulas are quoted, to prevent malicious injections
    df = quote_formulas(strip_timezones_for_excel(df))

    # pylint: disable=abstract-class-instantiated
    # write URL-like text as plain strings, not links (see StreamingXlsxWriter)
    with pd.ExcelWriter(
        output,
        engine="xlsxwriter",
        engine_kwargs={"options": {"strings_to_urls": False}},
    ) as writer:
        if _writes_body_directly(df, kwargs):
            _write_frame(writer, df, kwargs)
        else:
            df.to_excel(writer, **kwargs)

        if writer.sheets and (number_format or column_formats or data_bars):
            _apply_writer_formats(
                writer,
                next(iter(writer.sheets.values())),
                df,
                kwargs,
                number_format,
                column_formats,
                data_bars,
            )

        # Reset workbook document properties so the exported file does not
        # carry identifying details (authoring info, generation timestamps).
        writer.book.set_properties(NEUTRAL_DOCUMENT_PROPERTIES)

    return output.getvalue()


def _large_number_as_text(value: Any) -> Any:
    """
    Return numbers Excel cannot hold exactly as text, everything else unchanged.

    NumPy integers are boxed to Python integers first: ``abs`` of the NumPy
    minimum would overflow and ``str`` of a rounded float would lose digits.
    Decimals are rendered from their exact digits for the same reason:
    ``str`` of the float64 rounding of a Decimal is already corrupted
    (9007199254740993 becomes "9007199254740992.0").
    """
    if isinstance(value, np.integer):
        value = int(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            # NaN stays a blank cell; infinities become text, matching the
            # float path below.
            return format(value, "f") if value.is_infinite() else value
        # Excel stores 15 significant digits: a Decimal beyond that, or
        # beyond the 10**15 magnitude bound used for integers, keeps its
        # exact digits as fixed-point text. The rest become numeric cells.
        # Count normalized digits so insignificant trailing zeros added
        # by a column's scale (e.g. DECIMAL(18, 6)) do not tip an exactly
        # representable value into text.
        if abs(value) > 10**15 or len(value.normalize().as_tuple().digits) > 15:
            return format(value, "f")
        as_float = float(value)
        # Magnitudes below the float64 normal range underflow to 0.0 or
        # lose significant digits as subnormals; a numeric cell would
        # silently change the value, so keep those exact as text too.
        if value != 0 and (
            as_float == 0.0 or Decimal(format(as_float, ".15g")) != value
        ):
            return format(value, "f")
        return as_float
    if isinstance(value, (int, float)) and abs(value) > 10**15:
        return str(value)
    return value


def apply_column_types(
    df: pd.DataFrame, column_types: list[GenericDataType]
) -> pd.DataFrame:
    """
    Applies the column types to the dataframe to prepare for an excel export.

    Timezone-aware ``datetime64`` columns are made naive here so Excel stores
    them as dates rather than strings. Object-dtype timestamps, indexes, and
    headers are stripped later by ``strip_timezones_for_excel`` inside
    ``df_to_excel``.

    :param df: The dataframe to apply the column types to
    :param column_types: The types of the columns
    :return: The dataframe with the column types applied
    """
    # Columns are addressed by position for the same reason as in
    # ``quote_formulas``: duplicate column labels make ``df[label]`` return a
    # DataFrame, and ``DataFrame`` has no ``dtype``. Slicing column_types keeps
    # the lenient pairing the previous ``zip(..., strict=False)`` provided.
    for idx, column_type in enumerate(column_types[: len(df.columns)]):
        series = df.iloc[:, idx]
        if column_type == GenericDataType.NUMERIC:
            try:
                # Object columns of integers already hold exact Python (or NumPy)
                # integers, including values beyond int64 that ``to_numeric``
                # would round to float64 when the column has nulls: leave them.
                # Decimal columns (NUMERIC/DECIMAL query results) are exact
                # for the same reason: ``to_numeric`` would round them to
                # float64 before ``_large_number_as_text`` can preserve the
                # digits Excel cannot hold.
                if not (
                    series.dtype == object
                    and pd.api.types.infer_dtype(series, skipna=True)
                    in ("integer", "decimal")
                ):
                    # Nullable integers retain exact values alongside blank
                    # totals. Convert to object before apply, which would
                    # otherwise coerce nullable integers through float64 during
                    # scalar mapping.
                    series = pd.to_numeric(
                        series, dtype_backend="numpy_nullable"
                    ).astype(object)
                # if the number is too large, convert it to a string
                # Excel does not support numbers larger than 10^15
                series = series.apply(_large_number_as_text)
            except (TypeError, ValueError):
                # ``to_numeric`` raises TypeError for values it cannot
                # interpret at all (e.g. lists); fall back to text either way.
                series = series.astype(str)
        elif isinstance(series.dtype, pd.DatetimeTZDtype):
            # Excel has no timezone type. Keep the wall-clock components so
            # the cell stays a date/time instead of a formatted string.
            series = series.dt.tz_localize(None)
        else:
            # Object-dtype tz-aware values (e.g. mixed columns holding
            # individual Timestamp/datetime objects) are handled by
            # ``strip_timezones_for_excel``, which every ``df_to_excel`` call
            # already runs -- doing the same ``_drop_timezone`` scan here
            # would just walk every object column twice.
            continue
        # ``isetitem`` replaces the column at that position, which is both
        # unambiguous under duplicate labels and free of the in-place dtype
        # casting that ``iloc`` assignment attempts.
        df.isetitem(idx, series)
    return df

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
Map Explore d3 number/time formats onto Excel cell formats after a workbook
has been written.

The export path keeps values numeric (JSON reports stringify them). This module
only changes how Excel *displays* those values so the sheet matches the chart.
"""

from __future__ import annotations

import io
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import pandas as pd
from flask import current_app
from openpyxl.reader.excel import load_workbook
from openpyxl.styles import Alignment

from superset.utils.core import get_metric_names
from superset.utils.excel import without_empty_decimals
from superset.utils.number_format import AUTO_CURRENCY, LEGACY_FORMAT_SHIMS

# Same grammar as ``superset.utils.number_format.D3_FORMAT_RE``.
D3_FORMAT_RE = re.compile(
    r"^(?:(.)?([<>=^]))?([+\-( ])?([$#])?(0)?(\d+)?(,)?(?:\.(\d+))?(~)?([a-z%])?$",
    re.IGNORECASE,
)
SMART_NUMBER = "SMART_NUMBER"
SMART_NUMBER_SIGNED = "SMART_NUMBER_SIGNED"
# What the chart uses for a percentage metric without a format of its own
PERCENT_3_POINT = ",.3%"

ALLOWED_ALIGNMENTS = frozenset({"left", "center", "right"})

# strftime tokens used by Table/Pivot time format controls → Excel format codes.
_STRFTIME_TO_EXCEL = {
    "%Y": "yyyy",
    "%y": "yy",
    "%m": "mm",
    "%d": "dd",
    "%H": "hh",
    "%I": "hh",
    "%M": "mm",
    "%S": "ss",
    "%p": "AM/PM",
    "%b": "mmm",
    "%B": "mmmm",
}

_CURRENCY_EXCEL_SYMBOL = {
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "JPY": "¥",
    "CNY": "¥",
    "INR": "₹",
    "RUB": "₽",
    "MXN": "MX$",
}


@dataclass(frozen=True)
class ExcelColumnDisplay:
    """Display options for one exported column, keyed by header text."""

    number_format: str | None = None
    alignment: str | None = None


def _normalize_d3_format(
    d3_format: str | None,
    currency: Mapping[str, Any] | None,
) -> str | None:
    """Apply the frontend's legacy format shims to a d3-format specifier."""
    # The frontend replaces deprecated or mistyped formats before rendering, so
    # apply the same substitution to match what the chart shows.
    if not d3_format:
        return d3_format
    if currency and currency.get("symbol"):
        # The chart drops ``$`` before the lookup when a currency is set
        d3_format = d3_format.replace("$", "")
    return LEGACY_FORMAT_SHIMS.get(d3_format, d3_format)


def d3_number_to_excel(
    d3_format: str | None,
    currency: Mapping[str, Any] | None = None,
) -> str | None:
    """
    Translate a d3-format specifier into an Excel ``numFmt``.

    SMART_NUMBER / SI (``s``) have no Excel equivalent and return ``None`` so
    the cell stays General. Unknown specifiers also return ``None``. No type
    and ``g`` count significant digits, so they use General too, unless the
    format groups thousands, which General cannot do.
    """
    d3_format = _normalize_d3_format(d3_format, currency)
    if not d3_format or d3_format in {SMART_NUMBER, SMART_NUMBER_SIGNED}:
        return _currency_excel_format("#,##0.00", currency) if currency else None

    stripped = d3_format.replace("$", "")
    match = D3_FORMAT_RE.fullmatch(stripped)
    if not match:
        return None

    comma, precision, ntype = match.group(7), match.group(8), (match.group(10) or "f")
    ntype = ntype.lower()
    # ``s``/``e`` have no Excel equivalent. ``n`` and ``r`` count significant
    # digits (``n`` also groups by locale); a fixed decimal format would show
    # the wrong grouping and precision, so leave the cell General.
    if ntype in {"s", "e", "n", "r"}:
        return None

    digits = (
        int(precision) if precision is not None else (0 if ntype in {"d", "i"} else 2)
    )
    # ``~`` trims trailing zeros in d3. ``#`` is Excel's optional digit, where
    # ``0`` would force them back. Only for fixed-decimal types, where precision
    # counts decimal places.
    trim = bool(match.group(9)) and precision is not None and ntype in {"f", "%"}
    decimals = "" if digits == 0 else "." + (("#" if trim else "0") * digits)
    grouped = "#,##0" if comma else "0"
    body = f"{grouped}{decimals}"
    if (match.group(10) is None or ntype == "g") and not comma:
        # d3 reads no type as ".12~g". Excel has no significant-digit format,
        # so show the full value instead of rounding it to fixed decimals.
        body = "General"

    if ntype == "%":
        body = f"{body}%"

    if "$" in d3_format and not (currency and currency.get("symbol")):
        # d3 takes the symbol from D3_FORMAT, and a set currency replaces it
        symbols = current_app.config["D3_FORMAT"].get("currency", ["$", ""])
        prefix, suffix = (f'"{text}"' if text else "" for text in symbols)
        body = f"{prefix}{body}{suffix}"

    sign = match.group(3)
    if sign == "+":
        body = f"+{body};-{body}"
    elif sign == "(":
        body = f"{body};({body})"

    return _currency_excel_format(body, currency)


def _quote_excel_literal(text: str) -> str:
    """Quote the text of a date format, where Excel reads bare letters as codes."""
    return re.sub(
        r'[^ \-/:.,"]+|"',
        lambda match: '\\"' if match.group() == '"' else f'"{match.group()}"',
        text,
    )


def d3_time_to_excel(d3_time_format: str | None) -> str | None:
    """Translate a Python/d3 strftime string into an Excel date format."""
    if not d3_time_format or "%" not in d3_time_format:
        return None
    if "local!" in d3_time_format:
        # The viewer's time zone is not known here
        return None
    excel = ""
    for part in re.findall(r"%.?|[^%]+", d3_time_format, re.DOTALL):
        if not part.startswith("%"):
            excel += _quote_excel_literal(part)
        elif part in _STRFTIME_TO_EXCEL:
            excel += _STRFTIME_TO_EXCEL[part]
        else:
            return None
    return excel


def detected_currency_from_frame(
    df: pd.DataFrame,
    form_data: Mapping[str, Any],
    verbose_map: Mapping[str, Any] | None = None,
) -> str | None:
    """Single ISO code from the dataset currency column, or None when mixed."""
    raw = form_data.get("currency_code_column")
    if not isinstance(raw, str) or not raw:
        return None
    names = _sheet_headers_for_column(raw, verbose_map)
    column = next((name for name in names if name in df.columns), None)
    if column is None or (df.columns == column).sum() > 1:
        return None
    from superset.utils.currency import detect_currency_from_df

    return detect_currency_from_df(df, column)


def _resolved_currency(
    currency: Mapping[str, Any] | None,
    detected_currency: str | None,
) -> Mapping[str, Any] | None:
    """Replace an ``AUTO`` symbol with the single currency detected for the query."""
    if not isinstance(currency, dict):
        return None
    if currency.get("symbol") != "AUTO":
        return currency
    from superset.utils.number_format import resolve_auto_currency

    return resolve_auto_currency(dict(currency), detected_currency)


def _drop_unresolved_auto(
    currency: Mapping[str, Any] | None,
) -> Mapping[str, Any] | None:
    """Drop an unresolved ``AUTO`` currency: the chart then uses the plain formatter."""
    if currency and currency.get("symbol") == AUTO_CURRENCY:
        return None
    return currency


def _currency_excel_format(number_body: str, currency: Mapping[str, Any] | None) -> str:
    """Prefix or suffix an Excel currency symbol onto a numeric format body."""
    if not currency:
        return number_body
    code = str(currency.get("symbol") or "")
    if not code or code == "AUTO":
        return number_body
    symbol = _CURRENCY_EXCEL_SYMBOL.get(code, code)
    quoted = f'"{symbol}"'
    # Excel formats negatives with the section after ";", so each one needs it
    sections = number_body.split(";")
    if str(currency.get("symbolPosition") or "prefix").lower() == "suffix":
        return ";".join(f"{section}{quoted}" for section in sections)
    return ";".join(f"{quoted}{section}" for section in sections)


def metric_currency_formats(
    datasource_data: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """Map metric names to their saved currency; a metric's own currency wins."""
    stored = datasource_data.get("currency_formats") or datasource_data.get(
        "currencyFormats"
    )
    currency_formats: dict[str, dict[str, Any]] = (
        {
            metric: currency
            for metric, currency in stored.items()
            if isinstance(metric, str) and isinstance(currency, dict)
        }
        if isinstance(stored, dict)
        else {}
    )
    currency_formats.update(
        {
            metric["metric_name"]: metric["currency"]
            for metric in datasource_data.get("metrics") or []
            if isinstance(metric, dict)
            and isinstance(metric.get("metric_name"), str)
            and isinstance(metric.get("currency"), dict)
            and metric["currency"].get("symbol")
        }
    )
    return currency_formats


def attach_datasource_formats(
    form_data: Mapping[str, Any],
    datasource_data: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Copy dataset number/currency formats when the chart payload omitted them."""
    merged = dict(form_data)
    if not datasource_data:
        return merged
    if not merged.get("columnFormats") and not merged.get("column_formats"):
        column_formats = datasource_data.get("column_formats") or datasource_data.get(
            "columnFormats"
        )
        if column_formats:
            merged["columnFormats"] = column_formats
    if not merged.get("currencyFormats") and not merged.get("currency_formats"):
        currency_formats = metric_currency_formats(datasource_data)
        if currency_formats:
            merged["currencyFormats"] = currency_formats
    if "currency_code_column" not in merged:
        code_column = datasource_data.get("currency_code_column")
        if isinstance(code_column, str) and code_column:
            merged["currency_code_column"] = code_column
    return merged


def _header_aliases(header: str, verbose_map: Mapping[str, Any] | None) -> list[str]:
    """Config keys for an exported header.

    After ``get_data`` renames columns, the header is a verbose label. The raw
    column that maps to it comes first, so a label that equals another column's
    raw name does not pick up that column's format. A header that was not
    renamed still matches itself, then its verbose label.
    """
    if not verbose_map:
        return [header]
    sources = [
        str(raw)
        for raw, label in verbose_map.items()
        if str(label) == header and str(raw) != header
    ]
    if sources:
        aliases: list[str] = []
        for raw in sources:
            if raw not in aliases:
                aliases.append(raw)
        # The verbose label is a config key only when it is not another column.
        if header not in verbose_map and header not in aliases:
            aliases.append(header)
        return aliases
    aliases = [header]
    verbose = verbose_map.get(header)
    if verbose is not None and str(verbose) not in aliases:
        aliases.append(str(verbose))
    return aliases


def _sheet_headers_for_column(
    column: str, verbose_map: Mapping[str, Any] | None
) -> list[str]:
    """Exported headers whose source column is ``column``.

    ``_header_aliases`` maps a header back to its source. A verbose label that
    equals another column's raw name belongs to that other column, so it is
    not listed here.
    """
    if not verbose_map:
        return [column]
    candidates = [column]
    verbose = verbose_map.get(column)
    if verbose is not None and str(verbose) not in candidates:
        candidates.append(str(verbose))
    for raw, label in verbose_map.items():
        for name in (str(raw), str(label)):
            if name not in candidates:
                candidates.append(name)
    owned = [
        name
        for name in candidates
        if _header_aliases(name, verbose_map)[:1] == [column]
    ]
    return owned or [column]


def _first_mapped_value(mapping: Mapping[str, Any], aliases: list[str]) -> Any | None:
    """Return the first alias present in ``mapping``, else None."""
    for name in aliases:
        if name in mapping:
            return mapping[name]
    return None


def styles_from_table_form_data(
    column_headers: list[Any],
    form_data: Mapping[str, Any],
    verbose_map: Mapping[str, Any] | None = None,
    detected_currency: str | None = None,
) -> dict[str, ExcelColumnDisplay]:
    """Build header → display map from Table ``column_config`` and dataset formats."""
    column_config = form_data.get("column_config") or {}
    if not isinstance(column_config, dict):
        column_config = {}
    column_formats = form_data.get("columnFormats") or form_data.get("column_formats")
    if not isinstance(column_formats, dict):
        column_formats = {}
    currency_formats = form_data.get("currencyFormats") or form_data.get(
        "currency_formats"
    )
    if not isinstance(currency_formats, dict):
        currency_formats = {}
    verbose_map = verbose_map or (
        form_data.get("verbose_map")
        if isinstance(form_data.get("verbose_map"), dict)
        else None
    )
    labels = verbose_map or {}
    # The export has renamed the columns to their labels, so match on those
    percent_metrics = {
        str(labels.get(f"%{name}", f"%{name}"))
        for name in get_metric_names(form_data.get("percent_metrics"))
    }
    # Styles are set per header, so skip one that a regular metric also has
    percent_metrics -= {
        str(labels.get(name, name))
        for name in get_metric_names(form_data.get("metrics"))
    }

    styles: dict[str, ExcelColumnDisplay] = {}
    for header_value in column_headers:
        header = str(header_value)
        aliases = _header_aliases(header, verbose_map)
        config: dict[str, Any] = {}
        for name in aliases:
            candidate = column_config.get(name)
            if isinstance(candidate, dict):
                config = candidate
                break
        alignment = config.get("horizontalAlign")
        alignment = (
            alignment.lower()
            if isinstance(alignment, str) and alignment.lower() in ALLOWED_ALIGNMENTS
            else None
        )
        currency = config.get("currencyFormat")
        if not isinstance(currency, dict) or not currency.get("symbol"):
            saved_currency = _first_mapped_value(currency_formats, aliases)
            currency = saved_currency if isinstance(saved_currency, dict) else None
        # Table's CurrencyFormatter strips ``$`` even for an unresolved AUTO,
        # so only Pivot falls back to the plain formatter.
        currency = _resolved_currency(currency, detected_currency)
        d3_number = config.get("d3NumberFormat") or _first_mapped_value(
            column_formats, aliases
        )
        if header in percent_metrics:
            # The chart gives these a default format and no currency
            currency = None
            d3_number = d3_number or PERCENT_3_POINT
        number_format = d3_number_to_excel(
            d3_number if isinstance(d3_number, str) else None, currency
        ) or d3_time_to_excel(config.get("d3TimeFormat"))
        if number_format or alignment:
            styles[header] = ExcelColumnDisplay(
                number_format=number_format, alignment=alignment
            )
    return styles


def _pivot_metric_format(header: str, column_formats: Mapping[str, Any]) -> Any:
    """Per-metric format for a flattened pivot header.

    An exact header wins. Otherwise the longest prefix or suffix wins, so
    ``SUM(num)`` is not claimed by a shorter metric ``num``.
    """
    if header in column_formats:
        return column_formats[header]
    best_fmt: Any = None
    best_len = -1
    for metric, fmt in column_formats.items():
        if not isinstance(metric, str) or not metric:
            continue
        if header.endswith(metric) or header.startswith(metric):
            if len(str(metric)) > best_len:
                best_fmt = fmt
                best_len = len(metric)
    return best_fmt


def styles_from_pivot_form_data(
    column_headers: list[Any],
    form_data: Mapping[str, Any],
    detected_currency: str | None = None,
) -> dict[str, ExcelColumnDisplay]:
    """
    Apply ``valueFormat`` / per-metric ``columnFormats`` to pivoted headers.

    Flattened export headers are ``" ".join(levels)``, so a metric name is
    matched when it is the header or appears as a suffix/prefix token.
    """
    value_format = form_data.get("valueFormat") or form_data.get("number_format")
    column_formats = form_data.get("columnFormats") or {}
    currency = form_data.get("currencyFormat") or form_data.get("currency_format")
    currency = currency if isinstance(currency, dict) else None
    currency = _drop_unresolved_auto(_resolved_currency(currency, detected_currency))

    styles: dict[str, ExcelColumnDisplay] = {}
    for header in column_headers:
        text = str(header)
        d3 = None
        if isinstance(column_formats, dict):
            d3 = _pivot_metric_format(text, column_formats)
        d3 = d3 or value_format
        excel_fmt = d3_number_to_excel(d3, currency)
        if excel_fmt:
            styles[text] = ExcelColumnDisplay(number_format=excel_fmt)
    return styles


_NUMERIC_CELL_TYPES = frozenset({"n", "f"})


def refresh_sheet_bounds(sheet: Any) -> None:
    """Drop a stale used-range so max_row/max_column match written cells."""
    reset = getattr(sheet, "reset_dimensions", None)
    if callable(reset):
        reset()
        return
    sheet._max_row = None  # noqa: SLF001
    sheet._max_column = None  # noqa: SLF001


def stamp_column_display(
    sheet: Any,
    styles_by_header: Mapping[str, ExcelColumnDisplay],
    header_rows: int = 1,
    index_columns: int = 0,
) -> None:
    """Stamp number formats and alignment onto data cells of an open sheet.

    The first ``index_columns`` columns hold dimensions and are left alone, even
    when one shares its header with a metric.
    """
    if not styles_by_header:
        return
    header_row = max(header_rows, 1)
    for col_idx in range(index_columns + 1, sheet.max_column + 1):
        header_label = ""
        for row in range(header_row, 0, -1):
            value = sheet.cell(row=row, column=col_idx).value
            if value not in (None, ""):
                header_label = str(value)
                break
        style = styles_by_header.get(header_label)
        if style is None:
            continue
        alignment = Alignment(horizontal=style.alignment) if style.alignment else None
        for row in range(header_row + 1, sheet.max_row + 1):
            cell = sheet.cell(row=row, column=col_idx)
            if style.number_format and (
                cell.data_type in _NUMERIC_CELL_TYPES
                or isinstance(cell.value, (int, float, datetime, date))
            ):
                cell.number_format = without_empty_decimals(
                    style.number_format, cell.value
                )
            if alignment is not None:
                cell.alignment = alignment


def apply_column_display(
    workbook_bytes: bytes,
    styles_by_header: Mapping[str, ExcelColumnDisplay],
    header_rows: int = 1,
) -> bytes:
    """Stamp number formats and alignment onto data cells of the first sheet."""
    if not styles_by_header:
        return workbook_bytes

    workbook = load_workbook(io.BytesIO(workbook_bytes))
    sheet = workbook.active
    # xlsxwriter often omits a complete dimension; without this, only the
    # header row is visible to openpyxl and data cells stay unstyled.
    refresh_sheet_bounds(sheet)
    stamp_column_display(sheet, styles_by_header, header_rows)
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()

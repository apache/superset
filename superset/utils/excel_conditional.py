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
"""Stamp Explore Table / Pivot Table v2 highlights onto an Excel workbook.

Explore paints matching cells in the browser. Chart XLSX download is written
in ``QueryContextProcessor.get_data`` before client post-processing, so this
module is applied there as well as on the reports path.

Rules from ``form_data["conditional_formatting"]`` become native Excel
conditional formatting (formula / color scale / data bar).
``columnFormatting`` paints a different column (or the entire row) from
the column named in ``column``. When ``show_cell_bars`` is on, numeric
columns still get data bars so the download matches the Table chart's
default gradient; a rule on another column does not suppress them.
Per-column ``column_config.showCellBars`` overrides the global checkbox
the same way Explore does.
"""

from __future__ import annotations

import io
import logging
import operator
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any, Optional

import pandas as pd
from openpyxl import load_workbook
from openpyxl.formatting.rule import ColorScaleRule, DataBarRule, FormulaRule
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.workbook import Workbook
from openpyxl.worksheet.worksheet import Worksheet

from superset.constants import SHOW_VALUES_AS_PERCENT_MODES
from superset.utils.core import get_column_names, get_metric_names
from superset.utils.excel_display import (
    _header_aliases,
    _sheet_headers_for_column,
    detected_currency_from_frame,
    ExcelColumnDisplay,
    refresh_sheet_bounds,
    stamp_column_display,
    styles_from_pivot_form_data,
    styles_from_table_form_data,
)

logger = logging.getLogger(__name__)

# Above this row count the download keeps xlsxwriter formats and data bars
# and does not reload the workbook in openpyxl.
OPENPYXL_POLISH_MAX_ROWS = 50_000

# Table charts that share the same form-data keys (column_config,
# conditional_formatting, show_cell_bars, color_pn): the legacy Table and the
# AG Grid table.
TABLE_VIZ_TYPES = frozenset({"table", "ag-grid-table"})
STYLED_VIZ_TYPES = TABLE_VIZ_TYPES | {"pivot_table_v2"}

# Theme tokens used by Table / Pivot Table v2 pickers, plus CSS names.
_NAMED_COLORS = {
    "success": "52C41A",
    "warning": "FAAD14",
    "error": "FF4D4F",
    "red": "FF4D4F",
    "green": "52C41A",
    "blue": "1890FF",
    "yellow": "FAAD14",
    "orange": "FA8C16",
    "purple": "722ED1",
    "cyan": "13C2C2",
    "colorsuccess": "52C41A",
    "colorwarning": "FAAD14",
    "colorerror": "FF4D4F",
    "colorsuccessbg": "F6FFED",
    "colorwarningbg": "FFFBE6",
    "colorerrorbg": "FFF2F0",
}

_CELL_IS_OPERATORS = {
    ">": "greaterThan",
    "<": "lessThan",
    ">=": "greaterThanOrEqual",
    "<=": "lessThanOrEqual",
    "=": "equal",
    "==": "equal",
    "!=": "notEqual",
    "≠": "notEqual",
    "≥": "greaterThanOrEqual",
    "≤": "lessThanOrEqual",
}

_RANGE_OPERATORS = {
    "< x <": (">", "<"),
    "< x ≤": (">", "<="),
    "≤ x <": (">=", "<"),
    "≤ x ≤": (">=", "<="),
}
_NUMERIC_COMPARE = {
    "greaterThan": operator.gt,
    "lessThan": operator.lt,
    "greaterThanOrEqual": operator.ge,
    "lessThanOrEqual": operator.le,
    "equal": operator.eq,
    "notEqual": operator.ne,
}

_DEFAULT_RULE_COLOR = _NAMED_COLORS["success"]
# Explore default bars use theme.colorFill; Color +/- uses colorSuccess.
# Excel data bars cannot carry alpha, so these are solid stand-ins.
_DATA_BAR_NEUTRAL = "BFBFBF"
_DATA_BAR_POSITIVE = _NAMED_COLORS["success"]
_SCALE_LOW = "FFFFFF"
_GREATER_OPERATORS = {">", ">=", "≥"}
_LESS_OPERATORS = {"<", "<=", "≤"}
_MIN_GRADIENT_OPACITY = 0.05
_OBJECT_CELL_BAR = "CELL_BAR"
_OBJECT_TEXT = "TEXT_COLOR"
_ENTIRE_ROW = "ENTIRE_ROW"
_FORMULA_COMPARE = {
    ">": ">",
    "<": "<",
    ">=": ">=",
    "<=": "<=",
    "=": "=",
    "==": "=",
    "!=": "<>",
    "≠": "<>",
    "≥": ">=",
    "≤": "<=",
}
# First non-blank cells used to decide whether a column is numeric for
# default ``show_cell_bars``. Scanning the whole sheet is unnecessary for
# typical Table downloads; blank leading rows still skip until a value.
_NUMERIC_SAMPLE_ROWS = 20


def _hex_rgb(color: Any) -> Optional[str]:
    """Normalize a picker payload to a 6-digit RGB hex string."""
    if isinstance(color, dict):
        hex_value = color.get("hex")
        if isinstance(hex_value, str):
            return _hex_rgb(hex_value)
        red, green, blue = color.get("r"), color.get("g"), color.get("b")
        if red is not None and green is not None and blue is not None:
            try:
                return f"{int(red):02X}{int(green):02X}{int(blue):02X}"
            except (TypeError, ValueError):
                return None
        return None
    if not isinstance(color, str) or not color:
        return None
    token = color.strip().lstrip("#")
    if named := _NAMED_COLORS.get(token.lower().replace("_", "").replace("-", "")):
        return named
    if len(token) == 3 and all(ch in "0123456789abcdefABCDEF" for ch in token):
        return "".join(ch * 2 for ch in token).upper()
    if len(token) >= 6 and all(ch in "0123456789abcdefABCDEF" for ch in token[:6]):
        return token[:6].upper()
    return None


def _rule_color(rule: dict[str, Any]) -> str:
    """Resolve the rule colorScheme to RGB, falling back to Explore success green."""
    return _hex_rgb(rule.get("colorScheme")) or _DEFAULT_RULE_COLOR


def _as_number(value: Any) -> Optional[float]:
    """Parse a chart comparison target or cell value as float; None if not numeric."""
    if isinstance(value, bool) or value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.replace(",", ""))
        except ValueError:
            return None
    return None


def _matches_cell_is(
    value: Any, number: Optional[float], operator_key: str, rule: dict[str, Any]
) -> bool:
    """Apply a CellIs comparator; fall back to string equality if not numeric."""
    target = rule.get("targetValue")
    target_number = _as_number(target)
    if number is not None and target_number is not None:
        compare = _NUMERIC_COMPARE.get(_CELL_IS_OPERATORS[operator_key])
        if compare is not None:
            return bool(compare(number, target_number))
    return str(value) == str(target)


def _matches_range(
    number: Optional[float], operator_key: str, rule: dict[str, Any]
) -> bool:
    """Apply a between-style Explore operator to a numeric cell."""
    left_op, right_op = _RANGE_OPERATORS[operator_key]
    left = _as_number(rule.get("targetValueLeft"))
    right = _as_number(rule.get("targetValueRight"))
    if number is None or left is None or right is None:
        return False
    left_ok = number >= left if left_op == ">=" else number > left
    right_ok = number <= right if right_op == "<=" else number < right
    return left_ok and right_ok


def _value_matches_rule(value: Any, rule: dict[str, Any]) -> bool:
    """Whether a cell should receive a CELL_BAR rule (Explore comparator)."""
    if value in (None, ""):
        return False
    operator_key = rule.get("operator")
    if operator_key in (None, "None", ""):
        return True
    number = _as_number(value)
    if operator_key in _CELL_IS_OPERATORS:
        return _matches_cell_is(value, number, operator_key, rule)
    if operator_key in _RANGE_OPERATORS:
        return _matches_range(number, operator_key, rule)
    return False


def _excel_literal(value: Any) -> str:
    """Quote a comparison target so Excel treats it as a constant."""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    text = str(value).replace('"', '""')
    return f'"{text}"'


def _header_matches(sheet_header: str, column: str) -> bool:
    """Match a rule column to a header, including Pivot ``SUM(col)`` titles."""
    left = sheet_header.strip()
    right = column.strip()
    if left == right or left.lower() == right.lower():
        return True
    return left.endswith(f"({right})") or left.endswith(f"({right.lower()})")


def _rule_column_aliases(
    column: str, verbose_map: Optional[Mapping[str, Any]]
) -> list[str]:
    """Sheet headers owned by a rule column, using the same alias order as formats."""
    return _sheet_headers_for_column(column, verbose_map)


def _header_at(sheet: Worksheet, header_row: int, col_idx: int) -> str:
    """Return the nearest non-empty header cell above the data for a column."""
    for row in range(header_row, 0, -1):
        value = sheet.cell(row=row, column=col_idx).value
        if value not in (None, ""):
            return str(value)
    return ""


def _column_index(
    sheet: Worksheet,
    header_row: int,
    column: str,
    verbose_map: Optional[Mapping[str, Any]] = None,
    index_columns: int = 0,
) -> Optional[int]:
    """1-based sheet column index for a rule column name, or None if missing."""
    aliases = _rule_column_aliases(column, verbose_map)
    headers = [
        (col_idx, _header_at(sheet, header_row, col_idx))
        for col_idx in range(1, sheet.max_column + 1)
    ]
    # A metric keeps its rule when a row dimension has the same header
    headers = headers[index_columns:] + headers[:index_columns]
    for col_idx, header_label in headers:
        if header_label and any(
            header_label.strip() == name.strip() for name in aliases
        ):
            return col_idx
    for col_idx, header_label in headers:
        if header_label and any(
            _header_matches(header_label, name) for name in aliases
        ):
            return col_idx
    return None


def _column_config_for_header(
    header: str,
    column_config: Optional[Mapping[str, Any]],
    verbose_map: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Resolve Table ``column_config`` for a sheet header, including aliases."""
    if not header or not isinstance(column_config, dict):
        return {}
    for name in _header_aliases(header, verbose_map):
        candidate = column_config.get(name)
        if isinstance(candidate, dict):
            return candidate
    for key, candidate in column_config.items():
        if not isinstance(candidate, dict):
            continue
        if any(
            _header_matches(header, alias)
            for alias in _rule_column_aliases(str(key), verbose_map)
        ):
            return candidate
    return {}


def _column_config_flag(
    sheet: Worksheet,
    header_row: int,
    col_idx: int,
    key: str,
    default: bool,
    column_config: Optional[Mapping[str, Any]],
    verbose_map: Optional[Mapping[str, Any]] = None,
) -> bool:
    """Match TableChart: per-column config flag if set, else the global default."""
    config = _column_config_for_header(
        _header_at(sheet, header_row, col_idx), column_config, verbose_map
    )
    if key not in config:
        return default
    return bool(config[key])


def _data_bar_color(color_pn: bool) -> str:
    """Neutral fill matches Color +/- off; success green matches it on."""
    return _DATA_BAR_POSITIVE if color_pn else _DATA_BAR_NEUTRAL


def _column_config_enables_bars(column_config: Optional[Mapping[str, Any]]) -> bool:
    """True when any column opts into cell bars while the global toggle is off."""
    if not isinstance(column_config, dict):
        return False
    return any(
        isinstance(config, dict) and config.get("showCellBars") is True
        for config in column_config.values()
    )


def _data_range(sheet: Worksheet, col_idx: int, header_row: int) -> Optional[str]:
    """Excel A1 range covering all data rows of one column below the header."""
    last_row = sheet.max_row
    first_row = header_row + 1
    if last_row < first_row:
        return None
    letter = get_column_letter(col_idx)
    return f"{letter}{first_row}:{letter}{last_row}"


def _used_data_range(sheet: Worksheet, header_row: int) -> Optional[str]:
    """Excel A1 range covering the full used data rectangle below the header."""
    first_row = header_row + 1
    last_row = sheet.max_row
    last_col = sheet.max_column
    if last_row < first_row or last_col < 1:
        return None
    return f"A{first_row}:{get_column_letter(last_col)}{last_row}"


def _paints_entire_row(rule: dict[str, Any]) -> bool:
    """True for ``columnFormatting: ENTIRE_ROW`` and legacy ``toAllRow``."""
    return rule.get("columnFormatting") == _ENTIRE_ROW or bool(rule.get("toAllRow"))


def _paint_column_name(rule: dict[str, Any]) -> Optional[str]:
    """Column that receives fill/font/bars; None means the whole data row."""
    if _paints_entire_row(rule):
        return None
    target = rule.get("columnFormatting")
    if isinstance(target, str) and target:
        return target
    column = rule.get("column")
    return column if isinstance(column, str) else None


def _cell_ref(col_idx: int, row: int, *, abs_col: bool = False) -> str:
    """Build an A1 cell reference, optionally absolute on the column."""
    letter = get_column_letter(col_idx)
    return f"${letter}{row}" if abs_col else f"{letter}{row}"


def _condition_formula(source_ref: str, rule: dict[str, Any]) -> Optional[str]:
    """Excel formula that evaluates the source cell against the Explore operator."""
    operator = rule.get("operator")
    if operator in _FORMULA_COMPARE:
        op_symbol = _FORMULA_COMPARE[operator]
        target = _excel_literal(rule.get("targetValue"))
        return f"AND(NOT(ISBLANK({source_ref})),{source_ref}{op_symbol}{target})"
    if operator in _RANGE_OPERATORS:
        left_op, right_op = _RANGE_OPERATORS[operator]
        left = _excel_literal(rule.get("targetValueLeft"))
        right = _excel_literal(rule.get("targetValueRight"))
        return (
            f"AND(NOT(ISBLANK({source_ref})),"
            f"{source_ref}{left_op}{left},"
            f"{source_ref}{right_op}{right})"
        )
    if operator in (None, "None", ""):
        return f"NOT(ISBLANK({source_ref}))"
    return None


def _solid_fill(rgb: str) -> PatternFill:
    """Solid PatternFill for background conditional formatting."""
    return PatternFill(start_color=rgb, end_color=rgb, fill_type="solid")


def _add_formula_rule(
    sheet: Worksheet,
    cell_range: str,
    formula: str,
    rgb: str,
    *,
    text_color: bool,
) -> None:
    """Attach a FormulaRule with fill or font color to ``cell_range``."""
    fill = None if text_color else _solid_fill(rgb)
    font = Font(color=rgb) if text_color else None
    sheet.conditional_formatting.add(
        cell_range,
        FormulaRule(formula=[formula], fill=fill, font=font),
    )


def _add_data_bar(sheet: Worksheet, cell_range: str, rgb: str) -> None:
    """Attach a native Excel data-bar rule to ``cell_range``."""
    sheet.conditional_formatting.add(
        cell_range,
        DataBarRule(
            start_type="min",
            end_type="max",
            color=rgb,
            showValue=True,
            minLength=None,
            maxLength=None,
        ),
    )


def _matching_cell_range(
    sheet: Worksheet,
    match_col_idx: int,
    header_row: int,
    rule: dict[str, Any],
    paint_col_idx: Optional[int] = None,
) -> Optional[str]:
    """Union of paint-column cells whose match-column value satisfies the rule."""
    paint_idx = match_col_idx if paint_col_idx is None else paint_col_idx
    operator = rule.get("operator")
    if operator in (None, "None", ""):
        return _data_range(sheet, paint_idx, header_row)
    letter = get_column_letter(paint_idx)
    first_row = header_row + 1
    last_row = sheet.max_row
    if last_row < first_row:
        return None
    runs: list[tuple[int, int]] = []
    run_start: Optional[int] = None
    for row in range(first_row, last_row + 1):
        matched = _value_matches_rule(
            sheet.cell(row=row, column=match_col_idx).value, rule
        )
        if matched and run_start is None:
            run_start = row
        elif not matched and run_start is not None:
            runs.append((run_start, row - 1))
            run_start = None
    if run_start is not None:
        runs.append((run_start, last_row))
    if not runs:
        return None
    parts = [
        f"{letter}{start}" if start == end else f"{letter}{start}:{letter}{end}"
        for start, end in runs
    ]
    return " ".join(parts)


def _apply_cell_bar_rule(
    sheet: Worksheet,
    header_row: int,
    rule: dict[str, Any],
    source_idx: int,
    paint_idx: Optional[int],
    rgb: str,
) -> None:
    """Stamp data bars on the painted column(s) for rows matching the source."""
    if _paints_entire_row(rule):
        for col_idx in range(1, sheet.max_column + 1):
            if not _is_numeric_header(sheet, col_idx, header_row):
                continue
            bar_range = _matching_cell_range(
                sheet, source_idx, header_row, rule, paint_col_idx=col_idx
            )
            if bar_range:
                _add_data_bar(sheet, bar_range, rgb)
        return
    if paint_idx is None:
        return
    bar_range = _matching_cell_range(
        sheet, source_idx, header_row, rule, paint_col_idx=paint_idx
    )
    if bar_range:
        _add_data_bar(sheet, bar_range, rgb)


def _resolve_paint_target(
    sheet: Worksheet,
    header_row: int,
    rule: dict[str, Any],
    verbose_map: Optional[Mapping[str, Any]] = None,
    index_columns: int = 0,
) -> Optional[tuple[str, Optional[int]]]:
    """Return (Excel range, painted column index) for a rule, if both exist."""
    if _paints_entire_row(rule):
        cell_range = _used_data_range(sheet, header_row)
        return (cell_range, None) if cell_range else None
    paint_name = _paint_column_name(rule)
    if not isinstance(paint_name, str) or not paint_name:
        return None
    paint_idx = _column_index(sheet, header_row, paint_name, verbose_map, index_columns)
    if paint_idx is None:
        return None
    cell_range = _data_range(sheet, paint_idx, header_row)
    if cell_range is None:
        return None
    return cell_range, paint_idx


def _apply_color_scale(
    sheet: Worksheet, cell_range: str, rule: dict[str, Any], rgb: str
) -> None:
    """Two-color scale using configured minBound/maxBound, else sheet min/max."""
    min_bound = _as_number(rule.get("minBound"))
    max_bound = _as_number(rule.get("maxBound"))
    start_type = "num" if min_bound is not None else "min"
    end_type = "num" if max_bound is not None else "max"
    sheet.conditional_formatting.add(
        cell_range,
        ColorScaleRule(
            start_type=start_type,
            start_value=min_bound if start_type == "num" else None,
            start_color=_SCALE_LOW,
            end_type=end_type,
            end_value=max_bound if end_type == "num" else None,
            end_color=rgb,
        ),
    )


def _wants_gradient(rule: dict[str, Any]) -> bool:
    """Explore Use gradient defaults on; only an explicit false is solid."""
    return rule.get("useGradient") is not False


def _gradient_opacity(value: Optional[float], cutoff: float, extreme: float) -> float:
    """Match ``getOpacity``: fade from 5% at the cutoff to 100% at the extreme."""
    if value is None or extreme == cutoff:
        return 1.0
    span = extreme - cutoff
    opacity = abs((1.0 - _MIN_GRADIENT_OPACITY) / span * (value - cutoff))
    opacity = opacity + _MIN_GRADIENT_OPACITY
    return min(1.0, round(opacity, 2))


def _blend_with_white(rgb: str, opacity: float) -> str:
    """Approximate Explore's alpha overlay as a solid fill on Excel's white sheet."""
    opacity = max(0.0, min(1.0, opacity))
    fade = 1.0 - opacity
    red = int(rgb[0:2], 16)
    green = int(rgb[2:4], 16)
    blue = int(rgb[4:6], 16)
    return (
        f"{round(red * opacity + 255 * fade):02X}"
        f"{round(green * opacity + 255 * fade):02X}"
        f"{round(blue * opacity + 255 * fade):02X}"
    )


def _column_numeric_extent(
    sheet: Worksheet, col_idx: int, header_row: int
) -> tuple[Optional[float], Optional[float]]:
    """Min and max numeric values in a column below the header row."""
    low: Optional[float] = None
    high: Optional[float] = None
    for row in range(header_row + 1, sheet.max_row + 1):
        number = _as_number(sheet.cell(row=row, column=col_idx).value)
        if number is None:
            continue
        low = number if low is None else min(low, number)
        high = number if high is None else max(high, number)
    return low, high


def _pair_or_none(
    cutoff: Optional[float], extreme: Optional[float]
) -> Optional[tuple[float, float]]:
    """Return ``(cutoff, extreme)`` only when both ends are numeric."""
    if cutoff is None or extreme is None:
        return None
    return cutoff, extreme


def _gradient_domain(
    sheet: Worksheet, source_idx: int, header_row: int, rule: dict[str, Any]
) -> Optional[tuple[float, float]]:
    """Cutoff and extreme used by Explore to scale background opacity."""
    operator = rule.get("operator")
    low, high = _column_numeric_extent(sheet, source_idx, header_row)
    if operator in _GREATER_OPERATORS:
        extreme = _as_number(rule.get("maxBound"))
        if extreme is None:
            extreme = high
        return _pair_or_none(_as_number(rule.get("targetValue")), extreme)
    if operator in _LESS_OPERATORS:
        extreme = _as_number(rule.get("minBound"))
        if extreme is None:
            extreme = low
        return _pair_or_none(_as_number(rule.get("targetValue")), extreme)
    if operator in _RANGE_OPERATORS:
        return _pair_or_none(
            _as_number(rule.get("targetValueLeft")),
            _as_number(rule.get("targetValueRight")),
        )
    if operator in (None, "None", ""):
        cutoff = _as_number(rule.get("minBound"))
        extreme = _as_number(rule.get("maxBound"))
        if cutoff is None:
            cutoff = low
        if extreme is None:
            extreme = high
        return _pair_or_none(cutoff, extreme)
    return None


def _apply_operator_color_scale(
    sheet: Worksheet, cell_range: str, rule: dict[str, Any], rgb: str
) -> bool:
    """Native Excel color scale for same-column Use gradient background fills."""
    operator = rule.get("operator")
    if operator in (None, "None", ""):
        _apply_color_scale(sheet, cell_range, rule, rgb)
        return True
    if operator in _GREATER_OPERATORS:
        target = _as_number(rule.get("targetValue"))
        if target is None:
            return False
        max_bound = _as_number(rule.get("maxBound"))
        end_type = "num" if max_bound is not None else "max"
        sheet.conditional_formatting.add(
            cell_range,
            ColorScaleRule(
                start_type="num",
                start_value=target,
                start_color=_SCALE_LOW,
                end_type=end_type,
                end_value=max_bound if end_type == "num" else None,
                end_color=rgb,
            ),
        )
        return True
    if operator in _LESS_OPERATORS:
        target = _as_number(rule.get("targetValue"))
        if target is None:
            return False
        min_bound = _as_number(rule.get("minBound"))
        start_type = "num" if min_bound is not None else "min"
        sheet.conditional_formatting.add(
            cell_range,
            ColorScaleRule(
                start_type=start_type,
                start_value=min_bound if start_type == "num" else None,
                start_color=rgb,
                end_type="num",
                end_value=target,
                end_color=_SCALE_LOW,
            ),
        )
        return True
    if operator in _RANGE_OPERATORS:
        left = _as_number(rule.get("targetValueLeft"))
        right = _as_number(rule.get("targetValueRight"))
        if left is None or right is None:
            return False
        sheet.conditional_formatting.add(
            cell_range,
            ColorScaleRule(
                start_type="num",
                start_value=left,
                start_color=_SCALE_LOW,
                end_type="num",
                end_value=right,
                end_color=rgb,
            ),
        )
        return True
    return False


def _apply_gradient_cell_fills(
    sheet: Worksheet,
    header_row: int,
    rule: dict[str, Any],
    source_idx: int,
    paint_idx: Optional[int],
    rgb: str,
) -> bool:
    """Bake opacity-scaled fills when ColorScale cannot follow another column."""
    domain = _gradient_domain(sheet, source_idx, header_row, rule)
    if domain is None:
        return False
    cutoff, extreme = domain
    entire_row = _paints_entire_row(rule)
    painted = False
    for row in range(header_row + 1, sheet.max_row + 1):
        value = sheet.cell(row=row, column=source_idx).value
        if not _value_matches_rule(value, rule):
            continue
        fill_rgb = _blend_with_white(
            rgb, _gradient_opacity(_as_number(value), cutoff, extreme)
        )
        fill = _solid_fill(fill_rgb)
        painted = True
        if entire_row:
            for col_idx in range(1, sheet.max_column + 1):
                sheet.cell(row=row, column=col_idx).fill = fill
            continue
        if paint_idx is not None:
            sheet.cell(row=row, column=paint_idx).fill = fill
    return painted


def _try_apply_gradient(
    sheet: Worksheet,
    header_row: int,
    rule: dict[str, Any],
    cell_range: str,
    source_idx: int,
    paint_idx: Optional[int],
    rgb: str,
    text_color: bool,
) -> bool:
    """Apply Explore Use gradient; False means the caller should use a solid rule."""
    if text_color or not _wants_gradient(rule):
        return False
    operator = rule.get("operator")
    if operator in ("=", "==", "!=", "≠"):
        return False
    same_column = paint_idx is not None and paint_idx == source_idx
    if same_column and paint_idx is not None and operator not in _RANGE_OPERATORS:
        if not _is_numeric_header(sheet, paint_idx, header_row):
            return False
        return _apply_operator_color_scale(sheet, cell_range, rule, rgb)
    return _apply_gradient_cell_fills(
        sheet, header_row, rule, source_idx, paint_idx, rgb
    )


def _apply_fill_or_scale(
    sheet: Worksheet,
    header_row: int,
    rule: dict[str, Any],
    cell_range: str,
    source_idx: int,
    paint_idx: Optional[int],
    rgb: str,
    text_color: bool,
) -> None:
    """Apply gradient, CellIs, Formula, or color-scale fill for one CF rule."""
    operator = rule.get("operator")
    same_column = paint_idx is not None and paint_idx == source_idx
    source_ref = _cell_ref(source_idx, header_row + 1, abs_col=not same_column)
    if _try_apply_gradient(
        sheet,
        header_row,
        rule,
        cell_range,
        source_idx,
        paint_idx,
        rgb,
        text_color,
    ):
        return
    if operator in _CELL_IS_OPERATORS or operator in _RANGE_OPERATORS:
        formula = _condition_formula(source_ref, rule)
        if formula:
            _add_formula_rule(sheet, cell_range, formula, rgb, text_color=text_color)
        return
    if operator not in (None, "None", ""):
        return
    numeric_scale = (
        same_column
        and not text_color
        and _wants_gradient(rule)
        and paint_idx is not None
        and _is_numeric_header(sheet, paint_idx, header_row)
    )
    if numeric_scale:
        _apply_color_scale(sheet, cell_range, rule, rgb)
        return
    formula = _condition_formula(source_ref, rule)
    if formula:
        _add_formula_rule(sheet, cell_range, formula, rgb, text_color=text_color)


def _apply_rule(
    sheet: Worksheet,
    header_row: int,
    rule: dict[str, Any],
    verbose_map: Optional[Mapping[str, Any]] = None,
    index_columns: int = 0,
) -> None:
    """Resolve paint target and stamp one Explore conditional-formatting rule."""
    column = rule.get("column")
    if not isinstance(column, str) or not column:
        return
    source_idx = _column_index(sheet, header_row, column, verbose_map, index_columns)
    if source_idx is None:
        return
    target = _resolve_paint_target(sheet, header_row, rule, verbose_map, index_columns)
    if target is None:
        return
    cell_range, paint_idx = target
    rgb = _rule_color(rule)
    object_fmt = rule.get("objectFormatting") or ""
    if object_fmt == _OBJECT_CELL_BAR:
        _apply_cell_bar_rule(sheet, header_row, rule, source_idx, paint_idx, rgb)
        return
    _apply_fill_or_scale(
        sheet,
        header_row,
        rule,
        cell_range,
        source_idx,
        paint_idx,
        rgb,
        object_fmt == _OBJECT_TEXT or bool(rule.get("toTextColor")),
    )


def _is_numeric_header(sheet: Worksheet, col_idx: int, header_row: int) -> bool:
    """True when the first non-empty sample cells look numeric (not dates/text)."""
    sample_last = min(sheet.max_row, header_row + _NUMERIC_SAMPLE_ROWS)
    for row in range(header_row + 1, sample_last + 1):
        cell = sheet.cell(row=row, column=col_idx)
        if cell.value in (None, ""):
            continue
        # Explore only bars ``typeof value === 'number'``; Excel stores dates
        # as numeric serials, so skip datetime cells to match the chart.
        if isinstance(cell.value, (datetime, date)):
            return False
        if cell.data_type == "n" or isinstance(cell.value, (int, float)):
            return True
        return False
    return False


def _rule_hides_default_bars(rule: dict[str, Any]) -> bool:
    """Background / CELL_BAR CF on a column replaces Table default cell bars."""
    if bool(rule.get("toTextColor")):
        return False
    object_fmt = rule.get("objectFormatting") or ""
    return object_fmt != _OBJECT_TEXT


def _columns_skipping_default_bars(
    sheet: Worksheet,
    header_row: int,
    rules: list[dict[str, Any]],
    verbose_map: Optional[Mapping[str, Any]] = None,
    index_columns: int = 0,
) -> set[int]:
    """Columns with background/CELL_BAR CF that must not get default bars."""
    skipped: set[int] = set()
    for rule in rules:
        if not isinstance(rule, dict) or not _rule_hides_default_bars(rule):
            continue
        if _paints_entire_row(rule):
            skipped.update(range(1, sheet.max_column + 1))
            continue
        paint_name = _paint_column_name(rule)
        if not isinstance(paint_name, str) or not paint_name:
            continue
        col_idx = _column_index(
            sheet, header_row, paint_name, verbose_map, index_columns
        )
        if col_idx is not None:
            skipped.add(col_idx)
    return skipped


def _apply_cell_bars(
    sheet: Worksheet,
    header_row: int,
    skip_columns: Optional[set[int]] = None,
    *,
    show_cell_bars: bool = True,
    color_pn: bool = True,
    column_config: Optional[Mapping[str, Any]] = None,
    verbose_map: Optional[Mapping[str, Any]] = None,
) -> None:
    """Attach Excel data bars on numeric columns (Table ``show_cell_bars``)."""
    skipped = skip_columns or set()
    for col_idx in range(1, sheet.max_column + 1):
        if col_idx in skipped:
            continue
        if not _column_config_flag(
            sheet,
            header_row,
            col_idx,
            "showCellBars",
            show_cell_bars,
            column_config,
            verbose_map,
        ):
            continue
        if not _is_numeric_header(sheet, col_idx, header_row):
            continue
        cell_range = _data_range(sheet, col_idx, header_row)
        if cell_range is None:
            continue
        column_color_pn = _column_config_flag(
            sheet,
            header_row,
            col_idx,
            "colorPositiveNegative",
            color_pn,
            column_config,
            verbose_map,
        )
        _add_data_bar(sheet, cell_range, _data_bar_color(column_color_pn))


def _stamp_conditional_formatting(
    sheet: Worksheet,
    rules: list[dict[str, Any]],
    header_rows: int = 1,
    *,
    show_cell_bars: bool = False,
    color_pn: bool = True,
    verbose_map: Optional[Mapping[str, Any]] = None,
    column_config: Optional[Mapping[str, Any]] = None,
    index_columns: int = 0,
) -> None:
    """Stamp rules and default data bars onto an already-open worksheet."""
    header_row = max(header_rows, 1)
    rules = [
        rule
        for rule in rules
        if isinstance(rule, dict)
        and rule.get("boundUnit") != "percent"
        and rule.get("colorScheme") not in ("Green", "Red")
        and (show_cell_bars or rule.get("objectFormatting") != _OBJECT_CELL_BAR)
    ]
    for rule in reversed(rules):
        _apply_rule(sheet, header_row, rule, verbose_map, index_columns)
    # Table Explore still paints default bars on numeric columns that do not
    # themselves have a background/CELL_BAR rule (valueRangeFlag is per-cell).
    # Per-column ``showCellBars`` overrides the global checkbox.
    _apply_cell_bars(
        sheet,
        header_row,
        skip_columns=_columns_skipping_default_bars(
            sheet, header_row, rules, verbose_map, index_columns
        ),
        show_cell_bars=show_cell_bars,
        color_pn=color_pn,
        column_config=column_config,
        verbose_map=verbose_map,
    )


def _load_first_sheet(workbook_bytes: bytes) -> tuple[Workbook, Worksheet]:
    """Load a workbook and refresh bounds so xlsxwriter sheets expose every row."""
    workbook: Workbook = load_workbook(io.BytesIO(workbook_bytes))
    sheet = workbook.active
    refresh_sheet_bounds(sheet)
    return workbook, sheet


def _workbook_bytes(workbook: Workbook) -> bytes:
    """Serialize an openpyxl workbook to bytes."""
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def apply_conditional_formatting(
    workbook_bytes: bytes,
    rules: list[dict[str, Any]],
    header_rows: int = 1,
    *,
    show_cell_bars: bool = False,
    color_pn: bool = True,
    verbose_map: Optional[Mapping[str, Any]] = None,
    column_config: Optional[Mapping[str, Any]] = None,
) -> bytes:
    """Attach native Excel CF for Explore rules and optional Table cell bars."""
    if (
        not rules
        and not show_cell_bars
        and not _column_config_enables_bars(column_config)
    ):
        return workbook_bytes

    workbook, sheet = _load_first_sheet(workbook_bytes)
    _stamp_conditional_formatting(
        sheet,
        rules,
        header_rows,
        show_cell_bars=show_cell_bars,
        color_pn=color_pn,
        verbose_map=verbose_map,
        column_config=column_config,
    )
    return _workbook_bytes(workbook)


def _form_rules(form_data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return Explore conditional-formatting rules from either payload key."""
    rules = form_data.get("conditionalFormatting") or form_data.get(
        "conditional_formatting"
    )
    if not isinstance(rules, list):
        return []
    return [rule for rule in rules if isinstance(rule, dict)]


def _flag_for_header(
    header: str,
    key: str,
    default: bool,
    column_config: Optional[Mapping[str, Any]],
    verbose_map: Optional[Mapping[str, Any]] = None,
) -> bool:
    """Per-column Table flag, falling back to the chart-level default."""
    config = _column_config_for_header(header, column_config, verbose_map)
    if key not in config:
        return default
    return bool(config[key])


def _series_is_bar_numeric(series: pd.Series) -> bool:
    """True when a column should get a data bar, matching Explore's number check."""
    if (
        pd.api.types.is_datetime64_any_dtype(series)
        or pd.api.types.is_timedelta64_dtype(series)
        or pd.api.types.is_bool_dtype(series)
    ):
        return False
    if pd.api.types.is_numeric_dtype(series):
        return True
    for value in series.head(_NUMERIC_SAMPLE_ROWS):
        if value is None or value is pd.NA:
            continue
        if isinstance(value, float) and pd.isna(value):
            continue
        if isinstance(value, (datetime, date, pd.Timestamp)):
            return False
        if isinstance(value, (bool,)):
            return False
        if isinstance(value, (int, float)):
            return True
        return False
    return False


def _series_is_temporal(series: pd.Series) -> bool:
    """True when Table treats the column as a date and aligns it left."""
    if pd.api.types.is_datetime64_any_dtype(series) or isinstance(
        series.dtype, pd.DatetimeTZDtype
    ):
        return True
    if not (
        pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series)
    ):
        return False
    for value in series:
        if value is None or value is pd.NaT:
            continue
        return isinstance(value, (datetime, date)) and not isinstance(value, bool)
    return False


def _with_chart_date_alignment(
    df: pd.DataFrame, styles: dict[str, Any]
) -> dict[str, Any]:
    """Match Table: dates align left unless ``horizontalAlign`` says otherwise.

    Excel's own date format is right-aligned. The column control shows left as
    the temporal default without writing it into ``column_config``.
    """
    for offset, column in enumerate(df.columns):
        if not _series_is_temporal(df.iloc[:, offset]):
            continue
        header = str(column)
        style = styles.get(header)
        if style is not None and style.alignment:
            continue
        number_format = style.number_format if style is not None else None
        styles[header] = ExcelColumnDisplay(
            number_format=number_format, alignment="left"
        )
    return styles


def _display_styles(
    df: pd.DataFrame,
    form_data: Mapping[str, Any],
    verbose_map: Optional[Mapping[str, Any]],
) -> dict[str, Any]:
    """Number formats and alignment keyed by column header."""
    headers = [str(column) for column in df.columns]
    detected = detected_currency_from_frame(df, form_data, verbose_map)
    if form_data.get("viz_type") in TABLE_VIZ_TYPES:
        styles = styles_from_table_form_data(
            headers,
            form_data,
            verbose_map=verbose_map,
            detected_currency=detected,
        )
        return _with_chart_date_alignment(df, styles)
    # The value format is for metrics; the chart leaves dimension values alone.
    # A pivoted export keeps its dimensions in the index, so only raw rows have them.
    if isinstance(df.index, pd.RangeIndex):
        labels = verbose_map or {}
        dimensions = {
            labels.get(name, name)
            for key in ("groupbyRows", "groupbyColumns")
            for name in get_column_names(form_data.get(key))
        }
        # Styles are keyed by header, so a label shared with a metric keeps the format
        dimensions -= {
            labels.get(name, name)
            for name in get_metric_names(form_data.get("metrics"))
        }
        headers = [header for header in headers if header not in dimensions]
    return styles_from_pivot_form_data(headers, form_data, detected_currency=detected)


def _writer_column_formats(
    df: pd.DataFrame, styles: Mapping[str, Any]
) -> dict[int, tuple[Optional[str], Optional[str]]]:
    """Map styled columns to xlsxwriter ``(num_format, alignment)`` by offset."""
    column_formats: dict[int, tuple[Optional[str], Optional[str]]] = {}
    for offset, column in enumerate(df.columns):
        style = styles.get(str(column))
        if style is not None and (style.number_format or style.alignment):
            column_formats[offset] = (style.number_format, style.alignment)
    return column_formats


def xlsxwriter_explore_decorations(
    df: pd.DataFrame,
    form_data: Mapping[str, Any],
    verbose_map: Optional[Mapping[str, Any]] = None,
) -> Optional[tuple[dict[int, tuple[Optional[str], Optional[str]]], dict[int, str]]]:
    """Column formats and data bars to apply while writing, or None.

    ``None`` means the workbook still needs the openpyxl pass (custom rules on
    a frame small enough to reload). Otherwise formats and default bars are
    written by xlsxwriter and openpyxl is skipped.
    """
    viz_type = form_data.get("viz_type")
    if viz_type not in STYLED_VIZ_TYPES:
        return {}, {}
    if _form_rules(form_data) and len(df) <= OPENPYXL_POLISH_MAX_ROWS:
        return None

    skip_display = viz_type == "pivot_table_v2" and form_data.get("showValuesAs") in (
        SHOW_VALUES_AS_PERCENT_MODES
    )
    styles = {} if skip_display else _display_styles(df, form_data, verbose_map)
    column_formats = _writer_column_formats(df, styles)

    show_cell_bars = form_data.get("show_cell_bars")
    if show_cell_bars is None:
        show_cell_bars = viz_type in TABLE_VIZ_TYPES
    color_pn = form_data.get("color_pn")
    if color_pn is None:
        color_pn = viz_type in TABLE_VIZ_TYPES
    column_config = form_data.get("column_config")
    if not isinstance(column_config, dict):
        column_config = None
    data_bars: dict[int, str] = {}
    for offset, column in enumerate(df.columns):
        header = str(column)
        if not _flag_for_header(
            header, "showCellBars", bool(show_cell_bars), column_config, verbose_map
        ):
            continue
        if not _series_is_bar_numeric(df.iloc[:, offset]):
            continue
        use_pn = _flag_for_header(
            header,
            "colorPositiveNegative",
            bool(color_pn),
            column_config,
            verbose_map,
        )
        data_bars[offset] = f"#{_data_bar_color(use_pn)}"
    return column_formats, data_bars


def _applied_filters(form_data: dict[str, Any]) -> list[list[str]]:
    """The client-supplied filter summary, keeping only well-formed pairs."""
    summary = form_data.get("applied_filter_summary")
    if not isinstance(summary, list):
        return []
    return [
        [str(name), str(value)]
        for name, value in (
            pair for pair in summary if isinstance(pair, list) and len(pair) == 2
        )
    ]


def write_explore_xlsx(
    df: pd.DataFrame,
    form_data: dict[str, Any],
    *,
    include_index: bool,
    number_format: Optional[str],
    export_kwargs: Mapping[str, Any],
    verbose_map: Optional[Mapping[str, Any]] = None,
) -> bytes:
    """Write an Explore XLSX, using openpyxl only for small custom-rule exports."""
    from superset.utils.excel import df_to_excel

    decorations = xlsxwriter_explore_decorations(df, form_data, verbose_map)
    column_formats = None
    data_bars = None
    if decorations is not None:
        column_formats, data_bars = decorations
        if _form_rules(form_data) and len(df) > OPENPYXL_POLISH_MAX_ROWS:
            logger.warning(
                "Skipping Explore Excel conditional formatting for %s rows "
                "(limit %s); number formats and data bars are still applied",
                len(df),
                OPENPYXL_POLISH_MAX_ROWS,
            )
    payload = df_to_excel(
        df,
        number_format=number_format,
        column_formats=column_formats,
        data_bars=data_bars,
        applied_filters=_applied_filters(form_data),
        **dict(export_kwargs),
    )
    if decorations is not None:
        return payload
    return polish_explore_xlsx(
        payload,
        df,
        form_data,
        include_index=include_index,
        verbose_map=verbose_map,
    )


def polish_explore_xlsx(
    workbook_bytes: bytes,
    df: pd.DataFrame,
    form_data: dict[str, Any],
    include_index: bool = False,
    verbose_map: Optional[Mapping[str, Any]] = None,
) -> bytes:
    """Apply Explore number formats and conditional formatting to an XLSX."""
    try:
        return _polish_explore_xlsx(
            workbook_bytes,
            df,
            form_data,
            include_index=include_index,
            verbose_map=verbose_map,
        )
    except Exception:
        logger.exception(
            "Explore XLSX polish failed; returning the workbook without "
            "added conditional formatting"
        )
        return workbook_bytes


def _polish_explore_xlsx(
    workbook_bytes: bytes,
    df: pd.DataFrame,
    form_data: dict[str, Any],
    include_index: bool = False,
    verbose_map: Optional[Mapping[str, Any]] = None,
) -> bytes:
    """One openpyxl load/save for display styles, rules, and default bars."""
    viz_type = form_data.get("viz_type")
    if viz_type not in STYLED_VIZ_TYPES:
        return workbook_bytes
    if len(df) > OPENPYXL_POLISH_MAX_ROWS:
        if _form_rules(form_data):
            logger.warning(
                "Skipping Explore Excel conditional formatting for %s rows (limit %s)",
                len(df),
                OPENPYXL_POLISH_MAX_ROWS,
            )
        return workbook_bytes

    header_rows = getattr(df.columns, "nlevels", 1)
    index_columns = df.index.nlevels if include_index else 0

    skip_display = viz_type == "pivot_table_v2" and form_data.get("showValuesAs") in (
        SHOW_VALUES_AS_PERCENT_MODES
    )
    styles = {} if skip_display else _display_styles(df, form_data, verbose_map)
    rules = _form_rules(form_data)
    show_cell_bars = form_data.get("show_cell_bars")
    if show_cell_bars is None and viz_type in TABLE_VIZ_TYPES:
        # Table control defaults to on; omitted keys still get bars.
        show_cell_bars = True
    column_config = form_data.get("column_config")
    if not isinstance(column_config, dict):
        column_config = None
    color_pn = form_data.get("color_pn")
    if color_pn is None and viz_type in TABLE_VIZ_TYPES:
        # Table Color +/- defaults to on; omitted keys keep the green bars.
        color_pn = True
    if (
        not styles
        and not rules
        and not show_cell_bars
        and not _column_config_enables_bars(column_config)
    ):
        return workbook_bytes

    workbook, sheet = _load_first_sheet(workbook_bytes)
    if styles:
        stamp_column_display(sheet, styles, header_rows, index_columns)
    _stamp_conditional_formatting(
        sheet,
        rules,
        header_rows,
        show_cell_bars=bool(show_cell_bars),
        color_pn=bool(color_pn),
        verbose_map=verbose_map,
        column_config=column_config,
        index_columns=index_columns,
    )
    return _workbook_bytes(workbook)

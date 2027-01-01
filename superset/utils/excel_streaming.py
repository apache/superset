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
Streaming XLSX writer for multi-sheet dashboard exports.

Unlike :mod:`superset.utils.excel`, which builds an in-memory DataFrame per
sheet and hands the whole thing to ``xlsxwriter`` at once, this writer opens the
workbook in ``constant_memory`` mode and writes rows one at a time, so
``xlsxwriter`` keeps at most one row per sheet buffered on the writer side. The
source records may still be materialized upstream (e.g. by the chart query
response); this bounds only the writer's own footprint, not the caller's.
"""

from __future__ import annotations

import math
import numbers
import re
import string
from collections.abc import Iterable, Sequence
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from typing import Any

import xlsxwriter

from superset.utils.excel import (
    _large_number_as_text,
    looks_like_formula,
    NEUTRAL_DOCUMENT_PROPERTIES,
)

# Excel limits a sheet name to 31 characters and forbids these characters.
MAX_SHEET_NAME_LEN = 31
_INVALID_SHEET_CHARS_RE = re.compile(r"[\[\]:*?/\\]")
# XML 1.0 forbids C0 control characters other than tab, LF, and CR.
_XML_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
# Excel reserves the sheet name "History" (case-insensitive).
_RESERVED_SHEET_NAME = "history"
_STRIP_SHEET_NAME_CHARS = string.whitespace + "'"

# A worksheet holds at most 1,048,576 rows; one is reserved for the header.
MAX_DATA_ROWS_PER_SHEET = 1_048_576 - 1

# Excel cannot represent integers beyond 10**15 without precision loss.
_MAX_EXCEL_INT = 10**15


def _quote_if_formula(text: str) -> str:
    """
    Prefix formula-like text with an apostrophe so spreadsheet apps treat it as
    literal text (defense against formula injection).

    Headers and rows go out through ``write_row``, which picks each cell's type
    from its value, so a string whose first character is ``=``, or one wrapped
    in ``{=`` and ``}``, is stored as a formula cell unless it is quoted first.
    Preventing that is what the quote is for, and dropping it would put a
    formula in the workbook.

    Leading whitespace is stripped before the prefix is read, so ``" =cmd"`` is
    quoted like ``"=cmd"``. Whitespace in front of the prefix stops XlsxWriter
    recognising a formula at all, so that value is stored as a plain string
    cell either way; quoting it keeps this writer in step with the other two
    export paths, which also strip before reading the prefix, and guards how a
    downstream viewer or a re-import reads the text. ``csv.escape_value``
    records a case of that: Google Sheets ignored a leading space on import and
    evaluated the formula anyway.
    """
    return f"'{text}" if looks_like_formula(text) else text


def _coerce_float_cell(value: Any) -> Any:
    """
    Convert a ``Decimal``/real value to something ``xlsxwriter`` accepts.

    ``float()`` on a non-finite ``Decimal`` ("NaN"/"Infinity") yields a value
    xlsxwriter rejects, and an over-large value can raise ``OverflowError``;
    blank the former and stringify the latter, and stringify magnitudes Excel
    cannot represent precisely.
    """
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return ""
    return str(number) if abs(number) > _MAX_EXCEL_INT else number


def _truncate_utf16(text: str, max_units: int) -> str:
    """
    Truncate ``text`` to at most ``max_units`` UTF-16 code units.

    Excel and ``xlsxwriter`` measure the 31-character worksheet name limit in
    UTF-16 code units, where supplementary characters (such as emojis,
    ``ord(ch) > 0xFFFF``) occupy 2 code units (a surrogate pair). Slicing by
    Python ``len()`` can therefore exceed 31 UTF-16 code units and raise
    ``InvalidWorksheetName``.
    """
    units = 0
    for idx, ch in enumerate(text):
        char_units = 2 if ord(ch) > 0xFFFF else 1
        if units + char_units > max_units:
            return text[:idx]
        units += char_units
    return text


def sanitize_sheet_name(raw: str, used: set[str]) -> str:
    """
    Produce a valid, unique Excel sheet name from ``raw``.

    Replaces forbidden characters, strips surrounding apostrophes/whitespace,
    avoids the reserved name "History", truncates to 31 UTF-16 code units, and
    disambiguates case-insensitive collisions with ``~2``/``~3`` suffixes.
    The chosen name (lower-cased) is added to ``used``.

    :param raw: The desired sheet name (e.g. ``"42 - Sales by Region"``)
    :param used: Lower-cased names already taken; mutated with the result
    :returns: A sanitized, unique sheet name no longer than 31 UTF-16 code units
    """
    name = _XML_CONTROL_CHARS_RE.sub("", raw or "")
    name = _INVALID_SHEET_CHARS_RE.sub("_", name)
    name = name.strip(_STRIP_SHEET_NAME_CHARS)
    if not name:
        name = "Sheet"
    name = _truncate_utf16(name, MAX_SHEET_NAME_LEN).strip(_STRIP_SHEET_NAME_CHARS)
    if not name:
        name = "Sheet"
    if name.lower() == _RESERVED_SHEET_NAME:
        name = f"{name}_"

    if name.lower() not in used:
        used.add(name.lower())
        return name

    suffix = 2
    while True:
        marker = f"~{suffix}"
        base = (
            _truncate_utf16(name, MAX_SHEET_NAME_LEN - len(marker)).strip(
                _STRIP_SHEET_NAME_CHARS
            )
            or "Sheet"
        )
        candidate = f"{base}{marker}"
        if candidate.lower() not in used:
            used.add(candidate.lower())
            return candidate
        suffix += 1


def _sanitize_cell(value: Any) -> Any:
    """
    Coerce a single cell value into something safe for ``xlsxwriter``.

    Quotes formula-like strings (defense against formula injection), stringifies
    integers/floats Excel cannot represent precisely, renders temporal values as
    ISO strings (timezones are not natively supported), and blanks out ``None``
    and non-finite floats.
    """
    if value is None:
        return ""
    # bool is a subclass of int; preserve it before the numeric branches.
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _quote_if_formula(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        # Decimals are exact database values (NUMERIC/DECIMAL columns).
        # Routing them through float() rounds anything past Excel's 15
        # significant digits, underflows tiny magnitudes to 0.0, and blanks
        # magnitudes too large for a float. Keep the exact digits as text
        # where Excel cannot hold them, matching the chart Excel export;
        # non-finite values stay blank, as they are for floats.
        if not value.is_finite():
            return ""
        # This writer stores negative Decimal text as-is, without the
        # formula-quoting apostrophe the chart export adds, so it does
        # not reserve a character of the cell limit for one.
        return _large_number_as_text(value, reserve_quote=False)
    if isinstance(value, numbers.Integral):
        number = int(value)
        return str(number) if abs(number) > _MAX_EXCEL_INT else number
    if isinstance(value, numbers.Real):
        return _coerce_float_cell(value)
    # Anything else (lists, dicts, custom objects) is stringified, still guarding
    # against formula injection on the resulting text.
    return _quote_if_formula(str(value))


class StreamingXlsxWriter:
    """
    A thin wrapper over ``xlsxwriter`` in constant-memory mode that writes one
    sheet per chart, row by row.

    Sheet names are sanitized and de-duplicated, cell values are sanitized for
    safety/compatibility, and per-sheet row counts are capped at Excel's limit.
    Always call :meth:`close` (e.g. in a ``finally`` block) to finalize the file.
    """

    def __init__(self, path: str) -> None:
        # strings_to_urls=False writes URL-like text as plain strings: as links,
        # values past Excel's per-sheet link limit or URL length are dropped, and
        # mailto:/internal: values lose their prefix
        self._workbook = xlsxwriter.Workbook(
            path, {"constant_memory": True, "strings_to_urls": False}
        )
        # Reset document properties so the file carries no identifying details.
        self._workbook.set_properties(NEUTRAL_DOCUMENT_PROPERTIES)
        self._used_sheet_names: set[str] = set()
        self.sheet_count = 0
        self.sheets: list[tuple[str, str, int | None]] = []

    def add_sheet(
        self,
        name: str,
        columns: Sequence[Any],
        rows: Iterable[Sequence[Any]],
    ) -> int:
        """
        Write a header row followed by data rows into a new sheet.

        :param name: Desired sheet name (sanitized/de-duplicated automatically)
        :param columns: Column headers
        :param rows: Iterable of row sequences, streamed one at a time
        :returns: The number of data rows actually written (capped just below
            Excel's per-sheet limit; when the data is larger a final notice row
            is appended and the dropped rows are not counted)
        """
        sheet_name = sanitize_sheet_name(name, self._used_sheet_names)
        worksheet = self._workbook.add_worksheet(sheet_name)
        worksheet.write_row(0, 0, [_sanitize_cell(col) for col in columns])

        # Reserve the final row for a truncation notice, so when the data
        # exceeds the sheet's capacity the user can see rows were dropped
        # instead of silently losing them.
        row_cap = MAX_DATA_ROWS_PER_SHEET - 1
        written = 0
        truncated = False
        for row in rows:
            if written >= row_cap:
                truncated = True
                break
            worksheet.write_row(written + 1, 0, [_sanitize_cell(cell) for cell in row])
            written += 1

        if truncated:
            worksheet.write_string(
                written + 1,
                0,
                f"[Truncated: only first {written:,} rows exported]",
            )

        self.sheet_count += 1
        self.sheets.append((name, sheet_name, written))
        return written

    def add_image_sheet(self, name: str, image_bytes: bytes) -> None:
        """
        Write a single sheet holding a rendered chart image.

        The image is embedded top-left; ``xlsxwriter`` buffers image data and
        writes it at :meth:`close`, so this composes with ``constant_memory``
        mode just like the row-streaming sheets.

        :param name: Desired sheet name (sanitized/de-duplicated automatically)
        :param image_bytes: PNG bytes to embed
        """
        sheet_name = sanitize_sheet_name(name, self._used_sheet_names)
        worksheet = self._workbook.add_worksheet(sheet_name)
        worksheet.insert_image(
            0,
            0,
            f"{sheet_name}.png",
            {"image_data": BytesIO(image_bytes)},
        )
        self.sheet_count += 1
        self.sheets.append((name, sheet_name, None))

    def add_summary_sheet(
        self,
        name: str,
        lines: Sequence[str],
        sheet_links: Sequence[tuple[str, str, int | None]] | None = None,
    ) -> None:
        """
        Write an informational summary sheet (e.g. table of contents and skipped
        charts).

        Lines are written as string cells, so formula-like text is never executed.
        When ``sheet_links`` is provided, each ``(title, sheet_name, row_count)``
        entry is written with a clickable internal link to that worksheet.
        """
        sheet_name = sanitize_sheet_name(name, self._used_sheet_names)
        worksheet = self._workbook.add_worksheet(sheet_name)
        row_idx = 0
        for line in lines:
            worksheet.write_string(row_idx, 0, str(line))
            row_idx += 1

        if sheet_links:
            if row_idx > 0:
                row_idx += 1
            worksheet.write_row(row_idx, 0, ["Chart", "Sheet", "Rows"])
            row_idx += 1
            for title, target_sheet, row_count in sheet_links:
                escaped_sheet = target_sheet.replace("'", "''")
                worksheet.write_url(
                    row_idx,
                    0,
                    f"internal:'{escaped_sheet}'!A1",
                    string=re.sub(
                        r"[\x00-\x08\x0b\x0c\x0e-\x1f]",
                        "",
                        str(_sanitize_cell(title)),
                    ),
                )
                worksheet.write_string(row_idx, 1, target_sheet)
                if row_count is None:
                    worksheet.write_string(row_idx, 2, "image")
                else:
                    worksheet.write_number(row_idx, 2, row_count)
                row_idx += 1

        self.sheet_count += 1

    def close(self) -> None:
        """Finalize and write the workbook to disk."""
        if self.sheet_count == 0:
            # Excel requires at least one worksheet for a valid file.
            self._workbook.add_worksheet("Export")
        self._workbook.close()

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

import contextlib
import math
import numbers
import os
import re
import shutil
import string
import tempfile
from collections.abc import Iterable, Iterator, Sequence
from datetime import date, datetime, time
from decimal import Decimal
from io import BytesIO
from itertools import chain, islice
from typing import Any

import xlsxwriter

from superset.utils.excel import looks_like_formula, NEUTRAL_DOCUMENT_PROPERTIES

# Excel limits a sheet name to 31 characters and forbids these characters.
MAX_SHEET_NAME_LEN = 31
_INVALID_SHEET_CHARS_RE = re.compile(r"[\[\]:*?/\\]")
# Excel reserves the sheet name "History" (case-insensitive).
_RESERVED_SHEET_NAME = "history"
_STRIP_SHEET_NAME_CHARS = string.whitespace + "'"

# A worksheet holds at most 1,048,576 rows; one is reserved for the header.
MAX_DATA_ROWS_PER_SHEET = 1_048_576 - 1

# Distinguishes "the rows ran out" from a row that is itself falsy.
_NO_MORE_ROWS = object()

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
    name = _INVALID_SHEET_CHARS_RE.sub("_", raw or "")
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


# How each kind of temporal cell is displayed. Excel stores all three as
# numbers, so without a format they show up as serial numbers.
_TEMPORAL_NUM_FORMATS = {
    "datetime": "yyyy-mm-dd hh:mm:ss",
    "date": "yyyy-mm-dd",
    "time": "hh:mm:ss",
}


# Excel counts days from 1900-01-01, so anything earlier has no serial to be
# stored as. Written as a date, 1800-01-01 comes back a day out (1799-12-31)
# and a 0001-01-01 sentinel becomes a negative serial Excel renders as
# ``#VALUE!``. Text is accurate where a date cannot be.
_EXCEL_EPOCH = datetime(1900, 1, 1)


def _as_naive_temporal(value: Any) -> tuple[str, Any] | None:
    """``(kind, value)`` for a cell Excel can hold as a real date, else ``None``.

    A timezone is dropped rather than rendered, because the xlsx format has no
    way to carry one; this is what the buffered Excel export does with its
    frame as well (``_drop_timezone`` in ``superset.utils.excel``), so the two
    exports of the same data agree.

    ``None`` for a date Excel cannot represent, which leaves it as the ISO
    text it was before: wrong-but-silent is worse than plain.
    """
    # bool is a subclass of int, not of date, but check it first so the
    # ordering of these branches never has to be reasoned about again.
    if isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        naive = value.replace(tzinfo=None) if value.tzinfo else value
        # A datetime anywhere on 1900-01-01 is read by xlsxwriter as a bare
        # time of day -- serial 0.x -- which Excel shows as "1900-01-00".
        # SQL Server's zero datetime is exactly this value.
        return ("datetime", naive) if naive >= _EXCEL_EPOCH.replace(day=2) else None
    # datetime is a subclass of date, so this is reached only by plain dates.
    if isinstance(value, date):
        return ("date", value) if value >= _EXCEL_EPOCH.date() else None
    if isinstance(value, time):
        return "time", value.replace(tzinfo=None) if value.tzinfo else value
    return None


def _sanitize_cell(value: Any) -> Any:
    """
    Coerce a single cell value into something safe for ``xlsxwriter``.

    Quotes formula-like strings (defense against formula injection), stringifies
    integers/floats Excel cannot represent precisely, and blanks out ``None``
    and non-finite floats.

    Temporal values are not handled here: they are written as real dates by
    :meth:`StreamingXlsxWriter._write_cell`, which can attach the number
    format they need. Reaching this function with one means a caller wrote it
    outside that path, and an ISO string is the safe answer.
    """
    if value is None:
        return ""
    # bool is a subclass of int; preserve it before the numeric branches.
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _quote_if_formula(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return _coerce_float_cell(value)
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
        # Every temp file xlsxwriter makes goes here, so abandoning a workbook
        # is one directory to remove rather than a set of handles to chase --
        # including the ones ``close()`` itself creates, which a failure
        # part-way through writing the archive would otherwise leave behind.
        self._tmpdir = tempfile.mkdtemp(prefix="superset-xlsx-")
        self._workbook = xlsxwriter.Workbook(
            path,
            {
                "tmpdir": self._tmpdir,
                "constant_memory": True,
                # strings_to_urls=False writes URL-like text as plain strings:
                # as links, values past Excel's per-sheet link limit or URL
                # length are dropped, and mailto:/internal: values lose their
                # prefix
                "strings_to_urls": False,
                # A full sheet of a few dozen columns puts the sheet's XML past
                # the 2 GiB a plain zip entry can hold, and xlsxwriter raises
                # FileSizeError at close() -- after the whole export has run.
                # Zip64 costs nothing on smaller files.
                "use_zip64": True,
            },
        )
        # Reset document properties so the file carries no identifying details.
        self._workbook.set_properties(NEUTRAL_DOCUMENT_PROPERTIES)
        self._used_sheet_names: set[str] = set()
        self._temporal_formats: dict[str, Any] = {}
        self.sheet_count = 0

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
        # Reserve the final row for a truncation notice, so when the data
        # exceeds the sheet's capacity the user can see rows were dropped
        # instead of silently losing them.
        worksheet = self._start_sheet(name, columns)
        remaining: Iterator[Sequence[Any]] = iter(rows)
        written = self._write_rows(worksheet, remaining, MAX_DATA_ROWS_PER_SHEET - 1)
        if next(remaining, _NO_MORE_ROWS) is not _NO_MORE_ROWS:
            worksheet.write_string(
                written + 1,
                0,
                f"[Truncated: only first {written:,} rows exported]",
            )
        return written

    def add_rolling_sheets(
        self,
        name: str,
        columns: Sequence[Any],
        rows: Iterable[Sequence[Any]],
    ) -> int:
        """
        Write data rows across as many sheets as they need, truncating nothing.

        A worksheet holds just over a million rows, so an export that is meant
        to hold *every* row cannot live on one. Each continuation sheet repeats
        the header and takes the base name again, which
        :func:`sanitize_sheet_name` disambiguates to ``name~2``, ``name~3``...
        Rows are written forward-only, one sheet after another, which is what
        ``constant_memory`` mode allows.

        :param name: Desired base sheet name (sanitized/de-duplicated)
        :param columns: Column headers, repeated on every sheet
        :param rows: Iterable of row sequences, streamed one at a time
        :returns: The total number of data rows written
        """
        remaining: Iterator[Sequence[Any]] = iter(rows)
        total = 0
        sheets = 0
        while True:
            # Pull the first row before adding the sheet it goes on: a sheet
            # that fills exactly as the rows run out would otherwise be
            # followed by a continuation sheet holding nothing but a header.
            try:
                first = next(remaining)
            except StopIteration:
                if sheets == 0:
                    # An empty result still gets its header, and a workbook
                    # with no sheets at all is not a readable file.
                    self._start_sheet(name, columns)
                return total
            worksheet = self._start_sheet(name, columns)
            sheets += 1
            total += self._write_rows(
                worksheet, chain([first], remaining), MAX_DATA_ROWS_PER_SHEET
            )

    def _start_sheet(self, name: str, columns: Sequence[Any]) -> Any:
        """Add a worksheet under a unique name and write its header row."""
        sheet_name = sanitize_sheet_name(name, self._used_sheet_names)
        worksheet = self._workbook.add_worksheet(sheet_name)
        worksheet.write_row(0, 0, [_sanitize_cell(col) for col in columns])
        self.sheet_count += 1
        return worksheet

    def _temporal_format(self, kind: str) -> Any:
        """The cached cell format for ``kind``, created on first use.

        ``xlsxwriter`` formats belong to the workbook, so one per kind is made
        once and reused for every cell rather than per row.
        """
        if kind not in self._temporal_formats:
            self._temporal_formats[kind] = self._workbook.add_format(
                {"num_format": _TEMPORAL_NUM_FORMATS[kind]}
            )
        return self._temporal_formats[kind]

    def _write_cell(self, worksheet: Any, row: int, col: int, value: Any) -> None:
        """Write one cell, keeping dates and times as dates and times.

        Writing them as text is what makes a column of timestamps unsortable
        and unfilterable in Excel, and it is the one difference a spreadsheet
        user notices immediately against the buffered export.
        """
        if (temporal := _as_naive_temporal(value)) is not None:
            kind, naive = temporal
            worksheet.write_datetime(row, col, naive, self._temporal_format(kind))
            return
        worksheet.write(row, col, _sanitize_cell(value))

    def _write_rows(
        self,
        worksheet: Any,
        rows: Iterable[Sequence[Any]],
        row_cap: int,
    ) -> int:
        """Write at most ``row_cap`` rows under the header.

        Consumes no more than it writes: a row pulled to discover the cap and
        then not written is a row silently lost, which matters as soon as the
        caller continues onto another sheet. Callers that need to know whether
        anything is left look for themselves.

        :returns: the number of rows written
        """
        written = 0
        for row in islice(rows, row_cap):
            for col, cell in enumerate(row):
                self._write_cell(worksheet, written + 1, col, cell)
            written += 1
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

    def add_summary_sheet(self, name: str, lines: Sequence[str]) -> None:
        """
        Write a single-column informational sheet (e.g. a list of skipped charts).

        Lines are written as string cells, so formula-like text is never executed.
        """
        sheet_name = sanitize_sheet_name(name, self._used_sheet_names)
        worksheet = self._workbook.add_worksheet(sheet_name)
        for index, line in enumerate(lines):
            worksheet.write_string(index, 0, str(line))
        self.sheet_count += 1

    def bytes_on_disk(self) -> int:
        """How much the workbook has spilled to disk so far.

        In ``constant_memory`` mode xlsxwriter streams each worksheet's rows
        into a temp file as they are added and only builds the archive at
        :meth:`close`, so this -- not the size of the target path, which stays
        empty until then -- is what the export is costing the worker's disk
        while it runs. The archive is smaller, since it is compressed, so a
        ceiling checked against this stops an export no later than one checked
        against the finished file would.
        """
        total = 0
        # Nothing is costing anything once ``close`` or ``discard`` has taken
        # the directory away, and a file xlsxwriter removed between the
        # listing and the stat is in the same position.
        with contextlib.suppress(OSError):
            with os.scandir(self._tmpdir) as entries:
                for entry in entries:
                    with contextlib.suppress(OSError):
                        if entry.is_file():
                            total += entry.stat().st_size
        return total

    def discard(self) -> None:
        """Give up on the workbook, leaving no temporary files behind.

        ``close()`` zips every row written so far, which for a large workbook
        takes long enough to matter when the caller is already out of time.
        Dropping the workbook instead would leak xlsxwriter's temp files --
        they survive garbage collection -- so close the open handles and
        remove the directory they all live in. Safe after a failed
        ``close()``, which is the other way this is reached.
        """
        for worksheet in self._workbook.worksheets():
            # The one documented way to release the row-data handle in
            # constant_memory mode; it guards against closing twice.
            with contextlib.suppress(Exception):
                worksheet._opt_close()  # noqa: SLF001  # pylint: disable=protected-access
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def close(self) -> None:
        """Finalize and write the workbook to disk."""
        if self.sheet_count == 0:
            # Excel requires at least one worksheet for a valid file.
            self._workbook.add_worksheet("Export")
        self._workbook.close()
        shutil.rmtree(self._tmpdir, ignore_errors=True)

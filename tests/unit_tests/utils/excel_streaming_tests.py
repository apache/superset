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

import os
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from superset.utils import excel_streaming
from superset.utils.excel_streaming import (
    _sanitize_cell,
    sanitize_sheet_name,
    StreamingXlsxWriter,
)

# --- sanitize_sheet_name ---


def test_sheet_name_replaces_forbidden_chars() -> None:
    assert sanitize_sheet_name("a/b:c*d?e[f]g\\h", set()) == "a_b_c_d_e_f_g_h"


def test_sheet_name_truncated_to_31() -> None:
    assert sanitize_sheet_name("x" * 40, set()) == "x" * 31


def test_sheet_name_dedupes_case_insensitively() -> None:
    used: set[str] = set()
    assert sanitize_sheet_name("Sales", used) == "Sales"
    assert sanitize_sheet_name("sales", used) == "sales~2"
    assert sanitize_sheet_name("SALES", used) == "SALES~3"


def test_sheet_name_dedupe_marker_respects_length_cap() -> None:
    used: set[str] = set()
    long_name = "y" * 31
    assert sanitize_sheet_name(long_name, used) == long_name
    assert sanitize_sheet_name(long_name, used) == "y" * 29 + "~2"


def test_sheet_name_blank_falls_back() -> None:
    assert sanitize_sheet_name("   ", set()) == "Sheet"


def test_sheet_name_reserved_history_is_escaped() -> None:
    assert sanitize_sheet_name("History", set()) == "History_"


def test_sheet_name_strips_surrounding_apostrophes() -> None:
    assert sanitize_sheet_name("'quoted'", set()) == "quoted"


def test_sheet_name_truncation_strips_trailing_apostrophe() -> None:
    # An apostrophe at the 31-character truncation boundary must be stripped,
    # as Excel and XlsxWriter forbid sheet names ending with an apostrophe.
    raw = "Quarterly Revenue Summary: Men's Clothing"
    sanitized = sanitize_sheet_name(raw, set())
    assert sanitized == "Quarterly Revenue Summary_ Men"
    assert not sanitized.endswith("'")
    assert len(sanitized) <= 31


def test_sheet_name_truncation_strips_mixed_apostrophes_and_whitespace() -> None:
    # When truncation lands on alternating quotes and spaces (e.g. "' '"),
    # all surrounding apostrophes and whitespace must be stripped.
    raw = "Monthly revenue split 'North' 'South'"
    sanitized = sanitize_sheet_name(raw, set())
    assert sanitized == "Monthly revenue split 'North"
    assert not sanitized.endswith("'")
    assert not sanitized.endswith(" ")
    assert len(sanitized) <= 31


def test_sheet_name_truncation_dedupe_with_apostrophe() -> None:
    used: set[str] = set()
    raw = "Quarterly Revenue Summary: Men's Clothing"
    assert sanitize_sheet_name(raw, used) == "Quarterly Revenue Summary_ Men"
    assert sanitize_sheet_name(raw, used) == "Quarterly Revenue Summary_ Me~2"


def test_sheet_name_truncation_respects_utf16_code_units() -> None:
    # 30 ASCII chars + 1 emoji = 31 Python chars, but 32 UTF-16 code units.
    # xlsxwriter enforces the 31-unit limit in UTF-16 and raises
    # InvalidWorksheetName if the emoji is kept.
    raw = "a" * 30 + "🚀"
    sanitized = sanitize_sheet_name(raw, set())
    assert sanitized == "a" * 30
    assert len(sanitized.encode("utf-16-le")) // 2 <= 31

    # 29 ASCII chars + 1 emoji = 31 UTF-16 code units, which fits exactly.
    fits = "a" * 29 + "🚀"
    assert sanitize_sheet_name(fits, set()) == fits

    # Trailing apostrophe exposed when an emoji is dropped at the UTF-16 cut.
    with_quote = "a" * 29 + "'🚀"
    assert sanitize_sheet_name(with_quote, set()) == "a" * 29


def test_sheet_name_utf16_dedupe_and_workbook_acceptance(tmp_path: Path) -> None:
    # Emoji-only titles and their ~2 collision suffix must both stay <= 31
    # UTF-16 code units and be accepted by xlsxwriter.
    used: set[str] = set()
    raw = "🚀" * 20
    first = sanitize_sheet_name(raw, used)
    second = sanitize_sheet_name(raw, used)
    assert len(first.encode("utf-16-le")) // 2 <= 31
    assert len(second.encode("utf-16-le")) // 2 <= 31
    assert first == "🚀" * 15
    assert second == "🚀" * 14 + "~2"

    out_path = str(tmp_path / "utf16_sheets.xlsx")
    writer = StreamingXlsxWriter(out_path)
    writer.add_sheet(raw, ["col"], [[1]])
    writer.add_sheet(raw, ["col"], [[2]])
    writer.close()
    assert Path(out_path).stat().st_size > 0


# --- _sanitize_cell ---


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, ""),
        ("=SUM(A1)", "'=SUM(A1)"),
        ("+1", "'+1"),
        ("-1", "'-1"),
        ("@handle", "'@handle"),
        ("normal", "normal"),
        (True, True),
        (5, 5),
        (1.5, 1.5),
        (Decimal("2.5"), 2.5),
    ],
)
def test_sanitize_cell(value: object, expected: object) -> None:
    assert _sanitize_cell(value) == expected


@pytest.mark.parametrize(
    "value,expected",
    [
        (datetime(2020, 1, 2, 3, 4, 5), "2020-01-02T03:04:05"),
        (date(2020, 1, 2), "2020-01-02"),
        (time(3, 4, 5), "03:04:05"),
    ],
)
def test_sanitize_cell_falls_back_to_iso_for_temporals(
    value: object, expected: object
) -> None:
    """Only for a caller writing outside ``_write_cell``; the export itself
    writes real dates, which ``test_writer_writes_real_dates`` covers."""
    assert _sanitize_cell(value) == expected


def test_sanitize_cell_large_int_becomes_string() -> None:
    assert _sanitize_cell(10**16) == str(10**16)


def test_sanitize_cell_non_finite_floats_blanked() -> None:
    assert _sanitize_cell(float("nan")) == ""
    assert _sanitize_cell(float("inf")) == ""


def test_sanitize_cell_non_finite_decimals_blanked() -> None:
    # float(Decimal("NaN")) is nan and float(Decimal("Infinity")) is inf, both
    # of which xlsxwriter rejects; they must be blanked rather than crash.
    assert _sanitize_cell(Decimal("NaN")) == ""
    assert _sanitize_cell(Decimal("Infinity")) == ""
    assert _sanitize_cell(Decimal("-Infinity")) == ""


def test_sanitize_cell_out_of_range_decimal_is_blanked() -> None:
    # A Decimal too large for a float becomes inf (or, in edge cases, raises
    # OverflowError); either way it must be neutralized rather than crash
    # xlsxwriter or emit a bogus value.
    assert _sanitize_cell(Decimal("1E10000")) == ""


@pytest.mark.parametrize(
    "value,expected",
    [
        (" =SUM(A1)", "' =SUM(A1)"),
        ("\t=SUM(A1)", "'\t=SUM(A1)"),
        ("  +1", "'  +1"),
        ("\t@handle", "'\t@handle"),
    ],
)
def test_sanitize_cell_quotes_formula_behind_whitespace(
    value: str, expected: str
) -> None:
    # Whitespace in front of the prefix stops XlsxWriter recognising a formula
    # at all, so these are written as plain string cells whether or not they
    # are quoted. The guard looks past leading whitespace so that the three
    # export paths agree on which cells are quoted, and for how a downstream
    # viewer or a re-import reads the text.
    assert _sanitize_cell(value) == expected


# --- StreamingXlsxWriter (round-trip via openpyxl) ---


def _read_workbook(path: str) -> dict[str, list[list[object]]]:
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.load_workbook(path, read_only=True)
    sheets = {
        ws.title: [list(row) for row in ws.iter_rows(values_only=True)]
        for ws in workbook.worksheets
    }
    workbook.close()
    return sheets


def test_writer_writes_one_sheet_per_chart(tmp_path: Path) -> None:
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    assert writer.add_sheet("10 - First", ["a", "b"], [[1, 2], [3, 4]]) == 2
    assert writer.add_sheet("20 - Second", ["c"], [["x"]]) == 1
    writer.close()

    sheets = _read_workbook(path)
    assert list(sheets.keys()) == ["10 - First", "20 - Second"]
    assert sheets["10 - First"] == [["a", "b"], [1, 2], [3, 4]]
    assert sheets["20 - Second"] == [["c"], ["x"]]


def test_writer_keeps_url_like_strings_verbatim(tmp_path: Path) -> None:
    """
    URL-like values are text, not links: as links, a URL over Excel's length
    limit is dropped and mailto:/internal: values lose their prefix.
    """
    values = [
        "https://example.com/" + "a" * 2100,
        "mailto:someone@example.com",
        "internal:Sheet2!A1",
    ]
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    writer.add_sheet("data", ["col"], [[value] for value in values])
    writer.close()

    sheets = _read_workbook(path)
    assert [row[0] for row in sheets["data"][1:]] == values


def test_writer_writes_real_dates(tmp_path: Path) -> None:
    """Written as text, a column of timestamps cannot be sorted or filtered in
    Excel, and the file disagrees with the buffered export of the same data."""
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    writer.add_sheet(
        "data",
        ["ts", "d", "t"],
        [[datetime(2020, 1, 2, 3, 4, 5), date(2020, 1, 2), time(3, 4, 5)]],
    )
    writer.close()

    row = _read_workbook(path)["data"][1]
    assert row[0] == datetime(2020, 1, 2, 3, 4, 5)
    assert row[1] == datetime(2020, 1, 2, 0, 0)
    assert row[2] == time(3, 4, 5)


def test_writer_keeps_pre_1900_dates_as_text(tmp_path: Path) -> None:
    """Excel counts days from 1900-01-01. Written as a date, 1800-01-01 comes
    back 1799-12-31 -- silently a day out -- and a 0001-01-01 sentinel becomes
    a negative serial shown as #VALUE!. Text is accurate where a date is not."""
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    writer.add_sheet(
        "data",
        ["a", "b", "c", "d", "e"],
        [
            [
                datetime(1800, 1, 2),
                datetime(1, 1, 1),
                date(1899, 12, 31),
                date(1900, 1, 1),
                datetime(1900, 1, 1),
            ]
        ],
    )
    writer.close()

    row = _read_workbook(path)["data"][1]
    assert row[0] == "1800-01-02T00:00:00"
    assert row[1] == "0001-01-01T00:00:00"
    assert row[2] == "1899-12-31"
    # A plain date on the epoch is representable and stays a real date.
    assert row[3] == datetime(1900, 1, 1, 0, 0)
    # A *datetime* there is not: xlsxwriter would write serial 0 ("1900-01-00").
    assert row[4] == "1900-01-01T00:00:00"


def test_writer_drops_the_timezone_of_an_aware_timestamp(tmp_path: Path) -> None:
    """xlsx has nowhere to put an offset. Dropping it keeps the cell a real
    date, which is what the buffered export does with its frame too."""
    path = str(tmp_path / "out.xlsx")
    aware = datetime(2020, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=2)))
    writer = StreamingXlsxWriter(path)
    writer.add_sheet("data", ["ts"], [[aware]])
    writer.close()

    assert _read_workbook(path)["data"][1][0] == datetime(2020, 1, 2, 3, 4, 5)


def test_writer_keeps_booleans_out_of_the_date_path(tmp_path: Path) -> None:
    """``bool`` is an ``int``, not a ``date``, but the ordering of those checks
    is exactly the kind of thing that breaks silently."""
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    writer.add_sheet("data", ["flag"], [[True]])
    writer.close()

    assert _read_workbook(path)["data"][1][0] is True


def test_writer_quotes_formula_cells(tmp_path: Path) -> None:
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    writer.add_sheet("data", ["col"], [["=cmd()"]])
    writer.close()

    sheets = _read_workbook(path)
    assert sheets["data"][1][0] == "'=cmd()"


@pytest.mark.parametrize(
    "value,expected",
    [
        ("{=1+1}", "'{=1+1}"),
        (" {=1+1}", "' {=1+1}"),
        ('{"a": 1}', '{"a": 1}'),
        ("{1+1}", "{1+1}"),
        ("{=1+1", "{=1+1"),
        ("{=1+1} ", "{=1+1} "),
    ],
)
def test_sanitize_cell_quotes_array_formula(value: str, expected: str) -> None:
    # XlsxWriter stores a string wrapped in ``{=`` and ``}`` as an array
    # formula, so that exact form is quoted and other braced text is not.
    assert _sanitize_cell(value) == expected


def test_writer_quotes_array_formula_cells(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    writer.add_sheet("data", ["{=1+1}"], [["{=SUM(A1:A2)}"]])
    writer.close()

    sheet = openpyxl.load_workbook(path).active
    assert [sheet["A1"].value, sheet["A2"].value] == ["'{=1+1}", "'{=SUM(A1:A2)}"]
    assert [sheet["A1"].data_type, sheet["A2"].data_type] == ["s", "s"]


def test_writer_caps_rows_per_sheet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(excel_streaming, "MAX_DATA_ROWS_PER_SHEET", 3)
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    written = writer.add_sheet("data", ["col"], [[i] for i in range(5)])
    writer.close()

    # One row is reserved for the truncation notice, so only 2 data rows fit.
    assert written == 2
    sheets = _read_workbook(path)
    # header + 2 data rows + 1 truncation notice
    assert len(sheets["data"]) == 4
    assert sheets["data"][-1][0] == "[Truncated: only first 2 rows exported]"


def test_writer_no_truncation_notice_when_data_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(excel_streaming, "MAX_DATA_ROWS_PER_SHEET", 3)
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    # Exactly fills the reserved capacity (MAX - 1) with no leftover rows.
    written = writer.add_sheet("data", ["col"], [[i] for i in range(2)])
    writer.close()

    assert written == 2
    sheets = _read_workbook(path)
    # header + 2 data rows, no notice
    assert sheets["data"] == [["col"], [0], [1]]


def test_writer_empty_workbook_is_valid(tmp_path: Path) -> None:
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    writer.close()

    sheets = _read_workbook(path)
    assert list(sheets.keys()) == ["Export"]


def test_writer_summary_sheet(tmp_path: Path) -> None:
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    writer.add_summary_sheet("Export Summary", ["Skipped charts:", "10 - Broken"])
    writer.close()

    sheets = _read_workbook(path)
    assert sheets["Export Summary"] == [["Skipped charts:"], ["10 - Broken"]]


# --- add_image_sheet ---

# A minimal valid 1x1 transparent PNG.
_PNG_1x1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\x00\x01\x00\x00\x05\x00"
    b"\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _read_media(path: str) -> list[str]:
    """Return the embedded media entries of an xlsx (which is a zip archive)."""
    import zipfile

    with zipfile.ZipFile(path) as archive:
        return [n for n in archive.namelist() if n.startswith("xl/media/")]


def test_add_image_sheet_embeds_image_and_counts(tmp_path: Path) -> None:
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    writer.add_image_sheet("10 - Chart", _PNG_1x1)
    assert writer.sheet_count == 1
    writer.close()

    # The sheet exists (with a sanitized/unique name) and the PNG is embedded.
    sheets = _read_workbook(path)
    assert list(sheets.keys()) == ["10 - Chart"]
    assert _read_media(path) == ["xl/media/image1.png"]


def test_add_image_sheet_dedupes_and_composes_with_data_sheets(
    tmp_path: Path,
) -> None:
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    writer.add_sheet("10 - Chart", ["a"], [[1]])
    writer.add_image_sheet("10 - Chart", _PNG_1x1)
    writer.close()

    assert writer.sheet_count == 2
    sheets = _read_workbook(path)
    # The image sheet name is de-duplicated against the existing data sheet.
    assert list(sheets.keys()) == ["10 - Chart", "10 - Chart~2"]
    assert _read_media(path) == ["xl/media/image1.png"]


# --- add_rolling_sheets ---


@pytest.fixture
def small_sheets(monkeypatch: pytest.MonkeyPatch) -> int:
    """Shrink the per-sheet limit so roll-over is testable in milliseconds."""
    monkeypatch.setattr(excel_streaming, "MAX_DATA_ROWS_PER_SHEET", 3)
    return 3


def _rolling(path: str, rows: list[list[object]], name: str = "Data") -> int:
    writer = StreamingXlsxWriter(path)
    try:
        return writer.add_rolling_sheets(name, ["n"], rows)
    finally:
        writer.close()


def test_rolling_sheets_keeps_every_row(tmp_path: Path, small_sheets: int) -> None:
    """The point of the export: a result larger than one worksheet is spread
    across several rather than cut off at the limit."""
    path = str(tmp_path / "out.xlsx")

    assert _rolling(path, [[n] for n in range(7)]) == 7

    sheets = _read_workbook(path)
    assert list(sheets) == ["Data", "Data~2", "Data~3"]
    # Every sheet repeats the header, and no row is missing or duplicated.
    assert [row for rows in sheets.values() for row in rows[1:]] == [
        [n] for n in range(7)
    ]
    assert all(rows[0] == ["n"] for rows in sheets.values())


def test_rolling_sheets_adds_no_truncation_notice(
    tmp_path: Path, small_sheets: int
) -> None:
    """``add_sheet`` cuts off and says so; this one has nothing to confess."""
    path = str(tmp_path / "out.xlsx")

    _rolling(path, [[n] for n in range(7)])

    cells = [
        str(cell)
        for rows in _read_workbook(path).values()
        for row in rows
        for cell in row
    ]
    assert not any("Truncated" in cell for cell in cells)


def test_rolling_sheets_fills_one_sheet_exactly(
    tmp_path: Path, small_sheets: int
) -> None:
    """A count that lands on the limit must not leave a header-only sheet
    behind it."""
    path = str(tmp_path / "out.xlsx")

    assert _rolling(path, [[n] for n in range(3)]) == 3

    sheets = _read_workbook(path)
    assert list(sheets) == ["Data"]
    assert sheets["Data"] == [["n"], [0], [1], [2]]


def test_rolling_sheets_fills_several_sheets_exactly(
    tmp_path: Path, small_sheets: int
) -> None:
    path = str(tmp_path / "out.xlsx")

    assert _rolling(path, [[n] for n in range(6)]) == 6

    assert list(_read_workbook(path)) == ["Data", "Data~2"]


def test_rolling_sheets_writes_a_header_for_an_empty_result(
    tmp_path: Path, small_sheets: int
) -> None:
    """A workbook with no sheets at all is not a readable file, and "no rows"
    is a legitimate answer."""
    path = str(tmp_path / "out.xlsx")

    assert _rolling(path, []) == 0

    assert _read_workbook(path) == {"Data": [["n"]]}


def test_rolling_sheets_streams_rather_than_buffering(
    tmp_path: Path, small_sheets: int
) -> None:
    """Rows are pulled one at a time, so an uncapped export's memory does not
    grow with the size of the result.

    Checking only that the rows were all read passes just as happily against
    a writer that buffers them with ``list()`` first, so assert each row is on
    a sheet before the next is pulled."""
    pulled = 0
    written = 0

    path = str(tmp_path / "out.xlsx")

    class _Counting(StreamingXlsxWriter):
        def _write_cell(self, worksheet: Any, row: int, col: int, value: Any) -> None:
            nonlocal written
            if col == 0:
                written += 1
            super()._write_cell(worksheet, row, col, value)

    def rows():
        nonlocal pulled
        for n in range(7):
            # Every row already on a sheet (headers go through write_row, so
            # they are not counted). A buffering writer would sit at 0 while
            # this climbed.
            assert written >= pulled, f"row {n} pulled with {written} written"
            pulled += 1
            yield [n]

    writer = _Counting(path)
    try:
        generator = rows()
        assert pulled == 0
        assert writer.add_rolling_sheets("Data", ["n"], generator) == 7
    finally:
        writer.close()


def test_add_sheet_still_truncates(tmp_path: Path, small_sheets: int) -> None:
    """The dashboard Excel export's behaviour is unchanged: one sheet, cut off
    with a visible notice."""
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    try:
        # One row of the cap is reserved for the notice.
        assert writer.add_sheet("Data", ["n"], [[n] for n in range(7)]) == 2
    finally:
        writer.close()

    sheets = _read_workbook(path)
    assert list(sheets) == ["Data"]
    assert sheets["Data"][-1] == ["[Truncated: only first 2 rows exported]"]


def test_the_workbook_allows_zip64(tmp_path: Path) -> None:
    """A full sheet of a few dozen columns puts its XML past the 2 GiB a plain
    zip entry holds, and xlsxwriter fails at close() -- after the export has
    already done all of its work."""
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    try:
        assert writer._workbook.allow_zip64 is True  # noqa: SLF001
    finally:
        writer.close()


def test_discard_releases_the_workbooks_temp_files(tmp_path: Path) -> None:
    """Abandoning a workbook leaks xlsxwriter's per-worksheet row-data file --
    it survives garbage collection -- so the timeout path has to let go of it
    explicitly rather than just dropping the writer."""
    writer = StreamingXlsxWriter(str(tmp_path / "out.xlsx"))
    writer.add_rolling_sheets("Data", ["n"], [[n] for n in range(5)])
    names = [
        worksheet.row_data_filename  # noqa: SLF001
        for worksheet in writer._workbook.worksheets()  # noqa: SLF001
    ]
    assert names
    assert all(os.path.exists(name) for name in names)

    writer.discard()

    assert not any(os.path.exists(name) for name in names)


def test_bytes_on_disk_grows_as_rows_are_written(tmp_path: Path) -> None:
    """``constant_memory`` spills each sheet's rows to a temp file and only
    builds the archive at close, so the target path stays empty throughout.
    What the writer has spilled is the only measure of an export's cost while
    it runs -- and the one a size ceiling can act on."""
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    try:
        assert writer.bytes_on_disk() == 0
        writer.add_rolling_sheets(
            "Data", ["n", "text"], ([n, "x" * 500] for n in range(2000))
        )
        spilled = writer.bytes_on_disk()
        assert spilled > 0
        # The file the export is for does not exist yet, which is why its
        # size cannot stand in for this.
        assert not os.path.exists(path) or os.path.getsize(path) < spilled
    finally:
        writer.close()


def test_bytes_on_disk_is_nothing_once_the_workbook_is_closed(
    tmp_path: Path,
) -> None:
    """``close`` removes the temp directory, so a stale count cannot outlive
    the rows it described."""
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    writer.add_rolling_sheets("Data", ["n"], ([n] for n in range(100)))
    writer.close()

    assert writer.bytes_on_disk() == 0

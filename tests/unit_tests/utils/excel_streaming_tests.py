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

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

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


def test_sheet_name_strips_xml_control_characters(tmp_path: Path) -> None:
    # Control characters forbidden by XML 1.0 (e.g. \x01, \x0b) must be stripped
    # so xl/workbook.xml remains valid XML and openpyxl can reopen the file.
    assert sanitize_sheet_name("1 - A\x01B\x0bC", set()) == "1 - ABC"

    out_path = str(tmp_path / "control_chars.xlsx")
    writer = StreamingXlsxWriter(out_path)
    writer.add_sheet("1 - A\x01B", ["col"], [[1]])
    writer.close()

    sheets = _read_workbook(out_path)
    assert list(sheets.keys()) == ["1 - AB"]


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
        (datetime(2020, 1, 2, 3, 4, 5), "2020-01-02T03:04:05"),
        (date(2020, 1, 2), "2020-01-02"),
    ],
)
def test_sanitize_cell(value: object, expected: object) -> None:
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


def test_sanitize_cell_out_of_range_decimal_keeps_exact_digits() -> None:
    # A Decimal too large for a float becomes inf (or, in edge cases, raises
    # OverflowError); it must keep its exact digits as text, as the chart
    # Excel export does, rather than blanking the cell.
    assert _sanitize_cell(Decimal("1E10000")) == "1" + "0" * 10000


@pytest.mark.parametrize(
    "value,expected",
    [
        # Beyond Excel's 15 significant digits: exact text, not the float64
        # rounding (9007199254740993 must not become 9007199254740992.0).
        (Decimal("9007199254740993"), "9007199254740993"),
        (Decimal("-9007199254740995"), "-9007199254740995"),
        (Decimal("12345678901234567890.123"), "12345678901234567890.123"),
        (Decimal("0.123456789012345678"), "0.123456789012345678"),
        # Too small for float64: must not underflow to 0.0 or a subnormal.
        (Decimal("1E-400"), "0." + "0" * 399 + "1"),
        (Decimal("1.23456789012345E-320"), "0." + "0" * 319 + "123456789012345"),
        # Fixed-point text past Excel's 32,767-char cell limit would be
        # truncated to a different number; scientific form stays exact.
        (Decimal("1E100000"), "1E+100000"),
        (Decimal("1E-100000"), "1E-100000"),
        # The same value built two ways must render the same: the
        # fixed-point construction keeps all 32,768 digits in str(), so
        # without folding trailing zeros into the exponent the writer
        # truncates it to a tenfold-smaller number.
        (Decimal("1" + "0" * 32767), "1E+32767"),
        (Decimal("1E+32767"), "1E+32767"),
        (Decimal("-1" + "0" * 32767), "-1E+32767"),
        (Decimal("-1E+32767"), "-1E+32767"),
        # Trailing zeros that alone push fixed-point past the limit fold
        # away: 32,767 ones with a ".0" suffix fit as the 32,767 digits,
        # in compact fixed-point, instead of blanking on the scientific
        # form's exponent. This writer adds no formula-quoting
        # apostrophe to negative text, so a negative value at exactly
        # 32,767 characters fits here even though the chart export,
        # which quotes it, must blank it; one more digit still blanks.
        (Decimal("1" * 32767 + ".0"), "1" * 32767),
        (Decimal("-" + "1" * 32766), "-" + "1" * 32766),
        (Decimal("-" + "1" * 32766 + ".0"), "-" + "1" * 32766),
        (Decimal("-" + "1" * 32767), ""),
        # Scientific form at exactly 32,767 characters fits here; the
        # chart export blanks it because its apostrophe takes it over.
        (
            Decimal((1, (1,) * 32762, -32767)),
            format(Decimal((1, (1,) * 32762, -32767)), "E"),
        ),
        # Below the minimum normal float (2.2250738585072014E-308) a
        # numeric cell is subnormal: 1E-308 passes a 15-digit comparison
        # yet the worksheet stored 9.999999999999999E-309, so these keep
        # their exact digits as text. Just above the minimum they stay
        # numeric cells.
        (Decimal("1E-308"), "0." + "0" * 307 + "1"),
        (Decimal("-1E-308"), "-0." + "0" * 307 + "1"),
        (Decimal("2.22E-308"), "0." + "0" * 307 + "222"),
        (Decimal("2.22507385850720E-308"), "0." + "0" * 307 + "222507385850720"),
        (Decimal("2.22507385850721E-308"), 2.22507385850721e-308),
        (Decimal("2.23E-308"), 2.23e-308),
        (Decimal("-2.23E-308"), -2.23e-308),
        # More significant digits than one cell can hold: no exact
        # rendering fits, so the cell is blank rather than truncated
        # to a different number.
        (Decimal("1234567890" * 4000), ""),
        (Decimal("-" + "1234567890" * 4000), ""),
        # Exactly representable decimals stay numeric cells.
        (Decimal("42.5"), 42.5),
        (Decimal("1000000000000000"), 1000000000000000.0),
        (Decimal("1.2300"), 1.23),
    ],
)
def test_sanitize_cell_decimal_precision(value: Decimal, expected: object) -> None:
    assert _sanitize_cell(value) == expected


def test_writer_keeps_decimal_precision(tmp_path: Path) -> None:
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    writer.add_sheet(
        "data",
        ["amount"],
        [[Decimal("9007199254740993")], [Decimal("42.5")]],
    )
    writer.close()

    sheets = _read_workbook(path)
    assert sheets["data"] == [["amount"], ["9007199254740993"], [42.5]]


def test_writer_decimal_cell_limit_and_subnormal(tmp_path: Path) -> None:
    # Both constructions of 10**32767 land in the workbook as the same
    # exact text (not a 32,767-char truncation), and the subnormal
    # 1E-308 keeps its exact digits instead of the float's binary value.
    # At the limit itself, 32,767 ones with a ".0" suffix fit in compact
    # fixed-point, and a negative value of exactly 32,767 characters
    # fits because this writer adds no quoting apostrophe to it.
    path = str(tmp_path / "out.xlsx")
    writer = StreamingXlsxWriter(path)
    writer.add_sheet(
        "data",
        ["amount"],
        [
            [Decimal("1" + "0" * 32767)],
            [Decimal("1E+32767")],
            [Decimal("1E-308")],
            [Decimal("1" * 32767 + ".0")],
            [Decimal("-" + "1" * 32766)],
        ],
    )
    writer.close()

    sheets = _read_workbook(path)
    assert sheets["data"] == [
        ["amount"],
        ["1E+32767"],
        ["1E+32767"],
        ["0." + "0" * 307 + "1"],
        ["1" * 32767],
        ["-" + "1" * 32766],
    ]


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


def test_add_summary_sheet_with_sheet_links(tmp_path: Path) -> None:
    path = str(tmp_path / "summary.xlsx")
    writer = StreamingXlsxWriter(path)
    writer.add_sheet("Quarterly Revenue: Men's Clothing", ["a"], [[1], [2]])
    writer.add_image_sheet("Chart Image", _PNG_1x1)
    writer.add_summary_sheet(
        "Export Summary",
        ["Exported at (UTC): 2026-12-15 00:00:00 UTC"],
        sheet_links=writer.sheets,
    )
    writer.close()

    sheets = _read_workbook(path)
    assert "Export Summary" in sheets
    # The table of contents makes the sheet three columns wide, so every row
    # read back is padded to three cells.
    assert sheets["Export Summary"] == [
        ["Exported at (UTC): 2026-12-15 00:00:00 UTC", None, None],
        [None, None, None],
        ["Chart", "Sheet", "Rows"],
        [
            "Quarterly Revenue: Men's Clothing",
            "Quarterly Revenue_ Men's Clothi",
            2,
        ],
        ["Chart Image", "Chart Image", "image"],
    ]

    # Each title links to its sheet, with the apostrophe in the name doubled.
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.load_workbook(path)
    summary = workbook["Export Summary"]
    assert summary["A4"].hyperlink.location == "'Quarterly Revenue_ Men''s Clothi'!A1"
    assert summary["A5"].hyperlink.location == "'Chart Image'!A1"
    workbook.close()


def test_add_summary_sheet_strips_control_chars_from_link_display(
    tmp_path: Path,
) -> None:
    path = str(tmp_path / "control_chars.xlsx")
    title = "10 - " + "A" * 40 + " tail\x0bmore"
    writer = StreamingXlsxWriter(path)
    writer.add_sheet(title, ["a"], [[1]])
    writer.add_summary_sheet("Export Summary", [], sheet_links=writer.sheets)
    writer.close()

    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.load_workbook(path)
    summary = workbook["Export Summary"]
    assert summary["A2"].value == "10 - " + "A" * 40 + " tailmore"
    workbook.close()

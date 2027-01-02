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
import zipfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest
from openpyxl import load_workbook
from pandas.api.types import is_numeric_dtype
from pandas.io.formats.excel import ExcelFormatter

from superset.utils.core import GenericDataType
from superset.utils.excel import (
    _BodyWriter,
    apply_column_types,
    df_to_excel,
    NEUTRAL_DOCUMENT_PROPERTIES,
    NEUTRAL_TIMESTAMP,
    quote_formulas,
    strip_timezones_for_excel,
)


def test_timezone_conversion() -> None:
    """
    Timezone-aware values are stored as naive Excel datetimes (wall clock).
    """
    df = pd.DataFrame({"dt": [datetime(2023, 1, 1, 0, 0, tzinfo=timezone.utc)]})
    apply_column_types(df, [GenericDataType.TEMPORAL])
    assert df["dt"].tolist() == [datetime(2023, 1, 1, 0, 0)]
    contents = df_to_excel(df)
    exported = pd.read_excel(io.BytesIO(contents))["dt"][0]
    assert pd.Timestamp(exported) == pd.Timestamp("2023-01-01 00:00:00")


def test_timezone_keeps_wall_clock_not_utc_shift() -> None:
    """
    Offsets are dropped without converting to UTC.

    2023-01-01 00:00 in UTC+3 must remain midnight, not 2022-12-31 21:00.
    """
    plus_three = timezone(timedelta(hours=3))
    df = pd.DataFrame({"dt": [datetime(2023, 1, 1, 0, 0, tzinfo=plus_three)]})
    apply_column_types(df, [GenericDataType.TEMPORAL])
    assert df["dt"].iloc[0] == datetime(2023, 1, 1, 0, 0)


def test_timezone_aware_index_exports() -> None:
    """Pivot-style indexes with tz-aware timestamps still serialize to Excel."""
    index = pd.DatetimeIndex(
        [datetime(2024, 6, 1, 12, 0, tzinfo=timezone.utc)],
        name="ds",
    )
    df = pd.DataFrame({"value": [1.5]}, index=index)
    contents = df_to_excel(df)
    result = pd.read_excel(io.BytesIO(contents), index_col=0)
    assert pd.Timestamp(result.index[0]) == pd.Timestamp("2024-06-01 12:00:00")


def test_quote_formulas() -> None:
    """
    Test that formulas are quoted in Excel.
    """
    df = pd.DataFrame({"formula": ["=SUM(A1:A2)", "normal", "@SUM(A1:A2)"]})
    contents = df_to_excel(df)
    assert pd.read_excel(io.BytesIO(contents))["formula"].tolist() == [
        "'=SUM(A1:A2)",
        "normal",
        "'@SUM(A1:A2)",
    ]


def test_quote_formulas_with_leading_whitespace() -> None:
    """
    Formulas are quoted even when a space, tab, or newline comes first.

    Whitespace in front of the prefix stops XlsxWriter recognising a formula at
    all, so a value with whitespace in front of it is written as a plain string
    cell whether or not it is quoted. This is an export-consistency check
    rather than a guard against the workbook evaluating anything: the streaming
    writer (``excel_streaming``) and the CSV writer both strip before reading
    the prefix, so without this the same cell goes out quoted from two of the
    three paths and bare from this one.
    """
    df = pd.DataFrame(
        {"formula": [" =1+1", "\t=1+1", "\n=1+1", "  @SUM(A1)", "normal"]}
    )
    contents = df_to_excel(df)
    assert pd.read_excel(io.BytesIO(contents))["formula"].tolist() == [
        "' =1+1",
        "'\t=1+1",
        "'\n=1+1",
        "'  @SUM(A1)",
        "normal",
    ]


def test_quote_formulas_leaves_blank_and_whitespace_only_cells_alone() -> None:
    """
    A cell that is empty or holds only whitespace comes back unchanged.

    ``lstrip`` leaves nothing to inspect in either, so testing the stripped
    value before reading its first character is what keeps a whitespace-only
    cell from raising ``IndexError``. The plain ``len(value)`` guard this
    replaced only covered the empty string, because it read the first
    character of the original value rather than of the stripped one.

    The assertion is made on ``quote_formulas`` directly rather than through a
    round-trip, since a blank cell reads back out of a sheet as a missing value
    and would hide the result.
    """
    df = pd.DataFrame({"cell": ["", " \t\n", "   "]})

    assert quote_formulas(df)["cell"].tolist() == ["", " \t\n", "   "]


def test_quote_formulas_in_headers_and_index() -> None:
    """
    Test that formulas in column headers and index labels are quoted too.

    Pivot exports promote data values into the column MultiIndex and row
    index, so hostile warehouse strings can end up there.
    """
    df = pd.DataFrame(
        {"=SUM(A1:A2)": ["normal"]},
        index=pd.Index(['=cmd|" /C calc"!A0'], name="label"),
    )
    contents = df_to_excel(df)
    result = pd.read_excel(io.BytesIO(contents), index_col=0)
    assert result.columns.tolist() == ["'=SUM(A1:A2)"]
    assert result.index.tolist() == ['\'=cmd|" /C calc"!A0']


def test_quote_formulas_in_axis_names() -> None:
    """
    Test that formula-triggering axis *names* are quoted too, not just axis
    labels/values. Pivot exports can promote a warehouse-controlled column
    name to ``df.index.name`` (or a MultiIndex level name), and pandas
    writes those names into the sheet as header cells. ``rename`` alone
    leaves these untouched since they are a separate attribute from the
    axis labels/values, so this is asserted directly against the
    ``quote_formulas`` output rather than round-tripped through
    ``read_excel``, whose header parsing doesn't reliably preserve the
    columns-axis name.
    """
    df = pd.DataFrame(
        {"value": ["normal"]},
        index=pd.Index(["row"], name="=SUM(A1:A2)"),
    )
    df.columns.name = "+cmd"
    result = quote_formulas(df)
    assert result.index.name == "'=SUM(A1:A2)"
    assert result.columns.name == "'+cmd"

    # exercised end-to-end to confirm it doesn't error when the axis names
    # are written out as sheet header cells
    df_to_excel(df)


def test_quote_formulas_in_array_formula_form() -> None:
    """
    A string wrapped in ``{=`` and ``}`` goes out as text, not an array formula.

    XlsxWriter stores that form as an array formula cell, so it needs the quote
    as much as a leading ``=`` does, in cells, headers, index labels and axis
    names alike.
    """
    df = pd.DataFrame(
        {"{=1+1}": ["{=SUM(A1:A2)}", " {=1+1}"]},
        index=pd.Index(["{=2+2}", "row"], name="{=3+3}"),
    )

    sheet = load_workbook(io.BytesIO(df_to_excel(df))).active
    cells = [cell for row in sheet.iter_rows() for cell in row]

    assert [cell.value for cell in cells] == [
        "'{=3+3}",
        "'{=1+1}",
        "'{=2+2}",
        "'{=SUM(A1:A2)}",
        "row",
        "' {=1+1}",
    ]
    assert {cell.data_type for cell in cells} == {"s"}


@pytest.mark.parametrize(
    "value",
    [
        pytest.param('{"a": 1}', id="json"),
        pytest.param("{1+1}", id="no equals sign"),
        pytest.param("{=1+1", id="no closing brace"),
        pytest.param("{=1+1} ", id="trailing space"),
    ],
)
def test_quote_formulas_leaves_other_braced_text_alone(value: str) -> None:
    """
    Only the exact array-formula form is quoted.

    XlsxWriter stores each of these as a plain string, so quoting one would
    change what the cell reads for nothing.
    """
    df = pd.DataFrame({"cell": [value]})

    cell = load_workbook(io.BytesIO(df_to_excel(df, index=False))).active["A2"]

    assert cell.value == value
    assert cell.data_type == "s"


def test_df_to_excel_keeps_url_like_strings_verbatim() -> None:
    """
    URL-like values are text, not links: as links, a URL over Excel's length
    limit is dropped and mailto:/internal: values lose their prefix.
    """
    values = [
        "https://example.com/" + "a" * 2100,
        "mailto:someone@example.com",
        "internal:Sheet2!A1",
    ]
    df = pd.DataFrame({"cell": values})

    sheet = load_workbook(io.BytesIO(df_to_excel(df, index=False))).active

    assert [row[0].value for row in sheet.iter_rows(min_row=2)] == values
    assert all(row[0].hyperlink is None for row in sheet.iter_rows(min_row=2))


def test_document_properties_are_neutral() -> None:
    """
    Test that exported workbooks do not carry identifying document properties.
    """
    df = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})
    contents = df_to_excel(df, index=False)

    workbook = load_workbook(io.BytesIO(contents))
    properties = workbook.properties

    # Authoring/descriptive fields are cleared.
    for field in (
        "creator",
        "lastModifiedBy",
        "title",
        "subject",
        "description",
        "keywords",
        "category",
    ):
        value = getattr(properties, field)
        assert value in (None, ""), f"{field} should be empty, got {value!r}"

    # Timestamps are pinned to a fixed, neutral value rather than the
    # actual generation time.
    assert properties.created == NEUTRAL_TIMESTAMP
    assert properties.modified == NEUTRAL_TIMESTAMP


def test_column_data_types_with_one_numeric_column():
    df = pd.DataFrame(
        {
            "col0": ["123", "1", "2", "3"],
            "col1": ["456", "5.67", "0", ".45"],
            "col2": [
                datetime(2023, 1, 1, 0, 0, tzinfo=timezone.utc),
                datetime(2023, 1, 2, 0, 0, tzinfo=timezone.utc),
                datetime(2023, 1, 3, 0, 0, tzinfo=timezone.utc),
                datetime(2023, 1, 4, 0, 0, tzinfo=timezone.utc),
            ],
            "col3": ["True", "False", "True", "False"],
        }
    )
    coltypes: list[GenericDataType] = [
        GenericDataType.STRING,
        GenericDataType.NUMERIC,
        GenericDataType.TEMPORAL,
        GenericDataType.BOOLEAN,
    ]

    # only col1 should be converted to numeric, according to coltypes definition
    assert not is_numeric_dtype(df["col1"])
    apply_column_types(df, coltypes)
    assert not is_numeric_dtype(df["col0"])
    assert is_numeric_dtype(df["col1"])
    assert not is_numeric_dtype(df["col2"])
    assert not is_numeric_dtype(df["col3"])


def test_column_data_types_with_failing_conversion():
    df = pd.DataFrame(
        {
            "col0": ["123", "1", "2", "3"],
            "col1": ["456", "non_numeric_value", "0", ".45"],
            "col2": [
                datetime(2023, 1, 1, 0, 0, tzinfo=timezone.utc),
                datetime(2023, 1, 2, 0, 0, tzinfo=timezone.utc),
                datetime(2023, 1, 3, 0, 0, tzinfo=timezone.utc),
                datetime(2023, 1, 4, 0, 0, tzinfo=timezone.utc),
            ],
            "col3": ["True", "False", "True", "False"],
        }
    )
    coltypes: list[GenericDataType] = [
        GenericDataType.STRING,
        GenericDataType.NUMERIC,
        GenericDataType.TEMPORAL,
        GenericDataType.BOOLEAN,
    ]

    # should not fail neither convert
    assert not is_numeric_dtype(df["col1"])
    apply_column_types(df, coltypes)
    assert not is_numeric_dtype(df["col0"])
    assert not is_numeric_dtype(df["col1"])
    assert not is_numeric_dtype(df["col2"])
    assert not is_numeric_dtype(df["col3"])


def test_apply_column_types_with_duplicate_column_labels() -> None:
    """
    Test that duplicate column labels do not break the export.

    The verbose_map rename in QueryContextProcessor.get_data can collapse two
    columns onto the same label, which used to raise
    "'DataFrame' object has no attribute 'dtype'".
    """
    df = pd.DataFrame(
        [
            ["1", datetime(2023, 1, 1, 0, 0, tzinfo=timezone.utc), "2"],
            ["3", datetime(2023, 1, 2, 0, 0, tzinfo=timezone.utc), "4"],
        ],
        columns=["dupe", "dupe", "other"],
    )
    coltypes: list[GenericDataType] = [
        GenericDataType.STRING,
        GenericDataType.TEMPORAL,
        GenericDataType.NUMERIC,
    ]

    apply_column_types(df, coltypes)

    # each position is typed independently, despite sharing a label
    assert not is_numeric_dtype(df.iloc[:, 0])
    assert list(df.iloc[:, 1]) == [
        datetime(2023, 1, 1, 0, 0),
        datetime(2023, 1, 2, 0, 0),
    ]
    assert is_numeric_dtype(df.iloc[:, 2])

    contents = df_to_excel(df, index=False)
    assert pd.read_excel(io.BytesIO(contents)).shape == (2, 3)


def test_quote_formulas_with_duplicate_column_labels() -> None:
    """A label lookup can select both columns as a DataFrame."""
    df = pd.DataFrame(
        [["=SUM(A1:A2)", "@SUM(A1:A2)", "normal"]],
        columns=["dupe", "dupe", "other"],
    )

    result = quote_formulas(df)

    assert result.iloc[0].tolist() == ["'=SUM(A1:A2)", "'@SUM(A1:A2)", "normal"]


def test_quote_formulas_with_categorical_dtype() -> None:
    """Categorical string columns must not reach the workbook as formulas.

    A ``CategoricalDtype`` column is neither an object nor a string dtype,
    so dtype-based quoting skipped it and XlsxWriter stored a leading-``=``
    category as a live formula cell. The CSV writer already escapes
    categorical columns for exactly this reason.
    """
    df = pd.DataFrame(
        {
            "label": pd.Categorical(["=2+2", "plain", "+1+1"]),
            "value": [1, 2, 3],
        }
    )
    sheet = load_workbook(io.BytesIO(df_to_excel(df, index=False))).active
    assert sheet["A2"].value == "'=2+2"
    assert sheet["A2"].data_type == "s"
    assert sheet["A3"].value == "plain"
    assert sheet["A4"].value == "'+1+1"
    assert sheet["A4"].data_type == "s"


def test_quote_formulas_preserves_unmodified_category_dtype() -> None:
    """Preserve category values and dtype when nothing needs quoting."""
    # Mapping would infer an integer dtype even though the values stay the same.
    categories = pd.Index([1, 2], dtype=object)
    df = pd.DataFrame({"label": pd.Categorical.from_codes([0, 1], categories)})

    pd.testing.assert_frame_equal(quote_formulas(df.copy()), df)


def test_quote_formulas_with_dedicated_string_dtype() -> None:
    """
    Test that formulas are quoted in columns using the dedicated string dtype.

    pandas 3 gives string columns a ``str`` dtype rather than ``object``, so an
    object-only dtype check would skip them and leave formulas unquoted.
    """
    df = pd.DataFrame({"formula": pd.array(["=SUM(A1:A2)", "normal"], dtype="string")})

    result = quote_formulas(df)

    assert result["formula"].tolist() == ["'=SUM(A1:A2)", "normal"]


def test_column_data_types_with_large_numeric_values():
    df = pd.DataFrame(
        {
            "big_number": [
                10**14,
                999999999999999,
                10**15 + 1,
                10**16,
                1100108628127863,
                2**54,
            ],
        }
    )
    apply_column_types(df, [GenericDataType.NUMERIC])
    assert df["big_number"].tolist() == [
        100000000000000,
        999999999999999,
        "1000000000000001",
        "10000000000000000",
        "1100108628127863",
        "18014398509481984",
    ]


def test_numeric_column_with_blanks_preserves_large_integers() -> None:
    """Blank cells must not round integers before Excel's text conversion."""
    large = 2**53 + 1
    df = pd.DataFrame({"value": pd.Series([large, None, 3], dtype=object)})
    apply_column_types(df, [GenericDataType.NUMERIC])
    sheet = load_workbook(io.BytesIO(df_to_excel(df, index=False))).active
    assert sheet["A2"].value == str(large)
    assert sheet["A2"].data_type == "s"
    assert sheet["A3"].value is None
    assert sheet["A4"].value == 3
    assert sheet["A4"].data_type == "n"


@pytest.mark.parametrize(
    "values, expected",
    [
        pytest.param(
            [2**53 + 1, None, 7, -(2**53 + 3)],
            ["9007199254740993", None, 7, "'-9007199254740995"],
            id="python-integers",
        ),
        pytest.param(
            [np.int64(2**53 + 1), None, np.int64(7), np.int64(-(2**63))],
            ["9007199254740993", None, 7, "'-9223372036854775808"],
            id="numpy-integers",
        ),
        pytest.param(
            [2**63 - 1, np.int64(2**63 - 1), None, np.int64(-7)],
            ["9223372036854775807", "9223372036854775807", None, -7],
            id="python-and-numpy-integers",
        ),
    ],
)
def test_apply_column_types_object_big_integers_exact(
    values: list[object], expected: list[object]
) -> None:
    """Nullable integers (an object column) keep every digit in the workbook.

    Values beyond 10**15 become text, smaller values stay numeric cells, nulls
    stay blank, and negative text keeps the formula-quoting prefix.
    """
    df = pd.DataFrame({"value": pd.Series(values, dtype=object)})

    apply_column_types(df, [GenericDataType.NUMERIC])
    sheet = load_workbook(io.BytesIO(df_to_excel(df, index=False))).active

    assert [row[0].value for row in sheet.iter_rows(min_row=2)] == expected


def test_apply_column_types_decimals_exact() -> None:
    """Decimals Excel cannot hold exactly keep every digit in the workbook.

    NUMERIC/DECIMAL columns arrive as ``Decimal`` objects. Converting them
    through float64 before the large-number text conversion rounds values
    such as 9007199254740993 to 9007199254740992.0, so the workbook must
    carry the exact digits as text while in-range decimals stay numeric.
    """
    df = pd.DataFrame(
        {
            "value": pd.Series(
                [
                    Decimal("9007199254740993"),
                    Decimal("12345678901234567890.123"),
                    Decimal("0.123456789012345678"),
                    Decimal("42.5"),
                    None,
                    Decimal("-9007199254740995"),
                ],
                dtype=object,
            )
        }
    )

    apply_column_types(df, [GenericDataType.NUMERIC])
    sheet = load_workbook(io.BytesIO(df_to_excel(df, index=False))).active

    assert [row[0].value for row in sheet.iter_rows(min_row=2)] == [
        "9007199254740993",
        "12345678901234567890.123",
        "0.123456789012345678",
        42.5,
        None,
        "'-9007199254740995",
    ]
    # the in-range decimal stays a numeric cell
    assert sheet["A5"].data_type == "n"


def test_apply_column_types_decimal_non_finite() -> None:
    """Non-finite Decimals export like their float counterparts.

    Decimal NaN stays a blank cell and infinities become text, matching
    the float path in ``_large_number_as_text``.
    """
    df = pd.DataFrame(
        {
            "value": pd.Series(
                [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")],
                dtype=object,
            )
        }
    )

    apply_column_types(df, [GenericDataType.NUMERIC])
    sheet = load_workbook(io.BytesIO(df_to_excel(df, index=False))).active

    assert [row[0].value for row in sheet.iter_rows(min_row=2)] == [
        None,
        "Infinity",
        "'-Infinity",
    ]


def test_apply_column_types_decimal_underflow_stays_exact() -> None:
    """Decimals too small for float64 keep their exact digits as text.

    ``float(Decimal("1E-400"))`` underflows to ``0.0`` and subnormal
    magnitudes lose significant digits, so values a numeric cell cannot
    hold to Excel's 15 significant digits must export as exact text
    instead of silently becoming zero or a rounded subnormal.
    """
    df = pd.DataFrame(
        {
            "value": pd.Series(
                [
                    Decimal("1E-400"),
                    Decimal("1.23456789012345E-320"),
                    Decimal("0.000001"),
                    Decimal("0"),
                ],
                dtype=object,
            )
        }
    )

    apply_column_types(df, [GenericDataType.NUMERIC])
    sheet = load_workbook(io.BytesIO(df_to_excel(df, index=False))).active

    assert [row[0].value for row in sheet.iter_rows(min_row=2)] == [
        format(Decimal("1E-400"), "f"),
        format(Decimal("1.23456789012345E-320"), "f"),
        0.000001,
        0.0,
    ]
    # the in-range decimals stay numeric cells
    assert sheet["A4"].data_type == "n"
    assert sheet["A5"].data_type == "n"


def test_apply_column_types_decimal_cell_limit_and_subnormal() -> None:
    """Chart exports share the dashboard helper's Decimal edge cases.

    Both constructions of 10**32767 render as the same compact exact
    text instead of the fixed-point one being truncated by the writer
    to a tenfold-smaller number, and 1E-308 -- below the minimum normal
    float, so subnormal as a numeric cell -- keeps its exact digits
    instead of reaching the worksheet as 9.999999999999999E-309.
    """
    df = pd.DataFrame(
        {
            "value": pd.Series(
                [
                    Decimal("1" + "0" * 32767),
                    Decimal("1E+32767"),
                    Decimal("1E-308"),
                    Decimal("-1E-308"),
                    Decimal("2.23E-308"),
                ],
                dtype=object,
            )
        }
    )

    apply_column_types(df, [GenericDataType.NUMERIC])
    sheet = load_workbook(io.BytesIO(df_to_excel(df, index=False))).active

    assert [row[0].value for row in sheet.iter_rows(min_row=2)] == [
        "1E+32767",
        "1E+32767",
        "0." + "0" * 307 + "1",
        # Negative text is quoted like other formula-like strings.
        "'-0." + "0" * 307 + "1",
        2.23e-308,
    ]
    assert sheet["A6"].data_type == "n"


def test_apply_column_types_decimal_overflow_and_cell_limit_edges() -> None:
    """Exponents past the default context and the exact cell limit.

    ``Decimal("1E+1000000")`` must not raise ``decimal.Overflow`` from
    context-sensitive ``abs``/``normalize`` in the shared helper. A
    negative value at exactly 32,767 fixed-point characters gains the
    chart export's formula-quoting apostrophe, so it exports blank
    rather than losing its last digit to the writer; one digit shorter
    fits. A value with adjusted exponent -6 whose fixed-point form is
    too long still fits in scientific form and must not be blanked.
    Trailing zeros that alone push fixed-point past the limit fold away
    instead: 32,767 ones with a ``.0`` suffix export as the 32,767
    digits, while the negative form at the same digit count still
    leaves no room for the apostrophe and exports blank.
    """
    small_exponent = Decimal((0, (1,) * 32762, -32767))
    df = pd.DataFrame(
        {
            "value": pd.Series(
                [
                    Decimal("1E+1000000"),
                    Decimal("-" + "1" * 32766),
                    Decimal("-" + "1" * 32765),
                    small_exponent,
                    Decimal("1" * 32767 + ".0"),
                    Decimal("-" + "1" * 32766 + ".0"),
                    # Scientific form at exactly 32,767 characters: the
                    # apostrophe takes it over, so this blanks here while
                    # the dashboard writer keeps it.
                    Decimal((1, (1,) * 32762, -32767)),
                    Decimal("-" + "1" * 32765 + ".0"),
                ],
                dtype=object,
            )
        }
    )

    apply_column_types(df, [GenericDataType.NUMERIC])
    sheet = load_workbook(io.BytesIO(df_to_excel(df, index=False))).active

    assert [row[0].value for row in sheet.iter_rows(min_row=2)] == [
        "1E+1000000",
        None,
        "'-" + "1" * 32765,
        format(small_exponent, "E"),
        "1" * 32767,
        None,
        None,
        "'-" + "1" * 32765,
    ]


def test_apply_column_types_decimal_scale_padding_stays_numeric() -> None:
    """Scale-padded Decimals within 15 significant digits stay numeric.

    A ``DECIMAL(18, 6)`` value such as ``1234567890.500000`` carries
    trailing zeros from the column scale; counting them as significant
    digits tips an exactly representable value into text, where
    spreadsheet formulas such as ``SUM`` skip it. Only the normalized
    (significant) digits count against Excel's 15-digit storage, so a
    value with 16 significant digits still exports as exact text.
    """
    df = pd.DataFrame(
        {
            "value": pd.Series(
                [
                    Decimal("1234567890.500000"),
                    Decimal("123456789012.340000"),
                    Decimal("999999999999999.9"),
                    Decimal("123.450000"),
                ],
                dtype=object,
            )
        }
    )

    apply_column_types(df, [GenericDataType.NUMERIC])
    sheet = load_workbook(io.BytesIO(df_to_excel(df, index=False))).active

    assert [row[0].value for row in sheet.iter_rows(min_row=2)] == [
        1234567890.5,
        123456789012.34,
        "999999999999999.9",
        123.45,
    ]
    # the scale-padded decimals stay numeric cells
    assert sheet["A2"].data_type == "n"
    assert sheet["A3"].data_type == "n"
    assert sheet["A5"].data_type == "n"


def test_apply_column_types_numeric_type_error_falls_back_to_text() -> None:
    """A numeric column ``to_numeric`` cannot convert falls back to text.

    ``pd.to_numeric`` raises ``TypeError`` (not ``ValueError``) for values
    such as lists; the fallback to string conversion must cover both.
    """
    df = pd.DataFrame({"value": pd.Series([[1, 2], [3]], dtype=object)})
    apply_column_types(df, [GenericDataType.NUMERIC])
    assert df["value"].tolist() == ["[1, 2]", "[3]"]


def _workbook_parts(contents: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(contents)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _pandas_workbook(df: pd.DataFrame, **kwargs: Any) -> bytes:
    """The workbook ``df_to_excel`` builds when pandas writes every cell."""
    output = io.BytesIO()
    df = quote_formulas(strip_timezones_for_excel(df))
    with pd.ExcelWriter(
        output,
        engine="xlsxwriter",
        engine_kwargs={"options": {"strings_to_urls": False}},
    ) as writer:
        df.to_excel(writer, **kwargs)
        writer.book.set_properties(NEUTRAL_DOCUMENT_PROPERTIES)
    return output.getvalue()


_EQUIVALENCE_FRAMES: dict[str, pd.DataFrame] = {
    "strings": pd.DataFrame(
        {
            "text": ["a", "", None, "=1+1", " =cmd", "{=SUM(A1)}", "{json}", "é ✓"],
            "str_dtype": pd.Series(
                ["x", None, "", "-5", "+1", "@a", "y", "z"], dtype="str"
            ),
        }
    ),
    "numbers": pd.DataFrame(
        {
            "int": np.array([1, -2, 0, 2**62], dtype="int64"),
            "uint": np.array([1, 2, 3, 2**63 + 5], dtype="uint64"),
            "float": [1.5, np.nan, np.inf, -np.inf],
            "float32": np.array([0.1, np.nan, 3, -1], dtype="float32"),
            "bool": [True, False, True, False],
            "nullable_int": pd.array([1, None, 3, 4], dtype="Int64"),
            "nullable_bool": pd.array([True, None, False, True], dtype="boolean"),
        }
    ),
    "temporal": pd.DataFrame(
        {
            "datetime": pd.to_datetime(
                ["2024-01-02 03:04:05", None, "2024-03-04 00:00:00"]
            ),
            "date": [datetime(2024, 1, 2).date(), None, datetime(2024, 5, 6).date()],
            "timedelta": pd.to_timedelta(["1 day", "2 hours", None]),
            "aware": pd.to_datetime(
                ["2024-01-02 03:04:05", None, "2024-03-04 00:00:00"]
            ).tz_localize("America/New_York"),
            "time": [
                datetime(2024, 1, 1, 12, 30).time(),
                None,
                datetime(2024, 1, 1, 1, 2).time(),
            ],
        }
    ),
    "objects": pd.DataFrame(
        {
            "mixed": pd.Series(
                [1, 2.5, "x", None, np.int64(7), Decimal("1.25"), [1, 2], {"a": 1}],
                dtype=object,
            ),
            "decimal": pd.Series(
                [Decimal("1.5"), Decimal("NaN"), None, Decimal("-2")] * 2,
                dtype=object,
            ),
            "category": pd.Categorical(["a", "b", None, "a"] * 2),
            "floats_as_objects": pd.Series(
                [1.0, np.nan, np.inf, 2, 3, -np.inf, None, 4], dtype=object
            ),
        }
    ),
    "labels": pd.DataFrame(
        [[1, "a", 2.5], [2, "b", 3.5]],
        columns=[0, "=bad", pd.Timestamp("2024-01-01")],
    ),
    "duplicate_labels": pd.DataFrame([[1, "a"], [2, "b"]], columns=["x", "x"]),
    "empty": pd.DataFrame({"a": pd.Series([], dtype="int64"), "b": []}),
    "no_columns": pd.DataFrame(index=range(3)),
}


@pytest.mark.parametrize("name", sorted(_EQUIVALENCE_FRAMES))
@pytest.mark.parametrize(
    "kwargs",
    [
        {"index": False},
        {"index": False, "sheet_name": "Data", "na_rep": "N/A", "inf_rep": "INF"},
    ],
)
def test_df_to_excel_matches_pandas_workbook(name: str, kwargs: dict[str, Any]) -> None:
    """
    Chart downloads write data cells directly; the workbook stays the one pandas
    writes, part for part.
    """
    df = _EQUIVALENCE_FRAMES[name]

    assert _workbook_parts(df_to_excel(df.copy(), **kwargs)) == _workbook_parts(
        _pandas_workbook(df.copy(), **kwargs)
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"index": True},
        {"index": False, "startrow": 2},
        {"index": False, "float_format": "%.2f"},
    ],
)
def test_df_to_excel_keeps_pandas_for_other_layouts(kwargs: dict[str, Any]) -> None:
    """Index columns and other ``to_excel`` options are left to pandas."""
    df = pd.DataFrame({"a": [1.234, 2.0], "b": ["x", "y"]}, index=["r1", "r2"])

    assert _workbook_parts(df_to_excel(df.copy(), **kwargs)) == _workbook_parts(
        _pandas_workbook(df.copy(), **kwargs)
    )


def test_df_to_excel_does_not_format_data_cells_through_pandas() -> None:
    """
    Large downloads spent most of their time in pandas' per-cell ``to_excel``
    formatting; only the header row goes through it.
    """
    df = pd.DataFrame(
        {
            "n": range(200),
            "label": [f"value_{i}" for i in range(200)],
            "metric": [i * 1.5 for i in range(200)],
        }
    )
    original = ExcelFormatter._format_value

    with patch.object(
        ExcelFormatter, "_format_value", autospec=True, side_effect=original
    ) as format_value:
        contents = df_to_excel(df, index=False)

    assert format_value.call_count == len(df.columns)
    sheet = load_workbook(io.BytesIO(contents)).active
    assert [cell.value for cell in sheet[1]] == ["n", "label", "metric"]
    assert [cell.value for cell in sheet[201]] == [199, "value_199", 298.5]


def test_df_to_excel_rejects_timezone_aware_object_values() -> None:
    """A tz-aware value the frame still carries raises like ``to_excel``."""
    aware = datetime(2024, 1, 1, tzinfo=timezone.utc)
    writer = MagicMock()
    body = _BodyWriter(writer, MagicMock(), na_rep="", inf_rep="inf")

    with pytest.raises(ValueError, match="Excel does not support datetimes"):
        body.write_column(0, 1, pd.Series([aware], dtype=object))


def test_df_to_excel_blank_sheet_name_uses_pandas() -> None:
    """
    A blank ``sheet_name`` (e.g. from ``EXCEL_EXPORT``) is renamed by
    xlsxwriter, so the frame is written by pandas rather than failing.
    """
    df = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})

    contents = df_to_excel(df.copy(), index=False, sheet_name="")

    assert _workbook_parts(contents) == _workbook_parts(
        _pandas_workbook(df.copy(), index=False, sheet_name="")
    )


def test_df_to_excel_lists_applied_filters_on_a_second_sheet() -> None:
    workbook = load_workbook(
        io.BytesIO(
            df_to_excel(
                pd.DataFrame({"a": [1]}),
                index=False,
                applied_filters=[["Provider", "=1+1"]],
            )
        )
    )

    assert workbook.sheetnames == ["Sheet1", "Applied filters"]
    assert list(workbook["Applied filters"].values) == [
        ("Filter", "Value"),
        ("Provider", "'=1+1"),
    ]

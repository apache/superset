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


from csv import QUOTE_NONE
from decimal import Decimal
from typing import Any
from unittest import mock

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
from pandas.api.types import is_datetime64_any_dtype
from pytest_mock import MockerFixture

from superset.utils import csv, json
from superset.utils.core import GenericDataType
from superset.utils.csv import (
    chart_data_to_dataframe,
    df_to_escaped_csv,
    get_chart_csv_data,
    get_chart_dataframe,
)


def test_escape_value():
    result = csv.escape_value("value")
    assert result == "value"

    result = csv.escape_value("-10")
    assert result == "-10"

    result = csv.escape_value("@value")
    assert result == "'@value"

    result = csv.escape_value("+value")
    assert result == "'+value"

    result = csv.escape_value("-value")
    assert result == "'-value"

    result = csv.escape_value("=value")
    assert result == "'=value"

    result = csv.escape_value("|value")
    assert result == r"'\|value"

    result = csv.escape_value("%value")
    assert result == "'%value"

    result = csv.escape_value("=cmd|' /C calc'!A0")
    assert result == r"'=cmd\|' /C calc'!A0"

    result = csv.escape_value('""=10+2')
    assert result == '\'""=10+2'

    result = csv.escape_value(" =10+2")
    assert result == "' =10+2"

    result = csv.escape_value('  ""=10+2')
    assert result == '\'  ""=10+2'

    # A leading tab or carriage return followed by a dangerous char was already
    # handled by \s{1,} in the pre-existing regex. The cases below test the
    # new behavior: tab/CR alone (not followed by a dangerous char) are now
    # also treated as dangerous prefixes because some spreadsheet software trims
    # leading whitespace and then evaluates the remaining content as a formula.
    result = csv.escape_value("\t10")
    assert result == "'\t10"

    result = csv.escape_value("\rfoo")
    assert result == "'\rfoo"


def fake_get_chart_csv_data_none(
    chart_url: str,
    auth_cookies: dict[str, str] | None = None,
    timeout: float | None = None,
) -> bytes | None:
    """Return ``None`` to mock a fetch that yields no payload."""
    return None


def fake_get_chart_csv_data_empty(
    chart_url: str,
    auth_cookies: dict[str, str] | None = None,
    timeout: float | None = None,
) -> bytes | None:
    """Return an encoded empty-result payload for dataframe-empty scenarios."""
    fake_result: dict[str, Any] = {
        "result": [{"data": {}, "coltypes": [], "colnames": [], "indexnames": []}]
    }
    return json.dumps(fake_result).encode("utf-8")


def fake_get_chart_csv_data_valid(
    chart_url: str,
    auth_cookies: dict[str, str] | None = None,
    timeout: float | None = None,
) -> bytes | None:
    """Return a non-temporal payload used to verify dataframe construction."""
    fake_result = {
        "result": [
            {
                "data": {"col1": [1, 2], "col2": ["a", "b"]},
                "coltypes": [GenericDataType.NUMERIC, GenericDataType.STRING],
                "colnames": ["col1", "col2"],
                # Provide two index names so that a MultiIndex is built.
                "indexnames": ["idx1", "idx2"],
            }
        ]
    }
    return json.dumps(fake_result).encode("utf-8")


def fake_get_chart_csv_data_temporal(
    chart_url: str,
    auth_cookies: dict[str, str] | None = None,
    timeout: float | None = None,
) -> bytes | None:
    """
    Return JSON with a temporal column and valid indexnames
    so that a MultiIndex is built.
    """
    fake_result = {
        "result": [
            {
                "data": {"date": [1609459200000, 1612137600000], "val": [10, 20]},
                "coltypes": [GenericDataType.TEMPORAL, GenericDataType.NUMERIC],
                "colnames": ["date", "val"],
                # Provide two index names so a MultiIndex is built.
                "indexnames": [0, 1],
            }
        ]
    }
    return json.dumps(fake_result).encode("utf-8")


def fake_get_chart_csv_data_hierarchical(
    chart_url: str,
    auth_cookies: dict[str, str] | None = None,
    timeout: float | None = None,
) -> bytes | None:
    """Return hierarchical-column mock data for MultiIndex assertions."""
    fake_result = {
        "result": [
            {
                "data": {"a": [1, 2]},
                "coltypes": [GenericDataType.NUMERIC],
                "colnames": [["level1", "a"]],
                # Provide two index tuples for two rows
                "indexnames": [["idx"], ["idx"]],
            }
        ]
    }
    return json.dumps(fake_result).encode("utf-8")


def fake_get_chart_csv_data_with_na_values(
    chart_url: str,
    auth_cookies: dict[str, str] | None = None,
    timeout: float | None = None,
) -> bytes | None:
    # Return JSON with data containing "NA" string value that will be treated as null
    fake_result = {
        "result": [
            {
                "data": {"first_name": ["Jeff", "Alice"], "last_name": ["Smith", "NA"]},
                "coltypes": [GenericDataType.STRING, GenericDataType.STRING],
                "colnames": ["first_name", "last_name"],
                "indexnames": ["idx1", "idx2"],
            }
        ]
    }
    return json.dumps(fake_result).encode("utf-8")


def test_df_to_escaped_csv():
    df = pd.DataFrame(
        data={
            "value": [
                "a",
                "col_a",
                "=func()",
                "-10",
                "=cmd|' /C calc'!A0",
                '""=b',
                " =a",
                "\x00",
            ]
        }
    )

    escaped_csv_str = df_to_escaped_csv(
        df,
        encoding="utf8",
        index=False,
        header=False,
    )

    escaped_csv_rows = [row.split(",") for row in escaped_csv_str.strip().split("\n")]

    assert escaped_csv_rows == [
        ["a"],
        ["col_a"],
        ["'=func()"],
        ["-10"],
        [r"'=cmd\|' /C calc'!A0"],
        ['"\'""""=b"'],
        ["' =a"],
        ["\x00"],
    ]

    df = pa.array([1, None]).to_pandas(integer_object_nulls=True).to_frame()
    assert df_to_escaped_csv(df, encoding="utf8", index=False) == '0\n1\n""\n'


def test_df_to_escaped_csv_keeps_backslashes():
    """
    Backslashes are written as they are, and QUOTE_NONE still gets an escape
    character for its delimiters.
    """
    df = pd.DataFrame(data={"path": ["C:\\Users\\ann", "a\\b, c"], "n": [1, 2]})

    assert df_to_escaped_csv(df, index=False) == (
        'path,n\nC:\\Users\\ann,1\n"a\\b, c",2\n'
    )
    assert df_to_escaped_csv(df, index=False, quoting=QUOTE_NONE) == (
        "path,n\nC:\\\\Users\\\\ann,1\na\\\\b\\, c,2\n"
    )
    assert df_to_escaped_csv(
        df, index=False, quoting=QUOTE_NONE, escapechar=None
    ) == df_to_escaped_csv(df, index=False, quoting=QUOTE_NONE)


def test_df_to_escaped_csv_preserves_numeric_columns():
    """
    A string cell beginning with a dangerous prefix is escaped while genuinely
    numeric columns are left untouched.
    """
    df = pd.DataFrame(
        data={
            "formula": ["=cmd()", "safe"],
            "amount": [10, -20],
        }
    )

    escaped_csv_str = df_to_escaped_csv(
        df,
        encoding="utf8",
        index=False,
    )

    rows = [row.split(",") for row in escaped_csv_str.strip().split("\n")]

    # Header + 2 data rows.
    assert rows[0] == ["formula", "amount"]
    # Dangerous string cell is escaped with a leading single quote.
    assert rows[1] == ["'=cmd()", "10"]
    # Safe string is untouched; numeric values (including negatives) are not
    # escaped or quoted.
    assert rows[2] == ["safe", "-20"]


@pytest.mark.parametrize("scalar", [int, np.int64], ids=["python-int", "numpy-int64"])
def test_df_to_escaped_csv_object_big_integers(scalar: type) -> None:
    """Nullable big integers keep every digit; null and NaN rows are blank."""
    values = [scalar(2**53 + 1), None, scalar(7), float("nan"), scalar(-(2**63))]
    df = pd.DataFrame(
        {"value": pd.Series(values, dtype=object), "label": list("abcde")}
    )

    assert df_to_escaped_csv(df, encoding="utf8", index=False) == (
        "value,label\n9007199254740993,a\n,b\n7,c\n,d\n-9223372036854775808,e\n"
    )


@pytest.mark.parametrize(
    "dtype",
    [object, "str", "string[python]", "string[pyarrow]"],
    ids=["object", "str", "string-python", "string-pyarrow"],
)
def test_df_to_escaped_csv_string_column_dtypes(dtype: Any) -> None:
    """Every string dtype is escaped, and its missing values stay blank."""
    df = pd.DataFrame(
        {
            "value": pd.Series(["=cmd()", None, "safe"], dtype=dtype),
            "row": [1, 2, 3],
        }
    )

    assert df_to_escaped_csv(df, encoding="utf8", index=False) == (
        "value,row\n'=cmd(),1\n,2\nsafe,3\n"
    )


def test_df_to_escaped_csv_categorical_column() -> None:
    """String categories are escaped like any other string cell."""
    df = pd.DataFrame(
        {
            "category": pd.Categorical(["=cmd()", None, "safe", "=cmd()"]),
            "collides": pd.Categorical(["=a", "'=a", "b", "=a"]),
            "number": pd.Categorical([1, 2, 1, None]),
        }
    )

    assert df_to_escaped_csv(df, encoding="utf8", index=False) == (
        "category,collides,number\n'=cmd(),'=a,1\n,'=a,2\nsafe,b,1\n'=cmd(),'=a,\n"
    )


def test_df_to_escaped_csv_categorical_without_strings_is_untouched() -> None:
    """
    Categorical columns with nothing to escape are written as before.

    Mapping the categories re-infers their dtype, which would turn object
    categories holding a big integer into a rounded float and drop the time
    from timestamps.
    """

    def object_categorical(values: list[Any]) -> pd.Categorical:
        categories = pd.Index(values, dtype=object)
        return pd.Categorical.from_codes(
            range(len(values)), dtype=pd.CategoricalDtype(categories)
        )

    df = pd.DataFrame(
        {
            "number": object_categorical([2**53 + 1, 0.5]),
            "moment": object_categorical(
                [pd.Timestamp("2024-01-01"), pd.Timestamp("2024-01-02")]
            ),
        }
    )

    assert df_to_escaped_csv(df, encoding="utf8", index=False) == (
        "number,moment\n9007199254740993,2024-01-01 00:00:00\n0.5,2024-01-02 00:00:00\n"
    )


def test_df_to_escaped_csv_non_default_index():
    """
    String cells are escaped against the correct rows even when the DataFrame
    has a non-default index, such as the flattened MultiIndex produced by
    pivot_table_v2 post-processing. A positional/label mismatch would otherwise
    create phantom rows and corrupt the output.
    """
    df = pd.DataFrame(
        data={"metric": ["=SUM(1+1)", "safe"]},
        index=["boy Edward", "girl Mary"],
    )

    escaped_csv_str = df_to_escaped_csv(df, encoding="utf8", index=True)

    rows = [row.split(",") for row in escaped_csv_str.strip().split("\n")]

    # Header + exactly two data rows (no duplicated/phantom rows).
    assert len(rows) == 3
    # The index labels are preserved and the dangerous cell is escaped in place.
    assert rows[1] == ["boy Edward", "'=SUM(1+1)"]
    assert rows[2] == ["girl Mary", "safe"]


def test_df_to_escaped_csv_escapes_index_labels():
    """
    Formulas in row labels are escaped too, not just cells and headers.

    Pivot post-processing promotes the row dimension's values into the index,
    and both export paths write the index out once it is no longer a
    RangeIndex, so a hostile warehouse string can reach the first column of
    the file.
    """
    df = pd.DataFrame(
        data={"SUM(num)": [10.0, 20.0]},
        index=pd.Index(['=cmd|" /C calc"!A0', "safe"], name="dim"),
    )

    rows = df_to_escaped_csv(df, encoding="utf8", index=True).strip().split("\n")

    assert rows[1].startswith("\"'=cmd")
    assert rows[2].startswith("safe,")
    # The caller's frame is left alone.
    assert df.index.tolist() == ['=cmd|" /C calc"!A0', "safe"]


def test_df_to_escaped_csv_escapes_multiindex_labels_and_axis_names():
    """
    Every level of a MultiIndex is escaped, and so are the axis *names*.

    Axis names are a separate attribute from the labels, so ``rename`` alone
    leaves them untouched while pandas still writes them out as header cells.
    A pivoted group-by puts a warehouse-controlled column name there.

    Both levels carry a hostile label, since a pivot on two dimensions can put
    one in either. Escaping only the innermost would leave the outer one in the
    first column of the file.
    """
    df = pd.DataFrame(
        data={"v": [1, 2]},
        index=pd.MultiIndex.from_tuples(
            [("=SUM(1+1)", '=cmd|" /C calc"!A0'), ("b", "safe")],
            names=["level", "+name"],
        ),
    )

    rows = df_to_escaped_csv(df, encoding="utf8", index=True).strip().split("\n")

    # Header row carries the escaped axis name.
    assert rows[0] == "level,'+name,v"
    # The outer level label is escaped in the first field.
    assert rows[1].split(",")[0] == "'=SUM(1+1)"
    # The inner level label is escaped, pipes included.
    assert "'=cmd" in rows[1]
    assert rows[2] == "b,safe,2"


def test_df_to_escaped_csv_escapes_column_axis_names():
    """
    The *column* axis names are escaped too.

    A pivot with grouped columns writes both column axis names out as their own
    header lines, ahead of the row labels, so a hostile warehouse column name
    lands in the first cell of the file.
    """
    df = pd.DataFrame(
        data=[[1]],
        index=pd.Index(["row"], name="dim"),
        columns=pd.MultiIndex.from_tuples([("outer", "v")], names=["=axis", "+inner"]),
    )

    rows = df_to_escaped_csv(df, encoding="utf8", index=True).strip().split("\n")

    assert rows[0] == "'=axis,outer"
    assert rows[1] == "'+inner,v"


def test_df_to_escaped_csv_escapes_colliding_index_labels():
    """
    Two labels can escape to the same text, and the export still works.

    ``escape_value`` is not injective: it prepends a quote, so a warehouse
    returning both ``=a`` and ``'=a`` in one row dimension has them both land
    on ``'=a``. Escaping ``levels`` in place rejects that with
    ``ValueError: Level values must be unique``, which would turn a CSV export
    into a 500, so the level is rebuilt by factorizing its row values, where a
    repeated label is ordinary. This is the case that separates reading the row
    values from escaping ``levels``, the sort order not being the reason.
    """
    df = pd.DataFrame(
        data={"v": [1, 2]},
        index=pd.MultiIndex.from_tuples(
            [("=a", "x"), ("'=a", "y")], names=["dim", "other"]
        ),
    )

    assert (
        df_to_escaped_csv(df, encoding="utf8", index=True)
        == "dim,other,v\n'=a,x,1\n'=a,y,2\n"
    )


def test_df_to_escaped_csv_escapes_a_label_that_is_not_first_in_row_order():
    """
    A hostile label is escaped on its own row wherever it falls in row order.

    This pins the placement, not the choice of source for the escaped level.
    Mapping ``levels`` in place passes it too: the mapping runs position for
    position, so the original codes go on pointing at the right entries even
    when the hostile label sorts last. The case that separates the two is
    ``test_df_to_escaped_csv_escapes_colliding_index_labels``, where two
    labels escape to the same text and the level is no longer unique.
    """
    df = pd.DataFrame(
        data={"v": [1, 2]},
        index=pd.MultiIndex.from_tuples(
            [("safe", "x"), ("=cmd()", "y")], names=["dim", "other"]
        ),
    )

    assert (
        df_to_escaped_csv(df, encoding="utf8", index=True)
        == "dim,other,v\nsafe,x,1\n'=cmd(),y,2\n"
    )


def test_df_to_escaped_csv_escapes_a_flat_index_mixing_a_formula_and_non_strings():
    """
    A flat index holding a formula label beside non-strings exports intact.

    The level is rebuilt through ``Index.map``, which hands the callable every
    label, not just the ones needing a quote, so it has to pass a non-string
    through untouched. ``escape_value`` on its own does not: it subscripts its
    argument and raises ``TypeError`` on the integer. The id past 2**53 has to
    survive the rebuild as well, and does, because the formula string keeps the
    re-inferred dtype at ``object``.
    """
    df = pd.DataFrame(
        data={"v": [1, 2, 3]},
        index=pd.Index(["=cmd()", 9007199254740993, None], name="dim"),
    )

    assert (
        df_to_escaped_csv(df, encoding="utf8", index=True)
        == "dim,v\n'=cmd(),1\n9007199254740993,2\n,3\n"
    )


def test_df_to_escaped_csv_keeps_a_numeric_index_dtype():
    """
    Escaping row labels does not widen a numeric row dimension.

    Rebuilding the index promotes ``float32`` to ``float64``, and the wider
    dtype prints the binary expansion of the stored value, so a label that
    read ``1.1`` would export as ``1.100000023841858``.
    """
    df = pd.DataFrame(
        data={"v": [1, 2]},
        index=pd.Index(np.array([1.1, 2.2], dtype="float32"), name="dim"),
    )

    assert df_to_escaped_csv(df, encoding="utf8", index=True) == "dim,v\n1.1,1\n2.2,2\n"


def test_df_to_escaped_csv_keeps_a_temporal_index_dtype():
    """
    Escaping row labels leaves ``date_format`` working.

    Rebuilding a ``datetime64`` index turns it into object dtype, and
    ``to_csv`` only applies ``date_format`` to a datetime index, so the
    configured ``CSV_EXPORT["date_format"]`` would quietly stop being honored.
    """
    df = pd.DataFrame(
        data={"v": [1]},
        index=pd.DatetimeIndex(
            np.array(["1500-01-01"], dtype="datetime64[s]"), name="dim"
        ),
    )

    escaped_csv_str = df_to_escaped_csv(
        df, encoding="utf8", index=True, date_format="%d/%m/%Y"
    )

    assert escaped_csv_str == "dim,v\n01/01/1500,1\n"


def test_df_to_escaped_csv_keeps_a_sibling_level_dtype():
    """
    A level that needs escaping is rebuilt without disturbing its siblings.

    A pivot on a dimension and a time grain puts both in the index, and the
    temporal level has to keep its dtype for ``date_format`` to reach it.
    """
    df = pd.DataFrame(
        data={"v": [1, 2]},
        index=pd.MultiIndex.from_arrays(
            [
                pd.Index(["=cmd()", "safe"]),
                pd.DatetimeIndex(
                    np.array(["1500-01-01", "1600-01-01"], dtype="datetime64[s]")
                ),
            ],
            names=["dim", "when"],
        ),
    )

    escaped_csv_str = df_to_escaped_csv(
        df, encoding="utf8", index=True, date_format="%d/%m/%Y"
    )

    rows = escaped_csv_str.strip().split("\n")

    assert rows[1] == "'=cmd(),01/01/1500,1"
    assert rows[2] == "safe,01/01/1600,2"


def test_df_to_escaped_csv_keeps_a_sibling_level_dtype_with_a_missing_value():
    """
    A sibling level holding a missing value keeps its integer dtype.

    Reading a level back row by row codes the missing value as ``-1`` and
    widens the level to ``float64``, which writes an id past 2**53 as a
    different number. Only the level that needs escaping is rebuilt, so the
    others keep their own values and codes.
    """
    df = pd.DataFrame(
        data={"v": [1, 2]},
        index=pd.MultiIndex.from_tuples(
            [("=cmd()", 9007199254740993), ("safe", None)], names=["dim", "id"]
        ),
    )

    assert (
        df_to_escaped_csv(df, encoding="utf8", index=True)
        == "dim,id,v\n'=cmd(),9007199254740993,1\nsafe,,2\n"
    )


def test_df_to_escaped_csv_escapes_a_rebuilt_level_holding_a_missing_label():
    """
    A rebuilt level writes its missing label as an empty field.

    The level carrying the formula label is the one holding the null here, so
    the null goes through the rebuild rather than past it, which is what the
    other missing-value cases do. ``escape_values`` hands a non-string back
    untouched and the null stays missing; coercing the level to text before
    escaping would write the second row as ``nan,y,2``, and every other test
    in this file passes either way.
    """
    df = pd.DataFrame(
        data={"v": [1, 2]},
        index=pd.MultiIndex.from_tuples(
            [("=cmd()", "x"), (None, "y")], names=["dim", "other"]
        ),
    )

    assert (
        df_to_escaped_csv(df, encoding="utf8", index=True)
        == "dim,other,v\n'=cmd(),x,1\n,y,2\n"
    )


def test_df_to_escaped_csv_keeps_the_dtype_of_a_level_whose_label_was_sliced_out():
    """
    A level keeps its dtype when the only label needing escaping is not exported.

    ``levels`` holds a level's distinct values and a filter or a slice leaves
    behind the ones no row uses any more, so a formula label can sit in
    ``levels`` while no exported row carries it. Rebuilding on that puts the
    level through ``Index.map``, which re-infers the dtype: a level of integers
    and nulls comes back ``float64`` and the id past 2**53 is written as
    ``9007199254740992.0``. Nothing in the output needed escaping.
    """
    df = pd.DataFrame(
        data={"v": [1, 2, 3]},
        index=pd.MultiIndex.from_tuples(
            [("=cmd()", "x"), (9007199254740993, "y"), (None, "z")],
            names=["dim", "other"],
        ),
    )
    sliced = df.iloc[1:]
    assert "=cmd()" in sliced.index.levels[0]
    assert "=cmd()" not in sliced.index.get_level_values(0)

    assert (
        df_to_escaped_csv(sliced, encoding="utf8", index=True)
        == "dim,other,v\n9007199254740993,y,2\n,z,3\n"
    )


def test_df_to_escaped_csv_leaves_safe_index_alone():
    """
    A numeric index and a negative numeric label are not escaped, so ordinary
    exports are unchanged.
    """
    df = pd.DataFrame(data={"a": [1, 2]}, index=[-1, -2])

    assert df_to_escaped_csv(df, encoding="utf8", index=True) == ",a\n-1,1\n-2,2\n"


def test_get_chart_dataframe_returns_none_when_no_content(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(csv, "get_chart_csv_data", fake_get_chart_csv_data_none)
    result = get_chart_dataframe("http://dummy-url")
    assert result is None


def test_get_chart_dataframe_returns_none_for_empty_data(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(csv, "get_chart_csv_data", fake_get_chart_csv_data_empty)
    result = get_chart_dataframe("http://dummy-url")
    # When data is empty, the function should return None
    assert result is None


def test_get_chart_dataframe_valid_non_temporal(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(csv, "get_chart_csv_data", fake_get_chart_csv_data_valid)
    df = get_chart_dataframe("http://dummy-url")
    assert df is not None

    expected_columns = pd.MultiIndex.from_tuples([("col1",), ("col2",)])
    pd.testing.assert_index_equal(df.columns, expected_columns)

    expected_index = pd.MultiIndex.from_tuples([("idx1",), ("idx2",)])
    pd.testing.assert_index_equal(df.index, expected_index)

    pd.testing.assert_series_equal(
        df[("col1",)], pd.Series([1, 2], name=("col1",), index=df.index)
    )
    pd.testing.assert_series_equal(
        df[("col2",)], pd.Series(["a", "b"], name=("col2",), index=df.index)
    )
    markdown_str = df.to_markdown()
    expected_markdown_str = """
|           |   ('col1',) | ('col2',)   |
|:----------|------------:|:------------|
| ('idx1',) |           1 | a           |
| ('idx2',) |           2 | b           |
"""
    assert markdown_str.strip() == expected_markdown_str.strip()


def test_get_chart_dataframe_valid_temporal(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(csv, "get_chart_csv_data", fake_get_chart_csv_data_temporal)
    df = get_chart_dataframe("http://dummy-url")
    expected_columns = pd.MultiIndex.from_tuples([("date",), ("val",)])
    assert df is not None
    pd.testing.assert_index_equal(df.columns, expected_columns)

    expected_index = pd.MultiIndex.from_tuples([(0,), (1,)])
    pd.testing.assert_index_equal(df.index, expected_index)

    assert is_datetime64_any_dtype(df[("date",)])
    expected_dates = pd.to_datetime([1609459200000, 1612137600000], unit="ms").astype(
        "datetime64[ms]"
    )
    actual_dates = df[("date",)].reset_index(drop=True)
    pd.testing.assert_series_equal(
        actual_dates, pd.Series(expected_dates, name=("date",)), check_names=False
    )
    pd.testing.assert_series_equal(
        df[("val",)], pd.Series([10, 20], name=("val",), index=df.index)
    )
    markdown_str = df.to_markdown()
    expected_markdown_str = """
|      | ('date',)           |   ('val',) |
|:-----|:--------------------|-----------:|
| (0,) | 2021-01-01 00:00:00 |         10 |
| (1,) | 2021-02-01 00:00:00 |         20 |
"""
    assert markdown_str.strip() == expected_markdown_str.strip()


def test_get_chart_dataframe_with_hierarchical_columns(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(csv, "get_chart_csv_data", fake_get_chart_csv_data_hierarchical)
    df = get_chart_dataframe("http://dummy-url")
    assert df is not None
    expected_columns = pd.MultiIndex.from_tuples([("level1", "a")])
    pd.testing.assert_index_equal(df.columns, expected_columns)

    expected_index = pd.MultiIndex.from_tuples([("idx",)] * len(df))
    pd.testing.assert_index_equal(df.index, expected_index)

    pd.testing.assert_series_equal(
        df[("level1", "a")], pd.Series([1, 2], name=("level1", "a"), index=df.index)
    )
    markdown_str = df.to_markdown()
    expected_markdown_str = """
|          |   ('level1', 'a') |
|:---------|------------------:|
| ('idx',) |                 1 |
| ('idx',) |                 2 |
"""
    assert markdown_str.strip() == expected_markdown_str.strip()


def test_get_chart_dataframe_preserves_na_string_values(
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Test that get_chart_dataframe currently preserves rows containing "NA"
    string values.
    This test verifies the existing behavior before implementing custom NA handling.
    """
    monkeypatch.setattr(
        csv, "get_chart_csv_data", fake_get_chart_csv_data_with_na_values
    )
    df = get_chart_dataframe("http://dummy-url")
    assert df is not None

    # Verify the DataFrame structure
    expected_columns = pd.MultiIndex.from_tuples([("first_name",), ("last_name",)])
    pd.testing.assert_index_equal(df.columns, expected_columns)

    expected_index = pd.MultiIndex.from_tuples([("idx1",), ("idx2",)])
    pd.testing.assert_index_equal(df.index, expected_index)

    # Check that we have both rows initially
    assert len(df) == 2

    # Verify the data contains the "NA" string value (not converted to NaN)
    pd.testing.assert_series_equal(
        df[("first_name",)],
        pd.Series(["Jeff", "Alice"], name=("first_name",), index=df.index),
    )
    pd.testing.assert_series_equal(
        df[("last_name",)],
        pd.Series(["Smith", "NA"], name=("last_name",), index=df.index),
    )

    last_name_values = df[("last_name",)].values
    assert last_name_values[0] == "Smith"
    assert last_name_values[1] == "NA"


def test_get_chart_csv_data_passes_timeout_to_opener(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The timeout argument must reach the urllib opener's open() call."""
    # Without a timeout the request blocks forever when the webserver is
    # unreachable, wedging the report schedule in WORKING (issue #40047).
    mock_response = mock.Mock()
    mock_response.read.return_value = b"data"
    mock_response.getcode.return_value = 200
    mock_opener = mock.Mock()
    mock_opener.open.return_value = mock_response
    mock_opener.addheaders = []
    monkeypatch.setattr(
        "urllib.request.build_opener", mock.Mock(return_value=mock_opener)
    )

    get_chart_csv_data("http://dummy-url", auth_cookies={"session": "x"}, timeout=42)

    mock_opener.open.assert_called_once_with("http://dummy-url", timeout=42)


def test_get_chart_dataframe_forwards_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """get_chart_dataframe must forward its timeout down to get_chart_csv_data."""
    captured: dict[str, float | None] = {}

    def fake(
        chart_url: str,
        auth_cookies: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> bytes | None:
        captured["timeout"] = timeout
        return None

    monkeypatch.setattr(csv, "get_chart_csv_data", fake)
    get_chart_dataframe("http://dummy-url", timeout=99)
    assert captured["timeout"] == 99


@pytest.mark.parametrize("fail_read", [False, True])
def test_get_chart_csv_data_closes_response(
    mocker: MockerFixture, fail_read: bool
) -> None:
    """Release the legacy export connection on success and before retrying a read."""
    from superset.utils.csv import get_chart_csv_data

    response = mocker.patch(
        "urllib.request.build_opener"
    ).return_value.open.return_value
    response.getcode.return_value = 200
    response.read.return_value = b"csv"
    if fail_read:
        response.read.side_effect = TimeoutError()
        with pytest.raises(TimeoutError):
            get_chart_csv_data("https://localhost/chart", {"session": "cookie"}, 10)
    else:
        assert (
            get_chart_csv_data("https://localhost/chart", {"session": "cookie"}, 10)
            == b"csv"
        )
    response.close.assert_called_once()


@pytest.mark.parametrize("decimal_separator", [".", ","])
@pytest.mark.parametrize("amount", ["12.3400", "-1.25", "0E-18"])
def test_csv_export_honors_decimal_separator_for_exact_values(
    decimal_separator: str, amount: str
) -> None:
    """Typed decimals keep their scale and match the float column's separator."""
    frame = pd.DataFrame(
        {"amount": [Decimal(amount)], "float": [1.25], "text": ["keep.this"]}
    )
    expected_amount = format(Decimal(amount), "f").replace(".", decimal_separator)
    expected_float = "1.25".replace(".", decimal_separator)
    result = df_to_escaped_csv(frame, index=False, sep=";", decimal=decimal_separator)
    assert (
        result == f"amount;float;text\n{expected_amount};{expected_float};keep.this\n"
    )


@pytest.mark.parametrize("decimal_separator", [".", ","])
def test_csv_export_honors_decimal_separator_for_mixed_numbers(
    decimal_separator: str,
) -> None:
    """Mixed numeric cells match streaming exports without localizing strings."""
    frame = pd.DataFrame(
        {"mixed": [Decimal("-12.3400"), 1.25, True, "1.25", "=formula", None]},
        dtype=object,
    )
    amount = "-12.3400".replace(".", decimal_separator)
    number = "1.25".replace(".", decimal_separator)
    assert df_to_escaped_csv(
        frame, index=False, decimal=decimal_separator, sep=";"
    ) == (f'mixed\n{amount}\n{number}\nTrue\n1.25\n\'=formula\n""\n')


@pytest.mark.parametrize("decimal_separator", [".", ","])
@pytest.mark.parametrize(
    "duplicate_axis", ["unique", "index", "columns", "both", "multiindex"]
)
def test_csv_export_preserves_duplicate_labels(
    decimal_separator: str, duplicate_axis: str
) -> None:
    """Formatting a cell must not overwrite another row or column with its label."""
    frame = pd.DataFrame(
        [
            [Decimal("1.2500"), Decimal("3.7500")],
            [Decimal("2.5000"), Decimal("4.2500")],
        ],
        columns=["amount", "amount"]
        if duplicate_axis in {"columns", "both"}
        else ["first", "second"],
        index=["group", "group"]
        if duplicate_axis in {"index", "both"}
        else ["first", "second"],
    )
    if duplicate_axis == "multiindex":
        frame.index = pd.MultiIndex.from_tuples([("group", 1), ("group", 1)])
    original = frame.copy(deep=True)
    expected_values = "1.2500;3.7500\n2.5000;4.2500\n".replace(".", decimal_separator)
    expected_header = ";".join(frame.columns)

    assert (
        df_to_escaped_csv(frame, index=False, sep=";", decimal=decimal_separator)
        == f"{expected_header}\n{expected_values}"
    )
    pd.testing.assert_frame_equal(frame, original)


@pytest.mark.parametrize("decimal_separator", [".", ","])
@pytest.mark.parametrize("null_value", [None, np.nan], ids=["none", "nan"])
def test_csv_export_duplicate_labels_preserve_mixed_types(
    decimal_separator: str,
    null_value: Any,
) -> None:
    """Duplicate labels preserve exact numbers, nulls, bools and formula escaping."""
    frame = pd.DataFrame(
        [
            [Decimal("-1.2500"), 1.5, True, 7, "=1+2"],
            [Decimal("2.5000"), null_value, False, 8, "keep.this"],
        ],
        columns=["value"] * 5,
        index=[0, 0],
        dtype=object,
    )
    original = frame.copy(deep=True)
    amount = "-1.2500".replace(".", decimal_separator)
    number = "1.5".replace(".", decimal_separator)
    second_amount = "2.5000".replace(".", decimal_separator)

    assert df_to_escaped_csv(
        frame, index=False, sep=";", decimal=decimal_separator
    ) == (
        f"value;value;value;value;value\n{amount};{number};True;7;'=1+2\n"
        f"{second_amount};;False;8;keep.this\n"
    )
    pd.testing.assert_frame_equal(frame, original)


def test_chart_data_to_dataframe_hierarchical_temporal_columns() -> None:
    """Hierarchical columns with GenericDataType.TEMPORAL are cast correctly."""
    payload = json.dumps(
        {
            "result": [
                {
                    "data": [
                        {"dept": "Sales", "hire_date": "2024-01-01", "salary": 50000},
                        {
                            "dept": "Engineering",
                            "hire_date": "2024-02-01",
                            "salary": 60000,
                        },
                    ],
                    "colnames": [
                        ["Employee Info", "dept"],
                        ["Employee Info", "hire_date"],
                        ["Metrics", "salary"],
                    ],
                    "coltypes": [
                        GenericDataType.STRING,
                        GenericDataType.TEMPORAL,
                        GenericDataType.NUMERIC,
                    ],
                    "indexnames": [0, 1],
                }
            ]
        }
    ).encode("utf-8")

    df = chart_data_to_dataframe(payload)
    assert df is not None
    assert isinstance(df.columns, pd.MultiIndex)
    assert df.columns.tolist() == [
        ("Employee Info", "dept"),
        ("Employee Info", "hire_date"),
        ("Metrics", "salary"),
    ]
    assert df[("Employee Info", "hire_date")].dtype == "datetime64[ms]"
    assert df[("Employee Info", "hire_date")].iloc[0] == pd.Timestamp("2024-01-01")


def test_chart_data_to_dataframe_missing_indexnames() -> None:
    """Missing or empty indexnames does not raise KeyError and keeps default index."""
    payload = json.dumps(
        {
            "result": [
                {
                    "data": [{"a": 1, "d": "2024-01-01"}],
                    "colnames": ["a", "d"],
                    "coltypes": [GenericDataType.NUMERIC, GenericDataType.TEMPORAL],
                }
            ]
        }
    ).encode("utf-8")

    df = chart_data_to_dataframe(payload)
    assert df is not None
    assert df[("d",)].dtype == "datetime64[ms]"
    assert isinstance(df.index, pd.RangeIndex)


def test_chart_data_to_dataframe_isolated_temporal_parse_failure() -> None:
    """An unparseable date in one column does not abort conversion of other columns."""
    payload = json.dumps(
        {
            "result": [
                {
                    "data": [
                        {"d1": "not-a-valid-date", "d2": "2024-01-01", "d3": 10**20}
                    ],
                    "colnames": ["d1", "d2", "d3"],
                    "coltypes": [
                        GenericDataType.TEMPORAL,
                        GenericDataType.TEMPORAL,
                        GenericDataType.TEMPORAL,
                    ],
                    "indexnames": [0],
                }
            ]
        }
    ).encode("utf-8")

    df = chart_data_to_dataframe(payload)
    assert df is not None
    assert df[("d2",)].dtype == "datetime64[ms]"
    assert df[("d1",)].dtype != "datetime64[ms]"
    assert df[("d3",)].dtype != "datetime64[ms]"


def test_chart_data_to_dataframe_duplicate_colnames_positional_casting() -> None:
    """Duplicate column names are cast positionally without touching other columns."""
    payload = json.dumps(
        {
            "result": [
                {
                    "data": [{"created": "2024-01-01", "created_1": "not_temporal"}],
                    "colnames": ["created", "created"],
                    "coltypes": [
                        GenericDataType.TEMPORAL,
                        GenericDataType.STRING,
                    ],
                    "indexnames": [0],
                }
            ]
        }
    ).encode("utf-8")

    df = chart_data_to_dataframe(payload)
    assert df is not None
    assert df.iloc[:, 0].dtype == "datetime64[ms]"
    assert df.iloc[:, 1].dtype != "datetime64[ms]"


def test_chart_data_to_dataframe_empty_result_list() -> None:
    """Empty result list returns None safely."""
    assert chart_data_to_dataframe(b'{"result": []}') is None


def test_chart_data_to_dataframe_does_not_mutate_float_format() -> None:
    """Calling chart_data_to_dataframe must not mutate pd float_format."""
    orig_format = pd.get_option("display.float_format")
    payload = json.dumps(
        {
            "result": [
                {
                    "data": [{"val": 1.2345}],
                    "colnames": ["val"],
                    "coltypes": [GenericDataType.NUMERIC],
                    "indexnames": [0],
                }
            ]
        }
    ).encode("utf-8")

    chart_data_to_dataframe(payload)
    assert pd.get_option("display.float_format") == orig_format


def test_df_to_escaped_csv_writes_formatted_negative_numbers_unescaped() -> None:
    df = pd.DataFrame(
        {
            "revenue": ["-1,234.50", "-1.23k", "-12.500%", "-1.234,50 €", "=cmd"],
            "note": ["-1,234.50", "-1+2", "=cmd", "-1", "@x"],
        }
    )

    result = df_to_escaped_csv(
        df, index=False, formatted_cells={0: [True, True, True, True, True]}
    )

    assert result == (
        "revenue,note\n"
        '"-1,234.50","\'-1,234.50"\n'
        "-1.23k,'-1+2\n"
        "-12.500%,'=cmd\n"
        '"-1.234,50 €",-1\n'
        "'=cmd,'@x\n"
    )


@pytest.mark.parametrize(
    "value",
    [
        "-1+2",
        '-1.00 =HYPERLINK("http://x")',
        "-1|cmd",
        "-\t1",
        "-1\r",
        "-(1)",
        "+A1",
        "+SUM",
        "+1+2",
        "+cmd|x",
        "+",
        "+\t1",
    ],
)
def test_df_to_escaped_csv_escapes_formatted_cells_that_are_not_numbers(
    value: str,
) -> None:
    df = pd.DataFrame({"revenue": [value]})

    assert df_to_escaped_csv(
        df, index=False, formatted_cells={0: [True]}
    ) == df_to_escaped_csv(df, index=False)
    assert df_to_escaped_csv(df, index=False).splitlines()[1].lstrip('"')[0] == "'"


def test_df_to_escaped_csv_escapes_unmarked_cells_of_a_formatted_column() -> None:
    df = pd.DataFrame({"revenue": ["-1,234.50", "-2,000.00"]})

    result = df_to_escaped_csv(df, index=False, formatted_cells={0: [True, False]})

    assert result == 'revenue\n"-1,234.50"\n"\'-2,000.00"\n'


def test_df_to_escaped_csv_writes_formatted_positive_numbers_unescaped() -> None:
    df = pd.DataFrame(
        {
            "revenue": ["+1,234", "+1.23k", "+1.234,50", "+.5", "+1,234.50 €"],
            "note": ["+1,234", "+1.23k", "+1", "+.5", "+1"],
        }
    )

    result = df_to_escaped_csv(df, index=False, formatted_cells={0: [True] * 5})

    assert result == (
        "revenue,note\n"
        '"+1,234","\'+1,234"\n'
        "+1.23k,'+1.23k\n"
        '"+1.234,50",\'+1\n'
        "+.5,'+.5\n"
        '"+1,234.50 €",\'+1\n'
    )

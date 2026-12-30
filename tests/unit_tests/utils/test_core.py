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
import os
import sqlite3
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest
from flask import current_app, g, session
from pandas.api.types import is_datetime64_dtype
from pytest_mock import MockerFixture
from sqlalchemy import create_engine, event, text

from superset.db_engine_specs import BaseEngineSpec
from superset.exceptions import QueryObjectValidationError, SupersetException
from superset.models.sql_lab import Query
from superset.result_set import SupersetResultSet
from superset.superset_typing import DbapiDescription
from superset.utils import json
from superset.utils.core import (
    build_email_attachment,
    cast_to_boolean,
    cast_to_num,
    check_is_safe_zip,
    DateColumn,
    extract_dataframe_dtypes,
    extract_display_labels,
    FilterOperator,
    generic_find_constraint_name,
    generic_find_fk_constraint_name,
    generic_find_uq_constraint_name,
    GenericDataType,
    get_datasource_full_name,
    get_query_log_comment,
    get_query_log_context,
    get_query_source_from_request,
    get_stacktrace,
    get_user_agent,
    is_test,
    markdown,
    merge_custom_form_data,
    merge_extra_filters,
    merge_extra_form_data,
    merge_request_params,
    normalize_dttm_col,
    override_query_log_context,
    parse_boolean_string,
    parse_js_uri_path_item,
    pessimistic_connection_handling,
    QueryObjectFilterClause,
    QuerySource,
    remove_extra_adhoc_filters,
    sanitize_cookie_token,
    sanitize_svg_content,
    sanitize_url,
)
from tests.conftest import with_config

ADHOC_FILTER: QueryObjectFilterClause = {
    "col": "foo",
    "op": "==",
    "val": "bar",
}

EXTRA_FILTER: QueryObjectFilterClause = {
    "col": "foo",
    "op": "==",
    "val": "bar",
    "isExtra": True,
}


@pytest.mark.parametrize(
    ("name", "body", "expected_payload", "content_type"),
    [
        (
            "report.xlsx",
            b"attachment",
            b"attachment",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
        (
            "report.zip",
            "архив".encode("utf-8"),
            "архив".encode("utf-8"),
            "application/zip",
        ),
        (
            "report.csv",
            "город,value\nМосква,1",
            "город,value\nМосква,1".encode("utf-8"),
            "application/octet-stream",
        ),
    ],
)
def test_build_email_attachment(
    name: str,
    body: bytes | str,
    expected_payload: bytes,
    content_type: str,
) -> None:
    """Email attachments should expose the expected MIME type and filename."""
    attachment = build_email_attachment(name, body)

    assert attachment.get_content_type() == content_type
    assert attachment.get_filename() == name
    assert attachment.get_payload(decode=True) == expected_payload


@dataclass
class MockZipInfo:
    file_size: int
    compress_size: int


@pytest.mark.parametrize(
    "original,expected",
    [
        ({"foo": "bar"}, {"foo": "bar"}),
        (
            {"foo": "bar", "adhoc_filters": [ADHOC_FILTER]},
            {"foo": "bar", "adhoc_filters": [ADHOC_FILTER]},
        ),
        (
            {"foo": "bar", "adhoc_filters": [EXTRA_FILTER]},
            {"foo": "bar", "adhoc_filters": []},
        ),
        (
            {
                "foo": "bar",
                "adhoc_filters": [ADHOC_FILTER, EXTRA_FILTER],
            },
            {"foo": "bar", "adhoc_filters": [ADHOC_FILTER]},
        ),
        (
            {
                "foo": "bar",
                "adhoc_filters_b": [ADHOC_FILTER, EXTRA_FILTER],
            },
            {"foo": "bar", "adhoc_filters_b": [ADHOC_FILTER]},
        ),
        (
            {
                "foo": "bar",
                "custom_adhoc_filters": [
                    ADHOC_FILTER,
                    EXTRA_FILTER,
                ],
            },
            {
                "foo": "bar",
                "custom_adhoc_filters": [
                    ADHOC_FILTER,
                    EXTRA_FILTER,
                ],
            },
        ),
    ],
)
def test_remove_extra_adhoc_filters(
    original: dict[str, Any], expected: dict[str, Any]
) -> None:
    remove_extra_adhoc_filters(original)
    assert expected == original


def test_is_test():
    orig_value = os.getenv("SUPERSET_TESTENV")

    os.environ["SUPERSET_TESTENV"] = "true"
    assert is_test()
    os.environ["SUPERSET_TESTENV"] = "false"
    assert not is_test()
    os.environ["SUPERSET_TESTENV"] = ""
    assert not is_test()

    if orig_value is not None:
        os.environ["SUPERSET_TESTENV"] = orig_value


@pytest.mark.parametrize(
    "test_input,expected",
    [
        ("y", True),
        ("Y", True),
        ("yes", True),
        ("True", True),
        ("t", True),
        ("true", True),
        ("On", True),
        ("on", True),
        ("1", True),
        ("n", False),
        ("N", False),
        ("no", False),
        ("False", False),
        ("f", False),
        ("false", False),
        ("Off", False),
        ("off", False),
        ("0", False),
        ("foo", False),
        (None, False),
    ],
)
def test_parse_boolean_string(test_input: Optional[str], expected: bool):
    assert parse_boolean_string(test_input) == expected


def test_int_values():
    assert cast_to_boolean(1) is True
    assert cast_to_boolean(0) is False
    assert cast_to_boolean(-1) is True
    assert cast_to_boolean(42) is True
    assert cast_to_boolean(0) is False


def test_float_values():
    assert cast_to_boolean(0.5) is True
    assert cast_to_boolean(3.14) is True
    assert cast_to_boolean(-2.71) is True
    assert cast_to_boolean(0.0) is False


def test_string_values():
    assert cast_to_boolean("true") is True
    assert cast_to_boolean("TruE") is True
    assert cast_to_boolean("false") is False
    assert cast_to_boolean("FaLsE") is False
    assert cast_to_boolean("") is False


def test_none_value():
    assert cast_to_boolean(None) is None


def test_boolean_values():
    assert cast_to_boolean(True) is True
    assert cast_to_boolean(False) is False


def test_other_values():
    assert cast_to_boolean([]) is False
    assert cast_to_boolean({}) is False
    assert cast_to_boolean(object()) is False


@pytest.mark.parametrize(
    "value, expected",
    [
        ("5", 5),
        ("5.2", 5.2),
        (" 2", 2.0),
        (10, 10),
        (None, None),
        ("this is not a string", None),
        # ``str.isdigit()`` is true for these but ``int()`` rejects them
        ("²", None),
        ("①", None),
    ],
)
def test_cast_to_num(value: Any, expected: Any) -> None:
    assert cast_to_num(value) == expected


def test_normalize_dttm_col() -> None:
    """
    Tests for the ``normalize_dttm_col`` function.

    In particular, this covers a regression when Pandas was upgraded from 1.5.3 to
    2.0.3 and the behavior of ``pd.to_datetime`` changed.
    """
    df = pd.DataFrame({"__time": ["2017-07-01T00:00:00.000Z"]})
    assert (
        df.to_markdown()
        == """
|    | __time                   |
|---:|:-------------------------|
|  0 | 2017-07-01T00:00:00.000Z |
    """.strip()
    )

    # in 1.5.3 this would return a datetime64[ns] dtype, but in 2.0.3 we had to
    # add ``exact=False`` since there is a leftover after parsing the format
    dttm_cols = (DateColumn("__time", "%Y-%m-%d"),)

    # the function modifies the dataframe in place
    normalize_dttm_col(df, dttm_cols)

    assert df["__time"].astype(str).tolist() == ["2017-07-01"]


def test_normalize_dttm_col_mismatched_format_keeps_values() -> None:
    """A datetime format that coerces every value to NaT is a mismatch (e.g. an
    epoch-millis column that inherited a ``%Y`` string format when used as a
    chart's granularity); applying it would silently blank the whole column, so
    the original values are kept instead of being nulled. Regression for the
    Samples pane showing N/A for such columns."""
    df = pd.DataFrame({"year": [1136073600000, 473385600000]})  # epoch ms
    before = df["year"].tolist()

    normalize_dttm_col(df, (DateColumn(col_label="year", timestamp_format="%Y"),))

    # not blanked to NaT/None
    assert df["year"].notna().all()
    assert df["year"].tolist() == before


@pytest.mark.parametrize(
    "timestamp_format,values",
    [
        ("epoch_s", [1577836800, 1609459200, 1640995200]),
        ("epoch_ms", [1577836800000, 1609459200000, 1640995200000]),
        ("epoch_us", [1577836800000000, 1609459200000000, 1640995200000000]),
    ],
)
def test_normalize_dttm_col_epoch(timestamp_format: str, values: list[int]) -> None:
    """Test conversion of epoch seconds, milliseconds, and microseconds."""
    # values are 2020-01-01, 2021-01-01, 2022-01-01 in timestamp_format's unit
    df = pd.DataFrame({"epoch_col": values})
    dttm_cols = (DateColumn(col_label="epoch_col", timestamp_format=timestamp_format),)

    normalize_dttm_col(df, dttm_cols)

    assert is_datetime64_dtype(df["epoch_col"])
    assert df["epoch_col"][0].strftime("%Y-%m-%d") == "2020-01-01"
    assert df["epoch_col"][1].strftime("%Y-%m-%d") == "2021-01-01"
    assert df["epoch_col"][2].strftime("%Y-%m-%d") == "2022-01-01"


@pytest.mark.parametrize(
    "timestamp_format,values",
    [
        ("epoch_s", ["1577836800.5", "1640995200"]),
        ("epoch_ms", ["1577836800500", "1640995200000"]),
        ("epoch_us", ["1577836800500000", "1640995200000000"]),
    ],
)
def test_normalize_dttm_col_decimal_epoch(
    timestamp_format: str, values: list[str]
) -> None:
    """
    An epoch stored in a ``DECIMAL`` or ``NUMERIC`` column arrives as ``Decimal``
    objects in an object column, and is converted with the epoch unit.
    """
    first, last = (Decimal(value) for value in values)
    df = pd.DataFrame({"epoch_col": pd.Series([first, None, last], dtype=object)})
    dttm_cols = (DateColumn(col_label="epoch_col", timestamp_format=timestamp_format),)

    normalize_dttm_col(df, dttm_cols)

    assert is_datetime64_dtype(df["epoch_col"])
    assert df["epoch_col"].tolist() == [
        pd.Timestamp("2020-01-01 00:00:00.5"),
        pd.NaT,
        pd.Timestamp("2022-01-01"),
    ]


@pytest.mark.parametrize(
    "timestamp_format,first,last,expected_first,expected_last",
    [
        (
            "epoch_s",
            1577836800,
            1640995200,
            pd.Timestamp("2020-01-01"),
            pd.Timestamp("2022-01-01"),
        ),
        (
            "epoch_ms",
            1577836800500,
            1640995200000,
            pd.Timestamp("2020-01-01 00:00:00.5"),
            pd.Timestamp("2022-01-01"),
        ),
        (
            "epoch_us",
            1577836800500123,
            1640995200000000,
            pd.Timestamp("2020-01-01 00:00:00.500123"),
            pd.Timestamp("2022-01-01"),
        ),
    ],
)
def test_normalize_dttm_col_nullable_integer_epoch(
    timestamp_format: str,
    first: int,
    last: int,
    expected_first: pd.Timestamp,
    expected_last: pd.Timestamp,
) -> None:
    """
    Nullable integer columns from ``SupersetResultSet`` arrive as Python ``int``
    objects in an object column and must be converted using the epoch unit.
    """
    description: DbapiDescription = [
        ("epoch_col", "BIGINT", None, None, None, None, True)
    ]
    result_set = SupersetResultSet(
        [(first,), (None,), (last,)],
        description,
        BaseEngineSpec,
    )
    df = result_set.to_pandas_df()
    assert df["epoch_col"].dtype == object

    normalize_dttm_col(
        df,
        (DateColumn(col_label="epoch_col", timestamp_format=timestamp_format),),
    )

    assert is_datetime64_dtype(df["epoch_col"])
    assert df["epoch_col"].tolist() == [expected_first, pd.NaT, expected_last]


def test_normalize_dttm_col_object_mixed_numeric_epoch() -> None:
    """Object-dtype float, int, Decimal, and negative epoch values convert with unit."""
    df = pd.DataFrame(
        {
            "epoch_col": pd.Series(
                [-86400, 1577836800.5, None, Decimal("1640995200")],
                dtype=object,
            )
        }
    )
    normalize_dttm_col(
        df,
        (DateColumn(col_label="epoch_col", timestamp_format="epoch_s"),),
    )

    assert is_datetime64_dtype(df["epoch_col"])
    assert df["epoch_col"].tolist() == [
        pd.Timestamp("1969-12-31"),
        pd.Timestamp("2020-01-01 00:00:00.5"),
        pd.NaT,
        pd.Timestamp("2022-01-01"),
    ]


def test_normalize_dttm_col_epoch_all_null_object() -> None:
    """All-null nullable integer columns normalize cleanly to NaT."""
    description: DbapiDescription = [
        ("epoch_col", "BIGINT", None, None, None, None, True)
    ]
    result_set = SupersetResultSet(
        [(None,), (None,)],
        description,
        BaseEngineSpec,
    )
    df = result_set.to_pandas_df()
    normalize_dttm_col(
        df,
        (DateColumn(col_label="epoch_col", timestamp_format="epoch_s"),),
    )
    assert is_datetime64_dtype(df["epoch_col"])
    assert df["epoch_col"].isna().all()


def test_normalize_dttm_col_decimal_and_numeric_string_epoch() -> None:
    """Mixed Decimal and numeric-string object series preserve epoch conversion."""
    df = pd.DataFrame(
        {
            "epoch_col": pd.Series(
                [Decimal("1577836800"), "1640995200"],
                dtype=object,
            )
        }
    )
    normalize_dttm_col(
        df,
        (DateColumn(col_label="epoch_col", timestamp_format="epoch_s"),),
    )

    assert is_datetime64_dtype(df["epoch_col"])
    assert df["epoch_col"].tolist() == [
        pd.Timestamp("2020-01-01"),
        pd.Timestamp("2022-01-01"),
    ]


def test_normalize_dttm_col_epoch_does_not_coerce_booleans() -> None:
    """Booleans in an object column must not be treated as numeric epoch values."""
    df = pd.DataFrame({"epoch_col": pd.Series([True, False, None], dtype=object)})
    with pytest.raises(TypeError):
        normalize_dttm_col(
            df,
            (DateColumn(col_label="epoch_col", timestamp_format="epoch_s"),),
        )


def test_normalize_dttm_col_formatted_date() -> None:
    """Test conversion of formatted date strings."""
    df = pd.DataFrame({"date_col": ["2020-01-01", "2021-01-01", "2022-01-01"]})
    dttm_cols = (DateColumn(col_label="date_col", timestamp_format="%Y-%m-%d"),)

    normalize_dttm_col(df, dttm_cols)

    assert is_datetime64_dtype(df["date_col"])
    assert df["date_col"][0].strftime("%Y-%m-%d") == "2020-01-01"
    assert df["date_col"][1].strftime("%Y-%m-%d") == "2021-01-01"
    assert df["date_col"][2].strftime("%Y-%m-%d") == "2022-01-01"


def test_normalize_dttm_col_with_offset() -> None:
    """Test with hour offset."""
    df = pd.DataFrame({"date_col": ["2020-01-01", "2021-01-01", "2022-01-01"]})
    dttm_cols = (
        DateColumn(col_label="date_col", timestamp_format="%Y-%m-%d", offset=3),
    )

    normalize_dttm_col(df, dttm_cols)

    assert is_datetime64_dtype(df["date_col"])
    assert df["date_col"][0].strftime("%Y-%m-%d %H:%M:%S") == "2020-01-01 03:00:00"
    assert df["date_col"][1].strftime("%Y-%m-%d %H:%M:%S") == "2021-01-01 03:00:00"
    assert df["date_col"][2].strftime("%Y-%m-%d %H:%M:%S") == "2022-01-01 03:00:00"


def test_normalize_dttm_col_second_precision_no_offset_matches_source() -> None:
    """Regression test for #37925: second-precision timestamps with no
    dataset offset configured ("UTC", i.e. offset=0) and no time shift must
    pass through ``normalize_dttm_col`` unchanged and identically to their
    source values, with no per-row drift.

    The issue reports charts showing datetimes shifted by inconsistent,
    non-uniform amounts versus the same data in SQL Lab, with the reporter's
    own examples showing each shift exactly equal to that row's own
    time-of-day (e.g. 16:30:00 shifted by +16h30m, 10:00:00 by +10h,
    14:20:00 by +14h20m). ``normalize_dttm_col`` applies a single
    ``_col.offset``/``_col.time_shift`` uniformly via ``timedelta(...)`` to
    the whole column (see ``test_normalize_dttm_col_with_offset`` above,
    already green), which cannot structurally produce a shift that varies
    per row based on that row's own value, so this function is not the
    mechanism the issue describes. This test locks in the specific
    reported config (offset=0, no time_shift, second-level grain, multiple
    distinct timestamps) end to end to make that explicit.
    """
    source_values = [
        "2026-02-15 16:30:00",
        "2026-02-15 10:00:00",
        "2026-02-11 14:20:00",
    ]
    df = pd.DataFrame({"dttm": source_values})
    dttm_cols = (
        DateColumn(
            col_label="dttm",
            timestamp_format="%Y-%m-%d %H:%M:%S",
            offset=0,
            time_shift=None,
        ),
    )

    normalize_dttm_col(df, dttm_cols)

    assert is_datetime64_dtype(df["dttm"])
    assert df["dttm"].dt.strftime("%Y-%m-%d %H:%M:%S").tolist() == source_values


def test_normalize_dttm_col_with_time_shift() -> None:
    """Test with time shift."""
    df = pd.DataFrame({"date_col": ["2020-01-01", "2021-01-01", "2022-01-01"]})
    dttm_cols = (
        DateColumn(
            col_label="date_col", timestamp_format="%Y-%m-%d", time_shift="1 day"
        ),
    )

    normalize_dttm_col(df, dttm_cols)

    assert is_datetime64_dtype(df["date_col"])
    assert df["date_col"][0].strftime("%Y-%m-%d") == "2020-01-02"
    assert df["date_col"][1].strftime("%Y-%m-%d") == "2021-01-02"
    assert df["date_col"][2].strftime("%Y-%m-%d") == "2022-01-02"


def test_normalize_dttm_col_with_month_time_shift() -> None:
    """Month shifts are calendar operations, applied per row with clamping.

    Measuring "1 month" once against the current date and applying the
    resulting fixed timedelta lands rows on wrong dates (2024-01-31 became
    2024-03-02 when the query ran in December).
    """
    df = pd.DataFrame(
        {"date_col": ["2024-01-31", "2024-02-01", "2024-02-29", "2024-03-31"]}
    )
    dttm_cols = (
        DateColumn(
            col_label="date_col", timestamp_format="%Y-%m-%d", time_shift="1 month"
        ),
    )

    normalize_dttm_col(df, dttm_cols)

    assert [ts.strftime("%Y-%m-%d") for ts in df["date_col"]] == [
        "2024-02-29",
        "2024-03-01",
        "2024-03-29",
        "2024-04-30",
    ]


def test_normalize_dttm_col_with_year_time_shift() -> None:
    """Year shifts clamp leap days instead of drifting by a fixed day count."""
    df = pd.DataFrame({"date_col": ["2024-02-29", "2024-03-01"]})
    dttm_cols = (
        DateColumn(
            col_label="date_col",
            timestamp_format="%Y-%m-%d",
            time_shift="1 year ago",
        ),
    )

    normalize_dttm_col(df, dttm_cols)

    assert [ts.strftime("%Y-%m-%d") for ts in df["date_col"]] == [
        "2023-02-28",
        "2023-03-01",
    ]


def test_normalize_dttm_col_with_unparseable_time_shift() -> None:
    """An unparseable shift must fail loudly instead of silently not shifting."""
    df = pd.DataFrame({"date_col": ["2024-01-01"]})
    dttm_cols = (
        DateColumn(
            col_label="date_col",
            timestamp_format="%Y-%m-%d",
            time_shift="not a shift",
        ),
    )

    with pytest.raises(QueryObjectValidationError):
        normalize_dttm_col(df, dttm_cols)


def test_normalize_dttm_col_with_anchor_time_shift() -> None:
    """Anchor phrases shift every row by one shared delta.

    "yesterday" resolves to a single timestamp (09:00 by default), so
    applying it per row collapses every row to 09:00 on the previous
    day. A shared delta preserves each row's time of day.
    """
    df = pd.DataFrame({"date_col": ["2024-01-15 08:00:00", "2024-01-15 20:00:00"]})
    dttm_cols = (
        DateColumn(
            col_label="date_col",
            timestamp_format="%Y-%m-%d %H:%M:%S",
            time_shift="yesterday",
        ),
    )

    normalize_dttm_col(df, dttm_cols)

    assert df["date_col"][1] - df["date_col"][0] == pd.Timedelta(hours=12)


def test_normalize_dttm_col_with_day_time_shift_across_dst() -> None:
    """Day shifts preserve the local clock time across DST boundaries.

    A "1 day" shift is a calendar operation, matching the offset
    alignment paths, so tz-aware values keep their wall-clock time and
    span 23 elapsed hours at spring-forward and 25 at fall-back instead
    of a fixed 24.
    """
    df = pd.DataFrame(
        {
            "date_col": pd.to_datetime(
                ["2024-03-09 12:00:00", "2024-11-02 12:00:00"]
            ).tz_localize("America/New_York")
        }
    )
    dttm_cols = (
        DateColumn(col_label="date_col", timestamp_format=None, time_shift="1 day"),
    )

    normalize_dttm_col(df, dttm_cols)

    assert [ts.strftime("%Y-%m-%d %H:%M %z") for ts in df["date_col"]] == [
        "2024-03-10 12:00 -0400",
        "2024-11-03 12:00 -0500",
    ]


def test_normalize_dttm_col_with_day_time_shift_into_dst_gap() -> None:
    """Shifts landing in the DST gap or repeated hour do not fail.

    A "1 day" shift from 2024-03-09 02:30 lands on a wall-clock time
    that does not exist in America/New_York, and one from
    2024-11-02 01:30 lands in the repeated fall-back hour; plain
    ``DateOffset`` arithmetic raises for both, failing the whole
    query. The gap value moves forward to the first valid time and
    the repeated-hour value takes the standard-time occurrence,
    matching the 25-hour fall-back day; other rows are unchanged.
    """
    df = pd.DataFrame(
        {
            "date_col": pd.to_datetime(
                ["2024-03-09 02:30:00", "2024-11-02 01:30:00", "2024-03-09 12:00:00"]
            ).tz_localize("America/New_York")
        }
    )
    dttm_cols = (
        DateColumn(col_label="date_col", timestamp_format=None, time_shift="1 day"),
    )

    normalize_dttm_col(df, dttm_cols)

    assert [ts.strftime("%Y-%m-%d %H:%M %z") for ts in df["date_col"]] == [
        "2024-03-10 03:00 -0400",
        "2024-11-03 01:30 -0500",
        "2024-03-10 12:00 -0400",
    ]

    # a month shift can land in the gap too
    df = pd.DataFrame(
        {
            "date_col": pd.to_datetime(["2024-02-10 02:30:00"]).tz_localize(
                "America/New_York"
            )
        }
    )
    dttm_cols = (
        DateColumn(col_label="date_col", timestamp_format=None, time_shift="1 month"),
    )

    normalize_dttm_col(df, dttm_cols)

    assert df["date_col"][0].strftime("%Y-%m-%d %H:%M %z") == "2024-03-10 03:00 -0400"


def test_normalize_dttm_col_with_constant_phrase_time_shift() -> None:
    """Constant phrases outside the ago/later form shift per row.

    "1 month from now" misses the ``DateOffset`` path but shifts every
    source time by the same calendar amount, so it is applied per value
    with month-end clamping; nulls stay null.
    """
    df = pd.DataFrame({"date_col": ["2024-01-31", "2024-03-31", None]})
    dttm_cols = (
        DateColumn(
            col_label="date_col",
            timestamp_format="%Y-%m-%d",
            time_shift="1 month from now",
        ),
    )

    normalize_dttm_col(df, dttm_cols)

    assert df["date_col"][0].strftime("%Y-%m-%d") == "2024-02-29"
    assert df["date_col"][1].strftime("%Y-%m-%d") == "2024-04-30"
    assert pd.isna(df["date_col"][2])


def test_normalize_dttm_col_with_empty_time_shift() -> None:
    """An empty time_shift is a no-op, as in get_since_until."""
    df = pd.DataFrame({"date_col": ["2024-01-15"]})
    dttm_cols = (
        DateColumn(col_label="date_col", timestamp_format="%Y-%m-%d", time_shift=""),
    )

    normalize_dttm_col(df, dttm_cols)

    assert df["date_col"][0].strftime("%Y-%m-%d") == "2024-01-15"


def test_normalize_dttm_col_with_offset_and_time_shift() -> None:
    """Test with both offset and time shift."""
    df = pd.DataFrame({"date_col": ["2020-01-01", "2021-01-01", "2022-01-01"]})
    dttm_cols = (
        DateColumn(
            col_label="date_col",
            timestamp_format="%Y-%m-%d",
            offset=3,
            time_shift="1 hour",
        ),
    )

    normalize_dttm_col(df, dttm_cols)

    assert is_datetime64_dtype(df["date_col"])
    assert df["date_col"][0].strftime("%Y-%m-%d %H:%M:%S") == "2020-01-01 04:00:00"
    assert df["date_col"][1].strftime("%Y-%m-%d %H:%M:%S") == "2021-01-01 04:00:00"
    assert df["date_col"][2].strftime("%Y-%m-%d %H:%M:%S") == "2022-01-01 04:00:00"


def test_normalize_dttm_col_with_timezone() -> None:
    """UTC-stored values are converted to the dataset's configured timezone."""
    # Winter date: Europe/Berlin is UTC+1, so 00:00 UTC renders as 01:00 local.
    df = pd.DataFrame({"date_col": ["2020-01-01 00:00:00"]})
    dttm_cols = (
        DateColumn(
            col_label="date_col",
            timestamp_format="%Y-%m-%d %H:%M:%S",
            timezone="Europe/Berlin",
        ),
    )

    normalize_dttm_col(df, dttm_cols)

    assert is_datetime64_dtype(df["date_col"])
    # tz-naive after conversion (display value), shifted by the zone offset.
    assert df["date_col"][0].tzinfo is None
    assert df["date_col"][0].strftime("%Y-%m-%d %H:%M:%S") == "2020-01-01 01:00:00"


def test_normalize_dttm_col_timezone_handles_dst() -> None:
    """The timezone path respects DST, unlike a fixed hour offset."""
    # Summer date: Europe/Berlin is UTC+2 (CEST), so 00:00 UTC renders as 02:00.
    df = pd.DataFrame({"date_col": ["2020-07-01 00:00:00"]})
    dttm_cols = (
        DateColumn(
            col_label="date_col",
            timestamp_format="%Y-%m-%d %H:%M:%S",
            timezone="Europe/Berlin",
        ),
    )

    normalize_dttm_col(df, dttm_cols)

    assert df["date_col"][0].strftime("%Y-%m-%d %H:%M:%S") == "2020-07-01 02:00:00"


def test_normalize_dttm_col_timezone_with_tz_aware_values() -> None:
    """Values that already carry a timezone are converted, not re-localized."""
    df = pd.DataFrame(
        {
            "date_col": pd.to_datetime(
                ["2020-01-01 00:00:00+00:00", "2020-07-01 05:00:00+05:00"],
                utc=True,
            )
        }
    )
    dttm_cols = (DateColumn(col_label="date_col", timezone="Europe/Berlin"),)

    normalize_dttm_col(df, dttm_cols)

    assert is_datetime64_dtype(df["date_col"])
    assert df["date_col"][0].tzinfo is None
    assert df["date_col"][0].strftime("%Y-%m-%d %H:%M:%S") == "2020-01-01 01:00:00"
    assert df["date_col"][1].strftime("%Y-%m-%d %H:%M:%S") == "2020-07-01 02:00:00"


def test_normalize_dttm_col_timezone_takes_precedence_over_offset() -> None:
    """When both timezone and offset are set, the timezone conversion wins."""
    df = pd.DataFrame({"date_col": ["2020-01-01 00:00:00"]})
    dttm_cols = (
        DateColumn(
            col_label="date_col",
            timestamp_format="%Y-%m-%d %H:%M:%S",
            timezone="Europe/Berlin",
            offset=10,
        ),
    )

    normalize_dttm_col(df, dttm_cols)

    # +1h from the Berlin (winter) conversion, NOT +10h from the offset.
    assert df["date_col"][0].strftime("%Y-%m-%d %H:%M:%S") == "2020-01-01 01:00:00"


def test_normalize_dttm_col_invalid_timezone_falls_back_to_offset() -> None:
    """An unknown timezone falls back to the plain hour offset."""
    df = pd.DataFrame({"date_col": ["2020-01-01 00:00:00"]})
    dttm_cols = (
        DateColumn(
            col_label="date_col",
            timestamp_format="%Y-%m-%d %H:%M:%S",
            timezone="Not/AZone",
            offset=3,
        ),
    )

    normalize_dttm_col(df, dttm_cols)

    assert df["date_col"][0].strftime("%Y-%m-%d %H:%M:%S") == "2020-01-01 03:00:00"


def test_normalize_dttm_col_timezone_leaves_date_only_column() -> None:
    """
    A date-only column (such as ``DATE``) has no time of day, so the timezone
    leaves it as it is, and still takes precedence over the offset.
    """
    df = pd.DataFrame({"date_col": ["2020-01-01"]})
    dttm_cols = (
        DateColumn(
            col_label="date_col",
            timestamp_format="%Y-%m-%d",
            timezone="America/New_York",
            offset=3,
            date_only=True,
        ),
    )

    normalize_dttm_col(df, dttm_cols)

    assert df["date_col"][0].strftime("%Y-%m-%d %H:%M:%S") == "2020-01-01 00:00:00"


def test_normalize_dttm_col_invalid_date_coerced() -> None:
    """Test that invalid dates are coerced to NaT."""
    df = pd.DataFrame({"date_col": ["2020-01-01", "invalid_date", "2022-01-01"]})
    dttm_cols = (DateColumn(col_label="date_col", timestamp_format="%Y-%m-%d"),)

    normalize_dttm_col(df, dttm_cols)

    assert is_datetime64_dtype(df["date_col"])
    assert df["date_col"][0].strftime("%Y-%m-%d") == "2020-01-01"
    assert pd.isna(df["date_col"][1])
    assert df["date_col"][2].strftime("%Y-%m-%d") == "2022-01-01"


def test_normalize_dttm_col_invalid_epoch_coerced() -> None:
    """Test that invalid epoch values are coerced to NaT."""
    df = pd.DataFrame(
        {"epoch_col": [1577836800, np.nan, 1640995200]}  # 2020-01-01, NaN, 2022-01-01
    )
    dttm_cols = (DateColumn(col_label="epoch_col", timestamp_format="epoch_s"),)

    normalize_dttm_col(df, dttm_cols)

    assert is_datetime64_dtype(df["epoch_col"])
    assert df["epoch_col"][0].strftime("%Y-%m-%d") == "2020-01-01"
    assert pd.isna(df["epoch_col"][1])
    assert df["epoch_col"][2].strftime("%Y-%m-%d") == "2022-01-01"


def test_normalize_dttm_col_non_existing_column() -> None:
    """Test handling of non-existing columns."""
    df = pd.DataFrame({"existing_col": [1, 2, 3]})
    dttm_cols = (DateColumn(col_label="non_existing_col", timestamp_format="%Y-%m-%d"),)

    # Should not raise any exception
    normalize_dttm_col(df, dttm_cols)

    # DataFrame should remain unchanged
    assert list(df.columns) == ["existing_col"]
    assert df["existing_col"].tolist() == [1, 2, 3]


def test_normalize_dttm_col_multiple_columns() -> None:
    """Test normalizing multiple datetime columns."""
    df = pd.DataFrame(
        {
            "date_col1": ["2020-01-01", "2021-01-01", "2022-01-01"],
            "date_col2": ["01/01/2020", "01/01/2021", "01/01/2022"],
        }
    )
    dttm_cols = (
        DateColumn(col_label="date_col1", timestamp_format="%Y-%m-%d"),
        DateColumn(col_label="date_col2", timestamp_format="%m/%d/%Y"),
    )

    normalize_dttm_col(df, dttm_cols)

    assert is_datetime64_dtype(df["date_col1"])
    assert is_datetime64_dtype(df["date_col2"])
    assert df["date_col1"][0].strftime("%Y-%m-%d") == "2020-01-01"
    assert df["date_col2"][0].strftime("%Y-%m-%d") == "2020-01-01"


def test_normalize_dttm_col_already_datetime_series() -> None:
    """Test handling of already datetime series with epoch format."""
    # Create a DataFrame with timestamp strings
    df = pd.DataFrame(
        {
            "ts_col": [
                "2020-01-01 00:00:00",
                "2021-01-01 00:00:00",
                "2022-01-01 00:00:00",
            ]
        }
    )
    dttm_cols = (DateColumn(col_label="ts_col", timestamp_format="epoch_s"),)

    normalize_dttm_col(df, dttm_cols)

    assert is_datetime64_dtype(df["ts_col"])
    assert df["ts_col"][0].strftime("%Y-%m-%d") == "2020-01-01"
    assert df["ts_col"][1].strftime("%Y-%m-%d") == "2021-01-01"
    assert df["ts_col"][2].strftime("%Y-%m-%d") == "2022-01-01"


def test_check_if_safe_zip_success(app_context: None) -> None:
    """
    Test if ZIP files are safe
    """
    ZipFile = MagicMock()  # noqa: N806
    ZipFile.infolist.return_value = [
        MockZipInfo(file_size=1000, compress_size=10),
        MockZipInfo(file_size=1000, compress_size=10),
        MockZipInfo(file_size=1000, compress_size=10),
        MockZipInfo(file_size=1000, compress_size=10),
        MockZipInfo(file_size=1000, compress_size=10),
    ]
    check_is_safe_zip(ZipFile)


def test_check_if_safe_zip_high_rate(app_context: None) -> None:
    """
    Test if ZIP files is not highly compressed
    """
    ZipFile = MagicMock()  # noqa: N806
    ZipFile.infolist.return_value = [
        MockZipInfo(file_size=1000, compress_size=1),
        MockZipInfo(file_size=1000, compress_size=1),
        MockZipInfo(file_size=1000, compress_size=1),
        MockZipInfo(file_size=1000, compress_size=1),
        MockZipInfo(file_size=1000, compress_size=1),
    ]
    with pytest.raises(SupersetException):
        check_is_safe_zip(ZipFile)


def test_check_if_safe_zip_hidden_bomb(app_context: None) -> None:
    """
    Test if ZIP file does not contain a big file highly compressed
    """
    ZipFile = MagicMock()  # noqa: N806
    ZipFile.infolist.return_value = [
        MockZipInfo(file_size=1000, compress_size=100),
        MockZipInfo(file_size=1000, compress_size=100),
        MockZipInfo(file_size=1000, compress_size=100),
        MockZipInfo(file_size=1000, compress_size=100),
        MockZipInfo(file_size=1000 * (1024 * 1024), compress_size=100),
    ]
    with pytest.raises(SupersetException):
        check_is_safe_zip(ZipFile)


def test_check_if_safe_zip_total_size(app_context: None) -> None:
    """Total decompressed size above the threshold is rejected even when each
    individual entry is within the per-file limit and the ratio is low."""
    hundred_mb = 100 * 1024 * 1024
    ZipFile = MagicMock()  # noqa: N806
    # 11 entries x 100MB = 1.1GB total (> 1GB cap); per-file == limit, ratio 1.
    ZipFile.infolist.return_value = [
        MockZipInfo(file_size=hundred_mb, compress_size=hundred_mb) for _ in range(11)
    ]
    with pytest.raises(SupersetException):
        check_is_safe_zip(ZipFile)


def test_check_if_safe_zip_zero_compress_size(app_context: None) -> None:
    """A zero compressed size must not raise ZeroDivisionError."""
    ZipFile = MagicMock()  # noqa: N806
    ZipFile.infolist.return_value = [
        MockZipInfo(file_size=0, compress_size=0),
        MockZipInfo(file_size=1000, compress_size=0),
    ]
    # Must complete without raising (ZeroDivisionError previously).
    check_is_safe_zip(ZipFile)


def test_generic_constraint_name_exists():
    # Create a mock SQLAlchemy database object
    database_mock = MagicMock()

    # Define the table name and constraint details
    table_name = "my_table"
    columns = {"column1", "column2"}
    referenced_table_name = "other_table"
    constraint_name = "my_constraint"

    # Create a mock table object with the same structure
    table_mock = MagicMock()
    table_mock.name = table_name
    table_mock.columns = [MagicMock(name=col) for col in columns]

    # Create a mock for the referred_table with a name attribute
    referred_table_mock = MagicMock()
    referred_table_mock.name = referenced_table_name

    # Create a mock for the foreign key constraint with a name attribute
    foreign_key_constraint_mock = MagicMock()
    foreign_key_constraint_mock.name = constraint_name
    foreign_key_constraint_mock.referred_table = referred_table_mock
    foreign_key_constraint_mock.column_keys = list(columns)

    # Set the foreign key constraint mock as part of the table's constraints
    table_mock.foreign_key_constraints = [foreign_key_constraint_mock]

    # Configure the autoload behavior for the database mock
    database_mock.metadata = MagicMock()
    database_mock.metadata.tables = {table_name: table_mock}

    # Mock the sa.Table creation with autoload
    with patch("superset.utils.core.sa.Table") as table_creation_mock:
        table_creation_mock.return_value = table_mock

        result = generic_find_constraint_name(
            table_name, columns, referenced_table_name, database_mock
        )

    assert result == constraint_name


def test_generic_constraint_name_not_found():
    # Create a mock SQLAlchemy database object
    database_mock = MagicMock()

    # Define the table name and constraint details
    table_name = "my_table"
    columns = {"column1", "column2"}
    referenced_table_name = "other_table"

    # Create a mock table object with the same structure but no matching constraint
    table_mock = MagicMock()
    table_mock.name = table_name
    table_mock.columns = [MagicMock(name=col) for col in columns]
    table_mock.foreign_key_constraints = []

    # Configure the autoload behavior for the database mock
    database_mock.metadata = MagicMock()
    database_mock.metadata.tables = {table_name: table_mock}

    result = generic_find_constraint_name(
        table_name, columns, referenced_table_name, database_mock
    )

    assert result is None


def test_generic_find_fk_constraint_exists():
    insp_mock = MagicMock()
    table_name = "my_table"
    columns = {"column1", "column2"}
    referenced_table_name = "other_table"
    constraint_name = "my_constraint"

    # Create a mock for the foreign key constraint as a dictionary
    constraint_mock = {
        "name": constraint_name,
        "referred_table": referenced_table_name,
        "referred_columns": list(columns),
    }

    # Configure the Inspector mock to return the list of foreign key constraints
    insp_mock.get_foreign_keys.return_value = [constraint_mock]

    result = generic_find_fk_constraint_name(
        table_name, columns, referenced_table_name, insp_mock
    )

    assert result == constraint_name


def test_generic_find_fk_constraint_none_exist():
    insp_mock = MagicMock()
    table_name = "my_table"
    columns = {"column1", "column2"}
    referenced_table_name = "other_table"

    # Configure the Inspector mock to return the list of foreign key constraints
    insp_mock.get_foreign_keys.return_value = []

    result = generic_find_fk_constraint_name(
        table_name, columns, referenced_table_name, insp_mock
    )

    assert result is None


def test_generic_find_uq_constraint_accepts_list():
    """Regression pin for the ``list == set`` foot-gun.

    Migration ``df3d7e2eb9a4`` passed a list and silently never matched,
    because the helper compared it with ``==`` against a set. The helper
    coerces its ``columns`` argument, so a list argument MUST find the
    constraint."""
    insp_mock = MagicMock()
    insp_mock.get_unique_constraints.return_value = [
        {
            "name": "_customer_location_uc",
            "column_names": ["database_id", "schema", "table_name"],
        },
    ]

    result = generic_find_uq_constraint_name(
        "tables",
        ["database_id", "schema", "table_name"],  # deliberately a list
        insp_mock,
    )

    assert result == "_customer_location_uc"


def test_generic_find_uq_constraint_with_set():
    """The documented set-shaped argument keeps working unchanged."""
    insp_mock = MagicMock()
    insp_mock.get_unique_constraints.return_value = [
        {
            "name": "_customer_location_uc",
            "column_names": ["database_id", "schema", "table_name"],
        },
    ]

    result = generic_find_uq_constraint_name(
        "tables",
        {"database_id", "schema", "table_name"},
        insp_mock,
    )

    assert result == "_customer_location_uc"


def test_generic_find_uq_constraint_no_partial_match():
    """A 3-column lookup MUST NOT match a 4-column constraint: the
    take-2 drop migration relies on exact set equality so the model's
    intended ``(database_id, catalog, schema, table_name)`` constraint is
    never at risk."""
    insp_mock = MagicMock()
    insp_mock.get_unique_constraints.return_value = [
        {
            "name": "uq_tables_database_id",
            "column_names": ["database_id", "catalog", "schema", "table_name"],
        },
    ]

    result = generic_find_uq_constraint_name(
        "tables",
        {"database_id", "schema", "table_name"},
        insp_mock,
    )

    assert result is None


def test_get_datasource_full_name():
    """
    Test the `get_datasource_full_name` function.

    This is used to build permissions, so it doesn't really return the datasource full
    name. Instead, it returns a fully qualified table name that includes the database
    name and schema, with each part wrapped in square brackets.
    """
    assert (
        get_datasource_full_name("db", "table", "catalog", "schema")
        == "[db].[catalog].[schema].[table]"
    )

    assert get_datasource_full_name("db", "table", None, None) == "[db].[table]"

    assert (
        get_datasource_full_name("db", "table", None, "schema")
        == "[db].[schema].[table]"
    )

    assert (
        get_datasource_full_name("db", "table", "catalog", None)
        == "[db].[catalog].[table]"
    )


@pytest.mark.parametrize(
    "referrer,expected",
    [
        (None, None),
        ("https://mysuperset.com/abc", None),
        ("https://mysuperset.com/superset/dashboard/", QuerySource.DASHBOARD),
        ("https://mysuperset.com/dashboard/1/", QuerySource.DASHBOARD),
        ("https://mysuperset.com/myapp/dashboard/1/", QuerySource.DASHBOARD),
        ("https://mysuperset.com/explore/", QuerySource.CHART),
        ("https://mysuperset.com/myapp/explore/", QuerySource.CHART),
        ("https://mysuperset.com/sqllab/", QuerySource.SQL_LAB),
        ("https://mysuperset.com/myapp/sqllab/", QuerySource.SQL_LAB),
        # Matching is path-scoped: a query-string payload embedding another
        # route segment must not win over (or fabricate) an attribution.
        ("https://mysuperset.com/explore/?next=/dashboard/1/", QuerySource.CHART),
        ("https://mysuperset.com/?next=/dashboard/1/", None),
        # Substring match is slash-bounded: a sibling route that merely shares
        # the leading token (`/dashboardx/`, `/explorer/`) must NOT match. Pins
        # the trailing `/` in the `"/dashboard/" in path` checks against a
        # future loosening to a prefix/startswith compare.
        ("https://mysuperset.com/dashboardx/", None),
        ("https://mysuperset.com/explorer/", None),
        ("https://mysuperset.com/sqllab_extra/", None),
        # The bare token without a trailing slash is also not a match — the
        # canonical routes always carry the trailing slash.
        ("https://mysuperset.com/dashboard", None),
        # Referer is client-controlled: a malformed URL (unclosed IPv6
        # bracket makes urlparse raise ValueError) must yield None, not 500.
        ("http://[/explore/", None),
    ],
)
def test_get_query_source_from_request(
    referrer: str | None,
    expected: QuerySource | None,
    mocker: MockerFixture,
    app_context: None,
) -> None:
    if referrer:
        # Use has_request_context to mock request when not in a request context
        with mocker.patch("flask.has_request_context", return_value=True):
            request_mock = mocker.MagicMock()
            request_mock.referrer = referrer
            mocker.patch("superset.utils.core.request", request_mock)
            assert get_query_source_from_request() == expected
    else:
        # When no referrer, test without request context
        with mocker.patch("flask.has_request_context", return_value=False):
            assert get_query_source_from_request() == expected


@with_config({"USER_AGENT_FUNC": None})
def test_get_user_agent(mocker: MockerFixture, app_context: None) -> None:
    database_mock = mocker.MagicMock()
    database_mock.database_name = "mydb"

    assert get_user_agent(database_mock, QuerySource.DASHBOARD) == "Apache Superset", (
        "The default user agent should be returned"
    )


@with_config(
    {
        "USER_AGENT_FUNC": lambda database, source: (
            f"{database.database_name} {source.name}"
        )
    }
)
def test_get_user_agent_custom(mocker: MockerFixture, app_context: None) -> None:
    database_mock = mocker.MagicMock()
    database_mock.database_name = "mydb"

    assert get_user_agent(database_mock, QuerySource.DASHBOARD) == "mydb DASHBOARD", (
        "the custom user agent function result should have been returned"
    )


@pytest.mark.parametrize(
    "path,kwargs,expected",
    [
        (
            "/api/v1/chart/data?form_data=%7B%22slice_id%22%3A12%7D&dashboard_id=3",
            {"json": {"form_data": {"slice_id": 12, "dashboardId": 3}}},
            {"dashboard_id": 3, "chart_id": 12},
        ),
        (
            "/api/v1/chart/data",
            {"json": {"form_data": {"dashboardId": 3, "native_filter_id": "F-1"}}},
            {"dashboard_id": 3},
        ),
        (
            "/api/v1/chart/data",
            {"data": {"form_data": json.dumps({"form_data": {"slice_id": 12}})}},
            {"chart_id": 12},
        ),
        (
            "/api/v1/chart/data?form_data=%7Bbroken",
            {"json": {"form_data": {"slice_id": 12}}},
            {"chart_id": 12},
        ),
        (
            "/api/v1/chart/data?dashboard_id=3%27%3B",
            {"json": {"form_data": {"slice_id": "12 OR 1", "dashboardId": [3]}}},
            {},
        ),
        (
            "/api/v1/chart/data",
            {"data": {"form_data": '{"form_data": {"slice_id": 1e999}}'}},
            {},
        ),
        (
            "/api/v1/chart/warm_up_cache",
            {"method": "PUT", "json": {"chart_id": 12, "dashboard_id": 3}},
            {"dashboard_id": 3, "chart_id": 12},
        ),
        ("/api/v1/sqllab/execute/", {"json": {"sql": "SELECT 1"}}, {}),
    ],
)
def test_get_query_log_context_from_request(
    path: str, kwargs: dict[str, Any], expected: dict[str, Any], app_context: None
) -> None:
    with current_app.test_request_context(path, **{"method": "POST", **kwargs}):
        assert get_query_log_context() == expected


def test_get_query_log_context_prefers_route_chart_id(app_context: None) -> None:
    with current_app.test_request_context("/api/v1/chart/224/data/"):
        g.form_data = {"form_data": {"slice_id": 193}}

        assert get_query_log_context() == {"chart_id": 224}


def test_get_query_log_context_from_worker(app_context: None) -> None:
    g.user = MagicMock(username="alice")
    g.form_data = {"form_data": {"slice_id": 12, "dashboardId": "3"}}

    assert get_query_log_context() == {
        "user": "alice",
        "dashboard_id": 3,
        "chart_id": 12,
    }


def test_get_query_log_context_from_report_worker(app_context: None) -> None:
    g.form_data = {"form_data": {"slice_id": 193}}

    with override_query_log_context({"report_id": 9}):
        with override_query_log_context({"chart_id": 224}):
            assert get_query_log_context() == {"chart_id": 224, "report_id": 9}
        assert get_query_log_context() == {"chart_id": 193, "report_id": 9}

    assert get_query_log_context() == {"chart_id": 193}


def test_get_query_log_context_from_report_session(app_context: None) -> None:
    with current_app.test_request_context(
        "/api/v1/chart/data?form_data=%7B%22slice_id%22%3A224%7D",
        method="POST",
        data={"form_data": json.dumps({"form_data": {"slice_id": 193}})},
    ):
        session["query_log_context"] = {"report_id": 9}

        assert get_query_log_context() == {"chart_id": 224, "report_id": 9}


def test_get_query_log_context_from_sqllab_query(app_context: None) -> None:
    g.user = MagicMock(username="alice")

    assert get_query_log_context(Query(id=5)) == {
        "user": "alice",
        "sqllab_query_id": 5,
    }


@with_config({"QUERY_LOG_COMMENT_FUNC": None})
def test_get_query_log_comment_disabled(app_context: None) -> None:
    assert get_query_log_comment(MagicMock(), Query(id=5)) is None


@with_config(
    {
        "QUERY_LOG_COMMENT_FUNC": lambda database, context: (
            f"{database.database_name} {json.dumps(context)}"
        )
    }
)
def test_get_query_log_comment_custom(app_context: None) -> None:
    database = MagicMock()
    database.database_name = "mydb"

    assert get_query_log_comment(database, Query(id=5)) == 'mydb {"sqllab_query_id": 5}'


def test_merge_extra_filters():
    # does nothing if no extra filters
    form_data = {"A": 1, "B": 2, "c": "test"}
    expected = {**form_data, "adhoc_filters": [], "applied_time_extras": {}}
    merge_extra_filters(form_data)
    assert form_data == expected
    # empty extra_filters
    form_data = {"A": 1, "B": 2, "c": "test", "extra_filters": []}
    expected = {
        "A": 1,
        "B": 2,
        "c": "test",
        "adhoc_filters": [],
        "applied_time_extras": {},
    }
    merge_extra_filters(form_data)
    assert form_data == expected
    # copy over extra filters into empty filters
    form_data = {
        "extra_filters": [
            {"col": "a", "op": "in", "val": "someval"},
            {"col": "B", "op": "==", "val": ["c1", "c2"]},
        ]
    }
    expected = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "someval",
                "expressionType": "SIMPLE",
                "filterOptionName": (
                    "eb77ff8188437d8722af8c932727da1e83ec37e88aaf800a3859ed352d87119f"
                ),
                "isExtra": True,
                "operator": "in",
                "subject": "a",
            },
            {
                "clause": "WHERE",
                "comparator": ["c1", "c2"],
                "expressionType": "SIMPLE",
                "filterOptionName": (
                    "48dd60c7ecb8699b51e36ce956ba481aa5382548811aecec71af7e550c59762c"
                ),
                "isExtra": True,
                "operator": "==",
                "subject": "B",
            },
        ],
        "applied_time_extras": {},
    }
    merge_extra_filters(form_data)
    assert form_data == expected
    # adds extra filters to existing filters
    form_data = {
        "extra_filters": [
            {"col": "a", "op": "in", "val": "someval"},
            {"col": "B", "op": "==", "val": ["c1", "c2"]},
        ],
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": ["G1", "g2"],
                "expressionType": "SIMPLE",
                "operator": "!=",
                "subject": "D",
            }
        ],
    }
    expected = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": ["G1", "g2"],
                "expressionType": "SIMPLE",
                "operator": "!=",
                "subject": "D",
            },
            {
                "clause": "WHERE",
                "comparator": "someval",
                "expressionType": "SIMPLE",
                "filterOptionName": (
                    "eb77ff8188437d8722af8c932727da1e83ec37e88aaf800a3859ed352d87119f"
                ),
                "isExtra": True,
                "operator": "in",
                "subject": "a",
            },
            {
                "clause": "WHERE",
                "comparator": ["c1", "c2"],
                "expressionType": "SIMPLE",
                "filterOptionName": (
                    "48dd60c7ecb8699b51e36ce956ba481aa5382548811aecec71af7e550c59762c"
                ),
                "isExtra": True,
                "operator": "==",
                "subject": "B",
            },
        ],
        "applied_time_extras": {},
    }
    merge_extra_filters(form_data)
    assert form_data == expected
    # adds extra filters to existing filters and sets time options
    form_data = {
        "extra_filters": [
            {"col": "__time_range", "op": "in", "val": "1 year ago :"},
            {"col": "__time_col", "op": "in", "val": "birth_year"},
            {"col": "__time_grain", "op": "in", "val": "years"},
            {"col": "A", "op": "like", "val": "hello"},
        ]
    }
    expected = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "hello",
                "expressionType": "SIMPLE",
                "filterOptionName": (
                    "2ca91524f5ab8e39d6aa5373d1f11301ad2c5b95f5aa77eb30d92f572f5b9157"
                ),
                "isExtra": True,
                "operator": "like",
                "subject": "A",
            }
        ],
        "time_range": "1 year ago :",
        "granularity_sqla": "birth_year",
        "time_grain_sqla": "years",
        "applied_time_extras": {
            "__time_range": "1 year ago :",
            "__time_col": "birth_year",
            "__time_grain": "years",
        },
    }
    merge_extra_filters(form_data)
    assert form_data == expected


def test_merge_custom_form_data():
    base = {"existing": 1, "groupby": ["country"], "override": "base"}
    new = {"groupby": ["region"], "override": "new", "added": True}
    assert merge_custom_form_data(base, new) == {
        "existing": 1,
        "groupby": ["country", "region"],
        "override": "new",
        "added": True,
    }
    # inputs are not mutated
    assert base == {"existing": 1, "groupby": ["country"], "override": "base"}
    assert new == {"groupby": ["region"], "override": "new", "added": True}
    assert merge_custom_form_data({}, {}) == {}


def test_merge_extra_form_data_append_keys():
    form_data = {
        "viz_type": "table",
        "custom_form_data": {"existing": 1, "groupby": ["country"]},
        "interactive_groupby": ["country"],
        "extra_form_data": {
            "custom_form_data": {"groupby": ["region"]},
            "interactive_groupby": ["region"],
            "interactive_highlight": ["region"],
            "interactive_drilldown": ["city"],
            "time_range": "Last 7 days",
        },
    }
    merge_extra_form_data(form_data)
    assert form_data["custom_form_data"] == {
        "existing": 1,
        "groupby": ["country", "region"],
    }
    assert form_data["interactive_groupby"] == ["country", "region"]
    assert form_data["interactive_highlight"] == ["region"]
    assert form_data["interactive_drilldown"] == ["city"]
    assert form_data["time_range"] == "Last 7 days"
    assert "extra_form_data" not in form_data
    assert "key" not in form_data


def test_merge_extra_filters_ignores_empty_filters():
    form_data = {
        "extra_filters": [
            {"col": "a", "op": "in", "val": ""},
            {"col": "B", "op": "==", "val": []},
            {"col": "c", "op": "==", "val": None},
            {"col": "d", "val": None},
        ]
    }
    expected = {"adhoc_filters": [], "applied_time_extras": {}}
    merge_extra_filters(form_data)
    assert form_data == expected


@pytest.mark.parametrize("val", [0, False, 0.0])
def test_merge_extra_filters_keeps_falsy_values(val: Any) -> None:
    # 0/False are real filter values (e.g. a cross-filter on a zero or
    # boolean column), not empty selections, so they must reach the query.
    form_data = {"extra_filters": [{"col": "amount", "op": "==", "val": val}]}
    merge_extra_filters(form_data)
    assert len(form_data["adhoc_filters"]) == 1
    adhoc_filter = form_data["adhoc_filters"][0]
    assert adhoc_filter["subject"] == "amount"
    assert adhoc_filter["operator"] == "=="
    assert adhoc_filter["comparator"] == val
    assert type(adhoc_filter["comparator"]) is type(val)
    assert adhoc_filter["isExtra"] is True


@pytest.mark.parametrize("op", ["IS NULL", "IS NOT NULL"])
@pytest.mark.parametrize("filtr", [{"val": None}, {"val": ""}, {}])
def test_merge_extra_filters_keeps_no_value_operators(
    op: str, filtr: dict[str, Any]
) -> None:
    # IS NULL / IS NOT NULL carry no value, so a missing or empty ``val``
    # must not drop them (or raise a KeyError).
    form_data = {"extra_filters": [{"col": "region", "op": op, **filtr}]}
    merge_extra_filters(form_data)
    assert len(form_data["adhoc_filters"]) == 1
    adhoc_filter = form_data["adhoc_filters"][0]
    assert adhoc_filter["subject"] == "region"
    assert adhoc_filter["operator"] == op
    assert adhoc_filter["comparator"] == filtr.get("val")
    assert adhoc_filter["isExtra"] is True
    assert "extra_filters" not in form_data


@pytest.mark.parametrize(
    "op",
    [
        "IS_NULL",
        "IS_NOT_NULL",
        "IS_TRUE",
        "IS_FALSE",
        "LATEST PARTITION",
        "LATEST_PARTITION",
    ],
)
@pytest.mark.parametrize("filtr", [{"val": None}, {"val": ""}, {"val": []}, {}])
def test_merge_extra_filters_skips_native_no_value_spellings(
    op: str, filtr: dict[str, Any]
) -> None:
    # The native spellings are not ``FilterOperator`` values, so the query
    # builder cannot run them: with no value they are skipped, not merged.
    with pytest.raises(ValueError, match="is not a valid FilterOperator"):
        FilterOperator(op.upper())
    form_data = {"extra_filters": [{"col": "region", "op": op, **filtr}]}
    merge_extra_filters(form_data)
    assert form_data == {"adhoc_filters": [], "applied_time_extras": {}}


@pytest.mark.parametrize("op", ["IS TRUE", "IS FALSE", "IS_EMPTY", "IS_NOT_EMPTY"])
def test_merge_extra_filters_keeps_other_no_value_operators(op: str) -> None:
    # Every no-value operator ``FilterOperator`` defines is kept.
    assert FilterOperator(op.upper()) == op
    form_data = {"extra_filters": [{"col": "region", "op": op}]}
    merge_extra_filters(form_data)
    assert [f["operator"] for f in form_data["adhoc_filters"]] == [op]


def test_merge_extra_filters_dedupes_native_spelling_by_value() -> None:
    # A native spelling that does carry a value is compared by value with the
    # filters already on the chart, like any other operator.
    existing = {
        "clause": "WHERE",
        "comparator": "x",
        "expressionType": "SIMPLE",
        "operator": "IS_NULL",
        "subject": "region",
    }
    form_data = {
        "adhoc_filters": [existing],
        "extra_filters": [{"col": "region", "op": "IS_NULL", "val": "x"}],
    }
    merge_extra_filters(form_data)
    assert form_data["adhoc_filters"] == [existing]


@pytest.mark.parametrize("op", [["IS NULL"], {"a": 1}, None, 1])
def test_merge_extra_filters_skips_non_string_operator_without_value(
    op: Any,
) -> None:
    # A malformed operator with no value is skipped rather than raising.
    form_data = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": None,
                "expressionType": "SIMPLE",
                "operator": op,
                "subject": "region",
            }
        ],
        "extra_filters": [{"col": "region", "op": op, "val": None}],
    }
    merge_extra_filters(form_data)
    assert len(form_data["adhoc_filters"]) == 1
    assert "extra_filters" not in form_data


@pytest.mark.parametrize("filtr", [{"val": "No filter"}, {"val": None}, {}])
def test_merge_extra_filters_ignores_unset_time_range(
    filtr: dict[str, Any],
) -> None:
    # A time extra with no value, or the "No filter" placeholder, changes nothing.
    form_data = {
        "time_range": "Last week",
        "extra_filters": [{"col": "__time_range", "op": "==", **filtr}],
    }
    merge_extra_filters(form_data)
    assert form_data == {
        "time_range": "Last week",
        "adhoc_filters": [],
        "applied_time_extras": {},
    }


def test_merge_extra_filters_ignores_missing_value() -> None:
    # Operators that need a value still skip an entry that has none.
    form_data = {"extra_filters": [{"col": "region", "op": "=="}]}
    merge_extra_filters(form_data)
    assert form_data == {"adhoc_filters": [], "applied_time_extras": {}}


@pytest.mark.parametrize(
    "existing_op,expected_count",
    [("IS NULL", 1), ("IS NOT NULL", 2)],
)
def test_merge_extra_filters_dedupes_no_value_operators(
    existing_op: str, expected_count: int
) -> None:
    form_data = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": None,
                "expressionType": "SIMPLE",
                "operator": existing_op,
                "subject": "region",
            }
        ],
        "extra_filters": [{"col": "region", "op": "IS NULL", "val": None}],
    }
    merge_extra_filters(form_data)
    assert len(form_data["adhoc_filters"]) == expected_count


@pytest.mark.parametrize(
    "existing,extra,expected_count",
    [(0, 0, 1), (False, False, 1), (1, 0, 2), (True, False, 2)],
)
def test_merge_extra_filters_dedupes_falsy_values(
    existing: Any, extra: Any, expected_count: int
) -> None:
    form_data = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": existing,
                "expressionType": "SIMPLE",
                "operator": "==",
                "subject": "amount",
            }
        ],
        "extra_filters": [{"col": "amount", "op": "==", "val": extra}],
    }
    merge_extra_filters(form_data)
    assert len(form_data["adhoc_filters"]) == expected_count


def test_merge_extra_filters_ignores_nones():
    form_data = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "",
                "expressionType": "SIMPLE",
                "operator": "in",
                "subject": None,
            }
        ],
        "extra_filters": [{"col": "B", "op": "==", "val": []}],
    }
    expected = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "",
                "expressionType": "SIMPLE",
                "operator": "in",
                "subject": None,
            }
        ],
        "applied_time_extras": {},
    }
    merge_extra_filters(form_data)
    assert form_data == expected


def test_merge_extra_filters_ignores_equal_filters():
    form_data = {
        "extra_filters": [
            {"col": "a", "op": "in", "val": "someval"},
            {"col": "B", "op": "==", "val": ["c1", "c2"]},
            {"col": "c", "op": "in", "val": ["c1", 1, None]},
        ],
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "someval",
                "expressionType": "SIMPLE",
                "operator": "in",
                "subject": "a",
            },
            {
                "clause": "WHERE",
                "comparator": ["c1", "c2"],
                "expressionType": "SIMPLE",
                "operator": "==",
                "subject": "B",
            },
            {
                "clause": "WHERE",
                "comparator": ["c1", 1, None],
                "expressionType": "SIMPLE",
                "operator": "in",
                "subject": "c",
            },
        ],
    }
    expected = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "someval",
                "expressionType": "SIMPLE",
                "operator": "in",
                "subject": "a",
            },
            {
                "clause": "WHERE",
                "comparator": ["c1", "c2"],
                "expressionType": "SIMPLE",
                "operator": "==",
                "subject": "B",
            },
            {
                "clause": "WHERE",
                "comparator": ["c1", 1, None],
                "expressionType": "SIMPLE",
                "operator": "in",
                "subject": "c",
            },
        ],
        "applied_time_extras": {},
    }
    merge_extra_filters(form_data)
    assert form_data == expected


def test_merge_extra_filters_merges_different_val_types():
    form_data = {
        "extra_filters": [
            {"col": "a", "op": "in", "val": ["g1", "g2"]},
            {"col": "B", "op": "==", "val": ["c1", "c2"]},
        ],
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "someval",
                "expressionType": "SIMPLE",
                "operator": "in",
                "subject": "a",
            },
            {
                "clause": "WHERE",
                "comparator": ["c1", "c2"],
                "expressionType": "SIMPLE",
                "operator": "==",
                "subject": "B",
            },
        ],
    }
    expected = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "someval",
                "expressionType": "SIMPLE",
                "operator": "in",
                "subject": "a",
            },
            {
                "clause": "WHERE",
                "comparator": ["c1", "c2"],
                "expressionType": "SIMPLE",
                "operator": "==",
                "subject": "B",
            },
            {
                "clause": "WHERE",
                "comparator": ["g1", "g2"],
                "expressionType": "SIMPLE",
                "filterOptionName": (
                    "e2f7d6304169124258364916403b2d9208fce39dd7771797726111b7498bbd52"
                ),
                "isExtra": True,
                "operator": "in",
                "subject": "a",
            },
        ],
        "applied_time_extras": {},
    }
    merge_extra_filters(form_data)
    assert form_data == expected
    form_data = {
        "extra_filters": [
            {"col": "a", "op": "in", "val": "someval"},
            {"col": "B", "op": "==", "val": ["c1", "c2"]},
        ],
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": ["g1", "g2"],
                "expressionType": "SIMPLE",
                "operator": "in",
                "subject": "a",
            },
            {
                "clause": "WHERE",
                "comparator": ["c1", "c2"],
                "expressionType": "SIMPLE",
                "operator": "==",
                "subject": "B",
            },
        ],
    }
    expected = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": ["g1", "g2"],
                "expressionType": "SIMPLE",
                "operator": "in",
                "subject": "a",
            },
            {
                "clause": "WHERE",
                "comparator": ["c1", "c2"],
                "expressionType": "SIMPLE",
                "operator": "==",
                "subject": "B",
            },
            {
                "clause": "WHERE",
                "comparator": "someval",
                "expressionType": "SIMPLE",
                "filterOptionName": (
                    "eb77ff8188437d8722af8c932727da1e83ec37e88aaf800a3859ed352d87119f"
                ),
                "isExtra": True,
                "operator": "in",
                "subject": "a",
            },
        ],
        "applied_time_extras": {},
    }
    merge_extra_filters(form_data)
    assert form_data == expected


def test_merge_extra_filters_adds_unequal_lists():
    form_data = {
        "extra_filters": [
            {"col": "a", "op": "in", "val": ["g1", "g2", "g3"]},
            {"col": "B", "op": "==", "val": ["c1", "c2", "c3"]},
        ],
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": ["g1", "g2"],
                "expressionType": "SIMPLE",
                "operator": "in",
                "subject": "a",
            },
            {
                "clause": "WHERE",
                "comparator": ["c1", "c2"],
                "expressionType": "SIMPLE",
                "operator": "==",
                "subject": "B",
            },
        ],
    }
    expected = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": ["g1", "g2"],
                "expressionType": "SIMPLE",
                "operator": "in",
                "subject": "a",
            },
            {
                "clause": "WHERE",
                "comparator": ["c1", "c2"],
                "expressionType": "SIMPLE",
                "operator": "==",
                "subject": "B",
            },
            {
                "clause": "WHERE",
                "comparator": ["g1", "g2", "g3"],
                "expressionType": "SIMPLE",
                "filterOptionName": (
                    "b3f17391546e130560efd1e841742bc5f154d09a7d534b8c0ec33fc1c8a146cd"
                ),
                "isExtra": True,
                "operator": "in",
                "subject": "a",
            },
            {
                "clause": "WHERE",
                "comparator": ["c1", "c2", "c3"],
                "expressionType": "SIMPLE",
                "filterOptionName": (
                    "41ef70f6edada46006253189b27778088da2cf27ccc69f703634493d7396708a"
                ),
                "isExtra": True,
                "operator": "==",
                "subject": "B",
            },
        ],
        "applied_time_extras": {},
    }
    merge_extra_filters(form_data)
    assert form_data == expected


def test_merge_extra_filters_when_applied_time_extras_predefined():
    form_data = {"applied_time_extras": {"__time_range": "Last week"}}
    merge_extra_filters(form_data)

    assert form_data == {
        "applied_time_extras": {"__time_range": "Last week"},
        "adhoc_filters": [],
    }


def test_merge_extra_form_data_updates_temporal_range_subject():
    """
    Test that when extra_form_data contains granularity_sqla, it should update
    the subject of any TEMPORAL_RANGE adhoc filter to use the new time column.
    """
    form_data = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "No filter",
                "expressionType": "SIMPLE",
                "operator": "TEMPORAL_RANGE",
                "subject": "created_at",
            }
        ],
        "extra_form_data": {
            "granularity_sqla": "event_date",
            "time_range": "Last week",
        },
    }
    merge_extra_form_data(form_data)

    assert form_data["adhoc_filters"][0]["subject"] == "event_date"
    assert form_data["time_range"] == "Last week"
    assert form_data["granularity"] == "event_date"
    assert "extra_form_data" not in form_data


def test_time_column_filter_with_multiple_temporal_range_filters():
    """
    Test that Time Column native filter updates ALL TEMPORAL_RANGE filters
    in the adhoc_filters list, but leaves non-TEMPORAL_RANGE filters unchanged.
    """
    form_data = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "Last week",
                "expressionType": "SIMPLE",
                "operator": "TEMPORAL_RANGE",
                "subject": "default_time_col",
            },
            {
                "clause": "WHERE",
                "comparator": "foo",
                "expressionType": "SIMPLE",
                "operator": "==",
                "subject": "some_column",
            },
            {
                "clause": "WHERE",
                "comparator": "Last month",
                "expressionType": "SIMPLE",
                "operator": "TEMPORAL_RANGE",
                "subject": "another_time_col",
            },
        ],
        "extra_form_data": {
            "granularity_sqla": "selected_time_col",
        },
    }
    merge_extra_form_data(form_data)

    assert form_data["adhoc_filters"][0]["subject"] == "selected_time_col"
    assert form_data["adhoc_filters"][2]["subject"] == "selected_time_col"
    assert form_data["adhoc_filters"][1]["subject"] == "some_column"
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_skips_sql_expression_filters():
    """
    Test that SQL expression type filters are not modified when granularity_sqla
    is provided. Only SIMPLE expression type filters should have their subject updated.
    """
    form_data = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "expressionType": "SQL",
                "operator": "TEMPORAL_RANGE",
                "sqlExpression": "created_at > '2020-01-01'",
            },
            {
                "clause": "WHERE",
                "comparator": "Last week",
                "expressionType": "SIMPLE",
                "operator": "TEMPORAL_RANGE",
                "subject": "created_at",
            },
        ],
        "extra_form_data": {
            "granularity_sqla": "event_date",
        },
    }
    merge_extra_form_data(form_data)

    assert "subject" not in form_data["adhoc_filters"][0]
    assert form_data["adhoc_filters"][1]["subject"] == "event_date"
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_time_range_without_granularity_sqla():
    """
    Test that when form_data has time_range but no granularity_sqla,
    the TEMPORAL_RANGE filter comparator is updated to match time_range.
    """
    form_data = {
        "time_range": "Last month",
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "No filter",
                "expressionType": "SIMPLE",
                "operator": "TEMPORAL_RANGE",
                "subject": "created_at",
            }
        ],
        "extra_form_data": {},
    }
    merge_extra_form_data(form_data)

    assert form_data["adhoc_filters"][0]["comparator"] == "Last month"
    assert form_data["adhoc_filters"][0]["subject"] == "created_at"
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_no_subject_update_when_granularity_override_none():
    """
    Test that when granularity_sqla_override is None, the TEMPORAL_RANGE filter
    subject should NOT be updated, even if expressionType is SIMPLE.
    """
    original_subject = "original_time_col"
    form_data = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "Last week",
                "expressionType": "SIMPLE",
                "operator": "TEMPORAL_RANGE",
                "subject": original_subject,
            }
        ],
        "extra_form_data": {},
    }
    merge_extra_form_data(form_data)

    assert form_data["adhoc_filters"][0]["subject"] == original_subject
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_does_not_update_comparator_when_time_range_is_falsy():
    """
    Test that when time_range is falsy (None, empty string, or False),
    the TEMPORAL_RANGE filter comparator should NOT be updated.
    """
    original_comparator = "Original time range"
    form_data = {
        "time_range": None,
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": original_comparator,
                "expressionType": "SIMPLE",
                "operator": "TEMPORAL_RANGE",
                "subject": "created_at",
            }
        ],
        "extra_form_data": {},
    }
    merge_extra_form_data(form_data)

    assert form_data["adhoc_filters"][0]["comparator"] == original_comparator
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_no_comparator_update_when_time_range_empty():
    """
    Test that when time_range is an empty string (falsy), the TEMPORAL_RANGE
    filter comparator should NOT be updated.
    """
    original_comparator = "Original time range"
    form_data = {
        "time_range": "",
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": original_comparator,
                "expressionType": "SIMPLE",
                "operator": "TEMPORAL_RANGE",
                "subject": "created_at",
            }
        ],
        "extra_form_data": {},
    }
    merge_extra_form_data(form_data)

    assert form_data["adhoc_filters"][0]["comparator"] == original_comparator
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_does_not_update_comparator_when_has_granularity_sqla():
    """
    Test that when form_data has granularity_sqla (truthy), the TEMPORAL_RANGE
    filter comparator should NOT be updated, even if time_range exists.

    When granularity_sqla is present in form_data, it indicates a legacy chart
    where granularity_sqla and time_range are separate form_data attributes.
    """
    original_comparator = "Original time range"
    form_data = {
        "time_range": "Last month",
        "granularity_sqla": "event_date",
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": original_comparator,
                "expressionType": "SIMPLE",
                "operator": "TEMPORAL_RANGE",
                "subject": "created_at",
            }
        ],
        "extra_form_data": {},
    }
    merge_extra_form_data(form_data)

    assert form_data["adhoc_filters"][0]["comparator"] == original_comparator
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_removes_extra_form_data():
    """
    Test that merge_extra_form_data removes extra_form_data from form_data
    after processing (it calls form_data.pop("extra_form_data", {})).
    """
    form_data = {
        "adhoc_filters": [],
        "extra_form_data": {
            "granularity_sqla": "event_date",
            "time_range": "Last week",
        },
    }
    merge_extra_form_data(form_data)

    assert "extra_form_data" not in form_data
    assert form_data["granularity"] == "event_date"
    assert form_data["time_range"] == "Last week"


def test_merge_extra_form_data_creates_temporal_filter_when_none_exists():
    """
    Test that when granularity_sqla_override and time_range are provided
    but no TEMPORAL_RANGE filter exists, a new temporal filter is created.
    """
    form_data = {
        "time_range": "2022-01-22 : 2025-01-22",
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "foo",
                "expressionType": "SIMPLE",
                "operator": "==",
                "subject": "some_column",
            }
        ],
        "extra_form_data": {
            "granularity_sqla": "updated_at",
        },
    }
    merge_extra_form_data(form_data)

    temporal_filters = [
        f
        for f in form_data["adhoc_filters"]
        if f.get("operator") == FilterOperator.TEMPORAL_RANGE
    ]
    assert len(temporal_filters) == 1
    assert temporal_filters[0]["subject"] == "updated_at"
    assert temporal_filters[0]["comparator"] == "2022-01-22 : 2025-01-22"
    assert temporal_filters[0]["expressionType"] == "SIMPLE"
    assert temporal_filters[0]["clause"] == "WHERE"
    assert temporal_filters[0]["isExtra"] is True
    assert "filterOptionName" in temporal_filters[0]
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_creates_temporal_filter_with_empty_adhoc_filters():
    """
    Test that a temporal filter is created when adhoc_filters is empty
    and granularity_sqla_override and time_range are provided.
    """
    form_data = {
        "time_range": "Last month",
        "adhoc_filters": [],
        "extra_form_data": {
            "granularity_sqla": "created_at",
        },
    }
    merge_extra_form_data(form_data)

    assert len(form_data["adhoc_filters"]) == 1
    assert form_data["adhoc_filters"][0]["operator"] == FilterOperator.TEMPORAL_RANGE
    assert form_data["adhoc_filters"][0]["subject"] == "created_at"
    assert form_data["adhoc_filters"][0]["comparator"] == "Last month"
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_creates_temporal_filter_with_missing_adhoc_filters():
    """
    Test that a temporal filter is created when adhoc_filters key doesn't exist
    and granularity_sqla_override and time_range are provided.
    """
    form_data = {
        "time_range": "2024-01-01 : 2024-03-01",
        "extra_form_data": {
            "granularity_sqla": "event_date",
        },
    }
    merge_extra_form_data(form_data)

    assert "adhoc_filters" in form_data
    assert len(form_data["adhoc_filters"]) == 1
    assert form_data["adhoc_filters"][0]["operator"] == FilterOperator.TEMPORAL_RANGE
    assert form_data["adhoc_filters"][0]["subject"] == "event_date"
    assert form_data["adhoc_filters"][0]["comparator"] == "2024-01-01 : 2024-03-01"
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_does_not_create_filter_when_granularity_missing():
    """
    Test that no temporal filter is created when granularity_sqla_override
    is missing, even if time_range is provided.
    """
    form_data = {
        "time_range": "Last week",
        "adhoc_filters": [],
        "extra_form_data": {},
    }
    original_filters_count = len(form_data["adhoc_filters"])
    merge_extra_form_data(form_data)

    assert len(form_data["adhoc_filters"]) == original_filters_count
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_does_not_create_filter_when_time_range_missing():
    """
    Test that no temporal filter is created when time_range is missing,
    even if granularity_sqla_override is provided.
    """
    form_data = {
        "adhoc_filters": [],
        "extra_form_data": {
            "granularity_sqla": "updated_at",
        },
    }
    original_filters_count = len(form_data["adhoc_filters"])
    merge_extra_form_data(form_data)

    assert len(form_data["adhoc_filters"]) == original_filters_count
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_does_not_create_filter_when_time_range_none():
    """
    Test that no temporal filter is created when time_range is None,
    even if granularity_sqla_override is provided.
    """
    form_data = {
        "time_range": None,
        "adhoc_filters": [],
        "extra_form_data": {
            "granularity_sqla": "created_at",
        },
    }
    original_filters_count = len(form_data["adhoc_filters"])
    merge_extra_form_data(form_data)

    assert len(form_data["adhoc_filters"]) == original_filters_count
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_does_not_create_filter_when_granularity_none():
    """
    Test that no temporal filter is created when granularity_sqla_override
    is None, even if time_range is provided.
    """
    form_data = {
        "time_range": "Last month",
        "adhoc_filters": [],
        "extra_form_data": {
            "granularity_sqla": None,
        },
    }
    original_filters_count = len(form_data["adhoc_filters"])
    merge_extra_form_data(form_data)

    assert len(form_data["adhoc_filters"]) == original_filters_count
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_creates_filter_with_different_temporal_columns():
    """
    Test creating temporal filters for different temporal columns
    (event_date, created_at, updated_at) to ensure the fix works
    across multiple column types.
    """
    temporal_columns = ["event_date", "created_at", "updated_at"]
    time_range = "2022-01-22 : 2025-01-22"

    for column in temporal_columns:
        form_data = {
            "time_range": time_range,
            "adhoc_filters": [],
            "extra_form_data": {
                "granularity_sqla": column,
            },
        }
        merge_extra_form_data(form_data)

        assert len(form_data["adhoc_filters"]) == 1
        assert form_data["adhoc_filters"][0]["subject"] == column
        assert form_data["adhoc_filters"][0]["comparator"] == time_range
        assert (
            form_data["adhoc_filters"][0]["operator"] == FilterOperator.TEMPORAL_RANGE
        )


def test_merge_extra_form_data_does_not_create_duplicate_when_filter_exists():
    """
    Test that when a TEMPORAL_RANGE filter already exists, a new one
    is NOT created. Instead, the existing filter is updated.
    """
    form_data = {
        "time_range": "Last week",
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "No filter",
                "expressionType": "SIMPLE",
                "operator": FilterOperator.TEMPORAL_RANGE,
                "subject": "original_column",
            }
        ],
        "extra_form_data": {
            "granularity_sqla": "new_column",
        },
    }
    merge_extra_form_data(form_data)

    temporal_filters = [
        f
        for f in form_data["adhoc_filters"]
        if f.get("operator") == FilterOperator.TEMPORAL_RANGE
    ]
    assert len(temporal_filters) == 1
    assert temporal_filters[0]["subject"] == "new_column"
    assert temporal_filters[0]["comparator"] == "Last week"
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_date_format_with_timestamp_column():
    """
    Test that date format time_range (YYYY-MM-DD) works correctly
    when applied to a timestamp column.
    """
    form_data = {
        "time_range": "2022-01-22 : 2025-01-22",
        "adhoc_filters": [],
        "extra_form_data": {
            "granularity_sqla": "created_at",
        },
    }
    merge_extra_form_data(form_data)

    assert len(form_data["adhoc_filters"]) == 1
    temporal_filter = form_data["adhoc_filters"][0]
    assert temporal_filter["operator"] == FilterOperator.TEMPORAL_RANGE
    assert temporal_filter["subject"] == "created_at"
    assert temporal_filter["comparator"] == "2022-01-22 : 2025-01-22"
    assert temporal_filter["expressionType"] == "SIMPLE"
    assert "extra_form_data" not in form_data


def test_merge_extra_form_data_timestamp_format_with_date_column():
    """
    Test that timestamp format time_range (YYYY-MM-DDTHH:MM:SS) works correctly
    when applied to a date column.
    """
    form_data = {
        "time_range": "2022-01-22T00:00:00 : 2025-01-22T23:59:59",
        "adhoc_filters": [],
        "extra_form_data": {
            "granularity_sqla": "event_date",
        },
    }
    merge_extra_form_data(form_data)

    assert len(form_data["adhoc_filters"]) == 1
    temporal_filter = form_data["adhoc_filters"][0]
    assert temporal_filter["operator"] == FilterOperator.TEMPORAL_RANGE
    assert temporal_filter["subject"] == "event_date"
    assert temporal_filter["comparator"] == "2022-01-22T00:00:00 : 2025-01-22T23:59:59"
    assert temporal_filter["expressionType"] == "SIMPLE"
    assert "extra_form_data" not in form_data


def test_merge_request_params_when_url_params_undefined():
    form_data = {"since": "2000", "until": "now"}
    url_params = {"form_data": form_data, "dashboard_ids": "(1,2,3,4,5)"}
    merge_request_params(form_data, url_params)
    assert "url_params" in form_data.keys()
    assert "dashboard_ids" in form_data["url_params"]
    assert "form_data" not in form_data.keys()


def test_merge_request_params_when_url_params_predefined():
    form_data = {
        "since": "2000",
        "until": "now",
        "url_params": {"abc": "123", "dashboard_ids": "(1,2,3)"},
    }
    url_params = {"form_data": form_data, "dashboard_ids": "(1,2,3,4,5)"}
    merge_request_params(form_data, url_params)
    assert "url_params" in form_data.keys()
    assert "abc" in form_data["url_params"]
    assert url_params["dashboard_ids"] == form_data["url_params"]["dashboard_ids"]


def test_parse_js_uri_path_items_eval_undefined():
    assert parse_js_uri_path_item("undefined", eval_undefined=True) is None
    assert parse_js_uri_path_item("null", eval_undefined=True) is None
    assert "undefined" == parse_js_uri_path_item("undefined")
    assert "null" == parse_js_uri_path_item("null")


def test_parse_js_uri_path_items_unquote():
    assert "slashed/name" == parse_js_uri_path_item("slashed%2fname")
    assert "slashed%2fname" == parse_js_uri_path_item("slashed%2fname", unquote=False)


def test_parse_js_uri_path_items_item_optional():
    assert parse_js_uri_path_item(None) is None
    assert parse_js_uri_path_item("item") is not None


def test_get_stacktrace():
    current_app.config["SHOW_STACKTRACE"] = True
    try:
        raise Exception("NONONO!")
    except Exception:
        stacktrace = get_stacktrace()
        assert "NONONO" in stacktrace

    current_app.config["SHOW_STACKTRACE"] = False
    try:
        raise Exception("NONONO!")
    except Exception:
        stacktrace = get_stacktrace()
        assert stacktrace is None


def test_sanitize_svg_content_safe():
    """Test that safe SVG content is preserved."""
    safe_svg = '<svg><rect width="10" height="10"/></svg>'
    result = sanitize_svg_content(safe_svg)
    assert "svg" in result
    assert "rect" in result


def test_sanitize_svg_content_removes_scripts():
    """Test that dangerous script content is removed."""
    malicious_svg = '<svg><script>alert("xss")</script><rect/></svg>'
    result = sanitize_svg_content(malicious_svg)
    assert "script" not in result.lower()
    assert "alert" not in result


def test_sanitize_svg_content_removes_script_with_attributes_on_closer():
    """A closing </script foo> tag is still a valid closer to browsers."""
    malicious_svg = "<svg><script>fetch('/api/v1/me/')</script foo></svg>"
    result = sanitize_svg_content(malicious_svg)
    assert "script" not in result.lower()
    assert "fetch" not in result


def test_sanitize_svg_content_removes_unterminated_script():
    """An unterminated <script> opener with no closing tag is still stripped."""
    malicious_svg = "<svg><script>alert('xss')"
    result = sanitize_svg_content(malicious_svg)
    assert "script" not in result.lower()
    assert "alert" not in result


def test_sanitize_url_relative():
    """Test that relative URLs are allowed."""
    assert sanitize_url("/static/spinner.gif") == "/static/spinner.gif"


def test_sanitize_url_safe_absolute():
    """Test that safe absolute URLs are allowed."""
    assert (
        sanitize_url("https://example.com/spinner.gif")
        == "https://example.com/spinner.gif"
    )
    assert (
        sanitize_url("http://localhost/spinner.png") == "http://localhost/spinner.png"
    )


def test_sanitize_url_blocks_dangerous():
    """Test that dangerous URL schemes are blocked."""
    assert sanitize_url("javascript:alert('xss')") == ""
    assert sanitize_url("data:text/html,<script>alert(1)</script>") == ""


def test_markdown_basic() -> None:
    result = markdown("**bold**")

    assert "<strong>bold</strong>" in result


def test_markdown_allows_target_blank_on_links() -> None:
    raw = '<a href="https://example.com" target="_blank">Click here</a>'
    result = markdown(raw)

    assert 'href="https://example.com"' in result
    assert 'target="_blank"' in result
    assert 'rel="noopener noreferrer"' in result


def test_markdown_replaces_custom_rel_with_safe_rel() -> None:
    raw = '<a href="https://example.com" rel="external">Click</a>'
    result = markdown(raw)

    assert 'href="https://example.com"' in result
    assert ">Click</a>" in result
    assert 'rel="noopener noreferrer"' in result
    assert 'rel="external"' not in result


def test_markdown_sanitizes_dangerous_content() -> None:
    raw = '<div><script>alert("xss")</script>Content</div>'
    result = markdown(raw)

    assert "<script>" not in result
    assert "alert" not in result


def test_markdown_with_markup_wrap() -> None:
    result = markdown("**bold**", markup_wrap=True)
    from markupsafe import Markup

    assert isinstance(result, Markup)
    assert "<strong>bold</strong>" in str(result)


def test_send_email_smtp_strips_crlf_from_subject() -> None:
    """
    CR/LF characters are stripped from the email subject so the value cannot
    be used to inject additional email headers (header folding/splitting).
    """
    from email.mime.multipart import MIMEMultipart

    from superset.utils.core import send_email_smtp

    captured: dict[str, MIMEMultipart] = {}

    def capture_mutator(msg: MIMEMultipart, **kwargs: Any) -> MIMEMultipart:
        captured["msg"] = msg
        return msg

    config = {
        "SMTP_MAIL_FROM": "from@example.com",
        "EMAIL_HEADER_MUTATOR": capture_mutator,
        "SMTP_HOST": "localhost",
        "SMTP_PORT": 25,
        "SMTP_USER": "",
        "SMTP_PASSWORD": "",
        "SMTP_STARTTLS": False,
        "SMTP_SSL": False,
        "SMTP_SSL_SERVER_AUTH": False,
    }

    send_email_smtp(
        to="to@example.com",
        subject="Hello\r\nBcc: attacker@example.com",
        html_content="<b>body</b>",
        config=config,
        dryrun=True,
    )

    subject = captured["msg"]["Subject"]
    assert "\r" not in subject
    assert "\n" not in subject
    assert subject == "Hello Bcc: attacker@example.com"


@pytest.mark.parametrize(
    "token",
    [
        "abc123",
        "A_b-C_9",
        "x" * 128,
    ],
)
def test_sanitize_cookie_token_accepts_valid(token: str) -> None:
    assert sanitize_cookie_token(token) == token


@pytest.mark.parametrize(
    "token",
    [
        None,
        "",
        "x" * 129,
        "has space",
        "semi;colon",
        "new\nline",
        "equals=sign",
        "comma,value",
        "unicode✓",
    ],
)
def test_sanitize_cookie_token_rejects_invalid(token: Optional[str]) -> None:
    assert sanitize_cookie_token(token) is None


def test_extract_dataframe_dtypes_with_duplicate_columns() -> None:
    """extract_dataframe_dtypes should not crash on duplicate column names."""
    df = pd.DataFrame([[1, 2, 3]], columns=["a", "b", "a"])
    result = extract_dataframe_dtypes(df)
    assert len(result) == 3


def _time_scope_dataset() -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(
        columns=[
            SimpleNamespace(column_name=name, is_dttm=True)
            for name in ("ds", "created_at", "updated_at")
        ],
        main_dttm_col="ds",
        always_filter_main_dttm=False,
    )


def _temporal_adhoc_filter(subject: str, comparator: str) -> dict[str, Any]:
    return {
        "clause": "WHERE",
        "expressionType": "SIMPLE",
        "operator": "TEMPORAL_RANGE",
        "subject": subject,
        "comparator": comparator,
    }


def test_merge_extra_form_data_applies_the_range_to_the_time_columns() -> None:
    """With the datasource known, other datetime filters keep their own ranges."""
    form_data: dict[str, Any] = {
        "x_axis": "ds",
        "adhoc_filters": [
            _temporal_adhoc_filter("ds", "No filter"),
            _temporal_adhoc_filter("created_at", "2000-01-01 : 2001-01-01"),
        ],
        "extra_form_data": {"time_range": "Last week"},
    }
    merge_extra_form_data(form_data, _time_scope_dataset())
    assert [flt["comparator"] for flt in form_data["adhoc_filters"]] == [
        "Last week",
        "2000-01-01 : 2001-01-01",
    ]


def test_merge_extra_form_data_without_a_datasource_applies_the_range_everywhere() -> (
    None
):
    """Without the datasource the chart's time columns are unknown, as before."""
    form_data: dict[str, Any] = {
        "x_axis": "ds",
        "adhoc_filters": [
            _temporal_adhoc_filter("ds", "No filter"),
            _temporal_adhoc_filter("created_at", "2000-01-01 : 2001-01-01"),
        ],
        "extra_form_data": {"time_range": "Last week"},
    }
    merge_extra_form_data(form_data)
    assert [flt["comparator"] for flt in form_data["adhoc_filters"]] == [
        "Last week",
        "Last week",
    ]


def test_time_column_override_re_subjects_only_the_time_filters() -> None:
    """A Time Column override moves the chart's time filter, not other ranges."""
    form_data: dict[str, Any] = {
        "x_axis": "ds",
        "adhoc_filters": [
            _temporal_adhoc_filter("ds", "No filter"),
            _temporal_adhoc_filter("updated_at", "2000-01-01 : 2001-01-01"),
        ],
        "extra_form_data": {
            "granularity_sqla": "created_at",
            "time_range": "Last week",
        },
    }
    merge_extra_form_data(form_data, _time_scope_dataset())
    assert [
        (flt["subject"], flt["comparator"]) for flt in form_data["adhoc_filters"]
    ] == [("created_at", "Last week"), ("updated_at", "2000-01-01 : 2001-01-01")]


def test_time_column_override_re_subjects_the_chart_time_filter() -> None:
    """Without a scope column filter, the override takes the first time filter."""
    form_data: dict[str, Any] = {
        "viz_type": "table",
        "adhoc_filters": [
            _temporal_adhoc_filter("updated_at", "2000-01-01 : 2001-01-01")
        ],
        "extra_form_data": {
            "granularity_sqla": "created_at",
            "time_range": "Last week",
        },
    }
    merge_extra_form_data(form_data, _time_scope_dataset())
    assert [
        (flt["subject"], flt["comparator"]) for flt in form_data["adhoc_filters"]
    ] == [("created_at", "Last week")]


@pytest.mark.parametrize(
    "data, expected_types, expected_reads",
    [
        (
            {"a": [None], "b": [None], "c": [None]},
            [
                GenericDataType.NUMERIC,
                GenericDataType.STRING,
                GenericDataType.NUMERIC,
            ],
            1,
        ),
        (
            {"a": [], "b": [], "c": []},
            [
                GenericDataType.NUMERIC,
                GenericDataType.STRING,
                GenericDataType.NUMERIC,
            ],
            1,
        ),
        (
            {"a": [1], "b": ["x"], "c": [2]},
            [
                GenericDataType.NUMERIC,
                GenericDataType.STRING,
                GenericDataType.NUMERIC,
            ],
            0,
        ),
    ],
    ids=["all-null-columns", "no-rows", "no-null-columns"],
)
def test_extract_dataframe_dtypes_columns_types_reads(
    data: dict[str, list[Any]],
    expected_types: list[GenericDataType],
    expected_reads: int,
) -> None:
    """``columns_types`` is read at most once, and only when a column needs it."""

    class Datasource:
        columns: list[Any] = []
        metrics: list[Any] = []
        reads = 0

        @property
        def columns_types(self) -> dict[str, str]:
            self.reads += 1
            return {"a": "INTEGER", "b": "VARCHAR", "c": "INTEGER"}

    datasource = Datasource()
    result = extract_dataframe_dtypes(
        pd.DataFrame(data),
        datasource,  # type: ignore[arg-type]
    )

    assert result == expected_types
    assert datasource.reads == expected_reads


def _display_labels_datasource(
    columns: list[Any], metrics: list[Any] | None = None
) -> MagicMock:
    datasource = MagicMock()
    datasource.columns = columns
    datasource.metrics = metrics or []
    return datasource


def test_extract_display_labels_accepts_dict_column_metadata() -> None:
    """Dict-shaped column metadata resolves to its verbose name without raising."""
    datasource = _display_labels_datasource(
        [
            {"column_name": "revenue", "verbose_name": "Revenue"},
            {"column_name": "region", "is_dttm": False},
            {"is_dttm": False},
        ]
    )
    assert extract_display_labels(
        {"revenue": ["revenue"], "region": ["region"]},
        ["revenue", "region"],
        datasource,
    ) == ["Revenue", "region"]


def test_extract_display_labels_uses_orm_column_verbose_name() -> None:
    """ORM-style columns resolve to verbose_name, falling back to column_name."""
    datasource = _display_labels_datasource(
        [
            MagicMock(column_name="revenue", verbose_name="Revenue"),
            MagicMock(column_name="region", verbose_name=None),
        ]
    )
    assert extract_display_labels({}, ["revenue", "region", "other"], datasource) == [
        "Revenue",
        "region",
        "other",
    ]


def test_extract_display_labels_does_not_leak_alias_onto_raw_column() -> None:
    """An adhoc alias of a column does not relabel the raw column itself."""
    datasource = _display_labels_datasource(
        [MagicMock(column_name="revenue", verbose_name="Revenue")]
    )
    label_map = {"revenue": ["revenue"], "Revenue copy": ["revenue"]}
    assert extract_display_labels(
        label_map, ["revenue", "Revenue copy"], datasource
    ) == ["Revenue", "Revenue copy"]


def test_extract_display_labels_handles_missing_label_map() -> None:
    """A payload without a label map still yields one label per column."""
    assert extract_display_labels({}, ["a", "b"]) == ["a", "b"]
    assert extract_display_labels({}, []) == []


def test_extract_display_labels_uses_saved_metric_verbose_name() -> None:
    """Saved metrics resolve to their verbose name, as dicts or objects."""
    datasource = _display_labels_datasource(
        [],
        [
            {"metric_name": "sum__num", "verbose_name": "Yearly Total"},
            MagicMock(metric_name="count", verbose_name="Row Count"),
        ],
    )
    assert extract_display_labels(
        {"sum__num": ["sum__num"], "count": ["count"]},
        ["sum__num", "count"],
        datasource,
    ) == ["Yearly Total", "Row Count"]


def test_pessimistic_connection_handling_replaces_dropped_connection(
    tmp_path: Path,
) -> None:
    """A pooled connection the database has dropped is replaced on checkout."""
    engine = create_engine(f"sqlite:///{tmp_path / 'metadata.db'}")
    pessimistic_connection_handling(engine)

    with engine.connect() as connection:
        dropped = connection.connection.driver_connection

    # like a real dropped connection, it only fails once a statement is sent
    @event.listens_for(engine, "do_execute")
    def fail_on_dropped_connection(cursor: sqlite3.Cursor, *args: Any) -> None:
        if cursor.connection is dropped:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")

    with engine.connect() as connection:
        assert connection.connection.driver_connection is not dropped
        assert not connection.in_transaction()
        assert connection.scalar(text("SELECT 1")) == 1

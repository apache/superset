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
"""Exported times name their UTC offset, and chart data names its time zone."""

from datetime import datetime
from io import BytesIO
from typing import Any
from unittest import mock

import pandas as pd
import pytest

from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.db_query_status import QueryStatus
from superset.common.query_actions import _materialize_full_payload
from superset.common.query_context import QueryContext
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable
from superset.extensions import feature_flag_manager
from superset.utils.temporal_semantics import FEATURE_FLAG
from tests.unit_tests.common.test_samples_timezone import _frame, _table, ALL

NEW_YORK = "America/New_York"
# Clocks go back at 06:00 UTC, so both instants are 01:30.
REPEATED = [datetime(2026, 11, 1, 5, 30), datetime(2026, 11, 1, 6, 30)]


@pytest.fixture(params=[True])
def _flag(request: Any) -> Any:
    real = feature_flag_manager.is_feature_enabled
    with mock.patch.object(
        feature_flag_manager,
        "is_feature_enabled",
        lambda name: request.param if name == FEATURE_FLAG else real(name),
    ):
        yield


def _payload(
    table: SqlaTable,
    query: QueryObject,
    df: pd.DataFrame,
    result_format: ChartDataResultFormat = ChartDataResultFormat.CSV,
    result_type: ChartDataResultType = ChartDataResultType.FULL,
) -> dict[str, Any]:
    context = QueryContext(
        datasource=table,
        queries=[query],
        slice_=None,
        form_data={},
        result_type=result_type,
        result_format=result_format,
        cache_values={},
    )
    with (
        mock.patch.object(QueryContext, "get_data", lambda _self, frame, _types: frame),
        mock.patch("superset.common.query_actions._detect_currency", return_value=None),
    ):
        return _materialize_full_payload(
            context,
            query,
            {
                "df": df,
                "status": QueryStatus.SUCCESS,
                "applied_filter_columns": [],
                "rejected_filter_columns": [],
            },
        )


def _rows(table: SqlaTable) -> tuple[QueryObject, pd.DataFrame]:
    query = QueryObject(datasource=table, columns=ALL, metrics=[], is_timeseries=False)
    return query, table.normalize_df(_frame(), query)


@pytest.mark.usefixtures("_flag")
@pytest.mark.parametrize("result_format", sorted(ChartDataResultFormat.table_like()))
def test_every_time_in_a_file_has_its_offset(
    result_format: ChartDataResultFormat,
) -> None:
    table = _table(NEW_YORK)
    data = _payload(table, *_rows(table), result_format)["data"].iloc[0]
    assert data[["ts", "tz", "ep", "ms"]].tolist() == ["2026-02-26 19:00:00-05:00"] * 4
    # A date is in no time zone.
    assert data["d"] == pd.Timestamp("2026-02-27")


@pytest.mark.usefixtures("_flag", "app_context")
@pytest.mark.parametrize("result_format", sorted(ChartDataResultFormat.table_like()))
def test_a_written_file_keeps_the_offset(result_format: ChartDataResultFormat) -> None:
    table = _table(NEW_YORK)
    query, df = _rows(table)
    context = QueryContext(
        datasource=table,
        queries=[query],
        slice_=None,
        form_data={"viz_type": "table"},
        result_type=ChartDataResultType.FULL,
        result_format=result_format,
        cache_values={},
    )
    payload = {
        "df": df,
        "status": QueryStatus.SUCCESS,
        "applied_filter_columns": [],
        "rejected_filter_columns": [],
    }
    with mock.patch.object(SqlaTable, "data", {"verbose_map": {}}):
        content = _materialize_full_payload(context, query, payload)["data"]
    read = pd.read_csv if result_format == "csv" else pd.read_excel
    row = read(BytesIO(content)).iloc[0]
    assert row[["ts", "tz", "ep", "ms"]].tolist() == ["2026-02-26 19:00:00-05:00"] * 4
    assert str(row["d"]).startswith("2026-02-27")


@pytest.mark.usefixtures("_flag")
@pytest.mark.parametrize(
    "result_type", [ChartDataResultType.FULL, ChartDataResultType.RESULTS]
)
def test_chart_data_names_the_zone_of_each_time_column(
    result_type: ChartDataResultType,
) -> None:
    table = _table(NEW_YORK)
    payload = _payload(table, *_rows(table), ChartDataResultFormat.JSON, result_type)
    zones = payload["column_timezones"]
    assert zones == dict.fromkeys(["ts", "tz", "ep", "ms"], NEW_YORK)
    assert payload["data"]["ts"].tolist() == [pd.Timestamp("2026-02-26 19:00")]


@pytest.mark.usefixtures("_flag")
@pytest.mark.parametrize(
    ("grain", "expected"), [("P1D", ["ts"]), ("PT1H", None), (None, None)]
)
def test_chart_data_names_the_buckets_longer_than_an_hour(
    grain: str | None, expected: list[str] | None
) -> None:
    """Their start is the first of the two times that a clock repeats."""
    table = _table(NEW_YORK)
    df, query = _rows(table)
    query.granularity, query.extras = "ts", {"time_grain_sqla": grain}
    payload = _payload(table, df, query, ChartDataResultFormat.JSON)
    assert payload.get("long_bucket_columns") == expected


@pytest.mark.parametrize(
    "_flag,zone", [(False, NEW_YORK), (True, None)], indirect=["_flag"]
)
@pytest.mark.parametrize("result_format", ChartDataResultFormat)
def test_nothing_changes_without_a_zone_or_with_the_flag_off(
    _flag: None, zone: str | None, result_format: ChartDataResultFormat
) -> None:
    table = _table(zone)
    payload = _payload(table, *_rows(table), result_format)
    assert "column_timezones" not in payload
    assert payload["data"]["ts"].map(type).tolist() == [pd.Timestamp]


@pytest.mark.usefixtures("_flag")
def test_a_repeated_hour_in_rows_has_both_offsets() -> None:
    table = _table(NEW_YORK)
    query = QueryObject(datasource=table, columns=["ts"], metrics=[])
    data = _payload(table, query, pd.DataFrame({"ts": REPEATED}))["data"]
    assert data["ts"].tolist() == [
        "2026-11-01 01:30:00-04:00",
        "2026-11-01 01:30:00-05:00",
    ]


@pytest.mark.usefixtures("_flag")
@pytest.mark.parametrize(
    "zone,label,grain,expected",
    [
        (NEW_YORK, "2026-03-08", "P1D", "2026-03-08 00:00:00-05:00"),
        (NEW_YORK, "2026-03-09", "P1D", "2026-03-09 00:00:00-04:00"),
        # This day starts at 01:00, and the next one has midnight twice.
        ("America/Santiago", "2026-09-06", "P1D", "2026-09-06 00:00:00-04:00"),
        ("America/Havana", "2026-11-01", "P1D", "2026-11-01 00:00:00-04:00"),
        # A wall clock time alone does not tell which of the two it is.
        (NEW_YORK, "2026-11-01 01:00", "PT1H", "2026-11-01 01:00:00"),
        (NEW_YORK, "2026-11-01 01:00", None, "2026-11-01 01:00:00"),
    ],
)
@pytest.mark.parametrize("axis", ["__timestamp", "ts"])
def test_buckets_have_the_offset_of_their_start(
    zone: str, label: str, grain: str | None, expected: str, axis: str
) -> None:
    table = _table(zone)
    query = QueryObject(
        datasource=table,
        columns=[],
        granularity="ts",
        metrics=[],
        extras={"time_grain_sqla": grain} if grain else {},
    )
    df = pd.DataFrame({axis: [pd.Timestamp(label)]})
    assert _payload(table, query, df)["data"][axis].tolist() == [expected]


@pytest.mark.usefixtures("_flag")
def test_a_request_cannot_choose_the_time_zone() -> None:
    """An embedding page can send any request, but the zone is that of the dataset."""
    table = _table(NEW_YORK)
    options = {"rule": "1h", "method": "asfreq", "zone": "Asia/Tokyo"}
    query = QueryObject(
        datasource=table,
        columns=["ts"],
        granularity="ts",
        metrics=[],
        extras={"timezone": "Asia/Tokyo"},
        post_processing=[{"operation": "resample", "options": options}],
    )
    df = pd.DataFrame({"ts": [pd.Timestamp("2026-12-04 19:31")]})
    shown = table.normalize_df(df, query)
    assert shown["ts"].tolist() == [pd.Timestamp("2026-12-04 14:31")]
    assert _payload(table, query, shown)["column_timezones"] == {"ts": NEW_YORK}

    index = pd.to_datetime(["2026-03-08 01:00", "2026-03-08 03:00"])
    assert len(query.exec_post_processing(pd.DataFrame({"n": 1}, index=index))) == 2

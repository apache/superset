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
"""Exports show the same local time as the chart."""

import csv
import datetime as dt
import io
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from superset.commands.chart.data.streaming_export_command import (
    StreamingCSVExportCommand,
)
from superset.connectors.sqla.models import SqlaTable
from superset.exceptions import QueryObjectValidationError
from superset.models.helpers import ExploreMixin
from superset.semantic_layers.models import SemanticView
from superset.utils.csv import _localize_value, build_export_timezone_plan
from superset.utils.temporal_semantics import resolve_temporal_semantics

KOLKATA = ZoneInfo("Asia/Kolkata")
MIDNIGHT_UTC = dt.datetime(2024, 1, 1)
MIDNIGHT_IN_KOLKATA = "2024-01-01 05:30:00+05:30"


def _datasource(
    zone: str | None = "Asia/Kolkata", fmt: str | None = None, date_only: bool = False
) -> Any:
    """A datasource with one temporal column ``ts`` and one number ``n``."""
    datasource = MagicMock(offset=0, enforce_numerical_metrics=False)
    datasource.__class__ = SqlaTable
    ts = SimpleNamespace(
        column_name="ts", is_dttm=True, python_date_format=fmt, datetime_format=None
    )
    datasource.columns = [
        ts,
        SimpleNamespace(column_name="n", is_dttm=False, python_date_format=None),
    ]
    datasource.get_column = {"ts": ts}.get
    datasource._is_date_only_column = lambda _name: date_only
    datasource.temporal_semantics = resolve_temporal_semantics(
        dataset_zone_name=zone,
        deployment_default=None,
        engine_supports_bucketing=True,
        feature_enabled=True,
    )
    datasource._effective_timezone_name = lambda: zone
    for method in (
        "_python_date_format",
        "_collect_dttm_labels",
        "_offset_only_dttm_cols",
        "normalize_df",
    ):
        setattr(datasource, method, getattr(ExploreMixin, method).__get__(datasource))
    return datasource


def test_a_semantic_view_still_explains_why_it_cannot_stream() -> None:
    context = SimpleNamespace(datasource=SemanticView(), queries=[MagicMock()])
    command = StreamingCSVExportCommand(context)  # type: ignore[arg-type]
    with pytest.raises(QueryObjectValidationError, match="semantic view"):
        command._get_sql_and_database()


def _stream(
    datasource: Any,
    header: list[str],
    row: tuple[Any, ...],
    local_labels: frozenset[str] = frozenset(),
    granularity: str | None = None,
    columns: list[Any] | None = None,
) -> list[str]:
    """One data row, as the streaming export writes it. ``columns`` are selected."""
    columns = header if columns is None else columns
    datasource.get_query_str_extended.return_value = SimpleNamespace(
        full_sql="SELECT 1",
        sql_shifted_temporal_labels=local_labels,
        labels_expected=columns,
    )
    query = MagicMock(granularity=granularity, columns=columns)
    command = StreamingCSVExportCommand(
        SimpleNamespace(datasource=datasource, queries=[query])  # type: ignore[arg-type]
    )
    command._get_sql_and_database()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    command._write_csv_header(header, writer, buffer)
    writer.writerow(command._format_row_values(row, None))
    return list(csv.reader(io.StringIO(buffer.getvalue())))[-1]


@pytest.mark.parametrize(
    "value,fmt,expected",
    [
        (MIDNIGHT_UTC, None, MIDNIGHT_IN_KOLKATA),
        (
            dt.datetime(2024, 1, 1, 2, tzinfo=ZoneInfo("Etc/GMT-2")),
            None,
            MIDNIGHT_IN_KOLKATA,
        ),
        ("2024-01-01", "%Y-%m-%d", MIDNIGHT_IN_KOLKATA),
        ("2024-01-01", None, "2024-01-01"),
        ("not a date", "%Y-%m-%d", "not a date"),
        # Text that goes on after the format, as a chart reads it.
        ("2024-01-01 00:00:00.000", "%Y-%m-%d %H:%M:%S", MIDNIGHT_IN_KOLKATA),
        # A bucket of an epoch column.
        (MIDNIGHT_UTC, "epoch_ms", MIDNIGHT_IN_KOLKATA),
        (dt.date(2024, 1, 1), None, dt.date(2024, 1, 1)),
        (1704067200, None, 1704067200),
        (1704067200, "epoch_s", MIDNIGHT_IN_KOLKATA),
        (
            Decimal("1704067200.5"),
            "epoch_s",
            "2024-01-01 05:30:00.500000+05:30",
        ),
        (10**30, "epoch_s", 10**30),
        ("text", "epoch_s", "text"),
        (None, None, None),
        (pd.NaT, None, pd.NaT),
    ],
)
def test_localize_value(value: Any, fmt: str | None, expected: Any) -> None:
    result = _localize_value(value, KOLKATA, fmt)
    assert result is expected or result == expected


def test_a_date_with_no_local_time_does_not_stop_the_export() -> None:
    last = dt.datetime(9999, 12, 31, 23, 59, 59)
    datasource = _datasource()
    assert _stream(datasource, ["ts"], (last,)) == [str(last)]
    query = MagicMock(
        columns=["ts"],
        column_names=["ts"],
        granularity="ts",
        time_shift=None,
        extras={},
    )
    shown = datasource.normalize_df(pd.DataFrame({"ts": [last]}), query)
    assert shown["ts"].tolist() == [last]


def test_streamed_raw_values_are_converted() -> None:
    row = _stream(_datasource(), ["ts", "n"], (MIDNIGHT_UTC, 7))
    assert row == ["2024-01-01 05:30:00+05:30", "7"]


def test_a_column_that_the_engine_renames_is_converted() -> None:
    """Drill adds a suffix to every label."""
    row = _stream(_datasource(), ["ts__ab12c"], (MIDNIGHT_UTC,), columns=["ts"])
    assert row == [MIDNIGHT_IN_KOLKATA]


def test_a_metric_with_the_name_of_a_column_is_not_converted() -> None:
    row = _stream(_datasource(), ["ts"], (MIDNIGHT_UTC,), columns=["n"])
    assert row == [str(MIDNIGHT_UTC)]


def test_streamed_buckets_are_not_converted_a_second_time() -> None:
    """The SQL already returns buckets in the dataset zone."""
    local_day = dt.datetime(2024, 1, 1)
    row = _stream(_datasource(), ["ts"], (local_day,), frozenset({"ts"}))
    assert row == ["2024-01-01 00:00:00+05:30"]


@pytest.mark.parametrize(
    "local_labels,expected",
    [
        (frozenset(), "2024-01-01 05:30:00+05:30"),
        (frozenset({"__timestamp"}), "2024-01-01 00:00:00+05:30"),
    ],
)
def test_streamed_timestamp_label_follows_the_granularity(
    local_labels: frozenset[str], expected: str
) -> None:
    row = _stream(_datasource(), ["__timestamp"], (MIDNIGHT_UTC,), local_labels, "ts")
    assert row == [expected]


@pytest.mark.parametrize(
    "datasource",
    [
        _datasource(zone=None),
        _datasource(date_only=True),
        SimpleNamespace(columns=[]),
    ],
)
def test_nothing_to_convert_means_no_plan(datasource: Any) -> None:
    assert build_export_timezone_plan(datasource) is None


@pytest.mark.parametrize(
    ("fmt", "factor"), [("epoch_s", 1), ("epoch_ms", 1000), ("epoch_us", 1000000)]
)
def test_epochs_are_the_same_local_time_in_a_chart_and_in_both_exports(
    fmt: str, factor: int
) -> None:
    epoch = 1704067200 * factor
    datasource = _datasource(fmt=fmt)
    assert _stream(datasource, ["ts"], (epoch,)) == ["2024-01-01 05:30:00+05:30"]
    assert _stream(datasource, ["ts"], (None,)) == [""]

    query = MagicMock(
        columns=["ts"],
        column_names=["ts"],
        granularity=None,
        time_shift=None,
        extras={},
    )
    shown = datasource.normalize_df(pd.DataFrame({"ts": [epoch]}), query)
    assert shown["ts"].tolist() == [dt.datetime(2024, 1, 1, 5, 30)]


@pytest.mark.parametrize("detected", ["%Y-%m-%d", "%Y-%m-%d %H:%M:%S"])
def test_text_without_a_set_format_is_exported_as_stored(detected: str) -> None:
    datasource = _datasource()
    datasource.columns[0].datetime_format = detected
    text = MIDNIGHT_UTC.strftime(detected)
    assert _stream(datasource, ["ts"], (text,)) == [text]


@pytest.mark.parametrize(
    "grain,expected",
    [("P1D", "2024-11-03 01:00:00-04:00"), ("PT1H", "2024-11-03 01:00:00")],
)
def test_a_streamed_bucket_names_an_offset_only_when_it_is_known(
    grain: str, expected: str
) -> None:
    plan = build_export_timezone_plan(
        _datasource(zone="America/New_York"), "ts", {"ts"}, grain
    )
    assert plan is not None
    label = dt.datetime(2024, 11, 3, 1)
    assert plan.localize_row(["ts", "n"], (label, 1)) == (expected, 1)
    assert plan.localize_row(["ts", "n"], (None, 1)) == (None, 1)

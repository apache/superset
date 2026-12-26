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
"""Every surface that reads a time range or labels a bucket passes on the dataset."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from freezegun import freeze_time
from pytest_mock import MockerFixture

from superset.charts.data.tree_export import _fill_bounds
from superset.common.query_context_processor import (
    _apply_interval_overlap,
    _apply_time_range,
)
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.mcp_service.dashboard_scope import (
    _rewrite_dataset_request,
    DashboardConstraints,
)
from superset.mcp_service.dashboard_scope_sql import _time_clause
from superset.models.core import Database
from superset.models.sql_lab import Query
from superset.sql.parse import Table
from superset.superset_typing import QueryObjectDict
from superset.time_range_limits import api as limits_api, enforcement, save_check
from superset.time_range_limits.api import _parse, _range
from superset.time_range_limits.policy import (
    date_range_failures,
    parse_time_range_limits,
    resolve_time_range_limits,
    ResolvedTimeRangeLimits,
    value_list_window,
)
from superset.utils import json
from superset.utils.date_parser import to_instant
from superset.utils.pandas_postprocessing import tree_rows
from tests.fixtures.time_range_policy import policy

pytestmark = pytest.mark.usefixtures(
    "app_context",
    "dataset_timezone_flag",
    "server_clock_is_utc",
    "sqlite_supports_timezone_bucketing",
)

NEW_YORK = ZoneInfo("America/New_York")

# Late on the 8th in New York, and already the 9th in UTC.
NOW = datetime(2026, 7, 9, 2)
TODAY_IN_NEW_YORK = ("2026-07-08 04:00:00", "2026-07-09 04:00:00")
TODAY = "today : tomorrow"
LOCAL_NOW = datetime(2026, 7, 8, 22)


def _table(**column: Any) -> SqlaTable:
    column = {"column_name": "ts", "is_dttm": True, "type": "TIMESTAMP", **column}
    return SqlaTable(
        id=1,
        table_name="events",
        columns=[TableColumn(**column)],
        main_dttm_col="ts",
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        extra=json.dumps({"timezone": "America/New_York"}),
        offset=3,
    )


@pytest.fixture
def in_the_evening(mocker: MockerFixture) -> None:
    from superset.utils import date_parser

    def now(zone: Any = None) -> datetime:
        aware = pd.Timestamp(NOW, tz="UTC")
        return aware.tz_convert(zone or "UTC").tz_localize(None).to_pydatetime()

    mocker.patch.object(date_parser, "_now", now)


@pytest.mark.parametrize(
    ("column", "inside", "outside"),
    [
        # Converted neither by the database nor by pandas, so still UTC.
        ({"type": "TIMESTAMP"}, "2026-07-08 04:00:00", "2026-07-09 04:00:00"),
        # Parsed by pandas, which also moves it into the zone.
        (
            {"type": "VARCHAR", "python_date_format": "%Y-%m-%d %H:%M:%S"},
            "2026-07-08 04:00:00",
            "2026-07-09 04:00:00",
        ),
        ({"type": "DATE"}, "2026-07-08", "2026-07-09"),
    ],
)
def test_a_tree_export_keeps_the_children_of_the_local_day(
    mocker: MockerFixture,
    in_the_evening: None,
    column: dict[str, Any],
    inside: str,
    outside: str,
) -> None:
    table = _table()
    table.columns.append(TableColumn(column_name="child_ts", is_dttm=True, **column))
    mocker.patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=table)
    levels: list[dict[str, Any]] = [
        {"id_column": "id", "columns": ["id"]},
        {"id_column": "ts", "columns": ["ts"], "time_column": "ts"},
        {"id_column": "child", "columns": ["child"], "time_column": "child_ts"},
    ]
    step: dict[str, Any] = {
        "operation": "tree_rows",
        "options": {"levels": levels, "time_ranges": [TODAY]},
    }
    _fill_bounds(
        {"post_processing": [step]}, {"datasource": {"id": 1, "type": "table"}}
    )
    frame = pd.DataFrame(
        {
            "id": [1, 1],
            "ts": pd.to_datetime([TODAY_IN_NEW_YORK[0]] * 2),
            "child": ["inside", "outside"],
            "child_ts": [inside, outside],
        }
    )
    query = QueryObject(datasource=table, columns=list(frame.columns))
    rows = tree_rows(table.normalize_df(frame, query), **step["options"])
    assert rows["child"].tolist() == ["inside"]


def test_a_dashboard_scope_reads_today_in_the_dataset_zone(
    in_the_evening: None,
) -> None:
    table = _table()
    clause = str(
        _time_clause([table], Table("events"), DashboardConstraints((), TODAY, "ts"))
    )
    assert all(bound in clause for bound in TODAY_IN_NEW_YORK)

    request = _rewrite_dataset_request(
        {"time_range": "2026-07-01 : 2026-07-31", "time_column": "ts"},
        DashboardConstraints((), TODAY, "ts"),
        table,
        lambda value: value,
    )
    # Without an offset a bound is local time of the dataset.
    assert request["time_range"] == "2026-07-08T00:00:00 : 2026-07-09T00:00:00"


def test_a_dashboard_scope_in_sql_keeps_the_server_clock_with_the_flag_off(
    dataset_timezone_flag: Any,
) -> None:
    dataset_timezone_flag(False)
    scope = DashboardConstraints((), TODAY, "ts")
    with freeze_time(NOW):
        clause = str(_time_clause([_table()], Table("events"), scope))
    # The server's 9 July, although it is still 8 July in New York.
    assert "2026-07-09 04:00" in clause
    assert "2026-07-10 04:00" in clause


@pytest.mark.parametrize("interval", [False, True])
def test_an_annotation_reads_today_in_the_dataset_zone(
    in_the_evening: None, interval: bool
) -> None:
    table = _table()
    table.columns.append(TableColumn(column_name="end", is_dttm=True))
    query = SimpleNamespace(datasource=table, filter=[], time_shift=None, extras={})
    layer = {"timeColumn": "ts", "intervalEndColumn": "end"}
    if interval:
        layer["annotationType"] = "INTERVAL"
    _apply_time_range(
        cast(Any, SimpleNamespace(datasource=table, queries=[query])), TODAY, layer
    )
    if interval:
        assert [flt["val"].strip(" :") for flt in query.filter] == [
            "2026-07-09 00:00:00",
            "2026-07-08 00:00:00",
        ]
    else:
        assert query.from_dttm == datetime(2026, 7, 8)


def test_an_annotation_keeps_the_second_pass_of_a_repeated_hour(
    mocker: MockerFixture,
) -> None:
    now = datetime(2026, 11, 1, 6, 15, tzinfo=timezone.utc).astimezone(NEW_YORK)
    mocker.patch(
        "superset.utils.date_parser._now", return_value=now.replace(tzinfo=None)
    )
    query: Any = SimpleNamespace(
        datasource=_table(), filter=[], extras={}, time_range="1 hour ago : now"
    )
    _apply_interval_overlap(query, "ts", "end")
    until, since = (flt["val"].strip(" :") for flt in query.filter)
    # 01:15 twice: 05:15Z and 06:15Z.
    assert (since, until) == ("2026-11-01 01:15:00-04:00", "2026-11-01 01:15:00-05:00")
    # The limits recognise the pair, instead of two ranges with an open end.
    filters = [(flt["col"], flt) for flt in query.filter]
    assert enforcement._interval_overlap_pair(query, filters)


def _limits(now: datetime, *levels: tuple[Any, Any, Any]) -> ResolvedTimeRangeLimits:
    limits = resolve_time_range_limits(
        [
            (source, parse_time_range_limits(policy(*rules)))
            for source, rules in zip(("global", "dataset"), levels, strict=False)
        ],
        now,
        NEW_YORK,
    )
    assert limits
    return limits


def test_the_strictest_limit_is_found_in_a_repeated_hour() -> None:
    # 06:10Z. Half an hour before is 01:40, and ten minutes before is 01:00.
    now = datetime(2026, 11, 1, 1, 10, fold=1)
    half_hour, ten_minutes = (30, "PT1M"), (10, "PT1M")
    limits = _limits(
        now, (half_hour, half_hour, None), (ten_minutes, ten_minutes, None)
    )
    assert limits.earliest_start
    assert limits.earliest_start.limit.quantity == 10
    failures = date_range_failures(datetime(2026, 11, 1, 1, 50), now, limits)
    assert [failure.bound for failure in failures] == [datetime(2026, 11, 1, 1)] * 2


def test_the_strictest_look_forward_is_found_in_a_repeated_hour() -> None:
    # 05:40Z. Half an hour later is the second 01:10, ten minutes later is 01:50.
    now = datetime(2026, 11, 1, 1, 40)
    limits = _limits(now, (None, None, (30, "PT1M")), (None, None, (10, "PT1M")))
    assert limits.latest_end
    assert limits.latest_end.value == datetime(2026, 11, 1, 1, 50)


def test_limits_that_allow_a_range_in_a_repeated_hour_are_valid() -> None:
    # From 01:40 to the second 01:10.
    since, now = datetime(2026, 11, 1, 1, 40), datetime(2026, 11, 1, 1, 10, fold=1)
    limits = _limits(now, (None, (30, "PT1M"), (0, "PT1M")))
    assert not date_range_failures(since, now, limits)


def test_a_value_list_starts_at_the_latest_start_in_a_repeated_hour() -> None:
    # The span allows the second 01:00, and the look-back allows the first 01:40.
    now = datetime(2026, 11, 1, 1, 10, fold=1)
    window = value_list_window(_limits(now, ((10, "PT1M"), (30, "PT1M"), None)), now)
    assert window
    since, until = (to_instant(bound, NEW_YORK) for bound in window)
    assert until - since == timedelta(minutes=10)


@pytest.mark.parametrize("minute", range(0, 180, 7))
def test_a_value_list_reads_its_whole_span_around_a_clock_change(minute: int) -> None:
    instant = datetime(2026, 11, 1, 5, tzinfo=timezone.utc) + timedelta(minutes=minute)
    now = instant.astimezone(NEW_YORK).replace(tzinfo=None)
    limits = _limits(now, ((30, "PT1M"), None, None))
    window = value_list_window(limits, now)
    assert window
    assert not date_range_failures(*window, limits)
    since, until = (to_instant(bound, NEW_YORK) for bound in window)
    assert until - since == timedelta(minutes=30)
    assert timedelta(0) <= until - instant < timedelta(minutes=5)


def test_filters_on_one_column_overlap_in_a_repeated_hour() -> None:
    first, second = (datetime(2026, 11, 1, 1, 30, fold=fold) for fold in (0, 1))
    late = datetime(2026, 11, 1, 1, 45)
    ranges: Any = [("ts", first, second, None, ()), ("ts", late, None, None, ())]
    ((since, until, *_),) = enforcement._combine(ranges, _table())
    assert (since, until) == (late, second)
    assert until
    assert until.fold == 1

    # The second 01:05 is after the first 01:45.
    second = datetime(2026, 11, 1, 1, 5, fold=1)
    ranges = [("ts", start, None, None, ()) for start in (late, second)]
    ((since, *_),) = enforcement._combine(ranges, _table())
    assert since == second


def test_chart_ranges_are_judged_on_the_text_that_is_sent() -> None:
    bounds = [datetime(2026, 11, 1, 1, 15, fold=fold) for fold in (0, 1)]
    sent = _range(0, (bounds[0], bounds[1], None, ()), NEW_YORK)
    assert sent["until"] == "2026-11-01T01:15:00-05:00"
    limits = _limits(bounds[1], ((59, "PT1M"), None, None))
    (failure,) = date_range_failures(
        _parse(sent["since"]), _parse(sent["until"]), limits
    )
    assert failure.rule == "max_span"


@pytest.mark.parametrize(
    ("since", "until", "limit", "fits"),
    [
        # 24 hours are 25 on the clock when it goes forward, and 23 when back.
        ("2026-03-07T17:00", "2026-03-08T17:00", (24, "PT1H"), True),
        ("2026-10-31T17:00", "2026-11-01T18:00", (24, "PT1H"), False),
        ("2026-11-01T05:45", "2026-11-01T06:15", (30, "PT1M"), True),
        ("2026-11-01T05:15", "2026-11-01T06:45", (1, "PT1H"), False),
        # A day is a local day, of 23 or 25 hours.
        ("2026-11-01T04:00", "2026-11-02T05:00", (1, "P1D"), True),
    ],
)
def test_limits_measure_elapsed_time_across_clock_changes(
    since: str, until: str, limit: tuple[int, str], fits: bool
) -> None:
    now, start, end = (
        datetime.fromisoformat(f"{value}+00:00")
        .astimezone(NEW_YORK)
        .replace(tzinfo=None)
        for value in (until, since, until)
    )
    limits = resolve_time_range_limits(
        # The look-back from the end of the range allows exactly the same.
        [("global", parse_time_range_limits(policy(limit, limit, None)))],
        now,
        NEW_YORK,
    )
    assert limits
    failures = date_range_failures(start, end, limits)
    assert [failure.rule for failure in failures] == (
        [] if fits else ["max_span", "max_look_back"]
    )


def test_time_range_limits_read_the_clock_of_the_dataset(mocker: MockerFixture) -> None:
    table = _table()
    mocker.patch.object(enforcement, "get_effective_time_range_limits")
    validate = mocker.patch.object(enforcement, "validate_date_range")
    enforcement._check_limits(table, None, NOW, [([(NOW, NOW, None)], False)])
    assert validate.call_args.kwargs["timezone"] == "America/New_York"

    resolve = mocker.patch.object(
        save_check, "resolve_time_range_limits", return_value=None
    )
    levels = cast(
        Any, SimpleNamespace(global_limits=None, dataset_limits={}, datasets={})
    )
    save_check.dataset_save_check(table, levels, None, NOW)
    assert resolve.call_args.args[1] == LOCAL_NOW

    chart: Any = SimpleNamespace(id=1, resolved_datasource=table, datasource_type="x")
    dashboard: Any = SimpleNamespace(id=1, slices=[chart])
    resolve.reset_mock()
    mocker.patch.object(save_check, "_check_filters")
    save_check.dashboard_save_check(dashboard, levels, None, NOW)
    assert resolve.call_args.args[1] == LOCAL_NOW


def test_a_dashboard_filter_is_matched_in_the_dataset_zone(
    mocker: MockerFixture, in_the_evening: None
) -> None:
    """The filter covers the chart's range, so the chart is not reported as well."""
    day = (datetime(2026, 7, 8), datetime(2026, 7, 9))
    mocker.patch.object(save_check, "_chart_ranges", return_value=[(*day, None)])
    mocker.patch.object(
        save_check, "dashboard_time_filter", return_value=SimpleNamespace(value=TODAY)
    )
    failure = mocker.patch.object(save_check, "_first_failure", return_value=None)
    chart: Any = SimpleNamespace(id=1, resolved_datasource=_table())
    save_check._check_chart(chart, MagicMock(), {}, MagicMock())
    assert failure.call_args.args[3] == day


def test_the_window_of_a_value_list_ends_in_the_dataset_zone(
    mocker: MockerFixture, app: Any
) -> None:
    window = mocker.patch.object(enforcement, "value_list_window", return_value=None)
    mocker.patch.object(enforcement, "get_effective_time_range_limits")
    mocker.patch.object(enforcement, "_bounds_value_list", return_value=True)
    context: Any = SimpleNamespace(datasource=_table(), form_data={})
    enforcement._bound_value_lists(context, MagicMock(), NOW, [], [True])
    assert window.call_args.args[1] == LOCAL_NOW

    window.reset_mock()
    mocker.patch.object(enforcement, "limit_scope")
    mocker.patch.object(
        enforcement.feature_flag_manager, "is_feature_enabled", return_value=True
    )
    mocker.patch.object(enforcement, "datetime", MagicMock(now=lambda: NOW))
    enforcement.column_values_window(_table())
    assert window.call_args.args[1] == LOCAL_NOW


def _ranges(table: SqlaTable, *filters: tuple[str, str], **query: Any) -> list[Any]:
    chart = QueryObject(
        datasource=table,
        columns=["ts"],
        metrics=[],
        filters=[
            {"col": column, "op": "TEMPORAL_RANGE", "val": value}
            for column, value in filters
        ],
        is_timeseries=False,
        **query,
    )
    return enforcement.get_query_ranges(table, chart, None)


LOCAL_DAY = (datetime(2026, 7, 8), datetime(2026, 7, 9))


@pytest.mark.parametrize(
    ("zone", "value", "until"),
    [
        ("America/New_York", "2026-07-08T00:00:00 : 2026-07-09T00:00:00", 9),
        (
            "America/New_York",
            "2026-07-08T00:00:00-04:00 : 2026-07-09T00:00:00-04:00",
            9,
        ),
        ("Asia/Tokyo", "2026-07-08T00:00:00 : 2026-07-10T00:00:00", 10),
        ("Asia/Tokyo", "2026-07-08T00:00:00+09:00 : 2026-07-10T00:00:00+09:00", 10),
    ],
)
def test_limits_read_a_bound_with_an_offset_on_the_clock_of_the_dataset(
    zone: str, value: str, until: int
) -> None:
    """Otherwise an offset in the range moves it past the limit."""
    table = _table()
    table.extra = json.dumps({"timezone": zone})
    expected = (datetime(2026, 7, 8), datetime(2026, 7, until))
    assert _ranges(table, ("ts", value)) == [(*expected, None)]
    assert save_check._resolve(value, table) == expected
    assert enforcement._resolves_to(value, *expected, table)


def test_limits_read_every_range_of_a_query_in_the_dataset_zone(
    in_the_evening: None,
) -> None:
    table = _table()
    assert _ranges(table, ("ts", TODAY)) == [(*LOCAL_DAY, None)]
    assert enforcement._resolves_to(TODAY, *LOCAL_DAY, table)

    compared = _ranges(table, ("ts", TODAY), time_offsets=["1 day ago"])
    day_before = (datetime(2026, 7, 7), datetime(2026, 7, 8))
    assert {entry[:2] for entry in compared if entry[2]} == {day_before}


def test_limits_read_an_interval_in_the_dataset_zone(
    mocker: MockerFixture, in_the_evening: None
) -> None:
    table = _table()
    table.columns.append(TableColumn(column_name="end", is_dttm=True, type="TIMESTAMP"))
    pair = ({"val": " : tomorrow"}, {"val": "today : "})
    mocker.patch.object(enforcement, "_interval_overlap_pair", return_value=pair)
    filters: Any = [("ts", pair[0]), ("end", pair[1])]
    found = enforcement._filter_ranges(table, MagicMock(), {}, filters, lambda _: ())
    assert [entry[1:3] for entry in found] == [LOCAL_DAY]


def test_the_chart_ranges_api_passes_the_dataset_on(mocker: MockerFixture) -> None:
    context = MagicMock(queries=[], datasource=_table())
    schema = mocker.patch.object(limits_api, "ChartDataQueryContextSchema")
    schema.return_value.load.return_value = context
    mocker.patch.object(limits_api.security_manager, "raise_for_access")
    found = SimpleNamespace(ranges=[], dashboard=None, dashboard_unreadable=False)
    mocker.patch.object(limits_api, "request_date_ranges", return_value=found)
    _answer, datasource = limits_api._modern_ranges("chart", {})
    assert datasource is context.datasource


def test_a_time_range_filter_reads_today_in_the_dataset_zone(
    in_the_evening: None,
) -> None:
    query = QueryObject(
        datasource=_table(),
        columns=["ts"],
        metrics=[],
        filters=[{"col": "ts", "op": "TEMPORAL_RANGE", "val": TODAY}],
        is_timeseries=False,
    )
    sql = _table().get_query_str(cast(QueryObjectDict, query.to_dict()))
    assert all(bound in sql for bound in TODAY_IN_NEW_YORK)


def test_a_resampled_chart_is_padded_in_the_default_zone(
    mocker: MockerFixture, app: Any
) -> None:
    mocker.patch.dict(app.config, {"DATASET_TIMEZONE_DEFAULT": "America/New_York"})
    table = _table()
    table.extra = None
    query = QueryObject(datasource=table)
    bound = query._resample_display_bound(
        NOW.replace(tzinfo=timezone.utc), pd.DataFrame()
    )
    assert bound == datetime(2026, 7, 8, 22)


COUNT: Any = {"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}
AXIS = {
    "label": "When",
    "sqlExpression": "ts",
    "isColumnReference": True,
    "columnType": "BASE_AXIS",
    "timeGrain": "P1D",
}


def test_a_comparison_reads_today_in_the_dataset_zone(
    mocker: MockerFixture, in_the_evening: None
) -> None:
    """The compared period of "today" is the local yesterday."""
    table = _table()
    query = QueryObject(
        datasource=table,
        columns=["country"],
        metrics=[COUNT],
        filters=[{"col": "ts", "op": "TEMPORAL_RANGE", "val": TODAY}],
        time_offsets=["1 day ago"],
        is_timeseries=False,
        row_limit=10,
    )
    run = mocker.patch.object(
        table, "query", return_value=MagicMock(df=pd.DataFrame(), query="")
    )
    table.processing_time_offsets(pd.DataFrame({"country": ["CA"], "ct": [1]}), query)
    (compared,) = run.call_args.args
    assert "2026-07-07" in str(compared["filter"])
    assert "2026-07-09" not in str(compared["filter"])


def test_a_compared_axis_is_neither_converted_again_nor_offset() -> None:
    table = _table()
    query = QueryObject(
        datasource=table,
        columns=[cast(Any, AXIS)],
        metrics=[],
        time_offsets=["1 day ago"],
        is_timeseries=False,
    )
    day = pd.Timestamp("2026-07-08")
    frame = table.normalize_df(
        pd.DataFrame({"When": [day]}), query, sql_shifted_temporal_labels={"When"}
    )
    assert frame["When"].tolist() == [day]
    # Not bucketed in SQL: moved into the zone, without the Hours offset as well.
    frame = table.normalize_df(
        pd.DataFrame({"When": [day]}), query, sql_shifted_temporal_labels=set()
    )
    assert frame["When"].tolist() == [pd.Timestamp("2026-07-07 20:00")]


def test_a_deployment_default_does_not_apply_to_a_sql_lab_query(
    mocker: MockerFixture, app: Any
) -> None:
    """A query has no setting that could turn the default off."""
    mocker.patch.dict(app.config, {"DATASET_TIMEZONE_DEFAULT": "America/New_York"})
    query = Query(
        client_id="abc",
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        sql="SELECT ts FROM events",
        extra_json=json.dumps(
            {"columns": [{"column_name": "ts", "is_dttm": True, "type": "TIMESTAMP"}]}
        ),
    )
    chart = QueryObject(
        datasource=query,
        columns=[cast(Any, AXIS)],
        metrics=[],
        filters=[
            {"col": "ts", "op": "TEMPORAL_RANGE", "val": "2026-07-08 : 2026-07-09"}
        ],
        is_timeseries=False,
    )
    sql = query.get_query_str(cast(QueryObjectDict, chart.to_dict()))
    assert "LOCAL_BUCKET" not in sql
    assert "2026-07-08 00:00:00" in sql
    day = pd.Timestamp("2026-07-08")
    frame = query.normalize_df(pd.DataFrame({"When": [day]}), chart)
    assert frame["When"].tolist() == [day]

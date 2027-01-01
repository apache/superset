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
from superset.common.db_query_status import QueryStatus
from superset.common.query_context_processor import (
    _apply_interval_overlap,
    _apply_time_range,
)
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.exceptions import QueryObjectValidationError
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


REPEATED = ("2026-11-01T01:15:00-04:00", "2026-11-01T01:15:00-05:00")


@pytest.mark.parametrize(
    ("time_range", "text", "children"),
    [
        (" : ".join(REPEATED), False, ["first"]),
        (" : ".join(REPEATED), True, None),
        (f"{REPEATED[1]} : 2026-11-02", True, None),
        (f"2026-11-01 : {REPEATED[0]}", True, None),
        ("2026-11-01 : 2026-11-02", True, ["first", "second"]),
    ],
)
def test_a_tree_export_tells_a_repeated_hour_apart_or_refuses(
    mocker: MockerFixture, time_range: str, text: bool, children: list[str] | None
) -> None:
    """Text is in local time before the fold, which cannot tell the hours apart."""
    table = _table()
    column: dict[str, Any] = {"type": "TIMESTAMP"}
    if text:
        column = {"type": "VARCHAR", "python_date_format": "%Y-%m-%d %H:%M:%S"}
    table.columns.append(TableColumn(column_name="child_ts", is_dttm=True, **column))
    mocker.patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=table)
    levels = [
        {"id_column": "id", "columns": ["id"]},
        {"id_column": "child", "columns": ["child"], "time_column": "child_ts"},
    ]
    step: dict[str, Any] = {
        "operation": "tree_rows",
        "options": {"levels": levels, "time_ranges": [time_range]},
    }
    query, form = (
        {"post_processing": [step]},
        {"datasource": {"id": 1, "type": "table"}},
    )
    if children is None:
        with pytest.raises(QueryObjectValidationError, match="Cannot export child_ts"):
            _fill_bounds(query, form)
        return
    _fill_bounds(query, form)
    # Half past one, twice.
    times = ["2026-11-01 05:30:00", "2026-11-01 06:30:00"]
    frame = pd.DataFrame(
        {"id": [1, 1], "child": ["first", "second"], "child_ts": times}
    )
    columns = QueryObject(datasource=table, columns=list(frame.columns))
    rows = tree_rows(table.normalize_df(frame, columns), **step["options"])
    assert rows["child"].tolist() == children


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


TIME_AXIS = {"columnType": "BASE_AXIS", "sqlExpression": "ts", "label": "When"}


@pytest.mark.parametrize("temporal_axis", [False, True])
@pytest.mark.parametrize(
    ("time_range", "offset", "compared"),
    [
        # 24 hours before noon is 11:00 or 13:00 on the clock.
        ("03-08T12:00 : 03-08T13:00", "24 hours ago", "03-07 11:00 : 03-07 12:00"),
        ("11-01T12:00 : 11-01T13:00", "24 hours ago", "10-31 13:00 : 10-31 14:00"),
        ("03-08T12:00 : 03-08T13:00", "1 day ago", "03-07 12:00 : 03-07 13:00"),
        ("11-01T12:00 : 11-01T13:00", "1 day ago", "10-31 12:00 : 10-31 13:00"),
        # A week of local days, and a morning of eleven hours.
        ("03-08 : 03-15", "inherit", "03-01 00:00 : 03-08 00:00"),
        ("11-01 : 11-08", "inherit", "10-25 00:00 : 11-01 00:00"),
        ("03-08 : 03-08T12:00", "inherit", "03-07 13:00 : 03-08 00:00"),
        # From 01:40 to the second 01:10.
        (
            "11-01T01:40:00-04:00 : 11-01T01:10:00-05:00",
            "1 day ago",
            "10-31 01:40 : 10-31 02:10",
        ),
        # A day on the clock, then 24 hours.
        (
            "03-09T12:00 : 03-09T13:00",
            "1 day 24 hours ago",
            "03-07 11:00 : 03-07 12:00",
        ),
        ("03-08T12:00 : 03-08T13:00", "24 hours later", "03-09 12:00 : 03-09 13:00"),
        ("03-07T12:00 : 03-07T13:00", "24 hours later", "03-08 13:00 : 03-08 14:00"),
    ],
)
def test_a_comparison_has_one_range_on_every_axis(
    mocker: MockerFixture,
    temporal_axis: bool,
    time_range: str,
    offset: str,
    compared: str,
) -> None:
    def dated(value: str) -> str:
        return " : ".join(f"2026-{bound}" for bound in value.split(" : "))

    table = _table()
    query = QueryObject(
        datasource=table,
        columns=[cast(Any, TIME_AXIS) if temporal_axis else "country"],
        metrics=[COUNT],
        granularity="ts",
        time_range=dated(time_range),
        filters=[{"col": "ts", "op": "TEMPORAL_RANGE", "val": dated(time_range)}],
        time_offsets=[offset],
    )
    run = mocker.patch.object(
        table, "query", return_value=MagicMock(df=pd.DataFrame(), query="")
    )
    mocker.patch.object(table, "join_offset_dfs")
    axis = {"When": [pd.Timestamp("2026-03-08")]} if temporal_axis else {"country": [1]}
    table.processing_time_offsets(pd.DataFrame({**axis, "ct": [1]}), query)
    (sent,) = run.call_args.args
    expected = tuple(pd.Timestamp(bound) for bound in dated(compared).split(" : "))
    assert (sent["from_dttm"], sent["to_dttm"]) == expected
    (flt,) = sent["filter"]
    assert tuple(pd.Timestamp(bound) for bound in flt["val"].split(" : ")) == expected
    # The limits judge the range that is queried.
    ranges = enforcement._time_offset_ranges(query, [("ts", dict(query.filter[0]))])
    assert {(since, until) for _column, since, until, *_ in ranges} == {expected}


@pytest.mark.parametrize("full_range", [False, True])
@pytest.mark.parametrize("grain", ["PT1H", None])
@pytest.mark.parametrize(
    ("offset", "hours"),
    [
        # Clocks skip 02:00 on 8 March.
        ("24 hours ago", ["00", "01", "02", "03"]),
        ("1 day ago", ["00", "01", "03", "04"]),
    ],
)
def test_a_compared_hour_is_joined_to_the_hour_it_was_shifted_from(
    mocker: MockerFixture,
    grain: str | None,
    full_range: bool,
    offset: str,
    hours: list[str],
) -> None:
    table = _table()
    axis = {**TIME_AXIS, "timeGrain": grain} if grain else TIME_AXIS
    time_range = "2026-03-08 : 2026-03-08T05:00"
    query = QueryObject(
        datasource=table,
        columns=[cast(Any, axis)],
        metrics=[COUNT],
        filters=[{"col": "ts", "op": "TEMPORAL_RANGE", "val": time_range}],
        time_offsets=[offset],
        time_compare_full_range=full_range,
    )
    before = pd.date_range("2026-03-07", periods=5, freq="h")
    mocker.patch.object(
        table,
        "query",
        return_value=SimpleNamespace(
            status=QueryStatus.SUCCESS,
            df=pd.DataFrame({"When": before, "ct": before.hour}),
            query="",
            sql_shifted_temporal_labels={"When"},
        ),
    )
    axis_hours = ["00", "01", "03", "04"]
    main = pd.DataFrame(
        {"When": pd.to_datetime([f"2026-03-08 {h}:00" for h in axis_hours]), "ct": 1}
    )
    frame = table.processing_time_offsets(main, query)["df"].set_index("When")
    joined = frame.loc[main["When"], f"ct__{offset}"]
    assert joined.tolist() == [int(hour) for hour in hours]


@pytest.mark.parametrize(
    ("offset", "compared"),
    [
        ("1 day 24 hours ago", "2026-03-07 11:00"),
        ("1 week 24 hours ago", "2026-03-01 12:00"),
        ("2 days ago", "2026-03-07 12:00"),
        ("48 hours ago", "2026-03-07 11:00"),
    ],
)
def test_raw_times_are_joined_as_the_compared_range_was_shifted(
    mocker: MockerFixture, offset: str, compared: str
) -> None:
    table = _table()
    time_range = "2026-03-09T12:00 : 2026-03-09T13:00"
    query = QueryObject(
        datasource=table,
        columns=[cast(Any, TIME_AXIS)],
        metrics=[COUNT],
        filters=[{"col": "ts", "op": "TEMPORAL_RANGE", "val": time_range}],
        time_offsets=[offset],
    )
    run = mocker.patch.object(
        table,
        "query",
        return_value=SimpleNamespace(
            status=QueryStatus.SUCCESS,
            df=pd.DataFrame({"When": [pd.Timestamp(compared)], "ct": [7]}),
            query="",
            sql_shifted_temporal_labels={"When"},
        ),
    )
    main = pd.DataFrame({"When": [pd.Timestamp("2026-03-09T12:00")], "ct": [1]})
    frame = table.processing_time_offsets(main, query)["df"]
    assert run.call_args.args[0]["from_dttm"] == pd.Timestamp(compared)
    assert frame[f"ct__{offset}"].tolist() == [7]


@pytest.mark.parametrize(
    ("zone", "times", "compared", "joined"),
    [
        # Clocks in New York skip 02:00 on 8 March.
        ("America/New_York", ["02:15", "02:30"], ["03:15", "03:30"], [0, 1]),
        ("America/New_York", ["01:15", "03:15"], ["01:15", "03:15"], [0, 1]),
        # Clocks in Havana skip midnight on 8 March. Dates have no skipped time.
        ("America/Havana", ["00:15"], ["01:15"], [0]),
        ("America/Havana", ["00:00"], ["00:00"], [0]),
    ],
)
def test_raw_times_are_joined_past_the_hour_that_clocks_skip(
    mocker: MockerFixture,
    zone: str,
    times: list[str],
    compared: list[str],
    joined: list[int],
) -> None:
    table = _table()
    table.extra = json.dumps({"timezone": zone})
    time_range = f"2026-03-09T{times[0]} : 2026-03-09T03:45"
    query = QueryObject(
        datasource=table,
        columns=[cast(Any, TIME_AXIS)],
        metrics=[COUNT],
        filters=[{"col": "ts", "op": "TEMPORAL_RANGE", "val": time_range}],
        time_offsets=["1 day ago"],
    )
    before = pd.to_datetime([f"2026-03-08 {time}" for time in compared])
    mocker.patch.object(
        table,
        "query",
        return_value=SimpleNamespace(
            status=QueryStatus.SUCCESS,
            df=pd.DataFrame({"When": before, "ct": range(len(before))}),
            query="",
            sql_shifted_temporal_labels={"When"},
        ),
    )
    axis = pd.to_datetime([f"2026-03-09 {time}" for time in times])
    frame = table.processing_time_offsets(pd.DataFrame({"When": axis, "ct": 1}), query)[
        "df"
    ]
    assert frame["ct__1 day ago"].tolist() == joined


@pytest.mark.parametrize(
    ("time_range", "grain", "bucket", "previous", "column_type"),
    [
        # A UTC midnight is between the two periods, or none is.
        (
            "07-08T21:00:00-04:00 : 07-09T00:00:00-04:00",
            "P1D",
            "07-08",
            "07-08",
            "TIMESTAMP",
        ),
        (
            "07-08T00:00:00-04:00 : 07-08T03:00:00-04:00",
            "P1D",
            "07-08",
            "07-07",
            "TIMESTAMP",
        ),
        (
            "07-31T21:00:00-04:00 : 08-01T00:00:00-04:00",
            "P1M",
            "07-01",
            "07-01",
            "TIMESTAMP",
        ),
        # Two hours before 03:00 is midnight when clocks skip 02:00.
        (
            "03-08T03:00:00-04:00 : 03-08T05:00:00-04:00",
            "PT1H",
            "03-08 03:00",
            "03-08",
            "TIMESTAMP",
        ),
        # A Monday, and the day before it. No zone moves a date.
        (
            "07-06T00:00:00-04:00 : 07-07T00:00:00-04:00",
            "P1W",
            "07-06",
            "06-29",
            "DATE",
        ),
    ],
)
def test_an_inherited_period_is_joined_on_local_buckets(
    mocker: MockerFixture,
    time_range: str,
    grain: str,
    bucket: str,
    previous: str,
    column_type: str,
) -> None:
    table = _table(type=column_type)
    since, until = (f"2026-{bound}" for bound in time_range.split(" : "))
    query = QueryObject(
        datasource=table,
        columns=[cast(Any, {**AXIS, "timeGrain": grain})],
        metrics=[COUNT],
        filters=[{"col": "ts", "op": "TEMPORAL_RANGE", "val": f"{since} : {until}"}],
        time_offsets=["inherit"],
        from_dttm=datetime.fromisoformat(since),
        to_dttm=datetime.fromisoformat(until),
    )

    def frame(label: str, count: int) -> pd.DataFrame:
        return pd.DataFrame({"When": [pd.Timestamp(f"2026-{label}")], "ct": [count]})

    mocker.patch.object(
        table,
        "query",
        return_value=SimpleNamespace(
            status=QueryStatus.SUCCESS,
            df=frame(previous, 7),
            query="",
            sql_shifted_temporal_labels={"When"},
        ),
    )
    main = table.normalize_df(frame(bucket, 1), query, {"When"})
    joined = table.processing_time_offsets(main, query)["df"]
    assert joined["ct__inherit"].tolist() == [7]


@pytest.mark.parametrize("zone", ["Asia/Tokyo", "America/New_York", None])
@pytest.mark.parametrize("bound", ["0001-01-01", "9999-12-31T23:59:59"])
def test_a_date_column_is_filtered_by_the_first_and_last_day_of_the_calendar(
    dataset_timezone_flag: Any, zone: str | None, bound: str
) -> None:
    """Those days can have no time in UTC."""
    table = _table(type="DATE")
    table.extra = json.dumps({"timezone": zone or "Asia/Tokyo"})
    if zone is None:
        dataset_timezone_flag(False)
    time_range = " : ".join(sorted([bound, "2026-01-01"]))
    query = QueryObject(
        datasource=table,
        columns=["ts"],
        filters=[{"col": "ts", "op": "TEMPORAL_RANGE", "val": time_range}],
    )
    where = table.get_query_str(query.to_dict()).split("WHERE")[1]
    assert bound[:10] in where
    assert "2026-01-01" in where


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

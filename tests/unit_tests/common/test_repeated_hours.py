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
"""When clocks go back, an hour repeats: its two passes are two buckets, or refused."""

import io
import re
from pathlib import Path
from typing import Any
from unittest import mock

import pandas as pd
import pytest
from pytest_mock import MockerFixture

from superset.commands.chart.data.streaming_export_command import (
    StreamingCSVExportCommand,
)
from superset.commands.chart.warm_up_cache import (
    ChartWarmUpCacheCommand,
    SEPARATES_REPEATED_HOURS,
)
from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.query_context_factory import QueryContextFactory
from superset.common.query_serialization import load_serialized_query, serialize_query
from superset.connectors.sqla.models import SqlaTable
from superset.db_engine_specs.postgres import PostgresEngineSpec
from superset.exceptions import QueryObjectValidationError
from superset.extensions import feature_flag_manager
from superset.models.core import Database
from superset.models.slice import Slice
from superset.utils import json
from superset.utils.temporal_semantics import FEATURE_FLAG
from tests.unit_tests.common.test_samples_timezone import _table

NEW_YORK = "America/New_York"
FALL = "2026-11-01T00:00:00 : 2026-11-02T00:00:00"
WINTER = "2026-12-01T00:00:00 : 2026-12-02T00:00:00"
# Clocks go back at 06:00 UTC, so both hours start at 01:00.
REPEATED = pd.to_datetime(["2026-11-01 05:00", "2026-11-01 06:00"])

pytestmark = pytest.mark.usefixtures("app_context")


@pytest.fixture(autouse=True)
def _flag(mocker: MockerFixture) -> None:
    real = feature_flag_manager.is_feature_enabled
    mocker.patch.object(
        feature_flag_manager,
        "is_feature_enabled",
        lambda name: True if name == FEATURE_FLAG else real(name),
    )
    manager = "superset.security.manager.SupersetSecurityManager"
    mocker.patch(f"{manager}.get_rls_filters", return_value=[])
    mocker.patch(f"{manager}.get_guest_rls_filters", return_value=[])
    mocker.patch(f"{manager}.get_rls_cache_key", return_value=[])
    mocker.patch.object(SqlaTable, "data", {"verbose_map": {}})


def _context(
    table: SqlaTable,
    column: str = "ts",
    label: str | None = None,
    grain: str = "PT1H",
    time_range: str = FALL,
    query: dict[str, Any] | None = None,
    **kwargs: Any,
) -> Any:
    axis = {
        "sqlExpression": column,
        "label": label or column,
        "columnType": "BASE_AXIS",
        "expressionType": "SQL",
        "timeGrain": grain,
        "isColumnReference": True,
    }
    count = {"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "n"}
    with mock.patch.object(
        QueryContextFactory, "_convert_to_model", return_value=table
    ):
        return QueryContextFactory().create(
            datasource={"id": 1, "type": "table"},
            queries=[
                {
                    "columns": [axis],
                    "metrics": [count],
                    "filters": [
                        {"col": column, "op": "TEMPORAL_RANGE", "val": time_range}
                    ],
                    "extras": {"time_grain_sqla": grain},
                    "row_limit": 100,
                    **(query or {}),
                }
            ],
            form_data={"viz_type": "echarts_timeseries_line"},
            force=True,
            **{
                "result_type": ChartDataResultType.FULL,
                "result_format": ChartDataResultFormat.JSON,
                "separate_repeated_hours": True,
                **kwargs,
            },
        )


def _run(table: SqlaTable, label: str = "ts", **kwargs: Any) -> dict[str, Any]:
    """The payload when the database returns both hours, and as it is sent."""
    df = pd.DataFrame({label: REPEATED, "n": [1, 2]})
    context = _context(table, label=label, **kwargs)
    with mock.patch.object(Database, "get_df", return_value=df):
        payload = context.get_payload()["queries"][0]
    if isinstance(payload.get("data"), list):
        payload["data"] = json.loads(
            json.dumps(payload["data"], default=json.json_int_dttm_ser)
        )
    return payload


@pytest.mark.parametrize("label", ["ts", "Started at"])
@pytest.mark.parametrize("column", ["ts", "tz", "ep"])
def test_a_chart_gets_both_hours_as_instants(column: str, label: str) -> None:
    payload = _run(_table(NEW_YORK), column=column, label=label)
    assert payload["data"] == [
        {label: int(REPEATED[0].timestamp() * 1000), "n": 1},
        {label: int(REPEATED[1].timestamp() * 1000), "n": 2},
    ]
    assert payload["instant_columns"] == [label]
    assert payload["column_timezones"] == {label: NEW_YORK}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"result_type": ChartDataResultType.RESULTS},
        # A file needs no opt-in.
        {
            "result_format": ChartDataResultFormat.CSV,
            "separate_repeated_hours": False,
        },
    ],
)
def test_tables_and_files_get_both_hours_as_text(kwargs: dict[str, Any]) -> None:
    payload = _run(_table(NEW_YORK), **kwargs)
    first, second = "2026-11-01 01:00:00-04:00", "2026-11-01 01:00:00-05:00"
    if isinstance(payload["data"], list):
        assert [row["ts"] for row in payload["data"]] == [first, second]
    else:
        text = payload["data"]
        text = text.decode("utf-8-sig") if isinstance(text, bytes) else text
        assert text.splitlines()[1:] == [f"{first},1", f"{second},2"]
    assert "instant_columns" not in payload


@pytest.mark.parametrize("label", ["ts", "Started at"])
@pytest.mark.parametrize("column", ["ts", "tz", "ep"])
def test_a_streamed_file_gets_both_hours_as_text(column: str, label: str) -> None:
    context = _context(
        _table(NEW_YORK),
        column=column,
        label=label,
        result_format=ChartDataResultFormat.CSV,
        separate_repeated_hours=False,
    )
    command = StreamingCSVExportCommand(context)
    command._get_sql_and_database()
    command._write_csv_header([label, "n"], mock.Mock(), io.StringIO())
    rows = [
        command._format_row_values((hour.to_pydatetime(), 1), None) for hour in REPEATED
    ]
    assert [row[0] for row in rows] == [
        "2026-11-01 01:00:00-04:00",
        "2026-11-01 01:00:00-05:00",
    ]


def test_macros_add_their_cache_keys_when_an_hour_repeats(
    mocker: MockerFixture,
) -> None:
    mocker.patch("superset.jinja_context.get_username", return_value="ana")
    table = _table(NEW_YORK)
    table.sql = "SELECT * FROM events WHERE owner = '{{ current_username() }}'"
    query = _context(table).queries[0].to_dict()
    assert "ana" in table.get_extra_cache_keys(query)

    refused = _context(table, separate_repeated_hours=False).queries[0].to_dict()
    with pytest.raises(QueryObjectValidationError, match="clocks go back"):
        table.get_extra_cache_keys(refused)


@pytest.mark.parametrize(
    "result_format", [ChartDataResultFormat.JSON, ChartDataResultFormat.CSV]
)
def test_a_date_that_stands_for_no_end_does_not_break_the_others(
    result_format: ChartDataResultFormat,
) -> None:
    """It is in the year 10000 in a zone ahead of UTC, which Python cannot read."""
    hours = ["2026-10-25 00:00", "2026-10-25 01:00", "9999-12-31 23:00"]
    values = [pd.Timestamp(hour).as_unit("us") for hour in hours]
    context = _context(
        _table("Europe/Berlin"),
        time_range="2026-10-25T00:00:00 : ",
        result_format=result_format,
    )
    df = pd.DataFrame({"ts": values, "n": [1, 2, 3]})
    with mock.patch.object(Database, "get_df", return_value=df):
        payload = context.get_payload()["queries"][0]
    if result_format == ChartDataResultFormat.JSON:
        shown = [str(row["ts"]) for row in payload["data"]]
    else:
        text = payload["data"]
        text = text.decode("utf-8-sig") if isinstance(text, bytes) else text
        shown = [line.split(",")[0] for line in text.splitlines()[1:]]
    is_file = result_format == ChartDataResultFormat.CSV
    assert shown == [
        "2026-10-25 02:00:00+02:00",
        "2026-10-25 02:00:00+01:00",
        "9999-12-31 23:00:00" if is_file else "9999-12-31 23:00:00+01:00",
    ]


def test_post_processing_keeps_the_hours_apart() -> None:
    pivot = {
        "operation": "pivot",
        "options": {
            "index": ["ts"],
            "columns": [],
            "aggregates": {"n": {"operator": "mean"}},
        },
    }
    resample = {
        "operation": "resample",
        "options": {"rule": "30min", "method": "asfreq", "fill_value": 0},
    }
    steps = [pivot, resample, {"operation": "flatten"}]
    payload = _run(_table(NEW_YORK), query={"post_processing": steps})
    assert [row["n"] for row in payload["data"]] == [1, 0, 2]
    assert payload["instant_columns"] == ["ts"]


@pytest.mark.parametrize(
    "zone,kwargs",
    [
        (NEW_YORK, {"separate_repeated_hours": False}),
        (NEW_YORK, {"query": {"time_offsets": ["1 day ago"]}}),
        (
            NEW_YORK,
            {"query": {"post_processing": [{"operation": "prophet", "options": {}}]}},
        ),
        # Clocks go back by half an hour, within a bucket.
        (
            "Australia/Lord_Howe",
            {"time_range": "2026-04-05T00:00:00 : 2026-04-06T00:00:00"},
        ),
    ],
)
def test_other_queries_are_refused(zone: str, kwargs: dict[str, Any]) -> None:
    payload = _run(_table(zone), **kwargs)
    assert "clocks go back" in payload["error"]


def test_a_database_without_instants_refuses(mocker: MockerFixture) -> None:
    mocker.patch.object(PostgresEngineSpec, "supports_timezone_instants", False)
    assert "clocks go back" in _run(_table(NEW_YORK))["error"]


@pytest.mark.parametrize(
    "kwargs,has_instants",
    [
        ({}, True),
        ({"grain": "PT15M"}, True),
        ({"time_range": WINTER}, False),
        ({"grain": "P1D"}, False),
    ],
)
def test_only_a_repeated_hour_changes_the_query(
    kwargs: dict[str, Any], has_instants: bool
) -> None:
    table = _table(NEW_YORK)
    sql = {
        accepts: table.get_query_str_extended(
            _context(table, separate_repeated_hours=accepts, **kwargs)
            .queries[0]
            .to_dict()
        ).sql
        for accepts in ([True] if has_instants else [True, False])
    }
    assert ("AT TIME ZONE 'UTC') AS ts" in sql[True]) is has_instants
    assert sql.get(False, sql[True]) == sql[True]


def test_only_queries_that_can_repeat_an_hour_change_their_cache_key() -> None:
    table = _table(NEW_YORK)

    def key(**kwargs: Any) -> str | None:
        return _context(table, **kwargs).queries[0].cache_key()

    assert key() != key(separate_repeated_hours=False)
    assert key(grain="P1D") == key(grain="P1D", separate_repeated_hours=False)


def test_an_asynchronous_query_is_rebuilt_the_same() -> None:
    table = _table(NEW_YORK)
    context = _context(table)
    with mock.patch.object(
        QueryContextFactory, "_convert_to_model", return_value=table
    ):
        rebuilt = load_serialized_query(serialize_query(context, 0))
    assert rebuilt.queries[0].cache_key() == context.queries[0].cache_key()


@pytest.mark.parametrize(
    ("viz_type", "separates"), [("echarts_timeseries_line", True), ("pie", False)]
)
def test_the_warm_up_caches_what_the_chart_asks_for(
    viz_type: str, separates: bool
) -> None:
    table = _table(NEW_YORK)
    shown = _context(table, separate_repeated_hours=separates)
    saved = {
        "datasource": {"id": 1, "type": "table"},
        "queries": shown.cache_values["queries"],
        "form_data": {"viz_type": viz_type},
    }
    chart = Slice(id=1, viz_type=viz_type, query_context=json.dumps(saved))
    path = "superset.commands.chart.warm_up_cache"
    with (
        mock.patch.object(QueryContextFactory, "_convert_to_model", return_value=table),
        mock.patch(f"{path}.scoped_query_context_form_data"),
        mock.patch(f"{path}.ChartDataCommand") as command,
    ):
        command.return_value.run.return_value = {"queries": []}
        ChartWarmUpCacheCommand(chart, None, None)._warm_up_non_legacy_cache(chart)
    warmed = command.call_args.args[0]
    assert warmed.queries[0].cache_key() == shown.queries[0].cache_key()


def test_the_warm_up_knows_the_charts_that_show_both_hours() -> None:
    frontend = Path(__file__).parents[3] / "superset-frontend"
    actions = (frontend / "src/components/Chart/chartAction.ts").read_text()
    names = re.search(r"SEPARATES_REPEATED_HOURS = new Set.*?\[(.*?)\]", actions, re.S)
    enum = frontend / "packages/superset-ui-core/src/chart/types/VizType.ts"
    viz_types = dict(re.findall(r"(\w+) = '(\w+)'", enum.read_text()))
    assert names
    assert SEPARATES_REPEATED_HOURS == {
        viz_types[name] for name in re.findall(r"VizType\.(\w+)", names[1])
    }

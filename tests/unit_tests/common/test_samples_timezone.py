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
"""Samples and drill-detail show every temporal column in one zone."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from unittest import mock

import pandas as pd
import pytest

from superset.common.chart_data import ChartDataResultType
from superset.common.db_query_status import QueryStatus
from superset.common.query_actions import (
    _localize_row_level_temporal_columns,
    _materialize_full_payload,
    _prepare_drill_detail_query,
    _prepare_samples_query,
)
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.extensions import feature_flag_manager
from superset.models.core import Database
from superset.utils.temporal_semantics import FEATURE_FLAG

INSTANT = datetime(2026, 2, 27, tzinfo=timezone.utc)
UTC_TEXT = "2026-02-27 00:00:00"
NEW_YORK_TEXT = "2026-02-26 19:00:00"
ALL: list[Any] = ["ts", "tz", "ep", "ms", "d"]


def _table(zone: str | None, main: str | None = None) -> SqlaTable:
    columns = [
        TableColumn(column_name="ts", is_dttm=1, type="TIMESTAMP"),
        TableColumn(column_name="tz", is_dttm=1, type="TIMESTAMP WITH TIME ZONE"),
        TableColumn(
            column_name="ep", is_dttm=1, type="BIGINT", python_date_format="epoch_s"
        ),
        TableColumn(
            column_name="ms", is_dttm=1, type="BIGINT", python_date_format="epoch_ms"
        ),
        TableColumn(column_name="d", is_dttm=1, type="DATE"),
    ]
    return SqlaTable(
        table_name="events",
        columns=columns,
        main_dttm_col=main,
        database=Database(database_name="db", sqlalchemy_uri="postgresql://u:p@h/db"),
        extra=None if zone is None else '{"timezone": "%s"}' % zone,
    )


def _frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "ts": [pd.Timestamp("2026-02-27")],
            "tz": [pd.Timestamp(INSTANT)],
            "ep": [int(INSTANT.timestamp())],
            "ms": [int(INSTANT.timestamp() * 1000)],
            "d": [pd.Timestamp("2026-02-27")],
        }
    )


@pytest.fixture(autouse=True)
def _flag() -> Any:
    real = feature_flag_manager.is_feature_enabled
    with mock.patch.object(
        feature_flag_manager,
        "is_feature_enabled",
        lambda name: True if name == FEATURE_FLAG else real(name),
    ):
        yield


def _shown(table: SqlaTable, result_type: ChartDataResultType) -> dict[str, str]:
    """What the result type displays, through the real normalize + materialize."""
    base = QueryObject(datasource=table, columns=ALL, metrics=[], is_timeseries=False)
    prepare = {
        ChartDataResultType.SAMPLES: _prepare_samples_query,
        ChartDataResultType.DRILL_DETAIL: _prepare_drill_detail_query,
    }.get(result_type)
    query_obj = prepare(mock.MagicMock(), base) if prepare else base
    df = table.normalize_df(_frame(), query_obj)
    context = mock.MagicMock()
    context.get_data = lambda frame, _types: frame.astype(str).to_dict("records")
    context.result_type = result_type
    context.writes_file = False
    payload = {
        "df": df,
        "status": QueryStatus.SUCCESS,
        "applied_filter_columns": [],
        "rejected_filter_columns": [],
    }
    with (
        mock.patch(
            "superset.common.query_actions.extract_dataframe_dtypes", return_value=[]
        ),
        mock.patch("superset.common.query_actions._detect_currency", return_value=None),
    ):
        out = _materialize_full_payload(context, query_obj, payload)
    return out["data"][0]


@pytest.mark.parametrize(
    "result_type",
    [
        ChartDataResultType.SAMPLES,
        ChartDataResultType.DRILL_DETAIL,
        ChartDataResultType.FULL,
        ChartDataResultType.RESULTS,
        ChartDataResultType.POST_PROCESSED,
    ],
)
def test_samples_tz__all_storage_types_share_one_zone(
    result_type: ChartDataResultType,
) -> None:
    row = _shown(_table("America/New_York"), result_type)
    assert [row[c] for c in ("ts", "tz", "ep", "ms")] == [NEW_YORK_TEXT] * 4


def test_samples_tz__date_column_is_not_shifted() -> None:
    """A DATE has no instant, so a dataset zone must not move it.

    Asserted against the ZONELESS rendering rather than a literal. A literal
    pins pandas' string formatting, not the invariant: pandas 3 renders a
    midnight value as ``2026-02-27`` where pandas 2 rendered
    ``2026-02-27 00:00:00``, for every date column in the project and not only
    zoned ones. What must hold either way is that the zone does not move the
    value, which is what this compares.
    """
    zoned = _shown(_table("America/New_York"), ChartDataResultType.SAMPLES)
    zoneless = _shown(_table(None), ChartDataResultType.SAMPLES)

    assert zoned["d"] == zoneless["d"]
    assert zoned["d"].startswith("2026-02-27")

    # Control. Without this the equality above would also pass if the zone were
    # ignored everywhere, which is the opposite defect.
    assert zoned["ts"] != zoneless["ts"]
    assert zoned["ts"] == NEW_YORK_TEXT


def test_samples_tz__agrees_with_chart_for_the_same_instant() -> None:
    table = _table("America/New_York", main="ts")
    chart = table.normalize_df(
        _frame(),
        QueryObject(
            datasource=table,
            columns=ALL,
            granularity="ts",
            metrics=[],
            is_timeseries=False,
        ),
    )
    row = _shown(table, ChartDataResultType.SAMPLES)
    assert str(chart["ts"][0]) == row["ts"] == NEW_YORK_TEXT
    assert str(chart["ep"][0]) == row["ep"]


def _baseline(table: SqlaTable) -> tuple[dict[str, str], dict[str, str]]:
    """Samples output with and without the localizing step."""
    with_step = _shown(table, ChartDataResultType.SAMPLES)
    with mock.patch(
        "superset.common.query_actions._localize_row_level_temporal_columns",
        lambda _ds, _q, df: df,
    ):
        without_step = _shown(table, ChartDataResultType.SAMPLES)
    return with_step, without_step


def test_samples_tz__no_zone_is_byte_identical() -> None:
    with_step, without_step = _baseline(_table(None))
    assert with_step == without_step
    # and the step returns the very same frame, not a copy
    table = _table(None)
    query_obj = _prepare_samples_query(
        mock.MagicMock(),
        QueryObject(datasource=table, columns=ALL, metrics=[], is_timeseries=False),
    )
    df = _frame()
    assert _localize_row_level_temporal_columns(table, query_obj, df) is df


def test_samples_tz__unresolvable_zone_is_unchanged() -> None:
    with_step, without_step = _baseline(_table("Not/AZone"))
    assert with_step == without_step


@pytest.mark.parametrize(
    ("columns", "metrics", "localized"),
    [
        (["ts"], [], True),
        ([{"sqlExpression": "ts", "label": "ts", "expressionType": "SQL"}], [], True),
        # A metric or an expression can have the name of a column.
        (["country"], [{"sqlExpression": "MAX(ts)", "label": "ts"}], False),
        ([{"sqlExpression": "MAX(ts)", "label": "ts"}], [], False),
    ],
)
def test_only_a_selected_column_is_shown_in_the_zone(
    columns: list[Any], metrics: list[Any], localized: bool
) -> None:
    metrics = [{"expressionType": "SQL", **metric} for metric in metrics]
    table = _table("America/New_York")
    query = QueryObject(datasource=table, columns=columns, metrics=metrics)
    df = pd.DataFrame({"ts": [pd.Timestamp("2026-02-27")]})
    shown = _localize_row_level_temporal_columns(table, query, df)["ts"][0]
    assert str(shown) == (NEW_YORK_TEXT if localized else UTC_TEXT)

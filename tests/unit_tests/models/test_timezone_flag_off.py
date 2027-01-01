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
"""With the feature flag off, SQL and cache keys are those from before the feature."""

from datetime import datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
from flask import current_app
from pytest_mock import MockerFixture

from superset.common.query_context_processor import QueryContextProcessor
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.models.core import Database

pytestmark = pytest.mark.usefixtures("app_context")


@pytest.mark.parametrize(
    ("zone", "offset", "bucket", "since", "until"),
    [
        (None, 0, "ts", "2026-10-31 00:00:00", "2026-11-02 00:00:00"),
        (
            None,
            3,
            "ts + INTERVAL '3' HOUR",
            "2026-10-30 21:00:00",
            "2026-11-01 21:00:00",
        ),
        # Labels and bounds follow the zone, and hours are bucketed in UTC.
        (
            "America/New_York",
            3,
            "ts",
            "2026-10-31 04:00:00",
            "2026-11-02 05:00:00",
        ),
    ],
)
def test_sql_and_cache_key_do_not_change(
    mocker: MockerFixture,
    zone: str | None,
    offset: int,
    bucket: str,
    since: str,
    until: str,
) -> None:
    mocker.patch.dict(current_app.config, {"DATASET_TIMEZONE_DEFAULT": "Asia/Tokyo"})
    table = SqlaTable(
        id=1,
        table_name="events",
        columns=[TableColumn(column_name="ts", type="TIMESTAMP", is_dttm=True)],
        database=Database(database_name="d", sqlalchemy_uri="postgresql://h/d"),
        extra=f'{{"timezone": "{zone}"}}' if zone else None,
        offset=offset,
        changed_on=datetime(2026, 1, 1),
    )
    axis: Any = {
        "label": "x",
        "sqlExpression": "ts",
        "isColumnReference": True,
        "columnType": "BASE_AXIS",
        "timeGrain": "PT1H",
    }
    time_range: Any = {
        "col": "ts",
        "op": "TEMPORAL_RANGE",
        "val": "2026-10-31 : 2026-11-02",
    }
    query = QueryObject(
        datasource=table, columns=[axis], filters=[time_range], is_timeseries=False
    )
    sql = " ".join(table.get_query_str(query.to_dict()).split())
    select, where = sql.split(" FROM events WHERE ")
    assert select == f"SELECT DATE_TRUNC('hour', {bucket}) AS x"
    assert (
        where
        == " AND ".join(
            f"ts {op} TO_TIMESTAMP('{bound}.000000', 'YYYY-MM-DD HH24:MI:SS.US')"
            for op, bound in ((">=", since), ("<", until))
        )
        + ";"
    )

    mocker.patch(
        "superset.common.query_context_processor.security_manager", new=MagicMock()
    ).get_rls_cache_key.return_value = []
    processor: Any = MagicMock(_qc_datasource=table)
    assert QueryContextProcessor.query_cache_key(processor, query) == query.cache_key(
        datasource=table.uid,
        extra_cache_keys=table.get_extra_cache_keys(query.to_dict()),
        rls=[],
        changed_on=table.changed_on,
    )

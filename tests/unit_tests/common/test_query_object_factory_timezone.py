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
"""The query object factory reads relative ranges on the dataset's clock."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from unittest.mock import Mock

import pytest
from freezegun import freeze_time

from superset.common.chart_data import ChartDataResultType
from superset.common.query_object_factory import QueryObjectFactory
from superset.utils.temporal_semantics import resolve_temporal_semantics

pytestmark = pytest.mark.usefixtures("server_clock_is_utc")


# 02:00 UTC on the 16th is still the 15th in New York.
@freeze_time("2026-01-16 02:00:00")
@pytest.mark.parametrize(
    ("time_range", "zone", "expected"),
    [
        ("today : tomorrow", "America/New_York", datetime(2026, 1, 15)),
        ("today : tomorrow", None, datetime(2026, 1, 16)),
        ("Last day", "America/New_York", datetime(2026, 1, 14)),
        ("Last day", None, datetime(2026, 1, 15)),
        ("2026-01-01 : 2026-01-08", "America/New_York", datetime(2026, 1, 1)),
    ],
)
def test_relative_ranges_use_the_dataset_clock(
    app_context: None, time_range: str, zone: str | None, expected: datetime
) -> None:
    semantics = resolve_temporal_semantics(
        dataset_zone_name=zone, deployment_default=None, feature_enabled=True
    )
    datasource: Any = Mock(
        type="table",
        uid="1__table",
        columns=[],
        offset=0,
        temporal_semantics=semantics,
    )
    dao = Mock()
    dao.get_datasource.return_value = datasource
    factory = QueryObjectFactory({"ROW_LIMIT": 1000, "SAMPLES_ROW_LIMIT": 1000}, dao)
    query_object = factory.create(
        parent_result_type=ChartDataResultType.FULL,
        datasource={"id": 1, "type": "table"},
        time_range=time_range,
    )
    assert query_object.from_dttm == expected

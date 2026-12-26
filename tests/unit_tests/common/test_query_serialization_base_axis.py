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
from unittest.mock import MagicMock, patch

from superset.common.query_serialization import (
    load_serialized_query,
    serialize_query,
)
from superset.utils.core import chart_scopes_x_axis

BASE_AXIS = {"columnType": "BASE_AXIS", "sqlExpression": "ds", "label": "ds"}


def test_chart_scopes_x_axis_reads_any_query_or_drill_detail() -> None:
    assert chart_scopes_x_axis([{"columns": []}, {"columns": [BASE_AXIS]}])
    assert not chart_scopes_x_axis([{"columns": ["a"]}, {}])
    assert chart_scopes_x_axis([{"columns": []}], drill_detail=True)


def test_serialized_query_carries_the_chart_wide_base_axis_decision() -> None:
    query_context = MagicMock()
    query_context.cache_values = {
        "datasource": {"id": 1, "type": "table"},
        "queries": [{"columns": []}],
    }
    query_context.queries = [MagicMock(row_limit=1)]
    query_context.result_type = "full"
    query_context.result_format = "json"
    query_context.chart_has_base_axis = True
    query_context.limit_slice_id = None
    query_context.limit_dashboard_id = None
    payload = serialize_query(query_context, 0)
    assert payload["chart_has_base_axis"] is True

    with patch("superset.common.query_context_factory.QueryContextFactory") as factory:
        load_serialized_query(payload)
    assert factory.return_value.create.call_args.kwargs["chart_has_base_axis"] is True

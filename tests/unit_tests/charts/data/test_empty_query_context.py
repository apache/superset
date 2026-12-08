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
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from marshmallow import ValidationError

from superset.charts.schemas import ChartDataQueryContextSchema


def test_query_context_schema_accepts_empty_queries(app_context: Any) -> None:
    """
    Charts that compose other charts (deck.gl Multiple Layers) issue no
    query of their own: their buildQuery produces an empty ``queries``
    list and every layer is fetched client-side. The schema must accept
    that shape so the container chart can flow through /api/v1/chart/data,
    and the processor must return an empty result list for it.

    Also exercises the request-level ``async_mode`` / ``tab_id`` hints the async
    chart-data POST sends at the top level: the schema must accept and drop them
    (``tab_id`` in particular is read by the API via ``get_request_tab_id``), not
    reject ``tab_id`` as an unknown field — which would 400 every async request.
    """
    with patch(
        "superset.common.query_context_factory.DatasourceDAO.get_datasource",
        return_value=MagicMock(),
    ):
        query_context = ChartDataQueryContextSchema().load(
            {
                "datasource": {"id": 1, "type": "table"},
                "queries": [],
                "result_format": "json",
                "result_type": "full",
                "async_mode": True,
                "tab_id": "abc123",
            }
        )
    assert query_context.queries == []


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"datasource": {"id": 1, "type": "table"}},
        {"queries": []},
    ],
)
def test_query_context_schema_rejects_missing_required_fields(
    app_context: Any, payload: dict[str, Any]
) -> None:
    """
    A query-context payload without ``datasource`` or ``queries`` cannot build
    a QueryContext: the factory requires both as keyword-only arguments. The
    schema must reject such a payload with a ValidationError (HTTP 400 on
    POST /api/v1/chart/data) instead of letting the post_load hook raise a
    raw TypeError, which the endpoint surfaces as HTTP 500.
    """
    with pytest.raises(ValidationError):
        ChartDataQueryContextSchema().load(payload)


def test_query_context_schema_requires_datasource_type(app_context: Any) -> None:
    with pytest.raises(ValidationError) as excinfo:
        ChartDataQueryContextSchema().load({"datasource": {"id": 1}, "queries": []})

    assert excinfo.value.messages["datasource"]["type"] == [
        "Missing data for required field."
    ]


def test_query_context_schema_drops_async_read_back_marker(app_context: Any) -> None:
    """
    The async read-back marker is accepted and dropped before the QueryContext
    is built, so a marked read-back builds exactly the query context (and so
    the cache keys and response) of the same request without the marker.
    """
    payload = {
        "datasource": {"id": 1, "type": "table"},
        "queries": [{"columns": ["a"], "metrics": ["count"], "row_limit": 10}],
        "result_format": "json",
        "result_type": "full",
        "force": True,
        "force_nonce": "task-1",
    }
    factory = MagicMock()
    schema = ChartDataQueryContextSchema()
    schema.query_context_factory = factory

    schema.load(payload)
    schema.load({**payload, "async_read_back": True})

    plain, marked = factory.create.call_args_list
    assert "async_read_back" not in marked.kwargs
    assert marked == plain


def test_query_context_schema_rejects_non_boolean_async_read_back(
    app_context: Any,
) -> None:
    with pytest.raises(ValidationError) as excinfo:
        ChartDataQueryContextSchema().load(
            {
                "datasource": {"id": 1, "type": "table"},
                "queries": [],
                "async_read_back": "maybe",
            }
        )

    assert "async_read_back" in excinfo.value.messages

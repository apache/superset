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


def test_query_context_schema_rejects_datasource_without_type(
    app_context: Any,
) -> None:
    """
    A chart-data payload whose ``datasource`` names an ``id`` but no ``type``
    cannot be resolved: ``QueryContextFactory._convert_to_model`` reads
    ``datasource["type"]`` unconditionally. The schema must reject such a
    payload with a ValidationError (HTTP 400 on POST /api/v1/chart/data)
    instead of letting the post_load hook raise a raw KeyError, which the
    endpoint surfaces as HTTP 500.
    """
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=MagicMock(),
    ):
        with pytest.raises(ValidationError):
            ChartDataQueryContextSchema().load({"datasource": {"id": 1}, "queries": []})


def test_query_context_schema_rejects_query_datasource_without_type(
    app_context: Any,
) -> None:
    """
    The same rule applies to a per-query ``datasource`` override, which is
    nested through the same ``ChartDataDatasourceSchema``: a query-level
    datasource without ``type`` must be rejected with a ValidationError at
    load time instead of crashing during query-context construction.
    """
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=MagicMock(),
    ):
        with pytest.raises(ValidationError):
            ChartDataQueryContextSchema().load(
                {
                    "datasource": {"id": 1, "type": "table"},
                    "queries": [{"datasource": {"id": 2}}],
                }
            )


def test_query_context_schema_accepts_datasource_with_type(
    app_context: Any,
) -> None:
    """A datasource carrying both ``id`` and ``type`` keeps loading."""
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=MagicMock(),
    ):
        query_context = ChartDataQueryContextSchema().load(
            {"datasource": {"id": 1, "type": "table"}, "queries": []}
        )
    assert query_context.queries == []

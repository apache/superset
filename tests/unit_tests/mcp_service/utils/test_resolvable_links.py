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

"""Serialized MCP objects only carry links that resolve."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from superset.mcp_service.chart.schemas import serialize_chart_object
from superset.mcp_service.dataset.schemas import serialize_dataset_object

BASE = "http://bi.example.test"


@pytest.fixture(autouse=True)
def _base_url() -> object:
    with patch(
        "superset.mcp_service.utils.url_utils.get_superset_base_url",
        return_value=BASE,
    ):
        yield


def _chart(deleted_at: datetime | None) -> SimpleNamespace:
    return SimpleNamespace(
        id=11,
        slice_name="Revenue",
        viz_type="table",
        params="{}",
        query_context=None,
        description=None,
        deleted_at=deleted_at,
        tags=[],
        editors=[],
    )


@pytest.mark.parametrize(
    "deleted_at,expected",
    [(None, f"{BASE}/explore/?slice_id=11"), (datetime(2026, 1, 2), None)],
    ids=["live", "trashed"],
)
def test_trashed_chart_has_no_explore_link(
    app_context: None, deleted_at: datetime | None, expected: str | None
) -> None:
    chart = serialize_chart_object(_chart(deleted_at))

    assert chart is not None
    assert chart.url == expected


@pytest.mark.parametrize(
    "deleted_at,expected",
    [
        (None, f"{BASE}/explore/?datasource_type=table&datasource_id=21"),
        (datetime(2026, 1, 2), None),
    ],
    ids=["live", "trashed"],
)
def test_trashed_dataset_has_no_explore_link(
    app_context: None, deleted_at: datetime | None, expected: str | None
) -> None:
    dataset = SimpleNamespace(
        id=21,
        table_name="orders",
        deleted_at=deleted_at,
        columns=[],
        metrics=[],
        params=None,
        template_params=None,
        extra=None,
        tags=[],
        editors=[],
    )
    with (
        patch(
            "superset.mcp_service.dataset.schemas.get_superset_base_url",
            return_value=BASE,
            create=True,
        ),
        patch(
            "superset.mcp_service.utils.url_utils.get_superset_base_url",
            return_value=BASE,
        ),
    ):
        info = serialize_dataset_object(dataset)

    assert info is not None
    assert info.url == expected

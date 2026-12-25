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
"""The chart list fetches digest RLS filters only when it serializes digests."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from flask import Response
from flask_appbuilder.models.sqla.interface import SQLAInterface
from pytest_mock import MockerFixture

from superset.models.slice import Slice

DATASOURCE_COLUMNS = ["datasource_id", "datasource_type"]


@pytest.mark.parametrize(
    "rison,expected",
    [
        ({}, True),
        ({"columns": []}, True),
        ({"select_columns": []}, True),
        ({"columns": ["id", "slice_name", "viz_type"]}, False),
        ({"columns": ["id", "thumbnail_url"]}, True),
        ({"select_columns": ["id", *DATASOURCE_COLUMNS]}, False),
        ({"select_columns": ["thumbnail_url", *DATASOURCE_COLUMNS]}, True),
        # ``changed_on`` can be selected but is not a response column, and
        # ``bogus`` is neither: nothing is left, so the default schema is served
        ({"select_columns": ["changed_on"]}, True),
        ({"columns": ["bogus"]}, True),
        ({"columns": ["bogus", "id"]}, False),
        # ``select_columns`` wins when both are sent (FAB answers 400)
        ({"select_columns": ["id"], "columns": ["thumbnail_url"]}, False),
    ],
)
@pytest.mark.parametrize("viz_path", [False, True])
@pytest.mark.parametrize("fails", [False, True])
def test_list_request_scopes_thumbnail_url_flag(
    rison: dict[str, Any],
    expected: bool,
    viz_path: bool,
    fails: bool,
    mocker: MockerFixture,
) -> None:
    """The flag follows the response columns and never outlives the request."""
    from superset.charts import api as chart_api
    from superset.views.base_api import BaseSupersetModelRestApi

    observed: list[bool] = []

    def respond(self: Any, **kwargs: Any) -> Response:
        observed.append(chart_api._serializes_thumbnail_url.get())
        if fails:
            raise RuntimeError("mid-request")
        return Response("{}")

    mocker.patch.object(BaseSupersetModelRestApi, "get_list_headless", respond)
    api = object.__new__(chart_api.ChartRestApi)
    args = dict(rison)
    if viz_path:
        args.update(order_column="viz_type", viz_type_order=["table"])

    assert chart_api._serializes_thumbnail_url.get() is False
    if fails:
        with pytest.raises(RuntimeError):
            api.get_list_headless(rison=args)
    else:
        api.get_list_headless(rison=args)
    assert observed == [expected]
    assert chart_api._serializes_thumbnail_url.get() is False


def test_list_request_without_rison_serializes_thumbnail_url(
    mocker: MockerFixture,
) -> None:
    """A call with no parsed arguments serves the default schema."""
    from superset.charts import api as chart_api
    from superset.views.base_api import BaseSupersetModelRestApi

    observed: list[bool] = []

    def respond(self: Any, **kwargs: Any) -> Response:
        observed.append(chart_api._serializes_thumbnail_url.get())
        return Response("{}")

    mocker.patch.object(BaseSupersetModelRestApi, "get_list_headless", respond)
    object.__new__(chart_api.ChartRestApi).get_list_headless()
    assert observed == [True]


@pytest.mark.parametrize(
    "select_columns",
    [None, [], ["id"], ["id", "thumbnail_url"]],
)
@pytest.mark.parametrize("serializes", [False, True])
def test_query_prefetches_only_inside_a_list_request_with_thumbnail_url(
    select_columns: list[str] | None, serializes: bool, mocker: MockerFixture
) -> None:
    """``query`` follows the request flag, whatever ``select_columns`` holds."""
    from superset.charts import api as chart_api

    charts = [Slice(id=1), Slice(id=2)]
    other = MagicMock()
    mocker.patch.object(SQLAInterface, "query", return_value=(3, [*charts, other]))
    prefetch = mocker.patch.object(chart_api, "prefetch_chart_digest_rls")
    datamodel = object.__new__(chart_api.ChartSQLAInterface)

    token = chart_api._serializes_thumbnail_url.set(serializes)
    try:
        result = datamodel.query(select_columns=select_columns)
    finally:
        chart_api._serializes_thumbnail_url.reset(token)

    assert result == (3, [*charts, other])
    if serializes:
        prefetch.assert_called_once()
        # Only charts are handed over
        assert list(prefetch.call_args.args[0]) == charts
    else:
        prefetch.assert_not_called()

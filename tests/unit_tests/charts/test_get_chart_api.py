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
"""ChartRestApi.get error mapping."""

from typing import Any

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.exc import OperationalError

from superset.utils import json


@pytest.mark.parametrize("app", [{"FAB_API_SHOW_STACKTRACE": True}], indirect=True)
def test_get_chart_returns_typed_500_on_statement_timeout(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    """A `QueryCanceled` statement-timeout surfaces as `OperationalError`.

    Without `OperationalError` handling in `handle_metadata_db_error` this escaped
    as an unhandled 500 instead of a generic JSON 500. With
    FAB_API_SHOW_STACKTRACE on, `@safe`'s fallback would return the traceback
    (driver SQL included), so the generic body proves
    `handle_metadata_db_error` answered instead.
    """
    mocker.patch(
        "superset.charts.api.ChartDAO.get_by_id_or_uuid",
        side_effect=OperationalError(
            "SELECT 1", {}, Exception("canceling statement due to statement timeout")
        ),
    )

    response = client.get("/api/v1/chart/1")

    assert response.status_code == 500
    body = json.loads(response.data)
    assert body == {"message": "Fatal error"}  # no driver SQL/params leaked


def test_favorite_status_returns_typed_503_on_statement_timeout(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    """A `QueryCanceled` statement-timeout while filtering ``favorite_status``'s
    chart lookup (e.g. a slow row-level-access predicate) surfaces as
    `OperationalError`. It is a transient availability issue, not an
    unhandled 500.
    """
    mocker.patch(
        "superset.charts.api.ChartDAO.find_by_ids",
        side_effect=OperationalError(
            "SELECT 1", {}, Exception("canceling statement due to statement timeout")
        ),
    )

    response = client.get("/api/v1/chart/favorite_status/?q=(ids:!(1))")

    assert response.status_code == 503
    body = json.loads(response.data)
    assert "database error" in body["message"].lower()

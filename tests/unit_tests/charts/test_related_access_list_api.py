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
"""Route-level tests for the chart access-list related fields.

``GET /api/v1/chart/related/editors`` and ``.../viewers`` feed the pickers on
the chart properties form, so they require ``can_write`` on ``Chart``. The
check lives in ``BaseSupersetModelRestApi.ensure_access_list_write_access``,
which ``related`` calls before anything else.
"""

from typing import Any

import pytest
from pytest_mock import MockerFixture

from superset.extensions import security_manager


def _grant(mocker: MockerFixture, *, can_write_chart: bool) -> None:
    """Let the caller through ``@protect`` with or without chart write access."""

    def has_access(permission_name: str, view_name: str) -> bool:
        if (permission_name, view_name) == ("can_write", "Chart"):
            return can_write_chart
        return True

    mocker.patch(
        "flask_appbuilder.security.decorators.verify_jwt_in_request",
        return_value=True,
    )
    # The unit-test client is anonymous, so ``can_access`` asks
    # ``is_item_public``; ``@protect`` asks ``has_access``.
    mocker.patch.object(security_manager, "is_item_public", side_effect=has_access)
    mocker.patch.object(security_manager, "has_access", side_effect=has_access)


@pytest.mark.parametrize("column_name", ["editors", "viewers"])
def test_chart_access_list_related_requires_write_access(
    mocker: MockerFixture, client: Any, column_name: str
) -> None:
    """A caller who can read charts but not write them gets a 403."""
    _grant(mocker, can_write_chart=False)

    response = client.get(f"/api/v1/chart/related/{column_name}")

    assert response.status_code == 403


@pytest.mark.parametrize("column_name", ["editors", "viewers"])
def test_chart_access_list_related_allowed_with_write_access(
    mocker: MockerFixture, client: Any, column_name: str
) -> None:
    """The check is the only thing refusing the read-only caller."""
    _grant(mocker, can_write_chart=True)
    query = mocker.patch(
        "flask_appbuilder.models.sqla.interface.SQLAInterface.query",
        return_value=(0, []),
    )

    response = client.get(f"/api/v1/chart/related/{column_name}")

    assert response.status_code == 200
    assert response.json == {"count": 0, "result": []}
    query.assert_called_once()

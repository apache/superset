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

import pytest
from pytest_mock import MockerFixture

VIEW_ID = "00000000-0000-0000-0000-000000000001"


@pytest.mark.parametrize(
    ("query", "refresh_missing"),
    [("", False), ("?refresh=false", False), ("?refresh=true", True)],
)
def test_resolved_refreshes_missing_values_only_when_asked(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    query: str,
    refresh_missing: bool,
) -> None:
    """The default view check on load reads cached values; an apply may refresh."""
    command = mocker.patch(
        "superset.dashboards.saved_views.api.ResolveDashboardSavedViewCommand"
    )
    mocker.patch(
        "superset.dashboards.saved_views.api.serialize_resolved",
        return_value={"view": {}, "data_mask": {}, "skipped": []},
    )

    response = client.get(f"/api/v1/dashboard/1/saved_views/{VIEW_ID}/resolved{query}")

    assert response.status_code == 200
    assert command.call_args.kwargs == {"refresh_missing": refresh_missing}


def test_resolved_description_keeps_unconfirmed_values() -> None:
    """The OpenAPI text must not promise every missing value is dropped."""
    import yaml

    from superset.dashboards.saved_views.api import DashboardSavedViewRestApi

    docstring = DashboardSavedViewRestApi.get.__doc__ or ""
    spec = yaml.safe_load(docstring.split("---", 1)[1])
    description = " ".join(spec["get"]["description"].split())
    assert "the server confirms no longer exist" in description
    assert "a value whose absence cannot be confirmed is kept" in description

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

from superset.commands.dashboard.exceptions import DashboardInvalidError
from superset.commands.dashboard.time_range_limits import (
    UpdateDashboardTimeRangeLimitsCommand,
)
from superset.models.dashboard import Dashboard
from tests.fixtures.time_range_policy import span_policy


@pytest.mark.parametrize("stored", ['{"color_scheme": "x",}', "{broken"])
@pytest.mark.parametrize("policy", [None, span_policy(4)])
def test_unreadable_metadata_is_rejected_and_kept(
    mocker: MockerFixture, stored: str, policy: dict[str, Any] | None
) -> None:
    """Metadata that can't be parsed is refused, not replaced."""
    mocker.patch("superset.commands.dashboard.time_range_limits.security_manager")
    dashboard = Dashboard(json_metadata=stored)

    with pytest.raises(DashboardInvalidError) as excinfo:
        UpdateDashboardTimeRangeLimitsCommand(dashboard, policy).run()

    assert "json_metadata" in excinfo.value.normalized_messages()
    assert dashboard.json_metadata == stored

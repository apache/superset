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
"""``widgets_enabled``: the widget APIs and MCP tools follow WIDGETS or CANVAS."""

import pytest
from pytest_mock import MockerFixture

from superset.widgets.flags import widgets_enabled


@pytest.mark.parametrize(
    ("flags", "enabled"),
    [
        (set(), False),
        ({"WIDGETS"}, True),
        ({"CANVAS"}, True),
        ({"WIDGETS", "CANVAS"}, True),
    ],
    ids=["neither", "widgets", "canvas", "both"],
)
def test_widgets_follow_widgets_or_canvas(
    mocker: MockerFixture, flags: set[str], enabled: bool
) -> None:
    # Patched where the MCP config guards patch it, so both read one manager.
    manager = mocker.patch("superset.extensions.feature_flag_manager")
    manager.is_feature_enabled.side_effect = lambda flag: flag in flags

    assert widgets_enabled() is enabled

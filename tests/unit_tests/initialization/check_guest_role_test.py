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
"""Tests for SupersetAppInitializer.check_guest_role."""

import logging
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from superset.initialization import SupersetAppInitializer


def _check(config: dict[str, Any], *, embedded: bool = True) -> None:
    initializer = object.__new__(SupersetAppInitializer)
    initializer.config = config
    initializer.superset_app = MagicMock()
    with patch(
        "superset.initialization.feature_flag_manager.is_feature_enabled",
        return_value=embedded,
    ) as is_enabled:
        initializer.check_guest_role()
    is_enabled.assert_called_once_with("EMBEDDED_SUPERSET")


@pytest.mark.parametrize(
    "config",
    [
        {"GUEST_ROLE_NAME": "Admin"},
        {"GUEST_ROLE_NAME": "Owner", "AUTH_ROLE_ADMIN": "Owner"},
    ],
    ids=["default admin role", "renamed admin role"],
)
def test_warns_when_guests_get_the_admin_role(
    config: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="superset.initialization"):
        _check(config)  # warns, never exits

    assert "GUEST_ROLE_NAME is set to the" in caplog.text
    assert f"{config['GUEST_ROLE_NAME']} role" in caplog.text


@pytest.mark.parametrize(
    ("config", "embedded"),
    [
        ({"GUEST_ROLE_NAME": "Public"}, True),
        ({"GUEST_ROLE_NAME": "Admin", "AUTH_ROLE_ADMIN": "Owner"}, True),
        ({}, True),
        ({"GUEST_ROLE_NAME": "Admin"}, False),
    ],
    ids=["default guest role", "admin renamed", "unset", "embedding off"],
)
def test_quiet_otherwise(
    config: dict[str, Any], embedded: bool, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="superset.initialization"):
        _check(config, embedded=embedded)

    assert caplog.text == ""


def test_init_app_runs_the_check() -> None:
    """The check is wired into startup, after the feature flags are loaded."""
    initializer = object.__new__(SupersetAppInitializer)
    calls: list[str] = []
    for name in dir(SupersetAppInitializer):
        if name.startswith(("check_", "configure_", "setup_", "set_")) or name in (
            "pre_init",
            "post_init",
            "enable_profiling",
            "register_blueprints",
            "init_app_in_ctx",
        ):
            setattr(
                initializer,
                name,
                MagicMock(side_effect=lambda name=name: calls.append(name)),
            )
    initializer.superset_app = MagicMock()

    initializer.init_app()

    assert "check_guest_role" in calls
    assert calls.index("configure_feature_flags") < calls.index("check_guest_role")

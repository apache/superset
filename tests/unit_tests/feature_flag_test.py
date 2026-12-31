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
import logging
import re
from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from superset import is_feature_enabled


def dummy_is_feature_enabled(feature_flag_name: str, default: bool = True) -> bool:
    return True if feature_flag_name.startswith("True_") else default


def test_existing_feature_flags(mocker: MockerFixture) -> None:
    """
    Test that ``is_feature_enabled`` reads flags correctly.
    """
    mocker.patch.dict(
        "superset.extensions.feature_flag_manager._feature_flags",
        {"FOO": True},
        clear=True,
    )
    assert is_feature_enabled("FOO") is True


def test_nonexistent_feature_flags(mocker: MockerFixture) -> None:
    """
    Test that ``is_feature_enabled`` returns ``False`` when flag not set.
    """
    mocker.patch.dict(
        "superset.extensions.feature_flag_manager._feature_flags", {}, clear=True
    )
    assert is_feature_enabled("FOO") is False


def test_is_feature_enabled(mocker: MockerFixture) -> None:
    """
    Test ``_is_feature_enabled_func``.
    """
    mocker.patch.dict(
        "superset.extensions.feature_flag_manager._feature_flags",
        {"True_Flag1": False, "True_Flag2": True, "Flag3": False, "Flag4": True},
        clear=True,
    )
    mocker.patch(
        "superset.extensions.feature_flag_manager._is_feature_enabled_func",
        dummy_is_feature_enabled,
    )

    assert is_feature_enabled("True_Flag1") is True
    assert is_feature_enabled("True_Flag2") is True
    assert is_feature_enabled("Flag3") is False
    assert is_feature_enabled("Flag4") is True


def _make_app(feature_flags: dict[str, bool], get_func=None, is_func=None):
    """Minimal object exposing the config keys FeatureFlagManager.init_app reads."""

    class _App:
        config = {
            "GET_FEATURE_FLAGS_FUNC": get_func,
            "IS_FEATURE_ENABLED_FUNC": is_func,
            "DEFAULT_FEATURE_FLAGS": {},
            "FEATURE_FLAGS": feature_flags,
        }

    return _App()


def test_global_async_queries_force_enables_gtf() -> None:
    """GLOBAL_ASYNC_QUERIES force-enables GLOBAL_TASK_FRAMEWORK (async runs on GTF)."""
    from superset.utils.feature_flag_manager import FeatureFlagManager

    manager = FeatureFlagManager()
    manager.init_app(_make_app({"GLOBAL_ASYNC_QUERIES": True}))
    assert manager.is_feature_enabled("GLOBAL_TASK_FRAMEWORK") is True


def test_gtf_not_enabled_without_global_async_queries() -> None:
    from superset.utils.feature_flag_manager import FeatureFlagManager

    manager = FeatureFlagManager()
    manager.init_app(_make_app({"GLOBAL_ASYNC_QUERIES": False}))
    assert manager.is_feature_enabled("GLOBAL_TASK_FRAMEWORK") is False


def test_gaq_implies_gtf_via_is_feature_enabled_func() -> None:
    """The derived GAQ→GTF rule holds even when IS_FEATURE_ENABLED_FUNC resolves
    GAQ on but GTF off — otherwise async chart requests would schedule work that
    .schedule() rejects."""
    from superset.utils.feature_flag_manager import FeatureFlagManager

    def is_func(name: str, default: bool) -> bool:
        return name == "GLOBAL_ASYNC_QUERIES"  # GAQ on, everything else (GTF) off

    manager = FeatureFlagManager()
    manager.init_app(
        _make_app(
            {"GLOBAL_ASYNC_QUERIES": False, "GLOBAL_TASK_FRAMEWORK": False},
            is_func=is_func,
        )
    )
    assert manager.is_feature_enabled("GLOBAL_ASYNC_QUERIES") is True
    assert manager.is_feature_enabled("GLOBAL_TASK_FRAMEWORK") is True
    assert manager.get_feature_flags()["GLOBAL_TASK_FRAMEWORK"] is True


def test_gaq_implies_gtf_via_get_feature_flags_func() -> None:
    """Same derived rule when GET_FEATURE_FLAGS_FUNC returns GAQ on / GTF off."""
    from superset.utils.feature_flag_manager import FeatureFlagManager

    def get_func(defaults: dict[str, bool]) -> dict[str, bool]:
        return {"GLOBAL_ASYNC_QUERIES": True, "GLOBAL_TASK_FRAMEWORK": False}

    manager = FeatureFlagManager()
    manager.init_app(_make_app({}, get_func=get_func))
    assert manager.get_feature_flags()["GLOBAL_TASK_FRAMEWORK"] is True
    assert manager.is_feature_enabled("GLOBAL_TASK_FRAMEWORK") is True


def test_callback_gtf_stays_off_when_gaq_off() -> None:
    """The derived rule only fires when GAQ is on; it never turns GTF on otherwise."""
    from superset.utils.feature_flag_manager import FeatureFlagManager

    def is_func(name: str, default: bool) -> bool:
        return False  # everything off

    manager = FeatureFlagManager()
    manager.init_app(
        _make_app(
            {"GLOBAL_ASYNC_QUERIES": False, "GLOBAL_TASK_FRAMEWORK": False},
            is_func=is_func,
        )
    )
    assert manager.is_feature_enabled("GLOBAL_TASK_FRAMEWORK") is False


def test_ag_grid_table_enabled_by_default() -> None:
    """Table V2 (AG Grid) is registered out of the box. The legacy table stays
    registered alongside it, and setting the flag to False opts out."""
    from superset.config import DEFAULT_FEATURE_FLAGS

    assert DEFAULT_FEATURE_FLAGS["AG_GRID_TABLE_ENABLED"] is True


def _make_app_with_defaults(
    defaults: dict[str, bool], feature_flags: dict[str, bool]
) -> object:
    app = _make_app(feature_flags)
    app.config["DEFAULT_FEATURE_FLAGS"] = dict(defaults)
    return app


def test_unknown_feature_flag_logs_warning(caplog: pytest.LogCaptureFixture) -> None:
    """A FEATURE_FLAGS key missing from DEFAULT_FEATURE_FLAGS is reported once."""
    from superset.utils.feature_flag_manager import FeatureFlagManager

    manager = FeatureFlagManager()
    with caplog.at_level(logging.WARNING, "superset.utils.feature_flag_manager"):
        manager.init_app(
            _make_app_with_defaults(
                {"ALERT_REPORTS": False},
                {"ALERT_REPORTS": True, "ALERT_REPORTS_TAB": True, "ZZZ_TYPO": True},
            )
        )

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].args == ("ALERT_REPORTS_TAB, ZZZ_TYPO",)
    # The unknown keys are still passed through, so custom code reading them works.
    assert manager.is_feature_enabled("ALERT_REPORTS_TAB") is True


def test_known_feature_flags_do_not_warn(caplog: pytest.LogCaptureFixture) -> None:
    from superset.utils.feature_flag_manager import FeatureFlagManager

    manager = FeatureFlagManager()
    with caplog.at_level(logging.WARNING, "superset.utils.feature_flag_manager"):
        manager.init_app(
            _make_app_with_defaults(
                {"ALERT_REPORTS": False, "THUMBNAILS": False},
                {"ALERT_REPORTS": True},
            )
        )

    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


def test_flags_read_in_backend_are_known_defaults() -> None:
    """Every flag the backend checks by literal name is in DEFAULT_FEATURE_FLAGS,
    so setting it in FEATURE_FLAGS never triggers the unknown-flag warning."""
    from superset.config import DEFAULT_FEATURE_FLAGS

    superset_dir = Path(__file__).resolve().parents[2] / "superset"
    pattern = re.compile(r"is_feature_enabled\(\s*[\"']([A-Z0-9_]+)[\"']")
    used = {
        name
        for source in superset_dir.rglob("*.py")
        for name in pattern.findall(source.read_text(encoding="utf-8"))
    }

    assert used
    assert sorted(used - set(DEFAULT_FEATURE_FLAGS)) == []

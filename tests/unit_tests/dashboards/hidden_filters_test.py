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

"""Server-side rules for filters hidden from dashboard viewers."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask import g
from flask_login import AnonymousUserMixin

from superset.commands.dashboard.filter_state.get import GetFilterStateCommand
from superset.commands.dashboard.permalink.get import GetDashboardPermalinkCommand
from superset.commands.temporary_cache.parameters import CommandParameters
from superset.dashboards.hidden_filters import (
    fixed_filter_count,
    strip_hidden_from_data_mask,
    strip_hidden_from_filter_state,
    strip_viewer_hidden_from_permalink_value,
    user_can_edit_dashboard,
    viewer_hidden_filter_ids,
)
from superset.security.guest_token import GuestUser
from superset.utils import json

FLAG = "superset.is_feature_enabled"
CAN_EDIT = "superset.dashboards.hidden_filters.user_can_edit_dashboard"

HIDDEN: dict[str, Any] = {
    "id": "NATIVE_FILTER-hidden",
    "type": "NATIVE_FILTER",
    "name": "Region",
    "hidden": True,
    "defaultDataMask": {
        "filterState": {"value": ["EMEA"]},
        "extraFormData": {"filters": [{"col": "region", "op": "IN", "val": ["EMEA"]}]},
    },
}
VISIBLE: dict[str, Any] = {
    "id": "NATIVE_FILTER-visible",
    "type": "NATIVE_FILTER",
    "name": "Country",
    "defaultDataMask": {"filterState": {"value": None}, "extraFormData": {}},
}


def _dashboard(*filters: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        id=1,
        json_metadata=json.dumps({"native_filter_configuration": list(filters)}),
    )


def _guest() -> GuestUser:
    return GuestUser(
        token={"user": {}, "resources": [], "rls_rules": [], "iat": 1, "exp": 1},
        roles=[],
    )


# The editor rule is the dashboard page's ``dash_edit_perm``: an editor of the
# dashboard AND the ``can_write`` permission on ``Dashboard``. Only the
# permission primitives are stubbed, never the rule itself.


def _can_edit(
    user: Any, *, is_editor: bool, can_write: bool, admin: bool = False
) -> bool:
    from superset import security_manager

    g.user = user
    with (
        patch(FLAG, return_value=True),
        patch.object(security_manager, "is_editor", return_value=is_editor or admin),
        patch.object(
            security_manager,
            "can_access",
            side_effect=lambda perm, view: (
                can_write and (perm, view) == ("can_write", "Dashboard")
            ),
        ),
    ):
        return user_can_edit_dashboard(_dashboard())


@pytest.mark.parametrize(
    ("is_editor", "can_write", "admin", "expected"),
    [
        (True, False, False, False),  # owner without can_write on Dashboard
        (True, True, False, True),  # owner with can_write
        (False, True, False, False),  # can_write but not an owner
        (False, True, True, True),  # admin
    ],
)
def test_editor_rule_is_ownership_and_can_write(
    app_context: None, is_editor: bool, can_write: bool, admin: bool, expected: bool
) -> None:
    user = SimpleNamespace(is_anonymous=False, id=5, username="u")
    assert (
        _can_edit(user, is_editor=is_editor, can_write=can_write, admin=admin)
        is expected
    )


def test_guest_is_never_an_editor(app_context: None) -> None:
    assert _can_edit(_guest(), is_editor=True, can_write=True) is False


def test_anonymous_is_never_an_editor(app_context: None) -> None:
    assert _can_edit(AnonymousUserMixin(), is_editor=True, can_write=True) is False


def test_unresolvable_editorship_counts_as_viewer(app_context: None) -> None:
    from superset import security_manager

    g.user = SimpleNamespace(is_anonymous=False, id=5, username="u")
    with patch.object(security_manager, "is_editor", side_effect=RuntimeError):
        assert user_can_edit_dashboard(_dashboard()) is False


def test_viewer_hidden_ids_respect_flag_and_editorship() -> None:
    configs = [VISIBLE, HIDDEN]
    with patch(FLAG, return_value=True), patch(CAN_EDIT, return_value=False):
        assert viewer_hidden_filter_ids(object(), configs) == {HIDDEN["id"]}
    with patch(FLAG, return_value=True), patch(CAN_EDIT, return_value=True):
        assert viewer_hidden_filter_ids(object(), configs) == set()
    with patch(FLAG, return_value=False), patch(CAN_EDIT, return_value=False):
        assert viewer_hidden_filter_ids(object(), configs) == set()


def test_fixed_filter_count_counts_only_filters_with_a_value() -> None:
    empty = {**HIDDEN, "id": "NATIVE_FILTER-empty", "defaultDataMask": {}}
    state_only = {
        **HIDDEN,
        "id": "NATIVE_FILTER-value",
        "defaultDataMask": {"filterState": {"value": "x"}},
    }
    configs = [VISIBLE, HIDDEN, empty, state_only]
    with patch(FLAG, return_value=True), patch(CAN_EDIT, return_value=False):
        assert fixed_filter_count(object(), configs) == 1
    with patch(FLAG, return_value=True), patch(CAN_EDIT, return_value=True):
        assert fixed_filter_count(object(), configs) == 0
    with patch(FLAG, return_value=False), patch(CAN_EDIT, return_value=False):
        assert fixed_filter_count(object(), configs) == 0


def test_strip_data_mask_keeps_other_entries() -> None:
    mask = {HIDDEN["id"]: {"a": 1}, VISIBLE["id"]: {"b": 2}}
    assert strip_hidden_from_data_mask({HIDDEN["id"]}, mask) == {
        VISIBLE["id"]: {"b": 2}
    }
    assert strip_hidden_from_data_mask(set(), mask) is mask


# ---------------------------------------------------------------------------
# Permalink GET
# ---------------------------------------------------------------------------


def _permalink_value() -> dict[str, Any]:
    return {
        "dashboardId": "uuid",
        "state": {
            "dataMask": {
                HIDDEN["id"]: {"filterState": {"value": ["APAC"]}},
                VISIBLE["id"]: {"filterState": {"value": ["FR"]}},
            },
            "anchor": "TAB-1",
        },
    }


def _run_permalink(value: dict[str, Any], dashboard: SimpleNamespace) -> Any:
    with (
        patch(
            "superset.commands.dashboard.permalink.get.decode_permalink_id",
            return_value=1,
        ),
        patch(
            "superset.commands.dashboard.permalink.get.KeyValueDAO.get_value",
            return_value=value,
        ),
        patch(
            "superset.commands.dashboard.permalink.get.DashboardDAO.get_by_id_or_slug",
            return_value=dashboard,
        ),
    ):
        return GetDashboardPermalinkCommand("key").run()


@pytest.mark.parametrize(
    ("flag", "editor", "hydrated"),
    [(True, False, False), (True, True, True), (False, False, True)],
)
def test_permalink_get_strips_hidden_overrides_for_viewers(
    app_context: None, flag: bool, editor: bool, hydrated: bool
) -> None:
    value = _permalink_value()
    with patch(FLAG, return_value=flag), patch(CAN_EDIT, return_value=editor):
        result = _run_permalink(value, _dashboard(VISIBLE, HIDDEN))

    assert (HIDDEN["id"] in result["state"]["dataMask"]) is hydrated
    assert VISIBLE["id"] in result["state"]["dataMask"]
    assert result["state"]["anchor"] == "TAB-1"
    # The stored value is never mutated.
    assert HIDDEN["id"] in value["state"]["dataMask"]


def test_permalink_value_without_mask_is_returned_as_is() -> None:
    value = {"dashboardId": "uuid", "state": {"anchor": "x"}}
    with patch(FLAG, return_value=True), patch(CAN_EDIT, return_value=False):
        assert strip_viewer_hidden_from_permalink_value(_dashboard(HIDDEN), value) is (
            value
        )


# ---------------------------------------------------------------------------
# Filter state GET
# ---------------------------------------------------------------------------


def test_strip_filter_state_shapes() -> None:
    keyed = json.dumps({HIDDEN["id"]: {"x": 1}, VISIBLE["id"]: {"y": 2}})
    hidden = {HIDDEN["id"]}
    assert json.loads(strip_hidden_from_filter_state(hidden, keyed) or "") == {
        VISIBLE["id"]: {"y": 2}
    }
    single = json.dumps({"id": HIDDEN["id"], "extraFormData": {}})
    assert strip_hidden_from_filter_state(hidden, single) == "{}"
    assert strip_hidden_from_filter_state(hidden, "not json") == "not json"
    assert strip_hidden_from_filter_state(hidden, None) is None
    assert strip_hidden_from_filter_state(set(), keyed) == keyed


@pytest.mark.parametrize(
    ("flag", "editor", "hydrated"),
    [(True, False, False), (True, True, True), (False, False, True)],
)
def test_filter_state_get_strips_hidden_overrides_for_viewers(
    app_context: None, flag: bool, editor: bool, hydrated: bool
) -> None:
    raw = json.dumps({HIDDEN["id"]: {"x": 1}, VISIBLE["id"]: {"y": 2}})
    cache = MagicMock()
    cache.get.return_value = {"value": raw}
    params = CommandParameters(resource_id=1, key="k")
    with (
        patch(FLAG, return_value=flag),
        patch(CAN_EDIT, return_value=editor),
        patch(
            "superset.commands.dashboard.filter_state.get.check_access",
            return_value=_dashboard(VISIBLE, HIDDEN),
        ),
        patch(
            "superset.commands.dashboard.filter_state.get.cache_manager"
        ) as cache_manager,
    ):
        cache_manager.filter_state_cache = cache
        value = GetFilterStateCommand(params).get(params)

    assert (HIDDEN["id"] in json.loads(value or "{}")) is hydrated
    assert VISIBLE["id"] in json.loads(value or "{}")

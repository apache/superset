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

"""
Unit tests for hidden native filters in the dashboard MCP tools.

Covers:
- manage_native_filters: ``hidden`` on add and update, clearing it, ignoring
  it (with a warning) while HIDDEN_NATIVE_FILTERS is off, and its presence in
  the response summaries
- describe-dashboard output: editors see ``hidden`` flags, other users get
  hidden filters only as read-only ``fixed_filters``
- apply_dashboard_filters: only editors may set a hidden filter's value
- filter value discovery: hidden filters are unavailable to non-editors
"""

from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest
from fastmcp import Client

from superset.mcp_service.dashboard.filter_values import (
    validate_discovery_configuration,
)
from superset.mcp_service.dashboard.schemas import (
    _extract_native_filters,
    dashboard_serializer,
    GetDashboardInfoRequest,
    NativeFilterSummary,
)
from superset.utils import json

FLAG = "superset.is_feature_enabled"
CAN_EDIT_IN_HELPERS = "superset.dashboards.hidden_filters.user_can_edit_dashboard"
CAN_EDIT_IN_SCHEMAS = CAN_EDIT_IN_HELPERS
CAN_VIEW_DATA_MODEL = (
    "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata"
)
BASE_URL = "superset.mcp_service.dashboard.schemas.get_superset_base_url"
DAO_FIND_BY_ID = "superset.daos.dashboard.DashboardDAO.find_by_id"
DAO_GET = "superset.daos.dashboard.DashboardDAO.get_by_id_or_slug"
DATASET_FIND_BY_ID = "superset.daos.dataset.DatasetDAO.find_by_id"
UPDATE_COMMAND = (
    "superset.commands.dashboard.update.UpdateDashboardNativeFiltersCommand"
)
CREATE_PERMALINK = (
    "superset.mcp_service.dashboard.permalink.CreateDashboardPermalinkCommand"
)
GET_PERMALINK_MASK = (
    "superset.mcp_service.dashboard.tool.apply_dashboard_filters."
    "get_dashboard_permalink_data_mask"
)

VISIBLE_FILTER: dict[str, Any] = {
    "id": "NATIVE_FILTER-visible",
    "type": "NATIVE_FILTER",
    "filterType": "filter_select",
    "name": "Country",
    "description": "",
    "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
    "targets": [{"datasetId": 5, "column": {"name": "country"}}],
    "controlValues": {"multiSelect": True, "enableEmptyFilter": False},
    "defaultDataMask": {"filterState": {"value": None}, "extraFormData": {}},
    "cascadeParentIds": [],
}

HIDDEN_FILTER: dict[str, Any] = {
    **VISIBLE_FILTER,
    "id": "NATIVE_FILTER-hidden",
    "name": "Region",
    "targets": [{"datasetId": 5, "column": {"name": "region"}}],
    "defaultDataMask": {
        "filterState": {"value": ["EMEA"]},
        "extraFormData": {"filters": [{"col": "region", "op": "IN", "val": ["EMEA"]}]},
    },
    "hidden": True,
}

DIVIDER: dict[str, Any] = {
    "id": "NATIVE_FILTER_DIVIDER-1",
    "type": "DIVIDER",
    "title": "Geography",
    "description": "",
    "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
}


def _dashboard(
    filters: list[dict[str, Any]], chart_ids: list[int] | None = None
) -> Mock:
    dashboard = Mock()
    dashboard.id = 1
    dashboard.is_managed_externally = False
    dashboard.uuid = "8f2ab3c4-0000-4000-8000-000000000001"
    dashboard.slug = None
    dashboard.dashboard_title = "Test Dashboard"
    dashboard.json_metadata = json.dumps({"native_filter_configuration": filters})
    dashboard.slices = [Mock(id=i) for i in chart_ids or [10, 11]]
    return dashboard


def _mock_dataset() -> Mock:
    dataset = Mock()
    dataset.id = 5
    cols = []
    for name in ("region", "country"):
        col = Mock()
        col.column_name = name
        col.is_numeric = False
        cols.append(col)
    dataset.columns = cols
    dataset.metrics = []
    return dataset


def _mock_update_command(
    captured: dict[str, Any], current: list[dict[str, Any]]
) -> Callable[..., Mock]:
    """Mock the native filter update command, applying the payload like the DAO."""

    def factory(
        dashboard_id: int, payload: dict[str, Any], *, expected_metadata: str = ""
    ) -> Mock:
        captured["payload"] = payload
        command = Mock()

        def run() -> list[dict[str, Any]]:
            modified = payload.get("modified", [])
            result = [
                next((m for m in modified if m["id"] == conf["id"]), conf)
                for conf in current
            ]
            result += [m for m in modified if m["id"] not in {c["id"] for c in current}]
            return result

        command.run = run
        return command

    return factory


async def _manage(mcp_server: object, request: dict[str, Any]) -> dict[str, Any]:
    async with Client(mcp_server) as client:
        result = await client.call_tool("manage_native_filters", {"request": request})
        return json.loads(result.content[0].text)


async def _apply(mcp_server: object, request: dict[str, Any]) -> dict[str, Any]:
    async with Client(mcp_server) as client:
        result = await client.call_tool("apply_dashboard_filters", {"request": request})
        return json.loads(result.content[0].text)


def _permalink_factory(captured: dict[str, Any]) -> Callable[..., Mock]:
    def factory(dashboard_id: str, state: dict[str, Any]) -> Mock:
        captured["state"] = state
        command = Mock()
        command.run = lambda: "permakey"
        return command

    return factory


# ---------------------------------------------------------------------------
# manage_native_filters
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_add_hidden_filter_persists_flag_and_reports_it(
    mcp_server: object,
) -> None:
    captured: dict[str, Any] = {}
    with (
        patch(FLAG, return_value=True),
        patch(DAO_FIND_BY_ID, return_value=_dashboard([])),
        patch(DATASET_FIND_BY_ID, return_value=_mock_dataset()),
        patch(UPDATE_COMMAND, side_effect=_mock_update_command(captured, [])),
    ):
        data = await _manage(
            mcp_server,
            {
                "dashboard_id": 1,
                "add": [
                    {
                        "filter_type": "filter_select",
                        "name": "Region",
                        "dataset_id": 5,
                        "column": "region",
                        "default_value": ["EMEA"],
                        "hidden": True,
                    },
                    {"filter_type": "filter_time", "name": "Time", "hidden": False},
                ],
            },
        )

    assert data["error"] is None
    assert "warnings" not in data
    select_conf, time_conf = captured["payload"]["modified"]
    assert select_conf["hidden"] is True
    assert "hidden" not in time_conf
    assert [f.get("hidden", False) for f in data["filters"]] == [True, False]


@pytest.mark.asyncio
async def test_add_hidden_filter_is_silently_ignored_when_flag_off(
    mcp_server: object,
) -> None:
    captured: dict[str, Any] = {}
    with (
        patch(FLAG, return_value=False),
        patch(DAO_FIND_BY_ID, return_value=_dashboard([])),
        patch(UPDATE_COMMAND, side_effect=_mock_update_command(captured, [])),
    ):
        data = await _manage(
            mcp_server,
            {
                "dashboard_id": 1,
                "add": [{"filter_type": "filter_time", "name": "Time", "hidden": True}],
            },
        )

    assert data["error"] is None
    assert "hidden" not in captured["payload"]["modified"][0]
    assert "hidden" not in data["filters"][0]
    assert "warnings" not in data


@pytest.mark.asyncio
async def test_update_sets_and_clears_hidden(mcp_server: object) -> None:
    for requested, stored_before, expect_key in (
        (True, VISIBLE_FILTER, True),
        (False, HIDDEN_FILTER, False),
    ):
        captured: dict[str, Any] = {}
        current = [stored_before]
        with (
            patch(FLAG, return_value=True),
            patch(DAO_FIND_BY_ID, return_value=_dashboard(current)),
            patch(UPDATE_COMMAND, side_effect=_mock_update_command(captured, current)),
        ):
            data = await _manage(
                mcp_server,
                {
                    "dashboard_id": 1,
                    "update": [{"id": stored_before["id"], "hidden": requested}],
                },
            )

        assert data["error"] is None
        config = captured["payload"]["modified"][0]
        assert ("hidden" in config) is expect_key
        assert data["filters"][0].get("hidden", False) is requested
        assert config["name"] == stored_before["name"]


@pytest.mark.asyncio
async def test_update_without_hidden_keeps_stored_value(mcp_server: object) -> None:
    captured: dict[str, Any] = {}
    with (
        patch(FLAG, return_value=True),
        patch(DAO_FIND_BY_ID, return_value=_dashboard([HIDDEN_FILTER])),
        patch(
            UPDATE_COMMAND,
            side_effect=_mock_update_command(captured, [HIDDEN_FILTER]),
        ),
    ):
        data = await _manage(
            mcp_server,
            {
                "dashboard_id": 1,
                "update": [{"id": HIDDEN_FILTER["id"], "name": "Renamed"}],
            },
        )

    assert data["error"] is None
    assert captured["payload"]["modified"][0]["hidden"] is True
    assert data["filters"][0]["hidden"] is True


@pytest.mark.asyncio
async def test_update_hidden_flag_off_leaves_stored_value(
    mcp_server: object,
) -> None:
    captured: dict[str, Any] = {}
    with (
        patch(FLAG, return_value=False),
        patch(DAO_FIND_BY_ID, return_value=_dashboard([HIDDEN_FILTER])),
        patch(
            UPDATE_COMMAND,
            side_effect=_mock_update_command(captured, [HIDDEN_FILTER]),
        ),
    ):
        data = await _manage(
            mcp_server,
            {
                "dashboard_id": 1,
                "update": [{"id": HIDDEN_FILTER["id"], "hidden": False}],
            },
        )

    assert data["error"] is None
    assert captured["payload"]["modified"][0]["hidden"] is True
    assert "hidden" not in data["filters"][0]
    assert "warnings" not in data


@pytest.mark.asyncio
async def test_update_divider_cannot_be_hidden(mcp_server: object) -> None:
    with (
        patch(FLAG, return_value=True),
        patch(DAO_FIND_BY_ID, return_value=_dashboard([DIVIDER])),
        patch(UPDATE_COMMAND) as command,
    ):
        data = await _manage(
            mcp_server,
            {"dashboard_id": 1, "update": [{"id": DIVIDER["id"], "hidden": True}]},
        )

    assert "Dividers cannot be hidden" in data["error"]
    command.assert_not_called()


# ---------------------------------------------------------------------------
# Describing a dashboard
# ---------------------------------------------------------------------------


def _describe_dashboard() -> MagicMock:
    dashboard = MagicMock()
    dashboard.id = 1
    dashboard.dashboard_title = "Test Dashboard"
    dashboard.slug = None
    dashboard.url = "/dashboard/1/"
    dashboard.editors = []
    dashboard.slices = []
    dashboard.tags = []
    dashboard.embedded = []
    dashboard.uuid = None
    dashboard.position_json = None
    dashboard.description = None
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.external_url = None
    dashboard.published = True
    dashboard.is_managed_externally = False
    dashboard.created_on = None
    dashboard.changed_on = None
    dashboard.created_on_humanized = None
    dashboard.changed_on_humanized = None
    dashboard.json_metadata = json.dumps(
        {"native_filter_configuration": [VISIBLE_FILTER, HIDDEN_FILTER]}
    )
    return dashboard


def test_extract_native_filters_reports_hidden_only_when_flag_on() -> None:
    metadata = json.dumps(
        {"native_filter_configuration": [VISIBLE_FILTER, HIDDEN_FILTER, DIVIDER]}
    )
    with patch(FLAG, return_value=True):
        enabled = _extract_native_filters(metadata)
    with patch(FLAG, return_value=False):
        disabled = _extract_native_filters(metadata)

    assert [f.hidden for f in enabled] == [False, True, False]
    assert [f.hidden for f in disabled] == [False, False, False]


def _serialize(*, flag: bool, editor: bool, data_model: bool = True) -> dict[str, Any]:
    with (
        patch(FLAG, return_value=flag),
        patch(CAN_EDIT_IN_SCHEMAS, return_value=editor),
        patch(CAN_VIEW_DATA_MODEL, return_value=data_model),
        patch(BASE_URL, return_value="http://localhost:8088"),
    ):
        return dashboard_serializer(_describe_dashboard()).model_dump(mode="json")


def test_editor_sees_hidden_filters_flagged() -> None:
    data = _serialize(flag=True, editor=True)

    assert [(f["name"], f.get("hidden", False)) for f in data["native_filters"]] == [
        ("Country", False),
        ("Region", True),
    ]
    assert "fixed_filter_count" not in data


@pytest.mark.parametrize("data_model", [True, False])
def test_non_editor_learns_only_a_count_of_hidden_filters(data_model: bool) -> None:
    data = _serialize(flag=True, editor=False, data_model=data_model)

    assert [f["name"] for f in data["native_filters"]] == ["Country"]
    assert data["fixed_filter_count"] == 1
    serialized = json.dumps(data)
    for leaked in (HIDDEN_FILTER["id"], "Region", "region", "EMEA", "fixed_filters"):
        assert leaked not in serialized


def test_count_matches_the_filter_bar_and_skips_filters_narrowing_nothing() -> None:
    empty_hidden = {
        **HIDDEN_FILTER,
        "id": "NATIVE_FILTER-empty",
        "defaultDataMask": {"filterState": {"value": None}, "extraFormData": {}},
    }
    state_only_hidden = {
        **HIDDEN_FILTER,
        "id": "NATIVE_FILTER-state-only",
        "defaultDataMask": {"filterState": {"value": ["x"]}},
    }
    dashboard = _describe_dashboard()
    dashboard.json_metadata = json.dumps(
        {
            "native_filter_configuration": [
                VISIBLE_FILTER,
                HIDDEN_FILTER,
                empty_hidden,
                state_only_hidden,
            ]
        }
    )
    with (
        patch(FLAG, return_value=True),
        patch(CAN_EDIT_IN_SCHEMAS, return_value=False),
        patch(CAN_VIEW_DATA_MODEL, return_value=True),
        patch(BASE_URL, return_value="http://localhost:8088"),
    ):
        data = dashboard_serializer(dashboard).model_dump(mode="json")

    assert data["fixed_filter_count"] == 1
    assert [f["name"] for f in data["native_filters"]] == ["Country"]


def test_non_editor_cascade_parents_drop_hidden_filter_ids() -> None:
    child = {
        **VISIBLE_FILTER,
        "id": "NATIVE_FILTER-child",
        "name": "City",
        "cascadeParentIds": [HIDDEN_FILTER["id"], VISIBLE_FILTER["id"]],
    }
    dashboard = _describe_dashboard()
    dashboard.json_metadata = json.dumps(
        {"native_filter_configuration": [VISIBLE_FILTER, HIDDEN_FILTER, child]}
    )
    with (
        patch(FLAG, return_value=True),
        patch(CAN_EDIT_IN_SCHEMAS, return_value=False),
        patch(CAN_VIEW_DATA_MODEL, return_value=True),
        patch(BASE_URL, return_value="http://localhost:8088"),
    ):
        viewer = dashboard_serializer(dashboard)
    with (
        patch(FLAG, return_value=True),
        patch(CAN_EDIT_IN_SCHEMAS, return_value=True),
        patch(CAN_VIEW_DATA_MODEL, return_value=True),
        patch(BASE_URL, return_value="http://localhost:8088"),
    ):
        editor = dashboard_serializer(dashboard)

    assert viewer.native_filters[-1].cascade_parent_ids == [VISIBLE_FILTER["id"]]
    assert HIDDEN_FILTER["id"] in editor.native_filters[-1].cascade_parent_ids


def test_flag_off_lists_every_filter_as_adjustable() -> None:
    data = _serialize(flag=False, editor=False)

    assert [f["name"] for f in data["native_filters"]] == ["Country", "Region"]
    assert all("hidden" not in f for f in data["native_filters"])
    assert "fixed_filter_count" not in data
    assert "fixed_filters" not in data


def test_flag_off_dashboard_payload_has_no_new_keys() -> None:
    """With the flag off the payload keeps the pre-feature key set."""
    data = _serialize(flag=False, editor=True)
    assert set(data["native_filters"][0]) == {
        "id",
        "name",
        "filter_type",
        "targets",
        "cascade_parent_ids",
    }
    assert "fixed_filter_count" not in data


def test_summary_model_defaults_to_visible() -> None:
    assert NativeFilterSummary().hidden is False


# ---------------------------------------------------------------------------
# apply_dashboard_filters
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_non_editor_cannot_override_hidden_filter(mcp_server: object) -> None:
    with (
        patch(FLAG, return_value=True),
        patch(CAN_EDIT_IN_HELPERS, return_value=False),
        patch(DAO_GET, return_value=_dashboard([VISIBLE_FILTER, HIDDEN_FILTER])),
        patch(CREATE_PERMALINK) as create,
    ):
        by_name = await _apply(
            mcp_server,
            {
                "dashboard_id": 1,
                "filters": [{"filter_name_or_id": "region", "values": ["APAC"]}],
            },
        )
        by_id = await _apply(
            mcp_server,
            {
                "dashboard_id": 1,
                "filters": [
                    {"filter_name_or_id": HIDDEN_FILTER["id"], "values": ["APAC"]}
                ],
            },
        )

    for data in (by_name, by_id):
        assert data["permalink_key"] is None
        assert "No filter" in data["error"]
        assert "Region" not in data["error"]
        assert "hidden from you" not in data["error"]
        assert "(id=" + HIDDEN_FILTER["id"] not in data["error"]
    create.assert_not_called()


@pytest.mark.asyncio
async def test_unknown_filter_error_does_not_list_hidden_filters(
    mcp_server: object,
) -> None:
    with (
        patch(FLAG, return_value=True),
        patch(CAN_EDIT_IN_HELPERS, return_value=False),
        patch(DAO_GET, return_value=_dashboard([VISIBLE_FILTER, HIDDEN_FILTER])),
    ):
        data = await _apply(
            mcp_server,
            {
                "dashboard_id": 1,
                "filters": [{"filter_name_or_id": "Nope", "values": ["x"]}],
            },
        )

    assert "Country" in data["error"]
    assert "Region" not in data["error"]


@pytest.mark.asyncio
async def test_editor_can_override_hidden_filter(mcp_server: object) -> None:
    captured: dict[str, Any] = {}
    with (
        patch(FLAG, return_value=True),
        patch(CAN_EDIT_IN_HELPERS, return_value=True),
        patch(DAO_GET, return_value=_dashboard([HIDDEN_FILTER])),
        patch(CREATE_PERMALINK, side_effect=_permalink_factory(captured)),
        patch(
            "superset.mcp_service.dashboard.tool.apply_dashboard_filters."
            "_verified_select_data_mask",
            return_value=({"filterState": {"value": ["APAC"]}}, ["APAC"]),
        ),
    ):
        data = await _apply(
            mcp_server,
            {
                "dashboard_id": 1,
                "filters": [{"filter_name_or_id": "Region", "values": ["APAC"]}],
            },
        )

    assert data["error"] is None
    assert HIDDEN_FILTER["id"] in captured["state"]["dataMask"]


@pytest.mark.asyncio
async def test_flag_off_treats_stored_hidden_as_visible(mcp_server: object) -> None:
    captured: dict[str, Any] = {}
    with (
        patch(FLAG, return_value=False),
        patch(CAN_EDIT_IN_HELPERS, return_value=False),
        patch(DAO_GET, return_value=_dashboard([HIDDEN_FILTER])),
        patch(CREATE_PERMALINK, side_effect=_permalink_factory(captured)),
        patch(
            "superset.mcp_service.dashboard.tool.apply_dashboard_filters."
            "_verified_select_data_mask",
            return_value=({"filterState": {"value": ["APAC"]}}, ["APAC"]),
        ),
    ):
        data = await _apply(
            mcp_server,
            {
                "dashboard_id": 1,
                "filters": [{"filter_name_or_id": "Region", "values": ["APAC"]}],
            },
        )

    assert data["error"] is None
    assert HIDDEN_FILTER["id"] in captured["state"]["dataMask"]


@pytest.mark.asyncio
async def test_non_editor_base_permalink_drops_hidden_filter_entries(
    mcp_server: object,
) -> None:
    captured: dict[str, Any] = {}
    inherited = {
        HIDDEN_FILTER["id"]: {"filterState": {"value": ["APAC"]}},
        VISIBLE_FILTER["id"]: {"filterState": {"value": ["FR"]}},
    }
    with (
        patch(FLAG, return_value=True),
        patch(CAN_EDIT_IN_HELPERS, return_value=False),
        patch(DAO_GET, return_value=_dashboard([VISIBLE_FILTER, HIDDEN_FILTER])),
        patch(GET_PERMALINK_MASK, return_value=inherited),
        patch(CREATE_PERMALINK, side_effect=_permalink_factory(captured)),
        patch(
            "superset.mcp_service.dashboard.tool.apply_dashboard_filters."
            "_verified_select_data_mask",
            return_value=({"filterState": {"value": ["DE"]}}, ["DE"]),
        ),
    ):
        data = await _apply(
            mcp_server,
            {
                "dashboard_id": 1,
                "base_permalink_key": "base",
                "filters": [{"filter_name_or_id": "Country", "values": ["DE"]}],
            },
        )

    assert data["error"] is None
    assert set(captured["state"]["dataMask"]) == {VISIBLE_FILTER["id"]}


# ---------------------------------------------------------------------------
# Filter value discovery
# ---------------------------------------------------------------------------


def _discovery_request(filter_id: str) -> GetDashboardInfoRequest:
    return GetDashboardInfoRequest.model_validate(
        {
            "identifier": 1,
            "include_filter_values": True,
            "filter_value_requests": [{"filter_id": filter_id}],
        }
    )


def test_discovery_refuses_hidden_filter_for_non_editor() -> None:
    dashboard = _dashboard([VISIBLE_FILTER, HIDDEN_FILTER])
    with (
        patch(FLAG, return_value=True),
        patch(CAN_EDIT_IN_HELPERS, return_value=False),
        pytest.raises(ValueError, match="Unknown native filter ID"),
    ):
        validate_discovery_configuration(
            dashboard, _discovery_request(HIDDEN_FILTER["id"])
        )


def test_discovery_allows_hidden_filter_for_editor_and_when_flag_off() -> None:
    dashboard = _dashboard([VISIBLE_FILTER, HIDDEN_FILTER])
    with patch(FLAG, return_value=True), patch(CAN_EDIT_IN_HELPERS, return_value=True):
        validate_discovery_configuration(
            dashboard, _discovery_request(HIDDEN_FILTER["id"])
        )
    with (
        patch(FLAG, return_value=False),
        patch(CAN_EDIT_IN_HELPERS, return_value=False),
    ):
        validate_discovery_configuration(
            dashboard, _discovery_request(HIDDEN_FILTER["id"])
        )


# ---------------------------------------------------------------------------
# Permalink state
# ---------------------------------------------------------------------------


def _permalink_value() -> dict[str, Any]:
    return {
        "dashboardId": "8f2ab3c4-0000-4000-8000-000000000001",
        "state": {
            "dataMask": {
                HIDDEN_FILTER["id"]: {"filterState": {"value": ["APAC"]}},
                VISIBLE_FILTER["id"]: {"filterState": {"value": ["FR"]}},
            }
        },
    }


@pytest.mark.parametrize(
    ("flag", "editor", "keys"),
    [
        (True, False, {VISIBLE_FILTER["id"]}),
        (True, True, {VISIBLE_FILTER["id"], HIDDEN_FILTER["id"]}),
        (False, False, {VISIBLE_FILTER["id"], HIDDEN_FILTER["id"]}),
    ],
)
def test_permalink_state_omits_hidden_filters_for_viewers(
    app_context: None, flag: bool, editor: bool, keys: set[str]
) -> None:
    from superset.mcp_service.dashboard import permalink

    dashboard = _dashboard([VISIBLE_FILTER, HIDDEN_FILTER])
    with (
        patch(FLAG, return_value=flag),
        patch(CAN_EDIT_IN_HELPERS, return_value=editor),
        patch.object(permalink, "refresh_request_user_for_permalink_access"),
        patch(
            "superset.commands.dashboard.permalink.get.decode_permalink_id",
            return_value=1,
        ),
        patch(
            "superset.commands.dashboard.permalink.get.KeyValueDAO.get_value",
            return_value=_permalink_value(),
        ),
        patch(
            "superset.commands.dashboard.permalink.get.DashboardDAO.get_by_id_or_slug",
            return_value=dashboard,
        ),
        patch(
            "superset.mcp_service.dashboard.permalink.user_can_view_data_model_metadata",
            return_value=True,
        ),
    ):
        resolved = permalink.get_dashboard_permalink("key")
        assert resolved is not None
        key, value = resolved
        lookup: permalink.DashboardLookupResult[Any] = permalink.DashboardLookupResult(
            result=None,
            permalink_key=key,
            permalink_value=value,
            resolved_from_permalink=True,
        )
        state = permalink.get_matching_dashboard_permalink_state(
            lookup, dashboard.id, dashboard.uuid
        )
        mask = permalink.get_dashboard_permalink_data_mask(
            "key", dashboard.id, dashboard.uuid
        )

    assert state is not None
    state_mask = state.state["dataMask"]
    assert isinstance(state_mask, dict)
    assert set(state_mask) == keys
    assert isinstance(mask, dict)
    assert set(mask) == keys


# ---------------------------------------------------------------------------
# Flag-off parity: no new keys in any payload
# ---------------------------------------------------------------------------

NEW_KEYS = {"hidden", "fixed_filters", "fixed_filter_count"}


def _all_keys(payload: Any) -> set[str]:
    if isinstance(payload, dict):
        return set(payload) | {k for v in payload.values() for k in _all_keys(v)}
    if isinstance(payload, list):
        return {k for v in payload for k in _all_keys(v)}
    return set()


@pytest.mark.asyncio
async def test_manage_native_filters_flag_off_payload_has_no_new_keys(
    mcp_server: object,
) -> None:
    captured: dict[str, Any] = {}
    with (
        patch(FLAG, return_value=False),
        patch(DAO_FIND_BY_ID, return_value=_dashboard([HIDDEN_FILTER])),
        patch(
            UPDATE_COMMAND,
            side_effect=_mock_update_command(captured, [HIDDEN_FILTER]),
        ),
    ):
        data = await _manage(
            mcp_server,
            {
                "dashboard_id": 1,
                "update": [{"id": HIDDEN_FILTER["id"], "hidden": True}],
                "add": [{"filter_type": "filter_time", "name": "T", "hidden": True}],
            },
        )

    assert data["error"] is None
    assert not (_all_keys(data) & (NEW_KEYS | {"warnings"}))


@pytest.mark.asyncio
async def test_apply_dashboard_filters_flag_off_payload_has_no_new_keys(
    mcp_server: object,
) -> None:
    captured: dict[str, Any] = {}
    with (
        patch(FLAG, return_value=False),
        patch(DAO_GET, return_value=_dashboard([HIDDEN_FILTER])),
        patch(CREATE_PERMALINK, side_effect=_permalink_factory(captured)),
        patch(
            "superset.mcp_service.dashboard.tool.apply_dashboard_filters."
            "_verified_select_data_mask",
            return_value=({"filterState": {"value": ["APAC"]}}, ["APAC"]),
        ),
    ):
        data = await _apply(
            mcp_server,
            {
                "dashboard_id": 1,
                "filters": [{"filter_name_or_id": "Region", "values": ["APAC"]}],
            },
        )

    assert data["error"] is None
    assert not (_all_keys(data) & (NEW_KEYS | {"warnings"}))


def test_native_filter_value_summary_flag_off_shape() -> None:
    summary = NativeFilterSummary(id="a", name="n", filter_type="filter_select")
    assert set(summary.model_dump()) == {
        "id",
        "name",
        "filter_type",
        "targets",
        "cascade_parent_ids",
    }
    assert NativeFilterSummary(id="a", hidden=True).model_dump()["hidden"] is True

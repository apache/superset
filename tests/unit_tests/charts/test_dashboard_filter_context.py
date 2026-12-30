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
from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from superset.charts.data.dashboard_filter_context import (
    _extract_filter_extra_form_data,
    _find_chart_layout_item,
    _is_filter_in_scope_for_chart,
    _merge_extra_form_data,
    _validate_chart_on_dashboard,
    apply_dashboard_filter_context,
    apply_dashboard_warm_up_context,
    apply_warm_up_time_grain,
    DashboardFilterContext,
    DashboardFilterStatus,
    DORMANT_DURATION_TIME_GRAINS,
    get_dashboard_filter_context,
)
from superset.constants import TimeGrain
from superset.utils import json

CHART_TIME_RANGE = "2000-01-01 : 2005-01-01"
DASHBOARD_TIME_RANGE = "2005-01-01 : 2010-01-01"

SAMPLE_POSITION_JSON = {
    "ROOT_ID": {
        "id": "ROOT_ID",
        "type": "ROOT",
        "children": ["GRID_ID"],
    },
    "GRID_ID": {
        "id": "GRID_ID",
        "type": "GRID",
        "children": ["ROW-abc"],
        "parents": ["ROOT_ID"],
    },
    "ROW-abc": {
        "id": "ROW-abc",
        "type": "ROW",
        "children": ["CHART-xyz"],
        "parents": ["ROOT_ID", "GRID_ID"],
    },
    "CHART-xyz": {
        "id": "CHART-xyz",
        "type": "CHART",
        "meta": {"chartId": 10},
        "parents": ["ROOT_ID", "GRID_ID", "ROW-abc"],
    },
    "CHART-other": {
        "id": "CHART-other",
        "type": "CHART",
        "meta": {"chartId": 20},
        "parents": ["ROOT_ID", "GRID_ID", "ROW-abc"],
    },
}


def _make_filter(
    flt_id: str = "NATIVE_FILTER-1",
    name: str = "Region Filter",
    scope_root: list[str] | None = None,
    scope_excluded: list[int] | None = None,
    charts_in_scope: list[int] | None = None,
    default_value: list[str] | None = None,
    extra_form_data: dict[str, Any] | None = None,
    default_to_first_item: bool = False,
    target_column: str | None = "region",
    flt_type: str = "NATIVE_FILTER",
) -> dict[str, Any]:
    """Helper to build a native filter config dict for testing."""
    flt: dict[str, Any] = {
        "id": flt_id,
        "name": name,
        "type": flt_type,
        "filterType": "filter_select",
        "targets": [{"datasetId": 1, "column": {"name": target_column}}]
        if target_column
        else [],
        "scope": {
            "rootPath": scope_root or ["ROOT_ID"],
            "excluded": scope_excluded or [],
        },
        "controlValues": {
            "defaultToFirstItem": default_to_first_item,
            "multiSelect": True,
            "enableEmptyFilter": False,
        },
        "defaultDataMask": {},
    }
    if charts_in_scope is not None:
        flt["chartsInScope"] = charts_in_scope
    if default_value is not None:
        flt["defaultDataMask"]["filterState"] = {"value": default_value}
        if extra_form_data is None:
            extra_form_data = {
                "filters": [{"col": target_column, "op": "IN", "val": default_value}]
            }
    if extra_form_data is not None:
        flt["defaultDataMask"]["extraFormData"] = extra_form_data
    return flt


# --- _find_chart_layout_item ---


def test_find_chart_layout_item_found() -> None:
    result = _find_chart_layout_item(10, SAMPLE_POSITION_JSON)
    assert result is not None
    assert result["id"] == "CHART-xyz"
    assert result["meta"]["chartId"] == 10


def test_find_chart_layout_item_not_found() -> None:
    result = _find_chart_layout_item(999, SAMPLE_POSITION_JSON)
    assert result is None


def test_find_chart_layout_item_skips_non_dict_entries() -> None:
    position = {**SAMPLE_POSITION_JSON, "DASHBOARD_VERSION_KEY": "v2"}
    result = _find_chart_layout_item(10, position)
    assert result is not None


# --- _is_filter_in_scope_for_chart ---


def test_filter_in_scope_via_charts_in_scope() -> None:
    flt = _make_filter(charts_in_scope=[10, 20])
    assert _is_filter_in_scope_for_chart(flt, 10, SAMPLE_POSITION_JSON) is True


def test_filter_in_scope_ignores_stale_charts_in_scope() -> None:
    """
    Regression: a chart present in the layout and within scope.rootPath is in
    scope even when the (stale) chartsInScope cache omits it. chartsInScope is a
    denormalized cache the frontend recomputes from scope on load (persisted
    only on save).
    """
    flt = _make_filter(charts_in_scope=[20, 30], scope_root=["ROOT_ID"])
    assert _is_filter_in_scope_for_chart(flt, 10, SAMPLE_POSITION_JSON) is True


def test_filter_in_scope_ignores_empty_charts_in_scope() -> None:
    """
    An empty (stale) chartsInScope must not exclude a chart that scope.rootPath
    includes; scope is the source of truth.
    """
    flt = _make_filter(charts_in_scope=[], scope_root=["ROOT_ID"])
    assert _is_filter_in_scope_for_chart(flt, 10, SAMPLE_POSITION_JSON) is True


def test_filter_in_scope_via_root_path() -> None:
    flt = _make_filter(scope_root=["ROOT_ID"])
    assert _is_filter_in_scope_for_chart(flt, 10, SAMPLE_POSITION_JSON) is True


def test_filter_excluded_from_scope() -> None:
    flt = _make_filter(scope_root=["ROOT_ID"], scope_excluded=[10])
    assert _is_filter_in_scope_for_chart(flt, 10, SAMPLE_POSITION_JSON) is False


def test_filter_not_in_scope_different_root() -> None:
    flt = _make_filter(scope_root=["TABS-nonexistent"])
    assert _is_filter_in_scope_for_chart(flt, 10, SAMPLE_POSITION_JSON) is False


def test_filter_in_scope_chart_not_in_layout_whole_dashboard_scope() -> None:
    """Charts not in position_json receive whole-dashboard (ROOT_ID) filters."""
    flt = _make_filter(scope_root=["ROOT_ID"])
    assert _is_filter_in_scope_for_chart(flt, 999, SAMPLE_POSITION_JSON) is True


def test_filter_not_in_scope_chart_not_in_layout_tab_scope() -> None:
    """Charts not in position_json do not receive tab/section-specific filters."""
    flt = _make_filter(scope_root=["TAB-some-tab"])
    assert _is_filter_in_scope_for_chart(flt, 999, SAMPLE_POSITION_JSON) is False


def test_filter_not_in_scope_chart_not_in_layout_excluded() -> None:
    """Explicit exclusion is respected even when chart is not in layout."""
    flt = _make_filter(scope_root=["ROOT_ID"], scope_excluded=[999])
    assert _is_filter_in_scope_for_chart(flt, 999, SAMPLE_POSITION_JSON) is False


def test_filter_in_scope_stale_charts_in_scope_unpositioned_chart() -> None:
    """
    chartsInScope is a denormalized cache. When a chart is absent from both
    chartsInScope and position_json (added to the dashboard after the filter
    was saved), fall through to rootPath — a whole-dashboard filter applies.
    """
    flt = _make_filter(charts_in_scope=[10, 20], scope_root=["ROOT_ID"])
    assert _is_filter_in_scope_for_chart(flt, 999, SAMPLE_POSITION_JSON) is True


def test_filter_in_scope_chart_not_in_layout_empty_position_json() -> None:
    """With empty position_json, a root-scoped filter still applies."""
    flt = _make_filter(scope_root=["ROOT_ID"])
    assert _is_filter_in_scope_for_chart(flt, 999, {}) is True


# --- _extract_filter_extra_form_data ---


def test_extract_static_default_applied() -> None:
    flt = _make_filter(default_value=["US", "UK"])
    extra_form_data, status = _extract_filter_extra_form_data(flt)
    assert status == DashboardFilterStatus.APPLIED
    assert extra_form_data is not None
    assert extra_form_data["filters"][0]["val"] == ["US", "UK"]


def test_extract_default_to_first_item_not_applied() -> None:
    """defaultToFirstItem filters require a pre-query and cannot be applied."""
    flt = _make_filter(default_to_first_item=True)
    extra_form_data, status = _extract_filter_extra_form_data(flt)
    assert (
        status == DashboardFilterStatus.NOT_APPLIED_USES_DEFAULT_TO_FIRST_ITEM_PREQUERY
    )
    assert extra_form_data is None


def test_extract_no_default_value_not_applied() -> None:
    """Filters with no default are not applied, matching dashboard initial load."""
    flt = _make_filter()
    extra_form_data, status = _extract_filter_extra_form_data(flt)
    assert status == DashboardFilterStatus.NOT_APPLIED
    assert extra_form_data is None


def test_extract_default_to_first_item_overrides_static_default() -> None:
    """defaultToFirstItem takes precedence even when a static default exists."""
    flt = _make_filter(default_value=["US"], default_to_first_item=True)
    extra_form_data, status = _extract_filter_extra_form_data(flt)
    assert (
        status == DashboardFilterStatus.NOT_APPLIED_USES_DEFAULT_TO_FIRST_ITEM_PREQUERY
    )
    assert extra_form_data is None


def test_extract_filter_state_value_but_no_extra_form_data() -> None:
    """Edge case: filterState.value set but extraFormData not persisted."""
    flt = _make_filter()
    flt["defaultDataMask"] = {"filterState": {"value": ["US"]}}
    extra_form_data, status = _extract_filter_extra_form_data(flt)
    assert status == DashboardFilterStatus.NOT_APPLIED
    assert extra_form_data is None


# --- _merge_extra_form_data ---


def test_merge_extra_form_data_appends_filters() -> None:
    base = {"filters": [{"col": "a", "op": "IN", "val": ["x"]}]}
    new = {"filters": [{"col": "b", "op": "IN", "val": ["y"]}]}
    merged = _merge_extra_form_data(base, new)
    assert len(merged["filters"]) == 2


def test_merge_extra_form_data_overrides_scalars() -> None:
    base = {"time_range": "last week"}
    new = {"time_range": "last month"}
    merged = _merge_extra_form_data(base, new)
    assert merged["time_range"] == "last month"


def test_merge_extra_form_data_empty_inputs() -> None:
    assert _merge_extra_form_data({}, {}) == {}


def test_merge_extra_form_data_merges_custom_form_data_dicts() -> None:
    """custom_form_data is a dict; multiple filters' contributions are merged."""
    base = {"custom_form_data": {"groupby": ["col1"]}}
    new = {"custom_form_data": {"foo": "bar"}}
    merged = _merge_extra_form_data(base, new)
    assert merged["custom_form_data"] == {"groupby": ["col1"], "foo": "bar"}


# --- _get_filter_target_column ---


def test_target_column_from_dict() -> None:
    from superset.charts.data.dashboard_filter_context import _get_filter_target_column

    flt = _make_filter(target_column="country")
    assert _get_filter_target_column(flt) == "country"


def test_target_column_no_targets() -> None:
    from superset.charts.data.dashboard_filter_context import _get_filter_target_column

    flt = _make_filter(target_column=None)
    flt["targets"] = []
    assert _get_filter_target_column(flt) is None


# --- validate_chart_on_dashboard ---


def test_validate_chart_on_dashboard_success() -> None:
    dashboard = MagicMock()
    slice_obj = MagicMock()
    slice_obj.id = 10
    dashboard.slices = [slice_obj]
    _validate_chart_on_dashboard(dashboard, 10)


def test_validate_chart_on_dashboard_fails() -> None:
    dashboard = MagicMock()
    dashboard.id = 42
    slice_obj = MagicMock()
    slice_obj.id = 10
    dashboard.slices = [slice_obj]
    with pytest.raises(ValueError, match="not on dashboard"):
        _validate_chart_on_dashboard(dashboard, 999)


# --- DashboardFilterContext.to_dict ---


def test_dashboard_filter_context_to_dict() -> None:
    from superset.charts.data.dashboard_filter_context import DashboardFilterInfo

    ctx = DashboardFilterContext(
        extra_form_data={"filters": [{"col": "a", "op": "IN", "val": ["x"]}]},
        filters=[
            DashboardFilterInfo(
                id="f1",
                name="Filter 1",
                status=DashboardFilterStatus.APPLIED,
                column="a",
            ),
            DashboardFilterInfo(
                id="f2",
                name="Filter 2",
                status=DashboardFilterStatus.NOT_APPLIED,
            ),
        ],
    )
    result = ctx.to_dict()
    assert len(result["filters"]) == 2
    assert result["filters"][0]["status"] == "applied"
    assert result["filters"][0]["column"] == "a"
    assert result["filters"][1]["status"] == "not_applied"
    assert "column" not in result["filters"][1]


# --- get_dashboard_filter_context (integration with mocks) ---


@patch("superset.charts.data.dashboard_filter_context._check_dashboard_access")
@patch("superset.charts.data.dashboard_filter_context.db")
def test_get_dashboard_filter_context_dashboard_not_found(
    mock_db: MagicMock,
    mock_check_access: MagicMock,
) -> None:
    (
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value
    ) = None
    with pytest.raises(ValueError, match="not found"):
        get_dashboard_filter_context(dashboard_id=999, chart_id=10)


@patch("superset.charts.data.dashboard_filter_context._check_dashboard_access")
@patch("superset.charts.data.dashboard_filter_context.db")
def test_get_dashboard_filter_context_chart_not_on_dashboard(
    mock_db: MagicMock,
    mock_check_access: MagicMock,
) -> None:
    dashboard = MagicMock()
    dashboard.id = 42
    slice_obj = MagicMock()
    slice_obj.id = 20
    dashboard.slices = [slice_obj]
    dashboard.json_metadata = "{}"
    dashboard.position_json = "{}"
    (
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value
    ) = dashboard
    with pytest.raises(ValueError, match="not on dashboard"):
        get_dashboard_filter_context(dashboard_id=42, chart_id=10)


@patch("superset.charts.data.dashboard_filter_context._check_dashboard_access")
@patch("superset.charts.data.dashboard_filter_context.db")
def test_get_dashboard_filter_context_static_defaults(
    mock_db: MagicMock,
    mock_check_access: MagicMock,
) -> None:
    filter_config = [
        _make_filter(
            flt_id="f1",
            name="Region",
            scope_root=["ROOT_ID"],
            default_value=["US", "UK"],
            target_column="region",
        ),
    ]
    metadata = {"native_filter_configuration": filter_config}

    dashboard = MagicMock()
    dashboard.id = 1
    slice_obj = MagicMock()
    slice_obj.id = 10
    dashboard.slices = [slice_obj]
    dashboard.json_metadata = json.dumps(metadata)
    dashboard.position_json = json.dumps(SAMPLE_POSITION_JSON)
    (
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value
    ) = dashboard

    ctx = get_dashboard_filter_context(dashboard_id=1, chart_id=10)

    assert len(ctx.filters) == 1
    assert ctx.filters[0].status == DashboardFilterStatus.APPLIED
    assert ctx.filters[0].column == "region"
    assert len(ctx.extra_form_data.get("filters", [])) == 1
    assert ctx.extra_form_data["filters"][0]["val"] == ["US", "UK"]


@patch("superset.charts.data.dashboard_filter_context._check_dashboard_access")
@patch("superset.charts.data.dashboard_filter_context.db")
def test_get_dashboard_filter_context_mixed_filter_types(
    mock_db: MagicMock,
    mock_check_access: MagicMock,
) -> None:
    """Test with a mix of static, dynamic, and no-default filters."""
    filter_config = [
        _make_filter(
            flt_id="f1",
            name="Region",
            scope_root=["ROOT_ID"],
            default_value=["US"],
            target_column="region",
        ),
        _make_filter(
            flt_id="f2",
            name="City",
            scope_root=["ROOT_ID"],
            default_to_first_item=True,
            target_column="city",
        ),
        _make_filter(
            flt_id="f3",
            name="Status",
            scope_root=["ROOT_ID"],
            target_column="status",
        ),
    ]
    metadata = {"native_filter_configuration": filter_config}

    dashboard = MagicMock()
    dashboard.id = 1
    slice_obj = MagicMock()
    slice_obj.id = 10
    dashboard.slices = [slice_obj]
    dashboard.json_metadata = json.dumps(metadata)
    dashboard.position_json = json.dumps(SAMPLE_POSITION_JSON)
    (
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value
    ) = dashboard

    ctx = get_dashboard_filter_context(dashboard_id=1, chart_id=10)

    assert len(ctx.filters) == 3
    assert ctx.filters[0].status == DashboardFilterStatus.APPLIED
    assert (
        ctx.filters[1].status
        == DashboardFilterStatus.NOT_APPLIED_USES_DEFAULT_TO_FIRST_ITEM_PREQUERY
    )
    assert ctx.filters[2].status == DashboardFilterStatus.NOT_APPLIED

    # Only the static-default filter should contribute to extra_form_data
    assert len(ctx.extra_form_data.get("filters", [])) == 1


@patch("superset.charts.data.dashboard_filter_context._check_dashboard_access")
@patch("superset.charts.data.dashboard_filter_context.db")
def test_get_dashboard_filter_context_skips_dividers(
    mock_db: MagicMock,
    mock_check_access: MagicMock,
) -> None:
    filter_config = [
        {
            "id": "div-1",
            "type": "DIVIDER",
            "name": "Separator",
        },
        _make_filter(
            flt_id="f1",
            name="Region",
            scope_root=["ROOT_ID"],
            default_value=["US"],
            target_column="region",
        ),
    ]
    metadata = {"native_filter_configuration": filter_config}

    dashboard = MagicMock()
    dashboard.id = 1
    slice_obj = MagicMock()
    slice_obj.id = 10
    dashboard.slices = [slice_obj]
    dashboard.json_metadata = json.dumps(metadata)
    dashboard.position_json = json.dumps(SAMPLE_POSITION_JSON)
    (
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value
    ) = dashboard

    ctx = get_dashboard_filter_context(dashboard_id=1, chart_id=10)
    assert len(ctx.filters) == 1
    assert ctx.filters[0].name == "Region"


@patch("superset.charts.data.dashboard_filter_context._check_dashboard_access")
@patch("superset.charts.data.dashboard_filter_context.db")
def test_get_dashboard_filter_context_out_of_scope_filter_excluded(
    mock_db: MagicMock,
    mock_check_access: MagicMock,
) -> None:
    """Filters not in scope for the chart should be excluded."""
    filter_config = [
        _make_filter(
            flt_id="f1",
            name="In-scope",
            scope_root=["ROOT_ID"],
            default_value=["US"],
            target_column="region",
        ),
        _make_filter(
            flt_id="f2",
            name="Out-of-scope",
            scope_root=["TABS-nonexistent"],
            default_value=["active"],
            target_column="status",
        ),
    ]
    metadata = {"native_filter_configuration": filter_config}

    dashboard = MagicMock()
    dashboard.id = 1
    slice_obj = MagicMock()
    slice_obj.id = 10
    dashboard.slices = [slice_obj]
    dashboard.json_metadata = json.dumps(metadata)
    dashboard.position_json = json.dumps(SAMPLE_POSITION_JSON)
    (
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value
    ) = dashboard

    ctx = get_dashboard_filter_context(dashboard_id=1, chart_id=10)
    assert len(ctx.filters) == 1
    assert ctx.filters[0].id == "f1"


def _build_dashboard_mock(
    mock_db: MagicMock,
    filter_config: list[dict[str, Any]],
    chart_ids: list[int],
) -> MagicMock:
    """Wire a dashboard MagicMock with the given filters and chart ids."""
    metadata = {"native_filter_configuration": filter_config}
    dashboard = MagicMock()
    dashboard.id = 1
    dashboard.slices = [MagicMock(id=cid) for cid in chart_ids]
    dashboard.json_metadata = json.dumps(metadata)
    dashboard.position_json = json.dumps(SAMPLE_POSITION_JSON)
    (
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value
    ) = dashboard
    return dashboard


@patch("superset.charts.data.dashboard_filter_context._check_dashboard_access")
@patch("superset.charts.data.dashboard_filter_context.db")
def test_active_data_mask_overrides_default(
    mock_db: MagicMock,
    mock_check_access: MagicMock,
) -> None:
    """An active filter value replaces the saved default."""
    filter_config = [
        _make_filter(
            flt_id="f1",
            name="Region",
            scope_root=["ROOT_ID"],
            default_value=["US"],
            target_column="region",
        ),
    ]
    _build_dashboard_mock(mock_db, filter_config, [10])

    active_data_mask = {
        "f1": {
            "extraFormData": {
                "filters": [{"col": "region", "op": "IN", "val": ["FR", "DE"]}]
            }
        }
    }
    ctx = get_dashboard_filter_context(
        dashboard_id=1, chart_id=10, active_data_mask=active_data_mask
    )

    assert ctx.filters[0].status == DashboardFilterStatus.APPLIED
    assert ctx.extra_form_data["filters"][0]["val"] == ["FR", "DE"]


@patch("superset.charts.data.dashboard_filter_context._check_dashboard_access")
@patch("superset.charts.data.dashboard_filter_context.db")
def test_active_data_mask_empty_clears_default(
    mock_db: MagicMock,
    mock_check_access: MagicMock,
) -> None:
    """An empty active extraFormData clears the filter; the default is NOT used."""
    filter_config = [
        _make_filter(
            flt_id="f1",
            name="Region",
            scope_root=["ROOT_ID"],
            default_value=["US"],
            target_column="region",
        ),
    ]
    _build_dashboard_mock(mock_db, filter_config, [10])

    active_data_mask: dict[str, Any] = {"f1": {"extraFormData": {}}}
    ctx = get_dashboard_filter_context(
        dashboard_id=1, chart_id=10, active_data_mask=active_data_mask
    )

    assert ctx.filters[0].status == DashboardFilterStatus.NOT_APPLIED
    assert "filters" not in ctx.extra_form_data


@patch("superset.charts.data.dashboard_filter_context._check_dashboard_access")
@patch("superset.charts.data.dashboard_filter_context.db")
def test_active_data_mask_absent_filter_falls_back_to_default(
    mock_db: MagicMock,
    mock_check_access: MagicMock,
) -> None:
    """A filter not present in the mask keeps its saved default."""
    filter_config = [
        _make_filter(
            flt_id="f1",
            name="Region",
            scope_root=["ROOT_ID"],
            default_value=["US"],
            target_column="region",
        ),
    ]
    _build_dashboard_mock(mock_db, filter_config, [10])

    # Mask only references some other filter id
    active_data_mask: dict[str, Any] = {"f2": {"extraFormData": {"filters": []}}}
    ctx = get_dashboard_filter_context(
        dashboard_id=1, chart_id=10, active_data_mask=active_data_mask
    )

    assert ctx.filters[0].status == DashboardFilterStatus.APPLIED
    assert ctx.extra_form_data["filters"][0]["val"] == ["US"]


@patch("superset.charts.data.dashboard_filter_context._check_dashboard_access")
@patch("superset.charts.data.dashboard_filter_context.db")
def test_active_data_mask_applies_despite_default_to_first_item(
    mock_db: MagicMock,
    mock_check_access: MagicMock,
) -> None:
    """
    defaultToFirstItem filters cannot be resolved from saved config, but when the
    frontend supplies a concrete active value it is applied.
    """
    filter_config = [
        _make_filter(
            flt_id="f1",
            name="City",
            scope_root=["ROOT_ID"],
            default_to_first_item=True,
            target_column="city",
        ),
    ]
    _build_dashboard_mock(mock_db, filter_config, [10])

    active_data_mask = {
        "f1": {
            "extraFormData": {"filters": [{"col": "city", "op": "IN", "val": ["NYC"]}]}
        }
    }
    ctx = get_dashboard_filter_context(
        dashboard_id=1, chart_id=10, active_data_mask=active_data_mask
    )

    assert ctx.filters[0].status == DashboardFilterStatus.APPLIED
    assert ctx.extra_form_data["filters"][0]["val"] == ["NYC"]


@patch("superset.charts.data.dashboard_filter_context._check_dashboard_access")
@patch("superset.charts.data.dashboard_filter_context.db")
def test_active_data_mask_out_of_scope_filter_still_excluded(
    mock_db: MagicMock,
    mock_check_access: MagicMock,
) -> None:
    """An active value for an out-of-scope filter does not leak into the chart."""
    filter_config = [
        _make_filter(
            flt_id="f1",
            name="Out-of-scope",
            scope_root=["TABS-nonexistent"],
            target_column="status",
        ),
    ]
    _build_dashboard_mock(mock_db, filter_config, [10])

    active_data_mask = {
        "f1": {
            "extraFormData": {
                "filters": [{"col": "status", "op": "IN", "val": ["active"]}]
            }
        }
    }
    ctx = get_dashboard_filter_context(
        dashboard_id=1, chart_id=10, active_data_mask=active_data_mask
    )

    assert ctx.filters == []
    assert ctx.extra_form_data == {}


@patch("superset.charts.data.dashboard_filter_context._check_dashboard_access")
@patch("superset.charts.data.dashboard_filter_context.db")
def test_get_dashboard_filter_context_chart_not_in_layout_receives_root_filters(
    mock_db: MagicMock,
    mock_check_access: MagicMock,
) -> None:
    """
    Charts added to a dashboard via the Save Chart dialog exist in dashboard.slices
    but not in position_json. They should receive whole-dashboard filters and be
    excluded from tab/section-specific filters.
    """
    filter_config = [
        _make_filter(
            flt_id="f1",
            name="Region",
            scope_root=["ROOT_ID"],
            default_value=["US"],
            target_column="region",
        ),
        _make_filter(
            flt_id="f2",
            name="Tab filter",
            scope_root=["TAB-some-tab"],
            default_value=["active"],
            target_column="status",
        ),
    ]
    metadata = {"native_filter_configuration": filter_config}

    dashboard = MagicMock()
    dashboard.id = 1
    slice_obj = MagicMock()
    slice_obj.id = 42  # chart 42 is in slices but NOT in SAMPLE_POSITION_JSON
    dashboard.slices = [slice_obj]
    dashboard.json_metadata = json.dumps(metadata)
    dashboard.position_json = json.dumps(SAMPLE_POSITION_JSON)
    (
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value
    ) = dashboard

    ctx = get_dashboard_filter_context(dashboard_id=1, chart_id=42)

    # Only the whole-dashboard filter (ROOT_ID) applies; tab filter does not
    assert len(ctx.filters) == 1
    assert ctx.filters[0].id == "f1"
    assert ctx.filters[0].status == DashboardFilterStatus.APPLIED
    assert ctx.extra_form_data["filters"][0]["val"] == ["US"]


# --- apply_dashboard_filter_context: Time Range default ---


def test_apply_dashboard_filter_context_time_range_keeps_bounded_range() -> None:
    """A bounded saved range keeps its value and stays the chart's own predicate."""
    query_context: dict[str, Any] = {
        "queries": [
            {
                "time_range": CHART_TIME_RANGE,
                "filters": [
                    {"col": "ds", "op": "TEMPORAL_RANGE", "val": CHART_TIME_RANGE},
                    {"col": "gender", "op": "IN", "val": ["girl"]},
                ],
            }
        ]
    }

    apply_dashboard_filter_context(query_context, {"time_range": DASHBOARD_TIME_RANGE})

    assert query_context == {
        "queries": [
            {
                "time_range": DASHBOARD_TIME_RANGE,
                "filters": [
                    {"col": "ds", "op": "TEMPORAL_RANGE", "val": CHART_TIME_RANGE},
                    {"col": "gender", "op": "IN", "val": ["girl"]},
                ],
                "extra_form_data": {"time_range": DASHBOARD_TIME_RANGE},
            }
        ]
    }


def test_apply_dashboard_filter_context_time_range_marks_unbounded_range() -> None:
    """A saved "No filter" predicate keeps its value and is marked as
    dashboard-supplied."""
    query_context: dict[str, Any] = {
        "queries": [
            {
                "time_range": "No filter",
                "filters": [{"col": "ds", "op": "TEMPORAL_RANGE", "val": "No filter"}],
            }
        ]
    }

    apply_dashboard_filter_context(query_context, {"time_range": DASHBOARD_TIME_RANGE})

    assert query_context == {
        "queries": [
            {
                "time_range": DASHBOARD_TIME_RANGE,
                "filters": [
                    {
                        "col": "ds",
                        "op": "TEMPORAL_RANGE",
                        "val": "No filter",
                        "isExtra": True,
                    }
                ],
                "extra_form_data": {"time_range": DASHBOARD_TIME_RANGE},
            }
        ]
    }


def _base_axis(grain: str) -> dict[str, Any]:
    return {
        "columnType": "BASE_AXIS",
        "sqlExpression": "ds",
        "label": "ds",
        "expressionType": "SQL",
        "timeGrain": grain,
    }


def test_warm_up_time_grain_overrides_saved_grain_slots() -> None:
    """A query saved with a grain takes the default in extras, on the x-axis
    and in its forecast step."""
    query_context: dict[str, Any] = {
        "form_data": {"viz_type": "echarts_timeseries_line", "x_axis": "ds"},
        "queries": [
            {
                "columns": [_base_axis("P1D"), "gender"],
                "extras": {"time_grain_sqla": "P1D", "having": ""},
                "post_processing": [
                    {"operation": "pivot", "options": {"index": ["ds"]}},
                    {"operation": "prophet", "options": {"time_grain": "P1D"}},
                ],
            }
        ],
    }

    apply_warm_up_time_grain(query_context, "P1M")

    (query,) = query_context["queries"]
    assert query["extras"] == {"time_grain_sqla": "P1M", "having": ""}
    assert query["columns"] == [_base_axis("P1M"), "gender"]
    assert query["post_processing"][1]["options"]["time_grain"] == "P1M"
    assert query["post_processing"][0] == {
        "operation": "pivot",
        "options": {"index": ["ds"]},
    }


@pytest.mark.parametrize(
    "extras",
    [None, {}, {"time_grain_sqla": None}, {"time_grain_sqla": ""}],
)
def test_warm_up_time_grain_fills_query_saved_without_grain(
    extras: dict[str, Any] | None,
) -> None:
    """``buildQueryObject`` sends the dashboard's grain in extras whether or not
    the chart saved one (a Pie or Big Number, or an x-axis saved with Time Grain
    None), and ``normalizeTimeColumn`` copies it onto the x-axis."""
    ungrained_axis = {
        key: value for key, value in _base_axis("P1D").items() if key != "timeGrain"
    }
    query: dict[str, Any] = {"columns": [ungrained_axis, "gender"]}
    if extras is not None:
        query["extras"] = extras
    query_context: dict[str, Any] = {
        "form_data": {"viz_type": "echarts_timeseries_bar", "x_axis": "ds"},
        "queries": [query],
    }

    apply_warm_up_time_grain(query_context, "P1M")

    (query,) = query_context["queries"]
    assert query["extras"] == {"time_grain_sqla": "P1M"}
    assert query["columns"] == [_base_axis("P1M"), "gender"]


@pytest.mark.parametrize("extras", [None, {"time_grain_sqla": "P1D"}])
def test_warm_up_time_grain_keeps_calendar_heatmap_grain(
    extras: dict[str, Any] | None,
) -> None:
    """The Calendar Heatmap builder forces its grain from the subdomain
    granularity after the dashboard override, so its query stays as saved."""
    query: dict[str, Any] = {"columns": [], "is_timeseries": True}
    if extras is not None:
        query["extras"] = extras
    saved = json.loads(json.dumps(query))
    query_context: dict[str, Any] = {
        "form_data": {"viz_type": "cal_heatmap"},
        "queries": [query],
    }

    apply_warm_up_time_grain(query_context, "P1M")

    assert query_context["queries"] == [saved]


def test_dormant_duration_time_grains_match_unanchored_time_grains() -> None:
    """Warm-up recognizes every duration grain, excluding anchored weeks."""
    assert DORMANT_DURATION_TIME_GRAINS == {
        grain.value for grain in TimeGrain if "/" not in grain.value
    }


@pytest.mark.parametrize(
    "time_grain", ["P1M", "PT5S", "PT30S", "PT0.5H", "PT6H", "P0.25Y"]
)
def test_warm_up_time_grain_leaves_dormant_sunburst_grain_out(time_grain: str) -> None:
    """A Sunburst without a temporal level or time subject drops the grain."""
    query: dict[str, Any] = {"columns": ["gender", "state"]}
    saved = json.loads(json.dumps(query))
    query_context: dict[str, Any] = {
        "form_data": {
            "viz_type": "sunburst_v2",
            "temporal_columns_lookup": {"gender": False, "state": False},
        },
        "queries": [query],
    }

    apply_warm_up_time_grain(query_context, time_grain)

    assert query_context["queries"] == [saved]


def test_warm_up_time_grain_grains_sunburst_temporal_level() -> None:
    """A Sunburst grains its temporal levels as ``BASE_AXIS`` references."""
    query_context: dict[str, Any] = {
        "form_data": {
            "viz_type": "sunburst_v2",
            "temporal_columns_lookup": {"ds": True, "gender": False},
        },
        "queries": [{"columns": ["ds", "gender"]}],
    }

    apply_warm_up_time_grain(query_context, "P1M")

    (query,) = query_context["queries"]
    assert query["extras"] == {"time_grain_sqla": "P1M"}
    assert query["columns"] == [
        {**_base_axis("P1M"), "isColumnReference": True},
        "gender",
    ]


def test_warm_up_time_grain_keeps_sunburst_grain_with_time_column() -> None:
    """A Time Column default gives a Sunburst a time subject, so it keeps the
    grain even without a temporal level."""
    query_context: dict[str, Any] = {
        "form_data": {
            "viz_type": "sunburst_v2",
            "temporal_columns_lookup": {"gender": False},
        },
        "queries": [{"columns": ["gender"], "granularity": "ds"}],
    }

    apply_warm_up_time_grain(query_context, "P1M", granularity_sqla="ds")

    (query,) = query_context["queries"]
    assert query["extras"] == {"time_grain_sqla": "P1M"}
    assert query["columns"] == ["gender"]


@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table"])
@pytest.mark.parametrize(
    "time_grain", ["P1M", "PT5S", "PT30S", "PT0.5H", "PT6H", "P0.25Y"]
)
def test_warm_up_time_grain_omits_dormant_semantic_table_grain(
    viz_type: str,
    time_grain: str,
) -> None:
    """Table builders drop a duration grain from an aggregate semantic view query
    whose columns are all non-temporal, and keep it otherwise."""
    query_context: dict[str, Any] = {
        "datasource": {"id": 1, "type": "semantic_view"},
        "form_data": {
            "viz_type": viz_type,
            "query_mode": "aggregate",
            "temporal_columns_lookup": {"gender": False, "ds": True},
        },
        "queries": [
            {"columns": ["gender"], "extras": {"time_grain_sqla": "P1D"}},
            {"columns": ["gender", "ds"]},
        ],
    }

    apply_warm_up_time_grain(query_context, time_grain, viz_type=viz_type)

    dormant, temporal = query_context["queries"]
    assert dormant["extras"] == {}
    assert temporal["extras"] == {"time_grain_sqla": time_grain}


_MISSING = object()


@pytest.mark.parametrize("lookup", [_MISSING, None, "malformed", ["gender"]])
@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table"])
@pytest.mark.parametrize(
    "time_grain", ["P1M", "PT5S", "PT30S", "PT0.5H", "PT6H", "P0.25Y"]
)
def test_warm_up_time_grain_omits_dormant_grain_without_columns_or_lookup(
    viz_type: str,
    time_grain: str,
    lookup: Any,
) -> None:
    """``[].every(...)`` is true, so a query without columns loses a dormant grain
    even when the chart's temporal columns lookup is missing or malformed. A
    query with columns keeps it, as no column is known to be non-temporal."""
    form_data: dict[str, Any] = {"viz_type": viz_type, "query_mode": "aggregate"}
    if lookup is not _MISSING:
        form_data["temporal_columns_lookup"] = lookup
    query_context: dict[str, Any] = {
        "datasource": {"id": 1, "type": "semantic_view"},
        "form_data": form_data,
        "queries": [{"columns": []}, {"columns": ["gender"]}],
    }

    apply_warm_up_time_grain(query_context, time_grain, viz_type=viz_type)

    empty, with_columns = query_context["queries"]
    assert "time_grain_sqla" not in empty.get("extras", {})
    assert with_columns["extras"] == {"time_grain_sqla": time_grain}


def test_warm_up_time_grain_keeps_tree_table_grain_on_semantic_views() -> None:
    """A Table V2 in tree mode uses ``TreeTable/buildQuery``, which never runs
    ``omitDormantTimeGrain``, so it keeps the dashboard grain."""
    query_context: dict[str, Any] = {
        "datasource": {"id": 1, "type": "semantic_view"},
        "form_data": {
            "viz_type": "ag-grid-table",
            "query_mode": "tree",
            "temporal_columns_lookup": {"gender": False},
        },
        "queries": [{"columns": ["gender"]}],
    }

    apply_warm_up_time_grain(query_context, "P1M", viz_type="ag-grid-table")

    assert query_context["queries"][0]["extras"] == {"time_grain_sqla": "P1M"}


def test_warm_up_time_grain_omits_legacy_table_grain_in_tree_mode() -> None:
    """Only Table V2 routes ``query_mode: "tree"`` to ``TreeTable/buildQuery``.
    The legacy table's ``getQueryMode`` treats an unknown mode as aggregate, so
    a dormant grain is still dropped."""
    query_context: dict[str, Any] = {
        "datasource": {"id": 1, "type": "semantic_view"},
        "form_data": {
            "viz_type": "table",
            "query_mode": "tree",
            "temporal_columns_lookup": {"gender": False},
        },
        "queries": [{"columns": ["gender"]}],
    }

    apply_warm_up_time_grain(query_context, "P1M", viz_type="table")

    assert "time_grain_sqla" not in query_context["queries"][0].get("extras", {})


def test_warm_up_time_grain_keeps_table_grain_outside_semantic_views() -> None:
    """``omitDormantTimeGrain`` only runs on semantic views."""
    query_context: dict[str, Any] = {
        "datasource": {"id": 1, "type": "table"},
        "form_data": {
            "viz_type": "table",
            "temporal_columns_lookup": {"gender": False},
        },
        "queries": [{"columns": ["gender"]}],
    }

    apply_warm_up_time_grain(query_context, "P1M", viz_type="table")

    assert query_context["queries"][0]["extras"] == {"time_grain_sqla": "P1M"}


@pytest.mark.parametrize("viz_type", ["box_plot", "echarts_timeseries_line"])
@pytest.mark.parametrize("path", ["warmup", "dashboard", "saved", "slice", "excel"])
def test_saved_semantic_axis_wins_over_dashboard_grain(
    viz_type: str, path: str
) -> None:
    """A semantic reference with its own grain must agree with axis extras."""
    from superset.dashboards.excel_export.workbook import resolve_query_context
    from superset.models.slice import Slice
    from superset.semantic_layers.chart_types import pin_saved_chart_type

    axis: dict[str, Any] = {**_base_axis("P1D"), "isColumnReference": True}
    form: dict[str, Any] = {"viz_type": viz_type}
    if viz_type != "box_plot":
        form["x_axis"] = dict(axis)
    query: dict[str, Any] = {
        "columns": [axis],
        "extras": {
            "time_grain_sqla": "P1D" if path in {"dashboard", "warmup"} else "P1M"
        },
    }
    context: dict[str, Any] = {
        "datasource": {"type": "semantic_view", "id": 1},
        "form_data": form,
        "queries": [query],
    }
    if path == "warmup":
        apply_warm_up_time_grain(context, "P1M")
    elif path == "dashboard":
        apply_dashboard_filter_context(context, {"time_grain_sqla": "P1M"})
    elif path == "saved":
        form.pop("viz_type")
        pin_saved_chart_type(context, "semantic_view", viz_type)
        apply_dashboard_filter_context(context, {"time_grain_sqla": "P1M"})
    else:
        chart: Slice = Slice(
            viz_type=viz_type,
            datasource_type="semantic_view",
            query_context=json.dumps(context),
        )
        if path == "slice":
            factory: MagicMock = MagicMock()
            chart.query_context_factory = factory
            chart.get_query_context()
            query = factory.create.call_args.kwargs["queries"][0]
        else:
            form.pop("viz_type")
            chart.query_context = json.dumps(context)
            exported: dict[str, Any] | None = resolve_query_context(chart)
            assert exported
            apply_dashboard_filter_context(exported, {"time_grain_sqla": "P1M"})
            query = exported["queries"][0]
    assert query["columns"][0]["timeGrain"] == "P1D"
    assert query["extras"] == {"time_grain_sqla": "P1D"}


def test_dashboard_preserves_configured_iso_duration() -> None:
    """A supported duration need not be one of the built-in choices."""
    context: dict[str, Any] = {
        "datasource": {"type": "semantic_view", "id": 1},
        "form_data": {"viz_type": "box_plot"},
        "queries": [{"columns": [{**_base_axis("P2W"), "isColumnReference": True}]}],
    }
    apply_dashboard_filter_context(context, {"time_grain_sqla": "P1M"})
    assert context["queries"][0]["extras"] == {"time_grain_sqla": "P2W"}


def test_warm_up_time_grain_keeps_saved_axis_grain_for_box_plot() -> None:
    """Box Plot places the saved Time Grain control on its axis columns, so only
    extras take the dashboard's default."""
    query_context: dict[str, Any] = {
        "form_data": {"viz_type": "box_plot"},
        "queries": [
            {"columns": [_base_axis("P1D")], "extras": {"time_grain_sqla": "P1D"}}
        ],
    }

    apply_warm_up_time_grain(query_context, "P1M", viz_type="box_plot")

    (query,) = query_context["queries"]
    assert query["extras"] == {"time_grain_sqla": "P1M"}
    assert query["columns"] == [_base_axis("P1D")]


def test_warm_up_time_grain_keeps_forecast_grain_of_grained_x_axis() -> None:
    """A forecast uses the grain of an adhoc x-axis column ahead of extras."""
    query_context: dict[str, Any] = {
        "form_data": {"x_axis": _base_axis("P1W")},
        "queries": [
            {
                "columns": [_base_axis("P1W")],
                "extras": {"time_grain_sqla": "P1D"},
                "post_processing": [
                    {"operation": "prophet", "options": {"time_grain": "P1W"}}
                ],
            }
        ],
    }

    apply_warm_up_time_grain(query_context, "P1M")

    (query,) = query_context["queries"]
    assert query["extras"] == {"time_grain_sqla": "P1M"}
    # ``normalizeTimeColumn`` spreads the adhoc x-axis over the extras grain.
    assert query["columns"] == [_base_axis("P1W")]
    assert query["post_processing"][0]["options"]["time_grain"] == "P1W"


def test_dashboard_warm_up_context_prepends_filters_to_every_query() -> None:
    """Dashboard clauses precede each query's saved filters, marked as the
    dashboard sends them, without the private literal flag."""
    saved = {"col": "state", "op": "==", "val": "CA"}
    literal = {"col": "country", "op": "IN", "val": "France", "is_literal": True}
    ordinary = {"col": "city", "op": "IN", "val": ["Paris"]}
    query_context: dict[str, Any] = {
        "queries": [{"filters": [saved]}, {}, "malformed"],
    }

    apply_dashboard_warm_up_context(query_context, [literal, ordinary], {})

    first, second, malformed = query_context["queries"]
    expected = [
        {"col": "country", "op": "IN", "val": "France", "isExtra": True},
        {**ordinary, "isExtra": True},
    ]
    assert first["filters"] == [*expected, saved]
    assert second["filters"] == expected
    assert first["filters"][0] is not second["filters"][0]
    assert malformed == "malformed"
    assert literal["is_literal"] is True
    assert "isExtra" not in ordinary


def test_dashboard_warm_up_context_applies_overrides() -> None:
    """Regular overrides take the shared path, the Time Grain the warm-up one,
    and the overrides mapping is left unchanged."""
    query_context: dict[str, Any] = {
        "queries": [
            {
                "columns": [_base_axis("P1D")],
                "extras": {"time_grain_sqla": "P1D"},
                "granularity": "ds",
            },
            {"columns": ["ds"], "granularity": "ds"},
        ],
    }
    overrides = {"time_grain_sqla": "P1Y", "granularity_sqla": "other_ds"}

    apply_dashboard_warm_up_context(query_context, [], overrides)

    grained, ungrained = query_context["queries"]
    assert grained["extras"] == {"time_grain_sqla": "P1Y"}
    assert grained["columns"] == [_base_axis("P1Y")]
    assert grained["granularity"] == "other_ds"
    assert ungrained["extras"] == {"time_grain_sqla": "P1Y"}
    assert ungrained["granularity"] == "other_ds"
    assert overrides == {"time_grain_sqla": "P1Y", "granularity_sqla": "other_ds"}


def test_dashboard_warm_up_context_tree_table_ignores_time_column() -> None:
    """A Table V2 in tree mode clears granularity, so it keeps no Time Column
    default."""
    query_context: dict[str, Any] = {
        "form_data": {"viz_type": "ag-grid-table", "query_mode": "tree"},
        "queries": [{"columns": ["id"]}],
    }

    apply_dashboard_warm_up_context(
        query_context, [], {"granularity_sqla": "ds", "time_grain_sqla": "P1M"}
    )

    (query,) = query_context["queries"]
    assert "granularity" not in query
    assert query["extras"] == {"time_grain_sqla": "P1M"}


@patch("superset.charts.data.dashboard_filter_context._check_dashboard_access")
@patch("superset.charts.data.dashboard_filter_context.db")
def test_get_dashboard_filter_context_accepts_null_native_filters(
    mock_db: MagicMock,
    mock_check_access: MagicMock,
) -> None:
    """A null filter list applies no filters to the chart."""
    slice_obj = MagicMock()
    slice_obj.id = 10
    dashboard = MagicMock()
    dashboard.slices = [slice_obj]
    dashboard.json_metadata = json.dumps({"native_filter_configuration": None})
    dashboard.position_json = "{}"
    (
        mock_db.session.query.return_value.filter_by.return_value.one_or_none.return_value
    ) = dashboard

    context = get_dashboard_filter_context(dashboard_id=42, chart_id=10)

    assert context.filters == []
    assert context.extra_form_data == {}

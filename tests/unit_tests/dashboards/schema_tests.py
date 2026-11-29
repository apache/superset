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
from marshmallow import ValidationError
from pytest_mock import MockerFixture

from superset.dashboards.permalink.schemas import DashboardPermalinkStateSchema
from superset.dashboards.schemas import (
    DashboardCopySchema,
    DashboardDatasetSchema,
    DashboardGetResponseSchema,
    DashboardPostSchema,
    DashboardPutSchema,
    ImportV1DashboardSchema,
)
from superset.utils import json

GUEST_RESTRICTED_FIELDS = [
    "editors",
    "database",
    "sql",
    "select_star",
    "perm",
    "edit_url",
    "fetch_values_predicate",
    "template_params",
]


def _dataset_payload() -> dict[str, Any]:
    return {
        "id": 1,
        "database": {"id": 1, "name": "test_db"},
        "editors": [{"id": 1, "label": "Admin", "type": 1}],
        "sql": "SELECT 1",
        "select_star": "SELECT * FROM t",
        "perm": "[db].[table]",
        "edit_url": "/edit/1",
        "fetch_values_predicate": "1 = 1",
        "template_params": "{}",
        "table_name": "t",
    }


def test_dashboard_dataset_guest_filtering(mocker: MockerFixture) -> None:
    """Guest users should not receive sensitive dataset fields."""
    mocker.patch(
        "superset.dashboards.schemas.security_manager.is_guest_user",
        return_value=True,
    )
    result = DashboardDatasetSchema().dump(_dataset_payload())
    for field in GUEST_RESTRICTED_FIELDS:
        assert field not in result, f"{field} should be removed for guest users"
    assert result["table_name"] == "t"


def test_dashboard_dataset_non_guest_keeps_fields(mocker: MockerFixture) -> None:
    """Non-guest users keep the sensitive dataset fields."""
    mocker.patch(
        "superset.dashboards.schemas.security_manager.is_guest_user",
        return_value=False,
    )
    result = DashboardDatasetSchema().dump(_dataset_payload())
    assert result["sql"] == "SELECT 1"
    assert result["perm"] == "[db].[table]"
    assert "database" in result


def test_dashboard_external_url_accepts_https() -> None:
    """A valid https external_url is accepted."""
    schema = DashboardPostSchema()
    result = schema.load(
        {
            "dashboard_title": "test",
            "external_url": "https://example.com/managed",
        }
    )
    assert result["external_url"] == "https://example.com/managed"


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
    ],
)
def test_dashboard_external_url_rejects_non_http(url: str) -> None:
    """external_url rejects non-http(s) schemes."""
    schema = DashboardPostSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load({"dashboard_title": "test", "external_url": url})
    assert "external_url" in exc_info.value.messages


@pytest.mark.parametrize(
    "css",
    [
        "",
        ".header { color: red; font-weight: bold; }",
        "div { background: url('/static/assets/images/bg.png') no-repeat; }",
        "div { background: url(data:image/png;base64,iVBORw0KGgo=); }",
        "a { color: #fff; } /* link to https://example.com is fine */",
    ],
)
def test_dashboard_css_accepts_legitimate_styles(css: str) -> None:
    """Ordinary CSS, including image url() references, is accepted."""
    schema = DashboardPostSchema()
    result = schema.load({"dashboard_title": "test", "css": css})
    assert result["css"] == css


@pytest.mark.parametrize(
    "css",
    [
        "div { width: expression(alert(1)); }",
        "div { background: url(javascript:alert(1)); }",
        "body { background: url( 'javascript:alert(1)' ); }",
        "@import url('https://evil.example.com/x.css');",
        "a { content: 'javascript:alert(1)'; }",
        "div { behavior: url(vbscript:msgbox(1)); }",
    ],
)
def test_dashboard_css_rejects_dangerous_constructs(css: str) -> None:
    """Custom CSS with script-ish constructs is rejected on input."""
    schema = DashboardPostSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load({"dashboard_title": "test", "css": css})
    assert "css" in exc_info.value.messages


def test_dashboard_put_schema_does_not_validate_css() -> None:
    """The PUT schema deliberately does not validate css.

    A dashboard PUT resends the full object on every save (renaming, moving
    a chart, editing a filter), so a schema-level validator here would
    re-reject a dashboard's existing css on any unrelated edit. Enforcement
    moved to ``UpdateDashboardCommand``, which only validates css when it's
    actually changing -- see ``tests/unit_tests/commands/dashboard/update_test.py``.
    """
    schema = DashboardPutSchema()
    result = schema.load({"css": "div { width: expression(alert(1)); }"})
    assert result["css"] == "div { width: expression(alert(1)); }"


def test_dashboard_copy_css_rejects_dangerous_constructs() -> None:
    """The Copy schema applies the same CSS hardening."""
    schema = DashboardCopySchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load(
            {
                "json_metadata": "{}",
                "css": "div { width: expression(alert(1)); }",
            }
        )
    assert "css" in exc_info.value.messages


def test_dashboard_import_css_rejects_dangerous_constructs() -> None:
    """Dashboard import applies the same CSS hardening as create/update.

    A bundle import bypassing this check would let ``@import``-laden css
    reach the database (and execute at render, since the css is injected
    into the page unsanitised) despite the API paths blocking it.
    """
    schema = ImportV1DashboardSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load(
            {
                "dashboard_title": "test",
                "uuid": "3e1a1c0e-8b9d-4b0d-9b1e-6c9b1c0e8b9d",
                "version": "1.0.0",
                "css": "@import url('https://evil.example.com/x.css');",
            }
        )
    assert "css" in exc_info.value.messages


def test_permalink_state_schema_accepts_null_in_active_tabs() -> None:
    """Regression test for #40934.

    Legacy v5 dashboard exports persist ``null`` entries inside
    ``activeTabs`` (one ``None`` per tab level that has no active child).
    The permalink schema must accept those entries instead of rejecting
    the whole payload with ``'activeTabs': {N: ['Field may not be null.']}``.
    """
    schema = DashboardPermalinkStateSchema()
    loaded = schema.load({"activeTabs": ["TAB-abc", None, "TAB-xyz", None]})
    assert loaded["activeTabs"] == ["TAB-abc", None, "TAB-xyz", None]


def test_permalink_state_schema_still_accepts_null_active_tabs_list() -> None:
    """A ``None`` for the whole ``activeTabs`` list (not just entries) must
    keep working — this was the only ``allow_none`` path before #40934."""
    schema = DashboardPermalinkStateSchema()
    loaded = schema.load({"activeTabs": None})
    assert loaded["activeTabs"] is None


def test_permalink_state_schema_still_rejects_non_string_entries() -> None:
    """Allowing ``None`` entries should NOT widen the type to ``Any`` —
    non-string entries like ``int`` or ``dict`` must still be rejected."""
    schema = DashboardPermalinkStateSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load({"activeTabs": ["TAB-abc", 42]})
    assert "activeTabs" in exc_info.value.messages


# --- localized_native_filter_names (SIP-161 follow-up) -----------------------


class _FakeDashboard:
    """Minimal stand-in exposing only what the resolver reads."""

    def __init__(self, json_metadata: str | None) -> None:
        self.json_metadata = json_metadata


def _dashboard_with_filters(filters: list[dict[str, Any]]) -> _FakeDashboard:
    return _FakeDashboard(json.dumps({"native_filter_configuration": filters}))


def _resolve(obj: _FakeDashboard) -> dict[str, str] | None:
    return DashboardGetResponseSchema().get_localized_native_filter_names(obj)


def test_localized_native_filter_names_none_when_feature_disabled(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.dashboards.schemas.is_asset_translation_enabled",
        return_value=False,
    )
    translate_many = mocker.patch(
        "superset.dashboards.schemas.translate_many",
    )
    obj = _dashboard_with_filters([{"id": "NATIVE_FILTER-1", "name": "Region"}])

    assert _resolve(obj) is None
    # The hook must not even be consulted when the feature is off.
    translate_many.assert_not_called()


def test_localized_native_filter_names_maps_by_id_and_dedupes(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.dashboards.schemas.is_asset_translation_enabled",
        return_value=True,
    )
    # One canonical name is reused across two filters; it must be looked up once
    # and applied to both ids.
    translate_many = mocker.patch(
        "superset.dashboards.schemas.translate_many",
        return_value={"Region": "Région", "Sales": "Ventes"},
    )
    obj = _dashboard_with_filters(
        [
            {"id": "NATIVE_FILTER-1", "name": "Region"},
            {"id": "NATIVE_FILTER-2", "name": "Sales"},
            {"id": "NATIVE_FILTER-3", "name": "Region"},
        ]
    )

    result = _resolve(obj)

    assert result == {
        "NATIVE_FILTER-1": "Région",
        "NATIVE_FILTER-2": "Ventes",
        "NATIVE_FILTER-3": "Région",
    }
    # Deduplicated: two distinct canonical names reach the hook, not three.
    (looked_up,), _ = translate_many.call_args
    assert sorted(looked_up) == ["Region", "Sales"]


def test_localized_native_filter_names_excludes_untranslated(
    mocker: MockerFixture,
) -> None:
    """A value the hook returns unchanged is already what json_metadata shows,
    so it must not bloat the map (and the map is None when nothing translates)."""
    mocker.patch(
        "superset.dashboards.schemas.is_asset_translation_enabled",
        return_value=True,
    )
    mocker.patch(
        "superset.dashboards.schemas.translate_many",
        return_value={"Region": "Région", "Sales": "Sales"},
    )
    obj = _dashboard_with_filters(
        [
            {"id": "NATIVE_FILTER-1", "name": "Region"},
            {"id": "NATIVE_FILTER-2", "name": "Sales"},
        ]
    )

    assert _resolve(obj) == {
        "NATIVE_FILTER-1": "Région",
    }


def test_localized_native_filter_names_none_when_nothing_translates(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.dashboards.schemas.is_asset_translation_enabled",
        return_value=True,
    )
    mocker.patch(
        "superset.dashboards.schemas.translate_many",
        return_value={"Region": "Region"},
    )
    obj = _dashboard_with_filters([{"id": "NATIVE_FILTER-1", "name": "Region"}])

    assert _resolve(obj) is None


@pytest.mark.parametrize(
    "json_metadata",
    [
        None,
        "{ not valid json",
        json.dumps([1, 2, 3]),  # not a dict
        json.dumps({"native_filter_configuration": "oops"}),  # not a list
        json.dumps({"native_filter_configuration": []}),  # empty
        json.dumps(
            {"native_filter_configuration": [{"id": "NATIVE_FILTER-1"}]}
        ),  # no name
    ],
)
def test_localized_native_filter_names_tolerates_bad_metadata(
    mocker: MockerFixture, json_metadata: str | None
) -> None:
    mocker.patch(
        "superset.dashboards.schemas.is_asset_translation_enabled",
        return_value=True,
    )
    mocker.patch("superset.dashboards.schemas.translate_many", return_value={})

    assert _resolve(_FakeDashboard(json_metadata)) is None


@pytest.mark.parametrize("replace_metadata", [None, False, True])
def test_dashboard_copy_replace_metadata_opt_in(replace_metadata: bool | None) -> None:
    payload: dict[str, object] = {"json_metadata": "{}"}
    if replace_metadata is not None:
        payload["replace_metadata"] = replace_metadata
    assert DashboardCopySchema().load(payload)["replace_metadata"] is bool(
        replace_metadata
    )

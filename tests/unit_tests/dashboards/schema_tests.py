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
    DashboardJSONMetadataSchema,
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


@pytest.mark.parametrize("title", ["   ", "\t\n", "\u00a0", "\ufeff\t"])
def test_dashboard_schema_rejects_whitespace_only_title(title: str) -> None:
    """Reject titles that bypass the untitled-dashboard fallback."""
    with pytest.raises(ValidationError) as exc_info:
        DashboardPostSchema().load({"dashboard_title": title})

    assert exc_info.value.messages == {
        "dashboard_title": ["Name cannot consist of whitespace only."]
    }


@pytest.mark.parametrize("title", [None, "", "  Sales  dashboard\t"])
def test_dashboard_schema_preserves_supported_title(title: str | None) -> None:
    """Allow untitled dashboards and preserve whitespace in valid titles."""
    assert DashboardPostSchema().load({"dashboard_title": title}) == {
        "dashboard_title": title
    }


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
        'div { background-image: image-set("/static/a.png" 1x, "/static/b.png" 2x); }',
        "div { background-image: image-set(url(data:image/png;base64,AAAA) 1x); }",
        # A ``;`` inside a ``data:`` URI ahead of a relative candidate.
        'div { background: image-set("data:image/png;base64,AAAA" 1x, "/b.png" 2x); }',
        "div { background: image-set(url(data:image/png;base64,AA) 1x, '/b.png' 2x); }",
        # Comments, including ones holding quotes or URL-looking text.
        "/* don't use url(https://example.com/a.png) here */ a { color: red; }",
        'a { color: red; /* "quoted" */ background: url("/static/a.png"); }',
        # Comment delimiters and absolute-looking text inside plain strings.
        '.a::before { content: "/*"; } .b::before { content: "*/"; }',
        'a::after { content: "see https://example.com/docs"; }',
        "a::after { content: 'http: and //'; background: url(/static/a.png); }",
        # Relative targets that merely look scheme-like, and fragment references.
        "div { background: url(http.png); mask: url(#clip); }",
        "div { background: url( '/static/https:/a.png' ); }",
        "div { background: url(\n  /static/assets/images/bg.png\n); }",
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
        "body { background-image: url(http://169.254.169.254/latest/meta-data/); }",
        'div { background: url("http://127.0.0.1:8088/internal/"); }',
        "div { background: url(//internal.example.com/x.png); }",
        "a { cursor: url( 'https://internal.svc/x' ), auto; }",
        r"div { background: url(\68 ttp://example.com/a.png); }",
        r"div { background: \75 rl(https://example.com/a.png); }",
        r"div { background: url(/**/'https://example.com/a.png'); }",
        'div { background-image: image-set("https://example.com/a.png" 1x); }',
        "div { background-image: -webkit-image-set('//example.com/a.png' 1x); }",
        # A tab or newline inside the scheme, which URL parsing drops.
        'div { background: url("ht\ttps://example.com/a.png"); }',
        "div { background: url('h\tt\ttp://example.com/a.png'); }",
        "div { background: url(ht\ntps://example.com/a.png); }",
        r'div { background: url("ht\9 tps://example.com/a.png"); }',
        r'div { background: url("ht\a tps://example.com/a.png"); }',
        'div { background: url("/\t/example.com/a.png"); }',
        'div { background-image: image-set("ht\ttps://example.com/a.png" 1x); }',
        # http(s) and the other special schemes resolve without their slashes.
        "div { background: url(http:example.com/a.png); }",
        "div { background: url(http:/example.com/a.png); }",
        "div { background: url('HTTPS:example.com/a.png'); }",
        'div { background-image: image-set("https:/example.com/a.png" 1x); }',
        r'div { background: url("/\\example.com/a.png"); }',
        # A ``;`` inside a ``data:`` URI ahead of an absolute candidate.
        'div { background: image-set("data:image/png;base64,AAAA" 1x, '
        '"https://example.com/a.png" 2x); }',
        "div { background: image-set(url(data:image/png;base64,AAAA) 1x, "
        '"https://example.com/a.png" 2x); }',
        # Comment delimiters inside strings or unquoted url() are not comments.
        '.a { content: "/*"; background: url(https://example.com/a.png); } '
        '.b { content: "*/"; }',
        ".a { content: '/*'; } .b { background: url(https://example.com/a.png); } "
        ".c { content: '*/'; }",
        ".a { background: url(/*); } .b { background: url(//example.com/a.png); } "
        ".c { background: url(*/); }",
        r'.a { content: "\"/*"; background: url(https://example.com/a.png); } '
        '.b { content: "*/"; }',
    ],
)
def test_dashboard_css_rejects_dangerous_constructs(css: str) -> None:
    """Custom CSS with script-ish constructs is rejected on input."""
    schema = DashboardPostSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load({"dashboard_title": "test", "css": css})
    assert "css" in exc_info.value.messages


def test_validate_css_handles_long_inputs_in_linear_time() -> None:
    """Long runs of the characters the patterns key on don't blow up matching."""
    from time import monotonic

    from superset.dashboards.schemas import validate_css

    size = 200_000
    start = monotonic()
    for css in (
        "a" * size,
        "/*" * size,
        "\\" * size,
        '"' * size,
        "url(" * size,
        "image-set(" * (size // 10),
        'image-set("' + "a" * size,
        "url( " + " " * size,
    ):
        validate_css(css)
    assert monotonic() - start < 10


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


@pytest.mark.parametrize("json_metadata", ["null", "[]", "42", '"str"'])
def test_dashboard_put_schema_rejects_non_object_json_metadata(
    json_metadata: str,
) -> None:
    """Regression test for a TypeError crash on non-object ``json_metadata``.

    A ``json_metadata`` string that parses to something other than a JSON
    object (e.g. the literal ``"null"``) used to reach
    ``DashboardJSONMetadataSchema().validate()`` unchecked, which crashed with
    ``TypeError: argument of type 'NoneType' is not iterable`` inside its
    ``pre_load`` hook instead of returning a normal 422.
    """
    schema = DashboardPutSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load({"json_metadata": json_metadata})
    assert "json_metadata" in exc_info.value.messages


@pytest.mark.parametrize("replace_metadata", [None, False, True])
def test_dashboard_copy_replace_metadata_opt_in(replace_metadata: bool | None) -> None:
    payload: dict[str, object] = {"json_metadata": "{}"}
    if replace_metadata is not None:
        payload["replace_metadata"] = replace_metadata
    assert DashboardCopySchema().load(payload)["replace_metadata"] is bool(
        replace_metadata
    )


VALID_CUSTOM_TIME_PRESETS = [
    "Last 1 second",
    "Last 30 seconds",
    "Last 5 minutes",
    "Last 2 hours",
    "Last 3 days",
    "Last 1 week",
    "Last 10 weeks",
    "Last 6 months",
    "Last 2 quarters",
    "Last 5 years",
]

INVALID_CUSTOM_TIME_PRESETS = [
    "Last 0 minutes",  # zero is not a usable range
    "Last -5 hours",  # negative numbers are rejected
    "Last 05 minutes",  # leading zeros are rejected
    "Last five minutes",  # number must be numeric
    "Last 5",  # missing unit
    "Last minutes",  # missing number
    "5 minutes",  # missing "Last"
    "Next 5 minutes",  # only "Last" presets are supported
    "Last 5 fortnights",  # unsupported unit
    "Last 5 minutes ago",  # trailing text
    "",  # empty
    "   ",  # whitespace only
]


@pytest.mark.parametrize("preset", VALID_CUSTOM_TIME_PRESETS)
def test_custom_time_presets_accepts_valid_preset(preset: str) -> None:
    """Each "Last <number> <unit>" preset passes schema validation."""
    schema = DashboardJSONMetadataSchema()
    assert schema.validate({"custom_time_presets": [preset]}) == {}


def test_custom_time_presets_accepts_valid_preset_list() -> None:
    """A list of valid presets loads unchanged."""
    schema = DashboardJSONMetadataSchema()
    result = schema.load({"custom_time_presets": VALID_CUSTOM_TIME_PRESETS})
    assert result["custom_time_presets"] == VALID_CUSTOM_TIME_PRESETS


@pytest.mark.parametrize("presets", [[], None])
def test_custom_time_presets_accepts_empty_or_null(presets: list[str] | None) -> None:
    """An empty list or null means "no custom presets" and is accepted."""
    schema = DashboardJSONMetadataSchema()
    assert schema.validate({"custom_time_presets": presets}) == {}


@pytest.mark.parametrize("preset", INVALID_CUSTOM_TIME_PRESETS)
def test_custom_time_presets_rejects_invalid_preset(preset: str) -> None:
    """Presets not matching "Last <positive int> <unit>" raise an error."""
    schema = DashboardJSONMetadataSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load({"custom_time_presets": [preset]})
    assert "custom_time_presets" in exc_info.value.messages


def test_custom_time_presets_rejects_list_with_one_invalid_preset() -> None:
    """A single invalid preset rejects the whole list, naming the bad preset."""
    schema = DashboardJSONMetadataSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load({"custom_time_presets": ["Last 5 minutes", "Last 0 minutes"]})
    assert "Last 0 minutes" in str(exc_info.value.messages["custom_time_presets"])


def test_custom_time_presets_rejects_non_string_entries() -> None:
    """Entries must be strings."""
    schema = DashboardJSONMetadataSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load({"custom_time_presets": [5]})
    assert "custom_time_presets" in exc_info.value.messages


@pytest.mark.parametrize("schema_cls", [DashboardPostSchema, DashboardPutSchema])
def test_json_metadata_accepts_valid_custom_time_presets(
    schema_cls: type[DashboardPostSchema] | type[DashboardPutSchema],
) -> None:
    """A dashboard payload whose json_metadata holds valid presets is accepted."""
    json_metadata = json.dumps(
        {
            "color_scheme": "supersetColors",
            "custom_time_presets": ["Last 5 minutes", "Last 2 hours"],
        }
    )
    result = schema_cls().load(
        {"dashboard_title": "test", "json_metadata": json_metadata}
    )
    assert result["json_metadata"] == json_metadata
    assert json.loads(result["json_metadata"])["custom_time_presets"] == [
        "Last 5 minutes",
        "Last 2 hours",
    ]


@pytest.mark.parametrize("schema_cls", [DashboardPostSchema, DashboardPutSchema])
@pytest.mark.parametrize(
    "presets",
    [
        ["Last 0 minutes"],
        ["Last -5 hours"],
        ["Last 5 minutes", "Last 0 minutes"],
    ],
)
def test_json_metadata_rejects_invalid_custom_time_presets(
    schema_cls: type[DashboardPostSchema] | type[DashboardPutSchema],
    presets: list[str],
) -> None:
    """A dashboard payload whose json_metadata holds invalid presets is rejected."""
    json_metadata = json.dumps({"custom_time_presets": presets})
    with pytest.raises(ValidationError) as exc_info:
        schema_cls().load({"dashboard_title": "test", "json_metadata": json_metadata})
    assert "json_metadata" in exc_info.value.messages
    assert "custom_time_presets" in str(exc_info.value.messages["json_metadata"])


def test_custom_time_presets_rejects_duplicate_preset() -> None:
    """A preset listed twice is rejected, naming the duplicate."""
    schema = DashboardJSONMetadataSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load({"custom_time_presets": ["Last 5 minutes", "Last 5 minutes"]})
    assert exc_info.value.messages["custom_time_presets"] == [
        "Duplicate time range preset 'Last 5 minutes'."
    ]


def test_custom_time_presets_accepts_fifty_distinct_presets() -> None:
    """Exactly 50 distinct presets is the largest accepted list."""
    presets = [f"Last {n} minutes" for n in range(1, 51)]
    schema = DashboardJSONMetadataSchema()
    result = schema.load({"custom_time_presets": presets})
    assert result["custom_time_presets"] == presets


def test_custom_time_presets_rejects_more_than_fifty_presets() -> None:
    """51 distinct, individually valid presets exceed the list limit."""
    presets = [f"Last {n} minutes" for n in range(1, 52)]
    schema = DashboardJSONMetadataSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load({"custom_time_presets": presets})
    assert exc_info.value.messages["custom_time_presets"] == [
        "Longer than maximum length 50."
    ]


@pytest.mark.parametrize(
    "preset",
    [
        "Last 10000 seconds",  # one past the 4-digit cap
        "Last 100000000000000000000 months",  # used to 500 in the date parser
    ],
)
def test_custom_time_presets_rejects_over_cap_count(preset: str) -> None:
    """Counts above 4 digits fail the format check instead of the date parser."""
    schema = DashboardJSONMetadataSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load({"custom_time_presets": [preset]})
    assert exc_info.value.messages["custom_time_presets"] == [
        f"Invalid time range preset '{preset}'. "
        'Use the format "Last <number> <unit>", e.g. "Last 5 minutes".'
    ]


@pytest.mark.parametrize("preset", ["Last 9999 years", "Last 9999 quarters"])
def test_custom_time_presets_rejects_range_before_year_one(preset: str) -> None:
    """A preset within the 4-digit cap that reaches before year 1 says so."""
    schema = DashboardJSONMetadataSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load({"custom_time_presets": [preset]})
    assert exc_info.value.messages["custom_time_presets"] == [
        f"Time range preset '{preset}' reaches before year 1. "
        "Use a smaller number or a smaller unit."
    ]


def test_dashboard_dataset_dumps_fractional_offset() -> None:
    """A fractional Hours offset is returned as-is rather than truncated."""
    result = DashboardDatasetSchema().dump({**_dataset_payload(), "offset": 3.5})
    assert result["offset"] == 3.5


@pytest.mark.parametrize("schema_cls", [DashboardPostSchema, DashboardPutSchema])
@pytest.mark.parametrize(
    "position_json", ["[]", "null", "42", "true", '"just a string"', '["a", "b"]']
)
def test_dashboard_schemas_reject_non_object_position_json(
    schema_cls: type[DashboardPostSchema] | type[DashboardPutSchema],
    position_json: str,
) -> None:
    """``position_json`` that parses to something other than a JSON object
    (a list, ``null``, a scalar) is rejected at the API boundary instead of
    being stored and breaking every later read that expects a layout mapping
    (follow-up to apache/superset#47440)."""
    with pytest.raises(ValidationError) as exc_info:
        schema_cls().load({"position_json": position_json})
    assert "position_json" in exc_info.value.messages


@pytest.mark.parametrize("schema_cls", [DashboardPostSchema, DashboardPutSchema])
@pytest.mark.parametrize("position_json", ["{}", '{"ROOT_ID": {"type": "ROOT"}}', ""])
def test_dashboard_schemas_accept_object_or_empty_position_json(
    schema_cls: type[DashboardPostSchema] | type[DashboardPutSchema],
    position_json: str,
) -> None:
    """A JSON object passes, and an empty string keeps passing as before."""
    loaded = schema_cls().load({"position_json": position_json})
    assert loaded["position_json"] == position_json


@pytest.mark.parametrize("schema_cls", [DashboardPostSchema, DashboardPutSchema])
def test_dashboard_schemas_still_reject_malformed_position_json(
    schema_cls: type[DashboardPostSchema] | type[DashboardPutSchema],
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        schema_cls().load({"position_json": '{"a": '})
    assert "position_json" in exc_info.value.messages


def test_dashboard_put_schema_allows_null_position_json() -> None:
    assert DashboardPutSchema().load({"position_json": None}) == {"position_json": None}

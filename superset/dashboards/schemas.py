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
import re
from collections.abc import Mapping
from typing import Any, Union

from marshmallow import (
    fields,
    post_dump,
    post_load,
    pre_load,
    Schema,
    validates,
    validates_schema,
)
from marshmallow.validate import Length, OneOf, ValidationError

from superset import db, security_manager
from superset.dashboards.refresh_policy import check_refresh_policy
from superset.exceptions import SupersetException
from superset.subjects.schemas import SubjectReferenceField, SubjectResponseSchema
from superset.tags.models import TagType
from superset.time_range_limits.policy import (
    check_stricter_than_global,
    imported_dashboard_errors,
    limits_errors,
    limits_shape_error,
    parse_time_range_limits,
    parse_written_policy,
    stored_limits,
    TIME_RANGE_LIMITS_KEY,
    TimeRangeLimitsInvalidError,
)
from superset.utils import json
from superset.utils.date_parser import get_since_until
from superset.utils.i18n import is_asset_translation_enabled, translate_many
from superset.utils.schema import (
    DiscardIsManagedExternallyMixin,
    validate_external_url,
    validate_not_whitespace_only,
)

get_delete_ids_schema = {
    "type": "array",
    "items": {"type": "integer"},
    "example": [1, 2, 3],
}
get_export_ids_schema = {
    "type": "array",
    "items": {"type": "integer"},
    "example": [1, 2, 3],
}
get_fav_star_ids_schema = {
    "type": "array",
    "items": {"type": "integer"},
    "example": [1, 2, 3],
}
thumbnail_query_schema = {
    "type": "object",
    "properties": {"force": {"type": "boolean"}},
}
width_height_schema = {
    "type": "array",
    "items": {"type": "integer"},
}
screenshot_query_schema = {
    "type": "object",
    "properties": {
        "force": {"type": "boolean"},
        "permalink": {"type": "string"},
        "window_size": width_height_schema,
        "thumb_size": width_height_schema,
    },
}
dashboard_title_description = "A title for the dashboard."
description_description = "A description for the dashboard."
localized_title_description = (
    "The dashboard title resolved for the viewer's locale (read-only). "
    "Falls back to dashboard_title when no translation applies."
)
localized_native_filter_names_description = (
    "Native filter names resolved for the viewer's locale, as a mapping of "
    "filter id to translated name (read-only). Only filters whose name actually "
    "translates are included; the canonical name in json_metadata is unchanged "
    "and remains what the filters-config modal edits. Null when asset-metadata "
    "translation is disabled or nothing translates."
)
slug_description = "Unique identifying part for the web address of the dashboard."
editors_description = (
    "Subject IDs or explicit principal references that can alter the dashboard."
)
viewers_description = (
    "Subject IDs or explicit principal references that can view the dashboard."
)
position_json_description = (
    "This json object describes the positioning of the widgets "
    "in the dashboard. It is dynamically generated when "
    "adjusting the widgets size and positions by using "
    "drag & drop in the dashboard view"
)
css_description = "Override CSS for the dashboard."
json_metadata_description = (
    "This JSON object is generated dynamically when clicking "
    "the save or overwrite button in the dashboard view. "
    "It is exposed here for reference and for power users who may want to alter "
    " specific parameters. "
    "When AUTO_REFRESH_POLICY is enabled, the optional `auto_refresh_policy` key "
    "holds the dashboard's auto-refresh "
    "policy: `auto_refresh_allowed` (boolean, default true), "
    "`minimum_refresh_interval` and `maximum_refresh_interval` (each null or "
    "a positive whole number of seconds; "
    "the value must be one of the standard refresh intervals, no other upper "
    "limit). With a policy, `refresh_frequency` must be 0 or a whole number of "
    "seconds that is a standard interval within the bounds, and 0 when "
    "auto-refresh isn't allowed. On create, a missing or null "
    "`auto_refresh_policy` means no policy. An update that omits "
    "`auto_refresh_policy` keeps the stored policy, and so does a copy unless "
    "`replace_metadata` is true; send null to remove it. Bounds left out of a "
    "sent `auto_refresh_policy` keep their stored values; send null to clear one. "
    "A copy is a new dashboard: its policy and refresh frequency must fit the "
    "administrator's current interval list and minimum. Imports also check "
    "submitted policies. Unrelated edits can omit stale settings, except that "
    "prohibited or malformed policies require a zero default. Omit each active "
    "bound or positive default below the administrator's minimum to keep it. "
    "Resubmitting it fails even unchanged. Re-enabling auto-refresh checks both "
    "bounds. Submitting "
    "an empty range fails even on an identical update or version restore. "
    "With the flag disabled, policies are stored without policy validation. "
    "On update, omission preserves the policy and a supplied value replaces "
    "it, including null."
)
published_description = (
    "Determines whether or not this dashboard is visible in the list of all dashboards."
)
charts_description = (
    "The names of the dashboard's charts. Names are used for legacy reasons."
)
certified_by_description = "Person or group that has certified this dashboard"
certification_details_description = "Details of the certification"
tags_description = "Tags to be associated with the dashboard"

openapi_spec_methods_override = {
    "get": {"get": {"summary": "Get a dashboard detail information"}},
    "get_list": {
        "get": {
            "summary": "Get a list of dashboards",
            "description": "Gets a list of dashboards, use Rison or JSON query "
            "parameters for filtering, sorting, pagination and "
            " for selecting specific columns and metadata.",
        }
    },
    "info": {"get": {"summary": "Get metadata information about this API resource"}},
    "related": {
        "get": {
            "description": "Get a list of all possible related entities for a dashboard"
        }
    },
}

CUSTOM_TIME_PRESET_REGEX = re.compile(
    r"^(Last) [1-9][0-9]{0,3} (second|minute|hour|day|week|month|quarter|year)s?$"
)


def validate_position_json(value: Union[bytes, bytearray, str]) -> None:
    """
    ``position_json`` holds the dashboard layout, a mapping of component id to
    component. Every reader treats it as one, so a value that parses to a list,
    ``null`` or a scalar is rejected here rather than stored. An empty value is
    still accepted, as before.
    """
    if not value:
        return
    try:
        value_obj = json.loads(value)
    except json.JSONDecodeError as ex:
        raise ValidationError("JSON not valid") from ex
    if not isinstance(value_obj, dict):
        raise ValidationError("position_json must be a JSON object")


def validate_json_metadata(value: Union[bytes, bytearray, str]) -> None:
    if not value:
        return
    try:
        value_obj = json.loads(value)
    except json.JSONDecodeError as ex:
        raise ValidationError("JSON not valid") from ex
    if not isinstance(value_obj, dict):
        raise ValidationError("JSON metadata must be an object")
    errors = DashboardJSONMetadataSchema().validate(value_obj, partial=False)
    if errors:
        raise ValidationError(errors)


# Patterns for CSS constructs that can be abused to execute scripts or pull in
# remote stylesheets/resources. The custom CSS is stored verbatim and re-served
# into the dashboard page, so these are rejected at validation time. Ordinary
# styling (including ``url(...)`` referencing relative paths or ``data:`` image
# URIs) is left untouched.
_CSS_SCRIPT_SCHEME = r"(?:javascript|vbscript|livescript|mocha)\s*:"
# The start of an absolute or protocol-relative target: ``scheme://host``,
# ``//host`` (URL parsing reads ``\`` as ``/`` there), or one of the special
# schemes, which resolve to a host with or without the slashes
# (``http:host``, ``http:/host``).
_CSS_EXTERNAL_TARGET = (
    r"(?:(?:https?|wss?|ftp|file):|(?:[a-z][a-z0-9+.\-]*:)?//|[/\\]{2})"
)
# ``url(`` up to its target. The optional quote owns the whitespace after it,
# so a long run of whitespace is only ever scanned once.
_CSS_URL_OPEN = r"url\(\s*(?:['\"]\s*)?"
_CSS_EXTERNAL_URL = re.compile(_CSS_URL_OPEN + _CSS_EXTERNAL_TARGET, re.IGNORECASE)
_CSS_EXTERNAL_REFERENCE = re.compile(_CSS_EXTERNAL_TARGET, re.IGNORECASE)
_DANGEROUS_CSS_PATTERNS: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    # Legacy IE dynamic expressions, e.g. ``width: expression(alert(1))``.
    ("expression(", re.compile(r"expression\s*\(", re.IGNORECASE)),
    # Inline script schemes anywhere in the declaration.
    ("script scheme", re.compile(_CSS_SCRIPT_SCHEME, re.IGNORECASE)),
    # Remote stylesheet imports.
    ("@import", re.compile(r"@import\b", re.IGNORECASE)),
    # url(...) pointing at a script scheme. Legitimate image/relative/data URLs
    # are intentionally not matched here.
    (
        "url() with script scheme",
        re.compile(_CSS_URL_OPEN + _CSS_SCRIPT_SCHEME, re.IGNORECASE),
    ),
    # url(...) pointing at an absolute or protocol-relative location (e.g.
    # ``http://host/...`` or ``//host/...``). Such references are resolved by
    # the rendering browser, so custom css is restricted to relative paths and
    # ``data:`` URIs, consistent with the ``@import`` restriction above.
    # Relative paths (``/static/...``) and ``data:`` URIs stay allowed.
    ("url() with external reference", _CSS_EXTERNAL_URL),
)
_CSS_ESCAPE = re.compile(
    r"\\(?:([0-9a-fA-F]{1,6})(?:\r\n|[ \t\r\n\f])?|(\r\n|[\r\n\f])|(.))",
    re.DOTALL,
)
_CSS_NEWLINE = re.compile(r"\r\n?|\f")
# URL parsing drops tabs and newlines anywhere in a URL, and leading control
# characters and spaces.
_URL_IGNORED = re.compile(r"[\t\n\r]")
_URL_LEADING = "".join(map(chr, range(0x21)))
_CSS_NAME_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
)
# Longest function name the scanner needs to tell apart.
_CSS_NAME_WINDOW = 32


def _decode_css_escape(match: "re.Match[str]") -> str:
    if hex_digits := match.group(1):
        codepoint = int(hex_digits, 16)
        if codepoint == 0 or 0xD800 <= codepoint <= 0xDFFF or codepoint > 0x10FFFF:
            return "\ufffd"
        return chr(codepoint)
    if match.group(2):
        # An escaped newline is a line continuation inside a string.
        return ""
    return match.group(3)


def _read_css_string(text: str, start: int) -> tuple[str, int]:
    """Read the quoted string opening at ``start``.

    Returns its value with escapes expanded, and the index just past it. As in
    a CSS tokenizer, the string ends at the matching quote, at an unescaped
    newline (which is left in place), or at the end of the input.
    """
    quote = text[start]
    value: list[str] = []
    pos = start + 1
    while pos < len(text):
        char = text[pos]
        if char == quote:
            return "".join(value), pos + 1
        if char == "\n":
            break
        if char == "\\" and (match := _CSS_ESCAPE.match(text, pos)):
            value.append(_decode_css_escape(match))
            pos = match.end()
            continue
        if char != "\\":
            value.append(char)
        pos += 1
    return "".join(value), pos


def _read_css_unquoted_url(text: str, start: int) -> tuple[str, int]:
    """Read an unquoted ``url(...)`` target starting at ``start``.

    Returns its value with escapes expanded, and the index of the closing
    ``)`` (or the end of the input). Quotes and comment delimiters have no
    special meaning in here.
    """
    value: list[str] = []
    pos = start
    while pos < len(text) and (char := text[pos]) != ")":
        if char == "\\":
            match = _CSS_ESCAPE.match(text, pos)
            if match and not match.group(2):
                value.append(_decode_css_escape(match))
                pos = match.end()
                continue
        else:
            value.append(char)
        pos += 1
    return "".join(value), pos


class _CSSScanner:
    """Reads CSS the way a CSS tokenizer does.

    ``out`` collects the text with comments dropped and escape sequences
    expanded, so the patterns above see what the browser will actually parse.
    ``targets`` collects a ``(function, target)`` pair for every ``url(...)``
    target and every string inside an ``image-set(...)``.

    Strings and unquoted ``url(...)`` targets are read as units: comment
    delimiters inside them are content, not comments, and a ``;`` inside one
    does not end the declaration it sits in.
    """

    def __init__(self, text: str) -> None:
        self.text = _CSS_NEWLINE.sub("\n", text).replace("\x00", "\ufffd")
        self.pos = 0
        self.out: list[str] = []
        self.targets: list[tuple[str, str]] = []
        # The identifier that ends right before the current position, if any.
        self.name = ""
        self.in_image_set = False

    def scan(self) -> None:
        text = self.text
        while self.pos < len(text):
            char = text[self.pos]
            if char == "\\" and (match := _CSS_ESCAPE.match(text, self.pos)):
                self._escape(match)
            elif char in "\"'":
                value = self._string()
                if self.in_image_set:
                    self.targets.append(("image-set()", value))
            elif char == "/" and text.startswith("/*", self.pos):
                self._comment()
            elif char == "<" and text.startswith("<!--", self.pos):
                self.out.append("<!--")
                self.name = ""
                self.pos += 4
            elif char == "(":
                self._open_paren()
            else:
                self._other(char)

    def _escape(self, match: "re.Match[str]") -> None:
        decoded = _decode_css_escape(match)
        self.out.append(decoded)
        # An escaped character is part of a name; a backslash-newline is not an
        # escape outside a string.
        self.name = (self.name + decoded)[-_CSS_NAME_WINDOW:] if decoded else ""
        self.pos = match.end()

    def _string(self) -> str:
        quote = self.text[self.pos]
        value, self.pos = _read_css_string(self.text, self.pos)
        self.out.append(quote + value + quote)
        self.name = ""
        return value

    def _comment(self) -> None:
        end = self.text.find("*/", self.pos + 2)
        if end == -1:
            # An unterminated comment: keep the rest visible to the patterns
            # rather than dropping it.
            rest = self.text[self.pos :]
            self.out.append(_CSS_ESCAPE.sub(_decode_css_escape, rest))
            self.pos = len(self.text)
            return
        self.name = ""
        self.pos = end + 2

    def _open_paren(self) -> None:
        function, self.name = self.name.lower(), ""
        self.out.append("(")
        self.pos += 1
        if function == "url":
            self._url_target()
        elif function.endswith("image-set"):
            self.in_image_set = True

    def _url_target(self) -> None:
        text = self.text
        start = self.pos
        while self.pos < len(text) and text[self.pos] in " \t\n":
            self.pos += 1
        self.out.append(text[start : self.pos])
        if self.pos < len(text) and text[self.pos] in "\"'":
            value = self._string()
        else:
            value, self.pos = _read_css_unquoted_url(text, self.pos)
            self.out.append(value)
        self.targets.append(("url()", value))

    def _other(self, char: str) -> None:
        if char in ";{}":
            self.in_image_set = False
        # ``#`` and ``@`` start hash and at-keyword tokens, so a name that
        # follows one is not a function name.
        if char in _CSS_NAME_CHARS or char in "#@" or char >= "\x80":
            self.name = (self.name + char)[-_CSS_NAME_WINDOW:]
        else:
            self.name = ""
        self.out.append(char)
        self.pos += 1


def _normalize_css(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Return ``text`` as a CSS tokenizer reads it, and the targets it holds.

    See ``_CSSScanner``.
    """
    scanner = _CSSScanner(text)
    scanner.scan()
    return "".join(scanner.out), scanner.targets


def _strip_css_comments(text: str) -> str:
    """Drop every ``/* ... */`` run, wherever it sits."""
    parts: list[str] = []
    pos = 0
    while (start := text.find("/*", pos)) != -1:
        end = text.find("*/", start + 2)
        if end == -1:
            break
        parts.append(text[pos:start])
        pos = end + 2
    parts.append(text[pos:])
    return "".join(parts)


def _is_external_reference(target: str) -> bool:
    target = _URL_IGNORED.sub("", target).lstrip(_URL_LEADING)
    return _CSS_EXTERNAL_REFERENCE.match(target) is not None


def validate_css(value: Union[bytes, bytearray, str, None]) -> None:
    """Reject custom dashboard CSS containing known-dangerous constructs.

    Lightweight input hardening for the user-supplied ``css`` field, which is
    persisted and re-served into the dashboard page. Blocks ``expression(``,
    script-scheme URIs (e.g. ``javascript:``), ``@import``, ``url(...)``
    referencing a script scheme, and ``url(...)`` pointing at an absolute or
    protocol-relative location, while leaving ordinary styling (relative paths
    and ``data:`` URIs) intact. Comments are dropped and escape sequences
    expanded before matching, and ``url(...)`` targets and the strings inside
    ``image-set(...)`` are checked the way URL parsing reads them.
    """
    if not value:
        return
    if isinstance(value, (bytes, bytearray)):
        text = value.decode("utf-8", errors="ignore")
    else:
        text = value
    normalized, targets = _normalize_css(text)
    # Also match with every ``/* ... */`` run dropped, in a string or not, so
    # text that only lines up once such a run is removed is still caught.
    loose = _CSS_ESCAPE.sub(_decode_css_escape, _strip_css_comments(text))
    for candidate in (normalized, loose):
        for label, pattern in _DANGEROUS_CSS_PATTERNS:
            if pattern.search(candidate):
                raise ValidationError(f"CSS contains a disallowed construct ({label}).")
        # Tabs and newlines don't survive URL parsing, so look again without
        # them.
        if _CSS_EXTERNAL_URL.search(_URL_IGNORED.sub("", candidate)):
            raise ValidationError(
                "CSS contains a disallowed construct (url() with external reference)."
            )
    for function, target in targets:
        if _is_external_reference(target):
            raise ValidationError(
                f"CSS contains a disallowed construct ({function} with external "
                "reference)."
            )


class SharedLabelsColorsField(fields.Field):
    """
    A custom field that accepts either a list of strings or a dictionary.
    """

    def _deserialize(
        self,
        value: Union[list[str], dict[str, str]],
        attr: Union[str, None],
        data: Union[Mapping[str, Any], None],
        **kwargs: dict[str, Any],
    ) -> list[str]:
        if isinstance(value, list):
            if all(isinstance(item, str) for item in value):
                return value
        elif isinstance(value, dict):
            # Enforce list (for backward compatibility)
            return []

        raise ValidationError("Not a valid list")


class DashboardJSONMetadataSchema(Schema):
    # native_filter_configuration is for dashboard-native filters
    native_filter_configuration = fields.List(fields.Dict(), allow_none=True)
    # chart_configuration for now keeps data about cross-filter scoping for charts
    chart_configuration = fields.Dict()
    # global_chart_configuration keeps data about global cross-filter scoping
    # for charts - can be overridden by chart_configuration for each chart
    global_chart_configuration = fields.Dict()
    chart_customization_config = fields.List(fields.Dict(), allow_none=True)
    timed_refresh_immune_slices = fields.List(fields.Integer())
    # deprecated wrt dashboard-native filters
    filter_scopes = fields.Dict()
    expanded_slices = fields.Dict()
    expand_all_slices = fields.Boolean()
    refresh_frequency = fields.Integer()
    auto_refresh_policy = fields.Raw(allow_none=True)
    # deprecated wrt dashboard-native filters
    default_filters = fields.Str()
    stagger_refresh = fields.Boolean()
    stagger_time = fields.Integer()
    color_scheme = fields.Str(allow_none=True)
    color_namespace = fields.Str(allow_none=True)
    positions = fields.Dict(allow_none=True)
    label_colors = fields.Dict()
    shared_label_colors = SharedLabelsColorsField(
        metadata={"type": "array", "items": {"type": "string"}}
    )
    map_label_colors = fields.Dict()
    color_scheme_domain = fields.List(fields.Str())
    cross_filters_enabled = fields.Boolean(dump_default=True)
    # controls visibility of "last queried at" timestamp on charts in dashboard view
    show_chart_timestamps = fields.Boolean(dump_default=False)
    # used for time range presets
    custom_time_presets = fields.List(
        fields.Str(),
        validate=Length(max=50),
        allow_none=True,
        metadata={
            "description": "List of custom time range presets for this dashboard."
        },
    )

    @validates("custom_time_presets")
    def validate_custom_time_presets(self, presets: list[str], **kwargs: Any) -> None:
        if not presets:
            return
        seen_presets: set[str] = set()
        for preset in presets:
            # if not valid time range string, raise ValidationError
            if not preset or not preset.strip():
                raise ValidationError("Time range preset cannot be empty.")
            if not CUSTOM_TIME_PRESET_REGEX.fullmatch(preset):
                raise ValidationError(
                    f"Invalid time range preset '{preset}'. "
                    'Use the format "Last <number> <unit>", e.g. "Last 5 minutes".'
                )
            if preset in seen_presets:
                raise ValidationError(f"Duplicate time range preset '{preset}'.")
            seen_presets.add(preset)
            try:
                since, until = get_since_until(preset)
            except (ValueError, OverflowError) as e:
                # A preset that matches the format can only fail to
                # resolve by reaching back past the earliest
                # representable date, e.g. "Last 9999 years" or
                # "Last 9999 quarters".
                raise ValidationError(
                    f"Time range preset '{preset}' reaches before year 1. "
                    "Use a smaller number or a smaller unit."
                ) from e
            except SupersetException as e:
                raise ValidationError(
                    f"Invalid time range preset '{preset}': {e}"
                ) from e
            if since is None or until is None or since >= until:
                raise ValidationError(
                    f"Time range preset '{preset}' reaches before year 1. "
                    "Use a smaller number or a smaller unit."
                )

    # used for v0 import/export
    import_time = fields.Integer()
    remote_id = fields.Integer()
    filter_bar_orientation = fields.Str(allow_none=True)
    native_filter_migration = fields.Dict()
    async_mode = fields.Str(
        allow_none=True,
        validate=OneOf(["default", "force_on", "force_off"]),
    )
    time_range_limits = fields.Raw(allow_none=True)

    @pre_load
    def remove_show_native_filters(  # pylint: disable=unused-argument
        self,
        data: dict[str, Any],
        **kwargs: Any,
    ) -> dict[str, Any]:
        """
        Remove ``show_native_filters`` from the JSON metadata.

        This field was removed in https://github.com/apache/superset/pull/23228, but might
        be present in old exports.
        """  # noqa: E501
        if "show_native_filters" in data:
            del data["show_native_filters"]

        return data


class UserSchema(Schema):
    id = fields.Int()
    username = fields.String()
    first_name = fields.String()
    last_name = fields.String()


class TagSchema(Schema):
    id = fields.Int()
    name = fields.String()
    type = fields.Enum(TagType, by_value=True)


class ThemeSchema(Schema):
    id = fields.Int()
    theme_name = fields.String()
    json_data = fields.String()


def _native_filter_ids_by_name(json_metadata: str | None) -> dict[str, list[str]]:
    """Parse ``json_metadata`` into ``{canonical_name: [filter_id, ...]}``.

    Tolerant of absent or malformed metadata -- returns an empty mapping rather
    than raising, so a bad blob never breaks serialization.
    """
    try:
        metadata = json.loads(json_metadata or "{}")
    except (TypeError, ValueError):
        return {}
    if not isinstance(metadata, dict):
        return {}

    configuration = metadata.get("native_filter_configuration") or []
    if not isinstance(configuration, list):
        return {}

    ids_by_name: dict[str, list[str]] = {}
    for native_filter in configuration:
        if not isinstance(native_filter, dict):
            continue
        name = native_filter.get("name")
        filter_id = native_filter.get("id")
        if isinstance(name, str) and name and isinstance(filter_id, str):
            ids_by_name.setdefault(name, []).append(filter_id)
    return ids_by_name


class DashboardGetResponseSchema(Schema):
    id = fields.Int()
    slug = fields.String()
    url = fields.String()
    dashboard_title = fields.String(
        metadata={"description": dashboard_title_description}
    )
    localized_title = fields.String(
        dump_only=True,
        allow_none=True,
        metadata={"description": localized_title_description},
    )
    localized_native_filter_names = fields.Method(
        "get_localized_native_filter_names",
        dump_only=True,
        allow_none=True,
        metadata={"description": localized_native_filter_names_description},
    )
    thumbnail_url = fields.String(allow_none=True)
    published = fields.Boolean()
    css = fields.String(metadata={"description": css_description})
    theme = fields.Nested(ThemeSchema, allow_none=True)
    json_metadata = fields.String(metadata={"description": json_metadata_description})
    position_json = fields.String(metadata={"description": position_json_description})
    certified_by = fields.String(metadata={"description": certified_by_description})
    certification_details = fields.String(
        metadata={"description": certification_details_description}
    )
    changed_by_name = fields.String()
    changed_by = fields.Nested(UserSchema(exclude=["username"]))
    changed_on = fields.DateTime()
    created_by = fields.Nested(UserSchema(exclude=["username"]))
    charts = fields.List(fields.String(metadata={"description": charts_description}))
    editors = fields.List(fields.Nested(SubjectResponseSchema))
    viewers = fields.List(fields.Nested(SubjectResponseSchema))
    tags = fields.Nested(TagSchema, many=True)
    custom_tags = fields.Nested(TagSchema, many=True)
    changed_on_humanized = fields.String(data_key="changed_on_delta_humanized")
    created_on_humanized = fields.String(data_key="created_on_delta_humanized")
    is_managed_externally = fields.Boolean(allow_none=True, dump_default=False)
    uuid = fields.UUID(allow_none=True)
    description = fields.String(allow_none=True)

    def get_localized_native_filter_names(self, obj: Any) -> dict[str, str] | None:
        """Resolve native filter names for the viewer's locale, by filter id.

        The names live in ``json_metadata.native_filter_configuration[].name``,
        which round-trips through the save path, so -- like ``localized_title``
        -- the translation cannot live there. It rides alongside as a read-only
        ``{filter_id: localized_name}`` map that the dashboard hydrate overlays
        for display; the canonical name is untouched and stays what the
        filters-config modal edits.

        Returns ``None`` when translation is disabled, the metadata is absent or
        malformed, or nothing actually translates, so single-language and
        untranslated dashboards add no payload.
        """
        if not is_asset_translation_enabled():
            return None

        # Map canonical name -> the filter ids carrying it; one name may be
        # reused across filters, and translate_many dedupes the hook call.
        ids_by_name = _native_filter_ids_by_name(getattr(obj, "json_metadata", None))
        if not ids_by_name:
            return None

        resolved = translate_many(
            ids_by_name.keys(),
            model_name="NativeFilter",
            field_name="name",
        )

        localized: dict[str, str] = {}
        for name, filter_ids in ids_by_name.items():
            translated = resolved.get(name)
            # Only carry genuine translations; a value equal to the canonical
            # name is what the frontend already shows from json_metadata.
            if translated and translated != name:
                for filter_id in filter_ids:
                    localized[filter_id] = translated

        return localized or None

    # pylint: disable=unused-argument
    @post_dump()
    def post_dump(self, serialized: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        # Handle custom_tags → tags renaming when flag is enabled
        # When DASHBOARD_LIST_CUSTOM_TAGS_ONLY=True, FAB populates custom_tags
        # Rename it to tags for frontend compatibility
        if "custom_tags" in serialized:
            serialized["tags"] = serialized.pop("custom_tags")

        if security_manager.is_guest_user():
            del serialized["changed_by_name"]
            del serialized["changed_by"]
            serialized.pop("editors", None)
            serialized.pop("viewers", None)
            if "json_metadata" in serialized:
                serialized["json_metadata"] = _without_time_range_limits(
                    serialized["json_metadata"]
                )
        return serialized


def _without_time_range_limits(json_metadata: Any) -> Any:
    """
    ``json_metadata`` without the stored time range limits, which an embedded
    guest reads through the dashboard limits endpoint instead. Metadata that is
    not a JSON object, or has no limits, is handed back untouched.
    """
    try:
        metadata = json.loads(json_metadata)
    except (TypeError, ValueError, RecursionError):
        return json_metadata
    if not isinstance(metadata, dict) or "time_range_limits" not in metadata:
        return json_metadata
    del metadata["time_range_limits"]
    return json.dumps(metadata)


class DatabaseSchema(Schema):
    id = fields.Int()
    name = fields.String()
    backend = fields.String()
    allows_subquery = fields.Bool()
    allows_cost_estimate = fields.Bool()
    allows_virtual_table_explore = fields.Bool()
    disable_data_preview = fields.Bool()
    disable_drill_to_detail = fields.Bool()
    allow_multi_catalog = fields.Bool()
    explore_database_id = fields.Int()


class DashboardDatasetSchema(Schema):
    metadata_error: fields.String = fields.String(
        metadata={"description": "Validation error for this dataset only."}
    )
    supports_drill_to_detail: fields.Bool = fields.Bool()
    supports_samples: fields.Bool = fields.Bool()
    parent: fields.Dict = fields.Dict()
    semantic_view_features: fields.List = fields.List(fields.Str())
    id = fields.Int()
    uid = fields.Str()
    column_formats = fields.Dict()
    database = fields.Nested(DatabaseSchema)
    default_endpoint = fields.String()
    filter_select = fields.Bool()
    filter_select_enabled = fields.Bool()
    is_sqllab_view = fields.Bool()
    name = fields.Str()
    datasource_name = fields.Str()
    table_name = fields.Str()
    type = fields.Str()
    schema = fields.Str()
    offset = fields.Float()
    cache_timeout = fields.Int()
    params = fields.Str()
    perm = fields.Str()
    edit_url = fields.Str()
    sql = fields.Str()
    select_star = fields.Str()
    main_dttm_col = fields.Str()
    currency_code_column = fields.Str()
    health_check_message = fields.Str()
    fetch_values_predicate = fields.Str()
    template_params = fields.Str()
    editors = fields.List(fields.Nested(SubjectResponseSchema))
    columns = fields.List(fields.Dict())
    column_types = fields.List(fields.Int())
    column_names = fields.List(fields.Str())
    metrics = fields.List(fields.Dict())
    order_by_choices = fields.List(fields.List(fields.Str()))
    verbose_map = fields.Dict(fields.Str(), fields.Str())
    # Built server-side from accessible member charts only, so it survives both
    # datasource-access narrowing (which removes ``verbose_map``) and guest narrowing.
    chart_display_labels = fields.Dict(
        keys=fields.Str(),
        values=fields.Dict(keys=fields.Str(), values=fields.Str()),
        metadata={
            "description": "Display labels keyed by member chart ID, then by the "
            "raw column or metric ID that chart uses. Only charts the caller can "
            "access and labels configured for their saved dimensions and metrics "
            "are included. Semantic views get them only for embedded guests. "
            "Omitted when there are none, or when the caller has datasource "
            "access and already receives verbose_map."
        },
    )
    time_grain_sqla = fields.List(fields.List(fields.Str()))
    granularity_sqla = fields.List(fields.List(fields.Str()))
    normalize_columns = fields.Bool()
    always_filter_main_dttm = fields.Bool()
    # Nullable, because `SqlaTable.data` includes all three unconditionally:
    # the first two are `None` on any dataset without a mapping, and
    # `partition_mapped_column` is `None` whenever the mapping follows
    # `main_dttm_col`. Declared non-nullable, the generated spec rejected an
    # ordinary successful response under strict client validation.
    partition_column = fields.Str(allow_none=True)
    partition_mapped_column = fields.Str(allow_none=True)
    partition_filter_mapping = fields.Dict(allow_none=True)

    # pylint: disable=unused-argument
    @post_dump()
    def post_dump(self, serialized: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        if security_manager.is_guest_user():
            serialized.pop("database", None)
            serialized.pop("parent", None)
            serialized.pop("semantic_view_features", None)
            serialized.pop("editors", None)
            # Guest users should never receive fields that expose internal
            # connection or query details. The partition filter mapping is in
            # the list for the reason `sql` is: `evaluated_transform` is a SQL
            # expression, and the other two name columns. Only the dataset
            # editor and Explore's pruning indicator read them, neither of
            # which is a guest surface.
            for key in (
                "sql",
                "select_star",
                "perm",
                "edit_url",
                "fetch_values_predicate",
                "template_params",
                "partition_column",
                "partition_mapped_column",
                "partition_filter_mapping",
            ):
                serialized.pop(key, None)
        return serialized


class TabSchema(Schema):
    # pylint: disable=W0108
    children = fields.List(fields.Nested(lambda: TabSchema()))
    value = fields.Str()
    title = fields.Str()
    parents = fields.List(fields.Str())


class TabsPayloadSchema(Schema):
    all_tabs = fields.Dict(keys=fields.String(), values=fields.String())
    tab_tree = fields.List(fields.Nested(lambda: TabSchema))


class BaseDashboardSchema(Schema):
    # pylint: disable=unused-argument
    @post_load
    def post_load(self, data: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        if data.get("slug"):
            data["slug"] = data["slug"].strip()
            data["slug"] = data["slug"].replace(" ", "-")
            data["slug"] = re.sub(r"[^\w\-]+", "", data["slug"])
        return data


class TimeRangeLimitsMixin:
    """
    Checks the shape of ``json_metadata.time_range_limits`` on a write. The
    units are checked by the command, which knows the stored policy.
    """

    # pylint: disable=unused-argument
    @validates_schema(skip_on_field_errors=True)
    def validate_time_range_limits(self, data: dict[str, Any], **kwargs: Any) -> None:
        if not (json_metadata := data.get("json_metadata")):
            return
        try:
            parse_time_range_limits(
                json.loads(json_metadata).get(TIME_RANGE_LIMITS_KEY), check_units=False
            )
        except TimeRangeLimitsInvalidError as ex:
            raise ValidationError(
                limits_shape_error("json_metadata.time_range_limits", ex)
            ) from ex


class DashboardPostSchema(TimeRangeLimitsMixin, BaseDashboardSchema):
    dashboard_title = fields.String(
        metadata={"description": dashboard_title_description},
        allow_none=True,
        validate=[Length(0, 500), validate_not_whitespace_only],
    )
    slug = fields.String(
        metadata={"description": slug_description},
        allow_none=True,
        validate=[Length(1, 255)],
    )
    description = fields.String(
        metadata={"description": description_description},
        allow_none=True,
    )
    editors = fields.List(
        SubjectReferenceField(metadata={"description": editors_description})
    )
    viewers = fields.List(
        SubjectReferenceField(metadata={"description": viewers_description})
    )
    position_json = fields.String(
        metadata={"description": position_json_description},
        validate=validate_position_json,
    )
    css = fields.String(
        metadata={"description": css_description}, validate=validate_css
    )
    theme_id = fields.Integer(
        metadata={"description": "Theme ID for the dashboard"}, allow_none=True
    )
    json_metadata = fields.String(
        metadata={"description": json_metadata_description},
        validate=validate_json_metadata,
    )
    published = fields.Boolean(metadata={"description": published_description})
    certified_by = fields.String(
        metadata={"description": certified_by_description}, allow_none=True
    )
    certification_details = fields.String(
        metadata={"description": certification_details_description}, allow_none=True
    )
    is_managed_externally = fields.Boolean(allow_none=True, dump_default=False)
    external_url = fields.String(allow_none=True, validate=validate_external_url)
    uuid = fields.UUID(allow_none=True)


class DashboardCopySchema(TimeRangeLimitsMixin, Schema):
    dashboard_title = fields.String(
        metadata={"description": dashboard_title_description},
        allow_none=True,
        validate=[Length(0, 500), validate_not_whitespace_only],
    )
    css = fields.String(
        metadata={"description": css_description}, validate=validate_css
    )
    json_metadata = fields.String(
        metadata={"description": json_metadata_description},
        validate=validate_json_metadata,
        required=True,
    )
    replace_metadata = fields.Boolean(
        load_default=False,
        metadata={
            "description": "Use json_metadata as the complete copy settings instead of "
            "merging with the source dashboard's settings. Defaults to false. "
            "Chart-specific settings are pruned and remapped in both modes."
        },
    )
    duplicate_slices = fields.Boolean(
        metadata={
            "description": "Whether or not to also copy all charts on the dashboard"
        }
    )
    adjust_time_ranges = fields.Boolean(
        load_default=False,
        metadata={
            "description": "Apply the changes the copy's time ranges need to fit "
            "the time range limits. Without it, a copy that needs them answers 422 "
            "with the changes in time_range_adjustments, and nothing is copied."
        },
    )
    time_range_adjustments_fingerprint = fields.String(
        load_default=None,
        allow_none=True,
        metadata={
            "description": "The time_range_adjustments_fingerprint of the 422 the "
            "caller agreed to. With it, adjust_time_ranges applies only those "
            "changes and answers a new 422 if they changed since; without it, "
            "adjust_time_ranges applies whatever changes are needed."
        },
    )


class TimeRangeAdjustmentSchema(Schema):
    kind = fields.String(metadata={"description": "time_range_limit or filter_default"})
    dashboard = fields.String(metadata={"description": "Dashboard title"})
    dashboard_key = fields.String(
        metadata={
            "description": "The source dashboard's UUID on a copy, the imported "
            "dashboard's UUID on an import"
        }
    )
    file = fields.String(
        allow_none=True, metadata={"description": "Import file of the dashboard"}
    )
    name = fields.String(
        metadata={"description": "Dashboard title for a rule, filter name otherwise"}
    )
    filter_id = fields.String(
        allow_none=True, metadata={"description": "Native filter id"}
    )
    field = fields.String(
        metadata={
            "description": "max_span, max_look_back or max_look_forward for a rule; "
            "default or applied_range for a filter"
        }
    )
    old = fields.Raw(allow_none=True, metadata={"description": "Stored value"})
    new = fields.Raw(allow_none=True, metadata={"description": "Value saved"})
    old_label = fields.String(metadata={"description": "Stored value in words"})
    new_label = fields.String(metadata={"description": "Value saved in words"})


FINGERPRINT_DESCRIPTION = (
    "Send back with adjust_time_ranges to agree to exactly these changes"
)


class TimeRangeAdjustmentsResponseSchema(Schema):
    message = fields.Raw(
        metadata={
            "description": "The changes, in words, and how to agree to them; for "
            "invalid parameters, a map of fields to their errors instead",
            "oneOf": [{"type": "string"}, {"type": "object"}],
        }
    )
    time_range_adjustments = fields.List(fields.Nested(TimeRangeAdjustmentSchema))
    time_range_adjustments_fingerprint = fields.String(
        metadata={"description": FINGERPRINT_DESCRIPTION}
    )


class TimeRangeAdjustmentsFileSchema(Schema):
    time_range_adjustments = fields.List(fields.Nested(TimeRangeAdjustmentSchema))


class TimeRangeAdjustmentsImportErrorItemSchema(Schema):
    message = fields.String()
    error_type = fields.String()
    level = fields.String()
    extra = fields.Dict(
        keys=fields.String(),
        values=fields.Nested(TimeRangeAdjustmentsFileSchema),
        metadata={
            "description": "When time ranges need changes: each dashboard file "
            "mapped to its changes, and the fingerprint",
            "properties": {
                "time_range_adjustments_fingerprint": {
                    "type": "string",
                    "description": FINGERPRINT_DESCRIPTION,
                }
            },
        },
    )


class TimeRangeAdjustmentsImportErrorSchema(Schema):
    errors = fields.List(fields.Nested(TimeRangeAdjustmentsImportErrorItemSchema))


class DashboardPutSchema(
    TimeRangeLimitsMixin, DiscardIsManagedExternallyMixin, BaseDashboardSchema
):
    # Whitespace-only titles are not rejected here, for the same reason as css
    # below: UpdateDashboardCommand checks the title only when it changes.
    dashboard_title = fields.String(
        metadata={"description": dashboard_title_description},
        allow_none=True,
        validate=Length(0, 500),
    )
    description = fields.String(
        metadata={"description": description_description},
        allow_none=True,
    )
    slug = fields.String(
        metadata={"description": slug_description},
        allow_none=True,
        validate=Length(0, 255),
    )
    editors = fields.List(
        SubjectReferenceField(
            metadata={"description": editors_description}, allow_none=True
        )
    )
    viewers = fields.List(
        SubjectReferenceField(
            metadata={"description": viewers_description}, allow_none=True
        )
    )
    position_json = fields.String(
        metadata={"description": position_json_description},
        allow_none=True,
        validate=validate_position_json,
    )
    # Not validated here: a dashboard PUT sends the full object on every save
    # (renaming, moving a chart, editing a filter all resend the unchanged
    # css), so a field-level validator would re-reject a dashboard's existing
    # css on any edit, not just an edit to css itself. UpdateDashboardCommand
    # validates it, but only when the incoming value actually differs from
    # what's stored.
    css = fields.String(
        metadata={"description": css_description},
        allow_none=True,
    )
    theme_id = fields.Integer(
        metadata={"description": "Theme ID for the dashboard"}, allow_none=True
    )
    json_metadata = fields.String(
        metadata={"description": json_metadata_description},
        allow_none=True,
        validate=validate_json_metadata,
    )
    published = fields.Boolean(
        metadata={"description": published_description}, allow_none=True
    )
    certified_by = fields.String(
        metadata={"description": certified_by_description}, allow_none=True
    )
    certification_details = fields.String(
        metadata={"description": certification_details_description}, allow_none=True
    )
    external_url = fields.String(allow_none=True, validate=validate_external_url)
    tags = fields.List(
        fields.Integer(metadata={"description": tags_description}, allow_none=True)
    )
    uuid = fields.UUID(allow_none=True)


class DashboardNativeFiltersConfigUpdateSchema(BaseDashboardSchema):
    deleted = fields.List(fields.String(), allow_none=False)
    modified = fields.List(fields.Raw(), allow_none=False)
    reordered = fields.List(fields.String(), allow_none=False)


class DashboardChartCustomizationsConfigUpdateSchema(BaseDashboardSchema):
    deleted = fields.List(fields.String(), allow_none=False)
    modified = fields.List(fields.Raw(), allow_none=False)
    reordered = fields.List(fields.String(), allow_none=False)


class DashboardColorsConfigUpdateSchema(BaseDashboardSchema):
    color_namespace = fields.String(allow_none=True)
    color_scheme = fields.String(allow_none=True)
    map_label_colors = fields.Dict(allow_none=False)
    shared_label_colors = SharedLabelsColorsField(
        metadata={"type": "array", "items": {"type": "string"}}
    )
    label_colors = fields.Dict(allow_none=False)
    color_scheme_domain = fields.List(fields.String(), allow_none=False)


class DashboardTimeRangeLimitsPutSchema(Schema):
    global_revision = fields.Integer(
        allow_none=True,
        metadata={"description": "Accepted and ignored: the global has no revisions."},
    )
    policy = fields.Raw(
        required=True,
        allow_none=True,
        metadata={
            "description": "The dashboard's time range limits, or null to remove them."
        },
    )

    # pylint: disable=unused-argument
    @validates_schema(skip_on_field_errors=True)
    def validate_policy(self, data: dict[str, Any], **kwargs: Any) -> None:
        try:
            parse_time_range_limits(data["policy"])
        except TimeRangeLimitsInvalidError as ex:
            raise ValidationError(limits_shape_error("policy", ex)) from ex


class DashboardScreenshotPostSchema(Schema):
    dataMask = fields.Dict(  # noqa: N815
        keys=fields.Str(),
        values=fields.Raw(),
        metadata={"description": "An object representing the data mask."},
    )
    activeTabs = fields.List(  # noqa: N815
        fields.Str(), metadata={"description": "A list representing active tabs."}
    )
    anchor = fields.String(
        metadata={"description": "A string representing the anchor."}
    )
    urlParams = fields.List(  # noqa: N815
        fields.Tuple(
            (fields.Str(), fields.Str()),
        ),
        metadata={"description": "A list of tuples, each containing two strings."},
    )
    chartStates = fields.Dict(  # noqa: N815
        allow_none=True,
        metadata={
            "description": (
                "An object mapping chart ids to their client-side state, such as "
                "table sort order, so the rendered screenshot matches the dashboard."
            )
        },
    )


class ChartFavStarResponseResult(Schema):
    id = fields.Integer(metadata={"description": "The Chart id"})
    value = fields.Boolean(metadata={"description": "The FaveStar value"})


class GetFavStarIdsSchema(Schema):
    result = fields.List(
        fields.Nested(ChartFavStarResponseResult),
        metadata={
            "description": "A list of results for each corresponding chart in the request"  # noqa: E501
        },
    )


class ImportV1DashboardSchema(Schema):
    dashboard_title = fields.String(required=True)
    description = fields.String(allow_none=True)
    # Unlike DashboardPutSchema, this is validated unconditionally, even for
    # a value that matches what's already stored under the same uuid. A ZIP
    # bundle is an untrusted input -- it may come from another instance, a
    # different export era, or a tampered file -- so there's no equivalent
    # to the PUT grandfather clause here: exempting "unchanged" css would
    # only be safe if the existing row itself were still known-safe, which
    # this path can't establish. A bundle carrying css that predates this
    # check needs its css cleaned (or dropped) before it's importable again.
    css = fields.String(allow_none=True, validate=validate_css)
    slug = fields.String(allow_none=True)
    uuid = fields.UUID(required=True)
    position = fields.Dict()
    metadata = fields.Dict()
    version = fields.String(required=True)
    is_managed_externally = fields.Boolean(allow_none=True, dump_default=False)
    external_url = fields.String(allow_none=True, validate=validate_external_url)
    certified_by = fields.String(allow_none=True)
    certification_details = fields.String(allow_none=True)
    published = fields.Boolean(allow_none=True)
    tags = fields.List(fields.String(), allow_none=True)
    roles = fields.List(fields.Raw(), allow_none=True, load_only=True)
    theme_uuid = fields.UUID(allow_none=True)
    theme_id = fields.Integer(allow_none=True)
    extra = fields.Dict(allow_none=True, load_only=True)

    @validates("metadata")
    def validate_metadata(self, value: dict[str, Any], **kwargs: Any) -> None:
        """Reject invalid imported refresh settings and time range limits."""
        # One validator for both: marshmallow skips a field's later validators
        # once one has failed.
        errors: dict[str, list[str]] = {
            error.field: [error.message] for error in check_refresh_policy(value)
        }
        try:
            parse_written_policy(value.get(TIME_RANGE_LIMITS_KEY))
        except TimeRangeLimitsInvalidError as ex:
            errors.update(limits_shape_error(TIME_RANGE_LIMITS_KEY, ex))
        if errors:
            raise ValidationError(errors)

    # pylint: disable=unused-argument
    @validates_schema(skip_on_field_errors=True)
    def validate_stricter_than_global(
        self, data: dict[str, Any], **kwargs: Any
    ) -> None:
        from superset.models.dashboard import Dashboard

        raw = (data.get("metadata") or {}).get(TIME_RANGE_LIMITS_KEY)

        def find_existing() -> Dashboard | None:
            from superset.commands.importers.v1.utils import find_existing_for_import

            # The row the import overwrites or restores, as import_dashboard finds it.
            existing = find_existing_for_import(Dashboard, data["uuid"])
            if existing is None and (slug := data.get("slug")) is not None:
                existing = (
                    db.session.query(Dashboard)
                    .filter(Dashboard.slug == slug, Dashboard.deleted_at.is_(None))
                    .one_or_none()
                )
            return existing

        if errors := check_stricter_than_global(
            parse_written_policy(raw), None, "dashboard"
        ):
            if (existing := find_existing()) is not None:
                errors = imported_dashboard_errors(
                    raw, stored_limits(existing.json_metadata)
                )
        if errors:
            raise ValidationError(
                {"metadata": limits_errors(TIME_RANGE_LIMITS_KEY, errors)}
            )


class EmbeddedDashboardConfigSchema(Schema):
    allowed_domains = fields.List(fields.String(), required=True)


class EmbeddedDashboardResponseSchema(Schema):
    uuid = fields.String()
    allowed_domains = fields.List(fields.String())
    dashboard_id = fields.String()
    changed_on = fields.DateTime()
    changed_by = fields.Nested(UserSchema)


class DashboardCacheScreenshotResponseSchema(Schema):
    cache_key = fields.String(metadata={"description": "The cache key"})
    dashboard_url = fields.String(
        metadata={"description": "The url to render the dashboard"}
    )
    image_url = fields.String(
        metadata={"description": "The url to fetch the screenshot"}
    )
    task_status = fields.String(
        metadata={"description": "The status of the async screenshot"}
    )
    task_timeout_seconds = fields.Integer(
        metadata={
            "description": (
                "The client wait budget for the Pending and Computing task states"
            )
        }
    )
    task_updated_at = fields.String(
        metadata={"description": "The timestamp of the last change in status"}
    )


class CacheScreenshotSchema(Schema):
    dataMask = fields.Dict(keys=fields.Str(), values=fields.Raw(), required=False)  # noqa: N815
    activeTabs = fields.List(fields.Str(), required=False)  # noqa: N815
    anchor = fields.Str(required=False)
    urlParams = fields.List(  # noqa: N815
        fields.List(fields.Str(), validate=lambda x: len(x) == 2), required=False
    )
    permalinkKey = fields.Str(required=False)  # noqa: N815
    chartStates = fields.Dict(required=False, allow_none=True)  # noqa: N815


class DashboardExportXlsxPostSchema(Schema):
    active_data_mask = fields.Dict(
        keys=fields.Str(),
        values=fields.Dict(),
        load_default=dict,
        metadata={
            "description": "Live dashboard filter state keyed by native filter id, "
            "each carrying an extraFormData object."
        },
    )
    mode = fields.String(
        load_default="data",
        validate=OneOf(["data", "images"]),
        metadata={
            "description": "Export mode: 'data' streams each chart's tabular result "
            "(default); 'images' embeds non-table charts as rendered images and "
            "keeps table charts tabular."
        },
    )


class DashboardExportXlsxResponseSchema(Schema):
    job_id = fields.String(
        metadata={"description": "Correlation id for the async export task"}
    )

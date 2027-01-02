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

"""Static scan: MCP code must not format exceptions into client output.

Every ``except ... as exc`` handler in ``superset/mcp_service``, and every
function that takes an exception argument, is scanned. Any expression that
turns the exception into text (``str(exc)``, ``repr(exc)``, ``f"{exc}"``,
``"%s" % exc``, ``exc.args``, ``exc.message``, ``exc.normalized_messages()``,
``bounded_exception_message(exc)`` and similar) is a finding, unless it is
passed only to a server-side logger, used in a comparison, or
the handler is listed in ``HOST_MESSAGE_HANDLERS``.

Failures go through ``superset.mcp_service.utils.tool_errors`` instead, whose
``safe_error`` applies the HTTP API's rule: Superset's own message for a
signed-in user, the generic message for an embedded guest, and a fixed message
for exceptions Superset did not raise. The exception itself is logged.

``HOST_MESSAGE_HANDLERS`` lists handlers whose exception text Superset writes
for the caller, such as request validation messages, and which carries no
warehouse data. Database, driver, provider and warehouse exceptions must never
be listed there.
"""

from __future__ import annotations

import ast
import builtins
import importlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

MCP_ROOT = Path(__file__).resolve().parents[3] / "superset" / "mcp_service"

# Attributes that carry an exception's text.
TEXT_ATTRIBUTES = frozenset(
    {
        "args",
        "detail",
        "description",
        "error",
        "errors",
        "message",
        "messages",
        "msg",
        "normalized_messages",
        "orig",
    }
)

# Functions that return (a sanitized or bounded form of) an exception's text.
TEXT_FUNCTIONS = frozenset(
    {
        "str",
        "repr",
        "format",
        "bounded_exception_message",
        "_safe_exception_message",
        "_sanitize_validation_error",
        "sanitize_error_message",
        "sanitize_for_log",
    }
)

# Server-side sinks: a call on one of these receivers only writes a log.
LOGGER_NAMES = frozenset({"logger", "logging", "log", "_logger", "stderr"})
LOGGER_METHODS = frozenset({"_log_warning", "_log_error", "_log_info"})

# Helpers that take the exception object and never return its text.
SANITIZING_HELPERS = frozenset(
    {
        "internal_error_response",
        "log_tool_exception",
        "public_query_error",
        "report_tool_error",
        "safe_error",
        "tool_error_message",
    }
)

# Modules that build no tool response or ctx notification from a caught
# exception, with the reason.
SERVER_SIDE_MODULES: dict[str, str] = {
    "jwt_verifier.py": (
        "token verification reads the JOSE error code to choose a fixed "
        "failure reason; exception text only goes to the server log"
    ),
    "utils/tool_errors.py": (
        "the helpers themselves: client text comes only from safe_error and "
        "public_query_error; "
        "covered by utils/test_tool_errors.py"
    ),
    "middleware.py": (
        "last-resort handler: client text goes through "
        "_sanitize_error_for_logging and is covered by test_middleware.py"
    ),
}

TIME_RANGE_LIMIT_MESSAGE = (
    "time range limit text Superset writes from the policy and the caller's "
    "own range; TIME_RANGE_LIMIT_ERROR is in SAFE_ERROR_TYPES"
)

# (relative path, enclosing function, caught types, per-function handler index)
# Handler indices are one-based in source order; exception parameters use zero.
# -> why the exception text is a host-owned message for the caller.
HOST_MESSAGE_HANDLERS: dict[tuple[str, str, str, int], str] = {
    (
        "result_contract.py",
        "_exception_error_code",
        "parameter Exception",
        0,
    ): (
        "classification only: the text is compared with the worker's fixed "
        "busy/deadline and the size guard's refusal prefixes, and the class "
        "name is mapped to a fixed error-code vocabulary; neither reaches the "
        "client"
    ),
    (
        "result_contract.py",
        "on_call_tool",
        "(ToolError, ValidationError, NotFoundError)",
        2,
    ): (
        "FastMCP tool, argument-validation and unknown-tool errors raised "
        "outside the compatibility boundary; the client receives the same "
        "text when the result contract is off"
    ),
    (
        "version_history.py",
        "_restore_refusal",
        "parameter Exception",
        0,
    ): (
        "user-facing restore refusals written by superset.versioning.restore "
        "(missing datasource, pruned or recycled child history, purge race), "
        "the restore command's conflict message, canvas definition issues "
        "and the time range limits check's fixed 'could not be verified' "
        "message; every other exception returns None first"
    ),
    (
        "version_history.py",
        "_validation_refusal",
        "parameter Exception",
        0,
    ): (
        "field-keyed validation messages Superset writes: the time range "
        "limits restore check and the restore command's invalid_exc (the "
        "native filter target check a dashboard update also runs); every "
        "other exception returns None first"
    ),
    (
        "dashboard_scope_sql.py",
        "scope_execute_sql_request",
        "SupersetSecurityException",
        1,
    ): "access-denied message written by security_manager.raise_for_access",
    (
        "dashboard/tool/get_dashboard_data.py",
        "get_dashboard_data",
        "ValidationError",
        3,
    ): "GetChartDataRequest validator messages about the caller's applied_filters",
    (
        "dashboard_scope.py",
        "intersect_time_ranges",
        "ValueError",
        1,
    ): "host date parser validation of the caller's time range",
    (
        "dashboard/tool/manage_native_filters.py",
        "_validate_update_type_compat",
        "ValueError",
        1,
    ): "native-filter type field validation of the caller's update",
    (
        "chart/schemas.py",
        "validate_roles_and_outputs",
        "ValueError",
        1,
    ): "Bullet output-reference validation of the caller's order_by",
    (
        "chart/plugins/gantt.py",
        "canonical_column",
        "AmbiguousDatasetReferenceError",
        1,
    ): "host resolver names the caller's ambiguous physical column",
    (
        "chart/plugins/gantt.py",
        "canonical_metric",
        "AmbiguousDatasetReferenceError",
        1,
    ): "host resolver names the caller's ambiguous saved metric",
    (
        "chart/plugins/gantt.py",
        "build_query_dicts",
        "ValueError",
        1,
    ): "host Gantt query-field validation before any database query",
    (
        "semantic_layer/tool/get_table.py",
        "_resolve_external_view",
        "SupersetSecurityException",
        1,
    ): "access-denied message written by security_manager.raise_for_access",
    (
        "server.py",
        "_create_auth_provider",
        "Exception",
        2,
    ): "startup-only operator guidance includes the exception class name, not its text",
    (
        "chart/tool/get_chart_sql.py",
        "_sql_from_form_data",
        "(MarshmallowValidationError, DateArithmeticOutOfRangeError)",
        1,
    ): (
        "query-context schema validation of the caller's form_data, such as "
        "the date parser's text about an unparsable or out-of-range time "
        "range; it follows the guest redaction rule and the message budget"
    ),
    (
        "chart/tool/get_chart_data.py",
        "_query_context_validation_error",
        "parameter MarshmallowValidationError | DateArithmeticOutOfRangeError",
        0,
    ): (
        "query-context schema validation, such as the date parser's text "
        "about an unparsable or out-of-range time range; it follows the "
        "guest redaction rule and the message budget"
    ),
    (
        "dataset/tool/query_dataset.py",
        "_time_range_error",
        "parameter TimeRangeAmbiguousError | TimeRangeParseFailError",
        0,
    ): (
        "the date parser's text about the caller's unparsable time range; "
        "normalized messages follow the guest redaction rule and the message "
        "budget"
    ),
    (
        "chart/validation/dataset_validator.py",
        "_build_ambiguous_reference_error",
        "parameter AmbiguousDatasetReferenceError",
        0,
    ): "names the caller's ambiguous column reference and its dataset matches",
    (
        "chart/validation/schema_validator.py",
        "_enhance_validation_error",
        "parameter PydanticValidationError",
        0,
    ): "pydantic validation messages for the caller's chart config",
    (
        "dataset/tool/create_dataset.py",
        "_classify_invalid_error",
        "parameter DatasetInvalidError",
        0,
    ): "CreateDatasetCommand validation messages about the caller's input",
    (
        "utils/schema_utils.py",
        "__init__",
        "parameter Exception",
        0,
    ): (
        "JSONParseError message: JSON parser position text about the caller's "
        "own argument string"
    ),
    (
        "utils/validation.py",
        "validation_message",
        "parameter Exception",
        0,
    ): (
        "renders only field locations and fixed reasons from pydantic errors "
        "of the caller's arguments"
    ),
    (
        "canvas/tool/apply_canvas_draft_ops.py",
        "_apply_canvas_draft_ops_impl",
        "ValidationError",
        1,
    ): "pydantic locations and messages for the caller's draft operations",
    (
        "canvas/tool/convert_dashboard_to_canvas.py",
        "_convert_dashboard_to_canvas_impl",
        "ValidationError",
        1,
    ): "CanvasFromDashboardSchema validation messages about the caller's input",
    (
        "canvas/tool/convert_dashboard_to_canvas.py",
        "_convert_dashboard_to_canvas_impl",
        "CanvasInvalidError",
        3,
    ): "CreateCanvasCommand validation messages about the caller's canvas",
    (
        "canvas/tool/create_canvas.py",
        "_create_canvas_impl",
        "ValidationError",
        1,
    ): "CanvasPostSchema validation messages about the caller's canvas",
    (
        "canvas/tool/create_canvas.py",
        "_create_canvas_impl",
        "CanvasInvalidError",
        2,
    ): "CreateCanvasCommand validation messages about the caller's canvas",
    (
        "canvas/tool/get_canvas.py",
        "_get_canvas_impl",
        "DefinitionVersionError",
        1,
    ): "fixed text naming the stored and supported definition versions",
    (
        "canvas/tool/get_canvas_data.py",
        "_load",
        "DefinitionVersionError",
        2,
    ): "fixed text naming the stored and supported definition versions",
    (
        "canvas/tool/preview_widget.py",
        "_definition",
        "DefinitionVersionError",
        2,
    ): "fixed text naming the stored and supported definition versions",
    (
        "canvas/tool/update_canvas.py",
        "_update_canvas_impl",
        "ValidationError",
        1,
    ): "CanvasPutSchema validation messages about the caller's changes",
    (
        "canvas/tool/update_canvas.py",
        "_update_canvas_impl",
        "CanvasInvalidError",
        2,
    ): "UpdateCanvasCommand validation messages about the caller's changes",
    (
        "canvas/tool/duplicate_canvas.py",
        "_duplicate_canvas_impl",
        "ValidationError",
        1,
    ): "CanvasDuplicateSchema validation messages about the caller's title",
    (
        "canvas/tool/duplicate_canvas.py",
        "_duplicate_canvas_impl",
        "CanvasInvalidError",
        4,
    ): "CreateCanvasCommand validation messages about the caller's canvas",
    (
        "chart/chart_utils.py",
        "validate_gantt_form_data",
        "ValidationError",
        1,
    ): "pydantic validation messages for the merged Gantt config",
    (
        "chart/plugins/bullet.py",
        "_render_model_error",
        "BulletOutputError",
        1,
    ): (
        "MCP exception raised by the Bullet resolvers with host text and a "
        "fixed error_type"
    ),
    (
        "chart/plugins/bullet.py",
        "ascii_preview",
        "BulletOutputError",
        1,
    ): (
        "MCP exception raised by the Bullet resolvers with host text and a "
        "fixed error_type"
    ),
    (
        "chart/plugins/bullet.py",
        "sanitize_data_rows",
        "BulletOutputError",
        1,
    ): (
        "MCP exception raised by the Bullet resolvers with host text and a "
        "fixed error_type"
    ),
    (
        "chart/plugins/bullet.py",
        "sanitize_data_rows",
        "BulletOutputError",
        2,
    ): (
        "MCP exception raised by the Bullet resolvers with host text and a "
        "fixed error_type"
    ),
    (
        "chart/plugins/bullet.py",
        "vega_lite_preview",
        "BulletOutputError",
        1,
    ): (
        "MCP exception raised by the Bullet resolvers with host text and a "
        "fixed error_type"
    ),
    (
        "chart/plugins/gantt.py",
        "normalize_column_refs",
        "ValidationError",
        1,
    ): "pydantic validation messages for the host-built Gantt config",
    (
        "chart/plugins/geographic.py",
        "normalize_query_result",
        "ValueError",
        1,
    ): (
        "host validators over in-memory result rows; TypeError and KeyError are"
        " handled separately"
    ),
    (
        "chart/preview_utils.py",
        "_prepare_gauge_preview",
        "ValueError",
        1,
    ): "Gauge control validation messages written by the MCP",
    (
        "chart/tool/delete_chart.py",
        "delete_chart",
        "ChartDeleteFailedReportsExistError",
        3,
    ): "DeleteChartCommand text naming the alerts or reports that block the delete",
    (
        "chart/tool/get_chart_info.py",
        "_attach_dashboard_filters",
        "ChartNotOnDashboardError",
        2,
    ): "MCP exception naming the chart and dashboard ids",
    (
        "chart/tool/get_chart_info.py",
        "_attach_dashboard_filters",
        "DashboardNotFoundError",
        1,
    ): "fixed not-found text for the requested dashboard id",
    (
        "chart/tool/update_chart.py",
        "_validate_update_against_dataset",
        "GanttSemanticNormalizationError",
        1,
    ): "Gantt column-role validation text written by the MCP",
    (
        "chart/tool/update_chart.py",
        "_validate_update_against_dataset",
        "ValueError",
        2,
    ): "wraps only the chart plugin's validate_merged_form_data",
    (
        "chart/tool/update_chart.py",
        "_validate_update_against_semantic_view",
        "ValueError",
        1,
    ): "wraps only the chart plugin's validate_merged_form_data",
    (
        "chart/tool/update_chart.py",
        "update_chart",
        "GanttSemanticNormalizationError",
        3,
    ): "Gantt column-role validation text written by the MCP",
    (
        "chart/tool/update_chart.py",
        "_resolve_and_normalize_update_config",
        "GanttSemanticNormalizationError",
        2,
    ): "Gantt column-role validation text written by the MCP",
    (
        "chart/tool/update_chart.py",
        "_resolve_and_normalize_update_config",
        "ValueError",
        1,
    ): "wraps only the chart plugin's resolve_update_config",
    (
        "chart/tool/update_chart_preview.py",
        "update_chart_preview",
        "GanttSemanticNormalizationError",
        7,
    ): "Gantt column-role validation text written by the MCP",
    (
        "chart/tool/update_chart_preview.py",
        "update_chart_preview",
        "ValueError",
        1,
    ): (
        "wraps only the chart plugin's resolve_update_config and "
        "validate_merged_form_data"
    ),
    (
        "chart/tool/update_chart_preview.py",
        "update_chart_preview",
        "ValueError",
        3,
    ): (
        "wraps only the chart plugin's resolve_update_config and "
        "validate_merged_form_data"
    ),
    (
        "chart/validation/pipeline.py",
        "validate_request_with_warnings",
        "GanttSemanticNormalizationError",
        1,
    ): "Gantt column-role validation text written by the MCP",
    (
        "chart/validation/pipeline.py",
        "validate_request_with_warnings",
        "ValueError",
        3,
    ): (
        "column canonicalization raises only AmbiguousDatasetReferenceError "
        "with host text"
    ),
    (
        "dashboard/tool/apply_dashboard_filters.py",
        "apply_dashboard_filters",
        "_FilterApplyError",
        1,
    ): (
        "tool-internal exception raised with text built from the request and "
        "the dashboard's filter config"
    ),
    (
        "dashboard/tool/delete_dashboard.py",
        "delete_dashboard",
        "DashboardDeleteFailedReportsExistError",
        4,
    ): "DeleteDashboardCommand text naming the alerts or reports that block the delete",
    (
        "dashboard/tool/manage_dashboard_markdown.py",
        "manage_dashboard_markdown",
        "(_ComponentOperationError, ComponentPlacementError)",
        2,
    ): (
        "tool-internal validation messages built from component ids, tab names "
        "and layout coordinates; no database or driver exception text"
    ),
    (
        "dashboard/tool/move_dashboard_component.py",
        "move_dashboard_component",
        "ComponentPlacementError",
        2,
    ): (
        "placement validation messages built from component ids, tab names "
        "and layout coordinates; no database or driver exception text"
    ),
    (
        "dashboard/tool/manage_native_filters.py",
        "manage_native_filters",
        "DashboardInvalidError",
        5,
    ): "UpdateDashboardCommand validation messages written by Superset",
    (
        "dashboard/tool/manage_native_filters.py",
        "manage_native_filters",
        "TagForbiddenError",
        4,
    ): "validate_tags permission text",
    (
        "dashboard/tool/manage_native_filters.py",
        "manage_native_filters",
        "_FilterValidationError",
        1,
    ): "tool-internal exception raised with text built from filter fields and types",
    (
        "dashboard/tool/update_dashboard.py",
        "_validate_update_request",
        "MarshmallowValidationError",
        1,
    ): "validate_css text for the caller's CSS",
    (
        "dashboard/tool/update_dashboard.py",
        "_validate_update_request",
        "TagForbiddenError",
        2,
    ): "validate_tags permission text",
    (
        "dashboard/tool/update_dashboard.py",
        "_validate_update_request",
        "TagNotFoundValidationError",
        3,
    ): "validate_tags text naming the missing tag id",
    (
        "dashboard/tool/update_dashboard.py",
        "_validate_metadata_overrides",
        "ValueError",
        1,
    ): "the tool's own metadata clash check",
    (
        "dataset/tool/create_dataset.py",
        "create_dataset",
        "DatasetSoftDeletedTwinExistsError",
        1,
    ): "CreateDatasetCommand restore-or-rename text with the soft-deleted twin's uuid",
    (
        "dataset/tool/create_dataset_column.py",
        "create_dataset_column",
        "DatasetInvalidError",
        5,
    ): "UpdateDatasetCommand validation messages about the caller's update",
    (
        "dataset/tool/create_dataset_column.py",
        "create_dataset_column",
        "DatasetSoftDeletedTwinExistsError",
        4,
    ): "UpdateDatasetCommand restore-or-rename text with the soft-deleted twin's uuid",
    (
        "dataset/tool/create_dataset_metric.py",
        "create_dataset_metric",
        "DatasetInvalidError",
        5,
    ): "UpdateDatasetCommand validation messages about the caller's update",
    (
        "dataset/tool/create_dataset_metric.py",
        "create_dataset_metric",
        "DatasetSoftDeletedTwinExistsError",
        4,
    ): "UpdateDatasetCommand restore-or-rename text with the soft-deleted twin's uuid",
    (
        "dataset/tool/create_virtual_dataset.py",
        "create_virtual_dataset",
        "DatasetInvalidError",
        2,
    ): "create/update dataset command validation messages about the caller's input",
    (
        "dataset/tool/create_virtual_dataset.py",
        "create_virtual_dataset",
        "DatasetSoftDeletedTwinExistsError",
        1,
    ): "CreateDatasetCommand restore-or-rename text with the soft-deleted twin's uuid",
    (
        "dataset/tool/delete_dataset_metric.py",
        "delete_dataset_metric",
        "DatasetInvalidError",
        5,
    ): "UpdateDatasetCommand validation messages about the caller's update",
    (
        "dataset/tool/delete_dataset_metric.py",
        "delete_dataset_metric",
        "DatasetSoftDeletedTwinExistsError",
        4,
    ): "UpdateDatasetCommand restore-or-rename text with the soft-deleted twin's uuid",
    (
        "dataset/tool/update_dataset.py",
        "update_dataset",
        "DatasetInvalidError",
        7,
    ): "UpdateDatasetCommand validation messages about the caller's update",
    (
        "dataset/tool/update_dataset_column.py",
        "update_dataset_column",
        "DatasetInvalidError",
        5,
    ): "UpdateDatasetCommand validation messages about the caller's update",
    (
        "dataset/tool/update_dataset_column.py",
        "update_dataset_column",
        "DatasetSoftDeletedTwinExistsError",
        4,
    ): "UpdateDatasetCommand restore-or-rename text with the soft-deleted twin's uuid",
    (
        "dataset/tool/update_dataset_metric.py",
        "update_dataset_metric",
        "DatasetInvalidError",
        5,
    ): "UpdateDatasetCommand validation messages about the caller's update",
    (
        "dataset/tool/update_dataset_metric.py",
        "update_dataset_metric",
        "DatasetSoftDeletedTwinExistsError",
        4,
    ): "UpdateDatasetCommand restore-or-rename text with the soft-deleted twin's uuid",
    (
        "semantic_layer/compatibility_errors.py",
        "compatibility_error_response",
        "parameter Exception",
        0,
    ): (
        "only the AmbiguousDimensionError branch renders text: "
        "resolve_dimensions ambiguity naming the caller's dimensions"
    ),
    (
        "semantic_layer/tool/get_compatible_dimensions.py",
        "_resolve_compatible_dimensions",
        "SupersetSecurityException",
        1,
    ): "access-denied text from SemanticView.raise_for_access",
    (
        "semantic_layer/tool/get_compatible_metrics.py",
        "_resolve_compatible_metrics",
        "SupersetSecurityException",
        1,
    ): "access-denied text from SemanticView.raise_for_access",
    (
        "semantic_layer/tool/list_metrics.py",
        "_collect_external_metrics",
        "AmbiguousDimensionError",
        3,
    ): "resolve_dimensions ambiguity text naming the caller's dimensions",
    (
        "semantic_layer/tool/list_metrics.py",
        "list_metrics",
        "SupersetSecurityException",
        1,
    ): "access-denied text from SemanticView.raise_for_access",
    (
        "sql_lab/tool/execute_sql.py",
        "execute_sql",
        "SupersetSecurityException",
        1,
    ): "access-denied text from security_manager.raise_for_access",
    (
        "theme/tool/create_theme.py",
        "create_theme",
        "(TypeError, json.JSONDecodeError)",
        1,
    ): "json.loads position text about the caller's own json_data",
    (
        "theme/tool/create_theme.py",
        "create_theme",
        "ThemeInvalidError",
        3,
    ): "CreateThemeCommand validation messages about the caller's input",
    (
        "theme/tool/create_theme.py",
        "create_theme",
        "ValidationError",
        2,
    ): "theme schema validation messages about the caller's config",
    (
        "utils/schema_utils.py",
        "field_validation_error",
        "ValueError",
        2,
    ): (
        "wraps pydantic validators of caller input; the formatter in "
        "utils/validation.py renders fixed reasons"
    ),
    (
        "utils/validation.py",
        "_chart_config_union_marker",
        "ValidationError",
        1,
    ): "validates a constant diagnostic input and returns only a union location label",
    (
        "chart/compile.py",
        "_compile_chart",
        "(TimeRangeLimitError, TimeRangeLimitsUnavailableError)",
        2,
    ): TIME_RANGE_LIMIT_MESSAGE,
    (
        "chart/preview_utils.py",
        "generate_preview_from_form_data",
        "(TimeRangeLimitError, TimeRangeLimitsUnavailableError)",
        1,
    ): TIME_RANGE_LIMIT_MESSAGE,
    (
        "chart/response_preflight.py",
        "time_range_limit_error",
        "parameter TimeRangeLimitError | TimeRangeLimitsUnavailableError",
        0,
    ): TIME_RANGE_LIMIT_MESSAGE,
    (
        "dashboard/tool/governance_utils.py",
        "time_range_limits_error",
        "TimeRangeLimitsUnavailableError",
        1,
    ): TIME_RANGE_LIMIT_MESSAGE,
    (
        "dashboard/tool/manage_native_filters.py",
        "manage_native_filters",
        "TimeRangeLimitsUnavailableError",
        7,
    ): TIME_RANGE_LIMIT_MESSAGE,
    (
        "dataset/tool/query_dataset.py",
        "_query_dataset",
        "(TimeRangeLimitError, TimeRangeLimitsUnavailableError)",
        3,
    ): TIME_RANGE_LIMIT_MESSAGE,
    (
        "semantic_layer/tool/get_table.py",
        "_get_table",
        "(TimeRangeLimitError, TimeRangeLimitsUnavailableError)",
        3,
    ): TIME_RANGE_LIMIT_MESSAGE,
    (
        "dashboard/tool/duplicate_dashboard.py",
        "_invalid_copy_response",
        "parameter CommandInvalidError",
        0,
    ): (
        "copy command validation messages for the caller's title and time range limits"
    ),
    (
        "widgets/tool/get_widget_control_schema.py",
        "_get_widget_control_schema_impl",
        "SchemaPathError",
        1,
    ): "names the caller's unresolvable control-schema path segment",
}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    function: str
    caught: str
    source: str
    handler: int = 0

    @property
    def key(self) -> tuple[str, str, str, int]:
        return (self.path, self.function, self.caught, self.handler)

    def __str__(self) -> str:
        return (
            f"{self.path}:{self.line} in {self.function} "
            f"(except {self.caught}, handler {self.handler}): {self.source}"
        )


def _is_exception_ref(node: ast.AST, names: set[str]) -> bool:
    """Whether ``node`` is the exception or a text attribute chain on it."""
    if isinstance(node, ast.Name):
        return node.id in names
    if isinstance(node, ast.Call):
        return _is_exception_ref(node.func, names)
    if isinstance(node, ast.Subscript):
        return _is_exception_ref(node.value, names)
    if isinstance(node, ast.Attribute):
        if node.attr in TEXT_ATTRIBUTES:
            return _is_exception_ref(node.value, names)
        if node.attr == "__name__":
            # type(exc).__name__
            inner = node.value
            return (
                isinstance(inner, ast.Call)
                and isinstance(inner.func, ast.Name)
                and inner.func.id == "type"
                and bool(inner.args)
                and _is_exception_ref(inner.args[0], names)
            )
    return False


def _mentions_exception(node: ast.AST, names: set[str]) -> bool:
    return any(_is_exception_ref(child, names) for child in ast.walk(node))


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _is_server_side_call(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Attribute):
        if func.attr in LOGGER_METHODS:
            return True
        receiver = func.value
        if isinstance(receiver, ast.Name) and receiver.id in LOGGER_NAMES:
            return True
        if isinstance(receiver, ast.Attribute) and receiver.attr in LOGGER_NAMES:
            return True
    return _call_name(node) in SANITIZING_HELPERS | {"isinstance"}


def _is_text_call(node: ast.Call, names: set[str]) -> bool:
    """Whether a call renders the exception as text."""
    name = _call_name(node)
    if name in TEXT_FUNCTIONS or (
        name == "format" and isinstance(node.func, ast.Attribute)
    ):
        return any(_mentions_exception(arg, names) for arg in node.args)
    return (
        name == "getattr"
        and len(node.args) >= 2
        and _mentions_exception(node.args[0], names)
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value in TEXT_ATTRIBUTES
    )


def _is_leak(node: ast.AST, names: set[str]) -> bool:
    """Whether ``node`` itself renders the exception as text."""
    if isinstance(node, ast.Call) and _is_text_call(node, names):
        return True
    if isinstance(node, ast.FormattedValue):
        return _mentions_exception(node.value, names)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        return _mentions_exception(node.right, names)
    # exc.message, exc.normalized_messages(), type(exc).__name__ ...
    return isinstance(node, (ast.Attribute, ast.Call)) and _is_exception_ref(
        node, names
    )


def _is_pruned(node: ast.AST) -> bool:
    """Whether nothing under ``node`` can reach a client."""
    if isinstance(
        node,
        (ast.Compare, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda),
    ):
        return True
    if isinstance(node, ast.Call):
        return _is_server_side_call(node)
    # A structured field such as exc.query_id or exc.error.error_type.
    return (
        isinstance(node, ast.Attribute)
        and node.attr not in TEXT_ATTRIBUTES
        and isinstance(node.value, (ast.Name, ast.Attribute))
    )


def _text_leaks(node: ast.AST, names: set[str]) -> list[ast.AST]:
    """Expressions under ``node`` that render the exception as text."""
    if isinstance(node, ast.Call) and _is_server_side_call(node):
        return []
    if _is_leak(node, names):
        return [node]
    if _is_pruned(node):
        return []
    return [
        leak
        for child in ast.iter_child_nodes(node)
        for leak in _text_leaks(child, names)
    ]


def _enclosing_functions(tree: ast.AST) -> dict[int, str]:
    """Map each handler node id to the name of its enclosing function."""
    owners: dict[int, str] = {}

    def visit(node: ast.AST, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, child.name)
            else:
                if isinstance(child, ast.ExceptHandler):
                    owners[id(child)] = owner
                visit(child, owner)

    visit(tree, "<module>")
    return owners


def _is_exception_class(node: ast.AST, namespace: dict[str, Any]) -> bool:
    """Whether every member of an annotation such as ``A | B`` is an exception."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _is_exception_class(node.left, namespace) and _is_exception_class(
            node.right, namespace
        )
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            return _is_exception_class(
                ast.parse(node.value, mode="eval").body, namespace
            )
        except SyntaxError:
            return False
    if isinstance(node, ast.Name):
        value = namespace.get(node.id, getattr(builtins, node.id, None))
        return isinstance(value, type) and issubclass(value, BaseException)
    return False


def _exception_parameters(
    function: ast.FunctionDef | ast.AsyncFunctionDef, namespace: dict[str, Any]
) -> dict[str, str]:
    arguments = function.args
    return {
        argument.arg: ast.unparse(argument.annotation)
        for argument in (
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
        )
        if argument.annotation is not None
        and _is_exception_class(argument.annotation, namespace)
    }


def scan_source(
    source: str, path: str, namespace: dict[str, Any] | None = None
) -> list[Finding]:
    """Scan ``except`` handlers, and functions that take an exception argument.

    ``namespace`` resolves parameter annotations; without it only builtin
    exception classes are recognized.
    """
    tree = ast.parse(source)
    owners = _enclosing_functions(tree)
    namespace = namespace or {}
    findings: list[Finding] = []

    def collect(
        body: list[ast.stmt],
        names: set[str],
        function: str,
        caught: str,
        handler: int,
    ) -> None:
        seen: set[int] = set()
        for statement in body:
            for leak in _text_leaks(statement, names):
                line: int = getattr(leak, "lineno", 0)
                if line in seen:
                    continue
                seen.add(line)
                findings.append(
                    Finding(
                        path=path,
                        line=line,
                        function=function,
                        caught=caught,
                        source=ast.unparse(leak),
                        handler=handler,
                    )
                )

    handler_counts: dict[str, int] = {}
    handler_indices: dict[int, int] = {}
    for handler_node in sorted(
        (node for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler)),
        key=lambda node: node.lineno,
    ):
        owner = owners.get(id(handler_node), "<module>")
        handler_counts[owner] = handler_counts.get(owner, 0) + 1
        handler_indices[id(handler_node)] = handler_counts[owner]

    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and node.name:
            caught = ast.unparse(node.type) if node.type else "BaseException"
            collect(
                node.body,
                {node.name},
                owners.get(id(node), "<module>"),
                caught,
                handler_indices[id(node)],
            )
        elif (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name not in TEXT_FUNCTIONS
        ):
            for name, annotation in _exception_parameters(node, namespace).items():
                collect(node.body, {name}, node.name, f"parameter {annotation}", 0)
    return findings


def scan_mcp_service() -> list[Finding]:
    findings: list[Finding] = []
    for module in sorted(MCP_ROOT.rglob("*.py")):
        relative = module.relative_to(MCP_ROOT).as_posix()
        if relative in SERVER_SIDE_MODULES:
            continue
        dotted = "superset.mcp_service." + relative.removesuffix(".py").replace(
            "/", "."
        ).removesuffix(".__init__")
        try:
            namespace = vars(importlib.import_module(dotted))
        except Exception:  # noqa: BLE001 - modules with optional dependencies
            namespace = {}
        findings.extend(
            scan_source(module.read_text(encoding="utf-8"), relative, namespace)
        )
    return findings


def test_mcp_service_sends_no_exception_text_to_clients() -> None:
    unexpected = [
        str(finding)
        for finding in scan_mcp_service()
        if finding.key not in HOST_MESSAGE_HANDLERS
    ]
    assert not unexpected, (
        "Exception text reaches an MCP client (tool response or ctx log "
        "notification). Use internal_error_response/report_tool_error from "
        "superset.mcp_service.utils.tool_errors:\n" + "\n".join(unexpected)
    )


def test_host_message_allowlist_has_no_stale_entries() -> None:
    used = {finding.key for finding in scan_mcp_service()}
    stale = sorted(set(HOST_MESSAGE_HANDLERS) - used)
    assert not stale, f"Remove stale allowlist entries: {stale}"


_HANDLER_TEMPLATE = (
    "async def tool(ctx):\n"
    "    try:\n"
    "        pass\n"
    "    except Exception as e:\n"
    "        {body}\n"
)


@pytest.mark.parametrize(
    "body",
    [
        'await ctx.error("Failed: %s" % (str(e),))',
        'await ctx.warning(f"Failed: {e}")',
        'await ctx.error("Failed: %s: %s" % (type(e).__name__, e))',
        'return Error(error=f"Failed to get info: {str(e)}")',
        'raise ToolError(f"Failed: {e}") from e',
        "raise ToolError(str(e)) from e",
        "return Error(error=str(e))",
        "return Error(error=e.message)",
        "return Error(error=str(e.normalized_messages()))",
        "return Error(error=bounded_exception_message(e))",
        'return {"error": "Failed: {}".format(e)}',
        "text = str(e)\n        return Error(error=text)",
    ],
)
def test_scanner_flags_exception_text(body: str) -> None:
    source = _HANDLER_TEMPLATE.format(body=body)
    assert scan_source(source, "example.py"), body


@pytest.mark.parametrize(
    "body",
    [
        "raise",
        'raise ToolError("Failed") from e',
        'logger.error("Failed: %s", e)',
        'logger.exception("Failed: %s" % (str(e),))',
        'await report_tool_error(ctx, "Failed to get info", e, identifier=1)',
        'return internal_error_response(Error, "Failed to get info", e)',
        'if "application context" in str(e):\n            pass',
        "if isinstance(e, KeyError):\n            pass",
        'await ctx.error("Failed to get info")',
    ],
)
def test_scanner_allows_server_side_use(body: str) -> None:
    source = _HANDLER_TEMPLATE.format(body=body)
    assert not scan_source(source, "example.py"), body


def test_scanner_checks_functions_that_take_an_exception() -> None:
    source = (
        "def to_error(exc: ValueError):\n"
        "    return Error(error=str(exc))\n"
        "def to_code(exc: ValueError):\n"
        "    return 'DatabaseError' if isinstance(exc, KeyError) else 'Other'\n"
    )
    findings = scan_source(source, "example.py")
    assert [finding.function for finding in findings] == ["to_error"]
    assert findings[0].caught == "parameter ValueError"


def test_allowlist_rejects_second_same_type_handler() -> None:
    """An approved canvas handler must not approve a later same-type handler."""
    path = "canvas/tool/create_canvas.py"
    tree = ast.parse((MCP_ROOT / path).read_text(encoding="utf-8"))
    function = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_create_canvas_impl"
    )
    extra_handler = ast.parse(
        "try:\n"
        "    pass\n"
        "except CanvasInvalidError as ex:\n"
        '    return {"error": f"Unexpected: {ex}"}\n'
    ).body[0]
    function.body.append(extra_handler)
    findings = scan_source(ast.unparse(tree), path)
    unexpected = [
        finding for finding in findings if finding.key not in HOST_MESSAGE_HANDLERS
    ]
    assert len(unexpected) == 1
    assert unexpected[0].caught == "CanvasInvalidError"
    assert unexpected[0].function == "_create_canvas_impl"
    assert unexpected[0].source == "{ex}"

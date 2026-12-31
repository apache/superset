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

"""Test MCP app imports and tool/prompt registration."""

import asyncio
import logging
import re
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastmcp import Client, FastMCP

from superset.mcp_service.app import (
    get_default_instructions,
    get_disabled_tool_reasons,
    init_fastmcp_server,
    mcp,
)
from superset.mcp_service.utils.response_size_utils import COMMITTED_WRITE_SPECS
from superset.mcp_service.utils.schema_utils import OmittedMeansUnchanged
from superset.utils import json

# Patch target for the feature_flag_manager imported inside get_disabled_tool_reasons
_FFM_PATH = "superset.extensions.feature_flag_manager"


# One response-specific field per native tool. Keeping the complete inventory
# here makes every new tool go through the metadata review below, while the
# field assertion rejects missing or fully unconstrained output schemas.
EXPECTED_TOOL_OUTPUT_FIELDS = {
    "add_chart_to_existing_dashboard": "dashboard_url",
    "apply_canvas_draft_ops": "revision",
    "commit_canvas_draft": "canvas_revision",
    "convert_dashboard_to_canvas": "report",
    "create_canvas_draft": "token",
    "delete_canvas_draft": "error",
    "duplicate_canvas": "revision",
    "get_canvas_draft": "definition",
    "create_canvas": "revision",
    "get_canvas": "definition",
    "list_canvas_versions": "versions",
    "list_canvases": "canvases",
    "preview_widget": "sample_rows",
    "get_canvas_data": "widgets",
    "restore_canvas_version": "restored_to",
    "update_canvas": "revision",
    "get_widget_control_schema": "control_schema",
    "list_widget_types": "widget_types",
    "apply_dashboard_filters": "permalink_key",
    "apply_saved_view": "skipped",
    "list_saved_views": "views",
    "create_saved_view": "view",
    "set_my_default_saved_view": "default_view",
    "create_dataset": "table_name",
    "create_dataset_column": "column",
    "create_dataset_metric": "metric",
    "create_theme": "theme_name",
    "create_virtual_dataset": "dataset_name",
    "delete_chart": "deleted_id",
    "delete_dashboard": "deleted_id",
    "delete_dataset": "deleted_id",
    "delete_dataset_column": "affected_charts",
    "delete_dataset_metric": "affected_charts",
    "duplicate_dashboard": "duplicated_slices",
    "execute_sql": "statements",
    "find_users": "users",
    "generate_bug_report": "report",
    "generate_chart": "chart",
    "duplicate_chart": "chart",
    "generate_dashboard": "dashboard",
    "generate_explore_link": "form_data_key",
    "get_annotation_layer_info": "descr",
    "get_catalog": "next_cursor",
    "get_chart_data": "query_results",
    "get_chart_info": "slice_name",
    "get_chart_performance": "cache_timeout",
    "get_chart_preview": "explore_url",
    "get_chart_sql": "sql",
    "get_chart_type_schema": "chart_type",
    "get_compatible_dimensions": "compatible_dimensions",
    "get_compatible_metrics": "compatible_metrics",
    "get_dashboard_data": "charts_returned",
    "get_dashboard_datasets": "datasets",
    "get_dashboard_info": "dashboard_title",
    "get_dashboard_layout": "tabs",
    "get_database_info": "database_name",
    "get_dataset_info": "table_name",
    "get_instance_info": "instance_summary",
    "get_layer_annotation_info": "short_descr",
    "get_query_info": "executed_sql",
    "get_report_info": "crontab",
    "get_rls_filter_info": "clause",
    "get_role_info": "permissions",
    "get_saved_query_info": "label",
    "get_schema": "schema_info",
    "get_table": "source",
    "get_tag_info": "name",
    "get_task_info": "task_type",
    "get_theme_info": "theme_name",
    "get_user_info": "username",
    "get_widget_info": "widget_type",
    "health_check": "status",
    "list_annotation_layers": "annotation_layers",
    "list_chart_types": "chart_types",
    "list_chart_versions": "versions",
    "list_charts": "charts",
    "list_dashboard_versions": "versions",
    "list_dashboards": "dashboards",
    "list_databases": "databases",
    "list_datasets": "datasets",
    "list_layer_annotations": "annotations",
    "list_metrics": "metrics",
    "list_queries": "queries",
    "list_reports": "reports",
    "list_rls_filters": "rls_filters",
    "list_roles": "roles",
    "list_saved_queries": "saved_queries",
    "list_semantic_views": "sources",
    "list_tags": "tags",
    "list_tasks": "tasks",
    "list_themes": "themes",
    "list_users": "users",
    "list_widgets": "widgets",
    "manage_dashboard_certification": "changed_fields",
    "manage_dashboard_markdown": "components",
    "move_dashboard_component": "component",
    "manage_dashboard_owners": "owners",
    "manage_dashboard_roles": "roles",
    "manage_native_filters": "filters",
    "open_sql_lab_with_context": "title",
    "query_dataset": "applied_filters",
    "remove_chart_from_dashboard": "removed_layout_keys",
    "restore_chart": "restored_id",
    "restore_chart_version": "restored_to",
    "restore_dashboard": "restored_id",
    "restore_dashboard_version": "restored_to",
    "restore_dataset": "restored_id",
    "save_sql_query": "label",
    "update_chart": "chart",
    "update_chart_preview": "previous_form_data_key",
    "update_dashboard": "changed_fields",
    "update_dataset": "updated_properties",
    "update_dataset_column": "updated_properties",
    "update_dataset_metric": "updated_properties",
}

# Representative full top-level contracts guard against partial schema drift,
# including fields whose names overlap JSON Schema annotations.
EXPECTED_TOP_LEVEL_OUTPUT_FIELDS = {
    "get_chart_info": {"id", "slice_name", "viz_type", "form_data"},
    "get_dashboard_info": {"dashboard_title", "charts", "filter_state"},
    "get_dataset_info": {"table_name", "schema", "columns", "metrics"},
    "list_semantic_views": {"sources", "page", "page_size", "has_more", "next_page"},
    "open_sql_lab_with_context": {"url", "title", "database_id"},
    "update_chart_preview": {"chart", "error", "form_data", "success"},
}

MUTATING_TOOLS = {
    "add_chart_to_existing_dashboard",
    "apply_canvas_draft_ops",
    "apply_dashboard_filters",
    "apply_saved_view",
    "create_saved_view",
    "set_my_default_saved_view",
    "commit_canvas_draft",
    "convert_dashboard_to_canvas",
    "create_canvas",
    "create_canvas_draft",
    "create_dataset",
    "create_dataset_column",
    "create_dataset_metric",
    "create_theme",
    "create_virtual_dataset",
    "delete_canvas_draft",
    "duplicate_canvas",
    "delete_chart",
    "delete_dashboard",
    "delete_dataset",
    "delete_dataset_column",
    "delete_dataset_metric",
    "duplicate_dashboard",
    "duplicate_chart",
    "execute_sql",
    "generate_chart",
    "generate_dashboard",
    "generate_explore_link",
    "manage_dashboard_certification",
    "manage_dashboard_markdown",
    "move_dashboard_component",
    "manage_dashboard_owners",
    "manage_dashboard_roles",
    "manage_native_filters",
    "remove_chart_from_dashboard",
    "restore_chart",
    "restore_canvas_version",
    "restore_chart_version",
    "restore_dashboard",
    "restore_dashboard_version",
    "restore_dataset",
    "save_sql_query",
    "update_chart",
    "update_chart_preview",
    "update_canvas",
    "update_dashboard",
    "update_dataset",
    "update_dataset_column",
    "update_dataset_metric",
}

# Mutating tools deliberately outside COMMITTED_WRITE_SPECS. Each is excluded
# for a reason about *what* it commits, not about how large its response is:
# execute_sql commits against the analytics database rather than Superset
# metadata (and degrades via row truncation), while the two preview tools
# persist nothing to the metadata database -- they only cache a form_data key,
# so a retry re-caches instead of replaying a mutation.
NON_COMMITTING_MUTATING_TOOLS = {
    "execute_sql",
    "generate_explore_link",
    "update_chart_preview",
}


DESTRUCTIVE_TOOLS = {
    "commit_canvas_draft",
    "delete_canvas_draft",
    "delete_chart",
    "delete_dashboard",
    "delete_dataset",
    "delete_dataset_column",
    "delete_dataset_metric",
    "execute_sql",
    "manage_dashboard_markdown",
    "manage_dashboard_owners",
    "manage_dashboard_roles",
    "manage_native_filters",
    "remove_chart_from_dashboard",
    "restore_canvas_version",
    "restore_chart_version",
    "restore_dashboard_version",
    "update_chart",
    "update_dashboard",
    "update_dataset",
    "update_dataset_column",
    "update_dataset_metric",
}


def _schema_property_names(value: Any) -> set[str]:
    """Collect declared property names from a nested JSON Schema."""
    if isinstance(value, list):
        names: set[str] = set()
        for item in value:
            names.update(_schema_property_names(item))
        return names
    if not isinstance(value, dict):
        return set()

    names = set(value.get("properties", {}))
    for item in value.values():
        names.update(_schema_property_names(item))
    return names


def _top_level_schema_property_names(
    schema: dict[str, Any], root_schema: dict[str, Any] | None = None
) -> set[str]:
    """Collect properties at the root or its composed response variants."""
    root_schema = root_schema or schema
    if reference := schema.get("$ref"):
        if isinstance(reference, str) and reference.startswith("#/$defs/"):
            definition = root_schema.get("$defs", {}).get(
                reference.removeprefix("#/$defs/"), {}
            )
            if isinstance(definition, dict):
                return _top_level_schema_property_names(definition, root_schema)

    names = set(schema.get("properties", {}))
    for keyword in ("anyOf", "oneOf", "allOf"):
        alternatives = schema.get(keyword, [])
        if isinstance(alternatives, list):
            for alternative in alternatives:
                if isinstance(alternative, dict):
                    names.update(
                        _top_level_schema_property_names(alternative, root_schema)
                    )
    return names


def test_schema_title_annotations_do_not_remove_title_fields() -> None:
    """Generated titles are noise, but a response field named title is data."""
    from superset.core.mcp.core_mcp_injection import _strip_schema_titles

    schema = {
        "title": "Response",
        "type": "object",
        "properties": {
            "title": {"title": "Title", "type": "string"},
        },
    }

    assert _strip_schema_titles(schema) == {
        "type": "object",
        "properties": {"title": {"type": "string"}},
    }


@pytest.fixture(autouse=True)
def gtf_ffm():
    """Default for this module: GLOBAL_TASK_FRAMEWORK is enabled.

    Tests that need to verify the disabled path override is_feature_enabled
    after requesting this fixture by name.
    """
    with patch(_FFM_PATH) as mock_ffm:
        mock_ffm.is_feature_enabled.return_value = True
        yield mock_ffm


def _run(coro):
    """Run an async coroutine synchronously."""
    return asyncio.run(coro)


# Tools whose request model tells "field omitted" from "field set to null":
# omitting leaves the stored value alone, an explicit null is deliberate input.
# Their optional fields must not advertise a default, or a client that
# materialises defaults sends nulls for everything the caller never named.
OMITTED_MEANS_UNCHANGED_TOOLS = (
    "duplicate_chart",
    "update_chart",
    "update_dashboard",
    "update_dataset",
    "update_dataset_column",
    "update_dataset_metric",
)


def _request_model_schema(tool: Any) -> dict[str, Any]:
    """Return the JSON Schema of a tool's ``request`` argument."""
    schema = tool.parameters or {}
    request = schema.get("properties", {}).get("request", {})
    for candidate in (request, *request.get("allOf", [])):
        if reference := candidate.get("$ref"):
            name = reference.rpartition("/")[2]
            for container in ("$defs", "definitions"):
                if name in schema.get(container, {}):
                    return schema[container][name]
            raise AssertionError(
                f"{tool.name}: cannot resolve request schema reference {reference!r}"
            )
    if "properties" in request:
        return request
    raise AssertionError(
        f"{tool.name}: unrecognised request schema shape {sorted(request)}; "
        "the null-default check below would silently pass"
    )


def _null_defaults(schema: Any, path: str = "") -> list[str]:
    """Return every field at or under ``schema`` that defaults to null.

    The walk goes all the way down on purpose. A tool's advertised parameters
    arrive fully inlined, while ``model_json_schema()`` puts nested models in
    ``$defs``, and a null default is a hazard wherever it sits: the fields of
    a nested model are merged into stored state the same way.
    """
    hits: list[str] = []
    if isinstance(schema, dict):
        for name, spec in (schema.get("properties") or {}).items():
            if isinstance(spec, dict) and "default" in spec and spec["default"] is None:
                hits.append(f"{path}/{name}")
        for key, value in schema.items():
            hits.extend(_null_defaults(value, f"{path}/{key}"))
    elif isinstance(schema, list):
        for index, value in enumerate(schema):
            hits.extend(_null_defaults(value, f"{path}/{index}"))
    return sorted(hits)


def _omitted_means_unchanged_models() -> list[type[OmittedMeansUnchanged]]:
    """Return every model built on ``OmittedMeansUnchanged``."""
    models: list[type[OmittedMeansUnchanged]] = []
    pending: list[type[OmittedMeansUnchanged]] = [OmittedMeansUnchanged]
    while pending:
        for subclass in pending.pop().__subclasses__():
            if subclass not in models:
                models.append(subclass)
                pending.append(subclass)
    return models


def test_partial_update_tools_advertise_no_null_default() -> None:
    """No optional field of a partial-update tool offers null as its default."""
    registered = {tool.name: tool for tool in _run(mcp.list_tools())}
    advertised = {}
    for name in OMITTED_MEANS_UNCHANGED_TOOLS:
        tool: Any = registered.get(name)
        if tool is None:
            raise AssertionError(
                f"{name} is not registered, so its schema cannot be checked"
            )
        if offenders := _null_defaults(_request_model_schema(tool)):
            advertised[name] = offenders

    assert not advertised, (
        "Partial-update tools must not advertise null defaults, or a client "
        f"filling them clears values the caller never named: {advertised}"
    )


def test_omitted_means_unchanged_models_advertise_no_null_default() -> None:
    """Every model on the base keeps null out of its advertised defaults.

    ``update_chart`` reads ``model_fields_set`` on the nested chart config
    rather than on the request, so the config models carry the base too. This
    covers them, and any model that joins them later.
    """
    models = _omitted_means_unchanged_models()
    assert models, "OmittedMeansUnchanged has no subclasses; is the import stale?"

    offenders = {
        model.__name__: null_defaults
        for model in models
        if (null_defaults := _null_defaults(model.model_json_schema()))
    }
    assert not offenders, (
        f"Models on OmittedMeansUnchanged must not advertise null defaults: {offenders}"
    )


def test_mcp_app_imports_successfully():
    """Test that the MCP app can be imported without errors."""
    assert mcp is not None

    tools = _run(mcp.list_tools())
    tool_names = [t.name for t in tools]
    assert len(tool_names) > 0
    assert "health_check" in tool_names
    assert "list_charts" in tool_names


def test_all_registered_tools_have_complete_metadata():  # noqa: C901
    """Every native tool declares reviewed safety hints and useful output."""
    required_fields = (
        "title",
        "readOnlyHint",
        "destructiveHint",
        "openWorldHint",
    )
    missing_by_tool = {}
    missing_output_fields = {}
    missing_top_level_output_fields = {}
    open_world_tools = []
    idempotent_mutating_tools = []
    incorrect_read_only_tools = []
    incorrect_destructive_tools = []

    registered_tools = _run(mcp.list_tools())
    assert {tool.name for tool in registered_tools} == set(EXPECTED_TOOL_OUTPUT_FIELDS)

    for registered_tool in registered_tools:
        annotations = registered_tool.annotations
        missing = [
            field
            for field in required_fields
            if annotations is None or getattr(annotations, field, None) is None
        ]
        if annotations is not None and annotations.readOnlyHint is False:
            if annotations.idempotentHint is None:
                missing.append("idempotentHint")
            elif annotations.idempotentHint is not False:
                idempotent_mutating_tools.append(registered_tool.name)
        if annotations is not None:
            if annotations.readOnlyHint is not (
                registered_tool.name not in MUTATING_TOOLS
            ):
                incorrect_read_only_tools.append(registered_tool.name)
            if annotations.destructiveHint is not (
                registered_tool.name in DESTRUCTIVE_TOOLS
            ):
                incorrect_destructive_tools.append(registered_tool.name)
        if missing:
            missing_by_tool[registered_tool.name] = missing
        elif annotations.openWorldHint is not False:
            open_world_tools.append(registered_tool.name)

        output_schema = registered_tool.output_schema
        expected_field = EXPECTED_TOOL_OUTPUT_FIELDS[registered_tool.name]
        if output_schema is None or expected_field not in _schema_property_names(
            output_schema
        ):
            missing_output_fields[registered_tool.name] = expected_field
        if registered_tool.name in EXPECTED_TOP_LEVEL_OUTPUT_FIELDS:
            actual_top_level_fields = _top_level_schema_property_names(
                output_schema or {}
            )
            expected_top_level_fields = EXPECTED_TOP_LEVEL_OUTPUT_FIELDS[
                registered_tool.name
            ]
            if missing_fields := expected_top_level_fields - actual_top_level_fields:
                missing_top_level_output_fields[registered_tool.name] = sorted(
                    missing_fields
                )

    assert not missing_by_tool, (
        f"Registered MCP tools have incomplete annotations: {missing_by_tool}"
    )
    assert not open_world_tools, (
        "Tools must be explicitly closed-world (openWorldHint=False): "
        f"{open_world_tools}"
    )
    assert not idempotent_mutating_tools, (
        "Mutating tools must not claim idempotency (idempotentHint=False): "
        f"{idempotent_mutating_tools}"
    )
    assert not incorrect_read_only_tools, (
        f"Tools have incorrect readOnlyHint classifications: "
        f"{incorrect_read_only_tools}"
    )
    assert not incorrect_destructive_tools, (
        f"Tools have incorrect destructiveHint classifications: "
        f"{incorrect_destructive_tools}"
    )
    assert not missing_output_fields, (
        "Registered MCP tools have missing or unconstrained output schemas: "
        f"{missing_output_fields}"
    )
    assert not missing_top_level_output_fields, (
        "Representative MCP output schemas lost top-level fields: "
        f"{missing_top_level_output_fields}"
    )


def test_mcp_prompts_registered():
    """Test that MCP prompts are registered."""
    prompts = _run(mcp.list_prompts())
    assert len(prompts) > 0


def test_mcp_resources_registered():
    """Test that MCP resources are registered.

    Resources are registered via @mcp.resource() decorators in resource files.
    They require __init__.py in parent packages for find_packages() to include
    them in distributions. This test ensures all expected resources are found.
    """
    resources = _run(mcp.list_resources())
    assert len(resources) > 0, "No MCP resources registered"

    resource_uris = {str(r.uri) for r in resources}
    assert "chart://configs" in resource_uris, (
        "chart://configs resource not registered - "
        "check superset/mcp_service/chart/__init__.py exists"
    )
    assert "instance://metadata" in resource_uris, (
        "instance://metadata resource not registered - "
        "check superset/mcp_service/system/resources/ imports"
    )


def test_mcp_packages_discoverable_by_setuptools():
    """Test that all MCP sub-packages have __init__.py for setuptools.

    setuptools.find_packages() only discovers directories with __init__.py.
    Without __init__.py, sub-packages (tool, resources, prompts) are excluded
    from built distributions, causing missing module errors in deployments.
    """
    from pathlib import Path

    mcp_root = Path(__file__).parents[3] / "superset" / "mcp_service"
    assert mcp_root.is_dir(), f"MCP service root not found: {mcp_root}"

    # All immediate sub-directories that contain Python files should be packages
    missing = []
    for subdir in sorted(mcp_root.iterdir()):
        if not subdir.is_dir() or subdir.name.startswith(("_", ".")):
            continue
        # Check if it has any .py files in it or its subdirectories
        has_py = any(subdir.rglob("*.py"))
        if has_py and not (subdir / "__init__.py").exists():
            missing.append(subdir.name)

    assert not missing, (
        f"MCP sub-packages missing __init__.py (will be excluded from "
        f"setuptools distributions): {missing}"
    )


# ---------------------------------------------------------------------------
# MCP_DISABLED_TOOLS tests
# ---------------------------------------------------------------------------


def _make_flask_app_mock(
    disabled_tools: set[str],
) -> MagicMock:
    """Return a minimal Flask app mock with MCP config set to safe defaults."""
    _config: dict[str, object] = {
        "MCP_DISABLED_TOOLS": disabled_tools,
    }
    flask_app = MagicMock()
    flask_app.config.get.side_effect = lambda key, default=None: _config.get(
        key, default
    )
    flask_app.config.__getitem__.side_effect = _config.__getitem__
    return flask_app


def test_disabled_tools_are_removed_from_mcp_server() -> None:
    """Tools listed in MCP_DISABLED_TOOLS are removed before the server starts."""

    flask_app = _make_flask_app_mock({"health_check", "list_charts"})

    with (
        patch(
            "superset.mcp_service.flask_singleton.app",
            flask_app,
        ),
        patch.object(mcp.local_provider, "remove_tool") as mock_remove,
    ):
        init_fastmcp_server()

    removed = {call.args[0] for call in mock_remove.call_args_list}
    assert "health_check" in removed
    assert "list_charts" in removed


def test_unknown_disabled_tool_logs_warning_not_raises(caplog) -> None:
    """An unknown tool name in MCP_DISABLED_TOOLS logs a warning and does not crash."""

    flask_app = _make_flask_app_mock({"nonexistent_tool_xyz"})

    with (
        patch(
            "superset.mcp_service.flask_singleton.app",
            flask_app,
        ),
        patch.object(
            mcp.local_provider,
            "remove_tool",
            side_effect=KeyError("nonexistent_tool_xyz"),
        ),
        caplog.at_level(logging.WARNING, logger="superset.mcp_service.app"),
    ):
        # Must not raise
        init_fastmcp_server()

    assert "nonexistent_tool_xyz" in caplog.text
    assert "MCP_DISABLED_TOOLS" in caplog.text


def test_empty_disabled_tools_removes_nothing() -> None:
    """An empty MCP_DISABLED_TOOLS set leaves all tools registered."""

    flask_app = _make_flask_app_mock(set())

    with (
        patch(
            "superset.mcp_service.flask_singleton.app",
            flask_app,
        ),
        patch.object(mcp.local_provider, "remove_tool") as mock_remove,
    ):
        init_fastmcp_server()

    mock_remove.assert_not_called()


def test_disabled_tools_read_from_flask_app_config() -> None:
    """MCP_DISABLED_TOOLS is read from flask_app.config, matching the standard
    Superset pattern where users set overrides in superset_config.py, which
    create_app() loads into Flask config before any command runs."""
    flask_app = _make_flask_app_mock({"health_check"})

    with (
        patch(
            "superset.mcp_service.flask_singleton.app",
            flask_app,
        ),
        patch.object(mcp.local_provider, "remove_tool") as mock_remove,
    ):
        init_fastmcp_server()

    removed = {call.args[0] for call in mock_remove.call_args_list}
    assert "health_check" in removed


# ---------------------------------------------------------------------------
# get_default_instructions disabled_tools filtering tests
# ---------------------------------------------------------------------------


def test_disabled_tools_absent_from_instructions() -> None:
    """Tools in disabled_tools must not appear as bullet lines in instructions."""
    instructions = get_default_instructions(
        disabled_tools={"execute_sql", "health_check"}
    )

    # The bullet-point entries for disabled tools must be gone
    assert "- execute_sql:" not in instructions
    assert "- health_check:" not in instructions
    # Non-disabled tools must still be present
    assert "- list_charts:" in instructions
    assert "- list_dashboards:" in instructions


def test_disabling_get_instance_info_removes_all_prose_references() -> None:
    """Disabling get_instance_info must remove ALL prose references to it,
    not only the bullet-point entry in the Available tools section."""
    instructions = get_default_instructions(disabled_tools={"get_instance_info"})

    # Bullet entry must be gone
    assert "- get_instance_info:" not in instructions
    # Prose directives that instruct the LLM to call the tool must also be gone
    assert "start with get_instance_info" not in instructions
    assert "call get_instance_info" not in instructions
    assert "check their accessible_menus in" not in instructions
    assert "Feature Availability" not in instructions
    # Instructions for other tools must be unaffected
    assert "- list_charts:" in instructions
    assert "- execute_sql:" in instructions


def test_disabling_execute_sql_removes_all_prose_references() -> None:
    """Disabling execute_sql must remove all workflow and example lines that
    mention it, not only the bullet-point entry."""
    instructions = get_default_instructions(disabled_tools={"execute_sql"})

    # Bullet entry must be gone
    assert "- execute_sql:" not in instructions
    # Workflow steps and request wrapper examples must also be gone
    assert "execute_sql(" not in instructions
    assert "execute_sql" not in instructions
    # Instructions for unrelated tools must be unaffected
    assert "- list_charts:" in instructions
    assert "- get_instance_info:" in instructions


def test_no_disabled_tools_returns_full_instructions() -> None:
    """Passing no disabled_tools (or empty set) returns the full instructions."""
    full = get_default_instructions()
    also_full = get_default_instructions(disabled_tools=set())

    assert "- execute_sql:" in full
    assert "- health_check:" in full
    assert "- list_tasks:" in full
    assert "- get_task_info:" in full
    assert "- list_widgets:" in full
    assert "- get_widget_info:" in full
    assert full == also_full


# ---------------------------------------------------------------------------
# Config-guard tests: task tools
# ---------------------------------------------------------------------------


def test_task_tools_removed_when_global_task_framework_disabled(
    gtf_ffm: MagicMock,
) -> None:
    """Task tools removed when GLOBAL_TASK_FRAMEWORK=False.

    Uses feature_flag_manager.is_feature_enabled(), mirroring TaskRestApi
    conditional registration in initialization/__init__.py.
    """
    gtf_ffm.is_feature_enabled.return_value = False

    flask_app = _make_flask_app_mock(set())

    with (
        patch("superset.mcp_service.flask_singleton.app", flask_app),
        patch.object(mcp.local_provider, "remove_tool") as mock_remove,
    ):
        init_fastmcp_server()

    removed = {call.args[0] for call in mock_remove.call_args_list}
    assert "list_tasks" in removed
    assert "get_task_info" in removed


def test_canvas_tools_removed_when_canvas_disabled(gtf_ffm: MagicMock) -> None:
    """Canvas and widget tools follow the CANVAS flag, like their APIs."""
    gtf_ffm.is_feature_enabled.side_effect = lambda flag: flag != "CANVAS"

    flask_app = _make_flask_app_mock(set())

    with (
        patch("superset.mcp_service.flask_singleton.app", flask_app),
        patch.object(mcp.local_provider, "remove_tool") as mock_remove,
    ):
        init_fastmcp_server()

    removed = {call.args[0] for call in mock_remove.call_args_list}
    assert {
        "list_canvases",
        "get_canvas",
        "create_canvas",
        "update_canvas",
        "convert_dashboard_to_canvas",
        "create_canvas_draft",
        "get_canvas_draft",
        "apply_canvas_draft_ops",
        "commit_canvas_draft",
        "delete_canvas_draft",
        "preview_widget",
        "get_canvas_data",
        "list_widget_types",
        "get_widget_control_schema",
        "list_widgets",
        "get_widget_info",
    } <= removed
    assert "list_tasks" not in removed


def test_commit_canvas_draft_removed_when_agents_may_not_publish(
    gtf_ffm: MagicMock,
) -> None:
    gtf_ffm.is_feature_enabled.return_value = True
    flask_app = _make_flask_app_mock(set())
    flask_app.config.get.side_effect = lambda key, default=None: {
        "MCP_DISABLED_TOOLS": set(),
        "MCP_CANVAS_AGENT_PUBLISH": False,
    }.get(key, default)

    with (
        patch("superset.mcp_service.flask_singleton.app", flask_app),
        patch.object(mcp.local_provider, "remove_tool") as mock_remove,
    ):
        init_fastmcp_server()

    removed = {call.args[0] for call in mock_remove.call_args_list}
    # Every tool that publishes a canvas goes; the draft tools stay.
    assert {
        "commit_canvas_draft",
        "convert_dashboard_to_canvas",
        "duplicate_canvas",
    } <= removed
    assert "apply_canvas_draft_ops" not in removed
    assert "create_canvas" not in removed


@pytest.mark.asyncio
async def test_disabled_tools_match_discovery_without_mutating_registry() -> None:
    """A configured name can also be disabled by the publication flag."""
    configured = {"commit_canvas_draft", "list_charts"}
    flask_app = MagicMock(
        config={"MCP_DISABLED_TOOLS": configured, "MCP_CANVAS_AGENT_PUBLISH": False}
    )
    server = FastMCP("isolated")
    tools = await mcp.list_tools(run_middleware=False)
    for tool in tools:
        server.add_tool(tool)
    original = {tool.name for tool in tools}
    disabled = configured | {
        "convert_dashboard_to_canvas",
        "restore_canvas_version",
        "duplicate_canvas",
    }
    assert disabled <= original
    with (
        patch("superset.mcp_service.flask_singleton.app", flask_app),
        patch("superset.mcp_service.app.mcp", server),
        patch.object(
            server.local_provider,
            "remove_tool",
            wraps=server.local_provider.remove_tool,
        ) as remove,
    ):
        assert set(get_disabled_tool_reasons(flask_app)) == disabled
        remove.assert_not_called()
        init_fastmcp_server()
        assert remove.call_count == len(disabled)
        async with Client(server) as client:
            names = {tool.name for tool in (await client.list_tools_mcp()).tools}
        assert names == original - disabled
        assert "apply_canvas_draft_ops" in names
        assert await server.get_tool("convert_dashboard_to_canvas") is None
        assert server.instructions
        assert not any(name in server.instructions for name in disabled)


def test_config_guard_tools_excluded_from_instructions(
    gtf_ffm: MagicMock,
) -> None:
    """Config-guard removed tools must be passed to get_default_instructions so
    the instructions never advertise tools that are disabled by config flags."""
    gtf_ffm.is_feature_enabled.return_value = False
    flask_app = _make_flask_app_mock(set())

    captured: list[str] = []

    def fake_get_instructions(
        branding: str = "Apache Superset",
        disabled_tools: set[str] | None = None,
    ) -> str:
        captured.append(str(disabled_tools))
        return f"instructions for {branding}"

    with (
        patch("superset.mcp_service.flask_singleton.app", flask_app),
        patch.object(mcp.local_provider, "remove_tool"),
        patch(
            "superset.mcp_service.app.get_default_instructions",
            fake_get_instructions,
        ),
    ):
        init_fastmcp_server()

    assert len(captured) == 1
    assert "list_tasks" in captured[0]
    assert "get_task_info" in captured[0]
    assert "list_widgets" in captured[0]
    assert "get_widget_info" in captured[0]


def test_instructions_generated_after_disabled_tools_removed() -> None:
    """init_fastmcp_server generates instructions AFTER removing disabled tools,
    so the instructions never advertise tools that clients cannot call."""
    flask_app = _make_flask_app_mock({"execute_sql"})

    captured: list[str] = []

    def fake_get_instructions(
        branding: str = "Apache Superset",
        disabled_tools: set[str] | None = None,
    ) -> str:
        captured.append(str(disabled_tools))
        return f"instructions for {branding}"

    with (
        patch("superset.mcp_service.flask_singleton.app", flask_app),
        patch.object(mcp.local_provider, "remove_tool"),
        patch(
            "superset.mcp_service.app.get_default_instructions",
            fake_get_instructions,
        ),
    ):
        init_fastmcp_server()

    # get_default_instructions must have been called with the disabled set
    assert len(captured) == 1
    assert "execute_sql" in captured[0]


def test_committed_write_specs_cover_every_committing_mutating_tool() -> None:
    """Every mutating tool that commits before the size guard runs needs a spec.

    The size guard only spares a tool from a hard ToolError -- and so only
    stops a retrying client replaying an already-committed mutation -- when
    the tool is in this table. Deriving the expectation from MUTATING_TOOLS
    means a newly added write tool fails here instead of silently getting the
    hard-block behaviour.
    """
    assert set(COMMITTED_WRITE_SPECS) == MUTATING_TOOLS - NON_COMMITTING_MUTATING_TOOLS


def test_committed_write_specs_match_registered_output_schemas() -> None:
    """Each spec must describe the response the tool actually returns.

    The spec drives which fields survive truncation, so an identifying field
    that is not on the response would protect nothing, and a wrong
    ``reports_success`` would either drop the write confirmation or invent a
    field the schema never declares.
    """
    registered = {tool.name: tool for tool in _run(mcp.list_tools())}
    problems: dict[str, str] = {}

    for name, spec in COMMITTED_WRITE_SPECS.items():
        top_level = _top_level_schema_property_names(
            registered[name].output_schema or {}
        )
        if missing := spec.identifying_fields - top_level:
            problems[name] = (
                f"identifying fields absent from response: {sorted(missing)}"
            )
        elif spec.reports_success is not ("success" in top_level):
            problems[name] = (
                f"reports_success={spec.reports_success} but 'success' in "
                f"response schema is {'success' in top_level}"
            )

    assert not problems, problems


def test_committed_write_identifying_fields_are_the_container_ones() -> None:
    """Only list/dict fields need naming; scalars survive truncation anyway.

    ``truncate_oversized_response`` only summarizes dicts and empties
    collections -- no phase drops a top-level scalar. So a response whose
    identity is scalars (delete_chart's ``deleted_id``, create_dataset's
    ``id``/``table_name``) correctly maps to an empty set, and naming a scalar
    here would be dead weight that hides that reasoning.
    """
    registered = {tool.name: tool for tool in _run(mcp.list_tools())}
    scalar_types = {"string", "integer", "number", "boolean"}
    named_scalars: dict[str, list[str]] = {}

    for name, spec in COMMITTED_WRITE_SPECS.items():
        schema = registered[name].output_schema or {}
        properties = schema.get("properties", {})
        for field in sorted(spec.identifying_fields):
            declared = properties.get(field)
            if not isinstance(declared, dict):
                continue
            # A scalar field declares a plain scalar "type" and nothing else;
            # object/array fields use $ref, anyOf or an explicit container type.
            if declared.get("type") in scalar_types and "$ref" not in declared:
                named_scalars.setdefault(name, []).append(field)

    assert not named_scalars, named_scalars


@pytest.mark.asyncio
async def test_deleted_state_documentation_matches_list_schemas() -> None:
    """Keep the documented trash-listing support aligned with every list tool."""
    tools = await mcp.list_tools()
    supported = {
        tool.name
        for tool in tools
        if tool.name.startswith("list_")
        and '"deleted_state":' in json.dumps(tool.parameters)
    }

    doc = (
        Path(__file__).resolve().parents[3]
        / "docs/admin_docs/configuration/mcp-server.mdx"
    ).read_text(encoding="utf-8")
    statement = re.search(r"`deleted_state` is only defined on ([^.]+)\.", doc)
    assert statement is not None
    assert set(re.findall(r"`(list_\w+)`", statement[1])) == supported


VERSION_HISTORY_TOOLS: set[str] = {
    "list_canvas_versions",
    "list_chart_versions",
    "list_dashboard_versions",
    "restore_canvas_version",
    "restore_chart_version",
    "restore_dashboard_version",
}


@pytest.mark.asyncio
async def test_version_history_tools_are_registered_and_closed_to_guests() -> None:
    """Version history is edit-gated: never on the embedded-guest allow-list,
    and never served from the principal-blind response cache."""
    from superset.mcp_service.mcp_config import (
        MCP_CACHE_CONFIG,
        MCP_GUEST_ALLOWED_TOOLS,
    )

    names: set[str] = {tool.name for tool in await mcp.list_tools()}
    assert VERSION_HISTORY_TOOLS <= names
    assert VERSION_HISTORY_TOOLS.isdisjoint(MCP_GUEST_ALLOWED_TOOLS)
    assert VERSION_HISTORY_TOOLS <= set(MCP_CACHE_CONFIG["excluded_tools"])
    instructions: str = get_default_instructions()
    for name in VERSION_HISTORY_TOOLS:
        assert name in instructions


@pytest.mark.asyncio
async def test_create_saved_view_replaces_preview_save_name() -> None:
    """Clients discover the create-only verb without a preview save alias."""
    from superset.mcp_service.app import mcp

    names = {tool.name for tool in await mcp.list_tools(run_middleware=False)}
    assert "create_saved_view" in names
    assert "save_saved_view" not in names


@pytest.mark.parametrize("enabled", [False, True])
def test_saved_view_tools_follow_feature_flag(
    gtf_ffm: MagicMock, enabled: bool
) -> None:
    """Disabled saved views are absent from discovery and instructions."""
    gtf_ffm.is_feature_enabled.side_effect = lambda flag: (
        enabled or flag != "DASHBOARD_SAVED_VIEWS"
    )
    names = {
        "list_saved_views",
        "create_saved_view",
        "apply_saved_view",
        "set_my_default_saved_view",
    }
    flask_app = _make_flask_app_mock(set())
    with (
        patch("superset.mcp_service.flask_singleton.app", flask_app),
        patch.object(mcp.local_provider, "remove_tool") as remove,
    ):
        disabled = get_disabled_tool_reasons(flask_app)
        assert set(disabled) & names == (set() if enabled else names)
        remove.assert_not_called()
        server = init_fastmcp_server()

    removed = {call.args[0] for call in remove.call_args_list}
    assert removed & names == (set() if enabled else names)
    for name in names:
        assert (name in (server.instructions or "")) is enabled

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

"""Tests for MCP tool search transform configuration and application."""

import asyncio
import logging
from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from fastmcp.server.transforms.search import BM25SearchTransform, RegexSearchTransform
from fastmcp.tools import Tool
from flask import Flask, g

from superset.mcp_service.auth import (
    _setup_user_context,
    CLASS_PERMISSION_ATTR,
    METHOD_PERMISSION_ATTR,
)
from superset.mcp_service.mcp_config import MCP_TOOL_SEARCH_CONFIG
from superset.mcp_service.privacy import requires_data_model_metadata_access
from superset.mcp_service.server import (
    _apply_tool_search_transform,
    _create_search_result_serializer,
    _extract_parameter_names,
    _filter_tools_by_current_user_permission,
    _fix_call_tool_arguments,
    _normalize_call_tool_arguments,
    _serialize_tools_without_output_schema,
    _truncate_description,
)
from superset.utils import json


def test_tool_search_config_defaults():
    """Default config has expected keys and values."""
    assert MCP_TOOL_SEARCH_CONFIG["enabled"] is True
    assert MCP_TOOL_SEARCH_CONFIG["strategy"] == "bm25"
    assert MCP_TOOL_SEARCH_CONFIG["max_results"] == 5
    assert "health_check" in MCP_TOOL_SEARCH_CONFIG["always_visible"]
    assert "get_instance_info" in MCP_TOOL_SEARCH_CONFIG["always_visible"]
    assert MCP_TOOL_SEARCH_CONFIG["search_tool_name"] == "search_tools"
    assert MCP_TOOL_SEARCH_CONFIG["call_tool_name"] == "call_tool"
    assert MCP_TOOL_SEARCH_CONFIG["include_schemas"] is True


def test_apply_bm25_transform():
    """BM25 subclass is created and added when strategy is 'bm25'."""
    mock_mcp = MagicMock()
    config = {
        "strategy": "bm25",
        "max_results": 5,
        "always_visible": ["health_check"],
        "search_tool_name": "search_tools",
        "call_tool_name": "call_tool",
    }

    _apply_tool_search_transform(mock_mcp, config)

    mock_mcp.add_transform.assert_called_once()
    transform = mock_mcp.add_transform.call_args[0][0]
    assert isinstance(transform, BM25SearchTransform)


def test_apply_regex_transform():
    """Regex subclass is created and added when strategy is 'regex'."""
    mock_mcp = MagicMock()
    config = {
        "strategy": "regex",
        "max_results": 10,
        "always_visible": ["health_check", "get_instance_info"],
        "search_tool_name": "find_tools",
        "call_tool_name": "invoke_tool",
    }

    _apply_tool_search_transform(mock_mcp, config)

    mock_mcp.add_transform.assert_called_once()
    transform = mock_mcp.add_transform.call_args[0][0]
    assert isinstance(transform, RegexSearchTransform)


def test_apply_transform_uses_defaults_for_missing_keys():
    """Missing config keys fall back to sensible defaults (BM25)."""
    mock_mcp = MagicMock()
    config = {}  # All keys missing — should use defaults

    _apply_tool_search_transform(mock_mcp, config)

    mock_mcp.add_transform.assert_called_once()
    transform = mock_mcp.add_transform.call_args[0][0]
    assert isinstance(transform, BM25SearchTransform)


def test_fix_call_tool_arguments_replaces_anyof():
    """_fix_call_tool_arguments replaces anyOf with flat type: object."""
    tool = SimpleNamespace(
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "arguments": {
                    "anyOf": [
                        {"type": "object", "additionalProperties": True},
                        {"type": "null"},
                    ],
                    "default": None,
                },
            },
        }
    )

    result = _fix_call_tool_arguments(tool)

    assert result.parameters["properties"]["arguments"] == {
        "additionalProperties": True,
        "default": None,
        "description": "Arguments to pass to the tool",
        "type": "object",
    }
    # Other properties untouched
    assert result.parameters["properties"]["name"] == {"type": "string"}


def test_fix_call_tool_arguments_no_arguments_field():
    """_fix_call_tool_arguments is a no-op when arguments field is absent."""
    tool = SimpleNamespace(
        parameters={
            "type": "object",
            "properties": {"name": {"type": "string"}},
        }
    )

    result = _fix_call_tool_arguments(tool)

    assert "arguments" not in result.parameters["properties"]


def test_serialize_tools_strips_output_schema():
    """Custom serializer removes outputSchema from tool definitions."""
    mock_tool = MagicMock()
    mock_mcp_tool = MagicMock()
    mock_mcp_tool.model_dump.return_value = {
        "name": "test_tool",
        "description": "A test tool",
        "inputSchema": {"type": "object", "properties": {"x": {"type": "integer"}}},
        "outputSchema": {
            "type": "object",
            "properties": {"result": {"type": "string"}},
        },
    }
    mock_tool.to_mcp_tool.return_value = mock_mcp_tool

    result = _serialize_tools_without_output_schema([mock_tool])

    assert len(result) == 1
    assert result[0]["name"] == "test_tool"
    assert "inputSchema" in result[0]
    assert "outputSchema" not in result[0]


def test_serialize_tools_handles_no_output_schema():
    """Custom serializer works when tool has no outputSchema."""
    mock_tool = MagicMock()
    mock_mcp_tool = MagicMock()
    mock_mcp_tool.model_dump.return_value = {
        "name": "simple_tool",
        "inputSchema": {"type": "object"},
    }
    mock_tool.to_mcp_tool.return_value = mock_mcp_tool

    result = _serialize_tools_without_output_schema([mock_tool])

    assert len(result) == 1
    assert result[0]["name"] == "simple_tool"
    assert "outputSchema" not in result[0]


# -- _normalize_call_tool_arguments tests --


def test_normalize_serializes_dict_with_anyof_string():
    """Dict value is JSON-serialized when schema has anyOf with string type."""
    arguments = {"request": {"dataset_id": 1, "config": {"key": "val"}}}
    schema = {
        "properties": {
            "request": {
                "anyOf": [
                    {"type": "string"},
                    {"$ref": "#/$defs/SomeModel"},
                ]
            }
        }
    }

    result = _normalize_call_tool_arguments(arguments, schema)

    assert isinstance(result["request"], str)
    assert json.loads(result["request"]) == {
        "dataset_id": 1,
        "config": {"key": "val"},
    }


def test_normalize_serializes_dict_with_oneof_string():
    """Dict value is JSON-serialized when schema has oneOf with string type."""
    arguments = {"request": {"name": "test"}}
    schema = {
        "properties": {
            "request": {
                "oneOf": [
                    {"type": "string"},
                    {"type": "object"},
                ]
            }
        }
    }

    result = _normalize_call_tool_arguments(arguments, schema)

    assert isinstance(result["request"], str)


def test_normalize_leaves_dict_without_string_variant():
    """Dict value is left as-is when schema has no string variant."""
    arguments = {"config": {"key": "val"}}
    schema = {
        "properties": {
            "config": {
                "anyOf": [
                    {"type": "object"},
                    {"type": "null"},
                ]
            }
        }
    }

    result = _normalize_call_tool_arguments(arguments, schema)

    assert isinstance(result["config"], dict)
    assert result["config"] == {"key": "val"}


def test_normalize_leaves_non_dict_unchanged():
    """Non-dict/list values pass through unchanged."""
    arguments = {"name": "test", "count": 42, "flag": True}
    schema = {
        "properties": {
            "name": {"type": "string"},
            "count": {"type": "integer"},
            "flag": {"type": "boolean"},
        }
    }

    result = _normalize_call_tool_arguments(arguments, schema)

    assert result == {"name": "test", "count": 42, "flag": True}


def test_normalize_returns_none_for_none_arguments():
    """None arguments returns None."""
    result = _normalize_call_tool_arguments(None, {"properties": {}})

    assert result is None


def test_normalize_returns_arguments_for_non_dict_schema():
    """Non-dict schema returns arguments unchanged."""
    arguments = {"request": {"key": "val"}}

    result = _normalize_call_tool_arguments(arguments, None)

    assert result is arguments


def test_normalize_serializes_list_with_anyof_string():
    """List value is JSON-serialized when schema has anyOf with string type."""
    arguments = {"items": [1, 2, 3]}
    schema = {
        "properties": {
            "items": {
                "anyOf": [
                    {"type": "string"},
                    {"type": "array", "items": {"type": "integer"}},
                ]
            }
        }
    }

    result = _normalize_call_tool_arguments(arguments, schema)

    assert isinstance(result["items"], str)
    assert json.loads(result["items"]) == [1, 2, 3]


def test_normalize_ignores_keys_not_in_schema():
    """Dict values for keys not in schema properties are left unchanged."""
    arguments = {"unknown_key": {"nested": True}}
    schema = {"properties": {"other_key": {"type": "string"}}}

    result = _normalize_call_tool_arguments(arguments, schema)

    assert isinstance(result["unknown_key"], dict)


# -- search schema fidelity tests --


def test_search_schema_preserves_references_and_constraints() -> None:
    """Shared and recursive definitions remain resolvable without losing constraints."""
    schema = {
        "type": "object",
        "properties": {
            "first": {"$ref": "#/$defs/Node", "description": "First", "maxItems": 2},
            "second": {"$ref": "#/$defs/Node"},
        },
        "required": ["first"],
        "additionalProperties": False,
        "$defs": {
            "Node": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "anyOf": [{"$ref": "#/$defs/Node"}, {"type": "integer"}],
                },
            },
        },
    }
    serializer = _create_search_result_serializer({"include_schemas": True})
    result = serializer([_make_mock_tool("tree", "A tree.", schema)])

    assert result[0]["inputSchema"] == schema


def test_search_schema_preserves_nullable_unions() -> None:
    """Nullable unions, siblings, defaults, and discriminator mappings are guidance."""
    schema = {
        "type": "object",
        "properties": {
            "config": {
                "oneOf": [{"$ref": "#/$defs/Config"}, {"type": "null"}],
                "description": "Optional config",
                "default": None,
                "discriminator": {
                    "propertyName": "kind",
                    "mapping": {"table": "#/$defs/Config"},
                },
            },
            "count": {
                "anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}],
                "default": None,
            },
        },
        "$defs": {
            "Config": {
                "type": "object",
                "properties": {"kind": {"const": "table"}},
                "required": ["kind"],
            },
        },
    }
    serializer = _create_search_result_serializer({"include_schemas": True})
    result = serializer([_make_mock_tool("nullable", "Nullable.", schema)])

    assert result[0]["inputSchema"] == schema


# -- _truncate_description tests --


def test_truncate_description_short_text():
    """Short text is returned as-is."""
    assert _truncate_description("Hello world", 300) == "Hello world"


def test_truncate_description_cuts_at_sentence():
    """Long text is cut at the last sentence boundary."""
    text = "First sentence. Second sentence. Third sentence that is quite long."
    result = _truncate_description(text, 40)
    assert result == "First sentence. Second sentence."


def test_truncate_description_without_sentence_boundary() -> None:
    """Omit prose rather than advertising a partial instruction."""
    text = "A very long single sentence without periods that goes on and on"
    result = _truncate_description(text, 30)
    assert result == ""


def test_truncate_description_empty():
    """Empty string returns empty."""
    assert _truncate_description("", 300) == ""


def test_truncate_description_zero_max() -> None:
    """A zero prose budget omits the description."""
    text = "Some text"
    result = _truncate_description(text, 0)
    assert result == ""


@pytest.mark.parametrize("limit", [1, 2, 20, 300])
def test_truncate_description_oversized(limit: int) -> None:
    """Oversized prose never exceeds even a very small configured budget."""
    assert _truncate_description("x" * 100_000, limit) == ""


def test_truncate_description_multiline_sentence() -> None:
    """A newline after punctuation is a sentence boundary too."""
    assert _truncate_description(
        "First sentence.\nA long instruction follows.", 20
    ) == ("First sentence.")


@pytest.mark.parametrize("marker", ["IMPORTANT:", "**IMPORTANT**:"])
def test_truncate_description_important_block_sentence(marker: str) -> None:
    """Do not advertise a half instruction when the cut falls in an IMPORTANT block."""
    prefix = f"Summary.\n\n{marker} First rule."
    text = prefix + "\n" + "An instruction too long for the remaining budget " * 100
    assert _truncate_description(text, 100) == "Summary."


def test_truncate_description_spends_budget_on_next_paragraph_sentences() -> None:
    """A following prose paragraph contributes the complete sentences that fit."""
    text = (
        "Delete a saved chart.\n\nIdentify the chart by ID (NOT name). "
        + "A long trailing sentence that cannot fit in the budget. " * 5
    )
    assert _truncate_description(text, 70) == (
        "Delete a saved chart.\n\nIdentify the chart by ID (NOT name)."
    )


@pytest.mark.parametrize(
    "following",
    [
        "Workflow:\n1. First step.\n2. Second step that is far too long " + "x" * 80,
        "Steps follow.\n- First item.\n- Second item " + "x" * 80,
        "Parameters:\n    None. Long text " + "x" * 80,
    ],
)
def test_truncate_description_never_starts_structured_paragraph(
    following: str,
) -> None:
    """Lists and headings after the kept paragraphs are never partly advertised."""
    assert _truncate_description(f"Summary.\n\n{following}", 60) == "Summary."


def test_truncate_description_drops_trailing_lead_in_sentence() -> None:
    """A kept paragraph ending in a colon must not advertise a cut-off list."""
    text = "Edit things. An LLM can:\n\n- first\n- second\n\n" + "x" * 300
    assert _truncate_description(text, 30) == "Edit things."


def test_truncate_description_keeps_lone_lead_in_sentence() -> None:
    """With no earlier sentence, the colon-terminated text is left untouched."""
    assert _truncate_description("An LLM can:\n\n- first\n\n" + "x" * 300, 15) == (
        "An LLM can:"
    )


def test_truncate_description_long_first_paragraph_keeps_sentences() -> None:
    """An overlong first paragraph still yields its complete leading sentences."""
    text = "Purpose line. " + "More detail here. " * 20 + "\n\nSecond paragraph."
    assert _truncate_description(text, 40) == "Purpose line. More detail here."


def test_truncate_description_structured_first_paragraph_keeps_sentences() -> None:
    """Without a kept paragraph, a structured first paragraph can be cut."""
    text = "USAGE NOTES:\n- do a. do b. do c. do d. do e."
    assert _truncate_description(text, 40) == (
        "USAGE NOTES:\n- do a. do b. do c. do d."
    )


# -- _create_search_result_serializer tests --


def _make_mock_tool(name, description, input_schema):
    """Helper to create a mock tool for serializer tests."""
    mock_tool = MagicMock()
    mock_mcp_tool = MagicMock()
    mock_mcp_tool.model_dump.return_value = {
        "name": name,
        "description": description,
        "inputSchema": input_schema,
    }
    mock_tool.to_mcp_tool.return_value = mock_mcp_tool
    return mock_tool


def test_create_serializer_compacts_schemas():
    """Search serialization keeps shared definitions and their references."""
    tool = _make_mock_tool(
        "list_charts",
        "List charts with filtering.",
        {
            "type": "object",
            "properties": {
                "filters": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/ChartFilter"},
                }
            },
            "$defs": {
                "ChartFilter": {
                    "type": "object",
                    "properties": {"col": {"type": "string"}},
                }
            },
        },
    )

    serializer = _create_search_result_serializer(
        {"include_schemas": True, "compact_schemas": True}
    )
    result = serializer([tool])

    assert len(result) == 1
    schema = result[0]["inputSchema"]
    assert schema["$defs"]["ChartFilter"]["properties"] == {"col": {"type": "string"}}
    assert schema["properties"]["filters"]["items"] == {"$ref": "#/$defs/ChartFilter"}


def test_create_serializer_truncates_descriptions():
    """Compact serializer truncates long tool descriptions."""
    long_desc = "Short intro. " + "x" * 500
    tool = _make_mock_tool(
        "generate_chart",
        long_desc,
        {"type": "object"},
    )

    serializer = _create_search_result_serializer({"max_description_length": 50})
    result = serializer([tool])

    assert len(result[0]["description"]) <= 53  # 50 + potential "..."


@pytest.mark.parametrize("compact", [False, True])
def test_create_serializer_disabled(compact: bool) -> None:
    """An explicit zero description limit disables truncation in either mode."""
    tool = _make_mock_tool(
        "test_tool",
        "A long description " * 20,
        {
            "type": "object",
            "$defs": {"Model": {"type": "object"}},
        },
    )

    serializer = _create_search_result_serializer(
        {
            "include_schemas": True,
            "compact_schemas": compact,
            "max_description_length": 0,
        }
    )
    result = serializer([tool])

    # $defs should still be present (compaction disabled)
    assert "$defs" in result[0]["inputSchema"]
    # Description should not be truncated
    assert result[0]["description"] == "A long description " * 20


def test_create_serializer_compact_false_disables_truncation():
    """compact_schemas=False also disables description truncation by default."""
    long_desc = "A very long description. " * 30
    tool = _make_mock_tool(
        "test_tool",
        long_desc,
        {"type": "object", "$defs": {"Model": {"type": "object"}}},
    )

    serializer = _create_search_result_serializer(
        {"include_schemas": True, "compact_schemas": False}
    )
    result = serializer([tool])

    # $defs should still be present (compaction disabled)
    assert "$defs" in result[0]["inputSchema"]
    # Description should NOT be truncated (max_desc defaults to 0 when compact=False)
    assert result[0]["description"] == long_desc


def test_create_serializer_compact_false_explicit_truncation():
    """compact_schemas=False with explicit max_description_length still truncates."""
    long_desc = "First sentence. " + "x" * 500
    tool = _make_mock_tool(
        "test_tool",
        long_desc,
        {"type": "object", "$defs": {"Model": {"type": "object"}}},
    )

    serializer = _create_search_result_serializer(
        {
            "include_schemas": True,
            "compact_schemas": False,
            "max_description_length": 200,
        }
    )
    result = serializer([tool])

    # $defs should still be present (compaction disabled)
    assert "$defs" in result[0]["inputSchema"]
    # Description SHOULD be truncated (explicitly requested)
    assert len(result[0]["description"]) <= 203


def test_create_serializer_uses_config_defaults():
    """Empty config defaults to summary mode (include_schemas=False).

    The new default omits inputSchema and adds parameters_hint instead.
    Descriptions are still truncated to 300 chars.
    """
    long_desc = "First sentence. " + "x" * 500
    tool = _make_mock_tool(
        "test_tool",
        long_desc,
        {
            "type": "object",
            "$defs": {"Model": {"type": "object"}},
            "properties": {"x": {"$ref": "#/$defs/Model"}},
        },
    )

    serializer = _create_search_result_serializer({})
    result = serializer([tool])

    # Summary mode: no inputSchema, parameters_hint present
    assert "inputSchema" not in result[0]
    assert result[0]["parameters_hint"] == "x"
    # Description still truncated to default 300
    assert len(result[0]["description"]) <= 303


def test_apply_transform_uses_compact_serializer():
    """_apply_tool_search_transform wires _create_search_result_serializer."""
    mock_mcp = MagicMock()
    config = {
        "strategy": "bm25",
        "max_results": 5,
        "always_visible": ["health_check"],
        "search_tool_name": "search_tools",
        "call_tool_name": "call_tool",
        "compact_schemas": True,
        "max_description_length": 200,
    }

    _apply_tool_search_transform(mock_mcp, config)

    mock_mcp.add_transform.assert_called_once()
    transform = mock_mcp.add_transform.call_args[0][0]
    # The serializer should NOT be the plain _serialize_tools_without_output_schema
    assert (
        transform._search_result_serializer
        is not _serialize_tools_without_output_schema
    )


def test_tool_search_permission_filter_hides_disallowed_tools():
    """Search candidates exclude tools the current user cannot execute."""
    app = Flask(__name__)
    app.config["MCP_RBAC_ENABLED"] = True

    def permitted_tool():
        pass

    def denied_tool():
        pass

    for func in (permitted_tool, denied_tool):
        setattr(func, CLASS_PERMISSION_ATTR, "Dataset")
        setattr(func, METHOD_PERMISSION_ATTR, "get_drill_info")

    permitted = SimpleNamespace(fn=permitted_tool)
    denied = SimpleNamespace(fn=denied_tool)
    public = SimpleNamespace(fn=lambda: None)

    with app.app_context():
        g.user = SimpleNamespace(username="viewer")
        with patch(
            "superset.mcp_service.auth.security_manager", new_callable=MagicMock
        ) as security_manager:
            security_manager.can_access.side_effect = [True, False]

            result = _filter_tools_by_current_user_permission(
                [permitted, denied, public]
            )

    assert result == [permitted, public]
    security_manager.can_access.assert_any_call("can_get_drill_info", "Dataset")


def test_tool_search_permission_filter_hides_protected_tools_without_user() -> None:
    """Protected tools are hidden from search when no Flask user is present."""
    app = Flask(__name__)
    app.config["MCP_RBAC_ENABLED"] = True

    def protected_tool():
        pass

    setattr(protected_tool, CLASS_PERMISSION_ATTR, "Dataset")
    setattr(protected_tool, METHOD_PERMISSION_ATTR, "get_drill_info")

    protected = SimpleNamespace(fn=protected_tool)
    auth_only = SimpleNamespace(fn=lambda: None)
    auth_only.fn._mcp_auth_protected = True
    public = SimpleNamespace(fn=lambda: None)

    with app.app_context():
        result = _filter_tools_by_current_user_permission(
            [protected, auth_only, public]
        )

    assert result == [public]


@pytest.mark.parametrize("error", [None, PermissionError("Invalid API key")])
@pytest.mark.parametrize("rbac_enabled", [True, False])
def test_tool_search_permission_filter_denies_all_on_unresolved_user(
    error: PermissionError | None, rbac_enabled: bool
) -> None:
    """An unresolved user or rejected credentials hide even public tools."""
    app = Flask(__name__)
    app.config["MCP_RBAC_ENABLED"] = rbac_enabled

    def protected_tool():
        pass

    setattr(protected_tool, CLASS_PERMISSION_ATTR, "Dataset")
    setattr(protected_tool, METHOD_PERMISSION_ATTR, "read")

    protected = SimpleNamespace(fn=protected_tool)
    public = SimpleNamespace(fn=lambda: None)

    with app.app_context():
        with patch(
            "superset.mcp_service.auth.get_user_from_request",
            return_value=None,
            side_effect=error,
        ):
            result = _filter_tools_by_current_user_permission([protected, public])

    assert result == []


@pytest.mark.parametrize(
    ("source", "error"),
    [
        ("_resolve_user_from_jwt_context", ValueError("Rejected JWT")),
        ("_resolve_user_from_api_key", PermissionError("Invalid API key")),
    ],
)
def test_tool_search_permission_filter_ignores_middleware_user_on_rejected_token(
    source: str, error: Exception
) -> None:
    """A rejected token denies search even when external middleware set g.user.

    Tool calls resolve the user from the presented token before falling back to
    ``g.user``, so a rejected token is denied there. Search must apply the same
    resolution instead of listing the middleware user's tools.
    """
    app = Flask(__name__)
    app.config["MCP_RBAC_ENABLED"] = True

    def protected_tool():
        pass

    setattr(protected_tool, CLASS_PERMISSION_ATTR, "Dataset")
    setattr(protected_tool, METHOD_PERMISSION_ATTR, "read")

    protected = SimpleNamespace(fn=protected_tool)
    public = SimpleNamespace(fn=lambda: None)

    with app.test_request_context():
        g.user = SimpleNamespace(username="middleware_admin")
        with (
            patch(
                "superset.mcp_service.auth._resolve_user_from_jwt_context",
                return_value=None,
            ),
            patch(f"superset.mcp_service.auth.{source}", side_effect=error),
            patch(
                "superset.mcp_service.auth.security_manager", new_callable=Mock
            ) as security_manager,
        ):
            security_manager.can_access.return_value = True
            result = _filter_tools_by_current_user_permission([protected, public])
            g.user = SimpleNamespace(username="middleware_admin")
            # The tool-call path denies the same request.
            with pytest.raises(type(error)):
                _setup_user_context()

    assert result == []


def test_tool_search_permission_filter_uses_middleware_user_without_token() -> None:
    """With no token presented, search falls back to the middleware's g.user."""
    app = Flask(__name__)
    app.config["MCP_RBAC_ENABLED"] = True

    def protected_tool():
        pass

    setattr(protected_tool, CLASS_PERMISSION_ATTR, "Dataset")
    setattr(protected_tool, METHOD_PERMISSION_ATTR, "read")

    protected = SimpleNamespace(fn=protected_tool)

    with app.test_request_context():
        middleware_user = SimpleNamespace(username="middleware_viewer")
        g.user = middleware_user
        with (
            patch(
                "superset.mcp_service.auth._resolve_user_from_jwt_context",
                return_value=None,
            ),
            patch(
                "superset.mcp_service.auth._resolve_user_from_api_key",
                return_value=None,
            ),
            patch(
                "superset.mcp_service.auth.security_manager", new_callable=Mock
            ) as security_manager,
        ):
            security_manager.can_access.return_value = True
            result = _filter_tools_by_current_user_permission([protected])
            assert g.user is middleware_user

    assert result == [protected]


def test_tool_search_filter_hides_metadata_tools_without_access() -> None:
    """Privacy-marked tools are hidden even if broad Dataset read exists."""
    app = Flask(__name__)
    app.config["MCP_RBAC_ENABLED"] = True

    @requires_data_model_metadata_access
    def metadata_tool():
        pass

    metadata = SimpleNamespace(fn=metadata_tool)
    public = SimpleNamespace(fn=lambda: None)

    with app.app_context():
        g.user = SimpleNamespace(username="viewer")
        with patch(
            "superset.mcp_service.privacy.user_can_view_data_model_metadata",
            return_value=False,
        ):
            result = _filter_tools_by_current_user_permission([metadata, public])

    assert result == [public]


def test_tool_search_permission_filter_still_applies_rbac_to_metadata_tools() -> None:
    """Privacy-marked tools still require the underlying tool permission."""
    app = Flask(__name__)
    app.config["MCP_RBAC_ENABLED"] = True

    @requires_data_model_metadata_access
    def metadata_tool():
        pass

    setattr(metadata_tool, CLASS_PERMISSION_ATTR, "Dataset")
    setattr(metadata_tool, METHOD_PERMISSION_ATTR, "get_drill_info")

    metadata = SimpleNamespace(fn=metadata_tool)
    public = SimpleNamespace(fn=lambda: None)

    with app.app_context():
        g.user = SimpleNamespace(username="viewer")
        with (
            patch(
                "superset.mcp_service.privacy.user_can_view_data_model_metadata",
                return_value=True,
            ),
            patch(
                "superset.mcp_service.auth.security_manager", new_callable=Mock
            ) as security_manager,
        ):
            security_manager.can_access.return_value = False
            result = _filter_tools_by_current_user_permission([metadata, public])

    assert result == [public]


def test_tool_search_permission_filter_resolves_user_from_request() -> None:
    """Search filtering resolves the current user when g.user is not already set."""
    app = Flask(__name__)
    app.config["MCP_RBAC_ENABLED"] = True

    def protected_tool():
        pass

    setattr(protected_tool, CLASS_PERMISSION_ATTR, "Dataset")
    setattr(protected_tool, METHOD_PERMISSION_ATTR, "read")

    protected = SimpleNamespace(fn=protected_tool)

    with app.app_context():
        with (
            patch(
                "superset.mcp_service.auth.get_user_from_request",
                return_value=SimpleNamespace(username="viewer"),
            ),
            patch(
                "superset.mcp_service.auth.security_manager", new_callable=Mock
            ) as security_manager,
        ):
            security_manager.can_access.return_value = True
            result = _filter_tools_by_current_user_permission([protected])

    assert result == [protected]


def test_tool_search_permission_filter_keeps_get_schema_visible_without_metadata() -> (
    None
):
    """get_schema remains discoverable when only safe model types are available."""
    from superset.mcp_service.system.tool.get_schema import get_schema

    app = Flask(__name__)
    app.config["MCP_RBAC_ENABLED"] = True

    schema_tool = SimpleNamespace(fn=get_schema)

    with app.app_context():
        g.user = SimpleNamespace(username="viewer")
        with (
            patch(
                "superset.mcp_service.privacy.user_can_view_data_model_metadata",
                return_value=False,
            ),
            patch(
                "superset.mcp_service.auth.security_manager", new_callable=Mock
            ) as security_manager,
        ):
            security_manager.can_access.return_value = True
            result = _filter_tools_by_current_user_permission([schema_tool])

    assert result == [schema_tool]


# -- _extract_parameter_names tests --


def test_extract_parameter_names_basic():
    """Returns comma-separated top-level property names."""
    schema = {
        "type": "object",
        "properties": {
            "page": {"type": "integer"},
            "page_size": {"type": "integer"},
            "search": {"type": "string"},
        },
    }

    result = _extract_parameter_names(schema)

    assert result == "page, page_size, search"


def test_extract_parameter_names_empty_properties():
    """Returns empty string when properties dict is empty."""
    schema = {"type": "object", "properties": {}}

    result = _extract_parameter_names(schema)

    assert result == ""


def test_extract_parameter_names_no_properties_key():
    """Returns empty string when properties key is absent."""
    schema = {"type": "object"}

    result = _extract_parameter_names(schema)

    assert result == ""


def test_extract_parameter_names_with_refs():
    """Extracts names regardless of the shape of property values."""
    schema = {
        "type": "object",
        "properties": {
            "filters": {"type": "array", "items": {"$ref": "#/$defs/ChartFilter"}},
            "select_columns": {"type": "array"},
        },
        "$defs": {"ChartFilter": {"type": "object"}},
    }

    result = _extract_parameter_names(schema)

    assert result == "filters, select_columns"


# -- _create_search_result_serializer summary mode (include_schemas=False) --


def test_create_serializer_summary_mode_strips_input_schema():
    """When include_schemas=False, inputSchema is absent from results."""
    tool = _make_mock_tool(
        "list_charts",
        "List charts.",
        {
            "type": "object",
            "properties": {
                "page": {"type": "integer"},
                "search": {"type": "string"},
            },
        },
    )

    serializer = _create_search_result_serializer({"include_schemas": False})
    result = serializer([tool])

    assert len(result) == 1
    assert "inputSchema" not in result[0]
    assert result[0]["name"] == "list_charts"


def test_create_serializer_summary_mode_adds_parameters_hint():
    """When include_schemas=False, parameters_hint lists top-level param names."""
    tool = _make_mock_tool(
        "list_charts",
        "List charts.",
        {
            "type": "object",
            "properties": {
                "page": {"type": "integer"},
                "page_size": {"type": "integer"},
                "search": {"type": "string"},
            },
        },
    )

    serializer = _create_search_result_serializer({"include_schemas": False})
    result = serializer([tool])

    assert result[0]["parameters_hint"] == "page, page_size, search"


def test_create_serializer_summary_mode_no_hint_when_no_properties():
    """When inputSchema has no properties, parameters_hint is absent."""
    tool = _make_mock_tool(
        "health_check",
        "Health check.",
        {"type": "object"},
    )

    serializer = _create_search_result_serializer({"include_schemas": False})
    result = serializer([tool])

    assert "inputSchema" not in result[0]
    assert "parameters_hint" not in result[0]


def test_create_serializer_summary_mode_truncates_description():
    """Summary mode still truncates descriptions to max_description_length."""
    long_desc = "First sentence. " + "x" * 500
    tool = _make_mock_tool(
        "list_charts",
        long_desc,
        {"type": "object", "properties": {"page": {"type": "integer"}}},
    )

    serializer = _create_search_result_serializer(
        {"include_schemas": False, "max_description_length": 50}
    )
    result = serializer([tool])

    assert len(result[0]["description"]) <= 53


def test_create_serializer_summary_mode_is_default():
    """Empty config defaults to summary mode (include_schemas=False)."""
    tool = _make_mock_tool(
        "list_charts",
        "List charts.",
        {
            "type": "object",
            "properties": {"page": {"type": "integer"}},
        },
    )

    serializer = _create_search_result_serializer({})
    result = serializer([tool])

    assert "inputSchema" not in result[0]
    assert "parameters_hint" in result[0]


def test_create_serializer_include_schemas_true_restores_full_schema():
    """include_schemas=True preserves inputSchema in results."""
    schema = {
        "type": "object",
        "properties": {"page": {"type": "integer"}},
        "$defs": {"Model": {"type": "object"}},
    }
    tool = _make_mock_tool("list_charts", "List charts.", schema)

    serializer = _create_search_result_serializer(
        {"include_schemas": True, "compact_schemas": False, "max_description_length": 0}
    )
    result = serializer([tool])

    assert "inputSchema" in result[0]
    assert "parameters_hint" not in result[0]
    assert "$defs" in result[0]["inputSchema"]


def test_create_serializer_include_schemas_true_with_compact():
    """The legacy compact setting must not expand or weaken input schemas."""
    schema = {
        "type": "object",
        "properties": {
            "filters": {"type": "array", "items": {"$ref": "#/$defs/ChartFilter"}}
        },
        "$defs": {"ChartFilter": {"type": "object"}},
    }
    tool = _make_mock_tool("list_charts", "List charts.", schema)

    serializer = _create_search_result_serializer(
        {"include_schemas": True, "compact_schemas": True}
    )
    result = serializer([tool])

    assert "inputSchema" in result[0]
    assert result[0]["inputSchema"] == schema


# -- search_tools optional query tests --


def test_call_tool_proxy_rejects_synthetic_names_with_warning_log_level() -> None:
    """call_tool proxy raises ToolError(log_level=WARNING) for synthetic names.

    FastMCP logs ToolError at the exception's log_level before middleware sees
    it.  Synthetic-name rejections are LLM misuse (a 400-class error), not
    system failures, so WARNING prevents them from reaching Sentry via the
    ERROR-level LoggingIntegration.
    """
    import asyncio

    from fastmcp.exceptions import ToolError as FastMCPToolError

    mock_mcp = MagicMock()
    config = {
        "strategy": "bm25",
        "max_results": 5,
        "always_visible": [],
        "search_tool_name": "search_tools",
        "call_tool_name": "call_tool",
    }
    _apply_tool_search_transform(mock_mcp, config)
    transform = mock_mcp.add_transform.call_args[0][0]
    call_tool_obj = transform._make_call_tool()

    async def _run_and_capture(name: str) -> FastMCPToolError:
        import pytest

        with pytest.raises(FastMCPToolError) as exc_info:
            await call_tool_obj.fn(name=name, arguments=None, ctx=None)
        return exc_info.value

    for synthetic_name in ("search_tools", "call_tool"):
        exc = asyncio.run(_run_and_capture(synthetic_name))
        assert exc.log_level == logging.WARNING, (
            f"Expected WARNING for '{synthetic_name}', got {exc.log_level}"
        )
        assert synthetic_name in str(exc)


def test_search_tool_query_is_optional_in_schema() -> None:
    """search_tools schema marks query optional with a flat concrete type.

    The query schema must not use ``anyOf`` — MCP bridges (mcp-remote,
    Claude Desktop) strip ``anyOf`` and leave the field typeless, the same
    failure mode ``_fix_call_tool_arguments`` guards against.
    """
    mock_mcp = MagicMock()
    config = {
        "strategy": "bm25",
        "max_results": 5,
        "always_visible": [],
        "search_tool_name": "search_tools",
        "call_tool_name": "call_tool",
    }
    _apply_tool_search_transform(mock_mcp, config)
    transform = mock_mcp.add_transform.call_args[0][0]
    search_tool = transform._make_search_tool()

    params = search_tool.parameters
    assert "query" not in params.get("required", [])
    query_schema = params["properties"]["query"]
    assert query_schema["type"] == "string"
    assert "anyOf" not in query_schema


@pytest.mark.parametrize("strategy", ["bm25", "regex"])
@pytest.mark.parametrize("query", [None, "generate_chart"])
@pytest.mark.parametrize(
    "failure_point",
    ["run_in_metadata_thread", "_filter_tools_by_current_user_permission"],
)
def test_search_hides_tools_when_visibility_filter_fails(
    strategy: str, query: str | None, failure_point: str
) -> None:
    server = MagicMock()
    _apply_tool_search_transform(server, {"strategy": strategy})
    transform = server.add_transform.call_args.args[0]
    tool = Tool.from_function(lambda: None, name="generate_chart")
    with (
        patch.object(transform, "get_tool_catalog", AsyncMock(return_value=[tool])),
        patch(
            f"superset.mcp_service.server.{failure_point}",
            side_effect=RuntimeError("metadata lookup failed"),
        ),
    ):
        result = asyncio.run(transform._make_search_tool().fn(query=query, ctx=None))

    assert result == []


def test_search_tool_with_no_query_returns_all_visible_tools() -> None:
    """search_tools returns all visible tools when called with no arguments."""
    import asyncio
    from unittest.mock import AsyncMock

    mock_mcp = MagicMock()
    config = {
        "strategy": "bm25",
        "max_results": 5,
        "always_visible": [],
        "search_tool_name": "search_tools",
        "call_tool_name": "call_tool",
    }
    _apply_tool_search_transform(mock_mcp, config)
    transform = mock_mcp.add_transform.call_args[0][0]

    tool_a = MagicMock()
    tool_b = MagicMock()
    all_tools = [tool_a, tool_b]

    async def run() -> list[MagicMock]:
        transform._get_visible_tools = AsyncMock(return_value=all_tools)
        transform._render_results = AsyncMock(return_value=[{"name": "tool_a"}])
        search_tool = transform._make_search_tool()
        await search_tool.run({})  # must not raise ValidationError
        return transform._render_results.call_args[0][0]

    rendered_with = asyncio.run(run())
    assert rendered_with == all_tools


def test_search_tool_empty_string_query_returns_all_visible_tools() -> None:
    """An explicitly empty query is treated like an omitted one (fail open).

    BM25/regex search with no search terms would rank nothing and return
    an empty catalog — the same discovery footgun as the required-query
    bug. Clients sending ``{"query": ""}`` to mean "list everything" get
    the full visible catalog instead.
    """
    import asyncio
    from unittest.mock import AsyncMock

    mock_mcp = MagicMock()
    config = {
        "strategy": "bm25",
        "max_results": 5,
        "always_visible": [],
        "search_tool_name": "search_tools",
        "call_tool_name": "call_tool",
    }
    _apply_tool_search_transform(mock_mcp, config)
    transform = mock_mcp.add_transform.call_args[0][0]

    all_tools = [MagicMock(), MagicMock()]

    async def run() -> list[MagicMock]:
        transform._get_visible_tools = AsyncMock(return_value=all_tools)
        transform._search = AsyncMock()
        transform._render_results = AsyncMock(return_value=[])
        search_tool = transform._make_search_tool()
        await search_tool.run({"query": ""})
        return transform._render_results.call_args[0][0]

    rendered_with = asyncio.run(run())
    assert rendered_with == all_tools
    assert not transform._search.called


def test_search_tool_regex_with_no_query_returns_all_visible_tools() -> None:
    """Regex strategy returns all visible tools when called with no arguments."""
    import asyncio
    from unittest.mock import AsyncMock

    mock_mcp = MagicMock()
    config = {
        "strategy": "regex",
        "max_results": 5,
        "always_visible": [],
        "search_tool_name": "search_tools",
        "call_tool_name": "call_tool",
    }
    _apply_tool_search_transform(mock_mcp, config)
    transform = mock_mcp.add_transform.call_args[0][0]

    all_tools = [MagicMock(), MagicMock()]

    async def run() -> list[MagicMock]:
        transform._get_visible_tools = AsyncMock(return_value=all_tools)
        transform._render_results = AsyncMock(return_value=[])
        search_tool = transform._make_search_tool()
        await search_tool.run({})
        return transform._render_results.call_args[0][0]

    rendered_with = asyncio.run(run())
    assert rendered_with == all_tools


@pytest.fixture
def bm25_transform() -> BM25SearchTransform:
    """Build the production transform with the default search result budget."""
    server = MagicMock()
    _apply_tool_search_transform(
        server,
        {
            "strategy": "bm25",
            "max_results": 5,
            "always_visible": ["health_check"],
        },
    )
    return server.add_transform.call_args[0][0]


@pytest.fixture
def crowded_catalog() -> list[Tool]:
    """Build more competing name mentions than fit in one search response."""
    return [
        Tool.from_function(
            lambda: None,
            name=f"peer_{index}",
            description="Use generate_chart to create charts.",
        )
        for index in range(8)
    ] + [
        Tool.from_function(
            lambda: None, name="generate_chart", description="Create charts."
        )
    ]


@pytest.mark.parametrize("description_size", [1, 10000])
@pytest.mark.parametrize(
    "query", ["generate_chart", " GENERATE_chart ", "generate  chart"]
)
def test_bm25_promotes_exact_name(
    bm25_transform: BM25SearchTransform,
    crowded_catalog: list[Tool],
    description_size: int,
    query: str,
) -> None:
    """Exact names survive crowded descriptions and document-length penalties."""
    exact = crowded_catalog[-1]
    exact.description = "Create charts with configurable visualization options. " * (
        description_size
    )
    baseline = asyncio.run(
        BM25SearchTransform(max_results=5)._search(crowded_catalog, "generate_chart")
    )
    assert exact not in baseline

    results = asyncio.run(bm25_transform._search(crowded_catalog, query))

    assert results[0] is exact
    assert len(results) == 5
    assert len({tool.name for tool in results}) == 5


@pytest.mark.parametrize("query", ["charts", "create charts", "generate", "no_match"])
def test_bm25_non_exact_ranking_unchanged(
    bm25_transform: BM25SearchTransform,
    crowded_catalog: list[Tool],
    query: str,
) -> None:
    """Non-exact searches preserve upstream BM25 ranking and result count."""
    expected = asyncio.run(
        BM25SearchTransform(max_results=5)._search(crowded_catalog, query)
    )
    assert asyncio.run(bm25_transform._search(crowded_catalog, query)) == expected


@pytest.mark.parametrize("exclusion", ["permission", "catalog", "pinned"])
def test_bm25_exact_name_respects_visibility(
    bm25_transform: BM25SearchTransform,
    crowded_catalog: list[Tool],
    exclusion: str,
) -> None:
    """Promotion cannot recover RBAC-denied, catalog-hidden, or pinned tools."""
    exact = crowded_catalog[-1]
    # Warm the same transform for a caller who could previously see this tool.
    assert asyncio.run(bm25_transform._search(crowded_catalog, exact.name))[0] is exact
    catalog = crowded_catalog
    if exclusion == "catalog":
        catalog = crowded_catalog[:-1]
    elif exclusion == "pinned":
        bm25_transform._always_visible.add(exact.name)
    else:
        setattr(exact.fn, CLASS_PERMISSION_ATTR, "Chart")
        setattr(exact.fn, METHOD_PERMISSION_ATTR, "write")

    app = Flask(__name__)
    app.config["MCP_RBAC_ENABLED"] = True
    with (
        app.app_context(),
        patch.object(
            bm25_transform, "get_tool_catalog", AsyncMock(return_value=catalog)
        ),
        patch(
            "superset.mcp_service.auth.security_manager", new_callable=MagicMock
        ) as security_manager,
    ):
        g.user = SimpleNamespace(username="viewer")
        security_manager.can_access.return_value = False
        search_tool = bm25_transform._make_search_tool()
        results = asyncio.run(search_tool.fn(query=exact.name, ctx=None))

    assert exact.name not in [tool["name"] for tool in results]
    assert len(results) == 5
    if exclusion == "permission":
        security_manager.can_access.assert_called_with("can_write", "Chart")


def test_bm25_always_visible_tools_stay_pinned(
    bm25_transform: BM25SearchTransform,
    crowded_catalog: list[Tool],
) -> None:
    """Pinned tools remain listed and do not consume the search result budget."""
    health = Tool.from_function(lambda: None, name="health_check")
    catalog = [health, *crowded_catalog]
    listed = asyncio.run(bm25_transform.transform_tools(catalog))
    assert {tool.name for tool in listed} == {
        "health_check",
        "search_tools",
        "call_tool",
    }
    with patch.object(
        bm25_transform, "get_tool_catalog", AsyncMock(return_value=catalog)
    ):
        results = asyncio.run(
            bm25_transform._make_search_tool().fn(query="generate_chart", ctx=None)
        )
    assert results[0]["name"] == "generate_chart"
    assert len(results) == 5
    assert "health_check" not in [tool["name"] for tool in results]


@pytest.fixture
def production_bm25_transform() -> BM25SearchTransform:
    """Build the transform from the shipped search configuration."""
    server = MagicMock()
    _apply_tool_search_transform(server, dict(MCP_TOOL_SEARCH_CONFIG))
    return server.add_transform.call_args[0][0]


@pytest.fixture
def registered_catalog() -> list[Tool]:
    """Return every registered tool as the search catalog reads it."""
    from superset.mcp_service.app import mcp

    # search_tools reads the catalog through list_tools middleware.
    catalog = list(asyncio.run(mcp.list_tools()))
    assert {"generate_chart", "health_check"} <= {tool.name for tool in catalog}
    return catalog


def _exact_name_search(
    transform: BM25SearchTransform,
    catalog: list[Tool],
    *,
    can_access: bool | Callable[[str, str], bool],
    can_view_metadata: bool,
    query_for: Callable[[str], str] = lambda name: name,
) -> tuple[dict[str, list[str]], set[str]]:
    """Search each tool's name (or ``query_for(name)``) through search_tools.

    Returns the ranked names for every query and the caller's visible names.
    """
    app = Flask(__name__)
    app.config["MCP_RBAC_ENABLED"] = True
    with (
        app.app_context(),
        patch.object(transform, "get_tool_catalog", AsyncMock(return_value=catalog)),
        patch(
            "superset.mcp_service.auth.security_manager", new_callable=MagicMock
        ) as security_manager,
        patch(
            "superset.mcp_service.privacy.user_can_view_data_model_metadata",
            return_value=can_view_metadata,
        ),
    ):
        g.user = SimpleNamespace(username="viewer")
        if callable(can_access):
            security_manager.can_access.side_effect = can_access
        else:
            security_manager.can_access.return_value = can_access
        visible = {
            tool.name for tool in asyncio.run(transform._get_visible_tools(None))
        }
        search = transform._make_search_tool().fn
        results = {
            tool.name: [
                result["name"]
                for result in asyncio.run(search(query=query_for(tool.name)))
            ]
            for tool in catalog
        }
    return results, visible


def test_bm25_exact_name_finds_every_registered_tool(
    production_bm25_transform: BM25SearchTransform,
    registered_catalog: list[Tool],
) -> None:
    """Every searchable registered tool is the first result for its own name.

    Long definitions such as generate_chart previously ranked below the
    result limit for their own names.
    """
    results, visible = _exact_name_search(
        production_bm25_transform,
        registered_catalog,
        can_access=True,
        can_view_metadata=True,
    )
    pinned: set[str] = set(MCP_TOOL_SEARCH_CONFIG["always_visible"])
    assert visible == {tool.name for tool in registered_catalog} - pinned

    not_first: dict[str, list[str]] = {
        name: ranked[:1]
        for name, ranked in results.items()
        if name in visible and ranked[:1] != [name]
    }
    assert not_first == {}
    for name in pinned:
        assert name not in results[name]


def _production_search(
    transform: BM25SearchTransform, catalog: list[Tool], query: str
) -> list[str]:
    """Rank the unpinned registered catalog the way search_tools does."""
    pinned: set[str] = set(MCP_TOOL_SEARCH_CONFIG["always_visible"])
    searchable = [tool for tool in catalog if tool.name not in pinned]
    return [tool.name for tool in asyncio.run(transform._search(searchable, query))]


@pytest.mark.parametrize(
    "query, expected",
    [
        ("get dataset info execute sql", ["get_dataset_info", "execute_sql"]),
        ("get chart info and list dashboards", ["get_chart_info", "list_dashboards"]),
        ("generate chart and list dashboards", ["generate_chart", "list_dashboards"]),
        ("get dataset info", ["get_dataset_info"]),
        ("execute sql", ["execute_sql"]),
        ("list dashboards", ["list_dashboards"]),
    ],
)
def test_bm25_names_spelled_out_by_query_rank_first(
    production_bm25_transform: BM25SearchTransform,
    registered_catalog: list[Tool],
    query: str,
    expected: list[str],
) -> None:
    """Tools whose full names appear in the query lead the results.

    The long ``get_dataset_info`` definition sat at the edge of the result
    limit for "get dataset info execute sql" even though its name is spelled
    out, so small catalog changes pushed it out entirely.
    """
    results = _production_search(production_bm25_transform, registered_catalog, query)

    assert set(results[: len(expected)]) == set(expected)
    assert len(results) <= MCP_TOOL_SEARCH_CONFIG["max_results"]
    assert len(set(results)) == len(results)


def test_bm25_multi_intent_query_stays_within_result_limit(
    production_bm25_transform: BM25SearchTransform,
    registered_catalog: list[Tool],
) -> None:
    """Name matches never exceed the limit, even when more tools qualify."""
    query = (
        "generate chart get chart info get dataset info get dashboard info "
        "list dashboards execute sql"
    )

    results = _production_search(production_bm25_transform, registered_catalog, query)

    assert len(results) == MCP_TOOL_SEARCH_CONFIG["max_results"]
    assert len(set(results)) == len(results)


@pytest.mark.parametrize("query", ["charts", "create charts", "generate", "no_match"])
def test_bm25_name_coverage_ignores_partial_name_matches(
    bm25_transform: BM25SearchTransform,
    crowded_catalog: list[Tool],
    query: str,
) -> None:
    """A query containing only part of a name does not promote that tool."""
    expected = asyncio.run(
        BM25SearchTransform(max_results=5)._search(crowded_catalog, query)
    )
    assert asyncio.run(bm25_transform._search(crowded_catalog, query)) == expected


def test_bm25_name_coverage_ranks_longer_names_first(
    bm25_transform: BM25SearchTransform,
) -> None:
    """Among covered names, more specific (longer) names come first."""
    catalog = [
        Tool.from_function(
            lambda: None, name=name, description="Report details. " * count
        )
        for count, name in enumerate(
            ["list_things", "get_thing_info_detail", "get_thing_info"], start=1
        )
    ] + [
        Tool.from_function(
            lambda: None, name=f"noise_{index}", description="get thing info " * 20
        )
        for index in range(8)
    ]

    results = asyncio.run(
        bm25_transform._search(catalog, "get thing info detail list things")
    )

    assert [tool.name for tool in results[:2]] == [
        "get_thing_info_detail",
        "list_things",
    ]
    assert len(results) == 5


@pytest.mark.parametrize("reverse_catalog", [False, True])
def test_bm25_name_coverage_cut_follows_query_order(
    bm25_transform: BM25SearchTransform,
    reverse_catalog: bool,
) -> None:
    """Unranked covered names survive the cut by query order, not catalog order."""
    names = [f"get_report_{index}" for index in range(10, 16)]
    catalog = [Tool.from_function(lambda: None, name=name) for name in names]
    if reverse_catalog:
        catalog.reverse()
    query = " ".join(name.replace("_", " ") for name in names)

    with patch.object(BM25SearchTransform, "_search", AsyncMock(return_value=[])):
        results = asyncio.run(bm25_transform._search(catalog, query))

    assert [tool.name for tool in results] == names[:5]


@pytest.mark.parametrize("reverse_catalog", [False, True])
def test_bm25_multi_intent_cut_is_independent_of_catalog_order(
    production_bm25_transform: BM25SearchTransform,
    registered_catalog: list[Tool],
    reverse_catalog: bool,
) -> None:
    """The registered catalog gives the same multi-intent cut in either order."""
    catalog = (
        list(reversed(registered_catalog)) if reverse_catalog else registered_catalog
    )
    query = (
        "generate chart get chart info get dataset info get dashboard info "
        "list dashboards execute sql"
    )

    assert _production_search(production_bm25_transform, catalog, query) == [
        "get_chart_info",
        "get_dataset_info",
        "get_dashboard_info",
        "generate_chart",
        "list_dashboards",
    ]


def test_bm25_nested_name_does_not_displace_metrics(
    production_bm25_transform: BM25SearchTransform,
    registered_catalog: list[Tool],
) -> None:
    """A metric creation intent does not also promote dataset creation."""
    query = "create dataset metric for revenue"
    results = _production_search(production_bm25_transform, registered_catalog, query)

    assert results[0] == "create_dataset_metric"
    assert "list_metrics" in results
    assert "create_dataset" not in results


def test_regex_does_not_use_name_coverage(
    crowded_catalog: list[Tool],
) -> None:
    """Regex search keeps pattern semantics; only BM25 expands query words."""
    server = MagicMock()
    _apply_tool_search_transform(
        server,
        {"strategy": "regex", "max_results": 5, "always_visible": []},
    )
    transform = server.add_transform.call_args[0][0]
    query = "generate.*chart"
    expected = asyncio.run(
        RegexSearchTransform(max_results=5)._search(crowded_catalog, query)
    )
    assert asyncio.run(transform._search(crowded_catalog, query)) == expected


@pytest.mark.parametrize(
    "query, unexpected",
    [
        ("create a dashboard from a dataset", "create_dataset"),
        ("list all the charts on a dashboard", "list_charts"),
    ],
)
def test_bm25_name_coverage_ignores_scattered_name_words(
    bm25_transform: BM25SearchTransform,
    query: str,
    unexpected: str,
) -> None:
    """Name words scattered across the query do not promote that tool."""
    catalog = [
        Tool.from_function(lambda: None, name=name, description="Report details. ")
        for name in [unexpected, "create_dashboard", "list_dashboards"]
    ] + [
        Tool.from_function(
            lambda: None, name=f"noise_{index}", description=f"{query} " * 20
        )
        for index in range(8)
    ]

    results = asyncio.run(bm25_transform._search(catalog, query))

    assert results[0].name != unexpected


def _read_only_can_access(permission: str, _view: str) -> bool:
    """Allow only read and get permissions for the read-only test caller."""
    return permission in {"can_read", "can_get"}


def test_bm25_exact_name_never_surfaces_unauthorized_registered_tools(
    production_bm25_transform: BM25SearchTransform,
    registered_catalog: list[Tool],
) -> None:
    """Exact-name searches only return tools the caller is authorized to see."""
    results, visible = _exact_name_search(
        production_bm25_transform,
        registered_catalog,
        # A read-only caller without data-model metadata access.
        can_access=_read_only_can_access,
        can_view_metadata=False,
    )
    denied: set[str] = {tool.name for tool in registered_catalog} - visible
    assert "generate_chart" in denied
    assert visible

    leaked: dict[str, list[str]] = {
        name: sorted(set(ranked) - visible)
        for name, ranked in results.items()
        if set(ranked) - visible
    }
    assert leaked == {}
    not_first: dict[str, list[str]] = {
        name: ranked[:1]
        for name, ranked in results.items()
        if name in visible and ranked[:1] != [name]
    }
    assert not_first == {}


def test_bm25_name_coverage_respects_visibility(
    production_bm25_transform: BM25SearchTransform,
    registered_catalog: list[Tool],
) -> None:
    """A hidden tool's full name inside a longer query is never returned."""
    results, visible = _exact_name_search(
        production_bm25_transform,
        registered_catalog,
        can_access=_read_only_can_access,
        can_view_metadata=False,
        query_for=lambda name: f"please {name.replace('_', ' ')} for me",
    )
    denied: set[str] = {tool.name for tool in registered_catalog} - visible
    assert "generate_chart" in denied

    assert "generate_chart" not in results["generate_chart"]
    leaked: dict[str, list[str]] = {
        name: sorted(set(ranked) & denied) for name, ranked in results.items()
    }
    assert {name: hidden for name, hidden in leaked.items() if hidden} == {}


@pytest.fixture
def regex_transform() -> RegexSearchTransform:
    """Build the production transform with the default search result budget."""
    server = MagicMock()
    _apply_tool_search_transform(
        server,
        {
            "strategy": "regex",
            "max_results": 5,
            "always_visible": ["health_check"],
        },
    )
    return server.add_transform.call_args[0][0]


@pytest.mark.parametrize("description_size", [1, 10000])
@pytest.mark.parametrize(
    "query, expected_count",
    [("generate_chart", 5), (" GENERATE_chart ", 5), ("generate  chart", 1)],
)
def test_regex_promotes_exact_name(
    regex_transform: RegexSearchTransform,
    crowded_catalog: list[Tool],
    description_size: int,
    query: str,
    expected_count: int,
) -> None:
    """Exact names survive sibling-description matches beyond the result limit."""
    exact = crowded_catalog[-1]
    exact.description = "Create charts with configurable visualization options. " * (
        description_size
    )
    baseline = asyncio.run(
        RegexSearchTransform(max_results=5)._search(crowded_catalog, "generate_chart")
    )
    assert exact not in baseline

    results = asyncio.run(regex_transform._search(crowded_catalog, query))

    assert results[0] is exact
    assert len(results) == expected_count
    assert len({tool.name for tool in results}) == expected_count


@pytest.mark.parametrize(
    "query", ["charts", "create charts", "generate", "no_match", "[", "generate.*chart"]
)
def test_regex_non_exact_ordering_unchanged(
    regex_transform: RegexSearchTransform,
    crowded_catalog: list[Tool],
    query: str,
) -> None:
    """Non-exact searches preserve upstream regex ordering and result count."""
    expected = asyncio.run(
        RegexSearchTransform(max_results=5)._search(crowded_catalog, query)
    )
    assert asyncio.run(regex_transform._search(crowded_catalog, query)) == expected


@pytest.mark.parametrize("exclusion", ["permission", "catalog", "pinned"])
def test_regex_exact_name_respects_visibility(
    regex_transform: RegexSearchTransform,
    crowded_catalog: list[Tool],
    exclusion: str,
) -> None:
    """Promotion cannot recover RBAC-denied, catalog-hidden, or pinned tools."""
    exact = crowded_catalog[-1]
    # Warm the same transform for a caller who could previously see this tool.
    assert asyncio.run(regex_transform._search(crowded_catalog, exact.name))[0] is exact
    catalog = crowded_catalog
    if exclusion == "catalog":
        catalog = crowded_catalog[:-1]
    elif exclusion == "pinned":
        regex_transform._always_visible.add(exact.name)
    else:
        setattr(exact.fn, CLASS_PERMISSION_ATTR, "Chart")
        setattr(exact.fn, METHOD_PERMISSION_ATTR, "write")

    app = Flask(__name__)
    app.config["MCP_RBAC_ENABLED"] = True
    with (
        app.app_context(),
        patch.object(
            regex_transform, "get_tool_catalog", AsyncMock(return_value=catalog)
        ),
        patch(
            "superset.mcp_service.auth.security_manager", new_callable=MagicMock
        ) as security_manager,
    ):
        g.user = SimpleNamespace(username="viewer")
        security_manager.can_access.return_value = False
        search_tool = regex_transform._make_search_tool()
        results = asyncio.run(search_tool.fn(query=exact.name, ctx=None))

    assert exact.name not in [tool["name"] for tool in results]
    assert len(results) == 5
    if exclusion == "permission":
        security_manager.can_access.assert_called_with("can_write", "Chart")


def test_regex_always_visible_tools_stay_pinned(
    regex_transform: RegexSearchTransform,
    crowded_catalog: list[Tool],
) -> None:
    """Pinned tools remain listed and do not consume the search result budget."""
    health = Tool.from_function(lambda: None, name="health_check")
    catalog = [health, *crowded_catalog]
    listed = asyncio.run(regex_transform.transform_tools(catalog))
    assert {tool.name for tool in listed} == {
        "health_check",
        "search_tools",
        "call_tool",
    }
    with patch.object(
        regex_transform, "get_tool_catalog", AsyncMock(return_value=catalog)
    ):
        results = asyncio.run(
            regex_transform._make_search_tool().fn(query="generate_chart", ctx=None)
        )
    assert results[0]["name"] == "generate_chart"
    assert len(results) == 5
    assert "health_check" not in [tool["name"] for tool in results]


@pytest.mark.parametrize("max_results", [1, 3, 5, 20])
def test_regex_exact_name_is_not_duplicated(
    regex_transform: RegexSearchTransform,
    crowded_catalog: list[Tool],
    max_results: int,
) -> None:
    """Promotion deduplicates an upstream exact match and respects the limit."""
    exact = crowded_catalog[-1]
    catalog = [exact, *crowded_catalog[:-1]]
    regex_transform._max_results = max_results
    baseline = asyncio.run(
        RegexSearchTransform(max_results=max_results)._search(catalog, exact.name)
    )
    assert baseline[0] is exact

    results = asyncio.run(regex_transform._search(catalog, exact.name))

    assert results == baseline
    assert len(results) == min(max_results, len(catalog))
    assert len({tool.name for tool in results}) == len(results)

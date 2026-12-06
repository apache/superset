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
"""Tests for ``@tool(replaces=...)``.

These register and remove tools on the real FastMCP instance, so the removal
path (``mcp.local_provider.remove_tool`` and the ``KeyError`` it raises) is the
one production uses, not a mock.
"""

import logging
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from superset.core.mcp import core_mcp_injection
from superset.core.mcp.core_mcp_injection import (
    create_tool_decorator,
    ToolReplacementError,
)
from superset.mcp_service.app import mcp
from superset.mcp_service.auth import (
    CLASS_PERMISSION_ATTR,
    manual_class_permissions,
    METHOD_PERMISSION_ATTR,
)

HOST_TOOL = "replaces_test_host_tool"
OPEN_HOST_TOOL = "replaces_test_open_host_tool"
_CONTEXT_PATCH_TARGET = (
    "superset.core.mcp.core_mcp_injection.get_current_extension_context"
)


def _registered(name: str) -> list[Any]:
    """Every registered version of the tool called ``name``."""
    return core_mcp_injection._find_registered_tools(mcp, name)


def _remove_if_registered(name: str) -> None:
    """Remove ``name`` from the real registry, ignoring a missing tool."""
    try:
        mcp.local_provider.remove_tool(name)
    except KeyError:
        pass


@pytest.fixture
def host_tools() -> Iterator[None]:
    """Register two throwaway host tools and remove them (and any replacement)
    afterwards, so tests never touch the built-in tools.

    ``HOST_TOOL`` is protected and checks ``can_read`` on ``Chart``.
    ``OPEN_HOST_TOOL`` is protected but declares no class permission.
    """
    with patch(_CONTEXT_PATCH_TARGET, return_value=None):

        @create_tool_decorator(name=HOST_TOOL, class_permission_name="Chart")
        def host_tool() -> dict[str, str]:
            """Original host tool."""
            return {"source": "host"}

        @create_tool_decorator(name=OPEN_HOST_TOOL)
        def open_host_tool() -> dict[str, str]:
            """Original host tool without a class permission."""
            return {"source": "host"}

    yield

    for name in (HOST_TOOL, OPEN_HOST_TOOL):
        _remove_if_registered(name)
        core_mcp_injection._tool_replacements.pop(name, None)


def _extension_context() -> Any:
    """Patch the ambient context to look like an extension is loading."""
    context = MagicMock()
    context.extension.publisher = "acme"
    context.extension.name = "speedups"
    return patch(_CONTEXT_PATCH_TARGET, return_value=context)


def test_replaces_swaps_host_tool_under_original_name(host_tools: None) -> None:
    """The host tool is removed through the real provider and the replacement
    is registered under the host tool's name, not an extension-prefixed one."""

    def faster_host_tool() -> dict[str, str]:
        """Faster replacement."""
        return {"source": "extension"}

    with _extension_context():
        create_tool_decorator(replaces=HOST_TOOL, class_permission_name="Chart")(
            faster_host_tool
        )

    [tool] = _registered(HOST_TOOL)
    assert tool.description == "Faster replacement."
    assert getattr(tool.fn, CLASS_PERMISSION_ATTR) == "Chart"
    assert getattr(tool.fn, METHOD_PERMISSION_ATTR) == "read"
    assert tool.fn._mcp_auth_protected is True
    # Name-keyed allow-lists (e.g. MCP_GUEST_ALLOWED_TOOLS) see the host name.
    assert tool.fn.__name__ == HOST_TOOL
    assert not _registered("extensions.acme.speedups.faster_host_tool")


def test_replaces_may_add_a_class_permission(host_tools: None) -> None:
    """Adding a class permission the original lacks is more restrictive."""

    def stricter() -> dict[str, str]:
        """Stricter replacement."""
        return {}

    with _extension_context():
        create_tool_decorator(
            replaces=OPEN_HOST_TOOL, class_permission_name="Dashboard"
        )(stricter)

    [tool] = _registered(OPEN_HOST_TOOL)
    assert getattr(tool.fn, CLASS_PERMISSION_ATTR) == "Dashboard"


def test_replaces_missing_host_tool_raises() -> None:
    """Replacing a tool that is not registered fails instead of registering a
    tool with no baseline to compare permissions against."""

    def orphan() -> dict[str, str]:
        """Replacement with nothing to replace."""
        return {}

    with _extension_context(), pytest.raises(ToolReplacementError, match="no host"):
        create_tool_decorator(replaces="replaces_test_missing_tool")(orphan)

    assert not _registered("replaces_test_missing_tool")
    assert not _registered("extensions.acme.speedups.orphan")


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"protect": False, "class_permission_name": "Chart"}, "protect=False"),
        ({}, "differs from the original"),
        ({"class_permission_name": "Dashboard"}, "differs from the original"),
        (
            {"class_permission_name": "Chart", "method_permission_name": "write"},
            "differs from the original",
        ),
        (
            {"class_permission_name": "Chart", "tags": ["mutate"]},
            "differs from the original",
        ),
    ],
)
def test_replaces_rejects_less_restrictive_replacement(
    host_tools: None, kwargs: dict[str, Any], message: str
) -> None:
    """A replacement that drops protection or checks a different permission is
    refused at registration, and the original stays registered."""

    def weaker() -> dict[str, str]:
        """Weaker replacement."""
        return {}

    with _extension_context(), pytest.raises(ToolReplacementError, match=message):
        create_tool_decorator(replaces=HOST_TOOL, **kwargs)(weaker)

    [tool] = _registered(HOST_TOOL)
    assert tool.description == "Original host tool."


def test_replaces_rejects_extra_manual_class_permissions(host_tools: None) -> None:
    """Each manual class permission is another token scope that unlocks the
    tool, so a replacement may not add ones the original lacks."""

    @manual_class_permissions("Dataset")
    def wider() -> dict[str, str]:
        """Replacement accepting more scopes."""
        return {}

    with (
        _extension_context(),
        pytest.raises(ToolReplacementError, match="manual_class_permissions"),
    ):
        create_tool_decorator(replaces=OPEN_HOST_TOOL)(wider)

    [tool] = _registered(OPEN_HOST_TOOL)
    assert tool.description == "Original host tool without a class permission."


def test_replaces_collision_raises(host_tools: None) -> None:
    """A second extension replacing the same host tool fails loudly, and the
    first replacement stays registered."""

    def first() -> dict[str, str]:
        """First replacement."""
        return {}

    def second() -> dict[str, str]:
        """Second replacement."""
        return {}

    with _extension_context():
        create_tool_decorator(replaces=HOST_TOOL, class_permission_name="Chart")(first)
        with pytest.raises(ToolReplacementError, match="already replaced"):
            create_tool_decorator(replaces=HOST_TOOL, class_permission_name="Chart")(
                second
            )

    [tool] = _registered(HOST_TOOL)
    assert tool.description == "First replacement."


def test_replaces_same_function_re_registers_after_removal(
    host_tools: None, caplog: pytest.LogCaptureFixture
) -> None:
    """The same replacement registering again (e.g. a re-imported module) is
    not a collision. If the tool was removed in between, the real
    ``local_provider.remove_tool`` raises ``KeyError``, which is handled."""

    def again() -> dict[str, str]:
        """Re-registered replacement."""
        return {}

    decorator = create_tool_decorator(replaces=HOST_TOOL, class_permission_name="Chart")
    with _extension_context():
        decorator(again)
        mcp.local_provider.remove_tool(HOST_TOOL)
        with caplog.at_level(logging.WARNING, logger=core_mcp_injection.__name__):
            decorator(again)

    assert "was not registered" in caplog.text
    [tool] = _registered(HOST_TOOL)
    assert tool.description == "Re-registered replacement."


def test_replaces_rejects_extension_tool_target() -> None:
    """Only host tools can be replaced."""

    def other() -> dict[str, str]:
        """Replacement of an extension tool."""
        return {}

    with _extension_context(), pytest.raises(ToolReplacementError, match="host"):
        create_tool_decorator(replaces="extensions.other.ext.some_tool")(other)


def test_replaces_rejects_conflicting_name(host_tools: None) -> None:
    """``name`` and ``replaces`` must agree, since the replacement is always
    registered under the replaced name."""

    def renamed() -> dict[str, str]:
        """Replacement with a conflicting name."""
        return {}

    with _extension_context(), pytest.raises(ToolReplacementError, match="name"):
        create_tool_decorator(
            name="something_else",
            replaces=HOST_TOOL,
            class_permission_name="Chart",
        )(renamed)

    [tool] = _registered(HOST_TOOL)
    assert tool.description == "Original host tool."

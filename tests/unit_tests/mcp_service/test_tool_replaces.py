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
from fastmcp import Client

from superset.core.mcp import core_mcp_injection
from superset.core.mcp.core_mcp_injection import (
    create_tool_decorator,
    get_replaced_tools,
    ToolReplacementError,
)
from superset.mcp_service.app import mcp
from superset.mcp_service.auth import (
    CLASS_PERMISSION_ATTR,
    manual_class_permissions,
    MCPPermissionDeniedError,
    METHOD_PERMISSION_ATTR,
)
from superset.mcp_service.privacy import (
    requires_data_model_metadata_access,
    tool_requires_data_model_metadata_access,
)
from superset.mcp_service.system.system_utils import INSTANCE_INFO_METRIC_CALCULATORS
from superset.utils import json

HOST_TOOL = "replaces_test_host_tool"
OPEN_HOST_TOOL = "replaces_test_open_host_tool"
METADATA_HOST_TOOL = "replaces_test_metadata_host_tool"
UNPROTECTED_HOST_TOOL = "replaces_test_unprotected_host_tool"
# Every InstanceInfo section except the replaced tools, with empty values.
_OTHER_INSTANCE_INFO_METRICS: dict[str, dict[str, Any]] = {
    "instance_summary": {
        "total_dashboards": 0,
        "total_charts": 0,
        "total_datasets": 0,
        "total_databases": 0,
        "total_users": 0,
        "total_roles": 0,
        "total_tags": 0,
        "avg_charts_per_dashboard": 0.0,
    },
    "recent_activity": {
        "dashboards_created_last_30_days": 0,
        "charts_created_last_30_days": 0,
        "datasets_created_last_30_days": 0,
        "dashboards_modified_last_7_days": 0,
        "charts_modified_last_7_days": 0,
        "datasets_modified_last_7_days": 0,
    },
    "dashboard_breakdown": {
        "published": 0,
        "unpublished": 0,
        "certified": 0,
        "with_charts": 0,
        "without_charts": 0,
    },
    "database_breakdown": {"by_type": {}},
    "popular_content": {},
    "feature_availability": {},
}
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
    ``METADATA_HOST_TOOL`` checks ``can_read`` on ``Dataset`` and requires
    data-model metadata access.
    ``UNPROTECTED_HOST_TOOL`` is registered with ``protect=False``.
    Each function's ``__name__`` differs from its registered tool name.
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

        @create_tool_decorator(name=METADATA_HOST_TOOL, class_permission_name="Dataset")
        @requires_data_model_metadata_access
        def metadata_host_tool() -> dict[str, str]:
            """Original host tool gated on data-model metadata access."""
            return {"source": "host"}

        @create_tool_decorator(name=UNPROTECTED_HOST_TOOL, protect=False)
        def unprotected_host_tool() -> dict[str, str]:
            """Original host tool registered without protection."""
            return {"source": "host"}

    yield

    for name in (HOST_TOOL, OPEN_HOST_TOOL, METADATA_HOST_TOOL, UNPROTECTED_HOST_TOOL):
        _remove_if_registered(name)
        core_mcp_injection._tool_replacements.pop(name, None)


def _extension_context(name: str = "speedups") -> Any:
    """Patch the ambient context to look like extension ``acme.<name>`` is loading."""
    context = MagicMock()
    context.extension.publisher = "acme"
    context.extension.name = name
    context.extension.id = f"acme.{name}"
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
    # Name-keyed allow-lists (e.g. MCP_GUEST_ALLOWED_TOOLS) see the host
    # function's name.
    assert tool.fn.__name__ == "host_tool"
    assert not _registered("extensions.acme.speedups.faster_host_tool")


def test_replaces_copies_host_function_name(host_tools: None) -> None:
    """The guest allow-list (``MCP_GUEST_ALLOWED_TOOLS``) is keyed on the
    function ``__name__``, which can differ from the registered tool name, so
    the replacement takes the host function's name, not ``replaces``."""

    def faster_open_host_tool() -> dict[str, str]:
        """Faster replacement."""
        return {}

    with _extension_context():
        create_tool_decorator(replaces=OPEN_HOST_TOOL)(faster_open_host_tool)

    [tool] = _registered(OPEN_HOST_TOOL)
    assert tool.fn.__name__ == "open_host_tool"
    assert tool.fn.__name__ != OPEN_HOST_TOOL


def test_replaces_rejects_adding_a_class_permission(host_tools: None) -> None:
    """A class permission also adds its ``superset:<resource>:<action>`` token
    scope as a grant, so adding one to a host tool that has none would let a
    token scoped only to that resource call the replacement."""

    def scoped() -> dict[str, str]:
        """Replacement adding a class permission."""
        return {}

    with (
        _extension_context(),
        pytest.raises(ToolReplacementError, match="differs from the original"),
    ):
        create_tool_decorator(
            replaces=OPEN_HOST_TOOL, class_permission_name="Dashboard"
        )(scoped)

    [tool] = _registered(OPEN_HOST_TOOL)
    assert tool.description == "Original host tool without a class permission."
    assert getattr(tool.fn, CLASS_PERMISSION_ATTR, None) is None


def test_replaces_rejects_dropping_metadata_access(host_tools: None) -> None:
    """A replacement of a tool gated on data-model metadata access must keep
    the gate, or it is listed to users the host tool was hidden from."""

    def ungated() -> dict[str, str]:
        """Replacement without the metadata gate."""
        return {}

    with (
        _extension_context(),
        pytest.raises(ToolReplacementError, match="data-model metadata"),
    ):
        create_tool_decorator(
            replaces=METADATA_HOST_TOOL, class_permission_name="Dataset"
        )(ungated)

    [tool] = _registered(METADATA_HOST_TOOL)
    assert tool.description == "Original host tool gated on data-model metadata access."


def test_replaces_keeps_metadata_access(host_tools: None) -> None:
    """A replacement that keeps the metadata gate is accepted."""

    @requires_data_model_metadata_access
    def gated() -> dict[str, str]:
        """Gated replacement."""
        return {}

    with _extension_context():
        create_tool_decorator(
            replaces=METADATA_HOST_TOOL, class_permission_name="Dataset"
        )(gated)

    [tool] = _registered(METADATA_HOST_TOOL)
    assert tool.description == "Gated replacement."
    assert tool_requires_data_model_metadata_access(tool.fn)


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


def test_replaces_reads_permissions_from_a_stacked_tool_decorator(
    host_tools: None,
) -> None:
    """Call-time auth reads the class permission stored on the function, so a
    replacement stacked on ``@tool(name=..., class_permission_name=...)`` is
    compared with that permission, not only the ``replaces`` decorator's own
    arguments. Adding ``Dashboard`` to a host tool with no class permission is
    refused."""
    stacked_name = "replaces_test_stacked_tool"

    def scoped() -> dict[str, str]:
        """Replacement whose class permission comes from a stacked decorator."""
        return {}

    try:
        with _extension_context():
            inner = create_tool_decorator(
                name=stacked_name, class_permission_name="Dashboard"
            )(scoped)
            assert getattr(inner, CLASS_PERMISSION_ATTR) == "Dashboard"
            with pytest.raises(ToolReplacementError, match="differs from the original"):
                create_tool_decorator(replaces=OPEN_HOST_TOOL)(inner)
    finally:
        _remove_if_registered(f"extensions.acme.speedups.{stacked_name}")

    [tool] = _registered(OPEN_HOST_TOOL)
    assert tool.description == "Original host tool without a class permission."
    assert getattr(tool.fn, CLASS_PERMISSION_ATTR, None) is None


def test_replaces_requires_protect(host_tools: None) -> None:
    """Every replacement must be protected, even when the host tool is not:
    ``ALLOWED_UNPROTECTED`` is keyed on the tool name, so an unprotected
    replacement of an allow-listed tool would run outside ``mcp_auth_hook``
    and pass the startup check."""

    def unprotected() -> dict[str, str]:
        """Unprotected replacement."""
        return {}

    with (
        _extension_context(),
        pytest.raises(ToolReplacementError, match="protect=True"),
    ):
        create_tool_decorator(replaces=UNPROTECTED_HOST_TOOL, protect=False)(
            unprotected
        )

    [tool] = _registered(UNPROTECTED_HOST_TOOL)
    assert tool.description == "Original host tool registered without protection."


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


def test_replaces_collision_between_closures_raises(host_tools: None) -> None:
    """Closures from one factory share ``__module__`` and ``__qualname__``, so
    a second one is still a different function and a collision, not a
    re-registration."""

    def make_replacement(label: str) -> Any:
        def replacement() -> dict[str, str]:
            return {"source": label}

        replacement.__doc__ = f"{label} replacement."
        return replacement

    first, second = make_replacement("First"), make_replacement("Second")
    assert first.__qualname__ == second.__qualname__

    with _extension_context():
        create_tool_decorator(replaces=HOST_TOOL, class_permission_name="Chart")(first)
        with pytest.raises(ToolReplacementError, match="already replaced"):
            create_tool_decorator(replaces=HOST_TOOL, class_permission_name="Chart")(
                second
            )

    [tool] = _registered(HOST_TOOL)
    assert tool.description == "First replacement."


def test_replaces_rejects_function_already_replacing_another_tool(
    host_tools: None,
) -> None:
    """Call-time auth reads ``__name__`` and the permission attributes off the
    function, so one function replacing a second tool would rewrite the first
    replacement's settings. The second registration is refused and the first
    replacement keeps its name and permissions."""

    def shared() -> dict[str, str]:
        """Shared replacement."""
        return {}

    with _extension_context():
        create_tool_decorator(replaces=OPEN_HOST_TOOL)(shared)
        with pytest.raises(ToolReplacementError, match="already replaces"):
            create_tool_decorator(replaces=HOST_TOOL, class_permission_name="Chart")(
                shared
            )

    assert shared.__name__ == "open_host_tool"
    assert getattr(shared, CLASS_PERMISSION_ATTR, None) is None
    [open_tool] = _registered(OPEN_HOST_TOOL)
    assert open_tool.description == "Shared replacement."
    [host_tool] = _registered(HOST_TOOL)
    assert host_tool.description == "Original host tool."


def test_stacked_replaces_raises(host_tools: None) -> None:
    """Stacking a second ``replaces`` passes it the auth wrapper the first one
    returned, not the original function. It is refused all the same, and the
    first replacement is left as it was."""

    def shared() -> dict[str, str]:
        """Shared replacement."""
        return {}

    with (
        _extension_context(),
        pytest.raises(ToolReplacementError, match="already replaces"),
    ):
        create_tool_decorator(replaces=UNPROTECTED_HOST_TOOL)(
            create_tool_decorator(replaces=OPEN_HOST_TOOL)(shared)
        )

    assert shared.__name__ == "open_host_tool"
    [open_tool] = _registered(OPEN_HOST_TOOL)
    assert open_tool.description == "Shared replacement."
    [other_tool] = _registered(UNPROTECTED_HOST_TOOL)
    assert other_tool.description == (
        "Original host tool registered without protection."
    )


def test_replacement_wrapper_cannot_be_registered_as_another_tool(
    host_tools: None,
) -> None:
    """The auth wrapper a replacement returns is refused as an ordinary tool,
    like the function it wraps."""
    own_name = "replaces_test_wrapper"

    def faster() -> dict[str, str]:
        """Faster replacement."""
        return {}

    try:
        with _extension_context():
            wrapper = create_tool_decorator(
                replaces=HOST_TOOL, class_permission_name="Chart"
            )(faster)
            assert wrapper is not faster
            with pytest.raises(ToolReplacementError, match="already replaces"):
                create_tool_decorator(name=own_name)(wrapper)
        assert not _registered(f"extensions.acme.speedups.{own_name}")
    finally:
        _remove_if_registered(f"extensions.acme.speedups.{own_name}")


def test_get_replaced_tools_lists_only_served_replacements(host_tools: None) -> None:
    """Each replaced tool maps to its extension; one removed afterwards (e.g.
    by ``MCP_DISABLED_TOOLS``) is left out."""

    def first() -> dict[str, str]:
        """First replacement."""
        return {}

    def second() -> dict[str, str]:
        """Second replacement."""
        return {}

    assert get_replaced_tools() == {}

    with _extension_context():
        create_tool_decorator(replaces=OPEN_HOST_TOOL)(first)
    with _extension_context("shortcuts"):
        create_tool_decorator(replaces=HOST_TOOL, class_permission_name="Chart")(second)

    assert get_replaced_tools() == {
        HOST_TOOL: "acme.shortcuts",
        OPEN_HOST_TOOL: "acme.speedups",
    }

    mcp.local_provider.remove_tool(OPEN_HOST_TOOL)
    assert get_replaced_tools() == {HOST_TOOL: "acme.shortcuts"}


@pytest.mark.parametrize(
    ("can_read_extensions", "expected"),
    [
        (True, [{"name": HOST_TOOL, "extension_id": "acme.speedups"}]),
        (False, None),
    ],
)
@pytest.mark.asyncio
async def test_get_instance_info_lists_replaced_tools(
    host_tools: None, can_read_extensions: bool, expected: list[dict[str, str]] | None
) -> None:
    """``get_instance_info`` and ``instance://metadata`` name the replaced
    tools, but only for users who can read the Extensions page."""

    def faster() -> dict[str, str]:
        """Faster replacement."""
        return {}

    with _extension_context():
        create_tool_decorator(replaces=HOST_TOOL, class_permission_name="Chart")(faster)

    def can_access(permission: str, view: str) -> bool:
        return can_read_extensions or (permission, view) != ("can_read", "Extensions")

    calculators = {
        name: MagicMock(return_value=value)
        for name, value in _OTHER_INSTANCE_INFO_METRICS.items()
    }
    core = "superset.mcp_service.mcp_core.InstanceInfoCore"
    user = MagicMock(id=1, username="viewer")
    with (
        patch("superset.mcp_service.auth.get_user_from_request", return_value=user),
        patch(f"{core}._calculate_basic_counts", return_value={}),
        patch(f"{core}._calculate_time_based_metrics", return_value={}),
        patch.dict(INSTANCE_INFO_METRIC_CALCULATORS, calculators),
        patch(
            "superset.security_manager",
            MagicMock(can_access=MagicMock(wraps=can_access)),
        ),
        patch(
            "superset.mcp_service.system.tool.get_instance_info"
            ".user_can_view_data_model_metadata",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.privacy.user_can_view_data_model_metadata",
            return_value=False,
        ),
        patch(
            "superset.mcp_service.system.tool.get_instance_info.serialize_user_object",
            return_value=None,
        ),
    ):
        async with Client(mcp) as client:
            result = await client.call_tool("get_instance_info", {"request": {}})
            [resource] = await client.read_resource("instance://metadata")

    assert result.structured_content["replaced_tools"] == expected
    assert json.loads(resource.text)["replaced_tools"] == expected


def test_replacement_function_cannot_be_registered_again_as_another_tool(
    host_tools: None,
) -> None:
    """An ordinary registration of a function that already replaces a host
    tool would overwrite the permission attributes call-time auth reads, so
    the replaced tool would check the second registration's gate. It is
    refused, and the replacement keeps the gate validated at registration."""
    own_name = "replaces_test_also_mine"

    def faster() -> dict[str, str]:
        """Faster replacement."""
        return {}

    try:
        with _extension_context():
            create_tool_decorator(replaces=HOST_TOOL, class_permission_name="Chart")(
                faster
            )
            with pytest.raises(ToolReplacementError, match="already replaces"):
                create_tool_decorator(name=own_name, class_permission_name="Dashboard")(
                    faster
                )
    finally:
        _remove_if_registered(f"extensions.acme.speedups.{own_name}")

    assert getattr(faster, CLASS_PERMISSION_ATTR) == "Chart"
    assert not _registered(f"extensions.acme.speedups.{own_name}")
    [tool] = _registered(HOST_TOOL)
    assert tool.description == "Faster replacement."


def test_registered_tool_function_cannot_replace_a_host_tool(
    host_tools: None,
) -> None:
    """Replacing renames the function to the host function's ``__name__``,
    which name-keyed allow-lists read, so a function already registered as an
    extension's own tool would be treated as the host tool there. Using it for
    ``replaces=`` is refused, even when its permissions match."""
    own_name = "replaces_test_own_tool"

    def own() -> dict[str, str]:
        """Extension's own tool."""
        return {}

    try:
        with _extension_context():
            registered = create_tool_decorator(
                name=own_name, class_permission_name="Chart"
            )(own)
            for candidate in (own, registered):
                with pytest.raises(ToolReplacementError, match="already registered"):
                    create_tool_decorator(
                        replaces=HOST_TOOL, class_permission_name="Chart"
                    )(candidate)
    finally:
        _remove_if_registered(f"extensions.acme.speedups.{own_name}")

    assert own.__name__ == "own"
    [tool] = _registered(HOST_TOOL)
    assert tool.description == "Original host tool."


def test_replaces_logs_warning_with_extension_id(
    host_tools: None, caplog: pytest.LogCaptureFixture
) -> None:
    """The swap is logged at WARNING and names the extension that made it."""

    def faster() -> dict[str, str]:
        """Faster replacement."""
        return {}

    with (
        _extension_context(),
        caplog.at_level(logging.WARNING, logger=core_mcp_injection.__name__),
    ):
        create_tool_decorator(replaces=HOST_TOOL, class_permission_name="Chart")(faster)

    [record] = [r for r in caplog.records if "Replaced MCP tool" in r.getMessage()]
    assert record.levelno == logging.WARNING
    assert HOST_TOOL in record.getMessage()
    assert "acme.speedups" in record.getMessage()


@pytest.mark.asyncio
async def test_replaced_tool_denied_without_permission(
    host_tools: None, app: Any
) -> None:
    """Calling a replaced tool through ``mcp_auth_hook`` as a user without the
    host tool's permission is denied before the replacement runs."""
    from flask import g

    calls: list[str] = []

    def faster() -> dict[str, str]:
        """Faster replacement."""
        calls.append("ran")
        return {"source": "extension"}

    with _extension_context():
        create_tool_decorator(replaces=HOST_TOOL, class_permission_name="Chart")(faster)
    [tool] = _registered(HOST_TOOL)

    user = MagicMock(username="viewer")

    def setup_user() -> Any:
        g.user = user
        return user

    security_manager = MagicMock()
    security_manager.can_access.return_value = False
    rbac_enabled = app.config.get("MCP_RBAC_ENABLED")
    app.config["MCP_RBAC_ENABLED"] = True
    try:
        with (
            app.app_context(),
            patch(
                "superset.mcp_service.auth._setup_user_context",
                side_effect=setup_user,
            ),
            patch("superset.mcp_service.auth.security_manager", security_manager),
            pytest.raises(MCPPermissionDeniedError),
        ):
            await tool.fn()
    finally:
        if rbac_enabled is None:
            app.config.pop("MCP_RBAC_ENABLED", None)
        else:
            app.config["MCP_RBAC_ENABLED"] = rbac_enabled

    security_manager.can_access.assert_called_with("can_read", "Chart")
    assert calls == []


def test_replaces_same_function_re_registers(host_tools: None) -> None:
    """The same replacement registering again while it is registered is not a
    collision; it is swapped in again."""

    def again() -> dict[str, str]:
        """Re-registered replacement."""
        return {}

    decorator = create_tool_decorator(replaces=HOST_TOOL, class_permission_name="Chart")
    with _extension_context():
        decorator(again)
        decorator(again)

    [tool] = _registered(HOST_TOOL)
    assert tool.description == "Re-registered replacement."


def test_replaces_same_function_stays_removed_after_removal(
    host_tools: None, caplog: pytest.LogCaptureFixture
) -> None:
    """If the tool was removed after it was replaced (e.g. by
    ``MCP_DISABLED_TOOLS`` or a config guard), decorating the same replacement
    again handles the real ``KeyError`` and does not serve the tool again."""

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
    assert not _registered(HOST_TOOL)


def test_replaces_rejects_extension_tool_target() -> None:
    """Only host tools can be replaced."""

    def other() -> dict[str, str]:
        """Replacement of an extension tool."""
        return {}

    with _extension_context(), pytest.raises(ToolReplacementError, match="can only"):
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

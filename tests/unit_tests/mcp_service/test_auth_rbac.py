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

"""Tests for MCP RBAC permission checking (auth.py)."""

from unittest.mock import MagicMock, patch

import pytest
from flask import g

from superset.mcp_service.auth import (
    _required_resource_scope,
    check_tool_permission,
    CLASS_PERMISSION_ATTR,
    is_tool_visible_to_current_user,
    MCPPermissionDeniedError,
    METHOD_PERMISSION_ATTR,
    PERMISSION_PREFIX,
    RESOURCE_SCOPE_NAME,
)


@pytest.fixture(autouse=True)
def enable_mcp_rbac(app):
    """Re-enable RBAC for dedicated RBAC tests.

    The shared conftest disables RBAC for integration tests. This fixture
    overrides that so we can test the actual permission checking logic.
    """
    app.config["MCP_RBAC_ENABLED"] = True
    yield
    app.config.pop("MCP_RBAC_ENABLED", None)


class _ToolFunc:
    """Minimal callable stand-in for a tool function in tests.

    Unlike MagicMock, this does NOT auto-create attributes on access,
    so ``getattr(func, ATTR, None)`` properly returns None when the
    attribute hasn't been set.
    """

    def __init__(self, name: str = "test_tool"):
        self.__name__ = name

    def __call__(self, *args, **kwargs):
        pass


def _make_tool_func(
    class_perm: str | None = None,
    method_perm: str | None = None,
) -> _ToolFunc:
    """Create a tool function stub with optional permission attributes."""
    func = _ToolFunc()
    if class_perm is not None:
        setattr(func, CLASS_PERMISSION_ATTR, class_perm)
    if method_perm is not None:
        setattr(func, METHOD_PERMISSION_ATTR, method_perm)
    return func


# -- MCPPermissionDeniedError --


def test_permission_denied_error_message_basic() -> None:
    err = MCPPermissionDeniedError(
        permission_name="can_read",
        view_name="Chart",
    )
    assert "can_read" in str(err)
    assert "Chart" in str(err)
    assert err.permission_name == "can_read"
    assert err.view_name == "Chart"


def test_permission_denied_error_message_with_user_and_tool() -> None:
    err = MCPPermissionDeniedError(
        permission_name="can_write",
        view_name="Dashboard",
        user="alice",
        tool_name="generate_dashboard",
    )
    assert "alice" in str(err)
    assert "generate_dashboard" in str(err)
    assert "Dashboard" in str(err)


# -- check_tool_permission --


def test_check_tool_permission_no_class_permission_allows(app_context) -> None:
    """Tools without class_permission_name should be allowed by default."""
    g.user = MagicMock(username="admin")
    func = _make_tool_func()  # no class_permission_name
    assert check_tool_permission(func) is True


def test_scoped_token_constrains_permissionless_tool(app_context) -> None:
    """Resource-only scopes do not grant permission-less tools."""
    g.user = MagicMock(username="admin")
    func = _make_tool_func()

    with _patch_token_scopes(["superset:dashboard:read"]):
        assert check_tool_permission(func) is False
    with _patch_token_scopes(["superset:read"]):
        assert check_tool_permission(func) is True


def test_check_tool_permission_no_user_denies(app_context) -> None:
    """If no g.user, permission check should deny."""
    g.user = None
    func = _make_tool_func(class_perm="Chart")
    assert check_tool_permission(func) is False


def test_check_tool_permission_granted(app_context) -> None:
    """When security_manager.can_access returns True, permission is granted."""
    g.user = MagicMock(username="admin")
    func = _make_tool_func(class_perm="Chart", method_perm="read")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with patch("superset.mcp_service.auth.security_manager", mock_sm):
        result = check_tool_permission(func)

    assert result is True
    mock_sm.can_access.assert_called_once_with("can_read", "Chart")


def test_check_tool_permission_denied(app_context) -> None:
    """When security_manager.can_access returns False, permission is denied."""
    g.user = MagicMock(username="viewer")
    func = _make_tool_func(class_perm="Dashboard", method_perm="write")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=False)
    with patch("superset.mcp_service.auth.security_manager", mock_sm):
        result = check_tool_permission(func)

    assert result is False
    mock_sm.can_access.assert_called_once_with("can_write", "Dashboard")


def test_check_tool_permission_default_method_is_read(app_context) -> None:
    """When no method_permission_name is set, defaults to 'read'."""
    g.user = MagicMock(username="admin")
    func = _make_tool_func(class_perm="Dataset")
    # No method_perm set - should default to "read"

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with patch("superset.mcp_service.auth.security_manager", mock_sm):
        result = check_tool_permission(func)

    assert result is True
    mock_sm.can_access.assert_called_once_with("can_read", "Dataset")


def test_check_tool_permission_disabled_via_config(app_context, app) -> None:
    """When MCP_RBAC_ENABLED is False, permission checks are skipped."""
    g.user = MagicMock(username="viewer")
    func = _make_tool_func(class_perm="Chart", method_perm="read")

    app.config["MCP_RBAC_ENABLED"] = False
    try:
        assert check_tool_permission(func) is True
    finally:
        app.config["MCP_RBAC_ENABLED"] = True


def test_disabled_rbac_still_enforces_token_scopes(app_context, app) -> None:
    """Disabling user RBAC does not disable credential restrictions."""
    func = _make_tool_func(class_perm="Chart", method_perm="write")
    app.config["MCP_RBAC_ENABLED"] = False
    try:
        with _patch_token_scopes(["superset:dashboard:read"]):
            assert check_tool_permission(func) is False
        with _patch_token_scopes(["superset:chart:write"]):
            assert check_tool_permission(func) is True
    finally:
        app.config["MCP_RBAC_ENABLED"] = True


# -- Permission constants --


def test_permission_prefix() -> None:
    assert PERMISSION_PREFIX == "can_"


def test_class_permission_attr() -> None:
    assert CLASS_PERMISSION_ATTR == "_class_permission_name"


def test_method_permission_attr() -> None:
    assert METHOD_PERMISSION_ATTR == "_method_permission_name"


# -- create_tool_decorator permission metadata --


def test_permission_attrs_read_tag() -> None:
    """Tags with class_permission_name set method_permission to read."""
    func = _make_tool_func(class_perm="Chart", method_perm="read")
    assert getattr(func, CLASS_PERMISSION_ATTR) == "Chart"
    assert getattr(func, METHOD_PERMISSION_ATTR) == "read"


def test_permission_attrs_write_tag() -> None:
    """mutate tag convention → method_permission = 'write'."""
    func = _make_tool_func(class_perm="Chart", method_perm="write")
    assert getattr(func, CLASS_PERMISSION_ATTR) == "Chart"
    assert getattr(func, METHOD_PERMISSION_ATTR) == "write"


def test_permission_attrs_custom_method() -> None:
    """Explicit method_permission_name overrides tag-based default."""
    func = _make_tool_func(class_perm="SQLLab", method_perm="execute_sql")
    assert getattr(func, CLASS_PERMISSION_ATTR) == "SQLLab"
    assert getattr(func, METHOD_PERMISSION_ATTR) == "execute_sql"


def test_no_class_permission_means_no_attrs() -> None:
    """Without class_permission_name, no permission attrs are set."""
    func = _make_tool_func()
    assert not hasattr(func, CLASS_PERMISSION_ATTR)
    assert not hasattr(func, METHOD_PERMISSION_ATTR)


# -- Fixture --


@pytest.fixture
def app_context(app):
    """Provide Flask app context for tests needing g.user."""
    with app.app_context():
        yield


# -- is_tool_visible_to_current_user --


def _make_mock_tool(
    class_perm: str | None = None,
    method_perm: str | None = None,
    fn: object | None = None,
) -> MagicMock:
    """Create a mock FastMCP Tool object for visibility tests."""
    tool = MagicMock()
    if fn is not None:
        tool.fn = fn
    elif class_perm is not None:
        func = _make_tool_func(class_perm, method_perm)
        tool.fn = func
    else:
        tool.fn = None
    return tool


def _patch_token_scopes(scopes):
    """Patch the JWT access-token lookup used by ``_get_token_scopes``.

    ``scopes=None`` simulates no JWT context / no token; a list simulates a
    token that advertises those scopes; an empty list simulates a token with
    no scopes (treated as scope-less -> RBAC-only).
    """
    if scopes is None:
        token = None
    else:
        token = MagicMock()
        token.scopes = scopes
    return patch(
        "fastmcp.server.dependencies.get_access_token",
        return_value=token,
    )


def test_visibility_returns_true_when_rbac_disabled(app_context, app) -> None:
    """is_tool_visible_to_current_user returns True when RBAC is disabled."""
    app.config["MCP_RBAC_ENABLED"] = False
    tool = _make_mock_tool(class_perm="Chart", method_perm="write")
    try:
        assert is_tool_visible_to_current_user(tool) is True
    finally:
        app.config["MCP_RBAC_ENABLED"] = True


def test_visibility_returns_true_when_fn_is_none(app_context) -> None:
    """Tools with fn=None (public/synthetic) are always visible."""
    tool = _make_mock_tool()
    assert is_tool_visible_to_current_user(tool) is True


def test_visibility_public_tool_no_class_permission(app_context) -> None:
    """Tools without class_permission_name are visible to all users."""
    g.user = MagicMock(username="viewer")
    func = _make_tool_func()  # no class permission
    tool = MagicMock()
    tool.fn = func
    assert is_tool_visible_to_current_user(tool) is True


def test_visibility_hides_permissionless_tool_from_resource_scoped_token(
    app_context,
) -> None:
    """Permission-less tools require a flat scope in tools/list too."""
    g.user = MagicMock(username="viewer")
    tool = _make_mock_tool(fn=_make_tool_func())

    with _patch_token_scopes(["superset:dashboard:read"]):
        assert is_tool_visible_to_current_user(tool) is False
    with _patch_token_scopes(["superset:read"]):
        assert is_tool_visible_to_current_user(tool) is True


def test_visibility_allowed_tool(app_context) -> None:
    """Tools where security_manager grants access are visible."""
    g.user = MagicMock(username="admin")
    func = _make_tool_func(class_perm="Chart", method_perm="read")
    tool = MagicMock()
    tool.fn = func

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with patch("superset.mcp_service.auth.security_manager", mock_sm):
        result = is_tool_visible_to_current_user(tool)

    assert result is True


def test_visibility_denied_tool(app_context) -> None:
    """Tools where security_manager denies access are hidden."""
    g.user = MagicMock(username="viewer")
    func = _make_tool_func(class_perm="Dashboard", method_perm="write")
    tool = MagicMock()
    tool.fn = func

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=False)
    with patch("superset.mcp_service.auth.security_manager", mock_sm):
        result = is_tool_visible_to_current_user(tool)

    assert result is False


def test_visibility_data_model_metadata_denied(app_context) -> None:
    """Tools requiring data-model metadata access are hidden when user lacks it."""
    g.user = MagicMock(username="viewer")
    func = _make_tool_func(class_perm="Dataset", method_perm="read")
    func._requires_data_model_metadata_access = True  # type: ignore[attr-defined]
    tool = MagicMock()
    tool.fn = func

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with (
        patch("superset.mcp_service.auth.security_manager", mock_sm),
        patch(
            "superset.mcp_service.privacy.user_can_view_data_model_metadata",
            return_value=False,
        ),
    ):
        result = is_tool_visible_to_current_user(tool)

    assert result is False


def test_visibility_data_model_metadata_allowed(app_context) -> None:
    """Tools requiring data-model metadata access are visible when user has it."""
    g.user = MagicMock(username="alpha")
    func = _make_tool_func(class_perm="Dataset", method_perm="read")
    func._requires_data_model_metadata_access = True  # type: ignore[attr-defined]
    tool = MagicMock()
    tool.fn = func

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with (
        patch("superset.mcp_service.auth.security_manager", mock_sm),
        patch(
            "superset.mcp_service.privacy.user_can_view_data_model_metadata",
            return_value=True,
        ),
    ):
        result = is_tool_visible_to_current_user(tool)

    assert result is True


# -- Scope-aware authorization (intersection of token scopes and RBAC) --


def test_scope_denies_when_token_lacks_required_scope(app_context) -> None:
    """RBAC grants but the token does not carry the required write scope: deny."""
    g.user = MagicMock(username="editor")
    func = _make_tool_func(class_perm="Chart", method_perm="write")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with (
        patch("superset.mcp_service.auth.security_manager", mock_sm),
        _patch_token_scopes(["superset:read"]),
    ):
        result = check_tool_permission(func)

    assert result is False


def test_scope_allows_when_token_has_required_scope(app_context) -> None:
    """RBAC grants and the token carries the required write scope: allow."""
    g.user = MagicMock(username="editor")
    func = _make_tool_func(class_perm="Chart", method_perm="write")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with (
        patch("superset.mcp_service.auth.security_manager", mock_sm),
        _patch_token_scopes(["superset:read", "superset:write"]),
    ):
        result = check_tool_permission(func)

    assert result is True


def test_scope_falls_back_to_rbac_when_token_has_no_scopes(app_context) -> None:
    """Token present but with no scopes: RBAC-only behavior (back-compat)."""
    g.user = MagicMock(username="editor")
    func = _make_tool_func(class_perm="Chart", method_perm="write")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with (
        patch("superset.mcp_service.auth.security_manager", mock_sm),
        _patch_token_scopes([]),
    ):
        result = check_tool_permission(func)

    # No scopes advertised -> scope check is skipped, RBAC grant stands.
    assert result is True


def test_scope_falls_back_to_rbac_when_no_jwt_context(app_context) -> None:
    """No JWT context at all (e.g. API key / dev mode): RBAC-only behavior."""
    g.user = MagicMock(username="editor")
    func = _make_tool_func(class_perm="Chart", method_perm="read")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with (
        patch("superset.mcp_service.auth.security_manager", mock_sm),
        _patch_token_scopes(None),
    ):
        result = check_tool_permission(func)

    assert result is True


def test_scope_context_error_fails_closed(app_context) -> None:
    """An unexpected token lookup failure cannot erase token restrictions."""
    g.user = MagicMock(username="editor")
    func = _make_tool_func(class_perm="Chart", method_perm="read")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with (
        patch("superset.mcp_service.auth.security_manager", mock_sm),
        patch(
            "fastmcp.server.dependencies.get_access_token",
            side_effect=TypeError("invalid token context"),
        ),
    ):
        assert check_tool_permission(func) is False


def test_scope_read_denied_when_token_lacks_read_scope(app_context) -> None:
    """A read tool is denied when the token only carries an unrelated scope."""
    g.user = MagicMock(username="viewer")
    func = _make_tool_func(class_perm="Chart", method_perm="read")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with (
        patch("superset.mcp_service.auth.security_manager", mock_sm),
        _patch_token_scopes(["some:other-scope"]),
    ):
        result = check_tool_permission(func)

    assert result is False


def test_scope_denies_unmapped_method_for_scoped_token(
    app_context, caplog: pytest.LogCaptureFixture
) -> None:
    """A scoped token presented for a method permission that is NOT in the
    scope map fails closed (denied), even when RBAC grants, so an unmapped
    custom permission cannot silently bypass scope enforcement."""
    g.user = MagicMock(username="editor")
    func = _make_tool_func(class_perm="Chart", method_perm="some_custom_perm")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with (
        patch("superset.mcp_service.auth.security_manager", mock_sm),
        _patch_token_scopes(["superset:read", "superset:write"]),
    ):
        result = check_tool_permission(func)

    assert result is False
    assert "unmapped method permission 'some_custom_perm'" in caplog.text
    assert "required scope 'None'" not in caplog.text


def test_scope_execute_sql_query_requires_write_scope(app_context) -> None:
    """SQL execution (execute_sql_query) is a write-class operation: a scoped
    token must carry the write scope, and a read-only scope is denied."""
    g.user = MagicMock(username="analyst")
    func = _make_tool_func(class_perm="SQLLab", method_perm="execute_sql_query")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with patch("superset.mcp_service.auth.security_manager", mock_sm):
        with _patch_token_scopes(["superset:read"]):
            assert check_tool_permission(func) is False
        with _patch_token_scopes(["superset:write"]):
            assert check_tool_permission(func) is True


# -- Per-resource scopes (superset:<resource>:<action>) --


def test_required_resource_scope_special_names() -> None:
    """The explicit resource map handles names a naive lower() would break:
    'Row Level Security' (spaces) and 'ReportSchedule'/'SQLLab' (misnames)."""
    assert _required_resource_scope("Row Level Security", "read") == "superset:rls:read"
    assert _required_resource_scope("ReportSchedule", "write") == (
        "superset:report:write"
    )
    assert _required_resource_scope("SQLLab", "execute_sql_query") == (
        "superset:sqllab:write"
    )
    assert _required_resource_scope("Chart", "update") == "superset:chart:write"


def test_required_resource_scope_unmapped_returns_none() -> None:
    """An unmapped resource or method yields None (no per-resource scope),
    which callers must NOT treat as a grant."""
    assert _required_resource_scope("NotAResource", "read") is None
    assert _required_resource_scope("Chart", "not_a_method") is None


def test_resource_scope_name_covers_all_tool_resource_classes() -> None:
    """RESOURCE_SCOPE_NAME must cover every class_permission_name declared by
    MCP tools. If a new resource class is added, add it to the map."""
    assert set(RESOURCE_SCOPE_NAME.keys()) == {
        "Annotation",
        "Chart",
        "Dashboard",
        "DashboardSavedViewRestApi",
        "Database",
        "Dataset",
        "Explore",
        "Query",
        "ReportSchedule",
        "Role",
        "Row Level Security",
        "SavedQuery",
        "SQLLab",
        "Tag",
        "Task",
        "Theme",
        "User",
    }


def test_per_resource_scope_grants_matching_tool(app_context) -> None:
    """A token scoped ONLY to superset:chart:write (no flat superset:write)
    still grants a Chart/write tool via the per-resource grant path."""
    g.user = MagicMock(username="editor")
    func = _make_tool_func(class_perm="Chart", method_perm="write")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with (
        patch("superset.mcp_service.auth.security_manager", mock_sm),
        _patch_token_scopes(["superset:chart:write"]),
    ):
        result = check_tool_permission(func)

    assert result is True


def test_per_resource_scope_does_not_leak_across_resources(app_context) -> None:
    """A token scoped to superset:chart:write does NOT grant a Dashboard/write
    tool (resource isolation)."""
    g.user = MagicMock(username="editor")
    func = _make_tool_func(class_perm="Dashboard", method_perm="write")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with (
        patch("superset.mcp_service.auth.security_manager", mock_sm),
        _patch_token_scopes(["superset:chart:write"]),
    ):
        result = check_tool_permission(func)

    assert result is False


def test_per_resource_scope_enforces_action(app_context) -> None:
    """A token scoped to superset:chart:read does NOT grant a Chart/write tool
    (action still enforced within the resource)."""
    g.user = MagicMock(username="editor")
    func = _make_tool_func(class_perm="Chart", method_perm="write")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    with (
        patch("superset.mcp_service.auth.security_manager", mock_sm),
        _patch_token_scopes(["superset:chart:read"]),
    ):
        result = check_tool_permission(func)

    assert result is False


# ---------------------------------------------------------------------------
# User/Role tools must request a permission FAB actually registers.
#
# FAB's security API views (UserApi, RoleApi) register only
# can_get/can_info/can_post/can_put/can_delete — never can_read. Superset's
# own ModelRestApi subclasses remap methods onto read/write, which is why
# "can_read on Chart" exists while "can_read on User" cannot. A tool that
# demands can_read on User/Role is therefore dead for every principal,
# including Admin (fails closed).
# ---------------------------------------------------------------------------

# The full set of permissions FAB registers on its security API views.
_FAB_SECURITY_VIEW_PERMISSIONS = {
    "can_get",
    "can_info",
    "can_post",
    "can_put",
    "can_delete",
}


def _fab_security_view_can_access(permission_str: str, view_name: str) -> bool:
    """Simulate can_access for a user holding every permission FAB actually
    registers on the User/Role security views (i.e. a stock Admin)."""
    return permission_str in _FAB_SECURITY_VIEW_PERMISSIONS


@pytest.mark.parametrize(
    "module_path,func_name",
    [
        ("superset.mcp_service.user.tool.list_users", "list_users"),
        ("superset.mcp_service.user.tool.get_user_info", "get_user_info"),
        ("superset.mcp_service.role.tool.list_roles", "list_roles"),
        ("superset.mcp_service.role.tool.get_role_info", "get_role_info"),
    ],
)
def test_user_role_tools_usable_by_stock_admin(
    app_context, module_path: str, func_name: str
) -> None:
    """A stock Admin (holding exactly the FAB-registered permissions on the
    User/Role views) must be able to use the user/role tools."""
    import importlib

    func = getattr(importlib.import_module(module_path), func_name)
    g.user = MagicMock(username="admin")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(side_effect=_fab_security_view_can_access)
    with patch("superset.mcp_service.auth.security_manager", mock_sm):
        assert check_tool_permission(func) is True, (
            f"{func_name} requests can_"
            f"{getattr(func, METHOD_PERMISSION_ATTR, 'read')} on "
            f"{getattr(func, CLASS_PERMISSION_ATTR, None)}, which FAB never "
            "registers on its security views — the tool is dead even for Admin"
        )


def test_get_method_permission_is_scope_mapped(app_context) -> None:
    """The 'get' method permission must be in _METHOD_TO_REQUIRED_SCOPE:
    unmapped method permissions are denied for scoped tokens (fail closed),
    which would leave the user/role tools dead for scoped-JWT deployments."""
    from superset.mcp_service.auth import _METHOD_TO_REQUIRED_SCOPE

    assert _METHOD_TO_REQUIRED_SCOPE.get("get") == "superset:read"


# -- Test ignored scopes (from MCP_IGNORED_SCOPES config) --


def test_ignored_scopes_restore_rbac_only_when_nothing_remains(
    app_context, app
) -> None:
    """A token whose only scopes are all ignored is treated as scope-less."""
    g.user = MagicMock(username="editor")
    func = _make_tool_func(class_perm="Chart", method_perm="write")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    app.config["MCP_IGNORED_SCOPES"] = {"openid", "profile", "email", "offline_access"}
    try:
        with (
            patch("superset.mcp_service.auth.security_manager", mock_sm),
            _patch_token_scopes(["openid", "profile"]),
        ):
            assert check_tool_permission(func) is True
        with _patch_token_scopes(["openid"]):
            assert check_tool_permission(_make_tool_func()) is True
    finally:
        app.config.pop("MCP_IGNORED_SCOPES", None)


def test_ignored_scopes_keep_remaining_scope_enforced(app_context, app) -> None:
    """Dropping ``openid`` must not loosen a token that also carries a real scope."""
    g.user = MagicMock(username="editor")
    func = _make_tool_func(class_perm="Chart", method_perm="write")

    mock_sm = MagicMock()
    mock_sm.can_access = MagicMock(return_value=True)
    app.config["MCP_IGNORED_SCOPES"] = {"openid"}
    try:
        with (
            patch("superset.mcp_service.auth.security_manager", mock_sm),
            _patch_token_scopes(["openid", "superset:read"]),
        ):
            assert check_tool_permission(func) is False
    finally:
        app.config.pop("MCP_IGNORED_SCOPES", None)


def test_ignored_scopes_default_leaves_scoped_tokens_enforced(app_context) -> None:
    """With the default (empty) ignored set, an identity-only token still denies."""
    g.user = MagicMock(username="editor")
    with _patch_token_scopes(["openid"]):
        assert check_tool_permission(_make_tool_func()) is False


@pytest.mark.parametrize("allowed", [False, True])
def test_duplicate_chart_uses_creation_write_capability(
    app_context, allowed: bool
) -> None:
    """Copy previews and saves share generate_chart's Chart/write permission."""
    from superset.mcp_service.chart.tool.duplicate_chart import duplicate_chart
    from superset.mcp_service.chart.tool.generate_chart import generate_chart

    g.user = MagicMock(username="chart_author")
    for func in (duplicate_chart, generate_chart):
        assert getattr(func, CLASS_PERMISSION_ATTR) == "Chart"
        assert getattr(func, METHOD_PERMISSION_ATTR) == "write"
        sm = MagicMock()
        sm.can_access.return_value = allowed
        with patch("superset.mcp_service.auth.security_manager", sm):
            assert check_tool_permission(func) is allowed
            sm.can_access.assert_called_with("can_write", "Chart")


@pytest.mark.parametrize(
    ("tool_name", "method"),
    [
        ("save_dashboard_view", "write"),
        ("set_dashboard_default_view", "write"),
        ("list_dashboard_views", "read"),
        ("apply_dashboard_view", "read"),
    ],
)
def test_saved_view_tools_require_rest_permission(
    app_context, tool_name: str, method: str
) -> None:
    """A custom role with Dashboard read alone cannot access personal views."""
    from importlib import import_module

    tool = getattr(
        import_module(f"superset.mcp_service.dashboard.tool.{tool_name}"), tool_name
    )
    g.user = MagicMock(username="viewer")
    with patch(
        "superset.mcp_service.auth.security_manager", new=MagicMock()
    ) as manager:
        manager.can_access.side_effect = (
            lambda permission, resource: resource == "Dashboard"
        )
        with patch("superset.mcp_service.auth._get_token_scopes", return_value=None):
            assert check_tool_permission(tool) is False
        manager.can_access.side_effect = None
        manager.can_access.return_value = True
        with patch(
            "superset.mcp_service.auth._get_token_scopes",
            return_value={"superset:read"},
        ):
            assert check_tool_permission(tool) is (method == "read")
        # The token scope follows the REST permission, not the dashboard's.
        with patch(
            "superset.mcp_service.auth._get_token_scopes",
            return_value={f"superset:dashboardview:{method}"},
        ):
            assert check_tool_permission(tool) is True
        with patch(
            "superset.mcp_service.auth._get_token_scopes",
            return_value={f"superset:dashboard:{method}"},
        ):
            assert check_tool_permission(tool) is False
        assert getattr(tool, CLASS_PERMISSION_ATTR) == "DashboardSavedViewRestApi"
        assert getattr(tool, METHOD_PERMISSION_ATTR, "read") == method


@pytest.mark.parametrize("method", ["read", "write"])
def test_saved_view_resource_scope_matches_rest_permission(method: str) -> None:
    """Saving a personal view needs the saved-view scope, as REST needs
    ``can_write`` on ``DashboardSavedViewRestApi`` and not on ``Dashboard``."""
    from superset.security.api_key_scopes import (
        get_resource_scope,
        RESOURCE_SCOPE_CLASS,
    )

    assert (
        _required_resource_scope("DashboardSavedViewRestApi", method)
        == get_resource_scope("DashboardSavedViewRestApi", method)
        == f"superset:dashboardview:{method}"
    )
    # Issuing the scope checks the same class permission the REST API uses.
    assert RESOURCE_SCOPE_CLASS["dashboardview"] == "DashboardSavedViewRestApi"
    assert RESOURCE_SCOPE_CLASS["dashboard"] == "Dashboard"

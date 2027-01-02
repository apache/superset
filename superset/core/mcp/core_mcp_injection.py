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

"""
MCP dependency injection implementation.

This module provides the concrete implementation of MCP abstractions
that replaces the abstract functions in superset-core during initialization.
"""

import inspect
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, get_type_hints, Optional, TypeVar

from pydantic import TypeAdapter

try:
    from mcp.types import ToolAnnotations
except ImportError:
    ToolAnnotations = dict

from superset.extensions.context import get_current_extension_context

# Type variable for decorated functions
F = TypeVar("F", bound=Callable[..., Any])

logger = logging.getLogger(__name__)

# The concrete ``@tool``/``@prompt`` decorators register with the FastMCP instance
# that lives in ``superset.mcp_service.app``. That module is the memory-heavy part
# of MCP setup and is imported by ``initialize_core_mcp_host_tools`` before any
# extension applies a decorator. Processes that never serve MCP (e.g. Celery
# workers with ``CORE_MCP_HOST_TOOLS_ENABLED = False``) only swap the decorators
# and never import it. In those processes a decoration must stay a no-op rather
# than importing the service app on demand -- otherwise applying ``@tool`` in an
# extension would still load the host-tool stack and defeat the memory savings.
_MCP_SERVICE_APP_MODULE = "superset.mcp_service.app"


def _mcp_host_tools_loaded() -> bool:
    """Whether the MCP service app (and thus the host tools) is loaded here."""
    return _MCP_SERVICE_APP_MODULE in sys.modules


# Registrations already reported as skipped, so each one is logged only once.
_skipped_registrations: set[str] = set()


def _warn_skipped_registration(kind: str, base_id: str) -> None:
    """
    Log (once per registration) that an ``@tool``/``@prompt`` decoration was
    skipped because the MCP service app is not loaded in this process.

    This is the intended behavior in processes that never serve MCP, but if
    ``CORE_MCP_HOST_TOOLS_ENABLED = False`` reaches a process that does serve
    MCP, the registration would otherwise vanish without any trace.
    """
    registration_id, _ = _get_prefixed_id_with_context(base_id)
    key = f"{kind}:{registration_id}"
    if key in _skipped_registrations:
        return
    _skipped_registrations.add(key)
    logger.warning(
        "Skipping MCP %s registration for %s: the MCP service app is not loaded "
        "in this process. This is expected in processes that do not serve MCP "
        "(CORE_MCP_HOST_TOOLS_ENABLED = False). If this process serves MCP, check "
        "that the setting is enabled and that initialize_core_mcp_host_tools() did "
        "not fail to import the service app, so the %s is registered.",
        kind,
        registration_id,
        kind,
    )


def _fastmcp_available() -> bool:
    """Whether the optional ``fastmcp`` dependency is installed."""
    try:
        from fastmcp.tools import Tool  # noqa: F401
    except ImportError:
        return False
    return True


def _strip_schema_titles(value: Any) -> Any:
    """Remove generated JSON Schema titles while preserving useful metadata."""
    if isinstance(value, list):
        return [_strip_schema_titles(item) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        key: _strip_schema_titles(item)
        for key, item in value.items()
        if not (key == "title" and isinstance(item, str))
    }


def _is_object_schema(schema: dict[str, Any], root_schema: dict[str, Any]) -> bool:
    """Return whether a schema, including a local reference, is an object."""
    if schema.get("type") == "object" or "properties" in schema:
        return True

    reference = schema.get("$ref")
    if not isinstance(reference, str) or not reference.startswith("#/$defs/"):
        return False
    definition = root_schema.get("$defs", {}).get(reference.removeprefix("#/$defs/"))
    return isinstance(definition, dict) and (
        definition.get("type") == "object" or "properties" in definition
    )


def _native_tool_output_schema(func: Callable[..., Any]) -> dict[str, Any] | None:
    """Build an output schema from the callable's validation shape.

    FastMCP normally derives schemas in Pydantic's serialization mode. A model
    serializer annotated as returning ``dict[str, Any]`` then collapses an
    otherwise typed model to an unconstrained object. Superset uses such
    serializers to omit unrequested columns and normalize aliases, but the
    model's validation schema remains an accurate superset of every field the
    serializer can emit.

    MCP requires an object at the output-schema root, so non-object return
    types are wrapped the same way FastMCP wraps them at execution time.
    """
    try:
        return_type = get_type_hints(func, include_extras=True).get("return")
        if return_type in (None, Any, inspect.Signature.empty):
            return None

        schema = TypeAdapter(return_type).json_schema(mode="validation")
    except Exception:  # noqa: BLE001
        logger.debug("Could not derive MCP output schema", exc_info=True)
        return None

    # A union of object response models is still an object on the wire. Marking
    # that fact at the root satisfies MCP's object-schema requirement without
    # introducing an artificial {"result": ...} envelope around every
    # success/error union.
    alternatives = schema.get("anyOf")
    if (
        isinstance(alternatives, list)
        and alternatives
        and all(
            isinstance(alternative, dict) and _is_object_schema(alternative, schema)
            for alternative in alternatives
        )
    ):
        schema["type"] = "object"

    if not _is_object_schema(schema, schema):
        definitions = schema.pop("$defs", None)
        schema = {
            "properties": {"result": schema},
            "required": ["result"],
            "type": "object",
            "x-fastmcp-wrap-result": True,
        }
        if definitions:
            schema["$defs"] = definitions

    return _strip_schema_titles(schema)


def _get_prefixed_id_with_context(base_id: str) -> tuple[str, str]:
    """
    Get ID with extension prefixing based on ambient context.

    Returns:
        Tuple of (prefixed_id, context_type) where context_type is 'extension' or 'host'
    """
    if context := get_current_extension_context():
        # Extension context: prefix ID to prevent collisions
        prefixed_id = (
            f"extensions.{context.extension.publisher}."
            f"{context.extension.name}.{base_id}"
        )
        context_type = "extension"
    else:
        # Host context: use original ID
        prefixed_id = base_id
        context_type = "host"

    return prefixed_id, context_type


def _current_extension_id() -> str:
    """The id (``publisher.name``) of the extension being loaded, or ``host``."""
    if context := get_current_extension_context():
        return context.extension.id
    return "host"


class ToolReplacementError(ValueError):
    """Raised when ``@tool(replaces=...)`` cannot safely replace a host tool."""


@dataclass(frozen=True)
class _ToolPermissionProfile:
    """The authorization settings of a registered tool that ``replaces`` compares.

    Attributes:
        protected: Whether the tool runs behind ``mcp_auth_hook``.
        class_permission_name: FAB view/resource name checked by RBAC, if any.
        method_permission_name: FAB action checked with the class permission.
        manual_class_permissions: Resource classes accepted as alternative token
            scopes for multi-resource tools (``manual_class_permissions``).
        requires_data_model_metadata_access: Whether the tool is hidden from
            users who cannot view data-model metadata
            (``requires_data_model_metadata_access``).
    """

    protected: bool
    class_permission_name: str | None
    method_permission_name: str
    manual_class_permissions: frozenset[str]
    requires_data_model_metadata_access: bool

    @classmethod
    def from_function(cls, func: Callable[..., Any]) -> "_ToolPermissionProfile":
        """Read the profile from the metadata ``create_tool_decorator`` stores."""
        from superset.mcp_service.auth import (
            CLASS_PERMISSION_ATTR,
            METHOD_PERMISSION_ATTR,
        )
        from superset.mcp_service.privacy import (
            tool_requires_data_model_metadata_access,
        )

        return cls(
            protected=bool(getattr(func, "_mcp_auth_protected", False)),
            class_permission_name=getattr(func, CLASS_PERMISSION_ATTR, None),
            method_permission_name=getattr(func, METHOD_PERMISSION_ATTR, "read"),
            manual_class_permissions=frozenset(
                getattr(func, "_manual_class_permissions", ())
            ),
            requires_data_model_metadata_access=(
                tool_requires_data_model_metadata_access(func)
            ),
        )

    def weaker_than(self, original: "_ToolPermissionProfile") -> list[str]:
        """List the ways this profile is less restrictive than ``original``.

        A replacement is at least as restrictive as the tool it replaces when:

        * it is protected, whether or not the original is (``ALLOWED_UNPROTECTED``
          is keyed on the tool name, so an unprotected replacement of an
          allow-listed tool would run outside ``mcp_auth_hook``);
        * it checks the same ``class_permission_name`` and
          ``method_permission_name`` as the original, including none when the
          original checks none (FAB permissions are not ordered, so a different
          pair can grant the tool to a different set of roles, and a class
          permission also adds its ``superset:<resource>:<action>`` token scope
          as a grant);
        * its ``manual_class_permissions`` are a subset of the original's, since
          each listed class is an extra token scope that unlocks the tool; and
        * it requires data-model metadata access whenever the original does.

        Returns an empty list when the profile is at least as restrictive.
        """
        problems: list[str] = []
        if not self.protected:
            problems.append(
                "protect=False, but every replacement must use protect=True"
            )
        if (
            self.class_permission_name,
            self.method_permission_name,
        ) != (original.class_permission_name, original.method_permission_name):
            problems.append(
                f"permission {self.method_permission_name!r} on "
                f"{self.class_permission_name!r} differs from the original's "
                f"{original.method_permission_name!r} on "
                f"{original.class_permission_name!r}"
            )
        if extra := self.manual_class_permissions - original.manual_class_permissions:
            problems.append(
                f"manual_class_permissions adds {sorted(extra)} beyond the "
                f"original's {sorted(original.manual_class_permissions)}"
            )
        if (
            original.requires_data_model_metadata_access
            and not self.requires_data_model_metadata_access
        ):
            problems.append(
                "it does not require data-model metadata access, but the "
                "original tool does"
            )
        return problems


@dataclass(frozen=True)
class _ToolReplacement:
    """A host tool that an ``@tool(replaces=...)`` registration has replaced.

    Attributes:
        replaced_by: The replacement function. Compared by identity, since
            closures from one factory share ``__module__`` and ``__qualname__``.
        original: The permission profile of the replaced host tool.
        original_function_name: The replaced host tool's function ``__name__``,
            which name-keyed allow-lists (e.g. ``MCP_GUEST_ALLOWED_TOOLS``) use.
        extension_id: The id (``publisher.name``) of the extension that
            registered the replacement, or ``host`` outside an extension.
    """

    replaced_by: Callable[..., Any]
    original: _ToolPermissionProfile
    original_function_name: str
    extension_id: str


# Host tool name -> the replacement registered for it. Keeps the original's
# permission profile after it leaves the registry, and detects two different
# functions replacing the same host tool.
_tool_replacements: dict[str, _ToolReplacement] = {}

# Set on a tool function (and its auth wrapper) once registered. Call-time auth
# reads __name__ and the permission attributes off the live function, so one
# function must not back both a replacement and another tool.
_REGISTERED_TOOL_ATTR = "_superset_mcp_registered_tool"
_REPLACES_TOOL_ATTR = "_superset_mcp_replaces_tool"


def _mark_registered(attr: str, tool_name: str, *funcs: Callable[..., Any]) -> None:
    """Record on each function which tool it was registered as."""
    for func in funcs:
        setattr(func, attr, tool_name)


def _replaced_tool_name(func: Callable[..., Any]) -> str | None:
    """The host tool ``func`` replaces, if any.

    ``func`` may be the replacement function or the auth wrapper that
    registering it returned.
    """
    return getattr(func, _REPLACES_TOOL_ATTR, None) or next(
        (
            tool_name
            for tool_name, replacement in _tool_replacements.items()
            if replacement.replaced_by is func
        ),
        None,
    )


def get_replaced_tools() -> dict[str, str]:
    """Map each replaced host tool being served to the extension that replaced it.

    A replacement removed after it was registered (e.g. by
    ``MCP_DISABLED_TOOLS`` or a config guard) is left out.
    """
    if not _tool_replacements:
        return {}

    from superset.mcp_service.app import mcp

    return {
        tool_name: replacement.extension_id
        for tool_name, replacement in sorted(_tool_replacements.items())
        if _find_registered_tools(mcp, tool_name)
    }


def _check_not_a_replacement(func: Callable[..., Any], tool_name: str) -> None:
    """Refuse an ordinary registration of a function that replaces a host tool.

    Raises:
        ToolReplacementError: If ``func`` already replaces a host tool.
    """
    if (replaced := _replaced_tool_name(func)) is not None:
        raise ToolReplacementError(
            f"{_function_identity(func)} already replaces MCP tool {replaced!r} "
            f"and cannot also be registered as {tool_name!r}. Use a separate "
            "function for each tool."
        )


def _function_identity(func: Callable[..., Any]) -> str:
    """A readable label for a tool function, used in messages and logs."""
    return f"{func.__module__}.{func.__qualname__}"


def _find_registered_tools(mcp: Any, tool_name: str) -> list[Any]:
    """Return every registered version of the tool named ``tool_name``."""
    from fastmcp.tools import Tool

    return [
        component
        for component in mcp.local_provider._components.values()
        if isinstance(component, Tool) and component.name == tool_name
    ]


def _check_tool_replacement(
    mcp: Any,
    replaces: str,
    func: Callable[..., Any],
    replacement: _ToolPermissionProfile,
) -> tuple[_ToolPermissionProfile, str]:
    """Validate ``@tool(replaces=...)`` before anything is registered.

    Returns the permission profile and the function ``__name__`` of the tool
    being replaced.

    Raises:
        ToolReplacementError: If ``replaces`` names an extension tool, a tool that
            is not registered, a tool another function already replaced, if
            ``func`` already replaces a different tool, or if the replacement is
            less restrictive than the original.
    """
    if replaces.startswith("extensions."):
        raise ToolReplacementError(
            f"@tool(replaces={replaces!r}) can only replace host tools, not "
            "extension tools"
        )

    identity = _function_identity(func)
    # Call-time auth reads __name__ and the permission attributes off the live
    # function, so registering it for a second tool would rewrite the first
    # replacement's settings after they were checked.
    already_replaces = _replaced_tool_name(func)
    if already_replaces not in (None, replaces):
        raise ToolReplacementError(
            f"{identity} already replaces MCP tool {already_replaces!r} and cannot "
            f"also replace {replaces!r}. Use a separate function for each "
            "replaced tool."
        )
    if previous := _tool_replacements.get(replaces):
        if previous.replaced_by is not func:
            raise ToolReplacementError(
                f"MCP tool {replaces!r} is already replaced by "
                f"{_function_identity(previous.replaced_by)}; {identity} cannot "
                "replace it too. Only one extension may replace a given host tool."
            )
        # The same function registering again: compare against the original
        # host tool, not against the earlier registration of this replacement.
        original = previous.original
        original_function_name = previous.original_function_name
    else:
        registered = _find_registered_tools(mcp, replaces)
        if not registered:
            raise ToolReplacementError(
                f"@tool(replaces={replaces!r}): no host tool named {replaces!r} "
                "is registered"
            )
        original = _ToolPermissionProfile.from_function(registered[0].fn)
        original_function_name = registered[0].fn.__name__

    if problems := replacement.weaker_than(original):
        raise ToolReplacementError(
            f"{identity} cannot replace MCP tool {replaces!r} because it is less "
            f"restrictive than the original: {'; '.join(problems)}"
        )
    if (registered_as := getattr(func, _REGISTERED_TOOL_ATTR, None)) is not None:
        raise ToolReplacementError(
            f"{identity} is already registered as MCP tool {registered_as!r} and "
            f"cannot also replace {replaces!r}. Use a separate function for each "
            "tool."
        )
    return original, original_function_name


def _prepare_tool_replacement(
    mcp: Any,
    func: Callable[..., Any],
    replaces: str,
    *,
    name: str | None,
    replacement: _ToolPermissionProfile,
) -> tuple[_ToolPermissionProfile, str]:
    """Validate a replacement and give ``func`` the replaced function's name.

    The restricted-principal allow-list (e.g. ``MCP_GUEST_ALLOWED_TOOLS``) is
    keyed on the function ``__name__``, which can differ from the registered
    tool name. Copying the host function's ``__name__`` exposes the
    replacement to exactly the principals the original was exposed to.

    Returns the permission profile and the function ``__name__`` of the tool
    being replaced.
    """
    if name is not None and name != replaces:
        raise ToolReplacementError(
            f"@tool(name={name!r}, replaces={replaces!r}): a replacement is "
            "registered under the replaced tool's name, so name must be omitted "
            "or equal replaces"
        )
    original, original_function_name = _check_tool_replacement(
        mcp, replaces, func, replacement
    )
    func.__name__ = original_function_name
    return original, original_function_name


def _swap_in_replacement(
    mcp: Any,
    tool: Any,
    func: Callable[..., Any],
    replaces: str,
    original: _ToolPermissionProfile,
    original_function_name: str,
) -> bool:
    """Remove the replaced tool from the registry and register ``tool``.

    Returns False, registering nothing, when the tool is no longer registered.
    """
    try:
        mcp.local_provider.remove_tool(replaces)
    except KeyError:
        # Only reachable when the same replacement registers again after the
        # tool was removed (e.g. by MCP_DISABLED_TOOLS or a config guard).
        # Keep it removed rather than serving a disabled tool again.
        logger.warning(
            "MCP tool %r was not registered when %s re-registered its "
            "replacement; leaving it unregistered",
            replaces,
            _function_identity(func),
        )
        return False
    mcp.add_tool(tool)
    _tool_replacements[replaces] = _ToolReplacement(
        replaced_by=func,
        original=original,
        original_function_name=original_function_name,
        extension_id=_current_extension_id(),
    )
    return True


def create_tool_decorator(  # noqa: C901
    func_or_name: str | Callable[..., Any] | None = None,
    *,
    name: Optional[str] = None,
    description: Optional[str] = None,
    tags: Optional[list[str]] = None,
    protect: bool = True,
    class_permission_name: Optional[str] = None,
    method_permission_name: Optional[str] = None,
    annotations: ToolAnnotations | None = None,
    replaces: Optional[str] = None,
) -> Callable[..., Any]:
    """
    Create the concrete MCP tool decorator implementation.

    This combines FastMCP tool registration with optional Superset authentication
    and RBAC permission checking.

    Supports both @tool and @tool() syntax.

    Args:
        func_or_name: When used as @tool, this will be the function.
                     When used as @tool("name"), this will be the name.
        name: Tool name (defaults to function name)
        description: Tool description (defaults to function docstring)
        tags: List of tags for categorization (defaults to empty list)
        protect: Whether to apply Superset authentication (defaults to True)
        class_permission_name: FAB view/resource name for RBAC
            (e.g., "Chart", "Dashboard", "SQLLab"). Enables permission checking.
        method_permission_name: FAB action name (e.g., "read", "write").
            Defaults to "write" if tags has "mutate", else "read".
        annotations: MCP tool annotations (title, readOnlyHint, destructiveHint, etc.)
        replaces: Name of a registered host tool to replace. The original is
            removed and the decorated function is registered under that exact
            name, without extension prefixing. The replacement must be at least
            as restrictive as the original (see
            ``_ToolPermissionProfile.weaker_than``), only one function may
            replace a given host tool, and a function may replace only one.
            A replacement function cannot also be registered as another tool,
            and a function already registered as a tool cannot replace one.

    Returns:
        Decorator that registers and wraps the tool with optional authentication,
        or the wrapped function when used without parentheses. Protected handlers
        are async even when the original function is synchronous.

    Raises:
        ToolReplacementError: If ``replaces`` names an extension tool or a tool
            that is not registered, if another function already replaced it, if
            the function already replaces a different tool, if a replacement
            function is registered as another tool or a registered tool
            function is used as a replacement, if
            ``name`` is given and differs from ``replaces``, or if the replacement
            is less restrictive than the original.
    """

    def decorator(func: F) -> Callable[..., Any]:
        # Skip registration when the MCP service app is not loaded in this
        # process, so applying @tool never imports the heavy host-tool stack
        # (see the module-level note on _MCP_SERVICE_APP_MODULE).
        if not _mcp_host_tools_loaded():
            _warn_skipped_registration("tool", name or func.__name__)
            return func

        try:
            # Import here to avoid circular imports
            from superset.mcp_service.app import mcp

            # Use provided values or extract from function
            base_tool_name = name or func.__name__
            tool_description = description or func.__doc__ or f"Tool: {base_tool_name}"
            tool_tags = tags or []

            # Get prefixed ID based on ambient context
            tool_name, context_type = _get_prefixed_id_with_context(base_tool_name)

            actual_method = method_permission_name
            if actual_method is None:
                actual_method = "write" if "mutate" in tool_tags else "read"

            original_profile: _ToolPermissionProfile | None = None
            original_function_name = ""
            if replaces is not None:
                from superset.mcp_service.privacy import (
                    tool_requires_data_model_metadata_access,
                )

                original_profile, original_function_name = _prepare_tool_replacement(
                    mcp,
                    func,
                    replaces,
                    name=name,
                    replacement=_ToolPermissionProfile(
                        protected=protect,
                        class_permission_name=class_permission_name
                        or getattr(func, "_class_permission_name", None),
                        method_permission_name=(
                            actual_method
                            if class_permission_name
                            else getattr(func, "_method_permission_name", "read")
                        ),
                        manual_class_permissions=frozenset(
                            getattr(func, "_manual_class_permissions", ())
                        ),
                        requires_data_model_metadata_access=(
                            tool_requires_data_model_metadata_access(func)
                        ),
                    ),
                )
                tool_name = replaces
            else:
                _check_not_a_replacement(func, tool_name)

            # Store RBAC permission metadata on the function so
            # mcp_auth_hook can read them at call time.
            if class_permission_name:
                from superset.mcp_service.auth import (
                    CLASS_PERMISSION_ATTR,
                    METHOD_PERMISSION_ATTR,
                )

                setattr(func, CLASS_PERMISSION_ATTR, class_permission_name)
                setattr(func, METHOD_PERMISSION_ATTR, actual_method)

            # Conditionally apply authentication wrapper
            if protect:
                from superset.mcp_service.auth import mcp_auth_hook

                # Pass the registered (extension-prefixed) name so call-time
                # checks keyed on tool identity cannot be confused by an
                # extension tool that shares a base name with a host tool.
                wrapped_func = mcp_auth_hook(func, tool_name=tool_name)
            else:
                wrapped_func = func

            from fastmcp.tools import Tool

            tool_options: dict[str, Any] = {
                "name": tool_name,
                "description": tool_description,
                "tags": tool_tags,
                "annotations": annotations,
            }
            # Extension tools keep FastMCP's schema behavior because their
            # serializers are extension-owned and cannot be assumed to follow
            # Superset's validation-schema-as-output-superset convention.
            if context_type == "host" and (
                output_schema := _native_tool_output_schema(wrapped_func)
            ):
                tool_options["output_schema"] = output_schema

            tool = Tool.from_function(wrapped_func, **tool_options)

            protected_status = "protected" if protect else "public"
            if replaces is not None and original_profile is not None:
                _mark_registered(_REPLACES_TOOL_ATTR, replaces, func, wrapped_func)
                if not _swap_in_replacement(
                    mcp,
                    tool,
                    func,
                    replaces,
                    original_profile,
                    original_function_name,
                ):
                    return wrapped_func
                logger.warning(
                    "Replaced MCP tool %s with %s from extension %s (%s, %s)",
                    tool_name,
                    _function_identity(func),
                    _current_extension_id(),
                    protected_status,
                    context_type,
                )
                return wrapped_func

            mcp.add_tool(tool)
            _mark_registered(_REGISTERED_TOOL_ATTR, tool_name, func, wrapped_func)
            logger.info(
                "Registered MCP tool: %s (%s, %s)",
                tool_name,
                protected_status,
                context_type,
            )
            return wrapped_func

        except Exception as e:
            # Fail-fast: don't silently serve unprotected tools. Returning the
            # unwrapped function here would bypass mcp_auth_hook, leaving the
            # tool exposed without auth or context isolation (see #39395).
            logger.error("Failed to register MCP tool %s: %s", name or func.__name__, e)
            raise

    # If called as @tool (without parentheses)
    if callable(func_or_name):
        return decorator(func_or_name)

    # If called as @tool() or @tool(name="...")
    # func_or_name would be the name parameter or None
    actual_name = func_or_name if isinstance(func_or_name, str) else name

    def parameterized_decorator(func: F) -> Callable[..., Any]:
        # Use the actual_name if provided via func_or_name
        nonlocal name
        if actual_name is not None:
            name = actual_name
        return decorator(func)

    return parameterized_decorator


def create_prompt_decorator(
    func_or_name: str | Callable[..., Any] | None = None,
    *,
    name: Optional[str] = None,
    title: Optional[str] = None,
    description: Optional[str] = None,
    tags: Optional[set[str]] = None,
    protect: bool = True,
) -> Callable[..., Any]:
    """
    Create the concrete MCP prompt decorator implementation.

    This combines FastMCP prompt registration with optional Superset authentication,
    replacing the need for separate @mcp.prompt and @mcp_auth_hook decorators.

    Supports both @prompt and @prompt(...) syntax.

    Args:
        func_or_name: When used as @prompt, this will be the function.
                     When used as @prompt("name"), this will be the name.
        name: Prompt name (defaults to function name)
        title: Prompt title (defaults to function name)
        description: Prompt description (defaults to function docstring)
        tags: Set of tags for categorization
        protect: Whether to apply Superset authentication (defaults to True)

    Returns:
        Decorator that registers and wraps the prompt with optional authentication,
        or the wrapped function when used without parentheses. Protected handlers
        are async even when the original function is synchronous.
    """

    def decorator(func: F) -> Callable[..., Any]:
        # Skip registration when the MCP service app is not loaded in this
        # process, so applying @prompt never imports the heavy host-tool stack
        # (see the module-level note on _MCP_SERVICE_APP_MODULE).
        if not _mcp_host_tools_loaded():
            _warn_skipped_registration("prompt", name or func.__name__)
            return func

        try:
            # Import here to avoid circular imports
            from superset.mcp_service.app import mcp

            # Use provided values or extract from function
            base_prompt_name = name or func.__name__
            prompt_title = title or func.__name__
            prompt_description = (
                description or func.__doc__ or f"Prompt: {base_prompt_name}"
            )
            prompt_tags = tags or set()

            # Get prefixed ID based on ambient context
            prompt_name, context_type = _get_prefixed_id_with_context(base_prompt_name)

            # Conditionally apply authentication wrapper
            if protect:
                from superset.mcp_service.auth import mcp_auth_hook

                wrapped_func = mcp_auth_hook(func)
            else:
                wrapped_func = func

            # Register prompt with FastMCP using the same pattern as existing code
            mcp.prompt(
                name=prompt_name,
                title=prompt_title,
                description=prompt_description,
                tags=prompt_tags,
            )(wrapped_func)

            protected_status = "protected" if protect else "public"
            logger.info(
                "Registered MCP prompt: %s (%s, %s)",
                prompt_name,
                protected_status,
                context_type,
            )
            return wrapped_func

        except Exception as e:
            # Fail-fast: don't silently serve unprotected prompts. Returning
            # the unwrapped function here would bypass mcp_auth_hook, leaving
            # the prompt exposed without auth or context isolation (see
            # #39395 — same invariant as create_tool_decorator).
            logger.error(
                "Failed to register MCP prompt %s: %s", name or func.__name__, e
            )
            raise

    # If called as @prompt (without parentheses)
    if callable(func_or_name):
        return decorator(func_or_name)

    # If called as @prompt() or @prompt(name="...")
    # func_or_name would be the name parameter or None
    actual_name = func_or_name if isinstance(func_or_name, str) else name

    def parameterized_decorator(func: F) -> Callable[..., Any]:
        # Use the actual_name if provided via name_or_fn
        nonlocal name
        if actual_name is not None:
            name = actual_name
        return decorator(func)

    return parameterized_decorator


def initialize_core_mcp_decorators() -> None:
    """
    Replace the abstract MCP decorators in ``superset_core.mcp.decorators`` with
    concrete host implementations.

    This must run in *every* process that may import extensions -- not only those
    that serve MCP. Extensions can apply ``@tool``/``@prompt`` at import time, and
    the abstract decorators raise ``NotImplementedError`` until they are replaced
    here, so skipping this step would break such extensions at import. It is
    comparatively cheap: it does not import the MCP service app or register any
    host tools (see ``initialize_core_mcp_host_tools`` for that). The concrete
    decorators it installs are also lazy -- applying ``@tool``/``@prompt`` only
    registers (and imports the service app) in processes where the host tools are
    already loaded, so extensions stay import-safe without pulling in the
    host-tool stack when it is disabled.
    """
    import superset_core.mcp.decorators

    if not _fastmcp_available():
        logger.info(
            "fastmcp is not installed, skipping MCP initialization. "
            "Install it with: pip install 'apache-superset[fastmcp]'"
        )
        return

    # Replace the abstract decorators with concrete implementations
    superset_core.mcp.decorators.tool = create_tool_decorator
    superset_core.mcp.decorators.prompt = create_prompt_decorator

    logger.info("MCP dependency injection initialized successfully")


def initialize_core_mcp_host_tools() -> None:
    """
    Import the MCP service app so that all host tools are registered BEFORE
    extension loading.

    This carries a real per-process memory cost -- it imports the MCP service app
    and every host tool module -- and is only needed in processes that actually
    serve MCP (the web app and the standalone MCP service). Deployments gate it
    off (``CORE_MCP_HOST_TOOLS_ENABLED = False``) for processes that never serve
    MCP, e.g. Celery workers.

    Like ``initialize_core_mcp_decorators``, this is a quiet no-op when the
    optional ``fastmcp`` dependency is not installed, since the service app
    cannot be imported without it.
    """
    if not _fastmcp_available():
        logger.debug("fastmcp is not installed, skipping MCP host tool registration")
        return

    try:
        # Import MCP service app to register host tools BEFORE extension loading
        # This prevents host tools from being registered during extension context
        from superset.mcp_service import app  # noqa: F401

        logger.info("MCP service app imported - host tools registered")
    except Exception as e:
        logger.error("Failed to register MCP host tools: %s", e)


def initialize_core_mcp_dependencies() -> None:
    """
    Initialize MCP dependency injection by replacing abstract functions
    in superset_core.mcp.decorators with concrete implementations, then registering the
    host tools.

    Kept for backwards compatibility and callers that want the full MCP setup in a
    single call. Processes that must avoid the host-tool import cost should instead
    call ``initialize_core_mcp_decorators`` unconditionally and gate
    ``initialize_core_mcp_host_tools`` on ``CORE_MCP_HOST_TOOLS_ENABLED`` (see
    ``SupersetAppInitializer.init_core_dependencies``).
    """
    initialize_core_mcp_decorators()
    initialize_core_mcp_host_tools()

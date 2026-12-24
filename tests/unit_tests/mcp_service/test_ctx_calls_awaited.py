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

"""Every call to an async FastMCP ``Context`` method must be awaited.

``Context.info`` and its siblings are coroutine functions. Called without
``await`` (for example from a sync tool) they only build a coroutine that is
never run: the client gets no log message, and Python emits a
``RuntimeWarning: coroutine ... was never awaited``.
"""

import ast
import inspect
from pathlib import Path

from fastmcp import Context

import superset.mcp_service as mcp_service_pkg

ASYNC_CONTEXT_METHODS: frozenset[str] = frozenset(
    name
    for name, member in inspect.getmembers(Context)
    if inspect.iscoroutinefunction(member) and not name.startswith("_")
)

FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


def _context_param_names(func: FunctionNode) -> set[str]:
    """Names bound to a FastMCP ``Context`` in ``func``'s signature."""
    names = {"ctx"}
    args = func.args
    for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs]:
        if arg.annotation is not None and ast.unparse(arg.annotation).endswith(
            "Context"
        ):
            names.add(arg.arg)
    return names


def _context_calls(tree: ast.AST) -> list[tuple[FunctionNode, ast.Call, bool]]:
    """Return ``(enclosing function, call, awaited)`` for each async ctx call."""
    parents: dict[ast.AST, ast.AST] = {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }
    found: list[tuple[FunctionNode, ast.Call, bool]] = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ASYNC_CONTEXT_METHODS
            and isinstance(node.func.value, ast.Name)
        ):
            continue
        enclosing: ast.AST | None = parents.get(node)
        while enclosing is not None and not isinstance(enclosing, FunctionNode):
            enclosing = parents.get(enclosing)
        if enclosing is None:
            continue
        if node.func.value.id not in _context_param_names(enclosing):
            continue
        found.append((enclosing, node, isinstance(parents.get(node), ast.Await)))
    return found


def test_async_context_methods_are_known() -> None:
    """Guard the scan against a FastMCP upgrade that makes logging sync."""
    assert {"info", "debug", "warning", "error", "report_progress"} <= (
        ASYNC_CONTEXT_METHODS
    )


def test_every_context_call_in_mcp_service_is_awaited() -> None:
    """No module under ``superset/mcp_service`` drops a ctx coroutine."""
    package_root = Path(mcp_service_pkg.__file__).parent
    offenders: list[str] = []
    for path in sorted(package_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for func, call, awaited in _context_calls(tree):
            if not awaited:
                rel = path.relative_to(package_root.parent.parent)
                offenders.append(
                    f"{rel}:{call.lineno} {ast.unparse(call.func)}() in "
                    f"{'async' if isinstance(func, ast.AsyncFunctionDef) else 'sync'}"
                    f" {func.name}()"
                )
    assert not offenders, "Un-awaited async Context calls:\n" + "\n".join(offenders)


def _decorator_name(decorator: ast.expr) -> str:
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    return ast.unparse(target)


def test_tools_that_call_context_are_coroutine_functions() -> None:
    """A tool that logs through ctx must be ``async def`` so it can await.

    Checked on the source definitions: the registered tool is always an async
    worker wrapper (see ``mcp_auth_hook``), so it hides whether the tool body
    itself is a coroutine function.
    """
    package_root = Path(mcp_service_pkg.__file__).parent
    checked: set[str] = set()
    sync_tools: list[str] = []
    for path in sorted(package_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, FunctionNode) or not any(
                _decorator_name(d) == "tool" for d in node.decorator_list
            ):
                continue
            if not any(func is node for func, _, _ in _context_calls(node)):
                continue
            checked.add(node.name)
            if not isinstance(node, ast.AsyncFunctionDef):
                sync_tools.append(f"{path.relative_to(package_root)}:{node.name}")

    # Fails loudly if discovery breaks instead of passing vacuously.
    assert {
        "manage_dashboard_certification",
        "manage_dashboard_owners",
        "manage_dashboard_roles",
        "update_dashboard",
    } <= checked
    assert not sync_tools, (
        f"Tools calling async ctx methods but not async: {sync_tools}"
    )

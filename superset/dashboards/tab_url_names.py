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
Readable tab names for the dashboard ``active_tabs`` URL param.

Every tab has a URL name, stored in ``meta.urlName`` or derived from its
title. A URL name is unique among the tabs that share the same enclosing tab,
so a nested tab is addressed by the path of URL names from the outermost tab,
e.g. ``regions/emea``. Several paths are joined with commas. Tab IDs are
accepted as well.

The same rules are implemented in
``superset-frontend/src/dashboard/util/tabUrlNames.ts``. Both test suites run
the shared cases in ``tabUrlNamesCases.json`` next to it, so a rule changed on
one side only fails the other side's tests.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeGuard
from urllib.parse import quote

ACTIVE_TABS_PARAM = "active_tabs"
TAB_URL_NAME_MAX_LENGTH = 64
TAB_PATH_SEPARATOR = "/"
TAB_ENTRY_SEPARATOR = ","
DEFAULT_TAB_URL_NAME = "tab"
ROOT_ID = "ROOT_ID"
TAB_TYPE = "TAB"

_URL_NAME_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


@dataclass
class TabTree:
    """Tabs reachable from the root, in layout (depth-first) order."""

    order: list[str] = field(default_factory=list)
    # ID of the nearest enclosing tab, or None for outermost tabs
    scope_of: dict[str, str | None] = field(default_factory=dict)


@dataclass
class ResolvedActiveTabs:
    """Resolved tab IDs and URL entries that could not be fully matched."""

    tab_ids: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)


def slugify_title(title: Any) -> str:
    """Turn a title into lowercase ASCII letters and digits joined by hyphens."""
    text = title if isinstance(title, str) else ""
    ascii_text = (
        unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    )
    slug = _NON_ALNUM.sub("-", ascii_text.lower()).strip("-")
    return slug[:TAB_URL_NAME_MAX_LENGTH].rstrip("-")


def slugify_tab_title(title: Any) -> str:
    """Turn a tab title into a URL name."""
    return slugify_title(title) or DEFAULT_TAB_URL_NAME


def is_valid_tab_url_name(name: Any) -> TypeGuard[str]:
    """Check the format and length of a stored URL name."""
    return (
        isinstance(name, str)
        and len(name) <= TAB_URL_NAME_MAX_LENGTH
        and bool(_URL_NAME_PATTERN.fullmatch(name))
    )


def _meta(node: Any) -> Mapping[str, Any]:
    meta = node.get("meta") if isinstance(node, Mapping) else None
    return meta if isinstance(meta, Mapping) else {}


def get_tab_tree(position: Mapping[str, Any]) -> TabTree:
    """Find reachable tabs and their nearest enclosing tab without following cycles."""
    tree = TabTree()
    visited: set[str] = set()
    stack: list[tuple[str, str | None]] = [(ROOT_ID, None)]
    while stack:
        node_id, scope = stack.pop()
        node = position.get(node_id)
        if node_id in visited or not isinstance(node, Mapping):
            continue
        visited.add(node_id)
        child_scope = scope
        if node.get("type") == TAB_TYPE:
            tree.order.append(node_id)
            tree.scope_of[node_id] = scope
            child_scope = node_id
        children = node.get("children")
        if isinstance(children, list):
            for child_id in reversed(children):
                if isinstance(child_id, str):
                    stack.append((child_id, child_scope))
    return tree


def _claim_name(base: str, taken: set[str]) -> str:
    name = base
    suffix = 2
    while name in taken:
        ending = f"-{suffix}"
        name = f"{base[: TAB_URL_NAME_MAX_LENGTH - len(ending)].rstrip('-')}{ending}"
        suffix += 1
    taken.add(name)
    return name


def get_tab_url_names(
    position: Mapping[str, Any], tree: TabTree | None = None
) -> dict[str, str]:
    """
    Return the URL name of every tab reachable from the root. Stored names are
    claimed first, in layout order; other tabs get a name derived from their
    title. Clashes within the same enclosing tab get a numeric suffix.
    """
    tree = tree or get_tab_tree(position)
    taken: dict[str | None, set[str]] = {}
    names: dict[str, str] = {}
    for tab_id in tree.order:
        stored = _meta(position.get(tab_id)).get("urlName")
        if is_valid_tab_url_name(stored):
            scope_taken = taken.setdefault(tree.scope_of[tab_id], set())
            names[tab_id] = _claim_name(stored, scope_taken)
    # Historical names must not be reused by a new tab.
    for tab_id in tree.order:
        taken.setdefault(tree.scope_of[tab_id], set()).update(
            _previous_url_names(position.get(tab_id))
        )
    for tab_id in tree.order:
        if tab_id not in names:
            scope_taken = taken.setdefault(tree.scope_of[tab_id], set())
            title = _meta(position.get(tab_id)).get("text")
            names[tab_id] = _claim_name(slugify_tab_title(title), scope_taken)
    return names


def get_tab_path_ids(tree: TabTree, tab_id: str) -> list[str]:
    """Return the IDs of the tab and every tab enclosing it, outermost first."""
    if tab_id not in tree.scope_of:
        return []
    path: list[str] = []
    current: str | None = tab_id
    while current and current not in path:
        path.insert(0, current)
        current = tree.scope_of.get(current)
    return path


def get_tab_url_paths(position: Mapping[str, Any]) -> dict[str, str]:
    """Return the URL path (e.g. ``regions/emea``) of every tab."""
    tree = get_tab_tree(position)
    names = get_tab_url_names(position, tree)
    return {
        tab_id: TAB_PATH_SEPARATOR.join(
            names[path_id] for path_id in get_tab_path_ids(tree, tab_id)
        )
        for tab_id in tree.order
    }


def get_active_leaf_tabs(
    position: Mapping[str, Any], active_tabs: list[str] | None
) -> list[str]:
    """
    Return the active tabs on screen that enclose no other active tab: a tab
    is on screen when it and every tab enclosing it are active.
    """
    active = set(active_tabs or [])
    tree = get_tab_tree(position)
    visible = [
        tab_id
        for tab_id in tree.order
        if all(path_id in active for path_id in get_tab_path_ids(tree, tab_id))
    ]
    enclosing = {tree.scope_of[tab_id] for tab_id in visible}
    return [tab_id for tab_id in visible if tab_id not in enclosing]


def build_active_tabs_param(
    position: Mapping[str, Any], active_tabs: list[str] | None
) -> str | None:
    """
    Return the readable ``active_tabs`` value for the given active tab IDs, or
    None when no tab is on screen.
    """
    paths = get_tab_url_paths(position)
    entries = [paths[tab_id] for tab_id in get_active_leaf_tabs(position, active_tabs)]
    return TAB_ENTRY_SEPARATOR.join(entries) if entries else None


def _previous_url_names(node: Any) -> list[str]:
    names = _meta(node).get("previousUrlNames")
    if not isinstance(names, list):
        return []
    return [name for name in names if is_valid_tab_url_name(name)]


def _find_in_scope(
    position: Mapping[str, Any],
    tree: TabTree,
    names: dict[str, str],
    scope: str | None,
    segment: str,
) -> str | None:
    """Find the tab in ``scope`` with this ID, URL name, or previous URL name."""
    candidates = [tab_id for tab_id in tree.order if tree.scope_of[tab_id] == scope]
    lower = segment.lower()
    for matches in (
        lambda tab_id: tab_id == segment,
        lambda tab_id: names[tab_id] == lower,
        lambda tab_id: lower in _previous_url_names(position.get(tab_id)),
    ):
        for tab_id in candidates:
            if matches(tab_id):
                return tab_id
    return None


def _expand_tab_ids(
    position: Mapping[str, Any],
    tree: TabTree,
    tab_ids: list[str],
    direct_ids: set[str],
) -> list[str]:
    """Add ancestors of direct IDs without overriding explicit tab selections."""
    # Old permalinks can retain off-screen nested IDs. Inferred ancestors must
    # not displace explicit selections in the same Tabs component.
    explicit_ids = set(tab_ids)
    blocked_ancestors: set[str] = set()
    for node in position.values():
        children = node.get("children") if isinstance(node, Mapping) else None
        if isinstance(children, list) and any(
            isinstance(child, str) and child in explicit_ids for child in children
        ):
            blocked_ancestors.update(
                child
                for child in children
                if isinstance(child, str) and child not in explicit_ids
            )
    expanded: dict[str, None] = {}
    for tab_id in tab_ids:
        path = get_tab_path_ids(tree, tab_id) if tab_id in direct_ids else []
        for path_id in path or [tab_id]:
            if path_id == tab_id or path_id not in blocked_ancestors:
                expanded[path_id] = None
    return list(expanded)


def resolve_active_tabs(
    position: Mapping[str, Any], entries: Sequence[object]
) -> ResolvedActiveTabs:
    """
    Resolve ``active_tabs`` entries, each a tab ID or a path of tab URL names
    (current or previous), to tab IDs. A path whose tail no longer exists still
    keeps the tabs it could resolve.
    """
    tree = get_tab_tree(position)
    names = get_tab_url_names(position, tree)
    result = ResolvedActiveTabs()
    direct_ids: set[str] = set()

    def add(tab_id: str) -> None:
        if tab_id not in result.tab_ids:
            result.tab_ids.append(tab_id)

    for entry in entries:
        if not isinstance(entry, str) or not entry.strip():
            continue
        node = position.get(entry)
        if isinstance(node, Mapping) and node.get("type") == TAB_TYPE:
            direct_ids.add(entry)
            add(entry)
            continue
        scope: str | None = None
        for segment in entry.split(TAB_PATH_SEPARATOR):
            match = _find_in_scope(position, tree, names, scope, segment.strip())
            if match is None:
                result.unresolved.append(entry)
                break
            add(match)
            scope = match
    result.tab_ids = _expand_tab_ids(position, tree, result.tab_ids, direct_ids)
    return result


def parse_active_tabs_param(value: str | None) -> list[str]:
    """Split an ``active_tabs`` value into its entries."""
    return [
        entry.strip()
        for entry in (value or "").split(TAB_ENTRY_SEPARATOR)
        if entry.strip()
    ]


def build_tab_url(dashboard_url: str, tab_path: str) -> str:
    """Return the dashboard URL that opens on the tab at ``tab_path``."""
    separator = "&" if "?" in dashboard_url else "?"
    value = quote(tab_path, safe=TAB_PATH_SEPARATOR + TAB_ENTRY_SEPARATOR)
    return f"{dashboard_url}{separator}{ACTIVE_TABS_PARAM}={value}"

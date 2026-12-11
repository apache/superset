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
Shared layout-placement helpers for MCP tools that insert new components
into a dashboard's ``position_json`` tree.

Extracted from ``add_chart_to_existing_dashboard`` so that other
layout-mutating tools (e.g. ``manage_dashboard_markdown``) can resolve the
same GRID/TABS insertion target and scaffold the same GRID/ROOT structure
without duplicating the tab-matching logic.
"""

import re
from collections import deque
from typing import Any, Dict, TYPE_CHECKING

from superset.mcp_service.dashboard.constants import (
    generate_id,
    GRID_COLUMN_COUNT,
)

if TYPE_CHECKING:
    from superset.mcp_service.dashboard.schemas import DashboardComponentPlacement

# Astral-plane emoji blocks (above the Basic Multilingual Plane). Built via
# chr() rather than literal \U escapes in the character class: some regex
# linters misparse an 8-hex-digit \U escape inside a string literal as its
# individual characters rather than the single code point it resolves to,
# which makes an intentional block range look like an overly broad one.
_EMOJI_ASTRAL_RANGES = (
    (0x1F300, 0x1F5FF),  # Misc Symbols and Pictographs
    (0x1F600, 0x1F64F),  # Emoticons
    (0x1F680, 0x1F6FF),  # Transport and Map Symbols
    (0x1F900, 0x1F9FF),  # Supplemental Symbols and Pictographs
    (0x1FA70, 0x1FAFF),  # Symbols and Pictographs Extended-A
)

# Compiled regex for stripping common emoji Unicode ranges from tab text.
# Uses specific Unicode blocks to avoid overly permissive ranges.
_EMOJI_RE = re.compile(
    "["
    + "".join(f"{chr(lo)}-{chr(hi)}" for lo, hi in _EMOJI_ASTRAL_RANGES)
    + "☀-⛿"  # Misc Symbols
    "✀-➿"  # Dingbats
    "︀-️"  # Variation Selectors
    "‍"  # Zero-width joiner
    "]+"
)


# Container types that should be deleted once they have no children left.
# TAB/TABS/GRID/ROOT containers are intentionally kept even when empty —
# deleting a TAB would silently change the dashboard's visible structure.
_PRUNABLE_TYPES = ("ROW", "COLUMN")


def find_parent_key(layout: Dict[str, Any], component_key: str) -> str | None:
    """Find the component whose children list contains *component_key*.

    The reverse lookup scans children lists instead of trusting the
    ``parents`` metadata on the node, which can be stale in hand-edited or
    programmatically generated layouts.
    """
    for key, node in layout.items():
        if not isinstance(node, dict):
            continue
        children = node.get("children")
        if isinstance(children, list) and component_key in children:
            return key
    return None


def remove_component_and_prune(
    layout: Dict[str, Any],
    component_key: str,
    *,
    keep_containers: set[str] | None = None,
) -> list[str]:
    """Remove *component_key* from the layout and prune empty containers.

    Walks up the parent chain deleting ROW/COLUMN containers that become
    empty as a result of the removal, so no orphaned wrapper nodes are left
    behind. ``keep_containers`` protects a move's destination when it is
    also the source's sole wrapper. Returns the removed layout keys.
    """
    removed: list[str] = []
    parent_key = find_parent_key(layout, component_key)

    layout.pop(component_key, None)
    removed.append(component_key)

    child_key = component_key
    while parent_key is not None:
        parent = layout.get(parent_key)
        if not isinstance(parent, dict):
            break
        children = parent.get("children")
        if isinstance(children, list):
            parent["children"] = [c for c in children if c != child_key]
        if (
            parent.get("type") in _PRUNABLE_TYPES
            and not parent.get("children")
            and parent_key not in (keep_containers or set())
        ):
            grandparent_key = find_parent_key(layout, parent_key)
            layout.pop(parent_key, None)
            removed.append(parent_key)
            child_key = parent_key
            parent_key = grandparent_key
        else:
            break

    return removed


def find_next_row_position(layout: Dict[str, Any]) -> str:
    """
    Generate a unique ROW ID for a new row in the dashboard layout.

    Uses UUID-based IDs (e.g. ``ROW-a1b2c3d4``) instead of numeric indices
    so that the IDs are compatible with real dashboard layouts that use
    nanoid-style identifiers.

    Returns:
        A new unique ROW ID string.
    """
    row_key = generate_id("ROW")
    # Ensure uniqueness (extremely unlikely collision, but safe)
    while row_key in layout:
        row_key = generate_id("ROW")
    return row_key


def _normalize_tab_text(text: str | None) -> str:
    """Strip emoji and extra whitespace from tab text for flexible matching."""
    if not text:
        return ""
    cleaned = _EMOJI_RE.sub("", text)
    return cleaned.strip().lower()


def _match_tab_in_children(
    layout: Dict[str, Any],
    tabs_children: list[str],
    target_tab: str,
) -> str | None:
    """Search tabs_children for a tab matching target_tab by ID or name.

    Matching is flexible: exact ID match, exact text match, or
    case-insensitive text match after stripping emoji characters.
    """
    target_normalized = _normalize_tab_text(target_tab)
    for tab_id in tabs_children:
        tab = layout.get(tab_id)
        if not tab or tab.get("type") != "TAB":
            continue
        tab_text = (tab.get("meta") or {}).get("text", "")
        # Exact match on ID or text
        if target_tab in (tab_id, tab_text):
            return tab_id
        # Flexible match: case-insensitive, emoji-stripped
        if target_normalized and _normalize_tab_text(tab_text) == target_normalized:
            return tab_id
    return None


def _collect_tabs_groups(
    layout: Dict[str, Any], *, include_nested: bool = True
) -> list[list[str]]:
    """Collect reachable TABS groups, with ROOT/GRID groups taking precedence.

    Traverse children rather than trusting parent metadata. The non-recursive
    mode preserves the default insertion target for callers without target_tab.
    """
    groups: list[list[str]] = []
    pending = deque(["ROOT_ID", "GRID_ID"])
    visited: set[str] = set()
    collected: set[str] = set()
    while pending:
        parent_key = pending.popleft()
        if parent_key in visited:
            continue
        visited.add(parent_key)
        parent = layout.get(parent_key)
        if not isinstance(parent, dict):
            continue
        for child_id in parent.get("children", []):
            child = layout.get(child_id)
            if not isinstance(child, dict):
                continue
            if include_nested:
                pending.append(child_id)
            if child.get("type") == "TABS" and child_id not in collected:
                collected.add(child_id)
                tabs_children = child.get("children", [])
                if tabs_children:
                    groups.append(tabs_children)
    return groups


def _first_tab_from_groups(
    layout: Dict[str, Any], groups: list[list[str]]
) -> str | None:
    """Return the first valid TAB ID from the collected groups."""
    for tabs_children in groups:
        first_tab_id = tabs_children[0]
        first_tab = layout.get(first_tab_id)
        if first_tab and first_tab.get("type") == "TAB":
            return first_tab_id
    return None


def collect_available_tab_names(layout: Dict[str, Any]) -> list[str]:
    """Collect display entries (label + component ID) for all TAB components.

    Always includes the component ID so callers can retry unambiguously even
    when multiple tabs share the same display name or a label is blank.
    """
    entries: list[str] = []
    for tabs_children in _collect_tabs_groups(layout):
        for tab_id in tabs_children:
            tab = layout.get(tab_id)
            if not tab or tab.get("type") != "TAB":
                continue
            text = (tab.get("meta") or {}).get("text", "")
            entries.append(f"{text} ({tab_id})" if text else tab_id)
    return entries


def find_tab_insert_target(
    layout: Dict[str, Any], target_tab: str | None = None
) -> str | None:
    """
    Detect if the dashboard uses tabs and return the appropriate tab's ID.

    When *target_tab* is ``None`` the function returns the first TAB child so
    that new rows are placed inside the tab structure rather than directly
    under ``GRID_ID``.

    When *target_tab* is provided the function tries to match it against tab
    ``meta.text`` (display name) or the raw component ID.  If no match is
    found ``None`` is returned — the caller is responsible for surfacing an
    error rather than silently placing the chart in the wrong tab.

    Returns:
        The ID of the matched (or first) TAB component, or ``None``.
    """
    groups = _collect_tabs_groups(layout, include_nested=target_tab is not None)

    if target_tab is not None:
        for tabs_children in groups:
            matched = _match_tab_in_children(layout, tabs_children, target_tab)
            if matched:
                return matched
        # target_tab specified but not found — signal mismatch to the caller.
        return None

    return _first_tab_from_groups(layout, groups)


def ensure_layout_structure(
    layout: Dict[str, Any], component_key: str, parent_id: str
) -> None:
    """
    Ensure the dashboard layout has proper GRID and ROOT structure,
    and add the new component to the correct parent container.

    Args:
        layout: The mutable layout dict to update.
        component_key: The top-level component ID to insert (a ROW, or a
            GRID/TAB-level component such as HEADER or DIVIDER).
        parent_id: The container to add the component to (GRID_ID or a TAB ID).
    """
    # Ensure GRID structure exists
    if "GRID_ID" not in layout:
        layout["GRID_ID"] = {
            "children": [],
            "id": "GRID_ID",
            "parents": ["ROOT_ID"],
            "type": "GRID",
        }

    # Add the component to the target parent container
    if parent := layout.get(parent_id):
        if "children" not in parent:
            parent["children"] = []
        parent["children"].append(component_key)
    else:
        # Fallback: add to GRID_ID
        if "children" not in layout["GRID_ID"]:
            layout["GRID_ID"]["children"] = []
        layout["GRID_ID"]["children"].append(component_key)

    # Update ROOT_ID if it exists, or create it
    if "ROOT_ID" in layout:
        if "children" not in layout["ROOT_ID"]:
            layout["ROOT_ID"]["children"] = []
        # Only add GRID_ID to ROOT_ID when TABS are not already a direct
        # child of ROOT_ID.  Real Superset dashboards with tabs place a
        # TABS container directly under ROOT_ID (ROOT_ID → TABS → TABs).
        # Adding GRID_ID as a sibling of TABS confuses the frontend layout
        # engine and makes charts invisible.
        root_children = layout["ROOT_ID"]["children"]
        has_tabs_under_root = any(
            layout.get(c, {}).get("type") == "TABS" for c in root_children
        )
        if not has_tabs_under_root and "GRID_ID" not in root_children:
            root_children.append("GRID_ID")
    else:
        # Create ROOT_ID if it doesn't exist
        layout["ROOT_ID"] = {
            "children": ["GRID_ID"],
            "id": "ROOT_ID",
            "type": "ROOT",
        }

    # Ensure dashboard version
    if "DASHBOARD_VERSION_KEY" not in layout:
        layout["DASHBOARD_VERSION_KEY"] = "v2"


COMPONENT_TYPES = frozenset({"CHART", "MARKDOWN", "HEADER", "DIVIDER"})


class ComponentPlacementError(ValueError):
    """A component destination cannot be represented by the layout tree."""


def describe_layout_components(layout: Dict[str, Any]) -> list[Dict[str, Any]]:
    """List reachable rendered components using edges, never stale parents metadata.

    The reserved HEADER_ID is dashboard title metadata, not a rendered tile.
    A visited set also makes discovery safe for malformed legacy layouts.
    """
    result: list[Dict[str, Any]] = []
    pending: list[tuple[str, list[str], int]] = [("ROOT_ID", [], 0)]
    visited: set[str] = set()
    while pending:
        key, ancestors, index = pending.pop()
        if key in visited:
            continue
        visited.add(key)
        node = layout.get(key)
        if not isinstance(node, dict):
            continue
        node_type = node.get("type")
        if isinstance(node_type, str) and node_type in COMPONENT_TYPES:
            context = {
                layout[ancestor]["type"]: ancestor
                for ancestor in ancestors
                if isinstance(layout[ancestor].get("type"), str)
            }
            tab_id, row_id = context.get("TAB"), context.get("ROW")
            row_parent = find_parent_key(layout, row_id) if row_id else None
            meta = node.get("meta")
            if not isinstance(meta, dict):
                meta = {}
            tab_meta = layout[tab_id].get("meta") if tab_id else None
            tab_text = tab_meta.get("text") if isinstance(tab_meta, dict) else None
            text = meta.get("code") if node_type == "MARKDOWN" else meta.get("text")
            result.append(
                {
                    "id": key,
                    "type": node_type,
                    "tab_id": tab_id,
                    "tab_name": tab_text if isinstance(tab_text, str) else None,
                    "row_id": row_id,
                    "row_index": layout[row_parent]["children"].index(row_id)
                    if row_parent
                    else index,
                    "column_id": context.get("COLUMN"),
                    "parent_id": ancestors[-1] if ancestors else None,
                    "column_index": index,
                    "width": grid_units(meta.get("width")),
                    "height": grid_units(meta.get("height")),
                    "text": text[:200] if isinstance(text, str) else None,
                    "text_truncated": isinstance(text, str) and len(text) > 200,
                }
            )
        children = node.get("children", [])
        if isinstance(children, list):
            pending.extend(
                (child, [*ancestors, key], child_index)
                for child_index, child in reversed(list(enumerate(children)))
                if isinstance(child, str)
            )
    return result


def _enclosing_section(layout: Dict[str, Any], key: str) -> str | None:
    """Find the nearest enclosing TAB or GRID through children edges."""
    while key:
        if layout[key]["type"] in {"TAB", "GRID"}:
            return key
        key = find_parent_key(layout, key) or ""
    return None


def _placement_section(layout: Dict[str, Any], target_tab: str | None) -> str:
    """Resolve an explicit tab/grid selector, or the default insertion target."""
    if target_tab == "GRID_ID":
        # A ROOT -> TABS dashboard has no reachable untabbed grid.
        if "GRID_ID" not in layout or find_parent_key(layout, "GRID_ID") is None:
            raise ComponentPlacementError(
                "Dashboard has no reachable untabbed GRID_ID."
            )
        return "GRID_ID"
    tab = find_tab_insert_target(layout, target_tab)
    if target_tab is not None and tab is None:
        available = collect_available_tab_names(layout)
        raise ComponentPlacementError(
            f"Tab '{target_tab}' not found. "
            f"Available tabs: {', '.join(available) or 'none'}."
        )
    return tab or "GRID_ID"


def grid_units(value: Any) -> int | None:
    """Parse stored grid units: ints, integral floats and integer strings."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def component_width(layout: Dict[str, Any], component_id: str, default: int = 0) -> int:
    """Read a grid width without allowing malformed metadata into arithmetic.

    Mirrors the frontend's ``meta.width || default``: a missing or zero width
    falls back to ``default``, which is 0 when summing a row (as the
    frontend's width sums do) and the parent's capacity for a COLUMN.
    """
    raw = (layout[component_id].get("meta") or {}).get("width")
    if raw is None:
        return default
    value = grid_units(raw)
    if value is None or not 0 <= value <= GRID_COLUMN_COUNT:
        raise ComponentPlacementError(f"Component '{component_id}' has invalid width.")
    return value or default


def _check_component_width(layout: Dict[str, Any], component_id: str) -> None:
    """Reject horizontal overflow in rows and their enclosing columns."""
    key = component_id
    while parent_id := find_parent_key(layout, key):
        parent = layout[parent_id]
        capacity = GRID_COLUMN_COUNT
        ancestor_id = find_parent_key(layout, parent_id)
        while ancestor_id:
            ancestor = layout[ancestor_id]
            if ancestor["type"] == "COLUMN":
                capacity = min(capacity, component_width(layout, ancestor_id, capacity))
            ancestor_id = find_parent_key(layout, ancestor_id)
        if parent["type"] == "ROW":
            width = sum(component_width(layout, child) for child in parent["children"])
        else:
            width = component_width(layout, key)
            if parent["type"] == "COLUMN":
                capacity = min(capacity, component_width(layout, parent_id, capacity))
        if width > capacity:
            raise ComponentPlacementError(
                f"Components in '{parent_id}' exceed available width "
                f"({capacity} columns)."
            )
        key = parent_id


def _insert_empty_row(layout: Dict[str, Any], parent_id: str, index: int) -> str:
    """Create a tile wrapper at a section's post-detachment child index."""
    row_id = find_next_row_position(layout)
    layout[row_id] = {
        "id": row_id,
        "type": "ROW",
        "children": [],
        "parents": [],
        "meta": {"background": "BACKGROUND_TRANSPARENT"},
    }
    ensure_layout_structure(layout, row_id, parent_id)
    children = layout[parent_id]["children"]
    children.remove(row_id)
    children.insert(index, row_id)
    return row_id


def place_layout_component(  # noqa: C901
    layout: Dict[str, Any], component_id: str, placement: "DashboardComponentPlacement"
) -> None:
    """Insert or move a leaf component, retaining identity, metadata and chart links.

    Coordinates refer to the destination after detachment. Existing ROW/COLUMN
    IDs stay stable even when moving their sole child within the same container.
    Callers validate the tree before entry and rebuild/validate it before saving.
    """
    node = layout.get(component_id)
    if (
        not node
        or node.get("type") not in COMPONENT_TYPES
        or component_id == "HEADER_ID"
    ):
        raise ComponentPlacementError(
            f"Unknown rendered component ID: '{component_id}'."
        )
    destination: str | None = None
    anchor: str | None = None
    band = node["type"] in {"HEADER", "DIVIDER"}
    if isinstance(placement.row, str):
        destination = placement.row
        if layout.get(destination, {}).get("type") not in {"ROW", "COLUMN"}:
            raise ComponentPlacementError(f"Unknown ROW or COLUMN ID: '{destination}'.")
        if band and layout[destination]["type"] == "ROW":
            raise ComponentPlacementError(
                "Headers/dividers cannot be placed in a ROW; "
                "use beside or an integer row."
            )
    elif placement.beside is not None:
        anchor = placement.beside
        if (
            anchor == component_id
            or layout.get(anchor, {}).get("type") not in COMPONENT_TYPES
            or anchor == "HEADER_ID"
        ):
            raise ComponentPlacementError(f"Invalid beside component ID: '{anchor}'.")
        destination = find_parent_key(layout, anchor)
        # Beside bands span the section, outside the anchor's ROW/COLUMN wrappers.
        while band and destination and layout[destination]["type"] in {"ROW", "COLUMN"}:
            anchor = destination
            destination = find_parent_key(layout, destination)
        if destination is None:
            raise ComponentPlacementError("Beside component has no parent container.")
    section: str | None
    if placement.target_tab is not None:
        section = _placement_section(layout, placement.target_tab)
    elif destination is not None:
        section = _enclosing_section(layout, destination)
    else:
        # Existing components retain their section; unlinked additions use
        # the default insertion target. Derive ancestry before detachment.
        section = _enclosing_section(layout, component_id) or _placement_section(
            layout, None
        )
    if (
        destination
        and placement.target_tab is not None
        and _enclosing_section(layout, destination) != section
    ):
        raise ComponentPlacementError(
            "Destination row/beside component is outside target_tab."
        )

    # Preserve a destination container when it is also the source's sole row.
    remove_component_and_prune(
        layout, component_id, keep_containers={destination} if destination else None
    )
    layout[component_id] = node
    if destination is None:
        assert section is not None
        children = layout.get(section, {}).get("children", [])
        row_index = placement.row if isinstance(placement.row, int) else len(children)
        if row_index > len(children):
            raise ComponentPlacementError("row index exceeds destination child count.")
        if not band:
            destination = _insert_empty_row(layout, section, row_index)
        else:
            ensure_layout_structure(layout, component_id, section)
            layout[section]["children"].remove(component_id)
            destination = section
            # A band's row selector addresses the top-level band position.
            if placement.row is not None and placement.column is not None:
                raise ComponentPlacementError(
                    "For bands specify row or column, not both."
                )
            if placement.column is None:
                layout[destination]["children"].insert(row_index, component_id)
                _check_component_width(layout, component_id)
                return
    elif not band and layout[destination]["type"] in {"TAB", "GRID"}:
        # Tiles beside a band must retain the frontend's row-wrapped shape.
        assert anchor is not None
        row_index = layout[destination]["children"].index(anchor) + (
            not placement.before
        )
        destination = _insert_empty_row(layout, destination, row_index)
        anchor = None
    children = layout[destination]["children"]
    index = (
        children.index(anchor) + (not placement.before) if anchor else placement.column
    )
    if index is None:
        index = len(children)
    if index > len(children):
        raise ComponentPlacementError("column index exceeds destination child count.")
    children.insert(index, component_id)
    _check_component_width(layout, component_id)

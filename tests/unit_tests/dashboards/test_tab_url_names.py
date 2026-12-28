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
"""Tests for the readable dashboard tab names used in ``active_tabs``."""

from typing import Any

import pytest

from superset.dashboards.tab_url_names import (
    build_active_tabs_param,
    build_tab_url,
    get_active_leaf_tabs,
    get_tab_url_names,
    get_tab_url_paths,
    is_valid_tab_url_name,
    parse_active_tabs_param,
    resolve_active_tabs,
    slugify_tab_title,
)


def _tab(
    text: Any = None, children: list[str] | None = None, **meta: Any
) -> dict[str, Any]:
    return {"type": "TAB", "meta": {"text": text, **meta}, "children": children or []}


def _position(**nodes: dict[str, Any]) -> dict[str, Any]:
    """Build a layout whose root holds the top-level tabs ``TABS-root``."""
    top = [node_id for node_id in nodes if node_id.startswith("TOP-")]
    return {
        "ROOT_ID": {"type": "ROOT", "children": ["TABS-root"]},
        "TABS-root": {"type": "TABS", "children": top},
        **nodes,
    }


@pytest.fixture
def nested() -> dict[str, Any]:
    """Two top-level tabs; ``Regions`` holds nested ``EMEA`` and ``Overview``."""
    return _position(
        **{
            "TOP-overview": _tab("Overview"),
            "TOP-regions": _tab(
                "Regions",
                ["TABS-regions"],
                urlName="regions",
                previousUrlNames=["markets", "Not Valid"],
            ),
            "TABS-regions": {
                "type": "TABS",
                "children": ["TAB-emea", "TAB-overview"],
            },
            "TAB-emea": _tab("EMEA", previousUrlNames=["europe"]),
            "TAB-overview": _tab("Overview"),
        }
    )


@pytest.mark.parametrize(
    "title, expected",
    [
        ("Sales Overview", "sales-overview"),
        ("Régions & Märkte", "regions-markte"),
        ("  --Q1 / Q2--  ", "q1-q2"),
        ("Revenue 📈 2024", "revenue-2024"),
        ("📈📊", "tab"),
        ("東京", "tab"),
        ("", "tab"),
        (None, "tab"),
        (42, "tab"),
        ("a" * 70, "a" * 64),
        ("a" * 63 + " b", "a" * 63),
    ],
)
def test_slugify_tab_title(title: Any, expected: str) -> None:
    assert slugify_tab_title(title) == expected
    assert is_valid_tab_url_name(expected)


@pytest.mark.parametrize(
    "name, valid",
    [
        ("emea", True),
        ("q1-2024", True),
        ("EMEA", False),
        ("-emea", False),
        ("emea--west", False),
        ("a" * 65, False),
        ("", False),
        (None, False),
    ],
)
def test_is_valid_tab_url_name(name: Any, valid: bool) -> None:
    assert is_valid_tab_url_name(name) is valid


def test_duplicate_titles_get_suffix_in_same_scope_only() -> None:
    position = _position(
        **{
            "TOP-a": _tab("Sales", ["TABS-a"]),
            "TOP-b": _tab("Sales"),
            "TOP-c": _tab("sales!"),
            "TABS-a": {"type": "TABS", "children": ["TAB-a1"]},
            "TAB-a1": _tab("Sales"),
        }
    )
    assert get_tab_url_names(position) == {
        "TOP-a": "sales",
        "TAB-a1": "sales",  # a different enclosing tab: no clash
        "TOP-b": "sales-2",
        "TOP-c": "sales-3",
    }


def test_stored_names_are_claimed_before_derived_names() -> None:
    position = _position(
        **{
            "TOP-a": _tab("Sales"),
            "TOP-b": _tab("Other", urlName="sales"),
            "TOP-c": _tab("Invalid stored", urlName="Not Valid"),
        }
    )
    assert get_tab_url_names(position) == {
        "TOP-b": "sales",
        "TOP-a": "sales-2",
        "TOP-c": "invalid-stored",
    }


def test_duplicate_stored_names_are_suffixed_in_layout_order() -> None:
    position = _position(
        **{
            "TOP-a": _tab("A", urlName="dup"),
            "TOP-b": _tab("B", urlName="dup"),
        }
    )
    assert get_tab_url_names(position) == {"TOP-a": "dup", "TOP-b": "dup-2"}


def test_unreachable_tabs_get_no_url_name() -> None:
    position = _position(**{"TOP-a": _tab("A")})
    position["TAB-orphan"] = _tab("Orphan")
    assert get_tab_url_names(position) == {"TOP-a": "a"}
    assert get_tab_url_paths(position) == {"TOP-a": "a"}


def test_tab_url_paths(nested: dict[str, Any]) -> None:
    assert get_tab_url_paths(nested) == {
        "TOP-overview": "overview",
        "TOP-regions": "regions",
        "TAB-emea": "regions/emea",
        "TAB-overview": "regions/overview",
    }


@pytest.mark.parametrize(
    "entries, tab_ids, unresolved",
    [
        (["regions/emea"], ["TOP-regions", "TAB-emea"], []),
        (["Regions/EMEA"], ["TOP-regions", "TAB-emea"], []),
        (["markets/europe"], ["TOP-regions", "TAB-emea"], []),
        (["regions/overview"], ["TOP-regions", "TAB-overview"], []),
        (["overview"], ["TOP-overview"], []),
        (["TAB-emea"], ["TOP-regions", "TAB-emea"], []),
        (["TOP-regions/TAB-emea"], ["TOP-regions", "TAB-emea"], []),
        # The tail no longer exists, the resolved prefix is kept.
        (["regions/apac"], ["TOP-regions"], ["regions/apac"]),
        # Nested names are only unique inside their enclosing tab.
        (["emea"], [], ["emea"]),
        (["not valid"], [], ["not valid"]),
        (
            ["overview", "regions/emea", "regions"],
            ["TOP-overview", "TOP-regions", "TAB-emea"],
            [],
        ),
    ],
)
def test_resolve_active_tabs(
    nested: dict[str, Any],
    entries: list[str],
    tab_ids: list[str],
    unresolved: list[str],
) -> None:
    resolved = resolve_active_tabs(nested, entries)
    assert resolved.tab_ids == tab_ids
    assert resolved.unresolved == unresolved


def test_current_name_wins_over_previous_name() -> None:
    position = _position(
        **{
            "TOP-a": _tab("A", previousUrlNames=["b"]),
            "TOP-b": _tab("B", urlName="b"),
        }
    )
    assert resolve_active_tabs(position, ["b"]).tab_ids == ["TOP-b"]


@pytest.mark.parametrize(
    "active_tabs, leaves, param",
    [
        (["TOP-regions", "TAB-emea"], ["TAB-emea"], "regions/emea"),
        (["TOP-overview"], ["TOP-overview"], "overview"),
        (["TAB-emea"], [], None),
        ([], [], None),
        (None, [], None),
    ],
)
def test_active_leaf_tabs_and_param(
    nested: dict[str, Any],
    active_tabs: list[str] | None,
    leaves: list[str],
    param: str | None,
) -> None:
    assert get_active_leaf_tabs(nested, active_tabs) == leaves
    assert build_active_tabs_param(nested, active_tabs) == param


def test_active_tabs_param_joins_sibling_tab_groups() -> None:
    position = {
        "ROOT_ID": {"type": "ROOT", "children": ["GRID_ID"]},
        "GRID_ID": {"type": "GRID", "children": ["TABS-1", "TABS-2"]},
        "TABS-1": {"type": "TABS", "children": ["TAB-a"]},
        "TABS-2": {"type": "TABS", "children": ["TAB-b"]},
        "TAB-a": _tab("A"),
        "TAB-b": _tab("B"),
    }
    assert build_active_tabs_param(position, ["TAB-a", "TAB-b"]) == "a,b"


@pytest.mark.parametrize(
    "value, entries",
    [
        ("regions/emea", ["regions/emea"]),
        (" overview , regions/emea ,", ["overview", "regions/emea"]),
        ("", []),
        (None, []),
    ],
)
def test_parse_active_tabs_param(value: str | None, entries: list[str]) -> None:
    assert parse_active_tabs_param(value) == entries


@pytest.mark.parametrize(
    "url, path, expected",
    [
        (
            "https://bi.example.test/superset/dashboard/1/",
            "regions/emea",
            "https://bi.example.test/superset/dashboard/1/?active_tabs=regions/emea",
        ),
        (
            "https://bi.example.test/superset/dashboard/1/?standalone=1",
            "overview,regions/emea",
            "https://bi.example.test/superset/dashboard/1/"
            "?standalone=1&active_tabs=overview,regions/emea",
        ),
        (
            "/superset/dashboard/1/",
            "TAB-a b&c",
            "/superset/dashboard/1/?active_tabs=TAB-a%20b%26c",
        ),
    ],
)
def test_build_tab_url(url: str, path: str, expected: str) -> None:
    assert build_tab_url(url, path) == expected


def test_aliases_are_reserved_before_deriving_new_names() -> None:
    """A new tab cannot take over an existing tab's historical link."""
    position = _position(
        **{
            "TOP-a": _tab("A", urlName="new", previousUrlNames=["old"]),
            "TOP-b": _tab("Old"),
        }
    )
    assert get_tab_url_names(position)["TOP-b"] == "old-2"
    assert resolve_active_tabs(position, ["old"]).tab_ids == ["TOP-a"]


def test_suffixed_names_remain_valid() -> None:
    """Deduplicating a maximum-length title still produces a valid URL name."""
    position = _position(**{"TOP-a": _tab("a" * 64), "TOP-b": _tab("a" * 64)})
    name = get_tab_url_names(position)["TOP-b"]
    assert name == "a" * 62 + "-2"
    assert is_valid_tab_url_name(name)


def test_legacy_active_tabs_skip_invalid_entries(nested: dict[str, Any]) -> None:
    """Legacy permalink payloads can contain nulls and other invalid entries."""
    entries: list[Any] = [None, 42, {}, [], "", "  ", "regions/emea"]
    resolved = resolve_active_tabs(nested, entries)
    assert resolved.tab_ids == ["TOP-regions", "TAB-emea"]
    assert resolved.unresolved == []


def test_nested_id_opens_parent(nested: dict[str, Any]) -> None:
    """A legacy nested-tab ID opens its full ancestor path."""
    resolved = resolve_active_tabs(nested, ["TAB-emea"])
    assert get_active_leaf_tabs(nested, resolved.tab_ids) == ["TAB-emea"]


@pytest.mark.parametrize(
    "entries",
    [
        ["TOP-overview", "TAB-emea"],
        ["TAB-emea", "TOP-overview"],
        ["overview", "TAB-emea"],
    ],
)
def test_explicit_selection_beats_stale_nested_id_ancestors(
    nested: dict[str, Any], entries: list[str]
) -> None:
    """An off-screen nested ID must not override an explicit container selection."""
    resolved = resolve_active_tabs(nested, entries)
    assert "TOP-regions" not in resolved.tab_ids
    assert "TAB-emea" in resolved.tab_ids
    assert get_active_leaf_tabs(nested, resolved.tab_ids) == ["TOP-overview"]


def _shared_cases() -> dict[str, Any]:
    """
    The cases ``tabUrlNames.test.ts`` runs as well, so the client's copy of
    these rules cannot drift from this one. The file lives in the frontend
    tree: its test image carries only ``superset-frontend``, while these tests
    run on a full checkout and can read up into it.
    """
    from pathlib import Path

    from superset.utils import json

    path = (
        Path(__file__).parents[3]
        / "superset-frontend/src/dashboard/util/tabUrlNamesCases.json"
    )
    return json.loads(path.read_text())


_SHARED_CASES = _shared_cases()


@pytest.mark.parametrize(
    "case", _SHARED_CASES["slugCases"], ids=lambda case: repr(case["title"])
)
def test_shared_slug_cases(case: dict[str, Any]) -> None:
    assert slugify_tab_title(case["title"]) == case["urlName"]


@pytest.mark.parametrize(
    "case", _SHARED_CASES["layoutCases"], ids=lambda case: case["name"]
)
def test_shared_layout_cases(case: dict[str, Any]) -> None:
    layout = case["layout"]
    assert get_tab_url_names(layout) == case["urlNames"]
    assert get_tab_url_paths(layout) == case["urlPaths"]
    for active in case["activeTabsCases"]:
        assert build_active_tabs_param(layout, active["activeTabs"]) == active["param"]
    for expected in case["resolveCases"]:
        resolved = resolve_active_tabs(layout, expected["entries"])
        assert resolved.tab_ids == expected["tabIds"]
        assert resolved.unresolved == expected["unresolved"]

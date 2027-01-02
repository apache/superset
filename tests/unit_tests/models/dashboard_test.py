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

import logging
from datetime import datetime
from typing import Any
from unittest.mock import Mock, patch, PropertyMock

import pytest
import sqlalchemy as sqla
from flask import current_app
from flask_appbuilder.security.sqla.models import User
from sqlalchemy.orm.session import Session

from superset.commands.dashboard.importers.v0 import decode_dashboards
from superset.connectors.sqla.models import (
    BaseDatasource,
    SqlaTable,
    SqlMetric,
    TableColumn,
)
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.utils import json


def test_dashboard_link_escapes_slug(app_context: None) -> None:
    """dashboard_link must HTML-escape the user-controlled slug in the href.

    The slug can carry markup via the import path (which does not run the REST
    API's slug sanitization), so the rendered FAB list-view link must escape it.
    `url_for` percent-encodes path params and `escape()` HTML-encodes the
    result before Markup-marking; the rendered link must contain neither the
    raw injected script tag nor an unescaped attribute breakout.
    """
    dash = Dashboard()
    dash.id = 1
    dash.dashboard_title = "My Dashboard"
    dash.slug = '"><script>alert(1)</script>'

    with current_app.test_request_context("/"):
        link = str(dash.dashboard_link())

    # The injected script tag / attribute breakout must be escaped away.
    assert "<script>" not in link
    assert '"><script' not in link
    # The legitimate anchor markup is still present.
    assert link.startswith("<a href=")
    assert "My Dashboard" in link


def test_dashboard_link_renders_plain_slug(app_context: None) -> None:
    """A normal slug renders a working link under a subdirectory deployment.

    `dashboard_link` uses `url_for`, which prepends the request's script root
    so the rendered href is correct under both root and `/superset`
    deployments. The test pins the `/superset` shape by passing `base_url`
    with the prefix path — werkzeug derives `SCRIPT_NAME` from the base URL's
    path and the URL adapter then prepends it on `url_for`. Passing
    `environ_base={"SCRIPT_NAME": "/superset"}` alone is not enough: the URL
    adapter is built from the parsed base URL, not raw environ values.
    """
    dash = Dashboard()
    dash.id = 7
    dash.dashboard_title = "Sales"
    dash.slug = "sales"

    with current_app.test_request_context("/", base_url="http://localhost/superset/"):
        link = str(dash.dashboard_link())

    assert "/superset/dashboard/sales/" in link
    assert "Sales" in link


def test_thumbnail_url_is_router_relative_at_root(app_context: None) -> None:
    """thumbnail_url uses url_for, so at root it keeps the legacy shape."""
    dash = Dashboard()
    dash.id = 7

    with patch.object(
        Dashboard, "digest", new_callable=PropertyMock, return_value="abc123"
    ):
        with current_app.test_request_context("/"):
            url = dash.thumbnail_url

    assert url == "/api/v1/dashboard/7/thumbnail/abc123/"


def test_thumbnail_url_carries_app_root_prefix(app_context: None) -> None:
    """Under a subdirectory deployment the serialized thumbnail URL must carry
    the application root, because the frontend treats thumbnail_url as an
    already-prefixed raw fetch target (it is excluded from
    normalizeBackendUrls and never passed through ensureAppRoot)."""
    dash = Dashboard()
    dash.id = 7

    with patch.object(
        Dashboard, "digest", new_callable=PropertyMock, return_value="abc123"
    ):
        with current_app.test_request_context(
            "/", base_url="http://example.com/superset/"
        ):
            url = dash.thumbnail_url

    assert url == "/superset/api/v1/dashboard/7/thumbnail/abc123/"


def test_thumbnail_url_is_none_without_digest(app_context: None) -> None:
    dash = Dashboard()
    dash.id = 7

    with patch.object(
        Dashboard, "digest", new_callable=PropertyMock, return_value=None
    ):
        with current_app.test_request_context("/"):
            assert dash.thumbnail_url is None


def test_thumbnail_url_works_outside_request_context(app_context: None) -> None:
    """The property must stay callable from out-of-request callers (CLI,
    celery tasks): with no request there is no SCRIPT_NAME to honor, so it
    falls back to the router-relative shape instead of raising."""
    dash = Dashboard()
    dash.id = 7

    with patch.object(
        Dashboard, "digest", new_callable=PropertyMock, return_value="abc123"
    ):
        url = dash.thumbnail_url

    assert url == "/api/v1/dashboard/7/thumbnail/abc123/"


LOGGER = "superset.models.dashboard"


def test_tabs_returns_all_tabs_and_tree_for_a_valid_layout(
    app_context: None,
) -> None:
    """A well-formed layout is walked exactly as before.

    This is the regression guard for the defensive lookups in `tabs`: when
    every id referenced by a `children` array resolves and every TAB node
    carries `meta.text`, the property must return the same `all_tabs` mapping
    and the same `tab_tree` shape it always has. Only TAB nodes surface in the
    tree — ROOT/GRID/TABS are traversed through, not emitted — and a tab
    nested inside another tab is emitted under its parent, not at top level.
    """
    dash = Dashboard()
    dash.id = 1
    dash.position_json = json.dumps(
        {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": ["TABS-1"]},
            "TABS-1": {
                "id": "TABS-1",
                "type": "TABS",
                "children": ["TAB-1", "TAB-2"],
            },
            # TAB-1 holds a nested tab bar of its own, alongside a row, so a
            # tab with more than one child is covered.
            "TAB-1": {
                "id": "TAB-1",
                "type": "TAB",
                "meta": {"text": "First"},
                "children": ["TABS-2", "ROW-1"],
            },
            # A non-tab sibling holding a chart: walked through, and neither
            # it nor its child is ever part of the tree.
            "ROW-1": {"id": "ROW-1", "type": "ROW", "children": ["CHART-1"]},
            "CHART-1": {"id": "CHART-1", "type": "CHART", "children": []},
            "TABS-2": {
                "id": "TABS-2",
                "type": "TABS",
                "children": ["TAB-1-1"],
            },
            "TAB-1-1": {
                "id": "TAB-1-1",
                "type": "TAB",
                "meta": {"text": "Nested"},
                "children": [],
            },
            "TAB-2": {
                "id": "TAB-2",
                "type": "TAB",
                "meta": {"text": "Second"},
                "children": [],
            },
        }
    )

    tabs = dash.tabs

    assert tabs["all_tabs"] == {
        "TAB-1": "First",
        "TAB-1-1": "Nested",
        "TAB-2": "Second",
    }

    tab_tree = tabs["tab_tree"]
    assert [node["id"] for node in tab_tree] == ["TAB-1", "TAB-2"]
    assert [node["type"] for node in tab_tree] == ["TAB", "TAB"]
    assert [node["title"] for node in tab_tree] == ["First", "Second"]
    assert [node["value"] for node in tab_tree] == ["TAB-1", "TAB-2"]

    # The nested tab replaces its parent's original children, and the TABS
    # container that held it is walked through rather than emitted.
    nested = tab_tree[0]["children"]
    assert [node["id"] for node in nested] == ["TAB-1-1"]
    assert [node["title"] for node in nested] == ["Nested"]
    assert [node["value"] for node in nested] == ["TAB-1-1"]
    assert nested[0]["children"] == []
    # Leaf tabs get an empty child list.
    assert tab_tree[1]["children"] == []


def test_tabs_skips_children_missing_from_the_layout(
    app_context: None, caplog: pytest.LogCaptureFixture
) -> None:
    """A `children` entry naming an id that is not a key in the layout is
    skipped, with a warning, rather than raising.

    `position_json` is only validated for JSON parseability, so a stored
    layout can reference a node that no longer exists. The tabs that do
    resolve must still be returned.
    """
    dash = Dashboard()
    dash.id = 1
    dash.position_json = json.dumps(
        {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": ["TABS-1"]},
            "TABS-1": {
                "id": "TABS-1",
                "type": "TABS",
                # TAB-2 is referenced but never defined below.
                "children": ["TAB-1", "TAB-2"],
            },
            "TAB-1": {
                "id": "TAB-1",
                "type": "TAB",
                "meta": {"text": "First"},
                "children": [],
            },
        }
    )

    caplog.set_level(logging.WARNING, logger=LOGGER)
    tabs = dash.tabs

    assert tabs["all_tabs"] == {"TAB-1": "First"}
    assert [node["id"] for node in tabs["tab_tree"]] == ["TAB-1"]
    assert "skipping layout node TAB-2, missing or malformed" in caplog.text


def test_tabs_skips_layout_nodes_that_are_not_mappings(
    app_context: None, caplog: pytest.LogCaptureFixture
) -> None:
    """A `children` entry resolving to something that is not an object is
    skipped, with a warning, rather than raising."""
    dash = Dashboard()
    dash.id = 1
    dash.position_json = json.dumps(
        {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": ["TABS-1"]},
            "TABS-1": {
                "id": "TABS-1",
                "type": "TABS",
                "children": ["TAB-1", "TAB-2"],
            },
            "TAB-1": {
                "id": "TAB-1",
                "type": "TAB",
                "meta": {"text": "First"},
                "children": [],
            },
            # Present, but not an object.
            "TAB-2": "not a node",
        }
    )

    caplog.set_level(logging.WARNING, logger=LOGGER)
    tabs = dash.tabs

    assert tabs["all_tabs"] == {"TAB-1": "First"}
    assert "skipping layout node TAB-2, missing or malformed" in caplog.text


def test_tabs_skips_layout_nodes_without_a_type(
    app_context: None, caplog: pytest.LogCaptureFixture
) -> None:
    """A node with no `type` is skipped, with a warning, rather than raising.

    Its subtree is dropped, so the warning is what tells an operator why a
    dashboard that visibly has tabs reports fewer of them.
    """
    dash = Dashboard()
    dash.id = 1
    dash.position_json = json.dumps(
        {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            # No `type` key, so the tab bar underneath is never reached.
            "GRID_ID": {"id": "GRID_ID", "children": ["TABS-1"]},
            "TABS-1": {"id": "TABS-1", "type": "TABS", "children": ["TAB-1"]},
            "TAB-1": {
                "id": "TAB-1",
                "type": "TAB",
                "meta": {"text": "First"},
                "children": [],
            },
        }
    )

    caplog.set_level(logging.WARNING, logger=LOGGER)
    tabs = dash.tabs

    assert tabs == {"all_tabs": {}, "tab_tree": []}
    assert "skipping untyped layout node GRID_ID" in caplog.text


def test_tabs_handles_tab_nodes_without_a_title(
    app_context: None, caplog: pytest.LogCaptureFixture
) -> None:
    """A TAB node whose title cannot be read does not raise.

    Every shape that `meta` can take without carrying a `text` is covered: no
    `meta` at all, an empty `meta`, and a `meta` that is not an object. All
    three keep the node, with an empty title, so a single untitled tab cannot
    take down the whole layout walk.
    """
    dash = Dashboard()
    dash.id = 1
    dash.position_json = json.dumps(
        {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": ["TABS-1"]},
            "TABS-1": {
                "id": "TABS-1",
                "type": "TABS",
                "children": ["TAB-1", "TAB-2", "TAB-3", "TAB-4"],
            },
            # No `meta` key at all.
            "TAB-1": {"id": "TAB-1", "type": "TAB", "children": []},
            # `meta` present but carrying no `text`.
            "TAB-2": {
                "id": "TAB-2",
                "type": "TAB",
                "meta": {},
                "children": [],
            },
            # `meta` present but not an object.
            "TAB-3": {
                "id": "TAB-3",
                "type": "TAB",
                "meta": "First",
                "children": [],
            },
            # `text` present but not a string.
            "TAB-4": {
                "id": "TAB-4",
                "type": "TAB",
                "meta": {"text": None},
                "children": [],
            },
        }
    )

    caplog.set_level(logging.WARNING, logger=LOGGER)
    tabs = dash.tabs

    assert tabs["all_tabs"] == {"TAB-1": "", "TAB-2": "", "TAB-3": "", "TAB-4": ""}
    assert [node["title"] for node in tabs["tab_tree"]] == ["", "", "", ""]
    for tab_id in ("TAB-1", "TAB-2", "TAB-3", "TAB-4"):
        assert f"tab node {tab_id} has no title in the layout" in caplog.text


def test_tabs_skips_tab_nodes_without_an_id(
    app_context: None, caplog: pytest.LogCaptureFixture
) -> None:
    """A TAB node without a usable `id` is left out of the result entirely.

    Such a tab cannot be keyed in `all_tabs`, and it cannot carry a `value`,
    so a tree entry for it would not satisfy `TabSchema` and could never be
    selected in the tab picker. It is dropped from both, with a warning.
    """
    dash = Dashboard()
    dash.id = 1
    dash.position_json = json.dumps(
        {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": ["TABS-1"]},
            "TABS-1": {
                "id": "TABS-1",
                "type": "TABS",
                "children": ["TAB-1", "TAB-2", "TAB-3"],
            },
            # No `id` key.
            "TAB-1": {"type": "TAB", "meta": {"text": "First"}, "children": []},
            "TAB-2": {
                "id": "TAB-2",
                "type": "TAB",
                "meta": {"text": "Second"},
                "children": [],
            },
            # `id` present but not a string, so it cannot key `all_tabs`.
            "TAB-3": {
                "id": ["TAB-3"],
                "type": "TAB",
                "meta": {"text": "Third"},
                "children": [],
            },
        }
    )

    caplog.set_level(logging.WARNING, logger=LOGGER)
    tabs = dash.tabs

    assert tabs["all_tabs"] == {"TAB-2": "Second"}
    # The unusable tabs are absent from the tree too, so it cannot carry an
    # entry that has no `value` for the API to serialise.
    assert [node["id"] for node in tabs["tab_tree"]] == ["TAB-2"]
    assert all("value" in node for node in tabs["tab_tree"])
    assert caplog.text.count("skipping tab node with no usable id in the layout") == 2


def test_tabs_returns_no_tabs_when_layout_has_no_root(
    app_context: None, caplog: pytest.LogCaptureFixture
) -> None:
    """A non-empty layout with no ROOT_ID node yields no tabs.

    The empty-layout early return does not cover this case, because the parsed
    layout is a non-empty mapping — it simply has nothing to start the walk
    from. Like every other exit it returns the normal payload shape, since
    callers index `all_tabs` and iterate `tab_tree`.
    """
    dash = Dashboard()
    dash.id = 1
    dash.position_json = json.dumps(
        {"GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": []}}
    )

    caplog.set_level(logging.WARNING, logger=LOGGER)

    assert dash.tabs == {"all_tabs": {}, "tab_tree": []}
    assert "layout has no usable ROOT_ID node" in caplog.text


def test_tabs_returns_no_tabs_for_an_empty_layout(app_context: None) -> None:
    """No layout at all — unset, blank or an empty object — yields no tabs."""
    dash = Dashboard()
    dash.id = 1

    dash.position_json = None
    assert dash.tabs == {"all_tabs": {}, "tab_tree": []}

    dash.position_json = ""
    assert dash.tabs == {"all_tabs": {}, "tab_tree": []}

    dash.position_json = json.dumps({})
    assert dash.tabs == {"all_tabs": {}, "tab_tree": []}


def test_tabs_returns_no_tabs_when_layout_is_not_a_mapping(
    app_context: None, caplog: pytest.LogCaptureFixture
) -> None:
    """Valid JSON that is not an object yields no tabs instead of raising.

    `null` and `[]` parse successfully but are not mappings, so they slip past
    the empty-layout early return.
    """
    dash = Dashboard()
    dash.id = 1

    caplog.set_level(logging.WARNING, logger=LOGGER)

    dash.position_json = json.dumps(None)
    assert dash.tabs == {"all_tabs": {}, "tab_tree": []}

    dash.position_json = json.dumps([])
    assert dash.tabs == {"all_tabs": {}, "tab_tree": []}

    assert caplog.text.count("layout is not a mapping") == 2


def test_tabs_handles_malformed_children(
    app_context: None, caplog: pytest.LogCaptureFixture
) -> None:
    """A `children` value that cannot be walked is treated as empty.

    `children` is only meaningful as a list of node ids. A layout may store
    `null`, a scalar, or a list holding something that is not an id, none of
    which can be dereferenced.
    """
    dash = Dashboard()
    dash.id = 1
    dash.position_json = json.dumps(
        {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": ["TABS-1"]},
            "TABS-1": {
                "id": "TABS-1",
                "type": "TABS",
                # TAB-2 is named by an entry that is not an id.
                "children": ["TAB-1", ["TAB-2"]],
            },
            # `children` is not a list at all.
            "TAB-1": {
                "id": "TAB-1",
                "type": "TAB",
                "meta": {"text": "First"},
                "children": None,
            },
        }
    )

    caplog.set_level(logging.WARNING, logger=LOGGER)
    tabs = dash.tabs

    assert tabs["all_tabs"] == {"TAB-1": "First"}
    assert [node["id"] for node in tabs["tab_tree"]] == ["TAB-1"]
    assert tabs["tab_tree"][0]["children"] == []
    assert "layout node TAB-1 has malformed children" in caplog.text
    assert "missing or malformed" in caplog.text


def test_tabs_skips_an_unusable_tab_outside_a_tab_bar(
    app_context: None, caplog: pytest.LogCaptureFixture
) -> None:
    """A TAB reached without a TABS parent is validated when it is registered.

    Only a TABS node contributes its children to the tree, so that is where an
    unusable tab is normally caught. A TAB stored directly under GRID or ROOT
    never passes that check, and is rejected when its title and id are read
    instead.
    """
    dash = Dashboard()
    dash.id = 1
    dash.position_json = json.dumps(
        {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            # The tab hangs straight off the grid, with no tab bar in between.
            "GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": ["TAB-1"]},
            "TAB-1": {
                "id": ["TAB-1"],
                "type": "TAB",
                "meta": {"text": "First"},
                "children": [],
            },
        }
    )

    caplog.set_level(logging.WARNING, logger=LOGGER)
    tabs = dash.tabs

    assert tabs == {"all_tabs": {}, "tab_tree": []}
    assert "skipping tab node with no usable id in the layout" in caplog.text


def test_tabs_keeps_nodes_that_are_not_usable_tabs_out_of_the_tree(
    app_context: None, caplog: pytest.LogCaptureFixture
) -> None:
    """Only a node that registers as a tab is added to the tree.

    A TABS node contributes its children to `tab_tree`, but a child that is
    untyped, or is not a TAB, never reaches `register_tab` and so never gets a
    `value` or a `title`. Such an entry would not satisfy `TabSchema`, so it is
    kept out of the tree, while still being walked in case tabs are stored
    below it.
    """
    dash = Dashboard()
    dash.id = 1
    dash.position_json = json.dumps(
        {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": ["TABS-1"]},
            "TABS-1": {
                "id": "TABS-1",
                "type": "TABS",
                "children": ["TAB-1", "ROW-1", "TAB-2"],
            },
            # No `type`, so the walk rejects it before it can be registered.
            "TAB-1": {"id": "TAB-1", "meta": {"text": "Untyped"}, "children": []},
            # Typed, but not a tab.
            "ROW-1": {"id": "ROW-1", "type": "ROW", "children": []},
            "TAB-2": {
                "id": "TAB-2",
                "type": "TAB",
                "meta": {"text": "Second"},
                "children": [],
            },
        }
    )

    caplog.set_level(logging.WARNING, logger=LOGGER)
    tabs = dash.tabs

    assert tabs["all_tabs"] == {"TAB-2": "Second"}
    assert [node["id"] for node in tabs["tab_tree"]] == ["TAB-2"]
    # Nothing in the tree may be missing the fields the API serialises.
    assert all("value" in node and "title" in node for node in tabs["tab_tree"])
    for node_id in ("TAB-1", "ROW-1"):
        assert f"keeping layout node {node_id} out of the tab tree" in caplog.text


def test_tabs_stops_at_a_layout_that_reaches_itself(
    app_context: None, caplog: pytest.LogCaptureFixture
) -> None:
    """A self-referencing layout must not queue the same node forever.

    The walk is a queue, so a node listed among its own descendants is
    re-enqueued on every pass and the walk never ends. A dashboard stored with
    such a layout could not be read or written again, because an update reads
    the stored tabs to find the deleted ones.
    """
    dash = Dashboard()
    dash.id = 1
    dash.position_json = json.dumps(
        {"ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["ROOT_ID"]}}
    )

    caplog.set_level(logging.WARNING, logger=LOGGER)
    tabs = dash.tabs

    assert tabs == {"all_tabs": {}, "tab_tree": []}
    assert "skipping layout node ROOT_ID, the layout reaches it more than once" in (
        caplog.text
    )


def test_tabs_keeps_the_tabs_above_a_cycle(
    app_context: None, caplog: pytest.LogCaptureFixture
) -> None:
    """A cycle deeper in the layout costs only the nodes below it."""
    dash = Dashboard()
    dash.id = 1
    dash.position_json = json.dumps(
        {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": ["TABS-1"]},
            "TABS-1": {"id": "TABS-1", "type": "TABS", "children": ["TAB-1"]},
            # Points back at its own tab bar.
            "TAB-1": {
                "id": "TAB-1",
                "type": "TAB",
                "meta": {"text": "First"},
                "children": ["TABS-1"],
            },
        }
    )

    caplog.set_level(logging.WARNING, logger=LOGGER)
    tabs = dash.tabs

    assert tabs["all_tabs"] == {"TAB-1": "First"}
    assert [node["id"] for node in tabs["tab_tree"]] == ["TAB-1"]
    assert "skipping layout node TABS-1, the layout reaches it more than once" in (
        caplog.text
    )


def test_tabs_places_a_node_the_layout_reaches_twice_only_once(
    app_context: None, caplog: pytest.LogCaptureFixture
) -> None:
    """A node reached from two parents is placed where it is reached first.

    This is not a cycle, but it is not a tree either — a node cannot render in
    two places — and the walk writes `title`, `value` and `children` onto each
    node it visits, so a second visit would overwrite the first.
    """
    dash = Dashboard()
    dash.id = 1
    dash.position_json = json.dumps(
        {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {
                "id": "GRID_ID",
                "type": "GRID",
                "children": ["TABS-1", "TABS-2"],
            },
            "TABS-1": {"id": "TABS-1", "type": "TABS", "children": ["TAB-1"]},
            "TABS-2": {"id": "TABS-2", "type": "TABS", "children": ["TAB-1"]},
            "TAB-1": {
                "id": "TAB-1",
                "type": "TAB",
                "meta": {"text": "Shared"},
                "children": [],
            },
        }
    )

    caplog.set_level(logging.WARNING, logger=LOGGER)
    tabs = dash.tabs

    assert tabs["all_tabs"] == {"TAB-1": "Shared"}
    assert [node["id"] for node in tabs["tab_tree"]] == ["TAB-1"]
    assert "skipping layout node TAB-1, the layout reaches it more than once" in (
        caplog.text
    )


def test_datasets_trimmed_for_slices_keeps_colliding_ids_separate() -> None:
    """Keys slices by (datasource_type, datasource_id) to avoid id collisions.

    SqlaTable and SemanticView use independent auto-increment id spaces, so a
    table chart and a semantic-view chart can carry the same datasource_id.
    Grouping by the bare id would merge the table chart into the semantic-view
    group (whose non-table datasource is dropped), losing the table chart's
    metadata from the dashboard payload.
    """
    table_datasource = Mock(spec=BaseDatasource)
    table_datasource.table_name = "orders"
    table_datasource.data_for_slices.return_value = {"cols": ["column"]}

    sesh_table_slice = Mock()
    sesh_table_slice.datasource_id = 1
    sesh_table_slice.datasource_type = "table"
    sesh_table_slice.resolved_datasource = table_datasource

    semantic_view_slice = Mock()
    semantic_view_slice.datasource_id = 1
    semantic_view_slice.datasource_type = "semantic_view"
    semantic_view_slice.resolved_datasource = None

    dash = Dashboard()
    with patch.object(
        Dashboard,
        "slices",
        new_callable=PropertyMock,
        return_value=[sesh_table_slice, semantic_view_slice],
    ):
        result = dash.datasets_trimmed_for_slices()

    # Only the table-backed chart is kept; its datasource must be reported
    # with the exact slice list (no semantic-view slice leaking into it).
    assert result == [(table_datasource, {"cols": ["column"]})]
    table_datasource.data_for_slices.assert_called_once_with([sesh_table_slice])


def test_custom_user_model_dashboard_copy_listener(app_context: None) -> None:
    """Ensure dashboard copy events can be registered dynamically
    for custom user models.
    """
    from superset.models.dashboard import register_dashboard_copy_events

    assert callable(register_dashboard_copy_events)


class CustomUserModel(User):
    """Custom user model subclass for testing dynamic security manager models."""

    __tablename__ = "ab_user"
    custom_field = "custom_value"


@pytest.fixture
def custom_user_model() -> type[CustomUserModel]:
    """Fixture providing a mock CustomUserModel class."""
    return CustomUserModel


@pytest.fixture
def mock_dashboard_template() -> Dashboard:
    """Fixture providing a mock template Dashboard instance."""
    dash = Dashboard()
    dash.id = 100
    dash.dashboard_title = "Template Dashboard"
    dash.position_json = "{}"
    dash.description = "Template description"
    dash.css = ""
    dash.json_metadata = "{}"
    dash.slices = []
    return dash


def test_register_dashboard_copy_events_dynamic_and_idempotent(
    custom_user_model: type[CustomUserModel],
) -> None:
    """Ensure dynamic listener registration attaches to custom user model
    and is strictly idempotent.
    """
    from superset.models.dashboard import (
        copy_dashboard,
        register_dashboard_copy_events,
    )

    register_dashboard_copy_events(custom_user_model)
    assert sqla.event.contains(custom_user_model, "after_insert", copy_dashboard)

    # Calling a second time should not register duplicate listeners
    register_dashboard_copy_events(custom_user_model)
    assert sqla.event.contains(custom_user_model, "after_insert", copy_dashboard)


def test_copy_dashboard_early_return_when_no_template_configured(
    app_context: None,
) -> None:
    """Ensure copy_dashboard returns early without query when no template
    is configured.
    """
    from superset.models.dashboard import copy_dashboard

    mock_connection = Mock()
    mock_target = Mock()
    with patch.dict(current_app.config, {"DASHBOARD_TEMPLATE_ID": None}):
        copy_dashboard(Mock(), mock_connection, mock_target)

    mock_connection.execute.assert_not_called()


def test_copy_dashboard_missing_template_returns_early(
    app_context: None,
) -> None:
    """Ensure copy_dashboard exits gracefully if template dashboard is not found."""
    from superset.models.dashboard import copy_dashboard

    mock_session = Mock()
    mock_session.query.return_value.filter_by.return_value.first.return_value = None

    target = Mock(id=42, groups=[])
    with (
        patch.dict(current_app.config, {"DASHBOARD_TEMPLATE_ID": 999}),
        patch(
            "superset.models.dashboard.Session",
            return_value=mock_session,
        ),
    ):
        mock_session.__enter__ = Mock(return_value=mock_session)
        mock_session.__exit__ = Mock(return_value=None)
        copy_dashboard(Mock(), Mock(), target)

    mock_session.add.assert_not_called()
    mock_session.commit.assert_not_called()


def test_copy_dashboard_with_custom_user_model_in_isolated_session(
    app_context: None,
    mock_dashboard_template: Dashboard,
) -> None:
    """Ensure copy_dashboard copies the template dashboard for custom user model
    using an isolated session without SQLAlchemy FlushError.
    """
    from superset.models.dashboard import copy_dashboard

    target = Mock(id=55, groups=[])

    mock_session = Mock()
    mock_session.query.return_value.filter_by.return_value.first.return_value = (
        mock_dashboard_template
    )
    mock_session.__enter__ = Mock(return_value=mock_session)
    mock_session.__exit__ = Mock(return_value=None)

    added_objects: list[Any] = []
    mock_session.add.side_effect = lambda obj: added_objects.append(obj)

    with (
        patch.dict(current_app.config, {"DASHBOARD_TEMPLATE_ID": 100}),
        patch(
            "superset.models.dashboard.Session",
            return_value=mock_session,
        ),
        patch("superset.subjects.utils.get_user_subject", return_value=None),
        patch(
            "superset.subjects.utils.get_default_viewers_for_groups",
            return_value=[],
        ),
    ):
        copy_dashboard(Mock(), Mock(), target)

    mock_session.flush.assert_called_once()
    mock_session.commit.assert_called_once()
    assert len(added_objects) == 2
    cloned_dashboard = added_objects[0]
    extra_attributes = added_objects[1]
    assert cloned_dashboard.dashboard_title == "Template Dashboard"
    assert extra_attributes.user_id == 55


def test_copy_dashboard_rebinds_subjects_in_isolated_session(
    app_context: None,
    mock_dashboard_template: Dashboard,
) -> None:
    """Ensure editors and viewers subjects are rebound in the isolated session."""
    from superset.models.dashboard import copy_dashboard
    from superset.subjects.models import Subject

    group = Mock(id=10)
    target = Mock(id=55, groups=[group])

    db_subject = Subject()
    db_subject.id = 1
    rebound_subject = Subject()
    rebound_subject.id = 1

    mock_session = Mock()
    mock_session.query.return_value.filter_by.return_value.first.return_value = (
        mock_dashboard_template
    )
    mock_session.query.return_value.filter.return_value.all.return_value = [
        rebound_subject
    ]
    mock_session.__enter__ = Mock(return_value=mock_session)
    mock_session.__exit__ = Mock(return_value=None)

    added_objects: list[Any] = []
    mock_session.add.side_effect = lambda obj: added_objects.append(obj)

    with (
        patch.dict(current_app.config, {"DASHBOARD_TEMPLATE_ID": 100}),
        patch("superset.models.dashboard.Session", return_value=mock_session),
        patch("superset.subjects.utils.get_user_subject", return_value=db_subject),
        patch(
            "superset.subjects.utils.get_default_viewers_for_groups",
            return_value=[db_subject],
        ),
    ):
        copy_dashboard(Mock(), Mock(), target)

    mock_session.flush.assert_called_once()
    mock_session.commit.assert_called_once()
    assert len(added_objects) == 2
    cloned_dashboard = added_objects[0]
    assert cloned_dashboard.editors == [rebound_subject]
    assert cloned_dashboard.viewers == [rebound_subject]


def test_update_thumbnail_skips_trashed_dashboard(app_context: None) -> None:
    """A dashboard in the trash queues no thumbnail job.

    The thumbnail task loads the dashboard through the soft-delete filter and
    finds nothing, so a job queued for a trashed dashboard can only fail.
    """
    dash = Dashboard()
    dash.id = 1
    dash.deleted_at = datetime(2026, 1, 1)

    with patch("superset.models.dashboard.cache_dashboard_thumbnail") as task:
        dash.update_thumbnail()

    task.delay.assert_not_called()


def test_update_thumbnail_queues_active_dashboard(app_context: None) -> None:
    """An active dashboard still queues its thumbnail job."""
    dash = Dashboard()
    dash.id = 1

    with (
        patch("superset.models.dashboard.cache_dashboard_thumbnail") as task,
        patch("superset.models.dashboard.get_current_user", return_value="admin"),
    ):
        dash.update_thumbnail()

    task.delay.assert_called_once_with(current_user="admin", dashboard_id=1, force=True)


def test_export_dashboards_round_trips_through_legacy_decoder(
    session: Session,
) -> None:
    """The legacy JSON export serializes models and can be decoded again."""
    Dashboard.metadata.create_all(session.get_bind())
    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(
        table_name="my_table",
        database=database,
        columns=[TableColumn(column_name="ds", is_dttm=True, type="TIMESTAMP")],
        metrics=[
            SqlMetric(
                metric_name="cnt",
                expression="COUNT(*)",
                currency={"symbol": "USD", "symbolPosition": "prefix"},
            )
        ],
    )
    session.add(dataset)
    session.flush()
    chart = Slice(
        slice_name="My chart",
        datasource_id=dataset.id,
        datasource_type="table",
        datasource_name="my_table",
        viz_type="table",
        params="{}",
    )
    dashboard = Dashboard(
        dashboard_title="My dashboard",
        json_metadata="{}",
        position_json="{}",
        slices=[chart],
    )
    session.add(dashboard)
    session.flush()

    exported = Dashboard.export_dashboards({dashboard.id})

    decoded = json.loads(exported, object_hook=decode_dashboards)
    (decoded_dashboard,) = decoded["dashboards"]
    assert isinstance(decoded_dashboard, Dashboard)
    assert decoded_dashboard.dashboard_title == "My dashboard"
    assert [slc.slice_name for slc in decoded_dashboard.slices] == ["My chart"]
    (decoded_dataset,) = decoded["datasources"]
    assert isinstance(decoded_dataset, SqlaTable)
    assert decoded_dataset.table_name == "my_table"
    (column,) = decoded_dataset.columns
    assert (column.column_name, column.is_dttm, column.type) == (
        "ds",
        True,
        "TIMESTAMP",
    )
    (metric,) = decoded_dataset.metrics
    assert (metric.metric_name, metric.expression) == ("cnt", "COUNT(*)")
    assert metric.currency == {"symbol": "USD", "symbolPosition": "prefix"}


@pytest.mark.parametrize(
    "json_metadata",
    [
        pytest.param(None, id="null-metadata"),
        pytest.param('{"native_filter_configuration": null}', id="null-filter-list"),
        pytest.param(
            '{"native_filter_configuration": [{"id": "F", "targets": null}]}',
            id="null-targets",
        ),
    ],
)
def test_export_dashboards_accepts_null_metadata(
    session: Session, json_metadata: str | None
) -> None:
    """Null metadata, filter lists or targets reference no datasets."""
    Dashboard.metadata.create_all(session.get_bind())
    dashboard = Dashboard(dashboard_title="My dashboard", json_metadata=json_metadata)
    session.add(dashboard)
    session.flush()

    exported = json.loads(Dashboard.export_dashboards({dashboard.id}))

    assert len(exported["dashboards"]) == 1
    assert exported["datasources"] == []


def _exported_dashboard(exported: str) -> dict[str, Any]:
    (dashboard,) = json.loads(exported)["dashboards"]
    return dashboard["__Dashboard__"]


def test_export_dashboards_skips_chart_without_dataset(
    session: Session, caplog: pytest.LogCaptureFixture
) -> None:
    """A chart whose dataset is gone is left out and logged, not fatal."""
    Dashboard.metadata.create_all(session.get_bind())
    chart = Slice(
        slice_name="Orphaned chart",
        datasource_id=999,
        datasource_type="table",
        viz_type="table",
        params="{}",
    )
    dashboard = Dashboard(
        dashboard_title="My dashboard",
        json_metadata="{}",
        position_json="{}",
        slices=[chart],
    )
    session.add(dashboard)
    session.flush()
    skipped: list[str] = []

    with caplog.at_level(logging.WARNING, logger="superset.models.dashboard"):
        exported = json.loads(Dashboard.export_dashboards({dashboard.id}, skipped))

    (exported_dashboard,) = exported["dashboards"]
    assert exported_dashboard["__Dashboard__"].get("slices", []) == []
    assert exported["datasources"] == []
    assert "Orphaned chart" in caplog.text
    # the message names the reference, which need not be a dataset that is gone
    assert "it has no dataset this export can carry (table 999)" in caplog.text
    (message,) = skipped
    assert "Orphaned chart" in message


def test_export_dashboards_drops_references_to_skipped_chart(
    session: Session,
) -> None:
    """The exported copy carries no layout node or metadata for a skipped chart,
    and the stored dashboard is left as it is."""
    Dashboard.metadata.create_all(session.get_bind())
    dataset = SqlaTable(
        table_name="my_table",
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
    )
    session.add(dataset)
    session.flush()
    kept = Slice(
        slice_name="Kept chart",
        datasource_id=dataset.id,
        datasource_type="table",
        viz_type="table",
        params="{}",
    )
    orphan = Slice(
        slice_name="Orphaned chart",
        datasource_id=999,
        datasource_type="table",
        viz_type="table",
        params="{}",
    )
    session.add_all([kept, orphan])
    session.flush()
    position = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": ["ROW-1"]},
        "ROW-1": {
            "type": "ROW",
            "id": "ROW-1",
            "children": ["CHART-kept", "CHART-orphan"],
        },
        "CHART-kept": {
            "type": "CHART",
            "id": "CHART-kept",
            "children": [],
            "meta": {"chartId": kept.id},
        },
        "CHART-orphan": {
            "type": "CHART",
            "id": "CHART-orphan",
            "children": [],
            "meta": {"chartId": orphan.id},
        },
    }
    both = [kept.id, orphan.id]
    layer_keys = [
        f"chart-{kept.id}-layer-0",
        f"chart-{orphan.id}-layer-0",
        f"chart-0{orphan.id}-layer-1",
    ]
    metadata = {
        "expanded_slices": {str(kept.id): True, str(orphan.id): True},
        "timed_refresh_immune_slices": both,
        "filter_scopes": {
            str(kept.id): {"region": {"scope": ["ROOT_ID"], "immune": both}},
            str(orphan.id): {"region": {"scope": ["ROOT_ID"], "immune": []}},
        },
        "default_filters": json.dumps(
            {str(kept.id): {"region": ["a"]}, str(orphan.id): {"region": ["b"]}}
        ),
        "chart_configuration": {
            str(kept.id): {
                "id": kept.id,
                "crossFilters": {
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": both},
                    "chartsInScope": both,
                },
            },
            str(orphan.id): {"id": orphan.id, "crossFilters": {"scope": "global"}},
        },
        "global_chart_configuration": {
            "scope": {"rootPath": ["ROOT_ID"], "excluded": [orphan.id]},
            "chartsInScope": both,
        },
        "native_filter_configuration": [
            {
                "id": "NATIVE_FILTER-1",
                "targets": [{}],
                "scope": {
                    "rootPath": ["ROOT_ID"],
                    "excluded": both,
                    "selectedLayers": layer_keys,
                },
                "chartsInScope": both,
            }
        ],
        "chart_customization_config": [
            {
                "id": "CHART_CUSTOMIZATION-1",
                "targets": [{}],
                "scope": {
                    "rootPath": ["ROOT_ID"],
                    "excluded": both,
                    "selectedLayers": dict.fromkeys(layer_keys, True),
                },
                "chartsInScope": both,
            },
            # the legacy format binds a display control to one chart
            {"id": "legacy-kept", "chartId": kept.id, "customization": {}},
            {"id": "legacy-orphan", "chartId": orphan.id, "customization": {}},
            {"id": "legacy-orphan-str", "chartId": str(orphan.id), "customization": {}},
        ],
    }
    dashboard = Dashboard(
        dashboard_title="My dashboard",
        json_metadata=json.dumps(metadata),
        position_json=json.dumps(position),
        slices=[kept, orphan],
    )
    session.add(dashboard)
    session.flush()
    stored = (dashboard.position_json, dashboard.json_metadata)

    exported = _exported_dashboard(Dashboard.export_dashboards({dashboard.id}))

    assert [slc["__Slice__"]["slice_name"] for slc in exported["slices"]] == [
        "Kept chart"
    ]
    exported_position = json.loads(exported["position_json"])
    assert "CHART-orphan" not in exported_position
    assert exported_position["ROW-1"]["children"] == ["CHART-kept"]
    assert exported_position["CHART-kept"] == position["CHART-kept"]
    exported_metadata = json.loads(exported["json_metadata"])
    assert exported_metadata["expanded_slices"] == {str(kept.id): True}
    assert exported_metadata["timed_refresh_immune_slices"] == [kept.id]
    assert exported_metadata["filter_scopes"] == {
        str(kept.id): {"region": {"scope": ["ROOT_ID"], "immune": [kept.id]}}
    }
    assert json.loads(exported_metadata["default_filters"]) == {
        str(kept.id): {"region": ["a"]}
    }
    assert exported_metadata["chart_configuration"] == {
        str(kept.id): {
            "id": kept.id,
            "crossFilters": {
                "scope": {"rootPath": ["ROOT_ID"], "excluded": [kept.id]},
                "chartsInScope": [kept.id],
            },
        }
    }
    assert exported_metadata["global_chart_configuration"] == {
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "chartsInScope": [kept.id],
    }
    (native_filter,) = exported_metadata["native_filter_configuration"]
    assert native_filter["scope"]["excluded"] == [kept.id]
    assert native_filter["scope"]["selectedLayers"] == [f"chart-{kept.id}-layer-0"]
    assert native_filter["chartsInScope"] == [kept.id]
    display_control, legacy_display_control = exported_metadata[
        "chart_customization_config"
    ]
    assert legacy_display_control == {
        "id": "legacy-kept",
        "chartId": kept.id,
        "customization": {},
    }
    assert display_control["scope"]["excluded"] == [kept.id]
    assert display_control["scope"]["selectedLayers"] == {
        f"chart-{kept.id}-layer-0": True
    }
    assert display_control["chartsInScope"] == [kept.id]
    # only the exported copy changes
    assert (dashboard.position_json, dashboard.json_metadata) == stored
    assert not session.is_modified(dashboard)


def test_export_dashboards_tolerates_display_controls_that_are_not_a_list(
    session: Session,
) -> None:
    """A malformed display control configuration is exported as stored when a
    chart is skipped."""
    Dashboard.metadata.create_all(session.get_bind())
    orphan = Slice(
        slice_name="Orphaned chart",
        datasource_id=999,
        datasource_type="table",
        viz_type="table",
        params="{}",
    )
    session.add(orphan)
    session.flush()
    metadata = {"chart_customization_config": True}
    dashboard = Dashboard(
        dashboard_title="My dashboard",
        json_metadata=json.dumps(metadata),
        slices=[orphan],
    )
    session.add(dashboard)
    session.flush()

    exported = _exported_dashboard(Dashboard.export_dashboards({dashboard.id}))

    assert exported.get("slices", []) == []
    assert json.loads(exported["json_metadata"])["chart_customization_config"] is True


def test_export_dashboards_keeps_position_as_stored_when_nothing_is_skipped(
    session: Session,
) -> None:
    """With nothing skipped, the layout is exported exactly as stored."""
    Dashboard.metadata.create_all(session.get_bind())
    position_json = '{"CHART-1":   {"type": "CHART", "meta": {"chartId": 42}}}'
    dashboard = Dashboard(
        dashboard_title="My dashboard",
        json_metadata="{}",
        position_json=position_json,
    )
    session.add(dashboard)
    session.flush()
    skipped: list[str] = []

    exported = _exported_dashboard(Dashboard.export_dashboards({dashboard.id}, skipped))

    assert exported["position_json"] == position_json
    assert skipped == []


@pytest.mark.parametrize(
    "dataset_id, display_id",
    [
        pytest.param(999, 999, id="missing"),
        pytest.param(999, "999", id="string-display-id"),
        pytest.param("999", 999, id="string-filter-id"),
        pytest.param("not-an-id", "not-an-id", id="neither-id-nor-uuid"),
    ],
)
def test_export_dashboards_skips_filter_target_without_dataset(
    session: Session,
    caplog: pytest.LogCaptureFixture,
    dataset_id: int | str,
    display_id: int | str,
) -> None:
    """A skipped dataset leaves no binding in either control on the export copy."""
    Dashboard.metadata.create_all(session.get_bind())
    json_metadata = {
        "native_filter_configuration": [
            {
                "id": "NATIVE_FILTER-1",
                "targets": [{"datasetId": dataset_id, "column": {"name": "region"}}],
            }
        ],
        "chart_customization_config": [
            {
                "id": "display",
                "targets": [
                    {
                        "datasetId": display_id,
                        "datasourceType": "table",
                        "column": {"name": "city"},
                    }
                ],
            }
        ],
    }
    dashboard = Dashboard(
        dashboard_title="My dashboard",
        json_metadata=json.dumps(json_metadata),
    )
    session.add(dashboard)
    session.flush()
    stored = dashboard.json_metadata
    skipped: list[str] = []

    with caplog.at_level(logging.WARNING, logger="superset.models.dashboard"):
        exported = json.loads(Dashboard.export_dashboards({dashboard.id}, skipped))

    assert exported["datasources"] == []
    assert "NATIVE_FILTER-1" in caplog.text
    (message,) = skipped
    assert "NATIVE_FILTER-1" in message
    (exported_dashboard,) = exported["dashboards"]
    exported_metadata = json.loads(exported_dashboard["__Dashboard__"]["json_metadata"])
    (native_filter,) = exported_metadata["native_filter_configuration"]
    assert native_filter["targets"] == [{"column": {"name": "region"}}]
    assert exported_metadata["chart_customization_config"] == [
        {
            "id": "display",
            "targets": [{"datasourceType": "table", "column": {"name": "city"}}],
        }
    ]
    # only the exported copy changes
    assert dashboard.json_metadata == stored
    assert not session.is_modified(dashboard)


@pytest.mark.parametrize("include_table", [False, True])
def test_legacy_export_distinguishes_filter_sources(
    session: Session, include_table: bool
) -> None:
    """A view and an unrelated table both have id 7."""
    Dashboard.metadata.create_all(session.get_bind())
    dataset: SqlaTable = SqlaTable(
        id=7,
        table_name="orders",
        database=Database(database_name="sales", sqlalchemy_uri="sqlite://"),
    )
    targets: list[dict[str, Any]] = [
        {"datasetId": 7, "datasourceType": "semantic_view", "column": {"name": "city"}}
    ]
    if include_table:
        targets.append({"datasetId": 7, "column": {"name": "region"}})
    stored: str = json.dumps(
        {"native_filter_configuration": [{"id": "location", "targets": targets}]}
    )
    dashboard: Dashboard = Dashboard(dashboard_title="Sales", json_metadata=stored)
    session.add_all([dataset, dashboard])
    session.flush()
    skipped: list[str] = []

    exported: dict[str, Any] = json.loads(
        Dashboard.export_dashboards({dashboard.id}, skipped)
    )

    assert len(exported["datasources"]) == int(include_table)
    assert len(skipped) == 1
    assert "location" in skipped[0]
    assert "semantic_view" in skipped[0]
    metadata: dict[str, Any] = json.loads(
        exported["dashboards"][0]["__Dashboard__"]["json_metadata"]
    )
    assert metadata["native_filter_configuration"] == (
        [{"id": "location", "targets": targets[1:]}] if include_table else []
    )
    assert dashboard.json_metadata == stored
    assert not session.is_modified(dashboard)


def test_update_thumbnail_swallows_broker_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unreachable broker must not turn a dashboard write into an error."""
    from kombu.exceptions import OperationalError

    dashboard = Dashboard(id=3, dashboard_title="d")
    with (
        patch("superset.models.dashboard.get_current_user", return_value="admin"),
        patch(
            "superset.models.dashboard.cache_dashboard_thumbnail.delay",
            side_effect=OperationalError("Timeout connecting to server"),
        ) as delay,
        caplog.at_level(logging.WARNING),
    ):
        dashboard.update_thumbnail()

    delay.assert_called_once()
    assert "Could not enqueue thumbnail task for dashboard 3" in caplog.text

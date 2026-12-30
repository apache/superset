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

"""Tests for raise_for_access viewer access paths (Phase 4, Step 7)."""

from unittest.mock import MagicMock, patch, PropertyMock

import pytest
from flask import current_app

from superset.exceptions import SupersetSecurityException


def _make_sm():
    from superset.security.manager import SupersetSecurityManager

    return SupersetSecurityManager.__new__(SupersetSecurityManager)


def _make_slice(
    *,
    datasource_type: str = "table",
    datasource_id: int = 1,
    resolved_datasource=None,
):
    slc = MagicMock()
    slc.datasource_type = datasource_type
    slc.datasource_id = datasource_id
    slc.resolved_datasource = resolved_datasource
    return slc


def _make_dashboard(
    *,
    published: bool = True,
    has_viewers: bool = False,
    has_datasources: bool = True,
):
    dashboard = MagicMock()
    dashboard.published = published
    if has_viewers:
        dashboard.viewers = [MagicMock()]
    else:
        dashboard.viewers = []
    if has_datasources:
        datasource = MagicMock()
        dashboard.datasources = [datasource]
        dashboard.slices = [_make_slice(resolved_datasource=datasource)]
    else:
        dashboard.datasources = []
        dashboard.slices = []
    return dashboard


def test_raise_for_access_editor_allows(app_context):
    """Editor always gets access, regardless of ENABLE_VIEWERS."""
    sm = _make_sm()
    dashboard = _make_dashboard()

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "is_editor", return_value=True),
        patch.object(sm, "is_guest_user", return_value=False),
        patch("superset.is_feature_enabled", return_value=True),
    ):
        sm.raise_for_access(dashboard=dashboard)


def test_raise_for_access_viewer_published_allows(app_context):
    """Viewer can access a published dashboard with explicit viewers."""
    sm = _make_sm()
    dashboard = _make_dashboard(published=True, has_viewers=True)

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "can_view_all_published_dashboards", return_value=False),
        patch.object(sm, "can_view_all_dashboards", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "is_viewer", return_value=True),
        patch.object(sm, "is_guest_user", return_value=False),
        patch(
            "superset.is_feature_enabled",
            side_effect=lambda flag: flag == "ENABLE_VIEWERS",
        ),
    ):
        sm.raise_for_access(dashboard=dashboard)


def test_raise_for_access_viewer_unpublished_denies(app_context):
    """Viewer cannot access an unpublished dashboard."""
    sm = _make_sm()
    dashboard = _make_dashboard(published=False, has_viewers=True)

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "can_view_all_dashboards", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "is_viewer", return_value=True),
        patch.object(sm, "is_guest_user", return_value=False),
        patch(
            "superset.is_feature_enabled",
            side_effect=lambda flag: flag == "ENABLE_VIEWERS",
        ),
        patch.object(sm, "get_dashboard_access_error_object", return_value=MagicMock()),
    ):
        with pytest.raises(SupersetSecurityException):
            sm.raise_for_access(dashboard=dashboard)


def test_raise_for_access_no_viewers_dataset_fallback(app_context):
    """When no viewers exist, dashboard access falls back to dataset access."""
    sm = _make_sm()
    dashboard = _make_dashboard(published=True, has_viewers=False, has_datasources=True)

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "can_view_all_published_dashboards", return_value=False),
        patch.object(sm, "can_view_all_dashboards", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "is_guest_user", return_value=False),
        patch.object(sm, "can_access_datasource", return_value=True),
        patch(
            "superset.is_feature_enabled",
            side_effect=lambda flag: flag == "ENABLE_VIEWERS",
        ),
    ):
        sm.raise_for_access(dashboard=dashboard)


def test_raise_for_access_no_viewers_no_charts_allows(app_context):
    """Dashboard with no viewers and no member charts is allowed."""
    sm = _make_sm()
    dashboard = _make_dashboard(
        published=True, has_viewers=False, has_datasources=False
    )

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "can_view_all_published_dashboards", return_value=False),
        patch.object(sm, "can_view_all_dashboards", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "is_guest_user", return_value=False),
        patch(
            "superset.is_feature_enabled",
            side_effect=lambda flag: flag == "ENABLE_VIEWERS",
        ),
    ):
        sm.raise_for_access(dashboard=dashboard)


def test_raise_for_access_legacy_when_viewers_off(app_context):
    """When no viewers exist, implicit dataset-based access still applies."""
    sm = _make_sm()
    dashboard = _make_dashboard(published=True)

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "can_view_all_published_dashboards", return_value=False),
        patch.object(sm, "can_view_all_dashboards", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "is_guest_user", return_value=False),
        patch.object(sm, "can_access_datasource", return_value=True),
        patch(
            "superset.is_feature_enabled",
            return_value=False,
        ),
    ):
        sm.raise_for_access(dashboard=dashboard)


def test_raise_for_access_dashboard_viewers_override_implicit_access(app_context):
    """Explicit dashboard viewers disable implicit dataset-based view access."""
    sm = _make_sm()
    dashboard = _make_dashboard(published=True, has_viewers=True)

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "can_view_all_published_dashboards", return_value=False),
        patch.object(sm, "can_view_all_dashboards", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "is_viewer", return_value=False),
        patch.object(sm, "is_guest_user", return_value=False),
        patch.object(sm, "can_access_datasource", return_value=True),
        patch("superset.is_feature_enabled", return_value=False),
        patch.object(sm, "get_dashboard_access_error_object", return_value=MagicMock()),
    ):
        with pytest.raises(SupersetSecurityException):
            sm.raise_for_access(dashboard=dashboard)


# -- Chart access path tests --


def _make_chart(*, has_datasource: bool = True):
    chart = MagicMock()
    if has_datasource:
        chart.datasource = MagicMock()
    else:
        chart.datasource = None
    chart.editors = [MagicMock()]
    chart.viewers = [MagicMock()]
    return chart


def test_raise_for_access_chart_viewer_allows(app_context):
    """Chart viewer gets access when explicit viewers are present."""
    sm = _make_sm()
    chart = _make_chart()

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "can_view_all_charts", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "is_viewer", return_value=True),
        patch(
            "superset.is_feature_enabled",
            side_effect=lambda flag: flag == "ENABLE_VIEWERS",
        ),
    ):
        sm.raise_for_access(chart=chart)


def test_raise_for_access_chart_viewer_denied_without_match(app_context):
    """Explicit chart viewers deny non-viewers without datasource fallback."""
    sm = _make_sm()
    chart = _make_chart()

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "can_view_all_charts", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "can_access_datasource", return_value=False),
        patch.object(sm, "get_chart_access_error_object", return_value=MagicMock()),
        patch("superset.is_feature_enabled", return_value=False),
    ):
        with pytest.raises(SupersetSecurityException):
            sm.raise_for_access(chart=chart)


def test_raise_for_access_chart_viewers_override_datasource_access(app_context):
    """Explicit chart viewers disable implicit datasource-based view access."""
    sm = _make_sm()
    chart = _make_chart()

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "can_view_all_charts", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "is_viewer", return_value=False),
        patch.object(sm, "can_access_datasource", return_value=True),
        patch.object(sm, "get_chart_access_error_object", return_value=MagicMock()),
        patch("superset.is_feature_enabled", return_value=False),
    ):
        with pytest.raises(SupersetSecurityException):
            sm.raise_for_access(chart=chart)


def test_raise_for_access_chart_editor_allows(app_context):
    """Chart editor always gets access."""
    sm = _make_sm()
    chart = _make_chart()

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "is_editor", return_value=True),
    ):
        sm.raise_for_access(chart=chart)


def _make_real_slice_chart(*, kind: str):
    """Build a real Slice whose ``datasource`` resolves through the real
    ``table`` / ``semantic_view`` relationships (no MagicMock of the property)."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.slice import Slice
    from superset.semantic_layers.models import SemanticView
    from superset.utils.core import DatasourceType

    chart = Slice()
    chart.datasource_id = 1
    chart.viewers = []
    chart.editors = []

    if kind == DatasourceType.SEMANTIC_VIEW:
        chart.datasource_type = DatasourceType.SEMANTIC_VIEW
        view = MagicMock(spec=SemanticView)
        view.id = 1
        view.perm = "[layer].[view](id:1)"
        view.schema_perm = None
        view.catalog_perm = None
        chart.semantic_view = view
    else:
        chart.datasource_type = DatasourceType.TABLE
        table = MagicMock(spec=SqlaTable)
        table.id = 1
        table.perm = "[db].[table](id:1)"
        table.schema_perm = None
        table.catalog_perm = None
        chart.table = table

    return chart


def test_raise_for_access_semantic_view_chart_allows_with_datasource_access(
    app_context,
):
    """A semantic-view chart with no viewers resolves its datasource through the
    ``semantic_view`` relationship and is granted when the user holds the view's
    ``datasource_access`` perm."""
    sm = _make_sm()
    chart = _make_real_slice_chart(kind="semantic_view")

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "is_viewer", return_value=False),
        patch.object(sm, "is_guest_user", return_value=False),
        patch.object(sm, "can_access", return_value=True),
        patch("superset.is_feature_enabled", return_value=False),
    ):
        assert chart.resolved_datasource is chart.semantic_view
        sm.raise_for_access(chart=chart)


def test_raise_for_access_semantic_view_chart_denied_without_datasource_access(
    app_context,
):
    """A semantic-view chart with no viewers is denied when the user does not
    hold the view's ``datasource_access`` perm."""
    sm = _make_sm()
    chart = _make_real_slice_chart(kind="semantic_view")

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "is_viewer", return_value=False),
        patch.object(sm, "is_guest_user", return_value=False),
        patch.object(sm, "can_access", return_value=False),
        patch.object(sm, "can_access_schema", return_value=False),
        patch.object(sm, "get_chart_access_error_object", return_value=MagicMock()),
        patch("superset.is_feature_enabled", return_value=False),
    ):
        with pytest.raises(SupersetSecurityException):
            sm.raise_for_access(chart=chart)


def test_raise_for_access_semantic_view_chart_editor_allows(app_context):
    """An editor of the chart is granted regardless of datasource perms."""
    sm = _make_sm()
    chart = _make_real_slice_chart(kind="semantic_view")

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "is_editor", side_effect=lambda r: r is chart),
        patch.object(sm, "is_guest_user", return_value=False),
        patch("superset.is_feature_enabled", return_value=False),
    ):
        sm.raise_for_access(chart=chart)


def test_raise_for_access_semantic_view_chart_admin_allows(app_context):
    """Admin is granted regardless of datasource perms."""
    sm = _make_sm()
    chart = _make_real_slice_chart(kind="semantic_view")

    with (
        patch.object(sm, "is_admin", return_value=True),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "is_guest_user", return_value=False),
        patch("superset.is_feature_enabled", return_value=False),
    ):
        sm.raise_for_access(chart=chart)


def test_raise_for_access_table_chart_resolution_unchanged(app_context):
    """A table chart still resolves through the ``table`` relationship and is
    granted via its table perm; the semantic-view path is not consulted."""
    sm = _make_sm()
    chart = _make_real_slice_chart(kind="table")

    with (
        patch.object(sm, "is_admin", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "is_viewer", return_value=False),
        patch.object(sm, "is_guest_user", return_value=False),
        patch.object(sm, "can_access", return_value=True),
        patch("superset.is_feature_enabled", return_value=False),
    ):
        assert chart.datasource is chart.table
        sm.raise_for_access(chart=chart)


# -- Datasource chart-viewer promiscuous mode tests --


def test_raise_for_access_datasource_chart_viewer_promiscuous(app_context, monkeypatch):
    """Chart viewer bypasses datasource access when VIEWER_PROMISCUOUS_MODE on."""
    sm = _make_sm()
    datasource: MagicMock = MagicMock(id=42, type="table")
    chart: MagicMock = MagicMock(datasource_id=42, datasource_type="table")
    chart.datasource = datasource

    mock_session = MagicMock()
    mock_session.query.return_value.filter.return_value.one_or_none.return_value = chart
    monkeypatch.setitem(current_app.config, "VIEWER_PROMISCUOUS_MODE", True)

    with (
        patch.object(sm, "can_access_schema", return_value=False),
        patch.object(sm, "can_access", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "is_viewer", return_value=True),
        patch.object(sm, "is_listed_viewer", return_value=True),
        patch(
            "superset.is_feature_enabled",
            side_effect=lambda flag: flag == "ENABLE_VIEWERS",
        ),
        patch.object(
            type(sm), "session", new_callable=PropertyMock, return_value=mock_session
        ),
    ):
        sm.raise_for_access(
            datasource=datasource,
            query_context=MagicMock(
                datasource=datasource,
                form_data={"slice_id": 1},
            ),
        )


def test_raise_for_access_datasource_chart_editor_gets_no_promiscuous_grant(
    app_context, monkeypatch
):
    """A chart editor who isn't a listed viewer gets no promiscuous grant: like
    dashboard editors, they need regular access to the chart's datasource."""
    sm = _make_sm()
    datasource: MagicMock = MagicMock(id=42, type="table")
    chart: MagicMock = MagicMock(datasource_id=42, datasource_type="table")
    chart.datasource = datasource

    mock_session = MagicMock()
    mock_session.query.return_value.filter.return_value.one_or_none.return_value = chart
    monkeypatch.setitem(current_app.config, "VIEWER_PROMISCUOUS_MODE", True)

    with (
        patch.object(sm, "can_access_schema", return_value=False),
        patch.object(sm, "can_access", return_value=False),
        patch.object(sm, "is_editor", side_effect=lambda resource: resource is chart),
        patch.object(sm, "is_viewer", return_value=False),
        patch.object(sm, "is_listed_viewer", return_value=False),
        patch(
            "superset.is_feature_enabled",
            side_effect=lambda flag: flag == "ENABLE_VIEWERS",
        ),
        patch.object(
            type(sm), "session", new_callable=PropertyMock, return_value=mock_session
        ),
        pytest.raises(SupersetSecurityException),
    ):
        sm.raise_for_access(
            datasource=datasource,
            query_context=MagicMock(
                datasource=datasource,
                form_data={"slice_id": 1},
            ),
        )


def test_raise_for_access_datasource_chart_viewer_no_promiscuous_denies(
    app_context, monkeypatch
):
    """Chart viewer denied datasource access when VIEWER_PROMISCUOUS_MODE off."""
    sm = _make_sm()
    datasource = MagicMock()
    monkeypatch.setitem(current_app.config, "VIEWER_PROMISCUOUS_MODE", False)

    with (
        patch.object(sm, "can_access_schema", return_value=False),
        patch.object(sm, "can_access", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(
            sm, "get_datasource_access_error_object", return_value=MagicMock()
        ),
    ):
        with pytest.raises(SupersetSecurityException):
            sm.raise_for_access(
                datasource=datasource,
                query_context=MagicMock(
                    datasource=datasource,
                    form_data={"slice_id": 1},
                ),
            )


# -- GetExploreCommand access check tests --


# -- Query schema_access path tests --


def test_raise_for_access_query_schema_access_non_author(app_context):
    """A schema_access holder can explore another author's SQL Lab query.
    Mirrors _authorize_datasource in superset/commands/explore/get.py,
    which passes the Query under both ``query=`` and ``datasource=``.
    """
    from superset.models.sql_lab import Query
    from superset.sql.parse import Table

    sm = _make_sm()
    database = MagicMock()
    database.database_name = "examples"
    database.get_default_catalog.return_value = None
    database.get_default_schema_for_query.return_value = "main"
    query = Query(sql="SELECT * FROM t1", schema="main", catalog=None, user_id=2)
    object.__setattr__(query, "database", database)
    query.status = "success"
    query.id = 42

    def schema_access_main_only(permission_name, view_name):
        return permission_name == "schema_access" and view_name == "[examples].[main]"

    parse_result = MagicMock()
    parse_result.tables = {Table("t1", "main", None)}
    parse_result.script.has_unparseable_statement = False
    parse_result.script.changes_default_schema.return_value = False

    with (
        patch.object(sm, "can_access_all_datasources", return_value=False),
        patch.object(sm, "can_access_all_databases", return_value=False),
        patch.object(sm, "can_access", side_effect=schema_access_main_only),
        patch.object(sm, "is_editor", return_value=False),
        patch("superset.security.manager.get_user_id", return_value=999),
        patch("superset.security.manager.process_jinja_sql", return_value=parse_result),
    ):
        sm.raise_for_access(
            query=query,
            datasource=query,
            allow_query_authorship_bypass=True,
        )


def test_raise_for_access_query_schema_access_denied_ungranted_schema(app_context):
    """A schema_access holder is denied when SQL references an ungranted schema."""
    from superset.models.sql_lab import Query
    from superset.sql.parse import Table

    sm = _make_sm()
    database = MagicMock()
    database.database_name = "examples"
    database.get_default_catalog.return_value = None
    database.get_default_schema_for_query.return_value = "main"
    query = Query(sql="SELECT * FROM t1", schema="main", catalog=None, user_id=2)
    object.__setattr__(query, "database", database)
    query.status = "success"
    query.id = 42

    parse_result = MagicMock()
    # SQL touches a table in "other" schema, not the granted "main" schema.
    parse_result.tables = {Table("t1", "other", None)}
    parse_result.script.has_unparseable_statement = False
    parse_result.script.changes_default_schema.return_value = False

    with (
        patch.object(sm, "can_access_all_datasources", return_value=False),
        patch.object(sm, "can_access_all_databases", return_value=False),
        patch.object(sm, "can_access", return_value=False),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "get_table_access_error_object", return_value=MagicMock()),
        patch(
            "superset.connectors.sqla.models.SqlaTable.query_datasources_by_name",
            return_value=[],
        ),
        patch("superset.security.manager.get_user_id", return_value=999),
        patch("superset.security.manager.process_jinja_sql", return_value=parse_result),
    ):
        with pytest.raises(SupersetSecurityException):
            sm.raise_for_access(
                query=query,
                datasource=query,
                allow_query_authorship_bypass=True,
            )


def test_explore_command_uses_chart_access_when_slice_exists(app_context):
    """GetExploreCommand checks chart access when a chart exists."""
    from superset.commands.explore.get import GetExploreCommand
    from superset.commands.explore.parameters import CommandParameters

    params = CommandParameters(
        permalink_key=None,
        form_data_key=None,
        datasource_id=1,
        datasource_type="table",
        slice_id=1,
    )
    cmd = GetExploreCommand(params)

    mock_slc = MagicMock()
    mock_slc.data = {"slice_id": 1}
    mock_slc.created_on_humanized = "1 day ago"
    mock_slc.changed_on_humanized = "1 day ago"
    mock_slc.dashboards = []
    mock_slc.created_by = None
    mock_slc.changed_by = None
    mock_slc.datasource_id = 1
    mock_slc.datasource_type = "table"

    mock_datasource = MagicMock()
    mock_datasource.id = 1
    mock_datasource.type = "table"
    mock_datasource.name = "test"
    mock_datasource.default_endpoint = None

    mock_request = MagicMock()
    mock_request.args = {}

    with (
        patch(
            "superset.commands.explore.get.get_form_data",
            return_value=({"datasource": "1__table", "viz_type": "table"}, mock_slc),
        ),
        patch(
            "superset.commands.explore.get.get_datasource_info",
            return_value=(1, "table"),
        ),
        patch(
            "superset.commands.explore.get.DatasourceDAO.get_datasource",
            return_value=mock_datasource,
        ),
        patch("superset.commands.explore.get.security_manager") as mock_sm,
        patch("superset.commands.explore.get.sanitize_datasource_data"),
        patch("superset.commands.explore.get.request", mock_request),
    ):
        cmd.run()
        mock_sm.raise_for_access.assert_called_once_with(chart=mock_slc)


def test_raise_for_access_sqllab_flag_off_ignores_virtual_dataset(app_context):
    """With SQLLAB_REQUIRE_DATASET_MATCH off, a virtual dataset named after a
    physical table does not authorize SQL Lab reads of that table."""
    from superset.models.sql_lab import Query
    from superset.sql.parse import Table

    sm = _make_sm()
    database = MagicMock()
    database.database_name = "examples"
    database.get_default_catalog.return_value = None
    database.get_default_schema_for_query.return_value = "main"
    query = Query(sql="SELECT * FROM t1", schema="main", catalog=None, user_id=2)
    object.__setattr__(query, "database", database)

    parse_result = MagicMock()
    parse_result.tables = {Table("t1", "main", None)}
    parse_result.script.has_unparseable_statement = False
    parse_result.script.changes_default_schema.return_value = False

    virtual = MagicMock(is_virtual=True, perm="[examples].[t1](id:7)")

    def virtual_dataset_only(permission_name, view_name):
        return permission_name == "datasource_access" and view_name == virtual.perm

    with (
        patch.object(sm, "can_access_all_datasources", return_value=False),
        patch.object(sm, "can_access_all_databases", return_value=False),
        patch.object(sm, "can_access", side_effect=virtual_dataset_only),
        patch.object(sm, "is_editor", return_value=False),
        patch.object(sm, "get_table_access_error_object", return_value=MagicMock()),
        patch(
            "superset.connectors.sqla.models.SqlaTable.query_datasources_by_name",
            return_value=[virtual],
        ),
        patch("superset.security.manager.process_jinja_sql", return_value=parse_result),
    ):
        with pytest.raises(SupersetSecurityException):
            sm.raise_for_access(
                query=query,
                force_dataset_match=False,
                allow_editorship=False,
                reject_unscoped_sql=True,
            )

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

"""Explore bootstrap loads bound to a dashboard (issue 46003).

The promiscuous dashboard grant (``ENABLE_VIEWERS`` together with
``VIEWER_PROMISCUOUS_MODE``) lets listed viewers of a published dashboard
read its member charts and their datasources on requests bound to that
dashboard. Opening a member chart in Explore is such a request: the
bootstrap carries ``dashboard_id`` (the frontend sends it when a
chart is opened from the dashboard page) and the grant covers the chart
and its own datasource — nothing else. A bare ``slice_id`` load, a load
bound to the wrong or an unpublished dashboard, an editor's load, and
chart-data requests that are not bound to the dashboard all stay denied
for a user with no dataset permission.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, Iterator

import pytest
from flask import current_app, g
from sqlalchemy.orm.session import Session


@pytest.fixture
def bootstrap_fixtures(app_context: None, session: Session) -> SimpleNamespace:
    """A published dashboard with a listed viewer and an editor, plus charts.

    The viewer is a listed viewer of ``published`` (whose member chart sits
    on ``table``); the editor edits ``editor_dashboard`` (whose member
    chart sits on the same table). Neither holds any dataset permission.
    """
    # pylint: disable=import-outside-toplevel
    from flask_appbuilder.security.sqla.models import User

    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.subjects.models import Subject
    from superset.subjects.types import SubjectType
    from superset.utils import json

    engine = session.get_bind()
    Dashboard.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(id=10, database_name="examples", sqlalchemy_uri="sqlite://")
    session.add(database)
    session.flush()

    table = SqlaTable(
        id=1,
        table_name="member_dataset",
        database_id=database.id,
        perm="[examples].[member_dataset](id:1)",
    )
    other_table = SqlaTable(
        id=2,
        table_name="other_dataset",
        database_id=database.id,
        perm="[examples].[other_dataset](id:2)",
    )
    session.add_all([table, other_table])
    session.flush()

    def make_slice(name: str, datasource: SqlaTable) -> Slice:
        return Slice(
            slice_name=name,
            datasource_id=datasource.id,
            datasource_type="table",
            datasource_name=datasource.table_name,
            viz_type="table",
            params=json.dumps({"datasource": f"{datasource.id}__table"}),
        )

    member_chart = make_slice("member chart", table)
    editor_chart = make_slice("editor chart", table)
    session.add_all([member_chart, editor_chart])
    session.flush()

    def make_user(id_: int, username: str) -> User:
        return User(
            id=id_,
            username=username,
            first_name=username,
            last_name="user",
            email=f"{username}@example.com",
        )

    editor_user = make_user(1, "editor")
    viewer_user = make_user(2, "viewer")
    session.add_all([editor_user, viewer_user])
    session.flush()

    def make_subject(user: User) -> Subject:
        subject = Subject(
            label=user.username,
            type=SubjectType.USER,
            user_id=user.id,
        )
        session.add(subject)
        session.flush()
        return subject

    editor_subject = make_subject(editor_user)
    viewer_subject = make_subject(viewer_user)

    published = Dashboard(
        dashboard_title="published",
        slug="published",
        published=True,
        slices=[member_chart],
        viewers=[viewer_subject],
    )
    draft = Dashboard(
        dashboard_title="draft",
        slug="draft",
        published=False,
        slices=[member_chart],
        viewers=[viewer_subject],
    )
    empty = Dashboard(
        dashboard_title="empty",
        slug="empty",
        published=True,
        slices=[],
        viewers=[viewer_subject],
    )
    editor_dashboard = Dashboard(
        dashboard_title="editor dashboard",
        slug="editor-dashboard",
        published=True,
        slices=[editor_chart],
        editors=[editor_subject],
    )
    session.add_all([published, draft, empty, editor_dashboard])
    session.flush()

    return SimpleNamespace(
        session=session,
        table=table,
        other_table=other_table,
        member_chart=member_chart,
        editor_chart=editor_chart,
        editor_user=editor_user,
        viewer_user=viewer_user,
        published=published,
        draft=draft,
        empty=empty,
        editor_dashboard=editor_dashboard,
    )


@pytest.fixture
def promiscuous(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enable the deployment flag and config the grant is gated on."""
    from superset import feature_flag_manager

    monkeypatch.setitem(current_app.config, "VIEWER_PROMISCUOUS_MODE", True)
    flags = feature_flag_manager._feature_flags  # pylint: disable=protected-access
    monkeypatch.setitem(flags, "ENABLE_VIEWERS", True)
    monkeypatch.setitem(flags, "EMBEDDED_SUPERSET", False)


@pytest.fixture
def promiscuous_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Viewers enabled, promiscuous mode off: the grant's gate closed."""
    from superset import feature_flag_manager

    monkeypatch.setitem(current_app.config, "VIEWER_PROMISCUOUS_MODE", False)
    flags = feature_flag_manager._feature_flags  # pylint: disable=protected-access
    monkeypatch.setitem(flags, "ENABLE_VIEWERS", True)
    monkeypatch.setitem(flags, "EMBEDDED_SUPERSET", False)


@contextmanager
def acting_as(user: object) -> Iterator[None]:
    """Run the block as ``user``, the way a request would."""
    previous = getattr(g, "user", None)
    g.user = user
    try:
        yield
    finally:
        g.user = previous


def test_bound_bootstrap_authorizes_member_chart_and_its_datasource(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """A listed viewer opening a member chart in Explore from its dashboard
    is authorized for the chart and the chart's own datasource."""
    from superset.commands.explore.get import _authorize_datasource

    fx = bootstrap_fixtures
    with acting_as(fx.viewer_user):
        _authorize_datasource(fx.table, fx.member_chart, dashboard_id=fx.published.id)


def test_unbound_or_wrongly_bound_bootstrap_stays_denied(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """The grant needs the binding: no ``dashboard_id``, an unpublished
    dashboard, a dashboard the chart is not a member of, and a missing
    dashboard all leave the viewer denied."""
    from superset.commands.explore.get import _authorize_datasource
    from superset.exceptions import SupersetSecurityException

    fx = bootstrap_fixtures
    with acting_as(fx.viewer_user):
        for dashboard_id in (None, fx.draft.id, fx.empty.id, 999999):
            with pytest.raises(SupersetSecurityException):
                _authorize_datasource(
                    fx.table, fx.member_chart, dashboard_id=dashboard_id
                )


def test_bound_bootstrap_does_not_authorize_another_datasource(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """The binding covers the chart's own datasource only: a bootstrap
    request naming a different dataset still needs its own grant (the
    per-datasource check added for CVE-2025-55675)."""
    from superset.commands.explore.get import _authorize_datasource
    from superset.exceptions import SupersetSecurityException

    fx = bootstrap_fixtures
    with acting_as(fx.viewer_user):
        with pytest.raises(SupersetSecurityException):
            _authorize_datasource(
                fx.other_table, fx.member_chart, dashboard_id=fx.published.id
            )


def test_editor_receives_no_bootstrap_grant(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """A dashboard editor is not a listed viewer: the promiscuous grant
    deliberately excludes editors, so an editor with no dataset permission
    gets nothing from the binding either."""
    from superset import security_manager
    from superset.commands.explore.get import _authorize_datasource
    from superset.exceptions import SupersetSecurityException

    fx = bootstrap_fixtures
    with acting_as(fx.editor_user):
        assert not security_manager.has_promiscuous_dashboard_access(
            fx.editor_dashboard
        )
        with pytest.raises(SupersetSecurityException):
            _authorize_datasource(
                fx.table, fx.editor_chart, dashboard_id=fx.editor_dashboard.id
            )


def _chart_data_request(datasource: Any, form_data: dict[str, Any]) -> Any:
    """A chart-data request: a query context over ``datasource`` whose
    form_data is ``form_data`` (the query body itself is arbitrary)."""
    return SimpleNamespace(datasource=datasource, form_data=form_data)


def test_chart_data_with_slice_id_only_stays_denied_for_dashboard_viewer(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """Regression: the bootstrap binding must not leak into chart data. A
    dashboard viewer with no dataset permission who posts a chart-data
    request naming the chart's ``slice_id`` — with an arbitrary query body
    and no ``dashboardId`` binding — gains no access to the dataset."""
    from superset import security_manager
    from superset.exceptions import SupersetSecurityException

    fx = bootstrap_fixtures
    arbitrary_body = {
        "slice_id": fx.member_chart.id,
        "metrics": [
            {
                "expressionType": "SQL",
                "sqlExpression": "COUNT(*)",
                "label": "arbitrary",
            }
        ],
        "groupby": ["name"],
        "row_limit": 1000,
    }
    with acting_as(fx.viewer_user):
        with pytest.raises(SupersetSecurityException):
            security_manager.raise_for_access(
                query_context=_chart_data_request(fx.table, arbitrary_body)
            )


def _arbitrary_chart_data_body(slice_id: int) -> dict[str, Any]:
    """An arbitrary chart-data query body naming only ``slice_id``."""
    return {
        "slice_id": slice_id,
        "metrics": [
            {
                "expressionType": "SQL",
                "sqlExpression": "COUNT(*)",
                "label": "arbitrary",
            }
        ],
        "groupby": ["name"],
        "row_limit": 1000,
    }


def test_chart_data_slice_id_only_denied_for_viewer_with_promiscuous_off(
    bootstrap_fixtures: SimpleNamespace, promiscuous_off: None
) -> None:
    """Promiscuous-off variant of the chart-data case: with
    ``VIEWER_PROMISCUOUS_MODE`` off, the slice_id-only request gains
    nothing either — the denial does not depend on promiscuous mode."""
    from superset import security_manager
    from superset.exceptions import SupersetSecurityException

    fx = bootstrap_fixtures
    with acting_as(fx.viewer_user):
        with pytest.raises(SupersetSecurityException):
            security_manager.raise_for_access(
                query_context=_chart_data_request(
                    fx.table,
                    _arbitrary_chart_data_body(fx.member_chart.id),
                )
            )


def test_chart_data_slice_id_only_denied_for_editor_with_promiscuous_off(
    bootstrap_fixtures: SimpleNamespace, promiscuous_off: None
) -> None:
    """Editor variant of the chart-data case with promiscuous mode off:
    a dashboard editor posting a chart-data request with only the
    chart's ``slice_id`` and an arbitrary query body is denied too."""
    from superset import security_manager
    from superset.exceptions import SupersetSecurityException

    fx = bootstrap_fixtures
    with acting_as(fx.editor_user):
        with pytest.raises(SupersetSecurityException):
            security_manager.raise_for_access(
                query_context=_chart_data_request(
                    fx.table,
                    _arbitrary_chart_data_body(fx.editor_chart.id),
                )
            )


def test_chart_data_bound_request_still_works_for_dashboard_viewer(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """Positive control: the existing request-bound grant the bootstrap
    relies on — a chart-data request bound to the dashboard — authorizes
    the same viewer on the same dataset."""
    from superset import security_manager

    fx = bootstrap_fixtures
    with acting_as(fx.viewer_user):
        security_manager.raise_for_access(
            query_context=_chart_data_request(
                fx.table,
                {"dashboardId": fx.published.id, "slice_id": fx.member_chart.id},
            )
        )


def test_chart_data_bound_request_stays_denied_for_dashboard_editor(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """Editors are outside the promiscuous grant on chart data too: a
    request bound to a dashboard the user only edits is denied."""
    from superset import security_manager
    from superset.exceptions import SupersetSecurityException

    fx = bootstrap_fixtures
    with acting_as(fx.editor_user):
        with pytest.raises(SupersetSecurityException):
            security_manager.raise_for_access(
                query_context=_chart_data_request(
                    fx.table,
                    {
                        "dashboardId": fx.editor_dashboard.id,
                        "slice_id": fx.editor_chart.id,
                    },
                )
            )


def _run_bootstrap(
    fx: SimpleNamespace, query_string: str | None = None, **params: Any
) -> dict[str, Any] | None:
    from superset.commands.explore.get import GetExploreCommand
    from superset.commands.explore.parameters import CommandParameters

    params.setdefault("slice_id", fx.member_chart.id)
    command = GetExploreCommand(
        CommandParameters(
            permalink_key=None,
            form_data_key=None,
            datasource_id=None,
            datasource_type=None,
            **params,
        )
    )
    path = "/api/v1/explore/"
    if query_string:
        path = f"{path}?{query_string}"
    with current_app.test_request_context(path):
        return command.run()


def test_bootstrap_serves_member_chart_to_bound_viewer(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """End to end at the command layer: the bound bootstrap returns the
    chart and its dataset to the dashboard viewer."""
    fx = bootstrap_fixtures
    with acting_as(fx.viewer_user):
        result = _run_bootstrap(fx, dashboard_id=fx.published.id)
    assert result is not None
    assert result["slice"]["slice_id"] == fx.member_chart.id
    assert result["form_data"]["datasource"] == f"{fx.table.id}__table"


def test_bootstrap_retry_ignores_unusable_slice_ids(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """The retry only ever loads an integer slice id. A boolean
    ``slice_id`` in the request's form data must not be read as the
    integer it equals, and a missing chart must not be retried into
    existence — both fail closed with no chart served."""
    from urllib.parse import quote

    from superset.utils import json

    fx = bootstrap_fixtures
    query_string = "form_data=" + quote(json.dumps({"slice_id": True}))
    with acting_as(fx.viewer_user):
        result = _run_bootstrap(
            fx,
            query_string,
            slice_id=fx.editor_chart.id,
            dashboard_id=fx.published.id,
        )
    assert result is not None
    assert result["slice"] is None
    with acting_as(fx.viewer_user):
        result = _run_bootstrap(fx, slice_id=999999, dashboard_id=fx.published.id)
    assert result is not None
    assert result["slice"] is None


def test_bootstrap_serves_no_chart_without_the_binding(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """Without ``dashboard_id`` the same viewer gets the empty
    bootstrap shell: the chart is not served."""
    fx = bootstrap_fixtures
    with acting_as(fx.viewer_user):
        result = _run_bootstrap(fx)
    assert result is not None
    assert result["slice"] is None


def test_bootstrap_serves_no_chart_to_bound_viewer_with_promiscuous_off(
    bootstrap_fixtures: SimpleNamespace, promiscuous_off: None
) -> None:
    """With ``VIEWER_PROMISCUOUS_MODE`` off the binding alone grants
    nothing: the dashboard viewer is served no chart. This pins the
    grant to the request-bound promiscuous-mode grant — the earlier
    approach to issue 46003 granted dashboard viewers with promiscuous
    mode off instead, which this variant would have caught."""
    fx = bootstrap_fixtures
    with acting_as(fx.viewer_user):
        result = _run_bootstrap(fx, dashboard_id=fx.published.id)
    assert result is not None
    assert result["slice"] is None


def test_bootstrap_serves_no_chart_to_bound_editor(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """End to end: a dashboard editor is served no chart even with
    promiscuous mode on — the grant deliberately excludes editors."""
    fx = bootstrap_fixtures
    with acting_as(fx.editor_user):
        result = _run_bootstrap(
            fx,
            slice_id=fx.editor_chart.id,
            dashboard_id=fx.editor_dashboard.id,
        )
    assert result is not None
    assert result["slice"] is None


def test_bootstrap_serves_no_chart_to_bound_editor_with_promiscuous_off(
    bootstrap_fixtures: SimpleNamespace, promiscuous_off: None
) -> None:
    """The editor gets nothing with promiscuous mode off either."""
    fx = bootstrap_fixtures
    with acting_as(fx.editor_user):
        result = _run_bootstrap(
            fx,
            slice_id=fx.editor_chart.id,
            dashboard_id=fx.editor_dashboard.id,
        )
    assert result is not None
    assert result["slice"] is None


def test_bootstrap_retry_uses_form_data_slice_id(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """The retry serves the chart ``get_form_data`` dropped. When the
    request's form data names one chart and the ``slice_id`` param names
    another, ``get_form_data`` tries the form-data chart first — the
    retry must follow it, not the param, or it can serve a different
    chart than the one that was dropped (issue 46003)."""
    from urllib.parse import quote

    from superset.utils import json

    fx = bootstrap_fixtures
    query_string = "form_data=" + quote(json.dumps({"slice_id": fx.member_chart.id}))
    with acting_as(fx.viewer_user):
        result = _run_bootstrap(
            fx,
            query_string,
            slice_id=fx.editor_chart.id,
            dashboard_id=fx.published.id,
        )
    assert result is not None
    assert result["slice"]["slice_id"] == fx.member_chart.id
    assert result["form_data"]["datasource"] == f"{fx.table.id}__table"


def _add_used_and_unused_fields(fx: SimpleNamespace) -> None:
    """Give the member chart's dataset fields it uses and fields it does not."""
    from superset.connectors.sqla.models import SqlMetric, TableColumn
    from superset.utils import json

    fx.session.add_all(
        [
            TableColumn(column_name="used_col", table_id=fx.table.id),
            TableColumn(column_name="unused_col", table_id=fx.table.id),
            SqlMetric(
                metric_name="used_metric",
                expression="COUNT(*)",
                table_id=fx.table.id,
            ),
            SqlMetric(
                metric_name="unused_metric",
                expression="SUM(1)",
                table_id=fx.table.id,
            ),
        ]
    )
    fx.member_chart.params = json.dumps(
        {
            "datasource": f"{fx.table.id}__table",
            "viz_type": "table",
            "groupby": ["used_col"],
            "metrics": ["used_metric"],
        }
    )
    fx.session.flush()
    fx.session.expire_all()


def test_bound_bootstrap_trims_dataset_and_lists_only_openable_dashboards(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """A bound load returns the trimmed dataset shape the dashboard's own
    /datasets endpoint serves — only the columns and metrics this chart
    uses — and lists only the dashboards the viewer can open. The chart
    also sits on the unpublished ``draft`` (viewer listed, but not
    openable) and on a published dashboard the viewer is not listed on;
    neither may appear in the bound bootstrap's metadata."""
    from superset.models.dashboard import Dashboard
    from superset.subjects.models import Subject

    fx = bootstrap_fixtures
    _add_used_and_unused_fields(fx)
    other_subject = fx.session.query(Subject).filter_by(user_id=fx.editor_user.id).one()
    private = Dashboard(
        dashboard_title="private",
        slug="private",
        published=True,
        slices=[fx.member_chart],
        viewers=[other_subject],
    )
    fx.session.add(private)
    fx.session.flush()
    fx.session.expire_all()

    with acting_as(fx.viewer_user):
        result = _run_bootstrap(fx, dashboard_id=fx.published.id)
    assert result is not None
    assert [c["column_name"] for c in result["dataset"]["columns"]] == ["used_col"]
    assert [m["metric_name"] for m in result["dataset"]["metrics"]] == ["used_metric"]
    assert result["metadata"]["dashboards"] == [
        {"id": fx.published.id, "dashboard_title": "published"}
    ]


def test_unbound_bootstrap_dataset_and_dashboards_unchanged(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """Trimming and dashboard filtering are bound-load only: a user with
    standalone access loading the same chart unbound still gets the full
    dataset definition and every dashboard containing the chart."""
    from flask_appbuilder.security.sqla.models import Role

    fx = bootstrap_fixtures
    _add_used_and_unused_fields(fx)
    fx.viewer_user.roles = [Role(name="Admin")]
    with acting_as(fx.viewer_user):
        result = _run_bootstrap(fx)
    assert result is not None
    assert {c["column_name"] for c in result["dataset"]["columns"]} == {
        "used_col",
        "unused_col",
    }
    assert {m["metric_name"] for m in result["dataset"]["metrics"]} == {
        "used_metric",
        "unused_metric",
    }
    assert {d["id"] for d in result["metadata"]["dashboards"]} == {
        fx.published.id,
        fx.draft.id,
    }


def test_bound_bootstrap_keeps_full_dataset_for_user_with_own_access(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """Trimming is only for loads that needed the dashboard grant. A
    listed viewer who can already open the chart on their own gets the
    full dataset definition and every dashboard containing the chart,
    even on a bound load."""
    from flask_appbuilder.security.sqla.models import Role

    fx = bootstrap_fixtures
    _add_used_and_unused_fields(fx)
    fx.viewer_user.roles = [Role(name="Admin")]
    with acting_as(fx.viewer_user):
        result = _run_bootstrap(fx, dashboard_id=fx.published.id)
    assert result is not None
    assert {c["column_name"] for c in result["dataset"]["columns"]} == {
        "used_col",
        "unused_col",
    }
    assert {m["metric_name"] for m in result["dataset"]["metrics"]} == {
        "used_metric",
        "unused_metric",
    }
    assert {d["id"] for d in result["metadata"]["dashboards"]} == {
        fx.published.id,
        fx.draft.id,
    }


def test_bound_bootstrap_result_is_json_serializable(
    bootstrap_fixtures: SimpleNamespace, promiscuous: None
) -> None:
    """The API returns the bootstrap through Flask's JSON provider, so the
    trimmed dataset must not carry values it can't encode (such as a set)."""
    from flask import current_app

    fx = bootstrap_fixtures
    _add_used_and_unused_fields(fx)
    with acting_as(fx.viewer_user):
        result = _run_bootstrap(fx, dashboard_id=fx.published.id)
    assert result is not None
    assert isinstance(result["dataset"]["column_names"], list)
    current_app.json.dumps(result)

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
"""Unit tests for Superset"""

from typing import Any
from unittest.mock import Mock, patch

import pytest
from flask import current_app, g

from superset import db, security_manager
from superset.charts.schemas import ChartDataQueryContextSchema
from superset.common.chart_data import ChartDataResultType
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable
from superset.daos.dashboard import EmbeddedDashboardDAO
from superset.exceptions import SupersetSecurityException
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.security.guest_token import GuestTokenResourceType
from superset.utils import json
from superset.utils.core import get_example_default_schema
from superset.utils.database import get_example_database
from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.fixtures.birth_names_dashboard import (
    load_birth_names_dashboard_with_slices_class_scope,  # noqa: F401
    load_birth_names_data,  # noqa: F401
)
from tests.integration_tests.fixtures.world_bank_dashboard import (
    load_world_bank_dashboard_with_slices,  # noqa: F401
    load_world_bank_dashboard_with_slices_class_scope,  # noqa: F401
    load_world_bank_data,  # noqa: F401
)


@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    EMBEDDED_SUPERSET=True,
)
class TestGuestUserSecurity(SupersetTestCase):
    def authorized_guest(self):
        return security_manager.get_guest_user_from_token(
            {"user": {}, "resources": [{"type": "dashboard", "id": "some-uuid"}]}
        )

    def test_is_guest_user__regular_user(self):
        is_guest = security_manager.is_guest_user(security_manager.find_user("admin"))
        assert not is_guest

    def test_is_guest_user__anonymous(self):
        is_guest = security_manager.is_guest_user(security_manager.get_anonymous_user())
        assert not is_guest

    def test_is_guest_user__guest_user(self):
        is_guest = security_manager.is_guest_user(self.authorized_guest())
        assert is_guest

    @patch.dict(
        "superset.extensions.feature_flag_manager._feature_flags",
        EMBEDDED_SUPERSET=False,
    )
    def test_is_guest_user__flag_off(self):
        is_guest = security_manager.is_guest_user(self.authorized_guest())
        assert not is_guest

    def test_get_guest_user__regular_user(self):
        g.user = security_manager.find_user("admin")
        guest_user = security_manager.get_current_guest_user_if_guest()
        assert guest_user is None

    def test_get_guest_user__anonymous_user(self):
        g.user = security_manager.get_anonymous_user()
        guest_user = security_manager.get_current_guest_user_if_guest()
        assert guest_user is None

    def test_get_guest_user__guest_user(self):
        g.user = self.authorized_guest()
        guest_user = security_manager.get_current_guest_user_if_guest()
        assert guest_user == g.user

    def test_get_guest_user_roles_explicit(self):
        guest = self.authorized_guest()
        roles = security_manager.get_user_roles(guest)
        assert guest.roles == roles

    def test_get_guest_user_roles_implicit(self):
        guest = self.authorized_guest()
        g.user = guest

        roles = security_manager.get_user_roles()
        assert guest.roles == roles


@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    EMBEDDED_SUPERSET=True,
)
@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices_class_scope")
class TestGuestUserDashboardAccess(SupersetTestCase):
    def setUp(self) -> None:
        self.dash = self.get_dash_by_slug("births")
        self.embedded = EmbeddedDashboardDAO.upsert_for_dashboard(self.dash, [])
        self.authorized_guest = security_manager.get_guest_user_from_token(
            {
                "user": {},
                "resources": [
                    {
                        "type": GuestTokenResourceType.DASHBOARD,
                        "id": str(self.embedded.uuid),
                    }
                ],
                "iat": 10,
                "exp": 20,
                "rls_rules": [],
            }
        )
        self.unauthorized_guest = security_manager.get_guest_user_from_token(
            {
                "user": {},
                "resources": [
                    {
                        "type": GuestTokenResourceType.DASHBOARD,
                        "id": "06383667-3e02-4e5e-843f-44e9c5896b6c",
                    }
                ],
                "iat": 10,
                "exp": 20,
                "rls_rules": [],
            }
        )

    def test_has_guest_access__regular_user(self):
        g.user = security_manager.find_user("admin")
        has_guest_access = security_manager.has_guest_access(self.dash)
        assert not has_guest_access

    def test_has_guest_access__anonymous_user(self):
        g.user = security_manager.get_anonymous_user()
        has_guest_access = security_manager.has_guest_access(self.dash)
        assert not has_guest_access

    def test_has_guest_access__authorized_guest_user(self):
        g.user = self.authorized_guest
        has_guest_access = security_manager.has_guest_access(self.dash)
        assert has_guest_access

    def test_has_guest_access__authorized_guest_user__non_zero_resource_index(self):
        # set up a user who has authorized access, plus another resource
        guest = self.authorized_guest
        guest.resources = [
            {"type": "dashboard", "id": "not-a-real-id"}
        ] + guest.resources
        g.user = guest

        has_guest_access = security_manager.has_guest_access(self.dash)
        assert has_guest_access

    def test_has_guest_access__unauthorized_guest_user__different_resource_id(self):
        g.user = security_manager.get_guest_user_from_token(
            {
                "user": {},
                "resources": [{"type": "dashboard", "id": "not-a-real-id"}],
            }
        )
        has_guest_access = security_manager.has_guest_access(self.dash)
        assert not has_guest_access

    def test_has_guest_access__unauthorized_guest_user__different_resource_type(self):
        g.user = security_manager.get_guest_user_from_token(
            {"user": {}, "resources": [{"type": "dirt", "id": self.embedded.uuid}]}
        )
        has_guest_access = security_manager.has_guest_access(self.dash)
        assert not has_guest_access

    def test_raise_for_dashboard_access_as_guest(self):
        g.user = self.authorized_guest

        security_manager.raise_for_access(dashboard=self.dash)

    def test_raise_for_access_dashboard_as_unauthorized_guest(self):
        g.user = self.unauthorized_guest

        with self.assertRaises(SupersetSecurityException):  # noqa: PT027
            security_manager.raise_for_access(dashboard=self.dash)

    def test_raise_for_access_dashboard_as_guest_no_rbac(self):
        """
        Test that guest account has no access to other dashboards.

        A bug in the ``raise_for_access`` logic allowed the guest user to
        fetch data from other dashboards, as long as the other dashboard:

          - was not embedded AND
            - was not published OR
            - had at least 1 datasource that the user had access to.

        """
        g.user = self.unauthorized_guest

        # Create a draft dashboard that is not embedded
        dash = Dashboard()
        dash.dashboard_title = "My Dashboard"
        dash.published = False
        db.session.add(dash)
        db.session.commit()

        with self.assertRaises(SupersetSecurityException):  # noqa: PT027
            security_manager.raise_for_access(dashboard=dash)

        db.session.delete(dash)
        db.session.commit()


@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    EMBEDDED_SUPERSET=True,
)
@pytest.mark.usefixtures(
    "create_dataset",
    "load_birth_names_dashboard_with_slices_class_scope",
    "load_world_bank_dashboard_with_slices_class_scope",
)
class TestGuestUserDatasourceAccess(SupersetTestCase):
    """
    Guest users should only have access to datasources that are associated with a
    dashboard they have access to, and only with that dashboard context present
    """

    @pytest.fixture(scope="class")
    def create_dataset(self):
        with self.create_app().app_context():
            dataset = SqlaTable(
                table_name="dummy_sql_table",
                database=get_example_database(),
                schema=get_example_default_schema(),
                sql="select 123 as intcol, 'abc' as strcol",
            )
            db.session.add(dataset)
            db.session.commit()

            yield dataset

            # rollback
            db.session.delete(dataset)
            db.session.commit()

    def setUp(self) -> None:
        self.dash = self.get_dash_by_slug("births")
        self.other_dash = self.get_dash_by_slug("world_health")
        self.embedded = EmbeddedDashboardDAO.upsert_for_dashboard(self.dash, [])
        self.authorized_guest = security_manager.get_guest_user_from_token(
            {
                "user": {},
                "resources": [
                    {
                        "type": GuestTokenResourceType.DASHBOARD,
                        "id": str(self.embedded.uuid),
                    }
                ],
                "iat": 10,
                "exp": 20,
                "rls_rules": [],
            }
        )
        self.unauthorized_guest = security_manager.get_guest_user_from_token(
            {
                "user": {},
                "resources": [
                    {
                        "type": GuestTokenResourceType.DASHBOARD,
                        "id": "06383667-3e02-4e5e-843f-44e9c5896b6c",
                    }
                ],
                "iat": 10,
                "exp": 20,
                "rls_rules": [],
            }
        )
        self.chart = self.get_slice("Girls")
        self.datasource = self.chart.datasource
        self.other_chart = self.get_slice("Treemap")
        self.other_datasource = self.other_chart.datasource
        self.native_filter_datasource = (
            db.session.query(SqlaTable).filter_by(table_name="dummy_sql_table").first()
        )
        self.dash.json_metadata = json.dumps(
            {
                "native_filter_configuration": [
                    {
                        "id": "NATIVE_FILTER-ABCDEFGH",
                        "targets": [{"datasetId": self.native_filter_datasource.id}],
                    },
                ]
            }
        )

    def test_raise_for_access__happy_path(self):
        g.user = self.authorized_guest
        for kwarg in ["query_context"]:
            security_manager.raise_for_access(
                **{
                    kwarg: Mock(
                        datasource=self.datasource,
                        form_data={
                            "dashboardId": self.dash.id,
                            "slice_id": self.chart.id,
                            "metrics": self.chart.params_dict["metrics"],
                        },
                        slice_=self.chart,
                        queries=[],
                    )
                }
            )

    def test_raise_for_access__native_filter_happy_path(self):
        g.user = self.authorized_guest
        for kwarg in ["query_context"]:
            security_manager.raise_for_access(
                **{
                    kwarg: Mock(
                        datasource=self.native_filter_datasource,
                        form_data={
                            "dashboardId": self.dash.id,
                            "native_filter_id": "NATIVE_FILTER-ABCDEFGH",
                            "type": "NATIVE_FILTER",
                            "slice_id": self.chart.id,
                            "metrics": self.chart.params_dict["metrics"],
                        },
                        slice_=self.chart,
                        queries=[],
                    )
                }
            )

    def test_raise_for_access__no_dashboard_in_form_data(self):
        g.user = self.authorized_guest
        for kwarg in ["query_context"]:
            with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                security_manager.raise_for_access(
                    **{
                        kwarg: Mock(
                            datasource=self.datasource,
                            form_data={
                                "slice_id": self.chart.id,
                            },
                        )
                    }
                )

    def test_raise_for_access__drill_to_detail_happy_path(self):
        """
        Drill to Detail: no slice_id in form_data, datasource is on the dashboard
        the embedded user has access to, and the guest role holds the
        ``can_samples`` permission ``/datasource/samples`` requires.
        """
        guest_role = security_manager.find_role(current_app.config["GUEST_ROLE_NAME"])
        perm_view = security_manager.find_permission_view_menu(
            "can_samples", "Datasource"
        )
        # Remove the permission afterwards only if this test added it, so a
        # role that already held it is left as it was.
        added_permission = perm_view not in guest_role.permissions
        if added_permission:
            security_manager.add_permission_role(guest_role, perm_view)
        g.user = self.authorized_guest
        try:
            for kwarg in ["query_context"]:
                security_manager.raise_for_access(
                    **{
                        kwarg: Mock(
                            datasource=self.datasource,
                            form_data={
                                "dashboardId": self.dash.id,
                            },
                            slice_=None,
                            queries=[],
                        )
                    }
                )
        finally:
            if added_permission:
                security_manager.del_permission_role(guest_role, perm_view)

    def test_raise_for_access__drill_to_detail_without_samples_permission(self):
        """
        Drill to Detail is denied when the guest role lacks ``can_samples`` on
        ``Datasource`` (the stock guest role), even though the datasource is on
        the dashboard.
        """
        g.user = self.authorized_guest
        for kwarg in ["query_context"]:
            with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                security_manager.raise_for_access(
                    **{
                        kwarg: Mock(
                            datasource=self.datasource,
                            form_data={
                                "dashboardId": self.dash.id,
                            },
                            slice_=None,
                            queries=[Mock(result_type="drill_detail")],
                        )
                    }
                )

    def _display_control_query_context(self, query: QueryObject) -> Mock:
        """
        A chartless display-control request as the dashboard sends it: the
        customization's id as ``native_filter_id``, and a single query.
        """
        return Mock(
            datasource=self.datasource,
            form_data={
                "dashboardId": self.dash.id,
                "type": "CHART_CUSTOMIZATION",
                "native_filter_id": "CHART_CUSTOMIZATION-ABCDEFGH",
            },
            slice_=None,
            result_type=ChartDataResultType.FULL,
            queries=[query],
        )

    def test_raise_for_access__display_control_options_without_samples_permission(
        self,
    ):
        """
        Dashboard display controls (dynamic group by, time column, time grain)
        look up a member datasource's column or time grain options without a
        chart, with empty columns, metrics and orderby. Those lookups select
        nothing, so the stock guest role keeps access to them.
        """
        g.user = self.authorized_guest
        for result_type in [
            ChartDataResultType.COLUMNS,
            ChartDataResultType.TIMEGRAINS,
        ]:
            security_manager.raise_for_access(
                query_context=self._display_control_query_context(
                    QueryObject(
                        datasource=self.datasource,
                        result_type=result_type,
                        columns=[],
                        metrics=[],
                        orderby=[],
                    )
                )
            )

    def test_raise_for_access__display_control_with_selection_needs_samples(self):
        """
        A chartless request typed as column or time grain options that also
        names columns or a filter is a selection, so the stock guest role
        (without ``can_samples`` on ``Datasource``) is refused.
        """
        g.user = self.authorized_guest
        for selection in [
            {"columns": ["name"]},
            {"filters": [{"col": "name", "op": "==", "val": "Aaron"}]},
            {"granularity": "ds"},
        ]:
            with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                security_manager.raise_for_access(
                    query_context=self._display_control_query_context(
                        QueryObject(
                            datasource=self.datasource,
                            result_type=ChartDataResultType.COLUMNS,
                            **selection,
                        )
                    )
                )

    def _post_display_control_csv(
        self, query: dict[str, Any], native_filter_id: str | None = None
    ) -> tuple[Any, Mock]:
        """
        Post a chartless display-control request to ``/api/v1/chart/data`` as
        an embedded guest, as a CSV export that announces enough rows to be
        streamed. ``native_filter_id`` is sent in the form data when given.
        Returns the response and the patched streaming command.
        """
        db.session.commit()
        token = security_manager.create_guest_access_token(
            {"username": "display_control_guest"},
            [{"type": GuestTokenResourceType.DASHBOARD, "id": str(self.embedded.uuid)}],
            [],
        )
        headers = {
            current_app.config["GUEST_TOKEN_HEADER_NAME"]: token.decode("utf-8")
            if isinstance(token, bytes)
            else token
        }
        form_data: dict[str, Any] = {
            "dashboardId": self.dash.id,
            "type": "CHART_CUSTOMIZATION",
        }
        if native_filter_id is not None:
            form_data["native_filter_id"] = native_filter_id
        body = {
            "datasource": {"id": self.chart.datasource_id, "type": "table"},
            "queries": [query],
            "form_data": form_data,
            "result_format": "csv",
            "result_type": "full",
        }
        # A previous test in the class can leave an anonymous user cached on
        # ``g``, which would be used instead of the guest token.
        g.pop("_login_user", None)
        # Other test modules leave the shared guest role without permissions;
        # grant what this request needs and remove only what was added here.
        guest_role = security_manager.find_role(current_app.config["GUEST_ROLE_NAME"])
        added_permissions = [
            permission
            for permission in (
                security_manager.find_permission_view_menu("can_read", "Chart"),
                security_manager.find_permission_view_menu("can_csv", "Superset"),
            )
            if permission not in guest_role.permissions
        ]
        for permission in added_permissions:
            security_manager.add_permission_role(guest_role, permission)
        threshold = current_app.config["CSV_STREAMING_ROW_THRESHOLD"]
        try:
            with patch(
                "superset.charts.data.api.StreamingCSVExportCommand"
            ) as streaming_command:
                response = self.client.post(
                    "/api/v1/chart/data",
                    data={
                        "form_data": json.dumps(body),
                        "expected_rows": str(threshold + 1),
                    },
                    headers=headers,
                )
        finally:
            for permission in added_permissions:
                security_manager.del_permission_role(guest_role, permission)
        return response, streaming_command

    def test_chart_data__display_control_csv_with_selection_is_not_streamed(self):
        """
        A guest's chartless CSV request typed ``columns`` that names columns is
        refused without ``can_samples``, and never reaches the streaming
        command. It carries no ``native_filter_id``, so the ``can_samples``
        check on the chartless path is what decides it.
        """
        response, streaming_command = self._post_display_control_csv(
            {"result_type": "columns", "columns": ["name"], "row_limit": 1000000}
        )
        assert response.status_code == 403
        streaming_command.assert_not_called()

    def test_chart_data__display_control_csv_options_are_not_streamed(self):
        """
        A guest's chartless CSV request for column options alone is allowed,
        and is answered on the regular path, which dispatches on the query's
        result type, rather than by the streaming command.
        """
        response, streaming_command = self._post_display_control_csv(
            {"result_type": "columns", "columns": [], "metrics": [], "orderby": []},
            native_filter_id="CHART_CUSTOMIZATION-ABCDEFGH",
        )
        assert response.status_code == 200
        streaming_command.assert_not_called()

    def test_raise_for_access__drill_to_detail_datasource_not_on_dashboard(self):
        """
        Drill to Detail is denied when the target datasource is not associated
        with the dashboard the embedded user has access to.
        """
        g.user = self.authorized_guest
        for kwarg in ["query_context"]:
            with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                security_manager.raise_for_access(
                    **{
                        kwarg: Mock(
                            datasource=self.other_datasource,
                            form_data={
                                "dashboardId": self.dash.id,
                            },
                            slice_=None,
                            queries=[],
                        )
                    }
                )

    def test_raise_for_access__drill_by_happy_path(self):
        """
        Drill By: slice_id=0 (sentinel), chart_id points to a chart on the dashboard
        whose datasource matches, the requested groupby column is drillable and the
        embedded user has access to.
        """
        g.user = self.authorized_guest
        for kwarg in ["query_context"]:
            security_manager.raise_for_access(
                **{
                    kwarg: Mock(
                        datasource=self.datasource,
                        form_data={
                            "dashboardId": self.dash.id,
                            "slice_id": 0,
                            "chart_id": self.chart.id,
                            "groupby": ["gender"],
                        },
                        slice_=None,
                        queries=[],
                    )
                }
            )

    def _drill_by_query_context(self, queries: list[Mock]) -> Mock:
        """A Drill By request from the "Girls" table chart, grouped by gender."""
        return Mock(
            datasource=self.datasource,
            form_data={
                "dashboardId": self.dash.id,
                "slice_id": 0,
                "chart_id": self.chart.id,
                "groupby": ["gender"],
            },
            slice_=None,
            queries=queries,
            result_type="full",
        )

    def test_raise_for_access__drill_by_modal_request(self) -> None:
        """
        Drill By: the query the Drill By modal sends for a table chart (the
        drilled column plus the chart's own metrics) is accepted.
        """
        g.user = self.authorized_guest
        metrics: list[Any] = self.chart.params_dict["metrics"]
        security_manager.raise_for_access(
            query_context=self._drill_by_query_context(
                [
                    Mock(
                        columns=["gender"],
                        metrics=metrics,
                        orderby=[[metrics[0], False]],
                        is_timeseries=False,
                        granularity=None,
                        series_limit_metric=None,
                        timeseries_limit_metric=None,
                        result_type="full",
                        extras={},
                        series_columns=[],
                        annotation_layers=[],
                        filter=[],
                    )
                ]
            )
        )

    def test_raise_for_access__drill_by_query_not_built_from_chart(self) -> None:
        """
        Drill By is denied when the executed query is not the source chart's
        query regrouped by drillable dimensions: an adhoc column, an ungrouped
        query, or a metric the chart does not have.
        """
        g.user = self.authorized_guest
        metrics: list[Any] = self.chart.params_dict["metrics"]
        adhoc_column: dict[str, Any] = {
            "label": "x",
            "sqlExpression": "UPPER(name)",
            "expressionType": "SQL",
        }
        other_metric: dict[str, Any] = {
            "expressionType": "SQL",
            "sqlExpression": "MAX(num)",
            "label": "m",
        }
        cases: dict[str, dict[str, Any]] = {
            "adhoc column": {"columns": ["gender", adhoc_column], "metrics": metrics},
            "ungrouped query": {"columns": ["gender"], "metrics": None},
            "metric not on chart": {"columns": ["gender"], "metrics": [other_metric]},
            "order-by not on chart": {
                "columns": ["gender"],
                "metrics": metrics,
                "orderby": [[other_metric, True]],
            },
        }
        for name, fields in cases.items():
            query: Mock = Mock(
                orderby=[],
                is_timeseries=False,
                granularity=None,
                series_limit_metric=None,
                timeseries_limit_metric=None,
                result_type="full",
                extras={},
                series_columns=[],
                annotation_layers=[],
                filter=[],
            )
            query.configure_mock(**fields)
            with self.subTest(name):
                with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                    security_manager.raise_for_access(
                        query_context=self._drill_by_query_context([query])
                    )

    def test_raise_for_access__drill_by_chart_not_on_dashboard(self):
        """
        Drill By is denied when chart_id refers to a chart that is not on the
        dashboard the embedded user has access to.
        """
        g.user = self.authorized_guest
        for kwarg in ["query_context"]:
            with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                security_manager.raise_for_access(
                    **{
                        kwarg: Mock(
                            datasource=self.other_datasource,
                            form_data={
                                "dashboardId": self.dash.id,
                                "slice_id": 0,
                                "chart_id": self.other_chart.id,
                                "groupby": ["gender"],
                            },
                            slice_=None,
                            queries=[],
                        )
                    }
                )

    def test_raise_for_access__drill_by_columns_not_drillable(self):
        """
        Drill By is denied when the requested groupby columns are not marked as
        drillable (groupby=True) on the datasource.
        """
        g.user = self.authorized_guest
        for kwarg in ["query_context"]:
            with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                security_manager.raise_for_access(
                    **{
                        kwarg: Mock(
                            datasource=self.datasource,
                            form_data={
                                "dashboardId": self.dash.id,
                                "slice_id": 0,
                                "chart_id": self.chart.id,
                                "groupby": ["__not_a_drillable_column__"],
                            },
                            slice_=None,
                            queries=[],
                        )
                    }
                )

    def test_raise_for_access__deck_multi_layer_request(self) -> None:
        """
        A deck.gl Multiple Layers container on the dashboard renders a layer
        chart that is not placed on the dashboard itself. The layer request
        Multi.tsx sends (``result_type: results``) is granted; the same request
        asking for ``samples`` or ``drill_detail`` is rejected. The request may
        repeat the SQL filters the container and the layer chart were saved
        with, and no other SQL.
        """
        datasource = self.datasource
        assert datasource is not None
        layer = Slice(
            slice_name="Layer chart",
            viz_type="deck_scatter",
            datasource_id=datasource.id,
            datasource_type=datasource.type,
            params=json.dumps(
                {
                    "viz_type": "deck_scatter",
                    "adhoc_filters": [
                        {
                            "expressionType": "SQL",
                            "clause": "WHERE",
                            "sqlExpression": "num > 0",
                        }
                    ],
                }
            ),
        )
        db.session.add(layer)
        db.session.flush()
        container = Slice(
            slice_name="Multiple layers",
            viz_type="deck_multi",
            datasource_id=datasource.id,
            datasource_type=datasource.type,
            params=json.dumps(
                {
                    "viz_type": "deck_multi",
                    "deck_slices": [layer.id],
                    "adhoc_filters": [
                        {
                            "expressionType": "SQL",
                            "clause": "WHERE",
                            "sqlExpression": "gender = 'girl'",
                        }
                    ],
                }
            ),
        )
        db.session.add(container)
        self.dash.slices.append(container)
        db.session.flush()

        # What ``processFilters`` composes from both charts' saved filters.
        saved_where = "(num > 0) AND (gender = 'girl')"

        def layer_payload(
            result_type: str,
            where: str = saved_where,
            **form_data: Any,
        ) -> dict[str, Any]:
            return {
                "datasource": {"id": datasource.id, "type": datasource.type},
                "queries": [
                    {"columns": ["gender"], "metrics": [], "extras": {"where": where}}
                ],
                "form_data": {
                    "viz_type": "deck_scatter",
                    "slice_id": layer.id,
                    "parent_slice_id": container.id,
                    "dashboardId": self.dash.id,
                    **form_data,
                },
                "result_type": result_type,
                "result_format": "json",
            }

        try:
            # The embedded dashboard's uuid is assigned by the flush above, so
            # the token is built here rather than taken from ``setUp``.
            g.user = security_manager.get_guest_user_from_token(
                {
                    "user": {},
                    "resources": [
                        {
                            "type": GuestTokenResourceType.DASHBOARD,
                            "id": str(self.embedded.uuid),
                        }
                    ],
                    "iat": 10,
                    "exp": 20,
                    "rls_rules": [],
                }
            )
            query_context = ChartDataQueryContextSchema().load(layer_payload("results"))
            # The layer resolves to no stored chart for the guest.
            assert query_context.slice_ is None
            query_context.raise_for_access()

            for result_type in ("samples", "drill_detail"):
                query_context = ChartDataQueryContextSchema().load(
                    layer_payload(result_type)
                )
                with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                    query_context.raise_for_access()

            for payload in (
                # SQL neither chart was saved with.
                layer_payload("results", where="(num > 1)"),
                layer_payload("results", where=f"{saved_where} AND (num > 1)"),
                # A dashboard id that is not one.
                layer_payload("results", dashboardId={"id": self.dash.id}),
            ):
                query_context = ChartDataQueryContextSchema().load(payload)
                assert query_context.slice_ is None
                with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                    query_context.raise_for_access()
        finally:
            self.dash.slices.remove(container)
            db.session.delete(container)
            db.session.delete(layer)
            db.session.commit()

    def test_raise_for_access__chart_not_on_dashboard(self):
        g.user = self.authorized_guest
        for kwarg in ["query_context"]:
            with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                security_manager.raise_for_access(
                    **{
                        kwarg: Mock(
                            datasource=self.other_datasource,
                            form_data={
                                "dashboardId": self.dash.id,
                                "slice_id": self.other_chart.id,
                            },
                        )
                    }
                )

    def test_raise_for_access__chart_doesnt_belong_to_datasource(self):
        g.user = self.authorized_guest
        for kwarg in ["query_context"]:
            with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                security_manager.raise_for_access(
                    **{
                        kwarg: Mock(
                            datasource=self.other_datasource,
                            form_data={
                                "dashboardId": self.dash.id,
                                "slice_id": self.chart.id,
                            },
                        )
                    }
                )

    def test_raise_for_access__native_filter_no_id_in_form_data(self):
        g.user = self.authorized_guest
        for kwarg in ["query_context"]:
            with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                security_manager.raise_for_access(
                    **{
                        kwarg: Mock(
                            datasource=self.native_filter_datasource,
                            form_data={
                                "dashboardId": self.dash.id,
                                "type": "NATIVE_FILTER",
                                "slice_id": self.chart.id,
                                "metrics": self.chart.params_dict["metrics"],
                            },
                            slice_=self.chart,
                            queries=[],
                        )
                    }
                )

    def test_raise_for_access__native_filter_datasource_not_associated(self):
        g.user = self.authorized_guest
        for kwarg in ["query_context"]:
            with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                security_manager.raise_for_access(
                    **{
                        kwarg: Mock(
                            datasource=self.other_datasource,
                            form_data={
                                "dashboardId": self.dash.id,
                                "native_filter_id": "NATIVE_FILTER-ABCDEFGH",
                                "type": "NATIVE_FILTER",
                                "slice_id": self.chart.id,
                                "metrics": self.chart.params_dict["metrics"],
                            },
                            slice_=self.chart,
                            queries=[],
                        )
                    }
                )

    @patch.dict(
        "superset.extensions.feature_flag_manager._feature_flags",
        EMBEDDED_SUPERSET=False,
    )
    def test_raise_for_access__embedded_feature_flag_off(self):
        g.user = self.authorized_guest
        for kwarg in ["query_context"]:
            with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                security_manager.raise_for_access(
                    **{
                        kwarg: Mock(
                            datasource=self.datasource,
                            form_data={
                                "dashboardId": self.dash.id,
                                "slice_id": self.chart.id,
                            },
                        )
                    }
                )

    def test_raise_for_access__unauthorized_guest_user(self):
        g.user = self.unauthorized_guest
        for kwarg in ["query_context"]:
            with self.assertRaises(SupersetSecurityException):  # noqa: PT027
                security_manager.raise_for_access(
                    **{
                        kwarg: Mock(
                            datasource=self.datasource,
                            form_data={
                                "dashboardId": self.dash.id,
                                "slice_id": self.chart.id,
                            },
                        )
                    }
                )

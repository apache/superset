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
# isort:skip_file
"""Unit tests for Superset"""

import logging
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from io import BytesIO
from time import sleep, time as now_epoch
from unittest.mock import ANY, MagicMock, patch
from zipfile import is_zipfile, ZipFile
from werkzeug.test import TestResponse

from flask import current_app
from cachelib import SimpleCache

from tests.integration_tests.insert_chart_mixin import InsertChartMixin

from typing import Any
from parameterized import parameterized

from flask_appbuilder.security.sqla.models import User

import pytest
import rison
import yaml

from flask import g
from freezegun import freeze_time
from sqlalchemy import and_, event, false, func, select
from sqlalchemy.sql import Select
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.orm.exc import StaleDataError
from superset import db, security_manager  # noqa: F401
from superset.extensions import feature_flag_manager
from superset.commands.dashboard.exceptions import DashboardDeleteFailedError
from superset.commands.dashboard.permalink.create import CreateDashboardPermalinkCommand
from superset.daos.dashboard import (
    DashboardDAO,
    EmbeddedDashboardDAO,
    MISSING_CHART_PLACEHOLDER,
    reconcile_position_json,
)
from superset.dashboards.excel_export.email import ERROR_UNBOUNDED
from superset.dashboards.excel_export.sync_budget import InlineExportPlan
from superset.exceptions import (
    AcquireDistributedLockFailedException,
    LockAlreadyHeldException,
    ReleaseDistributedLockFailedException,
)
from superset.security.guest_token import GuestTokenResourceType, GuestUser
from superset.models.dashboard import Dashboard, dashboard_slices
from superset.commands.dashboard.update import UpdateDashboardCommand
from superset.models.core import FavStar, FavStarClassName
from superset.reports.models import ReportSchedule, ReportScheduleType
from superset.models.slice import Slice
from superset.subjects.models import Subject
from superset.subjects.types import SubjectType
from superset.tags.models import Tag, TaggedObject, TagType, ObjectType
from superset.utils.core import backend, override_user
from superset.utils.screenshots import (
    ScreenshotCacheError,
    ScreenshotCachePayload,
    StatusValues,
)
from superset.utils import json

from tests.conftest import with_config
from tests.integration_tests.base_api_tests import ApiEditorsTestCaseMixin
from tests.integration_tests.base_tests import (
    subjects_from_users,
    SupersetTestCase,
    user_is_editor,
)
from tests.integration_tests.conftest import with_feature_flags
from tests.integration_tests.constants import (
    ADMIN_USERNAME,
    ALPHA_USERNAME,
    GAMMA_USERNAME,
)
from tests.integration_tests.fixtures.dashboard_access import (
    ALPHA_USER1,
    GAMMA_USER1,
    GAMMA_USER2,
    GAMMA_USER3,
    ALPHA_DRAFT_DASHBOARD_SLUG,
    CHART_NAME,
    PUBLISHED_DASHBOARD_SLUG,
    UNPUBLISHED_DASHBOARD_SLUG,
    dashboard_with_chart_and_users,  # noqa: F401
)
from tests.integration_tests.fixtures.importexport import (
    chart_config,
    database_config,
    dashboard_config,
    dashboard_export,
    dashboard_metadata_config,
    dataset_config,
)
from tests.integration_tests.fixtures.public_role import (
    public_role_like_gamma_scoped,  # noqa: F401
)
from tests.integration_tests.fixtures.tags import (
    create_custom_tags,  # noqa: F401
    get_filter_params,
    with_tagging_system_feature,  # noqa: F401
)
from tests.integration_tests.utils.get_dashboards import get_dashboards_ids
from tests.integration_tests.fixtures.birth_names_dashboard import (
    load_birth_names_dashboard_with_slices,  # noqa: F401
    load_birth_names_data,  # noqa: F401
)
from tests.integration_tests.fixtures.world_bank_dashboard import (
    load_world_bank_dashboard_with_slices,  # noqa: F401
    load_world_bank_data,  # noqa: F401
)

DASHBOARDS_FIXTURE_COUNT = 10


class TestDashboardApi(ApiEditorsTestCaseMixin, InsertChartMixin, SupersetTestCase):
    resource_name = "dashboard"
    subject_types_config_key = "SUBJECTS_RELATED_TYPES_DASHBOARDS"

    dashboards: list[Dashboard] = []
    dashboard_data = {
        "dashboard_title": "title1_changed",
        "slug": "slug1_changed",
        "description": "desc_changed",
        "position_json": '{"b": "B"}',
        "css": "css_changed",
        "json_metadata": '{"refresh_frequency": 30, "timed_refresh_immune_slices": [], "expanded_slices": {}, "expand_all_slices": false, "color_scheme": "", "label_colors": {}, "shared_label_colors": [], "map_label_colors": {}, "color_scheme_domain": [], "cross_filters_enabled": false}',  # noqa: E501
        "published": False,
    }

    dashboard_put_filters_data = {
        "modified": [
            {"id": "native_filter_1", "name": "Filter 1"},
            {"id": "native_filter_2", "name": "Filter 2"},
        ],
        "deleted": [],
        "reordered": [],
    }

    @pytest.fixture
    def create_dashboards(self):
        with self.create_app().app_context():
            dashboards = []
            admin = self.get_user("admin")
            charts = []
            half_dash_count = round(DASHBOARDS_FIXTURE_COUNT / 2)
            for cx in range(DASHBOARDS_FIXTURE_COUNT):
                dashboard = self.insert_dashboard(
                    f"title{cx}",
                    f"slug{cx}",
                    [admin.id],
                    slices=charts if cx < half_dash_count else [],
                    certified_by="John Doe",
                    certification_details="Sample certification",
                )
                if cx < half_dash_count:
                    chart = self.insert_chart(f"slice{cx}", [admin.id], 1, params="{}")
                    charts.append(chart)
                    dashboard.slices = [chart]
                    db.session.add(dashboard)
                dashboards.append(dashboard)
            fav_dashboards = []
            for cx in range(half_dash_count):
                fav_star = FavStar(
                    user_id=admin.id, class_name="Dashboard", obj_id=dashboards[cx].id
                )
                db.session.add(fav_star)
                db.session.commit()
                fav_dashboards.append(fav_star)
            self.dashboards = dashboards
            yield dashboards

            # rollback changes
            for chart in charts:
                db.session.delete(chart)
            for dashboard in dashboards:
                db.session.delete(dashboard)
            for fav_dashboard in fav_dashboards:
                db.session.delete(fav_dashboard)
            db.session.commit()

    @pytest.fixture
    def create_created_by_gamma_dashboards(self):
        with self.create_app().app_context():
            dashboards = []
            gamma = self.get_user("gamma")
            for cx in range(2):
                dashboard = self.insert_dashboard(
                    f"create_title{cx}",
                    f"create_slug{cx}",
                    [gamma.id],
                    created_by=gamma,
                )
                sleep(1)
                dashboards.append(dashboard)

            yield dashboards

            for dashboard in dashboards:
                db.session.delete(dashboard)
            db.session.commit()

    @pytest.fixture
    def create_dashboard_with_report(self):
        with self.create_app().app_context():
            admin = self.get_user("admin")
            dashboard = self.insert_dashboard(
                "dashboard_report",
                "dashboard_report",
                [admin.id],  # noqa: F541
            )
            report_schedule = ReportSchedule(
                type=ReportScheduleType.REPORT,
                name="report_with_dashboard",
                crontab="* * * * *",
                dashboard=dashboard,
            )
            # SQLAlchemy 2.0 removes the legacy cascade_backrefs behavior, so
            # assigning `dashboard=dashboard` on a transient ReportSchedule no
            # longer implicitly adds it to the session via the
            # Dashboard.report_schedules backref - it must be added explicitly.
            db.session.add(report_schedule)
            db.session.commit()

            yield dashboard

            # rollback changes
            db.session.delete(report_schedule)
            db.session.delete(dashboard)
            db.session.commit()

    @pytest.fixture
    def create_dashboard_with_tag(self, create_custom_tags):  # noqa: F811
        with self.create_app().app_context():
            gamma = self.get_user("gamma")

            dashboard = self.insert_dashboard(
                "dash with tag",
                None,
                [gamma.id],
            )
            tag = db.session.query(Tag).filter(Tag.name == "first_tag").first()
            tag_association = TaggedObject(
                object_id=dashboard.id,
                object_type=ObjectType.dashboard,
                tag=tag,
            )

            db.session.add(tag_association)
            db.session.commit()

            yield dashboard

            # rollback changes
            db.session.delete(tag_association)
            db.session.delete(dashboard)
            db.session.commit()

    @pytest.fixture
    def create_dashboards_some_with_tags(self, create_custom_tags):  # noqa: F811
        """
        Fixture that creates 4 dashboards:
            - ``first_dashboard`` is associated with ``first_tag``
            - ``second_dashboard`` is associated with ``second_tag``
            - ``third_dashboard`` is associated with both ``first_tag`` and ``second_tag``
            - ``fourth_dashboard`` is not associated with any tag

        Relies on the ``create_custom_tags`` fixture for the tag creation.
        """  # noqa: E501
        with self.create_app().app_context():
            admin_user = self.get_user(ADMIN_USERNAME)

            tags = {
                "first_tag": db.session.query(Tag)
                .filter(Tag.name == "first_tag")
                .first(),
                "second_tag": db.session.query(Tag)
                .filter(Tag.name == "second_tag")
                .first(),
            }

            dashboard_names = [
                "first_dashboard",
                "second_dashboard",
                "third_dashboard",
                "fourth_dashboard",
            ]
            dashboards = [
                self.insert_dashboard(name, None, [admin_user.id])
                for name in dashboard_names
            ]

            tag_associations = [
                TaggedObject(
                    object_id=dashboards[0].id,
                    object_type=ObjectType.chart,
                    tag=tags["first_tag"],
                ),
                TaggedObject(
                    object_id=dashboards[1].id,
                    object_type=ObjectType.chart,
                    tag=tags["second_tag"],
                ),
                TaggedObject(
                    object_id=dashboards[2].id,
                    object_type=ObjectType.chart,
                    tag=tags["first_tag"],
                ),
                TaggedObject(
                    object_id=dashboards[2].id,
                    object_type=ObjectType.chart,
                    tag=tags["second_tag"],
                ),
            ]

            for association in tag_associations:
                db.session.add(association)
            db.session.commit()

            yield dashboards

            # rollback changes
            for association in tag_associations:
                db.session.delete(association)
            for chart in dashboards:
                db.session.delete(chart)
            db.session.commit()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @patch("superset.utils.log.logger")
    def test_get_dashboard_datasets(self, logger_mock):
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/world_health/datasets"
        response = self.get_assert_metric(uri, "get_datasets")
        assert response.status_code == 200
        data = json.loads(response.data.decode("utf-8"))
        dashboard = Dashboard.get("world_health")
        expected_dataset_ids = {s.datasource_id for s in dashboard.slices}
        result = data["result"]
        actual_dataset_ids = {dataset["id"] for dataset in result}
        assert actual_dataset_ids == expected_dataset_ids
        expected_values = [0, 1] if backend() == "presto" else [0, 1, 2]
        assert result[0]["column_types"] == expected_values
        assert "sql" in result[0]
        logger_mock.warning.assert_not_called()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @patch("superset.dashboards.schemas.security_manager.has_guest_access")
    @patch("superset.dashboards.schemas.security_manager.is_guest_user")
    def test_get_dashboard_datasets_as_guest(self, is_guest_user, has_guest_access):
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/world_health/datasets"
        response = self.get_assert_metric(uri, "get_datasets")
        assert response.status_code == 200
        data = json.loads(response.data.decode("utf-8"))
        dashboard = Dashboard.get("world_health")
        expected_dataset_ids = {s.datasource_id for s in dashboard.slices}
        result = data["result"]
        actual_dataset_ids = {dataset["id"] for dataset in result}
        assert actual_dataset_ids == expected_dataset_ids
        for dataset in result:
            for excluded_key in ["database"]:
                assert excluded_key not in dataset

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @patch("superset.dashboards.api.security_manager.can_access_datasource")
    def test_get_dashboard_datasets_strips_definition_without_datasource_access(
        self, can_access_datasource_mock
    ):
        can_access_datasource_mock.return_value = False
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/world_health/datasets"
        response = self.get_assert_metric(uri, "get_datasets")
        assert response.status_code == 200
        data = json.loads(response.data.decode("utf-8"))
        assert data["result"]
        for dataset in data["result"]:
            # Spelled out rather than read from the production constant, so
            # that dropping a field from that constant fails this test.
            for excluded_key in [
                "sql",
                "select_star",
                "fetch_values_predicate",
                "template_params",
                "params",
                "perm",
                "edit_url",
                "database",
                "columns",
                "column_names",
                "column_types",
                "metrics",
                "verbose_map",
                "order_by_choices",
                "main_dttm_col",
                "granularity_sqla",
                "time_grain_sqla",
            ]:
                assert excluded_key not in dataset
            # The identifying fields the dashboard needs to render are kept.
            assert {"id", "uid", "table_name", "type"} <= set(dataset)

    WORLD_HEALTH_LABELS = {"country_name": "Country", "sum__SP_POP_TOTL": "Population"}

    @contextmanager
    def _world_health_display_labels(self) -> Iterator[dict[str, int]]:
        """Label one saved dimension and one saved metric of world_health.

        Yields the shared dataset id under ``table_id`` and each chart id by
        name. Every world_health chart is built on that one dataset.
        """
        from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn

        dashboard = Dashboard.get("world_health")
        ids = {slc.slice_name: slc.id for slc in dashboard.slices}
        table = db.session.get(SqlaTable, dashboard.slices[0].datasource_id)
        assert {slc.datasource_id for slc in dashboard.slices} == {table.id}
        column = next(col for col in table.columns if col.column_name == "country_name")
        metric = next(
            (m for m in table.metrics if m.metric_name == "sum__SP_POP_TOTL"), None
        )
        added_metric = metric is None
        if metric is None:
            metric = SqlMetric(
                metric_name="sum__SP_POP_TOTL", expression="SUM(SP_POP_TOTL)"
            )
            table.metrics.append(metric)
        previous = (column.verbose_name, metric.verbose_name)
        column.verbose_name = self.WORLD_HEALTH_LABELS["country_name"]
        metric.verbose_name = self.WORLD_HEALTH_LABELS["sum__SP_POP_TOTL"]
        db.session.commit()
        column_id, metric_id = column.id, metric.id
        try:
            yield {"table_id": table.id, **ids}
        finally:
            db.session.get(TableColumn, column_id).verbose_name = previous[0]
            metric = db.session.get(SqlMetric, metric_id)
            if added_metric:
                db.session.delete(metric)
            else:
                metric.verbose_name = previous[1]
            db.session.commit()

    def _world_health_dataset(self, response: Any, table_id: int) -> dict[str, Any]:
        assert response.status_code == 200
        data = json.loads(response.data.decode("utf-8"))
        [dataset] = [item for item in data["result"] if item["id"] == table_id]
        return dataset

    def _assert_world_health_labels(
        self, labels: dict[str, Any], ids: dict[str, int]
    ) -> None:
        """Check configured stored names and the example's authored adhoc label."""
        for chart_name in ("Most Populated Countries", "Growth Rate"):
            assert labels[str(ids[chart_name])] == self.WORLD_HEALTH_LABELS
        for chart_id, chart_labels in labels.items():
            assert chart_id in {str(chart_id) for chart_id in ids.values()}
            allowed = dict(self.WORLD_HEALTH_LABELS)
            if chart_id in {str(ids["% Rural"]), str(ids["Rural Breakdown"])}:
                allowed["Rural Population"] = "Rural Population"
            assert chart_labels.items() <= allowed.items()

    @contextmanager
    def _without_world_health_authored_labels(self) -> Iterator[None]:
        """Temporarily remove the example's custom labels for the empty baseline."""
        from superset.models.slice import Slice

        def disable_custom_labels(value: Any) -> Any:
            """Retain saved expressions while marking their labels as generated."""
            if isinstance(value, dict):
                return {
                    key: False
                    if key == "hasCustomLabel"
                    else disable_custom_labels(item)
                    for key, item in value.items()
                }
            if isinstance(value, list):
                return [disable_custom_labels(item) for item in value]
            return value

        dashboard = Dashboard.get("world_health")
        previous = {
            chart.id: (chart.params, chart.query_context) for chart in dashboard.slices
        }
        for chart in dashboard.slices:
            chart.params = json.dumps(disable_custom_labels(json.loads(chart.params)))
            if chart.query_context:
                chart.query_context = json.dumps(
                    disable_custom_labels(json.loads(chart.query_context))
                )
        db.session.commit()
        try:
            yield
        finally:
            for chart_id, values in previous.items():
                chart = db.session.get(Slice, chart_id)
                chart.params, chart.query_context = values
            db.session.commit()

    @parameterized.expand(
        [
            ("table", {"all_columns": ["country_name"]}, {"country_name": "Country"}),
            (
                "pivot_table_v2",
                {"groupbyRows": ["country_name"], "metrics": ["sum__SP_POP_TOTL"]},
                WORLD_HEALTH_LABELS,
            ),
            (
                "echarts_timeseries_line",
                {"x_axis": "country_name", "metrics": ["sum__SP_POP_TOTL"]},
                WORLD_HEALTH_LABELS,
            ),
            (
                "mixed_timeseries",
                {"groupby_b": ["country_name"], "metrics_b": ["sum__SP_POP_TOTL"]},
                WORLD_HEALTH_LABELS,
            ),
            (
                "big_number_total",
                {"metric": "sum__SP_POP_TOTL"},
                {"sum__SP_POP_TOTL": "Population"},
            ),
            (
                "pie",
                {"groupby": ["country_name"], "metric": "sum__SP_POP_TOTL"},
                WORLD_HEALTH_LABELS,
            ),
            (
                "bubble",
                {"entity": "country_name", "x": "sum__SP_POP_TOTL"},
                WORLD_HEALTH_LABELS,
            ),
        ]
    )
    @pytest.mark.usefixtures(
        "load_world_bank_dashboard_with_slices", "public_role_like_gamma_scoped"
    )
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_get_dashboard_datasets_chart_display_labels_visualizations(
        self, viz_type: str, controls: dict[str, Any], expected: dict[str, str]
    ) -> None:
        """A real embedded request labels each visualization's persisted controls."""
        from superset.models.slice import Slice

        with self._world_health_display_labels() as ids:
            chart_id = ids["Most Populated Countries"]
            chart = db.session.get(Slice, chart_id)
            previous = chart.params, chart.query_context, chart.viz_type
            chart.params = json.dumps({"viz_type": viz_type, **controls})
            chart.query_context = None
            chart.viz_type = viz_type
            db.session.commit()
            try:
                response = self._get_world_health_datasets_as_guest()
                dataset = self._world_health_dataset(response, ids["table_id"])
                assert dataset["chart_display_labels"][str(chart_id)] == expected
                assert "verbose_map" not in dataset
                assert "columns" not in dataset
                assert "metrics" not in dataset
            finally:
                chart = db.session.get(Slice, chart_id)
                chart.params, chart.query_context, chart.viz_type = previous
                db.session.commit()

    @parameterized.expand([ADMIN_USERNAME, ALPHA_USERNAME])
    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_get_dashboard_datasets_chart_display_labels_full_access(
        self, username: str
    ) -> None:
        """Datasource access supplies verbose_map without a redundant chart map."""
        with self._world_health_display_labels() as ids:
            dashboard = Dashboard.get("world_health")
            dashboard.published = True
            db.session.commit()
            self.login(username)
            response = self.get_assert_metric(
                "api/v1/dashboard/world_health/datasets", "get_datasets"
            )
            dataset = self._world_health_dataset(response, ids["table_id"])

        assert "chart_display_labels" not in dataset
        assert self.WORLD_HEALTH_LABELS.items() <= dataset["verbose_map"].items()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @patch("superset.dashboards.api.security_manager.can_access_datasource")
    def test_get_dashboard_datasets_chart_display_labels_without_datasource_access(
        self, can_access_datasource_mock: MagicMock
    ) -> None:
        """Chart labels survive the narrowing that strips dataset metadata."""
        can_access_datasource_mock.return_value = False
        with self._world_health_display_labels() as ids:
            self.login(ADMIN_USERNAME)
            response = self.get_assert_metric(
                "api/v1/dashboard/world_health/datasets", "get_datasets"
            )
            dataset = self._world_health_dataset(response, ids["table_id"])

        self._assert_world_health_labels(dataset["chart_display_labels"], ids)
        for excluded_key in ("verbose_map", "columns", "column_names", "metrics"):
            assert excluded_key not in dataset

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_get_dashboard_datasets_chart_display_labels_follow_chart_access(
        self,
    ) -> None:
        """Only member charts that pass the chart access check contribute."""
        with self._world_health_display_labels() as ids:
            allowed_id = ids["Most Populated Countries"]
            self.login(ADMIN_USERNAME)
            with (
                patch(
                    "superset.models.dashboard.security_manager.can_access_chart",
                    side_effect=lambda chart: chart.id == allowed_id,
                ),
                patch(
                    "superset.models.dashboard.security_manager.can_access_datasource",
                    return_value=False,
                ),
            ):
                response = self.get_assert_metric(
                    "api/v1/dashboard/world_health/datasets", "get_datasets"
                )
            dataset = self._world_health_dataset(response, ids["table_id"])

        assert dataset["chart_display_labels"] == {
            str(allowed_id): self.WORLD_HEALTH_LABELS
        }

    def _world_health_guest_request(
        self,
        datasets: list[int] | None = None,
        dashboard_ref: str | None = None,
    ) -> Callable[[], Any]:
        """Return a world_health datasets request with a real guest token."""
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").one()
        embedded = EmbeddedDashboardDAO.upsert_for_dashboard(
            dashboard, ["superset.example"]
        )
        db.session.commit()
        token = security_manager.create_guest_access_token(
            {"username": "labels_guest"},
            [
                {
                    "type": GuestTokenResourceType.DASHBOARD,
                    "id": dashboard_ref or str(embedded.uuid),
                }
            ],
            [],
            datasets=datasets,
        )
        uri = f"api/v1/dashboard/{dashboard.id}/datasets"
        headers = {
            current_app.config["GUEST_TOKEN_HEADER_NAME"]: token.decode("utf-8")
            if isinstance(token, bytes)
            else token
        }

        def request() -> Any:
            with self.client as client:
                response = client.get(uri, headers=headers)
                assert isinstance(g.user, GuestUser)
            return response

        return request

    def _get_world_health_datasets_as_guest(
        self,
        datasets: list[int] | None = None,
        dashboard_ref: str | None = None,
    ) -> Any:
        """Request world_health datasets with a real embedded guest token."""
        return self._world_health_guest_request(datasets, dashboard_ref)()

    @staticmethod
    @contextmanager
    def _count_metadata_queries() -> Iterator[list[str]]:
        """Record every statement sent to the metadata database."""
        statements: list[str] = []

        def record(*args: Any) -> None:
            statements.append(args[2])

        event.listen(db.engine, "before_cursor_execute", record)
        try:
            yield statements
        finally:
            event.remove(db.engine, "before_cursor_execute", record)

    def _datasets_query_counts(
        self, request: Callable[[], Any]
    ) -> tuple[int, int, dict[str, Any]]:
        """Count queries without and with chart display labels.

        Returns the count with the label step bypassed, the count with it, and
        the labelled response body. A first request warms per-process caches.
        """
        assert request().status_code == 200
        with patch.object(
            Dashboard,
            "_with_chart_display_labels",
            lambda self, *args, **kwargs: args[2],
        ):
            with self._count_metadata_queries() as baseline:
                assert request().status_code == 200
        with self._count_metadata_queries() as statements:
            response = request()
        assert response.status_code == 200
        return len(baseline), len(statements), json.loads(response.data)

    @staticmethod
    def _labelled_chart_count(data: dict[str, Any]) -> int:
        return sum(
            len(dataset.get("chart_display_labels", {})) for dataset in data["result"]
        )

    @pytest.mark.usefixtures(
        "load_world_bank_dashboard_with_slices", "public_role_like_gamma_scoped"
    )
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_get_dashboard_datasets_chart_display_labels_guest_query_count(
        self,
    ) -> None:
        """Labels add no metadata queries for an embedded guest, however many
        charts carry them: the guest grant is decided once, not per chart."""
        with self._world_health_display_labels():
            request = self._world_health_guest_request()
            baseline, labelled, data = self._datasets_query_counts(request)

        assert self._labelled_chart_count(data) >= 2
        assert labelled == baseline

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_get_dashboard_datasets_chart_display_labels_query_count(self) -> None:
        """Datasource access avoids label permission queries even with labels."""
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").one()
        dashboard.published = True
        db.session.commit()
        self.login(ALPHA_USERNAME)

        def request() -> Any:
            return self.client.get("api/v1/dashboard/world_health/datasets")

        with (
            self._without_world_health_authored_labels(),
            patch.object(
                DashboardDAO,
                "prefetch_chart_access",
                wraps=DashboardDAO.prefetch_chart_access,
            ) as prefetch,
        ):
            baseline, unlabelled, data = self._datasets_query_counts(request)
        assert self._labelled_chart_count(data) == 0
        assert unlabelled == baseline
        prefetch.assert_not_called()

        with (
            self._world_health_display_labels(),
            patch.object(
                DashboardDAO,
                "prefetch_chart_access",
                wraps=DashboardDAO.prefetch_chart_access,
            ) as prefetch,
        ):
            baseline, labelled, data = self._datasets_query_counts(request)
        assert self._labelled_chart_count(data) == 0
        assert labelled == baseline
        prefetch.assert_not_called()
        assert any(
            self.WORLD_HEALTH_LABELS.items() <= dataset["verbose_map"].items()
            for dataset in data["result"]
        )

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_get_dashboard_datasets_chart_display_labels_dashboard_viewer(self) -> None:
        """A dashboard viewer without dataset access gets labels only for the
        member charts it may view. A chart restricted to another viewer and
        charts that rely on dataset access contribute nothing, although they
        share the same dataset. Authorization adds one relationship prefetch for
        all candidate charts, including denied charts.
        """
        from superset.subjects.utils import get_or_create_user_subject

        gamma_id = security_manager.find_user(GAMMA_USERNAME).id
        admin_id = security_manager.find_user(ADMIN_USERNAME).id
        with self._world_health_display_labels() as ids:
            allowed_id = ids["Most Populated Countries"]
            restricted_id = ids["Growth Rate"]
            dashboard = db.session.query(Dashboard).filter_by(slug="world_health").one()
            gamma_subject = get_or_create_user_subject(gamma_id)
            admin_subject = get_or_create_user_subject(admin_id)
            dashboard.published = True
            dashboard.viewers = [gamma_subject]
            db.session.get(Slice, allowed_id).viewers = [gamma_subject]
            db.session.get(Slice, restricted_id).viewers = [admin_subject]
            db.session.commit()
            try:
                self.login(GAMMA_USERNAME)
                with (
                    patch.object(
                        DashboardDAO,
                        "prefetch_chart_access",
                        wraps=DashboardDAO.prefetch_chart_access,
                    ) as prefetch,
                    patch.object(
                        security_manager,
                        "can_access_dashboard_chart_labels",
                        wraps=security_manager.can_access_dashboard_chart_labels,
                    ) as chart_access,
                    patch.object(
                        security_manager,
                        "can_access_datasource",
                        wraps=security_manager.can_access_datasource,
                    ) as datasource_access,
                ):

                    def request() -> Any:
                        """Keep counters for the final measured request only."""
                        prefetch.reset_mock()
                        chart_access.reset_mock()
                        datasource_access.reset_mock()
                        return self.get_assert_metric(
                            "api/v1/dashboard/world_health/datasets", "get_datasets"
                        )

                    baseline, labelled, data = self._datasets_query_counts(request)
                    prefetch.assert_called_once()
                    datasource_access.assert_called_once()
                    checked_ids = {
                        call.args[1].id for call in chart_access.call_args_list
                    }
                    assert {allowed_id, restricted_id} <= checked_ids
                    assert len(checked_ids) >= 9
                    # The chart rows plus their editors and viewers cost three
                    # queries total; there is no per-candidate permission query.
                    assert labelled <= baseline + 3
                [dataset] = [
                    item for item in data["result"] if item["id"] == ids["table_id"]
                ]
            finally:
                for chart_id in (allowed_id, restricted_id):
                    db.session.get(Slice, chart_id).viewers = []
                db.session.query(Dashboard).filter_by(
                    slug="world_health"
                ).one().viewers = []
                db.session.commit()

        assert dataset["chart_display_labels"] == {
            str(allowed_id): self.WORLD_HEALTH_LABELS
        }
        for excluded_key in ("verbose_map", "columns", "column_names", "metrics"):
            assert excluded_key not in dataset

    @pytest.mark.usefixtures(
        "load_world_bank_dashboard_with_slices", "public_role_like_gamma_scoped"
    )
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_get_dashboard_datasets_labels_ignore_viewer_query_context_update(
        self,
    ) -> None:
        """A viewer's permitted context refresh cannot expand display labels."""
        from superset.subjects.utils import get_or_create_user_subject

        gamma = security_manager.find_user(GAMMA_USERNAME)
        gamma_subject = get_or_create_user_subject(gamma.id)
        with self._world_health_display_labels() as ids:
            chart_id = ids["Most Populated Countries"]
            chart = db.session.get(Slice, chart_id)
            dashboard = Dashboard.get("world_health")
            previous_chart = (
                chart.params,
                chart.query_context,
                chart.viz_type,
                list(chart.viewers),
            )
            previous_dashboard = dashboard.published, list(dashboard.viewers)
            params = json.dumps(
                {
                    "viz_type": "big_number_total",
                    "metric": "sum__SP_POP_TOTL",
                    "datasource": f"{ids['table_id']}__table",
                }
            )
            chart.params = params
            chart.query_context = None
            chart.viz_type = "big_number_total"
            chart.viewers = [gamma_subject]
            dashboard.published = True
            dashboard.viewers = [gamma_subject]
            db.session.commit()
            query_context = json.dumps(
                {
                    "datasource": {"id": ids["table_id"], "type": "table"},
                    "queries": [
                        {"columns": ["country_name"], "metrics": ["sum__SP_POP_TOTL"]}
                    ],
                }
            )
            try:
                with override_user(gamma):
                    assert not security_manager.is_editor(chart)
                    assert not security_manager.can_access_datasource(chart.datasource)
                self.login(GAMMA_USERNAME)
                update = self.client.put(
                    f"api/v1/chart/{chart_id}",
                    json={
                        "query_context": query_context,
                        "query_context_generation": True,
                    },
                )
                assert update.status_code == 200
                chart = db.session.get(Slice, chart_id)
                assert chart.query_context == query_context
                assert chart.params == params

                response = self.client.get("api/v1/dashboard/world_health/datasets")
                dataset = self._world_health_dataset(response, ids["table_id"])
                assert dataset["chart_display_labels"][str(chart_id)] == {
                    "sum__SP_POP_TOTL": "Population"
                }
                for field in ("verbose_map", "columns", "column_names", "metrics"):
                    assert field not in dataset

                self.logout()
                # Flask-Login caches the user on the test's shared app context.
                with current_app.app_context():
                    guest_response = self._get_world_health_datasets_as_guest()
                guest_dataset = self._world_health_dataset(
                    guest_response, ids["table_id"]
                )
                assert guest_dataset["chart_display_labels"][str(chart_id)] == {
                    "sum__SP_POP_TOTL": "Population"
                }
            finally:
                chart = db.session.get(Slice, chart_id)
                (
                    chart.params,
                    chart.query_context,
                    chart.viz_type,
                    chart.viewers,
                ) = previous_chart
                dashboard = Dashboard.get("world_health")
                dashboard.published, dashboard.viewers = previous_dashboard
                db.session.commit()

    @pytest.mark.usefixtures(
        "load_world_bank_dashboard_with_slices", "public_role_like_gamma_scoped"
    )
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_get_dashboard_datasets_chart_display_labels_as_guest(self) -> None:
        """A real embedded guest gets the authorized labels and every redaction."""
        with self._world_health_display_labels() as ids:
            response = self._get_world_health_datasets_as_guest()
            dataset = self._world_health_dataset(response, ids["table_id"])

        self._assert_world_health_labels(dataset["chart_display_labels"], ids)
        for excluded_key in (
            "sql",
            "select_star",
            "fetch_values_predicate",
            "template_params",
            "params",
            "perm",
            "edit_url",
            "database",
            "parent",
            "editors",
            "columns",
            "column_names",
            "column_types",
            "metrics",
            "verbose_map",
            "order_by_choices",
            "main_dttm_col",
            "granularity_sqla",
            "time_grain_sqla",
        ):
            assert excluded_key not in dataset

    @pytest.mark.usefixtures(
        "load_world_bank_dashboard_with_slices", "public_role_like_gamma_scoped"
    )
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_get_dashboard_datasets_chart_display_labels_guest_dataset_allowlist(
        self,
    ) -> None:
        """A guest whose dataset allowlist excludes the charts' dataset gets no
        labels for them, while the dataset entry itself stays narrowed."""
        with self._world_health_display_labels() as ids:
            response = self._get_world_health_datasets_as_guest(
                datasets=[ids["table_id"] + 100_000]
            )
            dataset = self._world_health_dataset(response, ids["table_id"])

        assert "chart_display_labels" not in dataset
        assert "verbose_map" not in dataset
        assert "Population" not in response.data.decode("utf-8")

    @pytest.mark.usefixtures(
        "load_world_bank_dashboard_with_slices", "public_role_like_gamma_scoped"
    )
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_get_dashboard_datasets_chart_display_labels_guest_wrong_dashboard(
        self,
    ) -> None:
        """A guest token for another dashboard is refused before any payload."""
        with self._world_health_display_labels():
            response = self._get_world_health_datasets_as_guest(
                dashboard_ref=str(uuid.uuid4())
            )

        # The guest dashboard filter hides it, as for any dashboard not granted.
        assert response.status_code == 404
        assert "Population" not in response.data.decode("utf-8")

    @pytest.mark.usefixtures("create_dashboards")
    @with_feature_flags(ENABLE_VIEWERS=True)
    @with_config({"VIEWER_PROMISCUOUS_MODE": True})
    def test_get_dashboard_datasets_inherited_by_promiscuous_viewer(self):
        """A viewer of a published dashboard inherits full dataset metadata under
        VIEWER_PROMISCUOUS_MODE, without an explicit datasource grant."""
        from superset.subjects.utils import get_or_create_role_subject

        dashboard = self.dashboards[0]
        dashboard.published = True
        gamma_subject = get_or_create_role_subject(
            security_manager.find_role("Gamma").id
        )
        dashboard.viewers.append(gamma_subject)
        db.session.commit()
        try:
            self.login(GAMMA_USERNAME)
            uri = f"api/v1/dashboard/{dashboard.id}/datasets"
            response = self.get_assert_metric(uri, "get_datasets")
            assert response.status_code == 200
            data = json.loads(response.data.decode("utf-8"))
            assert data["result"]
            for dataset in data["result"]:
                assert {"sql", "columns", "database"} <= set(dataset)
        finally:
            dashboard.viewers.remove(gamma_subject)
            db.session.commit()

    @pytest.mark.usefixtures("create_dashboards")
    @with_feature_flags(ENABLE_VIEWERS=True)
    @with_config({"VIEWER_PROMISCUOUS_MODE": False})
    def test_get_dashboard_datasets_not_inherited_without_promiscuous_mode(self):
        """A dashboard viewer without promiscuous mode still gets the dataset
        definition narrowed, matching the no-inheritance behaviour."""
        from superset.subjects.utils import get_or_create_role_subject

        dashboard = self.dashboards[0]
        dashboard.published = True
        gamma_subject = get_or_create_role_subject(
            security_manager.find_role("Gamma").id
        )
        dashboard.viewers.append(gamma_subject)
        db.session.commit()
        try:
            self.login(GAMMA_USERNAME)
            uri = f"api/v1/dashboard/{dashboard.id}/datasets"
            response = self.get_assert_metric(uri, "get_datasets")
            assert response.status_code == 200
            data = json.loads(response.data.decode("utf-8"))
            assert data["result"]
            for dataset in data["result"]:
                assert "sql" not in dataset
        finally:
            dashboard.viewers.remove(gamma_subject)
            db.session.commit()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @patch("superset.utils.log.logger")
    def test_get_dashboard_datasets_not_found(self, logger_mock):
        self.login(ALPHA_USERNAME)
        uri = "api/v1/dashboard/not_found/datasets"
        response = self.get_assert_metric(uri, "get_datasets")
        assert response.status_code == 404
        logger_mock.warning.assert_called_once_with(
            "Dashboard not found.", exc_info=False
        )

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @patch("superset.utils.log.logger")
    @patch("superset.daos.dashboard.DashboardDAO.get_datasets_for_dashboard")
    def test_get_dashboard_datasets_invalid_schema(
        self, dashboard_datasets_mock, logger_mock
    ):
        dashboard_datasets_mock.side_effect = TypeError("Invalid schema")
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/world_health/datasets"
        response = self.get_assert_metric(uri, "get_datasets")
        assert response.status_code == 422
        logger_mock.warning.assert_called_once_with(
            "Dataset schema is invalid, caused by: Invalid schema", exc_info=False
        )

    @pytest.mark.usefixtures("create_dashboards")
    def test_get_gamma_dashboard_datasets(self):
        """
        Check that a gamma user with data access can access dashboard/datasets
        """
        from superset.connectors.sqla.models import SqlaTable

        # Set correct role permissions
        gamma_role = security_manager.find_role("Gamma")
        fixture_dataset = db.session.query(SqlaTable).get(1)
        data_access_pvm = security_manager.add_permission_view_menu(
            "datasource_access", fixture_dataset.perm
        )
        gamma_role.permissions.append(data_access_pvm)
        db.session.commit()

        self.login(GAMMA_USERNAME)
        dashboard = self.dashboards[0]
        dashboard.published = True
        db.session.commit()

        uri = f"api/v1/dashboard/{dashboard.id}/datasets"
        response = self.get_assert_metric(uri, "get_datasets")
        assert response.status_code == 200

        # rollback permission change
        data_access_pvm = security_manager.find_permission_view_menu(
            "datasource_access", fixture_dataset.perm
        )
        security_manager.del_permission_role(gamma_role, data_access_pvm)

    @pytest.mark.usefixtures("create_dashboards")
    def get_dashboard_by_slug(self):
        self.login(ADMIN_USERNAME)
        dashboard = self.dashboards[0]
        uri = f"api/v1/dashboard/{dashboard.slug}"
        response = self.get_assert_metric(uri, "get")
        assert response.status_code == 200
        data = json.loads(response.data.decode("utf-8"))
        assert data["id"] == dashboard.id

    @pytest.mark.usefixtures("create_dashboards")
    def get_dashboard_by_bad_slug(self):
        self.login(ADMIN_USERNAME)
        dashboard = self.dashboards[0]
        uri = f"api/v1/dashboard/{dashboard.slug}-bad-slug"
        response = self.get_assert_metric(uri, "get")
        assert response.status_code == 404

    @pytest.mark.usefixtures("create_dashboards")
    def get_draft_dashboard_by_slug(self):
        """
        All users should have access to dashboards without roles
        """
        self.login(GAMMA_USERNAME)
        dashboard = self.dashboards[0]
        uri = f"api/v1/dashboard/{dashboard.slug}"
        response = self.get_assert_metric(uri, "get")
        assert response.status_code == 200

    @pytest.mark.usefixtures("create_dashboards")
    def test_get_dashboard_charts(self):
        """
        Dashboard API: Test getting charts belonging to a dashboard
        """
        self.login(ADMIN_USERNAME)
        dashboard = self.dashboards[0]
        uri = f"api/v1/dashboard/{dashboard.id}/charts"
        response = self.get_assert_metric(uri, "get_charts")
        assert response.status_code == 200
        data = json.loads(response.data.decode("utf-8"))
        assert len(data["result"]) == 1
        result = data["result"][0]
        assert set(result.keys()) == {
            "cache_timeout",
            "certification_details",
            "certified_by",
            "changed_on",
            "description",
            "description_markeddown",
            "form_data",
            "id",
            "slice_name",
            "localized_name",
            "slice_url",
        }
        assert result["id"] == dashboard.slices[0].id
        assert result["slice_name"] == dashboard.slices[0].slice_name

    @pytest.mark.usefixtures("create_dashboards")
    @patch("superset.dashboards.api.security_manager.can_access_chart")
    def test_get_dashboard_charts_strips_form_data_without_chart_access(
        self, can_access_chart_mock
    ):
        """A caller who cannot access a member chart does not receive its
        form_data (datasource/query config), only its identifying fields."""
        can_access_chart_mock.return_value = False
        self.login(ADMIN_USERNAME)
        dashboard = self.dashboards[0]
        uri = f"api/v1/dashboard/{dashboard.id}/charts"
        response = self.get_assert_metric(uri, "get_charts")
        assert response.status_code == 200
        data = json.loads(response.data.decode("utf-8"))
        assert data["result"]
        for chart in data["result"]:
            assert "form_data" not in chart
            assert "id" in chart
            assert "slice_name" in chart

    @pytest.mark.usefixtures("create_dashboards")
    @with_feature_flags(ENABLE_VIEWERS=True)
    @with_config({"VIEWER_PROMISCUOUS_MODE": True})
    def test_get_dashboard_charts_inherited_by_promiscuous_viewer(self):
        """A listed viewer of a published dashboard receives its charts'
        form_data under VIEWER_PROMISCUOUS_MODE, without explicit chart grants,
        so the dashboard can render. An editor who isn't a listed viewer gets no
        such grant. The member charts carry an explicit viewer list that
        excludes Gamma, so form_data can only come from the dashboard grant,
        not from the charts' own dataset-based fallback."""
        from superset.subjects.utils import get_or_create_role_subject

        dashboard = self.dashboards[0]
        dashboard.published = True
        gamma_subject = get_or_create_role_subject(
            security_manager.find_role("Gamma").id
        )
        admin_subject = get_or_create_role_subject(
            security_manager.find_role("Admin").id
        )
        dashboard.editors.append(gamma_subject)
        for slc in dashboard.slices:
            slc.viewers.append(admin_subject)
        db.session.commit()
        uri = f"api/v1/dashboard/{dashboard.id}/charts"
        try:
            self.login(GAMMA_USERNAME)
            response = self.get_assert_metric(uri, "get_charts")
            assert response.status_code == 200
            data = json.loads(response.data.decode("utf-8"))
            assert data["result"]
            for chart in data["result"]:
                assert "form_data" not in chart

            dashboard.viewers.append(gamma_subject)
            db.session.commit()
            response = self.get_assert_metric(uri, "get_charts")
            assert response.status_code == 200
            data = json.loads(response.data.decode("utf-8"))
            assert data["result"]
            for chart in data["result"]:
                assert "form_data" in chart
        finally:
            dashboard.editors.remove(gamma_subject)
            if gamma_subject in dashboard.viewers:
                dashboard.viewers.remove(gamma_subject)
            for slc in dashboard.slices:
                slc.viewers.remove(admin_subject)
            db.session.commit()

    @pytest.mark.usefixtures("create_dashboards")
    @with_feature_flags(ENABLE_VIEWERS=True)
    @with_config({"VIEWER_PROMISCUOUS_MODE": False})
    def test_get_dashboard_charts_not_inherited_without_promiscuous_mode(self):
        """A dashboard viewer without promiscuous mode can still open the
        dashboard, but its inaccessible charts keep form_data stripped."""
        from superset.subjects.utils import get_or_create_role_subject

        dashboard = self.dashboards[0]
        dashboard.published = True
        gamma_subject = get_or_create_role_subject(
            security_manager.find_role("Gamma").id
        )
        dashboard.viewers.append(gamma_subject)
        db.session.commit()
        try:
            self.login(GAMMA_USERNAME)
            uri = f"api/v1/dashboard/{dashboard.id}/charts"
            response = self.get_assert_metric(uri, "get_charts")
            assert response.status_code == 200
            data = json.loads(response.data.decode("utf-8"))
            assert data["result"]
            for chart in data["result"]:
                assert "form_data" not in chart
        finally:
            dashboard.viewers.remove(gamma_subject)
            db.session.commit()

    @pytest.mark.usefixtures("create_dashboards")
    @with_feature_flags(ENABLE_VIEWERS=True)
    @with_config({"VIEWER_PROMISCUOUS_MODE": True})
    def test_get_dashboard_charts_unpublished_denies_viewer(self):
        """A viewer of an *unpublished* dashboard is denied outright — promiscuous
        inheritance never applies, so no chart form_data leaks."""
        from superset.subjects.utils import get_or_create_role_subject

        dashboard = self.dashboards[0]
        dashboard.published = False
        gamma_subject = get_or_create_role_subject(
            security_manager.find_role("Gamma").id
        )
        dashboard.viewers.append(gamma_subject)
        db.session.commit()
        try:
            self.login(GAMMA_USERNAME)
            uri = f"api/v1/dashboard/{dashboard.id}/charts"
            response = self.get_assert_metric(uri, "get_charts")
            assert response.status_code in (403, 404)
        finally:
            dashboard.viewers.remove(gamma_subject)
            db.session.commit()

    @pytest.mark.usefixtures("create_dashboards")
    def test_get_dashboard_charts_by_slug(self):
        """
        Dashboard API: Test getting charts belonging to a dashboard
        """
        self.login(ADMIN_USERNAME)
        dashboard = self.dashboards[0]
        uri = f"api/v1/dashboard/{dashboard.slug}/charts"
        response = self.get_assert_metric(uri, "get_charts")
        assert response.status_code == 200
        data = json.loads(response.data.decode("utf-8"))
        assert len(data["result"]) == 1
        assert data["result"][0]["slice_name"] == dashboard.slices[0].slice_name

    @pytest.mark.usefixtures("create_dashboards")
    def test_get_dashboard_charts_not_found(self):
        """
        Dashboard API: Test getting charts belonging to a dashboard that does not exist
        """
        self.login(ADMIN_USERNAME)
        bad_id = self.get_nonexistent_numeric_id(Dashboard)
        uri = f"api/v1/dashboard/{bad_id}/charts"
        response = self.get_assert_metric(uri, "get_charts")
        assert response.status_code == 404

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_get_dashboard_datasets_not_allowed(self):
        self.login(GAMMA_USERNAME)
        uri = "api/v1/dashboard/world_health/datasets"
        response = self.get_assert_metric(uri, "get_datasets")
        assert response.status_code == 403

    @pytest.mark.usefixtures("create_dashboards")
    def test_get_gamma_dashboard_charts(self):
        """
        Check that a gamma user with data access can access dashboard/charts
        """
        from superset.connectors.sqla.models import SqlaTable

        # Set correct role permissions
        gamma_role = security_manager.find_role("Gamma")
        fixture_dataset = db.session.query(SqlaTable).get(1)
        data_access_pvm = security_manager.add_permission_view_menu(
            "datasource_access", fixture_dataset.perm
        )
        gamma_role.permissions.append(data_access_pvm)
        db.session.commit()

        self.login(GAMMA_USERNAME)

        dashboard = self.dashboards[0]
        dashboard.published = True
        db.session.commit()

        uri = f"api/v1/dashboard/{dashboard.id}/charts"
        response = self.get_assert_metric(uri, "get_charts")
        assert response.status_code == 200

        # rollback permission change
        data_access_pvm = security_manager.find_permission_view_menu(
            "datasource_access", fixture_dataset.perm
        )
        security_manager.del_permission_role(gamma_role, data_access_pvm)

    @pytest.mark.usefixtures("create_dashboards")
    def test_get_dashboard_charts_empty(self):
        """
        Dashboard API: Test getting charts belonging to a dashboard without any charts
        """
        self.login(ADMIN_USERNAME)
        # the fixture setup assigns no charts to the second half of dashboards
        uri = f"api/v1/dashboard/{self.dashboards[-1].id}/charts"
        response = self.get_assert_metric(uri, "get_charts")
        assert response.status_code == 200
        data = json.loads(response.data.decode("utf-8"))
        assert data["result"] == []

    def test_get_dashboard(self):
        """
        Dashboard API: Test get dashboard
        """
        admin = self.get_user("admin")
        dashboard = self.insert_dashboard(
            "title", "slug1", [admin.id], created_by=admin, desc="description"
        )
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard.id}"
        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 200
        with override_user(admin):
            expected_result = {
                "certified_by": None,
                "certification_details": None,
                "changed_by": None,
                "changed_by_name": "",
                "charts": [],
                "created_by": {
                    "id": 1,
                    "first_name": "admin",
                    "last_name": "user",
                },
                "id": dashboard.id,
                "uuid": str(dashboard.uuid),
                "css": "",
                "dashboard_title": "title",
                "localized_title": "title",
                "localized_native_filter_names": None,
                "datasources": [],
                "json_metadata": "",
                "editors": [
                    {
                        "id": ANY,
                        "label": "admin user",
                        "secondary_label": "admin@fab.org",
                        "type": 1,
                        "img": ANY,
                    }
                ],
                "viewers": [],
                "position_json": "",
                "published": False,
                "url": "/dashboard/slug1/",
                "slug": "slug1",
                "tags": [],
                "thumbnail_url": dashboard.thumbnail_url,
                "is_managed_externally": False,
                "theme": None,
                "description": "description",
            }
        data = json.loads(rv.data.decode("utf-8"))
        assert "changed_on" in data["result"]
        assert "changed_on_delta_humanized" in data["result"]
        assert "created_on_delta_humanized" in data["result"]
        for key, value in data["result"].items():
            # We can't assert timestamp values
            if key not in (
                "changed_on",
                "changed_on_delta_humanized",
                "created_on_delta_humanized",
            ):
                assert value == expected_result[key]
        # rollback changes
        db.session.delete(dashboard)
        db.session.commit()

    def test_get_dashboard_derives_stale_filter_scope(self):
        """
        Dashboard API: ``chartsInScope`` is derived from the layout, not read
        back from the stored cache.
        """
        admin = self.get_user("admin")
        slices = db.session.query(Slice).limit(2).all()
        positions = {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {"id": "GRID_ID", "type": "GRID", "parents": ["ROOT_ID"]},
        }
        for slc in slices:
            positions[f"CHART-{slc.id}"] = {
                "id": f"CHART-{slc.id}",
                "type": "CHART",
                "meta": {"chartId": slc.id},
                "parents": ["ROOT_ID", "GRID_ID"],
            }
        # A scope naming charts the dashboard does not contain - the state every
        # seeded and imported dashboard starts in.
        stored_metadata = {
            "native_filter_configuration": [
                {
                    "id": "NATIVE_FILTER-1",
                    "name": "Region",
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                    "chartsInScope": [90001, 90002],
                    "tabsInScope": ["TAB-gone"],
                }
            ]
        }
        dashboard = self.insert_dashboard(
            "scope-cache",
            "scope-cache",
            [admin.id],
            slices=slices,
            position_json=json.dumps(positions),
            json_metadata=json.dumps(stored_metadata),
        )

        self.login(ADMIN_USERNAME)
        rv = self.get_assert_metric(f"api/v1/dashboard/{dashboard.id}", "get")
        assert rv.status_code == 200

        response_metadata = json.loads(
            json.loads(rv.data.decode("utf-8"))["result"]["json_metadata"]
        )
        native_filter = response_metadata["native_filter_configuration"][0]
        assert sorted(native_filter["chartsInScope"]) == sorted(
            slc.id for slc in slices
        )
        assert native_filter["tabsInScope"] == []
        assert native_filter["name"] == "Region"
        # Deriving is read-only; the stored document is left alone.
        assert json.loads(dashboard.json_metadata) == stored_metadata

        db.session.delete(dashboard)
        db.session.commit()

    def test_get_dashboard_with_columns(self):
        """
        Dashboard API: Test get dashboard with column selection via q param
        """
        admin = self.get_user("admin")
        dashboard = self.insert_dashboard(
            "title", "slug1", [admin.id], created_by=admin
        )
        self.login(ADMIN_USERNAME)
        params = rison.dumps({"columns": ["id", "dashboard_title"]})
        uri = f"api/v1/dashboard/{dashboard.id}?q={params}"
        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        result = data["result"]
        assert result["id"] == dashboard.id
        assert result["dashboard_title"] == "title"
        assert "thumbnail_url" not in result
        assert "slug" not in result
        # rollback changes
        db.session.delete(dashboard)
        db.session.commit()

    def test_get_dashboard_with_invalid_rison_q(self):
        """
        Dashboard API: Test get dashboard with malformed rison returns 400
        """
        admin = self.get_user("admin")
        dashboard = self.insert_dashboard(
            "title", "slug1", [admin.id], created_by=admin
        )
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard.id}?q=(("
        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 400
        # rollback changes
        db.session.delete(dashboard)
        db.session.commit()

    def test_get_dashboard_with_non_dict_q(self):
        """
        Dashboard API: Test get dashboard with non-dict rison returns full response
        """
        admin = self.get_user("admin")
        dashboard = self.insert_dashboard(
            "title", "slug1", [admin.id], created_by=admin
        )
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard.id}?q=a_string"
        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        # non-dict q is ignored, full response returned
        assert "thumbnail_url" in data["result"]
        # rollback changes
        db.session.delete(dashboard)
        db.session.commit()

    def test_get_dashboard_with_columns_data_key_mapping(self):
        """
        Dashboard API: Test that data_key columns like changed_on_delta_humanized work
        """
        admin = self.get_user("admin")
        dashboard = self.insert_dashboard(
            "title", "slug1", [admin.id], created_by=admin
        )
        self.login(ADMIN_USERNAME)
        params = rison.dumps({"columns": ["id", "changed_on_delta_humanized"]})
        uri = f"api/v1/dashboard/{dashboard.id}?q={params}"
        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        result = data["result"]
        assert "id" in result
        assert "changed_on_delta_humanized" in result
        assert "dashboard_title" not in result
        # rollback changes
        db.session.delete(dashboard)
        db.session.commit()

    @patch("superset.dashboards.schemas.security_manager.has_guest_access")
    @patch("superset.dashboards.schemas.security_manager.is_guest_user")
    def test_get_dashboard_as_guest(self, is_guest_user, has_guest_access):
        """
        Dashboard API: Test get dashboard as guest
        """
        admin = self.get_user("admin")
        dashboard = self.insert_dashboard(
            "title", "slug1", [admin.id], created_by=admin
        )
        is_guest_user.return_value = True
        has_guest_access.return_value = True
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard.id}"
        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        for excluded_key in ["changed_by", "changed_by_name", "editors"]:
            assert excluded_key not in data["result"]
        # rollback changes
        db.session.delete(dashboard)
        db.session.commit()

    def test_info_dashboard(self):
        """
        Dashboard API: Test info
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/_info"
        rv = self.get_assert_metric(uri, "info")
        assert rv.status_code == 200

    def test_info_security_dashboard(self):
        """
        Dashboard API: Test info security
        """
        self.login(ADMIN_USERNAME)
        params = {"keys": ["permissions"]}
        uri = f"api/v1/dashboard/_info?q={rison.dumps(params)}"
        rv = self.get_assert_metric(uri, "info")
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert set(data["permissions"]) == {
            "can_read",
            "can_write",
            "can_export",
            "can_export_as_example",
            "can_get_embedded",
            "can_delete_embedded",
            "can_set_embedded",
            "can_cache_dashboard_screenshot",
            "can_put_chart_customizations",
        }

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_get_dashboard_not_found(self):
        """
        Dashboard API: Test get dashboard not found
        """
        bad_id = self.get_nonexistent_numeric_id(Dashboard)
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{bad_id}"
        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 404

    def test_get_dashboard_no_data_access(self):
        """
        Dashboard API: Test get dashboard without data access
        """
        admin = self.get_user("admin")
        dashboard = self.insert_dashboard("title", "slug1", [admin.id])

        self.login(GAMMA_USERNAME)
        uri = f"api/v1/dashboard/{dashboard.id}"
        rv = self.client.get(uri)
        assert rv.status_code == 403
        # rollback changes
        db.session.delete(dashboard)
        db.session.commit()

    def test_get_dashboards_changed_on(self):
        """
        Dashboard API: Test get dashboards changed on
        """
        from datetime import datetime
        import humanize

        with freeze_time("2020-01-01T00:00:00Z"):
            admin = self.get_user("admin")
            dashboard = self.insert_dashboard("title", "slug1", [admin.id])

            self.login(ADMIN_USERNAME)

            arguments = {
                "order_column": "changed_on_delta_humanized",
                "order_direction": "desc",
            }
            uri = f"api/v1/dashboard/?q={rison.dumps(arguments)}"

            rv = self.get_assert_metric(uri, "get_list")
            assert rv.status_code == 200
            data = json.loads(rv.data.decode("utf-8"))
            assert data["result"][0][
                "changed_on_delta_humanized"
            ] == humanize.naturaltime(datetime.now())

            # rollback changes
            db.session.delete(dashboard)
            db.session.commit()

    def test_get_dashboards_admin_sees_existing_dashboards(self):
        """Regression for #25890: GET /api/v1/dashboard/ as an Admin user should
        return existing dashboards, not an empty list. The original report
        showed an Admin getting {"count": 0, "ids": []} despite dashboards
        existing in the database."""
        admin = self.get_user("admin")
        dashboard = self.insert_dashboard(
            "regression_25890_dashboard", "regression-25890", [admin.id]
        )
        try:
            self.login(ADMIN_USERNAME)
            rv = self.client.get("api/v1/dashboard/")
            assert rv.status_code == 200
            data = json.loads(rv.data.decode("utf-8"))
            assert data["count"] >= 1, (
                f"Admin received empty dashboard list despite "
                f"{dashboard.dashboard_title!r} existing; see issue #25890"
            )
            titles = [d["dashboard_title"] for d in data["result"]]
            assert dashboard.dashboard_title in titles, (
                f"Admin list missing the inserted dashboard. Got titles: {titles}"
            )
        finally:
            db.session.delete(dashboard)
            db.session.commit()

    def test_get_dashboards_list_omits_extra_editors_by_default(self):
        """No EXTRA_EDITORS_RESOLVER configured: list rows omit extra_editors."""
        admin = self.get_user("admin")
        dashboard = self.insert_dashboard(
            "no_extra_editors_list_dashboard",
            "no-extra-editors-list-dashboard",
            [admin.id],
        )
        try:
            self.login(ADMIN_USERNAME)
            rv = self.client.get("api/v1/dashboard/")
            assert rv.status_code == 200
            data = json.loads(rv.data.decode("utf-8"))
            row = next(
                d
                for d in data["result"]
                if d["dashboard_title"] == dashboard.dashboard_title
            )
            assert "extra_editors" not in row
        finally:
            db.session.delete(dashboard)
            db.session.commit()

    @with_config({"EXTRA_EDITORS_RESOLVER": lambda resource: [123]})
    def test_get_dashboards_list_includes_extra_editors_when_resolver_configured(
        self,
    ):
        """List rows get extra_editors too, mirroring the single-object GET."""
        admin = self.get_user("admin")
        dashboard = self.insert_dashboard(
            "extra_editors_list_dashboard",
            "extra-editors-list-dashboard",
            [admin.id],
        )
        try:
            self.login(ADMIN_USERNAME)
            rv = self.client.get("api/v1/dashboard/")
            assert rv.status_code == 200
            data = json.loads(rv.data.decode("utf-8"))
            row = next(
                d
                for d in data["result"]
                if d["dashboard_title"] == dashboard.dashboard_title
            )
            assert row["extra_editors"] == [123]
        finally:
            db.session.delete(dashboard)
            db.session.commit()

    def test_get_charts_admin_sees_existing_charts(self):
        """Regression for #25890: GET /api/v1/chart/ as an Admin user should
        return existing charts, not an empty list."""
        admin = self.get_user("admin")
        chart = self.insert_chart("regression_25890_chart", [admin.id], 1, params="{}")
        try:
            self.login(ADMIN_USERNAME)
            rv = self.client.get("api/v1/chart/")
            assert rv.status_code == 200
            data = json.loads(rv.data.decode("utf-8"))
            assert data["count"] >= 1, (
                f"Admin received empty chart list despite "
                f"{chart.slice_name!r} existing; see issue #25890"
            )
            names = [c["slice_name"] for c in data["result"]]
            assert chart.slice_name in names, (
                f"Admin list missing the inserted chart. Got slice_names: {names}"
            )
        finally:
            db.session.delete(chart)
            db.session.commit()

    def test_get_charts_list_omits_extra_editors_by_default(self):
        """No EXTRA_EDITORS_RESOLVER configured: list rows omit extra_editors."""
        admin = self.get_user("admin")
        chart = self.insert_chart(
            "no_extra_editors_list_chart", [admin.id], 1, params="{}"
        )
        try:
            self.login(ADMIN_USERNAME)
            rv = self.client.get("api/v1/chart/")
            assert rv.status_code == 200
            data = json.loads(rv.data.decode("utf-8"))
            row = next(c for c in data["result"] if c["slice_name"] == chart.slice_name)
            assert "extra_editors" not in row
        finally:
            db.session.delete(chart)
            db.session.commit()

    @with_config({"EXTRA_EDITORS_RESOLVER": lambda resource: [123]})
    def test_get_charts_list_includes_extra_editors_when_resolver_configured(self):
        """List rows get extra_editors too, mirroring the single-object GET."""
        admin = self.get_user("admin")
        chart = self.insert_chart(
            "extra_editors_list_chart", [admin.id], 1, params="{}"
        )
        try:
            self.login(ADMIN_USERNAME)
            rv = self.client.get("api/v1/chart/")
            assert rv.status_code == 200
            data = json.loads(rv.data.decode("utf-8"))
            row = next(c for c in data["result"] if c["slice_name"] == chart.slice_name)
            assert row["extra_editors"] == [123]
        finally:
            db.session.delete(chart)
            db.session.commit()

    def test_get_dashboards_filter(self):
        """
        Dashboard API: Test get dashboards filter
        """
        admin = self.get_user("admin")
        gamma = self.get_user("gamma")
        dashboard = self.insert_dashboard("title", "slug1", [admin.id, gamma.id])

        self.login(ADMIN_USERNAME)

        arguments = {
            "filters": [{"col": "dashboard_title", "opr": "sw", "value": "ti"}]
        }
        uri = f"api/v1/dashboard/?q={rison.dumps(arguments)}"

        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 1

        admin_subject = subjects_from_users([admin])[0]
        gamma_subject = subjects_from_users([gamma])[0]
        arguments = {
            "filters": [
                {
                    "col": "editors",
                    "opr": "rel_m_m",
                    "value": [admin_subject.id, gamma_subject.id],
                }
            ]
        }
        uri = f"api/v1/dashboard/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 1

        # rollback changes
        db.session.delete(dashboard)
        db.session.commit()

    @pytest.mark.usefixtures("create_dashboards")
    def test_get_dashboards_title_or_slug_filter(self):
        """
        Dashboard API: Test get dashboards title or slug filter
        """
        # Test title filter with ilike
        arguments = {
            "filters": [
                {"col": "dashboard_title", "opr": "title_or_slug", "value": "title1"}
            ],
            "order_column": "dashboard_title",
            "order_direction": "asc",
            "keys": ["none"],
            "columns": ["dashboard_title", "slug"],
        }
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 1

        expected_response = [
            {"slug": "slug1", "dashboard_title": "title1"},
        ]
        assert data["result"] == expected_response

        # Test slug filter with ilike
        arguments["filters"][0]["value"] = "slug2"
        uri = f"api/v1/dashboard/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 1

        expected_response = [
            {"slug": "slug2", "dashboard_title": "title2"},
        ]
        assert data["result"] == expected_response

        self.logout()
        self.login(GAMMA_USERNAME)
        uri = f"api/v1/dashboard/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 0

    @pytest.mark.usefixtures("create_dashboards")
    def test_get_dashboards_favorite_filter(self):
        """
        Dashboard API: Test get dashboards favorite filter
        """
        admin = self.get_user("admin")
        users_favorite_query = db.session.query(FavStar.obj_id).filter(
            and_(FavStar.user_id == admin.id, FavStar.class_name == "Dashboard")
        )
        expected_models = (
            db.session.query(Dashboard)
            .filter(and_(Dashboard.id.in_(users_favorite_query)))
            .order_by(Dashboard.dashboard_title.asc())
            .all()
        )

        arguments = {
            "filters": [{"col": "id", "opr": "dashboard_is_favorite", "value": True}],
            "order_column": "dashboard_title",
            "order_direction": "asc",
            "keys": ["none"],
            "columns": ["dashboard_title"],
        }
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert len(expected_models) == data["count"]

        for i, expected_model in enumerate(expected_models):
            assert (
                expected_model.dashboard_title == data["result"][i]["dashboard_title"]
            )

    @pytest.mark.usefixtures("create_dashboards_some_with_tags")
    def test_get_dashboards_tag_filters(self):
        """
        Dashboard API: Test get dashboards with tag filters
        """
        # Get custom tags relationship
        tags = {
            "first_tag": db.session.query(Tag).filter(Tag.name == "first_tag").first(),
            "second_tag": db.session.query(Tag)
            .filter(Tag.name == "second_tag")
            .first(),
            "third_tag": db.session.query(Tag).filter(Tag.name == "third_tag").first(),
        }
        dashboard_tag_relationship = {
            tag.name: db.session.query(Dashboard.id)
            .join(Dashboard.tags)
            .filter(Tag.id == tag.id)
            .all()
            for tag in tags.values()
        }

        # Validate API results for each tag
        for tag_name, tag in tags.items():
            expected_dashboards = dashboard_tag_relationship[tag_name]

            # Filter by tag ID
            filter_params = get_filter_params("dashboard_tag_id", tag.id)
            response_by_id = self.get_list("dashboard", filter_params)
            assert response_by_id.status_code == 200
            data_by_id = json.loads(response_by_id.data.decode("utf-8"))

            # Filter by tag name
            filter_params = get_filter_params("dashboard_tags", tag.name)
            response_by_name = self.get_list("dashboard", filter_params)
            assert response_by_name.status_code == 200
            data_by_name = json.loads(response_by_name.data.decode("utf-8"))

            # Compare results
            assert data_by_id["count"] == data_by_name["count"], len(
                expected_dashboards
            )
            assert set(chart["id"] for chart in data_by_id["result"]) == set(  # noqa: C401
                chart["id"] for chart in data_by_name["result"]
            ), set(chart.id for chart in expected_dashboards)  # noqa: C401

    @pytest.mark.usefixtures("create_dashboards")
    def test_get_current_user_favorite_status(self):
        """
        Dataset API: Test get current user favorite stars
        """
        admin = self.get_user("admin")
        users_favorite_ids = [
            star.obj_id
            for star in db.session.query(FavStar.obj_id)
            .filter(
                and_(
                    FavStar.user_id == admin.id,
                    FavStar.class_name == FavStarClassName.DASHBOARD,
                )
            )
            .all()
        ]

        assert users_favorite_ids
        arguments = [dash.id for dash in db.session.query(Dashboard.id).all()]
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/favorite_status/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        for res in data["result"]:
            if res["id"] in users_favorite_ids:
                assert res["value"]

    def test_add_favorite(self):
        """
        Dataset API: Test add dashboard to favorites
        """
        # Let database auto-generate ID and use unique names
        import uuid

        unique_id = uuid.uuid4().hex[:8]
        dashboard = Dashboard(
            dashboard_title=f"test_dashboard_{unique_id}",
            slug=f"test_slug_{unique_id}",
            slices=[],
            published=True,
        )
        db.session.add(dashboard)
        db.session.commit()

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/favorite_status/?q={rison.dumps([dashboard.id])}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        for res in data["result"]:
            assert res["value"] is False

        uri = f"api/v1/dashboard/{dashboard.id}/favorites/"
        self.client.post(uri)

        uri = f"api/v1/dashboard/favorite_status/?q={rison.dumps([dashboard.id])}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        for res in data["result"]:
            assert res["value"] is True

        db.session.delete(dashboard)
        db.session.commit()

    def test_remove_favorite(self):
        """
        Dataset API: Test remove dashboard from favorites
        """
        # Let database auto-generate ID and use unique names
        import uuid

        unique_id = uuid.uuid4().hex[:8]
        dashboard = Dashboard(
            dashboard_title=f"test_dashboard_{unique_id}",
            slug=f"test_slug_{unique_id}",
            slices=[],
            published=True,
        )
        db.session.add(dashboard)
        db.session.commit()

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard.id}/favorites/"
        self.client.post(uri)

        uri = f"api/v1/dashboard/favorite_status/?q={rison.dumps([dashboard.id])}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        for res in data["result"]:
            assert res["value"] is True

        uri = f"api/v1/dashboard/{dashboard.id}/favorites/"
        self.client.delete(uri)

        uri = f"api/v1/dashboard/favorite_status/?q={rison.dumps([dashboard.id])}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        for res in data["result"]:
            assert res["value"] is False

        db.session.delete(dashboard)
        db.session.commit()

    @pytest.mark.usefixtures("create_dashboards")
    def test_get_dashboards_not_favorite_filter(self):
        """
        Dashboard API: Test get dashboards not favorite filter
        """
        admin = self.get_user("admin")
        users_favorite_query = db.session.query(FavStar.obj_id).filter(
            and_(FavStar.user_id == admin.id, FavStar.class_name == "Dashboard")
        )
        expected_models = (
            db.session.query(Dashboard)
            .filter(and_(~Dashboard.id.in_(users_favorite_query)))
            .order_by(Dashboard.dashboard_title.asc())
            .all()
        )
        arguments = {
            "filters": [{"col": "id", "opr": "dashboard_is_favorite", "value": False}],
            "order_column": "dashboard_title",
            "order_direction": "asc",
            "keys": ["none"],
            "columns": ["dashboard_title"],
        }
        uri = f"api/v1/dashboard/?q={rison.dumps(arguments)}"
        self.login(ADMIN_USERNAME)
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert len(expected_models) == data["count"]
        for i, expected_model in enumerate(expected_models):
            assert (
                expected_model.dashboard_title == data["result"][i]["dashboard_title"]
            )

    @pytest.mark.usefixtures("create_dashboards")
    def test_gets_certified_dashboards_filter(self):
        arguments = {
            "filters": [
                {
                    "col": "id",
                    "opr": "dashboard_is_certified",
                    "value": True,
                }
            ],
            "keys": ["none"],
            "columns": ["dashboard_title"],
        }
        self.login(ADMIN_USERNAME)

        uri = f"api/v1/dashboard/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == DASHBOARDS_FIXTURE_COUNT

    @pytest.mark.usefixtures("create_dashboards")
    def test_gets_not_certified_dashboards_filter(self):
        # Get all uncertified dashboards to check if any belong to this test
        arguments = {
            "filters": [
                {
                    "col": "id",
                    "opr": "dashboard_is_certified",
                    "value": False,
                }
            ],
            "keys": ["none"],
            "columns": ["dashboard_title"],
        }
        self.login(ADMIN_USERNAME)

        uri = f"api/v1/dashboard/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))

        # Filter results to only count dashboards that could belong to this fixture
        # The create_dashboards fixture creates dashboards with titles like
        # "title0", "title1", etc.
        fixture_uncertified_count = 0
        for result in data["result"]:
            title = result["dashboard_title"]
            # Only count dashboards that match the fixture naming pattern
            if title and title.startswith("title") and title[5:].isdigit():
                fixture_uncertified_count += 1

        assert fixture_uncertified_count == 0

    @pytest.mark.usefixtures("create_created_by_gamma_dashboards")
    def test_get_dashboards_created_by_me(self):
        """
        Dashboard API: Test get dashboards created by current user
        """
        query = {
            "columns": ["created_on_delta_humanized", "dashboard_title", "url"],
            "filters": [
                {"col": "created_by", "opr": "dashboard_created_by_me", "value": "me"}
            ],
            "order_column": "changed_on",
            "order_direction": "desc",
            "page": 0,
            "page_size": 100,
        }
        uri = f"api/v1/dashboard/?q={rison.dumps(query)}"
        self.login(GAMMA_USERNAME)
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert len(data["result"]) == 2
        assert list(data["result"][0].keys()) == query["columns"]
        expected_results = [
            {
                "dashboard_title": "create_title1",
                "url": "/dashboard/create_slug1/",
            },
            {
                "dashboard_title": "create_title0",
                "url": "/dashboard/create_slug0/",
            },
        ]
        for idx, response_item in enumerate(data["result"]):
            for key, value in expected_results[idx].items():
                assert response_item[key] == value

    def test_get_dashboard_tabs(self):
        """
        Dashboard API: Test get dashboard tabs
        """
        position_data = {
            "GRID_ID": {"children": [], "id": "GRID_ID", "type": "GRID"},
            "ROOT_ID": {
                "children": ["TABS-tDGEcwZ82u"],
                "id": "ROOT_ID",
                "type": "ROOT",
            },
            "TAB-0TkqQRxzg7": {
                "children": [],
                "id": "TAB-0TkqQRxzg7",
                "meta": {"text": "P2 - T1"},
                "type": "TAB",
            },
            "TAB-1iG_yOlKA2": {
                "children": [],
                "id": "TAB-1iG_yOlKA2",
                "meta": {"text": "P1 - T1"},
                "type": "TAB",
            },
            "TAB-2dgADEurF": {
                "children": ["TABS-LsyXZWG2rk"],
                "id": "TAB-2dgADEurF",
                "meta": {"text": "P1 - T2"},
                "type": "TAB",
            },
            "TAB-BJIt5SdCx3": {
                "children": [],
                "id": "TAB-BJIt5SdCx3",
                "meta": {"text": "P1 - T2 - T1"},
                "type": "TAB",
            },
            "TAB-CjZlNL5Uz": {
                "children": ["TABS-Ji_K1ZBE0M"],
                "id": "TAB-CjZlNL5Uz",
                "meta": {"text": "Parent Tab 2"},
                "type": "TAB",
            },
            "TAB-Nct5fiHtn": {
                "children": [],
                "id": "TAB-Nct5fiHtn",
                "meta": {"text": "P1 - T2 - T3"},
                "type": "TAB",
            },
            "TAB-PumuDkWKq": {
                "children": [],
                "id": "TAB-PumuDkWKq",
                "meta": {"text": "P2 - T2"},
                "type": "TAB",
            },
            "TAB-hyTv5L7zz": {
                "children": [],
                "id": "TAB-hyTv5L7zz",
                "meta": {"text": "P1 - T2 - T2"},
                "type": "TAB",
            },
            "TAB-qL7fSzr3jl": {
                "children": ["TABS-N8ODUqp2sE"],
                "id": "TAB-qL7fSzr3jl",
                "meta": {"text": "Parent Tab 1"},
                "type": "TAB",
            },
            "TABS-Ji_K1ZBE0M": {
                "children": ["TAB-0TkqQRxzg7", "TAB-PumuDkWKq"],
                "id": "TABS-Ji_K1ZBE0M",
                "meta": {},
                "type": "TABS",
            },
            "TABS-LsyXZWG2rk": {
                "children": ["TAB-BJIt5SdCx3", "TAB-hyTv5L7zz", "TAB-Nct5fiHtn"],
                "id": "TABS-LsyXZWG2rk",
                "meta": {},
                "type": "TABS",
            },
            "TABS-N8ODUqp2sE": {
                "children": ["TAB-1iG_yOlKA2", "TAB-2dgADEurF"],
                "id": "TABS-N8ODUqp2sE",
                "meta": {},
                "type": "TABS",
            },
            "TABS-tDGEcwZ82u": {
                "children": ["TAB-qL7fSzr3jl", "TAB-CjZlNL5Uz"],
                "id": "TABS-tDGEcwZ82u",
                "meta": {},
                "type": "TABS",
            },
        }
        admin_id = self.get_user("admin").id
        dashboard = self.insert_dashboard(
            "title", "slug", [admin_id], position_json=json.dumps(position_data)
        )
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard.id}/tabs"
        rv = self.get_assert_metric(uri, "get_tabs")
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {
            "result": {
                "all_tabs": {
                    "TAB-0TkqQRxzg7": "P2 - T1",
                    "TAB-1iG_yOlKA2": "P1 - T1",
                    "TAB-2dgADEurF": "P1 - T2",
                    "TAB-BJIt5SdCx3": "P1 - T2 - T1",
                    "TAB-CjZlNL5Uz": "Parent Tab 2",
                    "TAB-Nct5fiHtn": "P1 - T2 - T3",
                    "TAB-PumuDkWKq": "P2 - T2",
                    "TAB-hyTv5L7zz": "P1 - T2 - T2",
                    "TAB-qL7fSzr3jl": "Parent Tab 1",
                },
                "native_filters": {},
                "tab_tree": [
                    {
                        "children": [
                            {
                                "children": [],
                                "title": "P1 - T1",
                                "value": "TAB-1iG_yOlKA2",
                            },
                            {
                                "children": [
                                    {
                                        "children": [],
                                        "title": "P1 - T2 - T1",
                                        "value": "TAB-BJIt5SdCx3",
                                    },
                                    {
                                        "children": [],
                                        "title": "P1 - T2 - T2",
                                        "value": "TAB-hyTv5L7zz",
                                    },
                                    {
                                        "children": [],
                                        "title": "P1 - T2 - T3",
                                        "value": "TAB-Nct5fiHtn",
                                    },
                                ],
                                "title": "P1 - T2",
                                "value": "TAB-2dgADEurF",
                            },
                        ],
                        "title": "Parent Tab 1",
                        "value": "TAB-qL7fSzr3jl",
                    },
                    {
                        "children": [
                            {
                                "children": [],
                                "title": "P2 - T1",
                                "value": "TAB-0TkqQRxzg7",
                            },
                            {
                                "children": [],
                                "title": "P2 - T2",
                                "value": "TAB-PumuDkWKq",
                            },
                        ],
                        "title": "Parent Tab 2",
                        "value": "TAB-CjZlNL5Uz",
                    },
                ],
            }
        }
        assert rv.status_code == 200
        assert response == expected_response
        db.session.delete(dashboard)
        db.session.commit()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_get_dashboard_tabs_not_found(self):
        """
        Dashboard API: Test get dashboard tabs not found
        """
        bad_id = self.get_nonexistent_numeric_id(Dashboard)
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{bad_id}/tabs"
        rv = self.get_assert_metric(uri, "get_tabs")
        assert rv.status_code == 404

    def create_dashboard_import(self):
        buf = BytesIO()
        with ZipFile(buf, "w") as bundle:
            with bundle.open("dashboard_export/metadata.yaml", "w") as fp:
                fp.write(yaml.safe_dump(dashboard_metadata_config).encode())
            with bundle.open(
                "dashboard_export/databases/imported_database.yaml", "w"
            ) as fp:
                fp.write(yaml.safe_dump(database_config).encode())
            with bundle.open(
                "dashboard_export/datasets/imported_dataset.yaml", "w"
            ) as fp:
                fp.write(yaml.safe_dump(dataset_config).encode())
            with bundle.open("dashboard_export/charts/imported_chart.yaml", "w") as fp:
                fp.write(yaml.safe_dump(chart_config).encode())
            with bundle.open(
                "dashboard_export/dashboards/imported_dashboard.yaml", "w"
            ) as fp:
                fp.write(yaml.safe_dump(dashboard_config).encode())
        buf.seek(0)
        return buf

    def create_invalid_dashboard_import(self):
        buf = BytesIO()
        with ZipFile(buf, "w") as bundle:
            with bundle.open("sql/dump.sql", "w") as fp:
                fp.write(b"CREATE TABLE foo (bar INT)")
        buf.seek(0)
        return buf

    def test_delete_dashboard(self):
        """
        Dashboard API: Test delete
        """
        admin_id = self.get_user("admin").id
        dashboard_id = self.insert_dashboard("title", "slug1", [admin_id]).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}"
        rv = self.delete_assert_metric(uri, "delete")
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        assert model is None
        log = self.get_latest_log("DashboardRestApi.delete")
        assert log.dashboard_id == dashboard_id

    def test_delete_bulk_dashboards(self):
        """
        Dashboard API: Test delete bulk
        """
        admin_id = self.get_user("admin").id
        dashboard_count = 4
        dashboard_ids = list()  # noqa: C408
        for dashboard_name_index in range(dashboard_count):
            dashboard_ids.append(
                self.insert_dashboard(
                    f"title{dashboard_name_index}",
                    f"slug{dashboard_name_index}",
                    [admin_id],
                ).id
            )
        self.login(ADMIN_USERNAME)
        argument = dashboard_ids
        uri = f"api/v1/dashboard/?q={rison.dumps(argument)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": f"Deleted {dashboard_count} dashboards"}
        assert response == expected_response
        for dashboard_id in dashboard_ids:
            model = db.session.query(Dashboard).get(dashboard_id)
            assert model is None
        # a single integer column cannot hold every id, so the full list is
        # recorded in the JSON payload instead
        log = self.get_latest_log("DashboardRestApi.bulk_delete")
        assert log.dashboard_id is None
        assert json.loads(log.json)["dashboard_ids"] == dashboard_ids

    def test_delete_bulk_embedded_dashboards(self):
        """
        Dashboard API: Test delete bulk embedded
        """
        user = self.get_user("admin")
        dashboard_count = 4
        dashboard_ids = list()  # noqa: C408
        for dashboard_name_index in range(dashboard_count):
            dashboard_ids.append(
                self.insert_dashboard(
                    f"title{dashboard_name_index}",
                    None,
                    [user.id],
                ).id
            )
        self.login(username=user.username)
        for dashboard_id in dashboard_ids:
            # post succeeds and returns value
            allowed_domains = ["test.example", "embedded.example"]
            resp = self.post_assert_metric(
                f"api/v1/dashboard/{dashboard_id}/embedded",
                {"allowed_domains": allowed_domains},
                "set_embedded",
            )
            assert resp.status_code == 200
            result = json.loads(resp.data.decode("utf-8"))["result"]
            assert result["uuid"] is not None
            assert result["uuid"] != ""
            assert result["allowed_domains"] == allowed_domains
        argument = dashboard_ids
        uri = f"api/v1/dashboard/?q={rison.dumps(argument)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": f"Deleted {dashboard_count} dashboards"}
        assert response == expected_response
        for dashboard_id in dashboard_ids:
            model = db.session.query(Dashboard).get(dashboard_id)
            assert model is None

    def test_delete_bulk_dashboards_bad_request(self):
        """
        Dashboard API: Test delete bulk bad request
        """
        dashboard_ids = [1, "a"]
        self.login(ADMIN_USERNAME)
        argument = dashboard_ids
        uri = f"api/v1/dashboard/?q={rison.dumps(argument)}"
        rv = self.client.delete(uri)
        assert rv.status_code == 400

    def test_delete_not_found_dashboard(self):
        """
        Dashboard API: Test not found delete
        """
        self.login(ADMIN_USERNAME)
        dashboard_id = 1000
        uri = f"api/v1/dashboard/{dashboard_id}"
        rv = self.client.delete(uri)
        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_dashboard_with_report")
    def test_delete_dashboard_with_report(self):
        """
        Dashboard API: Test delete with associated report
        """
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard.id)
            .filter(Dashboard.dashboard_title == "dashboard_report")
            .one_or_none()
        )
        uri = f"api/v1/dashboard/{dashboard.id}"
        with patch("superset.dashboards.api.logger") as mock_logger:
            rv = self.client.delete(uri)
        response = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 422
        expected_response = {
            "message": "There are associated alerts or reports: report_with_dashboard"
        }
        assert response == expected_response
        # An expected, user-caused refusal: logged at INFO, not as an ERROR
        # with a traceback.
        mock_logger.error.assert_not_called()
        mock_logger.info.assert_called_once()

    @patch("superset.dashboards.api.DeleteDashboardCommand.run")
    def test_delete_dashboard_failed(self, mock_run):
        """
        Dashboard API: Test delete failing for a reason other than reports
        """
        mock_run.side_effect = DashboardDeleteFailedError()
        admin_id = self.get_user("admin").id
        dashboard = self.insert_dashboard("title", "slug_delete_failed", [admin_id])
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard.id}"
        with patch("superset.dashboards.api.logger") as mock_logger:
            rv = self.client.delete(uri)
        response = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 422
        assert response == {"message": "Dashboard could not be deleted."}
        mock_logger.error.assert_called_once()
        db.session.delete(dashboard)
        db.session.commit()

    def test_delete_bulk_dashboards_not_found(self):
        """
        Dashboard API: Test delete bulk not found
        """
        dashboard_ids = [1001, 1002]
        self.login(ADMIN_USERNAME)
        argument = dashboard_ids
        uri = f"api/v1/dashboard/?q={rison.dumps(argument)}"
        rv = self.client.delete(uri)
        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_dashboard_with_report", "create_dashboards")
    def test_delete_bulk_dashboard_with_report(self):
        """
        Dashboard API: Test bulk delete with associated report
        """
        self.login(ADMIN_USERNAME)
        dashboard_with_report = (
            db.session.query(Dashboard.id)
            .filter(Dashboard.dashboard_title == "dashboard_report")
            .one_or_none()
        )
        dashboards = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title.like("title%"))
            .all()
        )

        dashboard_ids = [dashboard.id for dashboard in dashboards]
        dashboard_ids.append(dashboard_with_report.id)
        uri = f"api/v1/dashboard/?q={rison.dumps(dashboard_ids)}"
        rv = self.client.delete(uri)
        response = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 422
        expected_response = {
            "message": "There are associated alerts or reports: report_with_dashboard"
        }
        assert response == expected_response

    def test_delete_dashboard_admin_not_owned(self):
        """
        Dashboard API: Test admin delete not owned
        """
        gamma_id = self.get_user("gamma").id
        dashboard_id = self.insert_dashboard("title", "slug1", [gamma_id]).id

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}"
        rv = self.client.delete(uri)
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        assert model is None

    def test_delete_bulk_dashboard_admin_not_owned(self):
        """
        Dashboard API: Test admin delete bulk not owned
        """
        gamma_id = self.get_user("gamma").id
        dashboard_count = 4
        dashboard_ids = list()  # noqa: C408
        for dashboard_name_index in range(dashboard_count):
            dashboard_ids.append(
                self.insert_dashboard(
                    f"title{dashboard_name_index}",
                    f"slug{dashboard_name_index}",
                    [gamma_id],
                ).id
            )

        self.login(ADMIN_USERNAME)
        argument = dashboard_ids
        uri = f"api/v1/dashboard/?q={rison.dumps(argument)}"
        rv = self.client.delete(uri)
        response = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        expected_response = {"message": f"Deleted {dashboard_count} dashboards"}
        assert response == expected_response

        for dashboard_id in dashboard_ids:
            model = db.session.query(Dashboard).get(dashboard_id)
            assert model is None

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_delete_dashboard_not_owned(self):
        """
        Dashboard API: Test delete try not owned
        """
        user_alpha1 = self.create_user(
            "alpha1", "password", "Alpha", email="alpha1@superset.org"
        )
        user_alpha2 = self.create_user(
            "alpha2", "password", "Alpha", email="alpha2@superset.org"
        )
        existing_slice = (
            db.session.query(Slice).filter_by(slice_name="Girl Name Cloud").first()
        )
        dashboard = self.insert_dashboard(
            "title", "slug1", [user_alpha1.id], slices=[existing_slice], published=True
        )
        self.login(username="alpha2", password="password")  # noqa: S106
        uri = f"api/v1/dashboard/{dashboard.id}"
        rv = self.client.delete(uri)
        assert rv.status_code == 403
        db.session.delete(dashboard)
        db.session.delete(user_alpha1)
        db.session.delete(user_alpha2)
        db.session.commit()

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_delete_bulk_dashboard_not_owned(self):
        """
        Dashboard API: Test delete bulk try not owned
        """
        user_alpha1 = self.create_user(
            "alpha1", "password", "Alpha", email="alpha1@superset.org"
        )
        user_alpha2 = self.create_user(
            "alpha2", "password", "Alpha", email="alpha2@superset.org"
        )
        existing_slice = (
            db.session.query(Slice).filter_by(slice_name="Girl Name Cloud").first()
        )

        dashboard_count = 4
        dashboards = list()  # noqa: C408
        for dashboard_name_index in range(dashboard_count):
            dashboards.append(
                self.insert_dashboard(
                    f"title{dashboard_name_index}",
                    f"slug{dashboard_name_index}",
                    [user_alpha1.id],
                    slices=[existing_slice],
                    published=True,
                )
            )

        owned_dashboard = self.insert_dashboard(
            "title_owned",
            "slug_owned",
            [user_alpha2.id],
            slices=[existing_slice],
            published=True,
        )

        self.login(username="alpha2", password="password")  # noqa: S106

        # verify we can't delete not owned dashboards
        arguments = [dashboard.id for dashboard in dashboards]
        uri = f"api/v1/dashboard/?q={rison.dumps(arguments)}"
        rv = self.client.delete(uri)
        assert rv.status_code == 403
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": "Forbidden"}
        assert response == expected_response

        # nothing is deleted in bulk with a list of owned and not owned dashboards
        arguments = [dashboard.id for dashboard in dashboards] + [owned_dashboard.id]
        uri = f"api/v1/dashboard/?q={rison.dumps(arguments)}"
        rv = self.client.delete(uri)
        assert rv.status_code == 403
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": "Forbidden"}
        assert response == expected_response

        for dashboard in dashboards:
            db.session.delete(dashboard)
        db.session.delete(owned_dashboard)
        db.session.delete(user_alpha1)
        db.session.delete(user_alpha2)
        db.session.commit()

    def test_create_dashboard(self):
        """
        Dashboard API: Test create dashboard
        """
        admin = self.get_user("admin")
        admin_subject = subjects_from_users([admin])[0]
        dashboard_data = {
            "dashboard_title": "title1",
            "slug": "slug1",
            "editors": [admin_subject.id],
            "position_json": '{"a": "A"}',
            "css": "css",
            "json_metadata": '{"refresh_frequency": 30}',
            "published": True,
        }
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/"
        rv = self.post_assert_metric(uri, dashboard_data, "post")
        assert rv.status_code == 201
        data = json.loads(rv.data.decode("utf-8"))
        model = db.session.query(Dashboard).get(data.get("id"))
        # uuid should be returned in the response
        assert "uuid" in data
        assert str(model.uuid) == str(data["uuid"])
        log = self.get_latest_log("DashboardRestApi.post")
        assert log.dashboard_id == model.id
        db.session.delete(model)
        db.session.commit()

    def test_create_dashboard_slug_held_by_soft_deleted(self) -> None:
        """A slug held by a soft-deleted dashboard is actionable.

        Whether a soft-deleted dashboard still reserves its slug depends on
        the schema, not the code: migration 9e1f3b8c4d2a gives PostgreSQL and
        MySQL 8.0+ a partial unique index scoped to live rows (deleted rows
        release the slug, so the second create SUCCEEDS), while SQLite,
        MariaDB, and MySQL < 8 keep a full unique constraint (the insert
        collides at flush). This test introspects which schema it is running
        against; on a SQLite database that has neither (built by
        ``create_all`` from the model, which no longer declares the column
        unique), it creates the full unique index in-test to exercise the
        collision path the way a migration-built database would.

        In the collision case the response must be a 422 naming the deleted
        holder's uuid and the restore endpoint instead of the old opaque
        IntegrityError 422.
        """
        from sqlalchemy import inspect as sa_inspect
        from sqlalchemy import text

        from superset.models.helpers import skip_visibility_filter

        insp: Inspector = sa_inspect(db.engine)
        slug_reserved_by_deleted: bool = any(
            uc["column_names"] == ["slug"]
            for uc in insp.get_unique_constraints("dashboards")
        ) or any(
            ix.get("unique")
            and ix["column_names"] == ["slug"]
            and ix["name"] != "ix_dashboards_active_slug"
            for ix in insp.get_indexes("dashboards")
        )
        test_index: str | None = None
        if not slug_reserved_by_deleted and db.engine.dialect.name == "sqlite":
            test_index = "uq_test_dashboards_slug"
            with db.engine.connect() as conn:
                conn.execute(
                    text(f"CREATE UNIQUE INDEX {test_index} ON dashboards (slug)")
                )
            slug_reserved_by_deleted = True

        self.login(ADMIN_USERNAME)
        uri: str = "api/v1/dashboard/"
        try:
            first: TestResponse = self.post_assert_metric(
                uri, {"dashboard_title": "held", "slug": "slug-reuse-held"}, "post"
            )
            assert first.status_code == 201
            first_id: int = json.loads(first.data.decode("utf-8"))["id"]
            holder: Dashboard = db.session.query(Dashboard).get(first_id)
            holder_uuid: str = str(holder.uuid)
            DashboardDAO.soft_delete([holder])
            db.session.commit()

            rv: TestResponse = self.post_assert_metric(
                uri, {"dashboard_title": "reclaim", "slug": "slug-reuse-held"}, "post"
            )

            if slug_reserved_by_deleted:
                assert rv.status_code == 422
                body: str = rv.data.decode("utf-8")
                assert holder_uuid in body
                assert f"/api/v1/dashboard/{holder_uuid}/restore" in body
            else:
                # Partial-index schema: the deleted row released the slug.
                assert rv.status_code == 201
        finally:
            db.session.rollback()
            with skip_visibility_filter(db.session, Dashboard):
                rows: list[Dashboard] = (
                    db.session.query(Dashboard)
                    .filter(Dashboard.slug == "slug-reuse-held")
                    .all()
                )
            row: Dashboard
            for row in rows:
                db.session.delete(row)
            db.session.commit()
            if test_index:
                with db.engine.connect() as conn:
                    conn.execute(text(f"DROP INDEX {test_index}"))

    def test_create_dashboard_uuid_collision_is_not_slug_guidance(self) -> None:
        """Do not advise restoring an archived slug holder for a UUID collision."""
        from superset.models.helpers import skip_visibility_filter

        # UUIDMixin declares uuid with unique=True, so create_all also creates
        # UUID uniqueness on SQLite; no test-created index is needed here.
        self.login(ADMIN_USERNAME)
        uri: str = "api/v1/dashboard/"
        archived_slug: str = "slug-reuse-uuid-archived"
        live_slug: str = "slug-reuse-uuid-live"
        try:
            first: TestResponse = self.post_assert_metric(
                uri,
                {"dashboard_title": "archived uuid test", "slug": archived_slug},
                "post",
            )
            assert first.status_code == 201
            first_id: int = json.loads(first.data.decode("utf-8"))["id"]
            holder: Dashboard = db.session.query(Dashboard).filter_by(id=first_id).one()
            holder_uuid: str = str(holder.uuid)
            DashboardDAO.soft_delete([holder])
            db.session.commit()
            live: TestResponse = self.post_assert_metric(
                uri, {"dashboard_title": "live uuid test", "slug": live_slug}, "post"
            )
            assert live.status_code == 201
            live_uuid: str = json.loads(live.data.decode("utf-8"))["uuid"]
            response: TestResponse = self.post_assert_metric(
                uri,
                {
                    "dashboard_title": "conflicting uuid",
                    "slug": archived_slug,
                    "uuid": live_uuid,
                },
                "post",
            )
            assert response.status_code == 422
            body: str = response.data.decode("utf-8")
            assert "restore" not in body.lower()
            assert holder_uuid not in body
            assert archived_slug not in body
            assert json.loads(body)["message"] == "Dashboards could not be created."
        finally:
            db.session.rollback()
            with skip_visibility_filter(db.session, Dashboard):
                rows: list[Dashboard] = (
                    db.session.query(Dashboard)
                    .filter(Dashboard.slug.in_([archived_slug, live_slug]))
                    .all()
                )
            row: Dashboard
            for row in rows:
                db.session.delete(row)
            db.session.commit()

    def test_create_dashboard_via_api_links_charts_from_positions(self):
        """Regression for #32966: creating a dashboard through the REST API with a
        ``position_json`` / ``json_metadata`` that references a chart should link
        that chart to the dashboard (populate ``dashboard.slices``), exactly as
        saving the dashboard through the UI does.

        The create command stores ``position_json`` verbatim but never calls
        ``DashboardDAO.set_dash_metadata`` (the update command does), so the
        dashboard-to-slice relationship is left empty and the chart renders
        "There is no chart definition associated with this component" until the
        dashboard is edited and re-saved in the UI.

        CI green => the create path now links the referenced charts and merging
        closes #32966. CI red => the bug is still live; the fix belongs in
        ``superset/commands/dashboard/create.py`` (mirror the
        ``set_dash_metadata`` call from ``update.py``).
        """
        admin = self.get_user("admin")
        self.login(ADMIN_USERNAME)
        chart = self.insert_chart("issue_32966_chart", [admin.id], 1, params="{}")
        chart_component_id = "CHART-issue32966"
        positions = {
            "DASHBOARD_VERSION_KEY": "v2",
            "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
            "GRID_ID": {
                "type": "GRID",
                "id": "GRID_ID",
                "children": ["ROW-issue32966"],
                "parents": ["ROOT_ID"],
            },
            "ROW-issue32966": {
                "type": "ROW",
                "id": "ROW-issue32966",
                "children": [chart_component_id],
                "meta": {"background": "BACKGROUND_TRANSPARENT"},
                "parents": ["ROOT_ID", "GRID_ID"],
            },
            chart_component_id: {
                "type": "CHART",
                "id": chart_component_id,
                "children": [],
                "meta": {
                    "chartId": chart.id,
                    "sliceName": chart.slice_name,
                    "width": 4,
                    "height": 50,
                },
                "parents": ["ROOT_ID", "GRID_ID", "ROW-issue32966"],
            },
        }
        admin_subject = (
            db.session.query(Subject)
            .filter_by(user_id=admin.id, type=SubjectType.USER)
            .first()
        )
        dashboard_data = {
            "dashboard_title": "issue 32966 dashboard",
            "slug": "issue-32966",
            "editors": [admin_subject.id],
            "position_json": json.dumps(positions),
            "json_metadata": json.dumps({"positions": positions}),
            "published": True,
        }
        dashboard = None
        try:
            uri = "api/v1/dashboard/"
            rv = self.post_assert_metric(uri, dashboard_data, "post")
            assert rv.status_code == 201
            data = json.loads(rv.data.decode("utf-8"))
            dashboard = db.session.query(Dashboard).get(data.get("id"))
            slice_ids = [slc.id for slc in dashboard.slices]
            assert chart.id in slice_ids, (
                "Chart referenced in position_json was not linked to the "
                f"dashboard (dashboard.slices={slice_ids}); see issue #32966."
            )
        finally:
            if dashboard is not None:
                db.session.delete(dashboard)
            db.session.delete(chart)
            db.session.commit()

    def test_create_simple_dashboard(self):
        """
        Dashboard API: Test create simple dashboard
        """
        dashboard_data = {"dashboard_title": "title1"}
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/"
        rv = self.client.post(uri, json=dashboard_data)
        assert rv.status_code == 201
        data = json.loads(rv.data.decode("utf-8"))
        model = db.session.query(Dashboard).get(data.get("id"))
        db.session.delete(model)
        db.session.commit()

    def test_create_dashboard_empty(self):
        """
        Dashboard API: Test create empty
        """
        dashboard_data = {}
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/"
        rv = self.client.post(uri, json=dashboard_data)
        assert rv.status_code == 201
        data = json.loads(rv.data.decode("utf-8"))
        model = db.session.query(Dashboard).get(data.get("id"))
        db.session.delete(model)
        db.session.commit()

        dashboard_data = {"dashboard_title": ""}
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/"
        rv = self.client.post(uri, json=dashboard_data)
        assert rv.status_code == 201
        data = json.loads(rv.data.decode("utf-8"))
        model = db.session.query(Dashboard).get(data.get("id"))
        db.session.delete(model)
        db.session.commit()

    def test_create_dashboard_validate_title(self):
        """
        Dashboard API: Test create dashboard validate title
        """
        dashboard_data = {"dashboard_title": "a" * 600}
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/"
        rv = self.post_assert_metric(uri, dashboard_data, "post")
        assert rv.status_code == 400
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {
            "message": {"dashboard_title": ["Length must be between 0 and 500."]}
        }
        assert response == expected_response

    def test_create_dashboard_validate_slug(self):
        """
        Dashboard API: Test create validate slug
        """
        admin_id = self.get_user("admin").id
        dashboard = self.insert_dashboard("title1", "slug1", [admin_id])
        self.login(ADMIN_USERNAME)

        # Check for slug uniqueness
        dashboard_data = {"dashboard_title": "title2", "slug": "slug1"}
        uri = "api/v1/dashboard/"
        rv = self.client.post(uri, json=dashboard_data)
        assert rv.status_code == 422
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": {"slug": ["Must be unique"]}}
        assert response == expected_response

        # Check for slug max size
        dashboard_data = {"dashboard_title": "title2", "slug": "a" * 256}
        uri = "api/v1/dashboard/"
        rv = self.client.post(uri, json=dashboard_data)
        assert rv.status_code == 400
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": {"slug": ["Length must be between 1 and 255."]}}
        assert response == expected_response

        db.session.delete(dashboard)
        db.session.commit()

    def test_create_dashboard_validate_editors(self):
        """
        Dashboard API: Test create validate editors
        """
        dashboard_data = {"dashboard_title": "title1", "editors": [1000]}
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/"
        rv = self.client.post(uri, json=dashboard_data)
        assert rv.status_code == 422
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": {"editors": ["Subjects are invalid"]}}
        assert response == expected_response

    def test_create_dashboard_roles_not_accepted(self):
        """
        Dashboard API: Test create rejects roles (replaced by viewers)
        """
        dashboard_data = {"dashboard_title": "title1", "roles": [1000]}
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/"
        rv = self.client.post(uri, json=dashboard_data)
        # roles is no longer a valid field; reject as bad request
        assert rv.status_code == 400

    def test_create_dashboard_validate_json(self):
        """
        Dashboard API: Test create validate json
        """
        dashboard_data = {"dashboard_title": "title1", "position_json": '{"A:"a"}'}
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/"
        rv = self.client.post(uri, json=dashboard_data)
        assert rv.status_code == 400

        dashboard_data = {"dashboard_title": "title1", "json_metadata": '{"A:"a"}'}
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/"
        rv = self.client.post(uri, json=dashboard_data)
        assert rv.status_code == 400

        dashboard_data = {
            "dashboard_title": "title1",
            "json_metadata": '{"refresh_frequency": "A"}',
        }
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/"
        rv = self.client.post(uri, json=dashboard_data)
        assert rv.status_code == 400

    def test_update_dashboard(self):
        """
        Dashboard API: Test update
        """
        admin = self.get_user("admin")
        dashboard_id = self.insert_dashboard("title1", "slug1", [admin.id]).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}"
        rv = self.put_assert_metric(uri, self.dashboard_data, "put")
        assert rv.status_code == 200
        log = self.get_latest_log("DashboardRestApi.put")
        assert log.dashboard_id == dashboard_id
        model = db.session.query(Dashboard).get(dashboard_id)
        assert model.dashboard_title == self.dashboard_data["dashboard_title"]
        assert model.slug == self.dashboard_data["slug"]
        assert model.position_json == self.dashboard_data["position_json"]
        assert model.css == self.dashboard_data["css"]
        # Compare parsed JSON rather than raw strings: ``set_dash_metadata``
        # merges against the dashboard's previously stored metadata, so key
        # insertion order (and therefore serialized key order) is an
        # implementation detail, not part of the contract being tested.
        assert json.loads(model.json_metadata) == json.loads(
            self.dashboard_data["json_metadata"]
        )
        assert model.published == self.dashboard_data["published"]
        admin_subject = (
            db.session.query(Subject)
            .filter_by(user_id=admin.id, type=SubjectType.USER)
            .first()
        )
        assert model.editors == [admin_subject]

        db.session.delete(model)
        db.session.commit()

    @staticmethod
    def _expunge_dashboards_and_charts() -> None:
        """Drop dashboards and charts from the session so the next request
        loads them through a query, as a fresh request would."""
        for obj in list(db.session):
            if isinstance(obj, (Dashboard, Slice)):
                db.session.expunge(obj)

    def test_update_dashboard_keeps_archived_chart_slot(self) -> None:
        """PUT: saving back the layout of a dashboard that holds an archived
        chart succeeds, and the chart keeps its slot and its membership, so
        recovering it puts it back in place."""
        from superset.connectors.sqla.models import SqlaTable
        from superset.models.helpers import skip_visibility_filter

        admin: User = self.get_user("admin")
        dataset_id: int = db.session.query(SqlaTable.id).first()[0]
        live: Slice = self.insert_chart("archived-slot-live", [admin.id], dataset_id)
        archived: Slice = self.insert_chart(
            "archived-slot-archived", [admin.id], dataset_id
        )
        live_id: int = live.id
        archived_id: int = archived.id
        archived_uuid: str = str(archived.uuid)
        positions: dict[str, Any] = {
            "DASHBOARD_VERSION_KEY": "v2",
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {
                "id": "GRID_ID",
                "type": "GRID",
                "children": ["CHART-live", "CHART-archived"],
                "parents": ["ROOT_ID"],
            },
        }
        for slot, chart_id in (
            ("CHART-live", live_id),
            ("CHART-archived", archived_id),
        ):
            positions[slot] = {
                "id": slot,
                "type": "CHART",
                "children": [],
                "parents": ["ROOT_ID", "GRID_ID"],
                "meta": {"chartId": chart_id, "width": 4, "height": 50},
            }
        dashboard: Dashboard = self.insert_dashboard(
            "archived-slot",
            None,
            [admin.id],
            slices=[live, archived],
            position_json=json.dumps(positions),
        )
        dashboard_id: int = dashboard.id
        self.login(ADMIN_USERNAME)
        rv: TestResponse = self.client.delete(f"api/v1/chart/{archived_id}")
        assert rv.status_code == 200, rv.data
        try:
            # Load the dashboard and its chart list fresh, as a real request
            # does: through a query that hides archived charts, not from the
            # identity map this test populated.
            self._expunge_dashboards_and_charts()
            rv = self.client.get(f"api/v1/dashboard/{dashboard_id}")
            assert rv.status_code == 200, rv.data
            self._expunge_dashboards_and_charts()
            rv = self.client.put(
                f"api/v1/dashboard/{dashboard_id}",
                json={"json_metadata": json.dumps({"positions": positions})},
            )
            assert rv.status_code == 200, rv.data

            self._expunge_dashboards_and_charts()
            model: Dashboard = db.session.get(Dashboard, dashboard_id)
            stored: dict[str, Any] = json.loads(model.position_json)
            assert stored["CHART-archived"]["type"] == "CHART"
            assert stored["CHART-archived"]["meta"]["chartId"] == archived_id
            member_ids: set[int] = {
                row[0]
                for row in db.session.query(dashboard_slices.c.slice_id).filter(
                    dashboard_slices.c.dashboard_id == dashboard_id
                )
            }
            assert member_ids == {live_id, archived_id}

            rv = self.client.post(f"api/v1/chart/{archived_uuid}/restore")
            assert rv.status_code == 200, rv.data
            self._expunge_dashboards_and_charts()
            model = db.session.get(Dashboard, dashboard_id)
            assert {s.id for s in model.slices} == {live_id, archived_id}
        finally:
            db.session.rollback()
            self.client.post(f"api/v1/chart/{archived_uuid}/restore")
            self._expunge_dashboards_and_charts()
            with skip_visibility_filter(db.session, Slice):
                db.session.delete(db.session.get(Dashboard, dashboard_id))
                for chart_id in (live_id, archived_id):
                    db.session.delete(db.session.get(Slice, chart_id))
            db.session.commit()

    def test_update_dashboard_reconciles_dangling_position_json(self) -> None:
        """PUT: a raw ``position_json`` layout node referencing a chart absent
        from every Slice row is persisted as a markdown placeholder.

        Pins that ``UpdateDashboardCommand.run`` actually invokes
        ``reconcile_position_json`` on the raw-``position_json`` path — the DAO
        unit tests exercise the helper directly, so they would stay green if a
        refactor dropped the ``run()`` call; only an end-to-end PUT proves the
        wiring. No ``json_metadata`` is sent, so ``set_dash_metadata`` does not
        run and this exercises the raw path in isolation.
        """
        admin: User = self.get_user("admin")
        dashboard_id: int = self.insert_dashboard(
            "dangle-recon", "dangle-recon", [admin.id]
        ).id
        self.login(ADMIN_USERNAME)
        absent_chart_id: int = 999_999_999  # resolves to no Slice row
        positions: dict[str, Any] = {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["CHART-gone"]},
            "CHART-gone": {
                "id": "CHART-gone",
                "type": "CHART",
                "children": [],
                "meta": {"chartId": absent_chart_id, "width": 4, "height": 50},
            },
        }
        uri: str = f"api/v1/dashboard/{dashboard_id}"
        rv: TestResponse = self.put_assert_metric(
            uri, {"position_json": json.dumps(positions)}, "put"
        )
        assert rv.status_code == 200, rv.data

        model: Dashboard | None = db.session.query(Dashboard).get(dashboard_id)
        assert model is not None
        stored: dict[str, Any] = json.loads(model.position_json)
        node: dict[str, Any] = stored["CHART-gone"]
        # The dangling CHART node is now a markdown placeholder, node id,
        # children, and geometry preserved, chart reference dropped.
        assert node["type"] == "MARKDOWN", node
        assert node["id"] == "CHART-gone"
        assert node["children"] == []
        assert node["meta"]["code"] == "This chart no longer exists."
        assert node["meta"]["width"] == 4
        assert node["meta"]["height"] == 50
        assert "chartId" not in node["meta"]
        # The slot id is unchanged, so its parent's children stay valid.
        assert stored["ROOT_ID"]["children"] == ["CHART-gone"]

        db.session.delete(model)
        db.session.commit()

    def test_update_dashboard_repairs_stored_empty_chart_slots(self) -> None:
        """Editor saves accept legacy copies with null or missing chart IDs."""
        from superset.connectors.sqla.models import SqlaTable

        admin: User = self.get_user("admin")
        dataset_id: int = db.session.query(SqlaTable.id).first()[0]
        self.login(ADMIN_USERNAME)
        missing_id: bool
        payload_field: str
        for missing_id in (False, True):
            for payload_field in ("json_metadata", "position_json"):
                dashboard: Dashboard = self.insert_dashboard(
                    "legacy-empty-slot", None, [admin.id]
                )
                chart: Slice = self.insert_chart(
                    "legacy-empty-slot-member", [admin.id], dataset_id
                )
                empty_meta: dict[str, object] = {"width": 4, "height": 50}
                if not missing_id:
                    empty_meta["chartId"] = None
                empty_node: dict[str, object] = {
                    "id": "CHART-empty",
                    "type": "CHART",
                    "children": [],
                    "parents": ["ROOT_ID", "GRID_ID", "ROW-a"],
                    "meta": empty_meta,
                }
                positions: dict[str, object] = {
                    "DASHBOARD_VERSION_KEY": "v2",
                    "ROOT_ID": {
                        "id": "ROOT_ID",
                        "type": "ROOT",
                        "children": ["GRID_ID"],
                    },
                    "GRID_ID": {
                        "id": "GRID_ID",
                        "type": "GRID",
                        "children": ["ROW-a"],
                        "parents": ["ROOT_ID"],
                    },
                    "ROW-a": {
                        "id": "ROW-a",
                        "type": "ROW",
                        "children": ["CHART-ok", "CHART-empty"],
                        "parents": ["ROOT_ID", "GRID_ID"],
                        "meta": {},
                    },
                    "CHART-ok": {
                        "id": "CHART-ok",
                        "type": "CHART",
                        "children": [],
                        "parents": ["ROOT_ID", "GRID_ID", "ROW-a"],
                        "meta": {"chartId": chart.id, "width": 4, "height": 50},
                    },
                    "CHART-empty": empty_node,
                }
                dashboard.slices = [chart]
                dashboard.position_json = json.dumps(positions)
                db.session.commit()
                dashboard_id: int = dashboard.id
                chart_id: int = chart.id
                db.session.expire_all()
                stored_before: Dashboard = db.session.query(Dashboard).get(dashboard_id)
                assert (
                    json.loads(stored_before.position_json)["CHART-empty"] == empty_node
                )
                payload: dict[str, str] = {
                    payload_field: json.dumps(
                        {"positions": positions}
                        if payload_field == "json_metadata"
                        else positions
                    )
                }
                try:
                    response: TestResponse = self.put_assert_metric(
                        f"api/v1/dashboard/{dashboard_id}", payload, "put"
                    )
                    assert response.status_code == 200, response.data
                    db.session.expire_all()
                    saved: Dashboard = db.session.query(Dashboard).get(dashboard_id)
                    layout: dict[str, object] = json.loads(saved.position_json)
                    assert layout["CHART-empty"] == {
                        **empty_node,
                        "type": "MARKDOWN",
                        "meta": {
                            "width": 4,
                            "height": 50,
                            "code": "This chart no longer exists.",
                        },
                    }
                    assert layout["ROW-a"] == positions["ROW-a"]
                    assert {member.id for member in saved.slices} == {chart_id}
                finally:
                    db.session.rollback()
                    db.session.delete(db.session.query(Dashboard).get(dashboard_id))
                    db.session.delete(db.session.query(Slice).get(chart_id))
                    db.session.commit()

    def test_update_dashboard_json_metadata_positions_supersede_raw_position_json(
        self,
    ) -> None:
        """PUT sending BOTH a raw ``position_json`` and ``json_metadata`` with
        ``positions``: the metadata positions win (``set_dash_metadata``
        reconciles and writes them), and the raw-field reconcile is skipped as
        dead work rather than run and discarded (fitzee review on #44028). Pins
        both the documented precedence and the skip.
        """
        admin: User = self.get_user("admin")
        dashboard_id: int = self.insert_dashboard(
            "precedence-recon", "precedence-recon", [admin.id]
        ).id
        self.login(ADMIN_USERNAME)
        absent_chart_id: int = 999_999_998  # resolves to no Slice row
        raw_positions: dict[str, Any] = {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["CHART-raw"]},
            "HEADER_ID": {"type": "HEADER", "meta": {"text": "Chart 🚀"}},
            "CHART-raw": {
                "id": "CHART-raw",
                "type": "CHART",
                "children": [],
                "meta": {"chartId": absent_chart_id, "width": 4, "height": 50},
            },
        }
        metadata_positions: dict[str, Any] = {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["CHART-meta"]},
            "CHART-meta": {
                "id": "CHART-meta",
                "type": "CHART",
                "children": [],
                "meta": {"chartId": absent_chart_id, "width": 4, "height": 50},
            },
        }
        uri: str = f"api/v1/dashboard/{dashboard_id}"
        raw_reconcile: MagicMock
        update: MagicMock
        with (
            patch(
                "superset.commands.dashboard.update.reconcile_position_json",
                wraps=reconcile_position_json,
            ) as raw_reconcile,
            patch.object(DashboardDAO, "update", wraps=DashboardDAO.update) as update,
        ):
            rv: TestResponse = self.put_assert_metric(
                uri,
                {
                    "position_json": json.dumps(raw_positions, ensure_ascii=False),
                    "json_metadata": json.dumps({"positions": metadata_positions}),
                },
                "put",
            )
        assert rv.status_code == 200, rv.data
        # The raw-field reconcile did not run: metadata positions supersede it.
        raw_reconcile.assert_not_called()
        # The superseded raw layout is flushed before metadata replaces it.
        # Its serialized value must still be safe for narrow MySQL charsets.
        flushed_positions: str = update.call_args.args[1]["position_json"]
        assert flushed_positions.isascii()
        assert json.loads(flushed_positions) == raw_positions

        model: Dashboard | None = db.session.query(Dashboard).get(dashboard_id)
        assert model is not None
        stored: dict[str, Any] = json.loads(model.position_json)
        # The stored layout is the METADATA one (reconciled by set_dash_metadata),
        # not the raw field.
        assert "CHART-meta" in stored, stored
        assert "CHART-raw" not in stored, stored
        assert stored["CHART-meta"]["type"] == "MARKDOWN"

        db.session.delete(model)
        db.session.commit()

    def test_update_dashboard_null_metadata_positions_reconciles_raw_field(
        self,
    ) -> None:
        """PUT with ``json_metadata.positions: null`` alongside a raw
        ``position_json``: ``set_dash_metadata`` skips a null ``positions``
        entirely, so the precedence skip must NOT fire — the raw field is the
        one being written and must be reconciled (codeant on #44028: a
        presence-only test skipped it and persisted the dangling layout).
        """
        admin: User = self.get_user("admin")
        dashboard_id: int = self.insert_dashboard(
            "null-positions-recon", "null-positions-recon", [admin.id]
        ).id
        self.login(ADMIN_USERNAME)
        absent_chart_id: int = 999_999_997
        raw_positions: dict[str, Any] = {
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["CHART-raw"]},
            "CHART-raw": {
                "id": "CHART-raw",
                "type": "CHART",
                "children": [],
                "meta": {"chartId": absent_chart_id, "width": 4, "height": 50},
            },
        }
        uri: str = f"api/v1/dashboard/{dashboard_id}"
        rv: TestResponse = self.put_assert_metric(
            uri,
            {
                "position_json": json.dumps(raw_positions),
                "json_metadata": json.dumps({"positions": None}),
            },
            "put",
        )
        assert rv.status_code == 200, rv.data

        model: Dashboard | None = db.session.query(Dashboard).get(dashboard_id)
        assert model is not None
        stored: dict[str, Any] = json.loads(model.position_json)
        assert stored["CHART-raw"]["type"] == "MARKDOWN", stored

        db.session.delete(model)
        db.session.commit()

    def test_update_dashboard_rejects_a_malformed_chart_node_without_detaching(
        self,
    ) -> None:
        """PUT whose ``json_metadata.positions`` carries a CHART node with no
        usable ``chartId`` is refused with a 422 naming the slot, and the
        dashboard's existing memberships are untouched — the wholesale
        membership rebuild must not silently detach a chart because its node
        was malformed (codeant on #44028).
        """
        admin: User = self.get_user("admin")
        dashboard: Dashboard = self.insert_dashboard(
            "malformed-node", "malformed-node", [admin.id]
        )
        from superset.connectors.sqla.models import SqlaTable

        dataset_id: int = (
            db.session.query(SqlaTable.id).order_by(SqlaTable.id).first()[0]
        )
        chart: Slice = self.insert_chart(
            "malformed-node-member", [admin.id], dataset_id
        )
        dashboard.slices = [chart]
        db.session.commit()
        dashboard_id: int = dashboard.id
        chart_id: int = chart.id
        self.login(ADMIN_USERNAME)
        positions: dict[str, Any] = {
            "ROOT_ID": {
                "id": "ROOT_ID",
                "type": "ROOT",
                "children": ["CHART-ok", "CHART-bad"],
            },
            "CHART-ok": {
                "id": "CHART-ok",
                "type": "CHART",
                "children": [],
                "meta": {"chartId": chart_id, "width": 4, "height": 50},
            },
            "CHART-bad": {
                "id": "CHART-bad",
                "type": "CHART",
                "children": [],
                "meta": {"chartId": [1], "width": 4, "height": 50},
            },
        }
        uri: str = f"api/v1/dashboard/{dashboard_id}"
        rv: TestResponse = self.put_assert_metric(
            uri, {"json_metadata": json.dumps({"positions": positions})}, "put"
        )
        assert rv.status_code == 422, rv.data
        assert b"CHART-bad" in rv.data

        db.session.expire_all()
        model: Dashboard | None = db.session.query(Dashboard).get(dashboard_id)
        assert model is not None
        assert {s.id for s in model.slices} == {chart_id}

        db.session.delete(model)
        db.session.delete(db.session.query(Slice).get(chart_id))
        db.session.commit()

    def test_update_dashboard_position_json_non_object_is_rejected(self) -> None:
        """A raw ``position_json`` that is valid JSON but not an object
        (``"[]"``, ``"null"``, a scalar) is rejected with a 400 and the stored
        layout is left as it was."""
        admin: User = self.get_user("admin")
        self.login(ADMIN_USERNAME)
        original_position: str = json.dumps({"ROOT_ID": {"type": "ROOT"}})
        payload: str
        for payload in ("[]", "null", "5", '"just a string"'):
            dashboard_id: int = self.insert_dashboard(
                f"nonobj-{payload!r}", None, [admin.id], position_json=original_position
            ).id
            rv: TestResponse = self.put_assert_metric(
                f"api/v1/dashboard/{dashboard_id}",
                {"position_json": payload},
                "put",
            )
            assert rv.status_code == 400, (payload, rv.data)
            assert "position_json" in json.loads(rv.data)["message"]
            model: Dashboard | None = db.session.query(Dashboard).get(dashboard_id)
            assert model is not None
            assert model.position_json == original_position
            db.session.delete(model)
            db.session.commit()

    def test_update_dashboard_stored_non_object_position_json_is_tolerated(
        self,
    ) -> None:
        """A dashboard already stored with a non-object ``position_json``
        (older rows, imports) can still be updated without a 500: the
        reconcile guard and the tab-diff guard both tolerate a non-dict
        layout. Exercises the whole command, where tab-diff processing runs
        before reconciliation."""
        admin: User = self.get_user("admin")
        self.login(ADMIN_USERNAME)
        stored: str
        for stored in ("[]", "null", "5", '"just a string"'):
            dashboard_id: int = self.insert_dashboard(
                f"nonobj-{stored!r}", None, [admin.id], position_json=stored
            ).id
            rv: TestResponse = self.put_assert_metric(
                f"api/v1/dashboard/{dashboard_id}",
                {"dashboard_title": f"renamed-{stored!r}"},
                "put",
            )
            assert rv.status_code == 200, (stored, rv.data)
            model: Dashboard | None = db.session.query(Dashboard).get(dashboard_id)
            assert model is not None
            assert model.position_json == stored
            db.session.delete(model)
            db.session.commit()

    def test_update_dashboard_preserves_unsent_json_metadata_fields(self):
        """
        Dashboard API: a PUT whose ``json_metadata`` omits a field must not
        reset that field to its default. ``UpdateDashboardCommand`` routes
        the incoming ``json_metadata`` through ``DashboardDAO.update``'s
        generic attribute assignment before calling
        ``DashboardDAO.set_dash_metadata`` -- if that assignment overwrites
        ``dashboard.json_metadata`` first, the merge in
        ``set_dash_metadata`` (which reads ``dashboard.params_dict``) has
        nothing but the new, partial payload to merge against, silently
        collapsing the merge into a no-op (see #42142).
        """
        admin = self.get_user("admin")
        dashboard_id = self.insert_dashboard(
            "title1",
            "slug1",
            [admin.id],
            json_metadata=json.dumps(
                {"refresh_frequency": 60, "cross_filters_enabled": False}
            ),
        ).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}"
        rv = self.put_assert_metric(
            uri,
            {"json_metadata": json.dumps({"color_scheme": "d3Category10"})},
            "put",
        )
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        saved_metadata = json.loads(model.json_metadata)
        assert saved_metadata["refresh_frequency"] == 60
        assert saved_metadata["cross_filters_enabled"] is False
        assert saved_metadata["color_scheme"] == "d3Category10"

        db.session.delete(model)
        db.session.commit()

    def test_update_dashboard_persists_metadata_fields_without_dedicated_handling(
        self,
    ):
        """
        Dashboard API: ``set_dash_metadata`` only gives dedicated handling to a
        fixed subset of ``json_metadata`` keys (positions, filter_scopes,
        refresh_frequency, etc). A field edited via the Advanced JSON editor
        that isn't in that subset -- e.g. ``show_chart_timestamps``,
        ``stagger_refresh``, ``timed_refresh_immune_slices`` -- must still be
        persisted rather than silently dropped on save (see #42142).
        """
        admin = self.get_user("admin")
        dashboard_id = self.insert_dashboard(
            "title1",
            "slug1",
            [admin.id],
            json_metadata=json.dumps({"refresh_frequency": 60}),
        ).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}"
        rv = self.put_assert_metric(
            uri,
            {
                "json_metadata": json.dumps(
                    {
                        "refresh_frequency": 60,
                        "show_chart_timestamps": True,
                        "stagger_refresh": True,
                        "stagger_time": 500,
                        "timed_refresh_immune_slices": [1, 2],
                        "async_mode": "force_off",
                    }
                )
            },
            "put",
        )
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        saved_metadata = json.loads(model.json_metadata)
        assert saved_metadata["show_chart_timestamps"] is True
        assert saved_metadata["stagger_refresh"] is True
        assert saved_metadata["stagger_time"] == 500
        assert saved_metadata["timed_refresh_immune_slices"] == [1, 2]
        assert saved_metadata["async_mode"] == "force_off"

        db.session.delete(model)
        db.session.commit()

    def test_add_dashboard_filters(self):
        """
        Dashboard API: Test that a filter was added
        """
        admin = self.get_user("admin")
        dashboard_id = self.insert_dashboard("title1", "slug1", [admin.id]).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}/filters"
        rv = self.put_assert_metric(uri, self.dashboard_put_filters_data, "put_filters")
        assert rv.status_code == 200
        log = self.get_latest_log("DashboardRestApi.put_filters")
        assert log.dashboard_id == dashboard_id
        model = db.session.query(Dashboard).get(dashboard_id)
        json_metadata = model.json_metadata
        native_filter_config = json.loads(json_metadata)["native_filter_configuration"]

        assert native_filter_config[0]["name"] == "Filter 1"
        db.session.delete(model)
        db.session.commit()

    def test_modify_dashboard_filters_values(self):
        """
        Dashboard API: Test that a filter was added
        """
        admin = self.get_user("admin")
        json_metadata = {
            "native_filter_configuration": [
                {
                    "id": "native_filter_1",
                    "name": "Filter X",
                    "filterType": "filter_select",
                    "cascadeParentIds": [],
                }
            ]
        }
        dashboard_id = self.insert_dashboard(
            "title1",
            "slug1",
            [admin.id],
            json_metadata=json.dumps(json_metadata),
        ).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}/filters"
        rv = self.put_assert_metric(uri, self.dashboard_put_filters_data, "put_filters")

        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        json_metadata = model.json_metadata
        native_filter_config = json.loads(json_metadata)["native_filter_configuration"]

        assert native_filter_config[0]["name"] == "Filter 1"

        db.session.delete(model)
        db.session.commit()

    def test_modfify_dashboard_filters_order(self):
        """
        Dashboard API: Test filters reordered
        """
        admin = self.get_user("admin")
        json_metadata = {
            "native_filter_configuration": [
                {
                    "id": "native_filter_1",
                    "name": "Filter 1",
                    "filterType": "filter_select",
                    "cascadeParentIds": [],
                },
                {
                    "id": "native_filter_2",
                    "name": "Filter 2",
                    "filterType": "filter_select",
                    "cascadeParentIds": [],
                },
            ]
        }
        dashboard_id = self.insert_dashboard(
            "title1",
            "slug1",
            [admin.id],
            json_metadata=json.dumps(json_metadata),
        ).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}/filters"
        put_data = {
            **self.dashboard_put_filters_data,
            "reordered": ["native_filter_2", "native_filter_1"],
        }
        rv = self.put_assert_metric(uri, put_data, "put_filters")
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        json_metadata = model.json_metadata
        native_filter_config = json.loads(json_metadata)["native_filter_configuration"]

        assert native_filter_config[0]["name"] == "Filter 2"

        db.session.delete(model)
        db.session.commit()

    def test_dashboard_filters_deleted(self):
        """
        Dashboard API: Test filters deleted
        """
        admin = self.get_user("admin")
        json_metadata = {
            "native_filter_configuration": [
                {
                    "id": "native_filter_1",
                    "name": "Filter 1",
                    "filterType": "filter_select",
                    "cascadeParentIds": [],
                },
                {
                    "id": "native_filter_2",
                    "name": "Filter 2",
                    "filterType": "filter_select",
                    "cascadeParentIds": [],
                },
            ]
        }
        dashboard_id = self.insert_dashboard(
            "title1",
            "slug1",
            [admin.id],
            json_metadata=json.dumps(json_metadata),
        ).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}/filters"
        put_data = {
            **self.dashboard_put_filters_data,
            "deleted": ["native_filter_1"],
        }
        rv = self.put_assert_metric(uri, put_data, "put_filters")
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        json_metadata = model.json_metadata
        native_filter_config = json.loads(json_metadata)["native_filter_configuration"]

        assert native_filter_config[0]["name"] == "Filter 2"

        db.session.delete(model)
        db.session.commit()

    def test_modify_dashboard_filters_invalid_data(self):
        """
        Dashboard API: Test modify filters with invalid data
        """
        admin = self.get_user("admin")
        dashboard_id = self.insert_dashboard("title1", "slug1", [admin.id]).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}/filters"
        put_data = {"invalid_key": "invalid_value"}
        rv = self.put_assert_metric(uri, put_data, "put_filters")
        assert rv.status_code == 400

        model = db.session.query(Dashboard).get(dashboard_id)
        db.session.delete(model)
        db.session.commit()

    def test_add_dashboard_chart_customizations(self):
        """
        Dashboard API: Test that chart customizations were added
        """
        admin = self.get_user("admin")
        dashboard_id = self.insert_dashboard("title1", "slug1", [admin.id]).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}/chart_customizations"
        put_data = {
            "modified": [
                {
                    "id": "chart_customization_1",
                    "name": "Custom 1",
                    "config": {"key": "value1"},
                },
                {
                    "id": "chart_customization_2",
                    "name": "Custom 2",
                    "config": {"key": "value2"},
                },
            ],
            "deleted": [],
            "reordered": [],
        }
        rv = self.put_assert_metric(uri, put_data, "put_chart_customizations")
        assert rv.status_code == 200
        log = self.get_latest_log("DashboardRestApi.put_chart_customizations")
        assert log.dashboard_id == dashboard_id
        model = db.session.query(Dashboard).get(dashboard_id)
        json_metadata = model.json_metadata
        chart_customization_config = json.loads(json_metadata)[
            "chart_customization_config"
        ]

        assert len(chart_customization_config) == 2
        assert chart_customization_config[0]["name"] == "Custom 1"
        assert chart_customization_config[1]["name"] == "Custom 2"

        db.session.delete(model)
        db.session.commit()

    def test_modify_dashboard_chart_customizations(self):
        """
        Dashboard API: Test that chart customizations were modified
        """
        admin = self.get_user("admin")
        json_metadata = {
            "chart_customization_config": [
                {
                    "id": "chart_customization_1",
                    "name": "Custom X",
                    "config": {"key": "valueX"},
                }
            ]
        }
        dashboard_id = self.insert_dashboard(
            "title1",
            "slug1",
            [admin.id],
            json_metadata=json.dumps(json_metadata),
        ).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}/chart_customizations"
        put_data = {
            "modified": [
                {
                    "id": "chart_customization_1",
                    "name": "Modified Custom 1",
                    "config": {"key": "modified_value1"},
                },
                {
                    "id": "chart_customization_2",
                    "name": "Custom 2",
                    "config": {"key": "value2"},
                },
            ],
            "deleted": [],
            "reordered": [],
        }
        rv = self.put_assert_metric(uri, put_data, "put_chart_customizations")

        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        json_metadata = model.json_metadata
        chart_customization_config = json.loads(json_metadata)[
            "chart_customization_config"
        ]

        assert len(chart_customization_config) == 2
        assert chart_customization_config[0]["name"] == "Modified Custom 1"
        assert chart_customization_config[1]["name"] == "Custom 2"

        db.session.delete(model)
        db.session.commit()

    def test_reorder_dashboard_chart_customizations(self):
        """
        Dashboard API: Test chart customizations reordered
        """
        admin = self.get_user("admin")
        json_metadata = {
            "chart_customization_config": [
                {
                    "id": "chart_customization_1",
                    "name": "Custom 1",
                    "config": {"key": "value1"},
                },
                {
                    "id": "chart_customization_2",
                    "name": "Custom 2",
                    "config": {"key": "value2"},
                },
            ]
        }
        dashboard_id = self.insert_dashboard(
            "title1",
            "slug1",
            [admin.id],
            json_metadata=json.dumps(json_metadata),
        ).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}/chart_customizations"
        put_data = {
            "modified": [],
            "deleted": [],
            "reordered": ["chart_customization_2", "chart_customization_1"],
        }
        rv = self.put_assert_metric(uri, put_data, "put_chart_customizations")
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        json_metadata = model.json_metadata
        chart_customization_config = json.loads(json_metadata)[
            "chart_customization_config"
        ]

        assert len(chart_customization_config) == 2
        assert chart_customization_config[0]["id"] == "chart_customization_2"
        assert chart_customization_config[1]["id"] == "chart_customization_1"

        db.session.delete(model)
        db.session.commit()

    def test_delete_dashboard_chart_customizations(self):
        """
        Dashboard API: Test chart customizations deleted
        """
        admin = self.get_user("admin")
        json_metadata = {
            "chart_customization_config": [
                {
                    "id": "chart_customization_1",
                    "name": "Custom 1",
                    "config": {"key": "value1"},
                },
                {
                    "id": "chart_customization_2",
                    "name": "Custom 2",
                    "config": {"key": "value2"},
                },
            ]
        }
        dashboard_id = self.insert_dashboard(
            "title1",
            "slug1",
            [admin.id],
            json_metadata=json.dumps(json_metadata),
        ).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}/chart_customizations"
        put_data = {
            "modified": [],
            "deleted": ["chart_customization_1"],
            "reordered": [],
        }
        rv = self.put_assert_metric(uri, put_data, "put_chart_customizations")
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        json_metadata = model.json_metadata
        chart_customization_config = json.loads(json_metadata)[
            "chart_customization_config"
        ]

        assert len(chart_customization_config) == 1
        assert chart_customization_config[0]["id"] == "chart_customization_2"

        db.session.delete(model)
        db.session.commit()

    def test_complex_dashboard_chart_customizations_update(self):
        """
        Dashboard API: Test complex chart customizations operation
        (modify, add, delete, reorder)
        """
        admin = self.get_user("admin")
        json_metadata = {
            "chart_customization_config": [
                {
                    "id": "chart_customization_1",
                    "name": "Custom 1",
                    "config": {"key": "value1"},
                },
                {
                    "id": "chart_customization_2",
                    "name": "Custom 2",
                    "config": {"key": "value2"},
                },
                {
                    "id": "chart_customization_3",
                    "name": "Custom 3",
                    "config": {"key": "value3"},
                },
            ]
        }
        dashboard_id = self.insert_dashboard(
            "title1",
            "slug1",
            [admin.id],
            json_metadata=json.dumps(json_metadata),
        ).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}/chart_customizations"
        put_data = {
            "modified": [
                {
                    "id": "chart_customization_1",
                    "name": "Modified Custom 1",
                    "config": {"key": "modified_value1"},
                },
                {
                    "id": "chart_customization_4",
                    "name": "Custom 4",
                    "config": {"key": "value4"},
                },
            ],
            "deleted": ["chart_customization_2"],
            "reordered": [
                "chart_customization_4",
                "chart_customization_3",
                "chart_customization_1",
            ],
        }
        rv = self.put_assert_metric(uri, put_data, "put_chart_customizations")
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        json_metadata = model.json_metadata
        chart_customization_config = json.loads(json_metadata)[
            "chart_customization_config"
        ]

        assert len(chart_customization_config) == 3
        assert chart_customization_config[0]["id"] == "chart_customization_4"
        assert chart_customization_config[1]["id"] == "chart_customization_3"
        assert chart_customization_config[2]["id"] == "chart_customization_1"
        assert chart_customization_config[2]["name"] == "Modified Custom 1"

        db.session.delete(model)
        db.session.commit()

    def test_modify_dashboard_chart_customizations_invalid_data(self):
        """
        Dashboard API: Test modify chart customizations with invalid data
        """
        admin = self.get_user("admin")
        dashboard_id = self.insert_dashboard("title1", "slug1", [admin.id]).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}/chart_customizations"
        put_data = {"invalid_key": "invalid_value"}
        rv = self.put_assert_metric(uri, put_data, "put_chart_customizations")
        assert rv.status_code == 400

        model = db.session.query(Dashboard).get(dashboard_id)
        db.session.delete(model)
        db.session.commit()

    def test_dashboard_chart_customizations_not_found(self):
        """
        Dashboard API: Test chart customizations update on non-existent dashboard
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/999999/chart_customizations"
        put_data = {
            "modified": [{"id": "custom_1", "name": "Test"}],
            "deleted": [],
            "reordered": [],
        }
        rv = self.put_assert_metric(uri, put_data, "put_chart_customizations")
        assert rv.status_code == 404

    def test_dashboard_chart_customizations_forbidden(self):
        """
        Dashboard API: Test chart customizations update forbidden for non-editor
        """
        admin = self.get_user("admin")
        dashboard_id = self.insert_dashboard("title1", "slug1", [admin.id]).id
        self.login(GAMMA_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}/chart_customizations"
        put_data = {
            "modified": [{"id": "custom_1", "name": "Test"}],
            "deleted": [],
            "reordered": [],
        }
        rv = self.put_assert_metric(uri, put_data, "put_chart_customizations")
        assert rv.status_code == 404

        self.login(ADMIN_USERNAME)
        model = db.session.query(Dashboard).get(dashboard_id)
        db.session.delete(model)
        db.session.commit()

    def test_dashboard_get_list_no_username(self):
        """
        Dashboard API: Tests that no username is returned
        """
        admin = self.get_user("admin")
        dashboard_id = self.insert_dashboard("title1", "slug1", [admin.id]).id
        model = db.session.query(Dashboard).get(dashboard_id)
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}"
        dashboard_data = {"dashboard_title": "title2"}
        rv = self.client.put(uri, json=dashboard_data)
        assert rv.status_code == 200

        response = self.get_assert_metric("api/v1/dashboard/", "get_list")
        res = json.loads(response.data.decode("utf-8"))["result"]

        current_dash = [d for d in res if d["id"] == dashboard_id][0]
        assert current_dash["dashboard_title"] == "title2"
        assert "username" not in current_dash["changed_by"].keys()
        # editors are in the list response
        assert len(current_dash["editors"]) > 0

        db.session.delete(model)
        db.session.commit()

    def test_dashboard_get_no_username(self):
        """
        Dashboard API: Tests that no username is returned
        """
        admin = self.get_user("admin")
        dashboard_id = self.insert_dashboard("title1", "slug1", [admin.id]).id
        model = db.session.query(Dashboard).get(dashboard_id)
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}"
        dashboard_data = {"dashboard_title": "title2"}
        rv = self.client.put(uri, json=dashboard_data)
        assert rv.status_code == 200

        response = self.get_assert_metric(uri, "get")
        res = json.loads(response.data.decode("utf-8"))["result"]

        assert res["dashboard_title"] == "title2"
        assert "username" not in res["changed_by"].keys()

        db.session.delete(model)
        db.session.commit()

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_update_dashboard_chart_editors_propagation(self):
        """
        Dashboard API: Test update chart editors propagation
        """
        user_alpha1 = self.create_user(
            "alpha1",
            "password",
            "Alpha",
            email="alpha1@superset.org",
            first_name="alpha1",
        )
        admin = self.get_user("admin")
        slices = []
        slices.append(db.session.query(Slice).filter_by(slice_name="Trends").one())
        slices.append(db.session.query(Slice).filter_by(slice_name="Boys").one())

        # Insert dashboard with admin as editor
        dashboard = self.insert_dashboard(
            "title1",
            "slug1",
            [admin.id],
            slices=slices,
        )

        # Updates dashboard without Boys in json_metadata positions
        # and user_alpha1 as editor
        user_alpha1_subject = subjects_from_users([user_alpha1])[0]
        dashboard_data = {
            "editors": [user_alpha1_subject.id],
            "json_metadata": json.dumps(
                {
                    "positions": {
                        f"{slices[0].id}": {
                            "type": "CHART",
                            "meta": {"chartId": slices[0].id},
                        },
                    }
                }
            ),
        }
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard.id}"
        rv = self.client.put(uri, json=dashboard_data)
        assert rv.status_code == 200

        # Check that chart named Boys does not contain alpha 1 in its editors
        boys = db.session.query(Slice).filter_by(slice_name="Boys").one()
        assert not user_is_editor(user_alpha1, boys)

        # Revert editors on slice
        for slice in slices:
            slice.editors = []
            db.session.commit()

        # Rollback changes
        db.session.delete(dashboard)
        db.session.delete(user_alpha1)
        db.session.commit()

    def test_update_partial_dashboard(self):
        """
        Dashboard API: Test update partial
        """
        admin_id = self.get_user("admin").id
        dashboard_id = self.insert_dashboard("title1", "slug1", [admin_id]).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}"
        rv = self.client.put(
            uri, json={"json_metadata": self.dashboard_data["json_metadata"]}
        )
        assert rv.status_code == 200

        rv = self.client.put(
            uri, json={"dashboard_title": self.dashboard_data["dashboard_title"]}
        )
        assert rv.status_code == 200

        rv = self.client.put(uri, json={"slug": self.dashboard_data["slug"]})
        assert rv.status_code == 200

        model = db.session.query(Dashboard).get(dashboard_id)
        # Compare parsed JSON rather than raw strings; see the equivalent
        # comment in ``test_update_dashboard``.
        assert json.loads(model.json_metadata) == json.loads(
            self.dashboard_data["json_metadata"]
        )
        assert model.dashboard_title == self.dashboard_data["dashboard_title"]
        assert model.slug == self.dashboard_data["slug"]

        db.session.delete(model)
        db.session.commit()

    def test_update_dashboard_new_editor_not_admin(self):
        """
        Dashboard API: Test update set new editor implicitly adds logged in editor
        """
        gamma = self.get_user("gamma")
        alpha = self.get_user("alpha")
        dashboard_id = self.insert_dashboard("title1", "slug1", [alpha.id]).id
        gamma_subject = subjects_from_users([gamma])[0]
        dashboard_data = {
            "dashboard_title": "title1_changed",
            "editors": [gamma_subject.id],
        }
        self.login(ALPHA_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}"
        rv = self.client.put(uri, json=dashboard_data)
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        assert user_is_editor(gamma, model)
        assert user_is_editor(alpha, model)
        for slc in model.slices:
            assert user_is_editor(gamma, slc)
            assert user_is_editor(alpha, slc)
        db.session.delete(model)
        db.session.commit()

    def test_update_dashboard_new_editor_admin(self):
        """
        Dashboard API: Test update set new editor as admin to other than current user
        """
        gamma = self.get_user("gamma")
        admin = self.get_user("admin")
        dashboard_id = self.insert_dashboard("title1", "slug1", [admin.id]).id
        gamma_subject = subjects_from_users([gamma])[0]
        dashboard_data = {
            "dashboard_title": "title1_changed",
            "editors": [gamma_subject.id],
        }
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}"
        rv = self.client.put(uri, json=dashboard_data)
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        assert user_is_editor(gamma, model)
        assert not user_is_editor(admin, model)
        for slc in model.slices:
            assert user_is_editor(gamma, slc)
            assert not user_is_editor(admin, slc)
        db.session.delete(model)
        db.session.commit()

    def test_update_dashboard_clear_editor_list(self):
        """
        Dashboard API: Test update admin can clear up editors list
        """
        admin = self.get_user("admin")
        dashboard_id = self.insert_dashboard("title1", "slug1", [admin.id]).id
        self.login(username="admin")
        uri = f"api/v1/dashboard/{dashboard_id}"
        dashboard_data = {"editors": []}
        rv = self.client.put(uri, json=dashboard_data)
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        assert model.editors == []
        db.session.delete(model)
        db.session.commit()

    def test_update_dashboard_populate_editor(self):
        """
        Dashboard API: Test update admin can update dashboard with
        no editors to a different editor
        """
        self.login(username="admin")
        gamma = self.get_user("gamma")
        dashboard = self.insert_dashboard(
            "title1",
            "slug1",
            [],
        )
        uri = f"api/v1/dashboard/{dashboard.id}"
        gamma_subject = subjects_from_users([gamma])[0]
        dashboard_data = {"editors": [gamma_subject.id]}
        rv = self.client.put(uri, json=dashboard_data)
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard.id)
        assert len(model.editors) == 1
        assert user_is_editor(gamma, model)
        db.session.delete(model)
        db.session.commit()

    def test_update_dashboard_slug_formatting(self):
        """
        Dashboard API: Test update slug formatting
        """
        admin_id = self.get_user("admin").id
        dashboard_id = self.insert_dashboard("title1", "slug1", [admin_id]).id
        dashboard_data = {"dashboard_title": "title1_changed", "slug": "slug1 changed"}
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard_id}"
        rv = self.client.put(uri, json=dashboard_data)
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard_id)
        assert model.dashboard_title == "title1_changed"
        assert model.slug == "slug1-changed"
        db.session.delete(model)
        db.session.commit()

    def test_update_dashboard_validate_slug(self):
        """
        Dashboard API: Test update validate slug
        """
        admin_id = self.get_user("admin").id
        dashboard1 = self.insert_dashboard("title1", "slug-1", [admin_id])
        dashboard2 = self.insert_dashboard("title2", "slug-2", [admin_id])

        self.login(ADMIN_USERNAME)
        # Check for slug uniqueness
        dashboard_data = {"dashboard_title": "title2", "slug": "slug 1"}
        uri = f"api/v1/dashboard/{dashboard2.id}"
        rv = self.client.put(uri, json=dashboard_data)
        assert rv.status_code == 422
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": {"slug": ["Must be unique"]}}
        assert response == expected_response

        db.session.delete(dashboard1)
        db.session.delete(dashboard2)
        db.session.commit()

        dashboard1 = self.insert_dashboard("title1", None, [admin_id])
        dashboard2 = self.insert_dashboard("title2", None, [admin_id])
        self.login(ADMIN_USERNAME)
        # Accept empty slugs and don't validate them has unique
        dashboard_data = {"dashboard_title": "title2_changed", "slug": ""}
        uri = f"api/v1/dashboard/{dashboard2.id}"
        rv = self.client.put(uri, json=dashboard_data)
        assert rv.status_code == 200

        db.session.delete(dashboard1)
        db.session.delete(dashboard2)
        db.session.commit()

    def test_update_published(self):
        """
        Dashboard API: Test update published patch
        """
        admin = self.get_user("admin")
        gamma = self.get_user("gamma")

        dashboard = self.insert_dashboard("title1", "slug1", [admin.id, gamma.id])
        dashboard_data = {"published": True}
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dashboard/{dashboard.id}"
        rv = self.client.put(uri, json=dashboard_data)
        assert rv.status_code == 200

        model = db.session.query(Dashboard).get(dashboard.id)
        assert model.published is True
        assert model.slug == "slug1"
        assert user_is_editor(admin, model)
        assert user_is_editor(gamma, model)
        db.session.delete(model)
        db.session.commit()

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_update_dashboard_not_owned(self):
        """
        Dashboard API: Test update dashboard not owned
        """
        user_alpha1 = self.create_user(
            "alpha1", "password", "Alpha", email="alpha1@superset.org"
        )
        user_alpha2 = self.create_user(
            "alpha2", "password", "Alpha", email="alpha2@superset.org"
        )
        existing_slice = (
            db.session.query(Slice).filter_by(slice_name="Girl Name Cloud").first()
        )
        dashboard = self.insert_dashboard(
            "title", "slug1", [user_alpha1.id], slices=[existing_slice], published=True
        )
        self.login(username="alpha2", password="password")  # noqa: S106
        dashboard_data = {"dashboard_title": "title1_changed", "slug": "slug1 changed"}
        uri = f"api/v1/dashboard/{dashboard.id}"
        rv = self.put_assert_metric(uri, dashboard_data, "put")
        assert rv.status_code == 403
        db.session.delete(dashboard)
        db.session.delete(user_alpha1)
        db.session.delete(user_alpha2)
        db.session.commit()

    @pytest.mark.usefixtures(
        "load_world_bank_dashboard_with_slices",
        "load_birth_names_dashboard_with_slices",
    )
    @freeze_time("2022-01-01")
    def test_export(self):
        """
        Dashboard API: Test dashboard export
        """
        self.login(ADMIN_USERNAME)
        dashboards_ids = get_dashboards_ids(["world_health", "births"])
        uri = f"api/v1/dashboard/export/?q={rison.dumps(dashboards_ids)}"

        rv = self.get_assert_metric(uri, "export")

        headers = "attachment; filename=dashboard_export_20220101T000000.zip"  # noqa: F541
        assert rv.status_code == 200
        assert rv.headers["Content-Disposition"] == headers

    def test_export_not_found(self):
        """
        Dashboard API: Test dashboard export not found
        """
        self.login(ADMIN_USERNAME)
        argument = [1000]
        uri = f"api/v1/dashboard/export/?q={rison.dumps(argument)}"
        rv = self.client.get(uri)
        assert rv.status_code == 404

    def test_export_not_allowed(self):
        """
        Dashboard API: Test dashboard export not allowed
        """
        admin_id = self.get_user("admin").id
        dashboard = self.insert_dashboard("title", "slug1", [admin_id], published=False)

        self.login(GAMMA_USERNAME)
        argument = [dashboard.id]
        uri = f"api/v1/dashboard/export/?q={rison.dumps(argument)}"
        rv = self.client.get(uri)
        assert rv.status_code == 404
        db.session.delete(dashboard)
        db.session.commit()

    def test_export_bundle(self):
        """
        Dashboard API: Test dashboard export
        """
        dashboards_ids = get_dashboards_ids(["world_health", "births"])
        uri = f"api/v1/dashboard/export/?q={rison.dumps(dashboards_ids)}"

        self.login(ADMIN_USERNAME)
        rv = self.client.get(uri)

        assert rv.status_code == 200

        buf = BytesIO(rv.data)
        assert is_zipfile(buf)

    def test_export_bundle_not_found(self):
        """
        Dashboard API: Test dashboard export not found
        """
        self.login(ADMIN_USERNAME)
        argument = [1000]
        uri = f"api/v1/dashboard/export/?q={rison.dumps(argument)}"
        rv = self.client.get(uri)
        assert rv.status_code == 404

    def test_export_bundle_not_allowed(self):
        """
        Dashboard API: Test dashboard export not allowed
        """
        admin_id = self.get_user("admin").id
        dashboard = self.insert_dashboard("title", "slug1", [admin_id], published=False)

        self.login(GAMMA_USERNAME)
        argument = [dashboard.id]
        uri = f"api/v1/dashboard/export/?q={rison.dumps(argument)}"
        rv = self.client.get(uri)
        assert rv.status_code == 404

        db.session.delete(dashboard)
        db.session.commit()

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_export_as_example(self):
        """
        Dashboard API: Test export_as_example returns a valid ZIP
        """
        self.login(ADMIN_USERNAME)
        dashboards_ids = get_dashboards_ids(["births"])
        dashboard_id = dashboards_ids[0]
        uri = f"api/v1/dashboard/{dashboard_id}/export_as_example/"

        rv = self.client.get(uri)

        assert rv.status_code == 200
        assert "application/zip" in rv.content_type

        buf = BytesIO(rv.data)
        assert is_zipfile(buf)

        # Verify ZIP contains expected files
        with ZipFile(buf) as zf:
            file_names = zf.namelist()
            assert "dashboard.yaml" in file_names
            # Should have dataset.yaml (single dataset) or datasets/ folder
            has_dataset = "dataset.yaml" in file_names or any(
                f.startswith("datasets/") for f in file_names
            )
            assert has_dataset, f"Missing dataset files: {file_names}"
            # Should have charts
            has_charts = any(f.startswith("charts/") for f in file_names)
            assert has_charts, f"Missing chart files: {file_names}"

    def test_export_as_example_not_found(self):
        """
        Dashboard API: Test export_as_example returns 404 for non-existent dashboard
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/99999/export_as_example/"
        rv = self.client.get(uri)
        assert rv.status_code == 404

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_export_as_example_no_data(self):
        """
        Dashboard API: Test export_as_example with export_data=false
        """
        self.login(ADMIN_USERNAME)
        dashboards_ids = get_dashboards_ids(["births"])
        dashboard_id = dashboards_ids[0]
        uri = f"api/v1/dashboard/{dashboard_id}/export_as_example/?export_data=false"

        rv = self.client.get(uri)

        assert rv.status_code == 200

        buf = BytesIO(rv.data)
        with ZipFile(buf) as zf:
            file_names = zf.namelist()
            # Should have dashboard.yaml and dataset(s).yaml but no parquet
            assert "dashboard.yaml" in file_names
            has_parquet = any(f.endswith(".parquet") for f in file_names)
            assert not has_parquet, f"Should not have parquet files: {file_names}"

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_export_as_example_content_disposition(self):
        """
        Dashboard API: Test export_as_example returns proper Content-Disposition
        """
        self.login(ADMIN_USERNAME)
        dashboards_ids = get_dashboards_ids(["births"])
        dashboard_id = dashboards_ids[0]
        uri = f"api/v1/dashboard/{dashboard_id}/export_as_example/"

        rv = self.client.get(uri)

        assert rv.status_code == 200
        assert "Content-Disposition" in rv.headers
        assert "_example.zip" in rv.headers["Content-Disposition"]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_export_as_example_data_respects_row_level_filters(self) -> None:
        """
        Dashboard API: export_as_example with export_data must apply the
        dataset's row-level filters, so a restricted user only receives the
        rows they are entitled to (not the full underlying table).
        """
        import pandas as pd

        from superset.connectors.sqla.models import RowLevelSecurityFilter
        from superset.subjects.sync import sync_role_subject
        from superset.subjects.utils import subjects_from_roles

        table = self.get_table(name="birth_names")
        gamma = security_manager.find_role("Gamma")
        # birth_names access so the row-level filter (not the access check) is
        # what scopes the result, and permission to call the endpoint. Track
        # what we grant so the shared test role is restored afterwards.
        granted = []
        for perm, view in (
            ("datasource_access", table.perm),
            ("can_export_as_example", "Dashboard"),
            ("can_export", "Dashboard"),
        ):
            pvm = security_manager.find_permission_view_menu(perm, view)
            if pvm and pvm not in gamma.permissions:
                gamma.permissions.append(pvm)
                granted.append(pvm)
        rls = RowLevelSecurityFilter(
            name="export_example_girls_only",
            filter_type="Regular",
            clause="gender = 'girl'",
            group_key="gender",
        )
        rls.tables.append(table)
        sync_role_subject(gamma)
        db.session.flush()
        rls.subjects = subjects_from_roles([gamma])
        db.session.add(rls)
        db.session.commit()
        try:
            self.login(GAMMA_USERNAME)
            dashboard_id = get_dashboards_ids(["births"])[0]
            uri = (
                f"api/v1/dashboard/{dashboard_id}/export_as_example/"
                "?export_data=true&sample_rows=500"
            )
            rv = self.client.get(uri)
            assert rv.status_code == 200

            with ZipFile(BytesIO(rv.data)) as zf:
                parquet_files = [n for n in zf.namelist() if n.endswith(".parquet")]
                assert parquet_files, f"expected a data file: {zf.namelist()}"
                for name in parquet_files:
                    df = pd.read_parquet(BytesIO(zf.read(name)))
                    if "gender" in df.columns:
                        unexpected = set(df["gender"].unique()) - {"girl"}
                        assert not unexpected, (
                            f"export returned rows outside the configured "
                            f"row-level filter: {unexpected}"
                        )
        finally:
            db.session.delete(rls)
            for pvm in granted:
                if pvm in gamma.permissions:
                    gamma.permissions.remove(pvm)
            db.session.commit()

    @patch("superset.commands.database.importers.v1.utils.add_permissions")
    def test_import_dashboard(self, mock_add_permissions):
        """
        Dashboard API: Test import dashboard
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/import/"

        buf = self.create_import_v1_zip_file("dashboard")
        form_data = {
            "formData": (buf, "dashboard_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert response == {"message": "OK", "warnings": []}

        dashboard = (
            db.session.query(Dashboard).filter_by(uuid=dashboard_config["uuid"]).one()
        )
        assert dashboard.dashboard_title == "Test dash"

        assert len(dashboard.slices) == 1
        chart = dashboard.slices[0]
        assert str(chart.uuid) == chart_config["uuid"]

        dataset = chart.table
        assert str(dataset.uuid) == dataset_config["uuid"]

        database = dataset.database
        assert str(database.uuid) == database_config["uuid"]

        db.session.delete(dashboard)
        db.session.delete(chart)
        db.session.delete(dataset)
        db.session.delete(database)
        db.session.commit()

    def test_import_dashboard_invalid_file(self):
        """
        Dashboard API: Test import invalid dashboard file
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/import/"

        buf = self.create_invalid_dashboard_import()
        form_data = {
            "formData": (buf, "dashboard_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 400
        assert response == {
            "errors": [
                {
                    "message": "No valid import files were found",
                    "error_type": "GENERIC_COMMAND_ERROR",
                    "level": "warning",
                    "extra": {
                        "issue_codes": [
                            {
                                "code": 1010,
                                "message": (
                                    "Issue 1010 - Superset encountered an "
                                    "error while running a command."
                                ),
                            }
                        ]
                    },
                }
            ]
        }

    def test_import_dashboard_v0_export(self):
        """
        Dashboard API: legacy v0-format exports are rejected by the HTTP
        import endpoint. The v0 command is not registered in the import
        dispatcher (see superset/commands/dashboard/importers/dispatcher.py)
        because it overrides charts/dashboards matched by remote_id with no
        per-object ownership check. Legacy v0 JSON is still importable via
        the `legacy_import_dashboards` CLI command.
        """
        num_dashboards = db.session.query(Dashboard).count()

        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/import/"

        buf = BytesIO()
        buf.write(json.dumps(dashboard_export).encode())
        buf.seek(0)
        form_data = {
            "formData": (buf, "20201119_181105.json"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 422
        assert response == {
            "errors": [
                {
                    "message": (
                        "This file is not a supported dashboard export. "
                        "Re-export the dashboard from a compatible Superset version, "
                        "then retry with the new ZIP file."
                    ),
                    "error_type": "GENERIC_COMMAND_ERROR",
                    "level": "warning",
                    "extra": {
                        "issue_codes": [
                            {
                                "code": 1010,
                                "message": (
                                    "Issue 1010 - Superset encountered an "
                                    "error while running a command."
                                ),
                            }
                        ]
                    },
                }
            ]
        }
        assert db.session.query(Dashboard).count() == num_dashboards

    @patch("superset.commands.database.importers.v1.utils.add_permissions")
    def test_import_dashboard_overwrite(self, mock_add_permissions):
        """
        Dashboard API: Test import existing dashboard
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/import/"

        buf = self.create_import_v1_zip_file("dashboard")
        form_data = {
            "formData": (buf, "dashboard_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert response == {"message": "OK", "warnings": []}

        # import again without overwrite flag
        buf = self.create_import_v1_zip_file("dashboard")
        form_data = {
            "formData": (buf, "dashboard_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 422
        assert len(response["errors"]) == 1
        error = response["errors"][0]
        assert error["message"].startswith("Error importing dashboard")
        assert error["error_type"] == "GENERIC_COMMAND_ERROR"
        assert error["level"] == "warning"
        assert "dashboards/dashboard.yaml" in str(error["extra"])
        assert "Dashboard already exists and `overwrite=true` was not passed" in str(
            error["extra"]
        )
        assert error["extra"]["issue_codes"][0]["code"] == 1010

        # import with overwrite flag
        buf = self.create_import_v1_zip_file("dashboard")
        form_data = {
            "formData": (buf, "dashboard_export.zip"),
            "overwrite": "true",
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert response == {"message": "OK", "warnings": []}

        # cleanup
        dashboard = (
            db.session.query(Dashboard).filter_by(uuid=dashboard_config["uuid"]).one()
        )
        chart = dashboard.slices[0]
        dataset = chart.table
        database = dataset.database

        db.session.delete(dashboard)
        db.session.delete(chart)
        db.session.delete(dataset)
        db.session.delete(database)
        db.session.commit()

    @patch("superset.commands.database.importers.v1.utils.add_permissions")
    def test_import_dashboard_overwrite_rejection_logs_at_debug(
        self, mock_add_permissions
    ):
        """
        Dashboard API: re-importing an existing dashboard without
        ``overwrite=true`` is an expected, user-recoverable outcome (the API
        correctly returns a 422), so it must be logged at DEBUG, not at
        WARNING or above -- it was once emitted above DEBUG, which raised
        spurious alerts in production.
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/import/"

        buf = self.create_import_v1_zip_file("dashboard")
        form_data = {
            "formData": (buf, "dashboard_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert response == {"message": "OK", "warnings": []}

        # import again without overwrite flag: this must raise
        # CommandInvalidError / return a 422, and any log record about the
        # rejection must be at DEBUG, never WARNING or above.
        buf = self.create_import_v1_zip_file("dashboard")
        form_data = {
            "formData": (buf, "dashboard_export.zip"),
        }
        with self.assertLogs(level=logging.DEBUG) as log_capture:
            rv = self.client.post(
                uri, data=form_data, content_type="multipart/form-data"
            )
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 422
        error = response["errors"][0]
        assert "Dashboard already exists and `overwrite=true` was not passed" in str(
            error["extra"]
        )

        overwrite_rejection_records = [
            record
            for record in log_capture.records
            if "already exists" in record.getMessage()
            and "overwrite=true" in record.getMessage()
        ]
        # The rejection may or may not be logged at all; what matters is that
        # it is never logged above DEBUG.
        assert all(
            record.levelno == logging.DEBUG for record in overwrite_rejection_records
        ), (
            "overwrite-rejection log records must be at DEBUG, got levels: "
            f"{[record.levelname for record in overwrite_rejection_records]}"
        )

        # cleanup
        dashboard = (
            db.session.query(Dashboard).filter_by(uuid=dashboard_config["uuid"]).one()
        )
        chart = dashboard.slices[0]
        dataset = chart.table
        database = dataset.database

        db.session.delete(dashboard)
        db.session.delete(chart)
        db.session.delete(dataset)
        db.session.delete(database)
        db.session.commit()

    @patch("superset.commands.database.importers.v1.utils.add_permissions")
    def test_import_dashboard_unknown_field(self, mock_add_permissions):
        """
        Dashboard API: an unknown field in an export is reported together with
        the "already exists" error, and can be skipped with ignore_unknown_fields
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/import/"

        buf = self.create_import_v1_zip_file("dashboard")
        rv = self.client.post(
            uri,
            data={"formData": (buf, "dashboard_export.zip")},
            content_type="multipart/form-data",
        )
        assert rv.status_code == 200

        # an export from a Superset version with a field this one doesn't know
        database_file = "databases/dashboard_1.yaml"
        databases = [{**database_config, "cluster": "test"}]
        dashboards = [{**dashboard_config, "dashboard_title": "Updated dash"}]

        try:
            buf = self.create_import_v1_zip_file(
                "dashboard", databases=databases, dashboards=dashboards
            )
            rv = self.client.post(
                uri,
                data={"formData": (buf, "dashboard_export.zip")},
                content_type="multipart/form-data",
            )
            response = json.loads(rv.data.decode("utf-8"))

            assert rv.status_code == 422
            extra = response["errors"][0]["extra"]
            assert extra["unknown_fields"] == [f"{database_file}: cluster"]
            assert database_file not in extra
            assert "already exists" in str(extra["dashboards/dashboard_1.yaml"])

            buf = self.create_import_v1_zip_file(
                "dashboard", databases=databases, dashboards=dashboards
            )
            rv = self.client.post(
                uri,
                data={
                    "formData": (buf, "dashboard_export.zip"),
                    "overwrite": "true",
                    "ignore_unknown_fields": "true",
                },
                content_type="multipart/form-data",
            )
            response = json.loads(rv.data.decode("utf-8"))

            assert rv.status_code == 200
            assert response == {
                "message": "OK",
                "warnings": [f"{database_file}: cluster"],
            }
            dashboard = (
                db.session.query(Dashboard)
                .filter_by(uuid=dashboard_config["uuid"])
                .one()
            )
            assert dashboard.dashboard_title == "Updated dash"
        finally:
            db.session.rollback()
            dashboard = (
                db.session.query(Dashboard)
                .filter_by(uuid=dashboard_config["uuid"])
                .one()
            )
            chart = dashboard.slices[0]
            dataset = chart.table
            database = dataset.database

            db.session.delete(dashboard)
            db.session.delete(chart)
            db.session.delete(dataset)
            db.session.delete(database)
            db.session.commit()

    def test_import_dashboard_invalid(self):
        """
        Dashboard API: Test import invalid dashboard
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/import/"

        buf = self.create_import_v1_zip_file("chart", dashboards=[dashboard_config])
        form_data = {
            "formData": (buf, "dashboard_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 422
        assert len(response["errors"]) == 1
        error = response["errors"][0]
        assert error["message"].startswith("Error importing dashboard")
        assert error["error_type"] == "GENERIC_COMMAND_ERROR"
        assert error["level"] == "warning"
        assert "metadata.yaml" in error["extra"]
        assert error["extra"]["metadata.yaml"] == {
            "type": ["Must be equal to Dashboard."]
        }
        assert error["extra"]["issue_codes"][0]["code"] == 1010

    def test_get_all_related_viewers(self):
        """
        API: Test get related viewers (replaces roles)
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/related/viewers"

        rv = self.client.get(uri)
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        assert response["count"] > 0

    def test_get_filter_related_viewers(self):
        """
        API: Test get filter related viewers
        """
        self.login(ADMIN_USERNAME)
        argument = {"filter": "admin"}
        uri = f"api/v1/dashboard/related/viewers?q={rison.dumps(argument)}"

        rv = self.client.get(uri)
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        assert response["count"] >= 1
        response_labels = [result["text"] for result in response["result"]]
        assert any("admin" in label.lower() for label in response_labels)

    def test_get_all_related_viewers_with_extra_filters(self):
        """
        API: Test get related viewers with extra related query filters
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/related/viewers"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        assert response["count"] > 0

    def test_export_xlsx_400_for_empty_dashboard_without_storage(self):
        """Dashboard API: with no storage configured the request is still validated
        before an export runs, so a dashboard with no charts is rejected rather
        than streaming an empty workbook."""
        admin = self.get_user("admin")
        dashboard = self.insert_dashboard("xlsx-sync-empty", None, [admin.id])
        self.login(ADMIN_USERNAME)
        try:
            rv = self.client.post(f"api/v1/dashboard/{dashboard.id}/export_xlsx/")
            assert rv.status_code == 400
        finally:
            db.session.delete(dashboard)
            db.session.commit()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {"bucket": "exports"}})
    @patch("superset.dashboards.api.export_dashboard_excel")
    @patch("superset.dashboards.api.build_workbook")
    def test_export_xlsx_bucket_without_backend_downloads_directly(
        self, mock_build, mock_task
    ):
        """Dashboard API: a bucket with no storage backend cannot upload (there
        is no implicit S3 default), so the export is served as a direct
        download instead of being queued."""
        mock_build.side_effect = self._write_stub_workbook
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()
        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
            buffered=True,
        )
        assert rv.status_code == 200
        mock_build.assert_called_once()
        mock_task.apply_async.assert_not_called()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config(
        {
            "EXPORT_STORAGE": {"bucket": "exports", "backend": MagicMock()},
            "CELERY_CONFIG": None,
        }
    )
    @patch("superset.dashboards.api.export_dashboard_excel")
    @patch("superset.dashboards.api.build_workbook")
    def test_export_xlsx_without_celery_downloads_directly(self, mock_build, mock_task):
        """Dashboard API: with Celery disabled there is no broker to queue on,
        so a configured storage still falls back to a direct download."""
        mock_build.side_effect = self._write_stub_workbook
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()
        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
            buffered=True,
        )
        assert rv.status_code == 200
        mock_build.assert_called_once()
        mock_task.apply_async.assert_not_called()

    @with_config({"EXPORT_STORAGE": {"bucket": "exports", "backend": MagicMock()}})
    @patch("superset.dashboards.api.export_dashboard_excel")
    def test_export_xlsx_404_for_missing_dashboard(self, mock_task):
        """Dashboard API: export_xlsx returns 404 for an unknown dashboard."""
        self.login(ADMIN_USERNAME)
        rv = self.client.post("api/v1/dashboard/99999999/export_xlsx/")
        assert rv.status_code == 404
        mock_task.apply_async.assert_not_called()

    @with_config({"EXPORT_STORAGE": {"bucket": "exports", "backend": MagicMock()}})
    @patch("superset.dashboards.api.export_dashboard_excel")
    def test_export_xlsx_400_for_empty_dashboard(self, mock_task):
        """Dashboard API: export_xlsx returns 400 for a dashboard with no charts."""
        admin = self.get_user("admin")
        dashboard = self.insert_dashboard("xlsx-empty", None, [admin.id])
        self.login(ADMIN_USERNAME)
        try:
            rv = self.client.post(f"api/v1/dashboard/{dashboard.id}/export_xlsx/")
            assert rv.status_code == 400
            mock_task.apply_async.assert_not_called()
        finally:
            db.session.delete(dashboard)
            db.session.commit()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {"bucket": "exports", "backend": MagicMock()}})
    @patch("superset.dashboards.api.AcquireDistributedLock")
    @patch("superset.dashboards.api.export_dashboard_excel")
    def test_export_xlsx_202_enqueues_task(self, mock_task, mock_acquire):
        """Dashboard API: export_xlsx enqueues the task and returns 202 + job_id."""
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()
        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
        )
        assert rv.status_code == 202
        body = json.loads(rv.data.decode("utf-8"))
        job_id = body["job_id"]
        assert job_id
        # The in-flight lock is acquired before the task is enqueued.
        mock_acquire.return_value.run.assert_called_once()
        mock_task.apply_async.assert_called_once()
        _, kwargs = mock_task.apply_async.call_args
        assert kwargs["task_id"] == job_id
        assert kwargs["kwargs"]["dashboard_id"] == dashboard.id
        # The acquisition token is threaded into the task so its release is an
        # ownership-checked compare-and-delete, not a blind delete.
        assert kwargs["kwargs"]["lock_token"] == mock_acquire.return_value.token

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {"bucket": "exports", "backend": MagicMock()}})
    @patch("superset.dashboards.api.AcquireDistributedLock")
    @patch("superset.dashboards.api.export_dashboard_excel")
    def test_export_xlsx_202_when_export_already_in_progress(
        self, mock_task, mock_acquire
    ):
        """Dashboard API: export_xlsx does not enqueue a second concurrent export."""
        # An in-flight lock is already held for this user+dashboard.
        mock_acquire.return_value.run.side_effect = LockAlreadyHeldException("held")
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()
        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
        )
        assert rv.status_code == 202
        assert "already in progress" in rv.data.decode("utf-8")
        mock_task.apply_async.assert_not_called()

    @with_config({"EXPORT_STORAGE": {"bucket": "exports", "backend": MagicMock()}})
    @patch("superset.dashboards.api.export_dashboard_excel")
    def test_export_xlsx_404_for_inaccessible_dashboard(self, mock_task):
        """Dashboard API: export_xlsx returns 404 for a dashboard the user can't see."""
        admin = self.get_user("admin")
        dashboard = self.insert_dashboard(
            "xlsx-private", None, [admin.id], published=False
        )
        self.login(GAMMA_USERNAME)
        try:
            rv = self.client.post(f"api/v1/dashboard/{dashboard.id}/export_xlsx/")
            assert rv.status_code == 404
            mock_task.apply_async.assert_not_called()
        finally:
            db.session.delete(dashboard)
            db.session.commit()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {"bucket": "exports", "backend": MagicMock()}})
    @patch("superset.dashboards.api.AcquireDistributedLock")
    @patch("superset.dashboards.api.export_dashboard_excel")
    @patch("superset.dashboards.api.security_manager.raise_for_access")
    def test_export_xlsx_admitted_with_can_export_only(
        self, mock_raise, mock_task, mock_acquire
    ):
        """Dashboard API: export_xlsx is gated on ``can_export``, not a distinct
        ``can_export_xlsx``. Gamma holds dashboard ``can_export`` by default (and
        the frontend shows the menu item on that basis), so a Gamma user must be
        admitted (202) rather than rejected by ``@protect()`` (403)."""
        gamma_user = security_manager.find_user(username=GAMMA_USERNAME)
        slice_ = db.session.query(Slice).first()
        # Clone Gamma (so the login password is valid); Gamma already carries
        # dashboard ``can_export``.
        with self.temporary_user(gamma_user, login=True) as user:
            dashboard = self.insert_dashboard(
                "xlsx-can-export", None, [user.id], slices=[slice_], published=True
            )
            try:
                rv = self.client.post(
                    f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
                    json={"active_data_mask": {}},
                )
                assert rv.status_code == 202
                mock_task.apply_async.assert_called_once()
            finally:
                db.session.delete(dashboard)
                db.session.commit()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {"bucket": "exports", "backend": MagicMock()}})
    @patch("superset.dashboards.api.AcquireDistributedLock")
    @patch("superset.dashboards.api.export_dashboard_excel")
    def test_export_xlsx_admitted_without_email(self, mock_task, mock_acquire):
        """Dashboard API: a session with no email address (what an
        embedded/guest session looks like from this check's perspective) is
        admitted (202), not rejected -- the requesting user no longer needs an
        email on file, since the frontend can poll
        export_xlsx_status/<job_id>/ for the download link instead of relying
        on a notification email."""
        admin_user = security_manager.find_user(username=ADMIN_USERNAME)
        slice_ = db.session.query(Slice).first()
        # Clone Admin (so the login password is valid), then blank the email
        # to match what an embedded/guest session looks like to this check.
        with self.temporary_user(admin_user, login=True) as user:
            user.email = ""
            db.session.commit()
            dashboard = self.insert_dashboard(
                "xlsx-no-email", None, [user.id], slices=[slice_], published=True
            )
            try:
                rv = self.client.post(
                    f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
                    json={"active_data_mask": {}},
                )
                assert rv.status_code == 202
                mock_task.apply_async.assert_called_once()
            finally:
                db.session.delete(dashboard)
                db.session.commit()

    def test_download_xlsx_streams_without_login(self):
        """Dashboard API: download_xlsx requires no login (the unguessable
        job_id is the credential; the dashboard access check already ran when
        the export was requested) and streams the file through Superset with
        the configured storage backend instead of redirecting to a signed
        storage URL."""
        from superset.dashboards.excel_export.download_link import (
            create_download_link,
        )

        job_id = uuid.uuid4()
        create_download_link(
            job_id,
            "exports",
            "dashboard-exports/1/job.xlsx",
            datetime.now() + timedelta(hours=1),
            backend="unittest.mock.MagicMock",
        )
        db.session.commit()
        mock_storage = MagicMock()
        mock_storage.download.return_value = (14, iter([b"PK-part1-", b"part2"]))
        original_storage_config = current_app.config["EXPORT_STORAGE"]
        current_app.config["EXPORT_STORAGE"] = {"backend": mock_storage}
        try:
            rv = self.client.get(f"/api/v1/dashboard/export_xlsx/download/{job_id}/")
        finally:
            current_app.config["EXPORT_STORAGE"] = original_storage_config
        assert rv.status_code == 200
        assert rv.data == b"PK-part1-part2"
        assert rv.headers["Content-Length"] == "14"
        assert "spreadsheetml" in rv.headers["Content-Type"]
        assert f'filename="{job_id}.xlsx"' in rv.headers["Content-Disposition"]
        mock_storage.download.assert_called_once_with(
            "exports", "dashboard-exports/1/job.xlsx"
        )

    def test_download_xlsx_410_when_object_gone_from_storage(self):
        """Dashboard API: a link whose object was removed from the bucket
        (e.g. lifecycle expiry) answers a clean 410, not a broken stream."""
        from superset.dashboards.excel_export.download_link import (
            create_download_link,
        )

        job_id = uuid.uuid4()
        create_download_link(
            job_id,
            "exports",
            "dashboard-exports/1/job.xlsx",
            datetime.now() + timedelta(hours=1),
            backend="unittest.mock.MagicMock",
        )
        db.session.commit()
        mock_storage = MagicMock()
        mock_storage.download.side_effect = FileNotFoundError("gone")
        original_storage_config = current_app.config["EXPORT_STORAGE"]
        current_app.config["EXPORT_STORAGE"] = {"backend": mock_storage}
        try:
            rv = self.client.get(f"/api/v1/dashboard/export_xlsx/download/{job_id}/")
        finally:
            current_app.config["EXPORT_STORAGE"] = original_storage_config
        assert rv.status_code == 410

    def test_download_xlsx_501_when_backend_unset(self):
        """Dashboard API: a valid download link cannot be resolved without a
        configured storage backend (there is no implicit S3 default), so the
        route reports 501 rather than crashing."""
        from superset.dashboards.excel_export.download_link import (
            create_download_link,
        )

        job_id = uuid.uuid4()
        create_download_link(
            job_id,
            "exports",
            "dashboard-exports/1/job.xlsx",
            datetime.now() + timedelta(hours=1),
            backend="unittest.mock.MagicMock",
        )
        db.session.commit()
        rv = self.client.get(f"/api/v1/dashboard/export_xlsx/download/{job_id}/")
        assert rv.status_code == 501

    def test_download_xlsx_410_for_unknown_key(self):
        rv = self.client.get(f"/api/v1/dashboard/export_xlsx/download/{uuid.uuid4()}/")
        assert rv.status_code == 410

    def test_download_xlsx_410_for_expired_key(self):
        from superset.dashboards.excel_export.download_link import (
            create_download_link,
        )

        job_id = uuid.uuid4()
        create_download_link(
            job_id,
            "exports",
            "dashboard-exports/1/job.xlsx",
            datetime.now() - timedelta(hours=1),
            backend="unittest.mock.MagicMock",
        )
        db.session.commit()
        rv = self.client.get(f"/api/v1/dashboard/export_xlsx/download/{job_id}/")
        assert rv.status_code == 410

    def test_download_xlsx_410_for_errored_job(self):
        from superset.dashboards.excel_export.download_link import (
            mark_export_failed,
        )

        job_id = uuid.uuid4()
        mark_export_failed(job_id, "boom", datetime.now() + timedelta(hours=1))
        db.session.commit()
        rv = self.client.get(f"/api/v1/dashboard/export_xlsx/download/{job_id}/")
        assert rv.status_code == 410

    def test_export_xlsx_status_pending_for_unknown_job(self):
        """Dashboard API: polling an unknown/still-running job_id reports
        pending, not 404 -- the frontend can't distinguish "not started yet"
        from "still running" from the API's perspective."""
        self.login(ADMIN_USERNAME)
        rv = self.client.get(f"/api/v1/dashboard/export_xlsx/status/{uuid.uuid4()}/")
        assert rv.status_code == 200
        assert rv.json == {"status": "pending"}

    def test_export_xlsx_status_ready_includes_download_url(self):
        """Dashboard API: once ready, status includes a download_url built
        from the same job_id, not a separately-tracked identifier."""
        from superset.dashboards.excel_export.download_link import (
            create_download_link,
        )

        job_id = uuid.uuid4()
        create_download_link(
            job_id,
            "exports",
            "dashboard-exports/1/job.xlsx",
            datetime.now() + timedelta(hours=1),
            backend="unittest.mock.MagicMock",
        )
        db.session.commit()
        self.login(ADMIN_USERNAME)

        # A configured backend matching the link's (MagicMock's dotted path is
        # exactly "unittest.mock.MagicMock"): status reports ready only when the
        # download endpoint could actually serve it.
        original_storage_config = current_app.config["EXPORT_STORAGE"]
        current_app.config["EXPORT_STORAGE"] = {"backend": MagicMock()}
        try:
            rv = self.client.get(f"/api/v1/dashboard/export_xlsx/status/{job_id}/")
        finally:
            current_app.config["EXPORT_STORAGE"] = original_storage_config

        assert rv.status_code == 200
        assert rv.json["status"] == "ready"
        assert str(job_id) in rv.json["download_url"]
        # Origin-relative: the browser resolves it against its own host, so
        # APPLICATION_ROOT deployments and unset webdriver bases both work.
        assert rv.json["download_url"].startswith("/")

    def test_export_xlsx_status_error_includes_message(self):
        """Dashboard API: a failed job's status is distinguishable from
        pending, with a message a polling guest session can show."""
        from superset.dashboards.excel_export.download_link import (
            mark_export_failed,
        )

        job_id = uuid.uuid4()
        mark_export_failed(job_id, "boom", datetime.now() + timedelta(hours=1))
        db.session.commit()
        self.login(ADMIN_USERNAME)

        rv = self.client.get(f"/api/v1/dashboard/export_xlsx/status/{job_id}/")

        assert rv.status_code == 200
        assert rv.json == {"status": "error", "message": "boom"}

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {"bucket": "exports", "backend": MagicMock()}})
    @with_feature_flags(
        ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=False,
        ENABLE_DASHBOARD_DOWNLOAD_WEBDRIVER_SCREENSHOT=False,
    )
    @patch("superset.dashboards.api.export_dashboard_excel")
    def test_export_xlsx_images_404_when_screenshot_flags_off(self, mock_task):
        """Dashboard API: ``mode=images`` is rejected with 404 when the webdriver
        screenshot flags are disabled (the same signal the UI gates the option on),
        and no task is enqueued."""
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()
        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}, "mode": "images"},
        )
        assert rv.status_code == 404
        mock_task.apply_async.assert_not_called()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {"bucket": "exports", "backend": MagicMock()}})
    @with_feature_flags(
        ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True,
        ENABLE_DASHBOARD_DOWNLOAD_WEBDRIVER_SCREENSHOT=True,
    )
    @patch("superset.dashboards.api.AcquireDistributedLock")
    @patch("superset.dashboards.api.export_dashboard_excel")
    def test_export_xlsx_images_202_when_screenshot_flags_on(
        self, mock_task, mock_acquire
    ):
        """Dashboard API: ``mode=images`` is accepted (202) when both webdriver
        screenshot flags are enabled."""
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()
        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}, "mode": "images"},
        )
        assert rv.status_code == 202
        mock_task.apply_async.assert_called_once()
        _, kwargs = mock_task.apply_async.call_args
        assert kwargs["kwargs"]["mode"] == "images"

    # Direct download without export storage

    @staticmethod
    def _write_stub_workbook(path, *args, **kwargs):
        """Stand in for the shared workbook builder, writing a real .xlsx."""
        from superset.utils.excel_streaming import StreamingXlsxWriter

        writer = StreamingXlsxWriter(path)
        writer.add_sheet("10 - Chart", ["a"], [[1]])
        writer.close()
        return {}

    @staticmethod
    def _export_temp_files():
        """Temp files the export path creates, so a leak can be detected."""
        import glob
        import os
        import tempfile

        return glob.glob(os.path.join(tempfile.gettempdir(), "dash-export-*"))

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @patch("superset.dashboards.api.export_dashboard_excel")
    @patch("superset.dashboards.api.build_workbook")
    def test_export_xlsx_200_streams_workbook_without_storage(
        self, mock_build, mock_task
    ):
        """Dashboard API: with no storage configured the workbook is built inline
        and returned as the response, instead of the request dead-ending."""
        mock_build.side_effect = self._write_stub_workbook
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()

        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
            buffered=True,
        )

        assert rv.status_code == 200
        assert rv.mimetype == (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        assert "attachment" in rv.headers["Content-Disposition"]
        assert ".xlsx" in rv.headers["Content-Disposition"]
        # Cached like a download from export storage: never.
        assert "no-store" in rv.headers["Cache-Control"]
        # XLSX files are ZIP archives.
        assert rv.data.startswith(b"PK")
        assert is_zipfile(BytesIO(rv.data))
        # Direct downloads do not queue a task.
        mock_task.apply_async.assert_not_called()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @patch("superset.dashboards.api.build_workbook")
    def test_export_xlsx_sync_names_an_untitled_dashboard(self, mock_build):
        """Dashboard API: a dashboard is allowed to have no title, so the direct
        download names it the way the queued path does instead of failing on the
        missing title once the workbook is already built."""
        mock_build.side_effect = self._write_stub_workbook
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()
        title = dashboard.dashboard_title
        dashboard.dashboard_title = None
        db.session.commit()

        try:
            rv = self.client.post(
                f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
                json={"active_data_mask": {}},
                buffered=True,
            )

            assert rv.status_code == 200
            assert f"Dashboard_{dashboard.id}" in rv.headers["Content-Disposition"]
        finally:
            dashboard.dashboard_title = title
            db.session.commit()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @patch("superset.dashboards.api.build_workbook")
    def test_export_xlsx_sync_builds_with_the_same_inputs_as_the_task(self, mock_build):
        """Dashboard API: the synchronous path hands the shared builder the same
        dashboard, filter state and mode the Celery task would, so both paths
        produce the same workbook."""
        mock_build.side_effect = self._write_stub_workbook
        data_mask = {"NATIVE_FILTER-abc": {"extraFormData": {"time_range": "No"}}}
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()

        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": data_mask},
            buffered=True,
        )

        assert rv.status_code == 200
        args, _ = mock_build.call_args
        path, built_dashboard, active_data_mask, _job_id, mode, user = args
        assert path.endswith(".xlsx")
        assert built_dashboard.id == dashboard.id
        assert active_data_mask == data_mask
        assert mode == "data"
        assert user.username == ADMIN_USERNAME

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @patch("superset.dashboards.api.ReleaseDistributedLock")
    @patch("superset.dashboards.api.AcquireDistributedLock")
    @patch("superset.dashboards.api.build_workbook")
    @patch("superset.dashboards.api.plan_inline_export")
    def test_export_xlsx_sync_refused_when_over_the_row_budget(
        self, mock_plan, mock_build, mock_acquire, mock_release
    ):
        """Dashboard API: an export too large to serve inline is refused up front
        with a message naming the fix, rather than being started and timing out."""
        mock_plan.return_value = InlineExportPlan(
            query_contexts={}, requested_rows=250_000, max_rows=100_000
        )
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()

        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
        )

        assert rv.status_code == 400
        message = rv.json["message"]
        # End users see this message, so it names who can fix it, not a config key.
        assert "administrator" in message
        assert "EXPORT_STORAGE" not in message
        # A budget refusal releases the lock without querying charts.
        mock_plan.assert_called_once()
        mock_build.assert_not_called()
        mock_acquire.return_value.run.assert_called_once()
        mock_release.return_value.run.assert_called_once()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @patch("superset.dashboards.api.ReleaseDistributedLock")
    @patch("superset.dashboards.api.AcquireDistributedLock")
    @patch("superset.dashboards.api.build_workbook")
    @patch("superset.dashboards.api.plan_inline_export")
    def test_export_xlsx_sync_refused_when_only_unbounded_charts_remain(
        self, mock_plan, mock_build, mock_acquire, mock_release
    ):
        """Dashboard API: when every chart that could run was left out for having
        no known row bound, the download would hold only the summary sheet while
        the UI reported success. It is refused instead, pointing at the queued
        path that can run those charts."""
        mock_plan.return_value = InlineExportPlan(
            query_contexts={20: None},
            requested_rows=0,
            max_rows=100_000,
            skipped={10: ERROR_UNBOUNDED},
        )
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()

        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
        )

        assert rv.status_code == 400
        message = rv.json["message"]
        assert "background exports" in message
        assert "EXPORT_STORAGE" not in message
        mock_build.assert_not_called()
        mock_acquire.return_value.run.assert_called_once()
        mock_release.return_value.run.assert_called_once()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @patch("superset.dashboards.api.ReleaseDistributedLock")
    @patch("superset.dashboards.api.AcquireDistributedLock")
    @patch("superset.dashboards.api.plan_inline_export")
    def test_export_xlsx_sync_releases_the_lock_when_planning_fails(
        self, mock_plan, mock_acquire, mock_release
    ):
        """Dashboard API: a context-builder failure while planning must not keep
        the user locked out until the lock's TTL expires."""
        mock_plan.side_effect = RuntimeError("builder failed")
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()

        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
        )

        assert rv.status_code == 500
        mock_acquire.return_value.run.assert_called_once()
        mock_release.return_value.run.assert_called_once()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @patch("superset.dashboards.api.build_workbook")
    @patch("superset.dashboards.api.plan_inline_export")
    def test_export_xlsx_sync_runs_the_contexts_the_budget_measured(
        self, mock_plan, mock_build
    ):
        """Dashboard API: the export runs the query contexts the row budget was
        measured against. Resolving them a second time would risk vouching for one
        set of queries and running another, since a deployment's context builder
        need not be deterministic. Charts the plan left out reach the builder
        too, so the workbook lists them instead of running them."""
        measured = {10: {"queries": [{"row_limit": 5}]}, 20: None}
        skipped = {30: ERROR_UNBOUNDED}
        mock_plan.return_value = InlineExportPlan(
            query_contexts=measured,
            requested_rows=5,
            max_rows=100_000,
            skipped=skipped,
        )
        mock_build.side_effect = self._write_stub_workbook
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()

        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
            buffered=True,
        )

        assert rv.status_code == 200
        assert mock_build.call_args.kwargs["query_contexts"] is measured
        assert mock_build.call_args.kwargs["skipped_charts"] is skipped

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @with_feature_flags(
        ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True,
        ENABLE_DASHBOARD_DOWNLOAD_WEBDRIVER_SCREENSHOT=True,
    )
    @patch("superset.dashboards.api.AcquireDistributedLock")
    @patch("superset.dashboards.api.build_workbook")
    def test_export_xlsx_images_refused_without_storage(self, mock_build, mock_acquire):
        """Dashboard API: image export renders every chart through the headless
        webdriver, which no row budget bounds and no request should wait on, so it
        is refused rather than served inline -- even with the webdriver enabled."""
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()

        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}, "mode": "images"},
        )

        assert rv.status_code == 400
        message = rv.json["message"]
        assert "administrator" in message
        assert "EXPORT_STORAGE" not in message
        mock_build.assert_not_called()
        mock_acquire.return_value.run.assert_not_called()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @patch("superset.dashboards.api.ReleaseDistributedLock")
    @patch("superset.dashboards.api.AcquireDistributedLock")
    @patch("superset.dashboards.api.build_workbook")
    def test_export_xlsx_sync_releases_the_lock_on_success(
        self, mock_build, mock_acquire, mock_release
    ):
        """Dashboard API: the in-flight lock the synchronous path takes is released
        once the response is ready, so the next export is not locked out."""
        mock_build.side_effect = self._write_stub_workbook
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()

        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
            buffered=True,
        )

        assert rv.status_code == 200
        mock_acquire.return_value.run.assert_called_once()
        mock_release.return_value.run.assert_called_once()
        # Releasing on this acquisition's token keeps an export that outlived the
        # lock's TTL from deleting the lock of whoever acquired next.
        _, kwargs = mock_release.call_args
        assert kwargs["token"] == mock_acquire.return_value.token

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @patch("superset.dashboards.api.ReleaseDistributedLock")
    @patch("superset.dashboards.api.AcquireDistributedLock")
    @patch("superset.dashboards.api.build_workbook")
    def test_export_xlsx_sync_releases_the_lock_when_building_fails(
        self, mock_build, mock_acquire, mock_release
    ):
        """Dashboard API: a failure while building must not leave the user locked
        out of their own dashboard until the lock's TTL expires."""
        mock_build.side_effect = RuntimeError("boom")
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()

        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
        )

        assert rv.status_code == 500
        mock_acquire.return_value.run.assert_called_once()
        mock_release.return_value.run.assert_called_once()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @patch("superset.dashboards.api.build_workbook")
    def test_export_xlsx_sync_deletes_the_temp_file_on_success(self, mock_build):
        """Dashboard API: the temp workbook is deleted when the response closes."""
        mock_build.side_effect = self._write_stub_workbook
        before = self._export_temp_files()
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()

        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
        )

        assert rv.status_code == 200
        assert len(set(self._export_temp_files()) - set(before)) == 1
        rv.close()
        assert self._export_temp_files() == before

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @patch("superset.dashboards.api.build_workbook")
    def test_export_xlsx_sync_deletes_the_temp_file_when_building_fails(
        self, mock_build
    ):
        """Dashboard API: a half-written workbook is cleaned up too, so a failing
        export does not fill the web server's disk."""
        mock_build.side_effect = RuntimeError("boom")
        before = self._export_temp_files()
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()

        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
        )

        assert rv.status_code == 500
        assert self._export_temp_files() == before

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @patch("superset.dashboards.api.AcquireDistributedLock")
    @patch("superset.dashboards.api.build_workbook")
    @patch("superset.dashboards.api.plan_inline_export")
    def test_export_xlsx_sync_rejected_when_export_already_in_progress(
        self, mock_plan, mock_build, mock_acquire
    ):
        """Dashboard API: the synchronous path honors the same per-user+dashboard
        lock as the queued one, so one user cannot run two exports at once."""
        mock_acquire.return_value.run.side_effect = LockAlreadyHeldException("held")
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()

        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
        )

        assert rv.status_code == 202
        assert "already in progress" in rv.data.decode("utf-8")
        mock_plan.assert_not_called()
        mock_build.assert_not_called()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    @patch("superset.dashboards.api.build_workbook")
    def test_export_xlsx_sync_serves_guest_sessions(self, mock_build):
        """Dashboard API: an embedded guest, who has no email to be notified at,
        gets the direct download, built under the guest user so its token's
        RLS rules apply."""
        mock_build.side_effect = self._write_stub_workbook
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()
        embedded = EmbeddedDashboardDAO.upsert_for_dashboard(
            dashboard, ["superset.example"]
        )
        db.session.commit()
        public_role = security_manager.get_public_role()
        export_permission = security_manager.find_permission_view_menu(
            "can_export", "Dashboard"
        )
        assert public_role is not None
        assert export_permission is not None
        permission_added = export_permission not in public_role.permissions
        if permission_added:
            security_manager.add_permission_role(public_role, export_permission)

        try:
            token = security_manager.create_guest_access_token(
                {"username": "xlsx_guest"},
                [
                    {
                        "type": GuestTokenResourceType.DASHBOARD,
                        "id": str(embedded.uuid),
                    }
                ],
                [],
            )

            with self.client as client:
                rv = client.post(
                    f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
                    json={"active_data_mask": {}},
                    headers={
                        current_app.config["GUEST_TOKEN_HEADER_NAME"]: token.decode(
                            "utf-8"
                        )
                        if isinstance(token, bytes)
                        else token
                    },
                )
                assert isinstance(g.user, GuestUser)

            assert rv.status_code == 200
            mock_build.assert_called_once()
            assert isinstance(mock_build.call_args.args[5], GuestUser)
        finally:
            if permission_added:
                security_manager.del_permission_role(public_role, export_permission)

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {}})
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    @patch("superset.dashboards.api.build_workbook")
    def test_export_xlsx_sync_refuses_revoked_guest_token(self, mock_build):
        """Dashboard API: a guest token revoked for its embedded dashboard never
        runs a direct download as that guest. The request-time guest loader
        applies the same revocation check the queued task re-runs, so both
        paths agree. The request falls back to the anonymous principal, whose
        outcome depends on the Public role (the guest role in this config), so
        the test pins the identity rather than a status code."""
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()
        embedded = EmbeddedDashboardDAO.upsert_for_dashboard(
            dashboard, ["superset.example"]
        )
        db.session.commit()
        public_role = security_manager.get_public_role()
        export_permission = security_manager.find_permission_view_menu(
            "can_export", "Dashboard"
        )
        assert public_role is not None
        assert export_permission is not None
        permission_added = export_permission not in public_role.permissions
        if permission_added:
            security_manager.add_permission_role(public_role, export_permission)

        try:
            token = security_manager.create_guest_access_token(
                {"username": "xlsx_guest"},
                [
                    {
                        "type": GuestTokenResourceType.DASHBOARD,
                        "id": str(embedded.uuid),
                    }
                ],
                [],
            )
            # Cut off every token issued before a point after this one's iat.
            embedded.guest_token_revoked_before = int(now_epoch()) + 60
            db.session.commit()

            with self.client as client:
                client.post(
                    f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
                    json={"active_data_mask": {}},
                    headers={
                        current_app.config["GUEST_TOKEN_HEADER_NAME"]: token.decode(
                            "utf-8"
                        )
                        if isinstance(token, bytes)
                        else token
                    },
                )
                assert not isinstance(g.user, GuestUser)

            assert not any(
                isinstance(call.args[5], GuestUser)
                for call in mock_build.call_args_list
            )
        finally:
            embedded.guest_token_revoked_before = None
            db.session.commit()
            if permission_added:
                security_manager.del_permission_role(public_role, export_permission)

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {"bucket": "exports", "backend": MagicMock()}})
    @with_feature_flags(
        ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True,
        ENABLE_DASHBOARD_DOWNLOAD_WEBDRIVER_SCREENSHOT=True,
    )
    @patch("superset.dashboards.api.get_user_id")
    @patch("superset.dashboards.api.export_dashboard_excel")
    def test_export_xlsx_images_403_without_user_id(self, mock_task, mock_user_id):
        """Dashboard API: ``mode=images`` is rejected for guest and anonymous
        sessions (no user id, same predicate the UI hides the option on); the
        webdriver cannot render without a real user identity."""
        mock_user_id.return_value = None
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()
        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}, "mode": "images"},
        )
        assert rv.status_code == 403
        mock_task.apply_async.assert_not_called()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @with_config({"EXPORT_STORAGE": {"bucket": "exports", "backend": MagicMock()}})
    @patch("superset.dashboards.api.AcquireDistributedLock")
    @patch("superset.dashboards.api.export_dashboard_excel")
    @patch("superset.dashboards.api.g")
    @patch("superset.dashboards.api.get_user_id")
    def test_export_xlsx_guest_enqueues_with_token_and_no_user_id(
        self, mock_user_id, mock_g, mock_task, mock_acquire
    ):
        """Dashboard API: a guest-token request enqueues the task with
        ``user_id=None`` plus the token payload, and takes a token-derived lock
        slot (not 0) -- the API-to-worker handoff the guest fix depends on."""
        token = {"user": {}, "resources": [], "rls_rules": []}
        mock_user_id.return_value = None
        mock_g.user.guest_token = token
        self.login(ADMIN_USERNAME)
        dashboard = db.session.query(Dashboard).filter_by(slug="world_health").first()
        rv = self.client.post(
            f"api/v1/dashboard/{dashboard.id}/export_xlsx/",
            json={"active_data_mask": {}},
        )
        assert rv.status_code == 202
        _, kwargs = mock_task.apply_async.call_args
        assert kwargs["kwargs"]["user_id"] is None
        assert kwargs["kwargs"]["guest_token"] == token
        from superset.tasks.export_dashboard_excel import guest_lock_slot

        (_, lock_params), _ = mock_acquire.call_args
        assert lock_params == {
            "user_id": guest_lock_slot(token),
            "dashboard_id": dashboard.id,
        }
        assert lock_params["user_id"] != 0

    def test_export_xlsx_status_running(self):
        """Dashboard API: a job a worker has started reports ``running``,
        distinguishable from a queued job's ``pending``."""
        from superset.dashboards.excel_export.download_link import (
            mark_export_running,
        )

        job_id = uuid.uuid4()
        # No explicit commit: the status write must commit itself, or polling
        # web pods never see what the worker wrote mid-task.
        mark_export_running(job_id, datetime.now() + timedelta(hours=1))
        db.session.remove()
        self.login(ADMIN_USERNAME)

        rv = self.client.get(f"/api/v1/dashboard/export_xlsx/status/{job_id}/")

        assert rv.status_code == 200
        assert rv.json == {"status": "running"}

    def test_export_xlsx_status_reports_error_when_backend_unset(self):
        """Status must not report ready when the backend was cleared after
        upload: download_xlsx would 501, so the frontend must not claim the
        file is downloading."""
        from superset.dashboards.excel_export.download_link import (
            create_download_link,
        )

        job_id = uuid.uuid4()
        create_download_link(
            job_id,
            "exports",
            "dashboard-exports/1/job.xlsx",
            datetime.now() + timedelta(hours=1),
            backend="superset.utils.s3.S3ExportStorage",
        )
        db.session.commit()
        self.login(ADMIN_USERNAME)
        original_storage_config = current_app.config["EXPORT_STORAGE"]
        current_app.config["EXPORT_STORAGE"] = {"backend": None}
        try:
            rv = self.client.get(f"/api/v1/dashboard/export_xlsx/status/{job_id}/")
        finally:
            current_app.config["EXPORT_STORAGE"] = original_storage_config
        assert rv.status_code == 200
        assert rv.json["status"] == "error"

    def test_export_xlsx_status_reports_error_when_backend_changed(self):
        """Dashboard API: status never reports ready for a link the download
        endpoint will refuse after a storage-backend migration."""
        from superset.dashboards.excel_export.download_link import (
            create_download_link,
        )

        job_id = uuid.uuid4()
        create_download_link(
            job_id,
            "exports",
            "dashboard-exports/1/job.xlsx",
            datetime.now() + timedelta(hours=1),
            backend="superset.utils.s3.S3ExportStorage",
        )
        db.session.commit()
        self.login(ADMIN_USERNAME)
        original_storage_config = current_app.config["EXPORT_STORAGE"]
        current_app.config["EXPORT_STORAGE"] = {"backend": MagicMock()}
        try:
            rv = self.client.get(f"/api/v1/dashboard/export_xlsx/status/{job_id}/")
        finally:
            current_app.config["EXPORT_STORAGE"] = original_storage_config
        assert rv.status_code == 200
        assert rv.json["status"] == "error"

    def test_download_xlsx_410_when_storage_backend_changed(self):
        """Dashboard API: a link uploaded by one storage backend is not signed
        by a different one (the URL would point at the wrong provider); the
        link expires cleanly instead."""
        from superset.dashboards.excel_export.download_link import (
            create_download_link,
        )

        job_id = uuid.uuid4()
        create_download_link(
            job_id,
            "exports",
            "dashboard-exports/1/job.xlsx",
            datetime.now() + timedelta(hours=1),
            backend="superset.utils.s3.S3ExportStorage",
        )
        db.session.commit()
        mock_storage = MagicMock()
        original_storage_config = current_app.config["EXPORT_STORAGE"]
        current_app.config["EXPORT_STORAGE"] = {"backend": mock_storage}
        try:
            rv = self.client.get(f"/api/v1/dashboard/export_xlsx/download/{job_id}/")
        finally:
            current_app.config["EXPORT_STORAGE"] = original_storage_config
        assert rv.status_code == 410
        mock_storage.download.assert_not_called()

    def test_download_xlsx_redirects_for_legacy_record_without_backend(self):
        """Dashboard API: link records written before the backend was tracked
        still resolve, streamed by the configured backend."""
        from superset.dashboards.excel_export.download_link import (
            _sweep_and_upsert,
            STATUS_READY,
        )

        job_id = uuid.uuid4()
        _sweep_and_upsert(
            job_id,
            {
                "status": STATUS_READY,
                "bucket": "exports",
                "key": "dashboard-exports/1/job.xlsx",
            },
            datetime.now() + timedelta(hours=1),
        )
        db.session.commit()
        mock_storage = MagicMock()
        mock_storage.download.return_value = (9, iter([b"PK-legacy"]))
        original_storage_config = current_app.config["EXPORT_STORAGE"]
        current_app.config["EXPORT_STORAGE"] = {"backend": mock_storage}
        try:
            rv = self.client.get(f"/api/v1/dashboard/export_xlsx/download/{job_id}/")
        finally:
            current_app.config["EXPORT_STORAGE"] = original_storage_config
        assert rv.status_code == 200
        assert rv.data == b"PK-legacy"

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_embedded_dashboards(self):
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dashboard/world_health/embedded"

        # initial get should return 404
        resp = self.get_assert_metric(uri, "get_embedded")
        assert resp.status_code == 404

        # post succeeds and returns value
        allowed_domains = ["test.example", "embedded.example"]
        resp = self.post_assert_metric(
            uri,
            {"allowed_domains": allowed_domains},
            "set_embedded",
        )
        assert resp.status_code == 200
        result = json.loads(resp.data.decode("utf-8"))["result"]
        assert result["uuid"] is not None
        assert result["uuid"] != ""
        assert result["allowed_domains"] == allowed_domains

        # get returns value
        resp = self.get_assert_metric(uri, "get_embedded")
        assert resp.status_code == 200
        result = json.loads(resp.data.decode("utf-8"))["result"]
        assert result["uuid"] is not None
        assert result["uuid"] != ""
        assert result["allowed_domains"] == allowed_domains

        # save uuid for later
        original_uuid = result["uuid"]

        # put succeeds and returns value
        resp = self.post_assert_metric(uri, {"allowed_domains": []}, "set_embedded")
        assert resp.status_code == 200
        result = json.loads(resp.data.decode("utf-8"))["result"]
        assert resp.status_code == 200
        assert result["uuid"] is not None
        assert result["uuid"] != ""
        assert result["allowed_domains"] == []

        # get returns changed value
        resp = self.get_assert_metric(uri, "get_embedded")
        assert resp.status_code == 200
        result = json.loads(resp.data.decode("utf-8"))["result"]
        assert result["uuid"] == original_uuid
        assert result["allowed_domains"] == []

        # delete succeeds
        resp = self.delete_assert_metric(uri, "delete_embedded")
        assert resp.status_code == 200

        # get returns 404
        resp = self.get_assert_metric(uri, "get_embedded")
        assert resp.status_code == 404

    def test_set_embedded_requires_editorship(self):
        """
        Dashboard API: setting the embedded config requires editorship

        ``can_set_embedded`` is admin-only in the stock roles, but an
        operator can grant it to a custom role. Holding the permission must
        not be enough to change the embedded configuration (allowed
        domains) of a dashboard the user can merely view: deleting the
        embedded config already requires editorship, and setting it is at
        least as sensitive.
        """
        admin = self.get_user(ADMIN_USERNAME)
        alpha = self.get_user(ALPHA_USERNAME)
        # Published dashboard edited by admin only; alpha can view it but
        # is not an editor.
        dashboard = self.insert_dashboard(
            "embedded editorship",
            "embedded-editorship",
            [admin.id],
            published=True,
        )
        uri = f"api/v1/dashboard/{dashboard.id}/embedded"

        # Simulate a custom role explicitly granted can_set_embedded.
        alpha_role = security_manager.find_role("Alpha")
        pvm = security_manager.add_permission_view_menu("can_set_embedded", "Dashboard")
        alpha_role.permissions.append(pvm)
        db.session.commit()
        try:
            self.login(ALPHA_USERNAME)
            # Alpha can view the dashboard, so the 403 below comes from the
            # editorship check rather than from dashboard access.
            resp = self.get_assert_metric(f"api/v1/dashboard/{dashboard.id}", "get")
            assert resp.status_code == 200

            resp = self.post_assert_metric(
                uri,
                {"allowed_domains": ["other.example.com"]},
                "set_embedded",
            )
            assert resp.status_code == 403

            # The embedded config must be untouched.
            self.login(ADMIN_USERNAME)
            resp = self.get_assert_metric(uri, "get_embedded")
            assert resp.status_code == 404

            # An editor holding the permission can still set it.
            dashboard = db.session.query(Dashboard).filter_by(id=dashboard.id).one()
            alpha_subject = (
                db.session.query(Subject)
                .filter_by(user_id=alpha.id, type=SubjectType.USER)
                .one()
            )
            dashboard.editors.append(alpha_subject)
            db.session.commit()

            self.login(ALPHA_USERNAME)
            resp = self.post_assert_metric(
                uri,
                {"allowed_domains": ["embedded.example"]},
                "set_embedded",
            )
            assert resp.status_code == 200
            result = json.loads(resp.data.decode("utf-8"))["result"]
            assert result["allowed_domains"] == ["embedded.example"]
        finally:
            alpha_role.permissions.remove(pvm)
            dashboard = (
                db.session.query(Dashboard).filter_by(id=dashboard.id).one_or_none()
            )
            if dashboard is not None:
                db.session.delete(dashboard)
            db.session.commit()

    @pytest.mark.usefixtures("create_created_by_gamma_dashboards")
    def test_gets_created_by_user_dashboards_filter(self):
        expected_models = (
            db.session.query(Dashboard)
            .filter(Dashboard.created_by_fk.isnot(None))
            .all()
        )

        arguments = {
            "filters": [
                {"col": "created_by", "opr": "dashboard_has_created_by", "value": True}
            ],
            "keys": ["none"],
            "columns": ["dashboard_title"],
        }
        self.login(ADMIN_USERNAME)

        uri = f"api/v1/dashboard/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == len(expected_models)

    def test_gets_not_created_by_user_dashboards_filter(self):
        dashboard = self.insert_dashboard("title", "slug", [])  # noqa: F541
        expected_models = (
            db.session.query(Dashboard).filter(Dashboard.created_by_fk.is_(None)).all()
        )

        arguments = {
            "filters": [
                {"col": "created_by", "opr": "dashboard_has_created_by", "value": False}
            ],
            "keys": ["none"],
            "columns": ["dashboard_title"],
        }
        self.login(ADMIN_USERNAME)

        uri = f"api/v1/dashboard/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == len(expected_models)
        db.session.delete(dashboard)
        db.session.commit()

    @parameterized.expand(
        [
            ("malformed", True),
            ("malformed", False),
            ("unicode_digit", True),
            ("nonmember", True),
        ]
    )
    def test_copy_dashboard_layout_error_returns_422_without_writes(
        self, failure: str, duplicate_slices: bool
    ) -> None:
        """Refuse invalid copies accurately and roll back any cloned assets."""
        from superset.connectors.sqla.models import SqlaTable

        admin: User = self.get_user(ADMIN_USERNAME)
        dashboard: Dashboard = self.insert_dashboard(
            "copy-error-source", None, [admin.id]
        )
        dataset_id: int = (
            db.session.query(SqlaTable.id).order_by(SqlaTable.id).first()[0]
        )
        member: Slice = self.insert_chart("copy-error-member", [admin.id], dataset_id)
        other: Slice = self.insert_chart("copy-error-other", [admin.id], dataset_id)
        dashboard.slices = [member, other]
        bad_id: int | str = other.id if failure == "nonmember" else "unreadable"
        if failure == "unicode_digit":
            bad_id = "²"
        positions: dict[str, Any] = {
            "CHART-member": {
                "id": "CHART-member",
                "type": "CHART",
                "meta": {"chartId": member.id, "width": 4, "height": 50},
            },
            "CHART-bad": {
                "id": "CHART-bad",
                "type": "CHART",
                "meta": {"chartId": bad_id, "width": 4, "height": 50},
            },
        }
        dashboard.position_json = json.dumps(positions)
        db.session.commit()
        if failure == "nonmember":
            # Chart Properties can remove membership without rewriting layout.
            other.dashboards.remove(dashboard)
            db.session.commit()
        source_layout: str = dashboard.position_json
        source_members: set[int] = {chart.id for chart in dashboard.slices}
        chart_count: int = db.session.query(Slice).count()
        dashboard_count: int = db.session.query(Dashboard).count()
        self.login(ADMIN_USERNAME)
        try:
            response: TestResponse = self.client.post(
                f"/api/v1/dashboard/{dashboard.id}/copy/",
                json={
                    "dashboard_title": "copy-error-result",
                    "duplicate_slices": duplicate_slices,
                    "json_metadata": json.dumps({"positions": positions}),
                },
            )
            assert response.status_code == 422, response.data
            assert b"CHART-bad" in response.data
            if failure == "nonmember":
                assert b"outside the dashboard's membership" in response.data
                assert b"without a usable chartId" not in response.data
            else:
                assert b"without a usable chartId" in response.data
            db.session.expire_all()
            assert dashboard.position_json == source_layout
            assert {chart.id for chart in dashboard.slices} == source_members
            assert db.session.query(Slice).count() == chart_count
            assert db.session.query(Dashboard).count() == dashboard_count
        finally:
            db.session.rollback()
            db.session.delete(dashboard)
            db.session.delete(member)
            db.session.delete(other)
            db.session.commit()

    @parameterized.expand([(True, False), (False, False), (True, True), (False, True)])
    def test_copy_dashboard_layout_without_current_charts(
        self, keep_first: bool, duplicate_slices: bool
    ) -> None:
        """Copy a layout that omits charts the source has, as a version fork does."""
        from superset.connectors.sqla.models import SqlaTable

        admin: User = self.get_user(ADMIN_USERNAME)
        dataset_id: int = (
            db.session.query(SqlaTable.id).order_by(SqlaTable.id).first()[0]
        )
        first: Slice = self.insert_chart("copy-subset-first", [admin.id], dataset_id)
        second: Slice = self.insert_chart("copy-subset-second", [admin.id], dataset_id)
        dashboard: Dashboard = self.insert_dashboard(
            "copy-subset-source", None, [admin.id], slices=[first, second]
        )
        source_members: set[int] = {first.id, second.id}
        positions: dict[str, Any] = (
            {
                "CHART-first": {
                    "id": "CHART-first",
                    "type": "CHART",
                    "meta": {"chartId": first.id, "width": 4, "height": 50},
                }
            }
            if keep_first
            else {}
        )
        chart_count: int = db.session.query(Slice).count()
        orphan_count: int = (
            db.session.query(Slice).filter(~Slice.dashboards.any()).count()
        )
        self.login(ADMIN_USERNAME)
        copied_id: int | None = None
        try:
            response: TestResponse = self.client.post(
                f"/api/v1/dashboard/{dashboard.id}/copy/",
                json={
                    "dashboard_title": "copy-subset-result",
                    "duplicate_slices": duplicate_slices,
                    "json_metadata": json.dumps({"positions": positions}),
                },
            )
            assert response.status_code == 200, response.data
            copied_id = response.json["result"]["id"]
            db.session.expire_all()
            copied: Dashboard = db.session.get(Dashboard, copied_id)
            expected: set[str] = {"copy-subset-first"} if keep_first else set()
            assert {chart.slice_name for chart in copied.slices} == expected
            assert {chart.id for chart in dashboard.slices} == source_members
            assert db.session.query(Slice).count() == chart_count + (
                len(expected) if duplicate_slices else 0
            )
            assert (
                db.session.query(Slice).filter(~Slice.dashboards.any()).count()
                == orphan_count
            )
        finally:
            db.session.rollback()
            if copied_id is not None:
                db.session.delete(db.session.get(Dashboard, copied_id))
            db.session.delete(dashboard)
            # Clones carry the source names, including ones the layout left out.
            chart: Slice
            for chart in db.session.query(Slice).filter(
                Slice.slice_name.in_(["copy-subset-first", "copy-subset-second"])
            ):
                db.session.delete(chart)
            db.session.commit()

    @contextmanager
    def _layout_access_fixture(self) -> Iterator[dict[str, int]]:
        """A dashboard Gamma edits, whose member chart Gamma cannot read,
        plus a chart Gamma owns, an unrelated chart Gamma cannot read, a
        chart Gamma reads through a granted dataset but does not edit, a
        viewer-restricted chart on that dataset, and an archived member."""
        from superset.connectors.sqla.models import SqlaTable
        from superset.models.helpers import skip_visibility_filter

        admin: User = self.get_user(ADMIN_USERNAME)
        gamma: User = self.get_user(GAMMA_USERNAME)
        datasets: list[SqlaTable] = (
            db.session.query(SqlaTable).order_by(SqlaTable.id).limit(2).all()
        )
        dataset_id: int = datasets[0].id
        granted: SqlaTable = datasets[1]
        self.grant_role_access_to_table(granted, "Gamma")
        readable: Slice = self.insert_chart(
            "layout-access-readable", [admin.id], granted.id
        )
        restricted: Slice = self.insert_chart(
            "layout-access-restricted", [admin.id], granted.id
        )
        restricted.viewers = [
            db.session.query(Subject)
            .filter_by(user_id=admin.id, type=SubjectType.USER)
            .one()
        ]
        member: Slice = self.insert_chart(
            "layout-access-member", [admin.id], dataset_id
        )
        archived: Slice = self.insert_chart(
            "layout-access-archived", [admin.id], dataset_id
        )
        own: Slice = self.insert_chart("layout-access-own", [gamma.id], dataset_id)
        foreign: Slice = self.insert_chart(
            "layout-access-foreign", [admin.id], dataset_id
        )
        dashboard: Dashboard = self.insert_dashboard(
            "layout-access", None, [gamma.id], slices=[member, archived]
        )
        ids: dict[str, int] = {
            "dashboard": dashboard.id,
            "member": member.id,
            "archived": archived.id,
            "own": own.id,
            "foreign": foreign.id,
            "readable": readable.id,
            "restricted": restricted.id,
        }
        archived.deleted_at = datetime.now()
        db.session.commit()
        try:
            yield ids
        finally:
            db.session.rollback()
            self.revoke_role_access_to_table("Gamma", granted)
            with skip_visibility_filter(db.session, Slice):
                for dash in db.session.query(Dashboard).filter(
                    Dashboard.dashboard_title.like("layout-access%")
                ):
                    db.session.delete(dash)
                for chart in db.session.query(Slice).filter(
                    Slice.slice_name.like("layout-access-%")
                ):
                    db.session.delete(chart)
            db.session.commit()

    @staticmethod
    def _chart_layout(*chart_ids: int) -> dict[str, Any]:
        return {
            f"CHART-{chart_id}": {
                "id": f"CHART-{chart_id}",
                "type": "CHART",
                "children": [],
                "meta": {"chartId": chart_id, "width": 4, "height": 50},
            }
            for chart_id in chart_ids
        }

    def _stored_layout(self, dashboard_id: int) -> dict[str, Any]:
        db.session.expire_all()
        return json.loads(db.session.get(Dashboard, dashboard_id).position_json)

    def _assert_missing_chart_slot(
        self, dashboard_id: int, chart_id: int, slot: str | None = None
    ) -> None:
        """The slot for *chart_id* holds the missing-chart placeholder."""
        node: dict[str, Any] = self._stored_layout(dashboard_id)[
            slot or f"CHART-{chart_id}"
        ]
        assert node["type"] == "MARKDOWN"
        assert node["meta"] == {
            "width": 4,
            "height": 50,
            "code": MISSING_CHART_PLACEHOLDER,
        }

    @parameterized.expand(
        [
            ("existing_and_own", ("member", "archived", "own"), None),
            ("readable_not_edited", ("member", "archived", "readable"), None),
            ("unreadable_new_chart", ("member", "archived", "foreign"), "foreign"),
            ("restricted_viewers", ("member", "archived", "restricted"), "restricted"),
        ]
    )
    def test_update_dashboard_layout_chart_access(
        self, case: str, layout: tuple[str, ...], unlinked: str | None
    ) -> None:
        """PUT links a layout chart only if it is already a member or the
        caller can read it; a tile for any other chart becomes the
        missing-chart placeholder."""
        with self._layout_access_fixture() as ids:
            self.login(GAMMA_USERNAME)
            positions: dict[str, Any] = self._chart_layout(*(ids[k] for k in layout))
            rv: TestResponse = self.client.put(
                f"/api/v1/dashboard/{ids['dashboard']}",
                json={"json_metadata": json.dumps({"positions": positions})},
            )
            assert rv.status_code == 200, rv.data
            assert self._member_names(ids) == set(layout) - {unlinked}
            if unlinked:
                self._assert_missing_chart_slot(ids["dashboard"], ids[unlinked])

    @parameterized.expand(
        [
            ("source_members", ("member", "archived"), 422, None),
            ("own_chart", ("own",), 200, None),
            ("readable_not_edited", ("readable",), 200, None),
            ("unreadable_new_chart", ("own", "foreign"), 200, "foreign"),
            ("restricted_viewers", ("own", "restricted"), 200, "restricted"),
            ("unreadable_source_and_new", ("member", "foreign"), 422, None),
        ]
    )
    def test_copy_dashboard_layout_chart_access(
        self,
        case: str,
        layout: tuple[str, ...],
        status: int,
        unlinked: str | None,
    ) -> None:
        """A copy links a layout chart only if the caller can read it. The copy
        is the caller's and keeps its charts, so a source chart the caller
        can't read refuses the copy; a tile for any other such chart becomes
        the missing-chart placeholder."""
        with self._layout_access_fixture() as ids:
            self.login(GAMMA_USERNAME)
            positions: dict[str, Any] = self._chart_layout(*(ids[k] for k in layout))
            rv: TestResponse = self.client.post(
                f"/api/v1/dashboard/{ids['dashboard']}/copy/",
                json={
                    "dashboard_title": "layout-access-copy",
                    "json_metadata": json.dumps({"positions": positions}),
                },
            )
            assert rv.status_code == status, rv.data
            assert self._member_names(ids) == {"member", "archived"}
            if status != 200:
                assert rv.json["message"]["json_metadata"] == [
                    "The layout references charts that are not available: "
                    f"{ids['member']}"
                ]
                assert (
                    db.session.query(Dashboard)
                    .filter(Dashboard.dashboard_title == "layout-access-copy")
                    .count()
                    == 0
                )
                return
            copied_ids: dict[str, int] = {**ids, "dashboard": rv.json["result"]["id"]}
            assert self._member_names(copied_ids) == set(layout) - {unlinked}
            if unlinked:
                self._assert_missing_chart_slot(copied_ids["dashboard"], ids[unlinked])

    @patch.object(UpdateDashboardCommand, "_send_deactivated_report_email")
    def test_update_dashboard_malformed_layout_rejects_before_side_effects(
        self, send_email: MagicMock
    ) -> None:
        """PUT refuses a malformed layout chart node before it deactivates the
        reports on a removed tab or native filter, or emails their owners."""
        with self._layout_access_fixture() as ids:
            dashboard: Dashboard = db.session.get(Dashboard, ids["dashboard"])
            stored_metadata: str = json.dumps(
                {"native_filter_configuration": [{"id": "NATIVE_FILTER-kept"}]}
            )
            stored_position: str = json.dumps(
                {
                    "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["TABS"]},
                    "TABS": {"id": "TABS", "type": "TABS", "children": ["TAB-kept"]},
                    "TAB-kept": {"id": "TAB-kept", "type": "TAB", "children": []},
                }
            )
            dashboard.json_metadata = stored_metadata
            dashboard.position_json = stored_position
            report: ReportSchedule = ReportSchedule(
                type=ReportScheduleType.REPORT,
                name="layout-access-report",
                crontab="0 9 * * *",
                dashboard=dashboard,
                extra=json.dumps(
                    {
                        "dashboard": {
                            "activeTabs": ["TAB-kept"],
                            "nativeFilters": [{"nativeFilterId": "NATIVE_FILTER-kept"}],
                        }
                    }
                ),
            )
            db.session.add(report)
            db.session.commit()
            report_id: int = report.id
            try:
                self.login(GAMMA_USERNAME)
                positions: dict[str, Any] = self._chart_layout(
                    ids["member"], ids["archived"]
                )
                positions["CHART-malformed"] = {
                    "id": "CHART-malformed",
                    "type": "CHART",
                    "children": [],
                    "meta": {"chartId": "not-a-chart", "width": 4, "height": 50},
                }
                rv: TestResponse = self.client.put(
                    f"/api/v1/dashboard/{ids['dashboard']}",
                    json={
                        "position_json": json.dumps(positions),
                        "json_metadata": json.dumps(
                            {"positions": positions, "native_filter_configuration": []}
                        ),
                    },
                )
                assert rv.status_code == 422, rv.data
                assert rv.json["message"]["json_metadata"] == [
                    "position_json CHART node(s) without a usable chartId: "
                    "CHART-malformed"
                ]
                send_email.assert_not_called()
                assert self._member_names(ids) == {"member", "archived"}
                dashboard = db.session.get(Dashboard, ids["dashboard"])
                assert dashboard.json_metadata == stored_metadata
                assert dashboard.position_json == stored_position
                assert db.session.get(ReportSchedule, report_id).active is True
            finally:
                db.session.rollback()
                db.session.delete(db.session.get(ReportSchedule, report_id))
                db.session.commit()

    @parameterized.expand(
        [
            ("own_chart", ("own",), None),
            ("readable_not_edited", ("readable",), None),
            ("unreadable_chart", ("own", "foreign"), "foreign"),
        ]
    )
    def test_create_dashboard_layout_chart_access(
        self, case: str, layout: tuple[str, ...], unlinked: str | None
    ) -> None:
        """POST links a layout chart only if the caller can read it; a tile
        for any other chart becomes the missing-chart placeholder."""
        with self._layout_access_fixture() as ids:
            self.login(GAMMA_USERNAME)
            positions: dict[str, Any] = self._chart_layout(*(ids[k] for k in layout))
            rv: TestResponse = self.client.post(
                "/api/v1/dashboard/",
                json={
                    "dashboard_title": "layout-access-new",
                    "json_metadata": json.dumps({"positions": positions}),
                },
            )
            assert rv.status_code == 201, rv.data
            created_ids: dict[str, int] = {**ids, "dashboard": rv.json["id"]}
            assert self._member_names(created_ids) == set(layout) - {unlinked}
            if unlinked:
                self._assert_missing_chart_slot(created_ids["dashboard"], ids[unlinked])

    @parameterized.expand([("string", str), ("float", float)])
    def test_update_dashboard_layout_chart_access_coerced_ids(
        self, case: str, coerce: type
    ) -> None:
        """A foreign chart ID sent as a string or a float is left unlinked
        like an integer one, not refused as a malformed node."""
        with self._layout_access_fixture() as ids:
            self.login(GAMMA_USERNAME)
            positions: dict[str, Any] = self._chart_layout(
                ids["member"], ids["archived"]
            )
            positions["CHART-foreign"] = {
                "id": "CHART-foreign",
                "type": "CHART",
                "children": [],
                "meta": {"chartId": coerce(ids["foreign"]), "width": 4, "height": 50},
            }
            rv: TestResponse = self.client.put(
                f"/api/v1/dashboard/{ids['dashboard']}",
                json={"json_metadata": json.dumps({"positions": positions})},
            )
            assert rv.status_code == 200, rv.data
            assert self._member_names(ids) == {"member", "archived"}
            self._assert_missing_chart_slot(
                ids["dashboard"], ids["foreign"], "CHART-foreign"
            )

    @parameterized.expand(
        [
            ("unreadable_source", None, False, 422),
            ("readable_source", None, True, 200),
            ("unreadable_non_member", "foreign", True, 200),
            ("readable_non_member", "readable", True, 422),
        ]
    )
    def test_copy_dashboard_duplicate_slices_layout_chart_access(
        self,
        case: str,
        extra: str | None,
        source_readable: bool,
        status: int,
    ) -> None:
        """A copy with ``duplicate_slices`` clones a source chart only if the
        caller can read it: the caller edits every clone, so cloning a chart
        is a way to keep it. A tile for a chart outside the source is never
        cloned: if the caller cannot read the chart it becomes the
        missing-chart placeholder, and if they can the copy is refused with
        HTTP 422.
        """
        with self._layout_access_fixture() as ids:
            self.login(GAMMA_USERNAME)
            positions: dict[str, Any] = self._chart_layout(
                ids["member"], *([ids[extra]] if extra else [])
            )
            can_access_chart = security_manager.can_access_chart
            with (
                patch(
                    "superset.daos.dashboard.security_manager.can_access_chart",
                    side_effect=lambda chart: (
                        chart.id == ids["member"] or can_access_chart(chart)
                    ),
                )
                if source_readable
                else nullcontext()
            ):
                rv: TestResponse = self.client.post(
                    f"/api/v1/dashboard/{ids['dashboard']}/copy/",
                    json={
                        "dashboard_title": "layout-access-copy",
                        "duplicate_slices": True,
                        "json_metadata": json.dumps({"positions": positions}),
                    },
                )
            assert rv.status_code == status, rv.data
            assert self._member_names(ids) == {"member", "archived"}
            if status != 200:
                if not source_readable:
                    assert rv.json["message"]["json_metadata"] == [
                        "The layout references charts that are not available: "
                        f"{ids['member']}"
                    ]
                assert (
                    db.session.query(Dashboard)
                    .filter(Dashboard.dashboard_title == "layout-access-copy")
                    .count()
                    == 0
                )
                return
            db.session.expire_all()
            copied: Dashboard = db.session.get(Dashboard, rv.json["result"]["id"])
            assert [chart.slice_name for chart in copied.slices] == [
                "layout-access-member"
            ]
            assert copied.slices[0].id != ids["member"]
            if extra:
                self._assert_missing_chart_slot(copied.id, ids[extra])

    def test_update_dashboard_layout_detached_chart(self) -> None:
        """A chart detached from the dashboard but still in its stored layout
        is a new chart to the next layout save.

        Only ``dashboard_slices`` rows count as membership, so the tile
        neither keeps the chart a member nor lets a save re-attach it: a
        caller who cannot read the chart saves the tile as the missing-chart
        placeholder, and a caller who can read it re-attaches it.
        """
        with self._layout_access_fixture() as ids:
            self.login(ADMIN_USERNAME)
            rv: TestResponse = self.client.put(
                f"/api/v1/chart/{ids['member']}", json={"dashboards": []}
            )
            assert rv.status_code == 200, rv.data
            assert self._member_names(ids) == {"archived"}

            stale: dict[str, Any] = {
                "json_metadata": json.dumps(
                    {"positions": self._chart_layout(ids["member"], ids["archived"])}
                )
            }
            self.logout()
            self.login(GAMMA_USERNAME)
            rv = self.client.put(f"/api/v1/dashboard/{ids['dashboard']}", json=stale)
            assert rv.status_code == 200, rv.data
            assert self._member_names(ids) == {"archived"}
            self._assert_missing_chart_slot(ids["dashboard"], ids["member"])

            self.logout()
            self.login(ADMIN_USERNAME)
            rv = self.client.put(f"/api/v1/dashboard/{ids['dashboard']}", json=stale)
            assert rv.status_code == 200, rv.data
            assert self._member_names(ids) == {"member", "archived"}

    def test_update_dashboard_layout_chart_access_keeps_archived_member(
        self,
    ) -> None:
        """An archived member that no layout slot represents is kept without
        passing the access check, while new charts are still checked."""
        with self._layout_access_fixture() as ids:
            self.login(GAMMA_USERNAME)
            rv: TestResponse = self.client.put(
                f"/api/v1/dashboard/{ids['dashboard']}",
                json={
                    "json_metadata": json.dumps(
                        {
                            "positions": self._chart_layout(
                                ids["member"], ids["readable"], ids["foreign"]
                            )
                        }
                    )
                },
            )
            assert rv.status_code == 200, rv.data
            assert self._member_names(ids) == {"member", "archived", "readable"}
            self._assert_missing_chart_slot(ids["dashboard"], ids["foreign"])

    def _save_layout(
        self, route: str, dashboard_id: int, positions: dict[str, Any]
    ) -> tuple[int, int | None]:
        """Save *positions* through *route*; return the status and the ID of
        the dashboard that holds the saved layout."""
        metadata: str = json.dumps({"positions": positions})
        rv: TestResponse
        if route == "put_metadata":
            rv = self.client.put(
                f"/api/v1/dashboard/{dashboard_id}", json={"json_metadata": metadata}
            )
            return rv.status_code, dashboard_id
        if route == "put_raw":
            rv = self.client.put(
                f"/api/v1/dashboard/{dashboard_id}",
                json={"position_json": json.dumps(positions)},
            )
            return rv.status_code, dashboard_id
        if route == "post":
            rv = self.client.post(
                "/api/v1/dashboard/",
                json={
                    "dashboard_title": "layout-access-parity",
                    "json_metadata": metadata,
                },
            )
            return rv.status_code, rv.json.get("id")
        rv = self.client.post(
            f"/api/v1/dashboard/{dashboard_id}/copy/",
            json={
                "dashboard_title": "layout-access-parity",
                "duplicate_slices": route == "copy_charts",
                "json_metadata": metadata,
            },
        )
        return rv.status_code, (rv.json.get("result") or {}).get("id")

    @parameterized.expand(
        [
            (route, unreadable)
            for route in ("put_metadata", "put_raw", "post", "copy", "copy_charts")
            for unreadable in ("foreign", "restricted")
        ]
    )
    def test_layout_save_unreadable_chart_matches_missing_chart(
        self, route: str, unreadable: str
    ) -> None:
        """Saving a tile for a chart the caller cannot read returns and
        stores exactly what saving a tile for a nonexistent chart does, on
        every route that saves a layout, so the save does not reveal that the
        chart exists."""
        with self._layout_access_fixture() as ids:
            # Far above any ID a save on this route can create (copies clone).
            missing_id: int = (
                db.session.query(func.max(Slice.id)).scalar() or 0
            ) + 100000
            self.login(GAMMA_USERNAME)
            outcomes: list[tuple[int, dict[str, Any], bool]] = []
            chart_id: int
            # A copy that carries the source's member, which the caller cannot
            # read, is refused outright, so the copy routes carry only the tile.
            kept: list[int] = [] if route.startswith("copy") else [ids["member"]]
            for chart_id in (ids[unreadable], missing_id):
                positions: dict[str, Any] = self._chart_layout(*kept)
                positions["CHART-stale"] = {
                    "id": "CHART-stale",
                    "type": "CHART",
                    "children": [],
                    "meta": {"chartId": chart_id, "width": 4, "height": 50},
                }
                status: int
                saved_id: int | None
                status, saved_id = self._save_layout(route, ids["dashboard"], positions)
                assert saved_id is not None, status
                linked: bool = (
                    db.session.query(dashboard_slices)
                    .filter(
                        dashboard_slices.c.dashboard_id == saved_id,
                        dashboard_slices.c.slice_id == chart_id,
                    )
                    .count()
                    > 0
                )
                outcomes.append(
                    (status, self._stored_layout(saved_id)["CHART-stale"], linked)
                )
            assert outcomes[0] == outcomes[1]
            assert outcomes[0][0] in (200, 201)
            assert outcomes[0][2] is False
            assert outcomes[0][1]["type"] == "MARKDOWN"
            assert outcomes[0][1]["meta"]["code"] == MISSING_CHART_PLACEHOLDER
            assert self._member_names(ids) == {"member", "archived"}

    @staticmethod
    def _member_names(ids: dict[str, int]) -> set[str]:
        """Fixture names of *ids*' dashboard's members, archived included."""
        names: dict[int, str] = {v: k for k, v in ids.items() if k != "dashboard"}
        db.session.expire_all()
        return {
            names[row[0]]
            for row in db.session.query(dashboard_slices.c.slice_id).filter(
                dashboard_slices.c.dashboard_id == ids["dashboard"]
            )
        }

    @parameterized.expand([("default", None), ("merge", False), ("replace", True)])
    def test_copy_dashboard_metadata_comes_from_snapshot(
        self, case: str, replace_metadata: bool | None
    ) -> None:
        """Only an explicit replacement opts out of source metadata inheritance."""
        from superset.connectors.sqla.models import SqlaTable

        admin: User = self.get_user(ADMIN_USERNAME)
        dataset_id: int = (
            db.session.query(SqlaTable.id).order_by(SqlaTable.id).first()[0]
        )
        first: Slice = self.insert_chart("snapshot-first", [admin.id], dataset_id)
        second: Slice = self.insert_chart("snapshot-second", [admin.id], dataset_id)
        dashboard: Dashboard = self.insert_dashboard(
            "snapshot-source", None, [admin.id], slices=[first, second]
        )
        dashboard.json_metadata = json.dumps(
            {"live_only": "absent from snapshot", "refresh_frequency": 900}
        )
        db.session.commit()
        source_metadata: str = dashboard.json_metadata
        self.login(ADMIN_USERNAME)
        copied_id: int | None = None
        try:
            response: TestResponse = self.client.post(
                f"/api/v1/dashboard/{dashboard.id}/copy/",
                json={
                    "dashboard_title": "snapshot-copy",
                    **(
                        {"replace_metadata": replace_metadata}
                        if replace_metadata is not None
                        else {}
                    ),
                    "json_metadata": json.dumps(
                        {
                            "positions": {
                                "CHART-first": {
                                    "type": "CHART",
                                    "meta": {"chartId": first.id},
                                }
                            },
                            "color_scheme": "supersetColors",
                            "expanded_slices": {
                                str(first.id): True,
                                str(second.id): True,
                            },
                            "timed_refresh_immune_slices": [first.id, second.id],
                            "chart_configuration": {
                                str(first.id): {"id": first.id},
                                str(second.id): {"id": second.id},
                            },
                        }
                    ),
                },
            )
            assert response.status_code == 200, response.data
            copied_id = response.json["result"]["id"]
            db.session.expire_all()
            copied: Dashboard = db.session.get(Dashboard, copied_id)
            metadata: dict[str, Any] = copied.params_dict
            assert ("live_only" not in metadata) is bool(replace_metadata)
            assert metadata["refresh_frequency"] == (0 if replace_metadata else 900)
            assert metadata["color_scheme"] == "supersetColors"
            assert metadata["expanded_slices"] == {str(first.id): True}
            assert metadata["timed_refresh_immune_slices"] == [first.id]
            assert metadata["chart_configuration"] == {str(first.id): {"id": first.id}}
            assert {chart.id for chart in copied.slices} == {first.id}
            assert dashboard.json_metadata == source_metadata
        finally:
            db.session.rollback()
            if copied_id is not None:
                db.session.delete(db.session.get(Dashboard, copied_id))
            db.session.delete(dashboard)
            db.session.delete(first)
            db.session.delete(second)
            db.session.commit()

    def test_copy_dashboard_logs_database_error(self) -> None:
        """A database error behind the generic copy 400 is logged with its cause."""
        admin: User = self.get_user(ADMIN_USERNAME)
        dashboard: Dashboard = self.insert_dashboard(
            "copy-log-source", None, [admin.id]
        )
        self.login(ADMIN_USERNAME)
        logger: MagicMock
        try:
            with (
                patch(
                    "superset.commands.dashboard.copy.DashboardDAO.copy_dashboard",
                    side_effect=StaleDataError("dashboard_slices row missing"),
                ),
                patch("superset.dashboards.api.logger") as logger,
            ):
                response: TestResponse = self.client.post(
                    f"/api/v1/dashboard/{dashboard.id}/copy/",
                    json={
                        "dashboard_title": "copy-log-result",
                        "json_metadata": json.dumps({"positions": {}}),
                    },
                )
            assert response.status_code == 400
            assert response.json == {"message": "Arguments are not correct"}
            logger.error.assert_called_once()
            assert logger.error.call_args.kwargs == {"exc_info": True}
        finally:
            db.session.delete(dashboard)
            db.session.commit()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_copy_dashboard(self):
        self.login(ADMIN_USERNAME)
        original_dash = (
            db.session.query(Dashboard).filter_by(slug="world_health").first()
        )

        data = {
            "dashboard_title": "copied dash",
            "css": "<css>",
            "duplicate_slices": False,
            "json_metadata": json.dumps(
                {
                    "positions": original_dash.position,
                    "color_namespace": "Color Namespace Test",
                    "color_scheme": "Color Scheme Test",
                }
            ),
        }
        pk = original_dash.id
        uri = f"api/v1/dashboard/{pk}/copy/"
        rv = self.client.post(uri, json=data)
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        assert response == {"result": {"id": ANY, "last_modified_time": ANY}}
        log = self.get_latest_log("DashboardRestApi.copy_dash")
        assert log.dashboard_id == pk

        dash = (
            db.session.query(Dashboard)
            .filter(Dashboard.id == response["result"]["id"])
            .one()
        )
        assert dash.id != original_dash.id
        assert len(dash.position) == len(original_dash.position)
        assert dash.dashboard_title == "copied dash"
        assert dash.css == "<css>"
        admin = security_manager.find_user("admin")
        admin_subject = (
            db.session.query(Subject)
            .filter_by(user_id=admin.id, type=SubjectType.USER)
            .first()
        )
        assert dash.editors == [admin_subject]
        self.assertCountEqual(dash.slices, original_dash.slices)  # noqa: PT009
        assert dash.params_dict["color_namespace"] == "Color Namespace Test"
        assert dash.params_dict["color_scheme"] == "Color Scheme Test"

        db.session.delete(dash)
        db.session.commit()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_copy_dashboard_duplicate_slices(self):
        self.login(ADMIN_USERNAME)
        original_dash = (
            db.session.query(Dashboard).filter_by(slug="world_health").first()
        )

        data = {
            "dashboard_title": "copied dash",
            "css": "<css>",
            "duplicate_slices": True,
            "json_metadata": json.dumps(
                {
                    "positions": original_dash.position,
                    "color_namespace": "Color Namespace Test",
                    "color_scheme": "Color Scheme Test",
                }
            ),
        }
        pk = original_dash.id
        uri = f"api/v1/dashboard/{pk}/copy/"
        rv = self.client.post(uri, json=data)
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        assert response == {"result": {"id": ANY, "last_modified_time": ANY}}

        dash = (
            db.session.query(Dashboard)
            .filter(Dashboard.id == response["result"]["id"])
            .one()
        )
        assert dash.id != original_dash.id
        assert len(dash.position) == len(original_dash.position)
        assert dash.dashboard_title == "copied dash"
        assert dash.css == "<css>"
        admin = security_manager.find_user("admin")
        admin_subject = (
            db.session.query(Subject)
            .filter_by(user_id=admin.id, type=SubjectType.USER)
            .first()
        )
        assert dash.editors == [admin_subject]
        assert dash.params_dict["color_namespace"] == "Color Namespace Test"
        assert dash.params_dict["color_scheme"] == "Color Scheme Test"
        assert len(dash.slices) == len(original_dash.slices)
        for original_slc in original_dash.slices:
            for slc in dash.slices:
                assert slc.id != original_slc.id

        for slc in dash.slices:
            db.session.delete(slc)

        db.session.delete(dash)
        db.session.commit()

    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_update_dashboard_add_tags_can_write_on_tag(self):
        """
        Validates a user with can write on tag permission can
        add tags while updating a dashboard
        """
        self.login(ADMIN_USERNAME)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        new_tag = db.session.query(Tag).filter(Tag.name == "second_tag").one()

        # get existing tag and add a new one
        new_tags = [tag.id for tag in dashboard.tags if tag.type == TagType.custom]
        new_tags.append(new_tag.id)
        update_payload = {"tags": new_tags}

        uri = f"api/v1/dashboard/{dashboard.id}"
        rv = self.put_assert_metric(uri, update_payload, "put")
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard.id)

        # Clean up system tags
        tag_list = [tag.id for tag in model.tags if tag.type == TagType.custom]
        assert sorted(tag_list) == sorted(new_tags)

    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_update_dashboard_remove_tags_can_write_on_tag(self):
        """
        Validates a user with can write on tag permission can
        remove tags while updating a dashboard
        """
        self.login(ADMIN_USERNAME)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )

        # get existing tag and add a new one
        new_tags = [tag.id for tag in dashboard.tags if tag.type == TagType.custom]
        new_tags.pop()

        update_payload = {"tags": new_tags}

        uri = f"api/v1/dashboard/{dashboard.id}"
        rv = self.put_assert_metric(uri, update_payload, "put")
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard.id)

        # Clean up system tags
        tag_list = [tag.id for tag in model.tags if tag.type == TagType.custom]
        assert tag_list == new_tags

    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_update_dashboard_add_tags_can_tag_on_dashboard(self):
        """
        Validates an editor with can tag on dashboard permission can
        add tags while updating a dashboard
        """
        self.login(GAMMA_USERNAME)
        write_tags_perm = security_manager.add_permission_view_menu("can_write", "Tag")
        gamma_role = security_manager.find_role("Gamma")
        security_manager.del_permission_role(gamma_role, write_tags_perm)
        assert "can tag on Dashboard" in str(gamma_role.permissions)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        new_tag = db.session.query(Tag).filter(Tag.name == "second_tag").one()

        # get existing tag and add a new one
        new_tags = [tag.id for tag in dashboard.tags if tag.type == TagType.custom]
        new_tags.append(new_tag.id)
        update_payload = {"tags": new_tags}

        uri = f"api/v1/dashboard/{dashboard.id}"
        rv = self.put_assert_metric(uri, update_payload, "put")
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard.id)

        # Clean up system tags
        tag_list = [tag.id for tag in model.tags if tag.type == TagType.custom]
        assert sorted(tag_list) == sorted(new_tags)

        security_manager.add_permission_role(gamma_role, write_tags_perm)

    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_update_dashboard_remove_tags_can_tag_on_dashboard(self):
        """
        Validates an editor with can tag on dashboard permission can
        remove tags from a dashboard
        """
        self.login(GAMMA_USERNAME)
        write_tags_perm = security_manager.add_permission_view_menu("can_write", "Tag")
        gamma_role = security_manager.find_role("Gamma")
        security_manager.del_permission_role(gamma_role, write_tags_perm)
        assert "can tag on Dashboard" in str(gamma_role.permissions)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )

        update_payload = {"tags": []}

        uri = f"api/v1/dashboard/{dashboard.id}"
        rv = self.put_assert_metric(uri, update_payload, "put")
        assert rv.status_code == 200
        model = db.session.query(Dashboard).get(dashboard.id)

        # Clean up system tags
        tag_list = [tag.id for tag in model.tags if tag.type == TagType.custom]
        assert tag_list == []

        security_manager.add_permission_role(gamma_role, write_tags_perm)

    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_update_dashboard_add_tags_missing_permission(self):
        """
        Validates an editor can't add tags to a dashboard if they don't
        have permission to it
        """
        self.login(GAMMA_USERNAME)
        write_tags_perm = security_manager.add_permission_view_menu("can_write", "Tag")
        tag_dashboards_perm = security_manager.add_permission_view_menu(
            "can_tag", "Dashboard"
        )
        gamma_role = security_manager.find_role("Gamma")
        security_manager.del_permission_role(gamma_role, write_tags_perm)
        security_manager.del_permission_role(gamma_role, tag_dashboards_perm)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        new_tag = db.session.query(Tag).filter(Tag.name == "second_tag").one()

        # get existing tag and add a new one
        new_tags = [tag.id for tag in dashboard.tags if tag.type == TagType.custom]
        new_tags.append(new_tag.id)
        update_payload = {"tags": new_tags}

        uri = f"api/v1/dashboard/{dashboard.id}"
        rv = self.put_assert_metric(uri, update_payload, "put")
        assert rv.status_code == 403
        assert (
            rv.json["message"]
            == "You do not have permission to manage tags on dashboards"
        )

        security_manager.add_permission_role(gamma_role, write_tags_perm)
        security_manager.add_permission_role(gamma_role, tag_dashboards_perm)

    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_update_dashboard_remove_tags_missing_permission(self):
        """
        Validates an editor can't remove tags from a dashboard if they don't
        have permission to it
        """
        self.login(GAMMA_USERNAME)
        write_tags_perm = security_manager.add_permission_view_menu("can_write", "Tag")
        tag_dashboards_perm = security_manager.add_permission_view_menu(
            "can_tag", "Dashboard"
        )
        gamma_role = security_manager.find_role("Gamma")
        security_manager.del_permission_role(gamma_role, write_tags_perm)
        security_manager.del_permission_role(gamma_role, tag_dashboards_perm)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )

        update_payload = {"tags": []}

        uri = f"api/v1/dashboard/{dashboard.id}"
        rv = self.put_assert_metric(uri, update_payload, "put")
        assert rv.status_code == 403
        assert (
            rv.json["message"]
            == "You do not have permission to manage tags on dashboards"
        )

        security_manager.add_permission_role(gamma_role, write_tags_perm)
        security_manager.add_permission_role(gamma_role, tag_dashboards_perm)

    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_update_dashboard_no_tag_changes(self):
        """
        Validates an editor without permission to change tags is able to
        update a dashboard when tags haven't changed
        """
        self.login(GAMMA_USERNAME)
        write_tags_perm = security_manager.add_permission_view_menu("can_write", "Tag")
        tag_dashboards_perm = security_manager.add_permission_view_menu(
            "can_tag", "Dashboard"
        )
        gamma_role = security_manager.find_role("Gamma")
        security_manager.del_permission_role(gamma_role, write_tags_perm)
        security_manager.del_permission_role(gamma_role, tag_dashboards_perm)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        existing_tags = [tag.id for tag in dashboard.tags if tag.type == TagType.custom]
        update_payload = {"tags": existing_tags}

        uri = f"api/v1/dashboard/{dashboard.id}"
        rv = self.put_assert_metric(uri, update_payload, "put")
        assert rv.status_code == 200

        security_manager.add_permission_role(gamma_role, write_tags_perm)
        security_manager.add_permission_role(gamma_role, tag_dashboards_perm)

    def _cache_screenshot(self, dashboard_id, payload=None, force=False):
        if payload is None:
            payload = {"dataMask": {}, "activeTabs": [], "anchor": "", "urlParams": []}
        uri = f"/api/v1/dashboard/{dashboard_id}/cache_dashboard_screenshot/"
        if force:
            uri = f"{uri}?q={rison.dumps({'force': True})}"
        return self.client.post(uri, json=payload)

    def _get_screenshot(self, dashboard_id, cache_key, download_format):
        uri = f"/api/v1/dashboard/{dashboard_id}/screenshot/{cache_key}/?download_format={download_format}"  # noqa: E501
        return self.client.get(uri)

    def _dashboard_digest(self, dashboard: Dashboard) -> str:
        # Resolve the digest under the requesting user: THUMBNAIL_EXECUTORS
        # defaults to CURRENT_USER, so the digest is only resolvable with a user
        # in context. Mirrors the chart screenshot tests. The read path binds a
        # served entry to the digest recomputed for the current request, so a
        # served payload must carry the requester's own digest.
        with override_user(self.get_user(ADMIN_USERNAME)):
            digest = dashboard.digest
        assert digest is not None
        return digest

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_screenshot_rejects_render_bound_to_another_digest(
        self, mock_get_from_cache_key
    ):
        """The cached entry is bound to the render key it was produced under. A
        dashboard's digest captures the rendering context, so an entry produced
        under one context carries a different digest than the same dashboard
        produced under another. The read path must refuse (404) an entry whose
        stored digest does not match the digest recomputed for the current
        request, consistent with the chart screenshot endpoint. The
        matching-digest path still serves (200)."""
        self.login(ADMIN_USERNAME)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        # The digest the current requester (admin) would compute for this
        # dashboard.
        requester_digest = self._dashboard_digest(dashboard)

        # An entry produced under a different render key: same dashboard (scope
        # matches), different digest.
        foreign_payload = ScreenshotCachePayload(
            b"render for a different key",
            scope=f"dashboard:{dashboard.id}",
            digest=f"{requester_digest}-different",
        )
        mock_get_from_cache_key.return_value = foreign_payload
        response = self._get_screenshot(dashboard.id, "some-cache-key", "png")
        assert response.status_code == 404
        assert response.data != b"render for a different key"
        # A finished entry under another digest never becomes servable, so the
        # response is terminal and pollers stop.
        assert response.json["extra"]["task_status"] == StatusValues.ERROR.value

        # An in-progress entry keeps its status: the worker stamps the current
        # digest when it renders, so polling must continue.
        foreign_payload.pending()
        foreign_payload.retain_image(b"render for a different key")
        response = self._get_screenshot(dashboard.id, "some-cache-key", "png")
        assert response.status_code == 404
        assert response.json["extra"]["task_status"] == StatusValues.PENDING.value

        # The same read path still serves an entry whose digest matches the
        # current request.
        own_payload = ScreenshotCachePayload(
            b"render for this key",
            scope=f"dashboard:{dashboard.id}",
            digest=requester_digest,
        )
        mock_get_from_cache_key.return_value = own_payload
        response = self._get_screenshot(dashboard.id, "some-cache-key", "png")
        assert response.status_code == 200
        assert response.data == b"render for this key"

    @parameterized.expand(
        [
            ("no_digest", None, True),
            ("other_digest", "-other", True),
            ("current_digest", "", False),
        ]
    )
    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_cache_screenshot_rerenders_finished_entry_with_other_digest(
        self, case: str, digest_suffix: str | None, expect_enqueue: bool
    ) -> None:
        """A finished entry whose digest differs from the current one (including
        entries written before the digest was recorded) cannot be served, so a
        force-less request enqueues a new generation instead of returning an
        image_url that 404s until the entry goes stale."""
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .one()
        )
        digest = (
            None
            if digest_suffix is None
            else self._dashboard_digest(dashboard) + digest_suffix
        )
        pointer = {"key": "prior-generation"}

        def publish(
            _request_key: str,
            cache_key: str,
            _scope: str,
            previous_cache_key: str | None,
        ) -> bool:
            if pointer["key"] != previous_cache_key:
                return False
            pointer["key"] = cache_key
            return True

        with (
            patch(
                "superset.utils.screenshots.DashboardScreenshot.cache",
                new_callable=SimpleCache,
            ) as cache,
            patch("superset.dashboards.api.DistributedLock"),
            patch(
                "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
                side_effect=lambda *_args: pointer["key"],
            ),
            patch(
                "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
                return_value="next-generation",
            ),
            patch(
                "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key",
                side_effect=publish,
            ),
            patch("superset.dashboards.api.cache_dashboard_screenshot") as task,
        ):
            cache.set(
                "prior-generation",
                ScreenshotCachePayload(
                    image=b"\x89PNG\r\n\x1a\nprior capture",
                    scope=f"dashboard:{dashboard.id}",
                    digest=digest,
                ).to_dict(),
            )
            response = self._cache_screenshot(dashboard.id)

            if expect_enqueue:
                assert response.status_code == 202
                assert response.json["cache_key"] == "next-generation"
                task.delay.assert_called_once()
                successor = ScreenshotCachePayload.from_dict(
                    cache.get("next-generation")
                )
                assert successor.is_in_progress()
                assert successor.to_dict()["image"] is None
            else:
                assert response.status_code == 200
                assert response.json["cache_key"] == "prior-generation"
                task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @with_config({"THUMBNAIL_COMPUTING_CACHE_TTL": 42})
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_cache_dashboard_screenshot_success(self):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        response = self._cache_screenshot(dashboard.id)
        assert response.status_code == 202
        assert response.json["task_timeout_seconds"] == 84

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
        return_value="new-cache-key",
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value=None,
    )
    def test_new_screenshot_stores_and_publishes_pending_before_enqueuing(
        self,
        mock_current_cache_key,
        mock_next_cache_key,
        mock_store_cache_payload,
        mock_set_current_cache_key,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        events = []
        mock_store_cache_payload.side_effect = lambda *_args: events.append("store")
        mock_cache_task.delay.side_effect = lambda **_kwargs: events.append("enqueue")

        def publish(*_args):
            events.append("publish")
            return True

        mock_set_current_cache_key.side_effect = publish

        response = self._cache_screenshot(dashboard.id)

        assert response.status_code == 202
        assert response.json["cache_key"] == "new-cache-key"
        assert response.json["task_status"] == "Pending"
        pending_payload = mock_store_cache_payload.call_args.args[1]
        assert pending_payload.get_status() == "Pending"
        assert pending_payload.get_scope() == f"dashboard:{dashboard.id}"
        mock_store_cache_payload.assert_called_once()
        mock_set_current_cache_key.assert_called_once()
        mock_cache_task.delay.assert_called_once()
        assert mock_cache_task.delay.call_args.kwargs["force"] is False
        assert events == ["store", "publish", "enqueue"]

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
        return_value="reserved-cache-key",
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_slow_enqueue_cannot_replace_a_newer_generation_pointer(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_next_cache_key,
        mock_store_cache_payload,
        mock_set_current_cache_key,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        scope = f"dashboard:{dashboard.id}"
        state = {"pointer": "old-cache-key"}
        payloads = {
            "old-cache-key": ScreenshotCachePayload(
                image=b"old image",
                scope=scope,
            ),
            "newer-cache-key": ScreenshotCachePayload(
                image=b"new image",
                scope=scope,
            ),
        }
        mock_current_cache_key.side_effect = lambda *_args: state["pointer"]
        mock_get_from_cache_key.side_effect = lambda cache_key, **_kwargs: payloads.get(
            cache_key
        )
        mock_store_cache_payload.side_effect = lambda cache_key, payload: (
            payloads.__setitem__(cache_key, payload)
        )

        def publish(_request_key, cache_key, _scope, _previous_cache_key):
            state["pointer"] = cache_key
            return True

        mock_set_current_cache_key.side_effect = publish
        # Simulate another producer publishing while this request is blocked in
        # broker I/O after its producer-lock lease would have expired.
        mock_cache_task.delay.side_effect = lambda **_kwargs: state.__setitem__(
            "pointer", "newer-cache-key"
        )

        response = self._cache_screenshot(dashboard.id, force=True)

        assert response.status_code == 202
        assert response.json["cache_key"] == "reserved-cache-key"
        assert state["pointer"] == "newer-cache-key"
        mock_set_current_cache_key.assert_called_once()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
        return_value="reserved-cache-key",
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_slow_pending_write_cannot_replace_a_newer_generation_pointer(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_next_cache_key,
        mock_store_cache_payload,
        mock_set_current_cache_key,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        scope = f"dashboard:{dashboard.id}"
        state = {"pointer": "old-cache-key"}
        payloads = {
            "old-cache-key": ScreenshotCachePayload(
                image=b"old image",
                scope=scope,
            ),
            "newer-cache-key": ScreenshotCachePayload(
                image=b"new image",
                scope=scope,
            ),
        }
        mock_current_cache_key.side_effect = lambda *_args: state["pointer"]
        mock_get_from_cache_key.side_effect = lambda cache_key, **_kwargs: payloads.get(
            cache_key
        )

        def slow_store(cache_key, payload):
            payloads[cache_key] = payload
            # This producer's lease expires while its Pending payload SET is
            # blocked. A successor publishes and completes before it resumes.
            state["pointer"] = "newer-cache-key"

        mock_store_cache_payload.side_effect = slow_store

        def publish(_request_key, cache_key, _scope, previous_cache_key):
            if state["pointer"] != previous_cache_key:
                return False
            state["pointer"] = cache_key
            return True

        mock_set_current_cache_key.side_effect = publish

        response = self._cache_screenshot(dashboard.id, force=True)

        assert response.status_code == 200
        assert response.json["cache_key"] == "newer-cache-key"
        assert response.json["task_status"] == "Updated"
        assert state["pointer"] == "newer-cache-key"
        mock_cache_task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
        return_value="new-cache-key",
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value=None,
    )
    def test_successful_enqueue_survives_producer_lock_release_failure(
        self,
        mock_current_cache_key,
        mock_next_cache_key,
        mock_store_cache_payload,
        mock_set_current_cache_key,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )

        @contextmanager
        def release_fails(**_kwargs: object) -> Iterator[None]:
            yield
            raise ReleaseDistributedLockFailedException("release failed")

        with patch("superset.dashboards.api.DistributedLock", release_fails):
            response = self._cache_screenshot(dashboard.id)

        assert response.status_code == 202
        assert response.json["cache_key"] == "new-cache-key"
        assert response.json["task_status"] == "Pending"
        mock_store_cache_payload.assert_called_once()
        mock_set_current_cache_key.assert_called_once()
        mock_cache_task.delay.assert_called_once()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
        return_value="replacement-cache-key",
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="active-cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_force_replaces_abandoned_in_progress_screenshot(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_next_cache_key,
        mock_store_cache_payload,
        mock_set_current_cache_key,
        mock_cache_task,
    ):
        from datetime import datetime, timedelta

        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            status=StatusValues.COMPUTING,
            timestamp=(datetime.now() - timedelta(seconds=2)).isoformat(),
            scope=f"dashboard:{dashboard.id}",
        )

        response = self._cache_screenshot(dashboard.id, force=True)

        assert response.status_code == 202
        assert response.json["cache_key"] == "replacement-cache-key"
        assert response.json["task_status"] == "Pending"
        mock_store_cache_payload.assert_called_once()
        mock_set_current_cache_key.assert_called_once()
        mock_cache_task.delay.assert_called_once()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
        side_effect=["generation-a", "generation-b"],
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_simultaneous_force_requests_share_fresh_generation(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_next_cache_key,
        mock_store_cache_payload,
        mock_set_current_cache_key,
        mock_cache_task,
    ):
        from datetime import datetime, timedelta

        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        scope = f"dashboard:{dashboard.id}"
        state: dict[str, str | None] = {"pointer": None}
        payloads: dict[str, ScreenshotCachePayload] = {}
        mock_current_cache_key.side_effect = lambda *_args: state["pointer"]
        mock_get_from_cache_key.side_effect = lambda cache_key, **_kwargs: payloads.get(
            cache_key
        )
        mock_store_cache_payload.side_effect = lambda cache_key, payload: (
            payloads.__setitem__(cache_key, payload)
        )

        def publish(_request_key, cache_key, _scope, previous_cache_key):
            if state["pointer"] != previous_cache_key:
                return False
            state["pointer"] = cache_key
            return True

        mock_set_current_cache_key.side_effect = publish

        first_response = self._cache_screenshot(dashboard.id, force=True)
        permalink_key = (
            first_response.json["dashboard_url"].rstrip("/").rsplit("/", 1)[-1]
        )
        second_response = self._cache_screenshot(
            dashboard.id,
            payload={"permalinkKey": permalink_key},
            force=True,
        )

        assert first_response.status_code == 202
        assert second_response.status_code == 200
        assert first_response.json["cache_key"] == "generation-a"
        assert second_response.json["cache_key"] == "generation-a"
        mock_cache_task.delay.assert_called_once()

        payloads["generation-a"] = ScreenshotCachePayload(
            status=StatusValues.PENDING,
            timestamp=(datetime.now() - timedelta(seconds=2)).isoformat(),
            scope=scope,
        )
        retry_response = self._cache_screenshot(
            dashboard.id,
            payload={"permalinkKey": permalink_key},
            force=True,
        )

        assert retry_response.status_code == 202
        assert retry_response.json["cache_key"] == "generation-b"
        assert retry_response.json["task_status"] == "Pending"
        assert mock_cache_task.delay.call_count == 2
        assert mock_next_cache_key.call_count == 2
        assert mock_store_cache_payload.call_count == 2
        assert mock_set_current_cache_key.call_count == 2

    @parameterized.expand(
        [
            ("pending", StatusValues.PENDING),
            ("computing", StatusValues.COMPUTING),
            ("error", StatusValues.ERROR),
        ]
    )
    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @with_config({"THUMBNAIL_UPDATED_CACHE_TTL": 300})
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_force_does_not_join_refresh_carrying_previous_image(
        self, case: str, refresh_status: StatusValues
    ) -> None:
        """Only forced requests replace generations carrying an older capture."""
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .one()
        )
        scope = f"dashboard:{dashboard.id}"
        old_image = b"\x89PNG\r\n\x1a\nprevious capture"
        pointer = {"key": "prior-generation"}

        def publish(
            _request_key: str,
            cache_key: str,
            _scope: str,
            previous_cache_key: str | None,
        ) -> bool:
            """Publish only when the observed generation remains current."""
            if pointer["key"] != previous_cache_key:
                return False
            pointer["key"] = cache_key
            return True

        with (
            freeze_time("2026-10-27T12:00:00"),
            patch(
                "superset.utils.screenshots.DashboardScreenshot.cache",
                new_callable=SimpleCache,
            ) as cache,
            patch("superset.dashboards.api.DistributedLock"),
            patch(
                "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
                side_effect=lambda *_args: pointer["key"],
            ),
            patch(
                "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
                side_effect=["refresh-generation", "forced-generation"],
            ),
            patch(
                "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key",
                side_effect=publish,
            ),
            patch("superset.dashboards.api.cache_dashboard_screenshot") as task,
        ):
            cache.set(
                "prior-generation",
                ScreenshotCachePayload(
                    image=old_image,
                    timestamp=(datetime.now() - timedelta(seconds=400)).isoformat(),
                    scope=scope,
                    digest=self._dashboard_digest(dashboard),
                ).to_dict(),
            )
            refresh = self._cache_screenshot(dashboard.id)
            assert refresh.status_code == 202
            permalink_key = refresh.json["dashboard_url"].rstrip("/").rsplit("/", 1)[-1]
            retained = ScreenshotCachePayload.from_dict(cache.get("refresh-generation"))
            retained.status = refresh_status
            cache.set("refresh-generation", retained.to_dict())
            retained_response = self.client.get(refresh.json["image_url"])
            assert retained_response.status_code == 200
            assert retained_response.data == old_image

            ordinary = self._cache_screenshot(
                dashboard.id, payload={"permalinkKey": permalink_key}, force=False
            )
            assert ordinary.status_code == 200
            assert ordinary.json["cache_key"] == refresh.json["cache_key"]
            assert ordinary.json["task_status"] == refresh_status.value
            ordinary_image = self.client.get(ordinary.json["image_url"])
            assert ordinary_image.status_code == 200
            assert ordinary_image.data == old_image
            task.delay.assert_called_once()

            forced = self._cache_screenshot(
                dashboard.id, payload={"permalinkKey": permalink_key}, force=True
            )
            forced_image = self.client.get(forced.json["image_url"])

            assert forced_image.status_code == 404
            assert forced.status_code == 202
            assert forced.json["cache_key"] == "forced-generation"
            assert cache.get("forced-generation")["image"] is None
            assert self.client.get(refresh.json["image_url"]).data == old_image
            assert task.delay.call_count == 2

            joined = self._cache_screenshot(
                dashboard.id, payload={"permalinkKey": permalink_key}, force=True
            )
            assert joined.status_code == 200
            assert joined.json["cache_key"] == "forced-generation"
            assert task.delay.call_count == 2

            completed = ScreenshotCachePayload.from_dict(cache.get("forced-generation"))
            new_image = b"\x89PNG\r\n\x1a\nreplacement capture"
            completed.update(new_image)
            cache.set("forced-generation", completed.to_dict())
            assert self.client.get(forced.json["image_url"]).data == new_image

    @parameterized.expand(
        [
            ("locked_pending", "locked", StatusValues.PENDING),
            ("locked_error", "locked", StatusValues.ERROR),
            ("cas_pending", "cas", StatusValues.PENDING),
            ("cas_error", "cas", StatusValues.ERROR),
            ("contended_pending", "contended", StatusValues.PENDING),
            ("contended_error", "contended", StatusValues.ERROR),
            ("cas_timeout", "cas_timeout", StatusValues.ERROR),
            ("contended_timeout", "contended_timeout", StatusValues.PENDING),
        ]
    )
    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_force_does_not_join_racing_generation_with_retained_image(
        self, case: str, race: str, winner_status: StatusValues
    ) -> None:
        """Each producer shortcut must reject a race winner carrying an older image."""
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .one()
        )
        scope = f"dashboard:{dashboard.id}"
        old_image = b"\x89PNG\r\n\x1a\nprevious capture"
        pointer = {"key": "prior-generation"}
        lock_attempts = 0
        publication_attempts = 0
        timed_out = race.endswith("timeout")

        @contextmanager
        def acquire_lock(**_kwargs: object) -> Iterator[None]:
            """Publish retained bytes before this producer reads under its lock."""
            nonlocal lock_attempts
            lock_attempts += 1
            if lock_attempts == 1 and race in (
                "locked",
                "contended",
                "contended_timeout",
            ):
                pointer["key"] = "racing-generation"
                if race.startswith("contended"):
                    raise LockAlreadyHeldException("another producer is publishing")
            yield

        def publish(
            _request_key: str,
            cache_key: str,
            _scope: str,
            previous_cache_key: str | None,
        ) -> bool:
            """Lose compare-and-set after another producer publishes a refresh."""
            nonlocal publication_attempts
            publication_attempts += 1
            if race.startswith("cas") and (publication_attempts == 1 or timed_out):
                pointer["key"] = "racing-generation"
                return False
            if pointer["key"] != previous_cache_key:
                return False
            pointer["key"] = cache_key
            return True

        with (
            patch(
                "superset.utils.screenshots.DashboardScreenshot.cache",
                new_callable=SimpleCache,
            ) as cache,
            patch("superset.dashboards.api.DistributedLock", acquire_lock),
            patch("superset.dashboards.api.time.sleep") as pause,
            patch(
                "superset.dashboards.api.time.monotonic",
                side_effect=[10.0, 11.1 if timed_out else 10.1],
            ),
            patch(
                "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
                side_effect=lambda *_args: pointer["key"],
            ),
            patch(
                "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
                side_effect=["reserved-generation", "forced-generation"],
            ),
            patch(
                "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key",
                side_effect=publish,
            ),
            patch("superset.dashboards.api.cache_dashboard_screenshot") as task,
        ):
            cache.set(
                "prior-generation",
                ScreenshotCachePayload(image=old_image, scope=scope).to_dict(),
            )
            winner = ScreenshotCachePayload(
                status=winner_status,
                scope=scope,
                digest=self._dashboard_digest(dashboard),
            )
            winner.retain_image(old_image)
            cache.set("racing-generation", winner.to_dict())

            response = self._cache_screenshot(dashboard.id, force=True)

            retained_response = self._get_screenshot(
                dashboard.id, "racing-generation", "png"
            )
            assert retained_response.status_code == 200
            assert retained_response.data == old_image
            if timed_out:
                assert response.status_code == 503
                assert "image_url" not in response.json
                task.delay.assert_not_called()
                assert lock_attempts == 1
                assert publication_attempts == (1 if race == "cas_timeout" else 0)
                pause.assert_not_called()
            else:
                assert response.status_code == 202
                assert response.json["cache_key"] != "racing-generation"
                assert response.json["task_status"] == "Pending"
                assert self.client.get(response.json["image_url"]).status_code == 404
                task.delay.assert_called_once()
                assert lock_attempts == (1 if race == "locked" else 2)
                assert publication_attempts == (2 if race == "cas" else 1)
                assert pause.call_count == (1 if race == "contended" else 0)

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="active-cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_force_times_out_on_held_lock_for_expired_generation(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_store_cache_payload,
        mock_cache_task,
    ):
        from datetime import datetime, timedelta

        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        scope = f"dashboard:{dashboard.id}"
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            status=StatusValues.PENDING,
            timestamp=(datetime.now() - timedelta(seconds=2)).isoformat(),
            scope=scope,
        )

        @contextmanager
        def lock_is_held(**_kwargs: object) -> Iterator[None]:
            raise LockAlreadyHeldException("producer active")
            yield

        with (
            patch("superset.dashboards.api.DistributedLock", lock_is_held),
            patch(
                "superset.dashboards.api.time.monotonic",
                side_effect=[10.0, 10.5, 11.0],
            ),
            patch("superset.dashboards.api.time.sleep") as mock_sleep,
        ):
            response = self._cache_screenshot(dashboard.id, force=True)

        assert response.status_code == 503
        mock_sleep.assert_called_once()
        mock_get_from_cache_key.assert_called_once()
        mock_store_cache_payload.assert_not_called()
        mock_cache_task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
        return_value="replacement-cache-key",
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="abandoned-cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_force_takes_over_generation_after_short_producer_lease_expires(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_next_cache_key,
        mock_store_cache_payload,
        mock_set_current_cache_key,
        mock_cache_task,
    ):
        from datetime import datetime, timedelta

        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            status=StatusValues.PENDING,
            timestamp=(datetime.now() - timedelta(seconds=1.5)).isoformat(),
            scope=f"dashboard:{dashboard.id}",
        )
        lock_attempts: list[dict[str, object]] = []

        @contextmanager
        def expiring_lock(**kwargs: object) -> Iterator[None]:
            lock_attempts.append(kwargs)
            if len(lock_attempts) == 1:
                raise LockAlreadyHeldException("producer lease still active")
            yield

        with (
            patch("superset.dashboards.api.DistributedLock", expiring_lock),
            patch(
                "superset.dashboards.api.time.monotonic",
                side_effect=[10.0, 10.5],
            ),
            patch("superset.dashboards.api.time.sleep") as mock_sleep,
        ):
            response = self._cache_screenshot(dashboard.id, force=True)

        assert response.status_code == 202
        assert response.json["cache_key"] == "replacement-cache-key"
        assert response.json["task_status"] == "Pending"
        mock_sleep.assert_called_once()
        assert len(lock_attempts) == 2
        assert all(attempt["ttl_seconds"] == 2 for attempt in lock_attempts)
        mock_next_cache_key.assert_called_once()
        mock_store_cache_payload.assert_called_once()
        mock_set_current_cache_key.assert_called_once()
        mock_cache_task.delay.assert_called_once()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_force_joins_replacement_published_while_waiting_for_producer_lock(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_store_cache_payload,
        mock_cache_task,
    ):
        from datetime import datetime, timedelta

        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        scope = f"dashboard:{dashboard.id}"
        mock_current_cache_key.side_effect = [
            "active-cache-key",
            "active-cache-key",
            "replacement-cache-key",
        ]
        mock_get_from_cache_key.side_effect = [
            ScreenshotCachePayload(
                status=StatusValues.PENDING,
                timestamp=(datetime.now() - timedelta(seconds=2)).isoformat(),
                scope=scope,
            ),
            ScreenshotCachePayload(status=StatusValues.PENDING, scope=scope),
        ]

        @contextmanager
        def lock_is_held(**_kwargs: object) -> Iterator[None]:
            raise LockAlreadyHeldException("producer active")
            yield

        with (
            patch("superset.dashboards.api.DistributedLock", lock_is_held),
            patch("superset.dashboards.api.time.monotonic", side_effect=[10.0, 10.5]),
            patch("superset.dashboards.api.time.sleep") as mock_sleep,
        ):
            response = self._cache_screenshot(dashboard.id, force=True)

        assert response.status_code == 200
        assert response.json["cache_key"] == "replacement-cache-key"
        assert response.json["task_status"] == "Pending"
        mock_sleep.assert_called_once()
        assert [call.args[0] for call in mock_get_from_cache_key.call_args_list] == [
            "active-cache-key",
            "replacement-cache-key",
        ]
        mock_store_cache_payload.assert_not_called()
        mock_cache_task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="wrong-scope-cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_force_does_not_join_wrong_scope_generation_on_lock_timeout(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_store_cache_payload,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            status=StatusValues.PENDING,
            scope="dashboard:999999",
        )

        @contextmanager
        def lock_is_held(**_kwargs: object) -> Iterator[None]:
            raise LockAlreadyHeldException("producer active")
            yield

        with (
            patch("superset.dashboards.api.DistributedLock", lock_is_held),
            patch("superset.dashboards.api.time.monotonic", side_effect=[10.0, 11.0]),
            patch("superset.dashboards.api.time.sleep") as mock_sleep,
        ):
            response = self._cache_screenshot(dashboard.id, force=True)

        assert response.status_code == 503
        mock_sleep.assert_not_called()
        mock_get_from_cache_key.assert_called_once_with(
            "wrong-scope-cache-key",
            raise_on_error=True,
        )
        mock_store_cache_payload.assert_not_called()
        mock_cache_task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_delayed_force_observes_generation_published_by_racing_request(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_store_cache_payload,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        scope = f"dashboard:{dashboard.id}"
        mock_current_cache_key.side_effect = ["old-cache-key", "new-cache-key"]
        mock_get_from_cache_key.side_effect = [
            ScreenshotCachePayload(image=b"old image", scope=scope),
            ScreenshotCachePayload(image=b"new image", scope=scope),
        ]

        response = self._cache_screenshot(dashboard.id, force=True)

        assert response.status_code == 200
        assert response.json["cache_key"] == "new-cache-key"
        assert response.json["task_status"] == "Updated"
        mock_store_cache_payload.assert_not_called()
        mock_cache_task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
        return_value="new-cache-key",
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="old-cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_force_uses_new_generation_without_invalidating_previous_url(
        self,
        mock_get_from_cache_key: MagicMock,
        mock_current_cache_key: MagicMock,
        mock_next_cache_key: MagicMock,
        mock_store_cache_payload: MagicMock,
        mock_set_current_cache_key: MagicMock,
        mock_cache_task: MagicMock,
    ) -> None:
        """A forced refresh starts imageless while its predecessor stays readable."""
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        old_image = b"\x89PNG\r\n\x1a\nfake image data"
        old_payload = ScreenshotCachePayload(
            image=old_image,
            scope=f"dashboard:{dashboard.id}",
            digest=self._dashboard_digest(dashboard),
        )
        assert old_payload.get_invalid_image_reason() is None
        mock_get_from_cache_key.return_value = old_payload

        response = self._cache_screenshot(dashboard.id, force=True)
        old_response = self._get_screenshot(
            dashboard.id,
            "old-cache-key",
            "png",
        )

        assert response.status_code == 202
        assert response.json["cache_key"] == "new-cache-key"
        assert response.json["task_status"] == "Pending"
        assert old_response.status_code == 200
        assert old_response.data == old_image
        mock_store_cache_payload.assert_called_once()
        successor = mock_store_cache_payload.call_args[0][1]
        assert successor.status == StatusValues.PENDING
        assert successor.to_dict()["image"] is None
        mock_cache_task.delay.assert_called_once()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
        return_value="failed-cache-key",
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value=None,
    )
    @patch("superset.dashboards.api.DashboardScreenshot.mark_cache_error_if_incomplete")
    def test_enqueue_failure_replaces_pending_with_error(
        self,
        mock_mark_cache_error,
        mock_current_cache_key,
        mock_next_cache_key,
        mock_store_cache_payload,
        mock_set_current_cache_key,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        mock_cache_task.delay.side_effect = RuntimeError("broker unavailable")
        stored_statuses = []
        mock_store_cache_payload.side_effect = lambda _cache_key, payload: (
            stored_statuses.append(payload.get_status())
        )

        response = self._cache_screenshot(dashboard.id)

        assert response.status_code == 500
        assert mock_store_cache_payload.call_count == 1
        assert stored_statuses == ["Pending"]
        mock_mark_cache_error.assert_called_once_with(
            "failed-cache-key",
            f"dashboard:{dashboard.id}",
        )
        mock_set_current_cache_key.assert_called_once()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_producer_lock_contention_observes_published_generation(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_store_cache_payload,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        scope = f"dashboard:{dashboard.id}"
        mock_current_cache_key.side_effect = ["old-cache-key", "new-cache-key"]
        mock_get_from_cache_key.side_effect = [
            ScreenshotCachePayload(image=b"old image", scope=scope),
            ScreenshotCachePayload(status=StatusValues.PENDING, scope=scope),
        ]

        @contextmanager
        def lock_is_held(**_kwargs: object) -> Iterator[None]:
            raise LockAlreadyHeldException("producer active")
            yield

        with patch("superset.dashboards.api.DistributedLock", lock_is_held):
            response = self._cache_screenshot(dashboard.id, force=True)

        assert response.status_code == 200
        assert response.json["cache_key"] == "new-cache-key"
        assert response.json["task_status"] == "Pending"
        mock_store_cache_payload.assert_not_called()
        mock_cache_task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_producer_lock_contention_polls_pointer_without_refetching_payload(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_store_cache_payload,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        scope = f"dashboard:{dashboard.id}"
        mock_current_cache_key.side_effect = [
            "old-cache-key",
            "old-cache-key",
            "new-cache-key",
        ]
        mock_get_from_cache_key.side_effect = [
            ScreenshotCachePayload(image=b"old image", scope=scope),
            ScreenshotCachePayload(status=StatusValues.PENDING, scope=scope),
        ]

        @contextmanager
        def lock_is_held(**_kwargs: object) -> Iterator[None]:
            raise LockAlreadyHeldException("producer active")
            yield

        with (
            patch("superset.dashboards.api.DistributedLock", lock_is_held),
            patch(
                "superset.dashboards.api.time.monotonic",
                side_effect=[10.0, 10.5],
            ),
            patch("superset.dashboards.api.time.sleep") as mock_sleep,
        ):
            response = self._cache_screenshot(dashboard.id, force=True)

        assert response.status_code == 200
        assert response.json["cache_key"] == "new-cache-key"
        assert response.json["task_status"] == "Pending"
        mock_sleep.assert_called_once()
        assert [call.args[0] for call in mock_get_from_cache_key.call_args_list] == [
            "old-cache-key",
            "new-cache-key",
        ]
        mock_store_cache_payload.assert_not_called()
        mock_cache_task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="old-cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_producer_lock_contention_timeout_returns_503_without_enqueuing(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_store_cache_payload,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            image=b"old image",
            scope=f"dashboard:{dashboard.id}",
        )

        @contextmanager
        def lock_is_held(**_kwargs: object) -> Iterator[None]:
            raise LockAlreadyHeldException("producer active")
            yield

        with (
            patch("superset.dashboards.api.DistributedLock", lock_is_held),
            patch("superset.dashboards.api.time.monotonic", side_effect=[10.0, 11.0]),
            patch("superset.dashboards.api.time.sleep") as mock_sleep,
        ):
            response = self._cache_screenshot(dashboard.id, force=True)

        assert response.status_code == 503
        mock_sleep.assert_not_called()
        mock_get_from_cache_key.assert_called_once_with(
            "old-cache-key",
            raise_on_error=True,
        )
        mock_store_cache_payload.assert_not_called()
        mock_cache_task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value=None,
    )
    def test_producer_lock_acquire_failure_returns_503_without_enqueuing(
        self,
        mock_current_cache_key,
        mock_store_cache_payload,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )

        @contextmanager
        def lock_acquire_fails(**_kwargs: object) -> Iterator[None]:
            raise AcquireDistributedLockFailedException("cache unavailable")
            yield

        with patch("superset.dashboards.api.DistributedLock", lock_acquire_fails):
            response = self._cache_screenshot(dashboard.id)

        assert response.status_code == 503
        mock_store_cache_payload.assert_not_called()
        mock_cache_task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
        return_value="new-cache-key",
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value=None,
    )
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    def test_cache_write_failure_returns_503_without_enqueuing(
        self,
        mock_store_cache_payload,
        mock_current_cache_key,
        mock_next_cache_key,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        mock_store_cache_payload.side_effect = ScreenshotCacheError("cache down")

        response = self._cache_screenshot(dashboard.id)

        assert response.status_code == 503
        mock_cache_task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key"
    )
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
        return_value="orphan-cache-key",
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value=None,
    )
    def test_generation_publication_failure_returns_503_without_enqueuing(
        self,
        mock_current_cache_key,
        mock_next_cache_key,
        mock_store_cache_payload,
        mock_set_current_cache_key,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        mock_set_current_cache_key.side_effect = ScreenshotCacheError("cache down")

        response = self._cache_screenshot(dashboard.id)

        assert response.status_code == 503
        mock_store_cache_payload.assert_called_once()
        mock_cache_task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key",
        return_value=False,
    )
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
        return_value="orphan-cache-key",
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value=None,
    )
    def test_generation_publication_loser_requires_readable_winner(
        self,
        mock_current_cache_key,
        mock_next_cache_key,
        mock_store_cache_payload,
        mock_set_current_cache_key,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )

        response = self._cache_screenshot(dashboard.id)

        assert response.status_code == 503
        mock_store_cache_payload.assert_called_once()
        mock_set_current_cache_key.assert_called_once()
        mock_cache_task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="cache-key",
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_from_cache_key",
        side_effect=ScreenshotCacheError("cache down"),
    )
    def test_cache_read_failure_returns_503_without_enqueuing(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )

        response = self._cache_screenshot(dashboard.id)

        assert response.status_code == 503
        mock_get_from_cache_key.assert_called_once_with(
            "cache-key",
            raise_on_error=True,
        )
        mock_cache_task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_cache_dashboard_screenshot_success_permalink_payload(self):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        # A permalink key must resolve (and access-check) to `dashboard.id` --
        # an arbitrary/unresolvable key is now rejected rather than accepted
        # verbatim.
        permalink_key = CreateDashboardPermalinkCommand(
            dashboard_id=str(dashboard.id),
            state={"dataMask": {}, "activeTabs": [], "anchor": "", "urlParams": []},
        ).run()
        response = self._cache_screenshot(dashboard.id, {"permalinkKey": permalink_key})
        assert response.status_code == 202

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_cache_dashboard_screenshot_rejects_unresolvable_permalink(self):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        response = self._cache_screenshot(dashboard.id, {"permalinkKey": "1234"})
        assert response.status_code == 404

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures(
        "load_world_bank_dashboard_with_slices",
        "load_birth_names_dashboard_with_slices",
    )
    def test_cache_dashboard_screenshot_rejects_permalink_for_other_dashboard(self):
        """
        A permalink key that resolves to a *different* dashboard than `pk` must
        be rejected -- otherwise a caller with access to `pk` could pass a
        permalink key for a dashboard they don't have access to and have it
        rendered by the (potentially more-privileged) screenshot executor.
        """
        self.login(ADMIN_USERNAME)
        dashboard_a_id, dashboard_b_id = get_dashboards_ids(["world_health", "births"])
        permalink_key = CreateDashboardPermalinkCommand(
            dashboard_id=str(dashboard_b_id),
            state={"dataMask": {}, "activeTabs": [], "anchor": "", "urlParams": []},
        ).run()
        response = self._cache_screenshot(
            dashboard_a_id, {"permalinkKey": permalink_key}
        )
        assert response.status_code == 403

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_cache_dashboard_screenshot_dashboard_validation(self):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        invalid_payload = {
            "dataMask": ["should be a dict"],
            "activeTabs": "should be a list",
            "anchor": 1,
            "urlParams": "should be a list",
        }
        response = self._cache_screenshot(dashboard.id, invalid_payload)
        assert response.status_code == 400

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    def test_cache_dashboard_screenshot_dashboard_not_found(self):
        self.login(ADMIN_USERNAME)
        non_existent_id = 999
        response = self._cache_screenshot(non_existent_id)
        assert response.status_code == 404

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @with_config({"THUMBNAIL_UPDATED_CACHE_TTL": 300})
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key",
        return_value=True,
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_cache_dashboard_screenshot_recomputes_stale_updated(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_set_current_cache_key,
        mock_cache_task,
    ):
        """A force-less request whose cached UPDATED entry is older than
        THUMBNAIL_UPDATED_CACHE_TTL -- but still valid and correctly scoped --
        must reschedule the Celery task. This exercises the endpoint's
        ``check_updated_staleness=screenshot_obj.supports_updated_staleness``
        wiring (True only for dashboards); dropping that argument makes the
        endpoint serve the stale entry (200) instead, failing this test.

        ``get_current_api_generation_cache_key`` must be mocked to a resolvable
        pointer: without it the request has no prior generation, so the endpoint
        takes the ordinary first-render/cache-miss branch (also a 202) and the
        stale-payload assertion below would pass even if the staleness wiring were
        reverted."""
        from datetime import datetime, timedelta

        self.login(ADMIN_USERNAME)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        # A valid, correctly-scoped UPDATED entry, but 400s old against a 300s TTL.
        stale_timestamp = (datetime.now() - timedelta(seconds=400)).isoformat()
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            b"\x89PNG\r\n\x1a\nfake image data",
            scope=f"dashboard:{dashboard.id}",
            timestamp=stale_timestamp,
        )

        cache_resp = self._cache_screenshot(dashboard.id)

        assert cache_resp.status_code == 202
        mock_cache_task.delay.assert_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @with_config({"THUMBNAIL_UPDATED_CACHE_TTL": 300})
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key",
        return_value=True,
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_cache_dashboard_screenshot_worker_clock_ahead_serves_updated(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_set_current_cache_key,
        mock_store_cache_payload,
        mock_cache_task,
    ):
        """A worker whose naive clock runs an hour ahead of the web host (e.g. a
        different TZ) stamps a just-rendered UPDATED generation an hour in the
        future. A force-less request must serve it (200) rather than treat the
        future timestamp as stale: otherwise every request rotates a generation
        (202) whose re-render writes another future timestamp, so a client
        polling for ``Updated`` never converges and each poll costs a render."""
        from datetime import datetime, timedelta

        self.login(ADMIN_USERNAME)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        # A valid, correctly-scoped UPDATED entry stamped by a worker 1h ahead,
        # a skew larger than the 300s TTL.
        worker_ahead_timestamp = (datetime.now() + timedelta(hours=1)).isoformat()
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            b"\x89PNG\r\n\x1a\nfake image data",
            scope=f"dashboard:{dashboard.id}",
            timestamp=worker_ahead_timestamp,
            digest=self._dashboard_digest(dashboard),
        )

        cache_resp = self._cache_screenshot(dashboard.id)

        assert cache_resp.status_code == 200
        assert cache_resp.json["cache_key"] == "cache-key"
        assert cache_resp.json["task_status"] == "Updated"
        mock_cache_task.delay.assert_not_called()
        mock_set_current_cache_key.assert_not_called()
        mock_store_cache_payload.assert_not_called()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @with_config({"THUMBNAIL_UPDATED_CACHE_TTL": 300})
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key",
        return_value=True,
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_cache_dashboard_screenshot_stale_refresh_retains_last_good_image(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_set_current_cache_key,
        mock_store_cache_payload,
        mock_cache_task,
    ):
        """A force-less staleness refresh must not publish an imageless successor
        generation. The new generation carries the prior valid capture, so the
        read path keeps serving it while the refresh renders and a failed render
        retains it (ERROR keeps the image) instead of 404ing ``image_url``. The
        successor stays in progress (so concurrent producers coalesce) and the
        worker's force-less ``should_trigger_task`` still recomputes it.

        Reverting the carry-over leaves the successor imageless, so
        ``get_image()`` below raises and the test fails."""
        from datetime import datetime, timedelta

        self.login(ADMIN_USERNAME)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        retained_image = b"\x89PNG\r\n\x1a\nfake image data"
        # A valid, correctly-scoped UPDATED entry, but 400s old against a 300s TTL.
        stale_timestamp = (datetime.now() - timedelta(seconds=400)).isoformat()
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            retained_image,
            scope=f"dashboard:{dashboard.id}",
            timestamp=stale_timestamp,
            digest=self._dashboard_digest(dashboard),
        )

        cache_resp = self._cache_screenshot(dashboard.id)

        assert cache_resp.status_code == 202
        mock_cache_task.delay.assert_called_once()

        # The successor generation persisted for the worker carries the last-good
        # image, stays in progress (so producers coalesce) and stays triggerable
        # (so the worker still re-renders).
        assert mock_store_cache_payload.called
        successor = mock_store_cache_payload.call_args[0][1]
        assert successor.get_invalid_image_reason() is None
        # Load-bearing assertion: reverting the carry-over leaves the successor
        # imageless, so get_image() raises here. The in-progress/triggerable
        # assertions below also hold for an imageless PENDING successor, so they
        # guard against retain_image wrongly flipping status -- not the carry.
        assert successor.get_image().read() == retained_image
        assert successor.is_in_progress()
        assert successor.should_trigger_task(
            force=False,
            expected_scope=f"dashboard:{dashboard.id}",
            check_updated_staleness=True,
        ), "successor must remain triggerable so the worker re-renders"

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @with_config({"THUMBNAIL_UPDATED_CACHE_TTL": 300})
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch("superset.dashboards.api.DashboardScreenshot.store_cache_payload")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key",
        return_value=True,
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_cache_dashboard_screenshot_retry_rotation_retains_last_good_image(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_set_current_cache_key,
        mock_store_cache_payload,
        mock_cache_task,
    ):
        """After a staleness refresh fails, the last-good image must survive the
        retry that rotates to a fresh generation. The predecessor is now ERROR
        (not UPDATED) but still carries valid, scope-matching bytes past the
        error-cache TTL, so the force-less retry both re-triggers and carries the
        image onto the new successor -- image_url keeps serving it instead of
        404ing. Gating the carry on ``is_updated()`` would drop it here."""
        from datetime import datetime, timedelta

        self.login(ADMIN_USERNAME)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        retained_image = b"\x89PNG\r\n\x1a\nfake image data"
        # A retained, valid, correctly-scoped image whose generation is in ERROR
        # backoff and 2 days old -- past the 1-day THUMBNAIL_ERROR_CACHE_TTL, so a
        # force-less request re-triggers via the expired-ERROR branch.
        stale_timestamp = (datetime.now() - timedelta(days=2)).isoformat()
        errored = ScreenshotCachePayload(
            retained_image,
            scope=f"dashboard:{dashboard.id}",
            timestamp=stale_timestamp,
            digest=self._dashboard_digest(dashboard),
        )
        errored.status = StatusValues.ERROR
        mock_get_from_cache_key.return_value = errored

        cache_resp = self._cache_screenshot(dashboard.id)

        assert cache_resp.status_code == 202
        mock_cache_task.delay.assert_called_once()

        assert mock_store_cache_payload.called
        successor = mock_store_cache_payload.call_args[0][1]
        # Load-bearing: an is_updated()-gated carry would leave this imageless and
        # get_image() would raise.
        assert successor.get_image().read() == retained_image
        assert successor.is_in_progress()

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @with_config(
        {
            "THUMBNAIL_UPDATED_CACHE_TTL": int(timedelta(days=7).total_seconds()),
            "THUMBNAIL_COMPUTING_CACHE_TTL": 360,
        }
    )
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_cache_dashboard_screenshot_pointer_outlives_updated_ttl(self) -> None:
        """With the default 7-day backend timeout and TTL, a force-less request
        for a stale capture must still resolve the request pointer and carry the
        capture forward. The pointer is written at publication, before the worker
        stamps the capture, so a pointer expiring with the backend timeout alone
        lapses first: the request then publishes an imageless generation and
        ``image_url`` 404s while the object store still holds the capture."""

        class ObjectStoreCache(SimpleCache):
            """Advertises a 7-day default timeout but never evicts, like S3."""

            def __init__(self) -> None:
                super().__init__(default_timeout=int(timedelta(days=7).total_seconds()))
                # flask_caching.Cache exposes its backend as ``cache``.
                self.cache = self

            def _normalize_timeout(self, timeout: Any) -> int:
                return 0

        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .one()
        )
        image = b"\x89PNG\r\n\x1a\nretained capture"
        published_at = datetime(2026, 10, 27, 12, 0, 0)
        cache = ObjectStoreCache()

        with (
            patch("superset.utils.screenshots.DashboardScreenshot.cache", cache),
            patch("superset.dashboards.api.cache_dashboard_screenshot") as task,
        ):
            with freeze_time(published_at):
                first = self._cache_screenshot(dashboard.id)
            assert first.status_code == 202
            first_key = first.json["cache_key"]
            permalink_key = first.json["dashboard_url"].rstrip("/").rsplit("/", 1)[-1]

            with freeze_time(published_at + timedelta(seconds=30)):
                rendered = ScreenshotCachePayload.from_dict(cache.get(first_key))
                rendered.update(image)
                cache.set(first_key, rendered.to_dict())

            with freeze_time(published_at + timedelta(days=8)):
                refresh = self._cache_screenshot(
                    dashboard.id, payload={"permalinkKey": permalink_key}
                )
                refresh_image = self.client.get(refresh.json["image_url"])

        assert refresh.status_code == 202
        assert refresh.json["cache_key"] != first_key
        assert refresh.json["task_status"] == "Pending"
        assert task.delay.call_count == 2
        assert task.delay.call_args.kwargs["cache_key"] == refresh.json["cache_key"]
        # Load-bearing: once the pointer lapses, the refresh is imageless and 404s.
        assert refresh_image.status_code == 200
        assert refresh_image.data == image

    @parameterized.expand(
        [
            ("wrong_scope", "dashboard:999999", b"\x89PNG\r\n\x1a\nprior capture"),
            ("missing_scope", None, b"\x89PNG\r\n\x1a\nprior capture"),
            ("missing_image", "matching", None),
            ("corrupt_image", "matching", b"not an image"),
        ]
    )
    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_cache_dashboard_screenshot_does_not_carry_unusable_predecessor(
        self,
        case: str,
        predecessor_scope: str | None,
        predecessor_image: bytes | None,
    ) -> None:
        """Refresh unusable predecessors without exposing their bytes on the new URL."""
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .one()
        )
        scope = f"dashboard:{dashboard.id}"
        predecessor = ScreenshotCachePayload(
            image=predecessor_image,
            status=StatusValues.UPDATED,
            scope=scope if predecessor_scope == "matching" else predecessor_scope,
        ).to_dict()

        with (
            patch(
                "superset.utils.screenshots.DashboardScreenshot.cache",
                new_callable=SimpleCache,
            ) as cache,
            patch(
                "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
                return_value="prior-generation",
            ),
            patch(
                "superset.dashboards.api.DashboardScreenshot.get_next_api_generation_cache_key",
                return_value="next-generation",
            ),
            patch(
                "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key",
                return_value=True,
            ),
            patch("superset.dashboards.api.cache_dashboard_screenshot") as cache_task,
        ):
            cache.set("prior-generation", predecessor)

            response = self._cache_screenshot(dashboard.id)

            assert response.status_code == 202, case
            assert response.json["cache_key"] == "next-generation"
            assert response.json["task_status"] == "Pending"
            image_response = self.client.get(response.json["image_url"])
            assert image_response.status_code == 404
            assert image_response.json["extra"]["task_status"] == "Pending"
            successor = cache.get("next-generation")
            assert successor["status"] == "Pending"
            assert successor["scope"] == scope
            assert successor["image"] is None
            assert cache.get("prior-generation") == predecessor
            cache_task.delay.assert_called_once()
            assert cache_task.delay.call_args.kwargs["cache_key"] == "next-generation"
            assert cache_task.delay.call_args.kwargs["force"] is False

    @with_feature_flags(THUMBNAILS=True)
    @with_config({"THUMBNAIL_UPDATED_CACHE_TTL": 300})
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_thumbnail")
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_thumbnail_does_not_recompute_stale_updated(
        self, mock_get_from_cache_key, mock_cache_task
    ):
        """The card-list thumbnail path must never opt into updated-staleness
        recompute. A force-less request whose cached UPDATED entry is older than
        THUMBNAIL_UPDATED_CACHE_TTL -- but still valid and correctly scoped --
        must be served straight from cache (200), not rescheduled.

        Higher stakes than the chart mirror: ``DashboardScreenshot.supports_
        updated_staleness`` is True, so were the card path to copy
        ``check_updated_staleness=screenshot_obj.supports_updated_staleness`` the
        stale entry would be rescheduled (202, no cached bytes). Because the card
        path calls ``should_trigger_task()`` with no kwarg, the assertions below
        hold and this pins that the flag is not propagated here."""
        from datetime import datetime, timedelta

        self.login(ADMIN_USERNAME)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        # A valid, correctly-scoped UPDATED entry, but 400s old against a 300s TTL.
        # Naive to match the cache's naive `datetime.now()` timestamps: a tz-aware
        # value here would either be read as future on a UTC-ahead host or raise
        # when subtracted from naive now().
        stale_timestamp = (datetime.now() - timedelta(seconds=400)).isoformat()
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            b"fake image data",
            scope=f"dashboard:{dashboard.id}",
            timestamp=stale_timestamp,
        )

        # Resolve the digest under the requesting user so the endpoint serves the
        # entry instead of redirecting to the canonical digest.
        with override_user(self.get_user(ADMIN_USERNAME)):
            digest = dashboard.digest

        rv = self.client.get(f"api/v1/dashboard/{dashboard.id}/thumbnail/{digest}/")

        assert rv.status_code == 200
        mock_cache_task.delay.assert_not_called()
        assert rv.data == b"fake image data"

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_screenshot_success_png(
        self, mock_get_from_cache_key, mock_current_cache_key, mock_cache_task
    ):
        """
        Validate screenshot returns png
        """
        self.login(ADMIN_USERNAME)
        mock_cache_task.return_value = None

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            b"fake image data",
            scope=f"dashboard:{dashboard.id}",
            digest=self._dashboard_digest(dashboard),
        )
        cache_resp = self._cache_screenshot(dashboard.id)
        assert cache_resp.status_code == 200
        cache_key = json.loads(cache_resp.data.decode("utf-8"))["cache_key"]

        response = self._get_screenshot(dashboard.id, cache_key, "png")
        assert response.status_code == 200
        assert response.mimetype == "image/png"
        assert response.data == b"fake image data"

        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            scope=f"dashboard:{dashboard.id}"
        )
        cache_resp = self._cache_screenshot(dashboard.id)
        assert cache_resp.status_code == 200

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch("superset.dashboards.api.build_pdf_from_screenshots")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_screenshot_success_pdf(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_build_pdf,
        mock_cache_task,
    ):
        """
        Validate screenshot can return pdf.
        """
        self.login(ADMIN_USERNAME)
        mock_cache_task.return_value = None
        mock_build_pdf.return_value = b"fake pdf data"

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            b"fake image data",
            scope=f"dashboard:{dashboard.id}",
            digest=self._dashboard_digest(dashboard),
        )
        cache_resp = self._cache_screenshot(dashboard.id)
        assert cache_resp.status_code == 200
        cache_key = json.loads(cache_resp.data.decode("utf-8"))["cache_key"]

        response = self._get_screenshot(dashboard.id, cache_key, "pdf")
        assert response.status_code == 200
        assert response.mimetype == "application/pdf"
        assert response.data == b"fake pdf data"

        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            scope=f"dashboard:{dashboard.id}"
        )
        cache_resp = self._cache_screenshot(dashboard.id)
        assert cache_resp.status_code == 200

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.set_current_api_generation_cache_key",
        return_value=True,
    )
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_screenshot_not_in_cache(
        self,
        mock_get_cache,
        mock_current_cache_key,
        mock_set_current_cache_key,
        mock_cache_task,
    ):
        self.login(ADMIN_USERNAME)
        mock_cache_task.return_value = None
        mock_get_cache.return_value = None

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        cache_resp = self._cache_screenshot(dashboard.id)
        assert cache_resp.status_code == 202
        cache_key = json.loads(cache_resp.data.decode("utf-8"))["cache_key"]

        response = self._get_screenshot(dashboard.id, cache_key, "pdf")
        assert response.status_code == 404

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_screenshot_error_response_exposes_terminal_task_status(
        self,
        mock_get_from_cache_key,
    ):
        self.login(ADMIN_USERNAME)
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            status=StatusValues.ERROR,
            scope=f"dashboard:{dashboard.id}",
        )

        response = self._get_screenshot(dashboard.id, "failed-cache-key", "png")

        assert response.status_code == 404
        assert response.json == {
            "extra": {"task_status": "Error"},
            "message": "Not found",
        }

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    def test_screenshot_dashboard_not_found(self):
        self.login(ADMIN_USERNAME)
        non_existent_id = 999
        response = self._get_screenshot(non_existent_id, "some_cache_key", "png")
        assert response.status_code == 404

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_screenshot_invalid_download_format(
        self, mock_get_from_cache_key, mock_current_cache_key, mock_cache_task
    ):
        self.login(ADMIN_USERNAME)
        mock_cache_task.return_value = None

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            b"fake png data", scope=f"dashboard:{dashboard.id}"
        )

        cache_resp = self._cache_screenshot(dashboard.id)
        assert cache_resp.status_code == 200
        cache_key = json.loads(cache_resp.data.decode("utf-8"))["cache_key"]

        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            scope=f"dashboard:{dashboard.id}"
        )
        cache_resp = self._cache_screenshot(dashboard.id)
        assert cache_resp.status_code == 200

        # Restore a valid, correctly-scoped payload so the request below
        # actually reaches the download_format validation instead of
        # failing the earlier cache-scope check.
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            b"fake png data", scope=f"dashboard:{dashboard.id}"
        )
        response = self._get_screenshot(dashboard.id, cache_key, "invalid")
        assert response.status_code == 404

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch("superset.dashboards.api.build_pdf_from_screenshots")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_screenshot_filename_in_header(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_build_pdf,
        mock_cache_task,
    ):
        """
        Dashboard API: Test that screenshot download includes proper filename in header
        """
        self.login(ADMIN_USERNAME)
        mock_cache_task.return_value = None
        mock_build_pdf.return_value = b"fake pdf data"

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            b"fake image data",
            scope=f"dashboard:{dashboard.id}",
            digest=self._dashboard_digest(dashboard),
        )

        cache_resp = self._cache_screenshot(dashboard.id)
        assert cache_resp.status_code == 200
        cache_key = json.loads(cache_resp.data.decode("utf-8"))["cache_key"]

        for format, mt in {"png": "image/png", "pdf": "application/pdf"}.items():
            response = self._get_screenshot(dashboard.id, cache_key, format)
            assert response.status_code == 200
            assert response.mimetype == mt
            assert (
                response.headers["Content-Disposition"]
                == f'attachment; filename="dash_with_tag.{format}"'
            )

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    @patch("superset.dashboards.api.cache_dashboard_screenshot")
    @patch("superset.dashboards.api.build_pdf_from_screenshots")
    @patch(
        "superset.dashboards.api.DashboardScreenshot.get_current_api_generation_cache_key",
        return_value="cache-key",
    )
    @patch("superset.dashboards.api.DashboardScreenshot.get_from_cache_key")
    def test_screenshot_filename_in_header_dashboard_with_no_title(
        self,
        mock_get_from_cache_key,
        mock_current_cache_key,
        mock_build_pdf,
        mock_cache_task,
    ):
        """
        Dashboard API: Test that filename in header for screenshot download defaults
        to screenshot if dashboard does not have a title.
        """
        self.login(ADMIN_USERNAME)
        mock_cache_task.return_value = None
        mock_build_pdf.return_value = b"fake pdf data"

        dashboard = Dashboard()
        db.session.add(dashboard)
        db.session.commit()
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            b"fake image data",
            scope=f"dashboard:{dashboard.id}",
            digest=self._dashboard_digest(dashboard),
        )

        cache_resp = self._cache_screenshot(dashboard.id)
        assert cache_resp.status_code == 200
        cache_key = json.loads(cache_resp.data.decode("utf-8"))["cache_key"]

        for format, mt in {"png": "image/png", "pdf": "application/pdf"}.items():
            response = self._get_screenshot(dashboard.id, cache_key, format)
            assert response.status_code == 200
            assert response.mimetype == mt
            assert (
                response.headers["Content-Disposition"]
                == f'attachment; filename="screenshot.{format}"'
            )

    @with_feature_flags(THUMBNAILS=False, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=True)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_cache_dashboard_screenshot_feature_thumbnails_ff_disabled(self):
        self.login(ADMIN_USERNAME)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )

        assert dashboard is not None

        response = self._cache_screenshot(dashboard.id)
        assert response.status_code == 404

    @with_feature_flags(THUMBNAILS=True, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=False)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_cache_dashboard_screenshot_feature_screenshot_ff_disabled(self):
        self.login(ADMIN_USERNAME)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )

        assert dashboard is not None

        response = self._cache_screenshot(dashboard.id)
        assert response.status_code == 404

    @with_feature_flags(THUMBNAILS=False, ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS=False)
    @pytest.mark.usefixtures("create_dashboard_with_tag")
    def test_cache_dashboard_screenshot_feature_both_ff_disabled(self):
        self.login(ADMIN_USERNAME)

        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.dashboard_title == "dash with tag")
            .first()
        )

        assert dashboard is not None

        response = self._cache_screenshot(dashboard.id)
        assert response.status_code == 404

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_put_dashboard_colors(self):
        """
        Dashboard API: Test updating dashboard colors
        """
        self.login(ADMIN_USERNAME)
        dashboard = Dashboard.get("world_health")

        colors = {
            "label_colors": {"Sales": "#FF0000", "Profit": "#00FF00"},
            "shared_label_colors": ["#0000FF", "#FFFF00"],
            "map_label_colors": {"Revenue": "#FFFFFF"},
            "color_scheme": "d3Category10",
        }

        uri = f"api/v1/dashboard/{dashboard.id}/colors"
        rv = self.client.put(uri, json=colors)
        assert rv.status_code == 200
        log = self.get_latest_log("DashboardRestApi.put_colors")
        assert log.dashboard_id == dashboard.id

        updated_dashboard = db.session.query(Dashboard).get(dashboard.id)
        updated_label_colors = json.loads(updated_dashboard.json_metadata).get(
            "label_colors"
        )
        updated_shared_label_colors = json.loads(updated_dashboard.json_metadata).get(
            "shared_label_colors"
        )
        updated_map_label_colors = json.loads(updated_dashboard.json_metadata).get(
            "map_label_colors"
        )
        updated_color_scheme = json.loads(updated_dashboard.json_metadata).get(
            "color_scheme"
        )

        assert updated_label_colors == colors["label_colors"]
        assert updated_shared_label_colors == colors["shared_label_colors"]
        assert updated_map_label_colors == colors["map_label_colors"]
        assert updated_color_scheme == colors["color_scheme"]

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_put_dashboard_colors_no_mark_updated(self):
        """
        Dashboard API: Test updating dashboard colors without marking the dashboard as updated
        """  # noqa: E501
        self.login(ADMIN_USERNAME)
        dashboard = Dashboard.get("world_health")

        colors = {"color_scheme": "d3Category10"}

        previous_changed_on = dashboard.changed_on
        uri = f"api/v1/dashboard/{dashboard.id}/colors?mark_updated=false"
        rv = self.client.put(uri, json=colors)
        assert rv.status_code == 200

        updated_dashboard = db.session.query(Dashboard).get(dashboard.id)
        updated_color_scheme = json.loads(updated_dashboard.json_metadata).get(
            "color_scheme"
        )

        assert updated_color_scheme == colors["color_scheme"]
        assert updated_dashboard.changed_on == previous_changed_on

    def test_put_dashboard_colors_not_found(self):
        """
        Dashboard API: Test updating colors for dashboard that does not exist
        """
        self.login(ADMIN_USERNAME)

        colors = {"label_colors": {"Sales": "#FF0000"}}

        invalid_id = self.get_nonexistent_numeric_id(Dashboard)
        uri = f"api/v1/dashboard/{invalid_id}/colors"
        rv = self.client.put(uri, json=colors)
        assert rv.status_code == 404

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_put_dashboard_colors_invalid(self):
        """
        Dashboard API: Test updating dashboard colors with invalid color format
        """
        self.login(ADMIN_USERNAME)
        dashboard = Dashboard.get("world_health")

        colors = {"test_invalid_prop": {"Sales": "invalid"}}

        uri = f"api/v1/dashboard/{dashboard.id}/colors"
        rv = self.client.put(uri, json=colors)
        assert rv.status_code == 400

    def test_put_dashboard_colors_not_authorized(self):
        """
        Dashboard API: Test updating colors without authorization
        """
        with self.create_app().app_context():
            admin = security_manager.find_user("admin")
            dashboard = self.insert_dashboard("title", None, [admin.id])

            assert dashboard.id is not None

            colors = {"label_colors": {"Sales": "#FF0000"}}

            self.login(GAMMA_USERNAME)
            uri = f"api/v1/dashboard/{dashboard.id}/colors"
            rv = self.client.put(uri, json=colors)
            assert rv.status_code == 403

            yield dashboard

            # Cleanup
            db.session.delete(dashboard)
            db.session.commit()


class TestDashboardCustomTagsFiltering(SupersetTestCase):
    """Test dashboard list API tags field behavior.

    Note: DASHBOARD_LIST_CUSTOM_TAGS_ONLY config is checked at app startup in
    DashboardRestApi.__init__(), so these tests verify the current runtime behavior.

    ``editor:``/``type:`` tags are no longer auto-generated (see
    superset/tags/models.py), so this test creates them manually to simulate
    the legacy rows an upgraded deployment may still carry, and verifies the
    custom_tags relationship/API path still filters them out.
    """

    def setUp(self) -> None:
        """Set up test fixtures."""
        self.login(username="admin")

    @pytest.mark.usefixtures("with_tagging_system_feature")
    def test_dashboard_custom_tags_relationship_filters_correctly(self):
        """Verify custom_tags filtering at model and API level.

        With DASHBOARD_LIST_CUSTOM_TAGS_ONLY=True in superset_test_config.py:
        1. dashboard.tags returns ALL tags (custom + legacy editor/type)
        2. dashboard.custom_tags returns ONLY custom tags
        3. API response returns ONLY custom tags in the "tags" property
        """
        dashboard = Dashboard(
            dashboard_title="test-custom-only",
            slug="test-slug-custom",
            editors=subjects_from_users([self.get_user("admin")]),
        )
        db.session.add(dashboard)
        db.session.flush()

        custom_tag = Tag(name="critical", type=TagType.custom)
        # Legacy implicit tags: no longer generated, but rows from before an
        # upgrade may still exist and must keep being filtered out.
        editor_tag = Tag(name="editor:admin", type=TagType.editor)
        type_tag = Tag(name="type:dashboard", type=TagType.type)
        db.session.add_all([custom_tag, editor_tag, type_tag])
        db.session.flush()

        db.session.add_all(
            [
                TaggedObject(
                    tag_id=tag.id, object_id=dashboard.id, object_type="dashboard"
                )
                for tag in (custom_tag, editor_tag, type_tag)
            ]
        )
        db.session.commit()

        try:
            # 1. MODEL: dashboard.tags returns ALL tags
            all_tags = dashboard.tags
            all_tag_names = [t.name for t in all_tags]
            assert "critical" in all_tag_names, "Should include custom tag"
            assert any(t.name.startswith("editor:") for t in all_tags), (
                "Should include editor tags"
            )
            assert any(t.name.startswith("type:") for t in all_tags), (
                "Should include type tags"
            )

            # 2. MODEL: dashboard.custom_tags returns ONLY custom tags
            custom_only = dashboard.custom_tags
            custom_tag_names = [t.name for t in custom_only]
            assert "critical" in custom_tag_names, "Should include custom tag"
            assert not any(t.name.startswith("editor:") for t in custom_only), (
                f"custom_tags should NOT include editor tags, got: {custom_tag_names}"
            )
            assert not any(t.name.startswith("type:") for t in custom_only), (
                f"custom_tags should NOT include type tags, got: {custom_tag_names}"
            )
            assert len(custom_only) < len(all_tags), "Should filter out implicit tags"

            # Verify all tags in custom_tags have type=custom
            for tag in custom_only:
                assert tag.type == TagType.custom, (
                    f"Tag {tag.name} has type {tag.type}, expected TagType.custom"
                )

            # 3. API: With config=True, API returns ONLY custom tags
            rv = self.client.get("api/v1/dashboard/")
            data = json.loads(rv.data.decode("utf-8"))

            assert rv.status_code == 200
            test_dash = next(
                (d for d in data["result"] if d["id"] == dashboard.id), None
            )
            assert test_dash is not None
            # API returns "tags" (get_list override renames custom_tags→tags)
            assert "tags" in test_dash, (
                f"Response should have tags, got: {test_dash.keys()}"
            )

            # API should return ONLY custom tags
            api_tag_names = [t["name"] for t in test_dash["tags"]]
            assert "critical" in api_tag_names, "API should include custom tag"
            assert not any(
                t["name"].startswith("editor:") for t in test_dash["tags"]
            ), f"API should NOT include editor tags, got: {api_tag_names}"
            assert not any(t["name"].startswith("type:") for t in test_dash["tags"]), (
                f"API should NOT include type tags, got: {api_tag_names}"
            )
            assert len(test_dash["tags"]) == 1, (
                f"API should return only 1 custom tag, "
                f"got {len(test_dash['tags'])}: {api_tag_names}"
            )
        finally:
            db.session.delete(dashboard)
            db.session.commit()
            for tag in (custom_tag, editor_tag, type_tag):
                db.session.delete(tag)
            db.session.commit()


@pytest.mark.usefixtures("dashboard_with_chart_and_users")
class TestAlphaRoleViewAccess(SupersetTestCase):
    """Alpha access to dashboards and charts it neither edits nor views by grant."""

    def _list_dashboard_slugs(self, username: str) -> list[str]:
        """Slugs of the test dashboards visible to ``username`` in the list view."""
        query = {
            "filters": [
                {
                    "col": "dashboard_title",
                    "opr": "title_or_slug",
                    "value": PUBLISHED_DASHBOARD_SLUG,
                }
            ]
        }
        self.logout()
        response = self.get_list("dashboard", query, username)
        assert response.status_code == 200
        return [d["slug"] for d in json.loads(response.data.decode("utf-8"))["result"]]

    @parameterized.expand([("viewers_on", True), ("viewers_off", False)])
    def test_dataset_access_fallback_for_dashboard_list_view(
        self, name: str, viewers_enabled: bool
    ):
        """
        Situation: a published and an unpublished dashboard, neither with viewers,
        sharing one chart. ``ENABLE_VIEWERS`` is on or off. gamma_user1 has
        access to the chart's dataset.

        List view - check that earlier dataset based access holds:
        - alpha_user1 sees the published dashboard but not the unpublished one.
        - alpha_user1 sees the unpublished dashboard they edit.
        - gamma_user1 sees the published dashboard.
        - gamma_user2 does not see the published dashboard.
        """
        with patch.dict(
            feature_flag_manager._feature_flags, {"ENABLE_VIEWERS": viewers_enabled}
        ):
            alpha_slugs = self._list_dashboard_slugs(ALPHA_USER1)
            assert PUBLISHED_DASHBOARD_SLUG in alpha_slugs
            assert UNPUBLISHED_DASHBOARD_SLUG not in alpha_slugs
            assert ALPHA_DRAFT_DASHBOARD_SLUG in alpha_slugs
            # Gamma user 1 has permission due to dataset based access
            assert PUBLISHED_DASHBOARD_SLUG in self._list_dashboard_slugs(GAMMA_USER1)
            assert PUBLISHED_DASHBOARD_SLUG not in self._list_dashboard_slugs(
                GAMMA_USER2
            )

    @parameterized.expand([("viewers_on", True), ("viewers_off", False)])
    def test_dataset_access_fallback_for_chart_list_view(
        self, name: str, viewers_enabled: bool
    ):
        """
        Situation: same as ``test_dataset_access_fallback_for_dashboard_list_view``.

        Essentially check if anyone who has access to the dataset at this point has
        access to the chart since no viewers are added to the dashboard or chart

        Chart list views - check that earlier dataset based access holds:
        - alpha_user1 and gamma_user1 see the chart in the chart list and in the
          published dashboard's chart list.
        - gamma_user2 does not see the chart in the chart list.
        - gamma_user2 cannot get the published dashboard's chart list (403), as
          they have no access to the data and there are no dashboard viewers for
          this dashboard.
        """
        published = (
            db.session.query(Dashboard).filter_by(slug=PUBLISHED_DASHBOARD_SLUG).one()
        )
        chart = published.slices[0]
        chart_query = {
            "filters": [{"col": "slice_name", "opr": "eq", "value": CHART_NAME}]
        }
        with patch.dict(
            feature_flag_manager._feature_flags, {"ENABLE_VIEWERS": viewers_enabled}
        ):
            for username, expected_chart_ids in (
                (ALPHA_USER1, [chart.id]),
                (GAMMA_USER1, [chart.id]),
                (GAMMA_USER2, []),
            ):
                self.logout()
                response = self.get_list("chart", chart_query, username)
                assert response.status_code == 200, username
                result = json.loads(response.data.decode("utf-8"))["result"]
                assert [c["id"] for c in result] == expected_chart_ids, username

            for username in (ALPHA_USER1, GAMMA_USER1):
                self.logout()
                self.login(username)
                response = self.client.get(f"api/v1/dashboard/{published.id}/charts")
                assert response.status_code == 200, username
                result = json.loads(response.data.decode("utf-8"))["result"]
                assert chart.id in [c["id"] for c in result], username

            self.logout()
            self.login(GAMMA_USER2)
            response = self.client.get(f"api/v1/dashboard/{published.id}/charts")
            assert response.status_code == 403

    @parameterized.expand([("viewers_on", True), ("viewers_off", False)])
    def test_dataset_access_fallback_for_dashboard_and_chart(
        self, name: str, viewers_enabled: bool
    ):
        """
        Situation: same as ``test_dataset_access_fallback_for_dashboard_list_view``.

        Check that dataset based access holds true.
        - alpha_user1 and gamma_user1 can open the published dashboard, its chart
          and the chart in explore.
        - alpha_user1 gets 403 on the unpublished dashboard.
        - gamma_user2 gets 403 on the published dashboard and 404 on the chart.
        - gamma_user2 gets 200 from explore, with no chart in the response.
        """
        published = (
            db.session.query(Dashboard).filter_by(slug=PUBLISHED_DASHBOARD_SLUG).one()
        )
        unpublished = (
            db.session.query(Dashboard).filter_by(slug=UNPUBLISHED_DASHBOARD_SLUG).one()
        )
        chart = published.slices[0]
        with patch.dict(
            feature_flag_manager._feature_flags, {"ENABLE_VIEWERS": viewers_enabled}
        ):
            for username in (ALPHA_USER1, GAMMA_USER1):
                self.logout()
                self.login(username)
                response = self.get_assert_metric(
                    f"api/v1/dashboard/{published.id}", "get"
                )
                assert response.status_code == 200, username
                response = self.get_assert_metric(f"api/v1/chart/{chart.id}", "get")
                assert response.status_code == 200, username
                # Explore answers 200 even without access, returning an empty
                # placeholder, so check that the chart itself comes back.
                response = self.client.get(f"api/v1/explore/?slice_id={chart.id}")
                assert response.status_code == 200, username
                result = json.loads(response.data.decode("utf-8"))["result"]
                assert result["slice"]["slice_id"] == chart.id, username

            self.logout()
            self.login(ALPHA_USER1)
            response = self.get_assert_metric(
                f"api/v1/dashboard/{unpublished.id}", "get"
            )
            assert response.status_code == 403

            self.logout()
            self.login(GAMMA_USER2)
            # A hidden dashboard is denied (403), a hidden chart reads as missing (404).
            response = self.client.get(f"api/v1/dashboard/{published.id}")
            assert response.status_code == 403
            response = self.client.get(f"api/v1/chart/{chart.id}")
            assert response.status_code == 404
            # Explore does not deny: it returns an empty placeholder without the chart.
            response = self.client.get(f"api/v1/explore/?slice_id={chart.id}")
            assert response.status_code == 200
            assert json.loads(response.data.decode("utf-8"))["result"]["slice"] is None

    @parameterized.expand([("viewers_on", True), ("viewers_off", False)])
    def test_all_dashboards_view_without_dataset_access(
        self, name: str, viewers_enabled: bool
    ):
        """
        Situation: same as ``test_dataset_access_fallback_for_dashboard_list_view``.
        gamma_user3 holds ``all_dashboards_view`` but has no access to the chart's
        dataset.

        - gamma_user3 sees both the published and the unpublished dashboard in
          the list view.
        - gamma_user3 can open both dashboards (200).
        - gamma_user3 cannot read the data of the dashboard's first chart (403).
        - gamma_user3 does not see the chart in the chart list - no chart access
        and no dataset access
        """
        published = (
            db.session.query(Dashboard).filter_by(slug=PUBLISHED_DASHBOARD_SLUG).one()
        )
        unpublished = (
            db.session.query(Dashboard).filter_by(slug=UNPUBLISHED_DASHBOARD_SLUG).one()
        )
        chart = published.slices[0]
        with patch.dict(
            feature_flag_manager._feature_flags, {"ENABLE_VIEWERS": viewers_enabled}
        ):
            slugs = self._list_dashboard_slugs(GAMMA_USER3)
            assert PUBLISHED_DASHBOARD_SLUG in slugs
            assert UNPUBLISHED_DASHBOARD_SLUG in slugs

            self.logout()
            self.login(GAMMA_USER3)
            response = self.client.get(f"api/v1/dashboard/{published.id}")
            assert response.status_code == 200
            response = self.client.get(f"api/v1/dashboard/{unpublished.id}")
            assert response.status_code == 200
            response = self.client.post(
                "api/v1/chart/data",
                json={
                    "datasource": {"id": chart.datasource_id, "type": "table"},
                    "queries": [{"metrics": ["count"]}],
                },
            )
            assert response.status_code == 403

            self.logout()
            chart_query = {
                "filters": [{"col": "slice_name", "opr": "eq", "value": CHART_NAME}]
            }
            response = self.get_list("chart", chart_query, GAMMA_USER3)
            assert response.status_code == 200
            result = json.loads(response.data.decode("utf-8"))["result"]
            assert [c["id"] for c in result] == []

    def test_extra_access_query_filters_for_published_dashboards_view(self):
        """
        Situation: an ``EXTRA_ACCESS_QUERY_FILTERS["dashboards"]`` hook grants
        alpha_user1 the unpublished dashboard, which admin edits.

        - Without the hook, alpha_user1 does not see the draft: the
          all_published_dashboards_view path only adds drafts they edit.
        - With the hook, alpha_user1 sees it, as the hook is OR'd into that path.
        - gamma_user2 is not named by the hook and still does not see it.
        """
        draft = (
            db.session.query(Dashboard).filter_by(slug=UNPUBLISHED_DASHBOARD_SLUG).one()
        )
        draft_id = draft.id
        alpha_id = self.get_user(ALPHA_USER1).id

        def extra_dashboards(user_id: int) -> Select:
            if user_id == alpha_id:
                return select(Dashboard.id).where(Dashboard.id == draft_id)
            return select(Dashboard.id).where(false())

        assert UNPUBLISHED_DASHBOARD_SLUG not in self._list_dashboard_slugs(ALPHA_USER1)
        with patch.dict(
            current_app.config,
            {"EXTRA_ACCESS_QUERY_FILTERS": {"dashboards": extra_dashboards}},
        ):
            assert UNPUBLISHED_DASHBOARD_SLUG in self._list_dashboard_slugs(ALPHA_USER1)
            assert UNPUBLISHED_DASHBOARD_SLUG not in self._list_dashboard_slugs(
                GAMMA_USER2
            )

    def test_viewer_access_list_view(self):
        """
        Situation: ``ENABLE_VIEWERS`` is on and gamma_user2 is the only viewer of
        the published dashboard. Only gamma_user1 has access to the chart's dataset.

        List view:
        - alpha_user1 sees the dashboard due to the all_published_dashboards_view
          permission.
        - alpha_user1 sees the unpublished dashboard they edit.
        - gamma_user1 does not see it, as the dataset fallback no longer applies.
        - gamma_user2 sees it due to being a viewer
        """
        published = (
            db.session.query(Dashboard).filter_by(slug=PUBLISHED_DASHBOARD_SLUG).one()
        )
        published.viewers = subjects_from_users([self.get_user(GAMMA_USER2)])
        db.session.commit()
        with patch.dict(feature_flag_manager._feature_flags, {"ENABLE_VIEWERS": True}):
            alpha_slugs = self._list_dashboard_slugs(ALPHA_USER1)
            assert PUBLISHED_DASHBOARD_SLUG in alpha_slugs
            assert ALPHA_DRAFT_DASHBOARD_SLUG in alpha_slugs
            assert PUBLISHED_DASHBOARD_SLUG not in self._list_dashboard_slugs(
                GAMMA_USER1
            )
            assert PUBLISHED_DASHBOARD_SLUG in self._list_dashboard_slugs(GAMMA_USER2)

    def test_dashboard_viewer_access_for_chart_list_view(self):
        """
        Situation: same as ``test_viewer_access_list_view``. The chart has no
        viewers of its own.

        Chart list views:
        - alpha_user1 sees the chart in the chart list and in the dashboard's
          chart list.
        - gamma_user1 sees the chart in the chart list, as the chart has no
          viewers and falls back to dataset access.
        - gamma_user1 cannot get the dashboard's chart list (403), as they are
          not a viewer of the dashboard.
        - gamma_user2 does not see the chart in the chart list, as being a
          dashboard viewer does not grant access to its charts.
        - gamma_user2 sees the chart in the dashboard's chart list.
        """
        published = (
            db.session.query(Dashboard).filter_by(slug=PUBLISHED_DASHBOARD_SLUG).one()
        )
        chart = published.slices[0]
        published.viewers = subjects_from_users([self.get_user(GAMMA_USER2)])
        db.session.commit()
        chart_query = {
            "filters": [{"col": "slice_name", "opr": "eq", "value": CHART_NAME}]
        }
        try:
            with patch.dict(
                feature_flag_manager._feature_flags, {"ENABLE_VIEWERS": True}
            ):
                for username, expected_chart_ids in (
                    (ALPHA_USER1, [chart.id]),
                    (GAMMA_USER1, [chart.id]),
                    (GAMMA_USER2, []),
                ):
                    self.logout()
                    response = self.get_list("chart", chart_query, username)
                    assert response.status_code == 200, username
                    result = json.loads(response.data.decode("utf-8"))["result"]
                    assert [c["id"] for c in result] == expected_chart_ids, username

                for username in (ALPHA_USER1, GAMMA_USER2):
                    self.logout()
                    self.login(username)
                    response = self.client.get(
                        f"api/v1/dashboard/{published.id}/charts"
                    )
                    assert response.status_code == 200, username
                    result = json.loads(response.data.decode("utf-8"))["result"]
                    assert chart.id in [c["id"] for c in result], username

                self.logout()
                self.login(GAMMA_USER1)
                response = self.client.get(f"api/v1/dashboard/{published.id}/charts")
                assert response.status_code == 403
        finally:
            published.viewers = []
            db.session.commit()

    def test_viewer_access_dashboard_and_chart(self):
        """
        Situation: same as ``test_viewer_access_list_view``. The chart has no
        viewers of its own, so it follows dataset access.

        Alpha user experiences no changes as they have the
        all_published_dashboards_view permission.
        Gamma user can nno longer access the dashboard but they can access the chart in
        explore view as they can still use the dataset access.

        - alpha_user1: dashboard 200, chart 200, chart data 200.
        - gamma_user1: dashboard 403, chart 200, chart data 200.
        - gamma_user2: dashboard 200, chart 404, chart data 403.
        """
        published = (
            db.session.query(Dashboard).filter_by(slug=PUBLISHED_DASHBOARD_SLUG).one()
        )
        chart = published.slices[0]
        published.viewers = subjects_from_users([self.get_user(GAMMA_USER2)])
        db.session.commit()
        try:
            with patch.dict(
                feature_flag_manager._feature_flags, {"ENABLE_VIEWERS": True}
            ):
                for username, dashboard_status, chart_status, data_status in (
                    (ALPHA_USER1, 200, 200, 200),
                    (GAMMA_USER1, 403, 200, 200),
                    (GAMMA_USER2, 200, 404, 403),
                ):
                    self.logout()
                    self.login(username)
                    response = self.client.get(f"api/v1/dashboard/{published.id}")
                    assert response.status_code == dashboard_status, username
                    response = self.client.get(f"api/v1/chart/{chart.id}")
                    assert response.status_code == chart_status, username
                    response = self.client.post(
                        "api/v1/chart/data",
                        json={
                            "datasource": {"id": chart.datasource_id, "type": "table"},
                            "queries": [{"metrics": ["count"]}],
                        },
                    )
                    assert response.status_code == data_status, username
                    if data_status == 200:
                        data = json.loads(response.data.decode("utf-8"))
                        assert data["result"][0]["data"] == [{"count": 3}], username
        finally:
            published.viewers = []
            db.session.commit()

    def test_viewer_access_chart_list_view(self):
        """
        Situation: ``ENABLE_VIEWERS`` is on and gamma_user2 is the only direct
        viewer of the chart as well as dashboard. gamma_user1 has access to the
        chart's dataset.

        Chart list view:
        - alpha_user1 sees the chart due to all_charts_view permission
        - gamma_user1 does not see it, as the dataset fallback no longer applies.
        - gamma_user2 sees it due to being part of chart view
        """
        chart = (
            db.session.query(Dashboard)
            .filter_by(slug=PUBLISHED_DASHBOARD_SLUG)
            .one()
            .slices[0]
        )
        chart.viewers = subjects_from_users([self.get_user(GAMMA_USER2)])
        db.session.commit()
        query = {"filters": [{"col": "slice_name", "opr": "eq", "value": CHART_NAME}]}
        try:
            with patch.dict(
                feature_flag_manager._feature_flags, {"ENABLE_VIEWERS": True}
            ):
                for username, expected_ids in (
                    (ALPHA_USER1, [chart.id]),
                    (GAMMA_USER1, []),
                    (GAMMA_USER2, [chart.id]),
                ):
                    self.logout()
                    response = self.get_list("chart", query, username)
                    assert response.status_code == 200, username
                    result = json.loads(response.data.decode("utf-8"))["result"]
                    assert [c["id"] for c in result] == expected_ids, username
        finally:
            chart.viewers = []
            db.session.commit()

    def test_viewer_access_dashboard_and_chart_with_chart_viewer(self):
        """
        Situation: same as test_viewer_access_chart_list_view

        In this case, both dashboard.viewers and chart.viewers are present

        - alpha_user1: Has all permissions.
        - gamma_user1: Has no permission to view chart or dashboard.
        - gamma_user2: can view dashboard and chart, but not the data
        """
        published = (
            db.session.query(Dashboard).filter_by(slug=PUBLISHED_DASHBOARD_SLUG).one()
        )
        chart = published.slices[0]
        gamma_user2_subjects = subjects_from_users([self.get_user(GAMMA_USER2)])
        published.viewers = gamma_user2_subjects
        chart.viewers = gamma_user2_subjects
        db.session.commit()
        try:
            with patch.dict(
                feature_flag_manager._feature_flags, {"ENABLE_VIEWERS": True}
            ):
                for username, dashboard_status, chart_status, data_status in (
                    (ALPHA_USER1, 200, 200, 200),
                    (GAMMA_USER1, 403, 404, 200),
                    (GAMMA_USER2, 200, 200, 403),
                ):
                    self.logout()
                    self.login(username)
                    response = self.client.get(f"api/v1/dashboard/{published.id}")
                    assert response.status_code == dashboard_status, username
                    response = self.client.get(f"api/v1/chart/{chart.id}")
                    assert response.status_code == chart_status, username
                    response = self.client.post(
                        "api/v1/chart/data",
                        json={
                            "datasource": {"id": chart.datasource_id, "type": "table"},
                            "queries": [{"metrics": ["count"]}],
                        },
                    )
                    assert response.status_code == data_status, username
                    if data_status == 200:
                        data = json.loads(response.data.decode("utf-8"))
                        assert data["result"][0]["data"] == [{"count": 3}], username
        finally:
            published.viewers = []
            chart.viewers = []
            db.session.commit()

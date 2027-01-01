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

import re
import uuid
from datetime import datetime, timedelta
from io import BytesIO
from unittest import mock
from unittest.mock import patch
from zipfile import is_zipfile

import pytest
import rison
from cachelib import SimpleCache
from flask import g
from flask_babel import lazy_gettext as _
from parameterized import parameterized
from sqlalchemy import and_
from sqlalchemy.sql import func
from werkzeug.test import TestResponse

from superset.charts.schemas import chart_get_list_schema
from superset.commands.chart.data.get_data_command import ChartDataCommand
from superset.commands.chart.exceptions import ChartDataQueryFailedError
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.extensions import cache_manager, db, security_manager
from superset.models.core import Database, FavStar, FavStarClassName, Log
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.models.sql_lab import SavedQuery
from superset.reports.models import ReportSchedule, ReportScheduleType
from superset.semantic_layers.models import SemanticLayer, SemanticView
from superset.subjects.models import Subject
from superset.subjects.types import SubjectType
from superset.tags.models import ObjectType, Tag, TaggedObject, TagType
from superset.tasks.utils import naive_utcnow
from superset.thumbnails.digest import prefetch_chart_digest_rls
from superset.utils import json
from superset.utils.core import get_example_default_schema, override_user
from superset.utils.database import get_example_database
from superset.utils.screenshots import (
    ChartScreenshot,
    ScreenshotCachePayload,
    StatusValues,
)
from tests.conftest import with_config
from tests.integration_tests.base_api_tests import ApiEditorsTestCaseMixin
from tests.integration_tests.base_tests import (
    capture_statements,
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
from tests.integration_tests.fixtures.birth_names_dashboard import (
    load_birth_names_dashboard_with_slices,  # noqa: F401
    load_birth_names_data,  # noqa: F401
)
from tests.integration_tests.fixtures.energy_dashboard import (
    load_energy_table_data,  # noqa: F401
    load_energy_table_with_slice,  # noqa: F401
)
from tests.integration_tests.fixtures.importexport import (
    chart_config,
    database_config,
    dataset_config,
)
from tests.integration_tests.fixtures.query_context import get_query_context
from tests.integration_tests.fixtures.tags import (
    create_custom_tags,  # noqa: F401
    get_filter_params,
)
from tests.integration_tests.fixtures.unicode_dashboard import (
    load_unicode_dashboard_with_slice,  # noqa: F401
    load_unicode_data,  # noqa: F401
)
from tests.integration_tests.fixtures.world_bank_dashboard import (
    load_world_bank_dashboard_with_slices,  # noqa: F401
    load_world_bank_data,  # noqa: F401
)
from tests.integration_tests.insert_chart_mixin import InsertChartMixin
from tests.integration_tests.test_app import app
from tests.integration_tests.utils.get_dashboards import get_dashboards_ids

CHARTS_FIXTURE_COUNT = 10


class TestChartApi(ApiEditorsTestCaseMixin, InsertChartMixin, SupersetTestCase):
    resource_name = "chart"
    subject_types_config_key = "SUBJECTS_RELATED_TYPES_CHARTS"

    @pytest.fixture(autouse=True)
    def clear_data_cache(self):
        with app.app_context():
            cache_manager.data_cache.clear()
            yield

    @pytest.fixture
    def create_charts(self):
        with self.create_app().app_context():
            charts = []
            admin = self.get_user("admin")
            for cx in range(CHARTS_FIXTURE_COUNT - 1):
                charts.append(self.insert_chart(f"name{cx}", [admin.id], 1))
            fav_charts = []
            for cx in range(round(CHARTS_FIXTURE_COUNT / 2)):
                fav_star = FavStar(
                    user_id=admin.id, class_name="slice", obj_id=charts[cx].id
                )
                db.session.add(fav_star)
                db.session.commit()
                fav_charts.append(fav_star)
            yield charts

            # rollback changes
            for chart in charts:
                db.session.delete(chart)
            for fav_chart in fav_charts:
                db.session.delete(fav_chart)
            db.session.commit()

    @pytest.fixture
    def create_charts_created_by_gamma(self):
        with self.create_app().app_context():
            charts = []
            user = self.get_user("gamma")
            for cx in range(CHARTS_FIXTURE_COUNT - 1):
                charts.append(self.insert_chart(f"gamma{cx}", [user.id], 1))
            yield charts
            # rollback changes
            for chart in charts:
                db.session.delete(chart)
            db.session.commit()

    @pytest.fixture
    def create_certified_charts(self):
        with self.create_app().app_context():
            certified_charts = []
            admin = self.get_user("admin")
            for cx in range(CHARTS_FIXTURE_COUNT):
                certified_charts.append(
                    self.insert_chart(
                        f"certified{cx}",
                        [admin.id],
                        1,
                        certified_by="John Doe",
                        certification_details="Sample certification",
                    )
                )

            yield certified_charts

            # rollback changes
            for chart in certified_charts:
                db.session.delete(chart)
            db.session.commit()

    @pytest.fixture
    def create_chart_with_report(self):
        with self.create_app().app_context():
            admin = self.get_user("admin")
            chart = self.insert_chart("chart_report", [admin.id], 1)  # noqa: F541
            report_schedule = ReportSchedule(
                type=ReportScheduleType.REPORT,
                name="report_with_chart",
                crontab="* * * * *",
                chart=chart,
            )
            # SQLAlchemy 2.0 removes the legacy cascade_backrefs behavior, so
            # assigning `chart=chart` on a transient ReportSchedule no longer
            # implicitly adds it to the session via the Slice.report_schedules
            # backref - it must be added explicitly.
            db.session.add(report_schedule)
            db.session.commit()

            yield chart

            # rollback changes
            db.session.delete(report_schedule)
            db.session.delete(chart)
            db.session.commit()

    @pytest.fixture
    def add_dashboard_to_chart(self):
        with self.create_app().app_context():
            admin = self.get_user("admin")

            self.chart = self.insert_chart("My chart", [admin.id], 1)

            self.original_dashboard = Dashboard()
            self.original_dashboard.dashboard_title = "Original Dashboard"
            self.original_dashboard.slug = "slug"
            self.original_dashboard.editors = subjects_from_users([admin])
            self.original_dashboard.slices = [self.chart]
            self.original_dashboard.published = False
            db.session.add(self.original_dashboard)

            self.new_dashboard = Dashboard()
            self.new_dashboard.dashboard_title = "New Dashboard"
            self.new_dashboard.slug = "new_slug"
            self.new_dashboard.editors = subjects_from_users([admin])
            self.new_dashboard.published = False
            db.session.add(self.new_dashboard)

            db.session.commit()

            yield self.chart

            db.session.delete(self.original_dashboard)
            db.session.delete(self.new_dashboard)
            db.session.delete(self.chart)
            db.session.commit()

    @pytest.fixture
    def create_chart_with_tag(self, create_custom_tags):  # noqa: F811
        with self.create_app().app_context():
            alpha_user = self.get_user(ALPHA_USERNAME)

            chart = self.insert_chart(
                "chart with tag",
                [alpha_user.id],
                1,
            )

            tag = db.session.query(Tag).filter(Tag.name == "first_tag").first()
            tag_association = TaggedObject(
                object_id=chart.id,
                object_type=ObjectType.chart,
                tag=tag,
            )

            db.session.add(tag_association)
            db.session.commit()

            yield chart

            # rollback changes
            db.session.delete(tag_association)
            db.session.delete(chart)
            db.session.commit()

    @pytest.fixture
    def create_charts_some_with_tags(self, create_custom_tags):  # noqa: F811
        """
        Fixture that creates 4 charts:
            - ``first_chart`` is associated with ``first_tag``
            - ``second_chart`` is associated with ``second_tag``
            - ``third_chart`` is associated with both ``first_tag`` and ``second_tag``
            - ``fourth_chart`` is not associated with any tag

        Relies on the ``create_custom_tags`` fixture for the tag creation.
        """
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

            chart_names = ["first_chart", "second_chart", "third_chart", "fourth_chart"]
            charts = [
                self.insert_chart(name, [admin_user.id], 1) for name in chart_names
            ]

            tag_associations = [
                TaggedObject(
                    object_id=charts[0].id,
                    object_type=ObjectType.chart,
                    tag=tags["first_tag"],
                ),
                TaggedObject(
                    object_id=charts[1].id,
                    object_type=ObjectType.chart,
                    tag=tags["second_tag"],
                ),
                TaggedObject(
                    object_id=charts[2].id,
                    object_type=ObjectType.chart,
                    tag=tags["first_tag"],
                ),
                TaggedObject(
                    object_id=charts[2].id,
                    object_type=ObjectType.chart,
                    tag=tags["second_tag"],
                ),
            ]

            for association in tag_associations:
                db.session.add(association)
            db.session.commit()

            yield charts

            # rollback changes
            for association in tag_associations:
                if db.session.query(TaggedObject).filter_by(id=association.id).first():
                    db.session.delete(association)
            for chart in charts:
                db.session.delete(chart)
            db.session.commit()

    def test_info_security_chart(self):
        """
        Chart API: Test info security
        """
        self.login(ADMIN_USERNAME)
        params = {"keys": ["permissions"]}
        uri = f"api/v1/chart/_info?q={rison.dumps(params)}"
        rv = self.get_assert_metric(uri, "info")
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert set(data["permissions"]) == {
            "can_read",
            "can_write",
            "can_export",
            "can_warm_up_cache",
        }

    def test_delete_chart(self):
        """
        Chart API: Test delete
        """
        admin_id = self.get_user("admin").id
        chart_id = self.insert_chart("name", [admin_id], 1).id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/{chart_id}"
        rv = self.delete_assert_metric(uri, "delete")
        assert rv.status_code == 200
        model = db.session.query(Slice).get(chart_id)
        assert model is None
        log = self.get_latest_log("ChartRestApi.delete")
        assert log.slice_id == chart_id

    def test_delete_bulk_charts(self):
        """
        Chart API: Test delete bulk
        """
        admin = self.get_user("admin")
        chart_count = 4
        chart_ids = list()  # noqa: C408
        for chart_name_index in range(chart_count):
            chart_ids.append(
                self.insert_chart(f"title{chart_name_index}", [admin.id], 1, admin).id
            )
        self.login(ADMIN_USERNAME)
        argument = chart_ids
        uri = f"api/v1/chart/?q={rison.dumps(argument)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": f"Deleted {chart_count} charts"}
        assert response == expected_response
        for chart_id in chart_ids:
            model = db.session.query(Slice).get(chart_id)
            assert model is None
        # a single integer column cannot hold every id, so the full list is
        # recorded in the JSON payload instead
        log = self.get_latest_log("ChartRestApi.bulk_delete")
        assert log.slice_id is None
        assert json.loads(log.json)["slice_ids"] == chart_ids

    def test_delete_bulk_chart_bad_request(self):
        """
        Chart API: Test delete bulk bad request
        """
        chart_ids = [1, "a"]
        self.login(ADMIN_USERNAME)
        argument = chart_ids
        uri = f"api/v1/chart/?q={rison.dumps(argument)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        assert rv.status_code == 400

    def test_delete_not_found_chart(self):
        """
        Chart API: Test not found delete
        """
        self.login(ADMIN_USERNAME)
        chart_id = 1000
        uri = f"api/v1/chart/{chart_id}"
        rv = self.delete_assert_metric(uri, "delete")
        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_chart_with_report")
    def test_delete_chart_with_report(self):
        """
        Chart API: Test delete with associated report
        """
        self.login(ADMIN_USERNAME)
        chart = (
            db.session.query(Slice)
            .filter(Slice.slice_name == "chart_report")
            .one_or_none()
        )
        uri = f"api/v1/chart/{chart.id}"
        with patch("superset.charts.api.logger") as mock_logger:
            rv = self.client.delete(uri)
        response = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 422
        expected_response = {
            "message": (
                "This chart is used by alerts or reports: report_with_chart. "
                "Detach or delete them first."
            )
        }
        assert response == expected_response
        # This is an expected, user-caused validation failure, not an unhandled
        # error, so it should be logged at INFO (not ERROR with a traceback)
        # to avoid tripping error-alerting/APM capture.
        mock_logger.error.assert_not_called()
        mock_logger.info.assert_called_once()

    def test_delete_bulk_charts_not_found(self):
        """
        Chart API: Test delete bulk not found
        """
        max_id = db.session.query(func.max(Slice.id)).scalar()
        chart_ids = [max_id + 1, max_id + 2]
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/?q={rison.dumps(chart_ids)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_chart_with_report", "create_charts")
    def test_bulk_delete_chart_with_report(self):
        """
        Chart API: Test bulk delete with associated report
        """
        self.login(ADMIN_USERNAME)
        chart_with_report = (
            db.session.query(Slice.id)
            .filter(Slice.slice_name == "chart_report")
            .one_or_none()
        )

        charts = db.session.query(Slice.id).filter(Slice.slice_name.like("name%")).all()
        chart_ids = [chart.id for chart in charts]
        chart_ids.append(chart_with_report.id)

        uri = f"api/v1/chart/?q={rison.dumps(chart_ids)}"
        rv = self.client.delete(uri)
        response = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 422
        expected_response = {
            "message": (
                'Chart "chart_report" is used by alerts or reports: '
                "report_with_chart. Detach or delete them first."
            )
        }
        assert response == expected_response

    def test_delete_chart_admin_not_owned(self):
        """
        Chart API: Test admin delete not owned
        """
        gamma_id = self.get_user("gamma").id
        chart_id = self.insert_chart("title", [gamma_id], 1).id

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/{chart_id}"
        rv = self.delete_assert_metric(uri, "delete")
        assert rv.status_code == 200
        model = db.session.query(Slice).get(chart_id)
        assert model is None

    def test_delete_bulk_chart_admin_not_owned(self):
        """
        Chart API: Test admin delete bulk not owned
        """
        gamma_id = self.get_user("gamma").id
        chart_count = 4
        chart_ids = list()  # noqa: C408
        for chart_name_index in range(chart_count):
            chart_ids.append(
                self.insert_chart(f"title{chart_name_index}", [gamma_id], 1).id
            )

        self.login(ADMIN_USERNAME)
        argument = chart_ids
        uri = f"api/v1/chart/?q={rison.dumps(argument)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        response = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        expected_response = {"message": f"Deleted {chart_count} charts"}
        assert response == expected_response

        for chart_id in chart_ids:
            model = db.session.query(Slice).get(chart_id)
            assert model is None

    def test_delete_chart_not_owned(self):
        """
        Chart API: Test delete try not owned
        """
        user_alpha1 = self.create_user(
            "alpha1", "password", "Alpha", email="alpha1@superset.org"
        )
        user_alpha2 = self.create_user(
            "alpha2", "password", "Alpha", email="alpha2@superset.org"
        )
        chart = self.insert_chart("title", [user_alpha1.id], 1)
        self.login(username="alpha2", password="password")  # noqa: S106
        uri = f"api/v1/chart/{chart.id}"
        rv = self.delete_assert_metric(uri, "delete")
        assert rv.status_code == 403
        db.session.delete(chart)
        db.session.delete(user_alpha1)
        db.session.delete(user_alpha2)
        db.session.commit()

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_cache_usage(self):
        """
        Chart API: Test cache usage counts a chart's renders, miss then hit
        """
        admin = self.get_user("admin")
        table = self.get_table(name="birth_names")
        chart = self.insert_chart("cache usage", [admin.id], table.id)
        chart_id = chart.id
        try:
            db.session.query(Log).filter(Log.slice_id == chart_id).delete()
            db.session.commit()
            cache_manager.cache.delete(f"chart_cache_usage_{chart_id}")
            self.login(ADMIN_USERNAME)
            # The client names the chart in the query string, see chartAction.ts
            data_uri = f'api/v1/chart/data?form_data={{"slice_id": {chart_id}}}'
            payload = get_query_context("birth_names")
            for force in (True, False):
                rv = self.client.post(data_uri, json={**payload, "force": force})
                assert rv.status_code == 200

            rv = self.get_assert_metric(
                f"api/v1/chart/{chart_id}/cache_usage/", "cache_usage"
            )

            assert rv.status_code == 200
            usage = json.loads(rv.data.decode("utf-8"))["result"]
            assert (usage["loads"], usage["cache_hits"], usage["cache_misses"]) == (
                2,
                1,
                1,
            )
            assert usage["hit_rate"] == 0.5
            assert usage["median_query_ms"] == usage["p90_query_ms"]
            assert usage["sampled"] is False
        finally:
            # runs when an assertion fails too, so nothing leaks into other tests
            db.session.rollback()
            cache_manager.cache.delete(f"chart_cache_usage_{chart_id}")
            db.session.query(Log).filter(Log.slice_id == chart_id).delete()
            db.session.delete(chart)
            db.session.commit()

    def test_cache_usage_not_found(self):
        """
        Chart API: Test cache usage of a chart that does not exist
        """
        self.login(ADMIN_USERNAME)
        max_id = db.session.query(func.max(Slice.id)).scalar() or 0
        rv = self.get_assert_metric(
            f"api/v1/chart/{max_id + 1}/cache_usage/", "cache_usage"
        )
        assert rv.status_code == 404

    def test_cache_usage_not_owned(self):
        """
        Chart API: Test cache usage is forbidden for a chart the user cannot edit
        """
        user_alpha1 = self.create_user(
            "alpha1", "password", "Alpha", email="alpha1@superset.org"
        )
        user_alpha2 = self.create_user(
            "alpha2", "password", "Alpha", email="alpha2@superset.org"
        )
        chart = self.insert_chart("title", [user_alpha1.id], 1)
        try:
            self.login(username="alpha2", password="password")  # noqa: S106
            rv = self.get_assert_metric(
                f"api/v1/chart/{chart.id}/cache_usage/", "cache_usage"
            )
            assert rv.status_code == 403
        finally:
            # runs when the assertion fails too, so nothing leaks into other tests
            db.session.rollback()
            db.session.delete(chart)
            db.session.delete(user_alpha1)
            db.session.delete(user_alpha2)
            db.session.commit()

    def test_delete_bulk_chart_not_owned(self):
        """
        Chart API: Test delete bulk try not owned
        """
        user_alpha1 = self.create_user(
            "alpha1", "password", "Alpha", email="alpha1@superset.org"
        )
        user_alpha2 = self.create_user(
            "alpha2", "password", "Alpha", email="alpha2@superset.org"
        )

        chart_count = 4
        charts = list()  # noqa: C408
        for chart_name_index in range(chart_count):
            charts.append(
                self.insert_chart(f"title{chart_name_index}", [user_alpha1.id], 1)
            )

        owned_chart = self.insert_chart("title_owned", [user_alpha2.id], 1)

        self.login(username="alpha2", password="password")  # noqa: S106

        # verify we can't delete not owned charts
        arguments = [chart.id for chart in charts]
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        assert rv.status_code == 403
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": "Forbidden"}
        assert response == expected_response

        # # nothing is deleted in bulk with a list of owned and not owned charts
        arguments = [chart.id for chart in charts] + [owned_chart.id]
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        assert rv.status_code == 403
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": "Forbidden"}
        assert response == expected_response

        for chart in charts:
            db.session.delete(chart)
        db.session.delete(owned_chart)
        db.session.delete(user_alpha1)
        db.session.delete(user_alpha2)
        db.session.commit()

    @pytest.mark.usefixtures(
        "load_world_bank_dashboard_with_slices",
        "load_birth_names_dashboard_with_slices",
    )
    def test_create_chart(self):
        """
        Chart API: Test create chart
        """
        dashboards_ids = get_dashboards_ids(["world_health", "births"])
        chart_data = {
            "slice_name": "name1",
            "description": "description1",
            "viz_type": "viz_type1",
            "params": "1234",
            "cache_timeout": 1000,
            "datasource_id": 1,
            "datasource_type": "table",
            "dashboards": dashboards_ids,
            "certified_by": "John Doe",
            "certification_details": "Sample certification",
        }
        self.login(ADMIN_USERNAME)
        uri = "api/v1/chart/"
        rv = self.post_assert_metric(uri, chart_data, "post")
        assert rv.status_code == 201
        data = json.loads(rv.data.decode("utf-8"))
        model = db.session.query(Slice).get(data.get("id"))
        # uuid should be returned in the response
        assert "uuid" in data
        assert str(model.uuid) == str(data["uuid"])
        log = self.get_latest_log("ChartRestApi.post")
        assert log.slice_id == model.id
        db.session.delete(model)
        db.session.commit()

    def test_create_simple_chart(self):
        """
        Chart API: Test create simple chart
        """
        chart_data = {
            "slice_name": "title1",
            "datasource_id": 1,
            "datasource_type": "table",
        }
        self.login(ADMIN_USERNAME)
        uri = "api/v1/chart/"
        rv = self.post_assert_metric(uri, chart_data, "post")
        assert rv.status_code == 201
        data = json.loads(rv.data.decode("utf-8"))
        model = db.session.query(Slice).get(data.get("id"))
        db.session.delete(model)
        db.session.commit()

    def test_create_chart_validate_editors(self):
        """
        Chart API: Test create validate editors (subjects)
        """
        chart_data = {
            "slice_name": "title1",
            "datasource_id": 1,
            "datasource_type": "table",
            "editors": [1000],
        }
        self.login(ADMIN_USERNAME)
        uri = "api/v1/chart/"
        rv = self.post_assert_metric(uri, chart_data, "post")
        assert rv.status_code == 422
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": {"editors": ["Subjects are invalid"]}}
        assert response == expected_response

    def test_create_chart_validate_params(self):
        """
        Chart API: Test create validate params json
        """
        chart_data = {
            "slice_name": "title1",
            "datasource_id": 1,
            "datasource_type": "table",
            "params": '{"A:"a"}',
        }
        self.login(ADMIN_USERNAME)
        uri = "api/v1/chart/"
        rv = self.post_assert_metric(uri, chart_data, "post")
        assert rv.status_code == 400

    def test_create_chart_validate_datasource(self):
        """
        Chart API: Test create validate datasource
        """
        self.login(ADMIN_USERNAME)
        chart_data = {
            "slice_name": "title1",
            "datasource_id": 1,
            "datasource_type": "unknown",
        }
        rv = self.post_assert_metric("/api/v1/chart/", chart_data, "post")
        assert rv.status_code == 400
        response = json.loads(rv.data.decode("utf-8"))
        assert response == {
            "message": {
                "datasource_type": [
                    "Must be one of: table, dataset, query, saved_query, view, "
                    "semantic_view."
                ]
            }
        }
        chart_data = {
            "slice_name": "title1",
            "datasource_id": 0,
            "datasource_type": "table",
        }
        rv = self.post_assert_metric("/api/v1/chart/", chart_data, "post")
        assert rv.status_code == 422
        response = json.loads(rv.data.decode("utf-8"))
        assert response == {"message": {"datasource_id": ["Datasource does not exist"]}}

    def test_create_chart_from_saved_query(self):
        """
        Chart API: creating a chart with datasource_type="saved_query" must
        succeed instead of raising the unhandled 500 "Fatal error" reported
        in apache/superset#29697. "saved_query" is a real, existing row
        here (not a bad ID), reproducing the original report exactly rather
        than a not-found case.
        """
        self.login(ADMIN_USERNAME)
        example_db = get_example_database()
        saved_query = SavedQuery(
            db_id=example_db.id,
            label="issue-29697-repro",
            schema=get_example_default_schema(),
            sql="SELECT 1 AS value",
        )
        db.session.add(saved_query)
        db.session.commit()
        saved_query_id = saved_query.id

        chart_data = {
            "slice_name": "issue-29697-repro-chart",
            "datasource_id": saved_query_id,
            "datasource_type": "saved_query",
            "viz_type": "table",
        }
        chart_id = None
        try:
            rv = self.post_assert_metric("/api/v1/chart/", chart_data, "post")

            assert rv.status_code == 201
            response = json.loads(rv.data.decode("utf-8"))
            chart_id = response["id"]
            chart = db.session.query(Slice).get(chart_id)
            assert chart.datasource_type == "saved_query"
            assert chart.datasource_id == saved_query_id
        finally:
            if chart_id is not None:
                db.session.delete(db.session.query(Slice).get(chart_id))
            db.session.delete(db.session.query(SavedQuery).get(saved_query_id))
            db.session.commit()

    @with_feature_flags(SEMANTIC_LAYERS=True)
    def test_create_chart_from_semantic_view(self):
        """
        Chart API: creating a chart with datasource_type="semantic_view" must
        succeed (apache/superset#44167). Semantic views are first-class
        resolvable datasources (Slice resolves them through the type-guarded
        ``semantic_view`` relationship), so the non-table datasource_type
        guard must explicitly allow them rather than rejecting them the way
        it rejects saved_query. This reproduces the exact API call shape from
        the bug report: a real semantic view row, then POST /api/v1/chart/
        with datasource_type="semantic_view".
        """
        self.login(ADMIN_USERNAME)
        suffix = uuid.uuid4().hex
        layer = SemanticLayer(
            uuid=uuid.uuid4(),
            name=f"issue-44167-layer-{suffix}",
            type="test",
            configuration="{}",
        )
        view = SemanticView(
            uuid=uuid.uuid4(),
            name=f"issue-44167-view-{suffix}",
            semantic_layer_uuid=layer.uuid,
            configuration="{}",
        )
        db.session.add_all([layer, view])
        db.session.commit()
        view_id = view.id

        chart_data = {
            "slice_name": "issue-44167-repro-chart",
            "datasource_id": view_id,
            "datasource_type": "semantic_view",
            "viz_type": "table",
        }
        chart_id = None
        try:
            rv = self.post_assert_metric("/api/v1/chart/", chart_data, "post")

            assert rv.status_code == 201
            data = json.loads(rv.data.decode("utf-8"))
            chart_id = data.get("id")
            model = db.session.query(Slice).get(chart_id)
            assert model.datasource_type == "semantic_view"
            assert model.datasource_id == view_id

            # The saved chart is now resolvable: its owner (admin) can
            # retrieve it, and the chart's perm carries the view perm.
            rv = self.get_assert_metric(f"/api/v1/chart/{chart_id}", "get")
            assert rv.status_code == 200
            assert model.perm == view.perm

            gamma = self.get_user("gamma")
            uri = "api/v1/chart/?q=" + rison.dumps(
                {
                    "filters": [
                        {
                            "col": "slice_name",
                            "opr": "ct",
                            "value": "issue-44167-repro-chart",
                        }
                    ]
                }
            )

            # Drop the admin session before impersonating gamma: logging in as
            # the temporary user does not replace an already-authenticated
            # session, so the admin would otherwise leak into these checks.
            self.logout()

            # Without the view's datasource_access perm, a non-owner cannot
            # list/open the chart.
            with self.temporary_user(gamma, login=True):
                rv = self.client.get(uri, "get_list")
                assert rv.status_code == 200
                assert json.loads(rv.data.decode("utf-8"))["count"] == 0

            # all_database_access short-circuits the chart filter just like
            # all_datasource_access: a user who can access every database sees
            # every chart, including semantic-view charts that have no database
            # of their own.
            perm = ("all_database_access", "all_database_access")
            with self.temporary_user(gamma, extra_pvms=[perm], login=True):
                rv = self.client.get(uri, "get_list")
                assert rv.status_code == 200
                assert json.loads(rv.data.decode("utf-8"))["count"] == 1

            # With the view's datasource_access perm, a non-owner can
            # list and retrieve the chart.
            perm = ("datasource_access", view.perm)
            with self.temporary_user(gamma, extra_pvms=[perm], login=True):
                rv = self.client.get(uri, "get_list")
                assert rv.status_code == 200
                data = json.loads(rv.data.decode("utf-8"))
                assert data["count"] == 1
                rv = self.get_assert_metric(f"/api/v1/chart/{chart_id}", "get")
                assert rv.status_code == 200
        finally:
            if chart_id:
                model = db.session.query(Slice).get(chart_id)
                if model:
                    db.session.delete(model)
            view = db.session.query(SemanticView).get(view_id)
            if view:
                db.session.delete(view)
            db.session.delete(layer)
            db.session.commit()

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_create_chart_validate_user_is_dashboard_editor(self):
        """
        Chart API: Test create validates user is dashboard editor
        """
        dash = db.session.query(Dashboard).filter_by(slug="world_health").first()
        # Must be published so that alpha user has read access to dash
        dash.published = True
        db.session.commit()
        chart_data = {
            "slice_name": "title1",
            "datasource_id": 1,
            "datasource_type": "table",
            "dashboards": [dash.id],
        }
        self.login(ALPHA_USERNAME)
        uri = "api/v1/chart/"
        rv = self.post_assert_metric(uri, chart_data, "post")
        assert rv.status_code == 403
        response = json.loads(rv.data.decode("utf-8"))
        assert response == {
            "message": "Changing one or more of these dashboards is forbidden"
        }

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_update_chart(self):
        """
        Chart API: Test update
        """
        schema = get_example_default_schema()
        full_table_name = f"{schema}.birth_names" if schema else "birth_names"

        admin = self.get_user("admin")
        birth_names_table_id = SupersetTestCase.get_table(name="birth_names").id
        chart_id = self.insert_chart(
            "title", [admin.id], birth_names_table_id, admin
        ).id
        dash_id = db.session.query(Dashboard.id).filter_by(slug="births").first()[0]
        chart_data = {
            "slice_name": "title1_changed",
            "description": "description1",
            "viz_type": "viz_type1",
            "params": """{"a": 1}""",
            "cache_timeout": 1000,
            "datasource_id": birth_names_table_id,
            "datasource_type": "table",
            "dashboards": [dash_id],
            "certified_by": "Mario Rossi",
            "certification_details": "Edited certification",
        }
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/{chart_id}"
        rv = self.put_assert_metric(uri, chart_data, "put")
        assert rv.status_code == 200
        log = self.get_latest_log("ChartRestApi.put")
        assert log.slice_id == chart_id
        model = db.session.query(Slice).get(chart_id)
        related_dashboard = db.session.query(Dashboard).filter_by(slug="births").first()
        assert model.created_by == admin
        assert model.slice_name == "title1_changed"
        assert model.description == "description1"
        assert user_is_editor(admin, model)
        assert model.viz_type == "viz_type1"
        assert model.params == '{"a": 1}'
        assert model.cache_timeout == 1000
        assert model.datasource_id == birth_names_table_id
        assert model.datasource_type == "table"
        assert model.datasource_name == full_table_name
        assert model.certified_by == "Mario Rossi"
        assert model.certification_details == "Edited certification"
        assert model.id in [slice.id for slice in related_dashboard.slices]
        db.session.delete(model)
        db.session.commit()

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_get_list_no_username(self):
        """
        Chart API: Tests that no username is returned
        """
        admin = self.get_user("admin")
        birth_names_table_id = SupersetTestCase.get_table(name="birth_names").id
        chart_id = self.insert_chart("title", [admin.id], birth_names_table_id).id
        chart_data = {
            "slice_name": (new_name := "title1_changed"),
        }
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/{chart_id}"
        rv = self.put_assert_metric(uri, chart_data, "put")
        assert rv.status_code == 200
        model = db.session.query(Slice).get(chart_id)

        response = self.get_assert_metric("api/v1/chart/", "get_list")
        res = json.loads(response.data.decode("utf-8"))["result"]

        current_chart = [d for d in res if d["id"] == chart_id][0]
        assert current_chart["slice_name"] == new_name
        assert "username" not in current_chart["changed_by"].keys()
        assert len(current_chart["editors"]) > 0

        db.session.delete(model)
        db.session.commit()

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_get_no_username(self):
        """
        Chart API: Tests that no username is returned in editors
        """
        admin = self.get_user("admin")
        birth_names_table_id = SupersetTestCase.get_table(name="birth_names").id
        chart_id = self.insert_chart("title", [admin.id], birth_names_table_id).id
        chart_data = {
            "slice_name": (new_name := "title1_changed"),
        }
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/{chart_id}"
        rv = self.put_assert_metric(uri, chart_data, "put")
        assert rv.status_code == 200
        model = db.session.query(Slice).get(chart_id)

        response = self.get_assert_metric(uri, "get")
        res = json.loads(response.data.decode("utf-8"))["result"]

        assert res["slice_name"] == new_name
        assert len(res["editors"]) > 0
        assert "username" not in res["editors"][0].keys()

        db.session.delete(model)
        db.session.commit()

    def test_update_chart_preserves_editors_not_admin(self):
        """
        Chart API: Test update preserves editors when non-admin updates chart
        """
        gamma = self.get_user("gamma_no_csv")
        chart_id = self.insert_chart("title", [gamma.id], 1).id
        chart_data = {
            "slice_name": (new_name := "title1_changed"),
        }
        self.login(gamma.username)
        uri = f"api/v1/chart/{chart_id}"
        rv = self.put_assert_metric(uri, chart_data, "put")
        assert rv.status_code == 200
        model = db.session.query(Slice).get(chart_id)
        assert model.slice_name == new_name
        assert user_is_editor(gamma, model)
        db.session.delete(model)
        db.session.commit()

    def test_update_chart_preserves_editors_admin(self):
        """
        Chart API: Test update as admin preserves editors
        """
        admin = self.get_user("admin")
        chart_id = self.insert_chart("title", [admin.id], 1).id
        chart_data = {"slice_name": "title1_changed"}
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/{chart_id}"
        rv = self.put_assert_metric(uri, chart_data, "put")
        assert rv.status_code == 200
        model = db.session.query(Slice).get(chart_id)
        assert user_is_editor(admin, model)
        db.session.delete(model)
        db.session.commit()

    @pytest.mark.usefixtures("add_dashboard_to_chart")
    def test_update_chart_preserves_editors(self):
        """
        Chart API: Test update chart preserves editors (if un-changed)
        """
        chart_data = {
            "slice_name": "title1_changed",
        }
        admin = self.get_user("admin")
        self.login(username="admin")
        uri = f"api/v1/chart/{self.chart.id}"
        rv = self.put_assert_metric(uri, chart_data, "put")
        assert rv.status_code == 200
        assert len(self.chart.editors) == 1
        assert user_is_editor(admin, self.chart)

    @pytest.mark.usefixtures("add_dashboard_to_chart")
    def test_update_chart_clear_editor_list(self):
        """
        Chart API: Test update chart admin can clear editor list
        """
        chart_data = {"slice_name": "title1_changed", "editors": []}
        self.login(username="admin")
        uri = f"api/v1/chart/{self.chart.id}"
        rv = self.put_assert_metric(uri, chart_data, "put")
        assert rv.status_code == 200
        assert self.chart.editors == []

    def test_update_chart_populate_editor(self):
        """
        Chart API: Test update admin can update chart with
        no editors to a different editor
        """
        gamma = self.get_user("gamma")
        chart_id = self.insert_chart("title", [], 1).id
        model = db.session.query(Slice).get(chart_id)
        assert model.editors == []
        gamma_subject = (
            db.session.query(Subject)
            .filter_by(user_id=gamma.id, type=SubjectType.USER)
            .first()
        )
        chart_data = {"editors": [gamma_subject.id]}
        self.login(username="admin")
        uri = f"api/v1/chart/{chart_id}"
        rv = self.put_assert_metric(uri, chart_data, "put")
        assert rv.status_code == 200
        model_updated = db.session.query(Slice).get(chart_id)
        assert user_is_editor(gamma, model_updated)
        db.session.delete(model_updated)
        db.session.commit()

    @pytest.mark.usefixtures("add_dashboard_to_chart")
    def test_update_chart_new_dashboards(self):
        """
        Chart API: Test update chart associating it with new dashboard
        """
        chart_data = {
            "slice_name": "title1_changed",
            "dashboards": [self.new_dashboard.id],
        }
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/{self.chart.id}"
        rv = self.put_assert_metric(uri, chart_data, "put")
        assert rv.status_code == 200
        assert self.new_dashboard in self.chart.dashboards
        assert self.original_dashboard not in self.chart.dashboards

    @pytest.mark.usefixtures("add_dashboard_to_chart")
    def test_not_update_chart_none_dashboards(self):
        """
        Chart API: Test update chart without changing dashboards configuration
        """
        chart_data = {"slice_name": "title1_changed_again"}
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/{self.chart.id}"
        rv = self.put_assert_metric(uri, chart_data, "put")
        assert rv.status_code == 200
        assert self.original_dashboard in self.chart.dashboards
        assert len(self.chart.dashboards) == 1

    def test_update_chart_not_owned(self):
        """
        Chart API: Test update not owned
        """
        user_alpha1 = self.create_user(
            "alpha1", "password", "Alpha", email="alpha1@superset.org"
        )
        user_alpha2 = self.create_user(
            "alpha2", "password", "Alpha", email="alpha2@superset.org"
        )
        chart = self.insert_chart("title", [user_alpha1.id], 1)

        self.login(username="alpha2", password="password")  # noqa: S106
        chart_data = {"slice_name": "title1_changed"}
        uri = f"api/v1/chart/{chart.id}"
        rv = self.put_assert_metric(uri, chart_data, "put")
        assert rv.status_code == 403
        db.session.delete(chart)
        db.session.delete(user_alpha1)
        db.session.delete(user_alpha2)
        db.session.commit()

    def test_update_chart_refuses_externally_managed(self) -> None:
        """PUT on an externally managed chart is refused with 403.

        Refused server-side even for an admin who could otherwise edit it:
        the update would be overwritten on the next external sync, and the
        browser-only gate can be bypassed by calling the endpoint
        directly. Chart is the representative real-endpoint case; the
        guard is the shared raise_if_managed_externally helper called by
        all three update commands, pinned across chart/dashboard/dataset
        by tests/unit_tests/commands/test_update_managed_externally.py.
        """
        admin = self.get_user("admin")
        chart = self.insert_chart("external source of truth", [admin.id], 1)
        chart.is_managed_externally = True
        db.session.commit()

        self.login(ADMIN_USERNAME)
        try:
            uri = f"api/v1/chart/{chart.id}"
            rv = self.put_assert_metric(uri, {"slice_name": "changed"}, "put")
            assert rv.status_code == 403

            db.session.refresh(chart)
            assert chart.slice_name == "external source of truth"
        finally:
            db.session.delete(chart)
            db.session.commit()

    def test_update_chart_linked_with_not_owned_dashboard(self):
        """
        Chart API: Test update chart which is linked to not owned dashboard
        """
        user_alpha1 = self.create_user(
            "alpha1", "password", "Alpha", email="alpha1@superset.org"
        )
        user_alpha2 = self.create_user(
            "alpha2", "password", "Alpha", email="alpha2@superset.org"
        )
        chart = self.insert_chart("title", [user_alpha1.id], 1)

        original_dashboard = Dashboard()
        original_dashboard.dashboard_title = "Original Dashboard"
        original_dashboard.slug = "slug"
        original_dashboard.editors = subjects_from_users([user_alpha1])
        original_dashboard.slices = [chart]
        original_dashboard.published = False
        db.session.add(original_dashboard)

        new_dashboard = Dashboard()
        new_dashboard.dashboard_title = "Cloned Dashboard"
        new_dashboard.slug = "new_slug"
        new_dashboard.editors = subjects_from_users([user_alpha2])
        new_dashboard.slices = [chart]
        new_dashboard.published = False
        db.session.add(new_dashboard)

        self.login(username="alpha1", password="password")  # noqa: S106
        chart_data_with_invalid_dashboard = {
            "slice_name": "title1_changed",
            "dashboards": [original_dashboard.id, 0],
        }
        chart_data = {
            "slice_name": "title1_changed",
            "dashboards": [original_dashboard.id, new_dashboard.id],
        }
        uri = f"api/v1/chart/{chart.id}"

        rv = self.put_assert_metric(uri, chart_data_with_invalid_dashboard, "put")
        assert rv.status_code == 422
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": {"dashboards": ["Dashboards do not exist"]}}
        assert response == expected_response

        rv = self.put_assert_metric(uri, chart_data, "put")
        assert rv.status_code == 200

        db.session.delete(chart)
        db.session.delete(original_dashboard)
        db.session.delete(new_dashboard)
        db.session.delete(user_alpha1)
        db.session.delete(user_alpha2)
        db.session.commit()

    def test_update_chart_validate_datasource(self):
        """
        Chart API: Test update validate datasource
        """
        admin = self.get_user("admin")
        chart = self.insert_chart("title", editor_user_ids=[admin.id], datasource_id=1)
        self.login(ADMIN_USERNAME)

        chart_data = {"datasource_id": 1, "datasource_type": "unknown"}
        rv = self.put_assert_metric(f"/api/v1/chart/{chart.id}", chart_data, "put")
        assert rv.status_code == 400
        response = json.loads(rv.data.decode("utf-8"))
        assert response == {
            "message": {
                "datasource_type": [
                    "Must be one of: table, dataset, query, saved_query, view, "
                    "semantic_view."
                ]
            }
        }

        chart_data = {"datasource_id": 0, "datasource_type": "table"}
        rv = self.put_assert_metric(f"/api/v1/chart/{chart.id}", chart_data, "put")
        assert rv.status_code == 422
        response = json.loads(rv.data.decode("utf-8"))
        assert response == {"message": {"datasource_id": ["Datasource does not exist"]}}

        db.session.delete(chart)
        db.session.commit()

    def test_update_chart_validate_editors(self):
        """
        Chart API: Test update validate editors (subjects)
        """
        chart_data = {
            "slice_name": "title1",
            "datasource_id": 1,
            "datasource_type": "table",
            "editors": [1000],
        }
        self.login(ADMIN_USERNAME)
        uri = "api/v1/chart/"  # noqa: F541
        rv = self.client.post(uri, json=chart_data)
        assert rv.status_code == 422
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": {"editors": ["Subjects are invalid"]}}
        assert response == expected_response

    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    def test_get_chart(self):
        """
        Chart API: Test get chart
        """
        admin = self.get_user("admin")
        chart = self.insert_chart("title", [admin.id], 1)
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/{chart.id}"
        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 200
        from unittest.mock import ANY

        expected_result = {
            "cache_timeout": None,
            "certified_by": None,
            "certification_details": None,
            "dashboards": [],
            "description": None,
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
            "params": None,
            "slice_name": "title",
            "localized_name": "title",
            "viz_type": None,
            "query_context": None,
            "is_managed_externally": False,
        }
        data = json.loads(rv.data.decode("utf-8"))
        assert "changed_on_delta_humanized" in data["result"]
        assert "id" in data["result"]
        assert "thumbnail_url" in data["result"]
        assert "url" in data["result"]
        # implicit type:/editor: tags are no longer auto-generated
        tags = data["result"].pop("tags")
        assert tags == []
        for key, value in data["result"].items():
            # We can't assert timestamp values or id/urls
            if key not in (
                "changed_on_delta_humanized",
                "id",
                "thumbnail_url",
                "url",
                "uuid",
                "datasource_id",
                "datasource_name_text",
                "datasource_type",
                "datasource_url",
                "datasource_uuid",
            ):
                assert value == expected_result[key]
        db.session.delete(chart)
        db.session.commit()

    def test_get_chart_not_found(self):
        """
        Chart API: Test get chart not found
        """
        chart_id = 1000
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/{chart_id}"
        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 404

    @parameterized.expand(
        [
            ("by_id", lambda chart: str(chart.id), "id"),
            (
                "by_uuid",
                lambda chart: str(chart.uuid) if chart.uuid else pytest.skip("No UUID"),
                "uuid",
            ),
        ]
    )
    def test_slice_get_existing(self, test_name, get_identifier, field_type):
        """Test Slice.get() successfully retrieves existing charts."""
        admin = self.get_user("admin")
        chart = self.insert_chart(f"test_slice_get_{field_type}", [admin.id], 1)

        identifier = get_identifier(chart)
        result = Slice.get(identifier)

        assert result is not None
        assert result.id == chart.id
        if field_type == "uuid" and chart.uuid:
            assert result.uuid == chart.uuid

        db.session.delete(chart)
        db.session.commit()

    @parameterized.expand(
        [
            ("nonexistent_id", "999999"),
            ("nonexistent_uuid", str(uuid.uuid4())),
        ]
    )
    def test_slice_get_not_found(self, test_name, identifier):
        """Test Slice.get() returns None for non-existent identifiers."""
        result = Slice.get(identifier)
        assert result is None

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_get_chart_no_data_access(self):
        """
        Chart API: Test get chart without data access
        """
        self.login(GAMMA_USERNAME)
        chart_no_access = (
            db.session.query(Slice)
            .filter_by(slice_name="Girl Name Cloud")
            .one_or_none()
        )
        uri = f"api/v1/chart/{chart_no_access.id}"
        rv = self.client.get(uri)
        assert rv.status_code == 404

    @with_feature_flags(THUMBNAILS=True)
    @with_config({"THUMBNAIL_UPDATED_CACHE_TTL": 300})
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @patch("superset.charts.api.cache_chart_thumbnail")
    @patch("superset.charts.api.ChartScreenshot.get_from_cache_key")
    @patch("superset.charts.api.ChartScreenshot.supports_updated_staleness", True)
    def test_thumbnail_does_not_recompute_stale_updated(
        self, mock_get_from_cache_key, mock_cache_task
    ):
        """The card-list thumbnail path must never opt into updated-staleness
        recompute. A force-less request whose cached UPDATED entry is older than
        THUMBNAIL_UPDATED_CACHE_TTL -- but still valid and correctly scoped --
        must be served straight from cache (200), not rescheduled. This guards
        against accidentally propagating ``check_updated_staleness`` to this
        high-traffic card path (the way the on-demand ``cache_screenshot``
        endpoint passes it): adding it here would enqueue stale thumbnails and
        return 202 instead of the cached image, failing this test.

        ``ChartScreenshot.supports_updated_staleness`` is forced True here so the
        test actually proves the kwarg is absent: were the card path to copy
        ``check_updated_staleness=screenshot_obj.supports_updated_staleness`` the
        flag would evaluate True and the stale entry would be rescheduled,
        failing the assertions below. Because the card path calls
        ``should_trigger_task()`` with no kwarg, they still hold."""
        from datetime import datetime, timedelta

        self.login(ADMIN_USERNAME)

        chart = (
            db.session.query(Slice)
            .filter_by(slice_name="Girl Name Cloud")
            .one_or_none()
        )
        # A valid, correctly-scoped UPDATED entry, but 400s old against a 300s TTL.
        # Naive to match the cache's naive `datetime.now()` timestamps: a tz-aware
        # value here would either be read as future on a UTC-ahead host or raise
        # when subtracted from naive now().
        stale_timestamp = (datetime.now() - timedelta(seconds=400)).isoformat()
        mock_get_from_cache_key.return_value = ScreenshotCachePayload(
            b"fake image data",
            scope=f"chart:{chart.id}",
            timestamp=stale_timestamp,
        )

        # Resolve the digest under the requesting user so the endpoint serves the
        # entry instead of redirecting to the canonical digest: THUMBNAIL_EXECUTORS
        # defaults to CURRENT_USER, so the digest is only resolvable with a user in
        # context.
        with override_user(self.get_user(ADMIN_USERNAME)):
            digest = chart.digest

        rv = self.client.get(f"api/v1/chart/{chart.id}/thumbnail/{digest}/")

        assert rv.status_code == 200
        mock_cache_task.delay.assert_not_called()
        assert rv.data == b"fake image data"

    @with_feature_flags(THUMBNAILS=True)
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @patch("superset.charts.api.ChartScreenshot.get_from_cache_key")
    def test_screenshot_serves_retained_image_on_error(self, mock_get_from_cache_key):
        """A failed retry leaves the on-demand screenshot entry in an
        ERROR backoff while still carrying the retained last-good image. The
        screenshot read path must serve those retained bytes (200) rather than
        404 for the length of the backoff -- gating serve on status == UPDATED
        would reject the still-valid image for up to a day."""
        self.login(ADMIN_USERNAME)

        chart = (
            db.session.query(Slice)
            .filter_by(slice_name="Girl Name Cloud")
            .one_or_none()
        )
        # Resolve the digest under the requesting user, mirroring the thumbnail
        # test: THUMBNAIL_EXECUTORS defaults to CURRENT_USER.
        with override_user(self.get_user(ADMIN_USERNAME)):
            digest = chart.digest

        # A valid, correctly-scoped image whose entry is in ERROR backoff,
        # rendered under the requesting user's own digest.
        payload = ScreenshotCachePayload(
            b"fake image data",
            scope=f"chart:{chart.id}",
            digest=digest,
        )
        payload.status = StatusValues.ERROR
        mock_get_from_cache_key.return_value = payload

        rv = self.client.get(f"api/v1/chart/{chart.id}/screenshot/{digest}/")

        assert rv.status_code == 200
        assert rv.data == b"fake image data"

    @with_feature_flags(THUMBNAILS=True)
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @patch("superset.charts.api.ChartScreenshot.get_from_cache_key")
    def test_screenshot_rejects_render_bound_to_another_digest(
        self, mock_get_from_cache_key
    ):
        """The cached entry is bound to the render key it was produced under. A
        chart's digest captures the rendering context, so an entry produced
        under one context carries a different digest than the same chart
        produced under another. The read path must refuse (404) an entry whose
        stored digest does not match the digest recomputed for the current
        request, consistent with the thumbnail endpoint. The matching-digest
        path still serves (200)."""
        self.login(ADMIN_USERNAME)

        chart = (
            db.session.query(Slice)
            .filter_by(slice_name="Girl Name Cloud")
            .one_or_none()
        )

        # The digest the current requester (admin) would compute for this chart.
        with override_user(self.get_user(ADMIN_USERNAME)):
            requester_digest = chart.digest

        # An entry produced under a different render key: same chart (scope
        # matches), different digest.
        foreign_payload = ScreenshotCachePayload(
            b"render for a different key",
            scope=f"chart:{chart.id}",
            digest=f"{requester_digest}-different",
        )
        mock_get_from_cache_key.return_value = foreign_payload
        rv = self.client.get(f"api/v1/chart/{chart.id}/screenshot/{requester_digest}/")
        assert rv.status_code == 404
        assert rv.data != b"render for a different key"

        # The same read path still serves an entry whose digest matches the
        # current request.
        own_payload = ScreenshotCachePayload(
            b"render for this key",
            scope=f"chart:{chart.id}",
            digest=requester_digest,
        )
        mock_get_from_cache_key.return_value = own_payload
        rv = self.client.get(f"api/v1/chart/{chart.id}/screenshot/{requester_digest}/")
        assert rv.status_code == 200
        assert rv.data == b"render for this key"

    @with_feature_flags(THUMBNAILS=True)
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @patch("superset.charts.api.cache_chart_thumbnail")
    @patch("superset.charts.api.ChartScreenshot.cache")
    @patch("superset.charts.api.ChartScreenshot.get_from_cache_key")
    def test_cache_screenshot_forceless_leaves_worker_able_to_render(
        self, mock_get_from_cache_key, mock_cache, mock_cache_task
    ):
        """Regression: a force-less ``cache_screenshot`` that triggers a render
        must not leave the cache in a state that makes the worker skip. The worker
        (``cache_chart_thumbnail`` -> ``compute_and_cache``) re-reads the same
        cache key and re-runs ``should_trigger_task(force=False,
        check_updated_staleness=False)``. If the endpoint pre-wrote a fresh
        COMPUTING entry, that re-check would see a non-stale COMPUTING entry, skip
        the render, and the screenshot would never be computed -- churning
        COMPUTING every ``THUMBNAIL_COMPUTING_CACHE_TTL`` forever. ``force`` is
        None when omitted (no schema default), so this is the ordinary caller."""
        self.login(ADMIN_USERNAME)

        chart = (
            db.session.query(Slice)
            .filter_by(slice_name="Girl Name Cloud")
            .one_or_none()
        )
        # First render: cache miss -> a fresh PENDING payload triggers the task.
        mock_get_from_cache_key.return_value = None

        rv = self.client.get(
            f"api/v1/chart/{chart.id}/cache_screenshot/?q={rison.dumps({})}"
        )

        assert rv.status_code == 202
        mock_cache_task.delay.assert_called_once()
        # Force is falsy (omitted), so the worker relies on its own re-check.
        assert mock_cache_task.delay.call_args.kwargs["force"] in (None, False)

        # Whatever (if anything) the endpoint persisted, the worker will re-read
        # it; otherwise it re-reads the still-empty cache (a fresh PENDING). Its
        # own force-less gate MUST still fire, or the screenshot never renders.
        if mock_cache.set.called:
            worker_view = ScreenshotCachePayload.from_dict(
                mock_cache.set.call_args[0][1]
            )
        else:
            worker_view = ScreenshotCachePayload()
        assert worker_view.should_trigger_task(
            force=False,
            expected_scope=f"chart:{chart.id}",
            check_updated_staleness=False,
        ), "endpoint left the cache in a state that makes the worker skip render"

    @with_feature_flags(THUMBNAILS=True)
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @patch("superset.charts.api.cache_chart_thumbnail")
    @patch("superset.charts.api.ChartScreenshot.cache")
    @patch("superset.charts.api.ChartScreenshot.get_from_cache_key")
    def test_cache_screenshot_retry_preserves_retained_image(
        self, mock_get_from_cache_key, mock_cache, mock_cache_task
    ):
        """A force-less on-demand ``cache_screenshot`` that re-triggers a render
        after a prior failure (an ERROR entry past its TTL, still carrying the
        last-good image) must (a) not wipe that image and (b) leave the entry
        triggerable so the worker actually re-renders. The endpoint leaves the
        entry untouched (mirroring the dashboard endpoint): the read path keeps
        serving the retained image while the worker -- which itself flips the
        entry to COMPUTING without discarding the image -- runs the retry."""
        from datetime import datetime, timedelta

        self.login(ADMIN_USERNAME)

        chart = (
            db.session.query(Slice)
            .filter_by(slice_name="Girl Name Cloud")
            .one_or_none()
        )
        # A retained, valid, correctly-scoped image whose entry is in ERROR
        # backoff and 2 days old, past the 1-day THUMBNAIL_ERROR_CACHE_TTL, so a
        # force-less request re-triggers via the expired-ERROR branch. The bytes
        # start with the PNG signature so get_invalid_image_reason (which now
        # validates any retained image, not just UPDATED) accepts them, matching
        # a genuine retained image -- which always came from a validated update().
        stale_timestamp = (datetime.now() - timedelta(days=2)).isoformat()
        retained_image = b"\x89PNG\r\n\x1a\nfake image data"
        with override_user(self.get_user(ADMIN_USERNAME)):
            digest = chart.digest
        payload = ScreenshotCachePayload(
            retained_image,
            scope=f"chart:{chart.id}",
            timestamp=stale_timestamp,
            digest=digest,
        )
        payload.status = StatusValues.ERROR
        mock_get_from_cache_key.return_value = payload

        rv = self.client.get(
            f"api/v1/chart/{chart.id}/cache_screenshot/?q={rison.dumps({})}"
        )

        # Trigger fires: the task is enqueued and the endpoint returns 202.
        assert rv.status_code == 202
        mock_cache_task.delay.assert_called_once()

        # The endpoint must not overwrite the entry with an imageless payload.
        # It leaves it untouched, so the worker re-reads the retained image and
        # its force-less gate still fires (expired ERROR).
        if mock_cache.set.called:
            worker_view = ScreenshotCachePayload.from_dict(
                mock_cache.set.call_args[0][1]
            )
        else:
            worker_view = payload
        assert worker_view.get_invalid_image_reason() is None
        assert worker_view.get_image().read() == retained_image
        assert worker_view.should_trigger_task(
            force=False,
            expected_scope=f"chart:{chart.id}",
            check_updated_staleness=False,
        ), "endpoint left the cache in a state that makes the worker skip render"

    @with_feature_flags(THUMBNAILS=True)
    @with_config({"THUMBNAIL_UPDATED_CACHE_TTL": 300})
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @patch("superset.charts.api.cache_chart_thumbnail")
    @patch("superset.utils.screenshots.ChartScreenshot.cache", new_callable=SimpleCache)
    def test_cache_screenshot_does_not_recompute_stale_updated(
        self, cache: SimpleCache, cache_task: mock.MagicMock
    ) -> None:
        """Charts do not opt into updated-staleness recompute, so a force-less
        ``cache_screenshot`` for a valid, correctly-scoped UPDATED entry older
        than THUMBNAIL_UPDATED_CACHE_TTL is served from cache (200) and leaves
        the entry untouched. Opting in on this endpoint would return 202 and
        enqueue a task whose worker, which does not opt in either, skips the
        render."""
        self.login(ADMIN_USERNAME)
        chart = db.session.query(Slice).filter_by(slice_name="Girl Name Cloud").one()
        with override_user(self.get_user(ADMIN_USERNAME)):
            screenshot = ChartScreenshot("http://example.com", chart.digest)
        scope = f"chart:{chart.id}"
        window_size = (800, 600)
        cache_key = screenshot.get_cache_key(window_size, window_size)
        image = b"\x89PNG\r\n\x1a\nstale capture"
        # 400s old against the 300s TTL. Naive, like the cache's own
        # `datetime.now()` timestamps.
        stale_timestamp = (datetime.now() - timedelta(seconds=400)).isoformat()
        cache.set(
            cache_key,
            ScreenshotCachePayload(
                image=image,
                scope=scope,
                timestamp=stale_timestamp,
                digest=screenshot.digest,
            ).to_dict(),
        )
        seeded = cache.get(cache_key)
        # The entry is stale for a caller that opts in, so the 200 below comes
        # from the chart opt-out rather than from a fresh entry.
        assert ScreenshotCachePayload.from_dict(seeded).should_trigger_task(
            expected_scope=scope, check_updated_staleness=True
        )
        query = rison.dumps({"window_size": list(window_size)})

        response = self.client.get(
            f"api/v1/chart/{chart.id}/cache_screenshot/?q={query}"
        )

        assert response.status_code == 200
        assert response.json["cache_key"] == cache_key
        assert response.json["task_status"] == "Updated"
        assert response.json["task_updated_at"] == stale_timestamp
        cache_task.delay.assert_not_called()
        cached = ScreenshotCachePayload.from_dict(cache.get(cache_key))
        assert cached.get_image().read() == image
        assert cached.to_dict() == seeded

    @with_feature_flags(THUMBNAILS=True)
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @patch("superset.charts.api.cache_chart_thumbnail")
    @patch("superset.utils.screenshots.ChartScreenshot.cache", new_callable=SimpleCache)
    def test_cache_screenshot_recomputes_entry_without_digest(
        self, cache: SimpleCache, cache_task: mock.MagicMock
    ) -> None:
        """An UPDATED entry written before entries recorded their digest is
        refused by the screenshot endpoint, so ``cache_screenshot`` must not
        report it as "Updated". It forces a re-render instead, so the returned
        image_url becomes servable once the worker finishes."""
        self.login(ADMIN_USERNAME)
        chart = db.session.query(Slice).filter_by(slice_name="Girl Name Cloud").one()
        with override_user(self.get_user(ADMIN_USERNAME)):
            screenshot = ChartScreenshot("http://example.com", chart.digest)
        scope = f"chart:{chart.id}"
        window_size = (800, 600)
        cache_key = screenshot.get_cache_key(window_size, window_size)
        # Serialized as entries were before the digest was recorded.
        legacy = {
            key: value
            for key, value in ScreenshotCachePayload(
                image=b"\x89PNG\r\n\x1a\nlegacy capture", scope=scope
            )
            .to_dict()
            .items()
            if key != "digest"
        }
        cache.set(cache_key, legacy)
        query = rison.dumps({"window_size": list(window_size)})

        response = self.client.get(
            f"api/v1/chart/{chart.id}/cache_screenshot/?q={query}"
        )

        assert response.status_code == 202
        assert response.json["task_status"] == "Pending"
        cache_task.delay.assert_called_once()
        assert cache_task.delay.call_args.kwargs["force"] is True
        queued = cache.get(cache_key)
        assert queued["image"] is None
        assert queued["scope"] == scope

    @with_feature_flags(THUMBNAILS=True)
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @patch("superset.charts.api.cache_chart_thumbnail")
    @patch("superset.utils.screenshots.ChartScreenshot.cache", new_callable=SimpleCache)
    def test_cache_screenshot_in_progress_entry_without_digest_not_requeued(
        self, cache: SimpleCache, cache_task: mock.MagicMock
    ) -> None:
        """A fresh in-progress entry is not force-rendered even without a
        digest, so polling ``cache_screenshot`` does not restart a running
        render. It pins the ``is_in_progress()`` gate, not the re-render."""
        self.login(ADMIN_USERNAME)
        chart = db.session.query(Slice).filter_by(slice_name="Girl Name Cloud").one()
        with override_user(self.get_user(ADMIN_USERNAME)):
            screenshot = ChartScreenshot("http://example.com", chart.digest)
        scope = f"chart:{chart.id}"
        window_size = (800, 600)
        cache_key = screenshot.get_cache_key(window_size, window_size)
        payload = ScreenshotCachePayload(scope=scope)
        payload.computing()
        cache.set(cache_key, payload.to_dict())
        query = rison.dumps({"window_size": list(window_size)})

        response = self.client.get(
            f"api/v1/chart/{chart.id}/cache_screenshot/?q={query}"
        )

        assert response.status_code == 200
        assert response.json["task_status"] == "Computing"
        cache_task.delay.assert_not_called()

    @with_feature_flags(THUMBNAILS=True)
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @patch("superset.charts.api.cache_chart_thumbnail")
    @patch("superset.utils.screenshots.ChartScreenshot.cache", new_callable=SimpleCache)
    def test_forced_screenshot_waits_for_replacement_image(
        self, cache: SimpleCache, cache_task: mock.MagicMock
    ) -> None:
        """A forced capture exposes no prior bytes while queued or after failure."""
        self.login(ADMIN_USERNAME)
        chart = db.session.query(Slice).filter_by(slice_name="Girl Name Cloud").one()
        user = self.get_user(ADMIN_USERNAME)
        with override_user(user):
            screenshot = ChartScreenshot("http://example.com", chart.digest)
        screenshot.cache_scope = f"chart:{chart.id}"
        window_size = (800, 600)
        cache_key = screenshot.get_cache_key(window_size, window_size)
        old_image = b"\x89PNG\r\n\x1a\nold capture"
        cache.set(
            cache_key,
            ScreenshotCachePayload(
                image=old_image, scope=screenshot.cache_scope
            ).to_dict(),
        )
        query = rison.dumps({"force": True, "window_size": list(window_size)})

        response = self.client.get(
            f"api/v1/chart/{chart.id}/cache_screenshot/?q={query}"
        )

        assert response.status_code == 202
        assert response.json["cache_key"] == cache_key
        assert response.json["task_status"] == "Pending"
        cache_task.delay.assert_called_once()
        assert cache_task.delay.call_args.kwargs["force"] is True
        queued = cache.get(cache_key)
        assert queued["image"] is None
        assert queued["scope"] == screenshot.cache_scope
        image_url = response.json["image_url"]
        assert self.client.get(image_url).status_code == 404

        with (
            patch("superset.utils.screenshots.DistributedLock"),
            patch.object(
                screenshot, "get_screenshot", side_effect=RuntimeError("render failed")
            ) as capture,
        ):
            screenshot.compute_and_cache(
                force=True,
                user=user,
                window_size=window_size,
                thumb_size=window_size,
                cache_key=cache_key,
            )
            assert cache.get(cache_key)["status"] == "Error"
            assert self.client.get(image_url).status_code == 404

            replacement = b"\x89PNG\r\n\x1a\nreplacement capture"
            capture.side_effect = None
            capture.return_value = replacement
            screenshot.compute_and_cache(
                force=True,
                user=user,
                window_size=window_size,
                thumb_size=window_size,
                cache_key=cache_key,
            )

        image_response = self.client.get(image_url)
        assert image_response.status_code == 200
        assert image_response.data == replacement

    @with_feature_flags(THUMBNAILS=True)
    @with_config({"THUMBNAIL_ERROR_CACHE_TTL": 300})
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @patch("superset.charts.api.cache_chart_thumbnail")
    @patch("superset.utils.screenshots.ChartScreenshot.cache", new_callable=SimpleCache)
    def test_thumbnail_retry_retains_image_after_another_render_failure(
        self, cache: SimpleCache, cache_task: mock.MagicMock
    ) -> None:
        """An expired error keeps its valid capture through a failed card retry."""
        self.login(ADMIN_USERNAME)
        chart = db.session.query(Slice).filter_by(slice_name="Girl Name Cloud").one()
        user = self.get_user(ADMIN_USERNAME)
        with override_user(user):
            digest = chart.digest
        screenshot = ChartScreenshot("http://example.com", digest)
        screenshot.cache_scope = f"chart:{chart.id}"
        cache_key = screenshot.get_cache_key()
        retained_image = b"\x89PNG\r\n\x1a\nretained capture"
        payload = ScreenshotCachePayload(
            image=retained_image,
            scope=screenshot.cache_scope,
            timestamp=(datetime.now() - timedelta(seconds=400)).isoformat(),
        )
        payload.status = StatusValues.ERROR
        cache.set(cache_key, payload.to_dict())
        thumbnail_url = f"api/v1/chart/{chart.id}/thumbnail/{digest}/"

        response = self.client.get(thumbnail_url)

        assert response.status_code == 202
        cache_task.delay.assert_called_once()
        assert cache_task.delay.call_args.kwargs["force"] is False
        queued = ScreenshotCachePayload.from_dict(cache.get(cache_key))
        assert queued.get_image().read() == retained_image
        assert queued.should_trigger_task(expected_scope=screenshot.cache_scope)
        with (
            patch("superset.utils.screenshots.DistributedLock"),
            patch.object(
                screenshot, "get_screenshot", side_effect=RuntimeError("render failed")
            ) as capture,
        ):
            screenshot.compute_and_cache(force=False, user=user)

        capture.assert_called_once()
        failed = ScreenshotCachePayload.from_dict(cache.get(cache_key))
        assert failed.status == StatusValues.ERROR
        assert failed.get_image().read() == retained_image
        image_response = self.client.get(thumbnail_url)
        assert image_response.status_code == 200
        assert image_response.data == retained_image
        cache_task.delay.assert_called_once()

    @pytest.mark.usefixtures("load_energy_table_with_slice")
    def test_get_deck_layers(self):
        """
        Chart API: Test get deck.gl Multiple Layers container's declared layers

        The layer charts sit on no dashboard of their own, so they are
        resolved without the base filter, gated only on access to the
        container -- mirroring how the legacy explore_json pipeline
        resolved them server-side.
        """
        admin = self.get_user("admin")
        layer_one = self.insert_chart(
            "layer one",
            [admin.id],
            1,
            viz_type="deck_scatter",
            params=json.dumps({"viz_type": "deck_scatter"}),
        )
        layer_two = self.insert_chart(
            "layer two",
            [admin.id],
            1,
            viz_type="deck_scatter",
            params=json.dumps({"viz_type": "deck_scatter"}),
        )
        container = self.insert_chart(
            "deck multi container",
            [admin.id],
            1,
            viz_type="deck_multi",
            params=json.dumps(
                {
                    "viz_type": "deck_multi",
                    "deck_slices": [layer_one.id, layer_two.id],
                }
            ),
        )
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/{container.id}/deck_layers/"
        rv = self.get_assert_metric(uri, "deck_layers")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert [layer["slice_id"] for layer in data["result"]] == [
            layer_one.id,
            layer_two.id,
        ]
        assert data["result"][0]["viz_type"] == "deck_scatter"

        db.session.delete(layer_one)
        db.session.delete(layer_two)
        db.session.delete(container)
        db.session.commit()

    @pytest.mark.usefixtures("load_energy_table_with_slice")
    def test_get_deck_layers_no_container_access(self):
        """
        Chart API: Test get deck layers 404s when the container itself
        isn't accessible, regardless of the layers' own access.
        """
        admin = self.get_user("admin")
        layer_one = self.insert_chart(
            "layer one no access",
            [admin.id],
            1,
            viz_type="deck_scatter",
            params=json.dumps({"viz_type": "deck_scatter"}),
        )
        container = self.insert_chart(
            "deck multi container no access",
            [admin.id],
            1,
            viz_type="deck_multi",
            params=json.dumps(
                {"viz_type": "deck_multi", "deck_slices": [layer_one.id]}
            ),
        )
        self.login(GAMMA_USERNAME)
        uri = f"api/v1/chart/{container.id}/deck_layers/"
        rv = self.client.get(uri)
        assert rv.status_code == 404

        db.session.delete(layer_one)
        db.session.delete(container)
        db.session.commit()

    @pytest.mark.usefixtures("load_energy_table_with_slice")
    def test_get_deck_layers_omits_inaccessible_layer_for_ordinary_user(self):
        """
        Chart API: An ordinary (non-guest) user with access to the deck_multi
        container must not have an inaccessible layer's params/datasource
        leaked just because it's named in the container's `deck_slices` --
        that layer is silently omitted from the result instead.
        """
        admin = self.get_user("admin")
        gamma = self.get_user("gamma")
        layer_visible = self.insert_chart(
            "layer visible",
            [gamma.id],
            1,
            viz_type="deck_scatter",
            params=json.dumps({"viz_type": "deck_scatter"}),
        )
        layer_hidden = self.insert_chart(
            "layer hidden from gamma",
            [admin.id],
            1,
            viz_type="deck_scatter",
            params=json.dumps({"viz_type": "deck_scatter"}),
        )
        container = self.insert_chart(
            "deck multi container for gamma",
            [gamma.id],
            1,
            viz_type="deck_multi",
            params=json.dumps(
                {
                    "viz_type": "deck_multi",
                    "deck_slices": [layer_visible.id, layer_hidden.id],
                }
            ),
        )
        self.login(GAMMA_USERNAME)
        uri = f"api/v1/chart/{container.id}/deck_layers/"
        rv = self.get_assert_metric(uri, "deck_layers")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert [layer["slice_id"] for layer in data["result"]] == [
            layer_visible.id,
        ]

        db.session.delete(layer_visible)
        db.session.delete(layer_hidden)
        db.session.delete(container)
        db.session.commit()

    @pytest.mark.usefixtures(
        "load_energy_table_with_slice",
        "load_birth_names_dashboard_with_slices",
        "load_unicode_dashboard_with_slice",
        "load_world_bank_dashboard_with_slices",
    )
    def test_get_charts(self):
        """
        Chart API: Test get charts
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/chart/"  # noqa: F541
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 33

    @pytest.mark.usefixtures(
        "load_energy_table_with_slice",
        "load_birth_names_dashboard_with_slices",
        "load_unicode_dashboard_with_slice",
        "load_world_bank_dashboard_with_slices",
    )
    def test_get_charts_negative_page_returns_400(self):
        """
        Chart API: Test get charts with a negative page returns 400, not 500

        Regression test: a negative ``page`` in the
        rison query arg used to flow straight into the SQL ``OFFSET`` clause
        (``page * page_size``), which Postgres rejects with
        ``InvalidRowCountInResultOffsetClause``, surfacing as an unhandled
        500 instead of a client error.
        """
        self.login(ADMIN_USERNAME)
        arguments = {"page": -1, "page_size": 10}
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 400
        data = json.loads(rv.data.decode("utf-8"))
        assert "error" in data or "errors" in data

    @pytest.mark.usefixtures(
        "load_energy_table_with_slice",
        "load_birth_names_dashboard_with_slices",
        "load_unicode_dashboard_with_slice",
        "load_world_bank_dashboard_with_slices",
    )
    def test_get_charts_valid_pagination_unaffected(self):
        """
        Chart API: Test valid pagination still works after the negative-page fix
        """
        self.login(ADMIN_USERNAME)
        arguments = {"page": 0, "page_size": 10}
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 33
        assert len(data["result"]) == 10

    @pytest.mark.usefixtures("load_energy_table_with_slice", "add_dashboard_to_chart")
    def test_get_charts_dashboards(self):
        """
        Chart API: Test get charts with related dashboards
        """
        self.login(ADMIN_USERNAME)
        arguments = {
            "filters": [
                {"col": "slice_name", "opr": "eq", "value": self.chart.slice_name}
            ]
        }
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["result"][0]["dashboards"] == [
            {
                "id": self.original_dashboard.id,
                "dashboard_title": self.original_dashboard.dashboard_title,
            }
        ]

    @pytest.mark.usefixtures("load_energy_table_with_slice", "add_dashboard_to_chart")
    def test_get_charts_dashboard_filter(self):
        """
        Chart API: Test get charts with dashboard filter
        """
        self.login(ADMIN_USERNAME)
        arguments = {
            "filters": [
                {
                    "col": "dashboards",
                    "opr": "rel_m_m",
                    "value": self.original_dashboard.id,
                }
            ]
        }
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        result = data["result"]
        assert len(result) == 1
        assert result[0]["slice_name"] == self.chart.slice_name

    @pytest.mark.usefixtures("create_charts_some_with_tags")
    def test_get_charts_tag_filters(self):
        """
        Chart API: Test get charts with tag filters
        """
        # Get custom tags relationship
        tags = {
            "first_tag": db.session.query(Tag).filter(Tag.name == "first_tag").first(),
            "second_tag": db.session.query(Tag)
            .filter(Tag.name == "second_tag")
            .first(),
            "third_tag": db.session.query(Tag).filter(Tag.name == "third_tag").first(),
        }
        chart_tag_relationship = {
            tag.name: db.session.query(Slice.id)
            .join(Slice.tags)
            .filter(Tag.id == tag.id)
            .all()
            for tag in tags.values()
        }

        # Validate API results for each tag
        for tag_name, tag in tags.items():
            expected_charts = chart_tag_relationship[tag_name]

            # Filter by tag ID
            filter_params = get_filter_params("chart_tag_id", tag.id)
            response_by_id = self.get_list("chart", filter_params)
            assert response_by_id.status_code == 200
            data_by_id = json.loads(response_by_id.data.decode("utf-8"))

            # Filter by tag name
            filter_params = get_filter_params("chart_tags", tag.name)
            response_by_name = self.get_list("chart", filter_params)
            assert response_by_name.status_code == 200
            data_by_name = json.loads(response_by_name.data.decode("utf-8"))

            # Compare results
            assert data_by_id["count"] == data_by_name["count"], len(expected_charts)
            assert set(chart["id"] for chart in data_by_id["result"]) == set(  # noqa: C401
                chart["id"] for chart in data_by_name["result"]
            ), set(chart.id for chart in expected_charts)  # noqa: C401

    def test_get_charts_changed_on_delta_humanized_sort_monotonic(self):
        """Regression for #27500: sorting the chart list by
        `changed_on_delta_humanized` desc must yield results whose underlying
        `changed_on` timestamps are monotonically non-increasing. The original
        report shows the humanized column visually out of order, suggesting
        the sort key didn't actually reflect the timestamp."""
        from datetime import timedelta

        admin = self.get_user("admin")
        # Insert two charts with distinct changed_on timestamps. Use raw UPDATE
        # to force the values since assignment alone can be overridden by the
        # before-update hook.
        chart_older = self.insert_chart(
            "regression_27500_older", [admin.id], 1, description="z"
        )
        chart_newer = self.insert_chart(
            "regression_27500_newer", [admin.id], 1, description="z"
        )
        # Use timestamps whose humanized strings sort DIFFERENTLY from their
        # real timestamps under a naive lexical sort. "3 hours ago" vs
        # "5 hours ago": lexical-desc puts "5..." first (older), but
        # timestamp-desc must put "3..." first (newer). If the API ever
        # accidentally sorts by the humanized text instead of the column,
        # this test fails. (Pairs like "now"/"2 days ago" don't discriminate
        # because 'n' > '2' lexically agrees with newest-first.)
        now = naive_utcnow()
        chart_older.changed_on = now - timedelta(hours=5)
        chart_newer.changed_on = now - timedelta(hours=3)
        db.session.commit()

        try:
            self.login(ADMIN_USERNAME)
            arguments = {
                "order_column": "changed_on_delta_humanized",
                "order_direction": "desc",
                "filters": [
                    {
                        "col": "slice_name",
                        "opr": "sw",
                        "value": "regression_27500_",
                    }
                ],
            }
            uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
            rv = self.get_assert_metric(uri, "get_list")
            assert rv.status_code == 200
            data = json.loads(rv.data.decode("utf-8"))

            results = data["result"]
            assert len(results) >= 2, f"expected at least 2 results, got {results}"

            # The two inserted charts should appear in newest-first order.
            indices = {
                row["slice_name"]: i
                for i, row in enumerate(results)
                if row["slice_name"].startswith("regression_27500_")
            }
            ordering = [
                row["slice_name"]
                for row in results
                if row["slice_name"].startswith("regression_27500_")
            ]
            assert (
                indices["regression_27500_newer"] < indices["regression_27500_older"]
            ), f"changed_on_delta_humanized desc sort is wrong: {ordering}; see #27500"
        finally:
            db.session.delete(chart_older)
            db.session.delete(chart_newer)
            db.session.commit()

    def test_get_charts_does_not_load_columns_row_by_row(self):
        """
        Chart API: Test get charts does not lazy-load columns one row at a time
        """
        admin = self.get_user("admin")
        database = Database(
            database_name="row_by_row_database", sqlalchemy_uri="sqlite://"
        )
        db.session.add(database)
        db.session.flush()
        tables = [
            SqlaTable(table_name=f"row_by_row_table{cx}", database=database)
            for cx in range(CHARTS_FIXTURE_COUNT)
        ]
        db.session.add_all(tables)
        db.session.commit()
        charts = [
            self.insert_chart(f"row_by_row{cx}", [admin.id], table.id)
            for cx, table in enumerate(tables)
        ]
        try:
            self.login(ADMIN_USERNAME)
            query = {"page_size": CHARTS_FIXTURE_COUNT}
            with capture_statements() as statements:
                rv = self.client.get(f"api/v1/chart/?q={rison.dumps(query)}")
            # Match any paramstyle (?, %s, %(pk_1)s) and optional quoting.
            row_loads = [
                statement
                for statement in statements
                if re.search(
                    r"FROM [`\"]?(tables|slices)[`\"]?\s+"
                    r"WHERE [`\"]?(tables|slices)[`\"]?\.[`\"]?id[`\"]? = ",
                    statement,
                )
            ]
            assert rv.status_code == 200
            assert len(json.loads(rv.data.decode("utf-8"))["result"]) == len(charts)
            assert row_loads == []
        finally:
            for chart in charts:
                db.session.delete(chart)
            for table in tables:
                db.session.delete(table)
            db.session.delete(database)
            db.session.commit()

    def test_get_list_chart_statement_count_is_per_page(self) -> None:
        """
        Chart API: Test get list does not run a statement per row
        """
        admin = self.get_user("admin")
        database = Database(
            database_name="per_page_database", sqlalchemy_uri="sqlite://"
        )
        db.session.add(database)
        db.session.flush()
        # One dataset for every chart: row level filters are fetched once per
        # dataset, so a shared dataset isolates the per-row costs.
        table = SqlaTable(table_name="per_page_table", database=database)
        db.session.add(table)
        db.session.commit()
        charts = [
            self.insert_chart(f"per_page{cx}", [admin.id], table.id)
            for cx in range(CHARTS_FIXTURE_COUNT)
        ]
        page_sizes = (1, CHARTS_FIXTURE_COUNT)

        def get_list(page_size: int) -> TestResponse:
            query = {
                "page_size": page_size,
                "filters": [{"col": "slice_name", "opr": "sw", "value": "per_page"}],
            }
            return self.client.get(f"api/v1/chart/?q={rison.dumps(query)}")

        try:
            self.login(ADMIN_USERNAME)
            get_list(page_sizes[0])
            counts = {}
            for page_size in page_sizes:
                with capture_statements() as statements:
                    rv = get_list(page_size)
                assert rv.status_code == 200
                result = json.loads(rv.data.decode("utf-8"))["result"]
                assert len(result) == page_size
                assert all(chart["thumbnail_url"] for chart in result)
                counts[page_size] = len(statements)
            assert counts[page_sizes[0]] == counts[page_sizes[1]]
        finally:
            for chart in charts:
                db.session.delete(chart)
            db.session.delete(table)
            db.session.delete(database)
            db.session.commit()

    def test_get_list_chart_statement_count_is_per_page_across_datasets(self) -> None:
        """
        Chart API: Test get list does not run a statement per dataset
        """
        admin = self.get_user("admin")
        database = Database(
            database_name="per_dataset_database", sqlalchemy_uri="sqlite://"
        )
        db.session.add(database)
        db.session.flush()
        # One dataset per chart: the row level filters of every dataset on the
        # page are fetched together, so the count does not grow with the page.
        tables = [
            SqlaTable(table_name=f"per_dataset_table{cx}", database=database)
            for cx in range(CHARTS_FIXTURE_COUNT)
        ]
        db.session.add_all(tables)
        db.session.commit()
        charts = [
            self.insert_chart(f"per_dataset{cx}", [admin.id], table.id)
            for cx, table in enumerate(tables)
        ]
        page_sizes = (1, 2, CHARTS_FIXTURE_COUNT)

        def get_list(page_size: int) -> TestResponse:
            query = {
                "page_size": page_size,
                "filters": [{"col": "slice_name", "opr": "sw", "value": "per_dataset"}],
            }
            return self.client.get(f"api/v1/chart/?q={rison.dumps(query)}")

        try:
            self.login(ADMIN_USERNAME)
            get_list(page_sizes[0])
            counts = {}
            for page_size in page_sizes:
                # The test's app context outlives each request, and so would
                # the filters it cached: start every request without them.
                g.pop("_rls_filter_cache", None)
                with capture_statements() as statements:
                    rv = get_list(page_size)
                assert rv.status_code == 200
                result = json.loads(rv.data.decode("utf-8"))["result"]
                assert len(result) == page_size
                assert all(chart["thumbnail_url"] for chart in result)
                counts[page_size] = len(statements)
            assert len(set(counts.values())) == 1, counts
            # Each digest on the page is the one the chart gets on its own.
            digests = {
                chart["id"]: chart["thumbnail_url"].rstrip("/").split("/")[-1]
                for chart in result
            }
            with override_user(admin):
                for chart in charts:
                    g.pop("_rls_filter_cache", None)
                    assert digests[chart.id] == chart.digest
        finally:
            for chart in charts:
                db.session.delete(chart)
            for table in tables:
                db.session.delete(table)
            db.session.delete(database)
            db.session.commit()

    def test_get_list_chart_rls_prefetch_follows_response_columns(self) -> None:
        """
        Chart API: Test get list fetches row level filters only for a response
        that carries ``thumbnail_url``
        """
        admin = self.get_user("admin")
        database = Database(
            database_name="response_columns_database", sqlalchemy_uri="sqlite://"
        )
        db.session.add(database)
        db.session.flush()
        tables = [
            SqlaTable(table_name=f"response_columns_table{cx}", database=database)
            for cx in range(3)
        ]
        db.session.add_all(tables)
        db.session.commit()
        charts = [
            self.insert_chart(f"response_columns{cx}", [admin.id], table.id)
            for cx, table in enumerate(tables)
        ]
        datasource_columns = ["datasource_id", "datasource_type"]
        # (column arguments, status, whether the rows carry ``thumbnail_url``)
        cases: list[tuple[dict[str, list[str]], int, bool]] = [
            ({}, 200, True),
            ({"columns": ["id", "slice_name", "viz_type"]}, 200, False),
            ({"columns": ["id", "thumbnail_url"]}, 200, True),
            # ``select_columns`` keeps the columns loading a chart needs
            ({"select_columns": ["id", *datasource_columns]}, 200, False),
            (
                {"select_columns": ["id", "thumbnail_url", *datasource_columns]},
                200,
                True,
            ),
            # Nothing left after pruning: the default list schema is served
            ({"columns": ["not_a_column"]}, 200, True),
            ({"select_columns": ["not_a_column"]}, 200, True),
            ({"columns": ["id"], "select_columns": ["thumbnail_url"]}, 400, False),
        ]

        try:
            self.login(ADMIN_USERNAME)
            for column_args, status, has_thumbnail_url in cases:
                query = {
                    "filters": [
                        {"col": "slice_name", "opr": "sw", "value": "response_columns"}
                    ],
                    **column_args,
                }
                # The test's app context outlives each request, and so would
                # the filters it cached: start every request without them.
                g.pop("_rls_filter_cache", None)
                with (
                    patch(
                        "superset.charts.api.prefetch_chart_digest_rls",
                        wraps=prefetch_chart_digest_rls,
                    ) as prefetch,
                    capture_statements() as statements,
                ):
                    rv = self.client.get(f"api/v1/chart/?q={rison.dumps(query)}")
                assert rv.status_code == status, column_args
                if status == 200:
                    result = json.loads(rv.data.decode("utf-8"))["result"]
                    assert len(result) == len(charts), column_args
                    assert all(
                        ("thumbnail_url" in chart) is has_thumbnail_url
                        for chart in result
                    ), column_args
                rls_statements = [
                    statement
                    for statement in statements
                    if "rls_filter_tables" in statement
                ]
                # One statement for the whole page when the digests are
                # computed, none when no digest is.
                assert prefetch.call_count == int(has_thumbnail_url), column_args
                assert len(rls_statements) == int(has_thumbnail_url), column_args
        finally:
            for chart in charts:
                db.session.delete(chart)
            for table in tables:
                db.session.delete(table)
            db.session.delete(database)
            db.session.commit()

    def test_get_charts_changed_on(self):
        """
        Dashboard API: Test get charts changed on
        """
        admin = self.get_user("admin")
        chart = self.insert_chart("foo_a", [admin.id], 1, description="ZY_bar")

        self.login(ADMIN_USERNAME)

        arguments = {
            "order_column": "changed_on_delta_humanized",
            "order_direction": "desc",
        }
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"

        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["result"][0]["changed_on_delta_humanized"] in (
            "now",
            "a second ago",
        )

        # rollback changes
        db.session.delete(chart)
        db.session.commit()

    @pytest.mark.usefixtures(
        "load_world_bank_dashboard_with_slices",
        "load_birth_names_dashboard_with_slices",
    )
    def test_get_charts_filter(self):
        """
        Chart API: Test get charts filter
        """
        self.login(ADMIN_USERNAME)
        arguments = {"filters": [{"col": "slice_name", "opr": "sw", "value": "G"}]}
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 5

    def test_chart_list_openapi_documents_viz_type_order(self):
        """Chart API: display ordering is part of the documented list contract."""
        self.login(ADMIN_USERNAME)
        rv = self.client.get("api/v1/_openapi")

        assert rv.status_code == 200
        spec = json.loads(rv.data.decode("utf-8"))
        query_parameter = spec["paths"]["/api/v1/chart/"]["get"]["parameters"][0]
        assert query_parameter["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/chart_get_list_schema"
        }
        viz_type_order = spec["components"]["schemas"]["chart_get_list_schema"][
            "properties"
        ]["viz_type_order"]
        assert viz_type_order == chart_get_list_schema["properties"]["viz_type_order"]

    @pytest.mark.usefixtures("load_energy_table_with_slice")
    def test_get_charts_orders_display_viz_types_before_pagination(self):
        """Chart API: display chart type ordering happens before pagination."""
        admin = self.get_user("admin")
        charts = [
            self.insert_chart("display_type_sort_a", [admin.id], 1, viz_type="slug_a"),
            self.insert_chart(
                "display_type_sort_middle", [admin.id], 1, viz_type="middle"
            ),
            self.insert_chart("display_type_sort_z", [admin.id], 1, viz_type="slug_z"),
            self.insert_chart(
                "display_type_sort_unknown", [admin.id], 1, viz_type="unknown"
            ),
        ]
        self.login(ADMIN_USERNAME)

        arguments = {
            "filters": [
                {
                    "col": "slice_name",
                    "opr": "sw",
                    "value": "display_type_sort_",
                }
            ],
            "order_column": "viz_type",
            "order_direction": "asc",
            "page_size": 2,
            "viz_type_order": ["slug_z", "middle", "slug_a"],
        }

        try:
            for direction, expected in (
                ("asc", ["slug_z", "middle", "slug_a", "unknown"]),
                ("desc", ["unknown", "slug_a", "middle", "slug_z"]),
            ):
                arguments["order_direction"] = direction
                pages = []
                for page in (0, 1):
                    arguments["page"] = page
                    uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
                    rv = self.get_assert_metric(uri, "get_list")
                    assert rv.status_code == 200
                    data = json.loads(rv.data.decode("utf-8"))
                    assert data["count"] == 4
                    pages.extend(item["viz_type"] for item in data["result"])

                assert pages == expected

            arguments.update(
                {
                    "order_column": "slice_name",
                    "order_direction": "asc",
                    "page": 0,
                    "page_size": 4,
                }
            )
            uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
            rv = self.get_assert_metric(uri, "get_list")
            assert rv.status_code == 200
            data = json.loads(rv.data.decode("utf-8"))
            assert [item["slice_name"] for item in data["result"]] == sorted(
                chart.slice_name for chart in charts
            )

            arguments.update(
                {
                    "order_column": "viz_type",
                    "viz_type_order": [],
                }
            )
            uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
            rv = self.get_assert_metric(uri, "get_list")
            assert rv.status_code == 200
            data = json.loads(rv.data.decode("utf-8"))
            assert [item["viz_type"] for item in data["result"]] == [
                "middle",
                "slug_a",
                "slug_z",
                "unknown",
            ]

            arguments.pop("viz_type_order")
            uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
            rv = self.get_assert_metric(uri, "get_list")
            assert rv.status_code == 200
            data = json.loads(rv.data.decode("utf-8"))
            assert [item["viz_type"] for item in data["result"]] == [
                "middle",
                "slug_a",
                "slug_z",
                "unknown",
            ]
        finally:
            for chart in charts:
                db.session.delete(chart)
            db.session.commit()

    @pytest.fixture
    def load_energy_charts(self):
        with app.app_context():
            admin = self.get_user("admin")
            energy_table = (
                db.session.query(SqlaTable)
                .filter_by(table_name="energy_usage")
                .one_or_none()
            )
            energy_table_id = 1
            if energy_table:
                energy_table_id = energy_table.id
            chart1 = self.insert_chart(
                "foo_a", [admin.id], energy_table_id, description="ZY_bar"
            )
            chart2 = self.insert_chart(
                "zy_foo", [admin.id], energy_table_id, description="desc1"
            )
            chart3 = self.insert_chart(
                "foo_b", [admin.id], energy_table_id, description="desc1zy_"
            )
            chart4 = self.insert_chart(
                "foo_c", [admin.id], energy_table_id, viz_type="viz_zy_"
            )
            chart5 = self.insert_chart(
                "bar", [admin.id], energy_table_id, description="foo"
            )

            yield
            # rollback changes
            db.session.delete(chart1)
            db.session.delete(chart2)
            db.session.delete(chart3)
            db.session.delete(chart4)
            db.session.delete(chart5)
            db.session.commit()

    @pytest.mark.usefixtures("load_energy_charts")
    def test_get_charts_custom_filter(self):
        """
        Chart API: Test get charts custom filter
        """

        arguments = {
            "filters": [{"col": "slice_name", "opr": "chart_all_text", "value": "zy_"}],
            "order_column": "slice_name",
            "order_direction": "asc",
            "keys": ["none"],
            "columns": ["slice_name", "description", "viz_type"],
        }
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 4

        expected_response = [
            {"description": "ZY_bar", "slice_name": "foo_a", "viz_type": None},
            {"description": "desc1zy_", "slice_name": "foo_b", "viz_type": None},
            {"description": None, "slice_name": "foo_c", "viz_type": "viz_zy_"},
            {"description": "desc1", "slice_name": "zy_foo", "viz_type": None},
        ]
        for index, item in enumerate(data["result"]):
            assert item["description"] == expected_response[index]["description"]
            assert item["slice_name"] == expected_response[index]["slice_name"]
            assert item["viz_type"] == expected_response[index]["viz_type"]

    @pytest.mark.usefixtures("load_energy_table_with_slice", "load_energy_charts")
    def test_admin_gets_filtered_energy_slices(self):
        # test filtering on datasource_name
        arguments = {
            "filters": [
                {
                    "col": "slice_name",
                    "opr": "chart_all_text",
                    "value": "energy",
                }
            ],
            "keys": ["none"],
            "columns": ["slice_name", "description", "table.table_name"],
        }
        self.login(ADMIN_USERNAME)

        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        data = rv.json
        assert rv.status_code == 200
        assert data["count"] > 0
        for chart in data["result"]:
            assert (
                "energy"
                in " ".join(
                    [
                        chart["slice_name"] or "",
                        chart["description"] or "",
                        chart["table"]["table_name"] or "",
                    ]
                ).lower()
            )

    @pytest.mark.usefixtures("create_certified_charts")
    def test_gets_certified_charts_filter(self):
        arguments = {
            "filters": [
                {
                    "col": "id",
                    "opr": "chart_is_certified",
                    "value": True,
                }
            ],
            "keys": ["none"],
            "columns": ["slice_name"],
        }
        self.login(ADMIN_USERNAME)

        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == CHARTS_FIXTURE_COUNT

    @pytest.mark.usefixtures("create_charts")
    def test_gets_not_certified_charts_filter(self):
        arguments = {
            "filters": [
                {
                    "col": "id",
                    "opr": "chart_is_certified",
                    "value": False,
                }
            ],
            "keys": ["none"],
            "columns": ["slice_name"],
        }
        self.login(ADMIN_USERNAME)

        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 17

    @pytest.mark.usefixtures("load_energy_charts")
    def test_user_gets_none_filtered_energy_slices(self):
        # test filtering on datasource_name
        arguments = {
            "filters": [
                {
                    "col": "slice_name",
                    "opr": "chart_all_text",
                    "value": "energy",
                }
            ],
            "keys": ["none"],
            "columns": ["slice_name"],
        }

        self.login(GAMMA_USERNAME)
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 0

    @pytest.mark.usefixtures("load_energy_charts")
    def test_user_gets_all_charts(self):
        # test filtering on datasource_name
        gamma_user = security_manager.find_user(username="gamma")

        def count_charts():
            uri = "api/v1/chart/"
            rv = self.client.get(uri, "get_list")
            assert rv.status_code == 200
            data = rv.get_json()
            return data["count"]

        with self.temporary_user(gamma_user, login=True):
            assert count_charts() == 0

        perm = ("all_database_access", "all_database_access")
        with self.temporary_user(gamma_user, extra_pvms=[perm], login=True):
            assert count_charts() > 0

        perm = ("all_datasource_access", "all_datasource_access")
        with self.temporary_user(gamma_user, extra_pvms=[perm], login=True):
            assert count_charts() > 0

        # Back to normal
        with self.temporary_user(gamma_user, login=True):
            assert count_charts() == 0

    @pytest.mark.usefixtures("create_charts")
    def test_get_charts_favorite_filter(self):
        """
        Chart API: Test get charts favorite filter
        """
        admin = self.get_user("admin")
        users_favorite_query = db.session.query(FavStar.obj_id).filter(
            and_(FavStar.user_id == admin.id, FavStar.class_name == "slice")
        )
        expected_models = (
            db.session.query(Slice)
            .filter(and_(Slice.id.in_(users_favorite_query)))
            .order_by(Slice.slice_name.asc())
            .all()
        )

        arguments = {
            "filters": [{"col": "id", "opr": "chart_is_favorite", "value": True}],
            "order_column": "slice_name",
            "order_direction": "asc",
            "keys": ["none"],
            "columns": ["slice_name"],
        }
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert len(expected_models) == data["count"]

        for i, expected_model in enumerate(expected_models):
            assert expected_model.slice_name == data["result"][i]["slice_name"]

        # Test not favorite charts
        expected_models = (
            db.session.query(Slice)
            .filter(and_(~Slice.id.in_(users_favorite_query)))
            .order_by(Slice.slice_name.asc())
            .all()
        )
        arguments["filters"][0]["value"] = False
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert len(expected_models) == data["count"]

    @pytest.mark.usefixtures("create_charts_created_by_gamma")
    def test_get_charts_created_by_me_filter(self):
        """
        Chart API: Test get charts with created by me special filter
        """
        gamma_user = self.get_user("gamma")
        expected_models = (
            db.session.query(Slice).filter(Slice.created_by_fk == gamma_user.id).all()
        )
        arguments = {
            "filters": [
                {"col": "created_by", "opr": "chart_created_by_me", "value": "me"}
            ],
            "order_column": "slice_name",
            "order_direction": "asc",
            "keys": ["none"],
            "columns": ["slice_name"],
        }
        self.login(gamma_user.username)
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert len(expected_models) == data["count"]
        for i, expected_model in enumerate(expected_models):
            assert expected_model.slice_name == data["result"][i]["slice_name"]

    @pytest.mark.usefixtures("create_charts")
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
                    FavStar.class_name == FavStarClassName.CHART,
                )
            )
            .all()
        ]

        assert users_favorite_ids
        arguments = [s.id for s in db.session.query(Slice.id).all()]
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/favorite_status/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        for res in data["result"]:
            if res["id"] in users_favorite_ids:
                assert res["value"]

    def test_add_favorite(self):
        """
        Dataset API: Test add chart to favorites
        """
        chart = Slice(
            id=100,
            datasource_id=1,
            datasource_type="table",
            datasource_name="tmp_perm_table",
            slice_name="slice_name",
        )
        db.session.add(chart)
        db.session.commit()

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/favorite_status/?q={rison.dumps([chart.id])}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        for res in data["result"]:
            assert res["value"] is False

        uri = f"api/v1/chart/{chart.id}/favorites/"
        self.client.post(uri)

        uri = f"api/v1/chart/favorite_status/?q={rison.dumps([chart.id])}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        for res in data["result"]:
            assert res["value"] is True

        db.session.delete(chart)
        db.session.commit()

    def test_remove_favorite(self):
        """
        Dataset API: Test remove chart from favorites
        """
        chart = Slice(
            id=100,
            datasource_id=1,
            datasource_type="table",
            datasource_name="tmp_perm_table",
            slice_name="slice_name",
        )
        db.session.add(chart)
        db.session.commit()

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/chart/{chart.id}/favorites/"
        self.client.post(uri)

        uri = f"api/v1/chart/favorite_status/?q={rison.dumps([chart.id])}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        for res in data["result"]:
            assert res["value"] is True

        uri = f"api/v1/chart/{chart.id}/favorites/"
        self.client.delete(uri)

        uri = f"api/v1/chart/favorite_status/?q={rison.dumps([chart.id])}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        for res in data["result"]:
            assert res["value"] is False

        db.session.delete(chart)
        db.session.commit()

    def test_get_time_range(self):
        """
        Chart API: Test get actually time range from human readable string
        """
        self.login(ADMIN_USERNAME)
        humanize_time_range = "100 years ago : now"
        uri = f"api/v1/time_range/?q={rison.dumps(humanize_time_range)}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert "since" in data["result"][0]
        assert "until" in data["result"][0]
        assert "timeRange" in data["result"][0]

        humanize_time_range = [
            {"timeRange": "2021-01-01 : 2022-02-01"},
            {"timeRange": "2022-01-01 : 2023-02-01"},
        ]
        uri = f"api/v1/time_range/?q={rison.dumps(humanize_time_range)}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert len(data["result"]) == 2
        assert "since" in data["result"][0]
        assert "until" in data["result"][0]
        assert "timeRange" in data["result"][0]

        humanize_time_range = [
            {"timeRange": "2021-01-01 : 2022-02-01", "shift": "1 year ago"},
            {"timeRange": "2022-01-01 : 2023-02-01", "shift": "2 year ago"},
        ]
        uri = f"api/v1/time_range/?q={rison.dumps(humanize_time_range)}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert len(data["result"]) == 2
        assert "since" in data["result"][0]
        assert "until" in data["result"][0]
        assert "timeRange" in data["result"][0]
        assert "shift" in data["result"][0]

    def test_query_form_data(self):
        """
        Chart API: Test query form data
        """
        self.login(ADMIN_USERNAME)
        slice = db.session.query(Slice).first()
        uri = f"api/v1/form_data/?slice_id={slice.id if slice else None}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert rv.content_type == "application/json; charset=utf-8"
        if slice:
            assert data["slice_id"] == slice.id

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_query_form_data_no_data_access(self):
        """
        Chart API: query_form_data must refuse callers without
        datasource_access on the chart's underlying dataset. Mirrors
        the existing test_get_chart_no_data_access guard on
        ChartRestApi (which also returns 404 to avoid leaking chart
        existence to unauthorised callers).
        """
        self.login(GAMMA_USERNAME)
        chart_no_access = (
            db.session.query(Slice)
            .filter_by(slice_name="Girl Name Cloud")
            .one_or_none()
        )
        assert chart_no_access is not None, (
            "fixture load_birth_names_dashboard_with_slices did not "
            "create the 'Girl Name Cloud' slice"
        )
        uri = f"api/v1/form_data/?slice_id={chart_no_access.id}"
        rv = self.client.get(uri)
        # Match ChartRestApi.get: 404 for both missing AND forbidden so
        # the endpoint cannot be used to enumerate chart IDs.
        assert rv.status_code == 404, (
            f"Gamma user without datasource_access should get 404 "
            f"(status={rv.status_code}, body={rv.data[:200]!r})"
        )
        # Defence in depth: even if a future regression returns a non-
        # 200 status with a partially-filled error envelope, ensure the
        # caller cannot recover form_data fields.
        assert b"datasource" not in rv.data
        assert b"adhoc_filters" not in rv.data
        assert b"viz_type" not in rv.data

    def test_query_form_data_missing_slice(self):
        """
        Chart API: a non-existent slice_id must return the same 404 as a
        forbidden one, so the status code cannot be used to enumerate
        which slice IDs exist.
        """
        self.login(ADMIN_USERNAME)
        max_id = db.session.query(func.max(Slice.id)).scalar() or 0
        uri = f"api/v1/form_data/?slice_id={max_id + 10_000}"
        rv = self.client.get(uri)
        assert rv.status_code == 404

    @pytest.mark.usefixtures(
        "load_unicode_dashboard_with_slice",
        "load_energy_table_with_slice",
        "load_world_bank_dashboard_with_slices",
        "load_birth_names_dashboard_with_slices",
    )
    def test_get_charts_page(self):
        """
        Chart API: Test get charts filter
        """
        # Assuming we have 33 sample charts
        self.login(ADMIN_USERNAME)
        arguments = {"page_size": 10, "page": 0}
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert len(data["result"]) == 10

        arguments = {"page_size": 10, "page": 3}
        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert len(data["result"]) == 3

    def test_get_charts_no_data_access(self):
        """
        Chart API: Test get charts no data access
        """
        self.login(GAMMA_USERNAME)
        uri = "api/v1/chart/"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 0

    def test_export_chart(self):
        """
        Chart API: Test export chart
        """
        example_chart = db.session.query(Slice).all()[0]
        argument = [example_chart.id]
        uri = f"api/v1/chart/export/?q={rison.dumps(argument)}"

        self.login(ADMIN_USERNAME)
        rv = self.get_assert_metric(uri, "export")

        assert rv.status_code == 200

        buf = BytesIO(rv.data)
        assert is_zipfile(buf)

    def test_export_chart_not_found(self):
        """
        Chart API: Test export chart not found
        """
        # Just one does not exist and we get 404
        argument = [-1, 1]
        uri = f"api/v1/chart/export/?q={rison.dumps(argument)}"
        self.login(ADMIN_USERNAME)
        rv = self.get_assert_metric(uri, "export")

        assert rv.status_code == 404

    def test_export_chart_gamma(self):
        """
        Chart API: Test export chart has gamma
        """
        example_chart = db.session.query(Slice).all()[0]
        argument = [example_chart.id]
        uri = f"api/v1/chart/export/?q={rison.dumps(argument)}"

        self.login(GAMMA_USERNAME)
        rv = self.client.get(uri)

        assert rv.status_code == 404

    @patch("superset.commands.database.importers.v1.utils.add_permissions")
    def test_import_chart(self, mock_add_permissions):
        """
        Chart API: Test import chart
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/chart/import/"

        buf = self.create_import_v1_zip_file("chart")
        form_data = {
            "formData": (buf, "chart_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert response == {"message": "OK", "warnings": []}

        database = (
            db.session.query(Database).filter_by(uuid=database_config["uuid"]).one()
        )
        assert database.database_name == "imported_database"

        assert len(database.tables) == 1
        dataset = database.tables[0]
        assert dataset.table_name == "imported_dataset"
        assert str(dataset.uuid) == dataset_config["uuid"]

        chart = db.session.query(Slice).filter_by(uuid=chart_config["uuid"]).one()
        assert chart.table == dataset

        db.session.delete(chart)
        db.session.commit()
        db.session.delete(dataset)
        db.session.commit()
        db.session.delete(database)
        db.session.commit()

    @patch("superset.commands.database.importers.v1.utils.add_permissions")
    def test_import_chart_overwrite(self, mock_add_permissions):
        """
        Chart API: Test import existing chart
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/chart/import/"

        buf = self.create_import_v1_zip_file("chart")
        form_data = {
            "formData": (buf, "chart_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert response == {"message": "OK", "warnings": []}

        # import again without overwrite flag
        buf = self.create_import_v1_zip_file("chart")
        form_data = {
            "formData": (buf, "chart_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 422
        assert len(response["errors"]) == 1
        error = response["errors"][0]
        assert error["message"].startswith("Error importing chart")
        assert error["error_type"] == "GENERIC_COMMAND_ERROR"
        assert error["level"] == "warning"
        assert "charts/chart.yaml" in str(error["extra"])
        assert "Chart already exists and `overwrite=true` was not passed" in str(
            error["extra"]
        )
        assert error["extra"]["issue_codes"][0]["code"] == 1010

        # import with overwrite flag
        buf = self.create_import_v1_zip_file("chart")
        form_data = {
            "formData": (buf, "chart_export.zip"),
            "overwrite": "true",
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert response == {"message": "OK", "warnings": []}

        # clean up
        database = (
            db.session.query(Database).filter_by(uuid=database_config["uuid"]).one()
        )
        dataset = database.tables[0]
        chart = db.session.query(Slice).filter_by(uuid=chart_config["uuid"]).one()

        db.session.delete(chart)
        db.session.commit()
        db.session.delete(dataset)
        db.session.commit()
        db.session.delete(database)
        db.session.commit()

    @patch("superset.commands.database.importers.v1.utils.add_permissions")
    def test_import_chart_ignore_unknown_fields(self, mock_add_permissions):
        """
        Chart API: Test import skips unknown fields with ignore_unknown_fields
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/chart/import/"

        buf = self.create_import_v1_zip_file(
            "chart", databases=[{**database_config, "cluster": "test"}]
        )
        form_data = {
            "formData": (buf, "chart_export.zip"),
            "ignore_unknown_fields": "true",
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert response == {
            "message": "OK",
            "warnings": ["databases/chart_1.yaml: cluster"],
        }

        # clean up
        database = (
            db.session.query(Database).filter_by(uuid=database_config["uuid"]).one()
        )
        dataset = database.tables[0]
        chart = db.session.query(Slice).filter_by(uuid=chart_config["uuid"]).one()

        db.session.delete(chart)
        db.session.commit()
        db.session.delete(dataset)
        db.session.commit()
        db.session.delete(database)
        db.session.commit()

    @patch("superset.commands.database.importers.v1.utils.add_permissions")
    def test_import_chart_invalid(self, mock_add_permissions):
        """
        Chart API: Test import invalid chart
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/chart/import/"

        buf = self.create_import_v1_zip_file("dataset", charts=[chart_config])
        form_data = {
            "formData": (buf, "chart_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 422
        assert len(response["errors"]) == 1
        error = response["errors"][0]
        assert error["message"].startswith("Error importing chart")
        assert error["error_type"] == "GENERIC_COMMAND_ERROR"
        assert error["level"] == "warning"
        assert "metadata.yaml" in error["extra"]
        assert error["extra"]["metadata.yaml"] == {"type": ["Must be equal to Slice."]}
        assert error["extra"]["issue_codes"][0]["code"] == 1010

    def test_gets_created_by_user_charts_filter(self):
        arguments = {
            "filters": [{"col": "id", "opr": "chart_has_created_by", "value": True}],
            "keys": ["none"],
            "columns": ["slice_name"],
        }
        self.login(ADMIN_USERNAME)

        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 8

    def test_gets_not_created_by_user_charts_filter(self):
        arguments = {
            "filters": [{"col": "id", "opr": "chart_has_created_by", "value": False}],
            "keys": ["none"],
            "columns": ["slice_name"],
        }
        self.login(ADMIN_USERNAME)

        uri = f"api/v1/chart/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 8

    @pytest.mark.usefixtures("create_charts")
    def test_gets_owned_created_favorited_by_me_filter(self):
        """
        Chart API: Test ChartOwnedCreatedFavoredByMeFilter
        """
        self.login(ADMIN_USERNAME)
        arguments = {
            "filters": [
                {
                    "col": "id",
                    "opr": "chart_owned_created_favored_by_me",
                    "value": True,
                }
            ],
            "order_column": "slice_name",
            "order_direction": "asc",
            "page": 0,
            "page_size": 25,
        }
        rv = self.client.get(f"api/v1/chart/?q={rison.dumps(arguments)}")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))

        # Verify the fixture charts are in the results
        result_names = {r["slice_name"] for r in data["result"]}
        assert "name0" in result_names

    @parameterized.expand(
        [
            "Pivot Table v2",  # Non-legacy charts
        ],
    )
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_warm_up_cache(self, slice_name):
        self.login(ADMIN_USERNAME)
        slc = self.get_slice(slice_name)
        rv = self.client.put("/api/v1/chart/warm_up_cache", json={"chart_id": slc.id})
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))

        assert data["result"] == [
            {"chart_id": slc.id, "viz_error": None, "viz_status": "success"}
        ]

        dashboard = self.get_dash_by_slug("births")

        rv = self.client.put(
            "/api/v1/chart/warm_up_cache",
            json={"chart_id": slc.id, "dashboard_id": dashboard.id},
        )
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["result"] == [
            {"chart_id": slc.id, "viz_error": None, "viz_status": "success"}
        ]

        rv = self.client.put(
            "/api/v1/chart/warm_up_cache",
            json={
                "chart_id": slc.id,
                "dashboard_id": dashboard.id,
                "extra_filters": json.dumps(
                    [{"col": "name", "op": "in", "val": ["Jennifer"]}]
                ),
            },
        )
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["result"] == [
            {"chart_id": slc.id, "viz_error": None, "viz_status": "success"}
        ]

    @parameterized.expand(
        [
            (None,),  # chart saved without a time range
            ("2000-01-01 : 2005-01-01",),  # chart saved with a bounded range
            ("No filter",),  # chart saved with an unbounded range
        ]
    )
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_warm_up_cache_native_defaults_hit_browser_query_cache(
        self, chart_time_range: str | None
    ) -> None:
        self.login(ADMIN_USERNAME)
        chart = self.get_slice("Pivot Table v2")
        dashboard = self.get_dash_by_slug("births")

        saved_query_context = json.loads(chart.query_context)
        chart_filter = {"col": "name", "op": "!=", "val": "__missing_name__"}
        chart_filters = [chart_filter]
        if chart_time_range is not None:
            chart_filters.append(
                {"col": "ds", "op": "TEMPORAL_RANGE", "val": chart_time_range}
            )
        for query in saved_query_context["queries"]:
            query["filters"] = [*(query.get("filters") or []), *chart_filters]
            if chart_time_range is not None:
                query["time_range"] = chart_time_range
        chart.query_context = json.dumps(saved_query_context)

        metadata = json.loads(dashboard.json_metadata or "{}")
        legacy_filter = {"col": "name", "op": "in", "val": ["Alice"]}
        metadata["default_filters"] = json.dumps(
            {"-1": {legacy_filter["col"]: legacy_filter["val"]}}
        )
        metadata["filter_scopes"] = {}
        native_filter = {"col": "gender", "op": "IN", "val": ["girl"]}
        metadata["native_filter_configuration"] = [
            {
                "id": "NATIVE_FILTER-gender",
                "name": "Gender",
                "type": "NATIVE_FILTER",
                "filterType": "filter_select",
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                "targets": [
                    {
                        "datasetId": chart.datasource_id,
                        "column": {"name": "gender"},
                    }
                ],
                "defaultDataMask": {
                    "extraFormData": {"filters": [native_filter]},
                    "filterState": {"value": ["girl"]},
                },
                "controlValues": {},
            }
        ]
        dashboard.json_metadata = json.dumps(metadata)
        db.session.commit()

        warm_up_response = self.client.put(
            "/api/v1/chart/warm_up_cache",
            json={"chart_id": chart.id, "dashboard_id": dashboard.id},
        )
        assert warm_up_response.status_code == 200
        assert warm_up_response.json["result"] == [
            {"chart_id": chart.id, "viz_error": None, "viz_status": "success"}
        ]

        # The dashboard marks its filter clauses as isExtra
        dashboard_clauses = [
            {"col": "name", "op": "in", "val": ["Alice"], "isExtra": True},
            {"col": "gender", "op": "IN", "val": ["girl"], "isExtra": True},
        ]
        browser_query_context = json.loads(chart.query_context)
        browser_query_context["force"] = False
        for query in browser_query_context["queries"]:
            query["filters"] = [*dashboard_clauses, *(query.get("filters") or [])]

        assert browser_query_context["queries"][0]["filters"] == [
            *dashboard_clauses,
            *chart_filters,
        ]

        chart_data_response = self.client.post(
            "/api/v1/chart/data",
            json=browser_query_context,
        )
        assert chart_data_response.status_code == 200
        assert chart_data_response.json["result"][0]["is_cached"] is True

    @parameterized.expand(
        [
            (None,),  # chart saved without a time range
            ("2000-01-01 : 2005-01-01",),  # chart saved with a bounded range
            ("No filter",),  # chart saved with an unbounded range
        ]
    )
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_warm_up_cache_native_time_range_default_hits_browser_query_cache(
        self, chart_time_range: str | None
    ) -> None:
        self.login(ADMIN_USERNAME)
        chart = self.get_slice("Pivot Table v2")
        dashboard = self.get_dash_by_slug("births")
        dashboard_time_range = "2005-01-01 : 2010-01-01"

        saved_query_context = json.loads(chart.query_context)
        chart_filter = {"col": "name", "op": "!=", "val": "__missing_name__"}
        chart_filters = [chart_filter]
        if chart_time_range is not None:
            chart_filters.append(
                {"col": "ds", "op": "TEMPORAL_RANGE", "val": chart_time_range}
            )
        for query in saved_query_context["queries"]:
            query["filters"] = [*(query.get("filters") or []), *chart_filters]
            if chart_time_range is not None:
                query["time_range"] = chart_time_range
        chart.query_context = json.dumps(saved_query_context)

        metadata = json.loads(dashboard.json_metadata or "{}")
        legacy_filter = {"col": "name", "op": "in", "val": ["Alice"]}
        metadata["default_filters"] = json.dumps(
            {"-1": {legacy_filter["col"]: legacy_filter["val"]}}
        )
        metadata["filter_scopes"] = {}
        native_filter = {"col": "gender", "op": "IN", "val": ["girl"]}
        metadata["native_filter_configuration"] = [
            {
                "id": "NATIVE_FILTER-gender",
                "name": "Gender",
                "type": "NATIVE_FILTER",
                "filterType": "filter_select",
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                "targets": [
                    {
                        "datasetId": chart.datasource_id,
                        "column": {"name": "gender"},
                    }
                ],
                "defaultDataMask": {
                    "extraFormData": {"filters": [native_filter]},
                    "filterState": {"value": ["girl"]},
                },
                "controlValues": {},
            },
            {
                "id": "NATIVE_FILTER-time",
                "name": "Time range",
                "type": "NATIVE_FILTER",
                "filterType": "filter_time",
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                "targets": [{}],
                "defaultDataMask": {
                    "extraFormData": {"time_range": dashboard_time_range},
                    "filterState": {"value": dashboard_time_range},
                },
                "controlValues": {},
            },
        ]
        dashboard.json_metadata = json.dumps(metadata)
        db.session.commit()

        warm_up_response = self.client.put(
            "/api/v1/chart/warm_up_cache",
            json={"chart_id": chart.id, "dashboard_id": dashboard.id},
        )
        assert warm_up_response.status_code == 200
        assert warm_up_response.json["result"] == [
            {"chart_id": chart.id, "viz_error": None, "viz_status": "success"}
        ]

        # The dashboard's initial load sends its Time Range default per query,
        # and the default in extra_form_data, ahead of the chart's saved filters.
        # It marks its filter clauses as isExtra
        dashboard_clauses = [
            {"col": "name", "op": "in", "val": ["Alice"], "isExtra": True},
            {"col": "gender", "op": "IN", "val": ["girl"], "isExtra": True},
        ]
        browser_query_context = json.loads(chart.query_context)
        browser_query_context["force"] = False
        browser_query_context["form_data"] = {
            "extra_form_data": {"time_range": dashboard_time_range}
        }
        for query in browser_query_context["queries"]:
            query["time_range"] = dashboard_time_range
            query["filters"] = [*dashboard_clauses, *(query.get("filters") or [])]

        assert browser_query_context["queries"][0]["filters"] == [
            *dashboard_clauses,
            *chart_filters,
        ]

        chart_data_response = self.client.post(
            "/api/v1/chart/data",
            json=browser_query_context,
        )
        assert chart_data_response.status_code == 200
        assert chart_data_response.json["result"][0]["is_cached"] is True

    @parameterized.expand(
        [
            ({"time_grain_sqla": "P1Y"},),  # Time Grain default
            ({"granularity_sqla": "ds_alt"},),  # Time Column default
            ({"time_grain_sqla": "P1Y", "granularity_sqla": "ds_alt"},),  # both
        ]
    )
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_warm_up_cache_native_time_grain_and_column_defaults_hit_browser_query_cache(  # noqa: E501
        self, dashboard_defaults: dict[str, str]
    ) -> None:
        self.login(ADMIN_USERNAME)
        chart = self.get_slice("Pivot Table v2")
        dashboard = self.get_dash_by_slug("births")

        # A second temporal column, so a Time Column default differs from the
        # x-axis and the query factory swaps the axis to it
        alt_column = TableColumn(
            column_name="ds_alt",
            type="TIMESTAMP",
            expression="ds",
            is_dttm=True,
            table=chart.datasource,
        )
        db.session.add(alt_column)

        # A chart with a temporal x-axis on ds, saved with a daily grain and no
        # Time Column of its own
        saved_query_context = json.loads(chart.query_context)
        saved_query_context["form_data"] = {
            **(saved_query_context.get("form_data") or {}),
            "x_axis": "ds",
        }
        for query in saved_query_context["queries"]:
            query["columns"] = [
                {
                    "columnType": "BASE_AXIS",
                    "sqlExpression": "ds",
                    "label": "ds",
                    "expressionType": "SQL",
                    "timeGrain": "P1D",
                },
                "gender",
            ]
            query["extras"] = {"time_grain_sqla": "P1D"}
        chart.query_context = json.dumps(saved_query_context)

        # A dashboard filter clause on the x-axis column, which the factory
        # drops when the Time Column default swaps the axis
        axis_clause = {"col": "ds", "op": "IS NOT NULL"}
        native_filters = {
            "time_grain_sqla": {
                "id": "NATIVE_FILTER-time_grain",
                "name": "Time grain",
                "filterType": "filter_timegrain",
            },
            "granularity_sqla": {
                "id": "NATIVE_FILTER-time_column",
                "name": "Time column",
                "filterType": "filter_timecolumn",
            },
        }
        metadata = json.loads(dashboard.json_metadata or "{}")
        metadata["native_filter_configuration"] = [
            {
                **native_filters[key],
                "type": "NATIVE_FILTER",
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                "targets": [{"datasetId": chart.datasource_id}],
                "defaultDataMask": {
                    "extraFormData": {key: value},
                    "filterState": {"value": [value]},
                },
                "controlValues": {},
            }
            for key, value in dashboard_defaults.items()
        ] + [
            {
                "id": "NATIVE_FILTER-ds",
                "name": "Has date",
                "type": "NATIVE_FILTER",
                "filterType": "filter_select",
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                "targets": [
                    {"datasetId": chart.datasource_id, "column": {"name": "ds"}}
                ],
                "defaultDataMask": {
                    "extraFormData": {"filters": [axis_clause]},
                    "filterState": {"value": ["not null"]},
                },
                "controlValues": {},
            }
        ]
        dashboard.json_metadata = json.dumps(metadata)
        db.session.commit()

        try:
            warm_up_response = self.client.put(
                "/api/v1/chart/warm_up_cache",
                json={"chart_id": chart.id, "dashboard_id": dashboard.id},
            )
            assert warm_up_response.status_code == 200
            assert warm_up_response.json["result"] == [
                {"chart_id": chart.id, "viz_error": None, "viz_status": "success"}
            ]

            # The dashboard's initial load keeps the chart's x_axis in form_data.
            # It sends its filter clause ahead of the saved filters, the Time
            # Grain default in extras and on the x-axis, and the Time Column
            # default as the granularity.
            browser_query_context = json.loads(chart.query_context)
            browser_query_context["force"] = False
            browser_query_context["form_data"] = {
                **browser_query_context["form_data"],
                "extra_form_data": {
                    **dashboard_defaults,
                    "filters": [axis_clause],
                },
            }
            assert browser_query_context["form_data"]["x_axis"] == "ds"
            for query in browser_query_context["queries"]:
                query["filters"] = [
                    {**axis_clause, "isExtra": True},
                    *(query.get("filters") or []),
                ]
                if time_grain := dashboard_defaults.get("time_grain_sqla"):
                    query["extras"] = {"time_grain_sqla": time_grain}
                    query["columns"][0]["timeGrain"] = time_grain
                if time_column := dashboard_defaults.get("granularity_sqla"):
                    query["granularity"] = time_column

            chart_data_response = self.client.post(
                "/api/v1/chart/data",
                json=browser_query_context,
            )
            assert chart_data_response.status_code == 200
            assert chart_data_response.json["result"][0]["is_cached"] is True
        finally:
            db.session.delete(alt_column)
            db.session.commit()

    def test_warm_up_cache_chart_id_required(self):
        self.login(ADMIN_USERNAME)
        rv = self.client.put("/api/v1/chart/warm_up_cache", json={"dashboard_id": 1})
        assert rv.status_code == 400
        data = json.loads(rv.data.decode("utf-8"))
        assert data == {"message": {"chart_id": ["Missing data for required field."]}}

    def test_warm_up_cache_chart_not_found(self):
        self.login(ADMIN_USERNAME)
        rv = self.client.put("/api/v1/chart/warm_up_cache", json={"chart_id": 99999})
        assert rv.status_code == 404
        data = json.loads(rv.data.decode("utf-8"))
        assert data == {"message": "Chart not found"}

    def test_warm_up_cache_payload_validation(self):
        self.login(ADMIN_USERNAME)
        rv = self.client.put(
            "/api/v1/chart/warm_up_cache",
            json={"chart_id": "id", "dashboard_id": "id", "extra_filters": 4},
        )
        assert rv.status_code == 400
        data = json.loads(rv.data.decode("utf-8"))
        assert data == {
            "message": {
                "chart_id": ["Not a valid integer."],
                "dashboard_id": ["Not a valid integer."],
                "extra_filters": ["Not a valid string."],
            }
        }

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_warm_up_cache_error(self) -> None:
        self.login(ADMIN_USERNAME)
        slc = self.get_slice("Pivot Table v2")

        with mock.patch.object(ChartDataCommand, "run") as mock_run:
            mock_run.side_effect = ChartDataQueryFailedError(
                _(
                    "Error: %(error)s",
                    error=_("Empty query?"),
                )
            )

            assert json.loads(
                self.client.put(
                    "/api/v1/chart/warm_up_cache",
                    json={"chart_id": slc.id},
                ).data
            ) == {
                "result": [
                    {
                        "chart_id": slc.id,
                        "viz_error": "Error: Empty query?",
                        "viz_status": None,
                    },
                ],
            }

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_warm_up_cache_no_query_context(self) -> None:
        self.login(ADMIN_USERNAME)
        slc = self.get_slice("Pivot Table v2")

        with mock.patch.object(Slice, "get_query_context") as mock_get_query_context:
            mock_get_query_context.return_value = None

            assert json.loads(
                self.client.put(
                    "/api/v1/chart/warm_up_cache",  # noqa: F541
                    json={"chart_id": slc.id},
                ).data
            ) == {
                "result": [
                    {
                        "chart_id": slc.id,
                        "viz_error": "Chart's query context does not exist. Open the "
                        "chart in Explore once (or re-save it) to generate it.",
                        "viz_status": None,
                    },
                ],
            }

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_warm_up_cache_no_datasource(self) -> None:
        self.login(ADMIN_USERNAME)
        slc = self.get_slice("Top 10 Girl Name Share")

        with mock.patch.object(
            Slice,
            "datasource",
            new_callable=mock.PropertyMock,
        ) as mock_datasource:
            mock_datasource.return_value = None

            assert json.loads(
                self.client.put(
                    "/api/v1/chart/warm_up_cache",  # noqa: F541
                    json={"chart_id": slc.id},
                ).data
            ) == {
                "result": [
                    {
                        "chart_id": slc.id,
                        "viz_error": "Chart's query context does not exist. Open the "
                        "chart in Explore once (or re-save it) to generate it.",
                        "viz_status": None,
                    },
                ],
            }

    @pytest.mark.usefixtures("create_chart_with_tag")
    def test_update_chart_add_tags_can_write_on_tag(self):
        """
        Validates a user with can write on tag permission can
        add tags while updating a chart
        """
        self.login(ADMIN_USERNAME)

        chart = (
            db.session.query(Slice).filter(Slice.slice_name == "chart with tag").first()
        )
        new_tag = db.session.query(Tag).filter(Tag.name == "second_tag").one()

        # get existing tag and add a new one
        new_tags = {tag.id for tag in chart.tags if tag.type == TagType.custom}
        new_tags.add(new_tag.id)
        update_payload = {"tags": list(new_tags)}

        uri = f"api/v1/chart/{chart.id}"
        rv = self.put_assert_metric(uri, update_payload, "put")
        assert rv.status_code == 200
        model = db.session.query(Slice).get(chart.id)

        # Clean up system tags
        tag_list = {tag.id for tag in model.tags if tag.type == TagType.custom}
        assert tag_list == new_tags

    @pytest.mark.usefixtures("create_chart_with_tag")
    def test_update_chart_remove_tags_can_write_on_tag(self):
        """
        Validates a user with can write on tag permission can
        remove tags while updating a chart
        """
        self.login(ADMIN_USERNAME)

        chart = (
            db.session.query(Slice).filter(Slice.slice_name == "chart with tag").first()
        )

        new_tags = [tag.id for tag in chart.tags if tag.type == TagType.custom]
        new_tags.pop()

        update_payload = {"tags": new_tags}

        uri = f"api/v1/chart/{chart.id}"
        rv = self.put_assert_metric(uri, update_payload, "put")
        assert rv.status_code == 200
        model = db.session.query(Slice).get(chart.id)

        # Clean up system tags
        tag_list = [tag.id for tag in model.tags if tag.type == TagType.custom]
        assert tag_list == new_tags

    @pytest.mark.usefixtures("create_chart_with_tag")
    def test_update_chart_add_tags_can_tag_on_chart(self):
        """
        Validates an editor with can tag on chart permission can
        add tags while updating a chart
        """
        self.login(ALPHA_USERNAME)

        alpha_role = security_manager.find_role("Alpha")
        write_tags_perm = security_manager.add_permission_view_menu("can_write", "Tag")
        security_manager.del_permission_role(alpha_role, write_tags_perm)
        assert "can tag on Chart" in str(alpha_role.permissions)

        chart = (
            db.session.query(Slice).filter(Slice.slice_name == "chart with tag").first()
        )
        new_tag = db.session.query(Tag).filter(Tag.name == "second_tag").one()

        # get existing tag and add a new one
        new_tags = {tag.id for tag in chart.tags if tag.type == TagType.custom}
        new_tags.add(new_tag.id)
        update_payload = {"tags": list(new_tags)}

        uri = f"api/v1/chart/{chart.id}"
        rv = self.put_assert_metric(uri, update_payload, "put")
        assert rv.status_code == 200
        model = db.session.query(Slice).get(chart.id)

        # Clean up system tags
        tag_list = {tag.id for tag in model.tags if tag.type == TagType.custom}
        assert tag_list == new_tags

        security_manager.add_permission_role(alpha_role, write_tags_perm)

    @pytest.mark.usefixtures("create_chart_with_tag")
    def test_update_chart_remove_tags_can_tag_on_chart(self):
        """
        Validates an editor with can tag on chart permission can
        remove tags from a chart
        """
        self.login(ALPHA_USERNAME)

        alpha_role = security_manager.find_role("Alpha")
        write_tags_perm = security_manager.add_permission_view_menu("can_write", "Tag")
        security_manager.del_permission_role(alpha_role, write_tags_perm)
        assert "can tag on Chart" in str(alpha_role.permissions)

        chart = (
            db.session.query(Slice).filter(Slice.slice_name == "chart with tag").first()
        )

        update_payload = {"tags": []}

        uri = f"api/v1/chart/{chart.id}"
        rv = self.put_assert_metric(uri, update_payload, "put")
        assert rv.status_code == 200
        model = db.session.query(Slice).get(chart.id)

        # Clean up system tags
        tag_list = [tag.id for tag in model.tags if tag.type == TagType.custom]
        assert tag_list == []

        security_manager.add_permission_role(alpha_role, write_tags_perm)

    @pytest.mark.usefixtures("create_chart_with_tag")
    def test_update_chart_add_tags_missing_permission(self):
        """
        Validates an editor can't add tags to a chart if they don't
        have permission to it
        """
        self.login(ALPHA_USERNAME)

        alpha_role = security_manager.find_role("Alpha")
        write_tags_perm = security_manager.add_permission_view_menu("can_write", "Tag")
        tag_charts_perm = security_manager.add_permission_view_menu("can_tag", "Chart")
        security_manager.del_permission_role(alpha_role, write_tags_perm)
        security_manager.del_permission_role(alpha_role, tag_charts_perm)

        chart = (
            db.session.query(Slice).filter(Slice.slice_name == "chart with tag").first()
        )
        new_tag = db.session.query(Tag).filter(Tag.name == "second_tag").one()

        # get existing tag and add a new one
        new_tags = [tag.id for tag in chart.tags if tag.type == TagType.custom]
        new_tags.append(new_tag.id)
        update_payload = {"tags": new_tags}

        uri = f"api/v1/chart/{chart.id}"
        rv = self.put_assert_metric(uri, update_payload, "put")
        assert rv.status_code == 403
        assert (
            rv.json["message"] == "You do not have permission to manage tags on charts"
        )

        security_manager.add_permission_role(alpha_role, write_tags_perm)
        security_manager.add_permission_role(alpha_role, tag_charts_perm)

    @pytest.mark.usefixtures("create_chart_with_tag")
    def test_update_chart_remove_tags_missing_permission(self):
        """
        Validates an editor can't remove tags from a chart if they don't
        have permission to it
        """
        self.login(ALPHA_USERNAME)

        alpha_role = security_manager.find_role("Alpha")
        write_tags_perm = security_manager.add_permission_view_menu("can_write", "Tag")
        tag_charts_perm = security_manager.add_permission_view_menu("can_tag", "Chart")
        security_manager.del_permission_role(alpha_role, write_tags_perm)
        security_manager.del_permission_role(alpha_role, tag_charts_perm)

        chart = (
            db.session.query(Slice).filter(Slice.slice_name == "chart with tag").first()
        )

        update_payload = {"tags": []}

        uri = f"api/v1/chart/{chart.id}"
        rv = self.put_assert_metric(uri, update_payload, "put")
        assert rv.status_code == 403
        assert (
            rv.json["message"] == "You do not have permission to manage tags on charts"
        )

        security_manager.add_permission_role(alpha_role, write_tags_perm)
        security_manager.add_permission_role(alpha_role, tag_charts_perm)

    @pytest.mark.usefixtures("create_chart_with_tag")
    def test_update_chart_no_tag_changes(self):
        """
        Validates an editor without permission to change tags is able to
        update a chart when tags haven't changed
        """
        self.login(ALPHA_USERNAME)

        alpha_role = security_manager.find_role("Alpha")
        write_tags_perm = security_manager.add_permission_view_menu("can_write", "Tag")
        tag_charts_perm = security_manager.add_permission_view_menu("can_tag", "Chart")
        security_manager.del_permission_role(alpha_role, write_tags_perm)
        security_manager.del_permission_role(alpha_role, tag_charts_perm)

        chart = (
            db.session.query(Slice).filter(Slice.slice_name == "chart with tag").first()
        )
        existing_tags = [tag.id for tag in chart.tags if tag.type == TagType.custom]
        update_payload = {"tags": existing_tags}

        uri = f"api/v1/chart/{chart.id}"
        rv = self.put_assert_metric(uri, update_payload, "put")
        assert rv.status_code == 200

        security_manager.add_permission_role(alpha_role, write_tags_perm)
        security_manager.add_permission_role(alpha_role, tag_charts_perm)

    def test_related_editors_allowed_for_write_user(self):
        """
        Chart API: GET /api/v1/chart/related/editors returns 200 for Admin.
        """
        self.login(ADMIN_USERNAME)
        rv = self.client.get("api/v1/chart/related/editors")
        assert rv.status_code == 200

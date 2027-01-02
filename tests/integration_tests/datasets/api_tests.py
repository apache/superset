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
from __future__ import annotations

import copy
import unittest
from datetime import timedelta
from io import BytesIO
from typing import Any
from unittest.mock import ANY, patch
from zipfile import is_zipfile, ZipFile

import pytest
import rison
import yaml
from freezegun import freeze_time
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload
from sqlalchemy.sql import func
from werkzeug.test import TestResponse

from superset.commands.dataset.exceptions import DatasetCreateFailedError
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.constants import SKIP_VISIBILITY_FILTER_CLASSES
from superset.extensions import db, security_manager
from superset.models.core import Database
from superset.models.slice import Slice
from superset.subjects.models import Subject
from superset.subjects.types import SubjectType
from superset.subjects.utils import get_or_create_user_subject
from superset.utils import json
from superset.utils.core import backend, get_example_default_schema, shortid
from superset.utils.database import get_example_database, get_main_database
from superset.utils.dict_import_export import export_to_dict
from tests.integration_tests.base_tests import (
    subjects_from_users,
    SupersetTestCase,
    user_is_editor,
)
from tests.integration_tests.conftest import (  # noqa: F401
    CTAS_SCHEMA_NAME,
    with_feature_flags,
)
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
    database_config,
    dataset_config,
    dataset_ui_export,
)

# Fields the dataset ``show`` payload exposes but the ``PUT`` schema doesn't
# accept: audit timestamps plus attributes derived from the model (type
# affinity and the certification/warning metadata stored in ``extra``).
DATASET_READ_ONLY_ITEM_FIELDS = (
    "changed_on",
    "created_on",
    "type_generic",
    "certification_details",
    "certified_by",
    "is_certified",
    "warning_markdown",
)


def strip_read_only_fields(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop read-only fields so a ``show`` payload can be fed back to ``PUT``."""
    for item in items:
        for field in DATASET_READ_ONLY_ITEM_FIELDS:
            item.pop(field, None)
    return items


class TestDatasetApi(SupersetTestCase):
    fixture_tables_names = ("ab_permission", "ab_permission_view", "ab_view_menu")
    fixture_virtual_table_names = ("sql_virtual_dataset_1", "sql_virtual_dataset_2")
    items_to_delete: list[SqlaTable | Database | TableColumn] = []

    def setUp(self):
        self.items_to_delete = []

    def tearDown(self):
        for item in self.items_to_delete:
            db.session.delete(item)
            db.session.commit()
        super().tearDown()

    @staticmethod
    def insert_dataset(
        table_name: str,
        editor_user_ids: list[int],
        database: Database | None = None,
        sql: str | None = None,
        schema: str | None = None,
        catalog: str | None = None,
        fetch_metadata: bool = True,
        columns: list[TableColumn] | None = None,
        metrics: list[SqlMetric] | None = None,
        extra: str | None = None,
    ) -> SqlaTable:
        obj_editors = list()  # noqa: C408
        for user_id in editor_user_ids:
            subject = (
                db.session.query(Subject)
                .filter_by(user_id=user_id, type=SubjectType.USER)
                .first()
            )
            if subject:
                obj_editors.append(subject)
        database = database or get_example_database()
        schema = schema or get_example_default_schema()
        table = SqlaTable(
            table_name=table_name,
            schema=schema,
            editors=obj_editors,
            database=database,
            sql=sql,
            catalog=catalog,
            extra=extra,
        )
        if columns:
            db.session.add_all(columns)
            table.columns = columns
        if metrics:
            db.session.add_all(metrics)
            table.metrics = metrics
        db.session.add(table)
        db.session.commit()
        if fetch_metadata:
            table.fetch_metadata()
        return table

    @staticmethod
    def insert_chart(
        chart_title: str,
        dataset_id: int,
        viz_type: str = "bar",
        params: str = "{}",
    ) -> Slice:
        chart = Slice(
            slice_name=chart_title,
            datasource_id=dataset_id,
            datasource_type="table",
            viz_type=viz_type,
            params=params,
        )
        db.session.add(chart)
        db.session.commit()
        return chart

    def insert_default_dataset(self):
        return self.insert_dataset(
            "ab_permission", [self.get_user("admin").id], get_main_database()
        )

    def insert_database(self, name: str, allow_multi_catalog: bool = False) -> Database:
        db_connection = Database(
            database_name=name,
            sqlalchemy_uri=get_example_database().sqlalchemy_uri,
            extra=('{"allow_multi_catalog": true}' if allow_multi_catalog else "{}"),
        )
        db.session.add(db_connection)
        db.session.commit()
        return db_connection

    def get_fixture_datasets(self) -> list[SqlaTable]:
        return (
            db.session.query(SqlaTable)
            .execution_options(**{SKIP_VISIBILITY_FILTER_CLASSES: {SqlaTable}})
            .options(joinedload(SqlaTable.database))
            .filter(SqlaTable.table_name.in_(self.fixture_tables_names))
            .all()
        )

    def get_fixture_virtual_datasets(self) -> list[SqlaTable]:
        return (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name.in_(self.fixture_virtual_table_names))
            .all()
        )

    @pytest.fixture
    def create_virtual_datasets(self):
        with self.create_app().app_context():
            datasets = []
            admin = self.get_user("admin")
            main_db = get_main_database()
            for table_name in self.fixture_virtual_table_names:
                datasets.append(
                    self.insert_dataset(
                        table_name,
                        [admin.id],
                        main_db,
                        "SELECT * from ab_view_menu;",
                        catalog=main_db.get_default_catalog(),
                    )
                )
            yield datasets

            # rollback changes
            for dataset in datasets:
                db.session.delete(dataset)
            db.session.commit()

    @pytest.fixture
    def create_datasets(self):
        with self.create_app().app_context():
            # Purge any soft-deleted rows that occupy the unique constraint.
            # Restrict to ``deleted_at IS NOT NULL``: ``get_fixture_datasets``
            # bypasses the visibility filter and matches by table name only,
            # so an unrestricted purge would also hard-delete *live* datasets
            # other suites created over the same AB tables.
            stale = [
                ds for ds in self.get_fixture_datasets() if ds.deleted_at is not None
            ]
            for ds in stale:
                db.session.delete(ds)
            if stale:
                db.session.commit()

            datasets = []
            admin = self.get_user("admin")
            main_db = get_main_database()
            for tables_name in self.fixture_tables_names:
                datasets.append(self.insert_dataset(tables_name, [admin.id], main_db))

            # Capture IDs eagerly — dataset objects may be detached after yield
            dataset_ids = [ds.id for ds in datasets]

            yield datasets

            # rollback changes (including soft-deleted rows)
            for dataset_id in dataset_ids:
                row = (
                    db.session.query(SqlaTable)
                    .execution_options(**{SKIP_VISIBILITY_FILTER_CLASSES: {SqlaTable}})
                    .filter(SqlaTable.id == dataset_id)
                    .one_or_none()
                )
                if row:
                    db.session.delete(row)
            db.session.commit()

    @staticmethod
    def get_energy_usage_dataset():
        example_db = get_example_database()
        return (
            db.session.query(SqlaTable)
            .filter_by(
                database=example_db,
                table_name="energy_usage",
                schema=get_example_default_schema(),
            )
            .one()
        )

    @pytest.mark.usefixtures("load_energy_table_with_slice")
    def test_user_gets_all_datasets(self):
        # test filtering on datasource_name
        gamma_user = security_manager.find_user(username="gamma")

        def count_datasets():
            uri = "api/v1/chart/"
            rv = self.client.get(uri, "get_list")
            assert rv.status_code == 200
            data = rv.get_json()
            return data["count"]

        with self.temporary_user(gamma_user, login=True) as user:
            assert count_datasets() == 0

        all_db_pvm = ("all_database_access", "all_database_access")
        with self.temporary_user(
            gamma_user, extra_pvms=[all_db_pvm], login=True
        ) as user:
            self.login(username=user.username)
            assert count_datasets() > 0

        all_db_pvm = ("all_datasource_access", "all_datasource_access")
        with self.temporary_user(
            gamma_user, extra_pvms=[all_db_pvm], login=True
        ) as user:
            self.login(username=user.username)
            assert count_datasets() > 0

        # Back to normal
        with self.temporary_user(gamma_user, login=True):
            assert count_datasets() == 0

    def test_get_dataset_list(self):
        """
        Dataset API: Test get dataset list
        """

        example_db = get_example_database()
        self.login(ADMIN_USERNAME)
        arguments = {
            "filters": [
                {"col": "database", "opr": "rel_o_m", "value": f"{example_db.id}"},
                {"col": "table_name", "opr": "eq", "value": "birth_names"},
            ]
        }
        uri = f"api/v1/dataset/?q={rison.dumps(arguments)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        assert response["count"] == 1
        expected_columns = [
            "catalog",
            "changed_by",
            "changed_by_name",
            "changed_on_delta_humanized",
            "changed_on_utc",
            "database",
            "datasource_type",
            "default_endpoint",
            "description",
            "editors",
            "explore_url",
            "extra",
            "id",
            "kind",
            "rls_filters",
            "schema",
            "sql",
            "table_name",
            "uuid",
        ]
        assert sorted(response["result"][0]) == expected_columns

    def test_get_dataset_list_with_jwt_auth(self):
        """
        Dataset API: Test get dataset list with JWT authentication
        """
        database = self.insert_database(f"jwt_dataset_db_{shortid()}")
        dataset = self.insert_dataset(
            f"jwt_dataset_{shortid()}",
            [self.get_user("admin").id],
            database,
            fetch_metadata=False,
        )
        headers = self.get_bearer_auth_header()

        try:
            client = self.create_app().test_client()
            arguments = {"filters": [{"col": "id", "opr": "eq", "value": dataset.id}]}
            uri = f"api/v1/dataset/?q={rison.dumps(arguments)}"
            rv = client.get(uri, headers=headers)
            assert rv.status_code == 200
            response = json.loads(rv.data.decode("utf-8"))
            assert response["count"] == 1
            assert response["result"][0]["id"] == dataset.id
        finally:
            db.session.delete(dataset)
            db.session.delete(database)
            db.session.commit()

    def test_get_dataset_list_with_invalid_jwt_auth(self):
        """
        Dataset API: Test get dataset list with invalid JWT authentication
        """
        client = self.create_app().test_client()
        rv = client.get(
            "api/v1/dataset/",
            headers={"Authorization": "Bearer not-a-token"},
        )
        assert rv.status_code == 422

    def test_get_dataset_list_gamma(self):
        """
        Dataset API: Test get dataset list gamma
        """

        if backend() == "postgresql":
            # failing
            return

        self.login(GAMMA_USERNAME)
        uri = "api/v1/dataset/"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        assert response["result"] == []

    def test_get_dataset_list_gamma_has_database_access(self):
        """
        Dataset API: Test get dataset list with database access
        """

        if backend() == "postgresql":
            # failing
            return

        self.login(GAMMA_USERNAME)

        # create new dataset
        main_db = get_main_database()
        dataset = self.insert_dataset("ab_user", [], main_db)

        # make sure dataset is not visible due to missing perms
        uri = "api/v1/dataset/"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))

        assert response["count"] == 0

        # give database access to main db
        main_db_pvm = security_manager.find_permission_view_menu(
            "database_access", main_db.perm
        )
        gamma_role = security_manager.find_role("Gamma")
        gamma_role.permissions.append(main_db_pvm)
        db.session.commit()

        # make sure dataset is now visible
        uri = "api/v1/dataset/"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))

        tables = {tbl["table_name"] for tbl in response["result"]}
        assert tables == {"ab_user"}

        # revert gamma permission
        gamma_role.permissions.remove(main_db_pvm)
        self.items_to_delete = [dataset]

    def test_get_dataset_list_gamma_editor_without_grant(self):
        """
        Dataset API: a gamma editor without any datasource, schema or database
        grant sees the dataset they edit, and not one they don't edit
        """
        gamma = self.get_user(GAMMA_USERNAME)
        get_or_create_user_subject(gamma.id)
        db.session.commit()
        main_db = get_main_database()
        edited = self.insert_dataset(
            "ab_user", [gamma.id], main_db, fetch_metadata=False
        )
        not_edited = self.insert_dataset(
            "ab_role", [self.get_user(ADMIN_USERNAME).id], main_db, fetch_metadata=False
        )
        self.items_to_delete = [edited, not_edited]

        self.login(GAMMA_USERNAME)
        rv = self.get_assert_metric("api/v1/dataset/", "get_list")
        assert rv.status_code == 200
        ids = {row["id"] for row in json.loads(rv.data.decode("utf-8"))["result"]}
        assert edited.id in ids
        assert not_edited.id not in ids

    def test_get_dataset_related_database_gamma(self):
        """
        Dataset API: Test get dataset related databases gamma
        """

        # Add main database access to gamma role
        main_db = get_main_database()
        main_db_pvm = security_manager.find_permission_view_menu(
            "database_access", main_db.perm
        )
        gamma_role = security_manager.find_role("Gamma")
        gamma_role.permissions.append(main_db_pvm)
        db.session.commit()

        self.login(GAMMA_USERNAME)
        uri = "api/v1/dataset/related/database"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))

        assert response["count"] == 1
        main_db = get_main_database()
        assert filter(lambda x: x.text == main_db, response["result"]) != []

        # revert gamma permission
        gamma_role.permissions.remove(main_db_pvm)
        db.session.commit()

    @pytest.mark.usefixtures("load_energy_table_with_slice")
    def test_get_dataset_item(self):
        """
        Dataset API: Test get dataset item
        """

        table = self.get_energy_usage_dataset()
        main_db = get_main_database()
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{table.id}"
        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        expected_result = {
            "cache_timeout": None,
            "database": {
                "allow_multi_catalog": False,
                "backend": main_db.backend,
                "database_name": "examples",
                "id": 1,
                "uuid": ANY,
            },
            "default_endpoint": None,
            "description": "Energy consumption",
            "extra": None,
            "fetch_values_predicate": None,
            "filter_select_enabled": True,
            "is_sqllab_view": False,
            "kind": "physical",
            "main_dttm_col": None,
            "offset": 0,
            "editors": [],
            "schema": get_example_default_schema(),
            "sql": None,
            "table_name": "energy_usage",
            "template_params": None,
            "uid": ANY,
            "datasource_name": "energy_usage",
            "name": f"{get_example_default_schema()}.energy_usage",
            "column_formats": {},
            "granularity_sqla": [],
            "time_grain_sqla": ANY,
            "order_by_choices": [
                ['["source", true]', "source [asc]"],
                ['["source", false]', "source [desc]"],
                ['["target", true]', "target [asc]"],
                ['["target", false]', "target [desc]"],
                ['["value", true]', "value [asc]"],
                ['["value", false]', "value [desc]"],
            ],
            "verbose_map": {
                "__timestamp": "Time",
                "count": "COUNT(*)",
                "source": "source",
                "sum__value": "sum__value",
                "target": "target",
                "value": "value",
            },
        }
        if response["result"]["database"]["backend"] not in ("presto", "hive"):
            assert {
                k: v for k, v in response["result"].items() if k in expected_result
            } == expected_result
        assert len(response["result"]["columns"]) == 3
        assert len(response["result"]["metrics"]) == 2

    def test_get_dataset_render_jinja(self):
        """
        Dataset API: Test get dataset with the render parameter.
        """
        dataset = self.insert_dataset(
            table_name="test_sql_table_with_jinja",
            editor_user_ids=[],
            sql="SELECT {{ current_user_id() }} as my_user_id",
            fetch_metadata=False,
            columns=[
                TableColumn(
                    column_name="my_user_id",
                    type="INTEGER",
                    is_dttm=False,
                ),
                TableColumn(
                    column_name="calculated_test",
                    type="VARCHAR(255)",
                    is_dttm=False,
                    expression="'{{ current_username() }}'",
                ),
            ],
            metrics=[
                SqlMetric(
                    metric_name="param_test",
                    expression="{{ url_param('multiplier') }} * 1.4",
                )
            ],
        )

        self.login(ADMIN_USERNAME)
        admin = self.get_user(ADMIN_USERNAME)
        uri = (
            f"api/v1/dataset/{dataset.id}?"
            "q=(columns:!(id,sql,columns.column_name,columns.expression,metrics.metric_name,metrics.expression))"
            "&include_rendered_sql=true&multiplier=4"
        )
        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))

        assert response["result"] == {
            "id": dataset.id,
            "sql": "SELECT {{ current_user_id() }} as my_user_id",
            "rendered_sql": f"SELECT {admin.id} as my_user_id",
            "columns": [
                {
                    "column_name": "my_user_id",
                    "expression": None,
                },
                {
                    "column_name": "calculated_test",
                    "expression": "'{{ current_username() }}'",
                    "rendered_expression": f"'{admin.username}'",
                },
            ],
            "metrics": [
                {
                    "metric_name": "param_test",
                    "expression": "{{ url_param('multiplier') }} * 1.4",
                    "rendered_expression": "4 * 1.4",
                },
            ],
            "rls_filters": [],
        }

        self.items_to_delete = [dataset]

    def test_get_dataset_render_jinja_exceptions(self):
        """
        Dataset API: Test get dataset with the render parameter
        when rendering raises an exception.
        """
        dataset = self.insert_dataset(
            table_name="test_sql_table_with_incorrect_jinja",
            editor_user_ids=[],
            sql="SELECT {{ current_user_id() } as my_user_id",
            fetch_metadata=False,
            columns=[
                TableColumn(
                    column_name="my_user_id",
                    type="INTEGER",
                    is_dttm=False,
                ),
                TableColumn(
                    column_name="calculated_test",
                    type="VARCHAR(255)",
                    is_dttm=False,
                    expression="'{{ current_username() }'",
                ),
            ],
            metrics=[
                SqlMetric(
                    metric_name="param_test",
                    expression="{{ url_param('multiplier') } * 1.4",
                )
            ],
        )

        self.login(ADMIN_USERNAME)

        uri = f"api/v1/dataset/{dataset.id}?q=(columns:!(id,sql))&include_rendered_sql=true"  # noqa: E501
        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 422
        response = json.loads(rv.data.decode("utf-8"))
        assert response["message"] == "Unable to render expression from dataset query."

        uri = (
            f"api/v1/dataset/{dataset.id}?q=(columns:!(id,metrics.expression))"
            "&include_rendered_sql=true&multiplier=4"
        )
        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 422
        response = json.loads(rv.data.decode("utf-8"))
        assert response["message"] == "Unable to render expression from dataset metric."

        uri = (
            f"api/v1/dataset/{dataset.id}?q=(columns:!(id,columns.expression))"
            "&include_rendered_sql=true"
        )
        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 422
        response = json.loads(rv.data.decode("utf-8"))
        assert (
            response["message"]
            == "Unable to render expression from dataset calculated column."
        )

        self.items_to_delete = [dataset]

    def test_get_dataset_distinct_schema(self):
        """
        Dataset API: Test get dataset distinct schema
        """

        def pg_test_query_parameter(query_parameter, expected_response):
            uri = f"api/v1/dataset/distinct/schema?q={rison.dumps(query_parameter)}"
            rv = self.client.get(uri)
            response = json.loads(rv.data.decode("utf-8"))
            assert rv.status_code == 200
            assert response == expected_response

        example_db = get_example_database()
        datasets = []
        if example_db.backend == "postgresql":
            datasets.append(
                self.insert_dataset(
                    "ab_permission", [], get_main_database(), schema="public"
                )
            )
            datasets.append(
                self.insert_dataset(
                    "columns",
                    [],
                    get_main_database(),
                    schema="information_schema",
                )
            )
            all_datasets = db.session.query(SqlaTable).all()
            schema_values = sorted(
                {
                    dataset.schema
                    for dataset in all_datasets
                    if dataset.schema is not None
                }
            )
            expected_response = {
                "count": len(schema_values),
                "result": [{"text": val, "value": val} for val in schema_values],
            }
            self.login(ADMIN_USERNAME)
            uri = "api/v1/dataset/distinct/schema"
            rv = self.client.get(uri)
            response = json.loads(rv.data.decode("utf-8"))
            assert rv.status_code == 200
            assert response == expected_response

            # Test filter
            query_parameter = {"filter": "inf"}
            pg_test_query_parameter(
                query_parameter,
                {
                    "count": 1,
                    "result": [
                        {"text": "information_schema", "value": "information_schema"}
                    ],
                },
            )

            query_parameter = {"page": 0, "page_size": 1}
            pg_test_query_parameter(
                query_parameter,
                {
                    "count": len(schema_values),
                    "result": [expected_response["result"][0]],
                },
            )

        self.items_to_delete = datasets

    def test_get_dataset_distinct_not_allowed(self):
        """
        Dataset API: Test get dataset distinct not allowed
        """

        self.login(ADMIN_USERNAME)
        uri = "api/v1/dataset/distinct/table_name"
        rv = self.client.get(uri)
        assert rv.status_code == 404

    def test_get_dataset_distinct_gamma(self):
        """
        Dataset API: Test get dataset distinct with gamma
        """

        dataset = self.insert_default_dataset()

        self.login(GAMMA_USERNAME)
        uri = "api/v1/dataset/distinct/schema"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        assert response["count"] == 0
        assert response["result"] == []

        self.items_to_delete = [dataset]

    def test_get_dataset_info(self):
        """
        Dataset API: Test get dataset info
        """

        self.login(ADMIN_USERNAME)
        uri = "api/v1/dataset/_info"
        rv = self.get_assert_metric(uri, "info")
        assert rv.status_code == 200

    def test_info_security_dataset(self):
        """
        Dataset API: Test info security
        """

        self.login(ADMIN_USERNAME)
        params = {"keys": ["permissions"]}
        uri = f"api/v1/dataset/_info?q={rison.dumps(params)}"
        rv = self.get_assert_metric(uri, "info")
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert set(data["permissions"]) == {
            "can_read",
            "can_write",
            "can_export",
            "can_duplicate",
            "can_get_or_create_dataset",
            "can_warm_up_cache",
            "can_get_drill_info",
        }

    def test_create_dataset_item(self):
        """
        Dataset API: Test create dataset item
        """

        main_db = get_main_database()
        self.login(ADMIN_USERNAME)
        table_data = {
            "database": main_db.id,
            "schema": None,
            "table_name": "ab_permission",
        }
        uri = "api/v1/dataset/"
        rv = self.post_assert_metric(uri, table_data, "post")
        assert rv.status_code == 201
        data = json.loads(rv.data.decode("utf-8"))
        table_id = data.get("id")
        model = db.session.query(SqlaTable).get(table_id)
        assert model.table_name == table_data["table_name"]
        assert model.database_id == table_data["database"]
        # normalize_columns should default to False
        assert model.normalize_columns is False
        # uuid should be returned in the response
        assert "uuid" in data
        assert str(model.uuid) == str(data["uuid"])

        # Assert that columns were created
        columns = (
            db.session.query(TableColumn)
            .filter_by(table_id=table_id)
            .order_by("column_name")
            .all()
        )
        assert columns[0].column_name == "id"
        assert columns[1].column_name == "name"

        # Assert that metrics were created
        columns = (
            db.session.query(SqlMetric)
            .filter_by(table_id=table_id)
            .order_by("metric_name")
            .all()
        )
        assert columns[0].expression == "COUNT(*)"

        self.items_to_delete = [model]

    def test_create_dataset_item_normalize(self):
        """
        Dataset API: Test create dataset item with column normalization enabled
        """

        main_db = get_main_database()
        self.login(ADMIN_USERNAME)
        table_data = {
            "database": main_db.id,
            "schema": None,
            "table_name": "ab_permission",
            "normalize_columns": True,
            "always_filter_main_dttm": False,
        }
        uri = "api/v1/dataset/"
        rv = self.post_assert_metric(uri, table_data, "post")
        assert rv.status_code == 201
        data = json.loads(rv.data.decode("utf-8"))
        table_id = data.get("id")
        model = db.session.query(SqlaTable).get(table_id)
        assert model.table_name == table_data["table_name"]
        assert model.database_id == table_data["database"]
        assert model.normalize_columns is True

        self.items_to_delete = [model]

    def test_create_dataset_item_gamma(self):
        """
        Dataset API: Test create dataset item gamma
        """

        self.login(GAMMA_USERNAME)
        main_db = get_main_database()
        table_data = {
            "database": main_db.id,
            "schema": "",
            "table_name": "ab_permission",
        }
        uri = "api/v1/dataset/"
        rv = self.client.post(uri, json=table_data)
        assert rv.status_code == 403

    def test_create_dataset_item_editor(self):
        """
        Dataset API: Test create item editor
        """

        main_db = get_main_database()
        self.login(ALPHA_USERNAME)
        alpha = self.get_user("alpha")

        table_data = {
            "database": main_db.id,
            "schema": "",
            "table_name": "ab_permission",
        }
        uri = "api/v1/dataset/"
        rv = self.post_assert_metric(uri, table_data, "post")
        assert rv.status_code == 201
        data = json.loads(rv.data.decode("utf-8"))
        model = db.session.query(SqlaTable).get(data.get("id"))
        assert user_is_editor(alpha, model)
        self.items_to_delete = [model]

    def test_create_dataset_item_editors_invalid(self):
        """
        Dataset API: Test create dataset item editor subject invalid
        """
        main_db = get_main_database()
        self.login(ADMIN_USERNAME)
        table_data = {
            "database": main_db.id,
            "schema": "",
            "table_name": "ab_permission",
            "editors": [1000],
        }
        uri = "api/v1/dataset/"
        rv = self.post_assert_metric(uri, table_data, "post")
        assert rv.status_code == 422
        data = json.loads(rv.data.decode("utf-8"))
        expected_result = {"message": {"editors": ["Subjects are invalid"]}}
        assert data == expected_result

    @pytest.mark.usefixtures("load_energy_table_with_slice")
    def test_create_dataset_with_sql(self):
        """
        Dataset API: Test create dataset with sql
        """

        energy_usage_ds = self.get_energy_usage_dataset()
        self.login(ALPHA_USERNAME)
        alpha = self.get_user("alpha")
        table_data = {
            "database": energy_usage_ds.database_id,
            "table_name": "energy_usage_virtual",
            "sql": "select * from energy_usage",
        }
        if schema := get_example_default_schema():
            table_data["schema"] = schema
        rv = self.post_assert_metric("/api/v1/dataset/", table_data, "post")
        assert rv.status_code == 201
        data = json.loads(rv.data.decode("utf-8"))
        model = db.session.query(SqlaTable).get(data.get("id"))
        assert user_is_editor(alpha, model)
        self.items_to_delete = [model]

    @pytest.mark.usefixtures("load_energy_table_with_slice")
    def test_create_dataset_with_currency_code_column(self):
        """
        Dataset API: Test create dataset persists currency_code_column
        """

        energy_usage_ds = self.get_energy_usage_dataset()
        self.login(ALPHA_USERNAME)
        table_data = {
            "database": energy_usage_ds.database_id,
            "table_name": "energy_usage_virtual_currency_column",
            "sql": "select * from energy_usage",
            "currency_code_column": "currency",
        }
        if schema := get_example_default_schema():
            table_data["schema"] = schema
        rv = self.post_assert_metric("/api/v1/dataset/", table_data, "post")
        assert rv.status_code == 201
        data = json.loads(rv.data.decode("utf-8"))
        model = db.session.query(SqlaTable).get(data.get("id"))
        assert model.currency_code_column == "currency"
        self.items_to_delete = [model]

    @unittest.skip("test is failing stochastically")
    def test_create_dataset_same_name_different_schema(self):
        if backend() == "sqlite":
            # sqlite doesn't support schemas
            return

        example_db = get_example_database()
        with example_db.get_sqla_engine() as engine:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        f"""
                        CREATE TABLE {CTAS_SCHEMA_NAME}.birth_names AS
                        SELECT 2 as two
                        """
                    )
                )

        self.login(ADMIN_USERNAME)
        table_data = {
            "database": example_db.id,
            "schema": CTAS_SCHEMA_NAME,
            "table_name": "birth_names",
        }

        uri = "api/v1/dataset/"
        rv = self.post_assert_metric(uri, table_data, "post")
        assert rv.status_code == 201

        # cleanup
        data = json.loads(rv.data.decode("utf-8"))
        uri = f"api/v1/dataset/{data.get('id')}"
        rv = self.client.delete(uri)
        assert rv.status_code == 200
        with example_db.get_sqla_engine() as engine:
            with engine.begin() as conn:
                conn.execute(text(f"DROP TABLE {CTAS_SCHEMA_NAME}.birth_names"))

    def test_create_dataset_validate_database(self):
        """
        Dataset API: Test create dataset validate database exists
        """

        self.login(ADMIN_USERNAME)
        dataset_data = {"database": 1000, "schema": "", "table_name": "birth_names"}
        uri = "api/v1/dataset/"
        rv = self.post_assert_metric(uri, dataset_data, "post")
        assert rv.status_code == 422
        data = json.loads(rv.data.decode("utf-8"))
        assert data == {"message": {"database": ["Database does not exist"]}}

    def test_create_dataset_validate_tables_exists(self):
        """
        Dataset API: Test create dataset validate table exists
        """

        example_db = get_example_database()
        self.login(ADMIN_USERNAME)
        table_data = {
            "database": example_db.id,
            "schema": "",
            "table_name": "does_not_exist",
        }
        uri = "api/v1/dataset/"
        rv = self.post_assert_metric(uri, table_data, "post")
        assert rv.status_code == 422

    @patch("superset.models.core.Database.get_columns")
    @patch("superset.models.core.Database.has_table")
    @patch("superset.models.core.Database.has_view")
    @patch("superset.models.core.Database.get_table")
    def test_create_dataset_validate_view_exists(
        self,
        mock_get_table,
        mock_has_table,
        mock_has_view,
        mock_get_columns,
    ):
        """
        Dataset API: Test create dataset validate view exists
        """

        mock_get_columns.return_value = [
            {
                "column_name": "col",
                "type": "VARCHAR",
                "type_generic": None,
                "is_dttm": None,
            }
        ]

        mock_has_table.return_value = False
        mock_has_view.return_value = True
        mock_get_table.return_value = None

        example_db = get_example_database()
        with example_db.get_sqla_engine() as engine:
            dialect = engine.dialect

            with patch.object(
                dialect, "get_view_names", wraps=dialect.get_view_names
            ) as patch_get_view_names:
                patch_get_view_names.return_value = {"test_case_view"}

            self.login(ADMIN_USERNAME)
            table_data = {
                "database": example_db.id,
                "schema": "",
                "table_name": "test_case_view",
            }

            uri = "api/v1/dataset/"
            rv = self.post_assert_metric(uri, table_data, "post")
            assert rv.status_code == 201

            # cleanup
            data = json.loads(rv.data.decode("utf-8"))
            uri = f"api/v1/dataset/{data.get('id')}"
            rv = self.client.delete(uri)
            assert rv.status_code == 200

    @patch("superset.daos.dataset.DatasetDAO.create")
    def test_create_dataset_sqlalchemy_error(self, mock_dao_create):
        """
        Dataset API: Test create dataset sqlalchemy error
        """

        mock_dao_create.side_effect = SQLAlchemyError()
        self.login(ADMIN_USERNAME)
        main_db = get_main_database()
        dataset_data = {
            "database": main_db.id,
            "schema": "",
            "table_name": "ab_permission",
        }
        uri = "api/v1/dataset/"
        rv = self.post_assert_metric(uri, dataset_data, "post")
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 422
        assert data == {"message": "Dataset could not be created."}

    @patch("superset.commands.dataset.create.security_manager.raise_for_access")
    def test_create_dataset_with_invalid_sql_validation(self, mock_raise_for_access):
        """
        Dataset API: Test create dataset with invalid SQL during validation returns 422
        """
        from superset.exceptions import SupersetParseError

        # Mock raise_for_access to throw SupersetParseError during validation
        mock_raise_for_access.side_effect = SupersetParseError(
            sql="SELECT FROM WHERE AND",
            engine="postgresql",
            message="Invalid SQL syntax",
        )

        self.login(ADMIN_USERNAME)
        examples_db = get_example_database()
        dataset_data = {
            "database": examples_db.id,
            "schema": "",
            "table_name": "invalid_sql_table",
            "sql": "SELECT FROM WHERE AND",
        }
        uri = "api/v1/dataset/"
        rv = self.client.post(uri, json=dataset_data)
        data = json.loads(rv.data.decode("utf-8"))
        # The error is caught during validation and returns 422
        assert rv.status_code == 422
        assert "sql" in data["message"]
        assert "Invalid SQL:" in data["message"]["sql"][0]

    def test_update_dataset_preserve_editors(self):
        """
        Dataset API: Test update dataset preserves editor list (if un-changed)
        """

        dataset = self.insert_default_dataset()
        current_editors = list(dataset.editors)
        self.login(username="admin")
        dataset_data = {"description": "new description"}
        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.put_assert_metric(uri, dataset_data, "put")
        assert rv.status_code == 200
        model = db.session.query(SqlaTable).get(dataset.id)
        assert len(model.editors) == len(current_editors)

        self.items_to_delete = [dataset]

    def test_update_dataset_clear_editor_list(self):
        """
        Dataset API: Test update dataset admin can clear editor config
        """

        dataset = self.insert_default_dataset()
        self.login(username="admin")
        dataset_data = {"editors": []}
        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.put_assert_metric(uri, dataset_data, "put")
        assert rv.status_code == 200
        model = db.session.query(SqlaTable).get(dataset.id)
        assert model.editors == []

        self.items_to_delete = [dataset]

    def test_update_dataset_populate_editor(self):
        """
        Dataset API: Test update admin can update dataset with
        no editors to a different editor
        """
        self.login(username="admin")
        gamma = self.get_user("gamma")
        gamma_subject = subjects_from_users([gamma])[0]
        dataset = self.insert_dataset("ab_permission", [], get_main_database())
        dataset_data = {"editors": [gamma_subject.id]}
        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.put_assert_metric(uri, dataset_data, "put")
        assert rv.status_code == 200
        model = db.session.query(SqlaTable).get(dataset.id)
        assert len(model.editors) == 1
        assert user_is_editor(gamma, model)

        self.items_to_delete = [dataset]

    def test_update_dataset_item(self):
        """
        Dataset API: Test update dataset item
        """

        dataset = self.insert_default_dataset()
        current_editors = list(dataset.editors)
        self.login(ADMIN_USERNAME)
        dataset_data = {"description": "changed_description"}
        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.put_assert_metric(uri, dataset_data, "put")
        assert rv.status_code == 200
        model = db.session.query(SqlaTable).get(dataset.id)
        assert model.description == dataset_data["description"]
        assert len(model.editors) == len(current_editors)

        self.items_to_delete = [dataset]

    def test_update_dataset_item_fractional_offset(self):
        """
        Dataset API: A fractional Hours offset is stored and returned unrounded
        """

        dataset = self.insert_default_dataset()
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}"

        rv = self.put_assert_metric(uri, {"offset": "3.5"}, "put")
        assert rv.status_code == 200

        rv = self.get_assert_metric(uri, "get")
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        assert response["result"]["offset"] == 3.5

        self.items_to_delete = [dataset]

    def test_update_dataset_item_w_override_columns(self):
        """
        Dataset API: Test update dataset with override columns
        """

        # Add default dataset
        dataset = self.insert_default_dataset()
        self.login(ADMIN_USERNAME)
        new_col_dict = {
            "column_name": "new_col",
            "description": "description",
            "expression": "expression",
            "type": "INTEGER",
            "advanced_data_type": "ADVANCED_DATA_TYPE",
            "verbose_name": "New Col",
        }
        dataset_data = {
            "columns": [new_col_dict],
            "description": "changed description",
        }
        uri = f"api/v1/dataset/{dataset.id}?override_columns=true"
        rv = self.put_assert_metric(uri, dataset_data, "put")
        assert rv.status_code == 200

        columns = db.session.query(TableColumn).filter_by(table_id=dataset.id).all()

        assert new_col_dict["column_name"] in [col.column_name for col in columns]
        assert new_col_dict["description"] in [col.description for col in columns]
        assert new_col_dict["expression"] in [col.expression for col in columns]
        assert new_col_dict["type"] in [col.type for col in columns]
        assert new_col_dict["advanced_data_type"] in [
            col.advanced_data_type for col in columns
        ]

        self.items_to_delete = [dataset]

    def test_update_dataset_item_w_override_columns_keeps_column_flags(self):
        """
        Dataset API: a column sync keeps Is dimension / Is filterable unset
        """
        dataset = self.insert_default_dataset()
        self.items_to_delete = [dataset]
        hidden = dataset.columns[0].column_name
        cols = [
            {
                "id": c.id,
                "column_name": c.column_name,
                "type": c.type,
                "groupby": c.column_name != hidden,
                "filterable": c.column_name != hidden,
            }
            for c in dataset.columns
        ]

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}?override_columns=true"
        rv = self.put_assert_metric(uri, {"columns": cols}, "put")
        assert rv.status_code == 200

        rv = self.client.get(f"api/v1/dataset/{dataset.id}")
        columns = {
            c["column_name"]: c for c in json.loads(rv.data)["result"]["columns"]
        }
        assert columns[hidden]["groupby"] is False
        assert columns[hidden]["filterable"] is False

    def test_update_dataset_item_w_override_columns_same_columns(self):
        """
        Dataset API: Test update dataset with override columns
        """

        # Add default dataset
        get_main_database()  # noqa: F841
        dataset = self.insert_default_dataset()
        prev_col_len = len(dataset.columns)

        cols = [
            {
                "column_name": c.column_name,
                "description": c.description,
                "expression": c.expression,
                "type": c.type,
                "advanced_data_type": c.advanced_data_type,
                "verbose_name": c.verbose_name,
            }
            for c in dataset.columns
        ]

        cols.append(
            {
                "column_name": "new_col",
                "description": "description",
                "expression": "expression",
                "type": "INTEGER",
                "advanced_data_type": "ADVANCED_DATA_TYPE",
                "verbose_name": "New Col",
            }
        )

        self.login(ADMIN_USERNAME)
        dataset_data = {
            "columns": cols,
        }
        uri = f"api/v1/dataset/{dataset.id}?override_columns=true"
        rv = self.put_assert_metric(uri, dataset_data, "put")

        assert rv.status_code == 200

        columns = db.session.query(TableColumn).filter_by(table_id=dataset.id).all()
        assert len(columns) != prev_col_len
        assert len(columns) == 3
        self.items_to_delete = [dataset]

    def test_update_dataset_create_column_and_metric(self):
        """
        Dataset API: Test update dataset create column
        """
        # create example dataset by Command
        dataset = self.insert_default_dataset()
        current_changed_on = dataset.changed_on

        new_column_data = {
            "column_name": "new_col",
            "description": "description",
            "expression": "expression",
            "extra": '{"abc":123}',
            "type": "INTEGER",
            "advanced_data_type": "ADVANCED_DATA_TYPE",
            "verbose_name": "New Col",
            "uuid": "c626b60a-3fb2-4e99-9f01-53aca0b17166",
        }
        new_metric_data = {
            "d3format": None,
            "description": None,
            "expression": "COUNT(*)",
            "extra": '{"abc":123}',
            "metric_name": "my_count",
            "metric_type": None,
            "verbose_name": "My Count",
            "warning_text": None,
            "uuid": "051b5e72-4e6e-4860-b12b-4d530009dd2a",
        }
        uri = f"api/v1/dataset/{dataset.id}"

        # Get current cols and metrics and append the new ones
        self.login(ADMIN_USERNAME)
        rv = self.get_assert_metric(uri, "get")
        data = json.loads(rv.data.decode("utf-8"))

        strip_read_only_fields(data["result"]["columns"])
        data["result"]["columns"].append(new_column_data)

        strip_read_only_fields(data["result"]["metrics"])
        data["result"]["metrics"].append(new_metric_data)

        with freeze_time() as frozen:
            frozen.tick(delta=timedelta(seconds=3))
            rv = self.client.put(
                uri,
                json={
                    "columns": data["result"]["columns"],
                    "metrics": data["result"]["metrics"],
                },
            )

        assert rv.status_code == 200

        columns = (
            db.session.query(TableColumn)
            .filter_by(table_id=dataset.id)
            .order_by("column_name")
            .all()
        )

        assert columns[0].column_name == "id"
        assert columns[1].column_name == "name"
        assert columns[2].column_name == new_column_data["column_name"]
        assert columns[2].description == new_column_data["description"]
        assert columns[2].expression == new_column_data["expression"]
        assert columns[2].type == new_column_data["type"]
        assert columns[2].advanced_data_type == new_column_data["advanced_data_type"]
        assert columns[2].extra == new_column_data["extra"]
        assert columns[2].verbose_name == new_column_data["verbose_name"]
        assert str(columns[2].uuid) == new_column_data["uuid"]

        metrics = (
            db.session.query(SqlMetric)
            .filter_by(table_id=dataset.id)
            .order_by("metric_name")
            .all()
        )
        assert metrics[0].metric_name == "count"
        assert metrics[1].metric_name == "my_count"
        assert metrics[1].d3format == new_metric_data["d3format"]
        assert metrics[1].description == new_metric_data["description"]
        assert metrics[1].expression == new_metric_data["expression"]
        assert metrics[1].extra == new_metric_data["extra"]
        assert metrics[1].metric_type == new_metric_data["metric_type"]
        assert metrics[1].verbose_name == new_metric_data["verbose_name"]
        assert metrics[1].warning_text == new_metric_data["warning_text"]
        assert str(metrics[1].uuid) == new_metric_data["uuid"]

        # Validate that the changed_on is updated
        updated_dataset = db.session.query(SqlaTable).filter_by(id=dataset.id).first()
        assert updated_dataset.changed_on > current_changed_on

        self.items_to_delete = [dataset]

    def test_update_dataset_delete_column(self):
        """
        Dataset API: Test update dataset delete column
        """

        # create example dataset by Command
        dataset = self.insert_default_dataset()

        new_column_data = {
            "column_name": "new_col",
            "description": "description",
            "expression": "expression",
            "type": "INTEGER",
            "advanced_data_type": "ADVANCED_DATA_TYPE",
            "verbose_name": "New Col",
        }
        uri = f"api/v1/dataset/{dataset.id}"
        # Get current cols and append the new column
        self.login(ADMIN_USERNAME)
        rv = self.get_assert_metric(uri, "get")
        data = json.loads(rv.data.decode("utf-8"))

        strip_read_only_fields(data["result"]["columns"])
        data["result"]["columns"].append(new_column_data)
        rv = self.client.put(uri, json={"columns": data["result"]["columns"]})

        assert rv.status_code == 200

        # Remove this new column
        data["result"]["columns"].remove(new_column_data)
        rv = self.client.put(uri, json={"columns": data["result"]["columns"]})
        assert rv.status_code == 200

        columns = (
            db.session.query(TableColumn)
            .filter_by(table_id=dataset.id)
            .order_by("column_name")
            .all()
        )
        assert columns[0].column_name == "id"
        assert columns[1].column_name == "name"
        assert len(columns) == 2

        self.items_to_delete = [dataset]

    def test_update_dataset_update_column(self):
        """
        Dataset API: Test update dataset columns
        """

        dataset = self.insert_default_dataset()

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}"
        # Get current cols and alter one
        rv = self.get_assert_metric(uri, "get")
        resp_columns = json.loads(rv.data.decode("utf-8"))["result"]["columns"]
        strip_read_only_fields(resp_columns)

        resp_columns[0]["groupby"] = False
        resp_columns[0]["filterable"] = False
        rv = self.client.put(uri, json={"columns": resp_columns})
        assert rv.status_code == 200
        columns = (
            db.session.query(TableColumn)
            .filter_by(table_id=dataset.id)
            .order_by("column_name")
            .all()
        )
        assert columns[0].column_name == "id"
        assert columns[1].column_name, "name"
        # TODO(bkyryliuk): find the reason why update is failing for the presto database
        if get_example_database().backend != "presto":
            assert columns[0].groupby is False
            assert columns[0].filterable is False

        self.items_to_delete = [dataset]

    def test_update_dataset_metric_d3format_validation(self):
        """
        Dataset API: a metric d3format must be a valid number format
        """
        dataset = self.insert_default_dataset()
        uri = f"api/v1/dataset/{dataset.id}"
        self.login(ADMIN_USERNAME)
        rv = self.get_assert_metric(uri, "get")
        existing = json.loads(rv.data.decode("utf-8"))["result"]["metrics"]
        strip_read_only_fields(existing)

        base_metric = {
            "description": None,
            "expression": "COUNT(*)",
            "metric_name": "fmt_metric",
            "metric_type": None,
            "verbose_name": None,
            "warning_text": None,
        }

        # An invalid number format is rejected and nothing is stored.
        # DatasetPutSchema reports schema errors as a SIP-40 422.
        invalid = {**base_metric, "d3format": "<img src=x onerror=alert(1)>"}
        rv = self.client.put(uri, json={"metrics": [*existing, invalid]})
        assert rv.status_code == 422
        assert (
            db.session.query(SqlMetric)
            .filter_by(table_id=dataset.id, metric_name="fmt_metric")
            .one_or_none()
            is None
        )

        # A valid specifier saves.
        valid = {**base_metric, "d3format": ",.2f"}
        rv = self.client.put(uri, json={"metrics": [*existing, valid]})
        assert rv.status_code == 200
        stored = (
            db.session.query(SqlMetric)
            .filter_by(table_id=dataset.id, metric_name="fmt_metric")
            .one()
        )
        assert stored.d3format == ",.2f"

        self.items_to_delete = [dataset]

    def test_update_dataset_delete_metric(self):
        """
        Dataset API: Test update dataset delete metric
        """

        dataset = self.insert_default_dataset()
        metrics_query = (
            db.session.query(SqlMetric)
            .filter_by(table_id=dataset.id)
            .order_by("metric_name")
        )

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}"
        data = {
            "metrics": [
                {"metric_name": "metric1", "expression": "COUNT(*)"},
                {"metric_name": "metric2", "expression": "DIFF_COUNT(*)"},
            ]
        }
        rv = self.put_assert_metric(uri, data, "put")
        assert rv.status_code == 200

        metrics = metrics_query.all()
        assert len(metrics) == 2

        data = {
            "metrics": [
                {
                    "id": metrics[0].id,
                    "metric_name": "metric1",
                    "expression": "COUNT(*)",
                },
            ]
        }
        rv = self.put_assert_metric(uri, data, "put")
        assert rv.status_code == 200

        metrics = metrics_query.all()
        assert len(metrics) == 1

        self.items_to_delete = [dataset]

    def test_update_dataset_update_column_uniqueness(self):
        """Updating an existing column name without its ID keeps returning 422."""

        dataset = self.insert_default_dataset()

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}"
        data = {"columns": [{"column_name": "id", "type": "INTEGER"}]}
        rv = self.put_assert_metric(uri, data, "put")
        assert rv.status_code == 422
        data = json.loads(rv.data.decode("utf-8"))
        expected_result = {
            "message": {"columns": ["One or more columns already exist"]}
        }
        assert data == expected_result
        self.items_to_delete = [dataset]

    def test_update_dataset_update_metric_uniqueness(self):
        """Updating an existing metric name without its ID keeps returning 422."""

        dataset = self.insert_default_dataset()

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}"
        data = {"metrics": [{"metric_name": "count", "expression": "COUNT(*)"}]}
        rv = self.put_assert_metric(uri, data, "put")
        assert rv.status_code == 422
        data = json.loads(rv.data.decode("utf-8"))
        expected_result = {
            "message": {"metrics": ["One or more metrics already exist"]}
        }
        assert data == expected_result
        self.items_to_delete = [dataset]

    def test_update_dataset_rename_column_with_idless_existing_name(self):
        """A case-only rename must not replace an omitted column's metadata."""
        dataset = self.insert_default_dataset()
        old = TableColumn(table_id=dataset.id, column_name="foo", description="kept")
        renamed = TableColumn(table_id=dataset.id, column_name="bar")
        db.session.add_all([old, renamed])
        db.session.commit()
        old_id, renamed_id = old.id, renamed.id
        self.items_to_delete = [dataset]

        self.login(ADMIN_USERNAME)
        rv = self.client.put(
            f"api/v1/dataset/{dataset.id}",
            json={
                "columns": [
                    {"id": renamed_id, "column_name": "FOO"},
                    {"column_name": "foo"},
                ]
            },
        )
        assert rv.status_code == 422
        assert json.loads(rv.data.decode("utf-8")) == {
            "message": {"columns": ["One or more columns already exist"]}
        }
        db.session.expire_all()
        assert (
            db.session.query(TableColumn).filter_by(id=old_id).one().description
            == "kept"
        )
        assert (
            db.session.query(TableColumn).filter_by(id=renamed_id).one().column_name
            == "bar"
        )

    def test_update_dataset_rename_metric_with_idless_existing_name(self):
        """A case-only rename must not replace an omitted metric's metadata."""
        dataset = self.insert_default_dataset()
        old = SqlMetric(
            table_id=dataset.id,
            metric_name="foo",
            expression="COUNT(*)",
            description="kept",
        )
        renamed = SqlMetric(
            table_id=dataset.id, metric_name="bar", expression="COUNT(*)"
        )
        db.session.add_all([old, renamed])
        db.session.commit()
        old_id, renamed_id = old.id, renamed.id
        self.items_to_delete = [dataset]

        self.login(ADMIN_USERNAME)
        rv = self.client.put(
            f"api/v1/dataset/{dataset.id}",
            json={
                "metrics": [
                    {"id": renamed_id, "metric_name": "FOO", "expression": "COUNT(*)"},
                    {"metric_name": "foo", "expression": "COUNT(*)"},
                ]
            },
        )
        assert rv.status_code == 422
        assert json.loads(rv.data.decode("utf-8")) == {
            "message": {"metrics": ["One or more metrics already exist"]}
        }
        db.session.expire_all()
        assert (
            db.session.query(SqlMetric).filter_by(id=old_id).one().description == "kept"
        )
        assert (
            db.session.query(SqlMetric).filter_by(id=renamed_id).one().metric_name
            == "bar"
        )

    def test_update_dataset_update_column_duplicate(self):
        """
        Dataset API: Test update dataset columns duplicate
        """

        dataset = self.insert_default_dataset()

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}"
        # try to insert a new column ID that already exists
        data = {
            "columns": [
                {"column_name": "id", "type": "INTEGER"},
                {"column_name": "id", "type": "VARCHAR"},
            ]
        }
        rv = self.put_assert_metric(uri, data, "put")
        assert rv.status_code == 422
        data = json.loads(rv.data.decode("utf-8"))
        expected_result = {
            "message": {"columns": ["One or more columns are duplicated"]}
        }
        assert data == expected_result
        self.items_to_delete = [dataset]

    def test_update_dataset_update_metric_duplicate(self):
        """
        Dataset API: Test update dataset metric duplicate
        """

        dataset = self.insert_default_dataset()

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}"
        # try to insert a new column ID that already exists
        data = {
            "metrics": [
                {"metric_name": "dup", "expression": "COUNT(*)"},
                {"metric_name": "dup", "expression": "DIFF_COUNT(*)"},
            ]
        }
        rv = self.put_assert_metric(uri, data, "put")
        assert rv.status_code == 422
        data = json.loads(rv.data.decode("utf-8"))
        expected_result = {
            "message": {"metrics": ["One or more metrics are duplicated"]}
        }
        assert data == expected_result
        self.items_to_delete = [dataset]

    def test_update_dataset_update_metric_invalid_currency(self):
        """
        Dataset API: Test update dataset metric with an invalid currency config
        """

        dataset = self.insert_default_dataset()

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}"
        data = {
            "metrics": [
                {
                    "metric_name": "test",
                    "expression": "COUNT(*)",
                    "currency": {"symbol": "", "symbolPosition": ""},
                },
            ]
        }
        rv = self.put_assert_metric(uri, data, "put")
        assert rv.status_code == 422

        self.items_to_delete = [dataset]

    def test_update_dataset_item_gamma(self):
        """
        Dataset API: Test update dataset item gamma
        """

        dataset = self.insert_default_dataset()
        self.login(GAMMA_USERNAME)
        table_data = {"description": "changed_description"}
        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.client.put(uri, json=table_data)
        assert rv.status_code == 403
        self.items_to_delete = [dataset]

    def test_dataset_get_list_no_username(self):
        """
        Dataset API: Tests that no username is returned
        """

        if backend() == "postgresql":
            # failing
            return

        dataset = self.insert_default_dataset()
        self.login(ADMIN_USERNAME)
        table_data = {"description": "changed_description"}
        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.client.put(uri, json=table_data)
        assert rv.status_code == 200

        response = self.get_assert_metric("api/v1/dataset/", "get_list")
        res = json.loads(response.data.decode("utf-8"))["result"]

        current_dataset = [d for d in res if d["id"] == dataset.id][0]
        assert current_dataset["description"] == "changed_description"
        assert "username" not in current_dataset["changed_by"].keys()

        self.items_to_delete = [dataset]

    def test_dataset_get_no_username(self):
        """
        Dataset API: Tests that no username is returned
        """

        dataset = self.insert_default_dataset()
        self.login(ADMIN_USERNAME)
        table_data = {"description": "changed_description"}
        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.client.put(uri, json=table_data)
        assert rv.status_code == 200

        response = self.get_assert_metric(uri, "get")
        res = json.loads(response.data.decode("utf-8"))["result"]

        assert res["description"] == "changed_description"
        assert "username" not in res["changed_by"].keys()

        self.items_to_delete = [dataset]

    def test_update_dataset_item_not_owned(self):
        """
        Dataset API: Test update dataset item not owned
        """

        dataset = self.insert_default_dataset()
        self.login(ALPHA_USERNAME)
        table_data = {"description": "changed_description"}
        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.put_assert_metric(uri, table_data, "put")
        assert rv.status_code == 403
        self.items_to_delete = [dataset]

    def test_update_dataset_item_editors_invalid(self):
        """
        Dataset API: Test update dataset item editor subject invalid
        """

        dataset = self.insert_default_dataset()
        self.login(ADMIN_USERNAME)
        table_data = {"description": "changed_description", "editors": [1000]}
        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.put_assert_metric(uri, table_data, "put")
        assert rv.status_code == 422
        self.items_to_delete = [dataset]

    @patch("superset.daos.dataset.DatasetDAO.update")
    def test_update_dataset_sqlalchemy_error(self, mock_dao_update):
        """
        Dataset API: Test update dataset sqlalchemy error
        """

        mock_dao_update.side_effect = SQLAlchemyError()

        dataset = self.insert_default_dataset()
        self.login(ADMIN_USERNAME)
        table_data = {"description": "changed_description"}
        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.client.put(uri, json=table_data)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 422
        assert data == {"message": "Dataset could not be updated."}

        self.items_to_delete = [dataset]

    @with_feature_flags(DATASET_FOLDERS=True)
    def test_update_dataset_add_folders(self):
        """
        Dataset API: Test adding folders to dataset
        """
        self.login(username="admin")

        dataset = self.insert_default_dataset()
        dataset_data = {
            "folders": [
                {
                    "type": "folder",
                    "uuid": "b49ac3dd-c79b-42a4-9082-39ee74f3b369",
                    "name": "My metrics",
                    "children": [
                        {
                            "type": "metric",
                            "uuid": str(dataset.metrics[0].uuid),
                        },
                    ],
                },
                {
                    "type": "folder",
                    "uuid": "f5db85fa-75d6-45e5-bdce-c6194db80642",
                    "name": "My columns",
                    "children": [
                        {
                            "type": "folder",
                            "uuid": "b5330233-e323-4157-b767-98b16f00ca93",
                            "name": "Dimensions",
                            "children": [
                                {
                                    "type": "column",
                                    "uuid": str(dataset.columns[1].uuid),
                                },
                            ],
                        },
                    ],
                },
            ]
        }

        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.put_assert_metric(uri, dataset_data, "put")
        assert rv.status_code == 200

        model = db.session.query(SqlaTable).get(dataset.id)
        assert model.folders == [
            {
                "uuid": "b49ac3dd-c79b-42a4-9082-39ee74f3b369",
                "type": "folder",
                "name": "My metrics",
                "children": [
                    {
                        "uuid": str(dataset.metrics[0].uuid),
                        "type": "metric",
                    }
                ],
            },
            {
                "uuid": "f5db85fa-75d6-45e5-bdce-c6194db80642",
                "type": "folder",
                "name": "My columns",
                "children": [
                    {
                        "uuid": "b5330233-e323-4157-b767-98b16f00ca93",
                        "type": "folder",
                        "name": "Dimensions",
                        "children": [
                            {
                                "uuid": str(dataset.columns[1].uuid),
                                "type": "column",
                            }
                        ],
                    }
                ],
            },
        ]

        self.items_to_delete = [dataset]

    def test_update_dataset_change_db_connection_multi_catalog_disabled(self):
        """
        Dataset API: Test changing the DB connection powering the dataset
        to a connection with multi-catalog disabled.
        """
        self.login(ADMIN_USERNAME)

        db_connection = self.insert_database("db_connection")
        new_db_connection = self.insert_database("new_db_connection")
        dataset = self.insert_dataset(
            table_name="test_dataset",
            editor_user_ids=[],
            database=db_connection,
            sql="select 1 as one",
            schema="test_schema",
            catalog="old_default_catalog",
            fetch_metadata=False,
        )

        with patch.object(
            new_db_connection, "get_default_catalog", return_value="new_default_catalog"
        ):
            payload = {"database_id": new_db_connection.id}
            uri = f"api/v1/dataset/{dataset.id}"
            rv = self.put_assert_metric(uri, payload, "put")
            assert rv.status_code == 200

            model = db.session.query(SqlaTable).get(dataset.id)
            assert model.database == new_db_connection
            # Catalog should have been updated to new connection's default catalog
            assert model.catalog == "new_default_catalog"

        self.items_to_delete = [dataset, db_connection, new_db_connection]

    def test_update_dataset_change_db_connection_multi_catalog_enabled(self):
        """
        Dataset API: Test changing the DB connection powering the dataset
        to a connection with multi-catalog enabled.
        """
        self.login(ADMIN_USERNAME)

        db_connection = self.insert_database("db_connection")
        new_db_connection = self.insert_database(
            "new_db_connection", allow_multi_catalog=True
        )
        dataset = self.insert_dataset(
            table_name="test_dataset",
            editor_user_ids=[],
            database=db_connection,
            sql="select 1 as one",
            schema="test_schema",
            catalog="old_default_catalog",
            fetch_metadata=False,
        )

        with patch.object(
            new_db_connection, "get_default_catalog", return_value="default"
        ):
            payload = {"database_id": new_db_connection.id}
            uri = f"api/v1/dataset/{dataset.id}"
            rv = self.put_assert_metric(uri, payload, "put")
            assert rv.status_code == 200

        model = db.session.query(SqlaTable).get(dataset.id)
        assert model.database == new_db_connection
        # Catalog was not changed as not provided and multi-catalog is enabled
        assert model.catalog == "old_default_catalog"

        self.items_to_delete = [dataset, db_connection, new_db_connection]

    def test_update_dataset_change_db_connection_not_found(self):
        """
        Dataset API: Test changing the DB connection powering the dataset
        to an invalid DB connection.
        """
        self.login(ADMIN_USERNAME)

        dataset = self.insert_default_dataset()

        payload = {"database_id": 1500}
        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.put_assert_metric(uri, payload, "put")
        response = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 422
        assert response["message"] == {"database": ["Database does not exist"]}

        self.items_to_delete = [dataset]

    def test_update_dataset_change_catalog(self):
        """
        Dataset API: Test changing the catalog associated with the dataset.
        """
        self.login(ADMIN_USERNAME)

        db_connection = self.insert_database("db_connection", allow_multi_catalog=True)
        dataset = self.insert_dataset(
            table_name="test_dataset",
            editor_user_ids=[],
            database=db_connection,
            sql="select 1 as one",
            schema="test_schema",
            catalog="test_catalog",
            fetch_metadata=False,
        )

        with patch.object(db_connection, "get_default_catalog", return_value="default"):
            payload = {"catalog": "other_catalog"}
            uri = f"api/v1/dataset/{dataset.id}"
            rv = self.put_assert_metric(uri, payload, "put")
            assert rv.status_code == 200

            model = db.session.query(SqlaTable).get(dataset.id)
            assert model.catalog == "other_catalog"

        self.items_to_delete = [dataset, db_connection]

    def test_update_dataset_change_catalog_not_allowed(self):
        """
        Dataset API: Test changing the catalog associated with the dataset fails
        when multi-catalog is disabled on the DB connection.
        """
        self.login(ADMIN_USERNAME)

        db_connection = self.insert_database("db_connection")
        dataset = self.insert_dataset(
            table_name="test_dataset",
            editor_user_ids=[],
            database=db_connection,
            sql="select 1 as one",
            schema="test_schema",
            catalog="test_catalog",
            fetch_metadata=False,
        )

        with patch.object(db_connection, "get_default_catalog", return_value="default"):
            payload = {"catalog": "other_catalog"}
            uri = f"api/v1/dataset/{dataset.id}"
            rv = self.put_assert_metric(uri, payload, "put")
            response = json.loads(rv.data.decode("utf-8"))
            assert rv.status_code == 422
            assert response["message"] == {
                "catalog": ["Only the default catalog is supported for this connection"]
            }

        self.items_to_delete = [dataset, db_connection]

    def test_update_dataset_validate_uniqueness(self):
        """
        Dataset API: Test the dataset uniqueness validation takes into
        consideration the new database connection.
        """
        test_db = get_main_database()
        if test_db.backend == "sqlite":
            # Skip this test for SQLite as it doesn't support multiple
            # schemas.
            return

        self.login(ADMIN_USERNAME)

        db_connection = self.insert_database("db_connection")
        new_db_connection = self.insert_database("new_db_connection")
        first_schema_dataset = self.insert_dataset(
            table_name="test_dataset",
            editor_user_ids=[],
            database=db_connection,
            sql="select 1 as one",
            schema="first_schema",
            fetch_metadata=False,
        )
        second_schema_dataset = self.insert_dataset(
            table_name="test_dataset",
            editor_user_ids=[],
            database=db_connection,
            sql="select 1 as one",
            schema="second_schema",
            fetch_metadata=False,
        )
        new_db_conn_dataset = self.insert_dataset(
            table_name="test_dataset",
            editor_user_ids=[],
            database=new_db_connection,
            sql="select 1 as one",
            schema="first_schema",
            fetch_metadata=False,
        )

        with patch.object(
            db_connection,
            "get_default_catalog",
            return_value=None,
        ):
            payload = {"schema": "second_schema"}
            uri = f"api/v1/dataset/{first_schema_dataset.id}"
            rv = self.put_assert_metric(uri, payload, "put")
            response = json.loads(rv.data.decode("utf-8"))
            assert rv.status_code == 422
            assert response["message"] == {
                "table": ["Dataset second_schema.test_dataset already exists"]
            }

        with patch.object(
            new_db_connection,
            "get_default_catalog",
            return_value=None,
        ):
            payload["database_id"] = new_db_connection.id
            uri = f"api/v1/dataset/{first_schema_dataset.id}"
            rv = self.put_assert_metric(uri, payload, "put")
            assert rv.status_code == 200

        model = db.session.query(SqlaTable).get(first_schema_dataset.id)
        assert model.database == new_db_connection
        assert model.schema == "second_schema"

        self.items_to_delete = [
            first_schema_dataset,
            second_schema_dataset,
            new_db_conn_dataset,
            new_db_connection,
            db_connection,
        ]

    @with_feature_flags(SOFT_DELETE=True)
    def test_delete_dataset_item(self):
        """
        Dataset API: Test delete dataset item
        """

        dataset = self.insert_default_dataset()
        dataset_id = dataset.id
        view_menu = security_manager.find_view_menu(dataset.get_perm())
        assert view_menu is not None
        view_menu_id = view_menu.id
        self.login(ADMIN_USERNAME)
        try:
            uri = f"api/v1/dataset/{dataset.id}"
            rv = self.client.delete(uri)
            assert rv.status_code == 200
            # With soft delete, the row still exists (with deleted_at set) so
            # FAB permissions are preserved for potential restore.
            non_view_menu = db.session.query(security_manager.viewmenu_model).get(
                view_menu_id
            )
            assert non_view_menu is not None
        finally:
            # Hard-delete the (possibly soft-deleted) row even on assertion
            # failure, to avoid unique constraint collisions in later tests.
            row = (
                db.session.query(SqlaTable)
                .execution_options(**{SKIP_VISIBILITY_FILTER_CLASSES: {SqlaTable}})
                .filter(SqlaTable.id == dataset_id)
                .one_or_none()
            )
            if row:
                db.session.delete(row)
                db.session.commit()

    def test_delete_item_dataset_not_owned(self):
        """
        Dataset API: Test delete item not owned
        """

        dataset = self.insert_default_dataset()
        self.login(ALPHA_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.delete_assert_metric(uri, "delete")
        assert rv.status_code == 403
        self.items_to_delete = [dataset]

    def test_delete_dataset_item_not_authorized(self):
        """
        Dataset API: Test delete item not authorized
        """

        dataset = self.insert_default_dataset()
        self.login(GAMMA_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.client.delete(uri)
        assert rv.status_code == 403
        self.items_to_delete = [dataset]

    @patch("superset.daos.dataset.DatasetDAO.delete")
    def test_delete_dataset_sqlalchemy_error(self, mock_dao_delete):
        """
        Dataset API: Test delete dataset sqlalchemy error
        """

        mock_dao_delete.side_effect = SQLAlchemyError()

        dataset = self.insert_default_dataset()
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}"
        rv = self.delete_assert_metric(uri, "delete")
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 422
        assert data == {"message": "Datasets could not be deleted."}
        self.items_to_delete = [dataset]

    @pytest.mark.usefixtures("create_datasets")
    def test_delete_dataset_column(self):
        """
        Dataset API: Test delete dataset column
        """

        dataset = self.get_fixture_datasets()[0]
        column_id = dataset.columns[0].id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}/column/{column_id}"
        rv = self.client.delete(uri)
        assert rv.status_code == 200
        assert db.session.query(TableColumn).get(column_id) is None  # noqa: E711

    @pytest.mark.usefixtures("create_datasets")
    def test_delete_dataset_column_not_found(self):
        """
        Dataset API: Test delete dataset column not found
        """

        dataset = self.get_fixture_datasets()[0]
        non_id = self.get_nonexistent_numeric_id(TableColumn)

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}/column/{non_id}"
        rv = self.client.delete(uri)
        assert rv.status_code == 404

        non_id = self.get_nonexistent_numeric_id(SqlaTable)
        column_id = dataset.columns[0].id

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{non_id}/column/{column_id}"
        rv = self.client.delete(uri)
        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_datasets")
    def test_delete_dataset_column_not_owned(self):
        """
        Dataset API: Test delete dataset column not owned
        """

        dataset = self.get_fixture_datasets()[0]
        column_id = dataset.columns[0].id

        self.login(ALPHA_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}/column/{column_id}"
        rv = self.client.delete(uri)
        assert rv.status_code == 403

    @pytest.mark.usefixtures("create_datasets")
    @patch("superset.daos.dataset.DatasetColumnDAO.delete")
    def test_delete_dataset_column_fail(self, mock_dao_delete):
        """
        Dataset API: Test delete dataset column
        """

        mock_dao_delete.side_effect = SQLAlchemyError()
        dataset = self.get_fixture_datasets()[0]
        column_id = dataset.columns[0].id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}/column/{column_id}"
        rv = self.client.delete(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 422
        assert data == {"message": "Dataset column delete failed."}

    @pytest.mark.usefixtures("create_datasets")
    def test_delete_dataset_metric(self):
        """
        Dataset API: Test delete dataset metric
        """

        dataset = self.get_fixture_datasets()[0]
        test_metric = SqlMetric(
            metric_name="metric1", expression="COUNT(*)", table=dataset
        )
        db.session.add(test_metric)
        db.session.commit()

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}/metric/{test_metric.id}"
        rv = self.client.delete(uri)
        assert rv.status_code == 200
        assert db.session.query(SqlMetric).get(test_metric.id) is None  # noqa: E711

    @pytest.mark.usefixtures("create_datasets")
    def test_delete_dataset_metric_not_found(self):
        """
        Dataset API: Test delete dataset metric not found
        """

        dataset = self.get_fixture_datasets()[0]
        non_id = self.get_nonexistent_numeric_id(SqlMetric)

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}/metric/{non_id}"
        rv = self.client.delete(uri)
        assert rv.status_code == 404

        non_id = self.get_nonexistent_numeric_id(SqlaTable)
        metric_id = dataset.metrics[0].id

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{non_id}/metric/{metric_id}"
        rv = self.client.delete(uri)
        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_datasets")
    def test_delete_dataset_metric_not_owned(self):
        """
        Dataset API: Test delete dataset metric not owned
        """

        dataset = self.get_fixture_datasets()[0]
        metric_id = dataset.metrics[0].id

        self.login(ALPHA_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}/metric/{metric_id}"
        rv = self.client.delete(uri)
        assert rv.status_code == 403

    @pytest.mark.usefixtures("create_datasets")
    @patch("superset.daos.dataset.DatasetMetricDAO.delete")
    def test_delete_dataset_metric_fail(self, mock_dao_delete):
        """
        Dataset API: Test delete dataset metric
        """

        mock_dao_delete.side_effect = SQLAlchemyError()
        dataset = self.get_fixture_datasets()[0]
        column_id = dataset.metrics[0].id
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}/metric/{column_id}"
        rv = self.client.delete(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 422
        assert data == {"message": "Dataset metric delete failed."}

    @with_feature_flags(SOFT_DELETE=True)
    @pytest.mark.usefixtures("create_datasets")
    def test_bulk_delete_dataset_items(self):
        """
        Dataset API: Test bulk delete dataset items
        """

        datasets = self.get_fixture_datasets()
        dataset_ids = [dataset.id for dataset in datasets]

        view_menu_names = []
        for dataset in datasets:
            view_menu_names.append(dataset.get_perm())

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/?q={rison.dumps(dataset_ids)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        expected_response = {"message": f"Deleted {len(datasets)} datasets"}
        assert data == expected_response
        datasets = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name.in_(self.fixture_tables_names))
            .all()
        )
        assert datasets == []
        # With soft delete, FAB permissions are preserved for potential restore
        for view_menu_name in view_menu_names:
            assert security_manager.find_view_menu(view_menu_name) is not None

    @pytest.mark.usefixtures("create_datasets")
    def test_bulk_delete_item_dataset_not_owned(self):
        """
        Dataset API: Test bulk delete item not owned
        """

        datasets = self.get_fixture_datasets()
        dataset_ids = [dataset.id for dataset in datasets]

        self.login(ALPHA_USERNAME)
        uri = f"api/v1/dataset/?q={rison.dumps(dataset_ids)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        assert rv.status_code == 403

    @pytest.mark.usefixtures("create_datasets")
    def test_bulk_delete_item_not_found(self):
        """
        Dataset API: Test bulk delete item not found
        """

        datasets = self.get_fixture_datasets()
        dataset_ids = [dataset.id for dataset in datasets]
        dataset_ids.append(db.session.query(func.max(SqlaTable.id)).scalar())

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/?q={rison.dumps(dataset_ids)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_datasets")
    def test_bulk_delete_dataset_item_not_authorized(self):
        """
        Dataset API: Test bulk delete item not authorized
        """

        datasets = self.get_fixture_datasets()
        dataset_ids = [dataset.id for dataset in datasets]

        self.login(GAMMA_USERNAME)
        uri = f"api/v1/dataset/?q={rison.dumps(dataset_ids)}"
        rv = self.client.delete(uri)
        assert rv.status_code == 403

    @pytest.mark.usefixtures("create_datasets")
    def test_bulk_delete_dataset_item_incorrect(self):
        """
        Dataset API: Test bulk delete item incorrect request
        """

        datasets = self.get_fixture_datasets()
        dataset_ids = [dataset.id for dataset in datasets]
        dataset_ids.append("Wrong")

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/?q={rison.dumps(dataset_ids)}"
        rv = self.client.delete(uri)
        assert rv.status_code == 400

    def test_dataset_item_refresh(self):
        """
        Dataset API: Test item refresh
        """

        dataset = self.insert_default_dataset()
        # delete a column so refresh has schema drift to sync
        id_column = (
            db.session.query(TableColumn)
            .filter_by(table_id=dataset.id, column_name="id")
            .one()
        )
        db.session.delete(id_column)
        db.session.commit()
        db.session.refresh(dataset)
        current_changed_on = dataset.changed_on

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}/refresh"
        with freeze_time() as frozen:
            frozen.tick(delta=timedelta(seconds=3))
            rv = self.put_assert_metric(uri, {}, "refresh")
        assert rv.status_code == 200
        # Assert the column is restored on refresh
        id_column = (
            db.session.query(TableColumn)
            .filter_by(table_id=dataset.id, column_name="id")
            .one()
        )
        assert id_column is not None
        # Refresh mutates child TableColumn rows only, so changed_on must be
        # force-bumped or chart cache keys stay stale. See #43918.
        updated_dataset = db.session.query(SqlaTable).filter_by(id=dataset.id).first()
        assert updated_dataset.changed_on > current_changed_on
        self.items_to_delete = [dataset]

    def test_dataset_item_refresh_not_found(self):
        """
        Dataset API: Test item refresh not found dataset
        """

        max_id = db.session.query(func.max(SqlaTable.id)).scalar()

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/{max_id + 1}/refresh"
        rv = self.put_assert_metric(uri, {}, "refresh")
        assert rv.status_code == 404

    def test_dataset_item_refresh_not_owned(self):
        """
        Dataset API: Test item refresh not owned dataset
        """

        dataset = self.insert_default_dataset()
        self.login(ALPHA_USERNAME)
        uri = f"api/v1/dataset/{dataset.id}/refresh"
        rv = self.put_assert_metric(uri, {}, "refresh")
        assert rv.status_code == 403

        self.items_to_delete = [dataset]

    @unittest.skip("test is failing stochastically")
    def test_export_dataset(self):
        """
        Dataset API: Test export dataset
        """

        birth_names_dataset = self.get_birth_names_dataset()
        # TODO: fix test for presto
        # debug with dump: https://github.com/apache/superset/runs/1092546855
        if birth_names_dataset.database.backend in {"presto", "hive"}:
            return

        argument = [birth_names_dataset.id]
        uri = f"api/v1/dataset/export/?q={rison.dumps(argument)}"

        self.login(ADMIN_USERNAME)
        rv = self.get_assert_metric(uri, "export")
        assert rv.status_code == 200

        cli_export = export_to_dict(
            recursive=True,
            back_references=False,
            include_defaults=False,
        )
        cli_export_tables = cli_export["databases"][0]["tables"]
        expected_response = {}
        for export_table in cli_export_tables:
            if export_table["table_name"] == "birth_names":
                expected_response = export_table
                break
        ui_export = yaml.safe_load(rv.data.decode("utf-8"))
        assert ui_export[0] == expected_response

    def test_export_dataset_not_found(self):
        """
        Dataset API: Test export dataset not found
        """

        max_id = db.session.query(func.max(SqlaTable.id)).scalar()
        # Just one does not exist and we get 404
        argument = [max_id + 1, 1]
        uri = f"api/v1/dataset/export/?q={rison.dumps(argument)}"
        self.login(ADMIN_USERNAME)
        rv = self.get_assert_metric(uri, "export")
        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_datasets")
    def test_export_dataset_gamma(self):
        """
        Dataset API: Test export dataset as gamma
        """

        dataset = self.get_fixture_datasets()[0]

        argument = [dataset.id]
        uri = f"api/v1/dataset/export/?q={rison.dumps(argument)}"

        self.login(GAMMA_USERNAME)
        rv = self.client.get(uri)
        assert rv.status_code in (403, 404)

        perm1 = security_manager.find_permission_view_menu("can_export", "Dataset")

        perm2 = security_manager.find_permission_view_menu(
            "datasource_access", dataset.perm
        )

        # add permissions to allow export + access to query this dataset
        gamma_role = security_manager.find_role("Gamma")
        security_manager.add_permission_role(gamma_role, perm1)
        security_manager.add_permission_role(gamma_role, perm2)

        rv = self.client.get(uri)
        assert rv.status_code == 200

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_export_dataset_bundle(self):
        """
        Dataset API: Test export dataset
        """

        birth_names_dataset = self.get_birth_names_dataset()
        # TODO: fix test for presto
        # debug with dump: https://github.com/apache/superset/runs/1092546855
        if birth_names_dataset.database.backend in {"presto", "hive"}:
            return

        argument = [birth_names_dataset.id]
        uri = f"api/v1/dataset/export/?q={rison.dumps(argument)}"

        self.login(ADMIN_USERNAME)
        rv = self.get_assert_metric(uri, "export")

        assert rv.status_code == 200

        buf = BytesIO(rv.data)
        assert is_zipfile(buf)

    def test_export_dataset_bundle_not_found(self):
        """
        Dataset API: Test export dataset not found
        """

        # Just one does not exist and we get 404
        argument = [-1, 1]
        uri = f"api/v1/dataset/export/?q={rison.dumps(argument)}"
        self.login(ADMIN_USERNAME)
        rv = self.get_assert_metric(uri, "export")

        assert rv.status_code in (403, 404)

    @pytest.mark.usefixtures("create_datasets")
    def test_export_dataset_bundle_gamma(self):
        """
        Dataset API: Test export dataset has gamma
        """

        dataset = self.get_fixture_datasets()[0]

        argument = [dataset.id]
        uri = f"api/v1/dataset/export/?q={rison.dumps(argument)}"

        self.login(GAMMA_USERNAME)
        rv = self.client.get(uri)
        # gamma users by default do not have access to this dataset
        assert rv.status_code in (403, 404)

    def test_export_dataset_bundle_with_id_in_filename(self):
        """
        Dataset API: Test that exported dataset filenames include the dataset ID
        to prevent filename collisions when datasets have identical names.
        """
        # Test fails for SQLite because of same table name
        if backend() == "sqlite":
            return

        first_connection = self.insert_database("test_db_connection_1")
        second_connection = self.insert_database("test_db_connection_2")
        first_dataset = self.insert_dataset(
            table_name="test_dataset",
            editor_user_ids=[],
            database=first_connection,
            fetch_metadata=False,
        )
        second_dataset = self.insert_dataset(
            table_name="test_dataset",
            editor_user_ids=[],
            database=second_connection,
            fetch_metadata=False,
        )

        self.items_to_delete = [
            first_dataset,
            second_dataset,
            first_connection,
            second_connection,
        ]

        self.login(ADMIN_USERNAME)
        argument = [first_dataset.id, second_dataset.id]
        uri = f"api/v1/dataset/export/?q={rison.dumps(argument)}"
        rv = self.get_assert_metric(uri, "export")

        assert rv.status_code == 200

        buf = BytesIO(rv.data)
        assert is_zipfile(buf)

        with ZipFile(buf, "r") as zip_file:
            filenames = zip_file.namelist()

            assert any(
                filename.endswith(
                    f"datasets/test_db_connection_1_{first_connection.id}"
                    f"/test_dataset_{first_dataset.id}.yaml"
                )
                for filename in filenames
            )
            assert any(
                filename.endswith(
                    f"datasets/test_db_connection_2_{second_connection.id}"
                    f"/test_dataset_{second_dataset.id}.yaml"
                )
                for filename in filenames
            )

    @unittest.skip("Number of related objects depend on DB")
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_get_dataset_related_objects(self):
        """
        Dataset API: Test get chart and dashboard count related to a dataset
        :return:
        """

        self.login(ADMIN_USERNAME)
        table = self.get_birth_names_dataset()
        uri = f"api/v1/dataset/{table.id}/related_objects"
        rv = self.get_assert_metric(uri, "related_objects")
        response = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert response["charts"]["count"] == 18
        assert response["dashboards"]["count"] == 1

    def test_get_dataset_related_objects_not_found(self):
        """
        Dataset API: Test related objects not found
        """

        max_id = db.session.query(func.max(SqlaTable.id)).scalar()
        # id does not exist and we get 404
        invalid_id = max_id + 1
        uri = f"api/v1/dataset/{invalid_id}/related_objects/"
        self.login(ADMIN_USERNAME)
        rv = self.client.get(uri)
        assert rv.status_code == 404
        self.logout()

        self.login(GAMMA_USERNAME)
        table = self.get_birth_names_dataset()
        uri = f"api/v1/dataset/{table.id}/related_objects"
        rv = self.client.get(uri)
        assert rv.status_code == 404

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_get_datasets_bulk_related_objects(self):
        """
        Dataset API: Test bulk related objects matches the single lookup and
        does not double count a dataset passed twice
        """
        self.login(ADMIN_USERNAME)
        table = self.get_birth_names_dataset()
        single = json.loads(
            self.client.get(f"api/v1/dataset/{table.id}/related_objects").data
        )

        ids = rison.dumps([table.id, table.id])
        uri = f"api/v1/dataset/related_objects/?q={ids}"
        rv = self.get_assert_metric(uri, "bulk_related_objects")
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        assert response["charts"]["count"] == single["charts"]["count"]
        assert response["dashboards"]["count"] == single["dashboards"]["count"]
        assert {chart["id"] for chart in response["charts"]["result"]} == {
            chart["id"] for chart in single["charts"]["result"]
        }

    @pytest.mark.usefixtures(
        "load_birth_names_dashboard_with_slices", "load_energy_table_with_slice"
    )
    def test_get_datasets_bulk_related_objects_aggregates(self):
        """
        Dataset API: Test bulk related objects unions dependents across datasets
        """
        self.login(ADMIN_USERNAME)
        birth_names = self.get_birth_names_dataset()
        energy_usage = self.get_energy_usage_dataset()
        singles = [
            json.loads(
                self.client.get(f"api/v1/dataset/{table.id}/related_objects").data
            )
            for table in (birth_names, energy_usage)
        ]

        ids = rison.dumps([birth_names.id, energy_usage.id])
        uri = f"api/v1/dataset/related_objects/?q={ids}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        # A chart has exactly one datasource, so chart sets are disjoint.
        assert response["charts"]["count"] == sum(
            single["charts"]["count"] for single in singles
        )
        assert {chart["id"] for chart in response["charts"]["result"]} == {
            chart["id"] for single in singles for chart in single["charts"]["result"]
        }
        # Dashboards can be shared, so the union is at most the sum.
        expected_dashboards = {
            dashboard["id"]
            for single in singles
            for dashboard in single["dashboards"]["result"]
        }
        assert {
            dashboard["id"] for dashboard in response["dashboards"]["result"]
        } == expected_dashboards
        assert response["dashboards"]["count"] == len(expected_dashboards)

    def test_get_datasets_bulk_related_objects_keeps_restricted_in_count(self):
        """
        Dataset API: Test related objects report the full dependent count to a
        non-admin editor while withholding the objects they cannot access
        """
        alpha = self.get_user(ALPHA_USERNAME)
        database = Database(
            database_name="db_related_restricted", sqlalchemy_uri="sqlite://"
        )
        db.session.add(database)
        db.session.flush()
        dataset = SqlaTable(
            table_name="related_restricted",
            database=database,
            editors=[get_or_create_user_subject(alpha.id)],
        )
        db.session.add(dataset)
        db.session.flush()
        chart = Slice(
            slice_name="restricted related chart",
            datasource_id=dataset.id,
            datasource_type="table",
            viz_type="table",
        )
        db.session.add(chart)
        db.session.commit()

        try:
            self.login(ALPHA_USERNAME)
            with patch.object(security_manager, "can_access_chart", return_value=False):
                bulk_rv = self.client.get(
                    f"api/v1/dataset/related_objects/?q={rison.dumps([dataset.id])}"
                )
                single_rv = self.client.get(
                    f"api/v1/dataset/{dataset.id}/related_objects"
                )
            for rv in (bulk_rv, single_rv):
                assert rv.status_code == 200, rv.data
                payload = json.loads(rv.data)
                assert payload["charts"] == {
                    "count": 1,
                    "restricted_count": 1,
                    "result": [],
                }
                assert "restricted related chart" not in rv.data.decode()
        finally:
            db.session.delete(chart)
            db.session.delete(dataset)
            db.session.delete(database)
            db.session.commit()

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_get_datasets_bulk_related_objects_not_found(self):
        """
        Dataset API: Test bulk related objects returns 404 when no requested
        dataset is visible to the user
        """
        max_id = db.session.query(func.max(SqlaTable.id)).scalar()
        uri = f"api/v1/dataset/related_objects/?q={rison.dumps([max_id + 1])}"
        self.login(ADMIN_USERNAME)
        rv = self.client.get(uri)
        assert rv.status_code == 404
        self.logout()

        self.login(GAMMA_USERNAME)
        table = self.get_birth_names_dataset()
        uri = f"api/v1/dataset/related_objects/?q={rison.dumps([table.id])}"
        rv = self.client.get(uri)
        assert rv.status_code == 404

    def test_related_objects_include_dashboards_filtering_on_the_dataset(self):
        """
        Dataset API: Test the single and bulk related objects list a dashboard
        that uses the dataset only through a native filter, once
        """
        filter_only = self.insert_dataset(
            table_name="related_filter_only", editor_user_ids=[], fetch_metadata=False
        )
        charted = self.insert_dataset(
            table_name="related_charted", editor_user_ids=[], fetch_metadata=False
        )
        chart = self.insert_chart("related charted chart", charted.id)
        metadata = json.dumps(
            {
                "native_filter_configuration": [
                    {
                        "id": "NATIVE_FILTER-1",
                        "targets": [
                            {"datasetId": filter_only.id},
                            {"datasetId": charted.id},
                        ],
                    }
                ]
            }
        )
        dashboard = self.insert_dashboard(
            "related filter dashboard",
            "related-filter-dashboard",
            [],
            slices=[chart],
            json_metadata=metadata,
        )

        try:
            self.login(ADMIN_USERNAME)
            single = self.get_assert_metric(
                f"api/v1/dataset/{filter_only.id}/related_objects", "related_objects"
            )
            assert single.status_code == 200
            single_payload = json.loads(single.data)
            assert single_payload["charts"]["count"] == 0
            assert single_payload["dashboards"]["count"] == 1
            assert [d["id"] for d in single_payload["dashboards"]["result"]] == [
                dashboard.id
            ]

            ids = rison.dumps([filter_only.id, charted.id])
            bulk = self.get_assert_metric(
                f"api/v1/dataset/related_objects/?q={ids}", "bulk_related_objects"
            )
            assert bulk.status_code == 200
            bulk_payload = json.loads(bulk.data)
            assert bulk_payload["charts"]["count"] == 1
            assert bulk_payload["dashboards"]["count"] == 1
            assert [d["id"] for d in bulk_payload["dashboards"]["result"]] == [
                dashboard.id
            ]
        finally:
            db.session.delete(dashboard)
            db.session.delete(chart)
            db.session.delete(filter_only)
            db.session.delete(charted)
            db.session.commit()

    @pytest.mark.usefixtures("create_datasets", "create_virtual_datasets")
    def test_get_datasets_custom_filter_sql(self):
        """
        Dataset API: Test custom dataset_is_null_or_empty filter for sql
        """

        arguments = {
            "filters": [
                {"col": "sql", "opr": "dataset_is_null_or_empty", "value": False}
            ]
        }
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)

        assert rv.status_code == 200

        data = json.loads(rv.data.decode("utf-8"))
        for table_name in self.fixture_virtual_table_names:
            assert table_name in [ds["table_name"] for ds in data["result"]]

        arguments = {
            "filters": [
                {"col": "sql", "opr": "dataset_is_null_or_empty", "value": True}
            ]
        }
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200

        data = json.loads(rv.data.decode("utf-8"))
        for table_name in self.fixture_tables_names:
            assert table_name in [ds["table_name"] for ds in data["result"]]

    @patch("superset.commands.database.importers.v1.utils.add_permissions")
    def test_import_dataset(self, mock_add_permissions):
        """
        Dataset API: Test import dataset
        """

        self.login(ADMIN_USERNAME)
        uri = "api/v1/dataset/import/"

        buf = self.create_import_v1_zip_file("dataset")
        form_data = {
            "formData": (buf, "dataset_export.zip"),
            "sync_columns": "true",
            "sync_metrics": "true",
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

        self.items_to_delete = [dataset, database]

    def test_import_dataset_v0_export(self):
        """
        Dataset API: legacy v0-format exports are rejected by the HTTP
        import endpoint. The v0 command is not registered in the import
        dispatcher (see superset/commands/dataset/importers/dispatcher.py)
        because it overrides datasets matched by (table_name, schema,
        database) with no per-object ownership check. Legacy v0 exports are
        still importable via the `legacy_import_datasources` CLI command.
        """
        num_datasets = db.session.query(SqlaTable).count()

        self.login(ADMIN_USERNAME)
        uri = "api/v1/dataset/import/"

        buf = BytesIO()
        buf.write(json.dumps(dataset_ui_export).encode())
        buf.seek(0)
        form_data = {
            "formData": (buf, "dataset_export.zip"),
            "sync_columns": "true",
            "sync_metrics": "true",
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 422
        assert response == {
            "errors": [
                {
                    "message": "Could not find a valid command to import file",
                    "error_type": "GENERIC_COMMAND_ERROR",
                    "level": "warning",
                    "extra": {
                        "issue_codes": [
                            {
                                "code": 1010,
                                "message": "Issue 1010 - Superset encountered an error while running a command.",  # noqa: E501
                            }
                        ]
                    },
                }
            ]
        }
        assert db.session.query(SqlaTable).count() == num_datasets

    @patch("superset.commands.database.importers.v1.utils.add_permissions")
    def test_import_dataset_overwrite(self, mock_add_permissions):
        """
        Dataset API: Test import existing dataset
        """

        self.login(ADMIN_USERNAME)
        uri = "api/v1/dataset/import/"

        buf = self.create_import_v1_zip_file("dataset")
        form_data = {
            "formData": (buf, "dataset_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert response == {"message": "OK", "warnings": []}

        # import again without overwrite flag
        buf = self.create_import_v1_zip_file("dataset")
        form_data = {
            "formData": (buf, "dataset_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 422
        assert len(response["errors"]) == 1
        error = response["errors"][0]
        assert error["message"].startswith("Error importing dataset")
        assert error["error_type"] == "GENERIC_COMMAND_ERROR"
        assert error["level"] == "warning"
        assert "datasets/dataset.yaml" in str(error["extra"])
        assert "Dataset already exists and `overwrite=true` was not passed" in str(
            error["extra"]
        )
        assert error["extra"]["issue_codes"][0]["code"] == 1010

        # import with overwrite flag
        buf = self.create_import_v1_zip_file("dataset")
        form_data = {
            "formData": (buf, "dataset_export.zip"),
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

        self.items_to_delete = [dataset, database]

    def test_import_dataset_invalid(self):
        """
        Dataset API: Test import invalid dataset
        """

        self.login(ADMIN_USERNAME)
        uri = "api/v1/dataset/import/"

        buf = self.create_import_v1_zip_file("database", datasets=[dataset_config])
        form_data = {
            "formData": (buf, "dataset_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 422
        assert len(response["errors"]) == 1
        error = response["errors"][0]
        assert error["message"].startswith("Error importing dataset")
        assert error["error_type"] == "GENERIC_COMMAND_ERROR"
        assert error["level"] == "warning"
        assert "metadata.yaml" in error["extra"]
        assert error["extra"]["metadata.yaml"] == {
            "type": ["Must be equal to SqlaTable."]
        }
        assert error["extra"]["issue_codes"][0]["code"] == 1010
        assert (
            "Issue 1010 - Superset encountered an error while running a command."
        ) in error["extra"]["issue_codes"][0]["message"]

    def test_import_dataset_invalid_v0_validation(self):
        """
        Dataset API: Test import invalid dataset
        """

        self.login(ADMIN_USERNAME)
        uri = "api/v1/dataset/import/"

        buf = BytesIO()
        with ZipFile(buf, "w") as bundle:
            with bundle.open(
                "dataset_export/databases/imported_database.yaml", "w"
            ) as fp:
                fp.write(yaml.safe_dump(database_config).encode())
            with bundle.open(
                "dataset_export/datasets/imported_dataset.yaml", "w"
            ) as fp:
                fp.write(yaml.safe_dump(dataset_config).encode())
        buf.seek(0)

        form_data = {
            "formData": (buf, "dataset_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 422
        assert response == {
            "errors": [
                {
                    "message": "Could not find a valid command to import file",
                    "error_type": "GENERIC_COMMAND_ERROR",
                    "level": "warning",
                    "extra": {
                        "issue_codes": [
                            {
                                "code": 1010,
                                "message": "Issue 1010 - Superset encountered an error while running a command.",  # noqa: E501
                            }
                        ]
                    },
                }
            ]
        }

    def test_import_dataset_currency_config(self):
        """
        Dataset API: Test import metric with currency config.

        This test confirms that importing a metric with a currency config
        set as either string (for backwards compatibility) or dict works properly.
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dataset/import/"
        dataset_with_currency = copy.deepcopy(dataset_config)
        dataset_with_currency["metrics"][0]["currency"] = {
            "symbol": "USD",
            "symbolPosition": "left",
        }
        dataset_with_currency["metrics"].append(
            {
                "metric_name": "count_new",
                "verbose_name": "",
                "metric_type": None,
                "expression": "count(1)",
                "description": None,
                "d3format": None,
                "extra": {},
                "warning_text": None,
                "currency": '{"symbol": "EUR","symbolPosition": "left"}',
            }
        )

        buf = self.create_import_v1_zip_file(
            "dataset", datasets=[dataset_with_currency]
        )
        form_data = {
            "formData": (buf, "dataset_export.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert response == {"message": "OK", "warnings": []}

        database = (
            db.session.query(Database).filter_by(uuid=database_config["uuid"]).one()
        )

        assert database.database_name == database_config["database_name"]

        assert len(database.tables) == 1
        assert len(database.tables[0].metrics) == 2
        final_metrics = []
        for metric in database.tables[0].metrics:
            final_metrics.append(metric.currency)
        assert final_metrics == [
            {"symbol": "USD", "symbolPosition": "left"},
            {"symbol": "EUR", "symbolPosition": "left"},
        ]
        dataset = database.tables[0]
        assert dataset.table_name == dataset_with_currency["table_name"]
        assert str(dataset.uuid) == dataset_with_currency["uuid"]

        self.items_to_delete = [dataset, database]

    @pytest.mark.usefixtures("create_datasets")
    def test_get_datasets_is_certified_filter(self):
        """
        Dataset API: Test custom dataset_is_certified filter
        """
        table_w_certification = self.insert_dataset(
            table_name="foo",
            editor_user_ids=[],
            fetch_metadata=False,
            extra='{"certification": 1}',
        )

        arguments = {
            "filters": [{"col": "id", "opr": "dataset_is_certified", "value": True}]
        }
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/dataset/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)

        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        assert response.get("count") == 1

        self.items_to_delete = [table_w_certification]

    @pytest.mark.usefixtures("create_virtual_datasets")
    def test_duplicate_virtual_dataset(self):
        """
        Dataset API: Test duplicate virtual dataset
        """

        dataset = self.get_fixture_virtual_datasets()[0]

        self.login(ADMIN_USERNAME)
        uri = "api/v1/dataset/duplicate"  # noqa: F541
        table_data = {"base_model_id": dataset.id, "table_name": "Dupe1"}
        rv = self.post_assert_metric(uri, table_data, "duplicate")
        assert rv.status_code == 201
        rv_data = json.loads(rv.data)
        new_dataset: SqlaTable = (
            db.session.query(SqlaTable).filter_by(id=rv_data["id"]).one_or_none()
        )
        assert new_dataset is not None
        assert new_dataset.id != dataset.id
        assert new_dataset.table_name == "Dupe1"
        # the relationship has no ORDER BY, so the columns can load in any order
        assert sorted(column.column_name for column in new_dataset.columns) == [
            "id",
            "name",
        ]
        self.items_to_delete = [new_dataset]

    @pytest.mark.usefixtures("create_datasets")
    def test_duplicate_physical_dataset(self):
        """
        Dataset API: Test duplicate physical dataset
        """

        dataset = self.get_fixture_datasets()[0]

        self.login(ADMIN_USERNAME)
        uri = "api/v1/dataset/duplicate"  # noqa: F541
        table_data = {"base_model_id": dataset.id, "table_name": "Dupe2"}
        rv = self.post_assert_metric(uri, table_data, "duplicate")
        assert rv.status_code == 422

    @pytest.mark.usefixtures("create_virtual_datasets")
    def test_duplicate_existing_dataset(self):
        """
        Dataset API: Test duplicate dataset with existing name
        """

        dataset = self.get_fixture_virtual_datasets()[0]

        self.login(ADMIN_USERNAME)
        uri = "api/v1/dataset/duplicate"  # noqa: F541
        table_data = {
            "base_model_id": dataset.id,
            "table_name": "sql_virtual_dataset_2",
        }
        rv = self.post_assert_metric(uri, table_data, "duplicate")
        assert rv.status_code == 422

    def test_duplicate_invalid_dataset(self):
        """
        Dataset API: Test duplicate invalid dataset
        """

        self.login(ADMIN_USERNAME)
        uri = "api/v1/dataset/duplicate"  # noqa: F541
        table_data = {
            "base_model_id": -1,
            "table_name": "Dupe3",
        }
        rv = self.post_assert_metric(uri, table_data, "duplicate")
        assert rv.status_code == 422

    @pytest.mark.usefixtures("app_context", "virtual_dataset")
    def test_get_or_create_dataset_already_exists(self):
        """
        Dataset API: Test get or create endpoint when table already exists
        """
        self.login(ADMIN_USERNAME)
        rv = self.client.post(
            "api/v1/dataset/get_or_create/",
            json={
                "table_name": "virtual_dataset",
                "database_id": get_example_database().id,
            },
        )
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        dataset = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name == "virtual_dataset")
            .one()
        )
        assert response["result"] == {"table_id": dataset.id}

    def test_get_or_create_dataset_database_not_found(self):
        """
        Dataset API: Test get or create endpoint when database doesn't exist
        """
        self.login(ADMIN_USERNAME)
        rv = self.client.post(
            "api/v1/dataset/get_or_create/",
            json={"table_name": "virtual_dataset", "database_id": 999},
        )
        assert rv.status_code == 422
        response = json.loads(rv.data.decode("utf-8"))
        assert response["message"] == {"database": ["Database does not exist"]}

    @patch("superset.commands.dataset.create.CreateDatasetCommand.run")
    def test_get_or_create_dataset_create_fails(self, command_run_mock):
        """
        Dataset API: Test get or create endpoint when create fails
        """
        command_run_mock.side_effect = DatasetCreateFailedError
        self.login(ADMIN_USERNAME)
        rv = self.client.post(
            "api/v1/dataset/get_or_create/",
            json={
                "table_name": "virtual_dataset",
                "database_id": get_example_database().id,
            },
        )
        assert rv.status_code == 422
        response = json.loads(rv.data.decode("utf-8"))
        assert response["message"] == "Dataset could not be created."

    def test_get_or_create_dataset_creates_table(self):
        """
        Dataset API: Test get or create endpoint when table is created
        """
        self.login(ADMIN_USERNAME)

        examples_db = get_example_database()
        with examples_db.get_sqla_engine() as engine:
            with engine.begin() as conn:
                conn.execute(text("DROP TABLE IF EXISTS test_create_sqla_table_api"))
                conn.execute(
                    text("CREATE TABLE test_create_sqla_table_api AS SELECT 2 as col")
                )

        rv = self.client.post(
            "api/v1/dataset/get_or_create/",
            json={
                "table_name": "test_create_sqla_table_api",
                "database_id": examples_db.id,
                "template_params": '{"param": 1}',
            },
        )
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        table = (
            db.session.query(SqlaTable)
            .filter_by(table_name="test_create_sqla_table_api")
            .one()
        )
        assert response["result"] == {"table_id": table.id}
        assert table.template_params == '{"param": 1}'
        assert table.normalize_columns is False

        self.items_to_delete = [table]

        with examples_db.get_sqla_engine() as engine:
            with engine.begin() as conn:
                conn.execute(text("DROP TABLE test_create_sqla_table_api"))

    def test_get_or_create_dataset_disambiguates_by_schema(self):
        """
        Dataset API: Regression test for #30377.

        ``get_or_create`` must filter on ``schema`` as well as ``table_name``.
        Otherwise:

        - Two pre-existing datasets sharing a ``table_name`` across different
          schemas make ``one_or_none()`` raise ``MultipleResultsFound`` → 500.
        - A single existing dataset in schema A is wrongly returned when the
          caller asks for the same ``table_name`` in schema B (false positive).
        """
        # SQLite's test schema carries a legacy single-column unique constraint
        # on ``tables.table_name`` that contradicts the modern composite
        # ``(database_id, catalog, schema, table_name)`` key, so inserting two
        # datasets that share a ``table_name`` fails at INSERT regardless of
        # schema. Postgres and MySQL behave correctly.
        if get_main_database().backend == "sqlite":
            pytest.skip(
                "SQLite has a legacy single-column unique constraint on "
                "table_name that prevents seeding two same-name datasets in "
                "different schemas"
            )

        self.login(ADMIN_USERNAME)
        admin_id = self.get_user("admin").id
        examples_db = get_example_database()
        table_name = "test_get_or_create_schema_disambiguation"

        # ``fetch_metadata=False`` so the helper doesn't try to introspect
        # ``schema_a`` / ``schema_b`` against the real example DB — those
        # schemas only need to exist as metadata rows for this test.
        ds_schema_a = self.insert_dataset(
            table_name,
            [admin_id],
            examples_db,
            schema="schema_a",
            fetch_metadata=False,
        )
        ds_schema_b = self.insert_dataset(
            table_name,
            [admin_id],
            examples_db,
            schema="schema_b",
            fetch_metadata=False,
        )
        # Hand the seed rows to teardown before any assertion can fail, so a
        # mid-test failure can't leak them into subsequent tests.
        self.items_to_delete = [ds_schema_a, ds_schema_b]

        # Case 1: ask for an existing schema — must return that exact dataset,
        # not raise MultipleResultsFound.
        rv = self.client.post(
            "api/v1/dataset/get_or_create/",
            json={
                "table_name": table_name,
                "schema": "schema_a",
                "database_id": examples_db.id,
            },
        )
        assert rv.status_code == 200
        assert json.loads(rv.data.decode("utf-8"))["result"] == {
            "table_id": ds_schema_a.id
        }

        rv = self.client.post(
            "api/v1/dataset/get_or_create/",
            json={
                "table_name": table_name,
                "schema": "schema_b",
                "database_id": examples_db.id,
            },
        )
        assert rv.status_code == 200
        assert json.loads(rv.data.decode("utf-8"))["result"] == {
            "table_id": ds_schema_b.id
        }

    def test_get_or_create_dataset_no_schema_finds_existing_with_schema(self):
        """
        Dataset API: regression for #30377 review feedback.

        A caller that omits ``schema`` in the request must still find an
        existing dataset stored with a non-NULL schema (the legacy
        schema-blind matching behaviour). Without this, schema-unaware
        callers would silently hit the create path and duplicate the
        dataset.
        """
        if get_main_database().backend == "sqlite":
            pytest.skip(
                "SQLite has a legacy single-column unique constraint on "
                "table_name that prevents seeding a non-NULL-schema row "
                "with the same name elsewhere"
            )

        self.login(ADMIN_USERNAME)
        admin_id = self.get_user("admin").id
        examples_db = get_example_database()
        table_name = "test_get_or_create_schema_blind"

        ds = self.insert_dataset(
            table_name,
            [admin_id],
            examples_db,
            schema="some_schema",
            fetch_metadata=False,
        )
        self.items_to_delete = [ds]

        rv = self.client.post(
            "api/v1/dataset/get_or_create/",
            json={"table_name": table_name, "database_id": examples_db.id},
        )
        assert rv.status_code == 200
        assert json.loads(rv.data.decode("utf-8"))["result"] == {"table_id": ds.id}

    def test_get_or_create_dataset_no_schema_returns_400_when_ambiguous(self):
        """
        Dataset API: regression for #30377 review feedback.

        When two datasets share a ``table_name`` across different schemas
        and the caller omits ``schema``, the API must return a 400 with an
        actionable message rather than 500-ing on ``MultipleResultsFound``.
        """
        if get_main_database().backend == "sqlite":
            pytest.skip(
                "SQLite has a legacy single-column unique constraint on "
                "table_name that prevents seeding two same-name datasets in "
                "different schemas"
            )

        self.login(ADMIN_USERNAME)
        admin_id = self.get_user("admin").id
        examples_db = get_example_database()
        table_name = "test_get_or_create_ambiguous"

        ds_a = self.insert_dataset(
            table_name,
            [admin_id],
            examples_db,
            schema="schema_a",
            fetch_metadata=False,
        )
        ds_b = self.insert_dataset(
            table_name,
            [admin_id],
            examples_db,
            schema="schema_b",
            fetch_metadata=False,
        )
        self.items_to_delete = [ds_a, ds_b]

        rv = self.client.post(
            "api/v1/dataset/get_or_create/",
            json={"table_name": table_name, "database_id": examples_db.id},
        )
        assert rv.status_code == 400
        assert "Specify the 'schema' field" in rv.data.decode("utf-8")

    def test_get_or_create_dataset_with_schema_returns_400_when_ambiguous(self):
        """
        Dataset API: regression for the ``if schema:`` branch of
        ``get_or_create``.

        Two legacy datasets can share ``(database_id, schema, table_name)``
        while both carry ``catalog=None``: the composite unique constraint
        treats NULL catalogs as distinct, so it does not prevent this. When
        the caller supplies ``schema`` and two such rows match,
        ``one_or_none()`` raises ``MultipleResultsFound``. The API must return
        a 400 with an actionable message rather than 500-ing — mirroring the
        no-schema guard.
        """
        if get_main_database().backend == "sqlite":
            pytest.skip(
                "SQLite has a legacy single-column unique constraint on "
                "table_name that prevents seeding two same-name datasets in "
                "the same schema"
            )

        self.login(ADMIN_USERNAME)
        admin_id = self.get_user("admin").id
        examples_db = get_example_database()
        table_name = "test_get_or_create_ambiguous_catalog"
        schema = "same_schema"

        # Both rows share database_id + schema + table_name with catalog=None
        # (the default), so they match the ``if schema:`` lookup ambiguously.
        ds_a = self.insert_dataset(
            table_name,
            [admin_id],
            examples_db,
            schema=schema,
            fetch_metadata=False,
        )
        ds_b = self.insert_dataset(
            table_name,
            [admin_id],
            examples_db,
            schema=schema,
            fetch_metadata=False,
        )
        self.items_to_delete = [ds_a, ds_b]

        rv = self.client.post(
            "api/v1/dataset/get_or_create/",
            json={
                "table_name": table_name,
                "schema": schema,
                "database_id": examples_db.id,
            },
        )
        assert rv.status_code == 400
        assert "contact an admin to remove the duplicates" in rv.data.decode("utf-8")

    @pytest.mark.usefixtures(
        "load_energy_table_with_slice", "load_birth_names_dashboard_with_slices"
    )
    def test_warm_up_cache(self):
        """
        Dataset API: Test warm up cache endpoint
        """
        self.login(ADMIN_USERNAME)
        energy_table = self.get_energy_usage_dataset()
        energy_charts = (
            db.session.query(Slice)
            .filter(
                Slice.datasource_id == energy_table.id, Slice.datasource_type == "table"
            )
            .all()
        )
        rv = self.client.put(
            "/api/v1/dataset/warm_up_cache",
            json={
                "table_name": "energy_usage",
                "db_name": get_example_database().database_name,
            },
        )
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert len(data["result"]) == len(energy_charts)
        for chart_result in data["result"]:
            assert "chart_id" in chart_result
            assert "viz_error" in chart_result
            assert "viz_status" in chart_result

        # With dashboard id
        dashboard = self.get_dash_by_slug("births")
        birth_table = self.get_birth_names_dataset()
        birth_charts = (
            db.session.query(Slice)
            .filter(
                Slice.datasource_id == birth_table.id, Slice.datasource_type == "table"
            )
            .all()
        )
        rv = self.client.put(
            "/api/v1/dataset/warm_up_cache",
            json={
                "table_name": "birth_names",
                "db_name": get_example_database().database_name,
                "dashboard_id": dashboard.id,
            },
        )
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert len(data["result"]) == len(birth_charts)
        for chart_result in data["result"]:
            assert "chart_id" in chart_result
            assert "viz_error" in chart_result
            assert "viz_status" in chart_result

        # With extra filters
        rv = self.client.put(
            "/api/v1/dataset/warm_up_cache",
            json={
                "table_name": "birth_names",
                "db_name": get_example_database().database_name,
                "dashboard_id": dashboard.id,
                "extra_filters": json.dumps(
                    [{"col": "name", "op": "in", "val": ["Jennifer"]}]
                ),
            },
        )
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert len(data["result"]) == len(birth_charts)
        for chart_result in data["result"]:
            assert "chart_id" in chart_result
            assert "viz_error" in chart_result
            assert "viz_status" in chart_result

    def test_warm_up_cache_db_and_table_name_required(self):
        self.login(ADMIN_USERNAME)
        rv = self.client.put("/api/v1/dataset/warm_up_cache", json={"dashboard_id": 1})
        assert rv.status_code == 400
        data = json.loads(rv.data.decode("utf-8"))
        assert data == {
            "message": {
                "db_name": ["Missing data for required field."],
                "table_name": ["Missing data for required field."],
            }
        }

    def test_warm_up_cache_table_not_found(self):
        self.login(ADMIN_USERNAME)
        rv = self.client.put(
            "/api/v1/dataset/warm_up_cache",
            json={"table_name": "not_here", "db_name": "abc"},
        )
        assert rv.status_code == 404
        data = json.loads(rv.data.decode("utf-8"))
        assert data == {
            "message": "The provided table was not found in the provided database"
        }

    def test_get_drill_info_admin_user(self):
        """
        Dataset API: Test drill_info endpoint returns metadata for admin users, even
        without a dashboard param.
        """
        self.login(ADMIN_USERNAME)
        dataset = self.insert_dataset(
            table_name="test_drill_dataset",
            editor_user_ids=[],
            columns=[
                TableColumn(
                    column_name="category",
                    type="VARCHAR(255)",
                    verbose_name="Category Column",
                    groupby=True,
                ),
                TableColumn(
                    column_name="region",
                    type="VARCHAR(255)",
                    groupby=True,
                ),
                TableColumn(
                    column_name="value",
                    type="VARCHAR(255)",
                    groupby=False,
                ),
                TableColumn(
                    column_name="description",
                    type="VARCHAR(255)",
                    groupby=False,
                ),
            ],
            metrics=[
                SqlMetric(
                    metric_name="sum__value",
                    expression="SUM(value)",
                    verbose_name="Yearly Total",
                ),
                # Shares its name with the non-dimension "value" column above, so
                # applying the column filter to metrics would drop this one. It is
                # asserted as present below to pin the deliberate asymmetry.
                SqlMetric(
                    metric_name="value",
                    expression="MAX(value)",
                    verbose_name="Raw Value Metric",
                ),
                SqlMetric(
                    metric_name="count",
                    expression="COUNT(*)",
                ),
            ],
            fetch_metadata=False,
        )

        # Test the drill_info endpoint
        uri = f"api/v1/dataset/{dataset.id}/drill_info/"
        rv = self.get_assert_metric(uri, "get_drill_info")
        assert rv.status_code == 200

        data = json.loads(rv.data.decode("utf-8"))
        result = data["result"]

        # Verify admin gets full dataset metadata
        assert "created_by" in result
        assert "created_on_humanized" in result
        assert "changed_by" in result
        assert "changed_on_humanized" in result
        assert result["id"] == dataset.id
        assert result["table_name"] == "test_drill_dataset"
        assert result["editors"] == []
        # Every column is returned, including the non-dimension ones: this payload
        # also resolves display labels for the dashboard "View as table" results
        # grid, and a raw-records table can select any of them. `groupby` rides
        # along so the drill-by picker can narrow to dimensions client-side.
        assert result["columns"] == [
            {
                "column_name": "category",
                "verbose_name": "Category Column",
                "groupby": True,
            },
            {"column_name": "region", "verbose_name": None, "groupby": True},
            {"column_name": "value", "verbose_name": None, "groupby": False},
            {"column_name": "description", "verbose_name": None, "groupby": False},
        ]
        # Metrics carry their verbose_name for the same reason. "value" is asserted
        # here precisely because it would be dropped if a dimension filter were ever
        # applied to metrics -- no metric name is a member of the dimension set.
        assert result["metrics"] == [
            {"metric_name": "sum__value", "verbose_name": "Yearly Total"},
            {"metric_name": "value", "verbose_name": "Raw Value Metric"},
            {"metric_name": "count", "verbose_name": None},
        ]

        self.items_to_delete = [dataset]

    def test_get_drill_info_does_not_expose_user_emails(self):
        """
        Dataset API: drill_info must not leak creator/modifier email addresses.

        The nested user schema exposes first/last name only; email is PII and
        is not part of the endpoint's select_columns contract.
        """
        self.login(ADMIN_USERNAME)
        dataset = self.insert_dataset(
            table_name="test_drill_dataset_no_email",
            editor_user_ids=[],
            columns=[
                TableColumn(
                    column_name="category",
                    type="VARCHAR(255)",
                    groupby=True,
                ),
            ],
            fetch_metadata=False,
        )

        uri = f"api/v1/dataset/{dataset.id}/drill_info/"
        rv = self.get_assert_metric(uri, "get_drill_info")
        assert rv.status_code == 200

        result = json.loads(rv.data.decode("utf-8"))["result"]
        for user_field in ("created_by", "changed_by"):
            assert "email" not in (result.get(user_field) or {})

        self.items_to_delete = [dataset]

    def test_get_drill_info_does_not_expose_editor_emails(self):
        """
        Dataset API: drill_info must not leak an editor's email address
        through the ``editors`` list.

        User-subject synchronization stores a user's email in the Subject's
        ``secondary_label`` field, and ``editors`` nests Subjects directly,
        so email must be excluded the same way it is for created_by/changed_by.
        """
        self.login(ADMIN_USERNAME)
        gamma_user = self.get_user(GAMMA_USERNAME)
        dataset = self.insert_dataset(
            table_name="test_drill_dataset_no_editor_email",
            editor_user_ids=[gamma_user.id],
            columns=[
                TableColumn(
                    column_name="category",
                    type="VARCHAR(255)",
                    groupby=True,
                ),
            ],
            fetch_metadata=False,
        )

        uri = f"api/v1/dataset/{dataset.id}/drill_info/"
        rv = self.get_assert_metric(uri, "get_drill_info")
        assert rv.status_code == 200

        result = json.loads(rv.data.decode("utf-8"))["result"]
        editors = result.get("editors") or []
        assert len(editors) == 1
        assert "secondary_label" not in editors[0]
        assert gamma_user.email not in json.dumps(editors)

        self.items_to_delete = [dataset]

    def test_get_drill_info_admin_user_dataset_not_found(self):
        """
        Dataset API: Test drill_info endpoint returns 404 for non-existent dataset.
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/dataset/99999/drill_info/"
        rv = self.client.get(uri)

        assert rv.status_code == 404

    def test_get_drill_info_no_perm_to_drill(self):
        """
        Dataset API: Test drill_info endpoint returns 403 for users without permission
        to access the API.
        """
        dataset = self.insert_dataset(
            table_name="foo", editor_user_ids=[], fetch_metadata=False
        )

        # Log in as alpha for dataset access but remove pvm access
        with self.temporary_user(
            clone_user=security_manager.find_user(username=ALPHA_USERNAME),
            pvms_to_remove=[("can_get_drill_info", "Dataset")],
            login=True,
        ):
            uri = f"api/v1/dataset/{dataset.id}/drill_info/"
            rv = self.client.get(uri)

            assert rv.status_code == 403

        self.items_to_delete = [dataset]

    @patch("superset.security.manager.SupersetSecurityManager.has_guest_access")
    @patch("superset.security.manager.SupersetSecurityManager.is_guest_user")
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_get_drill_info_embedded_user_no_perm_to_drill(
        self, mock_is_guest_user, mock_has_guest_access
    ):
        """
        Dataset API: Test drill_info endpoint returns 403 for embedded users when
        the role does not have permission.
        """
        dataset = self.insert_dataset(
            table_name="test_embedded_dataset",
            editor_user_ids=[],
            columns=[
                TableColumn(
                    column_name="category",
                    type="VARCHAR(255)",
                    verbose_name="Category Column",
                    groupby=True,
                ),
                TableColumn(
                    column_name="region",
                    type="VARCHAR(255)",
                    groupby=True,
                ),
            ],
            fetch_metadata=False,
        )
        chart = self.insert_chart("Test Embedded Chart", dataset.id)
        dash = self.insert_dashboard(
            "Embedded Test Dashboard", "embedded-test-dashboard", [], slices=[chart]
        )

        # Log in to role without `can_get_drill_info` permission, and mock guest checks
        with self.temporary_user(
            clone_user=security_manager.find_user(username=GAMMA_USERNAME),
            pvms_to_remove=[("can_get_drill_info", "Dataset")],
            login=True,
        ):
            mock_is_guest_user.return_value = True
            mock_has_guest_access.return_value = True

            uri = f"api/v1/dataset/{dataset.id}/drill_info/?q=(dashboard_id:{dash.id})"
            rv = self.client.get(uri)

            assert rv.status_code == 403

        self.items_to_delete = [dash, chart, dataset]

    @patch("superset.security.manager.SupersetSecurityManager.has_guest_access")
    @patch("superset.security.manager.SupersetSecurityManager.is_guest_user")
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_get_drill_info_embedded_user_with_dashboard_id(
        self, mock_is_guest_user, mock_has_guest_access
    ):
        """
        Dataset API: Test drill_info endpoint with dashboard ID parameter for
        embedded users.
        """
        dataset = self.insert_dataset(
            table_name="test_embedded_dataset",
            editor_user_ids=[],
            columns=[
                TableColumn(
                    column_name="category",
                    type="VARCHAR(255)",
                    verbose_name="Category Column",
                    groupby=True,
                ),
                TableColumn(
                    column_name="region",
                    type="VARCHAR(255)",
                    groupby=True,
                ),
            ],
            metrics=[
                SqlMetric(
                    metric_name="sum__value",
                    expression="SUM(value)",
                    verbose_name="Yearly Total",
                ),
            ],
            fetch_metadata=False,
        )
        chart = self.insert_chart("Test Embedded Chart", dataset.id)
        dash = self.insert_dashboard(
            "Embedded Test Dashboard", "embedded-test-dashboard", [], slices=[chart]
        )

        with self.temporary_user(
            clone_user=security_manager.find_user(username=GAMMA_USERNAME),
            login=True,
        ):
            mock_is_guest_user.return_value = True
            mock_has_guest_access.return_value = True

            uri = f"api/v1/dataset/{dataset.id}/drill_info/?q=(dashboard_id:{dash.id})"
            rv = self.client.get(uri)

            assert rv.status_code == 200
            data = json.loads(rv.data.decode("utf-8"))
            result = data["result"]
            assert result == {
                "id": dataset.id,
                "columns": [
                    {
                        "column_name": "category",
                        "verbose_name": "Category Column",
                        "groupby": True,
                    },
                    {"column_name": "region", "verbose_name": None, "groupby": True},
                ],
                "metrics": [
                    {"metric_name": "sum__value", "verbose_name": "Yearly Total"},
                ],
            }

        self.items_to_delete = [dash, chart, dataset]

    @patch("superset.security.manager.SupersetSecurityManager.has_guest_access")
    @patch("superset.security.manager.SupersetSecurityManager.is_guest_user")
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_get_drill_info_embedded_user_without_dashboard_parameter(
        self, mock_is_guest_user, mock_has_guest_access
    ):
        """
        Dataset API: Test drill_info endpoint without dashboard ID parameter
        for embedded users.
        """
        dataset = self.insert_dataset(
            table_name="test_embedded_dataset",
            editor_user_ids=[],
            columns=[
                TableColumn(
                    column_name="category",
                    type="VARCHAR(255)",
                    verbose_name="Category Column",
                    groupby=True,
                ),
                TableColumn(
                    column_name="region",
                    type="VARCHAR(255)",
                    groupby=True,
                ),
            ],
            fetch_metadata=False,
        )
        chart = self.insert_chart("Test Embedded Chart", dataset.id)
        dashboard = self.insert_dashboard(
            "Embedded Test Dashboard", "embedded-test-dashboard", [], slices=[chart]
        )

        with self.temporary_user(
            clone_user=security_manager.find_user(username=GAMMA_USERNAME),
            login=True,
        ):
            mock_is_guest_user.return_value = True
            mock_has_guest_access.return_value = True

            uri = f"api/v1/dataset/{dataset.id}/drill_info/"
            rv = self.client.get(uri)

            assert rv.status_code == 403

        self.items_to_delete = [dashboard, chart, dataset]

    @patch("superset.security.manager.SupersetSecurityManager.has_guest_access")
    @patch("superset.security.manager.SupersetSecurityManager.is_guest_user")
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_get_drill_info_embedded_user_dashboard_without_dataset(
        self, mock_is_guest_user, mock_has_guest_access
    ):
        """
        Dataset API: Test drill_info with dashboard ID that user has access to but
        does not contain the dataset.
        """
        dataset = self.insert_dataset(
            table_name="test_d2d_table",
            editor_user_ids=[],
            columns=[
                TableColumn(
                    column_name="category",
                    type="VARCHAR(255)",
                    groupby=True,
                ),
            ],
            fetch_metadata=False,
        )
        dashboard_dataset = self.insert_dataset(
            table_name="test_dashboard_dataset",
            editor_user_ids=[],
            fetch_metadata=False,
        )
        chart = self.insert_chart("Dashboard Chart", dashboard_dataset.id)
        dash = self.insert_dashboard(
            "Dashboard Without Test Dataset",
            "dashboard-without-test-dataset",
            [],
            slices=[chart],
        )

        with self.temporary_user(
            clone_user=security_manager.find_user(username=GAMMA_USERNAME),
            login=True,
        ):
            mock_is_guest_user.return_value = True
            mock_has_guest_access.return_value = True

            uri = f"api/v1/dataset/{dataset.id}/drill_info/?q=(dashboard_id:{dash.id})"
            rv = self.client.get(uri)

            assert rv.status_code == 403

        self.items_to_delete = [dash, chart, dataset, dashboard_dataset]


class TestRequiresJsonReturns400(SupersetTestCase):
    """A body-less POST to a @safe + @requires_json endpoint
    must be the structured 400, not FAB safe's generic 500 "Fatal error".

    ``requires_json`` returns the response directly (built with the same
    serializer as the app-level SupersetErrorException handler), so the
    surrounding ``@safe`` never sees an exception to mangle. The dataset
    purge endpoint is the reported instance; the chart POST pin proves
    the fix covers every stacked endpoint, not one route.
    """

    def test_body_less_dataset_purge_is_a_structured_400(self) -> None:
        self.login(ADMIN_USERNAME)
        import uuid as uuidlib

        from superset.daos.dataset import DatasetDAO

        table: SqlaTable = SqlaTable(
            table_name=f"body_less_purge_{uuidlib.uuid4().hex[:8]}",
            database=get_main_database(),
            schema=None,
        )
        db.session.add(table)
        db.session.commit()
        ds_uuid: str = str(table.uuid)
        DatasetDAO.soft_delete([table])
        db.session.commit()
        try:
            rv: TestResponse = self.client.post(f"/api/v1/dataset/{ds_uuid}/purge")
            assert rv.status_code == 400, rv.data
            body: dict[str, Any] = rv.get_json()
            assert body["errors"][0]["error_type"] == "INVALID_PAYLOAD_FORMAT_ERROR"
            assert body["errors"][0]["message"] == "Request is not JSON"
        finally:
            from superset.models.helpers import skip_visibility_filter

            with skip_visibility_filter(db.session, SqlaTable):
                row: SqlaTable | None = (
                    db.session.query(SqlaTable).filter_by(uuid=table.uuid).first()
                )
            if row is not None:
                db.session.delete(row)
                db.session.commit()

    def test_body_less_chart_post_is_a_structured_400(self) -> None:
        self.login(ADMIN_USERNAME)
        rv: TestResponse = self.client.post("/api/v1/chart/")
        assert rv.status_code == 400, rv.data
        body: dict[str, Any] = rv.get_json()
        assert body["errors"][0]["error_type"] == "INVALID_PAYLOAD_FORMAT_ERROR"

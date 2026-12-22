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
# pylint: disable=consider-using-transaction
# isort:skip_file
"""Unit tests for Superset"""

from io import BytesIO
from typing import Optional
from unittest.mock import Mock, patch
from zipfile import is_zipfile, ZipFile

import yaml
import pytest
import rison
from freezegun import freeze_time
from sqlalchemy.sql import func, and_

from superset import db, security_manager
from superset.models.core import Database
from superset.models.core import FavStar
from superset.models.sql_lab import SavedQuery
from superset.tags.models import ObjectType, Tag, TaggedObject
from superset.utils.database import get_example_database
from superset.utils import json

from tests.integration_tests.base_tests import capture_statements, SupersetTestCase
from tests.integration_tests.constants import ADMIN_USERNAME, GAMMA_SQLLAB_USERNAME
from tests.integration_tests.fixtures.importexport import (
    database_config,
    saved_queries_config,
    saved_queries_metadata_config,
)
from tests.integration_tests.fixtures.tags import (
    create_custom_tags,  # noqa: F401
    get_filter_params,
)


SAVED_QUERIES_FIXTURE_COUNT = 10


class TestSavedQueryApi(SupersetTestCase):
    def insert_saved_query(
        self,
        label: str,
        sql: str,
        db_id: Optional[int] = None,
        created_by=None,
        schema: Optional[str] = "",
        description: Optional[str] = "",
    ) -> SavedQuery:
        database = None
        if db_id:
            database = db.session.query(Database).get(db_id)
        query = SavedQuery(
            database=database,
            created_by=created_by,
            sql=sql,
            label=label,
            schema=schema,
            description=description,
        )
        db.session.add(query)
        db.session.commit()
        return query

    def insert_default_saved_query(
        self, label: str = "saved1", schema: str = "schema1", username: str = "admin"
    ) -> SavedQuery:
        admin = self.get_user(username)
        example_db = get_example_database()
        return self.insert_saved_query(
            label,
            "SELECT col1, col2 from table1",
            db_id=example_db.id,
            created_by=admin,
            schema=schema,
            description="cool description",
        )

    @pytest.fixture
    def create_saved_queries(self):
        with self.create_app().app_context():
            saved_queries = []
            admin = self.get_user("admin")
            for cx in range(SAVED_QUERIES_FIXTURE_COUNT - 1):
                saved_queries.append(
                    self.insert_default_saved_query(
                        label=f"label{cx}", schema=f"schema{cx}"
                    )
                )
            saved_queries.append(
                self.insert_default_saved_query(
                    label=f"label{SAVED_QUERIES_FIXTURE_COUNT}",
                    schema=f"schema{SAVED_QUERIES_FIXTURE_COUNT}",
                    username="gamma_sqllab",
                )
            )

            fav_saved_queries = []
            for cx in range(round(SAVED_QUERIES_FIXTURE_COUNT / 2)):
                fav_star = FavStar(
                    user_id=admin.id, class_name="query", obj_id=saved_queries[cx].id
                )
                db.session.add(fav_star)
                db.session.commit()
                fav_saved_queries.append(fav_star)

            yield saved_queries

            # rollback changes
            for saved_query in saved_queries:
                db.session.delete(saved_query)
            for fav_saved_query in fav_saved_queries:
                db.session.delete(fav_saved_query)
            db.session.commit()

    @pytest.fixture
    def create_saved_queries_some_with_tags(self, create_custom_tags):  # noqa: F811
        """
        Fixture that creates 4 saved queries:
            - ``first_query`` is associated with ``first_tag``
            - ``second_query`` is associated with ``second_tag``
            - ``third_query`` is associated with both ``first_tag`` and ``second_tag``
            - ``fourth_query`` is not associated with any tag

        Relies on the ``create_custom_tags`` fixture for the tag creation.
        """
        with self.create_app().app_context():
            tags = {
                "first_tag": db.session.query(Tag)
                .filter(Tag.name == "first_tag")
                .first(),
                "second_tag": db.session.query(Tag)
                .filter(Tag.name == "second_tag")
                .first(),
            }

            query_labels = [
                "first_query",
                "second_query",
                "third_query",
                "fourth_query",
            ]
            queries = [
                self.insert_default_saved_query(label=name) for name in query_labels
            ]

            tag_associations = [
                TaggedObject(
                    object_id=queries[0].id,
                    object_type=ObjectType.chart,
                    tag=tags["first_tag"],
                ),
                TaggedObject(
                    object_id=queries[1].id,
                    object_type=ObjectType.chart,
                    tag=tags["second_tag"],
                ),
                TaggedObject(
                    object_id=queries[2].id,
                    object_type=ObjectType.chart,
                    tag=tags["first_tag"],
                ),
                TaggedObject(
                    object_id=queries[2].id,
                    object_type=ObjectType.chart,
                    tag=tags["second_tag"],
                ),
            ]

            for association in tag_associations:
                db.session.add(association)
            db.session.commit()

            yield queries

            # rollback changes
            for association in tag_associations:
                db.session.delete(association)
            for chart in queries:
                db.session.delete(chart)
            db.session.commit()

    @pytest.mark.usefixtures("create_saved_queries")
    def test_get_list_saved_query(self):
        """
        Saved Query API: Test get list saved query
        """
        saved_queries = db.session.query(SavedQuery).all()

        self.login(ADMIN_USERNAME)
        uri = "api/v1/saved_query/"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == len(saved_queries)
        expected_columns = [
            "changed_on_delta_humanized",
            "created_on",
            "created_by",
            "database",
            "db_id",
            "description",
            "id",
            "label",
            "schema",
            "sql",
            "sql_tables",
        ]
        for expected_column in expected_columns:
            assert expected_column in data["result"][0]

    @pytest.mark.usefixtures("create_saved_queries")
    def test_get_list_saved_query_gamma(self):
        """
        Saved Query API: Test get list saved query
        """
        user = self.get_user("gamma_sqllab")
        saved_queries = (
            db.session.query(SavedQuery).filter(SavedQuery.created_by == user).all()
        )

        self.login(user.username)
        uri = "api/v1/saved_query/"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == len(saved_queries)

    def test_get_list_saved_query_statement_count_is_per_page(self):
        """
        Saved Query API: Test get list does not run a statement per row
        """
        saved_queries = [
            self.insert_default_saved_query(label=f"label{cx}", schema=f"schema{cx}")
            for cx in range(SAVED_QUERIES_FIXTURE_COUNT)
        ]
        # Keep a reference so the session does not drop and reload the database.
        database = get_example_database()  # noqa: F841
        try:
            self.login(ADMIN_USERNAME)

            def get_list(page_size: int):
                query = {"page_size": page_size}
                return self.client.get(f"api/v1/saved_query/?q={rison.dumps(query)}")

            get_list(1)
            counts = {}
            for page_size in (1, SAVED_QUERIES_FIXTURE_COUNT):
                with capture_statements() as statements:
                    rv = get_list(page_size)
                assert rv.status_code == 200
                assert len(json.loads(rv.data.decode("utf-8"))["result"]) == page_size
                counts[page_size] = len(statements)
            assert counts[1] == counts[SAVED_QUERIES_FIXTURE_COUNT]
        finally:
            for saved_query in saved_queries:
                db.session.delete(saved_query)
            db.session.commit()

    @pytest.mark.usefixtures("create_saved_queries")
    def test_get_list_sort_saved_query(self):
        """
        Saved Query API: Test get list and sort saved query
        """
        saved_queries = (
            db.session.query(SavedQuery).order_by(SavedQuery.schema.asc()).all()
        )
        self.login(ADMIN_USERNAME)
        query_string = {"order_column": "schema", "order_direction": "asc"}
        uri = f"api/v1/saved_query/?q={rison.dumps(query_string)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == len(saved_queries)
        for i, query in enumerate(saved_queries):
            assert query.schema == data["result"][i]["schema"]

        query_string = {
            "order_column": "database.database_name",
            "order_direction": "asc",
        }
        uri = f"api/v1/saved_query/?q={rison.dumps(query_string)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200

        query_string = {
            "order_column": "created_by.first_name",
            "order_direction": "asc",
        }
        uri = f"api/v1/saved_query/?q={rison.dumps(query_string)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200

    @pytest.mark.usefixtures("create_saved_queries")
    def test_get_list_filter_saved_query(self):
        """
        Saved Query API: Test get list and filter saved query
        """
        all_queries = (
            db.session.query(SavedQuery).filter(SavedQuery.label.ilike("%2%")).all()
        )
        self.login(ADMIN_USERNAME)
        query_string = {
            "filters": [{"col": "label", "opr": "ct", "value": "2"}],
        }
        uri = f"api/v1/saved_query/?q={rison.dumps(query_string)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == len(all_queries)

    @pytest.mark.usefixtures("create_saved_queries")
    def test_get_list_filter_database_saved_query(self):
        """
        Saved Query API: Test get list and database saved query
        """
        example_db = get_example_database()
        all_db_queries = (
            db.session.query(SavedQuery).filter(SavedQuery.db_id == example_db.id).all()
        )

        self.login(ADMIN_USERNAME)
        query_string = {
            "filters": [{"col": "database", "opr": "rel_o_m", "value": example_db.id}],
        }
        uri = f"api/v1/saved_query/?q={rison.dumps(query_string)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == len(all_db_queries)

    @pytest.mark.usefixtures("create_saved_queries")
    def test_get_list_filter_schema_saved_query(self):
        """
        Saved Query API: Test get list and schema saved query
        """
        schema_name = "schema1"
        admin_user = self.get_user("admin")

        all_db_queries = (
            db.session.query(SavedQuery)
            .filter(SavedQuery.schema == schema_name)
            .filter(SavedQuery.created_by_fk == admin_user.id)
            .all()
        )

        self.login(ADMIN_USERNAME)
        query_string = {
            "filters": [{"col": "schema", "opr": "eq", "value": schema_name}],
        }
        uri = f"api/v1/saved_query/?q={rison.dumps(query_string)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == len(all_db_queries)

    @pytest.mark.usefixtures("create_saved_queries")
    def test_get_list_custom_filter_schema_saved_query(self):
        """
        Saved Query API: Test get list and custom filter (schema) saved query
        """
        self.login(ADMIN_USERNAME)
        admin = self.get_user("admin")

        all_queries = (
            db.session.query(SavedQuery)
            .filter(SavedQuery.created_by == admin)
            .filter(SavedQuery.schema.ilike("%2%"))
            .all()
        )
        query_string = {
            "filters": [{"col": "label", "opr": "all_text", "value": "schema2"}],
        }
        uri = f"api/v1/saved_query/?q={rison.dumps(query_string)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == len(all_queries)

    @pytest.mark.usefixtures("create_saved_queries")
    def test_get_list_custom_filter_label_saved_query(self):
        """
        Saved Query API: Test get list and custom filter (label) saved query
        """
        self.login(ADMIN_USERNAME)
        admin = self.get_user("admin")
        all_queries = (
            db.session.query(SavedQuery)
            .filter(SavedQuery.created_by == admin)
            .filter(SavedQuery.label.ilike("%3%"))
            .all()
        )
        query_string = {
            "filters": [{"col": "label", "opr": "all_text", "value": "label3"}],
        }
        uri = f"api/v1/saved_query/?q={rison.dumps(query_string)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == len(all_queries)

    @pytest.mark.usefixtures("create_saved_queries")
    def test_get_list_custom_filter_sql_saved_query(self):
        """
        Saved Query API: Test get list and custom filter (sql) saved query
        """
        self.login(ADMIN_USERNAME)
        all_queries = (
            db.session.query(SavedQuery).filter(SavedQuery.sql.ilike("%table%")).all()
        )
        query_string = {
            "filters": [{"col": "label", "opr": "all_text", "value": "table"}],
        }
        uri = f"api/v1/saved_query/?q={rison.dumps(query_string)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == len(all_queries)

    @pytest.mark.usefixtures("create_saved_queries")
    def test_get_list_custom_filter_description_saved_query(self):
        """
        Saved Query API: Test get list and custom filter (description) saved query
        """
        self.login(ADMIN_USERNAME)
        all_queries = (
            db.session.query(SavedQuery)
            .filter(SavedQuery.description.ilike("%cool%"))
            .all()
        )
        query_string = {
            "filters": [{"col": "label", "opr": "all_text", "value": "cool"}],
        }
        uri = f"api/v1/saved_query/?q={rison.dumps(query_string)}"
        rv = self.get_assert_metric(uri, "get_list")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == len(all_queries)

    @pytest.mark.usefixtures("create_saved_queries_some_with_tags")
    def test_get_saved_queries_tag_filters(self):
        """
        Saved Query API: Test get saved queries with tag filters
        """
        # Get custom tags relationship
        tags = {
            "first_tag": db.session.query(Tag).filter(Tag.name == "first_tag").first(),
            "second_tag": db.session.query(Tag)
            .filter(Tag.name == "second_tag")
            .first(),
            "third_tag": db.session.query(Tag).filter(Tag.name == "third_tag").first(),
        }
        saved_queries_tag_relationship = {
            tag.name: db.session.query(SavedQuery.id)
            .join(SavedQuery.tags)
            .filter(Tag.id == tag.id)
            .all()
            for tag in tags.values()
        }

        # Validate API results for each tag
        for tag_name, tag in tags.items():
            expected_saved_queries = saved_queries_tag_relationship[tag_name]

            # Filter by tag ID
            filter_params = get_filter_params("saved_query_tag_id", tag.id)
            response_by_id = self.get_list("saved_query", filter_params)
            assert response_by_id.status_code == 200
            data_by_id = json.loads(response_by_id.data.decode("utf-8"))

            # Filter by tag name
            filter_params = get_filter_params("saved_query_tags", tag.name)
            response_by_name = self.get_list("saved_query", filter_params)
            assert response_by_name.status_code == 200
            data_by_name = json.loads(response_by_name.data.decode("utf-8"))

            # Compare results
            assert data_by_id["count"] == data_by_name["count"], len(
                expected_saved_queries
            )
            assert set(query["id"] for query in data_by_id["result"]) == set(  # noqa: C401
                query["id"] for query in data_by_name["result"]
            ), set(query.id for query in expected_saved_queries)  # noqa: C401

    @pytest.mark.usefixtures("create_saved_queries")
    def test_get_saved_query_favorite_filter(self):
        """
        SavedQuery API: Test get saved queries favorite filter
        """
        admin = self.get_user("admin")
        users_favorite_query = db.session.query(FavStar.obj_id).filter(
            and_(FavStar.user_id == admin.id, FavStar.class_name == "query")
        )
        expected_models = (
            db.session.query(SavedQuery)
            .filter(and_(SavedQuery.id.in_(users_favorite_query)))
            .order_by(SavedQuery.label.asc())
            .all()
        )

        arguments = {
            "filters": [{"col": "id", "opr": "saved_query_is_fav", "value": True}],
            "order_column": "label",
            "order_direction": "asc",
            "keys": ["none"],
            "columns": ["label"],
        }
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/saved_query/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert len(expected_models) == data["count"]

        for i, expected_model in enumerate(expected_models):
            assert expected_model.label == data["result"][i]["label"]

        # Test not favorite saves queries
        expected_models = (
            db.session.query(SavedQuery)
            .filter(and_(~SavedQuery.id.in_(users_favorite_query)))
            .order_by(SavedQuery.label.asc())
            .all()
        )
        arguments["filters"][0]["value"] = False
        uri = f"api/v1/saved_query/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert len(expected_models) == data["count"]

    def test_info_saved_query(self):
        """
        SavedQuery API: Test info
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/saved_query/_info"
        rv = self.get_assert_metric(uri, "info")
        assert rv.status_code == 200

    def test_info_security_saved_query(self):
        """
        SavedQuery API: Test info security
        """
        self.login(ADMIN_USERNAME)
        params = {"keys": ["permissions"]}
        uri = f"api/v1/saved_query/_info?q={rison.dumps(params)}"
        rv = self.get_assert_metric(uri, "info")
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 200
        assert set(data["permissions"]) == {"can_read", "can_write", "can_export"}

    def test_related_saved_query(self):
        """
        SavedQuery API: Test related databases
        """
        self.login(ADMIN_USERNAME)
        databases = db.session.query(Database).all()
        expected_result = {
            "count": len(databases),
            "result": [
                {"extra": {}, "text": str(database), "value": database.id}
                for database in databases
            ],
        }

        uri = "api/v1/saved_query/related/database"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data == expected_result

    def test_related_saved_query_not_found(self):
        """
        SavedQuery API: Test related user not found
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/saved_query/related/user"
        rv = self.client.get(uri)
        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_saved_queries")
    def test_distinct_saved_query(self):
        """
        SavedQuery API: Test distinct schemas
        """
        schemas = (
            db.session.query(SavedQuery.schema)
            .distinct()
            .order_by(SavedQuery.schema)
            .all()
        )

        self.login(ADMIN_USERNAME)
        uri = "api/v1/saved_query/distinct/schema"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        expected_response = {
            "count": len(schemas),
            "result": [{"text": schema, "value": schema} for (schema,) in schemas],
        }
        assert data == expected_response

    def test_get_saved_query_not_allowed(self):
        """
        SavedQuery API: Test related user not allowed
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/saved_query/wrong"
        rv = self.client.get(uri)
        assert rv.status_code == 405

    @pytest.mark.usefixtures("create_saved_queries")
    def test_get_saved_query(self):
        """
        Saved Query API: Test get saved query
        """
        saved_query = (
            db.session.query(SavedQuery).filter(SavedQuery.label == "label1").all()[0]
        )
        self.login(ADMIN_USERNAME)
        with freeze_time(saved_query.changed_on):
            uri = f"api/v1/saved_query/{saved_query.id}"
            rv = self.get_assert_metric(uri, "get")
            assert rv.status_code == 200

        expected_result = {
            "id": saved_query.id,
            "catalog": None,
            "database": {"id": saved_query.database.id, "database_name": "examples"},
            "description": "cool description",
            "changed_by": None,
            "changed_on_delta_humanized": "now",
            "created_by": {
                "first_name": saved_query.created_by.first_name,
                "id": saved_query.created_by.id,
                "last_name": saved_query.created_by.last_name,
            },
            "sql": "SELECT col1, col2 from table1",
            "sql_tables": [{"catalog": None, "schema": None, "table": "table1"}],
            "schema": "schema1",
            "label": "label1",
            "template_parameters": None,
        }
        data = json.loads(rv.data.decode("utf-8"))
        for key, value in data["result"].items():
            if key != "changed_on":
                assert value == expected_result[key]

    def test_get_saved_query_not_found(self):
        """
        Saved Query API: Test get saved query not found
        """
        query = self.insert_default_saved_query()
        max_id = db.session.query(func.max(SavedQuery.id)).scalar()
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/saved_query/{max_id + 1}"
        rv = self.client.get(uri)
        assert rv.status_code == 404
        db.session.delete(query)
        db.session.commit()

    def test_create_saved_query(self):
        """
        Saved Query API: Test create
        """
        self.get_user("admin")  # noqa: F841
        example_db = get_example_database()

        post_data = {
            "schema": "schema1",
            "label": "label1",
            "description": "some description",
            "sql": "SELECT col1, col2 from table1",
            "db_id": example_db.id,
        }

        self.login(ADMIN_USERNAME)
        uri = "api/v1/saved_query/"
        rv = self.client.post(uri, json=post_data)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 201

        saved_query_id = data.get("id")
        model = db.session.query(SavedQuery).get(saved_query_id)
        for key in post_data:
            assert getattr(model, key) == data["result"][key]

        # Rollback changes
        db.session.delete(model)
        db.session.commit()

    def test_create_saved_query_blank_label(self) -> None:
        """
        Saved Query API: Test create rejects blank/whitespace-only labels
        """
        example_db = get_example_database()
        self.login(ADMIN_USERNAME)
        uri = "api/v1/saved_query/"

        for label in ("", "   ", "\t\n"):
            post_data = {
                "schema": "schema1",
                "label": label,
                "description": "some description",
                "sql": "SELECT col1, col2 from table1",
                "db_id": example_db.id,
            }
            rv = self.client.post(uri, json=post_data)
            data = json.loads(rv.data.decode("utf-8"))
            assert rv.status_code == 422
            assert "label" in data["message"]

    def test_create_saved_query_strips_label(self) -> None:
        """
        Saved Query API: Test create trims surrounding whitespace from labels
        """
        example_db = get_example_database()
        self.login(ADMIN_USERNAME)
        uri = "api/v1/saved_query/"

        post_data = {
            "schema": "schema1",
            "label": "  label1  ",
            "description": "some description",
            "sql": "SELECT col1, col2 from table1",
            "db_id": example_db.id,
        }
        rv = self.client.post(uri, json=post_data)
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 201

        model = db.session.query(SavedQuery).get(data.get("id"))
        assert model.label == "label1"

        # Rollback changes
        db.session.delete(model)
        db.session.commit()

    def test_create_saved_query_duplicate_label(self) -> None:
        """
        Saved Query API: Test create rejects a label already used by the same
        user on the same database
        """
        example_db = get_example_database()
        self.login(ADMIN_USERNAME)
        uri = "api/v1/saved_query/"

        post_data = {
            "schema": "schema1",
            "label": "duplicate label",
            "description": "some description",
            "sql": "SELECT col1, col2 from table1",
            "db_id": example_db.id,
        }
        created_ids: list[int] = []
        try:
            rv = self.client.post(uri, json=post_data)
            assert rv.status_code == 201
            created_ids.append(json.loads(rv.data.decode("utf-8"))["id"])

            rv = self.client.post(uri, json=post_data)
            if rv.status_code == 201:
                created_ids.append(json.loads(rv.data.decode("utf-8"))["id"])
            assert rv.status_code == 422
            assert "A saved query with this name already exists" in rv.data.decode(
                "utf-8"
            )
        finally:
            # Rollback changes
            db.session.query(SavedQuery).filter(SavedQuery.id.in_(created_ids)).delete(
                synchronize_session=False
            )
            db.session.commit()

    @pytest.mark.usefixtures("create_saved_queries")
    def test_update_saved_query_duplicate_label(self) -> None:
        """
        Saved Query API: Test update rejects renaming to a label already used
        by another saved query of the same user on the same database
        """
        saved_query = (
            db.session.query(SavedQuery).filter(SavedQuery.label == "label1").all()[0]
        )

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/saved_query/{saved_query.id}"

        rv = self.client.put(uri, json={"label": "label2"})
        assert rv.status_code == 422
        assert "A saved query with this name already exists" in rv.data.decode("utf-8")

        model = db.session.query(SavedQuery).get(saved_query.id)
        assert model.label == "label1"

    def _post_saved_query(self, label: str, db_id: int):
        return self.client.post(
            "api/v1/saved_query/",
            json={
                "schema": "schema1",
                "label": label,
                "sql": "SELECT col1, col2 from table1",
                "db_id": db_id,
            },
        )

    def _delete_saved_queries_by_label(self, label: str) -> None:
        db.session.query(SavedQuery).filter(SavedQuery.label == label).delete(
            synchronize_session=False
        )
        db.session.commit()

    def test_create_saved_query_duplicate_label_ignores_surrounding_whitespace(
        self,
    ) -> None:
        """
        Saved Query API: Test create rejects a padded copy of an existing label
        """
        example_db = get_example_database()
        self.login(ADMIN_USERNAME)
        try:
            assert self._post_saved_query(
                "padded label", example_db.id
            ).status_code == (201)
            rv = self._post_saved_query("  padded label  ", example_db.id)
            assert rv.status_code == 422
        finally:
            self._delete_saved_queries_by_label("padded label")

    def test_create_saved_query_same_label_different_database(self) -> None:
        """
        Saved Query API: Test the same label is allowed on a different database
        """
        example_db = get_example_database()
        other_db = Database(database_name="other_db", sqlalchemy_uri="sqlite://")
        db.session.add(other_db)
        db.session.commit()
        self.login(ADMIN_USERNAME)
        try:
            assert self._post_saved_query(
                "shared label", example_db.id
            ).status_code == (201)
            assert self._post_saved_query("shared label", other_db.id).status_code == (
                201
            )
        finally:
            self._delete_saved_queries_by_label("shared label")
            db.session.delete(other_db)
            db.session.commit()

    def test_create_saved_query_same_label_different_user(self) -> None:
        """
        Saved Query API: Test the same label is allowed for a different user
        """
        example_db = get_example_database()
        self.insert_default_saved_query(
            label="other users label", username="gamma_sqllab"
        )
        self.login(ADMIN_USERNAME)
        try:
            rv = self._post_saved_query("other users label", example_db.id)
            assert rv.status_code == 201
        finally:
            self._delete_saved_queries_by_label("other users label")

    def test_create_saved_query_inaccessible_database(self) -> None:
        """
        Saved Query API: Test create rejects a database the user cannot access
        """
        example_db = get_example_database()
        other_db = Database(database_name="inaccessible_db", sqlalchemy_uri="sqlite://")
        db.session.add(other_db)
        db.session.commit()
        self.login(GAMMA_SQLLAB_USERNAME)
        try:
            rv = self._post_saved_query("inaccessible db label", other_db.id)
            assert rv.status_code == 422
            assert "Database not found." in rv.data.decode("utf-8")
            assert (
                db.session.query(SavedQuery)
                .filter(SavedQuery.label == "inaccessible db label")
                .count()
                == 0
            )
            # The same user can still create a query on an accessible database.
            assert (
                self._post_saved_query("accessible db label", example_db.id).status_code
                == 201
            )
        finally:
            self._delete_saved_queries_by_label("inaccessible db label")
            self._delete_saved_queries_by_label("accessible db label")
            db.session.delete(other_db)
            db.session.commit()

    def test_create_saved_query_nonexistent_database(self) -> None:
        """
        Saved Query API: Test create rejects a nonexistent database id
        """
        max_id = db.session.query(func.max(Database.id)).scalar() or 0
        self.login(ADMIN_USERNAME)
        rv = self._post_saved_query("nonexistent db label", max_id + 99999)
        assert rv.status_code == 422
        assert "Database not found." in rv.data.decode("utf-8")
        assert (
            db.session.query(SavedQuery)
            .filter(SavedQuery.label == "nonexistent db label")
            .count()
            == 0
        )

    def test_update_saved_query_to_inaccessible_database(self) -> None:
        """
        Saved Query API: Test update rejects repointing to a database the
        user cannot access
        """
        example_db = get_example_database()
        other_db = Database(database_name="inaccessible_db", sqlalchemy_uri="sqlite://")
        db.session.add(other_db)
        db.session.commit()
        saved_query = self.insert_default_saved_query(
            label="repoint label", username=GAMMA_SQLLAB_USERNAME
        )
        self.login(GAMMA_SQLLAB_USERNAME)
        try:
            rv = self.client.put(
                f"api/v1/saved_query/{saved_query.id}",
                json={"db_id": other_db.id},
            )
            assert rv.status_code == 422
            db.session.expire_all()
            model = db.session.query(SavedQuery).get(saved_query.id)
            assert model.db_id == example_db.id
        finally:
            self._delete_saved_queries_by_label("repoint label")
            db.session.delete(other_db)
            db.session.commit()

    def test_update_saved_query_unchanged_inaccessible_database(self) -> None:
        """
        Saved Query API: Test a saved query whose database access was revoked
        stays editable as long as the database is not changed
        """
        other_db = Database(database_name="inaccessible_db", sqlalchemy_uri="sqlite://")
        db.session.add(other_db)
        db.session.commit()
        gamma = self.get_user(GAMMA_SQLLAB_USERNAME)
        saved_query = self.insert_saved_query(
            "revoked db label",
            "SELECT 1",
            db_id=other_db.id,
            created_by=gamma,
        )
        self.login(GAMMA_SQLLAB_USERNAME)
        try:
            rv = self.client.put(
                f"api/v1/saved_query/{saved_query.id}",
                json={"description": "edited", "sql": "SELECT 2"},
            )
            assert rv.status_code == 200
        finally:
            self._delete_saved_queries_by_label("revoked db label")
            db.session.delete(other_db)
            db.session.commit()

    def test_update_saved_query_keeps_own_label(self) -> None:
        """
        Saved Query API: Test update may resubmit the saved query's own label
        """
        saved_query = self.insert_default_saved_query(label="own label")
        self.login(ADMIN_USERNAME)
        try:
            rv = self.client.put(
                f"api/v1/saved_query/{saved_query.id}",
                json={"label": "own label", "description": "changed"},
            )
            assert rv.status_code == 200
        finally:
            self._delete_saved_queries_by_label("own label")

    def test_update_saved_query_rejects_padded_duplicate_label(self) -> None:
        """
        Saved Query API: Test update rejects a padded copy of another label
        """
        self.insert_default_saved_query(label="taken label")
        saved_query = self.insert_default_saved_query(label="free label")
        self.login(ADMIN_USERNAME)
        try:
            rv = self.client.put(
                f"api/v1/saved_query/{saved_query.id}", json={"label": " taken label "}
            )
            assert rv.status_code == 422
        finally:
            self._delete_saved_queries_by_label("taken label")
            self._delete_saved_queries_by_label("free label")

    def test_update_saved_query_legacy_duplicate_stays_editable(self) -> None:
        """
        Saved Query API: Test a pre-existing duplicate can be edited as long as
        its label is not changed
        """
        first = self.insert_default_saved_query(label="legacy label")
        self.insert_default_saved_query(label="legacy label")
        self.login(ADMIN_USERNAME)
        try:
            rv = self.client.put(
                f"api/v1/saved_query/{first.id}",
                json={"description": "edited", "sql": "SELECT 1"},
            )
            assert rv.status_code == 200
            rv = self.client.put(
                f"api/v1/saved_query/{first.id}", json={"label": "legacy label"}
            )
            assert rv.status_code == 200
        finally:
            self._delete_saved_queries_by_label("legacy label")

    @pytest.mark.usefixtures("create_saved_queries")
    def test_update_saved_query_blank_label(self) -> None:
        """
        Saved Query API: Test update rejects blank/whitespace-only labels
        """
        saved_query = (
            db.session.query(SavedQuery).filter(SavedQuery.label == "label1").all()[0]
        )
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/saved_query/{saved_query.id}"

        rv = self.client.put(uri, json={"label": "   "})
        data = json.loads(rv.data.decode("utf-8"))
        assert rv.status_code == 422
        assert "label" in data["message"]

    @pytest.mark.usefixtures("create_saved_queries")
    def test_update_saved_query(self):
        """
        Saved Query API: Test update
        """
        saved_query = (
            db.session.query(SavedQuery).filter(SavedQuery.label == "label1").all()[0]
        )

        put_data = {
            "schema": "schema_changed",
            "label": "label_changed",
        }

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/saved_query/{saved_query.id}"
        rv = self.client.put(uri, json=put_data)
        assert rv.status_code == 200

        model = db.session.query(SavedQuery).get(saved_query.id)
        assert model.label == "label_changed"
        assert model.schema == "schema_changed"

    @pytest.mark.usefixtures("create_saved_queries")
    def test_update_saved_query_not_found(self):
        """
        Saved Query API: Test update not found
        """
        max_id = db.session.query(func.max(SavedQuery.id)).scalar()
        self.login(ADMIN_USERNAME)

        put_data = {
            "schema": "schema_changed",
            "label": "label_changed",
        }

        uri = f"api/v1/saved_query/{max_id + 1}"
        rv = self.client.put(uri, json=put_data)
        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_saved_queries")
    def test_delete_saved_query(self):
        """
        Saved Query API: Test delete
        """
        saved_query = (
            db.session.query(SavedQuery).filter(SavedQuery.label == "label1").all()[0]
        )

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/saved_query/{saved_query.id}"
        rv = self.client.delete(uri)
        assert rv.status_code == 200

        model = db.session.query(SavedQuery).get(saved_query.id)
        assert model is None

    @pytest.mark.usefixtures("create_saved_queries")
    def test_delete_saved_query_not_found(self):
        """
        Saved Query API: Test delete not found
        """
        max_id = db.session.query(func.max(SavedQuery.id)).scalar()
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/saved_query/{max_id + 1}"
        rv = self.client.delete(uri)
        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_saved_queries")
    def test_delete_bulk_saved_queries(self):
        """
        Saved Query API: Test delete bulk
        """
        admin = self.get_user("admin")
        saved_queries = (
            db.session.query(SavedQuery).filter(SavedQuery.created_by == admin).all()
        )
        saved_query_ids = [saved_query.id for saved_query in saved_queries]

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/saved_query/?q={rison.dumps(saved_query_ids)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": f"Deleted {len(saved_query_ids)} saved queries"}
        assert response == expected_response
        saved_queries = (
            db.session.query(SavedQuery).filter(SavedQuery.created_by == admin).all()
        )
        assert saved_queries == []

    @pytest.mark.usefixtures("create_saved_queries")
    def test_delete_one_bulk_saved_queries(self):
        """
        Saved Query API: Test delete one in bulk
        """
        saved_query = db.session.query(SavedQuery).first()
        saved_query_ids = [saved_query.id]

        self.login(ADMIN_USERNAME)
        uri = f"api/v1/saved_query/?q={rison.dumps(saved_query_ids)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        assert rv.status_code == 200
        response = json.loads(rv.data.decode("utf-8"))
        expected_response = {"message": f"Deleted {len(saved_query_ids)} saved query"}
        assert response == expected_response
        saved_query_ = db.session.query(SavedQuery).get(saved_query_ids[0])
        assert saved_query_ is None

    def test_delete_bulk_saved_query_bad_request(self):
        """
        Saved Query API: Test delete bulk bad request
        """
        saved_query_ids = [1, "a"]
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/saved_query/?q={rison.dumps(saved_query_ids)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        assert rv.status_code == 400

    @pytest.mark.usefixtures("create_saved_queries")
    @patch(
        "superset.queries.saved_queries.filters.security_manager.can_access_all_queries"
    )
    def test_delete_bulk_saved_query_all_query_access_keeps_creator_filter(
        self, mock_can_access_all_queries: Mock
    ) -> None:
        """
        Saved Query API: Test all_query_access does not bypass creator scoping
        for delete.
        """
        mock_can_access_all_queries.return_value = True
        admin = self.get_user("admin")
        sample_query = (
            db.session.query(SavedQuery).filter(SavedQuery.created_by == admin).first()
        )

        self.login(GAMMA_SQLLAB_USERNAME)
        uri = f"api/v1/saved_query/?q={rison.dumps([sample_query.id])}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        assert rv.status_code == 404
        assert db.session.query(SavedQuery).get(sample_query.id) is not None

    @pytest.mark.usefixtures("create_saved_queries")
    def test_delete_bulk_saved_query_not_found(self):
        """
        Saved Query API: Test delete bulk not found
        """
        max_id = db.session.query(func.max(SavedQuery.id)).scalar()

        saved_query_ids = [max_id + 1, max_id + 2]
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/saved_query/?q={rison.dumps(saved_query_ids)}"
        rv = self.delete_assert_metric(uri, "bulk_delete")
        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_saved_queries")
    def test_export(self):
        """
        Saved Query API: Test export
        """
        admin = self.get_user("admin")
        sample_query = (
            db.session.query(SavedQuery).filter(SavedQuery.created_by == admin).first()
        )

        self.login(ADMIN_USERNAME)
        argument = [sample_query.id]
        uri = f"api/v1/saved_query/export/?q={rison.dumps(argument)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        buf = BytesIO(rv.data)
        assert is_zipfile(buf)

    @pytest.mark.usefixtures("create_saved_queries")
    def test_export_valid_token_sets_cookie(self):
        """
        Saved Query API: Test export echoes a valid token back as a cookie
        """
        admin = self.get_user("admin")
        sample_query = (
            db.session.query(SavedQuery).filter(SavedQuery.created_by == admin).first()
        )

        self.login(ADMIN_USERNAME)
        argument = [sample_query.id]
        token = "valid_token-123"  # noqa: S105
        uri = f"api/v1/saved_query/export/?q={rison.dumps(argument)}&token={token}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        cookie = self.client.get_cookie(token)
        assert cookie is not None
        assert cookie.value == "done"

    @pytest.mark.usefixtures("create_saved_queries")
    def test_export_invalid_token_skips_cookie(self):
        """
        Saved Query API: Test export ignores an invalid token instead of
        setting it as a cookie name
        """
        admin = self.get_user("admin")
        sample_query = (
            db.session.query(SavedQuery).filter(SavedQuery.created_by == admin).first()
        )

        self.login(ADMIN_USERNAME)
        argument = [sample_query.id]
        token = "bad token;with=chars"  # noqa: S105
        uri = f"api/v1/saved_query/export/?q={rison.dumps(argument)}&token={token}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        assert self.client.get_cookie(token) is None

    @pytest.mark.usefixtures("create_saved_queries")
    def test_export_not_found(self):
        """
        Saved Query API: Test export
        """
        max_id = db.session.query(func.max(SavedQuery.id)).scalar()

        self.login(ADMIN_USERNAME)
        argument = [max_id + 1, max_id + 2]
        uri = f"api/v1/saved_query/export/?q={rison.dumps(argument)}"
        rv = self.client.get(uri)
        assert rv.status_code == 404

    @pytest.mark.usefixtures("create_saved_queries")
    def test_export_not_allowed(self):
        """
        Saved Query API: Test export
        """
        admin = self.get_user("admin")
        sample_query = (
            db.session.query(SavedQuery).filter(SavedQuery.created_by == admin).first()
        )

        self.login(GAMMA_SQLLAB_USERNAME)
        argument = [sample_query.id]
        uri = f"api/v1/saved_query/export/?q={rison.dumps(argument)}"
        rv = self.client.get(uri)
        assert rv.status_code == 404

    def create_saved_query_import(self):
        buf = BytesIO()
        with ZipFile(buf, "w") as bundle:
            with bundle.open("saved_query_export/metadata.yaml", "w") as fp:
                fp.write(yaml.safe_dump(saved_queries_metadata_config).encode())
            with bundle.open(
                "saved_query_export/databases/imported_database.yaml", "w"
            ) as fp:
                fp.write(yaml.safe_dump(database_config).encode())
            with bundle.open(
                "saved_query_export/queries/imported_database/public/imported_saved_query.yaml",
                "w",
            ) as fp:
                fp.write(yaml.safe_dump(saved_queries_config).encode())
        buf.seek(0)
        return buf

    @patch("superset.commands.database.importers.v1.utils.add_permissions")
    def test_import_saved_queries(self, mock_add_permissions):
        """
        Saved Query API: Test import
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/saved_query/import/"

        buf = self.create_saved_query_import()
        form_data = {
            "formData": (buf, "saved_query.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert response == {"message": "OK", "warnings": []}
        database = (
            db.session.query(Database).filter_by(uuid=database_config["uuid"]).one()
        )
        assert database.database_name == "imported_database"

        saved_query = (
            db.session.query(SavedQuery)
            .filter_by(uuid=saved_queries_config["uuid"])
            .one()
        )
        assert saved_query.database == database

        db.session.delete(saved_query)
        db.session.delete(database)
        db.session.commit()

    @patch("superset.commands.database.importers.v1.utils.add_permissions")
    def test_import_saved_queries_overwrite(self, mock_add_permissions):
        """
        Saved Query API: Test import existing saved query returns a typed 422,
        not an unhandled 500, when overwrite is not passed.
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/saved_query/import/"

        buf = self.create_saved_query_import()
        form_data = {
            "formData": (buf, "saved_query.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert response == {"message": "OK", "warnings": []}

        # import again without overwrite flag: the existing saved query should
        # be rejected with a typed 422 validation error (not a 500), and the
        # exception must be caught locally by the endpoint rather
        # than escaping to Flask's generic exception-dispatch machinery.
        buf = self.create_saved_query_import()
        form_data = {
            "formData": (buf, "saved_query.zip"),
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 422
        assert len(response["errors"]) == 1
        error = response["errors"][0]
        assert error["message"].startswith("Error importing saved_queries")
        assert error["error_type"] == "GENERIC_COMMAND_ERROR"
        assert error["level"] == "warning"
        assert "already exists and `overwrite=true` was not passed" in str(
            error["extra"]
        )

        # import with overwrite flag
        buf = self.create_saved_query_import()
        form_data = {
            "formData": (buf, "saved_query.zip"),
            "overwrite": "true",
        }
        rv = self.client.post(uri, data=form_data, content_type="multipart/form-data")
        response = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert response == {"message": "OK", "warnings": []}

        database = (
            db.session.query(Database).filter_by(uuid=database_config["uuid"]).one()
        )
        saved_query = (
            db.session.query(SavedQuery)
            .filter_by(uuid=saved_queries_config["uuid"])
            .one()
        )

        db.session.delete(saved_query)
        db.session.delete(database)
        db.session.commit()

    def test_saved_query_kept_when_its_owner_is_deleted(self) -> None:
        """
        Saved Query API: a deleted user's saved query is kept, and only
        admins can still edit or delete it
        """
        username = "saved_query_owner_to_delete"
        self.create_user_with_roles(username, ["Gamma", "sql_lab"])
        owner = self.get_user(username)
        # Insert directly: the fresh user has no database grant, and creating
        # through the API requires access to the referenced database.
        # ``insert_saved_query`` only sets ``created_by``, so set ``user``
        # too, as creating through the API would.
        saved_query = self.insert_saved_query(
            "left behind",
            "SELECT 1",
            db_id=get_example_database().id,
            created_by=owner,
            schema="schema1",
        )
        saved_query.user = owner
        db.session.commit()
        assert saved_query.user_id == owner.id
        query_id = saved_query.id
        uri = f"api/v1/saved_query/{query_id}"
        self.logout()

        try:
            self.login(ADMIN_USERNAME)
            user_id = self.get_user(username).id
            rv = self.client.delete(f"api/v1/security/users/{user_id}")
            assert rv.status_code == 200
            db.session.expire_all()
            query = db.session.query(SavedQuery).get(query_id)
            assert query is not None
            assert query.created_by_fk is None
            assert query.user_id is None

            assert self.client.get(uri).status_code == 200
            assert self.client.put(uri, json={"label": "renamed"}).status_code == 200
            self.logout()

            self.login(GAMMA_SQLLAB_USERNAME)
            assert self.client.get(uri).status_code == 404
            assert self.client.put(uri, json={"label": "mine"}).status_code == 404
            assert self.client.delete(uri).status_code == 404
            self.logout()

            self.login(ADMIN_USERNAME)
            assert self.client.delete(uri).status_code == 200
            db.session.expire_all()
            assert db.session.query(SavedQuery).get(query_id) is None
        finally:
            if query := db.session.query(SavedQuery).get(query_id):
                db.session.delete(query)
            if user := security_manager.find_user(username):
                db.session.delete(user)
            db.session.commit()

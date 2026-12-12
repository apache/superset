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

from datetime import datetime, timedelta
from unittest import mock
import random
import string

import pytest
import rison
from sqlalchemy import event
from sqlalchemy.sql import func

import tests.integration_tests.test_app  # noqa: F401
from superset import db, security_manager
from superset.common.db_query_status import QueryStatus
from superset.models.core import Database
from superset.utils.database import get_example_database, get_main_database
from superset.utils import json
from superset.models.sql_lab import Query
from superset.queries.api import QueryRestApi

from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.constants import ADMIN_USERNAME, GAMMA_SQLLAB_USERNAME

QUERIES_FIXTURE_COUNT = 10


class TestQueryApi(SupersetTestCase):
    def insert_query(
        self,
        database_id: int,
        user_id: int,
        client_id: str,
        sql: str = "",
        select_sql: str = "",
        executed_sql: str = "",
        limit: int = 100,
        progress: int = 100,
        rows: int = 100,
        tab_name: str = "",
        status: str = "success",
        changed_on: datetime = datetime(2020, 1, 1),
        start_time: float | None = None,
        start_running_time: float | None = None,
        end_time: float | None = None,
    ) -> Query:
        database = db.session.query(Database).get(database_id)
        user = db.session.query(security_manager.user_model).get(user_id)
        query = Query(
            database=database,
            user=user,
            client_id=client_id,
            sql=sql,
            select_sql=select_sql,
            executed_sql=executed_sql,
            limit=limit,
            progress=progress,
            rows=rows,
            tab_name=tab_name,
            status=status,
            changed_on=changed_on,
            start_time=start_time,
            start_running_time=start_running_time,
            end_time=end_time,
        )
        db.session.add(query)
        db.session.commit()
        return query

    @pytest.fixture
    def create_queries(self):
        with self.create_app().app_context():
            queries = []
            admin_id = self.get_user("admin").id
            alpha_id = self.get_user("alpha").id
            example_database_id = get_example_database().id
            main_database_id = get_main_database().id
            for cx in range(QUERIES_FIXTURE_COUNT - 1):
                queries.append(
                    self.insert_query(
                        example_database_id,
                        admin_id,
                        self.get_random_string(),
                        sql=f"SELECT col1, col2 from table{cx}",  # noqa: S608
                        rows=cx,
                        status=QueryStatus.SUCCESS
                        if (cx % 2) == 0
                        else QueryStatus.RUNNING,
                    )
                )
            queries.append(
                self.insert_query(
                    main_database_id,
                    alpha_id,
                    self.get_random_string(),
                    sql=f"SELECT col1, col2 from table{QUERIES_FIXTURE_COUNT}",  # noqa: S608
                    rows=QUERIES_FIXTURE_COUNT,
                    status=QueryStatus.SUCCESS,
                )
            )

            yield queries

            # rollback changes
            for query in queries:
                db.session.delete(query)
            db.session.commit()

    @staticmethod
    def get_random_string(length: int = 10):
        letters = string.ascii_letters
        return "".join(random.choice(letters) for i in range(length))  # noqa: S311

    def test_get_query(self):
        """
        Query API: Test get query
        """
        admin = self.get_user("admin")
        client_id = self.get_random_string()
        example_db = get_example_database()
        query = self.insert_query(
            example_db.id,
            admin.id,
            client_id,
            sql="SELECT col1, col2 from table1",
            select_sql="SELECT col1, col2 from table1",
            executed_sql="SELECT col1, col2 from table1 LIMIT 100",
        )
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/query/{query.id}"
        rv = self.client.get(uri)
        assert rv.status_code == 200

        expected_result = {
            "database": {"id": example_db.id},
            "client_id": client_id,
            "end_result_backend_time": None,
            "error_message": None,
            "executed_sql": "SELECT col1, col2 from table1 LIMIT 100",
            "limit": 100,
            "progress": 100,
            "results_key": None,
            "rows": 100,
            "schema": None,
            "select_as_cta": None,
            "select_as_cta_used": False,
            "select_sql": "SELECT col1, col2 from table1",
            "sql": "SELECT col1, col2 from table1",
            "sql_editor_id": None,
            "status": "success",
            "tab_name": "",
            "tmp_schema_name": None,
            "tmp_table_name": None,
            "tracking_url": None,
        }
        data = json.loads(rv.data.decode("utf-8"))
        assert "changed_on" in data["result"]
        for key, value in data["result"].items():
            # We can't assert timestamp
            if key not in (
                "changed_on",
                "end_time",
                "start_running_time",
                "start_time",
                "id",
            ):
                assert value == expected_result[key]
        # rollback changes
        db.session.delete(query)
        db.session.commit()

    def test_get_query_not_found(self):
        """
        Query API: Test get query not found
        """
        admin = self.get_user("admin")
        client_id = self.get_random_string()
        query = self.insert_query(get_example_database().id, admin.id, client_id)
        max_id = db.session.query(func.max(Query.id)).scalar()
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/query/{max_id + 1}"
        rv = self.client.get(uri)
        assert rv.status_code == 404

        db.session.delete(query)
        db.session.commit()

    def test_get_query_no_data_access(self):
        """
        Query API: Test get query without data access
        """
        gamma1 = self.create_user(
            "gamma_1", "password", "Gamma", email="gamma1@superset.org"
        )
        gamma2 = self.create_user(
            "gamma_2", "password", "Gamma", email="gamma2@superset.org"
        )
        # Add SQLLab role to these gamma users, so they have access to queries
        sqllab_role = self.get_role("sql_lab")
        gamma1.roles.append(sqllab_role)
        gamma2.roles.append(sqllab_role)

        gamma1_client_id = self.get_random_string()
        gamma2_client_id = self.get_random_string()
        query_gamma1 = self.insert_query(
            get_example_database().id, gamma1.id, gamma1_client_id
        )
        query_gamma2 = self.insert_query(
            get_example_database().id, gamma2.id, gamma2_client_id
        )

        # Gamma1 user, only sees their own queries
        self.login(username="gamma_1", password="password")  # noqa: S106
        uri = f"api/v1/query/{query_gamma2.id}"
        rv = self.client.get(uri)
        assert rv.status_code == 404
        uri = f"api/v1/query/{query_gamma1.id}"
        rv = self.client.get(uri)
        assert rv.status_code == 200

        # Gamma2 user, only sees their own queries
        self.logout()
        self.login(username="gamma_2", password="password")  # noqa: S106
        uri = f"api/v1/query/{query_gamma1.id}"
        rv = self.client.get(uri)
        assert rv.status_code == 404
        uri = f"api/v1/query/{query_gamma2.id}"
        rv = self.client.get(uri)
        assert rv.status_code == 200

        # Admin's have the "all query access" permission
        self.logout()
        self.login(ADMIN_USERNAME)
        uri = f"api/v1/query/{query_gamma1.id}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        uri = f"api/v1/query/{query_gamma2.id}"
        rv = self.client.get(uri)
        assert rv.status_code == 200

        # rollback changes
        db.session.delete(query_gamma1)
        db.session.delete(query_gamma2)
        db.session.delete(gamma1)
        db.session.delete(gamma2)
        db.session.commit()

    @pytest.mark.usefixtures("create_queries")
    def test_get_list_query(self):
        """
        Query API: Test get list query
        """
        self.login(ADMIN_USERNAME)
        uri = "api/v1/query/"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == QUERIES_FIXTURE_COUNT
        # check expected columns
        assert sorted(list(data["result"][0].keys())) == [  # noqa: C414
            "changed_on",
            "database",
            "end_time",
            "executed_sql",
            "id",
            "rows",
            "schema",
            "sql",
            "sql_tables",
            "start_running_time",
            "start_time",
            "status",
            "tab_name",
            "tmp_table_name",
            "tracking_url",
            "user",
        ]
        assert sorted(list(data["result"][0]["user"].keys())) == [  # noqa: C414
            "first_name",
            "id",
            "last_name",
        ]
        assert list(data["result"][0]["database"].keys()) == [
            "database_name",
        ]

    @pytest.mark.usefixtures("create_queries")
    def test_get_list_query_filter_sql(self):
        """
        Query API: Test get list query filter
        """
        self.login(ADMIN_USERNAME)
        arguments = {"filters": [{"col": "sql", "opr": "ct", "value": "table2"}]}
        uri = f"api/v1/query/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 1

    @pytest.mark.usefixtures("create_queries")
    def test_get_list_query_filter_database(self):
        """
        Query API: Test get list query filter database
        """
        self.login(ADMIN_USERNAME)
        database_id = get_main_database().id
        arguments = {
            "filters": [{"col": "database", "opr": "rel_o_m", "value": database_id}]
        }
        uri = f"api/v1/query/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 1

    @pytest.mark.usefixtures("create_queries")
    def test_get_list_query_filter_user(self):
        """
        Query API: Test get list query filter user
        """
        self.login(ADMIN_USERNAME)
        alpha_id = self.get_user("alpha").id
        arguments = {"filters": [{"col": "user", "opr": "rel_o_m", "value": alpha_id}]}
        uri = f"api/v1/query/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 1

    @pytest.mark.usefixtures("create_queries")
    def test_get_list_query_filter_changed_on(self):
        """
        Query API: Test get list query filter changed_on
        """
        self.login(ADMIN_USERNAME)
        arguments = {
            "filters": [
                {"col": "changed_on", "opr": "lt", "value": "2020-02-01T00:00:00Z"},
                {"col": "changed_on", "opr": "gt", "value": "2019-12-30T00:00:00Z"},
            ]
        }
        uri = f"api/v1/query/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == QUERIES_FIXTURE_COUNT

    @pytest.mark.usefixtures("create_queries")
    def test_get_list_query_statement_count_is_per_page(self):
        """
        Query API: Test get list does not run a statement per row
        """
        self.login(ADMIN_USERNAME)
        database_id = get_example_database().id
        page_sizes = (1, QUERIES_FIXTURE_COUNT - 1)
        statements = []

        def count_statement(*args):
            statements.append(args[2])

        def get_list(page_size: int):
            query = {
                "page_size": page_size,
                "filters": [
                    {"col": "database", "opr": "rel_o_m", "value": database_id}
                ],
            }
            return self.client.get(f"api/v1/query/?q={rison.dumps(query)}")

        get_list(page_sizes[0])
        counts = {}
        for page_size in page_sizes:
            statements.clear()
            event.listen(db.engine, "before_cursor_execute", count_statement)
            try:
                rv = get_list(page_size)
            finally:
                event.remove(db.engine, "before_cursor_execute", count_statement)
            assert rv.status_code == 200
            assert len(json.loads(rv.data.decode("utf-8"))["result"]) == page_size
            counts[page_size] = len(statements)
        assert counts[page_sizes[0]] == counts[page_sizes[1]]

    @pytest.mark.usefixtures("create_queries")
    def test_get_list_query_order(self):
        """
        Query API: Test get list query filter changed_on
        """
        self.login(ADMIN_USERNAME)
        order_columns = [
            "changed_on",
            "database.database_name",
            "duration",
            "rows",
            "schema",
            "sql",
            "tab_name",
            "user.first_name",
        ]

        for order_column in order_columns:
            arguments = {"order_column": order_column, "order_direction": "asc"}
            uri = f"api/v1/query/?q={rison.dumps(arguments)}"
            rv = self.client.get(uri)
            assert rv.status_code == 200

    def test_get_list_query_order_duration(self):
        """
        Query API: Test that sorting by duration orders by end_time - start_time,
        falling back to start_time when start_running_time is absent, and treating
        NULL durations (no end_time) as zero.
        """
        admin = self.get_user("admin")
        example_db = get_example_database()
        base_time = 1_000_000.0

        # duration = 0.031 (uses start_running_time as start)
        q_long = self.insert_query(
            example_db.id,
            admin.id,
            self.get_random_string(),
            start_time=base_time,
            start_running_time=base_time + 0.005,
            end_time=base_time + 0.036,
        )
        # duration = 0.021
        q_medium = self.insert_query(
            example_db.id,
            admin.id,
            self.get_random_string(),
            start_time=base_time,
            start_running_time=None,
            end_time=base_time + 0.021,
        )
        # duration = 0 (no end_time, NULL treated as 0)
        q_null = self.insert_query(
            example_db.id,
            admin.id,
            self.get_random_string(),
            start_time=base_time,
            start_running_time=None,
            end_time=None,
        )

        # Use a unique sql_editor_id to isolate these test queries
        test_editor_id = self.get_random_string()
        q_long.sql_editor_id = test_editor_id
        q_medium.sql_editor_id = test_editor_id
        q_null.sql_editor_id = test_editor_id
        db.session.commit()

        self.login(ADMIN_USERNAME)
        arguments = {
            "order_column": "duration",
            "order_direction": "asc",
            "filters": [{"col": "sql_editor_id", "opr": "eq", "value": test_editor_id}],
        }
        uri = f"api/v1/query/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = rv.get_json()
        ids = [r["id"] for r in data["result"]]
        assert ids == [q_null.id, q_medium.id, q_long.id]

        # descending should be the reverse
        arguments["order_direction"] = "desc"
        uri = f"api/v1/query/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = rv.get_json()
        ids = [r["id"] for r in data["result"]]
        assert ids == [q_long.id, q_medium.id, q_null.id]

        db.session.delete(q_long)
        db.session.delete(q_medium)
        db.session.delete(q_null)
        db.session.commit()

    def test_get_list_query_no_data_access(self):
        """
        Query API: Test get queries no data access
        """
        admin = self.get_user("admin")
        client_id = self.get_random_string()
        query = self.insert_query(
            get_example_database().id,
            admin.id,
            client_id,
            sql="SELECT col1, col2 from table1",
        )

        self.login(GAMMA_SQLLAB_USERNAME)
        arguments = {"filters": [{"col": "sql", "opr": "sw", "value": "SELECT col1"}]}
        uri = f"api/v1/query/?q={rison.dumps(arguments)}"
        rv = self.client.get(uri)
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["count"] == 0

        # rollback changes
        db.session.delete(query)
        db.session.commit()

    def test_get_updated_since(self):
        """
        Query API: Test get queries updated since timestamp
        """
        now = datetime.utcnow()
        client_id = self.get_random_string()

        admin = self.get_user("admin")
        example_db = get_example_database()

        old_query = self.insert_query(
            example_db.id,
            admin.id,
            self.get_random_string(),
            sql="SELECT col1, col2 from table1",
            select_sql="SELECT col1, col2 from table1",
            executed_sql="SELECT col1, col2 from table1 LIMIT 100",
            changed_on=now - timedelta(days=3),
        )
        updated_query = self.insert_query(
            example_db.id,
            admin.id,
            client_id,
            sql="SELECT col1, col2 from table1",
            select_sql="SELECT col1, col2 from table1",
            executed_sql="SELECT col1, col2 from table1 LIMIT 100",
            changed_on=now - timedelta(days=1),
        )

        self.login(ADMIN_USERNAME)
        timestamp = datetime.timestamp(now - timedelta(days=2)) * 1000
        uri = f"api/v1/query/updated_since?q={rison.dumps({'last_updated_ms': timestamp})}"  # noqa: E501
        rv = self.client.get(uri)
        assert rv.status_code == 200

        expected_result = updated_query.to_dict()
        data = json.loads(rv.data.decode("utf-8"))
        assert len(data["result"]) == 1
        for key, value in data["result"][0].items():
            # We can't assert timestamp
            if key not in (
                "changed_on",
                "end_time",
                "start_running_time",
                "start_time",
                "id",
            ):
                assert value == expected_result[key]
        # rollback changes
        db.session.delete(old_query)
        db.session.delete(updated_query)
        db.session.commit()

    def test_stop_query_not_found(self):
        """
        Handles stop query when the DB engine spec does not
        have a cancel query method (with invalid client_id).
        """
        form_data = {"client_id": "foo2"}
        self.login(ADMIN_USERNAME)
        rv = self.client.post(
            "/api/v1/query/stop",
            data=json.dumps(form_data),
            content_type="application/json",
        )

        assert rv.status_code == 404
        data = json.loads(rv.data.decode("utf-8"))
        assert data["message"] == "Query with client_id foo2 not found"

    def test_stop_query(self):
        """
        Handles stop query when the DB engine spec does not
        have a cancel query method.
        """
        form_data = {"client_id": "foo"}
        admin = self.get_user("admin")
        example_db = get_example_database()
        query1 = self.insert_query(
            example_db.id,
            admin.id,
            form_data["client_id"],
            sql="SELECT col1, col2 from table1",
            select_sql="SELECT col1, col2 from table1",
            executed_sql="SELECT col1, col2 from table1 LIMIT 100",
            changed_on=datetime.utcnow() - timedelta(days=1),
            status=QueryStatus.RUNNING,
        )
        self.login(ADMIN_USERNAME)
        rv = self.client.post(
            "/api/v1/query/stop",
            data=json.dumps(form_data),
            content_type="application/json",
        )

        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["result"] == "OK"
        db.session.delete(query1)
        db.session.commit()

    def test_stop_query_already_finished(self) -> None:
        """Return the completed query rather than reporting a successful stop."""
        self.login(ADMIN_USERNAME)
        query = self.insert_query(
            get_example_database().id,
            self.get_user("admin").id,
            "done-stop",
            sql="SELECT 1",
            status=QueryStatus.SUCCESS,
        )
        try:
            response = self.client.post(
                "/api/v1/query/stop",
                json={"client_id": query.client_id},
            )

            assert response.status_code == 422
            assert response.json == {
                "message": "Could not cancel query",
                "query": query.to_dict(),
            }
            db.session.refresh(query)
            assert query.status == QueryStatus.SUCCESS
        finally:
            db.session.delete(query)
            db.session.commit()

    @mock.patch("superset.queries.api.QueryDAO.stop_query")
    def test_stop_query_missing_client_id(self, mock_stop_query: mock.Mock) -> None:
        """Return 400 on the first attempt when client_id is missing."""
        schema = QueryRestApi.stop_query_schema
        self.login(ADMIN_USERNAME)
        with mock.patch.object(schema, "load", wraps=schema.load) as mock_load:
            rv = self.client.post("/api/v1/query/stop", json={})

        assert rv.status_code == 400
        assert rv.json == {
            "message": {"client_id": ["Missing data for required field."]}
        }
        assert mock_load.call_count == 1
        mock_stop_query.assert_not_called()

    @mock.patch("superset.queries.api.QueryDAO.stop_query")
    def test_stop_query_invalid_client_id(self, mock_stop_query: mock.Mock) -> None:
        """Return 400 on the first attempt when client_id has the wrong type."""
        schema = QueryRestApi.stop_query_schema
        self.login(ADMIN_USERNAME)
        with mock.patch.object(schema, "load", wraps=schema.load) as mock_load:
            rv = self.client.post("/api/v1/query/stop", json={"client_id": 123})

        assert rv.status_code == 400
        assert rv.json == {"message": {"client_id": ["Not a valid string."]}}
        assert mock_load.call_count == 1
        mock_stop_query.assert_not_called()

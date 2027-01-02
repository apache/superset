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

from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest import mock

import pytest
import rison
from flask import current_app
from sqlalchemy import text

from superset import db, security_manager as sm
from superset.commands.dataset.exceptions import DatasetNotFoundError
from superset.common.utils.query_cache_manager import QueryCacheManager
from superset.connectors.sqla.models import (  # noqa: F401
    SqlaTable,
    SqlMetric,
    TableColumn,
)
from superset.constants import CacheRegion
from superset.daos.exceptions import DatasourceNotFound, DatasourceTypeNotSupportedError
from superset.exceptions import SupersetGenericDBErrorException
from superset.models.core import Database
from superset.subjects.utils import get_user_subject
from superset.utils import json
from superset.utils.core import backend, get_example_default_schema  # noqa: F401
from superset.utils.database import (  # noqa: F401
    get_example_database,
    get_main_database,
)
from tests.integration_tests.base_tests import db_insert_temp_object, SupersetTestCase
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
from tests.integration_tests.fixtures.datasource import get_datasource_post
from tests.integration_tests.fixtures.world_bank_dashboard import (
    load_world_bank_dashboard_with_slices,  # noqa: F401
    load_world_bank_data,  # noqa: F401
)


@contextmanager
def create_test_table_context(database: Database):
    schema = get_example_default_schema()
    full_table_name = f"{schema}.test_table" if schema else "test_table"

    with database.get_sqla_engine() as engine:
        with engine.begin() as conn:
            conn.execute(
                text(f"""
                CREATE TABLE IF NOT EXISTS {full_table_name} AS
                SELECT 1 as first, 2 as second
                """)
            )
            conn.execute(
                text(f"""
                INSERT INTO {full_table_name} (first, second) VALUES (1, 2)
                """)  # noqa: S608
            )
            conn.execute(
                text(f"""
                INSERT INTO {full_table_name} (first, second) VALUES (3, 4)
                """)  # noqa: S608
            )

    yield db.session

    with database.get_sqla_engine() as engine:
        with engine.begin() as conn:
            conn.execute(text(f"DROP TABLE {full_table_name}"))


@contextmanager
def create_and_cleanup_table(table=None):
    if table is None:
        table = SqlaTable(
            table_name="dummy_sql_table",
            database=get_example_database(),
            schema=get_example_default_schema(),
            sql="select 123 as intcol, 'abc' as strcol",
        )
    db.session.add(table)
    db.session.commit()
    try:
        yield table
    finally:
        db.session.delete(table)
        db.session.commit()


class TestDatasource(SupersetTestCase):
    def tearDown(self):
        db.session.rollback()
        super().tearDown()

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_external_metadata_for_physical_table(self):
        self.login(ADMIN_USERNAME)
        tbl = self.get_table(name="birth_names")
        url = f"/datasource/external_metadata/table/{tbl.id}/"
        resp = self.get_json_resp(url)
        col_names = {o.get("column_name") for o in resp}
        assert col_names == {
            "num_boys",
            "num",
            "gender",
            "name",
            "ds",
            "state",
            "num_girls",
        }

    def test_always_filter_main_dttm(self):
        database = get_example_database()

        sql = f"SELECT DATE() as default_dttm, DATE() as additional_dttm, 1 as metric;"  # noqa: F541
        if database.backend == "sqlite":
            pass
        elif database.backend in ["postgresql", "mysql"]:
            sql = sql.replace("DATE()", "NOW()")
        else:
            return

        query_obj = {
            "columns": ["metric"],
            "filter": [],
            "from_dttm": datetime.now() - timedelta(days=1),
            "granularity": "additional_dttm",
            "orderby": [],
            "to_dttm": datetime.now() + timedelta(days=1),
            "series_columns": [],
            "row_limit": 1000,
            "row_offset": 0,
        }
        columns = [
            TableColumn(column_name="default_dttm", type="DATETIME", is_dttm=True),
            TableColumn(column_name="additional_dttm", type="DATETIME", is_dttm=True),
        ]
        db.session.add_all(columns)
        table = SqlaTable(
            table_name="dummy_sql_table",
            database=database,
            schema=get_example_default_schema(),
            main_dttm_col="default_dttm",
            columns=columns,
            sql=sql,
        )

        with create_and_cleanup_table(table):
            table.always_filter_main_dttm = False
            result = str(table.get_sqla_query(**query_obj).sqla_query.whereclause)
            assert "default_dttm" not in result and "additional_dttm" in result  # noqa: PT018

            table.always_filter_main_dttm = True
            result = str(table.get_sqla_query(**query_obj).sqla_query.whereclause)
            assert "default_dttm" in result and "additional_dttm" in result  # noqa: PT018

    def test_external_metadata_for_virtual_table(self):
        self.login(ADMIN_USERNAME)

        with create_and_cleanup_table() as table:
            url = f"/datasource/external_metadata/table/{table.id}/"
            resp = self.get_json_resp(url)
            assert {o.get("column_name") for o in resp} == {"intcol", "strcol"}

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_external_metadata_by_name_for_physical_table(self):
        self.login(ADMIN_USERNAME)
        tbl = self.get_table(name="birth_names")
        params = rison.dumps(
            {
                "datasource_type": "table",
                "database_name": tbl.database.database_name,
                "schema_name": tbl.schema,
                "table_name": tbl.table_name,
                "normalize_columns": tbl.normalize_columns,
                "always_filter_main_dttm": tbl.always_filter_main_dttm,
            }
        )
        url = f"/datasource/external_metadata_by_name/?q={params}"
        resp = self.get_json_resp(url)
        col_names = {o.get("column_name") for o in resp}
        assert col_names == {
            "num_boys",
            "num",
            "gender",
            "name",
            "ds",
            "state",
            "num_girls",
        }

    def test_external_metadata_by_name_for_virtual_table(self):
        self.login(ADMIN_USERNAME)
        with create_and_cleanup_table() as tbl:
            params = rison.dumps(
                {
                    "datasource_type": "table",
                    "database_name": tbl.database.database_name,
                    "schema_name": tbl.schema,
                    "table_name": tbl.table_name,
                    "normalize_columns": tbl.normalize_columns,
                    "always_filter_main_dttm": tbl.always_filter_main_dttm,
                }
            )
            url = f"/datasource/external_metadata_by_name/?q={params}"
            resp = self.get_json_resp(url)
            assert {o.get("column_name") for o in resp} == {"intcol", "strcol"}

    def test_external_metadata_by_name_for_virtual_table_uses_mutator(self):
        self.login(ADMIN_USERNAME)
        with create_and_cleanup_table() as tbl:
            current_app.config["SQL_QUERY_MUTATOR"] = lambda sql, **kwargs: (
                "SELECT 456 as intcol, 'def' as mutated_strcol"
            )

            params = rison.dumps(
                {
                    "datasource_type": "table",
                    "database_name": tbl.database.database_name,
                    "schema_name": tbl.schema,
                    "table_name": tbl.table_name,
                    "normalize_columns": tbl.normalize_columns,
                    "always_filter_main_dttm": tbl.always_filter_main_dttm,
                }
            )
            url = f"/datasource/external_metadata_by_name/?q={params}"
            resp = self.get_json_resp(url)
            assert {o.get("column_name") for o in resp} == {"intcol", "mutated_strcol"}
            current_app.config["SQL_QUERY_MUTATOR"] = None

    def test_external_metadata_by_name_from_sqla_inspector(self):
        self.login(ADMIN_USERNAME)
        example_database = get_example_database()
        with create_test_table_context(example_database):
            params = rison.dumps(
                {
                    "datasource_type": "table",
                    "database_name": example_database.database_name,
                    "table_name": "test_table",
                    "schema_name": get_example_default_schema(),
                    "normalize_columns": False,
                    "always_filter_main_dttm": False,
                }
            )
            url = f"/datasource/external_metadata_by_name/?q={params}"
            resp = self.get_json_resp(url)
            col_names = {o.get("column_name") for o in resp}
            assert col_names == {"first", "second"}

        # No databases found
        params = rison.dumps(
            {
                "datasource_type": "table",
                "database_name": "foo",
                "table_name": "bar",
                "normalize_columns": False,
                "always_filter_main_dttm": False,
            }
        )
        url = f"/datasource/external_metadata_by_name/?q={params}"
        resp = self.client.get(url)
        assert resp.status_code == DatasetNotFoundError.status
        assert (
            json.loads(resp.data.decode("utf-8")).get("error")
            == DatasetNotFoundError.message
        )

        # No table found
        params = rison.dumps(
            {
                "datasource_type": "table",
                "database_name": example_database.database_name,
                "table_name": "fooooooooobarrrrrr",
                "normalize_columns": False,
                "always_filter_main_dttm": False,
            }
        )
        url = f"/datasource/external_metadata_by_name/?q={params}"
        resp = self.client.get(url)
        assert resp.status_code == DatasetNotFoundError.status
        assert (
            json.loads(resp.data.decode("utf-8")).get("error")
            == DatasetNotFoundError.message
        )

        # invalid query params
        params = rison.dumps(
            {
                "datasource_type": "table",
            }
        )
        url = f"/datasource/external_metadata_by_name/?q={params}"
        resp = self.get_json_resp(url)
        assert "error" in resp

    def test_external_metadata_for_virtual_table_template_params(self):
        self.login(ADMIN_USERNAME)
        table = SqlaTable(
            table_name="dummy_sql_table_with_template_params",
            database=get_example_database(),
            schema=get_example_default_schema(),
            sql="select {{ foo }} as intcol",
            template_params=json.dumps({"foo": "123"}),
        )
        with create_and_cleanup_table(table) as tbl:
            url = f"/datasource/external_metadata/table/{tbl.id}/"
            resp = self.get_json_resp(url)
            assert {o.get("column_name") for o in resp} == {"intcol"}

    def test_external_metadata_for_malicious_virtual_table(self):
        self.login(ADMIN_USERNAME)
        table = SqlaTable(
            table_name="malicious_sql_table",
            database=get_example_database(),
            schema=get_example_default_schema(),
            sql="delete table birth_names",
        )
        with db_insert_temp_object(table):
            url = f"/datasource/external_metadata/table/{table.id}/"
            resp = self.get_json_resp(url)
            assert resp["error"] == "Only `SELECT` statements are allowed"

    def test_external_metadata_for_multistatement_virtual_table(self):
        self.login(ADMIN_USERNAME)
        table = SqlaTable(
            table_name="multistatement_sql_table",
            database=get_example_database(),
            schema=get_example_default_schema(),
            sql="select 123 as intcol, 'abc' as strcol;"
            "select 123 as intcol, 'abc' as strcol",
        )
        with db_insert_temp_object(table):
            url = f"/datasource/external_metadata/table/{table.id}/"
            resp = self.get_json_resp(url)
            assert resp["error"] == "Only single queries supported"

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch("superset.connectors.sqla.models.SqlaTable.external_metadata")
    def test_external_metadata_error_return_400(self, mock_get_datasource):
        self.login(ADMIN_USERNAME)
        tbl = self.get_table(name="birth_names")
        url = f"/datasource/external_metadata/table/{tbl.id}/"

        mock_get_datasource.side_effect = SupersetGenericDBErrorException("oops")

        pytest.raises(
            SupersetGenericDBErrorException,
            lambda: (
                db.session.query(SqlaTable)
                .filter_by(id=tbl.id)
                .one_or_none()
                .external_metadata()
            ),
        )

        resp = self.client.get(url)
        assert resp.status_code == 400

    def compare_lists(self, l1, l2, key):
        l2_lookup = {o.get(key): o for o in l2}
        for obj1 in l1:
            obj2 = l2_lookup.get(obj1.get(key))
            for k in obj1:
                if k not in "id" and obj1.get(k):
                    assert obj1.get(k) == obj2.get(k)

    def test_save(self):
        self.login(ADMIN_USERNAME)
        tbl_id = self.get_table(name="birth_names").id

        datasource_post = get_datasource_post()
        datasource_post["id"] = tbl_id
        data = dict(data=json.dumps(datasource_post))  # noqa: C408
        resp = self.get_json_resp("/datasource/save/", data)
        for k in datasource_post:
            if k == "columns":
                self.compare_lists(datasource_post[k], resp[k], "column_name")
            elif k == "metrics":
                self.compare_lists(datasource_post[k], resp[k], "metric_name")
            elif k == "database":
                assert resp[k]["id"] == datasource_post[k]["id"]
            else:
                assert resp[k] == datasource_post[k]

    def test_save_default_endpoint_validation_success(self):
        self.login(ADMIN_USERNAME)
        tbl_id = self.get_table(name="birth_names").id

        datasource_post = get_datasource_post()
        datasource_post["id"] = tbl_id
        datasource_post["default_endpoint"] = "http://localhost/superset/1"
        data = dict(data=json.dumps(datasource_post))  # noqa: C408
        resp = self.client.post("/datasource/save/", data=data)
        assert resp.status_code == 200

    def save_datasource_from_dict(self, datasource_post):
        data = dict(data=json.dumps(datasource_post))  # noqa: C408
        resp = self.get_json_resp("/datasource/save/", data)
        return resp

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_change_database(self):
        admin_user = self.get_user("admin")
        self.login(admin_user.username)
        tbl = self.get_table(name="birth_names")
        tbl_id = tbl.id
        db_id = tbl.database_id
        datasource_post = get_datasource_post()
        datasource_post["id"] = tbl_id

        new_db = self.create_fake_db()
        datasource_post["database"]["id"] = new_db.id
        resp = self.save_datasource_from_dict(datasource_post)
        assert resp["database"]["id"] == new_db.id

        datasource_post["database"]["id"] = db_id
        resp = self.save_datasource_from_dict(datasource_post)
        assert resp["database"]["id"] == db_id

        self.delete_fake_db()

    def test_save_duplicate_key(self):
        admin_user = self.get_user("admin")
        self.login(admin_user.username)
        tbl_id = self.get_table(name="birth_names").id

        datasource_post = get_datasource_post()
        datasource_post["id"] = tbl_id
        datasource_post["columns"].extend(
            [
                {
                    "column_name": "<new column>",
                    "filterable": True,
                    "groupby": True,
                    "expression": "<enter SQL expression here>",
                    "id": "somerandomid",
                },
                {
                    "column_name": "<new column>",
                    "filterable": True,
                    "groupby": True,
                    "expression": "<enter SQL expression here>",
                    "id": "somerandomid2",
                },
            ]
        )
        data = dict(data=json.dumps(datasource_post))  # noqa: C408
        resp = self.get_json_resp("/datasource/save/", data, raise_on_error=False)
        assert "Duplicate column name(s): <new column>" in resp["error"]

    def test_save_refused_keeps_database(self):
        self.login(ADMIN_USERNAME)
        new_db_id = self.create_fake_db().id
        self.addCleanup(self.delete_fake_db)

        with create_and_cleanup_table() as tbl:
            database_id = tbl.database_id
            datasource = self.get_json_resp(f"/datasource/get/table/{tbl.id}/")
            datasource["database"]["id"] = new_db_id
            datasource["columns"] = [{"column_name": "dup"}, {"column_name": "dup"}]
            resp = self.client.post(
                "/datasource/save/", data={"data": json.dumps(datasource)}
            )
            db.session.expire_all()

            assert resp.status_code == 409
            assert tbl.database_id == database_id

    def test_save_round_trip_keeps_editors(self):
        editors = [
            get_user_subject(self.get_user(username).id)
            for username in (ALPHA_USERNAME, GAMMA_USERNAME)
        ]
        editor_ids = {editor.id for editor in editors}
        table = SqlaTable(
            table_name="editors_round_trip",
            database=get_example_database(),
            sql="select 1 as one",
            editors=editors,
        )
        self.login(ALPHA_USERNAME)

        with create_and_cleanup_table(table) as tbl:
            datasource = self.get_json_resp(f"/datasource/get/table/{tbl.id}/")
            assert {editor["id"] for editor in datasource["editors"]} == editor_ids
            datasource["description"] = "changed"
            resp = self.client.post(
                "/datasource/save/", data={"data": json.dumps(datasource)}
            )
            db.session.expire_all()

            assert resp.status_code == 200
            assert tbl.description == "changed"
            assert {editor.id for editor in tbl.editors} == editor_ids

    def test_get_datasource(self):
        admin_user = self.get_user("admin")
        self.login(admin_user.username)
        tbl = self.get_table(name="birth_names")

        datasource_post = get_datasource_post()
        datasource_post["id"] = tbl.id
        data = dict(data=json.dumps(datasource_post))  # noqa: C408
        self.get_json_resp("/datasource/save/", data)
        url = f"/datasource/get/{tbl.type}/{tbl.id}/"
        resp = self.get_json_resp(url)
        assert resp.get("type") == "table"
        col_names = {o.get("column_name") for o in resp["columns"]}
        assert col_names == {
            "num_boys",
            "num",
            "gender",
            "name",
            "ds",
            "state",
            "num_girls",
            "num_california",
        }

    def test_get_datasource_with_health_check(self):
        def my_check(datasource):
            return "Warning message!"

        current_app.config["DATASET_HEALTH_CHECK"] = my_check
        self.login(ADMIN_USERNAME)
        tbl = self.get_table(name="birth_names")
        datasource = db.session.query(SqlaTable).filter_by(id=tbl.id).one_or_none()
        assert datasource.health_check_message == "Warning message!"
        current_app.config["DATASET_HEALTH_CHECK"] = None

    def test_get_datasource_failed(self):
        from superset.daos.datasource import DatasourceDAO

        pytest.raises(
            DatasourceNotFound,
            lambda: DatasourceDAO.get_datasource("table", 9999999),
        )

        self.login(ADMIN_USERNAME)
        resp = self.get_json_resp("/datasource/get/table/500000/", raise_on_error=False)
        assert resp.get("error") == "Datasource does not exist"

    def test_get_datasource_invalid_datasource_failed(self):
        from superset.daos.datasource import DatasourceDAO

        pytest.raises(
            DatasourceTypeNotSupportedError,
            lambda: DatasourceDAO.get_datasource("druid", 9999999),
        )

        self.login(ADMIN_USERNAME)
        resp = self.get_json_resp("/datasource/get/druid/500000/", raise_on_error=False)
        assert resp.get("error") == "'druid' is not a valid DatasourceType"

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch(
        "superset.security.manager.SupersetSecurityManager.get_guest_rls_filters"
    )
    @mock.patch("superset.security.manager.SupersetSecurityManager.is_guest_user")
    @mock.patch("superset.security.manager.SupersetSecurityManager.has_guest_access")
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_get_samples_embedded_user(
        self, mock_has_guest_access, mock_is_guest_user, mock_rls
    ):
        """
        Embedded guest user can access /samples (for D2D) via the dashboard context
        passed as form_data to QueryContextFactory.
        """
        # Gamma role doesn't have dataset access (mimic embedded role),
        # but needs access to the /samples endpoint
        gamma_role = sm.find_role("Gamma")
        perm_view = sm.find_permission_view_menu("can_samples", "Datasource")
        sm.add_permission_role(gamma_role, perm_view)
        self.login(GAMMA_USERNAME)
        mock_is_guest_user.return_value = True
        mock_has_guest_access.return_value = True
        mock_rls.return_value = []
        tbl = self.get_table(name="birth_names")
        dash = self.get_dash_by_slug("births")
        try:
            uri = f"/datasource/samples?datasource_id={tbl.id}&datasource_type=table&dashboard_id={dash.id}"  # noqa: E501
            resp = self.client.post(uri, json={})
            assert resp.status_code == 200
        finally:
            sm.del_permission_role(gamma_role, perm_view)

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch(
        "superset.security.manager.SupersetSecurityManager.get_guest_rls_filters"
    )
    @mock.patch("superset.security.manager.SupersetSecurityManager.is_guest_user")
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_get_samples_embedded_user_without_dash_id(
        self, mock_is_guest_user, mock_rls
    ):
        """
        Embedded user can't access the /samples view if not providing a dashboard ID.
        """
        self.login(GAMMA_USERNAME)
        mock_is_guest_user.return_value = True
        mock_rls.return_value = []
        tbl = self.get_table(name="birth_names")
        uri = f"/datasource/samples?datasource_id={tbl.id}&datasource_type=table"
        resp = self.client.post(uri, json={})
        assert resp.status_code == 403

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @pytest.mark.usefixtures("load_world_bank_dashboard_with_slices")
    @mock.patch(
        "superset.security.manager.SupersetSecurityManager.get_guest_rls_filters"
    )
    @mock.patch("superset.security.manager.SupersetSecurityManager.is_guest_user")
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_get_samples_embedded_user_dashboard_without_dataset(
        self, mock_is_guest_user, mock_rls
    ):
        """
        Embedded user can't access the /samples view when providing a dashboard ID that
        does not include the target dataset.
        """
        self.login(GAMMA_USERNAME)
        mock_is_guest_user.return_value = True
        mock_rls.return_value = []
        tbl = self.get_table(name="birth_names")
        dash = self.get_dash_by_slug("world_health")
        uri = f"/datasource/samples?datasource_id={tbl.id}&datasource_type=table&dashboard_id={dash.id}"  # noqa: E501
        resp = self.client.post(uri, json={})
        assert resp.status_code == 403


def test_get_samples(test_client, login_as_admin, virtual_dataset):
    """
    Dataset API: Test get dataset samples
    """
    # 1. should cache data
    uri = (
        f"/datasource/samples?datasource_id={virtual_dataset.id}&datasource_type=table"
    )
    # feeds data
    test_client.post(uri, json={})
    # get from cache
    rv = test_client.post(uri, json={})
    assert rv.status_code == 200
    assert len(rv.json["result"]["data"]) == 10
    assert QueryCacheManager.has(
        rv.json["result"]["cache_key"],
        region=CacheRegion.DATA,
    )
    assert rv.json["result"]["is_cached"]

    # 2. should read through cache data
    uri2 = f"/datasource/samples?datasource_id={virtual_dataset.id}&datasource_type=table&force=true"  # noqa: E501
    # feeds data
    test_client.post(uri2, json={})
    # force query
    rv2 = test_client.post(uri2, json={})
    assert rv2.status_code == 200
    assert len(rv2.json["result"]["data"]) == 10
    assert QueryCacheManager.has(
        rv2.json["result"]["cache_key"],
        region=CacheRegion.DATA,
    )
    assert not rv2.json["result"]["is_cached"]

    # 3. data precision
    assert "colnames" in rv2.json["result"]
    assert "coltypes" in rv2.json["result"]
    assert "data" in rv2.json["result"]

    sql = (
        f"select * from ({virtual_dataset.sql}) as tbl "  # noqa: S608
        f"limit {current_app.config['SAMPLES_ROW_LIMIT']}"
    )
    eager_samples = virtual_dataset.database.get_df(sql)

    # the col3 is Decimal
    eager_samples["col3"] = eager_samples["col3"].apply(float)
    eager_samples = eager_samples.to_dict(orient="records")
    assert eager_samples == rv2.json["result"]["data"]


def test_get_samples_with_orderby(test_client, login_as_admin, virtual_dataset):
    """
    /datasource/samples should honor a caller-supplied ``orderby``, sorting the
    returned rows server-side (drill-detail header-click sort). ``col1`` holds
    the distinct values 0..9.
    """
    uri = (
        f"/datasource/samples?datasource_id={virtual_dataset.id}&datasource_type=table"
    )

    # Descending by col1 -> 9..0. This also proves the caller's orderby
    # overrides the default first-column-ascending ordering.
    rv_desc = test_client.post(uri, json={"orderby": [["col1", False]]})
    assert rv_desc.status_code == 200
    col1_desc = [row["col1"] for row in rv_desc.json["result"]["data"]]
    assert col1_desc == sorted(col1_desc, reverse=True)
    assert col1_desc[0] == 9

    # Ascending by col1 -> 0..9.
    rv_asc = test_client.post(uri, json={"orderby": [["col1", True]]})
    assert rv_asc.status_code == 200
    col1_asc = [row["col1"] for row in rv_asc.json["result"]["data"]]
    assert col1_asc == sorted(col1_asc)
    assert col1_asc[0] == 0

    # The two orderings differ and produce distinct cache keys, confirming
    # `orderby` is part of the query rather than ignored.
    assert col1_desc != col1_asc
    assert rv_desc.json["result"]["cache_key"] != rv_asc.json["result"]["cache_key"]


def test_get_samples_with_incorrect_cc(test_client, login_as_admin, virtual_dataset):
    if get_example_database().backend == "sqlite":
        return

    column = TableColumn(
        column_name="DUMMY CC",
        type="VARCHAR(255)",
        table=virtual_dataset,
        expression="INCORRECT SQL",
    )
    db.session.add(column)

    uri = (
        f"/datasource/samples?datasource_id={virtual_dataset.id}&datasource_type=table"
    )
    rv = test_client.post(uri, json={})
    # An incorrect calculated column is rejected with a clean client error
    # (422), not a 500. Parenthesizing calculated-column expressions shifts the
    # point at which the engine rejects the malformed SQL (a hard syntax error
    # in ``(INCORRECT SQL)``), so it now surfaces as a ``DatasetSamplesFailedError``
    # message ("error") rather than a structured ``INVALID_SQL_ERROR`` list
    # ("errors"); both are a 422 describing the bad SQL.
    assert rv.status_code == 422
    assert rv.json.get("error") or rv.json.get("errors"), (
        f"Expected an error payload for the invalid calculated column: {rv.json}"
    )


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_get_samples_on_physical_dataset(test_client, login_as_admin, physical_dataset):
    uri = (
        f"/datasource/samples?datasource_id={physical_dataset.id}&datasource_type=table"
    )
    rv = test_client.post(uri, json={})
    assert rv.status_code == 200
    assert QueryCacheManager.has(
        rv.json["result"]["cache_key"], region=CacheRegion.DATA
    )
    assert len(rv.json["result"]["data"]) == 10


def test_get_samples_with_filters(test_client, login_as_admin, virtual_dataset):
    uri = (
        f"/datasource/samples?datasource_id={virtual_dataset.id}&datasource_type=table"
    )
    rv = test_client.post(uri, json=None)
    assert rv.status_code == 415

    rv = test_client.post(uri, json={})
    assert rv.status_code == 200

    rv = test_client.post(uri, json={"foo": "bar"})
    assert rv.status_code == 400

    rv = test_client.post(
        uri, json={"filters": [{"col": "col1", "op": "INVALID", "val": 0}]}
    )
    assert rv.status_code == 400

    rv = test_client.post(
        uri,
        json={
            "filters": [
                {"col": "col2", "op": "==", "val": "a"},
                {"col": "col1", "op": "==", "val": 0},
            ]
        },
    )
    assert rv.status_code == 200
    assert rv.json["result"]["colnames"] == [
        "col1",
        "col2",
        "col3",
        "col4",
        "col5",
        "col6",
    ]
    assert rv.json["result"]["rowcount"] == 1

    # empty results
    rv = test_client.post(
        uri,
        json={
            "filters": [
                {"col": "col2", "op": "==", "val": "x"},
            ]
        },
    )
    assert rv.status_code == 200
    assert rv.json["result"]["colnames"] == [
        "col1",
        "col2",
        "col3",
        "col4",
        "col5",
        "col6",
    ]
    assert rv.json["result"]["rowcount"] == 0


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_get_samples_renders_url_params(test_client, login_as_admin):
    """
    Drill to detail renders ``url_param()`` with the dashboard URL params it
    is opened with, not with the macro's default.
    """
    dataset = SqlaTable(
        table_name="url_param_virtual_dataset",
        sql="SELECT '{{ url_param('tenant', 'default_tenant') }}' AS tenant",
        database=get_example_database(),
    )
    TableColumn(column_name="tenant", type="VARCHAR(255)", table=dataset)
    db.session.add(dataset)
    db.session.commit()
    try:
        uri = (
            f"/datasource/samples?datasource_id={dataset.id}"
            "&datasource_type=table&force=true"
        )

        rv = test_client.post(uri, json={"url_params": {"tenant": "zenda"}})
        assert rv.status_code == 200
        assert rv.json["result"]["data"] == [{"tenant": "zenda"}]

        rv = test_client.post(uri, json={})
        assert rv.status_code == 200
        assert rv.json["result"]["data"] == [{"tenant": "default_tenant"}]
    finally:
        db.session.delete(dataset)
        db.session.commit()


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_get_samples_with_time_filter(test_client, login_as_admin, physical_dataset):
    uri = (
        f"/datasource/samples?datasource_id={physical_dataset.id}&datasource_type=table"
    )
    payload = {
        "granularity": "col5",
        "time_range": "2000-01-02 : 2000-01-04",
    }
    rv = test_client.post(uri, json=payload)
    assert len(rv.json["result"]["data"]) == 2
    if physical_dataset.database.backend != "sqlite":
        assert [row["col5"] for row in rv.json["result"]["data"]] == [
            946771200000.0,  # 2000-01-02 00:00:00
            946857600000.0,  # 2000-01-03 00:00:00
        ]
    assert rv.json["result"]["page"] == 1
    assert rv.json["result"]["per_page"] == current_app.config["SAMPLES_ROW_LIMIT"]
    assert rv.json["result"]["total_count"] == 2


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_get_samples_with_multiple_filters(
    test_client, login_as_admin, physical_dataset
):
    # 1. empty response
    uri = (
        f"/datasource/samples?datasource_id={physical_dataset.id}&datasource_type=table"
    )
    payload = {
        "granularity": "col5",
        "time_range": "2000-01-02 : 2000-01-04",
        "filters": [
            {"col": "col4", "op": "IS NOT NULL"},
        ],
    }
    rv = test_client.post(uri, json=payload)
    assert len(rv.json["result"]["data"]) == 0

    # 2. adhoc filters, time filters, and custom where
    payload = {
        "granularity": "col5",
        "time_range": "2000-01-02 : 2000-01-04",
        "filters": [
            {"col": "col2", "op": "==", "val": "c"},
        ],
        "extras": {"where": "col3 = 1.2 and col4 is null"},
    }
    rv = test_client.post(uri, json=payload)
    assert len(rv.json["result"]["data"]) == 1
    assert rv.json["result"]["total_count"] == 1
    assert "2000-01-02" in rv.json["result"]["query"]
    assert "2000-01-04" in rv.json["result"]["query"]
    assert "col3 = 1.2" in rv.json["result"]["query"]
    assert "col4 is null" in rv.json["result"]["query"]
    assert "col2 = 'c'" in rv.json["result"]["query"]


def test_get_samples_pagination(test_client, login_as_admin, virtual_dataset):
    # 1. default page, per_page and total_count
    uri = (
        f"/datasource/samples?datasource_id={virtual_dataset.id}&datasource_type=table"
    )
    rv = test_client.post(uri, json={})
    assert rv.json["result"]["page"] == 1
    assert rv.json["result"]["per_page"] == current_app.config["SAMPLES_ROW_LIMIT"]
    assert rv.json["result"]["total_count"] == 10

    # 2. incorrect per_page
    per_pages = (10001, 0, "xx")
    for per_page in per_pages:
        uri = f"/datasource/samples?datasource_id={virtual_dataset.id}&datasource_type=table&per_page={per_page}"  # noqa: E501
        rv = test_client.post(uri, json={})
        assert rv.status_code == 400

    # 3. incorrect page or datasource_type
    uri = f"/datasource/samples?datasource_id={virtual_dataset.id}&datasource_type=table&page=xx"  # noqa: E501
    rv = test_client.post(uri, json={})
    assert rv.status_code == 400

    uri = f"/datasource/samples?datasource_id={virtual_dataset.id}&datasource_type=xx"
    rv = test_client.post(uri, json={})
    assert rv.status_code == 400

    # 4. turning pages
    uri = f"/datasource/samples?datasource_id={virtual_dataset.id}&datasource_type=table&per_page=2&page=1"  # noqa: E501
    rv = test_client.post(uri, json={})
    assert rv.json["result"]["page"] == 1
    assert rv.json["result"]["per_page"] == 2
    assert rv.json["result"]["total_count"] == 10
    assert [row["col1"] for row in rv.json["result"]["data"]] == [0, 1]

    uri = f"/datasource/samples?datasource_id={virtual_dataset.id}&datasource_type=table&per_page=2&page=2"  # noqa: E501
    rv = test_client.post(uri, json={})
    assert rv.json["result"]["page"] == 2
    assert rv.json["result"]["per_page"] == 2
    assert rv.json["result"]["total_count"] == 10
    assert [row["col1"] for row in rv.json["result"]["data"]] == [2, 3]

    # 5. Exceeding the maximum pages
    uri = f"/datasource/samples?datasource_id={virtual_dataset.id}&datasource_type=table&per_page=2&page=6"  # noqa: E501
    rv = test_client.post(uri, json={})
    assert rv.json["result"]["page"] == 6
    assert rv.json["result"]["per_page"] == 2
    assert rv.json["result"]["total_count"] == 10
    assert [row["col1"] for row in rv.json["result"]["data"]] == []


def test_dataset_editor_show_redirects_to_welcome(test_client, login_as_admin):
    """``DatasetEditor.show`` without ``?testing`` redirects via ``url_for``,
    not a bare ``"/"`` (which would escape the application root under
    subdirectory deployments). ``show`` never dereferences ``pk``."""
    rv = test_client.get("/dataset/1")
    assert rv.status_code == 302
    assert rv.headers["Location"] == "/welcome/"


def test_dataset_editor_show_redirect_honors_script_name(test_client, login_as_admin):
    """Under a subdirectory deployment ``AppRootMiddleware`` sets
    ``SCRIPT_NAME``; the redirect target must carry the application root."""
    rv = test_client.get("/dataset/1", environ_overrides={"SCRIPT_NAME": "/myapp"})
    assert rv.status_code == 302
    assert rv.headers["Location"] == "/myapp/welcome/"

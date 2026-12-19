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

from typing import Any

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.doctor import checks, definitions
from superset.doctor.checks import INFO, OK

DATASET_1 = "dataset 1: orders (/explore/?datasource_type=table&datasource_id=1)"


def _flags(mocker: MockerFixture, *enabled: str) -> None:
    mocker.patch.object(
        definitions, "is_feature_enabled", side_effect=lambda flag: flag in enabled
    )


@pytest.fixture
def models(session: Session) -> Any:
    """Create the metadata tables and return a helper that adds objects."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    def database(**kwargs: Any) -> Database:
        kwargs.setdefault("database_name", "warehouse")
        return Database(sqlalchemy_uri="sqlite://", **kwargs)

    return database


def _add(session: Session, *objects: Any) -> None:
    session.add_all(objects)
    session.commit()


@pytest.mark.parametrize(
    "text, calls",
    [
        ("WHERE owner = '{{ current_username() }}'", ["current_username() per user"]),
        (
            "{{ current_user_id() }} {% if current_user_roles() %}",
            ["current_user_id() per user", "current_user_roles() per role set"],
        ),
        (
            "{{ current_user_rls_rules() }}",
            ["current_user_rls_rules() per RLS rule set"],
        ),
        (
            "{{ get_guest_user_attribute('t') }}",
            ["get_guest_user_attribute() per embedded guest attribute value"],
        ),
        ("{{ get_guest_user_attribute('t', add_to_cache_keys=False) }}", []),
        ("{{ current_username(add_to_cache_keys=False) }}", []),
        ("{{ current_user_email( add_to_cache_keys = False ) }}", []),
        ("{{ current_user_id(False) }}", []),
        ("{{ url_param('x') }} current_username()", []),
        (
            "{{ current_username() }} {{ current_username() }}",
            ["current_username() per user"],
        ),
    ],
)
def test_per_user_calls(text: str, calls: list[str]) -> None:
    assert definitions._per_user_calls(text) == calls


def test_counts() -> None:
    objects = [("dataset", "a"), ("chart", "b"), ("dataset", "c"), ("database", "d")]

    assert definitions._counts(objects) == "2 datasets, 1 chart and 1 database"
    assert definitions._counts(objects[:1]) == "1 dataset"


def test_per_user_macros_skip_without_template_processing(
    mocker: MockerFixture,
) -> None:
    _flags(mocker)
    query = mocker.patch.object(definitions, "_definitions")

    assert [r.status for r in definitions.check_per_user_macros()] == [OK]
    query.assert_not_called()


def test_per_user_macros(mocker: MockerFixture, session: Session, models: Any) -> None:
    from superset.connectors.sqla.models import (
        RowLevelSecurityFilter,
        SqlaTable,
        SqlMetric,
        TableColumn,
    )
    from superset.models.slice import Slice

    _flags(mocker, "ENABLE_TEMPLATE_PROCESSING")
    database = models()
    _add(
        session,
        SqlaTable(
            id=1,
            table_name="orders",
            database=database,
            sql="SELECT * FROM t WHERE owner = '{{ current_username() }}'",
            columns=[
                TableColumn(
                    column_name="mine",
                    expression="owner = {{ current_user_id() }}",
                )
            ],
            metrics=[SqlMetric(metric_name="cnt", expression="COUNT(*)")],
        ),
        SqlaTable(
            id=2,
            table_name="quiet",
            database=database,
            sql="SELECT '{{ current_username(add_to_cache_keys=False) }}'",
        ),
        # Not scanned: the cache key holds RLS clause text, not a rendering per user.
        RowLevelSecurityFilter(
            id=3, name="own rows", clause="owner = '{{ current_user_email() }}'"
        ),
        Slice(
            id=4,
            slice_name="Mine",
            datasource_type="table",
            datasource_id=2,
            params='{"adhoc_filters": [{"sqlExpression": '
            '"x = {{ current_user_id() }}"}]}',
        ),
    )

    [result] = definitions.check_per_user_macros()

    assert result.status == INFO
    assert result.message.startswith("Per-user Jinja macros in 1 dataset and 1 chart.")
    assert result.details == (
        f"{DATASET_1}: current_username() per user in SQL, current_user_id() per "
        "user in calculated column 'mine'",
        "chart 4: Mine (/explore/?slice_id=4): current_user_id() per user in params",
    )


def test_per_user_macros_none(
    mocker: MockerFixture, session: Session, models: Any
) -> None:
    from superset.connectors.sqla.models import SqlaTable

    _flags(mocker, "ENABLE_TEMPLATE_PROCESSING")
    _add(
        session, SqlaTable(id=1, table_name="orders", database=models(), sql="SELECT 1")
    )

    [result] = definitions.check_per_user_macros()
    assert (result.status, result.details) == (OK, ())


def test_row_limit_is_reported(
    mocker: MockerFixture, session: Session, models: Any
) -> None:
    from superset.connectors.sqla.models import SqlaTable

    _flags(mocker, "ENABLE_TEMPLATE_PROCESSING")
    mocker.patch.object(definitions, "ROW_LIMIT", 1)
    mocker.patch.object(checks, "ROW_LIMIT", 1)
    database = models()
    _add(
        session,
        *(
            SqlaTable(
                id=i,
                table_name=f"t{i}",
                database=database,
                sql="SELECT '{{ current_username() }}'",
            )
            for i in (1, 2)
        ),
    )

    [result] = definitions.check_per_user_macros()
    assert len(result.details) == 1
    assert "Read only the first 1 matching datasets." in result.message


def test_per_user_databases(
    mocker: MockerFixture, session: Session, models: Any
) -> None:
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.slice import Slice

    _flags(mocker)
    per_user = models(
        id=1, database_name="per user", extra='{"per_user_caching": true}'
    )
    impersonating = models(id=2, database_name="as user", impersonate_user=True)
    plain = models(id=3, database_name="plain", extra='{"per_user_caching": false}')
    _add(
        session,
        per_user,
        impersonating,
        plain,
        SqlaTable(id=1, table_name="a", database=per_user),
        SqlaTable(id=2, table_name="b", database=plain),
        *(
            Slice(id=i, slice_name=f"c{i}", datasource_type="table", datasource_id=1)
            for i in (1, 2)
        ),
        Slice(id=3, slice_name="c3", datasource_type="table", datasource_id=2),
    )

    per_user_result, shared_result = definitions.check_per_user_databases()

    assert per_user_result.status == INFO
    assert per_user_result.details == (
        "database 1: per user (/databaseview/list/): per_user_caching in extra, "
        "2 charts",
    )
    assert shared_result.status == INFO
    assert shared_result.message.startswith(
        "User impersonation without per-user caching in 1 database."
    )
    assert shared_result.details == (
        "database 2: as user (/databaseview/list/): impersonate_user, 0 charts",
    )

    _flags(mocker, "CACHE_IMPERSONATION")
    [result] = definitions.check_per_user_databases()
    assert result.details[1] == (
        "database 2: as user (/databaseview/list/): impersonate_user with "
        "CACHE_IMPERSONATION, 0 charts"
    )


def test_per_user_databases_global_flag(mocker: MockerFixture) -> None:
    _flags(mocker, "CACHE_QUERY_BY_USER")

    [result] = definitions.check_per_user_databases()
    assert result.status == INFO
    assert "CACHE_QUERY_BY_USER is on" in result.message


def test_per_user_databases_none(
    mocker: MockerFixture, session: Session, models: Any
) -> None:
    _flags(mocker)
    _add(session, models(id=1))

    assert [r.status for r in definitions.check_per_user_databases()] == [OK]


def test_checks_are_registered() -> None:
    assert {"per-user-macros", "per-user-databases"} <= set(checks.CHECKS)
    assert checks.CHECKS["per-user-macros"].needs == {"metadata_db"}

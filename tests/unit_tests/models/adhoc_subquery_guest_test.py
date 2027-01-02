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
"""
What a sub-query in request-supplied SQL may read for an embedded guest.

With ``ALLOW_ADHOC_SUBQUERY`` on, a SQL metric, SQL column or ``extras``
where/having clause may contain a sub-query. Guests hold no per-table grants, so
such a sub-query may read only the request's datasource's own physical table, and
no source produced by a table function other than a built-in that reads only
its arguments.
"""

from __future__ import annotations

from typing import Any

import pytest
from flask import Flask
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.exceptions import QueryObjectValidationError, SupersetSecurityException
from superset.sql.parse import Table

ACCESS_ERRORS = (SupersetSecurityException, QueryObjectValidationError)
DENIED = "You need access to the following tables"
FUNCTION_DENIED = "cannot read from table functions here"
UNLISTED = "only from the FROM clause of a sub-query"


def _setup(
    mocker: MockerFixture,
    session: Session,
    *,
    guest: bool = True,
    granted: frozenset[str] = frozenset(),
) -> Any:
    """
    Register a database with a physical dataset ``people`` (the request's
    datasource), a physical dataset ``table_b`` and a virtual dataset
    ``people_view``; ``table_c`` is a table with no dataset. ``granted`` names
    the datasets the user holds ``datasource_access`` on.
    """
    from superset import security_manager
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    engine = session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(id=1, database_name="db", sqlalchemy_uri="sqlite://")
    people = SqlaTable(
        id=7,
        table_name="people",
        schema="main",
        columns=[
            TableColumn(column_name="region", type="VARCHAR(10)", groupby=True),
            TableColumn(column_name="tenant", type="VARCHAR(10)"),
        ],
        database=database,
    )
    table_b = SqlaTable(
        id=8,
        table_name="table_b",
        schema="main",
        columns=[TableColumn(column_name="amount", type="INTEGER")],
        database=database,
    )
    people_view = SqlaTable(
        id=9,
        table_name="people_view",
        schema="main",
        sql="SELECT region, tenant FROM people",
        columns=[TableColumn(column_name="region", type="VARCHAR(10)")],
        database=database,
    )
    session.add_all([database, people, table_b, people_view])
    session.commit()

    flags = {"EMBEDDED_SUPERSET", "ALLOW_ADHOC_SUBQUERY"}
    for target in (
        "superset.connectors.sqla.models.is_feature_enabled",
        "superset.models.helpers.is_feature_enabled",
        "superset.is_feature_enabled",
    ):
        mocker.patch(target, side_effect=lambda f: f in flags)

    granted_perms = {
        ds.perm for ds in (people, table_b, people_view) if ds.table_name in granted
    }
    mocker.patch.object(security_manager, "is_guest_user", return_value=guest)
    mocker.patch.object(security_manager, "can_access_database", return_value=False)
    mocker.patch.object(
        security_manager,
        "can_access",
        side_effect=lambda perm, view: (
            perm == "datasource_access" and view in granted_perms
        ),
    )
    mocker.patch.object(security_manager, "is_editor", return_value=False)
    mocker.patch.object(security_manager, "get_rls_filters", return_value=[])
    mocker.patch.object(
        security_manager,
        "get_guest_rls_filters",
        side_effect=lambda ds: (
            [{"clause": "tenant = 'acme'", "dataset": 7}]
            if guest and ds.id == 7
            else []
        ),
    )
    return {"people": people, "table_b": table_b, "people_view": people_view}


def _query(**kwargs: Any) -> dict[str, Any]:
    query: dict[str, Any] = {
        "granularity": None,
        "from_dttm": None,
        "to_dttm": None,
        "is_timeseries": False,
        "groupby": [],
        "metrics": [],
        "columns": [],
        "filter": [],
        "extras": {},
        "row_limit": 100,
    }
    query.update(kwargs)
    return query


def _sql_metric(expression: str) -> dict[str, Any]:
    return {"expressionType": "SQL", "sqlExpression": expression, "label": "m"}


def _metric_query(expression: str) -> dict[str, Any]:
    return _query(metrics=[_sql_metric(expression)])


def _build(app: Flask, datasource: Any, query: dict[str, Any]) -> str:
    with app.test_request_context():
        return datasource.get_query_str_extended(query, mutate=False).sql


TABLE_C = "MAX((SELECT col_x FROM table_c))"
TABLE_B = "MAX((SELECT MAX(amount) FROM table_b))"
OWN = "MAX((SELECT COUNT(*) FROM people))"


@pytest.mark.parametrize(
    "query",
    [
        pytest.param(_metric_query(TABLE_C), id="unregistered"),
        pytest.param(_metric_query(TABLE_B), id="other-dataset"),
        pytest.param(
            _metric_query("MAX((SELECT col_x FROM main.table_c))"), id="qualified"
        ),
        pytest.param(
            _metric_query("MAX((SELECT (SELECT col_x FROM table_c) FROM people))"),
            id="nested",
        ),
        pytest.param(
            _metric_query(
                "MAX((WITH c AS (SELECT col_x FROM table_c) SELECT col_x FROM c))"
            ),
            id="cte",
        ),
        pytest.param(
            _query(
                columns=[
                    {
                        "expressionType": "SQL",
                        "label": "c",
                        "sqlExpression": "(SELECT col_x FROM table_c)",
                    }
                ],
                metrics=[_sql_metric("COUNT(*)")],
            ),
            id="sql-column",
        ),
        pytest.param(
            _query(
                columns=["region"],
                metrics=[_sql_metric("COUNT(*)")],
                extras={"where": "(SELECT col_x FROM table_c) = 'x'"},
            ),
            id="extras-where",
        ),
        pytest.param(
            _query(
                columns=["region"],
                groupby=["region"],
                metrics=[_sql_metric("COUNT(*)")],
                extras={"having": "COUNT(*) > (SELECT COUNT(*) FROM table_c)"},
            ),
            id="extras-having",
        ),
    ],
)
def test_guest_refused_other_table(
    mocker: MockerFixture, session: Session, app: Flask, query: dict[str, Any]
) -> None:
    datasets = _setup(mocker, session, granted=frozenset({"people", "table_b"}))
    with pytest.raises(ACCESS_ERRORS, match=DENIED):
        _build(app, datasets["people"], query)


def test_guest_allowed_own_table_with_guest_rls(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    datasets = _setup(mocker, session)
    sql = _build(app, datasets["people"], _metric_query(OWN))
    assert "tenant = 'acme'" in sql


def test_guest_cte_name_is_not_a_table(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    datasets = _setup(mocker, session)
    _build(
        app,
        datasets["people"],
        _metric_query(
            "MAX((WITH table_c AS (SELECT tenant FROM people) "
            "SELECT tenant FROM table_c))"
        ),
    )


def test_guest_refused_virtual_dataset_underlying_table(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """A virtual dataset's grant covers its query's output, not the tables
    under it."""
    datasets = _setup(mocker, session)
    with pytest.raises(ACCESS_ERRORS, match=DENIED):
        _build(app, datasets["people_view"], _metric_query(OWN))


def test_guest_refused_function_source_without_sql_in_message(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    datasets = _setup(mocker, session)
    with pytest.raises(ACCESS_ERRORS, match=FUNCTION_DENIED) as excinfo:
        _build(
            app,
            datasets["people"],
            _metric_query("MAX((SELECT COUNT(*) FROM pragma_table_info('people')))"),
        )
    assert "pragma_table_info" not in str(excinfo.value).lower()


def test_user_reads_granted_dataset(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """Unlike a guest, a user may read another dataset they are granted."""
    datasets = _setup(
        mocker, session, guest=False, granted=frozenset({"people", "table_b"})
    )
    sql = _build(app, datasets["people"], _metric_query(TABLE_B))
    assert "table_b" in sql


@pytest.mark.parametrize(
    "engine, expression, match",
    [
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE(SPLIT_TO_TABLE("
            "(SELECT col_x FROM sch_b.t LIMIT 1), ','))))",
            FUNCTION_DENIED,
        ),
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE(STRTOK_SPLIT_TO_TABLE("
            "(SELECT col_x FROM sch_b.t LIMIT 1), ','))))",
            FUNCTION_DENIED,
        ),
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE(GENERATOR("
            "ROWCOUNT => (SELECT COUNT(*) FROM sch_b.t)))))",
            FUNCTION_DENIED,
        ),
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE(EXPLODE(input => PARSE_JSON('[1]')))))",
            FUNCTION_DENIED,
        ),
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE(my_udtf(1))))",
            FUNCTION_DENIED,
        ),
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE(INFORMATION_SCHEMA.QUERY_HISTORY())))",
            FUNCTION_DENIED,
        ),
        ("postgresql", "MAX((SELECT COUNT(*) FROM pg_ls_dir('.')))", FUNCTION_DENIED),
        (
            "mssql",
            "MAX((SELECT COUNT(*) FROM people CROSS APPLY dbo.fn(people.x) f))",
            FUNCTION_DENIED,
        ),
        # The function reads its argument, which reads another table
        (
            "postgresql",
            "MAX((SELECT COUNT(*) FROM people, "
            "LATERAL UNNEST((SELECT a FROM sch_b.t)) u))",
            DENIED + r': "sch_b\.t"',
        ),
        (
            "postgresql",
            "MAX((SELECT unnest((SELECT array_agg(col_x) FROM sch_b.t)) LIMIT 1))",
            DENIED + r': "sch_b\.t"',
        ),
        # ... also where a CTE elsewhere has the table's name
        (
            "postgresql",
            "MAX((SELECT COUNT(*) FROM people, LATERAL UNNEST("
            "(SELECT ARRAY_AGG(col_x) FROM table_c)) u)) "
            "+ MAX((WITH table_c AS (SELECT 1 AS col_x) SELECT col_x FROM table_c))",
            DENIED + r': "public\.table_c"',
        ),
        # A source taking another's alias
        (
            "sqlite",
            "MAX((SELECT MAX(col_x) FROM table_c AS q, (SELECT 1 AS one) AS q))",
            UNLISTED,
        ),
        (
            "sqlite",
            "MAX((SELECT MAX(col_x) FROM table_c AS q, "
            "(WITH table_c AS (SELECT 1 AS one) SELECT one FROM table_c) AS q))",
            UNLISTED,
        ),
        ("clickhouse", "countIf(user_id IN sch_b.members)", UNLISTED),
        ("clickhouse", "countIf(user_id IN (sch_b.members))", UNLISTED),
        ("clickhouse", "countIf(notIn(user_id, sch_b.members))", UNLISTED),
        ("clickhouse", "countIf(`in`(user_id, (members)))", UNLISTED),
        (
            "clickhouse",
            "countIf(user_id IN remote('h', 'sch_b', 'members'))",
            UNLISTED,
        ),
        ("clickhouse", "countIf(notIn(user_id, numbers(10)))", UNLISTED),
        ("clickhouse", "max(hasColumnInTable('sch_b', 'members', 'c'))", UNLISTED),
        ("clickhouse", "max(joinGet('sch_b.members', 'v', user_id))", UNLISTED),
        (
            "clickhouse",
            "MAX((SELECT count() FROM people WHERE globalNullIn(user_id, members)))",
            UNLISTED,
        ),
        (
            "clickhouse",
            "MAX((SELECT count() FROM people WHERE user_id IN ((members))))",
            UNLISTED,
        ),
        # A table joined after an ARRAY JOIN is still another table
        (
            "clickhouse",
            "MAX((SELECT count() FROM people ARRAY JOIN tags "
            "JOIN table_c ON people.id = table_c.id))",
            DENIED,
        ),
        (
            "clickhouse",
            "MAX((SELECT count() FROM table_c ARRAY JOIN tags))",
            DENIED,
        ),
        # ... also when named through IDENTIFIER('<name>')
        (
            "snowflake",
            "MAX((SELECT FLATTEN("
            "(SELECT ARRAY_AGG(col_x) FROM IDENTIFIER('table_c')))))",
            DENIED + r': "public\.table_c"',
        ),
    ],
)
def test_guest_refused_per_dialect(
    mocker: MockerFixture, app: Flask, engine: str, expression: str, match: str
) -> None:
    from superset import security_manager
    from superset.models.helpers import validate_adhoc_subquery

    mocker.patch(
        "superset.models.helpers.is_feature_enabled",
        side_effect=lambda f: f == "ALLOW_ADHOC_SUBQUERY",
    )
    mocker.patch("superset.models.helpers.get_rls_schema", return_value="public")
    mocker.patch("superset.models.helpers.apply_rls", return_value=False)
    mocker.patch.object(security_manager, "is_guest_user", return_value=True)
    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    with (
        app.test_request_context(),
        pytest.raises(SupersetSecurityException, match=match),
    ):
        validate_adhoc_subquery(
            expression,
            database,
            None,
            "public",
            engine,
            authorize_tables=True,
            own_table=Table("people", "public"),
        )


@pytest.mark.parametrize(
    "expression",
    [
        "MAX((SELECT col_x FROM IDENTIFIER('table' || '_c')))",
        "MAX((SELECT col_x FROM public.IDENTIFIER('table' || '_c')))",
        "MAX((SELECT col_x FROM IDENTIFIER(CONCAT('table', '_c'))))",
        "MAX((SELECT col_x FROM IDENTIFIER($tc)))",
        "MAX((SELECT col_x FROM IDENTIFIER(:tc)))",
        "MAX((SELECT col_x FROM IDENTIFIER(?)))",
        "MAX((SELECT col_x FROM IDENTIFIER((SELECT 'table_c'))))",
        "MAX((SELECT col_x FROM tc JOIN IDENTIFIER('table' || '_c') v ON TRUE))",
        "MAX((WITH c AS (SELECT col_x FROM IDENTIFIER('table' || '_c')) "
        "SELECT col_x FROM c))",
        "MAX((SELECT col_x FROM IDENTIFIER('public.table_c')))",
        "MAX((SELECT col_x FROM IDENTIFIER('\"tc\"')))",
        # A computed schema or catalog, which the table's name leaves out
        "MAX((SELECT col_x FROM IDENTIFIER('sch_a').tc))",
        "MAX((SELECT col_x FROM IDENTIFIER($s).tc))",
        "MAX((SELECT col_x FROM IDENTIFIER('cat').public.tc))",
        "MAX((SELECT col_x FROM cat.IDENTIFIER($s).tc))",
        # A quoted empty schema is not the guest's schema
        'MAX((SELECT col_x FROM "".tc))',
        "MAX((WITH tc AS (SELECT 1 AS col_x) "
        "SELECT col_x FROM IDENTIFIER('sch_a').tc))",
    ],
)
def test_guest_refused_computed_snowflake_identifier(
    mocker: MockerFixture, app: Flask, expression: str
) -> None:
    """``IDENTIFIER()`` names the table its argument evaluates to when the query
    runs. Only a single plain name can be checked before then, so any other
    argument is refused, even where it starts with the guest's own table."""
    from superset import security_manager
    from superset.models.helpers import validate_adhoc_subquery

    mocker.patch(
        "superset.models.helpers.is_feature_enabled",
        side_effect=lambda f: f == "ALLOW_ADHOC_SUBQUERY",
    )
    mocker.patch("superset.models.helpers.get_rls_schema", return_value="public")
    mocker.patch("superset.models.helpers.apply_rls", return_value=False)
    mocker.patch.object(security_manager, "is_guest_user", return_value=True)
    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    with (
        app.test_request_context(),
        pytest.raises(SupersetSecurityException, match=FUNCTION_DENIED),
    ):
        validate_adhoc_subquery(
            expression,
            database,
            None,
            "public",
            "snowflake",
            authorize_tables=True,
            own_table=Table("tc", "public"),
        )


@pytest.mark.parametrize(
    "expression",
    [
        "MAX((SELECT COUNT(*) FROM IDENTIFIER('tc')))",
        "MAX((SELECT COUNT(*) FROM public.IDENTIFIER('tc')))",
    ],
)
def test_guest_allowed_snowflake_identifier_naming_own_table(
    mocker: MockerFixture, app: Flask, expression: str
) -> None:
    """``IDENTIFIER('<name>')`` with a single plain name reads that table."""
    from superset import security_manager
    from superset.models.helpers import validate_adhoc_subquery

    mocker.patch(
        "superset.models.helpers.is_feature_enabled",
        side_effect=lambda f: f == "ALLOW_ADHOC_SUBQUERY",
    )
    mocker.patch("superset.models.helpers.get_rls_schema", return_value="public")
    mocker.patch("superset.models.helpers.apply_rls", return_value=False)
    mocker.patch.object(security_manager, "is_guest_user", return_value=True)
    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    with app.test_request_context():
        validate_adhoc_subquery(
            expression,
            database,
            None,
            "public",
            "snowflake",
            authorize_tables=True,
            own_table=Table("tc", "public"),
        )


def test_guest_refused_snowflake_identifier_sharing_a_cte_name(
    mocker: MockerFixture, app: Flask
) -> None:
    """``IDENTIFIER('table_c')`` is checked as the table ``table_c`` even where a CTE
    has that name."""
    from superset import security_manager
    from superset.models.helpers import validate_adhoc_subquery

    mocker.patch(
        "superset.models.helpers.is_feature_enabled",
        side_effect=lambda f: f == "ALLOW_ADHOC_SUBQUERY",
    )
    mocker.patch("superset.models.helpers.get_rls_schema", return_value="public")
    mocker.patch("superset.models.helpers.apply_rls", return_value=False)
    mocker.patch.object(security_manager, "is_guest_user", return_value=True)
    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    with (
        app.test_request_context(),
        pytest.raises(SupersetSecurityException, match=DENIED),
    ):
        validate_adhoc_subquery(
            "MAX((WITH table_c AS (SELECT 1 AS col_x) "
            "SELECT col_x FROM IDENTIFIER('table_c')))",
            database,
            None,
            "public",
            "snowflake",
            authorize_tables=True,
            own_table=Table("tc", "public"),
        )


def test_guest_allowed_catalog_only_reference_to_own_table(
    mocker: MockerFixture, app: Flask
) -> None:
    """``DB..people`` names the own table through the schema its catalog gives
    it, end to end."""
    from superset import security_manager
    from superset.models.helpers import validate_adhoc_subquery

    mocker.patch(
        "superset.models.helpers.is_feature_enabled",
        side_effect=lambda f: f == "ALLOW_ADHOC_SUBQUERY",
    )
    mocker.patch("superset.models.helpers.get_rls_schema", return_value="PUBLIC")
    mocker.patch("superset.models.helpers.apply_rls", return_value=False)
    mocker.patch.object(security_manager, "is_guest_user", return_value=True)
    database = mocker.MagicMock()
    database.get_default_catalog.return_value = "DB"
    database.db_engine_spec.get_catalog_reference_schema.return_value = "PUBLIC"
    with app.test_request_context():
        validate_adhoc_subquery(
            "MAX((SELECT COUNT(*) FROM DB..people))",
            database,
            "DB",
            "PUBLIC",
            "snowflake",
            authorize_tables=True,
            own_table=Table("people", "PUBLIC", "DB"),
        )


def test_catalog_only_reference_is_not_own_table(mocker: MockerFixture) -> None:
    """``DB..people`` reads the schema its catalog gives it, not the query's."""
    from superset.models.helpers import get_other_tables

    database = mocker.MagicMock()
    database.db_engine_spec.get_catalog_reference_schema.return_value = "PUBLIC"
    assert get_other_tables(
        [Table("people", None, "DB"), Table("people")],
        database,
        "DB",
        "ANALYTICS",
        Table("people", "ANALYTICS", "DB"),
    ) == [Table("people", "PUBLIC", "DB")]


def _cache_keys(
    mocker: MockerFixture, app: Flask, datasource: Any, query: dict[str, Any]
) -> list[list[str]]:
    from superset import security_manager

    keys = []
    with app.test_request_context():
        for guest in (False, True):
            mocker.patch.object(security_manager, "is_guest_user", return_value=guest)
            keys.append(sorted(map(str, datasource.get_extra_cache_keys(query))))
    return keys


def test_guest_cache_key_differs_from_user(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """The guest check runs when SQL is built, which a cache hit skips, so a
    result a user cached is not served to a guest."""
    datasets = _setup(mocker, session, granted=frozenset({"people", "table_b"}))
    user, guest = _cache_keys(mocker, app, datasets["people"], _metric_query(TABLE_B))
    assert user != guest


def test_cache_key_without_subquery_unchanged_for_guest(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    datasets = _setup(mocker, session)
    user, guest = _cache_keys(
        mocker, app, datasets["people"], _metric_query("COUNT(*)")
    )
    assert user == guest


@pytest.mark.parametrize(
    "engine, expression",
    [
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE(FLATTEN(input => PARSE_JSON('[1]')))))",
        ),
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM people, LATERAL FLATTEN(input => people.x)))",
        ),
        ("hive", "MAX((SELECT COUNT(*) FROM people LATERAL VIEW EXPLODE(people.x) e))"),
        ("postgresql", "MAX((SELECT COUNT(*) FROM UNNEST(ARRAY[1, 2])))"),
    ],
)
def test_guest_allowed_argument_only_functions(
    mocker: MockerFixture, app: Flask, engine: str, expression: str
) -> None:
    """Built-ins that read only their arguments read nothing beyond the own
    table."""
    from superset import security_manager
    from superset.models.helpers import validate_adhoc_subquery

    mocker.patch(
        "superset.models.helpers.is_feature_enabled",
        side_effect=lambda f: f == "ALLOW_ADHOC_SUBQUERY",
    )
    mocker.patch("superset.models.helpers.get_rls_schema", return_value="public")
    mocker.patch("superset.models.helpers.apply_rls", return_value=False)
    mocker.patch.object(security_manager, "is_guest_user", return_value=True)
    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    with app.test_request_context():
        validate_adhoc_subquery(
            expression,
            database,
            None,
            "public",
            engine,
            authorize_tables=True,
            own_table=Table("people", "public"),
        )

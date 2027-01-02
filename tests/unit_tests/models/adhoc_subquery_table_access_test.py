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
Table access for sub-queries in request-supplied SQL fragments.

With ``ALLOW_ADHOC_SUBQUERY`` on, a SQL metric, SQL column or ``extras``
where/having clause may contain a sub-query that reads another table. The
request's datasource grant covers only that datasource, so every other table a
sub-query reads must be a physical dataset the user can access, which keeps the
dataset's row level security on it. A table with no dataset, or one produced by a
table function, is refused even with access to the whole database. Guests
(embedded dashboards) hold no per-table grants, so a sub-query may only read the
datasource's own physical table.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from flask import Flask
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.exceptions import QueryObjectValidationError, SupersetSecurityException
from superset.sql.parse import Table

ACCESS_ERRORS = (SupersetSecurityException, QueryObjectValidationError)
DENIED = "You need access to the following tables|only through a dataset you can access"


def _setup(
    mocker: MockerFixture,
    session: Session,
    *,
    flag_on: bool = True,
    guest: bool = False,
    granted: frozenset[str] = frozenset(),
    database_access: bool = False,
) -> Any:
    """
    Register a database with a physical dataset ``people`` (the request's
    datasource), a physical dataset ``table_b`` and a virtual dataset
    ``people_view``; ``table_c`` is a table with no dataset. ``granted`` names
    the datasets the user holds ``datasource_access`` on.
    """
    from superset import security_manager
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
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
            TableColumn(
                column_name="stored_amount",
                type="INTEGER",
                expression="(SELECT MAX(amount) FROM table_b)",
            ),
        ],
        metrics=[
            SqlMetric(
                metric_name="stored_table_b_max",
                expression="MAX((SELECT MAX(amount) FROM table_b))",
            )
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

    flags = {"EMBEDDED_SUPERSET"} | ({"ALLOW_ADHOC_SUBQUERY"} if flag_on else set())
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
    mocker.patch.object(
        security_manager, "can_access_database", return_value=database_access
    )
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


@pytest.mark.parametrize("guest", [False, True], ids=["user", "guest"])
def test_unregistered_table_refused(
    mocker: MockerFixture, session: Session, app: Flask, guest: bool
) -> None:
    datasets = _setup(mocker, session, guest=guest, granted=frozenset({"people"}))
    with pytest.raises(ACCESS_ERRORS, match=DENIED):
        _build(app, datasets["people"], _metric_query(TABLE_C))


@pytest.mark.parametrize("guest", [False, True], ids=["user", "guest"])
def test_ungranted_dataset_table_refused(
    mocker: MockerFixture, session: Session, app: Flask, guest: bool
) -> None:
    datasets = _setup(mocker, session, guest=guest, granted=frozenset({"people"}))
    with pytest.raises(ACCESS_ERRORS, match=DENIED):
        _build(app, datasets["people"], _metric_query(TABLE_B))


def test_granted_dataset_table_allowed_for_user(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    datasets = _setup(mocker, session, granted=frozenset({"people", "table_b"}))
    sql = _build(app, datasets["people"], _metric_query(TABLE_B))
    assert "table_b" in sql


def test_granted_dataset_table_refused_for_guest(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """A guest role holding a dataset grant still cannot read it through a
    sub-query: guests read only the request's own table."""
    datasets = _setup(
        mocker, session, guest=True, granted=frozenset({"people", "table_b"})
    )
    with pytest.raises(ACCESS_ERRORS, match=DENIED):
        _build(app, datasets["people"], _metric_query(TABLE_B))


@pytest.mark.parametrize("guest", [False, True], ids=["user", "guest"])
def test_own_table_allowed(
    mocker: MockerFixture, session: Session, app: Flask, guest: bool
) -> None:
    """The request is already authorized for its datasource's own table, even
    when the grant comes from somewhere other than ``datasource_access``."""
    datasets = _setup(mocker, session, guest=guest)
    sql = _build(app, datasets["people"], _metric_query(OWN))
    assert "FROM people" in sql or 'FROM "people"' in sql or "main.people" in sql
    if guest:
        assert "tenant = 'acme'" in sql


def test_own_table_qualified_allowed(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    datasets = _setup(mocker, session)
    _build(
        app,
        datasets["people"],
        _metric_query("MAX((SELECT COUNT(*) FROM main.people))"),
    )


def test_virtual_dataset_underlying_table_refused_for_guest(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """A virtual dataset's grant covers its query's output, not the tables
    under it, so a guest cannot read them through a sub-query."""
    datasets = _setup(mocker, session, guest=True)
    with pytest.raises(ACCESS_ERRORS, match=DENIED):
        _build(app, datasets["people_view"], _metric_query(OWN))


def test_table_without_dataset_refused_with_database_access(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """Only a dataset carries row level security, so a table without one is
    refused even to a user who may read the whole database."""
    datasets = _setup(mocker, session, database_access=True)
    with pytest.raises(ACCESS_ERRORS, match=DENIED):
        _build(app, datasets["people"], _metric_query(TABLE_C))


def test_database_access_allows_dataset_table(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """Database access covers the datasets in it, as it does for the datasets
    themselves."""
    datasets = _setup(mocker, session, database_access=True)
    sql = _build(app, datasets["people"], _metric_query(TABLE_B))
    assert "table_b" in sql


def test_dataset_editor_without_grant_refused(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """Editing a dataset does not grant its data to a sub-query."""
    from superset import security_manager

    datasets = _setup(mocker, session, granted=frozenset({"people"}))
    mocker.patch.object(security_manager, "is_editor", return_value=True)
    with pytest.raises(ACCESS_ERRORS, match=DENIED):
        _build(app, datasets["people"], _metric_query(TABLE_B))


def test_virtual_dataset_name_is_not_a_table_dataset(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """A virtual dataset sharing a table's name wraps its own query, so a grant
    on it does not cover the table."""
    datasets = _setup(mocker, session, granted=frozenset({"people", "people_view"}))
    with pytest.raises(ACCESS_ERRORS, match=DENIED):
        _build(
            app,
            datasets["people"],
            _metric_query("MAX((SELECT COUNT(*) FROM people_view))"),
        )


def test_dataset_rls_applies_to_subquery_table(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """The dataset a sub-query reads brings its row level security with it."""
    from superset import security_manager

    datasets = _setup(mocker, session, granted=frozenset({"people", "table_b"}))
    mocker.patch.object(
        security_manager,
        "get_rls_filters",
        side_effect=lambda table: (
            [SimpleNamespace(id=1, clause="amount < 100", group_key=None)]
            if table.table_name == "table_b"
            else []
        ),
    )
    sql = _build(app, datasets["people"], _metric_query(TABLE_B))
    assert "amount < 100" in sql


@pytest.mark.parametrize(
    "query",
    [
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
        pytest.param(
            _query(
                columns=["region"],
                metrics=[_sql_metric("COUNT(*)")],
                filter=[
                    {
                        "col": {
                            "expressionType": "SQL",
                            "label": "f",
                            "sqlExpression": "(SELECT col_x FROM table_c)",
                        },
                        "op": "==",
                        "val": "x",
                    }
                ],
            ),
            id="sql-column-filter",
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
            _metric_query("MAX((SELECT col_x FROM main.table_c))"), id="qualified"
        ),
        pytest.param(
            _metric_query("MAX((SELECT col_x FROM {{ 'table' ~ '_c' }}))"),
            id="jinja",
        ),
    ],
)
def test_foreign_table_refused_in_every_sink(
    mocker: MockerFixture, session: Session, app: Flask, query: dict[str, Any]
) -> None:
    datasets = _setup(mocker, session, granted=frozenset({"people"}))
    with pytest.raises(ACCESS_ERRORS, match=DENIED):
        _build(app, datasets["people"], query)


def test_cte_name_is_not_a_table(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """A CTE defined inside the sub-query is not checked as a table."""
    datasets = _setup(mocker, session)
    _build(
        app,
        datasets["people"],
        _metric_query(
            "MAX((WITH table_c AS (SELECT tenant FROM people) "
            "SELECT tenant FROM table_c))"
        ),
    )


def test_refusal_names_the_table(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    datasets = _setup(mocker, session, granted=frozenset({"people"}))
    with pytest.raises(ACCESS_ERRORS, match=DENIED) as excinfo:
        _build(app, datasets["people"], _metric_query(TABLE_C))
    assert "table_c" in str(excinfo.value)


def test_flag_off_unchanged(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    datasets = _setup(mocker, session, flag_on=False, database_access=True)
    with pytest.raises(ACCESS_ERRORS, match="cannot contain sub-queries"):
        _build(app, datasets["people"], _metric_query(TABLE_C))


def test_stored_metric_not_checked_per_viewer(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """A metric defined on the dataset is part of the dataset, like a virtual
    dataset's SQL, so viewers are not checked against the tables it reads."""
    datasets = _setup(mocker, session, granted=frozenset({"people"}))
    sql = _build(app, datasets["people"], _query(metrics=["stored_table_b_max"]))
    assert "table_b" in sql


def _cache_keys_per_viewer(
    app: Flask, datasource: Any, query: dict[str, Any]
) -> list[list[str]]:
    """Collect the extra cache keys for two signed-in viewers."""
    from flask_appbuilder.security.sqla.models import User

    from superset.utils.core import override_user

    keys: list[list[str]] = []
    with app.test_request_context():
        for user_id in (1, 2):
            with override_user(User(id=user_id, username=f"viewer{user_id}")):
                keys.append(sorted(map(str, datasource.get_extra_cache_keys(query))))
    return keys


@pytest.mark.parametrize(
    "query",
    [
        pytest.param(_query(metrics=["stored_table_b_max"]), id="metric"),
        pytest.param(_query(columns=["stored_amount"]), id="column"),
        pytest.param(
            _query(filter=[{"col": "stored_amount", "op": ">", "val": 0}]),
            id="filter-on-column",
        ),
        pytest.param(
            _query(columns=[{"sqlExpression": "stored_amount", "label": "amount"}]),
            id="column-by-reference",
        ),
    ],
)
def test_saved_subquery_cache_key_shared_with_same_rls(
    mocker: MockerFixture, session: Session, app: Flask, query: dict[str, Any]
) -> None:
    """Saved SQL contributes its row filters without a viewer access check."""
    from superset import security_manager

    datasets: dict[str, Any] = _setup(mocker, session, granted=frozenset({"people"}))
    mocker.patch.object(
        security_manager,
        "get_rls_filters",
        side_effect=lambda table: (
            [SimpleNamespace(id=1, clause="amount < 100", group_key=None)]
            if table.table_name == "table_b"
            else []
        ),
    )
    keys: list[list[str]] = _cache_keys_per_viewer(app, datasets["people"], query)
    assert any("amount < 100" in key for key in keys[0])
    assert not any(key.startswith("subquery-tables-read-by-user-") for key in keys[0])
    assert keys[0] == keys[1]


@pytest.mark.parametrize(
    "query",
    [
        pytest.param(_metric_query(TABLE_B), id="adhoc-metric"),
        pytest.param(
            _query(columns=[{"sqlExpression": TABLE_B, "label": "amount"}]),
            id="adhoc-column",
        ),
        pytest.param(
            _query(groupby=["(SELECT MAX(amount) FROM table_b)"]),
            id="groupby-string",
        ),
        pytest.param(
            _query(extras={"where": "(SELECT MAX(amount) FROM table_b) > 0"}),
            id="where",
        ),
        pytest.param(_query(extras={"having": f"{TABLE_B} > 0"}), id="having"),
        pytest.param(
            _query(metrics=["stored_table_b_max", _sql_metric(TABLE_B)]),
            id="same-sql-saved-and-adhoc",
        ),
    ],
)
def test_cache_key_scoped_to_viewer_when_subquery_reads_other_table(
    mocker: MockerFixture, session: Session, app: Flask, query: dict[str, Any]
) -> None:
    """The check runs when SQL is built, which a cache hit skips, so a result
    that read another table is not shared between viewers."""
    datasets: dict[str, Any] = _setup(
        mocker, session, granted=frozenset({"people", "table_b"})
    )
    keys: list[list[str]] = _cache_keys_per_viewer(app, datasets["people"], query)
    assert keys[0] != keys[1]
    assert "subquery-tables-read-by-user-1" in keys[0]
    assert "subquery-tables-read-by-user-2" in keys[1]


def test_cache_key_shared_when_subquery_reads_own_table(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    datasets = _setup(mocker, session)
    first, second = _cache_keys_per_viewer(app, datasets["people"], _metric_query(OWN))
    assert first == second


FUNCTION_SOURCE = "MAX((SELECT COUNT(*) FROM pragma_table_info('people')))"
FUNCTION_DENIED = "can read only datasets"
GUEST_FUNCTION_DENIED = "cannot read from table functions here"


def test_sqlite_json_each_refused(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """Outside the engines whose built-in names user functions cannot take,
    even an argument-only built-in is treated as a function source."""
    datasets = _setup(mocker, session, granted=frozenset({"people"}))
    with pytest.raises(ACCESS_ERRORS, match=FUNCTION_DENIED):
        _build(
            app,
            datasets["people"],
            _metric_query("MAX((SELECT COUNT(*) FROM json_each('[1, 2]')))"),
        )


@pytest.mark.parametrize("guest", [False, True], ids=["user", "guest"])
def test_argument_only_function_allowed_and_shared(
    mocker: MockerFixture, session: Session, app: Flask, guest: bool
) -> None:
    """A built-in table function that reads only its arguments needs no table
    access, and its result is shared between viewers. SQLite stands in for an
    engine whose built-in names user functions cannot take, so the query is
    built end to end."""
    mocker.patch.dict(
        "superset.sql.parse.ARGUMENT_ONLY_TABLE_FUNCTIONS",
        {"sqlite": frozenset({"JSON_EACH"})},
    )
    datasets = _setup(mocker, session, guest=guest)
    query = _metric_query("MAX((SELECT COUNT(*) FROM json_each('[1, 2]')))")
    sql = _build(app, datasets["people"], query)
    assert "json_each" in sql.lower()
    first, second = _cache_keys_per_viewer(app, datasets["people"], query)
    assert first == second


@pytest.mark.parametrize(
    "expression",
    [
        "MAX((SELECT COUNT(*) FROM TABLE(SPLIT_TO_TABLE('a,b', ','))))",
        "MAX((SELECT COUNT(*) FROM TABLE(STRTOK_SPLIT_TO_TABLE('a b', ' '))))",
        "MAX((SELECT COUNT(*) FROM TABLE(GENERATOR(ROWCOUNT => 3))))",
        "MAX((SELECT COUNT(*) FROM TABLE(FLATTEN(input => PARSE_JSON('[1]')))))",
        "MAX((SELECT COUNT(*) FROM people, LATERAL flatten(input => people.tags)))",
    ],
)
@pytest.mark.parametrize("guest", [False, True], ids=["user", "guest"])
def test_snowflake_argument_only_function_allowed(
    mocker: MockerFixture, app: Flask, guest: bool, expression: str
) -> None:
    """A Snowflake built-in that reads only its arguments needs no table access."""
    from superset import security_manager
    from superset.models.helpers import validate_adhoc_subquery
    from superset.sql.parse import Table

    mocker.patch(
        "superset.models.helpers.is_feature_enabled",
        side_effect=lambda f: f == "ALLOW_ADHOC_SUBQUERY",
    )
    mocker.patch("superset.models.helpers.get_rls_schema", return_value="PUBLIC")
    mocker.patch("superset.models.helpers.apply_rls", return_value=False)
    mocker.patch.object(security_manager, "is_guest_user", return_value=guest)
    mocker.patch.object(security_manager, "can_access_database", return_value=False)
    raise_for_access = mocker.patch.object(security_manager, "raise_for_access")
    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    with app.test_request_context():
        assert (
            validate_adhoc_subquery(
                expression,
                database,
                None,
                "PUBLIC",
                "snowflake",
                authorize_tables=True,
                own_table=Table("people", "PUBLIC"),
            )
            == expression
        )
    raise_for_access.assert_not_called()


@pytest.mark.parametrize("guest", [False, True], ids=["user", "guest"])
def test_function_source_refused_without_database_access(
    mocker: MockerFixture, session: Session, app: Flask, guest: bool
) -> None:
    """A function in FROM reads tables that cannot be listed, so it cannot be
    checked table by table."""
    datasets = _setup(mocker, session, guest=guest, granted=frozenset({"people"}))
    with pytest.raises(
        ACCESS_ERRORS, match=GUEST_FUNCTION_DENIED if guest else FUNCTION_DENIED
    ):
        _build(app, datasets["people"], _metric_query(FUNCTION_SOURCE))


def test_function_source_refused_for_guest_with_database_access(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """Guests are refused, and the chart's SQL is not repeated to them."""
    datasets = _setup(mocker, session, guest=True, database_access=True)
    with pytest.raises(ACCESS_ERRORS, match=GUEST_FUNCTION_DENIED) as excinfo:
        _build(app, datasets["people"], _metric_query(FUNCTION_SOURCE))
    assert "pragma_table_info" not in str(excinfo.value).lower()


def test_function_source_refused_with_database_access(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """What a function reads is not a dataset, so database access is not
    enough."""
    datasets = _setup(mocker, session, database_access=True)
    with pytest.raises(ACCESS_ERRORS, match=FUNCTION_DENIED):
        _build(app, datasets["people"], _metric_query(FUNCTION_SOURCE))


def test_cache_key_scoped_to_viewer_when_subquery_reads_function_source(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    datasets = _setup(mocker, session, database_access=True)
    first, second = _cache_keys_per_viewer(
        app, datasets["people"], _metric_query(FUNCTION_SOURCE)
    )
    assert first != second


@pytest.mark.parametrize(
    "engine, expression",
    [
        (
            "snowflake",
            "MAX((SELECT LISTAGG(QUERY_TEXT) "
            "FROM TABLE(INFORMATION_SCHEMA.QUERY_HISTORY())))",
        ),
        ("snowflake", "MAX((SELECT COUNT(*) FROM TABLE('orders')))"),
        ("snowflake", "MAX((SELECT COUNT(*) FROM TABLE(?)))"),
        ("snowflake", "MAX((SELECT COUNT(*) FROM TABLE(RESULT_SCAN('01b2'))))"),
        ("snowflake", "MAX((SELECT COUNT(*) FROM TABLE(my_udtf(1))))"),
        ("postgresql", "MAX((SELECT COUNT(*) FROM pg_ls_dir('.')))"),
        (
            "postgresql",
            "MAX((SELECT COUNT(*) FROM people, LATERAL pg_ls_dir('.') AS f))",
        ),
        ("mssql", "MAX((SELECT COUNT(*) FROM people CROSS APPLY dbo.fn(people.x) f))"),
        ("snowflake", "MAX((SELECT COUNT(*) FROM people, LATERAL my_udtf(people.x)))"),
        # Snowflake built-ins as written: EXPLODE and quoted names can resolve
        # to a user function
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE(EXPLODE(input => PARSE_JSON('[1]')))))",
        ),
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE("
            "\"explode\"(input => PARSE_JSON('[1]')))))",
        ),
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE("
            "\"FLATTEN\"(input => PARSE_JSON('[1]')))))",
        ),
        (
            "snowflake",
            'MAX((SELECT COUNT(*) FROM people, LATERAL "explode"(input => people.x)))',
        ),
        # Snowflake built-ins passed a sub-query
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE(SPLIT_TO_TABLE("
            "(SELECT col_x FROM sch_b.t LIMIT 1), ','))))",
        ),
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE(STRTOK_SPLIT_TO_TABLE("
            "(SELECT col_x FROM sch_b.t LIMIT 1), ','))))",
        ),
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE(GENERATOR("
            "ROWCOUNT => (SELECT COUNT(*) FROM sch_b.t)))))",
        ),
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE(FLATTEN("
            "input => (SELECT col_x FROM sch_b.t)))))",
        ),
        (
            "snowflake",
            "MAX((SELECT (SELECT COUNT(*) FROM TABLE(SPLIT_TO_TABLE("
            "(SELECT col_x FROM sch_b.t LIMIT 1), ','))) FROM people))",
        ),
    ],
)
@pytest.mark.parametrize("database_access", [False, True], ids=["user", "db-access"])
def test_function_source_refused_per_dialect(
    mocker: MockerFixture,
    app: Flask,
    engine: str,
    expression: str,
    database_access: bool,
) -> None:
    """Table functions in FROM, LATERAL and APPLY across dialects, with or
    without database access."""
    from superset import security_manager
    from superset.models.helpers import validate_adhoc_subquery
    from superset.sql.parse import Table

    mocker.patch(
        "superset.models.helpers.is_feature_enabled",
        side_effect=lambda f: f == "ALLOW_ADHOC_SUBQUERY",
    )
    mocker.patch("superset.models.helpers.get_rls_schema", return_value="public")
    mocker.patch("superset.models.helpers.apply_rls", return_value=False)
    mocker.patch.object(security_manager, "is_guest_user", return_value=False)
    mocker.patch.object(
        security_manager, "can_access_database", return_value=database_access
    )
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
            engine,
            authorize_tables=True,
            own_table=Table("people", "public"),
        )


def test_cache_key_and_check_agree_on_own_table_outside_default_schema(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """An engine that cannot switch schema per query reads an unqualified table
    from the connection's default schema. For a dataset in another schema, the
    access check treats that table as another one, so the cache key must too,
    or a result a permitted viewer cached is served to a refused one."""
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    # No grants: the viewer may read the request's datasource, ``other.people``,
    # but not ``main.people``, which an unqualified ``people`` resolves to.
    datasets = _setup(mocker, session)
    other_people = SqlaTable(
        id=10,
        table_name="people",
        schema="other",
        columns=[TableColumn(column_name="region", type="VARCHAR(10)")],
        database=datasets["people"].database,
    )
    session.add(other_people)
    session.commit()
    mocker.patch.object(
        other_people.database.db_engine_spec, "supports_dynamic_schema", False
    )

    query = _metric_query(OWN)
    with pytest.raises(ACCESS_ERRORS, match=DENIED):
        _build(app, other_people, query)
    first, second = _cache_keys_per_viewer(app, other_people, query)
    assert first != second


def _search_path_database(mocker: MockerFixture) -> Any:
    from superset import security_manager

    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    mocker.patch.object(security_manager, "is_guest_user", return_value=False)
    mocker.patch.object(security_manager, "can_access_database", return_value=True)
    return database


def test_unqualified_table_on_search_path_refused(
    mocker: MockerFixture, app: Flask
) -> None:
    """Without a schema, an unqualified table is read from whichever schema on
    the search path holds it first, so it cannot be matched to a dataset and is
    refused, even with database access."""
    from superset import security_manager
    from superset.models.helpers import authorize_subquery_tables
    from superset.sql.parse import Table
    from superset.utils.rls import SearchPath

    database = _search_path_database(mocker)
    raise_for_access = mocker.patch.object(security_manager, "raise_for_access")
    with app.test_request_context(), pytest.raises(SupersetSecurityException):
        authorize_subquery_tables(
            {Table("table_c")},
            database,
            None,
            SearchPath.deferred(database, None),
            Table("people"),
        )
    raise_for_access.assert_not_called()


def test_search_path_own_and_qualified_tables(
    mocker: MockerFixture, app: Flask
) -> None:
    """The datasource's own unqualified table resolves the same way as the outer
    query and is skipped; a qualified table gets the per-table check."""
    from superset.models.helpers import authorize_subquery_tables
    from superset.sql.parse import Table
    from superset.utils.rls import SearchPath

    database = _search_path_database(mocker)
    is_dataset = mocker.patch(
        "superset.models.helpers._is_accessible_dataset_table", return_value=True
    )
    with app.test_request_context():
        authorize_subquery_tables(
            {Table("people"), Table("table_c", "sch_c")},
            database,
            None,
            SearchPath.deferred(database, None),
            Table("people"),
        )
    is_dataset.assert_called_once_with(database, Table("table_c", "sch_c"), None)


@pytest.mark.parametrize(
    "reference_schema, expected",
    [
        ("PUBLIC", [Table("people", "PUBLIC", "DB")]),
        (None, [Table("people", None, "DB")]),
    ],
    ids=["known", "unknown"],
)
def test_catalog_only_reference_is_not_own_table(
    mocker: MockerFixture, reference_schema: str | None, expected: list[Any]
) -> None:
    """``DB..people`` reads the schema its catalog gives it (Snowflake: PUBLIC),
    not the query's, so it is another table than the datasource's own
    ``DB.ANALYTICS.people``, and one whose schema is unknown is never taken for
    it."""
    from superset.models.helpers import get_other_tables

    database = mocker.MagicMock()
    database.db_engine_spec.get_catalog_reference_schema.return_value = reference_schema
    own = Table("people", "ANALYTICS", "DB")
    assert (
        get_other_tables(
            [Table("people", None, "DB"), Table("people")],
            database,
            "DB",
            "ANALYTICS",
            own,
        )
        == expected
    )


def test_catalog_only_reference_checked_in_its_schema(
    mocker: MockerFixture, app: Flask
) -> None:
    """The dataset looked up for ``DB..table_b`` is the one in PUBLIC."""
    from superset import security_manager
    from superset.models.helpers import authorize_subquery_tables

    database = mocker.MagicMock()
    database.get_default_catalog.return_value = "DB"
    database.db_engine_spec.get_catalog_reference_schema.return_value = "PUBLIC"
    mocker.patch.object(security_manager, "is_guest_user", return_value=False)
    is_dataset = mocker.patch(
        "superset.models.helpers._is_accessible_dataset_table", return_value=True
    )
    with app.test_request_context():
        authorize_subquery_tables(
            {Table("table_b", None, "DB")},
            database,
            "DB",
            "ANALYTICS",
            Table("people", "ANALYTICS", "DB"),
        )
    is_dataset.assert_called_once_with(database, Table("table_b", "PUBLIC", "DB"), "DB")


@pytest.mark.parametrize("granted", [True, False], ids=["granted", "not-granted"])
def test_catalog_only_reference_end_to_end(
    mocker: MockerFixture, app: Flask, granted: bool
) -> None:
    """Custom SQL reading ``DB..table_b`` is checked against the PUBLIC dataset,
    not refused for the schema the reference leaves out."""
    from superset import security_manager
    from superset.models.helpers import validate_adhoc_subquery

    mocker.patch(
        "superset.models.helpers.is_feature_enabled",
        side_effect=lambda f: f == "ALLOW_ADHOC_SUBQUERY",
    )
    mocker.patch("superset.models.helpers.get_rls_schema", return_value="ANALYTICS")
    mocker.patch("superset.models.helpers.apply_rls", return_value=False)
    mocker.patch.object(security_manager, "is_guest_user", return_value=False)
    database = mocker.MagicMock()
    database.get_default_catalog.return_value = "DB"
    database.db_engine_spec.get_catalog_reference_schema.return_value = "PUBLIC"
    is_dataset = mocker.patch(
        "superset.models.helpers._is_accessible_dataset_table", return_value=granted
    )
    expression = "MAX((SELECT MAX(amount) FROM DB..table_b))"
    with app.test_request_context():
        if granted:
            validate_adhoc_subquery(
                expression,
                database,
                "DB",
                "ANALYTICS",
                "snowflake",
                authorize_tables=True,
                own_table=Table("people", "ANALYTICS", "DB"),
            )
        else:
            with pytest.raises(SupersetSecurityException, match=DENIED):
                validate_adhoc_subquery(
                    expression,
                    database,
                    "DB",
                    "ANALYTICS",
                    "snowflake",
                    authorize_tables=True,
                    own_table=Table("people", "ANALYTICS", "DB"),
                )
    is_dataset.assert_called_once_with(database, Table("table_b", "PUBLIC", "DB"), "DB")


UNLISTED = "only from the FROM clause of a sub-query"


@pytest.mark.parametrize("guest", [False, True], ids=["user", "guest"])
def test_reused_alias_does_not_hide_a_table(
    mocker: MockerFixture, session: Session, app: Flask, guest: bool
) -> None:
    """A source that takes another's alias hides it from the scopes RLS and the
    check read, so the other table is refused."""
    datasets = _setup(mocker, session, guest=guest, granted=frozenset({"people"}))
    with pytest.raises(ACCESS_ERRORS, match=UNLISTED):
        _build(
            app,
            datasets["people"],
            _metric_query(
                "MAX((SELECT MAX(col_x) FROM table_c AS q, (SELECT 1 AS one) AS q))"
            ),
        )


@pytest.mark.parametrize(
    "engine, expression, table",
    [
        (
            "postgresql",
            "MAX((SELECT unnest((SELECT array_agg(col_x) FROM sch_b.t)) LIMIT 1))",
            "sch_b.t",
        ),
        (
            "postgresql",
            "MAX((SELECT COUNT(*) FROM people, LATERAL UNNEST("
            "(SELECT ARRAY_AGG(col_x) FROM table_c)) u)) "
            "+ MAX((WITH table_c AS (SELECT 1 AS col_x) SELECT col_x FROM table_c))",
            "main.table_c",
        ),
        ("databricks", "MAX((SELECT explode((SELECT arr FROM sch_b.t))))", "sch_b.t"),
        (
            "bigquery",
            "COUNTIF(1 IN UNNEST((SELECT ARRAY_AGG(x) FROM sch_b.t)))",
            "sch_b.t",
        ),
        (
            "clickhouse",
            "MAX((SELECT 1 FROM people ARRAY JOIN "
            "(SELECT groupArray(col_x) FROM sch_b.t) AS x))",
            "sch_b.t",
        ),
    ],
)
@pytest.mark.parametrize("database_access", [False, True], ids=["user", "db-access"])
def test_function_argument_without_dataset_refused(
    mocker: MockerFixture,
    session: Session,
    app: Flask,
    engine: str,
    expression: str,
    table: str,
    database_access: bool,
) -> None:
    """A scoped sub-query still needs a dataset even with database access."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.helpers import validate_adhoc_subquery

    people: SqlaTable = _setup(mocker, session, database_access=database_access)[
        "people"
    ]
    with (
        app.test_request_context(),
        pytest.raises(SupersetSecurityException, match="only through a dataset") as exc,
    ):
        validate_adhoc_subquery(
            expression,
            people.database,
            None,
            "main",
            engine,
            authorize_tables=True,
            own_table=Table("people", "main"),
        )
    assert exc.value.error.extra == {"tables": [table]}


@pytest.mark.parametrize(
    "engine, expression",
    [
        (
            "sqlite",
            "MAX((WITH c AS (SELECT 1 AS one) SELECT MAX(col_x) FROM table_c AS c, c))",
        ),
        ("duckdb", "MAX((SELECT COUNT(*) FROM (PIVOT sch_b.t ON a USING sum(b))))"),
        ("clickhouse", "countIf(user_id IN sch_b.members)"),
        ("clickhouse", "countIf(user_id IN (sch_b.members))"),
        ("clickhouse", "countIf(user_id IN ((members)))"),
        ("clickhouse", "countIf(user_id GLOBAL NOT IN (members))"),
        ("clickhouse", "countIf(`in`(user_id, sch_b.members))"),
        ("clickhouse", "countIf(notIn(user_id, sch_b.members))"),
        ("clickhouse", "countIf(globalIn(user_id, (members)))"),
        ("clickhouse", "countIf(globalNotIn(user_id, members))"),
        ("clickhouse", "countIf(nullIn(user_id, members))"),
        ("clickhouse", "countIf(notNullIn(user_id, members))"),
        ("clickhouse", "countIf(globalNullIn(user_id, members))"),
        ("clickhouse", "countIf(globalNotNullIn(user_id, members))"),
        ("clickhouse", "countIf(NOTIN(user_id, members))"),
        ("clickhouse", "countIf(notIn(user_id, sch_b.members AS m))"),
        ("clickhouse", "countIf(user_id IN remote('h', 'sch_b', 'members'))"),
        ("clickhouse", "countIf(user_id IN (cluster('c', sch_b.members)))"),
        ("clickhouse", "countIf(user_id IN merge('sch_b', '^mem'))"),
        ("clickhouse", "countIf(user_id IN numbers(10))"),
        ("clickhouse", "countIf(name IN file('p.csv', 'CSV', 'a String'))"),
        ("clickhouse", "countIf(name IN url('http://h/p', 'CSV', 'a String'))"),
        ("clickhouse", "countIf(notIn(user_id, mysql('h', 'db', 't', 'u', 'p')))"),
        ("clickhouse", "countIf(globalIn(user_id, (REMOTE('h', sch_b.members))))"),
        ("clickhouse", "max(hasColumnInTable('sch_b', 'members', 'c'))"),
        (
            "clickhouse",
            "MAX((SELECT count() FROM people WHERE user_id IN "
            "remote('h', 'sch_b', 'members')))",
        ),
        ("clickhouse", "countIf(globalIn(user_id, (members) AS m))"),
        ("clickhouse", "max(joinGet(sch_b.members, 'v', user_id))"),
        ("clickhouse", "max(joinGetOrNull('sch_b.members', 'v', user_id))"),
        (
            "clickhouse",
            "MAX((SELECT count() FROM people WHERE user_id IN (sch_b.members)))",
        ),
        (
            "clickhouse",
            "MAX((SELECT count() FROM people WHERE notIn(user_id, sch_b.members)))",
        ),
        (
            "clickhouse",
            "MAX((SELECT count() FROM people WHERE user_id IN "
            "(SELECT id FROM people WHERE globalNotIn(id, members))))",
        ),
        (
            "clickhouse",
            "MAX((SELECT count() FROM people ARRAY JOIN tags "
            "WHERE user_id IN (sch_b.members)))",
        ),
        (
            "clickhouse",
            "MAX((SELECT count() FROM people ARRAY JOIN tags, scores "
            "WHERE user_id IN sch_b.members))",
        ),
        (
            "snowflake",
            "MAX((SELECT COUNT(*) FROM TABLE(SPLIT_TO_TABLE("
            "(SELECT s FROM people), ','))))",
        ),
    ],
)
@pytest.mark.parametrize("database_access", [False, True], ids=["user", "db-access"])
def test_unlisted_table_refused(
    mocker: MockerFixture,
    app: Flask,
    engine: str,
    expression: str,
    database_access: bool,
) -> None:
    """A table named where no scope lists it, which RLS cannot reach either."""
    from superset import security_manager
    from superset.models.helpers import validate_adhoc_subquery

    mocker.patch(
        "superset.models.helpers.is_feature_enabled",
        side_effect=lambda f: f == "ALLOW_ADHOC_SUBQUERY",
    )
    mocker.patch("superset.models.helpers.get_rls_schema", return_value="public")
    mocker.patch("superset.models.helpers.apply_rls", return_value=False)
    mocker.patch.object(security_manager, "is_guest_user", return_value=False)
    mocker.patch.object(
        security_manager, "can_access_database", return_value=database_access
    )
    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    with (
        app.test_request_context(),
        pytest.raises(SupersetSecurityException, match=UNLISTED + "|can read only"),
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
        "countIf(user_id IN sch_b.members)",
        "countIf(user_id IN (sch_b.members))",
        "countIf(user_id IN ((members)))",
        "countIf(`in`(user_id, members))",
        "countIf(notIn(user_id, sch_b.members))",
        "countIf(globalNotNullIn(user_id, (members)))",
        "countIf(NotIn(user_id, members))",
        "countIf(notIn(user_id, (members AS m)))",
        "countIf(user_id IN remote('h', 'sch_b', 'members'))",
        "countIf(user_id IN (numbers(10)))",
        "countIf(notIn(name, file('p.csv', 'CSV', 'a String')))",
        "max(hasColumnInTable('sch_b', 'members', 'c'))",
        "max(joinGet(sch_b.members, 'v', user_id))",
    ],
)
def test_clickhouse_in_table_is_a_subquery(
    mocker: MockerFixture, app: Flask, expression: str
) -> None:
    """ClickHouse ``x IN t`` reads ``t``, in parentheses or not, so it counts as
    a sub-query."""
    from superset.models.helpers import validate_adhoc_subquery

    mocker.patch("superset.models.helpers.is_feature_enabled", return_value=False)
    with (
        app.test_request_context(),
        pytest.raises(SupersetSecurityException, match="cannot contain sub-queries"),
    ):
        validate_adhoc_subquery(
            expression,
            mocker.MagicMock(),
            None,
            "default",
            "clickhouse",
        )


@pytest.mark.parametrize(
    "expression",
    [
        "countIf(user_id IN (1, 2))",
        "countIf(user_id IN (1))",
        "countIf(name IN ('a'))",
        "countIf(name IN ('a', 'b'))",
        "countIf(notIn(user_id, (1, 2)))",
        "countIf(globalIn(name, ['a', 'b']))",
        "countIf(has(tags, name))",
        "countIf(user_id IN tuple(1, 2))",
        "countIf(day IN (toDate('2020-01-01')))",
        "countIf(notIn(name, (lower(city), 'a')))",
    ],
)
def test_clickhouse_in_value_list_is_not_a_subquery(
    mocker: MockerFixture, app: Flask, expression: str
) -> None:
    """A list of values after ``IN`` reads no table, so it is left as it is even
    where sub-queries are turned off."""
    from superset.models.helpers import validate_adhoc_subquery

    mocker.patch("superset.models.helpers.is_feature_enabled", return_value=False)
    with app.test_request_context():
        assert (
            validate_adhoc_subquery(
                expression,
                mocker.MagicMock(),
                None,
                "default",
                "clickhouse",
            )
            == expression
        )


@pytest.mark.parametrize(
    "engine, expression",
    [
        (
            "postgresql",
            "MAX((SELECT COUNT(*) FROM people CROSS JOIN LATERAL explode(people.x)))",
        ),
        ("postgresql", "MAX((SELECT COUNT(*) FROM people, LATERAL posexplode(1)))"),
        (
            "mssql",
            "MAX((SELECT COUNT(*) FROM people CROSS APPLY explode(people.x) f))",
        ),
        ("databricks", "MAX((SELECT COUNT(*) FROM people, LATERAL explode(people.x)))"),
    ],
)
def test_explode_outside_lateral_view_refused(
    mocker: MockerFixture, app: Flask, engine: str, expression: str
) -> None:
    """Only Hive-style ``LATERAL VIEW EXPLODE`` is the built-in."""
    from superset import security_manager
    from superset.models.helpers import validate_adhoc_subquery

    mocker.patch(
        "superset.models.helpers.is_feature_enabled",
        side_effect=lambda f: f == "ALLOW_ADHOC_SUBQUERY",
    )
    mocker.patch("superset.models.helpers.get_rls_schema", return_value="public")
    mocker.patch("superset.models.helpers.apply_rls", return_value=False)
    mocker.patch.object(security_manager, "is_guest_user", return_value=False)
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
            engine,
            authorize_tables=True,
            own_table=Table("people", "public"),
        )


@pytest.mark.parametrize(
    "expression",
    [
        "MAX((SELECT count() FROM people ARRAY JOIN tags))",
        "MAX((SELECT count() FROM people ARRAY JOIN people.tags))",
        "MAX((SELECT count() FROM people LEFT ARRAY JOIN tags))",
        "MAX((SELECT count() FROM people ARRAY JOIN tags, scores))",
        "MAX((SELECT count() FROM people ARRAY JOIN tags AS tag))",
    ],
)
@pytest.mark.parametrize("guest", [False, True], ids=["user", "guest"])
def test_clickhouse_array_join_on_own_table_allowed(
    mocker: MockerFixture, app: Flask, expression: str, guest: bool
) -> None:
    """``ARRAY JOIN`` unfolds array columns of the table it follows, so a
    sub-query on the dataset's own table that uses it reads no other table."""
    from superset import security_manager
    from superset.models.helpers import validate_adhoc_subquery

    mocker.patch(
        "superset.models.helpers.is_feature_enabled",
        side_effect=lambda f: f == "ALLOW_ADHOC_SUBQUERY",
    )
    mocker.patch("superset.models.helpers.get_rls_schema", return_value="public")
    mocker.patch("superset.models.helpers.apply_rls", return_value=False)
    mocker.patch.object(security_manager, "is_guest_user", return_value=guest)
    database: MagicMock = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    with app.test_request_context():
        validate_adhoc_subquery(
            expression,
            database,
            None,
            "public",
            "clickhouse",
            authorize_tables=True,
            own_table=Table("people", "public"),
        )


def test_clickhouse_array_join_refusal_names_the_table_not_the_array(
    mocker: MockerFixture, app: Flask
) -> None:
    """A table named after ``IN`` beside an ``ARRAY JOIN`` is what gets refused;
    the array column is not mistaken for it."""
    from superset import security_manager
    from superset.models.helpers import validate_adhoc_subquery

    mocker.patch(
        "superset.models.helpers.is_feature_enabled",
        side_effect=lambda f: f == "ALLOW_ADHOC_SUBQUERY",
    )
    mocker.patch("superset.models.helpers.get_rls_schema", return_value="public")
    mocker.patch("superset.models.helpers.apply_rls", return_value=False)
    mocker.patch.object(security_manager, "is_guest_user", return_value=False)
    database: MagicMock = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    with (
        app.test_request_context(),
        pytest.raises(SupersetSecurityException, match=UNLISTED) as excinfo,
    ):
        validate_adhoc_subquery(
            "MAX((SELECT count() FROM people ARRAY JOIN tags "
            "WHERE user_id IN (sch_b.members)))",
            database,
            None,
            "public",
            "clickhouse",
            authorize_tables=True,
            own_table=Table("people", "public"),
        )
    message: str = str(excinfo.value)
    assert "sch_b.members" in message
    assert "tags" not in message


@pytest.mark.parametrize("engine", ["hive", "spark", "databricks"])
def test_lateral_view_explode_allowed(
    mocker: MockerFixture, app: Flask, engine: str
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
    expression = (
        "MAX((SELECT COUNT(*) FROM people LATERAL VIEW EXPLODE(people.tags) e AS tag))"
    )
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


def _add_dataset(session: Session, database: Any, **kwargs: Any) -> Any:
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    dataset = SqlaTable(
        columns=[TableColumn(column_name="amount", type="INTEGER")],
        database=database,
        **kwargs,
    )
    session.add(dataset)
    session.commit()
    return dataset


def _grant(mocker: MockerFixture, *datasets: Any) -> None:
    from superset import security_manager

    perms = {dataset.perm for dataset in datasets}
    mocker.patch.object(
        security_manager,
        "can_access",
        side_effect=lambda perm, view: perm == "datasource_access" and view in perms,
    )


def test_dataset_without_schema_matches_default_schema(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """A dataset stored without a schema is the default schema's table, as for
    RLS."""
    datasets = _setup(mocker, session)
    ledger = _add_dataset(
        session, datasets["people"].database, id=20, table_name="ledger"
    )
    mocker.patch.object(
        datasets["people"].database, "get_default_schema", return_value="main"
    )
    _grant(mocker, datasets["people"], ledger)
    _build(
        app, datasets["people"], _metric_query("MAX((SELECT MAX(amount) FROM ledger))")
    )


def test_dataset_matched_case_insensitively_where_engine_folds(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    datasets = _setup(mocker, session, granted=frozenset({"people", "table_b"}))
    _build(
        app, datasets["people"], _metric_query("MAX((SELECT MAX(amount) FROM TABLE_B))")
    )


def test_duplicate_datasets_one_granted_allowed(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """Any dataset of the table that the user can access grants the read."""
    datasets = _setup(mocker, session)
    duplicate = _add_dataset(
        session,
        datasets["people"].database,
        id=21,
        table_name="Table_B",
        schema="main",
    )
    _grant(mocker, datasets["people"], duplicate)
    _build(app, datasets["people"], _metric_query(TABLE_B))


def test_schema_access_allows_dataset_table(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """``schema_access`` covers the datasets in the schema, as for the datasets
    themselves."""
    from superset import security_manager

    datasets = _setup(mocker, session)
    schema_perms = {datasets["table_b"].schema_perm}
    people_perm = datasets["people"].perm
    mocker.patch.object(
        security_manager,
        "can_access",
        side_effect=lambda perm, view: (
            (perm == "datasource_access" and view == people_perm)
            or (perm == "schema_access" and view in schema_perms)
        ),
    )
    mocker.patch.object(
        security_manager,
        "can_access_schema",
        side_effect=lambda ds: ds.schema_perm in schema_perms,
    )
    _build(app, datasets["people"], _metric_query(TABLE_B))


def test_refusal_says_a_dataset_is_needed(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """A user with database access is told what is missing, not to get more
    database access."""
    datasets = _setup(mocker, session, database_access=True)
    with pytest.raises(ACCESS_ERRORS, match="through a dataset you can access") as exc:
        _build(app, datasets["people"], _metric_query(TABLE_C))
    assert "all_database_access" not in str(exc.value)


def _validate_snowflake(
    mocker: MockerFixture, app: Flask, database: Any, sql: str
) -> str:
    """Check a Snowflake custom SQL expression against the stored datasets."""
    from superset.models.helpers import validate_adhoc_subquery
    from superset.sql.parse import Table

    mocker.patch("superset.models.helpers.get_rls_schema", return_value="main")
    mocker.patch("superset.models.helpers.apply_rls", return_value=False)
    with app.test_request_context():
        return validate_adhoc_subquery(
            sql,
            database,
            None,
            "main",
            "snowflake",
            authorize_tables=True,
            own_table=Table("people", "main"),
        )


@pytest.mark.parametrize(
    "expression",
    [
        "MAX((SELECT MAX(amount) FROM IDENTIFIER('table' || '_b')))",
        "MAX((SELECT MAX(amount) FROM main.IDENTIFIER('table' || '_b')))",
        "MAX((SELECT MAX(amount) FROM IDENTIFIER(CONCAT('table', '_b'))))",
        "MAX((SELECT MAX(amount) FROM IDENTIFIER($tb)))",
        "MAX((SELECT MAX(amount) FROM IDENTIFIER(:tb)))",
        "MAX((SELECT MAX(amount) FROM IDENTIFIER((SELECT 'table_b'))))",
        "MAX((SELECT MAX(amount) FROM IDENTIFIER('main.table_b')))",
    ],
)
@pytest.mark.parametrize("database_access", [False, True], ids=["user", "db-access"])
def test_computed_snowflake_identifier_refused(
    mocker: MockerFixture,
    session: Session,
    app: Flask,
    expression: str,
    database_access: bool,
) -> None:
    """``IDENTIFIER()`` reads the table its argument evaluates to when the query
    runs, so a dataset matching the argument's first literal (``pay``) does not
    grant it. Only a single plain name is read as a table."""
    datasets = _setup(mocker, session, database_access=database_access)
    pay = _add_dataset(
        session, datasets["people"].database, id=22, table_name="pay", schema="main"
    )
    _grant(mocker, datasets["people"], pay)
    with pytest.raises(SupersetSecurityException, match=FUNCTION_DENIED):
        _validate_snowflake(mocker, app, datasets["people"].database, expression)


def test_snowflake_identifier_naming_granted_dataset_allowed(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    expression = "MAX((SELECT MAX(amount) FROM IDENTIFIER('table_b')))"
    datasets = _setup(mocker, session, granted=frozenset({"people", "table_b"}))
    assert (
        _validate_snowflake(mocker, app, datasets["people"].database, expression)
        == expression
    )


@pytest.mark.parametrize(
    "expression",
    [
        "MAX((SELECT MAX(amount) FROM IDENTIFIER('sch_a').table_b))",
        "MAX((SELECT MAX(amount) FROM IDENTIFIER($s).table_b))",
        "MAX((SELECT MAX(amount) FROM IDENTIFIER('cat').main.table_b))",
        "MAX((SELECT COUNT(*) FROM IDENTIFIER('sch_a').people))",
    ],
)
def test_computed_snowflake_schema_refused(
    mocker: MockerFixture, session: Session, app: Flask, expression: str
) -> None:
    """A schema or catalog written as ``IDENTIFIER()`` is not the granted
    ``main.table_b`` or the chart's own ``main.people``."""
    datasets = _setup(mocker, session, granted=frozenset({"people", "table_b"}))
    with pytest.raises(SupersetSecurityException, match=FUNCTION_DENIED):
        _validate_snowflake(mocker, app, datasets["people"].database, expression)


def test_snowflake_identifier_naming_ungranted_dataset_refused(
    mocker: MockerFixture, session: Session, app: Flask
) -> None:
    """Also where a CTE in the expression has the table's name."""
    datasets = _setup(mocker, session, granted=frozenset({"people"}))
    with pytest.raises(SupersetSecurityException, match=DENIED):
        _validate_snowflake(
            mocker,
            app,
            datasets["people"].database,
            "MAX((WITH table_b AS (SELECT 1 AS amount) "
            "SELECT MAX(amount) FROM IDENTIFIER('table_b')))",
        )

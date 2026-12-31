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

import hashlib
import logging
from collections.abc import Iterable
from typing import Any, TYPE_CHECKING

from sqlalchemy import and_, or_

from superset import db, security_manager
from superset.sql.parse import Table
from superset.utils import json
from superset.utils.core import get_user_id

if TYPE_CHECKING:
    from superset.models.core import Database
    from superset.sql.parse import BaseSQLStatement

logger = logging.getLogger(__name__)


def _get_cache_identity() -> str:
    """
    Build a stable per-session identity to key the parse-failure sentinel on.

    Logged-in users have a stable numeric id from ``get_user_id()``. Guest
    users (embedded) don't -- ``get_user_id()`` always returns ``None`` for
    them -- so different guest tokens with different RLS scopes would
    otherwise all collapse onto the same "user-None" sentinel and share cache
    entries. Key those on a hash of the guest token's own RLS rules instead,
    so distinct guest scopes stay isolated from one another.
    """
    if guest_user := security_manager.get_current_guest_user_if_guest():
        rls_rules = guest_user.guest_token.get("rls_rules", [])
        digest = hashlib.sha256(
            json.dumps(rls_rules, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return f"guest-{digest}"
    return str(get_user_id())


def apply_rls(
    database: Database,
    catalog: str | None,
    schema: str,
    parsed_statement: BaseSQLStatement[Any],
    exclude_dataset_id: int | None = None,
) -> bool:
    """
    Modify statement inplace to ensure RLS rules are applied.

    :param exclude_dataset_id: When applying RLS to a virtual dataset's inner SQL,
        pass the virtual dataset's id here so its own RLS isn't injected again
        on top of the outer-WHERE application (avoids double-apply when the
        virtual dataset's table_name collides with a table in its own SQL — for
        example, after converting a physical dataset with RLS to virtual).
    :returns: True if any RLS predicates were actually applied, False otherwise.
    """
    # There are two ways to insert RLS: either replacing the table with a subquery
    # that has the RLS, or appending the RLS to the ``WHERE`` clause. The former is
    # safer, but not supported in all databases.
    method = database.db_engine_spec.get_rls_method()

    # collect all RLS predicates for all tables in the query
    default_catalog = database.get_default_catalog()
    predicates: dict[Table, list[Any]] = {}
    for table, rls_tables in get_rls_tables(
        database, catalog, schema, parsed_statement.tables
    ).items():
        predicates[table] = [
            parsed_statement.parse_predicate(predicate)
            for rls_table in rls_tables
            for predicate in get_predicates_for_table(
                rls_table,
                database,
                default_catalog,
                exclude_dataset_id=exclude_dataset_id,
            )
            if predicate
        ]

    has_predicates = any(predicates.values())
    parsed_statement.apply_rls(catalog, schema, predicates, method)
    return has_predicates


def _datasets_in_other_schemas(database: Database, table: Table) -> list[str]:
    """
    The schemas, other than the table's own, with a dataset of the table's name.
    """
    from superset.connectors.sqla.models import SqlaTable

    rows = (
        db.session.query(SqlaTable.schema)
        .filter(
            SqlaTable.database_id == database.id,
            SqlaTable.table_name == table.table,
            SqlaTable.schema.isnot(None),
            SqlaTable.schema != table.schema,
        )
        .distinct()
        .all()
    )
    return sorted({row[0] for row in rows if row[0]})


def get_rls_tables(
    database: Database,
    catalog: str | None,
    schema: str,
    tables: Iterable[Table],
) -> dict[Table, list[Table]]:
    """
    Map each table of a statement to the tables whose RLS rules it gets.

    The keys are the statement's tables qualified with the query's catalog and
    schema, which is how ``apply_rls`` keys their predicates. A table gets the
    rules of the dataset registered under that same name, with one exception. A
    connection that reads unqualified tables through a search path with several
    schemas (the Postgres ``search_path``) reads the first table of the name it
    finds, which need not be in the default schema: with ``other, public``, a
    ``sales`` that only exists in ``public`` is read from there while the default
    schema is ``other``. Such a table gets the rules of the dataset in the schema
    the connection reads it from.

    Asking the connection is a round trip to the database, so it is only done
    for an unqualified table that has a dataset of its name in another schema,
    and only when the query runs with the connection's own search path (a
    per-query schema narrows the path to that schema). When the lookup fails,
    the table gets the rules of every dataset of its name, whichever its
    schema.
    """
    rls_tables: dict[Table, list[Table]] = {}
    other_schemas: dict[Table, list[str]] = {}
    for table in tables:
        qualified = table.qualify(catalog=catalog, schema=schema)
        rls_tables[qualified] = [qualified]
        if (
            not table.schema
            and not table.catalog
            and database.db_engine_spec.supports_dynamic_schema
            and (schemas := _datasets_in_other_schemas(database, qualified))
        ):
            other_schemas[qualified] = schemas

    if not other_schemas or schema != database.get_default_schema(catalog):
        return rls_tables

    try:
        found = database.db_engine_spec.get_unqualified_table_schemas(
            database,
            catalog,
            sorted({table.table for table in other_schemas}),
        )
    except Exception:  # pylint: disable=broad-except
        logger.warning(
            "Unable to look up the schemas of unqualified tables", exc_info=True
        )
        for table, schemas in other_schemas.items():
            rls_tables[table] = [table] + [
                Table(table.table, other, table.catalog) for other in schemas
            ]
        return rls_tables

    for table in other_schemas:
        if found_schemas := found.get(table.table):
            rls_tables[table] = [
                Table(table.table, found_schema, table.catalog)
                for found_schema in found_schemas
            ]
    return rls_tables


def get_predicates_for_table(
    table: Table,
    database: Database,
    default_catalog: str | None,
    exclude_dataset_id: int | None = None,
) -> list[str]:
    """
    Get the RLS predicates for a table.

    This is used to inject RLS rules into SQL statements run in SQL Lab. Note that the
    table must be fully qualified, with catalog (null if the DB doesn't support) and
    schema.
    """
    from superset.connectors.sqla.models import SqlaTable

    # if the dataset in the RLS has null catalog, match it when using the default
    # catalog
    catalog_predicate = SqlaTable.catalog == table.catalog
    if table.catalog and table.catalog == default_catalog:
        catalog_predicate = or_(
            catalog_predicate,
            SqlaTable.catalog.is_(None),
        )

    filters = [
        SqlaTable.database_id == database.id,
        catalog_predicate,
        SqlaTable.table_name == table.table,
    ]
    # When applying RLS to a virtual dataset's inner SQL, skip a match against
    # the dataset itself — its RLS is already applied on the outer WHERE via
    # get_sqla_row_level_filters(). Without this, a virtual dataset whose
    # table_name happens to equal a table in its own SQL (e.g. after a
    # physical→virtual conversion) double-applies its own predicates.
    if exclude_dataset_id is not None:
        filters.append(SqlaTable.id != exclude_dataset_id)

    dataset = (
        db.session.query(SqlaTable)
        .filter(and_(*filters, SqlaTable.schema == table.schema))
        .one_or_none()
    )
    if not dataset and table.schema:
        # A dataset stored without a schema is scoped to the database's default
        # schema, so a query resolving to that same schema must still pick up its
        # predicates. This mirrors the null-catalog fallback above.
        #
        # This is a second query rather than an ``OR`` on the first so that an exact
        # schema match always wins and neither query can match more than one dataset.
        # Resolving the default schema probes the analytic database, so it is deferred
        # until a null-schema dataset is known to exist.
        null_schema_dataset = (
            db.session.query(SqlaTable)
            .filter(and_(*filters, SqlaTable.schema.is_(None)))
            .one_or_none()
        )
        if null_schema_dataset and table.schema == database.get_default_schema(
            table.catalog
        ):
            dataset = null_schema_dataset

    if not dataset:
        return []

    # Exclude global (unscoped) guest RLS to prevent double application in
    # virtual datasets. Global guest rules will be applied to the outer query
    # via get_sqla_row_level_filters() on the virtual dataset itself.
    # Dataset-scoped guest rules are still included here because they target
    # this specific physical dataset and won't match on the outer query.
    # Note: this path is also used by SQL Lab (sql_lab.py, executor.py) via
    # apply_rls(). Guest users with the default Public role cannot access SQL Lab
    # (PUBLIC_EXCLUDED_VIEW_MENUS in security/manager.py). If the guest role is
    # extended to include SQL Lab access, global guest RLS predicates for
    # underlying tables would be skipped here.
    return [
        str(
            predicate.compile(
                dialect=database.get_dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )
        for predicate in dataset.get_sqla_row_level_filters(
            include_global_guest_rls=False
        )
    ]


def collect_rls_predicates_for_sql(
    sql: str,
    database: Database,
    catalog: str | None,
    schema: str,
    exclude_dataset_id: int | None = None,
) -> list[str]:
    """
    Collect all RLS predicates that would be applied to tables in the given SQL.

    This is used for cache key generation for virtual datasets to ensure that
    different users with different RLS rules get different cache keys.

    :param sql: The SQL query to analyze
    :param database: The database the query runs against
    :param catalog: The default catalog for the query
    :param schema: The default schema for the query
    :param exclude_dataset_id: Mirror of the same parameter on apply_rls — pass
        the virtual dataset's id so its self-match is excluded from the cache key
        (kept consistent with what's actually applied at query time).
    :return: List of RLS predicate strings that would be applied
    """
    from superset.sql.parse import SQLScript

    try:
        parsed_script = SQLScript(sql, engine=database.db_engine_spec.engine)
        tables = {
            rls_table
            for rls_tables in get_rls_tables(
                database,
                catalog,
                schema,
                [
                    table
                    for statement in parsed_script.statements
                    for table in statement.tables
                ],
            ).values()
            for rls_table in rls_tables
        }
        default_catalog = database.get_default_catalog()
        return sorted(
            {
                predicate
                for table in tables
                for predicate in get_predicates_for_table(
                    table,
                    database,
                    default_catalog,
                    exclude_dataset_id=exclude_dataset_id,
                )
            }
        )
    except Exception:
        # If we can't parse the SQL, we can't tell which (if any) RLS
        # predicates would apply, so we can't contribute a meaningful cache
        # key component. Returning an empty list here would make every
        # user's failure collapse onto the same (missing) contribution,
        # which is unsafe when different users have different RLS scopes on
        # the underlying tables. Fall back to a per-user marker instead, so
        # the cache key still varies by user even though we don't know the
        # actual predicates.
        return [f"rls-predicate-parse-failed-for-user-{_get_cache_identity()}"]

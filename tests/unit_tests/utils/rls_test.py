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
Traces the exact scope of the fallback in
``superset.utils.rls.collect_rls_predicates_for_sql``: a SQL-parse failure
there makes that function return a per-user marker instead of the real
predicates, but this module is wired in as a *cache-key* input only
(``SqlaTable.get_extra_cache_keys``), not as part of the code path that
actually attaches RLS predicates to a query's WHERE clause
(``BaseDatasource.get_sqla_row_level_filters``, consumed directly by
``get_sqla_query``). These tests pin down that separation: a parse failure
in the cache-key helper only ever affects the cache key contribution (kept
distinct per user via the marker), and never "RLS predicates stop being
applied to the query".
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from flask import Flask
from sqlalchemy.sql.elements import TextClause

from superset.connectors.sqla.models import BaseDatasource
from superset.sql.parse import SQLStatement, Table
from superset.utils.rls import (
    apply_rls,
    collect_rls_predicates_for_sql,
    get_rls_tables,
)


@pytest.fixture
def mock_database() -> MagicMock:
    database = MagicMock()
    database.db_engine_spec.engine = "sqlite"
    database.get_default_catalog.return_value = None
    return database


def test_collect_rls_predicates_for_sql_returns_per_user_sentinel_on_parse_failure(
    mock_database: MagicMock,
) -> None:
    """
    A SQL-parse exception inside ``collect_rls_predicates_for_sql`` is
    swallowed, and the function returns a marker derived from the current
    user's id instead of propagating the exception or silently returning an
    empty list.
    """
    with (
        patch(
            "superset.sql.parse.SQLScript",
            side_effect=ValueError("cannot parse"),
        ),
        patch("superset.utils.rls.get_user_id", return_value=42),
    ):
        result = collect_rls_predicates_for_sql(
            "SELECT * FROM some_table",
            mock_database,
            catalog=None,
            schema="public",
        )

    assert result == ["rls-predicate-parse-failed-for-user-42"]


def test_parse_failure_produces_different_cache_contributions_for_different_users(
    mock_database: MagicMock,
) -> None:
    """
    Two virtual datasets whose underlying RLS predicates differ (one has a
    predicate, the other has none) would normally contribute different
    strings to the cache key. If SQL parsing fails before predicates are
    even collected, the actual predicate difference never gets a chance to
    be collected -- but each user still contributes a marker scoped to their
    own id, so the two calls don't collapse onto the same cache key
    contribution.
    """
    with (
        patch(
            "superset.sql.parse.SQLScript",
            side_effect=ValueError("cannot parse"),
        ),
        patch(
            "superset.utils.rls.get_predicates_for_table",
            side_effect=[["tenant_id = 1"], []],
        ) as mock_get_predicates,
        patch(
            "superset.utils.rls.get_user_id",
            side_effect=[1, 2],
        ),
    ):
        result_user_one = collect_rls_predicates_for_sql(
            "SELECT * FROM some_table",
            mock_database,
            catalog=None,
            schema="public",
        )
        result_user_two = collect_rls_predicates_for_sql(
            "SELECT * FROM some_table",
            mock_database,
            catalog=None,
            schema="public",
        )

    # get_predicates_for_table was never reached: the parse exception fires
    # first, so the per-user predicate difference never had a chance to be
    # collected in the first place.
    mock_get_predicates.assert_not_called()
    assert result_user_one != result_user_two
    assert result_user_one == ["rls-predicate-parse-failed-for-user-1"]
    assert result_user_two == ["rls-predicate-parse-failed-for-user-2"]


def test_parse_failure_sentinel_distinguishes_guest_tokens_by_rls_scope(
    mock_database: MagicMock,
) -> None:
    """
    ``get_user_id()`` always returns ``None`` for guest users, so keying the
    parse-failure sentinel on it alone would collapse every guest token onto
    the same cache contribution regardless of the RLS rules baked into each
    token. Guest sessions must instead be distinguished by (a hash of) their
    own token's ``rls_rules``, so two guests with different row-level scopes
    never share a cache entry, while two guests with the *same* scope do.
    """

    def _guest_user(rls_rules: list[dict[str, str]]) -> MagicMock:
        guest_user = MagicMock()
        guest_user.guest_token = {"rls_rules": rls_rules}
        return guest_user

    scope_a = [{"dataset": "1", "clause": "tenant_id = 1"}]
    scope_b = [{"dataset": "1", "clause": "tenant_id = 2"}]

    with (
        patch(
            "superset.sql.parse.SQLScript",
            side_effect=ValueError("cannot parse"),
        ),
        patch(
            "superset.utils.rls.security_manager.get_current_guest_user_if_guest",
            side_effect=[
                _guest_user(scope_a),
                _guest_user(scope_b),
                _guest_user(scope_a),
            ],
        ),
    ):
        result_guest_scope_a = collect_rls_predicates_for_sql(
            "SELECT * FROM some_table",
            mock_database,
            catalog=None,
            schema="public",
        )
        result_guest_scope_b = collect_rls_predicates_for_sql(
            "SELECT * FROM some_table",
            mock_database,
            catalog=None,
            schema="public",
        )
        result_guest_scope_a_again = collect_rls_predicates_for_sql(
            "SELECT * FROM some_table",
            mock_database,
            catalog=None,
            schema="public",
        )

    assert result_guest_scope_a[0].startswith(
        "rls-predicate-parse-failed-for-user-guest-"
    )
    assert result_guest_scope_a != result_guest_scope_b
    assert result_guest_scope_a == result_guest_scope_a_again


def test_real_rls_enforcement_does_not_go_through_the_cache_key_helper(
    app: Flask,
) -> None:
    """
    ``get_sqla_row_level_filters`` -- the method ``get_sqla_query`` actually
    calls to build a query's WHERE clause -- reaches the RLS rules directly
    via ``security_manager.get_rls_filters`` and never touches
    ``collect_rls_predicates_for_sql``. So even in a request where SQL
    parsing inside the cache-key helper fails, the predicate is still
    attached to the real, executed query: the failure mode is confined to
    the cache key, not the query itself.
    """
    datasource = MagicMock(spec=BaseDatasource)
    datasource.get_template_processor.return_value = MagicMock()
    datasource.get_template_processor.return_value.process_template = lambda x: x
    datasource.text = lambda x: TextClause(x)

    configured_filter = MagicMock()
    configured_filter.clause = "tenant_id = 1"
    configured_filter.group_key = None

    with (
        patch(
            "superset.connectors.sqla.models.security_manager.get_rls_filters",
            return_value=[configured_filter],
        ),
        patch(
            "superset.connectors.sqla.models.is_feature_enabled",
            return_value=False,
        ),
        patch(
            "superset.utils.rls.collect_rls_predicates_for_sql",
            side_effect=AssertionError(
                "get_sqla_row_level_filters must not call the cache-key helper"
            ),
        ),
    ):
        filters = BaseDatasource.get_sqla_row_level_filters(datasource)

    assert len(filters) == 1
    assert "tenant_id" in str(filters[0])


# ---------------------------------------------------------------------------
# Unqualified tables read through a search path with several schemas
# ---------------------------------------------------------------------------


@pytest.fixture
def search_path_database() -> MagicMock:
    """A connection whose default schema is ``other`` (``other, public``)."""
    database = MagicMock()
    database.id = 1
    database.db_engine_spec.engine = "postgresql"
    database.db_engine_spec.supports_dynamic_schema = True
    database.db_engine_spec.get_unqualified_table_schemas.return_value = {
        "sales": ["public"]
    }
    database.get_default_catalog.return_value = None
    database.get_default_schema.return_value = "other"
    return database


def test_get_rls_tables_without_a_dataset_in_another_schema(
    search_path_database: MagicMock,
) -> None:
    """The connection is not asked when no other schema has such a dataset."""
    with patch(
        "superset.utils.rls._datasets_in_other_schemas", return_value=[]
    ) as other_schemas:
        result = get_rls_tables(search_path_database, None, "other", [Table("sales")])

    assert result == {Table("sales", "other"): [Table("sales", "other")]}
    other_schemas.assert_called_once_with(search_path_database, Table("sales", "other"))
    spec = search_path_database.db_engine_spec
    spec.get_unqualified_table_schemas.assert_not_called()
    search_path_database.get_default_schema.assert_not_called()


def test_get_rls_tables_uses_the_schema_the_connection_reads_from(
    search_path_database: MagicMock,
) -> None:
    """An unqualified table found in another schema gets that schema's rules."""
    with patch(
        "superset.utils.rls._datasets_in_other_schemas", return_value=["public"]
    ):
        result = get_rls_tables(
            search_path_database,
            None,
            "other",
            [Table("sales"), Table("orders", "other")],
        )

    assert result == {
        Table("sales", "other"): [Table("sales", "public")],
        Table("orders", "other"): [Table("orders", "other")],
    }
    spec = search_path_database.db_engine_spec
    spec.get_unqualified_table_schemas.assert_called_once_with(
        search_path_database, None, ["sales"]
    )


def test_get_rls_tables_keeps_the_default_schema_when_it_holds_the_table(
    search_path_database: MagicMock,
) -> None:
    spec = search_path_database.db_engine_spec
    spec.get_unqualified_table_schemas.return_value = {"sales": ["other"]}

    with patch(
        "superset.utils.rls._datasets_in_other_schemas", return_value=["public"]
    ):
        result = get_rls_tables(search_path_database, None, "other", [Table("sales")])

    assert result == {Table("sales", "other"): [Table("sales", "other")]}


def test_get_rls_tables_table_found_in_no_schema(
    search_path_database: MagicMock,
) -> None:
    spec = search_path_database.db_engine_spec
    spec.get_unqualified_table_schemas.return_value = {}

    with patch(
        "superset.utils.rls._datasets_in_other_schemas", return_value=["public"]
    ):
        result = get_rls_tables(search_path_database, None, "other", [Table("sales")])

    assert result == {Table("sales", "other"): [Table("sales", "other")]}


def test_get_rls_tables_with_a_per_query_schema(
    search_path_database: MagicMock,
) -> None:
    """A per-query schema narrows the search path, so the connection isn't asked."""
    with patch(
        "superset.utils.rls._datasets_in_other_schemas", return_value=["public"]
    ):
        result = get_rls_tables(search_path_database, None, "third", [Table("sales")])

    assert result == {Table("sales", "third"): [Table("sales", "third")]}
    spec = search_path_database.db_engine_spec
    spec.get_unqualified_table_schemas.assert_not_called()


def test_get_rls_tables_qualified_table_is_not_looked_up(
    search_path_database: MagicMock,
) -> None:
    with patch("superset.utils.rls._datasets_in_other_schemas") as other_schemas:
        result = get_rls_tables(
            search_path_database, None, "other", [Table("sales", "public")]
        )

    assert result == {Table("sales", "public"): [Table("sales", "public")]}
    other_schemas.assert_not_called()


def test_get_rls_tables_engine_without_a_search_path(
    search_path_database: MagicMock,
) -> None:
    search_path_database.db_engine_spec.supports_dynamic_schema = False

    with patch("superset.utils.rls._datasets_in_other_schemas") as other_schemas:
        result = get_rls_tables(search_path_database, None, "other", [Table("sales")])

    assert result == {Table("sales", "other"): [Table("sales", "other")]}
    other_schemas.assert_not_called()


def test_get_rls_tables_failed_lookup_matches_every_schema(
    search_path_database: MagicMock,
) -> None:
    """When the connection can't be asked, a rule in any schema applies."""
    spec = search_path_database.db_engine_spec
    spec.get_unqualified_table_schemas.side_effect = RuntimeError("no connection")

    with patch(
        "superset.utils.rls._datasets_in_other_schemas",
        return_value=["public", "third"],
    ):
        result = get_rls_tables(search_path_database, None, "other", [Table("sales")])

    assert result == {
        Table("sales", "other"): [
            Table("sales", "other"),
            Table("sales", "public"),
            Table("sales", "third"),
        ]
    }


def test_apply_rls_filters_a_table_read_from_another_schema(
    search_path_database: MagicMock,
) -> None:
    """
    ``SELECT * FROM sales`` on a connection that reads ``sales`` from ``public``
    gets the rule of the ``public.sales`` dataset, with ``other`` as the default
    schema.
    """
    from superset.sql.parse import RLSMethod

    spec = search_path_database.db_engine_spec
    spec.get_rls_method.return_value = RLSMethod.AS_SUBQUERY
    statement = SQLStatement("SELECT * FROM sales", "postgresql")

    def predicates(table: Table, *args: object, **kwargs: object) -> list[str]:
        return ["region = 1"] if table == Table("sales", "public") else []

    with (
        patch("superset.utils.rls._datasets_in_other_schemas", return_value=["public"]),
        patch("superset.utils.rls.get_predicates_for_table", side_effect=predicates),
    ):
        applied = apply_rls(search_path_database, None, "other", statement)

    assert applied is True
    assert "region = 1" in statement.format()


def test_collect_rls_predicates_for_sql_uses_the_schema_the_connection_reads_from(
    search_path_database: MagicMock,
) -> None:
    def predicates(table: Table, *args: object, **kwargs: object) -> list[str]:
        return ["region = 1"] if table == Table("sales", "public") else []

    with (
        patch("superset.utils.rls._datasets_in_other_schemas", return_value=["public"]),
        patch("superset.utils.rls.get_predicates_for_table", side_effect=predicates),
    ):
        result = collect_rls_predicates_for_sql(
            "SELECT * FROM sales", search_path_database, None, "other"
        )

    assert result == ["region = 1"]

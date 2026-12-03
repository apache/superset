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
from datetime import datetime, timezone
from unittest.mock import patch

from sqlalchemy.orm.session import Session


def test_build_dataset_query_excludes_soft_deleted(session: Session) -> None:
    """The Core ``select`` in ``build_dataset_query`` must filter
    ``deleted_at IS NULL`` explicitly.

    The ``SoftDeleteMixin`` listener runs on ``do_orm_execute`` only, so it
    never fires for this Core statement — the explicit ``where`` clause is
    the sole thing keeping soft-deleted datasets out of the combined
    datasource list and its pagination counts. This test fails if that
    clause is removed.
    """
    from superset import db, security_manager
    from superset.connectors.sqla.models import SqlaTable
    from superset.daos.datasource import DatasourceDAO
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())

    database = Database(database_name="ds_q_db", sqlalchemy_uri="sqlite://")
    live = SqlaTable(table_name="live_t", schema="main", database=database)
    hidden = SqlaTable(
        table_name="hidden_t",
        schema="main",
        database=database,
        deleted_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    db.session.add_all([database, live, hidden])
    db.session.flush()

    with patch.object(
        security_manager, "can_access_all_datasources", return_value=True
    ):
        query = DatasourceDAO.build_dataset_query(name_filter=None, sql_filter=None)
        # Core execution — exactly the path the ORM listener cannot see.
        names = {row.table_name for row in session.execute(query)}

    assert "live_t" in names
    assert "hidden_t" not in names


def test_build_dataset_query_filters_by_schema(session: Session) -> None:
    """``build_dataset_query(schema_filter=...)`` restricts rows to that schema.

    The existing fixtures above are all ``schema="main"``, so this test adds a
    contrasting ``schema="public"`` row to prove non-matching schemas are excluded.
    """
    from superset import db, security_manager
    from superset.connectors.sqla.models import SqlaTable
    from superset.daos.datasource import DatasourceDAO
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())

    database = Database(database_name="schema_db", sqlalchemy_uri="sqlite://")
    main_t = SqlaTable(table_name="main_t", schema="main", database=database)
    public_t = SqlaTable(table_name="public_t", schema="public", database=database)
    db.session.add_all([database, main_t, public_t])
    db.session.flush()

    with patch.object(
        security_manager, "can_access_all_datasources", return_value=True
    ):
        query = DatasourceDAO.build_dataset_query(
            name_filter=None, sql_filter=None, schema_filter="main"
        )
        names = {row.table_name for row in session.execute(query)}

    assert "main_t" in names
    assert "public_t" not in names


def test_build_dataset_query_filters_by_owner_changed_by_and_certified(
    session: Session,
) -> None:
    """The owners, changed-by and certified filters each narrow the dataset rows."""
    from superset import db, security_manager
    from superset.connectors.sqla.models import SqlaTable
    from superset.daos.datasource import DatasourceDAO
    from superset.models.core import Database
    from superset.subjects.models import Subject
    from superset.subjects.types import SubjectType
    from superset.utils import json

    SqlaTable.metadata.create_all(session.get_bind())

    database = Database(database_name="filters_db", sqlalchemy_uri="sqlite://")
    alice = Subject(label="alice", type=SubjectType.USER, user_id=101)
    bob = Subject(label="bob", type=SubjectType.USER, user_id=102)
    certified = json.dumps({"certification": {"certified_by": "Data team"}})
    owned_t = SqlaTable(
        table_name="owned_t",
        schema="main",
        database=database,
        editors=[alice],
        extra=certified,
        changed_by_fk=None,
    )
    other_t = SqlaTable(
        table_name="other_t", schema="main", database=database, editors=[bob]
    )
    db.session.add_all([database, alice, bob, owned_t, other_t])
    db.session.flush()

    def names(**filters: object) -> set[str]:
        query = DatasourceDAO.build_dataset_query(
            name_filter=None,
            sql_filter=None,
            **filters,  # type: ignore[arg-type]
        )
        return {row.table_name for row in session.execute(query)}

    with patch.object(
        security_manager, "can_access_all_datasources", return_value=True
    ):
        assert names(owners_filter=[101]) == {"owned_t"}
        assert names(owners_filter=[101, 102]) == {"owned_t", "other_t"}
        assert names(owners_filter=[999]) == set()
        assert names(certified_filter=True) == {"owned_t"}
        assert names(certified_filter=False) == {"other_t"}
        assert names(changed_by_filter=999) == set()

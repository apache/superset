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
"""Which saved queries a user may read and write through ``SavedQueryFilter``."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import patch

import pytest
from flask import g
from flask_appbuilder.models.sqla.interface import SQLAInterface
from flask_appbuilder.security.sqla.models import User

from superset import db, security_manager
from superset.models.sql_lab import SavedQuery
from superset.queries.saved_queries.filters import SavedQueryFilter
from tests.unit_tests.fixtures.common import after_each  # noqa: F401


def _make_user(username: str) -> User:
    user = User(
        first_name="Test",
        last_name="User",
        email=f"{username}@example.org",
        username=username,
    )
    db.session.add(user)
    db.session.flush()
    return user


@pytest.fixture
def saved_queries(after_each: None) -> Iterator[dict[str, int]]:  # noqa: F811
    me = _make_user("me")
    other = _make_user("other")
    rows = {
        "mine": SavedQuery(created_by_fk=me.id, label="mine", sql="select 1"),
        "other": SavedQuery(created_by_fk=other.id, label="other", sql="select 1"),
        "unowned": SavedQuery(created_by_fk=None, label="unowned", sql="select 1"),
    }
    db.session.add_all(rows.values())
    db.session.flush()
    return {"me": me.id, **{name: q.id for name, q in rows.items()}}


def _visible(
    app, saved_queries, method: str, *, admin: bool, all_queries: bool
) -> set[str]:
    by_id = {v: k for k, v in saved_queries.items() if k != "me"}
    with (
        app.test_request_context(method=method),
        patch.object(security_manager, "is_admin", return_value=admin),
        patch.object(
            security_manager, "can_access_all_queries", return_value=all_queries
        ),
    ):
        g.user = db.session.get(User, saved_queries["me"])
        query = SavedQueryFilter("id", SQLAInterface(SavedQuery)).apply(
            db.session.query(SavedQuery), None
        )
        return {by_id[q.id] for q in query}


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_admin_can_write_saved_queries_nobody_owns(
    app, saved_queries, method: str
) -> None:
    assert _visible(app, saved_queries, method, admin=True, all_queries=True) == {
        "mine",
        "unowned",
    }


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_all_query_access_alone_does_not_grant_writes(
    app, saved_queries, method: str
) -> None:
    assert _visible(app, saved_queries, method, admin=False, all_queries=True) == {
        "mine"
    }


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_users_write_only_their_own_saved_queries(
    app, saved_queries, method: str
) -> None:
    assert _visible(app, saved_queries, method, admin=False, all_queries=False) == {
        "mine"
    }


def test_all_query_access_reads_every_saved_query(app, saved_queries) -> None:
    assert _visible(app, saved_queries, "GET", admin=False, all_queries=True) == {
        "mine",
        "other",
        "unowned",
    }


def test_users_read_only_their_own_saved_queries(app, saved_queries) -> None:
    assert _visible(app, saved_queries, "GET", admin=False, all_queries=False) == {
        "mine"
    }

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
Tests against a metadata schema that permits duplicate token rows.

The ``(user_id, database_id)`` unique index should make duplicates impossible,
but a metadata DB that never enforced it can still hold them. The fixture drops
the index so the duplicate state can be seeded for real.
"""

from datetime import datetime
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pytest_mock import MockerFixture
from sqlalchemy import text
from sqlalchemy.orm import Session

from superset import security_manager
from superset.commands.database.oauth2 import OAuth2StoreTokenCommand
from superset.daos.database import DatabaseUserOAuth2TokensDAO
from superset.models.core import Database, DatabaseUserOAuth2Tokens
from superset.utils.oauth2 import (
    _find_latest_token,
    _retire_token,
    encode_oauth2_state,
)


@pytest.fixture
def duplicate_rows(session: Session) -> dict[str, list[int]]:
    """
    Seed pair (1, 1) with three rows and the unrelated pair (2, 1) with one.

    Returns the row ids by pair, oldest first.
    """
    Database.metadata.create_all(session.get_bind())
    session.execute(text("DROP INDEX idx_user_id_database_id"))
    user_model = security_manager.user_model
    for user_id in (1, 2):
        session.execute(
            user_model.__table__.insert().values(
                id=user_id,
                username=f"user{user_id}",
                first_name=f"First{user_id}",
                last_name="Example",
                email=f"user{user_id}@example.com",
                active=True,
            )
        )
    session.execute(
        Database.__table__.insert().values(
            id=1, database_name="db1", sqlalchemy_uri="sqlite://", uuid=uuid4()
        )
    )
    rows = [
        DatabaseUserOAuth2Tokens(
            user_id=user_id,
            database_id=1,
            access_token=f"access-{user_id}-{n}",
            refresh_token=f"refresh-{user_id}-{n}",
            access_token_expiration=datetime(2027, 1, 1),
        )
        for user_id, n in ((1, 1), (1, 2), (1, 3), (2, 1))
    ]
    session.add_all(rows)
    session.commit()
    return {"pair": [r.id for r in rows[:3]], "other": [rows[3].id]}


def _ids(session: Session, user_id: int) -> list[int]:
    return [
        row.id
        for row in session.query(DatabaseUserOAuth2Tokens)
        .filter_by(user_id=user_id, database_id=1)
        .order_by(DatabaseUserOAuth2Tokens.id)
    ]


def test_find_latest_token_tolerates_duplicates(
    session: Session, duplicate_rows: dict[str, list[int]]
) -> None:
    token = _find_latest_token(session, 1, 1)

    assert token is not None
    assert token.id == duplicate_rows["pair"][-1]


def test_retire_token_removes_observed_and_older_rows_only(
    session: Session, duplicate_rows: dict[str, list[int]]
) -> None:
    oldest, observed, newest = duplicate_rows["pair"]
    token = session.get(DatabaseUserOAuth2Tokens, observed)

    _retire_token(session, token)  # type: ignore[arg-type]
    session.flush()

    # the newer issuance and the unrelated pair survive; the older duplicate
    # can no longer be resurrected as the current token
    assert _ids(session, 1) == [newest]
    assert oldest not in _ids(session, 1)
    assert _ids(session, 2) == duplicate_rows["other"]
    latest = _find_latest_token(session, 1, 1)
    assert latest is not None
    assert latest.id == newest


def test_store_token_replaces_duplicates_with_one_row(
    mocker: MockerFixture,
    session: Session,
    duplicate_rows: dict[str, list[int]],
) -> None:
    database = MagicMock(spec=Database)
    database.id = 1
    database.get_oauth2_config.return_value = {
        "client_id": "test",
        "client_secret": "secret",
    }
    database.db_engine_spec.get_oauth2_token.return_value = {
        "access_token": "replacement-access",
        "expires_in": 3600,
        "refresh_token": "replacement-refresh",
    }
    mocker.patch.object(
        DatabaseUserOAuth2TokensDAO, "get_database", return_value=database
    )
    mocker.patch("superset.commands.database.oauth2.get_user_id", return_value=1)
    state = encode_oauth2_state(
        {
            "user_id": 1,
            "database_id": 1,
            "default_redirect_uri": "http://localhost:8088/api/v1/oauth2/",
            "tab_id": "1234",
        }
    )

    OAuth2StoreTokenCommand({"code": "code", "state": state}).run()
    session.flush()

    replaced = (
        session.query(DatabaseUserOAuth2Tokens)
        .filter_by(user_id=1, database_id=1)
        .all()
    )
    assert [t.access_token for t in replaced] == ["replacement-access"]
    assert _ids(session, 2) == duplicate_rows["other"]

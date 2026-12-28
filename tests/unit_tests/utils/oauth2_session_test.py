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

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import pytest
from pytest_mock import MockerFixture
from sqlalchemy import Column, create_engine, DateTime, Integer, String
from sqlalchemy.engine import Engine
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import QueuePool

from superset.exceptions import OAuth2Error
from superset.superset_typing import OAuth2ClientConfig
from superset.utils.oauth2 import (
    _read_refreshed_access_token,
    get_oauth2_access_token,
    refresh_oauth2_token,
)

DUMMY_OAUTH2_CONFIG = cast(OAuth2ClientConfig, {})


@pytest.fixture
def bounded_token_store(
    mocker: MockerFixture, tmp_path: Path, request: pytest.FixtureRequest
) -> Iterator[tuple[Engine, type[Any]]]:
    """Use a real file-backed token store with no spare request pool capacity."""
    base = declarative_base()

    class OAuthToken(base):  # type: ignore[valid-type,misc]
        __tablename__ = "oauth_token"

        id = Column(Integer, primary_key=True)
        user_id = Column(Integer, nullable=False)
        database_id = Column(Integer, nullable=False)
        access_token = Column(String, nullable=True)
        access_token_expiration = Column(DateTime, nullable=True)
        refresh_token = Column(String, nullable=True)

    engine = create_engine(
        f"sqlite:///{tmp_path / 'tokens.db'}",
        poolclass=QueuePool,
        pool_size=getattr(request, "param", 1),
        max_overflow=0,
        pool_timeout=0.1,
        connect_args={"timeout": 0.1},
    )
    base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as session:
        session.add(
            OAuthToken(
                user_id=2,
                database_id=1,
                access_token="expired-token",  # noqa: S106
                access_token_expiration=datetime(2024, 1, 1),
                refresh_token="refresh-token",  # noqa: S106
            )
        )
        session.commit()
    mocker.patch("superset.models.core.DatabaseUserOAuth2Tokens", OAuthToken)
    try:
        yield engine, OAuthToken
    finally:
        engine.dispose()


@pytest.mark.parametrize("operation", ["get", "force", "read"])
def test_oauth2_refresh_with_occupied_pool(
    mocker: MockerFixture,
    bounded_token_store: tuple[Engine, type[Any]],
    operation: str,
) -> None:
    """Refresh and contention reads must not wait on the caller's pool slot."""
    engine, token_model = bounded_token_store
    db = mocker.patch("superset.utils.oauth2.db")
    mocker.patch("superset.utils.oauth2.DistributedLock")
    spec = mocker.MagicMock()
    spec.get_oauth2_fresh_token.return_value = {
        "access_token": "new-token",
        "expires_in": 3600,
    }
    with sessionmaker(bind=engine)() as caller:
        db.session = caller
        caller.query(token_model).one()
        commit = mocker.spy(caller, "commit")
        rollback = mocker.spy(caller, "rollback")
        if operation == "get":
            assert get_oauth2_access_token({}, 1, 2, spec) == "new-token"
        elif operation == "force":
            assert (
                refresh_oauth2_token(DUMMY_OAUTH2_CONFIG, 1, 2, spec, force=True)
                == "new-token"
            )
        else:
            assert _read_refreshed_access_token(1, 2, "rejected") == "expired-token"
        commit.assert_not_called()
        rollback.assert_not_called()
        assert caller.in_transaction()
    with sessionmaker(bind=engine)() as observer:
        expected = "expired-token" if operation == "read" else "new-token"
        assert observer.query(token_model).one().access_token == expected


@pytest.mark.parametrize("bounded_token_store", [2], indirect=True)
def test_oauth2_sqlite_outer_write_does_not_rotate_provider_token(
    mocker: MockerFixture,
    bounded_token_store: tuple[Engine, type[Any]],
    app_context: None,
) -> None:
    """Reject an unsafe SQLite refresh before consuming a rotating credential."""
    from flask import g

    from superset import db
    from superset.key_value.models import KeyValueEntry

    engine, token_model = bounded_token_store
    KeyValueEntry.__table__.create(engine)
    mocker.patch(
        "superset.commands.distributed_lock.acquire.CoordinationService.is_backend_defined",
        return_value=False,
    )
    spec = mocker.MagicMock()
    spec.get_oauth2_fresh_token.return_value = {
        "access_token": "new-token",
        "refresh_token": "rotated-token",
        "expires_in": 3600,
    }
    with sessionmaker(bind=engine)() as caller:
        mocker.patch.object(db, "session", caller)
        caller.add(token_model(user_id=3, database_id=1))
        caller.flush()
        commit = mocker.spy(caller, "commit")
        rollback = mocker.spy(caller, "rollback")
        g.in_transaction = True
        try:
            with pytest.raises(OAuth2Error) as exc_info:
                refresh_oauth2_token(DUMMY_OAUTH2_CONFIG, 1, 2, spec)
            assert "SQLite transaction" in exc_info.value.error.extra["error"]
            spec.get_oauth2_fresh_token.assert_not_called()
            commit.assert_not_called()
            rollback.assert_not_called()
            assert caller.query(token_model).count() == 2
        finally:
            g.in_transaction = False
            caller.rollback()
    with sessionmaker(bind=engine)() as observer:
        assert observer.query(token_model).count() == 1
        assert observer.query(token_model).one().access_token == "expired-token"  # noqa: S105

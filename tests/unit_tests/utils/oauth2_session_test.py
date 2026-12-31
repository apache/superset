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
    execute_with_oauth2_retry,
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
    spec.oauth2_exception = ValueError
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
    spec.oauth2_exception = ValueError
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


@pytest.mark.parametrize("bounded_token_store", [2], indirect=True)
@pytest.mark.parametrize("operation", ["get", "force"])
@pytest.mark.parametrize("commit_outer", [False, True])
def test_oauth2_sqlite_outer_transaction_refresh(
    mocker: MockerFixture,
    bounded_token_store: tuple[Engine, type[Any]],
    app_context: None,
    operation: str,
    commit_outer: bool,
) -> None:
    """Commit the KV lock and rotated token without flushing pending caller work."""
    from flask import g

    from superset import db
    from superset.commands.distributed_lock.release import ReleaseDistributedLock
    from superset.key_value.models import KeyValueEntry

    engine, token_model = bounded_token_store
    KeyValueEntry.__table__.create(engine)
    mocker.patch(
        "superset.commands.distributed_lock.acquire.CoordinationService.is_backend_defined",
        return_value=False,
    )
    spec = mocker.MagicMock()
    spec.oauth2_exception = ValueError

    def exchange(*args: Any) -> dict[str, Any]:
        """An independent worker must see the acquired lock, not caller writes."""
        from superset.distributed_lock import DistributedLock
        from superset.exceptions import LockAlreadyHeldException

        with sessionmaker(bind=engine)() as observer:
            assert observer.query(KeyValueEntry).count() == 1
            assert observer.query(token_model).count() == 1
        with sessionmaker(bind=engine)() as contender:
            with (
                pytest.raises(LockAlreadyHeldException),
                DistributedLock(
                    "refresh_oauth2_token", session=contender, user_id=2, database_id=1
                ),
            ):
                pytest.fail("An independent worker must not acquire the held lock")
            assert not contender.in_transaction()
        return {
            "access_token": "new-token",
            "refresh_token": "rotated-token",
            "expires_in": 3600,
        }

    release = ReleaseDistributedLock.run

    def release_after_commit(command: ReleaseDistributedLock) -> None:
        """Observe durable credentials while the real KV lock is still held."""
        with sessionmaker(bind=engine)() as observer:
            assert observer.query(KeyValueEntry).count() == 1
            token = observer.query(token_model).one()
            assert token.access_token == "new-token"  # noqa: S105
            assert token.refresh_token == "rotated-token"  # noqa: S105
        release(command)

    release_spy = mocker.patch.object(
        ReleaseDistributedLock, "run", autospec=True, side_effect=release_after_commit
    )
    spec.get_oauth2_fresh_token.side_effect = exchange
    with sessionmaker(bind=engine)() as caller:
        mocker.patch.object(db, "session", caller)
        pending = token_model(user_id=3, database_id=1)
        caller.add(pending)
        commit = mocker.spy(caller, "commit")
        rollback = mocker.spy(caller, "rollback")
        g.in_transaction = True
        try:
            if operation == "get":
                assert get_oauth2_access_token({}, 1, 2, spec) == "new-token"
            else:
                assert (
                    refresh_oauth2_token(DUMMY_OAUTH2_CONFIG, 1, 2, spec, force=True)
                    == "new-token"
                )
            spec.get_oauth2_fresh_token.assert_called_once()
            release_spy.assert_called_once()
            commit.assert_not_called()
            rollback.assert_not_called()
            assert pending in caller.new
            assert caller.in_transaction()
            # Release and token persistence are visible before the outer transaction
            # ends, even if that transaction subsequently rolls back.
            with sessionmaker(bind=engine)() as observer:
                assert observer.query(KeyValueEntry).count() == 0
                token = observer.query(token_model).one()
                assert token.access_token == "new-token"  # noqa: S105
                assert token.refresh_token == "rotated-token"  # noqa: S105
            if commit_outer:
                caller.commit()
            else:
                caller.rollback()
        finally:
            g.in_transaction = False
    with sessionmaker(bind=engine)() as observer:
        assert observer.query(token_model).count() == (2 if commit_outer else 1)
        assert observer.query(KeyValueEntry).count() == 0


@pytest.mark.parametrize("bounded_token_store", [2], indirect=True)
@pytest.mark.parametrize("partition_mapping", [False, True])
@pytest.mark.parametrize("operation", ["create", "refresh"])
@pytest.mark.parametrize("metadata_read_before_token", [False, True])
def test_oauth2_sqlite_dataset_validates_database(
    partition_mapping: bool,
    mocker: MockerFixture,
    bounded_token_store: tuple[Engine, type[Any]],
    app_context: None,
    operation: str,
    metadata_read_before_token: bool,
) -> None:
    """Metadata reads must not flush cleanup before an expired token is refreshed."""
    from flask import current_app
    from sqlalchemy_continuum import versioning_manager

    from superset import db
    from superset.commands.dataset.create import CreateDatasetCommand
    from superset.commands.dataset.refresh import RefreshDatasetCommand
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.databases.ssh_tunnel.models import SSHTunnel
    from superset.key_value.models import KeyValueEntry
    from superset.models.core import Database
    from superset.sql.parse import Table

    mocker.patch(
        "superset.daos.dataset.feature_flag_manager.is_feature_enabled",
        return_value=partition_mapping,
    )
    engine, token_model = bounded_token_store
    KeyValueEntry.__table__.create(engine)
    SqlaTable.__table__.create(engine)
    TableColumn.__table__.create(engine)
    SqlMetric.__table__.create(engine)
    Database.__table__.create(engine)
    SSHTunnel.__table__.create(engine)
    # Version history is independent of OAuth2 transaction ownership.
    mocker.patch.dict(versioning_manager.options, versioning=False)
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.dataset_after_insert"
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.dataset_before_update"
    )
    mocker.patch(
        "superset.commands.distributed_lock.acquire.CoordinationService.is_backend_defined",
        return_value=False,
    )
    mocker.patch.dict(current_app.config, DATASET_AUTO_DETECT_DATETIME_FORMATS=False)
    spec = mocker.MagicMock()
    spec.oauth2_exception = ValueError
    spec.get_oauth2_fresh_token.return_value = {
        "access_token": "new-token",
        "refresh_token": "rotated-token",
        "expires_in": 3600,
    }

    def has_table(database: Database, table: Table) -> bool:
        """Mock the source connection but retain metadata relationship loading."""
        if operation == "refresh" and partition_mapping:
            assert dataset.columns[0].partition_value_transform is None
            assert not dataset.columns[0].partition_transform_is_monotonic
        if metadata_read_before_token:
            # Connection setup can query metadata before looking up the token,
            # for example to resolve an impersonation username.
            assert caller.query(Database).filter_by(id=database.id).one() is database
        assert get_oauth2_access_token({}, 1, 2, spec) == "new-token"
        return True

    mocker.patch.object(Database, "get_table", has_table)
    mocker.patch.object(Database, "has_table", has_table)
    mocker.patch.object(Database, "get_columns", return_value=[])
    mocker.patch.object(Database, "get_metrics", return_value=[])
    with sessionmaker(bind=engine)() as caller:
        mocker.patch.object(db, "session", caller)
        caller.execute(
            Database.__table__.insert().values(
                id=1, database_name="oauth_source", sqlalchemy_uri="sqlite://"
            )
        )
        caller.commit()
        if operation == "create":
            create = CreateDatasetCommand(
                {"table_name": "oauth_dataset", "database": 1}
            )
            mocker.patch("superset.commands.dataset.create.populate_subjects")
            mocker.patch(
                "superset.commands.dataset.create.security_manager.raise_for_access"
            )
            dataset = create.run()
            assert create._properties["database"] == 1
        else:
            dataset = SqlaTable(
                table_name="oauth_dataset",
                database_id=1,
                columns=[
                    TableColumn(
                        column_name="other_time",
                        is_dttm=True,
                        type="TIMESTAMP",
                        partition_value_transform="to_unixtime(:value)",
                        partition_transform_is_monotonic=True,
                    )
                ],
            )
            caller.add(dataset)
            caller.commit()
            dataset_id = dataset.id
            refresh = RefreshDatasetCommand(dataset_id)
            mocker.patch(
                "superset.commands.dataset.refresh.security_manager.raise_for_editorship"
            )
            mocker.patch(
                "superset.security_manager.can_access_all_datasources",
                return_value=True,
            )
            assert not caller.dirty
            assert "database" not in dataset.__dict__
            dataset = refresh.run()
        assert dataset.database.id == 1
        assert dataset.description is None
        spec.get_oauth2_fresh_token.assert_called_once()
    with sessionmaker(bind=engine)() as observer:
        assert observer.query(SqlaTable).one().description is None
        token = observer.query(token_model).one()
        assert token.access_token == "new-token"  # noqa: S105
        assert token.refresh_token == "rotated-token"  # noqa: S105
        assert observer.query(KeyValueEntry).count() == 0


@pytest.mark.parametrize("retry", [False, True])
def test_refresh_updates_snapshot_without_expiring(
    mocker: MockerFixture,
    bounded_token_store: tuple[Engine, type[Any]],
    retry: bool,
) -> None:
    """A request snapshot receives committed credentials without reloading it."""
    engine, token_model = bounded_token_store
    lock = mocker.patch("superset.utils.oauth2.DistributedLock")
    mocker.patch("superset.utils.oauth2._is_guest_request", return_value=False)
    mocker.patch("superset.utils.oauth2.g", user=mocker.MagicMock(id=2))
    spec = mocker.MagicMock()
    spec.get_oauth2_fresh_token.return_value = {
        "access_token": "new-token",
        "refresh_token": "rotated-token",
        "expires_in": 3600,
    }
    database = mocker.MagicMock(id=1, db_engine_spec=spec)
    with sessionmaker(bind=engine)() as caller:
        mocker.patch("superset.utils.oauth2.db").session = caller
        token = caller.query(token_model).one()
        expire = mocker.spy(caller, "expire")
        operation = mocker.Mock(side_effect=[RuntimeError("rejected"), "result"])
        if retry:
            assert execute_with_oauth2_retry(database, operation) == "result"
        else:
            assert get_oauth2_access_token({}, 1, 2, spec) == "new-token"
        expire.assert_not_called()
        assert token.access_token == "new-token"  # noqa: S105
        assert token.refresh_token == "rotated-token"  # noqa: S105
        assert token.access_token_expiration > datetime.now()
        assert not caller.is_modified(token)
        lock.reset_mock()
        assert get_oauth2_access_token({}, 1, 2, spec) == "new-token"
        lock.assert_not_called()


def test_token_refreshed_then_rejected_is_exchanged_again(
    mocker: MockerFixture,
    bounded_token_store: tuple[Engine, type[Any]],
) -> None:
    """A token refreshed inside the operation and then rejected is not reused."""
    engine, _ = bounded_token_store
    mocker.patch("superset.utils.oauth2.DistributedLock")
    mocker.patch("superset.utils.oauth2._is_guest_request", return_value=False)
    mocker.patch("superset.utils.oauth2.g", user=mocker.MagicMock(id=2))
    spec = mocker.MagicMock()
    spec.get_oauth2_fresh_token.side_effect = [
        {"access_token": "first", "expires_in": 3600},
        {"access_token": "second", "expires_in": 3600},
    ]
    database = mocker.MagicMock(id=1, db_engine_spec=spec)
    used: list[str | None] = []

    def operation() -> str | None:
        """Refresh on connection creation, then reject the exchanged token."""
        used.append(get_oauth2_access_token({}, 1, 2, spec))
        if len(used) == 1:
            raise RuntimeError("token rejected")
        return used[-1]

    with sessionmaker(bind=engine)() as caller:
        mocker.patch("superset.utils.oauth2.db").session = caller
        assert execute_with_oauth2_retry(database, operation) == "second"
    assert used == ["first", "second"]
    assert spec.get_oauth2_fresh_token.call_count == 2


@pytest.mark.parametrize("initial_refresh", ["get", "force"])
@pytest.mark.parametrize("bounded_token_store", [2], indirect=True)
def test_refresh_interleaving_retains_returned_credential(
    mocker: MockerFixture,
    bounded_token_store: tuple[Engine, type[Any]],
    initial_refresh: str,
) -> None:
    """A second request's exchange must not change which token the first rejects."""
    engine, token_model = bounded_token_store
    lock = mocker.patch("superset.utils.oauth2.DistributedLock")
    mocker.patch("superset.utils.oauth2._is_guest_request", return_value=False)
    mocker.patch("superset.utils.oauth2.g", user=mocker.MagicMock(id=2))
    db = mocker.patch("superset.utils.oauth2.db")
    spec = mocker.MagicMock()
    spec.oauth2_exception = ValueError
    spec.needs_oauth2.side_effect = lambda error: isinstance(error, RuntimeError)
    spec.get_oauth2_fresh_token.side_effect = [
        {"access_token": "first", "refresh_token": "refresh-first", "expires_in": 3600},
        {
            "access_token": "second",
            "refresh_token": "refresh-second",
            "expires_in": 7200,
        },
    ]
    database = mocker.MagicMock(id=1, db_engine_spec=spec)
    used: list[str | None] = []
    interleaved = False

    with sessionmaker(bind=engine)() as caller:
        db.session = caller
        retained = caller.query(token_model).one()

        def exchange_in_second_request(*args: Any) -> None:
            """Rotate after the first lock release, before its caller resumes."""
            nonlocal interleaved
            if interleaved:
                return
            interleaved = True
            with sessionmaker(bind=engine)() as other:
                db.session = other
                try:
                    assert (
                        refresh_oauth2_token(
                            DUMMY_OAUTH2_CONFIG,
                            1,
                            2,
                            spec,
                            force=True,
                            rejected_access_token="first",  # noqa: S106
                        )
                        == "second"
                    )
                finally:
                    db.session = caller

        lock.return_value.__exit__.side_effect = exchange_in_second_request

        def operation() -> str | None:
            """Reject the first credential and retry using the second exchange."""
            if not used and initial_refresh == "force":
                used.append(
                    refresh_oauth2_token(DUMMY_OAUTH2_CONFIG, 1, 2, spec, force=True)
                )
            else:
                used.append(get_oauth2_access_token({}, 1, 2, spec))
            assert retained.access_token == used[-1]
            assert retained.refresh_token == f"refresh-{used[-1]}"
            assert not caller.is_modified(retained)
            if len(used) == 1:
                raise RuntimeError("token rejected")
            return used[-1]

        assert execute_with_oauth2_retry(database, operation) == "second"
    assert used == ["first", "second"]
    assert spec.get_oauth2_fresh_token.call_count == 2


@pytest.mark.parametrize("deleted", [False, True])
@pytest.mark.parametrize("expired", [False, True])
def test_commit_inside_operation_keeps_the_rejected_token(
    mocker: MockerFixture,
    bounded_token_store: tuple[Engine, type[Any]],
    deleted: bool,
    expired: bool,
) -> None:
    """A task commit cannot replace the credential rejected by its connection."""
    engine, token_model = bounded_token_store
    mocker.patch("superset.utils.oauth2.DistributedLock")
    mocker.patch("superset.utils.oauth2._is_guest_request", return_value=False)
    mocker.patch("superset.utils.oauth2.g", user=mocker.MagicMock(id=2))
    spec = mocker.MagicMock()
    spec.get_oauth2_fresh_token.side_effect = [
        {"access_token": "first", "expires_in": 3600},
        {"access_token": "second", "expires_in": 3600},
    ]
    database = mocker.MagicMock(id=1, db_engine_spec=spec)
    sign_in = OAuth2Error("sign in")
    database.start_oauth2_dance.side_effect = sign_in
    used: list[str | None] = []
    if not expired:
        with sessionmaker(bind=engine)() as setup:
            setup.query(token_model).update(
                {
                    "access_token": "first",
                    "access_token_expiration": datetime(2099, 1, 1),
                }
            )
            setup.commit()

    def operation() -> str | None:
        """Commit after connection creation, as the async SQL Lab task does."""
        used.append(get_oauth2_access_token({}, 1, 2, spec))
        if len(used) == 1:
            caller.commit()
            with sessionmaker(bind=engine)() as other:
                if deleted:
                    other.query(token_model).delete()
                else:
                    other.query(token_model).update({"access_token": "winner"})
                other.commit()
            raise RuntimeError("token rejected")
        return used[-1]

    with sessionmaker(bind=engine)() as caller:
        mocker.patch("superset.utils.oauth2.db").session = caller
        if deleted:
            with pytest.raises(OAuth2Error) as caught:
                execute_with_oauth2_retry(database, operation)
            assert caught.value is sign_in
            database.start_oauth2_dance.assert_called_once_with()
            assert used == ["first"]
        else:
            assert execute_with_oauth2_retry(database, operation) == "winner"
            assert used == ["first", "winner"]
            database.start_oauth2_dance.assert_not_called()
    assert spec.get_oauth2_fresh_token.call_count == int(expired)

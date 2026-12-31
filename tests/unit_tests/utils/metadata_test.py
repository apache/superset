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

"""Shared independent metadata engine policy for token and namespace writes."""

from pathlib import Path

import pytest
from pytest_mock import MockerFixture
from sqlalchemy import create_engine, text
from sqlalchemy.pool import QueuePool, StaticPool

from superset.utils.metadata import has_sqlite_transaction, independent_metadata_engine


def test_oauth_and_namespace_share_metadata_policy() -> None:
    """Both independent writers use the same pool and SQLite transaction rules."""
    from superset.semantic_layers import execution
    from superset.utils import oauth2

    for module in (execution, oauth2):
        assert module.independent_metadata_engine is independent_metadata_engine
        assert module.has_sqlite_transaction is has_sqlite_transaction


@pytest.mark.parametrize("memory", [False, True])
def test_independent_metadata_engine_preserves_caller(
    tmp_path: Path, mocker: MockerFixture, memory: bool
) -> None:
    """Disposal on failure preserves the caller's pool and in-memory store."""
    engine = (
        create_engine("sqlite://", poolclass=StaticPool)
        if memory
        else create_engine(
            f"sqlite:///{tmp_path / 'metadata.db'}",
            poolclass=QueuePool,
            pool_size=1,
            max_overflow=0,
            pool_timeout=0.1,
        )
    )
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE marker (value INTEGER)"))
            connection.execute(text("INSERT INTO marker VALUES (1)"))
        original_pool = engine.pool
        with engine.connect() as caller:
            assert not has_sqlite_transaction(caller)
            with pytest.raises(RuntimeError, match="operation failed"):  # noqa: PT012
                with independent_metadata_engine(caller) as isolated:
                    dispose = mocker.spy(isolated, "dispose")
                    with isolated.connect() as reader:
                        assert reader.scalar(text("SELECT value FROM marker")) == 1
                    raise RuntimeError("operation failed")
            assert dispose.call_count == (0 if memory else 1)
            assert engine.pool is original_pool
            assert caller.scalar(text("SELECT value FROM marker")) == 1
            caller.execute(text("UPDATE marker SET value = 2"))
            assert has_sqlite_transaction(caller)
            caller.rollback()
    finally:
        engine.dispose()

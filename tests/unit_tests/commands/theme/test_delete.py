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

from typing import Any
from unittest.mock import MagicMock

from pytest_mock import MockerFixture
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Query
from sqlalchemy.orm.session import Session

from superset.commands.theme.delete import DeleteThemeCommand


def test_dissociate_dashboards_takes_key_share_lock(
    mocker: MockerFixture, session: Session
) -> None:
    """
    The dashboards are locked with FOR NO KEY UPDATE on PostgreSQL, so the
    lock does not conflict with the KEY SHARE lock that foreign-key checks
    take when dashboard child rows are inserted concurrently.
    """
    captured: list[Query[Any]] = []

    def fake_all(query: Query[Any]) -> list[object]:
        captured.append(query)
        return []

    mocker.patch.object(Query, "all", autospec=True, side_effect=fake_all)

    command = DeleteThemeCommand([1])
    command._models = [MagicMock(id=1)]
    command._dissociate_dashboards()

    assert len(captured) == 1
    sql = str(captured[0].statement.compile(dialect=postgresql.dialect()))
    assert "FOR NO KEY UPDATE" in sql
    assert "FOR UPDATE" not in sql.replace("FOR NO KEY UPDATE", "")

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

import pytest
from flask_appbuilder.models.sqla.interface import SQLAInterface
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from superset.connectors.sqla.models import RowLevelSecurityFilter
from superset.row_level_security.api import RLSRestApi
from superset.row_level_security.filters import RLSAllTextFilter
from superset.utils.core import RowLevelSecurityFilterType


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    RowLevelSecurityFilter.metadata.create_all(
        engine, tables=[RowLevelSecurityFilter.__table__]
    )
    session = sessionmaker(bind=engine)()
    session.add_all(
        [
            RowLevelSecurityFilter(
                name="emea_sales",
                description="Sales reps only see their own region",
                filter_type=RowLevelSecurityFilterType.REGULAR,
                group_key="territory",
                clause="region = 'EMEA'",
            ),
            RowLevelSecurityFilter(
                name="hide_test_accounts",
                description=None,
                filter_type=RowLevelSecurityFilterType.BASE,
                group_key=None,
                clause="account_type <> 'test'",
            ),
        ]
    )
    session.commit()
    yield session
    session.close()


def _search(session: Session, value: str) -> list[str]:
    filter_ = RLSAllTextFilter("name", SQLAInterface(RowLevelSecurityFilter))
    query = filter_.apply(session.query(RowLevelSecurityFilter), value)
    return sorted(rule.name for rule in query)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("emea_s", ["emea_sales"]),  # name
        ("OWN REGION", ["emea_sales"]),  # description, any case
        ("territ", ["emea_sales"]),  # group key
        ("account_type", ["hide_test_accounts"]),  # clause
        ("'test'", ["hide_test_accounts"]),  # quotes are plain text
        ("nothing like it", []),
    ],
)
def test_rls_search_matches_each_column(
    session: Session, value: str, expected: list[str]
) -> None:
    """
    The term matches name, description, group key or clause.
    """
    assert _search(session, value) == expected


def test_rls_api_resolves_its_global_search_filter() -> None:
    filters = RLSRestApi()._filters  # pylint: disable=protected-access
    assert RLSAllTextFilter in filters.get_search_filters()["name"]

    filters.rest_add_filters(
        [{"col": "name", "opr": "rls_all_text", "value": "territory"}]
    )
    assert isinstance(filters.filters[0], RLSAllTextFilter)

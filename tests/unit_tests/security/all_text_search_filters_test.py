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
Which columns the Groups and User Registrations global searches cover. The
shared matching rules are pinned in ``user_search_filter_test.py``.
"""

from collections.abc import Iterator
from datetime import datetime
from typing import Any

import pytest
from flask_appbuilder.models.sqla.interface import SQLAInterface
from flask_appbuilder.security.sqla.models import Group, RegisterUser
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from superset.security.api import (
    UserRegistrationAllTextFilter,
    UserRegistrationsRestAPI,
)
from superset.security.manager import GroupAllTextFilter, SupersetGroupApi
from superset.utils.filters import BaseAllTextFilter


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    Group.metadata.create_all(engine, tables=[Group.__table__, RegisterUser.__table__])
    session = sessionmaker(bind=engine)()
    session.add_all(
        [
            # Each searched value appears in one column only.
            Group(
                name="finance",
                label="Money people",
                description="Owns the revenue dashboards",
            ),
            Group(
                name="eng",
                label="Engineering",
                description="Builds the platform",
            ),
            Group(name="ops", label="Ops", description="ops on call"),
            Group(name="no_label", label=None, description=None),
            RegisterUser(
                username="jdoe",
                first_name="Jane",
                last_name="Doe",
                email="jd@example.com",
                registration_date=datetime(2026, 1, 1),
                registration_hash="secret-activation-hash",
            ),
            RegisterUser(
                username="0c1b9e2a",
                first_name="Raj",
                last_name="Patel",
                email="raj@corp.example.org",
                registration_date=datetime(2026, 1, 2),
                registration_hash="another-hash",
            ),
        ]
    )
    session.commit()
    yield session
    session.close()


def _groups(session: Session, value: Any) -> list[str]:
    filter_ = GroupAllTextFilter("name", SQLAInterface(Group))
    return [group.name for group in filter_.apply(session.query(Group), value)]


def _registrations(session: Session, value: Any) -> list[str]:
    filter_ = UserRegistrationAllTextFilter("username", SQLAInterface(RegisterUser))
    query = filter_.apply(session.query(RegisterUser), value)
    return sorted(registration.username for registration in query)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("financ", ["finance"]),  # name
        ("money PEOPLE", ["finance"]),  # label, any case
        ("revenue", ["finance"]),  # description
        ("builds the", ["eng"]),  # inner whitespace is kept
        ("  revenue  ", ["finance"]),  # surrounding whitespace is not
        ("nothing like it", []),
    ],
)
def test_group_search_matches_each_column(
    session: Session, value: str, expected: list[str]
) -> None:
    assert sorted(_groups(session, value)) == expected


def test_group_search_survives_null_columns(session: Session) -> None:
    assert _groups(session, "no_label") == ["no_label"]


@pytest.mark.parametrize(
    "value, expected",
    [
        ("jdo", ["jdoe"]),  # username
        ("jane", ["jdoe"]),  # first name, through the full name
        ("PATEL", ["0c1b9e2a"]),  # last name, through the full name
        ("Raj Pat", ["0c1b9e2a"]),  # across first and last name
        ("corp.example", ["0c1b9e2a"]),  # email
        ("nobody", []),
    ],
)
def test_registration_search_matches_each_column(
    session: Session, value: str, expected: list[str]
) -> None:
    assert _registrations(session, value) == expected


def test_registration_search_does_not_match_the_activation_hash(
    session: Session,
) -> None:
    """The hash activates the account, so it must not be searchable."""
    assert _registrations(session, "secret-activation") == []


@pytest.mark.parametrize("value", ["", "   "])
def test_blank_term_does_not_filter(session: Session, value: str) -> None:
    assert sorted(_groups(session, value)) == ["eng", "finance", "no_label", "ops"]


def test_none_matches_nothing(session: Session) -> None:
    assert _groups(session, None) == []


@pytest.mark.parametrize(
    "value, expected",
    [("%", []), ("_", ["no_label"]), ("fin%", [])],
)
def test_like_metacharacters_match_literally(
    session: Session, value: str, expected: list[str]
) -> None:
    assert _groups(session, value) == expected


def test_base_filter_requires_columns(session: Session) -> None:
    class NoColumns(BaseAllTextFilter):  # pylint: disable=too-few-public-methods
        arg_name = "no_columns"

    filter_ = NoColumns("name", SQLAInterface(Group))
    with pytest.raises(NotImplementedError):
        filter_.apply(session.query(Group), "term")


@pytest.mark.parametrize(
    "api, column, filter_class",
    [
        (SupersetGroupApi, "name", GroupAllTextFilter),
        (UserRegistrationsRestAPI, "username", UserRegistrationAllTextFilter),
    ],
)
def test_api_resolves_its_global_search_filter(
    api: Any, column: str, filter_class: type[BaseAllTextFilter]
) -> None:
    """FAB only attaches a filter registered on one of ``search_columns``."""
    filters = api()._filters  # pylint: disable=protected-access
    assert filter_class in filters.get_search_filters()[column]

    filters.rest_add_filters(
        [{"col": column, "opr": filter_class.arg_name, "value": "term"}]
    )
    assert isinstance(filters.filters[0], filter_class)
    assert filters.values == ["term"]

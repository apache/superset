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
Global search on the admin list endpoints, through FAB's list route.

These pin what the filter classes cannot on their own: the search is AND-ed
with the other filters of the request and with the API's ``base_filters``,
it pages and counts over every match, and a client cannot aim it at a
column or operator the API does not offer.
"""

from datetime import datetime
from typing import Any

import prison
import pytest
from flask_appbuilder.security.sqla.models import Group, RegisterUser, User
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.connectors.sqla.models import RowLevelSecurityFilter
from superset.utils.core import RowLevelSecurityFilterType


def _user(username: str, first: str, last: str, active: bool = True) -> User:
    return User(
        username=username,
        first_name=first,
        last_name=last,
        email=f"{username}@example.com",
        active=active,
    )


@pytest.fixture
def data(mocker: MockerFixture, session: Session) -> None:
    from superset.row_level_security.api import RLSRestApi
    from superset.security.api import UserRegistrationsRestAPI
    from superset.security.manager import SupersetGroupApi, SupersetUserApi

    # FAB's list endpoint queries through each data model's own session.
    for api in (SupersetUserApi, SupersetGroupApi, UserRegistrationsRestAPI):
        mocker.patch.object(api.datamodel, "_session", session)
    mocker.patch.object(RLSRestApi.datamodel, "_session", session)

    User.metadata.create_all(session.get_bind())
    session.add_all(
        [
            _user("asmith", "Alice", "Smith"),
            _user("bsmith", "Bob", "Smith"),
            _user("csmith", "Carol", "Smith", active=False),
            # Username, last name and email all contain "smithers".
            _user("smithers", "Waylon", "Smithers"),
            _user("jdoe", "Jane", "Doe"),
            _user("robot", "Robot", "Smith"),
            Group(name="finance", label="Finance", description="Revenue"),
            Group(name="sales", label="Sales", description="Finance partners"),
            Group(name="eng", label="Engineering", description=None),
            RegisterUser(
                username="pending",
                first_name="Petra",
                last_name="Smith",
                email="petra@example.com",
                registration_date=datetime(2026, 1, 1),
                registration_hash="hash",
            ),
            RowLevelSecurityFilter(
                name="emea",
                filter_type=RowLevelSecurityFilterType.REGULAR,
                group_key="territory",
                clause="region = 'EMEA'",
            ),
            RowLevelSecurityFilter(
                name="no_tests",
                filter_type=RowLevelSecurityFilterType.BASE,
                clause="is_test = false",
            ),
        ]
    )
    session.commit()


def _list(client: Any, resource: str, **rison: Any) -> dict[str, Any]:
    response = client.get(f"/api/v1/{resource}/?q={prison.dumps(rison)}")
    assert response.status_code == 200, response.json
    return response.json


def _usernames(listed: dict[str, Any]) -> list[str]:
    return [row["username"] for row in listed["result"]]


SEARCH_SMITH = {"col": "username", "opr": "user_all_text", "value": "smith"}


def test_user_search_matches_any_column_across_all_users(
    client: Any, full_api_access: None, data: None
) -> None:
    listed = _list(
        client,
        "security/users",
        filters=[SEARCH_SMITH],
        order_column="username",
        order_direction="asc",
    )

    assert _usernames(listed) == ["asmith", "bsmith", "csmith", "robot", "smithers"]
    assert listed["count"] == 5


def test_user_search_is_anded_with_field_filters(
    client: Any, full_api_access: None, data: None
) -> None:
    listed = _list(
        client,
        "security/users",
        filters=[SEARCH_SMITH, {"col": "active", "opr": "eq", "value": False}],
    )

    assert _usernames(listed) == ["csmith"]
    assert listed["count"] == 1


def test_user_search_pages_and_counts_over_every_match(
    client: Any, full_api_access: None, data: None
) -> None:
    """
    The search narrows the query before it is paged, so the count covers every
    match and the second page carries on where the first stopped.
    """
    pages = [
        _list(
            client,
            "security/users",
            filters=[SEARCH_SMITH],
            order_column="username",
            order_direction="asc",
            page=page,
            page_size=2,
        )
        for page in range(3)
    ]

    assert [_usernames(page) for page in pages] == [
        ["asmith", "bsmith"],
        ["csmith", "robot"],
        ["smithers"],
    ]
    assert {page["count"] for page in pages} == {5}


def test_user_matching_several_columns_is_listed_once(
    client: Any, full_api_access: None, data: None
) -> None:
    listed = _list(
        client,
        "security/users",
        filters=[{"col": "username", "opr": "user_all_text", "value": "smithers"}],
    )

    assert _usernames(listed) == ["smithers"]
    assert listed["count"] == 1


@pytest.mark.parametrize(
    "app", [{"EXCLUDE_USERS_FROM_LISTS": ["robot"]}], indirect=True
)
def test_user_search_never_returns_excluded_users(
    client: Any, full_api_access: None, data: None
) -> None:
    """
    ``robot`` matches the term but is excluded from user lists, and the
    search is AND-ed with that base filter rather than replacing it.
    """
    listed = _list(client, "security/users", filters=[SEARCH_SMITH])

    assert "robot" not in _usernames(listed)
    assert listed["count"] == 4


def test_user_search_cannot_be_aimed_at_a_column_the_api_does_not_offer(
    client: Any, full_api_access: None, data: None
) -> None:
    """
    The client picks the column the search is registered on, never the columns
    it matches: those are fixed in ``UserSearchFilter``. Any other column is
    refused outright.
    """
    query = prison.dumps(
        {"filters": [{"col": "password", "opr": "user_all_text", "value": "x"}]}
    )
    response = client.get(f"/api/v1/security/users/?q={query}")

    assert response.status_code == 400


@pytest.mark.parametrize(
    "resource, filter_, key, expected",
    [
        (
            "security/groups",
            {"col": "name", "opr": "group_all_text", "value": "finance"},
            "name",
            ["finance", "sales"],
        ),
        (
            "security/user_registrations",
            {"col": "username", "opr": "user_registration_all_text", "value": "smi"},
            "username",
            ["pending"],
        ),
        (
            "rowlevelsecurity",
            {"col": "name", "opr": "rls_all_text", "value": "territory"},
            "name",
            ["emea"],
        ),
    ],
    ids=["groups", "user-registrations", "row-level-security"],
)
def test_admin_list_global_search(
    client: Any,
    full_api_access: None,
    data: None,
    resource: str,
    filter_: dict[str, Any],
    key: str,
    expected: list[str],
) -> None:
    listed = _list(
        client,
        resource,
        filters=[filter_],
        order_column=key,
        order_direction="asc",
    )

    assert [row[key] for row in listed["result"]] == expected
    assert listed["count"] == len(expected)

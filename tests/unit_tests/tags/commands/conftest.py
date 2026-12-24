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
"""Fixtures and helpers shared by the tag command tests."""

from unittest.mock import PropertyMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db


@pytest.fixture
def session_with_owned_tags(session_with_data: Session) -> Session:
    """Add two users and a few tags to the test module's ``session_with_data``.

    - ``owned_tag``: a custom tag created by ``owner`` (``other`` did not).
    - ``creatorless_tag``: a custom tag with no recorded creator.
    - ``type:some_type``: a system tag.
    """
    from flask_appbuilder.security.sqla.models import User

    from superset.tags.models import Tag, TagType

    owner = User(
        first_name="owner", last_name="owner", username="owner", email="owner@x.com"
    )
    other = User(
        first_name="other", last_name="other", username="other", email="other@x.com"
    )
    session_with_data.add_all([owner, other])
    session_with_data.flush()
    session_with_data.add_all(
        [
            Tag(
                name="owned_tag",
                description="owned",
                type=TagType.custom,
                created_by_fk=owner.id,
                created_by=owner,
            ),
            Tag(name="creatorless_tag", description="kept", type=TagType.custom),
            Tag(name="type:some_type", type=TagType.type),
        ]
    )
    session_with_data.commit()
    return session_with_data


def as_user(mocker: MockerFixture, username: str, is_admin: bool = False) -> None:
    """Make ``username`` the current user, as an admin or not."""
    from flask_appbuilder.security.sqla.models import User

    user = db.session.query(User).filter_by(username=username).one()
    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=is_admin
    )
    mocker.patch(
        "superset.security.SupersetSecurityManager.current_user",
        new_callable=PropertyMock,
        return_value=user,
    )

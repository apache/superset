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
from datetime import datetime
from unittest.mock import MagicMock, PropertyMock

import pytest
from jinja2.exceptions import TemplateSyntaxError
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db
from tests.unit_tests.conftest import with_feature_flags


@pytest.fixture
def session_with_tags(session: Session):
    from flask_appbuilder.security.sqla.models import User

    from superset.tags.models import Tag, TagType

    engine = session.get_bind()
    Tag.metadata.create_all(engine)  # pylint: disable=no-member
    User.metadata.create_all(engine)  # pylint: disable=no-member

    owner = User(
        first_name="owner", last_name="owner", username="owner", email="owner@x.com"
    )
    other = User(
        first_name="other", last_name="other", username="other", email="other@x.com"
    )
    session.add(owner)
    session.add(other)
    session.flush()

    owned_tag = Tag(
        name="owned_tag",
        type=TagType.custom,
        created_by_fk=owner.id,
        created_by=owner,
    )
    system_tag = Tag(name="type:some_type", type=TagType.type)

    session.add(owned_tag)
    session.add(system_tag)
    session.commit()
    return session


def test_delete_tags_command_admin_can_delete_any_custom_tag(
    session_with_tags: Session, mocker: MockerFixture
):
    from superset.commands.tag.delete import DeleteTagsCommand
    from superset.tags.models import Tag

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )

    DeleteTagsCommand(["owned_tag"]).run()

    assert db.session.query(Tag).filter_by(name="owned_tag").one_or_none() is None


def test_delete_tags_command_creator_can_delete_own_tag(
    session_with_tags: Session, mocker: MockerFixture
):
    from flask_appbuilder.security.sqla.models import User

    from superset.commands.tag.delete import DeleteTagsCommand
    from superset.tags.models import Tag

    owner = db.session.query(User).filter_by(username="owner").one()

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=False
    )
    mocker.patch(
        "superset.security.SupersetSecurityManager.current_user",
        new_callable=PropertyMock,
        return_value=owner,
    )

    DeleteTagsCommand(["owned_tag"]).run()

    assert db.session.query(Tag).filter_by(name="owned_tag").one_or_none() is None


def test_delete_tags_command_non_creator_non_admin_denied(
    session_with_tags: Session, mocker: MockerFixture
):
    """Regression test: DeleteTagsCommand.validate previously checked only
    that each named tag existed, letting any user with can_delete on Tag
    (default Gamma) bulk-delete tags -- and every association they carry --
    they neither created nor own.
    """
    from flask_appbuilder.security.sqla.models import User

    from superset.commands.tag.delete import DeleteTagsCommand
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.tags.models import Tag

    other = db.session.query(User).filter_by(username="other").one()

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=False
    )
    mocker.patch(
        "superset.security.SupersetSecurityManager.current_user",
        new_callable=PropertyMock,
        return_value=other,
    )

    with pytest.raises(TagInvalidError):
        DeleteTagsCommand(["owned_tag"]).run()

    # the tag must survive the denied deletion
    assert db.session.query(Tag).filter_by(name="owned_tag").one_or_none() is not None


def test_delete_tags_command_creatorless_tag_denied_without_current_user(
    session_with_tags: Session, mocker: MockerFixture
) -> None:
    """A tag with no recorded creator is admin-only: a missing current user
    must not match its missing creator."""
    from superset.commands.tag.delete import DeleteTagsCommand
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.tags.models import Tag, TagType

    db.session.add(Tag(name="creatorless_tag", type=TagType.custom))
    db.session.commit()
    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=False
    )
    mocker.patch(
        "superset.security.SupersetSecurityManager.current_user",
        new_callable=PropertyMock,
        return_value=None,
    )

    with pytest.raises(TagInvalidError):
        DeleteTagsCommand(["creatorless_tag"]).run()

    assert db.session.query(Tag).filter_by(name="creatorless_tag").count() == 1


def test_delete_tags_command_refuses_system_tag_even_for_admin(
    session_with_tags: Session, mocker: MockerFixture
):
    """System-generated tags (type:*, editor:*, favorited_by:*) are
    maintained by Superset itself and must not be deletable through the
    bulk route, regardless of the caller's role.
    """
    from superset.commands.tag.delete import DeleteTagsCommand
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.tags.models import Tag

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )

    with pytest.raises(TagInvalidError):
        DeleteTagsCommand(["type:some_type"]).run()

    assert (
        db.session.query(Tag).filter_by(name="type:some_type").one_or_none() is not None
    )


def test_delete_tags_command_refused_tag_reports_normalized_messages(
    session_with_tags: Session, mocker: MockerFixture
):
    """Regression test: DeleteTagsCommand.validate previously appended a
    plain CommandException (TagDeleteFailedError) into the TagInvalidError
    it raises, which crashed with AttributeError as soon as anything called
    .normalized_messages() on that TagInvalidError (as the single-object
    DELETE /api/v1/tag/<pk> route does). Every exception composited into
    TagInvalidError must be a ValidationError so normalized_messages() can
    aggregate it.
    """
    from superset.commands.tag.delete import DeleteTagsCommand
    from superset.commands.tag.exceptions import TagInvalidError

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )

    with pytest.raises(TagInvalidError) as excinfo:
        DeleteTagsCommand(["type:some_type"]).run()

    messages = excinfo.value.normalized_messages()
    assert "tags" in messages
    assert "system tag" in messages["tags"][0]


def test_delete_tags_command_not_found_reports_normalized_messages(
    session_with_tags: Session, mocker: MockerFixture
):
    """A nonexistent tag name is also composited into TagInvalidError; it
    must likewise support normalized_messages() without raising.
    """
    from superset.commands.tag.delete import DeleteTagsCommand
    from superset.commands.tag.exceptions import TagInvalidError

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )

    with pytest.raises(TagInvalidError) as excinfo:
        DeleteTagsCommand(["does_not_exist"]).run()

    messages = excinfo.value.normalized_messages()
    assert "tags" in messages
    assert "not found" in messages["tags"][0]


@pytest.fixture
def session_with_data(session: Session):
    from superset.models.core import Database
    from superset.models.sql_lab import SavedQuery
    from superset.tags.models import ObjectType, Tag, TaggedObject

    engine = session.get_bind()
    Tag.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="postgresql://")

    saved_query = SavedQuery(
        id=1, label="test_query", database=database, sql="select {{ unclosed"
    )

    tag = Tag(name="test_name", description="test_description")

    session.add(database)
    session.add(saved_query)
    session.add(tag)
    session.commit()

    session.add(
        TaggedObject(object_id=saved_query.id, object_type=ObjectType.query, tag=tag)
    )
    session.commit()

    return session


def test_delete_command_query_template_error_becomes_validation_error(
    session_with_data: Session, mocker: MockerFixture
):
    """Regression test: a Jinja ``TemplateError`` raised while authorizing a
    query must surface as ``TagInvalidError`` (422), not an opaque 500 -- and
    it must be composited as a ``ValidationError`` so ``normalized_messages()``
    (called by the single-object DELETE route) aggregates it instead of raising
    ``AttributeError``.

    ``raise_for_access`` is mocked directly so the test stays hermetic and does
    not depend on a live database to reach ``process_jinja_sql``.
    """
    from superset.commands.tag.delete import DeleteTaggedObjectCommand
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.models.sql_lab import SavedQuery
    from superset.tags.models import ObjectType

    query = session_with_data.query(SavedQuery).first()

    template_error_message = "unexpected end of template"
    mocker.patch(
        "superset.security.SupersetSecurityManager.raise_for_access",
        side_effect=TemplateSyntaxError(template_error_message, lineno=1),
    )

    with pytest.raises(TagInvalidError) as excinfo:
        DeleteTaggedObjectCommand(
            object_type=ObjectType.query,
            object_id=query.id,
            tag="test_name",
        ).validate()

    # Must aggregate via the public accessor (proves it is a ValidationError),
    # and the real template error text must be preserved for server-side debugging.
    messages = excinfo.value.normalized_messages()
    assert "tags" in messages
    assert template_error_message in " ".join(messages["tags"])


def test_delete_command_query_parse_error_becomes_validation_error(
    session_with_data: Session, mocker: MockerFixture
):
    """A ``SupersetParseError`` (unresolvable partition macro) raised from the
    same ``raise_for_access`` call is a ``SupersetErrorException`` sibling --
    not a ``TemplateError`` -- so it was previously uncaught and swallowed into
    a 500. It must be caught alongside ``TemplateError`` and surfaced as a 422.
    """
    from superset.commands.tag.delete import DeleteTaggedObjectCommand
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.exceptions import SupersetParseError
    from superset.models.sql_lab import SavedQuery
    from superset.tags.models import ObjectType

    query = session_with_data.query(SavedQuery).first()

    parse_error_message = "cannot statically determine table for partition macro"
    mocker.patch(
        "superset.security.SupersetSecurityManager.raise_for_access",
        side_effect=SupersetParseError(sql="SELECT 1", message=parse_error_message),
    )

    with pytest.raises(TagInvalidError) as excinfo:
        DeleteTaggedObjectCommand(
            object_type=ObjectType.query,
            object_id=query.id,
            tag="test_name",
        ).validate()

    messages = excinfo.value.normalized_messages()
    assert "tags" in messages
    assert parse_error_message in " ".join(messages["tags"])


@with_feature_flags(SOFT_DELETE=True)
def test_delete_command_refuses_archived_object(
    session_with_data: Session, mocker: MockerFixture
) -> None:
    """An archived object is hidden from normal lookups, so the access check
    cannot run on it. Removing its tag must be refused rather than allowed
    unchecked."""
    from superset.commands.tag.delete import DeleteTaggedObjectCommand
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.daos.tag import TagDAO
    from superset.models.dashboard import Dashboard
    from superset.tags.models import ObjectType, Tag, TaggedObject

    raise_for_access: MagicMock = mocker.patch(
        "superset.security.SupersetSecurityManager.raise_for_access"
    )
    tag: Tag = TagDAO.find_by_name("test_name")
    dashboard: Dashboard = Dashboard(
        dashboard_title="archived", deleted_at=datetime(2026, 1, 1)
    )
    db.session.add(dashboard)
    db.session.flush()
    db.session.add(
        TaggedObject(object_id=dashboard.id, object_type=ObjectType.dashboard, tag=tag)
    )
    db.session.commit()
    dashboard_id: int = dashboard.id

    with pytest.raises(TagInvalidError):
        DeleteTaggedObjectCommand(
            object_type=ObjectType.dashboard,
            object_id=dashboard_id,
            tag="test_name",
        ).run()

    raise_for_access.assert_not_called()
    assert (
        db.session.query(TaggedObject)
        .filter_by(object_type=ObjectType.dashboard, object_id=dashboard_id)
        .count()
        == 1
    )


@with_feature_flags(SOFT_DELETE=True)
def test_delete_command_removes_tag_on_missing_object(
    session_with_data: Session, mocker: MockerFixture
) -> None:
    """A row on an ID with no object behind it (not even an archived one) is
    stale. Removing it must be allowed, so an object created later with that
    ID does not inherit the tag."""
    from superset.commands.tag.delete import DeleteTaggedObjectCommand
    from superset.daos.tag import TagDAO
    from superset.tags.models import ObjectType, Tag, TaggedObject

    raise_for_access: MagicMock = mocker.patch(
        "superset.security.SupersetSecurityManager.raise_for_access"
    )
    tag: Tag = TagDAO.find_by_name("test_name")
    db.session.add(
        TaggedObject(object_id=9999, object_type=ObjectType.dashboard, tag=tag)
    )
    db.session.commit()

    DeleteTaggedObjectCommand(
        object_type=ObjectType.dashboard,
        object_id=9999,
        tag="test_name",
    ).run()

    raise_for_access.assert_not_called()
    assert (
        db.session.query(TaggedObject)
        .filter_by(object_type=ObjectType.dashboard, object_id=9999)
        .count()
        == 0
    )

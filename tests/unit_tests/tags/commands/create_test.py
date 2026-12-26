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
import copy
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db
from superset.utils.core import DatasourceType
from tests.unit_tests.conftest import with_feature_flags
from tests.unit_tests.tags.commands.conftest import as_user


@pytest.fixture
def session_with_data(session: Session):
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.models.sql_lab import SavedQuery

    engine = session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    slice_obj = Slice(
        id=1,
        datasource_id=1,
        datasource_type=DatasourceType.TABLE,
        datasource_name="tmp_perm_table",
        slice_name="slice_name",
    )

    database = Database(database_name="my_database", sqlalchemy_uri="postgresql://")

    [  # noqa: F841
        TableColumn(column_name="a", type="INTEGER"),
    ]

    saved_query = SavedQuery(
        label="test_query", database=database, sql="select * from foo"
    )

    dashboard_obj = Dashboard(
        id=100,
        dashboard_title="test_dashboard",
        slug="test_slug",
        slices=[],
        published=True,
    )

    session.add(slice_obj)
    session.add(database)
    session.add(saved_query)
    session.add(dashboard_obj)
    session.commit()
    return session


def test_create_command_success(session_with_data: Session, mocker: MockerFixture):
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.models.sql_lab import SavedQuery
    from superset.tags.models import ObjectType, Tag, TaggedObject

    # Define a list of objects to tag
    query = db.session.query(SavedQuery).first()
    chart = db.session.query(Slice).first()
    dashboard = db.session.query(Dashboard).first()

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )
    mocker.patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart)
    mocker.patch("superset.daos.query.SavedQueryDAO.find_by_id", return_value=query)

    objects_to_tag = [
        (ObjectType.query, query.id),
        (ObjectType.chart, chart.id),
        (ObjectType.dashboard, dashboard.id),
    ]

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "test_tag", "objects_to_tag": objects_to_tag}
    ).run()

    # Scope to the tag under test: with TAGGING_SYSTEM on, saving the fixture's
    # assets also mints implicit `type:` tags, so a global count is unstable.
    tag = db.session.query(Tag).filter_by(name="test_tag").one()
    assert len(db.session.query(TaggedObject).filter_by(tag_id=tag.id).all()) == len(
        objects_to_tag
    )
    for object_type, object_id in objects_to_tag:
        assert (
            db.session.query(TaggedObject)
            .filter(
                TaggedObject.tag_id == tag.id,
                TaggedObject.object_type == object_type,
                TaggedObject.object_id == object_id,
            )
            .one_or_none()
            is not None
        )


def test_validate_object_access_query_malformed_jinja(
    session_with_data: Session, mocker: MockerFixture
):
    """A saved query whose Jinja-templated SQL fails to parse during access
    checks must surface as a validation error, not an unhandled
    ``jinja2.TemplateError`` escaping as a 500.

    When ``raise_for_access(query=...)`` authorizes a saved query via
    per-table permissions it parses the query's Jinja SQL (e.g. an unclosed
    ``{% if %}`` block raises ``TemplateSyntaxError``). Mock that call to raise
    the ``TemplateError`` directly so the test stays hermetic and does not open
    a live DB connection to introspect table-level perms.
    """
    from jinja2.exceptions import TemplateError

    from superset.commands.tag.create import CreateCustomTagCommand
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.models.sql_lab import SavedQuery
    from superset.tags.models import ObjectType

    query = db.session.query(SavedQuery).first()

    mocker.patch("superset.commands.tag.create.to_object_model", return_value=query)
    mocker.patch(
        "superset.commands.tag.create.security_manager.raise_for_access",
        side_effect=TemplateError("unclosed {% if %}"),
    )

    command = CreateCustomTagCommand(ObjectType.query, query.id, ["tag"])

    with pytest.raises(TagInvalidError):
        command.validate()


def test_validate_object_access_query_unresolvable_partition_macro(
    session_with_data: Session, mocker: MockerFixture
):
    """A saved query whose partition macro cannot be resolved statically raises
    ``SupersetParseError`` during access checks. Like ``TemplateError``, it is a
    sibling of ``SupersetSecurityException`` under ``SupersetErrorException`` and
    would otherwise escape as an unhandled 500, so it must also surface as a
    validation error.

    Mock ``raise_for_access`` to raise the error directly so the test stays
    hermetic and does not open a live DB connection to introspect table perms.
    """
    from superset.commands.tag.create import CreateCustomTagCommand
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.exceptions import SupersetParseError
    from superset.models.sql_lab import SavedQuery
    from superset.tags.models import ObjectType

    query = db.session.query(SavedQuery).first()

    mocker.patch("superset.commands.tag.create.to_object_model", return_value=query)
    mocker.patch(
        "superset.commands.tag.create.security_manager.raise_for_access",
        side_effect=SupersetParseError(
            sql="select * from {{ latest_partition('foo') }}",
            message="Unresolvable partition macro",
        ),
    )

    command = CreateCustomTagCommand(ObjectType.query, query.id, ["tag"])

    with pytest.raises(TagInvalidError):
        command.validate()


def test_create_command_success_clear(
    session_with_data: Session, mocker: MockerFixture
):
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.models.sql_lab import SavedQuery
    from superset.tags.models import ObjectType, Tag, TaggedObject

    # Define a list of objects to tag
    query = db.session.query(SavedQuery).first()
    chart = db.session.query(Slice).first()
    dashboard = db.session.query(Dashboard).first()

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )
    mocker.patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart)
    mocker.patch("superset.daos.query.SavedQueryDAO.find_by_id", return_value=query)

    objects_to_tag = [
        (ObjectType.query, query.id),
        (ObjectType.chart, chart.id),
        (ObjectType.dashboard, dashboard.id),
    ]

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "test_tag", "objects_to_tag": objects_to_tag}
    ).run()
    tag = db.session.query(Tag).filter_by(name="test_tag").one()
    assert len(db.session.query(TaggedObject).filter_by(tag_id=tag.id).all()) == len(
        objects_to_tag
    )

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "test_tag", "objects_to_tag": []}
    ).run()

    assert len(db.session.query(TaggedObject).filter_by(tag_id=tag.id).all()) == 0


def _deny_access(mocker: MockerFixture) -> tuple[MagicMock, MagicMock]:
    """Make every access check fail, as for a user with tag write permission
    but no access to the target object."""
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=False
    )
    raise_for_access: MagicMock = mocker.patch(
        "superset.commands.tag.create.security_manager.raise_for_access",
        side_effect=SupersetSecurityException(
            SupersetError(
                message="denied",
                error_type=SupersetErrorType.DASHBOARD_SECURITY_ACCESS_ERROR,
                level=ErrorLevel.ERROR,
            )
        ),
    )
    can_modify: MagicMock = mocker.patch(
        "superset.commands.tag.create.current_user_can_modify_object",
        return_value=False,
    )
    return raise_for_access, can_modify


def _archive_dashboard() -> int:
    from superset.models.dashboard import Dashboard

    dashboard: Dashboard = db.session.query(Dashboard).filter_by(id=100).one()
    dashboard.deleted_at = datetime(2026, 1, 1)
    db.session.commit()
    return dashboard.id


def _tagged_object_count(object_id: int) -> int:
    from superset.tags.models import ObjectType, Tag, TaggedObject

    return (
        db.session.query(TaggedObject)
        .join(Tag)
        .filter(
            Tag.name == "test_tag",
            TaggedObject.object_type == ObjectType.dashboard,
            TaggedObject.object_id == object_id,
        )
        .count()
    )


@with_feature_flags(SOFT_DELETE=True)
def test_create_custom_tag_refuses_archived_object(
    session_with_data: Session, mocker: MockerFixture
) -> None:
    """Archived objects are hidden from normal lookups; tagging one must be
    refused rather than skipping the access check."""
    from superset.commands.tag.create import CreateCustomTagCommand
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.tags.models import ObjectType

    raise_for_access, _ = _deny_access(mocker)
    dashboard_id: int = _archive_dashboard()

    with pytest.raises(TagInvalidError):
        CreateCustomTagCommand(ObjectType.dashboard, dashboard_id, ["test_tag"]).run()

    raise_for_access.assert_not_called()
    assert _tagged_object_count(dashboard_id) == 0


def test_create_custom_tag_refuses_nonexistent_object(
    session_with_data: Session, mocker: MockerFixture
) -> None:
    """Tagging an ID with no object behind it must be refused, so a tag cannot
    be pre-attached to an object created later with that ID."""
    from superset.commands.tag.create import CreateCustomTagCommand
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.tags.models import ObjectType

    raise_for_access, _ = _deny_access(mocker)

    with pytest.raises(TagInvalidError):
        CreateCustomTagCommand(ObjectType.dashboard, 9999, ["test_tag"]).run()

    raise_for_access.assert_not_called()
    assert _tagged_object_count(9999) == 0


@pytest.mark.parametrize("object_id", [100, 9999], ids=["archived", "nonexistent"])
@with_feature_flags(SOFT_DELETE=True)
def test_create_with_relationships_skips_archived_or_missing_object(
    session_with_data: Session, mocker: MockerFixture, object_id: int
) -> None:
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.tags.models import ObjectType

    _, can_modify = _deny_access(mocker)
    _archive_dashboard()

    _, skipped = CreateCustomTagWithRelationshipsCommand(
        data={
            "name": "test_tag",
            "objects_to_tag": [(ObjectType.dashboard.name, object_id)],
        },
        bulk_create=True,
    ).run()

    can_modify.assert_not_called()
    assert skipped == {(ObjectType.dashboard.name, object_id)}
    assert _tagged_object_count(object_id) == 0


@pytest.mark.parametrize("resubmit", [True, False], ids=["resubmitted", "omitted"])
@with_feature_flags(SOFT_DELETE=True)
def test_create_with_relationships_keeps_existing_archived_association(
    session_with_data: Session, mocker: MockerFixture, resubmit: bool
) -> None:
    """Saving a tag keeps an association it already has with an archived
    object, whether or not the request lists it: the object is hidden, so the
    access check cannot run, and restoring the object brings its tags back."""
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.daos.tag import TagDAO
    from superset.tags.models import ObjectType

    TagDAO.create_custom_tagged_objects(ObjectType.dashboard, 100, ["test_tag"])
    db.session.commit()
    # Even a user who could modify any object must not drop a hidden
    # object's association: there is no object to check.
    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object", return_value=True
    )
    _deny_access(mocker)
    _archive_dashboard()
    objects_to_tag: list[tuple[str, int]] = (
        [(ObjectType.dashboard.name, 100)] if resubmit else []
    )

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "test_tag", "objects_to_tag": objects_to_tag},
    ).run()

    assert _tagged_object_count(100) == 1


@with_feature_flags(SOFT_DELETE=True)
def test_bulk_create_does_not_reveal_archived_object_tags(
    session_with_data: Session, mocker: MockerFixture
) -> None:
    """A user who cannot see an archived object must not learn which tags it
    carries: whether or not it already has the tag, bulk create reports it as
    skipped and never as tagged."""
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.daos.tag import TagDAO
    from superset.tags.models import ObjectType

    TagDAO.create_custom_tagged_objects(ObjectType.dashboard, 100, ["test_tag"])
    db.session.commit()
    _deny_access(mocker)
    _archive_dashboard()
    hidden: tuple[str, int] = (ObjectType.dashboard.name, 100)

    tagged, skipped = CreateCustomTagWithRelationshipsCommand(
        data={"name": "test_tag", "objects_to_tag": [hidden]},
        bulk_create=True,
    ).run()

    assert hidden not in tagged
    assert skipped == {hidden}
    # The hidden association itself is kept, so a restore brings it back.
    assert _tagged_object_count(100) == 1


@pytest.mark.parametrize("resubmit", [True, False], ids=["resubmitted", "omitted"])
def test_create_with_relationships_drops_association_on_missing_object(
    session_with_data: Session, mocker: MockerFixture, resubmit: bool
) -> None:
    """A row on an ID with no object behind it (not even an archived one) is
    stale. Saving the tag drops it, so an object created later with that ID
    does not inherit the tag."""
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.daos.tag import TagDAO
    from superset.tags.models import ObjectType

    TagDAO.create_custom_tagged_objects(ObjectType.dashboard, 9999, ["test_tag"])
    db.session.commit()
    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object", return_value=True
    )
    _deny_access(mocker)
    objects_to_tag: list[tuple[str, int]] = (
        [(ObjectType.dashboard.name, 9999)] if resubmit else []
    )

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "test_tag", "objects_to_tag": objects_to_tag},
    ).run()

    assert _tagged_object_count(9999) == 0


@pytest.mark.parametrize("bulk_create", [False, True])
@pytest.mark.parametrize(
    "data",
    [
        {"name": "owned_tag", "description": "changed"},
        {"name": "owned_tag", "description": None},
        {"name": "owned_tag"},
    ],
)
def test_create_with_relationships_keeps_existing_description_for_non_creator(
    session_with_owned_tags: Session,
    mocker: MockerFixture,
    bulk_create: bool,
    data: dict[str, str | None],
) -> None:
    """Creating a tag whose name already exists reuses that tag. Its
    description follows the update rule: only an admin or the tag's creator
    changes it, on both the single and the bulk create path."""
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.tags.models import Tag

    as_user(mocker, "other")

    CreateCustomTagWithRelationshipsCommand(data=data, bulk_create=bulk_create).run()

    db.session.expire_all()
    assert db.session.query(Tag).filter_by(name="owned_tag").one().description == (
        "owned"
    )


def test_create_with_relationships_keeps_creatorless_description_for_non_admin(
    session_with_owned_tags: Session, mocker: MockerFixture
) -> None:
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.tags.models import Tag

    as_user(mocker, "other")

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "creatorless_tag", "description": "changed"}
    ).run()

    db.session.expire_all()
    tag = db.session.query(Tag).filter_by(name="creatorless_tag").one()
    assert tag.description == "kept"


def test_create_with_relationships_non_creator_can_still_tag_own_objects(
    session_with_owned_tags: Session, mocker: MockerFixture
) -> None:
    """Associations keep going through the per-object check, whoever created
    the tag."""
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.models.slice import Slice
    from superset.tags.models import ObjectType, Tag, TaggedObject

    as_user(mocker, "other")
    chart = db.session.query(Slice).first()
    mocker.patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart)
    mocker.patch(
        "superset.commands.tag.create.current_user_can_modify_object",
        return_value=True,
    )

    CreateCustomTagWithRelationshipsCommand(
        data={
            "name": "owned_tag",
            "description": "changed",
            "objects_to_tag": [(ObjectType.chart, chart.id)],
        }
    ).run()

    db.session.expire_all()
    tag = db.session.query(Tag).filter_by(name="owned_tag").one()
    assert tag.description == "owned"
    assert [
        (obj.object_type, obj.object_id)
        for obj in db.session.query(TaggedObject).filter_by(tag_id=tag.id).all()
    ] == [(ObjectType.chart, chart.id)]


@pytest.mark.parametrize(("username", "is_admin"), [("owner", False), ("other", True)])
def test_create_with_relationships_creator_or_admin_sets_description(
    session_with_owned_tags: Session,
    mocker: MockerFixture,
    username: str,
    is_admin: bool,
) -> None:
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.tags.models import Tag

    as_user(mocker, username, is_admin=is_admin)

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "owned_tag", "description": "changed"}
    ).run()

    db.session.expire_all()
    assert db.session.query(Tag).filter_by(name="owned_tag").one().description == (
        "changed"
    )


def test_create_with_relationships_new_tag_gets_description(
    session_with_owned_tags: Session, mocker: MockerFixture
) -> None:
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.tags.models import Tag

    as_user(mocker, "other")

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "brand_new_tag", "description": "fresh"}
    ).run()

    db.session.expire_all()
    assert db.session.query(Tag).filter_by(name="brand_new_tag").one().description == (
        "fresh"
    )


@pytest.mark.parametrize("bulk_create", [False, True])
def test_create_with_relationships_checks_creator_when_tag_appears_after_lookup(
    session_with_owned_tags: Session, mocker: MockerFixture, bulk_create: bool
) -> None:
    """Whether the tag is new comes from the get-or-create step itself, not
    from a lookup made before it: a tag another request created in between
    is an existing tag, and its description follows the creator rule."""
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.tags.models import Tag

    as_user(mocker, "other")
    # A lookup that ran before the other request's insert sees no tag.
    stale_lookup = mocker.patch(
        "superset.daos.tag.TagDAO.find_by_name", return_value=None
    )

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "owned_tag", "description": "changed"},
        bulk_create=bulk_create,
    ).run()

    mocker.stop(stale_lookup)
    db.session.expire_all()
    assert db.session.query(Tag).filter_by(name="owned_tag").one().description == (
        "owned"
    )


@pytest.mark.parametrize("bulk_create", [False, True])
@pytest.mark.parametrize(("username", "is_admin"), [("owner", False), ("other", True)])
def test_create_with_relationships_keeps_description_when_none_is_sent(
    session_with_owned_tags: Session,
    mocker: MockerFixture,
    username: str,
    is_admin: bool,
    bulk_create: bool,
) -> None:
    """Reusing a tag without sending a description (the bulk tag modal sends
    only a name and objects) leaves the description alone, for an admin and
    the tag's creator too."""
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.tags.models import Tag

    as_user(mocker, username, is_admin=is_admin)

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "owned_tag"}, bulk_create=bulk_create
    ).run()

    db.session.expire_all()
    assert db.session.query(Tag).filter_by(name="owned_tag").one().description == (
        "owned"
    )


@pytest.mark.parametrize(("username", "is_admin"), [("owner", False), ("other", True)])
def test_create_with_relationships_creator_or_admin_can_clear_description(
    session_with_owned_tags: Session,
    mocker: MockerFixture,
    username: str,
    is_admin: bool,
) -> None:
    """An explicit null is a description that was sent, so it still clears."""
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.tags.models import Tag

    as_user(mocker, username, is_admin=is_admin)

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "owned_tag", "description": None}
    ).run()

    db.session.expire_all()
    assert db.session.query(Tag).filter_by(name="owned_tag").one().description is None


def test_create_with_relationships_database_error_is_logged(
    session_with_owned_tags: Session,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from sqlalchemy.exc import SQLAlchemyError

    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.commands.tag.exceptions import TagCreateFailedError

    as_user(mocker, "owner")
    mocker.patch(
        "superset.commands.tag.create.TagDAO.create_tag_relationship",
        side_effect=SQLAlchemyError("boom"),
    )

    with pytest.raises(TagCreateFailedError):
        CreateCustomTagWithRelationshipsCommand(data={"name": "owned_tag"}).run()

    assert "boom" in caplog.text


def test_create_with_relationships_validate_does_not_mutate_command_state(
    session_with_data: Session, mocker: MockerFixture
) -> None:
    """Filtering out a dashboard must leave the original request intact."""
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.tags.models import ObjectType

    mocker.patch(
        "superset.commands.tag.create.current_user_can_modify_object",
        return_value=False,
    )
    objects_to_tag: list[tuple[str, int]] = [(ObjectType.dashboard.name, 100)]
    command = CreateCustomTagWithRelationshipsCommand(
        data={"name": "test_tag", "objects_to_tag": objects_to_tag},
    )
    state_before = copy.deepcopy(vars(command))

    command.validate()

    assert vars(command) == state_before
    assert command._properties["objects_to_tag"] == [(ObjectType.dashboard.name, 100)]

    tagged, skipped = command.run()
    assert tagged == set()
    assert skipped == {(ObjectType.dashboard.name, 100)}

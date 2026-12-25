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
from unittest.mock import MagicMock, PropertyMock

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
    from superset.tags.models import Tag

    engine = session.get_bind()
    Tag.metadata.create_all(engine)  # pylint: disable=no-member

    slice_obj = Slice(
        id=1,
        datasource_id=1,
        datasource_type=DatasourceType.TABLE,
        datasource_name="tmp_perm_table",
        slice_name="slice_name",
    )

    database = Database(database_name="my_database", sqlalchemy_uri="postgresql://")

    columns = [
        TableColumn(column_name="a", type="INTEGER"),
    ]

    SqlaTable(  # noqa: F841
        table_name="my_sqla_table",
        columns=columns,
        metrics=[],
        database=database,
    )

    dashboard_obj = Dashboard(
        id=100,
        dashboard_title="test_dashboard",
        slug="test_slug",
        slices=[],
        published=True,
    )

    SavedQuery(  # noqa: F841
        label="test_query", database=database, sql="select * from foo"
    )

    tag = Tag(name="test_name", description="test_description")

    session.add(slice_obj)
    session.add(dashboard_obj)
    session.add(tag)
    session.commit()
    return session


def _make_creator(mocker: MockerFixture, tag) -> None:
    """Make the current user the creator of ``tag``."""
    from flask_appbuilder.security.sqla.models import User

    creator = User(
        first_name="creator",
        last_name="creator",
        username="creator",
        email="creator@x.com",
    )
    db.session.add(creator)
    db.session.flush()
    tag.created_by = creator
    tag.created_by_fk = creator.id
    db.session.commit()
    mocker.patch(
        "superset.security.SupersetSecurityManager.current_user",
        new_callable=PropertyMock,
        return_value=creator,
    )


def test_update_command_success(session_with_data: Session, mocker: MockerFixture):
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO
    from superset.models.dashboard import Dashboard
    from superset.tags.models import ObjectType, TaggedObject

    dashboard = db.session.query(Dashboard).first()
    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )
    mocker.patch(
        "superset.daos.dashboard.DashboardDAO.find_by_id", return_value=dashboard
    )

    objects_to_tag = [
        (ObjectType.dashboard, dashboard.id),
    ]

    tag_to_update = TagDAO.find_by_name("test_name")
    UpdateTagCommand(  # noqa: F841
        tag_to_update.id,
        {
            "name": "new_name",
            "description": "new_description",
            "objects_to_tag": objects_to_tag,
        },
    ).run()

    updated_tag = TagDAO.find_by_name("new_name")
    assert updated_tag is not None
    assert updated_tag.description == "new_description"
    # Scope to the tag under test: with TAGGING_SYSTEM on, saving the fixture's
    # assets also mints implicit `type:` tags, so a global count is unstable.
    assert len(
        db.session.query(TaggedObject).filter_by(tag_id=updated_tag.id).all()
    ) == len(objects_to_tag)


def test_update_command_success_duplicates(
    session_with_data: Session, mocker: MockerFixture
):
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.tags.models import ObjectType, TaggedObject

    dashboard = db.session.query(Dashboard).first()
    chart = db.session.query(Slice).first()

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )
    mocker.patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart)
    mocker.patch(
        "superset.daos.dashboard.DashboardDAO.find_by_id", return_value=dashboard
    )

    objects_to_tag = [
        (ObjectType.dashboard, dashboard.id),
    ]

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "test_tag", "objects_to_tag": objects_to_tag}
    ).run()

    tag_to_update = TagDAO.find_by_name("test_tag")

    objects_to_tag = [
        (ObjectType.chart, chart.id),
    ]
    changed_model = UpdateTagCommand(
        tag_to_update.id,
        {
            "name": "new_name",
            "description": "new_description",
            "objects_to_tag": objects_to_tag,
        },
    ).run()

    updated_tag = TagDAO.find_by_name("new_name")
    assert updated_tag is not None
    assert updated_tag.description == "new_description"
    assert len(
        db.session.query(TaggedObject).filter_by(tag_id=updated_tag.id).all()
    ) == len(objects_to_tag)
    assert changed_model.objects[0].object_id == chart.id


def test_update_command_failed_validation(
    session_with_data: Session, mocker: MockerFixture
):
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.tags.models import ObjectType

    dashboard = db.session.query(Dashboard).first()
    chart = db.session.query(Slice).first()
    objects_to_tag = [
        (ObjectType.chart, chart.id),
    ]

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )
    mocker.patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart)
    mocker.patch(
        "superset.daos.dashboard.DashboardDAO.find_by_id", return_value=dashboard
    )

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "test_tag", "objects_to_tag": objects_to_tag}
    ).run()

    tag_to_update = TagDAO.find_by_name("test_tag")

    objects_to_tag = [
        (0, dashboard.id),  # type: ignore
    ]

    with pytest.raises(TagInvalidError) as excinfo:
        UpdateTagCommand(
            tag_to_update.id,
            {
                "name": "new_name",
                "description": "new_description",
                "objects_to_tag": objects_to_tag,
            },
        ).run()

    # The error names the bad value, so the API's 422 body is not empty.
    assert excinfo.value.normalized_messages() == {
        "objects_to_tag": ["invalid object type 0"]
    }


def test_update_command_names_every_invalid_object_type(
    session_with_owned_tags: Session, mocker: MockerFixture
) -> None:
    """Several bad object types are all named in the error, not just the
    last one."""
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO

    as_user(mocker, "owner")
    tag = TagDAO.find_by_name("owned_tag")

    with pytest.raises(TagInvalidError) as excinfo:
        UpdateTagCommand(
            tag.id,
            {
                "name": "owned_tag",
                "objects_to_tag": [("bogus", 1), ("also_bogus", 2)],
            },
        ).run()

    assert excinfo.value.normalized_messages() == {
        "objects_to_tag": [
            "invalid object type bogus",
            "invalid object type also_bogus",
        ]
    }


def test_update_command_remove_all_tagged_objects(
    session_with_data: Session, mocker: MockerFixture
):
    """Test that removing all tagged objects from a tag works correctly.

    This is a regression test for GitHub issue #36074 where bulk untagging
    (removing all objects from a tag) caused a SQLAlchemy error because
    the tag's 'objects' relationship still held references to deleted
    TaggedObject instances.
    """
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.tags.models import ObjectType, TaggedObject

    dashboard = db.session.query(Dashboard).first()
    chart = db.session.query(Slice).first()

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )
    mocker.patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart)
    mocker.patch(
        "superset.daos.dashboard.DashboardDAO.find_by_id", return_value=dashboard
    )

    # Create a tag with multiple objects
    objects_to_tag = [
        (ObjectType.dashboard, dashboard.id),
        (ObjectType.chart, chart.id),
    ]

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "test_tag", "objects_to_tag": objects_to_tag}
    ).run()

    tag_to_update = TagDAO.find_by_name("test_tag")
    assert len(tag_to_update.objects) == 2

    # Remove all tagged objects by passing an empty list
    # This should not raise a SQLAlchemy error about deleted instances
    updated_tag = UpdateTagCommand(
        tag_to_update.id,
        {
            "name": "test_tag",
            "description": "updated description",
            "objects_to_tag": [],
        },
    ).run()

    assert updated_tag is not None
    assert updated_tag.description == "updated description"
    # Verify all tagged objects were removed
    assert (
        len(db.session.query(TaggedObject).filter_by(tag_id=updated_tag.id).all()) == 0
    )


def test_update_command_skips_removal_of_inaccessible_objects(
    session_with_data: Session, mocker: MockerFixture
):
    """Associations on objects the user cannot modify must survive an update.

    Regression test: the deletion branch of ``create_tag_relationship``
    removed every association absent from the submitted set with no
    per-object check, so a low-privilege user could strip a tag from
    objects they are not allowed to modify (or from every object, by
    sending an empty ``objects_to_tag``).
    """
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.tags.models import ObjectType, TaggedObject

    dashboard = db.session.query(Dashboard).first()
    chart = db.session.query(Slice).first()

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )
    mocker.patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart)
    mocker.patch(
        "superset.daos.dashboard.DashboardDAO.find_by_id", return_value=dashboard
    )

    # An admin tags both a dashboard and a chart
    CreateCustomTagWithRelationshipsCommand(
        data={
            "name": "test_tag",
            "objects_to_tag": [
                (ObjectType.dashboard, dashboard.id),
                (ObjectType.chart, chart.id),
            ],
        }
    ).run()

    tag = TagDAO.find_by_name("test_tag")
    assert len(tag.objects) == 2

    # A non-admin who may modify the chart but not the dashboard submits
    # only the chart: the dashboard association must not be deleted.
    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=False
    )
    # The non-admin is the tag's creator, so the update itself is allowed.
    _make_creator(mocker, tag)

    def can_modify(model):
        return isinstance(model, Slice)

    mocker.patch(
        "superset.commands.tag.update.current_user_can_modify_object",
        side_effect=can_modify,
    )
    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object",
        side_effect=can_modify,
    )

    UpdateTagCommand(
        tag.id,
        {
            "name": "test_tag",
            "description": "test_description",
            "objects_to_tag": [(ObjectType.chart, chart.id)],
        },
    ).run()

    remaining = {
        (obj.object_type, obj.object_id)
        for obj in db.session.query(TaggedObject).filter_by(tag_id=tag.id).all()
    }
    assert (ObjectType.dashboard, dashboard.id) in remaining
    assert (ObjectType.chart, chart.id) in remaining


def test_update_command_empty_objects_to_tag_only_removes_accessible(
    session_with_data: Session, mocker: MockerFixture
):
    """An empty/omitted objects_to_tag must not mass-delete every association.

    A PUT with no objects_to_tag used to be treated as "delete every current
    association" with zero per-object check. Now each deletion is
    access-checked, so objects the caller cannot modify keep their
    association.
    """
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.tags.models import ObjectType, TaggedObject

    dashboard = db.session.query(Dashboard).first()
    chart = db.session.query(Slice).first()

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )
    mocker.patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart)
    mocker.patch(
        "superset.daos.dashboard.DashboardDAO.find_by_id", return_value=dashboard
    )

    CreateCustomTagWithRelationshipsCommand(
        data={
            "name": "test_tag",
            "objects_to_tag": [
                (ObjectType.dashboard, dashboard.id),
                (ObjectType.chart, chart.id),
            ],
        }
    ).run()

    tag = TagDAO.find_by_name("test_tag")
    assert len(tag.objects) == 2

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=False
    )
    # The non-admin is the tag's creator, so the update itself is allowed.
    _make_creator(mocker, tag)

    def can_modify(model):
        return isinstance(model, Slice)

    mocker.patch(
        "superset.commands.tag.update.current_user_can_modify_object",
        side_effect=can_modify,
    )
    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object",
        side_effect=can_modify,
    )

    UpdateTagCommand(
        tag.id,
        {
            "name": "test_tag",
            "description": "test_description",
            "objects_to_tag": [],
        },
    ).run()

    remaining = {
        (obj.object_type, obj.object_id)
        for obj in db.session.query(TaggedObject).filter_by(tag_id=tag.id).all()
    }
    assert (ObjectType.dashboard, dashboard.id) in remaining
    assert (ObjectType.chart, chart.id) not in remaining


@pytest.mark.parametrize("already_tagged", [False, True])
@with_feature_flags(SOFT_DELETE=True)
def test_update_command_archived_object(
    session_with_data: Session, mocker: MockerFixture, already_tagged: bool
) -> None:
    """An archived object is hidden from normal lookups, so the access check
    cannot run on it. Updating a tag must not start a new association with
    it, but must keep one that already exists."""
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO
    from superset.models.dashboard import Dashboard
    from superset.tags.models import ObjectType, Tag, TaggedObject

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )
    can_modify: MagicMock = mocker.patch(
        "superset.commands.tag.update.current_user_can_modify_object",
        return_value=False,
    )
    tag: Tag = TagDAO.find_by_name("test_name")
    dashboard: Dashboard = db.session.query(Dashboard).filter_by(id=100).one()
    if already_tagged:
        db.session.add(
            TaggedObject(
                object_id=dashboard.id, object_type=ObjectType.dashboard, tag=tag
            )
        )
    dashboard.deleted_at = datetime(2026, 1, 1)
    db.session.commit()

    UpdateTagCommand(
        tag.id,
        {
            "name": "test_name",
            "description": "test_description",
            "objects_to_tag": [(ObjectType.dashboard.name, 100)],
        },
    ).run()

    can_modify.assert_not_called()
    remaining: set[tuple[ObjectType, int]] = {
        (obj.object_type, obj.object_id)
        for obj in db.session.query(TaggedObject).filter_by(tag_id=tag.id).all()
    }
    assert ((ObjectType.dashboard, 100) in remaining) is already_tagged


def test_update_command_drops_association_on_missing_object(
    session_with_data: Session, mocker: MockerFixture
) -> None:
    """A row on an ID with no object behind it (not even an archived one) is
    stale. Updating the tag drops it even when the request lists it, so an
    object created later with that ID does not inherit the tag."""
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO
    from superset.tags.models import ObjectType, Tag, TaggedObject

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )
    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object", return_value=True
    )
    tag: Tag = TagDAO.find_by_name("test_name")
    db.session.add(
        TaggedObject(object_id=9999, object_type=ObjectType.dashboard, tag=tag)
    )
    db.session.commit()

    UpdateTagCommand(
        tag.id,
        {
            "name": "test_name",
            "description": "test_description",
            "objects_to_tag": [(ObjectType.dashboard.name, 9999)],
        },
    ).run()

    assert (
        db.session.query(TaggedObject)
        .filter_by(object_type=ObjectType.dashboard, object_id=9999)
        .count()
        == 0
    )


def test_update_command_creator_can_update_own_tag(
    session_with_owned_tags: Session, mocker: MockerFixture
):
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO

    as_user(mocker, "owner")
    tag = TagDAO.find_by_name("owned_tag")

    UpdateTagCommand(tag.id, {"name": "renamed", "description": "new"}).run()

    renamed = TagDAO.find_by_name("renamed")
    assert renamed is not None
    assert renamed.description == "new"


def test_update_command_admin_can_update_any_custom_tag(
    session_with_owned_tags: Session, mocker: MockerFixture
):
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO

    as_user(mocker, "other", is_admin=True)
    tag = TagDAO.find_by_name("owned_tag")

    UpdateTagCommand(tag.id, {"name": "renamed", "description": "new"}).run()

    assert TagDAO.find_by_name("renamed") is not None


def test_update_command_non_creator_non_admin_denied(
    session_with_owned_tags: Session, mocker: MockerFixture
):
    """Updating a tag follows the same rule as deleting it: only an admin or
    the tag's creator may change it."""
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO

    as_user(mocker, "other")
    tag = TagDAO.find_by_name("owned_tag")

    with pytest.raises(TagInvalidError) as excinfo:
        UpdateTagCommand(tag.id, {"name": "renamed", "description": "new"}).run()

    assert "tags" in excinfo.value.normalized_messages()
    db.session.expire_all()
    unchanged = TagDAO.find_by_name("owned_tag")
    assert unchanged is not None
    assert unchanged.description == "owned"
    assert TagDAO.find_by_name("renamed") is None


def test_update_command_creatorless_tag_non_admin_denied(
    session_with_owned_tags: Session, mocker: MockerFixture
) -> None:
    """A custom tag with no recorded creator can only be changed by an admin."""
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO

    as_user(mocker, "other")
    tag = TagDAO.find_by_name("test_name")
    assert tag.created_by is None

    with pytest.raises(TagInvalidError) as excinfo:
        UpdateTagCommand(tag.id, {"name": "renamed", "description": "new"}).run()

    assert excinfo.value.normalized_messages() == {
        "tags": ["Access denied to tag test_name"]
    }
    db.session.expire_all()
    unchanged = TagDAO.find_by_name("test_name")
    assert unchanged is not None
    assert unchanged.description == "test_description"
    assert TagDAO.find_by_name("renamed") is None


def test_update_command_creatorless_tag_denied_without_current_user(
    session_with_owned_tags: Session, mocker: MockerFixture
) -> None:
    """With no current user, a tag with no recorded creator is still refused:
    an empty creator never matches an empty current user."""
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=False
    )
    mocker.patch(
        "superset.security.SupersetSecurityManager.current_user",
        new_callable=PropertyMock,
        return_value=None,
    )
    tag = TagDAO.find_by_name("test_name")
    assert tag.created_by is None

    with pytest.raises(TagInvalidError) as excinfo:
        UpdateTagCommand(tag.id, {"name": "renamed", "description": "new"}).run()

    assert excinfo.value.normalized_messages() == {
        "tags": ["Access denied to tag test_name"]
    }
    db.session.expire_all()
    assert TagDAO.find_by_name("renamed") is None


def test_update_command_creatorless_tag_admin_allowed(
    session_with_owned_tags: Session, mocker: MockerFixture
) -> None:
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO

    as_user(mocker, "other", is_admin=True)
    tag = TagDAO.find_by_name("test_name")
    assert tag.created_by is None

    UpdateTagCommand(tag.id, {"name": "renamed", "description": "new"}).run()

    assert TagDAO.find_by_name("renamed") is not None


def test_update_command_refuses_system_tag_even_for_admin(
    session_with_owned_tags: Session, mocker: MockerFixture
):
    """System tags (type:*, editor:*, favorited_by:*) are maintained by
    Superset, so they cannot be renamed through the update command, matching
    DeleteTagsCommand."""
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO

    as_user(mocker, "owner", is_admin=True)
    tag = TagDAO.find_by_name("type:some_type")

    with pytest.raises(TagInvalidError) as excinfo:
        UpdateTagCommand(tag.id, {"name": "renamed", "description": "x"}).run()

    assert "system tag" in excinfo.value.normalized_messages()["tags"][0]
    db.session.expire_all()
    assert TagDAO.find_by_name("type:some_type") is not None
    assert TagDAO.find_by_name("renamed") is None


@pytest.mark.parametrize(
    "details",
    [
        {"name": "owned_tag", "description": "owned"},
        {"name": "owned_tag"},
    ],
)
def test_update_command_non_creator_can_edit_associations(
    session_with_owned_tags: Session, mocker: MockerFixture, details: dict[str, str]
):
    """Only a tag's name and description are tied to its creator. A user who
    resubmits them unchanged (as the Edit Tag modal does) can still add and
    remove their own objects, which go through the per-object check."""
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.tags.models import ObjectType, TaggedObject

    dashboard = db.session.query(Dashboard).first()
    chart = db.session.query(Slice).first()
    tag = TagDAO.find_by_name("owned_tag")
    db.session.add(
        TaggedObject(object_id=dashboard.id, object_type=ObjectType.dashboard, tag=tag)
    )
    db.session.commit()

    as_user(mocker, "other")
    mocker.patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart)
    mocker.patch(
        "superset.daos.dashboard.DashboardDAO.find_by_id", return_value=dashboard
    )

    def can_modify(model):
        return isinstance(model, Slice)

    mocker.patch(
        "superset.commands.tag.update.current_user_can_modify_object",
        side_effect=can_modify,
    )
    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object",
        side_effect=can_modify,
    )

    UpdateTagCommand(
        tag.id, {**details, "objects_to_tag": [(ObjectType.chart.name, chart.id)]}
    ).run()

    db.session.expire_all()
    unchanged = TagDAO.find_by_name("owned_tag")
    assert unchanged.description == "owned"
    # The user's own chart is added; the dashboard they cannot modify stays.
    assert {
        (obj.object_type, obj.object_id)
        for obj in db.session.query(TaggedObject).filter_by(tag_id=tag.id).all()
    } == {(ObjectType.chart, chart.id), (ObjectType.dashboard, dashboard.id)}


@pytest.mark.parametrize("description", [None, ""])
def test_update_command_non_creator_empty_description_is_unchanged(
    session_with_owned_tags: Session,
    mocker: MockerFixture,
    description: str | None,
):
    """A tag with no description comes back from the API as null and from the
    form as an empty string; neither counts as a change."""
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO

    tag = TagDAO.find_by_name("owned_tag")
    tag.description = None
    db.session.commit()

    as_user(mocker, "other")

    UpdateTagCommand(
        tag.id, {"name": "owned_tag", "description": description, "objects_to_tag": []}
    ).run()

    db.session.expire_all()
    assert TagDAO.find_by_name("owned_tag").description is None


@pytest.mark.parametrize(
    "details",
    [
        {"name": "renamed", "description": "owned"},
        {"name": "owned_tag", "description": "new"},
        {"name": "owned_tag", "description": ""},
        {"name": "owned_tag", "description": None},
    ],
)
def test_update_command_non_creator_cannot_change_name_or_description(
    session_with_owned_tags: Session,
    mocker: MockerFixture,
    details: dict[str, str | None],
):
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO
    from superset.models.slice import Slice
    from superset.tags.models import ObjectType, TaggedObject

    chart = db.session.query(Slice).first()
    as_user(mocker, "other")
    mocker.patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart)
    mocker.patch(
        "superset.commands.tag.update.current_user_can_modify_object",
        return_value=True,
    )
    tag = TagDAO.find_by_name("owned_tag")

    with pytest.raises(TagInvalidError) as excinfo:
        UpdateTagCommand(
            tag.id, {**details, "objects_to_tag": [(ObjectType.chart.name, chart.id)]}
        ).run()

    assert excinfo.value.normalized_messages() == {
        "tags": ["Access denied to tag owned_tag"]
    }
    db.session.expire_all()
    unchanged = TagDAO.find_by_name("owned_tag")
    assert unchanged is not None
    assert unchanged.description == "owned"
    # A refused update changes nothing, associations included.
    assert db.session.query(TaggedObject).filter_by(tag_id=tag.id).count() == 0


def test_update_command_refuses_system_tag_association_edit(
    session_with_owned_tags: Session, mocker: MockerFixture
):
    """System tags stay closed to the update command, whatever is submitted."""
    from superset.commands.tag.exceptions import TagInvalidError
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO

    as_user(mocker, "other")
    tag = TagDAO.find_by_name("type:some_type")

    with pytest.raises(TagInvalidError) as excinfo:
        UpdateTagCommand(tag.id, {"name": "type:some_type"}).run()

    assert "system tag" in excinfo.value.normalized_messages()["tags"][0]


def test_update_command_database_error_raises_update_failed(
    session_with_owned_tags: Session, mocker: MockerFixture
):
    from sqlalchemy.exc import SQLAlchemyError

    from superset.commands.tag.exceptions import TagUpdateFailedError
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO

    as_user(mocker, "owner")
    tag = TagDAO.find_by_name("owned_tag")
    mocker.patch(
        "superset.commands.tag.update.TagDAO.create_tag_relationship",
        side_effect=SQLAlchemyError("boom"),
    )

    with pytest.raises(TagUpdateFailedError):
        UpdateTagCommand(tag.id, {"name": "renamed", "description": "new"}).run()

    db.session.expire_all()
    assert TagDAO.find_by_name("owned_tag") is not None
    assert TagDAO.find_by_name("renamed") is None


def test_update_command_database_error_is_logged(
    session_with_owned_tags: Session,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
):
    from sqlalchemy.exc import SQLAlchemyError

    from superset.commands.tag.exceptions import TagUpdateFailedError
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO

    as_user(mocker, "owner")
    tag = TagDAO.find_by_name("owned_tag")
    mocker.patch(
        "superset.commands.tag.update.TagDAO.create_tag_relationship",
        side_effect=SQLAlchemyError("boom"),
    )

    with pytest.raises(TagUpdateFailedError):
        UpdateTagCommand(tag.id, {"name": "owned_tag"}).run()

    assert "boom" in caplog.text


@pytest.mark.parametrize(("username", "is_admin"), [("owner", False), ("other", True)])
def test_update_command_keeps_description_when_none_is_sent(
    session_with_owned_tags: Session,
    mocker: MockerFixture,
    username: str,
    is_admin: bool,
):
    """A PUT that leaves the description out does not change it, for an
    admin and the tag's creator too."""
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO

    as_user(mocker, username, is_admin=is_admin)
    tag = TagDAO.find_by_name("owned_tag")

    UpdateTagCommand(tag.id, {"name": "renamed"}).run()

    db.session.expire_all()
    assert TagDAO.find_by_name("renamed").description == "owned"


@pytest.mark.parametrize(("username", "is_admin"), [("owner", False), ("other", True)])
@pytest.mark.parametrize("description", [None, ""])
def test_update_command_creator_or_admin_can_clear_description(
    session_with_owned_tags: Session,
    mocker: MockerFixture,
    username: str,
    is_admin: bool,
    description: str | None,
):
    """An explicit null or empty string was sent, so it clears, stored as sent."""
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO

    as_user(mocker, username, is_admin=is_admin)
    tag = TagDAO.find_by_name("owned_tag")

    UpdateTagCommand(tag.id, {"name": "owned_tag", "description": description}).run()

    db.session.expire_all()
    assert TagDAO.find_by_name("owned_tag").description == description


def test_update_validate_does_not_mutate_command_state(
    session_with_data: Session, mocker: MockerFixture
) -> None:
    """Filtering out a dashboard must leave the original request intact."""
    from superset.commands.tag.update import UpdateTagCommand
    from superset.daos.tag import TagDAO
    from superset.tags.models import ObjectType, Tag

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_admin", return_value=True
    )
    mocker.patch(
        "superset.commands.tag.update.current_user_can_modify_object",
        return_value=False,
    )
    tag: Tag = TagDAO.find_by_name("test_name")
    objects_to_tag: list[tuple[str, int]] = [(ObjectType.dashboard.name, 100)]
    command = UpdateTagCommand(
        tag.id, {"name": "test_name", "objects_to_tag": objects_to_tag}
    )
    state_before = copy.deepcopy(vars(command))

    command.validate()

    assert vars(command) == state_before
    assert command._properties["objects_to_tag"] == [(ObjectType.dashboard.name, 100)]


def test_update_validate_missing_tag(session_with_data: Session) -> None:
    """A missing tag fails validation before the requested changes are checked."""
    from superset.commands.tag.exceptions import TagNotFoundError
    from superset.commands.tag.update import UpdateTagCommand

    with pytest.raises(TagNotFoundError):
        UpdateTagCommand(9999, {"name": "renamed"}).validate()

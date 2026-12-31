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
import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db
from superset.utils.core import DatasourceType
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
    from superset.tags.models import ObjectType, TaggedObject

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

    assert len(db.session.query(TaggedObject).all()) == len(objects_to_tag)
    for object_type, object_id in objects_to_tag:
        assert (
            db.session.query(TaggedObject)
            .filter(
                TaggedObject.object_type == object_type,
                TaggedObject.object_id == object_id,
            )
            .one_or_none()
            is not None
        )


def test_create_command_success_clear(
    session_with_data: Session, mocker: MockerFixture
):
    from superset.commands.tag.create import CreateCustomTagWithRelationshipsCommand
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.models.sql_lab import SavedQuery
    from superset.tags.models import ObjectType, TaggedObject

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
    assert len(db.session.query(TaggedObject).all()) == len(objects_to_tag)

    CreateCustomTagWithRelationshipsCommand(
        data={"name": "test_tag", "objects_to_tag": []}
    ).run()

    assert len(db.session.query(TaggedObject).all()) == 0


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

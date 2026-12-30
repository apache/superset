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
from unittest.mock import MagicMock, patch

import pytest
from pytest_mock import MockerFixture
from sqlalchemy import event
from sqlalchemy.exc import NoResultFound
from sqlalchemy.orm.session import Session


def test_get_tagged_objects_by_tag_ids_includes_viewers(
    mocker: MockerFixture,
) -> None:
    """Tagged dashboards and charts carry their viewers; saved queries have
    none."""
    from superset.daos.tag import TagDAO
    from superset.tags.models import ObjectType

    tagged = [
        MagicMock(object_type=ObjectType.dashboard, object_id=1),
        MagicMock(object_type=ObjectType.chart, object_id=2),
        MagicMock(object_type=ObjectType.query, object_id=3),
    ]
    mock_db = mocker.patch("superset.daos.tag.db")
    mock_db.session.query.return_value.filter.return_value.all.return_value = tagged
    dashboard_viewer = MagicMock(name="dashboard_viewer")
    chart_viewer = MagicMock(name="chart_viewer")
    mocker.patch(
        "superset.daos.tag.DashboardDAO.find_by_ids",
        return_value=[MagicMock(id=1, editors=[], viewers=[dashboard_viewer])],
    )
    mocker.patch(
        "superset.daos.tag.ChartDAO.find_by_ids",
        return_value=[MagicMock(id=2, editors=[], viewers=[chart_viewer])],
    )
    mocker.patch(
        "superset.daos.tag.SavedQueryDAO.find_by_ids",
        return_value=[MagicMock(id=3)],
    )

    result = TagDAO.get_tagged_objects_by_tag_ids([1])

    viewers = {obj["type"]: obj["viewers"] for obj in result}
    assert viewers == {
        "dashboard": [dashboard_viewer],
        "chart": [chart_viewer],
        "query": [],
    }


def _tag_assets(session: Session, tag_name: str, n_assets: int) -> int:
    """Create a tag on n_assets dashboards and charts, each with a viewer."""
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.subjects.models import Subject
    from superset.subjects.types import SubjectType
    from superset.tags.models import ObjectType, Tag, TaggedObject, TagType

    tag = Tag(name=tag_name, type=TagType.custom)
    editor = Subject(label=f"editor-{tag_name}", type=SubjectType.ROLE)
    viewer = Subject(label=f"viewer-{tag_name}", type=SubjectType.ROLE)
    session.add_all([tag, editor, viewer])
    for i in range(n_assets):
        dashboard = Dashboard(
            dashboard_title=f"{tag_name}-dashboard-{i}",
            slug=f"{tag_name}-dashboard-{i}",
            editors=[editor],
            viewers=[viewer],
        )
        chart = Slice(
            slice_name=f"{tag_name}-chart-{i}",
            datasource_type="table",
            datasource_id=1,
            viz_type="table",
            editors=[editor],
            viewers=[viewer],
        )
        session.add_all([dashboard, chart])
        session.flush()
        session.add_all(
            [
                TaggedObject(
                    tag=tag, object_id=dashboard.id, object_type=ObjectType.dashboard
                ),
                TaggedObject(tag=tag, object_id=chart.id, object_type=ObjectType.chart),
            ]
        )
    session.flush()
    return tag.id


def _tagged_objects_statements(
    session: Session, tag_id: int
) -> tuple[list[dict[str, Any]], int]:
    """The objects for tag_id and the number of SQL statements it took."""
    from superset.daos.chart import ChartDAO
    from superset.daos.dashboard import DashboardDAO
    from superset.daos.tag import TagDAO
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    statements: list[str] = []

    def before(conn, cursor, statement, params, ctx, many):  # noqa: PLR0913
        statements.append(statement)

    # Start from an empty identity map so every relationship is unloaded.
    session.expire_all()
    session.expunge_all()
    bind = session.get_bind()
    event.listen(bind, "before_cursor_execute", before)
    try:
        # The base filters need a request user; they are not what is measured.
        with (
            patch.object(
                DashboardDAO,
                "find_by_ids",
                side_effect=lambda ids: (
                    session.query(Dashboard).filter(Dashboard.id.in_(ids)).all()
                ),
            ),
            patch.object(
                ChartDAO,
                "find_by_ids",
                side_effect=lambda ids: (
                    session.query(Slice).filter(Slice.id.in_(ids)).all()
                ),
            ),
        ):
            result = TagDAO.get_tagged_objects_by_tag_ids([tag_id])
            # Reading what the response serializes must not go back to the
            # database either.
            for obj in result:
                assert [tag.name for tag in obj["tags"]]
                assert [subject.label for subject in obj["editors"]]
                assert [subject.label for subject in obj["viewers"]]
    finally:
        event.remove(bind, "before_cursor_execute", before)
    return result, len(statements)


def test_get_tagged_objects_by_tag_ids_does_no_per_asset_work(
    session: Session,
) -> None:
    """Tagging more assets must not add statements.

    Tags, editors and viewers are lazy relationships, so reading them per
    object costs three statements for every tagged dashboard and chart. Count
    the statements at two sizes and require the same number.
    """
    from superset.models.dashboard import Dashboard

    Dashboard.metadata.create_all(session.get_bind())
    small_tag = _tag_assets(session, "small", 2)
    large_tag = _tag_assets(session, "large", 12)

    small, small_statements = _tagged_objects_statements(session, small_tag)
    large, large_statements = _tagged_objects_statements(session, large_tag)

    assert len(small) == 4
    assert len(large) == 24
    assert {obj["viewers"][0].label for obj in large} == {"viewer-large"}
    assert {obj["editors"][0].label for obj in large} == {"editor-large"}
    assert {obj["tags"][0].name for obj in large} == {"large"}
    assert small_statements == large_statements


def test_delete_tagged_object_missing_tag_raises_no_result_found(
    session: Session,
) -> None:
    """Missing tags raise NoResultFound with the tag name message."""
    from superset.daos.tag import TagDAO
    from superset.tags.models import ObjectType, Tag

    Tag.metadata.create_all(session.get_bind())

    with pytest.raises(
        NoResultFound, match=r"Tag with name missing_tag does not exist\."
    ):
        TagDAO.delete_tagged_object(ObjectType.dashboard, 1, "missing_tag")


def test_delete_tagged_object_missing_association_raises_no_result_found(
    session: Session,
) -> None:
    """Existing tag without a matching association raises descriptive NoResultFound."""
    from superset.daos.tag import TagDAO
    from superset.tags.models import ObjectType, Tag, TagType

    Tag.metadata.create_all(session.get_bind())
    session.add(Tag(name="existing_tag", type=TagType.custom))
    session.flush()

    with pytest.raises(NoResultFound) as exc_info:
        TagDAO.delete_tagged_object(ObjectType.dashboard, 999, "existing_tag")

    assert str(exc_info.value) == (
        "Tagged object with object_id: 999 "
        f"object_type: {ObjectType.dashboard} "
        'and tag name: "existing_tag" could not be found'
    )


def test_delete_tagged_object_preserves_spaces_in_tag_name(session: Session) -> None:
    from superset.daos.tag import TagDAO
    from superset.tags.models import ObjectType, Tag, TaggedObject, TagType

    Tag.metadata.create_all(session.get_bind())
    padded = Tag(name=" legacy ", type=TagType.custom)
    unpadded = Tag(name="legacy", type=TagType.custom)
    session.add_all([padded, unpadded])
    session.flush()
    associations = [
        TaggedObject(tag_id=tag.id, object_id=1, object_type=ObjectType.dashboard)
        for tag in [padded, unpadded]
    ]
    session.add_all(associations)
    session.flush()

    TagDAO.delete_tagged_object(ObjectType.dashboard, 1, padded.name)
    session.flush()

    assert TagDAO.find_tagged_object(ObjectType.dashboard, 1, padded.id) is None
    assert (
        TagDAO.find_tagged_object(ObjectType.dashboard, 1, unpadded.id)
        is associations[1]
    )
    assert TagDAO.find_by_name(padded.name) is padded


def test_delete_tags_missing_tag_raises_no_result_found(
    session: Session,
) -> None:
    """Deleting a nonexistent tag raises NoResultFound with the tag name message."""
    from superset.daos.tag import TagDAO
    from superset.tags.models import Tag

    Tag.metadata.create_all(session.get_bind())

    with pytest.raises(
        NoResultFound, match=r"Tag with name missing_tag does not exist\."
    ):
        TagDAO.delete_tags(["missing_tag"])

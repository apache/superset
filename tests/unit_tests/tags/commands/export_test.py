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
"""Unit tests for ExportTagsCommand."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import security_manager
from superset.commands.chart.export import ExportChartsCommand
from superset.commands.importers.v1.utils import import_tag
from superset.commands.tag.export import ExportTagsCommand
from superset.connectors.sqla.models import SqlaTable
from superset.models.core import Database
from superset.models.slice import Slice
from superset.tags.models import ObjectType, Tag, TaggedObject, TagType
from tests.unit_tests.conftest import with_feature_flags


@with_feature_flags(TAGGING_SYSTEM=True)
@pytest.mark.parametrize("target", ["chart", "dashboard"])
def test_export_tags_filters_by_tag_type_custom(
    mocker: MockerFixture,
    target: str,
) -> None:
    """
    Both chart and dashboard tag exports filter strictly by ``TagType.custom`` so
    custom tags containing ``type:`` or ``editor:`` are kept while legacy system
    tags such as ``favorited_by:`` are excluded.
    """
    tags = [
        Tag(name="type:kpi", type=TagType.custom, description="KPI metrics"),
        Tag(name="editor:alice", type=TagType.custom, description="Owned by Alice"),
        Tag(name="finance", type=TagType.custom, description="Finance charts"),
        Tag(name="type:chart", type=TagType.type, description="legacy type"),
        Tag(name="editor:42", type=TagType.editor, description="legacy editor"),
        Tag(name="favorited_by:7", type=TagType.favorited_by, description="legacy fav"),
    ]
    fake_asset = SimpleNamespace(id=1, tags=tags)

    if target == "chart":
        mocker.patch(
            "superset.commands.tag.export.ChartDAO.find_by_id",
            return_value=fake_asset,
        )
        command = ExportTagsCommand(chart_ids=1)
    else:
        mocker.patch(
            "superset.commands.tag.export.DashboardDAO.find_by_id",
            return_value=fake_asset,
        )
        command = ExportTagsCommand(dashboard_ids=1)

    files = dict(command.run())
    payload = yaml.safe_load(files["tags.yaml"]())

    assert payload == {
        "tags": [
            {"tag_name": "type:kpi", "description": "KPI metrics"},
            {"tag_name": "editor:alice", "description": "Owned by Alice"},
            {"tag_name": "finance", "description": "Finance charts"},
        ]
    }


@with_feature_flags(TAGGING_SYSTEM=True)
def test_export_tags_merges_deduplicates_and_skips_missing_objects(
    mocker: MockerFixture,
) -> None:
    """
    Tag export deduplicates shared custom tags across dashboards and charts,
    safely ignores missing IDs, and tolerates objects whose ``tags`` is ``None``.
    """
    dashboards = {
        1: SimpleNamespace(
            id=1,
            tags=[
                Tag(name="type:kpi", type=TagType.custom, description="Dashboard desc"),
                Tag(name="favorited_by:1", type=TagType.favorited_by, description="s"),
            ],
        ),
        2: SimpleNamespace(id=2, tags=None),
    }
    charts = {
        10: SimpleNamespace(
            id=10,
            tags=[
                Tag(name="type:kpi", type=TagType.custom, description="Chart desc"),
                Tag(name="editor:bob", type=TagType.custom, description="Bob's chart"),
                Tag(name="favorited_by:2", type=TagType.favorited_by, description="s"),
            ],
        ),
    }
    mocker.patch(
        "superset.commands.tag.export.DashboardDAO.find_by_id",
        side_effect=dashboards.get,
    )
    mocker.patch(
        "superset.commands.tag.export.ChartDAO.find_by_id",
        side_effect=charts.get,
    )

    files = dict(
        ExportTagsCommand(dashboard_ids=[1, 2, 999], chart_ids=[10, 888]).run()
    )
    payload = yaml.safe_load(files["tags.yaml"]())

    assert payload == {
        "tags": [
            {"tag_name": "type:kpi", "description": "Dashboard desc"},
            {"tag_name": "editor:bob", "description": "Bob's chart"},
        ]
    }


@with_feature_flags(TAGGING_SYSTEM=True)
def test_export_tags_by_model_ids_collects_dashboard_and_chart_custom_tags(
    mocker: MockerFixture,
) -> None:
    """
    Exporting explicit tag ``model_ids`` resolves linked dashboards and charts and
    exports only custom tags for those objects.
    """
    tag_model = MagicMock()
    tag_model.objects = [
        SimpleNamespace(object_type=ObjectType.dashboard, object_id=5),
        SimpleNamespace(object_type=ObjectType.chart, object_id=9),
        SimpleNamespace(object_type=ObjectType.chart, object_id=9),
    ]
    mocker.patch(
        "superset.commands.tag.export.TagDAO.find_by_ids",
        return_value=[tag_model],
    )
    mocker.patch(
        "superset.commands.tag.export.DashboardDAO.find_by_id",
        return_value=SimpleNamespace(
            id=5,
            tags=[Tag(name="board-tag", type=TagType.custom, description="Board")],
        ),
    )
    mocker.patch(
        "superset.commands.tag.export.ChartDAO.find_by_id",
        return_value=SimpleNamespace(
            id=9,
            tags=[
                Tag(name="type:kpi", type=TagType.custom, description="KPI"),
                Tag(
                    name="favorited_by:3",
                    type=TagType.favorited_by,
                    description="sys",
                ),
            ],
        ),
    )

    files = dict(ExportTagsCommand(model_ids=[1]).run())
    payload = yaml.safe_load(files["tags.yaml"]())

    assert payload == {
        "tags": [
            {"tag_name": "board-tag", "description": "Board"},
            {"tag_name": "type:kpi", "description": "KPI"},
        ]
    }


@with_feature_flags(TAGGING_SYSTEM=False)
def test_export_tags_returns_nothing_when_feature_flag_disabled() -> None:
    """``ExportTagsCommand`` yields no files when ``TAGGING_SYSTEM`` is disabled."""
    assert list(ExportTagsCommand(chart_ids=[1], dashboard_ids=[1]).run()) == []


@with_feature_flags(TAGGING_SYSTEM=True)
def test_export_charts_round_trip_preserves_prefixed_custom_tag_descriptions(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    ``ExportChartsCommand`` writes ``type:``/``editor:`` custom chart tags into both
    the chart YAML and ``tags.yaml`` while omitting ``favorited_by:`` system tags, so
    re-importing retains their descriptions.
    """
    engine = session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    Tag.metadata.create_all(engine)  # pylint: disable=no-member

    mocker.patch.object(
        security_manager, "can_access_all_datasources", return_value=True
    )
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "is_admin", return_value=True)

    database = Database(database_name="tag_export_db", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(
        table_name="tag_export_tbl",
        metrics=[],
        main_dttm_col=None,
        database=database,
    )
    session.add_all([database, dataset])
    session.flush()

    chart = Slice(
        slice_name="tagged_chart",
        viz_type="table",
        datasource_id=dataset.id,
        datasource_type="table",
        datasource_name="tag_export_tbl",
        params="{}",
    )
    custom_type_tag = Tag(
        name="type:kpi",
        type=TagType.custom,
        description="KPI metrics",
    )
    custom_editor_tag = Tag(
        name="editor:alice",
        type=TagType.custom,
        description="Maintained by Alice",
    )
    system_fav_tag = Tag(
        name="favorited_by:7",
        type=TagType.favorited_by,
        description="Legacy favorite tag",
    )
    session.add_all([chart, custom_type_tag, custom_editor_tag, system_fav_tag])
    session.flush()

    for tag in (custom_type_tag, custom_editor_tag, system_fav_tag):
        session.add(
            TaggedObject(
                tag_id=tag.id,
                object_id=chart.id,
                object_type=ObjectType.chart,
            )
        )
    session.flush()

    contents = {
        file_name: file_content()
        for file_name, file_content in ExportChartsCommand(
            [chart.id], export_related=True
        ).run()
    }

    chart_files = [name for name in contents if name.startswith("charts/")]
    assert len(chart_files) == 1
    chart_payload = yaml.safe_load(contents[chart_files[0]])
    assert set(chart_payload["tags"]) == {"type:kpi", "editor:alice"}

    tags_payload = yaml.safe_load(contents["tags.yaml"])
    assert tags_payload == {
        "tags": [
            {"tag_name": "type:kpi", "description": "KPI metrics"},
            {"tag_name": "editor:alice", "description": "Maintained by Alice"},
        ]
    }

    session.query(TaggedObject).filter_by(
        object_id=chart.id, object_type=ObjectType.chart
    ).delete()
    session.query(Tag).filter(
        Tag.name.in_(["type:kpi", "editor:alice", "favorited_by:7"])
    ).delete()
    session.flush()

    import_tag(chart_payload["tags"], contents, chart.id, "chart", session)
    recreated = {
        tag.name: (tag.id, tag.description, tag.type)
        for tag in session.query(Tag).filter(
            Tag.name.in_(["type:kpi", "editor:alice", "favorited_by:7"])
        )
    }
    assert set(recreated) == {"type:kpi", "editor:alice"}
    assert recreated["type:kpi"][1:] == ("KPI metrics", TagType.custom)
    assert recreated["editor:alice"][1:] == ("Maintained by Alice", TagType.custom)

    linked_tag_ids = {
        assoc.tag_id
        for assoc in session.query(TaggedObject).filter_by(
            object_id=chart.id,
            object_type=ObjectType.chart,
        )
    }
    assert linked_tag_ids == {
        recreated["type:kpi"][0],
        recreated["editor:alice"][0],
    }

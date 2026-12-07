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
from unittest.mock import MagicMock

from pytest_mock import MockerFixture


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

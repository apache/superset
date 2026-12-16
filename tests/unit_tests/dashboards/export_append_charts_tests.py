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

import uuid
from typing import Any

from superset.commands.dashboard import export as export_module


class DummySlice:
    def __init__(self, id_: int, slice_uuid: uuid.UUID, slice_name: str = "chart"):
        self.id = id_
        self.uuid = slice_uuid
        self.slice_name = slice_name


def test_append_deterministic_fields():
    # start with a default position (has ROOT_ID and GRID_ID)
    position = export_module.get_default_position("test")

    # create two dummy slices with known UUIDs
    u1 = uuid.UUID("11111111-1111-1111-1111-111111111111")
    u2 = uuid.UUID("22222222-2222-2222-2222-222222222222")
    s1 = DummySlice(101, u1, "Chart One")
    s2 = DummySlice(102, u2, "Chart Two")
    charts = {s1, s2}

    new_pos = export_module.append_charts(position, charts)

    # chart keys should be CHART-<uuid>
    expected_keys = {f"CHART-{str(u1)}", f"CHART-{str(u2)}"}

    # row key should be ROW-N-<row number>
    # expected row number is 0 since we started with only ROOT_ID and GRID_ID
    expected_row = "ROW-N-0"

    assert expected_row in new_pos, "expected row key in position"
    for k in expected_keys:
        assert k in new_pos, f"expected chart key {k} in position"

    # Ensure meta.uuid equals the chart uuid and chartId equals id
    for chart in (s1, s2):
        key = f"CHART-{str(chart.uuid)}"
        meta = new_pos[key]["meta"]
        assert meta["uuid"] == str(chart.uuid)
        assert meta["chartId"] == chart.id
        assert meta["sliceName"] == chart.slice_name


def _position_with_row(row_id: str, chart_uuid: uuid.UUID) -> dict[str, Any]:
    """A position whose grid holds a single pre-existing ROW-N row."""
    chart_key = f"CHART-{chart_uuid}"
    return {
        "ROOT_ID": {"children": ["GRID_ID"], "id": "ROOT_ID", "type": "ROOT"},
        "GRID_ID": {
            "children": [row_id],
            "id": "GRID_ID",
            "parents": ["ROOT_ID"],
            "type": "GRID",
        },
        row_id: {
            "children": [chart_key],
            "id": row_id,
            "meta": {"0": "ROOT_ID", "background": "BACKGROUND_TRANSPARENT"},
            "type": "ROW",
            "parents": ["ROOT_ID", "GRID_ID"],
        },
        chart_key: {
            "children": [],
            "id": chart_key,
            "meta": {"chartId": 1, "uuid": str(chart_uuid), "sliceName": "A"},
            "type": "CHART",
            "parents": ["ROOT_ID", "GRID_ID", row_id],
        },
    }


def test_append_charts_does_not_overwrite_existing_row():
    # A previous export created ROW-N-1; after another row was deleted the
    # grid has one child, so numbering by child count would reuse ROW-N-1,
    # overwrite its node, and drop its chart from the layout.
    existing_uuid = uuid.UUID("33333333-3333-3333-3333-333333333333")
    position = _position_with_row("ROW-N-1", existing_uuid)
    orphan = DummySlice(202, uuid.UUID("44444444-4444-4444-4444-444444444444"))

    new_pos = export_module.append_charts(position, [orphan])

    assert new_pos["GRID_ID"]["children"] == ["ROW-N-1", "ROW-N-2"]
    assert new_pos["ROW-N-1"]["children"] == [f"CHART-{existing_uuid}"]
    assert new_pos[f"CHART-{existing_uuid}"]["parents"] == [
        "ROOT_ID",
        "GRID_ID",
        "ROW-N-1",
    ]
    assert new_pos["ROW-N-2"]["children"] == [f"CHART-{orphan.uuid}"]
    assert new_pos[f"CHART-{orphan.uuid}"]["parents"] == [
        "ROOT_ID",
        "GRID_ID",
        "ROW-N-2",
    ]


def test_append_charts_skips_row_ids_taken_only_as_position_keys():
    # ROW-N-0 exists as a position node but is not a grid child; the new
    # row must still not reuse its id and overwrite the node.
    existing_uuid = uuid.UUID("55555555-5555-5555-5555-555555555555")
    position = _position_with_row("ROW-N-0", existing_uuid)
    position["GRID_ID"]["children"] = []
    orphan = DummySlice(203, uuid.UUID("66666666-6666-6666-6666-666666666666"))

    new_pos = export_module.append_charts(position, [orphan])

    assert new_pos["GRID_ID"]["children"] == ["ROW-N-1"]
    assert new_pos["ROW-N-0"]["children"] == [f"CHART-{existing_uuid}"]


def test_append_charts_skips_consecutive_taken_row_ids():
    # Both ROW-N-1 (grid child) and ROW-N-2 (position key only) are taken,
    # so the new row lands on ROW-N-3 and repeated appends stay distinct.
    first_uuid = uuid.UUID("77777777-7777-7777-7777-777777777777")
    second_uuid = uuid.UUID("88888888-8888-8888-8888-888888888888")
    position = _position_with_row("ROW-N-1", first_uuid)
    position.update(
        {
            key: value
            for key, value in _position_with_row("ROW-N-2", second_uuid).items()
            if key not in ("ROOT_ID", "GRID_ID")
        }
    )
    orphan_1 = DummySlice(204, uuid.UUID("99999999-9999-9999-9999-999999999999"))
    orphan_2 = DummySlice(205, uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"))

    new_pos = export_module.append_charts(position, [orphan_1])
    new_pos = export_module.append_charts(new_pos, [orphan_2])

    assert new_pos["GRID_ID"]["children"] == ["ROW-N-1", "ROW-N-3", "ROW-N-4"]
    assert new_pos["ROW-N-1"]["children"] == [f"CHART-{first_uuid}"]
    assert new_pos["ROW-N-2"]["children"] == [f"CHART-{second_uuid}"]
    assert new_pos["ROW-N-3"]["children"] == [f"CHART-{orphan_1.uuid}"]
    assert new_pos["ROW-N-4"]["children"] == [f"CHART-{orphan_2.uuid}"]

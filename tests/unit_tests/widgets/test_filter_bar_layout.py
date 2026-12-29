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

from superset.widgets.filter_bar_layout import horizontal_bar_rows, vertical_bar_rows


@pytest.mark.parametrize(
    ("filter_rows", "manual", "rows"),
    [
        (0, True, 0),
        (1, True, 3),
        (1, False, 2),
        (4, True, 7),
        (4, False, 6),
    ],
)
def test_a_vertical_bar_is_as_tall_as_its_filters_and_buttons(
    filter_rows: int, manual: bool, rows: int
) -> None:
    assert vertical_bar_rows(filter_rows, manual) == rows


def test_the_filter_bar_widget_sizes_a_vertical_bar_from_its_rows() -> None:
    from superset.widgets.builtin import FilterBar

    vertical = {"orientation": "vertical", "applyMode": "manual"}
    assert FilterBar.content_rows(vertical, 4) == vertical_bar_rows(4, manual=True)
    assert FilterBar.content_rows(vertical, 0) == 0
    # A horizontal bar's rows are its own, shorter than the canvas's.
    assert FilterBar.content_rows({"orientation": "horizontal"}, 4) == 3


@pytest.mark.parametrize(
    ("bar_rows", "rows"),
    [(0, 0), (2, 2), (4, 3), (6, 5), (8, 6)],
)
def test_a_horizontal_bar_is_as_tall_as_its_lines_of_filters(
    bar_rows: int, rows: int
) -> None:
    assert horizontal_bar_rows(bar_rows) == rows

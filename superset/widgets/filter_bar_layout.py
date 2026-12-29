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
"""
How tall a filter bar is on the canvas grid.

A horizontal bar lays its filters out on rows of ``HORIZONTAL_ROW_PX`` (the
frontend's ``HORIZONTAL_BAR_ROW_UNIT``), a filter two of them. A vertical bar
is the dashboard's panel: one filter per row of ``VERTICAL_ROW_PX`` (the
frontend's ``VERTICAL_BAR_ROW_UNIT``), the canvas gap between them, and its
Apply and Clear all under them when it applies manually. Its height on the
parent grid is worked out from those pixels, so it is as tall as its filters
and no taller. Kept apart from the widget so the dashboard converter, which
must import nothing that registers widgets, can size the bar it builds.
"""

from __future__ import annotations

import math

VERTICAL_ROW_PX = 56
VERTICAL_BUTTONS_PX = 72
VERTICAL_PADDING_PX = 16
HORIZONTAL_ROW_PX = 20
HORIZONTAL_PADDING_PX = 16
CANVAS_ROW_PX = 40
CANVAS_GAP_PX = 16


def vertical_bar_rows(filter_rows: int, manual: bool) -> int:
    """Canvas rows a vertical bar holding ``filter_rows`` rows of filters takes."""
    if not filter_rows:
        return 0
    pixels = (
        filter_rows * VERTICAL_ROW_PX
        + (filter_rows - 1) * CANVAS_GAP_PX
        + (VERTICAL_BUTTONS_PX if manual else 0)
        + VERTICAL_PADDING_PX
    )
    return _canvas_rows(pixels)


def horizontal_bar_rows(bar_rows: int) -> int:
    """Canvas rows a horizontal bar whose filters fill ``bar_rows`` of its own
    rows takes; its buttons sit beside the filters."""
    if not bar_rows:
        return 0
    pixels = (
        bar_rows * HORIZONTAL_ROW_PX
        + (bar_rows - 1) * CANVAS_GAP_PX
        + HORIZONTAL_PADDING_PX
    )
    return _canvas_rows(pixels)


def _canvas_rows(pixels: int) -> int:
    return math.ceil((pixels + CANVAS_GAP_PX) / (CANVAS_ROW_PX + CANVAS_GAP_PX))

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
"""The canvas and widget APIs exist with their flags off, but answer 404."""

from typing import Any

import pytest


@pytest.mark.parametrize("app", [{"FEATURE_FLAGS": {"CANVAS": False}}], indirect=True)
@pytest.mark.parametrize(
    "url",
    ["/api/v1/canvas/", "/api/v1/canvas/schema", "/api/v1/widgets/types"],
)
def test_apis_answer_404_while_canvas_is_off(
    client: Any, full_api_access: None, url: str
) -> None:
    assert client.get(url).status_code == 404


@pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"CANVAS": False, "WIDGETS": True}}], indirect=True
)
@pytest.mark.parametrize(
    ("url", "status"),
    [
        ("/api/v1/canvas/", 404),
        ("/api/v1/canvas/schema", 404),
        ("/api/v1/widgets/types", 200),
        ("/api/v1/widget/", 200),
    ],
)
def test_widgets_answer_without_canvas(
    client: Any, full_api_access: None, url: str, status: int
) -> None:
    assert client.get(url).status_code == status


@pytest.mark.parametrize(
    "app",
    [
        {"FEATURE_FLAGS": {"CANVAS": False, "WIDGETS": True}},
        {"FEATURE_FLAGS": {"CANVAS": True}},
    ],
    indirect=True,
    ids=["widgets-only", "canvas"],
)
def test_widget_types_say_which_can_be_saved_as_a_widget(
    client: Any, full_api_access: None
) -> None:
    """Whatever the flags, as ``POST /api/v1/widget/`` refuses structural types:
    a client learns it here instead of from a 422."""
    from superset.widgets.validation import check_entity_type, WidgetContentError

    response = client.get("/api/v1/widgets/types")

    assert response.status_code == 200
    listed = response.json["result"]
    types = {item["id"]: item for item in listed}
    assert (
        types["markdown"]["structural"],
        types["markdown"]["savable_as_widget"],
    ) == (
        True,
        False,
    )
    assert types["metric-tile"]["savable_as_widget"] is True
    for item in listed:
        try:
            check_entity_type(item["id"])
        except WidgetContentError:
            assert (item["structural"], item["savable_as_widget"]) == (True, False)
        else:
            assert (item["structural"], item["savable_as_widget"]) == (False, True)


def test_api_permissions_exist_with_canvas_off(app: Any) -> None:
    from superset.extensions import appbuilder

    names = {view.__class__.__name__ for view in appbuilder.baseviews}
    assert {"CanvasRestApi", "WidgetControlsRestApi"} <= names

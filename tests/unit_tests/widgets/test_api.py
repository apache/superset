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

"""Tests for ``WidgetControlsRestApi.validate`` — the REST boundary the
Dashboard V2 Inspector's form and JSON editor commit through (see
``controlValueValidation.ts``). It is a thin wrapper over
``Widget.validate_control_values``, the same call ``set_widget_control_values``
(the MCP write tool) commits through, so a frontend edit and an MCP edit are
validated by one implementation reached by two routes, not two rule sets that
can drift apart."""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock, patch

import pytest

from superset.utils import json

# The widget API is registered with the canvas, behind its feature flag.
pytestmark = pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"CANVAS": True}}], indirect=True
)


def _listed(client) -> set[str]:
    response = client.get("/api/v1/widgets/types")
    assert response.status_code == 200
    return {widget_type["id"] for widget_type in response.get_json()["result"]}


def _unavailable(widget_type: str):
    """``widget_type`` answering that it isn't available, while patched."""
    from superset.widgets.registry import registry

    return patch.object(registry[widget_type], "is_available", return_value=False)


def test_types_leave_out_a_type_that_is_unavailable(client, full_api_access) -> None:
    every_type = _listed(client)
    with _unavailable("markdown"):
        available = _listed(client)

    assert "markdown" in every_type
    assert every_type - available == {"markdown"}


def test_a_type_is_asked_whether_it_is_available_on_every_request(
    client, full_api_access
) -> None:
    # A host serving several workspaces from one process answers per request.
    from superset.widgets.registry import registry

    with patch.object(
        registry["markdown"], "is_available", side_effect=[False, True]
    ) as is_available:
        first, second = _listed(client), _listed(client)

    assert "markdown" not in first
    assert "markdown" in second
    assert is_available.call_count == 2


def test_a_type_whose_check_raises_is_unavailable(client, full_api_access) -> None:
    from superset.widgets.registry import registry

    with patch.object(
        registry["markdown"],
        "is_available",
        side_effect=RuntimeError("flag service unavailable"),
    ):
        listed = _listed(client)

    assert "markdown" not in listed
    assert "metric-tile" in listed


def test_an_unavailable_type_has_no_schema_and_no_validation(
    client, full_api_access
) -> None:
    schema = "/api/v1/widgets/type/metric-tile/control-schema"
    validate = "/api/v1/widgets/type/metric-tile/validate"
    body = json.dumps({"control_values": {}})

    assert client.get(schema).status_code == 200
    with _unavailable("metric-tile"):
        assert client.get(schema).status_code == 404
        assert (
            client.post(validate, data=body, content_type="application/json")
        ).status_code == 404


def test_validate_accepts_valid_control_values(client, full_api_access) -> None:
    resp = client.post(
        "/api/v1/widgets/type/metric-tile/validate",
        data=json.dumps(
            {
                "control_values": {
                    "dataBinding": {"datasetId": 1, "metrics": ["count"]},
                }
            }
        ),
        content_type="application/json",
    )

    assert resp.status_code == 200
    assert resp.get_json()["result"]["errors"] == []


def test_validate_rejects_invalid_control_values(client, full_api_access) -> None:
    resp = client.post(
        "/api/v1/widgets/type/metric-tile/validate",
        data=json.dumps({"control_values": {"decimals": "not-an-int"}}),
        content_type="application/json",
    )

    assert resp.status_code == 200
    errors = resp.get_json()["result"]["errors"]
    locs = [tuple(error["loc"]) for error in errors]
    # Missing the required dataBinding, and decimals is the wrong type: both
    # of the widget's own model rules, not something this route invents.
    assert ("dataBinding",) in locs
    assert ("decimals",) in locs


def test_validate_unknown_widget_type_is_404(client, full_api_access) -> None:
    resp = client.post(
        "/api/v1/widgets/type/not-a-real-widget-type/validate",
        data=json.dumps({"control_values": {}}),
        content_type="application/json",
    )

    assert resp.status_code == 404


def test_validate_is_a_thin_wrapper_over_the_widget_s_own_validator(
    client, full_api_access
) -> None:
    """The route's result must equal calling the widget's
    ``validate_control_values`` directly with the same input — proving the
    REST boundary and the MCP ``set_widget_control_values`` tool (which also
    calls ``validate_control_values`` directly) run through the identical
    implementation rather than parallel copies of it."""
    from superset.widgets.registry import registry

    control_values = {"decimals": "not-an-int"}
    widget = registry.get("metric-tile")
    assert widget is not None
    direct_errors = widget.validate_control_values(control_values)

    resp = client.post(
        "/api/v1/widgets/type/metric-tile/validate",
        data=json.dumps({"control_values": control_values}),
        content_type="application/json",
    )

    assert resp.status_code == 200
    assert resp.get_json()["result"]["errors"] == direct_errors


def test_control_schema_is_json_in_model_field_order(client, full_api_access) -> None:
    from superset.widgets.registry import registry

    resp = client.post(
        "/api/v1/widgets/type/metric-tile/control-schema",
        data=json.dumps({"control_values": {"label": "<script>x</script>"}}),
        content_type="application/json",
    )

    assert resp.status_code == 200
    assert resp.mimetype == "application/json"
    controls = registry["metric-tile"].controls_class
    # Served in the pinned order, not Pydantic's inherited-fields-first order.
    expected = controls.field_order
    assert expected[0] == "dataBinding"
    assert list(resp.get_json()["result"]["properties"]) == expected


def test_human_filter_schema_keeps_enriched_dropdowns(client, full_api_access) -> None:
    dataset = Mock(id=13, filterable_column_names=["country", "region"])
    dataset.name = "Orders"
    with (
        patch("superset.widgets.builtin.DatasetDAO.list", return_value=([dataset], -1)),
        patch("superset.widgets.builtin.DatasetDAO.find_by_id", return_value=dataset),
    ):
        response = client.post(
            "/api/v1/widgets/type/filter.select/control-schema",
            json={"control_values": {"datasetId": 13, "column": "country"}},
        )

    assert response.status_code == 200
    properties = response.get_json()["result"]["properties"]
    assert properties["datasetId"]["enum"] == [13]
    assert properties["datasetId"]["x-enumNames"] == ["Orders"]
    assert properties["column"]["enum"] == ["country", "region"]
    dataset.raise_for_access.assert_called_once()


@pytest.mark.parametrize(
    "widget_type,props",
    [
        (
            "echarts",
            {
                "dataBinding": {"datasetId": 1, "metrics": ["count"]},
                "chrome": {"tooltipTemplate": '{{formatDate value "MMM YYYY"}}'},
            },
        ),
        (
            "markdown",
            {
                "content": "{{amount|,$,.2s}}",
                "dataBinding": {"datasetId": 1, "metrics": []},
            },
        ),
    ],
)
def test_format_validation_matches_the_shared_boundary(
    client, full_api_access, widget_type, props
) -> None:
    """Inspector validation exposes the same paths as programmatic widget writes."""
    from superset.widgets.registry import registry

    errors = registry[widget_type].validate_control_values(props)
    response = client.post(
        f"/api/v1/widgets/type/{widget_type}/validate", json={"control_values": props}
    )
    assert response.status_code == 200
    assert response.get_json()["result"]["values"] is None
    assert response.get_json()["result"]["errors"] == errors
    assert [error["loc"] for error in errors] == [
        ["chrome", "tooltipTemplate"] if widget_type == "echarts" else ["content"]
    ]


@pytest.mark.parametrize(
    "widget_type, extra, location",
    [
        ("metric-tile", {"numberFormat": ",$,.2s"}, ["numberFormat"]),
        (
            "ag-grid-table",
            {"columnDefs": [{"field": "month", "dateFormat": "%F"}]},
            ["columnDefs", "0", "dateFormat"],
        ),
        ("metric-tile", {"prefix": "$", "numberFormat": "$,.f"}, ["numberFormat"]),
        (
            "metric-tile",
            {"suffix": " USD", "currencyFormat": {"symbol": "USD"}},
            ["currencyFormat"],
        ),
        (
            "metric-tile",
            {"prefix": "€", "currencyFormat": {"symbol": "EUR"}},
            ["currencyFormat"],
        ),
        (
            "ag-grid-table",
            {"columnDefs": [{"field": "revenue", "currencyFormat": {}}]},
            ["columnDefs", "0", "currencyFormat", "symbol"],
        ),
    ],
)
def test_typed_display_format_errors_match_the_shared_boundary(
    client: Any,
    full_api_access: None,
    widget_type: str,
    extra: dict[str, Any],
    location: list[str | int],
) -> None:
    resp = client.post(
        f"/api/v1/widgets/type/{widget_type}/validate",
        json={
            "control_values": {
                "dataBinding": {"datasetId": 1, "metrics": ["revenue"]},
                **extra,
            }
        },
    )
    assert resp.status_code == 200
    assert resp.get_json()["result"]["errors"][0]["loc"] == location

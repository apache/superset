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
from __future__ import annotations

from typing import Any, Callable

import pytest
from marshmallow import ValidationError

from superset.canvas_print.schemas import CanvasPdfRequestSchema
from tests.unit_tests.canvas_print.fixtures import A4_WIDTH_PX, valid_payload


def test_valid_payload_loads() -> None:
    data = CanvasPdfRequestSchema().load(valid_payload())

    assert data["snapshot"]["rootId"] == "root"
    assert data["layout"]["area"]["pageWidthPx"] == pytest.approx(A4_WIDTH_PX)
    # Widget configuration and filter values pass through unchanged.
    assert data["snapshot"]["filters"] == valid_payload()["snapshot"]["filters"]
    assert data["layout"]["rows"] == valid_payload()["layout"]["rows"]


def test_unknown_contract_keys_are_kept() -> None:
    payload = valid_payload()
    payload["snapshot"]["future"] = True

    assert CanvasPdfRequestSchema().load(payload)["snapshot"]["future"] is True


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p["snapshot"].update(version=2),
        lambda p: p["layout"].update(version=2),
        lambda p: p["snapshot"].update(rootId="ghost"),
        lambda p: p["layout"]["area"].update(pageWidthPx=0),
        lambda p: p["layout"]["area"].update(pageHeightPx=100_000),
        lambda p: p["layout"]["area"]["marginsPx"].update(top=-1),
        lambda p: p.pop("layout"),
        lambda p: p["snapshot"].pop("nodes"),
    ],
    ids=[
        "snapshot-version",
        "layout-version",
        "missing-root",
        "zero-width",
        "oversized-page",
        "negative-margin",
        "missing-layout",
        "missing-nodes",
    ],
)
def test_invalid_payload_is_rejected(mutate: Callable[[dict[str, Any]], Any]) -> None:
    payload = valid_payload()
    mutate(payload)

    with pytest.raises(ValidationError):
        CanvasPdfRequestSchema().load(payload)

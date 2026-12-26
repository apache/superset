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

from uuid import UUID

import pytest
from superset_core.canvas import export as api
from superset_core.canvas.export_types import (
    CanvasWidgetResult,
    GenericDataType,
    SkipReason,
)


@pytest.mark.parametrize(
    "name, args",
    [
        ("run_canvas_widget", (1, "n", {}, {})),
        ("iter_canvas_widget_results", (1, {}, {})),
        ("describe_canvas_export", (1, {}, {})),
        ("can_export_canvas", (UUID(int=1),)),
        ("can_export_data", ()),
        ("as_user", (1,)),
    ],
)
def test_stub_raises_until_injected(name: str, args: tuple[object, ...]) -> None:
    with pytest.raises(NotImplementedError):
        getattr(api, name)(*args)


def test_widget_result_is_immutable() -> None:
    result = CanvasWidgetResult("n", None, "n", [], None)
    with pytest.raises(AttributeError):
        result.node_id = "m"  # type: ignore[misc]


def test_types_importable_from_package() -> None:
    from superset_core.canvas import (  # noqa: F401
        AppliedFilter,
        CanvasExportInfo,
        CanvasWidgetResult,
        GenericDataType,
        SkipReason,
        WidgetQueryResult,
    )


def test_skip_reasons() -> None:
    assert [r.value for r in SkipReason] == ["general-exception"]


def test_generic_data_type_matches_host_values() -> None:
    assert [(m.name, m.value) for m in GenericDataType] == [
        ("NUMERIC", 0),
        ("STRING", 1),
        ("TEMPORAL", 2),
        ("BOOLEAN", 3),
        ("MULTI_VALUE", 4),
    ]

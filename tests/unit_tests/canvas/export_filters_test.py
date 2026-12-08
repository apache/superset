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
from pathlib import Path
from typing import Any

import pytest

from superset.canvas.export_filters import shape_runtime_filter
from superset.utils import json

CASES: list[dict[str, Any]] = json.loads(
    (
        Path(__file__).parents[3]
        / "superset-frontend/src/features/canvas/echarts/runtimeFilterCases.json"
    ).read_text()
)


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_shape_rule_matches_frontend_cases(case: dict[str, Any]) -> None:
    assert shape_runtime_filter(case["value"]) == case["expected"]

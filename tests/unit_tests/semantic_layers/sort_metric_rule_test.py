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

"""The shared rule for a sort by a metric the query does not select."""

from typing import Any

import pytest

from superset.semantic_layers.ordering import unselected_sort_metric


@pytest.mark.parametrize(
    "orderby,expected",
    [
        ([["orders", False]], "orders"),
        ([("revenue", True), ("orders", False)], "orders"),
        ([["revenue", True]], None),
        ([["region", True]], None),
        ([["both", True]], None),
        ([[], "orders", None, ["orders", False]], "orders"),
    ],
    ids=["unselected", "second-key", "selected", "dimension", "name-clash", "junk"],
)
def test_unselected_sort_metric(orderby: list[Any], expected: str | None) -> None:
    """Return the first metric sort key the query omits, skipping malformed keys."""
    assert (
        unselected_sort_metric(
            orderby,
            selected_metrics=["revenue"],
            metric_names={"revenue", "orders", "both"},
            dimension_names={"region", "both"},
        )
        == expected
    )

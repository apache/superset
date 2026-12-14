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
"""The version skip check compares dashboard metadata as the change log does."""

from typing import Any

import pytest

from superset.utils import json
from superset.versioning.factory import _dashboard_json_metadata_matches


@pytest.mark.parametrize(
    ("pre", "post"),
    [
        (None, json.dumps({"label_colors": {}, "refresh_frequency": 0})),
        ("", json.dumps({"color_scheme": ""})),
        (
            json.dumps({"color_scheme": "a", "color_scheme_domain": ["#000"]}),
            json.dumps({"color_scheme_domain": ["#111"], "color_scheme": "a"}),
        ),
        (
            json.dumps({"map_label_colors": {}}),
            json.dumps({"map_label_colors": {"East": "#1FA8C9"}}),
        ),
    ],
)
def test_unrecorded_metadata_changes_match(pre: Any, post: Any) -> None:
    assert _dashboard_json_metadata_matches(pre, post)


@pytest.mark.parametrize(
    ("pre", "post"),
    [
        (json.dumps({}), json.dumps({"refresh_frequency": 300})),
        (json.dumps({"color_scheme": "a"}), json.dumps({"color_scheme": "b"})),
        (json.dumps({"label_colors": {}}), json.dumps({"label_colors": {"x": "#f00"}})),
        ("not json", "also not json"),
        ("[1]", "[2]"),
        ("not json", None),
        # A missing key and null differ in stored state: a missing
        # cross_filters_enabled is enabled, null is disabled.
        (json.dumps({}), json.dumps({"cross_filters_enabled": None})),
        (json.dumps({"cross_filters_enabled": None}), json.dumps({})),
        (json.dumps({"label_colors": {}}), json.dumps({})),
    ],
)
def test_recorded_or_unparsed_changes_do_not_match(pre: Any, post: Any) -> None:
    assert not _dashboard_json_metadata_matches(pre, post)


def test_identical_unparsed_values_match() -> None:
    assert _dashboard_json_metadata_matches("not json", "not json")

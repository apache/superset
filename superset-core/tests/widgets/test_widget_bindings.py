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

from dataclasses import fields

from superset_core.widgets import BindingRequest, Widget


def test_a_widget_type_leaves_its_bindings_to_the_host_by_default() -> None:
    request = BindingRequest(None, None, {"dataBinding": {"datasetId": 1}})

    assert Widget.build_bindings(request) is None


def test_a_request_names_where_the_host_read_the_widget_and_nothing_else() -> None:
    request = BindingRequest("7", "chart-1", {"version": "abc"})

    assert request.widget_id is None
    assert request.props == {"version": "abc"}
    assert {field.name for field in fields(BindingRequest)} == {
        "canvas_id",
        "placement_id",
        "props",
        "widget_id",
    }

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
"""Names the widget layer took over stay importable from their Canvas modules."""

from types import ModuleType

import pytest

from superset.canvas import data as canvas_data, field_metadata as canvas_fields
from superset.canvas.definition import ops
from superset.widgets import data, field_metadata, validation


@pytest.mark.parametrize(
    ("old", "new", "name"),
    [
        (ops, validation, "bound_sources"),
        (ops, validation, "checked_props"),
        (ops, validation, "current_props"),
        (ops, validation, "current_selection_version"),
        (ops, validation, "entity_props"),
        (ops, validation, "installed_semantic_providers"),
        (ops, validation, "newly_unreadable"),
        (ops, validation, "retitled_only"),
        (ops, validation, "saved_props"),
        (ops, validation, "unreadable_datasets"),
        (ops, validation, "unreadable_semantic_views"),
        (ops, validation, "unsupported_bindings"),
        (ops, validation, "unsupported_semantic_views"),
        (ops, validation, "with_selection_versions"),
        (ops, validation, "WidgetContentError"),
        (canvas_data, data, "FILTER_VERSION_CHANGED"),
        (canvas_data, data, "FILTER_VERSION_MISSING"),
        (canvas_data, data, "PlacementData"),
        (canvas_data, data, "query_context_payload"),
        (canvas_data, data, "QUERY_OPERATOR"),
        (canvas_data, data, "run_binding"),
        (canvas_data, data, "RuntimeFilter"),
        (canvas_data, data, "SEMANTIC_VIEW"),
        (canvas_data, data, "Source"),
        (canvas_data, data, "SOURCE_KEYS"),
        (canvas_data, data, "source_of"),
        (canvas_data, data, "TABLE"),
        (canvas_data, data, "temporal_columns"),
        (canvas_data, data, "VIEW_PROVIDER_MISSING"),
        (canvas_data, data, "VIEW_VERSION_CHANGED"),
        (canvas_fields, field_metadata, "bound_field_metadata"),
        (canvas_fields, field_metadata, "FieldCurrency"),
        (canvas_fields, field_metadata, "FieldMetadata"),
    ],
)
def test_moved_name_is_reexported(old: ModuleType, new: ModuleType, name: str) -> None:
    assert getattr(old, name) is getattr(new, name)

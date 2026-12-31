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
"""Canvas request shape and compatibility imports for shared widget data."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from superset.widgets.data import (
    FILTER_VERSION_CHANGED,
    FILTER_VERSION_MISSING,
    PlacementData,
    query_context_payload,
    QUERY_OPERATOR,
    run_binding,
    RuntimeFilter,
    SEMANTIC_VIEW,
    Source,
    SOURCE_KEYS,
    source_of,
    TABLE,
    temporal_columns,
    VIEW_PROVIDER_MISSING,
    VIEW_VERSION_CHANGED,
)

__all__ = (
    "PlacementDataRequest",
    "FILTER_VERSION_CHANGED",
    "FILTER_VERSION_MISSING",
    "PlacementData",
    "RuntimeFilter",
    "QUERY_OPERATOR",
    "SEMANTIC_VIEW",
    "Source",
    "SOURCE_KEYS",
    "TABLE",
    "query_context_payload",
    "run_binding",
    "source_of",
    "temporal_columns",
    "VIEW_PROVIDER_MISSING",
    "VIEW_VERSION_CHANGED",
)


class PlacementDataRequest(BaseModel):
    """Runtime filters supplied when reading a canvas placement's data."""

    model_config = ConfigDict(extra="forbid")

    runtime_filters: list[RuntimeFilter] = Field(default_factory=list, max_length=100)

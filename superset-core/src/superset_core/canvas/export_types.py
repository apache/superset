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

"""Result and metadata types returned by the canvas export API."""

from dataclasses import dataclass
from uuid import UUID

from superset_core.exports.types import AppliedFilter, ChartQueryResult, SkipReason


@dataclass(frozen=True)
class CanvasWidgetResult:
    """Query results for one canvas widget, or the reason it was skipped."""

    node_id: str
    widget_id: UUID | None  # The widget entity, when the placement holds one.
    title: str  # Widget entity name, else the node id.
    queries: list[ChartQueryResult]
    skipped_reason: SkipReason | None


@dataclass(frozen=True)
class CanvasExportInfo:
    """Canvas metadata that accompanies an export."""

    title: str
    url: str  # Absolute URL of the canvas page, without filter state.
    applied_filters: list[AppliedFilter]

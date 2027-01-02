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
from typing import Any, NotRequired, Optional, TypedDict

from superset.utils.core import DatasourceType


class TemporaryExploreState(TypedDict):
    owner: Optional[int]
    datasource_id: int
    datasource_type: DatasourceType
    chart_id: Optional[int]
    form_data: str
    duplicate_preview: NotRequired[dict[str, Any]]
    dashboard_id: NotRequired[Optional[int]]

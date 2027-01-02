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

"""MCP-facing entry points for native filters hidden from dashboard viewers.

The rules live in ``superset.dashboards.hidden_filters`` so that MCP, REST and
the UI paths share one definition of "hidden" and of "editor".
"""

from __future__ import annotations

from superset.dashboards.hidden_filters import (  # noqa: F401
    fixed_filter_count,
    hidden_filter_ids,
    hidden_native_filters_enabled,
    HIDDEN_NATIVE_FILTERS_FLAG,
    is_filter_hidden,
    native_filter_configs,
    user_can_edit_dashboard,
    viewer_hidden_filter_ids,
)

HIDDEN_FIELD_DESCRIPTION = "True hides from viewers, false unhides; still applies."

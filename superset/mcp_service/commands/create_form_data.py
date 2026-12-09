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

"""
MCP-specific form data command that extends the base CreateFormDataCommand
"""

from typing import Any

from superset.commands.explore.form_data.create import CreateFormDataCommand
from superset.commands.explore.form_data.parameters import CommandParameters
from superset.commands.explore.form_data.state import TemporaryExploreState
from superset.utils.core import get_user_id


class MCPCreateFormDataCommand(CreateFormDataCommand):
    """
    MCP-specific CreateFormDataCommand that uses user_id instead of session._id
    """

    def __init__(
        self,
        cmd_params: CommandParameters,
        *,
        duplicate_preview: dict[str, Any] | None = None,
    ) -> None:
        """Accept only server-authored duplicate handoff metadata."""
        super().__init__(cmd_params)
        self._duplicate_preview: dict[str, Any] | None = duplicate_preview

    def _prepare_state(self, state: TemporaryExploreState) -> TemporaryExploreState:
        """Keep provenance outside the native Explore form_data."""
        if self._duplicate_preview is not None:
            state["duplicate_preview"] = self._duplicate_preview
        return state

    def _get_session_id(self) -> str:
        """Override to use user_id instead of Flask session for MCP context."""
        return str(get_user_id())

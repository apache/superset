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

"""The dashboard governance tools deliver their ``ctx.info`` log messages.

``Context.info`` is a coroutine function: called without ``await`` it never
runs, and the client receives no log message.
"""

from typing import Any
from unittest.mock import patch

import pytest
from fastmcp import Client

DAO_GET: str = "superset.daos.dashboard.DashboardDAO.get_by_id_or_slug"


@pytest.mark.parametrize(
    ("tool_name", "request_body", "expected_log"),
    [
        (
            "manage_dashboard_certification",
            {"identifier": 42},
            "Managing dashboard certification: identifier=42",
        ),
        (
            "manage_dashboard_owners",
            {"identifier": 42, "add_owner_ids": [7]},
            "Managing dashboard owners: identifier=42",
        ),
        (
            "manage_dashboard_roles",
            {"identifier": 42, "add_role_ids": [3]},
            "Managing dashboard roles: identifier=42",
        ),
    ],
)
@pytest.mark.asyncio
async def test_governance_tool_ctx_info_reaches_client(
    mcp_server: object,
    tool_name: str,
    request_body: dict[str, Any],
    expected_log: str,
) -> None:
    """The first ``ctx.info`` of each tool arrives as a client log message.

    The dashboard lookup returns nothing, so each call ends right after that
    first log with a not-found response.
    """
    messages: list[str] = []

    async def log_handler(message: Any) -> None:
        messages.append(str(getattr(message, "data", message)))

    with patch(DAO_GET, return_value=None):
        async with Client(mcp_server, log_handler=log_handler) as client:
            await client.call_tool(tool_name, {"request": request_body})

    assert any(expected_log in message for message in messages), messages

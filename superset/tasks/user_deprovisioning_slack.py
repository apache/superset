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
"""Slack adapter for ``USER_DEPROVISIONING_PROVIDER``.

Treats a deactivated Slack account as a departed user. It reuses the Slack
connection configured for Alerts & Reports (``SLACK_API_TOKEN``) and needs the
``users:read`` and ``users:read.email`` bot scopes.
"""

from __future__ import annotations

from collections.abc import Collection

from superset.tasks.user_deprovisioning import DeprovisioningStatus


class SlackUserDeprovisioningProvider:
    """Reports ``True`` for emails whose Slack accounts are all deactivated.

    Bots are ignored. Guests are left unknown: they are often contractors or
    external partners whose Slack state says nothing about a Superset account.
    """

    def statuses(self, emails: Collection[str]) -> DeprovisioningStatus:
        # Lazy: importing this module from superset_config.py must not load
        # Superset models before the app exists.
        from superset.utils.slack import get_slack_client, get_team_id

        # users.list plus local matching keeps Superset emails out of Slack
        # requests; users.lookupByEmail would send each one.
        active: dict[str, bool] = {}
        guests: set[str] = set()
        total = 0
        # Org-scoped tokens need the workspace, as for Alerts & Reports.
        for page in get_slack_client().users_list(limit=200, team_id=get_team_id()):
            for member in page["members"]:
                total += 1
                if member.get("is_bot") or member.get("id") == "USLACKBOT":
                    continue
                email = (member.get("profile") or {}).get("email", "").strip().lower()
                if not email:
                    continue
                if member.get("is_restricted") or member.get("is_ultra_restricted"):
                    guests.add(email)
                    continue
                # Several accounts can share an email: any live one counts.
                active[email] = active.get(email, False) or not member.get("deleted")
        if not total:
            raise RuntimeError("Slack returned no users")
        wanted = {email.strip().lower() for email in emails}
        return {
            email: not alive
            for email, alive in active.items()
            if email in wanted and email not in guests
        }

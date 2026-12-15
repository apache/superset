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
"""Google Workspace provider for ``USER_DEPROVISIONING_PROVIDER``.

Reads the domain's user directory through the Admin SDK Directory API
(read-only scope) and reports suspended or archived accounts, and accounts
that no longer exist in one of the configured domains, as deprovisioned.
Requires ``google-auth``, which Superset's base requirements already pin.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

_SCOPE = "https://www.googleapis.com/auth/admin.directory.user.readonly"
_USERS_URL = "https://admin.googleapis.com/admin/directory/v1/users"


class GoogleWorkspaceProvider:
    """
    :param service_account_info: parsed service account key (a dict). Load it
        from a secret store or environment variable, never from source control.
    :param domains: only emails in these domains can be reported as deprovisioned
        for being absent from the directory; other emails stay unknown.
    :param subject: admin email to impersonate with domain-wide delegation.
        Leave unset when the service account itself holds a directory admin role.
    """

    def __init__(
        self,
        service_account_info: Mapping[str, Any],
        domains: Sequence[str],
        subject: str | None = None,
    ) -> None:
        self._info = dict(service_account_info)
        self._domains = {d.strip().lower() for d in domains}
        self._subject = subject

    def _session(self) -> Any:
        try:
            from google.auth.transport.requests import AuthorizedSession
            from google.oauth2 import service_account
        except ImportError as ex:  # pragma: no cover
            raise RuntimeError(
                "GoogleWorkspaceProvider requires the google-auth package"
            ) from ex
        credentials = service_account.Credentials.from_service_account_info(  # type: ignore[no-untyped-call,unused-ignore]
            self._info, scopes=[_SCOPE], subject=self._subject
        )
        return AuthorizedSession(credentials)  # type: ignore[no-untyped-call,unused-ignore]

    def _directory(self) -> dict[str, bool]:
        """Map every known address (primary and aliases) to suspended/archived."""
        session = self._session()
        directory: dict[str, bool] = {}
        params: dict[str, Any] = {
            "customer": "my_customer",
            "maxResults": 500,
            "fields": (
                "nextPageToken,users(primaryEmail,suspended,archived,"
                "aliases,nonEditableAliases)"
            ),
        }
        while True:
            response = session.get(_USERS_URL, params=params, timeout=30)
            response.raise_for_status()
            body = response.json()
            for entry in body.get("users", []):
                gone = bool(entry.get("suspended") or entry.get("archived"))
                addresses = [
                    entry["primaryEmail"],
                    *entry.get("aliases", []),
                    *entry.get("nonEditableAliases", []),
                ]
                for address in addresses:
                    directory[address.strip().lower()] = gone
            token = body.get("nextPageToken")
            if not token:
                return directory
            params["pageToken"] = token

    def __call__(self, emails: Collection[str]) -> dict[str, bool]:
        directory = self._directory()
        # An empty listing means a wrong customer or missing permission, not
        # that everyone left. Never turn it into "deprovision everybody".
        if not directory:
            raise RuntimeError("Google directory returned no users")
        status: dict[str, bool] = {}
        for email in emails:
            email = email.strip().lower()
            local, _, domain = email.rpartition("@")
            if domain not in self._domains:
                if email in directory:
                    status[email] = directory[email]
                continue
            # The API documents `aliases` and `nonEditableAliases` but not where
            # secondary-domain addresses appear, so try the same local part on
            # every configured domain before calling the user gone.
            found = [
                directory[f"{local}@{d}"]
                for d in (domain, *sorted(self._domains))
                if f"{local}@{d}" in directory
            ]
            status[email] = found[0] if found else True
        return status

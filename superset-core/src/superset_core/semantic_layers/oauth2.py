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

"""Configuration for the host-managed authorization-code and refresh flow."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from superset_core.semantic_layers.context import SemanticCredentials


@dataclass(frozen=True, kw_only=True)
class OAuth2Config:
    """Trusted provider settings; include every credential-bearing resource origin.

    The host fingerprints this complete value when staging credentials. Providers
    must include destinations and audience even when they differ from OAuth URLs.
    Tokens and client secrets must never appear in result-cache identity material.
    """

    authorization_url: str
    token_url: str
    client_id: str
    resource_origins: tuple[str, ...]
    client_secret: str | None = field(default=None, repr=False)
    scopes: tuple[str, ...] = ()
    audience: str | None = None
    client_auth: Literal["client_secret_basic", "client_secret_post", "none"] = (
        "client_secret_basic"
    )


@dataclass(frozen=True, kw_only=True)
class OAuth2Credentials(SemanticCredentials):
    """Personal bearer credential resolved and refreshed by the host."""

    access_token: str = field(repr=False)
    token_type: str = "Bearer"  # noqa: S105

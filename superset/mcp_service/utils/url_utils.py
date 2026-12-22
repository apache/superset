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
URL utilities for MCP service
"""

import logging
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from flask import current_app

logger = logging.getLogger(__name__)

# Hostnames that indicate a development/local environment
LOCAL_HOSTNAMES = {"localhost", "127.0.0.1", "0.0.0.0"}  # noqa: S104


def _is_local_url(url: str) -> bool:
    """Check if a URL points to a local/development host."""
    try:
        parsed = urlparse(url)
        return parsed.hostname in LOCAL_HOSTNAMES if parsed.hostname else True
    except Exception:
        return True


def get_superset_base_url() -> str:
    """
    Get the Superset base URL from configuration.

    Returns:
        Base URL for Superset web server (e.g., "http://localhost:9001")
    """
    default_url = "http://localhost:9001"

    try:
        config = current_app.config
        if user_friendly_url := config["WEBDRIVER_BASEURL_USER_FRIENDLY"]:
            return user_friendly_url.rstrip("/")
        return default_url
    except Exception:
        return default_url


def is_soft_deleted(obj: Any) -> bool:
    """Whether an object is in the trash: its pages no longer resolve."""
    deleted_at = getattr(obj, "deleted_at", None)
    return isinstance(deleted_at, datetime) or (
        isinstance(deleted_at, str) and bool(deleted_at)
    )


def resolvable_url(obj: Any, url: str | None) -> str | None:
    """Return ``url`` only if it can resolve; a trashed object's page cannot."""
    return None if url is None or is_soft_deleted(obj) else url


def chart_explore_url(chart: Any, *, check_access: bool = False) -> str | None:
    """Explore URL for a chart, or None when the link would not resolve.

    A trashed chart has no Explore page. With ``check_access``, a chart the
    calling user cannot open (for example one reached through a dashboard
    listing) gets no link either.
    """
    chart_id = getattr(chart, "id", None)
    if not chart_id or is_soft_deleted(chart):
        return None
    if check_access and not can_open_chart(chart):
        return None
    return f"{get_superset_base_url()}/explore/?slice_id={chart_id}"


def can_open_chart(chart: Any) -> bool:
    """Whether the calling user can open the chart; an unknown answer is no."""
    from superset import security_manager

    try:
        return bool(security_manager.can_access_chart(chart))
    except Exception:  # noqa: BLE001 - an unknown answer is not access
        logger.debug("Could not check access to chart %s", getattr(chart, "id", None))
        return False


def extract_permalink_key_from_url(url: str | None) -> str | None:
    """Extract the permalink key from an explore permalink URL.

    Matches the /explore/p/<key>/ pattern produced by
    CreateExplorePermalinkCommand.  Returns the key, or None if the URL
    does not follow that pattern.
    """
    if not url:
        return None
    path = urlparse(url).path
    parts = [p for p in path.split("/") if p]
    if len(parts) >= 3 and parts[-3] == "explore" and parts[-2] == "p":
        return parts[-1]
    return None


def get_mcp_service_url() -> str:
    """
    Get the MCP service base URL where screenshot endpoints are served.

    In production, the MCP service is typically accessed via the main
    Superset URL with /mcp prefix. In development,
    it's accessed directly on port 5008.

    Returns:
        Base URL for MCP service endpoints
    """
    try:
        config = current_app.config

        # Check for explicit MCP_SERVICE_URL first (allows override)
        mcp_service_url = config.get("MCP_SERVICE_URL")
        if mcp_service_url:
            return mcp_service_url

        # In production, MCP service is accessed via main URL with /mcp prefix
        # WEBDRIVER_BASEURL_USER_FRIENDLY is the user-facing URL for the instance
        if (
            user_friendly_url := config["WEBDRIVER_BASEURL_USER_FRIENDLY"]
        ) and not _is_local_url(user_friendly_url):
            base_url = user_friendly_url.rstrip("/")
            return f"{base_url}/mcp"

    except Exception as e:
        logger.debug("Config access failed: %s", e)

    # Development fallback - direct access to MCP service on port 5008
    return "http://localhost:5008"

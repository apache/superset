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
``is_item_public`` is called directly by flask_appbuilder's ``@protect()``
decorator -- ahead of any of Superset's own API exception handling -- to
decide whether a protected endpoint is publicly accessible. If the
public-role lookup it performs hits a database connection failure (e.g. the
metadata database rejects the connection), that failure used to propagate
past every SIP-40 exception handler and surface as a bare unhandled 500.
"""

from unittest.mock import patch

import pytest
from flask_appbuilder.security.sqla.manager import SecurityManager
from sqlalchemy.exc import OperationalError

from superset.security.manager import SupersetSecurityManager


@pytest.fixture
def security_manager() -> SupersetSecurityManager:
    return SupersetSecurityManager.__new__(SupersetSecurityManager)


def test_is_item_public_returns_base_result(
    security_manager: SupersetSecurityManager,
) -> None:
    with patch.object(SecurityManager, "is_item_public", return_value=True) as base:
        assert security_manager.is_item_public("can_read", "Dashboard") is True
        base.assert_called_once_with("can_read", "Dashboard")


def test_is_item_public_false_when_not_public(
    security_manager: SupersetSecurityManager,
) -> None:
    with patch.object(SecurityManager, "is_item_public", return_value=False):
        assert security_manager.is_item_public("can_read", "Dashboard") is False


def test_is_item_public_treats_db_connection_failure_as_not_public(
    security_manager: SupersetSecurityManager,
) -> None:
    """
    A connection-level failure (e.g. auth rejected by the metadata DB) while
    looking up the public role must not raise: it's treated as "not public"
    so the request falls through to normal authentication instead of a 500.
    """
    with patch.object(
        SecurityManager,
        "is_item_public",
        side_effect=OperationalError(
            "connect", {}, Exception("FATAL: password authentication failed")
        ),
    ):
        assert security_manager.is_item_public("can_read", "Dashboard") is False


def test_is_item_public_reraises_unrelated_errors(
    security_manager: SupersetSecurityManager,
) -> None:
    with patch.object(
        SecurityManager, "is_item_public", side_effect=ValueError("boom")
    ):
        with pytest.raises(ValueError, match="boom"):
            security_manager.is_item_public("can_read", "Dashboard")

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
metadata database rejects the connection), it must surface as a typed
``SupersetGenericErrorException`` (500) handled by the app-level error
handler, rather than an unhandled error or a masked 401.
"""

from unittest.mock import patch

import pytest
from flask_appbuilder.security.sqla.manager import SecurityManager
from sqlalchemy.exc import OperationalError

from superset.errors import ErrorLevel, SupersetErrorType
from superset.exceptions import SupersetGenericErrorException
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


def test_is_item_public_raises_typed_error_on_db_connection_failure(
    security_manager: SupersetSecurityManager,
) -> None:
    """
    A connection-level failure while looking up the public role must raise a
    typed 500 (not return False), so it is neither masked as a 401 nor
    followed by a second unhandled failure in ``has_access``.
    """
    with patch.object(
        SecurityManager,
        "is_item_public",
        side_effect=OperationalError(
            "connect", {}, Exception("FATAL: password authentication failed")
        ),
    ):
        with pytest.raises(SupersetGenericErrorException) as exc_info:
            security_manager.is_item_public("can_read", "Dashboard")

    assert exc_info.value.status == 500
    assert exc_info.value.error.error_type == SupersetErrorType.GENERIC_BACKEND_ERROR
    assert exc_info.value.error.level == ErrorLevel.ERROR
    assert isinstance(exc_info.value.__cause__, OperationalError)


def test_is_item_public_reraises_unrelated_errors(
    security_manager: SupersetSecurityManager,
) -> None:
    with patch.object(
        SecurityManager, "is_item_public", side_effect=ValueError("boom")
    ):
        with pytest.raises(ValueError, match="boom"):
            security_manager.is_item_public("can_read", "Dashboard")

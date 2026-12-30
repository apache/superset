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
"""The ``roles`` on ``UserCreated`` / ``UserUpdated`` describe the write they
record.

``UserApi.post``/``put`` call ``pre_add``/``pre_update``, then the
``datamodel`` write that commits, then ``post_add``/``post_update``. These
tests make the same calls, with another edit committed between the write and
the ``post_*`` hook.
"""

from __future__ import annotations

import logging
from unittest.mock import MagicMock, patch, PropertyMock

import pytest
from flask_appbuilder.security.sqla.models import User

from superset import db
from superset.security.manager import _capture_user_role_names
from tests.unit_tests.fixtures.common import after_each  # noqa: F401
from tests.unit_tests.security.test_superset_user_api_subject_sync import (
    _api_for,
    _make_pending_user,
    _make_persisted_user,
)

MANAGER_LOGGER = "superset.security.manager"


def _clear_roles_in_a_later_edit(user: User) -> None:
    user.roles = []
    db.session.commit()


@patch("superset.security.manager._log_audit_event")
def test_user_created_keeps_its_roles_when_a_later_edit_lands_first(
    audit: MagicMock,
    after_each: None,  # noqa: F811
) -> None:
    user = _make_pending_user("audit_roles_created")
    api = _api_for()

    api.pre_add(user)
    api.datamodel.add(user)
    _clear_roles_in_a_later_edit(user)
    api.post_add(user)

    assert audit.call_args.args[0] == "UserCreated"
    assert audit.call_args.args[1]["roles"] == ["Admin"]


@patch("superset.security.manager._log_audit_event")
def test_user_updated_keeps_its_roles_when_a_later_edit_lands_first(
    audit: MagicMock,
    after_each: None,  # noqa: F811
) -> None:
    user = _make_persisted_user("audit_roles_updated")
    api = _api_for()

    api.pre_update(user, {})
    api.datamodel.edit(user)
    _clear_roles_in_a_later_edit(user)
    api.post_update(user)

    assert audit.call_args.args[0] == "UserUpdated"
    assert audit.call_args.args[1]["roles"] == ["Admin"]


@pytest.mark.parametrize("hook", ["post_add", "post_update"])
@patch("superset.security.manager._log_audit_event")
def test_user_record_is_written_without_reading_roles_again(
    audit: MagicMock, hook: str
) -> None:
    """The hooks run after the commit, so they do not load the roles; a user
    whose roles were never captured is recorded with ``roles`` unset."""
    api = _api_for()
    user = MagicMock(spec=User)
    type(user).roles = PropertyMock(side_effect=RuntimeError("lookup failed"))

    getattr(api, hook)(user)

    assert audit.call_args.args[1]["roles"] is None


def test_capturing_roles_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    user = User(id=7, username="audit_roles_unreadable")

    with (
        patch(
            "superset.security.manager.object_session",
            side_effect=RuntimeError("lookup failed"),
        ),
        caplog.at_level(logging.WARNING, logger=MANAGER_LOGGER),
    ):
        _capture_user_role_names(user)

    assert "Could not read the roles of user 7 for the audit record" in caplog.text
    assert "lookup failed" in caplog.text
    assert not hasattr(user, "_audit_role_names")


def test_capturing_roles_does_not_flush_the_pending_edit(
    after_each: None,  # noqa: F811
) -> None:
    """``pre_update`` runs with the edit pending; loading the roles for the
    record leaves it pending for the save to write."""
    user = _make_persisted_user("audit_roles_no_flush")
    db.session.expire(user)
    user.first_name = "Edited"

    _capture_user_role_names(user)

    assert user in db.session.dirty
    assert user._audit_role_names == ["Admin"]

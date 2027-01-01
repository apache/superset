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
"""Optional ``If-Match`` on the version-restore endpoints.

A restore carrying a stale ``If-Match`` is refused with 412, the same contract
as a stale conditional dataset PUT; a matching token or no header at all
restores as before. The route, its authorization wrappers, the command workflow
and the precondition check are real. The entity lookup, row lock, version
resolution and revert are boundary doubles.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from flask.testing import FlaskClient
from pytest_mock import MockerFixture
from werkzeug.test import TestResponse

from superset import security_manager
from superset.app import SupersetApp
from superset.commands.chart.restore_version import RestoreChartVersionCommand
from superset.commands.dashboard.restore_version import RestoreDashboardVersionCommand
from superset.commands.dataset.restore_version import RestoreDatasetVersionCommand
from superset.commands.version_restore import BaseRestoreVersionCommand
from superset.daos.version import VersionDAO
from superset.extensions import event_logger, feature_flag_manager
from superset.versioning.api_helpers import EntityVersionInfo

ENTITY_UUID: str = "8b8c9f00-0000-4000-8000-000000000001"
VERSION_UUID: str = "8b8c9f00-0000-4000-8000-000000000002"
LIVE_VERSION_UUID: str = "8b8c9f00-0000-4000-8000-0000000000aa"
STALE_VERSION_UUID: str = "8b8c9f00-0000-4000-8000-0000000000bb"

COMMANDS: dict[str, type[BaseRestoreVersionCommand]] = {
    "chart": RestoreChartVersionCommand,
    "dashboard": RestoreDashboardVersionCommand,
    "dataset": RestoreDatasetVersionCommand,
}


@pytest.fixture
def restore_doubles(
    mocker: MockerFixture, app: SupersetApp, full_api_access: None
) -> SimpleNamespace:
    """Stub the restore's data access and return the doubles to assert on."""
    mocker.patch.dict(app.config, {"ENABLE_VERSIONING_CAPTURE": True})
    mocker.patch.dict(feature_flag_manager._feature_flags, {"VERSION_HISTORY": True})
    mocker.patch.object(event_logger, "log")
    mocker.patch.object(security_manager, "is_guest_user", return_value=False)

    entity: SimpleNamespace = SimpleNamespace(
        id=1,
        uuid=UUID(ENTITY_UUID),
        json_metadata=None,
        extra=None,
        slug="live-slug",
        database_id=1,
        catalog=None,
        schema="public",
        table_name="live_table",
    )
    mocker.patch.object(BaseRestoreVersionCommand, "validate", return_value=entity)
    for command_cls in COMMANDS.values():
        mocker.patch.object(command_cls, "_lock_dependencies")
    mock_db: MagicMock = mocker.patch("superset.commands.version_restore.db")
    query: MagicMock = mock_db.session.query.return_value
    for step in ("populate_existing", "enable_eagerloads", "filter_by"):
        getattr(query, step).return_value = query
    query.with_for_update.return_value = query
    query.one_or_none.return_value = entity
    # The base fetches the target snapshot once through
    # filter(...).one_or_none() and hands it to the identity check and
    # the engine. Give it the live entity's own identity so the check
    # is a no-op here (the restore does not move the entity); the
    # refusal itself is covered in test_base_restore_version_command.
    query.filter.return_value.one_or_none.return_value = SimpleNamespace(
        operation_type=1,
        slug=entity.slug,
        json_metadata=entity.json_metadata,
        database_id=entity.database_id,
        catalog=entity.catalog,
        schema=entity.schema,
        table_name=entity.table_name,
    )
    mocker.patch(
        "superset.commands.version_restore.resolve_version", return_value=(0, 5)
    )
    revert: MagicMock = mocker.patch(
        "superset.commands.version_restore.restore_version",
        return_value=SimpleNamespace(entity=entity, skipped_slice_ids=[]),
    )
    version_info: MagicMock = mocker.patch(
        "superset.versioning.api_helpers.current_entity_version_info",
        return_value=EntityVersionInfo(
            version=1,
            transaction_id=2,
            version_uuid=LIVE_VERSION_UUID,
            entity_uuid=UUID(ENTITY_UUID),
        ),
    )
    mocker.patch.object(
        VersionDAO, "current_live_version_uuid", return_value=UUID(LIVE_VERSION_UUID)
    )
    return SimpleNamespace(revert=revert, version_info=version_info)


def _restore(
    client: FlaskClient, resource: str, if_match: str | None = None
) -> TestResponse:
    headers: dict[str, str] = {} if if_match is None else {"If-Match": if_match}
    return client.post(
        f"/api/v1/{resource}/{ENTITY_UUID}/versions/{VERSION_UUID}/restore",
        headers=headers,
    )


@pytest.mark.parametrize("resource", list(COMMANDS))
def test_restore_with_stale_if_match_returns_412(
    client: FlaskClient, restore_doubles: SimpleNamespace, resource: str
) -> None:
    """A token from before a concurrent edit is refused and nothing reverts."""
    response: TestResponse = _restore(client, resource, f'"{STALE_VERSION_UUID}"')

    assert response.status_code == 412, response.json
    assert resource in response.json["message"]
    assert response.headers["ETag"] == f'"{LIVE_VERSION_UUID}"'
    restore_doubles.revert.assert_not_called()
    # The check must read the validator under its lock, like the dataset PUT.
    assert restore_doubles.version_info.call_args.kwargs["lock_for_stale_check"]


@pytest.mark.parametrize("resource", list(COMMANDS))
def test_restore_with_matching_if_match_proceeds(
    client: FlaskClient, restore_doubles: SimpleNamespace, resource: str
) -> None:
    """A token naming the live version restores, including the compressed
    ``"<uuid>:zstd"`` form Flask-Compress emits and the dashboard detail
    GET's charts-hash-suffixed form."""
    tokens: tuple[str, ...] = (
        f'"{LIVE_VERSION_UUID}"',
        f'"{LIVE_VERSION_UUID}:zstd"',
        # The dashboard detail GET's ``"<version uuid>-<charts hash>"`` form.
        f'"{LIVE_VERSION_UUID}-9e107d9d372bb6826bd81d3542a419d6"',
    )
    for token in tokens:
        response: TestResponse = _restore(client, resource, token)

        assert response.status_code == 200, response.json
        assert response.headers["ETag"] == f'"{LIVE_VERSION_UUID}"'
    assert restore_doubles.revert.call_count == len(tokens)


@pytest.mark.parametrize("resource", list(COMMANDS))
def test_restore_without_if_match_proceeds_unconditionally(
    client: FlaskClient, restore_doubles: SimpleNamespace, resource: str
) -> None:
    """No header keeps the original behavior, with no extra validator read."""
    response: TestResponse = _restore(client, resource)

    assert response.status_code == 200, response.json
    restore_doubles.revert.assert_called_once()
    restore_doubles.version_info.assert_not_called()

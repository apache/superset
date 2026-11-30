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
"""Archive, list, restore and purge semantic views, and the layer write locks."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import prison
import pytest
import sqlalchemy as sa
from flask.testing import FlaskClient
from sqlalchemy.engine import Connection
from sqlalchemy.exc import OperationalError

from superset import db, security_manager
from superset.commands.semantic_layer.delete import DeleteSemanticLayerCommand
from superset.commands.semantic_layer.exceptions import (
    SemanticLayerDeleteSoftDeletedViewsExistFailedError,
    SemanticLayerDeleteViewsExistFailedError,
)
from superset.daos.semantic_layer import SemanticLayerDAO, SemanticViewDAO
from superset.extensions import feature_flag_manager
from superset.models.helpers import skip_visibility_filter
from superset.semantic_layers.models import SemanticLayer, SemanticView

FLAGS: dict[str, bool] = {"SEMANTIC_LAYERS": True, "SOFT_DELETE": True}


@pytest.fixture
def flags_on() -> Iterator[None]:
    """Turn on semantic layers and soft delete for the request and the commands."""

    def resolve(name: str, default: bool) -> bool:
        return FLAGS.get(name, default)

    with patch.object(feature_flag_manager, "_is_feature_enabled_func", resolve):
        yield


@pytest.fixture
def layer_with_view(app_context: None) -> Iterator[tuple[SemanticLayer, SemanticView]]:
    """A committed layer with one view, removed afterwards."""
    layer: SemanticLayer = SemanticLayer(
        name=f"soft-delete-{uuid.uuid4().hex[:8]}", type="test", configuration="{}"
    )
    db.session.add(layer)
    db.session.flush()
    view: SemanticView = SemanticView(
        name="Orders", semantic_layer_uuid=layer.uuid, configuration="{}"
    )
    db.session.add(view)
    db.session.commit()
    yield layer, view
    db.session.rollback()
    views: sa.Table = SemanticView.__table__  # pylint: disable=no-member
    with skip_visibility_filter(db.session, SemanticView):
        for leftover in (
            db.session.query(SemanticView)
            .filter(views.c.semantic_layer_uuid == layer.uuid)
            .all()
        ):
            db.session.delete(leftover)
    db.session.flush()
    db.session.delete(db.session.get(SemanticLayer, layer.uuid))
    db.session.commit()


def _deleted_at(view_id: int) -> Any:
    views: sa.Table = SemanticView.__table__  # pylint: disable=no-member
    return db.session.execute(
        sa.select(views.c.deleted_at).where(views.c.id == view_id)
    ).scalar_one_or_none()


@pytest.mark.usefixtures("flags_on")
def test_archive_list_restore_and_purge_through_the_api(
    test_client: FlaskClient,
    login_as_admin: None,
    layer_with_view: tuple[SemanticLayer, SemanticView],
) -> None:
    """A deleted view is archived, listed, restored, archived again and purged."""
    _, view = layer_with_view
    view_id: int = view.id
    view_uuid: str = str(view.uuid)
    perm: str = view.perm

    response = test_client.delete(f"/api/v1/semantic_view/{view_id}")
    assert response.status_code == 200
    db.session.expire_all()
    assert _deleted_at(view_id) is not None

    query: str = prison.dumps(
        {
            "filters": [
                {"col": "id", "opr": "semantic_view_deleted_state", "value": "only"}
            ],
            "order_column": "deleted_at",
            "order_direction": "desc",
        }
    )
    response = test_client.get(f"/api/v1/semantic_view/?q={query}")
    assert response.status_code == 200
    assert view_uuid in {row["uuid"] for row in response.json["result"]}

    # The layer delete dialog counts a layer's archived views this way.
    layer_query: str = prison.dumps(
        {
            "filters": [
                {
                    "col": "semantic_layer_uuid",
                    "opr": "eq",
                    "value": str(view.semantic_layer_uuid),
                },
                {"col": "id", "opr": "semantic_view_deleted_state", "value": "only"},
            ],
            "page_size": 1,
        }
    )
    response = test_client.get(f"/api/v1/semantic_view/?q={layer_query}")
    assert response.status_code == 200
    assert response.json["count"] == 1

    response = test_client.get("/api/v1/semantic_view/_info?q=(keys:!(permissions))")
    assert response.status_code == 200
    assert "can_write" in response.json["permissions"]

    response = test_client.post(f"/api/v1/semantic_view/{view_uuid}/restore")
    assert response.status_code == 200
    db.session.expire_all()
    assert _deleted_at(view_id) is None

    assert test_client.delete(f"/api/v1/semantic_view/{view_id}").status_code == 200
    response = test_client.post(f"/api/v1/semantic_view/{view_uuid}/purge")
    assert response.status_code == 200
    db.session.expire_all()
    with skip_visibility_filter(db.session, SemanticView):
        assert db.session.query(SemanticView).filter_by(id=view_id).count() == 0
    # MySQL outside READ COMMITTED deliberately keeps the permission (fail safe).
    if not security_manager._retain_shared_datasource_perm_for_isolation(  # pylint: disable=protected-access
        db.session.connection()
    ):
        assert (
            security_manager.find_permission_view_menu("datasource_access", perm)
            is None
        )


@pytest.mark.usefixtures("flags_on")
def test_layer_delete_distinguishes_live_and_archived_views(
    layer_with_view: tuple[SemanticLayer, SemanticView],
) -> None:
    """Live views and archived-only views both block, with different guidance."""
    layer, view = layer_with_view
    with (
        patch.object(SemanticLayer, "raise_for_access"),
        patch(
            "superset.commands.semantic_layer.delete.current_user_can_modify_object",
            return_value=True,
        ),
    ):
        with pytest.raises(SemanticLayerDeleteViewsExistFailedError) as live:
            DeleteSemanticLayerCommand(str(layer.uuid)).run()
        assert not isinstance(
            live.value, SemanticLayerDeleteSoftDeletedViewsExistFailedError
        )
        SemanticViewDAO.soft_delete([db.session.get(SemanticView, view.id)])
        db.session.commit()
        with pytest.raises(SemanticLayerDeleteSoftDeletedViewsExistFailedError):
            DeleteSemanticLayerCommand(str(layer.uuid)).run()


def _requires_row_locks() -> None:
    if db.engine.dialect.name not in {"postgresql", "mysql"}:
        pytest.skip("Row locks are only taken on PostgreSQL and MySQL")


def _set_short_lock_wait(connection: Connection) -> None:
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql("SET lock_timeout = '1s'")
    else:
        connection.exec_driver_sql("SET SESSION innodb_lock_wait_timeout = 1")


def test_layer_lock_makes_a_concurrent_view_write_wait(
    layer_with_view: tuple[SemanticLayer, SemanticView],
) -> None:
    """While one transaction holds the layer lock, another cannot take it."""
    _requires_row_locks()
    layer, _ = layer_with_view
    SemanticLayerDAO.lock(layer.uuid)
    layers: sa.Table = SemanticLayer.__table__  # pylint: disable=no-member
    try:
        with db.engine.connect() as other:
            _set_short_lock_wait(other)
            with pytest.raises(OperationalError):
                other.execute(
                    sa.select(layers.c.uuid)
                    .where(layers.c.uuid == layer.uuid)
                    .with_for_update()
                )
            other.rollback()
    finally:
        db.session.rollback()


def test_layer_delete_sees_a_view_committed_after_its_snapshot(
    layer_with_view: tuple[SemanticLayer, SemanticView],
) -> None:
    """A view added after the transaction's first read still blocks the delete.

    Under MySQL REPEATABLE READ a plain read would reuse the earlier snapshot
    and miss the view; the locking read sees it.
    """
    _requires_row_locks()
    layer, view = layer_with_view
    with skip_visibility_filter(db.session, SemanticView):
        db.session.delete(db.session.get(SemanticView, view.id))
    db.session.commit()
    views: sa.Table = SemanticView.__table__  # pylint: disable=no-member
    # Fix the snapshot, as the command's own lookups do.
    db.session.execute(sa.select(sa.func.count()).select_from(views)).scalar_one()
    with db.engine.begin() as other:
        other.execute(
            views.insert().values(
                uuid=uuid.uuid4(),
                name="Added concurrently",
                configuration_version=1,
                semantic_layer_uuid=layer.uuid,
            )
        )
    with (
        patch.object(SemanticLayer, "raise_for_access"),
        patch(
            "superset.commands.semantic_layer.delete.current_user_can_modify_object",
            return_value=True,
        ),
        # The count proves the locking read saw the view, not just the foreign
        # key refusing the delete afterwards.
        pytest.raises(
            SemanticLayerDeleteViewsExistFailedError, match="contains 1 semantic view"
        ),
    ):
        DeleteSemanticLayerCommand(str(layer.uuid)).run()
    assert db.session.get(SemanticLayer, layer.uuid) is not None


def test_twin_lookup_sees_a_view_committed_after_its_snapshot(
    layer_with_view: tuple[SemanticLayer, SemanticView],
) -> None:
    """Two writes of the same definition cannot both pass the uniqueness check."""
    _requires_row_locks()
    layer, view = layer_with_view
    with skip_visibility_filter(db.session, SemanticView):
        db.session.delete(db.session.get(SemanticView, view.id))
    db.session.commit()
    views: sa.Table = SemanticView.__table__  # pylint: disable=no-member
    db.session.execute(sa.select(sa.func.count()).select_from(views)).scalar_one()
    with db.engine.begin() as other:
        other.execute(
            views.insert().values(
                uuid=uuid.uuid4(),
                name="Twin",
                configuration="{}",
                configuration_version=1,
                semantic_layer_uuid=layer.uuid,
            )
        )
    try:
        assert SemanticViewDAO.find_twin("Twin", str(layer.uuid), {}) is not None
    finally:
        db.session.rollback()

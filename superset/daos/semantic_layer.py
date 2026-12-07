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

"""DAOs for semantic layer models."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy import func, or_
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import Query
from superset_core.semantic_layers.daos import (
    AbstractSemanticLayerDAO,
    AbstractSemanticViewDAO,
)

from superset import security_manager
from superset.daos.base import BaseDAO
from superset.extensions import db
from superset.models.helpers import skip_visibility_filter
from superset.semantic_layers.models import SemanticLayer, SemanticView
from superset.utils import json


class SemanticLayerDAO(BaseDAO[SemanticLayer], AbstractSemanticLayerDAO):
    """
    Data Access Object for SemanticLayer model.
    """

    model_cls = SemanticLayer

    @staticmethod
    def find_by_uuid(uuid_str: str) -> SemanticLayer | None:
        try:
            return (
                db.session.query(SemanticLayer)
                .filter(SemanticLayer.uuid == uuid_str)
                .one_or_none()
            )
        except (ValueError, StatementError):
            return None

    @classmethod
    def find_all(
        cls, skip_base_filter: bool = False, *, force_fetch: bool | None = None
    ) -> list[SemanticLayer]:
        query = cls._query(force_fetch)
        query = cls._apply_base_filter(query, skip_base_filter)
        if not security_manager.can_access_all_datasources():
            perms = security_manager.user_view_menu_names("datasource_access")
            query = query.filter(SemanticLayer.perm.in_(perms))
        return query.all()

    @classmethod
    def validate_uniqueness(cls, name: str) -> bool:
        """
        Validate that semantic layer name is unique.

        :param name: Semantic layer name
        :return: True if name is unique, False otherwise
        """
        query = db.session.query(SemanticLayer).filter(SemanticLayer.name == name)
        return not db.session.query(query.exists()).scalar()

    @classmethod
    def validate_update_uniqueness(cls, layer_uuid: str, name: str) -> bool:
        """
        Validate that semantic layer name is unique for updates.

        :param layer_uuid: UUID of the semantic layer being updated
        :param name: New name to validate
        :return: True if name is unique, False otherwise
        """
        query = db.session.query(SemanticLayer).filter(
            SemanticLayer.name == name,
            SemanticLayer.uuid != layer_uuid,
        )
        return not db.session.query(query.exists()).scalar()

    @classmethod
    def lock(cls, layer_uuid: Any) -> None:
        """Lock the layer row for the rest of the transaction.

        Writes that add, rename or restore a view, and the layer delete, take
        this lock first, so they run one at a time per layer: a layer cannot be
        deleted under a view being added, and two views with the same
        definition cannot both become live. SQLite ignores the lock.
        """
        layers: sa.Table = SemanticLayer.__table__  # pylint: disable=no-member
        db.session.execute(
            sa.select(layers.c.uuid)
            .where(layers.c.uuid == layer_uuid)
            .with_for_update()
        )

    @classmethod
    def lock_with_views(cls, layer_uuid: Any) -> None:
        """Lock the layer row, then its view rows in id order, live or archived."""
        cls.lock(layer_uuid)
        views: sa.Table = SemanticView.__table__  # pylint: disable=no-member
        db.session.execute(
            sa.select(views.c.id)
            .where(views.c.semantic_layer_uuid == layer_uuid)
            .order_by(views.c.id)
            .with_for_update()
        )

    @classmethod
    def find_by_name(cls, name: str) -> SemanticLayer | None:
        """
        Find semantic layer by name.

        :param name: Semantic layer name
        :return: SemanticLayer instance or None
        """
        return (
            db.session.query(SemanticLayer)
            .filter(SemanticLayer.name == name)
            .one_or_none()
        )

    @classmethod
    def get_semantic_views(cls, layer_uuid: str) -> list[SemanticView]:
        """
        Get all semantic views for a semantic layer.

        :param layer_uuid: UUID of the semantic layer
        :return: List of SemanticView instances
        """
        return (
            db.session.query(SemanticView)
            .filter(SemanticView.semantic_layer_uuid == layer_uuid)
            .all()
        )


class SemanticViewDAO(BaseDAO[SemanticView], AbstractSemanticViewDAO):
    """Data Access Object for SemanticView model."""

    model_cls = SemanticView

    @classmethod
    def as_configuration_dict(cls, value: Any) -> dict[str, Any]:
        """Decode a stored configuration to a dict, or an empty one."""
        return cls._as_configuration_dict(value)

    @staticmethod
    def _as_configuration_dict(value: Any) -> dict[str, Any]:
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except (TypeError, ValueError):
                return {}
            return parsed if isinstance(parsed, dict) else {}
        return {}

    @classmethod
    def find_twin(
        cls,
        name: str,
        layer_uuid: str,
        configuration: dict[str, Any],
        exclude_uuid: str | None = None,
        lock: bool = True,
    ) -> SemanticView | None:
        """Return a live or archived view with the same name and definition.

        Archived views keep their slot, as archived datasets do, so they are
        included. The layer row is locked first, so concurrent writes to one
        layer check one at a time, and the candidates are read with a locking
        read, which sees the latest committed rows even under MySQL REPEATABLE
        READ. The configuration column is encrypted, so the comparison happens
        in Python.
        """
        if lock:
            SemanticLayerDAO.lock(layer_uuid)
        query: Query = db.session.query(SemanticView).filter(
            SemanticView.name == name,
            SemanticView.semantic_layer_uuid == layer_uuid,
        )
        if exclude_uuid is not None:
            query = query.filter(SemanticView.uuid != exclude_uuid)
        if lock:
            # Re-read rows the session already holds, so the locking read's
            # latest committed state is what the comparison sees.
            query = query.with_for_update().populate_existing()
        with skip_visibility_filter(db.session, SemanticView):
            candidates: list[SemanticView] = query.all()
        return next(
            (
                candidate
                for candidate in candidates
                if cls._as_configuration_dict(candidate.configuration) == configuration
            ),
            None,
        )

    @classmethod
    def validate_uniqueness(
        cls,
        name: str,
        layer_uuid: str,
        configuration: dict[str, Any],
        lock: bool = True,
    ) -> bool:
        """
        Validate that view is unique within a semantic layer.

        Uniqueness is determined by name, layer, and configuration.
        The configuration column is encrypted (non-deterministic
        ciphertext), so it cannot be compared at the DB level. Instead,
        we filter by name + layer in SQL and compare decrypted
        configuration dicts in Python.

        :param name: View name
        :param layer_uuid: UUID of the semantic layer
        :param configuration: Configuration dict to compare
        :return: True if unique, False otherwise
        """
        return cls.find_twin(name, layer_uuid, configuration, lock=lock) is None

    @classmethod
    def validate_update_uniqueness(
        cls,
        view_uuid: str,
        name: str,
        layer_uuid: str,
        configuration: dict[str, Any],
    ) -> bool:
        """
        Validate that view is unique within a semantic layer for updates.

        Same logic as ``validate_uniqueness`` but excludes the view
        being updated.

        :param view_uuid: UUID of the view being updated
        :param name: New name to validate
        :param layer_uuid: UUID of the semantic layer
        :param configuration: Configuration dict to compare
        :return: True if unique, False otherwise
        """
        return (
            cls.find_twin(name, layer_uuid, configuration, exclude_uuid=view_uuid)
            is None
        )

    @staticmethod
    def apply_access_filter(query: Query) -> Query:
        """Filter a view/layer join without adding ORM loading options.

        Callers must join SemanticLayer when access is restricted. This same
        predicate governs ORM discovery and the scalar source index.
        """
        if security_manager.can_access_all_datasources():
            return query
        perms = security_manager.user_view_menu_names("datasource_access")
        return query.filter(
            or_(SemanticView.perm.in_(perms), SemanticLayer.perm.in_(perms))
        )

    @classmethod
    def find_accessible_summaries(
        cls, *, search: str | None, offset: int, limit: int
    ) -> list[Any]:
        """Read only stored view identity; never decrypt provider configuration."""
        query = db.session.query(
            SemanticView.id,
            SemanticView.uuid,
            SemanticView.name,
            SemanticLayer.type.label("provider"),
        ).join(SemanticLayer, SemanticLayer.uuid == SemanticView.semantic_layer_uuid)
        query = cls.apply_access_filter(query)
        if search:
            query = query.filter(
                or_(
                    func.lower(SemanticView.name).contains(
                        search.lower(), autoescape=True
                    ),
                    func.lower(SemanticView.description).contains(
                        search.lower(), autoescape=True
                    ),
                )
            )
        return (
            query.order_by(func.lower(SemanticView.name), SemanticView.id)
            .offset(offset)
            .limit(limit)
            .all()
        )

    @classmethod
    def find_accessible(cls) -> list[SemanticView]:
        """Return all views the current user can access, filtered at SQL level.

        Mirrors the permission filter in ``DatasourceDAO.build_semantic_view_query``
        to avoid per-row Python-level access checks when listing all views.

        Eager-loads ``SemanticView.semantic_layer`` since callers commonly call
        ``view.raise_for_access()`` per row, which reads ``view.semantic_layer.perm``
        and would otherwise trigger a lazy-load query per view (N+1).
        """
        from sqlalchemy.orm import contains_eager, joinedload

        query = db.session.query(SemanticView)
        if not security_manager.can_access_all_datasources():
            query = query.join(
                SemanticLayer,
                SemanticLayer.uuid == SemanticView.semantic_layer_uuid,
            ).options(contains_eager(SemanticView.semantic_layer))
        else:
            query = query.options(joinedload(SemanticView.semantic_layer))
        return cls.apply_access_filter(query).all()

    @classmethod
    def find_by_name(cls, name: str, layer_uuid: str) -> SemanticView | None:
        """
        Find semantic view by name within a semantic layer.

        :param name: View name
        :param layer_uuid: UUID of the semantic layer
        :return: SemanticView instance or None
        """
        return (
            db.session.query(SemanticView)
            .filter(
                SemanticView.name == name,
                SemanticView.semantic_layer_uuid == layer_uuid,
            )
            .one_or_none()
        )

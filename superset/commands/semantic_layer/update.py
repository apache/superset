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
from __future__ import annotations

import logging
from functools import partial
from typing import Any

from flask_appbuilder.models.sqla import Model
from flask_babel import gettext as _
from sqlalchemy.exc import SQLAlchemyError

from superset import db, security_manager
from superset.commands.base import BaseCommand
from superset.commands.semantic_layer.exceptions import (
    SemanticLayerForbiddenError,
    SemanticLayerInvalidError,
    SemanticLayerNotFoundError,
    SemanticLayerUpdateFailedError,
    SemanticViewForbiddenError,
    SemanticViewInvalidError,
    SemanticViewNotFoundError,
    SemanticViewUpdateFailedError,
)
from superset.commands.semantic_layer.utils import (
    twin_error,
    validate_configuration,
)
from superset.commands.utils import current_user_can_modify_object
from superset.daos.semantic_layer import SemanticLayerDAO, SemanticViewDAO
from superset.exceptions import SupersetSecurityException
from superset.semantic_layers.masking import (
    MaskedConfigurationUpdateError,
    unmask_configuration_for_update,
)
from superset.semantic_layers.models import SemanticLayer, SemanticView
from superset.semantic_layers.registry import registry, semantic_layer_context
from superset.utils import json
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)


def unmask_stored_configuration(
    existing_raw_configuration: str | None,
    new_configuration: dict[str, Any],
    layer_type: str,
) -> dict[str, Any]:
    """Restore masked credentials while preserving non-secret configuration."""
    try:
        existing_configuration: dict[str, Any] = (
            json.loads(existing_raw_configuration) if existing_raw_configuration else {}
        )
    except (TypeError, ValueError):
        existing_configuration = {}

    try:
        return unmask_configuration_for_update(
            layer_type, existing_configuration, new_configuration
        )
    except MaskedConfigurationUpdateError as ex:
        raise SemanticLayerInvalidError(str(ex)) from None


class UpdateSemanticViewCommand(BaseCommand):
    def __init__(self, model_id: int, data: dict[str, Any]):
        self._model_id = model_id
        self._properties = data.copy()
        self._model: SemanticView | None = None

    @transaction(
        on_error=partial(
            on_error,
            catches=(SQLAlchemyError, ValueError),
            reraise=SemanticViewUpdateFailedError,
        )
    )
    def run(self) -> Model:
        self.validate()
        assert self._model
        if "configuration" in self._properties:
            self._properties["configuration"] = json.dumps(
                self._properties["configuration"]
            )
            self._model.semantic_layer.clear_metadata_cache()
        return SemanticViewDAO.update(self._model, attributes=self._properties)

    def validate(self) -> None:
        self._model = SemanticViewDAO.find_by_id(self._model_id)
        if not self._model:
            raise SemanticViewNotFoundError()
        try:
            self._model.raise_for_access()
        except SupersetSecurityException as ex:
            raise SemanticViewForbiddenError() from ex

        if not current_user_can_modify_object(self._model):
            raise SemanticViewForbiddenError()

        if not {"name", "configuration"} & self._properties.keys():
            return
        name: str = self._properties.get("name", self._model.name)
        layer_uuid: str = str(self._model.semantic_layer_uuid)
        configuration: dict[str, Any] = (
            self._properties["configuration"]
            if "configuration" in self._properties
            else json.loads(self._model.configuration)
        )
        if "configuration" in self._properties:
            configuration = self._prepare_configuration(
                self._model.semantic_layer, name, configuration
            )
            self._properties["configuration"] = configuration
        if not SemanticViewDAO.validate_update_uniqueness(
            view_uuid=str(self._model.uuid),
            name=name,
            layer_uuid=layer_uuid,
            configuration=configuration,
        ):
            raise twin_error(
                SemanticViewDAO.find_twin(
                    name, layer_uuid, configuration, str(self._model.uuid)
                ),
                f"A semantic view with name '{name}' and the same "
                "configuration already exists in this semantic layer.",
            )

    @staticmethod
    def _prepare_configuration(
        layer: SemanticLayer, name: str, configuration: dict[str, Any]
    ) -> dict[str, Any]:
        """Authorize and validate an explicit replacement before any write."""
        try:
            layer.raise_for_access()
        except SupersetSecurityException as ex:
            raise SemanticViewForbiddenError() from ex
        if not current_user_can_modify_object(layer):
            raise SemanticViewForbiddenError()
        if not isinstance(configuration, dict):
            raise SemanticViewInvalidError(
                _("The view configuration must be a JSON object.")
            )
        try:
            configuration = layer.implementation.prepare_view_configuration(
                name, configuration
            )
            if layer.implementation.get_semantic_view(name, configuration) is None:
                raise ValueError("No semantic view")
        except Exception as ex:  # pylint: disable=broad-except
            logger.warning("Semantic view re-selection failed: %s", type(ex).__name__)
            raise SemanticViewInvalidError(
                _(
                    "Couldn't validate the selected fields. "
                    "Check the selection and try again."
                )
            ) from None
        return configuration


def _load_modifiable_layer(uuid: str) -> SemanticLayer:
    """Load a connection with the shared access and modification policy."""
    layer: SemanticLayer | None = SemanticLayerDAO.find_by_uuid(uuid)
    if not layer:
        raise SemanticLayerNotFoundError()
    try:
        layer.raise_for_access()
    except SupersetSecurityException as ex:
        raise SemanticLayerForbiddenError() from ex
    if not current_user_can_modify_object(layer):
        raise SemanticLayerForbiddenError()
    return layer


class UpdateSemanticLayerCommand(BaseCommand):
    def __init__(self, uuid: str, data: dict[str, Any]):
        self._uuid = uuid
        self._properties = data.copy()
        self._draft_uuid = self._properties.pop("draft_uuid", None)
        self._check_generation = "base_generation" in self._properties
        self._base_generation = self._properties.pop("base_generation", None)
        self._model: SemanticLayer | None = None

    @transaction(
        on_error=partial(
            on_error,
            catches=(SQLAlchemyError, ValueError),
            reraise=SemanticLayerUpdateFailedError,
        )
    )
    def run(self) -> Model:
        self.validate()
        assert self._model
        if self._draft_uuid is not None:
            from superset.semantic_layers.drafts import load_draft

            # Claim the draft before cache invalidation or generation checks
            # lock its target, matching draft updates and promotion.
            load_draft(db.session, str(self._draft_uuid), lock=True)
        if self._check_generation and (
            "configuration" in self._properties or self._draft_uuid is not None
        ):
            from sqlalchemy import select

            from superset.semantic_layers.resource_lock import lock_resource

            # Provider validation must finish before taking the exclusive lock:
            # it can read credentials in an independently committed transaction.
            lock_resource(
                db.session.connection(), SemanticLayer.__table__, self._model.uuid
            )
            generation = db.session.scalar(
                select(SemanticLayer.credential_generation)
                .where(SemanticLayer.uuid == self._model.uuid)
                .with_for_update()
            )
            if generation != self._base_generation:
                raise SemanticLayerInvalidError(
                    _("Connection changed while this dialog was open; reopen it")
                )
        self._lock_rename()
        if isinstance(self._properties.get("configuration"), dict):
            self._properties["configuration"] = json.dumps(
                self._properties["configuration"]
            )
        if "configuration" in self._properties:
            try:
                unchanged: bool = json.dumps(
                    json.loads(self._model.configuration), sort_keys=True
                ) == json.dumps(
                    json.loads(self._properties["configuration"]), sort_keys=True
                )
            except (TypeError, ValueError):
                unchanged = False
            if unchanged:
                # Avoid overwriting a concurrent edit with this reader's old config.
                self._properties.pop("configuration")
            else:
                self._model.clear_metadata_cache()
        if self._draft_uuid is not None:
            from superset.semantic_layers.drafts import promote_draft

            try:
                promote_draft(
                    str(self._draft_uuid),
                    self._model,
                    json.loads(
                        self._properties.get("configuration", self._model.configuration)
                    ),
                    creating=False,
                )
            except ValueError:
                raise SemanticLayerInvalidError(
                    _("Connection changed while this dialog was open; reopen it")
                ) from None
        return SemanticLayerDAO.update(self._model, attributes=self._properties)

    def _lock_rename(self) -> None:
        """Lock layer and view permissions after provider validation finishes."""
        assert self._model
        name = self._properties.get("name")
        if name and name != self._model.name:
            SemanticLayerDAO.lock_with_views(self._model.uuid)

    def validate(self) -> None:
        self._model = _load_modifiable_layer(self._uuid)

        if "configuration" in self._properties or self._draft_uuid is not None:
            from sqlalchemy.orm import object_session, Session

            from superset.semantic_layers.resource_lock import initialize_generation

            if isinstance(session := object_session(self._model), Session):
                was_null = self._model.credential_generation is None
                generation, initialized = initialize_generation(self._model, session)
                if initialized and self._base_generation is None:
                    self._base_generation = generation
                if "configuration" in self._properties and not self._check_generation:
                    # API clients without a browser baseline resolve placeholders
                    # against a fresh snapshot, then compare it under the write lock.
                    if not was_null:
                        session.refresh(self._model)
                        generation = self._model.credential_generation
                    self._base_generation = generation
                    self._check_generation = True

        name = self._properties.get("name")
        if name and not SemanticLayerDAO.validate_update_uniqueness(self._uuid, name):
            raise SemanticLayerInvalidError(f"Name already exists: {name}")
        if isinstance(self._properties.get("configuration"), dict):
            self._properties["configuration"] = unmask_stored_configuration(
                self._model.configuration,
                self._properties["configuration"],
                self._model.type,
            )

        if "configuration" in self._properties:
            configuration: dict[str, Any] = self._properties["configuration"]
            sl_type: str = self._model.type
            if sl_type not in registry:
                raise SemanticLayerInvalidError(f"Unknown type: {sl_type}")
            with semantic_layer_context(
                sl_type, str(self._draft_uuid or self._model.uuid)
            ):
                validate_configuration(registry[sl_type], configuration)


class ClearSemanticLayerCacheCommand(BaseCommand):
    """Invalidate a saved connection's metadata without fetching its provider."""

    def __init__(self, uuid: str) -> None:
        self._uuid: str = uuid
        self._model: SemanticLayer | None = None

    def validate(self) -> None:
        """Require connection management authority, including for direct callers."""
        if security_manager.is_guest_user() or not security_manager.can_access(
            "can_write", "SemanticLayer"
        ):
            raise SemanticLayerForbiddenError()
        self._model = _load_modifiable_layer(self._uuid)

    @transaction(
        on_error=partial(
            on_error,
            catches=(SQLAlchemyError,),
            reraise=SemanticLayerUpdateFailedError,
        )
    )
    def run(self) -> Model:
        """Return only after the cache generation has committed."""
        self.validate()
        assert self._model
        self._model.clear_metadata_cache()
        return self._model

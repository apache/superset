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

from superset import security_manager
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
from superset.semantic_layers.registry import registry
from superset.utils import json
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)


def _unmask_configuration(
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

    @transaction(
        on_error=partial(
            on_error,
            catches=(SQLAlchemyError, ValueError),
            reraise=SemanticViewUpdateFailedError,
        )
    )
    def run(self) -> Model:
        model, properties = self._validated_model_and_properties()
        if "configuration" in properties:
            properties["configuration"] = json.dumps(properties["configuration"])
            model.semantic_layer.clear_metadata_cache()
        return SemanticViewDAO.update(model, attributes=properties)

    def validate(self) -> None:
        self._validated_model_and_properties()

    def _validated_model_and_properties(
        self,
    ) -> tuple[SemanticView, dict[str, Any]]:
        """
        Load the view and normalize a copy of the submitted payload.

        A replacement configuration is prepared on the copy.
        ``self._properties`` stays the submitted payload.
        """
        model = SemanticViewDAO.find_by_id(self._model_id)
        if not model:
            raise SemanticViewNotFoundError()
        try:
            model.raise_for_access()
        except SupersetSecurityException as ex:
            raise SemanticViewForbiddenError() from ex

        if not current_user_can_modify_object(model):
            raise SemanticViewForbiddenError()

        properties = dict(self._properties)
        if not {"name", "configuration"} & properties.keys():
            return model, properties
        name: str = properties.get("name", model.name)
        layer_uuid: str = str(model.semantic_layer_uuid)
        configuration: dict[str, Any] = (
            properties["configuration"]
            if "configuration" in properties
            else json.loads(model.configuration)
        )
        if "configuration" in properties:
            configuration = self._prepare_configuration(
                model.semantic_layer, name, configuration
            )
            properties["configuration"] = configuration
        if not SemanticViewDAO.validate_update_uniqueness(
            view_uuid=str(model.uuid),
            name=name,
            layer_uuid=layer_uuid,
            configuration=configuration,
        ):
            raise twin_error(
                SemanticViewDAO.find_twin(
                    name, layer_uuid, configuration, str(model.uuid)
                ),
                f"A semantic view with name '{name}' and the same "
                "configuration already exists in this semantic layer.",
            )
        return model, properties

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

    @transaction(
        on_error=partial(
            on_error,
            catches=(SQLAlchemyError, ValueError),
            reraise=SemanticLayerUpdateFailedError,
        )
    )
    def run(self) -> Model:
        model, properties = self._validated_model_and_properties()
        if isinstance(properties.get("configuration"), dict):
            properties["configuration"] = json.dumps(properties["configuration"])
        if "configuration" in properties:
            try:
                unchanged: bool = json.dumps(
                    json.loads(model.configuration), sort_keys=True
                ) == json.dumps(json.loads(properties["configuration"]), sort_keys=True)
            except (TypeError, ValueError):
                unchanged = False
            if unchanged:
                # Avoid overwriting a concurrent edit with this reader's old config.
                properties.pop("configuration")
            else:
                model.clear_metadata_cache()
        return SemanticLayerDAO.update(model, attributes=properties)

    def validate(self) -> None:
        self._validated_model_and_properties()

    def _validated_model_and_properties(
        self,
    ) -> tuple[SemanticLayer, dict[str, Any]]:
        """
        Load the layer and normalize a copy of the submitted payload.

        Masked credentials are restored on the copy. ``self._properties``
        stays the submitted payload.
        """
        model = _load_modifiable_layer(self._uuid)
        properties = dict(self._properties)

        name = properties.get("name")
        if name and not SemanticLayerDAO.validate_update_uniqueness(self._uuid, name):
            raise SemanticLayerInvalidError(f"Name already exists: {name}")
        if name and name != model.name:
            # A rename rewrites every view's permission. Lock the layer, then
            # its views, before the flush touches permission rows, so the lock
            # order matches view writes, layer delete and purge.
            SemanticLayerDAO.lock_with_views(model.uuid)

        if isinstance(properties.get("configuration"), dict):
            properties["configuration"] = _unmask_configuration(
                model.configuration,
                properties["configuration"],
                model.type,
            )

        if "configuration" in properties:
            configuration: dict[str, Any] = properties["configuration"]
            sl_type: str = model.type
            if sl_type not in registry:
                raise SemanticLayerInvalidError(f"Unknown type: {sl_type}")
            validate_configuration(registry[sl_type], configuration)
        return model, properties


class ClearSemanticLayerCacheCommand(BaseCommand):
    """Invalidate a saved connection's metadata without fetching its provider."""

    def __init__(self, uuid: str) -> None:
        self._uuid: str = uuid

    def validate(self) -> None:
        """Require connection management authority, including for direct callers."""
        self._validated_model()

    def _validated_model(self) -> SemanticLayer:
        """Load the layer after the management-authority check."""
        if security_manager.is_guest_user() or not security_manager.can_access(
            "can_write", "SemanticLayer"
        ):
            raise SemanticLayerForbiddenError()
        return _load_modifiable_layer(self._uuid)

    @transaction(
        on_error=partial(
            on_error,
            catches=(SQLAlchemyError,),
            reraise=SemanticLayerUpdateFailedError,
        )
    )
    def run(self) -> Model:
        """Return only after the cache generation has committed."""
        model = self._validated_model()
        model.clear_metadata_cache()
        return model

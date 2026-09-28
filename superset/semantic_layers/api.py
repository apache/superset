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
import time
from collections.abc import Callable
from dataclasses import asdict
from functools import wraps
from typing import Any, ParamSpec

from flask import current_app, make_response, request, Response
from flask_appbuilder.api import expose, protect, rison, safe
from flask_appbuilder.api.schemas import get_list_schema
from flask_appbuilder.models.sqla.interface import SQLAInterface
from flask_babel import lazy_gettext as t, ngettext
from marshmallow import ValidationError
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.orm import load_only, Query
from superset_core.semantic_layers.config import SemanticCredentialReadiness
from superset_core.semantic_layers.transport import ProviderRequestError
from superset_core.semantic_layers.layer import SemanticLayerAuthenticationRequiredError

from superset import db, event_logger, security_manager
from superset.commands.semantic_layer.create import (
    CreateSemanticLayerCommand,
    CreateSemanticViewCommand,
)
from superset.commands.semantic_layer.delete import (
    BulkDeleteSemanticViewCommand,
    DeleteSemanticLayerCommand,
    DeleteSemanticViewCommand,
)
from superset.commands.semantic_layer.exceptions import (
    SemanticDeleteDependentsError,
    SemanticLayerCreateFailedError,
    SemanticLayerDeleteFailedError,
    SemanticLayerForbiddenError,
    SemanticLayerInvalidError,
    SemanticLayerNotFoundError,
    SemanticLayerUpdateFailedError,
    SemanticViewCreateFailedError,
    SemanticViewDeleteFailedError,
    SemanticViewForbiddenError,
    SemanticViewInvalidError,
    SemanticViewNotFoundError,
    SemanticViewUpdateFailedError,
)
from superset.commands.semantic_layer.update import (
    ClearSemanticLayerCacheCommand,

    unmask_stored_configuration,
    UpdateSemanticLayerCommand,
    UpdateSemanticViewCommand,
)
from superset.constants import MODEL_API_RW_METHOD_PERMISSION_MAP
from superset.daos.semantic_layer import SemanticLayerDAO
from superset.databases.filters import DatabaseFilter
from superset.datasets.schemas import get_delete_ids_schema
from superset.exceptions import SupersetSecurityException
from superset.models.core import Database
from superset.semantic_layers.access import is_semantic_layers_enabled
from superset.semantic_layers.dimension_resolution import grain_preference
from superset.semantic_layers.exceptions import (
    log_provider_failure,
    provider_request_message,
)
from superset.semantic_layers.masking import credential_readiness, mask_configuration
from superset.semantic_layers.models import SemanticLayer, SemanticView
from superset.semantic_layers.registry import registry, semantic_layer_context
from superset.semantic_layers.schemas import (
    SemanticLayerPostSchema,
    SemanticLayerPutSchema,
    SemanticViewPostSchema,
    SemanticViewPutSchema,
)
from superset.semantic_layers.transport import build_provider_transport
from superset.superset_typing import FlaskResponse
from superset.utils import json
from superset.views.base_api import (
    BaseSupersetApi,
    BaseSupersetModelRestApi,
    protect_read,
    requires_json,
    statsd_metrics,
)

logger = logging.getLogger(__name__)


def _bulk_create_refusal(views_data: Any) -> str | None:
    """Return why a bulk creation batch is refused before any lookup, if it is."""
    if not isinstance(views_data, list) or not all(
        isinstance(view, dict) for view in views_data
    ):
        return t("Views must be a list of objects")
    if not views_data:
        return t("No views provided")
    max_views = current_app.config["SEMANTIC_VIEW_BULK_CREATE_MAX_VIEWS"]
    if len(views_data) > max_views:
        return t(
            "Too many views in one request: %(count)s provided, "
            "at most %(limit)s allowed.",
            count=len(views_data),
            limit=max_views,
        )
    return None


def _log_bulk_create_timeouts(timed_out: int, total: int) -> None:
    """Tell operators when a bulk creation request ran out of its time budget."""
    if timed_out:
        logger.warning(
            "Semantic view bulk creation ran out of its %ss budget; "
            "%d of %d views were not checked",
            current_app.config["SEMANTIC_VIEW_BULK_CREATE_TIMEOUT"],
            timed_out,
            total,
        )


P = ParamSpec("P")


def _requires_semantic_layers(
    function: Callable[P, FlaskResponse],
) -> Callable[P, FlaskResponse]:
    """Check runtime availability after the endpoint's permission decorator.

    Apply to every exposed handler directly below protect/protect_read and above
    safe, metrics, parsing, and event logging. Keep the handler in the registered
    route matrix in api_guard_order_test.py so a missing guard fails a test.
    """

    @wraps(function)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> FlaskResponse:
        if not is_semantic_layers_enabled():
            return BaseSupersetApi.response(404, message="Not found")
        return function(*args, **kwargs)

    return wrapped


def _mask_configuration(layer: SemanticLayer, config: dict[str, Any]) -> dict[str, Any]:
    """Redact configuration values the connector marks secret, at any depth.

    Delegates to :func:`superset.semantic_layers.masking.mask_configuration`,
    which walks the connector's published ``get_configuration_schema`` and
    masks every ``writeOnly`` / ``SecretStr`` field it finds --- including
    ones nested inside objects, discriminated unions, and lists. This extends
    the original top-level-only masking (#43474) to close the nested/union
    secret leak its flat scan missed, and fails closed (masks everything) when
    the schema is unavailable.
    """
    return mask_configuration(layer.type, config)


def _serialize_layer(layer: SemanticLayer) -> dict[str, Any]:
    config = layer.configuration
    if isinstance(config, str):
        config = json.loads(config)
    config = _mask_configuration(layer, config or {})
    return {
        "uuid": str(layer.uuid),
        "name": layer.name,
        "description": layer.description,
        "type": layer.type,
        "cache_timeout": layer.cache_timeout,
        "configuration": config or {},
        "changed_on_delta_humanized": layer.changed_on_delta_humanized(),
    }


def _infer_discriminators(
    schema: dict[str, Any],
    data: dict[str, Any],
) -> dict[str, Any]:
    """
    Infer discriminator values for union fields when the frontend omits them.

    Walks the schema's properties looking for discriminated unions (fields with a
    ``discriminator.mapping``). For each one, tries to match the submitted data
    against one of the variants by checking which variant's required fields are
    present, then injects the discriminator value.
    """
    defs = schema.get("$defs", {})
    for prop_name, prop_schema in schema.get("properties", {}).items():
        value = data.get(prop_name)
        if not isinstance(value, dict):
            continue

        # Find discriminated union via discriminator mapping
        mapping = (
            prop_schema.get("discriminator", {}).get("mapping")
            if "discriminator" in prop_schema
            else None
        )
        if not mapping:
            continue

        discriminator_field = prop_schema["discriminator"].get("propertyName")
        if not discriminator_field or discriminator_field in value:
            continue

        # Try each variant: match by required fields present in the data
        for disc_value, ref in mapping.items():
            ref_name = ref.rsplit("/", 1)[-1] if "/" in ref else ref
            variant_def = defs.get(ref_name, {})
            required = set(variant_def.get("required", []))
            # Exclude the discriminator itself from the check
            required.discard(discriminator_field)
            if required and required.issubset(value.keys()):
                data = {
                    **data,
                    prop_name: {**value, discriminator_field: disc_value},
                }
                break

    return data


def _parse_partial_config(
    cls: Any,
    config: dict[str, Any],
) -> Any:
    """
    Parse a partial configuration, handling discriminator inference and
    falling back to lenient validation when strict parsing fails.
    """
    config_class = cls.configuration_class

    # Infer discriminator values the frontend may have omitted
    schema = config_class.model_json_schema()
    config = _infer_discriminators(schema, config)

    try:
        return config_class.model_validate(config)
    except (PydanticValidationError, ValueError):
        pass

    try:
        return config_class.model_validate(config, context={"partial": True})
    except (PydanticValidationError, ValueError):
        return None


class SemanticViewRestApi(BaseSupersetModelRestApi):
    datamodel = SQLAInterface(SemanticView)

    resource_name = "semantic_view"
    allow_browser_login = True
    class_permission_name = "SemanticView"
    method_permission_name = {
        **MODEL_API_RW_METHOD_PERMISSION_MAP,
        "structure": "read",
    }
    include_route_methods = {"put", "post", "delete", "bulk_delete", "structure"}
    # SemanticViewRestApi exposes only write endpoints, but can_read must be
    # declared explicitly so that FAB registers the permission. It is used by
    # DatasourceRestApi.combined_list to gate access to semantic views in the
    # combined datasource list.
    base_permissions = ["can_read", "can_write"]

    edit_model_schema = SemanticViewPutSchema()

    @expose("/<int:pk>/structure", methods=("GET",))
    @protect()
    @_requires_semantic_layers
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.structure",
        log_to_statsd=False,
    )
    def structure(self, pk: int) -> Response:
        """Get a semantic view's editable fields and its structure.

        The editable fields (``description``, ``cache_timeout``) are served here
        because ``SemanticViewRestApi`` exposes no detail route: this is the only
        read endpoint an editor can hydrate from after a write.
        ---
        get:
          summary: Get semantic view structure
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          responses:
            200:
              description: Semantic view structure
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
        """
        view = db.session.query(SemanticView).filter_by(id=pk).first()
        if not view:
            return self.response_404()

        try:
            view.raise_for_access()
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message)

        try:
            dimensions = [
                {
                    "name": dim.name,
                    "type": str(dim.type),
                    "definition": dim.definition,
                    "description": dim.description,
                    "grain": dim.grain.name if dim.grain else None,
                    "verbose_name": dim.verbose_name,
                }
                for dim in sorted(
                    view.implementation.get_dimensions(),
                    key=lambda d: (d.name, grain_preference(d)),
                )
            ]
            metrics = [
                {
                    "name": metric.name,
                    "type": str(metric.type),
                    "definition": metric.definition,
                    "description": metric.description,
                }
                for metric in sorted(
                    view.implementation.get_metrics(), key=lambda m: m.name
                )
            ]
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message, errors=[ex.to_dict()])
        except Exception as ex:  # pylint: disable=broad-except
            log_provider_failure(
                "Error fetching semantic view structure",
                ex,
                view_id=pk,
                layer_uuid=view.semantic_layer_uuid,
            )
            return self.response_422(
                message=provider_request_message(ex)
                if isinstance(ex, ProviderRequestError)
                else t("Unable to fetch semantic view structure.")
            )

        return self.response(
            200,
            result={
                "name": view.name,
                "semantic_selection_version": (
                    view.implementation.selection_identity_version
                ),
                "description": view.description,
                "cache_timeout": view.cache_timeout,
                "dimensions": dimensions,
                "metrics": metrics,
            },
        )

    @expose("/", methods=("POST",))
    @protect()
    @_requires_semantic_layers
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.post",
        log_to_statsd=False,
    )
    @requires_json
    def post(self) -> Response:
        """Bulk create semantic views.
        ---
        post:
          summary: Create semantic views
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  type: object
                  properties:
                    views:
                      type: array
                      description: >-
                        At most SEMANTIC_VIEW_BULK_CREATE_MAX_VIEWS views. Views
                        not validated within SEMANTIC_VIEW_BULK_CREATE_TIMEOUT
                        seconds are reported with error_type TIMEOUT.
                      items:
                        type: object
                        properties:
                          name:
                            type: string
                          semantic_layer_uuid:
                            type: string
                          configuration:
                            type: object
                          description:
                            type: string
                          cache_timeout:
                            type: integer
          responses:
            201:
              description: Semantic views created
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            422:
              $ref: '#/components/responses/422'
        """
        body = request.json or {}
        views_data = body.get("views", [])
        if refusal := _bulk_create_refusal(views_data):
            return self.response_400(message=refusal)

        schema = SemanticViewPostSchema()
        created = []
        errors = []
        # Checked between lookups only: an in-flight provider call is bounded by
        # the semantic layer's own timeouts.
        deadline = (
            time.monotonic() + current_app.config["SEMANTIC_VIEW_BULK_CREATE_TIMEOUT"]
        )
        timed_out = 0
        for view_data in views_data:
            if time.monotonic() >= deadline:
                timed_out += 1
                errors.append(
                    {
                        "name": view_data.get("name"),
                        "error": t(
                            "Semantic view validation timed out before this view "
                            "was checked. Retry it in a separate request."
                        ),
                        "error_type": "TIMEOUT",
                    }
                )
                continue
            try:
                item = schema.load(view_data)
            except ValidationError as error:
                errors.append({"name": view_data.get("name"), "error": error.messages})
                continue
            try:
                new_model = CreateSemanticViewCommand(item).run()
                created.append({"uuid": str(new_model.uuid), "name": new_model.name})
            except SemanticLayerNotFoundError:
                errors.append(
                    {"name": view_data.get("name"), "error": "Semantic layer not found"}
                )
            except (SemanticViewForbiddenError, SemanticViewInvalidError) as ex:
                errors.append({"name": view_data.get("name"), "error": str(ex)})
            except SemanticViewCreateFailedError as ex:
                logger.error(
                    "Error creating semantic view: %s",
                    str(ex),
                    exc_info=True,
                )
                errors.append({"name": view_data.get("name"), "error": str(ex)})

        _log_bulk_create_timeouts(timed_out, len(views_data))

        result: dict[str, Any] = {"created": created}
        if errors:
            result["errors"] = errors
        status = 201 if created else 422
        return self.response(status, result=result)

    @expose("/<int:pk>", methods=("PUT",))
    @protect()
    @_requires_semantic_layers
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.put",
        log_to_statsd=False,
    )
    @requires_json
    def put(self, pk: int) -> Response:
        """Update a semantic view.
        ---
        put:
          summary: Update a semantic view
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          requestBody:
            description: Semantic view schema
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/{{self.__class__.__name__}}.put'
          responses:
            200:
              description: Semantic view changed
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        type: number
                      result:
                        $ref: '#/components/schemas/{{self.__class__.__name__}}.put'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        try:
            item = self.edit_model_schema.load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)
        try:
            changed_model = UpdateSemanticViewCommand(pk, item).run()
            response = self.response(200, id=changed_model.id, result=item)
        except SemanticViewNotFoundError:
            response = self.response_404()
        except SemanticViewForbiddenError:
            response = self.response_403()
        except SemanticViewInvalidError as ex:
            response = self.response_422(message=ex.normalized_messages())
        except SemanticViewUpdateFailedError as ex:
            logger.error(
                "Error updating model %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            response = self.response_422(message=str(ex))
        return response

    @expose("/<int:pk>", methods=("DELETE",))
    @protect()
    @_requires_semantic_layers
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.delete",
        log_to_statsd=False,
    )
    def delete(self, pk: int) -> Response:
        """Delete a semantic view.
        ---
        delete:
          summary: Delete a semantic view
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          responses:
            200:
              description: Semantic view deleted
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            409:
              description: Semantic view has dependent assets
              content:
                application/json:
                  schema:
                    type: object
                    required:
                      - message
                      - total
                      - dependents
                      - inaccessible_count
                      - archived_count
                    properties:
                      message:
                        type: string
                      total:
                        type: integer
                      dependents:
                        type: array
                        maxItems: 20
                        items:
                          type: object
                          required: [type, id, name, archived]
                          properties:
                            type:
                              type: string
                              enum: [chart, dashboard, alert, report]
                            id:
                              type: integer
                            name:
                              type: string
                            archived:
                              type: boolean
                      inaccessible_count:
                        type: integer
                      archived_count:
                        type: integer
                        description: >-
                          Archived dependents are named only to users who could
                          restore them from Recently Archived; the others are
                          included in inaccessible_count. The counts overlap and
                          must not be added together.
            422:
              $ref: '#/components/responses/422'
        """
        try:
            DeleteSemanticViewCommand(pk).run()
            return self.response(200, message="OK")
        except SemanticViewNotFoundError:
            return self.response_404()
        except SemanticViewForbiddenError:
            return self.response_403()
        except SemanticDeleteDependentsError as ex:
            return self.response(
                409,
                message=str(ex),
                total=ex.total,
                dependents=ex.dependents,
                inaccessible_count=ex.inaccessible_count,
                archived_count=ex.archived_count,
            )
        except SemanticViewDeleteFailedError as ex:
            logger.error(
                "Error deleting semantic view: %s",
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))

    @expose("/", methods=("DELETE",))
    @protect()
    @_requires_semantic_layers
    @statsd_metrics
    @rison(get_delete_ids_schema)
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.bulk_delete",
        log_to_statsd=False,
    )
    def bulk_delete(self, **kwargs: Any) -> Response:
        """Bulk delete semantic views.
        ---
        delete:
          summary: Bulk delete semantic views
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_delete_ids_schema'
          responses:
            200:
              description: Semantic views deleted
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            409:
              description: A semantic view has dependent assets
              content:
                application/json:
                  schema:
                    type: object
                    required:
                      - message
                      - total
                      - dependents
                      - inaccessible_count
                      - archived_count
                    properties:
                      message:
                        type: string
                      total:
                        type: integer
                      dependents:
                        type: array
                        maxItems: 20
                        items:
                          type: object
                          required: [type, id, name, archived]
                          properties:
                            type:
                              type: string
                              enum: [chart, dashboard, alert, report]
                            id:
                              type: integer
                            name:
                              type: string
                            archived:
                              type: boolean
                      inaccessible_count:
                        type: integer
                      archived_count:
                        type: integer
                        description: >-
                          Archived dependents are named only to users who could
                          restore them from Recently Archived; the others are
                          included in inaccessible_count. The counts overlap and
                          must not be added together.
                      blocked_view_ids:
                        type: array
                        items:
                          type: integer
                        description: >-
                          The selected views that have dependents. Nothing is
                          deleted; the others can be deleted in a new request.
                      blocked_views:
                        type: array
                        description: >-
                          Caller-visible dependency details for each blocked view.
                        items:
                          type: object
                          required:
                            - id
                            - total
                            - dependents
                            - inaccessible_count
                            - archived_count
                          properties:
                            id:
                              type: integer
                            total:
                              type: integer
                            inaccessible_count:
                              type: integer
                            archived_count:
                              type: integer
                            dependents:
                              type: array
                              maxItems: 20
                              items:
                                type: object
                                required: [type, id, name, archived]
                                properties:
                                  type:
                                    type: string
                                    enum: [chart, dashboard, alert, report]
                                  id:
                                    type: integer
                                  name:
                                    type: string
                                  archived:
                                    type: boolean
            422:
              $ref: '#/components/responses/422'
        """
        item_ids: list[int] = kwargs["rison"]
        try:
            BulkDeleteSemanticViewCommand(item_ids).run()
            return self.response(
                200,
                message=ngettext(
                    "Deleted %(num)d semantic view",
                    "Deleted %(num)d semantic views",
                    num=len(item_ids),
                ),
            )
        except SemanticViewNotFoundError:
            return self.response_404()
        except SemanticViewForbiddenError:
            return self.response_403()
        except SemanticDeleteDependentsError as ex:
            return self.response(
                409,
                message=str(ex),
                total=ex.total,
                dependents=ex.dependents,
                inaccessible_count=ex.inaccessible_count,
                archived_count=ex.archived_count,
                blocked_view_ids=ex.blocked_view_ids,
                blocked_views=ex.blocked_views,
            )
        except SemanticViewDeleteFailedError as ex:
            logger.error(
                "Error bulk deleting semantic views: %s",
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))


class SemanticLayerRestApi(BaseSupersetApi):
    resource_name = "semantic_layer"
    allow_browser_login = True
    class_permission_name = "SemanticLayer"
    method_permission_name = {
        **MODEL_API_RW_METHOD_PERMISSION_MAP,
        "types": "read",
        "clear_cache": "write",
        "configuration_schema": "read",
        "configuration_action": "write",
        "configuration_actions": "read",
        "semantic_layer_action": "read",
        "runtime_schema": "read",
        # ``read`` (not the default ``can_views`` / ``can_connections``) so
        # these stay broadly accessible: ``SemanticLayer`` is in
        # ``READ_ONLY_MODEL_VIEWS``, where every permission outside
        # ``READ_ONLY_PERMISSION`` is admin-only. Both are read operations
        # (view discovery and the combined connection picker).
        "views": "read",
        "connections": "read",
    }
    openapi_spec_tag = "Semantic Layers"
    add_model_schema = SemanticLayerPostSchema()
    edit_model_schema = SemanticLayerPutSchema()

    @expose("/types", methods=("GET",))
    @protect()
    @_requires_semantic_layers
    @safe
    @statsd_metrics
    def types(self) -> FlaskResponse:
        """List available semantic layer types.
        ---
        get:
          summary: List available semantic layer types
          responses:
            200:
              description: A list of semantic layer types
            401:
              $ref: '#/components/responses/401'
        """
        result = [
            {"id": key, "name": cls.name, "description": cls.description}  # type: ignore[attr-defined]
            for key, cls in registry.items()
        ]
        return self.response(200, result=result)

    @expose("/schema/configuration", methods=("POST",))
    @protect()
    @_requires_semantic_layers
    @safe
    @statsd_metrics
    @requires_json
    def configuration_schema(self) -> FlaskResponse:
        """Get configuration schema for a semantic layer type.
        ---
        post:
          summary: Get configuration schema for a semantic layer type
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  type: object
                  properties:
                    type:
                      type: string
                    configuration:
                      type: object
          responses:
            200:
              description: Configuration JSON Schema
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
        """
        body = request.json or {}
        sl_type = body.get("type")

        cls = registry.get(sl_type)  # type: ignore[arg-type]
        if not cls:
            return self.response_400(message=f"Unknown type: {sl_type}")

        with semantic_layer_context(sl_type):  # type: ignore[arg-type]
            # Enriching the schema hands the submitted configuration to the
            # provider, which may contact the hosts it names. That is part of
            # configuring a layer, so it requires write access; read-only callers
            # get the static schema.
            parsed_config = None
            readiness: SemanticCredentialReadiness = SemanticCredentialReadiness.UNRESOLVED
            config: Any
            if isinstance(
                config := body.get("configuration"), dict
            ) and security_manager.can_access("can_write", "SemanticLayer"):
                readiness = credential_readiness(config)
                parsed_config = _parse_partial_config(cls, config)
                if parsed_config is None:
                    readiness = SemanticCredentialReadiness.UNRESOLVED

            warning: str | None = None
            try:
                schema: dict[str, Any] = cls.get_configuration_schema(
                    parsed_config, transport=build_provider_transport(), readiness=readiness
                )
            except Exception as ex:  # pylint: disable=broad-except
                # Keep public guidance stable; the server log has safe failure locations.
                warning = str(
                    t(
                        "Could not load metadata for this configuration; "
                        "showing the default form. See the server logs for details."
                    )
                )
                log_provider_failure(
                    "Error enriching semantic layer configuration schema",
                    ex,
                    # Preview has no persisted view or layer; never use submitted IDs.
                    view_id=None,
                    layer_uuid=None,
                )
                # Connection or query failures during schema enrichment should not
                # prevent the form from rendering — return the base schema instead.
                schema = cls.get_configuration_schema(
                    None,
                    transport=build_provider_transport(),
                    readiness=SemanticCredentialReadiness.UNRESOLVED,

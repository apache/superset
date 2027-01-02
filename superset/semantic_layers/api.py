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
from functools import partial, wraps
from typing import Any, ParamSpec
from uuid import UUID, uuid4

from flask import (
    current_app,
    make_response,
    redirect,
    render_template,
    request,
    Response,
    url_for,
)
from flask_appbuilder.api import (
    expose,
    merge_response_func,
    permission_name,
    protect,
    rison,
    safe,
)
from flask_appbuilder.api.schemas import get_info_schema, get_list_schema
from flask_appbuilder.const import API_PERMISSIONS_RIS_KEY
from flask_appbuilder.models.sqla.interface import SQLAInterface
from flask_babel import lazy_gettext as t, ngettext
from marshmallow import ValidationError
from pydantic import BaseModel, ValidationError as PydanticValidationError
from sqlalchemy.orm import load_only, Query
from superset_core.semantic_layers.config import SemanticCredentialReadiness
from superset_core.semantic_layers.errors import SemanticViewConfigurationError
from superset_core.semantic_layers.layer import (
    SemanticLayer as SemanticLayerProvider,
    SemanticLayerAuthenticationRequiredError,
)
from superset_core.semantic_layers.oauth2 import OAuth2Config
from superset_core.semantic_layers.transport import ProviderRequestError

from superset import db, event_logger, is_feature_enabled, security_manager
from superset.commands.purge import SoftDeleteBinding
from superset.commands.semantic_layer.create import (
    CreateSemanticLayerCommand,
    CreateSemanticViewCommand,
)
from superset.commands.semantic_layer.delete import (
    BulkDeleteSemanticViewCommand,
    DeleteSemanticLayerCommand,
    DeleteSemanticViewCommand,
    semantic_view_dependents,
)
from superset.commands.semantic_layer.exceptions import (
    SemanticDeleteDependentsError,
    SemanticLayerCreateFailedError,
    SemanticLayerDeleteFailedError,
    SemanticLayerDeleteViewsExistFailedError,
    SemanticLayerForbiddenError,
    SemanticLayerInvalidError,
    SemanticLayerNotFoundError,
    SemanticLayerUpdateFailedError,
    SemanticViewCreateFailedError,
    SemanticViewDeleteFailedError,
    SemanticViewForbiddenError,
    SemanticViewInvalidError,
    SemanticViewLogicalDuplicateError,
    SemanticViewNotFoundError,
    SemanticViewRestoreFailedError,
    SemanticViewUpdateFailedError,
)
from superset.commands.semantic_layer.restore import RestoreSemanticViewCommand
from superset.commands.semantic_layer.update import (
    ClearSemanticLayerCacheCommand,
    UpdateSemanticLayerCommand,
    UpdateSemanticViewCommand,
)
from superset.commands.utils import current_user_can_modify_object
from superset.constants import MODEL_API_RW_METHOD_PERMISSION_MAP
from superset.daos.semantic_layer import SemanticLayerDAO, SemanticViewDAO
from superset.databases.filters import DatabaseFilter
from superset.datasets.schemas import get_delete_ids_schema
from superset.exceptions import OAuth2RedirectError, SupersetSecurityException
from superset.explorables.base import TimeGrainDict
from superset.models.core import Database
from superset.models.helpers import skip_visibility_filter
from superset.semantic_layers.access import is_semantic_layers_enabled
from superset.semantic_layers.dimension_resolution import dimension_support
from superset.semantic_layers.drafts import SemanticLayerDraft  # noqa: F401
from superset.semantic_layers.exceptions import (
    configuration_recovery_message,
    log_provider_failure,
    provider_request_message,
    SemanticLayerConfigurationError,
)
from superset.semantic_layers.filters import (
    SemanticViewAccessFilter,
    SemanticViewDeletedRecencyFilter,
    SemanticViewDeletedStateFilter,
)
from superset.semantic_layers.masking import credential_readiness, mask_configuration
from superset.semantic_layers.models import SemanticLayer, SemanticView
from superset.semantic_layers.oauth2_client import OAuth2Attempt  # noqa: F401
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
from superset.utils.core import get_user_id
from superset.views.base_api import (
    BaseSupersetApi,
    BaseSupersetModelRestApi,
    protect_read,
    requires_json,
    statsd_metrics,
)
from superset.views.error_handling import handle_api_exception
from superset.views.filters import SoftDeleteApiMixin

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
    """Serialize a connection without changing its credentials or audit history."""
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
        "credential_generation": (
            str(layer.credential_generation) if layer.credential_generation else None
        ),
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


def _enrich_configuration_schema(
    cls: type[SemanticLayerProvider[Any, Any]],
    parsed_config: BaseModel | None,
    readiness: SemanticCredentialReadiness,
) -> tuple[dict[str, Any], str | None, str | None]:
    """Keep the form usable while distinguishing reconnect from discovery failures."""
    warning: str | None = None
    authentication_action: str | None = None
    credentials: dict[str, Any] = {}
    if parsed_config is not None:
        from superset.semantic_layers.oauth2_client import discovery_credentials

        try:
            credentials = discovery_credentials(
                cls, parsed_config.model_dump(mode="python", by_alias=True)
            )
        except SemanticLayerAuthenticationRequiredError as ex:
            authentication_action = ex.action_id
            readiness = SemanticCredentialReadiness.UNRESOLVED
            credentials = {"credentials": None}
        except ValueError:
            readiness = SemanticCredentialReadiness.UNRESOLVED
            credentials = {"credentials": None}
    try:
        schema: dict[str, Any] = cls.get_configuration_schema(
            parsed_config,
            transport=build_provider_transport(),
            readiness=readiness,
            **credentials,
        )
    except SemanticLayerAuthenticationRequiredError as ex:
        authentication_action = ex.action_id
        schema = cls.get_configuration_schema(
            None,
            transport=build_provider_transport(),
            readiness=SemanticCredentialReadiness.UNRESOLVED,
        )
    except OAuth2RedirectError:
        raise
    except Exception as ex:  # pylint: disable=broad-except
        # Keep public guidance stable; log safe failure locations.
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
        )

    return schema, authentication_action, warning


_SEMANTIC_VIEW_PURGE_BINDING: SoftDeleteBinding = SoftDeleteBinding(
    dao=SemanticViewDAO,
    not_found=SemanticViewNotFoundError,
    forbidden=SemanticViewForbiddenError,
    delete_failed=SemanticViewDeleteFailedError,
    # Semantic views have no editors: whoever may delete one may purge it.
    can_purge=current_user_can_modify_object,
)


class SemanticViewRestApi(SoftDeleteApiMixin, BaseSupersetModelRestApi):
    datamodel = SQLAInterface(SemanticView)

    resource_name = "semantic_view"
    allow_browser_login = True
    class_permission_name = "SemanticView"
    method_permission_name = {
        **MODEL_API_RW_METHOD_PERMISSION_MAP,
        "structure": "read",
        "related_objects": "read",
        "restore": "write",
        "purge": "write",
    }
    include_route_methods = {
        "get_list",
        "info",
        "put",
        "post",
        "delete",
        "bulk_delete",
        "structure",
        "related_objects",
        "restore",
        "purge",
    }

    # The list serves Recently Archived; live views are listed by the combined
    # datasource API.
    base_filters = [["id", SemanticViewAccessFilter, lambda: []]]
    list_columns = [
        "id",
        "uuid",
        "name",
        "semantic_layer.name",
        "changed_by.first_name",
        "changed_by.last_name",
        "changed_by.id",
        "changed_on_delta_humanized",
    ]
    order_columns = ["name", "changed_on_delta_humanized", "deleted_at"]
    search_columns = ["id", "name", "semantic_layer_uuid", "deleted_at"]
    search_filters = {
        "id": [SemanticViewDeletedStateFilter],
        "deleted_at": [SemanticViewDeletedRecencyFilter],
    }

    restore_command_cls = RestoreSemanticViewCommand
    soft_delete_not_found_errors = (SemanticViewNotFoundError,)
    soft_delete_forbidden_errors = (SemanticViewForbiddenError,)
    restore_failed_errors = (SemanticViewRestoreFailedError,)
    restore_conflict_errors = (SemanticViewLogicalDuplicateError,)
    soft_delete_logger = logger
    purge_binding = _SEMANTIC_VIEW_PURGE_BINDING
    purge_failed_errors = (SemanticViewDeleteFailedError,)
    # can_read is declared explicitly so that FAB registers it. It gates the
    # list, _info and related_objects routes here, and the semantic views in
    # DatasourceRestApi.combined_list.
    base_permissions = ["can_read", "can_write"]

    edit_model_schema = SemanticViewPutSchema()
    # _info describes only the fields the PUT schema accepts.
    add_columns = ["description", "cache_timeout"]
    edit_columns = ["description", "cache_timeout"]

    @expose("/<int:pk>/structure", methods=("GET",))
    @protect()
    @_requires_semantic_layers
    @safe
    @handle_api_exception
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
            dimensions: list[dict[str, Any]] = [
                {
                    "name": dim.name,
                    "type": str(dim.type),
                    "definition": dim.definition,
                    "description": dim.description,
                    **dimension_support(dim),
                    "verbose_name": dim.verbose_name,
                }
                for dim in sorted(
                    view.implementation.get_dimensions(),
                    key=lambda d: d.name,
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
            time_grains: list[TimeGrainDict] = view.get_time_grains()
        except OAuth2RedirectError:
            raise
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message, errors=[ex.to_dict()])
        except (SemanticViewConfigurationError, SemanticLayerConfigurationError):
            return self.response(
                422,
                message=configuration_recovery_message(),
                error_type="SemanticViewConfigurationError",
                recovery={
                    "id": view.id,
                    "name": view.name,
                    "semantic_layer_uuid": str(view.semantic_layer_uuid),
                },
            )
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
                "time_grains": time_grains,
                "metrics": metrics,
            },
        )

    @expose("/", methods=("GET",))
    @protect()
    @_requires_semantic_layers
    @safe
    @permission_name("get")
    @rison(get_list_schema)
    def get_list(self, **kwargs: Any) -> Response:
        """List semantic views, including archived ones for their audience.
        ---
        get:
          summary: List semantic views
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_list_schema'
          responses:
            200:
              description: Semantic views
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        return self.get_list_headless(**kwargs)

    @expose("/_info", methods=("GET",))
    @protect()
    @_requires_semantic_layers
    @safe
    @rison(get_info_schema)
    @permission_name("info")
    @merge_response_func(
        BaseSupersetModelRestApi.merge_current_user_permissions,
        API_PERMISSIONS_RIS_KEY,
    )
    def info(self, **kwargs: Any) -> Response:
        """Get the caller's permissions on semantic views.
        ---
        get:
          summary: Get semantic view API info
          responses:
            200:
              description: API info
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
        """
        return self.info_headless(**kwargs)

    @expose("/<int:pk>/related_objects", methods=("GET",))
    @protect()
    @_requires_semantic_layers
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.related_objects"
        ),
        log_to_statsd=False,
    )
    def related_objects(self, pk: int) -> Response:
        """Get what uses a semantic view, and what of it blocks deleting it.
        ---
        get:
          summary: Get a semantic view's dependent assets
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          responses:
            200:
              description: >-
                Dependent charts, dashboards, alerts and reports, named only
                where the caller can list them, and the alerts and reports that
                block deleting the view
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      total:
                        type: integer
                      dependents:
                        type: array
                        items:
                          type: object
                      inaccessible_count:
                        type: integer
                      archived_count:
                        type: integer
                      blocking_reports:
                        type: object
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        view: SemanticView | None = SemanticViewDAO.find_by_id(pk, id_column="id")
        if view is None:
            return self.response_404()
        try:
            view.raise_for_access()
        except SupersetSecurityException:
            return self.response_403()
        return self.response(200, **semantic_view_dependents(view.id))

    @expose("/<uuid>/restore", methods=("POST",))
    @protect()
    @_requires_semantic_layers
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.restore",
        log_to_statsd=False,
    )
    def restore(self, uuid: str) -> Response:
        """Restore an archived semantic view.
        ---
        post:
          summary: Restore an archived semantic view
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid
          responses:
            200:
              description: Semantic view restored
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
        """
        return self._restore_soft_deleted(uuid)

    @expose("/<uuid>/purge", methods=("POST",))
    @protect()
    @_requires_semantic_layers
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.purge",
        log_to_statsd=False,
    )
    def purge(self, uuid: str) -> Response:
        """Permanently delete an archived semantic view.

        Charts on the view are kept and detached from it, as for a dataset.
        ---
        post:
          summary: Permanently delete an archived semantic view
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid
          responses:
            200:
              description: Semantic view permanently deleted
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
        """
        return self._purge_soft_deleted(uuid)

    @expose("/", methods=("POST",))
    @protect()
    @_requires_semantic_layers
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.post",
        log_to_statsd=False,
    )
    @requires_json
    def post(self) -> Response:  # noqa: C901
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
            403:
              $ref: '#/components/responses/403'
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
            except OAuth2RedirectError as ex:
                return self.response(
                    403,
                    errors=[ex.error.to_dict()],
                    result={"created": created, "errors": errors},
                )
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
        "create_draft": "write",
        "change_draft": "write",
        "draft_action": "write",
        "oauth2_callback": "read",
        "clear_cache": "write",
        "configuration_schema": "read",
        "configuration_action": "write",
        "configuration_actions": "read",
        "semantic_layer_action": "read",
        "oauth2_start": "read",
        "oauth2_complete": "read",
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

    @expose("/drafts", methods=("POST",))
    @protect()
    @_requires_semantic_layers
    @safe
    @requires_json
    def create_draft(self) -> FlaskResponse:
        """Create private staged configuration.
        ---
        post:
          summary: Create an owned private configuration draft
          parameters: []
          responses:
            '201':
              description: Create an owned private configuration draft
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          uuid: &id001
                            type: string
                            format: uuid
                          expires_on:
                            type: string
                            format: date-time
                          base_generation:
                            type: string
                            format: uuid
                            nullable: true
                        required:
                        - uuid
            '400':
              $ref: '#/components/responses/400'
            '401':
              $ref: '#/components/responses/401'
            '403':
              $ref: '#/components/responses/403'
            '404':
              $ref: '#/components/responses/404'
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
                    semantic_layer_uuid: *id001
                    base_generation:
                      type: string
                      format: uuid
                      nullable: true
                  required:
                  - configuration
        """
        from superset.semantic_layers.drafts import save_draft

        try:
            draft = save_draft(request.json or {})
            return self.response(
                201,
                result={
                    "uuid": str(draft.uuid),
                    "expires_on": draft.expires_on.isoformat(),
                    "base_generation": (
                        str(draft.base_generation) if draft.base_generation else None
                    ),
                },
            )
        except SemanticLayerInvalidError as ex:
            db.session.rollback()  # pylint: disable=consider-using-transaction
            return self.response_400(message=str(ex))
        except ValueError:
            # Draft commands commit explicitly; discard failed work before responding.
            db.session.rollback()  # pylint: disable=consider-using-transaction
            return self.response_400(
                message=t(
                    "Unable to stage this connection. Reopen the dialog and try again."
                )
            )

    @expose("/drafts/<uuid>", methods=("PUT", "DELETE"))
    @protect()
    @_requires_semantic_layers
    @safe
    def change_draft(self, uuid: str) -> FlaskResponse:
        """Update or discard an owned draft.
        ---
        put:
          summary: Update staged configuration
          parameters:
          - in: path
            name: uuid
            required: true
            schema: &id001
              type: string
              format: uuid
          responses:
            '200':
              description: Update staged configuration
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          uuid: *id001
                          expires_on:
                            type: string
                            format: date-time
                        required:
                        - uuid
            '400':
              $ref: '#/components/responses/400'
            '401':
              $ref: '#/components/responses/401'
            '403':
              $ref: '#/components/responses/403'
            '404':
              $ref: '#/components/responses/404'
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
                    semantic_layer_uuid: *id001
                    base_generation:
                      type: string
                      format: uuid
                      nullable: true
                  required:
                  - configuration
        delete:
          summary: Discard staged configuration and credentials
          parameters:
          - in: path
            name: uuid
            required: true
            schema: *id001
          responses:
            '200':
              description: Discard staged configuration and credentials
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          uuid: *id001
                        required: [uuid]
            '400':
              $ref: '#/components/responses/400'
            '401':
              $ref: '#/components/responses/401'
            '403':
              $ref: '#/components/responses/403'
            '404':
              $ref: '#/components/responses/404'
        """
        from superset.semantic_layers.drafts import discard_draft, save_draft

        try:
            if request.method == "DELETE":
                discard_draft(uuid)
            else:
                save_draft(request.get_json() or {}, uuid)
            return self.response(200, result={"uuid": uuid})
        except SemanticLayerInvalidError as ex:
            db.session.rollback()  # pylint: disable=consider-using-transaction
            return self.response_400(message=str(ex))
        except ValueError:
            # Draft commands commit explicitly; discard failed work before responding.
            db.session.rollback()  # pylint: disable=consider-using-transaction
            return self.response_400(
                message=t(
                    "Configuration draft is unavailable. "
                    "Reopen the dialog and try again."
                )
            )

    @expose("/drafts/<uuid>/actions/<action_id>", methods=("POST",))
    @protect()
    @_requires_semantic_layers
    @safe
    def draft_action(self, uuid: str, action_id: str) -> FlaskResponse:
        """Authorize a private draft without saving a visible connection.
        ---
        post:
          summary: Authorize an owned private configuration draft
          parameters:
          - in: path
            name: uuid
            required: true
            schema: &id001
              type: string
              format: uuid
          - in: path
            name: action_id
            required: true
            schema:
              type: string
          responses:
            '200':
              description: Authorize an owned private configuration draft
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          redirect_url:
                            type: string
                            format: uri
                          tab_id: *id001
                        required:
                        - redirect_url
                        - tab_id
            '400':
              $ref: '#/components/responses/400'
            '401':
              $ref: '#/components/responses/401'
            '403':
              $ref: '#/components/responses/403'
            '404':
              $ref: '#/components/responses/404'
        """
        from superset.semantic_layers.drafts import load_draft
        from superset.semantic_layers.oauth2_client import (
            oauth_config,
            start_authorization,
        )

        try:
            draft = load_draft(db.session, uuid)
            cls = registry[draft.type]
            configuration = json.loads(draft.configuration)
            tab_id = str(uuid4())
            with semantic_layer_context(draft.type, uuid):
                if oauth_config(cls, configuration) is not None:
                    if action_id != "oauth2":
                        raise ValueError("Unknown action")
                    target = start_authorization(cls, configuration, tab_id)
                else:
                    result = cls.execute_configuration_action(
                        action_id,
                        _parse_partial_config(cls, configuration),
                        self._oauth2_completion_url(tab_id),
                    )
                    target = result.redirect_url
            return self.response(200, result={"redirect_url": target, "tab_id": tab_id})
        except ValueError:
            return self.response_400(message=t("Unable to start authorization"))

    @expose("/oauth2/callback", methods=("GET",))
    @protect_read("SemanticLayer", "SemanticView")
    @_requires_semantic_layers
    @safe
    def oauth2_callback(self) -> FlaskResponse:
        """Validate one-use state and complete a host-managed exchange.
        ---
        get:
          summary: Complete personal OAuth authorization
          parameters:
          - in: query
            name: state
            required: false
            schema:
              type: string
          - in: query
            name: code
            required: false
            schema:
              type: string
          - in: query
            name: error
            required: false
            schema:
              type: string
          responses:
            '302':
              description: Complete personal OAuth authorization
            '400':
              $ref: '#/components/responses/400'
            '401':
              $ref: '#/components/responses/401'
            '403':
              $ref: '#/components/responses/403'
            '404':
              $ref: '#/components/responses/404'
        """
        from superset.semantic_layers.drafts import load_draft
        from superset.semantic_layers.oauth2_client import (
            consume_attempt,
            finish_authorization,
        )

        try:
            payload = consume_attempt(request.args.get("state", ""))
            if request.args.get("error") or not request.args.get("code"):
                return self.response_400(message=t("Authorization was not completed"))
            resource = payload["resource"]
            layer = SemanticLayerDAO.find_by_uuid(resource)
            if layer is not None:
                layer, error = self._action_layer(resource, payload.get("view_uuid"))
                if error is not None:
                    return error
            else:
                layer = load_draft(db.session, resource)
            assert layer is not None
            configuration = json.loads(layer.configuration)
            with semantic_layer_context(layer.type, resource):
                tab_id = finish_authorization(
                    registry[layer.type], configuration, payload, request.args["code"]
                )
            return redirect(self._oauth2_completion_url(tab_id))
        except (ValueError, ProviderRequestError):
            return self.response_400(
                message=t("Unable to complete authorization; start again")
            )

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
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: array
                        items:
                          type: object
                          properties:
                            id:
                              type: string
                            name:
                              type: string
                            description:
                              type: string
                              nullable: true
                            short_name:
                              type: string
                              nullable: true
                              description: >-
                                Short display name the provider declares,
                                for compact UI such as a provider picker.
                            logo_url:
                              type: string
                              nullable: true
                              description: >-
                                Path of the provider's logo on this server,
                                relative to the application root (clients
                                prefix it as they do other API paths), or
                                null when the provider declares none.
            401:
              $ref: '#/components/responses/401'
        """
        result = [
            {
                "id": key,
                "name": cls.name,  # type: ignore[attr-defined]
                "description": cls.description,  # type: ignore[attr-defined]
                # Classes registered without the decorator lack these fields.
                "short_name": getattr(cls, "short_name", None),
                "logo_url": getattr(cls, "logo_url", None),
            }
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
                    draft_uuid:
                      type: string
                      format: uuid
                    semantic_layer_uuid:
                      type: string
                      format: uuid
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
        if not cls or not isinstance(sl_type, str):
            return self.response_400(message=f"Unknown type: {sl_type}")

        try:
            body, resource = self._schema_configuration(body, sl_type)
        except ValueError:
            return self.response_400(message=t("Configuration is unavailable"))
        with semantic_layer_context(sl_type, resource):
            # Enriching the schema hands the submitted configuration to the
            # provider, which may contact the hosts it names. That is part of
            # configuring a layer, so it requires write access; read-only callers
            # get the static schema.
            parsed_config = None
            readiness: SemanticCredentialReadiness = (
                SemanticCredentialReadiness.UNRESOLVED
            )
            config: Any
            if isinstance(
                config := body.get("configuration"), dict
            ) and security_manager.can_access("can_write", "SemanticLayer"):
                readiness = credential_readiness(config)
                parsed_config = _parse_partial_config(cls, config)
                if parsed_config is None:
                    readiness = SemanticCredentialReadiness.UNRESOLVED

            schema, authentication_action, warning = _enrich_configuration_schema(
                cls, parsed_config, readiness
            )

            if parsed_config is not None and isinstance(
                cls.get_oauth2_config(parsed_config), OAuth2Config
            ):
                from superset.semantic_layers.oauth2_client import configuration_actions

                actions = [
                    asdict(action)
                    for action in configuration_actions(
                        cls, parsed_config.model_dump(mode="python", by_alias=True)
                    )
                ]
            else:
                actions = [
                    asdict(action)
                    for action in cls.get_configuration_actions(parsed_config)
                ]
            for action in actions:
                if (
                    action["id"] == authentication_action
                    and action["status"] == "connected"
                ):
                    action["status"] = "required"

        payload: dict[str, Any] = {"result": schema, "actions": actions}
        if warning:
            payload["warning"] = warning
        resp = make_response(json.dumps(payload, sort_keys=False), 200)
        resp.headers["Content-Type"] = "application/json; charset=utf-8"
        return resp

    @staticmethod
    def _schema_configuration(
        body: dict[str, Any], sl_type: str
    ) -> tuple[dict[str, Any], str | None]:
        """Bind credentials only to owned drafts or unchanged, editable layers."""
        from superset.commands.semantic_layer.update import unmask_stored_configuration
        from superset.commands.utils import current_user_can_modify_object
        from superset.semantic_layers.drafts import load_draft, require_manager

        if identifier := body.get("draft_uuid"):
            draft = load_draft(db.session, identifier)
            if draft.type != sl_type:
                raise ValueError("Draft type mismatch")
            return {
                **body,
                "configuration": json.loads(draft.configuration),
            }, identifier
        if identifier := body.get("semantic_layer_uuid"):
            require_manager()
            if not isinstance(identifier, str):
                raise ValueError("Invalid connection identifier")
            identifier = str(UUID(identifier))
            layer = SemanticLayerDAO.find_by_uuid(identifier)
            if (
                layer is None
                or layer.type != sl_type
                or not current_user_can_modify_object(layer)
            ):
                raise ValueError("Connection is unavailable")
            try:
                layer.raise_for_access()
            except SupersetSecurityException as ex:
                raise ValueError("Connection is unavailable") from ex
            configuration = body.get("configuration")
            if not isinstance(configuration, dict):
                raise ValueError("Configuration must be an object")
            try:
                configuration = unmask_stored_configuration(
                    layer.configuration, configuration, sl_type
                )
            except SemanticLayerInvalidError as ex:
                raise ValueError("Configuration is unavailable") from ex
            unchanged = json.loads(layer.configuration) == configuration
            return {
                **body,
                "configuration": configuration,
            }, identifier if unchanged else None
        return body, None

    @expose(
        "/type/<sl_type>/actions/<action_id>",
        methods=("POST",),
    )
    @protect()
    @_requires_semantic_layers
    @safe
    @handle_api_exception
    @statsd_metrics
    @requires_json
    def configuration_action(
        self,
        sl_type: str,
        action_id: str,
    ) -> FlaskResponse:
        """Require an owned draft before starting a pre-save authorization.
        ---
        post:
          summary: Require a private draft for pre-save authorization
          deprecated: true
          parameters:
          - in: path
            name: sl_type
            required: true
            schema:
              type: string
          - in: path
            name: action_id
            required: true
            schema:
              type: string
          responses:
            '400':
              description: Create a private draft before authorizing
        """
        return self.response_400(message=t("Create a private draft before authorizing"))

    @expose("/<uuid>/actions", methods=("GET",))
    @protect_read("SemanticLayer", "SemanticView")
    @safe
    @partial(handle_api_exception, expose_unexpected=False)
    @statsd_metrics
    def configuration_actions(self, uuid: str) -> FlaskResponse:
        """Return configuration actions for an existing semantic layer.
        ---
        get:
          summary: List personal configuration actions for a semantic layer
          parameters:
          - in: path
            name: uuid
            required: true
            schema:
              type: string
              format: uuid
          - in: query
            name: view_uuid
            description: Semantic view through which the user accesses the layer
            schema:
              type: string
              format: uuid
          responses:
            200:
              description: Available configuration actions and their connection status
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: array
                        items:
                          type: object
                          properties:
                            id:
                              type: string
                            label:
                              type: string
                            status:
                              type: string
                              enum: [required, connected, expired, error]
                            required:
                              type: boolean
                            message:
                              type: string
                              nullable: true
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        layer, error = self._action_layer(uuid, request.args.get("view_uuid"))
        if error is not None:
            return error
        assert layer is not None

        cls = registry.get(layer.type)
        if not cls:
            return self.response_400(message=f"Unknown type: {layer.type}")
        configuration = layer.configuration
        if isinstance(configuration, str):
            configuration = json.loads(configuration)

        with semantic_layer_context(layer.type, str(layer.uuid)):
            parsed_config = _parse_partial_config(cls, configuration or {})
            if parsed_config is not None and isinstance(
                cls.get_oauth2_config(parsed_config), OAuth2Config
            ):
                from superset.semantic_layers.oauth2_client import configuration_actions

                actions = [
                    asdict(action)
                    for action in configuration_actions(
                        cls, parsed_config.model_dump(mode="python", by_alias=True)
                    )
                ]
            else:
                actions = [
                    asdict(action)
                    for action in cls.get_configuration_actions(parsed_config)
                ]
        return self.response(200, result=actions)

    @expose("/<uuid>/actions/<action_id>", methods=("POST",))
    @protect_read("SemanticLayer", "SemanticView")
    @safe
    @partial(handle_api_exception, expose_unexpected=False)
    @statsd_metrics
    def semantic_layer_action(
        self,
        uuid: str,
        action_id: str,
    ) -> FlaskResponse:
        """Start a personal configuration action for an existing layer.
        ---
        post:
          summary: Start a personal configuration action for a semantic layer
          parameters:
          - in: path
            name: uuid
            required: true
            schema:
              type: string
              format: uuid
          - in: path
            name: action_id
            required: true
            schema:
              type: string
          - in: query
            name: view_uuid
            description: Semantic view through which the user accesses the layer
            schema:
              type: string
              format: uuid
          responses:
            200:
              description: Authorization URL and connection correlation ID
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          redirect_url:
                            type: string
                            format: uri
                          tab_id:
                            type: string
                            format: uuid
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        layer, error = self._action_layer(uuid, request.args.get("view_uuid"))
        if error is not None:
            return error
        assert layer is not None

        cls = registry.get(layer.type)
        if not cls:
            return self.response_400(message=f"Unknown type: {layer.type}")
        configuration = layer.configuration
        if isinstance(configuration, str):
            configuration = json.loads(configuration)

        tab_id = str(uuid4())
        completion_url = self._oauth2_completion_url(tab_id)
        with semantic_layer_context(layer.type, str(layer.uuid)):
            parsed_config = _parse_partial_config(cls, configuration or {})
            try:
                from superset.semantic_layers.oauth2_client import start_authorization

                if isinstance(cls.get_oauth2_config(parsed_config), OAuth2Config):
                    if action_id != "oauth2":
                        raise ValueError("Unknown action")
                    return self.response(
                        200,
                        result={
                            "redirect_url": start_authorization(
                                cls,
                                configuration,
                                tab_id,
                                request.args.get("view_uuid"),
                            ),
                            "tab_id": tab_id,
                        },
                    )
                result = cls.execute_configuration_action(
                    action_id,
                    parsed_config,
                    completion_url,
                )
            except ValueError as ex:
                log_provider_failure(
                    "Unable to start the connection",
                    ex,
                    layer_uuid=layer.uuid,
                    view_id=None,
                )
                return self.response_400(message=t("Unable to start the connection"))
        return self.response(200, result={**asdict(result), "tab_id": tab_id})

    @staticmethod
    def _oauth2_completion_url(tab_id: str) -> str:
        """Return the same-origin page that signals a completed connection."""
        return url_for(
            "SemanticLayerRestApi.oauth2_complete", tab_id=tab_id, _external=True
        )

    def _action_layer(
        self, uuid: str, view_uuid: str | None = None
    ) -> tuple[SemanticLayer | None, FlaskResponse | None]:
        """Authorize a personal action using its originating data resource."""
        if not is_semantic_layers_enabled():
            return None, self.response_404()
        if get_user_id() is None:
            return None, self.response_401()
        layer = SemanticLayerDAO.find_by_uuid(uuid)
        if layer is None:
            return None, self.response_404()
        try:
            if view_uuid is None:
                layer.raise_for_access()
            else:
                try:
                    parsed_uuid = UUID(view_uuid)
                except ValueError:
                    return None, self.response_400(message="Invalid semantic view UUID")
                view = (
                    db.session.query(SemanticView)
                    .filter(
                        SemanticView.uuid == parsed_uuid,
                        SemanticView.semantic_layer_uuid == layer.uuid,
                    )
                    .one_or_none()
                )
                if view is None:
                    return None, self.response_404()
                view.raise_for_access()
        except SupersetSecurityException as ex:
            return None, self.response(403, message=ex.message)
        return layer, None

    @expose("/<uuid>/oauth2/<action_id>", methods=("GET",))
    @protect_read("SemanticLayer", "SemanticView")
    @safe
    @partial(handle_api_exception, expose_unexpected=False)
    @statsd_metrics
    def oauth2_start(self, uuid: str, action_id: str) -> FlaskResponse:
        """Start a personal connection after an OAuth2 error link is clicked.
        ---
        get:
          summary: Redirect to the semantic layer's authorization provider
          parameters:
          - in: path
            name: uuid
            required: true
            schema:
              type: string
              format: uuid
          - in: path
            name: action_id
            required: true
            schema:
              type: string
          - in: query
            name: tab_id
            required: true
            description: Correlation ID for the initiating browser tab
            schema:
              type: string
              format: uuid
          - in: query
            name: view_uuid
            description: Semantic view through which the user accesses the layer
            schema:
              type: string
              format: uuid
          responses:
            302:
              description: Redirect to the authorization provider
              headers:
                Location:
                  description: Provider authorization URL
                  schema:
                    type: string
                    format: uri
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        layer, error = self._action_layer(uuid, request.args.get("view_uuid"))
        if error is not None:
            return error
        assert layer is not None
        try:
            tab_id = str(UUID(request.args.get("tab_id", "")))
        except ValueError:
            return self.response_400(message=t("Invalid OAuth2 tab ID"))
        cls = registry.get(layer.type)
        if cls is None:
            return self.response_400(message=f"Unknown type: {layer.type}")
        configuration = json.loads(layer.configuration or "{}")
        with semantic_layer_context(layer.type, str(layer.uuid)):
            parsed_config = _parse_partial_config(cls, configuration)
            try:
                from superset.semantic_layers.oauth2_client import start_authorization

                if isinstance(cls.get_oauth2_config(parsed_config), OAuth2Config):
                    if action_id != "oauth2":
                        raise ValueError("Unknown action")
                    return redirect(
                        start_authorization(
                            cls, configuration, tab_id, request.args.get("view_uuid")
                        )
                    )
                result = cls.execute_configuration_action(
                    action_id, parsed_config, self._oauth2_completion_url(tab_id)
                )
            except ValueError:
                return self.response_400(message=t("Unable to start the connection"))
        return redirect(result.redirect_url)

    @expose("/oauth2/complete/<uuid:tab_id>", methods=("GET",))
    @protect_read("SemanticLayer", "SemanticView")
    @safe
    def oauth2_complete(self, tab_id: UUID) -> FlaskResponse:
        """Notify the initiating tab without exposing credentials to the browser.
        ---
        get:
          summary: Notify the initiating tab that OAuth authorization completed
          parameters:
          - in: path
            name: tab_id
            required: true
            schema:
              type: string
              format: uuid
          responses:
            200:
              description: HTML page that signals completion without exposing tokens
              content:
                text/html:
                  schema:
                    type: string
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        if not is_semantic_layers_enabled():
            return self.response_404()
        if get_user_id() is None:
            return self.response_401()
        return make_response(
            render_template("superset/oauth2.html", tab_id=str(tab_id))
        )

    @expose("/<uuid>/schema/runtime", methods=("POST",))
    @protect()
    @_requires_semantic_layers
    @safe
    @handle_api_exception
    @statsd_metrics
    def runtime_schema(self, uuid: str) -> FlaskResponse:
        """Get runtime schema for a stored semantic layer.
        ---
        post:
          summary: Get runtime schema for a semantic layer
          parameters:
          - in: path
            schema:
              type: string
            name: uuid
          requestBody:
            content:
              application/json:
                schema:
                  type: object
                  properties:
                    runtime_data:
                      type: object
          responses:
            200:
              description: Runtime JSON Schema
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        layer = SemanticLayerDAO.find_by_uuid(uuid)
        if not layer:
            return self.response_404()

        try:
            layer.raise_for_access()
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message)

        body = request.get_json(silent=True) or {}
        runtime_data = body.get("runtime_data")

        cls = registry.get(layer.type)
        if not cls:
            return self.response_400(message=f"Unknown type: {layer.type}")

        try:
            with semantic_layer_context(layer.type, str(layer.uuid)):
                from superset.semantic_layers.oauth2_client import discovery_credentials

                credentials = discovery_credentials(
                    cls, json.loads(layer.configuration)
                )
                schema: dict[str, Any] = cls.get_runtime_schema(
                    layer.implementation.configuration,  # type: ignore[attr-defined]
                    runtime_data,
                    transport=build_provider_transport(),
                    readiness=credential_readiness(json.loads(layer.configuration)),
                    **credentials,
                )
        except OAuth2RedirectError:
            raise
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message, errors=[ex.to_dict()])
        except Exception as ex:  # pylint: disable=broad-except
            log_provider_failure(
                "Error fetching semantic layer runtime schema",
                ex,
                layer_uuid=layer.uuid,
            )
            return self.response_400(
                message=provider_request_message(ex)
                if isinstance(ex, ProviderRequestError)
                else t("Unable to fetch semantic layer runtime schema.")
            )

        return self.response(200, result=schema)

    @expose("/<uuid>/views", methods=("POST",))
    @protect()
    @_requires_semantic_layers
    @safe
    @handle_api_exception
    @statsd_metrics
    def views(self, uuid: str) -> FlaskResponse:
        """List available views from a semantic layer.
        ---
        post:
          summary: List available views from a semantic layer
          parameters:
          - in: path
            schema:
              type: string
            name: uuid
          requestBody:
            content:
              application/json:
                schema:
                  type: object
                  properties:
                    runtime_data:
                      type: object
          responses:
            200:
              description: Available views
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        layer = SemanticLayerDAO.find_by_uuid(uuid)
        if not layer:
            return self.response_404()

        try:
            layer.raise_for_access()
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message)

        body = request.get_json(silent=True) or {}
        runtime_data = body.get("runtime_data", {})

        try:
            views = layer.implementation.get_semantic_views(runtime_data)
            prepared_keys: dict[str, str] = {
                view.name: json.dumps(
                    layer.implementation.prepare_view_configuration(
                        view.name, runtime_data or {}
                    ),
                    sort_keys=True,
                )
                for view in views
            }
        except OAuth2RedirectError:
            raise
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message, errors=[ex.to_dict()])
        except Exception as ex:  # pylint: disable=broad-except
            log_provider_failure(
                "Error fetching semantic views", ex, layer_uuid=layer.uuid
            )
            return self.response_400(
                message=t(
                    "Unable to fetch semantic views. Check the layer configuration."
                )
            )

        # Check which views already exist with the same runtime config. An
        # archived view keeps its slot, so it counts as added; only its restore
        # audience is told it is archived and which view it is.
        with skip_visibility_filter(db.session, SemanticView):
            existing = SemanticLayerDAO.get_semantic_views(str(layer.uuid))
        existing_views: dict[tuple[str, str], SemanticView] = {}
        for v in existing:
            config = v.configuration
            if isinstance(config, str):
                config = json.loads(config)
            existing_views[(v.name, json.dumps(config or {}, sort_keys=True))] = v

        result: list[dict[str, Any]] = []
        for view in sorted(views, key=lambda v: v.name):
            twin: SemanticView | None = existing_views.get(
                (view.name, prepared_keys[view.name])
            )
            item: dict[str, Any] = {
                "name": view.name,
                "already_added": twin is not None,
            }
            if (
                twin is not None
                and twin.deleted_at is not None
                and is_feature_enabled("SOFT_DELETE")
                and current_user_can_modify_object(twin)
            ):
                item["archived"] = True
            result.append(item)
        return self.response(200, result=result)

    @expose("/", methods=("POST",))
    @protect()
    @_requires_semantic_layers
    @safe
    @statsd_metrics
    @requires_json
    def post(self) -> FlaskResponse:
        """Create a semantic layer.
        ---
        post:
          summary: Create a semantic layer
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  type: object
                  properties:
                    name:
                      type: string
                    description:
                      type: string
                    type:
                      type: string
                    draft_uuid:
                      type: string
                      format: uuid
                    configuration:
                      type: object
                    cache_timeout:
                      type: integer
          responses:
            201:
              description: Semantic layer created
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            422:
              $ref: '#/components/responses/422'
        """
        try:
            item = self.add_model_schema.load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        try:
            new_model = CreateSemanticLayerCommand(item).run()
            return self.response(201, result={"uuid": str(new_model.uuid)})
        except SemanticLayerInvalidError as ex:
            return self.response_422(message=str(ex))
        except SemanticLayerCreateFailedError as ex:
            logger.error(
                "Error creating semantic layer: %s",
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))

    @expose("/<uuid>", methods=("PUT",))
    @protect()
    @_requires_semantic_layers
    @safe
    @statsd_metrics
    @requires_json
    def put(self, uuid: str) -> FlaskResponse:
        """Update a semantic layer.
        ---
        put:
          summary: Update a semantic layer
          parameters:
          - in: path
            schema:
              type: string
            name: uuid
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  type: object
                  properties:
                    name:
                      type: string
                    description:
                      type: string
                    draft_uuid:
                      type: string
                      format: uuid
                    configuration:
                      type: object
                    base_generation:
                      type: string
                      format: uuid
                      nullable: true
                    cache_timeout:
                      type: integer
          responses:
            200:
              description: Semantic layer updated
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
        """
        try:
            item = self.edit_model_schema.load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        try:
            changed_model = UpdateSemanticLayerCommand(uuid, item).run()
            return self.response(200, result={"uuid": str(changed_model.uuid)})
        except SemanticLayerNotFoundError:
            return self.response_404()
        except SemanticLayerForbiddenError as ex:
            return self.response(403, message=str(ex))
        except SemanticLayerInvalidError as ex:
            return self.response_422(message=str(ex))
        except SemanticLayerUpdateFailedError as ex:
            logger.error(
                "Error updating semantic layer: %s",
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))

    @expose("/<uuid>/clear_cache", methods=("POST",))
    @protect()
    @_requires_semantic_layers
    @safe
    @statsd_metrics
    @requires_json
    def clear_cache(self, uuid: str) -> FlaskResponse:
        """Invalidate saved semantic-layer metadata without provider discovery.
        ---
        post:
          summary: Clear a semantic layer's cache
          parameters:
          - in: path
            name: uuid
            required: true
            schema:
              type: string
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  type: object
                  additionalProperties: false
          responses:
            200:
              description: Cache cleared; reload to fetch metadata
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
        """
        if request.get_json(silent=True) != {}:
            return self.response_400(message="Expected an empty JSON object")
        try:
            ClearSemanticLayerCacheCommand(uuid).run()
        except SemanticLayerNotFoundError:
            return self.response_404()
        except SemanticLayerForbiddenError as ex:
            return self.response(403, message=str(ex))
        except SemanticLayerUpdateFailedError as ex:
            return self.response_422(message=str(ex))
        return self.response(200, message="Cache cleared; reload to fetch metadata")

    @expose("/<uuid>", methods=("DELETE",))
    @protect()
    @_requires_semantic_layers
    @safe
    @statsd_metrics
    def delete(self, uuid: str) -> FlaskResponse:
        """Delete a semantic layer.
        ---
        delete:
          summary: Delete a semantic layer
          parameters:
          - in: path
            schema:
              type: string
            name: uuid
          responses:
            200:
              description: Semantic layer deleted
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              description: >-
                The semantic layer still contains semantic views, or it could
                not be deleted
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
        """
        try:
            DeleteSemanticLayerCommand(uuid).run()
            return self.response(200, message="OK")
        except SemanticLayerNotFoundError:
            return self.response_404()
        except SemanticLayerForbiddenError as ex:
            return self.response(403, message=str(ex))
        except SemanticLayerDeleteViewsExistFailedError as ex:
            return self.response_422(message=str(ex))
        except SemanticLayerDeleteFailedError as ex:
            logger.error(
                "Error deleting semantic layer: %s",
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))

    @expose("/connections/", methods=("GET",))
    @protect_read("Database", "SemanticLayer")
    @_requires_semantic_layers
    @safe
    @statsd_metrics
    @rison(get_list_schema)
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.connections",
        log_to_statsd=False,
    )
    def connections(self, **kwargs: Any) -> FlaskResponse:
        """List databases and semantic layers combined.
        ---
        get:
          summary: List databases and semantic layers combined
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_list_schema'
          responses:
            200:
              description: Combined list of databases and semantic layers
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            500:
              $ref: '#/components/responses/500'
        """
        args = kwargs.get("rison", {})
        page = args.get("page", 0)
        page_size = args.get("page_size", 25)
        order_column = args.get("order_column", "changed_on")
        order_direction = args.get("order_direction", "desc")
        filters = args.get("filters", [])

        source_type, name_filter = self._parse_connection_filters(filters)

        all_items = self._fetch_connection_items(source_type, name_filter)

        sort_key = self._get_connection_sort_key(order_column)
        all_items.sort(key=sort_key, reverse=order_direction == "desc")  # type: ignore
        total_count = len(all_items)

        start = page * page_size
        page_items = all_items[start : start + page_size]

        result = [
            self._serialize_database(obj)
            if item_type == "database"
            else self._serialize_semantic_layer(obj)
            for item_type, obj in page_items
        ]

        return self.response(200, count=total_count, result=result)

    @staticmethod
    def _parse_connection_filters(
        filters: list[dict[str, Any]],
    ) -> tuple[str, str | None]:
        """Parse filters into source_type and name_filter."""
        source_type = "all"
        name_filter = None
        for f in filters:
            if f.get("col") == "source_type":
                source_type = f.get("value", "all")
            elif f.get("col") == "database_name" and f.get("opr") == "ct":
                name_filter = f.get("value")
        return source_type, name_filter

    @staticmethod
    def _fetch_connection_items(
        source_type: str,
        name_filter: str | None,
    ) -> list[tuple[str, Any]]:
        """Fetch permitted sources using the same FAB identity as the route gate."""
        db_items: list[tuple[str, Database]] = []
        if source_type in ("all", "database") and security_manager.has_access(
            "can_read", "Database"
        ):
            db_q: Query[Database] = db.session.query(Database).options(
                load_only(
                    Database.id,
                    Database.uuid,
                    Database.database_name,
                    Database.sqlalchemy_uri,
                    Database.encrypted_extra,
                    Database.allow_run_async,
                    Database.allow_dml,
                    Database.allow_file_upload,
                    Database.expose_in_sqllab,
                    Database.changed_on,
                    Database.changed_by_fk,
                )
            )
            # Scope the database inventory exactly as DatabaseRestApi does via
            # its ``base_filters`` (superset/databases/api.py): reaching this
            # ``can_read``-gated endpoint must not expose databases the caller
            # cannot access. The semantic-layer branch below is already
            # access-filtered; this closes the same gap on the database branch.
            # ``DatabaseFilter`` ignores its ``value`` argument (it reads
            # ``security_manager``), so ``None`` matches DatabaseRestApi's
            # ``lambda: []`` factory. It is ANDed with the name filter below, so
            # the order is not load-bearing.
            db_q = DatabaseFilter("id", SQLAInterface(Database)).apply(db_q, None)
            if name_filter:
                db_q = db_q.filter(Database.database_name.ilike(f"%{name_filter}%"))
            db_items = [("database", obj) for obj in db_q.all()]

        sl_items: list[tuple[str, SemanticLayer]] = []
        if source_type in ("all", "semantic_layer") and security_manager.has_access(
            "can_read", "SemanticLayer"
        ):
            sl_q = db.session.query(SemanticLayer).options(
                load_only(
                    SemanticLayer.uuid,
                    SemanticLayer.name,
                    SemanticLayer.type,
                    SemanticLayer.description,
                    SemanticLayer.changed_on,
                    SemanticLayer.changed_by_fk,
                    SemanticLayer.perm,
                )
            )
            if not security_manager.can_access_all_datasources():
                perms = security_manager.user_view_menu_names("datasource_access")
                sl_q = sl_q.filter(SemanticLayer.perm.in_(perms))
            if name_filter:
                sl_q = sl_q.filter(SemanticLayer.name.ilike(f"%{name_filter}%"))
            sl_items = [("semantic_layer", obj) for obj in sl_q.all()]

        # TODO: move sort + pagination to SQL before GA.
        return db_items + sl_items  # type: ignore

    @staticmethod
    def _get_connection_sort_key(order_column: str) -> Any:
        """Return a sort key function for connection items."""

        def _sort_key_changed_on(
            item: tuple[str, Database | SemanticLayer],
        ) -> float:
            changed_on = item[1].changed_on
            return changed_on.timestamp() if changed_on else 0.0

        def _sort_key_name(
            item: tuple[str, Database | SemanticLayer],
        ) -> str:
            obj = item[1]
            raw = (
                obj.database_name  # type: ignore[union-attr]
                if item[0] == "database"
                else obj.name
            )
            return raw.lower()

        sort_key_map = {
            "changed_on_delta_humanized": _sort_key_changed_on,
            "database_name": _sort_key_name,
        }
        return sort_key_map.get(order_column, _sort_key_changed_on)

    @staticmethod
    def _serialize_database(obj: Database) -> dict[str, Any]:
        changed_by = obj.changed_by
        return {
            "source_type": "database",
            "id": obj.id,
            "uuid": str(obj.uuid),
            "database_name": obj.database_name,
            "backend": obj.backend,
            "engine_information": obj.engine_information,
            "allow_run_async": obj.allow_run_async,
            "allow_dml": obj.allow_dml,
            "allow_file_upload": obj.allow_file_upload,
            "expose_in_sqllab": obj.expose_in_sqllab,
            "changed_on_delta_humanized": obj.changed_on_delta_humanized(),
            "changed_by": {
                "first_name": changed_by.first_name,
                "last_name": changed_by.last_name,
            }
            if changed_by
            else None,
        }

    @staticmethod
    def _serialize_semantic_layer(obj: SemanticLayer) -> dict[str, Any]:
        changed_by = obj.changed_by
        sl_type = obj.type
        cls = registry.get(sl_type)
        type_name = cls.name if cls else sl_type  # type: ignore[attr-defined]
        return {
            "source_type": "semantic_layer",
            "uuid": str(obj.uuid),
            "database_name": obj.name,
            "backend": type_name,
            "sl_type": sl_type,
            "description": obj.description,
            "allow_run_async": None,
            "allow_dml": None,
            "allow_file_upload": None,
            "expose_in_sqllab": None,
            "changed_on_delta_humanized": obj.changed_on_delta_humanized(),
            "changed_by": {
                "first_name": changed_by.first_name,
                "last_name": changed_by.last_name,
            }
            if changed_by
            else None,
        }

    @expose("/", methods=("GET",))
    @protect()
    @_requires_semantic_layers
    @safe
    @statsd_metrics
    def get_list(self) -> FlaskResponse:
        """List all semantic layers.
        ---
        get:
          summary: List all semantic layers
          responses:
            200:
              description: A list of semantic layers
            401:
              $ref: '#/components/responses/401'
        """
        layers = SemanticLayerDAO.find_all()
        result = [_serialize_layer(layer) for layer in layers]
        return self.response(200, result=result)

    @expose("/<uuid>", methods=("GET",))
    @protect()
    @_requires_semantic_layers
    @safe
    @statsd_metrics
    def get(self, uuid: str) -> FlaskResponse:
        """Get a single semantic layer.
        ---
        get:
          summary: Get a semantic layer by UUID
          parameters:
          - in: path
            schema:
              type: string
            name: uuid
          responses:
            200:
              description: A semantic layer
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          credential_generation:
                            type: string
                            format: uuid
                            nullable: true
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        layer = SemanticLayerDAO.find_by_uuid(uuid)
        if not layer:
            return self.response_404()
        try:
            layer.raise_for_access()
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message)

        return self.response(200, result=_serialize_layer(layer))

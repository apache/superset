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
"""REST API for a user's saved views of a dashboard.

Views are personal: every endpoint only ever reads or changes the current
user's own views, on dashboards the user can view.
"""

from __future__ import annotations

import logging
from typing import Callable
from uuid import UUID

from flask import request, Response
from flask_appbuilder.api import expose, protect, safe
from marshmallow import ValidationError

from superset.commands.dashboard.exceptions import (
    DashboardAccessDeniedError,
    DashboardNotFoundError,
)
from superset.commands.dashboard.saved_view.base import max_views_per_user
from superset.commands.dashboard.saved_view.create import (
    CreateDashboardSavedViewCommand,
)
from superset.commands.dashboard.saved_view.delete import (
    DeleteDashboardSavedViewCommand,
)
from superset.commands.dashboard.saved_view.exceptions import (
    DashboardSavedViewCreateFailedError,
    DashboardSavedViewDeleteFailedError,
    DashboardSavedViewDisabledError,
    DashboardSavedViewForbiddenError,
    DashboardSavedViewInvalidError,
    DashboardSavedViewNotFoundError,
    DashboardSavedViewUpdateFailedError,
)
from superset.commands.dashboard.saved_view.resolve import (
    ListDashboardSavedViewsCommand,
    ResolveDashboardSavedViewCommand,
)
from superset.commands.dashboard.saved_view.update import (
    UpdateDashboardSavedViewCommand,
)
from superset.constants import MODEL_API_RW_METHOD_PERMISSION_MAP
from superset.dashboards.saved_views.schemas import (
    DashboardSavedViewPostSchema,
    DashboardSavedViewPutSchema,
    DashboardSavedViewResolvedSchema,
    DashboardSavedViewResponseSchema,
    DashboardSavedViewSkippedFilterSchema,
    serialize_resolved,
    serialize_view,
)
from superset.extensions import event_logger
from superset.utils.core import parse_boolean_string
from superset.views.base_api import BaseSupersetApi, requires_json

logger = logging.getLogger(__name__)


def _log_action(method: str) -> Callable[..., str]:
    return lambda self, *args, **kwargs: f"{self.__class__.__name__}.{method}"


class DashboardSavedViewRestApi(BaseSupersetApi):
    add_model_schema = DashboardSavedViewPostSchema()
    edit_model_schema = DashboardSavedViewPutSchema()
    method_permission_name = MODEL_API_RW_METHOD_PERMISSION_MAP
    allow_browser_login = True
    class_permission_name = "DashboardSavedView"
    previous_class_permission_name = "DashboardSavedViewRestApi"
    previous_method_permission_name = MODEL_API_RW_METHOD_PERMISSION_MAP
    resource_name = "dashboard"
    openapi_spec_tag = "Dashboard Saved Views"
    openapi_spec_component_schemas = (
        DashboardSavedViewPostSchema,
        DashboardSavedViewPutSchema,
        DashboardSavedViewResponseSchema,
        DashboardSavedViewSkippedFilterSchema,
        DashboardSavedViewResolvedSchema,
    )

    def _run(self, success: Callable[[], Response]) -> Response:
        """Run an endpoint, turning command errors into HTTP responses."""
        try:
            return success()
        except ValidationError as ex:
            return self.response_400(message=ex.messages)
        except DashboardSavedViewInvalidError as ex:
            return self.response_422(message=ex.normalized_messages())
        except (DashboardSavedViewForbiddenError, DashboardAccessDeniedError):
            return self.response_403()
        except (
            DashboardSavedViewDisabledError,
            DashboardSavedViewNotFoundError,
            DashboardNotFoundError,
        ):
            return self.response_404()
        except (
            DashboardSavedViewCreateFailedError,
            DashboardSavedViewUpdateFailedError,
            DashboardSavedViewDeleteFailedError,
        ) as ex:
            logger.error("Saved view change failed: %s", ex, exc_info=True)
            return self.response_422(message=str(ex))

    @expose("/<id_or_slug>/saved_views/", methods=("GET",))
    @protect()
    @safe
    @event_logger.log_this_with_context(
        action=_log_action("get_list"),
        log_to_statsd=False,
        include_request_data=False,
    )
    def get_list(self, id_or_slug: str) -> Response:
        """List the current user's saved views of a dashboard.
        ---
        get:
          summary: List the current user's saved views of a dashboard
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: The dashboard ID or slug
          responses:
            200:
              description: The user's views, sorted by name
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      count:
                        type: integer
                      max_count:
                        type: integer
                        description: How many views a user can keep per dashboard
                      result:
                        type: array
                        items:
                          $ref: '#/components/schemas/DashboardSavedViewResponseSchema'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """

        def success() -> Response:
            _, views = ListDashboardSavedViewsCommand(id_or_slug).run()
            return self.response(
                200,
                count=len(views),
                max_count=max_views_per_user(),
                result=[serialize_view(view) for view in views],
            )

        return self._run(success)

    @expose("/<id_or_slug>/saved_views/", methods=("POST",))
    @protect()
    @safe
    @event_logger.log_this_with_context(
        action=_log_action("post"),
        log_to_statsd=False,
        include_request_data=False,
    )
    @requires_json
    def post(self, id_or_slug: str) -> Response:
        """Save the current user's filter selections as a view of a dashboard.
        ---
        post:
          summary: Save filter selections as a view of a dashboard
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: The dashboard ID or slug
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/DashboardSavedViewPostSchema'
          responses:
            201:
              description: The view was saved
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/DashboardSavedViewResponseSchema'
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

        def success() -> Response:
            properties = self.add_model_schema.load(request.json)
            view = CreateDashboardSavedViewCommand(id_or_slug, properties).run()
            return self.response(201, result=serialize_view(view))

        return self._run(success)

    @expose("/<id_or_slug>/saved_views/<uuid:view_id>", methods=("PUT",))
    @protect()
    @safe
    @event_logger.log_this_with_context(
        action=_log_action("put"),
        log_to_statsd=False,
        include_request_data=False,
    )
    @requires_json
    def put(self, id_or_slug: str, view_id: UUID) -> Response:
        """Rename a view, replace its selections or change the default view.
        ---
        put:
          summary: Update one of the current user's saved views
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: The dashboard ID or slug
          - in: path
            schema:
              type: string
              format: uuid
            name: view_id
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/DashboardSavedViewPutSchema'
          responses:
            200:
              description: The view was updated
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/DashboardSavedViewResponseSchema'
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

        def success() -> Response:
            properties = self.edit_model_schema.load(request.json)
            view = UpdateDashboardSavedViewCommand(
                id_or_slug, view_id, properties
            ).run()
            return self.response(200, result=serialize_view(view))

        return self._run(success)

    @expose("/<id_or_slug>/saved_views/<uuid:view_id>", methods=("DELETE",))
    @protect()
    @safe
    @event_logger.log_this_with_context(
        action=_log_action("delete"),
        log_to_statsd=False,
        include_request_data=False,
    )
    def delete(self, id_or_slug: str, view_id: UUID) -> Response:
        """Delete one of the current user's saved views.
        ---
        delete:
          summary: Delete one of the current user's saved views
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: The dashboard ID or slug
          - in: path
            schema:
              type: string
              format: uuid
            name: view_id
          responses:
            200:
              description: The view was deleted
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
            422:
              $ref: '#/components/responses/422'
        """

        def success() -> Response:
            DeleteDashboardSavedViewCommand(id_or_slug, view_id).run()
            return self.response(200, message="OK")

        return self._run(success)

    @expose("/<id_or_slug>/saved_views/<uuid:view_id>/resolved", methods=("GET",))
    @protect()
    @safe
    @event_logger.log_this_with_context(
        action=_log_action("get"),
        log_to_statsd=False,
        include_request_data=False,
    )
    def get(self, id_or_slug: str, view_id: UUID) -> Response:
        """Get a view's selections as they apply to the dashboard now.
        ---
        get:
          summary: Get a saved view's selections as they apply to the dashboard now
          description: >-
            Selections of filters removed from the dashboard are skipped, and
            select filter values the server confirms no longer exist in the
            filter's column are dropped; a value whose absence cannot be
            confirmed is kept. The skipped entries name what was left out;
            nothing is replaced.
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: The dashboard ID or slug
          - in: path
            schema:
              type: string
              format: uuid
            name: view_id
          - in: query
            schema:
              type: boolean
            name: refresh
            description: >-
              Re-read a filter column once when a saved value is missing from
              its cached values. Set it for an explicit apply, not for the
              check of the default view on dashboard load.
          responses:
            200:
              description: The selections to apply
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/DashboardSavedViewResolvedSchema'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """

        def success() -> Response:
            resolved = ResolveDashboardSavedViewCommand(
                id_or_slug,
                view_id,
                refresh_missing=parse_boolean_string(request.args.get("refresh")),
            ).run()
            assert resolved is not None
            return self.response(200, result=serialize_resolved(resolved))

        return self._run(success)

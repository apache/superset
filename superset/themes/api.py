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
import logging
from datetime import datetime
from io import BytesIO
from typing import Any
from zipfile import ZipFile

from flask import current_app as app, request, Response
from flask_appbuilder.api import expose, protect, rison as parse_rison, safe
from flask_appbuilder.const import API_RESULT_RES_KEY
from flask_appbuilder.models.sqla.interface import SQLAInterface
from flask_babel import ngettext
from marshmallow import ValidationError
from werkzeug.datastructures import FileStorage

from superset.commands.importers.v1.utils import (
    get_contents_from_bundle,
    open_import_bundle,
)
from superset.commands.theme.create import CreateThemeCommand
from superset.commands.theme.delete import DeleteThemeCommand
from superset.commands.theme.exceptions import (
    SystemThemeInUseError,
    SystemThemeProtectedError,
    ThemeDeleteFailedError,
    ThemeForbiddenError,
    ThemeInvalidError,
    ThemeNotFoundError,
)
from superset.commands.theme.export import ExportThemesCommand
from superset.commands.theme.importers.dispatcher import ImportThemesCommand
from superset.commands.theme.set_system_theme import (
    ClearSystemDarkThemeCommand,
    ClearSystemDefaultThemeCommand,
    SetSystemDarkThemeCommand,
    SetSystemDefaultThemeCommand,
)
from superset.commands.theme.update import UpdateThemeCommand
from superset.constants import MODEL_API_RW_METHOD_PERMISSION_MAP, RouteMethod
from superset.daos.theme import ThemeDAO
from superset.extensions import event_logger
from superset.models.core import Theme
from superset.security.manager import (
    attach_extra_editors,
    attach_extra_editors_to_rows,
)
from superset.subjects.filters import FilterRelatedSubjects, subject_type_filter
from superset.themes.filters import ThemeAllTextFilter
from superset.themes.schemas import (
    get_delete_ids_schema,
    get_export_ids_schema,
    openapi_spec_methods_override,
    ThemePostSchema,
    ThemePutSchema,
)
from superset.utils.core import (
    parse_boolean_string,
    send_export_zip,
    write_zip_entry,
)
from superset.views.base_api import (
    BaseSupersetModelRestApi,
    RelatedFieldFilter,
    statsd_metrics,
)
from superset.views.filters import BaseFilterRelatedUsers, FilterRelatedUsers

logger = logging.getLogger(__name__)


class ThemeRestApi(BaseSupersetModelRestApi):
    datamodel = SQLAInterface(Theme)

    include_route_methods = RouteMethod.REST_MODEL_VIEW_CRUD_SET | {
        RouteMethod.EXPORT,
        RouteMethod.IMPORT,
        RouteMethod.RELATED,
        "bulk_delete",  # not using RouteMethod since locally defined
        "set_system_default",
        "set_system_dark",
        "unset_system_default",
        "unset_system_dark",
        "system",
    }
    class_permission_name = "Theme"
    method_permission_name = {
        **MODEL_API_RW_METHOD_PERMISSION_MAP,
        "set_system_default": "write",
        "set_system_dark": "write",
        "unset_system_default": "write",
        "unset_system_dark": "write",
        "system": "read",
    }

    resource_name = "theme"
    allow_browser_login = True

    show_columns = [
        "changed_on_delta_humanized",
        "changed_by.first_name",
        "changed_by.id",
        "changed_by.last_name",
        "created_by.first_name",
        "created_by.id",
        "created_by.last_name",
        "editors.id",
        "editors.label",
        "editors.type",
        "json_data",
        "id",
        "is_system",
        "is_system_default",
        "is_system_dark",
        "theme_name",
        "uuid",
    ]
    list_columns = [
        "changed_on_delta_humanized",
        "changed_by.first_name",
        "changed_by.id",
        "changed_by.last_name",
        "changed_by_name",
        "created_on",
        "created_by.first_name",
        "created_by.id",
        "created_by.last_name",
        "editors.id",
        "editors.label",
        "editors.type",
        "json_data",
        "id",
        "is_system",
        "is_system_default",
        "is_system_dark",
        "theme_name",
        "uuid",
    ]

    list_select_columns = list_columns + ["changed_on", "created_on", "changed_by_fk"]
    add_columns = ["json_data", "theme_name"]
    edit_columns = add_columns
    order_columns = ["theme_name"]

    add_model_schema = ThemePostSchema()
    edit_model_schema = ThemePutSchema()

    search_filters = {"theme_name": [ThemeAllTextFilter]}
    allowed_rel_fields = {"created_by", "changed_by", "editors"}

    apispec_parameter_schemas = {
        "get_delete_ids_schema": get_delete_ids_schema,
        "get_export_ids_schema": get_export_ids_schema,
    }
    openapi_spec_tag = "Themes"
    openapi_spec_methods = openapi_spec_methods_override

    order_rel_fields = {
        "editors": ("label", "asc"),
    }
    text_field_rel_fields = {
        "editors": "label",
    }
    extra_fields_rel_fields = {
        "editors": ["type", "active", "secondary_label", "img"],
    }

    related_field_filters = {
        "changed_by": RelatedFieldFilter("first_name", FilterRelatedUsers),
        "editors": RelatedFieldFilter("label", FilterRelatedSubjects),
    }
    base_related_field_filters = {
        "changed_by": [["id", BaseFilterRelatedUsers, lambda: []]],
        "editors": [
            [
                "type",
                subject_type_filter("SUBJECTS_RELATED_TYPES_THEMES"),
                lambda: [],
            ]
        ],
    }

    def pre_get(self, data: dict[str, Any]) -> None:
        """Attach ``extra_editors``, matching the dashboard/chart GET response."""
        if not app.config.get("EXTRA_EDITORS_RESOLVER"):
            return
        if theme := ThemeDAO.find_by_id(data["id"]):
            attach_extra_editors(data[API_RESULT_RES_KEY], theme)

    def pre_get_list(self, data: dict[str, Any]) -> None:
        """Attach ``extra_editors`` to each row, matching the single-object GET."""
        super().pre_get_list(data)
        attach_extra_editors_to_rows(data, Theme)

    @expose("/<int:pk>", methods=("DELETE",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.delete",
        log_to_statsd=False,
    )
    def delete(self, pk: int) -> Response:
        """Delete a theme.
        ---
        delete:
          summary: Delete a theme
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          responses:
            200:
              description: Theme deleted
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
            500:
              $ref: '#/components/responses/500'
        """
        try:
            DeleteThemeCommand([pk]).run()
            return self.response(
                200,
                message=ngettext(
                    "Deleted %(num)d theme",
                    "Deleted %(num)d themes",
                    num=1,
                ),
            )
        except ThemeNotFoundError:
            return self.response_404()
        except SystemThemeProtectedError:
            return self.response_403()
        except ThemeForbiddenError:
            return self.response_403()
        except SystemThemeInUseError as ex:
            return self.response_422(message=ex.message)
        except ThemeDeleteFailedError as ex:
            logger.exception("Theme delete failed for ID: %s", pk)
            return self.response_422(message=ex.message)

    @expose("/", methods=("DELETE",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.bulk_delete",
        log_to_statsd=False,
    )
    @parse_rison(get_delete_ids_schema)
    def bulk_delete(self, **kwargs: Any) -> Response:
        """Bulk delete themes.
        ---
        delete:
          summary: Bulk delete themes
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_delete_ids_schema'
          responses:
            200:
              description: Themes bulk delete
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
            500:
              $ref: '#/components/responses/500'
        """
        item_ids = kwargs["rison"]
        try:
            DeleteThemeCommand(item_ids).run()
            return self.response(
                200,
                message=ngettext(
                    "Deleted %(num)d theme",
                    "Deleted %(num)d themes",
                    num=len(item_ids),
                ),
            )
        except ThemeNotFoundError:
            return self.response_404()
        except SystemThemeProtectedError:
            return self.response_403()
        except ThemeForbiddenError:
            return self.response_403()
        except SystemThemeInUseError as ex:
            return self.response_422(message=ex.message)
        except ThemeDeleteFailedError as ex:
            logger.exception("Theme delete failed for IDs: %s", item_ids)
            return self.response_422(message=ex.message)

    @expose("/<int:pk>", methods=("PUT",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.put",
        log_to_statsd=False,
    )
    def put(self, pk: int) -> Response:
        """Update a theme.
        ---
        put:
          summary: Update a theme
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          requestBody:
            description: Theme schema
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/ThemeRestApi.put'
          responses:
            200:
              description: Theme updated
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        type: number
                      result:
                        $ref: '#/components/schemas/ThemeRestApi.put'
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
            if not request.json:
                return self.response_400(message="Request body is required")

            # Log the incoming request for debugging
            logger.debug("PUT request data for theme %s: %s", pk, request.json)

            # Filter out read-only fields that shouldn't be in the schema
            filtered_data = {
                k: v
                for k, v in request.json.items()
                if k in ["theme_name", "json_data", "editors"]
            }

            item = self.edit_model_schema.load(filtered_data)
        except ValidationError as error:
            logger.exception(
                "Validation error in PUT /theme/%s: %s", pk, error.messages
            )
            return self.response_400(message=error.messages)

        try:
            changed_model = UpdateThemeCommand(pk, item).run()
            return self.response(200, id=changed_model.id, result=item)
        except ThemeNotFoundError:
            return self.response_404()
        except SystemThemeProtectedError:
            return self.response_403()
        except SystemThemeInUseError:
            return self.response_403()
        except ThemeForbiddenError:
            return self.response_403()
        except ThemeInvalidError as ex:
            return self.response_422(message=ex.normalized_messages())
        except Exception:
            logger.exception("Unexpected error in PUT /theme/%s", pk)
            return self.response_422(
                message="An error occurred while processing the request."
            )

    @expose("/", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.post",
        log_to_statsd=False,
    )
    def post(self) -> Response:
        """Create a theme.
        ---
        post:
          summary: Create a theme
          requestBody:
            description: Theme schema
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/ThemeRestApi.post'
          responses:
            201:
              description: Theme created
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        type: number
                      result:
                        $ref: '#/components/schemas/ThemeRestApi.post'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        try:
            if not request.json:
                return self.response_400(message="Request body is required")

            logger.debug("POST request data for new theme: %s", request.json)
            item = self.add_model_schema.load(request.json)
        except ValidationError as error:
            logger.exception("Validation error in POST /theme: %s", error.messages)
            return self.response_400(message=error.messages)

        try:
            new_theme = CreateThemeCommand(item).run()
            return self.response(201, id=new_theme.id, result=item)
        except ThemeInvalidError as ex:
            return self.response_422(message=ex.normalized_messages())
        except Exception:
            logger.exception("Unexpected error in POST /theme")
            return self.response_422(
                message="An error occurred while processing the request."
            )

    @expose("/export/", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @parse_rison(get_export_ids_schema)
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.export",
        log_to_statsd=False,
    )
    def export(self, **kwargs: Any) -> Response:
        """Download multiple themes as YAML files.
        ---
        get:
          summary: Download multiple themes as YAML files
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_export_ids_schema'
          responses:
            200:
              description: Theme export
              content:
                application/zip:
                  schema:
                    type: string
                    format: binary
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        requested_ids = kwargs["rison"]

        timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        root = f"theme_export_{timestamp}"
        filename = f"{root}.zip"

        buf = BytesIO()
        with ZipFile(buf, "w") as bundle:
            try:
                for file_name, file_content in ExportThemesCommand(requested_ids).run():
                    write_zip_entry(
                        bundle, f"{root}/{file_name}", file_content().encode()
                    )
            except ThemeNotFoundError:
                return self.response_404()
        buf.seek(0)

        return send_export_zip(buf, filename)

    @expose("/import/", methods=("POST",))
    @protect()
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.import_",
        log_to_statsd=False,
    )
    def import_(self) -> Response:
        """Import themes from a ZIP file.
        ---
        post:
          summary: Import themes from a ZIP file
          requestBody:
            required: true
            content:
              multipart/form-data:
                schema:
                  type: object
                  properties:
                    formData:
                      type: string
                      format: binary
                    overwrite:
                      type: string
                    ignore_unknown_fields:
                      description: >-
                        skip fields this Superset version doesn't recognise;
                        skipped fields are returned in `warnings`
                      type: boolean
          responses:
            200:
              description: Theme imported
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
                      warnings:
                        description: >-
                          fields skipped because this Superset version doesn't
                          recognise them, as `<file>: <field path>`
                        type: array
                        items:
                          type: string
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        upload = request.files.get("formData")
        if not upload:
            return self.response_400()
        if not isinstance(upload, FileStorage):
            return self.response_400()

        with open_import_bundle(upload) as bundle:
            contents = get_contents_from_bundle(bundle)

        if not contents:
            raise ValidationError("No valid theme files found in the uploaded zip")

        overwrite = request.form.get("overwrite") == "true"
        ignore_unknown_fields = parse_boolean_string(
            request.form.get("ignore_unknown_fields", "false")
        )

        command = ImportThemesCommand(
            contents,
            overwrite=overwrite,
            ignore_unknown_fields=ignore_unknown_fields,
        )
        command.run()
        return self.response(
            200, message="Theme imported successfully", warnings=command.warnings
        )

    @expose("/<int:pk>/set_system_default", methods=("PUT",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.set_system_default"
        ),
        log_to_statsd=False,
    )
    def set_system_default(self, pk: int) -> Response:
        """Set a theme as the system default theme.
        ---
        put:
          summary: Set a theme as the system default theme
          parameters:
          - in: path
            schema:
              type: integer
            description: The theme id
            name: pk
          responses:
            200:
              description: Theme successfully set as system default
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        type: integer
                      result:
                        type: string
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
        # Check if user is admin
        from superset import security_manager

        if not security_manager.is_admin():
            return self.response(
                403, message="Only administrators can set system themes"
            )

        # Check if UI theme administration is enabled
        if not app.config.get("ENABLE_UI_THEME_ADMINISTRATION", False):
            return self.response(403, message="UI theme administration is not enabled")

        try:
            command = SetSystemDefaultThemeCommand(pk)
            theme = command.run()
            return self.response(200, id=theme.id, result="success")
        except ThemeNotFoundError:
            return self.response_404()
        except Exception:
            logger.exception("Error setting system default theme %s", pk)
            return self.response_422(
                message="An error occurred while processing the request."
            )

    @expose("/<int:pk>/set_system_dark", methods=("PUT",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.set_system_dark"
        ),
        log_to_statsd=False,
    )
    def set_system_dark(self, pk: int) -> Response:
        """Set a theme as the system dark theme.
        ---
        put:
          summary: Set a theme as the system dark theme
          parameters:
          - in: path
            schema:
              type: integer
            description: The theme id
            name: pk
          responses:
            200:
              description: Theme successfully set as system dark
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        type: integer
                      result:
                        type: string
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
        # Check if user is admin
        from superset import security_manager

        if not security_manager.is_admin():
            return self.response(
                403, message="Only administrators can set system themes"
            )

        # Check if UI theme administration is enabled
        if not app.config.get("ENABLE_UI_THEME_ADMINISTRATION", False):
            return self.response(403, message="UI theme administration is not enabled")

        try:
            command = SetSystemDarkThemeCommand(pk)
            theme = command.run()
            return self.response(200, id=theme.id, result="success")
        except ThemeNotFoundError:
            return self.response_404()
        except Exception:
            logger.exception("Error setting system dark theme %s", pk)
            return self.response_422(
                message="An error occurred while processing the request."
            )

    @expose("/unset_system_default", methods=("DELETE",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.unset_system_default"
        ),
        log_to_statsd=False,
    )
    def unset_system_default(self) -> Response:
        """Clear the system default theme.
        ---
        delete:
          summary: Clear the system default theme
          responses:
            200:
              description: System default theme cleared
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: string
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            500:
              $ref: '#/components/responses/500'
        """
        # Check if user is admin
        from superset import security_manager

        if not security_manager.is_admin():
            return self.response(
                403, message="Only administrators can set system themes"
            )

        # Check if UI theme administration is enabled
        if not app.config.get("ENABLE_UI_THEME_ADMINISTRATION", False):
            return self.response(403, message="UI theme administration is not enabled")

        try:
            ClearSystemDefaultThemeCommand().run()
            return self.response(200, result="success")
        except Exception:
            logger.exception("Error clearing system default theme")
            return self.response_422(
                message="An error occurred while processing the request."
            )

    @expose("/unset_system_dark", methods=("DELETE",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.unset_system_dark"
        ),
        log_to_statsd=False,
    )
    def unset_system_dark(self) -> Response:
        """Clear the system dark theme.
        ---
        delete:
          summary: Clear the system dark theme
          responses:
            200:
              description: System dark theme cleared
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: string
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            500:
              $ref: '#/components/responses/500'
        """
        # Check if user is admin
        from superset import security_manager

        if not security_manager.is_admin():
            return self.response(
                403, message="Only administrators can set system themes"
            )

        # Check if UI theme administration is enabled
        if not app.config.get("ENABLE_UI_THEME_ADMINISTRATION", False):
            return self.response(403, message="UI theme administration is not enabled")

        try:
            ClearSystemDarkThemeCommand().run()
            return self.response(200, result="success")
        except Exception:
            logger.exception("Error clearing system dark theme")
            return self.response_422(
                message="An error occurred while processing the request."
            )

    @expose("/system", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.system",
        log_to_statsd=False,
    )
    def system(self) -> Response:
        """Return the resolved system theme slice used to bootstrap the page.
        ---
        get:
          summary: Get the resolved system default and dark themes
          description: >-
            Returns the same processed theme payload embedded in the page
            bootstrap: the resolved system default and dark themes, the default
            mode, and the UI theme administration flag. The client uses this to
            apply system theme changes live without a full page reload, keeping
            the result identical to what a reload would render.
          responses:
            200:
              description: Resolved system theme slice
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          default:
                            type: object
                          dark:
                            type: object
                          defaultMode:
                            type: string
                          enableUiThemeAdministration:
                            type: boolean
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            500:
              $ref: '#/components/responses/500'
        """
        # Local import to avoid a circular import between superset.views.base
        # and this module (mirrors the security_manager import pattern above).
        from superset.views.base import get_theme_bootstrap_data

        return self.response(200, result=get_theme_bootstrap_data()["theme"])

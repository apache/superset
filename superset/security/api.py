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
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from flask import after_this_request, current_app, g, request, Response, session
from flask_appbuilder import expose
from flask_appbuilder.api import rison as parse_rison, safe, SQLAInterface
from flask_appbuilder.api.schemas import get_list_schema
from flask_appbuilder.security.decorators import limit, permission_name, protect
from flask_appbuilder.security.sqla.apis.user.validator import (
    PasswordComplexityValidator,
)
from flask_appbuilder.security.sqla.models import RegisterUser, Role
from flask_babel import gettext as _
from flask_wtf.csrf import generate_csrf
from marshmallow import (
    EXCLUDE,
    fields,
    post_load,
    RAISE,
    Schema,
    validate,
    ValidationError,
)
from sqlalchemy import asc, desc
from sqlalchemy.orm import selectinload
from sqlalchemy.sql.elements import ColumnElement

from superset.commands.dashboard.embedded.exceptions import (
    EmbeddedDashboardAccessDeniedError,
    EmbeddedDashboardNotFoundError,
)
from superset.commands.exceptions import ForbiddenError
from superset.commands.security.exceptions import (
    PasswordRecoveryFailedError,
    PasswordRecoveryInvalidTokenError,
    RolesNotFoundError,
)
from superset.commands.security.export_roles import ExportRolesCommand, RoleExport
from superset.commands.security.import_roles import (
    ImportRolesCommand,
    MAX_PERMISSION_PAIRS_PER_IMPORT,
    MAX_ROLES_PER_IMPORT,
)
from superset.commands.security.password_recovery import (
    RequestPasswordRecoveryCommand,
    ResetPasswordWithTokenCommand,
)
from superset.constants import RouteMethod
from superset.exceptions import SupersetGenericErrorException
from superset.extensions import db, event_logger, security_manager
from superset.security import password_recovery, second_factor, totp
from superset.security.guest_token import (
    build_guest_token_audit_payload,
    GuestTokenIdentityError,
    GuestTokenResourceType,
)
from superset.security.manager import _log_audit_event
from superset.utils.core import get_user_id
from superset.utils.filters import BaseAllTextFilter
from superset.utils.json import (
    dumps as json_dumps,
    JSONDecodeError,
    loads as json_loads,
)
from superset.views.base_api import (
    BaseSupersetApi,
    BaseSupersetModelRestApi,
    requires_json,
    statsd_metrics,
)

logger = logging.getLogger(__name__)


class PermissiveSchema(Schema):
    """
    A marshmallow schema that ignores unexpected fields, instead of throwing an error.
    """

    class Meta:  # pylint: disable=too-few-public-methods
        unknown = EXCLUDE


class UserSchema(PermissiveSchema):
    username = fields.String()
    first_name = fields.String()
    last_name = fields.String()
    attributes = fields.Dict(
        keys=fields.String(), values=fields.Raw(allow_none=True), allow_none=True
    )


class ResourceSchema(PermissiveSchema):
    type = fields.Enum(GuestTokenResourceType, by_value=True, required=True)
    id = fields.String(required=True)

    @post_load
    def convert_enum_to_value(  # pylint: disable=unused-argument
        self,
        data: dict[str, Any],
        **kwargs: Any,
    ) -> dict[str, Any]:
        # we don't care about the enum, we want the value inside
        data["type"] = data["type"].value
        return data


def validate_rls_clause_not_blank(value: str) -> None:
    """
    Reject an empty or whitespace-only RLS clause.

    Each guest RLS rule is wrapped as ``({clause})`` in the query's WHERE
    clause (see ``get_sqla_row_level_filters``), so a blank clause produces
    ``WHERE ()`` and the query fails on the database with a syntax error that
    gives no hint about the guest token. To apply no filter, send ``"rls": []``.
    """
    if not value.strip():
        raise ValidationError(
            "RLS rule clause must not be empty. To apply no row-level filter, "
            "omit the rule (send an empty rls list)."
        )


class RlsRuleSchema(Schema):
    """
    Schema for a single row-level security rule attached to a guest token.

    Unlike the other guest-token schemas, this one rejects unknown fields
    instead of silently dropping them. A rule is scoped to a dataset only when
    it carries a valid positive integer ``dataset`` key; a rule with no
    ``dataset`` is treated as global and its ``clause`` is applied to every
    dataset the embedded resource can reach (see ``get_guest_rls_filters``).
    Silently excluding an unexpected field -- most commonly a mistyped or
    legacy scope key such as ``datasource`` -- would therefore turn an intended
    dataset-scoped rule into a global one without any feedback to the caller.
    Raising on unknown fields surfaces the mistake as an HTTP 400 before a
    token is ever issued and keeps the accepted payload aligned with the
    documented ``RlsRule`` contract (``dataset`` and ``clause``).

    For the same reason ``dataset`` is constrained to strict, positive
    integers: a falsy value such as ``0`` (or ``false``, which marshmallow
    coerces to ``0``) would pass a bare ``Integer`` field but then read as
    falsy in ``get_guest_rls_filters``, silently widening a scoped rule to
    every dataset.
    """

    class Meta:  # pylint: disable=too-few-public-methods
        unknown = RAISE

    dataset = fields.Integer(strict=True, validate=validate.Range(min=1))
    clause = fields.String(required=True, validate=validate_rls_clause_not_blank)


class GuestTokenCreateSchema(PermissiveSchema):
    user = fields.Nested(UserSchema)
    resources = fields.List(fields.Nested(ResourceSchema), required=True)
    rls = fields.List(fields.Nested(RlsRuleSchema), required=True)
    datasets = fields.List(
        fields.Integer(),
        load_default=None,
        allow_none=True,
        metadata={
            "description": (
                "Optional allowlist of dataset IDs the guest may access. "
                "When omitted all datasets linked to the embedded dashboard "
                "are accessible, preserving the default behaviour."
            )
        },
    )


class RoleResponseSchema(PermissiveSchema):
    id = fields.Integer()
    name = fields.String()
    user_ids = fields.List(fields.Integer())
    permission_ids = fields.List(fields.Integer())


class RolesResponseSchema(PermissiveSchema):
    count = fields.Integer()
    ids = fields.List(fields.Integer())
    result = fields.List(fields.Nested(RoleResponseSchema))


# Names are stored verbatim and reach the metadata database driver. Control
# characters (including NUL) and lone surrogates are not storable on every
# backend and would surface as a server error. Format characters are invisible
# and can hide or reorder part of a name, so they are rejected too, except for
# the zero-width non-joiner and joiner: scripts such as Persian and several
# Indic scripts use those in ordinary words, so they must remain importable.
_UNSUPPORTED_NAME_CATEGORIES = frozenset({"Cc", "Cs"})
_SUPPORTED_FORMAT_CHARACTERS = frozenset({"\u200c", "\u200d"})


def _validate_name_characters(value: str) -> None:
    """Reject characters that cannot be stored or that hide part of a name."""
    for character in value:
        category = unicodedata.category(character)
        if category in _UNSUPPORTED_NAME_CATEGORIES or (
            category == "Cf" and character not in _SUPPORTED_FORMAT_CHARACTERS
        ):
            raise ValidationError(
                _("Names must not contain control or format characters.")
            )


class PermissionNameSchema(PermissiveSchema):
    name = fields.String(
        required=True,
        validate=[validate.Length(min=1, max=100), _validate_name_characters],
    )


class ViewMenuNameSchema(PermissiveSchema):
    name = fields.String(
        required=True,
        validate=[validate.Length(min=1, max=255), _validate_name_characters],
    )


class RolePermissionExportSchema(PermissiveSchema):
    permission = fields.Nested(PermissionNameSchema, required=True)
    view_menu = fields.Nested(ViewMenuNameSchema, required=True)


class RoleExportSchema(PermissiveSchema):
    name = fields.String(
        required=True,
        validate=[validate.Length(min=1, max=64), _validate_name_characters],
    )
    permissions = fields.List(
        fields.Nested(RolePermissionExportSchema),
        required=True,
    )


class RolesExportResponseSchema(PermissiveSchema):
    result = fields.List(fields.Nested(RoleExportSchema))


# A real export of a large installation is far below this; the cap only keeps
# an accidental or malicious upload from being read into a worker's memory.
MAX_ROLE_IMPORT_BYTES = 10 * 1024 * 1024

# Bound on the role IDs a single export request can select. "Export all" needs
# none, and the selected role list comes from the Roles page, where it can only
# hold as many roles as one page shows. The cap also keeps the single ``IN``
# lookup below the 999 bound parameters older SQLite builds allow.
MAX_ROLE_EXPORT_IDS = 500

# Role IDs are primary keys. A value outside the signed 64-bit range cannot
# exist and makes the database driver raise ``OverflowError`` while binding it,
# which would surface as a 500 instead of a validation error.
MAX_ROLE_ID = 2**63 - 1


def _validate_import_payload_size(payload: Any) -> None:
    """Reject entry counts the import command would refuse anyway.

    The byte cap bounds the body, not the work: a 10 MB array of tiny role
    objects describes far more entries than an import accepts, and schema
    validation would allocate an object per entry before the command's own
    caps ran.
    """
    if not isinstance(payload, list):
        return
    if len(payload) > MAX_ROLES_PER_IMPORT:
        raise ValidationError(
            _(
                "At most %(max)s roles can be imported at once.",
                max=MAX_ROLES_PER_IMPORT,
            )
        )
    permission_entry_count = sum(
        len(role["permissions"])
        for role in payload
        if isinstance(role, dict) and isinstance(role.get("permissions"), list)
    )
    if permission_entry_count > MAX_PERMISSION_PAIRS_PER_IMPORT:
        raise ValidationError(
            _(
                "At most %(max)s permission entries can be imported at once.",
                max=MAX_PERMISSION_PAIRS_PER_IMPORT,
            )
        )


def _export_exceeds_import_limits(roles: list[RoleExport]) -> bool:
    """Return whether an export would be refused by the import endpoint."""
    if len(roles) > MAX_ROLES_PER_IMPORT:
        return True
    permission_entry_count = sum(len(role["permissions"]) for role in roles)
    if permission_entry_count > MAX_PERMISSION_PAIRS_PER_IMPORT:
        return True
    return len(json_dumps(roles, indent=2).encode("utf-8")) > MAX_ROLE_IMPORT_BYTES


def _read_roles_from_import_request() -> list[dict[str, Any]]:
    """Parse and validate the roles file attached to an import request."""
    if request.mimetype != "multipart/form-data":
        raise ValidationError(_("Request MIME type is not 'multipart/form-data'"))

    uploaded_file = request.files.get("file")
    if not uploaded_file:
        raise ValidationError(_("A JSON file is required."))

    contents = uploaded_file.read(MAX_ROLE_IMPORT_BYTES + 1)
    if len(contents) > MAX_ROLE_IMPORT_BYTES:
        raise ValidationError(_("The uploaded file is too large (maximum 10 MB)."))

    try:
        payload = json_loads(contents)
    except (UnicodeDecodeError, JSONDecodeError, RecursionError, ValueError) as ex:
        # Deeply nested JSON exhausts the parser's recursion limit, and an
        # integer literal beyond Python's digit limit raises a plain ValueError;
        # treat both as malformed input rather than a server fault.
        raise ValidationError(_("The uploaded file is not valid JSON.")) from ex

    if not isinstance(payload, list):
        raise ValidationError(
            _(
                "The uploaded file must contain a JSON array of roles. Use the "
                "array under `result` from an export response."
            )
        )

    _validate_import_payload_size(payload)
    roles = RoleExportSchema(many=True).load(payload)
    if not roles:
        raise ValidationError(_("The uploaded file contains no roles."))
    return roles


guest_token_create_schema = GuestTokenCreateSchema()


class SecurityRestApi(BaseSupersetApi):
    resource_name = "security"
    allow_browser_login = True
    openapi_spec_tag = "Security"

    @expose("/csrf_token/", methods=("GET",))
    @event_logger.log_this
    @protect()
    @safe
    @statsd_metrics
    @permission_name("read")
    def csrf_token(self) -> Response:
        """Get the CSRF token.
        ---
        get:
          summary: Get the CSRF token
          responses:
            200:
              description: Result contains the CSRF token
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                        result:
                          type: string
            401:
              $ref: '#/components/responses/401'
            500:
              $ref: '#/components/responses/500'
        """
        return self.response(200, result=generate_csrf())

    @expose("/guest_token/", methods=("POST",))
    @event_logger.log_this
    @protect()
    @safe
    @statsd_metrics
    @permission_name("grant_guest_token")
    @requires_json
    def guest_token(self) -> Response:
        """Get a guest token that can be used for auth in embedded Superset.
        ---
        post:
          summary: Get a guest token
          requestBody:
            description: Parameters for the guest token
            required: true
            content:
              application/json:
                schema: GuestTokenCreateSchema
          responses:
            200:
              description: Result contains the guest token
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                        token:
                          type: string
            401:
              $ref: '#/components/responses/401'
            400:
              $ref: '#/components/responses/400'
            500:
              $ref: '#/components/responses/500'
        """
        try:
            body = guest_token_create_schema.load(request.json)
            self.appbuilder.sm.validate_guest_token_resources(
                body["resources"], datasets=body.get("datasets")
            )
            guest_token_validator_hook = current_app.config.get(
                "GUEST_TOKEN_VALIDATOR_HOOK"
            )
            # Run validator to ensure the token parameters are OK.
            if guest_token_validator_hook is not None:
                if callable(guest_token_validator_hook):
                    if not guest_token_validator_hook(body):
                        raise ValidationError(message="Guest token validation failed")
                else:
                    raise SupersetGenericErrorException(
                        message="Guest token validator hook not callable"
                    )
            # TODO: Add generic validation:
            # make sure username doesn't reference an existing user
            # check rls rules for validity?
            token = self.appbuilder.sm.create_guest_access_token(
                body.get("user", {}),
                body["resources"],
                body["rls"],
                **({"datasets": body["datasets"]} if "datasets" in body else {}),
            )
            audit_payload = build_guest_token_audit_payload(
                issuer_user_id=get_user_id(),
                source_ip=request.remote_addr,
                body=body,
                token=token,
                header_name=current_app.config["GUEST_TOKEN_HEADER_NAME"],
                header_budget_bytes=current_app.config["GUEST_TOKEN_HEADER_MAX_BYTES"],
            )
            logger.info("Guest token issued: %s", audit_payload)
            if audit_payload["header_budget_exceeded"]:
                logger.warning(
                    "Guest token exceeds configured request-header budget: "
                    "token_bytes=%s header_bytes=%s header_budget_bytes=%s",
                    audit_payload["token_bytes"],
                    audit_payload["header_bytes"],
                    audit_payload["header_budget_bytes"],
                )
            return self.response(200, token=token)
        except EmbeddedDashboardNotFoundError as error:
            return self.response_400(message=error.message)
        except EmbeddedDashboardAccessDeniedError as error:
            # The minting principal is not entitled to the dashboard being
            # scoped (see validate_guest_token_resources): an authorization
            # denial, not a server fault, so answer 403 rather than letting
            # @safe turn it into a logged 500.
            # FAB 5.x: response_403() takes no message argument (unlike
            # response_400), so build the 403 explicitly.
            return self.response(403, message=error.message)
        except ValidationError as error:
            return self.response_400(message=error.messages)
        except GuestTokenIdentityError as error:
            return self.response_400(message=str(error))


class RoleRestAPI(BaseSupersetApi):
    """
    APIs for listing roles with usersIds and permissionsIds, and for importing
    and exporting roles with their permissions.
    """

    resource_name = "security/roles"
    allow_browser_login = True
    openapi_spec_tag = "Security Roles"
    # Only the schemas an endpoint references by name belong here. Nested
    # schemas (RolePermissionExportSchema, PermissionNameSchema,
    # ViewMenuNameSchema) are registered when apispec resolves the fields that
    # reference them; listing them as well registers each twice, once under its
    # class name and once under the name the name resolver derives.
    openapi_spec_component_schemas = (
        RoleExportSchema,
        RoleResponseSchema,
        RolesExportResponseSchema,
        RolesResponseSchema,
    )

    @expose("/search/", methods=["GET"])
    @event_logger.log_this
    @protect()
    @safe
    @parse_rison(get_list_schema)
    @statsd_metrics
    @permission_name("list_roles")
    def get_list(self, **kwargs: Any) -> Response:
        """
        List roles, including associated user IDs and permission IDs.

        ---
        get:
          summary: List roles
          description: Fetch a paginated list of roles with user and permission IDs.
          parameters:
            - in: query
              name: q
              schema:
                type: object
                properties:
                  order_column:
                    type: string
                    enum: ["id", "name"]
                    default: "id"
                  order_direction:
                    type: string
                    enum: ["asc", "desc"]
                    default: "asc"
                  page:
                    type: integer
                    default: 0
                  page_size:
                    type: integer
                    default: 10
                  filters:
                    type: array
                    items:
                      type: object
                      properties:
                        col:
                          type: string
                          enum: ["user_ids", "permission_ids", "name"]
                        value:
                          type: string
          responses:
            200:
              description: Successfully retrieved roles
              content:
                application/json:
                  schema: RolesResponseSchema
            400:
              description: Bad request (invalid input)
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      error:
                        type: string
            403:
              description: Forbidden
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      error:
                        type: string
        """
        try:
            args = kwargs.get("rison", {})
            order_column = args.get("order_column", "id")
            order_direction = args.get("order_direction", "asc")

            valid_columns = ["id", "name"]
            if order_column not in valid_columns:
                return self.response_400(
                    message=f"Invalid order column: {order_column}"
                )

            order_by = getattr(Role, order_column)
            order_by = asc(order_by) if order_direction == "asc" else desc(order_by)

            page = args.get("page", 0)
            page_size = args.get("page_size", 10)

            query = db.session.query(Role).options(
                selectinload(Role.permissions),
                selectinload(Role.user),
                selectinload(Role.groups),
            )

            filters = args.get("filters", [])
            filter_dict = {f["col"]: f["value"] for f in filters if "col" in f}

            if "user_ids" in filter_dict:
                query = query.filter(Role.user.any(id=filter_dict["user_ids"]))

            if "permission_ids" in filter_dict:
                query = query.filter(
                    Role.permissions.any(id=filter_dict["permission_ids"])
                )

            if "group_ids" in filter_dict:
                query = query.filter(Role.groups.any(id=filter_dict["group_ids"]))

            if "name" in filter_dict:
                query = query.filter(Role.name.ilike(f"%{filter_dict['name']}%"))

            total_count = query.count()

            roles = (
                query.order_by(order_by).offset(page * page_size).limit(page_size).all()
            )

            return self.response(
                200,
                result=[
                    {
                        "id": role.id,
                        "name": role.name,
                        "user_ids": [user.id for user in role.user],
                        "permission_ids": [perm.id for perm in role.permissions],
                        "group_ids": [group.id for group in role.groups],
                    }
                    for role in roles
                ],
                count=total_count,
                ids=[role.id for role in roles],
            )
        except ForbiddenError as e:
            return self.response_403(message=str(e))
        except Exception:
            # Log the full error server-side for operator visibility, but return
            # a generic message so internal details (ORM/driver error text, SQL
            # fragments, schema names) are not echoed back to the caller.
            logger.exception("Unexpected error in RoleRestAPI.get_list")
            return self.response_500(message="An unexpected error occurred")

    @expose("/export/", methods=["GET"])
    @event_logger.log_this
    @protect()
    @safe
    @statsd_metrics
    @permission_name("export_roles")
    def export_roles(self) -> Response:  # noqa: C901
        """Export roles and their permissions.

        ---
        get:
          summary: Export roles
          description: >-
            Return roles with their permission/view-menu pairs. The array under
            `result` uses the same JSON format written by
            `superset fab export-roles`; saved on its own, it can be imported
            through the CLI or the import endpoint.
          parameters:
            - in: query
              name: ids
              schema:
                type: string
              description: >-
                Comma-separated role IDs to export. When omitted, every role is
                exported.
          responses:
            200:
              description: Successfully exported roles
              content:
                application/json:
                  schema:
                    $ref: '#/components/schemas/RolesExportResponseSchema'
            400:
              description: Invalid role IDs or export exceeds the import limits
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
              description: One or more roles were not found
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
        """
        role_ids: list[int] | None = None
        if (ids := request.args.get("ids")) is not None:
            # Build the set incrementally so the cap bounds the work: a request
            # with many repeated IDs still costs one entry because it selects
            # nothing new, and the set never exceeds the cap before it is
            # sorted.
            role_id_set: set[int] = set()
            for role_id in ids.split(","):
                if not role_id:
                    continue
                try:
                    role_id_set.add(int(role_id))
                except ValueError:
                    return self.response_400(
                        message=_("Role IDs must be comma-separated integers.")
                    )
                if len(role_id_set) > MAX_ROLE_EXPORT_IDS:
                    return self.response_400(
                        message=_(
                            "At most %(max)s role IDs can be exported at once.",
                            max=MAX_ROLE_EXPORT_IDS,
                        )
                    )
            role_ids = sorted(role_id_set)
            if not role_ids:
                return self.response_400(message=_("No role IDs were provided."))
            if role_ids[0] < 1 or role_ids[-1] > MAX_ROLE_ID:
                return self.response_400(message=_("Invalid role IDs."))

        try:
            exported_roles = ExportRolesCommand(role_ids).run()
        except RolesNotFoundError as ex:
            # The exception carries the status the API responds with, so a not
            # found role is a 404 here and for the app-wide handler alike.
            return self.response(ex.status, message=ex.message)
        except Exception:
            logger.exception("Unexpected error in RoleRestAPI.export_roles")
            return self.response_500(message="An unexpected error occurred")

        # A file produced by export must stay importable: refuse an export that
        # would exceed any of the import endpoint's limits instead of handing
        # the user a file the import endpoint rejects.
        if _export_exceeds_import_limits(exported_roles):
            return self.response_400(
                message=_(
                    "The exported roles exceed the import limits. Export fewer roles."
                )
            )

        # The export is a complete map of the instance's RBAC configuration, so
        # keep it out of browser and intermediary caches.
        response = self.response(200, result=exported_roles)
        response.cache_control.no_store = True
        response.cache_control.no_cache = True
        response.cache_control.must_revalidate = True
        response.cache_control.private = True
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"

        _log_audit_event(
            "RolesExported",
            {
                "role_count": len(exported_roles),
                "role_names": [role["name"] for role in exported_roles],
            },
        )
        return response

    @expose("/import/", methods=["POST"])
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.import_roles",
        log_to_statsd=False,
        include_request_data=False,
    )
    @permission_name("import_roles")
    def import_roles(self) -> Response:
        """Import roles and their permissions.

        ---
        post:
          summary: Import roles
          description: >-
            Create roles and add their permission/view-menu pairs from a JSON
            file in the `superset fab export-roles` format. Importing is
            additive: existing roles keep their permissions and missing
            permissions and view menus are created. Superset-managed roles
            (Admin, Alpha, Gamma, Public, sql_lab and any `FAB_ROLES` role) are
            skipped. User and group memberships are not imported.
          requestBody:
            required: true
            content:
              multipart/form-data:
                schema:
                  type: object
                  properties:
                    file:
                      description: JSON file in the `superset fab export-roles` format
                      type: string
                      format: binary
          responses:
            200:
              description: Roles imported
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
                      result:
                        type: object
                        properties:
                          roles_created:
                            type: integer
                          roles_updated:
                            type: integer
                          permissions_added:
                            type: integer
                          roles_skipped:
                            type: integer
                          skipped_role_names:
                            type: array
                            items:
                              type: string
                          created_role_names:
                            type: array
                            items:
                              type: string
                          updated_role_names:
                            type: array
                            items:
                              type: string
            400:
              description: Invalid file or payload
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        oneOf:
                          - type: object
                          - type: array
                            items:
                              type: string
                          - type: string
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
        """
        try:
            roles = _read_roles_from_import_request()
        except ValidationError as ex:
            return self.response_400(message=ex.messages)

        try:
            result = ImportRolesCommand(roles).run()
        except ValidationError as ex:
            return self.response_400(message=ex.messages)
        except Exception:
            logger.exception("Unexpected error in RoleRestAPI.import_roles")
            return self.response_500(message="An unexpected error occurred")

        # Imported roles bypass the FAB RoleApi hooks, so record the change
        # explicitly for audit purposes.
        _log_audit_event("RolesImported", {**result})

        return self.response(
            200,
            message=_(
                "Imported %(roles_created)s new role(s), updated "
                "%(roles_updated)s role(s), added %(permissions_added)s "
                "permission(s), and skipped %(roles_skipped)s built-in role(s).",
                **result,
            ),
            result=result,
        )


class UserRegistrationAllTextFilter(BaseAllTextFilter):  # pylint: disable=too-few-public-methods
    """
    Global search for pending registrations, on the same columns as the user
    search. Never ``registration_hash``: see ``UserRegistrationsRestAPI``.
    """

    arg_name = "user_registration_all_text"

    def get_columns(self) -> list[ColumnElement[Any]]:
        return [
            RegisterUser.username,
            RegisterUser.first_name + " " + RegisterUser.last_name,
            RegisterUser.email,
        ]


class UserRegistrationsRestAPI(BaseSupersetModelRestApi):
    """
    APIs for listing user registrations (Admin only)
    """

    resource_name = "security/user_registrations"
    datamodel = SQLAInterface(RegisterUser)
    allow_browser_login = True
    # POST/PUT are intentionally excluded: restricting the exposed routes
    # keeps the FAB default create/update handlers from ever being
    # registered, so a mis-granted role cannot silently alter a pending
    # registration. DELETE is kept: the User Registrations admin page
    # deletes pending registrations through this route, and the class is
    # gated Admin-only via ADMIN_ONLY_VIEW_MENUS (keyed on the view-menu
    # name, i.e. every permission on this class, not just specific ones),
    # so exposing it does not grant non-Admin roles anything.
    include_route_methods = {
        RouteMethod.GET,
        RouteMethod.GET_LIST,
        RouteMethod.INFO,
        RouteMethod.DELETE,
    }
    # NOTE: registration_hash is intentionally excluded from both list_columns
    # and search_columns. It is a bearer token for the
    # /register/activation/<hash> flow; exposing it in API responses (and thus
    # logs/caches) or allowing it to be filtered on would let a holder activate
    # the pending account.
    list_columns = [
        "id",
        "username",
        "email",
        "first_name",
        "last_name",
        "registration_date",
    ]
    search_columns = [
        "username",
        "email",
        "first_name",
        "last_name",
        "registration_date",
    ]
    search_filters = {"username": [UserRegistrationAllTextFilter]}


class PasswordRecoveryRequestSchema(Schema):
    email = fields.Email(required=True, validate=validate.Length(1, 320))


class PasswordRecoveryResetSchema(Schema):
    token = fields.String(required=True, validate=validate.Length(1, 256))
    password = fields.String(
        required=True,
        validate=[validate.Length(min=1), PasswordComplexityValidator()],
    )


#: Name of the thread that delivers a recovery email.
RECOVERY_EMAIL_THREAD_NAME = "password-recovery-email"


def _defer_until_response_closed(task: Callable[[], None]) -> None:
    """Run ``task`` on its own thread once the response has been handed over.

    Keeps SMTP latency out of everything the client can time, so timing does
    not reveal whether the address matched an account. Running the send inside
    ``call_on_close`` itself would not be enough: the server only closes the
    connection, and the worker only takes its next request, once that callback
    returns. Failures are logged, never surfaced: the client has already been
    answered.

    The thread is deliberately not a daemon. By the time it runs, the token and
    the resend cooldown are committed, so a lost email locks the user out of
    another link until the cooldown ends. Python waits for non-daemon threads
    before the process exits, so a worker that stops right after answering
    (``max_requests``, a graceful restart) finishes the send first, within the
    server's own shutdown timeout. A worker killed outright still loses it.
    """
    app = current_app._get_current_object()  # pylint: disable=protected-access

    def _run() -> None:
        with app.app_context():
            try:
                task()
            except Exception:  # pylint: disable=broad-except
                logger.warning("Failed to send password recovery email", exc_info=True)

    @after_this_request
    def _register(response: Response) -> Response:
        response.call_on_close(
            threading.Thread(
                target=_run, name=RECOVERY_EMAIL_THREAD_NAME, daemon=False
            ).start
        )
        return response


class PasswordRecoveryRestApi(BaseSupersetApi):
    """Self-service password recovery for ``AUTH_DB`` accounts.

    Both endpoints are anonymous on purpose (no ``@protect``): they are used by
    people who cannot sign in. They are CSRF-protected like any other Superset
    API and rate limited per client address through FAB's limiter. They are
    deliberately not wrapped in ``event_logger.log_this``, which would copy the
    request body (the token and the new password) into the logs table; the
    commands write curated audit events instead.
    """

    resource_name = "security"
    route_base = "/api/v1/security/password_recovery"
    openapi_spec_tag = "Security"
    openapi_spec_component_schemas = (
        PasswordRecoveryRequestSchema,
        PasswordRecoveryResetSchema,
    )

    request_schema = PasswordRecoveryRequestSchema()
    reset_schema = PasswordRecoveryResetSchema()

    @expose("/", methods=("POST",))
    @limit(password_recovery.rate_limit, methods=["POST"])
    @safe
    @statsd_metrics
    @requires_json
    def request_recovery(self) -> Response:
        """Request a password reset link by email.
        ---
        post:
          summary: Request a password reset link
          description: >-
            Emails a single-use password reset link if the address belongs to an
            active account with a local password. The response is the same
            whether or not it does.
          security: []
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/PasswordRecoveryRequestSchema'
          responses:
            200:
              description: Request accepted
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
            400:
              $ref: '#/components/responses/400'
            404:
              $ref: '#/components/responses/404'
            429:
              description: Too many requests
        """
        if not password_recovery.is_enabled():
            return self.response_404()
        try:
            data = self.request_schema.load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        RequestPasswordRecoveryCommand(
            data["email"], dispatch=_defer_until_response_closed
        ).run()
        return self.response(
            200,
            message=_(
                "If an account with that email exists, a password reset link "
                "has been sent."
            ),
        )

    @expose("/reset/", methods=("POST",))
    @limit(password_recovery.rate_limit, methods=["POST"])
    @safe
    @statsd_metrics
    @requires_json
    def reset(self) -> Response:
        """Set a new password using a reset link token.
        ---
        post:
          summary: Reset a password with a recovery token
          description: >-
            Consumes the single-use token from a password reset link and sets the
            account's new password. Every existing browser session for the
            account is signed out.
          security: []
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/PasswordRecoveryResetSchema'
          responses:
            200:
              description: Password reset
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
            400:
              description: >-
                The new password was rejected (``message.password``) or the
                token is invalid, expired or already used (``message.token``)
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: object
            404:
              $ref: '#/components/responses/404'
            429:
              description: Too many requests
        """
        if not password_recovery.is_enabled():
            return self.response_404()
        try:
            data = self.reset_schema.load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        try:
            ResetPasswordWithTokenCommand(data["token"], data["password"]).run()
        except PasswordRecoveryInvalidTokenError as ex:
            return self.response_400(message={"token": [str(ex.message)]})
        except PasswordRecoveryFailedError as ex:
            return self.response(500, message=str(ex.message))
        return self.response(200, message=_("Your password has been reset."))


class SecondFactorVerifySchema(Schema):
    factor = fields.String(required=True, validate=validate.Length(1, 256))
    code = fields.String(required=True, validate=validate.Length(1, 256))


def _auth_rate_limit() -> str:
    return current_app.config["AUTH_RATE_LIMIT"]


def _auth_rate_limit_exempt() -> bool:
    return not current_app.config["AUTH_RATE_LIMITED"]


class SecondFactorRestApi(BaseSupersetApi):
    """The challenge step of a sign-in held for a second factor.

    Anonymous on purpose (no ``@protect``): the user is not signed in yet.
    Every endpoint needs the signed pending-login state that
    ``superset.security.second_factor`` puts in the session after a successful
    primary sign-in. Not wrapped in ``event_logger.log_this``, which would copy
    the code into the logs table.
    """

    resource_name = "security"
    route_base = "/api/v1/security/second_factor"
    openapi_spec_tag = "Security"
    openapi_spec_component_schemas = (SecondFactorVerifySchema,)

    verify_schema = SecondFactorVerifySchema()

    def _start_over(self, message: str | None = None) -> Response:
        session.pop(second_factor.PENDING_KEY, None)
        return self.response(
            401,
            message=message or _("Your sign-in has expired. Sign in again."),
            start_over=True,
        )

    @staticmethod
    def _pending_user(pending: second_factor.PendingLogin) -> Any:
        """The pending user, if still active and their factors still exist."""
        if not all(key in second_factor.registry for key in pending["factors"]):
            return None
        user = security_manager.get_user_by_id(pending["uid"])
        return user if user is not None and user.is_active else None

    @expose("/prompt", methods=("GET",))
    @safe
    @statsd_metrics
    def prompt(self) -> Response:
        """Describe the code form for the pending sign-in.
        ---
        get:
          summary: Get the second-factor prompt
          security: []
          responses:
            200:
              description: The prompt
            401:
              description: No pending sign-in; start over
        """
        pending = second_factor.get_pending()
        user = self._pending_user(pending) if pending else None
        if pending is None or user is None:
            return self._start_over()
        factor = pending["factors"][0]
        with second_factor.provider_call(factor, user) as provider:
            prompt = provider.prompt(user.id)
        return self.response(200, result={"factor": factor, **asdict(prompt)})

    @expose("/resend", methods=("POST",))
    @limit(_auth_rate_limit, methods=["POST"], exempt_when=_auth_rate_limit_exempt)
    @safe
    @statsd_metrics
    def resend(self) -> Response:
        """Send a new code, when the factor allows it.
        ---
        post:
          summary: Resend the second-factor code
          description: >-
            At most three resends per pending sign-in, 30 seconds apart, and
            ten codes per user in 15 minutes.
          security: []
          responses:
            200:
              description: A new code was sent
            400:
              $ref: '#/components/responses/400'
            401:
              description: >-
                No pending sign-in, already verified, or the user is locked;
                start over
            429:
              description: Too many requests
        """
        pending = second_factor.get_pending()
        user = self._pending_user(pending) if pending else None
        if pending is None or user is None:
            return self._start_over()
        # A cookie replayed after verify, or a locked user, gets no new code.
        if second_factor.is_done(pending) or second_factor.is_locked(user.id):
            return self._start_over()
        factor = pending["factors"][0]
        with second_factor.provider_call(factor, user) as provider:
            can_resend = provider.prompt(user.id).can_resend
        if not can_resend:
            return self.response_400(message=_("This factor cannot resend."))
        if not second_factor.claim_resend(pending):
            return self.response(
                429, message=_("Wait a moment before asking for another code.")
            )
        with second_factor.provider_call(factor, user) as provider:
            provider.begin(user.id)
        return self.response(200, message=_("A new code has been sent."))

    @expose("/verify", methods=("POST",))
    @limit(_auth_rate_limit, methods=["POST"], exempt_when=_auth_rate_limit_exempt)
    @safe
    @statsd_metrics
    @requires_json
    def verify(self) -> Response:  # noqa: C901
        """Check the code and complete the pending sign-in.
        ---
        post:
          summary: Verify the second-factor code
          description: >-
            At most five attempts are accepted per pending sign-in; after that
            the user has to sign in again. Ten invalid codes in 15 minutes
            lock the user's sign-in until the window ends, and thirty in a
            UTC day lock it until that day ends.
          security: []
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/SecondFactorVerifySchema'
          responses:
            200:
              description: Signed in; ``redirect`` is where to go next
            400:
              $ref: '#/components/responses/400'
            401:
              description: >-
                Wrong code, or ``start_over`` when the sign-in has expired or
                ran out of attempts
            429:
              description: Too many requests
        """
        try:
            data = self.verify_schema.load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        pending = second_factor.get_pending()
        user = self._pending_user(pending) if pending else None
        if pending is None or user is None:
            return self._start_over()
        if second_factor.is_done(pending):
            return self._start_over()
        factor = data["factor"]
        if factor not in pending["factors"]:
            return self.response_400(message=_("Unknown factor."))

        too_many = _("Too many attempts. Sign in again.")
        locked = _("Too many invalid codes. Try again later.")
        slot = second_factor.claim_attempt(pending)
        if slot is None:
            return self._start_over(too_many)
        failure = second_factor.claim_failure(user.id)
        if failure is None:
            return self._start_over(locked)
        try:
            with second_factor.provider_call(factor, user) as provider:
                # Only ``True`` passes, as in ``check_failure_limit``.
                verified = provider.verify(user.id, data["code"]) is True
        except Exception:  # pylint: disable=broad-except
            logger.exception("Second factor %s failed to verify a code", factor)
            verified = False

        audit = {"username": user.username, "user_id": user.id, "factor": factor}
        if not verified:
            _log_audit_event("UserSecondFactorFailed", audit)
            if second_factor.is_locked(user.id):
                _log_audit_event("UserSecondFactorLocked", audit)
                return self._start_over(locked)
            if slot == second_factor.MAX_ATTEMPTS - 1:
                return self._start_over(too_many)
            return self.response(401, message=_("The code is not valid."))

        second_factor.release(failure)
        # Voids the attempts this sign-in did not use, even on a replayed
        # cookie, and settles a race between two valid codes.
        if not second_factor.claim_done(pending):
            return self._start_over()
        next_url = second_factor.safe_redirect(pending["next"])
        if not second_factor.sign_in(user):
            return self._start_over()
        _log_audit_event("UserSecondFactorVerified", audit)
        _log_audit_event(
            "UserLoggedIn", {"username": user.username, "user_id": user.id}
        )
        return self.response(200, redirect=next_url)


class TotpCodeSchema(Schema):
    code = fields.String(required=True, validate=validate.Length(1, 64))


def _no_store(response: Response) -> Response:
    """Keep a secret or recovery codes out of caches."""
    response.headers["Cache-Control"] = "no-store"
    return response


class TotpRestApi(BaseSupersetApi):
    """Authenticator app (TOTP) enrollment for the signed-in user, and an
    admin reset. Registered when ``AUTH_SECOND_FACTOR_TOTP`` is on.

    Not wrapped in ``event_logger.log_this``, which would copy codes into the
    logs table.
    """

    resource_name = "security"
    route_base = "/api/v1/security/totp"
    # Set explicitly: the permission name must not follow a class rename.
    class_permission_name = "TOTP"
    openapi_spec_tag = "Security"
    openapi_spec_component_schemas = (TotpCodeSchema,)
    allow_browser_login = True

    code_schema = TotpCodeSchema()

    @staticmethod
    def _user_id() -> int | None:
        """The user signed in with a browser session.

        Not an anonymous or embedded guest user, whose role may hold the
        permission too, and not a JWT or API key: a bearer token must not
        enroll a device for the user, or spend their sign-in failure limit.
        """
        user = g.user
        if (
            not getattr(user, "is_authenticated", False)
            or security_manager.is_guest_user(user)
            # Signed in on this browser session, not by a request header.
            or session.get("_user_id") != str(user.id)
        ):
            return None
        return user.id

    def _code(self) -> str | None:
        try:
            return self.code_schema.load(request.json)["code"]
        except ValidationError:
            return None

    @expose("/status", methods=("GET",))
    @protect()
    @permission_name("read")
    @safe
    @statsd_metrics
    def get_status(self) -> Response:
        """Get whether the signed-in user is enrolled.
        ---
        get:
          summary: Get the signed-in user's TOTP enrollment
          responses:
            200:
              description: >-
                ``enrolled``, and ``recovery_codes_left`` when enrolled
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
        """
        if (user_id := self._user_id()) is None:
            return self.response_401()
        return self.response(200, result=totp.status(user_id))

    @expose("/start", methods=("POST",))
    @protect()
    @permission_name("write")
    @safe
    @statsd_metrics
    def start(self) -> Response:
        """Create a pending secret for the signed-in user.
        ---
        post:
          summary: Start TOTP enrollment
          description: >-
            Returns a new secret and its ``otpauth://`` URI. The secret is
            enrolled once ``confirm`` gets a code for it within 10 minutes.
          responses:
            200:
              description: The pending secret and its URI
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
        """
        if (user_id := self._user_id()) is None:
            return self.response_401()
        try:
            result = totp.start(user_id, g.user.username)
        except totp.AlreadyEnrolledError:
            return self.response_400(message=_("Already enrolled. Disable it first."))
        return _no_store(self.response(200, result=result))

    @expose("/confirm", methods=("POST",))
    @protect()
    @permission_name("write")
    @safe
    @statsd_metrics
    @requires_json
    def confirm(self) -> Response:
        """Enroll the pending secret once a code from the app matches it.
        ---
        post:
          summary: Confirm TOTP enrollment
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/TotpCodeSchema'
          responses:
            200:
              description: Enrolled; ``recovery_codes`` are shown only once
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
        """
        if (user_id := self._user_id()) is None:
            return self.response_401()
        code = self._code()
        try:
            codes = totp.confirm(user_id, code) if code else None
        except totp.AlreadyEnrolledError:
            return self.response_400(message=_("Already enrolled."))
        if codes is None:
            return self.response_400(message=_("Invalid or expired code."))
        _log_audit_event(
            "UserSecondFactorEnrolled",
            {"username": g.user.username, "user_id": user_id, "factor": "totp"},
        )
        return _no_store(self.response(200, result={"recovery_codes": codes}))

    @expose("/disable", methods=("POST",))
    @protect()
    @permission_name("write")
    @safe
    @statsd_metrics
    @requires_json
    def disable(self) -> Response:
        """Remove the signed-in user's enrollment, given a current code.
        ---
        post:
          summary: Disable TOTP
          description: >-
            Needs a current code or a recovery code. Invalid codes count
            against the same per-user limit as sign-in.
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/TotpCodeSchema'
          responses:
            200:
              description: Disabled
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            429:
              description: Too many invalid codes
        """
        if (user_id := self._user_id()) is None:
            return self.response_401()
        if not totp.is_enrolled(user_id):
            return self.response_400(message=_("Not enrolled."))
        if not (code := self._code()):
            return self.response_400(message=_("Enter a code."))
        passed = second_factor.check_failure_limit(
            user_id, lambda: totp.disable(user_id, code)
        )
        if passed is None:
            return self.response(
                429, message=_("Too many invalid codes. Try again later.")
            )
        if passed is not True:
            return self.response_400(message=_("The code is not valid."))
        _log_audit_event(
            "UserSecondFactorDisabled",
            {"username": g.user.username, "user_id": user_id, "factor": "totp"},
        )
        return self.response(200, result={"enrolled": False})

    @expose("/users/<int:user_id>", methods=("DELETE",))
    @protect()
    @permission_name("reset_totp")
    @safe
    @statsd_metrics
    def reset(self, user_id: int) -> Response:
        """Remove a user's enrollment, for one who lost their device and codes.
        ---
        delete:
          summary: Reset a user's TOTP enrollment
          parameters:
          - in: path
            schema:
              type: integer
            name: user_id
          responses:
            200:
              description: The user is no longer enrolled
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        user = security_manager.get_user_by_id(user_id)
        if user is None:
            return self.response_404()
        totp.reset(user_id)
        _log_audit_event(
            "UserSecondFactorReset",
            {
                "username": user.username,
                "user_id": user_id,
                "factor": "totp",
                "reset_by": get_user_id(),
            },
        )
        return self.response(200, result={"enrolled": False})

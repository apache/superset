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
from typing import Any, Callable

from flask import after_this_request, current_app, request, Response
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
    PasswordRecoveryIneligibleError,
    PasswordRecoveryInvalidTokenError,
    PasswordRecoveryThrottledError,
    PasswordRecoveryUserNotFoundError,
)
from superset.commands.security.password_recovery import (
    _send_now,
    AdminRequestPasswordRecoveryCommand,
    RequestPasswordRecoveryCommand,
    ResetPasswordWithTokenCommand,
)
from superset.constants import RouteMethod
from superset.exceptions import SupersetGenericErrorException
from superset.extensions import db, event_logger
from superset.security import password_recovery
from superset.security.guest_token import (
    build_guest_token_audit_payload,
    GuestTokenIdentityError,
    GuestTokenResourceType,
)
from superset.utils.core import get_user_id
from superset.utils.filters import BaseAllTextFilter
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
    APIs for listing roles with usersIds and permissionsIds and possibility to update
    users of roles
    """

    resource_name = "security/roles"
    allow_browser_login = True
    openapi_spec_tag = "Security Roles"
    openapi_spec_component_schemas = (
        RoleResponseSchema,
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


class PasswordRecoveryAdminRequestSchema(Schema):
    user_id = fields.Integer(required=True, validate=validate.Range(min=1))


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


def _is_admin_recovery_request() -> bool:
    """Whether the current request targets the admin recovery endpoint.

    FAB applies a view's ``@limit`` decorators to the whole blueprint, so the
    self-service limit would otherwise cover the admin endpoint too. The
    admin endpoint is exempt: its caller is a signed-in admin, and the
    resend cooldown still stops repeat sends to one address.
    """
    return request.endpoint == "PasswordRecoveryRestApi.admin_request_recovery"


class PasswordRecoveryRestApi(BaseSupersetApi):
    """Password recovery for ``AUTH_DB`` accounts.

    The self-service endpoints are anonymous on purpose (no ``@protect``):
    they are used by people who cannot sign in, and they are rate limited per
    client address through FAB's limiter. The admin endpoint is the opposite:
    it is ``@protect``-ed behind the ``admin_request_password_recovery``
    permission and exempt from that limit, since its caller is a signed-in
    admin. All of them are CSRF-protected like any other Superset API. They
    are deliberately not wrapped in ``event_logger.log_this``, which would
    copy the request body (the token and the new password) into the logs
    table; the commands write curated audit events instead.
    """

    resource_name = "security"
    route_base = "/api/v1/security/password_recovery"
    openapi_spec_tag = "Security"
    # The admin endpoint is called from the browser UI with the session
    # cookie; without this, session logins are rejected on API routes.
    allow_browser_login = True
    openapi_spec_component_schemas = (
        PasswordRecoveryRequestSchema,
        PasswordRecoveryResetSchema,
        PasswordRecoveryAdminRequestSchema,
    )

    request_schema = PasswordRecoveryRequestSchema()
    reset_schema = PasswordRecoveryResetSchema()
    admin_request_schema = PasswordRecoveryAdminRequestSchema()

    @expose("/", methods=("POST",))
    @limit(
        password_recovery.rate_limit,
        methods=["POST"],
        exempt_when=_is_admin_recovery_request,
    )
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
    @limit(
        password_recovery.rate_limit,
        methods=["POST"],
        exempt_when=_is_admin_recovery_request,
    )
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

    @expose("/admin/", methods=("POST",))
    @protect()
    @permission_name("admin_request_password_recovery")
    @safe
    @statsd_metrics
    @requires_json
    def admin_request_recovery(self) -> Response:
        """Send a password reset link to another user.
        ---
        post:
          summary: Send a password reset link to a user
          description: >-
            Emails a single-use password reset link to the given user. Only
            available when password recovery is enabled (``AUTH_DB``
            accounts), and only to callers with the
            ``admin_request_password_recovery`` permission on this API, which
            the Admin role holds. Unlike the self-service endpoints this one
            is not subject to the per-address rate limit, since the caller is
            a signed-in admin; the resend cooldown still stops repeat sends
            to one address. The request is recorded in the security audit log
            with the requesting user.
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/PasswordRecoveryAdminRequestSchema'
          responses:
            200:
              description: Reset link sent
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
            400:
              description: >-
                The request is invalid, with ``message`` mapping field
                names to their error lists (for example a missing or
                invalid ``user_id``), or the user cannot receive a reset
                link (no email address, no local password, or an inactive
                account), with ``message`` as a string
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        oneOf:
                          - type: string
                          - type: object
                            additionalProperties:
                              type: array
                              items:
                                type: string
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              description: Password recovery is disabled, or no such user
            429:
              description: Too many requests
            500:
              description: >-
                The reset link could not be sent (for example, the mail
                server is unreachable, or no base URL is configured)
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
        """
        if not password_recovery.is_enabled():
            return self.response_404()
        try:
            data = self.admin_request_schema.load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        requested_by_user_id = get_user_id()
        if requested_by_user_id is None:
            return self.response_401()

        try:
            AdminRequestPasswordRecoveryCommand(
                data["user_id"],
                requested_by_user_id,
                # Unlike the self-service endpoints, the admin endpoint
                # answers explicit 404s and 400s, so there is nothing to
                # hide by deferring: send inline and report a failure.
                dispatch=_send_now,
            ).run()
        except PasswordRecoveryUserNotFoundError as ex:
            return self.response(404, message=str(ex.message))
        except PasswordRecoveryIneligibleError as ex:
            return self.response_400(message=str(ex.message))
        except PasswordRecoveryThrottledError as ex:
            return self.response(429, message=str(ex.message))
        except PasswordRecoveryFailedError as ex:
            return self.response(500, message=str(ex.message))
        return self.response(
            200,
            message=_("A password reset link has been sent to the user."),
        )

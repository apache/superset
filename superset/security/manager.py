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
# pylint: disable=too-many-lines
"""A set of constants and methods to manage permissions and security"""

import datetime
import functools
import logging
import re
import secrets
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Set as AbstractSet
from contextlib import contextmanager, ExitStack
from math import ceil
from types import SimpleNamespace
from typing import (
    Any,
    cast,
    Literal,
    NamedTuple,
    Optional,
    TYPE_CHECKING,
    Union,
)
from urllib.parse import quote

from flask import (
    abort,
    current_app,
    Flask,
    g,
    has_app_context,
    has_request_context,
    Request,
    request,
    Response,
)
from flask_appbuilder import Model
from flask_appbuilder.api import expose, permission_name, protect, safe
from flask_appbuilder.models.filters import BaseFilter
from flask_appbuilder.security.manager import AUTH_DB, AUTH_OAUTH, AUTH_REMOTE_USER
from flask_appbuilder.security.sqla.apis import GroupApi, RoleApi, UserApi
from flask_appbuilder.security.sqla.apis.permission_view_menu.api import (
    PermissionViewMenuApi,
)
from flask_appbuilder.security.sqla.manager import SecurityManager
from flask_appbuilder.security.sqla.models import (
    assoc_group_role,
    assoc_permissionview_role,
    assoc_user_group,
    assoc_user_role,
    Group,
    Permission,
    PermissionView,
    Role,
    User,
    ViewMenu,
)
from flask_appbuilder.security.views import (
    PermissionModelView,
    PermissionViewModelView,
    ResetMyPasswordView,
    ResetPasswordView,
    ViewMenuModelView,
)
from flask_babel import lazy_gettext as _
from flask_jwt_extended import get_jwt_identity, verify_jwt_in_request
from flask_jwt_extended.exceptions import NoAuthorizationError
from flask_login import AnonymousUserMixin, LoginManager
from jinja2.exceptions import TemplateError
from jwt.api_jwt import _jwt_global_obj
from marshmallow import ValidationError
from sqlalchemy import (
    and_,
    func as sa_func,
    inspect,
    or_,
    select,
    Table as SQLATable,
)
from sqlalchemy.engine.base import Connection
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import aliased, joinedload, object_session
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm.exc import MultipleResultsFound
from sqlalchemy.orm.mapper import Mapper
from sqlalchemy.orm.query import Query as SqlaQuery
from sqlalchemy.sql.elements import ColumnElement
from werkzeug.local import LocalProxy

from superset.charts.query_mode import is_tree_query_mode
from superset.common.chart_data import ChartDataResultType
from superset.constants import (
    EMPTY_FILTER_SQL_EXPRESSION,
    QUERY_EXECUTED_SCRIPT_KEY,
    QUERY_EXECUTED_SCRIPT_SUBMITTED_KEY,
    RouteMethod,
)
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    DatasetInvalidPermissionEvaluationException,
    OAuth2Error,
    OAuth2RedirectError,
    SemanticViewGuestRLSUnsupportedError,
    SupersetGenericErrorException,
    SupersetSecurityException,
)
from superset.security.guest_token import (
    DEFAULT_GUEST_TOKEN_REVOCATION_VERSION,
    enforce_guest_token_identity,
    get_current_guest_token_revocation_version,
    GUEST_TOKEN_REVOCATION_CLAIM,
    GuestToken,
    GuestTokenResources,
    GuestTokenResourceType,
    GuestTokenRlsRule,
    GuestTokenUser,
    GuestUser,
    incr_security_metric,
)
from superset.sql.parse import (
    JinjaSQLResult,
    process_jinja_sql,
    SQLScript,
    Table,
)
from superset.tasks.utils import get_current_user
from superset.utils import json
from superset.utils.core import (
    DatasourceName,
    DatasourceType,
    DTTM_ALIAS,
    get_column_name,
    get_metric_name,
    get_user_id,
    get_username,
    RowLevelSecurityFilterType,
)
from superset.utils.decorators import transaction
from superset.utils.filters import (
    BaseAllTextFilter,
    get_dataset_access_filters,
)
from superset.utils.urls import get_url_host

if TYPE_CHECKING:
    from superset.common.query_context import QueryContext
    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import (
        BaseDatasource,
        RowLevelSecurityFilter,
        SqlaTable,
    )
    from superset.explorables.base import Explorable
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.models.sql_lab import Query, SavedQuery
    from superset.semantic_layers.models import SemanticLayer, SemanticView

logger = logging.getLogger(__name__)


def get_conf() -> Any:
    return current_app.config


# The legacy Flask-AppBuilder server-rendered password reset views. Superset's
# SPA covers every flow they served (administrators reset passwords from the
# Users list edit modal, users change their own from the profile page, and a
# forced password change lands on that profile page), so these are never
# registered and their persisted permissions are never assigned to roles.
LEGACY_PASSWORD_VIEWS: tuple[type[Any], ...] = (
    ResetPasswordView,
    ResetMyPasswordView,
)

# FAB ``UserDBModelView`` actions that redirect to the views above, keyed by
# action name. They are hidden and answer 404, see
# ``SupersetSecurityManager._disable_legacy_password_reset_launchers``.
LEGACY_PASSWORD_LAUNCHERS: frozenset[str] = frozenset(
    {"resetpasswords", "resetmypassword"}
)


def _prepare_user_delete(session: Any, user: Model) -> None:
    """
    Apply the user delete policy before ``user`` is deleted: refuse the delete
    when a guard fails, then release everything that references the user.
    Shared by the Users API and the legacy Flask-AppBuilder user view.
    """
    from superset.daos.user import UserDAO

    UserDAO.check_can_delete(user)
    user.roles = []
    # Rows written before the self-referencing audit columns were guarded
    # can point at themselves, which SQLAlchemy cannot order for DELETE
    # (CircularDependencyError). Clear them so the delete can proceed.
    for column in ("changed_by_fk", "created_by_fk"):
        if getattr(user, column, None) == user.id:
            setattr(user, column, None)
    session.flush()
    UserDAO.prepare_delete(user)


def _legacy_password_reset_disabled(*_: Any) -> None:
    """
    Replacement handler for a FAB user-view password reset action whose target
    view is not registered: answers 404 instead of letting FAB's ``url_for``
    raise ``BuildError``.
    """
    abort(404)


def _get_subject_id(subject: Any) -> int | None:
    from superset.subjects.models import (
        Subject,  # pylint: disable=import-outside-toplevel
    )

    if isinstance(subject, Subject):
        return subject.id
    if isinstance(subject, int):
        return subject
    if isinstance(subject, dict):
        subject_id = subject.get("id")
    else:
        return None
    try:
        return int(subject_id) if subject_id is not None else None
    except (TypeError, ValueError):
        return None


def get_extra_editor_subject_ids(resource: Model) -> list[int]:
    """
    Resolve additional editor subject IDs for a resource.

    The configured resolver may return Subject instances, raw subject IDs, or
    dict-like subject representations containing an ``id`` key.
    """
    if not has_app_context():
        return []

    resolver = current_app.config.get("EXTRA_EDITORS_RESOLVER")
    if not resolver:
        return []

    try:
        resolved_subjects = resolver(resource) or []
    except Exception:  # pylint: disable=broad-except
        # A misbehaving EXTRA_EDITORS_RESOLVER must not turn every read of
        # this resource into a 500; fail closed on the extra-editors list
        # instead of failing the whole request.
        logger.exception(
            "EXTRA_EDITORS_RESOLVER raised while resolving extra editors for %s",
            resource,
        )
        return []

    subject_ids: list[int] = []
    seen: set[int] = set()
    for subject in resolved_subjects:
        subject_id = _get_subject_id(subject)
        if subject_id is not None and subject_id not in seen:
            subject_ids.append(subject_id)
            seen.add(subject_id)
    return subject_ids


def get_extra_editors_by_pk(
    model_cls: type[Model], primary_keys: list[Any]
) -> dict[Any, list[int]]:
    """
    Resolve extra editor subject IDs for a batch of resources, keyed by
    primary key. List responses only have serialized rows, not model
    instances, so this re-queries the page's rows in one batched query.
    """
    if not primary_keys or not (
        has_app_context() and current_app.config.get("EXTRA_EDITORS_RESOLVER")
    ):
        return {}

    # pylint: disable=import-outside-toplevel
    from superset import db
    from superset.models.helpers import SKIP_VISIBILITY_FILTER_CLASSES

    pk_col = inspect(model_cls).primary_key[0]
    resources = (
        db.session.query(model_cls)
        .execution_options(**{SKIP_VISIBILITY_FILTER_CLASSES: {model_cls}})
        .filter(pk_col.in_(primary_keys))
        .all()
    )
    return {
        getattr(resource, pk_col.name): get_extra_editor_subject_ids(resource)
        for resource in resources
    }


def attach_extra_editors(result: dict[str, Any], resource: Model) -> None:
    """
    Attach ``extra_editors`` to a single-object API response, if configured.
    """
    if has_app_context() and current_app.config.get("EXTRA_EDITORS_RESOLVER"):
        result["extra_editors"] = get_extra_editor_subject_ids(resource)


def attach_extra_editors_to_rows(data: dict[str, Any], model_cls: type[Model]) -> None:
    """
    Attach ``extra_editors`` to each row of a list API response, matching
    ``attach_extra_editors``'s single-object behavior.
    """
    ids = data.get("ids", [])
    extra_editors_by_id = get_extra_editors_by_pk(model_cls, ids)
    for row, row_id in zip(data.get("result", []), ids, strict=False):
        if row_id in extra_editors_by_id:
            row["extra_editors"] = extra_editors_by_id[row_id]


_VIEW_ACCESS_ANSWERS = "_view_access_answers"


def remember_view_access(f: Callable[..., Any]) -> Callable[..., Any]:
    """
    Let ``can_access`` reuse its answers for the rest of the request.

    Meant for the read-only requests that look up a dashboard. Their access
    checks ask the same few questions -- ``all_datasource_access``,
    ``all_database_access``, the database, catalog and schema permissions --
    once per member dataset, and each answer is a query against the role
    tables. Requests without it ask every time.
    """

    @functools.wraps(f)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        request.__dict__.setdefault(_VIEW_ACCESS_ANSWERS, {})
        return f(*args, **kwargs)

    return wrapper


# Retired from ``PERMISSION_INSTRUCTIONS_LINK``: see
# ``_render_permission_instructions_link``.
RETIRED_PERMISSION_LINK_PLACEHOLDER = "{datasource_name}"


def _render_permission_instructions_link(
    *,
    datasource_id: str = "",
    table_names: str = "",
) -> Optional[str]:
    """Render the configured ``PERMISSION_INSTRUCTIONS_LINK``.

    The configured URL may contain ``{datasource_id}``,
    ``{table_names}`` and ``{username}`` placeholders, which are substituted with
    URL-encoded values so the link can deep-link into an organization's access
    request system. A URL with no placeholders is returned unchanged, and an
    empty/unset config returns ``None`` (no link). Of those three, any the caller
    does not supply is replaced with an empty string.

    ``{datasource_name}`` was retired: the link is handed to a user who has just
    been denied the dataset, so templating its name discloses a resource they
    are not entitled to see. It is the one placeholder that is *not* blanked —
    it is left un-substituted and logged, so a deployment still templating it
    gets a visibly broken URL rather than a silently truncated one.
    """
    link = get_conf().get("PERMISSION_INSTRUCTIONS_LINK")
    if not link:
        return None

    if RETIRED_PERMISSION_LINK_PLACEHOLDER in link:
        logger.warning(
            "PERMISSION_INSTRUCTIONS_LINK still templates %s, which was retired "
            "to avoid disclosing the name of a dataset the user was denied. The "
            "placeholder is left as-is; remove it from the configured URL.",
            RETIRED_PERMISSION_LINK_PLACEHOLDER,
        )

    username = ""
    user = getattr(g, "user", None)
    if user is not None and not getattr(user, "is_anonymous", False):
        username = getattr(user, "username", "") or ""

    for token, value in (
        ("datasource_id", datasource_id),
        ("table_names", table_names),
        ("username", username),
    ):
        placeholder = "{" + token + "}"
        if placeholder in link:
            link = link.replace(placeholder, quote(str(value), safe=""))
    return link


DATABASE_PERM_REGEX = re.compile(r"^\[.+\]\.\(id\:(?P<id>\d+)\)$")

# Permissions whose view menu names include a catalog: ``[database].[catalog]`` and
# ``[database].[catalog].[schema]``.
CATALOG_SCOPED_PERMISSIONS = frozenset({"catalog_access", "schema_access"})


def _split_perm(view_menu_name: str) -> list[str]:
    """
    Split a catalog or schema permission into the names it is made of.

    The split is at the brackets, not at the dots, because names can contain dots:
    ``[prod].[sales.main]`` gives ``["prod", "sales.main"]``.
    """
    return view_menu_name[1:-1].split("].[")


class DatabaseCatalogSchema(NamedTuple):
    database: str
    catalog: Optional[str]
    schema: str


class _RLSFilterRow(NamedTuple):
    id: int
    group_key: Optional[str]
    clause: str


_RLSCacheKey = tuple[str, int | str]
_RLSCache = dict[_RLSCacheKey, list[SqlaQuery]]


# How many permission view ids one lookup query carries, to stay under the
# bound-parameter limits of the supported metadata databases.
_PVM_LOOKUP_BATCH = 500


def _summarize_permissions(names: list[str], limit: int = 10) -> str:
    """Join permission names for a log line, capping how many are spelled out."""
    shown = ", ".join(names[:limit])
    if len(names) > limit:
        return f"{shown} and {len(names) - limit} more"
    return shown


_USER_AUDIT_ATTRIBUTES = {
    "target_username": "username",
    "target_user_id": "id",
    "email": "email",
    "active": "active",
}


def _stored_user_audit_values(
    connection: Connection | None, user: Any
) -> dict[str, Any]:
    """Read what a user's audit record carries as the save is about to store it.

    The username, email, active flag and role names are read from the
    database in one statement, so they belong together even when another
    session committed a change to the user after ``user`` was loaded. The
    changes pending on ``user`` are then put on top, since the save writes
    those and leaves every other column and role as stored. The pending
    changes come from the attribute history, which loads nothing.

    Pending role changes are matched by role id, and the statement reads the
    roles being added along with the stored ones, so a role another session
    renamed after ``user`` was loaded is recorded under its stored name. A
    role being added that has no stored row yet is recorded under the name it
    has in memory; one whose row is gone by the read is left out.

    A save that commits between this read and the write of ``user`` is not
    seen; the row is not locked for the audit record.

    :param connection: The connection of the session ``user`` is in, if any
    :param user: The user about to be saved
    :returns: The values, or an empty dict when the user has no stored row
    """
    if connection is None:
        return {}
    state = inspect(user)
    model = state.mapper.class_
    role_model = state.mapper.relationships["roles"].mapper.class_
    stored_role = aliased(role_model)
    pending_roles = state.attrs.roles.history
    # The identity is read from the instance state, which loads nothing; a
    # role that was never flushed has none.
    added = {role: inspect(role).identity for role in pending_roles.added}
    added_ids = [identity[0] for identity in added.values() if identity]
    removed_ids = {
        identity[0]
        for identity in (inspect(role).identity for role in pending_roles.deleted)
        if identity
    }
    is_role_read = model.roles.any(role_model.id == stored_role.id)
    if added_ids:
        is_role_read = or_(is_role_read, stored_role.id.in_(added_ids))
    rows = connection.execute(
        select(
            model.username,
            model.email,
            model.active,
            stored_role.id,
            stored_role.name,
        )
        .select_from(model)
        .outerjoin(stored_role, is_role_read)
        .where(model.id == user.id)
    ).all()
    if not rows:
        return {}
    values: dict[str, Any] = {
        "target_username": rows[0][0],
        "email": rows[0][1],
        "active": rows[0][2],
    }
    for key in values:
        attribute = _USER_AUDIT_ATTRIBUTES[key]
        if state.attrs[attribute].history.has_changes():
            values[key] = getattr(user, attribute)
    # The outer join returns one row with no role for a user without roles.
    roles = {row[4] for row in rows if row[3] is not None and row[3] not in removed_ids}
    roles.update(role.name for role, identity in added.items() if not identity)
    values["roles"] = sorted(roles)
    return values


def _capture_user_audit_values(user: Any) -> None:
    """Keep the values a user's audit record carries, as a save stores them.

    The user ``post_add`` / ``post_update`` hooks run after the save has
    committed, when reading the user loads it again and may return what a
    later save stored. The ``pre_*`` hooks call this instead, and the
    ``post_*`` hooks put what it kept on the audit record.

    A user in a session is read by ``_stored_user_audit_values``, so that a
    change another session committed after the user was loaded is not mixed
    with values loaded before it. A user with no stored row is read as is.

    Never raises, and never flushes: it runs ahead of the save, inside the
    save's transaction. The read runs in a savepoint on the session's
    connection (``Session.begin_nested`` would flush), so a read that fails
    is rolled back on its own and the transaction stays usable for the save.
    A failure is logged and leaves the audit record without the values not
    yet read.

    :param user: The user about to be saved
    """
    values: dict[str, Any] = {}
    try:
        session = object_session(user)
        with ExitStack() as stack:
            connection = None
            if session is not None:
                stack.enter_context(session.no_autoflush)
                connection = session.connection()
                stack.enter_context(connection.begin_nested())
            values["target_user_id"] = user.id
            values.update(
                _stored_user_audit_values(connection, user)
                or {
                    "target_username": user.username,
                    "email": user.email,
                    "active": user.active,
                    "roles": sorted(role.name for role in user.roles),
                }
            )
    except Exception:  # pylint: disable=broad-except
        # Nothing raised here may reach the save. ``KeyboardInterrupt`` and
        # ``SystemExit`` (a worker being stopped) are not ``Exception`` and
        # still propagate.
        logger.warning(
            "Could not read user %s for the audit record",
            values.get("target_user_id"),
            exc_info=True,
        )
    user._audit_values = values  # pylint: disable=protected-access


def _user_audit_payload(user: Any, keys: Iterable[str]) -> dict[str, Any]:
    """Build a user audit payload from what ``_capture_user_audit_values`` kept.

    A value that was not kept is read from the user instead, which after the
    commit returns what is stored by then; ``roles`` are not read again and
    are recorded as ``None``.

    :param user: The user a save has just stored
    :param keys: The payload keys the audit action carries
    :returns: The payload for ``_log_audit_event``
    """
    kept = getattr(user, "_audit_values", {})
    return {
        key: kept[key]
        if key in kept
        else getattr(user, _USER_AUDIT_ATTRIBUTES[key])
        if key in _USER_AUDIT_ATTRIBUTES
        else None
        for key in keys
    }


def _log_audit_event(action: str, payload: dict[str, Any]) -> None:
    """Log an audit event via the configured event logger.

    Delegates to the AbstractEventLogger interface so that every
    configured implementation (DBEventLogger, S3EventLogger, etc.)
    receives these security audit events.
    """
    from superset.extensions import (  # pylint: disable=import-outside-toplevel
        event_logger,
    )

    incr_security_metric(action)

    user_id = get_user_id()
    try:
        event_logger.log(
            user_id=user_id,
            action=action,
            dashboard_id=None,
            duration_ms=None,
            slice_id=None,
            referrer=None,
            curated_payload=None,
            curated_form_data=None,
            records=[payload],
        )
    except Exception:  # pylint: disable=broad-except
        logger.warning("Failed to log audit event: %s", action, exc_info=True)


class SupersetRoleApi(RoleApi):
    """
    Overriding the RoleApi to sync Subject rows, handle deletion constraints,
    and add audit logging for role CRUD operations.
    RoleApi delegates to post_headless/put_headless which call these hooks.
    Since datamodel.add/edit commits before hooks fire, we flush the sync
    changes via an explicit commit.
    """

    def post_add(self, item: Model) -> None:
        from superset.daos.role import RoleDAO

        RoleDAO._sync_subject(item)
        self.datamodel.session.commit()  # pylint: disable=consider-using-transaction
        _log_audit_event("RoleCreated", {"role_name": item.name, "role_id": item.id})

    def post_update(self, item: Model) -> None:
        from superset.daos.role import RoleDAO

        RoleDAO._sync_subject(item)
        self.datamodel.session.commit()  # pylint: disable=consider-using-transaction
        _log_audit_event("RoleUpdated", {"role_name": item.name, "role_id": item.id})

    def pre_delete(self, item: Model) -> None:
        from superset.daos.role import RoleDAO

        item.permissions = []
        RoleDAO._delete_subject(item.id)

    def post_delete(self, item: Model) -> None:
        _log_audit_event("RoleDeleted", {"role_name": item.name, "role_id": item.id})

    @expose("/<int:role_id>/permissions", methods=["POST"])
    @protect()
    @safe
    @permission_name("add_role_permissions")
    def add_role_permissions(self, role_id: int) -> Response:
        """add role permissions
        ---
        post:
          parameters:
          - in: path
            schema:
              type: integer
            name: role_id
          requestBody:
            description: Add role permissions schema
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/RolePermissionPostSchema'
          responses:
            200:
              description: Permissions added
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/RolePermissionPostSchema'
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
        record = self._prepare_role_permissions_record(role_id)
        response = super().add_role_permissions(role_id)
        if response.status_code == 200:
            self._record_role_permissions(role_id, record)
        return response

    def _prepare_role_permissions_record(self, role_id: int) -> dict[str, Any] | None:
        """Build the audit record for the permission list a request sends.

        Runs before the parent saves. The parent commits, so anything read
        after it returns may already include a later save; the record is
        built from the ids in this request instead, resolved in the same
        session the parent resolves them in. The parent resolves the ids
        again, so a permission removed between the two reads is counted here
        and is not saved.

        Never raises and never answers for the parent: a body the parent
        will refuse, or a role it will not find, gives ``None`` and the
        parent's own response. Any other failure is logged and the session
        rolled back, so the save starts from a clean transaction.

        :param role_id: The role the request replaces the permissions of
        :returns: The ``RolePermissionsUpdated`` payload, or ``None``
        """
        try:
            item = self.add_role_permission_schema.load(request.get_json(silent=True))
        except ValidationError:
            return None
        try:
            session = self.datamodel.session
            with session.no_autoflush:
                role = self.datamodel.get(role_id)
                if not role:
                    return None
                # The parent skips ids that resolve to nothing and the
                # association stores a repeated id once.
                ids = sorted(set(item["permission_view_menu_ids"]))
                pvms: list[PermissionView] = []
                for start in range(0, len(ids), _PVM_LOOKUP_BATCH):
                    pvms.extend(
                        session.query(PermissionView)
                        .options(
                            joinedload(PermissionView.permission),
                            joinedload(PermissionView.view_menu),
                        )
                        .filter(
                            PermissionView.id.in_(
                                ids[start : start + _PVM_LOOKUP_BATCH]
                            )
                        )
                    )
                sm = self.appbuilder.sm
                return {
                    "role_name": role.name,
                    "role_id": role.id,
                    "permission_count": len(pvms),
                    "admin_only_permissions": (
                        sm._name_admin_only_permissions(role.name, pvms)
                    ),
                }
        except Exception:  # pylint: disable=broad-except
            # Nothing raised here may reach the save: it has not run yet.
            # ``KeyboardInterrupt`` and ``SystemExit`` (a worker being
            # stopped) are not ``Exception`` and still propagate.
            logger.warning(
                "Could not prepare the audit record for role %s",
                role_id,
                exc_info=True,
            )
            try:
                self.datamodel.session.rollback()  # pylint: disable=consider-using-transaction
            except Exception:  # pylint: disable=broad-except
                logger.warning(
                    "Could not reset the session after preparing the audit "
                    "record for role %s",
                    role_id,
                    exc_info=True,
                )
            return None

    def _record_role_permissions(
        self, role_id: int, record: dict[str, Any] | None
    ) -> None:
        """Add a role's replaced permission list to the audit log.

        ``RoleApi.add_role_permissions`` saves the role directly, without the
        ``post_update`` hook the other role writes go through, so this is the
        only record of the change. Permissions that role sync keeps for Admin
        alone are named in the record, and logged, when the role is not Admin.

        Runs after the save has committed, so it never raises: a failure is
        logged and the response for the save is returned as it is. When the
        record could not be prepared, the change is still recorded, with the
        role id alone.

        :param role_id: The role whose permissions were replaced
        :param record: What ``_prepare_role_permissions_record`` returned
        """
        try:
            record = record or {
                "role_name": None,
                "role_id": role_id,
                "permission_count": None,
                "admin_only_permissions": None,
            }
            try:
                _log_audit_event("RolePermissionsUpdated", record)
            finally:
                if admin_only := record["admin_only_permissions"]:
                    logger.warning(
                        "Role %s holds %d permission(s) that role sync keeps "
                        "for %s alone: %s",
                        record["role_name"],
                        len(admin_only),
                        self.appbuilder.sm.auth_role_admin,
                        _summarize_permissions(admin_only),
                    )
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Could not write the audit record for role %s",
                role_id,
                exc_info=True,
            )


class GroupAllTextFilter(BaseAllTextFilter):  # pylint: disable=too-few-public-methods
    """Global search for groups: name, label and description."""

    arg_name = "group_all_text"

    def get_columns(self) -> list[ColumnElement[Any]]:
        return [Group.name, Group.label, Group.description]


class SupersetGroupApi(GroupApi):
    """
    Overriding the GroupApi to sync Subject rows and add audit logging.
    GroupApi delegates to post_add/post_update after successful writes.
    """

    search_filters = {"name": [GroupAllTextFilter]}

    @expose("/", methods=["POST"])
    @protect()
    @safe
    def post(self) -> Response:
        """Create a new group.
        ---
        post:
          responses:
            201:
              description: Group created
            400:
              description: Bad request
            500:
              description: Server error
        """
        return super().post()

    @expose("/<pk>", methods=["PUT"])
    @protect()
    @safe
    def put(self, pk: int) -> Response:  # type: ignore[override]
        """Update a group.
        ---
        put:
          parameters:
            - in: path
              name: pk
              schema:
                type: integer
          responses:
            200:
              description: Group updated
            400:
              description: Bad request
            404:
              description: Not found
            500:
              description: Server error
        """
        return super().put(pk)

    def post_add(self, item: Model) -> None:
        from superset.daos.group import GroupDAO

        GroupDAO._sync_subject(item)
        self.datamodel.session.commit()  # pylint: disable=consider-using-transaction
        _log_audit_event(
            "GroupCreated",
            {"group_name": item.name, "group_id": item.id},
        )

    def post_update(self, item: Model) -> None:
        from superset.daos.group import GroupDAO

        GroupDAO._sync_subject(item)
        self.datamodel.session.commit()  # pylint: disable=consider-using-transaction
        _log_audit_event(
            "GroupUpdated",
            {"group_name": item.name, "group_id": item.id},
        )

    def post_delete(self, item: Model) -> None:
        _log_audit_event("GroupDeleted", {"group_name": item.name, "group_id": item.id})

    def pre_delete(self, item: Model) -> None:
        from superset.daos.group import GroupDAO

        GroupDAO._delete_subject(item.id)


class ExcludeUsersFilter(BaseFilter):  # pylint: disable=too-few-public-methods
    """
    Filter to exclude users from listings based on EXCLUDE_USERS_FROM_LISTS config.

    This filter is designed for use as a base_filter on user listing APIs.
    It uses the same exclusion logic as BaseFilterRelatedUsers for consistency.
    """

    name = _("username")
    arg_name = "username"

    def apply(self, query: SqlaQuery, value: Any) -> SqlaQuery:
        exclude_users = (
            current_app.appbuilder.sm.get_exclude_users_from_lists()
            if current_app.config["EXCLUDE_USERS_FROM_LISTS"] is None
            else current_app.config["EXCLUDE_USERS_FROM_LISTS"]
        )
        if exclude_users:
            return query.filter(User.username.not_in(exclude_users))

        return query


class UserSearchFilter(BaseAllTextFilter):  # pylint: disable=too-few-public-methods
    """
    Global search for users: the columns a user can be recognized by.

    The frontend labels user options with the full name, falling back to the
    username, so a free-text search has to match either one. The full name is
    matched as a whole so that a search such as "Jane Sm" still finds the user
    labelled "Jane Smith". Both name columns are NOT NULL, so it also covers a
    first or last name alone. Email is included because single sign-on
    usernames are frequently opaque identifiers.
    """

    arg_name = "user_all_text"

    def get_columns(self) -> list[ColumnElement[Any]]:
        return [
            User.username,
            User.first_name + " " + User.last_name,
            User.email,
        ]


class SupersetUserApi(UserApi):
    """
    Overriding the UserApi to sync Subject rows, filter excluded users,
    handle deletion constraints, and add audit logging.

    The Subject sync happens in ``pre_add``/``pre_update``, which FAB calls
    *before* the commit that ``self.datamodel.add``/``edit`` issues -- so the
    sync rides that same commit rather than needing one of its own after the
    fact.
    """

    base_filters = [["username", ExcludeUsersFilter, lambda: []]]
    list_columns = UserApi.list_columns + [
        "created_by.first_name",
        "created_by.last_name",
        "changed_by.first_name",
        "changed_by.last_name",
    ]
    show_columns = list_columns
    search_columns = [
        "id",
        "roles",
        "groups",
        "first_name",
        "last_name",
        "username",
        "active",
        "email",
        "last_login",
        "login_count",
        "fail_login_count",
        "created_on",
        "changed_on",
    ]
    search_filters = {"username": [UserSearchFilter]}

    def pre_add(self, item: Model) -> None:
        """Hash the password (FAB's own ``pre_add``), then sync the user's
        ``Subject`` row before FAB's own commit.

        ``UserApi.post`` calls ``pre_add`` *before* ``self.datamodel.add``,
        which is what actually issues the commit -- so flushing the new user
        here (to obtain its id) and syncing its ``Subject`` row alongside it
        means both writes ride the same transaction and commit together,
        instead of the subject sync needing a second, separate commit after
        the fact. The forced-password-change flag is raised the same way: the
        new account starts on a password the administrator chose.
        """
        super().pre_add(item)
        from superset.daos.user import UserDAO

        self.datamodel.session.add(item)
        self.datamodel.session.flush()
        # After the flush, so that the record carries the new user's id.
        _capture_user_audit_values(item)
        UserDAO._sync_subject(item)
        self._require_password_change(item.id)

    def pre_update(self, item: Model, data: dict[str, Any]) -> None:
        """Same reasoning as ``pre_add``: ``UserApi.put`` calls ``pre_update``
        before ``self.datamodel.edit`` commits, so the subject sync lands in
        that same transaction.
        """
        _capture_user_audit_values(item)
        super().pre_update(item, data)
        from superset.daos.user import UserDAO

        UserDAO._sync_subject(item)

        if data.get("password"):
            # An admin-initiated password change via this endpoint (the
            # Users list edit modal) must invalidate the target account's
            # other outstanding sessions, the same as the self-service
            # ``/me/`` path. The password is a temporary one the admin chose,
            # so the target also has to replace it at next login -- unless the
            # admin is editing their own account.
            from superset.security.session_invalidation import (
                invalidate_sessions_for_user,
            )

            invalidate_sessions_for_user(item.id)
            acting_user = getattr(self.appbuilder.sm, "current_user", None)
            if getattr(acting_user, "id", None) != item.id:
                self._require_password_change(item.id)
            else:
                # An admin replacing their own password has chosen it, the
                # same as the self-service ``/me/`` path.
                from superset.security.password_change import (
                    clear_password_must_change,
                )

                clear_password_must_change(item.id)

    @staticmethod
    def _require_password_change(user_id: int) -> None:
        """Flag ``user_id`` to change their password at next login.

        Only when ``ENABLE_FORCE_PASSWORD_CHANGE`` is on, so turning the
        setting on later does not retroactively lock out every account an
        administrator ever set a password for, and only under ``AUTH_DB``:
        with any other auth type the password set here is not the one users
        sign in with. Writes without committing: FAB commits the user change
        right after ``pre_add``/``pre_update``.
        """
        config = current_app.config
        if (
            not config.get("ENABLE_FORCE_PASSWORD_CHANGE")
            or config.get("AUTH_TYPE", AUTH_DB) != AUTH_DB
        ):
            return
        from superset.security.password_change import write_password_must_change

        write_password_must_change(user_id)

    @expose("/", methods=["POST"])
    @protect()
    @safe
    def post(self) -> Response:
        """Create a new user.
        ---
        post:
          responses:
            201:
              description: User created
            400:
              description: Bad request
            500:
              description: Server error
        """
        return super().post()

    @expose("/<pk>", methods=["PUT"])
    @protect()
    @safe
    def put(self, pk: int) -> Response:  # type: ignore[override]
        """Update a user.
        ---
        put:
          parameters:
            - in: path
              name: pk
              schema:
                type: integer
          responses:
            200:
              description: User updated
            400:
              description: Bad request
            404:
              description: Not found
            500:
              description: Server error
        """
        return super().put(pk)

    @expose("/<int:pk>/sessions", methods=["DELETE"])
    @protect()
    @permission_name("put")
    @safe
    def terminate_sessions(self, pk: int) -> Response:
        """Terminate a user's outstanding sessions without disabling their account.
        ---
        delete:
          parameters:
            - in: path
              name: pk
              schema:
                type: integer
          responses:
            200:
              description: Sessions terminated
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        from superset.security.session_invalidation import invalidate_sessions_for_user

        user = self.datamodel.get(pk, self._base_filters)
        if not user:
            return self.response_404()

        invalidate_sessions_for_user(user.id)
        self.datamodel.session.commit()  # pylint: disable=consider-using-transaction
        _log_audit_event(
            "UserSessionsTerminated",
            {"target_username": user.username, "target_user_id": user.id},
        )
        return self.response(200, message="User sessions terminated.")

    def delete_headless(self, pk: int) -> Response:
        from superset.daos.user import UserDeletionBlockedError

        try:
            return super().delete_headless(pk)
        except UserDeletionBlockedError as ex:
            # Release the locks the checks took before answering.
            self.datamodel.session.rollback()  # pylint: disable=consider-using-transaction
            return self.response_422(message=str(ex))

    def pre_delete(self, item: Model) -> None:
        _prepare_user_delete(self.datamodel.session, item)

    def post_add(self, item: Model) -> None:
        _log_audit_event(
            "UserCreated",
            _user_audit_payload(
                item, ("target_username", "target_user_id", "email", "roles")
            ),
        )

    def post_update(self, item: Model) -> None:
        _log_audit_event(
            "UserUpdated",
            _user_audit_payload(
                item,
                ("target_username", "target_user_id", "email", "active", "roles"),
            ),
        )

    def post_delete(self, item: Model) -> None:
        _log_audit_event(
            "UserDeleted",
            {
                "target_username": item.username,
                "target_user_id": item.id,
            },
        )


class _FilterPermissionNameContains(BaseFilter):
    """Filter PermissionView rows by the related Permission.name column."""

    name = "Permission name contains"
    arg_name = "ct"
    column_name = "permission.name"

    def apply(self, query: SqlaQuery, value: Any) -> SqlaQuery:
        return (
            query.join(Permission, PermissionView.permission_id == Permission.id)
            .filter(Permission.name.ilike(f"%{value}%"))
        )  # fmt: skip


class _FilterViewMenuNameContains(BaseFilter):
    """Filter PermissionView rows by the related ViewMenu.name column."""

    name = "View menu name contains"
    arg_name = "ct"
    column_name = "view_menu.name"

    def apply(self, query: SqlaQuery, value: Any) -> SqlaQuery:
        return (
            query.join(ViewMenu, PermissionView.view_menu_id == ViewMenu.id)
            .filter(ViewMenu.name.ilike(f"%{value}%"))
        )  # fmt: skip


class SupersetPermissionViewMenuApi(PermissionViewMenuApi):
    """
    Override PermissionViewMenuApi to allow filtering by relationship columns.

    FAB's default PermissionViewMenuApi does not define search_columns,
    which causes 400 errors when the frontend filters by permission.name
    or view_menu.name. FAB's Filters.__init__ cannot auto-detect filters
    for dotted relationship columns, so we inject them manually after the
    parent initialises the Filters object.
    """

    search_columns = ["id"]

    _custom_pvm_filters: dict[str, list[type[BaseFilter]]] = {
        "permission.name": [_FilterPermissionNameContains],
        "view_menu.name": [_FilterViewMenuNameContains],
    }

    def _init_properties(self) -> None:
        super()._init_properties()
        for col, filter_classes in self._custom_pvm_filters.items():
            self._filters._search_filters.setdefault(col, [])
            for fc in filter_classes:
                self._filters._search_filters[col].append(fc(col, self.datamodel))
            if col not in self._filters.search_columns:
                self._filters.search_columns.append(col)


# Limiting routes on FAB model views
PermissionViewModelView.include_route_methods = {RouteMethod.LIST}
PermissionModelView.include_route_methods = {RouteMethod.LIST}
ViewMenuModelView.include_route_methods = {RouteMethod.LIST}


# Keys on an adhoc column/metric that a guest may legitimately change through a
# supported native filter, and which therefore must not count as payload
# tampering. The time grain of a temporal x-axis is baked into its `BASE_AXIS`
# column by `normalizeTimeColumn` on the frontend (it copies
# `extras.time_grain_sqla` onto the column), so a Time Grain filter alters the
# column payload without changing which data is queried.
GUEST_OVERRIDABLE_VALUE_KEYS = frozenset({"timeGrain"})


def _strip_overridable_keys(value: Any) -> Any:
    """
    Recursively drop guest-overridable keys from a value.

    Adhoc columns/metrics can be nested inside sequences (e.g. an ``orderby``
    entry is a ``(column, bool)`` tuple), so the overridable keys must be
    stripped at every level rather than only from a top-level dict.
    """
    if isinstance(value, dict):
        return {
            key: _strip_overridable_keys(val)
            for key, val in value.items()
            if key not in GUEST_OVERRIDABLE_VALUE_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [_strip_overridable_keys(item) for item in value]
    return value


def freeze_value(value: Any) -> str:
    """
    Used to compare column and metric sets.

    Guest-overridable keys (e.g. the time grain baked into a temporal x-axis
    column) are dropped so that legitimate native-filter changes don't read as
    payload tampering.
    """
    return json.dumps(_strip_overridable_keys(value), sort_keys=True)


# Frontend-only markers that ``normalizeTimeColumn`` adds when it synthesizes a
# chart's x-axis into a ``BASE_AXIS`` column. Like ``timeGrain`` they decorate
# the column without changing which data is queried, so they must not count as
# payload tampering.
BASE_AXIS_SYNTHETIC_KEYS = frozenset({"columnType", "isColumnReference"})


def _denormalize_base_axis_column(value: Any) -> Any:
    """
    Reduce a synthesized ``BASE_AXIS`` x-axis column back to the reference it
    stands for.

    Before a chart is queried, ``normalizeTimeColumn`` (superset-ui-core,
    ``normalizeTimeColumn.ts``) replaces the chart's saved x-axis in the query
    with an adhoc column tagged ``columnType: "BASE_AXIS"``:

    * for a *physical* x-axis it emits a pure column reference
      (``isColumnReference: true`` with ``sqlExpression`` == ``label`` == the
      physical column name), and
    * for an *adhoc* x-axis it copies the saved adhoc column and adds the
      markers (plus the time grain, already dropped by ``freeze_value``).

    Neither form selects data beyond the saved x-axis, yet neither appears
    verbatim in the chart's stored ``params``/``query_context`` (the x-axis is
    stored under its own ``x_axis`` control, and for charts whose saved
    ``query_context`` is NULL there is nothing to compare against at all). So a
    guest merely loading such a chart would otherwise be rejected as a tamperer.

    This collapses the synthesized column to its underlying reference, so it
    compares equal to the stored x-axis: a physical reference becomes its column
    name, and an adhoc reference becomes the underlying adhoc column without the
    synthesized markers. The collapsed value must still match a value stored on
    the chart, so tagging an unrelated column or free-form SQL as ``BASE_AXIS``
    grants no additional access. Non-``BASE_AXIS`` values are returned unchanged.

    This has to reduce the value rather than merely drop keys the way
    ``GUEST_OVERRIDABLE_VALUE_KEYS`` handles ``timeGrain``: a physical x-axis is
    stored as a bare string (e.g. ``"order_date"``) but sent as a dict, so no
    amount of key-stripping makes the two compare equal; the dict must collapse
    back to the string.
    """
    if not isinstance(value, dict) or value.get("columnType") != "BASE_AXIS":
        return value
    if value.get("isColumnReference") and isinstance(value.get("sqlExpression"), str):
        return value["sqlExpression"]
    return {k: v for k, v in value.items() if k not in BASE_AXIS_SYNTHETIC_KEYS}


def _column_member_name(value: Any, *, collapse_base_axis: bool) -> str | None:
    """Return the member name a stored column value admits as a plain request.

    Only a value whose comparison identity is a plain member name counts: a
    string, or, with ``collapse_base_axis`` (as the guest check applies to
    stored query values), a synthesized ``BASE_AXIS`` column reference that
    collapses to one. Other dicts and adhoc expressions name no member.
    """
    if collapse_base_axis:
        value = _denormalize_base_axis_column(value)
    return value if isinstance(value, str) and value else None


def _guest_check_admits(
    chart: "Slice", *, column: str | None = None, metric: str | None = None
) -> bool:
    """Whether the guest chart-data check admits a request for one member.

    Replays ``query_context_modified`` for ``chart`` with a single query that
    names only ``column`` or ``metric``. A rejection or any error while
    checking counts as not admitted.
    """
    # pylint: disable=import-outside-toplevel
    from superset.common.query_object import QueryObject

    probe: Any = SimpleNamespace(
        form_data={"slice_id": chart.id},
        slice_=chart,
        queries=[
            QueryObject(
                columns=[column] if column else [],
                metrics=[metric] if metric else [],
            )
        ],
        result_type=ChartDataResultType.FULL,
        datasource=None,
    )
    try:
        return not query_context_modified(probe)
    except Exception:  # noqa: BLE001 pylint: disable=broad-except
        return False


def _stored_guest_queries(chart: "Slice") -> list[dict[str, Any]] | None:
    """Return the chart's stored queries, or ``None`` if the guest check fails.

    The guest chart-data check refuses requests when the stored query context
    does not parse, or when it, its ``queries`` or any query has a shape the
    check cannot read. A query's ``columns``, ``groupby`` or ``metrics`` that is
    set but not a list is treated the same way, failing closed even where the
    check would iterate it, so such a chart admits no member.
    """
    if not chart.query_context:
        return []
    try:
        stored: Any = json.loads(chart.query_context)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(stored, dict):
        return None
    queries: Any = stored.get("queries") or []
    if not isinstance(queries, list) or not all(
        isinstance(query, dict)
        and all(
            not query.get(key) or isinstance(query.get(key), list)
            for key in ("columns", "groupby", "metrics")
        )
        for query in queries
    ):
        return None
    return queries


def _payload_value_identity(value: Any, *, is_metric: bool) -> str:
    """
    Comparison identity for a column or metric in the guest anti-tamper check.

    Metrics compare by exact frozen value. Columns additionally collapse a
    synthesized ``BASE_AXIS`` x-axis to the column it references, so a guest is
    not rejected for a column the frontend derived from the chart's own x-axis.
    """
    if is_metric:
        return freeze_value(value)
    return freeze_value(_denormalize_base_axis_column(value))


def _datasource_matches(
    datasource: "BaseDatasource | Explorable | None",
    datasource_id: object,
    datasource_type: object,
) -> bool:
    """Match a stored reference without loading provider metadata."""
    return (
        datasource is not None
        and isinstance(datasource_id, int)
        and not isinstance(datasource_id, bool)
        and datasource_id == datasource.id
        and datasource_type == datasource.type
    )


#: Largest value of the 32-bit integer primary keys of dashboards and charts.
_MAX_METADATA_ID = 2**31 - 1


def _metadata_id(value: Any, *, parse_str: bool = False) -> Optional[int]:
    """
    Return ``value`` as a dashboard or chart primary key, or ``None``.

    ``form_data`` is free-form JSON, so an identifier read from it can be of
    any type. Only a positive integer in the primary key's range is one (or,
    with ``parse_str``, a string of ASCII digits naming one); anything else is
    not sent to the database, where it would raise instead of matching nothing.
    ``int()`` also accepts padding, a sign, underscores and other scripts'
    digits, which callers comparing the raw string would read differently, so
    those are not ids either.
    """
    if isinstance(value, str) and parse_str:
        if not (value.isascii() and value.isdigit()):
            return None
        try:
            value = int(value)
        except ValueError:  # longer than int() will parse
            return None
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    return value if 0 < value <= _MAX_METADATA_ID else None


def _form_data_dashboard(form_data: dict[str, Any]) -> Optional["Dashboard"]:
    """
    Load the dashboard ``form_data["dashboardId"]`` names, or return ``None``
    when the value is not a dashboard id (see ``_metadata_id``) or no such
    dashboard exists.
    """
    # pylint: disable=import-outside-toplevel
    from superset import db
    from superset.models.dashboard import Dashboard

    dashboard_id: Optional[int] = _metadata_id(
        form_data.get("dashboardId"), parse_str=True
    )
    if dashboard_id is None:
        return None
    return (
        db.session.query(Dashboard).filter(Dashboard.id == dashboard_id).one_or_none()
    )


def _guest_form_data_dashboard(form_data: dict[str, Any]) -> Optional["Dashboard"]:
    """
    The dashboard ``form_data["dashboardId"]`` names when the guest token
    grants it (``has_guest_access``), else ``None``.
    """
    # pylint: disable=import-outside-toplevel
    from superset import security_manager

    dashboard: Optional["Dashboard"] = _form_data_dashboard(form_data)
    if dashboard is None or not security_manager.has_guest_access(dashboard):
        return None
    return dashboard


def _native_filter_configuration(
    dashboard: Optional["Dashboard"],
) -> Optional[list[Any]]:
    """
    The ``native_filter_configuration`` list saved in ``dashboard``'s metadata,
    or ``None`` when there is no dashboard or its metadata does not parse to
    an object holding a list there (an absent or empty one is an empty list).
    """
    if dashboard is None or not dashboard.json_metadata:
        return None
    try:
        metadata: Any = json.loads(dashboard.json_metadata)
    except (TypeError, ValueError):
        return None
    if not isinstance(metadata, dict):
        return None
    filters: Any = metadata.get("native_filter_configuration") or []
    return filters if isinstance(filters, list) else None


def _native_filter_allowed_targets(
    query_context: "QueryContext", form_data: dict[str, Any]
) -> Optional[tuple[set[str], set[str]]]:
    """
    Return ``(allowed_columns, allowed_metrics)`` a native-filter data request
    may read, or ``None`` when the request cannot be tied to a native filter on
    the requesting dashboard (in which case the caller must fail closed).

    ``allowed_columns`` are the target column(s) of the filter identified by
    ``native_filter_id`` that point at the request's datasource. ``allowed_metrics``
    are the saved-metric name(s) the filter is configured to sort its values by
    (``controlValues.sortMetric``), which a legitimate value lookup sends.
    """
    native_filter_id = form_data.get("native_filter_id")
    if not native_filter_id:
        return None

    dashboard: Optional["Dashboard"] = _form_data_dashboard(form_data)
    filters: Optional[list[Any]] = _native_filter_configuration(dashboard)
    if filters is None:
        return None

    datasource: BaseDatasource | Explorable | None = query_context.datasource

    allowed_columns: set[str] = set()
    allowed_metrics: set[str] = set()
    for fltr in filters:
        if not isinstance(fltr, dict) or fltr.get("id") != native_filter_id:
            continue
        matching_targets: list[dict[str, Any]] = [
            target
            for target in fltr.get("targets") or []
            if _datasource_matches(
                datasource,
                target.get("datasetId"),
                # A missing or null type is a legacy SQL dataset target.
                target.get("datasourceType") or DatasourceType.TABLE,
            )
        ]
        if not matching_targets:
            return None
        for target in matching_targets:
            column: object = target.get("column")
            if isinstance(column, dict) and column.get("name"):
                allowed_columns.add(column["name"])
        # The filter may be configured to sort its values by a saved metric; a
        # legitimate value lookup then sends that metric name.
        sort_metric = (fltr.get("controlValues") or {}).get("sortMetric") or fltr.get(
            "sortMetric"
        )
        if isinstance(sort_metric, str):
            allowed_metrics.add(sort_metric)
        # Filter ids are unique, so the matching filter is the only one.
        break

    return allowed_columns, allowed_metrics


def _native_filter_term_allowed(
    term: Any, allowed_columns: set[str], allowed_metrics: set[str]
) -> bool:
    """
    Whether a value-returning term (metric or order-by expression) is allowed on
    a native-filter request: a plain reference to a target column or the
    configured sort metric, or a simple aggregate over a target column. Free-form
    SQL terms and other saved metrics cannot be validated and are not allowed.
    """
    if isinstance(term, str):
        return term in allowed_columns or term in allowed_metrics
    if isinstance(term, dict) and term.get("expressionType") == "SIMPLE":
        return (term.get("column") or {}).get("column_name") in allowed_columns
    return False


def _native_filter_query_modified(
    query: Any, allowed_columns: set[str], allowed_metrics: set[str]
) -> bool:
    """Whether a single query in a native-filter request reads beyond its targets."""
    # Columns, group-by, and series columns may only reference target column(s);
    # adhoc (free-form SQL) columns cannot be validated, so reject them.
    for key in ("columns", "groupby", "series_columns"):
        for col in getattr(query, key, None) or []:
            if not isinstance(col, str) or col not in allowed_columns:
                return True
    for metric in getattr(query, "metrics", None) or []:
        if not _native_filter_term_allowed(metric, allowed_columns, allowed_metrics):
            return True
    # A series-limit metric ranks the top-N groups in the inner query, so it is
    # a value-returning term and is validated like a metric. ``QueryObject``
    # renames the deprecated ``timeseries_limit_metric`` payload key onto this
    # attribute, so both spellings are covered.
    series_limit_metric = getattr(query, "series_limit_metric", None)
    if series_limit_metric and not _native_filter_term_allowed(
        series_limit_metric, allowed_columns, allowed_metrics
    ):
        return True
    # order-by entries are ``(expression, asc)`` pairs.
    for order in getattr(query, "orderby", None) or []:
        expr = order[0] if isinstance(order, (list, tuple)) and order else order
        if not _native_filter_term_allowed(expr, allowed_columns, allowed_metrics):
            return True
    return False


def _any_row_expanding_result_type(query_context: "QueryContext") -> bool:
    """
    Whether any query in the context asks for a result type that has the
    server return every column on the datasource
    (see ``_ROW_EXPANDING_RESULT_TYPES``).
    """
    return any(
        _effective_result_type(
            getattr(query, "result_type", None),
            getattr(query_context, "result_type", None),
        )
        in _ROW_EXPANDING_RESULT_TYPES
        for query in query_context.queries
    )


def _datasource_metadata_only(query_context: Optional["QueryContext"]) -> bool:
    """
    Whether every query in the context asks only for datasource metadata and
    selects nothing (``QueryObject.is_datasource_metadata_request``: column or
    time grain options, with no columns, metrics, filters, ordering or time
    column of its own). Such a query is answered from the datasource
    definition on every execution path. A context with no queries, or a query
    that does not carry the property, is not metadata-only.
    """
    if query_context is None:
        return False
    queries = getattr(query_context, "queries", None)
    if not isinstance(queries, (list, tuple)) or not queries:
        return False
    return all(
        getattr(query, "is_datasource_metadata_request", False) is True
        for query in queries
    )


def _drill_by_source_chart_id(form_data: dict[str, Any]) -> Any:
    """
    Return the source ``chart_id`` of a Drill By request, or ``None``.

    The Drill By modal sends ``slice_id`` as the sentinel ``0`` and identifies
    the chart being drilled from with ``chart_id``.
    """
    if form_data.get("slice_id") == 0:
        return form_data.get("chart_id") or None
    return None


def _drill_by_row_expanding_result_type(query_context: "QueryContext") -> bool:
    """
    Whether a chartless Drill By request (``slice_id`` sentinel ``0`` plus a
    source ``chart_id``) asks for a result type that expands a query to every
    column on the datasource.

    ``raise_for_access`` grants Drill By only after confirming the requested
    ``groupby`` dimensions are configured as drillable columns on the source
    chart's datasource (see ``has_drill_access``); a guest's entitlement there
    is that specific dimension allowlist, not the whole table. The
    samples/drill_detail preparers ignore ``groupby`` entirely and return
    every column, which would bypass that allowlist - unlike Drill to Detail
    (no ``slice_id``/``chart_id`` at all), which is already meant to expose a
    full dataset already attached to the dashboard.
    """
    if _drill_by_source_chart_id(query_context.form_data or {}) is None:
        return False
    return _any_row_expanding_result_type(query_context)


def _drill_by_query_modified(query_context: "QueryContext") -> bool:
    """
    Whether a chartless Drill By request (``slice_id`` sentinel ``0`` plus a
    source ``chart_id``) queries something the Drill By modal does not build.

    The modal re-runs the source chart's own query with its group-by control
    replaced by the drilled column, so every query it sends is grouped and
    reads only:

    * columns the source chart already has (for example its x-axis, which the
      frontend sends as a ``BASE_AXIS`` column) or drillable dimensions of the
      datasource (``has_drill_by_columns``), and
    * the source chart's own metrics.

    Column and metric values are compared with the source chart's params and
    stored query context the same way chart requests are compared with their
    stored chart (see ``_columns_metrics_modified``). The same allowance applies
    to the other query terms that select, group or rank rows: the temporal
    ``granularity`` of a timeseries query, series-limit metrics and order-by
    terms. ``raise_for_access`` checks that the requested ``groupby`` is
    drillable; this checks the ``queries`` that are actually executed. SQL
    extras are checked separately, against both the source chart and the
    requesting dashboard (see ``_chartless_sql_extras_modified``); adhoc
    filters and annotation layers are not validated here. A request whose
    source chart cannot be loaded or whose stored query context cannot be read
    is rejected.
    """
    # pylint: disable=import-outside-toplevel
    from superset import db
    from superset.models.slice import Slice

    chart_id: Any = _drill_by_source_chart_id(query_context.form_data or {})
    if chart_id is None:
        return False

    source_chart: Optional[Slice] = (
        db.session.query(Slice).filter(Slice.id == chart_id).one_or_none()
    )
    if source_chart is None:
        logger.warning("Guest Drill By request rejected: source chart not found")
        return True

    source_values: Optional[tuple[set[str], set[str]]] = _drill_by_source_values(
        source_chart
    )
    reason: Optional[str] = None
    if source_values is None:
        reason = "stored query_context of the source chart is not readable"
    else:
        for query in query_context.queries:
            if reason := _drill_by_query_rejection(
                query, query_context.datasource, *source_values
            ):
                break
    if reason is None:
        return False
    # Only the source chart's server-side id and a fixed reason are logged, not
    # request values.
    logger.warning(
        "Guest Drill By request rejected for source chart %s: %s",
        source_chart.id,
        reason,
    )
    return True


def _drill_by_source_values(
    source_chart: "Slice",
) -> Optional[tuple[set[str], set[str]]]:
    """
    Return the ``(columns, metrics)`` identities the Drill By source chart
    carries in its params and stored query context, or ``None`` when the
    stored query context cannot be read (see ``_stored_guest_queries``).
    """
    stored_queries: Optional[list[dict[str, Any]]] = _stored_guest_queries(source_chart)
    if stored_queries is None:
        return None

    params: dict[str, Any] = source_chart.params_dict
    columns: set[str] = _stored_param_values(params, _STORED_COLUMN_PARAMS)
    metrics: set[str] = _stored_param_values(params, _STORED_METRIC_PARAMS)
    for stored_query in stored_queries:
        for key in ("columns", "groupby"):
            columns.update(
                _payload_value_identity(value, is_metric=False)
                for value in _ensure_list(stored_query.get(key))
            )
        for key in ("metrics", "series_limit_metric", "timeseries_limit_metric"):
            metrics.update(
                _payload_value_identity(value, is_metric=True)
                for value in _metric_control_values(stored_query.get(key))
            )
    return columns, metrics


def _drill_by_query_rejection(
    query: Any,
    datasource: "BaseDatasource | Explorable",
    allowed_columns: set[str],
    allowed_metrics: set[str],
) -> Optional[str]:
    """
    Why one Drill By query is not one the Drill By modal builds, or ``None``.

    The query must be grouped, use only the source chart's metrics (including
    as series-limit metric), and select, group or sort only by the source
    chart's columns, drillable dimensions of ``datasource``, or the query's own
    metrics and columns.
    """
    metrics: Any = getattr(query, "metrics", None)
    if metrics is None:
        # An ungrouped query: the modal always sends a metric list, which is
        # empty only for a table grouping by dimensions alone.
        return "query is not grouped"
    requested_metrics: list[Any] = list(_ensure_list(metrics))
    for key in ("series_limit_metric", "timeseries_limit_metric"):
        requested_metrics.extend(_metric_control_values(getattr(query, key, None)))
    if any(
        _payload_value_identity(metric, is_metric=True) not in allowed_metrics
        for metric in requested_metrics
    ):
        return "metric is not on the source chart"

    columns: list[Any] = list(_ensure_list(getattr(query, "columns", None)))
    granularity: Any
    if getattr(query, "is_timeseries", False) and (
        granularity := getattr(query, "granularity", None)
    ):
        # A timeseries query selects and groups by its granularity column.
        columns.append(granularity)

    column_names: Optional[list[str]] = _drill_by_member_names(columns, allowed_columns)
    if column_names is None:
        return "column is neither on the source chart nor drillable"

    orderby_terms: Optional[list[Any]] = _orderby_terms(getattr(query, "orderby", None))
    if orderby_terms is None:
        return "order-by is malformed"
    # Sorting by one of the query's own metrics or columns (by value or label)
    # or by a saved metric of the source chart reads nothing new. Only labels
    # of ``metrics`` and ``columns`` resolve as such when the query is built.
    # A ``BASE_AXIS`` column reference was checked by the column it references,
    # so its label is that column's name, not the label the request gives it.
    own_columns: list[Any] = [
        _denormalize_base_axis_column(column) for column in columns
    ]
    label: Optional[str]
    query_labels: set[str] = {
        label
        for is_metric, values in ((True, _ensure_list(metrics)), (False, own_columns))
        for value in values
        if (label := _get_form_data_item_label(value, is_metric=is_metric))
    }
    orderby_names: Optional[list[str]] = _drill_by_member_names(
        [
            term
            for term in orderby_terms
            if not (isinstance(term, str) and term in query_labels)
            and _payload_value_identity(term, is_metric=True) not in allowed_metrics
        ],
        allowed_columns,
    )
    if orderby_names is None:
        return "order-by term is neither on the source chart nor drillable"

    drilled_columns: list[str] = column_names + orderby_names
    if drilled_columns and not datasource.has_drill_by_columns(drilled_columns):
        return "column is neither on the source chart nor drillable"
    return None


def _drill_by_member_names(
    terms: list[Any], allowed_columns: set[str]
) -> Optional[list[str]]:
    """
    Return the column names among ``terms`` that are not on the Drill By
    source chart, so the caller can check they are drillable, or ``None`` when
    a term is neither on the source chart nor a plain column reference.
    """
    names: list[str] = []
    name: Optional[str]
    for term in terms:
        if _payload_value_identity(term, is_metric=False) in allowed_columns:
            continue
        if (name := _column_member_name(term, collapse_base_axis=True)) is None:
            return None
        names.append(name)
    return names


def _orderby_terms(orderby: Any) -> Optional[list[Any]]:
    """
    Return the sort terms of a query's ``orderby``, or ``None`` when it is not
    a list of ``[term, ascending]`` pairs.
    """
    if not orderby:
        return []
    if not isinstance(orderby, (list, tuple)) or not all(
        _is_valid_orderby_entry(entry) for entry in orderby
    ):
        return None
    return [entry[0] for entry in orderby]


def _unresolved_chart_row_expanding_result_type(query_context: "QueryContext") -> bool:
    """
    Whether a request that names a chart (a non-zero ``slice_id``) which did
    not resolve to a stored chart asks for a result type that expands a query
    to every column on the datasource.

    The query context factory looks ``slice_id`` up through the chart filter,
    so for a guest only charts placed on one of the token's dashboards
    resolve. A deck.gl Multiple Layers layer chart that is referenced only by
    its container's ``deck_slices`` does not, so its requests arrive here with
    no stored chart to compare against. The container renders each layer with
    a plain ``results`` query (see ``Multi.tsx``), never ``samples`` or
    ``drill_detail``, so those result types are rejected, as
    ``_result_type_modified`` does for a stored chart that never uses them.

    Drill By (``slice_id`` sentinel ``0``) is covered by
    ``_drill_by_row_expanding_result_type``; Drill to Detail carries no
    ``slice_id``.
    """
    form_data = query_context.form_data or {}
    slice_id = form_data.get("slice_id")
    if slice_id is None or slice_id == 0:
        return False
    return _any_row_expanding_result_type(query_context)


def _native_filter_request_modified(query_context: "QueryContext") -> bool:
    """
    Validate a chartless data request that targets a native filter.

    Only requests identified as native-filter lookups (by the ``NATIVE_FILTER``
    type marker or a ``native_filter_id``) are constrained here; other chartless
    paths (drill-to-detail, drill-by, samples) carry neither and are validated by
    the datasource-access checks in raise_for_access, so they are not treated as
    modified here beyond the result-type guards in
    ``_drill_by_row_expanding_result_type`` and
    ``_unresolved_chart_row_expanding_result_type``, the SQL-extras check in
    ``_chartless_sql_extras_modified``, and, for Drill By, the query check in
    ``_drill_by_query_modified``.

    A native filter may only read the column(s) it targets on the dashboard it
    belongs to. The request is treated as modified (and therefore rejected for
    guest users) when it cannot be tied to a native filter on the requesting
    dashboard, when it asks for a result type that expands the query to raw
    datasource rows (see ``_ROW_EXPANDING_RESULT_TYPES``), or when any
    value-returning term (column, group-by, series column, metric,
    series-limit metric, or order-by) references something other than a
    target column, a simple aggregate over a target column, or the filter's
    configured sort metric. Free-form SQL terms and saved metrics other than
    the configured sort metric are rejected. Structured ``filter`` entries are
    not constrained here: cross-filters legitimately reference other columns
    and they do not return column values. The chart path does constrain a
    structured filter's free-form column expression (``_sql_filters_modified``
    checks it against the stored chart); on chartless paths it is checked
    against the requesting dashboard, as ``extras`` SQL is. ``extras.where``/
    ``extras.having`` are also compared with the filter's configured
    pre-filters (both in ``_chartless_sql_extras_modified``).
    """
    form_data = query_context.form_data or {}
    if not (
        form_data.get("type") == "NATIVE_FILTER" or form_data.get("native_filter_id")
    ):
        return False
    targets = _native_filter_allowed_targets(query_context, form_data)
    # Fail closed when the request cannot be tied to a native filter.
    if targets is None:
        return True
    # Empty allowed sets intentionally deny every value-returning term below.
    allowed_columns, allowed_metrics = targets

    # The samples/drill_detail preparers replace a query's columns with every
    # column on the datasource - bypassing the target-column allowlist below
    # entirely - so reject those result types outright; a native filter never
    # legitimately needs them.
    if _any_row_expanding_result_type(query_context):
        return True

    return any(
        _native_filter_query_modified(query, allowed_columns, allowed_metrics)
        for query in query_context.queries
    )


def _get_form_data_item_label(item: Any, is_metric: bool) -> str | None:
    """
    Return the result-key label Superset uses for a column or metric definition.
    """
    label: Any
    try:
        label = get_metric_name(item) if is_metric else get_column_name(item)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return label if isinstance(label, str) and label else None


def _is_hidden_table_column(column_config: Any, name: str) -> bool:
    """
    Whether Table column_config marks a result column as hidden.
    """
    config = column_config.get(name) if isinstance(column_config, dict) else None
    return isinstance(config, dict) and config.get("visible") is False


def _stored_sort_target_identifiers(item: Any, is_metric: bool) -> set[str]:
    """
    Identifiers that can refer to a stored column/metric in orderby.

    The exact frozen value preserves dict-shaped adhoc references. The label
    matches result keys sent by Table server pagination and labels accepted by
    SQL query building for adhoc columns/metrics.
    """
    identifiers = {freeze_value(item)}
    if label := _get_form_data_item_label(item, is_metric=is_metric):
        identifiers.add(freeze_value(label))
    return identifiers


def _requested_sort_target_identifiers(item: Any) -> set[str]:
    """
    Identifiers a requested orderby term may use.

    String terms are result keys. Dict-shaped terms carry expression bodies, so
    they authorize only by exact stored identity and never by a reused label.
    """
    if isinstance(item, (str, dict)):
        return {freeze_value(item)}
    return set()


def _add_visible_sort_targets(
    allowed: set[str],
    values: Any,
    column_config: Any,
    *,
    is_metric: bool,
) -> None:
    """
    Add visible column/metric orderby identifiers from a stored control value.
    """
    if not isinstance(values, (list, tuple)):
        return
    for value in values:
        label = _get_form_data_item_label(value, is_metric=is_metric)
        if label is not None and _is_hidden_table_column(column_config, label):
            continue
        allowed.update(_stored_sort_target_identifiers(value, is_metric=is_metric))


def _collect_sortable_identifiers(
    stored_chart: "Slice",
    stored_query_context: Optional[dict[str, Any]],
) -> set[str]:
    """
    Identifiers a guest may use for a new sort target.

    These are the visible columns/metrics the stored chart exposes. Exact
    owner-defined orderby replay is handled separately because saved orderby may
    intentionally reference a non-visible helper term, while guest-initiated
    sorting should be limited to visible result columns.
    """
    allowed: set[str] = set()
    params = stored_chart.params_dict
    column_config = params.get("column_config")

    for key in ("columns", "groupby", "all_columns"):
        _add_visible_sort_targets(
            allowed,
            params.get(key),
            column_config,
            is_metric=False,
        )
    # The x-axis is a visible dimension held under its own control; a guest may
    # legitimately sort an embedded chart by it (the request sends it as the
    # synthesized BASE_AXIS column, reduced to its reference below).
    if params.get("x_axis"):
        _add_visible_sort_targets(
            allowed,
            [params["x_axis"]],
            column_config,
            is_metric=False,
        )
    _add_visible_sort_targets(
        allowed,
        params.get("metrics"),
        column_config,
        is_metric=True,
    )
    # Legacy charts store a single metric under the singular ``metric`` key.
    if params.get("metric") is not None:
        _add_visible_sort_targets(
            allowed,
            [params["metric"]],
            column_config,
            is_metric=True,
        )

    if stored_query_context:
        for query in stored_query_context.get("queries") or []:
            for key in ("columns", "groupby", "all_columns"):
                _add_visible_sort_targets(
                    allowed,
                    query.get(key),
                    column_config,
                    is_metric=False,
                )
            _add_visible_sort_targets(
                allowed,
                query.get("metrics"),
                column_config,
                is_metric=True,
            )

    return allowed


def _is_tree_mode_chart(stored_chart: "Slice") -> bool:
    """Read the Tree capability from the stored chart, never the request."""
    return is_tree_query_mode(
        {
            "viz_type": stored_chart.viz_type,
            "query_mode": stored_chart.params_dict.get("query_mode"),
        }
    )


def _collect_stored_orderby_entries(
    stored_chart: "Slice",
    stored_query_context: Optional[dict[str, Any]],
    *,
    is_tree_mode: bool,
) -> set[str]:
    """
    Frozen saved orderby entries a guest may replay exactly.
    """
    allowed: set[str] = {
        freeze_value(entry) for entry in stored_chart.params_dict.get("orderby") or []
    }
    if is_tree_mode:
        allowed.update(
            freeze_value(entry)
            for entry in stored_chart.params_dict.get("tree_orderby") or []
        )
    # The frontend fills a missing ``order_desc`` with its control default
    # (descending) before building the query, for every chart type. It leaves
    # a saved ``null`` as is, and the query builders negate it by truthiness,
    # so ``null``, ``0`` and ``""`` all sort ascending.
    order_desc = bool(stored_chart.params_dict.get("order_desc", True))
    for key in ("series_limit_metric", "timeseries_limit_metric"):
        for metric in _metric_control_values(stored_chart.params_dict.get(key)):
            allowed.add(freeze_value([metric, not order_desc]))
    if stored_query_context:
        for query in stored_query_context.get("queries") or []:
            allowed.update(freeze_value(entry) for entry in query.get("orderby") or [])
    return allowed


def _metric_control_values(value: Any) -> list[Any]:
    """
    Return non-empty values from a metric-valued control.
    """
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return [item for item in value if item is not None and item != ""]
    return [value]


def _add_frozen_metric_control_values(allowed: set[str], value: Any) -> None:
    """
    Add exact metric-control values to an authorization set.
    """
    allowed.update(freeze_value(metric) for metric in _metric_control_values(value))


def _collect_stored_series_limit_metric_identifiers(
    stored_chart: "Slice",
    stored_query_context: Optional[dict[str, Any]],
) -> set[str]:
    """
    Exact metric selectors a guest may use for series limiting.
    """
    allowed: set[str] = set()
    params = stored_chart.params_dict

    _add_frozen_metric_control_values(allowed, params.get("metrics"))
    _add_frozen_metric_control_values(allowed, params.get("metric"))
    for key in ("series_limit_metric", "timeseries_limit_metric"):
        _add_frozen_metric_control_values(allowed, params.get(key))

    if stored_query_context:
        for query in stored_query_context.get("queries") or []:
            _add_frozen_metric_control_values(allowed, query.get("metrics"))
            for key in ("series_limit_metric", "timeseries_limit_metric"):
                _add_frozen_metric_control_values(allowed, query.get(key))

    return allowed


def _series_limit_metric_value_modified(value: Any, allowed: set[str]) -> bool:
    """
    Whether a requested series-limit metric is absent from stored metric controls.
    """
    for metric in _metric_control_values(value):
        if not isinstance(metric, (str, dict)) or not metric:
            return True
        if freeze_value(metric) not in allowed:
            return True
    return False


def _series_limit_metric_modified(
    query_context: "QueryContext",
    form_data: dict[str, Any],
    stored_chart: "Slice",
    stored_query_context: Optional[dict[str, Any]],
) -> bool:
    """
    Whether series-limit metric selectors introduce a metric not stored on chart.

    Series limiting uses the selector to rank top-N groups, so guest requests may
    only reuse stored metric controls. Dict-shaped selectors must match exactly;
    labels are not an authorization key for expression objects.
    """
    allowed: set[str] = _collect_stored_series_limit_metric_identifiers(
        stored_chart,
        stored_query_context,
    )
    for key in ("series_limit_metric", "timeseries_limit_metric"):
        if _series_limit_metric_value_modified(form_data.get(key), allowed):
            return True

    for query in query_context.queries:
        for key in ("series_limit_metric", "timeseries_limit_metric"):
            if _series_limit_metric_value_modified(getattr(query, key, None), allowed):
                return True

    return False


def _is_valid_orderby_entry(entry: Any) -> bool:
    """
    Whether an orderby entry has the expected ``[term, ascending]`` shape.
    """
    return (
        isinstance(entry, (list, tuple))
        and len(entry) == 2
        and isinstance(entry[0], (str, dict))
        and bool(entry[0])
        and isinstance(entry[1], bool)
    )


def _orderby_modified(
    query_context: "QueryContext",
    stored_chart: "Slice",
    stored_query_context: Optional[dict[str, Any]],
    *,
    is_tree_mode: bool,
) -> bool:
    """
    Whether any order-by clause sorts by a term the stored chart does not already
    reference.

    A guest reordering an embedded chart by one of its existing columns or
    metrics is legitimate and must not read as tampering; introducing a new
    expression is not, and is rejected.
    """
    visible_targets = _collect_sortable_identifiers(stored_chart, stored_query_context)
    stored_orderby_entries = _collect_stored_orderby_entries(
        stored_chart, stored_query_context, is_tree_mode=is_tree_mode
    )
    form_data = query_context.form_data or {}
    # Both ``form_data`` and each ``QueryObject`` can carry an order-by, and in
    # the common frontend path they carry the same one. Either source could
    # smuggle an unauthorized term, so validate the union of both rather than
    # trusting one over the other; the duplication is harmless.
    form_orderby = form_data.get("orderby")
    if form_orderby is not None and not isinstance(form_orderby, list):
        return True
    requested: list[Any] = list(form_orderby or [])
    for query in query_context.queries:
        query_orderby = getattr(query, "orderby", None)
        if query_orderby is not None and not isinstance(query_orderby, list):
            return True
        requested.extend(query_orderby or [])

    for entry in requested:
        # Order-by entries must be ``(column_or_metric, ascending)`` pairs. A
        # malformed shape (e.g. a bare string or nested list) is not a valid
        # sort the chart could have produced, so treat it as tampering rather
        # than letting it crash query building when it is later unpacked.
        if not _is_valid_orderby_entry(entry):
            return True
        if freeze_value(entry) in stored_orderby_entries:
            continue
        # Reduce a synthesized BASE_AXIS x-axis sort target back to the reference
        # it stands for, so sorting by the chart's own temporal dimension is not
        # read as a new expression. The reduced target must still be a visible
        # sort target, so this grants nothing beyond the chart's own columns.
        target = _denormalize_base_axis_column(entry[0])
        if not _requested_sort_target_identifiers(target) & visible_targets:
            return True
    return False


# The frontend emits ``{expressionType: "SQL", sqlExpression: <predicate>}``
# when a native Select filter has "Filter value is required" enabled and no
# value has been selected yet (superset-frontend/src/filters/utils.ts).  After
# ``_sanitize_clause`` wraps it in parentheses the resulting ``extras.where``
# clause is ``(1 = 0)``.  This is safe — it returns zero rows — and must be
# allowed so that embedded charts are not rejected before the user picks a
# filter value.  It aliases the shared constant every producer of the
# predicate reads, so the allow-list cannot drift away from what they emit.
_EMPTY_FILTER_SENTINEL = EMPTY_FILTER_SQL_EXPRESSION


def _split_extras_clauses(composed: str) -> list[str]:
    """
    Extract raw SQL expressions from a composed ``extras.where`` /
    ``extras.having`` string.

    ``_sanitize_clause`` (``form_data_query_context.py:92``) /
    ``processFilters.ts`` (``superset-ui-core/src/query/processFilters.ts``)
    wraps each expression in one layer of parentheses and joins them with
    ``' AND '``, producing strings like ``(expr1) AND (expr2)``.  This
    reverses that: split on the ``)\\s+AND\\s+(`` boundary (case-insensitive,
    tolerating whitespace variations), strip the outer parens, and return the
    raw expressions.
    """
    if not composed:
        return []
    # Unbalanced parens can't be a valid composed clause — fail closed so
    # the malformed string lands in the allowed-set check as-is (→ 403)
    # instead of splitting into fragments that might individually pass.
    if composed.count("(") != composed.count(")"):
        return [composed]
    raw = re.split(r"\)\s+AND\s+\(", composed, flags=re.IGNORECASE)
    # Strip exactly one outer paren added by _sanitize_clause.
    if raw[0].startswith("("):
        raw[0] = raw[0][1:]
    if raw[-1].endswith(")"):
        raw[-1] = raw[-1][:-1]
    # _sanitize_clause appends ``\n`` inside the parens when the expression
    # contains ``--`` (to terminate a trailing line comment).  Strip it so
    # the result matches the stored raw expression.
    return [expr.rstrip("\n") for expr in raw]


_CLAUSE_JOIN = re.compile(r"\s+AND\s+", flags=re.IGNORECASE)


def _composed_of_allowed_clauses(composed: str, allowed: set[str]) -> bool:
    """
    Whether ``composed`` is exactly a sequence of ``allowed`` expressions, each
    wrapped in one pair of parentheses and joined with ``AND``, which is how
    ``_sanitize_clause`` / ``processFilters.ts`` compose ``extras.where`` and
    ``extras.having``.

    Unlike ``_split_extras_clauses`` this reads the string from the allowed
    expressions rather than from its ``) AND (`` boundaries, so a saved
    expression that itself contains ``) AND (`` is matched whole.
    """
    pending: list[int] = [0]
    seen: set[int] = {0}
    while pending:
        position = pending.pop()
        for expression in allowed:
            # ``_sanitize_clause`` ends an expression containing ``--`` with a
            # newline inside the parentheses.
            for wrapped in (f"({expression})", f"({expression}\n)"):
                if not composed.startswith(wrapped, position):
                    continue
                end = position + len(wrapped)
                if end == len(composed):
                    return True
                if (join := _CLAUSE_JOIN.match(composed, end)) and (
                    join.end() not in seen
                ):
                    seen.add(join.end())
                    pending.append(join.end())
    return False


def _add_allowed_sql_from_query_context(
    extras_allowed: set[str],
    col_allowed: set[str],
    stored_query_context: dict[str, Any],
) -> None:
    """Add allowed SQL expressions from a stored query context."""
    for query in stored_query_context.get("queries") or []:
        for param in ("where", "having"):
            composed = (query.get("extras") or {}).get(param, "")
            for expr in _split_extras_clauses(composed):
                extras_allowed.add(expr)
            # Keep the full composed value as a fallback in case a stored
            # expression contains a literal ") AND (" that the split would
            # incorrectly break apart.
            if composed:
                extras_allowed.add(composed)
        for key in ("columns", "groupby"):
            for col in query.get(key) or []:
                if isinstance(col, dict) and col.get("sqlExpression"):
                    col_allowed.add(col["sqlExpression"])


def _collect_allowed_sql(
    stored_chart: "Slice",
    stored_query_context: Optional[dict[str, Any]],
) -> tuple[set[str], set[str]]:
    """
    Collect the SQL expressions a guest user is allowed to send.

    Returns ``(extras_allowed, col_allowed)``:

    * ``extras_allowed`` — for validating ``extras.where``/``extras.having``:
      adhoc-filter SQL and the legacy ``where`` param (of both queries of a
      two-query chart), stored query-context extras, and the ``1 = 0``
      empty-filter sentinel.
    * ``col_allowed`` — for validating structured-filter ``col.sqlExpression``:
      everything in ``extras_allowed`` plus column SQL expressions from the
      chart's dimensions (which cross-filters legitimately reference).
    """
    extras_allowed: set[str] = {_EMPTY_FILTER_SENTINEL}
    params = stored_chart.params_dict

    # A chart with a second query (Mixed Timeseries) saves that query's
    # filters under ``_b``-suffixed controls, and its ``buildQuery`` sends
    # them as that query's extras.
    for suffix in ("", "_b"):
        adhoc_filters: Any = params.get(f"adhoc_filters{suffix}") or []
        for flt in adhoc_filters if isinstance(adhoc_filters, list) else []:
            if (
                isinstance(flt, dict)
                and flt.get("expressionType") == "SQL"
                and flt.get("sqlExpression")
            ):
                extras_allowed.add(flt["sqlExpression"])

        if params.get(f"where{suffix}"):
            extras_allowed.add(params[f"where{suffix}"])

    # Column expressions go only into col_allowed — they must not be
    # injectable as WHERE/HAVING predicates.
    col_allowed: set[str] = set(extras_allowed)
    _add_column_sql_expressions(col_allowed, params)

    if stored_query_context:
        _add_allowed_sql_from_query_context(
            extras_allowed, col_allowed, stored_query_context
        )

    return extras_allowed, col_allowed


def _add_column_sql_expressions(target: set[str], params: dict[str, Any]) -> None:
    """Add ``sqlExpression`` values from column params to *target*.

    Handles both list-valued controls (``columns``, ``groupby``) and
    scalar-valued ones (``x_axis``, ``entity``, etc.).
    """
    for key in _STORED_COLUMN_PARAMS:
        value = params.get(key)
        if value is None:
            continue
        items = value if isinstance(value, (list, tuple)) else [value]
        for col in items:
            if isinstance(col, dict) and col.get("sqlExpression"):
                target.add(col["sqlExpression"])


def _query_has_novel_extras(query: Any, allowed: set[str]) -> bool:
    """Whether a query has novel ``extras.where``/``extras.having`` SQL.

    The full composed value is checked first; if it is in ``allowed`` (which
    includes full composed values from the stored query context as a fallback)
    the split is skipped.  If a stored expression contains a literal
    ``) AND (`` the split breaks it into fragments that fail individually, so
    the composed value is then read as a sequence of whole allowed expressions
    instead (``_composed_of_allowed_clauses``).

    ``QueryObject.extras`` is a dict whose ``where``/``having`` are strings
    (``ChartDataExtrasSchema``). A non-empty value of any other type is never
    saved SQL and cannot be compared with the allowed expressions, so it
    counts as novel.
    """
    extras = getattr(query, "extras", None) or {}
    if not isinstance(extras, dict):
        return True
    for param in ("where", "having"):
        composed = extras.get(param, "")
        if not composed:
            continue
        if not isinstance(composed, str):
            return True
        if composed in allowed:
            continue
        if any(expr not in allowed for expr in _split_extras_clauses(composed)):
            if not _composed_of_allowed_clauses(composed, allowed):
                return True
    return False


def _query_has_novel_filter_col(query: Any, allowed: set[str]) -> bool:
    """Whether a query has a structured filter ``col`` not in the allowed set.

    Unlike ``_query_has_novel_extras`` this only checks the ``filter[].col``
    vector — the cross-filter path — and intentionally ignores
    ``extras.where``/``extras.having``.  Used for the scoped re-check after
    expanding ``allowed`` with sibling dashboard chart expressions: those
    borrowed expressions must only legitimize filter columns, not become
    injectable as arbitrary WHERE/HAVING predicates.
    """
    for flt in getattr(query, "filter", None) or []:
        if isinstance(flt, dict):
            col = flt.get("col")
            if isinstance(col, dict) and col.get("sqlExpression"):
                if col["sqlExpression"] not in allowed:
                    return True
    return False


def _add_dashboard_column_expressions(
    allowed: set[str], dashboard_id: Any, target_chart_id: int
) -> None:
    """
    Add ``sqlExpression`` values from adhoc columns on every chart of the
    given dashboard (except the target chart, which is already covered).

    This allows cross-filter structured filters whose ``col`` carries the
    source chart's custom SQL dimension to pass validation.  Called lazily
    (only when an unrecognized adhoc SQL col is found) to avoid a DB query
    on the common path.

    The dashboard is authorized via ``has_guest_access`` and the target chart
    must belong to the dashboard; otherwise no expressions are added.
    """
    # pylint: disable=import-outside-toplevel
    from superset import db, security_manager
    from superset.models.dashboard import Dashboard

    try:
        dashboard_id = int(dashboard_id)
    except (TypeError, ValueError):
        return
    dashboard = (
        db.session.query(Dashboard).filter(Dashboard.id == dashboard_id).one_or_none()
    )
    if dashboard is None:
        return

    if not security_manager.has_guest_access(dashboard):
        return

    slice_ids = {s.id for s in dashboard.slices}
    if target_chart_id not in slice_ids:
        return

    for slc in dashboard.slices:
        if slc.id == target_chart_id:
            continue
        _add_column_sql_expressions(allowed, slc.params_dict)


def _chart_allowed_extras(chart: "Slice") -> set[str]:
    """
    The ``extras.where``/``extras.having`` expressions ``chart`` was saved with
    (see ``_collect_allowed_sql``), or an empty set when its params or stored
    query context cannot be read.
    """
    try:
        stored_query_context: Any = (
            json.loads(cast(str, chart.query_context)) if chart.query_context else None
        )
        if not isinstance(chart.params_dict, dict):
            return set()
    except (ValueError, TypeError):  # json.JSONDecodeError is a ValueError
        return set()
    if stored_query_context is not None and not isinstance(stored_query_context, dict):
        return set()
    try:
        return _collect_allowed_sql(chart, stored_query_context)[0]
    except (AttributeError, TypeError):
        # A stored query context whose ``queries`` have an unexpected shape.
        return set()


def _native_filter_allowed_extras(form_data: dict[str, Any]) -> set[str]:
    """
    The SQL pre-filter expressions configured on the native filter a request
    names (``adhoc_filters`` of the filter in the ``native_filter_configuration``
    of the requesting dashboard), or an empty set when the guest token does not
    grant that dashboard or its metadata has an unexpected shape.
    """
    allowed: set[str] = set()
    native_filter_id = form_data.get("native_filter_id")
    if not native_filter_id:
        return allowed
    filters: Optional[list[Any]] = _native_filter_configuration(
        _guest_form_data_dashboard(form_data)
    )
    for fltr in filters or []:
        if not isinstance(fltr, dict) or fltr.get("id") != native_filter_id:
            continue
        adhoc_filters: Any = fltr.get("adhoc_filters") or []
        for adhoc_filter in adhoc_filters if isinstance(adhoc_filters, list) else []:
            if (
                isinstance(adhoc_filter, dict)
                and adhoc_filter.get("expressionType") == "SQL"
                and isinstance(adhoc_filter.get("sqlExpression"), str)
                and adhoc_filter["sqlExpression"]
            ):
                allowed.add(adhoc_filter["sqlExpression"])
        # Filter ids are unique, so the matching filter is the only one.
        break
    return allowed


def _dashboard_charts_allowed_extras(
    query_context: "QueryContext", dashboard: "Dashboard"
) -> set[str]:
    """
    The ``extras.where``/``extras.having`` expressions saved on the charts of
    ``dashboard`` that use the request's datasource.
    """
    allowed: set[str] = set()
    for slc in dashboard.slices:
        if _datasource_matches(
            query_context.datasource, slc.datasource_id, slc.datasource_type
        ):
            allowed.update(_chart_allowed_extras(slc))
    return allowed


def _load_chart(chart_id: Any) -> Optional["Slice"]:
    """Load the chart ``chart_id`` names, if it is a chart id (``_metadata_id``)."""
    # pylint: disable=import-outside-toplevel
    from superset import db
    from superset.models.slice import Slice

    if (chart_id := _metadata_id(chart_id)) is None:
        return None
    return db.session.query(Slice).filter(Slice.id == chart_id).one_or_none()


def _drill_by_allowed_extras(
    query_context: "QueryContext", dashboard: "Dashboard", chart_id: Any
) -> set[str]:
    """
    What the Drill By source chart was saved with, when that chart is on
    ``dashboard`` and uses the request's datasource (the conditions
    ``has_drill_access`` grants Drill By on).
    """
    chart: Optional["Slice"] = _load_chart(chart_id)
    if (
        chart is None
        or chart.id not in {slc.id for slc in dashboard.slices}
        or not _datasource_matches(
            query_context.datasource, chart.datasource_id, chart.datasource_type
        )
    ):
        return set()
    return _chart_allowed_extras(chart)


def _layer_chart_allowed_extras(
    query_context: "QueryContext", dashboard: "Dashboard", form_data: dict[str, Any]
) -> set[str]:
    """
    What a deck.gl layer chart and its container were saved with.

    A layer chart is not on the dashboard itself; it is reached through the
    ``parent_slice_id`` container, which merges its own filters into each
    layer's request (see ``Multi.tsx``). Both charts count only when the
    container is on ``dashboard`` and lists the layer chart in its
    ``deck_slices``, and the layer chart uses the request's datasource (the
    conditions ``has_datasource_access`` grants a layer request on).
    """
    # pylint: disable=import-outside-toplevel
    from superset import security_manager

    container: Optional["Slice"] = _load_chart(form_data.get("parent_slice_id"))
    if container is None or container.id not in {slc.id for slc in dashboard.slices}:
        return set()
    layer: Optional["Slice"] = _load_chart(form_data.get("slice_id"))
    if layer is None or not _datasource_matches(
        query_context.datasource, layer.datasource_id, layer.datasource_type
    ):
        return set()
    try:
        if not security_manager._validate_child_in_parent_multilayer(
            child_slice_id=layer.id, parent_slice=container
        ):
            return set()
    except AttributeError:
        # Container params that are valid JSON but not an object.
        return set()
    return _chart_allowed_extras(layer) | _chart_allowed_extras(container)


_ChartlessFlow = Literal[
    "native filter", "Drill By", "unresolved chart", "Drill to Detail", "unrecognized"
]


def _chartless_flow(form_data: dict[str, Any]) -> _ChartlessFlow:
    """
    The kind of request a chart-data request with no resolved chart is, as
    ``query_context_modified`` and ``raise_for_access`` tell them apart:

    * ``native filter``: ``NATIVE_FILTER`` type marker or ``native_filter_id``;
    * ``Drill By``: ``slice_id`` sentinel ``0`` plus a source ``chart_id``;
    * ``unresolved chart``: a ``slice_id`` that did not resolve to a chart on
      the dashboard, which is how a deck.gl layer chart reached through its
      container arrives (and a ``slice_id`` naming no chart at all);
    * ``Drill to Detail``: no ``slice_id``/``chart_id``;
    * ``unrecognized``: anything else.
    """
    if form_data.get("type") == "NATIVE_FILTER" or form_data.get("native_filter_id"):
        return "native filter"
    slice_id = form_data.get("slice_id")
    if slice_id == 0:
        return "Drill By" if form_data.get("chart_id") else "unrecognized"
    if slice_id:
        return "unresolved chart"
    if slice_id is None and form_data.get("chart_id") is None:
        return "Drill to Detail"
    return "unrecognized"


def _chartless_allowed_extras(
    query_context: "QueryContext", flow: _ChartlessFlow
) -> set[str]:
    """
    The ``extras.where``/``extras.having`` expressions a request with no
    resolved chart may carry, by the kind of request (see ``_chartless_flow``):

    * native filter: the SQL pre-filters configured on that filter;
    * Drill By: what the source chart was saved with;
    * unresolved chart: what a deck.gl layer chart and its ``parent_slice_id``
      container were saved with;
    * Drill to Detail: what the charts of the requesting dashboard that use
      the request's datasource were saved with, since the request does not say
      which chart it was opened from.

    Every kind reads saved configuration only through the dashboard the
    request names in ``dashboardId``, and only when the guest token grants
    that dashboard; a chart the request names counts only when it is tied to
    that dashboard and to the request's datasource. Otherwise nothing is
    allowed.
    """
    form_data = query_context.form_data or {}
    if flow == "native filter":
        return _native_filter_allowed_extras(form_data)
    if flow == "unrecognized":
        return set()
    dashboard: Optional["Dashboard"] = _guest_form_data_dashboard(form_data)
    if dashboard is None:
        return set()
    if flow == "Drill By":
        return _drill_by_allowed_extras(
            query_context, dashboard, _drill_by_source_chart_id(form_data)
        )
    if flow == "unresolved chart":
        return _layer_chart_allowed_extras(query_context, dashboard, form_data)
    if flow == "Drill to Detail":
        return _dashboard_charts_allowed_extras(query_context, dashboard)
    return set()


def _chartless_flow_extras_modified(query_context: "QueryContext") -> bool:
    """
    Whether a request with no resolved chart carries ``extras.where`` /
    ``extras.having`` SQL that the saved configuration of its own flow does
    not account for. One of the two checks ``_chartless_sql_extras_modified``
    applies.

    With a stored chart, ``_sql_filters_modified`` compares these extras with
    what the chart was saved with. Without one, they are compared with the
    saved configuration the request derives from instead (see
    ``_chartless_allowed_extras``): the frontend builds every such request
    from a saved native filter or a saved chart, so a legitimate request only
    repeats expressions found there. That includes Drill By on a custom SQL
    dimension: the embedded modal sends the clicked value as a filter on that
    column (``filter[].col``), not as SQL in ``extras``. The ``(1 = 0)``
    empty-filter sentinel is always allowed. The saved configuration is only
    loaded when a query carries extras other than the sentinel.
    """
    allowed: set[str] = {_EMPTY_FILTER_SENTINEL}
    if not any(_query_has_novel_extras(q, allowed) for q in query_context.queries):
        return False

    flow: _ChartlessFlow = _chartless_flow(query_context.form_data or {})
    allowed.update(_chartless_allowed_extras(query_context, flow))
    if any(_query_has_novel_extras(q, allowed) for q in query_context.queries):
        # The datasource's server-side id and a fixed reason only; request
        # values are not logged.
        logger.warning(
            "Guest chart payload rejected for datasource %s (%s request): SQL "
            "extras not on the saved native filter or chart(s) the request "
            "derives from",
            getattr(query_context.datasource, "id", None),
            flow,
        )
        return True
    return False


def _sql_filters_modified(
    query_context: "QueryContext",
    form_data: dict[str, Any],
    stored_chart: "Slice",
    stored_query_context: Optional[dict[str, Any]],
) -> bool:
    """
    Whether the request injects custom SQL not present on the stored chart.

    Covers three vectors:

    1. ``extras.where`` / ``extras.having`` — raw SQL strings.
    2. Adhoc filters with ``expressionType == "SQL"`` in ``form_data``.
    3. Structured ``{col, op, val}`` filters whose ``col`` carries a
       ``sqlExpression`` (reaches ``adhoc_column_to_sqla``).

    The ``(1 = 0)`` empty-filter sentinel injected by required-but-empty
    native Select filters is always allowed.  For vector 3, SQL expressions
    from all charts on the requesting dashboard are allowed so that
    cross-filters referencing a sibling chart's custom SQL dimension pass.

    Cache-replay requests (``/data/<cache_key>``) are skipped: the original
    request already passed the full check, and ``_sanitize_filters`` may have
    rewritten ``extras`` in place before caching (comment normalization,
    Jinja rendering), making byte-equality comparison unreliable.
    """
    if getattr(query_context, "_from_cache_replay", False) is True:
        return False

    extras_allowed, col_allowed = _collect_allowed_sql(
        stored_chart, stored_query_context
    )

    # Vector 1: extras.where / extras.having
    if any(_query_has_novel_extras(q, extras_allowed) for q in query_context.queries):
        return True

    # Vector 3: structured filter col with adhoc SQL.
    # Sibling chart column expressions (cross-filter) are allowed; the
    # dashboard lookup is deferred so the common case pays no DB cost.
    if any(_query_has_novel_filter_col(q, col_allowed) for q in query_context.queries):
        if dashboard_id := (form_data or {}).get("dashboardId"):
            _add_dashboard_column_expressions(
                col_allowed, dashboard_id, stored_chart.id
            )
        if any(
            _query_has_novel_filter_col(q, col_allowed) for q in query_context.queries
        ):
            return True

    # Vector 2: SQL adhoc filters in form_data
    stored_sql_filters: set[str] = {
        freeze_value(flt)
        for flt in stored_chart.params_dict.get("adhoc_filters") or []
        if isinstance(flt, dict) and flt.get("expressionType") == "SQL"
    }

    for flt in form_data.get("adhoc_filters") or []:
        if not isinstance(flt, dict):
            continue
        if flt.get("expressionType") == "SQL":
            if freeze_value(flt) not in stored_sql_filters:
                return True

    return False


#: Result types answered from datasource metadata (column and time-grain
#: options). They select no rows, so a row-restricting clause has no
#: legitimate purpose on such a request.
_DATASOURCE_METADATA_RESULT_TYPES = {
    result_type.value for result_type in ChartDataResultType.datasource_metadata()
}


def _query_carries_extras_sql(query: Any) -> bool:
    """Whether a query sends a non-empty ``extras.where``/``extras.having``."""
    extras = getattr(query, "extras", None) or {}
    return bool(extras.get("where") or extras.get("having"))


def _coerce_dashboard_id(raw_dashboard_id: Any) -> Optional[int]:
    """
    The ``dashboardId`` a request sends, as an id, or ``None``.

    Read the same way as ``_form_data_dashboard`` (``_metadata_id`` with
    ``parse_str``), so both chartless SQL checks resolve a request to the same
    dashboard, or to none.
    """
    return _metadata_id(raw_dashboard_id, parse_str=True)


def _parsed_chart_query_context(chart: "Slice") -> Optional[dict[str, Any]]:
    """The chart's stored query context, or ``None`` when it cannot be read."""
    if not chart.query_context:
        return None
    try:
        stored: Any = json.loads(chart.query_context)
    except (json.JSONDecodeError, TypeError):
        return None
    return stored if isinstance(stored, dict) else None


def _dashboard_layer_charts(dashboard: "Dashboard") -> list["Slice"]:
    """
    The deck.gl layer charts the dashboard renders through a Multiple Layers
    container.

    A layer chart is referenced only by its container's ``deck_slices`` and is
    not placed on the dashboard itself, so it is absent from
    ``dashboard.slices`` even though the dashboard renders its query (the same
    relationship ``_validate_child_in_parent_multilayer`` authorizes).
    """
    # pylint: disable=import-outside-toplevel
    from superset import db
    from superset.models.slice import Slice

    layer_ids: set[int] = set()
    for chart in dashboard.slices:
        try:
            params = chart.params_dict
        except (ValueError, TypeError):
            continue
        if not isinstance(params, dict) or params.get("viz_type") != "deck_multi":
            continue
        deck_slices = params.get("deck_slices")
        if not isinstance(deck_slices, (list, tuple)):
            continue
        for layer_id in deck_slices:
            if _metadata_id(layer_id) is not None:
                layer_ids.add(layer_id)
    layer_ids -= {chart.id for chart in dashboard.slices}
    if not layer_ids:
        return []
    return db.session.query(Slice).filter(Slice.id.in_(layer_ids)).all()


def _add_dashboard_filter_sql(allowed: set[str], dashboard: "Dashboard") -> None:
    """
    Add the Custom SQL saved on the dashboard's native filters ("Pre-filter
    available values"), which a value request sends as ``extras.where``.

    Only ``native_filter_configuration`` is read. A display control
    (``chart_customization_config``) never sends its ``adhoc_filters`` - the
    filter bar forces them to ``undefined`` for a customization - so reading
    them would widen the allowed set without admitting any request.
    """
    # pylint: disable=import-outside-toplevel
    from superset.dashboards.dataset_references import parse_dashboard_metadata

    entries = parse_dashboard_metadata(dashboard.json_metadata).get(
        "native_filter_configuration"
    )
    if not isinstance(entries, (list, tuple)):
        return
    for item in entries:
        if not isinstance(item, dict):
            continue
        adhoc_filters = item.get("adhoc_filters")
        if not isinstance(adhoc_filters, (list, tuple)):
            continue
        for flt in adhoc_filters:
            if (
                isinstance(flt, dict)
                and flt.get("expressionType") == "SQL"
                and isinstance(flt.get("sqlExpression"), str)
                and flt["sqlExpression"]
            ):
                allowed.add(flt["sqlExpression"])


def _saved_column_strings(value: Any, column_names: set[str]) -> set[str]:
    """Read column controls only at the root of params or a stored query."""
    found: set[str] = set()
    if not isinstance(value, dict):
        return found
    key: str
    suffix: str
    for key in _STORED_COLUMN_PARAMS:
        for suffix in ("", "_b"):
            saved_columns: Any = value.get(f"{key}{suffix}")
            columns: list[Any] | tuple[Any, ...] = (
                saved_columns
                if isinstance(saved_columns, (list, tuple))
                else [saved_columns]
            )
            found.update(
                col
                for col in columns
                if isinstance(col, str) and col and col not in column_names
            )
    return found


def _saved_sql_expressions(
    value: Any,
    column_names: set[str],
    *,
    include_column_strings: bool = True,
    include_column_references: bool = True,
) -> set[str]:
    """Collect saved SQL with optional datasource-bound references and strings."""
    found: set[str] = set()
    if include_column_strings:
        found.update(_saved_column_strings(value, column_names))
    pending: list[Any] = [value]
    while pending:
        item: Any = pending.pop()
        if isinstance(item, dict):
            expression: Any
            is_reference: bool = bool(item.get("isColumnReference")) or (
                item.get("columnType") == "BASE_AXIS"
            )
            if isinstance(expression := item.get("sqlExpression"), str) and (
                include_column_references or not is_reference
            ):
                found.add(expression)
            pending.extend(item.values())
        elif isinstance(item, (list, tuple)):
            pending.extend(item)
    return found


def _stored_query_datasource_matches(
    stored_query_context: Optional[dict[str, Any]],
    datasource: "BaseDatasource | Explorable | None",
) -> bool:
    """Honor a stored context's datasource, falling back only when omitted."""
    if stored_query_context is None or "datasource" not in stored_query_context:
        return True
    reference: Any = stored_query_context["datasource"]
    return isinstance(reference, dict) and _datasource_matches(
        datasource,
        _metadata_id(reference.get("id"), parse_str=True),
        reference.get("type"),
    )


def _dashboard_allowed_extras_sql(
    dashboard_id: Optional[int],
    column_names: set[str],
    datasource: "BaseDatasource | Explorable | None",
) -> tuple[set[str], set[str]]:
    """
    The ``extras.where``/``extras.having`` SQL a guest may send on a request
    that carries no stored chart, taken from the dashboard it was made from,
    and every SQL expression its charts saved anywhere in their params or
    stored query context (columns, metrics, order-by, filters). Plain strings
    come only from root column controls, not nested post-processing labels.
    Strings and marked column-reference objects require a matching chart
    datasource. Those read from a stored query context also require its own
    datasource to match when present.
    Other saved SQL objects remain dashboard-wide for cross-filter columns.

    A chartless request has no saved chart to compare against, but it is
    always made from a dashboard, named by ``dashboardId`` in its form data.
    The allowed set is the SQL an editor saved on that dashboard: every
    chart's adhoc SQL filters, legacy ``where`` param and stored query-context
    extras (``_collect_allowed_sql``), the Custom SQL on its native filters,
    and the ``1 = 0`` empty-filter sentinel a required-but-empty Select filter
    injects.

    The dashboard is authorized via ``has_guest_access``, as in
    ``_add_dashboard_column_expressions``. An unresolvable dashboard, or one
    the guest token does not grant, allows only the sentinel, so the request
    fails closed.
    """
    # pylint: disable=import-outside-toplevel
    from superset import db, security_manager
    from superset.models.dashboard import Dashboard

    allowed: set[str] = {_EMPTY_FILTER_SENTINEL}
    columns: set[str] = set()
    if dashboard_id is None:
        return allowed, columns
    dashboard = (
        db.session.query(Dashboard).filter(Dashboard.id == dashboard_id).one_or_none()
    )
    if dashboard is None or not security_manager.has_guest_access(dashboard):
        return allowed, columns

    for chart in list(dashboard.slices) + _dashboard_layer_charts(dashboard):
        try:
            stored_query_context = _parsed_chart_query_context(chart)
            extras_allowed: set[str]
            extras_allowed, _ = _collect_allowed_sql(chart, None)
            # Rebuild column expressions below so the shared legacy collectors
            # cannot add another datasource's marked column references back.
            col_allowed: set[str] = set(extras_allowed)
            if stored_query_context:
                # Query-context extras were not column expressions in the shared
                # collector; keep them separate from the params-derived set.
                _add_allowed_sql_from_query_context(
                    extras_allowed, set(), stored_query_context
                )
            matching_datasource: bool = _datasource_matches(
                datasource, chart.datasource_id, chart.datasource_type
            )
            col_allowed |= _saved_sql_expressions(
                chart.params_dict,
                column_names,
                include_column_strings=matching_datasource,
                include_column_references=matching_datasource,
            )
            matching_query_datasource: bool = (
                matching_datasource
                and _stored_query_datasource_matches(stored_query_context, datasource)
            )
            col_allowed |= _saved_sql_expressions(
                stored_query_context,
                column_names,
                include_column_strings=False,
                include_column_references=matching_query_datasource,
            )
            stored_queries: Any = (stored_query_context or {}).get("queries")
            if matching_query_datasource and isinstance(stored_queries, (list, tuple)):
                stored_query: Any
                for stored_query in stored_queries:
                    col_allowed |= _saved_column_strings(stored_query, column_names)
        except (ValueError, TypeError, AttributeError):
            # One unreadable chart out of a dashboard's many contributes
            # nothing, and the request keeps the narrower set. The chart path
            # rejects such a chart outright instead (see
            # ``query_context_modified``), because there it is the chart the
            # request names.
            continue
        allowed |= extras_allowed
        columns |= col_allowed

    _add_dashboard_filter_sql(allowed, dashboard)
    # A lone saved expression arrives wrapped in one layer of parentheses, and
    # ``_split_extras_clauses`` only unwraps a clause it can split on
    # ``) AND (``. An expression whose own text holds that separator, or a
    # newline, therefore has to be recognizable in its wrapped form too.
    return allowed | {"(%s)" % expression for expression in allowed}, columns


def _chartless_dashboard_extras_modified(query_context: "QueryContext") -> bool:
    """
    Whether a chartless request carries ``extras.where``/``extras.having`` SQL
    that nobody saved on the dashboard it was made from. One of the two checks
    ``_chartless_sql_extras_modified`` applies.

    Without a stored chart there is no chart-side value to compare a raw SQL
    predicate against, so the dashboard named by ``dashboardId`` supplies the
    allowed set (see ``_dashboard_allowed_extras_sql``) - mirroring how
    ``_add_dashboard_column_expressions`` authorizes a cross-filter's borrowed
    column expression. The legitimate chartless flows send only SQL an editor
    saved: Drill to Detail forwards the source chart's own ``extras``
    (``getDrillPayload``), a native filter sends its configured Custom SQL
    pre-filter, Drill By re-runs the source chart's query with a structured
    filter on the clicked value, and a deck.gl container renders each layer
    chart's own query. An unsaved SQL comparison on a saved dimension is
    refused; the dimension's presence does not authorize new SQL filters.

    Datasource-metadata requests (column and time-grain options) are answered
    from the datasource and select no rows, so a row-restricting clause on one
    is rejected outright rather than matched against the dashboard. The
    ``1 = 0`` sentinel is inert and stays allowed everywhere, such a request
    included.

    The comparison is on the request's raw text, which is what reaches here:
    the payload check runs before ``QueryObject.validate`` renders ``extras``
    (see ``QueryContextProcessor.raise_for_access``), so an injected
    expression is refused without its Jinja ever being evaluated, and a saved
    expression that contains Jinja is forwarded unrendered and matches.

    There is deliberately no cache-replay bypass here. ``_sql_filters_modified``
    carries one, but nothing has set ``_from_cache_replay`` since the cache
    endpoint it served was removed, and inheriting it would hand a future
    replay endpoint an unchecked chartless path for free.

    The re-check of an already validated query context after its SQL is
    rendered is skipped by ``_chartless_sql_extras_modified``, which owns the
    mark that records a pass of both checks.
    """
    # The commonest clause on an embedded dashboard is the sentinel an empty
    # required Select filter adds. Recognizing it needs no dashboard, and it
    # selects no rows, so it is allowed on every chartless request.
    carrying = [
        query
        for query in query_context.queries
        if _query_carries_extras_sql(query)
        and _query_has_novel_extras(query, {_EMPTY_FILTER_SENTINEL})
    ]

    default_result_type = getattr(query_context, "result_type", None)
    for query in carrying:
        effective = _effective_result_type(
            getattr(query, "result_type", None), default_result_type
        )
        if effective in _DATASOURCE_METADATA_RESULT_TYPES:
            logger.warning(
                "Guest chartless payload rejected: a %s request carries a "
                "WHERE/HAVING clause",
                effective,
            )
            return True

    return _chartless_sql_not_saved(query_context, carrying)


def _chartless_sql_extras_modified(query_context: "QueryContext") -> bool:
    """
    Whether a request with no resolved chart carries SQL that what was saved
    does not account for.

    Two independent checks apply, and the request is refused if either one
    refuses it:

    * ``_chartless_flow_extras_modified`` compares its ``extras`` with the saved
      configuration of the request's own flow: the native filter's
      pre-filters, the Drill By source chart, the deck.gl layer chart and its
      container, or, for Drill to Detail, the dashboard's charts on the
      request's datasource. A request of no recognized kind that carries
      SQL extras is refused here without loading anything;
    * ``_chartless_dashboard_extras_modified`` compares the request's
      ``extras`` and other ad hoc SQL terms with what was saved on the
      requesting dashboard, and refuses row-restricting SQL on a
      datasource-metadata request.

    The comparison is on the request's raw text: the payload check runs before
    ``QueryObject.validate`` renders ``extras``. A query context that has
    passed both checks is marked (``_CHARTLESS_SQL_CHECKED``) on the
    server-side object, and only here, so the re-check a streaming CSV export
    makes after its SQL is rendered in place does not compare rendered text
    with saved templates. A refused query context never keeps the mark, and
    nothing in a request can set it.
    """
    if getattr(query_context, _CHARTLESS_SQL_CHECKED, False) is True:
        return False
    if _chartless_flow_extras_modified(
        query_context
    ) or _chartless_dashboard_extras_modified(query_context):
        setattr(query_context, _CHARTLESS_SQL_CHECKED, False)
        return True
    setattr(query_context, _CHARTLESS_SQL_CHECKED, True)
    return False


#: Set, by ``_chartless_sql_extras_modified`` only, on a query context whose
#: SQL passed both chartless checks.
_CHARTLESS_SQL_CHECKED = "_guest_chartless_sql_checked"

#: Query fields the chartless checks read as lists.
_CHARTLESS_LIST_FIELDS = ("columns", "series_columns", "metrics", "orderby", "filter")


def _query_fields_malformed(query: Any) -> bool:
    """
    Whether a query's ``extras`` is not a mapping, its ``where``/``having`` is
    not a string, or a field the chartless checks read as a list is not one.
    The chart-data schema rules these out, but a query context built without
    it (the ``/api/v1/query/`` view, for one) can carry them.
    """
    extras: Any = getattr(query, "extras", None) or {}
    if not isinstance(extras, dict):
        return True
    for param in ("where", "having"):
        clause: Any = extras.get(param)
        if clause and not isinstance(clause, str):
            return True
    for field in _CHARTLESS_LIST_FIELDS:
        value: Any = getattr(query, field, None)
        if value and not isinstance(value, (list, tuple)):
            return True
    return False


def _chartless_query_fields_malformed(query_context: "QueryContext") -> bool:
    """
    Whether a chartless request has a query whose fields have the wrong type
    (see ``_query_fields_malformed``). Checked before the other chartless
    checks, which read these fields as strings and lists; such a request is
    refused rather than compared.
    """
    if any(_query_fields_malformed(query) for query in query_context.queries):
        logger.warning("Guest chartless payload rejected: malformed query fields")
        return True
    return False


def _chartless_sql_not_saved(
    query_context: "QueryContext", carrying: list["QueryObject"]
) -> bool:
    """
    Whether a chartless request's SQL goes beyond what its dashboard saved.

    ``extras`` and form-data Custom SQL filters must be saved SQL. ``extras``
    must also pass the per-flow rule, which accepts only the flow's saved SQL.
    An ad hoc SQL term - a selected column, a metric, an order-by term, a
    series-limit metric or a structured filter's
    column - must be an expression saved on the dashboard's charts, the name
    of one of the datasource's own columns (a Base Axis column carries its
    name as SQL), or ``COUNT(*)``, which Drill to Detail's row count and the
    histogram send.
    """
    form_data = query_context.form_data or {}
    form_sql = [
        flt["sqlExpression"]
        for flt in form_data.get("adhoc_filters") or []
        if isinstance(flt, dict)
        and flt.get("expressionType") == "SQL"
        and isinstance(flt.get("sqlExpression"), str)
        and flt["sqlExpression"]
    ]
    # Ad hoc terms are compiled as SQL on SQL datasets only; a semantic view
    # resolves every member against its own definitions.
    is_sql_dataset = getattr(query_context.datasource, "type", None) == (
        DatasourceType.TABLE
    )
    column_names = (
        set(getattr(query_context.datasource, "column_names", None) or [])
        if is_sql_dataset
        else set()
    )
    terms = [
        term
        for query in (query_context.queries if is_sql_dataset else [])
        for term in _query_sql_terms(query)
    ]
    if any(not isinstance(term, str) for term in terms):
        logger.warning("Guest chartless payload rejected: malformed SQL term")
        return True
    # Dataset columns, the temporal alias, COUNT(*) and the space-stripped
    # column deck.gl Path and GeoJSON cross-filters compare need no dashboard.
    built_in = {"COUNT(*)", DTTM_ALIAS} | {
        f"REPLACE({name}, ' ', '')" for name in column_names
    }
    term_sql = [t for t in terms if t not in column_names and t not in built_in]
    if not (carrying or term_sql or form_sql):
        return False

    dashboard_id = _coerce_dashboard_id(form_data.get("dashboardId"))
    allowed, columns = _dashboard_allowed_extras_sql(
        dashboard_id, column_names, query_context.datasource
    )

    def predicate_allowed(expr: str) -> bool:
        """Whether the dashboard saved this SQL filter."""
        return expr in allowed

    def clause_allowed(clause: Optional[str]) -> bool:
        """Accept saved SQL filters, including their composed conjunctions."""
        return (
            not clause
            or predicate_allowed(clause)
            or all(predicate_allowed(part) for part in _split_extras_clauses(clause))
            or _is_conjunction_of(clause, predicate_allowed)
        )

    refused = (
        any(
            not clause_allowed((query.extras or {}).get("where"))
            or not clause_allowed((query.extras or {}).get("having"))
            for query in carrying
        )
        or not all(predicate_allowed(expression) for expression in form_sql)
        or any(expression not in columns for expression in term_sql)
    )
    if refused:
        logger.warning(
            "Guest chartless payload rejected: SQL filter, column, metric or "
            "order-by not saved on dashboard %s",
            dashboard_id,
        )
    return refused


def _query_sql_terms(query: Any) -> list[Any]:
    """
    The SQL a query selects, aggregates, sorts or filters on: the
    ``sqlExpression`` of each ad hoc column, metric, order-by term, series-limit
    metric and structured-filter column, and each selected column given as a
    string, which is compiled as SQL unless it names a dataset column. Metric,
    order-by and filter-column strings are references (to a column, verbose
    name, metric or ad hoc column label) that the query resolves or refuses.
    A null ``sqlExpression``, which simple metrics and columns carry, holds no
    SQL and is read like a missing one; any other non-string value is returned
    so the caller refuses it.
    """
    string_positions = [
        *(getattr(query, "columns", None) or []),
        *(getattr(query, "series_columns", None) or []),
    ]
    named_positions = [
        *(
            flt.get("col")
            for flt in getattr(query, "filter", None) or []
            if isinstance(flt, dict)
        ),
        *(getattr(query, "metrics", None) or []),
        *(
            entry[0]
            for entry in getattr(query, "orderby", None) or []
            if isinstance(entry, (list, tuple)) and entry
        ),
        getattr(query, "series_limit_metric", None),
    ]
    return [
        term["sqlExpression"]
        for term in [*string_positions, *named_positions]
        if isinstance(term, dict) and term.get("sqlExpression") is not None
    ] + [term for term in string_positions if isinstance(term, str) and term]


#: More ``) AND (`` boundaries than any composed filter clause needs.
_MAX_CLAUSE_BOUNDARIES = 20


def _is_conjunction_of(clause: str, is_allowed: Callable[[str], bool]) -> bool:
    """
    Whether ``clause`` is ``(p1) AND (p2) ...`` as ``processFilters`` composes
    it, with every part allowed. Each ``) AND (`` is tried as a boundary, so
    one inside a quoted value neither splits nor unbalances its filter. A part
    holding ``--`` arrives with the newline ``processFilters`` adds after it,
    so it also matches without that newline.
    """
    if not (clause.startswith("(") and clause.endswith(")")):
        return False

    def part_allowed(part: str) -> bool:
        return is_allowed(part) or (
            "--" in part and part.endswith("\n") and is_allowed(part[:-1])
        )

    body = clause[1:-1]
    cuts = [m.span() for m in re.finditer(r"\)\s+AND\s+\(", body, re.IGNORECASE)]
    if len(cuts) > _MAX_CLAUSE_BOUNDARIES:
        return False
    starts = [0] + [end for _, end in cuts]
    ends = [start for start, _ in cuts] + [len(body)]
    # rest[i]: the text from starts[i] to the end is a conjunction of parts.
    rest = [False] * len(starts) + [True]
    for i in reversed(range(len(starts))):
        rest[i] = any(
            rest[j + 1] and part_allowed(body[starts[i] : ends[j]])
            for j in range(i, len(ends))
        )
    return rest[0]


#: Chart params keys that hold the metrics a chart renders. Different chart
#: types store their metrics under control-specific keys (``metric`` for
#: big number, ``x``/``y``/``size`` for bubble, and so on); a guest requesting
#: the exact stored value reads nothing beyond what the chart already shows.
_STORED_METRIC_PARAMS: tuple[str, ...] = (
    "metrics",
    "metric",
    "percent_metrics",
    "secondary_metric",
    "series_limit_metric",
    "timeseries_limit_metric",
    "x",
    "y",
    "size",
    "tooltip_metrics",
)

#: Chart params keys that hold the columns/group-bys a chart renders, across
#: the control names chart types use for them (``entity``/``series`` for
#: bubble and world map, ``granularity_sqla`` for the temporal axis,
#: ``groupbyRows``/``groupbyColumns`` for pivot tables, etc.).
_STORED_COLUMN_PARAMS: tuple[str, ...] = (
    "columns",
    "groupby",
    "all_columns",
    "entity",
    "series",
    "series_columns",
    "x_axis",
    "granularity_sqla",
    "groupbyRows",
    "groupbyColumns",
)


def _stored_param_values(params: dict[str, Any], keys: tuple[str, ...]) -> set[str]:
    """
    Frozen values stored under any of the given chart params keys.

    Scalar-valued controls (``metric``, ``entity``, ...) contribute their single
    value; list-valued controls contribute each element. Matching stays exact
    (via ``freeze_value``) — no label or expression equivalence is applied.
    """
    values: set[str] = set()
    for key in keys:
        value = params.get(key)
        if value is None or value == "":
            continue
        items = value if isinstance(value, (list, tuple)) else [value]
        values.update(
            freeze_value(item) for item in items if item is not None and item != ""
        )
    return values


def _ensure_list(value: Any) -> list[Any]:
    """
    Normalize a value to a list for iteration.

    Some viz types (e.g. heatmap_v2's 'groupby' control) store a single
    value as a bare string rather than a one-item list. Iterating a string
    directly yields its individual characters, which silently breaks the
    guest payload comparison for any such chart.

    ``None`` and an empty string are treated as "no value set" (mirroring
    ``_stored_param_values``'s treatment of an unset control) and return
    ``[]`` — an unset scalar control must not be compared as if the guest
    had explicitly requested an empty string. A ``list``/``tuple`` is
    filtered the same way, element by element; any other scalar is wrapped
    in a single-item list.
    """
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else [value]
    return [item for item in items if item is not None and item != ""]


def _columns_metrics_modified(
    query_context: "QueryContext",
    form_data: dict[str, Any],
    stored_chart: "Slice",
    stored_query_context: Optional[dict[str, Any]],
    *,
    is_tree_mode: bool,
) -> bool:
    """
    Whether the requested columns/metrics/group-by read beyond what the stored
    chart exposes. Each requested set must be a subset of the values stored on
    the chart (params and, when present, the stored query context).

    Column-valued keys compare by an identity that first collapses a
    frontend-synthesized ``BASE_AXIS`` x-axis back to the column it references
    (see ``_denormalize_base_axis_column``), and additionally allow the chart's
    stored ``x_axis``: the x-axis is a saved dimension the query carries in
    ``columns`` but that is not itself listed under ``columns``/``groupby``.
    """
    for key, stored_params_keys, equivalent in [
        ("metrics", _STORED_METRIC_PARAMS, ["metrics"]),
        ("columns", _STORED_COLUMN_PARAMS, ["columns", "groupby"]),
        ("groupby", _STORED_COLUMN_PARAMS, ["columns", "groupby"]),
    ]:
        is_metric = key == "metrics"
        if is_tree_mode:
            stored_params_keys += ("tree_metrics" if is_metric else "tree_columns",)

        # Requested column values additionally collapse a frontend-synthesized
        # ``BASE_AXIS`` x-axis to the column it references (see
        # ``_payload_value_identity``); metrics compare by exact frozen value.
        requested_values = {
            _payload_value_identity(value, is_metric=is_metric)
            for value in _ensure_list(form_data.get(key))
        }
        # Stored params are read across every control name that can hold a
        # metric or column for some chart type: charts whose query is built
        # from e.g. ``metric``/``entity``/``groupby`` never store a literal
        # ``metrics``/``columns`` key, yet their generated payload uses those,
        # and a guest replaying the chart's own values is not tampering. This
        # set already includes the temporal ``x_axis``; stored raw params never
        # carry the synthesized ``BASE_AXIS`` shape, so exact matching is right.
        stored_values = _stored_param_values(
            stored_chart.params_dict, stored_params_keys
        )
        if not requested_values.issubset(stored_values):
            return True

        # compare queries in query_context
        queries_values = {
            _payload_value_identity(value, is_metric=is_metric)
            for query in query_context.queries
            for value in _ensure_list(getattr(query, key, None))
        }
        if stored_query_context:
            for query in stored_query_context.get("queries") or []:
                for equiv_key in equivalent:
                    stored_values.update(
                        _payload_value_identity(value, is_metric=is_metric)
                        for value in query.get(equiv_key) or []
                    )

        if not queries_values.issubset(stored_values):
            return True

    return False


def _annotation_layer_identity(layer: Any) -> Optional[tuple[str, str]]:
    """
    Identity of an annotation layer for tamper comparison: the source type and
    the underlying source it reads (a native annotation-layer id or a chart
    id). Cosmetic keys (``name``, styling, overrides) are not part of the
    identity. Returns ``None`` for a malformed (non-dict) layer.
    """
    if not isinstance(layer, dict):
        return None
    return (
        freeze_value(layer.get("sourceType")),
        freeze_value(layer.get("value")),
    )


def _annotation_layers_modified(
    query_context: "QueryContext",
    form_data: dict[str, Any],
    stored_chart: "Slice",
    stored_query_context: Optional[dict[str, Any]],
) -> bool:
    """
    Whether the request references annotation layers the stored chart does
    not already carry.

    ``annotation_layers`` is accepted on any query object, and native layers
    resolve every annotation of each referenced layer id with no further
    access check, so a guest injecting a layer the chart was not saved with
    would read data that was never shared with them. Replaying the chart's
    own stored layers is not tampering.

    Authorization is checked against the chart's current ``params`` only,
    not the cached ``stored_query_context``: a params-only chart update (see
    ``is_query_context_update``) can remove a layer from ``params`` without
    refreshing the stored query context, and a layer that only survives in
    that stale snapshot is no longer something the chart is saved with.
    """
    requested: set[Optional[tuple[str, str]]] = {
        _annotation_layer_identity(layer)
        for layer in form_data.get("annotation_layers") or []
    }
    requested.update(
        _annotation_layer_identity(layer)
        for query in query_context.queries
        for layer in getattr(query, "annotation_layers", None) or []
    )
    if not requested:
        return False
    # A malformed (non-dict) layer is nothing the frontend produces from a
    # stored chart; treat it as tampering rather than crashing on it later.
    if None in requested:
        return True

    stored: set[Optional[tuple[str, str]]] = {
        _annotation_layer_identity(layer)
        for layer in stored_chart.params_dict.get("annotation_layers") or []
    }
    return not requested.issubset(stored)


#: Result types that make the server rewrite the query to return raw rows of
#: every datasource column (``_prepare_samples_query`` and
#: ``_prepare_drill_detail_query`` in ``superset.common.query_actions``).
_ROW_EXPANDING_RESULT_TYPES = {
    ChartDataResultType.SAMPLES.value,
    ChartDataResultType.DRILL_DETAIL.value,
}


def _result_type_value(result_type: Any) -> str:
    """Normalize a result type (enum member or raw string) to its value."""
    return str(getattr(result_type, "value", result_type)).lower()


def _effective_result_type(
    query_result_type: Any, default_result_type: Any
) -> Optional[str]:
    """
    The result type a query actually runs with: its own ``result_type`` if
    set, else the query context's top-level default.

    Mirrors ``query_obj.result_type or query_context.result_type``
    (``QueryContextProcessor.get_payload``), so this reads the same value the
    server uses to pick the samples/drill_detail preparer for that query.
    """
    if query_result_type:
        return _result_type_value(query_result_type)
    if default_result_type:
        return _result_type_value(default_result_type)
    return None


def _result_type_modified(
    query_context: "QueryContext",
    stored_query_context: Optional[dict[str, Any]],
) -> bool:
    """
    Whether the request asks for a result type that expands one of its
    queries to raw datasource rows beyond what the stored chart runs at that
    same query position.

    The ``samples`` and ``drill_detail`` preparers replace a query's columns
    with every column on the datasource - and drop its metrics - *after*
    ``raise_for_access`` has run, so the subset comparisons on columns and
    metrics in ``query_context_modified`` still pass while the response
    contains the full underlying table. A guest's entitlement is only what
    each query on the stored chart itself renders, so each requested query's
    effective result type is compared against its own corresponding stored
    query's effective result type by position - never against result types
    used by other queries in the same query context - matching how
    ``query_obj.result_type or query_context.result_type`` is resolved
    per-query at runtime.
    """
    stored_queries: list[dict[str, Any]] = []
    stored_default_result_type: Any = None
    if stored_query_context:
        stored_default_result_type = stored_query_context.get("result_type")
        stored_queries = [
            stored_query
            for stored_query in stored_query_context.get("queries") or []
            if isinstance(stored_query, dict)
        ]

    for index, query in enumerate(query_context.queries):
        requested = _effective_result_type(
            getattr(query, "result_type", None),
            getattr(query_context, "result_type", None),
        )
        if requested not in _ROW_EXPANDING_RESULT_TYPES:
            continue
        stored = (
            _effective_result_type(
                stored_queries[index].get("result_type"), stored_default_result_type
            )
            if index < len(stored_queries)
            else None
        )
        if requested != stored:
            return True

    return False


def _any_comparator_objects(
    comparators: list[tuple[Callable[[], bool], str]],
    chart_id: int,
    stored_context_state: str,
) -> bool:
    """
    Run the guest payload comparators in order and return True on the first one
    that objects, logging its reason server-side (no payload values).

    The chart API accepts stored values of the wrong shape (a number for
    ``columns``/``orderby``, a string for ``extras``, ...), which the comparators
    cannot compare and raise on. Any such ``TypeError``/``AttributeError`` is
    treated as modified, like the malformed query_context/params cases in
    ``query_context_modified``, so the whole class is handled in one place.
    """
    for is_modified, reason in comparators:
        try:
            modified = is_modified()
        except (TypeError, AttributeError):
            logger.warning(
                "Guest chart payload rejected for slice %s: stored chart has an "
                "unexpected shape (%s)",
                chart_id,
                reason,
            )
            return True
        if modified:
            logger.warning(
                "Guest chart payload rejected for slice %s: %s "
                "(stored query_context %s)",
                chart_id,
                reason,
                stored_context_state,
            )
            return True

    return False


def query_context_modified(query_context: "QueryContext") -> bool:
    """
    Check if a query context has been modified.

    This is used to ensure guest users don't modify the payload and fetch data
    different from what was shared with them in dashboards.
    """
    form_data = query_context.form_data
    stored_chart = query_context.slice_

    # Native-filter data requests have no associated chart (no slice_id). Rather
    # than accepting any payload, constrain them to the column(s) the dashboard's
    # native filter is allowed to target; other chartless paths keep prior
    # behavior (see _native_filter_request_modified), except Drill By: its
    # queries must be ones the Drill By modal builds from the source chart
    # (see _drill_by_query_modified), and it may not ask for a row-expanding
    # result type, which would return every column instead of the drillable
    # dimensions raise_for_access checked for it
    # (see _drill_by_row_expanding_result_type). A request naming a chart that
    # did not resolve (a deck.gl layer chart reached through its container) is
    # likewise limited to non-row-expanding result types
    # (see _unresolved_chart_row_expanding_result_type).
    #
    # SQL extras (extras.where/having) have no stored chart to be compared
    # against on these paths, so they are checked twice, and either check can
    # refuse the request (see _chartless_sql_extras_modified): against the
    # saved configuration each chartless flow builds its request from (the
    # native filter's pre-filters, the Drill By source chart, the named layer
    # chart and its container, or - for Drill to Detail - the dashboard's
    # charts on the request's datasource), and against the dashboard the
    # request was made from (only SQL a chart or filter editor saved on that
    # dashboard). The _sql_filters_modified check below covers chart payloads.
    if stored_chart is None:
        # As for chart payloads (see ``_any_comparator_objects``), a value of
        # a shape these checks cannot read counts as modified.
        try:
            return (
                _chartless_query_fields_malformed(query_context)
                or _native_filter_request_modified(query_context)
                or _drill_by_row_expanding_result_type(query_context)
                or _drill_by_query_modified(query_context)
                or _unresolved_chart_row_expanding_result_type(query_context)
                or _chartless_sql_extras_modified(query_context)
            )
        except (TypeError, AttributeError):
            logger.warning("Guest chartless payload rejected: unexpected payload shape")
            return True

    if form_data is None:
        return False

    if form_data.get("slice_id") != stored_chart.id:
        # Only the chart's own (server-side) id is logged; the guest-supplied
        # slice_id is not echoed, to avoid logging request-controlled values.
        logger.warning(
            "Guest chart payload rejected for slice %s: requested slice_id does "
            "not match the chart",
            stored_chart.id,
        )
        return True

    try:
        stored_query_context = (
            json.loads(cast(str, stored_chart.query_context))
            if stored_chart.query_context
            else None
        )
    except (json.JSONDecodeError, TypeError):
        # A stored query_context that fails to parse cannot be compared against
        # the guest payload, so it is treated as modified/tampered (returning
        # True triggers the SupersetSecurityException 403 in raise_for_access),
        # consistent with the other rejection branches below. Malformed
        # query_context can be persisted by the query-context-only update path
        # (see ChartUpdateCommand._validate_query_context_datasource).
        logger.warning(
            "Guest chart payload rejected for slice %s: stored query_context "
            "is not valid JSON",
            stored_chart.id,
        )
        return True

    # Valid JSON that is not an object (e.g. ``[1, 2, 3]``, ``123``, ``true``,
    # ``null``) is just as impossible to compare against, so it is rejected the
    # same way; the comparators below expect a dict. Only an absent (NULL/empty)
    # stored query_context falls back to the params-only comparison.
    if stored_chart.query_context and not isinstance(stored_query_context, dict):
        logger.warning(
            "Guest chart payload rejected for slice %s: stored query_context "
            "is not a JSON object",
            stored_chart.id,
        )
        return True

    # The comparators read the stored chart's params through ``params_dict``,
    # which parses them without a guard. Parse them once here so that malformed
    # or non-object params are rejected like a malformed query_context rather
    # than raising out of the comparators.
    try:
        stored_params = stored_chart.params_dict
    except (ValueError, TypeError):  # json.JSONDecodeError is a ValueError
        stored_params = None
    if not isinstance(stored_params, dict):
        logger.warning(
            "Guest chart payload rejected for slice %s: stored params are not "
            "a valid JSON object",
            stored_chart.id,
        )
        return True

    # A rejected guest load is most often a chart whose saved query_context is
    # NULL or stale rather than genuine tampering, and the generic 403 gives no
    # way to tell which comparator objected. Log that here (server-side only, no
    # payload values) so the failure is diagnosable; whether the stored
    # query_context was present is the key signal for the missing/stale case.
    # Use ``is not None`` so an empty-but-present stored context reads as present.
    stored_context_state = "present" if stored_query_context is not None else "missing"
    is_tree_mode = _is_tree_mode_chart(stored_chart)

    # Each comparator guards one facet of the payload against the stored chart;
    # the first one that objects rejects the request, with its reason logged
    # server-side (no payload values) so a 403 is diagnosable.
    #
    # - result type: reject types that would have the server expand the query
    #   to raw datasource rows regardless of the stored chart's columns/metrics.
    # - columns/metrics/group-by: must be a subset of the stored chart. Order-by
    #   is handled separately, since a strict subset check there would reject a
    #   guest legitimately sorting an embedded chart by one of its own columns.
    # - order-by: may sort only by columns/metrics already on the stored chart;
    #   new expressions (e.g. ``random()``) are still rejected.
    # - SQL predicates (extras.where/having, SQL adhoc filters): must match what
    #   was saved on the chart; injected custom SQL is rejected.
    # - annotation layers: native layers resolve every annotation of each
    #   referenced layer with no further access check on this path, so a layer
    #   the chart was not saved with reads data never shared with the guest.
    comparators: list[tuple[Callable[[], bool], str]] = [
        (
            lambda: _result_type_modified(query_context, stored_query_context),
            "result type expands the chart to raw datasource rows",
        ),
        (
            lambda: _columns_metrics_modified(
                query_context,
                form_data,
                stored_chart,
                stored_query_context,
                is_tree_mode=is_tree_mode,
            ),
            "columns/metrics/group-by not a subset of the stored chart",
        ),
        (
            lambda: _series_limit_metric_modified(
                query_context, form_data, stored_chart, stored_query_context
            ),
            "series-limit metric not on the stored chart",
        ),
        (
            lambda: _orderby_modified(
                query_context,
                stored_chart,
                stored_query_context,
                is_tree_mode=is_tree_mode,
            ),
            "order-by references a term not on the stored chart",
        ),
        (
            lambda: _sql_filters_modified(
                query_context, form_data, stored_chart, stored_query_context
            ),
            "SQL filter/extras not on the stored chart",
        ),
        (
            lambda: _annotation_layers_modified(
                query_context, form_data, stored_chart, stored_query_context
            ),
            "annotation layer not on the stored chart",
        ),
    ]
    return _any_comparator_objects(comparators, stored_chart.id, stored_context_state)


class SupersetSecurityManager(  # pylint: disable=too-many-public-methods
    SecurityManager
):
    userstatschartview = None
    register_superset_auth_view = True
    """Set to False in subclasses that provide their own auth view."""
    register_superset_registeruser_view = True
    """Set to False in subclasses that provide their own register user view."""
    READ_ONLY_MODEL_VIEWS = {
        "Database",
        "DynamicPlugin",
        # A semantic layer is a credentialed connection to an external
        # system --- structurally a Database: its configuration carries
        # authentication material. Database parity: writes are admin-only,
        # reads are broadly visible but return masked secrets.
        "SemanticLayer",
    }

    role_api = SupersetRoleApi
    user_api = SupersetUserApi
    group_api = SupersetGroupApi
    permission_view_menu_api = SupersetPermissionViewMenuApi

    USER_MODEL_VIEWS = {
        "RegisterUserModelView",
        "UserDBModelView",
        "UserLDAPModelView",
        "UserInfoEditView",
        "UserOAuthModelView",
        "UserOIDModelView",
        "UserRemoteUserModelView",
        "UserSAMLModelView",
    }

    GAMMA_READ_ONLY_MODEL_VIEWS = {
        "CssTemplate",
        "Dataset",
        "Datasource",
        # A semantic view is a queryable model definition on top of a
        # layer's connection, with no credentials of its own --- structurally
        # a Dataset: writes are Alpha-tier, reads Gamma-tier.
        "SemanticView",
        "Theme",
    } | READ_ONLY_MODEL_VIEWS

    GAMMA_EXCLUDED_PVMS = {
        ("can_export_data", "Superset"),
        ("can_export_image", "Superset"),
    }

    ADMIN_ONLY_VIEW_MENUS = {
        "Access Requests",
        "Action Logs",
        "Extensions",
        "Log",
        "List Users",
        "UsersListView",
        "List Roles",
        "List Groups",
        "RoleModelView",
        "UserGroupModelView",
        "Row Level Security",
        "Row Level Security Filters",
        "TimeRangeLimits",
        "Security",
        "SQL Lab",
        "User Registrations",
        # REST counterpart of the FAB "User Registrations" views. FAB derives
        # the view-menu name from the class name; without this entry
        # _is_gamma_pvm grants its permissions to stock Gamma and Alpha.
        "UserRegistrationsRestAPI",
        # Cache invalidation deletes cached query results for arbitrary
        # datasource uids with no per-datasource access check, so it is
        # admin-only like can_warm_up_cache. FAB derives the view-menu name
        # from the class name; without this entry _is_gamma_pvm and
        # _is_alpha_pvm grant can_invalidate to stock Gamma and Alpha.
        "CacheRestApi",
        "User's Statistics",
        # Guarding all AB_ADD_SECURITY_API = True REST APIs
        "RoleRestAPI",
        "Group",
        "Role",
        "Permission",
        "PermissionViewMenu",
        "ViewMenu",
        "User",
        "Subject",
        # FAB registers ApiKeyApi when FAB_API_KEY_ENABLED=True
        "ApiKey",
    } | USER_MODEL_VIEWS

    ALPHA_ONLY_VIEW_MENUS = {
        "Alerts & Report",
        "Annotation Layers",
        "Annotation",
        "CSS Templates",
        "ColumnarToDatabaseView",
        "ExcelToDatabaseView",
        "Import dashboards",
        "ImportExportRestApi",
        "Manage",
        "Queries",
        "ReportSchedule",
    }

    ALPHA_ONLY_PMVS = {
        ("can_upload", "Database"),
    }

    ADMIN_ONLY_PERMISSIONS = {
        "can_manage_oauth2_tokens",
        "update_roles_users",
        "list_roles",
        "can_update_role",
        "can_export_roles",
        "can_import_roles",
        "all_query_access",
        "can_grant_guest_token",
        "can_set_embedded",
        "can_warm_up_cache",
        "can_export_as_example",
        "all_dashboards_view",
    }

    READ_ONLY_PERMISSION = {
        "can_show",
        "can_list",
        "can_get",
        "can_external_metadata",
        "can_external_metadata_by_name",
        "can_read",
        "can_get_drill_info",
        # Datasource querying is a read operation. Without this, Datasource
        # being in GAMMA_READ_ONLY_MODEL_VIEWS makes _is_alpha_only withhold
        # can_query from Gamma.
        "can_query",
        # The Explore datasource helpers are read operations too: column
        # value suggestions, SQL expression validation and compatible member
        # discovery, each still gated on access to the specific datasource.
        # Without these, _is_alpha_only withholds them from Gamma the same
        # way it withheld can_query.
        "can_get_column_values",
        "can_validate_expression",
        "can_compatible",
    }

    ALPHA_ONLY_PERMISSIONS = {
        "muldelete",
        "all_database_access",
        "all_datasource_access",
        "all_published_dashboards_view",
        "all_charts_view",
    }

    OBJECT_SPEC_PERMISSIONS = {
        "database_access",
        "catalog_access",
        "schema_access",
        "datasource_access",
    }

    ACCESSIBLE_PERMS = {"can_userinfo", "can_recent_activity"}

    SQLLAB_ONLY_PERMISSIONS = {
        ("can_read", "SavedQuery"),
        ("can_write", "SavedQuery"),
        ("can_export", "SavedQuery"),
        ("can_read", "Query"),
        ("can_export_csv", "Query"),
        ("can_get_results", "SQLLab"),
        ("can_execute_sql_query", "SQLLab"),
        ("can_estimate_query_cost", "SQLLab"),
        ("can_format_sql", "SQLLab"),
        ("can_export_csv", "SQLLab"),
        ("can_read", "SQLLab"),
        ("can_sqllab_history", "Superset"),
        ("can_sqllab", "Superset"),
        ("can_activate", "TabStateView"),
        ("can_get", "TabStateView"),
        ("can_delete_query", "TabStateView"),
        ("can_post", "TabStateView"),
        ("can_delete", "TabStateView"),
        ("can_put", "TabStateView"),
        ("can_migrate_query", "TabStateView"),
        ("menu_access", "SQL Lab"),
        ("menu_access", "SQL Editor"),
        ("menu_access", "Saved Queries"),
        ("menu_access", "Query Search"),
        ("can_read", "SqlLabPermalinkRestApi"),
        ("can_write", "SqlLabPermalinkRestApi"),
        ("can_post", "TableSchemaView"),
        ("can_expanded", "TableSchemaView"),
        ("can_delete", "TableSchemaView"),
    }

    SQLLAB_EXTRA_PERMISSION_VIEWS = {
        ("can_csv", "Superset"),  # Deprecated permission remove on 3.0.0
        ("can_export_data", "Superset"),
        ("can_copy_clipboard", "Superset"),
        ("can_read", "Superset"),
        ("can_read", "Database"),
    }

    # Permissions for the Public role - minimal read-only access for viewing
    # dashboards without authentication. This is more restrictive than Gamma.
    # Users can set PUBLIC_ROLE_LIKE = "Public" to use these sensible defaults.
    PUBLIC_ROLE_PERMISSIONS = {
        # Core dashboard viewing
        ("can_read", "Dashboard"),
        ("can_read", "Chart"),
        ("can_dashboard", "Superset"),
        ("can_slice", "Superset"),
        ("can_dashboard_permalink", "Superset"),
        ("can_read", "DashboardPermalinkRestApi"),
        # Dashboard filter interactions
        ("can_read", "DashboardFilterStateRestApi"),
        ("can_write", "DashboardFilterStateRestApi"),
        # API access for chart rendering
        ("can_time_range", "Api"),
        ("can_query_form_data", "Api"),
        ("can_query", "Api"),
        # CSS and themes for dashboard styling
        ("can_read", "CssTemplate"),
        ("can_read", "Theme"),
        # Embedded dashboard support
        ("can_read", "EmbeddedDashboard"),
        ("can_read", "CurrentUserRestApi"),
        # Datasource metadata for chart rendering
        ("can_get", "Datasource"),
        ("can_external_metadata", "Datasource"),
        # Annotations on charts
        ("can_read", "Annotation"),
        ("can_read", "AnnotationLayerRestApi"),
        # Chart permalinks (for shared chart links)
        ("can_read", "ExplorePermalinkRestApi"),
    }

    # View menus that Public role should NOT have access to
    PUBLIC_EXCLUDED_VIEW_MENUS = {
        "SQL Lab",
        "SQL Editor",
        "Saved Queries",
        "Query Search",
        "Queries",
        "Security",
        "List Users",
        "List Roles",
        "Row Level Security",
        "Row Level Security Filters",
        "Access Requests",
        "Action Log",
        "Manage",
        "Import dashboards",
        "Annotation Layers",
        "CSS Templates",
        "Alerts & Report",
    }

    data_access_permissions = (
        "database_access",
        "schema_access",
        "datasource_access",
        "all_datasource_access",
        "all_database_access",
        "all_query_access",
    )

    guest_user_cls = GuestUser
    pyjwt_for_guest_token = _jwt_global_obj

    def add_user(
        self,
        username: str,
        first_name: str,
        last_name: str,
        email: str,
        role: Union[list[Role], Role, None] = None,
        password: str = "",
        hashed_password: str = "",
        groups: Optional[list[Group]] = None,
        commit: bool = True,
    ) -> Union[User, Literal[False]]:
        """Create a user, ensuring a credential-less account is never left with
        a usable blank password.

        Flask-AppBuilder provisions accounts through this method without a
        password on the paths it owns -- most notably ``auth_user_oauth`` --
        which would otherwise store a hash of the empty string. That hash
        validates against a blank password, so such an account can be signed
        into through any reachable DB login form. Substituting a high-entropy
        value leaves the account with no usable DB credential, while every
        caller that supplies its own password or pre-computed hash is passed
        through untouched.
        """
        if not password and not hashed_password:
            password = secrets.token_urlsafe(48)
        return super().add_user(
            username,
            first_name,
            last_name,
            email,
            role,
            password,
            hashed_password,
            groups,
            commit,
        )

    def create_login_manager(self, app: Flask) -> LoginManager:
        lm = super().create_login_manager(app)
        lm.request_loader(self.request_loader)
        return lm

    def reset_password(self, userid: Union[int, str], password: str) -> None:
        """Reset a user's password, clearing the forced-change flag only on a
        self-service reset.

        The SPA flows do not go through here (they hash the password in the
        ``/api/v1/me/`` and ``/api/v1/security/users/`` APIs), but FAB's own
        callers still do, e.g. the ``fab reset-password`` CLI command and
        custom security managers. The forced-password-change flag must only be
        cleared when the user resets *their own* password — an admin-initiated
        reset sets a temporary password and must preserve the "must change at
        next login" requirement, otherwise the first-use lifecycle would be
        silently bypassed. We distinguish the two by comparing the acting user
        (``g.user``) against the target ``userid``: they match for a
        self-service reset and differ for an admin reset.

        Also stamps the session-invalidation epoch for the target user, so
        any session for the account that predates this reset stops working --
        regardless of which of the two paths triggered it.
        """
        super().reset_password(userid, password)

        # pylint: disable=import-outside-toplevel
        from superset import db
        from superset.security.session_invalidation import invalidate_sessions_for_user

        invalidate_sessions_for_user(int(userid))
        # ``super().reset_password`` (FAB's ``update_user``) already committed
        # its own change in a separate transaction, so the epoch stamp above
        # needs its own commit too, rather than riding an existing one.
        db.session.commit()  # pylint: disable=consider-using-transaction

        acting_user = getattr(g, "user", None)
        acting_user_id = getattr(acting_user, "id", None)
        # ``userid`` arrives as a string (the ``pk`` request arg) on the admin
        # path, so coerce both sides before comparing.
        is_self_service = acting_user_id is not None and self._same_user(
            acting_user_id, userid
        )
        if is_self_service:
            from superset.security.password_change import (
                clear_password_must_change,
            )

            clear_password_must_change(int(userid))
            db.session.commit()  # pylint: disable=consider-using-transaction

    @staticmethod
    def _same_user(left: Any, right: Any) -> bool:
        """Return True if two user identifiers refer to the same user.

        Identifiers may be ints or numeric strings (FAB passes the admin-reset
        target as a ``pk`` request arg string), so compare them as integers and
        fall back to a string comparison if coercion fails.
        """
        try:
            return int(left) == int(right)
        except (TypeError, ValueError):
            return str(left) == str(right)

    def on_user_login(self, user: Any) -> None:
        # pylint: disable=import-outside-toplevel
        from superset.security.session_invalidation import stamp_login_time

        # Record the authentication time so outstanding sessions can be
        # invalidated when the account is later disabled.
        stamp_login_time()
        _log_audit_event(
            "UserLoggedIn",
            {"username": user.username, "user_id": user.id},
        )

    def on_user_login_failed(self, user: Any) -> None:
        _log_audit_event(
            "UserLoginFailed",
            {"username": user.username, "user_id": user.id},
        )

    def on_user_logout(self, user: Any) -> None:
        _log_audit_event(
            "UserLoggedOut",
            {
                "username": getattr(user, "username", None),
                "user_id": getattr(user, "id", None),
            },
        )

    def request_loader(self, request: Request) -> Optional[User]:
        # pylint: disable=import-outside-toplevel
        from superset.extensions import feature_flag_manager

        if feature_flag_manager.is_feature_enabled("EMBEDDED_SUPERSET"):
            raw_guest_token = request.headers.get(
                get_conf()["GUEST_TOKEN_HEADER_NAME"]
            ) or request.form.get("guest_token")
            if guest_user := self.get_guest_user_from_request(request):
                return guest_user
            if raw_guest_token is not None:
                # Keep invalid guest tokens from falling through to Bearer auth here.
                return None

        if request.headers.get("Authorization", "").lower().startswith("bearer "):
            try:
                verify_jwt_in_request()
                user = self.load_user(get_jwt_identity())
            except Exception:  # pylint: disable=broad-except
                return None
            if user is None:
                return None
            g.user = user
            return user
        return None

    def get_catalog_perm(
        self,
        database: str,
        catalog: Optional[str] = None,
    ) -> Optional[str]:
        """
        Return the database specific catalog permission.

        :param database: The Superset database or database name
        :param catalog: The database catalog name
        :return: The database specific schema permission
        """
        if catalog is None:
            return None

        return f"[{database}].[{catalog}]"

    def get_schema_perm(
        self,
        database: str,
        catalog: Optional[str] = None,
        schema: Optional[str] = None,
    ) -> Optional[str]:
        """
        Return the database specific schema permission.

        Catalogs were added in SIP-95, and not all databases support them. Because of
        this, the format used for permissions is different depending on whether a
        catalog is passed or not:

            [database].[schema]
            [database].[catalog].[schema]

        :param database: The database name
        :param catalog: The database catalog name
        :param schema: The database schema name
        :return: The database specific schema permission
        """
        if schema is None:
            return None

        if catalog:
            return f"[{database}].[{catalog}].[{schema}]"

        return f"[{database}].[{schema}]"

    @staticmethod
    def get_database_perm(database_id: int, database_name: str) -> Optional[str]:
        return f"[{database_name}].(id:{database_id})"

    @staticmethod
    def get_dataset_perm(
        dataset_id: int,
        dataset_name: str,
        database_name: str,
    ) -> Optional[str]:
        return f"[{database_name}].[{dataset_name}](id:{dataset_id})"

    def is_item_public(self, permission_name: str, view_name: str) -> bool:
        """
        Return whether the FAB permission/view is public.

        ``@protect()`` calls this before any of Superset's API error handling,
        so a metadata database connection failure is raised as a typed error
        the app-level handler can answer, rather than returned as ``False``.
        """
        try:
            return super().is_item_public(permission_name, view_name)
        except OperationalError as ex:
            logger.error(
                "is_item_public: public-role lookup for %s/%s failed with a "
                "DB connection error: %s",
                permission_name,
                view_name,
                ex,
            )
            raise SupersetGenericErrorException(
                _("Unable to connect to the metadata database.")
            ) from ex

    def can_access(self, permission_name: str, view_name: str) -> bool:
        """
        Return True if the user can access the FAB permission/view, False otherwise.

        Note this method adds protection from has_access failing from missing
        permission/view entries.

        Within a request that ``remember_view_access`` marks -- a dashboard
        lookup -- each answer is reused for the rest of that request, and
        within a ``cache_permission_checks`` scope for the rest of that scope;
        every other call asks the role tables. The request's memo hangs off the
        request object, not ``flask.g``, which outlives a request when an app
        context is pushed outside one, and it is keyed by the user object
        itself, unwrapped from flask-login's ``current_user`` proxy, so no
        answer can reach another user.

        :param permission_name: The FAB permission name
        :param view_name: The FAB view-menu name
        :returns: Whether the user can access the FAB permission/view
        """

        user = g.user
        cached: tuple[Any, dict[tuple[str, str], bool]] | None = getattr(
            g, "_permission_check_cache", None
        )
        key: tuple[str, str] = (permission_name, view_name)
        if cached is not None and cached[0] is user and key in cached[1]:
            return cached[1][key]
        allowed: bool = (
            self.is_item_public(permission_name, view_name)
            if user.is_anonymous
            else self._remembered_view_access(user, permission_name, view_name)
        )
        if cached is not None and cached[0] is user:
            cached[1][key] = allowed
        return allowed

    def _remembered_view_access(
        self, user: Any, permission_name: str, view_name: str
    ) -> bool:
        """
        Answer for a signed-in user, reusing the answers of a marked request.

        :param user: The user as bound to ``g.user``, possibly flask-login's proxy
        :param permission_name: The FAB permission name
        :param view_name: The FAB view-menu name
        :returns: Whether the user can access the FAB permission/view
        """
        if isinstance(user, LocalProxy):
            user = user._get_current_object()
        memos = (
            request.__dict__.get(_VIEW_ACCESS_ANSWERS)
            if has_request_context()
            else None
        )
        if memos is None:
            return self._has_view_access(user, permission_name, view_name)

        owner, answers = memos.get(id(user), (None, {}))
        if owner is not user:
            answers = {}
            memos[id(user)] = (user, answers)
        key = (permission_name, view_name)
        if key not in answers:
            answers[key] = self._has_view_access(user, permission_name, view_name)
        return answers[key]

    @contextmanager
    def cache_permission_checks(self) -> Iterator[None]:
        """Memoize exact permission checks during one read-only serialization.

        Do not use around permission writes or authentication changes. The cache
        belongs to the Flask context and the ``g.user`` binding at scope entry.
        Reassigning that binding bypasses it; a re-login behind the same
        LocalProxy would not. The read-only list dump does not authenticate.
        The cache is discarded even if serialization fails, and custom
        security-manager overrides still run normally.
        """
        previous: tuple[Any, dict[tuple[str, str], bool]] | None = getattr(
            g, "_permission_check_cache", None
        )
        g._permission_check_cache = (getattr(g, "user", None), {})
        try:
            yield
        finally:
            if previous is None:
                g.pop("_permission_check_cache", None)
            else:
                g._permission_check_cache = previous

    def can_access_catalog_scoped(
        self,
        database: "Database",
        permission_name: str,
        view_name: str,
    ) -> bool:
        """
        Return True if the user holds the catalog or schema permission ``view_name``
        of ``database``.

        On engines with case-insensitive catalog names the permission also matches
        when the user's grant spells the catalog in another case. The permission
        sync creates catalog permissions from the catalogs listed by the database,
        while the default catalog comes from the connection URI; on Snowflake the
        former are uppercase and the latter usually lowercase, so the exact check
        alone fails even though both name the same catalog.

        :param database: The database the permission belongs to
        :param permission_name: ``catalog_access`` or ``schema_access``
        :param view_name: The catalog or schema permission
        :returns: Whether the user can access the catalog or schema
        """
        if self.can_access(permission_name, view_name):
            return True
        if not database.db_engine_spec.case_insensitive_catalogs:
            return False

        requested = self._parse_catalog_scoped_perm(permission_name, view_name)
        if requested is None:
            return False

        database_name, catalog, schema = requested
        for granted_name in self._get_user_view_menu_names(permission_name):
            granted = self._parse_catalog_scoped_perm(permission_name, granted_name)
            if (
                granted is not None
                and granted[0] == database_name
                and granted[2] == schema
                and granted[1].upper() == catalog.upper()
            ):
                return True

        return False

    @staticmethod
    def _parse_catalog_scoped_perm(
        permission_name: str,
        view_menu_name: str,
    ) -> tuple[str, str, str | None] | None:
        """
        Split a catalog or schema permission into ``(database, catalog, schema)``.

        Returns ``None`` for other permissions, and for the catalog-less
        ``[database].[schema]`` form.
        """
        if not (view_menu_name.startswith("[") and view_menu_name.endswith("]")):
            return None
        parts = _split_perm(view_menu_name)
        if permission_name == "catalog_access" and len(parts) == 2:
            return parts[0], parts[1], None
        if permission_name == "schema_access" and len(parts) == 3:
            return parts[0], parts[1], parts[2]
        return None

    def _get_case_insensitive_catalog_databases(
        self,
        database_names: AbstractSet[str],
    ) -> dict[str, "Database"]:
        """
        Return the databases, among ``database_names``, whose engine has
        case-insensitive catalog names, keyed by name.
        """
        # pylint: disable=import-outside-toplevel
        from superset.commands.database.exceptions import DatabaseInvalidError
        from superset.models.core import Database

        if not database_names:
            return {}

        databases = {}
        for database in self.session.query(Database).filter(
            Database.database_name.in_(database_names)
        ):
            try:
                if database.db_engine_spec.case_insensitive_catalogs:
                    databases[database.database_name] = database
            except DatabaseInvalidError:
                # unparsable URI: keep matching its permissions exactly
                continue
        return databases

    def _catalogs_equal(
        self,
        database: "Database",
        catalog: str | None,
        other: str | None,
    ) -> bool:
        """
        Compare two catalog names of a database, ignoring case when the engine's
        catalog names are case-insensitive.
        """
        if catalog == other:
            return True
        return bool(
            catalog
            and other
            and database.db_engine_spec.case_insensitive_catalogs
            and catalog.upper() == other.upper()
        )

    def can_access_all_queries(self) -> bool:
        """
        Return True if the user can access all SQL Lab queries, False otherwise.

        :returns: Whether the user can access all queries
        """

        return self.can_access("all_query_access", "all_query_access")

    def can_access_all_datasources(self) -> bool:
        """
        Return True if the user can access all the datasources, False otherwise.

        :returns: Whether the user can access all the datasources
        """

        return self.can_access_all_databases() or self.can_access(
            "all_datasource_access", "all_datasource_access"
        )

    def can_access_all_databases(self) -> bool:
        """
        Return True if the user can access all the databases, False otherwise.

        :returns: Whether the user can access all the databases
        """
        return self.can_access("all_database_access", "all_database_access")

    def can_view_all_published_dashboards(self) -> bool:
        """
        Return True if the user can view all published dashboards, False otherwise.

        :returns: Whether the user can view all published dashboards
        """
        return self.can_access(
            "all_published_dashboards_view", "all_published_dashboards_view"
        )

    def can_view_all_dashboards(self) -> bool:
        """
        Return True if the user can view all dashboards, including drafts,
        False otherwise.

        :returns: Whether the user can view all dashboards
        """
        return self.can_access("all_dashboards_view", "all_dashboards_view")

    def can_view_all_charts(self) -> bool:
        """
        Return True if the user can access all the charts, False otherwise.

        :returns: Whether the user can access all the charts
        """
        return self.can_access("all_charts_view", "all_charts_view")

    def can_access_database(self, database: "Database") -> bool:
        """
        Return True if the user can access the specified database, False otherwise.

        :param database: The database
        :returns: Whether the user can access the database
        """

        return (
            self.can_access_all_datasources()
            or self.can_access_all_databases()
            or self.can_access("database_access", database.perm)
        )

    def can_access_catalog(self, database: "Database", catalog: str) -> bool:
        """
        Return if the user can access the specified catalog.
        """
        catalog_perm = self.get_catalog_perm(database.database_name, catalog)
        return bool(
            self.can_access_all_datasources()
            or self.can_access_database(database)
            or (
                catalog_perm
                and self.can_access_catalog_scoped(
                    database,
                    "catalog_access",
                    catalog_perm,
                )
            )
        )

    def can_access_schema(self, datasource: "BaseDatasource | Explorable") -> bool:
        """
        Return True if the user can access the schema associated with specified
        datasource, False otherwise.

        For SQL datasources and Query-like explorables: Checks database → catalog
        → schema hierarchy.  For other explorables: Only checks
        all_datasources permission.

        :param datasource: The datasource
        :returns: Whether the user can access the datasource's schema
        """
        from superset.connectors.sqla.models import BaseDatasource

        # Admin/superuser override
        if self.can_access_all_datasources():
            return True

        # SQL-specific hierarchy checks.
        # BaseDatasource always has database, catalog, and schema_perm.
        # Explorable implementations (e.g. Query) may also carry these
        # attributes — the isinstance gate below was introduced in the 6.1.0
        # Explorable refactor and accidentally excluded Query, which is not a
        # BaseDatasource but does expose the same hierarchy.
        if isinstance(datasource, BaseDatasource) or (
            getattr(datasource, "database", None) is not None
            and hasattr(datasource, "schema_perm")
        ):
            database = cast("Database", getattr(datasource, "database", None))
            # Database-level access grants all schemas
            if self.can_access_database(database):
                return True

            # Catalog-level access grants all schemas in catalog
            if (
                hasattr(datasource, "catalog")
                and datasource.catalog
                and self.can_access_catalog(database, datasource.catalog)
            ):
                return True

            # Schema-level permission (SQL only)
            if self.can_access_catalog_scoped(
                database,
                "schema_access",
                datasource.schema_perm or "",
            ):
                return True

        # Non-SQL explorables don't have schema hierarchy
        return False

    def _semantic_layer_grant_allows(
        self, datasource: "BaseDatasource | Explorable"
    ) -> bool:
        """True when a grant on a semantic view's parent layer covers it.

        A ``datasource_access`` grant on a semantic layer covers every view
        under it — the data path enforces this in
        ``SemanticView.raise_for_access``; object authorization mirrors the
        same fallback. Only a ``SemanticView`` is ever consulted:
        the isinstance guard (rather than attribute sniffing) keeps
        mock-shaped or future ``semantic_layer``-bearing datasources from
        reaching the permission lookup, and a view with no layer or layer
        perm returns False, matching the data path's ``if layer_perm and …``
        guard.
        """
        # pylint: disable=import-outside-toplevel
        from superset.semantic_layers.models import SemanticView

        if not isinstance(datasource, SemanticView):
            return False
        layer_perm: str | None = getattr(datasource.semantic_layer, "perm", None)
        if not layer_perm:
            return False
        return self.can_access("datasource_access", layer_perm)

    def can_access_datasource(self, datasource: "BaseDatasource") -> bool:
        """
        Return True if the user can access the specified datasource, False otherwise.

        :param datasource: The datasource
        :returns: Whether the user can access the datasource
        """

        try:
            self.raise_for_access(datasource=datasource)
        except SupersetSecurityException:
            return False

        return True

    def can_drill_dataset_via_dashboard_access(
        self, datasource: "BaseDatasource | Explorable", dashboard: "Dashboard"
    ) -> bool:
        """
        Return True if an embedded user or viewer (in promiscuous mode) can
        drill a dashboard member datasource via dashboard access.
        """
        from superset import is_feature_enabled

        if self.is_guest_user():
            # An embedded guest reaches a dashboard member datasource through
            # its guest token, so honour the token's dataset scope here the
            # same way the chart-data path does. Restrict to table members
            # whose id the token's ``datasets`` allowlist permits; the
            # allowlist lives in dataset-id space, so non-table members fail
            # closed. Guests are kept to this branch rather than falling
            # through to the broader dashboard-viewer path below.
            return bool(
                is_feature_enabled("EMBEDDED_SUPERSET")
                and self.has_guest_access(dashboard)
                and dashboard.has_member_datasource(datasource)
                and getattr(datasource, "type", None) == DatasourceType.TABLE
                and self._guest_token_allows_dataset(getattr(datasource, "id", None))
            )

        if self.has_promiscuous_dashboard_access(
            dashboard
        ) and dashboard.has_member_datasource(datasource):
            return True

        return False

    def _validate_child_in_parent_multilayer(
        self, child_slice_id: int, parent_slice: "Slice"
    ) -> bool:
        """
        Validate that a child slice ID is actually configured in the parent
        multi-layer chart's deck_slices configuration.

        This prevents attackers from forging a parent_slice_id to gain
        unauthorized access to arbitrary charts.
        """
        try:
            # Parse the parent chart's configuration
            parent_form_data = json.loads(parent_slice.params or "{}")

            # Check if this is actually a multi-layer deck.gl chart
            if parent_form_data.get("viz_type") != "deck_multi":
                return False

            # Get the configured child slices
            deck_slices = parent_form_data.get("deck_slices", [])

            # Validate the child is in the parent's configuration
            return child_slice_id in deck_slices
        except (json.JSONDecodeError, TypeError):
            return False

    def has_drill_access(
        self,
        form_data: dict[str, Any],
        dashboard: "Dashboard",
        datasource: "BaseDatasource | Explorable",
        query_context: Optional["QueryContext"] = None,
    ) -> bool:
        """
        Return True if the form_data is performing a supported drill operation
        (Drill to Detail or Drill By), False otherwise.

        :param form_data: The form_data included in the request.
        :param dashboard: The dashboard the user is drilling from.
        :param datasource: The datasource being queried
        :param query_context: The query context of the request, if any
        :returns: Whether the user has drill access.
        """

        from superset.models.slice import Slice

        # Drill to Detail: no slice/chart context, dataset must belong to the
        # dashboard, and the caller needs the same ``can_samples`` permission
        # on ``Datasource`` that ``/datasource/samples`` enforces
        # (``Datasource.samples`` in ``superset/views/datasource/views.py``).
        # Embedded dashboard display controls use this path too, for column
        # and time grain options only. A guest request whose every query is
        # typed that way and selects nothing
        # (``QueryObject.is_datasource_metadata_request``) keeps the
        # dashboard-membership check alone; without a query context the
        # permission is required.
        # Queries are read for guests only: non-guest callers are authorized
        # from the datasource and form data alone (see the chart-data
        # semantic preflight in ``QueryContextFactory.create``), so a
        # non-guest viewer who reaches the dataset only through the dashboard
        # needs ``can_samples`` for these option lookups as well.
        if (
            form_data.get("slice_id") is None
            and form_data.get("chart_id") is None
            and dashboard.has_member_datasource(datasource)
            and (
                self.can_access("can_samples", "Datasource")
                or (self.is_guest_user() and _datasource_metadata_only(query_context))
            )
        ):
            return True

        # Drill By: slice_id is 0 (sentinel), chart_id identifies the source chart,
        # and the requested groupby columns must be drillable
        return bool(
            form_data.get("slice_id") == 0
            and (chart_id := form_data.get("chart_id"))
            and (
                slc := self.session.query(Slice)
                .filter(Slice.id == chart_id)
                .one_or_none()
            )
            and slc in dashboard.slices
            and _datasource_matches(datasource, slc.datasource_id, slc.datasource_type)
            and (dimensions := form_data.get("groupby"))
            and datasource.has_drill_by_columns(dimensions)
        )

    def can_access_dashboard(self, dashboard: "Dashboard") -> bool:
        """
        Return True if the user can access the specified dashboard, False otherwise.

        :param dashboard: The dashboard
        :returns: Whether the user can access the dashboard
        """

        try:
            self.raise_for_access(dashboard=dashboard)
        except SupersetSecurityException:
            return False

        return True

    def can_access_chart(self, chart: "Slice") -> bool:
        """
        Return True if the user can access the specified chart, False otherwise.
        :param chart: The chart
        :return: Whether the user can access the chart
        """
        try:
            self.raise_for_access(chart=chart)
        except SupersetSecurityException:
            return False

        return True

    def can_access_dashboard_chart_labels(
        self,
        dashboard: "Dashboard",
        chart: "Slice",
        *,
        guest_dashboard_access: bool | None = None,
        datasource_access: bool | None = None,
    ) -> bool:
        """Authorize a member chart's configured display labels.

        Guests must hold a grant for this exact dashboard and satisfy their
        token's dataset allowlist. With the built-in chart checks these imply
        the embedded-chart grant, avoiding per-chart metadata queries. Existing
        custom chart-access overrides still run and may restrict that grant.
        For non-guests without datasource access, the built-in chart checks
        need only the chart's prefetched editors and viewers. Custom checks and
        configured access bypasses retain the full chart authorization path.

        Semantic-view charts are authorized for guests only, and only while the
        guest could query the view (see ``_guest_may_query_semantic_chart``). A
        non-guest reaching this check holds no grant to query the view; a
        promiscuous dashboard viewer is given datasource access by the endpoint
        and gets the full verbose map instead. Callers must still limit the
        labels to ``guest_queryable_chart_members``.

        :param dashboard: The dashboard whose member chart supplies the labels
        :param chart: A member chart on its matching dataset or semantic view
        :param guest_dashboard_access: Request-local result of has_guest_access;
            callers may supply it to reuse the same dashboard decision
        :param datasource_access: Request-local result of can_access_datasource
            for this chart's dataset; False avoids repeating a failed check
        :returns: Whether the caller may receive the chart's display labels
        """
        is_table: bool = chart.datasource_type == DatasourceType.TABLE
        is_semantic: bool = chart.datasource_type == DatasourceType.SEMANTIC_VIEW
        if not (is_table or is_semantic) or chart not in dashboard.slices:
            return False

        stock_chart_access = (
            getattr(self.can_access_chart, "__func__", None) is STOCK_CAN_ACCESS_CHART
            and getattr(self.raise_for_access, "__func__", None)
            is STOCK_RAISE_FOR_ACCESS
        )
        if not self.is_guest_user():
            if is_semantic:
                return False
            if (
                datasource_access is False
                and stock_chart_access
                and not current_app.config.get("EXTRA_RAISE_FOR_ACCESS_BYPASS")
            ):
                return (
                    self.is_admin()
                    or self.is_editor(chart)
                    or (bool(chart.viewers) and self.is_viewer(chart))
                )
            return self.can_access_chart(chart)

        if guest_dashboard_access is None:
            guest_dashboard_access = self.has_guest_access(dashboard)
        if not guest_dashboard_access or not (
            self._guest_may_query_semantic_chart(chart)
            if is_semantic
            else self._guest_token_allows_dataset(chart.datasource_id)
        ):
            return False

        if stock_chart_access:
            return True
        return self.can_access_chart(chart)

    def _guest_may_query_semantic_chart(self, chart: "Slice") -> bool:
        """Whether a guest's token and row rules let it query ``chart``'s view.

        A token with a dataset allowlist (dataset-id space) cannot reach a
        semantic chart, and a guest row rule on the view makes semantic queries
        refuse (``raise_for_unsupported_guest_rls``).
        """
        if self._guest_token_has_dataset_allowlist():
            return False
        view: "BaseDatasource | Explorable | None" = chart.resolved_datasource
        return view is not None and not self.get_guest_rls_filters(view)

    @staticmethod
    def guest_queryable_chart_members(
        chart: "Slice",
    ) -> tuple[set[str], set[str]]:
        """Return the column and metric member names a guest may request.

        Mirrors ``_columns_metrics_modified``, never exceeding it: the guest
        chart-data check admits columns saved under the column params, metrics
        saved under the metric params, and the list-valued columns/group-bys
        and metrics of the chart's stored query context, each in its own role.
        A label for any other name, or for a name in the other role, would
        describe a member the guest cannot query. Only values the check admits
        as a plain member name count (see ``_column_member_name``): stored
        params are compared without ``BASE_AXIS`` collapsing, so a saved dict
        names nothing here, while stored query values are collapsed, as the
        check does. A stored query context that does not parse or has an
        unexpected shape, including a set ``columns``/``groupby``/``metrics``
        that is not a list, admits nothing (see ``_stored_guest_queries``).

        :param chart: A saved chart
        :returns: Requestable column names, then requestable metric names
        """
        stored_queries: list[dict[str, Any]] | None = _stored_guest_queries(chart)
        if stored_queries is None:
            return set(), set()
        is_tree_mode: bool = _is_tree_mode_chart(chart)
        params: dict[str, Any] = chart.params_dict

        def listed(query: dict[str, Any], key: str) -> list[Any]:
            value: Any = query.get(key)
            return value if isinstance(value, list) else []

        columns: set[str] = {
            name
            for key in _STORED_COLUMN_PARAMS
            + (("tree_columns",) if is_tree_mode else ())
            for item in _ensure_list(params.get(key))
            if (name := _column_member_name(item, collapse_base_axis=False))
        }
        columns.update(
            name
            for query in stored_queries
            for key in ("columns", "groupby")
            for item in listed(query, key)
            if (name := _column_member_name(item, collapse_base_axis=True))
        )
        metrics: set[str] = {
            item
            for key in _STORED_METRIC_PARAMS
            + (("tree_metrics",) if is_tree_mode else ())
            for item in _ensure_list(params.get(key))
            if isinstance(item, str)
        }
        metrics.update(
            item
            for query in stored_queries
            for item in listed(query, "metrics")
            if isinstance(item, str)
        )
        # Keep only names the real guest check admits for a request naming
        # just that member, so any stored state that makes it refuse or fail
        # withholds the label too.
        return (
            {name for name in columns if _guest_check_admits(chart, column=name)},
            {name for name in metrics if _guest_check_admits(chart, metric=name)},
        )

    def get_dashboard_access_error_object(  # pylint: disable=invalid-name
        self,
        dashboard: "Dashboard",  # pylint: disable=unused-argument
    ) -> SupersetError:
        """
        Return the error object for the denied Superset dashboard.

        :param dashboard: The denied Superset dashboard
        :returns: The error object
        """

        return SupersetError(
            error_type=SupersetErrorType.DASHBOARD_SECURITY_ACCESS_ERROR,
            message="You don't have access to this dashboard.",
            level=ErrorLevel.WARNING,
        )

    def get_chart_access_error_object(
        self,
        dashboard: "Dashboard",  # pylint: disable=unused-argument
    ) -> SupersetError:
        """
        Return the error object for the denied Superset dashboard.

        :param dashboard: The denied Superset dashboard
        :returns: The error object
        """

        return SupersetError(
            error_type=SupersetErrorType.CHART_SECURITY_ACCESS_ERROR,
            message="You don't have access to this chart.",
            level=ErrorLevel.WARNING,
        )

    @staticmethod
    def get_datasource_access_error_msg(
        datasource: "BaseDatasource | Explorable",
    ) -> str:
        """
        Return the error message for the denied Superset datasource.

        :param datasource: The denied Superset datasource
        :returns: The error message
        """

        return _("You do not have permission to access this datasource")

    @staticmethod
    def get_datasource_access_link(
        datasource: "BaseDatasource | Explorable",
    ) -> Optional[str]:
        """
        Return the link for the denied Superset datasource.

        The configured ``PERMISSION_INSTRUCTIONS_LINK`` may template the denied
        datasource's id (and the current username) into the access URL.
        The datasource name is intentionally omitted to prevent disclosure.

        :param datasource: The denied Superset datasource
        :returns: The access URL
        """

        return _render_permission_instructions_link(
            datasource_id=str(datasource.id),
            # datasource_name intentionally omitted to prevent name disclosure
        )

    def get_datasource_access_error_object(  # pylint: disable=invalid-name
        self, datasource: "BaseDatasource | Explorable"
    ) -> SupersetError:
        """
        Return the error object for the denied Superset datasource.

        :param datasource: The denied Superset datasource
        :returns: The error object
        """
        return SupersetError(
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            message=self.get_datasource_access_error_msg(datasource),
            level=ErrorLevel.WARNING,
            extra={
                "link": self.get_datasource_access_link(datasource),
                # is_access_denial lets the frontend show the "Request access"
                # UI without receiving the dataset name.
                "is_access_denial": True,
                "datasource": datasource.id,
                # Legacy placeholder for frontends built before is_access_denial
                # existed: satisfies their truthy check on datasource_name so
                # the request-access UI still renders during a rolling deploy,
                # without ever carrying the real name.
                "datasource_name": _("a dataset"),
                # Owner display names give the viewer someone to contact for
                # access; sorted for a deterministic payload.
                "owners": sorted(
                    str(owner) for owner in getattr(datasource, "owners", []) or []
                ),
            },
        )

    def get_table_access_error_msg(self, tables: set["Table"]) -> str:
        """
        Return the error message for the denied SQL tables.

        :param tables: The set of denied SQL tables
        :returns: The error message
        """

        quoted_tables = [f'"{table}"' for table in tables]
        return _(
            "You need access to the following tables: %(tables)s, "
            "'all_database_access' or 'all_datasource_access' permission"
        ) % {
            "tables": ",".join(quoted_tables),
        }

    def get_table_access_error_object(self, tables: set["Table"]) -> SupersetError:
        """
        Return the error object for the denied SQL tables.

        :param tables: The set of denied SQL tables
        :returns: The error object
        """
        return SupersetError(
            error_type=SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR,
            message=self.get_table_access_error_msg(tables),
            level=ErrorLevel.WARNING,
            extra={
                "link": self.get_table_access_link(tables),
                "tables": [str(table) for table in tables],
            },
        )

    def get_table_access_link(self, tables: set["Table"]) -> Optional[str]:
        """
        Return the access link for the denied SQL tables.

        The configured ``PERMISSION_INSTRUCTIONS_LINK`` may template the denied
        table names (and the current username) into the access URL.

        :param tables: The set of denied SQL tables
        :returns: The access URL
        """

        # Build display names from the raw parts: Table.__str__ URL-encodes
        # each segment, and the renderer encodes the whole value again, so
        # using it here would double-encode. Sorted for deterministic links.
        return _render_permission_instructions_link(
            table_names=",".join(
                sorted(
                    ".".join(
                        part
                        for part in (table.catalog, table.schema, table.table)
                        if part
                    )
                    for table in tables
                )
            ),
        )

    def get_user_datasources(self) -> list["BaseDatasource"]:
        """
        Collect datasources which the user has explicit permissions to.

        :returns: The list of datasources
        """

        user_datasources = set()

        # pylint: disable=import-outside-toplevel
        from superset.connectors.sqla.models import SqlaTable

        user_datasources.update(
            self.session.query(SqlaTable)
            .filter(get_dataset_access_filters(SqlaTable))
            .all()
        )

        # group all datasources by database
        all_datasources = SqlaTable.get_all_datasources()
        datasources_by_database: dict["Database", set["SqlaTable"]] = defaultdict(set)
        for datasource in all_datasources:
            datasources_by_database[datasource.database].add(datasource)

        # add datasources with implicit permission (eg, database access)
        for database, datasources in datasources_by_database.items():
            if self.can_access_database(database):
                user_datasources.update(datasources)

        return list(user_datasources)

    def can_access_table(self, database: "Database", table: "Table") -> bool:
        """
        Return True if the user can access the SQL table, False otherwise.

        :param database: The SQL database
        :param table: The SQL table
        :returns: Whether the user can access the SQL table
        """

        try:
            self.raise_for_access(database=database, table=table)
        except SupersetSecurityException:
            return False

        return True

    def user_view_menu_names(self, permission_name: str) -> set[str]:
        """
        Return the names of the view menus the user holds ``permission_name`` on.

        Catalog and schema permissions on engines with case-insensitive catalog
        names are returned with the catalog in every spelling Superset uses for
        it (as listed, upper and lower case, and as the default catalog), so
        callers that match them against stored names, eg, the ``schema_perm`` of
        datasets, find them regardless of the case.
        """
        view_menu_names = self._get_user_view_menu_names(permission_name)
        if permission_name in CATALOG_SCOPED_PERMISSIONS:
            return self._add_catalog_case_variants(permission_name, view_menu_names)
        return view_menu_names

    def _add_catalog_case_variants(
        self,
        permission_name: str,
        view_menu_names: set[str],
    ) -> set[str]:
        """
        Add the other spellings of the catalog to the catalog/schema permissions of
        databases whose engine has case-insensitive catalog names.
        """
        parsed = {
            name: perm
            for name in view_menu_names
            if (perm := self._parse_catalog_scoped_perm(permission_name, name))
        }
        databases = self._get_case_insensitive_catalog_databases(
            {database_name for database_name, _, _ in parsed.values()}
        )
        if not databases:
            return view_menu_names

        expanded = set(view_menu_names)
        for database_name, catalog, schema in parsed.values():
            if database_name not in databases:
                continue
            spellings = {catalog.upper(), catalog.lower()}
            default_catalog = databases[database_name].get_default_catalog()
            if default_catalog and default_catalog.upper() == catalog.upper():
                spellings.add(default_catalog)
            for spelling in spellings:
                if schema is None:
                    expanded.add(f"[{database_name}].[{spelling}]")
                else:
                    expanded.add(f"[{database_name}].[{spelling}].[{schema}]")
        return expanded

    def _get_user_view_menu_names(self, permission_name: str) -> set[str]:
        base_query = (
            self.session.query(self.viewmenu_model.name)
            .join(self.permissionview_model)
            .join(self.permission_model)
            .join(assoc_permissionview_role)
            .join(self.role_model)
        )

        # Guest users (embedded dashboards) have is_anonymous=False but no
        # database identity, so querying by user_id returns nothing. Instead,
        # resolve permissions directly from the roles attached to the guest
        # token (typically the Public role).
        if self.is_guest_user():
            role_ids = [
                role.id for role in g.user.roles if role and role.id is not None
            ]
            if not role_ids:
                return set()
            view_menu_names = (
                base_query.filter(self.role_model.id.in_(role_ids)).filter(
                    self.permission_model.name == permission_name
                )
            ).all()
            return {s.name for s in view_menu_names}

        if not g.user.is_anonymous:
            user_id = get_user_id()

            # The user's effective roles: granted directly, or via a group.
            #
            # Filtering on this (small) set of role ids rather than on an OR of
            # two correlated EXISTS lets the planner drive the join from
            # ab_permission_view_role(role_id). With the EXISTS form the
            # permission name is trapped inside both branches of the OR, so it
            # cannot restrict the join, and the whole of
            # ab_permission_view_role is scanned and filtered on every call.
            # The cost then scales with the total number of permissions on the
            # instance instead of with the number of roles the user holds.
            user_role_ids = (
                select(assoc_user_role.c.role_id)
                .where(assoc_user_role.c.user_id == user_id)
                .union(
                    select(assoc_group_role.c.role_id)
                    .select_from(
                        assoc_user_group.join(
                            assoc_group_role,
                            assoc_group_role.c.group_id == assoc_user_group.c.group_id,
                        )
                    )
                    .where(assoc_user_group.c.user_id == user_id)
                )
            )

            view_menu_names = (
                base_query.filter(self.permission_model.name == permission_name).filter(
                    self.role_model.id.in_(user_role_ids)
                )
            ).all()
            return {s.name for s in view_menu_names}

        # Properly treat anonymous user
        if public_role := self.get_public_role():
            # filter by public role
            view_menu_names = (
                base_query.filter(self.role_model.id == public_role.id).filter(
                    self.permission_model.name == permission_name
                )
            ).all()
            return {s.name for s in view_menu_names}
        return set()

    def get_accessible_databases(self) -> list[int]:
        """
        Return the list of databases accessible by the user.

        :return: The list of accessible Databases
        """
        perms = self.user_view_menu_names("database_access")
        return [
            int(match.group("id"))
            for perm in perms
            if (match := DATABASE_PERM_REGEX.match(perm))
        ]

    def get_schemas_accessible_by_user(
        self,
        database: "Database",
        catalog: Optional[str],
        schemas: AbstractSet[str] | list[str],
        hierarchical: bool = True,
    ) -> set[str]:
        """
        Returned a filtered list of the schemas accessible by the user.

        If not catalog is specified, the default catalog is used.

        :param database: The SQL database
        :param catalog: An optional database catalog
        :param schemas: The candidate schemas
        :param hierarchical: Whether to check using the hierarchical permission logic
        :returns: The set of accessible database schemas
        """

        # pylint: disable=import-outside-toplevel
        from superset.connectors.sqla.models import SqlaTable

        # Candidate names may come from cached metadata calls (eg,
        # ``Database.get_all_schema_names``) whose values can be deserialized
        # as lists rather than sets depending on the cache serializer, so
        # normalize before applying set operations.
        schemas = set(schemas)

        default_catalog = database.get_default_catalog()
        catalog = catalog or default_catalog

        if hierarchical and (
            self.can_access_database(database)
            or (catalog and self.can_access_catalog(database, catalog))
        ):
            return schemas

        # schema_access
        accessible_schemas: set[str] = set()
        schema_access = self.user_view_menu_names("schema_access")
        default_schema = database.get_default_schema(default_catalog)

        for perm in schema_access:
            parts = _split_perm(perm)

            if parts[0] != database.database_name:
                continue

            # [database].[schema] matches when no catalog is specified, or when the user
            # specifies the default catalog
            if len(parts) == 2 and (
                catalog is None
                or self._catalogs_equal(database, catalog, default_catalog)
            ):
                accessible_schemas.add(parts[1])

            # [database].[catalog].[schema] matches when the catalog is equal to the
            # requested catalog or, when no catalog specified, it's equal to the default
            # catalog.
            elif len(parts) == 3 and self._catalogs_equal(database, parts[1], catalog):
                accessible_schemas.add(parts[2])

        # datasource_access
        if perms := self.user_view_menu_names("datasource_access"):
            tables = (
                self.session.query(SqlaTable.schema)
                .filter(SqlaTable.database_id == database.id)
                .filter(or_(SqlaTable.perm.in_(perms)))  # type: ignore[union-attr]
                .distinct()
            )
            accessible_schemas.update(
                {
                    table.schema or default_schema  # type: ignore
                    for table in tables
                    if (table.schema or default_schema)
                }
            )

        return schemas & accessible_schemas

    def get_catalogs_accessible_by_user(
        self,
        database: "Database",
        catalogs: AbstractSet[str] | list[str],
        hierarchical: bool = True,
    ) -> set[str]:
        """
        Returned a filtered list of the catalogs accessible by the user.

        :param database: The SQL database
        :param catalogs: The candidate catalogs
        :param hierarchical: Whether to check using the hierarchical permission logic
        :returns: The set of accessible database catalogs
        """
        # pylint: disable=import-outside-toplevel
        from superset.connectors.sqla.models import SqlaTable

        # Candidate names may come from cached metadata calls (eg,
        # ``Database.get_all_catalog_names``) whose values can be deserialized
        # as lists rather than sets depending on the cache serializer, so
        # normalize before applying set operations.
        catalogs = set(catalogs)

        if hierarchical and self.can_access_database(database):
            return catalogs

        # catalog access
        accessible_catalogs: set[str] = set()
        catalog_access = self.user_view_menu_names("catalog_access")
        default_catalog = database.get_default_catalog()

        for perm in catalog_access:
            parts = _split_perm(perm)
            if parts[0] == database.database_name:
                accessible_catalogs.add(parts[1])

        # schema access
        schema_access = self.user_view_menu_names("schema_access")
        for perm in schema_access:
            parts = _split_perm(perm)

            if parts[0] != database.database_name:
                continue
            if len(parts) == 2 and default_catalog:
                accessible_catalogs.add(default_catalog)
            elif len(parts) == 3:
                accessible_catalogs.add(parts[1])

        # datasource_access
        if perms := self.user_view_menu_names("datasource_access"):
            tables = (
                self.session.query(SqlaTable.catalog)
                .filter(SqlaTable.database_id == database.id)
                .filter(or_(SqlaTable.perm.in_(perms)))  # type: ignore[union-attr]
                .distinct()
            )
            accessible_catalogs.update(
                {
                    table.catalog or default_catalog  # type: ignore
                    for table in tables
                    if (table.catalog or default_catalog)
                }
            )

        if database.db_engine_spec.case_insensitive_catalogs:
            # the candidates come from the catalog listing, while the default
            # catalog and the catalog of datasets can be spelled in another case
            accessible = {catalog.upper() for catalog in accessible_catalogs}
            return {catalog for catalog in catalogs if catalog.upper() in accessible}

        return catalogs & accessible_catalogs

    def get_datasources_accessible_by_user(  # pylint: disable=invalid-name
        self,
        database: "Database",
        datasource_names: list[DatasourceName],
        catalog: Optional[str] = None,
        schema: Optional[str] = None,
    ) -> list[DatasourceName]:
        """
        Filter list of SQL tables to the ones accessible by the user.

        When catalog and/or schema are specified, it's assumed that all datasources in
        `datasource_names` are in the given catalog/schema.

        :param database: The SQL database
        :param datasource_names: The list of eligible SQL tables w/ schema
        :param catalog: The fallback SQL catalog if not present in the table name
        :param schema: The fallback SQL schema if not present in the table name
        :returns: The list of accessible SQL tables w/ schema
        """
        # pylint: disable=import-outside-toplevel
        from superset.connectors.sqla.models import SqlaTable

        if self.can_access_database(database):
            return datasource_names

        catalog = catalog or database.get_default_catalog()
        if catalog:
            catalog_perm = self.get_catalog_perm(database.database_name, catalog)
            if catalog_perm and self.can_access_catalog_scoped(
                database,
                "catalog_access",
                catalog_perm,
            ):
                return datasource_names

        if schema:
            schema_perm = self.get_schema_perm(
                database.database_name,
                catalog,
                schema,
            )
            if schema_perm and self.can_access_catalog_scoped(
                database,
                "schema_access",
                schema_perm,
            ):
                return datasource_names

        user_perms = self.user_view_menu_names("datasource_access")
        catalog_perms = self.user_view_menu_names("catalog_access")
        schema_perms = self.user_view_menu_names("schema_access")
        user_datasources = {
            DatasourceName(table.table_name, table.schema, table.catalog)
            for table in SqlaTable.query_datasources_by_permissions(
                database,
                user_perms,
                catalog_perms,
                schema_perms,
            )
        }

        return [
            datasource
            for datasource in datasource_names
            if datasource in user_datasources
        ]

    def merge_perm(self, permission_name: str, view_menu_name: str) -> None:
        """
        Add the FAB permission/view-menu.

        :param permission_name: The FAB permission name
        :param view_menu_name: The FAB view-menu name
        :see: SecurityManager.add_permission_view_menu
        """

        logger.warning(
            "This method 'merge_perm' is deprecated use add_permission_view_menu"
        )
        self.add_permission_view_menu(permission_name, view_menu_name)

    def _is_user_defined_permission(self, perm: Model) -> bool:
        """
        Return True if the FAB permission is user defined, False otherwise.

        :param perm: The FAB permission
        :returns: Whether the FAB permission is user defined
        """

        return perm.permission.name in self.OBJECT_SPEC_PERMISSIONS

    def create_custom_permissions(self) -> None:
        """
        Create custom FAB permissions.
        """
        from superset.websocket.permissions import (
            REALTIME_NOTIFICATION_PERMISSION,
            REALTIME_NOTIFICATION_RESOURCE,
        )

        self.add_permission_view_menu("all_datasource_access", "all_datasource_access")
        self.add_permission_view_menu("all_database_access", "all_database_access")
        self.add_permission_view_menu(
            "all_published_dashboards_view", "all_published_dashboards_view"
        )
        self.add_permission_view_menu("all_dashboards_view", "all_dashboards_view")
        self.add_permission_view_menu("all_charts_view", "all_charts_view")
        self.add_permission_view_menu("all_query_access", "all_query_access")
        self.add_permission_view_menu(
            REALTIME_NOTIFICATION_PERMISSION,
            REALTIME_NOTIFICATION_RESOURCE,
        )
        self.add_permission_view_menu("can_csv", "Superset")
        self.add_permission_view_menu("can_export_data", "Superset")
        self.add_permission_view_menu("can_export_image", "Superset")
        self.add_permission_view_menu("can_copy_clipboard", "Superset")
        self.add_permission_view_menu("can_share_dashboard", "Superset")
        self.add_permission_view_menu("can_share_chart", "Superset")
        self.add_permission_view_menu("can_sqllab", "Superset")
        self.add_permission_view_menu("can_view_query", "Dashboard")
        self.add_permission_view_menu("can_view_chart_as_table", "Dashboard")
        self.add_permission_view_menu("can_drill", "Dashboard")
        self.add_permission_view_menu("can_tag", "Chart")
        self.add_permission_view_menu("can_tag", "Dashboard")
        # FAB registers ApiKeyApi when FAB_API_KEY_ENABLED=True, using
        # @permission_name("revoke") for the DELETE endpoint. Create it
        # explicitly here so sync_role_definitions assigns it to Admin even
        # when create_missing_perms (called later in the same transaction) fails
        # due to unrelated schema gaps.
        if current_app.config.get("FAB_API_KEY_ENABLED", False):
            for perm in ("can_list", "can_create", "can_get", "can_revoke"):
                self.add_permission_view_menu(perm, "ApiKey")

    def create_missing_perms(self) -> None:
        """
        Creates missing FAB permissions for datasources, schemas and metrics.
        """

        # pylint: disable=import-outside-toplevel
        from superset.connectors.sqla.models import SqlaTable
        from superset.models import core as models

        logger.info("Fetching a set of all perms to lookup which ones are missing")
        all_pvs = {
            (pv.permission.name, pv.view_menu.name)
            for pv in self._get_all_pvms()
            if pv.permission and pv.view_menu
        }

        def merge_pv(view_menu: str, perm: Optional[str]) -> None:
            """Create permission view menu only if it doesn't exist"""
            if view_menu and perm and (view_menu, perm) not in all_pvs:
                self.add_permission_view_menu(view_menu, perm)

        logger.info("Creating missing datasource permissions.")
        for datasource in SqlaTable.get_all_datasources():
            merge_pv("datasource_access", datasource.get_perm())
            merge_pv("schema_access", datasource.get_schema_perm())
            merge_pv("catalog_access", datasource.get_catalog_perm())

        logger.info("Creating missing database permissions.")
        for database in self.session.query(models.Database).all():
            merge_pv("database_access", database.perm)

        logger.info("Creating missing semantic layer and view permissions.")
        self._create_missing_semantic_perms(all_pvs)

    def _create_missing_semantic_perms(
        self,
        existing_pvs: set[tuple[str, str]],
    ) -> None:
        """Backfill perm columns and create missing PVMs for semantic models."""
        from superset.models.helpers import (  # pylint: disable=import-outside-toplevel
            skip_visibility_filter,
        )
        from superset.semantic_layers.models import (  # pylint: disable=import-outside-toplevel
            SemanticLayer,
            SemanticView,
        )

        for layer in self.session.query(SemanticLayer).all():
            perm = layer.get_perm()
            if layer.perm != perm:
                layer.perm = perm
            if ("datasource_access", perm) not in existing_pvs:
                self.add_permission_view_menu("datasource_access", perm)

        # Archived views keep their permission, so restore brings it back.
        with skip_visibility_filter(self.session, SemanticView):
            views: list[SemanticView] = self.session.query(SemanticView).all()
        for view in views:
            perm = view.get_perm()
            if view.perm != perm:
                view.perm = perm
            if ("datasource_access", perm) not in existing_pvs:
                self.add_permission_view_menu("datasource_access", perm)

    def clean_perms(self) -> None:
        """
        Clean up the FAB faulty permissions.
        """

        logger.info("Cleaning faulty perms")
        pvms = self.session.query(PermissionView).filter(
            or_(
                PermissionView.permission  # pylint: disable=singleton-comparison
                == None,  # noqa: E711
                PermissionView.view_menu  # pylint: disable=singleton-comparison
                == None,  # noqa: E711
            )
        )
        if deleted_count := pvms.delete():
            logger.info("Deleted %i faulty permissions", deleted_count)

    @staticmethod
    def _is_legacy_password_pvm(pvm: PermissionView) -> bool:
        """
        Return whether a permission belongs to a legacy FAB password reset view
        or to one of the user-view launcher actions that redirected to it.

        Those views are never registered (see ``LEGACY_PASSWORD_VIEWS``), but an
        upgraded installation still carries their permission rows in the
        metadata database, and ``_get_all_pvms`` returns them. Excluding them
        here keeps ``sync_role_definitions`` from handing Admin (or any other
        role) a permission on a route that no longer exists. The rows
        themselves are left alone.
        """
        view_menu = pvm.view_menu.name
        permission = pvm.permission.name
        return view_menu in {view.__name__ for view in LEGACY_PASSWORD_VIEWS} or (
            view_menu == "UserDBModelView" and permission in LEGACY_PASSWORD_LAUNCHERS
        )

    def sync_role_definitions(self) -> None:
        """
        Initialize the Superset application with security roles and such.
        """

        logger.info("Syncing role definition")

        # Read the extension record afresh before classifying anything. It is
        # cached for the life of a process, and role sync here decides the
        # grants for every extension on the deployment -- including one that
        # a different process registered after this one took its copy. A
        # stale copy would not recognise that resource and would grant its
        # permissions to the stock roles.
        # Imported here for the cycle `_is_extension_owned_resource` notes.
        from superset.extensions.permissions import (  # pylint: disable=import-outside-toplevel
            refresh_recorded_resources,
        )

        refresh_recorded_resources()

        self.create_custom_permissions()

        pvms = [
            pvm for pvm in self._get_all_pvms() if not self._is_legacy_password_pvm(pvm)
        ]

        # Creating default roles
        self.set_role("Admin", self._is_admin_pvm, pvms)
        self.set_role("Alpha", self._is_alpha_pvm, pvms)
        self.set_role("Gamma", self._is_gamma_pvm, pvms)
        self.set_role("sql_lab", self._is_sql_lab_pvm, pvms)

        # Configure public role
        # If PUBLIC_ROLE_LIKE is "Public", use the built-in Public role with
        # sensible defaults for anonymous dashboard viewing.
        # If set to another role name (e.g., "Gamma"), copy permissions from that role.
        # If not set (None), the Public role remains empty (default/legacy behavior).
        public_role_like = get_conf()["PUBLIC_ROLE_LIKE"]
        if public_role_like == "Public":
            # Use the built-in Public role with minimal read-only permissions
            self.set_role("Public", self._is_public_pvm, pvms)
        elif public_role_like:
            # Copy permissions from another role (e.g., "Gamma") to Public
            self.copy_role(
                public_role_like,
                self.auth_role_public,
                merge=True,
            )
        self.create_missing_perms()
        self.clean_perms()
        self.check_guest_role_permissions()

    def get_admin_only_permissions(self, role: Role) -> list[str]:
        """
        Name the permissions on a role that role sync keeps for Admin alone.

        These are the permissions ``_is_admin_only`` classifies, minus the
        ones role sync hands out regardless: ``_is_accessible_to_all`` (to
        Alpha and Gamma) and ``_is_sql_lab_pvm`` (to ``sql_lab``). The rows
        role sync drops before it classifies any role
        (``_is_legacy_password_pvm``) are left out as well. The Admin
        role itself has none by this measure: holding them is what makes it
        Admin.

        :param role: The role to inspect
        :returns: Sorted "<permission> on <view menu>" names, empty for Admin
        """
        return self._name_admin_only_permissions(role.name, role.permissions)

    def _name_admin_only_permissions(
        self, role_name: str, pvms: Iterable[PermissionView]
    ) -> list[str]:
        """
        Classify a permission list as ``get_admin_only_permissions`` does.

        Takes the role name and the list apart from a ``Role`` so that a list
        which is about to be saved can be classified before it is.

        :param role_name: The name of the role the list belongs to
        :param pvms: The permission views to classify
        :returns: Sorted "<permission> on <view menu>" names, empty for Admin
        """
        if role_name == self.auth_role_admin:
            return []
        return sorted(
            f"{pvm.permission.name} on {pvm.view_menu.name}"
            for pvm in pvms
            if pvm.permission
            and pvm.view_menu
            and not self._is_legacy_password_pvm(pvm)
            and self._is_admin_only(pvm)
            and not self._is_accessible_to_all(pvm)
            and not self._is_sql_lab_pvm(pvm)
        )

    def check_guest_role_permissions(self) -> None:
        """
        Log a warning when the role embedded guests receive is Admin-equivalent.

        ``GUEST_ROLE_NAME`` is meant to name a role scoped for embedded
        viewers. Runs at the end of role sync, when the role's permissions are
        settled, and only when ``EMBEDDED_SUPERSET`` is on. It never changes
        the role or refuses to start.
        """
        from superset import is_feature_enabled

        if not is_feature_enabled("EMBEDDED_SUPERSET"):
            return
        guest_role_name = get_conf()["GUEST_ROLE_NAME"]
        admin_role_name = self.auth_role_admin
        if guest_role_name == admin_role_name:
            logger.warning(
                "GUEST_ROLE_NAME is set to the %s role, so every embedded "
                "guest receives all of its permissions. Point GUEST_ROLE_NAME "
                "at a role scoped for embedded viewers.",
                admin_role_name,
            )
            return
        role = self.find_role(guest_role_name)
        if not role:
            return
        if admin_only := self.get_admin_only_permissions(role):
            logger.warning(
                "GUEST_ROLE_NAME role %s holds %d permission(s) that role sync "
                "keeps for %s alone: %s. Every embedded guest receives them.",
                guest_role_name,
                len(admin_only),
                admin_role_name,
                _summarize_permissions(admin_only),
            )

    def _get_all_pvms(self) -> list[PermissionView]:
        """
        Gets list of all PVM
        """
        pvms = (
            self.session.query(self.permissionview_model)
            .options(
                joinedload(self.permissionview_model.permission),
                joinedload(self.permissionview_model.view_menu),
            )
            .all()
        )
        return [p for p in pvms if p.permission and p.view_menu]

    def _get_pvms_from_builtin_role(self, role_name: str) -> list[PermissionView]:
        """
        Gets a list of model PermissionView permissions inferred from a builtin role
        definition
        """
        role_from_permissions_names = self.builtin_roles.get(role_name, [])
        all_pvms = self.session.query(PermissionView).all()
        role_from_permissions = []
        for pvm_regex in role_from_permissions_names:
            view_name_regex = pvm_regex[0]
            permission_name_regex = pvm_regex[1]
            for pvm in all_pvms:
                if re.match(view_name_regex, pvm.view_menu.name) and re.match(
                    permission_name_regex, pvm.permission.name
                ):
                    if pvm not in role_from_permissions:
                        role_from_permissions.append(pvm)
        return role_from_permissions

    def find_roles_by_id(self, role_ids: list[int]) -> list[Role]:
        """
        Find a List of models by a list of ids, if defined applies `base_filter`
        """
        query = self.session.query(self.role_model).filter(
            self.role_model.id.in_(role_ids)
        )
        return query.all()

    def copy_role(
        self, role_from_name: str, role_to_name: str, merge: bool = True
    ) -> None:
        """
        Copies permissions from a role to another.

        Note: Supports regex defined builtin roles

        :param role_from_name: The FAB role name from where the permissions are taken
        :param role_to_name: The FAB role name from where the permissions are copied to
        :param merge: If merge is true, keep data access permissions
            if they already exist on the target role
        """

        logger.info("Copy/Merge %s to %s", role_from_name, role_to_name)
        # If it's a builtin role extract permissions from it
        if role_from_name in self.builtin_roles:
            role_from_permissions = self._get_pvms_from_builtin_role(role_from_name)
        else:
            role_from_permissions = list(self.find_role(role_from_name).permissions)
        role_to = self.add_role(role_to_name)
        # If merge, recover existing data access permissions
        if merge:
            for permission_view in role_to.permissions:
                if (
                    permission_view not in role_from_permissions
                    and permission_view.permission.name in self.data_access_permissions
                ):
                    role_from_permissions.append(permission_view)
        role_to.permissions = role_from_permissions

    def set_role(
        self,
        role_name: str,
        pvm_check: Callable[[PermissionView], bool],
        pvms: list[PermissionView],
    ) -> None:
        """
        Set the FAB permission/views for the role.

        :param role_name: The FAB role name
        :param pvm_check: The FAB permission/view check
        """

        logger.info("Syncing %s perms", role_name)
        role = self.add_role(role_name)
        role_pvms = [
            permission_view for permission_view in pvms if pvm_check(permission_view)
        ]
        role.permissions = role_pvms

    def _host_claims_resource(self, resource: str) -> bool:
        """Whether one of Superset's own views owns this FAB view menu.

        SIP-235 allows an extension to gate on a host permission -- its own
        example is `{classPermissionName: 'Dashboard'}` -- so an extension
        may legitimately register an API class carrying a host resource's
        name. Classifying that as the extension's would make the host's
        `Dashboard` admin-only and strip every Gamma and Alpha permission on
        it at the next `superset init`, which is worse than the leak the
        classification exists to close.

        Answered against the views actually registered with the app rather
        than a parallel registry, because the host's own REST APIs are
        registered with `appbuilder.add_api(...)` directly and never pass
        through the `@api` decorator, so a registry fed from that decorator
        would be empty in production and this guard would never fire. A view
        registered under an extension context carries
        `_api_metadata["is_extension"]`, which is what distinguishes the two
        here.
        """
        for view in getattr(self.appbuilder, "baseviews", []):
            if (getattr(view, "class_permission_name", None) or "") != resource:
                continue
            metadata = getattr(view, "_api_metadata", None) or {}
            if metadata.get("is_extension"):
                continue
            # Positive evidence, not merely the absence of the extension
            # marker. `_api_metadata` is set only by the `@api` decorator,
            # and an extension may register with `appbuilder.add_api(...)`
            # directly -- so "no metadata" meant "the host owns it", which
            # classified such an extension's own resource as the host's and
            # turned the whole classification off for it. Measured against a
            # real extension: `superset init` then widened its administrative
            # permission to Alpha and Gamma, the defect this exists to close.
            #
            # The host's own views live under `superset.`; an extension's
            # live in its own package. Flask-AppBuilder's built-ins --
            # `Menu`, `UserDBModelView` and the rest -- are the host's
            # surface too, and live under `flask_appbuilder.`; without them
            # an extension reusing one of those names would read as the
            # owner and strip the built-in's permissions from Gamma and
            # Alpha.
            if type(view).__module__.split(".", 1)[0] in {
                "superset",
                "flask_appbuilder",
            }:
                return True
        return False

    def _is_extension_owned_resource(self, resource: str) -> bool:
        """Whether an extension owns this FAB view menu and the host does not.

        The two questions are always asked together -- an extension claimed
        the name, and the host did not also claim it -- so they are asked in
        one place. SIP-235 lets an extension gate on a host permission, and
        a host resource must keep its stock grants.
        """
        # Imported here, not at module scope: `superset.extensions` pulls the
        # app's own extension objects and importing it from here at import
        # time closes a cycle. The same reason as `event_logger` elsewhere.
        from superset.extensions.permissions import (  # pylint: disable=import-outside-toplevel
            is_extension_resource,
        )

        return is_extension_resource(resource) and not self._host_claims_resource(
            resource
        )

    def _is_admin_only(self, pvm: PermissionView) -> bool:
        """
        Return True if the FAB permission/view is accessible to only Admin users,
        False otherwise.

        Note readonly operations on read only model views are allowed only for admins.

        :param pvm: The FAB permission/view
        :returns: Whether the FAB object is accessible to only Admin users
        """
        if (pvm.permission.name, pvm.view_menu.name) in self.ALPHA_ONLY_PMVS:
            return False
        if (
            pvm.view_menu.name in self.READ_ONLY_MODEL_VIEWS
            and pvm.permission.name not in self.READ_ONLY_PERMISSION
        ):
            return True
        if self._is_extension_owned_resource(pvm.view_menu.name):
            # A resource an extension registered. `_is_gamma_pvm` is a
            # denylist, so without this the next `superset init` hands every
            # permission on it to stock Gamma and Alpha -- and a page gated
            # on one quietly stops being gated. Recorded as the extension's
            # API class is registered rather than listed here, because
            # `ADMIN_ONLY_VIEW_MENUS` is a literal set an extension's
            # resource can never be added to.
            #
            # Admin alone until an operator grants it to a role of their own.
            # Role sync only rebuilds the built-in roles, so a grant to a
            # custom role survives.
            return True
        return (
            pvm.view_menu.name in self.ADMIN_ONLY_VIEW_MENUS
            or pvm.permission.name in self.ADMIN_ONLY_PERMISSIONS
        )

    def _is_alpha_only(self, pvm: PermissionView) -> bool:
        """
        Return True if the FAB permission/view is accessible to only Alpha users,
        False otherwise.

        :param pvm: The FAB permission/view
        :returns: Whether the FAB object is accessible to only Alpha users
        """

        if (
            pvm.view_menu.name in self.GAMMA_READ_ONLY_MODEL_VIEWS
            and pvm.permission.name not in self.READ_ONLY_PERMISSION
        ):
            return True
        if (pvm.permission.name, pvm.view_menu.name) in self.ALPHA_ONLY_PMVS:
            return True
        return (
            pvm.view_menu.name in self.ALPHA_ONLY_VIEW_MENUS
            or pvm.permission.name in self.ALPHA_ONLY_PERMISSIONS
        )

    def _is_accessible_to_all(self, pvm: PermissionView) -> bool:
        """
        Return True if the FAB permission/view is accessible to all, False
        otherwise.

        :param pvm: The FAB permission/view
        :returns: Whether the FAB object is accessible to all users
        """

        if pvm.permission.name not in self.ACCESSIBLE_PERMS:
            return False
        # An extension's resource is never accessible to all, whatever the
        # permission is called. Both `_is_alpha_pvm` and `_is_gamma_pvm` read
        # `not (... or self._is_admin_only(pvm) ...) or
        # self._is_accessible_to_all(pvm)`, so this is a trailing disjunct:
        # a permission it admits reaches Alpha and Gamma no matter what the
        # admin-only classification decided. `ACCESSIBLE_PERMS` names
        # permissions the host puts on its own user-facing views, so an
        # extension whose API class carries a method of the same name --
        # `can_userinfo`, `can_recent_activity` -- otherwise had that
        # permission on *its own* resource granted to every signed-in user,
        # which is the leak the classification exists to close.
        #
        # Host resources are unaffected: the question is only asked of
        # resources an extension registered and the host does not claim.
        return not self._is_extension_owned_resource(pvm.view_menu.name)

    def _is_admin_pvm(self, pvm: PermissionView) -> bool:
        """
        Return True if the FAB permission/view is Admin user related, False
        otherwise.

        :param pvm: The FAB permission/view
        :returns: Whether the FAB object is Admin related
        """

        return not self._is_user_defined_permission(pvm)

    def _is_alpha_pvm(self, pvm: PermissionView) -> bool:
        """
        Return True if the FAB permission/view is Alpha user related, False
        otherwise.

        :param pvm: The FAB permission/view
        :returns: Whether the FAB object is Alpha related
        """

        return not (
            self._is_user_defined_permission(pvm)
            or self._is_admin_only(pvm)
            or self._is_sql_lab_only(pvm)
        ) or self._is_accessible_to_all(pvm)

    def _is_gamma_pvm(self, pvm: PermissionView) -> bool:
        """
        Return True if the FAB permission/view is Gamma user related, False
        otherwise.

        :param pvm: The FAB permission/view
        :returns: Whether the FAB object is Gamma related
        """

        return not (
            self._is_user_defined_permission(pvm)
            or self._is_admin_only(pvm)
            or self._is_alpha_only(pvm)
            or self._is_sql_lab_only(pvm)
            or (pvm.permission.name, pvm.view_menu.name) in self.GAMMA_EXCLUDED_PVMS
        ) or self._is_accessible_to_all(pvm)

    def _is_sql_lab_only(self, pvm: PermissionView) -> bool:
        """
        Return True if the FAB permission/view is only SQL Lab related, False
        otherwise.

        :param pvm: The FAB permission/view
        :returns: Whether the FAB object is SQL Lab related
        """
        return (pvm.permission.name, pvm.view_menu.name) in self.SQLLAB_ONLY_PERMISSIONS

    def _is_sql_lab_pvm(self, pvm: PermissionView) -> bool:
        """
        Return True if the FAB permission/view is SQL Lab related, False
        otherwise.

        :param pvm: The FAB permission/view
        :returns: Whether the FAB object is SQL Lab related
        """
        return (
            self._is_sql_lab_only(pvm)
            or (pvm.permission.name, pvm.view_menu.name)
            in self.SQLLAB_EXTRA_PERMISSION_VIEWS
        )

    def _is_public_pvm(self, pvm: PermissionView) -> bool:
        """
        Return True if the FAB permission/view is appropriate for the Public role,
        False otherwise.

        The Public role is designed for anonymous/unauthenticated users who need
        to view dashboards. It provides minimal read-only access - more restrictive
        than Gamma - suitable for public-facing dashboard deployments.

        :param pvm: The FAB permission/view
        :returns: Whether the FAB object is appropriate for Public role
        """
        # Explicitly allow permissions in the PUBLIC_ROLE_PERMISSIONS set
        if (pvm.permission.name, pvm.view_menu.name) in self.PUBLIC_ROLE_PERMISSIONS:
            return True

        # Exclude any view menus in the excluded list
        if pvm.view_menu.name in self.PUBLIC_EXCLUDED_VIEW_MENUS:
            return False

        # Exclude user-defined permissions (datasource_access, schema_access, etc.)
        # These must be explicitly granted to the Public role
        if self._is_user_defined_permission(pvm):
            return False

        # Exclude all other permissions not explicitly allowed
        return False

    def database_after_insert(
        self,
        mapper: Mapper,
        connection: Connection,
        target: "Database",
    ) -> None:
        """
        Handles permissions when a database is created.
        Triggered by a SQLAlchemy after_insert event.

        We need to create:
         - The database PVM

        :param mapper: The SQLA mapper
        :param connection: The SQLA connection
        :param target: The changed database object
        :return:
        """
        self._insert_pvm_on_sqla_event(
            mapper, connection, "database_access", target.get_perm()
        )

    def database_after_delete(
        self,
        mapper: Mapper,
        connection: Connection,
        target: "Database",
    ) -> None:
        """
        Handles permissions update when a database is deleted.
        Triggered by a SQLAlchemy after_delete event.

        We need to delete:
         - The database PVM

        :param mapper: The SQLA mapper
        :param connection: The SQLA connection
        :param target: The changed database object
        :return:
        """
        self._delete_vm_database_access(
            mapper, connection, target.id, target.database_name
        )

    def database_after_update(
        self,
        mapper: Mapper,
        connection: Connection,
        target: "Database",
    ) -> None:
        """
        Handles all permissions update when a database is changed.
        Triggered by a SQLAlchemy after_update event.

        We need to update:
         - The database PVM
         - All datasets PVMs that reference the db, and it's local perm name
         - All datasets local schema perm that reference the db.
         - All charts local perm related with said datasets
         - All charts local schema perm related with said datasets

        :param mapper: The SQLA mapper
        :param connection: The SQLA connection
        :param target: The changed database object
        :return:
        """
        # Check if database name has changed
        state = inspect(target)
        history = state.get_history("database_name", True)
        if not history.has_changes() or not history.deleted:
            return

        old_database_name = history.deleted[0]
        # update database access permission
        self._update_vm_database_access(mapper, connection, old_database_name, target)
        # update datasource access
        self._update_vm_datasources_access(
            mapper, connection, old_database_name, target
        )
        self._sync_loaded_dataset_perms(connection, target)
        # Saved-query-backed charts carry the saved query's computed perm
        # strings as well (see ``saved_query_before_update``), and the dataset
        # walk above never reaches them: there is no PVM to rename, so rewrite
        # the chart rows directly.
        self._update_saved_query_chart_perms(connection, target)
        # Note schema permissions are updated at the API level
        # (database.commands.update). Since we need to fetch all existing schemas from
        # the db

    @staticmethod
    def _set_committed_perms(instance: Any, values: dict[str, Optional[str]]) -> None:
        """
        Record perm strings that a Core UPDATE wrote for an instance loaded in
        the session.

        The permission event hooks rewrite ``perm``, ``schema_perm`` and
        ``catalog_perm`` through the connection, so a loaded instance keeps
        the previous strings until it is expired. ``set_related_perm`` copies
        a chart's perm from its datasource instance, so a chart flushed later
        in the same transaction would write the previous strings back.

        An attribute that is not loaded reads the new value from the database
        anyway, and one with a pending change keeps that change.

        :param instance: The loaded datasource instance
        :param values: The written value of each perm column
        """
        state = inspect(instance)
        for key, value in values.items():
            if key in state.unloaded or state.attrs[key].history.has_changes():
                continue
            set_committed_value(instance, key, value)

    def _sync_loaded_dataset_perms(
        self,
        connection: Connection,
        target: "Database",
    ) -> None:
        """
        Refresh the ``perm`` of the database's datasets loaded in the session
        after a database rename rewrote it through the connection.

        :param connection: The SQLA connection
        :param target: The renamed database
        """
        from superset.connectors.sqla.models import (  # pylint: disable=import-outside-toplevel
            SqlaTable,
        )

        if not (session := object_session(target)):
            return
        loaded_ids = [
            key[1][0]
            for key in session.identity_map.keys()
            if issubclass(key[0], SqlaTable)
        ]
        if not loaded_ids:
            return
        sqlatable_table = SqlaTable.__table__  # pylint: disable=no-member
        rows = connection.execute(
            select(sqlatable_table.c.id, sqlatable_table.c.perm).where(
                sqlatable_table.c.database_id == target.id,
                sqlatable_table.c.id.in_(loaded_ids),
            )
        )
        for row in rows:
            if dataset := session.identity_map.get(
                session.identity_key(SqlaTable, row.id)
            ):
                self._set_committed_perms(dataset, {"perm": row.perm})

    def _delete_vm_database_access(
        self,
        mapper: Mapper,
        connection: Connection,
        database_id: int,
        database_name: str,
    ) -> None:
        from superset.models.core import (  # pylint: disable=import-outside-toplevel
            Database,
        )

        view_menu_name = self.get_database_perm(database_id, database_name)
        # Clean database access permission
        self._delete_pvm_on_sqla_event(
            mapper, connection, "database_access", view_menu_name
        )
        # Clean database schema permissions
        schema_pvms = (
            self.session.query(self.permissionview_model)
            .join(self.permission_model)
            .join(self.viewmenu_model)
            .filter(
                or_(
                    self.permission_model.name == "schema_access",
                    self.permission_model.name == "catalog_access",
                )
            )
            .filter(
                self.viewmenu_model.name.startswith(
                    f"[{database_name}].[", autoescape=True
                )
            )
            .all()
        )
        # A different database can extend the same bracket-delimited prefix.
        foreign_prefixes = [
            f"[{name}]."
            for (name,) in self.session.query(Database.database_name).filter(
                Database.id != database_id,
                Database.database_name.startswith(
                    f"{database_name}].", autoescape=True
                ),
            )
        ]
        for schema_pvm in schema_pvms:
            if any(
                schema_pvm.view_menu.name.startswith(prefix)
                for prefix in foreign_prefixes
            ):
                continue
            self._delete_pvm_on_sqla_event(mapper, connection, pvm=schema_pvm)

    def _update_vm_database_access(
        self,
        mapper: Mapper,
        connection: Connection,
        old_database_name: str,
        target: "Database",
    ) -> Optional[ViewMenu]:
        """
        Helper method that Updates all database access permission
        when a database name changes.

        :param connection: Current connection (called on SQLAlchemy event listener scope)
        :param old_database_name: the old database name
        :param target: The database object
        :return: A list of changed view menus (permission resource names)
        """  # noqa: E501
        view_menu_table = self.viewmenu_model.__table__  # pylint: disable=no-member
        new_database_name = target.database_name
        old_view_menu_name = self.get_database_perm(target.id, old_database_name)
        new_view_menu_name = self.get_database_perm(target.id, new_database_name)
        db_pvm = self.find_permission_view_menu("database_access", old_view_menu_name)
        if not db_pvm:
            logger.warning(
                "Could not find previous database permission %s",
                old_view_menu_name,
            )
            self._insert_pvm_on_sqla_event(
                mapper, connection, "database_access", new_view_menu_name
            )
            return None
        new_updated_pvm = self.find_permission_view_menu(
            "database_access", new_view_menu_name
        )
        if new_updated_pvm and new_updated_pvm.id != db_pvm.id:
            logger.info(
                "New permission [%s] already exists, deleting the previous",
                new_view_menu_name,
            )
            # Mapper events cannot flush ORM relationship changes: merge grants
            # through the event connection before deleting the source PVM.
            source_roles = set(
                connection.execute(
                    select(assoc_permissionview_role.c.role_id).where(
                        assoc_permissionview_role.c.permission_view_id == db_pvm.id
                    )
                ).scalars()
            )
            destination_roles = set(
                connection.execute(
                    select(assoc_permissionview_role.c.role_id).where(
                        assoc_permissionview_role.c.permission_view_id
                        == new_updated_pvm.id
                    )
                ).scalars()
            )
            for role_id in source_roles - destination_roles:
                connection.execute(
                    assoc_permissionview_role.insert().values(
                        role_id=role_id, permission_view_id=new_updated_pvm.id
                    )
                )
            # Leave schema/catalog grants for permission sync to migrate.
            self._delete_pvm_on_sqla_event(
                mapper, connection, "database_access", old_view_menu_name
            )
            return None
        connection.execute(
            view_menu_table.update()
            .where(view_menu_table.c.id == db_pvm.view_menu_id)
            .values(name=new_view_menu_name)
        )
        if not new_view_menu_name:
            return None
        new_db_view_menu = self._find_view_menu_on_sqla_event(
            connection, new_view_menu_name
        )
        if not new_db_view_menu:
            return None

        self.on_view_menu_after_update(mapper, connection, new_db_view_menu)
        return new_db_view_menu

    def _update_vm_datasources_access(  # pylint: disable=too-many-locals
        self,
        mapper: Mapper,
        connection: Connection,
        old_database_name: str,
        target: "Database",
    ) -> list[ViewMenu]:
        """
        Helper method that Updates all datasource access permission
        when a database name changes.

        :param connection: Current connection (called on SQLAlchemy event listener scope)
        :param old_database_name: the old database name
        :param target: The database object
        :return: A list of changed view menus (permission resource names)
        """  # noqa: E501
        from superset.connectors.sqla.models import (  # pylint: disable=import-outside-toplevel
            SqlaTable,
        )
        from superset.models.helpers import (  # pylint: disable=import-outside-toplevel
            skip_visibility_filter,
        )
        from superset.models.slice import (  # pylint: disable=import-outside-toplevel
            Slice,
        )

        view_menu_table = self.viewmenu_model.__table__  # pylint: disable=no-member
        sqlatable_table = SqlaTable.__table__  # pylint: disable=no-member
        chart_table = Slice.__table__  # pylint: disable=no-member
        new_database_name = target.database_name
        # Bypass the soft-delete visibility filter: a soft-deleted dataset's perm
        # strings (and its charts') must still be rewritten on a database rename,
        # otherwise restoring that dataset later brings back stale dataset/schema/
        # catalog permission strings referencing the old database name.
        with skip_visibility_filter(self.session, SqlaTable):
            datasets = (
                self.session.query(SqlaTable)
                .filter(SqlaTable.database_id == target.id)
                .all()
            )
        updated_view_menus: list[ViewMenu] = []
        for dataset in datasets:
            old_dataset_vm_name = self.get_dataset_perm(
                dataset.id, dataset.table_name, old_database_name
            )
            new_dataset_vm_name = self.get_dataset_perm(
                dataset.id, dataset.table_name, new_database_name
            )
            new_dataset_view_menu = self.find_view_menu(new_dataset_vm_name)
            if new_dataset_view_menu:
                continue
            connection.execute(
                view_menu_table.update()
                .where(view_menu_table.c.name == old_dataset_vm_name)
                .values(name=new_dataset_vm_name)
            )

            # Update dataset (SqlaTable perm field)
            connection.execute(
                sqlatable_table.update()
                .where(
                    sqlatable_table.c.id == dataset.id,
                    sqlatable_table.c.perm == old_dataset_vm_name,
                )
                .values(perm=new_dataset_vm_name)
            )
            # Update charts (Slice perm field)
            connection.execute(
                chart_table.update()
                .where(chart_table.c.perm == old_dataset_vm_name)
                .values(perm=new_dataset_vm_name)
            )
            if new_dataset_vm_name:
                # After update refresh
                new_dataset_view_menu = self._find_view_menu_on_sqla_event(
                    connection,
                    new_dataset_vm_name,
                )
                if not new_dataset_view_menu:
                    # The rename above matched no row: the dataset had no
                    # permission under the old database name, so create one.
                    logger.warning(
                        "Could not find previous dataset permission %s",
                        old_dataset_vm_name,
                    )
                    self._insert_pvm_on_sqla_event(
                        mapper,
                        connection,
                        "datasource_access",
                        new_dataset_vm_name,
                    )
                    continue
                self.on_view_menu_after_update(
                    mapper,
                    connection,
                    new_dataset_view_menu,
                )
                updated_view_menus.append(new_dataset_view_menu)
        return updated_view_menus

    def dataset_after_insert(
        self,
        mapper: Mapper,
        connection: Connection,
        target: "SqlaTable",
    ) -> None:
        """
        Handles permission creation when a dataset is inserted.
        Triggered by a SQLAlchemy after_insert event.

        We need to create:
         - The dataset PVM and set local and schema perm

        :param mapper: The SQLA mapper
        :param connection: The SQLA connection
        :param target: The changed dataset object
        :return:
        """
        from superset.models.core import (  # pylint: disable=import-outside-toplevel
            Database,
        )

        try:
            dataset_perm: Optional[str] = target.get_perm()
            database = target.database
        except DatasetInvalidPermissionEvaluationException:
            logger.warning(
                "Dataset has no database will retry with database_id to set permission"
            )
            database = self.session.get(Database, target.database_id)
            dataset_perm = self.get_dataset_perm(
                target.id, target.table_name, database.database_name
            )
        dataset_table = target.__table__

        self._insert_pvm_on_sqla_event(
            mapper, connection, "datasource_access", dataset_perm
        )
        if target.perm != dataset_perm:
            target.perm = dataset_perm
            connection.execute(
                dataset_table.update()
                .where(dataset_table.c.id == target.id)
                .values(perm=dataset_perm)
            )

        # update catalog and schema perms
        values: dict[str, Optional[str]] = {}

        if target.schema:
            dataset_schema_perm = self.get_schema_perm(
                database.database_name,
                target.catalog,
                target.schema,
            )
            self._insert_pvm_on_sqla_event(
                mapper,
                connection,
                "schema_access",
                dataset_schema_perm,
            )
            target.schema_perm = dataset_schema_perm
            values["schema_perm"] = dataset_schema_perm

        if target.catalog:
            dataset_catalog_perm = self.get_catalog_perm(
                database.database_name,
                target.catalog,
            )
            self._insert_pvm_on_sqla_event(
                mapper,
                connection,
                "catalog_access",
                dataset_catalog_perm,
            )
            target.catalog_perm = dataset_catalog_perm
            values["catalog_perm"] = dataset_catalog_perm

        if values:
            connection.execute(
                dataset_table.update()
                .where(dataset_table.c.id == target.id)
                .values(**values)
            )

    def dataset_after_delete(
        self,
        mapper: Mapper,
        connection: Connection,
        target: "SqlaTable",
    ) -> None:
        """
        Handles permissions update when a dataset is deleted.
        Triggered by a SQLAlchemy after_delete event.

        Retain the datasource_access PVM if another datasource still owns the
        same permission name.

        :param mapper: The SQLA mapper
        :param connection: The SQLA connection
        :param target: The changed dataset object
        :return:
        """
        dataset_vm_name: str | None = target.perm or self.get_dataset_perm(
            target.id, target.table_name, target.database.database_name
        )
        if dataset_vm_name and self._datasource_perm_owned_elsewhere(
            connection, dataset_vm_name, None
        ):
            return
        self._delete_pvm_on_sqla_event(
            mapper, connection, "datasource_access", dataset_vm_name
        )

    def dataset_before_update(
        self,
        mapper: Mapper,
        connection: Connection,
        target: "SqlaTable",
    ) -> None:
        """
        Handles all permissions update when a dataset is changed.
        Triggered by a SQLAlchemy after_update event.

        We need to update:
         - The dataset PVM and local perm
         - All charts local perm related with said datasets
         - All charts local schema perm related with said datasets

        :param mapper: The SQLA mapper
        :param connection: The SQLA connection
        :param target: The changed dataset object
        :return:
        """
        # pylint: disable=import-outside-toplevel
        from superset.connectors.sqla.models import SqlaTable

        # Check if watched fields have changed
        table = SqlaTable.__table__  # pylint: disable=no-member
        current_dataset = connection.execute(
            table.select().where(table.c.id == target.id)
        ).one()
        current_db_id = current_dataset.database_id
        current_catalog = current_dataset.catalog
        current_schema = current_dataset.schema
        current_table_name = current_dataset.table_name

        # When database name changes
        if current_db_id != target.database_id:
            new_dataset_vm_name = self.get_dataset_perm(
                target.id, target.table_name, target.database.database_name
            )
            self._update_dataset_perm(
                mapper, connection, target.perm, new_dataset_vm_name, target
            )

            # Updates catalog/schema permissions
            dataset_catalog_name = self.get_catalog_perm(
                target.database.database_name,
                target.catalog,
            )
            dataset_schema_name = self.get_schema_perm(
                target.database.database_name,
                target.catalog,
                target.schema,
            )
            self._update_dataset_catalog_schema_perm(
                mapper,
                connection,
                dataset_catalog_name,
                dataset_schema_name,
                target,
            )

        # When table name changes
        if current_table_name != target.table_name:
            new_dataset_vm_name = self.get_dataset_perm(
                target.id, target.table_name, target.database.database_name
            )
            old_dataset_vm_name = self.get_dataset_perm(
                target.id, current_table_name, target.database.database_name
            )
            self._update_dataset_perm(
                mapper, connection, old_dataset_vm_name, new_dataset_vm_name, target
            )

        # When catalog/schema change
        if current_catalog != target.catalog or current_schema != target.schema:
            dataset_catalog_name = self.get_catalog_perm(
                target.database.database_name,
                target.catalog,
            )
            dataset_schema_name = self.get_schema_perm(
                target.database.database_name,
                target.catalog,
                target.schema,
            )
            self._update_dataset_catalog_schema_perm(
                mapper,
                connection,
                dataset_catalog_name,
                dataset_schema_name,
                target,
            )

    # pylint: disable=invalid-name, too-many-arguments
    def _update_dataset_catalog_schema_perm(
        self,
        mapper: Mapper,
        connection: Connection,
        catalog_permission_name: Optional[str],
        schema_permission_name: Optional[str],
        target: "SqlaTable",
    ) -> None:
        """
        Helper method that is called by SQLAlchemy events on datasets to update
        a new schema permission name, propagates the name change to datasets and charts.

        If the schema permission name does not exist already has a PVM,
        creates a new one.

        :param mapper: The SQLA event mapper
        :param connection: The SQLA connection
        :param catalog_permission_name: The new catalog permission name that changed
        :param schema_permission_name: The new schema permission name that changed
        :param target: Dataset that was updated
        :return:
        """
        from superset.connectors.sqla.models import (  # pylint: disable=import-outside-toplevel
            SqlaTable,
        )
        from superset.models.slice import (  # pylint: disable=import-outside-toplevel
            Slice,
        )

        sqlatable_table = SqlaTable.__table__  # pylint: disable=no-member
        chart_table = Slice.__table__  # pylint: disable=no-member

        # insert new PVMs if they don't not exist
        self._insert_pvm_on_sqla_event(
            mapper,
            connection,
            "catalog_access",
            catalog_permission_name,
        )
        self._insert_pvm_on_sqla_event(
            mapper,
            connection,
            "schema_access",
            schema_permission_name,
        )

        # Update dataset
        connection.execute(
            sqlatable_table.update()
            .where(
                sqlatable_table.c.id == target.id,
            )
            .values(
                catalog_perm=catalog_permission_name,
                schema_perm=schema_permission_name,
            )
        )
        self._set_committed_perms(
            target,
            {
                "catalog_perm": catalog_permission_name,
                "schema_perm": schema_permission_name,
            },
        )

        # Update charts (Slice schema_perm field)
        connection.execute(
            chart_table.update()
            .where(
                chart_table.c.datasource_id == target.id,
                chart_table.c.datasource_type == DatasourceType.TABLE,
            )
            .values(
                catalog_perm=catalog_permission_name,
                schema_perm=schema_permission_name,
            )
        )

    def _update_dataset_perm(  # pylint: disable=too-many-arguments
        self,
        mapper: Mapper,
        connection: Connection,
        old_permission_name: Optional[str],
        new_permission_name: Optional[str],
        target: "SqlaTable",
    ) -> None:
        """
        Helper method that is called by SQLAlchemy events on datasets to update
        a permission name change, propagates the name change to VM, datasets and charts.

        :param mapper:
        :param connection:
        :param old_permission_name
        :param new_permission_name:
        :param target:
        :return:
        """
        logger.info(
            "Updating dataset perm, old: %s, new: %s",
            old_permission_name,
            new_permission_name,
        )
        from superset.connectors.sqla.models import (  # pylint: disable=import-outside-toplevel
            SqlaTable,
        )
        from superset.models.slice import (  # pylint: disable=import-outside-toplevel
            Slice,
        )

        view_menu_table = self.viewmenu_model.__table__  # pylint: disable=no-member
        sqlatable_table = SqlaTable.__table__  # pylint: disable=no-member
        chart_table = Slice.__table__  # pylint: disable=no-member

        new_dataset_view_menu = self.find_view_menu(new_permission_name)
        if new_dataset_view_menu:
            return
        old_dataset_view_menu = self.find_view_menu(old_permission_name)
        if not old_dataset_view_menu:
            logger.warning(
                "Could not find previous dataset permission %s", old_permission_name
            )
            self._insert_pvm_on_sqla_event(
                mapper, connection, "datasource_access", new_permission_name
            )
            return
        # Update VM
        connection.execute(
            view_menu_table.update()
            .where(view_menu_table.c.name == old_permission_name)
            .values(name=new_permission_name)
        )
        # VM changed, so call hook
        new_dataset_view_menu = self.find_view_menu(new_permission_name)
        self.on_view_menu_after_update(mapper, connection, new_dataset_view_menu)
        # Update dataset (SqlaTable perm field)
        connection.execute(
            sqlatable_table.update()
            .where(
                sqlatable_table.c.id == target.id,
            )
            .values(perm=new_permission_name)
        )
        self._set_committed_perms(target, {"perm": new_permission_name})
        # Update charts (Slice perm field)
        connection.execute(
            chart_table.update()
            .where(
                chart_table.c.datasource_type == DatasourceType.TABLE,
                chart_table.c.datasource_id == target.id,
            )
            .values(perm=new_permission_name)
        )

    def semantic_layer_after_insert(
        self,
        mapper: Mapper,
        connection: Connection,
        target: "SemanticLayer",
    ) -> None:
        """
        Handle permission creation when a semantic layer is inserted.

        Creates the datasource_access PVM and stores the perm string on the row.
        """
        from superset.semantic_layers.models import (  # pylint: disable=import-outside-toplevel
            SemanticLayer,
        )

        perm = target.get_perm()
        self._insert_pvm_on_sqla_event(mapper, connection, "datasource_access", perm)
        if target.perm != perm:
            target.perm = perm
            sl_table = SemanticLayer.__table__  # pylint: disable=no-member
            connection.execute(
                sl_table.update()
                .where(sl_table.c.uuid == target.uuid)
                .values(perm=perm)
            )

    def semantic_layer_before_update(
        self,
        mapper: Mapper,
        connection: Connection,
        target: "SemanticLayer",
    ) -> None:
        """
        Handle permission update when a semantic layer name changes.

        Renames the FAB ViewMenu so the PVM stays in sync with the layer name.
        Also cascades the rename to all semantic view perms under this layer.
        """
        from superset.semantic_layers.models import (  # pylint: disable=import-outside-toplevel
            SemanticLayer,
            SemanticView,
        )

        sl_table = SemanticLayer.__table__  # pylint: disable=no-member
        current = connection.execute(
            sl_table.select().where(sl_table.c.uuid == target.uuid)
        ).one()

        if current.name != target.name:
            new_perm = target.get_perm()
            old_perm = current.perm

            view_menu_table = (
                self.viewmenu_model.__table__  # pylint: disable=no-member
            )
            old_view_menu = self.find_view_menu(old_perm)
            if old_view_menu:
                connection.execute(
                    view_menu_table.update()
                    .where(view_menu_table.c.id == old_view_menu.id)
                    .values(name=new_perm)
                )
                new_view_menu = self.find_view_menu(new_perm)
                self.on_view_menu_after_update(mapper, connection, new_view_menu)
            else:
                self._insert_pvm_on_sqla_event(
                    mapper, connection, "datasource_access", new_perm
                )

            target.perm = new_perm
            connection.execute(
                sl_table.update()
                .where(sl_table.c.uuid == target.uuid)
                .values(perm=new_perm)
            )

            # Cascade: update view perms that embed the layer name, and
            # dependent charts so their denormalized perm stays in sync with
            # the views (chart-list access filters match on Slice.perm).
            sv_table = SemanticView.__table__  # pylint: disable=no-member
            views = connection.execute(
                sv_table.select().where(sv_table.c.semantic_layer_uuid == target.uuid)
            ).fetchall()
            session = object_session(target)
            for view_row in views:
                new_view_perm = f"[{target.name}].[{view_row.name}](id:{view_row.id})"
                old_view_perm = view_row.perm
                if old_view_perm != new_view_perm:
                    old_vm = self.find_view_menu(old_view_perm)
                    if old_vm:
                        connection.execute(
                            view_menu_table.update()
                            .where(view_menu_table.c.id == old_vm.id)
                            .values(name=new_view_perm)
                        )
                    connection.execute(
                        sv_table.update()
                        .where(sv_table.c.id == view_row.id)
                        .values(perm=new_view_perm)
                    )
                    if session and (
                        view := session.identity_map.get(
                            session.identity_key(SemanticView, view_row.id)
                        )
                    ):
                        self._set_committed_perms(view, {"perm": new_view_perm})

                    # Update dependent charts so their denormalized perm stays
                    # in sync with the view: chart-list access filters match
                    # on Slice.perm.
                    from superset.models.slice import (  # pylint: disable=import-outside-toplevel
                        Slice,
                    )

                    chart_table = Slice.__table__  # pylint: disable=no-member
                    connection.execute(
                        chart_table.update()
                        .where(
                            chart_table.c.datasource_type
                            == DatasourceType.SEMANTIC_VIEW,
                            chart_table.c.datasource_id == view_row.id,
                        )
                        .values(perm=new_view_perm)
                    )

    def _datasource_perm_owned_elsewhere(
        self,
        connection: Connection,
        perm: str,
        deleted_view_id: int | None,
    ) -> bool:
        """
        Whether cleanup must retain *perm* for another owner or unsafe isolation.

        Pass the deleted view's ID when checking its delete event. Pass None
        after dataset deletion, when every remaining view is a possible owner.
        The dataset query includes soft-deleted rows by using the Core table.

        Lock the shared permission row before checking either owner table. Two
        transactions deleting the final owners of one permission then make
        their decisions in commit order rather than both retaining the PVM
        because each still sees the other's uncommitted owner row.
        Treat an untrusted MySQL snapshot as possibly owned rather than revoking
        a permission that another datasource may still use.
        """
        from superset.connectors.sqla.models import (  # pylint: disable=import-outside-toplevel
            SqlaTable,
        )
        from superset.semantic_layers.models import (  # pylint: disable=import-outside-toplevel
            SemanticView,
        )

        if self._retain_shared_datasource_perm_for_isolation(connection):
            return True

        self._lock_datasource_perms(connection, {perm})

        # These unindexed probes run per delete. LIMIT 1 bounds returned rows,
        # not scan work; a large purge backlog can require repeated catalog scans.
        table: SQLATable = SqlaTable.__table__  # pylint: disable=no-member
        if connection.execute(
            table.select().where(table.c.perm == perm).limit(1)
        ).first():
            return True
        sv_table: SQLATable = SemanticView.__table__  # pylint: disable=no-member
        view_predicate: ColumnElement[bool] = sv_table.c.perm == perm
        if deleted_view_id is not None:
            view_predicate = and_(view_predicate, sv_table.c.id != deleted_view_id)
        return (
            connection.execute(sv_table.select().where(view_predicate).limit(1)).first()
            is not None
        )

    def _retain_shared_datasource_perm_for_isolation(
        self, connection: Connection
    ) -> bool:
        """Fail safe when a MySQL owner probe cannot use a fresh snapshot."""
        if connection.dialect.name not in ("mysql", "mariadb"):
            return False
        try:
            isolation_level: str | None = connection.get_isolation_level()
        except Exception as ex:  # pylint: disable=broad-exception-caught
            logger.warning(
                "Retaining shared datasource permission: MySQL isolation "
                "could not be verified (%s)",
                type(ex).__name__,
            )
            return True
        if isolation_level != "READ COMMITTED":
            logger.warning(
                "Retaining shared datasource permission: MySQL isolation is %s",
                isolation_level,
            )
            return True
        return False

    def _lock_datasource_perms(
        self, connection: Connection, perms: AbstractSet[str]
    ) -> None:
        """Serialize owner checks sharing datasource permission names."""
        view_menu_table: SQLATable = self.viewmenu_model.__table__  # pylint: disable=no-member
        connection.execute(
            select(view_menu_table.c.id)
            .where(view_menu_table.c.name.in_(perms))
            .order_by(view_menu_table.c.name)
            .with_for_update()
        ).all()

    def semantic_layer_after_delete(
        self,
        mapper: Mapper,
        connection: Connection,
        target: "SemanticLayer",
    ) -> None:
        """
        Handle permission cleanup when a semantic layer is deleted.

        Removes the datasource_access PVM.
        """
        self._delete_pvm_on_sqla_event(
            mapper, connection, "datasource_access", target.perm
        )

    def semantic_view_after_insert(
        self,
        mapper: Mapper,
        connection: Connection,
        target: "SemanticView",
    ) -> None:
        """
        Handle permission creation when a semantic view is inserted.

        Creates the datasource_access PVM and stores the perm string on the row.
        Looks up the layer name via connection since the ORM relationship may
        not be loaded during event handling.
        """
        from superset.semantic_layers.models import (  # pylint: disable=import-outside-toplevel
            SemanticLayer,
            SemanticView,
        )

        sl_table = SemanticLayer.__table__  # pylint: disable=no-member
        layer_row = connection.execute(
            sl_table.select().where(sl_table.c.uuid == target.semantic_layer_uuid)
        ).one()

        perm = target.get_perm(layer_name=layer_row.name)
        self._insert_pvm_on_sqla_event(mapper, connection, "datasource_access", perm)
        if target.perm != perm:
            target.perm = perm
            sv_table = SemanticView.__table__  # pylint: disable=no-member
            connection.execute(
                sv_table.update().where(sv_table.c.id == target.id).values(perm=perm)
            )

    def semantic_view_before_update(
        self,
        mapper: Mapper,
        connection: Connection,
        target: "SemanticView",
    ) -> None:
        """
        Handle permission update when a semantic view name changes.

        Renames the FAB ViewMenu so the PVM stays in sync with the view name.
        Looks up the layer name via connection since the ORM relationship may
        not be loaded during event handling.
        """
        from superset.semantic_layers.models import (  # pylint: disable=import-outside-toplevel
            SemanticLayer,
            SemanticView,
        )

        sl_table = SemanticLayer.__table__  # pylint: disable=no-member
        layer_row = connection.execute(
            sl_table.select().where(sl_table.c.uuid == target.semantic_layer_uuid)
        ).one()

        sv_table = SemanticView.__table__  # pylint: disable=no-member
        current = connection.execute(
            sv_table.select().where(sv_table.c.id == target.id)
        ).one()

        new_perm = target.get_perm(layer_name=layer_row.name)

        if (old_perm := current.perm) != new_perm:
            view_menu_table = (
                self.viewmenu_model.__table__  # pylint: disable=no-member
            )
            old_view_menu = self.find_view_menu(old_perm)
            if old_view_menu:
                connection.execute(
                    view_menu_table.update()
                    .where(view_menu_table.c.id == old_view_menu.id)
                    .values(name=new_perm)
                )
                new_view_menu = self.find_view_menu(new_perm)
                self.on_view_menu_after_update(mapper, connection, new_view_menu)
            else:
                self._insert_pvm_on_sqla_event(
                    mapper, connection, "datasource_access", new_perm
                )

            target.perm = new_perm
            connection.execute(
                sv_table.update()
                .where(sv_table.c.id == target.id)
                .values(perm=new_perm)
            )

            # Update dependent charts so their denormalized perm stays in sync
            # with the view: chart-list access filters match on Slice.perm.
            from superset.models.slice import (  # pylint: disable=import-outside-toplevel
                Slice,
            )

            chart_table = Slice.__table__  # pylint: disable=no-member
            connection.execute(
                chart_table.update()
                .where(
                    chart_table.c.datasource_type == DatasourceType.SEMANTIC_VIEW,
                    chart_table.c.datasource_id == target.id,
                )
                .values(perm=new_perm)
            )

    def saved_query_before_update(
        self,
        mapper: Mapper,
        connection: Connection,
        target: "SavedQuery",
    ) -> None:
        """
        Keep a saved query's dependent charts' denormalized permission
        columns in sync when its database, catalog, or schema changes.

        ``SavedQuery.perm``/``catalog_perm``/``schema_perm`` are computed
        properties, not persisted columns (unlike ``SqlaTable`` and
        ``SemanticView``, which each get a PVM-rename dance in
        ``dataset_before_update``/``semantic_view_before_update``), so there
        is no FAB ViewMenu here to rename -- saved queries never get a
        ``datasource_access`` PVM of their own. But ``Slice``'s
        ``before_insert``/``before_update`` listener (``set_related_perm``)
        copies those computed strings onto the chart at save time, and
        nothing re-copies them if the saved query moves afterwards: a chart
        would otherwise keep matching stale schema/catalog grants
        indefinitely. This is the dependent-chart half of
        ``semantic_view_before_update``, without the PVM-rename half.
        """
        # pylint: disable=import-outside-toplevel
        from superset.models.sql_lab import SavedQuery

        sq_table = SavedQuery.__table__  # pylint: disable=no-member
        current = connection.execute(
            sq_table.select().where(sq_table.c.id == target.id)
        ).one()

        if (
            current.db_id == target.db_id
            and current.catalog == target.catalog
            and current.schema == target.schema
        ):
            return

        if target.database is None:
            return

        # Skip the perm computation (which may hit the warehouse via
        # ``get_default_catalog``) when no chart references this saved query.
        # pylint: disable=import-outside-toplevel
        from superset.models.slice import Slice

        chart_table = Slice.__table__  # pylint: disable=no-member
        has_charts = connection.execute(
            select(chart_table.c.id)
            .where(
                chart_table.c.datasource_type == DatasourceType.SAVEDQUERY,
                chart_table.c.datasource_id == target.id,
            )
            .limit(1)
        ).first()
        if has_charts is None:
            return

        self._sync_saved_query_chart_perms(connection, target, target.database)

    def _saved_query_chart_perm_values(
        self,
        saved_query: "SavedQuery",
        database: "Database",
        default_catalog: Optional[str] = None,
    ) -> dict[str, Optional[str]]:
        """
        Compute the denormalized ``perm``/``catalog_perm``/``schema_perm`` a
        chart backed by ``saved_query`` should carry, given ``database``.

        ``database`` is passed explicitly rather than read off the saved query
        because callers run inside a flush: ``SavedQuery.before_update`` may
        have just reloaded it from a changed ``db_id``, and on a database
        rename (``database_after_update``) the new ``database_name`` only
        exists on the in-memory target.

        ``default_catalog`` lets callers that resolve many saved queries
        against one database look the default catalog up once (it can be a
        warehouse round trip); when omitted it is resolved lazily, and only
        for a saved query whose own ``catalog`` is unset.
        """
        database_name = database.database_name
        catalog = saved_query.catalog or default_catalog
        if catalog is None and not saved_query.catalog:
            catalog = database.get_default_catalog()
        return {
            "perm": f"[{database_name}].[{saved_query.name}](id:{saved_query.id})",
            "catalog_perm": self.get_catalog_perm(database_name, catalog),
            "schema_perm": self.get_schema_perm(
                database_name, catalog, saved_query.schema
            ),
        }

    def _sync_saved_query_chart_perms(
        self,
        connection: Connection,
        saved_query: "SavedQuery",
        database: "Database",
        default_catalog: Optional[str] = None,
    ) -> None:
        """Re-copy ``saved_query``'s perm strings onto its dependent charts."""
        # pylint: disable=import-outside-toplevel
        from superset.models.slice import Slice

        chart_table = Slice.__table__  # pylint: disable=no-member
        connection.execute(
            chart_table.update()
            .where(
                chart_table.c.datasource_type == DatasourceType.SAVEDQUERY,
                chart_table.c.datasource_id == saved_query.id,
            )
            .values(
                **self._saved_query_chart_perm_values(
                    saved_query, database, default_catalog
                )
            )
        )

    def sync_database_saved_query_chart_perms(
        self,
        connection: Connection,
        database: "Database",
    ) -> None:
        """
        Re-copy perm strings onto the charts of every saved query on
        ``database`` that has dependent charts.

        Only saved queries referenced by a chart are loaded, and the default
        catalog is resolved at most once, so a database with many historical
        saved queries does not trigger a per-query warehouse round trip.
        """
        # pylint: disable=import-outside-toplevel
        from superset.models.slice import Slice
        from superset.models.sql_lab import SavedQuery

        chart_table = Slice.__table__  # pylint: disable=no-member
        chart_ids = (
            select(chart_table.c.datasource_id)
            .where(
                chart_table.c.datasource_type == DatasourceType.SAVEDQUERY,
                chart_table.c.datasource_id.is_not(None),
            )
            .scalar_subquery()
        )
        saved_queries = (
            self.session.query(SavedQuery)
            .filter(SavedQuery.db_id == database.id, SavedQuery.id.in_(chart_ids))
            .all()
        )
        if not saved_queries:
            return
        default_catalog = (
            database.get_default_catalog()
            if any(not saved_query.catalog for saved_query in saved_queries)
            else None
        )
        for saved_query in saved_queries:
            self._sync_saved_query_chart_perms(
                connection, saved_query, database, default_catalog
            )

    def _update_saved_query_chart_perms(
        self,
        connection: Connection,
        target: "Database",
    ) -> None:
        """
        Rewrite the denormalized perm columns on every chart backed by one of
        ``target``'s saved queries after the database is renamed.

        ``_update_vm_datasources_access`` only walks datasets, so saved-query
        charts would otherwise keep their ``[old_name].[...]`` strings and
        match a schema or catalog grant on an unrelated connection that later
        takes the old name.
        """
        self.sync_database_saved_query_chart_perms(connection, target)

    def saved_query_after_delete(
        self,
        mapper: Mapper,
        connection: Connection,
        target: "SavedQuery",
    ) -> None:
        """
        Detach a deleted saved query's dependent charts.

        ``slices`` has no foreign key to ``saved_query``, so an ORM delete of
        a saved query would otherwise leave its charts pointing at a dead
        ``datasource_id`` with the saved query's ``perm``/``catalog_perm``/
        ``schema_perm`` still denormalized on the row: a surviving schema or
        catalog grant would keep listing a chart whose datasource no longer
        resolves, and on a backend that reuses ids a later saved query could
        be silently adopted by the orphaned chart. Clear the datasource
        reference and the perm columns the way the dataset purge detaches a
        purged dataset's charts (``_detach_dataset_charts``); no chart is
        deleted. There is no PVM to drop here, unlike
        ``dataset_after_delete``/``semantic_view_after_delete``, because a
        saved query never gets a ``datasource_access`` ViewMenu of its own.
        """
        # pylint: disable=import-outside-toplevel
        from superset.models.slice import Slice

        chart_table = Slice.__table__  # pylint: disable=no-member
        connection.execute(
            chart_table.update()
            .where(
                chart_table.c.datasource_type == DatasourceType.SAVEDQUERY,
                chart_table.c.datasource_id == target.id,
            )
            .values(
                datasource_id=None,
                perm=None,
                catalog_perm=None,
                schema_perm=None,
            )
        )

    def semantic_view_after_delete(
        self,
        mapper: Mapper,
        connection: Connection,
        target: "SemanticView",
    ) -> None:
        """
        Handle permission cleanup when a semantic view is deleted.

        Removes the datasource_access PVM unless another live resource still
        owns the same permission name.
        """
        if target.perm and not self._datasource_perm_owned_elsewhere(
            connection, target.perm, target.id
        ):
            self._delete_pvm_on_sqla_event(
                mapper, connection, "datasource_access", target.perm
            )

    def _delete_pvm_on_sqla_event(  # pylint: disable=too-many-arguments
        self,
        mapper: Mapper,
        connection: Connection,
        permission_name: Optional[str] = None,
        view_menu_name: Optional[str] = None,
        pvm: Optional[PermissionView] = None,
    ) -> None:
        """
        Helper method that is called by SQLAlchemy events.
        Deletes a PVM.

        :param mapper: The SQLA event mapper
        :param connection: The SQLA connection
        :param permission_name: e.g.: datasource_access, schema_access
        :param view_menu_name: e.g. [db1].[public]
        :param pvm: Can be called with the actual PVM already
        :return:
        """
        view_menu_table = self.viewmenu_model.__table__  # pylint: disable=no-member
        permission_view_menu_table = (
            self.permissionview_model.__table__  # pylint: disable=no-member
        )

        if not pvm:
            pvm = self.find_permission_view_menu(permission_name, view_menu_name)
        if not pvm:
            return
        # Delete Any Role to PVM association
        connection.execute(
            assoc_permissionview_role.delete().where(
                assoc_permissionview_role.c.permission_view_id == pvm.id
            )
        )
        # Delete the database access PVM
        connection.execute(
            permission_view_menu_table.delete().where(
                permission_view_menu_table.c.id == pvm.id
            )
        )
        self.on_permission_view_after_delete(mapper, connection, pvm)
        connection.execute(
            view_menu_table.delete().where(view_menu_table.c.id == pvm.view_menu_id)
        )

    def _find_permission_on_sqla_event(
        self, connection: Connection, name: str
    ) -> Optional[Permission]:
        """
        Find a FAB Permission using a SQLA connection.

        A session.query may not return the latest results on newly created/updated
        objects/rows using connection. On this case we should use a connection also

        :param connection: SQLAlchemy connection
        :param name: The permission name (it's unique)
        :return: Permission, or None if no row has that name
        """
        permission_table = self.permission_model.__table__  # pylint: disable=no-member

        permission_ = connection.execute(
            permission_table.select().where(permission_table.c.name == name)
        ).fetchone()
        if permission_ is None:
            return None
        permission = Permission()
        # ensures this object is never persisted
        permission.metadata = None
        permission.id = permission_.id
        permission.name = permission_.name
        return permission

    def _find_view_menu_on_sqla_event(
        self, connection: Connection, name: str
    ) -> Optional[ViewMenu]:
        """
        Find a FAB ViewMenu using a SQLA connection.

        A session.query may not return the latest results on newly created/updated
        objects/rows using connection. On this case we should use a connection also

        :param connection: SQLAlchemy connection
        :param name: The ViewMenu name (it's unique)
        :return: ViewMenu, or None if no row has that name
        """
        view_menu_table = self.viewmenu_model.__table__  # pylint: disable=no-member

        view_menu_ = connection.execute(
            view_menu_table.select().where(view_menu_table.c.name == name)
        ).fetchone()
        if view_menu_ is None:
            return None
        view_menu = ViewMenu()
        # ensures this object is never persisted
        view_menu.metadata = None
        view_menu.id = view_menu_.id
        view_menu.name = view_menu_.name
        return view_menu

    def _insert_pvm_on_sqla_event(
        self,
        mapper: Mapper,
        connection: Connection,
        permission_name: str,
        view_menu_name: Optional[str],
    ) -> None:
        """
        Helper method that is called by SQLAlchemy events.
        Inserts a new PVM (if it does not exist already)

        :param mapper: The SQLA event mapper
        :param connection: The SQLA connection
        :param permission_name: e.g.: datasource_access, schema_access
        :param view_menu_name: e.g. [db1].[public]
        :return:
        """
        permission_table = self.permission_model.__table__  # pylint: disable=no-member
        view_menu_table = self.viewmenu_model.__table__  # pylint: disable=no-member
        permission_view_table = (
            self.permissionview_model.__table__  # pylint: disable=no-member
        )
        if not view_menu_name:
            return
        pvm = self.find_permission_view_menu(permission_name, view_menu_name)
        if pvm:
            return
        permission = self.find_permission(permission_name)
        view_menu = self.find_view_menu(view_menu_name)
        if not permission:
            _ = connection.execute(
                permission_table.insert().values(name=permission_name)
            )
            permission = self._find_permission_on_sqla_event(
                connection, permission_name
            )
            if not permission:
                logger.warning(
                    "Could not read back inserted permission %s", permission_name
                )
                return
            self.on_permission_after_insert(mapper, connection, permission)
        if not view_menu:
            _ = connection.execute(view_menu_table.insert().values(name=view_menu_name))
            view_menu = self._find_view_menu_on_sqla_event(connection, view_menu_name)
            if not view_menu:
                logger.warning(
                    "Could not read back inserted view menu %s", view_menu_name
                )
                return
            self.on_view_menu_after_insert(mapper, connection, view_menu)
        connection.execute(
            permission_view_table.insert().values(
                permission_id=permission.id, view_menu_id=view_menu.id
            )
        )
        permission_view = connection.execute(
            permission_view_table.select().where(
                permission_view_table.c.permission_id == permission.id,
                permission_view_table.c.view_menu_id == view_menu.id,
            )
        ).fetchone()
        if permission_view is None:
            logger.warning(
                "Could not read back inserted permission view %s on %s",
                permission_name,
                view_menu_name,
            )
            return
        permission_view_model = PermissionView()
        permission_view_model.metadata = None
        permission_view_model.id = permission_view.id
        permission_view_model.permission_id = permission.id
        permission_view_model.view_menu_id = view_menu.id
        permission_view_model.permission = permission
        permission_view_model.view_menu = view_menu
        self.on_permission_view_after_insert(mapper, connection, permission_view_model)

    def on_role_after_update(
        self, mapper: Mapper, connection: Connection, target: Role
    ) -> None:
        """
        Hook that allows for further custom operations when a Role update
        is created by SQLAlchemy events.

        On SQLAlchemy after_insert events, we cannot
        create new view_menu's using a session, so any SQLAlchemy events hooked to
        `ViewMenu` will not trigger an after_insert.

        :param mapper: The table mapper
        :param connection: The DB-API connection
        :param target: The mapped instance being changed
        """

    def on_view_menu_after_insert(
        self, mapper: Mapper, connection: Connection, target: ViewMenu
    ) -> None:
        """
        Hook that allows for further custom operations when a new ViewMenu
        is created by set_perm.

        On SQLAlchemy after_insert events, we cannot
        create new view_menu's using a session, so any SQLAlchemy events hooked to
        `ViewMenu` will not trigger an after_insert.

        :param mapper: The table mapper
        :param connection: The DB-API connection
        :param target: The mapped instance being persisted
        """

    def on_view_menu_after_update(
        self, mapper: Mapper, connection: Connection, target: ViewMenu
    ) -> None:
        """
        Hook that allows for further custom operations when a new ViewMenu
        is updated

        Since the update may be performed on after_update event. We cannot
        update ViewMenus using a session, so any SQLAlchemy events hooked to
        `ViewMenu` will not trigger an after_update.

        :param mapper: The table mapper
        :param connection: The DB-API connection
        :param target: The mapped instance being persisted
        """

    def on_permission_after_insert(
        self, mapper: Mapper, connection: Connection, target: Permission
    ) -> None:
        """
        Hook that allows for further custom operations when a new permission
        is created by set_perm.

        Since set_perm is executed by SQLAlchemy after_insert events, we cannot
        create new permissions using a session, so any SQLAlchemy events hooked to
        `Permission` will not trigger an after_insert.

        :param mapper: The table mapper
        :param connection: The DB-API connection
        :param target: The mapped instance being persisted
        """

    def on_permission_view_after_insert(
        self, mapper: Mapper, connection: Connection, target: PermissionView
    ) -> None:
        """
        Hook that allows for further custom operations when a new PermissionView
        is created by SQLAlchemy events.

        On SQLAlchemy after_insert events, we cannot
        create new pvms using a session, so any SQLAlchemy events hooked to
        `PermissionView` will not trigger an after_insert.

        :param mapper: The table mapper
        :param connection: The DB-API connection
        :param target: The mapped instance being persisted
        """

    def on_permission_view_after_delete(
        self, mapper: Mapper, connection: Connection, target: PermissionView
    ) -> None:
        """
        Hook that allows for further custom operations when a new PermissionView
        is delete by SQLAlchemy events.

        On SQLAlchemy after_delete events, we cannot
        delete pvms using a session, so any SQLAlchemy events hooked to
        `PermissionView` will not trigger an after_delete.

        :param mapper: The table mapper
        :param connection: The DB-API connection
        :param target: The mapped instance being persisted
        """

    @staticmethod
    def get_exclude_users_from_lists() -> list[str]:
        """
        Override to dynamically identify a list of usernames to exclude from
        all UI dropdown lists, editors, created_by filters etc...

        It will exclude all users from the all endpoints of the form
        ``/api/v1/<modelview>/related/<column>``

        Optionally you can also exclude them using the `EXCLUDE_USERS_FROM_LISTS`
        config setting.

        :return: A list of usernames
        """
        return []

    def has_datasource_access(
        self,
        datasource: "BaseDatasource | Explorable",
        form_data: Optional[dict[str, Any]] = None,
        *,
        allow_editorship: bool = True,
        through_dashboard: bool = True,
        query_context: Optional["QueryContext"] = None,
    ) -> bool:
        """
        Whether the current user may read ``datasource`` on a request with
        ``form_data``: the datasource check of :meth:`raise_for_access`.

        :param datasource: The datasource
        :param form_data: The request's form data, which names the chart and
            the dashboard the request is bound to
        :param allow_editorship: As in :meth:`raise_for_access`
        :param through_dashboard: When False, the access a dashboard named in
            ``form_data`` gives to its charts' datasources does not count
        :param query_context: The request's query context, if any. Only the
            chartless dashboard leg reads it (see :meth:`has_drill_access`);
            without it that leg requires ``can_samples`` on ``Datasource``
        :returns: Whether the user may read the datasource
        """
        # pylint: disable=import-outside-toplevel
        from superset import is_feature_enabled
        from superset.models.dashboard import Dashboard
        from superset.models.slice import Slice

        def has_promiscuous_chart_access() -> bool:
            # Bound to the request's chart: the datasource must be its own.
            return bool(
                form_data
                and self._promiscuous_mode_applies()
                and (viewer_slice_id := form_data.get("slice_id"))
                and (
                    viewer_slc := self.session.query(Slice)
                    .filter(Slice.id == viewer_slice_id)
                    .one_or_none()
                )
                and _datasource_matches(
                    datasource, viewer_slc.datasource_id, viewer_slc.datasource_type
                )
                and self.has_promiscuous_chart_access(viewer_slc)
            )

        return bool(
            self.can_access_schema(datasource)
            or self.can_access("datasource_access", datasource.perm or "")
            # A grant on a semantic view's parent layer covers the view,
            # matching SemanticView.raise_for_access.
            or self._semantic_layer_grant_allows(datasource)
            # ``allow_editorship`` is honored here too so a caller that opts
            # out of the editorship accept (e.g. dataset define/repoint
            # validation) gets consistent behavior across both branches,
            # rather than the flag silently applying only to the
            # database+table / query branch above.
            or (allow_editorship and self.is_editor(datasource))
            or (
                # Grant access to the datasource only if dashboard RBAC is enabled
                # or the user is an embedded guest user with access to the dashboard
                # and said datasource is associated with the dashboard chart in
                # question.
                through_dashboard
                and form_data
                and (dashboard_id := form_data.get("dashboardId"))
                and (
                    dashboard_ := self.session.query(Dashboard)
                    .filter(Dashboard.id == dashboard_id)
                    .one_or_none()
                )
                and (
                    (is_feature_enabled("EMBEDDED_SUPERSET") and self.is_guest_user())
                    or self.has_promiscuous_dashboard_access(dashboard_)
                )
                and (
                    (
                        # Native filter.
                        form_data.get("type") == "NATIVE_FILTER"
                        and (native_filter_id := form_data.get("native_filter_id"))
                        and dashboard_.json_metadata
                        and (json_metadata := json.loads(dashboard_.json_metadata))
                        and any(
                            _datasource_matches(
                                datasource,
                                target.get("datasetId"),
                                target.get("datasourceType") or DatasourceType.TABLE,
                            )
                            for fltr in json_metadata.get("native_filter_configuration")
                            or []
                            for target in fltr.get("targets") or []
                            if native_filter_id == fltr.get("id")
                        )
                    )
                    or (
                        form_data.get("type") != "NATIVE_FILTER"
                        and (
                            (
                                # Chart.
                                (slice_id := form_data.get("slice_id"))
                                and (
                                    # Direct chart access (no parent)
                                    (
                                        form_data.get("parent_slice_id") is None
                                        and (
                                            slc := self.session.query(Slice)
                                            .filter(Slice.id == slice_id)
                                            .one_or_none()
                                        )
                                        and slc in dashboard_.slices
                                        and _datasource_matches(
                                            datasource,
                                            slc.datasource_id,
                                            slc.datasource_type,
                                        )
                                    )
                                    or
                                    # Multi-layer chart child access (has parent)
                                    (
                                        (parent_id := form_data.get("parent_slice_id"))
                                        and (
                                            parent_slc := self.session.query(Slice)
                                            .filter(Slice.id == parent_id)
                                            .one_or_none()
                                        )
                                        and parent_slc in dashboard_.slices
                                        # Validate child is actually part of parent's config    # noqa: E501
                                        and self._validate_child_in_parent_multilayer(  # noqa: E501
                                            child_slice_id=slice_id,
                                            parent_slice=parent_slc,
                                        )
                                        # Bind the request to the child
                                        # chart's own datasource, mirroring
                                        # the direct-chart leg above.
                                        and (
                                            child_slc := self.session.query(Slice)
                                            .filter(Slice.id == slice_id)
                                            .one_or_none()
                                        )
                                        and _datasource_matches(
                                            datasource,
                                            child_slc.datasource_id,
                                            child_slc.datasource_type,
                                        )
                                    )
                                )
                            )
                            # D2D or Drill By
                            or self.has_drill_access(
                                form_data,
                                dashboard_,
                                datasource,
                                query_context=query_context,
                            )
                        )
                    )
                )
                and self.can_access_dashboard(dashboard_)
            )
            # Chart-viewer/editor promiscuous mode: bypass datasource
            # access if the user is a viewer or editor of the chart
            # and promiscuous mode is enabled.
            or has_promiscuous_chart_access()
        )

    @staticmethod
    def _qualify_catalog_reference(
        database: "Database",
        table: Table,
        default_catalog: str | None,
        default_schema: str | None,
    ) -> tuple[set[Table], bool]:
        """
        Qualify a table with the catalog and schema the engine reads it from.

        A table naming a catalog but no schema (``catalog..table``) is not read
        from the default schema of the connection: the engine says which schema
        it reads (``BaseEngineSpec.get_catalog_reference_schema``). Qualifying it
        with the default schema would check access to a schema other than the one
        the query reads. When the engine does not say, the table is checked in
        every schema of the catalog, so access to only some of them is not enough.

        :param default_schema: The schema other under-qualified tables resolve to
        :returns: The qualified tables, and whether their schema is unknown (the
            schemas of the catalog could not be listed), in which case none of
            them names a schema
        """
        catalog = table.catalog or default_catalog
        if (
            not table.catalog
            or table.schema
            or not database.db_engine_spec.supports_catalog
        ):
            return {table.qualify(catalog=catalog, schema=default_schema)}, False

        if named_schema := database.db_engine_spec.get_catalog_reference_schema(
            table.catalog
        ):
            return {table.qualify(catalog=catalog, schema=named_schema)}, False

        try:
            schemas = database.get_all_schema_names(catalog=table.catalog)
        except (OAuth2RedirectError, OAuth2Error):
            raise
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Unable to list the schemas of catalog %s", table.catalog, exc_info=True
            )
            schemas = set()
        if not schemas:
            return {table.qualify(catalog=catalog)}, True
        return {
            table.qualify(catalog=catalog, schema=schema) for schema in schemas
        }, False

    def raise_for_access(  # noqa: C901
        # pylint: disable=too-many-arguments,too-many-branches,too-many-locals,too-many-statements
        self,
        dashboard: Optional["Dashboard"] = None,
        chart: Optional["Slice"] = None,
        database: Optional["Database"] = None,
        datasource: Optional["BaseDatasource | Explorable"] = None,
        query: Optional["Query | Explorable"] = None,
        query_context: Optional["QueryContext"] = None,
        table: Optional["Table"] = None,
        sql: Optional[str] = None,
        catalog: Optional[str] = None,
        schema: Optional[str] = None,
        template_params: Optional[dict[str, Any]] = None,
        force_dataset_match: bool = False,
        allow_query_authorship_bypass: bool = False,
        allow_editorship: bool = True,
        rendered_sql: Optional[str] = None,
    ) -> None:
        """
        Raise an exception if the user cannot access the resource.

        :param database: The Superset database
        :param datasource: The Superset datasource
        :param query: The SQL Lab query
        :param query_context: The query context
        :param table: The Superset table (requires database)
        :param sql: The SQL string (requires database)
        :param catalog: Optional catalog name
        :param schema: Optional schema name
        :param template_params: Optional template parameters for Jinja templating
        :param force_dataset_match: When True, the historical
            ``catalog_access`` / ``schema_access`` fallthroughs in the
            database+table / query branch are bypassed and every referenced
            table must resolve to a registered Superset dataset the user
            has ``datasource_access`` on; editorship/ownership of the
            dataset is not sufficient here (it is accepted only on the
            non-strict path). Call sites that execute or return raw row
            data (SQL Lab, MetaDB, MCP ``execute_sql``, alert/report
            queries) set this to True.
            The default (False) preserves the historical semantics for
            chart-data, ``/table_metadata/``, and ``/select_star/`` (dataset
            create/update/import additionally opt out of the editorship accept
            via ``allow_editorship`` below).
        :param allow_query_authorship_bypass: When True, a SQL Lab query's
            own author is granted access to that exact, already-succeeded
            query without an additional dataset-level ``datasource_access``
            grant. Deliberately opt-in and scoped to the one-time
            explore/create-chart transition: repeat, ongoing access to a
            query-backed chart or dashboard (fetching its data, exporting
            it) must keep going through the regular catalog/schema/
            datasource_access checks below on every call, since authorship
            alone does not track whether the author still holds that
            access, and a query's SQL may be templated such that the
            tables actually touched depend on parameters supplied at
            request time.
        :param allow_editorship: When False, editorship/ownership of a
            registered dataset no longer counts as access to the underlying
            table (in both the database+table / query branch and the
            datasource / query_context branch; the ``catalog_access`` /
            ``schema_access`` / ``datasource_access`` checks still apply).
            The paths that define or repoint a dataset over a table -- dataset
            create, update, v1 import, and the legacy ``/datasource/save/``
            repoint -- and the SQL Lab query paths (query-backed chart-data,
            the Explore GET and the explore form-data step) set this to False
            so that binding a dataset to (or reading a stored query against) a
            table requires real data access to that table, not editorship of a
            same-named dataset -- otherwise a no-table decoy dataset named
            after the table would let its editor define a second dataset that
            reads it. Unlike ``force_dataset_match`` this keeps the
            catalog/schema fallthroughs, so ``schema_access`` still authorizes
            defining a dataset. Ignored when ``force_dataset_match`` is True
            (editorship is already excluded there).
        :param rendered_sql: The already-rendered text of ``sql`` (requires
            ``sql`` and ``database``) or of ``query.sql`` (with ``query``).
            When given, the template is not rendered again: the tables named
            in its partition macros are read from the template and
            ``rendered_sql`` is checked as-is, so callers that execute
            ``rendered_sql`` check exactly the text they run. An empty string
            checks only the partition macro tables, which callers use to
            authorize them before rendering runs those macros.
        :raises SupersetSecurityException: If the user cannot access the resource
        """
        # pylint: disable=import-outside-toplevel
        from flask import current_app

        from superset import is_feature_enabled
        from superset.common.db_query_status import QueryStatus
        from superset.connectors.sqla.models import SqlaTable
        from superset.models.slice import Slice
        from superset.models.sql_lab import Query
        from superset.utils.core import shortid

        # Extension hook: bypass all permission checks if an external system
        # (e.g. folder permissions) grants access to this resource.
        if bypass := current_app.config.get("EXTRA_RAISE_FOR_ACCESS_BYPASS"):
            if bypass(
                user_id=get_user_id(),
                dashboard=dashboard,
                chart=chart,
                datasource=datasource,
                query_context=query_context,
            ):
                logger.info(
                    "EXTRA_RAISE_FOR_ACCESS_BYPASS granted access for user %s",
                    get_user_id(),
                )
                return

        # An ephemeral Query built below from a raw `sql=` string always
        # stamps the *current* user as its `user_id`, since there's no real
        # query to attribute authorship to yet -- that must not be confused
        # with a genuine, previously-persisted Query the caller fetched by
        # id (e.g. from SQL Lab history), whose authorship bypass further
        # down is meant to reward a query that was already run and stored.
        is_ephemeral_query = bool(sql and database)

        if sql and database:
            query = Query(
                sql=sql,
                schema=schema,
                catalog=catalog,
                client_id=shortid()[:10],
                user_id=get_user_id(),
            )
            # Avoid backref events: a read-only access check must not dirty the
            # database and evict its cached engines on the next session flush.
            set_committed_value(query, "database", database)

        # When only ``database`` is provided, enforce database-level access
        # here so the call is not a no-op.
        if database and not (table or query):
            if not self.can_access_database(database):
                raise SupersetSecurityException(
                    SupersetError(
                        error_type=SupersetErrorType.DATABASE_SECURITY_ACCESS_ERROR,
                        message=_(
                            "You need access to the following database: %(name)s",
                            name=database.database_name,
                        ),
                        level=ErrorLevel.WARNING,
                    )
                )

        # Charts cannot use SQL Lab queries as datasources, so a query is never
        # reachable through an embedded dashboard. Guests also cannot execute SQL.
        # A query can also arrive as a ``datasource`` (e.g. the legacy
        # datasource views) or as a query context's datasource; refuse those
        # too, before the generic schema and ``datasource_access`` checks.
        if self.is_guest_user() and (
            query
            or getattr(datasource, "type", None) == DatasourceType.QUERY
            or (
                query_context is not None
                and getattr(query_context.datasource, "type", None)
                == DatasourceType.QUERY
            )
        ):
            raise SupersetSecurityException(
                SupersetError(
                    error_type=SupersetErrorType.QUERY_SECURITY_ACCESS_ERROR,
                    message=_("Guest user cannot access this query"),
                    level=ErrorLevel.WARNING,
                )
            )

        if database and table or query:
            if query:
                # Type narrow: only SQL Lab Query objects have .database attribute
                if hasattr(query, "database"):
                    database = query.database

            database = cast("Database", database)
            default_catalog = database.get_default_catalog()

            if self.can_access_database(database):
                return

            # A SQL Lab query's own author should be able to explore/chart
            # the exact query they already ran without an additional
            # dataset-level ``datasource_access`` grant on every table it
            # happens to touch. This mirrors the ownership bypass already
            # granted to dataset owners via ``is_editor`` further below in
            # this same method; the query path had no equivalent authorship
            # bypass.
            #
            # Gated on the explicit ``allow_query_authorship_bypass`` opt-in
            # rather than firing for every ``not force_dataset_match`` call:
            # that flag is also False for call sites unrelated to the
            # one-time explore/create-chart transition this bypass is meant
            # to cover, e.g. fetching or exporting a query-backed chart's
            # data (``query_context_processor.raise_for_access``), which
            # runs on every view of an already-created chart or dashboard.
            # Those call sites must keep re-checking catalog/schema/
            # datasource_access on every call: authorship alone does not
            # track whether the author still holds that access, and the
            # query's SQL may be templated such that the tables actually
            # touched depend on parameters supplied at request time.
            #
            # Does not apply to the ephemeral query built above either:
            # that one's ``user_id`` is always the current user by
            # construction, which would trivially bypass the very check
            # being performed on a brand new, never-before-run SQL string.
            #
            # Also requires ``status == SUCCESS``: SQL Lab persists a Query
            # row (stamped with the current user's id) *before* running the
            # strict ``force_dataset_match`` check at execute time, and
            # marks it FAILED rather than deleting it when that check
            # denies the statement. Without this guard, authorship alone
            # would let that same user replay the denied SQL through this
            # non-strict path merely by revisiting the failed query's id,
            # defeating the very check that just rejected it.
            if (
                query
                and not is_ephemeral_query
                and not force_dataset_match
                and allow_query_authorship_bypass
                and hasattr(query, "user_id")
                and (user_id := get_user_id()) is not None
                and query.user_id == user_id
                and getattr(query, "status", None) == QueryStatus.SUCCESS
            ):
                return

            # Tables naming a catalog whose schema could not be determined
            unresolved_tables: set[Table] = set()
            expanded_references: set[tuple[str | None, str]] = set()

            # Type narrow: this path only applies to SQL Lab Query objects
            if query and hasattr(query, "sql") and hasattr(query, "catalog"):
                # Getting the default schema for a query is hard. Users can select the
                # schema in SQL Lab, but there's no guarantee that the query actually
                # will run in that schema. Each DB engine spec needs to implement the
                # necessary logic to enforce that the query runs in the selected schema.
                # If the DB engine spec doesn't implement the logic the schema is read
                # from the SQLAlchemy URI if possible; if not, we use the SQLAlchemy
                # inspector to read it.
                from superset.models.sql_lab import Query, SavedQuery

                # Prefer the caller's ``rendered_sql`` (SQL Lab execution hands
                # over the text it is about to run), then the rendered
                # ``executed_sql`` when it is set, so re-validation (results
                # fetch, CSV / streaming export) authorises against the stored
                # rendered SQL, not a re-render of the Jinja source with the
                # wrong (or missing) ``template_params``. Without either, the
                # check falls back to rendering ``query.sql`` with
                # ``template_params``. The same rendered SQL also flows,
                # as-is, into engine-spec schema resolution (e.g. Postgres
                # ``search_path`` detection).
                typed_query = cast(Query, query)
                # Only SQL Lab queries carry a stored script; a saved query's
                # `extra_json` is user-set, so it is checked on its `sql`.
                query_extra = {} if isinstance(query, SavedQuery) else typed_query.extra
                executed_sql = getattr(typed_query, "executed_sql", None)
                submitted_script = query_extra.get(QUERY_EXECUTED_SCRIPT_SUBMITTED_KEY)
                executed_script = query_extra.get(QUERY_EXECUTED_SCRIPT_KEY)
                if isinstance(submitted_script, str):
                    # The submitted statements plus the last executed block, which
                    # is what the check read before scripts were stored; the
                    # mutated blocks are kept only for the export replay.
                    executed_sql = (
                        f"{submitted_script}\n;\n{executed_sql}"
                        if isinstance(executed_sql, str) and executed_sql
                        else submitted_script
                    )
                elif isinstance(executed_script, str):
                    executed_sql = executed_script
                stored_executed_sql: str | None = (
                    executed_sql
                    if rendered_sql is None
                    and isinstance(executed_sql, str)
                    and executed_sql
                    else None
                )
                if stored_executed_sql is not None:
                    rendered_sql = stored_executed_sql
                # Already-rendered text is checked as-is, never rendered again,
                # so the text checked here is the text that runs.
                use_rendered_sql = rendered_sql is not None
                parse_template_params = None if use_rendered_sql else template_params
                parse_query: Any = (
                    SimpleNamespace(
                        sql=rendered_sql,
                        schema=typed_query.schema,
                        catalog=typed_query.catalog,
                    )
                    if use_rendered_sql
                    else typed_query
                )

                default_schema = database.get_default_schema_for_query(
                    cast(Query, parse_query),
                    parse_template_params,
                    rendered=use_rendered_sql,
                )
                if stored_executed_sql is not None:
                    # Parse the SQL that ran without rendering it again.
                    parsed_script = SQLScript(
                        stored_executed_sql,
                        engine=database.db_engine_spec.engine,
                    )
                    parsed_tables: set[Table] = set()
                    for parsed_statement in parsed_script.statements:
                        parsed_tables |= parsed_statement.tables
                    # A query-backed chart can run the partition macros again.
                    # Only their results appear in the executed SQL.
                    try:
                        parsed_tables |= process_jinja_sql(
                            typed_query.sql or "",
                            database,
                            partition_macros_only=True,
                        ).tables
                    except TemplateError:
                        # SQL executed with templating off can be invalid Jinja.
                        pass
                    parse_result = JinjaSQLResult(
                        script=parsed_script,
                        tables=parsed_tables,
                    )
                else:
                    parse_result = process_jinja_sql(
                        typed_query.sql or "",
                        database,
                        parse_template_params,
                        rendered_sql=rendered_sql,
                    )
                # Under strict scoping, refuse any statement the parser
                # could not fully model: sqlglot ``exp.Command`` nodes
                # (e.g. dynamic SQL inside a stored-procedure call) and
                # non-sqlglot engines such as Kusto KQL whose statement
                # classes do not produce a sqlglot AST. The per-table
                # dataset-match check below would be blind to those
                # references, so fail closed.
                if (
                    force_dataset_match
                    and parse_result.script.has_unparseable_statement
                ):
                    raise SupersetSecurityException(
                        SupersetError(
                            error_type=SupersetErrorType.QUERY_SECURITY_ACCESS_ERROR,
                            message=_(
                                "SQL Lab cannot authorise a statement that "
                                "could not be fully parsed. Qualify tables "
                                "explicitly and avoid dynamic SQL inside "
                                "stored-procedure or vendor-specific calls."
                            ),
                            level=ErrorLevel.ERROR,
                        )
                    )
                # Statements that rebind how unqualified table names resolve
                # (``USE``, ``SET SCHEMA``, or a ``search_path`` change) make
                # the qualification below diverge from what the engine uses at
                # execution time, so reject them regardless of engine.
                if force_dataset_match and parse_result.script.changes_default_schema():
                    raise SupersetSecurityException(
                        SupersetError(
                            error_type=SupersetErrorType.QUERY_SECURITY_ACCESS_ERROR,
                            message=_(
                                "SQL Lab cannot authorise a script that "
                                "changes the schema used to resolve "
                                "unqualified table names (e.g. USE or "
                                "search_path changes). Qualify tables "
                                "explicitly instead."
                            ),
                            level=ErrorLevel.ERROR,
                        )
                    )
                tables = set()
                for table_ in parse_result.tables:
                    qualified, unresolved = self._qualify_catalog_reference(
                        database,
                        table_,
                        query.catalog or default_catalog,
                        default_schema,
                    )
                    tables |= qualified
                    if len(qualified) > 1:
                        expanded_references.add((table_.catalog, table_.table))
                    if unresolved:
                        unresolved_tables |= qualified
            elif table:
                # Make sure table has the default catalog, and (when an
                # under-qualified Table was passed) the database's default
                # schema. Callers like MetaDB legitimately pass 2-part URIs
                # ``db.table`` that mean "the database's default schema";
                # resolving them against the engine spec lets those still
                # match a registered dataset. If the engine cannot supply a
                # default the strict-deny rule below fires and we fail closed.
                #
                # A catalog-only table (``catalog..table``) is read from the
                # schema its catalog gives it, not the connection's default
                # schema (see ``_qualify_catalog_reference``).
                table_catalog = table.catalog or default_catalog
                schema_default = (
                    None if table.schema else database.get_default_schema(table_catalog)
                )
                tables, unresolved = self._qualify_catalog_reference(
                    database, table, table_catalog, schema_default
                )
                if len(tables) > 1:
                    expanded_references.add((table.catalog, table.table))
                if unresolved:
                    unresolved_tables |= tables

            denied = set()

            # DB engine specs that don't model catalogs (e.g. MSSQL, where a
            # single connection can only ever target one on-server database)
            # never create a catalog-qualified ``catalog_access``/
            # ``schema_access`` permission, and register datasets with
            # ``catalog=None`` -- ``add_permissions`` and the dataset-creation
            # flow only ever use the catalog-less form for such engines. But a
            # dialect like T-SQL still allows (and sqlglot still parses) a
            # fully qualified ``database.schema.table`` reference, so a query
            # that merely re-states the connection's own database (e.g.
            # ``abcm.dbo.temp`` on a connection already pointed at ``abcm``)
            # yields a non-empty parsed catalog. Checking that redundant value
            # as a real catalog -- whether building a ``[db].[db].[schema]``
            # permission string, or filtering the dataset lookup below by
            # ``catalog="abcm"`` -- can never match the permission or dataset
            # that was actually granted, denying access that should be
            # authorized.
            #
            # Resolved once here (not per table, since it only depends on
            # ``database``): the database statically configured for this
            # connection, if any -- from the URL, ``connect_args``, or (for
            # MSSQL specifically) the ``odbc_connect`` connection-string
            # parameter. See ``get_catalog_from_engine_params`` docstrings for
            # what each DB engine spec considers "statically configured".
            # ``None`` when nothing states it (e.g. a host/DSN-only URI
            # relying on the SQL login's server-side default database) --
            # that default is only known to the database itself, at connect
            # time, and resolving it would require a live query, which this
            # deliberately does not perform; such a table is left unmatched
            # and denied, same as before this normalization existed.
            static_connection_catalog: str | None = None
            if not database.db_engine_spec.supports_catalog:
                # KeyError: "engine_params"/"connect_args" absent. TypeError:
                # an intermediate value (e.g. "engine_params") is present but
                # not a dict, so subscripting it fails. json.JSONDecodeError:
                # malformed "extra" JSON (get_extra() re-parses it on every
                # call). None of these should turn into a 500 on an
                # otherwise-ordinary permission check -- they just mean no
                # connect_args-derived catalog is available, same as if the
                # admin never set any.
                try:
                    connect_args = database.get_extra()["engine_params"]["connect_args"]
                except (KeyError, TypeError, json.JSONDecodeError):
                    connect_args = {}
                if not isinstance(connect_args, dict):
                    # Successfully extracted (no exception above) but the
                    # stored value itself isn't a dict -- e.g. an explicit
                    # JSON `null` for "connect_args". Same fallback.
                    connect_args = {}
                static_connection_catalog = (
                    database.db_engine_spec.get_catalog_from_engine_params(
                        database.url_object, connect_args
                    )
                )

            # When the caller asks for strict scoping (SQL Lab raw queries,
            # MetaDB) the historical catalog_access/schema_access fallthroughs
            # are skipped and every referenced table must resolve to a
            # registered Superset dataset the user can access. Other callers
            # keep the existing semantics.
            datasets_by_reference: dict[
                tuple[str | None, str], dict[str | None, list[SqlaTable]]
            ] = {}
            for table_ in tables:
                # Normalize a self-referential catalog to ``None`` so both
                # checks below agree -- matching how the permission/dataset
                # was actually created -- while a genuinely different database
                # name is left untouched and still denied (there is no
                # permission format to authorize it for these engines).
                #
                # The comparison is intentionally exact, not case-folded.
                # Whether two differently-cased identifiers refer to the same
                # catalog/database is governed by the target engine's own
                # identifier semantics (e.g. server/database collation on
                # MSSQL, which can itself be configured case-sensitive) --
                # there is no engine-aware Superset abstraction to query that.
                # ``denormalize_name`` doesn't answer it either: it round-trips
                # a name through SQLAlchemy's reflection layer for a specific
                # dialect, not "are these two identifiers equal under this
                # engine's collation." This is authorization logic, so a false
                # positive (treating two genuinely distinct databases as the
                # same one) would broaden access; a false negative just falls
                # back to the pre-existing denial. Exact matching is the safer
                # default until a real engine-aware comparison exists.
                effective_catalog = table_.catalog
                if (
                    effective_catalog
                    and static_connection_catalog is not None
                    and effective_catalog == static_connection_catalog
                ):
                    effective_catalog = None

                if not force_dataset_match:
                    catalog_perm = self.get_catalog_perm(
                        database.database_name,
                        effective_catalog,
                    )
                    if catalog_perm and self.can_access_catalog_scoped(
                        database,
                        "catalog_access",
                        catalog_perm,
                    ):
                        continue

                    schema_perm = self.get_schema_perm(
                        database.database_name,
                        effective_catalog,
                        table_.schema,
                    )
                    if schema_perm and self.can_access_catalog_scoped(
                        database,
                        "schema_access",
                        schema_perm,
                    ):
                        continue

                # Under strict scoping, refuse tables whose schema we could
                # not pin down. query_datasources_by_name drops the schema
                # filter when schema is None and would otherwise return
                # SqlaTables in any schema, which the database engine may
                # then resolve to a different schema via search_path. The
                # dataset-match check would be against the wrong row.
                if (force_dataset_match or table_ in unresolved_tables) and (
                    not table_.schema
                ):
                    denied.add(table_)
                    continue

                reference = (effective_catalog, table_.table)
                if reference in expanded_references:
                    # Fetch once per expanded reference, but authorize each exact
                    # schema separately. A dataset in another schema is no grant.
                    if reference not in datasets_by_reference:
                        by_schema: dict[str | None, list[SqlaTable]] = {}
                        for candidate in SqlaTable.query_datasources_by_name(
                            database, table_.table, catalog=effective_catalog
                        ):
                            if candidate.catalog == effective_catalog:
                                by_schema.setdefault(candidate.schema, []).append(
                                    candidate
                                )
                        datasets_by_reference[reference] = by_schema
                    datasources = datasets_by_reference[reference].get(
                        table_.schema, []
                    )
                else:
                    datasources = SqlaTable.query_datasources_by_name(
                        database,
                        table_.table,
                        schema=table_.schema,
                        catalog=effective_catalog,
                    )
                for datasource_ in datasources:
                    # Under strict scoping the statement names a physical table
                    # directly, so only a physical dataset describes the same
                    # object. A virtual (SQL-backed) dataset merely shares the
                    # name while wrapping its own stored query, so it is skipped
                    # here.
                    if force_dataset_match and datasource_.is_virtual:
                        continue
                    # ``datasource_access`` on a registered dataset is always
                    # sufficient. Editorship of the dataset is accepted only on
                    # the non-strict path (chart-data, ``/table_metadata/``,
                    # ``/select_star/``), where it is the dataset-owner
                    # "explore your own dataset" grant from #20382.
                    #
                    # It is excluded on two kinds of call:
                    #   * strict scoping (``force_dataset_match``) -- SQL Lab
                    #     raw queries, MetaDB, MCP ``execute_sql`` and
                    #     alert/report queries -- which return raw rows and
                    #     also drop the catalog/schema fallthroughs;
                    #   * ``allow_editorship=False`` -- the paths that define
                    #     or repoint a dataset over a table (create, update, v1
                    #     import, and the legacy ``/datasource/save/`` repoint)
                    #     and the SQL Lab query paths (query-backed
                    #     chart-data, Explore) -- which keep the catalog/schema
                    #     fallthroughs but refuse editorship.
                    # Both must follow the user's live data-access grants, not
                    # editorship of a same-named dataset: any principal able to
                    # create a dataset can make themselves an editor of one
                    # named after an arbitrary table, so accepting editorship
                    # here would let dataset creation stand in for data access
                    # and would outlive revocation of every real grant.
                    if self.can_access(
                        "datasource_access",
                        datasource_.perm or "",
                    ) or (
                        not force_dataset_match
                        and allow_editorship
                        and self.is_editor(datasource_)
                    ):
                        # access to any datasource is sufficient
                        break
                else:
                    denied.add(table_)

            if denied:
                raise SupersetSecurityException(
                    self.get_table_access_error_object(denied)
                )

            return

        # Guest users MUST not modify the payload so it's requesting a
        # different chart or different ad-hoc metrics from what's saved.
        if (
            query_context
            and self.is_guest_user()
            and query_context_modified(query_context)
        ):
            raise SupersetSecurityException(
                SupersetError(
                    error_type=SupersetErrorType.DASHBOARD_SECURITY_ACCESS_ERROR,
                    message=_("Guest user cannot modify chart payload"),
                    level=ErrorLevel.WARNING,
                )
            )

        if datasource or query_context:
            form_data = None

            if query_context:
                datasource = query_context.datasource
                form_data = query_context.form_data

            assert datasource
            self.raise_for_unsupported_guest_rls(datasource)

            if not self.has_datasource_access(
                datasource,
                form_data,
                allow_editorship=allow_editorship,
                query_context=query_context,
            ):
                raise SupersetSecurityException(
                    self.get_datasource_access_error_object(datasource)
                )

            # When the guest token carries a dataset allowlist, restrict access
            # to only those dataset IDs even if the chart/dashboard check above
            # would otherwise grant it.  Tokens without the ``datasets`` claim
            # retain the existing behaviour (all dashboard datasets accessible).
            if guest_user := self.get_current_guest_user_if_guest():
                allowed_datasets: Optional[list[int]] = guest_user.guest_token.get(
                    "datasets"
                )
                if allowed_datasets is not None and (
                    datasource.type != DatasourceType.TABLE
                    or not isinstance(allowed_datasets, list)
                    or not all(isinstance(d, int) for d in allowed_datasets)
                    or datasource.id not in allowed_datasets
                ):
                    raise SupersetSecurityException(
                        self.get_datasource_access_error_object(datasource)
                    )

        if dashboard:
            if self.is_guest_user():
                # Guest user is currently used for embedded dashboards only. If the guest  # noqa: E501
                # user doesn't have access to the dashboard, ignore all other checks.
                if self.has_guest_access(dashboard):
                    return
                raise SupersetSecurityException(
                    self.get_dashboard_access_error_object(dashboard)
                )

            if (
                self.is_admin()
                or self.is_editor(dashboard)
                or self.can_view_all_dashboards()
                or (dashboard.published and self.can_view_all_published_dashboards())
            ):
                return

            if dashboard.viewers:
                if dashboard.published and self.is_viewer(dashboard):
                    return
            else:
                # Datasource-based fallback, published dashboards only —
                # matching the list filter's fallback branch
                # (superset/dashboards/filters.py), so an unpublished
                # dashboard excluded by the fallback is not readable by
                # direct URL (published chart-less dashboards stay directly
                # readable while absent from lists — that asymmetry is
                # intentional), and emptying
                # the viewers list can no longer WIDEN access (the viewer
                # branch above is published-gated; a fallback with no
                # published gate would otherwise take over). Editors —
                # owners are folded into editors by the subjects model —
                # and resolver-granted editors are admitted above
                # regardless of published, so no authoring flow changes.
                #
                # Member chart datasources are resolved across datasource
                # types via ``Slice.resolved_datasource`` —
                # ``Dashboard.datasources`` only ever contains
                # SqlaTable-backed datasources, so an unqualified emptiness
                # check would grant every authenticated user access to a
                # dashboard composed solely of, e.g., semantic-view charts.
                # A PUBLISHED dashboard with no charts remains accessible
                # (chart-less dashboards can still carry markdown content);
                # a chart whose datasource cannot be resolved counts as
                # inaccessible, never as absent.
                member_slices = dashboard.slices

                def member_datasource_accessible() -> bool:
                    resolved: BaseDatasource | Explorable | None
                    for resolved in Slice.iter_resolved_datasources(member_slices):
                        if resolved is not None and self.can_access_datasource(
                            resolved
                        ):
                            return True
                    return False

                if dashboard.published and (
                    not member_slices or member_datasource_accessible()
                ):
                    return

            raise SupersetSecurityException(
                self.get_dashboard_access_error_object(dashboard)
            )

        if chart:
            if self.is_admin() or self.is_editor(chart):
                return

            if self.can_view_all_charts() and not self.is_guest_user():
                return

            if chart.viewers:
                if self.is_viewer(chart):
                    return
            elif (
                # Resolved across datasource types: ``chart.datasource`` is
                # SqlaTable-only, which silently denied entitled users of
                # semantic-view charts here.
                chart_datasource := chart.resolved_datasource
            ) is not None and self.can_access_datasource(chart_datasource):
                return

            # An embedded guest may access a member chart of a dashboard their
            # guest token grants. Embedded dashboards render their member charts
            # client-side, so the chart definitions must be served even though a
            # guest holds no standalone datasource grant. The chart's dataset
            # must still satisfy any allowlist the token carries, and data
            # queries are re-checked through the datasource branch above (which
            # receives the dashboard context in the chart-data form_data).
            if (
                is_feature_enabled("EMBEDDED_SUPERSET")
                and self.is_guest_user()
                and any(
                    self.has_guest_access(dashboard_) for dashboard_ in chart.dashboards
                )
                # Deliberately table-pinned: the guest token ``datasets``
                # allowlist is dataset-id space, so resolving other
                # datasource types here would reintroduce id-collision
                # ambiguity — a semantic-view member chart under an
                # allowlist therefore fails closed.
                and self._guest_token_allows_dataset(
                    chart.datasource.id if chart.datasource else None
                )
            ):
                return

            raise SupersetSecurityException(self.get_chart_access_error_object(chart))

    def get_user_by_username(self, username: str) -> Optional[User]:
        """
        Retrieves a user by it's username case sensitive. Optional session parameter
        utility method normally useful for celery tasks where the session
        need to be scoped
        """
        return (
            self.session.query(self.user_model)
            .filter(self.user_model.username == username)
            .one_or_none()
        )

    def find_user_with_relationships(
        self,
        username: Optional[str] = None,
        email: Optional[str] = None,
    ) -> Optional[User]:
        """Find a user with roles and group roles eagerly loaded.

        Mirrors FAB's ``SecurityManager.find_user``
        (including ``auth_username_ci`` case-insensitive handling and
        ``MultipleResultsFound`` guard) and additionally eager-loads
        ``User.roles`` and ``User.groups.roles`` to prevent detached-instance
        errors when the SQLAlchemy session is closed or rolled back after the
        lookup — as happens in MCP tool-execution contexts.

        FAB does not expose an eager-loading option on ``find_user``, so the
        query logic is mirrored here with joinedload options added. Review this
        method when upgrading FAB to ensure it stays in sync with upstream.

        Mirrors ``BaseSecurityManager.find_user`` as of flask-appbuilder==5.2.1
        (``flask_appbuilder/security/sqla/manager.py``). Re-check upstream when
        bumping the FAB pin in ``requirements/base.txt``.
        """
        eager = [
            joinedload(self.user_model.roles),
            joinedload(self.user_model.groups).joinedload(self.group_model.roles),
        ]
        if username:
            try:
                if self.auth_username_ci:
                    return (
                        self.session.query(self.user_model)
                        .options(*eager)
                        .filter(
                            sa_func.lower(self.user_model.username)
                            == sa_func.lower(username)
                        )
                        .one_or_none()
                    )
                return (
                    self.session.query(self.user_model)
                    .options(*eager)
                    .filter(self.user_model.username == username)
                    .one_or_none()
                )
            except MultipleResultsFound:
                logger.error("Multiple results found for username lookup")
                return None
        if email:
            try:
                return (
                    self.session.query(self.user_model)
                    .options(*eager)
                    .filter(self.user_model.email == email)
                    .one_or_none()
                )
            except MultipleResultsFound:
                logger.error("Multiple results found for email lookup")
                return None
        return None

    def get_anonymous_user(self) -> User:
        return AnonymousUserMixin()

    def get_user_roles(self, user: Optional[User] = None) -> list[Role]:
        if not user:
            user = g.user
        if user.is_anonymous:
            public_role = get_conf().get("AUTH_ROLE_PUBLIC")
            return [self.get_public_role()] if public_role else []
        return super().get_user_roles(user)

    def raise_for_unsupported_guest_rls(
        self, datasource: "BaseDatasource | Explorable"
    ) -> None:
        """Deny semantic reads whose guest row restrictions cannot be enforced."""
        if (
            datasource.type == DatasourceType.SEMANTIC_VIEW
            and self.get_guest_rls_filters(datasource)
        ):
            raise SemanticViewGuestRLSUnsupportedError()

    def get_guest_rls_filters(
        self, dataset: "BaseDatasource | Explorable"
    ) -> list[GuestTokenRlsRule]:
        """
        Retrieves the row level security filters for the current user and the dataset,
        if the user is authenticated with a guest token.
        :param dataset: The dataset to check against
        :return: A list of filters
        """
        if guest_user := self.get_current_guest_user_if_guest():
            return [
                rule
                for rule in guest_user.rls
                if not rule.get("dataset")
                or str(rule.get("dataset")) == str(dataset.id)
            ]
        return []

    def get_rls_filters(self, table: "BaseDatasource | Explorable") -> list[SqlaQuery]:
        """
        Retrieves the appropriate row level security filters for the current user and
        the passed table.

        :param table: The table to check against
        :returns: A list of filters
        """

        if not (hasattr(g, "user") and g.user is not None):
            return []

        # Check request-scoped cache. Username is included in the key to stay
        # safe if override_user() is called with different users in one request.
        cache: _RLSCache = getattr(g, "_rls_filter_cache", {})
        username = get_username()
        if username is not None:
            cache_key: _RLSCacheKey = (username, table.id)
            if cache_key in cache:
                return cache[cache_key]

        # pylint: disable=import-outside-toplevel
        from superset.connectors.sqla.models import (
            RLSFilterSubjects,
            RLSFilterTables,
            RowLevelSecurityFilter,
        )
        from superset.subjects.utils import get_current_user_subject_ids

        user_subject_ids = get_current_user_subject_ids()
        regular_filter_subjects = (
            self.session.query(RLSFilterSubjects.c.rls_filter_id)
            .join(RowLevelSecurityFilter)
            .filter(
                RowLevelSecurityFilter.filter_type == RowLevelSecurityFilterType.REGULAR
            )
            .filter(RLSFilterSubjects.c.subject_id.in_(user_subject_ids))
        )
        base_filter_subjects = (
            self.session.query(RLSFilterSubjects.c.rls_filter_id)
            .join(RowLevelSecurityFilter)
            .filter(
                RowLevelSecurityFilter.filter_type == RowLevelSecurityFilterType.BASE
            )
            .filter(RLSFilterSubjects.c.subject_id.in_(user_subject_ids))
        )
        filter_tables = self.session.query(RLSFilterTables.c.rls_filter_id).filter(
            RLSFilterTables.c.table_id == table.id
        )
        query = (
            self.session.query(
                RowLevelSecurityFilter.id,
                RowLevelSecurityFilter.group_key,
                RowLevelSecurityFilter.clause,
            )
            .filter(RowLevelSecurityFilter.id.in_(filter_tables))
            .filter(
                or_(
                    and_(
                        RowLevelSecurityFilter.filter_type
                        == RowLevelSecurityFilterType.REGULAR,
                        RowLevelSecurityFilter.id.in_(regular_filter_subjects),
                    ),
                    and_(
                        RowLevelSecurityFilter.filter_type
                        == RowLevelSecurityFilterType.BASE,
                        RowLevelSecurityFilter.id.notin_(base_filter_subjects),
                    ),
                )
            )
        )
        result = query.all()

        # Store in request-scoped cache
        if username is not None:
            if not hasattr(g, "_rls_filter_cache"):
                g._rls_filter_cache = {}
            g._rls_filter_cache[(username, table.id)] = result

        return result

    def prefetch_rls_filters(self, table_ids: list[int | str]) -> None:
        """
        Batch-fetches RLS filters for multiple tables in a single query and
        populates the request-scoped cache used by get_rls_filters().

        :param table_ids: List of table IDs to prefetch filters for
        """

        if not (hasattr(g, "user") and g.user is not None):
            return

        username = get_username()
        if username is None:
            return

        if not hasattr(g, "_rls_filter_cache"):
            g._rls_filter_cache = {}

        # Filter out already-cached table_ids
        uncached_ids = [
            tid for tid in table_ids if (username, tid) not in g._rls_filter_cache
        ]
        if not uncached_ids:
            return

        # pylint: disable=import-outside-toplevel
        from superset.connectors.sqla.models import (
            RLSFilterSubjects,
            RLSFilterTables,
            RowLevelSecurityFilter,
        )
        from superset.subjects.utils import get_current_user_subject_ids

        user_subject_ids = get_current_user_subject_ids()
        regular_filter_subjects = (
            self.session.query(RLSFilterSubjects.c.rls_filter_id)
            .join(RowLevelSecurityFilter)
            .filter(
                RowLevelSecurityFilter.filter_type == RowLevelSecurityFilterType.REGULAR
            )
            .filter(RLSFilterSubjects.c.subject_id.in_(user_subject_ids))
        )
        base_filter_subjects = (
            self.session.query(RLSFilterSubjects.c.rls_filter_id)
            .join(RowLevelSecurityFilter)
            .filter(
                RowLevelSecurityFilter.filter_type == RowLevelSecurityFilterType.BASE
            )
            .filter(RLSFilterSubjects.c.subject_id.in_(user_subject_ids))
        )

        # Batch query: get (table_id, filter) pairs for all uncached tables
        filter_table_pairs = (
            self.session.query(
                RLSFilterTables.c.table_id,
                RowLevelSecurityFilter.id,
                RowLevelSecurityFilter.group_key,
                RowLevelSecurityFilter.clause,
            )
            .join(
                RowLevelSecurityFilter,
                RowLevelSecurityFilter.id == RLSFilterTables.c.rls_filter_id,
            )
            .filter(RLSFilterTables.c.table_id.in_(uncached_ids))
            .filter(
                or_(
                    and_(
                        RowLevelSecurityFilter.filter_type
                        == RowLevelSecurityFilterType.REGULAR,
                        RowLevelSecurityFilter.id.in_(regular_filter_subjects),
                    ),
                    and_(
                        RowLevelSecurityFilter.filter_type
                        == RowLevelSecurityFilterType.BASE,
                        RowLevelSecurityFilter.id.notin_(base_filter_subjects),
                    ),
                )
            )
            # Keep each table's filters in the same order however many tables
            # are fetched together
            .order_by(RLSFilterTables.c.table_id, RowLevelSecurityFilter.id)
            .all()
        )

        # Group results by table_id, storing as named tuples so callers
        # can access .id, .group_key, .clause (matching get_rls_filters output)
        grouped: dict[int | str, list[SqlaQuery]] = defaultdict(list)
        for row in filter_table_pairs:
            table_id = row[0]
            grouped[table_id].append(
                _RLSFilterRow(id=row[1], group_key=row[2], clause=row[3])
            )

        # Populate cache for all uncached table_ids (including those with no filters)
        for tid in uncached_ids:
            g._rls_filter_cache[(username, tid)] = grouped.get(tid, [])

    def get_rls_sorted(
        self, table: "BaseDatasource | Explorable"
    ) -> list["RowLevelSecurityFilter"]:
        """
        Retrieves a list RLS filters sorted by ID for
        the current user and the passed table.

        :param table: The table to check against
        :returns: A list RLS filters
        """
        filters = self.get_rls_filters(table)
        filters.sort(key=lambda f: f.id)
        return filters

    def get_guest_rls_filters_str(
        self, table: "BaseDatasource | Explorable"
    ) -> list[str]:
        return [f.get("clause", "") for f in self.get_guest_rls_filters(table)]

    def get_rls_cache_key(self, datasource: "Explorable | BaseDatasource") -> list[str]:
        self.raise_for_unsupported_guest_rls(datasource)
        rls_clauses_with_group_key = []
        if datasource.is_rls_supported:
            rls_clauses_with_group_key = [
                f"{f.clause}-{f.group_key or ''}"
                for f in self.get_rls_sorted(datasource)
            ]
        guest_rls = self.get_guest_rls_filters_str(datasource)
        return guest_rls + rls_clauses_with_group_key

    @staticmethod
    def _get_current_epoch_time() -> float:
        """This is used so the tests can mock time"""
        return time.time()

    @staticmethod
    def _get_guest_token_jwt_audience() -> str:
        audience = get_conf()["GUEST_TOKEN_JWT_AUDIENCE"] or get_url_host()
        if callable(audience):
            audience = audience()
        return audience

    def validate_guest_token_resources(
        self, resources: GuestTokenResources, datasets: Optional[list[int]] = None
    ) -> None:
        # pylint: disable=import-outside-toplevel
        from superset.commands.dashboard.embedded.exceptions import (
            EmbeddedDashboardAccessDeniedError,
            EmbeddedDashboardNotFoundError,
        )
        from superset.daos.dashboard import EmbeddedDashboardDAO
        from superset.models.dashboard import Dashboard

        for resource in resources:
            if resource["type"] == GuestTokenResourceType.DASHBOARD.value:
                # TODO (embedded): remove this check once uuids are rolled out
                dashboard = Dashboard.get(str(resource["id"]))
                if not dashboard:
                    embedded = EmbeddedDashboardDAO.find_by_id(str(resource["id"]))
                    if not embedded:
                        raise EmbeddedDashboardNotFoundError()
                    dashboard = embedded.dashboard
                elif not dashboard.embedded:
                    # A raw dashboard id must still reference an embedded dashboard;
                    # otherwise a guest token could be scoped to a non-embedded one.
                    raise EmbeddedDashboardNotFoundError()

                # The caller minting the token must themselves be entitled to
                # the dashboard being scoped. `grant_guest_token` is a
                # coarse, instance-wide permission -- without this check, an
                # operator who narrows it to a non-Admin role (a realistic
                # "embedding backend service" grant) would let that
                # principal mint a fully valid guest token for *any*
                # embedded dashboard, not just ones they have access to.
                try:
                    self.raise_for_access(dashboard=dashboard)
                    self._raise_for_guest_token_datasource_access(dashboard, datasets)
                except SupersetSecurityException as ex:
                    raise EmbeddedDashboardAccessDeniedError() from ex

    def _raise_for_guest_token_datasource_access(
        self, dashboard: "Dashboard", datasets: Optional[list[int]]
    ) -> None:
        """
        Require the minting principal to be entitled to every datasource the
        guest token will grant, not merely to the dashboard.

        A dashboard-scoped guest token reads every member datasource (or the
        ``datasets`` allowlist, when the token carries one), whereas
        ``raise_for_access(dashboard=...)`` is satisfied, for a dashboard
        without explicit viewers, by access to any ONE member datasource. A
        service role with ``grant_guest_token`` plus access to a single chart
        could otherwise mint a token exposing charts it cannot read itself.
        Callers whose dashboard entitlement already covers every member chart
        (admin, editor, or a viewer of a published RBAC dashboard) need no
        per-datasource check.
        """
        if self.is_admin() or self.is_editor(dashboard):
            return
        if dashboard.viewers and dashboard.published and self.is_viewer(dashboard):
            return
        seen: set[tuple[str | None, int | None]] = set()
        for slc in dashboard.slices:
            key = (slc.datasource_type, slc.datasource_id)
            if key in seen:
                continue
            seen.add(key)
            resolved = slc.resolved_datasource
            if resolved is None:
                # Unresolvable datasource: inaccessible, never absent (same
                # stance as raise_for_access).
                raise SupersetSecurityException(
                    self.get_dashboard_access_error_object(dashboard)
                )
            if datasets is not None and (
                resolved.type != DatasourceType.TABLE or resolved.id not in datasets
            ):
                continue  # the allowlist grants only the SQL datasets it lists
            if not self.can_access_datasource(resolved):
                raise SupersetSecurityException(
                    self.get_datasource_access_error_object(resolved)
                )

    def create_guest_access_token(
        self,
        user: GuestTokenUser,
        resources: GuestTokenResources,
        rls: list[GuestTokenRlsRule],
        datasets: Optional[list[int]] = None,
    ) -> bytes:
        enforce_guest_token_identity(user, resources)
        secret = get_conf()["GUEST_TOKEN_JWT_SECRET"]
        algo = get_conf()["GUEST_TOKEN_JWT_ALGO"]
        exp_seconds = get_conf()["GUEST_TOKEN_JWT_EXP_SECONDS"]
        audience = self._get_guest_token_jwt_audience()
        # calculate expiration time
        now = self._get_current_epoch_time()
        exp = now + exp_seconds
        claims: dict[str, Any] = {
            "user": user,
            "resources": resources,
            "rls_rules": rls,
            # revocation version: bumping the expected version (see
            # GUEST_TOKEN_REVOCATION_ENABLED) invalidates tokens minted with a
            # lower version.
            GUEST_TOKEN_REVOCATION_CLAIM: self._get_guest_token_revocation_version(),
            # standard jwt claims:
            "iat": now,  # issued at
            "exp": exp,  # expiration time
            "aud": audience,
            "type": "guest",
        }
        if datasets is not None:
            claims["datasets"] = datasets
        return self.pyjwt_for_guest_token.encode(claims, secret, algorithm=algo)

    def encode_guest_token(self, token: GuestToken) -> str:
        """
        Sign an already-validated guest token payload, unchanged.

        Background jobs (e.g. dashboard screenshots) carry the decoded payload of
        the guest token that made the request. This turns it back into a token
        the request loader accepts, with the same claims: same user, resources,
        RLS rules, issue time and expiry, so the job acts as exactly that guest.
        """
        secret = get_conf()["GUEST_TOKEN_JWT_SECRET"]
        algo = get_conf()["GUEST_TOKEN_JWT_ALGO"]
        encoded = self.pyjwt_for_guest_token.encode(
            cast(dict[str, Any], token), secret, algorithm=algo
        )
        return encoded.decode() if isinstance(encoded, bytes) else encoded

    @staticmethod
    def _get_guest_token_revocation_version() -> int:
        """
        Return the revocation version to stamp into newly minted guest tokens.

        Reading the version is gated on ``GUEST_TOKEN_REVOCATION_ENABLED`` so that
        deployments which have not opted in never touch the metadata store.
        """
        if not get_conf()["GUEST_TOKEN_REVOCATION_ENABLED"]:
            return DEFAULT_GUEST_TOKEN_REVOCATION_VERSION
        return get_current_guest_token_revocation_version()

    def get_guest_user_from_request(self, req: Request) -> Optional[GuestUser]:
        """
        If there is a guest token in the request (used for embedded),
        parses the token and returns the guest user.
        This is meant to be used as a request loader for the LoginManager.
        The LoginManager will only call this if an active session cannot be found.

        :return: A guest user object
        """
        raw_token = req.headers.get(
            get_conf()["GUEST_TOKEN_HEADER_NAME"]
        ) or req.form.get("guest_token")
        if raw_token is None:
            return None

        try:
            token = self.parse_jwt_guest_token(raw_token)
            if token.get("user") is None:
                raise ValueError("Guest token does not contain a user claim")
            if token.get("resources") is None:
                raise ValueError("Guest token does not contain a resources claim")
            enforce_guest_token_identity(token["user"], token["resources"])
            if token.get("rls_rules") is None:
                raise ValueError("Guest token does not contain an rls_rules claim")
            if token.get("type") != "guest":
                raise ValueError("This is not a guest token.")
            if self._is_guest_token_revoked(token):
                raise ValueError("This guest token has been revoked.")
        except Exception:  # pylint: disable=broad-except
            # The login manager will handle sending 401s.
            # We don't need to send a special error message.
            logger.warning("Invalid guest token", exc_info=True)
            return None

        return self.get_guest_user_from_token(cast(GuestToken, token))

    @classmethod
    def _is_guest_token_revoked(cls, token: dict[str, Any]) -> bool:
        """
        Determine whether a guest token has been revoked by any mechanism.

        Two complementary revocation mechanisms apply:

        - **Global version bump** (opt-in via ``GUEST_TOKEN_REVOCATION_ENABLED``):
          a token is revoked if the version it was minted with is below the
          expected version. Tokens minted before this feature existed carry no
          version claim and are treated as
          :data:`DEFAULT_GUEST_TOKEN_REVOCATION_VERSION` (0), so they only become
          revoked once an admin has explicitly bumped the expected version above 0.
        - **Per-embedded-dashboard cutoff** (``guest_token_revoked_before``): a
          token is revoked if its ``iat`` predates the revocation cutoff of any of
          its embedded-dashboard resources.
        """
        return cls._is_guest_token_revoked_by_version(
            token
        ) or cls._is_guest_token_revoked_by_embedded(token)

    @staticmethod
    def _is_guest_token_revoked_by_version(token: dict[str, Any]) -> bool:
        """Return True if the token's revocation version is below the expected
        version. Gated on ``GUEST_TOKEN_REVOCATION_ENABLED``."""
        if not get_conf()["GUEST_TOKEN_REVOCATION_ENABLED"]:
            return False
        token_version = token.get(
            GUEST_TOKEN_REVOCATION_CLAIM, DEFAULT_GUEST_TOKEN_REVOCATION_VERSION
        )
        try:
            token_version = int(token_version)
        except (TypeError, ValueError):
            token_version = DEFAULT_GUEST_TOKEN_REVOCATION_VERSION
        return token_version < get_current_guest_token_revocation_version()

    @staticmethod
    def _is_guest_token_revoked_by_embedded(token: dict[str, Any]) -> bool:
        """Return True if the token predates a revocation on any of its
        embedded-dashboard resources (``guest_token_revoked_before``).

        A token missing ``iat`` cannot prove it was issued after a revocation
        cutoff, so it is treated as revoked whenever any of its dashboard
        resources has an active cutoff; otherwise it is not revoked.
        """
        issued_at = token.get("iat")

        # pylint: disable=import-outside-toplevel
        from superset.daos.dashboard import EmbeddedDashboardDAO
        from superset.models.dashboard import Dashboard

        for resource in token.get("resources") or []:
            if resource.get("type") != GuestTokenResourceType.DASHBOARD.value:
                continue
            resource_id = str(resource.get("id"))
            # A dashboard resource id may be an embedded UUID or, during the
            # UUID migration, a legacy dashboard id. Resolve the embedded
            # config(s) for either form (mirrors validate_guest_token_resources).
            embedded = EmbeddedDashboardDAO.find_by_id(resource_id)
            if embedded:
                embedded_configs = [embedded]
            else:
                dashboard = Dashboard.get(resource_id)
                embedded_configs = dashboard.embedded if dashboard else []
            for embedded_config in embedded_configs:
                revoked_before = getattr(
                    embedded_config, "guest_token_revoked_before", None
                )
                if revoked_before is None:
                    continue
                # Without an issued-at claim the token cannot be shown to
                # postdate the cutoff, so fail closed and treat it as revoked.
                if not issued_at or issued_at < revoked_before:
                    return True
        return False

    @transaction()
    def revoke_guest_token_access(
        self, embedded_uuid: str, before: Optional[int] = None
    ) -> None:
        """Revoke all guest tokens issued for an embedded dashboard before
        ``before`` (epoch seconds, default: now). Subsequent tokens are
        unaffected."""
        # pylint: disable=import-outside-toplevel
        from superset.daos.dashboard import EmbeddedDashboardDAO

        embedded = EmbeddedDashboardDAO.find_by_id(str(embedded_uuid))
        if embedded is None:
            return
        # Round the cutoff up to the next whole second so that tokens whose
        # fractional ``iat`` falls within the current second are reliably
        # revoked (the column stores integer seconds). Rounding up fails
        # closed: at worst it revokes a token issued slightly after the call.
        embedded.guest_token_revoked_before = (
            before if before is not None else ceil(self._get_current_epoch_time())
        )

    def get_guest_user_from_token(self, token: GuestToken) -> GuestUser:
        return self.guest_user_cls(
            token=token,
            roles=[self.find_role(get_conf()["GUEST_ROLE_NAME"])],
        )

    def parse_jwt_guest_token(self, raw_token: str) -> dict[str, Any]:
        """
        Parses a guest token. Raises an error if the jwt fails standard claims checks.
        :param raw_token: the token gotten from the request
        :return: the same token that was passed in, tested but unchanged
        """
        secret = get_conf()["GUEST_TOKEN_JWT_SECRET"]
        algo = get_conf()["GUEST_TOKEN_JWT_ALGO"]
        audience = self._get_guest_token_jwt_audience()
        return self.pyjwt_for_guest_token.decode(
            raw_token, secret, algorithms=[algo], audience=audience
        )

    def load_user_jwt(
        self, _jwt_header: dict[str, Any], jwt_data: dict[str, Any]
    ) -> Any:
        """Resolve the user for a JWT access or refresh token.

        Extends FAB's lookup with the session-invalidation rule: a token issued
        (``iat``) before the user's invalidation epoch is not accepted, the same
        as a browser session that logged in before it. Returning ``None`` makes
        flask-jwt-extended answer 401, both for API requests and for the token
        refresh endpoint.
        """
        # pylint: disable=import-outside-toplevel
        from superset.security.session_invalidation import is_credential_invalidated

        previous = self._snapshot_request_user()
        user = super().load_user_jwt(_jwt_header, jwt_data)
        try:
            if user is None or not is_credential_invalidated(user, jwt_data.get("iat")):
                return user
        except Exception:
            self._restore_request_user(previous)
            raise
        # FAB already set ``g.user``; put back what was there before.
        self._restore_request_user(previous)
        return None

    @staticmethod
    def _snapshot_request_user() -> dict[str, Any]:
        """Record the request-user globals FAB sets while validating a credential."""
        return {key: g.get(key) for key in ("user", "_api_key_user") if key in g}

    @staticmethod
    def _restore_request_user(previous: dict[str, Any]) -> None:
        """Undo the request user FAB set for a credential that is not accepted."""
        for key in ("user", "_api_key_user"):
            if key in previous:
                setattr(g, key, previous[key])
            else:
                g.pop(key, None)

    def _find_api_key(self, api_key_string: str) -> Any:
        """Return the ``ApiKey`` row matching ``api_key_string``, if any.

        The same cheap, indexed lookup FAB's ``validate_api_key`` performs;
        it does not verify the key hash or active status.
        """
        lookup = self._compute_lookup_hash(api_key_string)  # type: ignore[attr-defined]
        return (
            self.session.query(self.api_key_model)  # type: ignore[attr-defined]
            .filter(self.api_key_model.lookup_hash == lookup)
            .one_or_none()
        )

    def validate_api_key(self, api_key_string: str) -> Any:
        """Validate an API key and return its user.

        Extends FAB's validation with the session-invalidation rule: a key
        created before the user's invalidation epoch is not accepted, the same
        as a browser session that logged in before it. Every API-key entry
        point (FAB's ``protect``, ``BaseSupersetApi`` and MCP) calls this.
        """
        # pylint: disable=import-outside-toplevel
        from superset.security.session_invalidation import (
            has_sign_out_time,
            is_credential_invalidated,
        )

        previous = self._snapshot_request_user()
        user = super().validate_api_key(api_key_string)  # type: ignore[misc]
        try:
            if user is None or not has_sign_out_time(user):
                return user
            api_key = self._find_api_key(api_key_string)
            created_on = getattr(api_key, "created_on", None)
            # FAB stamps ``created_on`` with a naive local ``datetime.now()``,
            # and ``timestamp()`` reads a naive value as local time, so this is
            # the key's creation instant in epoch seconds.
            issued_at = created_on.timestamp() if created_on is not None else None
            if not is_credential_invalidated(user, issued_at):
                return user
        except Exception:
            self._restore_request_user(previous)
            raise
        # FAB already marked the request as authenticated by this key; undo it.
        self._restore_request_user(previous)
        logger.info(
            "API key '%s' was created before the user's sign-out time",
            getattr(api_key, "name", None),
        )
        return None

    def get_api_key_scopes(self, api_key_string: str) -> Optional[str]:
        """Return the ``scopes`` value for a validated API key.

        FAB's ``validate_api_key`` resolves the matching ``ApiKey`` row
        internally (by lookup hash) but only returns the associated
        ``User`` — the row's ``scopes`` column is otherwise unreachable by
        callers. This repeats the same cheap, indexed lookup so MCP's
        ``CompositeTokenVerifier`` can propagate per-key scopes instead of
        silently falling back to verifier-global scopes. Call only after
        ``validate_api_key`` has already succeeded for this token — this
        method does not itself verify the key hash or active status.
        """
        api_key = self._find_api_key(api_key_string)
        return api_key.scopes if api_key else None

    def _validate_requested_api_key_scopes(
        self, user: Any, scopes: Optional[str]
    ) -> None:
        """Raise if ``scopes`` would grant a user more than their own RBAC.

        Enforces the "intersection, never broader" rule confirmed for this
        feature: a user must never be able to mint a token scoped beyond
        what their own role already permits, even if they hand-author the
        scopes string themselves at issuance time.

        Per-resource scopes (``superset:<resource>:<action>``) are checked
        against the user's actual ``can_<method>`` RBAC grant for that
        resource. Flat scopes (``superset:read``/``superset:write``, the
        pre-per-resource form) can only be self-issued by Admins — a flat
        scope grants a method across every resource, and there's no single
        RBAC check that soundly proves a non-Admin has that for "every
        resource," so it's rejected for anyone else rather than guessed at.
        Unrecognized scope strings are rejected outright (fail closed).

        Raises ``ApiKeyScopeError`` (a ``ValueError`` and a ``BadRequest``), so
        FAB's ``ApiKeyApi`` answers with a 400 carrying the reason instead of
        a generic 500.
        """
        if not scopes:
            return
        # pylint: disable-next=import-outside-toplevel
        from superset.security.api_key_scopes import (
            ApiKeyScopeError,
            RESOURCE_SCOPE_ACTIONS,
            RESOURCE_SCOPE_CLASS,
        )

        admin_role_name = get_conf()["AUTH_ROLE_ADMIN"]
        is_admin = any(
            role.name == admin_role_name for role in getattr(user, "roles", [])
        )
        for raw_scope in scopes.split(","):
            scope = raw_scope.strip()
            if not scope:
                continue
            parts = scope.split(":")
            if len(parts) == 3 and parts[0] == "superset":
                _, resource_slug, action = parts
                class_permission_name = RESOURCE_SCOPE_CLASS.get(resource_slug)
                if class_permission_name is None:
                    raise ApiKeyScopeError(
                        f"Requested scope '{scope}' names an unrecognized "
                        f"resource '{resource_slug}'"
                    )
                if action not in RESOURCE_SCOPE_ACTIONS:
                    raise ApiKeyScopeError(
                        f"Requested scope '{scope}' names an unrecognized "
                        f"action '{action}'"
                    )
                if self._user_can_issue_resource_scope(
                    lambda permission, view: self._has_view_access(
                        user, permission, view
                    ),
                    class_permission_name,
                    action,
                ):
                    continue
                raise ApiKeyScopeError(
                    f"Requested scope '{scope}' exceeds the issuing user's "
                    "own permissions"
                )
            if (
                len(parts) == 2
                and parts[0] == "superset"
                and parts[1] in RESOURCE_SCOPE_ACTIONS
                and is_admin
            ):
                continue
            raise ApiKeyScopeError(
                f"Requested scope '{scope}' is not a recognized "
                "superset:<resource>:<action> scope, or requires Admin to "
                "self-issue as a flat scope"
            )

    @staticmethod
    def _user_can_issue_resource_scope(
        has_access: Callable[[str, str], bool],
        class_permission_name: str,
        action: str,
    ) -> bool:
        """Whether ``has_access`` grants a method behind ``<resource>:<action>``.

        The single rule shared by ``_validate_requested_api_key_scopes`` and
        ``get_allowed_api_key_scopes``, so what the UI offers and what
        ``create_api_key`` accepts cannot drift apart. ``has_access`` takes
        ``(permission_name, view_name)``.
        """
        # pylint: disable-next=import-outside-toplevel
        from superset.security.api_key_scopes import SCOPE_ACTION_METHOD_PERMISSIONS

        return any(
            has_access(f"can_{method}", class_permission_name)
            for method in SCOPE_ACTION_METHOD_PERMISSIONS[action]
        )

    def get_allowed_api_key_scopes(self, user: Any) -> list[str]:
        """Return the per-resource API-key scopes ``user`` may self-issue.

        Walks the canonical ``superset:<resource>:<action>`` catalog and keeps
        every scope the user's permissions cover, using the same rule as
        ``_validate_requested_api_key_scopes``. The user's (permission, view)
        pairs are loaded once (one query per role) and checked in memory
        instead of one query per catalog scope. Lets the API-key UI offer
        only scopes the user can actually obtain instead of the full catalog.
        """
        # pylint: disable-next=import-outside-toplevel
        from superset.security.api_key_scopes import (
            RESOURCE_SCOPE_ACTIONS,
            RESOURCE_SCOPE_CLASS,
        )

        granted = self.get_user_permissions(user)

        def has_access(permission: str, view: str) -> bool:
            return (permission, view) in granted

        return [
            f"superset:{resource}:{action}"
            for resource, class_permission_name in RESOURCE_SCOPE_CLASS.items()
            for action in sorted(RESOURCE_SCOPE_ACTIONS)
            if self._user_can_issue_resource_scope(
                has_access, class_permission_name, action
            )
        ]

    def create_api_key(
        self,
        user: Any,
        name: str,
        scopes: Optional[str] = None,
        expires_on: Optional[datetime.datetime] = None,
    ) -> Optional[dict[str, Any]]:
        """Create a new API key, enforcing the scope-intersection rule.

        Thin wrapper around FAB's ``SecurityManager.create_api_key`` — see
        ``_validate_requested_api_key_scopes`` for the actual check. A
        rejected scope raises ``ApiKeyScopeError``, a ``BadRequest`` that
        FAB's ``ApiKeyApi`` (whose ``@safe`` decorator maps it to a 400)
        reports to the caller rather than failing with a 500. FAB's base
        implementation is otherwise unchanged.
        """
        self._validate_requested_api_key_scopes(user, scopes)
        return super().create_api_key(  # type: ignore[misc]
            user=user, name=name, scopes=scopes, expires_on=expires_on
        )

    @staticmethod
    def is_guest_user(user: Optional[Any] = None) -> bool:
        # pylint: disable=import-outside-toplevel
        from superset import is_feature_enabled

        if not is_feature_enabled("EMBEDDED_SUPERSET"):
            return False

        if not user:
            # Resolving the current user forces evaluation of flask_login's
            # ``current_user`` proxy, which on a request that carries no JWT and
            # no guest token invokes the app's request loader and lets
            # ``verify_jwt_in_request`` raise ``NoAuthorizationError``. That is
            # fine for a real view (a global handler turns it into a 401), but
            # ``is_guest_user`` is also called from paths that run before auth
            # (e.g. error sanitization while handling an unrelated HTTPException),
            # where the raise escapes as an unhandled exception. A request with
            # no JWT/guest token definitionally cannot be an embedded guest
            # viewer, so returning ``False`` is the semantically correct answer.
            try:
                # Evaluating the current user is what may raise; its username is
                # deliberately not consulted, as guest tokens may carry any
                # username value (including an empty one).
                get_current_user()
                user = getattr(g, "user", None)
            except NoAuthorizationError:
                return False
            if not user:
                return False

        return hasattr(user, "is_guest_user") and user.is_guest_user

    def get_current_guest_user_if_guest(self) -> Optional[GuestUser]:
        user = getattr(g, "user", None)
        if isinstance(user, GuestUser):
            return user
        return None

    def _guest_token_has_dataset_allowlist(self) -> bool:
        """Return whether the current guest token carries a ``datasets`` list.

        The allowlist holds dataset ids only, so a token that carries one can
        reach no semantic view.
        """
        guest_user = self.get_current_guest_user_if_guest()
        if guest_user is None:
            return False
        return guest_user.guest_token.get("datasets") is not None

    def _guest_token_allows_dataset(self, datasource_id: Optional[int]) -> bool:
        """Return whether the current guest token permits this dataset.

        A token without a ``datasets`` allowlist permits every dataset
        (backward compatible). A token that carries one permits only the listed
        integer IDs; a malformed allowlist permits nothing. Non-guest callers
        are unaffected: they hold no guest token and always get ``True``.
        """
        guest_user = self.get_current_guest_user_if_guest()
        if not guest_user:
            return True
        allowed_datasets: Optional[list[int]] = guest_user.guest_token.get("datasets")
        if allowed_datasets is None:
            return True
        return (
            isinstance(allowed_datasets, list)
            and all(isinstance(d, int) for d in allowed_datasets)
            and datasource_id in allowed_datasets
        )

    def has_guest_access(self, dashboard: "Dashboard") -> bool:
        user = self.get_current_guest_user_if_guest()
        if not user:
            return False

        dashboards = [
            r for r in user.resources if r["type"] == GuestTokenResourceType.DASHBOARD
        ]

        # Materialize the lazy-loaded relationship into a plain list once.
        # Re-reading ``dashboard.embedded`` on each loop iteration below used
        # to re-touch the ORM-backed collection; under concurrent requests
        # sharing the same identity-mapped ``dashboard`` instance, a second
        # lazy load firing mid-iteration could raise "RuntimeError: deque
        # mutated during iteration" from SQLAlchemy's loader callables.
        embedded = list(dashboard.embedded)
        if not embedded:
            return False

        # TODO (embedded): remove this check once uuids are rolled out
        for resource in dashboards:
            if str(resource["id"]) == str(dashboard.id):
                return True

        for resource in dashboards:
            if str(resource["id"]) == str(embedded[0].uuid):
                return True
        return False

    def raise_for_editorship(self, resource: Model) -> None:
        """
        Raise an exception if the user is not an editor of the resource.

        Note admins are deemed editors of all resources.

        The internal re-query opts out of the soft-delete visibility
        listener via ``execution_options(_skip_visibility_filter_classes=
        {resource.__class__})`` when callers pass a soft-deleted resource
        (e.g., ``BaseRestoreCommand``). The bypass is scoped to
        ``resource.__class__`` only, so soft-deletable relationships read
        from ``orig_resource`` remain filtered.

        :param resource: The dashboard, dataset, chart, etc. resource
        :raises SupersetSecurityException: If the current user is not an editor
        """
        # Inline import: ``superset.models.helpers`` transitively imports
        # ``superset.models.core``, which depends on lazily-initialised
        # ``superset.feature_flag_manager``. A top-level import here would
        # create a circular dependency (security <-> models.core <-> superset).
        from superset.models.helpers import (  # pylint: disable=import-outside-toplevel  # noqa: E501
            SKIP_VISIBILITY_FILTER_CLASSES,
            SoftDeleteMixin,
        )

        if self.is_admin():
            return

        orig_resource = resource
        if isinstance(resource, SoftDeleteMixin):
            # ``resource`` may have been loaded through a visibility bypass.
            # Re-query with the same narrow bypass so the editor relationship
            # is checked against the persisted row.
            resource_id = cast(Any, resource).id
            orig_resource = (
                self.session.query(resource.__class__)
                .execution_options(
                    **{SKIP_VISIBILITY_FILTER_CLASSES: {resource.__class__}}
                )
                .get(resource_id)
            )
            if orig_resource is None:
                raise SupersetSecurityException(
                    SupersetError(
                        error_type=SupersetErrorType.MISSING_OWNERSHIP_ERROR,
                        message=_(
                            "Resource was removed before editorship could be verified",
                        ),
                        level=ErrorLevel.ERROR,
                    )
                )

        if self.is_editor(orig_resource):
            return

        raise SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.MISSING_OWNERSHIP_ERROR,
                message=_(
                    "You don't have the rights to alter %(resource)s",
                    resource=resource,
                ),
                level=ErrorLevel.ERROR,
            )
        )

    def is_editor(self, resource: Model) -> bool:
        """
        Returns True if the current user is an editor of the resource.

        Checks whether any of the user's subject IDs (user, roles, groups)
        are present in the resource's ``editors`` list. Embedded
        guest-token principals are never editors, regardless of the
        subjects their token's roles map to.

        :param resource: The dashboard, dataset, chart, etc. resource
        :returns: Whether the current user is an editor of the resource
        """
        from superset.subjects.utils import get_user_subject_ids

        # SECURITY.md's capability matrix grants the embedded guest-token
        # principal NO edit capability on any resource: a guest is never
        # an editor, even when a ROLE subject its token carries has been
        # granted editorship — mapping guest role subjects into the
        # editor set would let any guest holding that role mutate or
        # restore the entity (the M10 escalation). Denied here, at the
        # predicate, so every enforcement caller of
        # ``raise_for_editorship`` inherits the rule rather than each
        # endpoint re-implementing the guest deny.
        if self.is_guest_user():
            return False

        if self.is_admin():
            return True

        if user_id := get_user_id():
            subject_ids = set(get_user_subject_ids(user_id))
        else:
            subject_ids = set()
        if not subject_ids:
            return False
        editor_subject_ids = set(get_extra_editor_subject_ids(resource))
        if hasattr(resource, "editors"):
            editor_subject_ids.update(s.id for s in resource.editors)

        # Fallback ONLY for Query and SavedQuery models that use 'user_id'
        from superset.models.sql_lab import Query, SavedQuery
        from superset.subjects.utils import get_user_subject

        if (
            isinstance(resource, (Query, SavedQuery))
            and getattr(resource, "user_id", None) is not None
        ):
            if subject := get_user_subject(resource.user_id):
                editor_subject_ids.add(subject.id)

        return bool(subject_ids & editor_subject_ids)

    def is_viewer(self, resource: Model) -> bool:
        """
        Returns True if the current user can view the resource.

        Editors can always view. If the resource also has a ``viewers``
        relationship, the user's subjects are checked against viewers too.

        :param resource: The dashboard, chart, etc. resource
        :returns: Whether the current user can view the resource
        """
        if self.is_admin():
            return True

        subject_ids = self._current_subject_ids()
        if not subject_ids:
            return False

        editor_subject_ids = set(get_extra_editor_subject_ids(resource))
        if hasattr(resource, "editors"):
            editor_subject_ids.update(s.id for s in resource.editors)
        if subject_ids & editor_subject_ids:
            return True

        if hasattr(resource, "viewers") and bool(
            subject_ids & {s.id for s in resource.viewers}
        ):
            return True

        return False

    def _current_subject_ids(self) -> set[int]:
        """The subject IDs of the current user, or of the guest's roles."""
        from superset.subjects.utils import get_guest_subject_ids, get_user_subject_ids

        if user_id := get_user_id():
            return set(get_user_subject_ids(user_id))
        if self.is_guest_user():
            return set(get_guest_subject_ids(getattr(g.user, "roles", [])))
        return set()

    def is_listed_viewer(self, resource: Model) -> bool:
        """
        Returns True if the current user is on the resource's viewer list,
        directly or through a role or group. Unlike :meth:`is_viewer`, being an
        editor of the resource doesn't count.

        :param resource: The dashboard, chart, etc. resource
        :returns: Whether the current user is a listed viewer of the resource
        """
        viewers: list[Any] = getattr(resource, "viewers", None) or []
        if not viewers:
            return False
        return bool(self._current_subject_ids() & {s.id for s in viewers})

    def _promiscuous_mode_applies(self) -> bool:
        """Whether ``VIEWER_PROMISCUOUS_MODE`` grants can apply to the current
        user: both flags are on and the user isn't an embedded guest."""
        from superset import is_feature_enabled

        return bool(
            is_feature_enabled("ENABLE_VIEWERS")
            and current_app.config.get("VIEWER_PROMISCUOUS_MODE")
            and not self.is_guest_user()
        )

    def has_promiscuous_dashboard_access(self, dashboard: "Dashboard") -> bool:
        """
        Returns True if ``VIEWER_PROMISCUOUS_MODE`` grants the current user the
        data behind ``dashboard``: its member charts and their datasources.

        The grant mirrors the legacy ``DASHBOARD_RBAC`` model. It covers listed
        viewers of a published dashboard only (editors need regular access),
        and callers apply it only to requests bound to this dashboard, so it
        never becomes access to a chart or datasource outside it. Embedded
        guests use their own token-scoped grant.

        :param dashboard: The dashboard
        :returns: Whether the dashboard grants its data to the current user
        """
        return bool(
            self._promiscuous_mode_applies()
            and dashboard.published
            and self.is_listed_viewer(dashboard)
        )

    def has_promiscuous_chart_access(self, chart: "Slice") -> bool:
        """
        Returns True if ``VIEWER_PROMISCUOUS_MODE`` grants the current user the
        data behind ``chart``: its datasource.

        The chart counterpart of :meth:`has_promiscuous_dashboard_access`, on the
        same terms: listed viewers of the chart only (editors need regular
        access), never embedded guests, and callers apply it only to chart-data
        requests naming this chart on its own datasource.

        :param chart: The chart
        :returns: Whether the chart grants its data to the current user
        """
        return self._promiscuous_mode_applies() and self.is_listed_viewer(chart)

    def is_admin(self) -> bool:
        """
        Returns True if the current user is an admin user, False otherwise.

        :returns: Whether the current user is an admin user
        """

        return get_conf()["AUTH_ROLE_ADMIN"] in [
            role.name for role in self.get_user_roles()
        ]

    def _skip_legacy_fab_password_view_registration(self) -> Callable[..., Any]:
        """
        Temporarily patch ``add_view_no_menu`` so the legacy FAB password reset
        views (``LEGACY_PASSWORD_VIEWS``) are never registered during
        ``register_views()``.

        Flask-AppBuilder registers these views unconditionally for ``AUTH_DB``
        and offers no per-view switch (``FAB_ADD_SECURITY_VIEWS = False`` drops
        every security view, the login view included), and a blueprint cannot
        be unregistered once it has been added to the app, so intercepting the
        registration call is the only way to keep the routes out of the URL
        map.

        :returns: the original, unpatched ``add_view_no_menu`` bound method, so
            the caller can restore it once ``register_views()`` completes.
        """
        original_add_view_no_menu: Callable[..., Any] = self.appbuilder.add_view_no_menu

        def add_view_no_menu_without_legacy_password_views(
            baseview: Any, *args: Any, **kwargs: Any
        ) -> Any:
            if isinstance(baseview, LEGACY_PASSWORD_VIEWS) or (
                isinstance(baseview, type)
                and issubclass(baseview, LEGACY_PASSWORD_VIEWS)
            ):
                return baseview
            return original_add_view_no_menu(baseview, *args, **kwargs)

        self.appbuilder.add_view_no_menu = (  # type: ignore[method-assign]
            add_view_no_menu_without_legacy_password_views
        )
        return original_add_view_no_menu

    def _disable_legacy_password_reset_launchers(self) -> None:
        """
        Hide the user view's password reset actions, whose target views are
        never registered.

        FAB's ``UserDBModelView`` renders a "Reset Password" button on the user
        show page and a "Reset my password" button on the user info page, and
        both handlers redirect via ``url_for`` to the reset views. Since those
        views are not registered that ``url_for`` would raise ``BuildError`` (a
        500), so this hides each action from the show and list widgets and
        makes a direct request to it answer 404 instead. Unrelated actions are
        left untouched.
        """
        actions = getattr(getattr(self, "user_view", None), "actions", None) or {}
        for action_name in LEGACY_PASSWORD_LAUNCHERS:
            action = actions.get(action_name)
            if action is None:
                continue
            action.single = False
            action.multiple = False
            action.func = _legacy_password_reset_disabled

    def _apply_delete_policy_to_legacy_user_view(self) -> None:
        """
        Apply the user delete policy on the legacy user view as well.

        The Users list deletes through ``SupersetUserApi``, but FAB's user view
        (``/users/delete/<pk>``) stays registered while ``FAB_ADD_SECURITY_VIEWS``
        is on, and its ``pre_delete`` does nothing: a user with history could
        not be deleted there, and the guards were skipped. FAB shows an
        exception raised by ``pre_delete`` as a flash message and does not
        delete the user.
        """
        view = getattr(self, "user_view", None)
        if view is None:
            return
        view.pre_delete = functools.partial(  # type: ignore[method-assign]
            _prepare_user_delete, view.datamodel.session
        )

    # temporal change to remove the roles view from the security menu,
    # after migrating all views to frontend, we will set FAB_ADD_SECURITY_VIEWS = False
    def register_views(self) -> None:
        from superset.views.auth import SupersetAuthView, SupersetRegisterUserView

        # AUTH_REMOTE_USER has no interactive login form to render: the whole
        # point is that an upstream proxy already authenticated the request and
        # passes the identity via a header/env var, so FlaskAppBuilder's
        # AuthRemoteUserView performs a silent GET-time login with no UI. That
        # view registers at the same "/login/" route as SupersetAuthView, and
        # since both add distinct Flask endpoints for the same URL rule,
        # whichever gets registered first wins the dispatch -- SupersetAuthView
        # always wins because it's added before super().register_views() runs
        # FlaskAppBuilder's own auth_type dispatch. That silently shadows
        # AUTH_REMOTE_USER: the SPA login shell renders instead of the header
        # ever being checked. Skip registering it for this auth type so
        # FlaskAppBuilder's AuthRemoteUserView actually claims the route.
        if self.register_superset_auth_view and self.auth_type != AUTH_REMOTE_USER:
            self.auth_view = self.appbuilder.add_view_no_menu(SupersetAuthView)
        # AUTH_USER_REGISTRATION is what makes FlaskAppBuilder provision users on
        # first login, so LDAP/SAML/AUTH_REMOTE_USER deployments have to enable
        # it; that must not publish the "/register/" self-registration page.
        # FlaskAppBuilder only wires the "/register/form" handler that page posts
        # to for AUTH_DB and AUTH_OAUTH (see its own register_views), so for any
        # other auth type the page is a registration form that submits to a 404.
        if (
            self.register_superset_registeruser_view
            and self.auth_user_registration
            and self.auth_type in (AUTH_DB, AUTH_OAUTH)
        ):
            self.registeruser_view = self.appbuilder.add_view_no_menu(
                SupersetRegisterUserView
            )

        # Apply rate limiting to auth view if enabled
        # This needs to be done after the view is added, otherwise the blueprint
        # is not initialized. Only apply if blueprint exists.
        # We also need to prevent the parent's register_views from trying to
        # apply rate limiting again (since auth_view already exists), so we
        # temporarily disable AUTH_RATE_LIMITED during the super() call.
        if (
            self.is_auth_limited
            and getattr(self.auth_view, "blueprint", None) is not None
        ):
            self.limiter.limit(self.auth_rate_limit, methods=["POST"])(
                self.auth_view.blueprint
            )

        # Temporarily disable AUTH_RATE_LIMITED to prevent parent from trying to
        # apply rate limiting to a potentially None blueprint
        original_auth_rate_limited = current_app.config["AUTH_RATE_LIMITED"]
        current_app.config["AUTH_RATE_LIMITED"] = False

        original_add_view_no_menu: Callable[..., Any] = (
            self._skip_legacy_fab_password_view_registration()
        )

        try:
            super().register_views()
        finally:
            # Restore original values even if an exception occurs
            current_app.config["AUTH_RATE_LIMITED"] = original_auth_rate_limited
            self.appbuilder.add_view_no_menu = (  # type: ignore[method-assign]
                original_add_view_no_menu
            )

        self._disable_legacy_password_reset_launchers()
        self._apply_delete_policy_to_legacy_user_view()

        for view in list(self.appbuilder.baseviews):
            if isinstance(view, self.rolemodelview.__class__) and getattr(
                view, "route_base", None
            ) in ["/roles", "/users", "/groups", "registrations"]:
                self.appbuilder.baseviews.remove(view)

        security_menu = next(
            (m for m in self.appbuilder.menu.get_list() if m.name == "Security"), None
        )
        if security_menu:
            for item in list(security_menu.childs):
                if item.name in [
                    "List Roles",
                    "List Users",
                    "List Groups",
                    "User Registrations",
                ]:
                    security_menu.childs.remove(item)


# Keep original function identities before operator configuration can replace them.
STOCK_RAISE_FOR_ACCESS: Callable[..., None] = SupersetSecurityManager.raise_for_access
STOCK_CAN_ACCESS_CHART: Callable[..., bool] = SupersetSecurityManager.can_access_chart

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

"""
Core API Dependency Injection

This module handles the injection of concrete Superset implementations
into the abstract superset-core API modules. This allows the core API
to be used with direct imports while maintaining loose coupling.
"""

import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any, TYPE_CHECKING, TypeVar
from uuid import UUID

from sqlalchemy.orm import scoped_session

from superset.extensions.context import get_current_extension_context
from superset.extensions.permissions import register_extension_resource

if TYPE_CHECKING:
    from superset_core.common.models import Database
    from superset_core.rest_api.api import RestApi

logger: logging.Logger = logging.getLogger(__name__)


def inject_dao_implementations() -> None:
    """
    Replace abstract DAO classes in superset_core common/queries/tasks daos with
    concrete implementations from Superset.
    """
    import superset_core.common.daos as core_common_dao_module
    import superset_core.queries.daos as core_queries_dao_module
    import superset_core.tasks.daos as core_tasks_dao_module
    import superset_core.widgets.daos as core_widgets_dao_module

    from superset.daos.chart import ChartDAO as HostChartDAO
    from superset.daos.dashboard import DashboardDAO as HostDashboardDAO
    from superset.daos.database import DatabaseDAO as HostDatabaseDAO
    from superset.daos.dataset import DatasetDAO as HostDatasetDAO
    from superset.daos.group import GroupDAO as HostGroupDAO
    from superset.daos.key_value import KeyValueDAO as HostKeyValueDAO
    from superset.daos.query import (
        QueryDAO as HostQueryDAO,
        SavedQueryDAO as HostSavedQueryDAO,
    )
    from superset.daos.role import RoleDAO as HostRoleDAO
    from superset.daos.subject import SubjectDAO as HostSubjectDAO
    from superset.daos.tag import TagDAO as HostTagDAO
    from superset.daos.tasks import TaskDAO as HostTaskDAO
    from superset.daos.user import UserDAO as HostUserDAO
    from superset.daos.widget import WidgetDAO as HostWidgetDAO

    # Replace abstract classes in common.daos with concrete implementations
    core_common_dao_module.DatasetDAO = HostDatasetDAO  # type: ignore[assignment,misc]
    core_common_dao_module.DatabaseDAO = HostDatabaseDAO  # type: ignore[assignment,misc]
    core_common_dao_module.ChartDAO = HostChartDAO  # type: ignore[assignment,misc]
    core_common_dao_module.DashboardDAO = HostDashboardDAO  # type: ignore[assignment,misc]
    core_common_dao_module.UserDAO = HostUserDAO  # type: ignore[assignment,misc]
    core_common_dao_module.RoleDAO = HostRoleDAO  # type: ignore[assignment,misc]
    core_common_dao_module.GroupDAO = HostGroupDAO  # type: ignore[assignment,misc]
    core_common_dao_module.TagDAO = HostTagDAO  # type: ignore[assignment,misc]
    core_common_dao_module.KeyValueDAO = HostKeyValueDAO  # type: ignore[assignment,misc]
    core_common_dao_module.SubjectDAO = HostSubjectDAO  # type: ignore[assignment,misc]

    # Replace abstract classes in queries.daos
    core_queries_dao_module.QueryDAO = HostQueryDAO  # type: ignore[assignment,misc]
    core_queries_dao_module.SavedQueryDAO = HostSavedQueryDAO  # type: ignore[assignment,misc]

    # Replace abstract classes in tasks.daos
    core_tasks_dao_module.TaskDAO = HostTaskDAO  # type: ignore[assignment,misc]

    # Replace abstract classes in widgets.daos
    core_widgets_dao_module.WidgetDAO = HostWidgetDAO  # type: ignore[assignment,misc]


def inject_model_implementations() -> None:
    """
    Replace abstract model classes in superset_core common/queries/tasks models with
    concrete implementations from Superset.

    Uses in-place replacement to maintain single import location for extensions.
    """
    import superset_core.common.models as core_common_models_module
    import superset_core.queries.models as core_queries_models_module
    import superset_core.tasks.models as core_tasks_models_module
    import superset_core.widgets.models as core_widgets_models_module
    from flask_appbuilder.security.sqla.models import (
        Group as HostGroup,
        Role as HostRole,
        User as HostUser,
    )

    from superset.connectors.sqla.models import SqlaTable as HostDataset
    from superset.key_value.models import KeyValueEntry as HostKeyValue
    from superset.models.core import Database as HostDatabase
    from superset.models.dashboard import Dashboard as HostDashboard
    from superset.models.slice import Slice as HostChart
    from superset.models.sql_lab import Query as HostQuery, SavedQuery as HostSavedQuery
    from superset.models.tasks import Task as HostTask
    from superset.subjects.models import Subject as HostSubject
    from superset.tags.models import Tag as HostTag
    from superset.widgets.models import Widget as HostWidget

    # In-place replacement in common.models
    core_common_models_module.Database = HostDatabase  # type: ignore[misc]
    core_common_models_module.Dataset = HostDataset  # type: ignore[misc]
    core_common_models_module.Chart = HostChart  # type: ignore[misc]
    core_common_models_module.Dashboard = HostDashboard  # type: ignore[misc]
    core_common_models_module.User = HostUser  # type: ignore[misc]
    core_common_models_module.Role = HostRole  # type: ignore[misc]
    core_common_models_module.Group = HostGroup  # type: ignore[misc]
    core_common_models_module.Tag = HostTag  # type: ignore[misc]
    core_common_models_module.KeyValue = HostKeyValue  # type: ignore[misc]
    core_common_models_module.Subject = HostSubject  # type: ignore[misc]

    # In-place replacement in queries.models
    core_queries_models_module.Query = HostQuery  # type: ignore[misc]
    core_queries_models_module.SavedQuery = HostSavedQuery  # type: ignore[misc]

    # In-place replacement in tasks.models
    core_tasks_models_module.Task = HostTask  # type: ignore[misc]

    # In-place replacement in widgets.models
    core_widgets_models_module.WidgetModel = HostWidget  # type: ignore[misc]


def inject_query_implementations() -> None:
    """
    Replace abstract query functions in superset_core.queries.query with concrete
    implementations from Superset.
    """
    import superset_core.queries.query as core_query_module

    from superset.sql.parse import SQLGLOT_DIALECTS

    def get_sqlglot_dialect(database: "Database") -> Any:
        return (
            SQLGLOT_DIALECTS.get(database.backend)
            or __import__("sqlglot").Dialects.DIALECT
        )

    core_query_module.get_sqlglot_dialect = get_sqlglot_dialect


def inject_task_implementations() -> None:
    """
    Replace abstract task functions in superset_core tasks.types and tasks.decorators
    with concrete implementations from Superset.
    """
    import superset_core.tasks.decorators as core_tasks_decorators_module
    import superset_core.tasks.types as core_tasks_types_module

    from superset.tasks.ambient_context import get_context
    from superset.tasks.context import TaskContext
    from superset.tasks.decorators import task

    # Replace abstract classes and functions with concrete implementations
    core_tasks_types_module.TaskContext = TaskContext  # type: ignore[assignment,misc]
    core_tasks_decorators_module.task = task  # type: ignore[assignment]
    core_tasks_decorators_module.get_context = get_context


def inject_canvas_export_implementations() -> None:
    """
    Replace abstract canvas export functions in superset_core.canvas.export with
    concrete implementations from Superset.
    """
    import superset_core.canvas.export as core_canvas_export_module

    from superset.canvas.export import (
        can_export_canvas,
        can_export_data,
        describe_canvas_export,
        iter_canvas_widget_results,
        run_canvas_widget,
    )

    core_canvas_export_module.run_canvas_widget = run_canvas_widget
    core_canvas_export_module.iter_canvas_widget_results = iter_canvas_widget_results
    core_canvas_export_module.describe_canvas_export = describe_canvas_export
    core_canvas_export_module.can_export_canvas = can_export_canvas
    core_canvas_export_module.can_export_data = can_export_data


def inject_user_implementations() -> None:
    """
    Replace abstract user functions in superset_core.common.users with concrete
    implementations from Superset.
    """
    import superset_core.common.users as core_users_module

    from superset.daos.user import UserDAO
    from superset.utils.core import override_user

    @contextmanager
    def _as_user(user_id: int) -> Iterator[None]:
        user = UserDAO.find_by_id(user_id)
        if user is None:
            raise ValueError(f"User {user_id} does not exist")
        # A deactivated account can't log in, so it doesn't act in tasks either.
        if not user.active:
            raise ValueError(f"User {user_id} is inactive")
        with override_user(user, force=True):
            yield

    def as_user(user_id: int) -> AbstractContextManager[None]:
        return _as_user(user_id)

    core_users_module.as_user = as_user


def inject_rest_api_implementations() -> None:
    """
    Replace abstract REST API decorators in superset_core.rest_api.decorators
    with concrete implementations from Superset.
    """
    import superset_core.rest_api.decorators as core_rest_api_module

    from superset.extensions import appbuilder

    T = TypeVar("T", bound=type["RestApi"])

    def add_api(api: "type[RestApi]") -> None:
        view = appbuilder.add_api(api)
        appbuilder._add_permission(view, True)

    def api_impl(
        id: str,
        name: str,
        description: str | None = None,
        resource_name: str | None = None,
    ) -> Callable[[T], T]:
        def decorator(api_class: T) -> T:
            # Check for ambient extension context
            context = get_current_extension_context()

            if context:
                # EXTENSION CONTEXT
                base_path = (
                    f"/extensions/{context.extension.publisher}/"
                    f"{context.extension.name}"
                )
                prefixed_id = (
                    f"extensions.{context.extension.publisher}."
                    f"{context.extension.name}.{id}"
                )

            else:
                # HOST CONTEXT
                base_path = "/api/v1"
                prefixed_id = id

            # Add resource_name to path for both contexts
            if resource_name:
                base_path += f"/{resource_name}"

            # Set route base and register immediately
            api_class.route_base = base_path
            api_class._api_id = prefixed_id
            api_class._api_metadata = {
                "id": prefixed_id,
                "name": name,
                "description": description,
                "resource_name": resource_name,
                "is_extension": context is not None,
                "context": context,
            }

            if context is not None:
                # Record the resource so role sync keeps its permissions off
                # stock Gamma and Alpha. `_is_gamma_pvm` is a denylist, so
                # anything the host does not recognise -- which is every
                # extension resource -- would otherwise be granted to them on
                # the next `superset init`, and a page gated on one of these
                # permissions would quietly stop being gated.
                #
                # Done here because this is where the host knows the
                # registration came from an extension, and it covers every
                # extension permission rather than only the ones a page
                # happens to name.
                #
                # Written *before* Flask-AppBuilder publishes the permission.
                # `add_permission_view_menu` commits each PVM as it creates
                # it, so recording afterwards leaves a window where another
                # process's `superset init` sees the permission while the
                # record is still absent -- and role sync persists what it
                # grants, so a record arriving later does not take those
                # grants back until the next init. Recording first means a
                # reader sees either neither or the record first, and a
                # record naming a resource that never got published costs
                # nothing: role sync only consults it for permissions that
                # exist.
                #
                # The name is the one FAB resolves to. `class_permission_name`
                # is a class attribute, defaulted in `BaseApi.__init__` to
                # `class_permission_name or self.__class__.__name__`, so it
                # can be read off the class before instantiation.
                register_extension_resource(
                    getattr(api_class, "class_permission_name", None)
                    or api_class.__name__
                )

            # Register with Flask-AppBuilder immediately
            view = appbuilder.add_api(api_class)
            appbuilder._add_permission(view, True)

            if context is not None:
                # Belt and braces: if FAB ever resolves the name differently
                # from the line above, record what it actually used too,
                # rather than silently leaving that resource unrecognised.
                resolved = view.class_permission_name or type(view).__name__
                register_extension_resource(resolved)

            return api_class

        return decorator

    # Replace core implementations with unified API decorator
    core_rest_api_module.api = api_impl


def inject_model_session_implementation() -> None:
    """
    Replace abstract get_session function in superset_core.common.models with concrete
    implementation from Superset.
    """
    import superset_core.common.models as core_models_module

    def get_session() -> scoped_session:
        from superset import db

        return db.session

    core_models_module.get_session = get_session


def inject_semantic_layer_implementations() -> None:
    """
    Replace abstract semantic layer decorator in
    superset_core.semantic_layers.decorators with a concrete implementation
    that registers classes in the contributions registry.
    """
    import superset_core.semantic_layers.decorators as core_sl_module

    import superset.extensions.context as context_module
    from superset.semantic_layers.display import (
        clean_short_name,
        ExtensionRef,
        resolve_logo_url,
    )
    from superset.semantic_layers.registry import registry

    def semantic_layer_impl(
        id: str,
        name: str,
        description: str | None = None,
        short_name: str | None = None,
        logo: str | None = None,
        **unsupported: Any,
    ) -> Callable[[Any], Any]:
        def decorator(cls: Any) -> Any:
            extension: ExtensionRef | None = None
            if context := context_module.get_current_extension_context():
                extension = ExtensionRef(
                    publisher=context.extension.publisher,
                    name=context.extension.name,
                    version=context.extension.version,
                )
                prefixed_id = f"extensions.{extension.publisher}.{extension.name}.{id}"
            else:
                prefixed_id = id

            if unsupported:
                # Registration arguments are display metadata that is safe to
                # ignore, so a provider built against a newer superset-core
                # still loads here. Behavior belongs on the provider class.
                logger.warning(
                    "Semantic layer %r passed registration arguments this "
                    "Superset version does not support (or misspelled them); "
                    "ignoring: %r",
                    prefixed_id,
                    sorted(unsupported),
                )

            cls.name = name
            cls.description = description
            cls.short_name = clean_short_name(short_name, prefixed_id)
            cls.logo_url = resolve_logo_url(logo, prefixed_id, extension)
            cls._semantic_layer_id = prefixed_id
            registry[prefixed_id] = cls
            return cls

        return decorator

    core_sl_module.semantic_layer = semantic_layer_impl  # type: ignore[assignment]


def inject_widget_implementations() -> None:
    """
    Replace the abstract widget decorator in ``superset_core.widgets.decorators``
    with a concrete implementation that registers widget control sets in the
    host registry, then register the built-in widgets.

    Registration raises on a genuine ``widget_type`` collision (naming both the
    existing and the new class) so a careless or malicious extension cannot
    silently replace another widget's schema; extension registrations are
    namespaced by publisher/name, mirroring semantic layers.

    A widget whose static schema fails to build (see ``validate_control_schema``
    below) raises the same way — deliberately: this is meant to be a loud,
    fail-at-import check, not one an author can silently ship past. For a
    built-in widget that failure aborts application startup (as any other
    error importing ``superset.widgets.builtin`` would). For an
    extension-registered widget, the raise unwinds through that extension's own
    backend entrypoint import — `init_extensions`'s per-extension `try/except`
    (in `superset/initialization/__init__.py`) catches it there, so one
    broken widget's schema disables that whole extension's backend for this
    process (any other widget or route the same entrypoint module would have
    registered after it never runs), not just Superset overall or just the
    one widget — the same containment boundary a collision in an extension's
    own widget already has.

    Built-ins are imported here — *after* the decorator is concrete — because
    ``superset.widgets.types_api`` is imported during ``init_views()``, which runs
    before this injection. This mirrors how the MCP layer imports its host tool
    modules only after injecting ``@tool``.
    """
    import superset_core.widgets as core_widgets_pkg
    import superset_core.widgets.decorators as core_widgets_decorators

    from superset.widgets.registry import registry

    def widget_impl(
        widget_type: str,
        name: str,
        description: str | None = None,
    ) -> Callable[[Any], Any]:
        def decorator(cls: Any) -> Any:
            if context := get_current_extension_context():
                key = (
                    f"extensions.{context.extension.publisher}."
                    f"{context.extension.name}.{widget_type}"
                )
            else:
                key = widget_type

            existing = registry.get(key)
            if existing is not None and existing is not cls:
                raise ValueError(
                    f"Widget type {key!r} is already registered by "
                    f"{existing.__module__}.{existing.__qualname__}; "
                    f"{cls.__module__}.{cls.__qualname__} cannot replace it."
                )

            cls.widget_type = key
            cls.name = name
            cls.description = description or ""
            registry[key] = cls
            try:
                # Validate the static schema and dependency graph at import
                # time. Runtime enrichers may perform permission-scoped data
                # lookups, so they must wait until a request user exists.
                cls.validate_control_schema()
                cls.validate_contract()
            except Exception:
                registry.pop(key, None)
                raise
            return cls

        return decorator

    # Rebind on both the decorators module and the package re-export, so a
    # consumer using either `from superset_core.widgets import widget` or
    # `from superset_core.widgets.decorators import widget` resolves to the
    # concrete implementation after injection.
    core_widgets_decorators.widget = widget_impl  # type: ignore[assignment]
    core_widgets_pkg.widget = widget_impl  # type: ignore[assignment]

    # Register the built-in widgets now that the decorator is concrete (their
    # module applies @widget at import time).
    import superset.widgets.builtin  # noqa: F401  pylint: disable=unused-import


def inject_canvas_implementations() -> None:  # noqa: C901
    """
    Replace the abstract lookups in ``superset_core.canvas.placements`` with
    the host's: a placement's saved widget, read with the canvas's access
    rules (the role's ``can_read`` on Canvas and the object-level access to
    the canvas, draft or version), and which saved widgets the current user
    may change. The resolver
    canvases use reads widgets without an access filter, as a canvas grants
    read access to what it places, so it stays the host's own.
    """
    from collections.abc import Iterable

    import superset_core.canvas.placements as core_placements_module
    from superset_core.canvas import StoredWidget
    from superset_core.canvas.placements import PlacementNotFoundError

    def canvases_readable() -> bool:
        """
        The route-level gate the canvas's own read routes apply, the
        ``can_read`` on Canvas that ``@protect()`` enforces, which an
        extension's own route permission says nothing about. The object-level
        gate is ``load_placement``'s.
        """
        from superset.extensions import feature_flag_manager, security_manager

        return feature_flag_manager.is_feature_enabled(
            "CANVAS"
        ) and security_manager.can_access("can_read", "Canvas")

    def load_placed_widget(
        canvas_id: str,
        placement_id: str,
        draft_token: str | None = None,
        *,
        version: str | None = None,
    ) -> tuple[str, StoredWidget]:
        from superset.commands.canvas.placement_data import load_placement
        from superset.commands.exceptions import ForbiddenError, ObjectNotFoundError
        from superset.extensions import security_manager

        if not canvases_readable():
            raise PlacementNotFoundError(placement_id)
        # Reading a draft needs what the canvas's draft routes need.
        if draft_token and not security_manager.can_access("can_write", "Canvas"):
            raise PlacementNotFoundError(placement_id)
        # A draft wins over a version, so only the one that is read is parsed.
        try:
            version_uuid = UUID(version) if version and not draft_token else None
        except ValueError as ex:
            raise PlacementNotFoundError(placement_id) from ex
        try:
            placement = load_placement(
                canvas_id, placement_id, draft_token, version_uuid
            )
        except (ObjectNotFoundError, ForbiddenError) as ex:
            raise PlacementNotFoundError(placement_id) from ex
        if placement.widget_id is None or placement.widget is None:
            raise PlacementNotFoundError(placement_id)
        return placement.widget_id, placement.widget

    def editable_widgets(
        widget_ids: Iterable[str], draft_token: str | None = None
    ) -> set[str]:
        from superset.canvas.definition.registry import get_widget_resolver
        from superset.commands.canvas.draft import load_draft
        from superset.commands.exceptions import ForbiddenError, ObjectNotFoundError
        from superset.extensions import security_manager

        # Changing a placed widget goes through the canvas write routes.
        if not canvases_readable() or not security_manager.can_access(
            "can_write", "Canvas"
        ):
            return set()
        if not draft_token:
            return get_widget_resolver().editable(widget_ids)
        # The draft's resolver counts the widgets the draft created as the
        # caller's, as it does when the draft's placements are read.
        try:
            return load_draft(draft_token).resolver().editable(widget_ids)
        except (ObjectNotFoundError, ForbiddenError):
            return set()

    core_placements_module.load_placed_widget = load_placed_widget
    core_placements_module.editable_widgets = editable_widgets


def inject_storage_implementations() -> None:
    """
    Replace abstract storage classes in superset_core.extensions.storage with concrete
    implementations from Superset.
    """
    import superset_core.extensions.storage.dao as core_storage_dao
    import superset_core.extensions.storage.ephemeral as core_ephemeral_state
    import superset_core.extensions.storage.models as core_storage_models
    import superset_core.extensions.storage.persistent as core_persistent_state

    from superset.extensions.storage.ephemeral import EphemeralState
    from superset.extensions.storage.persistent import PersistentState
    from superset.extensions.storage.persistent_dao import ExtensionStorageDAO
    from superset.extensions.storage.persistent_model import ExtensionStorage

    # Replace abstract classes with concrete implementations
    core_ephemeral_state.EphemeralState = EphemeralState  # type: ignore[misc,assignment]
    core_persistent_state.PersistentState = PersistentState  # type: ignore[misc,assignment]
    core_storage_models.ExtensionStorageEntry = ExtensionStorage  # type: ignore[misc,assignment]
    core_storage_dao.ExtensionStorageDAO = ExtensionStorageDAO  # type: ignore[misc,assignment]


def inject_extension_context() -> None:
    """
    Replace abstract get_context in superset_core.extensions.context
    with concrete implementation from Superset.
    """
    import superset_core.extensions.context as core_context

    from superset.extensions.context import get_context

    core_context.get_context = get_context


def initialize_core_api_dependencies() -> None:
    """
    Initialize all dependency injections for the superset-core API.

    This should be called during Superset initialization to replace
    abstract classes and functions with concrete implementations.
    """
    inject_dao_implementations()
    inject_model_implementations()
    inject_model_session_implementation()
    inject_query_implementations()
    inject_task_implementations()
    inject_canvas_export_implementations()
    inject_user_implementations()
    inject_rest_api_implementations()
    inject_semantic_layer_implementations()
    inject_widget_implementations()
    inject_canvas_implementations()
    inject_storage_implementations()
    inject_extension_context()

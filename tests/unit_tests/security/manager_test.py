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

# pylint: disable=invalid-name, unused-argument, redefined-outer-name

import json  # noqa: TID251
import logging
from functools import partial
from types import SimpleNamespace
from typing import Any, cast, Optional
from unittest.mock import MagicMock

import pytest
from flask import current_app
from flask_appbuilder.actions import ActionItem
from flask_appbuilder.const import (
    AUTH_DB,
    AUTH_LDAP,
    AUTH_OAUTH,
    AUTH_REMOTE_USER,
    AUTH_SAML,
)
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
from flask_appbuilder.security.views import ResetMyPasswordView, ResetPasswordView
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session
from werkzeug.exceptions import NotFound

from superset.common.chart_data import ChartDataResultType
from superset.common.query_context import QueryContext
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import Database, SqlaTable
from superset.constants import EMPTY_FILTER_SQL_EXPRESSION
from superset.errors import SupersetErrorType
from superset.exceptions import (
    OAuth2Error,
    OAuth2RedirectError,
    SupersetSecurityException,
)
from superset.extensions import appbuilder
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.security import manager as security_manager_module
from superset.security.manager import (
    _collect_sortable_identifiers,
    freeze_value,
    query_context_modified,
    SupersetSecurityManager,
)
from superset.sql.parse import Table
from superset.superset_typing import AdhocColumn, AdhocMetric
from superset.utils.core import DatasourceName, DatasourceType, override_user
from tests.integration_tests.conftest import with_feature_flags


def test_security_manager(app_context: None) -> None:
    """
    Test that the security manager can be built.
    """
    sm = SupersetSecurityManager(appbuilder)
    assert sm


def test_is_guest_user_no_jwt_returns_false_without_raising(
    app_context: None, mocker: MockerFixture
) -> None:
    """
    ``is_guest_user`` must not propagate ``NoAuthorizationError``.

    Resolving the current user on a request with no JWT and no guest token
    invokes the app's request loader, which lets ``verify_jwt_in_request``
    raise ``NoAuthorizationError``. When ``is_guest_user`` runs before auth
    (e.g. error sanitization while handling an unrelated HTTPException) that
    raise would escape as an unhandled exception. Such a request cannot be an
    embedded guest viewer, so the method must return ``False`` instead.
    """
    from flask_jwt_extended.exceptions import NoAuthorizationError

    mocker.patch(
        "superset.is_feature_enabled",
        side_effect=lambda feature: feature == "EMBEDDED_SUPERSET",
    )
    mocker.patch(
        "superset.security.manager.get_current_user",
        side_effect=NoAuthorizationError("Missing JWT in cookies or headers"),
    )

    assert SupersetSecurityManager.is_guest_user() is False


def _register_views_with_mock_appbuilder(
    mocker: MockerFixture,
    auth_type: int,
    auth_user_registration: bool = False,
    register_superset_registeruser_view: bool = False,
) -> MagicMock:
    """
    Build a SupersetSecurityManager bound to a fresh mock appbuilder and call
    register_views() on it, with FlaskAppBuilder's own register_views (the
    super() call, which does its own large auth_type dispatch and permission
    registration) stubbed out so the test stays scoped to just the override.
    Returns the mock appbuilder so the caller can inspect what got registered.
    """
    from flask import current_app

    # patch.dict restores the previous config values on teardown, so these
    # overrides don't leak into other tests sharing the module-scoped app.
    mocker.patch.dict(
        current_app.config,
        {
            "AUTH_TYPE": auth_type,
            "AUTH_USER_REGISTRATION": auth_user_registration,
            "AUTH_RATE_LIMITED": False,
        },
    )

    mock_appbuilder = mocker.MagicMock()
    mock_appbuilder.baseviews = []
    mock_appbuilder.menu.get_list.return_value = []

    sm = SupersetSecurityManager.__new__(SupersetSecurityManager)
    sm.appbuilder = mock_appbuilder
    sm.register_superset_auth_view = True
    sm.register_superset_registeruser_view = register_superset_registeruser_view
    sm.userstatschartview = None

    mocker.patch(
        "flask_appbuilder.security.sqla.manager.SecurityManager.register_views",
        autospec=True,
    )

    sm.register_views()
    return mock_appbuilder


def test_register_views_does_not_shadow_auth_remote_user(
    app_context: None, mocker: MockerFixture
) -> None:
    """
    AUTH_REMOTE_USER must not register SupersetAuthView at "/login/".

    AuthRemoteUserView performs a silent, header-driven login with no
    interactive UI. SupersetAuthView (the SPA login shell) previously
    registered at the same route unconditionally and always won the routing
    dispatch, so the remote-user header was never even checked -- reported in
    apache/superset#36117 as a regression from the frontend login migration
    (#31590). See also the related opt-out added in #39098.
    """
    from superset.views.auth import SupersetAuthView

    mock_appbuilder = _register_views_with_mock_appbuilder(mocker, AUTH_REMOTE_USER)

    registered = [
        call.args[0] for call in mock_appbuilder.add_view_no_menu.call_args_list
    ]
    assert SupersetAuthView not in registered


def test_register_views_still_registers_superset_auth_view_for_db_auth(
    app_context: None, mocker: MockerFixture
) -> None:
    """
    Control case: AUTH_DB (the common, interactive case) is unaffected --
    SupersetAuthView still registers at "/login/" as before.
    """
    from superset.views.auth import SupersetAuthView

    mock_appbuilder = _register_views_with_mock_appbuilder(mocker, AUTH_DB)

    registered = [
        call.args[0] for call in mock_appbuilder.add_view_no_menu.call_args_list
    ]
    assert SupersetAuthView in registered


@pytest.mark.parametrize(
    "auth_type,auth_user_registration",
    [
        (AUTH_LDAP, True),
        (AUTH_REMOTE_USER, True),
        (AUTH_SAML, True),
        (AUTH_DB, False),
    ],
)
def test_register_views_does_not_register_registeruser_view(
    app_context: None,
    mocker: MockerFixture,
    auth_type: int,
    auth_user_registration: bool,
) -> None:
    """
    SupersetRegisterUserView must only register where self-registration works.

    FlaskAppBuilder wires the "/register/form" handler that the page posts to
    only for AUTH_DB and AUTH_OAUTH, and only when AUTH_USER_REGISTRATION is
    set. LDAP/SAML/AUTH_REMOTE_USER deployments must set AUTH_USER_REGISTRATION
    anyway so users get provisioned on first login, which used to publish a
    public "/register/" form that submits to a 404 -- reported in
    apache/superset#37100.
    """
    from superset.views.auth import SupersetRegisterUserView

    mock_appbuilder = _register_views_with_mock_appbuilder(
        mocker,
        auth_type,
        auth_user_registration=auth_user_registration,
        register_superset_registeruser_view=True,
    )

    registered = [
        call.args[0] for call in mock_appbuilder.add_view_no_menu.call_args_list
    ]
    assert SupersetRegisterUserView not in registered


@pytest.mark.parametrize("auth_type", [AUTH_DB, AUTH_OAUTH])
def test_register_views_registers_registeruser_view_for_self_registration(
    app_context: None, mocker: MockerFixture, auth_type: int
) -> None:
    """
    Control case: the auth types FlaskAppBuilder registers a register-user view
    for still get the "/register/" page when AUTH_USER_REGISTRATION is set.
    """
    from superset.views.auth import SupersetRegisterUserView

    mock_appbuilder = _register_views_with_mock_appbuilder(
        mocker,
        auth_type,
        auth_user_registration=True,
        register_superset_registeruser_view=True,
    )

    registered = [
        call.args[0] for call in mock_appbuilder.add_view_no_menu.call_args_list
    ]
    assert SupersetRegisterUserView in registered


@pytest.fixture
def stored_metrics() -> list[AdhocMetric]:
    """
    Return a list of metrics.
    """
    return [
        {
            "column": None,
            "expressionType": "SQL",
            "hasCustomLabel": False,
            "label": "COUNT(*) + 1",
            "sqlExpression": "COUNT(*) + 1",
        },
    ]


@pytest.fixture
def stored_columns() -> list[AdhocColumn]:
    """
    Return a list of columns.
    """
    return [
        {
            "label": "My column",
            "sqlExpression": "UPPER(name)",
        },
    ]


def test_raise_for_access_guest_user_ok(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
    stored_columns: list[AdhocColumn],
) -> None:
    """
    Test that guest user can submit an unmodified chart payload.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "metrics": stored_metrics,
        "columns": stored_columns,
    }

    query_context.form_data = {
        "slice_id": 42,
        "metrics": stored_metrics,
        "columns": stored_columns,
    }
    query_context.queries = [QueryObject(metrics=stored_metrics)]  # type: ignore
    sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_ok_subset(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
    stored_columns: list[AdhocColumn],
) -> None:
    """
    Test that guest user can submit a request of a subset of the metrics/columns.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "metrics": stored_metrics,
        "columns": stored_columns,
    }

    query_context.form_data = {
        "slice_id": 42,
        "metrics": [],
        "columns": [],
    }
    query_context.queries = [QueryObject(metrics=stored_metrics)]  # type: ignore
    sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_deck_multi_child_requires_child_datasource(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    The deck.gl multi-layer child leg must bind the requested datasource to
    the child chart: a valid parent/child pair does not authorize querying
    an arbitrary dataset.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "can_access_schema", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=False)
    mocker.patch.object(sm, "can_access_dashboard", return_value=True)
    mocker.patch.object(sm, "get_current_guest_user_if_guest", return_value=None)
    mocker.patch(
        "superset.is_feature_enabled",
        side_effect=lambda feature: feature == "EMBEDDED_SUPERSET",
    )
    mocker.patch(
        "superset.security.manager.query_context_modified",
        return_value=False,
    )

    child_datasource: MagicMock = mocker.MagicMock(id=7, type="table")
    child_datasource.column_names = ["LON", "LAT"]
    other_datasource: MagicMock = mocker.MagicMock(id=8, type="table")

    parent_slc = mocker.MagicMock()
    parent_slc.params = json.dumps({"viz_type": "deck_multi", "deck_slices": [42]})
    child_slc = mocker.MagicMock()
    child_slc.datasource = child_datasource
    child_slc.datasource_id = 7
    child_slc.datasource_type = "table"

    dashboard = mocker.MagicMock()
    dashboard.slices = [parent_slc]

    query_mock = mocker.patch.object(sm.session, "query")
    query_mock.return_value.filter.return_value.one_or_none.side_effect = [
        dashboard,
        parent_slc,
        child_slc,
        dashboard,
        parent_slc,
        child_slc,
    ]

    query_context = mocker.MagicMock()
    query_context.form_data = {
        "dashboardId": 10,
        "slice_id": 42,
        "parent_slice_id": 41,
    }

    # Requesting the child's own datasource is allowed.
    query_context.datasource = child_datasource
    sm.raise_for_access(query_context=query_context)

    # The same chart context with any other datasource is rejected.
    query_context.datasource = other_datasource
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query_context=query_context)


@pytest.mark.parametrize("result_type", ["samples", "drill_detail"])
def test_raise_for_access_guest_user_deck_multi_child_row_expanding_rejected(
    mocker: MockerFixture,
    app_context: None,
    result_type: str,
) -> None:
    """
    A layer request reached through a valid container is still limited to the
    result types the layer renders: asking the layer for ``samples`` or
    ``drill_detail`` is rejected before any datasource lookup, while the
    ``results`` request ``Multi.tsx`` sends keeps working.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "can_access_schema", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=False)
    mocker.patch.object(sm, "can_access_dashboard", return_value=True)
    mocker.patch.object(sm, "get_current_guest_user_if_guest", return_value=None)
    mocker.patch(
        "superset.is_feature_enabled",
        side_effect=lambda feature: feature == "EMBEDDED_SUPERSET",
    )

    child_datasource: MagicMock = mocker.MagicMock(id=7, type="table")
    child_datasource.column_names = ["LON", "LAT"]
    parent_slc = mocker.MagicMock()
    parent_slc.params = json.dumps({"viz_type": "deck_multi", "deck_slices": [42]})
    child_slc = mocker.MagicMock(datasource_id=7, datasource_type="table")
    dashboard = mocker.MagicMock()
    dashboard.slices = [parent_slc]

    query_mock = mocker.patch.object(sm.session, "query")
    query_mock.return_value.filter.return_value.one_or_none.side_effect = [
        dashboard,
        parent_slc,
        child_slc,
    ]

    query_context = mocker.MagicMock()
    query_context.slice_ = None
    query_context.datasource = child_datasource
    query_context.result_type = "results"
    query_context.form_data = {
        "dashboardId": 10,
        "slice_id": 42,
        "parent_slice_id": 41,
    }
    query_context.queries = [
        SimpleNamespace(columns=["LON", "LAT"], metrics=[], result_type=None)
    ]

    # The request Multi.tsx sends for the layer is granted.
    sm.raise_for_access(query_context=query_context)

    query_context.queries[0].result_type = result_type
    with pytest.raises(SupersetSecurityException) as excinfo:
        sm.raise_for_access(query_context=query_context)
    assert (
        excinfo.value.error.error_type
        == SupersetErrorType.DASHBOARD_SECURITY_ACCESS_ERROR
    )


def test_raise_for_access_guest_user_tampered_id(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    Test that guest user cannot modify the chart ID.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "metrics": stored_metrics,
    }

    query_context.form_data = {
        "slice_id": 43,
        "metrics": stored_metrics,
    }
    query_context.queries = [QueryObject(metrics=stored_metrics)]  # type: ignore
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_tampered_form_data_metrics(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    Test that guest user cannot modify metrics in the form data.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "metrics": stored_metrics,
    }

    tampered_metrics = [
        {
            "column": None,
            "expressionType": "SQL",
            "hasCustomLabel": False,
            "label": "COUNT(*) + 2",
            "sqlExpression": "COUNT(*) + 2",
        }
    ]

    query_context.form_data = {
        "slice_id": 42,
        "metrics": tampered_metrics,
    }
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_tampered_form_data_columns(
    mocker: MockerFixture,
    app_context: None,
    stored_columns: list[AdhocColumn],
) -> None:
    """
    Test that guest user cannot modify columns in the form data.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": stored_columns,
    }

    tampered_columns = [
        {
            "label": "My column",
            "sqlExpression": "list_secret()",
            "expressionType": "SQL",
        },
    ]

    query_context.form_data = {
        "slice_id": 42,
        "columns": tampered_columns,
    }
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_tampered_form_data_groupby(
    mocker: MockerFixture,
    app_context: None,
    stored_columns: list[AdhocColumn],
) -> None:
    """
    Test that guest user cannot modify groupby in the form data.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "groupby": stored_columns,
    }

    tampered_columns = [
        {
            "label": "My column",
            "sqlExpression": "list_secret()",
            "expressionType": "SQL",
        },
    ]

    query_context.form_data = {
        "slice_id": 42,
        "columns": tampered_columns,
    }
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_tampered_queries_metrics(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    Test that guest user cannot modify metrics in the queries.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "metrics": stored_metrics,
    }

    tampered_metrics = [
        {
            "column": None,
            "expressionType": "SQL",
            "hasCustomLabel": False,
            "label": "COUNT(*) + 2",
            "sqlExpression": "COUNT(*) + 2",
        }
    ]

    query_context.form_data = {
        "slice_id": 42,
        "metrics": stored_metrics,
    }
    query_context.queries = [QueryObject(metrics=tampered_metrics)]  # type: ignore
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_tampered_queries_columns(
    mocker: MockerFixture,
    app_context: None,
    stored_columns: list[AdhocColumn],
) -> None:
    """
    Test that guest user cannot modify columns in the queries.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": stored_columns,
    }

    tampered_columns = [
        {
            "label": "My column",
            "sqlExpression": "list_secret()",
            "expressionType": "SQL",
        }
    ]

    query_context.form_data = {
        "slice_id": 42,
        "columns": stored_columns,
    }
    query_context.queries = [QueryObject(metrics=tampered_columns)]  # type: ignore
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query_context=query_context)


def _base_axis_physical_column(name: str, time_grain: str = "P1D") -> dict[str, Any]:
    """
    The synthesized x-axis column ``normalizeTimeColumn`` emits for a *physical*
    x-axis (see superset-ui-core ``normalizeTimeColumn.ts``): a pure column
    reference wrapped with the BASE_AXIS markers and the chart's time grain.
    """
    return {
        "timeGrain": time_grain,
        "columnType": "BASE_AXIS",
        "sqlExpression": name,
        "label": name,
        "expressionType": "SQL",
        "isColumnReference": True,
    }


def _guest_query(columns: list[Any], metrics: list[AdhocMetric]) -> QueryObject:
    """A QueryObject carrying the given columns/metrics, as a guest request would."""
    return QueryObject(columns=columns, metrics=metrics)  # type: ignore[arg-type]


def test_raise_for_access_guest_user_ok_base_axis_physical_x_axis(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    A guest may load a chart whose saved ``query_context`` is NULL and whose
    x-axis is a physical column. ``normalizeTimeColumn`` sends the x-axis as a
    synthesized ``BASE_AXIS`` column that never appears verbatim in the stored
    ``params`` (the x-axis lives under its own ``x_axis`` control), so before the
    carve-out this legitimate load was rejected with a 403.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.queries = [
        _guest_query([_base_axis_physical_column("order_date")], stored_metrics)
    ]
    sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_ok_base_axis_adhoc_x_axis(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    Same as above for an *adhoc* x-axis: ``normalizeTimeColumn`` copies the saved
    adhoc column and adds the BASE_AXIS markers, so the request carries the saved
    x-axis plus synthesized decorations and must not read as tampering.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    adhoc_x_axis: dict[str, Any] = {
        "label": "order month",
        "sqlExpression": "DATE_TRUNC('month', order_date)",
        "expressionType": "SQL",
    }
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "x_axis": adhoc_x_axis,
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "x_axis": adhoc_x_axis,
        "metrics": stored_metrics,
        "columns": [],
    }
    synthesized = {"timeGrain": "P1M", "columnType": "BASE_AXIS", **adhoc_x_axis}
    query_context.queries = [_guest_query([synthesized], stored_metrics)]
    sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_base_axis_forged_column_reference(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    The BASE_AXIS carve-out must not become a smuggling channel: a column tagged
    ``BASE_AXIS`` that references a column the chart never exposed is still
    rejected. Here the forged reference points at ``secret_col`` while the stored
    x-axis is ``order_date``.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.queries = [
        _guest_query([_base_axis_physical_column("secret_col")], stored_metrics)
    ]
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_base_axis_forged_adhoc_expression(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    A BASE_AXIS-tagged adhoc column whose SQL body differs from the saved x-axis
    is rejected: tagging free-form SQL as BASE_AXIS must not authorize it.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    adhoc_x_axis: dict[str, Any] = {
        "label": "order month",
        "sqlExpression": "DATE_TRUNC('month', order_date)",
        "expressionType": "SQL",
    }
    forged = {
        "timeGrain": "P1M",
        "columnType": "BASE_AXIS",
        "label": "order month",
        "sqlExpression": "list_secret()",
        "expressionType": "SQL",
    }
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "x_axis": adhoc_x_axis,
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "x_axis": adhoc_x_axis,
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.queries = [_guest_query([forged], stored_metrics)]
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_ok_base_axis_stale_query_context(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    A chart with a *stale* (non-NULL) saved ``query_context`` from an older
    frontend that predates the BASE_AXIS column still loads: the x-axis carve-out
    is sourced from ``params`` rather than the stored ``query_context``, so a
    stored context that lacks the synthesized column does not reject the guest.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = json.dumps(
        {"queries": [{"columns": [], "metrics": stored_metrics}]}
    )
    query_context.slice_.params_dict = {
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.queries = [
        _guest_query([_base_axis_physical_column("order_date")], stored_metrics)
    ]
    sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_ok_base_axis_orderby(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    A guest may sort an embedded chart by its own temporal x-axis, which the
    frontend sends as the synthesized BASE_AXIS column in the order-by term.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    base_axis = _base_axis_physical_column("order_date")
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
        "orderby": [[base_axis, True]],
    }
    query_context.queries = [_guest_query([base_axis], stored_metrics)]
    sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_base_axis_orderby_forged(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    The order-by carve-out is bounded: sorting by a BASE_AXIS-tagged column that
    references a column the chart never exposed is still rejected.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
        "orderby": [[_base_axis_physical_column("secret_col"), True]],
    }
    query_context.queries = [
        _guest_query([_base_axis_physical_column("order_date")], stored_metrics)
    ]
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_ok_base_axis_multiple_queries(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    The carve-out applies across every query in the request: a chart that issues
    more than one query (each carrying the synthesized BASE_AXIS x-axis) loads.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    base_axis = _base_axis_physical_column("order_date")
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.queries = [
        _guest_query([base_axis], stored_metrics),
        _guest_query([base_axis], stored_metrics),
    ]
    sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_ok_x_axis_reused_in_columns(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    The stored x-axis is an allowed column even when requested verbatim (not
    BASE_AXIS-wrapped): the x-axis dimension is not listed under ``columns`` in
    ``params`` but is a legitimate selectable dimension.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    adhoc_x_axis: dict[str, Any] = {
        "label": "order month",
        "sqlExpression": "DATE_TRUNC('month', order_date)",
        "expressionType": "SQL",
    }
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "x_axis": adhoc_x_axis,
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "x_axis": adhoc_x_axis,
        "metrics": stored_metrics,
        "columns": [adhoc_x_axis],
    }
    query_context.queries = [_guest_query([adhoc_x_axis], stored_metrics)]
    sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_base_axis_non_string_sql_rejected(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    A BASE_AXIS column with a non-string ``sqlExpression`` does not take the
    physical-reference shortcut; it falls back to the dict comparison, matches no
    stored value, and is rejected without raising an unexpected error.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    forged = {
        "columnType": "BASE_AXIS",
        "isColumnReference": True,
        "sqlExpression": ["order_date"],
        "label": "order_date",
    }
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.queries = [_guest_query([forged], stored_metrics)]
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_logs_rejection_reason(
    mocker: MockerFixture,
    app_context: None,
    caplog: pytest.LogCaptureFixture,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    A rejected guest payload is logged server-side with which comparator objected
    and whether the stored query_context was present, and without any payload
    values (so column names / SQL are not leaked into logs).
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {"columns": [], "metrics": stored_metrics}
    query_context.form_data = {
        "slice_id": 42,
        "columns": [
            {
                "label": "secret",
                "sqlExpression": "secret_col",
                "expressionType": "SQL",
            }
        ],
        "metrics": stored_metrics,
    }
    query_context.queries = [_guest_query([], stored_metrics)]

    with caplog.at_level(logging.WARNING, logger="superset.security.manager"):
        with pytest.raises(SupersetSecurityException):
            sm.raise_for_access(query_context=query_context)

    assert "columns/metrics/group-by" in caplog.text
    assert "stored query_context missing" in caplog.text
    # The rejected column name / SQL must not be logged.
    assert "secret_col" not in caplog.text


def test_raise_for_access_guest_user_ok_base_axis_in_form_data(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    The carve-out applies to the ``form_data`` comparison too, not only the
    per-query one: a BASE_AXIS x-axis carried in ``form_data["columns"]`` is
    recognized as the stored x-axis.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    base_axis = _base_axis_physical_column("order_date")
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [base_axis],
    }
    query_context.queries = [_guest_query([base_axis], stored_metrics)]
    sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_ok_base_axis_groupby(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    The x-axis carve-out also applies to the ``groupby`` key, not only
    ``columns``.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    base_axis = _base_axis_physical_column("order_date")
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "groupby": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "groupby": [base_axis],
    }
    query_context.queries = [_guest_query([], stored_metrics)]
    sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_ok_bare_string_x_axis_in_columns(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    A physical (bare-string) x-axis requested verbatim as a column is allowed by
    the x_axis carve-out, without any BASE_AXIS wrapping.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": ["order_date"],
    }
    query_context.queries = [_guest_query(["order_date"], stored_metrics)]
    sm.raise_for_access(query_context=query_context)


def test_raise_for_access_guest_user_base_axis_in_metrics_rejected(
    mocker: MockerFixture,
    app_context: None,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    The carve-out is column-only: a metric tagged BASE_AXIS is not collapsed, so
    it must exact-match a stored metric and an unrelated one is still rejected.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access", return_value=True)

    forged_metric = {
        "columnType": "BASE_AXIS",
        "isColumnReference": True,
        "sqlExpression": "SUM(revenue)",
        "label": "SUM(revenue)",
        "expressionType": "SQL",
    }
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "x_axis": "order_date",
        "metrics": stored_metrics,
        "columns": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "metrics": [forged_metric],
    }
    query_context.queries = [_guest_query([], stored_metrics)]
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query_context=query_context)


def test_raise_for_access_query_default_schema(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that the DB default schema is used in non-qualified table names.

    For example, in Postgres, for the following query:

        > SELECT * FROM foo;

    We should check that the user has access to the `public` schema, regardless of the
    schema set in the query.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "get_schema_perm", return_value="[PostgreSQL].[public]")
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    database.get_default_schema_for_query.return_value = "public"
    query = mocker.MagicMock()
    query.catalog = None
    query.database = database
    query.sql = "SELECT * FROM ab_user"

    # user has access to `public` schema
    mocker.patch.object(sm, "can_access", return_value=True)
    assert (
        sm.raise_for_access(  # type: ignore
            database=None,
            datasource=None,
            query=query,
            query_context=None,
            table=None,
        )
        is None
    )
    sm.can_access.assert_called_with("schema_access", "[PostgreSQL].[public]")  # type: ignore

    # user has only access to `secret` schema
    mocker.patch.object(sm, "can_access", return_value=False)
    with pytest.raises(SupersetSecurityException) as excinfo:
        sm.raise_for_access(
            database=None,
            datasource=None,
            query=query,
            query_context=None,
            table=None,
        )
    assert (
        str(excinfo.value)
        == 'You need access to the following tables: "public.ab_user", '
        "'all_database_access' or 'all_datasource_access' permission"
    )


def test_raise_for_access_jinja_sql(mocker: MockerFixture, app_context: None) -> None:
    """
    Test that Jinja gets rendered to SQL.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "get_schema_perm", return_value="[PostgreSQL].[public]")
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    get_table_access_error_object = mocker.patch.object(
        sm, "get_table_access_error_object"
    )
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    database.get_default_schema_for_query.return_value = "public"
    query = mocker.MagicMock()
    query.catalog = None
    query.database = database
    query.sql = "SELECT * FROM {% if True %}ab_user{% endif %} WHERE 1=1"

    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(
            database=None,
            datasource=None,
            query=query,
            query_context=None,
            table=None,
        )

    get_table_access_error_object.assert_called_with({Table("ab_user", "public", None)})


@pytest.mark.parametrize(
    "sql, expected",
    [
        pytest.param(
            "SELECT * FROM t0, LATERAL (VALUES ((SELECT a FROM t1))) v(x)",
            {Table("t0", "public", None), Table("t1", "public", None)},
            id="lateral",
        ),
        pytest.param(
            "INSERT INTO t0 VALUES ((SELECT a FROM t1))",
            {Table("t1", "public", None)},
            id="insert",
        ),
        pytest.param(
            "CREATE TABLE x AS VALUES ((SELECT a FROM t1))",
            {Table("t1", "public", None)},
            id="ctas",
        ),
        pytest.param(
            "VALUES ((SELECT a FROM t1))",
            {Table("t1", "public", None)},
            id="values",
        ),
    ],
)
def test_raise_for_access_query_values_subquery(
    mocker: MockerFixture,
    app_context: None,
    sql: str,
    expected: set[Table],
) -> None:
    """
    Test that the tables read by a sub-query in a row of a ``VALUES`` list are
    among the tables a query is checked for.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "get_schema_perm", return_value="[PostgreSQL].[public]")
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    get_table_access_error_object = mocker.patch.object(
        sm, "get_table_access_error_object"
    )
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = mocker.MagicMock()
    database.db_engine_spec.engine = "postgresql"
    database.get_default_catalog.return_value = None
    database.get_default_schema_for_query.return_value = "public"
    query = mocker.MagicMock()
    query.catalog = None
    query.database = database
    query.sql = sql

    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(
            database=None,
            datasource=None,
            query=query,
            query_context=None,
            table=None,
        )

    get_table_access_error_object.assert_called_with(expected)


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_raise_for_access_checks_executed_sql_as_is(
    mocker: MockerFixture, app_context: None
) -> None:
    """
    A query's ``executed_sql`` is already rendered, so it is checked exactly as
    it runs: Jinja syntax left in it by the render is not rendered again.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "get_schema_perm", return_value="[PostgreSQL].[public]")
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    get_table_access_error_object = mocker.patch.object(
        sm, "get_table_access_error_object"
    )
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    database.get_default_schema_for_query.return_value = "public"
    database.db_engine_spec.engine = "postgresql"
    query = mocker.MagicMock()
    query.catalog = None
    query.database = database
    query.sql = "SELECT 1"
    query.executed_sql = (
        "SELECT * FROM ab_user /* {% if 0 %} */ "
        "UNION SELECT * FROM ab_role /* {% endif %} */"
    )

    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query)

    get_table_access_error_object.assert_called_with(
        {Table("ab_user", "public", None), Table("ab_role", "public", None)}
    )


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_raise_for_access_checks_every_statement_of_stored_script(
    mocker: MockerFixture, app_context: None
) -> None:
    """Re-validation covers every statement of a stored multi-statement script."""
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "get_schema_perm", return_value="[MySQL].[public]")
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    get_table_access_error_object = mocker.patch.object(
        sm, "get_table_access_error_object"
    )
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    database.get_default_schema_for_query.return_value = "public"
    database.db_engine_spec.engine = "mysql"
    query = mocker.MagicMock()
    query.catalog = None
    query.database = database
    query.sql = "SELECT 1"
    query.executed_sql = "SELECT * FROM ab_user WHERE id = @v"
    query.extra = {
        "executed_script": (
            "SELECT @v := MAX(id) FROM ab_role;\nSELECT * FROM ab_user WHERE id = @v"
        ),
    }

    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query)

    get_table_access_error_object.assert_called_with(
        {Table("ab_user", "public", None), Table("ab_role", "public", None)}
    )


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_raise_for_access_ignores_mutator_added_statement_of_stored_script(
    mocker: MockerFixture, app_context: None
) -> None:
    """A statement SQL_QUERY_MUTATOR prepends is not parsed as the user's SQL."""
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "get_schema_perm", return_value="[MySQL].[public]")
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    get_table_access_error_object = mocker.patch.object(
        sm, "get_table_access_error_object"
    )
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    database.get_default_schema_for_query.return_value = "public"
    database.db_engine_spec.engine = "mysql"
    query = mocker.MagicMock()
    query.catalog = None
    query.database = database
    query.sql = "SELECT a FROM t1; SELECT c FROM t"
    query.executed_sql = "SELECT c FROM t"
    query.extra = {
        "executed_script": "SET ROLE analyst\n;\nSELECT a FROM t1\n;\nSELECT c FROM t",
        "executed_script_submitted": "SELECT a FROM t1\n;\nSELECT c FROM t",
    }

    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query)

    get_table_access_error_object.assert_called_with(
        {Table("t1", "public", None), Table("t", "public", None)}
    )


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_raise_for_access_ignores_stored_script_keys_on_saved_query(
    mocker: MockerFixture, app_context: None
) -> None:
    """A saved query's user-set extra_json cannot replace the SQL that is checked."""
    from superset.models.sql_lab import SavedQuery

    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "get_schema_perm", return_value="[MySQL].[public]")
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    get_table_access_error_object = mocker.patch.object(
        sm, "get_table_access_error_object"
    )
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    database.get_default_schema_for_query.return_value = "public"
    database.db_engine_spec.engine = "mysql"
    query = mocker.MagicMock(spec=SavedQuery)
    query.catalog = None
    query.database = database
    query.schema = "public"
    query.sql = "SELECT * FROM ab_user"
    query.extra = {"executed_script": "SELECT 1"}

    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query)

    get_table_access_error_object.assert_called_with({Table("ab_user", "public", None)})


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize("force_dataset_match", [False, True])
def test_executed_sql_requires_partition_macro_table_access(
    mocker: MockerFixture, app_context: None, force_dataset_match: bool
) -> None:
    """A partition value in executed SQL hides the table read by the macro."""
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    grants = {"sales.orders"}
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda permission, name: (
            permission == "datasource_access" and name in grants
        ),
    )
    mocker.patch.object(
        SqlaTable,
        "query_datasources_by_name",
        side_effect=lambda db, name, schema, catalog: [
            _name_match_datasource(mocker, is_virtual=False, perm=f"{schema}.{name}")
        ],
    )
    database = mocker.MagicMock(backend="trino", database_name="warehouse")
    database.db_engine_spec.engine = "trino"
    database.db_engine_spec.case_insensitive_catalogs = False
    database.get_default_catalog.return_value = None
    database.get_default_schema_for_query.return_value = "sales"
    query = mocker.MagicMock(database=database, catalog=None, schema="sales")
    query.sql = (
        "SELECT * FROM orders WHERE ds = "
        "'{{ trino.latest_partition('private.partitions') }}'"
    )
    query.executed_sql = "SELECT * FROM orders WHERE ds = '2024-01-01'"

    def check_access() -> None:
        """Use the chart-data or strict SQL Lab access check."""
        sm.raise_for_access(
            query=query, force_dataset_match=force_dataset_match, allow_editorship=False
        )

    with pytest.raises(SupersetSecurityException, match=r"private\.partitions"):
        check_access()

    grants.add("private.partitions")
    check_access()

    grants.remove("sales.orders")
    with pytest.raises(SupersetSecurityException, match=r"sales\.orders"):
        check_access()


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_raise_for_access_executed_sql_denies_unauthorized_non_jinja_source(
    mocker: MockerFixture, app_context: None
) -> None:
    """
    A source that is invalid Jinja still requires access to the tables in
    the stored SQL when fetching or exporting results.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "get_schema_perm", return_value="[PostgreSQL].[public]")
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    get_table_access_error_object = mocker.patch.object(
        sm, "get_table_access_error_object"
    )
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    database.get_default_schema_for_query.return_value = "public"
    database.db_engine_spec.engine = "postgresql"
    query = mocker.MagicMock()
    query.catalog = None
    query.database = database
    query.sql = "SELECT '{{1,2},{3,4}}'::int[] FROM ab_user"
    query.executed_sql = query.sql

    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query)

    get_table_access_error_object.assert_called_with({Table("ab_user", "public", None)})


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_raise_for_access_executed_sql_allows_authorized_non_jinja_source(
    mocker: MockerFixture, app_context: None
) -> None:
    """
    An authorized user re-validating a stored query whose ``query.sql`` is not
    valid Jinja (it ran with templating off) is allowed through without a
    ``TemplateError``.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "get_schema_perm", return_value="[PostgreSQL].[public]")
    mocker.patch.object(sm, "can_access", return_value=True)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    database.get_default_schema_for_query.return_value = "public"
    database.db_engine_spec.engine = "postgresql"
    query = mocker.MagicMock()
    query.catalog = None
    query.database = database
    query.sql = "SELECT '{{1,2},{3,4}}'::int[] FROM ab_user"
    query.executed_sql = query.sql

    sm.raise_for_access(query=query)


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_raise_for_access_schema_gate_reads_rendered_sql_as_is(
    mocker: MockerFixture, app_context: None
) -> None:
    """
    The engine's per-query schema gate reads the caller's ``rendered_sql`` as
    it runs. Rendering it again would drop the ``{% if 0 %}`` span the render
    left in it, so the gate would not see the ``SET``.
    """
    from superset.models.core import Database

    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "get_schema_perm", return_value="[pg].[public]")
    mocker.patch.object(sm, "can_access", return_value=True)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    mocker.patch.object(sm, "get_table_access_error_object")
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []
    database = Database(
        id=1, database_name="pg", sqlalchemy_uri="postgresql://u:p@h/analytics"
    )

    with pytest.raises(SupersetSecurityException, match="search path"):
        sm.raise_for_access(
            database=database,
            sql=(
                "{% raw %}SELECT 1; /* {% if 0 %} */ SET search_path TO s; "
                "/* {% endif %} */{% endraw %} SELECT * FROM t"
            ),
            schema="public",
            force_dataset_match=True,
            rendered_sql=(
                "SELECT 1; /* {% if 0 %} */ SET search_path TO s; "
                "/* {% endif %} */ SELECT * FROM t"
            ),
        )


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_raise_for_access_postgres_rendered_sql_with_jinja_delimiters(
    mocker: MockerFixture, app_context: None
) -> None:
    """
    Rendered SQL that still contains Jinja delimiters (from ``{% raw %}``) is
    read as-is on Postgres: the schema resolution does not render it again,
    so it neither errors nor reads different text from the text that runs.
    """
    from superset.models.core import Database

    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "get_schema_perm", return_value="[pg].[public]")
    mocker.patch.object(sm, "can_access", return_value=True)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []
    render = mocker.patch(
        "superset.models.core.process_jinja_sql",
        side_effect=AssertionError("rendered again"),
    )
    database = Database(
        id=1, database_name="pg", sqlalchemy_uri="postgresql://u:p@h/analytics"
    )

    sm.raise_for_access(
        database=database,
        sql="SELECT '{% raw %}{{1,2},{3,4}}{% endraw %}'::int[][]",
        schema="public",
        rendered_sql="SELECT '{{1,2},{3,4}}'::int[][]",
    )
    render.assert_not_called()


def _name_match_datasource(
    mocker: MockerFixture, *, is_virtual: bool, perm: str = "[db].[public].[sales]"
) -> MagicMock:
    """A SqlaTable-like row returned by ``query_datasources_by_name`` for a
    name lookup, flagged physical or virtual (SQL-backed)."""
    datasource = mocker.MagicMock()
    datasource.perm = perm
    datasource.is_virtual = is_virtual
    datasource.sql = "SELECT 1" if is_virtual else None
    return datasource


def _strict_name_match_query(mocker: MockerFixture) -> MagicMock:
    database = mocker.MagicMock()
    database.get_default_catalog.return_value = None
    database.get_default_schema_for_query.return_value = "public"
    query = mocker.MagicMock()
    query.catalog = None
    query.database = database
    query.sql = "SELECT * FROM public.sales"
    return query


def test_strict_table_match_requires_physical_dataset(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """On the strict table-name match path a raw read resolves to the physical
    table named in the statement, so a grant on a same-named virtual (SQL-backed)
    dataset is not treated as a match for it; only a physical dataset is.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    # The caller holds datasource_access on the same-named dataset.
    mocker.patch.object(sm, "can_access", return_value=True)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = [
        _name_match_datasource(mocker, is_virtual=True),
    ]

    query = _strict_name_match_query(mocker)

    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query, force_dataset_match=True)


def test_strict_table_match_allows_physical_dataset(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """A physical dataset with the matching name and a datasource_access grant
    still authorizes the raw read on the strict path (behavior unchanged).
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    mocker.patch.object(sm, "can_access", return_value=True)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = [
        _name_match_datasource(mocker, is_virtual=False),
    ]

    query = _strict_name_match_query(mocker)

    # Must not raise: the physical dataset is a valid match.
    sm.raise_for_access(query=query, force_dataset_match=True)


def test_non_strict_table_match_still_accepts_virtual_dataset(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """Off the strict path (Explore / chart-data), a datasource_access grant on
    a same-named virtual dataset remains a match, so normal use of a virtual
    dataset is unaffected.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    mocker.patch.object(
        sm, "can_access", side_effect=lambda perm, _vm: perm == "datasource_access"
    )
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = [
        _name_match_datasource(mocker, is_virtual=True),
    ]

    query = _strict_name_match_query(mocker)

    # Must not raise: on the non-strict path the virtual dataset still matches.
    sm.raise_for_access(query=query, force_dataset_match=False)


def test_can_access_schema_query_schema_access(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """A schema_access holder can access a Query's schema via can_access_schema.

    Regression test for the widened isinstance gate: Query is not a
    BaseDatasource but exposes ``database`` and ``schema_perm``, so the
    catalog/schema hierarchy checks must still run for it. Previously the
    6.1.0 Explorable refactor's ``isinstance(datasource, BaseDatasource)``
    gate caused ``can_access_schema(Query)`` to always return False.
    """
    from superset.models.sql_lab import Query

    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_all_datasources", return_value=False)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, view: (
            perm == "schema_access" and view == "[examples].[main]"
        ),
    )

    database = mocker.MagicMock()
    database.database_name = "examples"
    database.get_default_catalog.return_value = None
    query = Query(sql="SELECT * FROM t1", schema="main", catalog=None)
    query.database = database

    assert sm.can_access_schema(query) is True


def test_can_access_schema_query_denied_ungranted_schema(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """can_access_schema(Query) is False when the schema is not granted."""
    from superset.models.sql_lab import Query

    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_all_datasources", return_value=False)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "can_access", return_value=False)

    database = mocker.MagicMock()
    database.database_name = "examples"
    database.get_default_catalog.return_value = None
    query = Query(sql="SELECT * FROM t1", schema="other", catalog=None)
    query.database = database

    assert sm.can_access_schema(query) is False


def test_can_access_schema_transient_query_no_database(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """can_access_schema(Query) must not crash when database is None.

    A transient Query built from just a ``database_id`` (the ORM relationship
    was never loaded) has ``database = None``.  The widened gate must reject
    it rather than passing it through to ``can_access_database(None)``, which
    would crash.
    """
    from superset.models.sql_lab import Query

    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_all_datasources", return_value=False)

    query = Query(sql="SELECT * FROM t1", schema="main", catalog=None, database_id=1)
    query.database = None

    assert sm.can_access_schema(query) is False


def test_raise_for_access_chart_for_datasource_permission(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that the security manager can raise an exception for chart access,
    when the user does not have access to the chart datasource
    """
    sm = SupersetSecurityManager(appbuilder)
    session = sm.session

    engine = session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member

    alpha = User(
        first_name="Alice",
        last_name="Doe",
        email="adoe@example.org",
        username="admin",
        roles=[Role(name="Alpha")],
    )

    dataset = SqlaTable(
        table_name="test_table",
        metrics=[],
        main_dttm_col=None,
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
    )
    session.add(dataset)
    session.flush()

    slice = Slice(
        id=1,
        datasource_id=dataset.id,
        datasource_type="table",
        datasource_name="tmp_perm_table",
        slice_name="slice_name",
    )
    session.add(slice)
    session.flush()

    mocker.patch.object(sm, "can_access_datasource", return_value=False)
    with override_user(alpha):
        with pytest.raises(SupersetSecurityException) as excinfo:
            sm.raise_for_access(
                chart=slice,
            )
        assert str(excinfo.value) == "You don't have access to this chart."

    mocker.patch.object(sm, "can_access_datasource", return_value=True)
    with override_user(alpha):
        sm.raise_for_access(
            chart=slice,
        )


def test_raise_for_access_chart_on_admin(
    app_context: None,
) -> None:
    """
    Test that the security manager can raise an exception for chart access,
    when the user does not have access to the chart datasource
    """
    from flask_appbuilder.security.sqla.models import Role, User

    from superset.models.slice import Slice
    from superset.utils.core import override_user

    sm = SupersetSecurityManager(appbuilder)
    session = sm.session

    engine = session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member

    admin = User(
        first_name="Alice",
        last_name="Doe",
        email="adoe@example.org",
        username="admin",
        roles=[Role(name="Admin")],
    )

    slice = Slice(
        id=1,
        datasource_id=1,
        datasource_type="table",
        datasource_name="tmp_perm_table",
        slice_name="slice_name",
    )
    session.add(slice)
    session.flush()

    with override_user(admin):
        sm.raise_for_access(
            chart=slice,
        )


def test_raise_for_access_chart_editor(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that the security manager allows chart access for editors,
    even when the user does not have direct datasource access.
    """
    from tests.integration_tests.base_tests import subjects_from_users

    sm = SupersetSecurityManager(appbuilder)
    session = sm.session

    engine = session.get_bind()
    Slice.metadata.create_all(engine)  # pylint: disable=no-member

    # Check if Alpha role already exists
    alpha_role = session.query(Role).filter_by(name="Alpha").first()
    if not alpha_role:
        alpha_role = Role(name="Alpha")
        session.add(alpha_role)
        session.commit()

    # Check if user already exists
    alpha = session.query(User).filter_by(username="test_chart_owner_user").first()
    if not alpha:
        alpha = User(
            first_name="Alice",
            last_name="Doe",
            email="adoe@example.org",
            username="test_chart_owner_user",
            roles=[alpha_role],
        )
        session.add(alpha)
        session.commit()
    else:
        # Ensure the user has the Alpha role
        if alpha_role not in alpha.roles:
            alpha.roles.append(alpha_role)
            session.commit()

    # Sync the Subject row for alpha (same as production hook)
    from superset.subjects.sync import sync_user_subject

    sync_user_subject(alpha)
    session.commit()

    slice = Slice(
        id=1,
        datasource_id=1,
        datasource_type="table",
        datasource_name="tmp_perm_table",
        slice_name="slice_name",
        editors=subjects_from_users([alpha]),
    )
    session.add(slice)

    with override_user(alpha):
        sm.raise_for_access(
            chart=slice,
        )


def test_query_context_modified(
    mocker: MockerFixture,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    Test the `query_context_modified` function.

    The function is used to ensure guest users are not modifying the request payload on
    embedded dashboard, preventing users from modifying it to access metrics different
    from the ones stored in dashboard charts.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "metrics": stored_metrics,
    }

    query_context.form_data = {
        "slice_id": 42,
        "metrics": stored_metrics,
    }
    query_context.queries = [QueryObject(metrics=stored_metrics)]  # type: ignore
    assert not query_context_modified(query_context)


def test_query_context_modified_tampered(
    mocker: MockerFixture,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    Test the `query_context_modified` function when the request is tampered with.

    The function is used to ensure guest users are not modifying the request payload on
    embedded dashboard, preventing users from modifying it to access metrics different
    from the ones stored in dashboard charts.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "metrics": stored_metrics,
    }

    tampered_metrics = [
        {
            "column": None,
            "expressionType": "SQL",
            "hasCustomLabel": False,
            "label": "COUNT(*) + 2",
            "sqlExpression": "COUNT(*) + 2",
        }
    ]

    query_context.form_data = {
        "slice_id": 42,
        "metrics": tampered_metrics,
    }
    query_context.queries = [QueryObject(metrics=tampered_metrics)]  # type: ignore
    assert query_context_modified(query_context)


def test_query_context_modified_malformed_stored_query_context(
    mocker: MockerFixture,
    stored_metrics: list[AdhocMetric],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    A stored ``query_context`` that is not valid JSON (which the query-context-only
    chart update path can persist) must be treated as modified/tampered rather than
    crashing with a raw ``JSONDecodeError``. Returning ``True`` lets
    ``raise_for_access`` deny the guest with the intended 403.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = "not valid json"
    query_context.slice_.params_dict = {
        "metrics": stored_metrics,
    }

    query_context.form_data = {
        "slice_id": 42,
        "metrics": stored_metrics,
    }
    query_context.queries = [QueryObject(metrics=stored_metrics)]  # type: ignore
    with caplog.at_level(logging.WARNING, logger=security_manager_module.__name__):
        assert query_context_modified(query_context)
    assert "stored query_context is not valid JSON" in caplog.text


def test_query_context_modified_stored_query_context_wrong_type(
    mocker: MockerFixture,
    stored_metrics: list[AdhocMetric],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    A stored ``query_context`` that is not a string (``json.loads`` raises
    ``TypeError``) is treated as modified, like malformed JSON.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = 123
    query_context.slice_.params_dict = {"metrics": stored_metrics}
    query_context.form_data = {"slice_id": 42, "metrics": stored_metrics}
    query_context.queries = [QueryObject(metrics=stored_metrics)]  # type: ignore
    with caplog.at_level(logging.WARNING, logger=security_manager_module.__name__):
        assert query_context_modified(query_context)
    assert "stored query_context is not valid JSON" in caplog.text


@pytest.mark.parametrize("stored", ["[1, 2, 3]", "123", "true", "null", '"text"'])
def test_query_context_modified_stored_query_context_not_object(
    mocker: MockerFixture,
    stored_metrics: list[AdhocMetric],
    caplog: pytest.LogCaptureFixture,
    stored: str,
) -> None:
    """
    A stored ``query_context`` that parses but is not a JSON object cannot be
    compared against the payload, so it is treated as modified instead of
    raising ``AttributeError`` in the comparators.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = stored
    query_context.slice_.params_dict = {"metrics": stored_metrics}
    query_context.form_data = {"slice_id": 42, "metrics": stored_metrics}
    query_context.queries = [QueryObject(metrics=stored_metrics)]  # type: ignore
    with caplog.at_level(logging.WARNING, logger=security_manager_module.__name__):
        assert query_context_modified(query_context)
    assert "stored query_context is not a JSON object" in caplog.text


@pytest.mark.parametrize("params", ["{not valid json", "[1, 2, 3]", "123"])
def test_query_context_modified_stored_params_invalid(
    mocker: MockerFixture,
    stored_metrics: list[AdhocMetric],
    caplog: pytest.LogCaptureFixture,
    params: str,
) -> None:
    """
    Stored chart ``params`` that are malformed JSON or not a JSON object are
    treated as modified instead of raising out of the comparators.
    """
    query_context = mocker.MagicMock()
    query_context.slice_ = Slice(
        id=42,
        viz_type="table",
        params=params,
        query_context=None,
    )
    query_context.form_data = {"slice_id": 42, "metrics": stored_metrics}
    query_context.queries = [QueryObject(metrics=stored_metrics)]  # type: ignore
    with caplog.at_level(logging.WARNING, logger=security_manager_module.__name__):
        assert query_context_modified(query_context)
    assert "stored params are not a valid JSON object" in caplog.text


@pytest.mark.parametrize(
    "target, key, value",
    [
        ("query", "columns", 5),
        ("query", "orderby", 5),
        ("query", "metrics", 5),
        ("query", "groupby", 5),
        ("query", "extras", "where"),
        ("query_context", "queries", 5),
        ("params", "orderby", 5),
        ("params", "adhoc_filters", 5),
    ],
)
def test_query_context_modified_stored_values_wrong_shape(
    mocker: MockerFixture,
    stored_metrics: list[AdhocMetric],
    caplog: pytest.LogCaptureFixture,
    target: str,
    key: str,
    value: Any,
) -> None:
    """
    A stored query_context or params value with the wrong shape (a number where
    a list is expected, a string where an object is expected) is treated as
    modified instead of raising ``TypeError``/``AttributeError`` out of the
    comparators. The chart API accepts these shapes on save.
    """
    params: dict[str, Any] = {"metrics": stored_metrics, "groupby": ["a"]}
    stored_query: dict[str, Any] = {
        "metrics": stored_metrics,
        "columns": ["a"],
        "orderby": [[stored_metrics[0], False]],
        "extras": {},
    }
    stored_query_context: dict[str, Any] = {"queries": [stored_query]}
    {"query": stored_query, "query_context": stored_query_context, "params": params}[
        target
    ][key] = value

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.viz_type = "table"
    query_context.slice_.query_context = json.dumps(stored_query_context)
    query_context.slice_.params_dict = params
    query_context.result_type = None
    query_context.form_data = {
        "slice_id": 42,
        "metrics": stored_metrics,
        "groupby": ["a"],
        "adhoc_filters": [],
        "annotation_layers": [],
    }
    query_context.queries = [
        QueryObject(
            metrics=stored_metrics,  # type: ignore[arg-type]
            columns=["a"],
            orderby=[(stored_metrics[0], False)],
            extras={"where": ""},
            annotation_layers=[],
        )
    ]
    with caplog.at_level(logging.WARNING, logger=security_manager_module.__name__):
        assert query_context_modified(query_context)
    assert "stored chart has an unexpected shape" in caplog.text


def test_query_context_modified_injected_annotation_layer(
    mocker: MockerFixture,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    A guest must not be able to inject annotation layers the stored chart
    does not carry: native annotation layers resolve all their annotations
    with no further access check. Replaying the chart's own stored layers is
    not tampering.
    """
    layer = {
        "annotationType": "INTERVAL",
        "sourceType": "NATIVE",
        "value": 1,
        "name": "Incidents",
    }

    # replaying the stored layer is allowed
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "metrics": stored_metrics,
        "annotation_layers": [layer],
    }
    query_context.form_data = {
        "slice_id": 42,
        "metrics": stored_metrics,
        "annotation_layers": [layer],
    }
    query_context.queries = [
        QueryObject(metrics=stored_metrics, annotation_layers=[layer])  # type: ignore
    ]
    assert not query_context_modified(query_context)

    # injecting a layer the chart was not saved with is tampering
    injected = {**layer, "value": 2}
    query_context.slice_.params_dict = {
        "metrics": stored_metrics,
    }
    query_context.form_data = {
        "slice_id": 42,
        "metrics": stored_metrics,
        "annotation_layers": [injected],
    }
    query_context.queries = [
        QueryObject(metrics=stored_metrics, annotation_layers=[injected])  # type: ignore
    ]
    assert query_context_modified(query_context)


def test_query_context_modified_stale_annotation_layer_in_query_context(
    mocker: MockerFixture,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    A layer removed from the chart's current ``params`` is tampering even if
    it still lingers in the chart's cached ``query_context``: a params-only
    chart update can drop a layer without refreshing that stale snapshot, so
    authorization must go by ``params`` alone.
    """
    layer = {
        "annotationType": "INTERVAL",
        "sourceType": "NATIVE",
        "value": 1,
        "name": "Incidents",
    }

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = json.dumps(
        {"queries": [{"annotation_layers": [layer]}]}
    )
    query_context.slice_.params_dict = {
        "metrics": stored_metrics,
    }
    query_context.form_data = {
        "slice_id": 42,
        "metrics": stored_metrics,
        "annotation_layers": [layer],
    }
    query_context.queries = [
        QueryObject(metrics=stored_metrics, annotation_layers=[layer])  # type: ignore
    ]
    assert query_context_modified(query_context)


def test_query_context_modified_result_type_expansion(
    mocker: MockerFixture,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    Requesting the ``samples``/``drill_detail`` result types is tampering:
    the server-side preparers expand those queries to every datasource
    column after the subset checks on columns/metrics have run.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "metrics": stored_metrics,
    }
    query_context.form_data = {
        "slice_id": 42,
        "metrics": stored_metrics,
    }
    query_context.queries = [QueryObject(metrics=stored_metrics)]  # type: ignore

    # Top-level result type rewritten to samples.
    query_context.result_type = ChartDataResultType.SAMPLES
    assert query_context_modified(query_context)

    # Per-query result type rewritten to drill_detail.
    query_context.result_type = ChartDataResultType.FULL
    query_context.queries[0].result_type = ChartDataResultType.DRILL_DETAIL
    assert query_context_modified(query_context)

    # The chart's own result type is not tampering.
    query_context.queries[0].result_type = None
    assert not query_context_modified(query_context)


def test_query_context_modified_result_type_per_query_position(
    mocker: MockerFixture,
    stored_metrics: list[AdhocMetric],
) -> None:
    """
    A chart's queries are validated by position: only the query stored with
    ``samples``/``drill_detail`` may request it, and swapping which query
    index carries that result type is tampering even though the type itself
    is used somewhere on the stored chart.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.params_dict = {"metrics": stored_metrics}
    query_context.slice_.query_context = json.dumps(
        {
            "result_type": "full",
            "queries": [
                {"metrics": stored_metrics, "result_type": "full"},
                {"metrics": stored_metrics, "result_type": "samples"},
            ],
        }
    )
    query_context.form_data = {"slice_id": 42, "metrics": stored_metrics}
    query_context.result_type = ChartDataResultType.FULL

    # Replaying each query's own stored result type, in the stored order, is
    # not tampering.
    query_context.queries = [
        QueryObject(
            metrics=stored_metrics,  # type: ignore
            result_type=ChartDataResultType.FULL,
        ),
        QueryObject(
            metrics=stored_metrics,  # type: ignore
            result_type=ChartDataResultType.SAMPLES,
        ),
    ]
    assert not query_context_modified(query_context)

    # Requesting `samples` for the query stored at index 0 - a position the
    # chart never renders with raw datasource rows - is tampering, even
    # though `samples` is the stored result type of a different query.
    query_context.queries = [
        QueryObject(
            metrics=stored_metrics,  # type: ignore
            result_type=ChartDataResultType.SAMPLES,
        ),
        QueryObject(
            metrics=stored_metrics,  # type: ignore
            result_type=ChartDataResultType.FULL,
        ),
    ]
    assert query_context_modified(query_context)

    # Neither the query nor the query context names a result type: nothing
    # resolves to a row-expanding type, so this is not tampering.
    query_context.result_type = None
    query_context.queries = [
        QueryObject(metrics=stored_metrics),  # type: ignore
        QueryObject(metrics=stored_metrics),  # type: ignore
    ]
    assert not query_context_modified(query_context)


def test_query_context_modified_singular_metric_param(
    mocker: MockerFixture,
) -> None:
    """
    A chart storing its metric under the singular ``metric`` params key (big
    number, world map, ...) generates a payload with a plural ``metrics`` list;
    replaying the chart's own metric is not tampering.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "metric": "sum__SP_POP_TOTL",
        "groupby": [],
    }

    query_context.form_data = {
        "slice_id": 42,
        "metric": "sum__SP_POP_TOTL",
    }
    query_context.queries = [QueryObject(metrics=["sum__SP_POP_TOTL"])]
    assert not query_context_modified(query_context)


def test_query_context_modified_tooltip_metrics_param(
    mocker: MockerFixture,
) -> None:
    """
    A timeseries chart with tooltip-only metrics queries them alongside its
    plotted metrics; replaying the chart's saved tooltip metric is not
    tampering, even when the chart has no stored query context, while a
    metric the chart never saved still is.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "metrics": ["count"],
        "tooltip_metrics": ["sum__num"],
        "groupby": [],
    }

    query_context.form_data = {
        "slice_id": 42,
        "metrics": ["count"],
        "tooltip_metrics": ["sum__num"],
    }
    query_context.queries = [QueryObject(metrics=["count", "sum__num"])]
    assert not query_context_modified(query_context)

    query_context.queries = [QueryObject(metrics=["count", "max__num"])]
    assert query_context_modified(query_context)


def test_query_context_modified_control_specific_column_params(
    mocker: MockerFixture,
) -> None:
    """
    Charts store their queried columns under control-specific params keys
    (``entity``/``series`` for bubble, ``groupby`` for most, the temporal
    column under ``granularity_sqla``); the generated payload carries them in
    ``columns``, which must not read as tampering.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "entity": "country_name",
        "series": "region",
        "granularity_sqla": "year",
        "x": "sum__SP_RUR_TOTL_ZS",
        "y": "sum__SP_DYN_LE00_IN",
        "size": "sum__SP_POP_TOTL",
    }

    query_context.form_data = {"slice_id": 42}
    query_context.queries = [
        QueryObject(
            columns=["country_name", "region", "year"],
            metrics=[
                "sum__SP_RUR_TOTL_ZS",
                "sum__SP_DYN_LE00_IN",
                "sum__SP_POP_TOTL",
            ],
        )
    ]
    assert not query_context_modified(query_context)


@pytest.mark.parametrize(
    ("groupby_rows", "groupby_columns", "requested_columns"),
    [
        (["region", "city"], ["year"], ["region", "city", "year"]),
        (["region", "city"], [], ["region", "city"]),
        ([], ["year"], ["year"]),
    ],
)
def test_query_context_modified_pivot_columns_without_stored_query(
    mocker: MockerFixture,
    groupby_rows: list[str],
    groupby_columns: list[str],
    requested_columns: list[AdhocColumn | str],
) -> None:
    """
    A pivot table stores its dimensions under ``groupbyRows`` and
    ``groupbyColumns``. With no saved query context, a guest replaying those
    dimensions (and the chart's own metric, which the pivot query sorts by)
    is not tampering. Covers rows and columns, rows only, and columns only.
    """
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "aggregate": "SUM",
        "column": {"column_name": "n"},
        "label": "SUM(n)",
    }
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.viz_type = "pivot_table_v2"
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "viz_type": "pivot_table_v2",
        "groupbyRows": groupby_rows,
        "groupbyColumns": groupby_columns,
        "metrics": [metric],
        "order_desc": True,
    }
    query_context.form_data = {
        "slice_id": 42,
        "viz_type": "pivot_table_v2",
        "groupbyRows": groupby_rows,
        "groupbyColumns": groupby_columns,
        "metrics": [metric],
        "order_desc": True,
    }
    query_context.queries = [
        QueryObject(
            columns=requested_columns,
            metrics=[metric],
            orderby=[(metric, False)],
        )
    ]
    query_context.result_type = None
    assert not query_context_modified(query_context)


def test_query_context_modified_pivot_novel_column_still_tampered(
    mocker: MockerFixture,
) -> None:
    """
    Recognizing pivot row and column controls does not authorize a column the
    chart does not store, including an adhoc column that reuses a saved label
    with different SQL.
    """
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "aggregate": "SUM",
        "column": {"column_name": "n"},
        "label": "SUM(n)",
    }
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.viz_type = "pivot_table_v2"
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "viz_type": "pivot_table_v2",
        "groupbyRows": ["region"],
        "groupbyColumns": ["year"],
        "metrics": [metric],
    }
    query_context.form_data = {"slice_id": 42, "metrics": [metric]}
    query_context.queries = [
        QueryObject(columns=["region", "year", "secret"], metrics=[metric])
    ]
    query_context.result_type = None
    assert query_context_modified(query_context)

    # Same label as a saved adhoc dimension, different SQL.
    saved_region: AdhocColumn = {"label": "region", "sqlExpression": "region"}
    spoofed_region: AdhocColumn = {
        "label": "region",
        "sqlExpression": "secret_col",
    }
    query_context.slice_.params_dict = {
        "viz_type": "pivot_table_v2",
        "groupbyRows": [saved_region],
        "groupbyColumns": [],
        "metrics": [metric],
    }
    query_context.queries = [QueryObject(columns=[spoofed_region], metrics=[metric])]
    assert query_context_modified(query_context)


@pytest.mark.parametrize("dimension_key", ["groupbyRows", "groupbyColumns"])
def test_query_context_modified_pivot_adhoc_dimension_structured_filter(
    mocker: MockerFixture,
    dimension_key: str,
) -> None:
    """
    A saved adhoc pivot dimension's ``sqlExpression`` is an allowed structured
    filter column. ``groupbyRows`` and ``groupbyColumns`` both feed
    ``_add_column_sql_expressions``, so replaying that expression as
    ``filter[].col`` is not tampering. A different expression is still
    rejected. The dimension is stored under each key in turn.
    """
    metric = "SUM(n)"
    region: AdhocColumn = {
        "label": "region",
        "sqlExpression": "UPPER(region)",
    }
    other_key = "groupbyColumns" if dimension_key == "groupbyRows" else "groupbyRows"
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.viz_type = "pivot_table_v2"
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "viz_type": "pivot_table_v2",
        dimension_key: [region],
        other_key: [],
        "metrics": [metric],
    }
    query_context.form_data = {"slice_id": 42, "metrics": [metric]}
    query_context.result_type = None
    query_context.queries = [
        QueryObject(
            columns=[region],
            metrics=[metric],
            filters=[
                {
                    "col": region,
                    "op": "==",
                    "val": "WEST",
                }
            ],
        )
    ]
    assert not query_context_modified(query_context)

    query_context.queries = [
        QueryObject(
            columns=[region],
            metrics=[metric],
            filters=[
                {
                    "col": {
                        "label": "region",
                        "sqlExpression": "secret_col",
                    },
                    "op": "==",
                    "val": "WEST",
                }
            ],
        )
    ]
    assert query_context_modified(query_context)


def test_query_context_modified_pivot_base_axis_column_reference(
    mocker: MockerFixture,
) -> None:
    """
    A temporal pivot dimension sent as a ``BASE_AXIS`` column reference
    matches the physical column saved under ``groupbyColumns``.

    The pivot query sets ``isColumnReference`` only for a semantic view.
    ``_base_axis_physical_column`` always sets that flag, so this covers
    that shape only. A regular dataset pivot with a time grain omits it
    and is still rejected; that chart still needs a saved query context.
    """
    metric = "SUM(n)"
    year_axis = _base_axis_physical_column("year", "P1Y")
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.viz_type = "pivot_table_v2"
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "viz_type": "pivot_table_v2",
        "groupbyRows": ["region"],
        "groupbyColumns": ["year"],
        "metrics": [metric],
    }
    query_context.form_data = {"slice_id": 42, "metrics": [metric]}
    query_context.queries = [
        QueryObject(
            columns=["region", cast(AdhocColumn, year_axis)],
            metrics=[metric],
        )
    ]
    query_context.result_type = None
    assert not query_context_modified(query_context)


def test_query_context_modified_pivot_dataset_time_grain_still_rejected(
    mocker: MockerFixture,
) -> None:
    """
    A regular-dataset pivot with a time grain sends the temporal dimension
    as a ``BASE_AXIS`` column and does not set ``isColumnReference``. That
    dict does not match the string saved in ``groupbyColumns``, so a guest
    is still rejected when the chart has no saved query context.
    """
    metric = "SUM(n)"
    year_axis = cast(
        AdhocColumn,
        {
            "timeGrain": "P1Y",
            "columnType": "BASE_AXIS",
            "sqlExpression": "year",
            "label": "year",
            "expressionType": "SQL",
        },
    )
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.viz_type = "pivot_table_v2"
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "viz_type": "pivot_table_v2",
        "groupbyRows": ["region"],
        "groupbyColumns": ["year"],
        "metrics": [metric],
    }
    query_context.form_data = {"slice_id": 42, "metrics": [metric]}
    query_context.queries = [
        QueryObject(columns=["region", year_axis], metrics=[metric])
    ]
    query_context.result_type = None
    assert query_context_modified(query_context)


def test_query_context_modified_novel_values_still_tampered(
    mocker: MockerFixture,
) -> None:
    """
    The control-specific params equivalence only authorizes exact stored
    values: a metric or column the chart does not reference anywhere is still
    rejected, as is an adhoc expression label-spoofing a stored column.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "metric": "sum__SP_POP_TOTL",
        "entity": "country_code",
        "granularity_sqla": "year",
    }
    query_context.form_data = {"slice_id": 42}

    query_context.queries = [QueryObject(metrics=["sum__SH_DYN_AIDS"])]
    assert query_context_modified(query_context)

    query_context.queries = [QueryObject(columns=["some_other_column"])]
    assert query_context_modified(query_context)

    query_context.queries = [
        QueryObject(
            columns=[
                {"label": "country_code", "sqlExpression": "(select 1)"},
            ],
        )
    ]
    assert query_context_modified(query_context)


def test_query_context_modified_scalar_control_value_not_tampered(
    mocker: MockerFixture,
) -> None:
    """
    Some viz types (e.g. heatmap_v2's ``groupby`` control) store a single
    value as a bare string rather than a one-item list. A guest replaying
    the chart's own stored value for such a control must not be treated as
    tampering.

    Regression test: the comparison iterated ``form_data.get(key)``/
    ``getattr(query, key, [])`` directly without checking whether the value
    was a list. Iterating a Python string yields its individual characters,
    so the requested set never matched anything stored and every such chart
    was permanently rejected for guest users with "Guest user cannot modify
    chart payload", even when nothing was actually modified.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "groupby": "string_column_name",
    }

    query_context.form_data = {
        "slice_id": 42,
        "groupby": "string_column_name",
    }
    query_context.queries = [QueryObject(columns=["string_column_name"])]
    assert not query_context_modified(query_context)


def test_query_context_modified_scalar_control_value_tampered(
    mocker: MockerFixture,
) -> None:
    """
    The scalar-control leniency above only authorizes the chart's own
    stored value: a different single value is still rejected.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "groupby": "string_column_name",
    }

    query_context.form_data = {
        "slice_id": 42,
        "groupby": "some_other_column",
    }
    query_context.queries = [QueryObject(columns=["some_other_column"])]
    assert query_context_modified(query_context)


def test_query_context_modified_unset_scalar_control_not_tampered(
    mocker: MockerFixture,
) -> None:
    """
    An unset scalar control (empty string, or simply absent) must be
    treated as "no value" on the requested side too — symmetric with how
    _stored_param_values treats an unset control on the stored side.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {}  # no groupby saved at all

    query_context.form_data = {
        "slice_id": 42,
        "groupby": "",  # unset control, sent as empty string
    }
    query_context.queries = [QueryObject(columns=[])]
    assert not query_context_modified(query_context)


def _native_filter_ctx(
    mocker: MockerFixture,
    queries: list[Any],
    *,
    native_filter_id: str | None = "F1",
    dashboard_id: int | None = 10,
    dataset_id: int = 20,
    targets: list[Any] | None = None,
    control_values: dict[str, Any] | None = None,
) -> Any:
    """Build a native-filter query context (no slice_) + patched dashboard."""
    if targets is None:
        targets = [{"datasetId": dataset_id, "column": {"name": "region"}}]
    qc = mocker.MagicMock()
    qc.slice_ = None
    qc.form_data = {
        "type": "NATIVE_FILTER",
        "native_filter_id": native_filter_id,
        "dashboardId": dashboard_id,
    }
    qc.datasource.id = dataset_id
    qc.datasource.type = "table"
    qc.datasource.column_names = _DATASET_COLUMNS
    qc.queries = queries
    dash = mocker.MagicMock()
    dash.json_metadata = json.dumps(
        {
            "native_filter_configuration": [
                {
                    "id": "F1",
                    "targets": targets,
                    "controlValues": control_values or {},
                }
            ]
        }
    )
    query_chain = mocker.patch("superset.db.session.query")
    query_chain.return_value.filter.return_value.one_or_none.return_value = dash
    return qc


def test_query_context_modified_native_filter_target_column_allowed(
    mocker: MockerFixture,
) -> None:
    """A native-filter request reading only its target column is allowed."""
    query = SimpleNamespace(columns=["region"], metrics=[], groupby=[])
    qc = _native_filter_ctx(mocker, [query])
    assert not query_context_modified(qc)


def test_query_context_modified_native_filter_arbitrary_column_blocked(
    mocker: MockerFixture,
) -> None:
    """A native-filter request reading a non-target column is modified."""
    query = SimpleNamespace(columns=["ssn"], metrics=[], groupby=[])
    qc = _native_filter_ctx(mocker, [query])
    assert query_context_modified(qc)


def test_query_context_modified_null_native_filters_blocked(
    mocker: MockerFixture,
) -> None:
    """A null filter list matches no filter, so the request is modified."""
    query = SimpleNamespace(columns=["region"], metrics=[], groupby=[])
    qc = _native_filter_ctx(mocker, [query])
    dash = mocker.MagicMock()
    dash.json_metadata = json.dumps({"native_filter_configuration": None})
    query_chain = mocker.patch("superset.db.session.query")
    query_chain.return_value.filter.return_value.one_or_none.return_value = dash
    assert query_context_modified(qc)


def test_query_context_modified_native_filter_simple_metric_on_target_allowed(
    mocker: MockerFixture,
) -> None:
    """A range-style request (simple aggregate over the target column) is allowed."""
    query = SimpleNamespace(
        columns=[],
        metrics=[
            {
                "expressionType": "SIMPLE",
                "column": {"column_name": "region"},
                "aggregate": "MIN",
            }
        ],
        groupby=[],
    )
    qc = _native_filter_ctx(mocker, [query])
    assert not query_context_modified(qc)


def test_query_context_modified_native_filter_adhoc_metric_blocked(
    mocker: MockerFixture,
) -> None:
    """A free-form SQL metric on the native-filter path is modified."""
    query = SimpleNamespace(
        columns=[],
        metrics=[{"expressionType": "SQL", "sqlExpression": "SUM(salary)"}],
        groupby=[],
    )
    qc = _native_filter_ctx(mocker, [query])
    assert query_context_modified(qc)


def test_query_context_modified_native_filter_adhoc_column_blocked(
    mocker: MockerFixture,
) -> None:
    """An adhoc (free-form SQL) column on the native-filter path is modified."""
    query = SimpleNamespace(
        columns=[{"sqlExpression": "ssn", "label": "x"}], metrics=[], groupby=[]
    )
    qc = _native_filter_ctx(mocker, [query])
    assert query_context_modified(qc)


def test_query_context_modified_native_filter_no_filter_context_blocked(
    mocker: MockerFixture,
) -> None:
    """Without a native_filter_id / dashboardId the request fails closed."""
    query = SimpleNamespace(columns=["region"], metrics=[], groupby=[])
    qc = _native_filter_ctx(mocker, [query], native_filter_id=None)
    assert query_context_modified(qc)


def test_query_context_modified_native_filter_configured_sort_metric_allowed(
    mocker: MockerFixture,
) -> None:
    """A value lookup sorted by the filter's configured saved metric is allowed."""
    query = SimpleNamespace(
        columns=["region"],
        metrics=["total"],
        groupby=[],
        orderby=[["total", True]],
    )
    qc = _native_filter_ctx(mocker, [query], control_values={"sortMetric": "total"})
    assert not query_context_modified(qc)


def test_query_context_modified_native_filter_arbitrary_saved_metric_blocked(
    mocker: MockerFixture,
) -> None:
    """A saved metric other than the filter's configured sort metric is modified."""
    query = SimpleNamespace(columns=["region"], metrics=["salary_total"], groupby=[])
    qc = _native_filter_ctx(mocker, [query], control_values={"sortMetric": "total"})
    assert query_context_modified(qc)


def test_query_context_modified_native_filter_series_limit_terms_blocked(
    mocker: MockerFixture,
) -> None:
    """A series-limit metric or series column beyond the target is modified."""
    query = SimpleNamespace(
        columns=["region"],
        metrics=[],
        groupby=[],
        series_columns=["region"],
        series_limit=5,
        series_limit_metric={
            "expressionType": "SIMPLE",
            "column": {"column_name": "salary"},
            "aggregate": "MAX",
        },
    )
    qc = _native_filter_ctx(mocker, [query])
    assert query_context_modified(qc)

    query = SimpleNamespace(
        columns=["region"], metrics=[], groupby=[], series_columns=["ssn"]
    )
    qc = _native_filter_ctx(mocker, [query])
    assert query_context_modified(qc)


def test_query_context_modified_native_filter_orderby_arbitrary_column_blocked(
    mocker: MockerFixture,
) -> None:
    """Ordering by a non-target column on the native-filter path is modified."""
    query = SimpleNamespace(
        columns=["region"], metrics=[], groupby=[], orderby=[["ssn", True]]
    )
    qc = _native_filter_ctx(mocker, [query])
    assert query_context_modified(qc)


def test_query_context_modified_native_filter_orderby_adhoc_blocked(
    mocker: MockerFixture,
) -> None:
    """Ordering by a free-form SQL expression on the native-filter path is modified."""
    query = SimpleNamespace(
        columns=["region"],
        metrics=[],
        groupby=[],
        orderby=[[{"sqlExpression": "ssn"}, True]],
    )
    qc = _native_filter_ctx(mocker, [query])
    assert query_context_modified(qc)


def test_query_context_modified_chartless_non_native_filter_allowed(
    mocker: MockerFixture,
) -> None:
    """
    A chartless request that is not a native filter (drill-to-detail, drill-by,
    samples) is validated by the datasource-access checks in raise_for_access and
    is not constrained here.
    """
    qc = mocker.MagicMock()
    qc.slice_ = None
    qc.form_data = {"dashboardId": 10, "slice_id": 0, "groupby": ["ssn"]}
    assert not query_context_modified(qc)


def test_query_context_modified_drill_by_row_expanding_result_type_blocked(
    mocker: MockerFixture,
) -> None:
    """
    A Drill By request (``slice_id`` 0 sentinel + source ``chart_id``) is
    rejected when it asks for a row-expanding result type: that would bypass
    the drillable-dimension allowlist raise_for_access already checked for it
    and return every column instead.
    """
    query = SimpleNamespace(
        columns=[], metrics=[], groupby=["region"], result_type="samples"
    )
    qc = mocker.MagicMock()
    qc.slice_ = None
    qc.form_data = {
        "dashboardId": 10,
        "slice_id": 0,
        "chart_id": 5,
        "groupby": ["region"],
    }
    qc.queries = [query]
    assert query_context_modified(qc)

    query.result_type = "drill_detail"
    assert query_context_modified(qc)


_DRILLABLE_COLUMNS: set[str] = {"gender", "state", "ds"}

#: The physical columns of the dataset these chartless requests read.
_DATASET_COLUMNS: list[str] = [
    *sorted(_DRILLABLE_COLUMNS),
    "name",
    "num",
    "order_date",
    "region",
    "LON",
    "LAT",
]

_SUM_NUM: dict[str, Any] = {
    "expressionType": "SIMPLE",
    "column": {"column_name": "num"},
    "aggregate": "SUM",
    "label": "SUM(num)",
}


def _drill_by_ctx(
    mocker: MockerFixture,
    queries: list[Any],
    *,
    source_params: dict[str, Any] | None,
    source_query_context: dict[str, Any] | str | None = None,
) -> MagicMock:
    """
    Build a Drill By query context (``slice_id`` 0 plus the source ``chart_id``)
    whose source chart lookup returns a chart with ``source_params``, or no
    chart when ``source_params`` is ``None``. A string ``source_query_context``
    is stored verbatim.
    """
    qc: MagicMock = mocker.MagicMock()
    qc.slice_ = None
    qc.form_data = {"dashboardId": 10, "slice_id": 0, "chart_id": 5}
    qc.queries = queries
    qc.datasource.has_drill_by_columns.side_effect = lambda names: (
        bool(names) and set(names).issubset(_DRILLABLE_COLUMNS)
    )
    source_chart: Optional[Slice] = None
    if source_params is not None:
        source_chart = Slice(
            id=5,
            params=json.dumps(source_params),
            query_context=(
                source_query_context
                if isinstance(source_query_context, str)
                else json.dumps(source_query_context)
                if source_query_context
                else None
            ),
        )
    # The source chart sits on the dashboard the request names, as it does for
    # every Drill By the modal sends; the dataset has the columns referenced.
    dashboard: MagicMock = mocker.MagicMock()
    dashboard.slices = [source_chart] if source_chart else []
    dashboard.json_metadata = "{}"

    def _session_query(model: Any) -> MagicMock:
        chain: MagicMock = mocker.MagicMock()
        chain.filter.return_value.one_or_none.return_value = (
            dashboard if model is Dashboard else source_chart
        )
        chain.filter.return_value.all.return_value = []
        return chain

    mocker.patch("superset.db.session.query", side_effect=_session_query)
    mocker.patch.object(SupersetSecurityManager, "has_guest_access", return_value=True)
    qc.datasource.column_names = [*_DRILLABLE_COLUMNS, "name", "num", "order_date"]
    return qc


def test_query_context_modified_drill_by_table_request_allowed(
    mocker: MockerFixture,
) -> None:
    """
    The Drill By modal on a table chart replaces ``groupby`` with the drilled
    column and keeps the chart's metrics, which is accepted.
    """
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [SimpleNamespace(columns=["gender"], metrics=[_SUM_NUM])],
        source_params={"viz_type": "table", "groupby": ["name"], "metrics": [_SUM_NUM]},
    )
    assert not query_context_modified(qc)
    qc.datasource.has_drill_by_columns.assert_called_once_with(["gender"])


def test_query_context_modified_drill_by_table_without_metrics_allowed(
    mocker: MockerFixture,
) -> None:
    """
    A table in aggregate mode may group by dimensions only; its Drill By
    request sends an empty metric list (still a grouped query) and is accepted.
    """
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [SimpleNamespace(columns=["state"], metrics=[])],
        source_params={"viz_type": "table", "groupby": ["name"]},
    )
    assert not query_context_modified(qc)


def test_query_context_modified_drill_by_table_temporal_column_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Drilling a table by a temporal column with a time grain sends the column
    as a ``BASE_AXIS`` column reference, which counts as the drilled column.
    """
    temporal: dict[str, Any] = {
        "columnType": "BASE_AXIS",
        "sqlExpression": "ds",
        "label": "ds",
        "expressionType": "SQL",
        "isColumnReference": True,
        "timeGrain": "P1M",
    }
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [SimpleNamespace(columns=[temporal], metrics=[_SUM_NUM])],
        source_params={"viz_type": "table", "groupby": ["name"], "metrics": [_SUM_NUM]},
    )
    assert not query_context_modified(qc)
    qc.datasource.has_drill_by_columns.assert_called_once_with(["ds"])


@pytest.mark.parametrize(
    "x_axis",
    [
        "order_date",
        {
            "label": "order_month",
            "sqlExpression": "DATE_TRUNC('month', order_date)",
            "expressionType": "SQL",
        },
    ],
)
def test_query_context_modified_drill_by_timeseries_request_allowed(
    mocker: MockerFixture,
    x_axis: Any,
) -> None:
    """
    The Drill By modal on a timeseries chart keeps the chart's own x-axis, sent
    as a ``BASE_AXIS`` column, next to the drilled column. The x-axis comes from
    the source chart, so it is accepted even though it is not a drillable
    dimension; only the drilled column is checked against the dataset.
    """
    if isinstance(x_axis, str):
        base_axis: dict[str, Any] = {
            "columnType": "BASE_AXIS",
            "sqlExpression": x_axis,
            "label": x_axis,
            "expressionType": "SQL",
            "isColumnReference": True,
            "timeGrain": "P1D",
        }
    else:
        base_axis = {**x_axis, "columnType": "BASE_AXIS", "timeGrain": "P1D"}
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [SimpleNamespace(columns=[base_axis, "gender"], metrics=[_SUM_NUM])],
        source_params={
            "viz_type": "echarts_timeseries_bar",
            "x_axis": x_axis,
            "groupby": ["name"],
            "metrics": [_SUM_NUM],
        },
    )
    assert not query_context_modified(qc)
    qc.datasource.has_drill_by_columns.assert_called_once_with(["gender"])


def test_query_context_modified_drill_by_stored_query_context_values_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Columns and metrics that only appear in the source chart's stored query
    context (e.g. the second query of a mixed chart) are the chart's own and
    are accepted, the same way the chart's own requests are.
    """
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [
            SimpleNamespace(columns=["gender"], metrics=[_SUM_NUM]),
            SimpleNamespace(columns=["name_b"], metrics=["count"]),
        ],
        source_params={"viz_type": "mixed_timeseries", "metrics": [_SUM_NUM]},
        source_query_context={
            "queries": [
                {"columns": ["name"], "metrics": [_SUM_NUM]},
                {"columns": ["name_b"], "metrics": ["count"]},
            ]
        },
    )
    assert not query_context_modified(qc)


def test_query_context_modified_drill_by_non_drillable_columns_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Drill By columns must be drillable dimensions or the source chart's own
    columns; a request listing other dataset columns is not a Drill By query.
    """
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [SimpleNamespace(columns=["gender", "full_name", "id"], metrics=[_SUM_NUM])],
        source_params={"viz_type": "table", "groupby": ["name"], "metrics": [_SUM_NUM]},
    )
    assert query_context_modified(qc)


def test_query_context_modified_drill_by_ungrouped_query_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Drill By always runs a grouped (aggregate) query; a query without a metric
    list returns ungrouped rows and is not something the modal sends.
    """
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [SimpleNamespace(columns=["gender"], metrics=None)],
        source_params={"viz_type": "table", "groupby": ["name"], "metrics": [_SUM_NUM]},
    )
    assert query_context_modified(qc)


def test_query_context_modified_drill_by_adhoc_column_blocked(
    mocker: MockerFixture,
) -> None:
    """A free-form SQL column that is not on the source chart is rejected."""
    adhoc: dict[str, Any] = {
        "label": "x",
        "sqlExpression": "UPPER(full_name)",
        "expressionType": "SQL",
    }
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [SimpleNamespace(columns=[adhoc], metrics=[_SUM_NUM])],
        source_params={"viz_type": "table", "groupby": ["name"], "metrics": [_SUM_NUM]},
    )
    assert query_context_modified(qc)

    # Tagging it as the x-axis does not make it the source chart's x-axis.
    qc.queries = [
        SimpleNamespace(
            columns=[{**adhoc, "columnType": "BASE_AXIS"}], metrics=[_SUM_NUM]
        )
    ]
    assert query_context_modified(qc)


def test_query_context_modified_drill_by_metric_not_on_source_chart_blocked(
    mocker: MockerFixture,
) -> None:
    """Drill By keeps the source chart's metrics; other metrics are rejected."""
    other_metric: dict[str, Any] = {
        "expressionType": "SQL",
        "sqlExpression": "MAX(full_name)",
        "label": "m",
    }
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [SimpleNamespace(columns=["gender"], metrics=[other_metric])],
        source_params={"viz_type": "table", "groupby": ["name"], "metrics": [_SUM_NUM]},
    )
    assert query_context_modified(qc)


def test_query_context_modified_drill_by_missing_source_chart_blocked(
    mocker: MockerFixture,
) -> None:
    """Without the source chart there is nothing to compare the query with."""
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [SimpleNamespace(columns=["gender"], metrics=[_SUM_NUM])],
        source_params=None,
    )
    assert query_context_modified(qc)


@pytest.mark.parametrize(
    "stored", ["not json", "[]", '{"queries": 42}', '{"queries": ["x"]}']
)
def test_query_context_modified_drill_by_unreadable_source_query_context_blocked(
    mocker: MockerFixture,
    stored: str,
) -> None:
    """A source chart whose stored query context cannot be read is rejected."""
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [SimpleNamespace(columns=["gender"], metrics=[_SUM_NUM])],
        source_params={"viz_type": "table", "groupby": ["name"], "metrics": [_SUM_NUM]},
        source_query_context=stored,
    )
    assert query_context_modified(qc)


_TABLE_SOURCE: dict[str, Any] = {
    "viz_type": "table",
    "groupby": ["name"],
    "metrics": [_SUM_NUM, "count"],
}


@pytest.mark.parametrize(
    "orderby",
    [
        [[_SUM_NUM, False]],
        [["count", True]],
        [["SUM(num)", False]],
        [["gender", True]],
        [],
    ],
)
def test_query_context_modified_drill_by_orderby_allowed(
    mocker: MockerFixture,
    orderby: list[Any],
) -> None:
    """
    Sorting by the query's own metric (by value or label), a saved metric of
    the source chart, or the drilled column is accepted.
    """
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [SimpleNamespace(columns=["gender"], metrics=[_SUM_NUM], orderby=orderby)],
        source_params=_TABLE_SOURCE,
    )
    assert not query_context_modified(qc)


@pytest.mark.parametrize(
    "orderby",
    [
        [[{"expressionType": "SQL", "sqlExpression": "MAX(full_name)"}, True]],
        [["full_name", True]],
        [["gender"]],
        "gender",
    ],
)
def test_query_context_modified_drill_by_orderby_blocked(
    mocker: MockerFixture,
    orderby: Any,
) -> None:
    """
    Sorting by an expression or column that is neither on the source chart nor
    drillable, or a malformed order-by, is rejected.
    """
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [SimpleNamespace(columns=["gender"], metrics=[_SUM_NUM], orderby=orderby)],
        source_params=_TABLE_SOURCE,
    )
    assert query_context_modified(qc)


def test_query_context_modified_drill_by_orderby_base_axis_label_not_trusted(
    mocker: MockerFixture,
) -> None:
    """
    A ``BASE_AXIS`` column reference is checked by the column it references,
    so a different label on it does not make that label a sortable term.
    """
    relabeled: dict[str, Any] = {
        "columnType": "BASE_AXIS",
        "sqlExpression": "ds",
        "label": "revenue",
        "expressionType": "SQL",
        "isColumnReference": True,
    }
    query: SimpleNamespace = SimpleNamespace(
        columns=[relabeled], metrics=[_SUM_NUM], orderby=[["revenue", False]]
    )
    qc: MagicMock = _drill_by_ctx(mocker, [query], source_params=_TABLE_SOURCE)
    assert query_context_modified(qc)

    query.orderby = [["ds", False]]
    assert not query_context_modified(qc)


def test_query_context_modified_drill_by_series_limit_metric(
    mocker: MockerFixture,
) -> None:
    """A series-limit metric must be one of the source chart's metrics."""
    query: SimpleNamespace = SimpleNamespace(
        columns=["gender"], metrics=[_SUM_NUM], series_limit_metric="count"
    )
    qc: MagicMock = _drill_by_ctx(mocker, [query], source_params=_TABLE_SOURCE)
    assert not query_context_modified(qc)

    query.series_limit_metric = {
        "expressionType": "SQL",
        "sqlExpression": "MAX(full_name)",
        "label": "m",
    }
    assert query_context_modified(qc)


def test_query_context_modified_drill_by_mixed_chart_series_limit_metric_allowed(
    mocker: MockerFixture,
) -> None:
    """
    A mixed chart's second query ranks series by its own series-limit metric,
    which is stored only in the chart's saved query context; Drill By keeps it.
    """
    count_b: dict[str, Any] = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "num_b"},
        "aggregate": "COUNT",
        "label": "COUNT(num_b)",
    }
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [
            SimpleNamespace(columns=["gender"], metrics=[_SUM_NUM]),
            SimpleNamespace(
                columns=["name_b"],
                metrics=["count"],
                series_limit_metric=count_b,
                orderby=[[count_b, False]],
            ),
        ],
        source_params={"viz_type": "mixed_timeseries", "metrics": [_SUM_NUM]},
        source_query_context={
            "queries": [
                {"columns": ["name"], "metrics": [_SUM_NUM]},
                {
                    "columns": ["name_b"],
                    "metrics": ["count"],
                    "series_limit_metric": count_b,
                },
            ]
        },
    )
    assert not query_context_modified(qc)


def test_query_context_modified_drill_by_rejection_logged(
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A rejected Drill By request logs the source chart id and a fixed reason."""
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [SimpleNamespace(columns=["gender"], metrics=None)],
        source_params=_TABLE_SOURCE,
    )
    with caplog.at_level(logging.WARNING):
        assert query_context_modified(qc)
    assert "source chart 5: query is not grouped" in caplog.text


def test_query_context_modified_drill_by_timeseries_granularity(
    mocker: MockerFixture,
) -> None:
    """
    A timeseries query selects its granularity column, so it must be the
    source chart's own time column or a drillable column.
    """
    query: SimpleNamespace = SimpleNamespace(
        columns=["gender"],
        metrics=[_SUM_NUM],
        is_timeseries=True,
        granularity="order_date",
    )
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [query],
        source_params={**_TABLE_SOURCE, "granularity_sqla": "order_date"},
    )
    assert not query_context_modified(qc)

    query.granularity = "ds"
    assert not query_context_modified(qc)

    query.granularity = "private_ts"
    assert query_context_modified(qc)

    # Without is_timeseries the granularity column only filters the time range.
    query.is_timeseries = False
    assert not query_context_modified(qc)


def test_query_context_modified_drill_by_later_query_checked(
    mocker: MockerFixture,
) -> None:
    """Every query of the request is checked, not only the first."""
    qc: MagicMock = _drill_by_ctx(
        mocker,
        [
            SimpleNamespace(columns=["gender"], metrics=[_SUM_NUM]),
            SimpleNamespace(columns=["gender", "full_name"], metrics=[_SUM_NUM]),
        ],
        source_params=_TABLE_SOURCE,
    )
    assert query_context_modified(qc)


def test_query_context_modified_drill_to_detail_row_expanding_result_type_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Drill to Detail (no ``slice_id``/``chart_id`` at all) is unaffected: it is
    already meant to expose every column of a dataset attached to the
    dashboard, and is validated by raise_for_access rather than here.
    """
    query = SimpleNamespace(
        columns=[], metrics=[], groupby=[], result_type="drill_detail"
    )
    qc = mocker.MagicMock()
    qc.slice_ = None
    qc.form_data = {"dashboardId": 10}
    qc.queries = [query]
    assert not query_context_modified(qc)


def _layer_chart_ctx(
    mocker: MockerFixture,
    query: SimpleNamespace,
    *,
    saved_sql: Optional[str] = None,
) -> MagicMock:
    """
    A deck.gl Multiple Layers layer request as ``Multi.tsx`` builds it: the
    layer chart's ``slice_id`` plus the container's ``parent_slice_id``, with
    no stored chart resolved for the layer.

    ``saved_sql`` is Custom SQL the layer chart was saved with, which the
    request then carries in ``extras.where``; it stands the requesting
    dashboard up so the clause can be recognized as saved. Without it, the
    container is on the guest's dashboard and saved with a ``num > 0`` SQL
    filter, which ``Multi.tsx`` merges into each layer's request.
    """
    if saved_sql is not None:
        return _deck_layer_extras_ctx(
            mocker,
            query.extras["where"],
            layer_sql=saved_sql,
            query=query,
        )
    sql_filter = {
        "expressionType": "SQL",
        "clause": "WHERE",
        "sqlExpression": "num > 0",
    }
    charts = {
        41: Slice(
            id=41,
            params=json.dumps(
                {
                    "viz_type": "deck_multi",
                    "deck_slices": [42],
                    "adhoc_filters": [sql_filter],
                }
            ),
        ),
        42: Slice(id=42, datasource_id=20, datasource_type="table", params="{}"),
    }
    dashboard = Dashboard(id=10, slices=[charts[41]])

    def session_query(model: type) -> MagicMock:
        def filtered(criterion: Any) -> MagicMock:
            key: Any = criterion.right.value
            if isinstance(key, (list, tuple)):
                # ``Slice.id.in_(...)``: the dashboard's deck.gl layer charts.
                return MagicMock(
                    all=MagicMock(return_value=[charts[k] for k in key if k in charts])
                )
            row: Any = dashboard if key == 10 else None
            return MagicMock(
                one_or_none=MagicMock(
                    return_value=row if model is Dashboard else charts.get(key)
                )
            )

        return MagicMock(filter=MagicMock(side_effect=filtered))

    mocker.patch("superset.db.session.query", side_effect=session_query)
    security_manager = MagicMock()
    security_manager.has_guest_access.return_value = True
    security_manager._validate_child_in_parent_multilayer.side_effect = (
        lambda child_slice_id, parent_slice: (
            SupersetSecurityManager._validate_child_in_parent_multilayer(
                security_manager, child_slice_id, parent_slice
            )
        )
    )
    mocker.patch("superset.security_manager", new=security_manager)
    qc = mocker.MagicMock()
    qc.slice_ = None
    qc.result_type = None
    qc._from_cache_replay = False
    qc.datasource.id = 20
    qc.datasource.type = "table"
    # The layer's dataset columns, which its request selects by name.
    qc.datasource.column_names = ["LON", "LAT"]
    qc.form_data = {
        "dashboardId": 10,
        "slice_id": 42,
        "parent_slice_id": 41,
        "viz_type": "deck_scatter",
    }
    qc.queries = [query]
    return qc


@pytest.mark.parametrize("result_type", ["samples", "drill_detail"])
def test_query_context_modified_layer_chart_row_expanding_result_type_blocked(
    mocker: MockerFixture,
    result_type: str,
) -> None:
    """
    A request naming a chart that did not resolve to a stored chart (a deck.gl
    layer chart reached through its container) may not ask for a result type
    that replaces the query's columns with every datasource column.
    """
    query = SimpleNamespace(
        columns=["LON", "LAT"], metrics=[], groupby=[], result_type=result_type
    )
    assert query_context_modified(_layer_chart_ctx(mocker, query))


@pytest.mark.parametrize("result_type", ["samples", "drill_detail"])
def test_query_context_modified_layer_chart_context_row_expanding_blocked(
    mocker: MockerFixture,
    result_type: str,
) -> None:
    """The context-level result type is checked as well as the per-query one."""
    query = SimpleNamespace(
        columns=["LON", "LAT"], metrics=[], groupby=[], result_type=None
    )
    qc = _layer_chart_ctx(mocker, query)
    qc.result_type = result_type
    assert query_context_modified(qc)


@pytest.mark.parametrize("result_type", ["results", "full", None])
def test_query_context_modified_layer_chart_results_request_allowed(
    mocker: MockerFixture,
    result_type: Optional[str],
) -> None:
    """
    The request ``Multi.tsx`` sends for each layer (``result_type: results``,
    the layer's own columns, the container's filters merged in) is unchanged.
    """
    query = SimpleNamespace(
        columns=["LON", "LAT"],
        metrics=[],
        groupby=[],
        result_type=None,
        extras={"where": "(num > 0)"},
    )
    qc = _layer_chart_ctx(mocker, query, saved_sql="num > 0")
    qc.result_type = result_type
    assert not query_context_modified(qc)


@pytest.mark.parametrize("result_type", ["results", "full", None])
def test_query_context_modified_layer_chart_container_filter_allowed(
    mocker: MockerFixture,
    result_type: Optional[str],
) -> None:
    """
    The same layer request when the ``(num > 0)`` clause is the container's
    saved SQL filter, which ``Multi.tsx`` merges into each layer's request.
    """
    query = SimpleNamespace(
        columns=["LON", "LAT"],
        metrics=[],
        groupby=[],
        result_type=None,
        extras={"where": "(num > 0)"},
    )
    qc = _layer_chart_ctx(mocker, query)
    qc.result_type = result_type
    assert not query_context_modified(qc)


def test_query_context_modified_native_filter_row_expanding_result_type_blocked(
    mocker: MockerFixture,
) -> None:
    """
    A native-filter request limited to its target column is still rejected
    when it asks for a row-expanding result type (``samples``/``drill_detail``):
    those preparers replace the column list with every datasource column,
    which would bypass the target-column allowlist entirely.
    """
    query = SimpleNamespace(
        columns=["region"], metrics=[], groupby=[], result_type="samples"
    )
    qc = _native_filter_ctx(mocker, [query])
    assert query_context_modified(qc)

    query = SimpleNamespace(
        columns=["region"], metrics=[], groupby=[], result_type="drill_detail"
    )
    qc = _native_filter_ctx(mocker, [query])
    assert query_context_modified(qc)


def test_query_context_modified_native_filter_without_type_marker_blocked(
    mocker: MockerFixture,
) -> None:
    """
    A request identified by native_filter_id is constrained even when the
    NATIVE_FILTER type marker is absent.
    """
    query = SimpleNamespace(columns=["ssn"], metrics=[], groupby=[])
    qc = _native_filter_ctx(mocker, [query])
    del qc.form_data["type"]
    assert query_context_modified(qc)


#: Custom SQL an editor saved on a chart's adhoc filter.
_SAVED_CHART_SQL = "num > 100"

#: Custom SQL an editor saved as a native filter's "Pre-filter available values".
_SAVED_PRE_FILTER_SQL = "region <> 'internal'"

#: SQL no chart or filter on the dashboard carries.
_INJECTED_SQL = "ssn IS NOT NULL"


def _sql_adhoc_filter(expression: str) -> dict[str, Any]:
    """An adhoc filter as the Custom SQL tab saves it."""
    return {
        "expressionType": "SQL",
        "clause": "WHERE",
        "sqlExpression": expression,
    }


def _composed_where(*expressions: str) -> str:
    """Mirror ``processFilters.ts``/``_sanitize_clause``: ``(a) AND (b)``."""
    return " AND ".join(f"({expression})" for expression in expressions)


def _saved_chart(
    chart_id: int,
    *,
    params: Optional[dict[str, Any]] = None,
    query_context: Optional[dict[str, Any]] = None,
    datasource_id: int = 20,
) -> Slice:
    """
    A chart saved on the dashboard the chartless request was made from, on the
    request's datasource (id 20) unless ``datasource_id`` says otherwise.
    """
    return Slice(
        id=chart_id,
        datasource_id=datasource_id,
        datasource_type="table",
        params=json.dumps(params or {}),
        query_context=json.dumps(query_context) if query_context else None,
    )


def _dashboard_stub(
    mocker: MockerFixture,
    *,
    charts: Optional[list[Slice]] = None,
    native_filters: Optional[list[dict[str, Any]]] = None,
) -> MagicMock:
    """A dashboard carrying the SQL its charts and native filters saved."""
    dashboard: MagicMock = mocker.MagicMock()
    dashboard.id = 10
    dashboard.slices = charts or []
    dashboard.json_metadata = json.dumps(
        {"native_filter_configuration": native_filters or []}
    )
    return dashboard


def _chartless_extras_ctx(
    mocker: MockerFixture,
    queries: list[Any],
    *,
    form_data: dict[str, Any],
    dashboard: Optional[MagicMock] = None,
    source_chart: Optional[Slice] = None,
    layer_charts: Optional[list[Slice]] = None,
    guest_access: bool = True,
) -> MagicMock:
    """
    A chartless guest request made from a dashboard, with the dashboard lookup,
    any Drill By source-chart lookup and any deck.gl layer-chart lookup patched.
    """
    qc: MagicMock = mocker.MagicMock()
    qc.slice_ = None
    qc.result_type = None
    qc._from_cache_replay = False
    qc.form_data = form_data
    qc.queries = queries
    qc.datasource.id = 20
    qc.datasource.type = "table"
    qc.datasource.column_names = _DATASET_COLUMNS
    qc.datasource.has_drill_by_columns.side_effect = lambda names: (
        bool(names) and set(names).issubset(_DRILLABLE_COLUMNS)
    )

    # A chart lookup by id finds that chart among the ones the request can
    # reach (the source chart, the dashboard's charts and the deck.gl layer
    # charts), else the source chart, as before.
    charts_by_id: dict[Any, Slice] = {
        chart.id: chart
        for chart in [
            *(layer_charts or []),
            *(list(dashboard.slices) if dashboard is not None else []),
            *([source_chart] if source_chart is not None else []),
        ]
    }

    def _chart_lookup(criterion: Any) -> MagicMock:
        found: MagicMock = mocker.MagicMock()
        key: Any = getattr(getattr(criterion, "right", None), "value", None)
        if isinstance(key, (list, tuple)):  # ``Slice.id.in_(ids)``: the layer charts
            found.all.return_value = [
                chart for chart in layer_charts or [] if chart.id in set(key)
            ]
        else:
            found.one_or_none.return_value = charts_by_id.get(key, source_chart)
        return found

    def _session_query(model: Any) -> MagicMock:
        chain: MagicMock = mocker.MagicMock()
        if model is Dashboard:
            chain.filter.return_value.one_or_none.return_value = dashboard
        else:
            chain.filter.side_effect = _chart_lookup
        return chain

    mocker.patch("superset.db.session.query", side_effect=_session_query)
    mocker.patch.object(
        SupersetSecurityManager, "has_guest_access", return_value=guest_access
    )
    return qc


def test_query_context_modified_chartless_saved_chart_sql_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Drill to Detail forwards the source chart's own ``extras`` (see
    ``getDrillPayload``) on a samples request that names no chart, only the
    dashboard. The chart saved that SQL, so the request is accepted.
    """
    query = SimpleNamespace(
        columns=[],
        metrics=[],
        groupby=[],
        extras={"where": _composed_where(_SAVED_CHART_SQL)},
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(
            mocker,
            charts=[
                _saved_chart(
                    7,
                    params={"adhoc_filters": [_sql_adhoc_filter(_SAVED_CHART_SQL)]},
                )
            ],
        ),
    )
    assert not query_context_modified(qc)


def test_query_context_modified_chartless_stored_query_context_sql_allowed(
    mocker: MockerFixture,
) -> None:
    """
    A dashboard chart's stored query context counts as saved SQL too, matching
    what ``_collect_allowed_sql`` allows on the chart path.
    """
    query = SimpleNamespace(
        columns=[],
        metrics=[],
        groupby=[],
        extras={"where": _composed_where(_SAVED_CHART_SQL)},
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(
            mocker,
            charts=[
                _saved_chart(
                    7,
                    query_context={
                        "queries": [
                            {"extras": {"where": _composed_where(_SAVED_CHART_SQL)}}
                        ]
                    },
                )
            ],
        ),
    )
    assert not query_context_modified(qc)


def test_query_context_modified_chartless_injected_sql_blocked(
    mocker: MockerFixture,
) -> None:
    """
    A chartless request may not carry a predicate no chart or filter on the
    requesting dashboard saved.
    """
    query = SimpleNamespace(
        columns=[],
        metrics=[],
        groupby=[],
        extras={"where": _composed_where(_INJECTED_SQL)},
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(
            mocker,
            charts=[
                _saved_chart(
                    7,
                    params={"adhoc_filters": [_sql_adhoc_filter(_SAVED_CHART_SQL)]},
                )
            ],
        ),
    )
    assert query_context_modified(qc)


def test_query_context_modified_chartless_injected_having_blocked(
    mocker: MockerFixture,
) -> None:
    """``extras.having`` is checked alongside ``extras.where``."""
    query = SimpleNamespace(
        columns=[],
        metrics=[],
        groupby=[],
        extras={"having": _composed_where(_INJECTED_SQL)},
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(mocker, charts=[_saved_chart(7)]),
    )
    assert query_context_modified(qc)


def test_query_context_modified_chartless_injected_jinja_is_not_rendered(
    mocker: MockerFixture,
) -> None:
    """
    An injected predicate carrying Jinja is rejected on its raw text, with no
    template processor consulted: the payload check runs before
    ``QueryObject.validate`` renders ``extras`` (see
    ``QueryContextProcessor.raise_for_access``), so guest-supplied template
    code is never evaluated.
    """
    get_template_processor = mocker.patch(
        "superset.jinja_context.get_template_processor"
    )
    query = SimpleNamespace(
        columns=[],
        metrics=[],
        groupby=[],
        extras={"where": _composed_where("num > {{ 1 + 1 }}")},
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(
            mocker,
            charts=[
                _saved_chart(
                    7,
                    params={"adhoc_filters": [_sql_adhoc_filter(_SAVED_CHART_SQL)]},
                )
            ],
        ),
    )
    assert query_context_modified(qc)
    get_template_processor.assert_not_called()


def test_query_context_modified_chartless_saved_jinja_sql_allowed(
    mocker: MockerFixture,
) -> None:
    """
    A chart whose Custom SQL filter contains Jinja is forwarded verbatim by
    Drill to Detail, so the comparison is on the unrendered text the chart
    saved and the request is accepted.
    """
    saved = "username = '{{ current_username() }}'"
    query = SimpleNamespace(
        columns=[],
        metrics=[],
        groupby=[],
        extras={"where": _composed_where(saved)},
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(
            mocker,
            charts=[
                _saved_chart(7, params={"adhoc_filters": [_sql_adhoc_filter(saved)]})
            ],
        ),
    )
    assert not query_context_modified(qc)


def test_query_context_modified_chartless_without_dashboard_id_blocked(
    mocker: MockerFixture,
) -> None:
    """
    A chartless request that names no dashboard has nothing to validate its
    SQL against, so it fails closed.
    """
    query = SimpleNamespace(
        columns=[],
        metrics=[],
        groupby=[],
        extras={"where": _composed_where(_SAVED_CHART_SQL)},
    )
    qc = _chartless_extras_ctx(
        mocker, [query], form_data={"viz_type": "table"}, dashboard=None
    )
    assert query_context_modified(qc)


def test_query_context_modified_chartless_empty_filter_sentinel_allowed(
    mocker: MockerFixture,
) -> None:
    """
    The ``1 = 0`` predicate a required-but-empty Select filter injects is
    always allowed, even with no dashboard to compare against - and it is
    recognized without loading one, since it is the commonest clause an
    embedded dashboard sends.
    """
    allowed_sql = mocker.patch(
        "superset.security.manager._dashboard_allowed_extras_sql"
    )
    query = SimpleNamespace(
        columns=[],
        metrics=[],
        groupby=[],
        extras={"where": _composed_where(EMPTY_FILTER_SQL_EXPRESSION)},
    )
    qc = _chartless_extras_ctx(
        mocker, [query], form_data={"viz_type": "table"}, dashboard=None
    )
    assert not query_context_modified(qc)
    allowed_sql.assert_not_called()


def test_query_context_modified_chartless_without_guest_access_blocked(
    mocker: MockerFixture,
) -> None:
    """
    A dashboard the guest token does not grant contributes no allowed SQL,
    even when the dashboard itself carries the predicate.
    """
    query = SimpleNamespace(
        columns=[],
        metrics=[],
        groupby=[],
        extras={"where": _composed_where(_SAVED_CHART_SQL)},
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(
            mocker,
            charts=[
                _saved_chart(
                    7,
                    params={"adhoc_filters": [_sql_adhoc_filter(_SAVED_CHART_SQL)]},
                )
            ],
        ),
        guest_access=False,
    )
    assert query_context_modified(qc)


@pytest.mark.parametrize("result_type", ["columns", "timegrains"])
def test_query_context_modified_chartless_metadata_request_sql_blocked(
    mocker: MockerFixture,
    result_type: str,
) -> None:
    """
    Column and time-grain options are answered from the datasource and select
    no rows, so a row-restricting clause on one is rejected outright - even
    when the dashboard does carry that SQL.
    """
    query = SimpleNamespace(
        columns=[],
        metrics=[],
        groupby=[],
        result_type=result_type,
        extras={"where": _composed_where(_SAVED_CHART_SQL)},
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(
            mocker,
            charts=[
                _saved_chart(
                    7,
                    params={"adhoc_filters": [_sql_adhoc_filter(_SAVED_CHART_SQL)]},
                )
            ],
        ),
    )
    assert query_context_modified(qc)


def _native_filter_extras_ctx(
    mocker: MockerFixture,
    where: str,
    *,
    pre_filter: str = _SAVED_PRE_FILTER_SQL,
) -> MagicMock:
    """
    A native-filter value request carrying ``where``, on a filter saved with
    ``pre_filter`` as its "Pre-filter available values" SQL.
    """
    query = SimpleNamespace(
        columns=["region"],
        metrics=[],
        groupby=[],
        extras={"where": where},
    )
    return _chartless_extras_ctx(
        mocker,
        [query],
        form_data={
            "type": "NATIVE_FILTER",
            "native_filter_id": "F1",
            "dashboardId": 10,
        },
        dashboard=_dashboard_stub(
            mocker,
            native_filters=[
                {
                    "id": "F1",
                    "targets": [{"datasetId": 20, "column": {"name": "region"}}],
                    "controlValues": {},
                    "adhoc_filters": [_sql_adhoc_filter(pre_filter)],
                }
            ],
        ),
    )


def test_query_context_modified_native_filter_saved_pre_filter_allowed(
    mocker: MockerFixture,
) -> None:
    """
    A native filter configured with "Pre-filter available values" sends that
    Custom SQL as ``extras.where`` on its value request, which is accepted.
    """
    qc = _native_filter_extras_ctx(mocker, _composed_where(_SAVED_PRE_FILTER_SQL))
    assert not query_context_modified(qc)


def test_query_context_modified_native_filter_injected_pre_filter_blocked(
    mocker: MockerFixture,
) -> None:
    """A native-filter value request may not substitute its own predicate."""
    qc = _native_filter_extras_ctx(mocker, _composed_where(_INJECTED_SQL))
    assert query_context_modified(qc)


def _drill_by_extras_ctx(
    mocker: MockerFixture,
    where: str,
    *,
    saved_sql: str = _SAVED_CHART_SQL,
) -> MagicMock:
    """
    A Drill By request carrying ``where``, drilled from a chart saved with
    ``saved_sql`` as its Custom SQL filter.
    """
    source_chart = _saved_chart(
        5,
        params={
            "viz_type": "table",
            "groupby": ["name"],
            "metrics": [_SUM_NUM],
            "adhoc_filters": [_sql_adhoc_filter(saved_sql)],
        },
    )
    query = SimpleNamespace(
        columns=["gender"],
        metrics=[_SUM_NUM],
        extras={"where": where},
    )
    return _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "slice_id": 0, "chart_id": 5},
        dashboard=_dashboard_stub(mocker, charts=[source_chart]),
        source_chart=source_chart,
    )


def test_query_context_modified_drill_by_source_chart_sql_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Drill By re-runs the source chart's own query, Custom SQL filter included,
    so that predicate is accepted.
    """
    qc = _drill_by_extras_ctx(mocker, _composed_where(_SAVED_CHART_SQL))
    assert not query_context_modified(qc)


def test_query_context_modified_drill_by_injected_sql_blocked(
    mocker: MockerFixture,
) -> None:
    """A Drill By request may not add a predicate of its own."""
    qc = _drill_by_extras_ctx(mocker, _composed_where(_INJECTED_SQL))
    assert query_context_modified(qc)


def _deck_layer_extras_ctx(
    mocker: MockerFixture,
    where: str,
    *,
    layer_sql: str = _SAVED_CHART_SQL,
    query: Optional[SimpleNamespace] = None,
) -> MagicMock:
    """
    A deck.gl Multiple Layers layer request carrying ``where``, where the
    layer chart (reached only through its container's ``deck_slices``, so not
    placed on the dashboard itself) saved ``layer_sql``.
    """
    container = _saved_chart(41, params={"viz_type": "deck_multi", "deck_slices": [42]})
    layer = _saved_chart(42, params={"adhoc_filters": [_sql_adhoc_filter(layer_sql)]})
    query = query or SimpleNamespace(
        columns=["LON", "LAT"],
        metrics=[],
        groupby=[],
        result_type=None,
        extras={"where": where},
    )
    return _chartless_extras_ctx(
        mocker,
        [query],
        form_data={
            "dashboardId": 10,
            "slice_id": 42,
            "parent_slice_id": 41,
            "viz_type": "deck_scatter",
        },
        dashboard=_dashboard_stub(mocker, charts=[container]),
        layer_charts=[layer],
    )


def test_query_context_modified_layer_chart_saved_sql_allowed(
    mocker: MockerFixture,
) -> None:
    """
    A deck.gl layer chart's own Custom SQL filter is allowed: the dashboard
    renders that layer through its container, even though the layer chart is
    not placed on the dashboard (see ``_validate_child_in_parent_multilayer``).
    """
    qc = _deck_layer_extras_ctx(mocker, _composed_where(_SAVED_CHART_SQL))
    assert not query_context_modified(qc)


def test_query_context_modified_layer_chart_injected_sql_blocked(
    mocker: MockerFixture,
) -> None:
    """A layer request may not carry a predicate the layer chart never saved."""
    qc = _deck_layer_extras_ctx(mocker, _composed_where(_INJECTED_SQL))
    assert query_context_modified(qc)


@pytest.mark.parametrize(
    "pre_filter",
    [
        "label = 'A) AND (B'",
        "label = '('",
        "num > 1\n",
    ],
)
def test_query_context_modified_native_filter_awkward_pre_filter_allowed(
    mocker: MockerFixture,
    pre_filter: str,
) -> None:
    """
    A saved expression whose own text defeats the ``) AND (`` split, or that
    ends in a newline, is still recognized: the allowed set carries every
    expression in the wrapped form a lone saved filter is sent as.
    """
    qc = _native_filter_extras_ctx(
        mocker, _composed_where(pre_filter), pre_filter=pre_filter
    )
    assert not query_context_modified(qc)


def test_query_context_modified_chartless_sentinel_with_saved_sql_allowed(
    mocker: MockerFixture,
) -> None:
    """
    The Drill to Detail payload a dashboard with a required-but-empty Select
    filter actually sends: the chart's own Custom SQL filter composed with the
    empty-filter sentinel. Both halves are allowed.
    """
    query = SimpleNamespace(
        columns=[],
        metrics=[],
        groupby=[],
        extras={
            "where": _composed_where(_SAVED_CHART_SQL, EMPTY_FILTER_SQL_EXPRESSION)
        },
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(
            mocker,
            charts=[
                _saved_chart(
                    7,
                    params={"adhoc_filters": [_sql_adhoc_filter(_SAVED_CHART_SQL)]},
                )
            ],
        ),
    )
    assert not query_context_modified(qc)


@pytest.mark.parametrize("result_type", ["columns", "timegrains"])
def test_query_context_modified_chartless_metadata_sentinel_allowed(
    mocker: MockerFixture,
    result_type: str,
) -> None:
    """
    The empty-filter sentinel selects no rows, so a column or time-grain
    options request carrying only it is accepted, and needs no dashboard.
    """
    query = SimpleNamespace(
        columns=[],
        metrics=[],
        groupby=[],
        result_type=result_type,
        extras={"where": _composed_where(EMPTY_FILTER_SQL_EXPRESSION)},
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(mocker),
    )
    assert not query_context_modified(qc)


def test_query_context_modified_chartless_unreadable_chart_skipped(
    mocker: MockerFixture,
) -> None:
    """
    A chart whose ``params`` cannot be parsed contributes nothing, and the
    rest of the dashboard is still read: the sibling chart's saved SQL is
    accepted rather than the whole request failing closed.
    """
    query = SimpleNamespace(
        columns=[],
        metrics=[],
        groupby=[],
        extras={"where": _composed_where(_SAVED_CHART_SQL)},
    )
    unreadable = Slice(id=6, params="{", query_context=None)
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=_dashboard_stub(
            mocker,
            charts=[
                unreadable,
                _saved_chart(
                    7,
                    params={"adhoc_filters": [_sql_adhoc_filter(_SAVED_CHART_SQL)]},
                ),
            ],
        ),
    )
    assert not query_context_modified(qc)


def test_query_context_modified_chartless_malformed_json_metadata_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Unparseable ``json_metadata`` yields no native-filter SQL rather than
    raising out of the access check, so a pre-filter request fails closed.
    """
    dashboard = _dashboard_stub(mocker)
    dashboard.json_metadata = "{"
    query = SimpleNamespace(
        columns=["region"],
        metrics=[],
        groupby=[],
        extras={"where": _composed_where(_SAVED_PRE_FILTER_SQL)},
    )
    qc = _chartless_extras_ctx(
        mocker,
        [query],
        form_data={"dashboardId": 10, "viz_type": "table"},
        dashboard=dashboard,
    )
    assert query_context_modified(qc)


def test_query_context_modified_mixed_chart(mocker: MockerFixture) -> None:
    """
    Test the `query_context_modified` function for a mixed chart request.

    The metrics in the mixed chart are a nested dictionary (due to `columns`), and need
    to be serialized to JSON with the keys sorted in order to compare the request
    metrics with the chart metrics.
    """
    stored_metrics = [
        {
            "optionName": "metric_vgops097wej_g8uff99zhk7",
            "label": "AVG(num)",
            "expressionType": "SIMPLE",
            "column": {"column_name": "num", "type": "BIGINT(20)"},
            "aggregate": "AVG",
        }
    ]
    # different order (remember, dicts have order!)
    requested_metrics = [
        {
            "aggregate": "AVG",
            "column": {"column_name": "num", "type": "BIGINT(20)"},
            "expressionType": "SIMPLE",
            "label": "AVG(num)",
            "optionName": "metric_vgops097wej_g8uff99zhk7",
        }
    ]

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "metrics": stored_metrics,
    }

    query_context.form_data = {
        "slice_id": 42,
        "metrics": requested_metrics,
    }
    query_context.queries = [QueryObject(metrics=requested_metrics)]  # type: ignore
    assert not query_context_modified(query_context)


def test_query_context_modified_sankey_tampered(mocker: MockerFixture) -> None:
    """
    Test the `query_context_modified` function for a sankey chart request.
    """
    query_context = mocker.MagicMock()
    query_context.queries = [
        QueryObject(
            apply_fetch_values_predicate=False,
            columns=["bot_id", "channel_id"],
            extras={"having": "", "where": ""},
            filter=[
                {
                    "col": "bot_profile__updated",
                    "op": "TEMPORAL_RANGE",
                    "val": "No filter",
                }
            ],
            from_dttm=None,
            granularity=None,
            inner_from_dttm=None,
            inner_to_dttm=None,
            is_rowcount=False,
            is_timeseries=False,
            metrics=["count"],
            order_desc=True,
            orderby=[],
            row_limit=10000,
            row_offset=0,
            series_columns=[],
            series_limit=0,
            series_limit_metric=None,
            time_shift=None,
            to_dttm=None,
        ),
    ]
    query_context.form_data = {
        "datasource": "12__table",
        "viz_type": "sankey_v2",
        "slice_id": 97,
        "url_params": {},
        "source": "bot_id",
        "target": "channel_id",
        "metric": "count",
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "No filter",
                "expressionType": "SIMPLE",
                "operator": "TEMPORAL_RANGE",
                "subject": "bot_profile__updated",
            }
        ],
        "row_limit": 10000,
        "color_scheme": "supersetColors",
        "dashboards": [11],
        "extra_form_data": {},
        "label_colors": {},
        "shared_label_colors": [],
        "map_label_colors": {},
        "extra_filters": [],
        "dashboardId": 11,
        "force": False,
        "result_format": "json",
        "result_type": "full",
    }
    query_context.slice_.id = 97
    query_context.slice_.params_dict = {
        "datasource": "12__table",
        "viz_type": "sankey_v2",
        "slice_id": 97,
        "source": "bot_id",
        "target": "channel_id",
        "metric": "count",
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "No filter",
                "expressionType": "SIMPLE",
                "operator": "TEMPORAL_RANGE",
                "subject": "bot_profile__updated",
            }
        ],
        "row_limit": 10000,
        "color_scheme": "supersetColors",
        "extra_form_data": {},
        "dashboards": [11],
    }
    query_context.slice_.query_context = json.dumps(
        {
            "datasource": {"id": 12, "type": "table"},
            "force": False,
            "queries": [
                {
                    "filters": [
                        {
                            "col": "bot_profile__updated",
                            "op": "TEMPORAL_RANGE",
                            "val": "No filter",
                        }
                    ],
                    "extras": {"having": "", "where": ""},
                    "applied_time_extras": {},
                    "columns": [],
                    "metrics": ["count"],
                    "annotation_layers": [],
                    "row_limit": 10000,
                    "series_limit": 0,
                    "order_desc": True,
                    "url_params": {},
                    "custom_params": {},
                    "custom_form_data": {},
                    "groupby": ["bot_id", "channel_id"],
                }
            ],
            "form_data": {
                "datasource": "12__table",
                "viz_type": "sankey_v2",
                "slice_id": 97,
                "source": "bot_id",
                "target": "channel_id",
                "metric": "count",
                "adhoc_filters": [
                    {
                        "clause": "WHERE",
                        "comparator": "No filter",
                        "expressionType": "SIMPLE",
                        "operator": "TEMPORAL_RANGE",
                        "subject": "bot_profile__updated",
                    }
                ],
                "row_limit": 10000,
                "color_scheme": "supersetColors",
                "extra_form_data": {},
                "dashboards": [11],
                "force": False,
                "result_format": "json",
                "result_type": "full",
            },
            "result_format": "json",
            "result_type": "full",
        }
    )
    assert not query_context_modified(query_context)


def test_query_context_modified_orderby(mocker: MockerFixture) -> None:
    """
    Test the `query_context_modified` function when the ORDER BY is modified.
    """
    tampered_groupby: AdhocMetric = {
        "aggregate": "",
        "column": None,
        "expressionType": "SQL",
        "hasCustomLabel": False,
        "label": "random()",
        "sqlExpression": "random()",
    }

    query_context = mocker.MagicMock()
    query_context.queries = [
        QueryObject(
            apply_fetch_values_predicate=False,
            columns=["gender"],
            extras={"having": "", "where": ""},
            filter=[{"col": "ds", "op": "TEMPORAL_RANGE", "val": "No filter"}],
            from_dttm=None,
            granularity=None,
            inner_from_dttm=None,
            inner_to_dttm=None,
            is_rowcount=False,
            is_timeseries=False,
            metrics=["count"],
            order_desc=True,
            orderby=[(tampered_groupby, False)],
            row_limit=1000,
            row_offset=0,
            series_columns=[],
            series_limit=0,
            series_limit_metric=tampered_groupby,
            time_shift=None,
            to_dttm=None,
        ),
    ]
    query_context.form_data = {
        "datasource": "2__table",
        "viz_type": "table",
        "slice_id": 101,
        "url_params": {
            "datasource_id": "2",
            "datasource_type": "table",
            "save_action": "saveas",
            "slice_id": "101",
        },
        "query_mode": "aggregate",
        "groupby": ["gender"],
        "time_grain_sqla": "P1D",
        "temporal_columns_lookup": {"ds": True},
        "metrics": ["count"],
        "all_columns": [],
        "percent_metrics": [],
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "No filter",
                "expressionType": "SIMPLE",
                "operator": "TEMPORAL_RANGE",
                "subject": "ds",
            }
        ],
        "timeseries_limit_metric": {
            "aggregate": None,
            "column": None,
            "datasourceWarning": False,
            "expressionType": "SQL",
            "hasCustomLabel": False,
            "label": "random()",
            "optionName": "metric_3kwbghgzkv9_wz84h9j1p5d",
            "sqlExpression": "random()",
        },
        "order_by_cols": [],
        "row_limit": 1000,
        "server_page_length": 10,
        "order_desc": True,
        "table_timestamp_format": "smart_date",
        "allow_render_html": True,
        "show_cell_bars": True,
        "color_pn": True,
        "comparison_color_scheme": "Green",
        "comparison_type": "values",
        "extra_form_data": {},
        "force": False,
        "result_format": "json",
        "result_type": "full",
    }
    query_context.slice_.id = 101
    query_context.slice_.params_dict = {
        "datasource": "2__table",
        "viz_type": "table",
        "query_mode": "aggregate",
        "groupby": ["gender"],
        "time_grain_sqla": "P1D",
        "temporal_columns_lookup": {"ds": True},
        "metrics": ["count"],
        "all_columns": [],
        "percent_metrics": [],
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "subject": "ds",
                "operator": "TEMPORAL_RANGE",
                "comparator": "No filter",
                "expressionType": "SIMPLE",
            }
        ],
        "order_by_cols": [],
        "row_limit": 1000,
        "server_page_length": 10,
        "order_desc": True,
        "table_timestamp_format": "smart_date",
        "allow_render_html": True,
        "show_cell_bars": True,
        "color_pn": True,
        "comparison_color_scheme": "Green",
        "comparison_type": "values",
        "extra_form_data": {},
        "dashboards": [],
    }
    query_context.slice_.query_context = json.dumps(
        {
            "datasource": {"id": 2, "type": "table"},
            "force": False,
            "queries": [
                {
                    "filters": [
                        {"col": "ds", "op": "TEMPORAL_RANGE", "val": "No filter"}
                    ],
                    "extras": {"having": "", "where": ""},
                    "applied_time_extras": {},
                    "columns": ["gender"],
                    "metrics": ["count"],
                    "orderby": [],
                    "annotation_layers": [],
                    "row_limit": 1000,
                    "series_limit": 0,
                    "order_desc": True,
                    "url_params": {},
                    "custom_params": {},
                    "custom_form_data": {},
                    "post_processing": [],
                    "time_offsets": [],
                }
            ],
            "form_data": {
                "datasource": "2__table",
                "viz_type": "table",
                "query_mode": "aggregate",
                "groupby": ["gender"],
                "time_grain_sqla": "P1D",
                "temporal_columns_lookup": {"ds": True},
                "metrics": ["count"],
                "all_columns": [],
                "percent_metrics": [],
                "adhoc_filters": [
                    {
                        "clause": "WHERE",
                        "subject": "ds",
                        "operator": "TEMPORAL_RANGE",
                        "comparator": "No filter",
                        "expressionType": "SIMPLE",
                    }
                ],
                "order_by_cols": [],
                "row_limit": 1000,
                "server_page_length": 10,
                "order_desc": True,
                "table_timestamp_format": "smart_date",
                "allow_render_html": True,
                "show_cell_bars": True,
                "color_pn": True,
                "comparison_color_scheme": "Green",
                "comparison_type": "values",
                "extra_form_data": {},
                "dashboards": [],
                "force": False,
                "result_format": "json",
                "result_type": "full",
            },
            "result_format": "json",
            "result_type": "full",
        }
    )
    assert query_context_modified(query_context)


def _table_sort_query_context(
    mocker: MockerFixture,
    orderby: list[Any],
    *,
    stored_metrics: Optional[list[Any]] = None,
    with_stored_query_context: bool = True,
) -> Any:
    """
    Build a minimal table-chart query context for a guest that sorts by
    ``orderby``. The stored chart groups by ``gender`` and aggregates ``count``.
    """
    metrics: list[Any] = stored_metrics if stored_metrics is not None else ["count"]
    query_context = mocker.MagicMock()
    query_context.queries = [
        QueryObject(columns=["gender"], metrics=metrics, orderby=orderby),
    ]
    query_context.form_data = {"slice_id": 101, "groupby": ["gender"]}
    query_context.slice_.id = 101
    query_context.slice_.params_dict = {"groupby": ["gender"], "metrics": metrics}
    query_context.slice_.query_context = (
        json.dumps({"queries": [{"columns": ["gender"], "metrics": metrics}]})
        if with_stored_query_context
        else None
    )
    return query_context


def _series_limit_metric_query_context(
    mocker: MockerFixture,
    requested_metric: Any,
    *,
    stored_metrics: Optional[list[Any]] = None,
    form_metric_key: str = "series_limit_metric",
) -> Any:
    """
    Build a minimal chart query context with a series-limit metric selector.
    """
    metrics: list[Any] = stored_metrics if stored_metrics is not None else ["count"]
    query_kwargs: dict[str, Any] = {"metrics": metrics}
    if form_metric_key == "series_limit_metric":
        query_kwargs["series_limit_metric"] = requested_metric

    query_context = mocker.MagicMock()
    query_context.queries = [
        QueryObject(**query_kwargs),
    ]
    query_context.form_data = {
        "slice_id": 101,
        "metrics": metrics,
        form_metric_key: requested_metric,
    }
    query_context.slice_.id = 101
    query_context.slice_.params_dict = {
        "metrics": metrics,
    }
    query_context.slice_.query_context = json.dumps({"queries": [{"metrics": metrics}]})
    return query_context


def test_query_context_modified_orderby_sort_by_column(mocker: MockerFixture) -> None:
    """A guest sorting an embedded table by an existing column is allowed."""
    query_context = _table_sort_query_context(mocker, orderby=[("gender", True)])
    assert not query_context_modified(query_context)


def test_query_context_modified_orderby_sort_by_metric(mocker: MockerFixture) -> None:
    """A guest sorting by an existing metric is allowed."""
    query_context = _table_sort_query_context(mocker, orderby=[("count", False)])
    assert not query_context_modified(query_context)


def test_query_context_modified_orderby_sort_by_adhoc_metric(
    mocker: MockerFixture,
) -> None:
    """A guest sorting by an existing adhoc metric definition is allowed."""
    adhoc_metric: AdhocMetric = {
        "aggregate": "SUM",
        "column": {"column_name": "num"},
        "expressionType": "SIMPLE",
        "hasCustomLabel": False,
        "label": "SUM(num)",
    }
    query_context = _table_sort_query_context(
        mocker,
        orderby=[(adhoc_metric, False)],
        stored_metrics=[adhoc_metric],
    )
    assert not query_context_modified(query_context)


def test_query_context_modified_orderby_unknown_column(mocker: MockerFixture) -> None:
    """A guest sorting by a column the chart does not reference is rejected."""
    query_context = _table_sort_query_context(mocker, orderby=[("salary", True)])
    assert query_context_modified(query_context)


def test_query_context_modified_orderby_empty(mocker: MockerFixture) -> None:
    """An empty order-by is not a modification."""
    query_context = _table_sort_query_context(mocker, orderby=[])
    assert not query_context_modified(query_context)


def test_query_context_modified_orderby_legacy_singular_metric(
    mocker: MockerFixture,
) -> None:
    """A guest sorting by a legacy ``metric`` (singular) field is allowed."""
    query_context = _table_sort_query_context(
        mocker,
        orderby=[("num_sold", False)],
        stored_metrics=[],
        with_stored_query_context=False,
    )
    query_context.slice_.params_dict = {
        "columns": ["gender"],
        "groupby": ["gender"],
        "metric": "num_sold",
    }
    assert not query_context_modified(query_context)


def test_query_context_modified_orderby_malformed_entry(
    mocker: MockerFixture,
) -> None:
    """A malformed order-by entry (not a ``(term, bool)`` pair) is rejected."""
    query_context = _table_sort_query_context(mocker, orderby=[["gender"]])
    assert query_context_modified(query_context)


def test_query_context_modified_orderby_sort_by_stored_qc_only_column(
    mocker: MockerFixture,
) -> None:
    """A column present only in the stored query context is an allowed sort target."""
    query_context = _table_sort_query_context(mocker, orderby=[("age", True)])
    # "age" is absent from params_dict but exposed via the stored query context,
    # so sorting by it must be allowed.
    query_context.slice_.params_dict = {"groupby": ["gender"], "metrics": ["count"]}
    query_context.slice_.query_context = json.dumps(
        {"queries": [{"columns": ["gender", "age"], "metrics": ["count"]}]}
    )
    assert not query_context_modified(query_context)


def test_collect_sortable_identifiers_includes_stored_qc_all_columns(
    mocker: MockerFixture,
) -> None:
    """``all_columns`` exposed via the stored query context is a valid sort target."""
    stored_chart = mocker.MagicMock()
    stored_chart.params_dict = {"groupby": ["gender"], "metrics": ["count"]}
    allowed = _collect_sortable_identifiers(
        stored_chart,
        {"queries": [{"all_columns": ["gender", "age"], "metrics": ["count"]}]},
    )
    assert freeze_value("age") in allowed


def test_query_context_modified_time_grain_native_filter(
    mocker: MockerFixture,
) -> None:
    """
    Test `query_context_modified` when a guest applies a Time Grain native filter.

    Reproduces https://github.com/apache/superset/issues/32768.

    On a chart that uses a generic x-axis, the selected time grain is baked into the
    ``BASE_AXIS`` adhoc column as a ``timeGrain`` property (see
    ``normalizeTimeColumn`` on the frontend, which copies ``extras.time_grain_sqla``
    onto the column). A Time Grain native filter is a supported, read-only guest
    interaction: it only changes the granularity at which the *same* dimension is
    bucketed, never which metrics or columns are queried.

    Previously, because the changed time grain travels inside the ``columns``
    payload, the subset comparison treated the request as tampering and
    ``query_context_modified`` returned ``True`` -- so guests hit "Guest user cannot
    modify chart payload" whenever they picked a grain other than the chart default.

    ``freeze_value`` now drops the guest-overridable ``timeGrain`` key before
    comparing, so a pure time-grain change is no longer flagged as a modification.
    This test guards that behavior.
    """
    # The chart was saved with a monthly grain on its x-axis column.
    stored_axis_column: AdhocColumn = {
        "label": "order_date",
        "sqlExpression": "order_date",
        "columnType": "BASE_AXIS",
        "timeGrain": "P1M",
    }
    # The guest picked a daily grain via the dashboard Time Grain native filter;
    # `normalizeTimeColumn` rewrote the otherwise-identical column accordingly.
    requested_axis_column: AdhocColumn = {
        **stored_axis_column,
        "timeGrain": "P1D",
    }

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.params_dict = {
        "metrics": ["count"],
    }
    query_context.slice_.query_context = json.dumps(
        {
            "queries": [
                {
                    "columns": [stored_axis_column],
                    "metrics": ["count"],
                }
            ],
        }
    )
    # Native-filter data requests don't carry the mutated columns at the top level;
    # the grain change only shows up inside the query's columns.
    query_context.form_data = {
        "slice_id": 42,
        "metrics": ["count"],
    }
    query_context.queries = [
        QueryObject(
            columns=[requested_axis_column],
            metrics=["count"],
        ),
    ]

    assert not query_context_modified(query_context)


def test_query_context_modified_orderby_visible_column_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Test that guest user can sort by a visible column (whitelist approach).
    """
    query_context: MagicMock = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": ["name", "country"],
        "groupby": [],
        "metrics": ["count"],
    }
    query_context.form_data = {
        "slice_id": 42,
        "columns": ["name"],
        "metrics": ["count"],
        "orderby": [["name", True]],  # Sort by visible column
    }
    query_context.queries = []

    assert not query_context_modified(query_context)


def test_query_context_modified_time_grain_with_tampered_column(
    mocker: MockerFixture,
) -> None:
    """
    Test that relaxing the time grain comparison does not open a tamper hole.

    Only the ``timeGrain`` key is guest-overridable. A request that changes the
    grain *and* also swaps a non-overridable attribute (here ``sqlExpression``,
    which selects which column is queried) must still be flagged as tampering --
    otherwise a guest could query an arbitrary column under cover of a Time Grain
    filter.
    """
    stored_axis_column: AdhocColumn = {
        "label": "order_date",
        "sqlExpression": "order_date",
        "columnType": "BASE_AXIS",
        "timeGrain": "P1M",
    }
    # Guest changes the grain (allowed) but also rewrites the SQL expression to a
    # different column (not allowed) -- this must still read as a modification.
    tampered_axis_column: AdhocColumn = {
        **stored_axis_column,
        "sqlExpression": "secret_column",
        "timeGrain": "P1D",
    }

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.params_dict = {
        "metrics": ["count"],
    }
    query_context.slice_.query_context = json.dumps(
        {
            "queries": [
                {
                    "columns": [stored_axis_column],
                    "metrics": ["count"],
                }
            ],
        }
    )
    query_context.form_data = {
        "slice_id": 42,
        "metrics": ["count"],
    }
    query_context.queries = [
        QueryObject(
            columns=[tampered_axis_column],
            metrics=["count"],
        ),
    ]

    assert query_context_modified(query_context)


def test_query_context_modified_orderby_hidden_column_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that guest user cannot sort by a hidden column (data exfiltration prevention).
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": ["name"],
        "groupby": [],
        "metrics": ["count"],
    }
    query_context.form_data = {
        "slice_id": 42,
        "columns": ["name"],
        "metrics": ["count"],
        "orderby": [["credit_card_number", True]],  # Hidden column - blocked!
    }
    query_context.queries = []

    assert query_context_modified(query_context)


def test_query_context_modified_time_grain_in_orderby(
    mocker: MockerFixture,
) -> None:
    """
    Test `query_context_modified` when the time grain travels inside `orderby`.

    Each ``orderby`` entry is an ``(column, bool)`` tuple, so a temporal x-axis
    adhoc column carrying the guest-overridable ``timeGrain`` is nested one level
    deep rather than sitting at the top level. The overridable key must still be
    stripped before comparing, otherwise sorting by the temporal axis would make
    a pure time-grain change read as tampering.
    """
    stored_axis_column: AdhocColumn = {
        "label": "order_date",
        "sqlExpression": "order_date",
        "columnType": "BASE_AXIS",
        "timeGrain": "P1M",
    }
    requested_axis_column: AdhocColumn = {
        **stored_axis_column,
        "timeGrain": "P1D",
    }

    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.params_dict = {
        "metrics": ["count"],
    }
    query_context.slice_.query_context = json.dumps(
        {
            "queries": [
                {
                    "orderby": [[stored_axis_column, True]],
                    "metrics": ["count"],
                }
            ],
        }
    )
    query_context.form_data = {
        "slice_id": 42,
        "metrics": ["count"],
    }
    query_context.queries = [
        QueryObject(
            orderby=[(requested_axis_column, True)],
            metrics=["count"],
        ),
    ]

    assert not query_context_modified(query_context)


def test_query_context_modified_orderby_direction_change_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Test that changing sort direction (ASC/DESC) is allowed for visible columns.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": ["name"],
        "groupby": [],
        "metrics": ["count"],
        "orderby": [["name", True]],  # Original: ASC
    }
    query_context.form_data = {
        "slice_id": 42,
        "columns": ["name"],
        "metrics": ["count"],
        "orderby": [["name", False]],  # Changed to DESC - should be allowed
    }
    query_context.queries = []

    assert not query_context_modified(query_context)


def test_query_context_modified_orderby_raw_table_all_columns_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Test that a raw-records Table chart can be sorted by its `all_columns`.

    The Table plugin's raw "Query mode" stores its selected columns under
    `all_columns` rather than `columns`, so guests must be able to sort by them.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "query_mode": "raw",
        "all_columns": ["name", "country"],
        "orderby": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "orderby": [["country", True]],  # Sort by a raw-mode column
    }
    query_context.queries = []

    assert not query_context_modified(query_context)


def test_query_context_modified_orderby_column_config_hidden_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that hidden Table columns cannot be used for guest sorting.

    Table renders only columns whose column_config entry is not visible=false,
    so a manually supplied sort by a hidden-but-selected column must be blocked.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "query_mode": "raw",
        "all_columns": ["name", "secret_column"],
        "column_config": {
            "secret_column": {
                "visible": False,
            },
        },
    }
    query_context.form_data = {
        "slice_id": 42,
        "orderby": [["secret_column", True]],
    }
    query_context.queries = [
        QueryObject(
            orderby=[("secret_column", True)],
        ),
    ]

    assert query_context_modified(query_context)


def test_query_context_modified_orderby_adhoc_metric_without_label_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Test that guests may sort by a visible adhoc SIMPLE metric without a label.
    """
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "sales", "type": "BIGINT"},
        "aggregate": "SUM",
    }
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": ["name"],
        "metrics": [metric],
        "orderby": [],
    }
    query_context.form_data = {
        "slice_id": 42,
        "columns": ["name"],
        "metrics": [metric],
        "orderby": [["SUM(sales)", True]],
    }
    query_context.queries = [
        QueryObject(
            columns=["name"],
            metrics=[metric],
            orderby=[("SUM(sales)", True)],
        ),
    ]

    assert not query_context_modified(query_context)


def test_query_context_modified_orderby_simple_metric_reused_metric_label_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that dict-shaped orderby terms cannot pass by reusing a metric label.
    """
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "secret_sales"},
        "aggregate": "SUM",
        "label": "count",
    }
    query_context = _table_sort_query_context(
        mocker,
        orderby=[(metric, True)],
        stored_metrics=["count"],
    )

    assert query_context_modified(query_context)


def test_query_context_modified_orderby_simple_metric_reused_column_label_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that dict-shaped orderby terms cannot pass by reusing a column label.
    """
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "secret_sales"},
        "aggregate": "SUM",
        "label": "name",
    }
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": ["name"],
        "metrics": ["count"],
    }
    query_context.form_data = {
        "slice_id": 42,
        "columns": ["name"],
        "metrics": ["count"],
        "orderby": [[metric, True]],
    }
    query_context.queries = [
        QueryObject(
            columns=["name"],
            metrics=["count"],
            orderby=[(metric, True)],
        ),
    ]

    assert query_context_modified(query_context)


def test_query_context_modified_orderby_simple_metric_bad_aggregate_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that malformed SIMPLE metric orderby cannot pass through label spoofing.
    """
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "secret_sales"},
        "label": "count",
    }
    query_context = _table_sort_query_context(
        mocker,
        orderby=[(metric, True)],
        stored_metrics=["count"],
    )

    assert query_context_modified(query_context)


def test_query_context_modified_orderby_adhoc_column_label_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Test that guests may sort by a visible adhoc column result key.
    """
    column: AdhocColumn = {
        "label": "Full Name",
        "sqlExpression": "CONCAT(first_name, last_name)",
    }
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": [column],
        "metrics": ["count"],
    }
    query_context.form_data = {
        "slice_id": 42,
        "columns": [column],
        "metrics": ["count"],
        "orderby": [["Full Name", True]],
    }
    query_context.queries = [
        QueryObject(
            columns=[column],
            metrics=["count"],
            orderby=[("Full Name", True)],
        ),
    ]

    assert not query_context_modified(query_context)


def test_query_context_modified_orderby_hidden_stored_orderby_replay_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Test that replaying an exact owner-defined orderby is not tampering.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "all_columns": ["name", "secret_column"],
        "column_config": {
            "secret_column": {
                "visible": False,
            },
        },
        "orderby": [["secret_column", True]],
    }
    query_context.form_data = {
        "slice_id": 42,
        "orderby": [["secret_column", True]],
    }
    query_context.queries = [
        QueryObject(
            orderby=[("secret_column", True)],
        ),
    ]

    assert not query_context_modified(query_context)


def test_query_context_modified_orderby_hidden_stored_orderby_direction_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that guests cannot change direction on a hidden owner-defined sort.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "all_columns": ["name", "secret_column"],
        "column_config": {
            "secret_column": {
                "visible": False,
            },
        },
        "orderby": [["secret_column", True]],
    }
    query_context.form_data = {
        "slice_id": 42,
        "orderby": [["secret_column", False]],
    }
    query_context.queries = [
        QueryObject(
            orderby=[("secret_column", False)],
        ),
    ]

    assert query_context_modified(query_context)


_SAVED_SORT_METRIC: AdhocMetric = {
    "expressionType": "SQL",
    "sqlExpression": "MIN(n)",
    "label": "MIN(n)",
}


def _saved_sort_metric_query_context(
    mocker: MockerFixture,
    orderby: list[Any],
    *,
    sort_metric_key: str = "timeseries_limit_metric",
    order_desc: Optional[bool] = False,
    viz_type: str = "handlebars",
) -> Any:
    """
    Build a guest query context for a chart with no saved query_context whose
    Sort-by metric is not one of its displayed metrics.
    """
    count_metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": "COUNT(*)",
        "label": "cnt",
    }
    params: dict[str, Any] = {
        "viz_type": viz_type,
        "query_mode": "aggregate",
        "groupby": ["status"],
        "metrics": [count_metric],
        sort_metric_key: _SAVED_SORT_METRIC,
    }
    if order_desc is not None:
        params["order_desc"] = order_desc
    query_context = mocker.MagicMock()
    query_context.slice_.id = 1
    query_context.slice_.viz_type = viz_type
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = params
    query_context.form_data = {
        "slice_id": 1,
        "groupby": ["status"],
        "metrics": [count_metric],
    }
    query_context.queries = [
        QueryObject(columns=["status"], metrics=[count_metric], orderby=orderby),
    ]
    return query_context


@pytest.mark.parametrize(
    "sort_metric_key", ["timeseries_limit_metric", "series_limit_metric"]
)
def test_query_context_modified_orderby_saved_sort_metric_allowed(
    mocker: MockerFixture,
    sort_metric_key: str,
) -> None:
    """
    Test that a chart's own Sort-by metric with its saved direction is allowed.
    """
    query_context = _saved_sort_metric_query_context(
        mocker,
        [(_SAVED_SORT_METRIC, True)],
        sort_metric_key=sort_metric_key,
    )

    assert not query_context_modified(query_context)


_UNSET_DIRECTION_VIZ_TYPES = [
    "handlebars",
    "pie",
    "pivot_table_v2",
    "echarts_timeseries_bar",
    "table",
    "ag-grid-table",
    "partition",
    "para",
]


@pytest.mark.parametrize("viz_type", _UNSET_DIRECTION_VIZ_TYPES)
def test_query_context_modified_orderby_saved_sort_metric_unset_direction_allowed(
    mocker: MockerFixture,
    viz_type: str,
) -> None:
    """
    Test that descending is allowed for every chart when order_desc is not saved.

    The frontend fills an unset order_desc with its control default (descending)
    before building the query, so that is the direction a saved chart sends.
    """
    query_context = _saved_sort_metric_query_context(
        mocker,
        [(_SAVED_SORT_METRIC, False)],
        order_desc=None,
        viz_type=viz_type,
    )

    assert not query_context_modified(query_context)


@pytest.mark.parametrize("viz_type", _UNSET_DIRECTION_VIZ_TYPES)
def test_query_context_modified_orderby_saved_sort_metric_unset_direction_blocked(
    mocker: MockerFixture,
    viz_type: str,
) -> None:
    """
    Test that ascending is blocked for every chart when order_desc is not saved.
    """
    query_context = _saved_sort_metric_query_context(
        mocker,
        [(_SAVED_SORT_METRIC, True)],
        order_desc=None,
        viz_type=viz_type,
    )

    assert query_context_modified(query_context)


def test_query_context_modified_orderby_table_unset_direction_descending_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Test that a table saved without order_desc may sort its Sort-by descending.
    """
    query_context = _saved_sort_metric_query_context(
        mocker,
        [(_SAVED_SORT_METRIC, False)],
        order_desc=None,
        viz_type="table",
    )
    assert "order_desc" not in query_context.slice_.params_dict

    assert not query_context_modified(query_context)


@pytest.mark.parametrize("viz_type", ["handlebars", "table"])
@pytest.mark.parametrize(
    "ascending,modified",
    [
        (True, False),
        (False, True),
    ],
)
def test_query_context_modified_orderby_saved_sort_metric_null_direction_ascending(
    mocker: MockerFixture,
    viz_type: str,
    ascending: bool,
    modified: bool,
) -> None:
    """
    Test that a saved null order_desc sorts ascending, unlike an unsaved one.

    The frontend only fills a missing order_desc, so a saved null reaches the
    query builder as is and negates to ascending.
    """
    query_context = _saved_sort_metric_query_context(
        mocker,
        [(_SAVED_SORT_METRIC, ascending)],
        order_desc=None,
        viz_type=viz_type,
    )
    query_context.slice_.params_dict["order_desc"] = None

    assert query_context_modified(query_context) is modified


@pytest.mark.parametrize("order_desc", [0, ""])
@pytest.mark.parametrize(
    "ascending,modified",
    [
        (True, False),
        (False, True),
    ],
)
def test_query_context_modified_orderby_saved_sort_metric_falsy_direction_ascending(
    mocker: MockerFixture,
    order_desc: Any,
    ascending: bool,
    modified: bool,
) -> None:
    """
    Test that a saved falsy, non-boolean order_desc sorts ascending.

    The query builders negate order_desc by truthiness, so a saved ``0`` or
    ``""`` sorts ascending just as ``false`` does.
    """
    query_context = _saved_sort_metric_query_context(
        mocker,
        [(_SAVED_SORT_METRIC, ascending)],
        order_desc=None,
    )
    query_context.slice_.params_dict["order_desc"] = order_desc

    assert query_context_modified(query_context) is modified


def test_query_context_modified_orderby_saved_sort_metric_direction_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that guests cannot flip the direction of a saved non-visible Sort-by.
    """
    query_context = _saved_sort_metric_query_context(
        mocker,
        [(_SAVED_SORT_METRIC, False)],
    )

    assert query_context_modified(query_context)


@pytest.mark.parametrize(
    "term",
    [
        {"expressionType": "SQL", "sqlExpression": "MAX(secret)", "label": "MIN(n)"},
        "MIN(n)",
    ],
)
def test_query_context_modified_orderby_saved_sort_metric_reused_label_blocked(
    mocker: MockerFixture,
    term: Any,
) -> None:
    """
    Test that only the exact saved Sort-by metric is allowed, not its label.
    """
    query_context = _saved_sort_metric_query_context(mocker, [(term, True)])

    assert query_context_modified(query_context)


def test_query_context_modified_orderby_sql_expression_reused_label_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that a new SQL expression object cannot pass by reusing a visible label.
    """
    sql_expression: AdhocColumn = {
        "label": "name",
        "sqlExpression": "random()",
    }
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": ["name"],
        "metrics": ["count"],
    }
    query_context.form_data = {
        "slice_id": 42,
        "columns": ["name"],
        "metrics": ["count"],
        "orderby": [[sql_expression, True]],
    }
    query_context.queries = [
        QueryObject(
            columns=["name"],
            metrics=["count"],
            orderby=[(sql_expression, True)],
        ),
    ]

    assert query_context_modified(query_context)


def test_query_context_modified_series_limit_metric_stored_metric_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Test that a stored metric can be reused as the series-limit selector.
    """
    query_context = _series_limit_metric_query_context(
        mocker,
        requested_metric="count",
        stored_metrics=["count"],
    )

    assert not query_context_modified(query_context)


def test_query_context_modified_timeseries_limit_metric_stored_metric_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Test that the deprecated form-data control name follows the same guard.
    """
    query_context = _series_limit_metric_query_context(
        mocker,
        requested_metric="count",
        stored_metrics=["count"],
        form_metric_key="timeseries_limit_metric",
    )

    assert not query_context_modified(query_context)


def test_query_context_modified_series_limit_metric_exact_adhoc_metric_allowed(
    mocker: MockerFixture,
) -> None:
    """
    Test that a stored adhoc metric can be reused as the series-limit selector.
    """
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "sales"},
        "aggregate": "SUM",
        "label": "SUM(sales)",
    }
    query_context = _series_limit_metric_query_context(
        mocker,
        requested_metric=metric,
        stored_metrics=[metric],
    )

    assert not query_context_modified(query_context)


def test_query_context_modified_series_limit_metric_off_chart_metric_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that a guest cannot introduce an off-chart series-limit metric.
    """
    query_context = _series_limit_metric_query_context(
        mocker,
        requested_metric="revenue",
        stored_metrics=["count"],
    )

    assert query_context_modified(query_context)


def test_query_context_modified_series_limit_metric_sql_expression_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that a guest cannot introduce a SQL expression as series-limit metric.
    """
    metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": "random()",
        "label": "count",
    }
    query_context = _series_limit_metric_query_context(
        mocker,
        requested_metric=metric,
        stored_metrics=["count"],
    )

    assert query_context_modified(query_context)


def test_query_context_modified_series_limit_metric_bad_aggregate_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that malformed series-limit metrics cannot pass through label spoofing.
    """
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "secret_sales"},
        "label": "count",
    }
    query_context = _series_limit_metric_query_context(
        mocker,
        requested_metric=metric,
        stored_metrics=["count"],
    )

    assert query_context_modified(query_context)


# Pasted from levelsToMirrors.test.ts ("birth_names levels give the mirrors the
# guest tests paste") and also used in
# tests/integration_tests/charts/data/tree_table_guest_tests.py.
TREE_TABLE_MIRRORS: dict[str, Any] = {
    "tree_columns": ["state", "gender", "name", "num"],
    "tree_metrics": [
        {
            "expressionType": "SIMPLE",
            "aggregate": "COUNT_DISTINCT",
            "column": {"column_name": "name"},
            "label": "COUNT_DISTINCT(name)",
        }
    ],
    "tree_orderby": [
        ["state", True],
        ["state", False],
        ["gender", True],
        ["gender", False],
        ["name", True],
        ["name", False],
        ["num", True],
        ["num", False],
    ],
}


def _tree_table_query_context(
    mocker: MockerFixture,
    stored_params: dict[str, Any],
    children_columns: list[str],
) -> QueryContext:
    from superset.charts.schemas import ChartDataQueryContextSchema
    from superset.common.query_context_factory import QueryContextFactory
    from superset.common.query_object_factory import QueryObjectFactory

    stored_chart = Slice(
        id=42,
        viz_type="ag-grid-table",
        params=json.dumps(stored_params),
        query_context=json.dumps(
            {
                "datasource": {"id": 1, "type": "table"},
                "queries": [
                    {
                        "columns": ["state", "gender"],
                        "metrics": [],
                        "orderby": [["state", True]],
                    }
                ],
            }
        ),
    )
    datasource = mocker.MagicMock(columns=[], currency_formats={})
    mocker.patch.object(
        QueryContextFactory, "_convert_to_model", return_value=datasource
    )
    mocker.patch.object(
        QueryObjectFactory, "_convert_to_model", return_value=datasource
    )
    mocker.patch.object(QueryContextFactory, "_get_slice", return_value=stored_chart)
    return ChartDataQueryContextSchema().load(
        {
            "datasource": {"id": 1, "type": "table"},
            "form_data": {
                "slice_id": 42,
                "viz_type": "ag-grid-table",
                "query_mode": "tree",
                **TREE_TABLE_MIRRORS,
            },
            "queries": [
                {
                    "columns": children_columns,
                    "metrics": [],
                    "orderby": [["state", True], ["name", True]],
                },
                {
                    "columns": ["state"],
                    "metrics": TREE_TABLE_MIRRORS["tree_metrics"],
                },
            ],
        }
    )


@pytest.mark.parametrize(
    "stored_params, children_columns, modified",
    [
        (TREE_TABLE_MIRRORS, ["name", "state", "num"], False),
        ({}, ["name", "state", "num"], True),
        (TREE_TABLE_MIRRORS, ["name", "state", "num", "num_boys"], True),
    ],
    ids=["mirrors", "no-mirrors", "extra-column"],
)
def test_query_context_modified_tree_table_mirrors(
    app_context: None,
    mocker: MockerFixture,
    stored_params: dict[str, Any],
    children_columns: list[str],
    modified: bool,
) -> None:
    """
    A Tree table's children and counts queries pass the guest payload check
    only through the chart's stored mirrors, and only for Levels columns.
    """
    query_context = _tree_table_query_context(
        mocker,
        {"viz_type": "ag-grid-table", "query_mode": "tree", **stored_params},
        children_columns,
    )
    assert query_context.slice_ is not None
    assert query_context_modified(query_context) is modified


def test_guest_payload_check_reads_stored_tree_mode_once(
    app_context: None, mocker: MockerFixture
) -> None:
    context = _tree_table_query_context(
        mocker,
        {"viz_type": "ag-grid-table", "query_mode": "tree", **TREE_TABLE_MIRRORS},
        ["name", "state", "num"],
    )
    read_tree_mode = mocker.spy(security_manager_module, "_is_tree_mode_chart")

    assert not query_context_modified(context)
    read_tree_mode.assert_called_once_with(context.slice_)


@pytest.mark.parametrize("query_mode", ["aggregate", "raw"])
def test_table_v2_retained_tree_mirrors_are_not_authorization(
    app_context: None, mocker: MockerFixture, query_mode: str
) -> None:
    """a non-Tree stored chart cannot grant access through Tree mirrors."""
    stored = {
        "viz_type": "ag-grid-table",
        "query_mode": query_mode,
        **TREE_TABLE_MIRRORS,
    }
    query_context = _tree_table_query_context(mocker, stored, ["name", "state", "num"])
    assert query_context.slice_ is not None
    query_context.slice_.viz_type = "ag-grid-table"
    assert query_context_modified(query_context)


@pytest.mark.parametrize("stored_viz_type", ["table", "ag-grid-table"])
@pytest.mark.parametrize("stored_query_mode", ["aggregate", "raw", "tree"])
def test_tree_mirrors_require_stored_table_v2_tree_identity(
    app_context: None,
    mocker: MockerFixture,
    stored_viz_type: str,
    stored_query_mode: str,
) -> None:
    """request-only Tree claims never widen a non-Tree stored chart."""
    params = {
        "viz_type": stored_viz_type,
        "query_mode": stored_query_mode,
        **TREE_TABLE_MIRRORS,
    }
    context = _tree_table_query_context(mocker, params, ["name", "state", "num"])
    assert context.slice_ is not None
    context.slice_.viz_type = stored_viz_type
    assert query_context_modified(context) is not (
        stored_viz_type == "ag-grid-table" and stored_query_mode == "tree"
    )


def test_tree_mirrors_do_not_allow_arbitrary_ordering(
    app_context: None, mocker: MockerFixture
) -> None:
    """a Tree guest cannot introduce an owner-unsaved sort expression."""
    context = _tree_table_query_context(
        mocker,
        {"viz_type": "ag-grid-table", "query_mode": "tree", **TREE_TABLE_MIRRORS},
        ["name", "state", "num"],
    )
    context.queries[0].orderby = [("random()", True)]
    assert query_context_modified(context)


def test_get_catalog_perm() -> None:
    """
    Test the `get_catalog_perm` method.
    """
    sm = SupersetSecurityManager(appbuilder)

    assert sm.get_catalog_perm("my_db", None) is None
    assert sm.get_catalog_perm("my_db", "my_catalog") == "[my_db].[my_catalog]"


def test_get_schema_perm() -> None:
    """
    Test the `get_schema_perm` method.
    """
    sm = SupersetSecurityManager(appbuilder)

    assert sm.get_schema_perm("my_db", None, "my_schema") == "[my_db].[my_schema]"
    assert (
        sm.get_schema_perm("my_db", "my_catalog", "my_schema")
        == "[my_db].[my_catalog].[my_schema]"
    )
    assert sm.get_schema_perm("my_db", None, None) is None
    assert sm.get_schema_perm("my_db", "my_catalog", None) is None


def test_raise_for_access_catalog(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test catalog-level permissions.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(
        sm,
        "get_catalog_perm",
        return_value="[PostgreSQL].[db1]",
    )
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = mocker.MagicMock()
    database.db_engine_spec.case_insensitive_catalogs = False
    database.get_default_catalog.return_value = "db1"
    database.get_default_schema_for_query.return_value = "public"
    query = mocker.MagicMock()
    query.catalog = "db1"
    query.database = database
    query.sql = "SELECT * FROM ab_user"

    can_access = mocker.patch.object(sm, "can_access", return_value=True)
    sm.raise_for_access(query=query)
    can_access.assert_called_with("catalog_access", "[PostgreSQL].[db1]")

    mocker.patch.object(sm, "can_access", return_value=False)
    with pytest.raises(SupersetSecurityException) as excinfo:
        sm.raise_for_access(query=query)
    assert (
        str(excinfo.value)
        == 'You need access to the following tables: "db1.public.ab_user", '
        "'all_database_access' or 'all_datasource_access' permission"
    )

    query.sql = "SELECT * FROM db2.public.ab_user"
    with pytest.raises(SupersetSecurityException) as excinfo:
        sm.raise_for_access(query=query)
    assert (
        str(excinfo.value)
        == 'You need access to the following tables: "db2.public.ab_user", '
        "'all_database_access' or 'all_datasource_access' permission"
    )


MSSQL_CONN_NAME = "my_mssql_conn"


def _mssql_database(
    mocker: MockerFixture,
    sqlalchemy_uri: str,
    extra: dict[str, Any] | None = None,
) -> Database:
    """
    Build a *real* ``Database`` instance -- not a mock -- so URL parsing and
    ``db_engine_spec`` resolution (including the real MSSQL dialect used to
    parse T-SQL) go through the genuine code path this fix relies on, per
    review feedback that a mock with a hardcoded ``url_object.database``
    doesn't actually exercise ``make_url``.

    ``database_name`` (``MSSQL_CONN_NAME``) is deliberately *not* any of the
    database names used in test SQL (``abcm``, ``another_db``, ...) -- the
    normalization this fix implements must not depend on it at all (see the
    rename-hazard finding: ``database_name`` is a user-renameable Superset
    label with no guaranteed relationship to the actual connected database).
    """
    database = Database(
        sqlalchemy_uri=sqlalchemy_uri,
        database_name=MSSQL_CONN_NAME,
        extra=json.dumps(extra) if extra else None,
    )
    # Schema resolution (which schema an unqualified table falls back to) is
    # orthogonal to what these tests verify, and MSSQL's default -- probing a
    # live connection -- has nothing to connect to here. Every test query
    # below fully qualifies its schema, so this is never actually consulted
    # for its return value; it's stubbed purely to avoid the live-connection
    # attempt.
    mocker.patch.object(database, "get_default_schema_for_query", return_value=None)
    return database


def test_raise_for_access_mssql_path_database_self_reference_allowed(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Regression test for GH #31406: a catalog-qualified query against MSSQL,
    connected via its own recommended connection-string form (database in
    the URL path), is authorized by a plain ``[conn].[schema]`` permission
    when the qualifier merely restates the connection's own database -- not
    denied because ``get_schema_perm`` was asked to check a spurious
    ``[conn].[db].[schema]`` permission that was never granted.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(mocker, "mssql+pymssql://user:pw@host:1433/abcm")
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql="SELECT * FROM abcm.dbo.temp",
    )

    # The user only has the historical 2-part schema permission -- no
    # catalog_access, no 3-part schema_access, no database_access.
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == f"[{MSSQL_CONN_NAME}].[dbo]",
    )

    sm.raise_for_access(query=query)  # must not raise


def test_raise_for_access_mssql_self_reference_still_requires_own_schema_perm(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Security regression guard: normalizing a self-referential catalog only
    removes the catalog component -- it must not widen the schema check.
    A query against the connection's own database but a *different* schema
    than the one granted must still be denied.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(mocker, "mssql+pymssql://user:pw@host:1433/abcm")
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql="SELECT * FROM abcm.other_schema.temp",
    )

    # Only the "dbo" schema is granted -- "other_schema" must stay denied
    # even though "abcm" is correctly recognized as the connection's own
    # database.
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == f"[{MSSQL_CONN_NAME}].[dbo]",
    )

    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query)


def test_raise_for_access_mssql_self_reference_case_mismatch_still_denied(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Security regression guard for the deliberate exact-match decision: a
    differently-cased restatement of the connection's own, statically
    configured database (``ABCM`` vs. the configured ``abcm``) must remain
    denied. The comparison is intentionally not case-folded -- see the
    comment in raise_for_access for why a false negative here is preferred
    over a false positive.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(mocker, "mssql+pymssql://user:pw@host:1433/abcm")
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql="SELECT * FROM ABCM.dbo.temp",
    )
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == f"[{MSSQL_CONN_NAME}].[dbo]",
    )

    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query)


def test_raise_for_access_mssql_bracketed_tsql_dialect_authorized(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    The bracketed T-SQL form must parse under the real MSSQL/TSQL sqlglot
    dialect (the generic dialect raises ParseError on bracketed identifiers)
    and be authorized the same as the unbracketed form.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(mocker, "mssql+pymssql://user:pw@host:1433/abcm")
    assert database.db_engine_spec.engine == "mssql"
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql="SELECT * FROM [abcm].[dbo].[temp]",
    )
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == f"[{MSSQL_CONN_NAME}].[dbo]",
    )

    sm.raise_for_access(query=query)  # must not raise


def test_raise_for_access_mssql_connect_args_database_self_reference_allowed(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    A database configured via ``connect_args`` (the "Extra" field in the UI)
    rather than the URL path is resolved and normalized the same way.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(
        mocker,
        "mssql+pyodbc://user:pw@host",
        extra={"engine_params": {"connect_args": {"database": "abcm"}}},
    )
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql="SELECT * FROM abcm.dbo.temp",
    )
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == f"[{MSSQL_CONN_NAME}].[dbo]",
    )

    sm.raise_for_access(query=query)  # must not raise


def test_raise_for_access_mssql_odbc_connect_database_self_reference_allowed(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    The documented, non-default pyodbc driver bundles the database inside a
    single opaque ``odbc_connect`` query parameter. This must be parsed out
    and normalized the same way as a path- or connect_args-configured one.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(
        mocker,
        "mssql+pyodbc:///?odbc_connect="
        "Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3B"
        "Server%3Dtcp%3Amyhost%2C1433%3B"
        "Database%3Dabcm%3B"
        "Uid%3DSuperSet%3BPwd%3Dpw%3BEncrypt%3Dyes",
    )
    assert database.url_object.database == ""  # not None -- must be handled
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql="SELECT * FROM abcm.dbo.temp",
    )
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == f"[{MSSQL_CONN_NAME}].[dbo]",
    )

    sm.raise_for_access(query=query)  # must not raise


def test_raise_for_access_mssql_odbc_connect_wins_over_conflicting_connect_args(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Security regression guard for the odbc_connect/connect_args precedence
    fix: the connection is configured with odbc_connect's Database=abcm
    *and* a conflicting connect_args["database"]="another_db". Per the
    verified runtime precedence (odbc_connect wins -- see
    MssqlEngineSpec.get_catalog_from_engine_params), the connection
    actually points to abcm, not another_db.

    A query referencing abcm.dbo.temp is a genuine self-reference and must
    still be authorized via the plain schema-level grant. A query
    referencing another_db.dbo.secret must NOT be treated as a
    self-reference just because connect_args claims "another_db" -- it's a
    genuinely different catalog from what the connection actually uses, and
    must still be denied without a catalog-level grant for it.

    Before the precedence fix, get_catalog_from_engine_params checked
    connect_args first and would have (incorrectly) reported "another_db"
    as the connection's own catalog -- which would have flipped this test's
    outcome: abcm.dbo.temp wrongly denied, another_db.dbo.secret wrongly
    granted.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(
        mocker,
        "mssql+pyodbc:///?odbc_connect="
        "Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3B"
        "Server%3Dtcp%3Amyhost%2C1433%3B"
        "Database%3Dabcm%3B"
        "Uid%3DSuperSet%3BPwd%3Dpw",
        extra={"engine_params": {"connect_args": {"database": "another_db"}}},
    )
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql=(
            "SELECT * FROM abcm.dbo.temp a JOIN another_db.dbo.secret b ON a.id = b.id"
        ),
    )
    # Only the plain schema-level grant exists -- no catalog-qualified grant
    # for another_db, matching an admin who never intended to grant
    # cross-database access to it at all.
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == f"[{MSSQL_CONN_NAME}].[dbo]",
    )

    with pytest.raises(SupersetSecurityException) as excinfo:
        sm.raise_for_access(query=query)
    assert "another_db.dbo.secret" in str(excinfo.value)
    assert "abcm.dbo.temp" not in str(excinfo.value)


def test_raise_for_access_mssql_malformed_connect_args_denies_cleanly(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Robustness regression guard: an explicit JSON `null` for
    "connect_args" (a malformed but not-impossible admin "Extra" config)
    must not crash raise_for_access with an AttributeError/TypeError -- it
    should behave exactly as if connect_args were simply absent, i.e. fall
    back to a clean permission denial.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(
        mocker,
        "mssql+pyodbc://user:pw@host",
        extra={"engine_params": {"connect_args": None}},
    )
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql="SELECT * FROM abcm.dbo.temp",
    )
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == f"[{MSSQL_CONN_NAME}].[dbo]",
    )

    # No statically-known database exists here (connect_args resolves to
    # {}, no odbc_connect, no URL path) -- clean denial, not a crash.
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query)


def test_raise_for_access_mssql_reporter_uri_still_denied(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    The literal GH #31406 reporter URI (a bare host/DSN, no path, no
    connect_args, no odbc_connect) has no statically-determinable database
    anywhere in it -- the actual database is only known to SQL Server itself,
    via the login's server-side default, at connect time. This PR
    deliberately does not add a live query to resolve it, so this specific
    connection shape remains denied even with the correct schema permission
    granted. This documents the known, disclosed limitation -- it is not a
    bug in the surrounding test coverage.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(mocker, "mssql+pyodbc://SuperSet:pw@abcm")
    assert database.url_object.host == "abcm"
    assert database.url_object.database is None
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql="SELECT * FROM abcm.dbo.temp",
    )
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == f"[{MSSQL_CONN_NAME}].[dbo]",
    )

    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query)


def test_raise_for_access_mssql_self_reference_matches_registered_dataset(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Regression test for the dataset-lookup half of GH #31406: under SQL Lab's
    strict ``force_dataset_match=True`` scoping, a catalog-qualified query
    against a statically-resolvable MSSQL connection must find a registered
    dataset stored with ``catalog=None`` (the only form dataset creation ever
    produces for such engines) -- not miss it because
    ``query_datasources_by_name`` was filtered by the redundant,
    self-referential catalog parsed from the SQL text.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)

    database = _mssql_database(mocker, "mssql+pymssql://user:pw@host:1433/abcm")
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql="SELECT * FROM abcm.dbo.temp",
    )

    # No schema/catalog/database-level grant at all -- access must come
    # entirely from the registered dataset's `datasource_access` permission.
    mocker.patch.object(
        sm, "can_access", side_effect=lambda perm, vm: perm == "datasource_access"
    )

    # Registered MSSQL dataset, stored with catalog=None -- the only shape
    # dataset creation ever produces for an engine without catalog support.
    registered_dataset = mocker.Mock(
        perm=f"[{MSSQL_CONN_NAME}].[temp](id:1)", is_virtual=False
    )

    def fake_query_datasources_by_name(
        _database: object,
        table_name: str,
        catalog: str | None = None,
        schema: str | None = None,
    ) -> list[object]:
        # SqlaTable.query_datasources_by_name's real implementation only adds
        # a `catalog` filter when `catalog` is truthy (`if catalog:
        # filters["catalog"] = catalog`); a falsy `catalog` applies no
        # catalog filter at all, rather than matching a stored `catalog=None`
        # specifically. This fake narrows that to require `catalog is None`
        # outright, which is stricter than the real behavior but still
        # correctly proves the property this test cares about: the dataset
        # is only found once the caller has normalized the redundant,
        # self-referential catalog away.
        if table_name == "temp" and schema == "dbo" and catalog is None:
            return [registered_dataset]
        return []

    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.side_effect = fake_query_datasources_by_name

    sm.raise_for_access(query=query, force_dataset_match=True)  # must not raise


def test_raise_for_access_mssql_unqualified_still_allowed(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    The unqualified form of the same query (``dbo.temp``, relying on the
    connection's default database) must keep working exactly as before.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(mocker, "mssql+pymssql://user:pw@host:1433/abcm")
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql="SELECT * FROM dbo.temp",
    )
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == f"[{MSSQL_CONN_NAME}].[dbo]",
    )

    sm.raise_for_access(query=query)  # must not raise


def test_raise_for_access_mssql_different_database_still_denied(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Security regression guard: a query qualified with a *different* database
    name than the one the connection actually points to must still be denied.
    The fix must not broaden schema access into cross-database access just
    because the engine doesn't support catalogs.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(mocker, "mssql+pymssql://user:pw@host:1433/abcm")
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql="SELECT * FROM another_db.dbo.temp",
    )
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == f"[{MSSQL_CONN_NAME}].[dbo]",
    )

    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query)


def test_raise_for_access_mssql_cross_catalog_join_partially_denied(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    A join across the connection's own database and a different one must
    still be denied for the unauthorized side, even though the self-
    referential side is now correctly authorized.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(mocker, "mssql+pymssql://user:pw@host:1433/abcm")
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql=(
            "SELECT * FROM abcm.dbo.temp a JOIN another_db.dbo.secret b ON a.id = b.id"
        ),
    )
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == f"[{MSSQL_CONN_NAME}].[dbo]",
    )

    with pytest.raises(SupersetSecurityException) as excinfo:
        sm.raise_for_access(query=query)
    assert "another_db.dbo.secret" in str(excinfo.value)
    assert "abcm.dbo.temp" not in str(excinfo.value)


def test_raise_for_access_catalog_supporting_engine_still_requires_catalog(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Control test: for a DB engine spec that *does* support catalogs (e.g.
    Postgres), the fix must not kick in. A legacy 2-part `[db].[schema]`
    permission must NOT satisfy a catalog-qualified query -- the 3-part
    `[db].[catalog].[schema]` permission is still required, preserving
    SIP-95 semantics for engines where catalogs are real, distinct,
    independently-authorizable resources.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = mocker.MagicMock()
    database.db_engine_spec.case_insensitive_catalogs = False
    database.database_name = "examples"
    database.db_engine_spec.supports_catalog = True
    database.get_default_catalog.return_value = "examples"
    database.get_default_schema_for_query.return_value = None
    database.url_object.database = "examples"
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql="SELECT * FROM examples.public.covid_vaccines",
    )

    # Only the legacy 2-part permission is granted -- should NOT be enough.
    mocker.patch.object(
        sm, "can_access", side_effect=lambda perm, vm: vm == "[examples].[public]"
    )
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query)

    # The correct 3-part catalog-qualified permission works, as before.
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == "[examples].[examples].[public]",
    )
    sm.raise_for_access(query=query)  # must not raise


def test_raise_for_access_catalog_self_reference_does_not_weaken_sqllab_strict_mode(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    The catalog self-reference normalization must not interact with SQL
    Lab's stricter ``force_dataset_match`` mode (#40409): schema_access
    alone -- self-referential catalog or not -- must remain insufficient to
    execute a raw SQL Lab query without a matching registered dataset.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(mocker, "mssql+pymssql://user:pw@host:1433/abcm")
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql="SELECT * FROM abcm.dbo.temp",
    )
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == f"[{MSSQL_CONN_NAME}].[dbo]",
    )

    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query, force_dataset_match=True)


def test_raise_for_access_editorship_denied_in_strict_mode(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Editorship of a registered dataset for the referenced table
    must not authorize a raw query on the strict ``force_dataset_match`` path
    (SQL Lab, MetaDB, MCP execute_sql). Any dataset-creating principal can
    make themselves an editor of a dataset named after an arbitrary table, so
    accepting editorship here would let dataset creation stand in for data
    access and would outlive revocation of every real grant. The same
    editorship stays sufficient on the non-strict path (the dataset-owner
    "explore your own dataset" grant, #20382).
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=True)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    # A registered dataset exists for the referenced table and the user is its
    # editor, but holds no datasource_access (nor any catalog/schema grant).
    SqlaTable.query_datasources_by_name.return_value = [
        mocker.MagicMock(perm=f"[{MSSQL_CONN_NAME}].[dbo].[foo](id:1)")
    ]

    # Real Database so the SQL parse / engine-spec path is genuinely
    # exercised, like the catalog-self-reference test above.
    database = _mssql_database(mocker, "mssql+pymssql://user:pw@host:1433/abcm")
    query = mocker.MagicMock(
        database=database,
        schema=None,
        catalog=None,
        sql="SELECT * FROM dbo.foo",
    )

    # Strict mode (SQL Lab / MetaDB / MCP): editorship alone is not enough.
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query, force_dataset_match=True)

    # allow_editorship=False (dataset create/update validation): also not enough.
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query, allow_editorship=False)

    # Non-strict mode: editorship still authorizes access (#20382).
    sm.raise_for_access(query=query)


def test_raise_for_access_allow_editorship_false_keeps_schema_access(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    allow_editorship=False must not drop the schema_access fallthrough: a
    user with schema_access can still DEFINE a dataset over the table (unlike
    force_dataset_match=True, which requires a registered dataset match).
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(mocker, "mssql+pymssql://user:pw@host:1433/abcm")
    query = mocker.MagicMock(
        database=database, schema=None, catalog=None, sql="SELECT * FROM dbo.foo"
    )
    # Only schema_access holds (the dbo schema on this connection).
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: vm == f"[{MSSQL_CONN_NAME}].[dbo]",
    )

    # allow_editorship=False still passes on schema_access ...
    sm.raise_for_access(query=query, allow_editorship=False)
    # ... whereas the strict flag would deny it (no registered dataset).
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(query=query, force_dataset_match=True)


def test_raise_for_access_allow_editorship_false_keeps_catalog_access(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    allow_editorship=False must not drop the catalog_access fallthrough either:
    a user with catalog_access on the referenced catalog is not over-blocked
    when defining a dataset over a table in it.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = []

    database = _mssql_database(mocker, "mssql+pymssql://user:pw@host:1433/abcm")
    mocker.patch.object(database.db_engine_spec, "supports_catalog", True)
    query = mocker.MagicMock(
        database=database, schema="dbo", catalog="other", sql="SELECT * FROM dbo.foo"
    )
    # Only catalog_access holds (the "other" catalog on this connection).
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: (
            perm == "catalog_access" and vm == f"[{MSSQL_CONN_NAME}].[other]"
        ),
    )

    sm.raise_for_access(query=query, allow_editorship=False)


def test_raise_for_access_allow_editorship_false_keeps_datasource_access(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    End-to-end ALLOW guard: a holder of real ``datasource_access`` on a
    registered dataset for the referenced table passes even with
    ``allow_editorship=False`` -- the define/repoint paths never over-block a
    principal with genuine data access (only editorship-as-access is removed).
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    SqlaTable = mocker.patch("superset.connectors.sqla.models.SqlaTable")  # noqa: N806
    SqlaTable.query_datasources_by_name.return_value = [
        mocker.MagicMock(
            perm=f"[{MSSQL_CONN_NAME}].[dbo].[foo](id:1)", sql=None, catalog=None
        )
    ]

    database = _mssql_database(mocker, "mssql+pymssql://user:pw@host:1433/abcm")
    query = mocker.MagicMock(
        database=database, schema=None, catalog=None, sql="SELECT * FROM dbo.foo"
    )
    # Only datasource_access on the registered dataset holds.
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, vm: (
            perm == "datasource_access"
            and vm == f"[{MSSQL_CONN_NAME}].[dbo].[foo](id:1)"
        ),
    )

    sm.raise_for_access(query=query, allow_editorship=False)


def test_raise_for_access_datasource_branch_honors_allow_editorship(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    The ``datasource=`` branch honors ``allow_editorship`` like the per-table
    branch: an editor holding no schema, datasource or semantic-layer grant is
    refused when the caller opts out of the editorship accept, and keeps the
    #20382 accept by default.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_schema", return_value=False)
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "_semantic_layer_grant_allows", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=True)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    datasource = mocker.MagicMock(perm="[db].[orders](id:1)")

    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(datasource=datasource, allow_editorship=False)

    sm.raise_for_access(datasource=datasource)


def test_get_datasources_accessible_by_user_schema_access(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that `get_datasources_accessible_by_user` works with schema permissions.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)

    database = mocker.MagicMock()
    database.db_engine_spec.case_insensitive_catalogs = False
    database.database_name = "db1"
    database.get_default_catalog.return_value = "catalog2"

    # False for catalog_access, True for schema_access
    can_access = mocker.patch.object(sm, "can_access", side_effect=[False, True])

    datasource_names = [
        DatasourceName("table1", "schema1", "catalog2"),
        DatasourceName("table2", "schema1", "catalog2"),
    ]

    assert sm.get_datasources_accessible_by_user(
        database,
        datasource_names,
        catalog=None,
        schema="schema1",
    ) == [
        DatasourceName("table1", "schema1", "catalog2"),
        DatasourceName("table2", "schema1", "catalog2"),
    ]

    # Even though we passed `catalog=None,` the schema check uses the default catalog
    # when building the schema permission, since the DB supports catalog.
    can_access.assert_has_calls(
        [
            mocker.call("catalog_access", "[db1].[catalog2]"),
            mocker.call("schema_access", "[db1].[catalog2].[schema1]"),
        ]
    )


def test_get_catalogs_accessible_by_user_schema_access(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that `get_catalogs_accessible_by_user` works with schema permissions.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(
        sm,
        "user_view_menu_names",
        side_effect=[
            set(),  # catalog_access
            {"[db1].[catalog2].[schema1]"},  # schema_access
            set(),  # datasource_access
        ],
    )

    database = mocker.MagicMock()
    database.database_name = "db1"
    database.get_default_catalog.return_value = "catalog2"

    catalogs = {"catalog1", "catalog2"}

    assert sm.get_catalogs_accessible_by_user(database, catalogs) == {"catalog2"}


def test_get_schemas_accessible_by_user_cached_list(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that `get_schemas_accessible_by_user` handles candidate names that a cache
    serializer deserialized as a list instead of a set. Before normalization this
    raised `TypeError: unsupported operand type(s) for &: 'list' and 'set'` for users
    with only schema-level access.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(
        sm,
        "user_view_menu_names",
        side_effect=[
            {"[db1].[schema2]"},  # schema_access
            set(),  # datasource_access
        ],
    )

    database = mocker.MagicMock()
    database.database_name = "db1"
    database.get_default_catalog.return_value = None
    database.get_default_schema.return_value = None

    schemas = ["schema1", "schema2"]

    assert sm.get_schemas_accessible_by_user(database, None, schemas) == {"schema2"}


def test_get_schemas_accessible_by_user_hierarchical_cached_list(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that the hierarchical early return normalizes a list-typed candidate
    collection to a set, so callers always receive a `set` regardless of the cache
    serializer.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=True)

    database = mocker.MagicMock()
    database.database_name = "db1"
    database.get_default_catalog.return_value = None
    database.get_default_schema.return_value = None

    schemas = ["schema1", "schema2"]

    result = sm.get_schemas_accessible_by_user(database, None, schemas)
    assert result == {"schema1", "schema2"}
    assert isinstance(result, set)


def test_get_catalogs_accessible_by_user_cached_list(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that `get_catalogs_accessible_by_user` handles candidate names that a cache
    serializer deserialized as a list instead of a set.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(
        sm,
        "user_view_menu_names",
        side_effect=[
            set(),  # catalog_access
            {"[db1].[catalog2].[schema1]"},  # schema_access
            set(),  # datasource_access
        ],
    )

    database = mocker.MagicMock()
    database.database_name = "db1"
    database.get_default_catalog.return_value = "catalog2"

    catalogs = ["catalog1", "catalog2"]

    assert sm.get_catalogs_accessible_by_user(database, catalogs) == {"catalog2"}


def test_get_catalogs_accessible_by_user_hierarchical_cached_list(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that the hierarchical early return for catalogs normalizes a list-typed
    candidate collection to a set.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=True)

    database = mocker.MagicMock()
    database.database_name = "db1"
    database.get_default_catalog.return_value = "catalog2"

    catalogs = ["catalog1", "catalog2"]

    result = sm.get_catalogs_accessible_by_user(database, catalogs)
    assert result == {"catalog1", "catalog2"}
    assert isinstance(result, set)


@pytest.mark.parametrize(
    "database_name, catalog, schema_perm, expected",
    [
        pytest.param(
            "example.mycompany.local",
            None,
            "[example.mycompany.local].[main]",
            {"main"},
            id="database",
        ),
        pytest.param(
            "prod",
            None,
            "[prod].[sales.main]",
            {"sales.main"},
            id="schema",
        ),
        pytest.param(
            "prod.eu",
            "my.sales",
            "[prod.eu].[my.sales].[sales.main]",
            {"sales.main"},
            id="database, catalog and schema",
        ),
        pytest.param(
            "warehouse [prod].eu",
            None,
            "[warehouse [prod].eu].[main]",
            {"main"},
            id="dot after a bracket",
        ),
        pytest.param(
            "prod",
            None,
            "[prod.eu].[main]",
            set(),
            id="access to another database",
        ),
    ],
)
def test_get_schemas_accessible_by_user_names_with_dots(
    mocker: MockerFixture,
    app_context: None,
    database_name: str,
    catalog: str | None,
    schema_perm: str,
    expected: set[str],
) -> None:
    """
    Test that `get_schemas_accessible_by_user` finds the schema when the names in the
    permission contain dots. DuckDB, for example, lists its schemas as `sales.main`.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "can_access_catalog", return_value=False)
    mocker.patch.object(
        sm,
        "user_view_menu_names",
        side_effect=[
            {schema_perm},  # schema_access
            set(),  # datasource_access
        ],
    )

    database = mocker.MagicMock()
    database.database_name = database_name
    database.get_default_catalog.return_value = catalog

    schemas = {"main", "sales.main", "other"}

    assert sm.get_schemas_accessible_by_user(database, catalog, schemas) == expected


@pytest.mark.parametrize(
    "database_name, catalog_perms, schema_perms, expected",
    [
        pytest.param(
            "prod.eu",
            {"[prod.eu].[sales]"},
            set(),
            {"sales"},
            id="catalog access, database",
        ),
        pytest.param(
            "prod",
            {"[prod].[my.sales]"},
            set(),
            {"my.sales"},
            id="catalog access, catalog",
        ),
        pytest.param(
            "prod.eu",
            set(),
            {"[prod.eu].[my.sales].[main]"},
            {"my.sales"},
            id="schema access, database and catalog",
        ),
        pytest.param(
            "prod.eu",
            set(),
            {"[prod.eu].[main]"},
            {"default"},
            id="schema access, default catalog",
        ),
        pytest.param(
            "prod",
            {"[prod.eu].[sales]"},
            {"[prod.eu].[sales].[main]"},
            set(),
            id="access to another database",
        ),
    ],
)
def test_get_catalogs_accessible_by_user_names_with_dots(
    mocker: MockerFixture,
    app_context: None,
    database_name: str,
    catalog_perms: set[str],
    schema_perms: set[str],
    expected: set[str],
) -> None:
    """
    Test that `get_catalogs_accessible_by_user` finds the catalog when the names in
    the permissions contain dots.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(
        sm,
        "user_view_menu_names",
        side_effect=[
            catalog_perms,  # catalog_access
            schema_perms,  # schema_access
            set(),  # datasource_access
        ],
    )

    database = mocker.MagicMock()
    database.database_name = database_name
    database.get_default_catalog.return_value = "default"

    catalogs = {"default", "sales", "my.sales"}

    assert sm.get_catalogs_accessible_by_user(database, catalogs) == expected


def test_get_rls_filters_uses_table_id_directly(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that get_rls_filters() uses table.id directly instead of table.data["id"].

    Accessing table.data triggers the full data property chain including select_star,
    which requires a live database engine connection. When the DB is unreachable, this
    causes the entire dashboard GET endpoint to fail with a 500 error.

    This test ensures we use the direct .id attribute and never access .data,
    preventing regressions that would break dashboard loading when DBs are unavailable.
    """
    sm = SupersetSecurityManager(appbuilder)

    # Create a mock table where .data raises an exception if accessed
    table = mocker.MagicMock()
    table.id = 42
    type(table).data = mocker.PropertyMock(
        side_effect=Exception(
            "table.data should not be accessed - use table.id directly"
        )
    )

    # Mock user context
    mock_user = mocker.MagicMock()
    mock_user.id = 1
    mock_user.roles = [mocker.MagicMock(id=1)]
    mocker.patch("superset.security.manager.g", user=mock_user)
    mocker.patch("superset.subjects.utils.get_user_subject_ids", return_value=[1])

    # Call get_rls_filters - if it accesses table.data, the PropertyMock will raise
    # If it uses table.id directly (correct behavior), it will complete successfully
    result = sm.get_rls_filters(table)
    assert isinstance(result, list)


def test_get_guest_rls_filters_uses_dataset_id_directly(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Matching guest rules to a dataset reads ``dataset.id``, never ``dataset.data``.

    ``data`` serializes every column and metric, so building it once per rule
    made guest queries on wide datasets slow.
    """
    sm = SupersetSecurityManager(appbuilder)

    dataset = mocker.MagicMock()
    dataset.id = 42
    type(dataset).data = mocker.PropertyMock(
        side_effect=AssertionError("dataset.data should not be accessed")
    )
    scoped = {"dataset": 42, "clause": "a = 1"}
    other = {"dataset": 7, "clause": "b = 1"}
    unscoped = {"clause": "c = 1"}
    guest_user = mocker.MagicMock(rls=[scoped, other, unscoped])
    mocker.patch.object(sm, "get_current_guest_user_if_guest", return_value=guest_user)

    assert sm.get_guest_rls_filters(dataset) == [scoped, unscoped]


def test_get_rls_filters_returns_cached_result(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that get_rls_filters() returns cached results on subsequent calls
    for the same user and table, avoiding redundant DB queries.
    """
    sm = SupersetSecurityManager(appbuilder)

    mock_user = mocker.MagicMock()
    mock_user.id = 1
    mock_user.username = "admin"
    mock_user.roles = [mocker.MagicMock(id=1)]
    mock_g = SimpleNamespace(user=mock_user)
    mocker.patch("superset.security.manager.g", new=mock_g)
    mocker.patch("superset.security.manager.get_username", return_value="admin")
    mocker.patch("superset.subjects.utils.get_user_subject_ids", return_value=[1])

    table = mocker.MagicMock()
    table.id = 42

    # First call populates the cache
    result1 = sm.get_rls_filters(table)

    # Verify cache was populated keyed by (username, table_id)
    assert ("admin", 42) in mock_g._rls_filter_cache

    # Replace session query with something that would fail if called
    mocker.patch.object(
        sm.session,
        "query",
        side_effect=AssertionError("DB should not be queried on cache hit"),
    )

    # Second call should return cached result without querying DB
    result2 = sm.get_rls_filters(table)
    assert result1 == result2


def test_prefetch_rls_filters_populates_cache(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that prefetch_rls_filters() populates the cache for all provided
    table_ids, including empty results for tables with no matching filters.
    """
    sm = SupersetSecurityManager(appbuilder)

    mock_user = mocker.MagicMock()
    mock_user.id = 1
    mock_user.username = "admin"
    mock_user.roles = [mocker.MagicMock(id=10)]
    mock_g = SimpleNamespace(user=mock_user)
    mocker.patch("superset.security.manager.g", new=mock_g)
    mocker.patch("superset.security.manager.get_username", return_value="admin")
    mocker.patch("superset.subjects.utils.get_user_subject_ids", return_value=[10])

    # Mock the batch query to return filters for table 1 but not table 2
    mock_query = mocker.MagicMock()
    mock_query.join.return_value = mock_query
    mock_query.filter.return_value = mock_query
    mock_query.order_by.return_value = mock_query
    mock_query.all.return_value = [
        (1, 100, "group_a", "id > 0"),  # table_id=1
        (1, 101, None, "active = 1"),  # table_id=1
    ]
    mocker.patch.object(sm.session, "query", return_value=mock_query)

    sm.prefetch_rls_filters([1, 2])

    # Table 1 should have 2 filters with named attribute access
    cached = mock_g._rls_filter_cache[("admin", 1)]
    assert len(cached) == 2
    assert cached[0].id == 100
    assert cached[0].group_key == "group_a"
    assert cached[0].clause == "id > 0"
    assert cached[1].id == 101
    assert cached[1].group_key is None
    assert cached[1].clause == "active = 1"
    # Table 2 should have empty list
    assert mock_g._rls_filter_cache[("admin", 2)] == []


def test_prefetch_rls_filters_skips_cached_ids(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that prefetch_rls_filters() skips table_ids already in cache
    and returns early when all ids are cached.
    """
    sm = SupersetSecurityManager(appbuilder)

    mock_user = mocker.MagicMock()
    mock_user.id = 1
    mock_user.username = "admin"
    mock_user.roles = [mocker.MagicMock(id=10)]
    mock_g = SimpleNamespace(
        user=mock_user,
        _rls_filter_cache={("admin", 1): [(100, "group_a", "id > 0")]},
    )
    mocker.patch("superset.security.manager.g", new=mock_g)
    mocker.patch("superset.security.manager.get_username", return_value="admin")
    mocker.patch.object(sm, "get_user_roles", return_value=mock_user.roles)

    # If it queries the DB, this will fail
    mocker.patch.object(
        sm.session,
        "query",
        side_effect=AssertionError("DB should not be queried for cached ids"),
    )

    # All ids already cached -> should return immediately
    sm.prefetch_rls_filters([1])


def test_prefetch_rls_filters_no_user(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that prefetch_rls_filters() returns early when no user is present.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch("superset.security.manager.g", new=SimpleNamespace())

    # Should not attempt any DB queries
    mocker.patch.object(
        sm.session,
        "query",
        side_effect=AssertionError("DB should not be queried without a user"),
    )
    sm.prefetch_rls_filters([1, 2])


def test_get_rls_filters_cache_works_for_guest_user(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that get_rls_filters() caches results for guest users
    using the same (username, table_id) cache key as regular users.
    """
    sm = SupersetSecurityManager(appbuilder)

    mock_guest = mocker.MagicMock()
    mock_guest.id = 1
    mock_guest.username = "guest_user"
    mock_guest.roles = [mocker.MagicMock(id=99)]

    mock_g = SimpleNamespace(user=mock_guest)
    mocker.patch("superset.security.manager.g", new=mock_g)
    mocker.patch("superset.security.manager.get_username", return_value="guest_user")
    mocker.patch.object(sm, "get_user_roles", return_value=mock_guest.roles)

    table = mocker.MagicMock()
    table.id = 42

    # First call runs the query
    result1 = sm.get_rls_filters(table)

    # Verify cache was populated with (username, table_id) key
    assert ("guest_user", 42) in mock_g._rls_filter_cache

    # Replace session query to detect if it's called again
    mocker.patch.object(
        sm.session,
        "query",
        side_effect=AssertionError("DB should not be queried on cache hit"),
    )

    # Second call should use cache
    result2 = sm.get_rls_filters(table)
    assert result1 == result2


def test_prefetch_rls_filters_works_for_guest_user(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that prefetch_rls_filters() works for guest users using the
    same (username, table_id) cache key as regular users.
    """
    sm = SupersetSecurityManager(appbuilder)

    mock_guest = mocker.MagicMock()
    mock_guest.id = 1
    mock_guest.username = "guest_user"
    mock_guest.roles = [mocker.MagicMock(id=99)]

    mock_g = SimpleNamespace(user=mock_guest)
    mocker.patch("superset.security.manager.g", new=mock_g)
    mocker.patch("superset.security.manager.get_username", return_value="guest_user")
    mocker.patch.object(sm, "get_user_roles", return_value=mock_guest.roles)

    # Mock the batch query returning no filters
    mock_query = mocker.MagicMock()
    mock_query.join.return_value = mock_query
    mock_query.filter.return_value = mock_query
    mock_query.all.return_value = []
    mocker.patch.object(sm.session, "query", return_value=mock_query)

    sm.prefetch_rls_filters([10, 20])

    # Cache should be populated with (username, table_id) keys and empty lists
    assert mock_g._rls_filter_cache[("guest_user", 10)] == []
    assert mock_g._rls_filter_cache[("guest_user", 20)] == []


def test_validate_child_in_parent_multilayer_valid(
    app_context: None, mocker: MockerFixture
) -> None:
    """Test validation succeeds for valid multi-layer child"""
    sm = SupersetSecurityManager(appbuilder)

    parent_slice = mocker.MagicMock(spec=Slice)
    parent_slice.params = json.dumps(
        {"viz_type": "deck_multi", "deck_slices": [1, 2, 3]}
    )

    # Child 2 is in parent's deck_slices
    assert sm._validate_child_in_parent_multilayer(
        child_slice_id=2, parent_slice=parent_slice
    )


def test_validate_child_in_parent_multilayer_invalid_child(
    app_context: None, mocker: MockerFixture
) -> None:
    """Test validation fails for child not in parent config"""
    sm = SupersetSecurityManager(appbuilder)

    parent_slice = mocker.MagicMock(spec=Slice)
    parent_slice.params = json.dumps(
        {"viz_type": "deck_multi", "deck_slices": [1, 2, 3]}
    )

    # Child 5 is NOT in parent's deck_slices
    assert not sm._validate_child_in_parent_multilayer(
        child_slice_id=5, parent_slice=parent_slice
    )


def test_validate_child_in_parent_multilayer_wrong_viz_type(
    app_context: None, mocker: MockerFixture
) -> None:
    """Test validation fails for non-multilayer charts"""
    sm = SupersetSecurityManager(appbuilder)

    parent_slice = mocker.MagicMock(spec=Slice)
    parent_slice.params = json.dumps(
        {
            "viz_type": "line",  # Not deck_multi
            "deck_slices": [1, 2, 3],
        }
    )

    assert not sm._validate_child_in_parent_multilayer(
        child_slice_id=2, parent_slice=parent_slice
    )


def test_validate_child_in_parent_multilayer_empty_deck_slices(
    app_context: None, mocker: MockerFixture
) -> None:
    """Test validation fails when deck_slices is empty"""
    sm = SupersetSecurityManager(appbuilder)

    parent_slice = mocker.MagicMock(spec=Slice)
    parent_slice.params = json.dumps({"viz_type": "deck_multi", "deck_slices": []})

    assert not sm._validate_child_in_parent_multilayer(
        child_slice_id=1, parent_slice=parent_slice
    )


def test_validate_child_in_parent_multilayer_no_deck_slices(
    app_context: None, mocker: MockerFixture
) -> None:
    """Test validation fails when deck_slices is missing"""
    sm = SupersetSecurityManager(appbuilder)

    parent_slice = mocker.MagicMock(spec=Slice)
    parent_slice.params = json.dumps(
        {
            "viz_type": "deck_multi"
            # No deck_slices key
        }
    )

    assert not sm._validate_child_in_parent_multilayer(
        child_slice_id=1, parent_slice=parent_slice
    )


def test_validate_child_in_parent_multilayer_malformed_json(
    app_context: None, mocker: MockerFixture
) -> None:
    """Test validation fails gracefully with malformed JSON"""
    sm = SupersetSecurityManager(appbuilder)

    parent_slice = mocker.MagicMock(spec=Slice)
    parent_slice.params = "not valid json {{"

    assert not sm._validate_child_in_parent_multilayer(
        child_slice_id=1, parent_slice=parent_slice
    )


def test_validate_child_in_parent_multilayer_null_params(
    app_context: None, mocker: MockerFixture
) -> None:
    """Test validation fails gracefully with null params"""
    sm = SupersetSecurityManager(appbuilder)

    parent_slice = mocker.MagicMock(spec=Slice)
    parent_slice.params = None

    assert not sm._validate_child_in_parent_multilayer(
        child_slice_id=1, parent_slice=parent_slice
    )


def test_user_view_menu_names_for_guest_user(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that user_view_menu_names resolves permissions from the guest
    user's roles instead of querying by user_id (which is None for guests).
    """
    sm = SupersetSecurityManager(appbuilder)

    mock_role = mocker.MagicMock(spec=Role)
    mock_role.id = 99

    mock_guest = mocker.MagicMock()
    mock_guest.is_anonymous = False
    mock_guest.roles = [mock_role]

    mock_g = SimpleNamespace(user=mock_guest)
    mocker.patch("superset.security.manager.g", new=mock_g)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    # The regression: guest path must NEVER fall through to get_user_id().
    # Patching it as an error means an accidental fall-through fails loudly.
    mock_get_user_id = mocker.patch(
        "superset.security.manager.get_user_id",
        side_effect=AssertionError("get_user_id must not be called for guest users"),
    )

    mock_result = [SimpleNamespace(name="[PostgreSQL].[my_table](id:1)")]
    mock_query = mocker.MagicMock()
    mock_query.join.return_value = mock_query
    mock_query.filter.return_value = mock_query
    mock_query.all.return_value = mock_result
    mocker.patch.object(sm.session, "query", return_value=mock_query)

    result = sm.user_view_menu_names("datasource_access")

    assert result == {"[PostgreSQL].[my_table](id:1)"}
    mock_get_user_id.assert_not_called()
    mock_query.filter.assert_called()


def test_user_view_menu_names_for_guest_user_no_roles(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that user_view_menu_names returns empty set when guest user has
    no roles with valid IDs.
    """
    sm = SupersetSecurityManager(appbuilder)

    mock_role = mocker.MagicMock(spec=Role)
    mock_role.id = None

    mock_guest = mocker.MagicMock()
    mock_guest.is_anonymous = False
    mock_guest.roles = [mock_role]

    mock_g = SimpleNamespace(user=mock_guest)
    mocker.patch("superset.security.manager.g", new=mock_g)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mock_get_user_id = mocker.patch(
        "superset.security.manager.get_user_id",
        side_effect=AssertionError("get_user_id must not be called for guest users"),
    )

    result = sm.user_view_menu_names("datasource_access")

    assert result == set()
    mock_get_user_id.assert_not_called()


def test_request_loader_rejects_invalid_guest_token_before_bearer(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Invalid guest tokens must not fall through to Bearer JWT auth.
    """
    sm = SupersetSecurityManager(appbuilder)
    header_name = current_app.config["GUEST_TOKEN_HEADER_NAME"]
    request = SimpleNamespace(
        headers={header_name: "invalid-guest-token", "Authorization": "Bearer valid"},
        form={},
    )

    mocker.patch(
        "superset.extensions.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    mocker.patch.object(sm, "get_guest_user_from_request", return_value=None)
    verify_jwt = mocker.patch("superset.security.manager.verify_jwt_in_request")

    assert sm.request_loader(request) is None

    verify_jwt.assert_not_called()


def test_reset_password_self_service_clears_flag(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """A user resetting their own password clears the forced-change flag."""
    sm = SupersetSecurityManager(appbuilder)
    # The target user (id 5) is the same as the acting user -> self-service.
    mock_g = SimpleNamespace(user=SimpleNamespace(id=5))
    mocker.patch("superset.security.manager.g", new=mock_g)
    # Avoid touching the real DB in the FAB base implementation.
    mocker.patch(
        "flask_appbuilder.security.manager.BaseSecurityManager.reset_password",
        return_value=None,
    )
    mock_clear = mocker.patch(
        "superset.security.password_change.clear_password_must_change"
    )

    sm.reset_password(5, "new-password")

    mock_clear.assert_called_once_with(5)


def test_reset_password_admin_does_not_clear_flag(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """An admin-initiated reset must preserve the forced-change requirement.

    FAB's ``ResetPasswordView`` passes the target as the ``pk`` request-arg
    string while ``g.user`` remains the admin, so the acting user differs from
    the target and the flag must NOT be cleared.
    """
    sm = SupersetSecurityManager(appbuilder)
    # Acting user is admin (id 1); target is a different user ("5" as a string,
    # as FAB passes it from request args).
    mock_g = SimpleNamespace(user=SimpleNamespace(id=1))
    mocker.patch("superset.security.manager.g", new=mock_g)
    mocker.patch(
        "flask_appbuilder.security.manager.BaseSecurityManager.reset_password",
        return_value=None,
    )
    mock_clear = mocker.patch(
        "superset.security.password_change.clear_password_must_change"
    )

    sm.reset_password("5", "temp-password")

    mock_clear.assert_not_called()


def test_reset_password_self_service_pk_string_clears_flag(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """Self-service identity holds even if ids arrive as mixed int/str types."""
    sm = SupersetSecurityManager(appbuilder)
    mock_g = SimpleNamespace(user=SimpleNamespace(id=5))
    mocker.patch("superset.security.manager.g", new=mock_g)
    mocker.patch(
        "flask_appbuilder.security.manager.BaseSecurityManager.reset_password",
        return_value=None,
    )
    mock_clear = mocker.patch(
        "superset.security.password_change.clear_password_must_change"
    )

    sm.reset_password("5", "new-password")

    # Coerced to int when clearing, regardless of the inbound id type.
    mock_clear.assert_called_once_with(5)


# -----------------------------------------------------------------------------
# Tests for orderby with invalid formats - unit tests
# -----------------------------------------------------------------------------


def test_query_context_modified_orderby_sql_expression_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that SQL expressions in orderby are blocked.

    Security: prevents SQL injection via sorting.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": ["name"],
        "groupby": [],
        "metrics": ["count"],
    }
    query_context.form_data = {
        "slice_id": 42,
        "columns": ["name"],
        "metrics": ["count"],
        "orderby": [[{"expressionType": "SQL", "sqlExpression": "random()"}, True]],
    }
    query_context.queries = []

    assert query_context_modified(query_context)


def test_query_context_modified_orderby_invalid_format_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that invalid orderby formats are blocked (not crash).

    The invalid format {"column": "string"} should be blocked,
    not cause AttributeError.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": ["name"],
        "groupby": [],
        "metrics": ["count"],
    }
    query_context.form_data = {
        "slice_id": 42,
        "columns": ["name"],
        "metrics": ["count"],
        # Invalid format - should be blocked, not crash
        "orderby": [[{"column": "country"}, True]],
    }
    query_context.queries = []

    # Should return True (modified/blocked), not raise exception
    assert query_context_modified(query_context)


def test_query_context_modified_orderby_string_instead_of_list_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that orderby as string (instead of list) is blocked.

    Defensive barrier: if orderby is not a list, block (fail-closed).
    Without this barrier, iterating over string would yield characters,
    each would be skipped, and the check would pass (fail-open).
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": ["name"],
        "groupby": [],
        "metrics": ["count"],
    }
    query_context.form_data = {
        "slice_id": 42,
        "columns": ["name"],
        "metrics": ["count"],
        # Invalid: string instead of list
        "orderby": "malicious_string",
    }
    query_context.queries = []

    # Should return True (blocked), not pass through
    assert query_context_modified(query_context)


def test_query_context_modified_orderby_element_not_tuple_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that orderby element that is not tuple/list is blocked.

    Defensive barrier: each orderby element must be [column, bool].
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": ["name"],
        "groupby": [],
        "metrics": ["count"],
    }
    query_context.form_data = {
        "slice_id": 42,
        "columns": ["name"],
        "metrics": ["count"],
        # Invalid: element is string, not tuple
        "orderby": ["name"],
    }
    query_context.queries = []

    # Should return True (blocked)
    assert query_context_modified(query_context)


def test_query_context_modified_orderby_empty_tuple_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that empty orderby tuple is blocked.

    Defensive barrier: empty tuples are invalid.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": ["name"],
        "groupby": [],
        "metrics": ["count"],
    }
    query_context.form_data = {
        "slice_id": 42,
        "columns": ["name"],
        "metrics": ["count"],
        # Invalid: empty tuple
        "orderby": [[]],
    }
    query_context.queries = []

    # Should return True (blocked)
    assert query_context_modified(query_context)


def test_query_context_modified_orderby_missing_direction_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that orderby entries without a direction are blocked.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": ["name"],
        "groupby": [],
        "metrics": ["count"],
    }
    query_context.form_data = {
        "slice_id": 42,
        "columns": ["name"],
        "metrics": ["count"],
        "orderby": [["name"]],
    }
    query_context.queries = []

    assert query_context_modified(query_context)


def test_query_context_modified_orderby_non_bool_direction_blocked(
    mocker: MockerFixture,
) -> None:
    """
    Test that orderby direction must be a boolean for new guest sort terms.
    """
    query_context = mocker.MagicMock()
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {
        "columns": ["name"],
        "groupby": [],
        "metrics": ["count"],
    }
    query_context.form_data = {
        "slice_id": 42,
        "columns": ["name"],
        "metrics": ["count"],
        "orderby": [["name", "true"]],
    }
    query_context.queries = []

    assert query_context_modified(query_context)


def test_validate_guest_token_resources_rejects_non_embedded_int_id(
    app_context: None, mocker: MockerFixture
) -> None:
    """A raw int dashboard id must reference an embedded dashboard, else a guest
    token could be scoped to a non-embedded dashboard."""
    from superset.commands.dashboard.embedded.exceptions import (
        EmbeddedDashboardNotFoundError,
    )
    from superset.security.guest_token import GuestTokenResourceType

    sm = SupersetSecurityManager(appbuilder)
    non_embedded = MagicMock()
    non_embedded.embedded = []  # not embedded
    mocker.patch("superset.models.dashboard.Dashboard.get", return_value=non_embedded)

    with pytest.raises(EmbeddedDashboardNotFoundError):
        sm.validate_guest_token_resources(
            [{"type": GuestTokenResourceType.DASHBOARD, "id": 5}]
        )


def test_validate_guest_token_resources_accepts_embedded_int_id(
    app_context: None, mocker: MockerFixture
) -> None:
    """A raw int id for an embedded dashboard is accepted when the caller
    minting the token is entitled to it."""
    from superset.security.guest_token import GuestTokenResourceType

    sm = SupersetSecurityManager(appbuilder)
    embedded_dash = MagicMock()
    embedded_dash.embedded = [MagicMock()]  # embedded
    mocker.patch("superset.models.dashboard.Dashboard.get", return_value=embedded_dash)
    raise_for_access = mocker.patch.object(sm, "raise_for_access")
    # An admin's dashboard entitlement covers every member datasource, so the
    # per-datasource minting check is skipped (see the dedicated tests below).
    mocker.patch.object(sm, "is_admin", return_value=True)

    sm.validate_guest_token_resources(
        [{"type": GuestTokenResourceType.DASHBOARD, "id": 5}]
    )

    raise_for_access.assert_called_once_with(dashboard=embedded_dash)


def test_validate_guest_token_resources_rejects_unauthorized_dashboard(
    app_context: None, mocker: MockerFixture
) -> None:
    """
    Minting a guest token for a dashboard the calling principal is not
    themselves entitled to must be refused. Without this, a non-Admin role
    granted only the coarse `can_grant_guest_token` permission (a realistic
    "embedding backend service" grant, since SECURITY.md treats an
    operator-narrowed permission as shifting the boundary, not redefining
    the model) could mint a valid guest token scoped to *any* embedded
    dashboard in the instance, not just ones it can see.
    """
    from superset.commands.dashboard.embedded.exceptions import (
        EmbeddedDashboardAccessDeniedError,
    )
    from superset.exceptions import SupersetSecurityException
    from superset.security.guest_token import GuestTokenResourceType

    sm = SupersetSecurityManager(appbuilder)
    embedded_dash = MagicMock()
    embedded_dash.embedded = [MagicMock()]  # embedded
    mocker.patch("superset.models.dashboard.Dashboard.get", return_value=embedded_dash)
    mocker.patch.object(
        sm,
        "raise_for_access",
        side_effect=SupersetSecurityException(mocker.MagicMock()),
    )

    with pytest.raises(EmbeddedDashboardAccessDeniedError):
        sm.validate_guest_token_resources(
            [{"type": GuestTokenResourceType.DASHBOARD, "id": 5}]
        )


def _guest_token_dashboard_with_datasources(
    mocker: MockerFixture, ids: list[int]
) -> MagicMock:
    """A published, non-RBAC dashboard whose slices resolve to datasources ``ids``."""
    dashboard = MagicMock()
    dashboard.embedded = [MagicMock()]
    dashboard.viewers = []
    dashboard.published = True
    slices = []
    for ds_id in ids:
        slc = MagicMock()
        slc.datasource_type = "table"
        slc.datasource_id = ds_id
        slc.resolved_datasource = MagicMock(id=ds_id)
        slices.append(slc)
    dashboard.slices = slices
    mocker.patch("superset.models.dashboard.Dashboard.get", return_value=dashboard)
    return dashboard


def test_validate_guest_token_resources_requires_every_granted_datasource(
    app_context: None, mocker: MockerFixture
) -> None:
    """
    A dashboard-scoped guest token grants every member datasource, but
    ``raise_for_access(dashboard=...)`` passes on a non-RBAC dashboard as soon
    as the caller can read any ONE of them. Minting must therefore require
    access to each datasource the token will grant.
    """
    from superset.commands.dashboard.embedded.exceptions import (
        EmbeddedDashboardAccessDeniedError,
    )
    from superset.security.guest_token import GuestTokenResourceType

    sm = SupersetSecurityManager(appbuilder)
    _guest_token_dashboard_with_datasources(mocker, [1, 2])
    mocker.patch.object(sm, "raise_for_access", return_value=None)
    mocker.patch.object(sm, "is_admin", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=False)
    mocker.patch.object(sm, "is_viewer", return_value=False)
    # Can read datasource 1 only.
    mocker.patch.object(sm, "can_access_datasource", side_effect=lambda ds: ds.id == 1)

    with pytest.raises(EmbeddedDashboardAccessDeniedError):
        sm.validate_guest_token_resources(
            [{"type": GuestTokenResourceType.DASHBOARD, "id": 5}]
        )


def test_validate_guest_token_resources_datasets_claim_limits_the_check(
    app_context: None, mocker: MockerFixture
) -> None:
    """
    When the token carries a ``datasets`` allowlist, only those datasources
    are granted, so only those need to be accessible to the minting caller.
    """
    from superset.security.guest_token import GuestTokenResourceType

    sm = SupersetSecurityManager(appbuilder)
    _guest_token_dashboard_with_datasources(mocker, [1, 2])
    mocker.patch.object(sm, "raise_for_access", return_value=None)
    mocker.patch.object(sm, "is_admin", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=False)
    mocker.patch.object(sm, "is_viewer", return_value=False)
    mocker.patch.object(sm, "can_access_datasource", side_effect=lambda ds: ds.id == 1)

    # Restricted to datasource 1, which the caller can read: allowed.
    sm.validate_guest_token_resources(
        [{"type": GuestTokenResourceType.DASHBOARD, "id": 5}], datasets=[1]
    )


def test_validate_guest_token_resources_rbac_viewer_skips_datasource_check(
    app_context: None, mocker: MockerFixture
) -> None:
    """
    A listed viewer of a published dashboard under ``VIEWER_PROMISCUOUS_MODE``
    is entitled to every member chart through the dashboard itself, so no
    per-datasource check applies.
    """
    from superset.security.guest_token import GuestTokenResourceType

    sm = SupersetSecurityManager(appbuilder)
    dashboard = _guest_token_dashboard_with_datasources(mocker, [1, 2])
    dashboard.viewers = [MagicMock()]
    mocker.patch.object(sm, "raise_for_access", return_value=None)
    mocker.patch.object(sm, "is_admin", return_value=False)
    mocker.patch.object(sm, "has_promiscuous_dashboard_access", return_value=True)
    can_access = mocker.patch.object(sm, "can_access_datasource", return_value=False)

    sm.validate_guest_token_resources(
        [{"type": GuestTokenResourceType.DASHBOARD, "id": 5}]
    )
    can_access.assert_not_called()


def test_validate_guest_token_resources_non_promiscuous_viewer_checks_datasources(
    app_context: None, mocker: MockerFixture
) -> None:
    """
    Without ``VIEWER_PROMISCUOUS_MODE``, a listed viewer of a published
    dashboard has no implicit data grant on member datasources and must not
    bypass datasource checks by minting a guest token.
    """
    from superset.commands.dashboard.embedded.exceptions import (
        EmbeddedDashboardAccessDeniedError,
    )
    from superset.security.guest_token import GuestTokenResourceType

    sm = SupersetSecurityManager(appbuilder)
    dashboard = _guest_token_dashboard_with_datasources(mocker, [1, 2])
    dashboard.viewers = [MagicMock()]
    mocker.patch.object(sm, "raise_for_access", return_value=None)
    mocker.patch.object(sm, "is_admin", return_value=False)
    mocker.patch.object(sm, "is_viewer", return_value=True)
    mocker.patch.object(sm, "has_promiscuous_dashboard_access", return_value=False)
    mocker.patch.object(sm, "can_access_datasource", return_value=False)

    with pytest.raises(EmbeddedDashboardAccessDeniedError):
        sm.validate_guest_token_resources(
            [{"type": GuestTokenResourceType.DASHBOARD, "id": 5}]
        )


def test_validate_guest_token_resources_editor_checks_datasources(
    app_context: None, mocker: MockerFixture
) -> None:
    """
    Non-admin dashboard editors do not receive implicit datasource access on
    member charts and must hold datasource access to mint a guest token for
    those datasets.
    """
    from superset.commands.dashboard.embedded.exceptions import (
        EmbeddedDashboardAccessDeniedError,
    )
    from superset.security.guest_token import GuestTokenResourceType

    sm = SupersetSecurityManager(appbuilder)
    _guest_token_dashboard_with_datasources(mocker, [1, 2])
    mocker.patch.object(sm, "raise_for_access", return_value=None)
    mocker.patch.object(sm, "is_admin", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=True)
    mocker.patch.object(sm, "has_promiscuous_dashboard_access", return_value=False)
    mocker.patch.object(sm, "can_access_datasource", side_effect=lambda ds: ds.id == 1)

    with pytest.raises(EmbeddedDashboardAccessDeniedError):
        sm.validate_guest_token_resources(
            [{"type": GuestTokenResourceType.DASHBOARD, "id": 5}]
        )


def test_validate_guest_token_resources_checks_access_via_embedded_dao_fallback(
    app_context: None, mocker: MockerFixture
) -> None:
    """
    The same access check applies on the EmbeddedDashboardDAO lookup path
    (a resource id that isn't a plain dashboard id -- e.g. the embedded
    config's own uuid), not just the `Dashboard.get` path.
    """
    from superset.exceptions import SupersetSecurityException
    from superset.security.guest_token import GuestTokenResourceType

    sm = SupersetSecurityManager(appbuilder)
    mocker.patch("superset.models.dashboard.Dashboard.get", return_value=None)
    target_dashboard = MagicMock()
    embedded = MagicMock()
    embedded.dashboard = target_dashboard
    mocker.patch(
        "superset.daos.dashboard.EmbeddedDashboardDAO.find_by_id",
        return_value=embedded,
    )
    raise_for_access = mocker.patch.object(
        sm,
        "raise_for_access",
        side_effect=SupersetSecurityException(mocker.MagicMock()),
    )

    from superset.commands.dashboard.embedded.exceptions import (
        EmbeddedDashboardAccessDeniedError,
    )

    with pytest.raises(EmbeddedDashboardAccessDeniedError):
        sm.validate_guest_token_resources(
            [{"type": GuestTokenResourceType.DASHBOARD, "id": "some-uuid"}]
        )

    raise_for_access.assert_called_once_with(dashboard=target_dashboard)


def test_is_editor_query_owner(mocker: MockerFixture, app_context: None) -> None:
    """
    Test that a Query owner is considered an editor via Subject resolution.
    """
    from superset.models.sql_lab import Query

    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_admin", return_value=False)
    mocker.patch(
        "superset.security.manager.get_user_id",
        return_value=100,
    )
    mocker.patch(
        "superset.subjects.utils.get_user_subject_ids",
        return_value={1000},
    )
    mocker.patch(
        "superset.security.manager.get_extra_editor_subject_ids",
        return_value=set(),
    )

    subject_user_100 = mocker.MagicMock(id=1000)
    subject_user_200 = mocker.MagicMock(id=2000)

    def mock_get_user_subject(uid: int):
        if uid == 100:
            return subject_user_100
        if uid == 200:
            return subject_user_200
        return None

    mocker.patch(
        "superset.subjects.utils.get_user_subject",
        side_effect=mock_get_user_subject,
    )

    query = Query(user_id=100)
    assert sm.is_editor(query) is True

    other_query = Query(user_id=200)
    assert sm.is_editor(other_query) is False


def test_is_editor_saved_query_owner(mocker: MockerFixture, app_context: None) -> None:
    """
    Test that a SavedQuery owner is considered an editor via Subject resolution.
    """
    from superset.models.sql_lab import SavedQuery

    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_admin", return_value=False)
    mocker.patch(
        "superset.security.manager.get_user_id",
        return_value=100,
    )
    mocker.patch(
        "superset.subjects.utils.get_user_subject_ids",
        return_value={1000},
    )
    mocker.patch(
        "superset.security.manager.get_extra_editor_subject_ids",
        return_value=set(),
    )

    subject_user_100 = mocker.MagicMock(id=1000)
    subject_user_200 = mocker.MagicMock(id=2000)

    def mock_get_user_subject(uid: int):
        if uid == 100:
            return subject_user_100
        if uid == 200:
            return subject_user_200
        return None

    mocker.patch(
        "superset.subjects.utils.get_user_subject",
        side_effect=mock_get_user_subject,
    )

    saved_query = SavedQuery(user_id=100)
    assert sm.is_editor(saved_query) is True

    other_saved_query = SavedQuery(user_id=200)
    assert sm.is_editor(other_saved_query) is False


def test_is_editor_other_model_with_user_id_not_editor(
    mocker: MockerFixture, app_context: None
) -> None:
    """
    Test that a model with user_id that is NOT Query or SavedQuery
    does NOT receive the fallback and is not considered an editor.
    """
    from superset.models.sql_lab import TabState

    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_admin", return_value=False)
    mocker.patch(
        "superset.security.manager.get_user_id",
        return_value=100,
    )
    mocker.patch(
        "superset.subjects.utils.get_user_subject_ids",
        return_value={1000},
    )
    mocker.patch(
        "superset.security.manager.get_extra_editor_subject_ids",
        return_value=set(),
    )

    subject_user_100 = mocker.MagicMock(id=1000)
    mocker.patch(
        "superset.subjects.utils.get_user_subject",
        return_value=subject_user_100,
    )

    tab_state = TabState(user_id=100)
    assert sm.is_editor(tab_state) is False


def _pvm(permission: str, view_menu: str) -> SimpleNamespace:
    """A minimal PermissionView stand-in for the role classifiers."""
    return SimpleNamespace(
        permission=SimpleNamespace(name=permission),
        view_menu=SimpleNamespace(name=view_menu),
    )


def _classifier() -> SupersetSecurityManager:
    """An uninitialized manager: the classifiers read only class-level sets."""
    return SupersetSecurityManager.__new__(SupersetSecurityManager)


def test_semantic_layer_classified_like_database() -> None:
    """A semantic layer is a credentialed connection: Database parity.

    Writes are admin-only; reads are not admin-only (they reach Gamma with
    the configuration masked). Membership is asserted alongside behaviour
    so a set refactor cannot silently drop the classification.
    """
    sm = _classifier()
    assert "SemanticLayer" in sm.READ_ONLY_MODEL_VIEWS
    assert sm._is_admin_only(_pvm("can_write", "SemanticLayer"))
    assert not sm._is_admin_only(_pvm("can_read", "SemanticLayer"))
    assert not sm._is_alpha_only(_pvm("can_read", "SemanticLayer"))
    # Same rule that governs Database:
    assert sm._is_admin_only(_pvm("can_write", "Database"))


def test_semantic_view_classified_like_dataset() -> None:
    """A semantic view carries no credentials: Dataset parity.

    Writes are Alpha-tier (alpha-only, not admin-only); reads reach Gamma.
    """
    sm = _classifier()
    assert "SemanticView" in sm.GAMMA_READ_ONLY_MODEL_VIEWS
    assert sm._is_alpha_only(_pvm("can_write", "SemanticView"))
    assert not sm._is_admin_only(_pvm("can_write", "SemanticView"))
    assert not sm._is_alpha_only(_pvm("can_read", "SemanticView"))
    # Same rule that governs Dataset:
    assert sm._is_alpha_only(_pvm("can_write", "Dataset"))


def test_gamma_receives_no_semantic_write_pvm() -> None:
    """Negative control for the Gamma role classifier.

    ``sync_role_definitions`` builds Gamma from ``_is_gamma_pvm``; neither
    write pvm may pass it, while both read pvms must (reads return masked
    configurations for layers).
    """
    sm = _classifier()
    assert not sm._is_gamma_pvm(_pvm("can_write", "SemanticLayer"))
    assert not sm._is_gamma_pvm(_pvm("can_write", "SemanticView"))
    assert sm._is_gamma_pvm(_pvm("can_read", "SemanticLayer"))
    assert sm._is_gamma_pvm(_pvm("can_read", "SemanticView"))


def test_gamma_receives_datasource_read_pvms() -> None:
    """Explore read operations on a datasource reach Gamma.

    Column-value suggestions, SQL expression validation and compatible
    member discovery are read operations a Gamma user needs to build a
    chart on a granted dataset, and each endpoint still checks access to
    the specific datasource. ``Datasource`` is in
    ``GAMMA_READ_ONLY_MODEL_VIEWS``, so without a ``READ_ONLY_PERMISSION``
    entry ``_is_alpha_only`` withholds these permissions from Gamma while
    Alpha receives them. Writes on ``Datasource`` stay Alpha-tier.
    """
    sm = _classifier()
    for permission in (
        "can_get_column_values",
        "can_validate_expression",
        "can_compatible",
    ):
        pvm = _pvm(permission, "Datasource")
        assert permission in sm.READ_ONLY_PERMISSION
        assert not sm._is_admin_only(pvm)
        assert not sm._is_alpha_only(pvm)
        assert sm._is_alpha_pvm(pvm)
        assert sm._is_gamma_pvm(pvm)

    write = _pvm("can_write", "Datasource")
    assert sm._is_alpha_only(write)
    assert not sm._is_gamma_pvm(write)


def test_export_as_example_is_admin_only() -> None:
    """``can_export_as_example on Dashboard`` stays off Alpha and Gamma.

    ``sync_role_definitions`` builds those roles from ``_is_alpha_pvm`` and
    ``_is_gamma_pvm``, which are denylists: a Dashboard permission that is not
    classified admin-only reaches both. The plain dashboard export is
    unaffected.
    """
    sm = _classifier()
    as_example = _pvm("can_export_as_example", "Dashboard")
    assert sm._is_admin_only(as_example)
    assert not sm._is_alpha_pvm(as_example)
    assert not sm._is_gamma_pvm(as_example)

    plain_export = _pvm("can_export", "Dashboard")
    assert not sm._is_admin_only(plain_export)
    assert sm._is_alpha_pvm(plain_export)
    assert sm._is_gamma_pvm(plain_export)


def test_cache_invalidate_is_admin_only() -> None:
    """``can_invalidate on CacheRestApi`` stays off Alpha and Gamma.

    The cachekey invalidate endpoint deletes cached query results and their
    ``CacheKey`` rows for arbitrary datasource uids, with no per-datasource
    access check. ``sync_role_definitions`` builds Alpha and Gamma from the
    ``_is_alpha_pvm`` / ``_is_gamma_pvm`` denylists, so without an
    admin-only classification the stock viewer roles receive it -- unlike
    the sibling cache operation ``can_warm_up_cache``, which is admin-only.
    """
    sm = _classifier()
    assert "CacheRestApi" in sm.ADMIN_ONLY_VIEW_MENUS
    invalidate = _pvm("can_invalidate", "CacheRestApi")
    assert sm._is_admin_only(invalidate)
    assert not sm._is_alpha_pvm(invalidate)
    assert not sm._is_gamma_pvm(invalidate)
    # Parity with the sibling cache operation:
    assert sm._is_admin_only(_pvm("can_warm_up_cache", "Chart"))


def test_skip_legacy_fab_password_view_registration_refuses_reset_views(
    app_context: None,
) -> None:
    """The patched ``add_view_no_menu`` drops both legacy reset views, whether
    FAB hands over an instance (as ``register_views`` does) or the class, and
    passes everything else through to the original."""

    class NonPasswordView:
        pass

    registered: list[Any] = []

    def add_view_no_menu(baseview: Any, *args: Any, **kwargs: Any) -> Any:
        registered.append(baseview)
        return baseview

    fake_appbuilder = SimpleNamespace(add_view_no_menu=add_view_no_menu)
    sm = SupersetSecurityManager.__new__(SupersetSecurityManager)
    sm.appbuilder = fake_appbuilder

    original = sm._skip_legacy_fab_password_view_registration()
    assert original is add_view_no_menu

    fake_appbuilder.add_view_no_menu(ResetPasswordView())
    fake_appbuilder.add_view_no_menu(ResetMyPasswordView())
    fake_appbuilder.add_view_no_menu(ResetPasswordView)
    fake_appbuilder.add_view_no_menu(ResetMyPasswordView)
    fake_appbuilder.add_view_no_menu(NonPasswordView)

    assert registered == [NonPasswordView]


def test_register_views_never_registers_legacy_password_views(
    app_context: None, mocker: MockerFixture
) -> None:
    """End to end through ``register_views``: the reset views FAB adds for
    ``AUTH_DB`` never reach the appbuilder, other views do, and the appbuilder's
    ``add_view_no_menu`` is restored once FAB's registration is done."""
    mocker.patch.dict(
        current_app.config,
        {
            "AUTH_TYPE": AUTH_DB,
            "AUTH_USER_REGISTRATION": False,
            "AUTH_RATE_LIMITED": False,
        },
    )
    mock_appbuilder = mocker.MagicMock()
    mock_appbuilder.baseviews = []
    mock_appbuilder.menu.get_list.return_value = []
    original_add_view_no_menu = mock_appbuilder.add_view_no_menu

    sm = SupersetSecurityManager.__new__(SupersetSecurityManager)
    sm.appbuilder = mock_appbuilder
    sm.register_superset_auth_view = True
    sm.register_superset_registeruser_view = False
    sm.userstatschartview = None

    class NonPasswordView:
        pass

    def fab_register_views(fab_sm: SupersetSecurityManager) -> None:
        # What FAB's ``register_views`` does for AUTH_DB, reduced to the calls
        # that matter here.
        fab_sm.appbuilder.add_view_no_menu(ResetPasswordView())
        fab_sm.appbuilder.add_view_no_menu(ResetMyPasswordView())
        fab_sm.appbuilder.add_view_no_menu(NonPasswordView)

    mocker.patch(
        "flask_appbuilder.security.sqla.manager.SecurityManager.register_views",
        autospec=True,
        side_effect=fab_register_views,
    )

    sm.register_views()

    registered = [call.args[0] for call in original_add_view_no_menu.call_args_list]
    assert NonPasswordView in registered
    assert not any(
        isinstance(view, (ResetPasswordView, ResetMyPasswordView))
        or view in (ResetPasswordView, ResetMyPasswordView)
        for view in registered
    )
    assert mock_appbuilder.add_view_no_menu is original_add_view_no_menu


def test_disable_legacy_password_reset_launchers(app_context: None) -> None:
    """The user view's two reset buttons are hidden and answer 404, while
    unrelated actions on the same view are left alone.

    FAB's ``UserDBModelView`` actions redirect to the reset views via
    ``url_for``, which would raise ``BuildError`` (a 500) since those views are
    never registered.
    """

    def launcher(item: Any) -> str:
        return "redirect"

    actions = {
        name: ActionItem(name, name, None, "fa-lock", False, True, launcher)
        for name in ("resetpasswords", "resetmypassword", "userinfoedit")
    }
    sm = SupersetSecurityManager.__new__(SupersetSecurityManager)
    sm.user_view = SimpleNamespace(actions=actions)

    sm._disable_legacy_password_reset_launchers()

    for name in ("resetpasswords", "resetmypassword"):
        assert actions[name].single is False
        assert actions[name].multiple is False
        with pytest.raises(NotFound):
            actions[name].func(None)
    assert actions["userinfoedit"].single is True
    assert actions["userinfoedit"].func(None) == "redirect"


def test_disable_legacy_password_reset_launchers_without_user_view() -> None:
    """Auth backends other than AUTH_DB have no reset launchers to hide."""
    sm = SupersetSecurityManager.__new__(SupersetSecurityManager)
    sm.user_view = None

    sm._disable_legacy_password_reset_launchers()


@pytest.mark.parametrize(
    "permission,view_menu,expected",
    [
        ("can_this_form_get", "ResetPasswordView", True),
        ("can_this_form_post", "ResetPasswordView", True),
        ("can_this_form_get", "ResetMyPasswordView", True),
        ("can_this_form_post", "ResetMyPasswordView", True),
        ("resetpasswords", "UserDBModelView", True),
        ("resetmypassword", "UserDBModelView", True),
        ("userinfoedit", "UserDBModelView", False),
        ("can_userinfo", "UserDBModelView", False),
        ("resetmypassword", "SomeOtherView", False),
        ("can_read", "Dashboard", False),
    ],
)
def test_is_legacy_password_pvm(
    permission: str, view_menu: str, expected: bool
) -> None:
    assert (
        SupersetSecurityManager._is_legacy_password_pvm(_pvm(permission, view_menu))
        is expected
    )


def test_sync_role_definitions_excludes_stale_legacy_password_pvms(
    mocker: MockerFixture, app_context: None
) -> None:
    """Upgraded installs must not have any role retain the removed views.

    The reset views' permission rows (and the user-view launcher actions that
    redirected to them) persist in the metadata database of an installation
    that ran them before, and ``_get_all_pvms`` still returns them;
    ``sync_role_definitions`` has to leave them out of every role.
    """
    sm = SupersetSecurityManager(appbuilder)
    stale_pvms = [
        _pvm("can_this_form_get", "ResetPasswordView"),
        _pvm("can_this_form_post", "ResetMyPasswordView"),
        _pvm("resetpasswords", "UserDBModelView"),
        _pvm("resetmypassword", "UserDBModelView"),
    ]
    other_pvm = _pvm("can_read", "Dashboard")

    mocker.patch.object(sm, "create_custom_permissions")
    mocker.patch.object(sm, "_get_all_pvms", return_value=[*stale_pvms, other_pvm])
    mock_set_role = mocker.patch.object(sm, "set_role")
    mocker.patch.object(sm, "create_missing_perms")
    mocker.patch.object(sm, "clean_perms")
    mocker.patch.dict(current_app.config, {"PUBLIC_ROLE_LIKE": None})

    sm.sync_role_definitions()

    assert mock_set_role.call_args_list
    for call in mock_set_role.call_args_list:
        role_name, _classifier_fn, synced_pvms = call.args
        for stale_pvm in stale_pvms:
            assert stale_pvm not in synced_pvms, role_name
        assert other_pvm in synced_pvms, role_name


def test_reset_password_self_service_commits_cleared_flag(
    mocker: MockerFixture, app_context: None
) -> None:
    """``clear_password_must_change`` no longer commits on its own, so the
    self-service branch of ``reset_password`` has to."""
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch(
        "superset.security.manager.g", new=SimpleNamespace(user=SimpleNamespace(id=5))
    )
    mocker.patch(
        "flask_appbuilder.security.manager.BaseSecurityManager.reset_password",
        return_value=None,
    )
    mock_clear = mocker.patch(
        "superset.security.password_change.clear_password_must_change"
    )
    mock_commit = mocker.patch("superset.db.session.commit")

    sm.reset_password(5, "new-password")

    mock_clear.assert_called_once_with(5)
    # One commit for the session-invalidation stamp, one for the cleared flag.
    assert mock_commit.call_count == 2


@pytest.mark.parametrize("granted", [True, False])
def test_raise_for_access_never_reads_queries_for_non_guest(
    mocker: MockerFixture,
    app_context: None,
    granted: bool,
) -> None:
    """
    Pin the invariant the chart-data semantic preflight relies on: for a
    non-guest caller, ``raise_for_access`` decides from the datasource and form
    data alone and never reads ``query_context.queries``.
    """
    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    mocker.patch.object(sm, "can_access", return_value=granted)
    mocker.patch.object(sm, "can_access_schema", return_value=False)
    mocker.patch.object(sm, "_semantic_layer_grant_allows", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=False)

    query_context: MagicMock = mocker.MagicMock()
    # A consistent saved chart, so a payload comparison would reach the queries
    # rather than stopping at a slice mismatch.
    query_context.slice_.id = 42
    query_context.slice_.query_context = None
    query_context.slice_.params_dict = {}
    query_context.form_data = {"slice_id": 42}
    type(query_context).queries = mocker.PropertyMock(
        side_effect=AssertionError("raise_for_access read query_context.queries")
    )

    if granted:
        sm.raise_for_access(query_context=query_context)
    else:
        with pytest.raises(SupersetSecurityException):
            sm.raise_for_access(query_context=query_context)


_DASHBOARD_ID: int = 7
_VIEW_ID: int = 1
_OTHER_VIEW_ID: int = 2


def _chart(mocker: MockerFixture, chart_id: int, datasource_id: int) -> MagicMock:
    """A saved chart on the given semantic view."""
    chart: MagicMock = mocker.MagicMock(
        id=chart_id, datasource_id=datasource_id, datasource_type="semantic_view"
    )
    return chart


@pytest.mark.parametrize(
    "path",
    ["native-filter", "chart", "multilayer-child", "drill-to-detail", "drill-by"],
)
def test_raise_for_access_dashboard_paths_never_read_queries_for_non_guest(
    mocker: MockerFixture,
    app_context: None,
    path: str,
) -> None:
    """
    Extend the non-guest invariant to the dashboard, viewer and drill branches.

    Each case passes every earlier check on its branch and is refused only by
    that branch's last check, which a spy proves was reached, so a read of
    ``query_context.queries`` anywhere along the branch would fail the test.
    """
    from superset.models.dashboard import Dashboard
    from superset.security import manager as manager_module

    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "can_access_schema", return_value=False)
    mocker.patch.object(sm, "_semantic_layer_grant_allows", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=False)
    mocker.patch.object(sm, "is_viewer", return_value=True)
    mocker.patch.object(sm, "has_promiscuous_dashboard_access", return_value=True)
    mocker.patch.object(sm, "can_access_dashboard", return_value=True)
    mocker.patch.object(sm, "_validate_child_in_parent_multilayer", return_value=True)
    mocker.patch("superset.is_feature_enabled", return_value=True)
    mocker.patch.dict(current_app.config, {"VIEWER_PROMISCUOUS_MODE": True})
    matches: MagicMock = mocker.patch.object(
        manager_module,
        "_datasource_matches",
        wraps=manager_module._datasource_matches,
    )

    datasource: MagicMock = mocker.MagicMock(
        id=_VIEW_ID, type="semantic_view", perm="[view](id:1)"
    )
    datasource.has_drill_by_columns.return_value = False
    own_chart: MagicMock = _chart(mocker, 42, _VIEW_ID)
    foreign_chart: MagicMock = _chart(mocker, 42, _OTHER_VIEW_ID)
    parent_chart: MagicMock = _chart(mocker, 43, _OTHER_VIEW_ID)
    native_filters: list[dict[str, Any]] = [
        {
            "id": "f",
            "targets": [
                {"datasetId": _OTHER_VIEW_ID, "datasourceType": "semantic_view"}
            ],
        }
    ]

    form_data: dict[str, Any]
    charts: dict[int, MagicMock]
    if path == "native-filter":
        form_data = {
            "dashboardId": _DASHBOARD_ID,
            "type": "NATIVE_FILTER",
            "native_filter_id": "f",
        }
        charts = {}
    elif path == "chart":
        form_data = {"dashboardId": _DASHBOARD_ID, "slice_id": 42}
        charts = {42: foreign_chart}
    elif path == "multilayer-child":
        form_data = {
            "dashboardId": _DASHBOARD_ID,
            "slice_id": 42,
            "parent_slice_id": 43,
        }
        charts = {42: foreign_chart, 43: parent_chart}
    elif path == "drill-to-detail":
        form_data = {"dashboardId": _DASHBOARD_ID}
        charts = {}
    else:
        form_data = {
            "dashboardId": _DASHBOARD_ID,
            "slice_id": 0,
            "chart_id": 42,
            "groupby": ["a"],
        }
        charts = {42: own_chart}

    dashboard: MagicMock = mocker.MagicMock(
        id=_DASHBOARD_ID,
        json_metadata=json.dumps({"native_filter_configuration": native_filters}),
        slices=list(charts.values()),
    )
    dashboard.has_member_datasource.return_value = False

    def query(model: Any) -> MagicMock:
        """Resolve ``Model.id == <value>`` lookups against the fixtures."""
        rows: dict[int, MagicMock] = (
            {_DASHBOARD_ID: dashboard} if model is Dashboard else charts
        )
        chain: MagicMock = mocker.MagicMock()
        chain.filter.side_effect = lambda clause: mocker.MagicMock(
            one_or_none=lambda: rows.get(clause.right.value)
        )
        return chain

    mocker.patch.object(
        SupersetSecurityManager,
        "session",
        new_callable=mocker.PropertyMock,
        return_value=mocker.MagicMock(query=query),
    )

    query_context: MagicMock = mocker.MagicMock()
    query_context.datasource = datasource
    query_context.form_data = form_data
    type(query_context).queries = mocker.PropertyMock(
        side_effect=AssertionError("raise_for_access read query_context.queries")
    )

    excinfo: pytest.ExceptionInfo[SupersetSecurityException]
    with pytest.raises(SupersetSecurityException) as excinfo:
        sm.raise_for_access(query_context=query_context)

    assert (
        excinfo.value.error.error_type
        == SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR
    )
    # Prove each case reached its branch's final check.
    if path == "drill-by":
        datasource.has_drill_by_columns.assert_called_once_with(["a"])
    elif path == "drill-to-detail":
        dashboard.has_member_datasource.assert_called_once_with(datasource)
    else:
        matches.assert_any_call(datasource, _OTHER_VIEW_ID, "semantic_view")


@pytest.mark.parametrize("dashboard_granted", [True, False])
@pytest.mark.parametrize("path", ["drill-to-detail", "drill-by"])
def test_raise_for_access_dashboard_final_check_never_reads_queries_for_non_guest(
    mocker: MockerFixture,
    app_context: None,
    path: str,
    dashboard_granted: bool,
) -> None:
    """
    Carry the non-guest invariant through a successful drill to the shared final
    ``can_access_dashboard`` check.

    The drill's membership or dimension check passes, so the final dashboard
    check alone decides the outcome; a spy proves it was reached, and a read of
    ``query_context.queries`` on the way there or around it fails the test.
    """
    from superset.models.dashboard import Dashboard

    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    # ``can_samples``/``Datasource`` is the permission ``/datasource/samples``
    # requires for the chartless drill-to-detail rows; grant only that so the
    # drill-to-detail branch is reached while every other grant stays denied.
    mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, view: (perm, view) == ("can_samples", "Datasource"),
    )
    mocker.patch.object(sm, "can_access_schema", return_value=False)
    mocker.patch.object(sm, "_semantic_layer_grant_allows", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=False)
    mocker.patch.object(sm, "is_viewer", return_value=True)
    mocker.patch.object(sm, "has_promiscuous_dashboard_access", return_value=True)
    final_check: MagicMock = mocker.patch.object(
        sm, "can_access_dashboard", return_value=dashboard_granted
    )
    mocker.patch("superset.is_feature_enabled", return_value=True)
    mocker.patch.dict(current_app.config, {"VIEWER_PROMISCUOUS_MODE": True})

    datasource: MagicMock = mocker.MagicMock(
        id=_VIEW_ID, type="semantic_view", perm="[view](id:1)"
    )
    datasource.has_drill_by_columns.return_value = True

    form_data: dict[str, Any]
    charts: dict[int, MagicMock]
    if path == "drill-to-detail":
        form_data = {"dashboardId": _DASHBOARD_ID}
        charts = {}
    else:
        form_data = {
            "dashboardId": _DASHBOARD_ID,
            "slice_id": 0,
            "chart_id": 42,
            "groupby": ["a"],
        }
        charts = {42: _chart(mocker, 42, _VIEW_ID)}

    dashboard: MagicMock = mocker.MagicMock(
        id=_DASHBOARD_ID, json_metadata=None, slices=list(charts.values())
    )
    dashboard.has_member_datasource.return_value = True

    def query(model: Any) -> MagicMock:
        """Resolve ``Model.id == <value>`` lookups against the fixtures."""
        rows: dict[int, MagicMock] = (
            {_DASHBOARD_ID: dashboard} if model is Dashboard else charts
        )
        chain: MagicMock = mocker.MagicMock()
        chain.filter.side_effect = lambda clause: mocker.MagicMock(
            one_or_none=lambda: rows.get(clause.right.value)
        )
        return chain

    mocker.patch.object(
        SupersetSecurityManager,
        "session",
        new_callable=mocker.PropertyMock,
        return_value=mocker.MagicMock(query=query),
    )

    query_context: MagicMock = mocker.MagicMock()
    query_context.datasource = datasource
    query_context.form_data = form_data
    type(query_context).queries = mocker.PropertyMock(
        side_effect=AssertionError("raise_for_access read query_context.queries")
    )

    if dashboard_granted:
        sm.raise_for_access(query_context=query_context)
    else:
        excinfo: pytest.ExceptionInfo[SupersetSecurityException]
        with pytest.raises(SupersetSecurityException) as excinfo:
            sm.raise_for_access(query_context=query_context)
        assert (
            excinfo.value.error.error_type
            == SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR
        )

    # The drill succeeded, so the final dashboard check made the decision.
    if path == "drill-by":
        datasource.has_drill_by_columns.assert_called_once_with(["a"])
    else:
        dashboard.has_member_datasource.assert_called_once_with(datasource)
    final_check.assert_called_once_with(dashboard)


@pytest.mark.parametrize("has_samples_permission", [True, False])
def test_has_drill_access_chartless_requires_samples_permission(
    mocker: MockerFixture,
    app_context: None,
    has_samples_permission: bool,
) -> None:
    """
    The chartless drill-to-detail branch returns the member datasource's rows
    only to a principal that also holds ``can_samples`` on ``Datasource`` -- the
    permission ``/datasource/samples`` enforces for the same data (its
    ``@has_access_api`` decorator). A dashboard member datasource alone is not
    sufficient: the chartless ``/api/v1/chart/data`` path requires the same
    ``can_samples`` permission ``/datasource/samples`` enforces.

    A principal without the permission is refused; one with it keeps working.
    """
    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    can_access: MagicMock = mocker.patch.object(
        sm,
        "can_access",
        side_effect=lambda perm, view: (
            (perm, view) == ("can_samples", "Datasource") and has_samples_permission
        ),
    )

    dashboard: MagicMock = mocker.MagicMock()
    dashboard.has_member_datasource.return_value = True
    datasource: MagicMock = mocker.MagicMock()

    # Chartless drill-to-detail: no slice_id / chart_id, only the dashboard id.
    form_data: dict[str, Any] = {"dashboardId": _DASHBOARD_ID}

    assert (
        sm.has_drill_access(form_data, dashboard, datasource) is has_samples_permission
    )
    dashboard.has_member_datasource.assert_called_once_with(datasource)
    can_access.assert_any_call("can_samples", "Datasource")


@pytest.mark.parametrize(
    ("queries", "default_result_type", "expected"),
    [
        # Dashboard display controls (dynamic group by, time column, time grain)
        # only ask for the datasource's column or time grain options, with
        # empty columns/metrics/orderby.
        ([{"result_type": "columns"}], None, True),
        ([{"result_type": "timegrains"}], None, True),
        ([{"result_type": "columns"}, {"result_type": "timegrains"}], None, True),
        ([{"result_type": "columns"}], "full", True),
        # A query typed as metadata that also selects something is a selection.
        ([{"result_type": "columns", "columns": ["name"]}], None, False),
        ([{"result_type": "columns", "metrics": ["count"]}], None, False),
        ([{"result_type": "timegrains", "orderby": [("name", True)]}], None, False),
        (
            [
                {
                    "result_type": "columns",
                    "filters": [{"col": "name", "op": "==", "val": "a"}],
                }
            ],
            None,
            False,
        ),
        ([{"result_type": "columns", "granularity": "ds"}], None, False),
        ([{"result_type": "columns", "series_columns": ["name"]}], None, False),
        (
            [{"result_type": "columns"}, {"result_type": "columns", "columns": ["a"]}],
            None,
            False,
        ),
        # A query that leaves its own result type unset is not metadata-only,
        # whatever its context asks for.
        ([{"result_type": None}], "columns", False),
        # Anything that returns rows still needs ``can_samples``.
        ([{"result_type": "drill_detail"}], None, False),
        ([{"result_type": "samples"}], None, False),
        ([{"result_type": "full"}], None, False),
        ([{"result_type": None}], "full", False),
        ([{"result_type": "columns"}, {"result_type": "drill_detail"}], None, False),
        ([], "columns", False),
    ],
)
def test_has_drill_access_chartless_metadata_request_skips_samples_permission(
    mocker: MockerFixture,
    app_context: None,
    queries: list[dict[str, Any]],
    default_result_type: str | None,
    expected: bool,
) -> None:
    """
    A guest's chartless request whose every query asks only for datasource
    metadata and selects nothing (``QueryObject.is_datasource_metadata_request``)
    does not need ``can_samples`` on ``Datasource``; any other chartless request
    on a member datasource still does, including a query typed as metadata
    that names columns, metrics, filters, ordering or a time column.
    """
    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=True)

    dashboard: MagicMock = mocker.MagicMock()
    dashboard.has_member_datasource.return_value = True
    datasource: MagicMock = mocker.MagicMock()
    query_context: SimpleNamespace = SimpleNamespace(
        result_type=default_result_type,
        queries=[
            QueryObject(
                **{
                    **query,
                    "result_type": query["result_type"]
                    and ChartDataResultType(query["result_type"]),
                }
            )
            for query in queries
        ],
    )
    form_data: dict[str, Any] = {
        "dashboardId": _DASHBOARD_ID,
        "type": "CHART_CUSTOMIZATION",
    }

    assert (
        sm.has_drill_access(
            form_data,
            dashboard,
            datasource,
            query_context=query_context,  # type: ignore[arg-type]
        )
        is expected
    )


def test_has_drill_access_chartless_without_query_context_needs_samples(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Without a query context there is nothing to show the request is
    metadata-only, so a guest's chartless request needs ``can_samples``.
    """
    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=True)

    dashboard: MagicMock = mocker.MagicMock()
    dashboard.has_member_datasource.return_value = True

    assert not sm.has_drill_access(
        {"dashboardId": _DASHBOARD_ID, "type": "CHART_CUSTOMIZATION"},
        dashboard,
        mocker.MagicMock(),
    )


def test_has_datasource_access_passes_query_context_to_drill_access(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    The dashboard leg of ``has_datasource_access`` hands the request's query
    context to ``has_drill_access``, so the display-control case is decided
    from the request's own queries; without one it passes ``None``.
    """
    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_schema", return_value=False)
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "_semantic_layer_grant_allows", return_value=False)
    mocker.patch.object(sm, "is_editor", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "can_access_dashboard", return_value=True)
    mocker.patch.object(sm, "_promiscuous_mode_applies", return_value=False)
    mocker.patch("superset.is_feature_enabled", return_value=True)
    dashboard: MagicMock = mocker.MagicMock()
    dashboard.json_metadata = None
    session: MagicMock = mocker.MagicMock()
    session.query.return_value.filter.return_value.one_or_none.return_value = dashboard
    mocker.patch.object(
        type(sm), "session", new_callable=mocker.PropertyMock, return_value=session
    )
    has_drill_access: MagicMock = mocker.patch.object(
        sm, "has_drill_access", return_value=True
    )
    datasource: MagicMock = mocker.MagicMock()
    form_data: dict[str, Any] = {
        "dashboardId": _DASHBOARD_ID,
        "type": "CHART_CUSTOMIZATION",
    }
    query_context: MagicMock = mocker.MagicMock()

    assert sm.has_datasource_access(datasource, form_data, query_context=query_context)
    has_drill_access.assert_called_once_with(
        form_data, dashboard, datasource, query_context=query_context
    )

    has_drill_access.reset_mock()
    assert sm.has_datasource_access(datasource, form_data)
    has_drill_access.assert_called_once_with(
        form_data, dashboard, datasource, query_context=None
    )


def test_raise_for_access_passes_query_context_to_has_datasource_access(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    ``raise_for_access`` hands the query context it was given to
    ``has_datasource_access``, along with the context's datasource and form
    data.
    """
    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    mocker.patch.object(sm, "get_current_guest_user_if_guest", return_value=None)
    mocker.patch.object(sm, "raise_for_unsupported_guest_rls")
    has_datasource_access: MagicMock = mocker.patch.object(
        sm, "has_datasource_access", return_value=True
    )
    query_context: MagicMock = mocker.MagicMock()
    query_context.form_data = {"dashboardId": _DASHBOARD_ID}

    sm.raise_for_access(query_context=query_context)

    has_datasource_access.assert_called_once_with(
        query_context.datasource,
        query_context.form_data,
        allow_editorship=True,
        query_context=query_context,
    )


def test_has_drill_access_chartless_metadata_request_non_guest_needs_samples(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    For a non-guest caller the chartless leg is decided from the datasource and
    form data alone: a metadata-only request still needs ``can_samples`` and the
    request's queries are never read.
    """
    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)

    dashboard: MagicMock = mocker.MagicMock()
    dashboard.has_member_datasource.return_value = True
    query_context: MagicMock = mocker.MagicMock()
    type(query_context).queries = mocker.PropertyMock(
        side_effect=AssertionError("has_drill_access read query_context.queries")
    )

    assert not sm.has_drill_access(
        {"dashboardId": _DASHBOARD_ID},
        dashboard,
        mocker.MagicMock(),
        query_context=query_context,
    )


def test_dataset_delete_uses_stored_permission_identity(
    mocker: MockerFixture, app_context: None
) -> None:
    """The delete hook must retire the PVM actually stored on the dataset."""
    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    target: MagicMock = MagicMock()
    target.perm = "[stored](id:42)"
    mapper: MagicMock = MagicMock()
    connection: MagicMock = MagicMock()
    mocker.patch.object(sm, "get_dataset_perm", return_value="[derived](id:42)")
    owned_elsewhere: MagicMock = mocker.patch.object(
        sm, "_datasource_perm_owned_elsewhere", return_value=False
    )
    delete_pvm: MagicMock = mocker.patch.object(sm, "_delete_pvm_on_sqla_event")

    sm.dataset_after_delete(mapper, connection, target)

    owned_elsewhere.assert_called_once_with(connection, "[stored](id:42)", None)
    delete_pvm.assert_called_once_with(
        mapper, connection, "datasource_access", "[stored](id:42)"
    )


def test_dataset_delete_derives_missing_stored_permission(
    mocker: MockerFixture, app_context: None
) -> None:
    """Legacy rows without a stored permission still clean up their grant."""
    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    target: MagicMock = MagicMock()
    target.perm = None
    mapper: MagicMock = MagicMock()
    connection: MagicMock = MagicMock()
    mocker.patch.object(sm, "get_dataset_perm", return_value="[derived](id:42)")
    mocker.patch.object(sm, "_datasource_perm_owned_elsewhere", return_value=False)
    delete_pvm: MagicMock = mocker.patch.object(sm, "_delete_pvm_on_sqla_event")

    sm.dataset_after_delete(mapper, connection, target)

    delete_pvm.assert_called_once_with(
        mapper, connection, "datasource_access", "[derived](id:42)"
    )


def test_shared_permission_owner_probe_locks_permission_first(
    app_context: None,
) -> None:
    """Competing final-owner deletes must serialize before checking owners."""
    from sqlalchemy.dialects import postgresql

    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    connection: MagicMock = MagicMock()
    connection.execute.return_value.scalar_one_or_none.return_value = 1
    connection.execute.return_value.first.return_value = None

    assert (
        sm._datasource_perm_owned_elsewhere(  # pylint: disable=protected-access
            connection, "[shared](id:42)", None
        )
        is False
    )

    first_statement: Any = connection.execute.call_args_list[0].args[0]
    sql: str = str(first_statement.compile(dialect=postgresql.dialect()))
    assert "ab_view_menu" in sql
    assert "FOR UPDATE" in sql


@pytest.mark.parametrize("dialect_name", ["mysql", "mariadb"])
@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE", None])
def test_shared_permission_cleanup_retains_on_unsafe_mysql_isolation(
    dialect_name: str, isolation: str | None, mocker: MockerFixture, app_context: None
) -> None:
    """An untrusted MySQL snapshot must not retire a shared grant."""
    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    connection: MagicMock = MagicMock()
    connection.dialect.name = dialect_name
    connection.get_isolation_level.return_value = isolation
    warning: MagicMock = mocker.patch("superset.security.manager.logger.warning")

    assert (
        sm._datasource_perm_owned_elsewhere(  # pylint: disable=protected-access
            connection, "[shared](id:42)", None
        )
        is True
    )
    connection.execute.assert_not_called()
    warning.assert_called_once()


@pytest.mark.parametrize("dialect_name", ["mysql", "mariadb"])
def test_shared_permission_cleanup_retains_when_mysql_isolation_cannot_be_read(
    dialect_name: str, mocker: MockerFixture, app_context: None
) -> None:
    """Isolation lookup failure must leave the grant in place."""
    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    connection: MagicMock = MagicMock()
    connection.dialect.name = dialect_name
    connection.get_isolation_level.side_effect = RuntimeError("unavailable")
    warning: MagicMock = mocker.patch("superset.security.manager.logger.warning")

    assert (
        sm._datasource_perm_owned_elsewhere(  # pylint: disable=protected-access
            connection, "[shared](id:42)", None
        )
        is True
    )
    connection.execute.assert_not_called()
    warning.assert_called_once()


@pytest.mark.parametrize("dialect_name", ["mysql", "mariadb"])
def test_dataset_delete_retains_grant_on_mysql_repeatable_read(
    dialect_name: str, mocker: MockerFixture, app_context: None
) -> None:
    """The ORM delete hook must not revoke a possibly shared grant."""
    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    connection: MagicMock = MagicMock()
    connection.dialect.name = dialect_name
    connection.get_isolation_level.return_value = "REPEATABLE READ"
    target: MagicMock = MagicMock()
    target.perm = "[shared](id:42)"
    delete_pvm: MagicMock = mocker.patch.object(sm, "_delete_pvm_on_sqla_event")

    sm.dataset_after_delete(MagicMock(), connection, target)

    connection.execute.assert_not_called()
    delete_pvm.assert_not_called()


@pytest.mark.parametrize("dialect_name", ["mysql", "mariadb"])
def test_shared_permission_cleanup_proceeds_on_mysql_read_committed(
    dialect_name: str,
    app_context: None,
) -> None:
    """The configured safe isolation still permits final-owner cleanup."""
    sm: SupersetSecurityManager = SupersetSecurityManager(appbuilder)
    connection: MagicMock = MagicMock()
    connection.dialect.name = dialect_name
    connection.get_isolation_level.return_value = "READ COMMITTED"
    connection.execute.return_value.first.return_value = None

    assert (
        sm._datasource_perm_owned_elsewhere(  # pylint: disable=protected-access
            connection, "[shared](id:42)", None
        )
        is False
    )
    connection.get_isolation_level.assert_called_once_with()
    assert connection.execute.call_count == 3


def _create_fab_security_tables(session: Session) -> None:
    """
    The shared in-memory SQLite ``session`` fixture only creates Superset's own
    metadata; FAB's security tables live on a separate declarative base, so
    they have to be created explicitly before they can be populated.
    """
    Permission.metadata.create_all(
        session.get_bind(),
        tables=[
            Permission.__table__,
            ViewMenu.__table__,
            PermissionView.__table__,
            Role.__table__,
            User.__table__,
            Group.__table__,
            assoc_permissionview_role,
            assoc_user_role,
            assoc_user_group,
            assoc_group_role,
        ],
        checkfirst=True,
    )


def _build_rbac_graph(session: Session) -> dict[str, int]:
    """
    Build a small RBAC graph exercising both ways a user can hold a role:
    granted directly, and granted via a group.

        direct_user  --role--> role_direct --pvm--> [db].[direct_schema]
        group_user   --group--> grp --role--> role_group --pvm--> [db].[group_schema]
        no_access_user holds neither.

    An extra ``schema_access`` pvm attached to no role at all guards against
    the query returning permissions nobody was granted.
    """
    perm = Permission(name="schema_access")
    session.add(perm)

    vm_direct = ViewMenu(name="[db].[direct_schema]")
    vm_group = ViewMenu(name="[db].[group_schema]")
    vm_orphan = ViewMenu(name="[db].[ungranted_schema]")
    session.add_all([vm_direct, vm_group, vm_orphan])
    session.flush()

    pvm_direct = PermissionView(permission=perm, view_menu=vm_direct)
    pvm_group = PermissionView(permission=perm, view_menu=vm_group)
    pvm_orphan = PermissionView(permission=perm, view_menu=vm_orphan)
    session.add_all([pvm_direct, pvm_group, pvm_orphan])
    session.flush()

    role_direct = Role(name="role_direct", permissions=[pvm_direct])
    role_group = Role(name="role_group", permissions=[pvm_group])
    session.add_all([role_direct, role_group])
    session.flush()

    grp = Group(name="grp", roles=[role_group])
    session.add(grp)
    session.flush()

    users = {}
    for name, roles, groups in (
        ("direct_user", [role_direct], []),
        ("group_user", [], [grp]),
        ("both_user", [role_direct], [grp]),
        ("no_access_user", [], []),
    ):
        user = User(
            first_name=name,
            last_name="t",
            username=name,
            email=f"{name}@example.invalid",
            roles=roles,
            groups=groups,
        )
        session.add(user)
        session.flush()
        users[name] = user.id
    session.commit()
    return users


@pytest.mark.parametrize(
    "username,expected",
    [
        ("direct_user", {"[db].[direct_schema]"}),
        ("group_user", {"[db].[group_schema]"}),
        ("both_user", {"[db].[direct_schema]", "[db].[group_schema]"}),
        ("no_access_user", set()),
    ],
)
def test_user_view_menu_names_resolves_direct_and_group_roles(
    mocker: MockerFixture,
    app_context: None,
    session: Session,
    username: str,
    expected: set[str],
) -> None:
    """
    ``user_view_menu_names`` must resolve permissions from roles held directly
    *and* from roles inherited through a group, and must never return a
    permission that no role was granted.
    """
    _create_fab_security_tables(session)
    users = _build_rbac_graph(session)

    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(
        type(sm), "session", new_callable=mocker.PropertyMock, return_value=session
    )
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    mocker.patch(
        "superset.security.manager.g",
        new=SimpleNamespace(user=SimpleNamespace(is_anonymous=False)),
    )
    mocker.patch("superset.security.manager.get_user_id", return_value=users[username])

    assert sm.user_view_menu_names("schema_access") == expected


def test_add_user_substitutes_random_password_when_none_given(
    app_context: None, mocker: MockerFixture
) -> None:
    """A credential-less provisioning call (e.g. ``auth_user_oauth``) must not
    leave the account with a hash of the empty string, which would validate
    against a blank password on any reachable DB login form. The override
    substitutes a high-entropy value before delegating to FAB."""
    base_add_user = mocker.patch(
        "flask_appbuilder.security.sqla.manager.SecurityManager.add_user",
        return_value=MagicMock(spec=User),
    )
    sm = SupersetSecurityManager(appbuilder)

    sm.add_user("alice", "Alice", "A", "alice@example.com", role=None)

    forwarded_password = base_add_user.call_args.args[5]
    assert forwarded_password
    assert forwarded_password != ""


def test_add_user_preserves_caller_supplied_password(
    app_context: None, mocker: MockerFixture
) -> None:
    """A caller that supplies its own password or pre-hashed value is passed
    through untouched -- the substitution only fills a genuinely empty
    credential."""
    base_add_user = mocker.patch(
        "flask_appbuilder.security.sqla.manager.SecurityManager.add_user",
        return_value=MagicMock(spec=User),
    )
    sm = SupersetSecurityManager(appbuilder)

    sm.add_user(
        "bob",
        "Bob",
        "B",
        "bob@example.com",
        role=None,
        password="s3cret",  # noqa: S106
    )
    assert base_add_user.call_args.args[5] == "s3cret"

    base_add_user.reset_mock()
    sm.add_user(
        "carol",
        "Carol",
        "C",
        "carol@example.com",
        role=None,
        hashed_password="pre-hashed",  # noqa: S106
    )
    # Password stays empty; the pre-hashed value is honored by FAB.
    assert base_add_user.call_args.args[5] == ""
    assert base_add_user.call_args.args[6] == "pre-hashed"


def _catalog_reference_database(
    mocker: MockerFixture,
    sqlalchemy_uri: str,
    default_schema: str,
    schemas: set[str] | Exception,
) -> Database:
    """
    A real ``Database`` (so the real engine spec and SQL dialect are used) whose
    connection runs in ``default_schema`` and whose catalogs list ``schemas``.
    """
    database = Database(sqlalchemy_uri=sqlalchemy_uri, database_name="db")
    mocker.patch.object(
        database, "get_default_schema_for_query", return_value=default_schema
    )
    mocker.patch.object(database, "get_default_schema", return_value=default_schema)
    mocker.patch.object(database, "get_default_catalog", return_value="CURRENTDB")
    if isinstance(schemas, Exception):
        mocker.patch.object(database, "get_all_schema_names", side_effect=schemas)
    else:
        mocker.patch.object(database, "get_all_schema_names", return_value=schemas)
    return database


def _catalog_reference_security_manager(
    mocker: MockerFixture, granted: set[str]
) -> SupersetSecurityManager:
    """Build a security manager with explicit data-access grants only."""
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch.object(sm, "can_access_database", return_value=False)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    mocker.patch.object(
        sm, "can_access", side_effect=lambda permission, view_menu: view_menu in granted
    )
    return sm


@pytest.mark.parametrize("raw_sql", [False, True])
def test_raise_for_access_catalog_reference_checks_engine_named_schema(
    mocker: MockerFixture,
    app_context: None,
    raw_sql: bool,
) -> None:
    """
    ``OTHERDB..SALES`` on Snowflake reads ``OTHERDB.PUBLIC.SALES``, whatever schema
    the session is in, so access to the connection's default schema of that
    catalog does not authorise it.
    """
    mocker.patch(
        "superset.connectors.sqla.models.SqlaTable.query_datasources_by_name",
        return_value=[],
    )
    database = _catalog_reference_database(
        mocker, "snowflake://u:p@acct/CURRENTDB/ANALYTICS", "ANALYTICS", {"X"}
    )
    query = SimpleNamespace(
        extra={},
        database=database,
        schema="ANALYTICS",
        catalog="CURRENTDB",
        sql="SELECT * FROM OTHERDB..SALES",
    )

    # a grant on the default schema of that catalog is not the schema read
    sm = _catalog_reference_security_manager(mocker, {"[db].[OTHERDB].[ANALYTICS]"})
    check_access = (
        partial(
            sm.raise_for_access,
            database=database,
            sql="SELECT 1",
            rendered_sql=query.sql,
            catalog=query.catalog,
            schema=query.schema,
            allow_editorship=False,
        )
        if raw_sql
        else partial(sm.raise_for_access, query=query)
    )
    with pytest.raises(SupersetSecurityException) as excinfo:
        check_access()
    assert "OTHERDB.PUBLIC.SALES" in str(excinfo.value)

    # a grant on the schema the engine reads is
    sm = _catalog_reference_security_manager(mocker, {"[db].[OTHERDB].[PUBLIC]"})
    if raw_sql:
        sm.raise_for_access(
            database=database,
            sql="SELECT 1",
            rendered_sql=query.sql,
            catalog=query.catalog,
            schema=query.schema,
            allow_editorship=False,
        )
    else:
        sm.raise_for_access(query=query)


@pytest.mark.parametrize("table_entry", [False, True])
def test_raise_for_access_catalog_reference_strict_matches_engine_named_schema(
    mocker: MockerFixture,
    app_context: None,
    table_entry: bool,
) -> None:
    """
    Under strict scoping, ``OTHERDB..SALES`` matches the dataset on
    ``OTHERDB.PUBLIC.SALES``, not one on the default schema of that catalog.
    """
    lookup = mocker.patch(
        "superset.connectors.sqla.models.SqlaTable.query_datasources_by_name",
        side_effect=lambda db, name, schema=None, catalog=None: (
            [SimpleNamespace(is_virtual=False, perm="[db].[SALES](id:1)")]
            if schema == "PUBLIC"
            else []
        ),
    )
    database = _catalog_reference_database(
        mocker, "snowflake://u:p@acct/CURRENTDB/ANALYTICS", "ANALYTICS", {"X"}
    )
    query = SimpleNamespace(
        extra={},
        database=database,
        schema="ANALYTICS",
        catalog="CURRENTDB",
        sql="SELECT * FROM OTHERDB..SALES",
    )
    sm = _catalog_reference_security_manager(mocker, {"[db].[SALES](id:1)"})

    if table_entry:
        sm.raise_for_access(
            database=database,
            table=Table("SALES", None, "OTHERDB"),
            force_dataset_match=True,
        )
    else:
        sm.raise_for_access(query=query, force_dataset_match=True)
    lookup.assert_called_once_with(
        database, "SALES", schema="PUBLIC", catalog="OTHERDB"
    )


def test_raise_for_access_catalog_only_table_uses_engine_named_schema(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    A catalog-only ``Table`` is qualified with the schema the engine reads, not
    the connection's default schema.
    """
    mocker.patch(
        "superset.connectors.sqla.models.SqlaTable.query_datasources_by_name",
        return_value=[],
    )
    database = _catalog_reference_database(
        mocker, "snowflake://u:p@acct/CURRENTDB/ANALYTICS", "ANALYTICS", {"X"}
    )
    table = Table("SALES", None, "OTHERDB")

    sm = _catalog_reference_security_manager(mocker, {"[db].[OTHERDB].[ANALYTICS]"})
    with pytest.raises(SupersetSecurityException):
        sm.raise_for_access(database=database, table=table)

    assert not sm.can_access_table(database, table)

    sm = _catalog_reference_security_manager(mocker, {"[db].[OTHERDB].[PUBLIC]"})
    sm.raise_for_access(database=database, table=table)

    assert sm.can_access_table(database, table)


@pytest.mark.parametrize("table_entry", [False, True])
def test_raise_for_access_catalog_reference_unknown_schema_needs_every_schema(
    mocker: MockerFixture,
    app_context: None,
    table_entry: bool,
) -> None:
    """
    When the engine does not say which schema ``OTHERDB..SALES`` is read from, the
    table is checked in every schema of the catalog: a grant on one of two
    schemas is not enough.
    """
    mocker.patch(
        "superset.connectors.sqla.models.SqlaTable.query_datasources_by_name",
        return_value=[],
    )
    database = _catalog_reference_database(
        mocker, "postgresql://u:p@host/currentdb", "public", {"one", "two"}
    )
    query = SimpleNamespace(
        extra={},
        database=database,
        schema="public",
        catalog="currentdb",
        sql="SELECT * FROM otherdb..sales",
    )

    sm = _catalog_reference_security_manager(mocker, {"[db].[otherdb].[one]"})
    check_access = (
        partial(
            sm.raise_for_access,
            database=database,
            table=Table("sales", None, "otherdb"),
        )
        if table_entry
        else partial(sm.raise_for_access, query=query)
    )
    with pytest.raises(SupersetSecurityException) as excinfo:
        check_access()
    assert "otherdb.two.sales" in str(excinfo.value)
    assert "otherdb.one.sales" not in str(excinfo.value)

    sm = _catalog_reference_security_manager(
        mocker, {"[db].[otherdb].[one]", "[db].[otherdb].[two]"}
    )
    if table_entry:
        sm.raise_for_access(database=database, table=Table("sales", None, "otherdb"))
    else:
        sm.raise_for_access(query=query)

    sm = _catalog_reference_security_manager(mocker, {"[db].[otherdb]"})
    mocker.patch.object(sm, "can_access_catalog_scoped", return_value=True)
    if table_entry:
        sm.raise_for_access(database=database, table=Table("sales", None, "otherdb"))
    else:
        sm.raise_for_access(query=query)


@pytest.mark.parametrize("schemas", [set(), RuntimeError("down")])
@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("table_entry", [False, True])
def test_raise_for_access_catalog_reference_unlistable_schemas_fail_closed(
    mocker: MockerFixture,
    app_context: None,
    table_entry: bool,
    schemas: set[str] | Exception,
    strict: bool,
) -> None:
    """
    When the schemas of the catalog can't be listed, the table is not matched to a
    dataset of its name in some schema, nor to a schema grant.
    """
    mocker.patch(
        "superset.connectors.sqla.models.SqlaTable.query_datasources_by_name",
        return_value=[SimpleNamespace(is_virtual=False, perm="[db].[sales](id:1)")],
    )
    database = _catalog_reference_database(
        mocker, "postgresql://u:p@host/currentdb", "public", schemas
    )
    query = SimpleNamespace(
        extra={},
        database=database,
        schema="public",
        catalog="currentdb",
        sql="SELECT * FROM otherdb..sales",
    )
    sm = _catalog_reference_security_manager(
        mocker, {"[db].[otherdb].[public]", "[db].[sales](id:1)"}
    )
    check_access = (
        partial(
            sm.raise_for_access,
            database=database,
            table=Table("sales", None, "otherdb"),
            force_dataset_match=strict,
        )
        if table_entry
        else partial(sm.raise_for_access, query=query, force_dataset_match=strict)
    )
    with pytest.raises(SupersetSecurityException):
        check_access()


@pytest.mark.parametrize(
    "error",
    [
        OAuth2Error("provider unavailable"),
        OAuth2RedirectError(
            "https://example.com/authorize", "test-tab", "https://example.com/callback"
        ),
    ],
)
def test_catalog_reference_preserves_oauth_errors(
    mocker: MockerFixture,
    app_context: None,
    error: Exception,
) -> None:
    """Schema discovery must preserve authentication errors rather than deny access."""
    mocker.patch(
        "superset.connectors.sqla.models.SqlaTable.query_datasources_by_name",
        return_value=[],
    )
    database = _catalog_reference_database(
        mocker, "postgresql://u:p@host/currentdb", "public", error
    )
    sm = _catalog_reference_security_manager(mocker, set())
    with pytest.raises(type(error)) as excinfo:
        sm.raise_for_access(database=database, table=Table("sales", None, "otherdb"))
    assert excinfo.value is error


@pytest.mark.parametrize("table_entry", [False, True])
@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize(
    "mismatch", [None, "missing", "case", "catalog", "virtual", "grant"]
)
def test_catalog_reference_batches_dataset_lookup(
    mocker: MockerFixture,
    app_context: None,
    table_entry: bool,
    strict: bool,
    mismatch: str | None,
) -> None:
    """Batch catalog candidates without weakening exact-schema dataset checks."""
    schemas = {f"schema_{index}" for index in range(100)}
    database = _catalog_reference_database(
        mocker, "postgresql://u:p@host/currentdb", "public", schemas
    )
    datasets = [
        SimpleNamespace(
            schema=schema,
            catalog="otherdb",
            is_virtual=False,
            perm=f"dataset_{schema}",
        )
        for schema in sorted(schemas)
    ]
    granted = {dataset.perm for dataset in datasets}
    if mismatch == "missing":
        datasets.pop()
    elif mismatch == "case":
        datasets[-1].schema = datasets[-1].schema.upper()
    elif mismatch == "catalog":
        datasets[-1].catalog = "anotherdb"
    elif mismatch == "virtual":
        datasets[-1].is_virtual = True
    elif mismatch == "grant":
        granted.remove(datasets[-1].perm)
    lookup = mocker.patch(
        "superset.connectors.sqla.models.SqlaTable.query_datasources_by_name",
        side_effect=lambda db, name, schema=None, catalog=None: [
            dataset
            for dataset in datasets
            if (schema is None or dataset.schema == schema)
            and dataset.catalog == catalog
        ],
    )
    sm = _catalog_reference_security_manager(mocker, granted)
    query = SimpleNamespace(
        extra={},
        database=database,
        schema="public",
        catalog="currentdb",
        sql="SELECT * FROM otherdb..sales",
    )
    check_access = (
        partial(
            sm.raise_for_access,
            database=database,
            table=Table("sales", None, "otherdb"),
        )
        if table_entry
        else partial(sm.raise_for_access, query=query)
    )
    if mismatch is not None and (mismatch != "virtual" or strict):
        with pytest.raises(SupersetSecurityException):
            check_access(force_dataset_match=strict, allow_editorship=False)
    else:
        check_access(force_dataset_match=strict, allow_editorship=False)
    lookup.assert_called_once_with(database, "sales", catalog="otherdb")


def _drill_datasource(mocker: MockerFixture, datasource_id: int) -> Any:
    """Build a table-typed datasource stub for drill access checks."""
    datasource = mocker.MagicMock()
    datasource.id = datasource_id
    datasource.type = DatasourceType.TABLE
    return datasource


def test_drill_via_dashboard_access_guest_respects_token_dataset_scope(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    A guest whose token lists ``datasets`` may drill a dashboard member only
    when that dataset id is on the list. A member outside the list is refused,
    matching the scope enforced on the chart-data path.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch("superset.is_feature_enabled", return_value=True)
    mocker.patch.object(sm, "is_guest_user", return_value=True)
    mocker.patch.object(sm, "has_guest_access", return_value=True)

    guest_user = mocker.MagicMock(guest_token={"datasets": [10]})
    mocker.patch.object(sm, "get_current_guest_user_if_guest", return_value=guest_user)

    dashboard = mocker.MagicMock()
    dashboard.has_member_datasource.return_value = True

    allowed = _drill_datasource(mocker, 10)
    denied = _drill_datasource(mocker, 11)

    assert sm.can_drill_dataset_via_dashboard_access(allowed, dashboard) is True
    assert sm.can_drill_dataset_via_dashboard_access(denied, dashboard) is False


def test_drill_via_dashboard_access_non_guest_unchanged(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    A non-guest dashboard viewer with promiscuous access keeps drill access to
    any member datasource; the token scope only applies to guests.
    """
    sm = SupersetSecurityManager(appbuilder)
    mocker.patch("superset.is_feature_enabled", return_value=True)
    mocker.patch.object(sm, "is_guest_user", return_value=False)
    mocker.patch.object(sm, "has_promiscuous_dashboard_access", return_value=True)
    allowlist = mocker.patch.object(sm, "_guest_token_allows_dataset")

    dashboard = mocker.MagicMock()
    dashboard.has_member_datasource.return_value = True

    datasource = _drill_datasource(mocker, 99)

    assert sm.can_drill_dataset_via_dashboard_access(datasource, dashboard) is True
    allowlist.assert_not_called()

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
Behavioral tests for the SQL Lab tab state views
(``superset.views.sql_lab.views.TabStateView`` and ``TableSchemaView``).

These tests call the undecorated view methods directly (via
``__wrapped__``, which ``flask_appbuilder.has_access_api`` preserves through
``functools.update_wrapper``) so that the business logic of each method can
be exercised against an in-memory database without needing a fully
authenticated HTTP session. Only the ownership-check logic inside the view
methods themselves is under test here.
"""

import pytest
from flask import current_app, Response
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db
from superset.models.sql_lab import Query, SavedQuery, TableSchema, TabState
from superset.utils import json
from superset.views.sql_lab.views import (
    TableSchemaView,
    TabStateView,
    UNEXPECTED_ERROR_MESSAGE,
)


@pytest.fixture(autouse=True)
def tab_state_tables(session: Session) -> None:
    """``TabState`` and ``Query`` share the declarative metadata."""
    TabState.metadata.create_all(session.get_bind())  # pylint: disable=no-member


def _add_query(
    session: Session,
    *,
    client_id: str,
    user_id: int | None,
    sql_editor_id: str,
    sql: str = "SELECT 1",
) -> Query:
    query = Query(
        client_id=client_id,
        database_id=1,
        user_id=user_id,
        sql_editor_id=sql_editor_id,
        sql=sql,
    )
    session.add(query)
    session.flush()
    return query


def _create_tab_state_and_query(
    session: Session,
    *,
    owner_id: int,
    latest_query_client_id: str,
) -> tuple[TabState, Query]:
    tab_state = TabState(
        user_id=owner_id,
        label="unrelated tab",
        active=True,
        database_id=1,
        latest_query_id=latest_query_client_id,
    )
    session.add(tab_state)
    session.flush()

    query = _add_query(
        session,
        client_id=latest_query_client_id,
        user_id=owner_id,
        sql_editor_id=str(tab_state.id),
    )

    return tab_state, query


def test_delete_query_rejects_update_from_non_owning_user(
    session: Session, mocker
) -> None:
    """
    ``delete_query`` checks tab ownership via ``_get_tab_user_id`` before
    touching the owning ``TabState.latest_query_id`` pointer (used to keep
    the tab's "last run query" reference consistent), matching every other
    mutating method on this view. A caller who is not the tab's owner is
    rejected before either the ``TabState`` update or the ``Query`` row
    deletion happens.
    """
    owner_id = 2
    other_user_id = 1

    tab_state, query = _create_tab_state_and_query(
        session, owner_id=owner_id, latest_query_client_id="owner-query-1"
    )
    session.commit()

    # Act as a different, unrelated user.
    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=other_user_id)

    view = TabStateView()
    response = TabStateView.delete_query.__wrapped__(
        view, tab_state.id, "owner-query-1"
    )

    assert response.status_code == 403

    session.expire_all()
    refreshed_tab_state = session.query(TabState).filter_by(id=tab_state.id).one()
    # The pointer is untouched -- the ownership check rejects the request
    # before the TabState update runs.
    assert refreshed_tab_state.latest_query_id == "owner-query-1"

    # The owner's Query row is left in place too.
    still_present = session.query(Query).filter_by(client_id="owner-query-1").first()
    assert still_present is not None
    assert still_present.id == query.id


def test_put_rejects_update_from_non_owning_user(session: Session, mocker) -> None:
    """
    Sibling method ``put`` performs the ownership check that ``delete_query``
    omits: it looks up the tab's owner via ``_get_tab_user_id`` and returns
    403 before touching the row when the caller does not own the tab. This
    is included for contrast with ``delete_query`` above -- the guard exists
    elsewhere in this class, it's just missing on the ``delete_query`` path.
    """
    owner_id = 2
    other_user_id = 1

    tab_state, _query = _create_tab_state_and_query(
        session, owner_id=owner_id, latest_query_client_id="owner-query-1"
    )
    session.commit()

    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=other_user_id)

    view = TabStateView()
    response = TabStateView.put.__wrapped__(view, tab_state.id)

    assert response.status_code == 403


def test_put_ignores_columns_outside_the_allowlist(session: Session, mocker) -> None:
    """
    ``put`` writes only the client-updatable columns; identity columns such
    as ``user_id`` are not accepted from the request body, so the tab state
    stays bound to its creating user while allowed fields still apply.
    """
    owner_id = 2
    tab_state, _query = _create_tab_state_and_query(
        session, owner_id=owner_id, latest_query_client_id="owner-query-1"
    )
    session.commit()

    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=owner_id)

    view = TabStateView()
    with current_app.test_request_context(
        method="PUT", data={"label": '"renamed"', "user_id": "1"}
    ):
        TabStateView.put.__wrapped__(view, tab_state.id)

    session.expire_all()
    refreshed = session.query(TabState).filter_by(id=tab_state.id).one()
    assert refreshed.label == "renamed"
    assert refreshed.user_id == owner_id


def test_put_writes_nothing_for_a_payload_of_only_denied_columns(
    session: Session, mocker
) -> None:
    """
    A payload made up entirely of non-updatable columns is accepted but
    changes none of them, rather than erroring or falling through to a write.
    """
    owner_id = 2
    tab_state, _query = _create_tab_state_and_query(
        session, owner_id=owner_id, latest_query_client_id="owner-query-1"
    )
    session.commit()

    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=owner_id)

    view = TabStateView()
    with current_app.test_request_context(method="PUT", data={"user_id": "1"}):
        response = TabStateView.put.__wrapped__(view, tab_state.id)

    assert response.status_code == 200

    session.expire_all()
    refreshed = session.query(TabState).filter_by(id=tab_state.id).one()
    assert refreshed.user_id == owner_id
    assert refreshed.label == "unrelated tab"


def test_put_leaves_the_active_flag_to_the_activate_endpoint(
    session: Session, mocker
) -> None:
    """
    ``activate`` keeps exactly one of a user's tabs active by rewriting the
    flag across all of their rows, so ``put`` does not accept ``active``.
    Sending it leaves the stored flag alone while allowed fields still apply.
    """
    owner_id = 2
    tab_state, _query = _create_tab_state_and_query(
        session, owner_id=owner_id, latest_query_client_id="owner-query-1"
    )
    tab_state.active = False
    session.commit()

    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=owner_id)

    view = TabStateView()
    with current_app.test_request_context(
        method="PUT", data={"active": "true", "label": '"renamed"'}
    ):
        TabStateView.put.__wrapped__(view, tab_state.id)

    session.expire_all()
    refreshed = session.query(TabState).filter_by(id=tab_state.id).one()
    assert refreshed.active is False
    assert refreshed.label == "renamed"


def test_put_only_accepts_latest_query_id_owned_by_caller(
    session: Session, mocker
) -> None:
    """
    A ``latest_query_id`` is stored only when it references the caller's own
    query. A client_id belonging to another user is dropped, so the tab's
    pointer keeps referencing the caller's own query.
    """
    owner_id = 2
    other_user_id = 1
    tab_state, _query = _create_tab_state_and_query(
        session, owner_id=owner_id, latest_query_client_id="owner-query-1"
    )
    _add_query(
        session,
        client_id="foreign-query-1",
        user_id=other_user_id,
        sql_editor_id="999",
        sql="SELECT secret",
    )
    session.commit()

    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=owner_id)

    view = TabStateView()
    with current_app.test_request_context(
        method="PUT", data={"latest_query_id": '"foreign-query-1"'}
    ):
        TabStateView.put.__wrapped__(view, tab_state.id)

    session.expire_all()
    refreshed = session.query(TabState).filter_by(id=tab_state.id).one()
    assert refreshed.latest_query_id == "owner-query-1"


@pytest.mark.parametrize(
    "query_owner_id,expected_status,rebound",
    [
        pytest.param(1, 404, False, id="another_users_query_is_left_alone"),
        pytest.param(2, 200, True, id="own_query_is_rebound"),
        pytest.param(None, 200, True, id="unowned_query_is_rebound"),
    ],
)
def test_migrate_query_scopes_the_rebind_to_the_caller(
    session: Session,
    mocker,
    query_owner_id: int | None,
    expected_status: int,
    rebound: bool,
) -> None:
    """
    ``migrate_query`` rebinds a query to a tab only when the caller owns that
    query or nobody does. A client_id owned by another user is left untouched
    and the caller gets a 404 rather than a success it would apply locally.
    """
    owner_id = 2
    tab_state, _query = _create_tab_state_and_query(
        session, owner_id=owner_id, latest_query_client_id="owner-query-1"
    )
    _add_query(
        session,
        client_id="target-query",
        user_id=query_owner_id,
        sql_editor_id="88",
    )
    session.commit()

    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=owner_id)

    view = TabStateView()
    with current_app.test_request_context(
        method="POST", data={"queryId": '"target-query"'}
    ):
        response = TabStateView.migrate_query.__wrapped__(view, tab_state.id)

    assert response.status_code == expected_status

    session.expire_all()
    target = session.query(Query).filter_by(client_id="target-query").one()
    assert target.sql_editor_id == (str(tab_state.id) if rebound else "88")


def _endpoint_call_args(
    view_cls: type[TabStateView] | type[TableSchemaView],
    method_name: str,
    tab_state: TabState,
    schema_row: TableSchema | None,
) -> tuple[list[int | str], dict[str, str]]:
    """Positional args and form data for invoking a view method directly."""
    args: list[int | str] = []
    form: dict[str, str] = {}
    if view_cls is TabStateView and method_name == "post":
        form = {"queryEditor": json.dumps({"name": "t", "dbId": 1})}
    elif view_cls is TabStateView and method_name in {"delete", "activate", "get"}:
        args = [tab_state.id]
    elif view_cls is TabStateView and method_name == "put":
        args = [tab_state.id]
        form = {"label": '"renamed"'}
    elif view_cls is TabStateView and method_name == "migrate_query":
        args = [tab_state.id]
        form = {"queryId": '"owner-query-1"'}
    elif view_cls is TabStateView and method_name == "delete_query":
        args = [tab_state.id, "owner-query-1"]
    elif view_cls is TableSchemaView and method_name == "post":
        form = {
            "table": json.dumps(
                {
                    "queryEditorId": tab_state.id,
                    "dbId": 1,
                    "schema": "main",
                    "name": "events",
                }
            )
        }
    elif view_cls is TableSchemaView and method_name == "delete":
        assert schema_row is not None
        args = [schema_row.id]
    elif view_cls is TableSchemaView and method_name == "expanded":
        assert schema_row is not None
        args = [schema_row.id]
        form = {"expanded": "true"}
    return args, form


@pytest.mark.parametrize(
    "view_cls, method_name",
    [
        (TabStateView, "post"),
        (TabStateView, "delete"),
        (TabStateView, "activate"),
        (TabStateView, "put"),
        (TabStateView, "get"),
        (TabStateView, "migrate_query"),
        (TabStateView, "delete_query"),
        (TableSchemaView, "post"),
        (TableSchemaView, "delete"),
        (TableSchemaView, "expanded"),
    ],
)
def test_unexpected_errors_are_logged_not_returned(
    session: Session,
    mocker: MockerFixture,
    view_cls: type[TabStateView] | type[TableSchemaView],
    method_name: str,
) -> None:
    """
    The tab state endpoints catch unexpected exceptions broadly; the raw
    exception text must stay in the server logs, not reach the client, where
    it can leak driver/DB details (CWE-209). The response carries a fixed
    generic message while ``logger.exception`` keeps the detail server-side.
    """
    owner_id = 2
    tab_state, _query = _create_tab_state_and_query(
        session, owner_id=owner_id, latest_query_client_id="owner-query-1"
    )
    session.commit()

    schema_row: TableSchema | None = None
    if view_cls is TableSchemaView:
        schema_row = TableSchema(
            tab_state_id=tab_state.id,
            database_id=1,
            schema="main",
            table="events",
            description="{}",
            expanded=True,
        )
        session.add(schema_row)
        session.commit()

    args, form = _endpoint_call_args(view_cls, method_name, tab_state, schema_row)

    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=owner_id)
    if view_cls is TabStateView and method_name in {"get", "put", "delete_query"}:
        mocker.patch(
            "superset.views.sql_lab.views._get_tab_user_id",
            side_effect=RuntimeError(
                "could not connect to server 10.0.0.5:5432, database secret_prod"
            ),
        )
    else:
        mocker.patch.object(
            db.session,
            "commit",
            side_effect=RuntimeError(
                "could not connect to server 10.0.0.5:5432, database secret_prod"
            ),
        )
    logger = mocker.patch("superset.views.sql_lab.views.logger")

    view = view_cls()
    method = getattr(view_cls, method_name)
    http_method = "GET" if method_name == "get" else "POST"
    with current_app.test_request_context(method=http_method, data=form):
        response = method.__wrapped__(view, *args)

    assert response.status_code == 400
    assert response.json["error"] == UNEXPECTED_ERROR_MESSAGE
    assert "10.0.0.5" not in response.get_data(as_text=True)
    assert "secret_prod" not in response.get_data(as_text=True)
    logger.exception.assert_called_once()


def test_put_merges_extra_json_into_the_saved_keys(session: Session, mocker) -> None:
    """
    ``extra_json`` from a PUT is merged into what the tab already has, so a
    reorder that only sends ``position`` keeps the editor's ``updatedAt`` and
    ``version``, and a later autosave without ``position`` keeps the order.
    """
    owner_id = 2
    tab_state, _query = _create_tab_state_and_query(
        session, owner_id=owner_id, latest_query_client_id="owner-query-1"
    )
    tab_state.extra_json = json.dumps({"updatedAt": 1, "version": 1})
    session.commit()

    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=owner_id)

    view = TabStateView()
    with current_app.test_request_context(
        method="PUT",
        data={"extra_json": json.dumps(json.dumps({"position": 3}))},
    ):
        TabStateView.put.__wrapped__(view, tab_state.id)

    with current_app.test_request_context(
        method="PUT",
        data={"extra_json": json.dumps(json.dumps({"updatedAt": 2, "version": 1}))},
    ):
        TabStateView.put.__wrapped__(view, tab_state.id)

    session.expire_all()
    refreshed = session.query(TabState).filter_by(id=tab_state.id).one()
    assert refreshed.extra == {"updatedAt": 2, "version": 1, "position": 3}


@pytest.mark.parametrize(
    "saved, sent, expected",
    [
        pytest.param(None, '{"position": 3}', '{"position": 3}', id="nothing_saved"),
        pytest.param("{oops", '{"position": 3}', '{"position": 3}', id="saved_invalid"),
        pytest.param("[1]", '{"position": 3}', '{"position": 3}', id="saved_a_list"),
        pytest.param('{"position": 3}', "{oops", "{oops", id="sent_invalid"),
        pytest.param('{"position": 3}', "[1]", "[1]", id="sent_a_list"),
        pytest.param('{"position": 3}', None, None, id="sent_null"),
    ],
)
def test_put_extra_json_that_is_not_an_object(
    session: Session,
    mocker: MockerFixture,
    saved: str | None,
    sent: str | None,
    expected: str | None,
) -> None:
    """
    Only JSON objects are merged: anything else the tab has saved is replaced,
    and anything else a PUT sends is written as it is.
    """
    owner_id = 2
    tab_state, _query = _create_tab_state_and_query(
        session, owner_id=owner_id, latest_query_client_id="owner-query-1"
    )
    tab_state.extra_json = saved
    session.commit()

    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=owner_id)

    with current_app.test_request_context(
        method="PUT", data={"extra_json": json.dumps(sent)}
    ):
        response = TabStateView.put.__wrapped__(TabStateView(), tab_state.id)

    assert response.status_code == 200
    session.expire_all()
    refreshed = session.query(TabState).filter_by(id=tab_state.id).one()
    assert refreshed.extra_json == expected


def test_put_returns_404_for_a_tab_that_is_gone(session: Session) -> None:
    """A PUT to a tab that doesn't exist gets a 404 instead of a silent success."""
    response = TabStateView.put.__wrapped__(TabStateView(), 12345)

    assert response.status_code == 404


def test_put_stores_a_latest_query_id_the_caller_owns(
    session: Session, mocker: MockerFixture
) -> None:
    """The caller's own query is kept as the tab's ``latest_query_id``."""
    owner_id = 2
    tab_state, _query = _create_tab_state_and_query(
        session, owner_id=owner_id, latest_query_client_id="owner-query-1"
    )
    _add_query(
        session,
        client_id="owner-query-2",
        user_id=owner_id,
        sql_editor_id=str(tab_state.id),
    )
    session.commit()

    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=owner_id)

    with current_app.test_request_context(
        method="PUT", data={"latest_query_id": '"owner-query-2"'}
    ):
        TabStateView.put.__wrapped__(TabStateView(), tab_state.id)

    session.expire_all()
    refreshed = session.query(TabState).filter_by(id=tab_state.id).one()
    assert refreshed.latest_query_id == "owner-query-2"


def _post_tab_state(query_editor: dict[str, object]) -> Response:
    view = TabStateView()
    with current_app.test_request_context(
        method="POST", data={"queryEditor": json.dumps(query_editor)}
    ):
        return TabStateView.post.__wrapped__(view)


def test_post_with_stale_saved_query_creates_unlinked_tab(
    session: Session, mocker: MockerFixture
) -> None:
    """
    A ``remoteId`` that points to a deleted saved query is dropped: the tab is
    created unlinked, other tabs are deactivated, a warning is logged and
    ``logger.exception`` is not called.
    """
    owner_id = 2
    old_tab, _query = _create_tab_state_and_query(
        session, owner_id=owner_id, latest_query_client_id="owner-query-1"
    )
    session.commit()
    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=owner_id)
    logger = mocker.patch("superset.views.sql_lab.views.logger")

    response = _post_tab_state({"name": "t", "dbId": 1, "remoteId": 5})

    assert response.status_code == 200
    new_id = json.loads(response.get_data(as_text=True))["id"]
    session.expire_all()
    new_tab = session.query(TabState).filter_by(id=new_id).one()
    assert new_tab.saved_query_id is None
    assert new_tab.active is True
    assert session.query(TabState).filter_by(id=old_tab.id).one().active is False
    logger.warning.assert_called_once()
    logger.exception.assert_not_called()


def test_post_with_existing_saved_query_links_it(
    session: Session, mocker: MockerFixture
) -> None:
    """An existing saved query is still linked to the new tab state."""
    saved_query = SavedQuery(label="q", sql="SELECT 1")
    session.add(saved_query)
    session.commit()
    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=2)
    logger = mocker.patch("superset.views.sql_lab.views.logger")

    response = _post_tab_state({"name": "t", "dbId": 1, "remoteId": saved_query.id})

    assert response.status_code == 200
    assert session.query(TabState).one().saved_query_id == saved_query.id
    logger.warning.assert_not_called()


@pytest.mark.parametrize(
    "editor_extra",
    [
        pytest.param({}, id="absent"),
        pytest.param({"remoteId": None}, id="none"),
        pytest.param({"remoteId": "abc"}, id="string"),
        pytest.param({"remoteId": "5"}, id="numeric_string"),
        pytest.param({"remoteId": True}, id="bool"),
        pytest.param({"remoteId": 1.5}, id="float"),
        pytest.param({"remoteId": [1]}, id="list"),
    ],
)
def test_post_without_valid_remote_id_creates_unlinked_tab(
    session: Session, mocker: MockerFixture, editor_extra: dict[str, object]
) -> None:
    """Missing or non-integer ``remoteId`` values yield an unlinked tab."""
    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=2)
    logger = mocker.patch("superset.views.sql_lab.views.logger")

    response = _post_tab_state({"name": "t", "dbId": 1, **editor_extra})

    assert response.status_code == 200
    assert session.query(TabState).one().saved_query_id is None
    logger.exception.assert_not_called()


def test_post_commit_failure_is_still_logged_as_exception(
    session: Session, mocker: MockerFixture
) -> None:
    """Failures other than a stale saved query keep ``logger.exception``."""
    saved_query = SavedQuery(label="q", sql="SELECT 1")
    session.add(saved_query)
    session.commit()
    mocker.patch("superset.views.sql_lab.views.get_user_id", return_value=2)
    mocker.patch.object(db.session, "commit", side_effect=RuntimeError("boom"))
    logger = mocker.patch("superset.views.sql_lab.views.logger")

    response = _post_tab_state({"name": "t", "dbId": 1, "remoteId": saved_query.id})

    assert response.status_code == 400
    assert response.json["error"] == UNEXPECTED_ERROR_MESSAGE
    logger.exception.assert_called_once()

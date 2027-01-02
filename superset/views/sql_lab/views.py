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
# pylint: disable=consider-using-transaction
import logging
from typing import Any

from flask import request, Response
from flask_appbuilder import expose
from flask_appbuilder.security.decorators import has_access, has_access_api
from flask_babel import gettext as __
from sqlalchemy import and_, or_

from superset import db
from superset.models.sql_lab import Query, SavedQuery, TableSchema, TabState
from superset.superset_typing import FlaskResponse
from superset.utils import json
from superset.utils.core import get_user_id
from superset.views.base import (
    BaseSupersetView,
    json_error_response,
    json_success,
)

logger = logging.getLogger(__name__)

# Unexpected errors in the tab state endpoints are logged server-side with the
# request's endpoint for context; the client only ever gets this fixed message,
# so raw driver/DB exception text never reaches the browser.
UNEXPECTED_ERROR_MESSAGE = "An error occurred while processing the request."


class SavedQueryView(BaseSupersetView):
    route_base = "/savedqueryview"
    class_permission_name = "SavedQuery"

    @expose("/list/")
    @has_access
    def list(self) -> FlaskResponse:
        return super().render_app_template()


def _resolve_saved_query_id(remote_id: object) -> int | None:
    """
    Return ``remote_id`` if it is the id of an existing saved query, else None.

    The id comes from the client's editor state and may refer to a saved query
    deleted from another tab or session. Such a stale link is dropped (with a
    warning) so the tab can still be persisted. Values that are not plain
    integers are treated as no link, without querying the database.
    """
    if not isinstance(remote_id, int) or isinstance(remote_id, bool):
        return None
    if db.session.query(SavedQuery.id).filter_by(id=remote_id).first() is None:
        logger.warning(
            "Saved query %d referenced by a new tab state no longer exists; "
            "creating the tab without a saved query link",
            remote_id,
        )
        return None
    return remote_id


def _get_tab_user_id(tab_state_id: int) -> int | None:
    return db.session.query(TabState.user_id).filter_by(id=tab_state_id).scalar()


# Columns a client may set through ``TabStateView.put``: the fields the SQL Lab
# editor auto-sync sends, plus ``saved_query_id``. Identity columns (``id``,
# ``user_id``) are excluded so a tab state stays bound to its creating user, and
# ``active`` is excluded because ``activate`` owns it -- that endpoint rewrites
# the flag across all of the user's tabs to keep exactly one of them active.
_TAB_STATE_PUT_FIELDS = frozenset(
    {
        "label",
        "database_id",
        "catalog",
        "schema",
        "sql",
        "query_limit",
        "latest_query_id",
        "autorun",
        "template_params",
        "hide_left_bar",
        "saved_query_id",
        "extra_json",
    }
)


def _merge_extra_json(tab_state_id: int, extra_json: Any) -> Any:
    """
    Merge the keys of an incoming ``extra_json`` into the tab's saved ones, so
    a write that only carries some keys (e.g. a tab's ``position`` after a
    drag) doesn't drop the others. Anything that isn't a JSON object is
    written as-is, as before.

    The read locks the tab's row until the caller's transaction ends, so the
    caller must write the result in that same transaction. A concurrent merge
    into the same tab then waits and reads what this one committed. SQLite has
    no row locks and ignores the clause: there, two overlapping merges may start
    from the same value, and the later write drops the earlier one's keys.
    """
    try:
        incoming = json.loads(extra_json)
    except (TypeError, ValueError):
        return extra_json
    if not isinstance(incoming, dict):
        return extra_json
    # Selecting the column rather than the entity reads the row itself, never a
    # copy the session already holds.
    saved = (
        db.session.query(TabState.extra_json)
        .filter_by(id=tab_state_id)
        .with_for_update()
        .scalar()
    )
    try:
        existing = json.loads(saved or "{}")
    except (TypeError, ValueError):
        existing = {}
    if not isinstance(existing, dict):
        existing = {}
    return json.dumps({**existing, **incoming})


class TabStateView(BaseSupersetView):
    @has_access_api
    @expose("/", methods=("POST",))
    def post(self) -> FlaskResponse:
        try:
            query_editor = json.loads(request.form["queryEditor"])
            saved_query_id = _resolve_saved_query_id(query_editor.get("remoteId"))
            tab_state = TabState(
                user_id=get_user_id(),
                # This is for backward compatibility
                label=query_editor.get("name")
                or query_editor.get("title", __("Untitled Query")),
                active=True,
                database_id=query_editor["dbId"],
                catalog=query_editor.get("catalog"),
                schema=query_editor.get("schema"),
                sql=query_editor.get("sql", "SELECT ..."),
                query_limit=query_editor.get("queryLimit"),
                hide_left_bar=query_editor.get("hideLeftBar"),
                saved_query_id=saved_query_id,
                template_params=query_editor.get("templateParams"),
            )
            (
                db.session.query(TabState)
                .filter_by(user_id=get_user_id())
                .update({"active": False})
            )
            db.session.add(tab_state)
            db.session.commit()
            return json_success(json.dumps({"id": tab_state.id}))
        except Exception:  # pylint: disable=broad-except
            db.session.rollback()
            logger.exception("Unexpected error in %s", request.endpoint)
            return json_error_response(UNEXPECTED_ERROR_MESSAGE, 400)

    @has_access_api
    @expose("/<int:tab_state_id>", methods=("DELETE",))
    def delete(self, tab_state_id: int) -> FlaskResponse:
        try:
            tab_user_id = _get_tab_user_id(tab_state_id)
            if tab_user_id is None:
                return Response(status=404)
            if tab_user_id != get_user_id():
                return Response(status=403)

            db.session.query(TabState).filter(TabState.id == tab_state_id).delete(
                synchronize_session=False
            )
            db.session.query(TableSchema).filter(
                TableSchema.tab_state_id == tab_state_id
            ).delete(synchronize_session=False)
            db.session.commit()
            return json_success(json.dumps("OK"))
        except Exception:  # pylint: disable=broad-except
            db.session.rollback()
            logger.exception("Unexpected error in %s", request.endpoint)
            return json_error_response(UNEXPECTED_ERROR_MESSAGE, 400)

    @has_access_api
    @expose("/<int:tab_state_id>", methods=("GET",))
    def get(self, tab_state_id: int) -> FlaskResponse:
        try:
            tab_user_id = _get_tab_user_id(tab_state_id)
            if tab_user_id is None:
                return Response(status=404)
            if tab_user_id != get_user_id():
                return Response(status=403)

            tab_state = db.session.query(TabState).filter_by(id=tab_state_id).first()
            if tab_state is None:
                return Response(status=404)
            return json_success(
                json.dumps(tab_state.to_dict(), default=json.json_iso_dttm_ser)
            )
        except Exception:  # pylint: disable=broad-except
            logger.exception("Unexpected error in %s", request.endpoint)
            return json_error_response(UNEXPECTED_ERROR_MESSAGE, 400)

    @has_access_api
    @expose("<int:tab_state_id>/activate", methods=("POST",))
    def activate(self, tab_state_id: int) -> FlaskResponse:
        try:
            tab_user_id = _get_tab_user_id(tab_state_id)
            if tab_user_id is None:
                return Response(status=404)
            if tab_user_id != get_user_id():
                return Response(status=403)

            (
                db.session.query(TabState)
                .filter_by(user_id=get_user_id())
                .update({"active": TabState.id == tab_state_id})
            )
            db.session.commit()
            return json_success(json.dumps(tab_state_id))
        except Exception:  # pylint: disable=broad-except
            db.session.rollback()
            logger.exception("Unexpected error in %s", request.endpoint)
            return json_error_response(UNEXPECTED_ERROR_MESSAGE, 400)

    @has_access_api
    @expose("<int:tab_state_id>", methods=("PUT",))
    def put(self, tab_state_id: int) -> FlaskResponse:
        try:
            user_id = get_user_id()
            tab_user_id = _get_tab_user_id(tab_state_id)
            if tab_user_id is None:
                return Response(status=404)
            if tab_user_id != user_id:
                return Response(status=403)

            fields = {
                k: json.loads(v)
                for k, v in request.form.to_dict().items()
                if k in _TAB_STATE_PUT_FIELDS
            }
            # Drop latest_query_id only when it points at a query owned by a
            # different user; the caller's own and unowned queries are fine.
            if (latest_query_id := fields.get("latest_query_id")) is not None:
                owned_by_other = (
                    db.session.query(Query.id)
                    .filter(
                        Query.client_id == latest_query_id,
                        Query.user_id.isnot(None),
                        Query.user_id != user_id,
                    )
                    .first()
                )
                if owned_by_other:
                    del fields["latest_query_id"]
            if "extra_json" in fields:
                fields["extra_json"] = _merge_extra_json(
                    tab_state_id, fields["extra_json"]
                )
            db.session.query(TabState).filter_by(id=tab_state_id).update(fields)
            db.session.commit()
            return json_success(json.dumps(tab_state_id))
        except Exception:  # pylint: disable=broad-except
            db.session.rollback()
            logger.exception("Unexpected error in %s", request.endpoint)
            return json_error_response(UNEXPECTED_ERROR_MESSAGE, 400)

    @has_access_api
    @expose("<int:tab_state_id>/migrate_query", methods=("POST",))
    def migrate_query(self, tab_state_id: int) -> FlaskResponse:
        try:
            user_id = get_user_id()
            tab_user_id = _get_tab_user_id(tab_state_id)
            if tab_user_id is None:
                return Response(status=404)
            if tab_user_id != user_id:
                return Response(status=403)

            client_id = json.loads(request.form["queryId"])
            rebound = (
                db.session.query(Query)
                .filter(
                    Query.client_id == client_id,
                    or_(Query.user_id == user_id, Query.user_id.is_(None)),
                )
                .update({"sql_editor_id": tab_state_id})
            )
            if not rebound:
                # No query the caller may rebind matches this client_id, so
                # report the miss instead of a success the client would use to
                # update its own state.
                return Response(status=404)
            db.session.commit()
            return json_success(json.dumps(tab_state_id))
        except Exception:  # pylint: disable=broad-except
            db.session.rollback()
            logger.exception("Unexpected error in %s", request.endpoint)
            return json_error_response(UNEXPECTED_ERROR_MESSAGE, 400)

    @has_access_api
    @expose("<int:tab_state_id>/query/<client_id>", methods=("DELETE",))
    def delete_query(self, tab_state_id: int, client_id: str) -> FlaskResponse:
        try:
            tab_user_id = _get_tab_user_id(tab_state_id)
            if tab_user_id is None:
                return Response(status=404)
            if tab_user_id != get_user_id():
                return Response(status=403)

            # Before deleting the query, ensure it's not tied to any
            # active tab as the last query. If so, replace the query
            # with the latest one created in that tab
            tab_state_query = db.session.query(TabState).filter_by(
                id=tab_state_id, latest_query_id=client_id
            )
            if tab_state_query.count():
                query = (
                    db.session.query(Query)
                    .filter(
                        and_(
                            Query.client_id != client_id,
                            Query.user_id == get_user_id(),
                            Query.sql_editor_id == str(tab_state_id),
                        ),
                    )
                    .order_by(Query.id.desc())
                    .first()
                )
                tab_state_query.update(
                    {"latest_query_id": query.client_id if query else None}
                )

            db.session.query(Query).filter_by(
                client_id=client_id,
                user_id=get_user_id(),
                sql_editor_id=str(tab_state_id),
            ).delete(synchronize_session=False)
            db.session.commit()
            return json_success(json.dumps("OK"))
        except Exception:  # pylint: disable=broad-except
            db.session.rollback()
            logger.exception("Unexpected error in %s", request.endpoint)
            return json_error_response(UNEXPECTED_ERROR_MESSAGE, 400)


class TableSchemaView(BaseSupersetView):
    @has_access_api
    @expose("/", methods=("POST",))
    def post(self) -> FlaskResponse:
        try:
            table = json.loads(request.form["table"])
            tab_state_id = table["queryEditorId"]
            tab_user_id = _get_tab_user_id(tab_state_id)
            if tab_user_id is None or tab_user_id != get_user_id():
                return json_error_response(__("Forbidden"), status=403)

            # delete any existing table schema
            db.session.query(TableSchema).filter(
                TableSchema.tab_state_id == tab_state_id,
                TableSchema.database_id == table["dbId"],
                TableSchema.catalog == table.get("catalog"),
                TableSchema.schema == table["schema"],
                TableSchema.table == table["name"],
            ).delete(synchronize_session=False)

            table_schema = TableSchema(
                tab_state_id=tab_state_id,
                database_id=table["dbId"],
                catalog=table.get("catalog"),
                schema=table["schema"],
                table=table["name"],
                description=json.dumps(table),
                expanded=True,
            )
            db.session.add(table_schema)
            db.session.commit()
            return json_success(json.dumps({"id": table_schema.id}))
        except Exception:  # pylint: disable=broad-except
            db.session.rollback()
            logger.exception("Unexpected error in %s", request.endpoint)
            return json_error_response(UNEXPECTED_ERROR_MESSAGE, 400)

    @has_access_api
    @expose("/<int:table_schema_id>", methods=("DELETE",))
    def delete(self, table_schema_id: int) -> FlaskResponse:
        try:
            tab_state_id = (
                db.session.query(TableSchema.tab_state_id)
                .filter_by(id=table_schema_id)
                .scalar()
            )
            if tab_state_id is None:
                return json_error_response(__("Not found"), status=404)
            tab_user_id = _get_tab_user_id(tab_state_id)
            if tab_user_id is None or tab_user_id != get_user_id():
                return json_error_response(__("Forbidden"), status=403)
            db.session.query(TableSchema).filter_by(id=table_schema_id).delete(
                synchronize_session=False
            )
            db.session.commit()
            return json_success(json.dumps("OK"))
        except Exception:  # pylint: disable=broad-except
            db.session.rollback()
            logger.exception("Unexpected error in %s", request.endpoint)
            return json_error_response(UNEXPECTED_ERROR_MESSAGE, 400)

    @has_access_api
    @expose("/<int:table_schema_id>/expanded", methods=("POST",))
    def expanded(self, table_schema_id: int) -> FlaskResponse:
        try:
            tab_state_id = (
                db.session.query(TableSchema.tab_state_id)
                .filter_by(id=table_schema_id)
                .scalar()
            )
            if tab_state_id is None:
                return json_error_response(__("Not found"), status=404)
            tab_user_id = _get_tab_user_id(tab_state_id)
            if tab_user_id is None or tab_user_id != get_user_id():
                return json_error_response(__("Forbidden"), status=403)
            payload = json.loads(request.form["expanded"])
            db.session.query(TableSchema).filter_by(id=table_schema_id).update(
                {"expanded": payload}
            )
            db.session.commit()
            response = json.dumps({"id": table_schema_id, "expanded": payload})
            return json_success(response)
        except Exception:  # pylint: disable=broad-except
            db.session.rollback()
            logger.exception("Unexpected error in %s", request.endpoint)
            return json_error_response(UNEXPECTED_ERROR_MESSAGE, 400)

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

import copy
import logging
import re
import uuid
from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import marshmallow
import pytest
from flask import current_app, request
from flask.testing import FlaskClient
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session
from werkzeug.routing import Rule

from superset import security_manager
from superset.constants import PASSWORD_MASK
from superset.utils import json, log as log_module
from superset.utils.log import (
    AbstractEventLogger,
    collect_request_payload,
    DBEventLogger,
    get_logger_from_status,
    get_object_ids_from_view_args,
    StdOutEventLogger,
)


def test_log_from_status_exception() -> None:
    (func, log_level) = get_logger_from_status(500)
    assert func.__name__ == "exception"
    assert log_level == "exception"


def test_log_from_status_warning() -> None:
    (func, log_level) = get_logger_from_status(422)
    assert func.__name__ == "warning"
    assert log_level == "warning"


def test_log_from_status_info() -> None:
    (func, log_level) = get_logger_from_status(300)
    assert func.__name__ == "info"
    assert log_level == "info"


# Stand-ins for the models behind ``DashboardRestApi`` / ``ChartRestApi``
# ``datamodel``: the helper only inspects the class name, so no ORM is needed.
_Dashboard = type("Dashboard", (), {})
_Slice = type("Slice", (), {})
_Canvas = type("Canvas", (), {})
# A model that ``logs`` has no id column for.
_Database = type("Database", (), {})


def _view_for(model: type) -> SimpleNamespace:
    """Build the minimal REST API shape the event logger inspects."""
    return SimpleNamespace(datamodel=SimpleNamespace(obj=model))


@pytest.mark.parametrize(
    "model,view_args,expected",
    [
        (_Dashboard, {"pk": 42}, {"dashboard_id": 42}),
        (_Dashboard, {"pk": "42"}, {"dashboard_id": 42}),
        (_Dashboard, {"id_or_slug": "7"}, {"dashboard_id": 7}),
        (_Slice, {"pk": "3"}, {"slice_id": 3}),
        (_Slice, {"id_or_uuid": 3}, {"slice_id": 3}),
        # canvas routes identify themselves by pk, uuid or slug
        (_Canvas, {"pk": 11}, {"canvas_id": 11}),
        (_Canvas, {"id_or_uuid": "11"}, {"canvas_id": 11}),
        (_Canvas, {"uuid_str": "11"}, {"canvas_id": 11}),
        (_Dashboard, {"rison": [1, 2, 3]}, {"dashboard_ids": [1, 2, 3]}),
        (_Slice, {"rison": [5]}, {"slice_ids": [5]}),
        (_Canvas, {"rison": [4, 6]}, {"canvas_ids": [4, 6]}),
        # rison payloads that are not a list of ids (list endpoints, thumbnails)
        (_Dashboard, {"rison": {"columns": ["id"]}}, {}),
        (_Dashboard, {"rison": []}, {}),
        (_Dashboard, {"rison": [1, "a"]}, {}),
        # routes with no object identifier at all (create, import, list)
        (_Dashboard, {}, {}),
        # a route parameter takes precedence over a rison list
        (_Dashboard, {"pk": 9, "rison": [1, 2]}, {"dashboard_id": 9}),
        # models without a ``logs`` column never contribute ids
        (_Database, {"pk": 1}, {}),
        (_Database, {"rison": [1, 2]}, {}),
    ],
)
def test_get_object_ids_from_view_args(
    model: type, view_args: dict[str, Any], expected: dict[str, Any]
) -> None:
    assert get_object_ids_from_view_args(_view_for(model), view_args) == expected


def test_get_object_ids_from_view_args_without_datamodel() -> None:
    """Plain views and free functions decorated with the logger are ignored."""
    assert get_object_ids_from_view_args(None, {"pk": 1}) == {}
    assert get_object_ids_from_view_args(object(), {"pk": 1}) == {}


def test_get_object_ids_from_view_args_resolves_slug_and_uuid(
    session: Session,
) -> None:
    """Slug and UUID routes resolve to the integer id, even when archived."""
    from superset.models.core import FavStar  # noqa: F401
    from superset.models.dashboard import Dashboard

    Dashboard.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    dashboard = Dashboard(
        id=100,
        dashboard_title="audited",
        slug="audited-slug",
        uuid=uuid.uuid4(),
        deleted_at=datetime.now(timezone.utc),
    )
    session.add(dashboard)
    session.commit()

    view = _view_for(Dashboard)
    assert get_object_ids_from_view_args(view, {"id_or_slug": "audited-slug"}) == {
        "dashboard_id": 100
    }
    assert get_object_ids_from_view_args(view, {"uuid": str(dashboard.uuid)}) == {
        "dashboard_id": 100
    }
    assert get_object_ids_from_view_args(view, {"uuid_str": str(uuid.uuid4())}) == {}
    assert get_object_ids_from_view_args(view, {"id_or_slug": "missing"}) == {}


def test_collect_request_payload_ignores_non_dict_json_body(
    app_context: None,
) -> None:
    """A malformed JSON body (e.g. a list instead of an object) must not
    crash request-payload logging with a ``TypeError`` from ``dict.update``.

    Regression test: a client POSTing a JSON array
    body to an endpoint like ``DashboardRestApi.post`` previously blew up
    inside ``collect_request_payload`` before the request even reached
    payload validation, turning what should be a 400 into an unhandled 500.
    """
    with current_app.test_request_context(
        "/api/v1/dashboard/",
        method="POST",
        json=["not", "a", "dict"],
    ):
        payload = collect_request_payload()

    assert payload["path"] == "/api/v1/dashboard/"
    assert "not" not in payload


def test_collect_request_payload_with_dict_json_body(
    app_context: None,
) -> None:
    """Sanity check that the normal, well-formed case is unaffected."""
    with current_app.test_request_context(
        "/api/v1/dashboard/",
        method="POST",
        json={"dashboard_title": "my dashboard"},
    ):
        payload = collect_request_payload()

    assert payload["dashboard_title"] == "my dashboard"


def test_collect_request_payload_records_async_read_back_marker(
    app_context: None,
) -> None:
    """
    The async chart-data read-back sends ``async_read_back=true`` as a query
    arg. Query args are recorded on the event log row and in the curated
    payload, so the marker reaches the ``ChartDataRestApi.data`` row without any
    extra payload plumbing.
    """
    with current_app.test_request_context(
        "/api/v1/chart/data?async_read_back=true",
        method="POST",
        json={"queries": []},
    ):
        payload = collect_request_payload()

    assert payload["async_read_back"] == "true"
    assert DBEventLogger.curate_payload(payload) == {"async_read_back": "true"}


def test_log_this_with_context_derives_object_id_from_route(
    app_context: None, mocker: MockerFixture
) -> None:
    """``log_this_with_context`` fills ``dashboard_id`` from the route's pk."""
    mock_log = mocker.patch.object(DBEventLogger, "log")
    logger = DBEventLogger()

    class FakeDashboardRestApi:  # pylint: disable=too-few-public-methods
        datamodel = SimpleNamespace(obj=_Dashboard)

        @logger.log_this_with_context(action="DashboardRestApi.delete")
        def delete(self, pk: int) -> str:
            return f"deleted {pk}"

    with current_app.test_request_context("/api/v1/dashboard/42", method="DELETE"):
        assert FakeDashboardRestApi().delete(pk="42") == "deleted 42"

    payload = mock_log.call_args[1]
    assert payload["dashboard_id"] == 42
    # ``to_int`` turns a missing id into 0; the DB logger stores that as NULL.
    assert not payload["slice_id"]
    # ``canvas_id`` travels as a keyword argument rather than widening the
    # abstract ``log()`` signature, so it is passed even on a dashboard route.
    assert not payload["canvas_id"]
    assert payload["records"][0]["dashboard_id"] == 42
    assert payload["records"][0]["pk"] == "42"


def test_log_this_with_context_derives_object_id_despite_outer_decorator(
    app_context: None, mocker: MockerFixture
) -> None:
    """``DashboardRestApi.get`` sits behind ``with_dashboard``, which calls the
    logged view positionally (``f(self, dash)``) after resolving the id,
    leaving the logger's own ``kwargs`` empty. The id must still come from
    ``request.view_args``, with no ``add_extra_log_payload`` call in the view.
    """
    mock_log = mocker.patch.object(DBEventLogger, "log")
    logger = DBEventLogger()

    class FakeDashboardRestApi:  # pylint: disable=too-few-public-methods
        datamodel = SimpleNamespace(obj=_Dashboard)

        @logger.log_this_with_context(action="DashboardRestApi.get")
        def get(self, dash_id: int) -> str:
            return f"got {dash_id}"

    def with_dashboard(f: Any) -> Any:
        def wraps(self: Any, id_or_slug: str) -> Any:
            return f(self, int(id_or_slug))

        return wraps

    FakeDashboardRestApi.get = with_dashboard(FakeDashboardRestApi.get)  # type: ignore[method-assign]

    with current_app.test_request_context("/api/v1/dashboard/42", method="GET"):
        assert FakeDashboardRestApi().get("42") == "got 42"

    payload = mock_log.call_args[1]
    assert payload["dashboard_id"] == 42


def test_log_this_with_context_derives_canvas_id(
    app_context: None, mocker: MockerFixture
) -> None:
    """A canvas route fills ``canvas_id`` the way a dashboard route fills
    ``dashboard_id``, with no per-endpoint plumbing."""
    mock_log = mocker.patch.object(DBEventLogger, "log")
    logger = DBEventLogger()

    class FakeCanvasRestApi:  # pylint: disable=too-few-public-methods
        datamodel = SimpleNamespace(obj=_Canvas)

        @logger.log_this_with_context(action="CanvasRestApi.get_definition")
        def get_definition(self, id_or_uuid: str) -> str:
            return f"got {id_or_uuid}"

    with current_app.test_request_context("/api/v1/canvas/7/definition", method="GET"):
        assert FakeCanvasRestApi().get_definition(id_or_uuid="7") == "got 7"

    payload = mock_log.call_args[1]
    assert payload["canvas_id"] == 7
    assert not payload["dashboard_id"]
    assert not payload["slice_id"]


def test_log_accepts_a_logger_that_never_heard_of_canvas(
    app_context: None,
) -> None:
    """Back-compat guarantee for ``EVENT_LOGGER`` subclasses.

    ``canvas_id`` is passed as a keyword argument rather than added to the
    abstract ``log()`` signature, so a logger written before the column existed
    keeps working untouched. If this breaks, every downstream custom logger
    breaks on upgrade.
    """
    from superset.utils.log import AbstractEventLogger

    seen: list[dict[str, Any]] = []

    class LegacyEventLogger(AbstractEventLogger):
        # Deliberately declares no ``canvas_id`` parameter, exactly as a
        # third-party logger predating the column would not.
        def log(  # pylint: disable=too-many-arguments
            self,
            user_id: int | None,
            action: str,
            dashboard_id: int | None,
            duration_ms: int | None,
            slice_id: int | None,
            referrer: str | None,
            *args: Any,
            **kwargs: Any,
        ) -> None:
            seen.append({"action": action, "kwargs": kwargs})

    logger = LegacyEventLogger()

    class FakeCanvasRestApi:  # pylint: disable=too-few-public-methods
        datamodel = SimpleNamespace(obj=_Canvas)

        @logger.log_this_with_context(action="CanvasRestApi.put")
        def put(self, pk: int) -> str:
            return f"updated {pk}"

    with current_app.test_request_context("/api/v1/canvas/3", method="PUT"):
        assert FakeCanvasRestApi().put(pk="3") == "updated 3"

    assert len(seen) == 1
    assert seen[0]["action"] == "CanvasRestApi.put"
    # It lands in ``**kwargs``, which is why nothing had to change.
    assert seen[0]["kwargs"]["canvas_id"] == 3


def test_db_event_logger_labels_each_record_with_its_own_canvas(
    app_context: None, mocker: MockerFixture
) -> None:
    """A beacon batch names one ``canvas_id`` for the request, taken from its
    first event. A batch that spans a canvas switch carries the right id on
    each record, so the record's wins and the request's only fills a gap."""
    from superset import db

    saved = mocker.patch.object(db.session, "bulk_save_objects")
    mocker.patch.object(db.session, "commit")

    DBEventLogger().log(
        None,
        "canvas_edit_layout",
        None,
        None,
        None,
        None,
        records=[{"canvas_id": 4}, {"canvas_id": 9}, {"op": "place"}],
        canvas_id=4,
    )

    assert [log.canvas_id for log in saved.call_args.args[0]] == [4, 9, 4]


# --- Redaction of secrets before they reach an event logger ------------------
# Every secret below is an invented canary string.

_PRIMARY_CANARIES = {
    "password": "CANARY-pw-7f3a91",
    "uri_user": "CANARY-usertoken-5b20c4",
    "key": "CANARY-privkey-91de37",
    "key_pw": "CANARY-keypw-0a44b8",
    "connect_arg": "CANARY-connectarg-3e9d02",
    "query_input": "CANARY-querystr-8832fa",
    "at_slash_tail": "CANARY-atslash-d4f6c1",
    "at_qmark_tail": "CANARY-atqmark-6c08e5",
    "uri_query": "CANARY-uriquery-2d7b19",
    "arc_key": "CANARY-arckey-4a91d3",
    "dremio_token": "CANARY-dremiotoken-b7205e",
}

# One URI shape per case; the dict key names the canary that case adds.
_PRIMARY_URIS = {
    "password": "postgresql://someuser:{password}@db.invalid/app",
    "uri_user": "postgresql://{uri_user}@db.invalid/app",
    "at_slash_tail": "postgresql://someuser:abc@{at_slash_tail}/def@db.invalid:5432/app",
    "at_qmark_tail": "postgresql://someuser:abc@{at_qmark_tail}?x=1@db.invalid:5432/app",
    "uri_query": "postgresql://someuser@db.invalid/app?token={uri_query}",
    "arc_key": "arc+arrow://{arc_key}@arc.invalid:5000/app",
    "dremio_token": "dremio+pyodbc://{dremio_token}@dremio.invalid:31010/dremio",
}


def _database_body() -> dict[str, Any]:
    """A database dialog request body carrying the common canaries."""
    canaries = _PRIMARY_CANARIES
    return {
        "database_name": "invented-db",
        "engine": "postgresql",
        "sqlalchemy_uri": _PRIMARY_URIS["password"].format(**canaries),
        "parameters": {"password": canaries["password"]},
        "masked_encrypted_extra": json.dumps(
            {"credentials_info": {"private_key": canaries["key"]}}
        ),
        "ssh_tunnel": {
            "password": canaries["password"],
            "private_key": canaries["key"],
            "private_key_password": canaries["key_pw"],
        },
        "extra": json.dumps(
            {"engine_params": {"connect_args": {"password": canaries["connect_arg"]}}}
        ),
        "query_input": f"token={canaries['query_input']}",
    }


_COMMON_CANARY_KEYS = ("password", "key", "key_pw", "connect_arg", "query_input")


def _capture_rows(mocker: MockerFixture) -> list[Any]:
    """Collect the ``Log`` rows ``DBEventLogger`` would write, without a DB."""
    saved: list[Any] = []
    mocker.patch("superset.db.session.bulk_save_objects", side_effect=saved.extend)
    mocker.patch("superset.db.session.commit")
    return saved


def _persisted(rows: list[Any]) -> str:
    return "\n".join(row.json or "" for row in rows)


@pytest.mark.parametrize("uri_case", list(_PRIMARY_URIS))
def test_log_with_context_does_not_persist_database_secrets(
    app_context: None, mocker: MockerFixture, uri_case: str
) -> None:
    canaries = _PRIMARY_CANARIES
    body = {
        "sqlalchemy_uri": _PRIMARY_URIS[uri_case].format(**canaries),
        "parameters": {"password": canaries["password"]},
        "masked_encrypted_extra": json.dumps(
            {"credentials_info": {"private_key": canaries["key"]}}
        ),
        "ssh_tunnel": {
            "password": canaries["password"],
            "private_key": canaries["key"],
            "private_key_password": canaries["key_pw"],
        },
        "extra": json.dumps(
            {"engine_params": {"connect_args": {"password": canaries["connect_arg"]}}}
        ),
        "query_input": f"token={canaries['query_input']}",
    }
    # Every canary asserted below must really be in the request.
    sent = {canaries[uri_case]} | {
        canaries[k] for k in ("password", "key", "key_pw", "connect_arg", "query_input")
    }
    assert all(canary in json.dumps(body) for canary in sent)

    saved = _capture_rows(mocker)
    with current_app.test_request_context(
        "/api/v1/database/", method="POST", json=body
    ):
        DBEventLogger().log_with_context(
            action="test_connection_attempt", engine="postgresql"
        )
    persisted = _persisted(saved)
    leaked = sorted(canary for canary in sent if canary in persisted)
    assert not leaked, leaked


@pytest.mark.parametrize(
    "action",
    [
        "test_connection_attempt",
        "test_connection_success",
        "test_connection_error.DBAPIError",
        "db_creation_failed.Exception",
        "db_connection_failed.DatabaseInvalidError",
        "validation_error",
    ],
)
def test_log_with_context_in_request_command_events_carry_no_secrets(
    app_context: None, mocker: MockerFixture, action: str
) -> None:
    """Commands log ``action`` and ``engine`` from inside the request, so the
    request body is attached to those events unless the logger redacts it."""
    saved = _capture_rows(mocker)
    with current_app.test_request_context(
        "/api/v1/database/test_connection/", method="POST", json=_database_body()
    ):
        DBEventLogger().log_with_context(action=action, engine="postgresql")
    persisted = _persisted(saved)
    leaked = [
        c for k in _COMMON_CANARY_KEYS if (c := _PRIMARY_CANARIES[k]) in persisted
    ]
    assert not leaked, leaked


def test_log_with_context_redacts_payload_override(
    app_context: None, mocker: MockerFixture
) -> None:
    saved = _capture_rows(mocker)
    canaries = ["CANARY-override-pw-31aa", "CANARY-override-token-52bb"]
    canaries.append("CANARY-extra-payload-73cc")
    logger = DBEventLogger()
    with current_app.test_request_context("/api/v1/database/", method="POST"):
        logger.log_with_context(
            action="probe",
            password=canaries[0],
            extra_payload={"token": canaries[1]},
        )
        with logger.log_context(action="probe", best_effort=True) as add_payload:
            add_payload(client_secret=canaries[2])
    persisted = _persisted(saved)
    assert len(saved) == 2
    leaked = [canary for canary in canaries if canary in persisted]
    assert not leaked, leaked


def test_log_with_context_redacts_exploded_records(
    app_context: None, mocker: MockerFixture
) -> None:
    saved = _capture_rows(mocker)
    canaries = ["CANARY-explode-pw-11dd", "CANARY-explode-token-22ee"]
    events = [
        {"event_name": "first", "password": canaries[0]},
        {"event_name": "second", "nested": {"token": canaries[1]}},
    ]
    with current_app.test_request_context("/api/v1/log/", method="POST"):
        DBEventLogger().log_with_context(
            action="log",
            allow_explode=True,
            explode="events",
            events=json.dumps(events),
        )
    assert len(saved) == 2
    persisted = _persisted(saved)
    assert '"event_name": "first"' in persisted
    leaked = [canary for canary in canaries if canary in persisted]
    assert not leaked, leaked


def test_log_with_context_redacts_every_event_logger_sink(
    app_context: None, mocker: MockerFixture
) -> None:
    """Redaction happens before ``log`` so any logger implementation is covered,
    for ``records`` and for both curated outputs."""
    seen: dict[str, Any] = {}
    curated_payload_canary = "CANARY-sink-curated-payload-55aa"
    curated_form_data_canary = "CANARY-sink-curated-form-66bb"
    override_canary = "CANARY-sink-token-44ff"

    override: dict[str, Any] = {"token": override_canary}

    class CapturingEventLogger(AbstractEventLogger):
        def log(self, *args: Any, **kwargs: Any) -> None:
            seen.update(kwargs)

    mocker.patch.object(
        CapturingEventLogger,
        "curate_payload",
        return_value={"json": {"token": curated_payload_canary}, "force": True},
    )
    mocker.patch.object(
        CapturingEventLogger,
        "curate_form_data",
        return_value={
            "viz_type": [{"nested": {"password": curated_form_data_canary}}],
            "dashboardId": 3,
        },
    )
    with current_app.test_request_context(
        "/api/v1/database/", method="POST", json=_database_body()
    ):
        CapturingEventLogger().log_with_context(
            action="probe", log_to_statsd=False, **override
        )

    expected_canaries = {
        "records": [_PRIMARY_CANARIES[k] for k in _COMMON_CANARY_KEYS]
        + [override_canary],
        "curated_payload": [curated_payload_canary],
        "curated_form_data": [curated_form_data_canary],
    }
    for output, canaries in expected_canaries.items():
        dumped = json.dumps(seen[output], default=str)
        leaked = [canary for canary in canaries if canary in dumped]
        assert not leaked, (output, leaked)
    # non-secret curated values are kept
    assert seen["curated_payload"]["force"] is True
    assert seen["curated_form_data"]["dashboardId"] == 3


def test_log_with_context_redacts_import_form_without_opt_out(
    app_context: None, mocker: MockerFixture
) -> None:
    """Import form fields are masked even when a route does not opt out of
    request data."""
    fields = {
        "passwords": "CANARY-form-pw-1a",
        "ssh_tunnel_passwords": "CANARY-form-sshpw-2b",
        "ssh_tunnel_private_keys": "CANARY-form-sshkey-3c",
        "ssh_tunnel_private_key_passwords": "CANARY-form-sshkeypw-4d",
        "encrypted_extra_secrets": "CANARY-form-extra-5e",
    }
    form = {
        name: json.dumps({"databases/invented.yaml": canary})
        for name, canary in fields.items()
    }
    saved = _capture_rows(mocker)
    with current_app.test_request_context(
        "/api/v1/database/import/", method="POST", data=form
    ):
        DBEventLogger().log_with_context(action="probe", include_request_data=True)
    persisted = _persisted(saved)
    leaked = [canary for canary in fields.values() if canary in persisted]
    assert not leaked, leaked


def _deeply_nested(depth: int, leaf: Any) -> Any:
    """``depth`` levels of single-key dicts around ``leaf``."""
    node = leaf
    for _ in range(depth):
        node = {"level": node}
    return node


def test_log_with_context_masks_subtree_beyond_the_depth_limit(
    app_context: None, mocker: MockerFixture
) -> None:
    """A valid but very deep body is redacted by the depth limit, not by an
    exception, and what is logged carries no canary."""
    canary = "CANARY-deep-token-77cc"
    body = {
        "path": {"token": canary},
        "engine": {"password": canary},
        "nested": _deeply_nested(350, {"token": canary}),
    }
    saved = _capture_rows(mocker)
    warning = mocker.patch.object(log_module.logger, "warning")
    with current_app.test_request_context(
        "/api/v1/database/", method="POST", json=body
    ):
        DBEventLogger().log_with_context(action="probe")
    assert len(saved) == 1
    persisted = _persisted(saved)
    assert canary not in persisted
    assert not warning.called
    record = json.loads(saved[0].json)
    assert record["path"] == {"token": _M}
    assert record["engine"] == {"password": _M}


def test_log_with_context_fallback_survives_a_real_recursion_error(
    app_context: None, mocker: MockerFixture
) -> None:
    """With the depth limit out of the way a deep body raises a real
    ``RecursionError`` inside redaction; the fallback must not emit any of the
    request-derived values."""
    canary = "CANARY-recursion-token-88dd"
    mocker.patch.object(log_module, "_MAX_REDACTION_DEPTH", 10**6)
    redaction_errors: list[Exception] = []
    redact = log_module.redact_request_payload

    def recording_redact(value: Any) -> Any:
        try:
            return redact(value)
        except Exception as ex:  # pylint: disable=broad-except
            redaction_errors.append(ex)
            raise

    mocker.patch.object(log_module, "redact_request_payload", recording_redact)
    body = {
        "path": {"token": canary},
        "engine": {"password": canary},
        "database_id": {"secret": canary},
        "dashboard_id": [canary],
        "nested": _deeply_nested(700, {"token": canary}),
    }
    saved = _capture_rows(mocker)
    warning = mocker.patch.object(log_module.logger, "warning")
    with current_app.test_request_context(
        "/api/v1/database/", method="POST", json=body
    ):
        DBEventLogger().log_with_context(action="probe", object_ref="Invented.post")
    assert [type(error) for error in redaction_errors] == [RecursionError]
    assert warning.called  # the fallback ran
    assert len(saved) == 1
    assert canary not in _persisted(saved)
    assert json.loads(saved[0].json) == {
        "path": "/api/v1/database/",
        "object_ref": "Invented.post",
    }


@pytest.mark.parametrize(
    "body,expected",
    [
        # containers (and anything else under an identifier key) are dropped
        (
            {
                "path": {"token": "CANARY-fb-1"},
                "url_rule": ["CANARY-fb-2"],
                "object_ref": {"password": "CANARY-fb-3"},
                "dashboard_id": {"secret": "CANARY-fb-4"},
                "slice_id": ["CANARY-fb-5"],
                "database_id": {"token": "CANARY-fb-6"},
                "engine": {"password": "CANARY-fb-7"},
            },
            {"path": "/api/v1/database/", "object_ref": "Invented.post"},
        ),
        # valid scalar identifiers are kept
        (
            {"database_id": 7, "engine": "postgresql", "slice_id": 5},
            {
                "path": "/api/v1/database/",
                "object_ref": "Invented.post",
                "slice_id": 5,
                "database_id": 7,
                "engine": "postgresql",
            },
        ),
        # a numeric-string id is read as the integer it stands for
        (
            {"database_id": "7"},
            {
                "path": "/api/v1/database/",
                "object_ref": "Invented.post",
                "database_id": 7,
            },
        ),
        # scalars that are not plain identifiers are dropped
        (
            {
                "database_id": True,
                "engine": "CANARY fb 8 with spaces and punctuation!",
            },
            {"path": "/api/v1/database/", "object_ref": "Invented.post"},
        ),
    ],
)
def test_log_with_context_fallback_keeps_only_validated_identifiers(
    app_context: None, mocker: MockerFixture, body: dict[str, Any], expected: Any
) -> None:
    mocker.patch(
        "superset.utils.log.redact_request_payload", side_effect=RuntimeError("boom")
    )
    saved = _capture_rows(mocker)
    with current_app.test_request_context(
        "/api/v1/database/", method="POST", json=body
    ):
        DBEventLogger().log_with_context(action="probe", object_ref="Invented.post")
    assert len(saved) == 1
    assert json.loads(saved[0].json) == expected


@pytest.mark.parametrize("forced_fallback", [False, True])
def test_log_with_context_passes_no_request_derived_values_to_the_logger(
    app_context: None, mocker: MockerFixture, forced_fallback: bool
) -> None:
    """No positional or keyword argument handed to ``log`` carries a canary,
    on the normal path and when redaction is forced to fail."""
    canary = "CANARY-kwargs-token-99ee"
    if forced_fallback:
        mocker.patch(
            "superset.utils.log.redact_request_payload",
            side_effect=RuntimeError("boom"),
        )
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    class CapturingEventLogger(AbstractEventLogger):
        def log(self, *args: Any, **kwargs: Any) -> None:
            calls.append((args, kwargs))

    hostile = {
        "database_id": {"password": canary},
        "dashboard_id": {"token": canary},
        "slice_id": [{"secret": canary}],
        "path": {"password": canary},
        "object_ref": {"token": canary},
        "engine": {"password": canary},
        "database_name": "invented-db",
    }
    with current_app.test_request_context(
        "/api/v1/database/", method="POST", json=hostile
    ):
        CapturingEventLogger().log_with_context(action="probe", log_to_statsd=False)
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert canary not in json.dumps({"args": args, "kwargs": kwargs}, default=str)
    assert kwargs["database_id"] is None
    assert kwargs["dashboard_id"] == 0
    assert kwargs["slice_id"] == 0


# (request value, what a logger receives). The integer cases are also checked
# against the SQL Lab schema's integer field below.
_DATABASE_ID_CASES = [
    (7, 7),
    ("7", 7),
    (" 7 ", 7),
    ("+7", 7),
    ("-1", -1),
    (7.0, 7),
    ("7.0", None),
    ("abc", None),
    ("", None),
    (None, None),
    (True, None),
    (False, None),
    (3.5, 3),
    (-7.9, -7),
    (7.5, 7),
    ("00000000000000000007", 7),
    ("007", 7),
    ({"a": 1}, None),
    (["7"], None),
    (10**30, 10**30),
    ("1" + "0" * 30, 10**30),
    (2**63 - 1, 2**63 - 1),
    (2**63, 2**63),
    ("1_000", 1000),
    ("\u0667", 7),
    (float("nan"), None),
    (float("inf"), None),
]


@pytest.mark.parametrize("database_id,expected", _DATABASE_ID_CASES)
def test_log_with_context_validates_the_database_id_kwarg(
    app_context: None, mocker: MockerFixture, database_id: Any, expected: Any
) -> None:
    del mocker
    calls: list[dict[str, Any]] = []

    class CapturingEventLogger(AbstractEventLogger):
        def log(self, *args: Any, **kwargs: Any) -> None:
            calls.append(kwargs)

    with current_app.test_request_context(
        "/api/v1/database/", method="POST", json={"database_id": database_id}
    ):
        CapturingEventLogger().log_with_context(action="probe", log_to_statsd=False)
    assert calls[0]["database_id"] == expected
    assert type(calls[0]["database_id"]) is type(expected)  # no bool, no str


def test_log_with_context_database_id_kwarg_matches_the_sqllab_schema(
    app_context: None,
) -> None:
    """A value the SQL Lab payload schema reads as an integer reaches the logger as
    that same integer, and a value it rejects reaches the logger as ``None``."""
    from superset.sqllab.schemas import ExecutePayloadSchema

    field = ExecutePayloadSchema().fields["database_id"]
    for value, expected in _DATABASE_ID_CASES:
        try:
            command_value = field.deserialize(value)
        except marshmallow.ValidationError:
            assert expected is None, value
            continue
        assert expected == command_value, value
        assert _coerce(value) == command_value, value


def _coerce(value: Any) -> int | None:
    return log_module._coerce_database_id(value)  # pylint: disable=protected-access


@pytest.mark.parametrize(
    "object_ref,expected",
    [
        ({"password": "CANARY-ref-1"}, None),
        (["CANARY-ref-2"], None),
        ("CANARY ref 3 with spaces and punctuation!", None),
        ("Invented.put", "Invented.put"),
        ("Invented.<locals>.put", "Invented.<locals>.put"),
    ],
)
def test_log_with_context_fallback_validates_object_ref(
    app_context: None, mocker: MockerFixture, object_ref: Any, expected: Any
) -> None:
    mocker.patch(
        "superset.utils.log.redact_request_payload", side_effect=RuntimeError("boom")
    )
    saved = _capture_rows(mocker)
    with current_app.test_request_context("/api/v1/database/", method="POST"):
        DBEventLogger().log_with_context(action="probe", object_ref=object_ref)
    record = json.loads(saved[0].json)
    assert "CANARY" not in saved[0].json
    assert record.get("object_ref") == expected
    assert record["path"] == "/api/v1/database/"


def _wrapped(depth: int, leaf: Any) -> Any:
    """``leaf`` inside ``depth`` single-key dicts."""
    node = leaf
    for _ in range(depth):
        node = {"a": node}
    return node


def test_log_with_context_explode_batch_survives_parameters_at_the_depth_boundary(
    app_context: None, mocker: MockerFixture
) -> None:
    """A record holding ``parameters`` at the depth limit must not take the
    whole batch down with it, whatever the exact nesting."""
    limit = log_module._MAX_REDACTION_DEPTH  # pylint: disable=protected-access
    canary = "CANARY-batch-pw-aa11"
    saved = _capture_rows(mocker)
    warning = mocker.patch.object(log_module.logger, "warning")
    wraps = range(limit - 5, limit + 5)
    for wrap in wraps:
        events = [
            {
                "event_name": "first",
                "nested": _wrapped(
                    wrap,
                    {"parameters": {"host": "db.invalid", "password": canary}},
                ),
            },
            {
                "event_name": "second",
                "keep": "visible",
                "parameters": {"host": "db.invalid"},
            },
        ]
        with current_app.test_request_context("/api/v1/log/", method="POST"):
            DBEventLogger().log_with_context(
                action="log",
                allow_explode=True,
                explode="events",
                events=json.dumps(events),
            )
    assert not warning.called
    assert len(saved) == 2 * len(wraps)
    for first, second in zip(saved[0::2], saved[1::2], strict=True):
        assert json.loads(first.json)["event_name"] == "first"
        assert json.loads(second.json) == {
            "event_name": "second",
            "keep": "visible",
            "parameters": {"host": "db.invalid"},
        }
    assert canary not in _persisted(saved)


def test_log_with_context_opt_out_still_omits_request_body(
    app_context: None, mocker: MockerFixture
) -> None:
    saved = _capture_rows(mocker)
    with current_app.test_request_context(
        "/api/v1/database/import/", method="POST", json=_database_body()
    ):
        DBEventLogger().log_with_context(action="probe", include_request_data=False)
    record = json.loads(saved[0].json)
    assert record["path"] == "/api/v1/database/import/"
    assert "sqlalchemy_uri" not in record
    assert "parameters" not in record
    assert "database_name" not in record


def test_log_with_context_keeps_non_secret_fields(
    app_context: None, mocker: MockerFixture
) -> None:
    saved = _capture_rows(mocker)
    body = {
        "database_id": 3,
        "database_name": "invented-db",
        "engine": "postgresql",
        "dashboard_id": 4,
        "slice_id": 5,
        "password": "CANARY-keep-pw-6f",
    }
    with current_app.test_request_context(
        "/api/v1/database/3", method="PUT", json=body
    ):
        request.url_rule = Rule("/api/v1/database/<int:pk>")
        DBEventLogger().log_with_context(
            action="probe", object_ref="Invented.put", event_name="probe"
        )
    row = saved[0]
    record = json.loads(row.json)
    assert record["path"] == "/api/v1/database/3"
    assert record["url_rule"] == "/api/v1/database/<int:pk>"
    assert record["database_id"] == 3
    assert record["database_name"] == "invented-db"
    assert record["engine"] == "postgresql"
    assert record["object_ref"] == "Invented.put"
    assert record["dashboard_id"] == 4
    assert (row.dashboard_id, row.slice_id) == (4, 5)
    # ``LogDAO`` filters rows with this exact substring.
    assert '"event_name": "probe"' in row.json


def test_log_with_context_does_not_mutate_payload_override(
    app_context: None, mocker: MockerFixture
) -> None:
    _capture_rows(mocker)
    override: dict[str, Any] = {
        "password": "CANARY-mutate-pw-7a",
        "nested": {"token": "CANARY-mutate-token-8b"},
    }
    snapshot = copy.deepcopy(override)
    with current_app.test_request_context("/api/v1/database/", method="POST"):
        DBEventLogger().log_with_context(action="probe", **override)
    assert override == snapshot


def test_log_with_context_fails_closed_when_redaction_raises(
    app_context: None, mocker: MockerFixture
) -> None:
    mocker.patch(
        "superset.utils.log.redact_request_payload", side_effect=RuntimeError("boom")
    )
    saved = _capture_rows(mocker)
    with current_app.test_request_context(
        "/api/v1/database/", method="POST", json=_database_body()
    ):
        DBEventLogger().log_with_context(action="probe", engine="postgresql")
    persisted = _persisted(saved)
    assert "/api/v1/database/" in persisted
    leaked = [
        c for k in _COMMON_CANARY_KEYS if (c := _PRIMARY_CANARIES[k]) in persisted
    ]
    assert not leaked, leaked


def test_stdout_event_logger_prints_no_secret(
    app_context: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """What ``StdOutEventLogger`` prints has already been through redaction."""
    with current_app.test_request_context(
        "/api/v1/database/", method="POST", json=_database_body()
    ):
        StdOutEventLogger().log_with_context(action="probe", log_to_statsd=False)
    printed = capsys.readouterr().out
    assert "StdOutEventLogger" in printed
    assert "/api/v1/database/" in printed
    leaked = [c for k in _COMMON_CANARY_KEYS if (c := _PRIMARY_CANARIES[k]) in printed]
    assert not leaked, leaked


def test_redaction_mask_matches_password_mask() -> None:
    """The mask in logged records is the one the rest of Superset shows."""
    assert log_module.REDACTION_MASK == PASSWORD_MASK


_STDOUT_MARKER = "REVIEW-ONLY"


@pytest.mark.parametrize(
    "route,json_body,form,kept",
    [
        pytest.param(
            "/api/v1/database/",
            {
                "engine": "postgresql",
                "parameters": {"host": "db.invalid", "password": _STDOUT_MARKER},
            },
            None,
            "db.invalid",
            id="parameters_password",
        ),
        pytest.param(
            "/api/v1/chart/data",
            None,
            {"guest_token": f"eyJ.{_STDOUT_MARKER}.sig", "filename": "export.csv"},
            "export.csv",
            id="guest_token",
        ),
        pytest.param(
            "/api/v1/sqllab/execute/",
            {
                "database_id": 1,
                "sql": "SELECT 1",
                "templateParams": json.dumps(
                    {"password": _STDOUT_MARKER, "region": "eu"}
                ),
            },
            None,
            "SELECT 1",
            id="templateParams",
        ),
    ],
)
def test_stdout_event_logger_prints_no_marker(
    app_context: None,
    capsys: pytest.CaptureFixture[str],
    route: str,
    json_body: dict[str, Any] | None,
    form: dict[str, str] | None,
    kept: str,
) -> None:
    """The text ``StdOutEventLogger`` prints, which CodeQL treats as a log sink."""
    sent = json.dumps(json_body if json_body is not None else form)
    assert _STDOUT_MARKER in sent  # the request really carries the value
    with current_app.test_request_context(
        route, method="POST", json=json_body, data=form
    ):
        StdOutEventLogger().log_with_context(action="probe", log_to_statsd=False)
    printed = capsys.readouterr().out
    assert "StdOutEventLogger" in printed
    assert route in printed
    assert kept in printed  # non-secret fields are still logged
    assert _STDOUT_MARKER not in printed


_M = PASSWORD_MASK


@pytest.mark.parametrize(
    "uri,expected",
    [
        (None, None),
        ("", ""),
        (123, _M),
        ({}, _M),
        ([], _M),
        (
            "postgresql://someuser:pw@db.invalid:5432/app?sslmode=require&x=1",
            f"postgresql://{_M}:{_M}@db.invalid:5432/app?sslmode={_M}&x={_M}",
        ),
        ("postgresql://TOKEN@db.invalid/app", f"postgresql://{_M}@db.invalid/app"),
        ("postgresql://db.invalid/app", "postgresql://db.invalid/app"),
        ("sqlite://", "sqlite://"),
        ("sqlite:////tmp/x.db", "sqlite:////tmp/x.db"),
        ("bigquery://proj/", "bigquery://proj/"),
        (
            "postgresql+psycopg2://u:p@[::1]:5432/db",
            f"postgresql+psycopg2://{_M}:{_M}@[::1]:5432/db",
        ),
        ("postgresql://u:p%40ss@host/db", f"postgresql://{_M}:{_M}@host/db"),
        ("postgresql://someuser:abc@TAIL/def@db.invalid:5432/app", _M),
        ("postgresql://someuser:abc@TAIL?x=1@db.invalid/app", _M),
        ("postgresql://u:p@ss@host/db", _M),
        ("postgresql://u:pa/ss@host/db", _M),
        ("postgresql://u@host/db?email=a@b.c", _M),
        ("not a uri", _M),
    ],
)
def test_redact_uri(uri: Any, expected: Any) -> None:
    assert log_module._redact_uri(uri) == expected  # pylint: disable=protected-access


@pytest.mark.parametrize(
    "uri,expected",
    [
        ("arc://KEY@arc.invalid:5000/db", f"arc://{_M}@arc.invalid:5000/db"),
        (
            "arc+arrow://KEY@arc.invalid:5000/db",
            f"arc+arrow://{_M}@arc.invalid:5000/db",
        ),
        ("arc+json://KEY@arc.invalid/db", f"arc+json://{_M}@arc.invalid/db"),
        (
            "arc+arrow://KEY@arc.invalid:5000/db?x=1",
            f"arc+arrow://{_M}@arc.invalid:5000/db?x={_M}",
        ),
        (
            "dremio+pyodbc://KEY@dremio.invalid:31010/dremio",
            f"dremio+pyodbc://{_M}@dremio.invalid:31010/dremio",
        ),
        (
            "dremio+pyodbc://KEY@dremio.invalid:31010/dremio?x=1",
            f"dremio+pyodbc://{_M}@dremio.invalid:31010/dremio?x={_M}",
        ),
    ],
)
def test_redact_uri_masks_a_credential_held_in_the_username(
    uri: str, expected: str
) -> None:
    """Arc API keys and Dremio ODBC tokens are the URI username."""
    assert "KEY" not in log_module._redact_uri(uri)  # pylint: disable=protected-access
    assert log_module._redact_uri(uri) == expected  # pylint: disable=protected-access


@pytest.mark.parametrize(
    "uri",
    [
        # an unencoded "@" then "/" or "?" in the password, as the reviewer showed
        "postgresql://user:p@ss/word@host/db",
        "postgresql://user:p@ss?word@host/db",
        "postgresql://user:p@ss/wo?rd@host/db",
        # an empty password, with the "@" in the path or in the query
        "postgresql://user:@host/db/x@y",
        "postgresql://user:@host/db?x=a@b",
        "postgresql://user@host/db/x@y",
        "postgresql://host/db?x=a@b",
        # more than one "@" in the authority
        "postgresql://user:a@b@host/db",
        "postgresql://user:a@b@c@host/db",
    ],
)
def test_redact_uri_masks_an_ambiguous_at_sign_whole(uri: str) -> None:
    assert log_module._redact_uri(uri) == _M  # pylint: disable=protected-access


@pytest.mark.parametrize(
    "route",
    ["/api/v1/database/", "/api/v1/database/validate_parameters/"],
)
@pytest.mark.parametrize(
    "query_input",
    [
        "sslpassword=CANARY-qi-sslpw-61c2",
        "sslmode=require&sslpassword=CANARY-qi-sslpw-61c2",
        "?sslpassword=CANARY-qi-sslpw-61c2&x=1",
    ],
)
def test_log_with_context_does_not_persist_query_input_credentials(
    app_context: None, mocker: MockerFixture, route: str, query_input: str
) -> None:
    """``query_input`` repeats the Additional Parameters text."""
    body = {
        "engine": "postgresql",
        "parameters": {
            "host": "db.invalid",
            "query": {"sslpassword": "CANARY-qi-sslpw-61c2"},
        },
        "query_input": query_input,
    }
    saved = _capture_rows(mocker)
    with current_app.test_request_context(route, method="POST", json=body):
        DBEventLogger().log_with_context(action="probe", engine="postgresql")
    persisted = _persisted(saved)
    assert "CANARY-qi-sslpw-61c2" not in persisted
    assert route in persisted


def test_redact_request_payload_masks_sensitive_keys_at_any_depth() -> None:
    payload = {
        "path": "/api/v1/database/",
        "a": {"b": [{"Password": "CANARY-depth-1", "keep": "visible"}]},
        "TOKEN": "CANARY-depth-2",
        "client_secret": "CANARY-depth-3",
        "private_key": "CANARY-depth-4",
        "query_input": "token=CANARY-depth-5",
        # empty values hold nothing to hide and stay as they are
        "password": "",
        "token": None,
        "passwords": {},
        "secret": [],
    }
    assert log_module.redact_request_payload(payload) == {
        "path": "/api/v1/database/",
        "a": {"b": [{"Password": _M, "keep": "visible"}]},
        "TOKEN": _M,
        "client_secret": _M,
        "private_key": _M,
        "query_input": _M,
        "password": "",
        "token": None,
        "passwords": {},
        "secret": [],
    }

    # generic credential-like key names are masked too, in any letter case
    names = [
        "api_key",
        "apikey",
        "auth_token",
        "session_token",
        "bearer",
        "pwd",
        "passcode",
        "credentials",
        "secret_access_key",
        "aws_session_token",
        "sas_token",
        "private_key_pwd",
        "passwd",
        "authorization",
        "cookie",
        "draft_token",
    ]
    nested = {
        "outer": [{"keep": "visible", name: f"CANARY-name-{name}"} for name in names],
        "Api_Key": "CANARY-name-mixed-case",
    }
    assert log_module.redact_request_payload(nested) == {
        "outer": [{"keep": "visible", name: _M} for name in names],
        "Api_Key": _M,
    }
    assert log_module.redact_request_payload(
        {name.upper(): f"CANARY-name-{name}" for name in names}
    ) == {name.upper(): _M for name in names}


def test_redact_request_payload_masks_extra_connect_args_and_sensitive_keys() -> None:
    extra = json.dumps(
        {
            "engine_params": {
                "connect_args": {"password": "CANARY-extra-1", "sslmode": "x"}
            },
            "cost": 1,
            "client_secret": "CANARY-extra-2",
        }
    )
    redacted = log_module.redact_request_payload({"extra": extra, "id": 7})
    assert redacted["id"] == 7
    assert json.loads(redacted["extra"]) == {
        "engine_params": {"connect_args": {"password": _M, "sslmode": _M}},
        "cost": 1,
        "client_secret": _M,
    }
    # an ``extra`` that is already a dict is handled the same way
    as_dict = log_module.redact_request_payload(
        {"extra": {"engine_params": {"connect_args": {"token": "CANARY-extra-3"}}}}
    )
    assert as_dict["extra"] == {"engine_params": {"connect_args": {"token": _M}}}
    assert log_module.redact_request_payload({"extra": "not json"}) == {"extra": _M}


@pytest.mark.parametrize("key", ["encrypted_extra", "masked_encrypted_extra"])
def test_redact_request_payload_masks_encrypted_extra_leaves(key: str) -> None:
    value = {"a": {"private_key": "CANARY-enc-1", "project_id": "p"}, "b": ["x"]}
    expected = {"a": {"private_key": _M, "project_id": _M}, "b": [_M]}
    from_string = log_module.redact_request_payload({key: json.dumps(value)})
    assert json.loads(from_string[key]) == expected
    from_dict = log_module.redact_request_payload({key: value})
    assert from_dict[key] == expected
    assert log_module.redact_request_payload({key: "not json"}) == {key: _M}
    assert log_module.redact_request_payload({key: ""}) == {key: ""}
    # a JSON value that is not an object is masked whole, for every JSON field
    for field in ("extra", "encrypted_extra", "masked_encrypted_extra"):
        for non_object in ['["a", "b"]', "123", '"text"', "null", "true", ["a"], 5]:
            assert log_module.redact_request_payload({field: non_object}) == {field: _M}


def test_redact_request_payload_masks_parameters_and_query_input() -> None:
    redacted = log_module.redact_request_payload(
        {
            "parameters": {
                "username": "invented-user",
                "password": "CANARY-params-1",
                "host": "db.invalid",
                "port": "5432",
                "query": {"sslmode": "require", "token": "CANARY-params-2"},
            },
            "query_input": "sslmode=require&token=CANARY-params-2",
        }
    )
    assert redacted == {
        "parameters": {
            "username": _M,
            "password": _M,
            "host": "db.invalid",
            "port": "5432",
            "query": {"sslmode": _M, "token": _M},
        },
        "query_input": _M,
    }
    assert log_module.redact_request_payload(
        {"parameters": {"host": "db.invalid", "query": "a=CANARY-params-3"}}
    ) == {"parameters": {"host": "db.invalid", "query": _M}}


def test_redact_request_payload_masks_non_dict_parameters_whole() -> None:
    for value in ("username=u&password=CANARY-nd-1", ["u", "p"], 5, True):
        assert log_module.redact_request_payload({"parameters": value}) == {
            "parameters": _M
        }
    empty_values: tuple[Any, ...] = ({}, "", None)
    for empty in empty_values:
        assert log_module.redact_request_payload({"parameters": empty}) == {
            "parameters": empty
        }


@pytest.mark.parametrize(
    "name",
    [
        "aws_access_key_id",
        "aws_secret_access_key",
        "embedded_credentials",
        "oauth2_client_info",
        "credentials_info",
        "service_account_info",
        "access_token",
        "password",
    ],
)
def test_redact_request_payload_masks_engine_parameter_secrets(name: str) -> None:
    canary = f"CANARY-engine-{name}"
    # encrypted engine fields arrive as JSON strings
    value = json.dumps({"id": "client", "secret": canary})
    for payload in ({"parameters": {name: canary}}, {"parameters": {name: value}}):
        redacted = log_module.redact_request_payload(payload)
        assert redacted == {"parameters": {name: _M}}


_BOUNDARY_CANARY = "CANARY-boundary-5f5f"


def _is_json_object(value: Any) -> bool:
    """A JSON-string field that is still a JSON object, not a quoted mask."""
    return isinstance(value, str) and isinstance(json.loads(value), dict)


_BOUNDARY_FIELDS = {
    "parameters": (
        {
            "host": "db.invalid",
            "username": "invented-user",
            "password": _BOUNDARY_CANARY,
        },
        lambda value: value == {"host": "db.invalid", "username": _M, "password": _M},
    ),
    "extra": (
        json.dumps({"connect_args": {"password": _BOUNDARY_CANARY}, "cost": 1}),
        _is_json_object,
    ),
    "encrypted_extra": (
        json.dumps({"k": {"private_key": _BOUNDARY_CANARY}}),
        _is_json_object,
    ),
    "masked_encrypted_extra": (
        json.dumps({"k": _BOUNDARY_CANARY}),
        _is_json_object,
    ),
    "ssh_tunnel": (
        {"username": "tun", "password": _BOUNDARY_CANARY},
        lambda value: value == {"username": "tun", "password": _M},
    ),
}


@pytest.mark.parametrize("offset", [-1, 0, 1])
@pytest.mark.parametrize("field", list(_BOUNDARY_FIELDS))
def test_redact_request_payload_depth_boundary(field: str, offset: int) -> None:
    """Around the depth limit a field is either redacted as usual or masked whole,
    never an error and never a leak."""
    value, is_redacted = _BOUNDARY_FIELDS[field]
    wraps = log_module._MAX_REDACTION_DEPTH + offset  # pylint: disable=protected-access
    redacted = log_module.redact_request_payload(_wrapped(wraps, {field: value}))
    assert _BOUNDARY_CANARY not in json.dumps(redacted)

    node = redacted
    for _ in range(wraps):
        if node == _M:
            break
        node = node["a"]
    if node == _M:
        assert offset >= 0  # only past the limit is a whole subtree masked
    else:
        assert node[field] == _M or is_redacted(node[field])
    if offset < 0:
        assert node != _M
        if field in ("parameters", "ssh_tunnel"):
            # redacted in place, not masked whole, while within the limit
            assert is_redacted(node[field])


def test_redact_request_payload_does_not_mutate_input() -> None:
    payload = {
        "sqlalchemy_uri": "postgresql://someuser:CANARY-mut-1@db.invalid/app",
        "parameters": {"password": "CANARY-mut-2", "query": {"a": "CANARY-mut-3"}},
        "extra": json.dumps({"engine_params": {"connect_args": {"p": "CANARY-mut-4"}}}),
        "masked_encrypted_extra": {"k": ["CANARY-mut-5"]},
        "rows": [{"token": "CANARY-mut-6"}],
    }
    snapshot = copy.deepcopy(payload)
    log_module.redact_request_payload(payload)
    assert payload == snapshot


# Fields that match the secret heuristics below but carry no secret, with the
# reason. Empty means every heuristic match is treated as a secret.
_NOT_SECRET_FIELDS: dict[str, str] = {}

_NON_STRING_FIELD_TYPES = {"Boolean", "Integer", "Number", "Float", "Decimal"}
_SECRET_NAME_PATTERN = re.compile(
    r"pass(word|wd)?|secret|token|private[_-]?key|credential|api[_-]?key"
    r"|access[_-]?key|oauth|service[_-]?account|auth",
    re.IGNORECASE,
)


def _walk_schema_fields(
    schema: marshmallow.Schema,
    prefix: str = "",
    _active: frozenset[type] = frozenset(),
) -> Iterator[tuple[str, marshmallow.fields.Field]]:
    """Yield every field path, following ``Nested`` fields (also inside a ``List``)
    through the resolved ``Nested.schema``, so class, callable and string
    references are all walked."""
    if type(schema) in _active:
        return
    active = _active | {type(schema)}
    for name, field in schema.fields.items():
        yield f"{prefix}{name}", field
        target = field.inner if isinstance(field, marshmallow.fields.List) else field
        if isinstance(target, marshmallow.fields.Nested):
            yield from _walk_schema_fields(target.schema, f"{prefix}{name}.", active)


def _is_secret_bearing(
    path: str, field: marshmallow.fields.Field, *, in_parameters: bool
) -> bool:
    if type(field).__name__ in _NON_STRING_FIELD_TYPES:
        return False
    name = path.rsplit(".", maxsplit=1)[-1]
    return (
        type(field).__name__ == "EncryptedString"
        or bool(_SECRET_NAME_PATTERN.search(name))
        or (in_parameters and name == "username")
    )


def _secret_bearing_database_fields() -> dict[str, set[str]]:
    """Map each secret-bearing field path to the specs or schemas declaring it."""
    from superset.databases import schemas
    from superset.db_engine_specs import load_engine_specs

    candidates: dict[str, set[str]] = {}
    for spec in load_engine_specs():
        parameters_schema = getattr(spec, "parameters_schema", None)
        if parameters_schema is None:
            continue
        for path, field in _walk_schema_fields(parameters_schema):
            if _is_secret_bearing(path, field, in_parameters=True):
                candidates.setdefault(f"parameters.{path}", set()).add(spec.__name__)
    for schema_class in (
        schemas.DatabasePostSchema,
        schemas.DatabasePutSchema,
        schemas.DatabaseTestConnectionSchema,
        schemas.DatabaseValidateParametersSchema,
    ):
        for path, field in _walk_schema_fields(schema_class()):
            if _is_secret_bearing(path, field, in_parameters=False):
                candidates.setdefault(path, set()).add(schema_class.__name__)
    return candidates


def _unmasked_paths(paths: Iterable[str]) -> list[str]:
    """The paths whose canary survives ``redact_request_payload``."""
    unmasked = []
    for path in paths:
        canary = f"CANARY-spec-{path}"
        record: dict[str, Any] = {}
        node = record
        *parents, leaf = path.split(".")
        for parent in parents:
            node = node.setdefault(parent, {})
        node[leaf] = canary
        if canary in json.dumps(log_module.redact_request_payload(record)):
            unmasked.append(path)
    return unmasked


class _SecretBearingFixtureInner(marshmallow.Schema):
    password = marshmallow.fields.String()
    # secret by name, but not a key the redactor knows
    vendor_api_key = marshmallow.fields.String()


class _SecretBearingFixtureOuter(marshmallow.Schema):
    # a string reference, like ``DatabaseValidateParametersSchema.ssh_tunnel``
    inner = marshmallow.fields.Nested("_SecretBearingFixtureInner")


def test_secret_bearing_walker_finds_string_referenced_nested_fields(
    app_context: None,
) -> None:
    """Negative control for the walker: fields behind a string-referenced
    ``Nested`` are discovered, and an unmasked secret among them fails."""
    from superset.databases import schemas

    found = {
        path
        for path, field in _walk_schema_fields(_SecretBearingFixtureOuter())
        if _is_secret_bearing(path, field, in_parameters=False)
    }
    assert found == {"inner.password", "inner.vendor_api_key"}
    assert _unmasked_paths(sorted(found)) == ["inner.vendor_api_key"]
    walked = {
        path
        for path, _ in _walk_schema_fields(schemas.DatabaseValidateParametersSchema())
    }
    assert {"ssh_tunnel.password", "ssh_tunnel.private_key"} <= walked


def test_every_secret_bearing_database_field_is_masked(app_context: None) -> None:
    """Driven by the engine specs and the database request schemas, so a new
    secret-bearing field fails here until the redactor covers it."""
    candidates = _secret_bearing_database_fields()

    # a walker that finds nothing must not pass
    assert {
        "parameters.password",
        "parameters.aws_secret_access_key",
        "parameters.oauth2_client_info",
        "ssh_tunnel.private_key",
    } <= set(candidates)
    # ``DatabaseValidateParametersSchema`` references ``ssh_tunnel`` by name
    assert "DatabaseValidateParametersSchema" in candidates["ssh_tunnel.private_key"]
    # allowlist entries must still refer to a flagged field
    assert set(_NOT_SECRET_FIELDS) <= set(candidates)

    unmasked = _unmasked_paths(sorted(set(candidates) - set(_NOT_SECRET_FIELDS)))
    assert not unmasked, unmasked


# --- Request fields that hold JSON text or a secret under a plain name --------------

_MARKER = "REVIEW-ONLY"


def _logged_outputs(
    mocker: MockerFixture,
    route: str,
    *,
    json_body: dict[str, Any] | None = None,
    form: dict[str, str] | None = None,
    expect_route: bool = True,
    allow_explode: bool = False,
) -> tuple[str, str]:
    """
    What an event logger's ``log`` receives and what ``DBEventLogger`` persists for
    one request, each as text, so a test can look for a value in either.
    """
    sent = json.dumps(json_body) if json_body is not None else json.dumps(form)
    assert _MARKER in sent  # the request really carries the value looked for
    seen: dict[str, Any] = {}

    class CapturingEventLogger(AbstractEventLogger):
        def log(self, *args: Any, **kwargs: Any) -> None:
            seen.update(kwargs)

    saved = _capture_rows(mocker)
    for logger_class in (CapturingEventLogger, DBEventLogger):
        with current_app.test_request_context(
            route, method="POST", json=json_body, data=form
        ):
            logger_class().log_with_context(
                action="probe", log_to_statsd=False, allow_explode=allow_explode
            )
    received = json.dumps(seen, default=str)
    persisted = _persisted(saved)
    if expect_route:
        assert route in received
        assert route in persisted
    return received, persisted


@pytest.mark.parametrize("field", ["engine_params", "metadata_params"])
@pytest.mark.parametrize(
    "text",
    [
        # unfinished text, as the Engine Parameters box keeps it mid-edit
        '{"connect_args":{"password":"REVIEW-ONLY"}',
        "not json REVIEW-ONLY",
        '["REVIEW-ONLY"]',
    ],
)
def test_log_with_context_masks_unparseable_json_text_in_extra(
    app_context: None, mocker: MockerFixture, field: str, text: str
) -> None:
    body = {"engine": "postgresql", "extra": json.dumps({field: text})}
    received, persisted = _logged_outputs(mocker, "/api/v1/database/", json_body=body)
    assert _MARKER not in received
    assert _MARKER not in persisted


@pytest.mark.parametrize("field", ["engine_params", "metadata_params"])
def test_log_with_context_redacts_json_text_in_extra_structurally(
    app_context: None, mocker: MockerFixture, field: str
) -> None:
    text = json.dumps({"connect_args": {"password": _MARKER}, "pool_size": 5})
    body = {"engine": "postgresql", "extra": json.dumps({field: text})}
    received, persisted = _logged_outputs(mocker, "/api/v1/database/", json_body=body)
    for output in (received, persisted):
        assert _MARKER not in output
        assert "pool_size" in output


def test_redact_request_payload_masks_json_text_fields_in_extra() -> None:
    unfinished = '{"connect_args":{"password":"REVIEW-ONLY"}'
    for field in ("engine_params", "metadata_params"):
        redacted = log_module.redact_request_payload(
            {"extra": json.dumps({field: unfinished, "cost_estimate_enabled": True})}
        )
        assert json.loads(redacted["extra"]) == {
            field: _M,
            "cost_estimate_enabled": True,
        }
    # an object keeps its shape, with the secrets inside it masked
    assert log_module.redact_request_payload(
        {"extra": json.dumps({"engine_params": {"connect_args": {"password": "x"}}})}
    ) == {"extra": json.dumps({"engine_params": {"connect_args": {"password": _M}}})}
    # an empty value holds nothing to hide
    assert json.loads(
        log_module.redact_request_payload({"extra": json.dumps({"engine_params": ""})})[
            "extra"
        ]
    ) == {"engine_params": ""}


def test_redact_request_payload_masks_guest_token() -> None:
    redacted = log_module.redact_request_payload(
        {"guest_token": _MARKER, "nested": {"Guest_Token": _MARKER}, "filename": "x"}
    )
    assert redacted == {
        "guest_token": _M,
        "nested": {"Guest_Token": _M},
        "filename": "x",
    }
    assert log_module.redact_request_payload({"guest_token": ""}) == {"guest_token": ""}


@pytest.mark.parametrize(
    "form_extra",
    [
        {"form_data": json.dumps({"datasource": "1__table", "viz_type": "table"})},
        {"client_id": "abc123"},
    ],
)
def test_log_with_context_does_not_persist_a_guest_token_from_an_export_form(
    app_context: None, mocker: MockerFixture, form_extra: dict[str, str]
) -> None:
    """The embedded chart export posts ``guest_token`` as a form field."""
    form = {
        "guest_token": f"eyJ.{_MARKER}.sig",
        "filename": "export.csv",
        "expected_rows": "10",
        **form_extra,
    }
    received, persisted = _logged_outputs(mocker, "/api/v1/chart/data", form=form)
    assert _MARKER not in received
    assert _MARKER not in persisted
    assert "export.csv" in received


@pytest.mark.parametrize(
    "route,field",
    [
        ("/api/v1/sqllab/execute/", "templateParams"),
        ("/api/v1/sqllab/format_sql/", "template_params"),
    ],
)
@pytest.mark.parametrize(
    "text",
    [
        json.dumps({"password": _MARKER, "region": "eu"}),
        json.dumps({"nested": {"api_key": _MARKER}, "region": "eu"}),
        '{"password":"REVIEW-ONLY"',  # unfinished: masked whole
    ],
)
def test_log_with_context_masks_sql_lab_template_params(
    app_context: None, mocker: MockerFixture, route: str, field: str, text: str
) -> None:
    body = {"database_id": 1, "sql": "SELECT 1", field: text}
    received, persisted = _logged_outputs(mocker, route, json_body=body)
    assert _MARKER not in received
    assert _MARKER not in persisted


def test_redact_request_payload_redacts_template_params_like_json_fields() -> None:
    for field in ("templateParams", "template_params"):
        redacted = log_module.redact_request_payload(
            {
                field: json.dumps({"password": _MARKER, "region": "eu"}),
                "sql": "SELECT 1",
            }
        )
        assert json.loads(redacted[field]) == {"password": _M, "region": "eu"}
        assert redacted["sql"] == "SELECT 1"
        # a value that does not parse, or is not an object, is masked whole
        for bad in ('{"password":"x"', "[1, 2]", "text", 5):
            assert log_module.redact_request_payload({field: bad}) == {field: _M}
        for empty in ("", None):
            assert log_module.redact_request_payload({field: empty}) == {field: empty}


@pytest.mark.parametrize(
    "events",
    [
        '[{"password":"REVIEW-ONLY"}',  # truncated
        '{"password":"REVIEW-ONLY"}',  # an object, not a list of events
        '["REVIEW-ONLY"]',  # a list of non-objects
        "REVIEW-ONLY",  # not JSON
    ],
)
def test_log_with_context_drops_an_undecodable_event_batch(
    app_context: None, mocker: MockerFixture, events: str
) -> None:
    form = {"explode": "events", "events": events, "source": "spa"}
    received, persisted = _logged_outputs(
        mocker, "/api/v1/log/", form=form, allow_explode=True
    )
    assert _MARKER not in received
    assert _MARKER not in persisted
    assert '"events"' not in received


def test_log_with_context_still_explodes_a_valid_event_batch(
    app_context: None, mocker: MockerFixture
) -> None:
    events = json.dumps(
        [
            {"event_name": "mount", "ts": 1, "password": _MARKER},
            {"event_name": "click", "ts": 2},
        ]
    )
    form = {"explode": "events", "events": events}
    received, persisted = _logged_outputs(
        mocker, "/api/v1/log/", form=form, expect_route=False, allow_explode=True
    )
    assert _MARKER not in received
    assert _MARKER not in persisted
    assert "mount" in persisted
    assert "click" in persisted


def test_log_with_context_keeps_an_empty_event_batch_empty(
    app_context: None,
) -> None:
    seen: dict[str, Any] = {}

    class CapturingEventLogger(AbstractEventLogger):
        def log(self, *args: Any, **kwargs: Any) -> None:
            seen.update(kwargs)

    with current_app.test_request_context(
        "/api/v1/log/", method="POST", data={"explode": "events", "events": "[]"}
    ):
        CapturingEventLogger().log_with_context(
            action="probe", log_to_statsd=False, allow_explode=True
        )
    assert seen["records"] == []


@pytest.mark.parametrize(
    "field",
    [
        "extra",
        "encrypted_extra",
        "masked_encrypted_extra",
        "engine_params",
        "metadata_params",
        "templateParams",
        "template_params",
    ],
)
def test_redact_request_payload_keeps_the_type_of_a_json_field(field: str) -> None:
    """An object stays an object and text stays text, with the secrets masked."""
    value = {"region": "eu", "password": "REVIEW-ONLY"}
    as_object = log_module.redact_request_payload({field: value})[field]
    assert isinstance(as_object, dict)
    assert "REVIEW-ONLY" not in json.dumps(as_object)
    as_text = log_module.redact_request_payload({field: json.dumps(value)})[field]
    assert isinstance(as_text, str)
    assert "REVIEW-ONLY" not in as_text
    assert json.loads(as_text).keys() == as_object.keys()


@pytest.mark.parametrize(
    "database_id,command_value",
    [
        ("00000000000000000007", 7),
        (7.5, 7),
        (" 7 ", 7),
        ("1_000", 1000),
        (2**63, 2**63),
        (7, 7),
        ("7.0", None),
        ("abc", None),
        (True, None),
    ],
)
def test_sql_lab_estimate_logs_the_database_id_the_command_receives(
    mocker: MockerFixture,
    client: FlaskClient,
    full_api_access: None,
    database_id: Any,
    command_value: int | None,
) -> None:
    """``POST /api/v1/sqllab/estimate/`` hands the command the id its schema reads,
    and the event logger the same one, or ``None`` when the schema rejects it."""
    event_log = mocker.patch("superset.utils.log.DBEventLogger.log")
    command = mocker.patch("superset.sqllab.api.QueryEstimationCommand")
    command.return_value.run.return_value = {}

    client.post(
        "/api/v1/sqllab/estimate/", json={"database_id": database_id, "sql": "SELECT 1"}
    )

    received = command.call_args.args[0]["database_id"] if command.called else None
    assert received == command_value
    logged = event_log.call_args.kwargs["database_id"]
    assert logged == received
    assert logged is None or type(logged) is int


def test_report_update_logs_extra_as_an_object(
    mocker: MockerFixture, client: FlaskClient, full_api_access: None
) -> None:
    """``PUT /api/v1/report/<id>`` sends ``extra`` as an object, which is logged as an
    object with its secrets masked, not as a JSON string."""
    event_log = mocker.patch("superset.utils.log.DBEventLogger.log")
    command = mocker.patch("superset.reports.api.UpdateReportScheduleCommand")
    command.return_value.run.return_value.id = 7

    response = client.put(
        "/api/v1/report/7",
        json={"extra": {"dashboard": {"anchor": "TOP"}, "password": "REVIEW-ONLY"}},
    )

    assert response.status_code == 200, response.json
    records = event_log.call_args.kwargs["records"]
    assert records[0]["extra"] == {"dashboard": {"anchor": "TOP"}, "password": _M}


def _logged_everywhere(
    mocker: MockerFixture,
    capsys: pytest.CaptureFixture[str],
    route: str,
    *,
    json_body: dict[str, Any] | None = None,
    form: dict[str, str] | None = None,
    expect_route: bool = True,
    allow_explode: bool = False,
) -> tuple[str, str, str]:
    """What ``log`` receives, what ``DBEventLogger`` persists and what
    ``StdOutEventLogger`` prints for one request."""
    received, persisted = _logged_outputs(
        mocker,
        route,
        json_body=json_body,
        form=form,
        expect_route=expect_route,
        allow_explode=allow_explode,
    )
    capsys.readouterr()
    with current_app.test_request_context(
        route, method="POST", json=json_body, data=form
    ):
        StdOutEventLogger().log_with_context(
            action="probe", log_to_statsd=False, allow_explode=allow_explode
        )
    return received, persisted, capsys.readouterr().out


@pytest.mark.parametrize(
    "body",
    [
        # a native list under a field that is not a batch field
        {"explode": "credentials", "credentials": [{"value": _MARKER}]},
        # a batch field that is not on the list of approved ones
        {"explode": "records", "records": json.dumps([{"password": _MARKER}])},
        # a selector that names a field the request does not have
        {"explode": "event", "events": json.dumps([{"password": _MARKER}])},
        # a selector that names a sensitive key
        {"explode": "token", "token": [{"value": _MARKER}]},
        # a selector that names a field the curated arguments carry
        {"explode": "json", "json": json.dumps([{"value": _MARKER}])},
        # a selector that is not a name
        {"explode": ["events"], "events": json.dumps([{"password": _MARKER}])},
        {"explode": {"password": _MARKER}},
    ],
)
def test_log_with_context_logs_only_identifiers_for_an_invalid_explode_selector(
    app_context: None,
    mocker: MockerFixture,
    capsys: pytest.CaptureFixture[str],
    body: dict[str, Any],
) -> None:
    received, persisted, printed = _logged_everywhere(
        mocker,
        capsys,
        "/api/v1/log/",
        json_body=body,
        expect_route=False,
        allow_explode=True,
    )
    for output in (received, persisted, printed):
        assert _MARKER not in output
    for output in (received, persisted, printed):
        assert "/api/v1/log/" in output  # the identifiers are still logged


def test_log_with_context_explodes_only_the_events_field(
    app_context: None,
    mocker: MockerFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    events = json.dumps(
        [
            {"event_name": "mount", "ts": 1, "password": _MARKER},
            {"event_name": "click", "ts": 2},
        ]
    )
    received, persisted, printed = _logged_everywhere(
        mocker,
        capsys,
        "/api/v1/log/",
        form={"explode": "events", "events": events},
        expect_route=False,
        allow_explode=True,
    )
    for output in (received, persisted, printed):
        assert _MARKER not in output
        assert "mount" in output
        assert "click" in output


class _CurateEventsLogger(AbstractEventLogger):
    """A logger that curates the batch field, and keeps what ``log`` receives."""

    curated_payload_params = {"events", "explode", "force"}

    def __init__(self) -> None:
        super().__init__()
        self.seen: dict[str, Any] = {}

    def log(self, *args: Any, **kwargs: Any) -> None:
        self.seen.update(kwargs)


@pytest.mark.parametrize(
    "overrides",
    [
        # a truncated batch
        {"explode": "events", "events": '[{"password":"REVIEW-ONLY"}'},
        # a batch that is not a list of objects
        {"explode": "events", "events": '{"password":"REVIEW-ONLY"}'},
        # a selector that names a missing field
        {"explode": "event", "events": '[{"password":"REVIEW-ONLY"}]'},
        # a valid batch, which is the records and so is not repeated in curated output
        {"explode": "events", "events": '[{"event_name":"a","note":"REVIEW-ONLY"}]'},
    ],
)
def test_log_with_context_keeps_a_batch_out_of_curated_output(
    app_context: None, overrides: dict[str, Any]
) -> None:
    """The decision about a batch is made once, so a logger that curates the batch
    field gets neither a rejected batch nor the raw text of an accepted one."""
    logger = _CurateEventsLogger()
    with current_app.test_request_context("/api/v1/log/", method="POST"):
        logger.log_with_context(
            action="probe", log_to_statsd=False, allow_explode=True, **overrides
        )
    assert _MARKER in json.dumps(overrides)
    curated = logger.seen["curated_payload"]
    assert "events" not in curated
    assert _MARKER not in json.dumps(curated, default=str)
    if "note" not in overrides["events"]:  # a rejected batch is logged nowhere
        assert _MARKER not in json.dumps(logger.seen, default=str)


@pytest.mark.parametrize(
    "events,expected",
    [
        (
            json.dumps(
                [{"event_name": "a", "password": _MARKER}, {"event_name": "b"}]
            ).encode(),
            2,
        ),
        (
            bytearray(json.dumps([{"event_name": "a"}, {"event_name": "b"}]), "utf-8"),
            2,
        ),
        (b"[]", 0),
        # not UTF-8, or not a batch: rejected, so only the identifiers are logged
        (b"\xff" + json.dumps([{"password": _MARKER}]).encode(), 1),
        (b'{"password": "REVIEW-ONLY"}', 1),
        (b'[{"password": "REVIEW-ONLY"', 1),
    ],
)
def test_log_with_context_explodes_a_bytes_batch(
    app_context: None, events: bytes | bytearray, expected: int
) -> None:
    logger = _CurateEventsLogger()
    with current_app.test_request_context("/api/v1/log/", method="POST"):
        logger.log_with_context(
            action="probe",
            log_to_statsd=False,
            allow_explode=True,
            explode="events",
            events=events,
        )
    records = logger.seen["records"]
    assert len(records) == expected
    assert _MARKER not in json.dumps(logger.seen, default=str)
    if expected == 1 and b"event_name" not in bytes(events):
        assert records[0].keys() <= {"path", "url_rule", "object_ref", "engine"}


_EVENTS_TEXT = json.dumps([{"event_name": "mount", "password": _MARKER}])


@pytest.mark.parametrize("selector", [None, ""])
def test_log_with_context_treats_a_present_empty_explode_selector_as_invalid(
    app_context: None,
    mocker: MockerFixture,
    capsys: pytest.CaptureFixture[str],
    selector: str | None,
) -> None:
    """An ``explode`` key that is present but is not ``events``, ``null`` and ``""``
    included, is an invalid selector, not a missing one."""
    body = {"explode": selector, "events": _EVENTS_TEXT, "source": "spa"}
    received, persisted, printed = _logged_everywhere(
        mocker,
        capsys,
        "/api/v1/log/",
        json_body=body,
        expect_route=False,
        allow_explode=True,
    )
    for output in (received, persisted, printed):
        assert _MARKER not in output
    for output in (received, persisted, printed):
        assert "/api/v1/log/" in output  # the identifiers are still logged
        assert "spa" not in output  # and nothing else of the payload is


def test_log_with_context_masks_an_events_field_that_is_not_exploded(
    app_context: None,
    mocker: MockerFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """With no ``explode`` key the payload is logged, and ``events`` is redacted
    like the other JSON-text fields."""
    body = {"events": _EVENTS_TEXT, "source": "spa"}
    received, persisted, printed = _logged_everywhere(
        mocker, capsys, "/api/v1/log/", json_body=body
    )
    for output in (received, persisted, printed):
        assert _MARKER not in output
        assert "mount" in output  # the structure is kept
        assert "spa" in output


def test_log_with_context_keeps_a_payload_without_events_or_explode(
    app_context: None,
    mocker: MockerFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    body = {"source": "spa", "note": _MARKER}
    received, persisted, printed = _logged_everywhere(
        mocker, capsys, "/api/v1/log/", json_body=body
    )
    for output in (received, persisted, printed):
        assert "spa" in output
        assert _MARKER in output  # an ordinary key name is not masked


def test_log_with_context_masks_events_in_curated_output_without_explode(
    app_context: None,
) -> None:
    logger = _CurateEventsLogger()
    with current_app.test_request_context("/api/v1/log/", method="POST"):
        logger.log_with_context(
            action="probe", log_to_statsd=False, events=_EVENTS_TEXT, force=True
        )
    assert logger.seen["curated_payload"]["force"] is True
    assert "events" in logger.seen["curated_payload"]
    assert _MARKER not in json.dumps(logger.seen, default=str)


def test_redact_request_payload_redacts_the_events_field() -> None:
    redact = log_module.redact_request_payload
    batch = [{"event_name": "mount", "password": _MARKER}, {"event_name": "click"}]
    expected = [{"event_name": "mount", "password": _M}, {"event_name": "click"}]
    # text stays text, a list stays a list, an object stays an object
    assert json.loads(redact({"events": json.dumps(batch)})["events"]) == expected
    assert redact({"events": batch})["events"] == expected
    assert redact({"events": {"password": _MARKER}})["events"] == {"password": _M}
    as_bytes = redact({"events": json.dumps(batch).encode()})["events"]
    assert isinstance(as_bytes, str)
    assert json.loads(as_bytes) == expected
    # what is not a list of objects, or an object, is masked whole
    for bad in (
        '[{"password":"REVIEW-ONLY"}',
        '["REVIEW-ONLY"]',
        ["REVIEW-ONLY"],
        '"REVIEW-ONLY"',
        "REVIEW-ONLY",
        5,
        b"\xff[]",
    ):
        assert redact({"events": bad}) == {"events": _M}
    empty_values: tuple[Any, ...] = ("", None, [], {})
    for empty in empty_values:
        assert redact({"events": empty}) == {"events": empty}


_JSON_TEXT_FIELD_NAMES = [
    "templateParams",
    "template_params",
    "engine_params",
    "metadata_params",
]


@pytest.mark.parametrize(
    "route,body",
    [
        pytest.param(
            "/api/v1/sqllab/execute/",
            {"database_id": 1, "sql": "SELECT 1", "templateParams": [_MARKER]},
            id="templateParams",
        ),
        pytest.param(
            "/api/v1/sqllab/format_sql/",
            {"sql": "SELECT 1", "template_params": [_MARKER, "x"]},
            id="template_params",
        ),
        pytest.param(
            "/api/v1/database/",
            {"engine": "postgresql", "extra": json.dumps({"engine_params": [_MARKER]})},
            id="engine_params_in_extra_text",
        ),
        pytest.param(
            "/api/v1/database/",
            {"engine": "postgresql", "extra": {"metadata_params": [_MARKER, "x"]}},
            id="metadata_params_in_extra_object",
        ),
    ],
)
def test_log_with_context_masks_a_native_list_in_json_text_fields(
    app_context: None,
    mocker: MockerFixture,
    capsys: pytest.CaptureFixture[str],
    route: str,
    body: dict[str, Any],
) -> None:
    """A native list holds no key to redact by, so it is masked whole, as text that
    does not parse to an object is."""
    received, persisted, printed = _logged_everywhere(
        mocker, capsys, route, json_body=body
    )
    for output in (received, persisted, printed):
        assert _MARKER not in output


@pytest.mark.parametrize("field", _JSON_TEXT_FIELD_NAMES)
def test_log_with_context_masks_a_native_tuple_in_json_text_fields(
    app_context: None, mocker: MockerFixture, field: str
) -> None:
    seen: dict[str, Any] = {}

    class CapturingEventLogger(AbstractEventLogger):
        def log(self, *args: Any, **kwargs: Any) -> None:
            seen.update(kwargs)

    overrides: dict[str, Any] = {field: (_MARKER, "x")}
    saved = _capture_rows(mocker)
    for logger_class in (CapturingEventLogger, DBEventLogger):
        with current_app.test_request_context("/api/v1/probe/", method="POST"):
            logger_class().log_with_context(
                action="probe", log_to_statsd=False, **overrides
            )
    assert _MARKER not in json.dumps(seen, default=str)
    assert _MARKER not in _persisted(saved)


@pytest.mark.parametrize("field", _JSON_TEXT_FIELD_NAMES)
def test_redact_request_payload_masks_a_native_list_or_tuple_in_json_text_fields(
    field: str,
) -> None:
    redact = log_module.redact_request_payload
    for container in ([_MARKER], (_MARKER,), [_MARKER, {"password": "x"}], ["a", "b"]):
        assert redact({field: container}) == {field: _M}
    # a list inside the object of another field is a different case, and an empty
    # container holds nothing to hide
    empty_values: tuple[Any, ...] = ([], ())
    for empty in empty_values:
        assert redact({field: empty}) == {field: empty}


@pytest.mark.parametrize(
    "route,body,kept",
    [
        pytest.param(
            "/api/v1/sqllab/execute/",
            {
                "database_id": 1,
                "sql": "SELECT 1",
                "templateParams": {"password": _MARKER, "region": "eu"},
            },
            "region",
            id="templateParams",
        ),
        pytest.param(
            "/api/v1/database/",
            {
                "engine": "postgresql",
                "extra": {
                    "engine_params": {"connect_args": {"password": _MARKER}},
                    "metadata_params": {"api_key": _MARKER, "schema": "public"},
                },
            },
            "schema",
            id="engine_and_metadata_params",
        ),
    ],
)
def test_log_with_context_keeps_key_based_redaction_for_a_dict_in_json_text_fields(
    app_context: None,
    mocker: MockerFixture,
    route: str,
    body: dict[str, Any],
    kept: str,
) -> None:
    """A dict still keeps its ordinary keys, and masks a value under a sensitive key."""
    received, persisted = _logged_outputs(mocker, route, json_body=body)
    for output in (received, persisted):
        assert _MARKER not in output
        assert kept in output


# --- Credential-bearing request fields beyond the database form -----------------------


@pytest.mark.parametrize("key", ["current_password", "Current_Password"])
def test_redact_request_payload_masks_current_password(key: str) -> None:
    """``PUT /api/v1/me/`` sends the existing password next to the new one."""
    redact = log_module.redact_request_payload
    assert redact({key: _MARKER, "password": _MARKER, "first_name": "Ada"}) == {
        key: _M,
        "password": _M,
        "first_name": "Ada",
    }
    assert redact({"user": {key: _MARKER}}) == {"user": {key: _M}}
    assert redact({key: ""}) == {key: ""}


def test_current_user_update_does_not_log_the_current_password(
    mocker: MockerFixture, client: FlaskClient, full_api_access: None
) -> None:
    """Neither ``current_password`` nor ``password`` reaches ``log()`` or ``Log.json``
    on ``PUT /api/v1/me/``, a route that logs with request data."""
    saved = _capture_rows(mocker)
    spy = mocker.spy(DBEventLogger, "log")
    mocker.patch("superset.views.users.api.CurrentUserRestApi.pre_update")
    mocker.patch("superset.views.users.api.UserDAO.update")
    mocker.patch("superset.views.users.api.db")
    mocker.patch("superset.views.users.api.user_response_schema").dump.return_value = {}
    body = {"password": f"{_MARKER}-new", "current_password": f"{_MARKER}-old"}

    response = client.put("/api/v1/me/", json=body)

    assert response.status_code == 200, response.json
    assert spy.call_count >= 1
    logged = json.dumps([c.kwargs for c in spy.call_args_list], default=str)
    assert "/api/v1/me/" in logged
    assert _MARKER not in logged
    assert _MARKER not in _persisted(saved)


@pytest.mark.parametrize("key", ["privatekey_body", "privatekey_pass", "refresh_token"])
def test_redact_request_payload_masks_private_key_and_refresh_token_fields(
    key: str,
) -> None:
    assert log_module.redact_request_payload({key: _MARKER, "keep": "x"}) == {
        key: _M,
        "keep": "x",
    }


_URI_CANARY = "REVIEW-ONLY-uri-pw"


@pytest.mark.parametrize(
    "uri",
    [
        f"postgresql://u:{_URI_CANARY}@host:abc/db",
        f"postgresql://u:{_URI_CANARY}@host:5432x/db",
        f"postgresql://u:{_URI_CANARY}@[::1/db",
    ],
)
def test_redact_uri_masks_a_uri_that_cannot_be_parsed_whole(
    uri: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A parse failure is masked whole, and the parse error, which quotes the URI, is
    not logged either."""
    caplog.set_level(logging.DEBUG)
    assert _URI_CANARY in uri

    assert log_module._redact_uri(uri) == _M  # pylint: disable=protected-access

    for record in caplog.records:
        rendered = " ".join(
            [
                record.getMessage(),
                record.exc_text or "",
                str(record.exc_info[1]) if record.exc_info else "",
            ]
        )
        assert _URI_CANARY not in rendered
        assert uri not in rendered
    assert _URI_CANARY not in caplog.text


def test_redact_uri_does_not_log_a_parse_error_that_quotes_the_uri(
    mocker: MockerFixture, caplog: pytest.LogCaptureFixture
) -> None:
    """A parser can raise an error that quotes the URI it was given. That error is
    swallowed, not logged, whatever the SQLAlchemy version says in its own."""
    uri = f"postgresql://u:{_URI_CANARY}@host:5432/db"
    mocker.patch(
        "superset.databases.utils.make_url_safe",
        side_effect=ValueError(f"Could not parse {uri}"),
    )
    caplog.set_level(logging.DEBUG)

    assert log_module._redact_uri(uri) == _M  # pylint: disable=protected-access

    assert _URI_CANARY not in caplog.text
    for record in caplog.records:
        assert _URI_CANARY not in record.getMessage()
        assert _URI_CANARY not in (record.exc_text or "")
        assert not record.exc_info or _URI_CANARY not in str(record.exc_info[1])


def test_log_with_context_explode_events_without_an_events_field(
    app_context: None,
    mocker: MockerFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``explode=events`` with no ``events`` field is a rejected batch: only the
    validated identifiers are logged."""
    body = {"explode": "events", "source": "spa", "note": _MARKER}
    received, persisted, printed = _logged_everywhere(
        mocker,
        capsys,
        "/api/v1/log/",
        json_body=body,
        expect_route=False,
        allow_explode=True,
    )
    for output in (received, persisted, printed):
        assert _MARKER not in output
        assert "spa" not in output
        assert "/api/v1/log/" in output


def test_redact_request_payload_masks_csrf_token() -> None:
    redact = log_module.redact_request_payload
    assert redact({"csrf_token": _MARKER, "Csrf_Token": _MARKER, "filename": "x"}) == {
        "csrf_token": _M,
        "Csrf_Token": _M,
        "filename": "x",
    }
    assert redact({"csrf_token": ""}) == {"csrf_token": ""}


def test_log_with_context_does_not_persist_a_csrf_token_from_a_chart_data_form(
    app_context: None,
    mocker: MockerFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The chart export client posts ``csrf_token`` as a form field."""
    form = {
        "csrf_token": f"ImN{_MARKER}.sig",
        "form_data": json.dumps({"datasource": "1__table", "viz_type": "table"}),
        "filename": "export.csv",
    }
    received, persisted, printed = _logged_everywhere(
        mocker, capsys, "/api/v1/chart/data", form=form
    )
    for output in (received, persisted, printed):
        assert _MARKER not in output
    assert "export.csv" in received


# --- Webhook recipients: the target URL is itself the credential ----------------------

_WEBHOOK_URL = f"https://hooks.invalid/services/{_MARKER}"


def test_report_update_does_not_log_a_webhook_target(
    mocker: MockerFixture, client: FlaskClient, full_api_access: None
) -> None:
    """``PUT /api/v1/report/<id>`` logs the recipients, and a Webhook recipient's
    target is a URL that can be a bearer credential. An Email target stays visible."""
    saved = _capture_rows(mocker)
    spy = mocker.spy(DBEventLogger, "log")
    command = mocker.patch("superset.reports.api.UpdateReportScheduleCommand")
    command.return_value.run.return_value.id = 7

    response = client.put(
        "/api/v1/report/7",
        json={
            "recipients": [
                {
                    "type": "Webhook",
                    "recipient_config_json": {"target": _WEBHOOK_URL},
                },
                {
                    "type": "Email",
                    "recipient_config_json": {"target": "ops@example.invalid"},
                },
            ]
        },
    )

    assert response.status_code == 200, response.json
    logged = json.dumps([c.kwargs for c in spy.call_args_list], default=str)
    for output in (logged, _persisted(saved)):
        assert _MARKER not in output
        assert "ops@example.invalid" in output


def test_redact_request_payload_masks_a_webhook_recipient_target() -> None:
    redact = log_module.redact_request_payload

    def recipients(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return redact({"recipients": items})["recipients"]

    # an object keeps its shape, and only the target is masked
    [out] = recipients(
        [
            {
                "type": "Webhook",
                "recipient_config_json": {"target": _WEBHOOK_URL, "method": "POST"},
            }
        ]
    )
    assert out == {
        "type": "Webhook",
        "recipient_config_json": {"target": _M, "method": "POST"},
    }
    # JSON text stays text
    [out] = recipients(
        [
            {
                "type": "Webhook",
                "recipient_config_json": json.dumps({"target": _WEBHOOK_URL, "a": 1}),
            }
        ]
    )
    assert isinstance(out["recipient_config_json"], str)
    assert json.loads(out["recipient_config_json"]) == {"target": _M, "a": 1}
    # the type is matched without regard to case, as a request that fails validation
    # is still logged
    for kind in ("webhook", "WEBHOOK"):
        [out] = recipients(
            [{"type": kind, "recipient_config_json": {"target": _WEBHOOK_URL}}]
        )
        assert out["recipient_config_json"] == {"target": _M}
    # text that does not parse, and a config that is not an object, is masked whole
    for bad in ('{"target": "https://hooks.invalid/REVIEW-ONLY"', "REVIEW-ONLY", 5):
        [out] = recipients([{"type": "Webhook", "recipient_config_json": bad}])
        assert out["recipient_config_json"] == _M
    # other recipient types, and other fields named target, are left as they are
    for kind in ("Email", "Slack", "SlackV2", "Teams"):
        [out] = recipients(
            [{"type": kind, "recipient_config_json": {"target": "ops@example.invalid"}}]
        )
        assert out["recipient_config_json"] == {"target": "ops@example.invalid"}
    assert redact({"target": "ops", "recipients": []}) == {
        "target": "ops",
        "recipients": [],
    }
    # an empty target holds nothing to hide
    [out] = recipients([{"type": "Webhook", "recipient_config_json": {"target": ""}}])
    assert out["recipient_config_json"] == {"target": ""}


# --- The webhook rule applies to the report's recipients list, nowhere else ----------

_ROUTING_LABEL = "routing-label"


def _webhook_shaped(target: str) -> dict[str, Any]:
    return {"type": "Webhook", "recipient_config_json": {"target": target}}


def test_report_update_keeps_a_webhook_shaped_dict_in_extra_visible(
    mocker: MockerFixture, client: FlaskClient, full_api_access: None
) -> None:
    """Only the entries of the report's ``recipients`` list are recipients. A dict with
    the same keys in the free-form ``extra`` metadata is audit data and stays visible,
    while the real Webhook recipient's target is masked."""
    saved = _capture_rows(mocker)
    spy = mocker.spy(DBEventLogger, "log")
    command = mocker.patch("superset.reports.api.UpdateReportScheduleCommand")
    command.return_value.run.return_value.id = 7

    response = client.put(
        "/api/v1/report/7",
        json={
            "recipients": [_webhook_shaped(_WEBHOOK_URL)],
            "extra": {"routing": _webhook_shaped(_ROUTING_LABEL)},
        },
    )

    assert response.status_code == 200, response.json
    logged = json.dumps([c.kwargs for c in spy.call_args_list], default=str)
    for output in (logged, _persisted(saved)):
        assert _MARKER not in output
        assert _ROUTING_LABEL in output


def test_webhook_rule_applies_to_top_level_recipients_only() -> None:
    redact = log_module.redact_request_payload
    secret = _webhook_shaped(_WEBHOOK_URL)
    kept = _webhook_shaped(_ROUTING_LABEL)
    masked = {"type": "Webhook", "recipient_config_json": {"target": _M}}

    redacted = redact(
        {
            "recipients": [secret],
            "extra": {"routing": kept, "recipients": [kept]},
            "other": [kept],
            "nested": {"recipients": [kept], "item": kept},
        }
    )

    assert redacted["recipients"] == [masked]
    assert redacted["extra"] == {"routing": kept, "recipients": [kept]}
    assert redacted["other"] == [kept]
    assert redacted["nested"] == {"recipients": [kept], "item": kept}
    # ``extra`` as JSON text is nested too
    as_text = redact({"extra": json.dumps({"recipients": [kept]})})["extra"]
    assert json.loads(as_text) == {"recipients": [kept]}
    # a list of records, as ``log_with_context`` passes, is a list of payloads
    assert redact([{"recipients": [secret]}, {"extra": {"recipients": [kept]}}]) == [
        {"recipients": [masked]},
        {"extra": {"recipients": [kept]}},
    ]


@pytest.mark.parametrize("key", ["encrypted_extra", "masked_encrypted_extra"])
def test_redact_request_payload_masks_sensitive_keys_whole_in_encrypted_fields(
    key: str,
) -> None:
    """Inside a leaf-masking container a sensitive key's whole value is masked, so
    the names of the fields nested under it are not logged."""
    value = {
        "Credentials": {"INNER-FIELD-NAME": "v", "nested": ["x", {"deep-name": "y"}]},
        "private_key": {"inner-key-name": "v"},
        "project_id": "p",
        "empty": {},
        "token": "",
    }
    expected = {
        "Credentials": _M,
        "private_key": _M,
        "project_id": _M,
        "empty": {},
        "token": "",
    }
    from_dict = log_module.redact_request_payload({key: value})
    assert from_dict[key] == expected
    from_string = log_module.redact_request_payload({key: json.dumps(value)})
    assert json.loads(from_string[key]) == expected


def test_redact_request_payload_masks_sensitive_keys_whole_in_connect_args() -> None:
    redacted = log_module.redact_request_payload(
        {"connect_args": {"credentials": {"inner-key-name": "v"}, "sslmode": "x"}}
    )
    assert redacted == {"connect_args": {"credentials": _M, "sslmode": _M}}


def test_redaction_failure_warning_does_not_echo_the_exception_text(
    app_context: None, mocker: MockerFixture, caplog: pytest.LogCaptureFixture
) -> None:
    marker = "CANARY-exception-text-5c1d"
    mocker.patch(
        "superset.utils.log.redact_request_payload",
        side_effect=RuntimeError(f"cannot redact {marker}"),
    )
    _capture_rows(mocker)
    with (
        caplog.at_level("DEBUG"),
        current_app.test_request_context(
            "/api/v1/database/", method="POST", json={"password": marker}
        ),
    ):
        DBEventLogger().log_with_context(action="probe", object_ref="Invented.post")
    assert "could not be redacted" in caplog.text
    assert marker not in caplog.text
    assert not any(record.exc_info for record in caplog.records)


def test_log_with_context_ignores_explode_unless_the_view_opts_in(
    app_context: None,
) -> None:
    """
    ``explode`` is request input, so a route that did not opt in logs its own
    record, not the ``events`` batch a caller attached to it.
    """
    seen: dict[str, Any] = {}

    class CapturingEventLogger(AbstractEventLogger):
        def log(self, *args: Any, **kwargs: Any) -> None:
            seen.update(kwargs)

    events = json.dumps([{"event_name": "forged-1"}, {"event_name": "forged-2"}])
    with current_app.test_request_context(
        "/api/v1/chart/data",
        method="POST",
        data={"explode": "events", "events": events},
    ):
        CapturingEventLogger().log_with_context(action="probe", log_to_statsd=False)
    assert len(seen["records"]) == 1
    assert seen["records"][0]["path"] == "/api/v1/chart/data"
    assert "event_name" not in seen["records"][0]


def test_log_view_explodes_events_into_one_record_per_event(
    app_context: None, client: FlaskClient, mocker: MockerFixture
) -> None:
    """The real ``/log/`` view opts in, so its batch is one record per event."""
    mocker.patch.object(security_manager, "has_access", return_value=True)
    mocker.patch("superset.db.session.commit")
    logged = mocker.patch.object(DBEventLogger, "log")
    events = json.dumps([{"event_name": "mount"}, {"event_name": "click"}])
    response = client.post(
        "/log/", data={"explode": "events", "events": events, "source": "spa"}
    )
    assert response.status_code == 200
    records = logged.call_args.kwargs["records"]
    assert [record["event_name"] for record in records] == ["mount", "click"]

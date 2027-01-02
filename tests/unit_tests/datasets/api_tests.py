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
from pathlib import Path
from typing import Any, TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest
from flask.testing import FlaskClient
from pytest_mock import MockerFixture
from sqlalchemy.exc import DataError, OperationalError
from sqlalchemy.orm.session import Session
from werkzeug.test import TestResponse

from superset import db, security_manager
from superset.commands.dataset.exceptions import (
    DatasetRefreshFailedError,
    DatasetUpdateFailedError,
)
from superset.exceptions import SupersetGenericDBErrorException, SupersetParseError
from superset.utils import json
from superset.versioning.api_helpers import EntityVersionInfo
from tests.fixtures.time_range_policy import DEMO_GLOBAL, policy, set_limits_flag

if TYPE_CHECKING:
    from superset.connectors.sqla.models import SqlaTable


def test_put_invalid_dataset(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test invalid payloads.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="sqlite://",
    )
    dataset = SqlaTable(
        table_name="test_put_invalid_dataset",
        database=database,
    )
    db.session.add(dataset)
    db.session.flush()

    response = client.put(
        "/api/v1/dataset/1",
        json={"invalid": "payload"},
    )
    assert response.status_code == 422
    assert response.json == {
        "errors": [
            {
                "message": "The schema of the submitted payload is invalid.",
                "error_type": "MARSHMALLOW_ERROR",
                "level": "error",
                "extra": {
                    "messages": {"invalid": ["Unknown field."]},
                    "payload": {"invalid": "payload"},
                    "issue_codes": [
                        {
                            "code": 1040,
                            "message": (
                                "Issue 1040 - The submitted payload failed validation."
                            ),
                        }
                    ],
                },
            }
        ]
    }


def test_get_dataset_include_rendered_sql_passes_table_to_template_processor(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Dataset API: Test that include_rendered_sql passes the table
    to get_template_processor.

    Regression test for the bug where get_template_processor was called without
    the `table` argument, leaving self._schema as None in processors like
    PrestoTemplateProcessor and causing NPEs when templates reference partition
    functions without an explicit schema.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="sqlite://",
    )
    dataset = SqlaTable(
        table_name="test_render_sql_table",
        schema="my_schema",
        database=database,
        sql="SELECT 1",
    )
    db.session.add(dataset)
    db.session.flush()

    mock_processor = MagicMock()
    mock_processor.process_template.return_value = "SELECT 1"

    with patch(
        "superset.datasets.api.get_template_processor",
        return_value=mock_processor,
    ) as mock_get_processor:
        response = client.get(
            f"/api/v1/dataset/{dataset.id}?include_rendered_sql=true",
        )

    assert response.status_code == 200
    mock_get_processor.assert_called_once_with(database, dataset)


@pytest.mark.usefixtures("sqlite_supports_partition_filter_mapping")
def test_get_dataset_serializes_the_partition_mapping_summary(
    session: Session,
    client: Any,
    full_api_access: None,
    app: Any,
) -> None:
    """
    Saving a dataset from Explore reloads this endpoint and replaces the
    chart's datasource with the response -- a replacement, not a merge -- so a
    summary the payload omits is lost on an unrelated save and the pruning
    glyphs vanish until the page is reloaded.

    Asserted through the endpoint rather than against `show_columns`, because
    the summary is a `dict` where every other property in that list is a
    scalar, and the question is whether the schema renders it as one.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    database = Database(database_name="pfm_db", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(
        table_name="pfm_events",
        schema="main",
        database=database,
        main_dttm_col="event_time",
        columns=[
            TableColumn(column_name="event_time", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="dt_epoch", type="BIGINT"),
        ],
    )
    dataset.partition_column = "dt_epoch"
    dataset.columns[0].partition_value_transform = "unix_timestamp(:value)"
    dataset.columns[0].partition_transform_is_monotonic = True
    db.session.add(dataset)
    db.session.flush()

    app.config["DEFAULT_FEATURE_FLAGS"]["PARTITION_FILTER_MAPPING"] = True
    try:
        with patch(
            "superset.connectors.sqla.models.known_mirror_verdict", return_value=True
        ):
            response = client.get(f"/api/v1/dataset/{dataset.id}")
    finally:
        del app.config["DEFAULT_FEATURE_FLAGS"]["PARTITION_FILTER_MAPPING"]

    assert response.status_code == 200
    summary = response.json["result"]["partition_filter_mapping"]
    assert summary["partition_column"] == "dt_epoch"
    assert summary["mapped_column"] == "event_time"
    assert summary["active"] is True
    assert summary["is_monotonic"] is True
    assert "TEMPORAL_RANGE" in summary["mirrorable_operators"]


def test_get_dataset_reports_no_partition_mapping_when_there_is_none(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """The entire installed base: the key is present and null."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    database = Database(database_name="plain_db", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(table_name="plain_events", schema="main", database=database)
    db.session.add(dataset)
    db.session.flush()

    response = client.get(f"/api/v1/dataset/{dataset.id}")

    assert response.status_code == 200
    assert response.json["result"]["partition_filter_mapping"] is None


def test_get_dataset_include_rendered_sql_handles_undefined_error(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Dataset API: Test that include_rendered_sql returns a typed 422 instead
    of an unhandled 500 when the template processor raises a raw
    ``jinja2.exceptions.UndefinedError``.

    Regression test for the bug where an undefined variable accessed via
    attribute/subscript (e.g. ``{{ foo.bar }}``) raises ``UndefinedError``
    from ``process_template``, which is not a subclass of
    ``TemplateSyntaxError`` and so escaped ``render_dataset_fields``'s
    exception handling unhandled.
    """
    from jinja2.exceptions import UndefinedError

    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="sqlite://",
    )
    dataset = SqlaTable(
        table_name="test_render_sql_undefined_table",
        schema="my_schema",
        database=database,
        sql="SELECT 1",
    )
    db.session.add(dataset)
    db.session.flush()

    mock_processor = MagicMock()
    mock_processor.process_template.side_effect = UndefinedError("'foo' is undefined")

    with patch(
        "superset.datasets.api.get_template_processor",
        return_value=mock_processor,
    ):
        response = client.get(
            f"/api/v1/dataset/{dataset.id}?include_rendered_sql=true",
        )

    assert response.status_code == 422
    assert "Unable to render expression from dataset" in response.json["message"]


def test_handle_filters_args_returns_request_scoped_filters(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    ``_handle_filters_args`` must return a fresh ``Filters`` instance per
    call so concurrent requests don't share filter state.

    Regression test for #33828: under concurrent traffic the FAB default
    implementation mutates ``self._filters`` (a single shared instance),
    causing filters from one request to leak into another.

    The fix lives on ``BaseSupersetModelRestApi`` so every superset REST
    API subclass (datasets, charts, dashboards, saved queries, etc.)
    inherits the request-scoped behavior. This test exercises it via
    ``DatasetRestApi`` as a concrete subclass.
    """
    from flask_appbuilder.const import API_FILTERS_RIS_KEY

    from superset.datasets.api import DatasetRestApi

    api = DatasetRestApi()
    api.datamodel = MagicMock()
    api.search_columns = ["table_name"]
    api.search_filters = {}
    api._base_filters = MagicMock()  # noqa: SLF001

    # Each call should construct a fresh Filters instance via datamodel.get_filters
    rison_args = {
        API_FILTERS_RIS_KEY: [{"col": "table_name", "opr": "eq", "value": "a"}],
    }
    api._handle_filters_args(rison_args)  # noqa: SLF001
    api._handle_filters_args(rison_args)  # noqa: SLF001

    assert api.datamodel.get_filters.call_count == 2
    # Returned object must be the joined-filters result of the *fresh* Filters,
    # not the shared self._filters attribute.
    fresh_filters = api.datamodel.get_filters.return_value
    assert fresh_filters.rest_add_filters.call_count == 2
    assert fresh_filters.get_joined_filters.call_count == 2


def _create_dataset(name: str) -> Any:
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())
    dataset = SqlaTable(
        table_name=name,
        database=Database(database_name=f"{name}_db", sqlalchemy_uri="sqlite://"),
    )
    db.session.add(dataset)
    # Committed, so a rejected PUT's rollback keeps the dataset.
    db.session.commit()
    return dataset


@pytest.mark.parametrize("sql", [None, "SELECT 1"])
def test_post_dataset_with_archived_duplicate_returns_actionable_422(
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    sql: str | None,
) -> None:
    """An archived duplicate must be named with guidance for recovering from it."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database
    from superset.models.helpers import skip_visibility_filter

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="archive_db", sqlalchemy_uri="sqlite://")
    session.add(database)
    session.commit()
    payload = {
        "database": database.id,
        "schema": "main",
        "table_name": "Vehicle Sales",
        "sql": sql,
    }

    with (
        patch(
            "superset.daos.dataset.DatasetDAO.validate_table_exists", return_value=True
        ),
        patch.object(SqlaTable, "fetch_metadata"),
    ):
        created = client.post("/api/v1/dataset/", json=payload)
        assert created.status_code == 201
        assert created.json is not None

        duplicate = client.post("/api/v1/dataset/", json=payload)
        assert duplicate.status_code == 422
        assert duplicate.json is not None
        assert duplicate.json["message"] == {
            "table": ["Dataset main.Vehicle Sales already exists"]
        }

        dataset = session.get(SqlaTable, created.json["id"])
        assert dataset is not None
        dataset.soft_delete()
        session.commit()
        assert session.query(SqlaTable).count() == 0

        response = client.post("/api/v1/dataset/", json=payload)

    assert response.status_code == 422
    assert response.json is not None
    assert response.json["message"] == (
        'Dataset "Vehicle Sales" already exists in Recently Archived. '
        "Restore it to use the existing dataset, or delete it permanently "
        "before creating a new dataset with the same name."
    )
    with skip_visibility_filter(session, SqlaTable):
        assert session.query(SqlaTable).one().is_deleted


def test_post_dataset_with_invalid_sql_returns_actionable_422(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """Saving a dataset over unrunnable SQL must explain what is wrong.

    With blanket database access ``validate()`` never parses the SQL, so
    ``run()``'s column introspection is the first thing to reject it. That
    used to surface as a bare 500 ``{"message": "Fatal error"}``.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    database = Database(database_name="invalid_sql_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    response = client.post(
        "/api/v1/dataset/",
        json={
            "database": database.id,
            "schema": "main",
            "table_name": "dataset wrong",
            "sql": "SELECT ...",
        },
    )

    assert response.status_code == 422
    message = response.json["message"]
    assert "Fatal error" not in str(message)
    # Not the parser's exact wording -- that would break on a sqlglot bump.
    assert message["sql"][0].startswith("Invalid SQL")

    # The failed create must not leave a half-built dataset behind.
    assert (
        db.session.query(SqlaTable).filter_by(table_name="dataset wrong").one_or_none()
        is None
    )


def test_post_dataset_oauth2_redirect_propagates_unchanged(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """OAuth2RedirectError must reach the client with its ``url``/``tab_id``
    extras intact so the frontend can start the OAuth2 dance.

    ``DatasetRestApi.post`` doesn't use flask-appbuilder's ``@safe``
    decorator for this reason: ``@safe`` catches any uncaught exception and
    flattens it into an opaque 500, which would strip those extras.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.exceptions import OAuth2RedirectError
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    database = Database(database_name="oauth2_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    with patch(
        "superset.datasets.api.CreateDatasetCommand.run",
        side_effect=OAuth2RedirectError(
            "http://example.org/auth", "tab-1", "/redirect"
        ),
    ):
        response = client.post(
            "/api/v1/dataset/",
            json={
                "database": database.id,
                "schema": "main",
                "table_name": "oauth2_table",
            },
        )

    assert response.status_code == 403
    error = response.json["errors"][0]
    assert error["error_type"] == "OAUTH2_REDIRECT"
    assert error["extra"] == {
        "url": "http://example.org/auth",
        "tab_id": "tab-1",
        "redirect_uri": "/redirect",
    }


def test_post_dataset_timeout_propagates_own_status(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """A query timeout while fetching metadata must surface as its own 408,
    not be flattened into the catch-all 500 "Fatal error" -- the same class
    of failure ``CreateDatasetCommand`` deliberately re-raises unchanged so
    it isn't misreported as a 422 "invalid table"/"invalid sql" error.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.errors import ErrorLevel, SupersetErrorType
    from superset.exceptions import SupersetTimeoutException
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    database = Database(database_name="timeout_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    with patch(
        "superset.datasets.api.CreateDatasetCommand.run",
        side_effect=SupersetTimeoutException(
            error_type=SupersetErrorType.CONNECTION_DATABASE_TIMEOUT,
            message="Connection timed out",
            level=ErrorLevel.ERROR,
        ),
    ):
        response = client.post(
            "/api/v1/dataset/",
            json={
                "database": database.id,
                "schema": "main",
                "table_name": "timeout_table",
            },
        )

    assert response.status_code == 408
    assert "Connection timed out" in response.json["message"]


def test_post_dataset_dbapi_connection_error_returns_sanitized_500(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """Unlike ``SupersetTimeoutException``, ``SupersetDBAPIConnectionError`` and
    its sibling ``SupersetDBAPIError`` subclasses (aside from
    ``SupersetDBAPIProgrammingError``) inherit the base 500 status, so there is
    no distinct status to surface for them. They must fall through to the same
    sanitized "Fatal error" response as any other unexpected exception, not
    echo the raw driver/connection text ``CreateDatasetCommand`` re-raises them
    with.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.db_engine_specs.exceptions import SupersetDBAPIConnectionError
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    database = Database(database_name="dbapi_error_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    secret = "postgresql://admin:s3cr3t@internal-db.example.com/prod"  # noqa: S105
    with patch(
        "superset.datasets.api.CreateDatasetCommand.run",
        side_effect=SupersetDBAPIConnectionError(secret),
    ):
        response = client.post(
            "/api/v1/dataset/",
            json={
                "database": database.id,
                "schema": "main",
                "table_name": "dbapi_error_table",
            },
        )

    assert response.status_code == 500
    assert response.json == {"message": "Fatal error"}
    assert secret not in response.get_data(as_text=True)


def test_post_dataset_unexpected_error_returns_sanitized_500(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """An unexpected, non-``SupersetException`` failure must be flattened
    into an opaque 500 -- the same contract ``@safe`` used to provide --
    instead of leaking raw exception text (e.g. driver/connection details)
    through Flask's catch-all error handler.

    ``DatasetRestApi.post`` doesn't use ``@safe`` so that ``OAuth2RedirectError``
    can reach the client unchanged (see
    ``test_post_dataset_oauth2_redirect_propagates_unchanged``); it must
    replicate ``@safe``'s opaque-500 behavior itself for everything else.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    database = Database(database_name="unexpected_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    secret = "postgresql://admin:s3cr3t@internal-db.example.com/prod"  # noqa: S105
    with patch(
        "superset.datasets.api.CreateDatasetCommand.run",
        side_effect=RuntimeError(secret),
    ):
        response = client.post(
            "/api/v1/dataset/",
            json={
                "database": database.id,
                "schema": "main",
                "table_name": "unexpected_table",
            },
        )

    assert response.status_code == 500
    assert response.json == {"message": "Fatal error"}
    assert secret not in response.get_data(as_text=True)


def test_detect_datetime_formats_unexpected_error_is_logged_not_returned(
    session: Session,
    mocker: MockerFixture,
) -> None:
    """
    Unexpected errors in ``detect_datetime_formats`` must be logged server-side
    and return a generic 500 message instead of raw exception text (CWE-209).
    """
    from flask import current_app

    from superset.datasets.api import DatasetRestApi
    from superset.extensions import appbuilder

    dataset = _create_dataset("test_detect_dttm_error")
    secret = "postgresql://admin:s3cr3t@10.0.0.5:5432/secret_prod"  # noqa: S105

    mock_find_by_id = mocker.patch(
        "superset.datasets.api.DatasetDAO.find_by_id",
        return_value=dataset,
    )
    mocker.patch.object(security_manager, "raise_for_editorship")
    mock_detect = mocker.patch(
        "superset.datasets.datetime_format_detector.DatetimeFormatDetector.detect_all_formats",
        side_effect=RuntimeError(secret),
    )
    mock_logger = mocker.patch("superset.datasets.api.logger")

    api = next(
        view for view in appbuilder.baseviews if isinstance(view, DatasetRestApi)
    )
    # ``detect_datetime_formats`` is not in ``include_route_methods``, so call
    # past ``@protect`` directly (still exercising ``@safe`` and the body).
    with current_app.test_request_context(
        f"/api/v1/dataset/{dataset.id}/detect_datetime_formats", method="POST"
    ):
        response = DatasetRestApi.detect_datetime_formats.__wrapped__(api, dataset.id)

    assert response.status_code == 500
    assert response.json == {
        "message": "An error occurred while processing the request."
    }
    assert secret not in response.get_data(as_text=True)
    mock_find_by_id.assert_called_once_with(dataset.id)
    mock_detect.assert_called_once_with(dataset, force=False)
    mock_logger.exception.assert_called_once_with(
        "Error detecting datetime formats for dataset %s",
        dataset.id,
    )


def test_put_dataset_rejects_stale_if_match(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    A PUT carrying an ``If-Match`` from an older version is refused with 412.
    """
    from superset.versioning.api_helpers import EntityVersionInfo

    dataset = _create_dataset("test_put_stale_if_match")

    with patch(
        "superset.datasets.api.current_entity_version_info",
        return_value=EntityVersionInfo(
            version=1,
            transaction_id=2,
            version_uuid="new",
            entity_uuid=dataset.uuid,
        ),
    ) as version_info:
        response = client.put(
            f"/api/v1/dataset/{dataset.id}",
            json={"description": "from a stale tab"},
            headers={"If-Match": '"old"'},
        )

    assert response.status_code == 412
    # Pins the endpoint wiring: a conditional write must ask for the
    # locking validator read -- without this, dropping the
    # lock_for_stale_check kwarg at the call site survives every test.
    assert version_info.call_args.kwargs["lock_for_stale_check"] is True
    assert response.headers["ETag"] == '"new"'
    db.session.expire(dataset)
    assert dataset.description is None


def test_put_dataset_maps_lock_contention_to_retryable_409(
    session: Session,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """A deadlock at the locked validator read is a 409, not 412.

    A lock race lost at the locking read proves concurrent contention, not
    that this request's If-Match token is stale -- 412's refetch-the-token
    guidance would be wrong, so the mapping must not drift back to it. The
    message tells the client to retry the same request.
    """
    dataset: SqlaTable = _create_dataset("test_put_lock_contention")
    deadlock: OperationalError = OperationalError("stmt", None, Exception())
    deadlock.orig = Exception(1213, "Deadlock found")

    with patch(
        "superset.datasets.api.current_entity_version_info",
        side_effect=deadlock,
    ):
        response: TestResponse = client.put(
            f"/api/v1/dataset/{dataset.id}",
            json={"description": "from a racing tab"},
            headers={"If-Match": '"anything"'},
        )

    assert response.status_code == 409
    body: str = response.get_data(as_text=True)
    assert "Retry the same request" in body
    # No write-check re-read here: the handler's rollback detaches the
    # fixture object, and nothing could have written anyway — the patched
    # read raised before the update command ever ran.


@pytest.mark.parametrize(
    "lock_point", ["lock_entity_for_update", "current_entity_version_info"]
)
def test_put_dataset_maps_entity_lock_contention_to_retryable_409(
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    lock_point: str,
) -> None:
    """A lock race lost at the ENTITY-LOCK acquisition is also a 409.

    The most common contention outcome of all: writer B blocks on
    writer A's entity row lock and times out (1205) at
    ``lock_entity_for_update`` -- before the validator read's own
    try/except. Left unmapped this surfaced as an uncaught 500, defeating
    the retryable-conflict contract the other two lock points advertise.
    """
    dataset: SqlaTable = _create_dataset("test_put_entity_lock_contention")
    timeout: OperationalError = OperationalError("stmt", None, Exception())
    timeout.orig = Exception(1205, "Lock wait timeout exceeded")

    with (
        patch(f"superset.datasets.api.{lock_point}", side_effect=timeout),
        patch.object(db.session, "rollback", wraps=db.session.rollback) as rollback,
    ):
        response: TestResponse = client.put(
            f"/api/v1/dataset/{dataset.id}",
            json={"description": "from a racing tab"},
            headers={"If-Match": '"anything"'},
        )
        rollback.assert_called_once()

    assert response.status_code == 409
    assert "Retry the same request" in response.get_data(as_text=True)


@pytest.mark.parametrize("conditional", [True, False])
def test_put_dataset_maps_chained_deadlock_to_retryable_409(
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    conditional: bool,
) -> None:
    """Translate a chained deadlock only for a conditional request."""
    failure: DatasetUpdateFailedError = DatasetUpdateFailedError()
    failure.__cause__ = OperationalError(
        "INSERT", None, Exception(1213, "Deadlock found")
    )
    dataset_id: int = _create_dataset("test_put_chained_deadlock").id
    with (
        patch("superset.datasets.api.raise_for_stale_write"),
        patch("superset.datasets.api.UpdateDatasetCommand.run", side_effect=failure),
    ):
        response: TestResponse = client.put(
            f"/api/v1/dataset/{dataset_id}",
            json={"description": "from a racing tab"},
            headers={"If-Match": '"anything"'} if conditional else {},
        )
    assert response.status_code == (409 if conditional else 422)
    assert ("Retry the same request" in response.get_data(as_text=True)) is conditional


@pytest.mark.parametrize(
    "lock_point", ["lock_entity_for_update", "current_entity_version_info"]
)
def test_put_dataset_does_not_reclassify_unrelated_lock_read_errors(
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    lock_point: str,
) -> None:
    """Preserve unrelated driver errors at either direct locking read."""
    failure: OperationalError = OperationalError(
        "SELECT", None, Exception(2006, "MySQL server has gone away")
    )
    dataset_id: int = _create_dataset("test_put_unrelated_lock_error").id
    with patch(f"superset.datasets.api.{lock_point}", side_effect=failure):
        response: TestResponse = client.put(
            f"/api/v1/dataset/{dataset_id}",
            json={"description": "not a contention error"},
            headers={"If-Match": '"anything"'},
        )
    assert response.status_code == 500
    assert "Retry the same request" not in response.get_data(as_text=True)


def test_put_dataset_without_if_match_never_locks(
    session: Session,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """An unconditional PUT takes no locks and no locking validator read.

    Pins the perf contract both ways: hard-coding lock_for_stale_check=True
    at the call site (or unconditionally locking the entity) fails here.
    """
    dataset: SqlaTable = _create_dataset("test_put_unconditional_no_locks")

    with (
        patch("superset.datasets.api.lock_entity_for_update") as lock,
        patch(
            "superset.datasets.api.current_entity_version_info",
            return_value=EntityVersionInfo(entity_uuid=dataset.uuid),
        ) as version_info,
        patch("superset.datasets.api.UpdateDatasetCommand") as cmd,
    ):
        cmd.return_value.run.return_value = dataset
        response: TestResponse = client.put(
            f"/api/v1/dataset/{dataset.id}",
            json={"description": "plain save"},
        )

    assert response.status_code == 200
    lock.assert_not_called()
    # First call is the pre-command old_info read (the one carrying the
    # flag); the endpoint calls the helper again after the command for
    # new_info, without the kwarg.
    assert version_info.call_args_list[0].kwargs["lock_for_stale_check"] is False


def test_refresh_dataset_logs_warning_on_transient_connection_error(
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A dropped metadata-DB connection during refresh
    should still answer 422 (unchanged), but must log at warning, not error,
    so a transient infra blip doesn't read as an unhandled bug in Sentry.
    """
    dataset: SqlaTable = _create_dataset("test_refresh_transient_conn_error")
    failure: DatasetRefreshFailedError = DatasetRefreshFailedError()
    dropped_connection: OperationalError = OperationalError(
        "SELECT", None, Exception("SSL connection has been closed unexpectedly")
    )
    dropped_connection.connection_invalidated = True
    failure.__cause__ = dropped_connection

    logger_mock = mocker.patch("superset.datasets.api.logger")
    with patch("superset.datasets.api.RefreshDatasetCommand.run", side_effect=failure):
        response: TestResponse = client.put(f"/api/v1/dataset/{dataset.id}/refresh")

    assert response.status_code == 422
    logger_mock.warning.assert_called_once()
    logger_mock.error.assert_not_called()


def test_refresh_dataset_logs_error_on_unrelated_failure(
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A refresh failure unrelated to connection loss keeps the error log."""
    dataset: SqlaTable = _create_dataset("test_refresh_unrelated_failure")
    failure: DatasetRefreshFailedError = DatasetRefreshFailedError()
    failure.__cause__ = ValueError("bad metadata")

    logger_mock = mocker.patch("superset.datasets.api.logger")
    with patch("superset.datasets.api.RefreshDatasetCommand.run", side_effect=failure):
        response: TestResponse = client.put(f"/api/v1/dataset/{dataset.id}/refresh")

    assert response.status_code == 422
    logger_mock.error.assert_called_once()
    logger_mock.warning.assert_not_called()


def test_put_dataset_keeps_422_when_sql_text_merely_mentions_a_lock(
    session: Session,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """Response boundary: a contaminated non-lock failure stays a 422.

    An unrelated ``DataError`` whose
    SQL or bound parameters happen to contain "deadlock" used to be
    classified as contention and answered 409 "Retry the same request"
    — advice that can never succeed, because nothing is contending. The
    command wraps SQLAlchemy errors as ``DatasetUpdateFailedError`` and
    the endpoint classifies its ``__cause__``, so the regression belongs
    at this boundary as well as in the classifier's own unit tests.
    """
    dataset: SqlaTable = _create_dataset("test_put_contaminated_data_error")
    driver_error: Exception = type(
        "Orig", (Exception,), {"args": (1064, "You have an error in your SQL syntax")}
    )()
    contaminated: DataError = DataError(
        "UPDATE slices SET description = %(description)s",
        {"description": "deadlock analysis"},
        driver_error,
    )
    assert "deadlock" in str(contaminated).lower()
    failure: DatasetUpdateFailedError = DatasetUpdateFailedError()
    failure.__cause__ = contaminated

    with (
        # Keep the request on the CONDITIONAL path (that is where the
        # classifier runs) without needing a live token: the stale check
        # itself is not what this test pins.
        patch("superset.datasets.api.raise_for_stale_write"),
        patch("superset.datasets.api.UpdateDatasetCommand.run", side_effect=failure),
    ):
        response: TestResponse = client.put(
            f"/api/v1/dataset/{dataset.id}",
            json={"description": "deadlock analysis"},
            headers={"If-Match": '"anything"'},
        )

    assert response.status_code == 422, response.get_data(as_text=True)
    assert "Retry the same request" not in response.get_data(as_text=True)


def test_put_dataset_guards_a_dataset_with_no_version_rows(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """Baseline rows are written lazily on the first update, so a dataset that
    has never been saved has no version rows — it must still be guarded, or
    the first concurrent save on every pristine dataset goes unprotected.
    """
    from superset.versioning.api_helpers import (
        EntityVersionInfo,
        unversioned_entity_token,
    )

    dataset = _create_dataset("test_put_unversioned_guard")
    entity_uuid = dataset.uuid

    with patch(
        "superset.datasets.api.current_entity_version_info",
        # A dataset that has since been versioned by another tab's save.
        return_value=EntityVersionInfo(
            version=0,
            transaction_id=1,
            version_uuid="written-by-the-other-tab",
            entity_uuid=entity_uuid,
        ),
    ):
        response = client.put(
            f"/api/v1/dataset/{dataset.id}",
            json={"description": "from the tab that opened first"},
            headers={"If-Match": f'"{unversioned_entity_token(entity_uuid)}"'},
        )

    assert response.status_code == 412
    db.session.expire(dataset)
    assert dataset.description is None


def test_get_dataset_exposes_certification_metadata(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Dataset API: Test that the show payload exposes the certification and
    warning metadata for both columns and metrics.

    Regression test for #43279: Explore hydrates its datasource from this
    endpoint after a dataset save or swap. Without these fields the certified
    and warning badges disappeared until the page was reloaded, because the
    Explore bootstrap payload serializes them but this endpoint did not.
    """
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    extra = json.dumps(
        {
            "certification": {
                "certified_by": "Data Platform",
                "details": "Reviewed quarterly",
            },
            "warning_markdown": "This is a **warning**",
        }
    )
    database = Database(
        database_name="my_db",
        sqlalchemy_uri="sqlite://",
    )
    dataset = SqlaTable(
        table_name="test_certification_table",
        database=database,
        columns=[
            TableColumn(column_name="ds", type="TIMESTAMP", extra=extra),
            TableColumn(
                column_name="calculated",
                type="INTEGER",
                expression="1 + 1",
                extra=extra,
            ),
        ],
        metrics=[SqlMetric(metric_name="cnt", expression="COUNT(*)", extra=extra)],
    )
    db.session.add(dataset)
    db.session.flush()

    response = client.get(f"/api/v1/dataset/{dataset.id}")

    assert response.status_code == 200
    result = response.json["result"]
    for item in [*result["columns"], *result["metrics"]]:
        assert item["is_certified"] is True
        assert item["certified_by"] == "Data Platform"
        assert item["certification_details"] == "Reviewed quarterly"
        assert item["warning_markdown"] == "This is a **warning**"


LIMITS: dict[str, Any] = {
    "schema_version": 1,
    "max_span": {"quantity": 90, "time_grain": "P1D"},
    "max_look_back": {"quantity": 13, "time_grain": "P1M"},
    "max_look_forward": {"quantity": 0, "time_grain": "P1D"},
}


def limits(**changes: Any) -> str:
    return json.dumps({"time_range_limits": {**LIMITS, **changes}})


@pytest.fixture(params=[False, True], ids=["flag-off", "flag-on"])
def limits_flag(request: Any, mocker: MockerFixture) -> bool:
    set_limits_flag(mocker, request.param)
    return request.param


@pytest.fixture
def dataset_for_put(session: Session, mocker: MockerFixture) -> Any:
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship"
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)
    SqlaTable.metadata.create_all(db.session.get_bind())

    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(table_name="test_put_extra", database=database)
    db.session.add(dataset)
    db.session.flush()
    return dataset


BAD_EXTRA_FIELDS = [
    (
        limits(max_span={"quantity": 0, "time_grain": "P1D"}),
        "max_span.quantity",
    ),
    (limits(max_range_day=90), "max_range_day"),
    (limits(max_look_back={"quantity": 13}), "max_look_back.time_grain"),
    (limits(schema_version=2), "schema_version"),
    ('{"time_range_limits": {"max_range": "90 days"}}', "max_look_back"),
    ('{"time_range_limits": {}}', "max_look_back"),
    ('{"time_range_limits": []}', None),
    ('{"time_range_limits": ', None),
    ('["time_range_limits"]', None),
]


@pytest.mark.parametrize("enabled", [True, False], ids=["flag-on", "flag-off"])
@pytest.mark.parametrize(("extra", "field"), BAD_EXTRA_FIELDS)
def test_put_dataset_bad_time_range_limits(
    dataset_for_put: Any,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    enabled: bool,
    extra: str,
    field: str | None,
) -> None:
    """Refused with the flag on, stored as sent with it off."""
    from superset.daos.dataset import DatasetDAO

    set_limits(mocker, enabled, None)
    update = mocker.patch.object(DatasetDAO, "update", wraps=DatasetDAO.update)

    response = client.put(
        f"/api/v1/dataset/{dataset_for_put.id}", json={"extra": extra}
    )

    if enabled:
        assert response.status_code == 422
        key = "extra.time_range_limits" + (f".{field}" if field else "")
        assert list(response.json["message"]) == [key]
        update.assert_not_called()
    else:
        assert response.status_code == 200
        db.session.refresh(dataset_for_put)
        assert dataset_for_put.extra == extra


@pytest.mark.parametrize(
    "extra",
    [
        limits(),
        '{"certification": {"certified_by": "me"}}',
        "not json",
        "",
        None,
    ],
)
def test_put_dataset_saves_valid_or_unchecked_extra_unchanged(
    dataset_for_put: Any,
    client: Any,
    full_api_access: None,
    limits_flag: bool,
    extra: str | None,
) -> None:
    response = client.put(
        f"/api/v1/dataset/{dataset_for_put.id}", json={"extra": extra}
    )

    assert response.status_code == 200
    db.session.refresh(dataset_for_put)
    assert dataset_for_put.extra == extra


def test_put_dataset_without_extra_leaves_extra_alone(
    dataset_for_put: Any,
    client: Any,
    full_api_access: None,
) -> None:
    extra = limits()
    dataset_for_put.extra = extra
    db.session.flush()

    response = client.put(
        f"/api/v1/dataset/{dataset_for_put.id}", json={"description": "new"}
    )

    assert response.status_code == 200
    db.session.refresh(dataset_for_put)
    assert dataset_for_put.extra == extra
    assert dataset_for_put.description == "new"


def test_put_dataset_with_a_unit_denylisted_after_the_save(
    dataset_for_put: Any,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    limits_flag: bool,
) -> None:
    from flask import current_app

    stored = limits(max_span={"quantity": 9, "time_grain": "P1W"})
    response = client.put(
        f"/api/v1/dataset/{dataset_for_put.id}", json={"extra": stored}
    )
    assert response.status_code == 200
    mocker.patch.dict(current_app.config, {"TIME_GRAIN_DENYLIST": ["P1W"]})

    unit_error = {
        "extra.time_range_limits.max_span.time_grain": [
            "max_span.time_grain: Time grain P1W is not available. Select a "
            "supported unit."
        ]
    }
    changed = limits(max_span={"quantity": 8, "time_grain": "P1W"})
    # With the flag off, the denylisted unit is stored, changed or not.
    for body in (
        {"extra": stored},
        {"description": "new", "extra": stored},
        {"extra": changed},
    ):
        response = client.put(f"/api/v1/dataset/{dataset_for_put.id}", json=body)
        if limits_flag:
            assert response.status_code == 422
            assert response.json["message"] == unit_error
        else:
            assert response.status_code == 200
    db.session.refresh(dataset_for_put)
    assert dataset_for_put.extra == (stored if limits_flag else changed)

    for replaced in (
        limits(max_span=None),
        limits(max_span={"quantity": 63, "time_grain": "P1D"}),
    ):
        response = client.put(
            f"/api/v1/dataset/{dataset_for_put.id}", json={"extra": replaced}
        )
        assert response.status_code == 200
        db.session.refresh(dataset_for_put)
        assert dataset_for_put.extra == replaced


Rule = tuple[int, str] | None
EXTRA = "extra.time_range_limits"
SPAN_TOO_LONG = "Dataset maximum span must be 12 weeks or less."
ZERO_WINDOW = "Look-back and look-forward can't both be 0: no time range would fit."


# With P1W denylisted, each of these globals is unusable.
BAD_GLOBALS = [{}, policy(None, (0, "P1D"), (0, "P1D")), policy((12, "P1W"))]
BAD_GLOBAL_IDS = ["empty", "zero-zero", "denylisted"]


def set_limits(mocker: MockerFixture, enabled: bool, global_policy: Any) -> None:
    from flask import current_app

    set_limits_flag(mocker, enabled)
    mocker.patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": global_policy})


@pytest.fixture
def saved_dataset(dataset_for_put: Any) -> Any:
    # A rejected write rolls the session back, so the dataset must be committed.
    db.session.commit()
    return dataset_for_put


def extra_with(limits: Any, **extra: Any) -> str:
    return json.dumps({"time_range_limits": limits, **extra})


def put(client: Any, dataset: Any, limits: Any, **body: Any) -> Any:
    return client.put(
        f"/api/v1/dataset/{dataset.id}", json={"extra": extra_with(limits), **body}
    )


def stored_policy(dataset: Any) -> Any:
    db.session.refresh(dataset)
    return json.loads(dataset.extra or "{}").get("time_range_limits")


def store(dataset: Any, limits: Any) -> None:
    dataset.extra = extra_with(limits)
    db.session.commit()


def test_put_dataset_must_be_stricter_than_the_global(
    saved_dataset: Any, client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    set_limits(mocker, True, DEMO_GLOBAL)
    saved = policy((9, "P1W"))
    assert put(client, saved_dataset, saved).status_code == 200
    assert stored_policy(saved_dataset) == saved

    for looser in (
        policy((13, "P1W")),
        policy((3, "P1M")),
        policy((2017, "PT1H")),
    ):
        response = put(client, saved_dataset, looser)
        assert response.status_code == 422
        assert response.json == {
            "message": {f"{EXTRA}.max_span.quantity": [SPAN_TOO_LONG]}
        }
        assert stored_policy(saved_dataset) == saved

    other_unit = policy((2, "P1M"))
    assert put(client, saved_dataset, other_unit).status_code == 200
    assert stored_policy(saved_dataset) == other_unit


def test_put_dataset_after_the_global_got_stricter(
    saved_dataset: Any, client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    set_limits(mocker, True, DEMO_GLOBAL)
    saved = policy((9, "P1W"))
    assert put(client, saved_dataset, saved).status_code == 200
    set_limits(mocker, True, policy((2, "P1M")))

    response = put(client, saved_dataset, saved, description="renamed")
    assert response.status_code == 200
    assert stored_policy(saved_dataset) == saved
    assert saved_dataset.description == "renamed"

    response = put(client, saved_dataset, policy((10, "P1W")))
    assert response.status_code == 422
    assert response.json == {
        "message": {
            f"{EXTRA}.max_span.quantity": [
                "Dataset maximum span must be 2 months or less."
            ]
        }
    }
    assert stored_policy(saved_dataset) == saved

    for limits in (policy(), None, policy((1, "P1M")), policy((8, "P1W"))):
        assert put(client, saved_dataset, limits).status_code == 200
        assert stored_policy(saved_dataset) == limits


def test_put_dataset_flag_off_accepts_looser_values(
    saved_dataset: Any, client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    set_limits(mocker, False, DEMO_GLOBAL)
    looser = policy((13, "P1M"), (0, "P1D"), (0, "P1D"))
    assert put(client, saved_dataset, looser).status_code == 200
    assert stored_policy(saved_dataset) == looser

    bad_policies: list[Any] = [policy((0, "P1W")), policy((9, "tomorrow")), []]
    for bad in bad_policies:
        assert put(client, saved_dataset, bad).status_code == 200
        assert stored_policy(saved_dataset) == bad


@pytest.mark.parametrize("global_policy", BAD_GLOBALS, ids=BAD_GLOBAL_IDS)
def test_put_dataset_bad_global_is_a_503(
    saved_dataset: Any,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    global_policy: Any,
) -> None:
    from flask import current_app

    set_limits(mocker, True, global_policy)
    mocker.patch.dict(current_app.config, {"TIME_GRAIN_DENYLIST": ["P1W"]})
    limits = policy((1, "P1D"))

    response = put(client, saved_dataset, limits)
    assert response.status_code == 503
    assert response.json["errors"][0]["error_type"] == "TIME_RANGE_LIMIT_ERROR"
    assert response.json["errors"][0]["extra"]["reason_code"] == "POLICY_UNAVAILABLE"
    assert stored_policy(saved_dataset) is None

    response = client.put(
        f"/api/v1/dataset/{saved_dataset.id}", json={"description": "new"}
    )
    assert response.status_code == 200

    set_limits(mocker, False, global_policy)
    assert put(client, saved_dataset, limits).status_code == 200
    assert stored_policy(saved_dataset) == limits


@pytest.mark.parametrize("global_policy", BAD_GLOBALS, ids=BAD_GLOBAL_IDS)
def test_bad_global_only_blocks_a_changed_policy(
    saved_dataset: Any,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    global_policy: Any,
) -> None:
    from flask import current_app

    stored = policy((9, "P1D"), (2, "P1M"))
    store(saved_dataset, stored)
    set_limits(mocker, True, global_policy)
    mocker.patch.dict(current_app.config, {"TIME_GRAIN_DENYLIST": ["P1W"]})

    response = put(client, saved_dataset, stored, description="new")
    assert response.status_code == 200
    db.session.refresh(saved_dataset)
    assert saved_dataset.description == "new"

    for changed in (policy((8, "P1D"), (2, "P1M")), policy((9, "P1D"))):
        response = put(client, saved_dataset, changed, description="other")
        assert response.status_code == 503
        assert response.json["errors"][0]["extra"]["reason_code"] == (
            "POLICY_UNAVAILABLE"
        )
    assert stored_policy(saved_dataset) == stored
    assert saved_dataset.description == "new"


def test_put_dataset_writes_audit_row(
    saved_dataset: Any, client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    from superset.models.core import Log
    from superset.time_range_limits.audit import (
        AUDIT_ACTION,
        register_audit_listener,
        remove_audit_listener,
    )

    set_limits(mocker, True, DEMO_GLOBAL)
    store(saved_dataset, policy((9, "P1W")))
    register_audit_listener(db.session)
    try:
        assert put(client, saved_dataset, policy((8, "P1W"))).status_code == 200
        response = put(client, saved_dataset, policy((8, "P1W")), description="x")
        assert response.status_code == 200
        assert put(client, saved_dataset, policy((13, "P1W"))).status_code == 422
    finally:
        remove_audit_listener(db.session)

    rows = db.session.query(Log).filter(Log.action == AUDIT_ACTION).all()
    assert [(row.dashboard_id, json.loads(row.json)) for row in rows] == [
        (
            None,
            {
                "level": "dataset",
                "dataset_id": saved_dataset.id,
                "old": policy((9, "P1W")),
                "new": policy((8, "P1W")),
                "path": f"/api/v1/dataset/{saved_dataset.id}",
            },
        )
    ]


# GET /api/v1/dataset/<pk>/time_range_limits/charts/


def _dataset_check(client: Any, objects: dict[str, Any], query: str = "") -> Any:
    from tests.fixtures.time_range_save_check import DATASET_URL

    return client.get(DATASET_URL.format(objects["table"].id) + query)


@pytest.mark.parametrize("case", ["absent", "null", "malformed", "looser", "bad_rison"])
def test_policy_param_dataset(
    save_check_objects: dict[str, Any],  # noqa: F811
    client: Any,
    mocker: MockerFixture,
    case: str,
) -> None:
    from flask import current_app
    from freezegun import freeze_time

    from superset.extensions import feature_flag_manager
    from tests.fixtures.time_range_save_check import FLAG_ON, NOW, P, rison, snapshot

    mocker.patch.object(feature_flag_manager, "get_feature_flags", return_value=FLAG_ON)
    query = {
        "absent": "",
        "null": rison(None),
        "malformed": rison(
            {**P(span=90), "max_span": {"quantity": -1, "time_grain": "P1D"}}
        ),
        "looser": rison(P(span=60)),
        "bad_rison": "?q=(a:b",
    }[case]
    if case in ("null", "looser"):
        current_app.config["TIME_RANGE_LIMITS_GLOBAL"] = P(span=45)
    before = snapshot(save_check_objects)

    with freeze_time(NOW):
        response = _dataset_check(client, save_check_objects, query)

    assert snapshot(save_check_objects) == before
    if case == "absent":
        assert response.status_code == 200
        assert [
            (item["slice_name"], item["source"], item["message"])
            for item in response.json["result"]["charts"]
        ] == [
            (
                name,
                "dataset",
                "Range can't be longer than 180 days. This one is 365 days.",
            )
            for name in ("Calls by queue", "Form data line")
        ]
    elif case == "null":
        assert response.status_code == 200
        assert {item["source"] for item in response.json["result"]["charts"]} == {
            "global"
        }
    elif case == "malformed":
        assert response.status_code == 400
        assert response.json == {
            "message": {
                "policy.max_span.quantity": [
                    "max_span.quantity: must be a whole number from 1 to 9999"
                ]
            }
        }
    elif case == "looser":
        assert response.status_code == 200
        result = response.json["result"]
        assert result["field_errors"] == {
            "max_span.quantity": "Can't be longer than the admin limit (45 days)"
        }
        assert result["charts"] == []
        assert result["effective"]["max_span"]["label"] == "45 days"
    else:
        assert response.status_code == 400
        assert response.json == {"message": "Not a valid rison/json argument"}


def test_unchanged_needs_review_policy_has_no_field_errors_dataset(
    save_check_objects: dict[str, Any],  # noqa: F811
    client: Any,
    mocker: MockerFixture,
) -> None:
    from flask import current_app

    from superset.extensions import feature_flag_manager
    from tests.fixtures.time_range_save_check import FLAG_ON, P, rison

    mocker.patch.object(feature_flag_manager, "get_feature_flags", return_value=FLAG_ON)
    current_app.config["TIME_RANGE_LIMITS_GLOBAL"] = P(span=30)

    unchanged = _dataset_check(client, save_check_objects, rison(P(span=180)))
    changed = _dataset_check(client, save_check_objects, rison(P(span=50)))

    assert unchanged.status_code == 200
    assert unchanged.json["result"]["field_errors"] == {}
    assert changed.status_code == 200
    assert changed.json["result"]["field_errors"] == {
        "max_span.quantity": "Can't be longer than the admin limit (30 days)"
    }


def test_save_check_dataset_editor_fields(
    save_check_objects: dict[str, Any],  # noqa: F811
    client: Any,
    mocker: MockerFixture,
) -> None:
    from flask import current_app

    from superset.extensions import feature_flag_manager
    from tests.fixtures.time_range_save_check import FLAG_ON, P, rison

    mocker.patch.object(feature_flag_manager, "get_feature_flags", return_value=FLAG_ON)
    current_app.config["TIME_RANGE_LIMITS_GLOBAL"] = P(span=1, span_grain="P1Y")

    response = _dataset_check(client, save_check_objects, rison(P(span=90)))

    assert response.status_code == 200
    result = response.json["result"]
    assert result["field_errors"] == {}
    assert "stricter_datasets" not in result
    assert result["effective"]["max_span"] == {
        "label": "90 days",
        "constraints": [{"source": "dataset", "quantity": 90, "time_grain": "P1D"}],
    }
    assert result["truncated"] is False


@pytest.mark.parametrize("who", ["admin", "not_editor", "cannot_see"])
def test_save_check_editor_only_dataset(
    save_check_objects: dict[str, Any],  # noqa: F811
    client: Any,
    mocker: MockerFixture,
    who: str,
) -> None:
    from superset.exceptions import SupersetSecurityException
    from superset.extensions import feature_flag_manager, security_manager
    from tests.fixtures.time_range_save_check import DATASET_URL, FLAG_ON

    mocker.patch.object(feature_flag_manager, "get_feature_flags", return_value=FLAG_ON)
    pk = save_check_objects["table"].id
    if who == "not_editor":
        mocker.patch.object(
            security_manager,
            "raise_for_editorship",
            side_effect=SupersetSecurityException(MagicMock()),
        )
    elif who == "cannot_see":
        mocker.patch("superset.datasets.api.DatasetDAO.find_by_id", return_value=None)

    response = client.get(DATASET_URL.format(pk))

    assert (
        response.status_code
        == {"admin": 200, "not_editor": 403, "cannot_see": 404}[who]
    )


def _grant_rls_read_only(mocker: MockerFixture) -> None:
    """
    Mock a role holding ``can_read`` on the RLS permission view registered by
    the RLS REST API, and nothing else on RLS.
    """
    from superset.row_level_security.api import RLSRestApi

    def can_access(permission_name: str, view_name: str) -> bool:
        if view_name.replace(" ", "") == "RowLevelSecurity":
            return (permission_name, view_name) == (
                "can_read",
                RLSRestApi.class_permission_name,
            )
        return True

    mocker.patch.object(security_manager, "can_access", side_effect=can_access)


def _create_dataset_with_rls_rule() -> int:
    from superset.connectors.sqla.models import RowLevelSecurityFilter, SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())
    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(table_name="test_rls_table", database=database)
    rule = RowLevelSecurityFilter(
        name="region",
        filter_type="Regular",
        clause="region = 'east'",
        tables=[dataset],
    )
    db.session.add_all([database, dataset, rule])
    db.session.flush()
    return dataset.id


def test_get_dataset_shows_rls_details_to_rls_readers(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """
    Dataset API: a user who can read RLS rules gets their full details,
    including the clause, on the dataset detail payload.
    """
    _grant_rls_read_only(mocker)
    dataset_id = _create_dataset_with_rls_rule()

    response = client.get(f"/api/v1/dataset/{dataset_id}")

    assert response.status_code == 200
    rls_filters = response.json["result"]["rls_filters"]
    assert [f["clause"] for f in rls_filters] == ["region = 'east'"]


def test_bulk_create_datasets_success(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """POST /api/v1/dataset/bulk returns 200 with per-table results."""
    expected_results = [
        {
            "schema": "public",
            "table_name": "orders",
            "status": "created",
            "uuid": "00000000-0000-0000-0000-000000000001",
            "message": "",
        }
    ]
    mock_cmd = mocker.patch("superset.datasets.api.BulkCreateDatasetsCommand")
    mock_cmd.return_value.run.return_value = expected_results

    response = client.post(
        "/api/v1/dataset/bulk",
        json={"database": 1, "tables": [{"schema": "public", "table_name": "orders"}]},
    )

    assert response.status_code == 200
    assert response.json == {"results": expected_results}


def test_bulk_create_datasets_validation_error(
    client: Any,
    full_api_access: None,
) -> None:
    """POST /api/v1/dataset/bulk returns 400 on invalid request payloads."""
    response = client.post(
        "/api/v1/dataset/bulk",
        json={"database": 1, "tables": []},
    )

    assert response.status_code == 400


def test_bulk_create_datasets_propagates_oauth2_redirect(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """POST /api/v1/dataset/bulk preserves OAuth2RedirectError details."""
    from superset.exceptions import OAuth2RedirectError

    mock_cmd = mocker.patch("superset.datasets.api.BulkCreateDatasetsCommand")
    mock_cmd.return_value.run.side_effect = OAuth2RedirectError(
        url="https://accounts.example.com/auth",
        tab_id="tab-123",
        redirect_uri="https://superset.example.com/oauth2",
    )

    response = client.post(
        "/api/v1/dataset/bulk",
        json={"database": 1, "tables": [{"table_name": "orders"}]},
    )

    assert response.status_code == 403
    errors = response.json["errors"]
    assert errors[0]["extra"]["url"] == "https://accounts.example.com/auth"
    assert errors[0]["extra"]["tab_id"] == "tab-123"


def test_bulk_create_datasets_timeout_returns_408(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """POST /api/v1/dataset/bulk keeps the single create's 408 for timeouts."""
    from superset.errors import ErrorLevel, SupersetErrorType
    from superset.exceptions import SupersetTimeoutException

    mock_cmd = mocker.patch("superset.datasets.api.BulkCreateDatasetsCommand")
    mock_cmd.return_value.run.side_effect = SupersetTimeoutException(
        error_type=SupersetErrorType.BACKEND_TIMEOUT_ERROR,
        message="timed out",
        level=ErrorLevel.ERROR,
    )

    response = client.post(
        "/api/v1/dataset/bulk",
        json={"database": 1, "tables": [{"table_name": "orders"}]},
    )

    assert response.status_code == 408


def test_bulk_create_datasets_unexpected_error_returns_500(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """POST /api/v1/dataset/bulk returns 500 without leaking internal details."""
    mock_cmd = mocker.patch("superset.datasets.api.BulkCreateDatasetsCommand")
    mock_cmd.return_value.run.side_effect = RuntimeError("internal db secret")

    response = client.post(
        "/api/v1/dataset/bulk",
        json={"database": 1, "tables": [{"table_name": "orders"}]},
    )

    assert response.status_code == 500
    assert response.json == {"message": "Fatal error"}


def test_get_dataset_is_not_stored_by_browsers(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Dataset API: the show payload carries data that changes without a new
    dataset version, such as the linked RLS rules, while its ETag only tracks
    the version. Browsers must not store it, or a conditional request answered
    304 hands back a stale payload, e.g. RLS rules that were already unlinked.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(table_name="test_no_store_table", database=database)
    db.session.add(dataset)
    db.session.flush()

    response = client.get(f"/api/v1/dataset/{dataset.id}")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"


def test_put_dataset_marks_and_unmarks_a_cleared_default_datetime_column(
    client: Any,
    full_api_access: None,
    dataset_for_put: Any,
) -> None:
    """
    Clearing the default datetime column records the clear in `extra`, next to
    the keys already there, so a metadata sync leaves it cleared. Setting a
    column again removes the marker.
    """
    from superset.connectors.sqla.models import MAIN_DTTM_COL_CLEARED_KEY, TableColumn

    dataset = dataset_for_put
    dataset.columns = [
        TableColumn(column_name="event_time", is_dttm=True, type="TIMESTAMP")
    ]
    dataset.main_dttm_col = "event_time"
    dataset.extra = json.dumps({"warning_markdown": "careful"})
    db.session.flush()

    response = client.put(f"/api/v1/dataset/{dataset.id}", json={"main_dttm_col": None})
    assert response.status_code == 200
    assert dataset.main_dttm_col is None
    assert dataset.extra_dict == {
        "warning_markdown": "careful",
        MAIN_DTTM_COL_CLEARED_KEY: True,
    }

    response = client.put(
        f"/api/v1/dataset/{dataset.id}", json={"main_dttm_col": "event_time"}
    )
    assert response.status_code == 200
    assert dataset.main_dttm_col == "event_time"
    assert dataset.extra_dict == {"warning_markdown": "careful"}


def _put_date_format(
    client: Any, dataset_id: int, column_id: int, python_date_format: str
) -> Any:
    return client.put(
        f"/api/v1/dataset/{dataset_id}",
        json={
            "columns": [
                {
                    "id": column_id,
                    "column_name": "ds",
                    "is_dttm": True,
                    "python_date_format": python_date_format,
                }
            ]
        },
    )


def _date_format_dataset(sqlalchemy_uri: str) -> Any:
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())
    dataset = SqlaTable(
        table_name="test_put_non_iso_date_format",
        database=Database(
            database_name="date_format_db", sqlalchemy_uri=sqlalchemy_uri
        ),
        columns=[TableColumn(column_name="ds", type="VARCHAR(10)")],
    )
    db.session.add(dataset)
    # Committed, so a rejected PUT's rollback keeps the dataset.
    db.session.commit()
    return dataset


def test_put_dataset_accepts_non_iso_python_date_format(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """
    Dataset API: on PostgreSQL, which parses the column with ``TO_TIMESTAMP``,
    a column's ``python_date_format`` can be set to a non-ISO format such as
    ``%d/%m/%Y``, and a value that isn't a format is still rejected.
    """
    from superset.connectors.sqla.models import TableColumn
    from superset.models.core import Database

    mocker.patch.object(security_manager, "is_admin", return_value=True)
    mocker.patch.object(Database, "get_default_catalog", return_value=None)

    dataset = _date_format_dataset("postgresql://u:p@host/db")
    column_id = dataset.columns[0].id

    response = _put_date_format(client, dataset.id, column_id, "%d/%m/%Y")
    assert response.status_code == 200, response.json
    db.session.expire_all()
    stored = db.session.get(TableColumn, column_id)
    assert stored.python_date_format == "%d/%m/%Y"

    response = _put_date_format(client, dataset.id, column_id, "%d/%m/%Y'")
    assert response.status_code == 422
    assert response.json["errors"][0]["extra"]["messages"] == {
        "columns": {"0": {"python_date_format": ["Invalid date/timestamp format"]}}
    }


def test_put_dataset_rejects_non_iso_python_date_format_on_other_engines(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """
    Dataset API: an engine that can't parse a non-ISO format keeps the
    ISO-only rule, so ``%d/%m/%Y`` is a 422 there while ISO stays accepted.
    """
    from superset.connectors.sqla.models import TableColumn

    mocker.patch.object(security_manager, "is_admin", return_value=True)

    dataset = _date_format_dataset("sqlite://")
    column_id = dataset.columns[0].id

    response = _put_date_format(client, dataset.id, column_id, "%d/%m/%Y")
    assert response.status_code == 422, response.json
    assert "python_date_format" in str(response.json)
    db.session.expire_all()
    assert db.session.get(TableColumn, column_id).python_date_format is None

    response = _put_date_format(client, dataset.id, column_id, "%Y-%m-%d")
    assert response.status_code == 200, response.json


def test_put_dataset_keeps_accepting_a_stored_tz_name_date_format(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """
    ``%Y-%m-%dT%H:%M:%S%Z`` passed the earlier rule, where a naive date renders
    ``%Z`` empty, so a dataset storing it still saves on any engine.
    """
    from superset.connectors.sqla.models import TableColumn

    mocker.patch.object(security_manager, "is_admin", return_value=True)

    dataset = _date_format_dataset("sqlite://")
    column_id = dataset.columns[0].id

    response = _put_date_format(client, dataset.id, column_id, "%Y-%m-%dT%H:%M:%S%Z")
    assert response.status_code == 200, response.json
    db.session.expire_all()
    stored = db.session.get(TableColumn, column_id)
    assert stored.python_date_format == "%Y-%m-%dT%H:%M:%S%Z"


def test_put_dataset_rejects_repoint_that_strands_a_non_iso_date_format(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """
    Moving a PostgreSQL dataset with a ``%d/%m/%Y`` column to an engine that
    can't parse it is a 422, even when the request doesn't mention columns.
    """
    from superset.models.core import Database

    mocker.patch.object(security_manager, "is_admin", return_value=True)
    mocker.patch.object(Database, "get_default_catalog", return_value=None)

    dataset = _date_format_dataset("postgresql://u:p@host/db")
    dataset.columns[0].python_date_format = "%d/%m/%Y"
    other = Database(database_name="other_db", sqlalchemy_uri="sqlite://")
    db.session.add(other)
    db.session.commit()

    response = client.put(
        f"/api/v1/dataset/{dataset.id}", json={"database_id": other.id}
    )
    assert response.status_code == 422, response.json
    assert "python_date_format" in str(response.json)


def test_put_dataset_keeps_saving_a_column_that_omits_its_stored_date_format(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """
    A dataset storing a format its engine can't filter on (saved before these
    checks) still takes an update to another field of that column; setting
    the column's format or type checks it as usual.
    """
    from superset.connectors.sqla.models import TableColumn

    mocker.patch.object(security_manager, "is_admin", return_value=True)

    dataset = _date_format_dataset("sqlite://")
    column = dataset.columns[0]
    column.python_date_format = "%d/%m/%Y"
    db.session.commit()
    column_id = column.id

    response = client.put(
        f"/api/v1/dataset/{dataset.id}",
        json={"columns": [{"id": column_id, "column_name": "ds", "description": "x"}]},
    )
    assert response.status_code == 200, response.json
    db.session.expire_all()
    stored = db.session.get(TableColumn, column_id)
    assert stored.description == "x"
    assert stored.python_date_format == "%d/%m/%Y"

    response = client.put(
        f"/api/v1/dataset/{dataset.id}",
        json={"columns": [{"id": column_id, "column_name": "ds", "type": "TEXT"}]},
    )
    assert response.status_code == 422, response.json
    assert "python_date_format" in str(response.json)


@pytest.mark.parametrize(
    "error",
    [
        SupersetGenericDBErrorException(
            message="002028 (42601): ambiguous column name 'SOME_COLUMN'"
        ),
        SupersetParseError(
            sql="SELECT a. FROM t",
            engine=None,
            message="Error parsing near '.' at line 16:38",
        ),
    ],
    ids=["ambiguous_column", "malformed_sql"],
)
def test_refresh_dataset_with_unrunnable_sql_returns_422(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """Caller-caused SQL errors during a refresh are a 422 with a WARNING,
    not an unhandled 500 logged at ERROR."""
    mocker.patch("superset.datasets.api.RefreshDatasetCommand.run", side_effect=error)

    with caplog.at_level(logging.WARNING):
        response = client.put("/api/v1/dataset/1/refresh")

    assert response.status_code == 422
    assert "Fatal error" not in response.json["message"]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def _wrapped(cause: Exception) -> SupersetGenericDBErrorException:
    try:
        try:
            raise cause
        except Exception as inner:
            raise SupersetGenericDBErrorException(message="wrapped") from inner
    except SupersetGenericDBErrorException as wrapped:
        return wrapped


def test_refresh_dataset_wrapped_programming_error_returns_422(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """A driver ProgrammingError wrapped by get_columns_description is user SQL."""
    from sqlalchemy.exc import ProgrammingError

    mocker.patch(
        "superset.datasets.api.RefreshDatasetCommand.run",
        side_effect=_wrapped(ProgrammingError("SELECT 1", None, Exception("orig"))),
    )

    response = client.put("/api/v1/dataset/1/refresh")

    assert response.status_code == 422


def test_refresh_dataset_wrapped_connection_failure_is_not_422(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """A wrapped connection failure is an outage, not a caller-fixable error."""
    mocker.patch(
        "superset.datasets.api.RefreshDatasetCommand.run",
        side_effect=_wrapped(
            OperationalError("SELECT 1", None, Exception("connection refused"))
        ),
    )

    response = client.put("/api/v1/dataset/1/refresh")

    assert response.status_code != 422
    assert response.status_code >= 400


def test_refresh_dataset_self_referential_cause_is_not_422(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """An unmapped driver error re-raised ``from`` itself still terminates."""
    driver_error = OperationalError("SELECT 1", None, Exception("server closed"))
    driver_error.__cause__ = driver_error
    mocker.patch(
        "superset.datasets.api.RefreshDatasetCommand.run",
        side_effect=_wrapped(driver_error),
    )

    response = client.put("/api/v1/dataset/1/refresh")

    assert response.status_code != 422


def test_refresh_dataset_sqlite_unknown_column_returns_422(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """
    SQLite reports an unknown column as ``sqlite3.OperationalError``, not a
    ProgrammingError. The engine spec maps it to COLUMN_DOES_NOT_EXIST_ERROR,
    so the refresh is a caller-fixable 422, not a 500.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(
        table_name="unknown_column",
        database=database,
        sql="SELECT no_such_col",
    )
    db.session.add(dataset)
    # Committed, as a saved dataset is: the refresh rolls back on failure.
    db.session.commit()
    mocker.patch(
        "superset.commands.dataset.refresh.security_manager.raise_for_editorship"
    )

    response = client.put(f"/api/v1/dataset/{dataset.id}/refresh")

    assert response.status_code == 422
    assert "no_such_col" in response.json["message"]


def test_refresh_dataset_classifies_with_the_command_s_dataset(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """
    Classifying a failed refresh reuses the dataset the command already
    loaded rather than looking it up again.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.daos.dataset import DatasetDAO
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(
        table_name="unknown_column",
        database=database,
        sql="SELECT no_such_col",
    )
    db.session.add(dataset)
    db.session.commit()
    mocker.patch(
        "superset.commands.dataset.refresh.security_manager.raise_for_editorship"
    )
    find_by_id = mocker.spy(DatasetDAO, "find_by_id")

    response = client.put(f"/api/v1/dataset/{dataset.id}/refresh")

    assert response.status_code == 422
    assert find_by_id.call_count == 1


def test_refresh_dataset_sqlite_connection_failure_is_not_422(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    A SQLite OperationalError that is not about the dataset's SQL (here, a
    database file that cannot be opened) is an outage and stays a 500.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())

    missing = tmp_path / "missing_dir" / "db.sqlite"
    database = Database(
        database_name="unreachable_db", sqlalchemy_uri=f"sqlite:///{missing}"
    )
    dataset = SqlaTable(
        table_name="unreachable",
        database=database,
        sql="SELECT 1 AS a",
    )
    db.session.add(dataset)
    # Committed, as a saved dataset is: the refresh rolls back on failure.
    db.session.commit()
    mocker.patch(
        "superset.commands.dataset.refresh.security_manager.raise_for_editorship"
    )

    with caplog.at_level(logging.ERROR):
        response = client.put(f"/api/v1/dataset/{dataset.id}/refresh")

    assert response.status_code == 500
    # The body is masked ("Fatal error"), so check the 500 is for this reason.
    assert any(
        "unable to open database file" in record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR
    )


def test_user_sql_error_types_exclude_connection_errors() -> None:
    """
    A type in both sets would make a refresh report a connection failure as a
    caller-fixable 422.
    """
    from superset.datasets.api import _USER_SQL_ERROR_TYPES
    from superset.mcp_service.constants import CONNECTION_ERROR_TYPES

    assert _USER_SQL_ERROR_TYPES.isdisjoint(CONNECTION_ERROR_TYPES)


SAVED_NOT_REFRESHED = "The dataset was saved, but its columns could not be refreshed"


def _committed_virtual_dataset(
    mocker: MockerFixture, sql: str, sqlalchemy_uri: str = "sqlite://"
) -> Any:
    """A saved virtual dataset the current user may edit and refresh."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship"
    )
    mocker.patch(
        "superset.commands.dataset.refresh.security_manager.raise_for_editorship"
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)
    SqlaTable.metadata.create_all(db.session.get_bind())
    dataset = SqlaTable(
        table_name="override_columns_target",
        database=Database(database_name="my_db", sqlalchemy_uri=sqlalchemy_uri),
        sql=sql,
    )
    db.session.add(dataset)
    # Committed, as a saved dataset is: the refresh rolls back on failure.
    db.session.commit()
    return dataset


def test_put_override_columns_with_unrunnable_sql_returns_422_saying_saved(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """
    The update commits before the column refresh runs, so a refresh that fails
    on the dataset's own SQL must not read as a failed save: same 422 as
    ``/refresh``, a message saying the edit landed, and ``saved: true``.
    """
    dataset = _committed_virtual_dataset(mocker, "SELECT no_such_col")

    response = client.put(
        f"/api/v1/dataset/{dataset.id}?override_columns=true",
        json={"description": "edited"},
    )

    assert response.status_code == 422
    assert response.json["saved"] is True
    assert response.json["message"].startswith(SAVED_NOT_REFRESHED)
    assert "no_such_col" in response.json["message"]
    db.session.expire(dataset)
    assert dataset.description == "edited"


def test_put_override_columns_refresh_failure_returns_saved_etag(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """
    The 422 carries the ETag of the version the update wrote (the refresh
    rolled back and wrote none), so the editor can fix the SQL and save again
    without being refused as a stale tab.
    """
    dataset = _committed_virtual_dataset(mocker, "SELECT no_such_col")

    def info(version_uuid: str) -> EntityVersionInfo:
        return EntityVersionInfo(
            version=0,
            transaction_id=1,
            version_uuid=version_uuid,
            entity_uuid=dataset.uuid,
        )

    with patch(
        "superset.datasets.api.current_entity_version_info",
        side_effect=[info("opened"), info("saved")],
    ):
        response = client.put(
            f"/api/v1/dataset/{dataset.id}?override_columns=true",
            json={"description": "edited"},
            headers={"If-Match": '"opened"'},
        )

    assert response.status_code == 422
    assert response.headers["ETag"] == '"saved"'

    with patch(
        "superset.datasets.api.current_entity_version_info",
        side_effect=[info("saved"), info("saved again")],
    ):
        retry = client.put(
            f"/api/v1/dataset/{dataset.id}",
            json={"description": "edited again"},
            headers={"If-Match": response.headers["ETag"]},
        )

    assert retry.status_code == 200
    db.session.expire(dataset)
    assert dataset.description == "edited again"


def test_put_override_columns_connection_failure_is_not_422(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    tmp_path: Path,
) -> None:
    """
    An outage during the refresh is not reported as the caller's SQL: it keeps
    the status and message the app's error handler gives it. The update is
    committed all the same, so the response says so and carries its ETag, and
    a retry with that ETag is accepted.
    """
    missing = tmp_path / "missing_dir" / "db.sqlite"
    dataset = _committed_virtual_dataset(
        mocker, "SELECT 1 AS a", sqlalchemy_uri=f"sqlite:///{missing}"
    )

    def info(version_uuid: str) -> EntityVersionInfo:
        return EntityVersionInfo(
            version=0,
            transaction_id=1,
            version_uuid=version_uuid,
            entity_uuid=dataset.uuid,
        )

    with patch(
        "superset.datasets.api.current_entity_version_info",
        side_effect=[info("opened"), info("saved")],
    ):
        response = client.put(
            f"/api/v1/dataset/{dataset.id}?override_columns=true",
            json={"description": "edited"},
            headers={"If-Match": '"opened"'},
        )

    assert response.status_code == 400
    assert "unable to open database file" in response.json["errors"][0]["message"]
    assert response.json["saved"] is True
    assert response.headers["ETag"] == '"saved"'
    db.session.expire(dataset)
    assert dataset.description == "edited"

    with patch(
        "superset.datasets.api.current_entity_version_info",
        side_effect=[info("saved"), info("saved again")],
    ):
        retry = client.put(
            f"/api/v1/dataset/{dataset.id}",
            json={"description": "edited again"},
            headers={"If-Match": response.headers["ETag"]},
        )

    assert retry.status_code == 200


def test_put_override_columns_refresh_forbidden_says_saved(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """
    A refresh error the PUT turns into its own response (an update that removes
    the caller as an editor makes the refresh a 403) says the edit was saved.
    """
    from superset.commands.dataset.exceptions import DatasetForbiddenError

    dataset = _committed_virtual_dataset(mocker, "SELECT 1 AS a")
    mocker.patch(
        "superset.datasets.api.RefreshDatasetCommand.run",
        side_effect=DatasetForbiddenError(),
    )

    response = client.put(
        f"/api/v1/dataset/{dataset.id}?override_columns=true",
        json={"description": "edited"},
    )

    assert response.status_code == 403
    assert response.json["saved"] is True


def test_put_failed_update_does_not_say_saved(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """An update that fails before it commits never claims to be saved."""
    from superset.commands.dataset.exceptions import DatasetUpdateFailedError

    dataset = _committed_virtual_dataset(mocker, "SELECT 1 AS a")
    mocker.patch(
        "superset.datasets.api.UpdateDatasetCommand.run",
        side_effect=DatasetUpdateFailedError(),
    )

    response = client.put(
        f"/api/v1/dataset/{dataset.id}?override_columns=true",
        json={"description": "edited"},
    )

    assert response.status_code == 422
    assert "saved" not in response.json
    assert "ETag" not in response.headers


def test_mark_update_saved_leaves_a_non_json_body_alone(app_context: None) -> None:
    """An HTML error page only gets the ETag header."""
    from flask import Response

    from superset.datasets.api import _mark_update_saved

    response = _mark_update_saved(
        Response("<html></html>", status=500, mimetype="text/html"), "saved"
    )

    assert response.get_data(as_text=True) == "<html></html>"
    assert response.headers["ETag"] == '"saved"'


def test_put_override_columns_refresh_failed_error_says_saved(
    session: Session,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """
    ``DatasetRefreshFailedError`` was already a 422 here, but its message
    ("Dataset could not be updated.") read as a failed save after the update
    had committed.
    """
    from superset.commands.dataset.exceptions import DatasetRefreshFailedError

    dataset = _committed_virtual_dataset(mocker, "SELECT 1 AS a")
    mocker.patch(
        "superset.datasets.api.RefreshDatasetCommand.run",
        side_effect=DatasetRefreshFailedError(),
    )

    response = client.put(
        f"/api/v1/dataset/{dataset.id}?override_columns=true",
        json={"description": "edited"},
    )

    assert response.status_code == 422
    assert response.json["saved"] is True
    assert response.json["message"].startswith(SAVED_NOT_REFRESHED)


def test_is_user_sql_error_survives_unreadable_database_name(
    mocker: MockerFixture,
) -> None:
    """
    Reading the database's name can fail too (an expired row after the
    refresh's rollback); the classifier falls back to no name rather than
    turning the original error into a different one.
    """
    from superset.datasets.api import _is_user_sql_error

    database = MagicMock()
    type(database).database_name = mocker.PropertyMock(
        side_effect=OperationalError("SELECT", None, Exception("gone"))
    )
    database.db_engine_spec.extract_errors.return_value = []

    assert (
        _is_user_sql_error(
            _wrapped(OperationalError("SELECT 1", None, Exception("boom"))), database
        )
        is False
    )
    database.db_engine_spec.extract_errors.assert_called_once()
    assert (
        database.db_engine_spec.extract_errors.call_args.kwargs["database_name"] is None
    )


def test_refresh_engine_spec_falls_back_to_none() -> None:
    """An engine spec that can't be resolved means no message-based mapping."""
    from superset.datasets.api import _refresh_engine_spec

    database = MagicMock()
    type(database).db_engine_spec = property(
        lambda self: (_ for _ in ()).throw(RuntimeError("no spec"))
    )

    assert _refresh_engine_spec(database) is None
    assert _refresh_engine_spec(None) is None


def test_refreshed_database_falls_back_to_none() -> None:
    """A dataset whose database can't be read back gives no database."""
    from superset.datasets.api import _refreshed_database

    command = MagicMock()
    type(command.model).database = property(
        lambda self: (_ for _ in ()).throw(RuntimeError("expired"))
    )
    assert _refreshed_database(command) is None

    command.model = None
    assert _refreshed_database(command) is None


@pytest.mark.parametrize(
    "exception_name, expected_status",
    [("DatasetAccessDeniedError", 403), ("DatasetDuplicateFailedError", 422)],
)
def test_duplicate_dataset_maps_command_errors(
    client: Any,
    full_api_access: None,
    exception_name: str,
    expected_status: int,
) -> None:
    """Duplicate errors get their own status instead of a 500 "Fatal error"."""
    from superset.commands.dataset import exceptions

    with patch(
        "superset.datasets.api.DuplicateDatasetCommand.run",
        side_effect=getattr(exceptions, exception_name)(),
    ):
        response = client.post(
            "/api/v1/dataset/duplicate",
            json={"base_model_id": 1, "table_name": "copy"},
        )

    assert response.status_code == expected_status

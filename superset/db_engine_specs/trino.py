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
from __future__ import annotations

import contextlib
import logging
import math
import re
import threading
import time
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any, TYPE_CHECKING

import requests
from flask import copy_current_request_context, current_app as app, Flask, g
from flask_babel import gettext as __, lazy_gettext as _
from marshmallow import fields
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.engine.url import URL
from sqlalchemy.exc import NoSuchTableError
from sqlalchemy.types import DECIMAL, TypeEngine

from superset import cache_manager, db
from superset.common.db_query_status import QueryStatus
from superset.constants import QUERY_CANCEL_KEY, QUERY_EARLY_CANCEL_KEY
from superset.db_engine_specs.base import (
    BaseEngineSpec,
    BasicParametersMixin,
    BasicParametersSchema,
    BasicParametersType,
    convert_inspector_columns,
    DatabaseCategory,
)
from superset.db_engine_specs.exceptions import (
    SupersetDBAPIConnectionError,
    SupersetDBAPIDatabaseError,
    SupersetDBAPIOperationalError,
    SupersetDBAPIProgrammingError,
)
from superset.db_engine_specs.presto import PrestoBaseEngineSpec
from superset.errors import SupersetErrorType
from superset.models.sql_lab import Query
from superset.sql.parse import Table
from superset.superset_typing import ResultSetColumnType
from superset.utils import json
from superset.utils.core import create_ssl_cert_file, get_user_agent, QuerySource
from superset.utils.dates import now_as_float

if TYPE_CHECKING:
    from superset.models.core import Database

    with contextlib.suppress(ImportError):  # trino may not be installed
        from trino.dbapi import Cursor

logger = logging.getLogger(__name__)


def _copy_containers(value: Any, memo: dict[int, Any]) -> Any:
    """
    Copy plain ``dict``, ``list``, ``set`` and ``tuple`` values, recursively.

    Anything else, including subclasses of those types, is returned as is, so
    objects that must not be copied (such as SQLAlchemy models) stay shared.

    ``memo`` maps the ``id()`` of each container already copied to its copy, so
    cycles end and a container referenced twice stays one object.
    """
    if id(value) in memo:
        return memo[id(value)]

    value_type = type(value)
    if value_type is dict:
        copied_dict = memo[id(value)] = {}
        for key, item in value.items():
            copied_dict[key] = _copy_containers(item, memo)
        return copied_dict
    if value_type is list:
        copied_list = memo[id(value)] = []
        for item in value:
            copied_list.append(_copy_containers(item, memo))
        return copied_list
    if value_type is tuple:
        copied_tuple = tuple(_copy_containers(item, memo) for item in value)
        # If the tuple is part of a cycle, copying its items already stored a copy.
        return memo.setdefault(id(value), copied_tuple)
    if value_type is set:
        return memo.setdefault(id(value), set(value))
    return value


try:
    # since trino is an optional dependency, we need to handle the ImportError
    from trino.exceptions import HttpError
except ImportError:
    HttpError = Exception


# Trino reports bad credentials as ``error 401: b'Access Denied: ...'`` (or an
# ``Authentication failed`` message from some authenticators).
ACCESS_DENIED_REGEX = re.compile(r"error 401|Authentication failed")
# Password authentication is only accepted over HTTPS. Depending on the trino
# client version this surfaces from the client or from the coordinator.
TLS_REQUIRED_REGEX = re.compile(
    r"cannot use authentication with HTTP"
    r"|(TLS|SSL|HTTPS)[^\n]{0,40}required"
    r"|over HTTP is not enabled"
    r"|insecure communication",
    re.IGNORECASE,
)
CERTIFICATE_VERIFY_REGEX = re.compile(
    r"CERTIFICATE_VERIFY_FAILED|certificate verify failed|self[- ]signed certificate",
    re.IGNORECASE,
)
CATALOG_NOT_FOUND_REGEX = re.compile(
    r"Catalog '(?P<catalog>[^']*)' (?:does not exist|not found)",
    re.IGNORECASE,
)
CATALOG_NOT_FOUND_CODE_REGEX = re.compile(r"CATALOG_NOT_FOUND")


class TrinoParametersSchema(BasicParametersSchema):
    # For Trino the "database" component of the SQLAlchemy URI is the catalog:
    #   trino://user[:password]@host:port/<catalog>[/schema]
    # so relabel the generic "database" field accordingly for the dynamic form.
    database = fields.String(
        required=True,
        metadata={"description": _("Catalog name")},
    )


class TrinoEngineSpec(BasicParametersMixin, PrestoBaseEngineSpec):
    engine = "trino"
    engine_name = "Trino"
    allows_alias_to_source_column = False
    supports_grouping_sets = True
    # The client sets queryId after its first request, then blocks in
    # execute() until rows arrive or the query ends.
    has_query_id_during_execute = True

    # Dynamic connection ("new") form. Trino's SQLAlchemy dialect registers a
    # single ``trino`` dialect whose reported ``driver`` is ``rest``, so
    # ``default_driver`` must be ``rest`` for ``/api/v1/database/available/`` to
    # advertise the form. The built URI stays driverless (``trino://...``)
    # because ``trino+rest://`` is not a loadable SQLAlchemy plugin; see
    # ``build_sqlalchemy_uri`` below.
    default_driver = "rest"
    parameters_schema = TrinoParametersSchema()
    sqlalchemy_uri_placeholder = "trino://user:password@host:port/catalog[/schema]"

    # The form's encryption toggle maps to Trino's http/https scheme. The Trino
    # dialect ignores the URI scheme and reads ``http_scheme`` from
    # ``connect_args`` instead, so the toggle is round-tripped through a
    # ``protocol`` query parameter (via ``encryption_parameters``) and
    # translated back into ``connect_args`` in ``adjust_engine_params``.
    encryption_parameters = {"protocol": "https"}

    encrypted_extra_sensitive_fields = {
        **PrestoBaseEngineSpec.encrypted_extra_sensitive_fields,
        "$.oauth2_client_info.secret": "OAuth2 client secret",
    }

    # Trino's DBAPI driver can return DECIMAL columns as plain strings
    # (e.g. when a value's precision/scale can't be inferred from the
    # column type alone), which later breaks numeric post-processing
    # (e.g. pivot with a mean aggregate). Coerce them back to Decimal.
    column_type_mutators: dict[TypeEngine, Callable[[Any], Any]] = {
        **PrestoBaseEngineSpec.column_type_mutators,
        DECIMAL: lambda val: Decimal(val) if isinstance(val, str) else val,
    }

    # The full set of columns Trino's "<table>$partitions" exposes for an
    # Iceberg table. The real partition keys are nested in the "partition" ROW,
    # so none of these are user partition columns.
    iceberg_partitions_metadata_columns = frozenset(
        {"partition", "record_count", "file_count", "total_size", "data"}
    )
    # Always present for Iceberg; used as the positive signal so we don't act on
    # a table that merely happens to share one of the names above.
    iceberg_partitions_signature_columns = frozenset(
        {"record_count", "file_count", "total_size"}
    )

    metadata = {
        "description": (
            "Trino is a distributed SQL query engine for big data analytics."
        ),
        "logo": "trino.png",
        "homepage_url": "https://trino.io/",
        "categories": [DatabaseCategory.QUERY_ENGINES, DatabaseCategory.OPEN_SOURCE],
        "pypi_packages": ["trino"],
        "install_instructions": 'pip install "apache-superset[trino]"',
        "connection_string": "trino://{username}:{password}@{hostname}:{port}/{catalog}",
        "default_port": 8080,
        "parameters": {
            "username": "Trino username",
            "password": "Trino password (if authentication is enabled)",
            "hostname": "Trino coordinator hostname",
            "port": "Trino coordinator port (default 8080)",
            "catalog": "Catalog name",
        },
        "notes": (
            "In the connection form, enter the host, port, catalog name, "
            "username and password (the password is only needed when "
            "authentication is enabled). Clicking Connect also checks that "
            "the catalog exists on the server. Turn on the SSL toggle "
            "to connect over HTTPS; Trino requires this when a password is "
            "used, and TLS-enabled clusters usually listen on port 443 "
            "instead of 8080. If the server uses a private CA or a "
            "self-signed certificate, paste the CA certificate (PEM) into "
            "the Root certificate field that appears when SSL is on. "
            "Creating a connection enumerates catalogs and schemas to register "
            "permissions. For updates to an existing connection with many catalogs, "
            "set SYNC_DB_PERMISSIONS_IN_ASYNC_MODE = True in superset_config.py "
            "and run a Celery worker to synchronize permissions in the background."
        ),
        "drivers": [
            {
                "name": "trino",
                "pypi_package": "trino",
                "connection_string": (
                    "trino://{username}:{password}@{hostname}:{port}/{catalog}"
                ),
                "is_recommended": True,
            },
        ],
        "compatible_databases": [
            {
                "name": "Starburst Galaxy",
                "description": (
                    "Starburst Galaxy is a fully-managed cloud analytics platform "
                    "built on Trino. It provides data lake analytics with "
                    "enterprise security and governance."
                ),
                "logo": "starburst.png",
                "homepage_url": "https://www.starburst.io/platform/starburst-galaxy/",
                "categories": [
                    DatabaseCategory.QUERY_ENGINES,
                    DatabaseCategory.CLOUD_DATA_WAREHOUSES,
                    DatabaseCategory.HOSTED_OPEN_SOURCE,
                ],
                "pypi_packages": ["trino"],
                "connection_string": (
                    "trino://{username}:{password}@{host}:{port}/{catalog}"
                ),
                "parameters": {
                    "username": "Starburst Galaxy username (email/role)",
                    "password": "Starburst Galaxy password or token",
                    "host": "Your Galaxy cluster hostname",
                    "port": "Port (default 443)",
                    "catalog": "Catalog name",
                },
                "docs_url": "https://docs.starburst.io/starburst-galaxy/",
            },
            {
                "name": "Starburst Enterprise",
                "description": (
                    "Starburst Enterprise is a self-managed Trino distribution "
                    "with enterprise features, security, and support."
                ),
                "logo": "starburst.png",
                "homepage_url": "https://www.starburst.io/platform/starburst-enterprise/",
                "categories": [
                    DatabaseCategory.QUERY_ENGINES,
                    DatabaseCategory.HOSTED_OPEN_SOURCE,
                ],
                "pypi_packages": ["trino"],
                "connection_string": (
                    "trino://{username}:{password}@{hostname}:{port}/{catalog}"
                ),
                "docs_url": "https://docs.starburst.io/",
            },
        ],
    }

    custom_errors: dict[
        re.Pattern[str], tuple[str, SupersetErrorType, dict[str, Any]]
    ] = {
        ACCESS_DENIED_REGEX: (
            _("Trino denied access. Check that the username and password are correct."),
            SupersetErrorType.CONNECTION_ACCESS_DENIED_ERROR,
            {"invalid": ["username", "password"]},
        ),
        TLS_REQUIRED_REGEX: (
            _(
                "Trino requires an encrypted connection when a password is used. "
                "Turn on SSL and check that the port serves HTTPS (usually 443)."
            ),
            SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
            {"invalid": ["encryption"]},
        ),
        CERTIFICATE_VERIFY_REGEX: (
            _(
                "The Trino server's SSL certificate could not be verified. If it "
                "was issued by a private CA or is self-signed, add the CA "
                "certificate under Root certificate."
            ),
            SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
            {"invalid": ["encryption"]},
        ),
        CATALOG_NOT_FOUND_REGEX: (
            _(
                "The catalog '%(catalog)s' does not exist on this Trino server. "
                "Check the Catalog name."
            ),
            SupersetErrorType.CONNECTION_UNKNOWN_DATABASE_ERROR,
            {"invalid": ["database"]},
        ),
        CATALOG_NOT_FOUND_CODE_REGEX: (
            _(
                "The catalog does not exist on this Trino server. Check the "
                "Catalog name."
            ),
            SupersetErrorType.CONNECTION_UNKNOWN_DATABASE_ERROR,
            {"invalid": ["database"]},
        ),
    }

    @classmethod
    def validate_connection_target(cls, database: Database, conn: Any) -> None:
        """
        Check that the catalog named in the URI exists on the server.

        The connection test (``SELECT 1``) never touches the catalog, so a
        mistyped one would otherwise pass and only fail later in SQL Lab. The
        catalog is the first path segment; anything after it is the schema.
        """
        # pylint: disable=import-outside-toplevel
        from superset.databases.utils import make_url_safe

        url = make_url_safe(database.sqlalchemy_uri_decrypted)
        if not url.database:
            return
        catalog = url.database.split("/", 1)[0]

        cursor = conn.cursor()
        try:
            cursor.execute("SHOW CATALOGS")
            catalogs = {str(row[0]).lower() for row in cursor.fetchall()}
        finally:
            cursor.close()

        if catalog.lower() not in catalogs:
            raise SupersetDBAPIProgrammingError(f"Catalog '{catalog}' does not exist")

    # OAuth 2.0
    supports_oauth2 = True
    oauth2_token_request_type = "data"  # noqa: S105

    @classmethod
    def build_sqlalchemy_uri(
        cls,
        parameters: BasicParametersType,
        encrypted_extra: dict[str, str] | None = None,
    ) -> str:
        """
        Build the SQLAlchemy URI from the dynamic form parameters.

        Mirrors ``BasicParametersMixin.build_sqlalchemy_uri`` but forces the
        driverless ``trino`` scheme: ``default_driver`` is ``rest`` only so the
        connection form is advertised, and ``trino+rest://`` is not a loadable
        SQLAlchemy dialect.
        """
        # make a copy so that we don't update the original
        query = parameters.get("query", {}).copy()
        if parameters.get("encryption"):
            query.update(cls.encryption_parameters)

        return URL.create(
            cls.engine,
            username=parameters.get("username"),
            password=parameters.get("password"),
            host=parameters["host"],
            port=parameters["port"],
            database=parameters["database"],
            query=query,
        ).render_as_string(hide_password=False)

    @classmethod
    def adjust_engine_params(
        cls,
        uri: URL,
        connect_args: dict[str, Any],
        catalog: str | None = None,
        schema: str | None = None,
    ) -> tuple[URL, dict[str, Any]]:
        # The dynamic form's encryption toggle is stored as a ``protocol`` query
        # parameter (see ``encryption_parameters``). The Trino dialect reads the
        # scheme from ``connect_args["http_scheme"]``, not from the URI, so
        # translate it here and drop the parameter from the URI.
        if protocol := uri.query.get("protocol"):
            uri = uri.set(
                query={
                    key: value for key, value in uri.query.items() if key != "protocol"
                }
            )
            # Deliberate: an explicit ``http_scheme`` already set via
            # ``engine_params``/``connect_args`` takes precedence over the
            # SSL/Encrypt toggle, so advanced users can override it.
            connect_args.setdefault("http_scheme", protocol)

        return super().adjust_engine_params(uri, connect_args, catalog, schema)

    @classmethod
    def needs_oauth2(cls, ex: Exception) -> bool:
        """
        Check if the exception indicates that OAuth2 authentication is required.

        Trino returns an HTTP 401 error when the access token is missing or expired.
        """
        return (
            bool(g)
            and hasattr(g, "user")
            and isinstance(ex, HttpError)
            and "error 401" in str(ex)
        )

    @classmethod
    def _filter_iceberg_partition_indexes(
        cls,
        indexes: list[dict[str, Any]] | None,
    ) -> list[dict[str, Any]]:
        """
        Drop Iceberg "$partitions" metadata indexes.

        A partition index is recognized as Iceberg metadata only when it carries
        the signature columns *and* every one of its columns is a known metadata
        field. Requiring the latter means an index with any real partition key
        (e.g. a Hive table partitioned on "ds" that also has a column named
        "record_count") is left untouched. Such an index has no real partition
        keys, so it's dropped entirely; all other indexes pass through unchanged.

        :param indexes: the indexes associated with a table
        :returns: the indexes with Iceberg metadata indexes removed
        """
        filtered_indexes = []
        for index in indexes or []:
            column_names = set(index.get("column_names") or [])
            is_iceberg_metadata = (
                index.get("name") == "partition"
                and cls.iceberg_partitions_signature_columns <= column_names
                and column_names <= cls.iceberg_partitions_metadata_columns
            )
            if not is_iceberg_metadata:
                filtered_indexes.append(index)

        return filtered_indexes

    @classmethod
    def get_extra_table_metadata(
        cls,
        database: Database,
        table: Table,
    ) -> dict[str, Any]:
        metadata = {}

        if indexes := cls._filter_iceberg_partition_indexes(
            database.get_indexes(table)
        ):
            col_names, latest_parts = cls.latest_partition(
                database,
                table,
                show_first=True,
                indexes=indexes,
            )

            partition_values: Sequence[str | None]
            if latest_parts:
                partition_values = latest_parts
            else:
                partition_values = [None] * len(col_names)

            metadata["partitions"] = {
                "cols": sorted(  # noqa: C414
                    list(
                        {
                            column_name
                            for index in indexes
                            if index.get("name") == "partition"
                            for column_name in index.get("column_names", [])
                        }
                    )
                ),
                "latest": dict(zip(col_names, partition_values, strict=False)),
                "partitionQuery": cls._partition_query(
                    table=table,
                    indexes=indexes,
                    database=database,
                ),
            }

        if database.has_view(Table(table.table, table.schema)):
            with database.get_inspector(
                catalog=table.catalog,
                schema=table.schema,
            ) as inspector:
                metadata["view"] = inspector.get_view_definition(
                    table.table,
                    table.schema,
                )

        return metadata

    @classmethod
    def impersonate_user(
        cls,
        database: Database,
        username: str | None,
        user_token: str | None,
        url: URL,
        engine_kwargs: dict[str, Any],
    ) -> tuple[URL, dict[str, Any]]:
        if username is None:
            return url, engine_kwargs

        backend_name = url.get_backend_name()
        connect_args = engine_kwargs.setdefault("connect_args", {})
        if backend_name == "trino":
            connect_args["user"] = username
            if user_token is not None:
                http_session = requests.Session()
                http_session.headers.update({"Authorization": f"Bearer {user_token}"})
                # Persists `verify` to the new `http_session`
                if "verify" in connect_args:
                    http_session.verify = connect_args["verify"]
                connect_args["http_session"] = http_session

        return url, engine_kwargs

    @classmethod
    def get_allow_cost_estimate(cls, extra: dict[str, Any]) -> bool:
        return True

    @classmethod
    def get_tracking_url(cls, cursor: Cursor) -> str | None:
        try:
            return cursor.info_uri
        except AttributeError:
            with contextlib.suppress(AttributeError):
                conn = cursor.connection
                # pylint: disable=protected-access, line-too-long
                return f"{conn.http_scheme}://{conn.host}:{conn.port}/ui/query.html?{cursor._query.query_id}"
        return None

    @classmethod
    def handle_cursor(cls, cursor: Cursor, query: Query) -> None:
        """
        Handle a trino client cursor.

        WARNING: if you execute a query, it will block until complete and you
        will not be able to handle the cursor until complete. Use
        `execute_with_cursor` instead, to handle this asynchronously.
        """

        execute_result = getattr(cursor, "_execute_result", None)
        execute_event = getattr(cursor, "_execute_event", None)

        # Adds the executed query id to the extra payload so the query can be cancelled
        cancel_query_id = cursor.query_id
        logger.debug("Query %d: queryId %s found in cursor", query.id, cancel_query_id)
        query.set_extra_json_key(key=QUERY_CANCEL_KEY, value=cancel_query_id)

        if tracking_url := cls.get_tracking_url(cursor):
            query.tracking_url = tracking_url

        db.session.commit()  # pylint: disable=consider-using-transaction

        super().handle_cursor(cursor=cursor, query=query)

        terminal_states = {"FINISHED", "FAILED", "CANCELED"}
        state = "QUEUED"
        progress = 0.0
        poll_interval = app.config["DB_POLL_INTERVAL_SECONDS"].get(cls.engine, 1)
        max_wait_time = app.config.get("SQLLAB_ASYNC_TIME_LIMIT_SEC", 21600)
        start_time = time.time()
        while state not in terminal_states:
            if time.time() - start_time > max_wait_time:
                logger.warning("Query %d: Progress polling timed out", query.id)
                break
            # Check for errors raised in execute_thread
            if execute_result is not None and execute_result.get("error"):
                break

            # Check if execute_event is set (thread completed)
            if execute_event is not None and execute_event.is_set():
                break

            # if query cancelation was requested prior to the handle_cursor call, but
            # the query was still executed, trigger the actual query cancelation now
            if query.extra.get(QUERY_EARLY_CANCEL_KEY) or query.status in [
                QueryStatus.STOPPED,
                QueryStatus.TIMED_OUT,
            ]:
                cls._cancel_requested_query(cursor, query, cancel_query_id)
                break

            needs_commit = False
            info = getattr(cursor, "stats", {}) or {}
            state = info.get("state", "UNKNOWN")
            completed_splits = float(info.get("completedSplits", 0))
            total_splits = float(info.get("totalSplits", 1) or 1)
            progress = math.floor((completed_splits / (total_splits or 1)) * 100)
            progress_text = {
                "PLANNING": __("Scheduled"),
                "QUEUED": __("Queued"),
            }.get(state, state)

            if progress != query.progress:
                query.progress = progress
                needs_commit = True
            if progress_text != query.extra.get("progress_text"):
                query.set_extra_json_key(key="progress_text", value=progress_text)
                needs_commit = True

            if needs_commit:
                db.session.commit()  # pylint: disable=consider-using-transaction

            time.sleep(poll_interval)

    @classmethod
    def _cancel_requested_query(
        cls, cursor: Cursor, query: Query, cancel_query_id: str
    ) -> None:
        """
        Kill a query whose stop or timeout ``handle_cursor`` observed.

        A stop requested before the query ID was published only left the
        early-cancel flag, and this kill is what carries it out. STOPPED is
        recorded before the killed statement raises, so the error handler keeps
        it instead of writing FAILED. Nothing is recorded if the kill failed.
        """
        cancelled = cls.cancel_query(
            cursor=cursor,
            query=query,
            cancel_query_id=cancel_query_id,
        )
        if cancelled and query.status not in (
            QueryStatus.STOPPED,
            QueryStatus.TIMED_OUT,
        ):
            query.status = QueryStatus.STOPPED
            if not query.end_time:
                query.end_time = now_as_float()
            db.session.commit()  # pylint: disable=consider-using-transaction

    @classmethod
    def execute_with_cursor(
        cls,
        cursor: Cursor,
        sql: str,
        query: Query,
    ) -> None:
        """
        Trigger execution of a query and handle the resulting cursor.

        Trino's client blocks until the query is complete, so we need to run it
        in another thread and invoke `handle_cursor` to poll for the query ID
        to appear on the cursor in parallel.
        """
        # Fetch the query ID beforehand, since it might fail inside the thread due to
        # how the SQLAlchemy session is handled.
        query_id = query.id
        query_database = query.database

        execute_result: dict[str, Any] = {}
        execute_event = threading.Event()

        # Snapshot ``g`` here, before the worker starts, so the request thread
        # can't change it mid-copy. Plain containers are copied so the worker
        # can't mutate the request's dicts, lists and sets in place; other
        # values (``g.user`` and other session-bound models) stay shared.
        g_values = _copy_containers(g.__dict__, {})

        @copy_current_request_context
        def _execute(
            results: dict[str, Any],
            event: threading.Event,
            app: Flask,
            g_copy: dict[str, Any],
        ) -> None:
            logger.debug("Query %d: Running query: %s", query_id, sql)

            try:
                # Flask contexts are local to the thread that handles the request.
                # When you spawn a new thread, it does not inherit the contexts
                # from the parent thread,
                # meaning the g object and other context-bound variables are not
                # accessible
                with app.app_context():
                    for key, value in g_copy.items():
                        setattr(g, key, value)
                    cls.execute(cursor, sql, query_database)
            # BaseException too: a worker that dies with SystemExit or similar
            # must be re-raised in the caller, not reported as a finished query.
            except BaseException as ex:  # pylint: disable=broad-except
                results["error"] = ex
            finally:
                event.set()

        execute_thread = threading.Thread(
            target=_execute,
            args=(
                execute_result,
                execute_event,
                app._get_current_object(),  # pylint: disable=protected-access
                g_values,
            ),
        )
        execute_thread.start()

        # Wait for the thread to start before continuing
        time.sleep(0.1)
        # Wait for a query ID to be available before handling the cursor, as
        # it's required by that method; it may never become available on error.
        while not cursor.query_id and not execute_event.is_set():
            time.sleep(0.1)

        # Pass additional attributes to check whether an error occurred in the
        # execute thread running in parallel while updating progress through the cursor.
        cursor._execute_result = execute_result
        cursor._execute_event = execute_event
        logger.debug("Query %d: Handling cursor", query_id)
        cls.handle_cursor(cursor, query)

        # Block until the query completes; same behaviour as the client itself
        logger.debug("Query %d: Waiting for query to complete", query_id)
        execute_event.wait()

        # Unfortunately we'll mangle the stack trace due to the thread, but
        # throwing the original exception allows mapping database errors as normal
        if err := execute_result.get("error"):
            if isinstance(err, Exception):
                raise err
            # A non-Exception (SystemExit, gevent's Timeout) would skip the
            # callers' ``except Exception`` handlers, leaving the query unmarked
            # and possibly ending a Celery worker, so fail it the normal way.
            raise RuntimeError("Trino query thread exited unexpectedly") from err

    @classmethod
    def get_chart_cursor(cls, connection: Any, database: Database) -> Cursor:
        """Publish a chart's query ID on the thread executing the Trino request.

        Trino 0.340+ invokes stats_callback after assigning queryId and before
        waiting for rows. Use that supported hook only for synchronous Stop;
        SQL Lab, async tasks and other cursor callers keep their existing path.
        """
        from superset.tasks.query_cancel import (
            CursorPhase,
            get_chart_query_stop_sink,
            notify_cursor,
        )

        sink = get_chart_query_stop_sink()
        # Only the native trino client accepts stats_callback (PyHive doesn't).
        if sink is None or database.driver != "rest":
            return connection.cursor()

        published_id: str | None = None

        def on_stats(stats: dict[str, Any]) -> None:
            nonlocal published_id
            # A retained cursor must never publish into a later chart's scope.
            if get_chart_query_stop_sink() is not sink:
                return
            query_id = stats.get("queryId")
            if query_id and query_id != published_id:
                published_id = query_id
                notify_cursor(cursor, database, CursorPhase.SUBMITTED)

        cursor = connection.cursor(stats_callback=on_stats)
        return cursor

    @classmethod
    def get_cancel_query_id(cls, cursor: Cursor, query: Query) -> str | None:
        """
        Return the Trino queryId of the cursor's running query.

        It is ``None`` until execution has started, so callers that ask before
        executing (SQL Lab, chart-data tasks) record nothing and keep using
        ``handle_cursor``. Another thread can read it while ``execute`` blocks.

        :param cursor: Trino DB-API cursor
        :param query: Query instance (unused)
        :return: Trino queryId, or None before execution
        """
        return cursor.query_id

    @classmethod
    def prepare_cancel_query(cls, query: Query) -> None:
        """Stage early-cancel intent for the caller's guarded stop transaction."""
        if QUERY_CANCEL_KEY not in query.extra:
            query.set_extra_json_key(QUERY_EARLY_CANCEL_KEY, True)

    @classmethod
    def cancel_query(cls, cursor: Cursor, query: Query, cancel_query_id: str) -> bool:
        """
        Cancel query in the underlying database.

        :param cursor: New cursor instance to the db of the query
        :param query: Query instance
        :param cancel_query_id: Trino `queryId`
        :return: True if query cancelled successfully, False otherwise
        """
        # Validate cancel_query_id to prevent SQL injection
        # Trino query IDs look like yyyymmdd_hhmmss_nnnnn_xxxxx
        # (alphanumeric with underscores)
        if not cls.validate_cancel_query_id(cancel_query_id, r"^[a-zA-Z0-9_]+$"):
            return False

        try:
            cursor.execute(
                f"CALL system.runtime.kill_query(query_id => '{cancel_query_id}',"
                "message => 'Query cancelled by Superset')"
            )
            cursor.fetchall()  # needed to trigger the call
        except Exception:  # pylint: disable=broad-except
            return False

        return True

    @staticmethod
    def get_extra_params(
        database: Database, source: QuerySource | None = None
    ) -> dict[str, Any]:
        """
        Some databases require adding elements to connection parameters,
        like passing certificates to `extra`. This can be done here.

        :param database: database instance from which to extract extras
        :param source: in which context is the connection needed
        :raises CertificateException: If certificate is not valid/unparseable
        """
        extra: dict[str, Any] = BaseEngineSpec.get_extra_params(database, source)
        engine_params: dict[str, Any] = extra.setdefault("engine_params", {})
        connect_args: dict[str, Any] = engine_params.setdefault("connect_args", {})
        user_agent = get_user_agent(database, source)

        connect_args.setdefault("source", user_agent)

        if database.server_cert:
            connect_args["http_scheme"] = "https"
            connect_args["verify"] = create_ssl_cert_file(database.server_cert)

        return extra

    @staticmethod
    def update_params_from_encrypted_extra(
        database: Database,
        params: dict[str, Any],
    ) -> None:
        if not database.encrypted_extra:
            return
        try:
            encrypted_extra = json.loads(database.encrypted_extra)
            auth_method = encrypted_extra.pop("auth_method", None)
            auth_params = encrypted_extra.pop("auth_params", {})
            if not auth_method:
                return

            connect_args = params.setdefault("connect_args", {})
            connect_args["http_scheme"] = "https"
            # pylint: disable=import-outside-toplevel
            if auth_method == "basic":
                from trino.auth import BasicAuthentication as trino_auth  # noqa
            elif auth_method == "kerberos":
                from trino.auth import KerberosAuthentication as trino_auth  # noqa
            elif auth_method == "certificate":
                from trino.auth import CertificateAuthentication as trino_auth  # noqa
            elif auth_method == "jwt":
                from trino.auth import JWTAuthentication as trino_auth  # noqa
            else:
                allowed_extra_auths = app.config["ALLOWED_EXTRA_AUTHENTICATIONS"].get(
                    "trino", {}
                )
                if auth_method in allowed_extra_auths:
                    trino_auth = allowed_extra_auths.get(auth_method)
                else:
                    raise ValueError(
                        f"For security reason, custom authentication '{auth_method}' "
                        f"must be listed in 'ALLOWED_EXTRA_AUTHENTICATIONS' config"
                    )

            connect_args["auth"] = trino_auth(**auth_params)
        except json.JSONDecodeError as ex:
            logger.error(ex, exc_info=True)
            raise

    @classmethod
    def get_dbapi_mapped_exception(cls, exception: Exception) -> Exception:
        """
        Keep an HTTP 401 as the raw ``HttpError``: the OAuth2 refresh and retry
        wrappers recognize it through ``needs_oauth2``, which a mapped Superset
        exception would no longer satisfy.
        """
        if cls.needs_oauth2(exception):
            return exception
        return super().get_dbapi_mapped_exception(exception)

    @classmethod
    def get_dbapi_exception_mapping(cls) -> dict[type[Exception], type[Exception]]:
        # pylint: disable=import-outside-toplevel
        from requests import exceptions as requests_exceptions
        from trino import exceptions as trino_exceptions

        static_mapping: dict[type[Exception], type[Exception]] = {
            requests_exceptions.ConnectionError: SupersetDBAPIConnectionError,
        }

        class _CustomMapping(dict[type[Exception], type[Exception]]):
            def get(  # type: ignore[override]
                self, item: type[Exception], default: type[Exception] | None = None
            ) -> type[Exception] | None:
                if static := static_mapping.get(item):
                    return static
                if issubclass(item, trino_exceptions.HttpError):
                    return SupersetDBAPIConnectionError
                if issubclass(item, trino_exceptions.InternalError):
                    return SupersetDBAPIDatabaseError
                if issubclass(item, trino_exceptions.OperationalError):
                    return SupersetDBAPIOperationalError
                if issubclass(item, trino_exceptions.ProgrammingError):
                    return SupersetDBAPIProgrammingError
                return default

        return _CustomMapping()

    # ROW levels expanded below a top-level column. Anything deeper is returned
    # as its unexpanded ROW column, which bounds both the recursion and the
    # number of columns listed. A type too deep for the dialect to parse never
    # gets this far; `get_columns` handles that.
    _MAX_ROW_EXPANSION_DEPTH = 100

    @classmethod
    def _expand_columns(
        cls, col: ResultSetColumnType, depth: int = 0
    ) -> list[ResultSetColumnType]:
        """
        Expand the given column out to one or more columns by analysing their types,
        descending into ROWS and expanding out their inner fields recursively.

        We can only navigate named fields in ROWs in this way, so we can't expand out
        MAP or ARRAY types, nor fields in ROWs which have no name (in fact the trino
        library doesn't correctly parse unnamed fields in ROWs). We won't be able to
        expand ROWs which are nested underneath any of those types, either.

        Expanded columns are named foo.bar.baz and we provide a query_as property to
        instruct the base engine spec how to correctly query them: instead of quoting
        the whole string they have to be quoted like "foo"."bar"."baz" and we then
        alias them to the full dotted string for ease of reference. We also provide
        an `expression` property with the same correctly quoted path (without the
        alias), so that a physical `TableColumn` created from this metadata selects
        the column correctly instead of quoting the whole dotted name as a single
        (invalid) identifier.

        Expansion stops after ``_MAX_ROW_EXPANSION_DEPTH`` levels: the column at
        that level is kept, unexpanded, and its inner fields are not listed.
        """
        # pylint: disable=import-outside-toplevel
        from trino.sqlalchemy import datatype

        cols = [col]
        col_type = col.get("type")

        if (
            not isinstance(col_type, datatype.ROW)
            or depth >= cls._MAX_ROW_EXPANSION_DEPTH
        ):
            return cols

        for inner_name, inner_type in col_type.attr_types:
            outer_name = col["name"]
            name = ".".join([outer_name, inner_name])
            query_name = ".".join([f'"{piece}"' for piece in name.split(".")])
            column_spec = cls.get_column_spec(str(inner_type))
            is_dttm = column_spec.is_dttm if column_spec else False

            inner_col = ResultSetColumnType(
                name=name,
                column_name=name,
                type=inner_type,
                is_dttm=is_dttm,
                expression=query_name,
                query_as=f'{query_name} AS "{name}"',
            )
            cols.extend(cls._expand_columns(inner_col, depth + 1))

        return cols

    @classmethod
    def get_columns(
        cls,
        inspector: Inspector,
        table: Table,
        options: dict[str, Any] | None = None,
    ) -> list[ResultSetColumnType]:
        """
        If the "expand_rows" feature is enabled on the database via
        "schema_options", expand the schema definition out to show all
        subfields of nested ROWs as their appropriate dotted paths.
        """
        # The Trino dialect raises `NoSuchTableError` on the inspection methods when the
        # table is empty. We can work around this by running a `SHOW COLUMNS FROM` query
        # when that happens, using the method from the Presto base engine spec.
        try:
            # `SELECT * FROM information_schema.columns WHERE ...`
            sqla_columns = inspector.get_columns(table.table, table.schema)
            base_cols = convert_inspector_columns(sqla_columns)
        except NoSuchTableError:
            # `SHOW COLUMNS FROM ...`
            base_cols = super().get_columns(inspector, table, options)
        except RecursionError:
            # The dialect parses each type recursively, so one deeply nested type
            # fails the whole table. List the columns with `SHOW COLUMNS` instead,
            # keeping ROWs opaque even when `PRESTO_EXPAND_DATA` is on.
            logger.warning(
                "A column type in %s is nested too deeply to parse; "
                "listing its columns without expanding ROWs",
                table,
            )
            base_cols = cls._get_columns_from_show(inspector, table, expand=False)

        if not (options or {}).get("expand_rows"):
            return base_cols

        return [col for base_col in base_cols for col in cls._expand_columns(base_col)]

    @classmethod
    def get_indexes(
        cls,
        database: Database,
        inspector: Inspector,
        table: Table,
    ) -> list[dict[str, Any]]:
        """
        Get the indexes associated with the specified schema/table.

        Trino dialect raises NoSuchTableError in get_indexes if table is empty.

        :param database: The database to inspect
        :param inspector: The SQLAlchemy inspector
        :param table: The table instance to inspect
        :returns: The indexes
        """
        try:
            return super().get_indexes(database, inspector, table)
        except NoSuchTableError:
            return []

    @classmethod
    @cache_manager.data_cache.memoize(timeout=60)
    def latest_partition(
        cls,
        database: Database,
        table: Table,
        show_first: bool = False,
        indexes: list[dict[str, Any]] | None = None,
    ) -> tuple[list[str], list[str] | None]:
        """
        Return the latest partition for a table.

        Iceberg "$partitions" metadata fields are filtered out first, so we
        never build a latest-partition query against them. Memoized like the
        base implementation so the index lookup is not repeated on cache hits.

        :param database: the database the query will be run against
        :param table: the table instance
        :param show_first: return the value for the first partitioning key when
            there are several
        :param indexes: the indexes associated with the table
        :returns: the column names and the latest partition values
        """
        if indexes is None:
            indexes = database.get_indexes(table)

        return super().latest_partition(
            database,
            table,
            show_first=show_first,
            indexes=cls._filter_iceberg_partition_indexes(indexes),
        )

    @classmethod
    def latest_sub_partition(
        cls,
        database: Database,
        table: Table,
        indexes: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> Any:
        """
        Return the latest sub-partition value for a table.

        Iceberg "$partitions" metadata fields are filtered out first, so the
        ``latest_sub_partition`` macro never builds a query against them.

        :param database: the database the query will be run against
        :param table: the table instance
        :param indexes: the indexes associated with the table
        :param kwargs: filtering criteria on the partition list
        :returns: the latest sub-partition value
        """
        if indexes is None:
            indexes = database.get_indexes(table)

        return super().latest_sub_partition(
            database,
            table,
            indexes=cls._filter_iceberg_partition_indexes(indexes),
            **kwargs,
        )

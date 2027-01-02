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
import inspect
import logging
import re
from datetime import datetime
from re import Pattern
from typing import Any, Optional, TYPE_CHECKING, TypedDict

from apispec import APISpec
from apispec.ext.marshmallow import MarshmallowPlugin
from flask_babel import gettext as __, lazy_gettext as _
from marshmallow import fields, Schema
from sqlalchemy import types
from sqlalchemy.engine.url import URL

from superset import db
from superset.common.db_query_status import QueryStatus
from superset.constants import QUERY_CANCEL_KEY, QUERY_EARLY_CANCEL_KEY, TimeGrain
from superset.databases.utils import make_url_safe
from superset.db_engine_specs.base import (
    BaseEngineSpec,
    BasicPropertiesType,
    DatabaseCategory,
)
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.utils.database import (
    release_metadata_connection,
    warm_and_release_connection,
)

if TYPE_CHECKING:
    from superset.models.core import Database
    from superset.models.sql_lab import Query

logger = logging.getLogger(__name__)

# Athena query execution IDs are UUIDs.
QUERY_EXECUTION_ID_REGEX = r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$"

SYNTAX_ERROR_REGEX = re.compile(
    ": mismatched input '(?P<syntax_error>.*?)'. Expecting: "
)

# Standard regional host of the PyAthena SQLAlchemy URI, e.g.
# ``athena.us-east-1.amazonaws.com`` or ``athena.cn-north-1.amazonaws.com.cn``.
# Mirrors the pattern PyAthena itself uses to derive ``region_name`` from the
# host; any other host (e.g. a VPC/PrivateLink endpoint) is passed to PyAthena
# verbatim.
ATHENA_HOST_REGEX = re.compile(
    r"^athena\.(?P<region_name>[a-z0-9-]+)\.amazonaws\.com(?P<china>\.cn)?$"
)

# URI query parameters exposed as their own form fields; every other query
# parameter (``catalog_name``, ``role_arn``, ``endpoint_url``, ...) round-trips
# through the ``query`` parameter so editing a connection never drops it.
ATHENA_FORM_QUERY_PARAMS = ("s3_staging_dir", "work_group")


class AthenaParametersSchema(Schema):
    aws_access_key_id = fields.Str(
        required=False,
        allow_none=True,
        metadata={"description": _("AWS access key ID")},
    )
    aws_secret_access_key = fields.Str(
        required=False,
        allow_none=True,
        metadata={"description": _("AWS secret access key")},
    )
    region_name = fields.Str(
        required=True,
        metadata={"description": _("AWS region, e.g. us-east-1")},
    )
    s3_staging_dir = fields.Str(
        required=False,
        allow_none=True,
        metadata={
            "description": _(
                "S3 location where Athena query results are stored, "
                "e.g. s3://my-bucket/athena-results/. Can be left empty when "
                "the work group defines a query result location or uses "
                "managed query results."
            )
        },
    )
    schema_name = fields.Str(
        required=False,
        allow_none=True,
        metadata={"description": _("Default schema (database) to connect to")},
    )
    work_group = fields.Str(
        required=False,
        allow_none=True,
        metadata={"description": _("Athena work group to run queries against")},
    )
    query = fields.Dict(
        keys=fields.Str(),
        values=fields.Raw(),
        required=False,
        metadata={"description": _("Additional parameters")},
    )


class AthenaParametersType(TypedDict, total=False):
    aws_access_key_id: Optional[str]
    aws_secret_access_key: Optional[str]
    region_name: str
    s3_staging_dir: Optional[str]
    schema_name: Optional[str]
    work_group: Optional[str]
    query: dict[str, Any]


class AthenaEngineSpec(BaseEngineSpec):
    engine = "awsathena"
    engine_name = "Amazon Athena"
    allows_escaped_colons = False
    disable_ssh_tunneling = True
    # Athena doesn't support IS true/false syntax, use = true/false instead
    use_equality_for_boolean_filters = True
    supports_dynamic_schema = True

    # The cancel id is the query execution ID of a single statement, which
    # Athena assigns when the statement is submitted. PyAthena sets it on the
    # cursor (``cursor.query_id``) right after ``StartQueryExecution`` and then
    # blocks in ``execute`` until the query finishes, so another thread can read
    # it while the statement runs. SQL Lab (``execute_with_cursor``) and Explore's
    # Stop (``get_chart_cursor``) publish it from PyAthena's query-start callback.
    has_query_id_before_execute = False
    has_query_id_during_execute = True

    # Render the dynamic connection form (individual parameters) instead of the
    # raw SQLAlchemy URI box. Athena's URI is not a simple host/port/user/pass/db,
    # so a custom schema is used rather than ``BasicParametersMixin``.
    parameters_schema = AthenaParametersSchema()
    default_driver = "rest"
    sqlalchemy_uri_placeholder = (
        "awsathena+rest://{aws_access_key_id}:{aws_secret_access_key}@"
        "athena.{region_name}.amazonaws.com/{schema_name}"
        "?s3_staging_dir={s3_staging_dir}"
    )

    metadata = {
        "description": (
            "Amazon Athena is an interactive query service for "
            "analyzing data in S3 using SQL."
        ),
        "logo": "amazon-athena.jpg",
        "homepage_url": "https://aws.amazon.com/athena/",
        "categories": [
            DatabaseCategory.CLOUD_AWS,
            DatabaseCategory.QUERY_ENGINES,
            DatabaseCategory.PROPRIETARY,
        ],
        "pypi_packages": ["pyathena[pandas]"],
        "connection_string": (
            "awsathena+rest://{aws_access_key_id}:{aws_secret_access_key}"
            "@athena.{region_name}.amazonaws.com/{schema_name}"
            "?s3_staging_dir={s3_staging_dir}"
        ),
        "drivers": [
            {
                "name": "PyAthena (REST)",
                "pypi_package": "pyathena[pandas]",
                "connection_string": (
                    "awsathena+rest://{aws_access_key_id}:{aws_secret_access_key}"
                    "@athena.{region_name}.amazonaws.com/{schema_name}"
                    "?s3_staging_dir={s3_staging_dir}"
                ),
                "is_recommended": True,
                "notes": (
                    "No Java required. URL-encode special characters "
                    "(e.g., s3:// -> s3%3A//)."
                ),
            },
            {
                "name": "PyAthenaJDBC",
                "pypi_package": "PyAthenaJDBC",
                "connection_string": (
                    "awsathena+jdbc://{aws_access_key_id}:{aws_secret_access_key}"
                    "@athena.{region_name}.amazonaws.com/{schema_name}"
                    "?s3_staging_dir={s3_staging_dir}"
                ),
                "is_recommended": False,
                "notes": "Requires Amazon Athena JDBC driver.",
            },
        ],
        "engine_parameters": [
            {
                "name": "IAM Role Assumption",
                "description": "Assume a specific IAM role for queries",
                "json": {"connect_args": {"role_arn": "<role arn>"}},
            },
        ],
        "notes": (
            "URL-encode special characters in s3_staging_dir "
            "(e.g., s3:// becomes s3%3A//). Either s3_staging_dir or "
            "work_group is required; s3_staging_dir can be omitted when the "
            "work group defines a query result location or uses managed "
            "query results."
        ),
    }

    _time_grain_expressions = {
        None: "{col}",
        TimeGrain.SECOND: "date_trunc('second', CAST({col} AS TIMESTAMP))",
        TimeGrain.MINUTE: "date_trunc('minute', CAST({col} AS TIMESTAMP))",
        TimeGrain.HOUR: "date_trunc('hour', CAST({col} AS TIMESTAMP))",
        TimeGrain.DAY: "date_trunc('day', CAST({col} AS TIMESTAMP))",
        TimeGrain.WEEK: "date_trunc('week', CAST({col} AS TIMESTAMP))",
        TimeGrain.MONTH: "date_trunc('month', CAST({col} AS TIMESTAMP))",
        TimeGrain.QUARTER: "date_trunc('quarter', CAST({col} AS TIMESTAMP))",
        TimeGrain.YEAR: "date_trunc('year', CAST({col} AS TIMESTAMP))",
        TimeGrain.WEEK_ENDING_SATURDAY: "date_add('day', 5, date_trunc('week', \
                                    date_add('day', 1, CAST({col} AS TIMESTAMP))))",
        TimeGrain.WEEK_STARTING_SUNDAY: "date_add('day', -1, date_trunc('week', \
                                    date_add('day', 1, CAST({col} AS TIMESTAMP))))",
    }

    custom_errors: dict[Pattern[str], tuple[str, SupersetErrorType, dict[str, Any]]] = {
        SYNTAX_ERROR_REGEX: (
            __(
                "Please check your query for syntax errors at or "
                'near "%(syntax_error)s". Then, try running your query again.'
            ),
            SupersetErrorType.SYNTAX_ERROR,
            {},
        ),
    }

    @classmethod
    def convert_dttm(
        cls, target_type: str, dttm: datetime, db_extra: Optional[dict[str, Any]] = None
    ) -> Optional[str]:
        sqla_type = cls.get_sqla_column_type(target_type)

        if isinstance(sqla_type, types.Date):
            return f"DATE '{dttm.date().isoformat()}'"
        if isinstance(sqla_type, types.TIMESTAMP):
            datetime_formatted = dttm.isoformat(sep=" ", timespec="milliseconds")
            return f"""TIMESTAMP '{datetime_formatted}'"""
        return None

    @classmethod
    def epoch_to_dttm(cls) -> str:
        return "from_unixtime({col})"

    @classmethod
    def execute(
        cls,
        cursor: Any,
        query: str,
        database: "Database",
        **kwargs: Any,
    ) -> None:
        """
        Execute a statement, passing ``on_start_query_execution`` through to the
        PyAthena cursor when it accepts it.

        The base implementation drops ``kwargs``; this keeps that behaviour for
        everything but the query-start callback, which PyAthena's cursors
        invoke with the query execution ID before they start waiting for the
        query to finish.
        """
        callback = kwargs.get("on_start_query_execution")
        if callback is None or not cls._accepts_start_callback(cursor):
            super().execute(cursor, query, database)
            return

        if cls.arraysize:
            cursor.arraysize = cls.arraysize
        try:
            cursor.execute(query, on_start_query_execution=callback)
        except Exception as ex:
            raise cls.get_dbapi_mapped_exception(ex) from ex

    @staticmethod
    def _accepts_start_callback(cursor: Any) -> bool:
        """Whether the cursor's ``execute`` takes ``on_start_query_execution``."""
        try:
            parameters = inspect.signature(cursor.execute).parameters
        except (TypeError, ValueError):
            return False
        return "on_start_query_execution" in parameters

    @classmethod
    def execute_with_cursor(
        cls,
        cursor: Any,
        sql: str,
        query: "Query",
    ) -> None:
        """
        Run a statement and publish its query execution ID as soon as Athena
        assigns it, so SQL Lab's Stop can cancel it while it is still running.

        PyAthena's ``execute`` blocks until the query finishes, so the ID is
        published from its query-start callback, which runs in this thread
        before the cursor starts polling. A stop requested before the ID was
        known only left the early-cancel flag (see ``prepare_cancel_query``);
        it is carried out here once the ID exists.
        """
        # Read up front: after a failed publish the rollback expires the query,
        # and reading ``query.id`` then would reload it through the session.
        query_id = query.id

        def on_start(cancel_query_id: str) -> None:
            try:
                query.set_extra_json_key(QUERY_CANCEL_KEY, cancel_query_id)
                db.session.commit()  # pylint: disable=consider-using-transaction
                if query.extra.get(QUERY_EARLY_CANCEL_KEY) or query.status in (
                    QueryStatus.STOPPED,
                    QueryStatus.TIMED_OUT,
                ):
                    cls.cancel_query(cursor, query, cancel_query_id)
                # Reading the query back above reopened a metadata transaction;
                # release it so it doesn't sit idle while the cursor polls.
                warm_and_release_connection(query)
            except Exception:  # pylint: disable=broad-except
                # Never fail the statement over its cancel bookkeeping, and
                # leave the session usable for the status and result writes.
                db.session.rollback()  # pylint: disable=consider-using-transaction
                logger.warning(
                    "Query %s: could not publish Athena query execution ID",
                    query_id,
                    exc_info=True,
                )

        logger.debug("Query %s: Running query: %s", query_id, sql)
        cls.execute(cursor, sql, query.database, on_start_query_execution=on_start)
        logger.debug("Query %s: Handling cursor", query_id)
        cls.handle_cursor(cursor, query)

    @classmethod
    def get_chart_cursor(cls, connection: Any, database: "Database") -> Any:
        """
        Publish a chart's query execution ID while ``execute`` is still blocked.

        PyAthena sets ``cursor.query_id`` after ``StartQueryExecution`` and then
        calls the cursor's ``on_start_query_execution`` callback before it polls
        for the result, so Explore's Stop can cancel the running query. Only the
        synchronous Stop scope opts in; SQL Lab, async tasks and other cursor
        callers keep a plain cursor, as do drivers whose connection has no such
        callback (PyAthenaJDBC).
        """
        from superset.tasks.query_cancel import (
            CursorPhase,
            get_chart_query_stop_sink,
            notify_cursor,
        )

        sink = get_chart_query_stop_sink()
        if sink is None or not cls._connection_accepts_start_callback(connection):
            return connection.cursor()

        def on_start(query_execution_id: str) -> None:  # pylint: disable=unused-argument
            # A retained cursor must never publish into a later chart's scope.
            if get_chart_query_stop_sink() is not sink:
                return
            # The sink reads ``cursor.query_id``, which PyAthena sets before
            # calling back, and skips an ID it has already published.
            notify_cursor(cursor, database, CursorPhase.SUBMITTED)
            # The hook used the metadata database while the query runs.
            release_metadata_connection(database)

        cursor = connection.cursor(on_start_query_execution=on_start)
        return cursor

    @staticmethod
    def _connection_accepts_start_callback(connection: Any) -> bool:
        """
        Whether the DB-API connection passes ``on_start_query_execution`` to its
        cursors. PyAthena's ``Connection`` has the attribute; a SQLAlchemy pooled
        connection is checked through the driver connection it wraps.
        """
        driver_connection = getattr(connection, "driver_connection", None)
        return hasattr(driver_connection or connection, "on_start_query_execution")

    @classmethod
    def get_cancel_query_id(cls, cursor: Any, query: "Query") -> Optional[str]:
        """
        Return the query execution ID of the cursor's current statement.

        It is ``None`` until a statement has been submitted, so callers that ask
        before executing record nothing and rely on ``execute_with_cursor``.

        :param cursor: PyAthena cursor
        :param query: Query instance (unused)
        :return: Athena query execution ID, or None before execution
        """
        return getattr(cursor, "query_id", None)

    @classmethod
    def prepare_cancel_query(cls, query: "Query") -> None:
        """Stage early-cancel intent when the statement has no ID yet."""
        if QUERY_CANCEL_KEY not in query.extra:
            query.set_extra_json_key(QUERY_EARLY_CANCEL_KEY, True)

    @classmethod
    def cancel_query(cls, cursor: Any, query: "Query", cancel_query_id: str) -> bool:
        """
        Stop a running Athena query with ``StopQueryExecution``.

        :param cursor: PyAthena cursor on a connection to the query's database
        :param query: Query instance
        :param cancel_query_id: Athena query execution ID
        :return: True if the stop request was accepted, False otherwise
        """
        if not cls.validate_cancel_query_id(cancel_query_id, QUERY_EXECUTION_ID_REGEX):
            return False

        try:
            cursor.connection.client.stop_query_execution(
                QueryExecutionId=cancel_query_id
            )
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Query %s: could not stop Athena query execution %s",
                query.id,
                cancel_query_id,
                exc_info=True,
            )
            return False

        return True

    @staticmethod
    def _mutate_label(label: str) -> str:
        """
        Athena only supports lowercase column names and aliases.

        :param label: Expected expression label
        :return: Conditionally mutated label
        """
        return label.lower()

    @classmethod
    def adjust_engine_params(
        cls,
        uri: URL,
        connect_args: dict[str, Any],
        catalog: str | None = None,
        schema: str | None = None,
    ) -> tuple[URL, dict[str, Any]]:
        """
        Adjust the SQLAlchemy URI for Athena with a provided catalog and schema.

        For AWS Athena the SQLAlchemy URI looks like this:

            awsathena+rest://athena.{region_name}.amazonaws.com:443/{schema_name}?catalog_name={catalog_name}&s3_staging_dir={s3_staging_dir}
        """
        if catalog:
            uri = uri.update_query_dict({"catalog_name": catalog})

        if schema:
            uri = uri.set(database=schema)

        return uri, connect_args

    @classmethod
    def get_schema_from_engine_params(
        cls,
        sqlalchemy_uri: URL,
        connect_args: dict[str, Any],
    ) -> str | None:
        """
        Return the configured schema.

        For AWS Athena the SQLAlchemy URI looks like this:

            awsathena+rest://athena.{region_name}.amazonaws.com:443/{schema_name}?catalog_name={catalog_name}&s3_staging_dir={s3_staging_dir}
        """
        return sqlalchemy_uri.database

    @classmethod
    def build_sqlalchemy_uri(
        cls,
        parameters: AthenaParametersType,
        encrypted_extra: Optional[  # pylint: disable=unused-argument
            dict[str, Any]
        ] = None,
    ) -> str:
        # PyAthena needs an S3 result location or a work group (which may define
        # its own result location or use managed query results); empty values
        # are left out of the URI.
        # Carry through any other URI query parameters (catalog_name, role_arn,
        # endpoint_url, ...) so they are not lost when the form is re-saved.
        query: dict[str, str] = {
            key: str(value)
            for key, value in (parameters.get("query") or {}).items()
            if key not in ATHENA_FORM_QUERY_PARAMS and value is not None
        }
        if s3_staging_dir := parameters.get("s3_staging_dir"):
            query["s3_staging_dir"] = s3_staging_dir
        if work_group := parameters.get("work_group"):
            query["work_group"] = work_group

        # SQLAlchemy 2.0 made URL.__str__() hide the password by default
        # (it rendered in full under 1.4); render_as_string(hide_password=
        # False) is required here since this URI is stored/used to actually
        # connect, not just displayed.
        host, port = cls._build_host(parameters["region_name"])
        return URL.create(
            f"{cls.engine}+{cls.default_driver}",
            username=parameters.get("aws_access_key_id"),
            password=parameters.get("aws_secret_access_key"),
            host=host,
            port=port,
            database=parameters.get("schema_name"),
            query=query,
        ).render_as_string(hide_password=False)

    @staticmethod
    def _build_host(region_name: str) -> tuple[str, Optional[int]]:
        """
        Return the URI host (and port) for the ``region_name`` parameter.

        ``region_name`` is normally an AWS region code (``us-east-1``), from
        which the standard regional Athena host is built (``.amazonaws.com.cn``
        for China regions). Region codes never contain a dot or a colon, so a
        value that does is a full host — e.g. a VPC/PrivateLink endpoint kept
        verbatim by ``get_parameters_from_uri`` — and is used as-is, including
        any ``:port`` suffix.
        """
        if "." not in region_name and ":" not in region_name:
            suffix = ".cn" if region_name.startswith("cn-") else ""
            return f"athena.{region_name}.amazonaws.com{suffix}", None

        host, sep, port = region_name.rpartition(":")
        if sep and port.isdigit():
            return host, int(port)
        return region_name, None

    @classmethod
    def get_parameters_from_uri(
        cls,
        uri: str,
        encrypted_extra: Optional[  # pylint: disable=unused-argument
            dict[str, Any]
        ] = None,
    ) -> AthenaParametersType:
        url = make_url_safe(uri)
        query = dict(url.query.items())

        host = url.host or ""
        if match := ATHENA_HOST_REGEX.match(host):
            # PyAthena ignores the port, so a standard regional host reduces
            # to just its region code.
            region_name = match["region_name"]
        else:
            # Non-standard host (e.g. VPC/PrivateLink endpoint): keep it, and
            # its port, verbatim so ``build_sqlalchemy_uri`` reproduces it.
            region_name = f"{host}:{url.port}" if url.port else host

        parameters: AthenaParametersType = {
            "aws_access_key_id": url.username,
            "aws_secret_access_key": url.password,
            "region_name": region_name,
            "schema_name": url.database,
        }
        if "s3_staging_dir" in query:
            parameters["s3_staging_dir"] = query["s3_staging_dir"]
        if "work_group" in query:
            parameters["work_group"] = query["work_group"]
        if extra_query := {
            key: value
            for key, value in query.items()
            if key not in ATHENA_FORM_QUERY_PARAMS
        }:
            parameters["query"] = extra_query
        return parameters

    @classmethod
    def validate_parameters(
        cls,
        properties: BasicPropertiesType,
    ) -> list[SupersetError]:
        errors: list[SupersetError] = []
        parameters = properties.get("parameters", {})
        present = {key for key in parameters if parameters.get(key, ())}

        missing: list[str] = []
        if "region_name" not in present:
            missing.append("region_name")
        # Athena needs somewhere to write query results: either an explicit S3
        # location or a work group (which may define its own result location
        # or use managed query results). Both fields are flagged when neither
        # is set.
        if not present & {"s3_staging_dir", "work_group"}:
            missing.extend(["s3_staging_dir", "work_group"])

        if missing:
            errors.append(
                SupersetError(
                    message=(
                        f"One or more parameters are missing: {', '.join(missing)}"
                    ),
                    error_type=SupersetErrorType.CONNECTION_MISSING_PARAMETERS_ERROR,
                    level=ErrorLevel.WARNING,
                    extra={"missing": missing},
                ),
            )
        return errors

    @classmethod
    def parameters_json_schema(cls) -> Any:
        """
        Return configuration parameters as OpenAPI.
        """
        if not cls.parameters_schema:
            return None

        spec = APISpec(
            title="Database Parameters",
            version="1.0.0",
            openapi_version="3.0.0",
            plugins=[MarshmallowPlugin()],
        )

        spec.components.schema(cls.__name__, schema=cls.parameters_schema)
        return spec.to_dict()["components"]["schemas"][cls.__name__]

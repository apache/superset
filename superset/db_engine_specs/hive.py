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

import logging
import os
import re
import tempfile
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any, TYPE_CHECKING
from urllib import parse

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from flask import current_app as app, g
from flask_babel import gettext as _
from sqlalchemy import Column, false, text, true, types
from sqlalchemy.engine import Engine
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.engine.url import URL
from sqlalchemy.exc import NoResultFound
from sqlalchemy.sql.expression import ColumnClause, Select

from superset import db
from superset.common.db_query_status import QueryStatus
from superset.constants import TimeGrain
from superset.db_engine_specs.base import (
    BaseEngineSpec,
    DatabaseCategory,
    TIME_LIMIT_EXCEPTIONS,
)
from superset.db_engine_specs.presto import PrestoEngineSpec
from superset.exceptions import SupersetException
from superset.extensions import cache_manager
from superset.models.sql_lab import Query
from superset.sql.parse import Table
from superset.superset_typing import ResultSetColumnType
from superset.utils.hive import (
    guard_cursor,
    guard_cursor_factory,
    guard_engine_connections,
    real_cursor,
    ThriftClientGuard,
)

if TYPE_CHECKING:
    from superset.models.core import Database

logger = logging.getLogger(__name__)


def upload_to_s3(filename: str, upload_prefix: str, table: Table) -> str:
    """
    Upload the file to S3.

    :param filename: The file to upload
    :param upload_prefix: The S3 prefix
    :param table: The table that will be created
    :returns: The S3 location of the table
    """

    import boto3  # pylint: disable=all
    from boto3.s3.transfer import TransferConfig  # pylint: disable=all

    bucket_path = app.config["CSV_TO_HIVE_UPLOAD_S3_BUCKET"]

    if not bucket_path:
        logger.info("No upload bucket specified")
        raise Exception(  # pylint: disable=broad-exception-raised
            "No upload bucket specified. You can specify one in the config file."
        )

    s3 = boto3.client("s3")
    location = os.path.join("s3a://", bucket_path, upload_prefix, table.table)
    s3.upload_file(
        filename,
        bucket_path,
        os.path.join(upload_prefix, table.table, os.path.basename(filename)),
        Config=TransferConfig(use_threads=False),  # Threading is broken in Python 3.9.
    )
    return location


class SparkSqlBooleanEqualityMixin:
    """
    Shared boolean-filter coercion for the Databricks and Spark SQL specs,
    whose dialects render bound Python booleans as integer literals in some
    binding paths and apply strict type checking to the result (#36765).
    """

    use_equality_for_boolean_filters: bool = True

    @classmethod
    def coerce_boolean_for_sql(cls, value: bool | None) -> Any:
        if value is None:
            return None
        return true() if value else false()


class HiveEngineSpec(PrestoEngineSpec):
    """Reuses PrestoEngineSpec functionality."""

    engine = "hive"
    engine_name = "Apache Hive"
    max_column_name_length = 767
    allows_alias_to_source_column = True
    allows_hidden_orderby_agg = False

    # Unlike the ANSI-compliant Presto/Trino this spec is otherwise based on,
    # HiveQL and Spark SQL quote identifiers with backticks; double quotes are
    # treated as string literals by default.
    identifier_quote_start: str = "`"
    identifier_quote_end: str = "`"

    supports_dynamic_schema = True
    supports_cross_catalog_queries = False

    # Hive, Spark and Databricks (Hive-based) use the ANSI ``LIMIT ... OFFSET``
    # order emitted by PyHive's Hive dialect; opt out of the Presto/Trino
    # OFFSET-before-LIMIT rewrite inherited from PrestoBaseEngineSpec.
    offset_before_limit = False

    # A numeric key does not reveal its bucket size or timezone.
    partition_value_transform_default = None
    # Every epoch preset floors to a bucket: a bare `unix_timestamp(:value)`
    # answers raw instants and is refused (see `epoch_mapping_refusal`). The
    # value is cast so a text filter value and a typed time-range bound read
    # the same. `unix_timestamp` follows the session timezone, as the admin
    # docs say; no preset converts timezones.
    partition_value_transform_presets = [
        {
            "key": "epoch_seconds_day",
            "label": "Epoch seconds · day",
            "expression": (
                "CAST(floor(unix_timestamp(CAST(:value AS TIMESTAMP)) / 86400) "
                "* 86400 AS BIGINT)"
            ),
            "monotonic": True,
            "temporal_only": True,
        },
        {
            "key": "epoch_seconds_hour",
            "label": "Epoch seconds · hour",
            "expression": (
                "CAST(floor(unix_timestamp(CAST(:value AS TIMESTAMP)) / 3600) "
                "* 3600 AS BIGINT)"
            ),
            "monotonic": True,
            "temporal_only": True,
        },
        {
            "key": "epoch_milliseconds_day",
            "label": "Epoch milliseconds · day",
            "expression": (
                "CAST(floor(unix_timestamp(CAST(:value AS TIMESTAMP)) / 86400) "
                "* 86400000 AS BIGINT)"
            ),
            "monotonic": True,
            "temporal_only": True,
        },
        {
            "key": "date_string",
            "label": "Date string (yyyy-MM-dd)",
            "expression": "date_format(CAST(:value AS TIMESTAMP), 'yyyy-MM-dd')",
            "monotonic": True,
            "temporal_only": True,
        },
        {
            "key": "date_number",
            "label": "Date number (yyyyMMdd)",
            "expression": (
                "CAST(date_format(CAST(:value AS TIMESTAMP), 'yyyyMMdd') AS INT)"
            ),
            "monotonic": True,
            "temporal_only": True,
        },
        {
            "key": "same_value",
            "label": "Same value",
            "expression": ":value",
            "monotonic": True,
            "temporal_only": False,
        },
    ]
    # Hive tables are laid out as partition directories, so mirroring a filter
    # onto the partition column lets the engine prune them.
    supports_partition_filter_mapping = True
    # Explicitly opt out (overriding the inherited PrestoEngineSpec value):
    # Hive/Spark's GROUPING SETS + GROUPING() marker semantics have not been
    # verified against this query pattern, so fall back to one query per
    # rollup level instead of assuming native support.
    supports_grouping_sets: bool = False
    # Hive/Spark name unaliased projections differently (``_c0``, ``count(1)``)
    # from Presto/Trino's ``_col0``, so don't inherit the alias rewrite.
    unnamed_projection_prefix = None

    metadata = {
        "description": (
            "Apache Hive is a data warehouse infrastructure built on Hadoop."
        ),
        "logo": "apache-hive.svg",
        "homepage_url": "https://hive.apache.org/",
        "categories": [
            DatabaseCategory.APACHE_PROJECTS,
            DatabaseCategory.QUERY_ENGINES,
            DatabaseCategory.OPEN_SOURCE,
        ],
        "pypi_packages": ["pyhive"],
        "connection_string": "hive://hive@{hostname}:{port}/{database}",
        "default_port": 10000,
    }

    # When running `SHOW FUNCTIONS`, what is the name of the column with the
    # function names?
    _show_functions_column = "tab_name"

    # pylint: disable=line-too-long
    _time_grain_expressions = {
        None: "{col}",
        TimeGrain.SECOND: "from_unixtime(unix_timestamp({col}), 'yyyy-MM-dd HH:mm:ss')",
        TimeGrain.MINUTE: "from_unixtime(unix_timestamp({col}), 'yyyy-MM-dd HH:mm:00')",
        TimeGrain.HOUR: "from_unixtime(unix_timestamp({col}), 'yyyy-MM-dd HH:00:00')",
        TimeGrain.DAY: "from_unixtime(unix_timestamp({col}), 'yyyy-MM-dd 00:00:00')",
        TimeGrain.WEEK: "date_format(date_sub({col}, CAST(from_unixtime(unix_timestamp({col}),'u') as int)-1), 'yyyy-MM-dd 00:00:00')",  # noqa: E501
        TimeGrain.MONTH: "from_unixtime(unix_timestamp({col}), 'yyyy-MM-01 00:00:00')",
        TimeGrain.QUARTER: "date_format(add_months(trunc({col}, 'MM'), -(month({col})-1)%3), 'yyyy-MM-dd 00:00:00')",  # noqa: E501
        TimeGrain.YEAR: "from_unixtime(unix_timestamp({col}), 'yyyy-01-01 00:00:00')",
        # 'u' is the ISO day of week (Monday=1 ... Sunday=7); pmod(..., 7) makes
        # Sunday 0 so that it starts its own week rather than closing the last one
        TimeGrain.WEEK_ENDING_SATURDAY: "date_format(date_add({col}, 6-pmod(INT(from_unixtime(unix_timestamp({col}), 'u')), 7)), 'yyyy-MM-dd 00:00:00')",  # noqa: E501
        TimeGrain.WEEK_STARTING_SUNDAY: "date_format(date_add({col}, -pmod(INT(from_unixtime(unix_timestamp({col}), 'u')), 7)), 'yyyy-MM-dd 00:00:00')",  # noqa: E501
    }

    # Scoping regex at class level to avoid recompiling
    # 17/02/07 19:36:38 INFO ql.Driver: Total jobs = 5
    jobs_stats_r = re.compile(r".*INFO.*Total jobs = (?P<max_jobs>[0-9]+)")
    # 17/02/07 19:37:08 INFO ql.Driver: Launching Job 2 out of 5
    launching_job_r = re.compile(
        ".*INFO.*Launching Job (?P<job_number>[0-9]+) out of (?P<max_jobs>[0-9]+)"
    )
    # 17/02/07 19:36:58 INFO exec.Task: 2017-02-07 19:36:58,152 Stage-18
    # map = 0%,  reduce = 0%
    stage_progress_r = re.compile(
        r".*INFO.*Stage-(?P<stage_number>[0-9]+).*"
        r"map = (?P<map_progress>[0-9]+)%.*"
        r"reduce = (?P<reduce_progress>[0-9]+)%.*"
    )

    @classmethod
    def epoch_ms_to_dttm(cls) -> str:
        # Hive's ``from_unixtime`` takes whole seconds (BIGINT), so the
        # DOUBLE-based ``PrestoBaseEngineSpec`` templates don't apply; keep
        # the generic ones.
        return cls.epoch_to_dttm().replace("{col}", "(({col})/1000)")

    @classmethod
    def epoch_us_to_dttm(cls) -> str:
        return cls.epoch_ms_to_dttm().replace("{col}", "(({col})/1000)")

    @classmethod
    def patch(cls) -> None:
        # pylint: disable=import-outside-toplevel
        from pyhive import hive
        from TCLIService import (
            constants as patched_constants,
            TCLIService as patched_TCLIService,
            ttypes as patched_ttypes,
        )

        hive.TCLIService = patched_TCLIService
        hive.constants = patched_constants
        hive.ttypes = patched_ttypes

    @classmethod
    @guard_cursor
    def fetch_data(cls, cursor: Any, limit: int | None = None) -> list[tuple[Any, ...]]:
        # pylint: disable=import-outside-toplevel
        import pyhive
        from TCLIService import ttypes

        state = cursor.poll()
        if state.operationState == ttypes.TOperationState.ERROR_STATE:
            raise Exception(  # pylint: disable=broad-exception-raised
                "Query error", state.errorMessage
            )
        try:
            return super().fetch_data(cursor, limit)
        except pyhive.exc.ProgrammingError:
            return []

    @classmethod
    def register_engine_events(cls, engine: Engine) -> None:
        """Guard raw connections used outside SQL Lab, including dialect pings."""
        super().register_engine_events(engine)
        guard_engine_connections(
            engine,
            cls.prepare_connection,
            lambda connection: (
                connection._client.interrupted  # pylint: disable=protected-access
                or getattr(connection, "_superset_abandoned", False) is True
            ),
        )

    @classmethod
    def prepare_connection(cls, connection: Any) -> None:
        """Guard every RPC on the PyHive connection's shared Thrift client."""
        if not isinstance(connection._client, ThriftClientGuard):  # pylint: disable=protected-access
            connection._client = ThriftClientGuard(connection._client)  # pylint: disable=protected-access
        connection._client.register(connection, cls._abandon_connection)  # pylint: disable=protected-access
        guard_cursor_factory(connection, cls.prepare_cursor)

    @classmethod
    def prepare_cursor(cls, cursor: Any) -> Callable[[BaseException], None] | None:
        """Register real cursor cleanup before executing any driver call."""
        cursor = real_cursor(cursor)
        connection = cursor._connection  # pylint: disable=protected-access
        cls.prepare_connection(connection)
        connection._client.register(cursor, cls._abandon_cursor)  # pylint: disable=protected-access
        return connection._client.on_time_limit  # pylint: disable=protected-access

    @staticmethod
    def _abandon_connection(connection: Any) -> None:
        """Replace CloseSession with a best-effort local transport drop."""
        if getattr(connection, "_superset_abandoned", False) is True:
            return
        connection._superset_abandoned = True  # pylint: disable=protected-access

        def close() -> None:
            try:
                connection._transport.close()  # pylint: disable=protected-access
            except (Exception, KeyboardInterrupt):  # pylint: disable=broad-except
                logger.warning("Closing the transport after a time limit failed")

        connection.close = close
        close()

    @classmethod
    def _abandon_cursor(cls, cursor: Any) -> None:
        """Disable cursor and connection RPC cleanup before dropping the socket."""
        cursor = real_cursor(cursor)
        cursor._operationHandle = None  # pylint: disable=protected-access
        cls._abandon_connection(cursor._connection)  # pylint: disable=protected-access

    @classmethod
    def df_to_sql(
        cls,
        database: Database,
        table: Table,
        df: pd.DataFrame,
        to_sql_kwargs: dict[str, Any],
    ) -> None:
        """
        Upload data from a Pandas DataFrame to a database.

        The data is stored via the binary Parquet format which is both less problematic
        and more performant than a text file. More specifically storing a table as a
        CSV text file has severe limitations including the fact that the Hive CSV SerDe
        does not support multiline fields.

        Note this method does not create metadata for the table.

        :param database: The database to upload the data to
        :param: table The table to upload the data to
        :param df: The dataframe with data to be uploaded
        :param to_sql_kwargs: The kwargs to be passed to pandas.DataFrame.to_sql` method
        """

        if to_sql_kwargs["if_exists"] == "append":
            raise SupersetException("Append operation not currently supported")

        if to_sql_kwargs["if_exists"] == "fail":
            # Ensure table doesn't already exist.
            escaped_table = (
                table.table.replace("\\", "\\\\")
                .replace("'", "\\'")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            # Hive LIKE uses backslash as the escape character. Python needs \\\\
            # to produce the two-character SQL literal \\ (a single backslash).
            escape_clause = " ESCAPE '\\\\'"
            if table.schema:
                escaped_schema = table.schema.replace("`", "``")
                table_exists = not database.get_df(
                    f"SHOW TABLES IN `{escaped_schema}`"
                    f" LIKE '{escaped_table}'{escape_clause}"
                ).empty
            else:
                table_exists = not database.get_df(
                    f"SHOW TABLES LIKE '{escaped_table}'{escape_clause}"
                ).empty

            if table_exists:
                raise SupersetException("Table already exists")
        elif to_sql_kwargs["if_exists"] == "replace":
            with cls.get_engine(
                database,
                catalog=table.catalog,
                schema=table.schema,
            ) as engine:
                with engine.begin() as conn:
                    conn.execute(text(f"DROP TABLE IF EXISTS {str(table)}"))

        def _get_hive_type(dtype: np.dtype[Any]) -> str:
            hive_type_by_dtype = {
                np.dtype("bool"): "BOOLEAN",
                np.dtype("float64"): "DOUBLE",
                np.dtype("int64"): "BIGINT",
                np.dtype("object"): "STRING",
            }

            return hive_type_by_dtype.get(dtype, "STRING")

        schema_definition = ", ".join(
            f"`{name}` {_get_hive_type(dtype)}" for name, dtype in df.dtypes.items()
        )

        with tempfile.NamedTemporaryFile(
            dir=app.config["UPLOAD_FOLDER"], suffix=".parquet"
        ) as file:
            pq.write_table(pa.Table.from_pandas(df), where=file.name)

            with cls.get_engine(
                database,
                catalog=table.catalog,
                schema=table.schema,
            ) as engine:
                with engine.begin() as conn:
                    conn.execute(
                        text(
                            f"""
                            CREATE TABLE {str(table)} ({schema_definition})
                            STORED AS PARQUET
                            LOCATION :location
                            """
                        ),
                        {
                            "location": upload_to_s3(
                                filename=file.name,
                                upload_prefix=app.config[
                                    "CSV_TO_HIVE_UPLOAD_DIRECTORY_FUNC"
                                ](database, g.user, table.schema),
                                table=table,
                            ),
                        },
                    )

    @classmethod
    def convert_dttm(
        cls, target_type: str, dttm: datetime, db_extra: dict[str, Any] | None = None
    ) -> str | None:
        sqla_type = cls.get_sqla_column_type(target_type)

        if isinstance(sqla_type, types.Date):
            return f"CAST('{dttm.date().isoformat()}' AS DATE)"
        if isinstance(sqla_type, types.TIMESTAMP):
            return f"""CAST('{
                dttm.isoformat(sep=" ", timespec="microseconds")
            }' AS TIMESTAMP)"""
        return None

    @classmethod
    def adjust_engine_params(
        cls,
        uri: URL,
        connect_args: dict[str, Any],
        catalog: str | None = None,
        schema: str | None = None,
    ) -> tuple[URL, dict[str, Any]]:
        """
        Return the URI and connection arguments unchanged.

        This overrides the Presto implementation, whose ``catalog/schema`` URI
        convention doesn't apply to PyHive URLs. The URI must also not be
        rewritten to point at the selected schema: PyHive issues ``USE`` on the
        URI database at connect time, so on backends where the URI database
        selects a catalog (e.g. Spark Thrift Server) rewriting it would be seen
        as a catalog change and break table resolution. Schema selection is
        handled by :meth:`get_prequeries` instead.
        """
        return uri, connect_args

    @classmethod
    def get_prequeries(
        cls,
        database: Database,
        catalog: str | None = None,
        schema: str | None = None,
    ) -> list[str]:
        """
        Return a ``USE`` statement to select the schema for new connections.

        A plain single-identifier ``USE`` is valid on both HiveServer2 and
        Spark Thrift Server, and on the latter it resolves within the current
        catalog rather than replacing it.
        """
        if schema:
            escaped_schema = schema.replace("`", "``")
            return [f"USE `{escaped_schema}`"]
        return []

    @classmethod
    def get_schema_from_engine_params(
        cls,
        sqlalchemy_uri: URL,
        connect_args: dict[str, Any],
    ) -> str | None:
        """
        Return the configured schema.
        """
        if not sqlalchemy_uri.database:
            return None

        return parse.unquote(sqlalchemy_uri.database)

    @classmethod
    def _extract_error_message(cls, ex: Exception) -> str:
        msg = str(ex)
        # SQL Lab passes the stringified exception, which has no `args`.
        args = getattr(ex, "args", None)
        response = args[0] if args else None
        status = getattr(response, "status", response)
        detail = getattr(status, "errorMessage", None)
        if isinstance(detail, str) and detail:
            msg = detail
        else:
            match = re.search(r"errorMessage=([\"'])(.*?)(?<!\\)\1", msg, re.DOTALL)
            if match:
                msg = match.group(2)
        if "10056" in msg and "partition" in msg.lower():
            return _(
                "Hive requires a partition filter for this table. Add a filter "
                "on the partition column, or a time range on a column with a "
                "working partition mapping, and try again."
            )
        return msg

    @classmethod
    def progress(cls, log_lines: list[str]) -> int:
        total_jobs = 1  # assuming there's at least 1 job
        current_job = 1
        stages: dict[int, float] = {}
        for line in log_lines:
            match = cls.jobs_stats_r.match(line)
            if match:
                total_jobs = int(match.groupdict()["max_jobs"]) or 1
            match = cls.launching_job_r.match(line)
            if match:
                current_job = int(match.groupdict()["job_number"])
                total_jobs = int(match.groupdict()["max_jobs"]) or 1
                stages = {}
            match = cls.stage_progress_r.match(line)
            if match:
                stage_number = int(match.groupdict()["stage_number"])
                map_progress = int(match.groupdict()["map_progress"])
                reduce_progress = int(match.groupdict()["reduce_progress"])
                stages[stage_number] = (map_progress + reduce_progress) / 2
        logger.info(
            "Progress detail: %s, current job %s, total jobs: %s",
            stages,
            current_job,
            total_jobs,
        )

        stage_progress = sum(stages.values()) / len(stages.values()) if stages else 0

        progress = 100 * (current_job - 1) / total_jobs + stage_progress / total_jobs
        return int(progress)

    @classmethod
    def get_tracking_url_from_logs(cls, log_lines: list[str]) -> str | None:
        lkp = "Tracking URL = "
        for line in log_lines:
            if lkp in line:
                return line.split(lkp)[1]
        return None

    @classmethod
    @guard_cursor
    def handle_cursor(cls, cursor: Any, query: Query) -> None:
        """Updates progress information"""
        cls._poll_cursor(cursor, query)

    @classmethod
    def _poll_cursor(  # pylint: disable=too-many-locals  # noqa: C901
        cls, cursor: Any, query: Query
    ) -> None:
        """Poll the operation until it finishes, recording its progress."""
        # pylint: disable=import-outside-toplevel
        from pyhive import hive

        unfinished_states = (
            hive.ttypes.TOperationState.INITIALIZED_STATE,
            hive.ttypes.TOperationState.RUNNING_STATE,
        )
        polled = cursor.poll()
        last_log_line = 0
        tracking_url = None
        job_id = None
        query_id = query.id
        while polled.operationState in unfinished_states:
            # Queries don't terminate when user clicks the STOP button on SQL LAB.
            # Expire the row so the reload below reflects the `query.status` that
            # QueryDAO.stop_query recorded.
            db.session.expire(query)
            try:
                query = db.session.query(type(query)).filter_by(id=query_id).one()
            except NoResultFound:
                # Removing a running query from SQL Lab stops it, then deletes
                # the row. If the delete lands first, the missing row is the
                # only stop signal left. Raise rather than leave the loop, so
                # the run always ends through ``_execute_query``'s handler,
                # which treats the missing row as a stop.
                cursor.cancel()
                raise
            if query.status == QueryStatus.STOPPED:
                cursor.cancel()
                break

            try:
                logs = cursor.fetch_logs()
                log = "\n".join(logs) if logs else ""
            except TIME_LIMIT_EXCEPTIONS:
                raise
            except (Exception, KeyboardInterrupt):  # pylint: disable=broad-except
                logger.warning("Call to GetLog() failed")
                log = ""

            if log:
                log_lines = log.splitlines()
                progress = cls.progress(log_lines)
                logger.info(
                    "Query %s: Progress total: %s", str(query_id), str(progress)
                )
                needs_commit = False
                if progress > query.progress:
                    query.progress = progress
                    needs_commit = True
                if not tracking_url:
                    tracking_url = cls.get_tracking_url_from_logs(log_lines)
                    if tracking_url:
                        job_id = tracking_url.split("/")[-2]
                        logger.info(
                            "Query %s: Found the tracking url: %s",
                            str(query_id),
                            tracking_url,
                        )
                        query.tracking_url = tracking_url
                        logger.info("Query %s: Job id: %s", str(query_id), str(job_id))
                        needs_commit = True
                if job_id and len(log_lines) > last_log_line:
                    # Wait for job id before logging things out
                    # this allows for prefixing all log lines and becoming
                    # searchable in something like Kibana
                    for l in log_lines[last_log_line:]:  # noqa: E741
                        logger.info("Query %s: [%s] %s", str(query_id), str(job_id), l)
                    last_log_line = len(log_lines)
                if needs_commit:
                    db.session.commit()  # pylint: disable=consider-using-transaction
            if sleep_interval := app.config.get("HIVE_POLL_INTERVAL"):
                logger.warning(
                    "HIVE_POLL_INTERVAL is deprecated and will be removed in 3.0. "
                    "Please use DB_POLL_INTERVAL_SECONDS instead"
                )
            else:
                sleep_interval = app.config["DB_POLL_INTERVAL_SECONDS"].get(
                    cls.engine, 5
                )
            time.sleep(sleep_interval)
            polled = cursor.poll()

    @classmethod
    def get_columns(
        cls,
        inspector: Inspector,
        table: Table,
        options: dict[str, Any] | None = None,
    ) -> list[ResultSetColumnType]:
        return BaseEngineSpec.get_columns(inspector, table, options)

    @classmethod
    def where_latest_partition(
        cls,
        database: Database,
        table: Table,
        query: Select,
        columns: list[ResultSetColumnType] | None = None,
    ) -> Select | None:
        try:
            col_names, values = cls.latest_partition(
                database,
                table,
                show_first=True,
            )
        except (Exception, KeyboardInterrupt):  # pylint: disable=broad-except
            # table is not partitioned
            return None
        if values is not None and columns is not None:
            for col_name, value in zip(col_names, values, strict=False):
                for clm in columns:
                    if clm.get("name") == col_name:
                        query = query.where(Column(col_name) == value)

            return query
        return None

    @classmethod
    def _get_fields(cls, cols: list[ResultSetColumnType]) -> list[ColumnClause]:
        return BaseEngineSpec._get_fields(cols)  # pylint: disable=protected-access

    @classmethod
    def latest_sub_partition(  # type: ignore
        cls,
        database: Database,
        table: Table,
        **kwargs: Any,
    ) -> str:
        # TODO(bogdan): implement`
        pass

    @classmethod
    def _latest_partition_from_df(cls, df: pd.DataFrame) -> list[str] | None:
        """Hive partitions look like ds={partition name}/ds={partition name}"""
        if not df.empty:
            return [
                partition_str.split("=")[1]
                for partition_str in df.iloc[:, 0].max().split("/")
            ]
        return None

    @classmethod
    def _partition_query(  # pylint: disable=all
        cls,
        table: Table,
        indexes: list[dict[str, Any]],
        database: Database,
        limit: int = 0,
        order_by: list[tuple[str, bool]] | None = None,
        filters: dict[Any, Any] | None = None,
    ) -> str:
        escaped_table = table.table.replace("`", "``")
        if table.schema:
            escaped_schema = table.schema.replace("`", "``")
            full_table_name = f"`{escaped_schema}`.`{escaped_table}`"
        else:
            full_table_name = f"`{escaped_table}`"
        return f"SHOW PARTITIONS {full_table_name}"

    @classmethod
    def select_star(  # pylint: disable=all
        cls,
        database: Database,
        table: Table,
        dialect: Dialect,
        limit: int = 100,
        show_cols: bool = False,
        indent: bool = True,
        latest_partition: bool = True,
        cols: list[ResultSetColumnType] | None = None,
    ) -> str:
        # remove catalog from table name if it exists
        table = Table(table.table, table.schema, None)

        return super(PrestoEngineSpec, cls).select_star(
            database,
            table,
            dialect,
            limit,
            show_cols,
            indent,
            latest_partition,
            cols,
        )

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
        if backend_name == "hive":
            configuration = connect_args.get("configuration", {})
            configuration["hive.server2.proxy.user"] = username
            connect_args["configuration"] = configuration

        return url, engine_kwargs

    @classmethod
    @guard_cursor
    def execute(
        cls,
        cursor: Any,
        query: str,
        database: Database,
        async_: bool = False,
        **kwargs: Any,
    ) -> None:
        kwargs["async"] = async_
        cursor.execute(query, **kwargs)

    @classmethod
    @cache_manager.cache.memoize()
    def get_function_names(cls, database: Database) -> list[str]:
        """
        Get a list of function names that are able to be called on the database.
        Used for SQL Lab autocomplete.

        :param database: The database to get functions for
        :return: A list of function names useable in the database
        """
        df = database.get_df("SHOW FUNCTIONS")
        if cls._show_functions_column in df:
            return df[cls._show_functions_column].tolist()

        columns = df.columns.values.tolist()
        logger.error(
            "Payload from `SHOW FUNCTIONS` has the incorrect format. "
            "Expected column `%s`, found: %s.",
            cls._show_functions_column,
            ", ".join(columns),
            exc_info=True,
        )
        # if the results have a single column, use that
        if len(columns) == 1:
            return df[columns[0]].tolist()

        # otherwise, return no function names to prevent errors
        return []

    @classmethod
    def has_implicit_cancel(cls) -> bool:
        """
        Return True if the live cursor handles the implicit cancelation of the query,
        False otherwise.

        :return: Whether the live cursor implicitly cancels the query
        :see: handle_cursor
        """

        return True

    @classmethod
    def get_view_names(
        cls,
        database: Database,
        inspector: Inspector,
        schema: str | None,
    ) -> set[str]:
        """
        Get all the view names within the specified schema.

        Per the SQLAlchemy definition if the schema is omitted the database’s default
        schema is used, however some dialects infer the request as schema agnostic.

        Note that PyHive's Hive SQLAlchemy dialect does not adhere to the specification
        where the `get_view_names` method returns both real tables and views.
        Furthermore the dialect wrongfully infers the request as schema agnostic when
        the schema is omitted.

        :param database: The database to inspect
        :param inspector: The SQLAlchemy inspector
        :param schema: The schema to inspect
        :returns: The view names
        """

        sql = "SHOW VIEWS"

        if schema:
            escaped_schema = schema.replace("`", "``")
            sql += f" IN `{escaped_schema}`"

        with database.get_raw_connection(schema=schema) as conn:
            cursor = conn.cursor()
            cursor.execute(sql)
            results = cursor.fetchall()
            return {row[0] for row in results}

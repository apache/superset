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
import re
import warnings
from collections.abc import Callable
from re import Pattern
from typing import Any

import humanize
import pandas as pd
import sqlalchemy as sa
from flask_babel import gettext as __
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.engine.url import URL
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.types import NVARCHAR

from superset.db_engine_specs.base import BasicParametersMixin, DatabaseCategory
from superset.db_engine_specs.postgres import (
    POSTGRES_TEMPORAL_LITERAL_FORMATS,
    PostgresBaseEngineSpec,
)
from superset.errors import SupersetErrorType
from superset.models.core import Database
from superset.models.sql_lab import Query
from superset.sql.parse import Table
from superset.utils import json

# sqlalchemy-redshift's own __init__ still imports pkg_resources (#36082);
# the pinned range (see pyproject.toml) can't move to the pkg_resources-free
# 1.0.0 release without SQLAlchemy 2.0 (apache/superset#39750 was closed for
# this reason). Database._get_sqla_engine() (superset/models/core.py) always
# reads self.db_engine_spec -- which imports every db_engine_specs module,
# including this one, via load_engine_specs() -- before it calls
# create_engine(), which is what triggers SQLAlchemy's lazy "redshift://"
# dialect entry-point loading that actually imports sqlalchemy_redshift. So
# by the time that import happens, this filter is already registered.
# Setuptools 80.x (pinned in requirements/base.txt) raises this as a plain
# UserWarning, not DeprecationWarning -- don't add category=DeprecationWarning
# here, it would silently stop matching.
#
# Scoped to the sqlalchemy_redshift module (via stacklevel=2 in setuptools'
# own warn() call, the warning is attributed to whatever imports
# pkg_resources, i.e. sqlalchemy_redshift/__init__.py) so this doesn't also
# swallow the same deprecation warning from unrelated dependencies.
#
# The same filter is also registered unconditionally in
# SupersetAppInitializer.configure_logging() (superset/initialization/
# __init__.py), before it dispatches to the (deployment-replaceable)
# LOGGING_CONFIGURATOR. That's now the primary suppression point for the
# web app and celery workers; this one remains as a fallback for standalone
# scripts that import this module without going through create_app()
# (filterwarnings() calls are idempotent, so registering it twice is
# harmless).
warnings.filterwarnings(
    "ignore",
    message=r"pkg_resources is deprecated as an API",
    category=UserWarning,
    module=r"sqlalchemy_redshift(?:\..*)?",
)

logger = logging.getLogger()

# Regular expressions to catch custom errors
CONNECTION_ACCESS_DENIED_REGEX = re.compile(
    'password authentication failed for user "(?P<username>.*?)"'
)
CONNECTION_INVALID_HOSTNAME_REGEX = re.compile(
    'could not translate host name "(?P<hostname>.*?)" to address: '
    "nodename nor servname provided, or not known"
)
CONNECTION_PORT_CLOSED_REGEX = re.compile(
    r"could not connect to server: Connection refused\s+Is the server "
    r'running on host "(?P<hostname>.*?)" (\(.*?\) )?and accepting\s+TCP/IP '
    r"connections on port (?P<port>.*?)\?"
)
CONNECTION_HOST_DOWN_REGEX = re.compile(
    r"could not connect to server: (?P<reason>.*?)\s+Is the server running on "
    r'host "(?P<hostname>.*?)" (\(.*?\) )?and accepting\s+TCP/IP '
    r"connections on port (?P<port>.*?)\?"
)
CONNECTION_UNKNOWN_DATABASE_REGEX = re.compile(
    'database "(?P<database>.*?)" does not exist'
)


class RedshiftEngineSpec(BasicParametersMixin, PostgresBaseEngineSpec):
    engine = "redshift"
    engine_name = "Amazon Redshift"
    max_column_name_length = 127
    default_driver = "psycopg2"

    # Select the database on the connection. Qualifying tables with a catalog
    # would turn schema-less tables into ambiguous two-part names.
    supports_catalog = True
    supports_dynamic_catalog = True

    # Unlike PostgreSQL, Redshift ignores trailing blanks when it compares
    # character values -- for ``VARCHAR`` as well as ``CHAR`` -- so ``'US '``
    # and ``'US'`` are equal here and the inherited ``True`` would be wrong.
    # Partition filter mapping reads this to decide whether ``col = v`` implies
    # ``T(col) = T(v)``; under this comparison it does not, because ``lower()``
    # of the two differs by a space the engine was ignoring.
    binary_string_comparison = False

    # Redshift shares PostgreSQL's date/time input, so a text day key mirrors
    # here too. Named rather than inherited: see the constant's own note.
    temporal_literal_formats = POSTGRES_TEMPORAL_LITERAL_FORMATS

    @classmethod
    def epoch_ms_to_dttm(cls) -> str:
        # The inherited ``(({col})/1000)`` is INT8 / INT8 on a BIGINT column,
        # which Redshift returns as INT8 (see "Computations with numeric
        # values"), so the milliseconds were dropped. Dividing by a decimal
        # literal gives a DECIMAL with a scale of at least 4, which keeps them.
        # Redshift documents interval units down to seconds only, so this
        # scales ``interval '1 second'`` rather than ``'1 millisecond'``.
        return "(timestamp 'epoch' + ({col}) / 1000.0 * interval '1 second')"

    @classmethod
    def epoch_us_to_dttm(cls) -> str:
        # Same idea, split into whole seconds plus the microsecond remainder
        # (as PostgresEngineSpec does) so a large value does not lose its
        # last digits if the interval product goes through a double.
        return (
            "(timestamp 'epoch' + floor(({col}) / 1000000.0) * interval '1 second'"
            " + (({col}) - floor(({col}) / 1000000.0) * 1000000) / 1000000.0"
            " * interval '1 second')"
        )

    sqlalchemy_uri_placeholder = (
        "redshift+psycopg2://user:password@host:port/dbname[?key=value&key=value...]"
    )

    encryption_parameters = {"sslmode": "verify-ca"}

    metadata = {
        "description": "Amazon Redshift is a fully managed data warehouse service.",
        "logo": "redshift.png",
        "homepage_url": "https://aws.amazon.com/redshift/",
        "categories": [
            DatabaseCategory.CLOUD_AWS,
            DatabaseCategory.ANALYTICAL_DATABASES,
            DatabaseCategory.PROPRIETARY,
        ],
        "pypi_packages": ["sqlalchemy-redshift"],
        "connection_string": "redshift+psycopg2://{username}:{password}@{host}:5439/{database}",
        "default_port": 5439,
        "parameters": {
            "username": "Database username",
            "password": "Database password",
            "host": "AWS Endpoint",
            "port": "Default 5439",
            "database": "Database name",
        },
        "drivers": [
            {
                "name": "psycopg2",
                "pypi_package": "psycopg2",
                "connection_string": (
                    "redshift+psycopg2://{username}:{password}@{host}:5439/{database}"
                ),
                "is_recommended": True,
            },
            {
                "name": "redshift_connector",
                "pypi_package": "redshift_connector",
                "connection_string": (
                    "redshift+redshift_connector://{username}:{password}"
                    "@{host}:5439/{database}"
                ),
                "is_recommended": False,
                "notes": "Supports IAM-based credentials for clusters and serverless.",
            },
        ],
        "authentication_methods": [
            {
                "name": "IAM Credentials (Cluster)",
                "description": (
                    "Use IAM-based temporary database credentials for Redshift clusters"
                ),
                "requirements": (
                    "IAM role must have redshift:GetClusterCredentials permission"
                ),
                "connection_string": "redshift+redshift_connector://",
                "engine_parameters": {
                    "connect_args": {
                        "iam": True,
                        "database": "<database>",
                        "cluster_identifier": "<cluster_identifier>",
                        "db_user": "<db_user>",
                    }
                },
            },
            {
                "name": "IAM Role (Serverless)",
                "description": (
                    "Authenticate using the IAM role attached to the environment "
                    "(EC2 instance profile, ECS task role, etc.). "
                    "No credentials needed."
                ),
                "requirements": (
                    "The attached IAM role must have "
                    "redshift-serverless:GetCredentials and "
                    "redshift-serverless:GetWorkgroup permissions."
                ),
                "connection_string": "redshift+redshift_connector://",
                "engine_parameters": {
                    "connect_args": {
                        "iam": True,
                        "is_serverless": True,
                        "serverless_acct_id": "<aws account number>",
                        "serverless_work_group": "<redshift work group>",
                        "database": "<database>",
                        "user": "IAMR:<superset iam role name>",
                    }
                },
            },
            {
                "name": "IAM Access Key (Serverless)",
                "description": (
                    "Authenticate using explicit AWS access key and secret. "
                    "Suitable for local development or CI environments without "
                    "an attached IAM role."
                ),
                "requirements": (
                    "The IAM user must have "
                    "redshift-serverless:GetCredentials and "
                    "redshift-serverless:GetWorkgroup permissions."
                ),
                "connection_string": "redshift+redshift_connector://",
                "engine_parameters": {
                    "connect_args": {
                        "iam": True,
                        "is_serverless": True,
                        "serverless_acct_id": "<aws account number>",
                        "serverless_work_group": "<redshift work group>",
                        "database": "<database>",
                        "host": "<endpoint>",
                        "port": 5439,
                        "region": "<aws region>",
                        "access_key_id": "<aws access key id>",
                        "secret_access_key": "<aws secret access key>",
                    }
                },
            },
        ],
    }

    custom_errors: dict[Pattern[str], tuple[str, SupersetErrorType, dict[str, Any]]] = {
        CONNECTION_ACCESS_DENIED_REGEX: (
            __('Either the username "%(username)s" or the password is incorrect.'),
            SupersetErrorType.CONNECTION_ACCESS_DENIED_ERROR,
            {"invalid": ["username", "password"]},
        ),
        CONNECTION_INVALID_HOSTNAME_REGEX: (
            __('The hostname "%(hostname)s" cannot be resolved.'),
            SupersetErrorType.CONNECTION_INVALID_HOSTNAME_ERROR,
            {"invalid": ["host"]},
        ),
        CONNECTION_PORT_CLOSED_REGEX: (
            __('Port %(port)s on hostname "%(hostname)s" refused the connection.'),
            SupersetErrorType.CONNECTION_PORT_CLOSED_ERROR,
            {"invalid": ["host", "port"]},
        ),
        CONNECTION_HOST_DOWN_REGEX: (
            __(
                'The host "%(hostname)s" might be down, and can\'t be '
                "reached on port %(port)s."
            ),
            SupersetErrorType.CONNECTION_HOST_DOWN_ERROR,
            {"invalid": ["host", "port"]},
        ),
        CONNECTION_UNKNOWN_DATABASE_REGEX: (
            __(
                'We were unable to connect to your database named "%(database)s".'
                " Please verify your database name and try again."
            ),
            SupersetErrorType.CONNECTION_UNKNOWN_DATABASE_ERROR,
            {"invalid": ["database"]},
        ),
    }

    @staticmethod
    def _iam_catalog(database: Database) -> str | None:
        # Superset mints temporary credentials for this specific database.
        extra = json.loads(database.encrypted_extra or "{}")
        iam = extra.get("aws_iam") or {}
        return iam.get("db_name") if iam.get("enabled") else None

    @classmethod
    def get_catalog_for_connection(
        cls, database: Database, uri: URL, catalog: str | None
    ) -> str | None:
        fixed = cls._iam_catalog(database)
        if fixed and catalog and catalog != fixed:
            raise ValueError(__("Redshift IAM credentials are database-specific."))
        return fixed or catalog

    @classmethod
    def adjust_engine_params(
        cls,
        uri: URL,
        connect_args: dict[str, Any],
        catalog: str | None = None,
        schema: str | None = None,
    ) -> tuple[URL, dict[str, Any]]:
        """
        Set the catalog (database).
        """
        if catalog:
            uri = uri.set(database=catalog)
            # IAM connections pass the database in connect_args instead
            if "database" in connect_args:
                connect_args["database"] = catalog

        return uri, connect_args

    @classmethod
    def get_default_catalog(cls, database: Database) -> str | None:
        """
        Return the default catalog for a given database.

        IAM connections may leave the URL database empty and pass it in
        ``connect_args`` instead.
        """
        if fixed := cls._iam_catalog(database):
            return fixed
        if database.url_object.database:
            return database.url_object.database

        connect_args = (
            database.get_extra().get("engine_params", {}).get("connect_args", {})
        )
        return connect_args.get("database")

    @classmethod
    def get_catalog_names(
        cls,
        database: Database,
        inspector: Inspector,
    ) -> set[str]:
        """
        Return all catalogs.

        In Redshift, a catalog is called a "database". SVV_REDSHIFT_DATABASES
        also lists databases created from datashares, which pg_database does not.
        """
        if fixed := cls._iam_catalog(database):
            return {fixed}
        with inspector.engine.connect() as conn:
            return {
                catalog
                for (catalog,) in conn.execute(
                    sa.text("SELECT database_name FROM svv_redshift_databases")
                )
            }

    @classmethod
    def normalize_table_name_for_upload(
        cls,
        table_name: str,
        schema_name: str | None = None,
    ) -> tuple[str, str | None]:
        """
        Redshift folds unquoted identifiers to lowercase.

        :param table_name: The table name to normalize
        :param schema_name: The schema name to normalize (optional)
        :return: Tuple of (normalized_table_name, normalized_schema_name)
        """
        return (
            table_name.lower(),
            schema_name.lower() if schema_name else None,
        )

    # Sensitive fields that should be masked in encrypted_extra.
    # This follows the pattern used by other engine specs (bigquery, snowflake, etc.)
    # that specify exact paths rather than using the base class's catch-all "$.*".
    encrypted_extra_sensitive_fields = {
        "$.aws_iam.external_id": "AWS IAM External ID",
        "$.aws_iam.role_arn": "AWS IAM Role ARN",
    }

    # Redshift inherits `PostgresBaseEngineSpec._extended_aggregations` for
    # STDDEV_SAMP/VAR_SAMP (plain, non-sort-based aggregate calls), but
    # overrides MEDIAN here instead of inheriting Postgres's spelling.
    # Postgres has no native MEDIAN function and compiles it to
    # `percentile_cont(0.5) WITHIN GROUP (ORDER BY col)`; Redshift, unlike
    # Postgres, documents a native `MEDIAN(x)` aggregate function. Using
    # that native spelling -- rather than the inherited WITHIN-GROUP form --
    # also sidesteps a documented Redshift restriction rejecting more than
    # one sort-based aggregate (MEDIAN, PERCENTILE_CONT, LISTAGG WITHIN
    # GROUP, ...) with a different ORDER BY in the same query, e.g.
    # `MEDIAN(sales)` alongside `MEDIAN(margin)`: a plain function call has
    # no explicit ORDER BY clause to conflict.
    _extended_aggregations: dict[str, Callable[[ColumnElement], ColumnElement]] = {
        "MEDIAN": sa.func.median,
        "STDDEV_SAMP": PostgresBaseEngineSpec._extended_aggregations["STDDEV_SAMP"],
        "VAR_SAMP": PostgresBaseEngineSpec._extended_aggregations["VAR_SAMP"],
    }

    @staticmethod
    def update_params_from_encrypted_extra(
        database: Database,
        params: dict[str, Any],
    ) -> None:
        """
        Extract sensitive parameters from encrypted_extra.

        Handles AWS IAM authentication for Redshift Serverless if configured,
        then merges any remaining encrypted_extra keys into params.
        """
        if not database.encrypted_extra:
            return

        try:
            encrypted_extra = json.loads(database.encrypted_extra)
        except json.JSONDecodeError as ex:
            logger.error(ex, exc_info=True)
            raise

        # Handle AWS IAM auth: pop the key so it doesn't reach create_engine()
        iam_config = encrypted_extra.pop("aws_iam", None)
        if iam_config and iam_config.get("enabled"):
            from superset.db_engine_specs.aws_iam import AWSIAMAuthMixin

            AWSIAMAuthMixin._apply_redshift_iam_authentication(
                database, params, iam_config
            )

        # Standard behavior: merge remaining keys into params
        if encrypted_extra:
            params.update(encrypted_extra)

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

        For regular engines this calls the `pandas.DataFrame.to_sql` method.
        Overrides the base class to allow for pandas string types to be
        used as nvarchar(max) columns, as redshift does not support
        text data types.

        Note this method does not create metadata for the table.

        :param database: The database to upload the data to
        :param table: The table to upload the data to
        :param df: The dataframe with data to be uploaded
        :param to_sql_kwargs: The kwargs to be passed to pandas.DataFrame.to_sql` method
        """
        to_sql_kwargs = to_sql_kwargs or {}
        to_sql_kwargs["dtype"] = {
            # uses the max size for redshift nvarchar(65335)
            # the default object and string types create a varchar(256)
            col_name: NVARCHAR(length=65535)
            for col_name, type in zip(df.columns, df.dtypes, strict=False)
            if isinstance(type, pd.StringDtype)
        }

        super().df_to_sql(
            df=df, database=database, table=table, to_sql_kwargs=to_sql_kwargs
        )

    @staticmethod
    def _mutate_label(label: str) -> str:
        """
        Redshift only supports lowercase column names and aliases.

        :param label: Expected expression label
        :return: Conditionally mutated label
        """
        return label.lower()

    @classmethod
    def get_cancel_query_id(cls, cursor: Any, query: Query) -> str | None:
        """
        Get Redshift PID that will be used to cancel all other running
        queries in the same session.

        :param cursor: Cursor instance in which the query will be executed
        :param query: Query instance
        :return: Redshift PID
        """
        cursor.execute("SELECT pg_backend_pid()")
        row = cursor.fetchone()
        return row[0]

    @classmethod
    def cancel_query(cls, cursor: Any, query: Query, cancel_query_id: str) -> bool:
        """
        Cancel query in the underlying database.

        :param cursor: New cursor instance to the db of the query
        :param query: Query instance
        :param cancel_query_id: Redshift PID
        :return: True if query cancelled successfully, False otherwise
        """
        # Validate cancel_query_id to prevent SQL injection
        # Redshift pg_backend_pid() returns an integer
        if not cls.validate_cancel_query_id(cancel_query_id, r"^\d+$"):
            return False

        try:
            logger.info("Killing Redshift PID:%s", str(cancel_query_id))
            cursor.execute(
                "SELECT pg_cancel_backend(procpid) "  # noqa: S608
                "FROM pg_stat_activity "
                f"WHERE procpid='{cancel_query_id}'"
            )
            cursor.close()
        except Exception:  # pylint: disable=broad-except
            return False
        return True

    @classmethod
    def get_allow_cost_estimate(cls, extra: dict[str, Any]) -> bool:
        """Redshift can estimate query cost with EXPLAIN."""
        return True

    @classmethod
    def estimate_statement_cost(
        cls, database: Database, statement: str, cursor: Any
    ) -> dict[str, Any]:
        """
        Return the planner's estimate from the top node of the query plan.

        ``EXPLAIN`` shows the plan without running the query. Its first row
        is the top node, e.g. ``XN Hash Join DS_DIST_OUTER
        (cost=2.52..58653620.93 rows=8712 width=43)``. The costs are relative
        units for comparing plans, and ``rows`` is the estimated output, not
        the rows scanned, so Redshift gives no scanned amount:
        https://docs.aws.amazon.com/redshift/latest/dg/r_EXPLAIN.html
        """
        cursor.execute(f"EXPLAIN {statement}")
        row = cursor.fetchone()
        match = re.search(
            r"cost=([\d.]+)\.\.([\d.]+) rows=(\d+)", row[0] if row else ""
        )
        if not match:
            logger.debug("Could not read a cost estimate from the plan: %s", row)
            return {"startup_cost_units": None, "cost_units": None, "rows_output": None}
        return {
            "startup_cost_units": float(match.group(1)),
            "cost_units": float(match.group(2)),
            "rows_output": int(match.group(3)),
        }

    @classmethod
    def query_cost_formatter(
        cls, raw_cost: list[dict[str, Any]]
    ) -> list[dict[str, str]]:
        """
        Show the plan estimate with thousands separators.

        SQL Lab renders every key as a column, so the raw numbers are left out;
        callers that need them read ``estimate_query_cost()`` before formatting.
        Every row has the same keys, blank when the plan could not be read,
        since the result is shown as one table.
        """

        def cost(value: Any) -> str:
            return "" if value is None else f"{value:,.2f}"

        def count(value: Any) -> str:
            return "" if value is None else humanize.intcomma(value)

        return [
            {
                __("Start-up cost"): cost(row.get("startup_cost_units")),
                __("Total cost"): cost(row.get("cost_units")),
                __("Estimated output rows"): count(row.get("rows_output")),
            }
            for row in raw_cost
        ]

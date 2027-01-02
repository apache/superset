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
from collections.abc import Iterator
from typing import Any

import requests
from flask import current_app as app
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import joinedload, Query

try:
    from odps import ODPS, options as odps_options
    from odps.errors import BaseODPSError
except ImportError:
    ODPS = None
    odps_options = None
    BaseODPSError = None

from superset import is_feature_enabled
from superset.commands.database.exceptions import DatabaseInvalidError
from superset.commands.database.ssh_tunnel.exceptions import SSHTunnelingNotEnabledError
from superset.connectors.sqla.models import SqlaTable
from superset.daos.base import BaseDAO, SKIP_VISIBILITY_FILTER_CLASSES
from superset.databases.filters import DatabaseFilter
from superset.databases.ssh_tunnel.models import SSHTunnel
from superset.databases.utils import make_url_safe
from superset.exceptions import SupersetException
from superset.extensions import db
from superset.models.core import Database, DatabaseUserOAuth2Tokens
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.models.sql_lab import SavedQuery, TabState
from superset.utils.core import DatasourceType
from superset.utils.ssh_tunnel import unmask_password_info

logger = logging.getLogger(__name__)

RELATED_DATASET_BATCH_SIZE = 100


class DatabaseDAO(BaseDAO[Database]):
    base_filter = DatabaseFilter

    @staticmethod
    def _related_datasets_query(database_id: int) -> Query[SqlaTable]:
        return (
            db.session.query(SqlaTable)
            .filter(SqlaTable.database_id == database_id)
            .execution_options(**{SKIP_VISIBILITY_FILTER_CLASSES: {SqlaTable}})
        )

    @classmethod
    def _iter_related_datasets(cls, database_id: int) -> Iterator[SqlaTable]:
        """Yield dataset dependents in bounded batches, including archived rows."""
        last_id: int | None = None
        while True:
            query = cls._related_datasets_query(database_id)
            if last_id is not None:
                query = query.filter(SqlaTable.id > last_id)
            batch = query.order_by(SqlaTable.id).limit(RELATED_DATASET_BATCH_SIZE).all()
            if not batch:
                return
            yield from batch
            last_id = batch[-1].id

    @classmethod
    def create(
        cls,
        item: Database | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> Database:
        """
        Create a new database, with an optional SSH tunnel.
        """
        ssh_tunnel_attributes = (
            attributes.pop("ssh_tunnel", None) if attributes else None
        )

        database = super().create(item, attributes)

        if ssh_tunnel_attributes:
            if not is_feature_enabled("SSH_TUNNELING"):
                raise SSHTunnelingNotEnabledError()

            database.ssh_tunnel = SSHTunnel(**ssh_tunnel_attributes)

        return database

    @classmethod
    def find_by_id(
        cls,
        model_id: str | int,
        skip_base_filter: bool = False,
        id_column: str | None = None,
        query_options: list[Any] | None = None,
        *,
        skip_visibility_filter: bool = False,
        force_fetch: bool | None = None,
    ) -> Database | None:
        """
        Find a database by id, eagerly loading the SSH tunnel relationship.
        """
        all_options = [joinedload(Database.ssh_tunnel)]
        if query_options:
            all_options.extend(query_options)
        query = cls._query(force_fetch).options(*all_options)
        if skip_visibility_filter:
            query = query.execution_options(
                **{SKIP_VISIBILITY_FILTER_CLASSES: {cls.model_cls}}
            )
        query = cls._apply_base_filter(query, skip_base_filter)

        column_name = id_column or cls.id_column_name
        if not hasattr(cls.model_cls, column_name):
            raise AttributeError(
                "{0} has no column {1}".format(cls.model_cls, column_name)
            )

        column = getattr(cls.model_cls, column_name)
        return query.filter(column == model_id).one_or_none()

    @classmethod
    def update(
        cls,
        item: Database | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> Database:
        """
        Unmask ``encrypted_extra`` before updating.

        When a database is edited the user sees a masked version of ``encrypted_extra``,
        depending on the engine spec. Eg, BigQuery will mask the ``private_key`` attribute
        of the credentials.

        The masked values should be unmasked before the database is updated.
        """  # noqa: E501
        attributes = attributes or {}

        if item and "encrypted_extra" in attributes:
            attributes["encrypted_extra"] = item.db_engine_spec.unmask_encrypted_extra(
                item.encrypted_extra,
                attributes["encrypted_extra"],
            )

        # update SSH tunnel
        if "ssh_tunnel" not in attributes:
            # keep existing tunnel if it exists
            ssh_tunnel = item.ssh_tunnel if item else None
        elif attributes["ssh_tunnel"] is None:
            # remove existing tunnel
            ssh_tunnel = None
        else:
            # update existing tunnel or create a new one
            ssh_tunnel_attributes = attributes.pop("ssh_tunnel")

            # when updating the tunnel, passwords are sent masked to the frontend; if
            # they arrive back masked we need to unmask them
            if item and item.ssh_tunnel:
                ssh_tunnel_attributes = unmask_password_info(
                    ssh_tunnel_attributes,
                    item.ssh_tunnel,
                )

                # delete existing SSH tunnel first
                item.ssh_tunnel = None
                db.session.flush()

            ssh_tunnel = SSHTunnel(**ssh_tunnel_attributes)

        database = super().update(item, attributes)
        database.ssh_tunnel = ssh_tunnel

        return database

    @staticmethod
    def validate_uniqueness(database_name: str) -> bool:
        database_query = db.session.query(Database).filter(
            Database.database_name == database_name
        )
        return not db.session.query(database_query.exists()).scalar()

    @staticmethod
    def validate_update_uniqueness(database_id: int, database_name: str) -> bool:
        database_query = db.session.query(Database).filter(
            Database.database_name == database_name,
            Database.id != database_id,
        )
        return not db.session.query(database_query.exists()).scalar()

    @staticmethod
    def get_database_by_name(database_name: str) -> Database | None:
        """
        Look up a database by name, scoped to the requesting user's object-level
        visibility (the same ``DatabaseFilter`` boundary ``find_by_id``/
        ``get_connection`` already apply). An unfiltered lookup would let any
        principal with class-level ``can_write`` reference an arbitrary
        existing database by name -- including one they have no catalog,
        schema, datasource, or database access to -- and ride along with
        whatever secret-rehydration behavior callers apply to the result.
        """
        query = db.session.query(Database).filter(
            Database.database_name == database_name
        )
        query = DatabaseDAO._apply_base_filter(query)
        return query.one_or_none()

    @staticmethod
    def build_db_for_connection_test(
        server_cert: str,
        extra: str,
        impersonate_user: bool,
        encrypted_extra: str,
        ssh_tunnel: dict[str, Any] | None = None,
    ) -> Database:
        return Database(
            server_cert=server_cert,
            extra=extra,
            impersonate_user=impersonate_user,
            encrypted_extra=encrypted_extra,
            ssh_tunnel=SSHTunnel(**ssh_tunnel) if ssh_tunnel else None,
        )

    @classmethod
    def get_related_objects(cls, database_id: int) -> dict[str, Any]:
        database: Any = cls.find_by_id(database_id)
        dataset_ids = select(SqlaTable.id).where(SqlaTable.database_id == database.id)
        if is_feature_enabled("SOFT_DELETE"):
            dataset_ids = dataset_ids.where(SqlaTable.deleted_at.is_(None))

        # Charts built on a saved query lose their datasource too, because the
        # saved query is deleted along with the database.
        saved_query_ids = select(SavedQuery.id).where(SavedQuery.db_id == database.id)
        charts = (
            db.session.query(Slice)
            .filter(
                or_(
                    and_(
                        Slice.datasource_id.in_(dataset_ids),
                        Slice.datasource_type == DatasourceType.TABLE,
                    ),
                    and_(
                        Slice.datasource_id.in_(saved_query_ids),
                        Slice.datasource_type == DatasourceType.SAVEDQUERY,
                    ),
                )
            )
            .all()
        )
        chart_ids = [chart.id for chart in charts]

        dashboards = (
            (
                db.session.query(Dashboard)
                .join(Dashboard.slices)
                .filter(Slice.id.in_(chart_ids))
            )
            .distinct()
            .all()
        )

        sqllab_tab_states = (
            db.session.query(TabState).filter(TabState.database_id == database_id).all()
        )

        # Datasets are dependents in their own right: ``DeleteDatabaseCommand``
        # refuses to delete a database while any ``SqlaTable`` row references it.
        # Count with the soft-delete visibility filter bypassed, exactly as that
        # validation does. Keep the detail query lazy and batched so its API
        # consumer can stop once it has enough authorized names for the preview.
        related_dataset_count = cls._related_datasets_query(database_id).count()
        related_datasets = cls._iter_related_datasets(database_id)

        # Saved queries are deleted along with the database, for every user.
        saved_query_count = (
            db.session.query(SavedQuery).filter(SavedQuery.db_id == database_id).count()
        )

        return {
            "charts": charts,
            "dashboards": dashboards,
            "sqllab_tab_states": sqllab_tab_states,
            "datasets": related_datasets,
            "dataset_count": related_dataset_count,
            "saved_query_count": saved_query_count,
        }

    @classmethod
    def get_datasets(
        cls,
        database_id: int,
        catalog: str | None,
        schema: str | None,
    ) -> list[SqlaTable]:
        """
        Return all datasets, optionally filtered by catalog/schema.

        :param database_id: The database ID
        :param catalog: The catalog name
        :param schema: The schema name
        :return: A list of SqlaTable objects
        """
        return (
            db.session.query(SqlaTable)
            .filter(
                SqlaTable.database_id == database_id,
                SqlaTable.catalog == catalog,
                SqlaTable.schema == schema,
            )
            .all()
        )

    @staticmethod
    def _get_odps_schema_kwargs(
        uri: str,
        schema: str | None,
        connect_args: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        """
        Build the keyword arguments that locate a table's schema for pyodps.

        Mirrors how the pyodps SQLAlchemy dialect resolves the schema it reports:
        with ``project_as_schema`` set the schema is a project name, otherwise
        it's a schema inside the URI's project. Without a schema nothing is
        passed, so pyodps falls back to the default one.

        ``project_as_schema`` is read where pyodps reads it (``create_connect_args``
        in its ``sqlalchemy_odps.py``). A value in the
        database's ``engine_params.connect_args`` replaces the one from the URI
        when the engine is created, and pyodps takes it by truthiness; ``None``
        makes pyodps ask the server, so nothing is passed for it. In the URI's
        query string pyodps treats every value other than ``false`` as true.

        :param uri: The database's SQLAlchemy URI
        :param schema: Schema the table lives in
        :param connect_args: The database's ``engine_params.connect_args``;
            anything that isn't a dictionary is ignored
        """
        if not schema:
            return {}
        if isinstance(connect_args, dict) and "project_as_schema" in connect_args:
            if connect_args["project_as_schema"] is None:
                return {}
            if connect_args["project_as_schema"]:
                return {"project": schema}
            return {"schema": schema}
        try:
            query = dict(make_url_safe(uri).query)
        except DatabaseInvalidError:
            query = {}
        project_as_schema = query.get("project_as_schema", "false")
        if isinstance(project_as_schema, (list, tuple)):
            project_as_schema = project_as_schema[-1] if project_as_schema else "false"
        if str(project_as_schema).lower() != "false":
            return {"project": schema}
        return {"schema": schema}

    @staticmethod
    def _get_odps_connection(uri: str) -> tuple[str, str, str] | None:
        """
        Read the access id, project and endpoint from an ODPS SQLAlchemy URI.

        The URI has the form
        ``odps://<access id>:<access key>@<project>/?endpoint=<endpoint>``, and
        ``endpoint`` can be anywhere in the query string. Returns ``None`` when
        the URI can't be parsed or one of the three is missing.

        :param uri: The database's SQLAlchemy URI
        """
        try:
            url = make_url_safe(uri)
        except DatabaseInvalidError:
            return None
        endpoint = url.query.get("endpoint")
        if isinstance(endpoint, (list, tuple)):
            # a repeated parameter: the first value is used
            endpoint = endpoint[0] if endpoint else None
        if not (url.username and url.host and endpoint):
            return None
        return url.username, url.host, endpoint

    @classmethod
    def is_odps_partitioned_table(
        cls, database: Database, table_name: str, schema: str | None = None
    ) -> tuple[bool, list[str]]:
        """
        This function is used to determine and retrieve
        partition information of the ODPS table.
        The return values are whether the partition
        table is partitioned and the names of all partition fields.

        :param database: Database instance
        :param table_name: Name of the table
        :param schema: Schema the table lives in; when omitted, the table is
            looked up in the project's default schema
        """
        if not database:
            raise ValueError("Database not found")
        if database.backend != "odps":
            return False, []
        if ODPS is None:
            logger.warning("pyodps is not installed, cannot check ODPS partition info")
            return False, []
        uri = database.sqlalchemy_uri
        access_key = database.password
        if not uri or not isinstance(uri, str):
            logger.warning(
                "Invalid or missing sqlalchemy URI, please provide a correct URI"
            )
            return False, []
        connection = cls._get_odps_connection(uri)
        if connection is None or not access_key:
            logger.warning(
                "ODPS sqlalchemy_uri did not match the expected pattern or the "
                "access key is missing; "
                "unable to determine partition info for table %r",
                table_name,
            )
            return False, []
        access_id, project, endpoint = connection
        try:
            extra = database.get_extra()
        except SupersetException:
            extra = None
        # an ``extra`` that can't be read, or that isn't an object down to its
        # ``engine_params``, leaves the URI to settle how the schema is resolved
        engine_params = extra.get("engine_params") if isinstance(extra, dict) else None
        connect_args = (
            engine_params.get("connect_args")
            if isinstance(engine_params, dict)
            else None
        )
        # `get_table` is a synchronous network call. Bound it with a
        # configurable connect/read timeout so an unreachable or slow ODPS
        # endpoint can't block the worker indefinitely.
        timeout = app.config["ODPS_PARTITION_DETECT_TIMEOUT"]
        if odps_options is not None:
            odps_options.connect_timeout = timeout
            odps_options.read_timeout = timeout
        try:
            odps_client = ODPS(access_id, access_key, project, endpoint=endpoint)
            table = odps_client.get_table(
                table_name,
                **cls._get_odps_schema_kwargs(uri, schema, connect_args),
            )
            partition_spec = table.table_schema.partitions or []
            if partition_spec:
                partition_fields = [partition.name for partition in partition_spec]
                return True, partition_fields
            return False, []
        except (BaseODPSError, requests.exceptions.RequestException) as ex:
            # Network/auth/lookup failures against ODPS shouldn't break table
            # preview; fall back to the non-partitioned path.
            logger.warning(
                "Error fetching ODPS partition info for table %r: %s",
                table_name,
                ex,
            )
            return False, []


class DatabaseUserOAuth2TokensDAO(BaseDAO[DatabaseUserOAuth2Tokens]):
    """
    DAO for OAuth2 tokens.
    """

    @classmethod
    def find_by_database_and_ids(
        cls, database_id: int, token_ids: list[int]
    ) -> list[DatabaseUserOAuth2Tokens]:
        """Get selected OAuth2 tokens belonging to a DB connection in a single query."""
        if not token_ids:
            return []
        return cls.query(
            db.session.query(DatabaseUserOAuth2Tokens).filter(
                DatabaseUserOAuth2Tokens.database_id == database_id,
                DatabaseUserOAuth2Tokens.id.in_(token_ids),
            )
        )

    @classmethod
    def delete_all_tokens(cls, database_id: int) -> None:
        """Delete credentials in bulk without loading every user's token secrets."""
        db.session.query(DatabaseUserOAuth2Tokens).filter_by(
            database_id=database_id
        ).delete(synchronize_session=False)

    @classmethod
    def delete_tokens_for_pair(cls, user_id: int, database_id: int) -> None:
        """
        Delete every token row for a (user_id, database_id) pair.

        Used before inserting a replacement token. Deletes in bulk (rather than
        just the single newest row) so that any pre-existing duplicate rows for
        the pair -- which should be impossible given the unique index, but have
        been observed in production -- don't trip the unique constraint on the
        subsequent insert.
        """
        db.session.query(DatabaseUserOAuth2Tokens).filter_by(
            user_id=user_id, database_id=database_id
        ).delete(synchronize_session=False)

    @classmethod
    def get_database(cls, database_id: int) -> Database | None:
        """
        Returns the database.

        Note that this is different from `DatabaseDAO.find_by_id(database_id)` because
        this DAO doesn't have any filters, so it can be called even for users without
        database access (which is necessary for OAuth2).
        """
        return db.session.query(Database).filter_by(id=database_id).one_or_none()

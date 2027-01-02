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
import gzip
import io
import ipaddress
import logging
import os
import re
import socket
from functools import partial
from http.client import HTTPConnection, HTTPResponse, HTTPSConnection
from typing import Any, NamedTuple
from urllib import request
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler

import pandas as pd
from flask import current_app as app
from flask_babel import gettext as __
from jinja2.exceptions import TemplateError
from pandas.errors import OutOfBoundsDatetime
from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    MetaData,
    or_,
    String,
    Table as SqlAlchemyTable,
    Text,
)
from sqlalchemy.exc import MultipleResultsFound
from sqlalchemy.types import TypeEngine

from superset import db, security_manager
from superset.commands.dataset.exceptions import (
    DatasetAccessDeniedError,
    DatasetForbiddenDataURI,
    DatasetRLSWriteRequiredError,
    get_template_render_error_msg,
    MultiCatalogDisabledValidationError,
    TEMPLATE_RENDER_ERRORS,
)
from superset.commands.exceptions import (
    ForbiddenError,
    ImportDatasetConflictError,
    ImportFailedError,
    ImportRefusedError,
)
from superset.commands.importers.exceptions import IncorrectFormatError
from superset.commands.importers.v1.data_loads import defer_data_load
from superset.commands.importers.v1.utils import (
    find_existing_by_import_identity,
    find_existing_for_import,
)
from superset.commands.security.utils import raise_for_datasource_access
from superset.connectors.sqla.models import RowLevelSecurityFilter, SqlaTable
from superset.connectors.sqla.partition_mapping import (
    drop_unmapped_value_transforms,
    is_unfinished,
    stored_expression_error,
    validate_transform,
)
from superset.constants import SKIP_VISIBILITY_FILTER_CLASSES
from superset.daos.dataset import DatasetDAO, find_invalid_date_format_column
from superset.daos.security import RLSDAO
from superset.exceptions import SupersetParseError, SupersetSecurityException
from superset.models.core import Database
from superset.models.helpers import (
    ChildMultipleResultsFound,
    parse_template_params,
    template_params_equivalent,
    template_params_for_access_check,
)
from superset.sql.parse import Table
from superset.utils import json
from superset.utils.core import get_user, RowLevelSecurityFilterType
from superset.utils.network import is_safe_host, is_safe_ip

logger = logging.getLogger(__name__)


class _ValidatingRedirectHandler(HTTPRedirectHandler):
    """Re-validates the redirect target URL before following any HTTP redirect.

    Prevents bypasses where an initial URL passes validation but a subsequent
    redirect points to a disallowed destination.
    """

    def redirect_request(
        self,
        req: request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> request.Request | None:
        """Validate each redirect target before delegating to the parent handler."""
        # Resolve relative redirects against the originating request URL so that
        # validate_data_uri receives a fully-qualified URL in all cases.
        absolute_url = urljoin(req.full_url, newurl)
        validate_data_uri(absolute_url)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _raise_for_unsafe_peer(sock: socket.socket) -> None:
    """
    Validate that an established connection's actual peer is publicly
    routable, so the address reached matches the policy applied to the host.
    """
    peer = sock.getpeername()[0]
    if not is_safe_ip(ipaddress.ip_address(peer)):
        raise DatasetForbiddenDataURI()


class _PeerValidatingHTTPConnection(HTTPConnection):
    """HTTP connection that validates the peer address on connect."""

    def connect(self) -> None:
        super().connect()
        _raise_for_unsafe_peer(self.sock)


class _PeerValidatingHTTPSConnection(HTTPSConnection):
    """HTTPS connection that validates the peer address after the handshake."""

    def connect(self) -> None:
        super().connect()
        _raise_for_unsafe_peer(self.sock)


class _PeerValidatingHTTPHandler(request.HTTPHandler):
    """Opens HTTP connections through the peer-validating connection class."""

    def http_open(self, req: request.Request) -> HTTPResponse:
        return self.do_open(_PeerValidatingHTTPConnection, req)


class _PeerValidatingHTTPSHandler(request.HTTPSHandler):
    """Opens HTTPS connections through the peer-validating connection class."""

    def https_open(self, req: request.Request) -> HTTPResponse:
        context = self._context  # type: ignore[attr-defined]
        return self.do_open(_PeerValidatingHTTPSConnection, req, context=context)


CHUNKSIZE = 512
VARCHAR = re.compile(r"VARCHAR\((\d+)\)", re.IGNORECASE)

JSON_KEYS = {"params", "template_params", "extra"}


type_map = {
    "BOOLEAN": Boolean(),
    "VARCHAR": String(255),
    "STRING": String(255),
    "TEXT": Text(),
    "BIGINT": BigInteger(),
    "FLOAT": Float(),
    "FLOAT64": Float(),
    "DOUBLE PRECISION": Float(),
    "DATE": Date(),
    "DATETIME": DateTime(),
    "TIMESTAMP WITHOUT TIME ZONE": DateTime(timezone=False),
    "TIMESTAMP WITH TIME ZONE": DateTime(timezone=True),
}


def get_sqla_type(native_type: str) -> TypeEngine:
    if native_type.upper() in type_map:
        return type_map[native_type.upper()]

    if match := VARCHAR.match(native_type):
        size = int(match.group(1))
        return String(size)

    raise Exception(  # pylint: disable=broad-exception-raised
        f"Unknown type: {native_type}"
    )


def get_dtype(df: pd.DataFrame, dataset: SqlaTable) -> dict[str, TypeEngine]:
    return {
        column.column_name: get_sqla_type(column.type)
        for column in dataset.columns
        if column.column_name in df.keys()
    }


def validate_data_uri(data_uri: str) -> None:
    """
    Validate that the data URI is permitted for dataset import.

    Local ``file://`` URIs are allowed only when the path is confined to the
    bundled examples folder.  All remote URIs must use the ``http`` or ``https``
    scheme, match a pattern in ``DATASET_IMPORT_ALLOWED_DATA_URLS`` *and* resolve
    to a publicly-routable host.

    :param data_uri: the URI to validate
    :raises DatasetForbiddenDataURI: if the URI is not permitted
    """
    parsed = urlparse(data_uri)
    # ``urlparse`` lower-cases the scheme, so gating on it (rather than a
    # case-sensitive ``startswith("file://")``) also rejects mixed-case
    # variants like ``FiLe://`` that would otherwise skip the local-file
    # sandbox check below.
    if parsed.scheme == "file":
        from urllib.request import url2pathname

        from superset.examples.helpers import get_examples_folder

        # Reject non-local authority components (e.g. file://remotehost/path).
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            raise DatasetForbiddenDataURI()
        # url2pathname handles URL-encoded characters and platform path separators.
        file_path = url2pathname(parsed.path)
        # Resolve symlinks and relative components before comparing.
        real_path = os.path.realpath(file_path)
        examples_folder = os.path.realpath(get_examples_folder())
        if not real_path.startswith(examples_folder + os.sep):
            raise DatasetForbiddenDataURI()
        return

    # Remote data is fetched through urllib's http/https openers, which are the
    # only schemes wired with the connected-peer check in ``load_data``. Keep
    # the accepted schemes aligned with that handling by constraining remote
    # fetches to ``http`` and ``https``; any other scheme (ftp, ftps, data,
    # gopher, ...) would otherwise fall through to a stock urllib handler that
    # the peer check does not cover.
    if parsed.scheme not in ("http", "https"):
        raise DatasetForbiddenDataURI()

    allowed_urls = app.config["DATASET_IMPORT_ALLOWED_DATA_URLS"]
    for allowed_url in allowed_urls:
        try:
            match = re.match(allowed_url, data_uri)
        except re.error:
            logger.exception(
                "Invalid regular expression on DATASET_IMPORT_ALLOWED_URLS"
            )
            raise
        if match:
            if not app.config["DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS"]:
                hostname = parsed.hostname
                # Fail-closed: reject URIs that have no parseable hostname as
                # well as those that resolve to non-public addresses.
                if not hostname or not is_safe_host(hostname):
                    raise DatasetForbiddenDataURI()
            return
    raise DatasetForbiddenDataURI()


def find_existing_dataset_by_identity(config: dict[str, Any]) -> SqlaTable | None:
    """
    The active dataset an import binds ``config`` to by physical identity.

    ``find_existing_by_import_identity`` compares the catalog exactly, as
    ``import_from_dict`` does. On a connection limited to its default catalog
    a legacy row may store another spelling of that catalog (or ``NULL``), and
    is still the same physical table: missing it would import a duplicate.
    Rows matched that way are returned too; ``_import_dataset`` moves them onto
    the folded spelling before ``import_from_dict`` runs so the two agree.
    """
    config = {**config, "catalog": _folded_catalog(config)}
    if existing := find_existing_by_import_identity(SqlaTable, config):
        return existing

    catalog = config["catalog"]
    database_id = config.get("database_id")
    table_name = config.get("table_name")
    if not catalog or database_id is None or table_name is None:
        return None
    database = db.session.query(Database).filter_by(id=database_id).first()
    # Checked before resolving the default, which can open a connection.
    if database is None or not database.folds_catalog_spellings():
        return None
    default_catalog = database.get_default_catalog()
    if catalog != default_catalog:
        return None

    aliases = DatasetDAO.default_catalog_aliases(database, default_catalog) - {catalog}
    query = db.session.query(SqlaTable).filter(
        SqlaTable.database_id == database_id,
        SqlaTable.table_name == table_name,
        or_(SqlaTable.catalog.in_(aliases), SqlaTable.catalog.is_(None)),
    )
    # Mirror ``import_from_dict``: a null key drops out of the lookup.
    if config.get("schema") is not None:
        query = query.filter(SqlaTable.schema == config["schema"])
    return query.order_by(SqlaTable.id).first()


def _folded_catalog(config: dict[str, Any]) -> str | None:
    """The config's catalog under the name its target connection stores it by."""
    catalog = config.get("catalog")
    database_id = config.get("database_id")
    if not catalog or database_id is None:
        return catalog
    database = db.session.query(Database).filter_by(id=database_id).first()
    return database.normalize_catalog(catalog) if database is not None else catalog


def normalize_catalog(config: dict[str, Any]) -> None:
    """
    Store the catalog under the name the target connection knows it by.

    A bundle carries the catalog as its source stored it; the target may spell
    the same catalog differently (eg, a Snowflake URI in lowercase and the
    bundle in uppercase). Folding it first lets identity matching, uniqueness
    and ``validate_catalog`` all see the target's spelling. Only a connection
    limited to its default catalog folds: with multi-catalog enabled another
    spelling may name a distinct, case-sensitive catalog.
    """
    if config.get("catalog"):
        config["catalog"] = _folded_catalog(config)


def validate_catalog(config: dict[str, Any]) -> None:
    """
    Reject a non-default catalog when the target database has multi-catalog
    disabled, matching the dataset update validation so an import can't silently
    bind a dataset to an unintended catalog (and route queries to it).
    """
    catalog = config.get("catalog")
    database_id = config.get("database_id")
    if not catalog or database_id is None:
        return

    database = db.session.query(Database).filter_by(id=database_id).first()
    if database is None or not database.db_engine_spec.supports_catalog:
        return

    # Only validate when the connection has a known default catalog to compare
    # against; without one there is no "non-default" catalog to reject.
    default_catalog = database.get_default_catalog()
    if (
        default_catalog is not None
        and not database.allow_multi_catalog
        and database.normalize_catalog(catalog) != default_catalog
    ):
        raise MultiCatalogDisabledValidationError()


def _readable_template_params(value: Any) -> dict[str, Any] | None:
    """Template params as execution will read them, or ``None`` if it can't.

    A config's params arrive as a dict, which the import stores as
    ``json.dumps(value)`` (see ``JSON_KEYS``) and execution reads back with
    ``json_to_dict``. That round trip can change values (``NaN`` and dates
    serialize differently), so a dict is put through the same round trip
    before it is compared or rendered.

    ``None`` never equals readable params, so unreadable params always count
    as a change, and the binding check below refuses to render with them.
    """
    try:
        if isinstance(value, dict):
            value = json.dumps(value)
        return parse_template_params(value)
    except (TypeError, ValueError):
        return None


def _raise_for_import_binding_access(
    config: dict[str, Any], existing: SqlaTable | None
) -> None:
    """Authorize the table binding a dataset import will apply.

    Runs BEFORE ``import_from_dict`` mutates the row, against the *requested*
    (``config``) binding rather than the stored dataset: the per-table lookup
    would otherwise resolve the dataset being imported itself (whose ``perm``
    is schema-blind), letting a ``datasource_access`` holder repoint it to
    another schema and read it through chart-data. ``allow_editorship=False``
    means editorship of a same-named dataset is not accepted -- defining or
    repointing a dataset over a table requires real data access to that
    table. Skipped when the binding is unchanged (a metadata-only re-import is
    not a repoint), matching ``UpdateDatasetCommand``.
    """
    database = db.session.query(Database).filter_by(id=config["database_id"]).first()
    if database is None:
        # A missing database is reported downstream by import_from_dict; there
        # is no table binding to authorize here.
        return

    # Resolve the requested binding by MERGING the config over the stored row:
    # an overwrite only applies the keys the upload carries, so an omitted
    # field keeps its stored value. Resolving in isolation would mis-authorize
    # (e.g. omitted ``sql`` -> treat a virtual dataset as physical; omitted
    # ``template_params`` -> render against ``{}`` while the stored params are
    # kept).
    requested_sql = (
        config["sql"] if "sql" in config else (existing.sql if existing else None)
    ) or None
    requested_table_name = config.get("table_name") or (
        existing.table_name if existing else None
    )
    requested_schema = config.get("schema", existing.schema if existing else None)
    requested_catalog = config.get("catalog", existing.catalog if existing else None)
    stored_params = (
        _readable_template_params(existing.template_params) if existing else {}
    )
    if "template_params" in config:
        requested_params = _readable_template_params(config["template_params"])
        # Re-importing the value already stored is not a change, even when it
        # is a legacy non-object value (``import_from_dict`` stores it as
        # ``json.dumps(config[...])``), matching UpdateDatasetCommand's echo
        # handling. Otherwise compared type-sensitively the way execution reads
        # them: ``1`` and ``true`` differ even though the dicts are
        # Python-equal; an unreadable value that is a real change fails closed.
        config_stored_form = (
            json.dumps(config["template_params"])
            if config["template_params"] is not None
            else None
        )
        params_unchanged = (
            existing is not None and config_stored_form == existing.template_params
        ) or (
            requested_params is not None
            and stored_params is not None
            and template_params_equivalent(requested_params, stored_params)
        )
    else:
        requested_params = stored_params
        params_unchanged = True

    if existing is not None and (
        config["database_id"] == existing.database_id
        and requested_sql == (existing.sql or None)
        # A virtual dataset's table_name is only a label -- its SQL is the
        # binding -- so renaming one is not a repoint, as with PUT and
        # ``/datasource/save/``.
        and (bool(requested_sql) or requested_table_name == existing.table_name)
        and requested_schema == existing.schema
        and requested_catalog == existing.catalog
        and params_unchanged
    ):
        # Binding unchanged -- a metadata-only re-import, not a repoint.
        # The database and template_params are part of the binding: an
        # overwrite that keeps table/schema/catalog/sql but points at a
        # different database, or changes the params a templated FROM renders
        # against, still repoints the dataset and must be re-authorized
        # (matching UpdateDatasetCommand).
        return

    if requested_sql:
        if requested_params is None:
            # Execution would read these params differently than any access
            # decision made here could, so fail closed as a bad payload.
            raise IncorrectFormatError("Invalid template_params: must be a JSON object")
        try:
            security_manager.raise_for_access(
                database=database,
                sql=requested_sql,
                # Empty strings would qualify table names against a nonexistent
                # catalog/schema, so they are normalized to None.
                catalog=requested_catalog or None,
                schema=requested_schema or None,
                template_params=template_params_for_access_check(requested_params),
                allow_editorship=False,
            )
        except TEMPLATE_RENDER_ERRORS as ex:
            # SQL that can't be rendered with its params can't be
            # access-checked: fail closed as a bad payload, not a 500.
            raise IncorrectFormatError(
                f"Invalid SQL: {get_template_render_error_msg(ex)}"
            ) from ex
    elif isinstance(requested_table_name, str):
        # A physical dataset always carries a table_name (the import schema
        # requires it); the guard also narrows the type for the check below.
        security_manager.raise_for_access(
            database=database,
            table=Table(
                requested_table_name,
                requested_schema or None,
                requested_catalog or None,
            ),
            allow_editorship=False,
        )


def _default_omitted_monotonic_declarations(columns: list[dict[str, Any]]) -> None:
    """
    Materialize `partition_transform_is_monotonic` wherever a transform is set.

    `ImportV1ColumnSchema` gives the declaration a `load_default` of False so a
    bundle predating the field cannot claim its transform preserves ordering.
    That default never reaches storage: the import pipeline validates the
    payload and then applies the *raw* config, so on an overwrite an omitted key
    keeps whatever is stored -- including a True left behind by the transform
    this bundle is replacing. A non-monotonic transform declared monotonic
    enables range mirrors that exclude rows the filter keeps.

    Only columns that supply a transform are touched, so a re-import that says
    nothing about a column stays idempotent.
    """
    for column in columns:
        if column.get("partition_value_transform"):
            column.setdefault("partition_transform_is_monotonic", False)


def _default_omitted_partition_fields(config: dict[str, Any]) -> None:
    """
    Read an omitted partition mapping field as its default.

    `ExportDatasetsCommand` leaves these fields out of a bundle while they hold
    their defaults, so that a dataset that does not use the feature exports a
    bundle an older Superset -- whose import schemas refuse a field they do not
    know -- can still import. Omitted therefore has to mean "the default", not
    "keep what is stored": the import applies the raw config, so on an overwrite
    an omitted key would otherwise keep a mapping the source dataset does not
    have.
    """
    config.setdefault("partition_column", None)
    config.setdefault("partition_mapped_column", None)
    for column in config.get("columns") or []:
        column.setdefault("partition_value_transform", None)
        column.setdefault("partition_transform_is_monotonic", False)


def drop_unusable_partition_transforms(
    config: dict[str, Any], database: Database | None = None
) -> None:
    """
    Drop a partition value transform the save path would have rejected.

    Import is the one door into this field that does not go through
    `UpdateDatasetCommand`, so a bundle can carry a transform holding Jinja or
    calling a non-deterministic function -- one that will never mirror a filter,
    and that the editor can only report as broken after the fact. Dropping it on
    the way in leaves the column with no transform, a state an owner can see and
    fix, rather than a stored expression that looks configured and is not.

    Deliberately sanitizes rather than raises. A bundle is imported as a whole,
    and failing someone's entire dataset over one unusable expression is a worse
    trade than importing the dataset without it. This is the same bargain
    `DatasetDAO.clear_dangling_partition_mapping` already strikes for a mapping
    whose column went away.

    Neither check answers to the feature flag. The structural check asks
    whether the expression is one this product stores at all; the blocking
    tier of `validate_transform` asks the same question `UpdateDatasetCommand`
    asks of every save, flag on or off. Skipped while the flag was off, a
    transform no save would accept was imported, stored, and waiting for an
    operator to turn the flag on.

    ``database`` is accepted already resolved for the v0 importer, whose bundles
    nest a dataset under the connection being imported and so carry no
    ``database_id`` to look one up by. Resolving it here as before when the
    caller passes nothing.
    """
    columns = config.get("columns")
    if not columns:
        return
    if not any(column.get("partition_value_transform") for column in columns):
        return

    _default_omitted_monotonic_declarations(columns)

    database = database or (
        db.session.query(Database).filter_by(id=config["database_id"]).first()
    )
    if database is None:
        return

    catalog = config.get("catalog")
    schema = config.get("schema")

    for column in columns:
        transform = column.get("partition_value_transform")
        if not transform:
            continue

        reasons: list[str] = []
        # Skipped only for a transform that is not SQL yet, which is the same
        # condition `UpdateDatasetCommand` puts in front of this gate. A PUT
        # stores a half-typed transform and reports the mapping inactive, and
        # `stored_expression_error` fails closed on anything that does not
        # parse -- as it must, for the probe's sake. Asking it here
        # unconditionally made export-then-import discard configuration the
        # editor keeps, flag on or off. Note this is narrower than "does not
        # parse": a multi-statement transform also fails to parse as a
        # statement, and it still has to be dropped.
        if not is_unfinished(transform, database.backend):
            if reason := stored_expression_error(database, catalog, schema, transform):
                reasons.append(reason)
        reasons.extend(
            str(issue.message)
            for issue in validate_transform(transform, database.backend)
            if issue.blocking
        )

        if reasons:
            logger.warning(
                "Dropping the partition value transform on %s.%s (dataset %s) "
                "during import: %s",
                config.get("table_name"),
                column.get("column_name"),
                config.get("uuid"),
                "; ".join(reasons),
            )
            column["partition_value_transform"] = None
            column["partition_transform_is_monotonic"] = False


def _raise_for_file_upload_access(database: Database, schema: str | None) -> None:
    """Apply the file-upload route's controls before an import loads inline data.

    When a dataset import carries an inline ``data`` URI, ``load_data`` writes
    its contents into the target database as a physical table
    (``df.to_sql(..., if_exists="replace")``). That is the same write the
    file-upload route performs, so the same controls are applied here for
    consistency between the two paths:

    * the ``can_upload`` permission on the ``Database`` view, and
    * the connection's ``allow_file_upload`` flag together with its
      ``schemas_allowed_for_file_upload`` list, via the shared
      ``schema_allows_file_upload`` helper.

    The existing checks are reused unchanged; no new configuration is added.
    """
    # Deferred import: ``views.database.validators`` pulls in the views package,
    # which the importer package is loaded ahead of during app init.
    from superset.views.database.validators import (  # noqa: PLC0415
        schema_allows_file_upload,
    )

    if not security_manager.can_access("can_upload", "Database"):
        raise DatasetAccessDeniedError()
    if not schema_allows_file_upload(database, schema):
        raise DatasetAccessDeniedError()


def _raise_for_unparseable_date_formats(
    config: dict[str, Any], existing: SqlaTable | None
) -> None:
    """
    Reject a column ``python_date_format`` the target database can't parse.

    ``ImportV1ColumnSchema`` has no database, so it accepts any well-formed
    format; a non-ISO one (``%d/%m/%Y``) is only valid on a string column of
    an engine that converts it (`BaseEngineSpec.get_string_to_timestamp_template`).
    On an overwrite a column keeps the stored type or format the bundle omits,
    so those are checked together. Raised rather than dropped, like the
    schema's own rejection of a malformed format.
    """
    columns = config.get("columns") or []
    if not columns:
        return
    database = (
        db.session.query(Database).filter_by(id=config.get("database_id")).first()
    )
    if database is None:
        return
    if name := find_invalid_date_format_column(
        existing, columns, database, match_by_id=False
    ):
        raise IncorrectFormatError(
            f"Column {name!r}: python_date_format is not valid for its type on "
            f"{database.db_engine_spec.engine_name or database.backend}; use an "
            "ISO 8601 format such as %Y-%m-%d or an epoch format"
        )


def import_dataset(
    config: dict[str, Any],
    overwrite: bool = False,
    force_data: bool = False,
    ignore_permissions: bool = False,
) -> SqlaTable:
    """
    Import a dataset from a config dict and link it to its RLS rules.

    ``rls_filters`` names existing row level security rules. The dataset is
    added to each rule it is not already linked to; the rules themselves are
    never created or changed, and their other datasets stay linked. Names are
    resolved on the target instance, so its definition of each rule is the one
    that applies. Every importer that goes through here links the dataset,
    including the chart, database and dashboard importers that return an
    existing dataset unchanged. See ``_import_dataset`` for how an existing
    dataset is matched. For a user who may not change RLS rules, links of a
    matched dataset that user cannot access count as missing, so the import is
    refused unless no rules are named.

    :raises ImportRefusedError: if a named rule does not exist, is a Regular
        rule without subjects, or would be ORed with a rule in the same group
        that the dataset already has and the bundle does not name
    :raises ForbiddenError: if a link has to be added, or a named rule does not
        exist, and the user may not change row level security rules
    :raises RLSDatasourceForbiddenError: if a link has to be added and the user
        cannot access the dataset or the tables the rule already applies to
    """
    names = set(config.get("rls_filters") or [])
    if not names:
        return _import_dataset(config, overwrite, force_data, ignore_permissions)

    found = _find_rls_filters(names)
    rls_filters = found.rls_filters
    existing = _find_existing_dataset(config, ignore_permissions)
    can_write_rls = ignore_permissions or _can_write_rls()
    if (
        existing is not None
        and not can_write_rls
        and not security_manager.can_access_datasource(existing)
    ):
        # A match is found by UUID, or by a guessable table name, without access
        # to it. Its links must not decide whether a user who may not see RLS
        # rules gets a refusal, or that user could probe which rules exist.
        existing = None
    if found.missing:
        if not can_write_rls:
            # The same response as for a rule that exists and has to be linked,
            # so a user who may not see RLS rules cannot probe their names.
            unlinked = {
                rls_filter.name for rls_filter, _ in _unlinked(rls_filters, existing)
            }
            raise _rls_write_required(config["table_name"], found.missing | unlinked)
        raise _missing_rls_filters(config["table_name"], found.missing, found.similar)

    # Checked before ``_import_dataset`` as well as after it: a dataset that
    # carries ``data`` can load its table into the target database outside the
    # metadata transaction, where a later refusal cannot undo it. Import
    # commands defer such loads until the whole bundle is imported (see
    # ``deferred_data_loads``); a direct call loads right away.
    _rls_filters_to_link(
        rls_filters, names, config["table_name"], existing, ignore_permissions
    )
    dataset = _import_dataset(config, overwrite, force_data, ignore_permissions)
    for rls_filter in _rls_filters_to_link(
        rls_filters, names, dataset.table_name, dataset, ignore_permissions
    ):
        rls_filter.tables.append(dataset)
    return dataset


class _FoundRLSFilters(NamedTuple):
    """The result of looking up RLS rules by name."""

    #: The rules named exactly.
    rls_filters: list[RowLevelSecurityFilter]
    #: The names no rule has.
    missing: set[str]
    #: The stored names of rules a case-insensitive collation (MySQL) matched
    #: although their case differs.
    similar: set[str]


def _find_rls_filters(names: set[str]) -> _FoundRLSFilters:
    """Look up the RLS rules with the given names."""
    found = (
        db.session.query(RowLevelSecurityFilter)
        .filter(RowLevelSecurityFilter.name.in_(names))
        .all()
    )
    rls_filters = [rls_filter for rls_filter in found if rls_filter.name in names]
    return _FoundRLSFilters(
        rls_filters=rls_filters,
        missing=names - {rls_filter.name for rls_filter in rls_filters},
        similar={rls_filter.name for rls_filter in found} - names,
    )


def _can_write_rls() -> bool:
    return security_manager.can_access("can_write", "Row Level Security")


def _rls_write_required(
    table_name: str, names: set[str]
) -> DatasetRLSWriteRequiredError:
    """
    The refusal for a user without RLS write permission.

    It names only what the bundle asked for, in the bundle's spelling, and
    reads the same whether a rule is missing or has to be linked.
    """
    return DatasetRLSWriteRequiredError(
        __(
            "Linking dataset %(table_name)s to row level security rules "
            "%(rule_names)s requires can_write on Row Level Security. Ask a "
            "user who can manage row level security rules to run this import.",
            table_name=repr(table_name),
            rule_names=", ".join(sorted(names)),
        )
    )


def _missing_rls_filters(
    table_name: str, missing: set[str], similar: set[str]
) -> ImportRefusedError:
    """The refusal for named rules that do not exist, for an RLS writer."""
    message = (
        f"Dataset {table_name!r} is linked to row level security rules that "
        f"do not exist on this instance: {', '.join(sorted(missing))}. "
    )
    if similar:
        message += (
            "Rules whose names differ only in case exist: "
            f"{', '.join(sorted(similar))}. Rename the rules or the names in the "
            "bundle so they match. "
        )
    return ImportRefusedError(
        message + "Create rules with these names before importing, or remove "
        "them from `rls_filters` in the dataset file. A rule needs a dataset "
        "when it is created, and its clause applies to that dataset right "
        "away. If none of the bundle's datasets exist here yet, create the "
        "rule with a placeholder virtual dataset on any database (for "
        "example `SELECT 1`), import the bundle, then remove the placeholder "
        "from the rule."
    )


def _find_existing_dataset(
    config: dict[str, Any], ignore_permissions: bool
) -> SqlaTable | None:
    """The dataset ``_import_dataset`` will match the config to, if any."""
    if existing := find_existing_for_import(SqlaTable, config["uuid"]):
        return existing
    # The same condition as the identity lookup in ``_import_dataset``.
    if ignore_permissions or security_manager.can_access("can_write", "Dataset"):
        return find_existing_dataset_by_identity(config)
    return None


def _unlinked(
    rls_filters: list[RowLevelSecurityFilter], dataset: SqlaTable | None
) -> list[tuple[RowLevelSecurityFilter, list[SqlaTable]]]:
    """
    The rules the dataset is not linked to yet, each with its datasets.

    ``dataset`` is ``None`` for a dataset the import will create. Membership is
    read with ``RLSDAO.get_tables``, which includes archived datasets:
    ``RowLevelSecurityFilter.tables`` hides them, so a soft-deleted dataset the
    import restores would otherwise be linked a second time.
    """
    pending = []
    for rls_filter in rls_filters:
        linked = RLSDAO.get_tables(rls_filter)
        if dataset is None or dataset not in linked:
            pending.append((rls_filter, linked))
    return pending


def _rls_filters_to_link(
    rls_filters: list[RowLevelSecurityFilter],
    names: set[str],
    table_name: str,
    dataset: SqlaTable | None,
    ignore_permissions: bool,
) -> list[RowLevelSecurityFilter]:
    """
    The rules the dataset still has to be added to, once that is allowed.

    ``dataset`` is ``None`` for a dataset the import will create, or one the
    user may not see links of (see ``import_dataset``).

    The permission check comes first, for all the rules. The access check is
    then made for each rule, before that rule's own refusals, so a user who
    may not change RLS rules, or cannot access the dataset or that rule's
    tables, learns nothing about that rule's subjects or group. With several
    rules, a refusal for one rule can still come before the access check of
    another, depending on the order the rules are read in; each rule's
    refusal is only reached once its own tables pass.

    :raises ForbiddenError: if the user may not change RLS rules
    :raises ImportRefusedError: if a rule cannot protect the dataset as named
    :raises RLSDatasourceForbiddenError: if the user cannot access the dataset
        or the rule's tables
    """
    pending = _unlinked(rls_filters, dataset)
    if pending and not ignore_permissions and not _can_write_rls():
        raise _rls_write_required(
            table_name, {rls_filter.name for rls_filter, _ in pending}
        )

    for rls_filter, linked in pending:
        if not ignore_permissions:
            # The same check as adding a table to the rule through the RLS API,
            # made before the refusals below so a user who cannot access the
            # dataset or the rule's tables learns nothing about the rule or the
            # dataset's other rules. An existing dataset matched without
            # ``overwrite`` is returned without any access check of its own.
            raise_for_datasource_access([*([dataset] if dataset else []), *linked])
        if (
            getattr(rls_filter.filter_type, "value", rls_filter.filter_type)
            == RowLevelSecurityFilterType.REGULAR.value
            and not rls_filter.subjects
        ):
            raise ImportRefusedError(
                f"Row level security rule {rls_filter.name!r} is a Regular rule "
                "without subjects, so it applies to nobody. Add the roles it "
                "should apply to before importing."
            )
        if dataset is not None and rls_filter.group_key:
            # Rules sharing a group key are ORed, so adding this one next to a
            # rule the bundle does not name would widen what that rule allows.
            if grouped := sorted(
                other.name
                for other in dataset.row_level_security_filters
                if other.group_key == rls_filter.group_key and other.name not in names
            ):
                raise ImportRefusedError(
                    f"Dataset {table_name!r} is already linked to row level "
                    f"security rules in group {rls_filter.group_key!r}: "
                    f"{', '.join(grouped)}. Rules in one group are ORed, so "
                    f"adding {rls_filter.name!r} would widen them. Name them in "
                    "the bundle as well, or link the rule by hand."
                )
    return [rls_filter for rls_filter, _ in pending]


def _import_dataset(  # noqa: C901
    config: dict[str, Any],
    overwrite: bool = False,
    force_data: bool = False,
    ignore_permissions: bool = False,
) -> SqlaTable:
    """Import a dataset from a config dict, handling existing matches.

    Permission model for an existing UUID match:

    +--------------+---------------+---------------------+-----------------+
    | Existing row | overwrite arg | Caller has perms?   | Outcome         |
    +==============+===============+=====================+=================+
    | alive        | False         | (n/a)               | return existing |
    +--------------+---------------+---------------------+-----------------+
    | alive        | True          | can_write + editor  | UPDATE in place |
    +--------------+---------------+---------------------+-----------------+
    | alive        | True          | can_write,          | raise           |
    |              |               | not editor/admin    |                 |
    +--------------+---------------+---------------------+-----------------+
    | soft-deleted | False or True | can_write + editor  | restore + UPDATE|
    +--------------+---------------+---------------------+-----------------+
    | soft-deleted | False or True | can_write,          | raise           |
    |              |               | not editor/admin    |                 |
    +--------------+---------------+---------------------+-----------------+
    | soft-deleted | False or True | not can_write       | raise (Case B)  |
    +--------------+---------------+---------------------+-----------------+

    Re-importing a soft-deleted UUID is implicitly a restore-with-update:
    the user is bringing the dataset back by uploading it again. We apply
    the same editorship check as the explicit overwrite path so non-editors
    cannot resurrect via re-import, and we raise rather than silently
    returning a soft-deleted row to callers without write permission
    (which would let them reattach charts/dashboards to a deleted dataset).
    """
    can_write = ignore_permissions or security_manager.can_access(
        "can_write",
        "Dataset",
    )
    # `user` is None for background / example-loader paths (no Flask request
    # user). Combined with ``can_write=True`` (typically from
    # ``ignore_permissions=True``), the editorship checks in the restore /
    # overwrite branches below are intentionally skipped because the caller has
    # already established trust at the command level.
    user = get_user()
    # Tracks whether we entered the soft-deleted mutation path so the
    # downstream `sync` decision (below) can reflect that an
    # implicit-restore re-import is a clean replacement, not a merge.
    is_soft_deleted_match = False

    normalize_catalog(config)
    existing = find_existing_for_import(SqlaTable, config["uuid"])
    if not existing and can_write:
        # A fresh UUID over the (database, catalog, schema, table) identity of
        # an existing dataset is still matched-and-updated by
        # ``import_from_dict``, so resolving only the UUID would leave that
        # update ungated. Resolve the identity the same way the import will.
        # (Soft-deleted twins are handled in the create branch further down.)
        existing = find_existing_dataset_by_identity(config)
    # A row matched under another spelling of the default catalog: the import
    # moves it onto the folded spelling for ``import_from_dict`` to bind it,
    # as an update of the dataset does.
    respell_catalog = (
        existing is not None
        and bool(config.get("catalog"))
        and str(existing.uuid) != str(config["uuid"])
        and existing.catalog != config["catalog"]
    )
    if existing:
        if existing.deleted_at is not None:
            # RESTORE path — re-importing a soft-deleted UUID is an implicit
            # restore-with-update, a distinct operation from overwriting an
            # alive row, so it is handled in its own branch.
            if not can_write:
                # Case B: don't silently return a soft-deleted row to a caller
                # without write permission — that would let the importer
                # reattach charts/dashboards to a deleted dataset and produce
                # broken charts.
                raise ForbiddenError(
                    f"Dataset {existing.table_name!r} (uuid {config['uuid']}) "
                    "was deleted and re-import requires can_write permission "
                    "to restore it"
                )
            # ``user`` is None on background / example-loader paths; combined
            # with ``can_write`` (typically from ``ignore_permissions=True``)
            # the editorship check is intentionally skipped because the caller
            # already established trust.
            if user and (
                not security_manager.is_editor(existing)
                and not security_manager.is_admin()
            ):
                raise ForbiddenError(
                    f"Dataset {existing.table_name!r} (uuid {config['uuid']}) "
                    "already exists and user doesn't have permissions to "
                    "restore it"
                )
            # Before clearing ``deleted_at``, refuse if another active dataset
            # already references the same physical table. Otherwise the
            # restore would produce two live ``SqlaTable`` rows for one
            # physical table, breaking the logical-uniqueness contract. The
            # shared DAO helper relies on the SoftDeleteMixin listener to
            # consider only active rows, excludes ``existing`` itself via
            # ``id !=``, and normalizes the catalog the same way create/update
            # uniqueness does.
            # Probe the POST-update identity: the uploaded config may rename
            # table_name/schema/catalog, and the collision that matters is
            # against the identity the restored row will end up with — not
            # the stale stored one. Absent keys fall back to the stored
            # values; explicit nulls are respected.
            incoming_identity = Table(
                config.get("table_name") or existing.table_name,
                config.get("schema", existing.schema),
                config.get("catalog", existing.catalog),
            )
            changing_database = config["database_id"] != existing.database_id
            if changing_database:
                target_database = (
                    db.session.query(Database).filter_by(id=config["database_id"]).one()
                )
                has_duplicate = not DatasetDAO.validate_update_uniqueness(
                    target_database, incoming_identity, dataset_id=existing.id
                )
            else:
                has_duplicate = DatasetDAO.has_active_logical_duplicate(
                    existing, incoming_identity
                )
            if has_duplicate:
                duplicate_kind = "dataset" if changing_database else "active dataset"
                raise ImportDatasetConflictError(
                    f"Dataset {existing.table_name!r} (uuid {config['uuid']}) "
                    "cannot be restored via re-import because another "
                    f"{duplicate_kind} already references the same physical table "
                    f"({incoming_identity.table!r}). Rename one of them and "
                    "retry."
                )
            # Restore in place (clear ``deleted_at``) rather than
            # hard-delete-and-replace: a hard delete would cascade through the
            # chart back-reference and the delete-orphan child relationships
            # (table_columns, sql_metrics), which the import would then need to
            # reconstruct.
            #
            # How the restore lands as an UPDATE: clearing
            # ``existing.deleted_at`` marks the in-session row dirty and the
            # explicit flush emits the ``deleted_at = NULL`` UPDATE before
            # ``SqlaTable.import_from_dict`` (below) does its own query-by-uuid
            # lookup. Without the flush we would be relying on autoflush ahead
            # of that internal query — correct under default session config but
            # a hidden contract; the explicit flush makes it robust. The lookup
            # then finds the now-live row (the listener filters ``deleted_at IS
            # NULL``) and ``import_from_dict`` applies the config as field
            # updates on the existing object, preserving the PK. Note:
            # ``config["id"]`` is set defensively, but
            # ``ImportExportMixin.import_from_dict`` strips it because
            # ``SqlaTable.export_fields`` does not contain "id"; what actually
            # binds to the existing row is the uuid uniqueness constraint used
            # inside ``import_from_dict``.
            #
            # Snapshot ``deleted_at`` first so we can roll back the clear if the
            # downstream ``import_from_dict`` hits the legacy
            # ``MultipleResultsFound`` fallback. Without the rollback, an
            # ambiguous import would leave the dataset half-restored
            # (``deleted_at = None`` but upload contents unapplied).
            original_deleted_at = existing.deleted_at
            existing.restore()
            db.session.flush()
            is_soft_deleted_match = True
            config["id"] = existing.id
        else:
            # OVERWRITE path — existing alive row. Without ``overwrite`` or
            # write permission, return it unchanged (the pre-soft-delete
            # overwrite-without-permission behaviour).
            if not overwrite or not can_write:
                return existing
            if user and (
                not security_manager.is_editor(existing)
                and not security_manager.is_admin()
            ):
                raise ForbiddenError(
                    f"Dataset {existing.table_name!r} (uuid {config['uuid']}) "
                    "already exists and user doesn't have permissions to "
                    "overwrite it"
                )
            # Mirror the REST update path's uniqueness contract: the uploaded
            # config may rename this dataset onto the physical identity of a
            # soft-deleted twin. ``import_from_dict``'s lookup cannot see the
            # hidden row (visibility filter), so without this check the
            # update would land cleanly and the live row would silently squat
            # the trash row's identity — permanently 422-blocking its
            # restore. ``validate_update_uniqueness`` bypasses the filter by
            # design, so hidden twins block here exactly as they block
            # ``UpdateDatasetCommand``.
            overwrite_identity = Table(
                config.get("table_name") or existing.table_name,
                config.get("schema", existing.schema),
                config.get("catalog", existing.catalog),
            )
            target_database = (
                db.session.query(Database).filter_by(id=config["database_id"]).one()
            )
            if not DatasetDAO.validate_update_uniqueness(
                target_database, overwrite_identity, dataset_id=existing.id
            ):
                raise ImportDatasetConflictError(
                    f"Dataset {existing.table_name!r} (uuid {config['uuid']}) "
                    "cannot be overwritten: another dataset (possibly "
                    "soft-deleted) already references the target table "
                    f"({overwrite_identity.table!r}). Restore or rename the "
                    "other dataset, or change this upload's table name."
                )
            config["id"] = existing.id

    elif not can_write:
        raise ForbiddenError(
            "Dataset doesn't exist and user doesn't have permission to create datasets"
        )
    else:
        # Creating a brand-new dataset (no UUID match). A soft-deleted dataset
        # may still claim this physical table; ``import_from_dict`` cannot see it
        # (the visibility filter hides soft-deleted rows), so without this guard
        # the import would create an active twin of a hidden dataset. The REST
        # create path blocks the same collision via ``validate_uniqueness`` —
        # mirror it here and direct the user to restore the existing dataset
        # instead of leaving two rows for one physical table.
        database = (
            db.session.query(Database).filter_by(id=config["database_id"]).first()
        )
        if database is not None and (
            soft_twin := DatasetDAO.find_soft_deleted_logical_duplicate(
                database,
                Table(
                    config["table_name"], config.get("schema"), config.get("catalog")
                ),
            )
        ):
            raise ImportDatasetConflictError(
                f"Dataset {config['table_name']!r} cannot be imported because "
                f"a soft-deleted dataset (uuid {soft_twin.uuid}) already "
                "references the same physical table; restore that dataset "
                "instead of importing a duplicate"
            )

    # Trusted imports (e.g. example loading) carry curated configs; only
    # untrusted user imports validate the catalog, like the access checks below.
    if not ignore_permissions:
        validate_catalog(config)
        # Authorize the table binding the import will apply BEFORE the row is
        # mutated, against the requested config values (see
        # ``_raise_for_import_binding_access``).
        try:
            _raise_for_import_binding_access(config, existing)
        except SupersetSecurityException as ex:
            raise DatasetAccessDeniedError() from ex
        # SQL that can't be parsed or rendered can't be access-checked, so fail
        # closed, but as an invalid payload (422) rather than an access denial.
        except SupersetParseError as ex:
            raise IncorrectFormatError(f"Invalid SQL: {ex.error.message}") from ex
        except TemplateError as ex:
            raise IncorrectFormatError(f"Invalid SQL: {ex}") from ex

    # Only once the import is going to write the dataset: a chart import that
    # reuses an existing one returned above, and doesn't apply these columns.
    _raise_for_unparseable_date_formats(config, existing)

    # TODO (betodealmeida): move this logic to import_from_dict
    config = config.copy()
    for key in JSON_KEYS:
        if config.get(key) is not None:
            try:
                config[key] = json.dumps(config[key])
            except TypeError:
                logger.info("Unable to encode `%s` field: %s", key, config[key])
    for key in ("metrics", "columns"):
        for attributes in config.get(key, []):
            if attributes.get("extra") is not None:
                try:
                    attributes["extra"] = json.dumps(attributes["extra"])
                except TypeError:
                    logger.info(
                        "Unable to encode `extra` field: %s", attributes["extra"]
                    )
                    attributes["extra"] = None

    _default_omitted_partition_fields(config)
    drop_unusable_partition_transforms(config)
    # And the mapping's one-transform invariant, against the columns this bundle
    # writes. `DatasetDAO.clear_unmapped_partition_transforms` runs on both
    # sides of the import below, but it is gated on the feature flag -- it
    # discards stored configuration -- so a bundle imported during a flag-off
    # window could park a transform on a column the mapping does not mirror and
    # have it stored. Nothing reads it while the flag is off, and then the flag
    # goes on and the mapping resolves onto it. Dropped rather than refused, the
    # same bargain the sanitizer above strikes and for the same reason: a bundle
    # is imported whole.
    #
    # The mapping's own references are always in `config` by now, but
    # `main_dttm_col` falls back to the stored dataset, because an overwrite
    # keeps whatever the bundle omits.
    if cleared := drop_unmapped_value_transforms(
        config.get("columns"),
        partition_column=config["partition_column"],
        partition_mapped_column=config["partition_mapped_column"],
        main_dttm_col=config.get(
            "main_dttm_col", getattr(existing, "main_dttm_col", None)
        ),
        # So an overwrite that echoes the stored transform keeps it; only a
        # value the bundle introduces on an unmapped column is dropped.
        stored_by_name={
            column.column_name: (
                column.partition_value_transform,
                bool(column.partition_transform_is_monotonic),
            )
            for column in getattr(existing, "columns", None) or []
        },
    ):
        logger.warning(
            "Dropping the partition value transform on %s.%s (dataset %s) "
            "during import: the mapping does not mirror those columns",
            config.get("table_name"),
            ", ".join(cleared),
            config.get("uuid"),
        )

    # should we delete columns and metrics not present in the current import?
    # Restore-via-import of a soft-deleted dataset is implicitly a clean
    # replacement (Option C): the user is bringing the dataset back by
    # uploading it again, so children present in the live DB but absent
    # from the upload should be removed, not silently merged. This matches
    # what an explicit overwrite would do.
    sync = ["columns", "metrics"] if (overwrite or is_soft_deleted_match) else []

    # should we also load data into the dataset?
    data_uri = config.get("data")

    # Disarm transforms parked on the *old* mapping before the new references
    # land, the way `DatasetDAO.update` does. Omitted column fields keep their
    # stored values, so a bundle that clears the mapped-column override -- or
    # re-points `main_dttm_col` -- makes a column that was previously unmapped
    # the effective one. Run only afterwards, the cleanup below would resolve
    # the new mapping, find that column effective and skip it, and a transform
    # nobody in this bundle authored would go live.
    if existing is not None:
        DatasetDAO.clear_unmapped_partition_transforms(existing)

    if respell_catalog and existing is not None:
        existing.catalog = config["catalog"]
        db.session.flush()

    # import recursively to include columns and metrics
    try:
        dataset = SqlaTable.import_from_dict(
            config, recursive=True, sync=sync, allow_reparenting=True
        )
    except ChildMultipleResultsFound as ex:
        # An ambiguous *child* (metric/column) lookup. Unlike the dataset-level
        # case handled below, this is raised after the dataset's own fields were
        # updated and after earlier siblings were already imported, so there is
        # no unmodified row to fall back to — silently returning one would
        # report success over a half-applied import (parent scalars written,
        # children not synced, the ``sync`` deletion never run). Raise instead
        # so the command's transaction wrapper rolls the whole thing back.
        raise ImportFailedError(
            f"Dataset {config['table_name']!r} (uuid {config['uuid']}) "
            "could not be imported because one of its metrics or columns "
            "matches two different existing ones — one by name and another by "
            "UUID. The import was aborted so it is not applied partially. "
            "Rename or delete the conflicting metric/column in the target "
            "instance, or remove the UUID from the uploaded file, and retry."
        ) from ex
    except MultipleResultsFound as ex:
        # Legacy imports can match both a NULL-schema row and a row with an
        # explicit schema. A database move can also match an unrelated target
        # row because import_from_dict omits null identity keys from its lookup.
        #
        # In the soft-deleted-restore case we cannot silently return
        # the unmodified row: ``existing.deleted_at`` was already
        # cleared above and the operator expects a restore-with-update.
        # Returning the row without applying the upload would produce a
        # half-restored state. Roll back the ``deleted_at`` clear and
        # raise so the operator can resolve the legacy-NULL-schema
        # ambiguity before re-uploading.
        if is_soft_deleted_match:
            # Set only inside the ``if existing:`` block above; the assert
            # pins that invariant for mypy.
            assert existing is not None
            existing.deleted_at = original_deleted_at
            db.session.flush()
        if existing is not None and existing.database_id != config["database_id"]:
            raise ImportFailedError(
                f"Dataset {existing.table_name!r} (uuid {config['uuid']}) "
                "cannot be moved because the target lookup is ambiguous. "
                "Specify an explicit schema and catalog in the uploaded dataset "
                "or resolve conflicting target datasets before retrying."
            ) from ex
        if is_soft_deleted_match:
            assert existing is not None
            raise ImportFailedError(
                f"Dataset {existing.table_name!r} (uuid {config['uuid']}) "
                "matches more than one existing row, so the restore-and-"
                "update cannot pick a target. Resolve the duplicate rows "
                "manually before retrying."
            ) from ex
        # On the non-soft-deleted overwrite path the legacy contract
        # holds: return the existing row unmodified. Prefer the row already
        # resolved above — on an identity match the incoming uuid belongs to
        # no row at all, so looking it up again would raise NoResultFound and
        # mask the original MultipleResultsFound. Falling back to the uuid
        # lookup bypasses the visibility filter so a soft-deleted duplicate
        # can still be located, for the same reason.
        dataset = existing
        if dataset is None:
            dataset = (
                db.session.query(SqlaTable)
                .execution_options(**{SKIP_VISIBILITY_FILTER_CLASSES: {SqlaTable}})
                .filter_by(uuid=config["uuid"])
                .one()
            )

    if dataset.id is None:
        db.session.flush()

    # A bundle can name a mapped column and still carry transforms on other
    # columns; the editor's client-side guard never runs here. Left in place, a
    # transform on an unmirrored column is invisible and still stored, ready to
    # go live the moment the mapped column resolves back to it.
    DatasetDAO.clear_unmapped_partition_transforms(dataset)

    # And repair a reference the import itself broke: a `sync` deletion can
    # remove the column `partition_column` names, which otherwise leaves the
    # dataset failing `UpdateDatasetCommand`'s validation on every later edit --
    # including a description-only PUT, which carries no columns payload and so
    # cannot reach the forgiveness branch that tolerates a stored-only dangle.
    #
    # Flushed and expired first: the `sync` deletion is still pending here, and
    # reading the relationship without flushing loads the removed rows back and
    # un-deletes them.
    db.session.flush()
    db.session.expire(dataset, ["columns"])
    DatasetDAO.clear_dangling_partition_mapping(
        dataset, {column.column_name for column in dataset.columns}
    )

    # The same repair for the other reference a bundle can leave unsaveable. A
    # dangling reference is not the only mapping `UpdateDatasetCommand` refuses:
    # an *explicit* self-mapping -- `partition_mapped_column` equal to
    # `partition_column` -- is blocking there too. A bundle setting both to
    # `event_time` imported happily and then failed every later edit, including
    # a description-only PUT, until someone repaired the mapping by hand.
    #
    # Cleared rather than refused, which is the bargain the rest of this
    # function strikes: a bundle is imported as a whole, and failing someone's
    # dataset over one unusable reference is the worse trade. Dropping only the
    # override leaves the mapping following `main_dttm_col`, which is the state
    # a bundle that simply omitted the field would have produced.
    if (
        dataset.partition_mapped_column
        and dataset.partition_mapped_column == dataset.partition_column
    ):
        logger.warning(
            "Clearing the partition mapped column on %s (dataset %s) during "
            "import: it names the partition column itself, which no later save "
            "would accept",
            config.get("table_name"),
            config.get("uuid"),
        )
        dataset.partition_mapped_column = None

    if not ignore_permissions:
        # Object-level access to the dataset itself (editor/owner, #20382). A
        # change to the table binding this dataset points at was authorized
        # before the row was mutated, in ``_raise_for_import_binding_access``
        # above.
        try:
            security_manager.raise_for_access(datasource=dataset)
        except SupersetSecurityException as ex:
            raise DatasetAccessDeniedError() from ex

    # `has_table` opens a live connection to the target database to run a
    # schema-introspection query. Its result is only ever consulted below to
    # decide whether to call `load_data`, which itself is a no-op unless
    # `data_uri` is set - so for imports that don't carry inline data (the
    # common case when bulk-importing dataset *metadata*, e.g. hundreds of
    # datasets at once), this was an unconditional, unnecessary round trip
    # to every target database on every single dataset, and a major
    # contributor to bulk imports timing out.
    if data_uri:
        if not ignore_permissions:
            # Loading inline data writes a physical table into the target
            # database via ``df.to_sql(..., if_exists="replace")`` -- the same
            # operation the file-upload route performs. Apply that route's
            # controls here before the write, for consistency between the two
            # paths. Trusted imports (e.g. example loading) carry curated
            # configs and skip these, like the access checks above.
            _raise_for_file_upload_access(dataset.database, dataset.schema)
        try:
            table_exists = dataset.database.has_table(
                Table(dataset.table_name, dataset.schema, dataset.catalog),
            )
        except Exception:  # pylint: disable=broad-except
            # MySQL doesn't play nice with GSheets table names
            logger.warning(
                "Couldn't check if table %s exists, assuming it does",
                dataset.table_name,
            )
            table_exists = True

        if not table_exists or force_data:
            if _loads_inside_transaction(dataset.database):
                load_data(data_uri, dataset, dataset.database)
            else:
                # Written outside the metadata transaction: wait until the whole
                # bundle is imported, so a later refusal leaves no table behind.
                defer_data_load(
                    partial(load_data, data_uri, dataset, dataset.database),
                    None if table_exists else partial(_drop_table, dataset),
                )

    if user:
        from superset.subjects.utils import get_user_subject

        subj = get_user_subject(user.id)
        if subj and subj not in dataset.editors:
            dataset.editors.append(subj)

    return dataset


def _convert_temporal_columns(df: pd.DataFrame, dtype: dict[str, Any]) -> None:
    """Convert Date/DateTime columns in-place, coercing only out-of-bounds values."""
    for column_name, sqla_type in dtype.items():
        if isinstance(sqla_type, (Date, DateTime)):
            try:
                df[column_name] = pd.to_datetime(df[column_name])
            except OutOfBoundsDatetime:
                # Row-level fallback: coerce only OOB values; re-raise for malformed
                # strings. Whole-column errors="coerce" would silently swallow
                # malformed values that happen to share a column with an OOB date.
                original = df[column_name].copy()
                result = []
                for val in original:
                    if pd.isna(val):
                        result.append(pd.NaT)
                        continue
                    try:
                        result.append(pd.to_datetime(val))
                    except OutOfBoundsDatetime:
                        result.append(pd.NaT)
                    # Other exceptions (e.g. malformed strings) propagate
                converted = pd.Series(result, index=original.index)
                n_coerced = int(converted.isna().sum() - original.isna().sum())
                if n_coerced > 0:
                    logger.warning(
                        "Coerced %d out-of-bounds datetime value(s) "
                        "in column '%s' to NaT",
                        n_coerced,
                        column_name,
                    )
                df[column_name] = converted


def _read_bounded(stream: Any, max_bytes: int) -> io.BytesIO:
    """
    Read ``stream`` into memory, failing once more than ``max_bytes`` bytes
    have been produced.

    Bounds both the raw download and gzip decompression amplification for
    dataset data URIs: the ``.gz`` path had no analogue of
    ``check_is_safe_zip`` and allowed unbounded expansion from a small
    payload.
    """
    buffer = io.BytesIO()
    while chunk := stream.read(1024 * 1024):
        # Both http.client responses and gzip.open() yield bytes; a handful
        # of tests substitute a text stream, so normalize either shape.
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        buffer.write(chunk)
        if buffer.tell() > max_bytes:
            raise ImportFailedError("Data URI payload exceeds the maximum allowed size")
    buffer.seek(0)
    return buffer


def _loads_inside_transaction(database: Database) -> bool:
    """Whether ``load_data`` writes to ``database`` in the import transaction."""
    return database.sqlalchemy_uri == app.config.get("SQLALCHEMY_DATABASE_URI")


def _drop_table(dataset: SqlaTable) -> None:
    """Drop the table a deferred ``load_data`` created for ``dataset``."""
    logger.warning("Dropping table %s loaded by a failed import", dataset.table_name)
    with dataset.database.get_sqla_engine(
        catalog=dataset.catalog,
        schema=dataset.schema,
    ) as engine:
        SqlAlchemyTable(dataset.table_name, MetaData(), schema=dataset.schema).drop(
            engine, checkfirst=True
        )


def load_data(data_uri: str, dataset: SqlaTable, database: Database) -> None:
    """
    Load data from a data URI into a dataset.

    :raises DatasetUnAllowedDataURI: If a dataset is trying
    to load data from a URI that is not allowed.
    """
    from superset.examples.helpers import normalize_example_data_url

    # Convert example URLs to align with configuration
    data_uri = normalize_example_data_url(data_uri)

    validate_data_uri(data_uri)
    logger.info("Downloading data from %s", data_uri)
    handlers: list[request.BaseHandler | type[request.BaseHandler]] = [
        _ValidatingRedirectHandler
    ]
    if not app.config["DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS"]:
        # Also enforce the policy at the socket layer: re-check the peer of
        # every connection, including each redirect hop. Disable proxies so the
        # connection is made directly to the destination and the peer check
        # validates the destination address rather than a proxy's.
        handlers.append(request.ProxyHandler({}))
        handlers.extend([_PeerValidatingHTTPHandler, _PeerValidatingHTTPSHandler])
    opener = request.build_opener(*handlers)
    data = opener.open(data_uri)  # pylint: disable=consider-using-with  # noqa: S310
    # Cap the bytes materialized from the download, before and after gzip
    # decompression (same per-file knob as ZIP bundle uploads): a gzip
    # stream can carry oversized headers, trailing data, or additional
    # members that would otherwise let the raw (compressed) download exceed
    # the limit even when the decompressed CSV stays within it.
    max_bytes = app.config["ZIPPED_FILE_MAX_SIZE"]
    if data_uri.endswith(".gz"):
        data = gzip.open(_read_bounded(data, max_bytes))
    df = pd.read_csv(_read_bounded(data, max_bytes), encoding="utf-8")
    dtype = get_dtype(df, dataset)

    _convert_temporal_columns(df, dtype)

    # reuse session when loading data if possible, to make import atomic
    if _loads_inside_transaction(database):
        logger.info("Loading data inside the import transaction")
        connection = db.session.connection()
        df.to_sql(
            dataset.table_name,
            con=connection,
            schema=dataset.schema,
            if_exists="replace",
            chunksize=CHUNKSIZE,
            dtype=dtype,
            index=False,
            method="multi",
        )
    else:
        logger.warning("Loading data outside the import transaction")
        with database.get_sqla_engine(
            catalog=dataset.catalog,
            schema=dataset.schema,
        ) as engine:
            df.to_sql(
                dataset.table_name,
                con=engine,
                schema=dataset.schema,
                if_exists="replace",
                chunksize=CHUNKSIZE,
                dtype=dtype,
                index=False,
                method="multi",
            )

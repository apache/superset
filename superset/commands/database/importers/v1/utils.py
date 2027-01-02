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
from typing import Any

from flask import current_app as app
from sqlalchemy.exc import ArgumentError, DBAPIError

from superset import db, is_feature_enabled, security_manager
from superset.commands.database.exceptions import DatabaseInvalidError
from superset.commands.database.utils import (
    add_permissions,
    encrypted_extra_secrets_reused,
    import_connection_identity_changed,
    oauth2_endpoint_rebind_unsafe,
    rename_database_in_permissions,
    ssh_tunnel_rebind_unsafe,
)
from superset.commands.exceptions import (
    ForbiddenError,
    ImportFailedError,
    ImportRefusedError,
)
from superset.commands.importers.v1.utils import find_existing_by_import_identity
from superset.constants import EMBEDDED_CREDENTIALS_KEY, PASSWORD_MASK
from superset.databases.schemas import embedded_credentials_stranded
from superset.databases.ssh_tunnel.models import SSHTunnel
from superset.databases.utils import (
    embedded_credentials_error,
    embedded_credentials_incomplete,
    embedded_credentials_missing_fields,
    embedded_credentials_present,
    make_url_safe,
)
from superset.db_engine_specs.base import BaseEngineSpec
from superset.db_engine_specs.exceptions import SupersetDBAPIError
from superset.exceptions import (
    OAuth2Error,
    OAuth2RedirectError,
    SupersetSecurityException,
)
from superset.models.core import Database
from superset.security.analytics_db_safety import check_sqlalchemy_uri
from superset.utils import json
from superset.utils.oauth2 import defer_oauth2_dance

logger = logging.getLogger(__name__)

CONNECTION_CHANGE_REFUSED = (
    "Import would change the connection of database '{database_name}' without "
    "providing new credentials. Re-enter the database password to confirm the "
    "change."
)
SECURE_EXTRA_REUSE_REFUSED = (
    "Import would change the connection of database '{database_name}' while "
    "keeping its stored Secure Extra. Include the Secure Extra in the file, or "
    "update the connection first."
)
SSH_TUNNEL_CHANGE_REFUSED = (
    "Import would change the SSH tunnel endpoint of database '{database_name}' "
    "without providing new tunnel credentials. Re-enter them to confirm the "
    "change."
)
OAUTH2_ENDPOINT_CHANGE_REFUSED = (
    "Import would change the OAuth2 endpoints of database '{database_name}' "
    "without providing a new client secret. Re-enter it to confirm the change."
)


def _refuse_stored_secret_reuse(existing: Database, config: dict[str, Any]) -> None:
    """
    Refuse an overwrite that changes the connection endpoint without fresh
    credentials.

    Database UUIDs are not secrets -- they appear in every exported bundle --
    so an import must not be able to repoint an existing connection at a new
    host while the stored password (or SSH tunnel key) is silently kept: the
    next connection would hand the real credential to the new endpoint.
    """
    if import_connection_identity_changed(existing, config):
        try:
            uri_password = make_url_safe(config["sqlalchemy_uri"]).password
        except DatabaseInvalidError:
            uri_password = None
        if config.get("password") in (None, PASSWORD_MASK) and uri_password in (
            None,
            PASSWORD_MASK,
        ):
            raise ImportRefusedError(
                CONNECTION_CHANGE_REFUSED.format(database_name=existing.database_name)
            )
        # Same rule as the update command: a file without Secure Extra leaves
        # the stored one attached, so a connection change needs it supplied.
        if (
            not config.get("masked_encrypted_extra")
            and "encrypted_extra" not in config
            and encrypted_extra_secrets_reused(
                existing.db_engine_spec.encrypted_extra_sensitive_field_paths(),
                existing.encrypted_extra,
                None,
                submitted=False,
            )
        ):
            raise ImportRefusedError(
                SECURE_EXTRA_REUSE_REFUSED.format(database_name=existing.database_name)
            )

    if ssh_tunnel_rebind_unsafe(existing.ssh_tunnel, config.get("ssh_tunnel")):
        raise ImportRefusedError(
            SSH_TUNNEL_CHANGE_REFUSED.format(database_name=existing.database_name)
        )

    # Same rule as the update command: an OAuth2 endpoint change needs a newly
    # supplied client secret rather than the stored one.
    if oauth2_endpoint_rebind_unsafe(
        existing.encrypted_extra, config.get("masked_encrypted_extra")
    ):
        raise ImportRefusedError(
            OAUTH2_ENDPOINT_CHANGE_REFUSED.format(database_name=existing.database_name)
        )


def _import_engine_spec(config: dict[str, Any]) -> type[BaseEngineSpec]:
    """
    The engine spec of the connection as the import leaves it.

    The incoming URI decides the engine: an overwrite can change it, and the
    stored engine's rules would miss the new engine's secrets and fields.
    """
    return Database.get_db_engine_spec(make_url_safe(config["sqlalchemy_uri"]))


def _refuse_unusable_embedded_credentials(
    config: dict[str, Any],
    existing: Database | None,
    engine_spec: type[BaseEngineSpec] | None = None,
) -> None:
    """
    Hold an imported embedded guest credential to the rules the dialog and API do.

    The connection is judged as the import would leave it. A file without Secure
    Extra leaves the stored one attached, embedded credential included, so the
    file's ``impersonate_user`` is checked against that credential too.
    """
    authored = "encrypted_extra" in config
    secure_extra = (
        config.get("encrypted_extra")
        if authored
        else existing.encrypted_extra
        if existing
        else None
    )
    try:
        payload = json.loads(secure_extra or "{}")
    except json.JSONDecodeError:
        return
    if not isinstance(payload, dict):
        return
    credentials = payload.get(EMBEDDED_CREDENTIALS_KEY)
    if not embedded_credentials_present(credentials):
        return

    if not (
        is_feature_enabled("EMBEDDED_CREDENTIAL_FALLBACK")
        and is_feature_enabled("EMBEDDED_SUPERSET")
    ):
        if authored:
            _refuse_embedded_credentials_while_disabled(
                config["database_name"], credentials, existing
            )
        return

    engine_spec = engine_spec or _import_engine_spec(config)
    impersonate_user = config.get(
        "impersonate_user", existing.impersonate_user if existing else False
    )
    if embedded_credentials_stranded(engine_spec, payload, impersonate_user):
        raise ImportRefusedError(
            f"Embedded guest credentials of database '{config['database_name']}' "
            'only apply to connections that use OAuth2 with "Impersonate logged '
            'in user" turned on. Turn on impersonation and configure OAuth2 '
            "client information, or clear the embedded credentials."
        )


def _refuse_embedded_credentials_while_disabled(
    database_name: str,
    credentials: Any,
    existing: Database | None,
) -> None:
    """
    Refuse a new or changed credential while the fallback is off, as the API does.

    Nothing validates a credential while the fallback is off, and one stored then
    goes live, unchecked, the moment it is turned on. Re-importing the stored
    credential unchanged, or clearing it, is accepted.
    """
    if existing is not None and existing.encrypted_extra:
        try:
            stored = json.loads(existing.encrypted_extra)
        except json.JSONDecodeError:
            stored = None
        if isinstance(stored, dict) and credentials == stored.get(
            EMBEDDED_CREDENTIALS_KEY
        ):
            return
    raise ImportRefusedError(
        f"Embedded guest credentials of database '{database_name}' can't be added "
        "or changed while the embedded credential fallback is turned off. Leave "
        "the stored credentials unchanged or clear them."
    )


def _refuse_incomplete_embedded_credentials(
    database_name: str,
    encrypted_extra: dict[str, Any],
    engine_spec: type[BaseEngineSpec],
) -> None:
    """
    Refuse a half-filled embedded guest credential, as the dialog and API do.

    Only the secrets that arrive masked are revealed from the stored credential,
    so one the file leaves out entirely (e.g. a key-pair credential without its
    private key) would replace the stored credential with one no embedded
    viewer can log in with.
    """
    if not (
        is_feature_enabled("EMBEDDED_CREDENTIAL_FALLBACK")
        and is_feature_enabled("EMBEDDED_SUPERSET")
    ):
        return

    credentials = encrypted_extra.get(EMBEDDED_CREDENTIALS_KEY)
    if not embedded_credentials_incomplete(
        credentials,
        engine_spec.validate_embedded_credentials,
        accept_json_string=False,
    ):
        return

    sensitive_fields = engine_spec.encrypted_extra_sensitive_fields
    labels = sensitive_fields if isinstance(sensitive_fields, dict) else {}
    missing = [
        field + (f" ({labels[field]})" if field in labels else "")
        for field in embedded_credentials_missing_fields(credentials)
    ]
    raise ImportRefusedError(
        f"Embedded guest credentials of database '{database_name}' are invalid "
        "or incomplete."
        + (f" Missing: {', '.join(missing)}." if missing else "")
        + " Provide all required fields or clear them to leave embedded viewers "
        "unconfigured."
    )


def _refuse_unreadable_embedded_key(
    database_name: str,
    encrypted_extra: dict[str, Any],
    engine_spec: type[BaseEngineSpec],
) -> None:
    """
    Refuse an imported embedded credential the engine can't use, as the API does.

    ``encrypted_extra`` has its masked secrets already revealed, so a key pair is
    decoded with the passphrase it will actually be stored with.
    """
    if not (
        is_feature_enabled("EMBEDDED_CREDENTIAL_FALLBACK")
        and is_feature_enabled("EMBEDDED_SUPERSET")
    ):
        return
    credentials = encrypted_extra.get(EMBEDDED_CREDENTIALS_KEY)
    if message := embedded_credentials_error(engine_spec, credentials, None):
        raise ImportRefusedError(
            f"Embedded guest credentials of database '{database_name}' "
            f"can't be used. {message}"
        )


def _sync_permissions_best_effort(database: Database) -> None:
    """
    Sync catalog/schema permissions for ``database``, tolerating a transient
    or OAuth2 failure rather than letting it fail the import.
    """
    try:
        # The import is a single transaction that is committed once at the end,
        # so nothing here may commit or roll back the whole session:
        # - ``add_permissions`` scopes each permission write to a savepoint;
        # - starting the OAuth2 dance would commit the import, so it is deferred
        #   (the sign-in requirement is tolerated below);
        # - an OAuth2 refresh-token rotation made during discovery stays in the
        #   session and is committed with the import.
        with defer_oauth2_dance():
            add_permissions(database, commit=False)
    except OAuth2Error as ex:
        logger.warning("Skipped permission sync: %s", ex.error.message)
    except (SupersetDBAPIError, OAuth2RedirectError) as ex:
        # ``add_permissions()`` calls ``get_all_catalog_names()`` outside of
        # its own per-catalog error handling, so any DBAPI error mapped from
        # that initial catalog discovery -- not just a connection failure --
        # must be tolerated here too, or it fails the whole import.
        logger.warning(ex.message)
    except (DBAPIError, ArgumentError, ValueError) as ex:
        # Not every connection/credential failure during that initial catalog
        # discovery is mapped by the engine spec into a ``SupersetDBAPIError``
        # -- eg a BigQuery service account key with a malformed/truncated PEM
        # raises a bare ``ValueError`` straight out of the ``cryptography``/
        # ``google-auth`` stack before SQLAlchemy ever gets a DBAPI exception
        # to translate. Treat these the same as a mapped connection error:
        # the credentials just imported are a user problem to fix later, not
        # a reason to fail -- and alert on -- the whole import.
        #
        # A ``DBAPIError`` (eg an ``IntegrityError`` from a duplicate
        # ``ab_view_menu``/``ab_permission`` row) is rolled back to the
        # savepoint of the failing write, so the session -- and the database
        # row flushed before it -- stay usable for the log line below and for
        # the rest of the import.
        logger.warning(
            "Error syncing catalog/schema permissions for database '%s'; "
            "the database was imported but permissions may be incomplete "
            "until a working connection is available: %s",
            database.database_name,
            ex,
        )


def import_database(  # noqa: C901
    config: dict[str, Any],
    overwrite: bool = False,
    ignore_permissions: bool = False,
    partial_secure_extra: bool = False,
) -> Database:
    can_write = ignore_permissions or security_manager.can_access(
        "can_write",
        "Database",
    )
    existing = db.session.query(Database).filter_by(uuid=config["uuid"]).first()
    if not existing and can_write:
        # A fresh UUID over the ``database_name`` (or ``verbose_name``) of an
        # existing connection is still matched-and-updated by
        # ``import_from_dict``, which matches on a disjunction of every unique
        # constraint, not ``uuid`` alone. Resolving only the UUID would let
        # that update run ungated, repointing the live connection in place and
        # skipping the overwrite / credential-reuse rules below. Resolve the
        # same identity the import will, matching the dataset importer.
        existing = find_existing_by_import_identity(Database, config)
    old_database_name = existing.database_name if existing else None
    if existing:
        if not overwrite or not can_write:
            if can_write:
                # Chart/dataset/saved-query/dashboard bundles that reference
                # an already-imported database reach this branch; without
                # this, a schema added to the live connection since the
                # database was first imported would never get a first-time
                # grant through this path either. ``add_permissions()`` does
                # a live, uncached metadata scan, so this can be slow for
                # cross-catalog-enabled engines -- see its own comment.
                _sync_permissions_best_effort(existing)
            return existing
        config["id"] = existing.id
        # Stored secrets must not be rebound to a different endpoint: without
        # fresh credentials, an overwrite that changes where the database (or
        # its SSH tunnel) connects would exfiltrate the stored secret to the
        # new endpoint on the next connection.
        _refuse_stored_secret_reuse(existing, config)
    elif not can_write:
        raise ForbiddenError(
            "Database doesn't exist and user doesn't have permission to create databases"  # noqa: E501
        )
    # Check if this URI is allowed (skip for system imports like examples)
    if app.config["PREVENT_UNSAFE_DB_CONNECTIONS"] and not ignore_permissions:
        try:
            check_sqlalchemy_uri(make_url_safe(config["sqlalchemy_uri"]))
        except SupersetSecurityException as exc:
            raise ImportFailedError(exc.message) from exc
    # https://github.com/apache/superset/pull/16756 renamed ``csv`` to ``file``.
    # Handle both old and new field names, defaulting to True for examples database
    if "allow_csv_upload" in config:
        config["allow_file_upload"] = config.pop("allow_csv_upload")
    elif "allow_file_upload" not in config:
        # Default to True for backward compatibility
        config["allow_file_upload"] = True

    if "schemas_allowed_for_csv_upload" in config.get("extra", {}):
        config["extra"]["schemas_allowed_for_file_upload"] = config["extra"].pop(
            "schemas_allowed_for_csv_upload"
        )

    # TODO (betodealmeida): move this logic to import_from_dict
    config["extra"] = json.dumps(config["extra"])

    # Convert masked_encrypted_extra → encrypted_extra before importing.
    # For existing DBs, reveal masked sensitive values from current encrypted_extra.
    # For new DBs, schema validation already ensured no fields are still masked.
    if masked_encrypted_extra := config.pop("masked_encrypted_extra", None):
        # Never reveal stored encrypted_extra secrets into a config that
        # repoints the connection at a different endpoint.
        if (
            existing
            and existing.encrypted_extra
            and not import_connection_identity_changed(existing, config)
        ):
            old_config = json.loads(existing.encrypted_extra)
            new_config = json.loads(masked_encrypted_extra)
            sensitive_fields = (
                existing.db_engine_spec.encrypted_extra_sensitive_field_paths()
            )
            revealed = json.reveal_sensitive(
                old_config,
                new_config,
                sensitive_fields,
            )
            # A database export carries all of Secure Extra, so what it omits is
            # removed. Anything else keeps what it does not carry.
            if partial_secure_extra:
                revealed = {**old_config, **revealed}
            config["encrypted_extra"] = json.dumps(revealed)
        else:
            config["encrypted_extra"] = masked_encrypted_extra

    # Never store a mask as if it were the secret. The schema asks for any value
    # that cannot be revealed. A plain `encrypted_extra` skips it, and a connection
    # already storing a mask exports that way, since masking it changes nothing.
    engine_spec: type[BaseEngineSpec] | None = None
    if config.get("encrypted_extra"):
        engine_spec = _import_engine_spec(config)
        payload = json.loads(config["encrypted_extra"])
        if still_masked := json.get_masked_fields(
            payload,
            engine_spec.encrypted_extra_sensitive_field_paths(),
        ):
            raise ImportRefusedError(
                "Must provide value for masked_encrypted_extra field: "
                + ", ".join(still_masked)
            )
        if isinstance(payload, dict):
            _refuse_incomplete_embedded_credentials(
                config["database_name"], payload, engine_spec
            )
            _refuse_unreadable_embedded_key(
                config["database_name"], payload, engine_spec
            )

    _refuse_unusable_embedded_credentials(config, existing, engine_spec)

    ssh_tunnel_config = config.pop("ssh_tunnel", None)

    # set SQLAlchemy URI via `set_sqlalchemy_uri` so that the password gets masked
    sqlalchemy_uri = config.pop("sqlalchemy_uri")
    # TODO (betodealmeida): we should use the `CreateDatabaseCommand` for imports
    database: Database = Database.import_from_dict(config, recursive=False)
    database.set_sqlalchemy_uri(sqlalchemy_uri)

    if database.id is None:
        db.session.flush()

    if old_database_name and old_database_name != database.database_name:
        # The rename hook of the database model rewrites the database and dataset
        # permissions on flush, but not the schema and catalog ones.
        db.session.flush()
        rename_database_in_permissions(database, old_database_name)

    if ssh_tunnel_config:
        ssh_tunnel_config["database_id"] = database.id
        database.ssh_tunnel = SSHTunnel.import_from_dict(
            ssh_tunnel_config,
            recursive=False,
        )

    _sync_permissions_best_effort(database)

    return database
